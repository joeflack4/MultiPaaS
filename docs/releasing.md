# Tests and deploys

Tests run on your own computer first, and merging and deploying are separate.

## Before a merge

**Nothing runs on a pull request.** Run what fits the change yourself, and say in the pull request what you ran:

| Changed | Run |
|---|---|
| The service, engine or tests | `python -m pytest -q -n 4 --dist worksteal tests` (about a minute) |
| `styles`, `scripts/build_css.py`, classes in `agent_service/dashboard/static` | `python3 scripts/build_css.py`, then look at the pages ([dashboard.md](dashboard.md#change-how-it-looks)) |
| `packages/python`, `contract` | `python -m pytest -q packages/python` and `(cd packages/python && mypy src example)` |
| `packages/node`, `contract` | `npm test` in `packages/node` |
| `Dockerfile`, `requirements.txt`, how it starts | `docker build -t multipaas . && scripts/try_image.sh multipaas && scripts/try_clients.sh multipaas` |

The service's tests skip those of the help assistant if Postgres has no pgvector. To run them all, start one first:

```bash
docker run -d --rm --name multipaas-tests -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:55432:5432 pgvector/pgvector:pg17
export TEST_DATABASE_URL=postgresql://postgres@localhost:55432/postgres REQUIRE_POSTGRES=1
```

## After a merge

| Workflow | Runs when a push to main changes | Deploys |
|---|---|---|
| `ci.yml` | Anything except docs, `trials` and `packages/node` | Nothing |
| `python-package.yml` | `packages/python`, `contract`, `requirements.txt` | Nothing |
| `node-package.yml` | `packages/node`, `contract` | Nothing |

Each can also be started by hand, for any branch: `gh workflow run ci.yml --ref BRANCH`. By hand, `python-package.yml` tests Python 3.13 too.
Do that before publishing the package.

## Deploying

**A merge deploys nothing.** `image.yml` publishes the image of main and deploys the demo, and is started by hand:

```bash
gh workflow run image.yml --ref main
```

- Ask Joe first. The one exception: an update that another app is known to be waiting for.
- It skips the tests if `ci.yml` already passed for that commit. So wait for that run to end first.
- An image exists only for the commits that were deployed this way. A client that needs a newer one needs a run of this first.
- Clients' own copies are deployed by `clients.yml`, also by hand ([clients](clients.md)).
