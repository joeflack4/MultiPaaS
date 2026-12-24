This is the protocol as agreed with the multi-paas-control repo, with what this node does worked in ([how to switch it on](control.md)).

# How Control talks to a node

Schemas: `src/shared/node-protocol.ts` in the multi-paas-control repo. Signature cases that both sides run: [`contract/control-passes.json`](../contract/control-passes.json) and [`contract/event-passes.json`](../contract/event-passes.json).

## Rules

1. Control asks the node over HTTPS, under `/control/v1/`. The node may send events to Control.
2. Each node has its own keys. One leaked key opens one node.
3. Every request names the person behind it. The node writes down each change and each look at text, with that name.
4. **The client can switch it off at the node.** No request from Control can switch it on, and there is no address for it.
5. Control can never make a tool looser than the agents file, or raise a limit above the ceiling set at the node.
6. No message text in any answer or event, except from the one address that is for it.
7. Unknown fields in an answer are ignored. Unknown fields in a request body are refused.

## Keys

- **Control to node:** an Ed25519 key pair for each node. Control keeps the private half. The node has only the public half, in a setting, as a list so that keys can be changed without a gap: `AGENTS_CONTROL_PUBLIC_KEYS` = `{"<kid>": "<base64url of 32 bytes>"}`.
- **Node to Control (events):** another pair, the other way round. The node keeps the private half.
- Other settings: `AGENTS_CONTROL_NODE` (the node's id, for `aud`), `AGENTS_CONTROL_URL`, and `AGENTS_CONTROL_EVENT_KEY` = `{"kid", "key"}`, the 32 private bytes as base64url.
- `AGENTS_CONTROL_PUBLIC_KEYS` and `AGENTS_CONTROL_NODE` are set both or neither, and need the dashboard. `AGENTS_CONTROL_URL` and `AGENTS_CONTROL_EVENT_KEY` too: both or neither.
- No list set means no connection: every `/control/` address is like any unknown address of the service. It answers 404 with the app's key, and 401 without.
- The app's key, dashboard sign-ins and passes for tools never open `/control/`, and a pass of Control opens nothing else.

## The pass

`Authorization: Bearer <JWT>`, `alg` is `EdDSA`, header has `kid`.

| Claim | Value |
|---|---|
| `iss` | `multipaas-control` |
| `aud` | The node's id, such as `acme-main` |
| `sub`, `name` | The person: a lasting id, and the name to show |
| `iat`, `exp` | `exp` is at most 60 seconds after `iat` |
| `jti` | Random, 32 hex characters |
| `use` | `read`, `text` or `change` |
| `method`, `path` | Exactly as sent. `path` includes the query, such as `/control/v1/runs?status=failed` |
| `body_sha256` | SHA-256 of the body as sent, in hex. Of nothing, if there is no body |
| `reason` | Why, 3 to 300 characters. Needed for `text` and `change` |

**The node checks,** in this order, and answers 401 with `wrong_pass` if any fails, without saying which:
1. `kid` is known, the signature is right, `alg` is `EdDSA`
2. `iss`, `aud`, `exp` (no leeway), `iat` at most 30 seconds ahead, `exp - iat` at most 60
3. `method`, `path` and `body_sha256` match the request
4. `use` is the one that the address needs, and `reason` is there if needed
5. `jti` wasn't used before. Needed for `text` and `change`

A body of more than 32 KB gets 422 `invalid` before the pass is looked at.

Then, in this order: `switched_off`, `too_many`, `unsupported`, then `changes_off`, then `text_off` or `decisions_off`. An unknown address gets `unsupported` with any right pass, whatever its `use`.

**Words in answers and events** have no control characters, except line breaks and tabs. The node takes them out, because Control refuses a whole answer that has one.

## What the client allows

Set at the node by the client: `connection` is `full`, `read` or `off`, and two more switches, `text` and `decisions`, each `true` or `false`. This node has no `text_until`. A node starts as its deployment says (`AGENTS_CONTROL_CONNECTION`), and that is `off` if nothing is said. `text` and `decisions` start as `false`. After that, only an owner at the client changes it, in the node's own dashboard.

| State | Answer |
|---|---|
| `off` | Every address: 403 `switched_off`, with `since`. Nothing else is told |
| `read` | Changes: 403 `changes_off` |
| `text: false` | Text: 403 `text_off` |
| `decisions: false` | Approving or refusing a run: 403 `decisions_off`. It's the client's business decision, such as a refund |

## Errors

`{"error": "words for a person", "code": "..."}`

| Status | `code` | |
|---|---|---|
| 401 | `wrong_pass` | |
| 403 | `switched_off`, `changes_off`, `text_off`, `decisions_off` | The client's choice |
| 404 | `not_found` | |
| 404 | `unsupported` | This node's version doesn't have it. Control hides the button |
| 409 | `changed` | The state isn't what `expected` said |
| 409 | `maybe_done` | A retry could repeat a change |
| 409 | `wrong_state` | Such as stopping a run that ended |
| 409 | `paused` | A retry or a decision while its agent is paused |
| 403 | `paused_by_client` | Control can't resume what the client paused |
| 422 | `looser`, `above_ceiling`, `invalid` | |
| 429 | `too_many` | More than 120 requests in a minute, all together |
| 503 | `node_fault` | Such as no database. A node that is down answers whatever its host does |

## What this node has

`can`: `agents`, `limits`, `runs`, `metrics`, `changes`, `check`, `text`, `stop`, `decide`, `pause`, `tools`, `view`, `events`. Not built: `retry` and `PUT /limits/{name}`, which answer `unsupported`. In `GET /limits` the `ceiling` and `file_value` equal the `value`.

## Read (`use: read`)

| Address | Gives |
|---|---|
| `GET /status` | Everything for the list and the top of the page, in one answer: version, services with health, connection, `can` (what this version supports), pauses, counts, cost today and limits. Also, if the node counts them: `last_run_at`, and `app_refused_24h`, the requests of the client's app that it refused (`wrong_key`, `too_many`, `invalid`) |
| `GET /agents` | Agents, versions, pauses, and each tool with `file_mode` and `mode` (what holds now) |
| `GET /limits` | Each limit: `value`, `file_value`, `ceiling`, and use now |
| `GET /runs` | Short lines, newest first. Filters: `status`, `agent`, `org`, `reason_code`, `user`, `request_id`, `since` (inclusive), `until` (not inclusive), `limit` (50, at most 100), `cursor`. An unknown filter: 422 |
| `GET /runs/{id}` | One run with its steps, **without text** |
| `GET /metrics?from&to&bucket=hour\|day` | Runs by status, cost, tokens, time taken, tool failures. Three of them are optional: `handed_over`, the `done` runs whose outcome is neither a success for that agent nor `refused`; `refused_claims`, the `done` runs where the agent said it was done and the app's check disagreed at least once, however they ended; and `unconfirmed`, which is always 0 here, as a run can't end as a success that the app's check refused. The last two are missing if no agent has a check. If there were more than 20,000 runs, the oldest are left out, and `complete_from` says from which point on the numbers are whole |
| `GET /changes?cursor` | What changed at the node, newest first: started, version, limits, tools, pauses, connection. With who |
| `GET /view` | What the client sees in the node's dashboard: `parts`, each with `id`, `name`, `shown` (what holds now) and `file_shown` (what the node's settings say). And `changed_at`, `by` and `via`, or `null` if nobody changed it. Show each part by its `name`, so that a new one needs no change at Control |
| `GET /check` | The node tests itself: database, model provider (without a paid call), the app's tools address, clock |

**A run whose text is deleted** has `text_deleted_at` in `GET /runs`, `GET /runs/{id}` and its text. Missing means it isn't. Its `user_id` is `deleted`, its texts are empty and it has no steps.

**Without text** means: `message`, `answer`, the model's words, tool arguments and results, evidence details, and a run's own `reason` are left out. The reason that a person writes for a pause or a change isn't text in this sense, and is shown. In their place is their length, such as `"message_chars": 212`. What stays: ids, tool names, statuses, rules, times, tokens, cost and `reason_code`.

- **Who:** `by` is a name to show. A person of Control is `control:<name>` in the node's switches, steps and record, with the name from the pass cleaned (letters, digits, `_.@-`, at most 60). `via` says from where: `client`, `control` or `node`. The node also keeps the person's id from the pass.
- **Days** are in UTC, also for cost limits.
- **`stopping`** is true while a run was asked to stop and hasn't yet. Its status stays `running`.
- **`GET /changes`** leaves out sign-ins, and looks at runs by the client's own people.
- **Never sent by this node:** `cost_limit_company` (a company's daily limit is `cost_limit_day`), `tool_failed`, `tool_unsure`, `check_failed` and `refused`.
- **`GET /check`** says `ok: null` for the model when it's the mock, or when the provider's answer doesn't tell.
- **Refused runs** have the status `done` and the outcome `refused`. `reason_code` is null.

`reason_code` groups failures: `cost_limit_run`, `cost_limit_day`, `cost_limit_company`, `too_many_steps`, `model_unreachable`, `model_error`, `tool_failed`, `tool_unsure`, `check_failed`, `cut_off`, `stopped_by_person`, `paused`, `refused`, `other`.

## Text (`use: text`)

`POST /runs/{id}/text`, body `{}`: the texts of one run. A POST, so that it's never cached or repeated by accident. One run each time, there is no list. The node writes down each look.

## Changes (`use: change`)

Every change and every look at text is written on the node's record before it happens. If that fails, it doesn't happen. Reads are only listed among the node's messages.

Every body has `action_id` (made by Control). Sending the same one again with the same address and body gives the first answer, and does nothing. With another address or body: 422 `invalid`. Only a change that was made is remembered, so after an error the same `action_id` may be tried again. If the service stopped or broke between doing and answering: 409 `maybe_done`. Answers are kept for 30 days. `expected` is what the person saw: if it's no longer so, 409 `changed`.

| Address | Body, besides `action_id` |
|---|---|
| `POST /runs/{id}/stop` | |
| `POST /runs/{id}/decision` | `approval_id`, `approve` |
| `POST /runs/{id}/retry` | Starts a new run from the same message, only if the old one `failed` or was `stopped` and no change was made or may have been made. Gives the new run's id |
| `POST /pause`, `POST /resume` | `agent`, or `null` for all. Working runs stop before their next step. A new run is made and ends at once. Both are `stopped` with the `reason_code` `paused`. Waiting ones keep waiting, and a decision gets 409 `paused`. **Control can resume only what Control paused** |
| `PUT /agents/{agent}/tools/{tool}` | `mode`: `ask`, `off`, or `null` for what the file says. `expected` |
| `PUT /view` | `parts`: `{"cost_total": true, "tokens": null}`, where `null` means what the node's settings say. `expected`: the same ids, with the `shown` that the person saw. All or none are changed. Unknown ids, or ids that differ: 422 `invalid`. The result has `parts` with what holds now. In `GET /changes` it's a line of kind `other` |
| `PUT /limits/{name}` | `value`, or `null` for what the file says. At most `ceiling`. `expected` |

Each answers `{"ok": true, "action_id", "result": {...}}`.

Control may undo what any person of Control set, never what the client's people set (403 `paused_by_client`, also for tools). It may make what the client set stricter, and it stays the client's. Owners at the client may undo everything.

**Approving for a client:** the person is Joe, not the client's user. The node keeps `via: control`, with the person's name and id.

## Events (node to Control)

`POST <control>/intake/v1/node-events`, signed by the node with the same kind of pass: `iss` is the node's id, `aud` is `multipaas-control`, `use` is `event`, no `sub`, `name` or `reason`.

```json
{"events": [{"id": "…32 hex…", "at": "2026-12-23T10:00:00.000Z", "type": "run_failed", "data": {"run": "…", "agent": "support", "reason_code": "model_unreachable"}}]}
```

- Types: `started` (version), `run_failed`, `run_waiting`, `limit_near` (80%), `limit_reached`, `service_unhealthy`, `service_healthy`, `connection_changed`, `changed` (as in `GET /changes`).
- `data` for each type, with nothing that is text:

| Type | `data` |
|---|---|
| `started` | `version`, `commit` |
| `run_failed` | `run`, `agent`, `reason_code` |
| `run_waiting` | `run`, `agent`, `tool` |
| `limit_near`, `limit_reached` | `limit`, `used`, `value`. For `usd_per_day` and `usd_per_day_per_company`, once a day each |
| `service_unhealthy`, `service_healthy` | `service`, `detail` |
| `connection_changed` | `mode`. No `changed` beside it |
| `changed` | The line of `GET /changes`, without `at` |

- At most 100 events and 64 KB. Control ignores an `id` it has. Events are a hint: Control never acts on a node because of one.
- With `connection: off`, the node sends one last `connection_changed`, then nothing.
- This node looks every 60 seconds while it's awake, and when a run ends or waits. It sends each thing once, waits 10 seconds and tries 3 times. It sends no `service_unhealthy` or `service_healthy` yet.
- If Control can't be reached, the node drops events after a few tries. It never holds up a run.

## Versions

`GET /status` has `protocol: 1`. New fields and addresses may be added to 1. `can` tells Control which it has.

## Changed since proposal 1

- 2026-12-24: `GET` and `PUT /view`. A node that has them says `view` in `can`.
- `via` beside `by`: in pauses, steps and changes. `stopping` on runs. `next` on changes.
- New codes: `wrong_state`, `paused`, `paused_by_client`, `node_fault`.
- Control can't resume a pause that the client made.
- An `action_id` used again for something else is refused. Errors aren't remembered.
- Said clearly: the order of refusals, UTC days, defaults for `GET /runs`, what refused runs look like.
- After a fresh look, 2026-12-24: the `decisions` switch, `text_until`, finding runs by `user` and `request_id`, `last_run_at`, `app_refused_24h` and `unconfirmed`. All may be missing at a node, and missing means no or not known.
- Agreed with the MultiPaaS session: a pause stops working runs before their next step, and a node's connection is off unless its deployment says otherwise.
