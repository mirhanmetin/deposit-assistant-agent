"""The bank tools: the only way agents reach money figures and customer data.

`BankTools` methods are plain typed functions whose docstrings are the descriptions the model
sees. `approve_order`, `reject_order` and `execute_deposit` belong to the human approval path
and must never be bound to a model.
"""

from deposit_assistant.tools.accounts import AccountTools
from deposit_assistant.tools.base import ToolError
from deposit_assistant.tools.documents import DocumentTools
from deposit_assistant.tools.orders import OrderTools
from deposit_assistant.tools.rates import RateTools


class BankTools(RateTools, AccountTools, OrderTools, DocumentTools):
    """All bank tools, sharing one database, withholding rate and clock."""


__all__ = ["BankTools", "ToolError"]
