"""The HTTP API: chat for customers, approvals for officers.

**This is a demo login, not real authentication.** Anyone who can reach the port can pick any
customer, and officers share one PIN (`OFFICER_PIN`). What the API does guarantee is the
structure around that:
- who is acting comes only from a token this server issued at login and keeps in memory: no
  request body or query has a customer id, user id or officer id field (such a field is
  rejected), and the model never sees one;
- officer endpoints refuse customer tokens and the chat refuses officer tokens;
- an order is decided only through `Assistant.decide`, which applies the Maker-Checker rules
  again whatever this layer says;
- tokens and the PIN are never logged.

It is a thin layer: login and the PIN check are the demo UI's (`DemoApp`), conversation and
approval are `Assistant`. A shared auth module could replace borrowing the UI's login class.
"""

import ipaddress
import logging
import time
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator

from deposit_assistant.api_security import (
    Clock,
    PinGuard,
    RateLimiter,
    StripedLocks,
    TokenStore,
    fingerprint,
)
from deposit_assistant.config import Settings, get_settings
from deposit_assistant.db import create_db_engine, create_session_factory
from deposit_assistant.graph import Assistant
from deposit_assistant.llm import is_transient_error
from deposit_assistant.tools import BankTools, ToolError
from deposit_assistant.ui_handlers import DemoApp, Login, Role, history_from

logger = logging.getLogger("deposit_assistant.api")

MAX_MESSAGE_CHARS = 2000
THREAD_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
PIN_MAX_FAILURES = 5
PIN_LOCK_SECONDS = 60
# One text for a wrong PIN and an unknown officer id: it must not reveal which ids exist.
BAD_OFFICER_LOGIN = "Invalid officer id or PIN."
BAD_CUSTOMER_LOGIN = "Invalid customer id."


class _Body(BaseModel):
    # Anything not listed (a customer_id, a requested_by, ...) is a 422, never silently used.
    model_config = ConfigDict(extra="forbid")


class CustomerLogin(_Body):
    customer_id: str = Field(max_length=32)


class OfficerLogin(_Body):
    officer_id: str = Field(max_length=64)
    pin: str = Field(max_length=128)


class ChatRequest(_Body):
    message: str = Field(max_length=MAX_MESSAGE_CHARS)
    thread_id: str | None = Field(default=None, pattern=THREAD_PATTERN)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message is empty")
        return value


class DecisionRequest(_Body):
    decision: Literal["approve", "reject"]


@dataclass(frozen=True)
class Authenticated:
    login: Login
    key: str  # fingerprint of the token: the rate-limit key


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def create_app(
    demo: DemoApp,
    assistant: Assistant,
    bank: BankTools,
    settings: Settings,
    *,
    clock: Clock = time.monotonic,
) -> FastAPI:
    app = FastAPI(title="Demo Bank deposit assistant (demo login, not real authentication)")
    tokens = TokenStore(
        customer_ttl=settings.customer_token_ttl_seconds,
        officer_ttl=settings.officer_token_ttl_seconds,
        clock=clock,
    )
    app.state.tokens = tokens  # for tests only: nothing in the API reads it
    chat_limit = RateLimiter(settings.api_chat_per_minute, 60, clock=clock)
    pin_guard = PinGuard(max_failures=PIN_MAX_FAILURES, lock_seconds=PIN_LOCK_SECONDS, clock=clock)
    thread_locks = StripedLocks()
    bearer = HTTPBearer(auto_error=False)

    def authenticate(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Authenticated:
        login = tokens.get(credentials.credentials) if credentials else None
        if credentials is None or login is None:
            raise HTTPException(401, "Log in first.", headers={"WWW-Authenticate": "Bearer"})
        return Authenticated(login, fingerprint(credentials.credentials))

    def require(role: Role):
        def dependency(who: Annotated[Authenticated, Depends(authenticate)]) -> Authenticated:
            if who.login.role != role:
                raise HTTPException(403, f"This needs a {role} login.")
            return who

        return dependency

    customer_only = Depends(require("customer"))
    officer_only = Depends(require("officer"))

    # --- login -----------------------------------------------------------------------------

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/login/customer")
    def login_customer(body: CustomerLogin, response: Response) -> dict[str, str]:
        login, _ = demo.login_customer(body.customer_id)
        if login is None:
            raise HTTPException(401, BAD_CUSTOMER_LOGIN)
        response.headers["Cache-Control"] = "no-store"
        return {"token": tokens.issue(login), "role": login.role, "user_id": login.user_id}

    @app.post("/login/officer")
    def login_officer(body: OfficerLogin, response: Response) -> dict[str, str]:
        if not demo.officer_login_enabled:
            raise HTTPException(503, "Officer login is disabled: OFFICER_PIN is not set.")
        # The limit counts the id as typed, existing or not, so every failure looks the same.
        wait = pin_guard.retry_after(body.officer_id)
        if wait is not None:
            logger.warning("api_login role=officer result=locked")
            raise HTTPException(
                429, "Too many wrong attempts. Try again later.", headers={"Retry-After": str(wait)}
            )
        login, _ = demo.login_officer(body.officer_id, body.pin)
        if login is None:
            pin_guard.failure(body.officer_id)
            raise HTTPException(401, BAD_OFFICER_LOGIN)
        pin_guard.success(body.officer_id)
        response.headers["Cache-Control"] = "no-store"
        return {"token": tokens.issue(login), "role": login.role, "user_id": login.user_id}

    @app.post("/logout", status_code=204)
    def logout(
        _who: Annotated[Authenticated, Depends(authenticate)],
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        if credentials is not None:
            tokens.revoke(credentials.credentials)

    # --- chat (customers) ------------------------------------------------------------------

    @app.post("/chat")
    def chat(body: ChatRequest, who: Annotated[Authenticated, customer_only]) -> dict[str, Any]:
        login = who.login
        thread_id = body.thread_id or login.thread_id
        if not chat_limit.allow(who.key):
            raise HTTPException(
                429,
                "Too many messages. Wait a moment.",
                headers={"Retry-After": str(chat_limit.retry_after(who.key))},
            )
        # Same session and thread: one question at a time, so the history cannot interleave.
        with thread_locks.for_key(f"{login.user_id}\0{thread_id}"):
            try:
                messages = assistant.ask(login.session, thread_id, body.message)
            except Exception as error:
                # Only the type: an error message can quote the request.
                logger.warning("api_chat user=%s error=%s", login.user_id, type(error).__name__)
                if is_transient_error(error):
                    raise HTTPException(503, "The model is busy. Try again in a minute.") from None
                raise HTTPException(500, "Something went wrong. Try again.") from None
            pending = assistant.pending_approval(login.session, thread_id)
        logger.info("api_chat user=%s thread=%s", login.user_id, thread_id)
        return {"thread_id": thread_id, "answer": messages[-1].text, "pending_order": pending}

    @app.get("/chat/history")
    def chat_history(
        who: Annotated[Authenticated, customer_only],
        thread_id: Annotated[str | None, Query(pattern=THREAD_PATTERN)] = None,
    ) -> dict[str, Any]:
        login = who.login
        thread = thread_id or login.thread_id
        messages = assistant.messages(login.session, thread)
        return {"thread_id": thread, "messages": history_from(messages)}

    # --- approvals (officers) --------------------------------------------------------------

    @app.get("/approvals")
    def approvals(who: Annotated[Authenticated, officer_only]) -> dict[str, Any]:
        try:
            return {"orders": bank.list_pending_orders(who.login.user_id)}
        except ToolError as error:
            raise HTTPException(403, str(error)) from None

    @app.post("/approvals/{order_id}")
    def decide(
        order_id: int, body: DecisionRequest, who: Annotated[Authenticated, officer_only]
    ) -> dict[str, Any]:
        officer = who.login.user_id  # from the token, never from the request
        try:
            order = assistant.decide(officer, order_id, body.decision)
        except ToolError as error:
            logger.warning("api_decide officer=%s order=%s refused", officer, order_id)
            raise HTTPException(409, f"Refused: {error}") from None
        logger.info("api_decide officer=%s order=%s decision=%s", officer, order_id, body.decision)
        return {"order": order}

    return app


def build_default_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    bank = BankTools.from_settings()
    sessions = create_session_factory(create_db_engine(settings.db_path))
    pin = settings.officer_pin.get_secret_value() if settings.officer_pin else None
    assistant = Assistant(bank)
    return create_app(DemoApp(assistant, bank, sessions, pin), assistant, bank, settings)


def main() -> None:
    logging.basicConfig(format="%(name)s %(message)s", level=logging.WARNING)
    logging.getLogger("deposit_assistant").setLevel(logging.INFO)
    settings = get_settings()
    if not _is_loopback(settings.api_host):
        logging.getLogger("deposit_assistant").warning(
            "API_HOST=%s is not a loopback address: this demo login is open to the network",
            settings.api_host,
        )
    if settings.officer_pin is None:
        print("OFFICER_PIN is not set: officer login (and so the approvals) is disabled.")
    uvicorn.run(build_default_app(settings), host=settings.api_host, port=settings.api_port)


if __name__ == "__main__":
    main()
