# Agent platform

*Working name.* One codebase for chatbots and agents in client apps. Each client gets a separate copy, with its own database and keys.

**Status:** design only. Nothing is built or online.

- [Design](docs/design.md)
- [An example client file](clients/example.json)

An app asks its agent service to do something. The service calls the model, applies the rules, waits for a person where needed, limits the cost and keeps the history. The app keeps its users, its data and its screens.
