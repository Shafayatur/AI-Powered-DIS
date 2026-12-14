from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://localhost:5432/docintel"
    gemini_api_key: str = ""
    api_key: str = ""
    upload_dir: Path = REPOSITORY_ROOT / "backend" / "storage"
    max_upload_mb: int = 25

    model_config = SettingsConfigDict(
        env_file=REPOSITORY_ROOT / ".env",
        extra="ignore",
    )

    @field_validator("upload_dir")
    @classmethod
    def resolve_upload_dir(cls, upload_dir: Path) -> Path:
        if upload_dir.is_absolute():
            return upload_dir
        return (REPOSITORY_ROOT / upload_dir).resolve()

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
