# MultiPaaS Control

MultiPaaS Control is a separate service that looks after many copies of this one, each at its own client. It shows how the agents do, and it can
step in. This page is about one copy (a "node"). The exact messages are in [the protocol](control-protocol.md).

## Switching it on

It's off unless you set it up. It needs the dashboard (`AGENTS_DASHBOARD_URL` and a database).

| Setting | Value |
|---|---|
| `AGENTS_CONTROL_PUBLIC_KEYS` | `{"<kid>": "<base64url of 32 bytes>"}`: the public keys that Control signs with |
| `AGENTS_CONTROL_NODE` | This node's id, the same as in Control |
| `AGENTS_CONTROL_CONNECTION` | `off` (if nothing is said), `read` or `full`: what holds until an owner changes it in the dashboard |
| `AGENTS_CONTROL_URL` | Control's address, for events. Only with the next one |
| `AGENTS_CONTROL_EVENT_KEY` | `{"kid": "...", "key": "<base64url of the 32 private bytes>"}`: the node signs events with it. A secret |

Each node gets its own two key pairs. To change keys, list the old and the new public key for a while.

## What it may do

| Switch | Control can |
|---|---|
| `read` | See status, agents, limits, runs, numbers, changes and checks. No message text |
| `full` | Also stop a run, pause and resume agents, make a tool stricter, and choose [what the dashboard shows](dashboard.md#what-the-client-sees) of cost, tokens and models |
| `text` on | Also read the text of one run at a time, with a reason |
| `decisions` on (and `full`) | Also approve or refuse what waits for a person |

- **It can never** make a tool looser than the agents file says, raise a limit, or undo what your own people paused or switched.
- **It can't switch itself on**, or change these switches. There is no address for that.
- **Every change and every look at text** is on the dashboard's record, with the person's name and reason, before it happens.
- **Events** tell it that something happened (a run failed or waits, a limit is near, something was changed). They hold no message text.
  On Cloud Run the service nearly stands still between requests, so an event can wait until the next one comes.

## Switching it off

An owner sets the connection to **off** in the dashboard. It counts from the next request: every request is refused, and after one last message
that says so, nothing is sent. `text` and `decisions` can be switched off on their own. To remove the connection for good, take the settings away
and start the service again.
