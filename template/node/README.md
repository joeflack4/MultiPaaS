# A client's own node

Copy this folder into the app's repo, as `agents/`. It's all that makes a node this client's own. [What can be changed, and how](../../docs/customizing.md).

| File | What |
|---|---|
| `Dockerfile` | Which version of MultiPaaS, and what is added |
| `agents.json` | The agents: instructions, tools, limits on what they may do. Write it by hand or from code |
| `extension.py` | The client's own rules. Leave it out if there are none |

Check it in CI. This needs no keys:

```bash
docker build -t my-node agents && docker run --rm my-node python -m agent_service.check
```
