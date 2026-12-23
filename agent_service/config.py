"""Settings for one client's copy of the service, from the environment."""
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL = ("localhost", "127.0.0.1", "::1")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTS_", extra="ignore")

    client: str = Field(pattern=r"^[a-z][a-z0-9-]{1,40}$")
    agents_file: Path
    tools_url: str  # The app's address for tools. Fixed here, so that a request can't choose where data goes
    app_key: SecretStr  # The app shows this to us
    pass_key: SecretStr  # We sign each tool call's pass with this, and the app checks it

    model: str = "mock"  # "mock", or a model's name at model_url
    backup_models: str = ""  # The same or other models at model_url, separated by commas
    model_url: str = "https://router.huggingface.co/v1"
    model_api_key: Optional[SecretStr] = None
    model_seconds: float = 40

    database_url: Optional[SecretStr] = None  # Without it, runs are kept in memory and lost at a restart

    model_calls_per_run: int = Field(12, ge=1, le=100)
    usd_per_run: float = Field(0.02, gt=0)
    usd_per_day: float = Field(1.0, ge=0.01)  # For all companies together
    usd_per_day_per_company: float = Field(0.5, ge=0.01)
    runs_per_minute: int = Field(20, ge=1)  # For each company
    tool_seconds: float = Field(20, gt=0, le=120)
    stale_seconds: float = Field(60, gt=1)  # A run without a sign of life for this long was cut off

    @field_validator("app_key", "pass_key")
    @classmethod
    def _long(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("needs at least 32 characters")
        return value

    @field_validator("tools_url", "model_url")
    @classmethod
    def _secure(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
            raise ValueError("needs https, except on this computer")
        if parts.query or parts.fragment or parts.username:
            raise ValueError("needs a plain address")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _together(self) -> "Settings":
        if self.app_key.get_secret_value() == self.pass_key.get_secret_value():
            raise ValueError("app_key and pass_key must differ")
        if self.model != "mock" and not self.model_api_key:
            raise ValueError("a real model needs model_api_key")
        return self
