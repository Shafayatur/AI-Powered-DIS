from pathlib import Path

from app.config import REPOSITORY_ROOT, Settings


ENVIRONMENT_VARIABLES = (
    "DATABASE_URL",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_MIN_INTERVAL_SECONDS",
    "API_KEY",
    "UPLOAD_DIR",
    "LLM_CACHE_ENABLED",
    "LLM_CACHE_DIR",
    "LLM_CHUNK_CHARS",
    "MAX_UPLOAD_MB",
    "EMBEDDINGS_ENABLED",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIM",
    "EMBEDDING_CACHE_DIR",
    "SEARCH_MIN_SIMILARITY",
)


def clear_settings_environment(monkeypatch) -> None:
    for name in ENVIRONMENT_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def test_settings_defaults_when_environment_is_absent(monkeypatch) -> None:
    clear_settings_environment(monkeypatch)

    settings = Settings(_env_file=None)

    assert settings.database_url == "postgresql+psycopg://localhost:5432/docintel"
    assert settings.gemini_api_key == ""
    assert settings.api_key == ""
    assert settings.upload_dir == REPOSITORY_ROOT / "backend" / "storage"
    assert settings.max_upload_mb == 25


def test_environment_variables_override_settings(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://example/db")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test")
    monkeypatch.setenv("API_KEY", "api-test")
    monkeypatch.setenv("UPLOAD_DIR", "/tmp/docintel")
    monkeypatch.setenv("MAX_UPLOAD_MB", "8")

    settings = Settings(_env_file=None)

    assert settings.database_url == "postgresql+psycopg://example/db"
    assert settings.gemini_api_key == "gemini-test"
    assert settings.api_key == "api-test"
    assert settings.upload_dir == Path("/tmp/docintel")
    assert settings.max_upload_mb == 8


def test_relative_upload_dir_resolves_from_repository_root(monkeypatch) -> None:
    clear_settings_environment(monkeypatch)
    monkeypatch.setenv("UPLOAD_DIR", "var/uploads")

    settings = Settings(_env_file=None)

    assert settings.upload_dir == (REPOSITORY_ROOT / "var/uploads").resolve()
    assert settings.upload_dir.is_absolute()


def test_max_upload_bytes() -> None:
    settings = Settings(_env_file=None, max_upload_mb=3)

    assert settings.max_upload_bytes == 3 * 1024 * 1024


def test_gemini_model_and_interval_defaults_and_environment_override(
    monkeypatch,
) -> None:
    clear_settings_environment(monkeypatch)

    defaults = Settings(_env_file=None)
    assert defaults.gemini_model == ""
    assert defaults.gemini_min_interval_seconds == 0.0

    monkeypatch.setenv("GEMINI_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_MIN_INTERVAL_SECONDS", "1.25")
    overridden = Settings(_env_file=None)
    assert overridden.gemini_model == "gemini-test"
    assert overridden.gemini_min_interval_seconds == 1.25


def test_llm_cache_defaults_and_environment_override(monkeypatch) -> None:
    clear_settings_environment(monkeypatch)

    defaults = Settings(_env_file=None)
    assert defaults.llm_cache_enabled is True
    assert defaults.llm_cache_dir == (
        REPOSITORY_ROOT / "backend" / "storage" / "llm_cache"
    )

    monkeypatch.setenv("LLM_CACHE_ENABLED", "false")
    monkeypatch.setenv("LLM_CACHE_DIR", "var/llm_cache")
    overridden = Settings(_env_file=None)
    assert overridden.llm_cache_enabled is False
    assert overridden.llm_cache_dir == (REPOSITORY_ROOT / "var/llm_cache").resolve()


def test_llm_chunk_chars_default_and_environment_override(monkeypatch) -> None:
    clear_settings_environment(monkeypatch)

    assert Settings(_env_file=None).llm_chunk_chars == 120000

    monkeypatch.setenv("LLM_CHUNK_CHARS", "50000")
    assert Settings(_env_file=None).llm_chunk_chars == 50000


def test_api_settings_defaults_and_environment_override(monkeypatch) -> None:
    clear_settings_environment(monkeypatch)
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("MAX_FILES_PER_REQUEST", raising=False)

    defaults = Settings(_env_file=None)
    assert defaults.cors_origins == (
        "http://localhost:5173,http://127.0.0.1:5173"
    )
    assert defaults.max_files_per_request == 20

    monkeypatch.setenv("CORS_ORIGINS", "https://example.test")
    monkeypatch.setenv("MAX_FILES_PER_REQUEST", "4")
    overridden = Settings(_env_file=None)
    assert overridden.cors_origins == "https://example.test"
    assert overridden.max_files_per_request == 4


def test_embedding_settings_defaults_and_environment_override(monkeypatch) -> None:
    clear_settings_environment(monkeypatch)

    defaults = Settings(_env_file=None)
    assert defaults.embeddings_enabled is True
    assert defaults.embedding_model == "BAAI/bge-small-en-v1.5"
    assert defaults.embedding_dim == 384
    assert defaults.embedding_cache_dir == Path.home() / ".cache/docintel/models"
    assert defaults.search_min_similarity == 0.45

    monkeypatch.setenv("EMBEDDINGS_ENABLED", "false")
    monkeypatch.setenv("EMBEDDING_MODEL", "custom/model")
    monkeypatch.setenv("EMBEDDING_DIM", "128")
    monkeypatch.setenv("EMBEDDING_CACHE_DIR", "~/.cache/docintel/custom")
    monkeypatch.setenv("SEARCH_MIN_SIMILARITY", "0.61")
    overridden = Settings(_env_file=None)
    assert overridden.embeddings_enabled is False
    assert overridden.embedding_model == "custom/model"
    assert overridden.embedding_dim == 128
    assert overridden.embedding_cache_dir == (
        Path.home() / ".cache/docintel/custom"
    ).resolve()
    assert overridden.search_min_similarity == 0.61
