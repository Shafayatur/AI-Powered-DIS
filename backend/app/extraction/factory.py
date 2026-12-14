"""Provider construction for extraction services."""

from app.config import Settings, get_settings
from app.extraction.cache import CachedProvider
from app.extraction.llm import GeminiProvider, LLMProvider


def get_provider(
    settings: Settings | None = None,
    use_cache: bool | None = None,
) -> LLMProvider:
    """Build the configured provider, optionally with response caching."""
    resolved_settings = settings if settings is not None else get_settings()
    resolved_use_cache = (
        resolved_settings.llm_cache_enabled
        if use_cache is None
        else use_cache
    )

    provider = GeminiProvider(
        api_key=resolved_settings.gemini_api_key,
        model=resolved_settings.gemini_model,
        min_interval_seconds=resolved_settings.gemini_min_interval_seconds,
    )

    # Other providers can be added here later.
    if resolved_use_cache:
        return CachedProvider(provider, resolved_settings.llm_cache_dir)
    return provider
