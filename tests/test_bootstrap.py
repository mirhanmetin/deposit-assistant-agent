"""First-start setup: seeds once, ingests once, never overwrites existing data. No model calls."""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from deposit_assistant import bootstrap as boot
from deposit_assistant.config import Settings
from deposit_assistant.db import Customer, DepositOrder, create_db_engine, create_session_factory
from deposit_assistant.rag.store import COLLECTION, open_client

ROOT = Path(__file__).parent.parent


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        db_path=tmp_path / "vol" / "bank.db",
        chroma_path=tmp_path / "vol" / "chroma",
    )


def fake_ingest(path: Path) -> int:
    open_client(path).create_collection(COLLECTION, embedding_function=None)
    return 1


def recorder(calls: list[str], name: str, real):
    def run(path: Path):
        calls.append(name)
        return real(path)

    return run


def test_a_fresh_volume_is_seeded_and_ingested(settings):
    calls: list[str] = []
    done = boot.bootstrap(
        settings,
        seed_fn=recorder(calls, "seed", lambda p: boot.seed_database(p, ROOT / "data")),
        ingest_fn=recorder(calls, "ingest", fake_ingest),
    )
    assert done == ["seeded the database", "ingested the documents"]
    assert calls == ["seed", "ingest"]
    with create_session_factory(create_db_engine(settings.db_path)).begin() as session:
        assert session.scalar(select(func.count()).select_from(Customer)) > 0
    assert not settings.db_path.with_name("bank.db.tmp").exists()


def test_a_second_start_changes_nothing(settings):
    boot.bootstrap(
        settings,
        seed_fn=lambda p: boot.seed_database(p, ROOT / "data"),
        ingest_fn=fake_ingest,
    )
    before = settings.db_path.read_bytes()
    calls: list[str] = []
    done = boot.bootstrap(
        settings,
        seed_fn=recorder(calls, "seed", lambda p: None),
        ingest_fn=recorder(calls, "ingest", fake_ingest),
    )
    assert done == [] and calls == []
    assert settings.db_path.read_bytes() == before


def test_existing_orders_survive_a_restart(settings):
    """seed.py drops every table, so the bootstrap must not run it on a database that exists."""
    boot.seed_database(settings.db_path, ROOT / "data")
    engine = create_db_engine(settings.db_path)
    with create_session_factory(engine).begin() as session:
        before = session.scalar(select(func.count()).select_from(DepositOrder))
    marker = settings.db_path.stat().st_mtime_ns
    boot.bootstrap(settings, seed_fn=lambda p: pytest.fail("re-seeded"), ingest_fn=fake_ingest)
    assert settings.db_path.stat().st_mtime_ns == marker
    with create_session_factory(engine).begin() as session:
        assert session.scalar(select(func.count()).select_from(DepositOrder)) == before


def test_a_missing_collection_is_ingested_but_the_database_is_kept(settings):
    boot.seed_database(settings.db_path, ROOT / "data")
    calls: list[str] = []
    done = boot.bootstrap(
        settings,
        seed_fn=lambda p: pytest.fail("re-seeded"),
        ingest_fn=recorder(calls, "ingest", fake_ingest),
    )
    assert done == ["ingested the documents"] and calls == ["ingest"]


def test_a_failed_seed_leaves_no_database_file(settings, tmp_path):
    with pytest.raises(FileNotFoundError):
        boot.seed_database(settings.db_path, tmp_path / "no-such-dir")
    assert not settings.db_path.exists()


def test_the_dockerignore_keeps_secrets_and_local_data_out_of_the_image():
    lines = {
        line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines() if line.strip()
    }
    for pattern in (".env", ".env.*", ".git", "evals/", "*.db", "data/chroma", ".venv"):
        assert pattern in lines, pattern
    # Whitelist-style exceptions must not re-include the secrets or the scratch files.
    assert "!.env" not in lines and "!evals/.work" not in lines


def test_the_files_the_image_needs_are_not_ignored():
    lines = [line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()]
    assert "data/" not in lines and "data" not in lines and "docs" not in lines
    assert "/docs/" in lines  # only the top-level docs/ folder; data/docs/ must reach the image
