"""The clients' files: what is refused, and what a deploy would run."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agent_service import clients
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
                dashboard={"url": "https://a.example", "note": "n", "shows": ["tokens", "limit"], "from_app": "viewer"},
                control={"node": "n1", "connection": "read", "url": "https://control.example"}, alerts={"kind": "ntfy"},
                traces={"endpoint": "https://otel.example", "with_org": True},
                limits={"model_calls_per_run": 3, "usd_per_run": 0.01, "usd_per_day": 1, "usd_per_day_per_company": 1, "runs_per_minute": 2,
                        "tool_seconds": 5, "stale_seconds": 30, "keep_text_days": 30, "keep_facts_days": 365},
                secrets=secrets(**{key: f"acme-agents-{key.lower().replace('_', '-')}:3" for key in clients.Secrets.model_fields
                                   if key not in ("APP_KEY", "PASS_KEY", "DATABASE_URL")}))
    client = clients.Client.model_validate(full, strict=True)
    clients._asked_of_the_service(client)
    env = {**client.env(), **client.secret_env()}
    ours = {f"AGENTS_{name.upper()}" for name in Settings.model_fields} - {"AGENTS_AGENTS_FILE", "AGENTS_EXTENSION", "AGENTS_RELEASE"}
    assert set(env) == ours
    assert env["AGENTS_BACKUP_MODELS"] == "n,o" and env["AGENTS_DASHBOARD_SHOWS"] == "tokens,limit" and env["AGENTS_OTEL_WITH_ORG"] == "true"
    # And the service reads them as they are
    values = {key: "a" * 40 for key in client.secret_env()}
    values.update(AGENTS_PASS_KEY="p" * 40, AGENTS_DATABASE_URL="postgresql://u@db/d", AGENTS_ALERT_URL="https://a.example/x",
                  AGENTS_OTEL_HEADERS="a=b", AGENTS_CONTROL_PUBLIC_KEYS=json.dumps({"k": "A" * 43}),
                  AGENTS_CONTROL_EVENT_KEY=json.dumps({"kid": "k", "key": "A" * 43}))
    given = {**client.env(), **values, "AGENTS_AGENTS_FILE": "agents.json"}
    read = subprocess.run([sys.executable, "-c", "from agent_service.config import Settings as S; s = S(); print(s.keep_text_days, s.backup_models)"],
                          env={**given, "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, cwd=ROOT)
    assert read.stdout == "30 n,o\n", read.stderr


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
    script = plan(capsys, tmp_path, "--built", "multipaas", "--only", "cedar acme,birch")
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
    assert clients.main(["plan", str(tmp_path), "--built", "m"]) == 1
    assert "project and a region" in capsys.readouterr().err
    assert clients.main(["plan", str(tmp_path), *AT, "--built", "m", "--only", "birch"]) == 1
    assert "no file" in capsys.readouterr().err


def test_words_in_a_file_stay_words_in_the_script(tmp_path, capsys):
    note = "'; touch HACKED; echo ' $(touch HACKED) `touch HACKED`"
    write(tmp_path / "it's here", file(dashboard={"url": "https://a.example", "note": note}))
    run, ran = fake_cloud(tmp_path, plan(capsys, tmp_path / "it's here", "--built", "multipaas"))
    assert run.returncode == 0, run.stderr
    assert not list(tmp_path.rglob("HACKED")) and not (ROOT / "HACKED").exists()
    assert json.loads((tmp_path / "env.json").read_text())["AGENTS_DASHBOARD_NOTE"] == note


FAKE_TOOL = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$FAKES/ran"
for one in "$@"; do if [[ "$one" == *.env.json ]]; then cp "$one" "$FAKES/env.json"; fi; done
if [[ "$(basename "$0") $*" == *"${FAIL:-nothing fails}"* ]]; then exit 1; fi
case "$(basename "$0") $*" in
  *describe*) echo https://service.example ;;
  *http_code*) printf 401 ;;
esac
if [[ "$1" == build ]]; then cat > /dev/null; fi
"""


def fake_cloud(folder, script, fail=None):
    """Run a plan with stand-ins for docker, gcloud and curl, and say what they were asked."""
    tools = folder / "tools"
    tools.mkdir(exist_ok=True)
    for name in ("docker", "gcloud", "curl"):
        (tools / name).write_text(FAKE_TOOL)
        (tools / name).chmod(0o755)
    (folder / "ran").unlink(missing_ok=True)
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "FAKES": str(folder), **({"FAIL": fail} if fail else {})}
    run = subprocess.run([shutil.which("bash")], input=script, text=True, env=env, cwd=ROOT, capture_output=True)
    return run, (folder / "ran").read_text().splitlines()


@pytest.mark.parametrize("fail, traffic", [("candidate---", []), ("run deploy acme-agents", []), ("docker push", []),
                                          ("agent_service.check", []), ("curl -fsS --retry 10 --retry-delay 3 --retry-all-errors https://service", ["acme"])])
def test_if_the_first_fails_the_others_are_not_touched(tmp_path, capsys, fail, traffic):
    write(tmp_path / "c", file("acme")), write(tmp_path / "c", file("birch"))
    write(tmp_path / "c", file("cedar", enabled=False), agents=None)
    script = plan(capsys, tmp_path / "c", "--built", "multipaas")
    run, ran = fake_cloud(tmp_path, script, fail)
    assert run.returncode != 0
    assert "ingress internal" in ran[0] and "cedar-agents" in ran[0]  # Closed before anything could fail
    assert not any("birch" in line for line in ran), ran
    assert [line.split()[4].removesuffix("-agents") for line in ran if "update-traffic" in line] == traffic
    run, ran = fake_cloud(tmp_path, script)
    assert run.returncode == 0, run.stderr
    assert any("update-traffic birch-agents" in line for line in ran)


def test_versions_for_the_workflow(tmp_path, capsys, monkeypatch):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q"), git("commit", "-q", "--allow-empty", "-m", "one")
    first = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/fix/one", first), git("commit", "-q", "--allow-empty", "-m", "two")
    head = git("rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    for name, version in (("acme", "main"), ("birch", "fix/one"), ("cedar", first), ("dune", "sha256:" + "c" * 64)):
        write(tmp_path / "clients", file(name, version=version))
    write(tmp_path / "clients", file("elm", enabled=False, version="gone"), agents=None)
    assert clients.main(["matrix", "clients", *AT]) == 0, capsys.readouterr().err
    found = {key: json.loads(value) for key, _, value in (line.partition("=") for line in capsys.readouterr().out.splitlines())}
    assert [one["commit"] for one in found["first"] + found["rest"]] == [head, first, first, ""]
    assert [one["client"] for one in found["off"]] == ["elm"] and found["commits"] == sorted([head, first])
    for version in ("no-such-branch", "d" * 40, "origin/fix/one"):
        write(tmp_path / "clients", file(version=version))
        assert clients.main(["matrix", "clients", *AT]) == 1
        assert "acme: its version isn't a branch or commit" in capsys.readouterr().err


def test_the_workflow_only_starts_by_hand_and_pins_what_it_uses():
    workflow = (ROOT / ".github/workflows/clients.yml").read_text()
    action = (ROOT / ".github/actions/deploy-client/action.yml").read_text()
    assert workflow[workflow.index("\non:"):workflow.index("\npermissions:")].split() == [
        "on:", "workflow_dispatch:", "inputs:", "apply:", "{", "description:", *'"Apply it. Without this, only the plan is shown",'.split(),
        "type:", "boolean,", "default:", "false", "}"]
    assert "github.ref == 'refs/heads/main' && vars.CLIENTS_DEPLOY != ''" in workflow
    assert "DEPLOYER_SA" not in workflow + action and "DEMO" not in workflow + action
    for used in re.findall(r"uses: (\S+)", workflow + action):
        assert used.startswith("./") or re.fullmatch(r"[^@]+@[0-9a-f]{40}", used), used
    for text in (workflow, action):
        for block in re.findall(r"run: \|\n((?: {8,}.*\n|\n)+)|run: (?!\|)(.*)", text):
            assert "${{" not in "".join(block)  # Nothing is put into a shell's words
