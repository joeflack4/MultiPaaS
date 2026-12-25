"""The second factor: codes from an authenticator app (RFC 6238), how their secrets are kept, and recovery codes.

What is saved, and who may do what with it, is in people.py and web.py.
"""
import base64
import hashlib
import hmac
import secrets
import struct
from typing import List, Optional
from urllib.parse import quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PERIOD, DIGITS, DRIFT = 30, 6, 1  # Seconds, and steps before and after now that count too: clocks differ
RECOVERY = 10  # Recovery codes


def totp(secret: bytes, step: int, digits: int = DIGITS) -> str:
    """RFC 6238 with SHA-1, as authenticator apps do it."""
    mac = hmac.new(secret, struct.pack(">Q", step), "sha1").digest()
    at = mac[-1] & 15
    return str((int.from_bytes(mac[at:at + 4], "big") & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def step_of(secret: bytes, code: str, now: float, after: int = 0) -> Optional[int]:
    """The step that the code is for, if it's now, within the drift, and later than `after`. All are looked at, so that the time says nothing."""
    found = None
    for step in range(int(now // PERIOD) - DRIFT, int(now // PERIOD) + DRIFT + 1):
        if hmac.compare_digest(totp(secret, step).encode(), code.encode()) and step > after:
            found = step
    return found


def _bound(name: str) -> bytes:
    return b"multipaas-totp\0" + name.encode()


def seal(key: bytes, name: str, secret: bytes) -> bytes:
    """Encrypted, and only good for this person: moved to another's row, it can't be opened."""
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, secret, _bound(name))


def unseal(key: Optional[bytes], name: str, sealed: bytes) -> Optional[bytes]:
    """None if there is no key, or it isn't the one that sealed it, or it was changed."""
    if key is None:
        return None
    try:
        return AESGCM(key).decrypt(sealed[:12], sealed[12:], _bound(name))
    except (InvalidTag, ValueError):
        return None


def new_secret() -> bytes:
    return secrets.token_bytes(20)


def text_of(secret: bytes) -> str:
    """As it's typed into an app."""
    return base64.b32encode(secret).decode().rstrip("=")


def link(secret: bytes, client: str, name: str) -> str:
    issuer = quote(f"MultiPaaS {client}")
    return f"otpauth://totp/{issuer}:{quote(name)}?secret={text_of(secret)}&issuer={issuer}&algorithm=SHA1&digits={DIGITS}&period={PERIOD}"


def recovery_codes() -> List[str]:
    """80 random bits each, so a plain hash is enough to keep them."""
    plain = (base64.b32encode(secrets.token_bytes(10)).decode().lower() for _ in range(RECOVERY))
    return ["-".join(one[i:i + 4] for i in range(0, 16, 4)) for one in plain]


def plain(code: str) -> str:
    """As somebody may type it: with spaces or dashes, in capitals."""
    return "".join(code.split()).replace("-", "").lower()


def is_app_code(code: str) -> bool:
    return len(code) == DIGITS and code.isascii() and code.isdigit()


def recovery_hash(code: str) -> str:
    return hashlib.sha256(plain(code).encode()).hexdigest()
