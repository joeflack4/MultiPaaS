"""Settings for one client's copy of the service, from the environment."""
from pathlib import Path
from typing import Any, Optional

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from multipaas.engine.settings import CLIENT, EngineSettings, check_key, secure_address


class Settings(EngineSettings, BaseSettings):
    """The engine's limits and model (multipaas/engine/settings.py), and what only the service needs."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTS_", extra="ignore", hide_input_in_errors=True)  # A key must not end up in the log

    client: str = Field(pattern=CLIENT)
    agents_file: Path
    tools_url: str  # The app's address for tools. Fixed here, so that a request can't choose where data goes
    app_key: SecretStr  # The app shows this to us
    pass_key: SecretStr  # We sign each tool call's pass with this, and the app checks it

    # The dashboard for people. Off without an address: https://this-service.example.com. It needs a database
    dashboard_url: Optional[str] = None
    dashboard_note: str = Field("", max_length=200)  # Shown on top of each page, also before signing in
    # A node manager service (node_manager.py). All three, or none. An owner also has to switch it on in the dashboard
    node_url: Optional[str] = None
    node_out_key: Optional[SecretStr] = None  # We sign with this
    node_in_key: Optional[SecretStr] = None  # They sign with this

    @field_validator("dashboard_url", "node_url", mode="before")
    @classmethod
    def _optional(cls, value: Any) -> Any:
        return secure_address(value) if value else None

    @field_validator("app_key", "pass_key", "node_out_key", "node_in_key")
    @classmethod
    def _long(cls, value: Optional[SecretStr]) -> Optional[SecretStr]:
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("needs at least 32 characters")
        return value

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
        node = (self.node_url, self.node_out_key, self.node_in_key)
        if any(node) and not (all(node) and self.dashboard_url):
            raise ValueError("a node manager needs node_url, node_out_key, node_in_key and the dashboard")
        keys = [key.get_secret_value() for key in (self.app_key, self.pass_key, self.node_out_key, self.node_in_key) if key]
        if len(set(keys)) != len(keys):
            raise ValueError("all keys must differ")
        check_key(self.model, self.model_api_key)
        return self
