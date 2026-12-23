#!/bin/bash
# Start the agent service and this shop on this computer, with keys made for this run. Ctrl+C stops both.
# Needs a Python with the service's requirements.txt, this package, fastapi and uvicorn: set PYTHON to it.
# Uses the mock model, unless AGENTS_MODEL and AGENTS_MODEL_API_KEY are set.
set -euo pipefail
cd "$(dirname "$0")/../../.."
export AGENTS_CLIENT=shop AGENTS_AGENTS_FILE=examples/shop/agents.json
export AGENTS_TOOLS_URL="http://127.0.0.1:${SHOP_PORT:-3200}/agent-tools"
AGENTS_APP_KEY="$(openssl rand -hex 32)" AGENTS_PASS_KEY="$(openssl rand -hex 32)"
export AGENTS_APP_KEY AGENTS_PASS_KEY
trap 'kill $(jobs -p) 2>/dev/null || true' EXIT
PORT="${SERVICE_PORT:-8080}" "${PYTHON:-python3}" -W ignore -m agent_service &
PORT="${SHOP_PORT:-3200}" AGENTS_URL="http://127.0.0.1:${SERVICE_PORT:-8080}" "${PYTHON:-python3}" packages/python/example/app.py &
wait
