"""An MCP server that exposes the bank tools to an MCP client such as Claude Desktop.

**This is not authentication.** One server process serves one fixed session, read from the
environment (`MCP_CUSTOMER_ID`, optionally `MCP_USER_ID`). Whoever can start the process, or
edit the client's config, chooses whose data it shows. It is meant for local use over stdio.

Like `agents/tools.py`, the tools here take no identity argument: the session is bound at
startup, so the client's model cannot pick another customer. `approve_order`, `reject_order` and
`execute_deposit` are not registered: an order made here stays PENDING until an officer decides
it in the demo UI.
"""

import functools
import logging
import os
import sys
from collections.abc import Callable, Mapping
from typing import Any, ParamSpec, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as McpToolError
from mcp_types import ToolAnnotations

from deposit_assistant.agents.session import Session
from deposit_assistant.tools import BankTools, ToolError

P = ParamSpec("P")
R = TypeVar("R")

SERVER_NAME = "demo-bank-deposits"

PREPARE_DESCRIPTION = (
    "Prepare a new time deposit order for the configured customer. It creates a PENDING order "
    "only: no money moves and no deposit is opened until a bank officer approves the order in "
    "the Approvals tab of the Demo Bank app. Tell the user that the order is waiting for "
    "approval.\n\n"
    "Args:\n"
    '    amount: Deposit amount in TRY, for example "50000.00" (no thousands separators).\n'
    "    term_days: Term in days."
)

# Hints for the client (the SDK says clients must not rely on them for safety).
_READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_CREATES_PENDING_ORDER = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


class StartupError(RuntimeError):
    """The server cannot start; the message says why."""


def session_from_env(env: Mapping[str, str]) -> Session:
    """The fixed session of this process. The customer id is required."""
    customer_id = env.get("MCP_CUSTOMER_ID", "").strip()
    if not customer_id:
        raise StartupError("MCP_CUSTOMER_ID is not set: the server needs a customer to act for")
    return Session(
        user_id=env.get("MCP_USER_ID", "").strip() or customer_id, customer_id=customer_id
    )


def _refusals_as_tool_errors(tool: Callable[P, R]) -> Callable[P, R]:
    """Show a tool's refusal to the client; any other error stays hidden behind a generic one."""

    @functools.wraps(tool)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return tool(*args, **kwargs)
        except ToolError as error:
            raise McpToolError(str(error)) from error

    return wrapper


def build_server(bank: BankTools, session: Session) -> MCPServer:
    """Register the tools, bound to `session`. Raises `StartupError` for an unknown customer."""
    try:
        bank.list_customer_accounts(session.customer_id)  # refuses an unknown customer
    except ToolError:
        raise StartupError(f"unknown customer {session.customer_id}: not in the database") from None

    server = MCPServer(
        SERVER_NAME,
        instructions=(
            "Demo Bank deposit tools (synthetic data). Rates and amounts come from tools only; "
            "never calculate them. Orders need a bank officer's approval."
        ),
    )

    def list_customer_accounts() -> dict[str, Any]:
        return bank.list_customer_accounts(session.customer_id)

    list_customer_accounts.__doc__ = (
        "List the customer's demand and time deposit accounts with their balances in TRY."
    )

    def get_maturing_deposits(before_date: str) -> dict[str, Any]:
        return bank.get_maturing_deposits(session.customer_id, before_date)

    get_maturing_deposits.__doc__ = (
        "List the customer's time deposits that mature on or before a date.\n\n"
        "Includes deposits whose maturity date has already passed, marked `already_matured`.\n\n"
        "Args:\n    before_date: Last maturity date to include, as YYYY-MM-DD."
    )

    def prepare_deposit(amount: str, term_days: int) -> dict[str, Any]:
        return bank.prepare_deposit(session.customer_id, amount, term_days, session.user_id)

    # These three take no identity, so the BankTools methods are registered as they are.
    reads = [bank.search_documents, bank.get_rate, bank.calculate_deposit_return]
    for function in (*reads, list_customer_accounts, get_maturing_deposits):
        server.add_tool(_refusals_as_tool_errors(function), annotations=_READ_ONLY)
    server.add_tool(
        _refusals_as_tool_errors(prepare_deposit),
        description=PREPARE_DESCRIPTION,
        annotations=_CREATES_PENDING_ORDER,
    )
    return server


def main() -> None:
    # stdout carries the protocol; every log line goes to stderr.
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s"
    )
    try:
        session = session_from_env(os.environ)
        server = build_server(BankTools.from_settings(), session)
    except StartupError as error:
        sys.exit(f"mcp_server: {error}")
    logging.getLogger("deposit_assistant.mcp").info(
        "serving customer %s over stdio (not authentication)", session.customer_id
    )
    server.run("stdio")


if __name__ == "__main__":
    main()
