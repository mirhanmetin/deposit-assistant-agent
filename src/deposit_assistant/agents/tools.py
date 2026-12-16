"""The tools as the models see them.

`BankTools` methods take `customer_id` and `requested_by` as arguments. The wrappers here fill
them from the session, so no model can choose whose data it reads or in whose name it orders.
`approve_order`, `reject_order` and `execute_deposit` have no wrapper on purpose.
"""

from typing import Any

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime

from deposit_assistant.agents.session import Session
from deposit_assistant.tools import BankTools


def _account_tools(bank: BankTools) -> list[BaseTool]:
    @tool(parse_docstring=True)
    def list_customer_accounts(runtime: ToolRuntime[Session]) -> dict[str, Any]:
        """List the customer's demand and time deposit accounts with their balances in TRY."""
        return bank.list_customer_accounts(runtime.context.customer_id)

    @tool(parse_docstring=True)
    def get_maturing_deposits(before_date: str, runtime: ToolRuntime[Session]) -> dict[str, Any]:
        """List the customer's time deposits that mature on or before a date.

        Includes deposits whose maturity date has already passed, marked `already_matured`.

        Args:
            before_date: Last maturity date to include, as YYYY-MM-DD.
        """
        return bank.get_maturing_deposits(runtime.context.customer_id, before_date)

    return [list_customer_accounts, get_maturing_deposits]


def _orders_tool(bank: BankTools) -> BaseTool:
    @tool(parse_docstring=True)
    def get_my_orders(runtime: ToolRuntime[Session]) -> dict[str, Any]:
        """List the customer's latest 5 deposit orders, newest first, with their status.

        Use it to answer whether an order was approved, rejected or is still waiting. Status is
        PENDING (waiting for a bank officer), EXECUTED (approved, the deposit is open) or
        REJECTED.
        """
        return bank.get_my_orders(runtime.context.customer_id)

    return get_my_orders


def _prepare_tool(bank: BankTools) -> BaseTool:
    @tool(parse_docstring=True)
    def prepare_deposit(
        amount: str, term_days: int, runtime: ToolRuntime[Session]
    ) -> dict[str, Any]:
        """Prepare a new time deposit order. It does NOT open the deposit or move money.

        The order stays PENDING until a bank officer approves it. Tell the user that it is
        waiting for approval.

        Args:
            amount: Deposit amount in TRY, for example "50000.00" (no thousands separators).
            term_days: Term in days.
        """
        session = runtime.context
        return bank.prepare_deposit(session.customer_id, amount, term_days, session.user_id)

    return prepare_deposit


def agent_tools(bank: BankTools) -> dict[str, list[BaseTool]]:
    """Each specialist's tools. An agent gets nothing that is not listed here."""
    # These three take no identity, so the BankTools methods are bound as they are.
    search, rate, calculate = (
        tool(method, parse_docstring=True)
        for method in (bank.search_documents, bank.get_rate, bank.calculate_deposit_return)
    )
    orders = _orders_tool(bank)
    return {
        "product": [search, rate, calculate],
        "account": [*_account_tools(bank), orders, calculate],
        "transaction": [_prepare_tool(bank), orders],
    }
