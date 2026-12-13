"""Opaque random secrets, and the digests the server keeps instead of them.

Session identifiers, CSRF context identifiers, and CSRF tokens are all made
here: 32 bytes (256 bits) from the operating system's cryptographically
secure generator, written as 43 URL-safe characters. They carry no meaning;
the server looks them up, it never decodes them.

The server never stores such a secret. It stores `digest(secret)`, its
SHA-256, and recomputes the digest of whatever a request presents. Reading
the server's memory therefore does not yield a usable session identifier or
token. A fast hash is right here, unlike for passwords: a 256-bit random
value cannot be guessed, so there is nothing for a slow hash to protect.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

SECRET_BYTES = 32
_FORM = re.compile(r"[A-Za-z0-9_-]{43}")      # token_urlsafe(32), without padding


def new_secret() -> str:
    return secrets.token_urlsafe(SECRET_BYTES)


def is_well_formed(text: object) -> bool:
    """Whether `text` has the form of a secret made here. Anything else is
    rejected before it is hashed or looked up."""
    return isinstance(text, str) and _FORM.fullmatch(text) is not None


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def same_digest(left: str, right: str) -> bool:
    """Compare two digests in constant time."""
    return hmac.compare_digest(left, right)
