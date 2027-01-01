# Changelog of multipaas for Python

While it's 0.x, a new middle number can break things.

## 0.2.0 (2027-01-01)

What goes over the wire is the same, so it works with the same services. An older service answers the new requests with an error.

**New**

- **`client.delete_runs(org, user_id=...)`** or `all=True` deletes the text of runs. `Engine` has it too.
- **`client.dashboard_link(user_id=..., role=...)`** lets one of the client's own staff into the service's dashboard.
- **`client.check_alerts()`** looks for alerts now, and sends the new ones.
- **`client.help`** is for an app that shows the help assistant: `sync` sends your pages, and `handle` passes on what browsers ask, and only what each person may ask.
- **Schemas for a tool's arguments:** `tools.read(name, schema)` and `tools.change(name, schema)`, with a Pydantic model, a `TypeAdapter` or your own function. Evidence gets the same checked arguments.
- **Runs split by `status`,** for type checkers: `RunningRun`, `WaitingRun`, `DoneRun` and `UnfinishedRun`. Each is a `Run`, and `AnyRun` is any of them.
- **`run.steps` has types.** They are still dicts with the same names. What an older service leaves out is None.

**Changed, so check your code**

- **`recent` gives a `list[AnyRun]`.** A type checker doesn't take that for a `list[Run]`.
- **A step of a kind that this version doesn't know** is `{"kind": "other", "sent": ...}`.
- **An `Engine` doesn't open** with evidence for a tool that isn't registered. `Tools.handle` logs it.
- **A run with an unknown status,** or one without what its status needs, is a `ServiceError`.

## 0.1.0 (2026-12-23)

The first version: the client, the tools and the engine.
