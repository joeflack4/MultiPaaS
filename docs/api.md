# Using the service from an app

Works from any language. The full list of fields is in [openapi.json](openapi.json). A complete example without any packages: [the demo shop](../examples/shop/app.mjs).

**Only the app's server calls the service, never a browser.** The app checks who the user is, and what they may do.

## The app asks

Every request needs two headers: `Authorization: Bearer <app key>` and `X-Org-Id`, the company from the app's own session.

| Request | Does |
|---|---|
| `POST /v1/runs` | Starts a run: `request_id`, `agent`, `user_id`, `message` |
| `GET /v1/runs/{id}` | Shows it |
| `GET /v1/runs` | The company's latest runs |
| `POST /v1/runs/{id}/decision` | Approves or refuses what waits: `approval_id`, `approve`, `by` |
| `POST /v1/runs/{id}/stop` | Stops it: `by` |
| `GET /api/health` | Is it up? Needs no key |

- **Waiting:** add `?wait=20` to get the answer as soon as the run ends or needs a person, or after 20 seconds at most. The work goes on even when the connection closes.
- **Conversations:** the app keeps them. Send the earlier messages as `history`: a list of `{"role": "user" or "assistant", "content"}`, oldest first, ending with the
  assistant. At most 20 messages and 24,000 characters, so leave out the oldest. They aren't kept with the run, apart from while it waits for approval.
- **Trying again:** send the same `request_id`, and you get the same run.

| Status | Means |
|---|---|
| `running` | It's working. Ask again |
| `waiting_for_approval` | A person has to decide about `approval` |
| `done` | It ended with an `outcome` and an `answer`. **An outcome can also be that it couldn't do the work** |
| `failed`, `stopped` | `reason` says why. A change may have been made before that: `steps` shows which |

`confirmed` says whether the app's own check agreed that the work was done.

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
| 4xx with `{"error": "why"}` | Nothing was changed. The model reads the reason |
| Anything else, or no answer | For a change: nobody knows whether it happened, so it isn't tried again |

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

## The agents file

Each client has one, with its agents' instructions, tools and rules ([example](../examples/shop/agents.json)).

- `mode` is `on`, `ask` (a person approves each use) or `off`.
- `changes` says whether a tool changes anything. A tool that does is never used twice for the same thing in one run.
- `evidence`: ask the app for the facts before each use.
- `mock` is what the mock model does, for trying the app without a real one.

## Settings

Environment variables, all starting with `AGENTS_` ([config.py](../agent_service/config.py)). Needed: `CLIENT`, `AGENTS_FILE`, `TOOLS_URL`, `APP_KEY`, `PASS_KEY`. For a real model: `MODEL`, `MODEL_API_KEY`. To keep runs: `DATABASE_URL`.
