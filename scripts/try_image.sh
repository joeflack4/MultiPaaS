#!/usr/bin/env bash
# Start the image as a client's would be, with the demo shop's agents and a mock model, and see that it answers.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE="$1" PORT="${2:-8099}" KEY="$(openssl rand -hex 32)"
printf 'FROM %s\nCOPY agents.json /app/agents.json\n' "$IMAGE" | docker build -q --tag "$IMAGE-client" -f - examples/shop >/dev/null
ID="$(docker run -d -p "127.0.0.1:$PORT:9000" -e PORT=9000 -e AGENTS_CLIENT=shop -e AGENTS_TOOLS_URL=https://app.example/tools \
  -e AGENTS_APP_KEY="$KEY" -e AGENTS_PASS_KEY="$(openssl rand -hex 32)" "$IMAGE-client")"
trap 'docker rm -f "$ID" >/dev/null' EXIT
curl -fsS --retry 20 --retry-delay 1 --retry-all-errors "http://127.0.0.1:$PORT/api/health"; echo
[ "$(docker exec "$ID" id -u)" != 0 ] || { echo "It runs as root"; exit 1; }
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/v1/runs")" = 401 ] || { echo "It answers without a key"; exit 1; }
curl -fsS -H "Authorization: Bearer $KEY" -H "X-Org-Id: o" "http://127.0.0.1:$PORT/v1/runs"; echo
STARTED=$SECONDS; docker stop -t 10 "$ID" >/dev/null; [ $((SECONDS - STARTED)) -lt 9 ] || { echo "It doesn't stop by itself"; exit 1; }
# And the template for a client's own node, with its own rules
sed "s|^FROM .*|FROM $IMAGE|" template/node/Dockerfile | docker build -q --tag "$IMAGE-template" -f - template/node >/dev/null
docker run --rm "$IMAGE-template" python -m agent_service.check | grep "Own rules: no_large_refunds"
echo "The image works"
