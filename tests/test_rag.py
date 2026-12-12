"""Chunking, ingestion and retrieval. Uses the real local embedding model, never an LLM."""

import pytest
from sentence_transformers import SentenceTransformer

from deposit_assistant.config import Settings
from deposit_assistant.rag.embeddings import Embedder
from deposit_assistant.rag.ingest import DOCS_DIR, chunk_markdown, ingest, load_chunks
from deposit_assistant.rag.retriever import search

# The configured default, ignoring any local .env.
MODEL = Settings.model_fields["embedding_model"].default

# (question, documents that answer it), in English and Turkish pairs.
TIME_OR_FAQ = {"time_deposit_terms.md", "faq.md"}
QUESTIONS = [
    ("What is the rate for a 32-day TRY time deposit?", {"rate_sheet.md"}),
    ("32 günlük TL vadeli mevduatın faiz oranı nedir?", {"rate_sheet.md"}),
    ("What happens if I close my time deposit before maturity?", {"early_withdrawal.md"}),
    ("Vadeli mevduatımı vadesinden önce bozarsam ne olur?", {"early_withdrawal.md"}),
    ("Is my money insured if the bank fails?", {"deposit_insurance.md", "faq.md"}),
    ("Banka batarsa param sigortalı mı?", {"deposit_insurance.md", "faq.md"}),
    ("Does a demand deposit account earn interest?", {"demand_deposit_terms.md", "faq.md"}),
    ("Vadesiz hesap faiz kazandırır mı?", {"demand_deposit_terms.md", "faq.md"}),
    ("What is the minimum amount for a time deposit?", TIME_OR_FAQ),
    ("Vadeli mevduat açmak için en az ne kadar para gerekir?", TIME_OR_FAQ),
    ("Who has to approve a new time deposit?", TIME_OR_FAQ),
    ("Yeni bir vadeli hesabı kim onaylar?", TIME_OR_FAQ),
    ("How much withholding tax is deducted from interest?", TIME_OR_FAQ),
    ("Faizden ne kadar stopaj kesilir?", TIME_OR_FAQ),
    ("Does my deposit renew automatically?", TIME_OR_FAQ),
    ("Vadeli mevduatım otomatik yenilenir mi?", TIME_OR_FAQ),
    ("Can I withdraw only part of my time deposit?", {"early_withdrawal.md"}),
    ("Vadeli hesabımdan paranın sadece bir kısmını çekebilir miyim?", {"early_withdrawal.md"}),
]

TABLE = "| Term | Rate |\n| --- | --- |\n| 32 days | 38% |\n| 92 days | 40% |\n| 181 days | 39% |"


def up_to(limit):
    return lambda text: len(text) <= limit


@pytest.fixture(scope="module")
def chroma_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("chroma")
    ingest(chroma_path=path, model_name=MODEL)
    return path


def test_one_chunk_per_section_and_intro_stays_with_the_first():
    chunks = chunk_markdown(
        "# Title\n\nDisclaimer.\n\n## One\nFirst.\n\n## Two\nSecond.\n", "a.md", up_to(1000)
    )
    assert [(c.source, c.section, c.text) for c in chunks] == [
        ("a.md", "One", "Title\n\nOne\n\nDisclaimer.\n\nFirst."),
        ("a.md", "Two", "Title\n\nTwo\n\nSecond."),
    ]


def test_split_table_repeats_title_heading_and_header():
    chunks = chunk_markdown(f"# Title\n\n## Rates\n\n{TABLE}\n", "a.md", up_to(80))
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.text.startswith("Title\n\nRates\n\n| Term | Rate |\n| --- | --- |\n| ")
        assert len(chunk.text) <= 80
    rows = [line for c in chunks for line in c.text.splitlines() if " days |" in line]
    assert rows == TABLE.splitlines()[2:]


def test_split_text_keeps_paragraphs_whole():
    chunks = chunk_markdown("# T\n\n## S\n\nfirst one\n\nsecond one\n", "a.md", up_to(20))
    assert [c.text for c in chunks] == ["T\n\nS\n\nfirst one", "T\n\nS\n\nsecond one"]


def test_unsplittable_text_is_refused():
    with pytest.raises(ValueError, match="too long"):
        chunk_markdown(f"# T\n\n## S\n\n{'word ' * 50}\n", "a.md", up_to(20))


def test_document_without_title_is_refused():
    with pytest.raises(ValueError, match="title"):
        chunk_markdown("Just text.", "a.md", up_to(1000))


def test_every_chunk_fits_the_model():
    model = SentenceTransformer(MODEL)
    chunks = load_chunks(Embedder(MODEL))
    for chunk in chunks:
        tokens = len(model.tokenizer(chunk.text)["input_ids"])
        assert tokens <= model.max_seq_length, (chunk.source, chunk.section, tokens)
    assert {c.source for c in chunks} == {p.name for p in DOCS_DIR.glob("*.md")}


def test_no_line_of_the_documents_is_lost():
    text = "\n".join(c.text for c in load_chunks(Embedder(MODEL)))
    for path in DOCS_DIR.glob("*.md"):
        for line in path.read_text("utf-8").splitlines():
            assert line.lstrip("# ").strip() in text, (path.name, line)


@pytest.mark.parametrize(("question", "sources"), QUESTIONS)
def test_right_document_is_in_the_top_3(chroma_path, question, sources):
    found = search(question, 3, chroma_path=chroma_path, model_name=MODEL)
    assert sources & {chunk.source for chunk in found}, [c.source for c in found]


def test_reingesting_does_not_duplicate(tmp_path):
    first = ingest(chroma_path=tmp_path, model_name=MODEL)
    assert ingest(chroma_path=tmp_path, model_name=MODEL) == first
    found = search("deposit", 1000, chroma_path=tmp_path, model_name=MODEL)
    assert len(found) == first


def test_search_refuses_a_different_model(chroma_path):
    with pytest.raises(RuntimeError, match="not other/model"):
        search("rate", chroma_path=chroma_path, model_name="other/model")


def test_search_before_ingest_says_what_to_run(tmp_path):
    with pytest.raises(RuntimeError, match="rag.ingest"):
        search("rate", chroma_path=tmp_path, model_name=MODEL)


@pytest.mark.parametrize(("query", "k"), [("  ", 3), ("rate", 0)])
def test_search_validates_input(query, k):
    with pytest.raises(ValueError):
        search(query, k)
