#!/bin/bash
# Start the company's sign-in. Refuses to start with a setting missing, because Keycloak would
# import the text "${NAME}" as it stands: a password that anybody can read in this repository.
set -euo pipefail
for name in KC_HOSTNAME DASHBOARD_URL NORTHWIND_PASSWORD NORTHWIND_IT_PASSWORD NORTHWIND_OIDC_SECRET \
            NORTHWIND_SIGNING_KEY NORTHWIND_SIGNING_CERT; do
  if [ -z "${!name:-}" ]; then echo "Set $name." >&2; exit 1; fi
done
export DASHBOARD_URL="${DASHBOARD_URL%/}"
# Cloud Run says which port in PORT
export KC_HTTP_PORT="${PORT:-8080}"
exec /opt/keycloak/bin/kc.sh start --optimized --import-realm
