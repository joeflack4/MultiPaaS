"""People, their sign-ins, and the record of who did what. In the service's own Postgres.

    python -m agent_service.dashboard.people add NAME --role owner     # Shows a link, with which only they choose the password
    python -m agent_service.dashboard.people invite NAME               # A new link: the old one ran out, or the only owner forgot the password
    python -m agent_service.dashboard.people remove-factor NAME        # Their phone and recovery codes are gone, and no owner can help.
                                                                       # Also ends their password, and shows a new link (--keep-password: neither)
"""
import argparse
import asyncio
import getpass
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import asyncpg

from agent_service.dashboard import factor
from agent_service.dashboard.company import Company, Found
from agent_service.dashboard.roles import MAY, OWNER, TEXT, TEXT_AT_FIRST, rights

logger = logging.getLogger(__name__)
Person = Dict[str, Any]
NAME = re.compile(r"[a-z][a-z0-9_.-]{1,39}")
LEAST, MOST = 12, 200  # Characters of a password
IDLE, WHOLE = timedelta(hours=1), timedelta(hours=12)  # A sign-in ends after this long unused, and after this long anyway
INVITE = timedelta(days=2)
ENTER = timedelta(minutes=1)  # A link from the client's app
FROM_APP = "app:"  # Before the names of people who come from the client's app. Nobody can be added by hand with a colon in the name
FROM_COMPANY = "company:"  # And of those who sign in with their company account (company.py)
ELSEWHERE = (FROM_APP, FROM_COMPANY)  # They have no password here, and their role is decided there
KEEPS_IT_OPEN = "role = $1 AND active AND password IS NOT NULL AND name NOT LIKE '%:%'"  # An owner who gets in whatever happens at the company
ATTEMPT = timedelta(minutes=10)  # To sign in at the company
ATTEMPTS = 100  # Begun from one address in that time. High: a whole company may share one address
TRIES, TRIES_ADDRESS, WINDOW = 5, 30, timedelta(minutes=15)  # Wrong passwords for one name from one address, and from one address
TRIES_NAME = 50  # For one name from anywhere. High, so that a stranger can't easily lock somebody out
CODE, SETUP = timedelta(minutes=5), timedelta(minutes=10)  # To type the code after the password, and to set up an app
# Only somebody with the password gets to type a code, and 6 digits can be guessed in time. So app codes stop working after so many wrong ones
# in a row, or in a month, which signing in doesn't start over. A new password does
WRONG_CODES, MONTH_CODES, MONTH = 30, 100, timedelta(days=30)
SETUP_CODES = 10  # Wrong ones end a setup
N, R, P = 2 ** 15, 8, 1  # scrypt: 32 MB and about 0.1 s for each try
_hashing = asyncio.Semaphore(2)  # So that many tries at once can't use up the memory

SCHEMA = """
CREATE TABLE IF NOT EXISTS dash_people (
    name text PRIMARY KEY, password text, role text NOT NULL, see_text boolean NOT NULL, active boolean NOT NULL DEFAULT true,
    invite text, invite_until timestamptz, made_at timestamptz NOT NULL DEFAULT now(), last_at timestamptz);
CREATE TABLE IF NOT EXISTS dash_sessions (
    id text PRIMARY KEY, name text NOT NULL REFERENCES dash_people (name) ON DELETE CASCADE,
    made_at timestamptz NOT NULL DEFAULT now(), seen_at timestamptz NOT NULL DEFAULT now(), coded boolean NOT NULL DEFAULT false, company text);
CREATE TABLE IF NOT EXISTS dash_enter (
    id text PRIMARY KEY, name text NOT NULL REFERENCES dash_people (name) ON DELETE CASCADE, until timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS dash_tries (
    name text NOT NULL, address text NOT NULL, at timestamptz NOT NULL DEFAULT now(), id uuid NOT NULL DEFAULT gen_random_uuid(),
    code boolean NOT NULL DEFAULT false,    -- A try of a code, or of a password
    recovery boolean NOT NULL DEFAULT false);  -- and if of a code, of a recovery code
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
CREATE TABLE IF NOT EXISTS dash_factors (
    name text PRIMARY KEY REFERENCES dash_people (name) ON DELETE CASCADE,
    secret bytea NOT NULL,                  -- Encrypted (factor.py)
    since timestamptz,                      -- Null while it's being set up, by the sign-in in `session`, until `until`
    session text, until timestamptz,
    used bigint NOT NULL DEFAULT 0,         -- The last step whose code was used
    codes text[] NOT NULL DEFAULT '{}',     -- Hashes of the recovery codes that are left
    wrong int NOT NULL DEFAULT 0,           -- Wrong codes in a row
    month int NOT NULL DEFAULT 0, month_since timestamptz,  -- Wrong codes since then, for up to a month
    unseen int NOT NULL DEFAULT 0,          -- Wrong codes since the last sign-in
    noted timestamptz);                     -- When a wrong code was last put on the record
CREATE TABLE IF NOT EXISTS dash_halves (     -- The password was right, and the code is still to come
    id text PRIMARY KEY, name text NOT NULL REFERENCES dash_people (name) ON DELETE CASCADE, password text NOT NULL, until timestamptz NOT NULL,
    wrong int NOT NULL DEFAULT 0);          -- Wrong codes typed in this code step
CREATE TABLE IF NOT EXISTS dash_company (    -- People who sign in with their company account
    identity text PRIMARY KEY,              -- A hash of the way, the company's side, and their id there
    name text NOT NULL UNIQUE REFERENCES dash_people (name) ON DELETE CASCADE,
    kind text NOT NULL, shown text NOT NULL, -- Such as their email address. Never used to find somebody
    groups text[] NOT NULL,                 -- Only those that count here
    seen_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS dash_attempts (   -- Begun here, and not back from the company yet
    id text PRIMARY KEY, kind text NOT NULL, mark text NOT NULL, kept jsonb NOT NULL, address text NOT NULL, until timestamptz NOT NULL);
CREATE INDEX IF NOT EXISTS dash_attempts_address ON dash_attempts (address);
CREATE TABLE IF NOT EXISTS dash_once (id text PRIMARY KEY, until timestamptz NOT NULL);  -- SAML assertions that were used
"""
# Columns that tables of an older version lack. Added only if they're missing: ALTER TABLE locks everybody out of its table, also when there is
# nothing to add
ADDED = (("dash_tries", "id", "uuid NOT NULL DEFAULT gen_random_uuid()"), ("dash_tries", "code", "boolean NOT NULL DEFAULT false"),
         ("dash_tries", "recovery", "boolean NOT NULL DEFAULT false"),
         ("dash_sessions", "coded", "boolean NOT NULL DEFAULT false"),
         ("dash_sessions", "company", "text"))  # The mark of the company's file (company.py) when this sign-in began


def _plain(user: str) -> str:
    return re.sub(r"[^a-z0-9_.-]+", "-", user.partition("@")[0].lower()).strip("-")[:15] or "user"


def app_name(user: str) -> str:
    """Readable, never the same for two users, and never the name of somebody who was added by hand. Only what is before an @ is kept."""
    plain = re.sub(r"[^a-z0-9_.-]+", "-", user.partition("@")[0].lower()).strip("-")[:19] or "user"
    return f"{FROM_APP}{plain}-{hashlib.sha256(user.encode()).hexdigest()[:16]}"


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


class NotIn(Exception):
    """The company says who it is, but they may not in. `why`: "group" or "off"."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class Blocked(Wrong):
    def __init__(self) -> None:
        super().__init__("Too many wrong codes. Use a recovery code and change your password, or ask an owner to remove your second factor")


class Unreadable(Wrong):
    """The saved secret can't be opened: our fault, not the person's."""

    def __init__(self) -> None:
        super().__init__("The service has a problem, and can't check codes from your app. Use a recovery code, or tell an owner")


def _line(n: int, at: str, who: str, action: str, target: str, detail: Any, before: str) -> str:
    return _sha(json.dumps([n, at, who, action, target, detail, before], sort_keys=True, ensure_ascii=False))


class People:
    def __init__(self, pool: Any, key: Optional[bytes] = None, required: bool = False, client: str = "",
                 company: Optional[Company] = None) -> None:
        """`key` encrypts the secrets of second factors. Without it nobody can set one up, and codes from apps can't be checked. Whoever has one
        is still asked for it. `required`: of owners and whoever may read text. `company`: whose people may sign in with their account there."""
        self._pool = pool
        self._switching = asyncio.Lock()
        self.can_set_up, self._key, self.required, self._client, self.company = key is not None, key, required, client, company

    async def open(self) -> None:
        await self._add_columns()
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            await connection.execute(SCHEMA)

    async def _add_columns(self, attempts: int = 10) -> None:
        """Before the tables that are new, in a transaction of its own. An older copy may be signing somebody in, so it doesn't wait long."""
        for attempt in range(1, attempts + 1):
            try:
                async with self._pool.acquire() as connection, connection.transaction():
                    await connection.execute("SET LOCAL lock_timeout = '2s'")
                    await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
                    for table, column, kind in ADDED:
                        if await connection.fetchval("SELECT to_regclass($1) IS NOT NULL AND NOT EXISTS (SELECT 1 FROM pg_attribute "
                                                     "WHERE attrelid = to_regclass($1) AND attname = $2 AND NOT attisdropped)", table, column):
                            await connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                return
            except (asyncpg.LockNotAvailableError, asyncpg.DeadlockDetectedError):
                if attempt == attempts:
                    raise
                await asyncio.sleep(attempt / 2)

    @asynccontextmanager
    async def switching(self) -> AsyncIterator[None]:
        """Held while a switch is looked at and changed, so that nobody's is overwritten unseen. Also by other copies of the service."""
        async with self._switching, self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SET LOCAL lock_timeout = '10s'")
            await connection.execute("SELECT pg_advisory_xact_lock(7241006)")
            yield

    async def _lock(self, connection: Any, *names: str) -> None:
        """A transaction that changes what is somebody's takes this first, before their sessions and factor, and for two people in the order
        of their names. So that two of them can't each wait for what the other has."""
        await connection.execute("SELECT 1 FROM dash_people WHERE name = ANY($1) ORDER BY name FOR NO KEY UPDATE", list(names))

    # ---- Sign-in

    async def sign_in(self, name: str, password: str, address: str) -> Tuple[str, bool]:
        """(the new session's secret, False), or for somebody with a second factor (the secret for `sign_in_code`, True).
        Raises Wrong for any wrong name or password, in the same words, and TooMany."""
        right = await self._check(name, password, address)
        async with self._pool.acquire() as connection, connection.transaction():
            return await self._first(connection, name, right)

    async def _first(self, connection: Any, name: str, password: str) -> Tuple[str, bool]:
        """What a password alone gets: a sign-in, or only the right to type a code."""
        await self._lock(connection, name)
        if name.startswith(ELSEWHERE):  # They have none here, unless an older version gave them one
            raise Wrong("Wrong name or password")
        if self.company and self.company.only_owners and await connection.fetchval("SELECT role FROM dash_people WHERE name = $1", name) != OWNER:
            raise Wrong("Sign in with your company account. Only owners have a password here")
        if await self._has_factor(connection, name):
            secret = secrets.token_urlsafe(32)
            await connection.execute("DELETE FROM dash_halves WHERE until < now()")
            await connection.execute("INSERT INTO dash_halves (id, name, password, until) VALUES ($1, $2, $3, now() + $4::interval)",
                                     _sha(secret), name, password, CODE)
            return secret, True
        secret = await self._begin(connection, name, password)
        await self._note(connection, name, "sign-in")
        return secret, False

    async def sign_in_code(self, half: str, code: str, address: str) -> Tuple[str, int]:
        """The second step. Returns the new session's secret, and how many wrong codes were typed since the last sign-in, not counting
        those of this code step."""
        row = await self._pool.fetchrow("SELECT name, password FROM dash_halves WHERE id = $1 AND until > now()", _sha(half))
        if not row:
            raise Wrong("Sign in again")
        name = row["name"]
        async with self._code(name, code, address, half=_sha(half)) as connection:
            mine = await connection.fetchval("DELETE FROM dash_halves WHERE id = $1 AND until > now() RETURNING wrong", _sha(half))
            if mine is None:
                raise Wrong("Sign in again")
            missed = max(await connection.fetchval("SELECT unseen FROM dash_factors WHERE name = $1", name) - mine, 0)
            await connection.execute("UPDATE dash_factors SET unseen = 0 WHERE name = $1", name)
            secret = await self._begin(connection, name, row["password"], coded=True)
            await self._note(connection, name, "sign-in")
        return secret, missed

    async def _attempt(self, name: str, address: str, code: bool = False, recovery: bool = False) -> Any:
        """One try of a password or a code, noted before it's looked at, so that tries at the same time count too. Raises TooMany.
        Both have the same limits, counted apart: wrong passwords from a stranger don't hold up somebody who is at the code. Recovery codes have no
        limit for a name from anywhere: they can't be guessed, and whoever has the password could keep the person out of them."""
        await self._pool.execute("DELETE FROM dash_tries WHERE at < now() - $1::interval", WINDOW)
        one = await self._pool.fetchval("INSERT INTO dash_tries (name, address, code, recovery) VALUES ($1, $2, $3, $4) RETURNING id", name, address, code, recovery)
        row = await self._pool.fetchrow(
            "SELECT count(*) FILTER (WHERE name = $1 AND address = $2) AS both, count(*) FILTER (WHERE address = $2) AS address, "
            "count(*) FILTER (WHERE name = $1 AND NOT recovery) AS name FROM dash_tries WHERE code = $3", name, address, code)
        if row["both"] > TRIES or row["address"] > TRIES_ADDRESS or (row["name"] > TRIES_NAME and not recovery):
            # Nobody looked at its password, so it doesn't count. Otherwise one address could use up the tries of a name for everybody
            await self._pool.execute("DELETE FROM dash_tries WHERE id = $1", one)
            raise TooMany
        return one

    async def _check(self, name: str, password: str, address: str) -> str:
        """The saved hash that the password fits."""
        await self._attempt(name, address)
        person = await self._pool.fetchrow("SELECT password, active FROM dash_people WHERE name = $1", name)
        if not await _fits(password, person["password"] if person else None) or not person["active"]:
            raise Wrong("Wrong name or password")
        await self._pool.execute("DELETE FROM dash_tries WHERE name = $1 AND address = $2 AND NOT code", name, address)
        return person["password"]

    async def _begin(self, connection: Any, name: str, password: str, coded: bool = False) -> str:
        """`password` is the hash that was checked. If it isn't the saved one any more, there is no session: somebody reset it just now.
        `coded`: a code of the second factor was given too."""
        secret = secrets.token_urlsafe(32)
        # SKIP LOCKED: these are other people's too, and nobody is waited for while holding one person's lock
        await connection.execute("DELETE FROM dash_sessions WHERE id IN (SELECT id FROM dash_sessions WHERE made_at < now() - $1::interval "
                                 "OR seen_at < now() - $2::interval FOR UPDATE SKIP LOCKED)", WHOLE, IDLE)
        # The caller has locked the person: a reset at the same time waits and then ends the session, or was first, and nothing is found here
        if not await connection.fetchval("INSERT INTO dash_sessions (id, name, coded) SELECT $1, name, $4 FROM dash_people WHERE name = $2 AND password = $3 AND active "
                                         "RETURNING id", _sha(secret), name, password, coded):
            raise Wrong("Wrong name or password")
        await connection.execute("UPDATE dash_people SET last_at = now() WHERE name = $1", name)
        return secret

    async def who(self, secret: str, used: bool = True) -> Optional[Person]:
        """Asked for each request, so that a changed role or a removed person counts at once. `used`: it was a person, and not the page itself.
        `factor`: they have one. `setup`: they have to set one up before anything else."""
        row = await self._pool.fetchrow(
            "UPDATE dash_sessions s SET seen_at = CASE WHEN $4 THEN now() ELSE s.seen_at END FROM dash_people p WHERE s.id = $1 AND p.name = s.name AND p.active "
            "AND s.made_at > now() - $2::interval AND s.seen_at > now() - $3::interval RETURNING p.name, p.role, p.see_text, s.coded, s.company, s.made_at, "
            "EXISTS (SELECT 1 FROM dash_factors f WHERE f.name = p.name AND f.since IS NOT NULL) AS factor", _sha(secret), WHOLE, IDLE, used)
        if not row:
            return None
        person = dict(row)
        if person["factor"] and not person["coded"]:  # Begun with a password alone: by an older version, which knows of no codes
            return None
        begun, mark = person.pop("made_at"), person.pop("company")
        if person["name"].startswith(FROM_COMPANY):  # Not if company sign-in was switched off, or whoever may get in was changed
            if not self.company or mark != self.company.mark or begun < datetime.now(timezone.utc) - self.company.hours:
                return None
        elif self.company and self.company.only_owners and person["role"] != OWNER and not person["name"].startswith(FROM_APP):
            return None
        # Whoever comes from the client's app or the company was checked there, and has no password here
        person["setup"] = (self.required and not person["factor"] and not person["name"].startswith(ELSEWHERE)
                           and (person["role"] == OWNER or TEXT in rights(person)))
        return person

    async def sign_out(self, secret: str) -> None:
        await self._pool.execute("DELETE FROM dash_sessions WHERE id = $1", _sha(secret))

    async def new_password(self, name: str, old: str, new: str, address: str, session: str) -> str:
        """Ends all sign-ins of this person, and begins a new one in place of `session`, if that still is one."""
        check_password(new, name)
        right = await self._check(name, old, address)
        hashed = await _hash(new)
        async with self._pool.acquire() as connection, connection.transaction():
            await self._lock(connection, name)
            # Read and ended here: a factor that was removed or added just now has ended it, and no new one may take its place
            coded = await connection.fetchval("DELETE FROM dash_sessions WHERE id = $1 AND name = $2 RETURNING coded", _sha(session), name)
            if coded is None:
                raise Wrong("Your sign-in ended just now. Sign in again")
            await self._new_counts(connection, name)
            if not await connection.fetchval("UPDATE dash_people SET password = $3, invite = NULL, invite_until = NULL "
                                             "WHERE name = $1 AND password = $2 RETURNING name", name, right, hashed):
                raise Wrong("Your password was changed just now. Sign in again")
            await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)
            await self._note(connection, name, "password.change", name)
            return await self._begin(connection, name, hashed, coded)

    async def _new_counts(self, connection: Any, name: str) -> None:
        """A new password: whoever guessed codes with the old one can't go on, so the counts of wrong codes start over."""
        await connection.execute("UPDATE dash_factors SET wrong = 0, month = 0, month_since = NULL WHERE name = $1 AND since IS NOT NULL", name)

    async def join(self, invite: str, password: str) -> Tuple[str, bool]:
        """Somebody uses their invitation, once. Returns what `sign_in` does: a second factor that they have stays."""
        name = await self._pool.fetchval("SELECT name FROM dash_people WHERE invite = $1 AND invite_until > now() AND active", _sha(invite))
        if not name:
            raise Wrong("This invitation isn't valid any more. Ask for a new one")
        check_password(password, name)
        hashed = await _hash(password)
        async with self._pool.acquire() as connection, connection.transaction():
            await self._lock(connection, name)
            await self._new_counts(connection, name)
            if not await connection.fetchval("UPDATE dash_people SET password = $2, invite = NULL, invite_until = NULL "
                                             "WHERE invite = $1 AND active RETURNING name", _sha(invite), hashed):
                raise Wrong("This invitation was used already")
            await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)
            await self._note(connection, name, "joined")
            return await self._first(connection, name, hashed)

    # ---- The second factor

    async def _has_factor(self, connection: Any, name: str) -> bool:
        return bool(await connection.fetchval("SELECT 1 FROM dash_factors WHERE name = $1 AND since IS NOT NULL", name))

    async def factors_saved(self) -> int:
        return await self._pool.fetchval("SELECT count(*) FROM dash_factors WHERE since IS NOT NULL")

    async def codes_left(self, name: str) -> int:
        return await self._pool.fetchval("SELECT cardinality(codes) FROM dash_factors WHERE name = $1 AND since IS NOT NULL", name) or 0

    @asynccontextmanager
    async def _code(self, name: str, code: str, address: str, half: str = "", other: str = "") -> AsyncIterator[Any]:
        """Uses up a code of the app, or a recovery code. What is done with it happens inside, in one transaction with that.
        Raises Wrong and TooMany. Each try counts, also in other copies of the service."""
        code, sealed, secret, bad = factor.plain(code), None, None, False
        one = await self._attempt(name, address, code=True, recovery=not factor.is_app_code(code))
        if factor.is_app_code(code):
            sealed = await self._pool.fetchval("SELECT secret FROM dash_factors WHERE name = $1 AND since IS NOT NULL", name)
            secret = sealed and factor.unseal(self._key, name, sealed)
            if sealed and secret is None:  # Nothing was checked, so it counts for nobody
                await self._pool.execute("DELETE FROM dash_tries WHERE id = $1", one)
                logger.error("A saved second factor can't be opened: is dashboard_factor_key missing, or was it changed?")
                raise Unreadable
        # Counted on its own, so that it stays when the rest is undone. A right code takes it back
        count = await self._pool.fetchrow(
            "UPDATE dash_factors SET wrong = wrong + 1, month = CASE WHEN month_since > now() - $2::interval THEN month + 1 ELSE 1 END, "
            "month_since = CASE WHEN month_since > now() - $2::interval THEN month_since ELSE now() END "
            "WHERE name = $1 AND since IS NOT NULL RETURNING wrong, month", name, MONTH)
        try:
            async with self._pool.acquire() as connection, connection.transaction():
                await self._lock(connection, name, *([other] if other else []))
                if other:  # What follows may take this one, and has to before the record's (_note), as everywhere
                    await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
                # Locked, so that of two tries at once with one code only the first gets in
                row = count and await connection.fetchrow("SELECT secret, used, codes FROM dash_factors WHERE name = $1 AND since IS NOT NULL FOR UPDATE", name)
                if not row:
                    raise Wrong("Sign in again")
                if factor.is_app_code(code):
                    if row["secret"] != sealed:  # Set up anew just now
                        raise Wrong("Sign in again")
                    step = factor.step_of(secret, code, time.time(), row["used"])
                    if count["wrong"] > WRONG_CODES or count["month"] > MONTH_CODES:
                        raise Blocked
                    if step is None:
                        bad = True
                        raise Wrong("Wrong code")
                    await connection.execute("UPDATE dash_factors SET used = $2 WHERE name = $1", name, step)
                else:
                    hashed = factor.recovery_hash(code)
                    if hashed not in row["codes"]:
                        bad = True
                        raise Wrong("Wrong code")
                    await connection.execute("UPDATE dash_factors SET codes = array_remove(codes, $2) WHERE name = $1", name, hashed)
                    await self._note(connection, name, "factor.recovery", name, left=len(row["codes"]) - 1)
                await connection.execute("UPDATE dash_factors SET wrong = 0, month = greatest(month - 1, 0) WHERE name = $1", name)
                await connection.execute("DELETE FROM dash_tries WHERE name = $1 AND address = $2", name, address)
                yield connection
        except Wrong:
            if bad:  # After the transaction: a second connection inside it could use up the pool
                await self._wrong_code(name, count["wrong"] == WRONG_CODES or count["month"] == MONTH_CODES, half)
            raise

    async def _wrong_code(self, name: str, blocks: bool, half: str) -> None:
        """Somebody had the password and not the code. The record says so, once in a while, and the person is told when they next sign in."""
        await self._pool.execute("UPDATE dash_factors SET unseen = unseen + 1 WHERE name = $1", name)
        await self._pool.execute("UPDATE dash_halves SET wrong = wrong + 1 WHERE id = $1", half)
        if await self._pool.fetchval("UPDATE dash_factors SET noted = now() WHERE name = $1 AND (noted IS NULL OR noted < now() - $2::interval) "
                                     "RETURNING name", name, WINDOW):
            await self.note(name, "factor.wrong", name)
        if blocks:
            await self.note(name, "factor.blocked", name)

    async def factor_setup(self, name: str, password: str, session: str, address: str) -> Dict[str, str]:
        """A new secret for this person's app. It counts once a code from it was typed, in the same sign-in."""
        try:
            await self._check(name, password, address)
        except Wrong:
            raise Wrong("Wrong password") from None
        secret = factor.new_secret()
        if not await self._pool.fetchval(
                "INSERT INTO dash_factors (name, secret, session, until) VALUES ($1, $2, $3, now() + $4::interval) ON CONFLICT (name) "
                "DO UPDATE SET secret = $2, session = $3, until = now() + $4::interval, wrong = 0 WHERE dash_factors.since IS NULL RETURNING name",
                name, factor.seal(self._key, name, secret), _sha(session), SETUP):
            raise Wrong("You have a second factor already")
        return {"secret": factor.text_of(secret), "link": factor.link(secret, self._client, name)}

    async def factor_confirm(self, name: str, code: str, session: str) -> Tuple[str, List[str]]:
        """(the new session's secret, the recovery codes). Every other sign-in of this person ends: they had no code."""
        again, secret, codes = Wrong("Start again: this setup ran out, or another one was begun"), secrets.token_urlsafe(32), factor.recovery_codes()
        async with self._pool.acquire() as connection, connection.transaction():
            await self._lock(connection, name)
            row = await connection.fetchrow("SELECT secret FROM dash_factors WHERE name = $1 AND since IS NULL AND session = $2 AND until > now() FOR UPDATE",
                                            name, _sha(session))
            opened = row and factor.unseal(self._key, name, row["secret"])
            if not opened:
                raise again
            step = factor.step_of(opened, factor.plain(code), time.time())
            if step is None:  # Counted and kept, so nothing is raised in here
                wrong = await connection.fetchval("UPDATE dash_factors SET wrong = wrong + 1 WHERE name = $1 RETURNING wrong", name)
                if wrong >= SETUP_CODES:
                    await connection.execute("DELETE FROM dash_factors WHERE name = $1", name)
            else:
                await connection.execute("UPDATE dash_factors SET since = now(), session = NULL, until = NULL, used = $2, codes = $3, wrong = 0 WHERE name = $1",
                                         name, step, [factor.recovery_hash(one) for one in codes])
                await connection.execute("DELETE FROM dash_sessions WHERE name = $1 AND id <> $2", name, _sha(session))
                await connection.execute("DELETE FROM dash_halves WHERE name = $1", name)
                # A new secret for this sign-in too, now that it may do more
                if not await connection.fetchval("UPDATE dash_sessions SET id = $2, coded = true WHERE id = $1 RETURNING name", _sha(session), _sha(secret)):
                    raise again
                await self._note(connection, name, "factor.add", name)
        if step is None:
            raise Wrong("Wrong code" if wrong < SETUP_CODES else "Too many wrong codes. Reload the page, and start again")
        return secret, codes

    async def _password(self, name: str, password: str, address: str, words: str) -> None:
        try:
            await self._check(name, password, address)
        except Wrong:
            raise Wrong(words) from None

    @asynccontextmanager
    async def _proven(self, name: str, password: str, code: str, address: str, other: str = "") -> AsyncIterator[Any]:
        """The password, then the code, which isn't used up if the password is wrong. The same words for both, so that neither can be tried alone."""
        words = "Wrong password or code"
        await self._password(name, password, address, words)
        try:
            async with self._code(name, code, address, other=other) as connection:
                yield connection
        except (Blocked, Unreadable):
            raise
        except Wrong:
            raise Wrong(words) from None

    async def factor_codes(self, name: str, password: str, code: str, address: str) -> List[str]:
        """New recovery codes. The old ones end."""
        codes = factor.recovery_codes()
        async with self._proven(name, password, code, address) as connection:
            await connection.execute("UPDATE dash_factors SET codes = $2 WHERE name = $1", name, [factor.recovery_hash(one) for one in codes])
            await self._note(connection, name, "factor.codes", name)
        return codes

    async def factor_remove_own(self, name: str, password: str, code: str, session: str, address: str) -> None:
        """Their other sign-ins end too: one could be open on the phone that was lost."""
        async with self._proven(name, password, code, address) as connection:
            await self._remove_factor(connection, name, name, session)

    async def factor_remove(self, name: str, by: str, password: Optional[str] = None, code: str = "", address: str = "",
                            invite: bool = False) -> Optional[str]:
        """Somebody else's, for a lost phone. From the dashboard, `by` gives their own password, and code if they have a factor.
        Without `password` it's the command line, which has the database anyway. `invite`: also end their password, and return a new
        invitation. Otherwise whoever knows that password can get in with it, and set up their own phone."""
        if password is not None and name == by:
            raise Wrong("Remove your own with your password and a code")
        if not await self._has_factor(self._pool, name):  # Before the code of `by` is used up
            raise Wrong("There is no second factor to remove")
        if password is not None and await self._has_factor(self._pool, by):
            async with self._proven(by, password, code, address, other=name) as connection:
                return await self._remove_theirs(connection, name, by, invite)
        if password is not None:
            await self._password(by, password, address, "Wrong password or code")
        async with self._pool.acquire() as connection, connection.transaction():
            await self._lock(connection, name)
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            return await self._remove_theirs(connection, name, by, invite)

    async def _remove_theirs(self, connection: Any, name: str, by: str, invite: bool) -> Optional[str]:
        await self._remove_factor(connection, name, by)
        if not invite:
            return None
        await self._note(connection, by, "person.invite", name)
        return await self._invite(connection, name, needs_owner=by != "command-line")

    async def _remove_factor(self, connection: Any, name: str, by: str, keep: str = "") -> None:
        """Ends this person's sign-ins, but for `keep`. If somebody else does it, also an invitation that is still open:
        with the factor gone it would be enough to get in."""
        if not await connection.fetchval("DELETE FROM dash_factors WHERE name = $1 AND since IS NOT NULL RETURNING name", name):
            raise Wrong("There is no second factor to remove")
        await connection.execute("DELETE FROM dash_sessions WHERE name = $1 AND id <> $2", name, _sha(keep) if keep else "")
        await connection.execute("DELETE FROM dash_halves WHERE name = $1", name)
        if name != by:
            await connection.execute("UPDATE dash_people SET invite = NULL, invite_until = NULL WHERE name = $1", name)
        await self._note(connection, by, "factor.remove", name)

    # ---- From the client's own app

    async def app_link(self, user: str, role: str) -> str:
        """The app has checked who this is. Returns what their browser shows once, within a minute.
        The role counts at once, also for open sign-ins. A new role brings its own right to read text, or none. With the same one, an owner's choice stays."""
        name, secret = app_name(user), secrets.token_urlsafe(32)
        async with self._pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow("INSERT INTO dash_people (name, role, see_text) VALUES ($1, $2, $3) ON CONFLICT (name) "
                                            "DO UPDATE SET role = $2, see_text = CASE WHEN dash_people.role = $2 THEN dash_people.see_text ELSE $3 END RETURNING active", name, role, TEXT_AT_FIRST[role])
            if not row["active"]:
                raise Wrong("An owner of the dashboard switched this person off")
            await connection.execute("DELETE FROM dash_enter WHERE until < now()")
            await connection.execute("INSERT INTO dash_enter (id, name, until) VALUES ($1, $2, now() + $3::interval)", _sha(secret), name, ENTER)
            await self._note(connection, f"{FROM_APP}server", "person.link", name, role=role)
        return secret

    async def enter(self, link: str) -> str:
        """Somebody uses such a link. Returns the new session's secret."""
        secret = secrets.token_urlsafe(32)
        async with self._pool.acquire() as connection, connection.transaction():
            name = await connection.fetchval("DELETE FROM dash_enter e USING dash_people p WHERE e.id = $1 AND e.until > now() AND p.name = e.name AND p.active "
                                             "RETURNING e.name", _sha(link))
            if not name:
                raise Wrong("This link isn't valid any more. Open the dashboard from your app again")
            await connection.execute("INSERT INTO dash_sessions (id, name) VALUES ($1, $2)", _sha(secret), name)
            await connection.execute("UPDATE dash_people SET last_at = now() WHERE name = $1", name)
            await self._note(connection, name, "sign-in", via="app")
        return secret

    # ---- With the company account

    async def attempt_begin(self, kind: str, address: str) -> str:
        """What this browser shows when it comes back from the company. Raises TooMany."""
        assert self.company
        await self._pool.execute("DELETE FROM dash_attempts WHERE until < now()")
        if await self._pool.fetchval("SELECT count(*) FROM dash_attempts WHERE address = $1", address) >= ATTEMPTS:
            raise TooMany
        secret = secrets.token_urlsafe(32)
        await self._pool.execute("INSERT INTO dash_attempts (id, kind, mark, kept, address, until) VALUES ($1, $2, $3, $4, $5, now() + $6::interval)",
                                 _sha(secret), kind, self.company.mark, {}, address, ATTEMPT)
        return secret

    async def attempt_keep(self, secret: str, kept: Dict[str, Any]) -> None:
        await self._pool.execute("UPDATE dash_attempts SET kept = $2 WHERE id = $1", _sha(secret), kept)

    async def attempt_take(self, secret: str, kind: str) -> Optional[Dict[str, Any]]:
        """What was kept for it, once: a second answer to the same attempt finds nothing."""
        assert self.company
        return await self._pool.fetchval("DELETE FROM dash_attempts WHERE id = $1 AND kind = $2 AND mark = $3 AND until > now() AND kept <> '{}' RETURNING kept",
                                         _sha(secret), kind, self.company.mark)

    async def company_enter(self, found: Found) -> str:
        """The company has checked who this is. Returns the new session's secret. The role is what their groups say now, and counts at once, also
        for open sign-ins. A new role brings its own right to read text, or none. With the same one, an owner's choice stays. Raises NotIn."""
        company = self.company
        assert company
        role, groups = company.role(found.groups)
        identity = _sha(json.dumps([found.kind, found.source, found.subject]))
        secret, why = secrets.token_urlsafe(32), None
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 7241005))", identity)  # Of two first sign-ins at once, one waits
            if found.once:
                await connection.execute("DELETE FROM dash_once WHERE until < now() - interval '1 day'")
                if not await connection.fetchval("INSERT INTO dash_once (id, until) VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING id",
                                                 _sha(json.dumps([found.source, found.once])), found.until):
                    raise NotIn("again")
            name = await connection.fetchval("SELECT name FROM dash_company WHERE identity = $1", identity)
            known, name = name is not None, name or f"{FROM_COMPANY}{_plain(found.shown)}-{identity[:16]}"
            await self._lock(connection, name)
            person = await connection.fetchrow("SELECT role, active FROM dash_people WHERE name = $1", name)
            if not role:
                why = "group"
                if known:  # They were in before. Nothing of that stays open
                    await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)
                    await connection.execute("UPDATE dash_company SET shown = $2, groups = '{}', seen_at = now() WHERE identity = $1", identity, found.shown)
            else:
                if not known:
                    await connection.execute("INSERT INTO dash_people (name, role, see_text) VALUES ($1, $2, $3)", name, role, TEXT_AT_FIRST[role])
                    await connection.execute("INSERT INTO dash_company (identity, name, kind, shown, groups) VALUES ($1, $2, $3, $4, $5)",
                                             identity, name, found.kind, found.shown, groups)
                    await self._note(connection, "company", "company.new", name, via=found.kind, role=role)
                else:
                    await connection.execute("UPDATE dash_company SET shown = $2, groups = $3, seen_at = now() WHERE identity = $1", identity, found.shown, groups)
                    if person["role"] != role:
                        await connection.execute("UPDATE dash_people SET role = $2, see_text = $3 WHERE name = $1", name, role, TEXT_AT_FIRST[role])
                        await self._note(connection, "company", "company.role", name, before=person["role"], role=role)
                if known and not person["active"]:
                    why = "off"
            if why:  # Returned to the caller only after this is saved
                await self._note_rarely(connection, "company", "company.refused", name, via=found.kind, why=why)
            else:
                await connection.execute("INSERT INTO dash_sessions (id, name, company) VALUES ($1, $2, $3)", _sha(secret), name, company.mark)
                await connection.execute("UPDATE dash_people SET last_at = now() WHERE name = $1", name)
                await self._note(connection, name, "sign-in", via=found.kind, role=role)
        if why:
            raise NotIn(why)
        return secret

    async def _note_rarely(self, connection: Any, who: str, action: str, target: str, /, **detail: Any) -> None:
        """Not again within a while, so that nobody can fill the record by trying again and again."""
        last = await connection.fetchrow("SELECT at, detail FROM (SELECT * FROM dash_record ORDER BY n DESC LIMIT 1000) recent "
                                         "WHERE action = $1 AND target = $2 ORDER BY n DESC LIMIT 1", action, target)
        if not last or last["detail"] != detail or datetime.fromisoformat(last["at"]) < datetime.now(timezone.utc) - WINDOW:
            await self._note(connection, who, action, target, **detail)

    # ---- People

    async def all(self) -> List[Person]:
        rows = await self._pool.fetch("SELECT p.name, role, see_text, active, password IS NOT NULL AS joined, last_at, c.shown, c.groups, c.kind, "
                                      "EXISTS (SELECT 1 FROM dash_factors f WHERE f.name = p.name AND f.since IS NOT NULL) AS factor FROM dash_people p "
                                      "LEFT JOIN dash_company c ON c.name = p.name ORDER BY name")
        found = [{**{key: value for key, value in row.items() if row["kind"] or key not in ("shown", "groups", "kind")},
                  "last_at": row["last_at"] and row["last_at"].isoformat()} for row in rows]
        return found if self.can_set_up or any(one["factor"] for one in found) else [{key: value for key, value in one.items() if key != "factor"} for one in found]

    async def owners_with_password(self) -> int:
        return await self._pool.fetchval(f"SELECT count(*) FROM dash_people WHERE {KEEPS_IT_OPEN}", OWNER)

    async def add(self, name: str, role: str, see_text: Optional[bool] = None) -> str:
        """Returns the invitation. It's shown once."""
        if not NAME.fullmatch(name):
            raise Wrong("A name has 2 to 40 small letters, digits, dots, dashes or underscores, and begins with a letter")
        if role not in MAY:
            raise Wrong("No such role")
        if self.company and self.company.only_owners and role != OWNER:
            raise Wrong("Only owners have a password here. Others sign in with their company account")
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
            await self._lock(connection, name)
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            if name.startswith(ELSEWHERE) and role != await connection.fetchval("SELECT role FROM dash_people WHERE name = $1", name):
                raise Wrong("The app says which role this person has" if name.startswith(FROM_APP) else "The company's groups say which role this person has")
            was = await self._holds(connection, name)
            if not await connection.fetchval("UPDATE dash_people SET role = CASE WHEN split_part(name, ':', 1) || ':' = ANY($5) THEN role ELSE $2 END, see_text = $3, active = $4 "
                                             "WHERE name = $1 RETURNING name", name, role, see_text, active, list(ELSEWHERE)):
                raise Wrong("There is nobody with this name")
            if was:
                await self._owner_stays(connection)
            if not active:
                await connection.execute("DELETE FROM dash_sessions WHERE name = $1", name)

    async def _holds(self, connection: Any, name: str) -> bool:
        """Is this one of the owners with a password? Only a change of such a person can leave the dashboard without any. Somebody else can always be
        switched off, also while there is no such owner."""
        return bool(await connection.fetchval(f"SELECT 1 FROM dash_people WHERE name = $2 AND {KEEPS_IT_OPEN}", OWNER, name))

    async def _owner_stays(self, connection: Any) -> None:
        """Asked after a change, in its transaction: there is still an active owner with a password, or the change is undone."""
        if not await connection.fetchval(f"SELECT count(*) FROM dash_people WHERE {KEEPS_IT_OPEN}", OWNER):
            raise Wrong("There has to be at least one owner")

    async def invite_again(self, name: str, needs_owner: bool = True) -> str:
        """For a forgotten password. The old one stops working at once. Without `needs_owner` it may be the last owner's."""
        if name.startswith(FROM_APP):
            raise Wrong("This person comes from the app, and has no password")
        if name.startswith(FROM_COMPANY):
            raise Wrong("This person signs in with their company account, and has no password")
        async with self._pool.acquire() as connection, connection.transaction():
            return await self._invite(connection, name, needs_owner)

    async def _invite(self, connection: Any, name: str, needs_owner: bool) -> str:
        invite = secrets.token_urlsafe(32)
        await self._lock(connection, name)
        await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
        was = await self._holds(connection, name)
        if not await connection.fetchval("UPDATE dash_people SET password = NULL, invite = $2, invite_until = now() + $3::interval "
                                         "WHERE name = $1 RETURNING name", name, _sha(invite), INVITE):
            raise Wrong("There is nobody with this name")
        if needs_owner and was:
            await self._owner_stays(connection)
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


async def _command(what: str, name: str, role: str, see_text: Optional[bool], password: Optional[str], keep: bool = False) -> Optional[str]:
    """Returns the invitation, if there is one."""
    from multipaas.engine.store import PostgresStore
    store = PostgresStore(os.environ["AGENTS_DATABASE_URL"])
    await store.open()
    try:
        people = People(store._pool)
        await people.open()
        if password is not None:
            check_password(password, name)
        if what == "remove-factor":
            return await people.factor_remove(name, "command-line", invite=not keep)
        if what == "invite":
            await people.note("command-line", "person.invite", name)
            return await people.invite_again(name, needs_owner=False)
        await people.note("command-line", "person.add", name, role=role, see_text=see_text)
        invite = await people.add(name, role, see_text)
        if password is None:
            return invite
        await people.sign_out((await people.join(invite, password))[0])
        return None
    finally:
        await store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Let somebody into the dashboard. AGENTS_DATABASE_URL says where, and AGENTS_DASHBOARD_URL its address")
    parser.add_argument("what", choices=["add", "invite", "remove-factor"])
    parser.add_argument("name")
    parser.add_argument("--role", choices=sorted(MAY))
    parser.add_argument("--no-text", action="store_true", help="they can't read messages, or approve. An owner can change it")
    parser.add_argument("--with-password", action="store_true", help="asks for the password, or reads it from standard input. Only for demos: "
                                                                     "whoever types it can sign in as this person")
    parser.add_argument("--keep-password", action="store_true", help="with remove-factor: only remove it, if you are sure that nobody else has the password")
    given = parser.parse_args()
    if (given.what == "add") != bool(given.role) or (given.what != "add" and (given.no_text or given.with_password)):
        parser.error("add needs --role, and the others take only a name")
    if given.keep_password and given.what != "remove-factor":
        parser.error("--keep-password goes with remove-factor")
    if given.no_text and given.role == OWNER:
        parser.error("an owner could give themselves the right to read text. Choose operator or viewer")
    address = os.environ.get("AGENTS_DASHBOARD_URL", "").rstrip("/")
    password = None
    if given.with_password:
        password = getpass.getpass("Password (hidden): ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
    elif not address and not given.keep_password:
        parser.error("set AGENTS_DASHBOARD_URL, so that the link leads to the dashboard")
    try:
        invite = asyncio.run(_command(given.what, given.name, given.role, False if given.no_text else None, password, given.keep_password))
    except Wrong as error:
        sys.exit(str(error))
    if given.what == "add":
        print(f"Added {given.name} as {given.role}")
    elif given.what == "remove-factor":
        print(f"Removed the second factor of {given.name}. Their sign-ins ended")
    if invite:
        print(f"Send {given.name} this link. It works once, for {INVITE.days} days. Don't open it yourself:\n{address}/dashboard/#join={invite}")


if __name__ == "__main__":
    main()
