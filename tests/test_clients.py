"""The clients' files: what is refused, and what a deploy would run."""
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from agent_service import check, clients
from agent_service.config import Settings

ROOT = Path(__file__).resolve().parent.parent
PLACE = {"project": "made-up-project", "region": "us-central1"}
AT = ["--project", PLACE["project"], "--region", PLACE["region"]]
AGENTS = json.loads((ROOT / "examples/clients/acme/agents.json").read_text())
# Made here, so that no scanner takes the repo to hold keys
FAKE = "Zq7" + "xK9mP2vL8nR4tW6yB1cD3fG5hJ0sA" * 2


def file(name="acme", **more):
    return {"client": name, "enabled": True, "host": "cloudrun", "database": "neon", "version": "main",
            "tools_url": "https://app.example/tools", "model": {"name": "mock"},
            "secrets": {key: f"{name}-agents-{short}:latest" for key, short in
                        (("APP_KEY", "app-key"), ("PASS_KEY", "pass-key"), ("DATABASE_URL", "database-url"))}, **more}


def write(folder, data, name=None, agents=AGENTS):
    name = name or data["client"]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    if agents is not None:
        (folder / name).mkdir(exist_ok=True)
        (folder / name / "agents.json").write_text(json.dumps(agents))
    return path


def refused(tmp_path, capsys, data, name="acme", **more):
    """What is said about a wrong file."""
    write(tmp_path, data, name, **more)
    assert clients.main(["check", str(tmp_path)]) == 1
    said = capsys.readouterr()
    assert said.out == ""
    return said.err


def secrets(name="acme", **more):
    return {**file(name)["secrets"], **more}


def test_the_files_here_are_right(capsys):
    assert clients.main(["check", str(ROOT / "clients"), str(ROOT / "examples/clients")]) == 0, capsys.readouterr().err


def test_every_setting_of_the_service_has_its_place():
    """A new one has to be added to the files too, or named here with why not."""
    full = file(model={"name": "m", "url": "https://models.example/v1", "backups": ["n", "o"], "seconds": 30},
                dashboard={"url": "https://a.example", "note": "n", "shows": ["tokens", "limit"], "from_app": "viewer", "factor": "required", "company": "company.json", "reviews": "quarterly"},
                help={"file": "help.json", "per_user_per_hour": 5},
                control={"node": "n1", "connection": "read", "url": "https://control.example"}, alerts={"kind": "ntfy"},
                traces={"endpoint": "https://otel.example", "with_org": True},
                limits={"model_calls_per_run": 3, "usd_per_run": 0.01, "usd_per_day": 1, "usd_per_day_per_company": 1, "runs_per_minute": 2,
                        "tool_seconds": 5, "stale_seconds": 30, "keep_text_days": 30, "keep_facts_days": 365},
                secrets=secrets(**{key: f"acme-agents-{key.lower().replace('_', '-')}:3" for key in clients.Secrets.model_fields
                                   if key not in ("APP_KEY", "PASS_KEY", "DATABASE_URL")}))
    client = clients.Client.model_validate(full, strict=True)
    clients._asked_of_the_service(client)
    env = {**client.env(), **client.secret_env()}
    ours = {f"AGENTS_{name.upper()}" for name in Settings.model_fields} - {
        "AGENTS_AGENTS_FILE", "AGENTS_EXTENSION", "AGENTS_RELEASE",
        "AGENTS_HELP_PROMPT", "AGENTS_HELP_EMBEDDING_URL",  # For evaluations and tests: a client runs what is the default
        "AGENTS_DASHBOARD_VISITORS"}  # Only for our demo: a client's file can't open the dashboard to strangers
    assert set(env) == ours
    assert env["AGENTS_BACKUP_MODELS"] == "n,o" and env["AGENTS_DASHBOARD_SHOWS"] == "tokens,limit" and env["AGENTS_OTEL_WITH_ORG"] == "true"
    # And the service reads them as they are
    values = {key: "a" * 40 for key in client.secret_env()}
    values.update(AGENTS_PASS_KEY="p" * 40, AGENTS_DATABASE_URL="postgresql://u@db/d", AGENTS_ALERT_URL="https://a.example/x",
                  AGENTS_OTEL_HEADERS="a=b", AGENTS_DASHBOARD_FACTOR_KEY="A" * 43, AGENTS_CONTROL_PUBLIC_KEYS=json.dumps({"k": "A" * 43}),
                  AGENTS_CONTROL_EVENT_KEY=json.dumps({"kid": "k", "key": "A" * 43}))
    given = {**client.env(), **values, "AGENTS_AGENTS_FILE": "agents.json"}
    read = subprocess.run([sys.executable, "-c", "from agent_service.config import Settings as S; s = S(); print(s.keep_text_days, s.backup_models)"],
                          env={**given, "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, cwd=ROOT)
    assert read.stdout == "30 n,o\n", read.stderr



def test_company_sign_in_has_a_file_of_its_own(tmp_path, capsys):
    """Certificates are public and look like keys, so they may be in it. The client's secret may not."""
    from tests.company_helpers import GROUPS, Saml
    made = Saml()
    oidc = {"issuer": "https://login.microsoftonline.com/3f2b9c1e-8a47-4d2b-9e61-0c5a7f4d2b18/v2.0", "client_id": "9e61b9c1-8a47-4d2b-9e61-0c5a7f4d2b18"}
    good = {"company": "Acme", "groups": GROUPS, "saml": {"entity_id": made.entity, "sso_url": made.url, "certificates": [made.certificate]}}
    data = file(dashboard={"url": "https://a.example", "company": "company.json"})
    secret = secrets(DASHBOARD_OIDC_SECRET="acme-agents-oidc:1")
    write(tmp_path, data)

    def check(said, **more):
        (tmp_path / "acme.json").write_text(json.dumps({**data, **more}))
        (tmp_path / "acme/company.json").write_text(said if isinstance(said, str) else json.dumps(said))
        done = clients.main(["check", str(tmp_path)])
        return done, capsys.readouterr().err
    assert check(good)[0] == 0
    assert check({**good, "oidc": oidc}, secrets=secret)[0] == 0
    script = plan(capsys, tmp_path, "--image", "main=reg.example/m:1", "--project", "some-project", "--region", "us-central1")
    assert "COPY company.json /app/company.json" in script and "/app/company.json" in script and "AGENTS_DASHBOARD_OIDC_SECRET=acme-agents-oidc:1" in script
    for said, more, words in [({**good, "oidc": oidc}, {}, "belong together"), (good, {"secrets": secret}, "belong together"), ("{", {}, "company.json"),
                              ({**good, "oidc": {**oidc, "client_secret": FAKE}}, {"secrets": secret}, "unknown field"),
                              ({**good, "oidc": {**oidc, "client_id": FAKE[:40]}}, {"secrets": secret}, "looks like a key"), ({**good, "groups": {}}, {}, "nobody could get in")]:
        done, shown = check(said, **more)
        assert done == 1 and words in shown and FAKE[:12] not in shown, (words, shown)
    (tmp_path / "acme/company.json").unlink()
    assert clients.main(["check", str(tmp_path)]) == 1


def test_only_what_the_file_says_is_set():
    client = clients.Client.model_validate(file(), strict=True)
    assert client.env() == {"AGENTS_CLIENT": "acme", "AGENTS_TOOLS_URL": "https://app.example/tools", "AGENTS_MODEL": "mock"}


def test_this_computers_settings_are_not_the_clients(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENTS_DASHBOARD_URL", "https://other.example")
    monkeypatch.setenv("AGENTS_MODEL", "real")
    write(tmp_path, file(database="none", secrets={k: v for k, v in secrets().items() if k != "DATABASE_URL"}))
    assert clients.main(["check", str(tmp_path)]) == 0, capsys.readouterr().err


@pytest.mark.parametrize("key", [
    "sk-" + FAKE[:30], "sk_live_" + FAKE[:24], "hf_" + FAKE[:30], "ghp_" + FAKE[:36], "github_pat_" + FAKE, "AKIA" + "ABCD1234" * 2,
    "AIza" + FAKE[:35], "xoxb-1234-abcd", "npg_" + FAKE[:12], "whsec_" + FAKE[:20], "-----BEGIN PRIVATE KEY-----",
    "postgres://u:pw@db.example/d", "postgresql://db.example/d", "redis://:pw@cache.example", "https://u:pw@app.example/t",
    "https://hooks.slack.com/services/T0/B0/abc", "password=hunter2", "Bearer " + FAKE[:30], "eyJhbGciOiJ9.eyJzdWIiOiJ9.c2ln",
    "3f2b9c1e-8a47-4d2b-9e61-0c5a7f4d2b18", "9f86d081884c7d659a2feaa0c55ad015" * 2, FAKE[:43], "aB3-dE6_gH9.jK2-mN5_pQ8-" + FAKE[:32],
])
@pytest.mark.parametrize("where", ["note", "model", "tools_url", "secret", "key", "extra", "deep", "client", "version", "agents"])
def test_a_key_is_refused_wherever_it_is_and_never_shown(tmp_path, capsys, key, where):
    if where == "version" and re.fullmatch(clients.COMMIT, key):
        pytest.skip("a commit has this shape")
    changes = {"note": {"dashboard": {"note": f"see {key}"}}, "model": {"model": {"name": key}},
               "tools_url": {"tools_url": f"https://app.example/{key}"}, "secret": {"secrets": secrets(APP_KEY=key)},
               "key": {key: "x"}, "extra": {"note": key}, "deep": {"limits": {"more": [{"x": key}]}}, "client": {"client": key},
               "version": {"version": key}, "agents": {}}[where]
    agents = json.loads(json.dumps(AGENTS))
    if where == "agents":
        agents["agents"]["assistant"]["instructions"] += " " + key
    said = refused(tmp_path, capsys, {**file(), **changes}, agents=agents)
    assert "looks like a key or connection string" in said
    assert key not in said and FAKE[:12] not in said


def test_ordinary_names_are_not_taken_for_keys():
    for one in ["accounts/fireworks/models/llama-v3p1-70b-instruct", "Qwen/Qwen3-235B-A22B-Instruct-2507", "meta-llama/Llama-3.3-70B-Instruct-Turbo",
                "openai/gpt-oss-120b", "acme-agents-database-url:latest", "https://acme-agents-123456789012.us-central1.run.app",
                "risk-assessment-for-the-quarter", "Ask your administrator about tokens and passwords.", "feature/refunds-2026-q4"]:
        assert not clients.looks_secret(one), one
    for one in [*ROOT.glob("examples/**/agents.json"), ROOT / "demo/agents.json", ROOT / "template/node/agents.json"]:
        clients._read(one)


@pytest.mark.parametrize("changes, says", [
    ({"surprise": 1}, "unknown field"),
    ({"model": {"name": "mock", "temperature": 1}}, "model.(another field): unknown field"),
    ({"limits": {"usd_per_week": 1}}, "unknown field"),
    ({"secrets": secrets(AGENTS_APP_KEY="acme-agents-x:latest")}, "unknown field"),
    ({"enabled": "false"}, "enabled"),
    ({"enabled": 0}, "enabled"),
    ({"limits": {"runs_per_minute": "5"}}, "limits.runs_per_minute"),
    ({"limits": {"usd_per_day": 0}}, "limits.usd_per_day"),
    ({"limits": {"keep_facts_days": 30}}, "keep_text_days"),
    ({"limits": {"keep_text_days": 60, "keep_facts_days": 30}}, "keep_text_days"),
    ({"host": "heroku"}, "host"),
    ({"host": "aws-eks"}, "aws-eks isn't built yet"),
    ({"database": "sqlite"}, "database"),
    ({"database": "none"}, "database"),
    ({"tools_url": "http://app.example/t"}, "tools_url"),
    ({"tools_url": "https://app.example/t?to=x"}, "tools_url"),
    ({"tools_url": "https://app.example/t\n"}, "tools_url"),
    ({"model": {"name": "real-one"}}, "model_api_key"),
    ({"model": {"name": "a b;rm"}}, "model.name"),
    ({"model": {"name": "mock", "backups": ["a,b"]}}, "model.backups"),
    ({"dashboard": {"from_app": "viewer"}}, "dashboard_from_app needs dashboard_url"),
    ({"dashboard": {"reviews": "quarterly"}}, "dashboard_reviews needs dashboard_url"),
    ({"dashboard": {"from_app": "owner"}}, "dashboard.from_app"),
    ({"dashboard": {"shows": ["salaries"]}}, "dashboard.shows"),
    ({"dashboard": {"note": "a\nb"}}, "dashboard.note"),
    ({"dashboard": {"url": "https://a.example"}, "database": "none", "secrets": {k: v for k, v in secrets().items() if k != "DATABASE_URL"}},
     "needs database_url"),
    ({"control": {"node": "n"}}, "Control needs"),
    ({"secrets": secrets(ALERT_TOKEN="acme-agents-alert-token:latest")}, "alert_token needs alert_url"),
    ({"secrets": secrets(PASS_KEY="acme-agents-app-key:latest")}, "the same secret"),
    ({"secrets": {k: v for k, v in secrets().items() if k != "PASS_KEY"}}, "secrets.PASS_KEY"),
    ({"secrets": secrets(APP_KEY="birch-agents-app-key:latest")}, "has to start with this client's name"),
    ({"secrets": secrets(APP_KEY="acme-app-key:latest")}, "has to start with this client's name"),
    ({"secrets": secrets(APP_KEY="projects/other/secrets/acme-agents-app-key:latest")}, "secrets.APP_KEY"),
    ({"secrets": secrets(APP_KEY="acme-agents-x:latest,AGENTS_PASS_KEY=birch-agents-pass-key:latest")}, "secrets.APP_KEY"),
    ({"secrets": secrets(APP_KEY="acme-agents-x")}, "secrets.APP_KEY"),
    ({"secrets": secrets(APP_KEY="acme-agents-$(id):latest")}, "secrets.APP_KEY"),
    ({"service": "birch-agents"}, "unknown field"),
    ({"project": "x; rm -rf /"}, "project"),
    ({"region": "--all"}, "region"),
    ({"version": "--upload-pack=x"}, "version"),
    ({"version": "a..b"}, "version"),
    ({"version": "a;b"}, "version"),
    ({"version": "$(id)"}, "version"),
    ({"version": "branch.lock"}, "version"),
    ({"version": "sha256:abc"}, "version"),
])
def test_wrong_files_are_refused(tmp_path, capsys, changes, says):
    assert says in refused(tmp_path, capsys, {**file(), **changes})


@pytest.mark.parametrize("name", ["a", "Acme", "acme_1", "acme-", "a b", "acme;id", "$(id)", "../acme", "acme/x", "-acme", "1acme",
                                  "acme-agents", "agents", "agents-acme", "a" * 24, "acme\n"])
def test_wrong_names_are_refused(tmp_path, capsys, name):
    assert "client" in refused(tmp_path, capsys, {**file(), "client": name}, name="acme")


def test_the_name_is_the_files_and_no_two_are_the_same(tmp_path, capsys):
    assert "the file's name" in refused(tmp_path / "1", capsys, file("birch"), name="acme")
    write(tmp_path / "2", file()), write(tmp_path / "3", file())
    assert clients.main(["check", str(tmp_path / "2"), str(tmp_path / "3")]) == 1
    assert "another file names the same client" in capsys.readouterr().err


def test_two_clients_cant_be_one_node_for_control(tmp_path, capsys):
    for name in ("acme", "birch"):
        write(tmp_path, file(name, dashboard={"url": f"https://{name}.example"}, control={"node": "one"},
                             secrets=secrets(name, CONTROL_PUBLIC_KEYS=f"{name}-agents-control-keys:1")))
    assert clients.main(["check", str(tmp_path)]) == 1
    assert "control.node" in capsys.readouterr().err


@pytest.mark.parametrize("text, says", [
    ('{"client": "acme", "client": "acme"}', "twice"), ('{"limits": {"usd_per_day": NaN}}', "finite"), ('{"a": 1e999}', "finite"),
    ("[" * 100_000, "JSON"), ("{", "JSON"), ("[]", "the file"), (" " * 300_000, "not large"),
])
def test_files_that_cant_be_read_are_refused(tmp_path, capsys, text, says):
    assert says in refused(tmp_path, capsys, text)


def test_links_are_refused(tmp_path, capsys):
    real = write(tmp_path / "real", file())
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "acme.json").symlink_to(real)
    assert clients.main(["check", str(linked)]) == 1
    assert "not a link" in capsys.readouterr().err
    for target in ("acme", "acme/agents.json", "acme/extension.py"):
        folder = tmp_path / target.replace("/", "-")
        write(folder, file(), agents=None if target == "acme" else AGENTS)
        (folder / target).unlink(missing_ok=True)
        (folder / target).symlink_to(tmp_path / "real" / "acme" / ("" if target == "acme" else "agents.json"))
        assert clients.main(["check", str(folder)]) == 1, target
        assert "link" in capsys.readouterr().err


def test_a_client_that_is_on_needs_agents_that_work(tmp_path, capsys):
    assert "needs a folder" in refused(tmp_path / "1", capsys, file(), agents=None)
    assert "agents.json is wrong" in refused(tmp_path / "2", capsys, file(), agents={"agents": {"a": {"version": "1"}}})
    no_mock = {"agents": {"a": {k: v for k, v in AGENTS["agents"]["assistant"].items() if k != "mock"}}}
    assert "agents.json is wrong" in refused(tmp_path / "3", capsys, file(), agents=no_mock)
    write(tmp_path / "4", file(enabled=False), agents=None)
    assert clients.main(["check", str(tmp_path / "4")]) == 0


def plan(capsys, folder, *more):
    assert clients.main(["plan", str(folder), *AT, *more]) == 0, capsys.readouterr().err
    return capsys.readouterr().out


def test_the_plan_says_per_client_what_would_run(tmp_path, capsys):
    write(tmp_path, file("acme")), write(tmp_path, file("birch", enabled=False), agents=None)
    write(tmp_path, file("cedar", version="sha256:" + "a" * 64, project="cedar-project", region="europe-west1"))
    script = plan(capsys, tmp_path, "--image", "main=multipaas", "--only", "cedar acme,birch")
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
    # Closing first, then the others in the order given
    assert script.index("# birch: switched off") < script.index("# cedar: on") < script.index("# acme: on")
    birch = script[script.index("# birch"):script.index("# cedar")]
    assert [line for line in birch.splitlines() if line.startswith("gcloud")] == [
        "gcloud run services update birch-agents --ingress internal --project made-up-project --region us-central1 --quiet"]
    assert "FROM europe-west1-docker.pkg.dev/cedar-project/cedar-agents/base@sha256:" + "a" * 64 in script
    assert "--project cedar-project --region europe-west1" in script
    assert "--service-account acme-agents@made-up-project.iam.gserviceaccount.com" in script
    assert "--set-secrets AGENTS_APP_KEY=acme-agents-app-key:latest," in script
    assert not re.search(r"\b(delete|remove|add-iam-policy-binding|set-iam-policy|invoker|allow-unauthenticated|create)\b", script)


def test_where_the_image_of_a_version_comes_from(tmp_path, capsys):
    commit = "b" * 40
    write(tmp_path, file(version=commit))
    assert f"/acme-agents/base:multipaas-{commit}" in plan(capsys, tmp_path)  # The copy that was kept
    write(tmp_path, file(version="fix/one"))
    assert "FROM us.example/x@sha256:1" in plan(capsys, tmp_path, "--image", "fix/one=us.example/x@sha256:1")
    for more in ([], ["--image", "fix/one=x; rm -rf /"], ["--image", "nonsense"]):
        assert clients.main(["plan", str(tmp_path), *AT, *more]) == 1
        assert "rm -rf" not in capsys.readouterr().err
    assert clients.main(["plan", str(tmp_path), "--image", "fix/one=m"]) == 1
    assert "project and a region" in capsys.readouterr().err
    assert clients.main(["plan", str(tmp_path), *AT, "--only", "birch"]) == 1
    assert "no file" in capsys.readouterr().err


def test_words_in_a_file_stay_words_in_the_script(tmp_path, capsys):
    note = "'; touch HACKED; echo ' $(touch HACKED) `touch HACKED`"
    write(tmp_path / "it's here", file(dashboard={"url": "https://a.example", "note": note}))
    run, ran = fake_cloud(tmp_path, plan(capsys, tmp_path / "it's here", "--image", "main=multipaas"))
    assert run.returncode == 0, run.stderr
    assert not list(tmp_path.rglob("HACKED")) and not (ROOT / "HACKED").exists()
    assert json.loads((tmp_path / "env.json").read_text())["AGENTS_DASHBOARD_NOTE"] == note


# Stand-ins for docker, gcloud and curl. They keep what a service's door and traffic are, and note if a closed one
# was ever open with its old revision
FAKE_TOOL = """#!/usr/bin/env bash
line="$(basename "$0") $*"
echo "$line" >> "$FAKES/ran"
for one in "$@"; do if [[ "$one" == *.env.json ]]; then cp "$one" "$FAKES/env.json"; fi; done
if [[ "$1" == build ]]; then cat > /dev/null; fi
if [[ -n "${FAIL:-}" && "$line" == *"$FAIL"* ]]; then exit 1; fi
now() { cat "$FAKES/$1" 2>/dev/null || echo "$2"; }
case "$line" in
  *annotations*) now ingress "${INGRESS_WAS-all}" ;;
  *status.url*) echo https://service.example ;;
  *http_code*) printf 401 ;;
  *"--ingress all"*) echo all > "$FAKES/ingress" ;;
  *"--ingress internal"*) echo internal > "$FAKES/ingress" ;;
  *update-traffic*) echo new > "$FAKES/traffic" ;;
esac
if [[ "${INGRESS_WAS-all}" == internal && "$(now ingress internal)" == all && "$(now traffic old)" == old ]]; then echo yes > "$FAKES/exposed"; fi
"""


def fake_cloud(folder, script, fail=None, ingress="all"):
    """Run a plan with the stand-ins, and say what they were asked."""
    tools = folder / "tools"
    tools.mkdir(exist_ok=True)
    for name in ("docker", "gcloud", "curl"):
        (tools / name).write_text(FAKE_TOOL)
        (tools / name).chmod(0o755)
    for one in ("ran", "ingress", "traffic", "exposed"):
        (folder / one).unlink(missing_ok=True)
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "FAKES": str(folder), "INGRESS_WAS": ingress, **({"FAIL": fail} if fail else {})}
    run = subprocess.run([shutil.which("bash")], input=script, text=True, env=env, cwd=ROOT, capture_output=True)
    return run, (folder / "ran").read_text().splitlines()


def state(folder, name, otherwise):
    return (folder / name).read_text().strip() if (folder / name).exists() else otherwise


def steps(ran):
    """The parts of a deploy that matter for who sees what, in order."""
    marks = {"configure-docker": "sign in", "docker build": "build", "agent_service.check": "check", "docker push": "push", "docker tag": "keep",
             "run deploy": "deploy", "update-traffic": "traffic", "--ingress all": "open", "--ingress internal": "close",
             "candidate---service.example/api": "try new", "candidate---service.example/v1": "new refuses", " https://service.example/api": "try",
             " https://service.example/v1": "refuses"}
    return [name for line in ran for mark, name in marks.items() if mark in line]


BUILT = ["sign in", "build", "check", "push", "deploy"]


@pytest.mark.parametrize("ingress, then", [
    ("all", ["try new", "new refuses", "traffic", "try", "refuses"]),
    ("", ["try new", "new refuses", "traffic", "try", "refuses"]),  # Never set, which Cloud Run takes as all
    ("internal", ["traffic", "open", "try", "refuses"]),
    ("internal-and-cloud-load-balancing", ["traffic", "open", "try", "refuses"]),
])
def test_an_open_client_and_one_coming_back_on(tmp_path, capsys, ingress, then):
    write(tmp_path / "c", file())
    script = plan(capsys, tmp_path / "c", "--image", "main=multipaas")
    run, ran = fake_cloud(tmp_path, script, ingress=ingress)
    assert run.returncode == 0, run.stderr
    assert steps(ran) == BUILT + then
    assert "--ingress" not in next(line for line in ran if "run deploy" in line)
    assert not (tmp_path / "exposed").exists()


@pytest.mark.parametrize("fail", ["configure-docker", "docker build", "agent_service.check", "docker push", "run deploy", "update-traffic",
                                  "--ingress all", " https://service.example/api", " https://service.example/v1"])
def test_a_closed_client_stays_closed_if_anything_fails(tmp_path, capsys, fail):
    write(tmp_path / "c", file())
    run, ran = fake_cloud(tmp_path, plan(capsys, tmp_path / "c", "--image", "main=multipaas"), fail, ingress="internal")
    assert run.returncode != 0
    assert state(tmp_path, "ingress", "internal") == "internal", ran
    assert not (tmp_path / "exposed").exists()
    assert ("close" in steps(ran)) == (fail in ("--ingress all", " https://service.example/api", " https://service.example/v1")), ran


def test_it_says_when_it_could_not_close_again(tmp_path, capsys):
    write(tmp_path / "c", file())
    script = plan(capsys, tmp_path / "c", "--image", "main=multipaas")
    # Both the check and the closing fail
    run, _ = fake_cloud(tmp_path, script.replace("--ingress internal", "--ingress internal --no-such"), "no-such", "internal")
    assert "MAY BE OPEN" not in run.stderr and run.returncode == 0  # Nothing failed before the trap was taken away
    broken = script.replace('  answers "$URL"\n  trap', '  false\n  trap').replace("--ingress internal", "--ingress internal --no-such")
    run, _ = fake_cloud(tmp_path, broken, "no-such", "internal")
    assert run.returncode != 0 and "acme MAY BE OPEN" in run.stderr


@pytest.mark.parametrize("fail, switched", [("candidate---service.example/api", False), ("candidate---service.example/v1", False),
                                            (" https://service.example/api", True), (" https://service.example/v1", True)])
def test_an_open_client_gets_the_new_revision_only_if_it_answers(tmp_path, capsys, fail, switched):
    write(tmp_path / "c", file())
    run, _ = fake_cloud(tmp_path, plan(capsys, tmp_path / "c", "--image", "main=multipaas"), fail)
    assert run.returncode != 0
    assert state(tmp_path, "traffic", "old") == ("new" if switched else "old")
    assert ("has the traffic and failed" in run.stderr) == switched


def test_docker_signs_in_before_it_reads_the_clients_registry(tmp_path, capsys):
    write(tmp_path / "c", file(version="sha256:" + "a" * 64))
    run, ran = fake_cloud(tmp_path, plan(capsys, tmp_path / "c"))
    assert run.returncode == 0, run.stderr
    assert steps(ran)[:2] == ["sign in", "build"] and "keep" not in steps(ran)


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo with two commits, the first also as the branch fix/one."""
    git(tmp_path, "init", "-q"), git(tmp_path, "commit", "-q", "--allow-empty", "-m", "one")
    first = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "update-ref", "refs/remotes/origin/fix/one", first), git(tmp_path, "commit", "-q", "--allow-empty", "-m", "two")
    monkeypatch.chdir(tmp_path)
    return git(tmp_path, "rev-parse", "HEAD"), first


def matrix(capsys, names, just=""):
    assert clients.main(["matrix", "clients", *AT, "--only", names, "--just", just, "--scripts", "plans"]) == 0, capsys.readouterr().err
    said = capsys.readouterr()
    found = {key: json.loads(value or '""') for key, _, value in (line.partition("=") for line in said.out.splitlines()) if key != "failed"}
    return found, "failed=true" in said.out.splitlines(), said.err


def test_the_workflow_gets_a_script_for_each_client(tmp_path, capsys, repo):
    head, first = repo
    for name, version in (("acme", "main"), ("birch", "fix/one"), ("cedar", first), ("dune", "sha256:" + "c" * 64)):
        write(tmp_path / "clients", file(name, version=version))
    write(tmp_path / "clients", file("elm", enabled=False, version="gone"), agents=None)
    found, failed, _ = matrix(capsys, "acme birch,cedar dune elm")
    assert not failed
    on = found["first"] + found["rest"]
    assert [one["commit"] for one in on] == [head, first, first, ""]
    assert [one["client"] for one in found["off"]] == ["elm"]
    assert found["commits"] == [{"commit": one, "slot": i} for i, one in enumerate(sorted([head, first]))]
    assert [found["commits"][one["slot"]]["commit"] for one in on[:3]] == [head, first, first]
    for one in [*on, *found["off"]]:
        script = (tmp_path / "plans" / f"{one['client']}.sh").read_bytes()
        assert hashlib.sha256(script).hexdigest() == one["plan"]
    script = (tmp_path / "plans" / "acme.sh").read_text()
    assert f"docker tag multipaas:{head} us-central1-docker.pkg.dev/made-up-project/acme-agents/base:" in script  # Kept, to undo by digest
    assert "docker tag" not in (tmp_path / "plans" / "dune.sh").read_text()
    run, ran = fake_cloud(tmp_path, script)
    assert run.returncode == 0 and steps(ran)[:6] == ["sign in", "build", "check", "push", "keep", "push"]


def test_one_clients_fault_never_blocks_switching_off_another(tmp_path, capsys, repo):
    write(tmp_path / "clients", file("acme", enabled=False), agents=None)
    write(tmp_path / "clients", file("birch", version="no-such-branch"))
    write(tmp_path / "clients", {**file("cedar"), "surprise": 1})
    write(tmp_path / "clients", file("dune"))
    found, failed, said = matrix(capsys, "birch cedar missing Bad;name acme dune")
    assert failed and [one["client"] for one in found["off"]] == ["acme"] and (tmp_path / "plans" / "acme.sh").exists()
    assert found["first"] == found["rest"] == found["commits"] == []  # Nothing is deployed while something is wrong
    for words in ("birch: its version isn't", "cedar: ", "unknown field", "missing: A client was named that has no file", "a name: that isn't"):
        assert words in said
    # `only` leaves the others' faults out: to switch off, or to undo
    for just, key in (("acme", "off"), ("dune", "first")):
        found, failed, _ = matrix(capsys, "birch cedar acme dune", just)
        assert not failed and [one["client"] for one in found[key]] == [just]
    assert clients.main(["plan", "clients", *AT, "--only", "acme"]) == 0  # Only the named file is read
    assert clients.main(["check", "clients"]) == 1  # And CI reads them all
    for just in ("other", "dune other", " ", ","):
        assert clients.main(["matrix", "clients", *AT, "--only", "acme dune", "--just", just, "--scripts", "plans"]) == 1
        assert "CLIENTS_DEPLOY" in capsys.readouterr().err


def test_more_versions_than_the_workflow_can_hand_over_are_refused(tmp_path, capsys, repo):
    names = [f"c{i}" for i in range(clients.SLOTS + 1)]
    for i, name in enumerate(names):
        git(tmp_path, "commit", "-q", "--allow-empty", "-m", name)
        write(tmp_path / "clients", file(name, version=git(tmp_path, "rev-parse", "HEAD")))
    found, failed, said = matrix(capsys, " ".join(names))
    assert failed and "versions in one run" in said and found["first"] == []


@pytest.mark.parametrize("parameters", [
    {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "purple-zebra"}}},
    {"type": "object", "additionalProperties": False, "required": "purple-zebra"},
])
def test_a_wrong_schema_in_agents_json_shows_nothing_of_it(tmp_path, capsys, monkeypatch, parameters):
    agents = json.loads(json.dumps(AGENTS))
    agents["agents"]["assistant"]["tools"] = [{"name": "a", "title": "A", "description": "A", "changes": False, "mode": "on", "parameters": parameters}]
    assert "agents.json is wrong" in refused(tmp_path, capsys, file(), agents=agents)
    # Also the check that runs in the client's node
    monkeypatch.setenv("AGENTS_AGENTS_FILE", str(tmp_path / "acme" / "agents.json"))
    monkeypatch.delenv("AGENTS_EXTENSION", raising=False)
    assert check.main() == 1
    said = capsys.readouterr().out
    assert "isn't a JSON Schema" in said and "purple-zebra" not in said


def step(name):
    """The script of one step of the deploy action."""
    action = (ROOT / ".github/actions/deploy-client/action.yml").read_text()
    block = action[action.index(f"- name: {name}"):]
    lines = block[block.index("run: |\n") + 7:].split("\n")
    return textwrap.dedent("\n".join(itertools.takewhile(lambda line: line.startswith("        ") or not line, lines)))


def test_a_run_from_before_main_moved_changes_nothing(tmp_path):
    (tmp_path / "gh").write_text('#!/bin/bash\necho "$MAIN"\n')
    (tmp_path / "gh").chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": "a" * 40}
    for main, code in (("a" * 40, 0), ("b" * 40, 1), ("", 1)):
        assert subprocess.run(["bash", "-c", step("Is this still main?")], env={**env, "MAIN": main}, capture_output=True).returncode == code
    action = (ROOT / ".github/actions/deploy-client/action.yml").read_text()
    assert action.index("Is this still main?") < action.index("google-github-actions/auth@")


@pytest.mark.skipif(not shutil.which("sha256sum"), reason="needs sha256sum")
def test_what_was_handed_over_is_checked(tmp_path):
    (tmp_path / "plans").mkdir(), (tmp_path / "image").mkdir()
    (tmp_path / "plans/acme.sh").write_text("plan")
    (tmp_path / "image/image.tar.gz").write_text("image")
    (tmp_path / "docker").write_text('#!/bin/bash\necho "$*" >> "$RUNNER_TEMP/ran"\ncat > /dev/null 2>&1 <&0 || true\n')
    (tmp_path / "docker").chmod(0o755)
    good = {"CLIENT": "acme", "PLAN": hashlib.sha256(b"plan").hexdigest(), "COMMIT": "c" * 40, "SUM": hashlib.sha256(b"image").hexdigest()}
    for changes, code in (({}, 0), ({"PLAN": "0" * 64}, 1), ({"SUM": "0" * 64}, 1), ({"SUM": ""}, 1)):
        (tmp_path / "ran").unlink(missing_ok=True)
        env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path), **good, **changes}
        run = subprocess.run(["bash", "-c", step("Check what was handed over")], env=env, capture_output=True, stdin=subprocess.DEVNULL)
        assert run.returncode == code, run.stderr
        assert (tmp_path / "ran").exists() == (code == 0)  # Nothing is loaded before both are right


def test_the_workflow_only_starts_by_hand_and_pins_what_it_uses():
    workflow = (ROOT / ".github/workflows/clients.yml").read_text()
    action = (ROOT / ".github/actions/deploy-client/action.yml").read_text()
    triggers = workflow[workflow.index("\non:"):workflow.index("\npermissions:")]
    assert re.findall(r"^  (\w+):", triggers, re.M) == ["workflow_dispatch"]
    assert "github.ref == 'refs/heads/main' && vars.CLIENTS_DEPLOY != ''" in workflow
    assert "DEPLOYER_SA" not in workflow + action and "DEMO" not in workflow + action
    # A job that can sign in installs nothing, and runs the script that was shown
    assert "pip install" not in action and "setup-python" not in action and workflow.count("pip install") == 1
    assert "id-token" not in workflow[:workflow.index("\n  off:")]
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert all(f"sum{i}: ${{{{ inputs.slot == {i} &&" in ci for i in range(clients.SLOTS)) and f"sum{clients.SLOTS}:" not in ci
    assert "cache: \"${{ inputs.ref == '' && 'pip' || '' }}\"" in ci
    for used in re.findall(r"uses: (\S+)", workflow + action):
        assert used.startswith("./") or re.fullmatch(r"[^@]+@[0-9a-f]{40}", used), used
    for text in (workflow, action):
        for block in re.findall(r"run: \|\n((?: {8,}.*\n|\n)+)|run: (?!\|)(.*)", text):
            assert "${{" not in "".join(block)  # Nothing is put into a shell's words
