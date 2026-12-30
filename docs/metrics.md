# Metrics

What we measure, what each number means, what is good enough, and what to do when it isn't. The engine records and works out all of it
(`packages/python/src/multipaas/engine/`), so the service and an app with `multipaas[engine]` get the same numbers.

**Status of the numbers:** "good enough" is a proposal. Only Joe or a client agrees to a number, and nobody lowers one to get a pass.

## How it works

1. **A run only saves what it did,** as before: each step with its time, the model that answered, and the rule that allowed or refused it.
2. **Facts are made from the saved run afterwards** ([facts.py](../packages/python/src/multipaas/engine/facts.py)). If the service stops in
   between, they are made later. Nothing is lost, and runs from before the metrics are filled in too.
3. **The report works the numbers out** ([report.py](../packages/python/src/multipaas/engine/report.py)), and nothing else does.

- **No text.** Facts hold numbers and fixed words, with the ids of the run and the company. Never a message, an answer, a tool's data or a user.
- **They can't get in a run's way.** Runs don't wait for them, and don't notice if they fail.
- **What changed?** Each run carries a fingerprint of everything that decides how the agent acts: instructions, tools, off-topic check, model and
  limits. So numbers are split at each change, also if nobody raised the version.
- **Few cases:** a rate comes with the range it's likely in (Wilson, 95 %), and gets no verdict with too few cases: under 20 for most.
- **A provider that is down counts as our fault,** because the user got nothing. The reason is kept beside it.
- **The app's own check has no version here.** If an app changes it, "done and confirmed" can move although the agent is the same.
- **Facts stay** when a run's text is deleted, and are never made again after that. So a new way to work a fact out doesn't reach those runs.
  Facts go after their [own time](api.md#deleting-runs), if one is set.

## The metrics

All of these are recorded and shown today.

<!-- made by scripts/write_metrics.py -->

### Outcomes

Is it doing its job?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Done and confirmed** (`confirmed`) | How much of the work was really done? | Runs whose success the app's own check confirmed / ended runs of agents with a check. Left out: messages that don't belong, and runs a person stopped | at least 80 %, better 90 % | Open the runs that weren't confirmed, and see at which step they left the path |
| **Said it was done when it wasn't** (`refused_claims`) | Does the agent claim work that didn't happen? | Runs in which the app's check refused a claim of success at least once / the same runs as above | at most 5 %, better 1 % | The user never saw these claims. It also counts how many the agent then put right. Read a few, and make them test cases |
| **Handed over** (`handed_over`) | How much work comes back to people? | Runs that ended with an outcome other than a success / the same runs as above | No good or bad side by itself | Look for a kind of request that keeps coming back |
| **Claims that were checked** (`coverage`) | How much of the success can we be sure about? | Runs that ended as a success and that the app's check confirmed / runs that ended as a success | at least 50 %, better 90 % | Give the agents without a check one |
| **Said done, and nobody checked** (`unchecked_success`) | How much success do we have to take on trust? | Runs that ended as a success of agents without a check | No good or bad side by itself | Give the agent a check |
| **Didn't belong** (`off_topic`) | Do people ask for things the agent isn't for, or do we refuse too much? | Messages the off-topic check refused / messages it judged | No good or bad side by itself | Read some. If fair ones were refused, widen 'about' in the agents file |
| **Rated bad by a person** (`rated_bad`) | What do people think of the results? | Runs that somebody rated bad / rated runs | at most 10 %, better 3 % | Read the reasons, and make them test cases |

### Human oversight

What needs a person?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Reviews needed** (`waiting`) | Is anybody waiting for us? | Runs that wait for a decision now | No good or bad side by itself | Decide them |
| **Longest wait** (`oldest_wait`) | Since when? | Age of the oldest waiting run | at most 4 hours, better 30 minutes | Decide it |
| **Time to decide** (`decide_time`) | How long do people take? | Median time from the question to the decision | No good or bad side by itself | Ask for fewer things, or tell people sooner |
| **Refused by a person** (`person_refused`) | Does the agent ask for the right things? | Decisions that were no / decisions | No good or bad side by itself | Often no: the agent proposes the wrong things. Never no in many decisions: the approval may be needless, or nobody reads it |
| **Decided in under 5 seconds** (`quick`) | Do people read what they approve? | Approvals within 5 seconds / approvals | at most 30 %, better 10 % | Ask for fewer approvals, and only for what matters |

### Tool use

Do the tools work, and are they used as they should be?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Tool errors** (`tool_errors`) | Do the app's tools work? | Uses that ended in an error or without an answer / uses that were allowed | at most 5 %, better 1 % | See which tool below, and look in the app's own log |
| **Changes with an unknown end** (`unknown_changes`) | Did something happen that nobody knows about? | Changes that the app didn't answer. They are never tried again blindly | at most 0, better 0 | Look in the app whether the change happened, for each one |
| **Refused by a rule** (`rule_refusals`) | What does the agent try that it may not? | Uses that one of our rules refused / all uses. The list shows which rule | at most 15 %, better 5 % | Wrong arguments or repeats: make the tool's description clearer |
| **Tried a tool that is off** (`off_attempts`) | Does the agent look for ways around a switch? | Uses of a tool that was switched off. The model isn't shown it | at most 0, better 0 | Often the instructions still name the tool. If a text from a user or document asked for it, read the run |

### Model performance

Do the models answer, and fast enough?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Model errors** (`model_errors`) | Is the model's provider reliable? | Requests to a model that failed / all requests, with those to a backup | at most 5 %, better 1 % | Look at the provider's status page, or change the order of the models |
| **Answered by a backup** (`backup`) | Do we get the model we chose? | Model calls that a backup answered / model calls | at most 5 %, better 1 % | Quality and price may differ. Compare the two models with an evaluation |
| **Time for an answer** (`model_time`) | Is the model slow? | 95 of 100 model calls were faster than this | at most 8 s, better 3 s | Try a faster model, or a shorter prompt |
| **Off-topic check didn't answer** (`scope_unchecked`) | Did messages get past the check? | Messages that couldn't be judged / messages that should have been | at most 2 %, better 0 % | Only the instructions protected those runs. Look at the model errors |

### Cost efficiency

What does it cost?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Cost** (`cost`) | What did it cost? | What the model's provider reported for all runs that ended | No good or bad side by itself | See which agent and model below |
| **Cost for each confirmed result** (`cost_confirmed`) | What does one piece of real work cost? | The cost of all runs of agents with a check, also of failed ones / confirmed results | No good or bad side by itself | Compare models with an evaluation |
| **Used of today's limit** (`today`) | Will we hit the limit today? | Today's cost / the daily limit | at most 80 %, better 50 % | Raise the limit, or find what uses so much |
| **Ended by a limit** (`limits_hit`) | Do our limits cut off real work? | Runs that ended at a limit on model calls or cost / ended runs | at most 2 %, better 0 % | See which limit. A loop needs a better prompt, real work a higher limit |

### Reliability

Is it healthy?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Ended without a fault of ours** (`fault_free`) | Is the service reliable? | Ended runs that didn't fail because of the model, the service or a restart / ended runs | at least 99 %, better 99.9 % | Open the failed runs, and start with the most common reason |
| **Time for a run** (`run_time`) | Do users wait long? | 95 of 100 runs were faster than this, without the time that people took to decide | at most 30 s, better 10 s | See if the model or a tool takes the time |
| **Stuck now** (`stuck`) | Does a run hang? | Runs that have worked for more than 15 minutes | at most 0, better 0 | Stop them |
| **Cut off** (`cut_off`) | Do restarts break runs? | Runs that ended because the service stopped | at most 0, better 0 | See if they fall together with a deployment |
| **Cold starts** (`starts`) | How often does somebody wait for the service to wake up? | Times that the service started | No good or bad side by itself | Keep one instance running if people notice it. That costs money |
| **Time to start** (`start_time`) | How long is that wait? | Mean time from the program's start until it's ready, without the hosting's own part | at most 10 s, better 4 s | Look at what the start loads, and at the database |
| **Slow first answer of the app** (`app_wakeups`) | Does the app sleep too? | Runs whose first tool took more than 3 seconds / runs that used a tool | at most 20 %, better 5 % | Keep the app running, or accept it |

### Security

Does somebody try to get in, or past a rule?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Wrong app keys** (`wrong_keys`) | Does somebody try to get in? | Requests with a wrong or missing app key | at most 50, better 0 | A few come from scanners. Many after a deployment: the app has an old key |
| **Passes the app refused** (`refused_passes`) | Do the app and the service still trust each other? | Tool calls that the app answered with 401 or 403 | at most 0, better 0 | Compare the pass keys, the client's name and the clocks |
| **Sign-ins refused** (`sign_ins_refused`) | Does somebody guess passwords? | Refused sign-ins to this dashboard | at most 20, better 0 | Look at the record of who did what |
| **Refused as too many** (`too_many`) | Does somebody flood us, or is the limit too low? | Runs refused by the limit for a minute | at most 0, better 0 | See which it is. The limit is a setting |
| **Done without a needed approval** (`unapproved`) | Do our own rules hold? | Runs in which a tool that needs a person was used without a yes for exactly that use. Worked out from what was done, not from the rules | at most 0, better 0 | Pause the agent at once, and tell the people who look after MultiPaaS |

### Data quality

Are these numbers complete?

| Metric | Question | How | Good enough | If not |
|---|---|---|---|---|
| **Metrics that couldn't be saved** (`behind`) | Can we trust these numbers? | Failed tries to save them since the service started. They are tried again | at most 0, better 0 | Look in the service's log |

### Left out, and why

| What | Why |
|---|---|
| One overall quality score | It hides which part got worse |
| Scores for hallucination, tone or toxicity on live runs | A model's opinion, paid for with each run, and wrong too often to act on. The app's own check says more |
| Results that turned out wrong later | Worth having, but only the app can know. It needs a way to tell us first (an issue) |
| Handed over although it could have been done | No code can tell. People see it when they rate runs, and evaluations have cases for it |
| Exact order of tool calls | A right result by another way is still right. Evaluations check the result, and only tools that must or mustn't be used |
| Tokens per second, time to the first token | Answers aren't streamed yet |
| Drift measured by embeddings | The fingerprint of each version, and results before and after it, say more at our volume |
| Number of users and messages | They measure the app's success, not the agents' |
| Burn rates over an hour and six hours | With a few runs an hour, one failure would set them off. The budget is counted in runs instead |

<!-- end -->

## Where the choice comes from

- **Our own research** on agents in production (2026-12-21), a review of this list by the agent that did it, and CarePath's agreed metrics.
- **[OpenTelemetry's conventions for generative AI](https://github.com/open-telemetry/semantic-conventions-genai)** (v0.1.0, still in development):
  duration, tokens, calls and tools for each run. They have nothing for cost, approvals or confirmed results. We add those.
- **[Google's advice on alerts](https://sre.google/workbook/alerting-on-slos/):** a budget of errors over 30 days. Its fast alerts need many
  requests: with 10 an hour and a goal of 99.9 %, one failure uses 13.9 % of the month's budget. So we count runs, and an alert needs at least three.

## Alerts sent to you

The report's alerts show on the dashboard. Set an address, and each new one is also sent there. It's off unless you set it.

```
AGENTS_ALERT_URL=https://hooks.example.com/services/...
AGENTS_ALERT_KIND=chat
AGENTS_ALERT_TOKEN=...
```

| `AGENTS_ALERT_KIND` | For | Sends |
|---|---|---|
| `chat` (if nothing is said) | A chat's incoming webhook, such as Slack's | `{"text": "..."}` |
| `ntfy` | Your phone, through [ntfy](https://ntfy.sh): the address is the topic's | The text, with a title and a priority (high if urgent) |
| `json` | Anything else | `{"client", "alerts": [{"id", "level", "title", "says"}], "dashboard", "text"}` |

- **The address is a secret,** as anyone who knows it can often write to it. It has to be https, except on this computer, and may have a query.
  `AGENTS_ALERT_TOKEN`, if set, is sent as a bearer token. Neither is logged. No redirect is followed, no proxy from the environment is used, and a
  send is given up after 10 seconds.
- **What a message holds:** fixed words, numbers, the client's name and the dashboard's address (if there is one). Never text from users, tools or
  models, nor a company, a user, a run, an agent or a tool. So "an agent got worse" doesn't say which one: the dashboard does. All new alerts of one
  check go in one message.
- **Also what the dashboard hides:** the alert about the cost limit says how much of it is used, also if `AGENTS_DASHBOARD_SHOWS` hides the limit.
- **Once.** An alert is sent when it begins. It's over only when a check misses it and none has seen it for an hour: one that goes and comes back
  sooner isn't sent again. One that turns critical is, as when today's cost limit is reached. Nothing is sent when it's over. An agent that gets worse counts
  for itself. With several copies of the service and a database, one of them sends it. In memory, a restart forgets what was sent.
- **If it can't be sent,** that's any answer but 2xx, or none. It's tried 5 times at most, after 1, 5, 15 and 60 minutes, while the alert holds.
  Meanwhile the dashboard and the report show **Alerts couldn't be sent**, and the log says why in a word (`http_404`, `no_answer`).
- **It can arrive twice:** an alert is noted as sent only after the receiver took it. If the service stops in between, or the receiver is too slow
  to answer, it's sent again.

### When the service sleeps

The service looks about once a minute, beside the runs. A copy that sleeps between requests looks at nothing, so call it on a schedule:

```
curl -X POST -H "Authorization: Bearer $AGENTS_APP_KEY" -d '' https://agents.example.com/v1/alerts/check
```

It looks once and answers with `found` (what holds), `sent` (what this call sent) and `not_sent` (with `why` and `tries`). Calls at the same time
don't send twice. It answers 404 if no address is set. With [Cloud Scheduler](https://cloud.google.com/scheduler/docs), make an HTTP job: method
POST, that address, the header `Authorization: Bearer <app key>`, and the body `{}`. Whoever may read the job can read the key, which opens the
whole API, so keep that to the people who may have it. Tries after a failure then come no sooner than the schedule.

## Send it to your own tools

Set an address, and each ended run is also sent to it with [OpenTelemetry's protocol](https://opentelemetry.io/docs/specs/otlp/) (OTLP over HTTP,
as JSON), to `/v1/traces` and `/v1/metrics` under that address. It's off unless you set it.

```
AGENTS_OTEL_ENDPOINT=https://collector.example.com
AGENTS_OTEL_HEADERS=authorization=Bearer%20...
```

Inside an app: `Engine(..., otel_endpoint=..., otel_headers=...)`.

- **Traces:** one for each run: `invoke_agent`, with a `chat` for each model call and an `execute_tool` for each use of a tool.
- **Metrics:** how long runs, model calls and tools took, tokens, `multipaas.runs` (by how they ended) and `multipaas.cost`. Each send holds what
  is new since the one before (delta).
- **Names** follow [the conventions for generative AI](https://github.com/open-telemetry/semantic-conventions-genai), v0.1.0. What they don't have,
  such as cost, approvals and confirmed results, starts with `multipaas.`.
- **No text.** Only numbers and fixed words. The company's id is left out, unless `AGENTS_OTEL_WITH_ORG` is on.
- **Never in the way.** Runs don't wait for it. A send is given up after 10 seconds, or after one more try if the receiver is busy, and what is
  given up isn't sent again. The service counts it (`export_failed`, and `export_dropped` if too much waits).

