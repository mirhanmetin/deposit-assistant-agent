"""Find the document chunks closest to a question."""

from pathlib import Path

from chromadb.errors import NotFoundError

from deposit_assistant.config import get_settings
from deposit_assistant.rag.embeddings import Embedder
from deposit_assistant.rag.ingest import Chunk
from deposit_assistant.rag.store import COLLECTION, MODEL_KEY, open_client

_INGEST_HINT = "Run: uv run python -m deposit_assistant.rag.ingest"


def search(
    query: str,
    k: int = 3,
    *,
    chroma_path: Path | None = None,
    model_name: str | None = None,
) -> list[Chunk]:
    """Return up to `k` chunks, best match first, each with its source document."""
    if not query.strip():
        raise ValueError("query must not be empty")
    if k < 1:
        raise ValueError("k must be at least 1")
    settings = get_settings()
    model_name = model_name or settings.embedding_model

    client = open_client(chroma_path or settings.chroma_path)
    try:
        collection = client.get_collection(COLLECTION, embedding_function=None)
    except NotFoundError:
        raise RuntimeError(f"The documents have not been ingested. {_INGEST_HINT}") from None
    built_with = collection.metadata[MODEL_KEY]
    if built_with != model_name:
        # Vectors from two models are not comparable: the results would be noise.
        raise RuntimeError(
            f"Documents were embedded with {built_with}, not {model_name}. {_INGEST_HINT}"
        )

    result = collection.query(
        query_embeddings=Embedder(model_name).embed([query]),
        n_results=k,
        include=["documents", "metadatas"],
    )
    return [
        Chunk(text, metadata["source"], metadata["section"])
        for text, metadata in zip(result["documents"][0], result["metadatas"][0], strict=True)
    ]
