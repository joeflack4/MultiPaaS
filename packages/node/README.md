# multipaas for Node

**Easier to read online:** [the Node docs](https://multipaas.jf4.dev/node/), with search and the full reference.

For a Node app that uses a MultiPaaS service:

- **Client:** start runs, follow them, and approve, stop or delete them.
- **Tools:** turn the app's own functions into tools that the service's agents can use safely.

**It needs a running MultiPaaS service.** The service does the work: the model, the rules, approvals and cost limits. This package doesn't run agents itself ([why](../../docs/packages.md)). For what goes over the wire, see [the API](../../docs/api.md).

Node 22.1 or later. Written in TypeScript, with its types included. No dependencies. For the app's server only: never put a key in a browser.

## Install

It isn't published. Build a file from this repo, and install that:

```bash
cd packages/node && npm ci && npm pack       # makes multipaas-0.2.1.tgz
cd ~/your-app && npm install /path/to/multipaas-0.2.1.tgz
```

`npm install` from a Git address doesn't work, because the package isn't at the top of the repo. What changed between versions: [the changelog](CHANGELOG.md).

## Use the service

```ts
import { Client } from 'multipaas'

const client = new Client({ url: process.env.AGENTS_URL!, appKey: process.env.AGENTS_APP_KEY! })

// org and user come from your own sign-in, never from the browser
let run = await client.start(org, { requestId, agent: 'support', userId, message, wait: 20 })
if (run.status === 'waiting_for_approval') {
  // Show run.approval.title, .arguments and .evidence to a person who may decide
  run = await client.decide(org, run.id, { approvalId: run.approval.id, approve: true, by: userId, wait: 20 })
}
```

| Method | Does |
|---|---|
| `start(org, { requestId, agent, userId, message, history?, tools?, wait? })` | Starts a run |
| `get(org, id, { wait? })` | Shows it |
| `recent(org, { limit? })` | The company's latest runs |
| `decide(org, id, { approvalId, approve, by, wait? })` | Approves or refuses what waits |
| `stop(org, id, { by, wait? })` | Stops it |
| `deleteRuns(org, { userId })` or `(org, { all: true })` | [Deletes the text](#delete-runs) of one user's runs, or of all the company's |
| `dashboardLink({ userId, role })` | [A link into the service's dashboard](#the-dashboard-and-alerts), for the client's own staff |
| `checkAlerts()` | [Looks for alerts now](#the-dashboard-and-alerts), and sends the new ones |
| `help.sync(...)`, `help.docs()`, `help.handle(...)` | [The help assistant](#the-help-assistant) |

### Read a run

A run is one of four kinds, and `status` says which. Look at it first: TypeScript then knows what else there is.

```ts
import type { Run } from 'multipaas'

function words(run: Run): string | null {
  switch (run.status) {
    case 'running':
      return 'Still working' // Ask again: client.get(org, run.id, { wait: 20 })
    case 'waiting_for_approval':
      return run.approval.title // Always there in this status
    case 'done':
      return `${run.outcome}: ${run.answer}`
    case 'failed':
    case 'stopped':
      return run.reason
  }
}
```

- **Go by `status`, not by `approval`.** For a moment after a decision, a run can be `running` and still show the approval that was just decided.
- **`done` isn't always success.** It ended with an `outcome`, which can also be that it couldn't do the work. `confirmed` says whether [your own check](#evidence-and-a-check) agreed.
- **`steps`** says what happened. Each step has a `kind`: `model`, `tool`, `approval`, `finish` or `scope`, or `other` for one that this version doesn't know.
- **What the service sends is checked.** If it isn't a run, you get a `ServiceError` that names the field, and not half a run.

```ts
const found = run.steps.filter((step) => step.kind === 'tool' && step.tool === 'find_order' && !step.refused && !('error' in step.result))
```

A step is `refused` if a rule didn't allow it, or the app refused a change. A read that failed isn't: it has `{ error }` in its `result`.

### Delete runs

```ts
const count = await client.deleteRuns(org, { userId }) // Or { all: true }, for all of the company's
```

- **It can't be undone.** The text of the runs goes: messages, answers, steps and who asked. [What stays](../../docs/api.md#deleting-runs) has no text, and the run then has `textDeletedAt`.
- **Runs that work or wait are stopped first.** A change that was already on its way to your app may still happen.
- **A `userId` that is missing** is a `TypeError`, and never deletes everybody's.
- **Not tried again by itself.** After a `NoAnswerError`, it's safe to ask again.

### The dashboard and alerts

```ts
const { url } = await client.dashboardLink({ userId, role: 'viewer' }) // Then send the person's browser there, at once
const { found, sent, notSent } = await client.checkAlerts()
```

- **The link is only for the client's own staff:** they see the runs of every company. Check that first. It works one time, for a minute, so don't log it. The service has to [allow it](../../docs/dashboard.md#from-the-clients-own-app), or you get a `NotFoundError`.
- **`checkAlerts`** is for a service that sleeps: call it on a schedule. If [alerts](../../docs/metrics.md#alerts-sent-to-you) aren't set up, you get a `NotFoundError`.

### The help assistant

The service's [help assistant](../../docs/help.md) answers questions from your app's documentation. Its robot and pages run in the browser, and ask your app, which passes the requests on. Two things are yours to do:

```ts
import express from 'express'

// 1. When your app starts: send your pages, if the service doesn't have this revision yet
await client.help.sync({ revision, sectionUrl: '{url}#{anchor}', pages: [{ slug: 'Farming', title: 'Farming', url: '/Farming', markdown }] })

// 2. Pass on what the browser asks, and say who it is. Before any express.json()
app.use('/api/help', express.raw({ type: () => true, limit: '256kb' }), async (req, res) => {
  const { org, user, staff } = signedIn(req) // From your own sign-in
  const body = Buffer.isBuffer(req.body) ? req.body : undefined
  const answer = await client.help.handle({ method: req.method, url: req.url, body, org, user, staff })
  res.status(answer.status).set(answer.headers).end(answer.body)
})
```

- **What the browser says about who it is isn't used:** the user and the name under a decision come from you.
- **`staff`** says who may draft replies to customers, decide about them and read the report. Anybody else gets a 403.
- **Only the help assistant's own requests are passed on.** Anything else gets a 404, also the one that replaces the documents.
- **The example needs Express 5.** With Express 4, catch the errors of an async route yourself.
- **Protect the route as your others,** against other websites that make a signed-in browser send something.
- **If the service can't be reached,** or your app key is wrong, the browser gets a 502, and the log says why.

### Good to know

- **Request id:** make one for each thing the user asks, and keep it. The same one gives the same run. `start` uses that to try once more if no answer comes. Nothing else is tried again.
- **Stricter tools for one run:** `tools: { refund_order: 'off' }` (or `'ask'`). It never loosens what the agents file says. `run.tools` shows what was asked.
- **`approve`** has to be `true` or `false`. Anything else, such as `'yes'`, is refused before it's sent.
- **Errors** from the service are all a `ServiceError` with a `status`: `KeyError` (401), `NotFoundError` (404), `ConflictError` (409), `InvalidError` (422, with `fields`), `TooManyError` (429) and `NoAnswerError` (no connection, or too slow, so without a status). A call that is wrong itself is a `TypeError`.
- **The address** has to be https, except on this computer. Redirects aren't followed.

## Offer tools

```ts
import express from 'express'
import { Refused, Tools, expressHandler, postgresOnce } from 'multipaas'
import { z } from 'zod'

const Order = z.object({ order: z.string() })

const tools = new Tools({ client: 'my-client', passKey: process.env.AGENTS_PASS_KEY!, once: postgresOnce(pool) })
  .read('find_order', Order, async ({ order }, { org }) => findOrder(org, order))
  .change('refund_order', Order, async ({ order }, { org }, db) => {
    const { rowCount } = await db.query('UPDATE orders SET refunded = price WHERE org = $1 AND id = $2 AND refunded = 0', [org, order])
    if (!rowCount) throw new Refused('There is no such order, or it was refunded already')
    return { status: 'refunded' }
  })
  .evidence('refund_order', async ({ order }, { org }) => [{ check: 'The order exists', ok: await orderExists(org, order), detail: `Order ${order}` }])
  .check(async (_, { org, run }) => ({ confirmed: await wasRefundedBy(org, run) }))

// Before any express.json(): the body has to be read as it arrived
app.post('/agent-tools/:tool', express.raw({ type: () => true, limit: '64kb' }), expressHandler(tools))
```

The tools' names and parameters are also listed in [the agents file](../../docs/api.md#the-agents-file), which is what the model sees.

- **The context** has `org`, `user`, `run` and `key`, from the signed pass. **Never take the company or the user from the arguments,** which the model wrote.
- **`read` or `change`:** a tool that changes anything has to be a `change`.
- **Say no with `Refused('why')`,** and only if nothing was changed. The model reads the reason. Any other error becomes a 500 without details, the service takes it that nobody knows whether the change happened, and it isn't run again.
- **Errors** are logged by their kind only. To see more, pass `onError(error, tool)`, and keep clients' data out of your logs.
- **Answers** are objects of up to 64 KB.

### Check the arguments

The model wrote the arguments, so they can be anything. Give a tool a schema, and they're checked before your function runs. It then gets them with their types.

- **Any library that follows [Standard Schema](https://standardschema.dev) works,** such as [Zod](https://zod.dev), [Valibot](https://valibot.dev) and [ArkType](https://arktype.io). This package depends on none of them.
- **Arguments that don't fit** get a 422, such as `Wrong arguments: order: Invalid input: expected string, received number`. The model reads that and can correct itself. Nothing was changed. If the tool has `evidence`, the same words come as a fact that is against it.
- **What the schema makes of them** is what your function gets, with defaults and transforms.
- **Put the same limits in the agents file's `parameters`,** as far as JSON Schema can say them. That is what the model sees, and the service checks it before a person is asked. A limit that is only in your schema can turn a use down after somebody approved it, unless the tool has `evidence`: that is checked before.
- **Without a schema** the arguments are `Record<string, unknown>`, and TypeScript makes you check each one before you use it:

```ts
import { Refused, Tools } from 'multipaas'

const lookup = new Tools({ client: 'my-client', passKey }).read('find_order', async ({ order }, { org }) => {
  if (typeof order !== 'string') throw new Refused('order has to be a text')
  return findOrder(org, order)
})
```

### Evidence and a check

- **`evidence(name, facts)`** gives [the facts for and against one use of a tool](../../docs/api.md#evidence-before-a-person-is-asked), before a person is asked. It gets the same arguments as the tool, checked with the same schema. Register the tool first: a name that isn't registered doesn't compile. (For a name in a variable, TypeScript can't tell, so use the name itself.)
- **`check(use)`** answers whether [the work of this run was really done](../../docs/api.md#was-it-really-done): `{ confirmed, detail? }`, from your own data for `run`.
- **Keep what `read` and `change` return,** or write them as one chain as above. Which tools there are is part of the type.

Other frameworks:

- **Standard `Request` and `Response`** (Next.js, Hono and others): `const handle = fetchHandler(tools)`. The tool's name is the last part of the address.
- **Anything else:** `const { status, answer } = await tools.handle({ tool, authorization, body })`, where `body` is the bytes as they arrived. Limit the size while reading it.

## Never make a change twice

`once` remembers each change by the key in its pass, so a repeat gets the first answer and runs nothing. **The change and its saved answer belong in the same database transaction.**

`postgresOnce(pool)` does that. It takes a [`pg`](https://node-postgres.com) pool, on the database that your changes are in, and needs this table (the same as the Python package's):

```sql
CREATE TABLE IF NOT EXISTS multipaas_once (
    key text PRIMARY KEY,  -- From the pass
    answer text,           -- Empty: started, and not known to have ended
    made_at timestamptz NOT NULL DEFAULT now()
);
```

For each change it runs, on one connection:

```
INSERT the key            -- saved as started, and committed, before anything changes
BEGIN
your tool, with that connection as its third argument
UPDATE the key with the answer
COMMIT                    -- the change and its answer are saved together, or neither is
```

- **Use that connection for the change.** A query on the pool is outside the transaction. Don't `COMMIT` or `ROLLBACK` in a tool.
- **`Refused` removes the key.** After any other error, or if the app stops halfway, the key stays with no answer. A repeat then gets a 503 and runs nothing, because a change outside your database, such as a payment or an email, may have happened. A person has to look, and remove the row if nothing did.
- **For such a change,** also give `context.key` to the other system as its idempotency key, if it takes one.
- **A repeat while the first try runs** gets a 503 at once.
- **Old keys** with an answer can be removed after some days, by `made_at`.

**Your own `once`** is an object with one method, `run(key, work)`, which throws `Busy` for a change that has no answer. See the comments in [once.ts](src/once.ts).

`memoryOnce()` is **for development only:** the keys are lost at a restart, and two copies of the app don't share them.

## Try the example

[A small shop](examples/shop.ts), in TypeScript, offers its tools, starts a run and asks you to approve a refund. It uses the service's mock model, so it costs nothing. It needs Node 22.18, which runs TypeScript as it is, and Python 3.11 with the service's packages (see the [root README](../../README.md)):

```bash
cd packages/node
npm ci && npm run build
PYTHON=$PWD/../../.venv/bin/python examples/run.sh
```

## Tests

```bash
PYTHON=/path/to/python TEST_DATABASE_URL=postgresql://postgres@localhost:5432/postgres npm test
```

They run [the shared pass cases](../../contract/passes.json), and one full run against the real service. Without `PYTHON` or `TEST_DATABASE_URL`, those parts are skipped. The help assistant's part also needs pgvector in that Postgres.
[types.ts](test/types.ts) has the mistakes that mustn't compile.

Before a release, also try the packed file, and how other tools see it:

```bash
test/try_pack.sh
npm run check:package
```
