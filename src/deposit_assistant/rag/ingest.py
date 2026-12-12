"""Chunk the bank documents, embed them locally and store them in ChromaDB.

Run with: uv run python -m deposit_assistant.rag.ingest
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from deposit_assistant.config import get_settings
from deposit_assistant.rag.embeddings import Embedder
from deposit_assistant.rag.store import COLLECTION, MODEL_KEY, open_client

DOCS_DIR = Path("data/docs")

Fits = Callable[[str], bool]  # is this text short enough for the embedding model?


@dataclass(frozen=True)
class Chunk:
    text: str
    source: str  # document file name, used for citations
    section: str  # section heading, or the document title if it has no sections


def chunk_markdown(markdown: str, source: str, fits: Fits) -> list[Chunk]:
    """One chunk per `##` section, each starting with the document title.

    A section that does not `fit` the embedding model is split into several chunks. Text before
    the first section stays with that section, so nothing is dropped and no chunk holds only a
    disclaimer. A document without sections counts as one section.
    """
    intro, *sections = re.split(r"^## +", markdown.strip(), flags=re.MULTILINE)
    heading, _, intro = intro.partition("\n")
    if not heading.startswith("# "):
        raise ValueError(f"{source}: the first line must be a '# ' title")
    title = heading.removeprefix("# ").strip()

    if not sections:
        return [Chunk(text, source, title) for text in _split([title], intro, source, fits)]

    chunks = []
    for index, section in enumerate(sections):
        name, _, body = section.partition("\n")
        name = name.strip()
        if index == 0:
            body = f"{intro.strip()}\n\n{body.strip()}"
        chunks += [Chunk(t, source, name) for t in _split([title, name], body, source, fits)]
    return chunks


def _units(body: str) -> list[tuple[str, str]]:
    """Cut a body into the pieces that must stay whole, as (table header, text).

    A table gives one piece per row, each carrying the header. Anything else gives one piece
    per paragraph or list, with an empty header.
    """
    units = []
    for block in re.split(r"\n\s*\n", body.strip()):
        lines = block.strip().split("\n")
        if len(lines) > 2 and lines[0].startswith("|") and set(lines[1]) <= set("|-: "):
            header = "\n".join(lines[:2])
            units += [(header, row) for row in lines[2:]]
        elif block.strip():
            units.append(("", block.strip()))
    return units


def _render(head: list[str], units: list[tuple[str, str]]) -> str:
    text = "\n\n".join(head)
    previous = ""
    for header, unit in units:
        if header and header == previous:
            text += f"\n{unit}"
        else:
            text += f"\n\n{header}\n{unit}" if header else f"\n\n{unit}"
        previous = header
    return text


def _split(head: list[str], body: str, source: str, fits: Fits) -> list[str]:
    """Pack the body into as few chunk texts as fit, each repeating `head`."""
    whole = "\n\n".join([*head, body.strip()])
    if fits(whole):
        return [whole]

    groups: list[list[tuple[str, str]]] = [[]]
    for unit in _units(body):
        if groups[-1] and not fits(_render(head, [*groups[-1], unit])):
            groups.append([])
        if not fits(_render(head, [*groups[-1], unit])):
            raise ValueError(f"{source}: too long to fit one chunk, rewrite it: {unit[1][:60]!r}")
        groups[-1].append(unit)
    return [_render(head, group) for group in groups]


def load_chunks(embedder: Embedder, docs_dir: Path = DOCS_DIR) -> list[Chunk]:
    paths = sorted(docs_dir.glob("*.md"))
    if not paths:
        raise FileNotFoundError(f"No markdown documents in {docs_dir}")

    def fits(text: str) -> bool:
        return embedder.count_tokens(text) <= embedder.max_tokens

    return [c for p in paths for c in chunk_markdown(p.read_text("utf-8"), p.name, fits)]


def ingest(
    docs_dir: Path = DOCS_DIR,
    chroma_path: Path | None = None,
    model_name: str | None = None,
) -> int:
    """Rebuild the collection from the documents and return the number of chunks."""
    settings = get_settings()
    embedder = Embedder(model_name or settings.embedding_model)
    chunks = load_chunks(embedder, docs_dir)
    # Embed before deleting, so a failure here leaves the old collection in place.
    vectors = embedder.embed([c.text for c in chunks])

    client = open_client(chroma_path or settings.chroma_path)
    if any(existing.name == COLLECTION for existing in client.list_collections()):
        client.delete_collection(COLLECTION)
    collection = client.create_collection(
        COLLECTION,
        configuration={"hnsw": {"space": "cosine"}},
        metadata={MODEL_KEY: embedder.model_name},
        embedding_function=None,  # vectors are ours; Chroma must not load its own model
    )
    collection.add(
        ids=[f"{c.source}#{i}" for i, c in enumerate(chunks)],
        embeddings=vectors,
        documents=[c.text for c in chunks],
        metadatas=[{"source": c.source, "section": c.section} for c in chunks],
    )
    return len(chunks)


if __name__ == "__main__":
    print(f"Ingested {ingest()} chunks into {get_settings().chroma_path}")
