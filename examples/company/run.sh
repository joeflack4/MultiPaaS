#!/bin/bash
# The made-up company on this computer, at http://localhost:8180. "run.sh stop" removes it.
# Secrets and the signing key are made once, kept in .local/ (never committed) and reach the
# container through a file, so they aren't in any command line.
set -euo pipefail
cd "$(dirname "$0")"
NAME=multipaas-northwind
ADDRESS="http://localhost:8180"
DASHBOARD_URL="${DASHBOARD_URL:-http://localhost:8080}"
DASHBOARD_URL="${DASHBOARD_URL%/}"

if [ "${1:-}" = stop ]; then
  if docker rm -f "$NAME" >/dev/null 2>&1; then echo "Removed $NAME."; else echo "$NAME isn't running."; fi
  exit 0
fi

umask 077
mkdir -p .local
chmod 700 .local
if [ ! -s .local/secrets.env ]; then
  {
    echo "NORTHWIND_PASSWORD=$(openssl rand -hex 16)"
    echo "NORTHWIND_IT_PASSWORD=$(openssl rand -hex 16)"
    echo "NORTHWIND_OIDC_SECRET=$(openssl rand -hex 32)"
  } > .local/secrets.env
fi
if [ ! -s .local/cert.pem ] || [ ! -s .local/key.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 1095 -subj "/CN=Northwind sign-in" \
    -keyout .local/key.pem -out .local/cert.pem 2>/dev/null
fi
# The base64 between the BEGIN and END lines, on one line
body() { grep -v -- ----- "$1" | tr -d '\n'; }
{
  cat .local/secrets.env
  echo "NORTHWIND_SIGNING_KEY=$(body .local/key.pem)"
  echo "NORTHWIND_SIGNING_CERT=$(body .local/cert.pem)"
  echo "DASHBOARD_URL=$DASHBOARD_URL"
  echo "KC_HOSTNAME=$ADDRESS"
} > .local/container.env

# An administrator of all of Keycloak (the master console) only if these two are set where this
# runs. Only their names are on the command line
docker build -q -t "$NAME" . >/dev/null
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -m "${MEMORY:-768m}" -p 127.0.0.1:8180:8080 --env-file .local/container.env \
  -e KC_BOOTSTRAP_ADMIN_USERNAME -e KC_BOOTSTRAP_ADMIN_PASSWORD "$NAME" >/dev/null

echo "Starting..."
for _ in $(seq 180); do
  if curl -fs "$ADDRESS/health/ready" >/dev/null 2>&1; then ready=yes; break; fi
  if [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" != true ]; then break; fi
  sleep 1
done
if [ "${ready:-}" != yes ]; then echo "It didn't start. See: docker logs $NAME" >&2; exit 1; fi

cat > .local/company.json <<JSON
{
  "company": "Northwind",
  "groups": { "viewer": ["dash-viewers"], "operator": ["dash-operators"], "owner": ["dash-owners"] },
  "password": "everybody",
  "hours": 4,
  "oidc": { "issuer": "$ADDRESS/realms/northwind", "client_id": "multipaas" },
  "saml": { "entity_id": "$ADDRESS/realms/northwind", "sso_url": "$ADDRESS/realms/northwind/protocol/saml", "certificates": ["$(body .local/cert.pem)"] }
}
JSON

echo "Ready: $ADDRESS/realms/northwind, for a dashboard at $DASHBOARD_URL"
echo "The dashboard's company file: $PWD/.local/company.json"
echo "Passwords and the OIDC client secret (AGENTS_DASHBOARD_OIDC_SECRET): $PWD/.local/secrets.env"
