"""What the engine itself needs to know: its limits and its model. The service adds its keys and addresses."""
from typing import Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

LOCAL = ("localhost", "127.0.0.1", "::1")
CLIENT = r"^[a-z][a-z0-9-]{1,40}$"


def secure_address(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
        raise ValueError("needs https, except on this computer")
    if parts.query or parts.fragment or parts.username:
        raise ValueError("needs a plain address")
    return value.rstrip("/")


def check_key(model: str, key: Optional[SecretStr]) -> None:
    if model != "mock" and not key:
        raise ValueError("a real model needs model_api_key")


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_calls_per_run: int = Field(12, ge=1, le=100)
    usd_per_run: float = Field(0.02, gt=0)
    usd_per_day: float = Field(1.0, ge=0.01)  # For all companies together
    usd_per_day_per_company: float = Field(0.5, ge=0.01)
    runs_per_minute: int = Field(20, ge=1)  # For each company
    tool_seconds: float = Field(20, gt=0, le=120)
    stale_seconds: float = Field(60, gt=1)  # A run without a sign of life for this long was cut off


class EngineSettings(Limits):
    client: str = Field("app", pattern=CLIENT)  # Kept with each run
    release: str = Field("", pattern=r"^[A-Za-z0-9_.+-]{0,60}$")  # Which version of this code runs. Kept with each run
    model: str = "mock"  # "mock", or a model's name at model_url
    backup_models: str = ""  # The same or other models at model_url, separated by commas
    model_url: str = "https://router.huggingface.co/v1"
    model_api_key: Optional[SecretStr] = None
    model_seconds: float = 40
    database_url: Optional[SecretStr] = None  # Without it, runs are kept in memory and lost at a restart

    @field_validator("model_url")
    @classmethod
    def _secure_model(cls, value: str) -> str:
        return secure_address(value)
