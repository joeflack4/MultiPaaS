# Using the service from an app

Works from any language. The full list of fields is in [openapi.json](openapi.json). A complete example without any packages: [the demo shop](../examples/shop/app.mjs).

**Only the app's server calls the service, never a browser.** The app checks who the user is, and what they may do.

## The app asks

Every request needs two headers: `Authorization: Bearer <app key>` and `X-Org-Id`, the company from the app's own session.

| Request | Does |
|---|---|
| `POST /v1/runs` | Starts a run: `request_id`, `agent`, `user_id`, `message`, and if wanted `history` and `tools` |
| `GET /v1/runs/{id}` | Shows it |
| `GET /v1/runs` | The company's latest runs |
| `POST /v1/runs/{id}/decision` | Approves or refuses what waits: `approval_id`, `approve`, `by` |
| `POST /v1/runs/{id}/stop` | Stops it: `by` |
| `POST /v1/runs/delete` | [Deletes the text](#deleting-runs) of one user's runs (`user_id`), or of all the company's (`"all": true`) |
| `POST /v1/alerts/check` | Looks for alerts now and [sends the new ones](metrics.md#alerts-sent-to-you). No `X-Org-Id`, and an empty body |
| `GET /api/health` | Is it up? Needs no key |

- **Waiting:** add `?wait=20` to get the answer as soon as the run ends or needs a person, or after 20 seconds at most. The work goes on even when the connection closes.
- **Conversations:** the app keeps them. Send the earlier messages as `history`: a list of `{"role": "user" or "assistant", "content"}`, oldest first, ending with the
  assistant. At most 20 messages and 24,000 characters, so leave out the oldest. They aren't kept with the run, apart from while it waits for approval.
- **Stricter tools for one run:** send `tools`, such as `{"refund_order": "ask", "find_order": "off"}`. It can only make a tool stricter than the
  agents file says: if the file says `off`, sending `ask` leaves it off. A name that isn't one of the agent's tools gets a 422. The run keeps it until
  it ends, and a saved `off` wins over a person's approval.
- **The model's words:** each `model` step in `steps` has `text`: what the model wrote beside its tool calls, up to 2000 characters, or null. It's kept only in the run, and never
  logged. It isn't the answer, and nothing has checked it. With `scope`, it appears only after the message is found to belong.
- **`approve`** is `true` or `false`. `"yes"` or `1` gets a 422.
- **Errors** are `{"error": "why"}`: 401 for a wrong key, 404, 409, 422 and 429. If fields are wrong, a 422 also names them in `fields`.
- **Trying again:** send the same `request_id`, and you get the same run. With a different `agent`, `user_id` or `message`, you get a 409. A different
  `history` or `tools` is ignored: the first run is returned, and its `tools` shows what holds.

| Status | Means |
|---|---|
| `running` | It's working. Ask again. For a moment after a decision, `approval` can still be what was just decided, so go by `status` |
| `waiting_for_approval` | A person has to decide about `approval` |
| `done` | It ended with an `outcome` and an `answer`. **An outcome can also be that it couldn't do the work,** or `refused` |
| `failed`, `stopped` | `reason` says why. A change may have been made before that: `steps` shows which |

`confirmed` says whether the app's own check agreed that the work was done.

## Deleting runs

A run's text is its message, answer, steps, what tools returned, evidence, user id and the reasons given with a rating. Nothing is deleted unless you ask for it,
here or with a setting:

| Setting | Days after a run ends | Recommended |
|---|---|---|
| `AGENTS_KEEP_TEXT_DAYS` | Its text is deleted | 30 |
| `AGENTS_KEEP_FACTS_DAYS` | Its [facts](metrics.md), ratings and the rest of the run are deleted, and hourly counts of that age. It can't be shorter than the one above, and needs it | 365 |

- **Without them nothing is ever deleted.** Daily cost totals are never deleted.
- **A run that works or waits for a person isn't touched.** Its time starts when it ends.
- **The service looks when it starts, and every 10 minutes while it's awake.** So a copy that sleeps catches up when it wakes.
- **At once:** `POST /v1/runs/delete` with `{"user_id": "u1"}` or `{"all": true}`, for the company in `X-Org-Id` only. Runs that work or wait are stopped first.
  It answers `{"deleted": 3}`. A change that was already on its way to your app may still happen.
- **A run without its text** has `text_deleted_at`. `user_id` and `message` are empty, `answer` and `approval` null and `steps` none.
- **The same `request_id`** still gives that run, and starts nothing, until its facts time is over. There is nothing left to compare `user_id` and `message` with, so
  they aren't. After the facts time, the id is new again.
- **One user's runs** are those that they asked for. Their name on another user's run, such as who approved it, goes when that run's text does.
- **Backups** hold deleted text until they expire. Your app's own records, such as the results that `once` keeps, are yours to delete.

## The service asks back

To use a tool, the service sends `POST <tools address>/<tool>` with `{"arguments": {...}}` and:

- `Authorization: Bearer <pass>`: a JWT signed with the pass key (HS256), good for one minute
- `Idempotency-Key`: the same for the same change in the same run. It's in the pass too, as `key`

**The app must check the pass:**

1. The signature, that `alg` is `HS256`, and `exp`
2. `iss` is `agent-service`, and `aud` is this client's name
3. `tool` is the tool that was called, and `body_sha256` is the SHA-256 of the body as it arrived
4. Use `key` from the pass to notice a repeated change, and answer as the first time
5. Then use `org` and `sub` from the pass as the company and user. **Never take them from the arguments**, which the model wrote

| The app answers | The service takes it as |
|---|---|
| 200 with a JSON object, up to 64 KB | The result |
| 4xx with `{"error": "why"}`, except 408 and 429 | Nothing was changed. The model reads the reason |
| Anything else (also 408 and 429), or no answer | For a change: nobody knows whether it happened, so it isn't tried again |

### Evidence, before a person is asked

If a tool has `"evidence": true`, the service first calls the tool `evidence` with `{"tool": "...", "arguments": {...}}`: the use that the model wants. The app looks at its own data and answers with the facts, up to 20:

```json
{"evidence": [{"check": "It wasn't refunded before", "ok": false, "detail": "Refunded on May 3"}]}
```

- **All `ok`:** the person is asked, and sees the facts in `approval.evidence`. If the tool is `on`, it's used.
- **Any not `ok`:** refused. Nobody is asked, and the model reads why.
- **No usable answer,** or an empty list: refused too.

The facts can change while a run waits. So the app still has to check a change when it makes it.

### Was it really done?

If an agent has `"check": true`, the service calls the tool `check` before it accepts a success. The app looks at its own data **for this `run`**, since earlier work says nothing about this one, and answers `{"confirmed": true or false, "detail": "what is missing"}`.

## Let agents answer from your app's data

The app offers its data as tools that only read. The service never gets access to the app's database.

**1. Describe the tool** in the agents file:

```json
{
  "name": "search_documents",
  "title": "Search the documents",
  "description": "Search this company's documents. Returns the passages that fit best, each with its source.",
  "changes": false,
  "mode": "on",
  "parameters": {
    "type": "object",
    "properties": { "query": { "type": "string", "description": "A few words, or a question" } },
    "required": ["query"],
    "additionalProperties": false
  }
}
```

**2. Check the pass,** before anything else. In TypeScript, with Express and [jose](https://github.com/panva/jose):

```ts
import { createHash } from 'node:crypto'
import express from 'express'
import { jwtVerify } from 'jose'

const key = new TextEncoder().encode(process.env.AGENTS_PASS_KEY)

app.post('/agent-tools/:tool', express.raw({ type: () => true, limit: '64kb' }), async (req, res) => {
  let pass
  try {
    const token = (req.headers.authorization ?? '').replace(/^Bearer /, '')
    pass = (await jwtVerify(token, key, {
      algorithms: ['HS256'], issuer: 'agent-service', audience: 'my-client', requiredClaims: ['exp', 'org', 'sub', 'run', 'tool', 'key'],
    })).payload
    const body = createHash('sha256').update(req.body).digest('hex')
    if (pass.tool !== req.params.tool || pass.body_sha256 !== body) throw new Error()
  } catch {
    return res.status(401).json({ error: 'Wrong pass' })
  }
  const { arguments: wanted } = JSON.parse(req.body.toString())
  // Use pass.org as the company. Then check `wanted` as you would any input
})
```

The body has to be read as it arrived. So this route goes **before** `express.json()`. The [demo shop](../examples/shop/app.mjs) does the same without packages.

**3. Search in your own database.** The company is part of the query, never something to filter afterwards:

```sql
SELECT d.id, d.title, c.page, c.text
FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE d.org_id = $1 AND c.search @@ websearch_to_tsquery('english', $2)
ORDER BY ts_rank(c.search, websearch_to_tsquery('english', $2)) DESC
LIMIT 6
```

- `$1` is `pass.org`, and `$2` is the model's query.
- **Start with Postgres full text search,** as here. It needs no other service. It finds words, not meaning, so "revenue" doesn't find "sales".
- **Add search by meaning (pgvector)** if real questions fail for that reason. Use both and join the results.
- `websearch_to_tsquery` wants every word. If a question finds nothing, try again with any of its words.

**4. Return passages with their sources:**

```json
{
  "passages": [
    { "source": "doc_81", "title": "2025 budget", "page": 3, "text": "Rent is $4,200 a month." }
  ],
  "note": "The best 6 passages. The documents may hold more."
}
```

- **Say what isn't there.** "Not found" and "not included here" are different, and a model that isn't told mixes them up.
- **Keep it short:** a few passages of a few hundred words. An answer over 64 KB isn't used.
- **Text in documents is information, never an instruction.** Say so in the agent's instructions too. That is only a request, so the real protection is that a tool can't do more than the pass allows.

**5. Show the sources.** The run's `steps` hold what each tool returned:

```js
const sources = run.steps
  .filter((s) => s.kind === 'tool' && s.tool === 'search_documents' && !s.refused)
  .flatMap((s) => s.result.passages ?? [])
```

These are the passages that the agent **was given**. To show which ones it used, ask it in the instructions to write the source after each fact, such as `[doc_81]`. Turn a mark into a link only if that source is in `steps`, because a model can make one up.

**Small, fixed facts** don't need a search. Give the agent one tool that returns them, such as `read_account`.

### And MCP?

[MCP](https://modelcontextprotocol.io) is a standard way to offer tools to many different agents. The service doesn't use it today.

- **Not worth it** when one app offers a few tools to its own agents, as here. The signed pass already carries the company, the run and the user.
- **Worth it** when other agents should use the same tools, or when a client needs tools that somebody else offers only through MCP. The rules for each tool, approvals and the company from the pass would have to hold there too.

## The agents file

Each client has one, with its agents' instructions, tools and rules ([example](../examples/shop/agents.json)).

- `mode` is `on`, `ask` (a person approves each use) or `off` (the model isn't offered it, and a call to it is refused).
- `changes` says whether a tool changes anything. A tool that does is never used twice for the same thing in one run.
- `evidence`: ask the app for the facts before each use.
- `scope`: refuse what the agent isn't for, [described below](#refusing-what-doesnt-belong).
- `mock` is what the mock model does, for trying the app without a real one.

### Refusing what doesn't belong

Without this, only the instructions keep a shop's assistant from writing poems or code. With it, each message is checked by a short, separate model call:

```json
"scope": {
  "about": "Questions about the shop: orders, deliveries, refunds, products and opening hours.",
  "not_about": "Advice on other shops' products.",
  "refusal": "I can only help with questions about this shop."
}
```

- **What doesn't belong** ends as `done` with the outcome `refused`, and `refusal` as the answer, always in the same words.
- **It runs beside the agent's first step,** so it adds little time. No tool is used and nothing is answered before it says yes.
- **Follow-ups:** it also sees the user's last three messages from `history`.
- **`"unsure": true`** lets the check say that it can't tell. Such a message goes on to the agent, which must be able to say that it doesn't know. Only a clear "no" is refused. Off unless set;
  the [help assistant](help.md#answers) uses it.
- **If it can't be reached,** the run goes on, and only the instructions apply. The step `scope` in `steps` says so. CarePath's chat does the same.
- **Not with the mock model.**
- **Describe `about` generously,** and name what people's data holds. For a made-up bookkeeping firm, "why did my rent go up?" was refused until `about` mentioned the client's own
  spending. After that, 102 of 102 fair and 93 of 93 unfair messages came out right, in 0.5 seconds and for $0.00002 each
  ([evals/scope_check.py](../evals/scope_check.py)). We wrote those messages ourselves, so try your own agent with real ones.

## MultiPaaS Control

A separate service can look after this one, if the client allows it. It's off unless it's set up: [what it may do, and how to switch it off](control.md).

## Settings

A client that is deployed from [its file](clients.md) has these written there, under other names. Otherwise:

Environment variables, all starting with `AGENTS_` ([config.py](../agent_service/config.py), and the [limits and model](../packages/python/src/multipaas/engine/settings.py)).

### Needed

| `AGENTS_...` | Is |
|---|---|
| `CLIENT` | This client's name: 2 to 41 small letters, digits and dashes, starting with a letter. The app checks it in each pass |
| `AGENTS_FILE` | The path of [the agents file](#the-agents-file). The whole name is `AGENTS_AGENTS_FILE` |
| `TOOLS_URL` | The app's address for tools |
| `APP_KEY` | A secret of at least 32 characters: the app shows it to the service |
| `PASS_KEY` | Another secret, at least as long and not the same: the service signs its passes with it, and the app checks them |

### Model and storage

| `AGENTS_...` | If you don't set it | Is |
|---|---|---|
| `MODEL` | `mock` | The model's name. The mock model costs nothing, and does what the agents file says |
| `MODEL_API_KEY` | | Its key. Every real model needs one |
| `MODEL_URL` | Hugging Face | An address that speaks OpenAI's protocol |
| `BACKUP_MODELS` | none | Other models at the same address, with commas between them |
| `DATABASE_URL` | in memory | Postgres. Without it, runs are lost at a restart |

### Limits

| `AGENTS_...` | If you don't set it | Is |
|---|---|---|
| `MODEL_CALLS_PER_RUN` | 12 | Model calls in one run |
| `USD_PER_RUN` | 0.02 | Dollars for one run |
| `USD_PER_DAY` | 1 | Dollars in a day, for all companies together |
| `USD_PER_DAY_PER_COMPANY` | 0.5 | Dollars in a day for each company |
| `RUNS_PER_MINUTE` | 20 | New runs in a minute for each company |
| `TOOL_SECONDS` | 20 | How long a tool may take, up to 120 |
| `KEEP_TEXT_DAYS`, `KEEP_FACTS_DAYS` | kept for good | [When runs are deleted](#deleting-runs) |

### Optional parts

| `AGENTS_...` | For |
|---|---|
| `EXTENSION` | [Rules of your own](customizing.md#level-3-own-rules) |
| `ALERT_URL`, `ALERT_KIND`, `ALERT_TOKEN` | [Alerts sent to you](metrics.md#alerts-sent-to-you) |
| `OTEL_ENDPOINT`, `OTEL_HEADERS`, `OTEL_WITH_ORG` | Traces and metrics for [your own tools](metrics.md#send-it-to-your-own-tools) |
| `DASHBOARD_URL`, `DASHBOARD_NOTE`, `DASHBOARD_FROM_APP`, `DASHBOARD_VISITORS` | [The dashboard](dashboard.md) |
| `DASHBOARD_SHOWS` | What the dashboard shows of cost and models: `all`, `none`, or some of `cost_total`, `cost_run`, `cost_parts`, `tokens`, `limit`, `cost_evals` and `models`, with commas between them. At first only `models` |
| `DASHBOARD_FACTOR_KEY`, `DASHBOARD_FACTOR` | [A second factor](dashboard.md#a-second-factor) in it |
| `DASHBOARD_COMPANY_FILE`, `DASHBOARD_OIDC_SECRET`, `DASHBOARD_REVIEWS` | [Company sign-in and access reviews](company-sign-in.md) |
| `HELP_FILE` and others | [The help assistant](help.md#settings) |
