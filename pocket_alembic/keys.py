"""Alembic keys: made once, shown once, stored only as a keyed digest.

A key is secrets.token_urlsafe(16): 16 random bytes, base64url, no "=".
The store keeps HMAC-SHA256(secret, "<id>:<role>:<key>"), where the
secret is the admin token. A copy of the data dir alone cannot be
replayed as a key.

The contributor key is shown to the owner once, on the first page visit
that carries the owner key. Until then it sits on disk SEALED with the
owner key (XOR with an HMAC of the owner key), so the disk alone cannot
open it either. The seal is deleted when it is shown.
"""

import base64
import hashlib
import hmac
import secrets


def new_key():
    raw = secrets.token_bytes(16)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _raw(key):
    return base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))


def digest(secret, aid, role, key):
    msg = f"{aid}:{role}:{key}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def matches(secret, aid, role, key, stored):
    if not key or not stored or len(key) > 64:
        return False
    return hmac.compare_digest(digest(secret, aid, role, key), stored)


def _pad(owner_key, aid):
    return hmac.new(
        owner_key.encode(), f"seal:{aid}".encode(), hashlib.sha256
    ).digest()[:16]


def seal(owner_key, aid, key):
    raw = _raw(key)
    return bytes(
        a ^ b for a, b in zip(raw, _pad(owner_key, aid), strict=True)
    ).hex()


def unseal(owner_key, aid, sealed):
    raw = bytes(
        a ^ b
        for a, b in zip(
            bytes.fromhex(sealed), _pad(owner_key, aid), strict=True
        )
    )
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
