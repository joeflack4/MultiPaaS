"""The help file: what a client's app says about itself (docs/help.md#the-help-file)."""
from pathlib import Path
from typing import Annotated, List, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from multipaas.engine.eval_cases import read
from multipaas.engine.settings import secure_address


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Reply(_Strict):
    sign_off: str = Field(min_length=1, max_length=200)
    tone: str = Field("", max_length=300)


class Sample(_Strict):
    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=4000)


class HelpFile(_Strict):
    app: str = Field(min_length=1, max_length=80)
    about: str = Field(min_length=10, max_length=2000)
    not_about: str = Field("", max_length=1000)
    refusal: str = Field(min_length=1, max_length=500)
    greeting: str = Field("", max_length=500)
    suggestions: List[Annotated[str, StringConstraints(min_length=1, max_length=200)]] = Field([], max_length=12)
    public_url: Optional[str] = None
    reply: Reply = Reply(sign_off="The support team")
    samples: List[Sample] = Field([], max_length=20)
    evaluation: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.json$")  # A file beside this one

    @field_validator("public_url")
    @classmethod
    def _address(cls, value: Optional[str]) -> Optional[str]:
        return secure_address(value) if value else None


def load(path: Path) -> HelpFile:
    """Raises ValueError with what is wrong, without the file's text."""
    found: HelpFile = read(path, HelpFile)
    return found
