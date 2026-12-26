"""One line of reason, safe to show: no secret, no credentials in a URL, no control
characters, at most 240 characters.

Every reason and fix line a light shows goes through ``sanitize`` with the values
currently under /secrets/bphome, so a source error that quotes a credential (a
connection string, a header echoed back) shows ``[redacted]`` in its place. The
page and /healthz never carry the values themselves.
"""

from __future__ import annotations

import re
import urllib.parse

MAX_LEN = 240
REDACTED = "[redacted]"
# scheme://userinfo@ : the userinfo goes, whatever it holds. A match starts only where a run of
# a scheme's characters does, and it goes on to the next space or @ whether or not there is an
# @: so no part of a long text is read again and again.
_USERINFO = re.compile(r"(?<![A-Za-z0-9+.-])([0-9+.-]*[A-Za-z][A-Za-z0-9+.-]*://)[^\s@]*(@?)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SPACES = re.compile(r"\s+")


def _forms(value: str) -> set[str]:
    """The value as it might be quoted in an error: raw, URL-encoded and form-encoded."""
    return {value, urllib.parse.quote(value, safe=""), urllib.parse.quote(value),
            urllib.parse.quote_plus(value)}


def sanitize(text: str, secrets: list[str] | tuple[str, ...] | set[str]) -> str:
    text = str(text)
    forms = sorted({f for v in secrets if v for f in _forms(v) if f}, key=len, reverse=True)
    for form in forms:
        text = text.replace(form, REDACTED)
    text = _USERINFO.sub(lambda m: m.group(1) + REDACTED + "@" if m.group(2) else m.group(0), text)
    text = _CONTROL.sub(" ", text)
    text = _SPACES.sub(" ", text).strip()
    if len(text) > MAX_LEN:
        text = text[:MAX_LEN - 1] + "…"
    return text
