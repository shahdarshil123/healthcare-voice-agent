"""All of CareVoice AI's settings, in one place.

Each setting can be changed WITHOUT editing code, by an environment variable named CAREVOICE_<NAME>
(for example CAREVOICE_DATABASE_URL), or by a line in a ".env" file in the project folder.
Copy .env.example to .env to get started. The defaults below are for local development only.

pydantic-settings reads and VALIDATES the values when the server starts: a typo such as
CAREVOICE_ENVIRONMENT=prodution stops the server with a clear message instead of misbehaving later.
"""

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CAREVOICE_", env_file=".env", extra="ignore")

    # "development" turns on conveniences that must never run in production, such as /api/dev/sign-in.
    environment: Literal["development", "test", "production"] = "development"

    # PostgreSQL. The default matches docker-compose.yml.
    database_url: str = "postgresql+psycopg://carevoice:carevoice-local-dev@127.0.0.1:5432/carevoice"

    # The secret that signs login tokens. Empty means "make a random one each time the server starts" (everyone
    # is then logged out on restart: fine for development, refused in production; see the check below).
    secret_key: str = ""

    # How long a login lasts. The access token is sent with every request and can't be revoked before it expires,
    # so it is short. The refresh token (in a cookie) gets new access tokens, and CAN be revoked (logout).
    access_token_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_days: int = Field(default=7, ge=1, le=30)

    # Account lockout: after this many wrong passwords in a row, the account is locked for a while.
    max_failed_logins: int = 5
    lockout_minutes: int = 15

    # Ollama runs the language model and the embedding model.
    ollama_url: str = "http://127.0.0.1:11434"

    # Web pages allowed to call this API from a browser (CORS). 5173 is the React dev server (Part E).
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    log_level: str = "INFO"

    # Freeze "now" at a moment (e.g. "2026-10-20T12:00", hospital time) to match the synthetic data, whose
    # appointments are in October-November 2026. Empty: the real clock. Login lifetimes always use the real clock.
    now: str = ""

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    @model_validator(mode="after")
    def production_needs_a_real_secret(self):
        if self.environment == "production" and len(self.secret_key) < 32:
            raise ValueError("CAREVOICE_SECRET_KEY must be set to at least 32 random characters in production.")
        return self


# Created once, when the server starts, and imported everywhere: from app.config import settings
settings = Settings()
