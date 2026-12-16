"""Polling worker for document-processing jobs."""

import argparse
import logging
import os
import signal
import socket
import threading

from app.extraction.factory import get_provider
from app.extraction.llm import LLMProvider, LLMResponse
from pydantic import BaseModel
from app.search.embedder import Embedder, get_embedder
from app.services.processing import SessionFactory, run_next_job

logger = logging.getLogger(__name__)


class _LazyProvider:
    """Create and retain the configured provider only when first used."""

    def __init__(self) -> None:
        self._provider: LLMProvider | None = None

    def _get(self) -> LLMProvider:
        if self._provider is None:
            self._provider = get_provider()
        return self._provider

    @property
    def name(self) -> str:
        return self._get().name

    @property
    def model(self) -> str:
        return self._get().model

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> LLMResponse:
        return self._get().generate_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        )


def run_worker(
    *,
    poll_interval: float = 2.0,
    once: bool = False,
    worker_id: str | None = None,
    stop_event: threading.Event | None = None,
    provider: LLMProvider | None = None,
    embedder: Embedder | None = None,
    session_factory: SessionFactory | None = None,
) -> None:
    """Poll for jobs until stopped, or process one polling cycle."""
    event = stop_event if stop_event is not None else threading.Event()
    resolved_worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
    resolved_provider = provider if provider is not None else _LazyProvider()
    embedder_initialized = embedder is not None
    resolved_embedder = embedder

    while not event.is_set():
        if not embedder_initialized:
            resolved_embedder = get_embedder()
            embedder_initialized = True
        try:
            outcome = run_next_job(
                provider=resolved_provider,
                embedder=resolved_embedder,
                session_factory=session_factory,
                worker_id=resolved_worker_id,
            )
        except Exception as error:
            logger.error("run_next_job raised %s", type(error).__name__)
            if once:
                return
            event.wait(poll_interval)
            continue
        if once:
            return
        if outcome is None:
            event.wait(poll_interval)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the document processing worker.")
    parser.add_argument("--once", action="store_true", help="Poll at most once.")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    stop_event = threading.Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    run_worker(
        poll_interval=args.poll_interval,
        once=args.once,
        stop_event=stop_event,
    )


if __name__ == "__main__":
    main()
