#!/usr/bin/env bash
# Pack the package, install the file in an empty project, and use it there.
set -euo pipefail
PACKAGE="$(cd "$(dirname "$0")/.." && pwd)"
EMPTY="$(mktemp -d)"
trap 'rm -rf "$EMPTY"' EXIT
(cd "$PACKAGE" && npm pack --silent --pack-destination "$EMPTY" >/dev/null)
cd "$EMPTY"
echo '{ "type": "module", "private": true }' > package.json
npm install --silent --no-audit --no-fund ./multipaas-*.tgz
[ "$(ls node_modules | wc -l | tr -d ' ')" = 1 ] || { echo "It installs more than itself"; exit 1; }
cat > app.ts <<'TS'
import { Client, Tools, fetchHandler, type StandardSchemaV1 } from 'multipaas'
const schema: StandardSchemaV1<{ order: string }> = { '~standard': { version: 1, vendor: 'own', validate: (value) => ({ value: value as { order: string } }) } }
const tools = new Tools({ client: 'shop', passKey: 'x'.repeat(32) }).read('find', schema, ({ order }) => ({ order: order.trim() }))
const answer = await fetchHandler(tools)(new Request('https://app.example/find', { method: 'POST', body: '{}' }))
new Client({ url: 'https://agents.example', appKey: 'x'.repeat(32) })
if (answer.status !== 401) throw new Error(`${answer.status}`)
TS
# The types, checked as an app would
"$PACKAGE/node_modules/.bin/tsc" --strict --exactOptionalPropertyTypes --noUncheckedIndexedAccess --module nodenext --target es2023 --typeRoots "$PACKAGE/node_modules/@types" --types node app.ts
node app.js
echo "The packed file works"
