"""Application configuration via environment variables."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    gemini_api_key: str = ""
    google_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    cache_ttl_hours: int = 24
    http_user_agent: str = "PaperSpec/0.1 (Academic Intelligence Card Resolver)"

    @property
    def effective_gemini_key(self) -> str:
        """Return configured Gemini API key from either env variable."""
        return self.gemini_api_key or self.google_api_key


@lru_cache
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()
