"""Filesystem cache for successful LLM JSON responses."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from pydantic import BaseModel

from app.extraction.llm import LLMProvider, LLMResponse


class CachedProvider:
    """Cache responses from an inner LLM provider."""

    def __init__(self, inner: LLMProvider, cache_dir: Path) -> None:
        self.inner = inner
        self.cache_dir = cache_dir
        self.name = inner.name
        self.model = inner.model
        self.hits = 0
        self.misses = 0

    def discard(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> None:
        """Remove the cache entry for one exact request."""
        cache_path = self._cache_path(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        )
        try:
            cache_path.unlink(missing_ok=True)
        except OSError:
            pass

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> LLMResponse:
        cache_path = self._cache_path(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        )
        cached = self._read(cache_path)
        if cached is not None:
            self.hits += 1
            return cached

        self.misses += 1
        response = self.inner.generate_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        )
        if response.text:
            self._write(cache_path, response)
        return response

    def _cache_path(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> Path:
        payload = {
            "name": self.inner.name,
            "model": self.inner.model,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "response_schema": response_model.model_json_schema(),
        }
        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{key}.json"

    def _read(self, cache_path: Path) -> LLMResponse | None:
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return LLMResponse(
                text=data["text"],
                model=data["model"],
                input_tokens=data["input_tokens"],
                output_tokens=data["output_tokens"],
            )
        except (
            OSError,
            UnicodeDecodeError,
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ):
            return None

    def _write(self, cache_path: Path, response: LLMResponse) -> None:
        temp_path: Path | None = None
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=cache_path.parent,
                prefix=f".{cache_path.stem}.",
                suffix=".tmp",
                delete=False,
            ) as temp_file:
                temp_path = Path(temp_file.name)
                json.dump(
                    {
                        "text": response.text,
                        "model": response.model,
                        "input_tokens": response.input_tokens,
                        "output_tokens": response.output_tokens,
                    },
                    temp_file,
                    ensure_ascii=False,
                )
                temp_file.flush()
                os.fsync(temp_file.fileno())
            os.replace(temp_path, cache_path)
            temp_path = None
        except OSError:
            pass
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass
