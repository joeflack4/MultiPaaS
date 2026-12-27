# Company sign-in and access reviews

People open their [dashboard](dashboard.md) with their company account, through OpenID Connect or SAML. The company's own groups decide who is viewer, operator or owner. Each quarter
an owner confirms or removes everybody who may get in. **Both are off unless they are switched on, for each client by itself.** Passwords keep working.

**Video, 3 minutes:** [jf4.dev/company-sign-in-video](https://jf4.dev/company-sign-in-video). Both ways in, a role that changes with a group, and an access review.

```mermaid
sequenceDiagram
    participant B as Person's browser
    participant D as Dashboard (one client's copy)
    participant C as The company's sign-in (Okta, Entra ID, Keycloak, ...)
    B->>D: Sign in with Northwind
    D->>B: To the company, with a one-time state, nonce and PKCE (OIDC) or a request id (SAML)
    B->>C: Password, second factor: the company's own rules
    C->>B: Back to the dashboard, with a code (OIDC) or a signed assertion (SAML)
    B->>D: Code or assertion, and the cookie of this one attempt
    D->>C: OIDC only: the code for an ID token, and the public keys
    D->>D: Checks signature, issuer, audience, time, state, replay. Groups give the role
    D->>B: The dashboard's own session, for 4 hours at most
```

![Vic signs in with a company account as viewer. The company's IT moves Vic to another group, and the next sign-in makes Vic an operator](media/pr/company-sign-in/groups-decide-the-role.gif)

**Try it on this computer** with a made-up company: [examples/company](../examples/company/README.md). The [demo dashboard](https://jf4.dev/multipaas-demo) uses the same one online. After a quiet spell it takes about 20 seconds to wake up.

## Switch it on

1. Make `company.json`, such as [this one](../examples/company/company.json), and set `AGENTS_DASHBOARD_COMPANY_FILE` to its path. In a [client's file](clients.md) that is `dashboard.company`.
2. Give the company's IT the addresses below, with the dashboard's own address in front.
3. For OpenID Connect, the client secret is the secret `AGENTS_DASHBOARD_OIDC_SECRET`. It's never in the file.

```json
{
  "company": "Northwind",
  "groups": { "viewer": ["dash-viewers"], "operator": ["dash-operators"], "owner": ["dash-owners"] },
  "password": "everybody",
  "hours": 4,
  "oidc": { "issuer": "https://login.example/realms/northwind", "client_id": "multipaas" },
  "saml": { "entity_id": "https://login.example/realms/northwind", "sso_url": "https://login.example/realms/northwind/protocol/saml", "certificates": ["MIIC..."] }
}
```

| Field | Is |
|---|---|
| `company` | The name on the button |
| `groups` | For each role, the names (or ids) of the company's groups that give it. A group can give one role only |
| `password` | `everybody`, or `owners`: then only owners can still use a password |
| `hours` | 1 to 12. A sign-in ends after so long, and the company is asked again |
| `oidc` | `issuer`, `client_id`, and if wanted `groups_claim` (`groups`), `scopes` (`["profile", "email"]`), `seconds` (10) |
| `saml` | `entity_id`, `sso_url`, `certificates` (one or more), and if wanted `groups_attribute` (`groups`), `email_attribute` (`email`) |

`oidc`, `saml`, or both. With both, one person who uses each is two people here.

| For the company's IT | Address |
|---|---|
| OIDC redirect URI | `/dashboard/company/oidc` |
| SAML ACS (reply) URL, by POST | `/dashboard/company/saml` |
| SAML entity id (audience), and our metadata | `/dashboard/company/saml/metadata` |

- **SAML needs** a signed assertion (RSA with SHA-256 or better), a NameID that stays the same for a person (`persistent`, or an employee id: not an email address, which can move to somebody else), and the groups as an attribute.
- **Google** sends no groups through OpenID Connect, and has one issuer for every account in the world. So `accounts.google.com` is refused. Google Workspace works through SAML, where it can send groups.
- **Microsoft Entra ID** sends the ids of groups, not names. It needs the tenant's own issuer (`https://login.microsoftonline.com/TENANT-ID/v2.0`): `common` is refused. Assign groups to the app, because beyond 200 (OIDC) or 150 (SAML)
  Entra sends none, and then nobody gets in.

## Who gets in, and as what

- **The groups decide the role at each sign-in.** With several, the highest counts. Nobody can change it in the dashboard. A changed role counts at once, also for sign-ins that are open elsewhere.
- **No group that is named: no way in.** Also not for somebody who was in before: their open sign-ins end when they try. The record says so.
- **Reading text** comes with a new role as for [everybody](dashboard.md#roles), and an owner can change it for each person.
- **Somebody who left the company** can't sign in any more. A sign-in that was open lasts until its `hours` are over at most. To end it at once, an owner switches them off under People.
  An owner's "off" holds, whatever the company says.
- **A changed `company.json`** (groups, issuer, certificates) ends all sign-ins that came through the company.
- **The second factor** is the company's. The dashboard's own is for passwords.
- **Signing out** ends the dashboard's sign-in, not the company's. The next one in that browser window asks the company to check the person again (`prompt=login`, `ForceAuthn`).
- **Signing in starts here.** An answer that nobody asked for, such as from a tile on the company's own page, is refused. Point the tile at the dashboard's address.

## Nobody gets locked out

- **There is always an owner with a password.** The last one can't be removed, demoted or lose the password in the dashboard, and owners from the company don't count for this. So if the company's
  sign-in breaks, that owner gets in. Keep that password in a safe place, with a [second factor](dashboard.md#a-second-factor).
- If that is lost too, `python -m agent_service.dashboard.people invite NAME` makes a new link, on a computer that reaches the database.
- **An owner from the company can add an owner with a password,** as any owner can. That one stays after the first has left the company. The record and the quarterly review show them.
- **To switch it off,** take the setting away. Sign-ins through the company end, and passwords go on as before.

## Going back to an older image

An image from before company sign-in doesn't know its rules: sign-ins that are open would last up to 12 hours there, whatever `hours` says. So end them first, on a computer that reaches the database:

```bash
psql "$AGENTS_DATABASE_URL" -c "DELETE FROM dash_sessions WHERE name LIKE 'company:%'"
```

Nobody can sign in through the company there. Don't make invitations for people whose names begin with `company:`.

## New keys and certificates

- **OIDC:** nothing to do. A key that isn't known is looked up at once (at most once a minute), and keys that were taken away stop counting within 10 minutes.
- **OIDC client secret:** add the new one at the company, a new version of the secret here, deploy, then remove the old one there.
- **SAML:** put the new certificate next to the old one in `certificates` and deploy, then switch at the company, then take the old one out. People shows owners when one ends within 30 days. Its end date alone doesn't stop anybody.

## What is checked

Libraries: [Authlib](https://docs.authlib.org) for OpenID Connect, [python3-saml](https://github.com/SAML-Toolkits/python3-saml) with xmlsec for SAML. On top of what they check:

| | OpenID Connect | SAML |
|---|---|---|
| **Signature** | Against the issuer's published keys. Only RSA, PSS, EC and Ed25519 algorithms | Against the certificates in the file, never one in the message. The assertion itself has to be signed, with SHA-256 or better |
| **From whom** | `iss` is the issuer in the file, and so is the one that its configuration page names | Issuer of the response and of the assertion |
| **For whom** | `aud` and `azp` | An audience is required, and is this dashboard. `Destination` and `Recipient` are exactly our address |
| **When** | `exp`, `nbf`, `iat` | `NotBefore`, `NotOnOrAfter`, both required |
| **Asked by us, once** | `state` and `nonce`, with PKCE (S256). Each attempt is in the database, tied to one browser by a cookie, for 10 minutes and one use | The same, with `InResponseTo` required in both places. The assertion's id is also used up |
| **Tampering** | | No DTD or entities, no comments, exactly one assertion, every id once, one reference per signature, which points to the assertion that is read. Usual transforms only, checked before the library carries them out. Few elements and prefixes, so that a stranger can't keep the service busy |

- **One client's company can't open another's dashboard.** Each client has its own service, database, file and secret. A token or assertion made for one names it as the audience, and another refuses it, also if both use the same provider.
- **Errors shown to the person** are our own words. What the company's side sent goes neither to the page nor to the log. The log has the kind of error.
- **The record** has each sign-in with how it came, each role that changed, and each person who was refused.

## Access reviews

![An owner removes one person and keeps the others, a second owner confirms the first and finishes the review, and all of it is on the record](media/pr/company-sign-in/access-review.gif)

Set `AGENTS_DASHBOARD_REVIEWS=quarterly` (`dashboard.reviews` in a client's file). It works with and without company sign-in.

- **When a quarter begins,** a review opens with everybody who can sign in on that day. It's due after 14 days. Owners see it on each page until it's done, in red when it's late.
- **For each person** an owner sees role, right to read text, where they come from, their groups and last sign-in, and chooses **keep** or **remove**. Removing switches them off and ends their sign-ins at once.
- **Someone else confirms you,** if there is another owner. A single owner can confirm themselves, and the record says so. Nobody removes themselves, and the last owner with a password can't be removed.
- **If a role or the right to read text changes** after somebody was confirmed, they need to be confirmed again. So does somebody who was removed and then switched on under People, and an owner
  who confirmed themselves once there is another one.
- **With both OpenID Connect and SAML, one person can be two owners here,** and could confirm the one as the other. Use one of them if that matters. The record shows both.
- **Finishing it** needs an answer for each person. Then it can't be changed any more. Each answer, and the end, is in the record, which can't be changed unseen.
- **Not finished when the next quarter begins:** it's closed as not finished, and the record says so.
