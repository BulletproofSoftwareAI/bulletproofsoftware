"""Cross-site request forgery checks and the form parser of every form post
(app.FORM_METHODS; Milestone 3 spec 2.3, "CSRF").

A form post is accepted only when three things hold; the routes of a later slice answer
403 "This form expired. Reload the page and try again." when any fails:

1. The token. When a form is served, the browser gets a pre-session cookie bp_csrf (32
   random bytes; HttpOnly; SameSite=Strict; Path=/; no Max-Age, so it ends with the
   browser session), and the form carries a hidden field
   csrf = HMAC-SHA256(session key, "bp-csrf/1|<cookie>"). A signed-in form (sign-out) is
   bound to the session id in the same way. Another site can neither read the cookie nor
   compute the token, and the token is compared with hmac.compare_digest. Serve a new
   cookie with each form rather than reusing one a request brought: a cookie is shared by
   every port on a host name, so a page on another local port can plant one.
2. The origin. The request must carry Origin equal to "http://" + its Host header (Caddy
   has already limited Host to the stack's own names), or, when it carries no Origin at
   all, Sec-Fetch-Site: same-origin. A wrong Origin is never rescued by another header,
   and a header that arrives twice is refused.
3. The body. Content-Type must be application/x-www-form-urlencoded (a charset=utf-8
   parameter is allowed), the body at most 8 KiB of ASCII (``limit``: only the
   editors' forms may be larger, prdpage.MAX_FORM), parsed by urllib.parse.parse_qs
   with strict_parsing and at most 8 fields (``most``: the design editor's form has 9),
   each at most once and named. The one form
   that is multipart brings a design's images; pictures.upload reads that shape and no
   other (no python-multipart in the image, on purpose).

read_body reads a form's body whole or not at all: Content-Length must be there, once, a
plain number within the limit, and exactly that many bytes must arrive. Caddy relays the
start of a body it then refuses as too large (docs/base-images.md, "The gate"), so a body
that ends short is never parsed.

A form page is a document, and only a document gets a cookie (release-one blocker 0): a
request that says it fetches anything else (Sec-Fetch-Dest present, once, and not
"document"; or present twice) is answered 204 with no cookie (is_document). A browser asks
/favicon.ico after a page, the gate sent that 302 to /setup, and the browser followed it as
an image and stored that answer's new cookie, which voided the form on screen.

A post that carries bp_csrf more than once (a stale cookie the browser keeps under another
Path or host attribute, beside the one the form came with) is accepted only when exactly one
of the distinct values carries the submitted token (cookie_values, match_cookie), and that
value is then the request's ``bound``. This is no weaker than one cookie: a value validates
only a token the server issued for it (an HMAC under the session key that no other site can
compute), the origin check (rule 2) still runs first, and every value is compared, each with
hmac.compare_digest. An extra value the request brings gives it nothing that one cookie with
the same token would not; a request with no value of the token, or with two values that both
validate it, is refused as before. A request with more than MAX_COOKIES (8) distinct values
is treated as carrying none: a post is refused as a CSRF failure, and a GET of /setup finds
no setup in progress under any of them: a document gets step 1 with a new cookie, after the
stale-path expiries below, and the setup stays pending until it expires, no longer bound to
the browser's cookie.

A GET of /setup between the two steps finds the setup under each distinct value: when
exactly one value holds one, that value is the request's ``bound`` and the answer is the one
for a single cookie (a navigation of the browser's own drops the setup; anything else gets
the "still open" page and no cookie). When more than one does (it should not happen), a
navigation drops them all and anything else is 204 with no cookie.

A document GET or HEAD of a form page that sets a new cookie and carries bp_csrf more than
once also expires bp_csrf at Path=/setup and Path=/login (STALE_PATHS, expire_cookie),
before the new Path=/ cookie (Marc's wording of the fix, 2026-11-20: "GET /setup expires
stale bp_csrf cookies"). Only those two: a cookie is sent with a request only when its Path
is a prefix of the request's path, so the only Path values under which a bp_csrf reaches
/setup or /login are /, /setup and /login, and the form routes are the only paths whose
cookie that matters. Path=/ is never expired, because the new cookie replaces it. A
Set-Cookie removes only a cookie of the same name, domain and path, so a stale cookie held
under another Domain attribute (one a server on another name of the host set) cannot be
expired by this app by name at all. One set with Secure (by an HTTPS service on the same
host, say) may not be either: RFC 6265bis (strict secure cookies) does not let a response
from a scheme the browser does not count as secure delete or overwrite a Secure cookie, and
this app's cookies carry no Secure (sessions.COOKIE_SECURE). Browsers may count
http://localhost, http://127.0.0.1 and http://[::1] as secure, and there such a cookie may
be expired; this was not measured in a browser. That is why the duplicate-cookie rule above
(match_cookie) accepts the one right value beside such a cookie rather than relying on
expiry.

No message here repeats a header, a body or a token.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import urllib.parse
from collections.abc import Iterable, Mapping

from . import gate, sessions

COOKIE_NAME = "bp_csrf"
COOKIE_BYTES = 32
# At most this many distinct bp_csrf values are looked at in one request (candidates).
MAX_COOKIES = 8
# The paths besides / under which a stale bp_csrf is expired (expire_cookie).
STALE_PATHS = ("/setup", "/login")
MAX_BODY = 8192
MAX_FIELDS = 8
FORM_TYPE = "application/x-www-form-urlencoded"

WRONG_TYPE = "the form is not URL-encoded"
TOO_LARGE = "the form is too large"
MALFORMED = "the form is malformed"
REPEATED = "a form field is sent more than once"
FORM_ERRORS = frozenset({WRONG_TYPE, TOO_LARGE, MALFORMED, REPEATED})

_BOUND = re.compile(r"[A-Za-z0-9_-]{43}")  # a bp_csrf cookie or a session id: 32 bytes
_HOST = re.compile(r"[A-Za-z0-9.\-]+(:[0-9]{1,5})?|\[[0-9A-Fa-f:.]+\](:[0-9]{1,5})?")
_CHECKED = ("host", "origin", "sec-fetch-site")
# What a browser sends with a top-level navigation that no other site started: a reload,
# the back button, an address typed in, a link on one of this origin's own pages.
_NAVIGATION = {"sec-fetch-mode": ("navigate",), "sec-fetch-dest": ("document",),
               "sec-fetch-site": ("same-origin", "none")}


class FormError(Exception):
    """A form body that is refused; the message is one of FORM_ERRORS."""


class BodyRefused(Exception):
    """A form body that is not read: ``status`` is 413 when it is declared too large, 400
    when its length is not declared plainly or it ended short, 408 when it did not arrive in
    time."""

    def __init__(self, status: int):
        super().__init__("the form body is refused")
        self.status = status


_LENGTH = re.compile(rb"[0-9]{1,7}")
BODY_SECONDS = 20.0      # for any body, however small
BODY_RATE = 64 * 1024    # and a second more for this many bytes


def body_seconds(length: int) -> float:
    """How long a body of ``length`` bytes may take to arrive."""
    return BODY_SECONDS + length / BODY_RATE


async def read_body(headers: Iterable[tuple[bytes, bytes]], receive,
                    limit: int = MAX_BODY) -> bytes:
    """The whole request body, at most ``limit`` bytes. ``headers`` are the ASGI scope's
    pairs and ``receive`` its channel. BodyRefused before anything is read when the length
    is not declared once as a plain number or is too large, and after reading when the
    bytes that arrived are not exactly that many, or not all there after body_seconds. Call it
    before taking a lock: a sender that stalls must not hold up anyone else."""
    pairs = list(headers)
    lengths = [value for name, value in pairs if name.lower() == b"content-length"]
    chunked = any(name.lower() == b"transfer-encoding" for name, _ in pairs)
    if chunked or len(lengths) != 1 or not _LENGTH.fullmatch(lengths[0]):
        raise BodyRefused(400)
    length = int(lengths[0])
    if length > limit:
        raise BodyRefused(413)
    body = bytearray()

    async def arrive() -> None:
        while True:
            message = await receive()
            if message["type"] != "http.request":  # the client went away: the body ended short
                raise BodyRefused(400)
            body.extend(message.get("body", b""))
            if len(body) > length:
                raise BodyRefused(400)
            if not message.get("more_body", False):
                return

    try:
        await asyncio.wait_for(arrive(), body_seconds(length))
    except asyncio.TimeoutError:
        raise BodyRefused(408) from None
    if len(body) != length:
        raise BodyRefused(400)
    return bytes(body)


def new_cookie() -> str:
    """A new bp_csrf value: 32 random bytes as base64url."""
    return secrets.token_urlsafe(COOKIE_BYTES)


def set_cookie(value: str) -> str:
    """The Set-Cookie header value for the pre-session cookie."""
    if type(value) is not str or not _BOUND.fullmatch(value):
        raise ValueError("not a CSRF cookie value")
    return (f"{COOKIE_NAME}={value}; HttpOnly; SameSite=Strict; Path=/"
            + ("; Secure" if sessions.COOKIE_SECURE else ""))


def token(key: bytes, bound: str) -> str:
    """The form's hidden field for the bp_csrf cookie value, or the session id, ``bound``."""
    if type(key) is not bytes or len(key) < sessions.MIN_KEY_BYTES:
        raise ValueError("the session key must be at least 32 bytes")
    if type(bound) is not str or not _BOUND.fullmatch(bound):
        raise ValueError("not a CSRF cookie value or a session id")
    digest = hmac.new(key, f"bp-csrf/1|{bound}".encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def check_token(key: bytes, bound: object, submitted: object) -> bool:
    """True when ``submitted`` (the form's csrf field) is the token of ``bound`` (the
    request's bp_csrf cookie, or the session id for a signed-in form). A missing or
    malformed cookie has no valid token."""
    try:
        expected = token(key, bound)  # type: ignore[arg-type]
    except ValueError:
        return False
    if type(submitted) is not str:
        return False
    return hmac.compare_digest(expected.encode("ascii"), submitted.encode("utf-8", "replace"))


def check_origin(headers: Mapping[str, str] | Iterable[tuple[str, str]]) -> bool:
    """True when the request's headers say it comes from this origin (rule 2 above).
    ``headers`` is a mapping or the (name, value) pairs as received; names in any case."""
    pairs = headers.items() if isinstance(headers, Mapping) else headers
    seen: dict[str, object] = {}
    for name, value in pairs:
        name = str(name).lower()
        if name in _CHECKED:
            if name in seen:
                return False
            seen[name] = value
    host = seen.get("host")
    if type(host) is not str or not _HOST.fullmatch(host):
        return False
    if "origin" in seen:
        return seen["origin"] == f"http://{host}"
    return seen.get("sec-fetch-site") == "same-origin"


def is_navigation(headers: Mapping[str, str] | Iterable[tuple[str, str]]) -> bool:
    """True when the request's headers say the browser itself is navigating a whole page
    here and no other site started it: Sec-Fetch-Mode: navigate, Sec-Fetch-Dest: document
    and Sec-Fetch-Site: same-origin or none, each exactly once. A GET may change something
    only then (GET /setup drops a setup in progress): an image, a frame, a fetch, or a
    window opened by a page on another local port carries the cookies too (SameSite does
    not tell ports apart) and is not one. A browser that sends no Sec-Fetch header is not
    believed either, so what such a GET would do must also be offered as a form."""
    pairs = headers.items() if isinstance(headers, Mapping) else headers
    seen: dict[str, object] = {}
    for name, value in pairs:
        name = str(name).lower()
        if name in _NAVIGATION:
            if name in seen:
                return False
            seen[name] = value
    return all(seen.get(name) in allowed for name, allowed in _NAVIGATION.items())


def is_document(headers: Mapping[str, str] | Iterable[tuple[str, str]]) -> bool:
    """True unless the request's headers say it fetches something other than a document:
    False when Sec-Fetch-Dest is there and is not "document", or arrives more than once (as
    is_navigation, a header sent twice is not believed). A form page is served, with a new
    bp_csrf cookie, only to a document: a browser follows a sub-resource's redirect (the
    favicon the gate sent to /setup) as an image and stores the cookie of that answer, and
    the form on screen, still carrying the old cookie's token, would then be refused as
    expired. A navigation from anywhere, and a client that sends no Sec-Fetch header, still
    gets the form."""
    pairs = headers.items() if isinstance(headers, Mapping) else headers
    dests = [value for name, value in pairs if str(name).lower() == "sec-fetch-dest"]
    return not dests or dests == ["document"]


def cookie_values(scope) -> list[str]:
    """Every bp_csrf value the request carries, in the order sent, from every Cookie header
    of the ASGI ``scope``: gate.cookie_values, the app's one cookie parser. gate.cookie gives
    None for a name sent twice; match_cookie and candidates choose among these instead."""
    return gate.cookie_values(scope, COOKIE_NAME)


def candidates(values: Iterable[str]) -> list[str]:
    """The distinct values of ``values`` in the order first sent, or none at all when there
    are more than MAX_COOKIES of them: a request is never compared against an unbounded
    list, and more than that is treated as no value."""
    distinct = list(dict.fromkeys(values))
    return distinct if len(distinct) <= MAX_COOKIES else []


def expire_cookie(path: str) -> str:
    """The Set-Cookie header value that expires a stale bp_csrf under ``path``, one of
    STALE_PATHS, with the attributes of set_cookie. Path=/ is never expired: the new cookie
    of the form page replaces it."""
    if path not in STALE_PATHS:
        raise ValueError("not a path a stale bp_csrf is expired under")
    return (f"{COOKIE_NAME}=; Max-Age=0; HttpOnly; SameSite=Strict; Path={path}"
            + ("; Secure" if sessions.COOKIE_SECURE else ""))


def match_cookie(key: bytes, values: Iterable[str], submitted: object) -> str | None:
    """The one distinct value of ``values`` (the request's bp_csrf cookies) whose token is
    ``submitted``, or None when none is or more than one is, or when there are more than
    MAX_COOKIES distinct values (candidates). Equal values count once. Every value is
    compared with hmac.compare_digest, with no early return, so the time taken does not say
    which matched; a malformed value is compared with a value no token equals."""
    if type(submitted) is not str:
        return None
    given = submitted.encode("utf-8", "replace")
    matched: list[str] = []
    for value in candidates(values):
        try:
            expected, real = token(key, value).encode("ascii"), True
        except ValueError:
            expected, real = b"!" * len(given), False
        if hmac.compare_digest(expected, given) and real:
            matched.append(value)
    return matched[0] if len(matched) == 1 else None


def _is_form(content_type: object) -> bool:
    if type(content_type) is not str:
        return False
    media, _, parameter = content_type.partition(";")
    if media.strip().lower() != FORM_TYPE:
        return False
    return parameter.strip().lower().replace(" ", "") in ("", "charset=utf-8")


def parse_form(content_type: object, body: object, limit: int = MAX_BODY,
               most: int = MAX_FIELDS) -> dict[str, str]:
    """The fields of a URL-encoded form body, each name once; FormError otherwise."""
    if not _is_form(content_type):
        raise FormError(WRONG_TYPE)
    if type(body) is not bytes:
        raise FormError(MALFORMED)
    if len(body) > limit:
        raise FormError(TOO_LARGE)
    try:
        fields = urllib.parse.parse_qs(body.decode("ascii"), keep_blank_values=True,
                                       strict_parsing=True, encoding="utf-8", errors="strict",
                                       max_num_fields=most)
    except ValueError:  # too many fields, a field without "=", bytes that are not UTF-8
        raise FormError(MALFORMED) from None
    if "" in fields:
        raise FormError(MALFORMED)
    if any(len(values) != 1 for values in fields.values()):
        raise FormError(REPEATED)
    return {name: values[0] for name, values in fields.items()}
