"""The front door's word on who is signed in, for the full views inside the frame (the owner's
rulings W12 and W12c, 2026-11-23; docs/trust.md).

There is one admin, and the home app's session is the only sign-in. Two services trust it:

- memory's dashboard, in its own trusted-header mode, reads ``X-Bp-User: admin``. The answer
  of /auth/identity carries it, and Caddy copies it onto /memory/* only (copy_headers). No
  client can send it: Caddy removes every X-Bp-* request header first (Caddyfile, step 1).
- compliance's bpcd reads a signed assertion, ``X-Bp-Identity`` (lane 4's contract v1). The
  answer of /auth/compliance carries it, and Caddy copies it onto /compliance/* only:

      v1.<exp>.<user_b64>.<mac_b64>
      exp       unix seconds, decimal: now + 60
      user_b64  base64url of the UTF-8 subject, no padding (bpcd's account, admin@localhost)
      mac_b64   base64url of HMAC-SHA256(key, "bp-identity/v1\\ncompliance\\n" + exp + "\\n"
                + subject), no padding

  The key is compliance's identity-key, made by init (32 random bytes as base64url without
  padding, /opt/bp/lib/secret) and copied to this app by shared-secrets. The audience is
  inside the MAC, so the key signs for compliance alone. A plain header would let anything
  that can reach the relay speak for the owner; the signature needs the key, which only this
  app and compliance can read.

Neither header is ever part of /auth/check's answer, so no other route can copy one.
"""
from __future__ import annotations

import base64
import hashlib
import hmac

USER = "admin"
USER_HEADER = "x-bp-user"
COMPLIANCE_HEADER = "x-bp-identity"
COMPLIANCE_AUDIENCE = "compliance"
COMPLIANCE_SUBJECT = "admin@localhost"
LIFETIME_S = 60
PREFIX = "bp-identity/v1"
KEY_BYTES = 32
_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def b64(data: bytes) -> str:
    """base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def key_of(text: str) -> bytes:
    """The identity key from its file's text: base64url, with or without a trailing newline,
    exactly 32 bytes decoded. ValueError otherwise; the message never quotes the text."""
    raw = text[:-1] if text.endswith("\n") else text
    if not raw or not set(raw) <= _ALPHABET or len(raw) % 4 == 1:
        raise ValueError("the identity key is not base64url text")
    key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    if len(key) != KEY_BYTES:
        raise ValueError(f"the identity key is not {KEY_BYTES} bytes")
    return key


def message(audience: str, exp: int, subject: str) -> bytes:
    return f"{PREFIX}\n{audience}\n{exp}\n{subject}".encode("utf-8")


def assertion(key: bytes, now: float, audience: str = COMPLIANCE_AUDIENCE,
              subject: str = COMPLIANCE_SUBJECT) -> str:
    """The X-Bp-Identity value for ``subject``, good until now + 60 s."""
    exp = int(now) + LIFETIME_S
    mac = hmac.new(key, message(audience, exp, subject), hashlib.sha256).digest()
    return f"v1.{exp}.{b64(subject.encode('utf-8'))}.{b64(mac)}"
