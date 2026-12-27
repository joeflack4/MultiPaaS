"""A made-up company that people sign in from: an OpenID Connect provider and a SAML one, whose answers a test can spoil."""
import base64
import json
import secrets
import socketserver
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, parse_qsl, urlsplit
import hashlib
import zlib

import xmlsec
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from joserfc import jwt
from joserfc.jwk import RSAKey
from lxml import etree

HOME = "http://localhost:8080"
SECRET = "made-up-client-secret"
GROUPS = {"viewer": ["dash-viewers"], "operator": ["dash-operators"], "owner": ["dash-owners"]}


def certificate(days=365):
    """(the private key as PEM, the certificate as base64)"""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Made up")]), datetime.now(timezone.utc)
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=900)).not_valid_after(now + timedelta(days=days)).sign(key, hashes.SHA256()))
    return (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
            base64.b64encode(made.public_bytes(serialization.Encoding.DER)).decode())


class Oidc:
    """Its answers are right, unless a test changes `claims`, `header`, `sign` or `config`."""

    def __init__(self, port):
        self.issuer = f"http://localhost:{port}/realms/northwind"
        self.keys, self.published, self.codes, self.asked, self.token_calls, self.configured = {}, [], {}, [], 0, 0
        self.claims, self.header, self.config, self.sign, self.token = {}, {}, {}, None, {}
        self.new_key("one")

    def new_key(self, kid, publish=True):
        self.keys[kid] = RSAKey.generate_key(2048, {"kid": kid, "alg": "RS256", "use": "sig"})
        self.kid = kid
        if publish:
            self.published.append(kid)

    def configuration(self):
        self.configured += 1
        return {"issuer": self.issuer, "authorization_endpoint": f"{self.issuer}/auth", "token_endpoint": f"{self.issuer}/token", "jwks_uri": f"{self.issuer}/keys",
                "id_token_signing_alg_values_supported": ["RS256", "HS256", "none"], "response_types_supported": ["code"], **self.config}

    def approve(self, url, person, groups, **claims):
        """Somebody signs in at `url`. Returns what their browser brings back."""
        asked = dict(parse_qsl(urlsplit(url).query))
        self.asked.append(asked)
        code = secrets.token_urlsafe(16)
        now = int(time.time())
        said = {"iss": self.issuer, "sub": f"id-of-{person}", "aud": asked["client_id"], "azp": asked["client_id"], "iat": now, "exp": now + 300, "nonce": asked["nonce"],
                "email": f"{person}@northwind.example", "groups": groups, **claims, **self.claims}
        self.codes[code] = (asked, {key: value for key, value in said.items() if value is not None})
        return {"code": code, "state": asked["state"]}

    def exchange(self, form, authorization):
        self.token_calls += 1
        asked, claims = self.codes.pop(form["code"])
        proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        assert proof == asked["code_challenge"] and asked["code_challenge_method"] == "S256" and form["redirect_uri"] == asked["redirect_uri"]
        assert base64.b64decode(authorization.removeprefix("Basic ")).decode() == f"{asked['client_id']}:{SECRET}"
        signed = self.sign(claims) if self.sign else jwt.encode({"alg": "RS256", "kid": self.kid, **self.header}, claims, self.keys[self.kid])
        return {"access_token": "a", "token_type": "Bearer", "expires_in": 60, "id_token": signed, **self.token}


@contextmanager
def oidc_company():
    class Handler(BaseHTTPRequestHandler):
        def _give(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._give(made.configuration() if self.path.endswith("openid-configuration") else {"keys": [made.keys[kid].as_dict(private=False) for kid in made.published]})

        def do_POST(self):
            form = {key: value[0] for key, value in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
            self._give(made.exchange(form, self.headers.get("Authorization", "")))

        def log_message(self, *_):
            pass

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = daemon_threads = True

    with Server(("127.0.0.1", 0), Handler) as server:
        made = Oidc(server.server_address[1])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield made
        finally:
            server.shutdown()


class Saml:
    entity = "https://login.northwind.example/saml"
    url = "https://login.northwind.example/saml/sso"

    def __init__(self):
        self.key, self.certificate = certificate()

    def request(self, url):
        """What we asked for, as the company reads it."""
        query = dict(parse_qsl(urlsplit(url).query))
        return etree.fromstring(zlib.decompress(base64.b64decode(query["SAMLRequest"]), -15))

    def answer(self, url, person, groups, home=HOME, sign="assertion", key=None, signature=xmlsec.Transform.RSA_SHA256, digest=xmlsec.Transform.SHA256, before=None, after=None, **changes):
        """The form that the browser posts. `before` changes the XML before it's signed, and `after` afterwards. `changes` replace single values."""
        now = datetime.now(timezone.utc)
        at = lambda minutes: (now + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        asked = self.request(url).get("ID") if url else "none"
        v = {"to": f"{home}/dashboard/company/saml", "recipient": f"{home}/dashboard/company/saml", "audience": f"{home}/dashboard/company/saml/metadata", "asked": asked, "asked_inside": asked,
             "issuer": self.entity, "format": "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent", "name": f"id-of-{person}", "from": at(-1), "until": at(5), "id": f"_{secrets.token_hex(16)}",
             "response": f"_{secrets.token_hex(16)}", "email": f"{person}@northwind.example", **changes}
        values = "".join(f"<saml:AttributeValue>{one}</saml:AttributeValue>" for one in groups or [])
        xml = f"""<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{v['response']}" Version="2.0"
 IssueInstant="{at(0)}" Destination="{v['to']}" InResponseTo="{v['asked']}"><saml:Issuer>{v['issuer']}</saml:Issuer><samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>
<saml:Assertion ID="{v['id']}" Version="2.0" IssueInstant="{at(0)}"><saml:Issuer>{v['issuer']}</saml:Issuer><saml:Subject><saml:NameID Format="{v['format']}">{v['name']}</saml:NameID>
<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer"><saml:SubjectConfirmationData InResponseTo="{v['asked_inside']}" NotOnOrAfter="{v['until']}" Recipient="{v['recipient']}"/></saml:SubjectConfirmation></saml:Subject>
<saml:Conditions NotBefore="{v['from']}" NotOnOrAfter="{v['until']}"><saml:AudienceRestriction><saml:Audience>{v['audience']}</saml:Audience></saml:AudienceRestriction></saml:Conditions>
<saml:AuthnStatement AuthnInstant="{at(0)}"><saml:AuthnContext><saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:Password</saml:AuthnContextClassRef></saml:AuthnContext></saml:AuthnStatement>
<saml:AttributeStatement><saml:Attribute Name="email"><saml:AttributeValue>{v['email']}</saml:AttributeValue></saml:Attribute>{f'<saml:Attribute Name="groups">{values}</saml:Attribute>' if groups is not None else ''}</saml:AttributeStatement></saml:Assertion></samlp:Response>"""
        root = etree.fromstring(xml)
        if before:
            before(root)
        for what in (["assertion", "response"] if sign == "both" else [sign] if sign else []):
            self._sign(root if what == "response" else root.find("{*}Assertion"), key or self.key, signature, digest)
        text = etree.tostring(root)
        if after:
            text = after(root)
            text = text if isinstance(text, bytes) else etree.tostring(root)
        return {"SAMLResponse": base64.b64encode(text).decode(), "RelayState": "x"}

    def _sign(self, node, key, signature, digest):
        made = xmlsec.template.create(node, xmlsec.Transform.EXCL_C14N, signature, ns="ds")
        node.insert(1, made)  # After the issuer, as the schema wants
        reference = xmlsec.template.add_reference(made, digest, uri=f"#{node.get('ID')}")
        xmlsec.template.add_transform(reference, xmlsec.Transform.ENVELOPED)
        xmlsec.template.add_transform(reference, xmlsec.Transform.EXCL_C14N)
        xmlsec.tree.add_ids(node, ["ID"])
        context = xmlsec.SignatureContext()
        context.key = xmlsec.Key.from_memory(key, xmlsec.KeyFormat.PEM)
        context.sign(made)


def company_file(folder, oidc=None, saml=None, **more):
    """Writes company.json, and returns the settings that switch it on."""
    said = {"company": "Northwind", "groups": GROUPS, **more}
    if oidc:
        said["oidc"] = {"issuer": oidc.issuer, "client_id": "multipaas", **said.pop("oidc_more", {})}
    if saml:
        said["saml"] = {"entity_id": saml.entity, "sso_url": saml.url, "certificates": [saml.certificate], **said.pop("saml_more", {})}
    path = folder / f"company-{secrets.token_hex(4)}.json"
    path.write_text(json.dumps(said))
    return {"dashboard_company_file": path, **({"dashboard_oidc_secret": SECRET} if oidc else {})}
