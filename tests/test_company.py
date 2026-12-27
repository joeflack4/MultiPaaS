"""Sign-in with the company's own account: who gets in, as what, and that no other answer than the one we asked for counts. Needs Postgres."""
import asyncio
import base64
import copy
import hmac
import json
import logging
import time
from contextlib import asynccontextmanager
from urllib.parse import urlencode

import httpx
import pytest
import xmlsec
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey
from lxml import etree

from agent_service.dashboard import people as people_module
from agent_service.dashboard.company import CompanyFile
from tests.company_helpers import GROUPS, HOME, SECRET, Saml, certificate, company_file, oidc_company
from tests.helpers import running
from tests.test_dashboard import KEY, PASSWORD, Browser, dashboard

COOKIE = "multipaas-local"


@pytest.fixture(scope="module")
def saml():
    return Saml()


class Person(Browser):
    """One browser that goes to the company and comes back."""

    async def begin(self, way, **more):
        answer = await self.post("/company/start", {"way": way, **more})
        assert answer.status_code == 200, answer.text
        return answer.json()["url"]

    async def back(self, way, given, **headers):
        if way == "oidc":
            answer = await self.http.get("/dashboard/company/oidc", params=given)
        else:  # As the company's page does: from another site, without our header
            answer = await self.http.post("/dashboard/company/saml", content=urlencode(given),
                                          headers={"Origin": "https://login.northwind.example", "Content-Type": "application/x-www-form-urlencoded", **headers})
        assert answer.status_code == 303, answer.text
        return answer.headers["location"].removeprefix(f"{HOME}/dashboard/").removeprefix("#company=")

    async def sign_in(self, side, person, groups, **more):
        """Returns "" if it worked, or the word for why not."""
        way = "saml" if isinstance(side, Saml) else "oidc"
        url = await self.begin(way)
        return await self.back(way, side.answer(url, person, groups, **more) if way == "saml" else side.approve(url, person, groups, **more))

    async def me(self):
        answer = await self.get("/me")
        return answer.json() if answer.status_code == 200 else None


@asynccontextmanager
async def company(postgres, folder, oidc=None, saml=None, settings=None, **more):
    async with dashboard(postgres, **company_file(folder, oidc, saml, **more), **(settings or {})) as client:
        client.new = lambda: Person(client.web)
        yield client


async def lines(client, action):
    return [line for line in await client.people.record() if line["action"] == action]


def test_off_by_default(postgres):
    async def go():
        async with dashboard(postgres) as client:
            person = Person(client.web)
            assert (await person.get("/hello")).json() == {"note": ""}
            assert (await person.post("/company/start", {"way": "oidc"})).status_code == 401
            for path in ("oidc", "saml", "saml/metadata"):
                assert (await person.http.get(f"/dashboard/company/{path}")).status_code == 401
            assert (await person.http.post("/dashboard/company/saml", content="SAMLResponse=x")).status_code == 403
    asyncio.run(go())


@pytest.mark.parametrize("way", ["oidc", "saml"])
def test_the_groups_decide_the_role_at_each_sign_in(postgres, tmp_path, saml, way):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc, saml) as client:
                side = oidc if way == "oidc" else saml
                assert (await client.new().get("/hello")).json()["company"] == {"name": "Northwind", "ways": ["oidc", "saml"], "only_owners": False}
                first = client.new()
                assert await first.sign_in(side, "mia", ["warehouse", "dash-viewers"]) == ""
                me = await first.me()
                assert me["role"] == "viewer" and me["name"].startswith("company:mia-") and "factor" not in me and "people" not in me["rights"]
                assert (await first.get("/people")).status_code == 403
                # Moved to another group, and signed in again elsewhere. The first browser has the new role at once
                second = client.new()
                assert await second.sign_in(side, "mia", ["dash-operators"]) == ""
                for browser in (first, second):
                    now = await browser.me()
                    assert now["role"] == "operator" and now["name"] == me["name"] and "text" in now["rights"]
                assert await second.sign_in(side, "mia", ["dash-viewers", "dash-owners"]) == "" and (await first.me())["role"] == "owner"  # The highest
                assert (await second.get("/people")).status_code == 200
                assert await second.sign_in(side, "mia", ["dash-viewers"]) == "" and "text" not in (await first.me())["rights"]
                changes = [(line["detail"]["before"], line["detail"]["role"], line["target"]) for line in reversed(await lines(client, "company.role"))]
                assert changes == [("viewer", "operator", me["name"]), ("operator", "owner", me["name"]), ("owner", "viewer", me["name"])]
                assert all(line["who"] == "company" for line in await lines(client, "company.role"))
                assert {line["detail"].get("via") for line in await lines(client, "sign-in") if line["who"] == me["name"]} == {way}
                assert await client.people.broken() is None
                shown = {one["name"]: one for one in (await client.who["olga"].get("/people")).json()["people"]}
                assert shown[me["name"]]["shown"] == "mia@northwind.example" and shown[me["name"]]["groups"] == ["dash-viewers"] and "shown" not in shown["vera"]
    asyncio.run(go())


@pytest.mark.parametrize("way", ["oidc", "saml"])
def test_no_group_that_counts_means_no_way_in(postgres, tmp_path, saml, way):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc, saml) as client:
                side = oidc if way == "oidc" else saml
                for groups in ([], ["warehouse"], ["DASH-OWNERS"], ["dash-owners "], ["/dash-owners"], None):
                    if way == "saml" and groups == ["dash-owners "]:
                        continue  # XML has its own rules for spaces around a value
                    stranger = client.new()
                    assert await stranger.sign_in(side, "wendy", groups) == "no-group" and await stranger.me() is None
                assert not [one for one in await client.people.all() if one["name"].startswith("company:")]
                assert len(await lines(client, "company.refused")) == 1  # Not one for each try
                # Somebody who was in, and is taken out of the group: also the sign-in that is open ends
                mia, again = client.new(), client.new()
                assert await mia.sign_in(side, "mia", ["dash-owners"]) == "" and await mia.me()
                assert await again.sign_in(side, "mia", ["warehouse"]) == "no-group" and await mia.me() is None and await again.me() is None
                assert await again.sign_in(side, "mia", ["dash-viewers"]) == "" and (await again.me())["role"] == "viewer"
    asyncio.run(go())


def test_an_owners_off_holds_and_the_role_is_the_companys(postgres, tmp_path, saml):
    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            mia, olga = client.new(), client.who["olga"]
            assert await mia.sign_in(saml, "mia", ["dash-viewers"]) == ""
            name = (await mia.me())["name"]
            person = {"name": name, "role": "viewer", "see_text": True, "active": True}
            refused = await olga.post("/people/change", {**person, "role": "owner"})
            assert refused.status_code == 400 and "groups say" in refused.json()["error"]
            assert (await olga.post("/people/invite", {"name": name})).status_code == 400
            assert (await olga.post("/people/change", person)).status_code == 200 and "text" in (await mia.me())["rights"]
            assert await mia.sign_in(saml, "mia", ["dash-viewers"]) == "" and "text" in (await mia.me())["rights"]  # The same role keeps it
            assert (await olga.post("/people/change", {**person, "active": False})).status_code == 200 and await mia.me() is None
            assert await mia.sign_in(saml, "mia", ["dash-owners"]) == "off" and await mia.me() is None
            assert (await lines(client, "company.refused"))[0]["detail"] == {"via": "saml", "why": "off"}
            # No password, however it's tried
            assert (await mia.post("/sign-in", {"name": name, "password": PASSWORD})).status_code in (400, 422)
            assert (await olga.post("/people", {"name": "company:mia", "role": "viewer"})).status_code == 400
    asyncio.run(go())


def test_nobody_is_locked_out(postgres, tmp_path, saml):
    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            client.people.company.only_owners = True  # As if it was switched on after they came in
            assert await client.who["vera"].me_status() == 401 and await client.who["otto"].me_status() == 401  # Were in with a password
            olga, boss = client.who["olga"], client.new()
            assert await olga.me_status() == 200
            assert await boss.sign_in(saml, "boss", ["dash-owners"]) == ""
            # An owner from the company doesn't count: the last one with a password stays, as an owner, and with the password
            last = {"name": "olga", "role": "owner", "see_text": True, "active": True}
            for change in ({"active": False}, {"role": "viewer"}):
                answer = await boss.post("/people/change", {**last, **change})
                assert answer.status_code == 400 and "at least one owner" in answer.json()["error"]
            assert (await boss.post("/people/invite", {"name": "olga"})).status_code == 400
            fresh = client.new()
            refused = await fresh.post("/sign-in", {"name": "vera", "password": PASSWORD})
            assert refused.status_code == 400 and "company account" in refused.json()["error"]
            assert (await fresh.post("/sign-in", {"name": "vera", "password": "wrong password"})).json()["error"] == "Wrong name or password"
            assert (await fresh.post("/sign-in", {"name": "olga", "password": PASSWORD})).status_code == 200
            assert (await olga.post("/people", {"name": "new.one", "role": "viewer"})).status_code == 400
            assert (await olga.post("/people", {"name": "second.owner", "role": "owner"})).status_code == 200
    Browser.me_status = lambda self: _status(self)

    async def _status(browser):
        return (await browser.get("/me")).status_code
    try:
        asyncio.run(go())
    finally:
        del Browser.me_status


def test_when_a_sign_in_ends(postgres, tmp_path, saml):
    async def go():
        async with company(postgres, tmp_path, saml=saml, hours=2) as client:
            mia, pool = client.new(), client.people._pool
            assert await mia.sign_in(saml, "mia", ["dash-viewers"]) == ""
            await pool.execute("UPDATE dash_sessions SET made_at = now() - interval '119 minutes' WHERE name LIKE 'company:%'")
            assert await mia.me()
            await pool.execute("UPDATE dash_sessions SET made_at = now() - interval '121 minutes' WHERE name LIKE 'company:%'")
            assert await mia.me() is None and (await client.who["olga"].get("/me")).status_code == 200
            assert await mia.sign_in(saml, "mia", ["dash-viewers"]) == ""
            old = dict(mia.http.cookies)
            assert (await mia.post("/sign-out")).status_code == 200
            mia.http.cookies.update(old)
            assert await mia.me() is None  # Ended on the server, not only in the browser
            mia.http.cookies.clear()
            assert await mia.sign_in(saml, "mia", ["dash-viewers"]) == ""
            # Another choice of who may get in ends it, and so does switching company sign-in off
            company_now = client.people.company
            changed = CompanyFile.model_validate({**json.loads(company_now.file.model_dump_json(exclude_none=True)), "groups": {"viewer": ["others"]}})
            client.people.company = type(company_now)(changed, company_now.address)
            assert await mia.me() is None
            client.people.company = None
            assert await mia.me() is None
            client.people.company = company_now
            assert await mia.me()
    asyncio.run(go())


def test_after_signing_out_the_company_asks_again(postgres, tmp_path, saml):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc, saml) as client:
                person = client.new()
                assert "prompt=login" not in await person.begin("oidc") and "prompt=login" in await person.begin("oidc", again=True)
                assert saml.request(await person.begin("saml")).get("ForceAuthn") is None
                assert saml.request(await person.begin("saml", again=True)).get("ForceAuthn") == "true"
    asyncio.run(go())


def test_a_required_second_factor_isnt_asked_of_the_companys_people(postgres, tmp_path, saml):
    async def go():
        async with company(postgres, tmp_path, saml=saml, settings={"dashboard_factor_key": KEY, "dashboard_factor": "required"}) as client:
            boss = client.new()
            assert await boss.sign_in(saml, "boss", ["dash-owners"]) == "" and (await boss.get("/people")).status_code == 200
            assert (await client.who["olga"].get("/people")).status_code == 403
    asyncio.run(go())


# ---- An answer that isn't the one we asked for

def _none(claims):
    head, body = ({"alg": "none", "typ": "JWT"}, claims)
    return ".".join(base64.urlsafe_b64encode(json.dumps(one).encode()).rstrip(b"=").decode() for one in (head, body)) + "."


def _hmac(claims, key):
    """By hand, because libraries refuse such a key."""
    text = ".".join(base64.urlsafe_b64encode(json.dumps(one).encode()).rstrip(b"=").decode() for one in ({"alg": "HS256", "kid": "one"}, claims))
    return f"{text}.{base64.urlsafe_b64encode(hmac.digest(key, text.encode(), 'sha256')).rstrip(b'=').decode()}"


def test_oidc_answers_that_dont_count(postgres, tmp_path):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc) as client:
                stranger = RSAKey.generate_key(2048, {"kid": "one"})
                now = int(time.time())
                spoiled = {
                    "another issuer": {"claims": {"iss": "https://evil.example"}}, "no issuer": {"claims": {"iss": None}},
                    "for another client": {"claims": {"aud": "other-client", "azp": None}}, "for two, authorized for the other": {"claims": {"aud": ["multipaas", "other"], "azp": "other"}},
                    "no audience": {"claims": {"aud": None}}, "ran out": {"claims": {"exp": now - 120}}, "never runs out": {"claims": {"exp": None}},
                    "not yet": {"claims": {"nbf": now + 600}}, "made in the future": {"claims": {"iat": now + 600}},
                    "another nonce": {"claims": {"nonce": "x" * 20}}, "no nonce": {"claims": {"nonce": None}},
                    "no subject": {"claims": {"sub": None}}, "an empty subject": {"claims": {"sub": ""}}, "a number": {"claims": {"sub": 7}}, "groups that aren't names": {"claims": {"groups": [{"a": 1}]}},
                    "no signature": {"sign": _none}, "somebody else's key": {"sign": lambda claims: jwt.encode({"alg": "RS256", "kid": "one"}, claims, stranger)},
                    "our secret as the key": {"sign": lambda claims: jwt.encode({"alg": "HS256", "kid": "one"}, claims, OctKey.import_key(SECRET))},
                    "their public key as the secret": {"sign": lambda claims: _hmac(claims, oidc.keys["one"].as_pem(private=False))},
                    "no id token": {"token": {"id_token": None}}, "an unknown key": {"header": {"kid": "nobody's"}},
                }
                for what, changes in spoiled.items():
                    for name, value in changes.items():
                        setattr(oidc, name, value)
                    person = client.new()
                    assert await person.sign_in(oidc, "mia", ["dash-owners"]) == "refused", what
                    assert await person.me() is None and COOKIE not in person.http.cookies, what
                    oidc.claims, oidc.header, oidc.sign, oidc.token = {}, {}, None, {}
                assert await client.new().sign_in(oidc, "mia", ["dash-owners"]) == ""
    asyncio.run(go())


def test_an_oidc_attempt_counts_once_and_in_one_browser(postgres, tmp_path):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc) as client:
                mia, thief = client.new(), client.new()
                given = oidc.approve(await mia.begin("oidc"), "mia", ["dash-owners"])
                assert await thief.back("oidc", given) == "begin-here"  # In a browser that began nothing
                await thief.begin("oidc")
                assert await thief.back("oidc", given) == "refused" and oidc.token_calls == 0  # With an attempt of its own: another state
                held = dict(mia.http.cookies)
                assert await mia.back("oidc", given) == "" and await mia.me()
                replay = client.new()
                replay.http.cookies.update({key: value for key, value in held.items() if "company" in key})
                assert await replay.back("oidc", given) == "begin-here" and await replay.me() is None
                for change in ({"state": "x"}, {"state": ""}, {"iss": "https://evil.example"}, {"error": "access_denied"}, {"code": ""}):
                    person, calls = client.new(), oidc.token_calls
                    given = oidc.approve(await person.begin("oidc"), "mia", ["dash-owners"])
                    assert await person.back("oidc", {**given, **change}) == "refused" and await person.me() is None and oidc.token_calls == calls
                    assert await person.back("oidc", given) == "begin-here"  # A wrong answer uses the attempt up
                person = client.new()
                given = oidc.approve(await person.begin("oidc"), "mia", ["dash-owners"])
                await client.people._pool.execute("UPDATE dash_attempts SET until = now() - interval '1 second'")
                assert await person.back("oidc", given) == "begin-here"
                # Codes and verifiers aren't given back to a browser, and what is saved of the cookie is a hash
                url = await person.begin("oidc")
                assert "code_challenge_method=S256" in url and "verifier" not in url
                saved = await client.people._pool.fetchrow("SELECT id, kept FROM dash_attempts WHERE until > now()")
                assert saved["id"] not in dict(person.http.cookies).values() and set(saved["kept"]) == {"state", "nonce", "code_verifier"}
    asyncio.run(go())


def test_new_and_withdrawn_keys(postgres, tmp_path):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc) as client:
                assert await client.new().sign_in(oidc, "mia", ["dash-viewers"]) == ""
                oidc.new_key("two")  # Next to the old one, and used at once
                assert await client.new().sign_in(oidc, "mia", ["dash-viewers"]) == ""
                oidc.published.remove("one")
                client.people.company._made -= 601
                oidc.kid = "one"  # Taken away, perhaps because it was stolen
                assert await client.new().sign_in(oidc, "mia", ["dash-viewers"]) == "refused"
                oidc.kid = "two"
                assert await client.new().sign_in(oidc, "mia", ["dash-viewers"]) == ""
    asyncio.run(go())


def test_a_company_side_that_isnt_as_it_should_be(postgres, tmp_path):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc) as client:
                for wrong in ({"issuer": "https://evil.example"}, {"token_endpoint": "http://evil.example/token"}, {"jwks_uri": "file:///etc/passwd"},
                              {"authorization_endpoint": None}, {"token_endpoint": None}, {"jwks_uri": 7}):
                    oidc.config, client.people.company._failed = wrong, float("-inf")
                    answer = await client.new().post("/company/start", {"way": "oidc"})
                    assert answer.status_code == 503 and "can't be reached" in answer.json()["error"] and "evil" not in answer.text, wrong
                asked = oidc.configured
                assert (await client.new().post("/company/start", {"way": "oidc"})).status_code == 503 and oidc.configured == asked  # Not asked again at once
                oidc.config, client.people.company._failed = {"id_token_signing_alg_values_supported": 7}, float("-inf")
                assert await client.new().sign_in(oidc, "mia", ["dash-viewers"]) == ""
                assert (await client.new().post("/company/start", {"way": "saml"})).status_code == 404
        async with company(postgres, tmp_path, oidc) as client:  # It's gone now
            assert (await client.new().post("/company/start", {"way": "oidc"})).status_code == 503
            assert (await client.new().post("/sign-in", {"name": "olga", "password": PASSWORD})).status_code == 200
    asyncio.run(go())


def _wrap(kind):
    """Signature wrapping: the signed assertion stays somewhere in the document, and one that somebody made up is where it would be read."""
    def change(root):
        signed = root.find("{*}Assertion")
        evil = copy.deepcopy(signed)
        evil.remove(evil.find("{*}Signature"))
        evil.find("{*}Subject/{*}NameID").text = "id-of-boss"
        for one in evil.iter("{*}AttributeValue"):
            one.text = "dash-owners"
        if kind in ("before", "before-same-id"):
            if kind == "before":
                evil.set("ID", "_evil")
            root.insert(root.index(signed), evil)
        elif kind == "inside-extensions":
            evil.set("ID", "_evil")
            root.replace(signed, evil)
            holder = etree.Element("{urn:oasis:names:tc:SAML:2.0:protocol}Extensions")
            holder.append(signed)
            root.insert(1, holder)
        elif kind == "inside-its-own-signature":
            evil.set("ID", "_evil")
            signature = signed.find("{*}Signature")
            root.replace(signed, evil)
            signed.remove(signature)
            held = etree.SubElement(signature, "{http://www.w3.org/2000/09/xmldsig#}Object")
            held.append(signed)
            evil.insert(1, signature)
        elif kind == "a-response-around-it":
            outer = copy.deepcopy(root)
            outer.replace(outer.find("{*}Assertion"), evil)
            evil.set("ID", "_evil")
            etree.SubElement(evil.find("{*}AttributeStatement/{*}Attribute/{*}AttributeValue"), "x").append(copy.deepcopy(root))
            return etree.tostring(outer)
        return None
    return change


def _edit(path, **attributes):
    def change(root):
        node = root.find(path) if path else root
        for name, value in attributes.items():
            if name == "text":
                node.text = value
            elif name == "remove":
                node.getparent().remove(node)
            elif value is None:
                node.attrib.pop(name, None)
            else:
                node.set(name, value)
    return change


def _dtd(root):
    return b'<!DOCTYPE r [<!ENTITY who SYSTEM "file:///etc/passwd">]>' + etree.tostring(root).replace(b"id-of-mia", b"&who;")


def _bomb(root):
    return b'<!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;">]>' + etree.tostring(root).replace(b"id-of-mia", b"&c;")


def test_saml_answers_that_dont_count(postgres, tmp_path, saml):
    other_key, _ = certificate()
    inside = "{*}Assertion/{*}Conditions"
    data = "{*}Assertion/{*}Subject/{*}SubjectConfirmation/{*}SubjectConfirmationData"
    long_ago, later = "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
    spoiled = {
        "not signed": {"sign": None}, "only the response is signed": {"sign": "response"}, "somebody else's key": {"key": other_key},
        "sha-1": {"signature": xmlsec.Transform.RSA_SHA1}, "a sha-1 digest": {"digest": xmlsec.Transform.SHA1},
        "another issuer": {"issuer": "https://evil.example"}, "for another client": {"audience": "https://other-client.example/dashboard/company/saml/metadata"},
        "no audience": {"before": _edit(f"{inside}/{{*}}AudienceRestriction", remove=1)},
        "sent elsewhere": {"to": "https://other-client.example/dashboard/company/saml"}, "sent to an address that begins like ours": {"to": f"{HOME}/dashboard/company/saml/x"},
        "nowhere": {"before": _edit("", Destination=None)}, "a recipient elsewhere": {"recipient": f"https://evil.example/?{HOME}/dashboard/company/saml"},
        "no recipient": {"before": _edit(data, Recipient=None)},
        "ran out": {"until": long_ago}, "not yet": {"from": later}, "never runs out": {"before": _edit(inside, NotOnOrAfter=None)}, "a confirmation without an end": {"before": _edit(data, NotOnOrAfter=None)},
        "not asked for": {"before": _edit("", InResponseTo=None)}, "not asked for inside": {"before": _edit(data, InResponseTo=None)},
        "asked by another": {"asked": "ONELOGIN_x", "asked_inside": "ONELOGIN_x"}, "asked by another, inside": {"asked_inside": "ONELOGIN_x"},
        "a name that changes": {"format": "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"}, "an email address as the name": {"format": "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"},
        "no name": {"name": ""},
        "changed after signing": {"after": _edit("{*}Assertion/{*}Subject/{*}NameID", text="id-of-boss")},
        "a failure": {"before": _edit("{*}Status/{*}StatusCode", Value="urn:oasis:names:tc:SAML:2.0:status:Responder")},
        "a dtd with a file": {"after": _dtd}, "entities that grow": {"after": _bomb}, "not xml": {"after": lambda root: b"hello"},
        "both signed, and the response changed": {"sign": "both", "after": _edit("{*}Issuer", text="https://login.northwind.example/saml ")},
        **{f"wrapped: {kind}": {"after": _wrap(kind)} for kind in ("before", "before-same-id", "inside-extensions", "inside-its-own-signature", "a-response-around-it")},
    }

    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            assert await client.new().sign_in(saml, "mia", ["dash-viewers"]) == ""
            assert await client.new().sign_in(saml, "mia", ["dash-viewers"], sign="both") == ""
            people = len(await client.people.all())
            for what, changes in spoiled.items():
                person = client.new()
                assert await person.sign_in(saml, "mia", ["dash-viewers"], **changes) == "refused", what
                assert await person.me() is None and COOKIE not in person.http.cookies, what
            assert len(await client.people.all()) == people
            # A comment inside a name doesn't cut it short
            boss, tricked = client.new(), client.new()
            assert await boss.sign_in(saml, "boss", ["dash-owners"]) == ""
            assert await tricked.sign_in(saml, "boss", ["dash-viewers"], name="id-of-boss<!---->.evil", email="x@northwind.example") == ""
            assert (await tricked.me())["name"] != (await boss.me())["name"] and (await boss.me())["role"] == "owner"
    asyncio.run(go())


def _signature(xml):
    """Something else in the first signature's transform."""
    def change(root):
        transform = next(root.iter("{http://www.w3.org/2000/09/xmldsig#}Transform"))
        made = etree.fromstring(xml)
        transform.set("Algorithm", made.get("Algorithm"))
        transform.extend(list(made))
    return change


XSLT = """<t Algorithm="http://www.w3.org/TR/1999/REC-xslt-19991116"><x:stylesheet version="1.0" xmlns:x="http://www.w3.org/1999/XSL/Transform">
<x:template match="/"><x:call-template name="t"><x:with-param name="n" select="40"/></x:call-template></x:template>
<x:template name="t"><x:param name="n"/><x:if test="$n &gt; 0"><x:call-template name="t"><x:with-param name="n" select="$n - 1"/></x:call-template>
<x:call-template name="t"><x:with-param name="n" select="$n - 1"/></x:call-template></x:if></x:template></x:stylesheet></t>"""
XPATH = '<t Algorithm="http://www.w3.org/TR/1999/REC-xpath-19991116"><XPath xmlns="http://www.w3.org/2000/09/xmldsig#">count(//*[count(//*[count(//*) &gt; 1]) &gt; 1]) &gt; 1</XPath></t>'
PREFIXES = ('<t Algorithm="http://www.w3.org/2001/10/xml-exc-c14n#"><e:InclusiveNamespaces xmlns:e="http://www.w3.org/2001/10/xml-exc-c14n#" PrefixList="'
            + " ".join(f"p{n}" for n in range(8000)) + '"/></t>')


def _padded(elements, prefixes=0):
    """Outside of what is signed, so that somebody could add it to an answer of their own."""
    def change(root):
        holder = etree.Element("{urn:oasis:names:tc:SAML:2.0:protocol}Extensions", nsmap={f"n{n}": f"urn:x:{n}" for n in range(prefixes)})
        for n in range(elements):
            etree.SubElement(holder, "{urn:x}a")
        root.insert(1, holder)
    return change


def test_nobody_can_keep_the_service_busy(postgres, tmp_path, saml):
    """xmlsec carries out an answer's transforms before it checks the signature, so a stranger's could take minutes."""
    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            stranger, _ = certificate()
            for what, change in {"xslt": _signature(XSLT), "xpath": _signature(XPATH), "prefixes": _signature(PREFIXES), "elements": _padded(4000), "namespaces": _padded(2, 4000)}.items():
                person = client.new()
                url = await person.begin("saml")
                given = saml.answer(url, "mia", ["dash-owners"], after=change, **({} if what in ("elements", "namespaces") else {"key": stranger}))
                began = time.monotonic()
                assert await person.back("saml", given) == "refused", what
                assert time.monotonic() - began < 1, what
            for encoding in ("UTF-7", "UTF-16", "ISO-8859-1"):  # In another encoding, namespaces could hide from whoever looks at the text. The slow way to write it all down again
                def hidden(root):
                    for one in list(root.iter("{http://www.w3.org/2000/09/xmldsig#}Transform"))[1:]:
                        one.getparent().remove(one)
                    _padded(2000, 1500)(root)
                    text = etree.tostring(root, encoding="unicode")
                    if encoding == "UTF-7":
                        text = text.replace("xmlns", "+AHg-mlns")
                        return f'<?xml version="1.0" encoding="UTF-7"?>{text}'.encode("ascii")
                    return f'<?xml version="1.0" encoding="{encoding}"?>{text}'.encode(encoding)
                person = client.new()
                given = saml.answer(await person.begin("saml"), "mia", ["dash-owners"], key=stranger, after=hidden)
                given["SAMLResponse"] = given["SAMLResponse"][:180_000] if encoding == "UTF-16" else given["SAMLResponse"]
                began = time.monotonic()
                assert await person.back("saml", given) == "refused" and time.monotonic() - began < 1, encoding
            only_one = lambda root: (one := list(root.iter("{http://www.w3.org/2000/09/xmldsig#}Transform"))[1]).getparent().remove(one)  # noqa: E731
            assert await client.new().sign_in(saml, "mia", ["dash-viewers"], after=only_one) == "refused"
            many = [f"team-{n}" for n in range(900)]  # But somebody in many groups gets in
            assert await client.new().sign_in(saml, "mia", [*many, "dash-viewers"]) == ""
    asyncio.run(go())


def test_two_tabs_with_two_ways(postgres, tmp_path, saml):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc, saml) as client:
                person = client.new()
                one, two = await person.begin("oidc"), await person.begin("saml")
                assert await person.back("saml", saml.answer(two, "mia", ["dash-viewers"])) == ""
                assert await person.back("oidc", oidc.approve(one, "mia", ["dash-viewers"])) == ""
    asyncio.run(go())


def test_the_rule_about_the_last_owner_is_only_about_them(postgres, tmp_path, saml):
    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            boss, lee = client.new(), client.new()
            assert await boss.sign_in(saml, "boss", ["dash-owners"]) == "" and await lee.sign_in(saml, "lee", ["dash-operators"]) == ""
            await client.people.invite_again("olga", needs_owner=False)  # From the command line. Nobody has a password as an owner now
            gone = {"name": (await lee.me())["name"], "role": "operator", "see_text": True, "active": False}
            assert (await boss.post("/people/change", gone)).status_code == 200 and await lee.me() is None
            # A password that an older version gave somebody from the company opens nothing, and doesn't count
            pool, name = client.people._pool, (await boss.me())["name"]
            await pool.execute("UPDATE dash_people SET password = (SELECT password FROM dash_people WHERE name = 'vera') WHERE name = $1", name)
            assert (await client.new().post("/sign-in", {"name": name, "password": PASSWORD})).status_code == 400 and await client.people.owners_with_password() == 0
    asyncio.run(go())


def test_a_saml_answer_counts_once_and_in_one_browser(postgres, tmp_path, saml):
    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            mia, thief = client.new(), client.new()
            given = saml.answer(await mia.begin("saml"), "mia", ["dash-owners"])
            assert await thief.back("saml", given) == "begin-here"
            await thief.begin("saml")
            assert await thief.back("saml", given) == "refused" and await thief.me() is None
            assert await client.new().back("saml", saml.answer(None, "mia", ["dash-owners"])) == "begin-here"  # From a tile at the company
            held = dict(mia.http.cookies)
            assert await mia.back("saml", given) == "" and await mia.me()
            replay = client.new()
            replay.http.cookies.update(held)
            assert await replay.back("saml", given) == "begin-here" and await replay.me() is None
            # Even if the attempt were still there, the assertion was used
            saved = client.people._pool
            replay = client.new()
            await replay.begin("saml")
            await saved.execute("UPDATE dash_attempts SET kept = $1", {"request": saml.request(await mia.begin("saml")).get("ID")})
            again = client.new()
            url = await again.begin("saml")
            assert await again.back("saml", saml.answer(url, "mia", ["dash-owners"], id="_same")) == ""
            url = await again.begin("saml")
            assert await again.back("saml", saml.answer(url, "mia", ["dash-owners"], id="_same")) == "refused"
            # One way's cookie is no use for the other, and other requests from other sites stay out
            assert (await mia.http.post("/dashboard/api/sign-out", content="{}", headers={"Origin": "https://login.northwind.example", "Content-Type": "application/json"})).status_code == 403
            assert (await mia.http.post("/dashboard/company/saml", content="{}", headers={"Content-Type": "application/json"})).status_code == 415
            big = await mia.http.post("/dashboard/company/saml", content="SAMLResponse=" + "a" * 270_000, headers={"Content-Type": "application/x-www-form-urlencoded"})
            assert big.status_code == 413
            for form in ("", "SAMLResponse=", "SAMLResponse=a&SAMLResponse=b", "x", "&" * 50):
                await mia.begin("saml")
                answer = await mia.http.post("/dashboard/company/saml", content=form, headers={"Content-Type": "application/x-www-form-urlencoded"})
                assert answer.status_code == 303 and answer.headers["location"].endswith("#company=refused")
    asyncio.run(go())


def test_two_certificates_while_the_company_changes_its_own(postgres, tmp_path, saml):
    async def go():
        key, new = certificate()
        async with company(postgres, tmp_path, saml=saml, saml_more={"certificates": [saml.certificate, new]}) as client:
            assert await client.new().sign_in(saml, "mia", ["dash-viewers"]) == ""
            assert await client.new().sign_in(saml, "mia", ["dash-viewers"], key=key) == ""
            assert (await client.who["olga"].get("/people")).json()["company"]["ending"] == []
        async with company(postgres, tmp_path, saml=saml, saml_more={"certificates": [new]}) as client:
            assert await client.new().sign_in(saml, "mia", ["dash-viewers"]) == "refused"
            assert await client.new().sign_in(saml, "mia", ["dash-viewers"], key=key) == ""
        _, soon = certificate(days=10)
        async with company(postgres, tmp_path, saml=saml, saml_more={"certificates": [saml.certificate, soon]}) as client:
            assert len((await client.who["olga"].get("/people")).json()["company"]["ending"]) == 1
    asyncio.run(go())


@pytest.mark.parametrize("way", ["oidc", "saml"])
def test_one_clients_company_never_opens_anothers_dashboard(postgres, tmp_path, saml, way):
    """Two clients, also with the same provider: an answer made for one is worth nothing at the other."""
    async def go():
        with oidc_company() as oidc, oidc_company() as others:
            files = company_file(tmp_path, oidc, saml)
            other = Saml()
            async with company(postgres, tmp_path, oidc, saml) as client:
                if way == "oidc":
                    mine = client.new()
                    url = await mine.begin("oidc")
                    # The same provider's answer for another client of theirs, and another company's with the same names in it
                    oidc.claims = {"aud": "birch-dashboard", "azp": "birch-dashboard"}
                    assert await mine.back("oidc", oidc.approve(url, "mia", ["dash-owners"])) == "refused"
                    oidc.claims = {}
                    url = await mine.begin("oidc")
                    oidc.sign = lambda claims: jwt.encode({"alg": "RS256", "kid": "one"}, {**claims, "iss": others.issuer}, others.keys["one"])
                    assert await mine.back("oidc", oidc.approve(url, "mia", ["dash-owners"])) == "refused"
                else:
                    mine = client.new()
                    assert await mine.sign_in(saml, "mia", ["dash-owners"], home="https://birch.example") == "refused"
                    assert await mine.sign_in(saml, "mia", ["dash-owners"], audience="https://birch.example/dashboard/company/saml/metadata") == "refused"
                    assert await mine.sign_in(other, "mia", ["dash-owners"]) == "refused"
                assert await mine.me() is None
            assert files["dashboard_company_file"].exists()
    asyncio.run(go())


def test_the_same_id_at_two_sides_is_two_people(postgres, tmp_path, saml):
    async def go():
        with oidc_company() as oidc:
            async with company(postgres, tmp_path, oidc, saml) as client:
                one, two = client.new(), client.new()
                assert await one.sign_in(oidc, "mia", ["dash-viewers"]) == "" and await two.sign_in(saml, "mia", ["dash-owners"]) == ""
                assert (await one.me())["role"] == "viewer" and (await two.me())["role"] == "owner"
                # A new address is still the same person, and somebody else with the old one isn't
                again, heir = client.new(), client.new()
                assert await again.sign_in(oidc, "mia", ["dash-viewers"], email="mia.new@northwind.example") == "" and (await again.me())["name"] == (await one.me())["name"]
                assert await heir.sign_in(oidc, "heir", ["dash-operators"], email="mia@northwind.example") == "" and (await heir.me())["name"] != (await one.me())["name"]
    asyncio.run(go())


def test_cookies_and_errors_on_https(postgres, tmp_path, saml, caplog):
    home = "https://agents.acme.example"

    async def go():
        async with running(postgres, dashboard_url=home, **company_file(tmp_path, saml=saml)) as client:
            person = Person(client.http._transport.app)
            person.http = httpx.AsyncClient(transport=httpx.ASGITransport(client.http._transport.app), base_url=home)
            begun = await person.post("/company/start", {"way": "saml"}, Origin=home)
            cookie = begun.headers["set-cookie"].lower()
            assert cookie.startswith("__host-multipaas-company-saml=") and "samesite=none" in cookie and "secure" in cookie and "httponly" in cookie and "path=/" in cookie
            given = saml.answer(begun.json()["url"], "mia", ["dash-viewers"], home=home)
            answer = await person.http.post("/dashboard/company/saml", content=urlencode(given), headers={"Content-Type": "application/x-www-form-urlencoded"})
            session = next(one for one in answer.headers.get_list("set-cookie") if one.startswith("__Host-multipaas=")).lower()
            assert answer.status_code == 303 and answer.headers["location"] == f"{home}/dashboard/" and "samesite=strict" in session and "secure" in session and "httponly" in session
            begun = await person.post("/company/start", {"way": "saml"}, Origin=home)
            given = saml.answer(begun.json()["url"], "mia", ["dash-viewers"], home=home, sign=None)
            with caplog.at_level(logging.DEBUG):
                answer = await person.http.post("/dashboard/company/saml", content=urlencode(given), headers={"Content-Type": "application/x-www-form-urlencoded"})
            assert answer.headers["location"] == f"{home}/dashboard/#company=refused" and "refused (saml)" in caplog.text
            assert "mia" not in caplog.text and "northwind" not in caplog.text
            shown = await person.http.get("/dashboard/company/saml/metadata")
            assert shown.status_code == 200 and f'entityID="{home}/dashboard/company/saml/metadata"' in shown.text and "PRIVATE" not in shown.text and 'WantAssertionsSigned="true"' in shown.text
    asyncio.run(go())


def test_too_many_attempts_from_one_address(postgres, tmp_path, saml, monkeypatch):
    monkeypatch.setattr(people_module, "ATTEMPTS", 3)

    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            answers = [(await client.new().post("/company/start", {"way": "saml"})).status_code for _ in range(4)]
            assert answers == [200, 200, 200, 429]
            assert (await client.new().post("/company/start", {"way": "saml"}, **{"X-Forwarded-For": "9.9.9.9"})).status_code == 200
    asyncio.run(go())


def test_sign_ins_at_the_same_time(postgres, tmp_path, saml):
    async def go():
        async with company(postgres, tmp_path, saml=saml) as client:
            many = [client.new() for _ in range(6)]
            assert await asyncio.gather(*(one.sign_in(saml, "mia", ["dash-viewers"]) for one in many)) == [""] * 6
            assert len({(await one.me())["name"] for one in many}) == 1 and len(await lines(client, "company.new")) == 1
            mia = client.new()
            given = saml.answer(await mia.begin("saml"), "mia", ["dash-viewers"])
            assert sorted(await asyncio.gather(*(mia.back("saml", given) for _ in range(4)))) == ["", "begin-here", "begin-here", "begin-here"]
            assert await client.people.broken() is None
    asyncio.run(go())


def test_files_that_are_refused(saml):
    good = {"company": "N", "groups": GROUPS, "saml": {"entity_id": "x", "sso_url": saml.url, "certificates": [saml.certificate]}}
    oidc = {"issuer": "https://login.example", "client_id": "c"}
    CompanyFile.model_validate(good)
    CompanyFile.model_validate({**good, "oidc": oidc})
    for wrong in ({"groups": {}}, {"groups": {"viewer": ["a"], "owner": ["a"]}}, {"saml": None}, {"hours": 13}, {"password": "off"}, {"secret": "x"},
                  {"oidc": {**oidc, "issuer": "http://login.example"}}, {"oidc": {**oidc, "issuer": "https://accounts.google.com"}},
                  {"oidc": {**oidc, "issuer": "https://login.microsoftonline.com/common/v2.0"}}, {"oidc": {**oidc, "client_secret": "x"}},
                  {"saml": {**good["saml"], "certificates": []}}, {"saml": {**good["saml"], "certificates": ["AAAA"]}}, {"saml": {**good["saml"], "certificates": [saml.certificate] * 2}},
                  {"saml": {**good["saml"], "sso_url": "javascript:alert(1)"}}):
        with pytest.raises(ValueError):
            CompanyFile.model_validate({**good, **wrong})
