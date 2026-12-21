"""Task 2.10, plan Revision 8: docs-portal v0.2.7 in its own container, serving /work.

docs-portal runs non-root (uid 7105) on 127.0.0.1:8094 inside -docs-portal, a container of
the -python-services image. Its gateway, stack-gateway, is the entrypoint: it starts the
portal as its one child (Docker's own init is PID 1), restarts it with backoff, and is the
container's only listener (relay :8180, health :8099), accepting only the peers
BP_GATEWAY_ALLOW names (front). The portal reads its token from /secrets/docs-portal through
the launcher (never from the environment Docker passes), refuses every request without it,
renders the Markdown under /work (the work volume, read-only, read through the work group
7300; owner ruling 2026-11-15) as sanitised HTML and PDF, and fetches nothing from outside
the stack. -front routes /docs/* to the relay after the home app's sign-in
gate; since Task 3.4 the front door supplies the portal's token for a signed-in session
(docs/trust.md, option 1), and the portal's own token check refuses everyone else. The
home app's Documentation portal light and its Documentation panel read its gateway's one verdict (step A review 4): the child runs and has
settled, the portal's own check passes, and the relay reaches the portal (data/probe).

The checks every service container gets (Revision 8, step B, call 10 f) are here for
docs-portal: the health check passes and auth is enforced; `id -u` is the table's uid;
`ls /secrets` shows only its own directory; its loopback port refuses another container; its
relay answers front and closes on a container the allow-list does not name.

The token is read only into this process's memory and never printed: assertion messages
carry statuses and short bodies, never headers.
"""

from __future__ import annotations

import html.parser
import json
import re
import subprocess
import time
import uuid

import pytest

from compose_harness import HarnessError, healthz_answer, signal_service

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "docs-portal"
# images/python-services/rootfs/opt/bp/etc/services (Revision 8, call 2).
UID = "7105"
# Its secret group (secret-groups) and the work group (volume-owners: work 7400:7300 0750).
GROUPS = {"7015", "7300"}
# One light per long-running container, plus first-start (plan Revision 8, step A); Task 2.10
# added docs-portal's (with 2.7's a2a-gateway, 2.5's metrics-engine, 2.8's runtime-security,
# 2.3's compliance and Task 2.2's memory and memory-dashboard: 8 + 3 + 1 + 2 = 14).
# Milestone 3, slice S1 added bphome's and the merge of Milestone 3 the Ollama relay's
# (its own container): 16; Task 4.10 egress's (the merge of main into the M4 head): 17.
# M4 slice S8 (the merge of #38's candidate into Task 4.4) added project-state's (the
# exporter's own container): 18. A test stack's terminal light is amber by design
# (compose_harness.healthz_answer), so /healthz names it.
# The user's Ollama light is not a stack light.
# The AAB release (2026-12-09) added authz-broker's (Agent authorization): 20.
# G6 added markdown-for-agents' (Page converter): 21.
LIGHTS = 21
README = b"# Demo project\n\nHello from **the work folder**.\n"
GUIDE = b"# Guide\n\n<script>alert(1)</script>\n\n[click](javascript:alert(1))\n"
SEED = "set -eu; mkdir -p /work/demo-project/docs; cat > /work/demo-project/{name}"
OK = re.compile(r"docs-portal: ok: token enforced; \d+ projects? with documentation in /work")


def portal_token(stack) -> str:
    proc = stack.run("init", ["docs-portal", "token"], entrypoint=SECRET)
    assert proc.returncode == 0, "secret docs-portal token failed (stderr withheld)"
    token = proc.stdout.strip()
    assert len(token) >= 43, "the docs-portal token is shorter than 43 characters"
    return token


def seed_demo(stack) -> None:
    stack.seed_work(SEED.format(name="README.md"), README)
    stack.seed_work(SEED.format(name="docs/guide.md"), GUIDE)


def wait_for(fn, what: str, timeout_s: float = 60):
    deadline = time.monotonic() + timeout_s
    while True:
        value = fn()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise HarnessError(f"{what} within {timeout_s}s")
        time.sleep(2)


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


HEALTH_FROM_FRONT = ("import http.client as h, sys; c = h.HTTPConnection('docs-portal', 8099, "
                     "timeout=10); c.request('GET', sys.argv[1]); r = c.getresponse(); "
                     "print(r.status); sys.stdout.write(r.read().decode())")
# The verdict's relay part (step A review 4): GET /healthz through :8180 answered with
# docs-portal's own marker (data/probe).
RELAY_OK = '; relay :8180 reaches docs-portal (GET /healthz: HTTP 200, "version":"0.2.10")\n'


def gateway_health(stack, path: str) -> tuple[int, str]:
    """GET <path> on docs-portal's health listener, from -front (the one allowed peer)."""
    proc = stack.exec("front", ["python3", "-I", "-c", HEALTH_FROM_FRONT, path])
    assert proc.returncode == 0, proc.stderr[-1000:]
    status, _, body = proc.stdout.partition("\n")
    return int(status), body


def services_report(stack) -> tuple[int, dict]:
    """docs-portal's gateway's /healthz/services, asked from -front (the home app's path)."""
    status, body = gateway_health(stack, "/healthz/services")
    return status, json.loads(body)


# --- call 10 f: health and auth ---------------------------------------------------------


def test_docs_portal_health(stack):
    """Call 10 f: the portal's public route answers through the front door, the stack is
    healthy, and Docker's health check of the container (the gateway self-check, a client of
    the gateway's one verdict, step A review 4) passes. The verdict's line shows that the
    relay reached THIS service: GET /healthz through :8180 answered with docs-portal's own
    marker, its release's version field (data/probe)."""
    stack.wait_healthy()
    status, body = stack.http("/docs/healthz")
    assert status == 200, body[:300]
    assert json.loads(body)["status"] == "ok", body[:300]
    status, body = stack.http("/healthz")
    assert (status, body) == healthz_answer(LIGHTS)
    assert inspect(stack, SERVICE, "{{.State.Health.Status}}") == "healthy"
    last = json.loads(inspect(stack, SERVICE, "{{json .State.Health.Log}}"))[-1]
    assert (last["ExitCode"], last["Output"].strip()) == (
        0, "healthcheck: ok: docs-portal stack-gateway"), last
    status, text = gateway_health(stack, "/healthz")
    assert status == 200, text
    assert text.startswith("stack-gateway: ok: docs-portal: docs-portal: ok: token enforced; "), \
        text
    assert text.endswith(RELAY_OK), text
    status, text = gateway_health(stack, "/healthz/child")
    assert status == 200 and text.startswith("stack-gateway: child ok: "), text
    # The gateway's verdict asks the relay probe's /healthz (data/probe), the portal's
    # public route, never /health, which the portal refuses without its token.
    logs = stack.logs(SERVICE)
    assert '"GET /healthz HTTP/1.1" 200' in logs
    assert '"GET /health HTTP/1.1"' not in logs


# --- Task 3.4: the front door supplies the portal's token (docs/trust.md, option 1) ----------


def no_docs_header(headers) -> bool:
    return not [k for k, _ in headers if k.lower() == "x-docs-token"]


class _Hrefs(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        self.found += [value or "" for name, value in attrs if name == "href"]


def hrefs(body: str) -> list[str]:
    """Every href on a page, of any element, as a browser reads it (entities decoded)."""
    parser = _Hrefs()
    parser.feed(body)
    parser.close()
    return parser.found


def links_leaving_prefix(body: str) -> list[str]:
    """The hrefs of a portal page that start with "/" but not with /docs/: each
    one would leave the portal's route at the front door (a scheme-relative "//..." too)."""
    return [h for h in hrefs(body) if h.startswith("/") and not h.startswith("/docs/")]


def is_portal_page(body: str, headers) -> bool:
    """An HTML page of the portal itself (its title and its page policy), not the home app's."""
    csp = dict(headers).get("Content-Security-Policy", "")
    return ("— Docs Portal</title>" in body and "default-src 'none'" in csp
            and dict(headers).get("Content-Type", "").startswith("text/html"))


def test_docs_portal_reachable_after_home_login_without_second_login(stack):
    """Task 3.4: after the home login, /docs/... answers 200 with no other
    credential: Caddy asks the home app's /auth/docs-portal, whose 204 carries the portal's
    token, and copies it onto the relayed request only. The browser is never sent the token
    (no X-Docs-Token in any answer, the value in no body) and it is in no log. Since v0.2.7
    (DOCS_BASE_PATH=/docs, set by the launcher) the portal's links can be
    followed: index to project page to document, each 200 from the portal, every link that
    starts with "/" under /docs/, and the trailing-slash redirect a 307 to a path
    under the prefix."""
    stack.wait_healthy()
    seed_demo(stack)
    token = portal_token(stack)
    for path in ("/docs/", "/docs/healthz",
                 "/docs/p/demo-project/d/README.md"):
        status, headers, body = stack.fetch("GET", path)
        assert status == 200, (path, status, body[:200])
        assert no_docs_header(headers), path
        if path.endswith(".md"):
            # PR 62 security review, Low 4: a document from /work now renders on the home
            # app's origin for a signed-in browser, so the portal's page policy must allow
            # no script at all.
            csp = dict(headers).get("Content-Security-Policy", "")
            assert "default-src 'none'" in csp and "script-src" not in csp, csp
        assert token not in body and token not in json.dumps(headers), path
    status, _, body = stack.fetch("GET", "/docs/")
    assert re.search(r"<h2>Projects \(\d+\)</h2>", body) and "demo-project" in body, body[:300]
    # docs-portal v0.2.7 with the installer's DOCS_BASE_PATH=/docs (owner's ruling
    # (8), 2026-11-20): every link the portal writes stays under the prefix, so a browser can
    # follow them through the front door. The index links to the project, the project page to
    # the document; each answers 200 from the portal with the session alone.
    assert links_leaving_prefix(body) == [], links_leaving_prefix(body)
    project = "/docs/p/demo-project"
    assert project in hrefs(body), hrefs(body)
    status, headers, page = stack.fetch("GET", project)
    assert status == 200 and is_portal_page(page, headers), (project, status, page[:300])
    assert links_leaving_prefix(page) == [], links_leaving_prefix(page)
    doc = f"{project}/d/README.md"
    assert doc in hrefs(page), hrefs(page)
    status, headers, page = stack.fetch("GET", doc)
    assert status == 200 and is_portal_page(page, headers), (doc, status, page[:300])
    assert "Hello from <strong>the work folder</strong>" in page, page[:300]
    assert links_leaving_prefix(page) == [], links_leaving_prefix(page)
    assert f'href="{project}"' in page, "the document page does not link back to its project"
    for text in (page, json.dumps(headers)):
        assert token not in text, "the docs-portal token is in a followed page"
    # The trailing-slash redirect is the portal's own (v0.2.7): a path, under the prefix.
    status, headers, _ = stack.fetch("GET", f"{project}/")
    location = dict(headers).get("Location", "")
    assert status == 307 and location.startswith("/docs/"), (status, location)
    assert location == project and no_docs_header(headers), (status, location)
    # PR 62 review 1, Low 1: the session alone opens no API page (they load a CDN script on
    # this origin) and sends no write; Caddy answers before it asks the home app.
    for path in ("/docs/docs", "/docs/redoc",
                 "/docs/openapi.json", "/docs/DOCS"):
        status, headers, _ = stack.fetch("GET", path)
        assert status == 404 and no_docs_header(headers), (path, status)
    status, headers, _ = stack.fetch("POST", "/docs/p/demo-project/zip")
    assert status == 405 and dict(headers).get("Allow") == "GET, HEAD", (status, headers)
    assert token not in stack.logs(), "the docs-portal token appears in the stack's logs"


# A guess at the token, shaped like init's values; never the real one.
GUESS = "g" * 43


def test_docs_portal_rejects_forged_header_from_outside(stack):
    """Task 3.4, TRUST HEADER GATE: from outside the stack (the published port), a forged
    X-Docs-Token or an Authorization bearer, the real token or a guess, is stripped by Caddy
    and refused. Without a home session every one is the sign-in gate's 302 /login and the
    portal is never asked (the request's own path is in none of its log lines). With a
    session the forged value never replaces the injected one: the portal reads a bearer
    header before X-Docs-Token (its app.py), so a guess that reached it would be its 401;
    every request is 200, so the client's Authorization was removed and the token the portal
    checked was the front door's. No answer carries X-Docs-Token. (PR 62 review 1, Low 5:
    copy_headers was observed to replace a client's X-Docs-Token (the lane's run of the
    pinned Caddy 2.11.7; not checked in Caddy's source), so this test cannot show the
    explicit X-Docs-Token strip missing; tests/unit/test_front_door_trust.py pins that strip
    offline with mutants.)"""
    stack.wait_healthy()
    token = portal_token(stack)
    forged = ({"X-Docs-Token": token}, {"X-Docs-Token": GUESS},
              {"Authorization": f"Bearer {token}"}, {"Authorization": f"Bearer {GUESS}"},
              {"Authorization": f"Bearer {GUESS}", "X-Docs-Token": token},
              {"Authorization": f"Bearer {token}", "X-Docs-Token": GUESS},
              {"Authorization": "Basic Zm9yZ2VkOmZvcmdlZA=="},
              # PR 62 security review, Low 1: the names as a client may spell them.
              {"x-docs-token": token}, {"authorization": f"Bearer {token}"},
              {"X-DOCS-TOKEN": GUESS, "AUTHORIZATION": f"Bearer {GUESS}"})
    marker = f"forged-{uuid.uuid4().hex[:12]}"
    for headers in forged:
        for cookie in (None, "bp_session=anything"):
            sent = {**headers, **({"Cookie": cookie} if cookie else {})}
            status, got, body = stack.fetch("GET", f"/docs/p/{marker}/d/README.md",
                                            sent, session=False)
            assert (status, dict(got).get("Location"), body) == (302, "/login", ""), \
                (sorted(headers), cookie is not None, status)
            assert no_docs_header(got), sorted(headers)
    # The same request in other spellings of the path, as sent (no session): never the
    # portal's answer, and the portal never asked.
    for target in (f"//docs/p/{marker}/d/README.md",
                   f"/API/Docs-Portal/p/{marker}/d/README.md",
                   f"/docs/p/{marker}/d/%2e%2e/README.md",
                   f"/api/%64ocs-portal/p/{marker}/d/README.md",
                   f"/docs//p/{marker}/d/README.md"):
        for headers in ({"X-Docs-Token": token}, {"Authorization": f"Bearer {token}"}):
            status, got, body = stack.raw("GET", target, headers)
            assert status in (302, 404) and "x-docs-token" not in got, (target, status)
            assert "<h2>" not in body and token not in body, target
    assert marker not in stack.logs(SERVICE), "a request without a session reached the portal"
    for headers in forged:
        status, got, body = stack.fetch("GET", "/docs/", headers)
        assert status == 200, f"{sorted(headers)} with a session: {status} {body[:200]}"
        assert re.search(r"<h2>Projects \(\d+\)</h2>", body), body[:300]
        assert no_docs_header(got), sorted(headers)
        assert token not in body, sorted(headers)
    # /auth/docs-portal itself is Caddy's 404 from outside, with a session too.
    for session in (False, True):
        status, got, body = stack.fetch("GET", "/auth/docs-portal", session=session)
        assert status == 404 and no_docs_header(got) and token not in body, (session, status)


DIRECT_CALL = ("import http.client as h, sys; c = h.HTTPConnection('docs-portal', 8180, "
               "timeout=10); hd = dict(a.split(': ', 1) for a in sys.argv[1:]); "
               "c.request('GET', '/', headers=hd); r = c.getresponse(); print(r.status); "
               "print(r.getheader('X-Docs-Token') is None)")


def test_docs_portal_refuses_a_stack_container_without_the_token(stack):
    """Task 3.4: the token is the portal's own check, and the front door's copy is the only
    other way to it. A direct call to docs-portal's relay from another stack container
    (front and bphome, the two its gateway lets in) without the token, or with a guess, is
    the portal's own 401; only the front door's question adds the token."""
    stack.wait_healthy()
    for container in ("front", "bphome"):
        for headers in ([], [f"X-Docs-Token: {GUESS}"], [f"Authorization: Bearer {GUESS}"]):
            proc = stack.exec(container, ["python3", "-I", "-c", DIRECT_CALL, *headers])
            assert proc.returncode == 0, proc.stderr[-1000:]
            assert proc.stdout.split() == ["401", "True"], (container, headers, proc.stdout)


def test_healthz_services_reports_the_one_service_from_front(stack):
    """Plan Revision 8, call 3: -front reads one entry, named after the container, from its
    gateway, with the restart count and the last exit."""
    stack.wait_healthy()
    status, report = services_report(stack)
    assert status == 200, report
    assert report["schema"] == "bp-service-health/1"
    assert [(s["name"], s["state"], s["restarts"], s["last_exit"])
            for s in report["services"]] == [("docs-portal", "green", 0, None)], report
    assert OK.fullmatch(report["services"][0]["reason"]), report


# --- the service: /work, read-only ------------------------------------------------------


def test_docs_portal_serves_markdown_from_work(stack):
    """A project seeded into /work as its owner (as the terminal's user writes it from
    Milestone 4 on): the portal lists it, renders its documents sanitised and makes a PDF
    with the image's own fonts; it cannot write /work and refuses traversal."""
    stack.wait_healthy()
    seed_demo(stack)
    token = {"X-Docs-Token": portal_token(stack)}
    status, body = stack.request("GET", "/docs/", token)
    assert status == 200 and "demo-project" in body, (status, body[:300])

    status, headers, body = stack.fetch("GET", "/docs/p/demo-project/d/README.md",
                                        token)
    assert status == 200, status
    assert dict(headers)["Content-Type"].startswith("text/html"), headers
    assert "<strong>the work folder</strong>" in body, body[:500]

    status, body = stack.request("GET", "/docs/p/demo-project/d/docs/guide.md", token)
    assert status == 200, status
    assert "<script" not in body.lower() and "javascript:" not in body.lower(), body[:500]

    status, headers, body = stack.fetch("GET", "/docs/p/demo-project/pdf/README.md",
                                        token, timeout_s=60)
    assert status == 200, status
    assert dict(headers)["Content-Type"].startswith("application/pdf"), headers
    assert body.startswith("%PDF-"), body[:20]

    for path in ("/docs/p/demo-project/d/%2e%2e/%2e%2e/etc/passwd",
                 "/docs/p/..%2f..%2fetc/d/passwd"):
        status, body = stack.request("GET", path, token)
        assert status != 200 and "root:" not in body, (path, status)

    write = stack.exec(SERVICE, ["sh", "-c", "touch /work/demo-project/x"])
    assert write.returncode != 0, "docs-portal could write /work"
    proc = stack.exec(SERVICE, ["sh", "-c", "awk '$2 == \"/work\" {print $4}' /proc/mounts"])
    assert proc.stdout.split(",")[0] == "ro", proc.stdout


def test_docs_portal_reads_the_image_font_cache_without_writing_one(stack):
    """The image's fontconfig cache is valid on the read-only root for the service user: a
    PDF render and fc-list find the fonts without fontconfig wanting a writable cache, so no
    "Fontconfig error" reaches the container's log (tests/build/test_docs_portal_build.py
    pins how the image keeps the cache valid)."""
    stack.wait_healthy()
    seed_demo(stack)
    token = {"X-Docs-Token": portal_token(stack)}
    status, _, body = stack.fetch("GET", "/docs/p/demo-project/pdf/README.md", token,
                                  timeout_s=60)
    assert status == 200 and body.startswith("%PDF-"), status
    proc = stack.exec(SERVICE, ["fc-list", ":", "family"])
    assert proc.returncode == 0 and "Liberation Sans" in proc.stdout, proc
    assert proc.stderr == "", proc.stderr
    assert "Fontconfig error" not in stack.logs(SERVICE)


# --- call 10 f: its own user, its own secrets ---------------------------------------------


def test_docs_portal_runs_as_its_own_user_under_docker_init(stack):
    """Calls 1 and 2: PID 1 is Docker's init, the gateway is its child and docs-portal the
    gateway's; every process is the table's uid 7105, with its own secret group and the work
    group added and no other; nothing of s6 runs."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["id", "-u"])
    assert (proc.returncode, proc.stdout.strip()) == (0, UID), proc
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "for s in /proc/[0-9]*/stat; do read -r pid comm st ppid rest "
                                "2>/dev/null < \"$s\" || continue; "
                                "sf=$(cat \"${s%stat}status\" 2>/dev/null); "
                                "u=$(printf '%s\\n' \"$sf\" | "
                                "awk '/^Uid:/ {print $2, $3, $4, $5}'); [ -n \"$u\" ] || continue; "
                                "g=$(printf '%s\\n' \"$sf\" | "
                                "awk '/^Groups:/ {$1 = \"\"; print}' | tr ' ' ,); "
                                "echo \"$pid $ppid $comm $u $g\"; done"])
    assert proc.returncode == 0, proc.stderr
    rows = {int(r.split()[0]): r.split() for r in proc.stdout.splitlines() if r.strip()}
    assert rows[1][2] == "(docker-init)", rows[1]
    gateway = [pid for pid, r in rows.items() if r[2] == "(stack-gateway)"]
    assert len(gateway) == 1 and rows[gateway[0]][1] == "1", rows
    # comm is the first 15 characters of the launcher's name, docs-portal-serve.
    child = [pid for pid, r in rows.items() if r[2] == "(docs-portal-ser)"]
    assert len(child) == 1 and rows[child[0]][1] == str(gateway[0]), rows
    # Every process of the container (exec'd ones too) is 7105, real, effective, saved, fs.
    assert {tuple(r[3:7]) for r in rows.values()} == {(UID,) * 4}, rows
    for pid, r in rows.items():
        groups = {g for g in (r[7] if len(r) > 7 else "").split(",") if g}
        assert GROUPS <= groups <= GROUPS | {UID}, (pid, r)
    assert not [r for r in rows.values() if "s6" in r[2]], rows
    assert inspect(stack, SERVICE, "{{json .HostConfig.Init}}") == "true"


def test_docs_portal_sees_only_its_own_secrets(stack):
    """Call 5: exactly one /secrets/<own> per container."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["docs-portal"]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/docs-portal"])
    assert proc.returncode == 0 and proc.stdout.split() == ["token"], proc.stdout


def test_docs_portal_token_not_in_any_argv_or_environment(stack):
    """The launcher reads the token into its own memory and removes it from its
    environment before the app starts; no process's argv or environment holds it, and
    the PDF fetch switch is not set, so the renderer fetches no URL."""
    stack.wait_healthy()
    token = portal_token(stack)
    proc = stack.exec(SERVICE, ["sh", "-c", "for p in /proc/[0-9]*; do cat $p/cmdline "
                                            "$p/environ 2>/dev/null; echo; done"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "read no process data"
    assert token not in proc.stdout, "the token is in a process argv or environment"
    assert "DOCS_PORTAL_TOKEN=" not in proc.stdout and "DOCS_PORTAL_PDF_FETCH" not in proc.stdout
    assert token not in stack.compose("config", "--format", "json", check=True).stdout


# --- call 10 f: who reaches it --------------------------------------------------------------


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("docs-portal", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /healthz HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
try:
    socket.create_connection(("docs-portal", 8094), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
print(json.dumps(out))
"""


def test_docs_portal_listens_on_loopback_and_only_front_reaches_it(stack):
    """Calls 3 and 4 (a) and (b): 8094 is bound to the container's loopback only, so no other
    container reaches it; the relay answers front, and a store on the same network gets no
    answer."""
    stack.wait_healthy()
    # LISTEN sockets (st 0A): 8094 (1F9E) on 127.0.0.1 only; the gateway's 8180 and 8099.
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    # Docker's own resolver on 127.0.0.11 (0B00007F, a random port) is put in the namespace
    # by Docker, not by this image, and is left out.
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    assert "0100007F:1F9E" in listening, listening
    assert not [a for a in listening if a.endswith(":1F9E") and a != "0100007F:1F9E"], listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"1F9E", "1FF4", "1FA3"}, listening

    probe = ('exec 3<>/dev/tcp/docs-portal/{port} || exit 7; '
             'printf "GET /healthz HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8094)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8180)])
    assert relayed.stdout == "", relayed.stdout
    assert "refused a connection from" in stack.logs(SERVICE)
    # The front container is allowed through the relay, and refused on 8094 like anyone.
    front = stack.exec("front", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('docs-portal', "
                                 "8180, timeout=5); c.request('GET', '/healthz'); "
                                 "print(c.getresponse().status)"])
    assert front.stdout.strip() == "200", front
    front_direct = stack.exec("front", ["python3", "-I", "-c",
                                        "import socket; socket.create_connection(('docs-portal', "
                                        "8094), timeout=5)"])
    assert front_direct.returncode != 0 and "ConnectionRefusedError" in front_direct.stderr, \
        front_direct


def test_gateway_refuses_a_container_not_in_its_allow_list(stack):
    """Call 4 (b) and spec call 12: a throwaway container on internal whose compose name is
    not in BP_GATEWAY_ALLOW gets no answer from the relay (the connection is closed), is
    refused on 8094, and the gateway logs exactly one "refused" line for its address."""
    stack.wait_healthy()
    peer = f"{stack.project}-peer-{uuid.uuid4().hex[:8]}"
    cmd = ["docker", "run", "--rm", "-i", "--pull", "never", "--name", peer,
           "--network", f"{stack.project}_internal", "--read-only", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges:true", "--user", "7000:7000",
           "--entrypoint", "python3", stack.env["BP_INIT_IMAGE"], "-I", "-c", PEER_PROBE]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1000:]
    out = json.loads(proc.stdout)
    assert out["reply"] == "", out
    assert out["direct"] == "ConnectionRefusedError", out
    refused = [line for line in stack.logs(SERVICE).splitlines()
               if re.search(rf"refused a connection from {re.escape(out['ip'])} ", line)]
    assert len(refused) == 1, refused
    assert refused[0] == (f"stack-gateway: refused a connection from {out['ip']} (allowed: front, "
                          f"bphome and loopback)"), refused


# --- the dashboard: its light and the Documentation panel (plan Revision 4, call 10 e) ----


LIGHT = re.compile(r'<li class="light" data-light="docs-portal" data-state="([a-z]+)">(.*?)</li>',
                   re.S)
PANEL = re.compile(r'<section class="panel [a-z0-9 -]+" data-panel="docs"[^>]*>(.*?)</section>',
                   re.S)


def docs_light(stack) -> tuple[str, str]:
    status, html = stack.http("/system")
    assert status == 200, f"GET /system answered {status}"
    m = LIGHT.search(html)
    assert m, "no docs-portal light on the System page"
    return m.group(1), m.group(2)


def docs_panel(stack) -> str:
    status, html = stack.http("/")
    assert status == 200, f"GET / answered {status}"
    m = PANEL.search(html)
    assert m, "no Documentation panel on the page"
    return m.group(1)


def light_reading(stack, state: str) -> str | None:
    got, body = docs_light(stack)
    return body if got == state else None


def panel_reading(stack, word: str) -> str | None:
    panel = docs_panel(stack)
    return panel if f">{word}</span>" in panel else None


def test_home_shows_docs_portal(stack):
    """Plan Revision 4/5 for Milestone 2, Revision 8 call 6: the System panel shows the
    Documentation portal light, green from its own container's gateway, and the overview's
    Documentation panel shows the same check live. Frozen inside its container (SIGSTOP: it
    accepts and never answers, so its check times out) the light turns red with that check's
    reason and a fix line naming its container, the panel reads Down with the last good time,
    and event-router stays green; both recover once docs-portal runs again. /docs stays the
    home app's page and, since W12, frames the portal from the front door's /docs/."""
    stack.wait_healthy()
    body = wait_for(lambda: light_reading(stack, "green"), "the docs-portal light was not green")
    assert '<span class="name">Documentation portal</span>' in body, body
    assert OK.search(body), body
    panel = wait_for(lambda: panel_reading(stack, "Healthy"),
                     "the Documentation panel did not read Healthy")
    assert '<span class="word" data-state="green">Healthy</span>' in panel, panel
    assert "docs-portal: ok: token enforced;" in panel, panel
    status, view = stack.http("/docs")
    assert status == 200 and '<iframe class="component" src="/docs/"' in view, status
    assert "Not in this frame yet" not in view
    assert signal_service(stack, SERVICE, "STOP")
    try:
        body = wait_for(lambda: light_reading(stack, "red"), "the docs-portal light did not turn red")
        assert '<span class="reason">docs-portal: GET /healthz failed' in body, body
        assert ('<span class="fix">Fix: Run docker compose logs docs-portal to see why, then '
                'docker compose up -d docs-portal</span>') in body, body
        panel = wait_for(lambda: panel_reading(stack, "Down"),
                         "the Documentation panel did not read Down")
        assert re.search(r'<p class="last-good">Last good: \d{4}-\d\d-\d\d', panel), panel
        assert '<p class="fix">Fix: ' in panel, panel
        status, html = stack.http("/system")
        assert re.search(r'data-light="event-router" data-state="green"', html), "event-router"
        # One line, names only (Milestone 3 spec, open call 10); the reason is on the light.
        status, text = stack.http("/healthz")
        assert (status, text) == healthz_answer(LIGHTS, ("docs-portal",)), text
    finally:
        assert signal_service(stack, SERVICE, "CONT")
    wait_for(lambda: light_reading(stack, "green"), "the docs-portal light did not recover",
             timeout_s=90)
    wait_for(lambda: panel_reading(stack, "Healthy"), "the Documentation panel did not recover",
             timeout_s=90)


# F4: the conductor's documents. conductor-dev (components.lock, conductor-dev--v1.2.14) writes
# a project's documents into that project's own docs/ folder: templates/scaffold-compliance.sh
# makes <project>/docs/COMPLIANCE-OVERVIEW.md, and the conductor's agents write their reports
# (adversarial review, hardening report, retrospective) beside it. Its CONDUCTOR_DOC_SYNC_HOOK
# only copies a document somewhere else afterwards and is off by default; the portal needs no
# copy, because it reads /work itself. The seeded copy of the conductor's script is the one the
# terminal's plugin runs.
SCAFFOLD = "/opt/bp/claude-seed/marketplace/plugins/conductor-dev/templates/scaffold-compliance.sh"
CONDUCTOR_PROJECT = "conductor-demo"
# As the terminal runs it: bp, umask 022 (services/workspace/run), in /work.
AS_TERMINAL = ("set -eu; umask 022; mkdir -p /work/{p}; cd /work/{p}; "
               "printf '{{\"name\": \"{p}\", \"version\": \"1.2.3\"}}\\n' > package.json; "
               "bash {s} --no-sync /work/{p}")


def test_docs_the_conductor_writes_in_the_terminal_appear_in_the_portal(stack):
    """F4: the conductor's own document generator, run in the terminal's container as bp the
    way the terminal runs it, writes /work/<project>/docs/COMPLIANCE-OVERVIEW.md, and with no
    other step the portal lists the project, lists the document on the project's page and
    renders it, through the front door with the session alone."""
    stack.wait_healthy()
    proc = stack.exec("workspace", ["/bin/sh", "-c",
                                    AS_TERMINAL.format(p=CONDUCTOR_PROJECT, s=SCAFFOLD)],
                      user="7400")
    assert proc.returncode == 0, proc.stdout[-1000:] + proc.stderr[-1000:]
    written = stack.exec("workspace", ["stat", "-c", "%u %a",
                                       f"/work/{CONDUCTOR_PROJECT}/docs/COMPLIANCE-OVERVIEW.md"],
                         user="7400")
    assert written.stdout.split() == ["7400", "644"], written.stdout + written.stderr

    status, _, body = stack.fetch("GET", "/docs/")
    project = f"/docs/p/{CONDUCTOR_PROJECT}"
    assert status == 200 and project in hrefs(body), (status, body[:500])
    doc = f"{project}/d/docs/COMPLIANCE-OVERVIEW.md"
    page = wait_for(lambda: (lambda r: r[2] if r[0] == 200 and doc in hrefs(r[2]) else None)(
        stack.fetch("GET", project)), f"{doc} listed on {project}")
    assert links_leaving_prefix(page) == [], links_leaving_prefix(page)
    status, headers, page = stack.fetch("GET", doc)
    assert status == 200 and is_portal_page(page, headers), (doc, status, page[:300])
    assert CONDUCTOR_PROJECT in page and "1.2.3" in page, page[:1000]
    assert "{{ PROJECT_NAME }}" not in page
