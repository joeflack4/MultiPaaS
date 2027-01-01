# multipaas for Python

**Easier to read online:** [the Python docs](https://multipaas.jf4.dev/python/), with search and the full reference.

Use a [MultiPaaS service](../../README.md) from a Python app, and offer it your functions as tools. Python 3.11 or later.
The package needs only httpx and PyJWT (and typing-extensions before Python 3.12). With the extra `engine`, it can also [run MultiPaaS inside your app](#without-the-service).
It isn't published yet, so install it from this repo:

```bash
pip install ./packages/python   # or: pip install "git+https://github.com/joeflack4/MultiPaaS.git#subdirectory=packages/python"
pip install "./packages/python[engine]"   # With the engine
```

It's version 0.x, so things may still change: see [the changelog](CHANGELOG.md). Only your app's server uses it, never a browser.

## Ask the service

```python
from multipaas import Client

client = Client("https://agents.example.com", app_key)
run = client.start(org, request_id=form_id, agent="support", user_id=user, message=message, wait=20)

if run.status == "waiting_for_approval":
    show(run.approval.title, run.approval.arguments, run.approval.evidence)
    # Later, when a person has decided. Check first that they may
    run = client.decide(org, run.id, approval_id=run.approval.id, approve=True, by=user, wait=20)
```

- **Methods:** `start`, `get`, `recent`, `decide`, `stop` and [`delete_runs`](#delete-runs). Each is for one company, `org`: take it from your own sign-in.
  There is also [`dashboard_link` and `check_alerts`](#the-dashboard-and-alerts), and [`help`](#the-help-assistant).
- **`AsyncClient`** has the same methods, for asyncio.
- **`request_id`:** make one for each thing the user asks, and keep it. The same one gives the same run. `start` uses that to try
  once more if no answer comes. Nothing else is tried again.
- **`history` and `tools`:** the earlier messages of a conversation, and stricter tools for one run, as
  [the service describes](../../docs/api.md).
- **Errors** are all a `ServiceError` with a `status`: `AppKeyError` (401), `NotFoundError` (404), `ConflictError` (409),
  `InvalidError` (422, with `fields`), `TooManyError` (429) and `NoAnswerError` (without a status). After no answer to `decide` or `stop`, look with `get`.
- **https** is required, except on this computer. Redirects aren't followed, and proxy settings from the environment aren't used.

### Read a run

A run is a `RunningRun`, `WaitingRun`, `DoneRun` or `UnfinishedRun`, and `status` says which. Each is a `Run`. Look at `status` first: mypy and Pyright then know what else there is.
For your own functions, `AnyRun` is the type for any of them.

```python
from multipaas import AnyRun

def words(run: AnyRun) -> str | None:
    if run.status == "waiting_for_approval":
        return run.approval.title      # Always there in this status
    if run.status == "done":
        return f"{run.outcome}: {run.answer}"
    return run.reason                  # None while it's running
```

- **Go by `status`, not by `approval`.** For a moment after a decision, a run can be `running` and still show the approval that was just decided.
- **`done` isn't always success.** It ended with an `outcome`, which can also be that it couldn't do the work. `confirmed` says whether your own check agreed.
- **`steps`** says what happened, as a list of dicts with types. Look at `step["kind"]` first: `model`, `tool`, `approval`, `finish` or `scope`, or `other` for one that this version doesn't know.

### Delete runs

```python
count = client.delete_runs(org, user_id=user)   # Or all=True, for all of the company's
```

- **It can't be undone.** The text of the runs goes: messages, answers, steps and who asked. [What stays](../../docs/api.md#deleting-runs) has no text, and the run then has `text_deleted_at`.
- **Runs that work or wait are stopped first.** A change that was already on its way to your app may still happen.
- **A `user_id` that is `None`** is a `TypeError`, and never deletes everybody's.
- **Not tried again by itself.** After a `NoAnswerError`, it's safe to ask again.

### The dashboard and alerts

```python
link = client.dashboard_link(user_id=user, role="viewer")   # Then send the person's browser to link.url, at once
alerts = client.check_alerts()                              # alerts.found, .sent and .not_sent
```

- **The link is only for the client's own staff:** they see the runs of every company. Check that first. It works one time, for a minute, so don't log it.
  The service has to [allow it](../../docs/dashboard.md#from-the-clients-own-app), or you get a `NotFoundError`.
- **`check_alerts`** is for a service that sleeps: call it on a schedule. If [alerts](../../docs/metrics.md#alerts-sent-to-you) aren't set up, you get a `NotFoundError`.

### The help assistant

The service's [help assistant](../../docs/help.md) answers questions from your app's documentation. Its robot and pages run in the browser, and ask your
app, which passes the requests on. Two things are yours to do, here with an `AsyncClient` and FastAPI:

```python
# 1. When your app starts: send your pages, if the service doesn't have this revision yet
await client.help.sync(revision=revision, section_url="{url}#{anchor}",
                       pages=[{"slug": "Farming", "title": "Farming", "url": "/Farming", "markdown": text}])

# 2. Pass on what the browser asks, and say who it is
@app.api_route("/api/help/{path:path}", methods=["GET", "POST"])
async def help_requests(path: str, request: Request):
    person = signed_in(request)      # From your own sign-in
    answer = await client.help.handle(request.method, path, request.url.query, await request.body(),
                                      org=person.org, user=person.id, staff=person.is_staff)
    return Response(answer.body, answer.status, answer.headers)
```

- **What the browser says about who it is isn't used:** the user, and the `name` under a decision, come from you.
- **`staff`** says who may draft replies to customers, decide about them and read the report. Anybody else gets a 403.
- **Only the help assistant's own requests are passed on.** Anything else gets a 404, also the one that replaces the documents.
- **Protect the route as your others:** limit the size of a request, and keep other websites from making a signed-in browser send something.
- **If the service can't be reached,** or your app key is wrong, the browser gets a 502, and the log says why.

## Offer tools

```python
from multipaas import Refused, Tools, postgres_once

tools = Tools("my-client", pass_key, postgres_once(pool))

@tools.read("find_order")
def find_order(arguments, context):          # A plain function runs in a thread
    ...

@tools.change("refund_order")
async def refund_order(arguments, context):
    row = await context.db.fetchrow(
        "UPDATE orders SET refunded = price WHERE org_id = $1 AND number = $2 AND refunded = 0 RETURNING price",
        context.org, arguments.get("order"))
    if not row:
        raise Refused("There is no such order, or it was refunded already")
    return {"status": "refunded"}

@tools.evidence("refund_order")              # The facts, before a person is asked
def refund_facts(arguments, context):
    return [{"check": "The order exists", "ok": exists(context.org, arguments.get("order")), "detail": ""}]

@tools.check                                 # Was this run's work really done?
def check(arguments, context):
    return {"confirmed": refunded_by(context.org, context.run)}
```

Then one route, in any framework. Pass on the body **as it arrived**, since the pass is signed over its bytes:

```python
@app.post("/agent-tools/{tool}")
async def use_tool(tool: str, request: Request):
    status, answer = await tools.handle(tool, request.headers.get("authorization"), await request.body())
    return JSONResponse(answer, status)
```

- **Limit the request's size** in your server too. `handle` refuses over 64 KB, but only after your app has read it.
  [The example](example/app.py) stops reading there.
- **`context`** has `org`, `user`, `run` and `key`, from the signed pass. Never take the company or user from `arguments`:
  the model wrote them. [Check the arguments](#check-the-arguments) as you would any input.
- **`read` or `change`:** mark them right. Only a `change` is protected from being made twice.
- **`evidence` and `check`** are what [the service asks for itself](../../docs/api.md#evidence-before-a-person-is-asked). Both only read.
- **`Refused("why")`** means that nothing was changed. The service gets a 422, and the model reads why. Any other error is a 500
  without details, and the log has only its kind and place. To see more, pass `on_error(error, tool)`, and keep clients' data out
  of your logs.
- **Answers** are a dict, up to 64 KB. Send them as UTF-8. Writing other letters as `\u` escapes, as Flask does, makes them longer.
- **Flask and other code without asyncio:** `asyncio.run(tools.handle(...))`. `postgres_once` needs asyncio throughout, so write
  [your own `once`](src/multipaas/once.py).

### Check the arguments

The model wrote the arguments, so they can be anything. Give a tool a schema, and they're checked before your function runs:

```python
from pydantic import BaseModel

class Order(BaseModel):
    order: str

@tools.read("find_order", Order)
def find_order(wanted: Order, context):
    return look_up(context.org, wanted.order)
```

- **A schema** is a [Pydantic](https://docs.pydantic.dev) model, a `TypeAdapter` (so also a dataclass), or your own function: it takes the arguments, raises `ValueError` if they're wrong,
  and returns what your tool should get, or nothing for the arguments as they are.
  This package doesn't need Pydantic itself.
- **Your function gets what the schema makes of them,** with defaults and conversions. So does `evidence` for the same tool.
- **Arguments that don't fit** get a 422, such as `Wrong arguments: order: Input should be a valid string`. The model reads that and can correct itself. Nothing was changed. If the tool
  has `evidence`, the same words come as a fact that is against it.
- **Put the same limits in the agents file's `parameters`,** as far as JSON Schema can say them. That is what the model sees, and the service checks it before a person is asked.
- **Evidence for a tool that doesn't exist,** such as after a typing mistake, is an error in the log at the first call. An `Engine` doesn't start with it.

## Never make a change twice

The service gives the same change in a run the same key. `once` saves it, so that a repeat gets the first answer.

| The first try | A repeat gets |
|---|---|
| Ended well | The first answer |
| Raised `Refused` | A new try: nothing was changed |
| Is still running | 503 |
| Failed some other way, or the app stopped | 503: nobody knows what happened |

**A change and its key belong in the same database transaction.** Otherwise a crash between the two leaves a change that nothing
remembers, or a key for a change that never happened.

`postgres_once(pool)` does this with an asyncpg pool, and this table (the
Node package uses the same one):

```sql
CREATE TABLE IF NOT EXISTS multipaas_once (
    key text PRIMARY KEY,  -- From the pass
    answer text,           -- Empty: started, and not known to have ended
    made_at timestamptz NOT NULL DEFAULT now()
);
```

1. `postgres_once` saves the key as started, and commits that.
2. It begins a transaction and calls your function, with the connection as `context.db`.
3. It saves the answer in the same transaction, and commits. Your change and the answer are both saved, or neither is.

- **Use `context.db`** for the change, in an `async def`. What you do on another connection isn't part of the transaction. Don't end the
  transaction yourself: that counts as an unknown end.
- **A change outside your database**, such as a payment, can't be rolled back. Give that system `context.key` as its idempotency
  key. Raise `Refused` only if you know that nothing happened.
- **A row without an answer** stays. Look what happened before you remove it.
- **Keep the rows** at least as long as a run can wait for approval.

`memory_once()` is **for development only**: it forgets everything at a restart, and two copies of your app don't share it.

## Without the service

With `multipaas[engine]`, your app runs the engine itself: the same rules, approvals and cost limits as the service, which runs
on it too. There is no second server, and no HTTP, pass or key between you and your tools.

```python
from multipaas import Tools, postgres_once
from multipaas.engine import Engine, Limits

tools = Tools(once=postgres_once(pool))        # Then the same functions as for the service. No client name or pass key is needed
...

async with Engine("agents.json", tools, model="openai/gpt-oss-120b", model_api_key=key,
                  database_url=database_url, limits=Limits(usd_per_day=2), rules=[no_large_refunds]) as engine:
    run = await engine.start(org, request_id=form_id, agent="support", user_id=user, message=message, wait=20)
```

- **The same words as `AsyncClient`:** `start`, `get`, `recent`, `decide`, `stop` and `delete_runs`, with the same arguments, `Run` and errors.
  To move between the service and the engine, change the line that makes it.
- **The [agents file](../../docs/api.md#the-agents-file)** is the same. At the start, every tool, `evidence` and `check` that it
  names has to be registered, and `read` and `change` have to agree with its `changes`.
- **Your functions behave as over HTTP:** `Refused`, unknown ends, 64 KB and `once` are the same. After `limits.tool_seconds`,
  nobody waits for a function any longer, but it isn't cancelled.
- **`rules`** are [your own](#rules-of-your-own), such as `no_large_refunds` here.
- **`model`** is `"mock"`, a model's name at `model_url` (Hugging Face unless you set it), or your own
  [Pydantic AI model](https://ai.pydantic.dev/models/). Its cost is counted from what it reports, or else at a high price.
- **Runs** are kept in `database_url` (Postgres, in the tables `agent_runs`, `agent_actions` and `agent_spend`), or in your own
  [`Store`](src/multipaas/engine/store.py) with `store=`. Without either, they're in memory and lost at a restart.
- **One `Engine` for each app process.** Several processes may share the database.
- **Close it,** with `async with` or `await engine.close()`. It waits a few seconds for what is about to end.

### Rules of your own

A rule is a function, `async` or not, that is asked before each use of a tool: `rule(tool, arguments, context)`.

| The rule | Then |
|---|---|
| returns `None` | The use goes on, as the agents file says |
| returns `"ask"` | A person has to approve it |
| raises `Refused("why")` | It isn't used, and the model reads why |
| does anything else: another error, another value, or takes too long | It isn't used |

A rule can only make things stricter. It comes after a tool being `off`, the evidence and the limits, and it can't undo an `ask`.
After a person approved, rules that refuse are asked again.

[The example](example/engine.py) runs like this, with the mock model.

## Try the example

A small shop with FastAPI ([example/app.py](example/app.py)), with the service's mock model. From the repo's root:

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt fastapi uvicorn && .venv/bin/pip install --no-deps ./packages/python
PYTHON="$PWD/.venv/bin/python" packages/python/example/run.sh
```

Then, in another terminal:

```bash
curl -s http://127.0.0.1:3200/ask -H 'content-type: application/json' -d '{"request_id":"try-1","message":"Order 1001 arrived broken"}'
# Approve it, with the run's id and approval.id from the answer
curl -s http://127.0.0.1:3200/runs/RUN_ID/decision -H 'content-type: application/json' -d '{"approval_id":"ID","approve":true}'
```

## What the package can't protect

It runs in your app, so your code can weaken it: a change marked as `read`, a company taken from the arguments, or `memory_once`
in production. Keep the two keys secret and different, and give the pass key to nothing but the service and `Tools`.

With the engine, there is no separate service that guards your app, so also:

- **Any code in your process can get around it:** call your functions directly, change the engine's insides or write to its
  tables. It guards against what a model asks for, not against your own code or someone who got into your app.
- **You decide who is who.** `org`, `user_id` and `by` are taken as given. Take them from your own sign-in.
- **Rules and tools see your data.** A rule that changes something, or one that trusts the arguments, is yours to get right.
- **Your own `Store`** has to do what [the protocol](src/multipaas/engine/store.py) says, above all let only one caller take an
  approval or start a change. `once` still keeps a change from being made twice, but not the rest.
- **Rules live in the engine that has them.** Another engine, or the service, on the same database can approve and go on with a
  waiting run by its own rules and agents file. Give each app its own database.
- **The limits are yours.** Set a spending limit at the model's host as well.
- **The database holds the messages, tool results and conversations.** Protect and back it up as your own data.

## Tests

From the repo's root, with the service's `requirements.txt` installed:

```bash
pip install -e "packages/python[test]"
python -m pytest packages/python -W ignore   # Set TEST_DATABASE_URL to test postgres_once too, and with pgvector the help assistant
(cd packages/python && mypy src example)
```

They include [the shared pass cases](../../contract/passes.json), one full run against the real service, and the engine against
the service: the same requests have to get the same answers. The engine's rules are tested with the service's, in `tests/`.
