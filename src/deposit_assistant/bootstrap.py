"""First-start setup for the container: create the demo data once, never again.

Usage: python -m deposit_assistant.bootstrap

* The SQLite database is seeded only if the file does not exist. `data/seed.py` drops every
  table (orders included), so it must never run on a database that already has data.
* The Chroma store is ingested only if the document collection is missing.
* Everything is built in a temporary place and moved into position at the end, so a crash half
  way leaves nothing that looks finished. A file lock makes a second process wait for the first.
"""

import fcntl
import importlib.util
import os
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import ModuleType

from deposit_assistant.config import Settings, get_settings
from deposit_assistant.db import create_db_engine
from deposit_assistant.rag.store import COLLECTION, open_client

DATA_DIR = Path("data")  # where seed.py lives in the image (the working directory is /app)


def _load_seed(data_dir: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed", data_dir / "seed.py")
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"No seed.py in {data_dir}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed_database(db_path: Path, data_dir: Path = DATA_DIR) -> None:
    """Seed into `<db>.tmp`, then rename: the real path appears only when the data is complete."""
    seed_module = _load_seed(data_dir)  # before any file is created
    temp = db_path.with_name(db_path.name + ".tmp")
    temp.unlink(missing_ok=True)
    engine = create_db_engine(temp)
    try:
        seed_module.seed(engine, date.today())
    finally:
        engine.dispose()
    os.replace(temp, db_path)


def ingest_documents(chroma_path: Path) -> int:
    """Ingest into a temporary directory, then swap it in."""
    from deposit_assistant.rag.ingest import ingest  # imports torch: only when really needed

    temp = chroma_path.with_name(chroma_path.name + ".tmp")
    shutil.rmtree(temp, ignore_errors=True)
    count = ingest(chroma_path=temp)
    shutil.rmtree(chroma_path, ignore_errors=True)
    os.replace(temp, chroma_path)
    return count


def has_documents(chroma_path: Path) -> bool:
    if not chroma_path.exists():
        return False
    client = open_client(chroma_path)
    return any(c.name == COLLECTION for c in client.list_collections())


@contextmanager
def _lock(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / ".bootstrap.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)  # released when the file closes
        yield


def bootstrap(
    settings: Settings,
    seed_fn: Callable[[Path], None] = seed_database,
    ingest_fn: Callable[[Path], int] = ingest_documents,
) -> list[str]:
    """Create what is missing and return what was done (empty list: everything existed)."""
    db_path, chroma_path = settings.db_path, settings.chroma_path
    done: list[str] = []
    with _lock(db_path.parent):
        if not db_path.exists():
            seed_fn(db_path)
            done.append("seeded the database")
        if not has_documents(chroma_path):
            chroma_path.parent.mkdir(parents=True, exist_ok=True)
            ingest_fn(chroma_path)
            done.append("ingested the documents")
    return done


def main() -> None:
    done = bootstrap(get_settings())
    print("; ".join(done) if done else "Data already present: nothing to create.")


if __name__ == "__main__":
    main()
