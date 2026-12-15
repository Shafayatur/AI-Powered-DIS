from types import SimpleNamespace

import pytest

import app.extraction.llm as llm
from app.errors import ProcessingError
from app.extraction.fakes import FakeProvider
from app.extraction.llm import (
    GeminiProvider,
    LLMError,
    LLMNotConfiguredError,
    LLMRateLimitedError,
    LLMResponse,
)
from app.extraction.schema import LlmInvoiceExtraction


class StandInAPIError(Exception):
    def __init__(self, status_code: int, message: str = "request failed") -> None:
        super().__init__(message)
        self.code = status_code


class FakeModels:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = outcomes
        self.calls: list[dict[str, object]] = []

    def generate_content(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        outcome = self.outcomes[len(self.calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeClient:
    def __init__(self, outcomes: list[object]) -> None:
        self.models = FakeModels(outcomes)


def make_provider(
    outcomes: list[object],
    *,
    max_attempts: int = 4,
    min_interval_seconds: float = 0.0,
) -> tuple[GeminiProvider, FakeClient]:
    client = FakeClient(outcomes)
    provider = GeminiProvider(
        api_key="recognizable-fake-api-key",
        model="gemini-test",
        min_interval_seconds=min_interval_seconds,
        max_attempts=max_attempts,
        client=client,
    )
    return provider, client


def response(text: str = '{"total": {"value": "12.00"}}') -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        model_version=None,
        usage_metadata=SimpleNamespace(
            prompt_token_count=11,
            candidates_token_count=7,
        ),
    )


def test_gemini_provider_returns_text_and_usage_counts() -> None:
    provider, client = make_provider([response()])

    result = provider.generate_json(
        system_prompt="Extract the invoice.",
        user_prompt="Total: 12.00",
        response_model=LlmInvoiceExtraction,
    )

    assert result == LLMResponse(
        text='{"total": {"value": "12.00"}}',
        model="gemini-test",
        input_tokens=11,
        output_tokens=7,
    )
    call = client.models.calls[0]
    assert call["contents"] == "Total: 12.00"
    config = call["config"]
    assert config.system_instruction == "Extract the invoice."
    assert config.response_mime_type == "application/json"
    assert config.response_schema is LlmInvoiceExtraction


@pytest.mark.parametrize(
    ("api_key", "model", "expected_env"),
    [
        ("", "gemini-test", "GEMINI_API_KEY"),
        ("secret", "", "GEMINI_MODEL"),
    ],
)
def test_missing_configuration_names_required_environment_variable(
    api_key: str, model: str, expected_env: str
) -> None:
    with pytest.raises(LLMNotConfiguredError) as error:
        GeminiProvider(api_key=api_key, model=model, client=object())

    assert expected_env in error.value.message


def test_rate_limit_retries_with_exponential_backoff(monkeypatch) -> None:
    monkeypatch.setattr(llm, "_sleep", lambda delay: sleeps.append(delay))
    monkeypatch.setattr(llm.random, "uniform", lambda _start, _end: 0.05)
    sleeps: list[float] = []
    provider, client = make_provider(
        [StandInAPIError(429), StandInAPIError(429), response()],
        max_attempts=3,
    )

    result = provider.generate_json(
        system_prompt="Extract.",
        user_prompt="Invoice",
        response_model=LlmInvoiceExtraction,
    )

    assert result.text.startswith("{")
    assert len(client.models.calls) == 3
    assert sleeps == [1.05, 2.05]


def test_rate_limit_exhaustion_raises_rate_limited_error(monkeypatch) -> None:
    monkeypatch.setattr(llm, "_sleep", lambda _delay: None)
    provider, client = make_provider(
        [StandInAPIError(429) for _ in range(3)],
        max_attempts=3,
    )

    with pytest.raises(LLMRateLimitedError) as error:
        provider.generate_json(
            system_prompt="Extract.",
            user_prompt="Invoice",
            response_model=LlmInvoiceExtraction,
        )

    assert error.value.code == "LLM_RATE_LIMITED"
    assert len(client.models.calls) == 3


def test_server_error_is_retried(monkeypatch) -> None:
    monkeypatch.setattr(llm, "_sleep", lambda _delay: None)
    provider, client = make_provider(
        [StandInAPIError(500), response()],
        max_attempts=2,
    )

    result = provider.generate_json(
        system_prompt="Extract.",
        user_prompt="Invoice",
        response_model=LlmInvoiceExtraction,
    )

    assert result.text.startswith("{")
    assert len(client.models.calls) == 2


@pytest.mark.parametrize("status_code", [400, 401, 403, 404])
def test_authentication_errors_are_not_retried(
    status_code: int, monkeypatch
) -> None:
    monkeypatch.setattr(llm, "_sleep", lambda _delay: None)
    provider, client = make_provider(
        [StandInAPIError(status_code), response()],
        max_attempts=3,
    )

    with pytest.raises(LLMError) as error:
        provider.generate_json(
            system_prompt="Extract.",
            user_prompt="Invoice",
            response_model=LlmInvoiceExtraction,
        )

    assert error.value.code == "LLM_ERROR"
    assert error.value.retryable is False
    assert len(client.models.calls) == 1


def test_exhausted_server_error_is_retryable(monkeypatch) -> None:
    monkeypatch.setattr(llm, "_sleep", lambda _delay: None)
    provider, client = make_provider(
        [StandInAPIError(500), StandInAPIError(500)],
        max_attempts=2,
    )

    with pytest.raises(LLMError) as error:
        provider.generate_json(
            system_prompt="Extract.",
            user_prompt="Invoice",
            response_model=LlmInvoiceExtraction,
        )

    assert error.value.retryable is True
    assert len(client.models.calls) == 2


def test_throttle_requests_sleep_between_calls(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(llm, "_sleep", sleeps.append)
    monkeypatch.setattr(llm.time, "monotonic", lambda: 10.0)
    provider, _ = make_provider(
        [response(), response()],
        min_interval_seconds=1.0,
    )

    for _ in range(2):
        provider.generate_json(
            system_prompt="Extract.",
            user_prompt="Invoice",
            response_model=LlmInvoiceExtraction,
        )

    assert sleeps == [1.0]


def test_api_key_is_not_in_raised_error_message(monkeypatch) -> None:
    monkeypatch.setattr(llm, "_sleep", lambda _delay: None)
    secret = "recognizable-fake-api-key"
    provider, _ = make_provider(
        [StandInAPIError(500, f"server error included {secret}")],
        max_attempts=1,
    )

    with pytest.raises(LLMError) as error:
        provider.generate_json(
            system_prompt="Extract.",
            user_prompt="Invoice",
            response_model=LlmInvoiceExtraction,
        )

    assert secret not in error.value.message
    assert error.value.retryable is True


def test_fake_provider_returns_records_and_raises_in_order() -> None:
    expected_error = ProcessingError("TEST", "planned failure")
    provider = FakeProvider(
        [
            '{"total": {"value": "12.00"}}',
            LLMResponse("{}", "fake-model", 2, 1),
            expected_error,
        ]
    )

    first = provider.generate_json(
        system_prompt="system",
        user_prompt="first",
        response_model=LlmInvoiceExtraction,
    )
    second = provider.generate_json(
        system_prompt="system",
        user_prompt="second",
        response_model=LlmInvoiceExtraction,
    )
    assert first.text == '{"total": {"value": "12.00"}}'
    assert second.model == "fake-model"
    with pytest.raises(ProcessingError) as error:
        provider.generate_json(
            system_prompt="system",
            user_prompt="third",
            response_model=LlmInvoiceExtraction,
        )

    assert error.value is expected_error
    assert [call["user_prompt"] for call in provider.calls] == [
        "first",
        "second",
        "third",
    ]
    with pytest.raises(AssertionError):
        provider.generate_json(
            system_prompt="system",
            user_prompt="extra",
            response_model=LlmInvoiceExtraction,
        )
