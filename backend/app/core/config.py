from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


LOCAL_HOSTS = ("localhost", "127.0.0.1")


class Settings(BaseSettings):
    database_url: str
    auth_mode: Literal["auto", "local", "supabase"] = "supabase"
    supabase_url: str = ""
    supabase_publishable_key: str = ""

    college_only: bool = False
    storage_quotas_enabled: bool = False
    user_storage_limit_bytes: int = 1_500_000_000
    total_storage_limit_bytes: int = 9_500_000_000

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

    @model_validator(mode="after")
    def configure_auth(self) -> "Settings":
        has_url = bool(self.supabase_url.strip())
        has_key = bool(self.supabase_publishable_key.strip())
        if self.auth_mode == "auto":
            self.auth_mode = "supabase" if has_url or has_key else "local"

        if self.college_only and self.auth_mode != "supabase":
            raise ValueError("College-only access requires Supabase auth.")
        if self.storage_quotas_enabled:
            if self.storage_backend != "r2":
                raise ValueError("Storage quotas require STORAGE_BACKEND=r2.")
            if not 0 < self.user_storage_limit_bytes <= self.total_storage_limit_bytes:
                raise ValueError("Invalid storage limits.")

        if self.auth_mode == "supabase":
            if not (has_url and has_key):
                raise ValueError("Supabase auth requires SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY.")
            return self

        frontend_origin = urlsplit(self.frontend_url)
        if frontend_origin.scheme not in {"http", "https"} or frontend_origin.hostname not in LOCAL_HOSTS:
            raise ValueError("Local auth requires a localhost or 127.0.0.1 FRONTEND_URL.")

        database = make_url(self.database_url)
        if database.host not in (*LOCAL_HOSTS, "db") or {"host", "hostaddr"} & database.query.keys():
            raise ValueError("Local auth requires the bundled or a loopback PostgreSQL database.")
        return self


settings = Settings()
