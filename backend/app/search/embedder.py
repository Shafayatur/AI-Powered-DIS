"""Lazy text embedding providers."""

import math
import logging
import threading
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.config import Settings, get_settings
from app.errors import ProcessingError

logger = logging.getLogger(__name__)


class EmbeddingError(ProcessingError):
    def __init__(self) -> None:
        super().__init__("EMBEDDING_FAILED", "Could not create document embeddings.")


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedEmbedder:
    """FastEmbed adapter that initializes its model only on first use."""

    def __init__(
        self,
        model_name: str | None = None,
        dim: int | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        settings = get_settings()
        self.name = model_name or settings.embedding_model
        self.dim = dim if dim is not None else settings.embedding_dim
        self.cache_dir = (
            cache_dir.expanduser() if cache_dir is not None else settings.embedding_cache_dir
        )
        self._model: object | None = None
        self._model_lock = threading.Lock()

    def _get_model(self) -> object:
        if self._model is None:
            with self._model_lock:
                if self._model is None:
                    try:
                        from fastembed import TextEmbedding

                        self._model = TextEmbedding(
                            model_name=self.name,
                            cache_dir=str(self.cache_dir),
                        )
                    except Exception as error:
                        logger.warning(
                            "FastEmbed initialization failed exception_type=%s",
                            type(error).__name__,
                        )
                        raise EmbeddingError() from None
        return self._model

    def _normalize_vectors(self, vectors: object) -> list[list[float]]:
        try:
            converted = []
            for vector in vectors:  # type: ignore[union-attr]
                values = vector.tolist() if hasattr(vector, "tolist") else vector
                normalized = [float(value) for value in values]
                if len(normalized) != self.dim:
                    raise ValueError("unexpected embedding dimension")
                norm = math.sqrt(sum(value * value for value in normalized))
                if norm == 0:
                    raise ValueError("zero-length embedding")
                converted.append([value / norm for value in normalized])
            return converted
        except Exception as error:
            logger.warning(
                "FastEmbed vector normalization failed exception_type=%s",
                type(error).__name__,
            )
            raise EmbeddingError() from None

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            model = self._get_model()
            vectors = model.embed(texts)  # type: ignore[attr-defined]
            result = self._normalize_vectors(vectors)
            if len(result) != len(texts):
                raise EmbeddingError()
            return result
        except EmbeddingError:
            raise
        except Exception as error:
            logger.warning(
                "FastEmbed document embedding failed exception_type=%s",
                type(error).__name__,
            )
            raise EmbeddingError() from None

    def embed_query(self, text: str) -> list[float]:
        try:
            model = self._get_model()
            query_embed = getattr(model, "query_embed", None)
            vectors = query_embed(text) if callable(query_embed) else model.embed(text)  # type: ignore[attr-defined]
            result = self._normalize_vectors(vectors)
            if len(result) != 1:
                raise EmbeddingError()
            return result[0]
        except EmbeddingError:
            raise
        except Exception as error:
            logger.warning(
                "FastEmbed query embedding failed exception_type=%s",
                type(error).__name__,
            )
            raise EmbeddingError() from None


@lru_cache(maxsize=None)
def _cached_embedder(
    model_name: str,
    dim: int,
    cache_dir: Path,
) -> FastEmbedEmbedder:
    return FastEmbedEmbedder(model_name=model_name, dim=dim, cache_dir=cache_dir)


def get_embedder(settings: Settings | None = None) -> Embedder | None:
    resolved = settings if settings is not None else get_settings()
    if not resolved.embeddings_enabled:
        return None
    return _cached_embedder(
        resolved.embedding_model,
        resolved.embedding_dim,
        resolved.embedding_cache_dir,
    )
