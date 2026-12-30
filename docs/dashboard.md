# The dashboard

Pages for people, served by each copy of the service itself: is it healthy, is it doing its job, what needs a person, what does it cost, and what
changed. One address and one database for each client. **Off unless it's switched on.**

## Switch it on

1. The copy needs a database (`AGENTS_DATABASE_URL`).
2. Set `AGENTS_DASHBOARD_URL` to the service's own address, such as `https://agents.example.com`. Browsers may only change something from there.
3. Make a link for the first owner, a person at the client, on a computer that can reach the database:

   ```bash
   AGENTS_DATABASE_URL=... AGENTS_DASHBOARD_URL=... python -m agent_service.dashboard.people add NAME --role owner
   ```

4. Send them the link. It works once, for two days, and with it they choose their password. **Don't open it yourself:** then only they know it. If it
   ran out, `invite NAME` makes a new one.
5. The owner adds the others in the dashboard. Each gets such a link.

**We have no account of our own in a client's dashboard.** An owner may read what people wrote, and we look at that only through
[MultiPaaS Control](control.md), if the client allows it. If we need an account for a while, add it as `viewer` or `operator` with `--no-text`: it can't read text
or approve, and the client sees it on the record. `invite` also works for an owner who forgot the password. It ends the old one, and is on the record too.
A [second factor](#a-second-factor) stays.

`AGENTS_DASHBOARD_NOTE` shows a line on top of every page, such as "Demo with made-up data".

**For a copy that is online already:**
- **Use a newer image,** and set the address above. Without the address, a newer image changes nothing that people or apps can see.
- **The database only gets new tables and columns,** and two new indexes. A test goes from the version before to this one and back, on the same database, with a
  run that waits for approval.
- **Runs from before are counted too,** without what wasn't recorded then, such as the time of each step.
- **To go back:** use the older image. It ignores the new tables, and **also any pause or stricter tool set in the dashboard**. Undo it by hand first, or stop the app.
  An image from before the [second factor](#a-second-factor) also **asks for the password alone**.
- **To switch it off:** remove the address.

## Roles

| | Viewer | Operator | Owner |
|---|---|---|---|
| Numbers, how runs went, switches, evaluations | yes | yes | yes |
| Rate a run, stop a run | | yes | yes |
| Approve or refuse | | if they may read text | if they may read text |
| Pause agents, make a tool stricter, and undo what they set themselves | | yes | yes |
| See who did what | | yes | yes |
| Undo what somebody else set | | | yes |
| People, roles, and the connection to MultiPaaS Control | | | yes |

- **Reading text is a right of its own:** messages, answers, and what tools got and gave. At first viewers don't have it, and operators and owners do.
  An owner can change it for each person. Without it, nobody approves either, since they couldn't see what they approve.
- **The server checks each request.** What the page hides is only for convenience. A changed role counts at once.
- **Nobody can make a tool looser than the agents file.**
- **An owner is both super user and admin.** With one client in each copy, two roles would mean the same. There is always at least one owner.

**A run whose text is deleted** ([when](api.md#deleting-runs)) says so, with its status, times, cost and numbers. It has no steps, can't be rated and isn't listed to be rated.
Earlier ratings stay as right or wrong, without who gave them or why.

## Sign in with a company account

People can come in with their company account, through OpenID Connect or SAML, and the company's groups decide their role. Owners can review who has access each quarter.
**Both are off unless they're switched on.** [How it works](company-sign-in.md)

## A second factor

Besides the password, a 6-digit code from an authenticator app (TOTP, [RFC 6238](https://www.rfc-editor.org/rfc/rfc6238): SHA-1, 30 seconds, one step
of difference between the clocks allowed). **Off unless there is a key:** without one nobody can set it up.

| Setting | Value |
|---|---|
| `AGENTS_DASHBOARD_FACTOR_KEY` | 32 bytes as base64url. A secret. It encrypts what the apps and the service share. Make one with `openssl rand -base64 32 \| tr '+/' '-_' \| tr -d '='` |
| `AGENTS_DASHBOARD_FACTOR` | `optional` (if nothing is said): anybody with a password may set one up. `required`: owners and everybody who may read text have to. Without the key the service refuses to start |

**Setting it up** (menu, then Second factor): the password, then a key to type into the app, or a link that opens the app on the same device, then a first
code. There is no QR code. Then come **10 recovery codes**, shown once, for when the phone isn't there. Each works once, and only their hashes are kept.

**Signing in** is then the name and password, and on the next page the code. In between, the browser holds a cookie for 5 minutes that opens nothing.

- **With `required`, until it's set up** a person can do nothing but set it up: no data, no change, no new password. That holds at once, also for open
  sign-ins, when the setting changes or somebody gets a role or the right to read text.
- **A code works once.** After typing one, the next one may take half a minute to come.
- **Codes have the same limits as passwords,** counted apart: 5 wrong ones, and that name waits 15 minutes at that address. So a stranger's wrong
  passwords don't hold up somebody who is at the code. Recovery codes have no limit from everywhere together, only at each address: they can't be
  guessed, and whoever has the password could otherwise keep the person out of them.
- **A wrong code means that somebody has the password.** The record says so (once in 15 minutes at most), and at their next sign-in the person is told once how
  many there were. Those typed in that same code step aren't told: a typo is no alarm.
- **Codes from the app stop working** after 30 wrong ones in a row, or 100 within 30 days, which signing in doesn't start over. The record says that too. A
  recovery code still works, and a new password starts the counts over.
- **10 wrong codes end a setup.** It starts again with the password.
- **Changing it** (new recovery codes, removing it) needs the password and a code or recovery code. For a new phone, remove it and set it up again.
- **A new invitation keeps it.** Whoever uses the link chooses a password, and is then asked for the code.
- **Setting it up ends the person's other sign-ins,** and so does removing it.
- **People from the [client's own app](#from-the-clients-own-app) aren't asked.** The app has checked them. They are other people than those with a password,
  even with the same user id, so this is no way around anybody's code. It does mean that whoever may get in from the app gets in without one.
- **MultiPaaS Control** has its own keys, and no sign-in here. Nothing changes for it.

**A lost phone and no recovery codes:** an owner removes the person's factor under People, with their own password and code, and **makes a new invitation in
the same step** (ticked already). Their sign-ins and their password end, and they set up the new phone after choosing a new one. Without the new invitation,
whoever knows the old password, such as a thief of the phone, could sign in first and set up their own. If the last owner lost everything, on a computer
that reaches the database:

```bash
AGENTS_DATABASE_URL=... AGENTS_DASHBOARD_URL=... python -m agent_service.dashboard.people remove-factor NAME
```

It shows the new link. With `--keep-password` it only removes the factor.

**An owner can become somebody else this way:** remove their factor, make the invitation and use it. Nothing prevents it, since owners manage
who gets in. It can't be done unseen: the record names the owner on both lines, and the person's password stops working. Look at the record if that happens
to you.

**The key:**

- **Keep it** where the other secrets are, and apart from copies of the database.
- **If it changes or is taken away,** saved factors can't be opened: codes from apps are refused with "the service has a problem", and count against
  nobody. **Nobody who has a factor gets in with the password alone.** The service says in its log how many people that is. Set the old key again. If it's
  gone, recovery codes still work (also without any key: sign in, remove the factor, and set it up again once there is a key), an owner can remove the
  others, and the command above removes the owner's.
- **To switch the whole thing off,** remove each person's factor, then the key. Removing the key alone switches nothing off.
- **After a [restore](security-check.md#after-a-restore),** factors and recovery codes are as they were when the copy was made.
- **Going back to an older image** ([above](#switch-it-on)) drops the check: it asks everybody for the password alone, and open code steps end. So first
  make new invitations for owners and whoever may read text if a password of theirs may be known. The factors are kept, and count again with this version.

## What the client sees

**We choose which parts of cost, tokens and models the client sees,** in MultiPaaS Control or with a setting. Nobody at the client can, owners
included. What is hidden never leaves the server, and the page has no empty place for it.

| Part | What it is |
|---|---|
| `cost_total` | Cost in total and by day |
| `cost_run` | Cost of each run, and for each confirmed result |
| `cost_parts` | Cost by agent, build and model |
| `tokens` | Tokens |
| `limit` | The cost limit, and how much is used |
| `cost_evals` | Cost of evaluations |
| `models` | Names of models, and the table that compares them |

- **At first the client sees only `models`.** `AGENTS_DASHBOARD_SHOWS` changes that: `all`, `none`, or some of the ids with commas between them.
- **A choice in Control counts before the setting, at once,** and stays when the client switches the connection off.
- **The record says that something was changed,** when and by whom. It doesn't say what is hidden.
- **Numbers can be added up.** Who sees the cost of each run can work out totals, and who sees it by agent can too. Hide all three to hide cost. If only the
  limit shows, the client gets the used share in steps of 5 %, without amounts.
- **Two ways around it:** the app's own API still gives cost, tokens and the model of each run to the client's developers. And a client who runs the
  service themselves can change anything.
- **A new part** is one entry in [view.py](../agent_service/dashboard/view.py).

## From the client's own app

People can go from the client's app to the dashboard without a second sign-in. **Off unless `AGENTS_DASHBOARD_FROM_APP` is `viewer` or `operator`,** the
most that the app may give. It never gives `owner`.

1. Somebody clicks "Agents" in the app. The app's server checks that they may, and asks for a link:

   ```bash
   curl -X POST https://agents.example.com/v1/dashboard-links -H "Authorization: Bearer $APP_KEY" -H "Content-Type: application/json" \
     -d '{"user_id": "u17", "role": "viewer"}'
   ```

2. It sends their browser to the `url` in the answer, at once. The link works one time, for a minute.

- **Only for the client's own staff.** The dashboard shows the runs of all companies that the app serves, not only the person's own.
- **The app says the role, each time.** A new role counts at once, and brings its own right to read text: operators have it, viewers don't. An owner can change that right until
  the next new role, and can switch the person off.
- **They show up as `app:...`** under People and on the record. Without a password, they can come in only from the app.
- **Taking the right away in the app** doesn't end an open sign-in. That lasts 12 hours at most. An owner can end it at once, and so does switching this
  setting off.

## Reviews needed

**The bell** at the top right of every page shows how many runs wait for somebody's decision, and opens them. It's kept current while the page is in use.

- **To decide:** what an agent asks for, with the evidence. Whoever may approve does it here.
- **To rate:** finished runs that somebody should look at. They aren't urgent, so the bell doesn't count them.
- An [access review](company-sign-in.md) is something else: there an owner confirms who may get in.

## Let visitors look around

**Only for a demo with made-up data. Off unless `AGENTS_DASHBOARD_VISITORS` is `viewer`.** Then the dashboard opens at once for everybody, with "Sign in" at the
top right. [Our demo](https://jf4.dev/multipaas-demo) works this way.

- **A visitor is a viewer without text:** numbers, how runs went, agents and their switches, evaluations. No messages or answers, no names of people, no record.
- **The service refuses everything else,** whatever the page shows: a visitor may make only the few requests named in `visitors.py`, and none that changes something.
  A request that is added later is closed to them until it's named there.
- **At most 120 requests a minute** from one address, and 600 from all visitors together. People who are signed in aren't held up by that. Each copy of the service counts for itself.
- **Nothing is kept about visitors,** and they get no cookie.
- **A client's file has no such setting,** and a copy that is connected to MultiPaaS Control doesn't start with it.

## Pausing and stricter tools

- **Paused:** working runs stop before their next step. New runs are made, and end at once as `stopped` with the reason "Paused by a person", so an
  app needs no new code. Runs that wait for a decision keep waiting, and can be decided when the agent runs again.
- **A tool set to `ask` or `off`** counts for the next step of every run, also for one that waits for approval.
- It takes up to 2 seconds to reach a second instance of the service.

## How it's protected

- **Passwords** have 12 characters or more, and are kept only as scrypt hashes. After 5 wrong ones, that name has to wait 15 minutes at that address. After 50 from anywhere, it waits everywhere.
- **A [second factor](#a-second-factor)** can be asked for, or demanded.
- **Every request** is checked for a sign-in in one place, so that a new one can't be forgotten. Only a demo can [let visitors look](#let-visitors-look-around).
- **A sign-in** ends after an hour without use, and after 12 hours anyway. Only its hash is in the database.
- **The cookie** can't be read by scripts, and isn't sent from other sites. Each change also needs the right origin and a header that other sites can't send.
- **The app's key never opens the dashboard,** and no dashboard page or answer holds a key.
- **The record of who did what** is written before each action, or together with it. If it can't be written, the action doesn't happen. The database refuses to change or
  delete a line, and each line holds a hash of the one before, so a change made with the database's own password shows. It can't show that the
  last lines were cut off.
- **[Company sign-in](company-sign-in.md)** through OpenID Connect or SAML can be switched on, with roles from the company's groups.
- **Not there yet:** passkeys.

## Try it

`AGENTS_DATABASE_URL=... DEMO_PASSWORD=... demo/run.sh` starts a copy with a made-up shop and three weeks of made-up runs. Anybody may look around in it. To change something, sign in as
`operator` or `owner`. There is also `viewer`.

## Change how it looks

The dashboard is styled with [Tailwind](https://tailwindcss.com). `scripts/build_css.py` makes `agent_service/dashboard/static/style.css` from `styles/dashboard.css` and from
the class names in the pages' scripts. It needs no Node: it downloads Tailwind's standalone program once, into `.tools/`, at the version and SHA-256 that the script names.
The finished file isn't committed. The image makes it in a build stage, and `demo/run.sh` and CI run the script themselves.
A copy that you start from the source any other way has no styles until you have run it.

```bash
python3 scripts/build_css.py --watch   # then reload the page after each change
```

| To change | Edit |
|---|---|
| How one thing looks | Its classes in `app.js`, `reviews.js` or `charts.js`. What several pages use, such as buttons, cards and tables, is at the top of `charts.js` |
| A colour, light or dark | `styles/dashboard.css`, the theme |
| Plain text elements, or the charts | `styles/dashboard.css` |

- **Write each class name out in full.** Tailwind reads the files as text, so `` `text-${tone}` `` gives no class at all.
- **No `style` attributes, `<style>` elements or anything from a CDN.** The Content Security Policy refuses them.
- **Tailwind's reset is left out,** so elements look as the browser draws them until a class says otherwise.
- The help widget, the help desk and the docs site have styles of their own, not from Tailwind.
