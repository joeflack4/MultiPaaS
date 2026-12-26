"""python -m scripts.write_api: write docs/openapi.json, which apps in any language can use."""
import json
from pathlib import Path

from fastapi.openapi.utils import get_openapi

from agent_service.app import create_app
from agent_service.config import Settings


def api() -> dict:
    # With the help assistant on, so that its routes are there too. No file is read and no database opened
    app = create_app(Settings(client="example", agents_file=Path("none"), tools_url="https://app.example/tools", app_key="a" * 32, pass_key="b" * 32,
                              help_file=Path("none"), database_url="postgresql://app@db.example/app"))
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    schema["components"]["securitySchemes"] = {"appKey": {"type": "http", "scheme": "bearer"}}
    schema["security"] = [{"appKey": []}]
    return json.loads(json.dumps(schema))


if __name__ == "__main__":
    (Path(__file__).resolve().parent.parent / "docs/openapi.json").write_text(json.dumps(api(), indent=1) + "\n")
