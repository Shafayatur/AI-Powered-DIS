from pydantic import BaseModel

from app.extraction.cache import CachedProvider
from app.extraction.llm import LLMResponse


class SchemaOne(BaseModel):
    value: str | None = None


class SchemaTwo(BaseModel):
    other: int | None = None


class InnerProvider:
    name = "test"
    model = "model-a"

    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self.responses = responses
        self.calls = 0

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> LLMResponse:
        self.calls += 1
        response = self.responses[self.calls - 1]
        if isinstance(response, Exception):
            raise response
        return response


def test_miss_then_hit_and_counters(tmp_path) -> None:
    inner = InnerProvider(
        [LLMResponse("{}", "model-a", 10, 5)]
    )
    provider = CachedProvider(inner, tmp_path)

    first = provider.generate_json(
        system_prompt="Extract",
        user_prompt="Invoice",
        response_model=SchemaOne,
    )
    second = provider.generate_json(
        system_prompt="Extract",
        user_prompt="Invoice",
        response_model=SchemaOne,
    )

    assert first.text == second.text == "{}"
    assert inner.calls == 1
    assert provider.misses == 1
    assert provider.hits == 1


def test_prompt_model_and_schema_produce_different_keys(tmp_path) -> None:
    inner = InnerProvider(
        [
            LLMResponse('{"one": 1}', "model-a", 1, 1),
            LLMResponse('{"two": 2}', "model-a", 1, 1),
            LLMResponse('{"three": 3}', "model-a", 1, 1),
            LLMResponse('{"four": 4}', "model-b", 1, 1),
        ]
    )
    provider = CachedProvider(inner, tmp_path)

    provider.generate_json(
        system_prompt="System",
        user_prompt="One",
        response_model=SchemaOne,
    )
    provider.generate_json(
        system_prompt="System",
        user_prompt="Two",
        response_model=SchemaOne,
    )
    provider.generate_json(
        system_prompt="System",
        user_prompt="One",
        response_model=SchemaTwo,
    )
    inner.model = "model-b"
    provider.model = "model-b"
    provider.generate_json(
        system_prompt="System",
        user_prompt="One",
        response_model=SchemaOne,
    )

    assert inner.calls == 4
    assert provider.misses == 4


def test_corrupted_cache_is_miss_and_overwritten(tmp_path) -> None:
    inner = InnerProvider([LLMResponse('{"fixed": true}', "model-a", 3, 2)])
    provider = CachedProvider(inner, tmp_path)
    cache_path = provider._cache_path(
        system_prompt="Extract",
        user_prompt="Invoice",
        response_model=SchemaOne,
    )
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text("{corrupted", encoding="utf-8")

    result = provider.generate_json(
        system_prompt="Extract",
        user_prompt="Invoice",
        response_model=SchemaOne,
    )

    assert result.text == '{"fixed": true}'
    assert inner.calls == 1
    assert provider.misses == 1
    assert '"text"' in cache_path.read_text(encoding="utf-8")


def test_exceptions_and_empty_text_are_not_cached(tmp_path) -> None:
    inner = InnerProvider(
        [
            RuntimeError("failure"),
            LLMResponse("", "model-a", 1, 0),
            LLMResponse("", "model-a", 1, 0),
            LLMResponse('{"ok": true}', "model-a", 2, 1),
        ]
    )
    provider = CachedProvider(inner, tmp_path)

    try:
        provider.generate_json(
            system_prompt="System",
            user_prompt="Failure",
            response_model=SchemaOne,
        )
    except RuntimeError:
        pass

    provider.generate_json(
        system_prompt="System",
        user_prompt="Empty",
        response_model=SchemaOne,
    )
    provider.generate_json(
        system_prompt="System",
        user_prompt="Empty",
        response_model=SchemaOne,
    )
    provider.generate_json(
        system_prompt="System",
        user_prompt="Success",
        response_model=SchemaOne,
    )

    assert inner.calls == 4
    assert provider.misses == 4
    assert provider.hits == 0


def test_second_provider_and_no_temp_files(tmp_path) -> None:
    first_inner = InnerProvider([LLMResponse('{"cached": true}', "model-a", 4, 3)])
    first = CachedProvider(first_inner, tmp_path)
    first.generate_json(
        system_prompt="Extract",
        user_prompt="Invoice",
        response_model=SchemaOne,
    )

    second_inner = InnerProvider([])
    second = CachedProvider(second_inner, tmp_path)
    result = second.generate_json(
        system_prompt="Extract",
        user_prompt="Invoice",
        response_model=SchemaOne,
    )

    assert result.text == '{"cached": true}'
    assert second_inner.calls == 0
    assert second.hits == 1
    assert not [path for path in tmp_path.iterdir() if path.suffix == ".tmp"]


def test_discard_forces_the_inner_provider_next_time(tmp_path) -> None:
    inner = InnerProvider(
        [
            LLMResponse('{"first": true}', "model-a", 1, 1),
            LLMResponse('{"second": true}', "model-a", 2, 2),
        ]
    )
    provider = CachedProvider(inner, tmp_path)
    kwargs = {
        "system_prompt": "Extract",
        "user_prompt": "Invoice",
        "response_model": SchemaOne,
    }

    first = provider.generate_json(**kwargs)
    provider.discard(**kwargs)
    second = provider.generate_json(**kwargs)

    assert first.text == '{"first": true}'
    assert second.text == '{"second": true}'
    assert inner.calls == 2
