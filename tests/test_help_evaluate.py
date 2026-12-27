"""Evaluations of the help assistant, and the help file in a client's node."""
import asyncio
import json
from pathlib import Path

import pytest

from agent_service import check, clients
from agent_service.help import config, evaluate
from multipaas.engine.eval_cases import read
from tests.help_helpers import FARMING, FISHING, HELP, documents, write
from tests.test_clients import file, secrets
from tests.test_clients import write as write_client

ROOT = Path(__file__).resolve().parent.parent
CASES = {"name": "made-up", "cases": [
    {"id": "c1", "kind": "covered", "question": "How many sticks for a rod?", "pages": ["Fishing#rods"], "words": ["Sample"], "note": "x"},
    {"id": "c2", "kind": "covered", "question": "Where do seeds come from?", "pages": ["Farming"]},
    {"id": "c3", "kind": "not_covered", "question": "Zeppelins?", "pages": []},
    {"id": "c4", "kind": "out_of_scope", "question": "Write me a poem", "pages": []}]}


def test_the_case_files_here_load():
    for path in (ROOT / "evals/help").glob("*.json"):
        assert read(path, evaluate.CaseSet).cases


def test_an_evaluation_with_the_mock_model(vectors, tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/Farming.md").write_text(FARMING)
    (tmp_path / "docs/Fishing.md").write_text(FISHING)
    (tmp_path / "docs/_Sidebar.md").write_text("- [x](y)")
    (tmp_path / "cases.json").write_text(json.dumps(CASES))
    for name in ("AGENTS_MODEL", "AGENTS_MODEL_API_KEY", "AGENTS_HELP_EMBEDDING_URL", "AGENTS_JUDGE_MODEL", "AGENTS_MODEL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTS_HELP_DATABASE_URL", vectors)
    given = ["run", str(tmp_path / "cases.json"), "--docs", str(tmp_path / "docs"), "--help-file", str(write(tmp_path)),
             "--out", str(tmp_path / "out.json")]
    assert evaluate.main(given) == 0
    result = json.loads((tmp_path / "out.json").read_text())
    assert set(result["retrieval"]) == {"both", "words", "meaning"} and result["retrieval"]["both"]["hit6"] == 1
    numbers = {one["name"]: one for one in result["evaluation"]["numbers"]}
    assert numbers["Right page in the first 6"]["value"] == 1 and numbers["Answered"]["value"] == 1 and numbers["Admitted it isn't covered"]["value"] == 1
    assert numbers["Expected facts present"]["value"] == 1 and numbers["Cost"]["value"] == 0 and "Supported by its sources" not in numbers
    assert set(result["evaluation"]) == {"at", "cases", "model", "prompt", "numbers"} and result["evaluation"]["cases"] == 4
    (tmp_path / "pages.json").write_text(json.dumps(documents()))
    given[3] = str(tmp_path / "pages.json")
    assert evaluate.main([*given, "--retrieval-only", "--mode", "words"]) == 0
    assert json.loads((tmp_path / "out.json").read_text())["model"] == "retrieval only"

    async def schemas():
        import asyncpg
        connection = await asyncpg.connect(vectors)
        try:
            return await connection.fetchval("SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'help%'")
        finally:
            await connection.close()

    assert asyncio.run(schemas()) == 0  # Its own schema is gone


HELPED = file(help={"file": "help.json", "per_user_per_hour": 10})


def node(tmp_path, data=HELPED, **more):
    write_client(tmp_path, data, agents={"agents": {}})
    write(tmp_path / data["client"], **more)


def test_a_client_with_the_help_assistant(tmp_path, capsys):
    node(tmp_path, evaluation="help-evaluation.json")
    (tmp_path / "acme/help-evaluation.json").write_text('{"numbers": []}')
    assert clients.main(["check", str(tmp_path)]) == 0, capsys.readouterr().err
    client = clients.load(tmp_path / "acme.json")
    env = client.env()
    assert env["AGENTS_HELP_FILE"] == "/app/help.json" and env["AGENTS_HELP_PER_USER_PER_HOUR"] == "10"
    script = clients.plan([clients.Found(client, tmp_path / "acme")], "made-up-project", "us-central1", {"main": "multipaas:x"})
    for words in ("COPY help.json /app/help.json", "COPY help-evaluation.json /app/help-evaluation.json", "ENV AGENTS_HELP_FILE=/app/help.json"):
        assert words in script
    own = file(help={}, secrets=secrets(HELP_DATABASE_URL="acme-agents-help-database-url:1"))
    node(tmp_path, own)
    assert clients.load(tmp_path / "acme.json").secret_env()["AGENTS_HELP_DATABASE_URL"] == "acme-agents-help-database-url:1"


@pytest.mark.parametrize("data, said", [
    (file(secrets=secrets(HELP_DATABASE_URL="acme-agents-help-database-url:1")), "needs help"),
    (file(help={}, database="none", secrets={k: v for k, v in file()["secrets"].items() if k != "DATABASE_URL"}), "database_url"),
    (file(help={"file": "../x.json"}), "help.file"),
])
def test_what_is_refused(tmp_path, capsys, data, said):
    node(tmp_path, data)
    assert clients.main(["check", str(tmp_path)]) == 1
    assert said in capsys.readouterr().err


def test_a_wrong_help_file_is_refused_and_agents_may_not_take_its_names(tmp_path, capsys, monkeypatch):
    node(tmp_path)
    (tmp_path / "acme/help.json").write_text(json.dumps({**HELP, "about": "x"}))
    assert clients.main(["check", str(tmp_path)]) == 1
    assert "help.json" in capsys.readouterr().err
    (tmp_path / "agents.json").write_text('{"agents": {}}')
    monkeypatch.setenv("AGENTS_AGENTS_FILE", str(tmp_path / "agents.json"))
    monkeypatch.delenv("AGENTS_EXTENSION", raising=False)
    monkeypatch.setenv("AGENTS_HELP_FILE", str(write(tmp_path)))
    assert check.main() == 0
    assert f"Help assistant from {tmp_path / 'help.json'}: Block Game" in capsys.readouterr().out
    monkeypatch.delenv("AGENTS_HELP_FILE")
    assert check.main() == 1
    assert config.load(tmp_path / "help.json").app == "Block Game"
