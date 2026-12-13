"""Validated runtime configuration. Importing this module has no side effects."""

import re
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    telegram_bot_token: SecretStr
    telegram_user_id: int = Field(gt=0)
    cloudflare_api_key: SecretStr
    cloudflare_account_id: str = Field(pattern=r"^[a-fA-F0-9]{32}$")
    cloudflare_model: str = "@cf/zai-org/glm-4.7-flash"
    cloudflare_temperature: float = Field(default=0.2, ge=0, le=2, allow_inf_nan=False)
    ai_request_timeout_seconds: float = Field(default=30, gt=0, le=120)
    mongodb_uri: SecretStr = SecretStr("mongodb://localhost:27017")
    mongodb_database: str = Field(default="eattrack", pattern=r"^[a-zA-Z0-9_-]+$")
    timezone: str = "Europe/Budapest"
    nudge_times: str = "14:00,21:00"
    log_level: str = Field(default="INFO", pattern=r"^(DEBUG|INFO|WARNING|ERROR)$")
    health_state_path: Path = Path("/tmp/eattrack/health.json")

    @field_validator("telegram_bot_token", "cloudflare_api_key", "mongodb_uri")
    @classmethod
    def nonblank_secret(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("Required secret is blank")
        return value

    @field_validator("mongodb_uri")
    @classmethod
    def mongo_scheme(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(("mongodb://", "mongodb+srv://")):
            raise ValueError("Expected a MongoDB connection URI")
        return value

    @field_validator("cloudflare_model")
    @classmethod
    def model_alias(cls, value: str) -> str:
        if not value.startswith("@cf/") or value != value.strip():
            raise ValueError("Expected a Cloudflare model alias")
        return value

    @field_validator("timezone")
    @classmethod
    def iana_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise ValueError("Expected an installed IANA timezone") from None
        return value

    @field_validator("nudge_times")
    @classmethod
    def two_nudges(cls, value: str) -> str:
        parts = value.split(",")
        if len(set(parts)) != 2 or any(
            not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", part) for part in parts
        ):
            raise ValueError("Expected two distinct HH:MM times separated by a comma")
        return value

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def cloudflare_url(self) -> str:
        return (
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{self.cloudflare_account_id}/ai/v1/chat/completions"
        )
