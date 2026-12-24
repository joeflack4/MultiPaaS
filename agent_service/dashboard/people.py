"""People, their sign-ins, and the record of who did what. In the service's own Postgres.

    python -m agent_service.dashboard.people add NAME --role owner     # Asks for the password, or reads it from standard input
"""
import argparse
import asyncio
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

from agent_service.dashboard.roles import MAY, OWNER, TEXT_AT_FIRST

Person = Dict[str, Any]
NAME = re.compile(r"[a-z][a-z0-9_.-]{1,39}")
LEAST, MOST = 12, 200  # Characters of a password
IDLE, WHOLE = timedelta(hours=1), timedelta(hours=12)  # A sign-in ends after this long unused, and after this long anyway
INVITE = timedelta(days=2)
TRIES, TRIES_ADDRESS, WINDOW = 5, 30, timedelta(minutes=15)  # Wrong passwords for one name from one address, and from one address
TRIES_NAME = 50  # For one name from anywhere. High, so that a stranger can't easily lock somebody out
N, R, P = 2 ** 15, 8, 1  # scrypt: 32 MB and about 0.1 s for each try
_hashing = asyncio.Semaphore(2)  # So that many tries at once can't use up the memory

SCHEMA = """
CREATE TABLE IF NOT EXISTS dash_people (
    name text PRIMARY KEY, password text, role text NOT NULL, see_text boolean NOT NULL, active boolean NOT NULL DEFAULT true,
    invite text, invite_until timestamptz, made_at timestamptz NOT NULL DEFAULT now(), last_at timestamptz);
CREATE TABLE IF NOT EXISTS dash_sessions (
    id text PRIMARY KEY, name text NOT NULL REFERENCES dash_people (name) ON DELETE CASCADE,
    made_at timestamptz NOT NULL DEFAULT now(), seen_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS dash_tries (name text NOT NULL, address text NOT NULL, at timestamptz NOT NULL DEFAULT now());
ALTER TABLE dash_tries ADD COLUMN IF NOT EXISTS id uuid NOT NULL DEFAULT gen_random_uuid();
CREATE INDEX IF NOT EXISTS dash_tries_at ON dash_tries (at);
CREATE TABLE IF NOT EXISTS dash_settings (name text PRIMARY KEY, value jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS dash_record (
    n bigint PRIMARY KEY, at text NOT NULL, who text NOT NULL, action text NOT NULL, target text NOT NULL, detail jsonb NOT NULL,
    before text NOT NULL, hash text NOT NULL);
CREATE OR REPLACE FUNCTION dash_record_stays() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'The record of who did what is never changed'; END $$;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'dash_record_stays' AND tgrelid = 'dash_record'::regclass) THEN
        CREATE TRIGGER dash_record_stays BEFORE UPDATE OR DELETE OR TRUNCATE ON dash_record EXECUTE FUNCTION dash_record_stays();
    END IF;
END $$;
"""


class Wrong(Exception):
    """What somebody asked for can't be done. The words are for them."""


class TooMany(Exception):
    """Too many wrong passwords."""


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, maxmem=64 * 1024 * 1024)


async def _hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    async with _hashing:
        return f"scrypt${N}${salt.hex()}${(await asyncio.to_thread(_scrypt, password, salt)).hex()}"


_NOBODY = f"scrypt${N}${'00' * 16}${'00' * 64}"


async def _fits(password: str, saved: Optional[str]) -> bool:
    """As slow for a name that doesn't exist, so that nobody can find out which do."""
    _, _, salt, right = (saved or _NOBODY).split("$")
    async with _hashing:
        got = await asyncio.to_thread(_scrypt, password, bytes.fromhex(salt))
    return hmac.compare_digest(got.hex(), right) and saved is not None


def check_password(password: str, name: str) -> None:
    if not LEAST <= len(password) <= MOST:
        raise Wrong(f"A password needs {LEAST} to {MOST} characters")
    if len(set(password)) < 5 or name in password.lower():
        raise Wrong("This password is too easy to guess")


def _line(n: int, at: str, who: str, action: str, target: str, detail: Any, before: str) -> str:
    return _sha(json.dumps([n, at, who, action, target, detail, before], sort_keys=True, ensure_ascii=False))


class People:
    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._switching = asyncio.Lock()

    async def open(self) -> None:
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            await connection.execute(SCHEMA)

    @asynccontextmanager
    async def switching(self) -> AsyncIterator[None]:
        """Held while a switch is looked at and changed, so that nobody's is overwritten unseen. Also by other copies of the service."""
        async with self._switching, self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SET LOCAL lock_timeout = '10s'")
            await connection.execute("SELECT pg_advisory_xact_lock(7241006)")
            yield

    # ---- Sign-in

    async def sign_in(self, name: str, password: str, address: str) -> str:
        """The new session's secret. Raises Wrong for any wrong name or password, in the same words, and TooMany."""
        right = await self._check(name, password, address)
        async with self._pool.acquire() as connection, connection.transaction():
            secret = await self._begin(connection, name, right)
            await self._note(connection, name, "sign-in")
        return secret

    async def _check(self, name: str, password: str, address: str) -> str:
        """The saved hash that the password fits."""
        await self._pool.execute("DELETE FROM dash_tries WHERE at < now() - $1::interval", WINDOW)
        # Noted before the password is looked at, so that tries at the same time count too
        one = await self._pool.fetchval("INSERT INTO dash_tries (name, address) VALUES ($1, $2) RETURNING id", name, address)
        row = await self._pool.fetchrow(
            "SELECT count(*) FILTER (WHERE name = $1 AND address = $2) AS both, count(*) FILTER (WHERE address = $2) AS address, "
            "count(*) FILTER (WHERE name = $1) AS name FROM dash_tries", name, address)
        if row["both"] > TRIES or row["address"] > TRIES_ADDRESS or row["name"] > TRIES_NAME:
            # Nobody looked at its password, so it doesn't count. Otherwise one address could use up the tries of a name for everybody
            await self._pool.execute("DELETE FROM dash_tries WHERE id = $1", one)
            raise TooMany
        person = await self._pool.fetchrow("SELECT password, active FROM dash_people WHERE name = $1", name)
        if not await _fits(password, person["password"] if person else None) or not person["active"]:
            raise Wrong("Wrong name or password")
        await self._pool.execute("DELETE FROM dash_tries WHERE name = $1 AND address = $2", name, address)
        return person["password"]

    async def _begin(self, connection: Any, name: str, password: str) -> str:
        """`password` is the hash that was checked. If it isn't the saved one any more, there is no session: somebody reset it just now."""
        secret = secrets.token_urlsafe(32)
        await connection.execute("DELETE FROM dash_sessions WHERE made_at < now() - $1::interval OR seen_at < now() - $2::interval", WHOLE, IDLE)
        # FOR SHARE: a reset at the same time waits for this and then ends the session, or this waits for the reset and finds nothing
        if not await connection.fetchval("INSERT INTO dash_sessions (id, name) SELECT $1, name FROM dash_people WHERE name = $2 AND password = $3 AND active "
                                         "FOR SHARE RETURNING id", _sha(secret), name, password):
            raise Wrong("Wrong name or password")
        await connection.execute("UPDATE dash_people SET last_at = now() WHERE name = $1", name)
        return secret

    async def who(self, secret: str, used: bool = True) -> Optional[Person]:
        """Asked for each request, so that a changed role or a removed person counts at once. `used`: it was a person, and not the page itself."""
        row = await self._pool.fetchrow(
            "UPDATE dash_sessions s SET seen_at = CASE WHEN $4 THEN now() ELSE s.seen_at END FROM dash_people p WHERE s.id = $1 AND p.name = s.name AND p.active "
            "AND s.made_at > now() - $2::interval AND s.seen_at > now() - $3::interval RETURNING p.name, p.role, p.see_text", _sha(secret), WHOLE, IDLE, used)
        return dict(row) if row else None

    async def sign_out(self, secret: str) -> None:
        await self._pool.execute("DELETE FROM dash_sessions WHERE id = $1", _sha(secret))

    async def new_password(self, name: str, old: str, new: str, address: str) -> str:
        """Ends all sign-ins of this person, and begins a new one."""
        check_password(new, name)
        right = await self._check(name, old, address)
        hashed = await _hash(new)
        async with self._pool.acquire() as connection, connection.transaction():
            if not await connection.fetchval("UPDATE dash_people SET password = $3, invite = NULL, invite_until = NULL "
                                             "WHERE name = $1 AND password = $2 RETURNING name", name, right, hashed):
                raise Wrong("Your password was changed just now. Sign in again")
            await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)
            await self._note(connection, name, "password.change", name)
            return await self._begin(connection, name, hashed)

    async def join(self, invite: str, password: str) -> str:
        """Somebody uses their invitation, once. Returns the new session's secret."""
        name = await self._pool.fetchval("SELECT name FROM dash_people WHERE invite = $1 AND invite_until > now() AND active", _sha(invite))
        if not name:
            raise Wrong("This invitation isn't valid any more. Ask for a new one")
        check_password(password, name)
        hashed = await _hash(password)
        async with self._pool.acquire() as connection, connection.transaction():
            if not await connection.fetchval("UPDATE dash_people SET password = $2, invite = NULL, invite_until = NULL "
                                             "WHERE invite = $1 AND active RETURNING name", _sha(invite), hashed):
                raise Wrong("This invitation was used already")
            await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)
            await self._note(connection, name, "joined")
            return await self._begin(connection, name, hashed)

    # ---- People

    async def all(self) -> List[Person]:
        rows = await self._pool.fetch("SELECT name, role, see_text, active, password IS NOT NULL AS joined, last_at FROM dash_people ORDER BY name")
        return [{**row, "last_at": row["last_at"] and row["last_at"].isoformat()} for row in rows]

    async def add(self, name: str, role: str, see_text: Optional[bool] = None) -> str:
        """Returns the invitation. It's shown once."""
        if not NAME.fullmatch(name):
            raise Wrong("A name has 2 to 40 small letters, digits, dots, dashes or underscores, and begins with a letter")
        if role not in MAY:
            raise Wrong("No such role")
        invite = secrets.token_urlsafe(32)
        if not await self._pool.fetchval(
                "INSERT INTO dash_people (name, role, see_text, invite, invite_until) VALUES ($1, $2, $3, $4, now() + $5::interval) "
                "ON CONFLICT DO NOTHING RETURNING name", name, role, TEXT_AT_FIRST[role] if see_text is None else see_text, _sha(invite), INVITE):
            raise Wrong("This name is taken")
        return invite

    async def change(self, name: str, role: str, see_text: bool, active: bool) -> None:
        if role not in MAY:
            raise Wrong("No such role")
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            if not await connection.fetchval("UPDATE dash_people SET role = $2, see_text = $3, active = $4 WHERE name = $1 RETURNING name",
                                             name, role, see_text, active):
                raise Wrong("There is nobody with this name")
            if not await connection.fetchval("SELECT count(*) FROM dash_people WHERE role = $1 AND active AND password IS NOT NULL", OWNER):
                raise Wrong("There has to be at least one owner")
            if not active:
                await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)

    async def invite_again(self, name: str) -> str:
        """For a forgotten password. The old one stops working at once."""
        invite = secrets.token_urlsafe(32)
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            if not await connection.fetchval("UPDATE dash_people SET password = NULL, invite = $2, invite_until = now() + $3::interval "
                                             "WHERE name = $1 RETURNING name", name, _sha(invite), INVITE):
                raise Wrong("There is nobody with this name")
            if not await connection.fetchval("SELECT count(*) FROM dash_people WHERE role = $1 AND active AND password IS NOT NULL", OWNER):
                raise Wrong("There has to be at least one owner")
            await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)
        return invite

    # ---- Settings that people change

    async def setting(self, name: str) -> Any:
        return await self._pool.fetchval("SELECT value FROM dash_settings WHERE name = $1", name)

    async def set(self, name: str, value: Any) -> None:
        await self._pool.execute("INSERT INTO dash_settings (name, value) VALUES ($1, $2) ON CONFLICT (name) DO UPDATE SET value = $2", name, value)

    async def swap(self, name: str, was: Any, value: Any) -> bool:
        """Set it only if it still is what it was. False: another copy of the service was faster."""
        if was is None:
            return bool(await self._pool.fetchval("INSERT INTO dash_settings (name, value) VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING name", name, value))
        return bool(await self._pool.fetchval("UPDATE dash_settings SET value = $3 WHERE name = $1 AND value = $2 RETURNING name", name, was, value))

    # ---- The record

    async def note(self, who: str, action: str, target: str = "", /, **detail: Any) -> None:
        """Written before the action. If it can't be, the action doesn't happen. Each line holds the hash of the one before."""
        async with self._pool.acquire() as connection, connection.transaction():
            await self._note(connection, who, action, target, **detail)

    async def _note(self, connection: Any, who: str, action: str, target: str = "", /, **detail: Any) -> None:
        """In the action's own transaction, so that there is never one without the other."""
        await connection.execute("SELECT pg_advisory_xact_lock(7241004)")
        at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        last = await connection.fetchrow("SELECT n, hash FROM dash_record ORDER BY n DESC LIMIT 1")
        n, before = (last["n"] + 1, last["hash"]) if last else (1, "")
        await connection.execute("INSERT INTO dash_record (n, at, who, action, target, detail, before, hash) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
                                 n, at, who, action, target, detail, before, _line(n, at, who, action, target, detail, before))

    async def record(self, limit: int = 100, before: Optional[int] = None) -> List[Dict[str, Any]]:
        rows = await self._pool.fetch("SELECT n, at, who, action, target, detail FROM dash_record WHERE $2::bigint IS NULL OR n < $2 "
                                      "ORDER BY n DESC LIMIT $1", limit, before)
        return [dict(row) for row in rows]

    async def broken(self) -> Optional[int]:
        """The first line that was changed or is missing, or None. It can't notice if the last lines were removed."""
        n, before = 0, ""
        async with self._pool.acquire() as connection, connection.transaction():
            async for row in connection.cursor("SELECT * FROM dash_record ORDER BY n", prefetch=500):
                n += 1
                if row["n"] != n or row["before"] != before or row["hash"] != _line(
                        row["n"], row["at"], row["who"], row["action"], row["target"], row["detail"], before):
                    return n
                before = row["hash"]
        return None


async def _add(name: str, role: str, password: str) -> None:
    from multipaas.engine.store import PostgresStore
    store = PostgresStore(os.environ["AGENTS_DATABASE_URL"])
    await store.open()
    try:
        people = People(store._pool)
        await people.open()
        check_password(password, name)
        await people.note("command-line", "person.add", name, role=role)
        await people.sign_out(await people.join(await people.add(name, role), password))
    finally:
        await store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Add somebody to the dashboard. AGENTS_DATABASE_URL says where")
    parser.add_argument("what", choices=["add"])
    parser.add_argument("name")
    parser.add_argument("--role", choices=sorted(MAY), required=True)
    given = parser.parse_args()
    password = getpass.getpass("Password (hidden): ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
    try:
        asyncio.run(_add(given.name, given.role, password))
    except Wrong as error:
        sys.exit(str(error))
    print(f"Added {given.name} as {given.role}")


if __name__ == "__main__":
    main()
