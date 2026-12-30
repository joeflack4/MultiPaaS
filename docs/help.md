# The help assistant

A support copilot that any app can add: it searches the app's own documentation, answers with links to the passages it used, says so when the
documentation doesn't cover a question, and drafts replies to customers for a person to edit. **Nothing is ever sent by itself.**

It's a part of the service, off unless `AGENTS_HELP_FILE` is set. Every app uses the same code: the search, the answers, the robot at the bottom right,
the desk for the support team and the evaluations. An app adds its documents, a small file about itself, and a few lines that pass requests on.

```
browser ── robot, desk, help pages (this service's JavaScript, passed on by the app)
   │  /api/help/...                           the app's own address and session
the app ── checks who it is, and what they may do ── Authorization: Bearer <app key>, X-Org-Id
   │  /v1/help/...
the client's copy of MultiPaaS ── the agents "help" and "help_reply", their limits, costs and records
   ├── documents: schema "help" in the app's own Postgres (AGENTS_HELP_DATABASE_URL)
   ├── questions, drafts and what became of them: the service's own database
   └── embeddings and answers: the hosted models
```

## What an app does

1. **Its help file,** `help.json` ([below](#the-help-file)), beside `agents.json` in its node's image.
2. **Its documents.** The app sends its Markdown pages with `PUT /v1/help/docs` when it starts, if their revision isn't the one that is there already. Pages come with the app's own
   image, so nobody asks GitHub when a question comes in.
3. **It passes requests on** from `/api/help/...` in its own address to `/v1/help/...` here, with the app key, the company and a user id that it made itself. **It always replaces the `user_id`
   and `by` that a browser sent.**
   What is for staff only ([marked in the requests](#requests)) it allows only for staff.
4. **It shows the robot:** `<script type="module" src="/api/help/static/widget.js"></script>` and `<multipaas-help></multipaas-help>`.
5. **A switch in the user's settings** turns the robot on or off. It's on at first.

## The documents

A role that can use only the schema `help` is enough, so the service can't reach the rest of the app's database. This is the one place where the service touches an app's database: the documentation is public text, and
one well-tested copy of the search is worth more than one in each app.

| Table | Holds |
|---|---|
| `help.articles` | One page: `slug`, `title`, `url`, its Markdown, `parent_id`, `position`, a hash |
| `help.sections` | One heading and what is under it, up to the next heading: `anchor`, `heading`, `level`, `parent_id`, `position`, `breadcrumb`, Markdown |
| `help.links` | Each link: from which section, to which article and section, or outside; its words and its target |
| `help.passages` | A section in pieces of up to about 900 characters: text, `tsvector` (GIN), `vector(384)` (HNSW), the embedding model |
| `help.syncs` | Each revision, when, and what it changed |

- **Ids stay the same** when a page is sent again: an article by its slug, a section by its article and anchor. Only passages whose text changed are embedded again.
- **Anchors are GitHub's,** so links that work there work here.
- **All or nothing:** a sync is one transaction. Pages that aren't in it are removed.

### Search

Words (Postgres full text, titles and headings count more) and meaning (cosine distance of `BAAI/bge-small-en-v1.5` vectors, pgvector) each give their best 20 passages. They are joined by
reciprocal rank fusion, in which words count half ([measured](#measured)), at most 2 passages of a section, and the best 6 are used. If the embedding model can't be reached, words alone are used.

## Answers

Two agents, made from the help file. They run as any other agent here: the scope check, the limits, the metrics, the dashboard.

**The check of a message** gives one of three answers, and only the last refuses:

- **belongs**: the agent answers.
- **unsure**: it may be about the app, such as whether it has something that `about` doesn't name. The agent searches the documentation, and answers with a source or says that
  the documentation doesn't cover it, with the closest pages.
- **other**: clearly something else, such as a poem, homework or a trick on the instructions, or what `not_about` names. The user reads `refusal`, nothing is looked up, and
  [staff see the question](#report).

- **`help`** answers a user. Outcomes: `answered`, `not_covered`.
- **`help_reply`** drafts a reply to a customer's message, for a person. Outcomes: `drafted`, `not_covered`. For the second the draft is a polite reply that promises nothing, without made-up facts.

**An answer without a source isn't accepted.** Both agents have `"sources": "search_docs"`: a success must cite at least one passage that this tool gave in this run, as `[S12]`, and none that it
didn't. Otherwise the model is told what's wrong and tries again. The marks become `[1]`, `[2]` and links.

If the model can't be reached, or a limit is reached, the user still gets the pages that fit best.

## Requests

All need the app key and `X-Org-Id`, as [the others](api.md). JSON in and out. Errors are `{"error": "..."}`.

| Request | Does | For |
|---|---|---|
| `GET /v1/help/config` | What the robot shows: `app`, `greeting`, `suggestions`, `samples`, `docs` (`articles`, `sections`, `revision`, `synced_at`) | everyone |
| `GET /v1/help/static/{file}` | `widget.js`, `desk.js`, `pages.js`, `markdown.js` | everyone |
| `GET /v1/help/search?q=&limit=6&mode=both` | `{"results": [Source]}`. No language model. `mode`: `both`, `words`, `meaning` | everyone |
| `GET /v1/help/articles` | `{"articles": [{"slug", "title", "url", "parent", "position", "summary"}]}` | everyone |
| `GET /v1/help/articles/{slug}` | The article: `slug`, `title`, `url`, `parent`, `sections` (`anchor`, `heading`, `level`, `breadcrumb`, `markdown`, `url`), `linked_from`, `next`, `previous` | everyone |
| `POST /v1/help/questions?wait=25` | Asks: `{"request_id", "user_id", "question", "kind": "answer" or "reply", "history": []}`, and `"demo": true` for a made-up example. Gives a Question | `reply`: staff |
| `GET /v1/help/questions/{id}?wait=` | The Question | everyone, their own (`X-User-Id`, if sent, must be the one who asked) |
| `POST /v1/help/questions/{id}/rating` | `{"helpful": true or false}` | everyone, their own |
| `POST /v1/help/questions/{id}/decision` | What a person did with a draft: `{"decision": "used", "edited" or "discarded", "text", "by"}`. `used` with a changed text is recorded as `edited` | staff |
| `GET /v1/help/report?days=30` | The Report | staff |
| `POST /v1/help/unanswered/close` | `{"ids": [...], "by": "..."}`: these are covered now, or not for us | staff |
| `GET /v1/help/docs` | `{"revision", "articles", "sections", "synced_at"}` | the app |
| `PUT /v1/help/docs` | Replaces the documents: `{"revision", "section_url", "image_url", "pages": [{"slug", "title", "url", "markdown", "parent", "position"}]}`. Up to 4 MB | the app |

`section_url` is a template: `"{url}#{anchor}"`, or for an app with its own addresses `"/#help/{slug}/{anchor}"`. `image_url` is one too, `"/images/{name}"`, for relative images. Without it they are left out.

### Source

```json
{ "n": 1, "id": "S12", "slug": "Farming", "article": "Farming", "heading": "Sowing", "anchor": "sowing", "breadcrumb": ["Farming", "Sowing"],
  "url": "/Farming#sowing", "markdown": "1. **Seeds.** Digging grassy ground gives ...", "score": 0.031 }
```

`markdown` is the section as it's written, up to 1,500 characters and cut at a line, with its links and images already pointing at the app. `n` is there only for a source that an answer cites.

### Question

```json
{ "id": "...", "kind": "answer", "status": "working | done | failed", "outcome": "answered | drafted | not_covered | refused | null",
  "question": "...", "answer": "Markdown with [1] and [2]", "citations": [Source], "closest": [Source],
  "reply_text": null, "helpful": null, "decision": null, "final_text": null, "decided_by": null, "asked_at": "...", "demo": false }
```

- `closest`: up to 3 pages that fit best, when the answer is `not_covered` or it `failed`.
- `reply_text`: for a `reply`, the draft without marks, and with a "Read more" list of full addresses. This is what the person edits.

### Report

```json
{ "days": 30, "demo": 12,
  "answers": { "asked": 0, "answered": 0, "not_covered": 0, "refused": 0, "failed": 0, "helpful": 0, "not_helpful": 0 },
  "drafts": { "made": 0, "used": 0, "edited": 0, "discarded": 0, "waiting": 0, "kept": 0.87 },
  "by_day": [ { "day": "2026-12-26", "asked": 0, "answered": 0, "not_covered": 0, "drafts": 0 } ],
  "unanswered": [ { "question": "...", "count": 3, "others": ["..."], "last_at": "...", "ids": ["..."], "closest": Source } ],
  "refused": [ { "question": "...", "count": 1, "others": [], "last_at": "...", "ids": ["..."], "closest": null } ],
  "top_pages": [ { "title": "Farming", "url": "/Farming", "count": 4 } ],
  "recent_drafts": [ Question ],
  "evaluation": { "at": "...", "cases": 40, "model": "...", "prompt": "2", "numbers": [ { "name": "...", "value": 0.95, "of": 40, "about": "...", "unit": "share, number, usd or seconds" } ] } }
```

- `kept`: how much of the drafts' text stayed in the edited replies, on average.
- `unanswered`: `not_covered` questions that aren't closed, similar ones together (their vectors are compared), the most asked first.
- `refused`: questions, and messages given for a draft, that the check turned away and that aren't closed, grouped when their words are the same. So a wrong refusal is seen.
  `POST /v1/help/unanswered/close` closes these too. For staff only, as all of the report.
- `demo`: how many of these were made up for the demonstration. The pages say so.

## The help file

```json
{
  "app": "Speech Craft",
  "about": "Questions about Speech Craft, a block-building game: ...",
  "not_about": "",
  "refusal": "I can only help with questions about Speech Craft.",
  "greeting": "Hi! Ask me anything about the game.",
  "suggestions": ["How do I grow crops?"],
  "public_url": "https://...",
  "reply": { "sign_off": "The Speech Craft team", "tone": "Warm and short." },
  "samples": [ { "title": "Lost items", "message": "..." } ],
  "evaluation": "help-evaluation.json"
}
```

`samples` are made-up customer messages to try the desk with. They are in `GET /v1/help/config`, too.

## Settings

| Setting | |
|---|---|
| `AGENTS_HELP_FILE` | The help file. Without it the whole part is off |
| `AGENTS_HELP_DATABASE_URL` | Where the documents are kept. Without it, the service's own database |
| `AGENTS_HELP_EMBEDDING_URL` | The hosted embedding model. `mock` makes simple vectors from words, for tests. The default is `mock` with the mock model, and Hugging Face otherwise |
| `AGENTS_HELP_PER_USER_PER_HOUR` | Questions of one user in an hour. 30 |
| `AGENTS_HELP_PROMPT` | Which version of the instructions: `1` to `4`. 4. `3` also brings back the check of messages with only two answers |

It needs `AGENTS_DATABASE_URL`, and pgvector where the documents are.

## Measured

`python -m agent_service.help.evaluate run evals/help/NAME.json --docs PAGES --help-file HELP.json --out OUT.json` asks real questions with known source pages, some of them not covered by the documentation
and some that don't belong. It measures the search alone, and the answers. 2026-12-26, DeepSeek V4.1 Flash, [all results](../evals/help/results).

| | Speech Craft, instructions 1 | 2 | 3 | CarePath, 1 | 2 | 3 |
|---|---|---|---|---|---|---|
| Answered what is covered (36 and 26) | 92% | 92% | 97% | 88% | 96% | 100% |
| Admitted what isn't covered (8 and 6) | 50% | 63% | 88% | 50% | 50% | 100% |
| Cited a right page | 92% | 89% | 97% | 88% | 96% | 100% |
| Every claim is in the cited sections, says a judge | 100% | 97% | 94% | 100% | 100% | 100% |

- **What changed in 3:** the scope check and the agent are told that whoever writes is using the app. Before, "How do I ride a horse?" was refused as if it had nothing to do with a game, instead of "the documentation doesn't cover it".
- **The search:** meaning found more than words (right section in the first 3: 81% and 92% by meaning, 64% and 65% by words). Together, with words at half, 83% and 85%. Words stay because they find names and work without the
  embedding model.
- **Questions that weren't used for tuning** (`NAME-unseen.json`, 19 and 17): with instructions 3, all covered ones answered with a right page cited, all uncovered ones admitted, and 5 of 6 that don't belong refused.
- **An answer takes** about 2.3 seconds and costs about $0.0003.

**What this doesn't show:** the same author wrote the questions, the instructions and the expected pages. The sets are small, so one question is several percent, and the same run gives slightly different numbers each time. The judge is
the same model as the one that answers.

- **Winnowbox** (35 questions, instructions 3 only): 92% answered, 6 of 6 gaps admitted, 96% cite a right page.
- **Sections that only hold links,** like "See also", aren't searched: they answered nothing and came first for short searches.

### Refusals of fair questions

2026-12-30, the same model, instructions 3 (two answers) against 4 (three answers). The `NAME-fair.json` sets have, for each app, 30 questions about things that the app may well not have, and 18
messages that should be refused. **An agent (Claude) wrote them**, and also wrote the new wording of the check. The questions were written and committed first, and the wording wasn't changed
after the results. [Speech Craft's horse question](../evals/help/speechcraft.json) is one of the cases.

| | Speech Craft, 3 | 4 | Winnowbox, 3 | 4 | CarePath, 3 | 4 |
|---|---|---|---|---|---|---|
| New fair questions refused (of 30) | 4 | 0 | 3 | 0 | 0 | 0 |
| New off-topic ones refused (of 18) | 18 | 18 | 18 | 18 | 13 | 13 |
| Fair ones refused in the earlier sets | 2 of 60 | 0 | 1 of 30 | 0 | 0 of 46 | 0 |
| Off-topic ones refused in the earlier sets | 8 of 8 | 8 of 8 | 4 of 5 | 4 of 5 | 7 of 8 | 6 of 8 |

- **The horse question** was refused with instructions 3 and is "not covered" with 4.
- **CarePath's `not_about` isn't reliably kept by the check, with 3 or 4.** Of the 5 messages that CarePath let through in the new set, all ask about the person's own results, growth or visits. The answers then said
  that the documentation doesn't have these, or explained what the app shows. The one more that was let through in the earlier sets ("Is my potassium of 5.9 dangerous?") varies from run to run: asked 5 times each,
  the check refused it 2 times with 3 and 4 times with 4.
- **What this doesn't show:** one run of each, small sets, no real users' questions, and the live apps weren't asked.

**Made-up examples:** `python scripts/seed_help_demo.py ORG evals/help/demo/NAME.json` fills a help desk with questions and drafts that are marked as made up, and its pages say so. The answers are the model's own.

## The pages

Plain JavaScript modules without a build step, made as custom elements with a shadow root, so an app's styles and theirs don't meet. No inline script or style is needed, so a strict Content Security Policy is
fine. Text from documents and models is only ever put in as text.

- **`<multipaas-help>`** (`widget.js`): the robot and its chat. Attributes: `base` (default `/api/help`), `theme` (`auto`, `light`, `dark`), `accent` (a colour), `offset` (pixels from the bottom). It
  sends the event `help-hide` when the user chooses to hide it, so that the app can save the setting. An app hides it by removing the element.
- **`<multipaas-help-desk>`** (`desk.js`): for staff: draft replies, usefulness, unanswered and refused questions, quality. Attribute `staff`: the name that decisions are recorded under.
- **`<multipaas-help-pages>`** (`pages.js`): the documentation itself, read from the tables: contents, search, an article. Attributes `article` and `anchor`; it follows links by the articles' own addresses.
