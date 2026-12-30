# Security check before real client data

The part of [private issue 3](https://github.com/joeflack4/MultiPaaS-private/issues/3) that can be tested on one computer, with made-up data. What a person has to do for a real client is [at the end](#what-is-left-for-a-real-client).

## Run it again

```
python -m pytest -q -W ignore tests/test_isolation.py tests/test_passes.py tests/test_logs.py tests/test_backup.py tests/test_who_can.py tests/test_factor.py
python -m pytest -q -W ignore packages/python/tests/test_tools.py
npm test --prefix packages/node
```

It needs Postgres with its programs (`initdb`, `pg_dump`). If they aren't found, set `PG_BIN` to their folder. CI runs all of it.

## What is checked

| Check | How | Test |
|---|---|---|
| Nothing of client A opens anything at B | Two copies, each with its own keys and its own Postgres server with passwords. A's app key, tool pass, dashboard sign-in, invitation, password and link, Control pass, event key and database login are all tried at B | `test_isolation.py` |
| A tool pass can't be changed or used for something else | It's signed, and names the client, company, user, run, tool, a hash of the arguments and its end. Both packages refuse each wrong one in `contract/passes.json` | package tests |
| A pass goes to the app only | Each call gets a new one, and a redirect isn't followed | `test_passes.py` |
| No text or personal details in logs | The real service in its own process, every logger at DEBUG, with a mark in everything that goes in, on good and failing paths, and in wrong settings | `test_logs.py` |
| The dashboard's second factor | RFC 6238's own examples, each code once also at two copies at once, guessing, every route without the factor, sign-ins from before, another's removed, a changed key, and the version before on the same database | `test_factor.py` |
| A copy of the database can be restored | Made, restored into an empty database, counted, and the service is started on it | `test_backup.py` |
| Who can reach a deployed service | A command that only reads | `test_who_can.py` |

## Tool passes: a replay is possible

**A pass isn't used up.** For its 60 seconds, whoever holds one and can reach the app gets the same call accepted again, by both packages. The service itself accepts no tool pass anywhere.

What limits the damage:

- Only the same tool with the same arguments, for the same run and company, and only for a minute. Getting hold of one takes reading the traffic (https only) or the app's own side.
- **A change that was made isn't made again,** because `once` returns the first answer.
- **A read is answered again,** with the company's data. So is `evidence` and `check`.
- **A change that was refused can go through on a replay,** if what made the app refuse it has changed within the minute.
- **This rests on `once` lasting and being shared.** With `memory_once` after a restart, with two copies of an app that don't share it, or in an app that checks passes itself and keeps no keys, a replay makes the change again. Use `postgres_once`.

The `key` in a pass is what `once` goes by. Whoever holds the pass key can sign any pass for any company, so it's as strong a secret as the app's own database.

## Logs

- **Never logged:** messages, answers, history, what tools got and gave, evidence, reasons, user ids, company ids, people's names, keys, passwords, codes and recovery codes.
- **Logged on purpose:** a run's id (random, says nothing), tool names, status codes, the kind of an error and where it happened, and the addresses that the service calls (the app, the model, Control).
- **The server's own log of requests is off,** because it writes each address as it was sent. Cloud Run keeps its own: each request's address and the caller's IP, in the client's Google project.
- **At DEBUG,** which the service never turns on, the headers of each answer that it gets are written.
- **A mistake in the agents file** prints the wrong value. That file holds instructions, not client data.
- **The engine inside a Python app** writes to that app's logs, and follows its settings. The test covers the service.

## Our own copy of a database

Neon's terms make backups our job. This makes one outside Neon, and restores it:

```
BACKUP_DATABASE_URL=... python -m scripts.backup make ~/backups/CLIENT-DATE.dump
RESTORE_DATABASE_URL=... python -m scripts.backup restore ~/backups/CLIENT-DATE.dump
```

- **The address** comes from the environment only. Take it from where it's kept, such as `"$(security find-generic-password -s NAME -w)"` on a Mac, so that it isn't typed.
- **Use Neon's direct address,** not the pooled one, and `pg_dump` at least as new as the server.
- **Two files,** readable by their owner only: the copy (`pg_dump`'s own format) and `.json` beside it, with a checksum and row counts. Nothing is written over. The checksum finds damage, not a change made on purpose.
- **Restore** goes into an empty database only, all or nothing. Then it compares the counts, starts the service, repeats requests that are in the database, and checks the dashboard's record.

### Keeping it: for Joe to choose

A copy holds what people wrote, the dashboard's people with hashes of their passwords, and ids. None of these choices costs money, and none is set up. No schedule is set up either.

| Choice | Options | Suggested |
|---|---|---|
| Where | This Mac, an external disk, or a cloud folder | This Mac or a disk, with FileVault or an encrypted disk, in a folder of its own that only you can open. Not a folder that syncs or that Time Machine keeps longer |
| Encryption | The disk's, or also each file with `age` or `gpg` | Both, if a copy ever leaves the Mac. Then keep that key apart from the copies |
| How long | 7 to 35 days | 30 days, then delete both files |

**Deleted text stays in copies until they're deleted.** With [30 days for text](design.md#deleting-runs) and copies kept 30 days, it's all gone after about 60 days. That number is what clients are told, so deleting old copies is part of the job.

### After a restore

A restored database is as it was when the copy was made. Before the service uses it:

- **Requests made since then are unknown to it.** If the app sends one again, a new run starts, with a new key, so `once` doesn't stop the change from being made twice. Look in the app's records before anything is sent again.
- **Deletions that were asked for since then are undone.** Ask for them again. What is past its time goes when the service starts, if the settings are on.
- **People** who were removed, or whose role or password changed since then, are as before. So are pauses, switches and what MultiPaaS Control may do. Look at them.
- **Second factors** are as they were too. Recovery codes that were used since work again, and factors that were removed are back. **A factor that was set up
  after the copy is gone, so that person needs only the password** (with `required`, whoever types it first can set up their phone). Before anybody uses the
  service, make a new invitation for each such person: look under People for who has no factor and should have one, and compare with what you know from
  before the restore. Make new invitations too for whoever had removed a factor because a phone was stolen.
- **Approvals** decided since then wait again. The same decision gives the same key, so a lasting `once` returns the first answer.
- **Today's cost totals** go back.

## Who can reach a service

```
python -m scripts.who_can SERVICE --project PROJECT --region REGION
```

It lists who can call, deploy and act as it, who can read each secret, and who can change those rights, with what is inherited from the project and above. It warns about broad ones. It only reads, with your `gcloud` sign-in, and never a secret's value. It doesn't look at deny or organization policies, at who is in a group, at whether a condition holds, or at what a GitHub identity pool lets in.

Our demo services turn Cloud Run's own check of callers off on purpose ([setup](../demo/setup.sh)), so the service's keys are what protects them.

## What this doesn't prove

- **Nothing about Neon itself.** Local servers stand in for projects. Not tested: that Neon keeps projects apart, its pooler, and who at Neon can see what. **Whoever signs in to our Neon organization, or holds its API key, can open every project in it.** A project's address is reachable from anywhere, by whoever has the password.
- **Nothing about a client's cloud setup,** until `who_can` is run on it: separate service accounts, secrets and database addresses.
- **Set-up mistakes aren't caught.** Two copies given the same keys, or the same Control node id while Control signs for both with one key, would open each other.
- **Not a penetration test,** and not of the client's app, the model provider or the dashboard in a browser.
- **A new input or log line** is only covered if the log test sends it a mark.

## What is left for a real client

Open weaknesses and these steps are tracked on the [private board](https://jf4.dev/multipaas-private-board), which only Joe can open.

- A Google project of its own, with a spend cap, and `who_can` run on it.
- A [second factor](dashboard.md#a-second-factor) `required` in the dashboard.
- Neon's paid plan in an organization apart from the demos, with two-factor sign-in.
- A spending limit at the model provider.
- `AGENTS_KEEP_TEXT_DAYS` and `AGENTS_KEEP_FACTS_DAYS` switched on.
- The copy and restore above, tried once on that client's database, and a choice of where and how long.
- The client's agreement on which companies see its data, and a lawyer's look.
