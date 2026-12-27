"""The whole way, with the real Keycloak and a real dashboard: sign in both ways, move between groups, leave the company, sign out.

    python examples/company/end_to_end.py        # against run.sh and a dashboard at DASHBOARD_URL with .local/company.json

It changes the made-up company while it runs, and puts everything back.
"""
import json
import sys
from urllib.parse import urljoin

import httpx
from lxml import html

import check


class Browser:
    def __init__(self, dashboard):
        self.dashboard, self.http = dashboard, httpx.Client(timeout=90)

    def api(self, path, body=None):
        """The status, and what the dashboard says."""
        if body is None:
            answer = check._send(self.http, "GET", f"{self.dashboard}/dashboard/api/{path}")
        else:
            answer = check._send(self.http, "POST", f"{self.dashboard}/dashboard/api/{path}", content=json.dumps(body),
                                 headers={"Origin": self.dashboard, "X-Dashboard": "1", "Content-Type": "application/json"})
        return answer.status_code, answer.json()

    def sign_in(self, way, person, password, again=False):
        """"" if it worked, the dashboard's word for why not, or None if the company itself refused."""
        status, said = self.api("company/start", {"way": way, "again": again})
        assert status == 200, said
        answer = check.sign_in(self.http, said["url"], person, password)
        if way == "oidc":
            if not answer.is_redirect:
                return None
            back = check._send(self.http, "GET", answer.headers["location"])
        else:
            page = html.fromstring(answer.content)
            fields = {one.get("name"): one.get("value", "") for one in page.xpath("//form//input[@type='hidden' or @type='HIDDEN']") if one.get("name")}
            if "SAMLResponse" not in fields:
                return None
            back = check._send(self.http, "POST", urljoin(str(answer.url), page.xpath("//form/@action")[0]), data=fields)
        assert back.status_code == 303 and back.headers["location"].startswith(f"{self.dashboard}/dashboard/"), back.status_code
        return back.headers["location"].partition("#company=")[2]

    def role(self):
        status, said = self.api("me")
        return said["role"] if status == 200 else None


def main():
    env, _ = check.settings()
    dashboard, password = env["DASHBOARD_URL"], env["NORTHWIND_PASSWORD"]
    failed = []

    def expect(what, got, wanted):
        print(f"  {'ok ' if got == wanted else 'NO '} {what}" + ("" if got == wanted else f": {got!r}, not {wanted!r}"))
        failed.extend([] if got == wanted else [what])

    def new(way, person, **more):
        browser = Browser(dashboard)
        return browser, browser.sign_in(way, person, password, **more)

    for way in ("oidc", "saml"):
        print({"oidc": "OpenID Connect", "saml": "SAML"}[way])
        for person, role in (("vic.viewer", "viewer"), ("opal.operator", "operator"), ("owen.owner", "owner")):
            browser, said = new(way, person)
            expect(f"{person} is {role}", (said, browser.role()), ("", role))
        browser, said = new(way, "wendy.warehouse")
        expect("wendy.warehouse is in no group that counts, and stays out", (said, browser.role()), ("no-group", None))
        first, _ = new(way, "sam.saml")
        expect("sam.saml is a viewer", first.role(), "viewer")
        check.move("sam.saml", "dash-viewers", "dash-operators")
        try:
            second, _ = new(way, "sam.saml")
            expect("moved to another group: operator, also where they were in already", (second.role(), first.role()), ("operator", "operator"))
        finally:
            check.move("sam.saml", "dash-operators", "dash-viewers")
        lee, _ = new(way, "lee.leaver")
        expect("lee.leaver is an operator", lee.role(), "operator")
        check.disable("lee.leaver")
        try:
            gone, said = new(way, "lee.leaver")
            expect("lee.leaver left the company, and can't come back", (said, gone.role()), (None, None))
        finally:
            check.enable("lee.leaver")
        first, _ = new(way, "sam.saml")
        expect("viewer again", first.role(), "viewer")
        first.api("sign-out", {})
        expect("signed out", first.role(), None)
        expect("after that the company asks for the password again", (first.sign_in(way, "sam.saml", "wrong", again=True), first.role()), (None, None))
        expect("and with the right one they're in", (first.sign_in(way, "sam.saml", password, again=True), first.role()), ("", "viewer"))
    print("All as expected" if not failed else f"{len(failed)} not as expected")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
