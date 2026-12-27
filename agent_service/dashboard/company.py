"""Sign-in with the company's own account (docs/company-sign-in.md): what its file says, and the checks of what its side answers.

Authlib checks OpenID Connect, and python3-saml with xmlsec checks SAML. This file sets them up strictly and adds what they leave open.
Nothing here knows the database: people.py keeps each attempt, and web.py joins the two.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Dict, FrozenSet, List, Literal, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from agent_service.dashboard.roles import OPERATOR, OWNER, VIEWER
from multipaas.engine.settings import secure_address

logger = logging.getLogger(__name__)
OIDC, SAML = "oidc", "saml"
PATHS = {OIDC: "/company/oidc", SAML: "/company/saml"}  # Under /dashboard. Where the browser comes back to
METADATA = "/company/saml/metadata"  # Our entity id, too
MAX_FORM = 256 * 1024  # A SAML answer, as a form
FRESH = 600  # Seconds that the company's configuration and keys are kept
WARN = timedelta(days=30)  # Before a certificate ends
MOST_GROUPS = 1000  # Of one person
AGAIN = 5  # Seconds before the company's side is asked again after it didn't answer, so that nobody can make us ask it all the time
# A SAML answer that a stranger made is read before its signature is checked. So its size is limited in each way that costs time
MOST_ELEMENTS, MOST_PREFIXES = 3000, 20
# Only signatures with a private key. Never "none", nor HS256, whose key would be our own client secret
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA", "Ed25519")

DSIG, MORE = "http://www.w3.org/2000/09/xmldsig#", "http://www.w3.org/2001/04/xmldsig-more#"
SIGNATURES = frozenset(f"{MORE}rsa-sha{n}" for n in (256, 384, 512))
DIGESTS = frozenset({"http://www.w3.org/2001/04/xmlenc#sha256", f"{MORE}sha384", "http://www.w3.org/2001/04/xmlenc#sha512"})
EXCLUSIVE = "http://www.w3.org/2001/10/xml-exc-c14n#"
CANONICAL = frozenset({EXCLUSIVE, f"{EXCLUSIVE}WithComments"})
TRANSFORMS = CANONICAL | {f"{DSIG}enveloped-signature"}
NS = {"p": "urn:oasis:names:tc:SAML:2.0:protocol", "a": "urn:oasis:names:tc:SAML:2.0:assertion", "d": DSIG}
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
CHANGING = ("nameid-format:transient", "nameid-format:emailAddress")  # Another one each time, or one that can move to somebody else

Short = Annotated[str, StringConstraints(min_length=1, max_length=300, pattern=r"^[^\x00-\x1f\x7f]+$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Oidc(_Strict):
    issuer: Short
    client_id: Short
    groups_claim: Short = "groups"
    scopes: List[Annotated[str, StringConstraints(pattern=r"^[\x21\x23-\x5b\x5d-\x7e]{1,100}$")]] = Field(["profile", "email"], max_length=20)
    seconds: float = Field(10, gt=0, le=60)  # To wait for the company's side

    @field_validator("issuer")
    @classmethod
    def _one_company(cls, value: str) -> str:
        secure_address(value)
        parts = urlsplit(value)
        if parts.hostname in ("accounts.google.com", "appleid.apple.com"):
            raise ValueError("this issuer has everybody's accounts, not one company's, and sends no groups. Google Workspace works through SAML")
        if parts.hostname and parts.hostname.startswith("login.microsoftonline") and parts.path.split("/")[1:2] in (["common"], ["organizations"], ["consumers"], [""], []):
            raise ValueError("this issuer has every company's accounts. Use the tenant's own")
        return value


class Saml(_Strict):
    entity_id: Short
    sso_url: Short
    certificates: List[Annotated[str, StringConstraints(min_length=1, max_length=10_000)]] = Field(min_length=1, max_length=5)
    groups_attribute: Short = "groups"
    email_attribute: Short = "email"

    @field_validator("sso_url")
    @classmethod
    def _secure(cls, value: str) -> str:
        return secure_address(value)

    @field_validator("certificates")
    @classmethod
    def _readable(cls, value: List[str]) -> List[str]:
        found = [_certificate(one) for one in value]
        if len(set(found)) != len(found):
            raise ValueError("the same certificate is there twice")
        return found


class Groups(_Strict):
    viewer: List[Short] = Field([], max_length=50)
    operator: List[Short] = Field([], max_length=50)
    owner: List[Short] = Field([], max_length=50)


class CompanyFile(_Strict):
    company: Annotated[str, StringConstraints(min_length=1, max_length=60, pattern=r"^[^\x00-\x1f\x7f]+$")]
    groups: Groups
    password: Literal["everybody", "owners"] = "everybody"
    hours: float = Field(4, ge=1, le=12)
    oidc: Optional[Oidc] = None
    saml: Optional[Saml] = None

    @model_validator(mode="after")
    def _fits(self) -> "CompanyFile":
        named = [*self.groups.viewer, *self.groups.operator, *self.groups.owner]
        if not named:
            raise ValueError("groups: no group gives a role, so nobody could get in")
        if len(set(named)) != len(named):
            raise ValueError("groups: a group can give one role only")
        if not (self.oidc or self.saml):
            raise ValueError("it needs oidc, saml or both")
        return self


def _certificate(text: str) -> str:
    """The certificate as base64 on one line, if it's one we can check signatures with."""
    plain = re.sub(r"-----(BEGIN|END) CERTIFICATE-----|\s", "", text)
    try:
        key = x509.load_der_x509_certificate(base64.b64decode(plain, validate=True)).public_key()
    except Exception:
        raise ValueError("a certificate can't be read. It has to be the base64 text of an X.509 certificate") from None
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
        raise ValueError("a certificate needs an RSA key of 2048 bits or more")
    return plain


def read(path: Path) -> CompanyFile:
    return CompanyFile.model_validate_json(path.read_bytes())


class Refused(Exception):
    """The answer isn't one we take. `why` is a word of our own, for the log: nothing of what was sent."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class Unreachable(Refused):
    """The company's side didn't answer as it should. Trying again may help."""


class Found(NamedTuple):
    """Somebody whom the company has checked."""

    kind: str
    source: str  # The issuer, or entity id
    subject: str  # Theirs for good, at this source
    shown: str  # Only to show. Never used to find somebody
    groups: Tuple[str, ...]
    once: str  # The id of a SAML assertion, which counts one time
    until: Optional[datetime]  # and may be forgotten after this


class Company:
    def __init__(self, file: CompanyFile, address: str, secret: Optional[str] = None) -> None:
        """`address` is the dashboard's, such as https://agents.example.com/dashboard. `secret` is the OIDC client's."""
        self.file, self.name, self.address, self._secret = file, file.company, address, secret
        self.hours, self.only_owners = timedelta(hours=file.hours), file.password == "owners"
        self.ways = [way for way in (OIDC, SAML) if getattr(file, way)]
        # If anything that decides who gets in changes, sign-ins from before end. Not for the name or the waiting time
        rules = file.model_dump(exclude={"company": True, "hours": True, "password": True, "oidc": {"seconds"}})
        self.mark = hashlib.sha256(json.dumps([rules, address], sort_keys=True).encode()).hexdigest()[:32]
        self._roles = {group: role for role in (VIEWER, OPERATOR, OWNER) for group in getattr(file.groups, role)}
        self._app: Any = None
        self._made, self._failed = 0.0, float("-inf")
        self._asking, self._reading = asyncio.Lock(), asyncio.Semaphore(2)

    # ---- Groups

    def role(self, groups: Tuple[str, ...]) -> Tuple[Optional[str], List[str]]:
        """The highest role that their groups give, and which groups count here. Names are compared exactly."""
        counted = sorted(group for group in set(groups) if group in self._roles)
        return max((self._roles[group] for group in counted), key=(VIEWER, OPERATOR, OWNER).index, default=None), counted

    def ending(self) -> List[str]:
        """The days on which SAML certificates end, if that is soon or has been."""
        found = [x509.load_der_x509_certificate(base64.b64decode(one)).not_valid_after_utc for one in (self.file.saml.certificates if self.file.saml else [])]
        return sorted(one.date().isoformat() for one in found if one < datetime.now(timezone.utc) + WARN)

    async def start(self, way: str, again: bool) -> Tuple[str, Dict[str, Any]]:
        """Where the browser goes, and what to keep until it comes back. `again`: the company should ask the person, also if they are signed in there."""
        return await self._oidc_start(again) if way == OIDC else self._saml_start(again)

    # ---- OpenID Connect

    async def _client(self) -> Any:
        """Authlib's, with the company's present configuration and keys. Made anew after a while, so that a key they took away stops counting."""
        async with self._asking:  # One request to the company for all who wait
            if self._app is None or time.monotonic() - self._made > FRESH:
                if time.monotonic() - self._failed < AGAIN:
                    raise Unreachable("configuration-a-moment-ago")
                try:
                    self._app = await self._configured()
                except Refused:
                    self._failed = time.monotonic()
                    raise
                self._made = time.monotonic()
            return self._app

    async def _configured(self) -> Any:
        from authlib.integrations.starlette_client import OAuth
        asked = self.file.oidc
        assert asked
        app = OAuth().register(
            "company", client_id=asked.client_id, client_secret=self._secret, server_metadata_url=f"{asked.issuer.rstrip('/')}/.well-known/openid-configuration",
            client_kwargs={"scope": " ".join(dict.fromkeys(["openid", *asked.scopes])), "code_challenge_method": "S256",
                           "timeout": asked.seconds, "follow_redirects": False})
        try:
            said = await app.load_server_metadata()
        except Exception as error:
            raise Unreachable(f"configuration-{type(error).__name__}") from None
        if said.get("issuer") != asked.issuer:
            raise Refused("configuration-names-another-issuer")
        try:
            for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                secure_address(said[name], query=True)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise Refused("configuration-has-no-safe-address") from None
        offered = said.get("id_token_signing_alg_values_supported")
        app.server_metadata["id_token_signing_alg_values_supported"] = [one for one in ALGORITHMS if isinstance(offered, list) and one in offered] or ["RS256"]
        app.server_metadata.pop("jwks", None)  # Only from its address
        return app

    async def _oidc_start(self, again: bool) -> Tuple[str, Dict[str, Any]]:
        client = await self._client()
        made = await client.create_authorization_url(f"{self.address}{PATHS[OIDC]}", **({"prompt": "login"} if again else {}))
        return made["url"], {name: made[name] for name in ("state", "nonce", "code_verifier")}

    async def oidc_answer(self, query: List[Tuple[str, str]], kept: Dict[str, Any]) -> Found:
        given = dict(query)
        if len(given) != len(query):
            raise Refused("a-field-twice")
        if not hmac.compare_digest(given.get("state", "").encode(), kept["state"].encode()):
            raise Refused("state")
        asked = self.file.oidc
        assert asked
        if given.get("iss", asked.issuer) != asked.issuer:  # RFC 9207: an answer of another provider
            raise Refused("another-issuer-answered")
        if "error" in given or not given.get("code"):
            raise Refused("the-company-said-no")
        client = await self._client()
        try:
            token = await client.fetch_access_token(redirect_uri=f"{self.address}{PATHS[OIDC]}", code=given["code"], code_verifier=kept["code_verifier"])
        except Exception as error:
            raise Unreachable(f"code-{type(error).__name__}") from None
        if not isinstance(token.get("id_token"), str):
            raise Refused("no-id-token")
        try:
            claims = await client.parse_id_token(token, nonce=kept["nonce"], leeway=60)
        except Exception as error:
            raise Refused(f"id-token-{type(error).__name__}") from None
        if claims.get("iss") != asked.issuer or claims.get("nonce") != kept["nonce"]:  # Checked already. Nothing else holds these two together
            raise Refused("id-token")
        subject, groups = claims.get("sub"), claims.get(asked.groups_claim)
        if not isinstance(subject, str) or not subject:
            raise Refused("no-subject")
        if isinstance(groups, str):
            groups = [groups]
        if groups is not None and not (isinstance(groups, list) and all(isinstance(one, str) for one in groups)):
            raise Refused("groups")
        if groups is None:  # Not set up at the company, or too many (Entra ID). Then nobody can tell the role, and nobody gets in
            logger.warning("Company sign-in: the ID token has no groups. Is the claim set up at the company?")
        shown = next((claims[name] for name in ("email", "preferred_username", "name") if isinstance(claims.get(name), str) and claims[name]), "")
        return _found(OIDC, asked.issuer, subject, shown, groups or [])

    # ---- SAML

    def _saml_settings(self) -> Dict[str, Any]:
        asked = self.file.saml
        assert asked
        return {
            "strict": True, "debug": False,
            "sp": {"entityId": f"{self.address}{METADATA}", "NameIDFormat": "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent",
                   "assertionConsumerService": {"url": f"{self.address}{PATHS[SAML]}", "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"}},
            "idp": {"entityId": asked.entity_id, "singleSignOnService": {"url": asked.sso_url, "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"},
                    "x509certMulti": {"signing": list(asked.certificates)}},  # A copy: python3-saml rewrites the list
            "security": {"wantAssertionsSigned": True, "wantNameId": True, "requestedAuthnContext": False, "rejectDeprecatedAlgorithm": True,
                         "wantAttributeStatement": False, "allowRepeatAttributeName": False},
        }

    def _saml(self, form: Optional[Dict[str, str]] = None) -> Any:
        """The addresses are the configured ones, never what a request's headers say."""
        from onelogin.saml2.auth import OneLogin_Saml2_Auth
        parts = urlsplit(self.address)
        return OneLogin_Saml2_Auth({"https": "on" if parts.scheme == "https" else "off", "http_host": parts.netloc, "script_name": f"{parts.path}{PATHS[SAML]}",
                                    "get_data": {}, "post_data": form or {}}, self._saml_settings())

    def _saml_start(self, again: bool) -> Tuple[str, Dict[str, Any]]:
        auth = self._saml()
        url = auth.login(return_to=f"{self.address}/", force_authn=again, set_nameid_policy=True)
        return url, {"request": auth.get_last_request_id()}

    def metadata(self) -> bytes:
        from onelogin.saml2.settings import OneLogin_Saml2_Settings
        made = OneLogin_Saml2_Settings(self._saml_settings(), sp_validation_only=True).get_sp_metadata()
        return made if isinstance(made, bytes) else made.encode()

    async def saml_answer(self, form: List[Tuple[str, str]], kept: Dict[str, Any]) -> Found:
        async with self._reading:  # Not many at once, and never in the way of other requests
            return await asyncio.to_thread(self._saml_answer, form, kept)

    def _saml_answer(self, form: List[Tuple[str, str]], kept: Dict[str, Any]) -> Found:
        given = dict(form)
        if len(given) != len(form) or not given.get("SAMLResponse"):
            raise Refused("form")
        asked = self.file.saml
        assert asked
        try:
            # Before the library: xmlsec carries out the transforms that the answer names, and only then checks the signature. An XSLT there never ends
            self._saml_more(_small(given["SAMLResponse"]), kept["request"])
            auth = self._saml({"SAMLResponse": given["SAMLResponse"]})
            auth.process_response(request_id=kept["request"])
        except Refused:
            raise
        except Exception as error:  # Such as XML that can't be read, or has a DTD
            raise Refused(f"saml-{type(error).__name__}") from None
        if auth.get_errors() or not auth.is_authenticated():
            raise Refused("saml-not-valid")
        try:
            # The document that was checked, not another reading of it, for which the library has no public name
            assertion, until = self._saml_more(auth._last_response, kept["request"])
            given_name, attributes = auth.get_nameid(), auth.get_attributes()
        except Refused:
            raise
        except Exception as error:
            raise Refused(f"saml-{type(error).__name__}") from None
        if not given_name or (auth.get_nameid_format() or "").endswith(CHANGING):
            raise Refused("saml-name-id-isn-t-for-good")
        groups, emails = attributes.get(asked.groups_attribute), attributes.get(asked.email_attribute) or [""]
        if groups is None:
            logger.warning("Company sign-in: the SAML answer has no groups. Is the attribute set up at the company?")
        if not all(isinstance(one, str) for one in [*(groups or []), *emails]):
            raise Refused("groups")
        return _found(SAML, asked.entity_id, given_name, emails[0], groups or [], assertion, until)

    def _saml_more(self, text: Any, request: str) -> Tuple[str, datetime]:
        """What python3-saml accepts if it is missing or unusual, and we don't. Alone it proves nothing: the library checks the signature, the issuer
        and the times that are there. Asked twice, before the library and of the document that it checked. Returns the assertion's id, and when it ends."""
        from onelogin.saml2.xml_utils import OneLogin_Saml2_XML
        root = OneLogin_Saml2_XML.to_etree(text)
        entity, back = f"{self.address}{METADATA}", f"{self.address}{PATHS[SAML]}"

        def one(path: str, of: Any = root) -> Any:
            found = of.xpath(path, namespaces=NS)
            if len(found) != 1:
                raise Refused("saml-shape")
            return found[0]

        def need(true: bool, why: str) -> None:
            if not true:
                raise Refused(f"saml-{why}")

        assertion = one("/p:Response/a:Assertion")
        need(len(root.xpath("//*[local-name()='Assertion' or local-name()='EncryptedAssertion' or local-name()='Response']")) == 2, "shape")
        ids = root.xpath("//@ID | //@Id | //@id | //@xml:id")
        need(bool(assertion.get("ID")) and len(set(ids)) == len(ids), "ids")
        # A relative namespace makes some canonicalizations fail, and a signature over nothing is easy to copy
        need(all(re.match(r"[A-Za-z][A-Za-z0-9+.-]*:.", uri or "") for uri in {uri for each in root.iter("*") for uri in each.nsmap.values()}), "namespace")
        one("a:Assertion/d:Signature", root)
        for signature in root.xpath("//d:Signature", namespaces=NS):
            reference = one("d:SignedInfo/d:Reference", signature)
            parent = signature.getparent()
            need(parent is assertion or parent is root, "signature")
            need(bool(parent.get("ID")) and reference.get("URI") == f"#{parent.get('ID')}", "reference")
            need(not signature.xpath("d:Object", namespaces=NS), "signature")
            need(one("d:SignedInfo/d:SignatureMethod", signature).get("Algorithm") in SIGNATURES, "algorithm")
            need(one("d:SignedInfo/d:CanonicalizationMethod", signature).get("Algorithm") in CANONICAL, "algorithm")
            need(one("d:DigestMethod", reference).get("Algorithm") in DIGESTS, "algorithm")
            used = [each.get("Algorithm") for each in reference.xpath("d:Transforms/*", namespaces=NS)]
            # Only a short list of prefixes may stand in them. Each prefix is looked for at each element
            inside = signature.xpath("d:SignedInfo/d:CanonicalizationMethod/* | d:SignedInfo/d:Reference/d:Transforms/d:Transform/*", namespaces=NS)
            need(all(each.tag == f"{{{EXCLUSIVE}}}InclusiveNamespaces" and len((each.get("PrefixList") or "").split()) <= MOST_PREFIXES for each in inside), "transform")
            need(not signature.xpath(".//d:RetrievalMethod", namespaces=NS), "signature")
            # Both, and by name: without the second, a slow one is used
            need(len(used) == 2 and used.count(f"{DSIG}enveloped-signature") == 1 and set(used) <= TRANSFORMS, "transform")
        need(root.get("Destination") == back, "destination")
        need(root.get("InResponseTo") == request, "not-asked")
        need(one("a:Issuer", assertion).text.strip() == self.file.saml.entity_id, "issuer")
        conditions = one("a:Conditions", assertion)
        # Each restriction has to name us. Of those inside one, any may
        limits = conditions.xpath("a:AudienceRestriction", namespaces=NS)
        need(bool(limits) and all(entity in [(each.text or "").strip() for each in limit.xpath("a:Audience", namespaces=NS)] for limit in limits), "audience")
        need(bool(conditions.get("NotBefore")) and bool(conditions.get("NotOnOrAfter")), "times")
        confirmed = one("a:Subject/a:SubjectConfirmation", assertion)
        need(confirmed.get("Method") == BEARER, "confirmation")
        data = one("a:SubjectConfirmationData", confirmed)
        need(data.get("Recipient") == back, "recipient")
        need(data.get("InResponseTo") == request, "not-asked")
        need(bool(data.get("NotOnOrAfter")), "times")
        ends = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (conditions.get("NotOnOrAfter"), data.get("NotOnOrAfter"))]
        return assertion.get("ID"), max(each if each.tzinfo else each.replace(tzinfo=timezone.utc) for each in ends)


def _small(encoded: str) -> Any:
    """The answer as python3-saml reads it, if it's small in each way."""
    from onelogin.saml2.utils import OneLogin_Saml2_Utils
    from onelogin.saml2.xml_utils import OneLogin_Saml2_XML
    text = OneLogin_Saml2_Utils.b64decode(encoded)
    root = OneLogin_Saml2_XML.to_etree(text)
    if (root.getroottree().docinfo.encoding or "UTF-8").upper() not in ("UTF-8", "US-ASCII", "ASCII"):  # Nobody sends another, and it could hide something
        raise Refused("saml-encoding")
    if root.xpath("count(//*)") > MOST_ELEMENTS or root.xpath("count(//@*)") > 2 * MOST_ELEMENTS:
        raise Refused("saml-too-much")
    prefixes: set = set()
    for each in root.iter("*"):  # From what was parsed, not from the text. It ends at the first element with too many
        prefixes.update(each.nsmap.items())
        if len(prefixes) > MOST_PREFIXES:
            raise Refused("saml-too-much")
    return root


def _found(kind: str, source: str, subject: str, shown: str, groups: List[str], once: str = "", until: Optional[datetime] = None) -> Found:
    if len(subject) > 500 or len(groups) > MOST_GROUPS or "\x00" in subject:
        raise Refused("too-long")
    plain = re.sub(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", shown)[:120]  # Nothing that could make it look like another
    return Found(kind, source, subject, plain, tuple(groups), once, until)


def load(settings: Any) -> Optional[Company]:
    """What the service's settings say, or None if company sign-in is off. The service doesn't start with a file that is wrong."""
    if not settings.dashboard_company_file:
        return None
    secret = settings.dashboard_oidc_secret.get_secret_value() if settings.dashboard_oidc_secret else None
    file = read(settings.dashboard_company_file)
    if bool(file.oidc) != bool(secret):
        raise ValueError("company sign-in: oidc in the file and dashboard_oidc_secret belong together")
    return Company(file, f"{settings.dashboard_url}/dashboard", secret)
