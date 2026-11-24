"""Task 3.4, docs-portal: the front door supplies the service's token (docs/trust.md).

docs-portal v0.2.7 checks one shared token, sent as ``Authorization: Bearer`` or
``X-Docs-Token`` (its app.py:211-242; a bearer header is read first). Plan option 1 through the
front door: the token is docs-portal's own, and only the front door path ever holds it.

- Caddy, on the one route that relays to docs-portal, first removes any ``Authorization`` and
  ``X-Docs-Token`` the client sent, then asks the home app's ``/auth/docs-portal``, and copies
  ``X-Docs-Token`` from its 204 onto the relayed request (``copy_headers``). Every response,
  whatever answered it, loses ``X-Docs-Token`` (a site-wide ``header -X-Docs-Token``).
- The home app answers ``/auth/docs-portal`` with ``/auth/check``'s decision, read from its own
  state; only with a session does its 204 carry the token. It reads the token from its own
  secrets directory: init's copy (``shared-secrets``: docs-portal token bphome).
- ``front`` still holds no secret: no secret group, no secrets mount.

Everything here runs offline. tests/container/test_docs_portal.py checks the same through the
running stack (not run in this lane).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT / "home"))
sys.path.insert(0, str(HERE))

from bphome import app as home_app  # noqa: E402
from bphome import gate as gate_module  # noqa: E402
from bphome.collector import ProbeError  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from test_bphome import secrets_dir  # noqa: E402,F401
from test_bphome_gate import (NOT_COMPLETE, ODD_PATHS, STEPS, World,  # noqa: E402
                              assert_sent_to_login, assert_sent_to_setup, call)
from test_compose_config import base, merged, read_table, secret_mounts, services  # noqa: E402
from test_front_routes import (CADDYFILE, DOCS_ASK, DOCS_GUARD, DOCS_STRIP,  # noqa: E402
                               code_of, statements)

# Shaped like init's values (43 base64url characters); a fixture, never a real value.
EXAMPLE = "D" * 20 + "-docs-portal-EXAMPLE-val"
DOCS_ROUTE = "route @docs_portal {"
DOCS_RELAY = "reverse_proxy docs-portal:8180 {"
QUESTION = "forward_auth bphome:8180 {"
# W12 (2026-11-23): the two other headers a frame route copies from the home app's answer,
# each on its own route only.
FRAME_COPIES = {"route @memory_frame {": "copy_headers X-Bp-User",
                "route @compliance_frame {": "copy_headers X-Bp-Identity"}


# --- the Caddyfile ------------------------------------------------------------------------


def docs_token_problems(text: str) -> list[str]:
    """Every way ``text`` breaks the front door's rule for docs-portal's token; [] when it
    keeps it. The rule: (1) every statement that relays to docs-portal is a route whose first
    statements remove the client's Authorization and X-Docs-Token, before its question;
    (2) that question is /auth/docs-portal, and it alone copies X-Docs-Token onto the request;
    (3) no other statement asks /auth/docs-portal, copies a header or names X-Docs-Token;
    (4) the site removes X-Docs-Token from every response, as its second statement, before
    anything can answer; (5) between the strips and the question the route answers 404 for
    any path but the portal's pages and health and 405 for any method but GET and HEAD
    (PR 62 review 1, Low 1), so the session cookie alone opens no API page and sends no
    write."""
    rows = statements(text)
    problems: list[str] = []
    firsts = [first for first, _ in rows]
    relays = [first for first, inner in rows if DOCS_RELAY in inner or first == DOCS_RELAY]
    if not relays:
        problems.append("no statement relays to docs-portal")
    for first in relays:
        inner = dict(rows)[first]
        if not first.startswith("route @"):
            problems.append(f"{first}: relays to docs-portal outside an ordered route block")
            continue
        if inner[:len(DOCS_STRIP)] != DOCS_STRIP:
            problems.append(f"{first}: does not start by removing {DOCS_STRIP}")
        after = len(DOCS_STRIP) + len(DOCS_ASK)
        guard = inner[after:after + len(DOCS_GUARD)]
        if guard != DOCS_GUARD:
            problems.append(f"{first}: its path and method guard is {guard}, not {DOCS_GUARD}")
        for strip in DOCS_STRIP:
            if strip not in inner:
                problems.append(f"{first}: never runs {strip}")
            elif QUESTION in inner and inner.index(strip) > inner.index(QUESTION):
                problems.append(f"{first}: {strip} comes after the question")
        if QUESTION not in inner:
            problems.append(f"{first}: relays without asking the home app")
        else:
            start = inner.index(QUESTION)
            asked = inner[start:inner.index("}", start) + 1]
            if asked != DOCS_ASK:
                problems.append(f"{first}: its question is {asked}, not {DOCS_ASK}")
            if inner.index(DOCS_RELAY) < start:
                problems.append(f"{first}: relays before it asks")
        # Inside the route the header is named twice: removed from the client's request,
        # copied from the home app's answer. Any other use could hand it to someone else.
        for line in inner:
            if "X-Docs-Token" in line and line not in (DOCS_STRIP[1], "copy_headers X-Docs-Token"):
                problems.append(f"{first}: names X-Docs-Token ({line})")
    for first, inner in rows:
        if first in relays:
            continue
        for line in (first, *inner):
            if "copy_headers" in line and line != FRAME_COPIES.get(first):
                problems.append(f"{first}: copies a header ({line})")
            if "/auth/docs-portal" in line:
                problems.append(f"{first}: asks /auth/docs-portal")
            if "X-Docs-Token" in line and (first, inner) != ("header -X-Docs-Token", []):
                problems.append(f"{first}: names X-Docs-Token ({line})")
    if firsts[:2] != ["request_header -X-Bp-*", "header -X-Docs-Token"]:
        problems.append(f"the site does not start by removing X-Docs-Token from every "
                        f"response: {firsts[:2]}")
    if firsts.count("header -X-Docs-Token") != 1:
        problems.append("header -X-Docs-Token is not one site-wide statement")
    return problems


def test_the_caddyfile_keeps_the_docs_token_rule():
    """The shipped file keeps every part of the rule."""
    text = CADDYFILE.read_text()
    assert docs_token_problems(text) == []
    inner = dict(statements())[DOCS_ROUTE]
    assert inner == [*DOCS_STRIP, *DOCS_ASK, *DOCS_GUARD, "uri strip_prefix /docs",
                     DOCS_RELAY, "header_up -Cookie", "}"]
    code = code_of(text)
    assert code.count("docs-portal:8180") == 1, "a second way to docs-portal"
    assert code.count("copy_headers") == 1 + len(FRAME_COPIES)
    assert code.count("/auth/docs-portal") == 1
    # The value itself is never in the file: only its header's name.
    assert not re.search(r"X-Docs-Token\s+\S*[A-Za-z0-9_-]{20,}", code)


def mutate(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    out = text.replace(old, new, 1)
    assert out != text
    return out


STRIP_FIRST, STRIP_SECOND = (f"\t\t\t{line}\n" for line in DOCS_STRIP)
GUARD = "".join(f"\t\t\t{line}\n" for line in DOCS_GUARD)
DOCS_QUESTION = ("\t\t\tforward_auth bphome:8180 {\n\t\t\t\turi /auth/docs-portal\n"
                 "\t\t\t\theader_up X-Bp-Client-Ip {remote_host}\n"
                 "\t\t\t\tcopy_headers X-Docs-Token\n\t\t\t}\n")


def test_the_strip_comes_before_the_question_on_every_docs_route():
    """Mutants: each way of letting a client's credential reach docs-portal is caught."""
    text = CADDYFILE.read_text()
    mutants = {
        "no Authorization strip": mutate(text, STRIP_FIRST, ""),
        "no X-Docs-Token strip": mutate(text, STRIP_SECOND, ""),
        "strips after the question": mutate(
            text, STRIP_FIRST + STRIP_SECOND + DOCS_QUESTION + GUARD,
            DOCS_QUESTION + STRIP_FIRST + STRIP_SECOND + GUARD),
        "Authorization strip after the question": mutate(
            text, STRIP_FIRST + STRIP_SECOND + DOCS_QUESTION + GUARD,
            STRIP_SECOND + DOCS_QUESTION + STRIP_FIRST + GUARD),
        "a second docs route without the strip": mutate(
            text, "\t\t@compliance path ",
            "\t\t@docs_two path /docs-two/*\n\t\troute @docs_two {\n"
            "\t\t\tforward_auth bphome:8180 {\n\t\t\t\turi /auth/check\n"
            "\t\t\t\theader_up X-Bp-Client-Ip {remote_host}\n\t\t\t}\n"
            "\t\t\treverse_proxy docs-portal:8180 {\n\t\t\t\theader_up -Cookie\n\t\t\t}\n"
            "\t\t}\n\n\t\t@compliance path "),
        "a docs relay with no question": mutate(text, DOCS_QUESTION, ""),
    }
    for name, mutant in mutants.items():
        assert docs_token_problems(mutant), name


def test_the_docs_route_opens_only_the_portal_s_pages_and_reads():
    """PR 62 review 1, Low 1: with the token supplied, the session cookie is the route's only
    credential, and SameSite=Strict still sends it from a page on another local port. The
    route answers 404 for any path but the portal's pages and health and 405 for any method
    but GET and HEAD, right after it asks (W12: a client learns what exists only after the
    gate, Task 3.2); mutants that drop, widen or move either guard are caught."""
    text = CADDYFILE.read_text()
    paths = "not path /docs/ /docs/healthz /docs/p/*"
    mutants = {
        "no path guard": mutate(text, "".join(GUARD.splitlines(True)[:2]), ""),
        "no method guard": mutate(text, "".join(GUARD.splitlines(True)[2:]), ""),
        "the API pages open": mutate(text, paths, paths + " /docs/docs*"),
        "every path open": mutate(text, paths, "not path /docs/*"),
        "POST allowed": mutate(text, "@docs_write not method GET HEAD",
                               "@docs_write not method GET HEAD POST"),
        "guard before the question": mutate(text, DOCS_QUESTION + GUARD, GUARD + DOCS_QUESTION),
        "no 405": mutate(text, 'respond @docs_write "method not allowed" 405',
                         'respond @docs_write "method not allowed" 200'),
    }
    for name, mutant in mutants.items():
        assert docs_token_problems(mutant), name


def test_only_the_docs_route_gets_the_token():
    """copy_headers is on the docs route's question and nowhere else, and only that question
    is /auth/docs-portal; mutants that copy it onto another route, or drop or widen the copy,
    are caught."""
    text = CADDYFILE.read_text()
    final = "\t\tforward_auth bphome:8180 {\n\t\t\turi /auth/check\n"
    mutants = {
        "no copy": mutate(text, "\t\t\t\tcopy_headers X-Docs-Token\n", ""),
        "copy of another header": mutate(text, "copy_headers X-Docs-Token",
                                         "copy_headers X-Docs-Token X-Other"),
        "the docs question is /auth/check": mutate(text, "uri /auth/docs-portal",
                                                   "uri /auth/check"),
        "the site's question copies it": mutate(text, final,
                                                final + "\t\t\tcopy_headers X-Docs-Token\n"),
        "the site's question asks for it": mutate(
            text, final, final.replace("/auth/check", "/auth/docs-portal")),
        "runtime-security gets it": mutate(
            text, "\t\t\turi strip_prefix /api/runtime-security\n",
            "\t\t\trequest_header X-Docs-Token {http.reverse_proxy.header.X-Docs-Token}\n"
            "\t\t\turi strip_prefix /api/runtime-security\n"),
    }
    for name, mutant in mutants.items():
        assert docs_token_problems(mutant), name


def test_the_token_header_never_reaches_a_response():
    """header -X-Docs-Token is the site's second statement (right after the X-Bp-* strip),
    so it wraps every answer, the forward_auth answers passed to the client included (Caddy
    defers a deletion to the response). Mutants: removed, moved after an answer, kept only on
    one route, or a response header that sets it."""
    text = CADDYFILE.read_text()
    site = "\t\theader -X-Docs-Token\n"
    mutants = {
        "removed": mutate(text, site, ""),
        "after the Host check": mutate(text, site, "").replace(
            '\t\trespond @badhost "misdirected request" 421\n',
            '\t\trespond @badhost "misdirected request" 421\n' + site, 1),
        "only on the docs route": mutate(text, site, "").replace(
            STRIP_FIRST, STRIP_FIRST + "\t\t\theader -X-Docs-Token\n", 1),
        "a response sets it": mutate(
            text, "\t\t\turi strip_prefix /docs\n",
            "\t\t\theader X-Docs-Token {http.request.header.X-Docs-Token}\n"
            "\t\t\turi strip_prefix /docs\n"),
        "the relay sends it down": mutate(
            text, "\t\t\treverse_proxy docs-portal:8180 {\n\t\t\t\theader_up -Cookie\n",
            "\t\t\treverse_proxy docs-portal:8180 {\n\t\t\t\theader_up -Cookie\n"
            "\t\t\t\theader_down X-Docs-Token {http.request.header.X-Docs-Token}\n"),
    }
    for name, mutant in mutants.items():
        assert docs_token_problems(mutant), name


# --- the home app's answer -----------------------------------------------------------------


@pytest.fixture
def world(tmp_path, secrets_dir) -> World:  # noqa: F811
    return World(tmp_path, secrets_dir, docs_portal_token=lambda: EXAMPLE)


def assert_no_docs_value(answer, what) -> None:
    status, headers, body = answer
    assert home_app.DOCS_TOKEN_HEADER not in headers, what
    assert EXAMPLE not in body and EXAMPLE not in " ".join(headers.values()), what


FORGED = {"X-Forwarded-Uri": "/docs/", "X-Forwarded-Method": "GET",
          "Authorization": "Bearer " + "g" * 43, "X-Docs-Token": "g" * 43,
          "X-Bp-Client-Ip": "127.0.0.1"}


def test_auth_docs_portal_is_the_session_gate():
    """It is one of the gate's own answers (it passes the middleware, never a page), under
    /auth/, which Caddy answers 404 from outside, and decided by the same Access.redirect as
    /auth/check."""
    assert gate_module.AUTH_DOCS_PORTAL == "/auth/docs-portal"
    assert gate_module.AUTH_PATHS == ("/auth/check", "/auth/ready", "/auth/docs-portal",
                                      "/auth/identity", "/auth/compliance")
    assert "@auth path /auth/*" in [first for first, _ in statements()]
    assert gate_module.AUTH_DOCS_PORTAL not in gate_module.OPEN_PATHS
    assert home_app.DOCS_TOKEN_HEADER == "x-docs-token"
    assert home_app.DOCS_PORTAL_TOKEN_FILE == "docs-portal-token"


@pytest.mark.parametrize("admin, done", NOT_COMPLETE)
def test_auth_docs_portal_closed_before_setup(world, admin, done):
    if admin:
        world.admin()
    world.steps(*done)
    for headers in (None, FORGED, {"Cookie": "bp_session=anything"}):
        answer = call(world.app, "GET", "/auth/docs-portal", headers)
        assert_sent_to_setup(answer, headers)
        assert_no_docs_value(answer, headers)


def test_auth_docs_portal_gives_the_token_only_to_a_session(world):
    """After setup: without a session (or with a forged one, or forged credentials) 302
    /login and no token; with the admin's session 204 and the token in X-Docs-Token, the
    same whatever else the request carries. GET and HEAD only."""
    world.admin()
    world.steps(*STEPS)
    world.round()
    for headers in (None, FORGED, {"Cookie": "bp_session=anything"},
                    {**FORGED, "Cookie": "bp_session=anything"}):
        answer = call(world.app, "GET", "/auth/docs-portal", headers)
        assert_sent_to_login(answer, headers)
        assert_no_docs_value(answer, headers)
    session = world.session()
    for headers in (session, {**session, **FORGED}):
        for method in ("GET", "HEAD"):
            status, got, body = call(world.app, method, "/auth/docs-portal", headers)
            assert (status, body) == (204, ""), (method, status, body)
            assert got[home_app.DOCS_TOKEN_HEADER] == EXAMPLE
            assert got.get("cache-control") == "no-store"
            assert "location" not in got and "set-cookie" not in got
    for method in ("POST", "PUT", "DELETE"):
        status, got, _ = call(world.app, method, "/auth/docs-portal", session)
        assert status == 405 and home_app.DOCS_TOKEN_HEADER not in got, method


def test_no_other_answer_carries_the_docs_token(world):
    """With a session, no page, no other /auth answer and no odd path carries the token,
    in a header or a body."""
    world.admin()
    world.steps(*STEPS)
    world.round()
    session = world.session()
    for path in (*home_app.ROUTES, "/auth/check", "/auth/ready", "/setup", "/login",
                 "/static/bphome.css", *ODD_PATHS, "/auth/docs-portal/", "/AUTH/docs-portal",
                 "/auth/Docs-Portal", "/auth/docs-portal/x"):
        for headers in (None, session, {**session, **FORGED}):
            assert_no_docs_value(call(world.app, "GET", path, headers), (path, headers))


def test_auth_docs_portal_stays_closed_without_a_usable_token(tmp_path, secrets_dir):  # noqa: F811
    """No reader, a reader that fails, or a value that is not one header value: 503 with a
    line that names neither the value nor its path, and no token header. The route is never
    relayed without the token."""

    def failing():
        raise ProbeError("cannot read the credential docs-portal-token: missing")

    readers = {"no reader": None, "fails": failing, "empty": lambda: "",
               "space": lambda: "two words", "newline": lambda: EXAMPLE + "\r\nX-Other: 1",
               "not ascii": lambda: EXAMPLE + "é", "not text": lambda: b"bytes"}
    for name, reader in readers.items():
        here = tmp_path / name.replace(" ", "-")
        here.mkdir()
        w = World(here, secrets_dir, docs_portal_token=reader)
        w.admin()
        w.steps(*STEPS)
        status, got, body = call(w.app, "GET", "/auth/docs-portal", w.session())
        assert (status, body) == (503, home_app.DOCS_TOKEN_UNAVAILABLE), (name, status, body)
        assert home_app.DOCS_TOKEN_HEADER not in got, name
        assert "/secrets" not in body and EXAMPLE not in body, name


def test_serve_reads_bphomes_own_copy_at_every_use(tmp_path):
    """serve() hands create_app a reader of /secrets/bphome/docs-portal-token through the
    stack's one secret reader (SecretStore): read at every question, so a rotated copy is
    picked up without a restart, and refused when the file has a bit for others."""
    code = Path(home_app.__file__).read_text()
    assert "docs_portal_token=lambda: store.read(DOCS_PORTAL_TOKEN_FILE)" in code
    d = tmp_path / "bphome"
    d.mkdir()
    f = d / home_app.DOCS_PORTAL_TOKEN_FILE
    f.write_text(EXAMPLE + "\n")
    f.chmod(0o440)
    store = SecretStore(d)

    def reader() -> str:
        return store.read(home_app.DOCS_PORTAL_TOKEN_FILE)

    assert reader() == EXAMPLE
    f.chmod(0o640)
    f.write_text("R" * 43)
    f.chmod(0o440)
    assert reader() == "R" * 43
    f.chmod(0o444)
    with pytest.raises(ProbeError):
        reader()


# --- the compose and secret wiring ---------------------------------------------------------


def test_docs_portal_token_wiring():
    """The token's owner stays docs-portal: its own directory, its own group 7015, mounted
    read-only by docs-portal alone. Its one new reader, bphome, gets init's copy in its own
    directory (one shared-secrets row, group 7005, the subpath it already mounts read-only);
    bphome is not given docs-portal's group. front holds no secret: no group, no secrets
    mount, no volume, and no variable in compose names the portal's token."""
    assert [r for r in read_table("secrets") if r[0] == "docs-portal"] == [["docs-portal", "token"]]
    assert [r for r in read_table("shared-secrets") if "docs-portal" in (r[0], r[2])] == [
        ["docs-portal", "token", "bphome"]]
    assert [r for r in read_table("derived-secrets") if "docs-portal" in r] == []
    groups = dict(read_table("secret-groups"))
    assert (groups["docs-portal"], groups["bphome"]) == ("7015", "7005")
    for cfg in (base(), merged()):
        svc = services(cfg)
        # pre-init (#56, Task 8.1: `init early`) is init's twin: it makes the secrets on a
        # new install, so it has init's every secret group and secrets mount. Its exemption is
        # exact: the same groups and mounts as init, and no other.
        if "pre-init" in svc:
            assert svc["pre-init"].get("group_add") == svc["init"].get("group_add")
            assert secret_mounts(svc["pre-init"]) == secret_mounts(svc["init"])
        for name, spec in svc.items():
            if name in ("init", "pre-init", "docs-portal"):
                continue
            assert "7015" not in [str(g) for g in spec.get("group_add") or ()], name
            assert not [m for m in secret_mounts(spec)
                        if (m.get("volume") or {}).get("subpath") == "docs-portal"], name
        # 7400 is no secret group: bp's, for the governance hook's requests (Task 4.5); 7018
        # and 7019 are the share volumes' (W12c and W12).
        assert svc["bphome"]["group_add"] == ["7005", "7400", "7018", "7019"]
        assert [(m["target"], m.get("read_only"), (m.get("volume") or {}).get("subpath"))
                for m in secret_mounts(svc["bphome"])] == [("/secrets/bphome", True, "bphome")]
        assert [(m["target"], m.get("read_only"), (m.get("volume") or {}).get("subpath"))
                for m in secret_mounts(svc["docs-portal"])] == [
            ("/secrets/docs-portal", True, "docs-portal")]
        front = svc["front"]
        assert not front.get("group_add") and secret_mounts(front) == []
        assert not list(front.get("volumes") or ()), front.get("volumes")
        for name, spec in svc.items():
            env = spec.get("environment") or {}
            assert not [k for k in env if "DOCS" in k.upper()], (name, env)
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert "DOCS_PORTAL_TOKEN" not in text and "X-Docs-Token" not in text


def test_the_front_door_value_never_reaches_an_argv_or_the_environment():
    """The home app reads the copy from its file through SecretStore at each question and
    passes it in one response header to Caddy: no process argument, no variable, no log line
    with the value (the error lines name the file, not its content)."""
    code = Path(home_app.__file__).read_text()
    handler = code.split("async def auth_docs_portal", 1)[1].split("@route", 1)[0]
    assert "os.environ" not in handler and "subprocess" not in handler
    assert not re.search(r"print\([^)]*\{token", handler), "a log line prints the value"
    launcher = (REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec"
                / "docs-portal-serve").read_text()
    assert 'del os.environ["DOCS_PORTAL_TOKEN"]' in launcher, "docs-portal's launcher changed"
