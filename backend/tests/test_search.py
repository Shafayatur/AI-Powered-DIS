import math
import os
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.config import Settings
from app.extraction.schema import InvoiceExtraction, LineItem
from app.search.cards import build_document_card
from app.search.embedder import (
    EmbeddingError,
    FastEmbedEmbedder,
    get_embedder,
)
from app.search.fakes import FakeEmbedder
from app.search.service import _keyword_search


def test_document_card_formats_known_invoice_fields_and_excerpt() -> None:
    invoice = InvoiceExtraction(
        invoice_number="INV-10",
        invoice_date="2026-12-15",
        supplier_name="Northstar",
        customer_name="Acme",
        total="1250.00",
        currency="USD",
        line_items=[LineItem(description=" Chairs ")],
        warnings=["Model note: totals were confirmed"],
    )

    card = build_document_card(invoice, "  Invoice   is for office chairs. ")

    assert card == (
        "Invoice INV-10 issued by Northstar to Acme on 2026-12-15.\n"
        "Total 1250.00 USD.\n"
        "Items: Chairs\n"
        "Notes: Model note: totals were confirmed\n"
        "Excerpt: Invoice is for office chairs."
    )


def test_document_card_skips_missing_fields_caps_items_and_truncates() -> None:
    invoice = InvoiceExtraction(
        supplier_name="Only supplier",
        line_items=[
            LineItem(description=f"item {index}")
            for index in range(25)
        ],
    )

    card = build_document_card(invoice, max_chars=35)

    assert len(card) == 35
    assert "None" not in card
    assert card.startswith("Issued by Only supplier.")
    full_card = build_document_card(invoice)
    assert "item 19" in full_card
    assert "item 20" not in full_card


def test_empty_document_card_is_empty() -> None:
    assert build_document_card(InvoiceExtraction()) == ""


def test_fake_embedder_is_stable_normalized_and_uses_shared_words() -> None:
    first = FakeEmbedder(dim=128)
    second = FakeEmbedder(dim=128)
    texts = [
        "invoice for office chairs",
        "furniture purchase invoice",
        "cloud hosting subscription",
    ]
    vectors = first.embed_documents(texts)
    assert vectors == second.embed_documents(texts)
    assert all(math.isclose(math.sqrt(sum(v * v for v in vector)), 1.0) for vector in vectors)

    def cosine(left: list[float], right: list[float]) -> float:
        return sum(a * b for a, b in zip(left, right, strict=True))

    assert cosine(vectors[0], vectors[1]) > cosine(vectors[0], vectors[2])
    assert first.embed_query("   ") == [1.0] + [0.0] * 127


def test_fastembed_is_lazy_normalizes_and_uses_query_embed(monkeypatch) -> None:
    calls = []

    class FakeTextEmbedding:
        def __init__(self, *, model_name: str, cache_dir: str):
            calls.append(("init", model_name, cache_dir))

        def embed(self, texts):
            calls.append(("embed", texts))
            return [[3, 4] for _ in texts]

        def query_embed(self, query):
            calls.append(("query_embed", query))
            return [[0, 2]]

    monkeypatch.setitem(
        __import__("sys").modules,
        "fastembed",
        type("FastEmbedModule", (), {"TextEmbedding": FakeTextEmbedding}),
    )
    embedder = FastEmbedEmbedder("test-model", dim=2)
    assert calls == []
    assert embedder.embed_documents(["private text"]) == [[0.6, 0.8]]
    assert embedder.embed_query("private query") == [0.0, 1.0]
    assert calls == [
        ("init", "test-model", str(embedder.cache_dir)),
        ("embed", ["private text"]),
        ("query_embed", "private query"),
    ]


def test_fastembed_failures_are_generic_and_dimension_is_checked(
    monkeypatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class BrokenTextEmbedding:
        def __init__(self, *, model_name: str, cache_dir: str):
            pass

        def embed(self, _texts):
            raise RuntimeError("sensitive source text")

    monkeypatch.setitem(
        __import__("sys").modules,
        "fastembed",
        type("FastEmbedModule", (), {"TextEmbedding": BrokenTextEmbedding}),
    )
    caplog.set_level("WARNING", logger="app.search.embedder")
    with pytest.raises(EmbeddingError) as error:
        FastEmbedEmbedder("test-model", dim=2).embed_documents(["secret"])
    assert error.value.code == "EMBEDDING_FAILED"
    assert "secret" not in error.value.message
    assert "RuntimeError" in caplog.text
    assert "sensitive source text" not in caplog.text

    class WrongDimensionEmbedding:
        def __init__(self, *, model_name: str, cache_dir: str):
            pass

        def embed(self, _texts):
            return [[1.0]]

    monkeypatch.setitem(
        __import__("sys").modules,
        "fastembed",
        type("FastEmbedModule", (), {"TextEmbedding": WrongDimensionEmbedding}),
    )
    with pytest.raises(EmbeddingError):
        FastEmbedEmbedder("test-model", dim=2).embed_documents(["test"])


def test_keyword_query_uses_inline_regconfig_and_headlines_only_outer_best_page() -> None:
    class CapturingSession:
        statement = None

        def execute(self, statement):
            self.statement = statement
            return []

    session = CapturingSession()
    _keyword_search(session, "invoice", None)
    sql = str(session.statement.compile(dialect=postgresql.dialect()))

    assert "to_tsvector('simple'::regconfig" in sql
    assert "websearch_to_tsquery('simple'::regconfig" in sql
    assert "ts_headline('simple'::regconfig" in sql
    assert sql.count("ts_headline(") == 1


def test_backfill_embedding_error_prints_message_and_exits_nonzero(
    monkeypatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import backfill_embeddings

    document_id = uuid4()

    class FakeSession:
        def get(self, *_args):
            return SimpleNamespace(original_filename="invoice.pdf")

        def scalar(self, *_args):
            return SimpleNamespace(id=uuid4(), result={})

        def scalars(self, *_args):
            return SimpleNamespace(all=lambda: ["invoice text"])

    @contextmanager
    def fake_get_session():
        yield FakeSession()

    class BrokenEmbedder:
        name = "broken"

        def embed_documents(self, _texts):
            raise EmbeddingError()

    monkeypatch.setattr(backfill_embeddings, "get_session", fake_get_session)
    monkeypatch.setattr(
        backfill_embeddings.repository,
        "documents_needing_embeddings",
        lambda *_args: [document_id],
    )
    monkeypatch.setattr(
        backfill_embeddings,
        "get_embedder",
        lambda: BrokenEmbedder(),
    )

    assert backfill_embeddings.main() == 1
    assert "Embedding backfill failed" in capsys.readouterr().err


def test_get_embedder_returns_none_when_disabled() -> None:
    settings = Settings(_env_file=None, embeddings_enabled=False)
    assert get_embedder(settings) is None


@pytest.mark.embedding
@pytest.mark.skipif(
    os.environ.get("RUN_REAL_EMBEDDINGS") != "1",
    reason="set RUN_REAL_EMBEDDINGS=1 to run the real FastEmbed model test",
)
def test_real_fastembed_similarity_and_vector_norm() -> None:
    embedder = FastEmbedEmbedder(dim=384)
    vectors = embedder.embed_documents(
        [
            "invoice for office chairs",
            "furniture purchase bill",
            "cloud hosting subscription",
        ]
    )
    assert all(len(vector) == 384 for vector in vectors)
    assert all(
        math.isclose(math.sqrt(sum(value * value for value in vector)), 1.0, rel_tol=1e-6)
        for vector in vectors
    )

    def cosine(left: list[float], right: list[float]) -> float:
        return sum(a * b for a, b in zip(left, right, strict=True))

    assert cosine(vectors[0], vectors[1]) > cosine(vectors[0], vectors[2])
