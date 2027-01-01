"""The front door's routes (Task 1.7 S2, plan Revision 6, calls 9 and 11; Milestone 3,
slice S1: Caddy and the home app are two containers; Task 3.1: the setup-only gate).

Caddy runs every request through one ordered "route" block (Milestone 3 spec 2.2): it
removes X-Bp-* headers, refuses a Host that is not this stack's, answers /healthz/front
itself and /auth/* with 404, relays the open paths to the home app (the form paths
with a body of at most 8 KB, the PRD editor's of at most 1 MB), asks the home app's /auth/ready before relaying one of the two
token-only service APIs (event-router, the keyed a2a-gateway routes) and its /auth/check
before every other path, the four signed-in service APIs included, and only then relays the
home routes or answers 404. The order is the rule,
so these tests pin the block statement by statement. tests/container/test_gate.py and
test_home.py check the same through the running stack.

Task 4.4 (M4 slice S9): one more route, before the last question, relays exactly the
terminal's socket, /terminal/ws, to the workspace container (TERMINAL below); its page and
script are the home app's. tests/container/test_terminal.py checks it through the stack.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import app as home_app  # noqa: E402
from bphome import gate as home_gate  # noqa: E402
from bphome import designpage, prdpage  # noqa: E402

FRONT = REPO_ROOT / "images" / "front" / "rootfs"
CADDYFILE = FRONT / "etc" / "caddy" / "Caddyfile"
HEALTHCHECK = FRONT / "opt" / "bp" / "bin" / "healthcheck"

READ_ONLY = ["@write not method GET HEAD", 'header @write Allow "GET, HEAD"',
             'respond @write "method not allowed" 405']
TO_HOME = ["reverse_proxy bphome:8180 {", "header_up X-Bp-Client-Ip {remote_host}", "}"]
# Task 3.2: the form paths also take a POST, and nothing else does.
FORMS = ["@other not method GET HEAD POST", 'header @other Allow "GET, HEAD, POST"',
         'respond @other "method not allowed" 405']
# One image of a design is asked for like a page.
IMAGE_READ_ONLY = [line.replace("@write", "@image_write") for line in READ_ONLY]
# The body limit of the form paths.
BODY_LIMIT = ["request_body {", "max_size 8KB", "}"]
# The PRD editor's form carries a document's whole text: POST only, at most 1 MB.
PRD_SAVE = ["@prd_not_post not method POST", 'header @prd_not_post Allow "POST"',
            'respond @prd_not_post "method not allowed" 405',
            "request_body {", "max_size 1MB", "}"]
# The Design page's editor likewise, and its images: POST only, at most 9 MB.
DESIGN_SAVE = [line.replace("@prd_not", "@design_not") for line in PRD_SAVE]
DESIGN_IMAGES = [line.replace("@prd_not", "@images_not").replace("1MB", "9MB") for line in PRD_SAVE]
# Release-one blocker 0: Caddy answers /favicon.ico itself, 204 with no upstream and no cookie.
FAVICON = [*READ_ONLY, "respond 204"]
KEYED = ("/api/a2a-gateway/api/v1/agents /api/a2a-gateway/api/v1/agents/*/invoke "
         "/api/a2a-gateway/api/v1/jobs/* /api/a2a-gateway/mcp")
# The terminal's route (slice S9), as measured on Caddy 2.11.7 (docs/base-images.md, "The
# terminal route"): the login question, GET only, the exact path with no query (the path
# matcher ignores case and merges slashes; ttyd accepts any prefix of its socket path), a
# WebSocket upgrade, an Origin equal to this request's own http://host:port, the answer's
# Set-Cookie dropped (header_down does not reach a 101), the path rewritten to its one
# spelling, and the relay with neither Cookie nor Authorization.
TERMINAL = [
    "forward_auth bphome:8180 {", "uri /auth/check", "header_up X-Bp-Client-Ip {remote_host}",
    "}",
    "@terminal_not_get not method GET", 'header @terminal_not_get Allow "GET"',
    'respond @terminal_not_get "method not allowed" 405',
    '@terminal_not_exact not expression `{http.request.uri.path} == "/terminal/ws" && '
    '{http.request.uri.query} == ""`',
    'respond @terminal_not_exact "Not found" 404',
    "@terminal_not_upgrade not {", "header Connection *Upgrade*", "header Connection *upgrade*",
    "header Upgrade websocket", "}",
    'respond @terminal_not_upgrade "Not found" 404',
    "@terminal_foreign not header Origin http://{http.request.hostport}",
    'respond @terminal_foreign "forbidden origin" 403',
    "header -Set-Cookie",
    "rewrite * /terminal/ws",
    "reverse_proxy workspace:8180 {", "header_up -Cookie", "header_up -Authorization", "}"]


def to_service(upstream: str) -> list[str]:
    """The relay to a service's own gateway: the browser's Cookie header is not sent on."""
    return [f"reverse_proxy {upstream} {{", "header_up -Cookie", "}"]


def ask(uri: str) -> list[str]:
    return ["forward_auth bphome:8180 {", f"uri {uri}", "header_up X-Bp-Client-Ip {remote_host}",
            "}"]


# The owner's decision DEC-17, option (a) (2026-12-17), after the security review: the
# broker's console, page and API alike, under /authz behind /auth/check like every page.
# The console (bulletproof-authz-broker, AAB_CONSOLE_BASE_PATH=/authz and
# AAB_CONSOLE_CREDENTIALS=same-origin, set by authz-broker-serve) sends every call under the
# prefix with the suite's cookie and its own bearer token. The sign-in question gets neither
# the Authorization header nor anything else of the broker's; the broker gets no Cookie and
# sends no Set-Cookie back; every answer is no-store and nosniff. GET only, on exactly the
# console's files and the read paths the console calls (one segment for a record id, anything
# else 404, escalations included), with a limit of at most 1000 (400) and a query of at most
# 2048 bytes (414); POST only to the two
# console sign-in records, with an Origin of exactly this request's scheme, host and port and at
# most 8 KB; every other method 403 with the command line to use instead. At most 16 connections to the broker's relay at once (it has
# 256, shared with a2a-gateway's decisions). tests/container/test_authz_broker.py checks it
# through the stack.
AUTHZ_READS = (r"^/authz/(console/([a-z0-9][a-z0-9_-]{0,63}\.(html|css|js|svg|png|ico|woff2))?"
               r"|health|v1/(whoami|policy|stats|spend|freezes|peps|tokens|ledger/verify|feed|replay"
               r"|federation/quarantine)|v1/records/[A-Za-z0-9_-]{1,64})$")
AUTHZ_RECORDS = r"^/authz/v1/console/(signin|signout)$"
# One Origin, exactly this request's scheme://host:port (a second Origin joins the placeholder's
# value with a comma, so it fails), and no Sec-Fetch-Site but same-origin (round-2 review, N5).
AUTHZ_FOREIGN = ('expression `{http.request.header.Origin} != {http.request.scheme} + "://" + '
                 '{http.request.hostport} || !({http.request.header.Sec-Fetch-Site} in ["", '
                 '"same-origin"])`')
AUTHZ_READ_ONLY = ('`{"detail":"the console behind the front door is read-only","cli":"docker compose '
                   'exec -T authz-broker /opt/bp/libexec/authz-broker-admin <aab command>"}`')
# A 400, not a 403: the sign-in page shows the "detail" of a 400, but reads every 403 as "This is
# a machine token" (console.js, call and machineRoleMessage) and would hide the reason.
AUTHZ_FOREIGN_HINT = ('`{"detail":"forbidden origin: the console takes a sign-in only from its own page, '
                      'over the scheme the stack itself is reached on. Behind a proxy that ends TLS '
                      '(https in the browser, http to the stack) it is refused: open the stack\'s own '
                      'http address (docs/trust.md)."}`')
# The console asks for 500 and 1000 records; the broker alone would allow 10000 on a replay,
# and the 16 connections are shared. Two limits join with a comma, so they fail too.
AUTHZ_BIG = ('expression `!({http.request.uri.query.limit} == "" || '
             '{http.request.uri.query.limit}.matches("^([0-9]{1,3}|1000)$"))`')
# Go's parser gives up on more than 10,000 parameters and Caddy then sees no limit at all, while
# the broker still reads it; so a query longer than any the console sends is refused first.
AUTHZ_LONG = "expression `size({http.request.uri.query}) > 2048`"
# The sign-in question carries neither the query nor X-Forwarded-Uri: with both, and a query of
# more than about 8 KB, the home app's server could answer 400 itself, before the 414 here.
AUTHZ = [
    "forward_auth bphome:8180 {", "uri /auth/check?", "header_up X-Bp-Client-Ip {remote_host}",
    "header_up -Authorization", "header_up -X-Forwarded-Uri", "}",
    "header {", "-Set-Cookie", "Cache-Control no-store", "X-Content-Type-Options nosniff", "defer", "}",
    "@authz_write {", "not method GET", "not {", "method POST", f"path_regexp {AUTHZ_RECORDS}", "}", "}",
    "header @authz_write Content-Type application/json",
    f"respond @authz_write {AUTHZ_READ_ONLY} 403",
    "@authz_bare path /authz /authz/ /authz/console",
    "redir @authz_bare /authz/console/ 308",
    "@authz_unknown {", "method GET", f"not path_regexp {AUTHZ_READS}", "}",
    'respond @authz_unknown "not found" 404',
    f"@authz_long {AUTHZ_LONG}",
    "header @authz_long Content-Type application/json",
    'respond @authz_long `{"detail":"the query is longer than 2048 bytes"}` 414',
    f"@authz_big {AUTHZ_BIG}",
    "header @authz_big Content-Type application/json",
    'respond @authz_big `{"detail":"limit must be a number up to 1000"}` 400',
    "@authz_foreign {", "method POST", AUTHZ_FOREIGN, "}",
    "header @authz_foreign Content-Type application/json",
    f"respond @authz_foreign {AUTHZ_FOREIGN_HINT} 400",
    "@authz_tokenless path_regexp ^/authz/(console/.*|health)$",
    "request_header @authz_tokenless -Authorization",
    *BODY_LIMIT,
    "uri strip_prefix /authz",
    "reverse_proxy authz-broker:8180 {", "header_up -Cookie", "transport http {",
    "max_conns_per_host 16", "dial_timeout 5s", "response_header_timeout 30s", "}", "}",
]
AUTHZ_ROUTES = [
    ("@authz path /authz /authz/*", []),
    ("route @authz {", AUTHZ),
]
AUTHZ_RELAYS = [("route @authz {", "authz-broker:8180")]


# Task 3.4 (docs/trust.md, option 1 through the front door): the docs-portal route removes
# the client's Authorization and X-Docs-Token first, then asks the home app's own question
# for it, /auth/docs-portal, whose 204 carries the portal's token; copy_headers puts that on
# the relayed request. tests/unit/test_front_door_trust.py pins the rule with mutants.
DOCS_STRIP = ["request_header -Authorization", "request_header -X-Docs-Token"]
DOCS_ASK = ["forward_auth bphome:8180 {", "uri /auth/docs-portal",
            "header_up X-Bp-Client-Ip {remote_host}", "copy_headers X-Docs-Token", "}"]
# After the strips and the question (PR 62 review 1, Low 1; since W12 after the question, so a
# client learns what exists only after the gate, Task 3.2, as on /memory/* and /compliance/*):
# any path but the portal's pages and health is 404 (its /docs, /redoc and /openapi.json load
# a CDN script on this origin), and any method but GET and HEAD is 405 (the portal has no
# other; the session cookie alone must not send it work from another page).
DOCS_GUARD = ["@docs_elsewhere not path /docs/ /docs/healthz /docs/p/*",
              'respond @docs_elsewhere "not found" 404',
              "@docs_write not method GET HEAD", 'header @docs_write Allow "GET, HEAD"',
              'respond @docs_write "method not allowed" 405']


def question(name: str, inner: list[str]) -> list[str]:
    """The forward_auth question of a service route, after the docs route's two strips."""
    start = len(DOCS_STRIP) if name == "route @docs_portal {" else 0
    end = inner.index("}", start) + 1
    return inner[start:end]


# Milestone 2's service API routes (Tasks 2.8, 2.5, 2.10, 2.3), merged into Milestone 3's
# gate on 2026-11-18: each is a route after the a2a-gateway one, strips its prefix and relays
# to its own container's gateway without the browser's Cookie. Since the owner's ruling of
# 2026-11-19 ("Sign-in on 4, keep 2", Codex audit run 1 of main, HIGH) each first asks the
# home app's /auth/check, the question every page is asked: after setup a request without a
# session is sent to /login, and the service's own token is still needed after it.
# metrics-engine's own root page stays 404 (it loads a third-party script); compliance passes
# GET and HEAD only.
MILESTONE_2_ROUTES = [
    ("@runtime_security path /api/runtime-security/*", []),
    ("route @runtime_security {", [*ask("/auth/check"), "uri strip_prefix /api/runtime-security",
                                   *to_service("runtime-security:8180")]),
    ("@metrics_engine path /api/metrics-engine/*", []),
    ("route @metrics_engine {", [*ask("/auth/check"), "uri strip_prefix /api/metrics-engine",
                                 "@metrics_ui path /", 'respond @metrics_ui "Not found" 404',
                                 *to_service("metrics-engine:8180")]),
    ("@compliance path /api/compliance/readyz /api/compliance/v1/summary", []),
    ("route @compliance {", [*ask("/auth/check"), "@compliance_write not method GET HEAD",
                             'header @compliance_write Allow "GET, HEAD"',
                             'respond @compliance_write "method not allowed" 405',
                             "uri strip_prefix /api/compliance",
                             *to_service("compliance:8180")]),
]
# The full views inside the home app's frame (the owner's ruling W12, 2026-11-23): each
# component's own pages under its prefix, after the service APIs and before the terminal.
# Each asks the home app first; memory's dashboard gets X-Bp-User from /auth/identity (its
# trusted-header sign-in), bpcd X-Bp-Identity from /auth/compliance (its identity mode), the
# docs portal its token from /auth/docs-portal (Task 3.4's route, moved from /api/docs-portal/).
# A POST passes on memory's search and bpcd's own write paths only, each with Origin exactly
# http://<Host>; bpcd gets no Origin (the front door's check stands for its own) and of the
# cookies only its bpc_session.
COMPLIANCE_POSTS = ("^/compliance/(gates/[^/]+/decide|projects/[^/]+/(documents|documents/[^/]+/"
                    "(sign|assign)|attestations|risks|risks/[^/]+/decide|audit/samples|"
                    "audit/bundle)|policies|signoffs)$")
SAME_ORIGIN = "not header Origin http://{http.request.hostport}"
MEMORY_ASK = ["forward_auth bphome:8180 {", "uri /auth/identity",
              "header_up X-Bp-Client-Ip {remote_host}", "copy_headers X-Bp-User", "}"]
COMPLIANCE_ASK = ["forward_auth bphome:8180 {", "uri /auth/compliance",
                  "header_up X-Bp-Client-Ip {remote_host}", "copy_headers X-Bp-Identity", "}"]
MEMORY_FRAME = [*MEMORY_ASK,
                "@memory_write {", "not method GET HEAD", "not {", "method POST",
                "path /memory/api/search", "}", "}",
                'header @memory_write Allow "GET, HEAD, POST"',
                'respond @memory_write "method not allowed" 405',
                "@memory_foreign {", "method POST", SAME_ORIGIN, "}",
                'respond @memory_foreign "forbidden origin" 403',
                "request_body {", "max_size 64KB", "}",
                "header -Set-Cookie",
                "uri strip_prefix /memory",
                "reverse_proxy memory-dashboard:8180 {", "header_up -Cookie",
                "header_up -Authorization", "}"]
COMPLIANCE_FRAME = [*COMPLIANCE_ASK,
                    "@compliance_closed path /compliance/v1 /compliance/v1/* /compliance/readyz "
                    "/compliance/healthz",
                    'respond @compliance_closed "Not found" 404',
                    "@compliance_other {", "not method GET HEAD", "not {", "method POST",
                    f"path_regexp {COMPLIANCE_POSTS}", "}", "}",
                    'header @compliance_other Allow "GET, HEAD, POST"',
                    'respond @compliance_other "method not allowed" 405',
                    "@compliance_foreign {", "method POST", SAME_ORIGIN, "}",
                    'respond @compliance_foreign "forbidden origin" 403',
                    "request_header -Origin",
                    "@compliance_no_session not header_regexp Cookie "
                    "(?:^|;\\s*)bpc_session=[A-Za-z0-9_-]{1,128}(?:;|$)",
                    "request_header @compliance_no_session -Cookie",
                    "@compliance_session header_regexp bpc Cookie "
                    "(?:^|;\\s*)(bpc_session=[A-Za-z0-9_-]{1,128})(?:;|$)",
                    "request_header @compliance_session Cookie {re.bpc.1}",
                    "uri strip_prefix /compliance",
                    "reverse_proxy compliance:8180 {", "header_up -Authorization", "}"]
DOCS_FRAME = [*DOCS_STRIP, *DOCS_ASK, *DOCS_GUARD, "uri strip_prefix /docs",
              *to_service("docs-portal:8180")]
FRAME_ROUTES = [
    ("@memory_frame path /memory/*", []),
    ("route @memory_frame {", MEMORY_FRAME),
    ("@compliance_frame path /compliance/*", []),
    ("route @compliance_frame {", COMPLIANCE_FRAME),
    ("@docs_portal path /docs/*", []),
    ("route @docs_portal {", DOCS_FRAME),
]
FRAME_RELAYS = [("route @memory_frame {", "memory-dashboard:8180"),
                ("route @compliance_frame {", "compliance:8180"),
                ("route @docs_portal {", "docs-portal:8180")]
# Every route block that relays to a service's own API, in the file's order.
SERVICE_ROUTES = [("route @event_router {", "event-router:8180"),
                  ("route @a2a_keyed {", "a2a-gateway:8180"),
                  ("route @runtime_security {", "runtime-security:8180"),
                  ("route @metrics_engine {", "metrics-engine:8180"),
                  ("route @compliance {", "compliance:8180")]
# The two token-only service APIs (docs/trust.md): machine clients with event-router's token
# or a2a-gateway's X-API-Key, so Caddy asks only whether setup is complete. Every other
# service route is a signed-in one.
TOKEN_ONLY_ROUTES = ("route @event_router {", "route @a2a_keyed {")
SIGNED_IN_ROUTES = tuple(name for name, _ in SERVICE_ROUTES if name not in TOKEN_ONLY_ROUTES)
# event-router's two token-free routes (its _PUBLIC_PATHS and its static mount), closed at
# the front door: Caddy answers them 404 itself, after the setup question and before the
# prefix is stripped, so its path matcher reads the path the client sent (any case, slashes
# merged, percent-encoding decoded) exactly as it read it for the route itself.
ROUTER_CLOSED = ("/api/event-router/metrics /api/event-router/metrics/* "
                 "/api/event-router/static /api/event-router/static/*")
ROUTER_CLOSED_LINES = [f"@router_closed path {ROUTER_CLOSED}",
                       'respond @router_closed "Not found" 404']


def code_of(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def statements(text: str | None = None) -> list[tuple[str, list[str]]]:
    """The site's one route block as its statements, in order: (first line, the lines inside
    its braces), read by indentation (a tab per level, as the file is written)."""
    code = code_of(CADDYFILE.read_text() if text is None else text)
    site = code[code.index("\n:8080 {\n"):]
    lines = [line for line in site.splitlines() if line.strip()]
    assert lines[0] == ":8080 {" and lines[1] == "\troute {", lines[:2]
    assert lines[-2:] == ["\t}", "}"], lines[-2:]
    out: list[tuple[str, list[str]]] = []
    for line in lines[2:-2]:
        assert line.startswith("\t\t"), f"a line outside the route block: {line!r}"
        if not line.startswith("\t\t\t") and line != "\t\t}":
            out.append((line.strip(), []))
        elif line != "\t\t}":
            out[-1][1].append(line.strip())
    return out


def test_every_request_goes_through_the_gate_in_order():
    """Milestone 3 spec 2.2, "Caddy, in order": the whole site is one route block and these
    are its statements. Anything added, removed or moved fails here."""
    home = " ".join(p for p in home_app.FRONT_ROUTES if p not in home_gate.OPEN_PATHS)
    assert "/login" not in home and "/logout" not in home
    assert statements() == [
        ("request_header -X-Bp-*", []),
        ("header -X-Docs-Token", []),
        ("@badhost not host localhost 127.0.0.1 ::1 front", []),
        ('respond @badhost "misdirected request" 421', []),
        ('@badport not header_regexp Host ^(?:\\[[0-9A-Fa-f:.]+\\]|[^:\\[\\]]+)(?::[0-9]{1,5})?$', []),
        ('respond @badport "misdirected request" 421', []),
        ("@front_health path /healthz/front", []),
        ("handle @front_health {", [*READ_ONLY, 'respond "front: ok: caddy answers" 200']),
        ("@favicon path /favicon.ico", []),
        ("handle @favicon {", FAVICON),
        ("@auth path /auth/*", []),
        ('respond @auth "Not found" 404', []),
        ("@open path /healthz /static/*", []),
        ("handle @open {", [*READ_ONLY, *TO_HOME]),
        ("@forms path /setup /login /logout /approvals/decide /codehardener/scan /prd/approve "
         "/design/decide", []),
        ("handle @forms {", [*FORMS, *BODY_LIMIT, *TO_HOME]),
        ("@prd_save path /prd/save", []),
        ("handle @prd_save {", [*PRD_SAVE, *TO_HOME]),
        ("@design_save path /design/save", []),
        ("handle @design_save {", [*DESIGN_SAVE, *TO_HOME]),
        ("@design_images path /design/images", []),
        ("handle @design_images {", [*DESIGN_IMAGES, *TO_HOME]),
        ("@event_router path /api/event-router/*", []),
        ("route @event_router {", [*ask("/auth/ready"), *ROUTER_CLOSED_LINES,
                                   "uri strip_prefix /api/event-router",
                                   *to_service("event-router:8180")]),
        (f"@a2a_keyed path {KEYED}", []),
        ("route @a2a_keyed {", [*ask("/auth/ready"), "@a2a_no_key not header X-API-Key *",
                                'respond @a2a_no_key "missing X-API-Key" 401',
                                "uri strip_prefix /api/a2a-gateway",
                                *to_service("a2a-gateway:8180")]),
        *MILESTONE_2_ROUTES,
        *AUTHZ_ROUTES,
        *FRAME_ROUTES,
        ("@terminal_ws path /terminal/ws", []),
        ("route @terminal_ws {", TERMINAL),
        # The site's last question passes on no Authorization header: a bearer token sent
        # to a path no route claims never reaches the home app (security review, G4).
        ("forward_auth bphome:8180 {", [*ask("/auth/check")[1:-1], "header_up -Authorization"]),
        (f"@home path {home}", []),
        ("handle @home {", [*READ_ONLY, *TO_HOME]),
        ("@design_image path /design/image", []),
        ("handle @design_image {", [*IMAGE_READ_ONLY, *TO_HOME]),
        ('respond "Not found" 404', []),
    ]


def test_the_open_paths_are_the_gate_s_own():
    """What Caddy relays without asking is what the home app's gate leaves open, and nothing
    else: /healthz and the static files (GET and HEAD), and /setup and /login (Task 3.2:
    these also take a POST). /logout is relayed with them, because a POST passes on exactly
    the app's form paths; the app itself asks for the session there. The app's own
    check, /healthz/home, is open in the app (its container asks it) and not routed here;
    /auth/* is never relayed as a client's request."""
    rows = dict(statements())
    read_only = next(first for first in rows if first.startswith("@open path ")).split()[2:]
    forms = [path for first in rows if first.startswith((
                 "@forms path ", "@prd_save path ", "@design_save path ", "@design_images path "))
             for path in first.split()[2:]]
    opened = read_only + forms
    assert set(forms) == set(home_gate.FORM_PATHS) == set(home_app.FORM_METHODS)
    # /logout, (Task 5.2) /approvals/decide, /codehardener/scan, the PRD page's two and the Design
    # page's three need a session; the app asks for it.
    signed_in = {"/logout", "/approvals/decide", "/codehardener/scan", "/prd/save", "/prd/approve",
                 "/design/save", "/design/images", "/design/decide"}
    assert set(opened) - signed_in == (
        set(home_gate.OPEN_PATHS) - {home_app.HEALTH_ROUTE}) | {"/static/*"}
    assert "/logout" not in home_gate.OPEN_PATHS, "sign-out needs the session it ends"
    assert "/approvals/decide" not in home_gate.OPEN_PATHS, "a decision needs a session"
    assert "/codehardener/scan" not in home_gate.OPEN_PATHS, "a scan needs a session"
    assert home_gate.STATIC_PREFIX == "/static/"
    assert not signed_in & set(home_gate.OPEN_PATHS)
    # POST passes in the forms' four blocks only; every other block that reaches the home app is GET
    # and HEAD.
    assert rows["handle @forms {"][:3] == FORMS
    posts = [first for first, inner in statements() if any("POST" in line for line in inner)]
    # DEC-17 (a): and the broker console's two sign-in records (AUTHZ); every other method
    # there is answered 403 by Caddy itself.
    assert posts == ["handle @forms {", "handle @prd_save {", "handle @design_save {",
                     "handle @design_images {", "route @authz {", "route @memory_frame {",
                     "route @compliance_frame {"]
    home = next(first for first in rows if first.startswith("@home path ")).split()[2:]
    assert set(home) == set(home_app.FRONT_ROUTES) - {"/healthz"}
    assert not set(home) & set(opened)
    assert (home_gate.AUTH_CHECK, home_gate.AUTH_READY) == ("/auth/check", "/auth/ready")
    for path in ("/healthz/home", "/healthz/front", "/auth/check", "/auth/ready"):
        assert path not in opened and path not in home, path


def test_the_body_limit_covers_the_form_paths_only():
    """The 8 KB request_body limit is the form paths' own (/setup, /login, /logout: the home
    app reads at most 8 KiB of a form, csrf.py). It sits inside "handle @forms", before the
    relay, and nowhere else but the PRD editor's own, larger one: the service API routes had no limit before Milestone 3, and an
    event, an invoke or an MCP request larger than 8 KB must reach its service as before
    (tests/container/test_gate.py::test_api_bodies_have_no_front_door_limit)."""
    rows = statements()
    limited = [first for first, inner in rows
               if first.startswith("request_body") or "request_body {" in inner]
    # W12: and memory's search, at most 64 KB, inside its own frame route; DEC-17 (a): and the
    # broker console's two sign-in records, at most 8 KB, inside its route (the broker reads a
    # body before it checks the token).
    # And the two editors' forms, at most 1 MB: the home app reads at most MAX_FORM of them; and
    # a design's images, at most 9 MB: the home app reads at most MAX_UPLOAD.
    assert limited == ["handle @forms {", "handle @prd_save {", "handle @design_save {",
                       "handle @design_images {", "route @authz {",
                       "route @memory_frame {"], limited
    assert prdpage.MAX_FORM < 1_000_000 and designpage.MAX_UPLOAD < 9_000_000
    forms = dict(rows)["handle @forms {"]
    assert forms == [*FORMS, *BODY_LIMIT, *TO_HOME]
    assert forms.index("request_body {") < forms.index("reverse_proxy bphome:8180 {")
    code = code_of(CADDYFILE.read_text())
    assert code.count("request_body") == 6 and code.count("max_size") == 6, code
    # Every statement that relays to a service's own gateway is free of the limit, but
    # memory's frame route and the broker's API route.
    api = [(first, inner) for first, inner in rows
           if any(line.startswith("reverse_proxy ") and "bphome" not in line for line in inner)]
    assert [first for first, _ in api] == [*(first for first, _ in SERVICE_ROUTES),
                                           *(first for first, _ in AUTHZ_RELAYS),
                                           *(first for first, _ in FRAME_RELAYS),
                                           "route @terminal_ws {"]
    for first, inner in api:
        if first in ("route @memory_frame {", "route @authz {"):
            continue
        assert not any("request_body" in line or "max_size" in line for line in inner), first
    # The reader can fail: the limit back at the top of the block is a statement of its own.
    # (The same three lines are in the broker's API route too; the first is the forms'.)
    text = CADDYFILE.read_text()
    block = "\t\t\trequest_body {\n\t\t\t\tmax_size 8KB\n\t\t\t}\n"
    assert text.count(block) == 2
    assert text.index(block) < text.index("\t\t@authz path /authz /authz/*\n")
    site_wide = text.replace(block, "", 1).replace(
        "\t\t@front_health path", "\t\trequest_body {\n\t\t\tmax_size 8KB\n\t\t}\n\n"
        "\t\t@front_health path", 1)
    assert ("request_body {", ["max_size 8KB"]) in statements(site_wide)
    assert dict(statements(site_wide))["handle @forms {"] == [*FORMS, *TO_HOME]


def test_caddy_sends_exactly_the_home_routes_to_bphome():
    """Milestone 3, slice S1: the home app is in another container, reached through its
    gateway's relay. Task 3.1: every request Caddy sends it, the forward_auth questions
    included, carries the peer address in X-Bp-Client-Ip, set after the client's own X-Bp-*
    headers were removed."""
    text = CADDYFILE.read_text()
    code = code_of(text)
    assert "127.0.0.1:" not in code and ":8001" not in code, code
    assert not re.search(r"reverse_proxy \S+:8099", text), "/healthz still goes to a gateway"
    assert set(re.findall(r"reverse_proxy (\S+)", code)) == {
        "bphome:8180", *(upstream for _, upstream in SERVICE_ROUTES),
        *(upstream for _, upstream in AUTHZ_RELAYS),
        *(upstream for _, upstream in FRAME_RELAYS), "workspace:8180"}
    assert set(re.findall(r"forward_auth (\S+)", code)) == {"bphome:8180"}
    to_home = re.findall(r"(?:reverse_proxy|forward_auth) bphome:8180 \{\n(.*?)\n\t+\}(?=\n)",
                         code, re.S)
    # Slice S9: one more question to the home app, the terminal route's /auth/check; W12:
    # one per frame route; DEC-17 (a): one per broker route.
    # Four more: the two editors' forms, a design's images and one image.
    n = 4 + len(SERVICE_ROUTES) + len(AUTHZ_RELAYS) + len(FRAME_RELAYS) + 1 + 4
    assert len(to_home) == code.count("bphome:8180") == n, to_home
    for block in to_home:
        assert "header_up X-Bp-Client-Ip {remote_host}" in block, block
    assert code.index("request_header -X-Bp-*") < code.index("bphome:8180")
    # The strip, one X-Bp-Client-Ip per question and relay to the home app, and W12's two
    # copied identity headers.
    assert code.count("X-Bp-") == 1 + n + 2
    assert not re.search(r"^\s*log\b", text, re.M), "an access log would hold request headers"
    # Task 3.4: docs-portal's token on its own route's question; W12: X-Bp-User and
    # X-Bp-Identity on the memory and compliance frame routes' questions, nowhere else.
    assert re.findall(r"copy_headers (.+)", code) == ["X-Bp-User", "X-Bp-Identity", "X-Docs-Token"]
    assert "trusted_proxies" not in code


def test_caddy_answers_healthz_front_itself():
    """Milestone 3, slice S1: /healthz/front is answered by Caddy alone (GET and HEAD, 405 to
    anything else), with no upstream, so the front container's health is Caddy's own and
    not the home app's; it comes before every route that needs the home app."""
    rows = statements()
    firsts = [first for first, _ in rows]
    assert dict(rows)["handle @front_health {"] == [*READ_ONLY,
                                                    'respond "front: ok: caddy answers" 200']
    assert firsts.index("handle @front_health {") < min(
        i for i, (first, inner) in enumerate(rows) if "bphome:8180" in first + " ".join(inner))
    code = code_of(CADDYFILE.read_text()).splitlines()
    assert [line.strip() for line in code if "/healthz/front" in line] == [
        "@front_health path /healthz/front"]


def test_caddy_answers_the_favicon_itself():
    """Release-one blocker 0: a browser asks for /favicon.ico after every page. Sent on to the
    last question it was 302 /setup (or /login), which the browser followed as an image, and
    that form page's new bp_csrf cookie voided the form on screen. Caddy answers it itself:
    204 to GET and HEAD, 405 with Allow to anything else, no upstream and no cookie, before
    every forward_auth question and every relay to the home app."""
    rows = statements()
    firsts = [first for first, _ in rows]
    inner = dict(rows)["handle @favicon {"]
    assert inner == FAVICON == [*READ_ONLY, "respond 204"]
    assert firsts.index("@favicon path /favicon.ico") + 1 == firsts.index("handle @favicon {")
    assert not any(word in line for line in inner
                   for word in ("reverse_proxy", "forward_auth", "Set-Cookie", "bphome"))
    upstream = [i for i, (first, block) in enumerate(rows)
                if "forward_auth" in " ".join([first, *block]) or
                "reverse_proxy" in " ".join([first, *block])]
    assert upstream and firsts.index("handle @favicon {") < min(upstream)
    assert firsts.index("handle @favicon {") == firsts.index("handle @front_health {") + 2
    code = code_of(CADDYFILE.read_text()).splitlines()
    assert [line.strip() for line in code if "favicon" in line] == [
        "@favicon path /favicon.ico", "handle @favicon {"]


def test_each_service_api_goes_to_its_own_gateway():
    """Plan Revision 8, call 9: /api/<svc>/* goes to that service's own container, through its
    gateway's relay on :8180 (the prefix is stripped); no route names the old shared
    container. Task 3.1 (spec open call 16): only after the home app said 204, so nothing is
    relayed before setup is complete, whatever token the request carries: /auth/ready for the
    two token-only APIs, /auth/check (setup complete and signed in) for the four others since
    the owner's ruling of 2026-11-19."""
    rows = dict(statements())
    for name, upstream in SERVICE_ROUTES:
        inner = rows[name]
        want = ask("/auth/ready") if name in TOKEN_ONLY_ROUTES else ask("/auth/check")
        assert question(name, inner) == want, name
        assert inner[-3:] == to_service(upstream), name
        assert sum(1 for line in inner if line.startswith("reverse_proxy ")) == 1, name
    text = CADDYFILE.read_text()
    assert "python-services" not in text
    assert "handle_path" not in code_of(text), "a route without the /auth/ready question"


def test_no_service_is_sent_the_browser_s_cookie():
    """Review of Milestone 3, finding 1: bp_session and bp_csrf are the home app's. The two
    relays to a service's own gateway (event-router, the keyed a2a-gateway routes) remove
    the request's Cookie header, so no other container ever holds a live admin session;
    each service has its own token or key. Every request to the home app keeps the header:
    its pages and forms read it, and so does /auth/check. /auth/ready reads nothing of the
    request (tests/unit/test_bphome_gate.py::test_api_paths_closed_until_setup), so the
    question in front of the two relays needs no cookie either, and Caddy asks it before
    the relay's header_up applies."""
    rows = statements()
    code = code_of(CADDYFILE.read_text())
    relays = [(first, inner[inner.index(line):]) for first, inner in rows for line in inner
              if line.startswith("reverse_proxy ")]
    assert [(first, block[0].split()[1]) for first, block in relays] == [
        ("handle @open {", "bphome:8180"), ("handle @forms {", "bphome:8180"),
        ("handle @prd_save {", "bphome:8180"), ("handle @design_save {", "bphome:8180"),
        ("handle @design_images {", "bphome:8180"),
        *SERVICE_ROUTES, *AUTHZ_RELAYS, *FRAME_RELAYS, ("route @terminal_ws {", "workspace:8180"),
        ("handle @home {", "bphome:8180"), ("handle @design_image {", "bphome:8180")]
    for first, block in relays:
        if "bphome" in block[0]:
            assert block == TO_HOME, first
        elif first == "route @authz {":
            # DEC-17 (a): no Cookie to the broker, and at most 16 connections to its relay.
            assert block == AUTHZ[-8:], first
        elif first == "route @memory_frame {":
            assert block == MEMORY_FRAME[-4:], first
        elif first == "route @compliance_frame {":
            # bpcd's own cookie is all it gets: the rewrite above its relay (W12).
            assert block == COMPLIANCE_FRAME[-3:], first
        elif "workspace" in block[0]:
            # Slice S9: the terminal's relay drops Authorization too (no credential of any
            # kind reaches the container bp controls).
            assert block == ["reverse_proxy workspace:8180 {", "header_up -Cookie",
                             "header_up -Authorization", "}"], first
        else:
            assert block == to_service(block[0].split()[1]), first
    # Once per relay to a container other than bphome (each service relay and the terminal's),
    # and nowhere else: not site-wide (request_header), not in a forward_auth question, not in
    # a relay to the home app. The one more line naming the header is the terminal's: its
    # answer's Set-Cookie is dropped.
    # The service relays, the broker's (DEC-17 (a)), memory's and the docs portal's frame
    # relays and the terminal's;
    # the three Set-Cookie drops (the terminal's, memory's and, in its header block, the
    # broker console's) and compliance's four lines that cut its Cookie to bpc_session.
    n = len(SERVICE_ROUTES) + len(AUTHZ_RELAYS) + 2
    assert code.count("header_up -Cookie") == n + 1, code
    assert code.count("Cookie") == n + 1 + 3 + 4 and code.count("header -Set-Cookie") == 2, code
    assert code.count("\t\t\t\t-Set-Cookie\n") == 1, code

    def cookie_lines_to_home(rows: list[tuple[str, list[str]]]) -> list[str]:
        """The lines that name Cookie in a statement that asks or relays to the home app.
        The service routes are left to the loop below: their question to the home app is
        their first four lines, and their own relay is where the header is removed."""
        return [line for first, inner in rows if "bphome" in " ".join([first, *inner])
                and not first.startswith("route @") for line in [first, *inner]
                if "Cookie" in line]

    assert cookie_lines_to_home(rows) == []
    for first, inner in rows:
        if first.startswith("route @"):
            assert "Cookie" not in " ".join(inner[:4]), first
    # Every relay to a container other than bphome drops the Cookie header (slice S9 rule).
    for first, inner in rows:
        for i, line in enumerate(inner):
            if line.startswith("reverse_proxy ") and "bphome" not in line:
                if first == "route @compliance_frame {":
                    assert inner[i - 5:i - 1] == COMPLIANCE_FRAME[-8:-4], first
                    continue
                assert "header_up -Cookie" in inner[i:inner.index("}", i)], first
    # The reader can fail: a relay that passes the cookie on is another statement list.
    text = CADDYFILE.read_text()
    # So can the line above. The question every other request is asked, /auth/check, is a
    # statement at the top level: "bphome" is in its first line, not inside its braces.
    check = "\t\tforward_auth bphome:8180 {\n\t\t\turi /auth/check\n"
    assert text.count(check) == 1
    assert cookie_lines_to_home(statements(text.replace(
        check, check + "\t\t\theader_up -Cookie\n", 1))) == ["header_up -Cookie"]
    relay = "\t\t\treverse_proxy bphome:8180 {\n"
    assert text.count(relay) == 7
    assert cookie_lines_to_home(statements(text.replace(
        relay, relay + "\t\t\t\theader_up -Cookie\n"))) == ["header_up -Cookie"] * 7
    passing = text.replace("reverse_proxy event-router:8180 {\n\t\t\t\theader_up -Cookie\n"
                           "\t\t\t}\n", "reverse_proxy event-router:8180\n", 1)
    assert passing != text
    assert dict(statements(passing))["route @event_router {"][-1] == \
        "reverse_proxy event-router:8180"


def test_no_route_relays_a_page_or_a_static_file_from_workspace():
    """Slice S9 (the lane's design, departing from spec N11a): the browser gets no page and no
    script from the workspace container, which bp, the agent's user, controls. The one route
    to it is the socket, for the exact path /terminal/ws; /terminal and /static/* stay the home
    app's, and nothing else names the container."""
    rows = statements()
    code = code_of(CADDYFILE.read_text())
    assert code.count("workspace:8180") == 1
    holders = [first for first, inner in rows if any("workspace" in line for line in inner)]
    assert holders == ["route @terminal_ws {"]
    assert dict(rows)["route @terminal_ws {"] == TERMINAL
    assert ("@terminal_ws path /terminal/ws", []) in rows
    home = next(first for first in dict(rows) if first.startswith("@home path ")).split()[2:]
    assert "/terminal" in home and not [p for p in home if p.startswith("/terminal/")]
    opened = next(first for first in dict(rows) if first.startswith("@open path ")).split()[2:]
    assert opened == ["/healthz", "/static/*"]
    # The route comes after the Host check, and its own question comes before its relay.
    firsts = [first for first, _ in rows]
    assert firsts.index("route @terminal_ws {") > firsts.index(
        'respond @badhost "misdirected request" 421')
    assert firsts.index("route @terminal_ws {") < firsts.index("forward_auth bphome:8180 {")


def test_the_terminal_route_s_checks_can_fail():
    """The reader sees a terminal route that lost its question, its origin check or its exact
    path check."""
    text = CADDYFILE.read_text()
    # The question is anchored on the route's own first line: since PR 55 the four signed-in
    # service routes ask the same /auth/check block, at the same depth.
    opener = "\t\troute @terminal_ws {\n"
    for gone, kept in (("\t\t\t@terminal_foreign not header Origin http://{http.request.hostport}\n"
                        "\t\t\trespond @terminal_foreign \"forbidden origin\" 403\n", ""),
                       (opener + "\t\t\tforward_auth bphome:8180 {\n\t\t\t\turi /auth/check\n"
                        "\t\t\t\theader_up X-Bp-Client-Ip {remote_host}\n\t\t\t}\n", opener),
                       ("\t\t\trespond @terminal_not_exact \"Not found\" 404\n", ""),
                       ("reverse_proxy workspace:8180 {\n\t\t\t\theader_up -Cookie\n"
                        "\t\t\t\theader_up -Authorization\n",
                        "reverse_proxy workspace:8180 {\n\t\t\t\theader_up -Cookie\n")):
        assert text.count(gone) == 1, gone
        assert dict(statements(text.replace(gone, kept, 1)))["route @terminal_ws {"] != TERMINAL


def test_the_gate_statements_can_fail():
    """The reader above sees what it must: a statement moved before the Host check, or a
    relay without the question, changes its result."""
    text = CADDYFILE.read_text()
    moved = text.replace("\t\trequest_header -X-Bp-*\n", "", 1).replace(
        "\t\t@front_health path", "\t\trequest_header -X-Bp-*\n\n\t\t@front_health path", 1)
    assert moved != text and statements(moved) != statements()
    # After the Host check and the port guard (W12 r1, finding 7): five statements in.
    assert [first for first, _ in statements(moved)].index("request_header -X-Bp-*") == 5
    open_api = text.replace("\t\t\tforward_auth bphome:8180 {\n\t\t\t\turi /auth/ready\n"
                            "\t\t\t\theader_up X-Bp-Client-Ip {remote_host}\n\t\t\t}\n", "", 1)
    assert open_api != text
    assert dict(statements(open_api))["route @event_router {"][0] == ROUTER_CLOSED_LINES[0]


def test_front_health_check_asks_healthz_front():
    text = HEALTHCHECK.read_text()
    assert re.search(r'^DEFAULT_URL = "http://127\.0\.0\.1:8080/healthz/front"$', text, re.M)


def test_caddy_sends_only_bpcd_s_two_read_paths_to_its_own_gateway():
    """Task 2.3 (spec check finding 7; plan Revision 8, call 10 c): bpcd is reached through
    its own container's gateway relay (compliance:8180), and only at two paths:
    /api/compliance/readyz, its health check that reads the ledger, and
    /api/compliance/v1/summary, the read-only summary (bpcd checks its token) that the
    Compliance panel will show. GET and HEAD only (405 with Allow here otherwise). The
    ingest route and every other bpcd API path answer 404 here; since W12 (2026-11-23) its
    portal is the frame route /compliance/* (test_the_frame_routes_are_exactly_these). Since the merge of
    Milestone 3 the route asks the home app first and drops the browser's Cookie, like every
    service route; since the owner's ruling of 2026-11-19 it asks /auth/check, so the summary
    needs a session as well as bpcd's token."""
    rows = dict(statements())
    assert rows["@compliance path /api/compliance/readyz /api/compliance/v1/summary"] == []
    inner = rows["route @compliance {"]
    assert inner[:4] == ask("/auth/check")
    assert inner[4:7] == ["@compliance_write not method GET HEAD",
                          'header @compliance_write Allow "GET, HEAD"',
                          'respond @compliance_write "method not allowed" 405']
    assert inner[7] == "uri strip_prefix /api/compliance"
    assert inner[8:] == to_service("compliance:8180")
    text = CADDYFILE.read_text()
    code = code_of(text)
    assert code.count("compliance:8180") == 2  # this route and the frame route
    assert "handle_path /api/compliance/" not in code
    # The route comes before the session question and the catch-all, and the header
    # comment names it.
    firsts = [first for first, _ in statements()]
    assert firsts.index("route @compliance {") < firsts.index("forward_auth bphome:8180 {")
    assert "/api/compliance/readyz, /api/compliance/v1/summary" in text.split("{", 1)[0]


def test_four_service_apis_need_the_sign_in():
    """Codex audit run 1 of main, HIGH, and the owner's ruling of 2026-11-19 ("Sign-in on 4,
    keep 2"): runtime-security, metrics-engine, docs-portal and compliance ask the home app's
    /auth/check, so after setup a request without a session gets the same 302 /login as
    every other signed-in path, and each service's own token is still needed after it.
    event-router and the keyed a2a-gateway routes are the only questions to /auth/ready:
    machine clients, by token or X-API-Key (docs/trust.md). Every relay to a service still
    drops the Cookie, and no question to the home app does: /auth/check reads the
    bp_session cookie, as the site's last question does."""
    rows = statements()
    by_name = dict(rows)
    # W12: docs-portal's route is a frame route now (/docs/*), with its own question.
    assert set(SIGNED_IN_ROUTES) == {"route @runtime_security {", "route @metrics_engine {",
                                     "route @compliance {"}
    for name in SIGNED_IN_ROUTES:
        assert question(name, by_name[name]) == ask("/auth/check"), name
    ready = [first for first, inner in rows if inner[:4] == ask("/auth/ready")]
    assert ready == list(TOKEN_ONLY_ROUTES), ready
    code = code_of(CADDYFILE.read_text())
    # The broker console (DEC-17 (a)) asks /auth/check, page and API alike
    # (test_the_authz_broker_console_is_read_only).
    assert code.count("uri /auth/ready") == 2, "a third route asks only whether setup is done"
    # The three that ask /auth/check, the site's last question, the terminal's socket route
    # (M4 slice S9) and the broker console's page (DEC-17 (a)); each frame route asks its own
    # (W12).
    assert code.count("uri /auth/check") == len(SIGNED_IN_ROUTES) + 3
    assert code.count("uri /auth/docs-portal") == 1
    assert code.count("uri /auth/identity") == 1 and code.count("uri /auth/compliance") == 1
    for name, upstream in SERVICE_ROUTES:
        inner = by_name[name]
        assert inner[-3:] == to_service(upstream), name
        assert "Cookie" not in " ".join(question(name, inner)), name
    # The test can fail: one signed-in route put back on /auth/ready is a third.
    text = CADDYFILE.read_text()
    block = ("\t\troute @runtime_security {\n\t\t\tforward_auth bphome:8180 {\n"
             "\t\t\t\turi /auth/check\n")
    assert text.count(block) == 1
    spoiled = statements(text.replace(block, block.replace("/auth/check", "/auth/ready"), 1))
    assert [first for first, inner in spoiled if inner[:4] == ask("/auth/ready")] == [
        *TOKEN_ONLY_ROUTES, "route @runtime_security {"]


def test_event_router_metrics_and_static_are_closed_before_the_relay():
    """The owner's ruling of 2026-11-19: event-router's two routes that need no token, its
    /metrics (counters, its _PUBLIC_PATHS) and /static/*, answer Caddy's own 404 at the
    front door, even with the token, and are never relayed. The matcher is Caddy's path
    matcher on the client's path (before strip_prefix), the one that chose the route, so
    every spelling it takes for /api/event-router/metrics (case, doubled slashes, an
    encoded letter) is closed with it; a trailing slash is closed by /metrics/*. It comes
    after the /auth/ready question (before setup the route is 503, as every service path is)
    and before the prefix is stripped and the request relayed."""
    inner = dict(statements())["route @event_router {"]
    assert inner == [*ask("/auth/ready"), *ROUTER_CLOSED_LINES,
                     "uri strip_prefix /api/event-router", *to_service("event-router:8180")]
    closed = ROUTER_CLOSED_LINES[0].split()[2:]
    assert closed == ["/api/event-router/metrics", "/api/event-router/metrics/*",
                      "/api/event-router/static", "/api/event-router/static/*"]
    assert inner.index(ROUTER_CLOSED_LINES[1]) < inner.index("uri strip_prefix /api/event-router")
    assert inner.index(ROUTER_CLOSED_LINES[1]) < inner.index("reverse_proxy event-router:8180 {")
    code = code_of(CADDYFILE.read_text())
    assert code.count("@router_closed") == 2
    # The test can fail: the 404 moved after the relay is another statement list.
    text = CADDYFILE.read_text()
    lines = "".join(f"\t\t\t{line}\n" for line in ROUTER_CLOSED_LINES)
    assert text.count(lines) == 1
    relay = ("\t\t\treverse_proxy event-router:8180 {\n\t\t\t\theader_up -Cookie\n"
             "\t\t\t}\n")
    late = text.replace(lines, "", 1).replace(relay, relay + lines, 1)
    assert dict(statements(late))["route @event_router {"][-2:] == ROUTER_CLOSED_LINES


def test_the_frame_routes_are_exactly_these():
    """W12 (2026-11-23): the three frame routes, after the service APIs and before the
    terminal's and the site's last question. Each asks the home app first, so nothing of a
    component is reached without a session; the identity headers come only from that answer
    (X-Bp-* is removed from every client request first)."""
    rows = statements()
    firsts = [first for first, _ in rows]
    start = firsts.index("@memory_frame path /memory/*")
    assert rows[start:start + len(FRAME_ROUTES)] == FRAME_ROUTES
    assert firsts.index("route @compliance {") < start
    assert start + len(FRAME_ROUTES) == firsts.index("@terminal_ws path /terminal/ws")
    for name, inner in FRAME_ROUTES[1::2]:
        ask_at = 0 if name != "route @docs_portal {" else len(DOCS_STRIP)
        assert inner[ask_at] == "forward_auth bphome:8180 {", name
    # The exact /memory, /compliance and /docs stay the home app's frame pages.
    home = next(first for first in firsts if first.startswith("@home path ")).split()[2:]
    assert {"/memory", "/compliance", "/docs"} <= set(home)
    assert not [p for p in home if p.startswith(("/memory/", "/compliance/", "/docs/"))]
    # /api/docs-portal/* is retired: nothing routes it, so it is the site's last 404.
    assert "/api/docs-portal" not in code_of(CADDYFILE.read_text())


def test_the_authz_broker_console_is_read_only():
    """The owner's decision DEC-17, option (a) (2026-12-17), as reworked after the security
    review: authz-broker's console behind the front door, read-only (AUTHZ_ROUTES), after the
    service APIs and before the frame routes. Every /authz path, page and API alike, asks
    /auth/check; nothing else in the site relays to the broker."""
    rows = statements()
    firsts = [first for first, _ in rows]
    start = firsts.index("@authz path /authz /authz/*")
    assert rows[start:start + len(AUTHZ_ROUTES)] == AUTHZ_ROUTES
    assert firsts[start - 1] == "route @compliance {"
    assert firsts[start + len(AUTHZ_ROUTES)] == "@memory_frame path /memory/*"
    code = code_of(CADDYFILE.read_text())
    assert code.count("authz-broker:8180") == 1 and code.count("uri strip_prefix /authz") == 1
    # No route at the site root reaches the broker any more: /health and /v1/* are the home
    # app's 404 after the sign-in question, like any other unclaimed path.
    for root in (" /health ", " /health\n", " /v1/", "@authz_api", "@authz_console"):
        assert root not in code, root
    # The read paths, matched exactly (one segment for an id), are the console's own reads;
    # none of them is a write, and the ledger export is not offered (authz-broker-admin
    # refuses it too).
    reads = re.compile(AUTHZ_READS)
    for ok in ("/authz/console/", "/authz/console/index.html", "/authz/console/kit.js",
               "/authz/health", "/authz/v1/policy", "/authz/v1/feed", "/authz/v1/ledger/verify",
               "/authz/v1/records/dcn_01JABCDEFGHJKMNPQRSTVWXYZ0"):
        assert reads.match(ok), ok
    for no in ("/authz/v1/escalations", "/authz/v1/escalations/esc_1", "/authz/v1/ledger/export", "/authz/v1/records/a/b", "/authz/v1/records/",
               "/authz/v1/escalations/e1/approve", "/authz/v1/feed/stream", "/authz/v1/agents",
               "/authz/v1/policy/propose", "/authz/console/../x", "/authz/console/a/b.js",
               "/authz/v1/policyx", "/authz/v1/tokens/reload", "/health", "/v1/policy"):
        assert not reads.match(no), no
    # The reader can fail: each of these is another statement list.
    text = CADDYFILE.read_text()
    for gone, kept in (
            ("\t\t\t\turi /auth/check?\n\t\t\t\theader_up X-Bp-Client-Ip {remote_host}\n"
             "\t\t\t\theader_up -Authorization\n\t\t\t\theader_up -X-Forwarded-Uri\n\t\t\t}\n\t\t\theader {",
             "\t\t\t\turi /auth/ready?\n\t\t\t\theader_up X-Bp-Client-Ip {remote_host}\n"
             "\t\t\t\theader_up -Authorization\n\t\t\t\theader_up -X-Forwarded-Uri\n\t\t\t}\n\t\t\theader {"),
            ("\t\t\t\theader_up -Authorization\n\t\t\t\theader_up -X-Forwarded-Uri\n\t\t\t}\n\t\t\theader {",
             "\t\t\t\theader_up -X-Forwarded-Uri\n\t\t\t}\n\t\t\theader {"),
            ("\t\t\t\theader_up -X-Forwarded-Uri\n", ""),
            ("uri /auth/check?\n", "uri /auth/check\n"),
            ("\t\t\t\t-Set-Cookie\n", ""),
            ("\t\t\t\tCache-Control no-store\n", ""),
            (f"\t\t\trespond @authz_foreign {AUTHZ_FOREIGN_HINT} 400\n", ""),
            ("{1,3}|1000)", "{1,3}|10000)"),
            ("\t\t\trequest_header @authz_tokenless -Authorization\n", ""),
            ("{http.request.scheme} + ", '"http" + '),
            ("\t\t\t\t\tpath_regexp ^/authz/v1/console/(signin|signout)$\n",
             "\t\t\t\t\tpath /authz/v1/console/signin /authz/v1/console/signout\n"),
            ("\t\t\trespond @authz_unknown \"not found\" 404\n", ""),
            ("\t\t\t\tnot method GET\n", "\t\t\t\tnot method GET HEAD\n"),
            ("\t\t\t\tmax_conns_per_host 16\n", ""),
            ("\t\t\t\theader_up -Cookie\n\t\t\t\ttransport http {",
             "\t\t\t\ttransport http {")):
        assert text.count(gone) == 1, gone
        assert statements(text.replace(gone, kept, 1))[start:start + len(AUTHZ_ROUTES)] \
            != AUTHZ_ROUTES, gone
    inner = dict(rows)["route @authz {"]
    assert inner.index("redir @authz_bare /authz/console/ 308") > inner.index(f"respond @authz_write {AUTHZ_READ_ONLY} 403")

@pytest.mark.parametrize("path, post", [
    ("/compliance/gates/g1/decide", True), ("/compliance/projects/p1/documents", True),
    ("/compliance/projects/p1/documents/d1/sign", True),
    ("/compliance/projects/p1/documents/d1/assign", True),
    ("/compliance/projects/p1/attestations", True), ("/compliance/projects/p1/risks", True),
    ("/compliance/projects/p1/risks/r1/decide", True),
    ("/compliance/projects/p1/audit/samples", True), ("/compliance/projects/p1/audit/bundle", True),
    ("/compliance/policies", True), ("/compliance/signoffs", True),
    ("/compliance/login", False), ("/compliance/logout", False), ("/compliance/connect", False),
    ("/compliance/gates/g1/decide/x", False), ("/compliance/gates//decide", False),
    ("/compliance/projects/p1/documents/d1/delete", False), ("/compliance/policies/", False),
    ("/compliance/v1/ingest", False), ("/compliance/projects/p1/risks/r1", False),
    ("/compliance/gates/a/b/decide", False), ("/compliance/POLICIES", False),
])
def test_bpcd_takes_a_post_on_its_own_write_paths_only(path, post):
    """The one pattern a POST to bpcd must match (Caddy's path_regexp: RE2, as Python's re
    reads this one), each write path of bpcd's portal and nothing else: not its sign-in,
    sign-out or "Connect a project" (refused in the identity mode anyway), not its ingest API,
    not a longer or shorter path, not another case."""
    assert bool(re.fullmatch(COMPLIANCE_POSTS.strip("^$"), path)) is post, path


BADPORT = re.compile(r"^(?:\[[0-9A-Fa-f:.]+\]|[^:\[\]]+)(?::[0-9]{1,5})?$")


@pytest.mark.parametrize("host,ok", [
    ("localhost", True), ("localhost:8080", True), ("LOCALHOST:8080", True),
    ("127.0.0.1:1", True), ("[::1]:8080", True), ("front:8080", True), ("front", True),
    ("localhost:*", False), ("localhost:80*", False), ("localhost:*80", False),
    ("localhost:", False), ("localhost:8080:1", False), ("[::1]:*", False),
    ("localhost:123456", False), ("[::1]x:80", False)])
def test_the_port_guard_lets_only_a_digit_port_through(host, ok):
    """Review W12 r1, finding 7: the regexp of the Caddyfile's @badport, as Go's RE2 reads
    it (the same for this pattern in Python's re): a Host's port is digits or nothing, so no
    Origin check can become a wildcard match. tests/container/test_gate.py sends the same
    Hosts to the running front door."""
    assert '@badport not header_regexp Host ^(?:\\[[0-9A-Fa-f:.]+\\]|[^:\\[\\]]+)(?::[0-9]{1,5})?$' in CADDYFILE.read_text()
    assert (BADPORT.fullmatch(host) is not None) is ok, host

