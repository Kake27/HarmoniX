from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str
    supabase_url: str
    supabase_publishable_key: str

    frontend_url: str = "http://localhost:5173"
    storage_backend: Literal["auto", "r2"] = "auto"
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = ""
    local_storage_dir: Path = Path("audio_data")
    local_media_base_url: AnyHttpUrl | None = None
    local_media_signing_secret: SecretStr | None = None

    redis_url: str = "redis://localhost:6379"

    detect_chords_url: str = "http://localhost:8001"
    separate_stems_url: str = "http://localhost:8002"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )


settings = Settings()
