#!/bin/bash
# The demo on this computer, at http://localhost:8080/dashboard/. Needs a Postgres address in AGENTS_DATABASE_URL. Ctrl+C stops it.
# Anybody may look around as a viewer. To sign in: the people viewer, operator and owner, named after their roles, with the password in DEMO_PASSWORD.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${PORT:-8080}"
export PORT AGENTS_CLIENT=demo-shop AGENTS_DASHBOARD_URL="http://localhost:$PORT" AGENTS_DASHBOARD_NOTE="Demo with made-up data" AGENTS_USD_PER_DAY=0.05 AGENTS_DASHBOARD_VISITORS=viewer AGENTS_DASHBOARD_SHOWS="${AGENTS_DASHBOARD_SHOWS:-all}"
# The dashboard's stylesheet. The first time, this downloads Tailwind's program into .tools/
"${PYTHON:-python3}" scripts/build_css.py
AGENTS_APP_KEY="$(openssl rand -hex 32)" AGENTS_PASS_KEY="$(openssl rand -hex 32)"
export AGENTS_APP_KEY AGENTS_PASS_KEY
for role in viewer operator owner; do
  printf '%s\n' "${DEMO_PASSWORD:?}" | "${PYTHON:-python3}" -m agent_service.dashboard.people add "$role" --role "$role" --with-password || true
done
exec "${PYTHON:-python3}" -W ignore -m demo
