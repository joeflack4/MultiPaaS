"""Settings for one client's copy of the service, from the environment."""
from pathlib import Path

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

    @field_validator("app_key", "pass_key")
    @classmethod
    def _long(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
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
        check_key(self.model, self.model_api_key)
        return self
