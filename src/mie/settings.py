from typing import Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Telegram User Account (Telethon)
    telegram_api_id: int
    telegram_api_hash: str
    telegram_session_name: str = "mie_session"

    # Telegram Bot (aiogram)
    bot_token: str
    owner_telegram_id: int

    # AWS Bedrock
    aws_region: str = "us-east-1"
    bedrock_model_id: str = "us.anthropic.claude-sonnet-5-6"
    bedrock_classifier_model_id: str = "us.anthropic.claude-haiku-5-5"
    bedrock_embedding_model_id: str = "amazon.titan-embed-text-v2:0"
    embedding_dimensions: int = 1024

    # Database
    database_url: str
    db_ssl_ca: str | None = None

    # Redis
    redis_url: str = "redis://redis:6379/0"

    # Logging
    log_json: bool = True

    # Telegram session directory
    telegram_session_dir: str = "sessions"

    # Default Thresholds
    default_relevance_threshold: float = 0.5
    default_daily_publish_limit: int = 5
    default_min_publish_interval_minutes: int = 10
    default_quiet_hours_start: int = 23
    default_quiet_hours_end: int = 7
    default_publish_delay_min: int = 30
    default_publish_delay_max: int = 120
    default_max_thread_replies: int = 10
    default_max_message_age_hours: int = 2
    default_min_message_length: int = 20

    # LeadGen integration (empty URL = disabled)
    leadgen_events_url: str = ""
    leadgen_events_secret: str = ""  # must equal MIE_EVENTS_SECRET on the LeadGen side
    leadgen_events_batch_size: int = 50
    leadgen_events_max_attempts: int = 20

    @model_validator(mode="after")
    def _require_leadgen_secret(self) -> Self:
        if self.leadgen_events_url and not self.leadgen_events_secret:
            raise ValueError("LEADGEN_EVENTS_SECRET is required when LEADGEN_EVENTS_URL is set")
        return self


def get_settings() -> Settings:
    """Create a new Settings instance. Not cached for testability."""
    return Settings()
