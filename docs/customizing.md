# How a client makes a node their own

**Status: proposed.** Waits for Joe's final approval ([private issue 9](https://github.com/joeflack4/MultiPaaS-private/issues/9)). Levels 1 to 3 and 5 work today. Level 3 is new, and off unless a client uses it.

## The idea

**Every client runs the same MultiPaaS image. What is special about a client is added on top, or stays in their own app.** The client's repo has one small folder for its node ([template](../template/node/)). Nobody edits a copy of MultiPaaS. So one fix reaches every client by changing one line, the version.

## Five levels, from the least to the most

Take the first one that does the job.

| | What the client changes | Where it is | Good for |
|---|---|---|---|
| 1 | **Settings:** model, limits, [how long runs are kept](api.md#deleting-runs), what the dashboard shows | [The client's file](clients.md), or its own deployment | Every client |
| 2 | **Agents and tools:** instructions, tools, what needs a person | `agents.json` on the node. The tools' code is in the client's app, in any language | Nearly everything. **VizPilot is the example** |
| 3 | **Own rules:** code that makes the use of a tool stricter | `extension.py` on the node | "Never over $500", "this company always needs a person" |
| 4 | **A helper beside the node:** a second container in the same service | The client's image, reached at `127.0.0.1` | Tools that need another language or heavy libraries, when the app can't hold them. Not tried yet |
| 5 | **The engine inside their own Python app** | `multipaas[engine]` ([packages](packages.md)) | A client with developers who wants everything in one program |

**Not a level: a fork or a branch.** Each fix has to be merged and tested there too. MultiPaaS Control and the monthly package sync can't look after it.

## Where does a client's own library go?

**In the app, behind a tool.** The node decides whether a tool may be used. The app knows how to do it.

VizPilot's chart library, `vizkit`, is the model case. It knows charts and nothing about agents, so the same code runs in the server, in the browser and in tests. The node has none of it: `agents.json` lists tools such as `change_chart`, and the node calls the app with a signed pass.

- **Is `vizkit` an MCP server?** No, it's an ordinary library. MCP is a way to offer tools to other agents. One could be put in front of `vizkit` in a thin layer, if agents outside VizPilot should make charts. Inside, the signed tool call does more: it carries the company, the user and the run.
- **npm, pip or its own repo?** First a package inside the app's repo, with its own `package.json` and a clear edge. `vizkit` is one now, and VizPilot's CI checks that edge, and that `agents.json` is up to date. It moves to its own repo and to npm when a second app needs it. Moving early costs a release for each small change, and brings nothing.
- **A git submodule?** No. People forget to update it, and it pins a commit without saying which version works.
- **When would a library belong on the node?** If a tool can't be reached over the network fast enough, or has to work while the app is down. Nobody needs that today. Then use level 4 or 5.

## Level 3: own rules

```python
# extension.py
from multipaas import Refused
from multipaas.engine import ASK

def no_large_refunds(tool, arguments, context):
    if tool == "refund_order" and arguments["amount"] > 500:
        raise Refused("Refunds over $500 are made by hand")

EXTENSION = {"rules": [no_large_refunds]}
```

- A rule returns nothing to let the use pass, returns `ASK` to have a person decide, or raises `Refused`.
- **It can only make things stricter.** It can't switch on what `agents.json` switches off, skip an approval or raise a limit. An error or a slow answer counts as a no.
- **The node doesn't start if the file is wrong,** so rules never go missing in silence.
- Each run keeps which build it had, and a change in the file makes a new build. So the metrics can be split where the rules changed.
- **Not yet:** evaluations run without these rules ([#53](https://github.com/joeflack4/MultiPaaS/issues/53)).

**The file runs with everything that the node can reach, its keys included.** "Only stricter" is what a rule's answer can do. It doesn't hold back code that means harm. So for a client whose node we host, their file is reviewed like our own code, comes through a pull request, and is never uploaded in a form.

## How a client's version ships

1. Copy `template/node` into the client's repo as `agents/`. [Keep a copy](#keep-a-copy-of-the-pinned-version) of the MultiPaaS version it uses, and pin that copy by its digest.
2. In CI, build it and run `python -m agent_service.check` in the image. It needs no keys, and lists the agents, tools and rules.
3. Run the client's [evaluations](evaluations.md) against it.
4. Merge. The client's workflow builds the image and deploys it.
5. **To update,** keep a copy of the new version, pin it, and do steps 2 to 4 again.

CarePath, VizPilot and a client's app already do it this way, except for step 2.

### Keep a copy of the pinned version

**The registry deletes images after a day,** except the newest two of each name. MultiPaaS publishes one at each deploy ([started by hand](releasing.md)), so a pinned `multipaas:COMMIT` is soon gone, and the client's next build fails with "manifest unknown". A node that is already running isn't affected.

So copy the version to a name that only this client uses, on the day it's published:

```bash
R=us-central1-docker.pkg.dev/PROJECT/cloud-run-source-deploy
docker pull --platform linux/amd64 $R/multipaas:COMMIT
docker tag $R/multipaas:COMMIT $R/APP-agents-base:multipaas-COMMIT
docker push $R/APP-agents-base:multipaas-COMMIT
```

The last line prints the digest for the `Dockerfile`. Under that name the newest two stay: the version in use and the one before it. Push nothing else there.

If the version is already gone, take a newer one, or copy the client's own node image that was built on it. A rule in the registry that keeps pinned versions would make this step unnecessary ([private issue 10](https://github.com/joeflack4/MultiPaaS-private/issues/10)).

## Thought about, and left out

- **A plug-in system** with a registry, versions and many hooks. Nobody needs it, and each hook is a promise that later versions have to keep. A new hook is added when two clients need the same one.
- **Tools as code on the node.** They would run beside the keys, and work only in Python. Tools in the app do the same, in any language, with the app's own checks.
- **MCP servers as tools,** offered by somebody else. Useful once a client asks for one. It needs its own design: who is trusted, how the company gets there, and what needs a person.
- **Code uploaded through MultiPaaS Control.** Too dangerous for what it saves.
