"""All of CareVoice AI's settings, in one place.

Each setting can be changed WITHOUT editing code, by an environment variable named CAREVOICE_<NAME>
(for example CAREVOICE_DATABASE_URL), or by a line in a ".env" file in the project folder.
Copy .env.example to .env to get started. The defaults below are for local development only.

pydantic-settings reads and VALIDATES the values when the server starts: a typo such as
CAREVOICE_ENVIRONMENT=prodution stops the server with a clear message instead of misbehaving later.
"""

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CAREVOICE_", env_file=".env", extra="ignore")

    # "development" turns on conveniences that must never run in production, such as /api/dev/sign-in.
    environment: Literal["development", "test", "production"] = "development"

    # PostgreSQL. The default matches docker-compose.yml.
    database_url: str = "postgresql+psycopg://carevoice:carevoice-local-dev@127.0.0.1:5432/carevoice"

    # The secret used to sign session tokens. Empty means "make a random one each time the server starts"
    # (every token then stops working on restart, which is fine for development).
    session_secret: str = ""

    # Ollama runs the language model and the embedding model.
    ollama_url: str = "http://127.0.0.1:11434"

    # Web pages allowed to call this API from a browser (CORS). 5173 is the React dev server (Part E).
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    log_level: str = "INFO"

    @property
    def is_development(self) -> bool:
        return self.environment == "development"


# Created once, when the server starts, and imported everywhere: from app.config import settings
settings = Settings()
