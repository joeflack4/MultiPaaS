#!/bin/bash
# Sets up what the demo needs in Google Cloud, once. Then each change on main deploys it. For the owner of the accounts.
#   demo/setup.sh --dry-run    # Shows each change, and makes none
#   demo/setup.sh              # Asks for a new Neon project's connection string, without showing it. Or reads it from standard input
# It makes one sign-in for each role. The passwords are never shown: they're in this Mac's Keychain and in Secret Manager, as
# multipaas-demo-viewer, multipaas-demo-operator and multipaas-demo-owner. Running it again changes only what is missing.
set -euo pipefail
cd "$(dirname "$0")/.."
P=portfolio-demos-517703 REPO=joeflack4/MultiPaaS NAME=multipaas-demo
SA="$NAME-runtime@$P.iam.gserviceaccount.com"
DRY=""; [ "${1:-}" = "--dry-run" ] && DRY=1

run() { if [ -n "$DRY" ]; then echo "would run: $*"; else "$@" > /dev/null; fi; }
exists() { gcloud secrets describe "$1" --project "$P" > /dev/null 2>&1; }
save() { # name. The value comes through standard input, so it never shows in the process list
  if [ -n "$DRY" ]; then cat > /dev/null; echo "would save the secret $1"; return; fi
  gcloud secrets create "$1" --data-file=- --replication-policy=automatic --project "$P" > /dev/null 2>&1
  echo "Saved $1"
}

if ! exists "$NAME-database-url"; then
  if [ -n "$DRY" ]; then echo "would ask for the Neon connection string"; else
    if [ -t 0 ]; then read -rsp "Paste the Neon connection string (it stays hidden), then press Enter: " value; echo; else read -r value; fi
    value="${value#psql }"; value="${value//\'/}"
    value="${value/&channel_binding=require/}"; value="${value/channel_binding=require&/}"
    [[ "$value" =~ ^postgres(ql)?://[^[:space:]]+:[^[:space:]]+@[^[:space:]]+$ ]] || { echo "That doesn't look right. Nothing was saved"; exit 1; }
    printf %s "$value" | save "$NAME-database-url"
    unset value
  fi
fi
for key in app-key pass-key; do exists "$NAME-$key" || openssl rand -hex 32 | tr -d '\n' | save "$NAME-$key"; done

if ! gcloud iam service-accounts describe "$SA" --project "$P" > /dev/null 2>&1; then
  run gcloud iam service-accounts create "$NAME-runtime" --display-name "MultiPaaS demo" --project "$P"
  [ -n "$DRY" ] || sleep 10
fi
run gcloud iam service-accounts add-iam-policy-binding "$SA" --project "$P" \
  --member "serviceAccount:demo-deployer@$P.iam.gserviceaccount.com" --role roles/iam.serviceAccountUser
for secret in database-url app-key pass-key; do # Not the people's passwords: the service only needs their hashes, which are in its database
  run gcloud secrets add-iam-policy-binding "$NAME-$secret" --project "$P" --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor
done

for person in vera:viewer otto:operator olga:owner; do
  role="${person#*:}" secret="$NAME-${person#*:}"
  if exists "$secret"; then continue; fi
  if [ -n "$DRY" ]; then echo "would add ${person%:*} as $role"; continue; fi
  password="$(openssl rand -base64 24 | tr -d '/+=\n')"
  AGENTS_DATABASE_URL="$(gcloud secrets versions access latest --secret "$NAME-database-url" --project "$P")" \
    "${PYTHON:-python3}" -m agent_service.dashboard.people add "${person%:*}" --role "$role" --with-password <<< "$password"
  printf %s "$password" | save "$secret"
  # `security` takes commands from standard input, so the password isn't an argument that other programs can see
  printf 'add-generic-password -U -a %s -s %s -w %s\n' "${person%:*}" "$secret" "$password" | security -i > /dev/null
  unset password
done
run gh variable set DEMO_RUNTIME_SA --repo "$REPO" --body "$SA"
if [ -n "$DRY" ]; then echo "Nothing was changed"; else echo "Done. To deploy: gh workflow run image.yml --repo $REPO"; fi
