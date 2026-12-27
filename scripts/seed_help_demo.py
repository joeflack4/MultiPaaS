"""Fills a help desk with made-up questions and drafts, each marked as made up, so that its pages have something to show.

    HELP_URL=https://... HELP_APP_KEY=... python scripts/seed_help_demo.py ORG evals/help/demo/NAME.json

The questions are made up, and so is what became of the drafts. The answers are the model's own. Running it again changes nothing.
With HELP_DATABASE_URL (the service's own database) the made-up rows are also spread over the last two weeks."""
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

org, path = sys.argv[1:3]
data = json.load(open(path, encoding="utf-8"))
api = httpx.Client(base_url=os.environ["HELP_URL"].rstrip("/") + "/v1/help", timeout=60,
                   headers={"Authorization": f"Bearer {os.environ['HELP_APP_KEY']}", "X-Org-Id": org})


def ask(at: int, kind: str, text: str) -> dict:
    user = f"demo-{at % 7}"
    body = {"request_id": "demo-" + hashlib.sha256(f"{kind}|{text}".encode()).hexdigest()[:24], "user_id": user, "question": text, "kind": kind, "demo": True}
    for _ in range(8):
        answer = api.post("/questions", params={"wait": 25}, json=body)
        if answer.status_code != 429:
            break
        time.sleep(10)  # So many in a minute, and no more
    answer.raise_for_status()
    return {**answer.json(), "user": user}


def question(one: tuple) -> str:
    at, (text, helpful) = one
    row = ask(at, "answer", text)
    if helpful is not None and row["status"] == "done":
        api.post(f"/questions/{row['id']}/rating", headers={"X-User-Id": row["user"]}, json={"helpful": helpful}).raise_for_status()
    return f"{row['outcome']}: {text}"


def draft(one: tuple) -> str:
    at, (text, decision, added) = one
    row = ask(at, "reply", text)
    if decision and row["status"] == "done" and row["reply_text"] and not row["decision"]:
        body = {"decision": decision, "by": "Demo"}
        if decision == "edited":
            body["text"] = row["reply_text"].replace("\n\nThe ", f"\n\n{added}\n\nThe ", 1)
        api.post(f"/questions/{row['id']}/decision", json=body).raise_for_status()
    return f"{row['outcome']}, {decision}: {text}"


def spread(url: str) -> None:
    import asyncio

    import asyncpg

    async def run() -> None:
        connection = await asyncpg.connect(url, statement_cache_size=0)
        try:
            print(await connection.execute(
                "UPDATE help_questions SET asked_at = now() - make_interval(hours => (('x' || substr(md5(request_id), 1, 6))::bit(24)::int % 320) + 2) "
                "WHERE org_id = $1 AND demo AND request_id LIKE 'demo-%'", org))
        finally:
            await connection.close()

    asyncio.run(run())


with ThreadPoolExecutor(3) as pool:
    for line in [*pool.map(question, enumerate(data["questions"])), *pool.map(draft, enumerate(data["drafts"]))]:
        print(line)
if os.environ.get("HELP_DATABASE_URL"):
    spread(os.environ["HELP_DATABASE_URL"])
