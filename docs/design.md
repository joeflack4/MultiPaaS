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
| **Real client data has its own setup:** project, database plan, model provider and time limits | Decided by Joe ([below](#real-client-data)) |
| **Each client gets a dashboard,** served by their own copy, for them and for Joe | One address and one sign-in, about $0 a month extra (an estimate), and full details never leave the client's copy ([below](#what-a-client-sees)) |
| **What leaves a client's copy has no free text:** a fixed result such as `done`, not the agent's own words | The words can hold names or other private details. Joe reads them only if the client agrees |

## Each client has one file

`clients/<name>.json` says whether the client is on, where it runs, and with what ([example](../clients/example.json), [how to use it](clients.md)). It holds the names of secrets, never their values. It can be here, or in the client's own repo. The two apps that are online keep their settings in their own repos, and don't have to move. The idea comes from CarePath's [`deploy/targets.json`](https://github.com/joeflack4/CarePath/blob/main/deploy/targets.json), which switches Cloud Run and AWS on or off for one app. Here every client has its own switches.

| `host` | `database` | For | Notes |
|---|---|---|---|
| `cloudrun` | `none` | Demos | Nothing is kept: history and waiting approvals are lost when it sleeps |
| `cloudrun` | `neon` | **Normal choice** | A Neon project for each client. The [free plan](https://neon.com/docs/introduction/plans) is for demos: 100 projects, with 1 GB and 100 compute hours a month each. Real data needs a [paid plan](#real-client-data) |
| `aws-eks` | Postgres, to be chosen | Clients who need AWS, or constant heavy use | Later. Costs money while it's on, even when unused |

**What we keep from CarePath's setup**
- The same tested image runs everywhere. Only settings differ.
- Switching a client off closes it to traffic and deletes nothing. On Cloud Run, its service takes no more requests from the internet.
- The AWS switch only *allows* a deployment. Starting one stays a separate, deliberate command, because it costs money.
- Automatic tests cover both hosts, so the one that's off keeps working.

**What AWS costs:** in November 2025, CarePath's AWS version had about $276 a month in fixed costs, and was running at about $700 because of data transfer ([notes](https://github.com/joeflack4/CarePath/blob/main/notes/notes/costs/costs.md)). A smaller setup would cost less, because that one also ran its own language model.

**Changing hosts:** both use Postgres, so data can be moved. Moving it is a planned step with a backup, not something that happens when the setting changes.

## Versions and branches

`version` is `main` unless a client needs something else:

1. **A setting,** its own tools or its own rules ([how](customizing.md)). Try this first.
2. **A fixed version:** the client stays on a known release for a while.
3. **Its own branch:** the last resort. Each fix then has to be merged and tested there too.

Google's trust setup accepts deployments only from `main`. So the deploy workflow always runs from `main`, and fetches the version the client's file names. Each version is built once, tested, and used for every client on it. One client is tried first, and the others follow only if it works.

## The parts

| The service | The app |
|---|---|
| Model calls, with a backup provider | Users, sign-in and permissions |
| The loop, tool rules, approvals, no action twice | Business data, and the tools that read or change it |
| Limits on cost and use | Prompts, wording and test cases |
| Run history, [metrics](metrics.md), [evaluations](evaluations.md), a [dashboard](dashboard.md) for people | The check that work was really done |

1. The app's server asks for a run. The browser never calls the service.
2. The service asks the model, and checks each tool call: on, ask or off.
3. For a tool that needs it, the app first shows the evidence from its own data. Without enough, nobody is even asked.
4. To use a tool, the service calls the app back with a signed, short-lived pass for this run and company. The app decides what the pass may read. The model can't choose the company.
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

## Real client data

Decided by Joe ([#18](https://github.com/joeflack4/MultiPaaS/issues/18), [#14](https://github.com/joeflack4/MultiPaaS/issues/14)), from the companies' own pages as they were on 2026-12-23. **Built so far:** [deleting runs](#deleting-runs), and [the checks and our own copy of a database](security-check.md). Demos with made-up data don't need any of it.

| | Choice | Why |
|---|---|---|
| **Google Cloud** | A project of its own for each client with sensitive data | Separate access, secrets, logs and bill. A [spend cap](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps) can pause its Cloud Run. Use is what costs money, not the project |
| **Database** | Neon's Launch plan. Scale for health data, or if a contract needs an uptime promise | The free plan restores only the last 6 hours, and stops at its limits. Launch: up to 7 days, and scheduled backups for up to 35. About $3 to $20 a month for a small client |
| **Model** | Fireworks directly. Google as the backup, once it's tested | One company instead of three, the model CarePath uses, and [normal calls aren't stored](https://docs.fireworks.ai/guides/security_compliance/data_handling) |
| **Text of a run** | Deleted 30 days after the run ends | Long enough to look into a problem |
| **Facts of a run,** [without text](metrics.md) | Kept for 12 months | To compare a year of cost and quality |

- **A Neon plan belongs to an organization,** so paying clients get one of their own. The demos stay free.
- **We keep our own nightly copy too,** outside Neon. Its terms make backups the customer's job.
- **No card numbers.** Neon and Fireworks both forbid them. A payment company holds them.
- **Health data** needs signed agreements first: with Google, Neon (Scale) and Fireworks. Google's version of the model was a preview, which Google says not to use for health data.
- **At Fireworks,** don't use the Batch API, or the Responses API with storage on. Both keep data.

### Deleting runs

Two settings say how long text and facts are kept. Both are off unless set, so a copy that is updated keeps everything as before ([how to use them](api.md#deleting-runs)). Recommended: `AGENTS_KEEP_TEXT_DAYS=30` and `AGENTS_KEEP_FACTS_DAYS=365`.

- Text means messages, answers, steps, what tools returned, evidence, user ids and the reasons people give with a rating.
- A run that waits for a person isn't deleted. Its time starts when it ends.
- The request id stays as long as the facts. Otherwise a repeated request could start the same work again.
- Daily cost totals stay for good.
- A client can agree on another time, set in its file. An app can also have one user's or one company's runs deleted at once.
- The row of a deleted run stays until its facts go, without text. What an already made change needs stays too.
- The dashboard's record of who did what is never changed, so it keeps staff names and the reasons that they typed. Evaluations and switches are kept too.
- Backups hold deleted text until they expire. With 30-day backups, it's all gone after about 60 days. Clients are told this number.
- The app keeps the business record, such as who approved a refund. The service isn't an archive.

**For a lawyer, before the first client:** the contract with each client (who is responsible, which companies see the data, how long it's kept, who reports a leak), whether Neon's and Fireworks' standard terms cover this use, and which rules apply to the client.

## What a client sees

Decided by Joe, 2026-12-23 ([#12](https://github.com/joeflack4/MultiPaaS/issues/12)). The other options were a copy of Mission Control for each client, small or full. The full one can run commands, and has no page for an app's agents.

| | The client | Joe |
|---|---|---|
| **Where** | The dashboard of their own copy | MultiPaaS Control, for all clients |
| **Runs, results, model** | Yes | Yes |
| **Messages and tool steps** | Yes, for people who have that right | Only if the client agrees. Each look has a reason and is recorded |
| **Cost** | What Joe allows, part by part | Always |
| **Approve or refuse** | Yes, by role | Only if the client agrees |
| **Stop a run, pause agents** | Yes, by role | Yes, unless the client switched that off |

- **Joe chooses in Control what a client sees.** What he hides disappears for the client. The server leaves it out, so it isn't only hidden on the page ([how](dashboard.md#what-the-client-sees)). At first, cost and tokens are hidden.
- **We have no account of our own in a client's dashboard.** The first owner gets a link, and only they know their password.
- **It opens from the client's own app,** already signed in, if that is switched on ([how](dashboard.md#from-the-clients-own-app)).
- **A summary for Joe's Mission Control too** ([private issue 4](https://github.com/joeflack4/MultiPaaS-private/issues/4)) isn't needed for this, because Control asks each copy itself.

## Managing clients

A management page will list clients, set up new ones and do routine work. Setting up a client is a script first, and the page then uses that script.

**The page shouldn't hold cloud admin keys.** It proposes a change to a client's file, and the deploy workflow carries it out. That way a break-in there doesn't give someone every client, and each change is on record.

## Order

1. **Done.** Try the loop on CarePath's 21 cases.
2. **Done.** The service, on one computer.
3. **Built, not yet used online.** [Client files](clients.md), and deploying to Cloud Run with or without Neon.
4. **Done.** CarePath's clinic service agent: 110 of 110 test runs right, as with its own loop ([#6](https://github.com/joeflack4/MultiPaaS/issues/6)).
5. Chat features: several turns and [document search with the help assistant](help.md) are done. Live streaming is left.
6. The next client app.
7. **Done.** Metrics, evaluations and a [dashboard](dashboard.md) in each copy. A page for all clients together is a separate service, MultiPaaS Control.
8. AWS, when a client needs it.

A part is built only when CarePath or a client app will use it.

## Open

- Which Postgres to use on AWS.
