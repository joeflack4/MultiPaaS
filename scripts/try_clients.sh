#!/usr/bin/env bash
# Two made-up clients at once on this computer, from one image and their two files (examples/clients). Then one is switched off:
# the other keeps answering, and nothing of the first is deleted. Needs Docker and nothing else. Costs nothing.
#   scripts/try_clients.sh IMAGE [PORT OF THE FIRST] [PORT OF THE SECOND]
# A database in a container stands in for Neon, files for Secret Manager, and stopping a container for closing a service.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE="$1" ACME="${2:-18431}" BIRCH="${3:-18432}" RUN="multipaas-clients-$$"
WORK="$(mktemp -d)" && mkdir "$WORK/clients" "$WORK/secrets" && chmod 700 "$WORK/secrets"
cp -R examples/clients/. "$WORK/clients/" && chmod 755 "$WORK" && chmod -R a+rX "$WORK/clients"
# Only what this run made is removed
cleanup() {
  docker rm -f -v "$RUN-acme" "$RUN-birch" "$RUN-db" >/dev/null 2>&1 || true
  docker network rm "$RUN" >/dev/null 2>&1 || true
  docker rmi "$RUN:acme" "$RUN:birch" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
tool() { docker run --rm --network none -v "$WORK/clients:/app/clients:ro" "$IMAGE" python -m agent_service.clients "$@"; }
sql() { docker exec "$RUN-db" psql -U postgres -tA -d "$1" -c "$2"; }
port() { if [ "$1" = acme ]; then echo "$ACME"; else echo "$BIRCH"; fi; }
key() { cat "$WORK/secrets/$1-agents-app-key"; }
healthy() { curl -fs --retry 30 --retry-delay 1 --retry-all-errors -o /dev/null "http://127.0.0.1:$(port "$1")/api/health"; }
ask() { # client, request id
  curl -s -w ' HTTP %{http_code}' "http://127.0.0.1:$(port "$1")/v1/runs?wait=20" -H "Authorization: Bearer $(key "$1")" -H "X-Org-Id: o" \
    -H "Content-Type: application/json" -d "{\"request_id\":\"$2\",\"agent\":\"assistant\",\"user_id\":\"u1\",\"message\":\"Hello\"}"; echo
}

tool check clients
docker network create "$RUN" >/dev/null
docker run -d --name "$RUN-db" --network "$RUN" --network-alias db -e POSTGRES_HOST_AUTH_METHOD=trust postgres:17 >/dev/null
for _ in $(seq 60); do docker exec "$RUN-db" pg_isready -q -h 127.0.0.1 -U postgres && break; sleep 1; done
for c in acme birch; do
  sql postgres "CREATE DATABASE $c" >/dev/null
  # The settings come from the client's file. Each secret is found by the name that the file gives
  (umask 077 && tool env "clients/$c.json" | while IFS= read -r line; do
    if [[ "$line" != *=secret:* ]]; then printf '%s\n' "$line"; continue; fi
    setting="${line%%=*}" name="${line#*=secret:}" && name="${name%:*}"
    if [ "$setting" = AGENTS_DATABASE_URL ]; then printf 'postgresql://postgres@db:5432/%s' "$c" > "$WORK/secrets/$name"
    else openssl rand -hex 32 | tr -d '\n' > "$WORK/secrets/$name"; fi
    printf '%s=%s\n' "$setting" "$(cat "$WORK/secrets/$name")"
  done > "$WORK/secrets/$c.env")
  printf 'FROM %s\nCOPY agents.json /app/agents.json\n' "$IMAGE" | docker build -q --tag "$RUN:$c" -f - "examples/clients/$c" >/dev/null
  docker run -d --name "$RUN-$c" --network "$RUN" -p "127.0.0.1:$(port $c):8080" --env-file "$WORK/secrets/$c.env" "$RUN:$c" >/dev/null
done

echo "== Both run, each with its own settings"
for c in acme birch; do healthy $c; done
expect() { # client, request id, what the answer has to hold
  local got
  got="$(ask "$1" "$2")"
  if ! grep -qF -- "$3" <<< "$got"; then echo "$1, $2: expected $3, got: $got"; exit 1; fi
  echo "$1, $2: $3"
}
expect acme r1 "This is Acme's assistant."
expect acme r2 "This is Acme's assistant."
expect birch r1 "This is Birch's assistant."
expect birch r2 "HTTP 429" # Its file allows one run a minute
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$BIRCH/v1/runs" -H "Authorization: Bearer $(key acme)" -H "X-Org-Id: o")" = 401 ]
echo "acme's key doesn't open birch"
before="$(sql acme 'SELECT count(*) FROM agent_runs')"

echo "== acme is switched off. On Cloud Run, its file would give:"
sed 's/"enabled": true/"enabled": false/' examples/clients/acme.json > "$WORK/clients/acme.json"
tool plan clients --only acme --project made-up-project --region us-central1 | grep -A1 '^# acme'
docker stop -t 10 "$RUN-acme" >/dev/null
if curl -s -o /dev/null --max-time 3 "http://127.0.0.1:$ACME/api/health"; then echo "acme still answers"; exit 1; fi
healthy birch
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$BIRCH/v1/runs" -H "Authorization: Bearer $(key birch)" -H "X-Org-Id: o")" = 200 ]
echo "acme doesn't answer. birch does"
[ "$(docker inspect -f '{{.State.Status}}' "$RUN-acme")" = exited ]
[ "$(sql acme 'SELECT count(*) FROM agent_runs')" = "$before" ]
[ "$(find "$WORK/secrets" -name 'acme-agents-*' | wc -l | tr -d ' ')" = 3 ]
echo "Nothing of acme's was deleted: its service, its database ($before runs) and its 3 secrets are there"

echo "== acme is switched on again"
docker start "$RUN-acme" >/dev/null && healthy acme
curl -fsS "http://127.0.0.1:$ACME/v1/runs" -H "Authorization: Bearer $(key acme)" -H "X-Org-Id: o" | grep '"request_id":"r1"' >/dev/null
echo "It answers, with its earlier runs"
echo "Two clients work"
