# MultiPaaS

One codebase for chatbots and agents in client apps. Each client gets a separate copy, with its own database and keys.

An app asks its agent service to do something. The service calls the model, applies the rules, waits for a person where needed, limits the cost and keeps the history. The app keeps its users, its data and its screens.

**Status:** two apps use it online, each with its own copy: a client's app and CarePath's clinic service agent.

![A demo shop: a customer asks for a refund, a person approves it, and the order is refunded](docs/media/pr/service-v1/demo-shop.gif)

## Try it

Needs Python 3.11 and Node 22.

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
PYTHON=.venv/bin/python examples/shop/run.sh
```

Then open http://127.0.0.1:3200. It uses a mock model, so it costs nothing. The orders are made up.

## Tests

```bash
.venv/bin/python -m pytest -q tests
```

They run twice: with runs kept in memory, and in Postgres if it's installed. The engine that they test is in
`packages/python` ([its own tests](packages/python/README.md#tests)).

## More

- [Using it from an app](docs/api.md)
- [The dashboard](docs/dashboard.md): sign-in, roles, pausing agents
- [Metrics](docs/metrics.md), and [evaluations](docs/evaluations.md)
- [Design](docs/design.md)
- [As a package, for Python and Node](docs/packages.md)
- [Issues](https://github.com/users/joeflack4/projects/23)
- [Trial: Pydantic AI for the agent loop](trials/pydantic_ai_loop/README.md)
