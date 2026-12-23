# multipaas for Python

Use a [MultiPaaS service](../../README.md) from a Python app, and offer it your functions as tools. Python 3.11 or later.
The package needs only httpx and PyJWT. It isn't published yet, so install it from this repo:

```bash
pip install ./packages/python   # or: pip install "git+ssh://git@github.com/joeflack4/MultiPaaS.git#subdirectory=packages/python"
```

It's version 0.x, so things may still change. Only your app's server uses it, never a browser.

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

- **Methods:** `start`, `get`, `recent`, `decide` and `stop`. Each is for one company, `org`: take it from your own sign-in.
- **`AsyncClient`** has the same methods, for asyncio.
- **`request_id`:** make one for each thing the user asks, and keep it. The same one gives the same run. `start` uses that to try
  once more if no answer comes. Nothing else is tried again.
- **`history` and `tools`:** the earlier messages of a conversation, and stricter tools for one run, as
  [the service describes](../../docs/api.md).
- **Errors** are all a `ServiceError` with a `status`: `AppKeyError` (401), `NotFoundError` (404), `ConflictError` (409),
  `InvalidError` (422, with `fields`), `TooManyError` (429) and `NoAnswerError`. After no answer to `decide` or `stop`, look with `get`.
- **https** is required, except on this computer. Redirects aren't followed, and proxy settings from the environment aren't used.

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
  the model wrote them. Check the arguments as you would any input.
- **`read` or `change`:** mark them right. Only a `change` is protected from being made twice.
- **`evidence` and `check`** are what [the service asks for itself](../../docs/api.md). Both only read.
- **`Refused("why")`** means that nothing was changed. The service gets a 422, and the model reads why. Any other error is a 500
  without details, and the log has only its kind and place. To see more, pass `on_error(error, tool)`, and keep clients' data out
  of your logs.
- **Answers** are a dict, up to 64 KB. Send them as UTF-8. Writing other letters as `\u` escapes, as Flask does, makes them longer.
- **Flask and other code without asyncio:** `asyncio.run(tools.handle(...))`. `postgres_once` needs asyncio throughout, so write
  [your own `once`](src/multipaas/once.py).

## Never make a change twice

The service gives the same change in a run the same key. `once` saves it, so that a repeat gets the first answer.

| The first try | A repeat gets |
|---|---|
| Ended well | The first answer |
| Raised `Refused` | A new try: nothing was changed |
| Is still running | 503 |
| Failed some other way, or the app stopped | 503: nobody knows what happened |

**A change and its key belong in the same database transaction.** Otherwise a crash between the two leaves a change that nothing
remembers, or a key for a change that never happened. `postgres_once(pool)` does this with an asyncpg pool, and this table (the
Node package uses the same one):

```sql
CREATE TABLE IF NOT EXISTS multipaas_once (
    key text PRIMARY KEY,  -- From the pass
    answer text,           -- Empty: started, and not known to have ended
    made_at timestamptz NOT NULL DEFAULT now()
);
```

1. It saves the key as started, and commits that.
2. It begins a transaction and calls your function, with the connection as `context.db`.
3. It saves the answer in the same transaction, and commits. Your change and the answer are both saved, or neither is.

- **Use `context.db`** for the change, in an `async def`. What you do on another connection isn't part of the transaction. Don't end the
  transaction yourself: that counts as an unknown end.
- **A change outside your database**, such as a payment, can't be rolled back. Give that system `context.key` as its idempotency
  key. Raise `Refused` only if you know that nothing happened.
- **A row without an answer** stays. Look what happened before you remove it.
- **Keep the rows** at least as long as a run can wait for approval.

`memory_once()` is **for development only**: it forgets everything at a restart, and two copies of your app don't share it.

## Try the example

A small shop with FastAPI ([example/app.py](example/app.py)), with the service's mock model. From the repo's root:

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt ./packages/python fastapi uvicorn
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

## Tests

From the repo's root, with the service's `requirements.txt` installed:

```bash
pip install -e "packages/python[test]"
python -m pytest packages/python -W ignore   # Set TEST_DATABASE_URL to test postgres_once too
(cd packages/python && mypy src example)
```

They include [the shared pass cases](../../contract/passes.json) and one full run against the real service.
