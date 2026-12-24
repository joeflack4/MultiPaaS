# Keeping the packages in step with the service

The service moves first, and the packages follow. Never the other way round.

Last synced: 848b8260210225dff4dd595992c7cd05d281ebee (2026-12-23)

**The service** is `agent_service/`, the engine in `packages/python/src/multipaas/engine/`, `docs/api.md`, `docs/openapi.json` and `contract/`.

**What follows it:**

- `packages/node`: the client and the tools
- `packages/python`: the client and the tools, and the methods of `Engine` (`engine/local.py`). The rest of the engine is what the service itself runs on

Change the line above only when both packages have everything up to that commit, or an open issue says what is missing.
