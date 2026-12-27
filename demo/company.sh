#!/bin/bash
# The made-up company Northwind online, for company sign-in on the demo dashboard. For the owner of the accounts. After demo/setup.sh.
#   demo/company.sh --dry-run    # Shows each change, and makes none
#   demo/company.sh              # Makes what is missing, builds examples/company, and deploys it
# It sleeps when nobody uses it, so it costs next to nothing, and forgets what was changed in it. Its passwords are never shown: they're in
# Secret Manager and in this Mac's Keychain, as northwind-password (its people) and northwind-it-password (ida.it). It writes demo/company.json
# for the dashboard, which holds nothing secret. To take it down: gcloud run services delete northwind-sign-in
set -euo pipefail
cd "$(dirname "$0")/.."
P=portfolio-demos-517703 REGION=us-central1 NAME=northwind-sign-in DASHBOARD=multipaas-demo
SA="$NAME@$P.iam.gserviceaccount.com"
DRY=""; [ "${1:-}" = "--dry-run" ] && DRY=1
run() { if [ -n "$DRY" ]; then echo "would run: $*"; else "$@" > /dev/null; fi; }
exists() { gcloud secrets describe "$1" --project "$P" > /dev/null 2>&1; }
save() { # name. The value comes through standard input, so it never shows in the process list
  if [ -n "$DRY" ]; then cat > /dev/null; echo "would save the secret $1"; return; fi
  gcloud secrets create "$1" --data-file=- --replication-policy=automatic --project "$P" > /dev/null 2>&1
  echo "Saved $1"
}
body() { grep -v -- ----- "$1" | tr -d '\n'; }

NUMBER="$(gcloud projects describe "$P" --format='value(projectNumber)')"
URL="https://$NAME-$NUMBER.$REGION.run.app" DASHBOARD_URL="https://$DASHBOARD-$NUMBER.$REGION.run.app"
if ! gcloud iam service-accounts describe "$SA" --project "$P" > /dev/null 2>&1; then
  run gcloud iam service-accounts create "$NAME" --display-name "Northwind, a made-up company" --project "$P"
  [ -n "$DRY" ] || sleep 10
fi
for secret in northwind-password:"its people" northwind-it-password:ida.it; do
  name="${secret%%:*}"
  exists "$name" && continue
  value="$(openssl rand -hex 16)"
  printf %s "$value" | save "$name"
  # `security` takes commands from standard input, so the password isn't an argument that other programs can see
  [ -n "$DRY" ] || printf 'add-generic-password -U -a northwind -s %s -w %s\n' "$name" "$value" | security -i > /dev/null
  unset value
done
exists northwind-oidc-secret || openssl rand -hex 32 | tr -d '\n' | save northwind-oidc-secret
if ! exists northwind-signing-key; then # With the certificate beside it, which is public
  WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
  openssl req -x509 -newkey rsa:2048 -nodes -days 1095 -subj "/CN=Northwind sign-in" -keyout "$WORK/key.pem" -out "$WORK/cert.pem" 2> /dev/null
  body "$WORK/cert.pem" | save northwind-signing-cert
  body "$WORK/key.pem" | save northwind-signing-key
fi
for secret in northwind-password northwind-it-password northwind-oidc-secret northwind-signing-key northwind-signing-cert; do
  run gcloud secrets add-iam-policy-binding "$secret" --project "$P" --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor
done
# The dashboard shows this one to the company, and gets none of the others
run gcloud secrets add-iam-policy-binding northwind-oidc-secret --project "$P" --member "serviceAccount:$DASHBOARD-runtime@$P.iam.gserviceaccount.com" --role roles/secretmanager.secretAccessor

IMAGE="$REGION-docker.pkg.dev/$P/cloud-run-source-deploy/$NAME:$(git rev-parse --short=12 HEAD:examples/company)"
run docker build -q --platform linux/amd64 --tag "$IMAGE" examples/company
run gcloud auth configure-docker "$REGION-docker.pkg.dev" --quiet
run docker push -q "$IMAGE"
# One instance at most: a second one wouldn't know the sign-ins of the first
run gcloud run deploy "$NAME" --image "$IMAGE" --project "$P" --region "$REGION" --service-account "$SA" --no-invoker-iam-check --min-instances 0 --max-instances 1 \
  --concurrency 40 --timeout 60 --cpu 1 --memory 512Mi --execution-environment gen2 --cpu-boost --set-env-vars "KC_HOSTNAME=$URL,DASHBOARD_URL=$DASHBOARD_URL" \
  --startup-probe "httpGet.path=/health/ready,httpGet.port=8080,periodSeconds=3,failureThreshold=60,timeoutSeconds=2" \
  --set-secrets "NORTHWIND_PASSWORD=northwind-password:latest,NORTHWIND_IT_PASSWORD=northwind-it-password:latest,NORTHWIND_OIDC_SECRET=northwind-oidc-secret:latest,NORTHWIND_SIGNING_KEY=northwind-signing-key:latest,NORTHWIND_SIGNING_CERT=northwind-signing-cert:latest" --quiet
if [ -n "$DRY" ]; then echo "Nothing was changed"; exit; fi
curl -fsS -o /dev/null --retry 10 --retry-delay 3 --retry-all-errors "$URL/realms/northwind/.well-known/openid-configuration"
# 45 seconds, because it takes about 20 to wake up
cat > demo/company.json <<JSON
{
  "company": "Northwind",
  "groups": { "viewer": ["dash-viewers"], "operator": ["dash-operators"], "owner": ["dash-owners"] },
  "password": "everybody",
  "hours": 4,
  "oidc": { "issuer": "$URL/realms/northwind", "client_id": "multipaas", "seconds": 45 },
  "saml": {
    "entity_id": "$URL/realms/northwind",
    "sso_url": "$URL/realms/northwind/protocol/saml",
    "certificates": ["$(gcloud secrets versions access latest --secret northwind-signing-cert --project "$P")"]
  }
}
JSON
echo "Done: $URL/realms/northwind. Its IT signs in at $URL/admin/northwind/console/. If demo/company.json changed, merge it"
