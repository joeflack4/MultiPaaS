"""Settings for one client's copy of the service, from the environment."""
import base64
import json
import re
from pathlib import Path
from typing import Any, Dict, Literal, Optional, Tuple

import httpx
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agent_service.dashboard.view import AT_FIRST, parts_named
from multipaas.engine.settings import CLIENT, EngineSettings, check_key, secure_address


NAME = re.compile(r"[A-Za-z0-9_.-]{1,120}")  # A node's id, or a key's


def _key(value: Any) -> bytes:
    """32 bytes as base64url."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}=?", value):
        raise ValueError
    return base64.urlsafe_b64decode(value.rstrip("=") + "=")


def public_keys(text: str) -> Dict[str, bytes]:
    try:
        given = json.loads(text)
        if not isinstance(given, dict) or not given or not all(NAME.fullmatch(kid) for kid in given):
            raise ValueError
        return {kid: _key(value) for kid, value in given.items()}
    except (ValueError, RecursionError):
        raise ValueError('control_public_keys needs {"kid": "base64url of 32 bytes"}') from None


def event_key(text: str) -> Tuple[str, bytes]:
    """(kid, the private 32 bytes)"""
    try:
        given = json.loads(text)
        if not isinstance(given, dict) or set(given) != {"kid", "key"} or not NAME.fullmatch(given["kid"]):
            raise ValueError
        return given["kid"], _key(given["key"])
    except (ValueError, TypeError, RecursionError):
        raise ValueError('control_event_key needs {"kid": "...", "key": "base64url of 32 bytes"}') from None


class Settings(EngineSettings, BaseSettings):
    """The engine's limits and model (multipaas/engine/settings.py), and what only the service needs."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTS_", extra="ignore", hide_input_in_errors=True)  # A key must not end up in the log

    client: str = Field(pattern=CLIENT)
    agents_file: Path
    extension: Optional[Path] = None  # A Python file with the client's own rules (extension.py). Off without it
    tools_url: str  # The app's address for tools. Fixed here, so that a request can't choose where data goes
    app_key: SecretStr  # The app shows this to us
    pass_key: SecretStr  # We sign each tool call's pass with this, and the app checks it

    # The dashboard for people. Off without an address: https://this-service.example.com. It needs a database
    dashboard_url: Optional[str] = None
    dashboard_note: str = Field("", max_length=200)  # Shown on top of each page, also before signing in
    dashboard_shows: str = AT_FIRST  # What the client sees of cost, tokens and models: all, none, or ids of parts (dashboard/view.py)
    # Whether strangers may look around without signing in, as a viewer who reads no text. Only for a demo with made-up data
    dashboard_visitors: Literal["off", "viewer"] = "off"
    dashboard_from_app: Literal["off", "viewer", "operator"] = "off"  # The most that the app's own link into the dashboard may give
    # A second factor (docs/dashboard.md#a-second-factor). There is none without the key: 32 bytes as base64url
    dashboard_factor_key: Optional[SecretStr] = None
    dashboard_factor: Literal["optional", "required"] = "optional"  # required: of owners and whoever may read text
    # Sign-in with the company's own account (docs/company-sign-in.md). Off without its file
    dashboard_company_file: Optional[Path] = None
    dashboard_oidc_secret: Optional[SecretStr] = None
    dashboard_reviews: Literal["off", "quarterly"] = "off"  # Access reviews: each quarter an owner confirms who may get in
    # MultiPaaS Control (docs/control.md). Keys and node: both or neither. They need the dashboard
    control_public_keys: Optional[str] = None  # {"kid": "base64url of 32 bytes"}: who may sign what Control asks
    control_node: Optional[str] = None  # This node's id
    control_connection: Literal["off", "read", "full"] = "off"  # What holds until an owner changes it in the dashboard
    control_url: Optional[str] = None  # Where events go. With control_event_key, or neither
    control_event_key: Optional[SecretStr] = None  # {"kid": "...", "key": "base64url of 32 private bytes"}
    # Where to send alerts (docs/metrics.md). Off without an address. A webhook's address is often its password, so it's a secret
    alert_url: Optional[SecretStr] = None
    alert_kind: Literal["chat", "ntfy", "json"] = "chat"
    alert_token: Optional[SecretStr] = None  # Sent as a bearer token
    # The help assistant (docs/help.md). Off without its file
    help_file: Optional[Path] = None
    help_database_url: Optional[SecretStr] = None  # Where the documents are. Without it, the service's own database
    help_embedding_url: Optional[str] = None  # "mock", or the hosted embedding model
    help_per_user_per_hour: int = Field(30, ge=1, le=100_000)
    help_prompt: Literal["1", "2", "3", "4"] = "4"  # help/agents.py

    @field_validator("dashboard_url", "control_url", mode="before")
    @classmethod
    def _optional(cls, value: Any) -> Any:
        return secure_address(value) if value else None

    @field_validator("alert_url", mode="before")
    @classmethod
    def _alerts(cls, value: Any) -> Any:
        if not value:
            return None
        address = secure_address(value.strip(), query=True)  # Chat webhooks may carry their key in the query
        try:
            if not httpx.URL(address).host:
                raise ValueError
        except (httpx.InvalidURL, ValueError):
            raise ValueError("needs a plain address") from None
        return address

    @field_validator("alert_token", mode="before")
    @classmethod
    def _token(cls, value: Any) -> Any:
        if not value:
            return None
        if not re.fullmatch(r"[\x21-\x7e]+", value.strip()):
            raise ValueError("has to be letters, digits and signs, without spaces")
        return value.strip()

    @field_validator("dashboard_shows")
    @classmethod
    def _parts(cls, value: str) -> str:
        parts_named(value)
        return value

    @field_validator("extension", "control_public_keys", "control_node", "control_event_key", "dashboard_factor_key", "help_file", "dashboard_company_file",
                     "dashboard_oidc_secret",
                     "help_database_url", "help_embedding_url", mode="before")
    @classmethod
    def _empty(cls, value: Any) -> Any:
        return value or None

    @field_validator("dashboard_factor_key")
    @classmethod
    def _factor(cls, value: Optional[SecretStr]) -> Optional[SecretStr]:
        if value:
            try:
                _key(value.get_secret_value())
            except ValueError:
                raise ValueError("needs 32 bytes as base64url") from None
        return value

    def factor_key(self) -> Optional[bytes]:
        return _key(self.dashboard_factor_key.get_secret_value()) if self.dashboard_factor_key else None

    @field_validator("app_key", "pass_key")
    @classmethod
    def _long(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("needs at least 32 characters")
        return value

    @field_validator("control_public_keys")
    @classmethod
    def _public(cls, value: Optional[str]) -> Optional[str]:
        if value:
            public_keys(value)
        return value

    @field_validator("control_node")
    @classmethod
    def _node(cls, value: Optional[str]) -> Optional[str]:
        if value and not NAME.fullmatch(value):
            raise ValueError("has to be 1 to 120 letters, digits, dots, dashes or underscores")
        return value

    @field_validator("control_event_key")
    @classmethod
    def _private(cls, value: Optional[SecretStr]) -> Optional[SecretStr]:
        if value:
            event_key(value.get_secret_value())
        return value

    @field_validator("help_embedding_url")
    @classmethod
    def _embedding(cls, value: Optional[str]) -> Optional[str]:
        return value if value in (None, "mock") else secure_address(value)

    @field_validator("tools_url")
    @classmethod
    def _secure(cls, value: str) -> str:
        return secure_address(value)

    @model_validator(mode="after")
    def _together(self) -> "Settings":
        if self.app_key.get_secret_value() == self.pass_key.get_secret_value():
            raise ValueError("app_key and pass_key must differ")
        if self.dashboard_url and not self.database_url:
            raise ValueError("the dashboard needs database_url")
        if self.dashboard_factor == "required" and not self.dashboard_factor_key:
            raise ValueError("dashboard_factor required needs dashboard_factor_key")
        if self.dashboard_from_app != "off" and not self.dashboard_url:
            raise ValueError("dashboard_from_app needs dashboard_url")
        if self.dashboard_visitors != "off" and not self.dashboard_url:
            raise ValueError("dashboard_visitors needs dashboard_url")
        if self.dashboard_visitors != "off" and self.control_node:
            raise ValueError("dashboard_visitors is only for a demo, and not for a copy that MultiPaaS Control looks after")
        if self.dashboard_company_file and not self.dashboard_url:
            raise ValueError("company sign-in needs dashboard_url")
        if self.dashboard_oidc_secret and not self.dashboard_company_file:
            raise ValueError("dashboard_oidc_secret needs dashboard_company_file")
        if self.dashboard_reviews != "off" and not self.dashboard_url:
            raise ValueError("dashboard_reviews needs dashboard_url")
        if bool(self.control_public_keys) != bool(self.control_node) or (self.control_node and not self.dashboard_url):
            raise ValueError("MultiPaaS Control needs control_public_keys, control_node and the dashboard")
        if bool(self.control_url) != bool(self.control_event_key) or (self.control_url and not self.control_node):
            raise ValueError("events need control_url and control_event_key, and the connection to Control")
        if self.alert_token and not self.alert_url:
            raise ValueError("alert_token needs alert_url")
        if self.help_file and not self.database_url:
            raise ValueError("the help assistant needs database_url")
        check_key(self.model, self.model_api_key)
        return self
