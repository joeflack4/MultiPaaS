"""Signs in to the made-up company as a browser would, and shows what a dashboard gets.

A test tool, against the container that run.sh started:  python examples/company/check.py
Other tests can import sign_in, move, disable and enable. Passwords come from .local/.
"""

import base64
import hashlib
import json
import os
import secrets
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx
from lxml import etree, html

LOCAL = Path(os.environ.get("NORTHWIND_LOCAL") or Path(__file__).parent / ".local")  # Another folder: a company that runs elsewhere
NS = {"samlp": "urn:oasis:names:tc:SAML:2.0:protocol", "saml": "urn:oasis:names:tc:SAML:2.0:assertion",
      "ds": "http://www.w3.org/2000/09/xmldsig#"}


def settings():
    """The files run.sh wrote: names and values of the secrets, and company.json."""
    lines = (LOCAL / "container.env").read_text().splitlines()
    env = dict(line.split("=", 1) for line in lines if "=" in line)
    return env, json.loads((LOCAL / "company.json").read_text())


def _send(client, method, url, **more):
    """One request, without following anywhere. Keycloak marks its cookies Secure, which a browser
    accepts over http on localhost and Python's cookie jar doesn't send back, so that is undone."""
    response = client.request(method, url, follow_redirects=False, **more)
    if urlsplit(url).hostname in ("localhost", "127.0.0.1"):
        for cookie in client.cookies.jar:
            cookie.secure = False
    return response


def _login_form(response):
    if response.status_code != 200:
        return None
    forms = html.fromstring(response.content).xpath("//form[@id='kc-form-login']")
    return forms[0] if forms else None


def sign_in(http_client, url, username, password):
    """Open url at the company, fill in its login form, and return where that leads: the redirect
    back to the dashboard (OpenID Connect) or the page that posts to it (SAML). Neither is followed.
    A refused sign-in returns the form again. Signed in already, no form is asked for."""
    origin = urlsplit(url)[:2]

    def follow(response):
        # Redirects within the company only. One that leaves it is the answer
        while response.is_redirect:
            target = urljoin(str(response.url), response.headers["location"])
            if urlsplit(target)[:2] != origin:
                break
            response = _send(http_client, "GET", target)
        return response

    response = follow(_send(http_client, "GET", url))
    form = _login_form(response)
    if form is None:
        return response
    fields = {i.get("name"): i.get("value", "") for i in form.xpath(".//input[@name]")}
    # Asked again (prompt=login, ForceAuthn), the form has the password only: the name is fixed
    if "username" in fields:
        fields["username"] = username
    fields["password"] = password
    action = urljoin(str(response.url), form.get("action"))
    return follow(_send(http_client, "POST", action, data=fields))


# --- What an IT administrator does, with ida.it's own rights ---

def _admin(method, path, **more):
    env, company = settings()
    issuer = company["oidc"]["issuer"]
    base, realm = issuer.split("/realms/")
    token = httpx.post(f"{issuer}/protocol/openid-connect/token", data={
        "grant_type": "password", "client_id": "admin-cli",
        "username": "ida.it", "password": env["NORTHWIND_IT_PASSWORD"]}).raise_for_status().json()["access_token"]
    return httpx.request(method, f"{base}/admin/realms/{realm}{path}",
                         headers={"Authorization": f"Bearer {token}"}, **more).raise_for_status()


def _user(person):
    return _admin("GET", "/users", params={"username": person, "exact": "true"}).json()[0]


def _group(name):
    return next(g for g in _admin("GET", "/groups", params={"search": name}).json() if g["name"] == name)


def move(person, from_group, to_group):
    user = _user(person)["id"]
    _admin("PUT", f"/users/{user}/groups/{_group(to_group)['id']}")
    _admin("DELETE", f"/users/{user}/groups/{_group(from_group)['id']}")


def _set_enabled(person, enabled):
    user = _admin("GET", f"/users/{_user(person)['id']}").json()
    # The whole user back, as the admin console does it
    _admin("PUT", f"/users/{user['id']}", json={**user, "enabled": enabled})


def disable(person):
    _set_enabled(person, False)


def enable(person):
    _set_enabled(person, True)


# --- The two ways in ---

def _claims(token):
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def oidc(client, username, extra=None, password=None):
    """An authorization code flow with PKCE. Returns the ID token's claims, or None if refused."""
    env, company = settings()
    issuer = company["oidc"]["issuer"]
    config = httpx.get(f"{issuer}/.well-known/openid-configuration").raise_for_status().json()
    redirect = env["DASHBOARD_URL"] + "/dashboard/company/oidc"
    verifier, state, nonce = secrets.token_urlsafe(48), secrets.token_urlsafe(16), secrets.token_urlsafe(16)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = config["authorization_endpoint"] + "?" + urlencode({
        "client_id": company["oidc"]["client_id"], "response_type": "code", "scope": "openid profile email",
        "redirect_uri": redirect, "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256", **(extra or {})})
    response = sign_in(client, url, username, password or env["NORTHWIND_PASSWORD"])
    if not response.is_redirect:
        return None
    answer = parse_qs(urlsplit(response.headers["location"]).query)
    assert response.headers["location"].startswith(redirect + "?"), "not back to the dashboard"
    assert answer["state"] == [state], "state changed"
    # Client secret in the Authorization header (client_secret_basic)
    tokens = httpx.post(config["token_endpoint"], auth=("multipaas", env["NORTHWIND_OIDC_SECRET"]), data={
        "grant_type": "authorization_code", "code": answer["code"][0],
        "redirect_uri": redirect, "code_verifier": verifier}).raise_for_status().json()
    claims = _claims(tokens["id_token"])
    assert claims["iss"] == issuer and claims["aud"] == "multipaas" and claims["nonce"] == nonce
    return claims


def saml(client, username, force=False, password=None):
    """SP-initiated, with an unsigned AuthnRequest in the address (redirect binding).
    Returns the request's id and the response's XML, or None for it if refused."""
    env, company = settings()
    entity = env["DASHBOARD_URL"] + "/dashboard/company/saml/metadata"
    acs = env["DASHBOARD_URL"] + "/dashboard/company/saml"
    sso = company["saml"]["sso_url"]
    request_id = "_" + uuid.uuid4().hex
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    again = ' ForceAuthn="true"' if force else ""
    xml = (f'<samlp:AuthnRequest xmlns:samlp="{NS["samlp"]}" xmlns:saml="{NS["saml"]}" ID="{request_id}" '
           f'Version="2.0" IssueInstant="{now}" Destination="{sso}" AssertionConsumerServiceURL="{acs}" '
           f'ProtocolBinding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"{again}>'
           f"<saml:Issuer>{entity}</saml:Issuer></samlp:AuthnRequest>")
    deflate = zlib.compressobj(wbits=-15)
    packed = base64.b64encode(deflate.compress(xml.encode()) + deflate.flush()).decode()
    url = sso + "?" + urlencode({"SAMLRequest": packed, "RelayState": "check"})
    response = sign_in(client, url, username, password or env["NORTHWIND_PASSWORD"])
    page = html.fromstring(response.content)
    answer = page.xpath("//input[@name='SAMLResponse']/@value")
    if not answer:
        return request_id, None
    assert page.xpath("//form/@action") == [acs], "not posted to the dashboard"
    return request_id, etree.fromstring(base64.b64decode(answer[0]))


def show_saml(request_id, response):
    env, company = settings()
    entity = env["DASHBOARD_URL"] + "/dashboard/company/saml/metadata"
    acs = env["DASHBOARD_URL"] + "/dashboard/company/saml"
    one = lambda path: response.xpath(path, namespaces=NS)
    method = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
    signed = "ds:Signature/ds:SignedInfo"
    name_id = one("saml:Assertion/saml:Subject/saml:NameID")[0]
    attributes = {a.get("Name"): [v.text for v in a] for a in
                  one("saml:Assertion/saml:AttributeStatement/saml:Attribute")}
    checks = {
        "Destination is the ACS": response.get("Destination") == acs,
        "InResponseTo on the response": response.get("InResponseTo") == request_id,
        "InResponseTo on the confirmation":
            one("saml:Assertion//saml:SubjectConfirmationData/@InResponseTo") == [request_id],
        "Audience is the entity id": one("saml:Assertion//saml:Audience/text()") == [entity],
        "response signed, rsa-sha256": one(f"{signed}/ds:SignatureMethod/@Algorithm") == [method],
        "assertion signed, rsa-sha256": one(f"saml:Assertion/{signed}/ds:SignatureMethod/@Algorithm") == [method],
        "assertion's signature points at it":
            one(f"saml:Assertion/{signed}/ds:Reference/@URI") == ["#" + one("saml:Assertion/@ID")[0]],
        "exclusive c14n": one(f"saml:Assertion/{signed}/ds:CanonicalizationMethod/@Algorithm")
            == ["http://www.w3.org/2001/10/xml-exc-c14n#"],
        "certificate is the one in company.json":
            one("saml:Assertion//ds:X509Certificate/text()") == company["saml"]["certificates"],
        "NameID is persistent": name_id.get("Format", "").endswith(":persistent"),
    }
    for what, good in checks.items():
        print(f"  {'ok ' if good else 'NO '} {what}")
    print("  NameID:", name_id.text)
    print("  attributes:", attributes)
    assert all(checks.values()), "SAML response isn't as expected"
    return name_id.text, attributes


def main():
    env, company = settings()
    keys = httpx.get(company["oidc"]["issuer"] + "/protocol/openid-connect/certs").json()["keys"]
    assert [k["x5c"][0] for k in keys] == company["saml"]["certificates"], "not our one signing key"
    print("Keys published: one, and it is ours")

    print("OpenID Connect, vic.viewer")
    with httpx.Client() as browser:
        claims = oidc(browser, "vic.viewer")
        print("  claim names:", ", ".join(sorted(claims)))
        print("  groups:", claims["groups"])
        assert claims["groups"] == ["dash-viewers"]
        # Signed in at the company now: only prompt=login makes it ask again
        with_session = oidc(browser, "vic.viewer", password="not used")
        assert with_session and with_session["sid"] == claims["sid"]
        assert oidc(browser, "vic.viewer", {"prompt": "login"}, password="wrong") is None
        assert oidc(browser, "vic.viewer", {"prompt": "login"})["auth_time"] >= claims["auth_time"]
        print("  with a session: no form; with prompt=login: the password again")

    print("SAML, sam.saml")
    with httpx.Client() as browser:
        name_id, _ = show_saml(*saml(browser, "sam.saml"))
        assert saml(browser, "sam.saml", password="not used")[1] is not None
        assert saml(browser, "sam.saml", force=True, password="wrong")[1] is None
        assert saml(browser, "sam.saml", force=True)[1] is not None
        print("  with a session: no form; with ForceAuthn: the password again")
    with httpx.Client() as browser:
        assert show_saml(*saml(browser, "sam.saml"))[0] == name_id, "NameID changed"

    print("ida.it moves vic.viewer to the operators, and disables lee.leaver")
    try:
        move("vic.viewer", "dash-viewers", "dash-operators")
        with httpx.Client() as browser:
            groups = oidc(browser, "vic.viewer")["groups"]
        print("  vic.viewer's new token:", groups)
        assert groups == ["dash-operators"]
        with httpx.Client() as browser:
            assert oidc(browser, "lee.leaver")["groups"] == ["dash-operators"]
        disable("lee.leaver")
        with httpx.Client() as browser:
            assert oidc(browser, "lee.leaver") is None
        print("  lee.leaver: in before, refused after")
    finally:
        # Put back, so that this can run again
        if "dash-operators" in [g["name"] for g in _admin("GET", f"/users/{_user('vic.viewer')['id']}/groups").json()]:
            move("vic.viewer", "dash-operators", "dash-viewers")
        enable("lee.leaver")
    print("All as expected")


if __name__ == "__main__":
    main()
