import pytest

from app.config import Settings
from app.extraction.cache import CachedProvider
from app.extraction.llm import GeminiProvider, LLMNotConfiguredError
from app.extraction.factory import get_provider


def test_factory_returns_cached_gemini_provider() -> None:
    settings = Settings(
        _env_file=None,
        gemini_api_key="test-key",
        gemini_model="gemini-test",
    )

    provider = get_provider(settings=settings, use_cache=True)

    assert isinstance(provider, CachedProvider)
    assert isinstance(provider.inner, GeminiProvider)
    assert provider.name == "gemini"
    assert provider.model == "gemini-test"


def test_factory_returns_plain_gemini_provider() -> None:
    settings = Settings(
        _env_file=None,
        gemini_api_key="test-key",
        gemini_model="gemini-test",
    )

    provider = get_provider(settings=settings, use_cache=False)

    assert isinstance(provider, GeminiProvider)
    assert not isinstance(provider, CachedProvider)


@pytest.mark.parametrize(
    ("api_key", "model"),
    [
        ("", "gemini-test"),
        ("test-key", ""),
    ],
)
def test_factory_missing_configuration_propagates(
    api_key: str,
    model: str,
) -> None:
    settings = Settings(
        _env_file=None,
        gemini_api_key=api_key,
        gemini_model=model,
    )

    with pytest.raises(LLMNotConfiguredError):
        get_provider(settings=settings)
