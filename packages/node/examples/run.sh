#!/bin/bash
# Start the service and the example shop on this computer, with keys made for this run. The service uses its mock model.
# First: npm ci && npm run build here, and the service's packages in PYTHON (see the root README).
set -euo pipefail
cd "$(dirname "$0")/.."
export AGENTS_CLIENT=shop AGENTS_AGENTS_FILE=examples/shop/agents.json
export AGENTS_TOOLS_URL="http://127.0.0.1:${PORT:-3200}/agent-tools" AGENTS_URL="http://127.0.0.1:${SERVICE_PORT:-8080}"
AGENTS_APP_KEY="$(openssl rand -hex 32)" AGENTS_PASS_KEY="$(openssl rand -hex 32)"
export AGENTS_APP_KEY AGENTS_PASS_KEY
(cd ../.. && PORT="${SERVICE_PORT:-8080}" exec "${PYTHON:-python3}" -W ignore -m agent_service) &
SERVICE=$!
trap 'kill "$SERVICE" 2>/dev/null || true' EXIT
curl -fs --retry 30 --retry-delay 1 --retry-all-errors -o /dev/null "$AGENTS_URL/api/health"
PORT="${PORT:-3200}" node examples/shop.mjs
