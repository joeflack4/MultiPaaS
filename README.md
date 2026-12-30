# MultiPaaS

One codebase for chatbots and agents in client apps. Each client gets a separate copy, with its own database and keys.

An app asks its agent service to do something. The service calls the model, applies the rules, waits for a person where needed, limits the cost and keeps the history. The app keeps its users, its data and its screens.

**Documentation:** [jf4.dev/multipaas-docs](https://jf4.dev/multipaas-docs), with search. It has the service, and the packages for [Node](https://multipaas.jf4.dev/node/) and [Python](https://multipaas.jf4.dev/python/).

**Status:** two apps use it online, each with its own copy: a client's app and CarePath's clinic service agent.

![A demo shop: a customer asks for a refund, a person approves it, and the order is refunded](docs/media/pr/service-v1/demo-shop.gif)

## The dashboard

**Live demo, with made-up data:** [jf4.dev/multipaas-demo](https://jf4.dev/multipaas-demo). It needs a sign-in, which Joe gives out.

[![The overview: what waits for a person, how much was done and confirmed, and what it costs](docs/media/dashboard.png)](docs/dashboard.md)

Each copy of the service can serve one: is it doing its job, what needs a person, what does it cost, and what changed. With roles, a record of who did
what, and a way to pause agents. People can come in [with their company account](docs/company-sign-in.md), through OpenID Connect or SAML. It's off unless it's switched on ([how](docs/dashboard.md)).

## The help assistant

A support copilot that any app can add: a small robot that answers from the app's own documentation with links to its sources, and a desk where a person edits drafted replies. [How it works](docs/help.md)

![The robot answers a question with its sources, and says when the documentation doesn't cover one](docs/media/pr/help-assistant/robot.gif)

## Try it

Needs Python 3.11 and Node 22.

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
PYTHON=.venv/bin/python examples/shop/run.sh
```

Then open http://127.0.0.1:3200. It uses a mock model, so it costs nothing. The orders are made up.

## Tests

```bash
.venv/bin/python -m pytest -q -n 4 --dist worksteal tests   # About a minute. Without -n and --dist: one after the other
```

They run twice: with runs kept in memory, and in Postgres if it's installed. The engine that they test is in
`packages/python` ([its own tests](packages/python/README.md#tests)).

## More

- [The docs website](https://jf4.dev/multipaas-docs), made from these files: [how](docs/site.md)
- [Tests and deploys](docs/releasing.md): what runs when, and what to run yourself before a merge
- [Using it from an app](docs/api.md)
- [The dashboard](docs/dashboard.md): sign-in, roles, pausing agents
- [Metrics](docs/metrics.md), and [evaluations](docs/evaluations.md)
- [Design](docs/design.md)
- [The clients' files](docs/clients.md): add, change, undo, switch off
- [How a client makes a node their own](docs/customizing.md)
- [As a package, for Python and Node](docs/packages.md)
- [Issues](https://github.com/joeflack4/MultiPaaS/issues). For Joe: the [board](https://jf4.dev/multipaas-board), and the [private board](https://jf4.dev/multipaas-private-board) for security and accounts
- [Trial: Pydantic AI for the agent loop](trials/pydantic_ai_loop/README.md)

## Licence

[GPL-3.0](LICENSE), version 3 only. Copyright (c) 2026 Joe Flack. The versions published here before 30 December 2026 were under MIT, and stay so for whoever has them.
