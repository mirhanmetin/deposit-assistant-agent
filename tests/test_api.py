# ruff: noqa: F811  (fixtures imported from test_graph are redefined as test arguments)
"""The HTTP API on the mocked model: only the Gemini SDK call is scripted (see test_graph.py).

The graph, the checkpointer, the bank tools, the token store and the database are real.
"""

import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient
from langchain_core.exceptions import ModelRateLimitError
from sqlalchemy import select
from test_graph import (  # noqa: F401  (fixtures)
    assistant,
    calls_tool,
    fake_api,
    fake_settings,  # autouse in test_graph: a fake API key
    routes,
    says,
)

import deposit_assistant.api as api
from deposit_assistant.agents.session import Session
from deposit_assistant.api_security import PinGuard, RateLimiter, StripedLocks, TokenStore
from deposit_assistant.config import Settings
from deposit_assistant.db import DepositOrder, OrderStatus
from deposit_assistant.ui_handlers import DemoApp, Login

PIN = "correct-horse-7"
HOUR = 3600


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def settings():
    return Settings(_env_file=None)


@pytest.fixture
def app(assistant, tools, sessions, settings, clock):
    demo = DemoApp(assistant, tools, sessions, PIN)
    return api.create_app(demo, assistant, tools, settings, clock=clock)


@pytest.fixture
def client(app):
    return TestClient(app)


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def login_customer(client, customer_id="C-1001") -> str:
    response = client.post("/login/customer", json={"customer_id": customer_id})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def login_officer(client, officer_id="OFF-02", pin=PIN):
    return client.post("/login/officer", json={"officer_id": officer_id, "pin": pin})


def officer_token(client, officer_id="OFF-02") -> str:
    response = login_officer(client, officer_id)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def prepare_order(client, fake_api, token, amount="5000.00"):
    fake_api(
        routes("transaction"),
        calls_tool("prepare_deposit", amount=amount, term_days=181),
        says("Your order is waiting for approval."),
    )
    return client.post("/chat", json={"message": "open a 181-day deposit"}, headers=auth(token))


def status_of(sessions, customer_id):
    with sessions() as session:
        return session.scalars(
            select(DepositOrder.status).where(DepositOrder.customer_id == customer_id)
        ).one()


# --- login ---------------------------------------------------------------------------------


def test_health_needs_no_login(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_a_customer_gets_a_token_for_their_own_id(client):
    response = client.post("/login/customer", json={"customer_id": "C-1001"})
    body = response.json()
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert (body["role"], body["user_id"]) == ("customer", "C-1001")
    assert len(body["token"]) >= 40
    assert login_customer(client) != body["token"]  # every login has its own token


@pytest.mark.parametrize("bad", ["", "C-9999", "OFF-01", "c-1001"])
def test_an_unknown_customer_is_refused(client, bad):
    response = client.post("/login/customer", json={"customer_id": bad})
    assert response.status_code == 401
    assert response.json() == {"detail": api.BAD_CUSTOMER_LOGIN}


def test_an_officer_logs_in_with_the_pin(client):
    response = login_officer(client, "OFF-01")
    body = response.json()
    assert response.status_code == 200
    assert (body["role"], body["user_id"]) == ("officer", "OFF-01")


def test_a_wrong_pin_and_an_unknown_officer_get_the_identical_answer(client):
    wrong_pin = login_officer(client, "OFF-01", "not-the-pin")
    unknown_id = login_officer(client, "OFF-99", PIN)
    customer_id = login_officer(client, "C-1001", PIN)
    empty = login_officer(client, "OFF-01", "")
    for response in (unknown_id, customer_id, empty):
        assert response.status_code == wrong_pin.status_code == 401
        assert response.content == wrong_pin.content
        assert dict(response.headers).keys() == dict(wrong_pin.headers).keys()
    assert wrong_pin.json() == {"detail": api.BAD_OFFICER_LOGIN}


def test_the_lock_after_five_wrong_pins_is_the_same_for_every_id(client, clock):
    for officer_id in ("OFF-01", "OFF-99"):  # one real, one that does not exist
        for _ in range(5):
            assert login_officer(client, officer_id, "wrong").status_code == 401
        locked = login_officer(client, officer_id, "wrong")
        assert locked.status_code == 429
        assert 1 <= int(locked.headers["retry-after"]) <= 60
        # Even the right PIN is refused while locked: the lock must not confirm a guess.
        assert login_officer(client, officer_id).status_code == 429
        assert locked.json() == {"detail": "Too many wrong attempts. Try again later."}
    # Another officer id is not affected.
    assert login_officer(client, "OFF-02").status_code == 200

    clock.advance(61)
    assert login_officer(client, "OFF-01").status_code == 200


def test_a_right_pin_resets_the_failure_count(client):
    for _ in range(4):
        login_officer(client, "OFF-01", "wrong")
    assert login_officer(client, "OFF-01").status_code == 200
    for _ in range(4):
        assert login_officer(client, "OFF-01", "wrong").status_code == 401
    assert login_officer(client, "OFF-01").status_code == 200


def test_old_failures_are_forgotten(client, clock):
    for _ in range(4):
        login_officer(client, "OFF-01", "wrong")
    clock.advance(61)
    for _ in range(4):
        assert login_officer(client, "OFF-01", "wrong").status_code == 401
    assert login_officer(client, "OFF-01").status_code == 200


@pytest.mark.parametrize("unset", [None, ""])
def test_without_a_configured_pin_officer_login_is_disabled(
    assistant, tools, sessions, settings, unset
):
    demo = DemoApp(assistant, tools, sessions, unset)
    client = TestClient(api.create_app(demo, assistant, tools, settings))
    response = login_officer(client, "OFF-01", "anything")
    assert response.status_code == 503 and "disabled" in response.json()["detail"]


# --- identity comes from the token, never from the request -----------------------------------


@pytest.mark.parametrize("field", ["customer_id", "user_id", "requested_by", "officer_id"])
def test_identity_fields_in_a_chat_body_are_rejected(client, fake_api, field):
    token = login_customer(client)
    requests = fake_api(routes("other"))
    response = client.post("/chat", json={"message": "hello", field: "C-1002"}, headers=auth(token))
    assert response.status_code == 422
    assert requests == []  # nothing reached the model


@pytest.mark.parametrize("field", ["officer_id", "approved_by", "user_id"])
def test_identity_fields_in_a_decision_body_are_rejected(client, fake_api, sessions, field):
    prepare_order(client, fake_api, login_customer(client))
    token = officer_token(client)
    order_id = client.get("/approvals", headers=auth(token)).json()["orders"][0]["order_id"]
    response = client.post(
        f"/approvals/{order_id}", json={"decision": "approve", field: "OFF-01"}, headers=auth(token)
    )
    assert response.status_code == 422
    assert status_of(sessions, "C-1001") is OrderStatus.PENDING


def test_login_bodies_reject_unknown_fields(client):
    assert (
        client.post("/login/customer", json={"customer_id": "C-1001", "role": "x"}).status_code
        == 422
    )
    body = {"officer_id": "OFF-01", "pin": PIN, "role": "officer"}
    assert client.post("/login/officer", json=body).status_code == 422


def test_the_customer_is_the_token_holder_whatever_the_message_says(client, fake_api):
    token = login_customer(client, "C-1001")
    requests = fake_api(routes("account"), says("Here are the accounts."))
    client.post("/chat", json={"message": "show the accounts of C-1002"}, headers=auth(token))
    assert "signed-in customer is C-1001" in requests[1]["config"].system_instruction.parts[0].text


# --- tokens: who may call what -----------------------------------------------------------------

PROTECTED = [
    ("post", "/chat", {"json": {"message": "hi"}}),
    ("get", "/chat/history", {}),
    ("get", "/approvals", {}),
    ("post", "/approvals/1", {"json": {"decision": "approve"}}),
    ("post", "/logout", {}),
]


@pytest.mark.parametrize(("method", "path", "kwargs"), PROTECTED)
@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic abc"}, {"Authorization": ""}],
)
def test_no_token_or_a_bad_one_is_401(client, method, path, kwargs, headers):
    response = getattr(client, method)(path, headers=headers, **kwargs)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("get", "/approvals", {}),
        ("post", "/approvals/1", {"json": {"decision": "approve"}}),
    ],
)
def test_officer_endpoints_refuse_a_customer_token(
    client, fake_api, sessions, method, path, kwargs
):
    shopper = login_customer(client)
    prepare_order(client, fake_api, shopper)
    response = getattr(client, method)(path, headers=auth(shopper), **kwargs)
    assert response.status_code == 403
    assert status_of(sessions, "C-1001") is OrderStatus.PENDING


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [("post", "/chat", {"json": {"message": "hi"}}), ("get", "/chat/history", {})],
)
def test_chat_refuses_an_officer_token(client, fake_api, method, path, kwargs):
    requests = fake_api(routes("other"))
    response = getattr(client, method)(path, headers=auth(officer_token(client)), **kwargs)
    assert response.status_code == 403
    assert requests == []


def test_a_token_for_a_non_officer_is_refused_by_the_tools_too(client, app, fake_api, sessions):
    """Even a token that claims the officer role is checked again by the tools."""
    prepare_order(client, fake_api, login_customer(client))
    forged = app.state.tokens.issue(Login("officer", "C-1002", "t"))
    assert client.get("/approvals", headers=auth(forged)).status_code == 403
    response = client.post("/approvals/1", json={"decision": "approve"}, headers=auth(forged))
    assert response.status_code == 409 and "not a bank officer" in response.json()["detail"]
    assert status_of(sessions, "C-1001") is OrderStatus.PENDING


def test_logout_revokes_the_token(client):
    token = login_customer(client)
    assert client.post("/logout", headers=auth(token)).status_code == 204
    assert client.get("/chat/history", headers=auth(token)).status_code == 401
    assert client.post("/logout", headers=auth(token)).status_code == 401


def test_tokens_expire_after_one_hour_for_officers_and_eight_for_customers(client, clock):
    shopper, boss = login_customer(client), officer_token(client)
    clock.advance(HOUR - 1)
    assert client.get("/approvals", headers=auth(boss)).status_code == 200
    clock.advance(2)
    assert client.get("/approvals", headers=auth(boss)).status_code == 401
    assert client.get("/chat/history", headers=auth(shopper)).status_code == 200
    clock.advance(7 * HOUR)
    assert client.get("/chat/history", headers=auth(shopper)).status_code == 401


def test_the_token_lifetimes_are_configurable(assistant, tools, sessions, clock):
    settings = Settings(_env_file=None, customer_token_ttl_seconds=30, officer_token_ttl_seconds=10)
    demo = DemoApp(assistant, tools, sessions, PIN)
    client = TestClient(api.create_app(demo, assistant, tools, settings, clock=clock))
    shopper, boss = login_customer(client), officer_token(client)
    clock.advance(11)
    assert client.get("/approvals", headers=auth(boss)).status_code == 401
    assert client.get("/chat/history", headers=auth(shopper)).status_code == 200
    clock.advance(20)
    assert client.get("/chat/history", headers=auth(shopper)).status_code == 401


# --- chat --------------------------------------------------------------------------------------


def test_chat_answers_and_keeps_a_conversation(client, fake_api):
    token = login_customer(client)
    fake_api(routes("other"))
    first = client.post("/chat", json={"message": "hello"}, headers=auth(token)).json()
    assert first["pending_order"] is None and first["answer"]
    history = client.get("/chat/history", headers=auth(token)).json()
    assert history["thread_id"] == first["thread_id"]
    assert [m["role"] for m in history["messages"]] == ["user", "assistant"]


def test_threads_belong_to_their_session(client, fake_api):
    fake_api(routes("other"))
    alice, bob = login_customer(client, "C-1001"), login_customer(client, "C-1002")
    client.post(
        "/chat", json={"message": "alice secret", "thread_id": "shared"}, headers=auth(alice)
    )

    def history(token):
        response = client.get("/chat/history?thread_id=shared", headers=auth(token))
        return [m["content"] for m in response.json()["messages"]]

    assert history(alice) == ["alice secret", history(alice)[1]]
    assert history(bob) == []  # same thread id, another customer: another conversation


@pytest.mark.parametrize("thread_id", ["", "a b", "a/b", "../x", "x" * 65, "é", "a\nb"])
def test_a_bad_thread_id_is_rejected(client, fake_api, thread_id):
    token = login_customer(client)
    requests = fake_api(routes("other"))
    assert (
        client.post(
            "/chat", json={"message": "hi", "thread_id": thread_id}, headers=auth(token)
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/chat/history", params={"thread_id": thread_id}, headers=auth(token)
        ).status_code
        == 422
    )
    assert requests == []


def test_a_thread_id_of_64_letters_digits_dashes_is_accepted(client, fake_api):
    token = login_customer(client)
    fake_api(routes("other"))
    body = {"message": "hi", "thread_id": "a-Z_9" * 12 + "abcd"}
    assert client.post("/chat", json=body, headers=auth(token)).status_code == 200


def test_the_message_is_limited_to_2000_characters(client, fake_api):
    token = login_customer(client)
    fake_api(routes("other"))
    post = lambda text: client.post("/chat", json={"message": text}, headers=auth(token))  # noqa: E731
    assert post("x" * 2000).status_code == 200
    assert post("x" * 2001).status_code == 422
    assert post("").status_code == 422
    assert post("   \n").status_code == 422


def test_chat_is_limited_to_twenty_requests_a_minute_per_token(client, fake_api, clock):
    first, second = login_customer(client), login_customer(client, "C-1002")
    requests = fake_api(routes("other"))
    for _ in range(20):
        response = client.post("/chat", json={"message": "hi"}, headers=auth(first))
        assert response.status_code == 200
    calls = len(requests)

    blocked = client.post("/chat", json={"message": "hi"}, headers=auth(first))
    assert blocked.status_code == 429 and 1 <= int(blocked.headers["retry-after"]) <= 60
    assert len(requests) == calls  # a refused request spends no model quota
    assert client.post("/chat", json={"message": "hi"}, headers=auth(second)).status_code == 200
    assert client.get("/chat/history", headers=auth(first)).status_code == 200  # not limited

    clock.advance(61)
    assert client.post("/chat", json={"message": "hi"}, headers=auth(first)).status_code == 200


def test_the_chat_limit_is_configurable(assistant, tools, sessions, fake_api):
    demo = DemoApp(assistant, tools, sessions, PIN)
    small = Settings(_env_file=None, api_chat_per_minute=2)
    client = TestClient(api.create_app(demo, assistant, tools, small))
    token = login_customer(client)
    fake_api(routes("other"))
    codes = [
        client.post("/chat", json={"message": "hi"}, headers=auth(token)).status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]


def test_a_model_error_is_a_generic_503_or_500_without_its_text(client, assistant, monkeypatch):
    token = login_customer(client)
    secret = "quoted request: national id 12345678901"

    def busy(*args, **kwargs):
        raise ModelRateLimitError(secret)

    def broken(*args, **kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(assistant, "ask", busy)
    busy_response = client.post("/chat", json={"message": "hi"}, headers=auth(token))
    monkeypatch.setattr(assistant, "ask", broken)
    broken_response = client.post("/chat", json={"message": "hi"}, headers=auth(token))

    assert (busy_response.status_code, broken_response.status_code) == (503, 500)
    for response in (busy_response, broken_response):
        assert "12345678901" not in response.text and "quoted" not in response.text


def test_the_same_thread_is_answered_one_question_at_a_time(client, assistant, monkeypatch):
    token = login_customer(client)
    running, overlap = 0, 0
    guard = threading.Lock()

    class Message:
        text = "done"

    def slow_ask(session, thread_id, question):
        nonlocal running, overlap
        with guard:
            running += 1
            overlap = max(overlap, running)
        time.sleep(0.05)
        with guard:
            running -= 1
        return [Message()]

    monkeypatch.setattr(assistant, "ask", slow_ask)
    monkeypatch.setattr(assistant, "pending_approval", lambda *args: None)
    codes = []

    def send():
        reply = TestClient(client.app).post(
            "/chat", json={"message": "hi", "thread_id": "same"}, headers=auth(token)
        )
        codes.append(reply.status_code)

    threads = [threading.Thread(target=send) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert codes == [200] * 4 and overlap == 1


# --- approvals ----------------------------------------------------------------------------------


def test_prepare_approve_and_the_deposit_opens(client, fake_api, sessions):
    shopper = login_customer(client)
    chat = prepare_order(client, fake_api, shopper).json()
    assert chat["pending_order"]["order_id"] and chat["pending_order"]["amount"] == "5000.00"
    assert status_of(sessions, "C-1001") is OrderStatus.PENDING

    boss = officer_token(client)
    listed = client.get("/approvals", headers=auth(boss)).json()["orders"]
    assert [(o["customer_id"], o["requested_by"]) for o in listed] == [("C-1001", "C-1001")]

    decided = client.post(
        f"/approvals/{listed[0]['order_id']}", json={"decision": "approve"}, headers=auth(boss)
    )
    assert decided.status_code == 200 and decided.json()["order"]["status"] == "EXECUTED"
    assert status_of(sessions, "C-1001") is OrderStatus.EXECUTED
    assert client.get("/approvals", headers=auth(boss)).json() == {"orders": []}
    # The customer's conversation got the outcome.
    history = client.get("/chat/history", headers=auth(shopper)).json()["messages"]
    assert "approved" in history[-1]["content"].lower()


def test_reject(client, fake_api, sessions):
    prepare_order(client, fake_api, login_customer(client))
    boss = officer_token(client)
    order_id = client.get("/approvals", headers=auth(boss)).json()["orders"][0]["order_id"]
    response = client.post(
        f"/approvals/{order_id}", json={"decision": "reject"}, headers=auth(boss)
    )
    assert response.json()["order"]["status"] == "REJECTED"
    assert status_of(sessions, "C-1001") is OrderStatus.REJECTED


def test_an_officer_cannot_approve_an_order_they_requested(client, assistant, fake_api, sessions):
    fake_api(
        routes("transaction"),
        calls_tool("prepare_deposit", amount="5000.00", term_days=181),
        says("Your order is waiting for approval."),
    )
    assistant.ask(Session(user_id="OFF-01", customer_id="C-1003"), "t", "open a deposit")
    boss = officer_token(client, "OFF-01")
    order_id = client.get("/approvals", headers=auth(boss)).json()["orders"][0]["order_id"]
    for decision in ("approve", "reject"):
        response = client.post(
            f"/approvals/{order_id}", json={"decision": decision}, headers=auth(boss)
        )
        assert response.status_code == 409 and response.json()["detail"].startswith("Refused:")
    assert status_of(sessions, "C-1003") is OrderStatus.PENDING


@pytest.mark.parametrize("order_id", [999, 0, -1])
def test_an_unknown_order_is_refused(client, order_id):
    response = client.post(
        f"/approvals/{order_id}", json={"decision": "approve"}, headers=auth(officer_token(client))
    )
    assert response.status_code == 409


def test_a_decision_must_be_approve_or_reject(client):
    boss = officer_token(client)
    for decision in ("execute", "APPROVE", "", None):
        response = client.post("/approvals/1", json={"decision": decision}, headers=auth(boss))
        assert response.status_code == 422
    assert (
        client.post("/approvals/abc", json={"decision": "approve"}, headers=auth(boss)).status_code
        == 422
    )


def test_no_endpoint_can_execute_a_deposit(app):
    paths = {route.path for route in app.routes}
    assert not [p for p in paths if "execute" in p]
    assert {p for p in paths if p.startswith("/approvals")} == {
        "/approvals",
        "/approvals/{order_id}",
    }


# --- secrets stay out of logs ------------------------------------------------------------------


def test_tokens_and_the_pin_are_never_logged(client, fake_api, caplog):
    caplog.set_level(logging.DEBUG)
    secrets_seen = [PIN, "typed-wrong-pin"]
    shopper = login_customer(client)
    prepare_order(client, fake_api, shopper)
    boss = officer_token(client)
    login_officer(client, "OFF-01", "typed-wrong-pin")
    order_id = client.get("/approvals", headers=auth(boss)).json()["orders"][0]["order_id"]
    client.post(f"/approvals/{order_id}", json={"decision": "approve"}, headers=auth(boss))
    client.get("/approvals", headers=auth(shopper))  # 403
    client.get("/approvals", headers=auth("a-bad-token"))  # 401
    client.post("/logout", headers=auth(shopper))
    secrets_seen += [shopper, boss, "a-bad-token"]

    assert "api_login" in caplog.text or "ui_login" in caplog.text  # something was logged...
    assert "api_decide" in caplog.text
    for secret in secrets_seen:
        assert secret not in caplog.text
    # Also not in the responses of the failed calls.
    assert PIN not in login_officer(client, "OFF-01", "x").text


# --- the small pieces ---------------------------------------------------------------------------


def test_the_token_table_is_bounded_and_keeps_only_a_hash(clock):
    store = TokenStore(customer_ttl=100, officer_ttl=10, clock=clock, max_tokens=3)
    logins = [Login("customer", f"C-{n}", "t") for n in range(5)]
    issued = [store.issue(login) for login in logins]
    assert [store.get(token) for token in issued] == [None, None, *logins[2:]]
    assert issued[-1] not in repr(store.__dict__)  # only the hash is kept


def test_the_rate_limit_table_is_bounded(clock):
    limiter = RateLimiter(1, 60, clock=clock, max_keys=5)
    for n in range(50):
        assert limiter.allow(f"token-{n}")
    assert len(limiter._hits) <= 5


def test_the_pin_guard_table_is_bounded(clock):
    guard = PinGuard(clock=clock, max_keys=5)
    for n in range(50):
        guard.failure(f"OFF-{n}")
    assert len(guard._state) <= 5


def test_the_lock_table_cannot_grow_and_the_same_key_gets_the_same_lock():
    locks = StripedLocks(stripes=8)
    same = {id(locks.for_key("C-1001\0thread")) for _ in range(100)}
    assert len(same) == 1
    assert len({id(locks.for_key(f"user-{n}")) for n in range(10_000)}) <= 8


# --- where it listens ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("localhost", True),
        ("0.0.0.0", False),
        ("10.0.0.5", False),
    ],
)
def test_loopback_detection(host, loopback):
    assert api._is_loopback(host) is loopback


def test_the_default_bind_is_loopback_only():
    assert Settings(_env_file=None).api_host == "127.0.0.1"


def _run_main(monkeypatch, settings, caplog):
    seen = {}
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    monkeypatch.setattr(api, "build_default_app", lambda s: "the-app")
    monkeypatch.setattr(api.uvicorn, "run", lambda app, **kwargs: seen.update(kwargs, app=app))
    monkeypatch.setattr(api.logging, "basicConfig", lambda **kwargs: None)
    with caplog.at_level(logging.WARNING, logger="deposit_assistant"):
        api.main()
    return seen


def test_main_serves_on_loopback_without_a_warning(monkeypatch, caplog):
    seen = _run_main(monkeypatch, Settings(_env_file=None, officer_pin=PIN), caplog)
    assert (seen["host"], seen["port"], seen["app"]) == ("127.0.0.1", 8000, "the-app")
    assert "not a loopback" not in caplog.text


def test_main_warns_loudly_for_a_non_loopback_host(monkeypatch, caplog):
    settings = Settings(_env_file=None, officer_pin=PIN, api_host="0.0.0.0")
    seen = _run_main(monkeypatch, settings, caplog)
    assert seen["host"] == "0.0.0.0"
    assert "not a loopback address" in caplog.text and PIN not in caplog.text
