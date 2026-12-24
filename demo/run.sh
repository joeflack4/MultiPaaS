#!/bin/bash
# The demo on this computer, at http://localhost:8080/dashboard/. Needs a Postgres address in AGENTS_DATABASE_URL. Ctrl+C stops it.
# Adds the people vera (viewer), otto (operator) and olga (owner), with the password in DEMO_PASSWORD.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${PORT:-8080}"
export PORT AGENTS_CLIENT=demo-shop AGENTS_DASHBOARD_URL="http://localhost:$PORT" AGENTS_DASHBOARD_NOTE="Demo with made-up data" AGENTS_USD_PER_DAY=0.05 AGENTS_DASHBOARD_SHOWS="${AGENTS_DASHBOARD_SHOWS:-all}"
AGENTS_APP_KEY="$(openssl rand -hex 32)" AGENTS_PASS_KEY="$(openssl rand -hex 32)"
export AGENTS_APP_KEY AGENTS_PASS_KEY
for person in vera:viewer otto:operator olga:owner; do
  printf '%s\n' "${DEMO_PASSWORD:?}" | "${PYTHON:-python3}" -m agent_service.dashboard.people add "${person%:*}" --role "${person#*:}" --with-password || true
done
exec "${PYTHON:-python3}" -W ignore -m demo
