# multipaas for Node

For a Node app that uses a MultiPaaS service:

- **Client:** start runs, follow them, and approve or stop them.
- **Tools:** turn the app's own functions into tools that the service's agents can use safely.

**It needs a running MultiPaaS service.** The service does the work: the model, the rules, approvals and cost limits. This package doesn't run agents itself ([why](../../docs/packages.md)). For what goes over the wire, see [the API](../../docs/api.md).

Node 22.1 or later. TypeScript types included. No dependencies. For the app's server only: never put a key in a browser.

## Install

It isn't published. Build a file from this repo, and install that:

```bash
cd packages/node && npm ci && npm pack       # makes multipaas-0.1.0.tgz
cd ~/your-app && npm install /path/to/multipaas-0.1.0.tgz
```

`npm install` from a Git address doesn't work, because the package isn't at the top of the repo.

## Use the service

```ts
import { Client } from 'multipaas'

const client = new Client({ url: process.env.AGENTS_URL!, appKey: process.env.AGENTS_APP_KEY! })

// org and user come from your own sign-in, never from the browser
let run = await client.start(org, { requestId, agent: 'support', userId, message, wait: 20 })
if (run.approval) {
  // Show run.approval.title, .arguments and .evidence to a person who may decide
  run = await client.decide(org, run.id, { approvalId: run.approval.id, approve: true, by: userId, wait: 20 })
}
```

| Method | Does |
|---|---|
| `start(org, { requestId, agent, userId, message, history?, wait? })` | Starts a run |
| `get(org, id, { wait? })` | Shows it |
| `recent(org, { limit? })` | The company's latest runs |
| `decide(org, id, { approvalId, approve, by, wait? })` | Approves or refuses what waits |
| `stop(org, id, { by, wait? })` | Stops it |

- **Request id:** make one for each thing the user asks, and keep it. The same one gives the same run. `start` uses that to try once more if no answer comes. Nothing else is tried again.
- **Errors** are all a `ServiceError` with a `status`: `KeyError` (401), `NotFoundError` (404), `ConflictError` (409), `InvalidError` (422, with `fields`), `TooManyError` (429) and `NoAnswerError` (no connection, or too slow).
- **The address** has to be https, except on this computer. Redirects aren't followed.

## Offer tools

```ts
import express from 'express'
import { Refused, Tools, expressHandler, postgresOnce } from 'multipaas'

const tools = new Tools({ client: 'my-client', passKey: process.env.AGENTS_PASS_KEY!, once: postgresOnce(pool) })
  .read('find_order', async ({ order }, { org }) => findOrder(org, order))
  .change('refund_order', async ({ order }, { org }, db) => {
    const { rowCount } = await db.query('UPDATE orders SET refunded = price WHERE org = $1 AND id = $2 AND refunded = 0', [org, order])
    if (!rowCount) throw new Refused('There is no such order, or it was refunded already')
    return { status: 'refunded' }
  })
  .evidence('refund_order', async ({ order }, { org }) => [{ check: 'The order exists', ok: await exists(org, order), detail: order }])
  .check(async (_, { org, run }) => ({ confirmed: await refundedBy(org, run) }))

// Before any express.json(): the body has to be read as it arrived
app.post('/agent-tools/:tool', express.raw({ type: '*/*', limit: '64kb' }), expressHandler(tools))
```

The tools' names and parameters are also listed in [the agents file](../../docs/api.md#the-agents-file), which is what the model sees.

- **The context** has `org`, `user`, `run` and `key`, from the signed pass. **Never take the company or the user from the arguments,** which the model wrote. Check the arguments as you would any input.
- **`read` or `change`:** a tool that changes anything has to be a `change`.
- **Say no with `Refused('why')`,** and only if nothing was changed. The model reads the reason. Any other error becomes a 500 without details, and the service takes it that nobody knows whether the change happened.
- **Errors** are logged by their kind only. To see more, pass `onError(error, tool)`, and keep clients' data out of your logs.
- **Answers** are objects of up to 64 KB.

Other frameworks:

- **Standard `Request` and `Response`** (Next.js, Hono and others): `const handle = fetchHandler(tools)`. The tool's name is the last part of the address.
- **Anything else:** `const { status, answer } = await tools.handle({ tool, authorization, body })`, where `body` is the bytes as they arrived. Limit the size while reading it.

## Never make a change twice

`once` remembers each change by the key in its pass, so a repeat gets the first answer. **The change and its key belong in the same database transaction.** Otherwise a crash between them leaves a change without its key, or a key without its change.

`postgresOnce(pool)` does that. It takes a [`pg`](https://node-postgres.com) pool and needs this table:

```sql
CREATE TABLE multipaas_once (key text PRIMARY KEY, answer text, made_at timestamptz NOT NULL DEFAULT now());
```

For each change it runs, on one connection:

```
BEGIN
INSERT the key            -- a second try with the same key waits here
your tool, with that connection as its third argument
UPDATE the key with the answer
COMMIT                    -- the change and the key are saved together, or neither is
```

- **Use that connection for the change.** A query on the pool is outside the transaction. Don't `COMMIT` or `ROLLBACK` in a tool.
- **A change outside your database,** such as a payment or an email, can't be rolled back. Give `context.key` to the other system as its idempotency key. If it has none, save the key and commit before you call it, with your own `once`.
- **Old keys** can be removed after some days, by `made_at`.

**Your own `once`** is an object with one method, `run(key, work)`. See the comments in [once.ts](src/once.ts).

`memoryOnce()` is **for development only:** the keys are lost at a restart, and two copies of the app don't share them.

## Try the example

[A small shop](examples/shop.mjs) offers its tools, starts a run and asks you to approve a refund. It uses the service's mock model, so it costs nothing. It needs Python 3.11 with the service's packages (see the [root README](../../README.md)):

```bash
cd packages/node
npm ci && npm run build
PYTHON=$PWD/../../.venv/bin/python examples/run.sh
```

## Tests

```bash
PYTHON=/path/to/python TEST_DATABASE_URL=postgresql://postgres@localhost:5432/postgres npm test
```

They run [the shared pass cases](../../contract/passes.json), and one full run against the real service. Without `PYTHON` or `TEST_DATABASE_URL`, those parts are skipped.
