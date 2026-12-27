"""Access reviews: each quarter an owner keeps or removes everybody who can sign in (docs/company-sign-in.md#access-reviews).

The service sleeps between requests, so nothing happens by the clock: a quarter's review is opened when an owner first asks for it.
"""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from agent_service.dashboard import roles
from agent_service.dashboard.people import FROM_APP, FROM_COMPANY, People, Person, Wrong

DUE = timedelta(days=14)
# No foreign key to dash_people: what was decided about somebody stays, also when they are gone
SCHEMA = """
CREATE TABLE IF NOT EXISTS dash_reviews (
    quarter text PRIMARY KEY,              -- Such as 2027-Q1
    opened_at timestamptz NOT NULL, due_at timestamptz NOT NULL, done_at timestamptz, done_by text,
    missed boolean NOT NULL DEFAULT false);  -- The next quarter began before it was finished
CREATE TABLE IF NOT EXISTS dash_review_people (
    review text NOT NULL REFERENCES dash_reviews (quarter) ON DELETE CASCADE, name text NOT NULL,
    role text NOT NULL, see_text boolean NOT NULL, shown text, source text NOT NULL,  -- As it was when the review opened
    answer text CHECK (answer IN ('keep', 'remove')), answered_role text, answered_see_text boolean, by text, at timestamptz,
    own boolean NOT NULL DEFAULT false,     -- The only owner confirmed themselves
    PRIMARY KEY (review, name));
"""
# Who still needs an answer, of the review $1. Somebody switched off or deleted needs none. A "keep" holds only for what was seen then, a "remove" only
# until somebody switches them on again, and confirming oneself only while there is no other owner
UNANSWERED = ("SELECT count(*) FROM dash_review_people r JOIN dash_people p ON p.name = r.name AND p.active WHERE r.review = $1 AND (r.answer IS NULL "
              "OR (r.answer = 'keep' AND (r.answered_role, r.answered_see_text) IS DISTINCT FROM (p.role, p.see_text)) "
              "OR r.answer = 'remove' OR (r.own AND EXISTS (SELECT 1 FROM dash_people o WHERE o.role = 'owner' AND o.active AND o.name <> r.name "
              "AND (o.password IS NOT NULL OR starts_with(o.name, 'company:')))))")


async def _now() -> datetime:
    return datetime.now(timezone.utc)


def quarter_of(at: datetime) -> str:
    return f"{at.year}-Q{(at.month - 1) // 3 + 1}"


def _began(at: datetime) -> datetime:
    return datetime(at.year, (at.month - 1) // 3 * 3 + 1, 1, tzinfo=timezone.utc)


async def _company(connection: Any) -> Dict[str, Any]:
    """Who came through the company's sign-in, by name. Empty where there was never such a sign-in."""
    if await connection.fetchval("SELECT to_regclass('dash_company') IS NULL"):
        return {}
    return {row["name"]: row for row in await connection.fetch("SELECT name, shown, groups FROM dash_company WHERE name IS NOT NULL")}


async def _another_owner(connection: Any, name: str) -> bool:
    """Is there an owner besides this one who can get in, with a password or through the company?"""
    return await connection.fetchval("SELECT EXISTS (SELECT 1 FROM dash_people WHERE role = $1 AND active AND name <> $2 "
                                     "AND (password IS NOT NULL OR starts_with(name, $3)))", roles.OWNER, name, FROM_COMPANY)


def _iso(at: Optional[datetime]) -> Optional[str]:
    return at.isoformat() if at else None


class Reviews:
    def __init__(self, people: People, on: bool, today: Callable[[], Awaitable[datetime]] = _now) -> None:
        """`today` says what time it is, so that a test or a demo can move on to another quarter. Nothing that is asked of the service sets it."""
        self._people, self.on, self.today = people, on, today

    async def open(self) -> None:
        async with self._people._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241007)")
            await connection.execute(SCHEMA)

    async def _open(self) -> datetime:
        """Opens this quarter's review, if it isn't there yet. Returns the time that it was looked at with."""
        today = await self.today()
        quarter, pool = quarter_of(today), self._people._pool
        if await pool.fetchval("SELECT 1 FROM dash_reviews WHERE quarter = $1", quarter):
            return today
        async with pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241007)")  # Two copies don't both open it
            if await connection.fetchval("SELECT 1 FROM dash_reviews WHERE quarter = $1", quarter):
                return today
            for row in await connection.fetch("UPDATE dash_reviews SET missed = true WHERE done_at IS NULL AND NOT missed AND quarter < $1 RETURNING quarter", quarter):
                await self._people._note(connection, "service", "review.missed", row["quarter"], quarter=row["quarter"])
            await connection.execute("INSERT INTO dash_reviews (quarter, opened_at, due_at) VALUES ($1, $2, $3)", quarter, today, max(_began(today), today) + DUE)
            company = await _company(connection)
            found = await connection.fetch("SELECT name, role, see_text FROM dash_people WHERE active ORDER BY name")
            await connection.executemany(
                "INSERT INTO dash_review_people (review, name, role, see_text, shown, source) VALUES ($1, $2, $3, $4, $5, $6)",
                [(quarter, one["name"], one["role"], one["see_text"], company[one["name"]]["shown"] if one["name"] in company else None,
                  "company" if one["name"] in company or one["name"].startswith(FROM_COMPANY) else "app" if one["name"].startswith(FROM_APP) else "password")
                 for one in found])
            await self._people._note(connection, "service", "review.open", quarter, quarter=quarter, people=len(found))
        return today

    async def brief(self) -> Optional[Dict[str, Any]]:
        """What an owner is reminded of on each page, or None when there is nothing left to do."""
        if not self.on:
            return None
        today = await self._open()
        row = await self._people._pool.fetchrow("SELECT quarter, due_at, done_at FROM dash_reviews WHERE quarter = $1", quarter_of(today))
        if row["done_at"]:
            return None
        return {"quarter": row["quarter"], "due_at": _iso(row["due_at"]), "overdue": today > row["due_at"],
                "left": await self._people._pool.fetchval(UNANSWERED, row["quarter"])}

    async def state(self, asker: str) -> Dict[str, Any]:
        """This quarter's review and the earlier ones, for the owner `asker`."""
        today = await self._open()
        current, past = None, []
        # One picture of it all, so that the counts fit the list
        async with self._people._pool.acquire() as connection, connection.transaction(isolation="repeatable_read", readonly=True):
            company = await _company(connection)
            present = {row["name"]: row for row in await connection.fetch("SELECT name, role, see_text, active, password IS NOT NULL AS password, last_at FROM dash_people")}
            alone = not await _another_owner(connection, asker)
            password_owners = {name for name, one in present.items() if one["role"] == roles.OWNER and one["active"] and one["password"] and ":" not in name}
            answered: Dict[str, List[Any]] = {}
            for row in await connection.fetch("SELECT * FROM dash_review_people ORDER BY name"):
                answered.setdefault(row["review"], []).append(row)
            for review in await connection.fetch("SELECT * FROM dash_reviews ORDER BY quarter DESC"):
                running = review["quarter"] == quarter_of(today) and not review["done_at"] and not review["missed"]
                people = []
                for row in answered.get(review["quarter"], []):
                    now, known = present.get(row["name"]), company.get(row["name"])
                    one = {"name": row["name"], "shown": row["shown"], "source": row["source"], "answer": row["answer"], "by": row["by"], "at": _iso(row["at"]),
                           "own": row["own"], "role": row["answered_role"] or row["role"],
                           "see_text": row["see_text"] if row["answered_see_text"] is None else row["answered_see_text"]}
                    if running:  # A finished one shows what was decided, and doesn't change with the people any more
                        active = bool(now and now["active"])
                        stale = active and (row["answer"] == "remove" or (row["answer"] == "keep" and (
                            (row["answered_role"], row["answered_see_text"]) != (now["role"], now["see_text"])
                            or (row["own"] and await _another_owner(connection, row["name"])))))
                        one.update(active=active, stale=stale, groups=list(known["groups"] or []) if known else None,
                                   last_at=_iso(now["last_at"]) if now else None, answered_role=row["answered_role"], answered_see_text=row["answered_see_text"],
                                   may_confirm=active and (row["name"] != asker or alone),
                                   may_remove=active and row["name"] != asker and password_owners != {row["name"]})
                        if now:
                            one.update(role=now["role"], see_text=now["see_text"])
                    people.append(one)
                found = {"quarter": review["quarter"], "opened_at": _iso(review["opened_at"]), "due_at": _iso(review["due_at"]), "done_at": _iso(review["done_at"]),
                         "done_by": review["done_by"], "missed": review["missed"], "people": people}
                if review["quarter"] != quarter_of(today):
                    past.append(found)
                    continue
                left = await connection.fetchval(UNANSWERED, review["quarter"]) if running else 0
                current = {**found, "left": left, "overdue": running and today > review["due_at"]}
        return {"today": _iso(today), "current": current, "past": past}

    async def _current(self, connection: Any, quarter: str, by: str) -> datetime:
        """Inside a transaction that has its locks: this review can still be changed, by this person. Returns the time."""
        today = await self.today()
        if quarter != quarter_of(today) or not await connection.fetchval(
                "SELECT 1 FROM dash_reviews WHERE quarter = $1 AND done_at IS NULL AND NOT missed", quarter):
            raise Wrong("This review can't be changed any more. Reload the page")
        if not await connection.fetchval("SELECT 1 FROM dash_people WHERE name = $1 AND role = $2 AND active", by, roles.OWNER):
            raise Wrong("Only an owner can do this")
        return today

    async def _locks(self, connection: Any, *names: str) -> None:
        """People first, as everywhere (People._lock), so that nobody's role changes while it's looked at. Then one answer at a time."""
        await self._people._lock(connection, *names)
        await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
        await connection.execute("SELECT pg_advisory_xact_lock(7241007)")

    async def answer(self, quarter: str, name: str, keep: bool, by: str) -> None:
        """Keep somebody, or remove them: then they are switched off and their sign-ins end, in one transaction with the record."""
        async with self._people._pool.acquire() as connection, connection.transaction():
            await self._locks(connection, name, by)
            today = await self._current(connection, quarter, by)
            row = await connection.fetchrow("SELECT answer FROM dash_review_people WHERE review = $1 AND name = $2", quarter, name)
            if not row:
                raise Wrong("This person isn't in this review")
            person = await connection.fetchrow("SELECT role, see_text, active, password IS NOT NULL AS password FROM dash_people WHERE name = $1", name)
            if not person or not person["active"]:
                raise Wrong("This person is switched off already, and needs no answer")
            own = name == by
            if own and not keep:
                raise Wrong("Nobody can remove themselves. Ask another owner")
            if own and await _another_owner(connection, by):
                raise Wrong("Another owner has to confirm you")
            if not keep:
                await connection.execute("UPDATE dash_people SET active = false WHERE name = $1", name)
                if person["role"] == roles.OWNER and person["password"] and ":" not in name:
                    await self._people._owner_stays(connection)
                await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)
            await connection.execute("UPDATE dash_review_people SET answer = $3, answered_role = $4, answered_see_text = $5, by = $6, at = $7, own = $8 "
                                     "WHERE review = $1 AND name = $2", quarter, name, "keep" if keep else "remove", person["role"], person["see_text"], by, today, own)
            await self._people._note(connection, by, "review.keep" if keep else "review.remove", name, quarter=quarter, role=person["role"],
                                     see_text=person["see_text"], **({"own": True} if own else {}))

    async def finish(self, quarter: str, by: str) -> None:
        """Once everybody has an answer. After that nothing changes."""
        async with self._people._pool.acquire() as connection, connection.transaction():
            names = [row["name"] for row in await connection.fetch("SELECT name FROM dash_review_people WHERE review = $1", quarter)]
            await self._locks(connection, by, *names)
            today = await self._current(connection, quarter, by)
            if left := await connection.fetchval(UNANSWERED, quarter):
                raise Wrong(f"{left} {'person still needs' if left == 1 else 'people still need'} an answer")
            counts = await connection.fetchrow(
                "SELECT count(*) FILTER (WHERE r.answer = 'keep' AND p.active) AS kept, count(*) FILTER (WHERE r.answer = 'remove') AS removed "
                "FROM dash_review_people r LEFT JOIN dash_people p ON p.name = r.name WHERE r.review = $1", quarter)
            await connection.execute("UPDATE dash_reviews SET done_at = $2, done_by = $3 WHERE quarter = $1", quarter, today, by)
            await self._people._note(connection, by, "review.done", quarter, quarter=quarter, kept=counts["kept"], removed=counts["removed"])


class _Finish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quarter: str = Field(pattern=r"^\d{4}-Q[1-4]$")


class _Answer(_Finish):
    name: str = Field(min_length=1, max_length=40, pattern=r"^[^\x00]+$")  # In the body: addresses are logged
    keep: StrictBool


def review_routes(app: FastAPI, may: Callable[[str], Any], reviews: Callable[[], Optional[Reviews]]) -> None:
    """The dashboard's requests for reviews. Only for those who manage people."""
    Owner = Annotated[Person, may(roles.PEOPLE)]

    def on() -> Reviews:
        found = reviews()
        if not found or not found.on:
            raise HTTPException(404, "There are no access reviews here")
        return found

    @app.get("/api/reviews")
    async def shown(me: Owner) -> Dict[str, Any]:
        return await on().state(me["name"])

    @app.post("/api/reviews/answer")
    async def answer(body: _Answer, me: Owner) -> Dict[str, Any]:
        await on().answer(body.quarter, body.name, body.keep, me["name"])
        return await on().state(me["name"])

    @app.post("/api/reviews/finish")
    async def finish(body: _Finish, me: Owner) -> Dict[str, Any]:
        await on().finish(body.quarter, me["name"])
        return await on().state(me["name"])
