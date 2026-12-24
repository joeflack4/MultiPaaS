"""What the engine itself needs to know: its limits and its model. The service adds its keys and addresses."""
import re
from typing import Any, Dict, Optional
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

LOCAL = ("localhost", "127.0.0.1", "::1")
CLIENT = r"^[a-z][a-z0-9-]{1,40}$"
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
HEADER_VALUE = re.compile(r"[\t\x20-\x7e]*")


def secure_address(value: str, query: bool = False) -> str:
    """`query`: a query string may be part of it, and it's kept as it is."""
    parts = urlsplit(value)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
        raise ValueError("needs https, except on this computer")
    if (parts.query and not query) or parts.fragment or parts.username is not None:
        raise ValueError("needs a plain address")
    return value if query else value.rstrip("/")


def header_pairs(value: str) -> Dict[str, str]:
    """"name=value,name=value", with %xx for what can't stand there, as in OTEL_EXPORTER_OTLP_HEADERS."""
    pairs: Dict[str, str] = {}
    for one in filter(None, (part.strip() for part in value.split(","))):
        name, equals, given = one.partition("=")
        name, given = name.strip(), unquote(given.strip())
        if not (equals and HEADER_NAME.fullmatch(name) and HEADER_VALUE.fullmatch(given)):
            raise ValueError("needs name=value,name=value")
        pairs[name] = given
    return pairs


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
    # Days after a run ends (docs/design.md, "Deleting runs"). Without them nothing is ever deleted
    keep_text_days: Optional[int] = Field(None, ge=1, le=36_500)
    keep_facts_days: Optional[int] = Field(None, ge=1, le=36_500)

    @field_validator("keep_text_days", "keep_facts_days", mode="before")
    @classmethod
    def _unset(cls, value: Any) -> Any:
        return None if value == "" else value

    @model_validator(mode="after")
    def _text_first(self) -> "Limits":
        if self.keep_facts_days and not (self.keep_text_days and self.keep_text_days <= self.keep_facts_days):
            raise ValueError("keep_facts_days needs keep_text_days, and can't be shorter than it")
        return self


class EngineSettings(Limits):
    model_config = ConfigDict(hide_input_in_errors=True)  # Keys and addresses must not end up in a log

    client: str = Field("app", pattern=CLIENT)  # Kept with each run
    release: str = Field("", pattern=r"^[A-Za-z0-9_.+-]{0,60}$")  # Which version of this code runs. Kept with each run
    model: str = "mock"  # "mock", or a model's name at model_url
    backup_models: str = ""  # The same or other models at model_url, separated by commas
    model_url: str = "https://router.huggingface.co/v1"
    model_api_key: Optional[SecretStr] = None
    model_seconds: float = 40
    database_url: Optional[SecretStr] = None  # Without it, runs are kept in memory and lost at a restart
    # Where to send traces and metrics (docs/metrics.md). Without an address, nothing is sent
    otel_endpoint: Optional[str] = Field(None, repr=False)
    otel_headers: Optional[SecretStr] = None
    otel_with_org: bool = False  # Also send the company's id

    @field_validator("otel_endpoint")
    @classmethod
    def _secure_otel(cls, value: Optional[str]) -> Optional[str]:
        return secure_address(value) if value else None

    @field_validator("otel_headers")
    @classmethod
    def _headers(cls, value: Optional[SecretStr]) -> Optional[SecretStr]:
        if value:
            header_pairs(value.get_secret_value())
        return value

    @field_validator("model_url")
    @classmethod
    def _secure_model(cls, value: str) -> str:
        return secure_address(value)
