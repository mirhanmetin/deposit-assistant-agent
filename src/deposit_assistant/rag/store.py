"""The Chroma collection shared by ingestion and retrieval."""

from pathlib import Path

import chromadb
from chromadb.api import ClientAPI
from chromadb.config import Settings as ChromaSettings

COLLECTION = "bank_docs"
MODEL_KEY = "embedding_model"


def open_client(path: Path) -> ClientAPI:
    return chromadb.PersistentClient(
        path=str(path), settings=ChromaSettings(anonymized_telemetry=False)
    )
