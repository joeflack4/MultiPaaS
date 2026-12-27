"""The clients' files (docs/clients.md): check them, and write down what a deploy would run. Nothing here changes anything.

    python -m agent_service.clients check clients                       # Is each file right?
    python -m agent_service.clients plan clients --image main=IMAGE     # The commands, as a script. Giving it to bash applies it
    python -m agent_service.clients env clients/NAME.json               # One client's settings, with the names of its secrets
    python -m agent_service.clients matrix clients --only "a b" --scripts DIR    # For .github/workflows/clients.yml

A message about a wrong file never holds what was in it, because that could be a key.
"""
import argparse
import hashlib
import json
import math
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any, Dict, Iterator, List, Literal, NamedTuple, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from agent_service.config import Settings
from agent_service.dashboard import company as company_files
from agent_service.dashboard.view import PARTS
from agent_service.help import config as help_config
from multipaas.engine import agents
from multipaas.engine.settings import Limits

MOST_BYTES = 256 * 1024
INGRESS = 'value(metadata.annotations."run.googleapis.com/ingress")'  # Who the service takes requests from
SLOTS = 4  # Versions in one run: ci.yml has an output for each
# No "agents" in a client's name: then no name of a secret or service can belong to two clients
CLIENT = r"[a-z][a-z0-9]*(-[a-z0-9]+)*"
SECRET = r"^[a-z][a-z0-9-]{0,200}:(latest|[1-9][0-9]{0,8})$"
MODEL = r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,150}$"
NODE = r"^[A-Za-z0-9_.-]{1,120}$"
URL = r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$"
FILE = r"^[a-z0-9][a-z0-9-]{0,60}\.json$"  # In the client's folder
PROJECT, REGION = r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$", r"^[a-z]+-[a-z]+[0-9]$"
IMAGE = r"[A-Za-z0-9][A-Za-z0-9._/:@-]*"
COMMIT, DIGEST = r"[0-9a-f]{40}", r"sha256:[0-9a-f]{64}"

# What looks like a key or a connection string
SHAPES = re.compile("|".join([
    r"-----BEGIN", r"(?i:postgres(ql)?|mysql|mongodb(\+srv)?|rediss?|amqps?)://", r"://[^/\s]*@",
    r"(?<![A-Za-z0-9])(sk|pk|rk)[-_][A-Za-z0-9_-]{16}", r"(?<![A-Za-z0-9])(hf|gh[pousr]|fw|npg|whsec)_[A-Za-z0-9]{8}", r"github_pat_",
    r"(AKIA|ASIA)[A-Z0-9]{12}", r"AIza[A-Za-z0-9_-]{20}", r"ya29\.", r"xox[abprs]-", r"eyJ[A-Za-z0-9_-]{8,}\.", r"(?i:bearer)\s+[A-Za-z0-9._~+/-]{16}",
    r"(?i:password|passwd|secret|token|api[_-]?key|sig)=\S", r"hooks\.slack\.com/services/", r"discord(app)?\.com/api/webhooks/",
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
]))


def looks_secret(text: str) -> bool:
    if SHAPES.search(text):
        return True
    for word in re.split(r"[^A-Za-z0-9]+", text):
        if len(word) >= 20 and re.search("[0-9]", word) and re.search("[A-Za-z]", word):
            return True
    for run in re.findall(r"[A-Za-z0-9_+/=-]{32,}", text):
        kinds = ["a" if c.islower() else "A" if c.isupper() else "0" for c in run if c.isalnum()]
        # A random key jumps between small letters, capitals and digits. Names do that far less
        jumps = sum(a != b and (a, b) != ("A", "a") for a, b in zip(kinds, kinds[1:]))
        if {"a", "A", "0"} <= set(kinds) and jumps > 0.3 * len(kinds):
            return True
    return False


UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class Wrong(Exception):
    """Words that are safe to show."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


def _text(pattern: str) -> Any:
    return Annotated[str, StringConstraints(pattern=pattern, max_length=300)]


Url, SecretName = _text(URL), _text(SECRET)


class Model(_Strict):
    name: _text(MODEL)
    url: Optional[Url] = None
    backups: List[_text(MODEL)] = Field([], max_length=5)  # At the same address
    seconds: Optional[float] = Field(None, gt=0, le=300)


class Dashboard(_Strict):
    url: Optional[Url] = None  # The service's own address. Without it, there is no dashboard
    note: _text(r"^[^\x00-\x1f\x7f]{0,200}$") = ""
    shows: Union[Literal["all", "none"], List[Literal[tuple(PARTS)]]] = "none"
    from_app: Literal["off", "viewer", "operator"] = "off"
    factor: Literal["optional", "required"] = "optional"  # With the secret DASHBOARD_FACTOR_KEY
    company: Optional[_text(FILE)] = None  # Sign-in with the company's account (docs/company-sign-in.md): a file in the client's folder. OIDC needs the secret DASHBOARD_OIDC_SECRET
    reviews: Literal["off", "quarterly"] = "off"


class Control(_Strict):
    node: _text(NODE)
    connection: Literal["off", "read", "full"] = "off"
    url: Optional[Url] = None


class Alerts(_Strict):
    kind: Literal["chat", "ntfy", "json"] = "chat"


class Help(_Strict):
    """The help assistant (docs/help.md). Its file is in the client's folder."""

    file: _text(FILE) = "help.json"
    per_user_per_hour: Optional[int] = Field(None, ge=1, le=100_000)


class Traces(_Strict):
    endpoint: Url
    with_org: bool = False


class Secrets(_Strict):
    """Names in Secret Manager, never values. Each becomes AGENTS_<field>."""

    APP_KEY: SecretName
    PASS_KEY: SecretName
    DATABASE_URL: Optional[SecretName] = None
    MODEL_API_KEY: Optional[SecretName] = None
    DASHBOARD_FACTOR_KEY: Optional[SecretName] = None
    DASHBOARD_OIDC_SECRET: Optional[SecretName] = None
    ALERT_URL: Optional[SecretName] = None
    ALERT_TOKEN: Optional[SecretName] = None
    CONTROL_PUBLIC_KEYS: Optional[SecretName] = None  # Not secret, but it has the shape of a key
    CONTROL_EVENT_KEY: Optional[SecretName] = None
    OTEL_HEADERS: Optional[SecretName] = None
    HELP_DATABASE_URL: Optional[SecretName] = None  # Without it, the documents are in the service's own database


class Client(_Strict):
    client: _text(f"^{CLIENT}$")
    enabled: bool
    host: Literal["cloudrun", "aws-eks"]
    database: Literal["none", "neon"]
    version: str
    project: Optional[_text(PROJECT)] = None
    region: Optional[_text(REGION)] = None
    tools_url: Url
    model: Model
    dashboard: Optional[Dashboard] = None
    control: Optional[Control] = None
    alerts: Optional[Alerts] = None
    traces: Optional[Traces] = None
    help: Optional[Help] = None
    limits: Limits = Limits()
    secrets: Secrets

    @field_validator("client")
    @classmethod
    def _name(cls, value: str) -> str:
        if not 2 <= len(value) <= 23 or "agents" in value.split("-"):
            raise ValueError('has to be 2 to 23 characters, without the word "agents"')
        return value

    @field_validator("host")
    @classmethod
    def _built(cls, value: str) -> str:
        if value == "aws-eks":
            raise ValueError("aws-eks isn't built yet. Use cloudrun")
        return value

    @field_validator("version")
    @classmethod
    def _version(cls, value: str) -> str:
        branch = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", value) and not re.search(r"\.\.|//|[/.]$|\.lock$", value)
        if not (branch or re.fullmatch(DIGEST, value)):
            raise ValueError("has to be main, a branch, a whole commit id, or sha256:<digest>")
        return value

    @model_validator(mode="after")
    def _fits(self) -> "Client":
        given = self.secrets.model_dump(exclude_none=True)
        names = [one.partition(":")[0] for one in given.values()]
        if not all(name.startswith(f"{self.client}-agents-") for name in names):
            raise ValueError("each secret's name has to start with this client's name and -agents-")
        if len(set(names)) != len(names):
            raise ValueError("two settings can't use the same secret")
        if (self.database == "neon") != ("DATABASE_URL" in given):
            raise ValueError("database neon needs the secret DATABASE_URL, and database none can't have it")
        if "HELP_DATABASE_URL" in given and not self.help:
            raise ValueError("the secret HELP_DATABASE_URL needs help")
        if self._company() and self.help and self._company() == self.help.file:
            raise ValueError("dashboard.company and help.file can't be the same file")
        if self._company() == "agents.json":
            raise ValueError("dashboard.company can't be agents.json")
        return self

    def _company(self) -> Optional[str]:
        return self.dashboard.company if self.dashboard else None

    def env(self) -> Dict[str, str]:
        """The service's settings, without the secrets."""
        found: Dict[str, Any] = {"client": self.client, "tools_url": self.tools_url}
        parts = [(self.model, {"name": "model", "url": "model_url", "backups": "backup_models", "seconds": "model_seconds"}),
                 (self.dashboard, {name: f"dashboard_{name}" for name in Dashboard.model_fields}),
                 (self.control, {name: f"control_{name}" for name in Control.model_fields}),
                 (self.alerts, {"kind": "alert_kind"}),
                 (self.traces, {"endpoint": "otel_endpoint", "with_org": "otel_with_org"}),
                 (self.help, {"file": "help_file", "per_user_per_hour": "help_per_user_per_hour"}),
                 (self.limits, {name: name for name in Limits.model_fields})]
        for part, names in parts:
            if part is not None:
                found.update({names[key]: value for key, value in part.model_dump(exclude_unset=True).items() if value is not None})
        if self.help:  # In the image (_deploy)
            found["help_file"] = f"/app/{self.help.file}"
        found.pop("dashboard_company", None)
        if self._company():
            found["dashboard_company_file"] = f"/app/{self._company()}"
        for name in ("backup_models", "dashboard_shows"):
            if isinstance(found.get(name), list):
                found[name] = ",".join(found[name]) or ("none" if name == "dashboard_shows" else "")
        return {f"AGENTS_{key.upper()}": str(value).lower() if isinstance(value, bool) else str(value) for key, value in found.items()}

    def secret_env(self) -> Dict[str, str]:
        return {f"AGENTS_{key}": value for key, value in self.secrets.model_dump(exclude_none=True).items()}


class _Alone(Settings):
    """The service's own checks, without reading this computer's environment."""

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, **others):
        return (init_settings,)


def _asked_of_the_service(client: Client) -> None:
    made_up = {"APP_KEY": "a" * 40, "PASS_KEY": "p" * 40, "DASHBOARD_FACTOR_KEY": "A" * 43, "DASHBOARD_OIDC_SECRET": "s", "DATABASE_URL": "postgresql://u@db.example/d", "MODEL_API_KEY": "k",
               "ALERT_URL": "https://alerts.example/a", "ALERT_TOKEN": "t", "OTEL_HEADERS": "a=b",
               "HELP_DATABASE_URL": "postgresql://u@db.example/h",
               "CONTROL_PUBLIC_KEYS": json.dumps({"k": "A" * 43}), "CONTROL_EVENT_KEY": json.dumps({"kid": "k", "key": "A" * 43})}
    given = {key.removeprefix("AGENTS_").lower(): value for key, value in client.env().items()}
    given.update({name.lower(): made_up[name] for name in client.secrets.model_dump(exclude_none=True)})
    try:
        _Alone(agents_file="agents.json", **given)
    except ValidationError as error:
        raise Wrong("; ".join(f"the service refuses it: {'.'.join(map(str, one['loc'])) or 'together'}: {one['msg']}"
                              for one in error.errors(include_input=False))) from None


def _names(model: Any) -> Iterator[str]:
    for name, field in model.model_fields.items():
        yield name
    for one in (Model, Dashboard, Control, Alerts, Traces, Help, Limits, Secrets) if model is Client else ():
        yield from _names(one)


KNOWN = frozenset({*_names(Client), *(name for one in (company_files.CompanyFile, company_files.Oidc, company_files.Saml, company_files.Groups) for name in one.model_fields)})


def _where(path: Tuple[Any, ...]) -> str:
    """Field names we know. Anything else could be a key that somebody put there."""
    return ".".join(one if one in KNOWN else str(one) if isinstance(one, int) else "(another field)" for one in path) or "the file"


def _secrets_in(value: Any, path: Tuple[Any, ...] = ()) -> Iterator[str]:
    if isinstance(value, dict):
        for key, one in value.items():
            if looks_secret(key):
                yield f"{_where((*path, key))}: a field's name looks like a key or connection string"
            yield from _secrets_in(one, (*path, key))
    elif isinstance(value, list):
        for i, one in enumerate(value):
            yield from _secrets_in(one, (*path, i))
    elif isinstance(value, str) and not (path == ("version",) and re.fullmatch(f"{COMMIT}|{DIGEST}", value)) and looks_secret(value):
        yield f"{_where(path)}: looks like a key or connection string. Put it in Secret Manager, and only its name here"


def _once(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise Wrong("a field is there twice")
    return dict(pairs)


def _number(text: str) -> float:
    if not math.isfinite(found := float(text)):
        raise Wrong("a number isn't finite")
    return found


def _read(path: Path) -> Any:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MOST_BYTES:
        raise Wrong("has to be an ordinary file, not a link, and not large")
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_once, parse_constant=_number, parse_float=_number)
        if found := list(_secrets_in(data)):
            raise Wrong("; ".join(found))
    except (ValueError, RecursionError):
        raise Wrong("isn't JSON that can be read") from None
    return data


def _check_folder(folder: Path, client: Client) -> None:
    """The client's own part of its node: agents.json, and extension.py if there is one."""
    extension = folder / "extension.py"
    if folder.is_symlink() or extension.is_symlink() or (extension.exists() and not extension.is_file()):
        raise Wrong("its folder and the files in it can't be links")
    try:
        _read(folder / "agents.json")
        found = agents.load(folder / "agents.json")
        if (not found and not client.help) or (client.model.name == "mock" and not all(spec.mock for spec in found.values())):
            raise ValueError
        if client.help and not {"help", "help_reply"}.isdisjoint(found):
            raise ValueError
    except Wrong as error:
        raise Wrong(f"agents.json: {error}") from None
    except Exception:  # Whatever it is, its words may hold the file's
        raise Wrong("agents.json is wrong. To see why: python -m agent_service.check") from None
    _check_company(folder, client)
    if client.help:
        try:
            _read(folder / client.help.file)
            help_config.load(folder / client.help.file)
            for extra in _help_files(client, folder)[1:]:
                if extra.is_symlink() or not extra.is_file() or extra.stat().st_size > MOST_BYTES:
                    raise Wrong("its evaluation has to be an ordinary file, not a link, and not large")
        except Wrong as error:
            raise Wrong(f"{client.help.file}: {error}") from None
        except Exception:
            raise Wrong(f"{client.help.file} is wrong. To see why: python -m agent_service.check") from None


def _check_company(folder: Path, client: Client) -> None:
    file = client._company()
    if not file:
        return
    try:
        path = folder / file
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MOST_BYTES:
            raise Wrong("has to be an ordinary file, not a link, and not large")
        found = company_files.read(path)  # Not looked through for keys: certificates are public, and look like keys. It takes no field for a secret
        if bool(found.oidc) != bool(client.secrets.DASHBOARD_OIDC_SECRET):
            raise Wrong("oidc in it and the secret DASHBOARD_OIDC_SECRET belong together")
        rest = found.model_dump(exclude={"saml": {"certificates"}, "groups": True}, exclude_none=True)
        # The ids of clients and tenants are often UUIDs. They aren't secret
        if any(looks_secret(UUID.sub("", one)) for one in _strings(rest)):
            raise Wrong("something in it looks like a key. The client secret belongs in Secret Manager")
    except Wrong as error:
        raise Wrong(f"{file}: {error}") from None
    except ValidationError as error:
        raise Wrong(f"{file}: " + "; ".join(f"{_where(one['loc'])}: {'unknown field' if one['type'] == 'extra_forbidden' else one['msg']}"
                                            for one in error.errors(include_input=False, include_context=False))) from None
    except Exception:
        raise Wrong(f"{file} can't be read") from None


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    for one in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _strings(one)


def _help_files(client: Client, folder: Path) -> List[Path]:
    """The help file, and its evaluation if that is there."""
    if not client.help:
        return []
    file = folder / client.help.file
    named = help_config.load(file).evaluation
    return [file, *([folder / named] if named and ((folder / named).exists() or (folder / named).is_symlink()) else [])]


def load(path: Path) -> Client:
    data = _read(path)
    try:
        client = Client.model_validate(data, strict=True)
    except ValidationError as error:
        raise Wrong("; ".join(f"{_where(one['loc'])}: {'unknown field' if one['type'] == 'extra_forbidden' else one['msg']}"
                              for one in error.errors(include_input=False, include_context=False))) from None
    _asked_of_the_service(client)
    if path.name != f"{client.client}.json":
        raise Wrong("client has to be the file's name")
    folder = path.parent / client.client
    if folder.exists() or folder.is_symlink():
        _check_folder(folder, client)
    elif client.enabled:
        raise Wrong("it's on, so it needs a folder of its name with agents.json")
    return client


class Found(NamedTuple):
    client: Client
    folder: Path


def _shown(path: Path) -> str:
    return str(path) if re.fullmatch(r"[A-Za-z0-9._ /-]+", str(path)) and not looks_secret(path.name) else "a file with an unusual name"


def load_all(places: List[str], only: Optional[List[str]] = None) -> List[Found]:
    """Every file, or an error with all that is wrong. `only`: just these clients' files, so that another's can't be in the way."""
    files = [one for place in map(Path, places) for one in (sorted(place.glob("*.json")) if place.is_dir() else [place])
             if only is None or one.stem in only]
    found, wrong, names, nodes = [], [], set(), set()
    for path in files:
        try:
            client = load(path)
            if client.client in names:
                raise Wrong("another file names the same client")
            if client.control and client.control.node in nodes:
                raise Wrong("control.node: another client has the same")
            names.add(client.client)
            nodes.update([client.control.node] if client.control else [])
            found.append(Found(client, path.parent / client.client))
        except (Wrong, OSError, RecursionError) as error:
            wrong.append(f"{_shown(path)}: {error if isinstance(error, Wrong) else 'it could not be read'}")
    if wrong or (only is None and not files):
        raise Wrong("\n".join(wrong) or "No client files")
    return found


def split(names: str) -> List[str]:
    return list(dict.fromkeys(one for one in re.split(r"[\s,]+", names) if one))


def chosen(found: List[Found], names: Optional[List[str]]) -> List[Found]:
    """In the order that they're named: the first is the one that's tried first."""
    if names is None:
        return sorted(found, key=lambda one: one.client.client)
    by = {one.client.client: one for one in found}
    if not set(names) <= set(by):
        raise Wrong("A client was named that has no file")
    return [by[name] for name in names]


def _place(client: Client, project: Optional[str], region: Optional[str]) -> Tuple[str, str]:
    project, region = client.project or project, client.region or region
    if not (project and re.fullmatch(PROJECT, project) and region and re.fullmatch(REGION, region)):
        raise Wrong(f"{client.client}: it needs a project and a region, in its file or with --project and --region")
    return project, region


def _command(*parts: str) -> str:
    return " ".join(map(shlex.quote, parts))


def _close(client: Client, project: str, region: str) -> List[str]:
    """Only its door to the internet. The service, its database and its secrets stay."""
    return [_command("gcloud", "run", "services", "update", f"{client.client}-agents", "--ingress", "internal",
                     "--project", project, "--region", region, "--quiet")]


def _deploy(one: Found, project: str, region: str, base: str, keep: bool) -> List[str]:
    """`keep`: the base was built just now. A copy of it stays in the client's registry, where its digest can name it later."""
    client, folder = one.client, one.folder
    name, service = client.client, f"{client.client}-agents"
    host = f"{region}-docker.pkg.dev"
    repo = f"{host}/{project}/{service}"
    helping = _help_files(client, folder)
    company = [folder / client._company()] if client._company() else []
    content = base.encode() + b"".join(p.read_bytes() for p in (folder / "agents.json", folder / "extension.py", *helping, *company) if p.exists())
    tag = hashlib.sha256(content).hexdigest()[:12]
    image = f"{repo}/node:{tag}"
    dockerfile = [f"FROM {base}", "COPY agents.json /app/agents.json"]
    if (folder / "extension.py").exists():
        dockerfile += ["COPY extension.py /app/extension.py", "ENV AGENTS_EXTENSION=/app/extension.py"]
    if client.help:
        dockerfile += [*(f"COPY {one.name} /app/{one.name}" for one in helping), f"ENV AGENTS_HELP_FILE=/app/{client.help.file}"]
    dockerfile += [f"COPY {one.name} /app/{one.name}" for one in company]  # The setting that names it is with the others
    at = ["--project", project, "--region", region]
    settings = json.dumps(client.env(), sort_keys=True)
    secrets = ",".join(f"{key}={value}" for key, value in client.secret_env().items())
    file = f'"$WORK/{name}.env.json"'  # `name` has only small letters, digits and dashes
    update = ["gcloud", "run", "services", "update", service]
    describe = ["gcloud", "run", "services", "describe", service, *at, "--format"]
    traffic = _command("gcloud", "run", "services", "update-traffic", service, "--to-latest", *at, "--quiet")
    shut = f'{_close(client, project, region)[0]} || echo "{name} MAY BE OPEN: close it by hand" >&2; rm -rf "$WORK"'
    return [
        _command("gcloud", "auth", "configure-docker", host, "--quiet"),  # First: the base may be in the client's registry
        f"printf '%s\\n' {_command(*dockerfile)} | {_command('docker', 'build', '-q', '--platform', 'linux/amd64', '-t', image, '-f', '-', str(folder))}",
        _command("docker", "run", "--rm", "--platform", "linux/amd64", "--network", "none", image, "python", "-m", "agent_service.check"),
        _command("docker", "push", image),
        *([_command("docker", "tag", base, f"{repo}/base:{tag}"), _command("docker", "push", f"{repo}/base:{tag}")] if keep else []),
        f"printf '%s\\n' {shlex.quote(settings)} > {file}",
        f"INGRESS=\"$({_command(*describe, INGRESS)})\"",
        # No --ingress here: it counts for the whole service at once, and would open the old revision of a closed one
        _command("gcloud", "run", "deploy", service, "--image", image, *at, "--service-account", f"{service}@{project}.iam.gserviceaccount.com",
                 "--set-secrets", secrets, "--min-instances", "0", "--max-instances", "1", "--concurrency", "40",
                 "--timeout", "180", "--cpu", "1", "--memory", "512Mi", "--no-traffic", "--tag", "candidate", "--quiet")
        + f" --env-vars-file {file}",
        f"URL=\"$({_command(*describe, 'value(status.url)')})\"",
        'if [ "${INGRESS:-all}" = all ]; then  # It\'s open: the new revision gets the traffic only if it answers',
        '  answers "https://candidate---${URL#https://}"',
        f"  {traffic}",
        f'  answers "$URL" || {{ echo "{name}: the new revision has the traffic and failed its last check. Set its version back" >&2; exit 1; }}',
        "else  # It's closed: it opens only with the new revision in place, and closes again if anything fails",
        f"  {traffic}",
        f"  trap {shlex.quote(shut)} EXIT",
        "  " + _command(*update, "--ingress", "all", *at, "--quiet"),
        '  answers "$URL"',
        "  trap 'rm -rf \"$WORK\"' EXIT",
        "fi",
    ]


def plan(found: List[Found], project: Optional[str], region: Optional[str], images: Dict[str, str], built: Optional[str] = None) -> str:
    """`built`: the image made in this run for the version of the clients here."""
    lines = ["#!/usr/bin/env bash", "# What a deploy runs, client by client. Nothing has run yet: giving this to bash applies it.",
             "# It holds names of secrets, never values. It stops at the first thing that fails.",
             "set -euo pipefail", 'WORK="$(mktemp -d)"', "trap 'rm -rf \"$WORK\"' EXIT",
             "# Is it up, and closed to a caller without a key?",
             'answers() { curl -fsS --retry 10 --retry-delay 3 --retry-all-errors "$1/api/health" &&'
             ' [ "$(curl -s -o /dev/null -w \'%{http_code}\' "$1/v1/runs")" = 401 ]; }']
    # Closing comes first, because it can't break anything. Then the first client that is on, and only then the others
    for one in sorted(found, key=lambda one: one.client.enabled):
        client = one.client
        where = _place(client, project, region)
        if not client.enabled:
            lines += ["", f"# {client.client}: switched off. Closed to the internet, nothing deleted", *_close(client, *where)]
            continue
        version = client.version
        base = built or images.get(version)
        repo = f"{where[1]}-docker.pkg.dev/{where[0]}/{client.client}-agents/base"
        if not base and re.fullmatch(DIGEST, version):
            base = f"{repo}@{version}"
        elif not base and re.fullmatch(COMMIT, version):
            base = f"{repo}:multipaas-{version}"
        if not base or not re.fullmatch(IMAGE, base):
            raise Wrong(f"{client.client}: say where the image for its version is, with --image VERSION=IMAGE")
        lines += ["", f"# {client.client}: on, version {version}, from {base}", *_deploy(one, *where, base, bool(built))]
    return "\n".join(lines) + "\n"


def commit_of(version: str) -> str:
    """In this repo, with all branches fetched. "" for a digest, which is an image already."""
    if re.fullmatch(DIGEST, version):
        return ""
    ref = "HEAD" if version == "main" else version if re.fullmatch(COMMIT, version) else f"refs/remotes/origin/{version}"
    asked = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"], capture_output=True, text=True)
    if asked.returncode or not re.fullmatch(COMMIT, asked.stdout.strip()):
        raise Wrong("its version isn't a branch or commit of this repo")
    return asked.stdout.strip()


def matrix(places: List[str], names: List[str], project: Optional[str], region: Optional[str], scripts: Path) -> Tuple[Dict[str, Any], List[str]]:
    """What the workflow does for these clients, with each one's script written to `scripts`. And what is wrong.

    Each client is looked at by itself, so that switching one off never waits for another. While anything is wrong,
    nothing is deployed.
    """
    off, on, wrong = [], [], []
    scripts.mkdir(parents=True, exist_ok=True)
    for name in names:
        try:
            if not re.fullmatch(CLIENT, name):
                raise Wrong("that isn't a client's name")
            one, = chosen(load_all(places, [name]), [name])
            client = one.client
            commit = commit_of(client.version) if client.enabled else ""
            script = plan([one], project, region, {}, f"multipaas:{commit}" if commit else None)
        except Wrong as error:
            wrong.append(f"{name if re.fullmatch(CLIENT, name) else 'a name'}: {error}")
            continue
        (scripts / f"{name}.sh").write_text(script)
        (on if client.enabled else off).append({"client": name, "project": _place(client, project, region)[0], "commit": commit,
                                                "plan": hashlib.sha256(script.encode()).hexdigest()})
    commits = sorted({one["commit"] for one in on if one["commit"]})
    if len(commits) > SLOTS:
        wrong.append(f"More than {SLOTS} versions in one run. Deploy fewer at once, with `only`")
    if wrong:
        on, commits = [], []
    for entry in on:
        entry["slot"] = commits.index(entry["commit"]) if entry["commit"] else ""
    found = {"off": off, "first": on[:1], "rest": on[1:], "commits": [{"commit": one, "slot": i} for i, one in enumerate(commits)]}
    return found, wrong


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent_service.clients", description=__doc__.split("\n")[0])
    parser.add_argument("what", choices=["check", "plan", "env", "matrix"])
    parser.add_argument("paths", nargs="+", help="Client files, or folders of them")
    parser.add_argument("--only", help="These clients, in this order, with spaces or commas between them")
    parser.add_argument("--project")
    parser.add_argument("--region")
    parser.add_argument("--just", default="", help="matrix: of those in --only, just these")
    parser.add_argument("--scripts", type=Path, help="matrix: the folder for each client's script")
    parser.add_argument("--image", action="append", default=[], metavar="VERSION=IMAGE", help="The image to build on for a version")
    args = parser.parse_args(argv)
    try:
        names = None if args.only is None else split(args.only)
        if args.what == "matrix":
            if names is None or args.scripts is None:
                raise Wrong("matrix needs --only and --scripts")
            if args.just:
                just = split(args.just)
                if not just or not set(just) <= set(names):  # Only a space isn't all of them
                    raise Wrong("`only` has a name that isn't in CLIENTS_DEPLOY")
                names = [name for name in names if name in just]
            found, wrong = matrix(args.paths, names, args.project, args.region, args.scripts)
            for key, value in found.items():
                print(f"{key}={json.dumps(value)}")
            print(f"failed={'true' if wrong else ''}")
            for one in wrong:  # The workflow ends red, after what could still be done
                print(one, file=sys.stderr)
            return 0
        found = chosen(load_all(args.paths, names), names)
        if args.what == "check":
            print(f"{len(found)} client file(s) are right: {', '.join(one.client.client for one in found)}")
        elif args.what == "env":
            for one in found:
                for key, value in one.client.env().items():
                    print(f"{key}={value}")
                for key, value in one.client.secret_env().items():
                    print(f"{key}=secret:{value}")
        elif args.what == "plan":
            images = dict(one.split("=", 1) for one in args.image if "=" in one)
            if len(images) != len(args.image):
                raise Wrong("--image needs VERSION=IMAGE")
            print(plan(found, args.project, args.region, images), end="")
    except Wrong as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
