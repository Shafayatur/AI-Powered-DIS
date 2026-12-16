import hashlib
import logging
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy.orm import Session

from app.db.models import Document
from app.db.repository import create_document
from app.extraction.fakes import FakeProvider
from app.extraction.llm import LLMProvider
from app.processing.models import FileType
from app.processing.upload import StoredFile
from app.search.fakes import FakeEmbedder
from app import worker as worker_module
from app.worker import run_worker

pytestmark = pytest.mark.db


def build_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    lines = [
        "INVOICE #A-1001",
        "Date: 2026-12-01",
        "Supplier: Acme Ltd",
        "Customer: Beta Corp",
        "Widget 11 x 100.00 = 1,100.00",
        "Subtotal: 1,100.00",
        "Tax: 150.00",
        "Total: 1,250.00 USD",
    ]
    for index, line in enumerate(lines):
        page.insert_text((50, 50 + index * 28), line, fontsize=12)
    doc.save(path)
    doc.close()


def reply() -> str:
    return (
        '{"invoice_number":{"value":"A-1001","certainty":"high","evidence":"INVOICE #A-1001"},'
        '"invoice_date":{"value":"2026-12-01","certainty":"high","evidence":"Date: 2026-12-01"},'
        '"supplier_name":{"value":"Acme Ltd","certainty":"high","evidence":"Supplier: Acme Ltd"},'
        '"customer_name":{"value":"Beta Corp","certainty":"high","evidence":"Customer: Beta Corp"},'
        '"subtotal":{"value":"1,100.00","certainty":"high","evidence":"Subtotal: 1,100.00"},'
        '"tax":{"value":"150.00","certainty":"high","evidence":"Tax: 150.00"},'
        '"total":{"value":"1,250.00","certainty":"high","evidence":"Total: 1,250.00 USD"},'
        '"currency":{"value":"USD","certainty":"high","evidence":"USD"},'
        '"line_items":[{"description":"Widget","quantity":"11","unit_price":"100.00","amount":"1,100.00"}]}'
    )


def setup_document(db_session: Session, path: Path) -> Document:
    contents = path.read_bytes()
    stored = StoredFile(
        file_id=uuid.uuid4().hex,
        stored_path=path,
        original_filename=path.name,
        file_type=FileType.pdf,
        extension="pdf",
        size_bytes=len(contents),
        sha256=hashlib.sha256(contents).hexdigest(),
    )
    document = create_document(db_session, stored)
    db_session.commit()
    return document


def session_factory_for(db_engine):
    @contextmanager
    def factory():
        session = Session(db_engine, expire_on_commit=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return factory


def test_worker_once_processes_one_document(db_session: Session, db_engine, tmp_path: Path) -> None:
    path = tmp_path / "worker.pdf"
    build_pdf(path)
    document = setup_document(db_session, path)
    provider = FakeProvider([reply()])

    run_worker(
        once=True,
        provider=provider,
        embedder=FakeEmbedder(dim=384),
        session_factory=session_factory_for(db_engine),
        worker_id="worker-test",
    )

    db_session.expire_all()
    stored = db_session.get(Document, document.id)
    assert stored is not None
    assert stored.status == "processed"
    assert len(provider.calls) == 1


def test_worker_once_without_jobs_returns_immediately(db_engine) -> None:
    provider = FakeProvider([])
    run_worker(
        once=True,
        provider=provider,
        session_factory=session_factory_for(db_engine),
    )
    assert provider.calls == []


def test_worker_stops_before_processing_when_event_is_set(
    db_engine,
    tmp_path: Path,
) -> None:
    import threading

    event = threading.Event()
    event.set()
    provider = FakeProvider([])
    run_worker(
        provider=provider,
        stop_event=event,
        session_factory=session_factory_for(db_engine),
    )
    assert provider.calls == []


def test_worker_reuses_one_lazily_created_provider_for_all_jobs(
    db_session: Session,
    db_engine,
    tmp_path: Path,
    monkeypatch,
) -> None:
    document_ids = []
    for index in range(3):
        path = tmp_path / f"worker-{index}.pdf"
        build_pdf(path)
        document_ids.append(setup_document(db_session, path).id)

    provider = FakeProvider([reply(), reply(), reply()])
    embedder = FakeEmbedder(dim=384)
    factory_calls = 0
    embedder_factory_calls = 0

    def counting_factory() -> LLMProvider:
        nonlocal factory_calls
        factory_calls += 1
        return provider

    monkeypatch.setattr(worker_module, "get_provider", counting_factory)
    def counting_embedder_factory():
        nonlocal embedder_factory_calls
        embedder_factory_calls += 1
        return embedder

    monkeypatch.setattr(worker_module, "get_embedder", counting_embedder_factory)
    real_run_next_job = worker_module.run_next_job
    providers_used = []
    embedders_used = []

    def recording_run_next_job(**kwargs):
        providers_used.append(kwargs["provider"])
        embedders_used.append(kwargs["embedder"])
        return real_run_next_job(**kwargs)

    monkeypatch.setattr(worker_module, "run_next_job", recording_run_next_job)

    class StopAfterIdle(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            self.set()
            return True

    run_worker(
        poll_interval=0.01,
        stop_event=StopAfterIdle(),
        session_factory=session_factory_for(db_engine),
    )

    db_session.expire_all()
    assert factory_calls == 1
    assert embedder_factory_calls == 1
    assert len(provider.calls) == 3
    assert len(providers_used) == 4
    assert all(item is providers_used[0] for item in providers_used)
    assert all(item is embedder for item in embedders_used)
    assert all(db_session.get(Document, document_id).status == "processed" for document_id in document_ids)


def test_worker_logs_run_failure_and_continues_until_stopped(
    monkeypatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0
    waits: list[float | None] = []

    class ObservedStopEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(timeout)
            return super().wait(timeout)

    stop_event = ObservedStopEvent()

    def fail_once_then_stop(**_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("sensitive exception details")
        stop_event.set()
        return None

    monkeypatch.setattr(worker_module, "run_next_job", fail_once_then_stop)
    caplog.set_level(logging.ERROR, logger="app.worker")
    run_worker(
        poll_interval=0.01,
        stop_event=stop_event,
    )

    assert calls == 2
    assert waits == [0.01, 0.01]
    assert "RuntimeError" in caplog.text
    assert "sensitive exception details" not in caplog.text


def test_worker_once_returns_after_run_failure(monkeypatch) -> None:
    calls = 0

    def fail(**_kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("planned failure")

    monkeypatch.setattr(worker_module, "run_next_job", fail)

    run_worker(once=True, poll_interval=0.01)

    assert calls == 1
