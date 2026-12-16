"""Backfill document search embeddings in batches of 16."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select

from app.db import repository
from app.db.models import Document, DocumentPage, Extraction
from app.db.session import get_session
from app.extraction.schema import InvoiceExtraction
from app.search.cards import build_document_card
from app.search.embedder import EmbeddingError, get_embedder

BATCH_SIZE = 16


def backfill_embeddings() -> int:
    embedder = get_embedder()
    if embedder is None:
        print("Created 0 document embeddings.")
        return 0

    created = 0
    while True:
        with get_session() as session:
            document_ids = repository.documents_needing_embeddings(
                session,
                embedder.name,
                BATCH_SIZE,
            )
            work: list[tuple[str, str, str]] = []
            for document_id in document_ids:
                document = session.get(Document, document_id)
                extraction = session.scalar(
                    select(Extraction).where(
                        Extraction.document_id == document_id,
                        Extraction.is_current.is_(True),
                    )
                )
                if document is None or extraction is None:
                    continue
                pages = session.scalars(
                    select(DocumentPage.text)
                    .where(DocumentPage.document_id == document_id)
                    .order_by(DocumentPage.page_number)
                ).all()
                card_text = build_document_card(
                    InvoiceExtraction.model_validate(extraction.result),
                    "\n\n".join(pages),
                )
                work.append((str(document_id), str(extraction.id), card_text))

        if not work:
            break
        vectors = embedder.embed_documents([item[2] for item in work])
        with get_session() as session:
            for (document_id, extraction_id, card_text), vector in zip(
                work,
                vectors,
                strict=True,
            ):
                repository.upsert_embedding(
                    session,
                    document_id,
                    extraction_id,
                    embedder.name,
                    card_text,
                    vector,
                )
        created += len(work)

    print(f"Created {created} document embeddings.")
    return created


def main() -> int:
    try:
        backfill_embeddings()
    except EmbeddingError:
        print(
            "Embedding backfill failed; model embeddings could not be generated.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
