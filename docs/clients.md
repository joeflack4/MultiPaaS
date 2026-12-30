# The clients' files

One file for each client says whether it's on, which version it runs, and with what settings. `clients/<name>.json` holds them, and `clients/<name>/` holds its `agents.json`, and `extension.py` if it has [its own rules](customizing.md). A client's own repo can hold the same two instead ([below](#in-a-clients-own-repo)).

**Going online needs Joe's OK.** Nothing here runs by itself. What is still to do for clients' accounts and hosting is on the [private board](https://jf4.dev/multipaas-private-board), which only Joe can open.

## The file

```json
{
  "client": "acme",
  "enabled": true,
  "host": "cloudrun",
  "database": "neon",
  "version": "main",
  "tools_url": "https://app.acme.example/agents/tools",
  "model": { "name": "accounts/fireworks/models/some-model", "url": "https://api.fireworks.ai/inference/v1" },
  "limits": { "usd_per_day": 2, "keep_text_days": 30, "keep_facts_days": 365 },
  "secrets": {
    "APP_KEY": "acme-agents-app-key:1",
    "PASS_KEY": "acme-agents-pass-key:1",
    "DATABASE_URL": "acme-agents-database-url:1",
    "MODEL_API_KEY": "acme-agents-model-key:1"
  }
}
```

| Field | Is |
|---|---|
| `client` | 2 to 23 small letters, digits and dashes. The file's name, without the word `agents` |
| `enabled` | `true` or `false` ([switched off](#switch-a-client-off)) |
| `host` | `cloudrun`. `aws-eks` is refused: it isn't built |
| `database` | `neon`, with the secret `DATABASE_URL`, or `none` |
| `version` | `main`, a branch, a whole commit id, or `sha256:...` ([versions](#versions)) |
| `tools_url` | The app's address for tools |
| `project`, `region` | In Google Cloud, if this client's aren't the usual ones |
| `model` | `name`, and if wanted `url`, `backups` (more names at the same address), `seconds` |
| `dashboard` | `url` (without it there is none), `note`, `shows` (`all`, `none` or [parts](dashboard.md#what-the-client-sees)), `from_app`, `factor` (`optional` or `required`, [a second factor](dashboard.md#a-second-factor): with the secret `DASHBOARD_FACTOR_KEY`), `company` ([sign-in with the company's account](company-sign-in.md): a file in `clients/<name>/`, usually `company.json`. With OpenID Connect it needs the secret `DASHBOARD_OIDC_SECRET`), `reviews` (`off` or `quarterly`, [access reviews](company-sign-in.md#access-reviews)) |
| `control` | [MultiPaaS Control](control.md): `node`, `connection`, `url`. Its keys are secrets |
| `alerts` | `kind`: `chat`, `ntfy` or `json`. The [address](metrics.md#alerts-sent-to-you) is the secret `ALERT_URL` |
| `traces` | `endpoint`, `with_org`. Headers are the secret `OTEL_HEADERS` |
| `help` | The [help assistant](help.md): `file` (in `clients/<name>/`, usually `help.json`), and if wanted `per_user_per_hour`. The file and the evaluation that it names go into the image. It needs `database` `neon`; with it, `agents.json` may be `{"agents": {}}` |
| `limits` | The [limits](../packages/python/src/multipaas/engine/settings.py), by the same names, and how long [runs are kept](api.md#deleting-runs) |
| `secrets` | Names in Secret Manager with a version, never values: `APP_KEY`, `PASS_KEY`, and if used `DATABASE_URL`, `MODEL_API_KEY`, `DASHBOARD_FACTOR_KEY`, `DASHBOARD_OIDC_SECRET`, `ALERT_URL`, `ALERT_TOKEN`, `CONTROL_PUBLIC_KEYS`, `CONTROL_EVENT_KEY`, `OTEL_HEADERS`, `HELP_DATABASE_URL` (where the documents are; without it, in the service's database) |

Each setting becomes the service's `AGENTS_` variable of the same meaning. A check, also in CI, refuses:

```bash
python -m agent_service.clients check clients
```

- a field that isn't known, or a value of the wrong kind
- anything that looks like a key or a connection string, in any field. It isn't shown. The test is by shape, so it can miss one: still look at what you merge
- a secret whose name doesn't start with this client's name and `-agents-`. So a file can't name another client's secret, and the service's name comes from the client's
- settings that the service itself would refuse

## Add a client

1. Write `clients/<name>.json`, starting from [example.json](../clients/example.json), and `clients/<name>/agents.json` ([template](../template/node/)).
2. Set up [what it needs in Google Cloud](#what-a-client-needs-in-google-cloud), once.
3. Add its name to the repo variable `CLIENTS_DEPLOY`. The first name there is the one that's tried first.
4. Merge, then [deploy](#deploy).

## Deploy

The workflow [Clients](../.github/workflows/clients.yml) is started by hand, on `main` only, and does nothing unless `CLIENTS_DEPLOY` names somebody.

```bash
gh workflow run clients.yml                  # Shows what would run, client by client
gh workflow run clients.yml -f apply=true    # Does it
gh workflow run clients.yml -f apply=true -f only=acme    # Just some of CLIENTS_DEPLOY
```

- **One image for each version,** built once, tested by that version's own tests, and used for every client on it. Each client's image is that one with its files added.
- **Order:** clients that are off are closed. Then the first client that's on, and only if that works, the others, one at a time. The first failure stops the rest.
- **A client that's open** gets the new revision's traffic only after that revision answers on its own address, and refuses a caller without a key. If the check after the switch fails, the new revision **keeps the traffic**: set the version back.
- **A client that's closed** gets the new revision first, is then opened, and is closed again if a check fails. It doesn't open with its old revision.
- **Each apply deploys every client in the list,** or in `only`. So one on `main` moves to the newest.
- **Anything wrong with a client in the run** (its file, a branch that's gone) stops all deploys. Switching off still happens, and the run ends red. `only` leaves the others out.
- **A run that was begun before `main` moved deploys nothing,** also when it's started again. Start a new one. Switching off is the exception, so that closing a client is never held up: an old run that's started again can close a client that was on again since.
- **Runs that apply wait their turn.** At most 4 different versions in one run.
- **The plan shown is what runs:** the deploy takes the same script, and installs nothing.

A service on Cloud Run gets little processor time when no request is open. So an app keeps one open with [`?wait=`](api.md#the-app-asks) while a run goes on, and nobody pays for the processor to be always on.

## Change a client

Change its file, merge, and deploy.

**A secret's new value:** add a version in Secret Manager, put its number in the file, and deploy. With `:latest` instead of a number, a new value is picked up whenever an instance next starts, not at a deploy, and no version of a client says which it uses.

## Versions

| `version` | Runs |
|---|---|
| `main` | What `main` has when the workflow starts |
| a whole commit id | That commit, built and tested again |
| a branch | The branch as it is when the workflow starts. The last resort ([why](design.md#versions-and-branches)) |
| `sha256:...` | That image, from the client's own registry: `<name>-agents/base` |

The workflow itself always runs from `main`.

**Undo a bad release for one client:** set its `version` back to the commit or digest it had, merge, and deploy with `only`. The others stay as they are. A commit id is in the plan of each run. Each deploy also keeps a copy of the image that it built as `<name>-agents/base`, and the log of that step shows its `digest: sha256:...` where it's pushed. To go back at once, without a build, the owner can give the traffic to the revision before: `gcloud run services update-traffic <name>-agents --to-revisions REVISION=100`.

## Switch a client off

Set `"enabled": false`, merge, and deploy. Deploy with `only` set to its name. The workflow runs one command:

```bash
gcloud run services update <name>-agents --ingress internal
```

- **Closed:** Google turns away every request from the internet, before it reaches the service. Without requests, its instances stop.
- **Nothing is deleted or changed otherwise:** the service, its revisions, its database and its secrets stay. It needs no change of anybody's rights.
- **Not closed to:** callers inside the same Google project's network, or Google's own services there, such as a scheduler. They still need the app's key.
- **While it's off,** old text isn't [deleted](api.md#deleting-runs), as the service doesn't run. Neon and stored images still count.
- **On again:** `"enabled": true` and deploy, which opens it once the new revision is in place.

Deleting a file or a name in `CLIENTS_DEPLOY` closes nothing. Switch the client off first.

## What a client needs in Google Cloud

Made once by the owner of the accounts, as [demo/setup.sh](../demo/setup.sh) does for the demo. **The workflow makes none of it, and changes no rights.** `NAME` is the client's.

| What | Named | Rights |
|---|---|---|
| Registry (Artifact Registry, Docker) | `NAME-agents` | Its own, so that no client can change another's images. No policy that deletes images, or an undo by digest may find nothing |
| Account that the service runs as | `NAME-agents` | `secretmanager.secretAccessor` on each of its secrets, and nothing else |
| Account that deploys | `NAME-deploy` | `run.developer` on its service, `iam.serviceAccountUser` on the account above, `artifactregistry.writer` on its registry |
| Secrets | as in its file | |
| Cloud Run service | `NAME-agents` | Made with Google's "hello" image, the account above and `--no-invoker-iam-check`: the app calls it with its own key |
| Database | A Neon project of its own | |

The demo's deploy account isn't used. **All these deploy accounts trust one identity,** the workflow: separate accounts limit what a mistake in one client's script can reach, not what a changed workflow on `main` can. Then, once for all clients:

- A sign-in provider of its own in the `github` pool. Its condition: this repo's id, `refs/heads/main`, the event `workflow_dispatch`, and the workflow `.github/workflows/clients.yml@refs/heads/main`.
  Map the repo's id to `attribute.multipaas_clients_repository_id`: **not** the demo's attribute, or this workflow could act as the demo's deployer.
- On each `NAME-deploy`: `iam.workloadIdentityUser` for that attribute.
- Repo variables: `CLIENTS_WIF_PROVIDER` (the provider's full name), `GCP_PROJECT_ID`, `GCP_REGION`, and `CLIENTS_DEPLOY`.

## In a client's own repo

The same command is in the image. Keep `clients/<name>.json` and `clients/<name>/` there, [keep a copy](customizing.md#keep-a-copy-of-the-pinned-version) of the MultiPaaS image, and from the repo's root:

```bash
M=us-central1-docker.pkg.dev/PROJECT/NAME-agents/base:multipaas-COMMIT
tool() { docker run --rm -v "$PWD/clients:/app/clients:ro" $M python -m agent_service.clients "$@"; }
tool check clients
tool plan clients --project PROJECT --region us-central1 --image main=$M > plan.sh   # Read it
bash plan.sh                                                                         # Applies it
```

`version` then picks the image: `main` or a branch is what `--image` says for it, a commit id is `base:multipaas-COMMIT` in the client's registry, and a digest is that image there. Here you fill `base` yourself, by keeping the copy. `--only "a b"` takes some clients, in that order. `plan.sh` needs `docker`, `gcloud` and `curl`, signed in as the deploy account.

## Try it on one computer

Two made-up clients at once from [their files](../examples/clients), one switched off and on again. Needs Docker, and costs nothing.

```bash
docker build -t multipaas . && scripts/try_clients.sh multipaas
```
