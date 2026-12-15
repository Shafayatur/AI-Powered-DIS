import random
import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol, cast

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.config import get_settings
from app.errors import ProcessingError

_sleep = time.sleep


class LLMNotConfiguredError(ProcessingError):
    def __init__(
        self,
        message: str = "The language model provider is not configured.",
    ) -> None:
        super().__init__("LLM_NOT_CONFIGURED", message)


class LLMRateLimitedError(ProcessingError):
    def __init__(
        self,
        message: str = "The language model is rate limited; please try again later.",
    ) -> None:
        super().__init__("LLM_RATE_LIMITED", message)


class LLMError(ProcessingError):
    def __init__(
        self,
        message: str = "The language model request failed.",
        *,
        retryable: bool = True,
    ) -> None:
        super().__init__("LLM_ERROR", message)
        self.retryable = retryable


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


class LLMProvider(Protocol):
    name: str
    model: str

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> LLMResponse: ...


class _ModelsClient(Protocol):
    def generate_content(
        self,
        *,
        model: str,
        contents: str,
        config: types.GenerateContentConfig,
    ) -> Any: ...


class _GeminiClient(Protocol):
    models: _ModelsClient


class GeminiProvider:
    """Generate structured responses through the Gemini API."""

    name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        min_interval_seconds: float | None = None,
        max_attempts: int = 4,
        timeout_seconds: float = 60,
        client: object | None = None,
    ) -> None:
        self._api_key = (
            api_key if api_key is not None else get_settings().gemini_api_key
        )
        self.model = model if model is not None else get_settings().gemini_model
        self.min_interval_seconds = (
            min_interval_seconds
            if min_interval_seconds is not None
            else get_settings().gemini_min_interval_seconds
        )

        if not self._api_key:
            raise LLMNotConfiguredError(
                "Set GEMINI_API_KEY in the backend .env file to configure Gemini."
            )
        if not self.model:
            raise LLMNotConfiguredError(
                "Set GEMINI_MODEL in the backend .env file to configure Gemini."
            )

        self.max_attempts = max_attempts
        self._last_call_time: float | None = None
        self._throttle_lock = threading.Lock()

        if client is None:
            try:
                client = genai.Client(
                    api_key=self._api_key,
                    http_options=types.HttpOptions(
                        timeout=int(timeout_seconds * 1000)
                    ),
                )
            except Exception as error:
                raise LLMError(self._short_error(error)) from None
        self._client = cast(_GeminiClient, client)

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> LLMResponse:
        """Request JSON output conforming to a Pydantic response model."""
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=response_model,
            temperature=0,
        )
        response = self._generate_with_retries(user_prompt, config)

        text = getattr(response, "text", None)
        usage = getattr(response, "usage_metadata", None)
        model = (
            getattr(response, "model", None)
            or getattr(response, "model_version", None)
            or self.model
        )
        return LLMResponse(
            text="" if text is None else text,
            model=model or self.model,
            input_tokens=getattr(usage, "prompt_token_count", None),
            output_tokens=getattr(usage, "candidates_token_count", None),
        )

    def _generate_with_retries(
        self,
        user_prompt: str,
        config: types.GenerateContentConfig,
    ) -> Any:
        for attempt in range(self.max_attempts):
            self._wait_for_interval()
            try:
                return self._client.models.generate_content(
                    model=self.model,
                    contents=user_prompt,
                    config=config,
                )
            except Exception as error:
                status_code = _status_code(error)
                if status_code in (400, 401, 403, 404):
                    raise LLMError(
                        _non_retryable_message(status_code),
                        retryable=False,
                    ) from None

                retryable = (
                    status_code == 429
                    or (status_code is not None and 500 <= status_code < 600)
                    or _is_transient_transport_error(error)
                )
                if not retryable:
                    raise LLMError(self._short_error(error)) from None

                if attempt + 1 == self.max_attempts:
                    if status_code == 429:
                        raise LLMRateLimitedError() from None
                    raise LLMError(self._short_error(error)) from None

                delay = min(30.0, float(2**attempt)) + random.uniform(0, 0.1)
                _sleep(delay)

        raise LLMError("The language model request failed without an attempt.")

    def _wait_for_interval(self) -> None:
        if self.min_interval_seconds <= 0:
            return
        with self._throttle_lock:
            now = time.monotonic()
            if self._last_call_time is not None:
                remaining = self.min_interval_seconds - (
                    now - self._last_call_time
                )
                if remaining > 0:
                    _sleep(remaining)
                    now = time.monotonic()
            self._last_call_time = now

    def _short_error(self, error: Exception) -> str:
        lines = str(error).strip().splitlines()
        message = lines[0] if lines else type(error).__name__
        if self._api_key:
            message = message.replace(self._api_key, "[REDACTED]")
        return message[:200]


def _status_code(error: BaseException) -> int | None:
    """Extract an HTTP status from an SDK or stand-in exception."""
    response = getattr(error, "response", None)
    candidates: list[object] = []
    if isinstance(error, errors.APIError):
        candidates.append(error.code)
    candidates.extend(
        (
            getattr(error, "code", None),
            getattr(error, "status_code", None),
            getattr(response, "status_code", None),
        )
    )
    for candidate in candidates:
        if not isinstance(candidate, (int, str)):
            continue
        try:
            status_code = int(candidate)
        except (TypeError, ValueError, OverflowError):
            continue
        if 100 <= status_code <= 599:
            return status_code
    return None


def _is_transient_transport_error(error: Exception) -> bool:
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    transient_names = {
        "APIConnectionError",
        "APITimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "NetworkError",
        "PoolTimeout",
        "ReadTimeout",
        "TimeoutException",
        "WriteTimeout",
    }
    return any(
        error_type.__name__ in transient_names
        for error_type in type(error).__mro__
    )


def _non_retryable_message(status_code: int) -> str:
    messages = {
        400: "Gemini rejected the request. Check the prompt and response schema.",
        401: "Gemini authentication failed. Check GEMINI_API_KEY.",
        403: "Gemini access was denied. Check the API key permissions.",
        404: "The configured model was not found. Check GEMINI_MODEL.",
    }
    return messages[status_code]
