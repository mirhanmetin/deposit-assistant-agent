"""Local sentence-transformers embeddings. No embedding API is ever called."""

from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer


@lru_cache
def _load(model_name: str) -> "SentenceTransformer":
    # Imported here, not at module level: importing the library pulls in torch, which takes
    # seconds. A process that never searches (the MCP server at startup) should not pay for it.
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(model_name)


class Embedder:
    """One embedding model and its token limit."""

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self._model = _load(model_name)

    @property
    def max_tokens(self) -> int:
        """Tokens the model reads; anything after this is silently ignored."""
        return self._model.max_seq_length

    def count_tokens(self, text: str) -> int:
        """Length of `text` as the model sees it, including its special tokens."""
        # verbose=False: we measure over-long texts on purpose, to split them.
        return len(self._model.tokenizer(text, verbose=False)["input_ids"])

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return vectors.tolist()
