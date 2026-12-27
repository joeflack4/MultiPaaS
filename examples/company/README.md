# Northwind, a made-up company

The company that people sign in to a dashboard from, to try and test [company sign-in](../../docs/company-sign-in.md):
a [Keycloak](https://www.keycloak.org) with one realm, `northwind`, that speaks OpenID Connect and SAML. Nobody in it is real.

## Run it

Needs Docker and openssl.

```bash
examples/company/run.sh         # builds, makes secrets the first time, waits until it's ready
examples/company/run.sh stop
```

It's at `http://localhost:8180`, for a dashboard at `http://localhost:8080` (set `DASHBOARD_URL` for another). It writes
`.local/company.json` for the dashboard. The passwords and the OpenID Connect client secret are in `.local/secrets.env`, the signing key
in `.local/key.pem`. `.local/` is never committed. [`company.json`](company.json) here only shows the shape: its certificate belongs to no key.

## People and groups

| Person | Group | In the dashboard |
|---|---|---|
| `vic.viewer` | `dash-viewers` | viewer |
| `sam.saml` | `dash-viewers` | viewer |
| `opal.operator` | `dash-operators` | operator |
| `lee.leaver` | `dash-operators` | operator, and the one who leaves |
| `owen.owner` | `dash-owners` | owner |
| `wendy.warehouse` | `warehouse` | no way in |
| `ida.it` | none | the company's IT: moves and disables people |

Everybody has the same password, except `ida.it`, who signs in at `/admin/northwind/console/`. There is no administrator of
Keycloak itself, and its welcome page lets nobody make one from outside the container. For one, set
`KC_BOOTSTRAP_ADMIN_USERNAME` and `KC_BOOTSTRAP_ADMIN_PASSWORD` where `run.sh` runs.

## Check it

```bash
pip install httpx lxml
python examples/company/check.py
```

It signs in both ways, then does what `ida.it` would (a move between groups, a leaver) and puts it back. Other tests can
import `sign_in`, `move`, `disable` and `enable` from it.

## How it is reset

Everything is kept in memory. Each start is the company as [`realm.json`](realm.json) says, so whatever `ida.it` changed is gone:
run `run.sh` again, or `docker restart multipaas-northwind`. The signing certificate and each person's ids stay the same
(the OpenID Connect `sub` and the SAML NameID), so a dashboard still knows them.

## For Google Cloud Run

[demo/company.sh](../../demo/company.sh) puts it online. The image needs:

| Setting | Is |
|---|---|
| `KC_HOSTNAME` | Its own public address, `https://...` |
| `DASHBOARD_URL` | The dashboard's address |
| `NORTHWIND_PASSWORD`, `NORTHWIND_IT_PASSWORD`, `NORTHWIND_OIDC_SECRET` | From Secret Manager |
| `NORTHWIND_SIGNING_KEY`, `NORTHWIND_SIGNING_CERT` | The base64 between the BEGIN and END lines, on one line. From Secret Manager |

- **One instance at most** (min 0, max 1): a second one would not know the first one's sign-ins.
- **Health** is at `/health/ready` on the same port (`PORT`, 8080).
- **A cold start takes about 20 seconds** on one CPU. Give a dashboard that calls it that long (`oidc.seconds`), or wake it first.
- **Memory:** 512 MB is enough with Java set as in the [`Dockerfile`](Dockerfile): the peak was about 390 MB (arm64, one CPU). With only the heap
  capped it was 490 MB there, and too much on Cloud Run. It has to be the second generation environment (`gen2`): the first counts the files
  that Java has open as memory, and stopped it at 522 MB.
