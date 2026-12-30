"""What a client's agents are: instructions, tools and rules. They come from one file, never from a request."""
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FINISH = "finish"
REFUSED = "refused"  # The outcome when a message doesn't belong with the agent
CHECK, EVIDENCE = "check", "evidence"  # What we ask the app ourselves. The model never sees these
NAME = r"^[a-z][a-z0-9_]{0,60}$"
MARKS = re.compile(r"\[\s*(S\d+(?:\s*[,;]\s*S\d+)*)\s*\]")  # What an answer cites: [S12], [S1, S2]


def marked(text: str) -> List[str]:
    """The ids that a text cites, each once, in the order that they first appear."""
    return list(dict.fromkeys(id for marks in MARKS.findall(text) for id in re.findall(r"S\d+", marks)))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolSpec(_Strict):
    name: str = Field(pattern=NAME)
    title: str = Field(max_length=120)  # For the person who approves
    description: str  # For the model
    changes: bool  # Does it change anything, or only read?
    mode: Literal["on", "ask", "off"]
    evidence: bool = False  # Ask the app whether the facts support this use, before a person is asked or it happens
    parameters: Dict[str, Any]

    @field_validator("parameters")
    @classmethod
    def _schema(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        try:
            Draft202012Validator.check_schema(value)
        except SchemaError:  # Its own words hold the file's, and it isn't an error that the file's check catches
            raise ValueError("isn't a JSON Schema") from None
        if value.get("type") != "object" or value.get("additionalProperties") is not False:
            raise ValueError('needs "type": "object" and "additionalProperties": false')
        if "$ref" in json.dumps(value):
            raise ValueError("can't use $ref")
        return value

    def problem(self, arguments: Any) -> Optional[str]:
        """Why these arguments don't fit, or None."""
        error = next(Draft202012Validator(self.parameters).iter_errors(arguments), None)
        return error.message[:200] if error else None


class MockStep(_Strict):
    tool: str
    arguments: Dict[str, Any]


class Mock(_Strict):
    """What the mock model does, so that an app can be tried without a real one."""

    steps: List[MockStep] = []
    outcome: str
    answer: str


class ScopeSpec(_Strict):
    """What the agent is for. Each message is checked against it, and anything else gets one fixed answer."""

    about: str = Field(min_length=10, max_length=2000)  # What belongs, in a few plain words, with examples
    not_about: str = Field("", max_length=1000)  # What doesn't, where that isn't clear
    refusal: str = Field(min_length=1, max_length=500)  # Exactly what the user reads then
    unsure: bool = False  # May the check say that it can't tell? The message then goes on to the agent, which has to be able to say that it doesn't know


class AgentSpec(_Strict):
    version: str = Field(max_length=40)
    instructions: str
    tools: List[ToolSpec] = []
    outcomes: List[str] = ["done", "handed_over"]
    success: List[str] = ["done"]  # Outcomes that say the work was done
    check: bool = False  # Ask the app whether it really was, before a success is accepted
    scope: Optional[ScopeSpec] = None
    # A read tool that gives {"passages": [{"id": "S12", ...}]}. A success must cite at least one of them, and nothing else
    sources: Optional[str] = None
    mock: Optional[Mock] = None

    @model_validator(mode="after")
    def _fits(self) -> "AgentSpec":
        names = [tool.name for tool in self.tools]
        if len(set(names)) != len(names) or {FINISH, CHECK, EVIDENCE} & set(names):
            raise ValueError('tool names must differ, and can\'t be "finish", "check" or "evidence"')
        if REFUSED in self.outcomes:
            raise ValueError('"refused" is the service\'s own outcome')
        if not self.outcomes or not set(self.success) <= set(self.outcomes):
            raise ValueError("success must be some of the outcomes")
        if set(self.outcomes) == set(self.success):
            raise ValueError("an agent needs an outcome for when it couldn't do the work")
        if self.sources and not ((tool := self.tool(self.sources)) and not tool.changes):
            raise ValueError("sources has to name one of the tools that only read")
        return self

    def tool(self, name: str) -> Optional[ToolSpec]:
        return next((tool for tool in self.tools if tool.name == name), None)


class _File(_Strict):
    agents: Dict[str, AgentSpec]


def load(path: Path) -> Dict[str, AgentSpec]:
    return _File.model_validate_json(path.read_text(encoding="utf-8")).agents
