# Design

**Status:** the service works, and two apps use it online ([how to use it](api.md)). Its engine is also a Python package, which an
app can run inside itself ([packages](packages.md)). The rest is a plan.

## Decided

| Decision | Why |
|---|---|
| **A service that apps call** is the main product. A client with developers may run the engine inside a Python app instead | Client apps are in different languages. One engine serves both, so no rule exists twice |
| **A separate copy and database for each client** | A break-in, bad release or busy client stays with one client |
| **One codebase, and every client runs `main`** by default | One place to fix things |
| **Where a client runs is a setting of that client** | Start cheap. Move one client to something bigger when it needs it |
| **Cloud Run, with or without Neon, first.** AWS EKS later | Close to free while quiet, and already used by Joe's other apps |
| **CarePath is the first app** | It has working agents and 21 test cases to compare with |
| **Pydantic AI runs the loop, with our own rules on top** | It did as well as CarePath's loop: 105 of 105 cases right, at about the same cost and speed ([trial](../trials/pydantic_ai_loop/README.md)) |
| **Mission Control gets a short summary of each run** | [Full details are a later question](https://github.com/joeflack4/mission-control-center/issues/62) |

## Each client has one file

`clients/<name>.json` says whether the client is on, where it runs, and with what ([example](../clients/example.json)). It holds the names of secrets, never their values. The idea comes from CarePath's [`deploy/targets.json`](https://github.com/joeflack4/CarePath/blob/main/deploy/targets.json), which switches Cloud Run and AWS on or off for one app. Here every client has its own switches.

| `host` | `database` | For | Notes |
|---|---|---|---|
| `cloudrun` | `none` | Demos | Nothing is kept: history and waiting approvals are lost when it sleeps |
| `cloudrun` | `neon` | **Normal choice** | A Neon project for each client. The [free plan](https://neon.com/docs/introduction/plans) allows 100 projects, with 1 GB and 100 compute hours a month each |
| `aws-eks` | Postgres, to be chosen | Clients who need AWS, or constant heavy use | Later. Costs money while it's on, even when unused |

**What we keep from CarePath's setup**
- The same tested image runs everywhere. Only settings differ.
- Switching a client off closes it to traffic and deletes nothing.
- The AWS switch only *allows* a deployment. Starting one stays a separate, deliberate command, because it costs money.
- Automatic tests cover both hosts, so the one that's off keeps working.

**What AWS costs:** in November 2025, CarePath's AWS version had about $276 a month in fixed costs, and was running at about $700 because of data transfer ([notes](https://github.com/joeflack4/CarePath/blob/main/notes/notes/costs/costs.md)). A smaller setup would cost less, because that one also ran its own language model.

**Changing hosts:** both use Postgres, so data can be moved. Moving it is a planned step with a backup, not something that happens when the setting changes.

## Versions and branches

`version` is `main` unless a client needs something else:

1. **A setting** or its own tools. Try this first.
2. **A fixed version:** the client stays on a known release for a while.
3. **Its own branch:** the last resort. Each fix then has to be merged and tested there too.

Google's trust setup accepts deployments only from `main`. So the deploy workflow always runs from `main`, and fetches the version the client's file names.

## The parts

| The service | The app |
|---|---|
| Model calls, with a backup provider | Users, sign-in and permissions |
| The loop, tool rules, approvals, no action twice | Business data, and the tools that read or change it |
| Limits on cost and use | Prompts, wording and test cases |
| Run history, test engine | The check that work was really done |

1. The app's server asks for a run. The browser never calls the service.
2. The service asks the model, and checks each tool call: on, ask or off.
3. For a tool that needs it, the app first shows the evidence from its own data. Without enough, nobody is even asked.
4. To use a tool, it calls the app back with a signed, short-lived pass for this run and company. The app decides what the pass may read. The model can't choose the company.
5. If a person must approve, the run is saved and stops. The approval continues it.
6. The app checks the result, and the service records the answer.

Every run records its client and company, so clients could share a copy later without changing the apps.

**Where the code is:** the parts on the left are `packages/python/src/multipaas/engine/`. `agent_service/` puts a web API in front
of it, reads the settings, and calls the app over HTTP with a pass. An app with the engine inside calls its functions directly.

## Security rules

- Each client has its own database, model key, service account and secrets.
- A hard spending limit is set at the model provider too.
- Each client agrees which companies see its data.
- No message text or personal details in logs or summaries.
- Card numbers never reach the service.

## Managing clients

A management page will list clients, set up new ones and do routine work. Setting up a client is a script first, and the page then uses that script.

**The page shouldn't hold cloud admin keys.** It proposes a change to a client's file, and the deploy workflow carries it out. That way a break-in there doesn't give someone every client, and each change is on record.

## Order

1. **Done.** Try the loop on CarePath's 21 cases.
2. **Done.** The service, on one computer.
3. Client files, and deploying to Cloud Run with or without Neon.
4. **Done.** CarePath's clinic service agent: 110 of 110 test runs right, as with its own loop ([#6](https://github.com/joeflack4/MultiPaaS/issues/6)).
5. Chat features: several turns, live streaming, document search.
6. The next client app.
7. The management page.
8. AWS, when a client needs it.

A part is built only when CarePath or a client app will use it.

## Open

- How each client gets their own Mission Control, and how it fits with our frontend. Joe decides from options: [#12](https://github.com/joeflack4/MultiPaaS/issues/12).
- Whether clients with sensitive data get their own Google Cloud project. It separates them more, and adds setup.
- Neon's free plan, or a paid one, for real client data: backups, limits and terms.
- Which Postgres to use on AWS.
