# MultiPaaS as a package, not only a service

Is it a good idea to offer MultiPaaS as a package too, for Python and Node? Written 2026-12-23.

**Status:** both packages are built, and the Python package has the engine, which the service now runs on. Nothing is published.
See [Python](../packages/python/README.md) and [Node](../packages/node/README.md).

## Answer

**Yes, for both languages, but not the same package in each.**

- **Python: the whole engine.** An app can run it inside itself, with no second service. A trial of 29 lines did a full run this way: look something up, wait for approval, make one change, confirm it.
- **Node: everything an app needs to use the service.** It starts and follows runs, and turns ordinary Node functions into tools that are safe to call. The engine stays in the service, which the client can host themselves.
- **One repo for all of it.** A change to the rules, both packages and their tests then land together.

## Who it's for

| | A: no technical staff | B: has developers, and their own hosting |
|---|---|---|
| Who runs MultiPaaS | We do: one copy for each client, as now | They do |
| Python app | The service | The package inside their app, or the service on their hosting |
| Node app | The service | The service on their hosting, with the Node package in their app |
| What they can change | The agents file, through us | Agents, tools, checks, model and limits. In Python also storage and extra rules |
| Who installs updates | We do | They do, when they want |
| Who answers when it breaks | We do | They do, with our help if they pay for it |

**The service stays the main product.** Situation A never needs to know about packages. Our own client apps gain too: the pass check that each app writes by hand today becomes a tested function.

## Why Node doesn't get the engine

The engine is the part that must not be wrong: approvals, no change made twice, cost limits, and what happens after a crash. It is about 1,200 lines, built on a Python library.

- **A second engine means every rule is written, reviewed and fixed twice,** and the two will drift apart. Temporal had this with its SDKs and [moved the hard part into one shared core](https://temporal.io/blog/why-rust-powers-core-sdk).
- **There is a well-used pattern for this.** Open Policy Agent is [a library for its own language, and usually a service next to the app for others](https://www.openpolicyagent.org/docs/integration). That is the same split.
- **What Node loses:** one more container to run, and a short network call for each step.
- **What would change this:** a paying client who needs Node and can't run a container. Then port the engine, with the shared test cases as the measure.

## What it costs us

- **More to support.** Clients of type B run old versions, on hosting we can't see. Start with version 0.x, where things may still change, and keep the public part small.
- **Their developers can weaken the safety.** Inside their own app, nothing stops them. So extra rules may only make things stricter, and the docs say what the package can't protect.
- **The package is heavy.** The engine and what it needs take about 190 MB. So `pip install multipaas` has only the small part, and `multipaas[engine]` adds the rest.
- **No client has asked for it yet.** So build the small, useful version now, and wait for a real client before going further.

## What was built

```
agent_service/      the service: the web side, its settings, and calling the app with a pass
contract/           test cases that both packages must pass
packages/python/    pip: multipaas. Its engine is what the service runs on
packages/node/      npm: multipaas
```

| | Python | Node |
|---|---|---|
| Start, follow, approve and stop runs | yes | yes |
| Turn functions into tools: check the pass, and never make a change twice | yes | yes |
| Delete runs, open the dashboard, check alerts, pass on the help assistant's requests | yes | yes |
| Check a tool's arguments with a schema | yes, with Pydantic or your own function | yes, with Zod, Valibot, ArkType or any [Standard Schema](https://standardschema.dev) |
| Run the engine inside the app | yes, `multipaas[engine]` | no |
| Add stricter rules in code | yes, with the engine | no |

**The same words in both:** `client.start()`, `get()`, `recent()`, `decide()`, `stop()`, `help.handle()` and `tools.handle()`. Longer names differ only in their spelling: `delete_runs()` and `deleteRuns()`.

**Installing from the repo:** Python can install from a Git address. Node can't, since the package isn't at the top of the
repo. It needs the packed file ([how](../packages/node/README.md#install)).

## Still to decide

**Publishing on PyPI and npm.** Both names (`multipaas`) were free on 2026-12-23. It needs accounts, so nothing is published. Until then, install from this repo. The licence is [GPL-3.0](../LICENSE), version 3 only.
