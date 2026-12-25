"""The second factor of the dashboard: what it asks for, and what it must not let through. Needs Postgres."""
import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from agent_service.dashboard import factor
from agent_service.dashboard import people as people_module
from agent_service.dashboard.people import People, TooMany, Wrong
from tests.helpers import running, settings
from tests.test_dashboard import HOME, KEY, PASSWORD, Browser, _requests, dashboard

ROOT = Path(__file__).resolve().parent.parent
RAW = base64.urlsafe_b64decode(KEY + "=")
ON = {"dashboard_factor_key": KEY}
REQUIRED = {**ON, "dashboard_factor": "required"}
NAMES = ("vera", "otto", "olga")


def test_the_vectors_of_rfc_6238():
    secret = b"12345678901234567890"
    for at, code in ((59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"), (1234567890, "89005924"), (2000000000, "69279037"),
                     (20000000000, "65353130")):
        assert factor.totp(secret, at // 30, 8) == code and factor.totp(secret, at // 30) == code[2:]


def test_one_step_of_drift_and_no_more():
    secret, now = factor.new_secret(), 1_800_000_015.0
    step = int(now // 30)
    for drift, counts in ((-2, False), (-1, True), (0, True), (1, True), (2, False)):
        assert (factor.step_of(secret, factor.totp(secret, step + drift), now) == step + drift) is counts
    assert factor.step_of(secret, factor.totp(secret, step), now, after=step) is None
    for bad in ("", "12345", "abcdef", "１２３４５６"):
        assert not factor.is_app_code(bad)


def test_the_saved_secret_is_bound_to_its_person_and_key():
    secret = factor.new_secret()
    sealed = factor.seal(RAW, "olga", secret)
    assert secret not in sealed and factor.seal(RAW, "olga", secret) != sealed
    assert factor.unseal(RAW, "olga", sealed) == secret
    assert factor.unseal(RAW, "otto", sealed) is None and factor.unseal(bytes(32), "olga", sealed) is None
    assert factor.unseal(RAW, "olga", sealed[:-1] + bytes([sealed[-1] ^ 1])) is None and factor.unseal(RAW, "olga", b"short") is None
    parts = urlsplit(factor.link(secret, "demo-shop", "olga"))
    given = parse_qs(parts.query)
    assert (parts.scheme, parts.netloc, unquote(parts.path)) == ("otpauth", "totp", "/MultiPaaS demo-shop:olga")
    assert given["secret"] == [factor.text_of(secret)] and given["algorithm"] == ["SHA1"] and given["digits"] == ["6"] and given["period"] == ["30"]


def test_the_settings():
    database = {"dashboard_url": HOME, "database_url": "x"}
    assert settings(**database).factor_key() is None and settings(**database, dashboard_factor_key="").factor_key() is None
    assert settings(**database, **ON).factor_key() == RAW and settings(**database, **ON).dashboard_factor == "optional"
    for more in ({"dashboard_factor": "required"}, {"dashboard_factor": "required", "dashboard_factor_key": ""},
                 {"dashboard_factor_key": "short"}, {"dashboard_factor_key": "!" * 43}, {"dashboard_factor": "yes"}):
        with pytest.raises(ValueError) as error:
            settings(**database, **more)
        assert "!!!" not in str(error.value)


class Phone:
    """An authenticator app. Each code is of a later step than the one before, as far as the drift allows."""

    def __init__(self, secret: str) -> None:
        self.secret = base64.b32decode(secret + "=" * (-len(secret) % 8))

    def code(self, drift: int = 0) -> str:
        return factor.totp(self.secret, int(time.time() // 30) + drift)


async def later(client, *names):
    """As if time had passed, so that a code of now can be used again."""
    await client.people._pool.execute("UPDATE dash_factors SET used = 0 WHERE name = ANY($1)", list(names or NAMES))
    await client.people._pool.execute("DELETE FROM dash_tries")


async def enrol(client, name, browser=None):
    """(their phone, their recovery codes)"""
    browser = browser or client.who[name]
    begun = await browser.post("/factor/setup", {"password": PASSWORD})
    assert begun.status_code == 200, begun.text
    phone = Phone(begun.json()["secret"])
    done = await browser.post("/factor/confirm", {"code": phone.code()})
    assert done.status_code == 200, done.text
    await later(client, name)
    return phone, done.json()["codes"]


async def password_step(client, name="olga", **headers):
    browser = Browser(client.web)
    answer = await browser.post("/sign-in", {"name": name, "password": PASSWORD}, **headers)
    assert answer.status_code == 200 and answer.json() == {"ok": True, "code": True}, answer.text
    return browser, answer


async def code_step(browser, code):
    return await browser.post("/sign-in/code", {"code": code})


async def actions(client, *wanted):
    return [(line["who"], line["action"], line["target"]) for line in await client.people.record() if line["action"] in wanted]


def test_off_without_the_key(postgres):
    async def go():
        async with dashboard(postgres) as client:
            olga = client.who["olga"]
            me = (await olga.get("/me")).json()
            assert set(me) == {"name", "role", "rights", "idle_minutes", "client", "model", "release"}
            assert all("factor" not in one for one in (await olga.get("/people")).json()["people"])
            for path, body in (("/factor/setup", {"password": PASSWORD}), ("/factor/confirm", {"code": "000000"}),
                               ("/factor/codes", {"password": PASSWORD, "code": "000000"}), ("/factor/remove", {"password": PASSWORD, "code": "000000"}),
                               ("/people/factor/remove", {"name": "otto", "password": PASSWORD}), ("/sign-in/code", {"code": "000000"})):
                assert (await olga.post(path, body)).status_code == 404, path
            answer = await Browser(client.web).post("/sign-in", {"name": "olga", "password": PASSWORD})
            assert answer.json() == {"ok": True} and "-code" not in answer.headers["set-cookie"]
    asyncio.run(go())


def test_set_up_and_sign_in(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            olga = client.who["olga"]
            assert (await olga.get("/me")).json()["factor"] == {"on": False, "setup": False, "left": 0}
            assert (await olga.post("/factor/setup", {"password": "not the password"})).status_code == 400
            other = Browser(client.web)
            assert (await other.post("/sign-in", {"name": "olga", "password": PASSWORD})).json() == {"ok": True}
            begun = (await olga.post("/factor/setup", {"password": PASSWORD})).json()
            phone = Phone(begun["secret"])
            assert begun["link"].startswith("otpauth://totp/") and f"secret={begun['secret']}&" in begun["link"]
            # Not on yet, and another sign-in can't finish it
            assert (await olga.get("/me")).json()["factor"]["on"] is False
            assert (await other.post("/factor/confirm", {"code": phone.code()})).status_code == 400
            assert (await olga.post("/factor/confirm", {"code": "000000" if phone.code() != "000000" else "111111"})).status_code == 400
            old = dict(olga.http.cookies)
            done = await olga.post("/factor/confirm", {"code": phone.code()})
            assert done.status_code == 200 and len(set(done.json()["codes"])) == 10
            # A new secret for this sign-in, and every other one ended
            assert dict(olga.http.cookies) != old and (await olga.get("/me")).json()["factor"] == {"on": True, "setup": False, "left": 10}
            stolen = Browser(client.web)
            stolen.http.cookies.update(old)
            assert (await stolen.get("/me")).status_code == 401 and (await other.get("/me")).status_code == 401
            assert (await olga.post("/factor/setup", {"password": PASSWORD})).status_code == 400
            # Nothing of it is kept in the clear
            row = await client.people._pool.fetchrow("SELECT * FROM dash_factors WHERE name = 'olga'")
            assert phone.secret not in row["secret"] and not set(done.json()["codes"]) & set(row["codes"])
            record = json.dumps(await client.people.record())
            assert begun["secret"] not in record and not any(code in record for code in done.json()["codes"])
            assert await actions(client, "factor.add") == [("olga", "factor.add", "olga")]
            # The password alone gives no sign-in
            await later(client)
            browser, answer = await password_step(client)
            cookie = answer.headers["set-cookie"].lower()
            assert cookie.startswith("multipaas-local-code=") and "httponly" in cookie and "samesite=strict" in cookie and "max-age=300" in cookie
            for path in ("/me", "/report", "/people", "/record"):
                assert (await browser.get(path)).status_code == 401
            half = next(iter(browser.http.cookies.values()))
            as_session = Browser(client.web)
            as_session.http.cookies.set("multipaas-local", half)
            assert (await as_session.get("/me")).status_code == 401
            signed = await code_step(browser, phone.code())
            assert signed.status_code == 200 and (await browser.get("/me")).json()["rights"]
            assert "multipaas-local-code" not in browser.http.cookies
            # The half is used up, and a session's secret is no half
            replay = Browser(client.web)
            for value in (half, olga.http.cookies["multipaas-local"]):
                replay.http.cookies.set("multipaas-local-code", value)
                await later(client)
                assert (await code_step(replay, phone.code())).status_code == 400
    asyncio.run(go())


def test_wrong_passwords_and_codes(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, _ = await enrol(client, "olga")
            stranger = Browser(client.web)
            words = {(await stranger.post("/sign-in", {"name": name, "password": "wrong password 1"})).text for name in ("olga", "otto", "nobody")}
            assert len(words) == 1
            # Without the password there is no code step
            assert (await code_step(stranger, phone.code())).status_code == 400
            assert (await code_step(stranger, phone.code())).json() == {"error": "Sign in again"}
            await later(client)
            browser, _ = await password_step(client)
            assert {(await code_step(browser, bad)).json()["error"] for bad in ("000000" if phone.code() != "000000" else "111111", "abcd-efgh")} == {"Wrong code"}
            # A form sent from elsewhere is refused, as everywhere
            assert (await browser.post("/sign-in/code", {"code": phone.code()}, Origin="https://evil.example")).status_code == 403
            await client.people._pool.execute("UPDATE dash_halves SET until = now() - interval '1 second'")
            assert (await code_step(browser, phone.code())).json() == {"error": "Sign in again"}
    asyncio.run(go())


def test_codes_share_the_tries_of_passwords(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, _ = await enrol(client, "olga")
            bad = "000000" if phone.code() != "000000" else "111111"
            where = {"X-Forwarded-For": "6.6.6.6"}
            statuses = []
            for _ in range(4):  # The password again between the codes doesn't start the count over
                browser, _ = await password_step(client, **where)
                statuses += [(await browser.post("/sign-in/code", {"code": bad}, **where)).status_code]
            browser, _ = await password_step(client, **where)
            statuses += [(await browser.post("/sign-in/code", {"code": bad}, **where)).status_code]
            assert statuses == [400] * people_module.TRIES
            assert (await browser.post("/sign-in/code", {"code": phone.code()}, **where)).status_code == 429
            assert (await Browser(client.web).post("/sign-in", {"name": "olga", "password": PASSWORD}, **where)).status_code == 429
            # From elsewhere it still works, and a right code starts over
            browser, _ = await password_step(client, **{"X-Forwarded-For": "1.2.3.4"})
            assert (await browser.post("/sign-in/code", {"code": phone.code()}, **{"X-Forwarded-For": "1.2.3.4"})).status_code == 200
    asyncio.run(go())


def test_guessing_from_many_addresses_ends_app_codes(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, codes = await enrol(client, "olga")
            bad = "000000" if phone.code() != "000000" else "111111"
            browser, _ = await password_step(client)
            for n in range(people_module.WRONG_CODES):
                await client.people._pool.execute("DELETE FROM dash_tries")  # As after a wait, from another address
                assert (await code_step(browser, bad)).json() == {"error": "Wrong code"}
            await client.people._pool.execute("DELETE FROM dash_tries")
            answer = await code_step(browser, phone.code())
            assert answer.status_code == 400 and "Too many wrong codes" in answer.json()["error"]
            assert await actions(client, "factor.blocked") == [("olga", "factor.blocked", "olga")]
            assert (await code_step(browser, codes[0])).status_code == 200  # A recovery code can't be guessed, so it still works
            await later(client)
            browser, _ = await password_step(client)
            assert (await code_step(browser, phone.code())).status_code == 200
    asyncio.run(go())


def test_each_code_works_once(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, codes = await enrol(client, "olga")
            code = phone.code()
            first, _ = await password_step(client)
            assert (await code_step(first, code)).status_code == 200
            second, _ = await password_step(client)
            for used in (code, phone.code(-1)):  # Nor one of a step before
                assert (await code_step(second, used)).status_code == 400
            assert (await code_step(second, phone.code(1))).status_code == 200
            # Recovery codes, also as somebody may type them
            third, _ = await password_step(client)
            assert (await code_step(third, f" {codes[0].upper().replace('-', ' ')} ")).status_code == 200
            fourth, _ = await password_step(client)
            assert (await code_step(fourth, codes[0])).status_code == 400
            assert (await third.get("/me")).json()["factor"]["left"] == 9
            assert await actions(client, "factor.recovery") == [("olga", "factor.recovery", "olga")]
    asyncio.run(go())


@pytest.mark.parametrize("kind", ["app", "recovery"])
def test_one_code_at_two_copies_at_once(postgres, kind):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, codes = await enrol(client, "olga")
            copies = [client.people, People(client.people._pool, RAW)]
            halves = [(await copy.sign_in("olga", PASSWORD, f"10.0.0.{n}"))[0] for n, copy in enumerate(copies * 2)]
            code = phone.code() if kind == "app" else codes[0]
            got = await asyncio.gather(*(copy.sign_in_code(half, code, f"10.0.0.{n}") for n, (copy, half) in enumerate(zip(copies * 2, halves))),
                                       return_exceptions=True)
            assert sum(isinstance(one, str) for one in got) == 1 and all(isinstance(one, (str, Wrong)) for one in got), got
    asyncio.run(go())


def test_guesses_at_the_same_time_are_all_counted(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, _ = await enrol(client, "olga")
            bad = "000000" if phone.code() != "000000" else "111111"
            half = (await client.people.sign_in("olga", PASSWORD, "1.1.1.1"))[0]
            got = await asyncio.gather(*(client.people.sign_in_code(half, bad, "1.1.1.1") for _ in range(20)), return_exceptions=True)
            # Never more than the limit are looked at. When they all arrive at once, it can be none
            looked = sum(type(one) is Wrong for one in got)
            assert looked <= people_module.TRIES and looked + sum(isinstance(one, TooMany) for one in got) == 20, got
            assert await client.people._pool.fetchval("SELECT wrong FROM dash_factors WHERE name = 'olga'") == looked
    asyncio.run(go())


def _everything(run):
    return [*_requests(run, run), ("POST", "/password", {"old": PASSWORD, "new": "another long password"}, None),
            ("POST", "/factor/codes", {"password": PASSWORD, "code": "000000"}, None), ("POST", "/factor/remove", {"password": PASSWORD, "code": "000000"}, None)]


async def refused(browser, run):
    for method, path, body, _ in _everything(run):
        if path == "/me":
            continue
        answer = await (browser.get(path) if method == "GET" else browser.post(path, body))
        assert answer.status_code == 403 and answer.json()["setup"] is True, (method, path, answer.text)
    me = (await browser.get("/me")).json()
    assert me["factor"]["setup"] is True and me["rights"] == [] and set(me) == {"name", "role", "rights", "idle_minutes", "factor"}


def test_required_nothing_before_it_is_set_up(postgres):
    async def go():
        async with dashboard(postgres, **REQUIRED) as client:
            run = (await client.start())["id"]
            for name in ("olga", "otto"):
                await refused(client.who[name], run)
            vera = client.who["vera"]  # Reads no text, so she doesn't have to
            assert (await vera.get("/report")).status_code == 200
            assert not (await client.service.records.switches()) and (await client.get(run, wait=0)).json()["status"] == "waiting_for_approval"
            assert not await actions(client, "run.read", "run.approve", "switch", "password.change")
            # A setup that was left too long doesn't count
            late = Phone((await client.who["otto"].post("/factor/setup", {"password": PASSWORD})).json()["secret"])
            await client.people._pool.execute("UPDATE dash_factors SET until = now() - interval '1 second'")
            assert (await client.who["otto"].post("/factor/confirm", {"code": late.code()})).status_code == 400
            await enrol(client, "olga")
            assert (await client.who["olga"].get("/people")).status_code == 200
            # Vera gets the right to read text: the sign-in that she has is held back at once
            await client.who["olga"].post("/people/change", {"name": "vera", "role": "viewer", "see_text": True, "active": True})
            await refused(vera, run)
            await client.who["olga"].post("/people/change", {"name": "vera", "role": "viewer", "see_text": False, "active": True})
            assert (await vera.get("/report")).status_code == 200
            # Or an owner's role, also without the right to read text
            await client.who["olga"].post("/people/change", {"name": "vera", "role": "owner", "see_text": False, "active": True})
            await refused(vera, run)
            # Removing one's own: at once back to setting up
            phone = Phone((await vera.post("/factor/setup", {"password": PASSWORD})).json()["secret"])
            assert (await vera.post("/factor/confirm", {"code": phone.code()})).status_code == 200
            await later(client)
            assert (await vera.post("/factor/remove", {"password": PASSWORD, "code": phone.code()})).status_code == 200
            await refused(vera, run)
    asyncio.run(go())


def test_required_counts_for_sign_ins_from_before(postgres):
    async def go():
        async with dashboard(postgres) as client:
            old = {name: dict(client.who[name].http.cookies) for name in NAMES}
        async with running(postgres, clean=False, dashboard_url=HOME, **REQUIRED) as client:
            web = client.http._transport.app
            for name, status in (("olga", 403), ("otto", 403), ("vera", 200)):
                browser = Browser(web)
                browser.http.cookies.update(old[name])
                assert (await browser.get("/report")).status_code == status, name
    asyncio.run(go())


def test_a_sign_in_without_a_code_ends_once_there_is_a_factor(postgres):
    """Made while the key was taken away, or by the version before, which doesn't know of codes."""
    async def go():
        async with dashboard(postgres, **ON) as client:
            await enrol(client, "olga")
        async with running(postgres, clean=False, dashboard_url=HOME) as client:
            browser = Browser(client.http._transport.app)
            assert (await browser.post("/sign-in", {"name": "olga", "password": PASSWORD})).json() == {"ok": True}
            cookies = dict(browser.http.cookies)
        async with running(postgres, clean=False, dashboard_url=HOME, **ON) as client:
            browser = Browser(client.http._transport.app)
            browser.http.cookies.update(cookies)
            assert (await browser.get("/me")).status_code == 401
    asyncio.run(go())


def test_two_sign_ins_set_up_at_once(postgres):
    async def go():
        async with dashboard(postgres, **REQUIRED) as client:
            mine, other = client.who["olga"], Browser(client.web)
            assert (await other.post("/sign-in", {"name": "olga", "password": PASSWORD})).status_code == 200
            first = Phone((await mine.post("/factor/setup", {"password": PASSWORD})).json()["secret"])
            second = Phone((await other.post("/factor/setup", {"password": PASSWORD})).json()["secret"])
            # The first one is told to start again, and can't end up with the other's secret thinking it's theirs
            for phone in (first, second):
                answer = await mine.post("/factor/confirm", {"code": phone.code()})
                assert answer.status_code == 400 and "Start again" in answer.json()["error"]
            done = await asyncio.gather(other.post("/factor/confirm", {"code": second.code()}), other.post("/factor/confirm", {"code": second.code()}))
            assert sorted(one.status_code for one in done)[0] == 200 and sum(one.status_code == 200 for one in done) == 1
            assert (await mine.get("/me")).status_code == 401
    asyncio.run(go())


def test_a_new_password_by_invitation_keeps_the_factor(postgres):
    async def go():
        async with dashboard(postgres, **REQUIRED) as client:
            olga = client.who["olga"]
            await enrol(client, "olga")
            phone, _ = await enrol(client, "otto")
            link = (await olga.post("/people/invite", {"name": "otto"})).json()["link"]
            browser = Browser(client.web)
            answer = await browser.post("/join", {"invite": link.split("#join=")[1], "password": PASSWORD})
            assert answer.json() == {"ok": True, "code": True} and (await browser.get("/me")).status_code == 401
            assert (await code_step(browser, phone.code())).status_code == 200
    asyncio.run(go())


def test_own_codes_and_removal_need_password_and_code(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            olga = client.who["olga"]
            phone, codes = await enrol(client, "olga")
            other, _ = await password_step(client)
            assert (await code_step(other, codes[9])).status_code == 200
            code = phone.code()
            bad = "000000" if code != "000000" else "111111"
            for path in ("/factor/codes", "/factor/remove"):
                await later(client)
                wrong = [await olga.post(path, {"password": password, "code": given}) for password, given in (("not the password", code), (PASSWORD, bad))]
                assert {(one.status_code, one.text) for one in wrong} == {(400, '{"error":"Wrong password or code"}')}
                assert (await olga.post(path, {"password": PASSWORD})).status_code == 422
            await later(client)
            # A wrong password doesn't use the code up
            assert (await olga.post("/factor/codes", {"password": "not the password", "code": code})).status_code == 400
            new = (await olga.post("/factor/codes", {"password": PASSWORD, "code": code})).json()["codes"]
            assert len(set(new)) == 10 and not set(new) & set(codes)
            await later(client)
            assert (await olga.post("/factor/remove", {"password": PASSWORD, "code": codes[1]})).status_code == 400  # An old one
            assert (await olga.post("/factor/remove", {"password": PASSWORD, "code": new[0]})).status_code == 200
            assert (await olga.get("/me")).json()["factor"]["on"] is False and (await other.get("/me")).status_code == 401
            assert (await Browser(client.web).post("/sign-in", {"name": "olga", "password": PASSWORD})).json() == {"ok": True}
            assert [line[1] for line in await actions(client, "factor.codes", "factor.remove")] == ["factor.remove", "factor.codes"]
    asyncio.run(go())


def test_an_owner_removes_anothers(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            olga, otto, vera = client.who["olga"], client.who["otto"], client.who["vera"]
            phone, codes = await enrol(client, "olga")
            await enrol(client, "otto")
            body = {"name": "otto", "password": PASSWORD}
            for browser in (otto, vera):
                assert (await browser.post("/people/factor/remove", {**body, "name": "olga"})).status_code == 403
            # A sign-in that somebody stole isn't enough
            for given in ({}, {"code": "000000" if phone.code() != "000000" else "111111"}, {"code": phone.code(), "password": "not the password"}):
                assert (await olga.post("/people/factor/remove", {**body, **given})).status_code == 400
            assert (await olga.post("/people/factor/remove", {**body, "name": "olga", "code": codes[0]})).status_code == 400
            assert [one["factor"] for one in (await olga.get("/people")).json()["people"]] == [True, True, False]
            invite = await client.people.invite_again("otto")
            half = (await client.people._pool.fetchval("SELECT count(*) FROM dash_halves WHERE name = 'otto'"))
            await later(client)
            assert (await olga.post("/people/factor/remove", {**body, "code": phone.code()})).status_code == 200 and half == 0
            assert (await otto.get("/me")).status_code == 401
            # The invitation that was open would now be enough by itself, so it ended too
            with pytest.raises(Wrong):
                await client.people.join(invite, PASSWORD)
            assert await actions(client, "factor.remove") == [("olga", "factor.remove", "otto")]
            assert (await olga.post("/people/factor/remove", {**body, "code": codes[0]})).status_code == 400  # Nothing to remove
    asyncio.run(go())


def test_a_removal_ends_a_code_step_that_is_open(postgres):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, codes = await enrol(client, "otto")
            browser, _ = await password_step(client, "otto")
            await client.people.factor_remove("otto", "command-line")
            for code in (phone.code(), codes[0]):
                assert (await code_step(browser, code)).status_code == 400
            assert (await client.who["otto"].get("/me")).status_code == 401
    asyncio.run(go())


def test_a_changed_key(postgres, caplog):
    async def go():
        async with dashboard(postgres, **ON) as client:
            phone, codes = await enrol(client, "olga")
        async with running(postgres, clean=False, dashboard_url=HOME, dashboard_factor_key="n" * 43) as client:
            client.web, client.people = client.http._transport.app, client.http._transport.app.state.people
            browser, _ = await password_step(client)
            assert (await code_step(browser, phone.code())).json() == {"error": "Wrong code"}  # Never in without a code
            assert "can't be opened" in caplog.text and "olga" not in caplog.text
            assert (await code_step(browser, codes[0])).status_code == 200
            assert (await browser.post("/factor/remove", {"password": PASSWORD, "code": codes[1]})).status_code == 200
            assert (await browser.post("/factor/setup", {"password": PASSWORD})).status_code == 200
    asyncio.run(go())


def test_people_from_the_app_need_no_code_and_nobody_else_gets_in_that_way(postgres):
    async def go():
        async with dashboard(postgres, **REQUIRED, dashboard_from_app="operator") as client:
            await enrol(client, "olga")
            ask = {"user_id": "olga", "role": "operator"}
            link = (await client.http.post("/v1/dashboard-links", json=ask)).json()["url"].split("#enter=")[1]
            browser = Browser(client.web)
            assert (await browser.post("/enter", {"link": link})).status_code == 200
            me = (await browser.get("/me")).json()
            assert me["name"].startswith("app:") and "factor" not in me and (await browser.get("/report")).status_code == 200
            # It's another person than the one with the password, and can't get a password or a factor
            assert me["name"] != "olga" and me["role"] == "operator"
            assert (await browser.post("/factor/setup", {"password": PASSWORD})).status_code == 400
            assert (await browser.post("/people/factor/remove", {"name": "olga", "password": PASSWORD})).status_code == 403
            assert (await client.who["olga"].post("/people/invite", {"name": me["name"]})).status_code == 400
    asyncio.run(go())


def test_every_route_but_the_open_ones_needs_a_sign_in_and_the_factor(postgres):
    """A new route is covered without anybody thinking of it."""
    from agent_service.dashboard.web import OPEN, SET_UP

    async def go():
        async with dashboard(postgres, **REQUIRED) as client:
            inner = next(route.app for route in client.web.routes if getattr(route, "path", "") == "/dashboard")
            stranger, olga = Browser(client.web), client.who["olga"]
            routes = [(route.path, method) for route in inner.routes for method in route.methods]
            assert {path for path, _ in routes} >= OPEN | SET_UP
            for path, method in routes:
                address = f"/dashboard{path.replace('{id}', 'x').replace('{file}', 'x')}"
                head = {"Origin": HOME, "X-Dashboard": "1", "Content-Type": "application/json"}
                for browser, expected in ((stranger, 401), (olga, 403)):
                    if path in OPEN or (browser is olga and path in SET_UP):
                        continue
                    answer = await browser.http.request(method, address, headers=head, content="{}" if method == "POST" else None)
                    assert answer.status_code == expected, (method, path, answer.text)
    asyncio.run(go())


def command(database, *words, key=None):
    env = {name: value for name, value in os.environ.items() if not name.startswith("AGENTS_")}
    env.update({"AGENTS_DATABASE_URL": database, **({"AGENTS_DASHBOARD_FACTOR_KEY": key} if key else {})})
    return subprocess.run([sys.executable, "-W", "ignore", "-m", "agent_service.dashboard.people", *words], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def test_the_command_line_removes_the_last_owners(postgres):
    async def go():
        async with dashboard(postgres, **REQUIRED) as client:
            await enrol(client, "olga")
            done = command(postgres, "remove-factor", "olga")  # It needs neither the key nor the address
            assert done.returncode == 0 and "Removed" in done.stdout, done.stderr
            assert command(postgres, "remove-factor", "olga").returncode != 0
            assert (await client.who["olga"].get("/me")).status_code == 401
            assert await actions(client, "factor.remove") == [("command-line", "factor.remove", "olga")]
    asyncio.run(go())


BEFORE = "c634dbd"  # The version before the second factor


def test_from_the_version_before_and_back(postgres, tmp_path):
    """The older version's own tables, filled by it. Then this one, with nothing new set. Then the older one again."""
    archive = subprocess.run(["git", "-C", ROOT, "archive", BEFORE, "packages/python/src", "agent_service"], capture_output=True)
    if archive.returncode:
        pytest.skip("The older version isn't in this checkout")
    subprocess.run(["tar", "-x", "-C", tmp_path], input=archive.stdout, check=True)
    old = f"""
import asyncio
from agent_service.dashboard.people import People
from multipaas.engine.store import PostgresStore
async def go():
    store = PostgresStore({postgres!r})
    await store.open()
    people = People(store._pool)
    await people.open()
    if not await store._pool.fetchval("SELECT 1 FROM dash_people WHERE name = 'ada'"):
        await people.join(await people.add("ada", "owner"), {PASSWORD!r})
    secret = await people.sign_in("ada", {PASSWORD!r}, "1.1.1.1")
    assert (await people.who(secret))["name"] == "ada" and await people.broken() is None
    print(secret)
    await store.close()
asyncio.run(go())
"""

    def before():
        env = {**os.environ, "PYTHONPATH": f"{tmp_path}{os.pathsep}{tmp_path / 'packages/python/src'}"}
        done = subprocess.run([sys.executable, "-W", "ignore", "-c", old], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    async def clean():
        async with running(postgres):
            pass
        async with dashboard(postgres) as client:
            await client.people._pool.execute("DROP TABLE dash_enter, dash_halves, dash_factors, dash_sessions, dash_people, dash_tries, dash_settings, dash_record")

    asyncio.run(clean())
    session = before()

    async def now(**more):
        async with running(postgres, clean=False, dashboard_url=HOME, **more) as client:
            client.web, client.people = client.http._transport.app, client.http._transport.app.state.people
            old_one, new_one = Browser(client.web), Browser(client.web)
            old_one.http.cookies.set("multipaas-local", session)
            assert (await old_one.get("/me")).status_code == 200  # A sign-in of before still counts
            assert (await new_one.post("/sign-in", {"name": "ada", "password": PASSWORD})).json() == {"ok": True}
            assert await client.people.broken() is None

    async def turn_on():
        async with running(postgres, clean=False, dashboard_url=HOME, **ON) as client:
            client.web, client.people = client.http._transport.app, client.http._transport.app.state.people
            client.who = {"ada": Browser(client.web)}
            await client.who["ada"].post("/sign-in", {"name": "ada", "password": PASSWORD})
            await enrol(client, "ada")

    asyncio.run(now())
    asyncio.run(turn_on())
    assert before()  # Rolled back: it starts on the same database, and asks for no code
