"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central application settings, populated from the environment/.env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application metadata
    APP_NAME: str = "Claude X Bot"
    APP_VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = False

    # Database
    DATABASE_URL: str = "sqlite:///./app.db"

    # Logging
    LOG_LEVEL: str = "INFO"

    # CORS
    CORS_ORIGINS: list[str] = ["*"]

    # Anthropic / Claude
    ANTHROPIC_API_KEY: str

    # X (Twitter) API
    X_CLIENT_ID: str
    X_CLIENT_SECRET: str
    X_BEARER_TOKEN: str
    X_ACCESS_TOKEN: str
    X_REFRESH_TOKEN: str
    X_REDIRECT_URI: str


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance so the environment is parsed once."""
    return Settings()


settings = get_settings()
