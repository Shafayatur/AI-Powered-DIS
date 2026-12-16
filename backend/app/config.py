from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://localhost:5432/docintel"
    gemini_api_key: str = ""
    gemini_model: str = ""
    gemini_min_interval_seconds: float = 0.0
    api_key: str = ""
    upload_dir: Path = REPOSITORY_ROOT / "backend" / "storage"
    llm_cache_enabled: bool = True
    llm_cache_dir: Path = REPOSITORY_ROOT / "backend" / "storage" / "llm_cache"
    llm_chunk_chars: int = 120000
    max_upload_mb: int = 25
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    max_files_per_request: int = 20
    embeddings_enabled: bool = True
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    embedding_cache_dir: Path = Path("~/.cache/docintel/models").expanduser()
    search_min_similarity: float = 0.80  # Calibrated against the evaluation dataset.

    model_config = SettingsConfigDict(
        env_file=REPOSITORY_ROOT / ".env",
        extra="ignore",
    )

    @field_validator("upload_dir", "llm_cache_dir")
    @classmethod
    def resolve_upload_dir(cls, upload_dir: Path) -> Path:
        if upload_dir.is_absolute():
            return upload_dir
        return (REPOSITORY_ROOT / upload_dir).resolve()

    @field_validator("embedding_cache_dir")
    @classmethod
    def resolve_embedding_cache_dir(cls, cache_dir: Path) -> Path:
        return cache_dir.expanduser().resolve()

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
