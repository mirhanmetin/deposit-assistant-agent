"""Search over the bank documents. No customer data."""

from typing import Any

from deposit_assistant.rag.retriever import search
from deposit_assistant.tools.base import ToolBase, ToolError, logged_tool

# Retrieval often ranks the right document second or third, above all for Turkish questions
# (NOTES.md, Task 5). The model cannot lower this.
SEARCH_CHUNKS = 3


class DocumentTools(ToolBase):
    @logged_tool
    def search_documents(self, query: str) -> dict[str, Any]:
        """Search Demo Bank's product terms, FAQ and deposit rules.

        Use it to explain terms and rules, such as early withdrawal, maturity or deposit
        insurance. Never take an interest rate from these documents.

        Args:
            query: What to look for, in the user's own words (Turkish or English).
        """
        if not query.strip():
            raise ToolError("query must not be empty")
        chunks = search(query, SEARCH_CHUNKS)
        return {"results": [{"source": chunk.source, "text": chunk.text} for chunk in chunks]}
