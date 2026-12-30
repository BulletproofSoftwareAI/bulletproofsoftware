"""-python-services' own runtime pieces, offline on loopback (Task 1.5; plan Revision 8).

Since Revision 8 the image has no s6: every container of the image runs one service, and
stack-gateway is the entrypoint that starts it (calls 1 to 3).
- stack-gateway: refuses a service the image does not ship; starts the one service named
  by BP_SERVICE as its one child, restarts it with backoff and reports restarts and the
  last exit; forwards SIGTERM; the relay; one verdict (the current child, the service's
  check, the relay probe) behind /healthz, /healthz/child, /healthz/services (one entry)
  and Docker's check; 404 / 405 / 400, and the peer allow-list;
- the event-router check against a fake event-router: green only when the function
  works, red with one line of reason otherwise, and never the token;
- the gateway self-check, a client of the verdict, and /opt/bp/bin/healthcheck, which
  runs it under run-bounded;
- the image layout: the services table, one directory per service, no s6 anywhere.
The same scripts run in the image; tests/container/test_event_router.py covers them there.
"""

from __future__ import annotations

import asyncio
import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

IMAGE = Path(__file__).resolve().parents[2] / "images" / "python-services"
ROOTFS = IMAGE / "rootfs"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
SELF_CHECK = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway-check"
HEALTHCHECK = ROOTFS / "opt" / "bp" / "bin" / "healthcheck"
SERVICES_DIR = ROOTFS / "opt" / "bp" / "services"
SERVICES_TABLE = ROOTFS / "opt" / "bp" / "etc" / "services"
ROUTER_CHECK = SERVICES_DIR / "event-router" / "data" / "check"
ROUTER_PROBE = SERVICES_DIR / "event-router" / "data" / "probe"
RUN_BOUNDED = ROOTFS / "opt" / "bp" / "libexec" / "run-bounded"
INIT_RUN_BOUNDED = IMAGE.parent / "init" / "rootfs" / "opt" / "bp" / "lib" / "run-bounded"
ROUTER_RUN = SERVICES_DIR / "event-router" / "run"
TOKEN = "t" * 43


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


class FakeRouter(http.server.BaseHTTPRequestHandler):
    """Answers like event-router; ``behaviour`` switches individual answers. With "v1" its
    /health takes the health/v1 shape (contract, name, checks) beside the older fields."""

    behaviour: dict = {}

    def log_message(self, *args) -> None:  # quiet
        pass

    def reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        b = self.behaviour
        # Every request, with the credential it carried (None without one).
        b.setdefault("requests", []).append((self.path, self.headers.get("Authorization")))
        if self.path == "/health" and b.get("plain"):
            self.reply(200, {"status": "ok"})  # some other service's /health
        elif self.path == "/health":
            health = {"status": b.get("status", "ok"), "version": "1.1.2",
                      "taxonomy_loaded": b.get("taxonomy", True), "routes_loaded": True,
                      "dlq_pending": b.get("waiting", 0)}
            if b.get("v1"):
                health.update({"contract": "health/v1", "name": "event-router",
                               "checks": [{"name": "taxonomy", "status": health["status"],
                                           "detail": "taxonomy and routing rules loaded"}]})
            self.reply(b.get("health_status", 200), health)
        elif self.path.startswith("/events"):
            auth = self.headers.get("Authorization", "")
            if b.get("gate_off") or auth == f"Bearer {b.get('token', TOKEN)}":
                self.reply(200, {"events": [], "count": 0})
            else:
                self.reply(401, {"detail": "Unauthorized"})
        else:
            self.reply(404, {"detail": "Not Found"})


@pytest.fixture
def router():
    FakeRouter.behaviour = {}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeRouter)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], FakeRouter.behaviour
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def secret_helper(tmp_path):
    def make(token: str = TOKEN, rc: int = 0, stderr: str = "") -> Path:
        p = tmp_path / f"secret-{rc}"
        p.write_text(f"#!/bin/sh\n[ \"$1 $2\" = 'event-router token' ] || exit 9\n"
                     f"printf '%s\\n' '{token}'\nprintf '%s\\n' '{stderr}' >&2\nexit {rc}\n")
        p.chmod(0o755)
        return p
    return make


def run_check(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


# The shipped check sends its token only to event-router's fixed loopback endpoint
# (step A review 5, finding 1): nothing in the environment can point it elsewhere. The
# tests reach the fake router through a copy of the check, written here, whose one
# ENDPOINT line names the fake (Task 2.1's pattern for the store helpers). The image never
# ships such a copy.
SHIPPED_ROUTER_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8085)\n'


def router_check_at(tmp_path: Path, port: int) -> Path:
    """A test copy of the shipped event-router check whose ENDPOINT is the fake's port."""
    text = ROUTER_CHECK.read_text()
    assert text.count(SHIPPED_ROUTER_ENDPOINT) == 1, "the check's fixed endpoint line moved"
    dest = tmp_path / f"router-check-{port}"
    dest.write_text(text.replace(SHIPPED_ROUTER_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n'))
    dest.chmod(0o755)
    return dest


# --- event-router data/check ------------------------------------------------------


def test_router_check_green_only_when_everything_works(router, secret_helper, tmp_path):
    port, _ = router
    proc = run_check(router_check_at(tmp_path, port), {"BP_SECRET": str(secret_helper())})
    assert proc.returncode == 0, proc.stdout
    assert proc.stdout == ("event-router: ok: version 1.1.2, token enforced, routing log readable, "
                           "0 DLQ entries pending\n")
    assert TOKEN not in proc.stdout + proc.stderr


def test_router_check_green_with_a_health_v1_body(router, secret_helper, tmp_path):
    port, b = router
    b["v1"] = True
    proc = run_check(router_check_at(tmp_path, port), {"BP_SECRET": str(secret_helper())})
    assert (proc.returncode, proc.stdout) == (
        0, "event-router: ok: version 1.1.2, token enforced, routing log readable, "
           "0 DLQ entries pending\n")
    assert TOKEN not in proc.stdout + proc.stderr


def test_router_check_stays_green_while_deliveries_wait(router, secret_helper, tmp_path):
    """v1.3.0 answers "degraded" while a delivery waits to be sent again. The router works, and
    metrics-engine and agent-economics start only when this check is green."""
    port, b = router
    b.update({"v1": True, "status": "degraded", "waiting": 2})
    proc = run_check(router_check_at(tmp_path, port), {"BP_SECRET": str(secret_helper())})
    assert (proc.returncode, proc.stdout) == (
        0, "event-router: ok: version 1.1.2, token enforced, routing log readable, "
           "2 DLQ entries pending\n")


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "degraded"}, "GET /health reports status 'degraded'"),
    # health/v1: degraded answers 200, down 503; neither is healthy, except degraded only
    # because deliveries wait (above)
    ({"v1": True, "status": "degraded"}, "GET /health reports status 'degraded'"),
    ({"v1": True, "status": "degraded", "waiting": True}, "GET /health reports status 'degraded'"),
    ({"v1": True, "status": "down", "waiting": 2}, "GET /health reports status 'down'"),
    ({"v1": True, "status": "down", "health_status": 503}, "GET /health answered 503"),
    ({"v1": True, "status": "down"}, "GET /health reports status 'down'"),
    ({"taxonomy": False}, "GET /health reports taxonomy_loaded = False"),
    ({"gate_off": True}, "the token gate is off: GET /events without a token answered 200"),
    ({"token": "s" * 43}, "GET /events with the token answered 401"),
])
def test_router_check_red_with_a_reason(router, secret_helper, tmp_path, behaviour, needle):
    port, b = router
    b.update(behaviour)
    proc = run_check(router_check_at(tmp_path, port), {"BP_SECRET": str(secret_helper())})
    assert proc.returncode == 1
    assert proc.stdout == f"event-router: {needle}\n"
    assert TOKEN not in proc.stdout + proc.stderr


def test_router_check_red_when_the_token_is_refused_or_down(router, secret_helper, tmp_path):
    port, _ = router
    helper = secret_helper(rc=3, stderr="secret: placeholder secret refused: event-router/token")
    proc = run_check(router_check_at(tmp_path, port), {"BP_SECRET": str(helper)})
    assert (proc.returncode, proc.stdout) == (
        1, "event-router: the token is not usable: secret: placeholder secret refused: "
           "event-router/token\n")
    proc = run_check(router_check_at(tmp_path, free_port()), {"BP_SECRET": str(secret_helper())})
    assert proc.returncode == 1 and "GET /health failed: ConnectionRefusedError" in proc.stdout


def mimic() -> tuple[http.server.ThreadingHTTPServer, list]:
    """Another loopback listener that answers exactly like event-router (its /health, the
    401 without a credential, 200 with any) and records every request with its credential."""
    seen: list[tuple[str, str | None]] = []

    class Mimic(FakeRouter):
        behaviour = {"requests": seen}

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/events") and self.headers.get("Authorization"):
                seen.append((self.path, self.headers["Authorization"]))
                self.reply(200, {"events": [], "count": 0})
                return
            super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mimic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


@pytest.mark.parametrize("variable", ["BP_EVENT_ROUTER_URL", "BP_EVENT_ROUTER_HOST",
                                      "BP_EVENT_ROUTER_PORT"])
def test_router_check_sends_the_token_only_to_event_router_s_fixed_endpoint(secret_helper,
                                                                            variable):
    """Step A review 5, finding 1 (the reviewed case): the SHIPPED check, with a variable
    pointing at another loopback listener that mimics event-router's /health and its 401,
    sends that listener nothing, so not the token: the destination is the fixed
    127.0.0.1:8085, never chosen by the environment."""
    srv, seen = mimic()
    try:
        port = srv.server_address[1]
        value = {"BP_EVENT_ROUTER_URL": f"http://127.0.0.1:{port}",
                 "BP_EVENT_ROUTER_HOST": "127.0.0.1", "BP_EVENT_ROUTER_PORT": str(port)}[variable]
        proc = run_check(ROUTER_CHECK, {variable: value, "BP_SECRET": str(secret_helper())})
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen == [], f"the check sent another listener {len(seen)} requests"
    assert f":{port}" not in proc.stdout, proc.stdout
    assert TOKEN not in proc.stdout + proc.stderr


def env_names(text: str) -> list[str]:
    """Every environment variable a Python script reads by name."""
    return sorted(set(re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text)))


def test_router_check_and_launcher_have_one_fixed_endpoint():
    """Finding 1, by construction: the check's destination is one constant line, the
    launcher binds the same constant, and neither reads a variable that could move either.
    The check reads only BP_SECRET (where the secret helper is) and BP_CHECK_REQUEST_TIMEOUT;
    the launcher only BP_SECRET (the app's own variables come from the run script)."""
    check = ROUTER_CHECK.read_text()
    assert check.count(SHIPPED_ROUTER_ENDPOINT) == 1
    assert env_names(check) == ["BP_CHECK_REQUEST_TIMEOUT", "BP_SECRET"], env_names(check)
    assert "getenv" not in check and "BP_EVENT_ROUTER_URL" not in check
    serve = (ROOTFS / "opt" / "bp" / "libexec" / "event-router-serve").read_text()
    assert serve.count(SHIPPED_ROUTER_ENDPOINT) == 1, "the launcher does not bind the endpoint"
    # EVENT_ROUTER_TOKEN is written for the app's import, then deleted; never read.
    assert env_names(serve) == ["BP_SECRET", "EVENT_ROUTER_TOKEN"], env_names(serve)
    assert 'os.environ.get("EVENT_ROUTER_TOKEN' not in serve
    for name in ("BP_EVENT_ROUTER_HOST", "BP_EVENT_ROUTER_PORT", "getenv"):
        assert name not in serve, name
    assert "host=ENDPOINT[0], port=ENDPOINT[1]" in serve


ROUTER_CONFIG = ROOTFS / "opt" / "bp" / "event-router" / "config"
# The handlers event-router v1.1.3 runs without a network call (app/main.py _dispatch_direct).
LOCAL_ACTIONS = {"log_event", "broadcast_ws"}
# Every key through which a v1.1.3 handler reaches out or writes elsewhere: a webhook's
# address (`url`, `endpoint`, or `url_env`, which reads ANY environment variable), a
# registry `target` (N8N_BASE_URL/webhook/<target>), and a conductor handler's state file.
REACHING_KEYS = ("url", "endpoint", "url_env", "target", "target_directory", "field")


def routing_violations(text: str) -> list[str]:
    """What in a routing-rules.yaml would make event-router send or write anything beyond its
    own log and websocket. A text check over the lines that are not comments (the tests have no
    YAML parser, and the shipped file is plain block style); YAML anchors, aliases, merge keys
    and tags are refused outright, since they could carry a handler past it."""
    body = "\n".join(line.split(" #", 1)[0] for line in text.splitlines()
                     if not line.lstrip().startswith("#"))
    out = []
    if re.search(r"<<|![A-Za-z!]|&[A-Za-z]|(?<![\"'.\w])\*[A-Za-z]", body):
        out.append("an anchor, alias, merge key or tag")
    for key in REACHING_KEYS:
        if re.search(rf"(?<![\w-]){key}\s*:", body):
            out.append(f"a handler key {key!r}")
    types = re.findall(r"(?<![\w-])type\s*:\s*[\"']?([\w-]*)", body)
    actions = re.findall(r"(?<![\w-])action\s*:\s*[\"']?([\w-]*)", body)
    out += [f"a {kind!r} handler" for kind in types if kind != "direct"]
    out += [f"the action {act!r}" for act in actions if act not in LOCAL_ACTIONS]
    if not types or len(types) != len(actions):
        out.append(f"{len(types)} handler types for {len(actions)} actions")
    return out


def test_routing_rules_reach_no_other_service():
    """Task 2.4 (2026-11-17) and Revision 9, open call 11 (a): no bridge is wired. event-router
    v1.1.3 posts a webhook with no header at all, so a webhook could never carry a target's
    token, and `url_env` would let the environment choose where events go. The shipped rules
    use only the direct handlers (log_event, broadcast_ws): nothing goes to metrics-engine,
    runtime-security or agent-economics, nothing fills the DLQ for a consumer that does not
    ship, and the run script hands the app no bridge variable."""
    rules = (ROUTER_CONFIG / "routing-rules.yaml").read_text()
    assert routing_violations(rules) == []
    assert "economics" not in rules.lower().split("routes:", 1)[1]
    registry = (ROUTER_CONFIG / "workflow-registry.yaml").read_text()
    assert re.search(r"^workflows:\s*\{\}\s*$", registry, re.M), "the registry names a workflow"
    run = ROUTER_RUN.read_text()
    assert re.findall(r"^export (.*)$", run, re.M) == [
        "EVENTS_DIR DLQ_PATH EVENT_ARCHIVE_DIR PYTHONDONTWRITEBYTECODE"], run


@pytest.mark.parametrize("handler, needle", [
    ("      - type: webhook\n        url: http://metrics-engine:8180/api/events/ingest\n",
     "'webhook'"),
    ("      - type: webhook\n        url_env: ECONOMICS_EVENTS_URL\n", "'url_env'"),
    ("      - {type: n8n_webhook, target: wf}\n", "'target'"),
    ("      - type: conductor\n        action: set\n        target_directory: /work\n",
     "'conductor'"),
    ("      - type: direct\n        action: send_email\n", "'send_email'"),
    ("      - type: direct\n", "1 handler types for 0 actions"),
    ("      - &h {type: direct, action: log_event}\n      - *h\n", "anchor, alias"),
])
def test_routing_rule_check_catches_a_reaching_handler(handler, needle):
    """Negative controls for routing_violations: each shape that reaches out is caught."""
    text = ("version: \"1.0\"\nroutes:\n  - event: \"cost.*\"\n    handlers:\n" + handler)
    assert any(needle in v for v in routing_violations(text)), routing_violations(text)


INIT_SECRET = IMAGE.parent / "init" / "rootfs" / "opt" / "bp" / "lib" / "secret"
PLACEHOLDERS = IMAGE.parent / "init" / "rootfs" / "opt" / "bp" / "etc" / "placeholders.txt"


@pytest.mark.parametrize("kind, mode, refused", [
    ("ancestor", 0o440, "secret: the path of secret event-router/token has a symbolic link or "
                        "a non-directory at {root}; refused"),
    ("file", 0o444, "secret: secret event-router/token can be read or written by others "
                    "(mode 0444); refused"),
    ("file", 0o660, "secret: secret event-router/token can be written by its group "
                    "(mode 0660); refused"),
    ("link", 0o440, "secret: secret event-router/token is a symbolic link; refused"),
    ("fifo", 0o440, "secret: secret event-router/token is not a regular file"),
    ("file", 0o640, None),
    ("file", 0o440, None),
])
def test_router_check_sends_the_token_only_under_the_mode_rule(router, tmp_path, kind, mode,
                                                               refused):
    """Step A review 4, finding 2: the check reads its token through the real
    /opt/bp/lib/secret, which reads through the one reader: a token others can read (0444)
    or the group can write (0660), a link or a file that is not regular is refused before a
    byte is sent; group read (0640, 0440 as init writes it) is allowed on purpose."""
    port, behaviour = router
    root = tmp_path / "secrets"
    d = root / "event-router"
    d.mkdir(parents=True)
    d.chmod(0o750)
    token = d / "token"
    if kind == "ancestor":  # step A review 5, finding 2: a link above the secrets root
        (tmp_path / "real").mkdir()
        root.rename(tmp_path / "real" / "secrets")
        (tmp_path / "linked").symlink_to(tmp_path / "real")
        root = tmp_path / "linked" / "secrets"
        token = tmp_path / "real" / "secrets" / "event-router" / "token"
        token.write_text(TOKEN)
        token.chmod(mode)
        refused = refused.format(root=tmp_path / "linked")
    elif kind == "link":
        real = tmp_path / "elsewhere"
        real.write_text(TOKEN)
        real.chmod(mode)
        token.symlink_to(real)
    elif kind == "fifo":
        os.mkfifo(token, mode)
    else:
        token.write_text(TOKEN)
        token.chmod(mode)
    proc = run_check(router_check_at(tmp_path, port),
                     {"BP_SECRET": str(INIT_SECRET), "BP_SECRETS_DIR": str(root),
                      "BP_PLACEHOLDERS": str(PLACEHOLDERS)})
    assert TOKEN not in proc.stdout + proc.stderr
    if refused is None:
        assert proc.returncode == 0, proc.stdout
        assert proc.stdout.startswith("event-router: ok: "), proc.stdout
    else:
        assert (proc.returncode, proc.stdout) == (
            1, f"event-router: the token is not usable: {refused}\n"), proc.stdout
        assert [auth for _, auth in behaviour["requests"] if auth] == [], "a token was sent"


# --- the image layout (calls 1 and 2) -----------------------------------------------


def services_table() -> dict[str, str]:
    rows = [line.split() for line in SERVICES_TABLE.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    assert all(len(r) == 2 for r in rows), rows
    table = dict(rows)
    assert len(table) == len(rows), "a service is listed twice"
    return table


def test_services_table_lists_every_shipped_service_with_its_own_uid():
    """Call 2: one row per service, ``<service> <uid>``, in the Python image's 7100 range,
    no uid twice, and exactly the services that ship a directory under /opt/bp/services."""
    table = services_table()
    # Task 2.2, M8: memory-dashboard 7106 (the row the header reserves for it). bphome, the
    # home app, joined the image in Milestone 3 (slice S1) with the uid after the reserved
    # Milestone 2 rows (7107 stays scheduler's); the Ollama relay, in its own container since
    # the merge of Milestone 3, the uid after it. Task 4.10: egress, 7110 (spec M4, section 2
    # table; 7109 until the merge of Milestone 2 gave it to ollama-relay, conductor 2026-11-19).
    assert table == {"event-router": "7100", "a2a-gateway": "7101", "runtime-security": "7102",
                     "metrics-engine": "7103", "compliance": "7104", "docs-portal": "7105",
                     "memory-dashboard": "7106", "bphome": "7108", "ollama-relay": "7109",
                     "egress": "7110", "authz-broker": "7111"}
    assert len(set(table.values())) == len(table)
    for name, uid in table.items():
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]*", name), name
        assert uid.isdigit() and 7100 <= int(uid) <= 7199, (name, uid)
    shipped = sorted(p.name for p in SERVICES_DIR.iterdir())
    assert shipped == sorted(table)


def test_each_service_ships_its_run_and_its_check():
    """Call 1: /opt/bp/services/<svc>/{run,data/check}, both executable, and data/probe,
    the relay probe (step A review); nothing else of s6's (no type file, no dependencies.d)."""
    for name in services_table():
        d = SERVICES_DIR / name
        files = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())
        assert files == ["data/check", "data/probe", "run"], (name, files)
        for f in ("run", "data/check"):
            assert os.access(d / f, os.X_OK), (name, f)
    assert ROUTER_RUN.read_text().splitlines()[-1] == "exec /opt/bp/libexec/event-router-serve"


ROUTER_DLQ = "DLQ_PATH=/data/event-router/dlq.sqlite"
ROUTER_EXEC = "exec /opt/bp/libexec/event-router-serve"


def router_run_violations(text: str, tmp_path: Path) -> list[str]:
    """Run event-router's run script (``text``) with its database in ``tmp_path`` and its
    exec replaced by a probe, and list how what the router would create, or a dlq.sqlite
    file an older volume holds, keeps bits for others or group write (Task 8.2: the
    dead-letter queue may hold event payloads; a restore is faithful to these modes)."""
    data = tmp_path / "data"
    data.mkdir()
    probe = tmp_path / "probe.out"
    assert text.count(ROUTER_DLQ) == 1 and text.count(ROUTER_EXEC) == 1
    script = tmp_path / "run"
    script.write_text(text.replace(ROUTER_DLQ, f"DLQ_PATH={data}/dlq.sqlite").replace(
        ROUTER_EXEC, f"exec /bin/sh -c 'umask > {probe}; : > {data}/new'"))
    script.chmod(0o755)
    # An older volume: the family at 0644, 0666, 0604; -shm is a link to a file elsewhere,
    # which must keep its mode; a file of another name is not the router's to change.
    old = {"dlq.sqlite": 0o644, "dlq.sqlite-wal": 0o666, "dlq.sqlite-journal": 0o604}
    for name, mode in old.items():
        (data / name).write_bytes(b"x")
        (data / name).chmod(mode)
    outside = tmp_path / "outside"
    outside.write_bytes(b"x")
    outside.chmod(0o644)
    (data / "dlq.sqlite-shm").symlink_to(outside)
    (data / "other.sqlite").write_bytes(b"x")
    (data / "other.sqlite").chmod(0o644)
    # Started with umask 022, a container's default, whatever this process's umask is.
    proc = subprocess.run([str(script)], capture_output=True, text=True, timeout=30,
                          stdin=subprocess.DEVNULL, env={"PATH": os.environ["PATH"]},
                          umask=0o022)
    if proc.returncode != 0:
        return [f"the run script exited {proc.returncode}: {proc.stdout}{proc.stderr}"]
    problems = []
    for name in old:
        mode = (data / name).stat().st_mode & 0o777
        if mode & 0o027:
            problems.append(f"{name} is {mode:o} after the start")
    if (outside.stat().st_mode & 0o777) != 0o644:
        problems.append("the chmod followed the link dlq.sqlite-shm")
    if ((data / "other.sqlite").stat().st_mode & 0o777) != 0o644:
        problems.append("a file of another name changed")
    umask = int(probe.read_text().strip(), 8)
    if umask != 0o027:
        problems.append(f"the router runs with umask {umask:o}, not 027")
    if (data / "new").stat().st_mode & 0o027:
        problems.append(f"a new file is {(data / 'new').stat().st_mode & 0o777:o}")
    return problems


def test_router_run_creates_and_leaves_its_database_without_other_bits(tmp_path):
    text = ROUTER_RUN.read_text()
    assert "\numask 027\n" in text and text.index("\numask 027\n") < text.index(ROUTER_EXEC)
    assert ('    if [ -f "$f" ] && [ ! -L "$f" ]; then\n'
            '        if ! chmod g-w,o-rwx "$f"; then\n') in text
    assert ('for f in "$DLQ_PATH" "$DLQ_PATH-wal" "$DLQ_PATH-shm" "$DLQ_PATH-journal"; do\n'
            in text)
    assert router_run_violations(text, tmp_path) == []


@pytest.mark.parametrize("old, new", [
    ("\numask 027\n", "\n"),                                       # no umask
    ("\numask 027\n", "\numask 022\n"),                            # the image's default
    ('        if ! chmod g-w,o-rwx "$f"; then\n', "        if false; then\n"),  # no chmod
    ("chmod g-w,o-rwx", "chmod o-rwx"),                            # group write kept
    (' && [ ! -L "$f" ]', ""),                                     # follows a link
    ('"$DLQ_PATH" "$DLQ_PATH-wal"', '"$DLQ_PATH"'),                # the log left at 0666
])
def test_router_run_mutants_are_caught(tmp_path, old, new):
    text = ROUTER_RUN.read_text()
    assert text.count(old) == 1, old
    assert router_run_violations(text.replace(old, new), tmp_path) != []


def test_the_image_has_no_s6():
    """Call 1: the image drops s6-overlay. Since Milestone 3 (slice S1) front has none
    either (tests/unit/test_front_home_split.py and tests/container/test_images.py)."""
    assert not (ROOTFS / "etc" / "s6-overlay").exists()
    text = (IMAGE / "Dockerfile").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "s6" not in code.lower(), [line for line in code.splitlines() if "s6" in line.lower()]
    for path in ROOTFS.rglob("*"):
        if path.is_file():
            body = path.read_text()
            assert "s6-overlay" not in body and "s6-rc" not in body, path


def test_dockerfile_creates_every_user_from_the_table_and_checks_every_uid():
    """Call 2: the users come from opt/bp/etc/services, the ownership check loops over every
    uid in it, and the entrypoint is the gateway (call 1)."""
    text = re.sub(r"\\\n", " ", (IMAGE / "Dockerfile").read_text())
    runs = [line for line in text.splitlines() if line.startswith("RUN ")]
    users = [r for r in runs if "adduser" in r]
    assert len(users) == 1, users
    assert "/opt/bp/etc/services" in users[0] and "while read" in users[0], users[0]
    assert re.search(r"addgroup -S -g \"\$uid\" \"\$svc\"", users[0]), users[0]
    assert re.search(r"adduser -S -D -H -u \"\$uid\" -G \"\$svc\"", users[0]), users[0]
    owner = [r for r in runs if "writable by" in r]
    assert len(owner) == 1, owner
    assert "/opt/bp/etc/services" in owner[0] and "-user \"$uid\"" in owner[0], owner[0]
    assert "-group \"$uid\" -perm -0020" in owner[0], owner[0]
    assert re.search(r'^ENTRYPOINT \["/opt/bp/libexec/stack-gateway"\]$', text, re.M)
    # Every service declares its relay probe; the build fails without one.
    assert '[ -f "/opt/bp/services/$svc/data/probe" ]' in users[0], users[0]
    assert re.search(r"^USER 7100:7100$", text, re.M)


def test_scripts_are_executable_with_the_image_interpreters():
    for script, shebang in ((GATEWAY, "#!/usr/bin/python3 -I\n"), (ROUTER_CHECK, "#!/usr/bin/python3 -I\n"),
                            (SELF_CHECK, "#!/usr/bin/python3 -I\n"), (HEALTHCHECK, "#!/bin/sh\n"),
                            (RUN_BOUNDED, "#!/usr/bin/python3 -I\n"),
                            (ROUTER_RUN, "#!/bin/sh\n"),
                            (ROOTFS / "opt" / "bp" / "libexec" / "event-router-serve",
                             "#!/opt/bp/event-router/venv/bin/python3 -I\n"),
                            # Task 4.10: the proxy and its check need only the image's Python.
                            (ROOTFS / "opt" / "bp" / "libexec" / "egress-proxy",
                             "#!/usr/bin/python3 -I\n"),
                            (SERVICES_DIR / "egress" / "data" / "check", "#!/usr/bin/python3 -I\n"),
                            (SERVICES_DIR / "egress" / "run", "#!/bin/sh\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script


# --- stack-gateway: in-process pieces -------------------------------------------------


def load_gateway():
    loader = importlib.machinery.SourceFileLoader("stack_gateway", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_allow_list_accepts_loopback_and_resolved_names_only(monkeypatch):
    gw_mod = load_gateway()

    async def go() -> list[bool]:
        gw = gw_mod.Gateway(["front"], 8085)
        loop = asyncio.get_running_loop()

        async def fake_getaddrinfo(name, *args, **kwargs):
            if name == "front":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.9.0.5", 0))]
            raise OSError("unknown host")

        monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
        return [await gw.allowed(p) for p in
                ("127.0.0.1", "::1", "10.9.0.5", "10.9.0.6", "not-an-ip", "")]

    assert asyncio.run(go()) == [True, True, True, False, False, False]


def test_the_a2a_gateway_lets_in_the_memory_service_but_no_one_off_container_of_it(monkeypatch):
    """Plan task G5, with the owner's compose.delegation.yaml: Docker's DNS answers the name memory with the address of the container
    `up` started. One made by `docker compose run memory` holds the same secrets at an address
    of its own, which no name on the list resolves to, so the relay refuses it; so it does
    while memory is stopped and its name resolves to nothing."""
    gw_mod = load_gateway()
    override = (IMAGE.parents[1] / "compose.delegation.yaml").read_text()
    names = re.search(r'^    environment: \{BP_GATEWAY_ALLOW: "([^"]+)"', override, re.M)[1].split(",")
    dns = {"front": "10.9.0.5", "bphome": "10.9.0.6", "memory": "10.9.0.7", "memory-mcp": "10.9.0.8"}
    one_off = "10.9.0.99"

    async def go() -> list[bool]:
        async def fake_getaddrinfo(name, *args, **kwargs):
            if name in dns:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (dns[name], 0))]
            raise OSError("unknown host")

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake_getaddrinfo)
        up = [await gw_mod.Gateway(names, 8100).allowed(p)
              for p in ("10.9.0.7", one_off, "10.9.0.8")]
        del dns["memory"]
        return [*up, await gw_mod.Gateway(names, 8100).allowed(one_off)]

    assert asyncio.run(go()) == [True, False, False, False]


def test_health_has_its_own_connection_limit():
    gw_mod = load_gateway()
    assert (gw_mod.FORWARD_CONNECTIONS, gw_mod.HEALTH_CONNECTIONS) == (256, 16)


def test_restart_backoff_doubles_to_30_s_and_resets_after_a_stable_run():
    """Call 3: 1 s, then 2, 4 and so on up to 30 s. A run of STABLE_RUN_S or longer starts
    the next wait at 1 s again, so a service that fails once a day is not held back."""
    gw_mod = load_gateway()
    delays, delay = [], None
    for _ in range(8):
        delay = gw_mod.next_delay(delay, ran_for=0.1)
        delays.append(delay)
    assert delays == [1, 2, 4, 8, 16, 30, 30, 30]
    assert gw_mod.STABLE_RUN_S == 60
    assert gw_mod.next_delay(30, ran_for=59.9) == 30
    assert gw_mod.next_delay(30, ran_for=60) == 1


@pytest.mark.parametrize("returncode, want", [
    (0, "exited with code 0"), (3, "exited with code 3"),
    (-9, "killed by signal 9 (SIGKILL)"), (-15, "killed by signal 15 (SIGTERM)"),
])
def test_exit_reasons_name_the_code_or_the_signal(returncode, want):
    assert load_gateway().describe_exit(returncode) == want


async def idle_relay_then_healthz(gw_mod, forward_limit: int,
                                  health_limit: int) -> tuple[int, int, bytes]:
    """Fill every forward slot with an idle relayed connection, queue one more, then
    ask /healthz. Returns (upstream connections, forward connections, /healthz reply)."""
    upstream: list[asyncio.StreamWriter] = []

    async def hold(_r, w):  # an upstream that accepts and never answers
        upstream.append(w)

    up = await asyncio.start_server(hold, "127.0.0.1", 0)
    gw = gw_mod.Gateway([], up.sockets[0].getsockname()[1],
                        forward_limit=forward_limit, health_limit=health_limit)
    fwd = await asyncio.start_server(gw.forward, "127.0.0.1", 0)
    hc = await asyncio.start_server(gw.health, "127.0.0.1", 0)
    clients = []
    try:
        for _ in range(forward_limit + 1):
            clients.append(await asyncio.open_connection("127.0.0.1", fwd.sockets[0].getsockname()[1]))
        for _ in range(100):  # until every slot holds its upstream connection
            if len(upstream) >= forward_limit:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)  # the extra connection must stay queued, not relayed
        held = len(upstream)
        r, w = await asyncio.open_connection("127.0.0.1", hc.sockets[0].getsockname()[1])
        w.write(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        await w.drain()
        try:
            reply = await asyncio.wait_for(r.read(), timeout=5)
        except asyncio.TimeoutError:
            reply = b""
        w.close()
        return held, len(clients), reply
    finally:
        for _, cw in clients:
            cw.close()
        for uw in upstream:
            uw.close()
        for srv in (fwd, hc, up):
            srv.close()


def test_healthz_answers_while_every_forward_slot_is_held():
    """Idle relayed connections (kept up to IDLE_TIMEOUT_S) cannot starve /healthz. (This
    in-process gateway runs no child, so its verdict is red; what counts is the answer.)"""
    gw_mod = load_gateway()
    held, opened, reply = asyncio.run(idle_relay_then_healthz(gw_mod, 4, 2))
    assert (held, opened) == (4, 5), "the forward slots were not all held (the 5th must queue)"
    assert reply.startswith(b"HTTP/1.1 503 Service Unavailable\r\n"), reply
    assert reply.endswith(b"\r\n\r\nstack-gateway: this gateway runs no child\n"), reply
    # Control: with no health slot at all, the same request gets no answer, so the
    # test would see a starved listener.
    held, _, reply = asyncio.run(idle_relay_then_healthz(gw_mod, 4, 0))
    assert held == 4 and reply == b"", reply


# --- stack-gateway: the real process --------------------------------------------------


def write_service(root: Path, name: str, run: str | None, check: str | None = None,
                  probe: bool = False) -> Path:
    """One service directory as the image ships it: run, data/check and, with ``probe``,
    event-router's data/probe (the fake router answers it)."""
    d = root / name
    (d / "data").mkdir(parents=True)
    if probe:
        (d / "data" / "probe").write_text(ROUTER_PROBE.read_text())
    if run is not None:
        (d / "run").write_text(f"#!/bin/sh\n{run}\n")
        (d / "run").chmod(0o755)
    if check is not None:
        (d / "data" / "check").write_text(f"#!/bin/sh\n{check}\n")
        (d / "data" / "check").chmod(0o755)
    return d


class Gateway:
    """A running stack-gateway process on loopback ports."""

    def __init__(self, proc: subprocess.Popen, relay: int, health: int, log: Path):
        self.proc, self.relay, self.health, self.log = proc, relay, health, log

    def stderr(self) -> str:
        return self.log.read_text()


@pytest.fixture
def start_gateway(tmp_path):
    """start(service, services_dir, target_port, **env) -> Gateway; every
    gateway is stopped with SIGTERM afterwards and must exit 0. With ``wait`` it returns
    once the health port answers and the child was started. The child counts healthy at
    once (BP_GATEWAY_SETTLE=0) unless a test sets the settle time itself. ``script`` runs a
    test copy of the gateway instead of the shipped one (Task 2.11: ``gateway_reading``)."""
    procs: list[subprocess.Popen] = []

    def start(service: str | None, services: Path, target: int = 1, wait: bool = True,
              script: Path = GATEWAY, **extra: str) -> Gateway:
        relay, health = free_port(), free_port()
        env = {"PATH": os.environ["PATH"], "BP_GATEWAY_FORWARD": f"{relay}:{target}",
               "BP_GATEWAY_HEALTH": str(health), "BP_GATEWAY_LISTEN": "127.0.0.1",
               "BP_GATEWAY_ALLOW": "front.invalid",
               "BP_SERVICES_DIR": str(services), "BP_GATEWAY_SETTLE": "0", **extra}
        if service is not None:
            env["BP_SERVICE"] = service
        log = tmp_path / f"gateway-{len(procs)}.log"
        with log.open("w") as err:
            proc = subprocess.Popen([sys.executable, "-I", str(script)], env=env, stderr=err,
                                    stdout=subprocess.DEVNULL, text=True)
        procs.append(proc)
        gw = Gateway(proc, relay, health, log)
        if not wait:
            return gw
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", health), timeout=1).close()
                if service is None or f"started {service} (pid" in log.read_text():
                    return gw
            except OSError:
                pass
            if proc.poll() is not None:
                pytest.fail(f"the gateway exited {proc.returncode}: {log.read_text()}")
            time.sleep(0.05)
        proc.kill()
        pytest.fail(f"the gateway did not start: {log.read_text()}")

    yield start
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
            assert proc.wait(timeout=20) == 0, "the gateway did not stop cleanly on SIGTERM"


def get(port: int, path: str, method: str = "GET") -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


def services_report(gw: Gateway) -> tuple[int, dict]:
    status, body = get(gw.health, "/healthz/services")
    return status, json.loads(body)


def quiet(entry: dict) -> dict:
    """The entry without its "oom" block (Task 2.11), after checking that block says no OOM
    kill happened: these tests run the shipped gateway, which reads the host's own cgroup
    (none on macOS, so "unknown"), and no test here makes one."""
    entry = dict(entry)
    oom = entry.pop("oom")
    assert oom["kills"] in (0, None) and oom["service_kills"] == 0, oom
    assert oom["last_at"] is None, oom
    return entry


def wait_until(predicate, timeout_s: float = 20, interval_s: float = 0.05):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval_s)
    pytest.fail(f"condition not met within {timeout_s}s")


@pytest.mark.parametrize("service, layout, needle", [
    (None, "ok", "BP_SERVICE is not set"),
    ("", "ok", "BP_SERVICE is not set"),
    ("Bad_Name", "ok", "BP_SERVICE is not a service name: 'Bad_Name'"),
    ("../event-router", "ok", "BP_SERVICE is not a service name: '../event-router'"),
    ("other", "ok", "this image ships no service other (no executable {dir}/other/run)"),
    ("svc", "no-run", "this image ships no service svc (no executable {dir}/svc/run)"),
    ("svc", "not-executable", "this image ships no service svc (no executable {dir}/svc/run)"),
])
def test_gateway_refuses_a_service_the_image_does_not_ship(start_gateway, tmp_path, service,
                                                           layout, needle):
    """Call 1: the gateway refuses a name with no /opt/bp/services/<name>/run (exit 2),
    before it listens or starts anything."""
    services = tmp_path / "services"
    marker = tmp_path / "ran"
    write_service(services, "svc", None if layout == "no-run" else f"touch {marker}; exec sleep 60")
    if layout == "not-executable":
        (services / "svc" / "run").chmod(0o644)
    gw = start_gateway(service, services, wait=False)
    assert gw.proc.wait(timeout=15) == 2
    assert f"stack-gateway: {needle.format(dir=services)}" in gw.stderr(), gw.stderr()
    assert not marker.exists()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", gw.health), timeout=1).close()


def test_gateway_runs_its_service_as_its_one_child(start_gateway, tmp_path, router):
    """Call 1: the gateway starts that service's run as its only child, as its own uid,
    and relays to it; the child sees BP_SERVICE."""
    port, _ = router
    services = tmp_path / "services"
    facts = tmp_path / "facts"
    write_service(services, "svc", f'echo "$$ $PPID $(id -u) $BP_SERVICE" >> {facts}; exec sleep 600')
    gw = start_gateway("svc", services, target=port)
    rows = wait_until(lambda: facts.exists() and facts.read_text().splitlines())
    time.sleep(0.5)
    rows = facts.read_text().splitlines()
    assert len(rows) == 1, rows
    pid, ppid, uid, name = rows[0].split()
    assert int(ppid) == gw.proc.pid and int(uid) == os.getuid() and name == "svc", rows
    status, body = get(gw.relay, "/health")
    assert status == 200 and json.loads(body)["status"] == "ok"
    assert "started svc" in gw.stderr(), gw.stderr()


def test_gateway_restarts_its_child_and_reports_it(start_gateway, tmp_path):
    """Call 3 (Task 2.11's in-container knowledge): a child that keeps exiting is restarted
    after 1 s, then 2 s, ...; while it is down, /healthz/services answers 503 with one red
    entry that carries the restart count and the last exit, and the gateway itself stays
    up and answering."""
    services = tmp_path / "services"
    starts = tmp_path / "starts"
    write_service(services, "svc", f"python3 -c 'import time; print(time.monotonic())' >> {starts}; exit 3",
                  check="echo 'svc: ok'")
    gw = start_gateway("svc", services)

    def start_times() -> list[float]:
        return [float(t) for t in starts.read_text().split()] if starts.exists() else []

    def down_after(n: int):
        # The gateway counts a restart (restarts += 1) before it starts that run, and the
        # child is not "running" until its process exists, so the entry can read red with
        # `restarts` already n while run n+1 has not written its start time yet. Wait for the
        # n+1 start times too, or a fast poll in that window sees only n of them.
        status, report = services_report(gw)
        entry = report["services"][0]
        if entry["restarts"] >= n and entry["state"] == "red" and len(start_times()) >= n + 1:
            return status, report
        return None

    status, report = wait_until(lambda: down_after(2), timeout_s=30)
    assert status == 503
    assert report["schema"] == "bp-service-health/1"
    assert len(report["services"]) == 1
    entry = report["services"][0]
    assert set(entry) == {"name", "state", "reason", "restarts", "last_exit", "oom"}
    assert (entry["name"], entry["last_exit"]) == ("svc", "exited with code 3")
    assert re.fullmatch(r"svc: not running: exited with code 3; restarted \d+ times?; next start "
                        r"in \d+ s", entry["reason"]), entry
    times = start_times()
    assert len(times) >= 3, times
    gaps = [b - a for a, b in zip(times, times[1:])]
    # 1 s before the first restart, 2 s before the second (small scheduling slack).
    assert gaps[0] >= 0.9 and gaps[1] >= 1.9, gaps
    assert gaps[1] > gaps[0] + 0.5, gaps
    assert gw.proc.poll() is None, "the gateway exited with its child"
    assert re.search(r"svc exited with code 3; restart 1 in 1 s", gw.stderr()), gw.stderr()


SERVICE_SERVER = """\
import http.server, json, sys
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        body = json.dumps({"status": "ok", "taxonomy_loaded": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


def serving(tmp_path: Path, port: int) -> str:
    """A command that serves event-router's probe answer on 127.0.0.1:<port> (the run's own
    server, so the gateway's port-in-use guard does not block its restarts)."""
    server = tmp_path / "service_server.py"
    server.write_text(SERVICE_SERVER)
    return f"exec {sys.executable} -I {server} {port}"


def test_gateway_reports_the_last_exit_after_a_restart_that_holds(start_gateway, tmp_path):
    """The first run is killed by a signal, the second stays up: the entry is the service's
    own check again, green, and still says how often and why it was restarted."""
    port = free_port()
    services = tmp_path / "services"
    runs = tmp_path / "runs"
    write_service(services, "svc", f'echo run >> {runs}; [ "$(wc -l < {runs})" -gt 1 ] || '
                                   f'kill -9 $$; {serving(tmp_path, port)}',
                  check="echo 'svc: ok: fine'", probe=True)
    # The first run was short, so the second counts healthy only after a stable run.
    gw = start_gateway("svc", services, target=port, BP_GATEWAY_STABLE_RUN="1")

    def green():
        status, report = services_report(gw)
        entry = report["services"][0]
        return (status, report) if entry["state"] == "green" and entry["restarts"] else None

    status, report = wait_until(green, timeout_s=20)
    assert status == 200
    assert [quiet(e) for e in report["services"]] == [
        {"name": "svc", "state": "green", "reason": "svc: ok: fine", "restarts": 1,
         "last_exit": "killed by signal 9 (SIGKILL)"}]
    assert runs.read_text().split() == ["run", "run"]


def test_gateway_forwards_sigterm_to_the_child_then_exits(start_gateway, tmp_path):
    """Call 3: SIGTERM goes to the child, and then the gateway exits 0."""
    services = tmp_path / "services"
    seen = tmp_path / "seen"
    write_service(services, "svc", f"trap 'echo TERM > {seen}; exit 0' TERM; "
                                   f"echo up > {seen}; while :; do sleep 0.1; done")
    gw = start_gateway("svc", services)
    wait_until(lambda: seen.exists() and seen.read_text() == "up\n")
    gw.proc.send_signal(signal.SIGTERM)
    assert gw.proc.wait(timeout=15) == 0
    assert seen.read_text() == "TERM\n"
    assert "restart" not in gw.stderr().split("stopping")[-1], gw.stderr()


def test_gateway_kills_a_child_that_ignores_sigterm(start_gateway, tmp_path):
    """A child that ignores SIGTERM is killed after BP_GATEWAY_STOP_GRACE seconds (default
    8 s, inside Docker's 10 s stop timeout); the gateway still exits 0."""
    services = tmp_path / "services"
    pidfile = tmp_path / "pid"
    write_service(services, "svc", f"trap '' TERM; echo $$ > {pidfile}; while :; do sleep 0.1; done")
    gw = start_gateway("svc", services, BP_GATEWAY_STOP_GRACE="1")
    pid = int(wait_until(lambda: pidfile.exists() and pidfile.read_text().strip()))
    began = time.monotonic()
    gw.proc.send_signal(signal.SIGTERM)
    assert gw.proc.wait(timeout=15) == 0
    assert 0.9 <= time.monotonic() - began < 8
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert load_gateway().DEFAULT_STOP_GRACE_S == 8


def test_gateway_exits_for_its_own_failure_before_starting_the_child(start_gateway, tmp_path):
    """Call 3: the gateway exits only for its own failures (here: its health port is taken),
    and then Docker restarts the container; the child is never started."""
    services = tmp_path / "services"
    marker = tmp_path / "ran"
    write_service(services, "svc", f"touch {marker}; exec sleep 60")
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        relay = free_port()
        env = {"PATH": os.environ["PATH"], "BP_GATEWAY_FORWARD": f"{relay}:1",
               "BP_GATEWAY_HEALTH": str(busy.getsockname()[1]), "BP_GATEWAY_LISTEN": "127.0.0.1",
               "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services)}
        proc = subprocess.run([sys.executable, "-I", str(GATEWAY)], env=env, capture_output=True,
                              text=True, timeout=15)
    assert proc.returncode == 1, proc.stderr
    assert "stack-gateway: cannot listen on 127.0.0.1:" in proc.stderr, proc.stderr
    assert not marker.exists()


@pytest.mark.parametrize("target", ["relay", "health"])
def test_gateway_refuses_to_relay_to_its_own_listener(tmp_path, target):
    """Step A review: BP_GATEWAY_FORWARD=8180:8099 would relay to the gateway's own health
    listener (or 8180:8180 to itself), and front's route would reach no service. The
    gateway refuses it at start (exit 2), before it listens or starts the child."""
    services = tmp_path / "services"
    marker = tmp_path / "ran"
    write_service(services, "svc", f"touch {marker}; exec sleep 60")
    relay, health = free_port(), free_port()
    forward = f"{relay}:{relay if target == 'relay' else health}"
    env = {"PATH": os.environ["PATH"], "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services),
           "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_HEALTH": str(health),
           "BP_GATEWAY_FORWARD": forward}
    proc = subprocess.run([sys.executable, "-I", str(GATEWAY)], env=env, capture_output=True,
                          text=True, timeout=15)
    assert proc.returncode == 2, proc.stderr
    which = "relay" if target == "relay" else "health"
    assert (f"stack-gateway: BP_GATEWAY_FORWARD {forward} targets the gateway's own {which} "
            f"listener") in proc.stderr, proc.stderr
    assert not marker.exists()


@pytest.mark.parametrize("value", [None, "", "8180", "8180:8085:1", "8180:x", "0:8085"])
def test_gateway_needs_one_forward_pair(tmp_path, value):
    """Call 3: BP_GATEWAY_FORWARD stays a single LISTEN:TARGET pair, and compose always sets
    it (no default that would quietly point at another service's port)."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 60")
    env = {"PATH": os.environ["PATH"], "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services),
           "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_HEALTH": str(free_port())}
    if value is not None:
        env["BP_GATEWAY_FORWARD"] = value
    proc = subprocess.run([sys.executable, "-I", str(GATEWAY)], env=env, capture_output=True,
                          text=True, timeout=15)
    assert proc.returncode != 0
    assert "BP_GATEWAY_FORWARD" in proc.stderr, proc.stderr


@pytest.fixture
def relay_gateway(start_gateway, router, tmp_path):
    """A gateway relaying to the fake router, with a fake child and a service check that
    fails while <check>.fail exists."""
    port, _ = router
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600",
                  check="[ -f \"$0.fail\" ] && { echo 'svc: down'; exit 1; }\necho 'svc: ok: fine'",
                  probe=True)
    return start_gateway("svc", services, target=port), services / "svc" / "data" / "check"


def test_gateway_relays_to_the_service(relay_gateway):
    gw, _ = relay_gateway
    status, body = get(gw.relay, "/health")
    assert status == 200 and json.loads(body)["status"] == "ok"


def test_gateway_healthz_reports_the_verdict(relay_gateway):
    gw, check = relay_gateway
    assert get(gw.health, "/healthz") == (
        200, f"stack-gateway: ok: svc: svc: ok: fine; relay :{gw.relay} reaches svc (GET "
             f"/health: HTTP 200, taxonomy_loaded)\n")
    Path(f"{check}.fail").write_text("")
    assert get(gw.health, "/healthz") == (503, "svc: down\n")
    assert get(gw.health, "/") == (404, "not found\n")
    assert get(gw.health, "/healthz", "POST")[0] == 405
    assert get(gw.health, "/healthz", "HEAD") == (503, "")


# --- GET /healthz/services: one entry, named BP_SERVICE (call 3) ------------------------


def one_entry_gateway(start_gateway, tmp_path, router, check: str | None) -> Gateway:
    """A settled child whose relay reaches the fake router (its probe passes), so the entry
    is the service check's."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check=check, probe=True)
    gw = start_gateway("svc", services, target=router[0])
    # The child is started right after the listeners; wait until it is running.
    wait_until(lambda: "started svc" in gw.stderr())
    return gw


@pytest.mark.parametrize("check, status, state, reason", [
    ("echo 'svc: ok: fine'", 200, "green", "svc: ok: fine"),
    ("echo 'svc: degraded'; exit 2", 503, "amber", "svc: degraded"),
    ("echo 'svc: down'; echo 'second line'; exit 1", 503, "red", "svc: down"),
    ("exit 7", 503, "red", "svc: check failed with exit code 7"),
    ("exit 0", 200, "green", "svc: ok"),
])
def test_healthz_services_answers_the_one_service(start_gateway, tmp_path, router, check, status,
                                                  state, reason):
    gw = one_entry_gateway(start_gateway, tmp_path, router, check)
    got_status, report = services_report(gw)
    assert got_status == status, report
    report["services"] = [quiet(e) for e in report["services"]]
    assert report == {"schema": "bp-service-health/1", "release": None, "services": [
        {"name": "svc", "state": state, "reason": reason, "restarts": 0, "last_exit": None}]}


def test_healthz_services_red_without_a_check(start_gateway, tmp_path, router):
    gw = one_entry_gateway(start_gateway, tmp_path, router, None)
    status, report = services_report(gw)
    assert status == 503
    check = tmp_path / "services" / "svc" / "data" / "check"
    assert report["services"][0]["reason"] == f"svc: no executable health check at {check}"


def test_healthz_services_caps_the_check_and_kills_its_group(start_gateway, tmp_path, router):
    """A check that hangs is red after 4 s, and it and the child it started are gone."""
    pids = tmp_path / "pids"
    gw = one_entry_gateway(start_gateway, tmp_path, router,
                           f"echo $$ >> {pids}; sleep 30 & echo $! >> {pids}; wait")
    began = time.monotonic()
    status, report = services_report(gw)
    elapsed = time.monotonic() - began
    assert status == 503
    assert report["services"][0]["reason"] == "svc: check timed out after 4s"
    assert 4 <= elapsed < 7, elapsed
    started = [int(p) for p in pids.read_text().split()]
    assert len(started) == 2

    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    deadline = time.monotonic() + 5
    while any(alive(p) for p in started) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not [p for p in started if alive(p)], "a timed-out check was left running"


def test_healthz_services_head_methods_and_shared_runs(start_gateway, tmp_path, router):
    runs = tmp_path / "runs"
    gw = one_entry_gateway(start_gateway, tmp_path, router, f"echo run >> {runs}; sleep 1; "
                                                    "echo 'svc: ok: fine'")
    results: list[tuple[int, str]] = []
    threads = [threading.Thread(target=lambda: results.append(get(gw.health, "/healthz/services")))
               for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert [s for s, _ in results] == [200, 200, 200], results
    # Concurrent requests share one run of the check.
    assert runs.read_text().split() == ["run"]
    assert get(gw.health, "/healthz/services", "HEAD") == (200, "")
    assert get(gw.health, "/healthz/services", "POST")[0] == 405
    assert get(gw.health, "/healthz/services?x=1")[0] == 200
    assert get(gw.health, "/healthz/servicesx")[0] == 404


# --- the relay probe, in the gateway's verdict (call 3; step A reviews 1 and 4) -------------


def self_env(gw: Gateway, **extra: str) -> dict[str, str]:
    return {"BP_GATEWAY_HEALTH": str(gw.health), "BP_SERVICE": "svc", **extra}


def entry_of(gw: Gateway) -> tuple[int, dict]:
    status, report = services_report(gw)
    return status, report["services"][0]


def test_relay_probe_green_only_with_this_service_s_answer(relay_gateway, router):
    """Step A review: the relay must reach THIS service. GET <path> from the service's own
    data/probe, through the gateway's own relay, must come back with one of its statuses and
    a body that holds its marker; any other answer (the gateway's own 404, a 503, another
    service's /health) is red, though the service check passes."""
    gw, _ = relay_gateway
    _, b = router
    status, entry = entry_of(gw)
    assert (status, quiet(entry)) == (200, {"name": "svc", "state": "green",
                                            "reason": "svc: ok: fine", "restarts": 0,
                                            "last_exit": None})
    for behaviour, want in (({"health_status": 503}, "HTTP 503, expected 200"),
                            ({"health_status": 404}, "HTTP 404, expected 200"),
                            ({"plain": True}, "does not hold taxonomy_loaded")):
        b.clear()
        b.update(behaviour)
        status, entry = entry_of(gw)
        assert (status, entry["state"]) == (503, "red"), (behaviour, entry)
        assert entry["reason"].startswith(f"stack-gateway: the relay :{gw.relay} does not reach "
                                          f"svc: GET /health answered "), entry
        assert want in entry["reason"], (behaviour, entry)


def test_relay_probe_red_when_the_relay_reaches_a_gateway_s_own_listener(relay_gateway,
                                                                         start_gateway, tmp_path):
    """The reviewed case: a relay whose target is a gateway's health listener answers 404
    "not found"; that is red, though the service's own check (on its loopback port) passes."""
    gw, _ = relay_gateway
    services = tmp_path / "services"
    other = start_gateway("svc", services, target=gw.health)
    status, entry = entry_of(other)
    assert (status, entry["state"]) == (503, "red"), entry
    assert "GET /health answered HTTP 404, expected 200" in entry["reason"], entry


@pytest.mark.parametrize("probe, needle", [
    (None, "no relay probe at {path}"),
    ("status 200\ncontains x\n", "{path}: no path line"),
    ("path /health\ncontains x\n", "{path}: no status line"),
    ("path /health\nstatus 200\n", "{path}: no contains line"),
    ("path health\nstatus 200\ncontains x\n", "{path}: line 1: the path must start with /"),
    ("path /health\nstatus 20x\ncontains x\n", "{path}: line 2: statuses are 3-digit codes"),
    ("path /health\nstatus 200\ncontains x\nbogus 1\n", "{path}: line 4: unknown key bogus"),
    ("path /health\npath /other\nstatus 200\ncontains x\n", "{path}: line 2: path given twice"),
])
def test_relay_probe_needs_a_well_formed_declaration(relay_gateway, tmp_path, probe, needle):
    gw, _ = relay_gateway
    path = tmp_path / "services" / "svc" / "data" / "probe"
    if probe is None:
        path.unlink()
    else:
        path.write_text(probe)
    status, entry = entry_of(gw)
    assert (status, entry["state"]) == (503, "red"), entry
    assert entry["reason"] == f"stack-gateway: {needle.format(path=path)}"[:300], entry


def test_every_service_declares_a_relay_probe_only_it_answers():
    """The rule step B follows: each service directory has data/probe, it parses (with the
    gateway's own parser, the one the verdict uses), it asks a path with success statuses
    only, and its marker is not a word every /health has."""
    mod = load_gateway()
    for name in services_table():
        probe = mod.read_probe(SERVICES_DIR / name / "data" / "probe")
        assert probe.path.startswith("/"), (name, probe)
        assert probe.contains and probe.contains.lower() not in {"ok", "status", "health"}, \
            (name, probe)
        if name in REFUSING_PROBES:
            continue
        assert probe.statuses and all(200 <= s < 300 for s in probe.statuses), (name, probe)
    assert mod.read_probe(ROUTER_PROBE) == mod.Probe("/health", (200,), "taxonomy_loaded")
    # Task 4.10: egress answers every request but CONNECT with one fixed refusal and has no
    # success answer to a GET, so its probe declares exactly that refusal, 405 and the fixed
    # body's own words, and nothing else (tests/unit/test_egress_proxy.py pins the body).
    for name, want in REFUSING_PROBES.items():
        assert mod.read_probe(SERVICES_DIR / name / "data" / "probe") == want, name


# Services whose relay probe is a fixed refusal, with the probe each must declare exactly.
REFUSING_PROBES = {"egress": load_gateway().Probe("/", (405,), "bp-egress: refused")}


def test_relay_probe_red_when_the_relay_s_service_is_not_there(start_gateway, tmp_path):
    """The relay is up but nothing answers on its target: the gateway closes the relayed
    connection without an answer, and the verdict says so."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check="echo 'svc: ok: fine'", probe=True)
    dead = start_gateway("svc", services, target=free_port())
    status, entry = entry_of(dead)
    assert (status, entry["state"]) == (503, "red"), entry
    assert entry["reason"].startswith(f"stack-gateway: the relay on 127.0.0.1:{dead.relay} gave "
                                      f"no HTTP answer to GET /health"), entry


# --- the gateway self-check: a client of the verdict (step A review 4) -----------------------


def test_self_check_passes_only_on_the_gateway_s_green_verdict(relay_gateway):
    gw, check = relay_gateway
    proc = run_check(SELF_CHECK, self_env(gw))
    assert (proc.returncode, proc.stdout) == (
        0, f"stack-gateway: ok: svc: svc: ok: fine; relay :{gw.relay} reaches svc (GET "
           f"/health: HTTP 200, taxonomy_loaded)\n"), proc.stdout
    Path(f"{check}.fail").write_text("")
    proc = run_check(SELF_CHECK, self_env(gw))
    assert (proc.returncode, proc.stdout) == (
        1, "stack-gateway: the gateway does not count svc healthy: svc: down\n")
    # Another service's verdict does not count for this one.
    Path(f"{check}.fail").unlink()
    proc = run_check(SELF_CHECK, self_env(gw, BP_SERVICE="other"))
    assert proc.returncode == 1 and "does not count other healthy" in proc.stdout, proc.stdout


def test_self_check_red_when_the_listener_is_not_the_gateway_s(relay_gateway):
    gw, _ = relay_gateway
    # Nothing listens on the health port.
    proc = run_check(SELF_CHECK, self_env(gw, BP_GATEWAY_HEALTH=str(free_port())))
    assert proc.returncode == 1
    assert proc.stdout.startswith("stack-gateway: the health listener on 127.0.0.1:"), proc.stdout
    # The health port answers, but not with the gateway's own 404 (here: the relay).
    proc = run_check(SELF_CHECK, self_env(gw, BP_GATEWAY_HEALTH=str(gw.relay)))
    assert proc.returncode == 1 and "expected its own 404" in proc.stdout, proc.stdout
    for bad in ({"BP_SERVICE": "Bad_Name"}, {"BP_GATEWAY_HEALTH": "x"}, {"BP_SERVICE": ""}):
        proc = run_check(SELF_CHECK, self_env(gw, **bad))
        assert proc.returncode == 1 and "malformed" in proc.stdout, (bad, proc.stdout)


# --- /opt/bp/bin/healthcheck: the self-check under run-bounded (call 1) ----------------------


def run_healthcheck(tmp_path, env: dict[str, str],
                    self_check: str | None = "echo 'stack-gateway: ok: svc: fine'"
                    ) -> subprocess.CompletedProcess:
    gate = tmp_path / "hc-self-check"
    if gate.exists():
        gate.unlink()
    if self_check is not None:
        gate.write_text(f"#!/bin/sh\n{self_check}\n")
        gate.chmod(0o755)
    full = {"PATH": os.environ["PATH"], "BP_GATEWAY_SELF_CHECK": str(gate),
            "BP_CHECK_TIMEOUT": "2", "BP_PYTHON": sys.executable,
            "BP_RUN_BOUNDED": str(RUN_BOUNDED), "TMPDIR": str(tmp_path), **env}
    return subprocess.run(["/bin/sh", str(HEALTHCHECK)], capture_output=True, text=True,
                          timeout=30, env=full)


def test_healthcheck_runs_the_self_check(tmp_path):
    proc = run_healthcheck(tmp_path, {"BP_SERVICE": "svc"})
    assert (proc.returncode, proc.stdout) == (0, "healthcheck: ok: svc stack-gateway\n"), proc.stderr


@pytest.mark.parametrize("env, self_check, want", [
    ({}, "echo ok", "healthcheck: BP_SERVICE is not set\n"),
    ({"BP_SERVICE": "Bad_Name"}, "echo ok", "healthcheck: BP_SERVICE is not a service name: Bad_Name\n"),
    ({"BP_SERVICE": "svc"}, None,
     "healthcheck: stack-gateway: no executable health check at {gate}\n"),
    ({"BP_SERVICE": "svc"}, "echo 'stack-gateway: the gateway does not count svc healthy: "
                            "svc: database refused the login'; exit 1",
     "healthcheck: stack-gateway: stack-gateway: the gateway does not count svc healthy: "
     "svc: database refused the login\n"),
    ({"BP_SERVICE": "svc"}, "sleep 30", "healthcheck: stack-gateway: check timed out after 2s\n"),
    ({"BP_SERVICE": "svc", "BP_CHECK_TIMEOUT": "0"}, "echo ok",
     "healthcheck: BP_CHECK_TIMEOUT must be a positive whole number of seconds\n"),
    ({"BP_SERVICE": "svc", "BP_PYTHON": "/nonexistent/python3"}, "echo ok",
     "healthcheck: cannot run checks under a time limit: /nonexistent/python3 is missing\n"),
])
def test_healthcheck_fails_closed(tmp_path, env, self_check, want):
    proc = run_healthcheck(tmp_path, env, self_check)
    gate = tmp_path / "hc-self-check"
    assert (proc.returncode, proc.stdout) == (1, want.format(gate=gate)), proc.stderr


def test_healthcheck_defaults_are_the_image_paths():
    text = HEALTHCHECK.read_text()
    assert "PYTHON=${BP_PYTHON:-/usr/bin/python3}" in text
    assert "BOUNDED=${BP_RUN_BOUNDED:-/opt/bp/libexec/run-bounded}" in text
    assert "timeout " not in text.split("set -u", 1)[1], "a check still runs under timeout(1)"
    assert "SELF_CHECK=${BP_GATEWAY_SELF_CHECK:-/opt/bp/libexec/stack-gateway-check}" in text
    assert "TIMEOUT=${BP_CHECK_TIMEOUT:-4}" in text
    gw = load_gateway()
    assert gw.DEFAULT_SERVICES_DIR == "/opt/bp/services"
    assert not hasattr(gw, "DEFAULT_CHECK"), "the gateway still runs a health command"


# --- every check tree is ended (step A review, finding 2) --------------------------------


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def pids_in(path: Path) -> list[int]:
    return [int(p) for p in path.read_text().split()] if path.exists() else []


def ends(pids: list[int], within_s: float = 5) -> list[int]:
    """The pids still alive after waiting up to ``within_s``."""
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline and any(alive(p) for p in pids):
        time.sleep(0.05)
    return [p for p in pids if alive(p)]


def kill_all(pids: list[int]) -> None:
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except ProcessLookupError:
            pass


def stubborn(pids: Path) -> str:
    """sh that records its pid and a descendant's, both ignoring SIGTERM, and never ends."""
    return (f"trap '' TERM; sh -c 'trap \"\" TERM; echo $$ >> {pids}; "
            f"while :; do sleep 0.1; done' </dev/null >/dev/null 2>&1 & echo $$ >> {pids}; "
            f"while :; do sleep 0.1; done")


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def started_by(marker: str) -> list[tuple[int, int, str]]:
    """(pid, pgid, argv) of every process whose argv names ``marker`` (a test's tmp_path):
    a check script runs as ``/bin/sh <tmp_path>/.../check`` and its ``sh -c`` descendants
    name the pid file under tmp_path. This process and the ``ps`` itself are left out."""
    out = subprocess.run(["ps", "-A", "-ww", "-o", "pid=", "-o", "pgid=", "-o", "args="],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    found = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and marker in parts[2] and int(parts[0]) != os.getpid():
            found.append((int(parts[0]), int(parts[1]), parts[2]))
    return found


@pytest.fixture
def no_leftovers(tmp_path):
    """After the test, nothing it started may still run, pass or fail (2026-11-20: four
    TERM-ignoring ``sleep 0.1`` loops from these tests were found re-parented to pid 1).
    Request it before ``start_gateway`` so this runs after the gateways are stopped.
    Every survivor's whole process group gets SIGKILL first (a check runs as the leader of
    a session of its own, so its ``sleep`` children, which name no path, are in that group),
    then the test fails naming them; it never leaves them running."""
    yield
    # The separator keeps .../test_x1 from also matching .../test_x10/... (review lows r1, 3).
    marker = str(tmp_path) + os.sep
    own = os.getpgrp()
    groups: set[int] = set()
    errors: list[str] = []

    def kill_all(found):
        # Every survivor found, on the first scan or a later one, gets SIGKILL (review lows
        # r1, 1); one error does not stop the rest (review lows r1, 2).
        for pid, pgid, _ in found:
            try:
                if pgid > 1 and pgid != own:
                    groups.add(pgid)
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError as e:
                errors.append(f"{pid}/{pgid}: {e.__class__.__name__}")

    survivors = started_by(marker)
    kill_all(survivors)
    deadline = time.monotonic() + 10
    while True:
        late = started_by(marker)
        kill_all(late)
        # A survivor first seen on a re-scan also outlived the test (review lows r2, 1).
        survivors += [s for s in late if s not in survivors]
        left = late + [(g, g, "process group") for g in groups if group_alive(g)]
        if not left or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert left == [], f"still running after SIGKILL to their groups: {left} {errors}"
    assert survivors == [], (f"processes this test started outlived it (killed): {survivors}"
                             f" {errors}")


def test_healthz_ends_the_whole_check_tree_at_its_time_limit(no_leftovers, start_gateway,
                                                              tmp_path):
    """/healthz's verdict runs the service check; a check and a descendant that both ignore
    SIGTERM: at 4 s the gateway sends the check's process group SIGTERM, then SIGKILL, and
    answers only when the group is gone; nothing it started is left. Requests while it runs
    share that one run."""
    services = tmp_path / "services"
    pids, runs = tmp_path / "pids", tmp_path / "runs"
    write_service(services, "svc", "exec sleep 600", check=f"echo run >> {runs}\n{stubborn(pids)}")
    gw = start_gateway("svc", services)
    try:
        results: list[tuple[int, str]] = []
        threads = [threading.Thread(target=lambda: results.append(get(gw.health, "/healthz")))
                   for _ in range(3)]
        began = time.monotonic()
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=20)
        assert results == [(503, "svc: check timed out after 4s\n")] * 3, results
        assert time.monotonic() - began < 9
        assert runs.read_text().split() == ["run"], "concurrent requests started more checks"
        started = pids_in(pids)
        assert len(started) == 2, started
        assert ends(started, within_s=1) == [], "a timed-out check tree was left running"
        # Again: each run is ended before the next, so nothing piles up.
        assert get(gw.health, "/healthz")[0] == 503
        assert len(pids_in(pids)) == 4 and ends(pids_in(pids), within_s=1) == []
    finally:
        kill_all(pids_in(pids))


def test_healthz_ends_what_a_finished_check_left_behind(start_gateway, tmp_path, router):
    """A check that passes but leaves a process in its group (stdout closed, so nothing waits
    for it): the group is ended when the check exits."""
    services = tmp_path / "services"
    pids = tmp_path / "pids"
    write_service(services, "svc", "exec sleep 600",
                  check=f"sh -c 'trap \"\" TERM; echo $$ >> {pids}; sleep 600' "
                        f"</dev/null >/dev/null 2>&1 &\nsleep 0.3\necho 'svc: ok'", probe=True)
    gw = start_gateway("svc", services, target=router[0])
    try:
        status, body = get(gw.health, "/healthz")
        assert status == 200 and body.startswith("stack-gateway: ok: svc: svc: ok; relay "), body
        assert len(pids_in(pids)) == 1
        assert ends(pids_in(pids), within_s=3) == [], "a finished check left a process running"
    finally:
        kill_all(pids_in(pids))


def test_healthz_services_ends_the_check_tree_and_its_leftovers(no_leftovers, start_gateway,
                                                                tmp_path, router):
    """The service's data/check under /healthz/services: the same rules, SIGTERM then
    SIGKILL at 4 s for a tree that ignores SIGTERM, and a finished check's leftovers."""
    pids = tmp_path / "pids"
    gw = one_entry_gateway(start_gateway, tmp_path, router, stubborn(pids))
    try:
        status, report = services_report(gw)
        assert (status, report["services"][0]["reason"]) == (503, "svc: check timed out after 4s")
        assert len(pids_in(pids)) == 2 and ends(pids_in(pids), within_s=1) == []
    finally:
        kill_all(pids_in(pids))
    left = tmp_path / "left"
    check = tmp_path / "services" / "svc" / "data" / "check"
    check.write_text(f"#!/bin/sh\nsh -c 'trap \"\" TERM; echo $$ >> {left}; sleep 600' "
                     f"</dev/null >/dev/null 2>&1 &\nsleep 0.3\necho 'svc: ok: fine'\n")
    try:
        status, report = services_report(gw)
        assert (status, report["services"][0]["state"]) == (200, "green"), report
        assert len(pids_in(left)) == 1 and ends(pids_in(left), within_s=3) == []
    finally:
        kill_all(pids_in(left))


def test_healthcheck_ends_a_check_tree_that_ignores_sigterm(tmp_path):
    """/opt/bp/bin/healthcheck (Docker's check): the self-check runs under run-bounded in a
    session of its own, so at BP_CHECK_TIMEOUT it and everything it started are killed,
    whatever they do with SIGTERM."""
    # Step A review 5, D: no step waits a fixed time. Before, the whole tree had to start
    # inside a 1 s limit (else one pid was recorded), the 5 s bound counted interpreter
    # start-up, and the orphaned descendant had 1 s to be reaped. Now the limit is 3 s,
    # the test waits for both pids (the tree exists), the time bound counts from then, and
    # the tree gets a generous deadline to be gone: a survivor of a missing SIGKILL loops
    # forever, so it is still caught.
    limit = 3
    pids = tmp_path / "pids"
    gate = tmp_path / "hc-self-check"
    gate.write_text(f"#!/bin/sh\n{stubborn(pids)}\n")
    gate.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "BP_GATEWAY_SELF_CHECK": str(gate),
           "BP_CHECK_TIMEOUT": str(limit), "BP_PYTHON": sys.executable,
           "BP_RUN_BOUNDED": str(RUN_BOUNDED), "TMPDIR": str(tmp_path), "BP_SERVICE": "svc"}
    proc = subprocess.Popen(["/bin/sh", str(HEALTHCHECK)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env)
    try:
        wait_until(lambda: len(pids_in(pids)) == 2 or proc.poll() is not None, timeout_s=30)
        ready = time.monotonic()
        assert len(pids_in(pids)) == 2, "the check tree did not start inside its time limit"
        try:
            out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            pytest.fail("the healthcheck never returned from a check that ignores SIGTERM")
        assert (proc.returncode, out) == (
            1, f"healthcheck: stack-gateway: check timed out after {limit}s\n"), err
        assert time.monotonic() - ready < limit + 3, "the tree was not killed at the limit"
        assert ends(pids_in(pids), within_s=15) == [], "a check tree outlived the healthcheck"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        kill_all(pids_in(pids))


def test_the_bounded_runner_is_init_s():
    """One implementation of "end the whole group" (Task 2.1's lib/run-bounded): the copy
    this image ships is byte for byte the init image's."""
    assert RUN_BOUNDED.read_bytes() == INIT_RUN_BOUNDED.read_bytes()


# --- health is the CURRENT child's, and no run outlives itself (step A review 3) ----------

COMPOSE = IMAGE.parents[1] / "compose.yaml"
STARTING = r"svc: starting: up \d+ s of the {need} s it must run before it counts healthy"


def health_interval_s() -> int:
    m = re.search(r"^x-health: &health\n  interval: (\d+)s$", COMPOSE.read_text(), re.M)
    assert m, "compose.yaml has no x-health interval"
    return int(m.group(1))


def test_the_child_settle_time_is_a_named_constant_inside_the_health_interval():
    """A run counts healthy after CHILD_SETTLE_S up: short enough that the first check
    Docker runs (one interval after the start) can pass, so a healthy start is not
    delayed. After a run shorter than STABLE_RUN_S (the backoff's crash loop) the next run
    counts healthy only after STABLE_RUN_S up, so a crash loop never reads green."""
    gw = load_gateway()
    assert gw.CHILD_SETTLE_S == 5 and gw.STABLE_RUN_S == 60
    assert 0 < gw.CHILD_SETTLE_S < health_interval_s() < gw.STABLE_RUN_S


def test_the_child_counts_healthy_only_after_it_settles(start_gateway, tmp_path, router):
    """/healthz/child, /healthz and /healthz/services are not green until the child has run
    BP_GATEWAY_SETTLE seconds, though the service's check and the relay probe pass."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check="echo 'svc: ok: fine'", probe=True)
    gw = start_gateway("svc", services, target=router[0], BP_GATEWAY_SETTLE="2")
    began = time.monotonic()
    status, body = get(gw.health, "/healthz/child")
    assert status == 503 and re.fullmatch(STARTING.format(need=2) + "\n", body), body
    status, body = get(gw.health, "/healthz")
    assert status == 503 and re.fullmatch(STARTING.format(need=2) + "\n", body), body
    status, report = services_report(gw)
    entry = report["services"][0]
    assert (status, entry["state"]) == (503, "amber"), report
    assert re.fullmatch(STARTING.format(need=2), entry["reason"]), entry
    wait_until(lambda: get(gw.health, "/healthz/child")[0] == 200, timeout_s=10)
    assert time.monotonic() - began >= 1.5
    status, body = get(gw.health, "/healthz/child")
    assert status == 200 and re.fullmatch(r"stack-gateway: child ok: svc up \d+ s \(run 1\)\n",
                                          body), body
    status, body = get(gw.health, "/healthz")
    assert status == 200 and body.startswith("stack-gateway: ok: svc: svc: ok: fine; "), body
    assert services_report(gw)[1]["services"][0]["state"] == "green"


def test_a_crash_loop_never_reads_green(start_gateway, tmp_path):
    """A child that keeps exiting after 1.5 s, with a service check that always passes (as
    when something else answers on the loopback port): after the first exit, no path of the
    health listener is ever 200 or green again."""
    services = tmp_path / "services"
    runs = tmp_path / "runs"
    write_service(services, "svc", f"echo run >> {runs}; sleep 1.5; exit 3",
                  check="echo 'svc: ok: fine'", probe=True)
    gw = start_gateway("svc", services, BP_GATEWAY_SETTLE="0.5", BP_GATEWAY_STABLE_RUN="4")
    wait_until(lambda: "svc exited with code 3" in gw.stderr(), timeout_s=10)
    seen: list[tuple[str, int, str]] = []
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        for path in ("/healthz/child", "/healthz", "/healthz/services"):
            status, body = get(gw.health, path)
            seen.append((path, status, body))
        time.sleep(0.1)
    assert len(runs.read_text().split()) >= 3, runs.read_text()
    green = [s for s in seen if s[1] == 200 or '"green"' in s[2]]
    assert green == [], green[:3]
    # It was seen running (not only down), counted short of a stable run.
    assert any("of the 4 s it must run before it counts healthy, because its last run lasted"
               in body for _, _, body in seen), seen[-3:]


def test_self_check_red_unless_the_gateway_counts_its_child_healthy(start_gateway, router,
                                                                   tmp_path):
    """The container health check's gateway self-check asks GET /healthz, the verdict, so it
    is red while the child settles, though the relay reaches a service that answers its
    probe."""
    port, _ = router
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check="echo 'svc: ok: fine'", probe=True)
    gw = start_gateway("svc", services, target=port, BP_GATEWAY_SETTLE="2")
    proc = run_check(SELF_CHECK, self_env(gw))
    assert proc.returncode == 1, proc.stdout
    assert re.fullmatch(r"stack-gateway: the gateway does not count svc healthy: "
                        + STARTING.format(need=2) + "\n", proc.stdout), proc.stdout
    wait_until(lambda: run_check(SELF_CHECK, self_env(gw)).returncode == 0,
               timeout_s=10)


DETACHED_SERVER = """\
import http.server, json, os, signal, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)
port, pids = int(sys.argv[1]), sys.argv[2]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        body = json.dumps({"status": "ok", "taxonomy_loaded": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
try:
    srv = http.server.HTTPServer(("127.0.0.1", port), H)
except OSError:
    sys.exit(0)
with open(pids, "a") as f:
    f.write(f"{os.getpid()}\\n")
srv.serve_forever()
"""


def detaching_run(tmp_path, port: int, python: str = sys.executable) -> tuple[str, Path, Path]:
    """A run that starts a loopback server in a session of its own (start_new_session, so
    it leaves the run's process group), which ignores SIGTERM and answers like event-router,
    waits until it answers and exits 1. Returns (run body, server pids file, runs file)."""
    server = tmp_path / "detached_server.py"
    server.write_text(DETACHED_SERVER)
    pids, runs = tmp_path / "server-pids", tmp_path / "runs"
    spawn = (f"import subprocess, sys; subprocess.Popen([sys.executable, '-I', '{server}', "
             f"'{port}', '{pids}'], start_new_session=True, stdin=subprocess.DEVNULL, "
             f"stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)")
    probe = f"import socket; socket.create_connection(('127.0.0.1', {port}), 0.2).close()"
    body = (f'echo run >> {runs}\n{python} -I -c "{spawn}"\n'
            f'i=0; while [ $i -lt 50 ]; do {python} -I -c "{probe}" 2>/dev/null && break; '
            f'sleep 0.1; i=$((i+1)); done\nexit 1')
    return body, pids, runs


def test_a_detached_server_of_a_failed_run_never_reads_green(start_gateway, tmp_path):
    """The reviewed case: a run starts a loopback server in a new session and exits. That
    server answers the service check and the relay probe, but the child is not running, so
    /healthz, /healthz/services and the self-check stay red. On Linux the gateway is a child
    subreaper: the server is re-parented to it and ended (SIGTERM, SIGKILL after the grace)
    before the restart. Elsewhere it cannot reach the server, and refuses to start the
    child again while the server holds the port; it starts it once the port is free."""
    port = free_port()
    body, pids, runs = detaching_run(tmp_path, port)
    services = tmp_path / "services"
    write_service(services, "svc", body, check="echo 'svc: ok: fine'")
    (services / "svc" / "data" / "probe").write_text(ROUTER_PROBE.read_text())
    gw = start_gateway("svc", services, target=port, BP_GATEWAY_STOP_GRACE="1")
    try:
        wait_until(lambda: "svc exited with code 1" in gw.stderr(), timeout_s=15)
        first = pids_in(pids)
        assert len(first) == 1, first
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            assert get(gw.health, "/healthz")[0] == 503
            assert services_report(gw)[1]["services"][0]["state"] != "green"
            time.sleep(0.2)
        proc = run_check(SELF_CHECK, self_env(gw))
        assert proc.returncode == 1, proc.stdout
        assert proc.stdout.startswith("stack-gateway: the gateway does not count svc healthy: "
                                      "svc: "), proc.stdout
        if sys.platform.startswith("linux"):
            assert ends(first, within_s=1) == [], "the detached server outlived its run"
            assert "restart 1 in 1 s" in gw.stderr(), gw.stderr()
            assert len(runs.read_text().split()) >= 2
        else:
            assert alive(first[0]), "the test's own premise: nothing ends the server here"
            assert runs.read_text().split() == ["run"], "started again while the port was held"
            reason = services_report(gw)[1]["services"][0]["reason"]
            assert f"not started again while 127.0.0.1:{port} is in use" in reason, reason
            assert f"127.0.0.1:{port} is in use, so svc is not started again" in gw.stderr()
            kill_all(first)
            # The next run starts a server of its own, which then blocks the one after.
            wait_until(lambda: len(pids_in(pids)) >= 2, timeout_s=40)
            assert len(runs.read_text().split()) == 2
    finally:
        kill_all(pids_in(pids))


def test_gateway_does_not_restart_its_child_while_its_port_is_in_use(start_gateway, tmp_path):
    """Any process holding the service's loopback port blocks the restart (red, with the
    reason; the restart count does not grow), and the child starts once the port is free."""
    services = tmp_path / "services"
    runs = tmp_path / "runs"
    write_service(services, "svc", f"echo run >> {runs}; sleep 0.3; exit 1",
                  check="echo 'svc: ok: fine'")
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        gw = start_gateway("svc", services, target=port)
        wait_until(lambda: "is in use, so svc is not started again" in gw.stderr(), timeout_s=10)
        time.sleep(2)
        status, report = services_report(gw)
        entry = report["services"][0]
        assert status == 503 and entry["restarts"] == 0, entry
        assert re.fullmatch(rf"svc: not running: exited with code 1; not started again while "
                            rf"127\.0\.0\.1:{port} is in use; restarted 0 times; next start in "
                            rf"\d+ s", entry["reason"]), entry
        assert runs.read_text().split() == ["run"]
    wait_until(lambda: len(runs.read_text().split()) >= 2, timeout_s=40)
    assert services_report(gw)[1]["services"][0]["restarts"] >= 1


def test_the_gateway_says_whether_it_is_a_child_subreaper(start_gateway, tmp_path):
    """On Linux the gateway makes itself a child subreaper (prctl, no capability needed);
    elsewhere (macOS, where these tests also run) it says it is not one, and runs."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600")
    gw = start_gateway("svc", services)
    if sys.platform.startswith("linux"):
        assert "child subreaper: on" in gw.stderr(), gw.stderr()
    else:
        assert (f"no child subreaper (not Linux: {sys.platform}); a process that leaves svc's "
                f"process group can outlive its run") in gw.stderr(), gw.stderr()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the subreaper is Linux only")
def test_gateway_ends_adopted_processes_when_it_stops(start_gateway, tmp_path):
    """At shutdown, a process the running service detached into a new session (re-parented
    to the gateway when its parent exits) gets SIGTERM, then SIGKILL after the grace."""
    port = free_port()
    _, pids, _ = detaching_run(tmp_path, port)
    server = tmp_path / "detached_server.py"
    spawn = (f"import subprocess, sys; subprocess.Popen([sys.executable, '-I', '{server}', "
             f"'{port}', '{pids}'], start_new_session=True, stdin=subprocess.DEVNULL, "
             f"stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)")
    services = tmp_path / "services"
    write_service(services, "svc", f'{sys.executable} -I -c "{spawn}"; exec sleep 600')
    gw = start_gateway("svc", services, BP_GATEWAY_STOP_GRACE="1")
    try:
        server_pid = wait_until(lambda: pids_in(pids))[0]
        gw.proc.send_signal(signal.SIGTERM)
        assert gw.proc.wait(timeout=15) == 0
        assert ends([server_pid], within_s=1) == [], "an adopted process outlived the gateway"
    finally:
        kill_all(pids_in(pids))


# --- one verdict behind every health surface (step A review 4, finding 1) -----------------
#
# The four surfaces: GET /healthz, GET /healthz/child, GET /healthz/services (what bphome
# reads for the light) and Docker's health check (/opt/bp/bin/healthcheck, run here with the
# real stack-gateway-check and run-bounded, as in the image). Before review 4 only Docker's
# check and /healthz tested the relay; /healthz/services and /healthz/child could be green
# while /api/<svc> through the relay reached nothing.

SURFACES = ("/healthz", "/healthz/child", "/healthz/services", "docker")


def direct_check(port: int) -> str:
    """A service check that asks the service's loopback port DIRECTLY, as event-router's
    data/check asks 127.0.0.1:8085: it passes whatever the relay does."""
    return (f"{sys.executable} -I -c \"import urllib.request; urllib.request.urlopen("
            f"'http://127.0.0.1:{port}/health', timeout=2).read()\" "
            f"&& echo 'svc: ok: answers on its port' || {{ echo 'svc: down'; exit 1; }}")


def surface_env(tmp_path: Path, services: Path) -> dict[str, str]:
    """What Docker's health check sees in the container (compose sets the BP_ ones), plus
    where the test keeps the image's files."""
    return {"BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services),
            "BP_GATEWAY_SELF_CHECK": str(SELF_CHECK), "BP_PYTHON": sys.executable,
            "BP_RUN_BOUNDED": str(RUN_BOUNDED), "TMPDIR": str(tmp_path)}


def docker_health(gw: Gateway, env: dict[str, str]) -> tuple[int, str]:
    full = {"PATH": os.environ["PATH"], **env, "BP_GATEWAY_FORWARD": f"{gw.relay}:1",
            "BP_GATEWAY_HEALTH": str(gw.health)}
    proc = subprocess.run(["/bin/sh", str(HEALTHCHECK)], capture_output=True, text=True,
                          timeout=30, env=full)
    return proc.returncode, proc.stdout


def surfaces(gw: Gateway, env: dict[str, str]) -> dict[str, tuple[bool, str]]:
    """Each surface: (green, what it said)."""
    out = {}
    for path in SURFACES[:2]:
        status, body = get(gw.health, path)
        out[path] = (status == 200, body.strip())
    status, report = services_report(gw)
    entry = report["services"][0]
    out["/healthz/services"] = (status == 200 or entry["state"] == "green", entry["reason"])
    rc, line = docker_health(gw, env)
    out["docker"] = (rc == 0, line.strip())
    return out


def surface_gateway(start_gateway, tmp_path, router, *, run: str = "exec sleep 600",
                    check: str | None = None, probe: str | None = None,
                    target: int | None = None, **extra: str) -> tuple[Gateway, dict[str, str]]:
    """A gateway as the image runs it: the service directory has run, data/check and
    data/probe."""
    port, _ = router
    services = tmp_path / "services"
    write_service(services, "svc", run, check=check if check is not None else direct_check(port))
    (services / "svc" / "data" / "probe").write_text(probe if probe is not None
                                                     else ROUTER_PROBE.read_text())
    env = surface_env(tmp_path, services)
    gw = start_gateway("svc", services, target=port if target is None else target,
                       **env, **extra)
    return gw, env


def test_every_surface_is_green_when_the_container_works(start_gateway, tmp_path, router):
    """The control for the table below: a settled child, a passing check and a relay that
    reaches the service's probe answer: every surface is green, with one reason."""
    gw, env = surface_gateway(start_gateway, tmp_path, router)
    seen = surfaces(gw, env)
    assert all(green for green, _ in seen.values()), seen
    status, body = get(gw.health, "/healthz")
    assert re.fullmatch(rf"stack-gateway: ok: svc: svc: ok: answers on its port; relay "
                        rf":{gw.relay} reaches svc \(GET /health: HTTP 200, taxonomy_loaded\)\n",
                        body), body
    assert re.fullmatch(r"stack-gateway: child ok: svc up \d+ s \(run 1\)",
                        seen["/healthz/child"][1]), seen
    assert seen["/healthz/services"][1] == "svc: ok: answers on its port", seen
    assert seen["docker"][1].startswith("healthcheck: ok: svc stack-gateway"), seen


def test_a_broken_relay_is_red_on_every_surface(start_gateway, tmp_path, router):
    """The reviewed case: the service answers on its port (its direct check passes) but the
    relay's target is a port nothing uses, so /api/<svc> through front reaches nothing.
    /healthz/services, which bphome trusts for the light and so for the stack's /healthz, is
    red with the relay's reason, as are the other three surfaces."""
    gw, env = surface_gateway(start_gateway, tmp_path, router, target=free_port())
    with pytest.raises((OSError, http.client.HTTPException)):  # the premise: reaches nothing
        get(gw.relay, "/health")
    seen = surfaces(gw, env)
    assert [s for s, (green, _) in seen.items() if green] == [], seen
    status, report = services_report(gw)
    entry = report["services"][0]
    assert (status, entry["state"]) == (503, "red"), entry
    assert entry["reason"].startswith(f"stack-gateway: the relay on 127.0.0.1:{gw.relay} "), entry


SIX_FAILURES = {
    "child down": dict(run="exit 3"),
    "child unsettled": dict(BP_GATEWAY_SETTLE="30"),
    "service check red": dict(check="echo 'svc: database refused the login'; exit 1"),
    "relay target wrong": dict(target="free"),
    "another service's marker": dict(behaviour={"plain": True}),
    "probe malformed": dict(probe="path health\nstatus 200\ncontains taxonomy_loaded\n"),
}


@pytest.mark.parametrize("mode", list(SIX_FAILURES))
def test_no_surface_is_green_in_any_failure_mode(start_gateway, tmp_path, router, mode):
    """Six ways a container can be broken; in each, all four surfaces are not green, and
    stay so over a few seconds (a child in backoff restarts in between)."""
    case = dict(SIX_FAILURES[mode])
    _, behaviour = router
    behaviour.update(case.pop("behaviour", {}))
    if case.get("target") == "free":
        case["target"] = free_port()
    gw, env = surface_gateway(start_gateway, tmp_path, router, **case)
    if mode == "child down":
        # The premise, made a condition (step A review 5, D): the child is down once the
        # gateway has seen its first run end. Before that, run 1 is running and, with the
        # fixture's settle time of 0 s, rightly counts healthy; a sample taken then under
        # load (sh not yet exited after a whole verdict) read green on two surfaces.
        # Every later run comes after a run under STABLE_RUN_S, so it must run 60 s first.
        wait_until(lambda: "svc exited with code 3; restart 1 in " in gw.stderr(), timeout_s=30)
    for _ in range(3):
        seen = surfaces(gw, env)
        assert [s for s, (green, _) in seen.items() if green] == [], (mode, seen)
        time.sleep(0.4)


def test_one_verdict_run_answers_every_surface(start_gateway, tmp_path, router):
    """One implementation: concurrent requests to /healthz, /healthz/child and
    /healthz/services share one run of the service's check (and of the relay probe), and
    Docker's health check asks /healthz instead of running the check itself."""
    port, _ = router
    runs = tmp_path / "runs"
    gw, env = surface_gateway(start_gateway, tmp_path, router,
                              check=f"echo run >> {runs}; sleep 1; {direct_check(port)}")
    results: list[tuple[str, int]] = []
    threads = [threading.Thread(target=lambda p=p: results.append((p, get(gw.health, p)[0])))
               for p in ("/healthz", "/healthz/child", "/healthz/services") * 2]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=20)
    assert sorted(s for _, s in results) == [200] * 6, results
    assert runs.read_text().split() == ["run"], "the surfaces ran the check more than once"
    assert docker_health(gw, env)[0] == 0
    code = [line for line in HEALTHCHECK.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    assert not [line for line in code if "data/check" in line], \
        "Docker's check runs the service check itself instead of asking the gateway"
    assert not [line for line in SELF_CHECK.read_text().splitlines() if "def read_probe" in line], \
        "the self-check still parses the relay probe itself"


# --- Task 2.11: out of memory, from the container's own memory.events ---------------------
#
# The gateway reads its container's cgroup v2 memory.events (oom_kill, oom_group_kill), the
# file /proc/self/cgroup names under /sys/fs/cgroup. Both paths are constants, one line each,
# and no environment variable can point the shipped gateway at another file. These tests reach
# a fake cgroup through a copy of the script whose two lines name it (Task 2.1's pattern, step
# A review 5); the image never ships such a copy. The fake counter is raised the way the
# kernel raises it, by the process about to be killed (or by another one), with real processes
# and real signals.

SHIPPED_PROC_CGROUP = 'PROC_SELF_CGROUP = "/proc/self/cgroup"\n'
SHIPPED_CGROUP_MOUNT = 'CGROUP_MOUNT = "/sys/fs/cgroup"\n'
EVENTS = "low 0\nhigh 0\nmax 4\noom 0\noom_kill {kill}\noom_group_kill 0\n"
ISO = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
GATEWAY_VARIABLES = ["BP_GATEWAY_ALLOW", "BP_GATEWAY_FORWARD", "BP_GATEWAY_HEALTH",
                     "BP_GATEWAY_LISTEN", "BP_GATEWAY_SETTLE", "BP_GATEWAY_STABLE_RUN",
                     "BP_GATEWAY_STOP_GRACE", "BP_SERVICE", "BP_SERVICES_DIR"]
BUMP = """\
import os, sys
path = sys.argv[1]
rows = [line.split() for line in open(path).read().splitlines()]
rows = [[k, str(int(v) + 1) if k in ("oom", "oom_kill") else v] for k, v in rows]
with open(path + ".tmp", "w") as f:
    f.write("".join(f"{k} {v}\\n" for k, v in rows))
os.replace(path + ".tmp", path)
"""


class FakeCgroup:
    """A container's cgroup as the gateway sees it: /proc/self/cgroup and the cgroup2 mount
    with memory.events. ``bump`` is a shell command that adds one OOM kill, as the kernel
    does when it kills a process of the cgroup."""

    def __init__(self, root: Path, proc: str | None = "0::/\n",
                 events: str | None = EVENTS.format(kill=0)):
        self.proc = root / "proc-self-cgroup"
        self.mount = root / "sys-fs-cgroup"
        self.events = self.mount / "memory.events"
        self.mount.mkdir(parents=True)
        if proc is not None:
            self.proc.write_text(proc)
        if events is not None:
            self.write(events)
        script = root / "bump.py"
        script.write_text(BUMP)
        self.bump = f"{sys.executable} -I {script} {self.events}"

    def write(self, text: str) -> None:
        """Replace memory.events at once, so the gateway never reads half a file."""
        tmp = self.events.with_name(".memory.events.tmp")
        tmp.write_text(text)
        os.replace(tmp, self.events)

    def raise_count(self) -> None:
        subprocess.run(self.bump, shell=True, check=True, timeout=30)


def gateway_reading(tmp_path: Path, cg: FakeCgroup) -> Path:
    """A test copy of the shipped gateway whose two cgroup paths are the fake's."""
    text = GATEWAY.read_text()
    assert text.count(SHIPPED_PROC_CGROUP) == 1, "the gateway's /proc/self/cgroup line moved"
    assert text.count(SHIPPED_CGROUP_MOUNT) == 1, "the gateway's cgroup mount line moved"
    text = text.replace(SHIPPED_PROC_CGROUP, f"PROC_SELF_CGROUP = {str(cg.proc)!r}\n")
    text = text.replace(SHIPPED_CGROUP_MOUNT, f"CGROUP_MOUNT = {str(cg.mount)!r}\n")
    dest = tmp_path / "stack-gateway-test-copy"
    dest.write_text(text)
    dest.chmod(0o755)
    return dest


def oom_gateway(start_gateway, tmp_path, router, cg: FakeCgroup, **kwargs):
    """surface_gateway (all four surfaces) on the test copy that reads ``cg``."""
    return surface_gateway(start_gateway, tmp_path, router,
                           script=gateway_reading(tmp_path, cg), **kwargs)


def test_the_oom_counter_paths_are_fixed_constants():
    """No environment variable can point the shipped gateway at another memory.events: the
    two paths are one constant line each, amain builds the watch without arguments, and the
    gateway reads only its documented variables, none of which names a file of the cgroup."""
    text = GATEWAY.read_text()
    assert text.count(SHIPPED_PROC_CGROUP) == 1 and text.count(SHIPPED_CGROUP_MOUNT) == 1
    assert sorted(set(re.findall(r"env\.get\(\s*\"([A-Z0-9_]+)\"", text))) == GATEWAY_VARIABLES
    assert text.count("os.environ") == 1 and "env = os.environ" in text
    assert "getenv" not in text and "environ[" not in text
    assert re.search(r"^    watch = OomWatch\(\)$", text, re.M), "amain must use the constants"
    assert len(re.findall(r"\bOomWatch\(", text)) == 1


def test_the_shipped_gateway_ignores_variables_that_name_a_cgroup(start_gateway, tmp_path):
    """Behaviour, not only text: variables that look like a way to move the counter do not.
    The shipped gateway reads the real /proc/self/cgroup (none on macOS: "unknown"; on Linux
    the runner's own cgroup), never the fake one these variables name."""
    cg = FakeCgroup(tmp_path / "cg", events=EVENTS.format(kill=987654))
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600")
    names = {"BP_PROC_SELF_CGROUP": str(cg.proc), "BP_CGROUP_MOUNT": str(cg.mount),
             "PROC_SELF_CGROUP": str(cg.proc), "CGROUP_MOUNT": str(cg.mount),
             "BP_MEMORY_EVENTS": str(cg.events), "BP_GATEWAY_MEMORY_EVENTS": str(cg.events)}
    gw = start_gateway("svc", services, **names)
    oom = services_report(gw)[1]["services"][0]["oom"]
    assert oom["counter"] != str(cg.events) and oom["before_start"] != 987654, oom
    assert oom["counter"] is None or oom["counter"].startswith("/sys/fs/cgroup/"), oom
    if not sys.platform.startswith("linux"):
        assert oom["unknown"] == "cannot read /proc/self/cgroup: FileNotFoundError", oom


@pytest.mark.parametrize("proc, files, want, why", [
    ("0::/\n", ["memory.events"], "memory.events", None),
    ("0::/docker/abc\n", ["docker/abc/memory.events", "memory.events"],
     "docker/abc/memory.events", None),
    # A private cgroup namespace's mount shows the container's own cgroup as its root.
    ("0::/docker/abc\n", ["memory.events"], "memory.events", None),
    ("0::/\n", [], "memory.events", None),  # named; the read then says it is not there
    ("12:memory:/docker/abc\n1:name=systemd:/docker/abc\n", ["memory.events"], None,
     "cgroup v1: the memory controller has no memory.events"),
    ("12:memory:/x\n0::/x\n", ["memory.events"], None,
     "cgroup v1: the memory controller has no memory.events"),
    ("1:name=systemd:/x\n", [], None, "{proc} names no cgroup v2 hierarchy"),
    ("", [], None, "{proc} names no cgroup v2 hierarchy"),
    ("0::/../../etc\n", [], None, "{proc} names an unusable cgroup path"),
    ("0::relative\n", [], None, "{proc} names an unusable cgroup path"),
    (None, [], None, "cannot read {proc}: FileNotFoundError"),
])
def test_the_counter_s_file_comes_from_proc_self_cgroup(tmp_path, proc, files, want, why):
    gw_mod = load_gateway()
    proc_file, mount = tmp_path / "cgroup", tmp_path / "mount"
    if proc is not None:
        proc_file.write_text(proc)
    for name in files:
        (mount / name).parent.mkdir(parents=True, exist_ok=True)
        (mount / name).write_text(EVENTS.format(kill=0))
    got = gw_mod.memory_events_file(proc_file, mount)
    assert got == ((mount / want) if want else None,
                   why.format(proc=proc_file) if why else None)


@pytest.mark.parametrize("text, want", [
    (EVENTS.format(kill=3), (3, 0)),
    ("oom_kill 2\noom_group_kill 1\n", (2, 1)),
    ("low 0\noom_kill 7\n", (7, 0)),  # kernels before 5.17 have no oom_group_kill
    ("oom 3\n", "no oom_kill line"),
    ("oom_kill many\n", "oom_kill is not a count"),
    ("oom_kill -1\n", "oom_kill is not a count"),
    ("oom_kill 1\noom_kill 2\n", "oom_kill given twice"),
    ("oom_kill 1\noom_group_kill x\n", "oom_group_kill is not a count"),
    ("", "no oom_kill line"),
])
def test_memory_events_parsing(text, want):
    gw_mod = load_gateway()
    if isinstance(want, tuple):
        assert gw_mod.parse_memory_events(text) == want
    else:
        with pytest.raises(ValueError, match=f"^{want}$"):
            gw_mod.parse_memory_events(text)


@pytest.mark.parametrize("end, plain", [("kill -9 $$", "killed by signal 9 (SIGKILL)"),
                                        ("exit 137", "exited with code 137")])
def test_an_oom_killed_child_is_out_of_memory_on_every_surface(start_gateway, tmp_path, router,
                                                               end, plain):
    """Review Focus 4: the child dies by SIGKILL (or a shell's 137) while the container's
    oom_kill rose in its run. Every surface says "out of memory", none is green, and the
    gateway keeps answering while the child crash-loops."""
    cg = FakeCgroup(tmp_path / "cg")
    gw, env = oom_gateway(start_gateway, tmp_path, router, cg, run=f"{cg.bump}; {end}")
    wait_until(lambda: f"svc out of memory ({plain}); restart 1 in 1 s" in gw.stderr(),
               timeout_s=30)

    def red():
        status, report = services_report(gw)
        entry = report["services"][0]
        return (status, entry) if entry["state"] == "red" else None

    status, entry = wait_until(red, timeout_s=30)
    assert status == 503
    assert entry["last_exit"] == f"out of memory ({plain})", entry
    assert re.fullmatch(
        rf"svc: not running: out of memory \({re.escape(plain)}\); restarted \d+ times?; next "
        rf"start in \d+ s; note: out of memory \d+ times? since the gateway started, \d+ of "
        rf"them the service; last {ISO}",
        entry["reason"]), entry
    oom = entry["oom"]
    assert oom["counter"] == str(cg.events) and oom["unknown"] is None, oom
    assert oom["before_start"] == 0 and oom["kills"] >= 1, oom
    assert 1 <= oom["service_kills"] <= oom["kills"], oom
    assert re.fullmatch(ISO, oom["last_at"]), oom
    for _ in range(3):
        seen = surfaces(gw, env)
        assert [s for s, (green, _) in seen.items() if green] == [], seen
        assert all("out of memory" in text for _, text in seen.values()), seen
        time.sleep(0.3)
    assert gw.proc.poll() is None


def test_a_sigkill_without_a_rise_is_a_plain_kill(start_gateway, tmp_path, router):
    """The counter did not rise: SIGKILL from someone else, not the kernel's OOM killer."""
    cg = FakeCgroup(tmp_path / "cg")
    gw, env = oom_gateway(start_gateway, tmp_path, router, cg, run="kill -9 $$")
    wait_until(lambda: "svc killed by signal 9 (SIGKILL); restart 1 in 1 s" in gw.stderr(),
               timeout_s=30)
    seen = surfaces(gw, env)
    assert [s for s, (green, _) in seen.items() if green] == [], seen
    assert not [s for s, (_, text) in seen.items() if "out of memory" in text], seen
    entry = services_report(gw)[1]["services"][0]
    assert entry["last_exit"] == "killed by signal 9 (SIGKILL)", entry
    assert entry["oom"] == {"counter": str(cg.events), "unknown": None, "kills": 0,
                            "before_start": 0, "service_kills": 0, "last_at": None}, entry


def test_a_rise_while_the_child_runs_is_a_note_only(start_gateway, tmp_path, router):
    """A grandchild is OOM-killed and the child survives: the surfaces stay green (the
    service's check decides), each with the note, so the kill is not hidden."""
    cg = FakeCgroup(tmp_path / "cg")
    flag = tmp_path / "go"
    # The grandchild waits for the test's go, raises the counter and kills itself (SIGKILL),
    # as the kernel's OOM killer would; the child (exec sleep) runs on.
    grandchild = (f"sh -c 'while [ ! -e {flag} ]; do sleep 0.05; done; {cg.bump}; kill -9 $$' & "
                  "exec sleep 600")
    gw, env = oom_gateway(start_gateway, tmp_path, router, cg, run=grandchild)
    seen = surfaces(gw, env)
    assert all(green for green, _ in seen.values()), seen
    assert not [s for s, (_, text) in seen.items() if "out of memory" in text], seen
    flag.touch()
    wait_until(lambda: "note: out of memory" in services_report(gw)[1]["services"][0]["reason"],
               timeout_s=10)
    seen = surfaces(gw, env)
    assert all(green for green, _ in seen.values()), seen
    note = (r"note: out of memory 1 time since the gateway started, 0 of them the service; "
            rf"last {ISO}")
    for surface in ("/healthz", "/healthz/child", "/healthz/services"):
        assert re.search(rf"; {note}$", seen[surface][1]), (surface, seen[surface])
    docker = seen["docker"][1]
    assert re.search(note, docker) or docker.startswith("healthcheck: ok"), seen
    entry = services_report(gw)[1]["services"][0]
    assert (entry["state"], entry["restarts"], entry["last_exit"]) == ("green", 0, None), entry
    assert (entry["oom"]["kills"], entry["oom"]["service_kills"]) == (1, 0), entry
    assert "out of memory: the container's oom_kill rose to 1 (1 since the gateway started)" \
        in gw.stderr(), gw.stderr()


def test_the_last_oom_stays_as_a_note_after_a_restart_that_holds(start_gateway, tmp_path):
    """After the OOM-killed run, a run that holds is green again by step A's settle rules,
    and every surface still carries the count and the time until the gateway restarts."""
    cg = FakeCgroup(tmp_path / "cg")
    port = free_port()
    services = tmp_path / "services"
    runs = tmp_path / "runs"
    write_service(services, "svc", f'echo run >> {runs}; [ "$(wc -l < {runs})" -gt 1 ] || '
                                   f'{{ {cg.bump}; kill -9 $$; }}; {serving(tmp_path, port)}',
                  check="echo 'svc: ok: fine'", probe=True)
    gw = start_gateway("svc", services, target=port, BP_GATEWAY_STABLE_RUN="1",
                       script=gateway_reading(tmp_path, cg))
    # No request before the first run's exit is classified: with BP_GATEWAY_SETTLE=0 a
    # request runs the check at once, and a check that starts before the fake's bump and
    # ends before its `kill -9` claims the rise, as the gateway must for any rise seen while
    # a check ran (Task 2.11 review 1). The fake leaves that gap (the bump's Python exits,
    # then the shell kills itself); the kernel raises oom_kill in the call that sends the
    # SIGKILL. The Linux runner lost this race on 2026-11-18.
    wait_until(lambda: "; restart 1 in " in gw.stderr(), timeout_s=20)

    def green():
        status, report = services_report(gw)
        entry = report["services"][0]
        return (status, entry) if entry["state"] == "green" and entry["restarts"] else None

    status, entry = wait_until(green, timeout_s=20)
    note = (r"note: out of memory 1 time since the gateway started, 1 of them the service; "
            rf"last {ISO}")
    assert status == 200
    assert (entry["restarts"], entry["last_exit"]) == (
        1, "out of memory (killed by signal 9 (SIGKILL))"), entry
    assert re.fullmatch(rf"svc: ok: fine; {note}", entry["reason"]), entry
    assert (entry["oom"]["kills"], entry["oom"]["service_kills"]) == (1, 1), entry
    status, body = get(gw.health, "/healthz")
    assert status == 200 and re.search(rf"; {note}\n$", body), body
    status, body = get(gw.health, "/healthz/child")
    assert status == 200 and re.fullmatch(rf"stack-gateway: child ok: svc up \d+ s \(run 2\); "
                                          rf"{note}\n", body), body


def test_a_check_killed_out_of_memory_is_not_the_service_s(start_gateway, tmp_path, router):
    """The counter rose because the gateway's own check was OOM-killed: the check is red
    with that reason, and a later SIGKILL of the service in the same run is a plain kill."""
    cg = FakeCgroup(tmp_path / "cg")
    gw, env = oom_gateway(start_gateway, tmp_path, router, cg,
                          check=f"{cg.bump}; kill -9 $$")
    status, report = services_report(gw)
    entry = report["services"][0]
    assert (status, entry["state"]) == (503, "red"), entry
    assert entry["reason"].startswith("svc: its check was killed by signal 9 (SIGKILL): out of "
                                      "memory; note: out of memory 1 time since"), entry
    pid = int(re.search(r"started svc \(pid (\d+)\)", gw.stderr()).group(1))
    os.kill(pid, signal.SIGKILL)
    wait_until(lambda: "svc killed by signal 9 (SIGKILL); restart 1 in 1 s" in gw.stderr(),
               timeout_s=30)
    entry = services_report(gw)[1]["services"][0]
    assert entry["last_exit"] == "killed by signal 9 (SIGKILL)", entry
    assert entry["oom"]["service_kills"] == 0 and entry["oom"]["kills"] >= 1, entry


@pytest.mark.parametrize("case", ["no memory.events", "malformed", "no oom_kill line",
                                  "cgroup v1", "no /proc/self/cgroup", "goes bad later"])
def test_an_unknown_counter_is_reported_never_a_crash(start_gateway, tmp_path, router, case):
    """Missing, malformed or cgroup v1: the gateway runs on, says the counter is unknown and
    why, and never calls a kill "out of memory" it cannot see."""
    root = tmp_path / "cg"
    events = root / "sys-fs-cgroup" / "memory.events"
    proc = root / "proc-self-cgroup"
    kwargs, why = {
        "no memory.events": (dict(events=None), f"cannot read {events}: FileNotFoundError"),
        "malformed": (dict(events="oom_kill many\n"), f"{events}: oom_kill is not a count"),
        "no oom_kill line": (dict(events="oom 3\n"), f"{events}: no oom_kill line"),
        "cgroup v1": (dict(proc="12:memory:/docker/x\n1:name=systemd:/docker/x\n"),
                      "cgroup v1: the memory controller has no memory.events"),
        "no /proc/self/cgroup": (dict(proc=None), f"cannot read {proc}: FileNotFoundError"),
        "goes bad later": ({}, f"{events}: oom_kill is not a count"),
    }[case]
    cg = FakeCgroup(root, **kwargs)
    flag = tmp_path / "go"
    run = f"while [ ! -e {flag} ]; do sleep 0.05; done; kill -9 $$"
    gw, _ = oom_gateway(start_gateway, tmp_path, router, cg, run=run)
    if case == "goes bad later":
        assert "out-of-memory counter: " + str(cg.events) + " (oom_kill 0)" in gw.stderr()
        cg.write("oom_kill many\n")
        time.sleep(1.5)  # the gateway polls once a second
    else:
        assert f"out-of-memory counter: unknown: {why}" in gw.stderr(), gw.stderr()
    flag.touch()
    wait_until(lambda: "; restart 1 in 1 s" in gw.stderr(), timeout_s=30)
    entry = services_report(gw)[1]["services"][0]
    # The last exit is step A's plain text; the oom block says the counter is unknown, and why.
    assert entry["last_exit"] == "killed by signal 9 (SIGKILL)", entry
    assert entry["oom"]["unknown"] == why, entry
    assert entry["oom"]["service_kills"] == 0, entry
    assert "out of memory" not in entry["reason"], entry
    assert gw.proc.poll() is None


def once(tmp_path: Path, then: str) -> str:
    """A check that does ``then`` on its first run only, and passes on every later one."""
    mark = tmp_path / "check-ran"
    return f'if [ ! -e {mark} ]; then : > {mark}; {then}; fi; echo "svc: ok: fine"'


def plain_kill_of_the_service(gw) -> dict:
    """SIGKILL the service from outside (no OOM) and return its entry once it restarted."""
    pid = int(re.search(r"started svc \(pid (\d+)\)", gw.stderr()).group(1))
    os.kill(pid, signal.SIGKILL)
    wait_until(lambda: "svc killed by signal 9 (SIGKILL); restart 1 in 1 s" in gw.stderr()
               or "svc out of memory (killed by signal 9 (SIGKILL))" in gw.stderr(), timeout_s=30)
    return services_report(gw)[1]["services"][0]


def test_a_check_that_takes_several_oom_kills_claims_them_all(start_gateway, tmp_path, router):
    """Task 2.11 review 1, finding 2: a check whose process tree is OOM-killed twice claims
    both kills, so a later plain SIGKILL of the service in the same run is not "out of
    memory"."""
    cg = FakeCgroup(tmp_path / "cg")
    gw, _ = oom_gateway(start_gateway, tmp_path, router, cg,
                        check=once(tmp_path, f"{cg.bump}; {cg.bump}; kill -9 $$"))
    status, report = services_report(gw)
    entry = report["services"][0]
    assert entry["reason"].startswith("svc: its check was killed by signal 9 (SIGKILL): out of "
                                      "memory; note: out of memory 2 times since"), entry
    entry = plain_kill_of_the_service(gw)
    assert entry["last_exit"] == "killed by signal 9 (SIGKILL)", entry
    assert (entry["oom"]["kills"], entry["oom"]["service_kills"]) == (2, 0), entry


@pytest.mark.parametrize("case", ["unknown during the check", "went down during the check"])
def test_a_check_interval_the_counter_cannot_measure_attributes_nothing(start_gateway, tmp_path,
                                                                        router, case):
    """Finding 2, the conservative side: while a check ran, the counter rose and then was
    unreadable (or went down, a reset), so the check's share cannot be told. No kill of the
    service run that spans that check is then attributed to memory, even after the counter
    reads again with the rise."""
    start = 0 if case == "unknown during the check" else 2
    cg = FakeCgroup(tmp_path / "cg", events=EVENTS.format(kill=start))
    tmp = cg.events.with_name(".check.tmp")
    bad = "oom_kill many" if case == "unknown during the check" else f"oom_kill {start - 1}"
    spoil = f"{cg.bump}; printf '{bad}\\n' > {tmp}; mv {tmp} {cg.events}; sleep 1.2"
    gw, _ = oom_gateway(start_gateway, tmp_path, router, cg, check=once(tmp_path, spoil))
    services_report(gw)
    assert "out-of-memory counter: unknown: " in gw.stderr(), gw.stderr()
    cg.write(EVENTS.format(kill=start + 1))  # readable again, holding the check's rise
    wait_until(lambda: "readable again" in gw.stderr(), timeout_s=10)
    entry = plain_kill_of_the_service(gw)
    assert entry["last_exit"] == "killed by signal 9 (SIGKILL)", entry
    assert entry["oom"]["service_kills"] == 0, entry


COUNTER_READ_CAP = 64 * 1024


@pytest.mark.parametrize("target", ["memory.events", "proc-self-cgroup"])
@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory", "oversized", "unreadable"])
def test_an_unusable_cgroup_file_is_an_unknown_counter(start_gateway, tmp_path, router, target,
                                                       kind):
    """Task 2.11 review 1, finding 1: the two cgroup inputs are opened without following a
    link and without blocking, must be regular files, and are read up to 64 KiB. A link
    (even to a forged memory.events whose count rises), a FIFO (which would block the
    gateway's start), a directory, a file over the cap or an unreadable one is an unknown
    counter: the gateway starts and keeps serving, says why, and calls no kill "out of
    memory". The gateway's start is bounded by the start_gateway fixture (15 s)."""
    if kind == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads a file of mode 000")
    root = tmp_path / "cg"
    cg = FakeCgroup(root)
    path = cg.events if target == "memory.events" else cg.proc
    good = EVENTS.format(kill=0) if target == "memory.events" else "0::/\n"
    forged = root / "forged"
    forged.write_text(good)
    bump_forged = f"{sys.executable} -I {root / 'bump.py'} {forged}; "
    path.unlink()
    if kind == "symlink":
        path.symlink_to(forged)
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "directory":
        path.mkdir()
    elif kind == "oversized":
        filler = "x 0\n" if target == "memory.events" else "1:name=x:/\n"
        path.write_text(good + filler * (COUNTER_READ_CAP // len(filler) + 1))
        assert path.stat().st_size > COUNTER_READ_CAP
    else:
        path.write_text(good)
        path.chmod(0)
    why = {"symlink": f"{path}: a symbolic link, not read",
           "fifo": f"{path}: not a regular file",
           "directory": f"{path}: not a regular file",
           "oversized": f"{path}: larger than {COUNTER_READ_CAP} bytes",
           "unreadable": f"cannot read {path}: PermissionError"}[kind]
    flag = tmp_path / "go"
    # The run raises the forged counter (what a link could fake) and is killed by SIGKILL.
    run = f"while [ ! -e {flag} ]; do sleep 0.05; done; {bump_forged}kill -9 $$"
    gw, _ = oom_gateway(start_gateway, tmp_path, router, cg, run=run)
    assert f"out-of-memory counter: unknown: {why}" in gw.stderr(), gw.stderr()
    flag.touch()
    wait_until(lambda: "; restart 1 in 1 s" in gw.stderr(), timeout_s=30)
    for _ in range(2):
        entry = services_report(gw)[1]["services"][0]
        assert entry["last_exit"] == "killed by signal 9 (SIGKILL)", entry
        assert entry["oom"]["unknown"] == why, entry
        assert (entry["oom"]["kills"], entry["oom"]["service_kills"]) == (None, 0), entry
        assert "out of memory" not in entry["reason"], entry
    assert gw.proc.poll() is None


def test_the_counter_reader_reads_size_zero_pseudo_files(tmp_path):
    """cgroup and proc pseudo-files are regular files that report size 0: the reader reads
    to the end of the file, never by its size."""
    gw_mod = load_gateway()
    small = tmp_path / "events"
    small.write_text("oom_kill 3\n")
    assert gw_mod.read_counter_file(small) == "oom_kill 3\n"
    assert gw_mod.COUNTER_READ_CAP == COUNTER_READ_CAP
    exact = tmp_path / "exact"
    exact.write_text("x" * COUNTER_READ_CAP)
    assert len(gw_mod.read_counter_file(exact)) == COUNTER_READ_CAP
    if sys.platform.startswith("linux"):
        assert os.stat("/proc/self/cgroup").st_size == 0
        assert gw_mod.read_counter_file(Path("/proc/self/cgroup")).strip()


def test_the_child_s_oom_score_is_raised_above_the_gateway_s():
    """The gateway must outlive an OOM to report it: its child (and what the child starts)
    gets oom_score_adj 1000 above the gateway's own, never past the kernel's 1000. The
    kernel ranks a process by its memory plus adj * (the limit's pages // 1000), so a child
    at 1000 outranks a gateway at 0 at any size the gateway can have below the limit rounded
    down to a thousand pages (test_the_gateway_is_never_the_kernel_s_choice_...).
    With 500 a child smaller than the gateway less half the limit lost to it (train 2c run 1,
    2026-11-20: Docker restarted event-router's container once at 48m)."""
    gw_mod = load_gateway()
    assert gw_mod.CHILD_OOM_SCORE_BONUS == 1000
    assert [gw_mod.child_oom_score_adj(own) for own in (0, 300, 600, -1000, -200)] == [
        1000, 1000, 1000, 0, 800]


def oom_badness(rss_pages: int, adj: int, total_pages: int) -> int:
    """The kernel's choice under a memory limit (mm/oom_kill.c, oom_badness): rss, swap and
    page tables (here all in rss_pages), plus `adj *= totalpages / 1000` (integer division
    first). The process with the most is killed."""
    return rss_pages + adj * (total_pages // 1000)


def test_the_gateway_is_never_the_kernel_s_choice_over_what_it_starts():
    """test_oom's 48m limit (12288 pages, swap limited to the same value) and others: for a
    gateway at the container's base score (0, compose sets none; or lower) and of any size
    up to the limit less 4 MB, however small the child or a check is (a run's sh just after
    exec), the kernel scores it higher than the gateway. With the old bonus of 500 a 1 MB
    child against the measured 27 MB gateway scored 256 + 500 * 12 = 6256 pages against
    6912, so the gateway was the kernel's choice (train 2c run 1, RestartCount 1); this
    test fails on that value."""
    gw_mod = load_gateway()
    mb = 256  # pages
    for limit_mb in (48, 64, 256, 4096):
        total = limit_mb * mb
        for own in (0, -500):
            for gateway_mb in (1, 27, limit_mb // 2, limit_mb - 4):
                for child_pages in (0, 1, mb, 3 * mb):
                    child = oom_badness(child_pages, gw_mod.child_oom_score_adj(own), total)
                    gateway = oom_badness(gateway_mb * mb, own, total)
                    assert child > gateway, (limit_mb, own, gateway_mb, child_pages,
                                             child, gateway)
            # Never a lowering: below the kernel's floor one needs CAP_SYS_RESOURCE (no
            # container here has it), and above it one would really lower the score.
            assert gw_mod.child_oom_score_adj(own) >= own


def test_only_a_file_the_kernel_can_exec_is_started_through_the_wrapper(tmp_path):
    """execs_directly: an ELF binary, or "#!" and an absolute executable interpreter. A file
    with no "#!", a missing interpreter, a directory or a file that is not executable is
    started as before (scored_argv gives the path alone), so its exec fails as an OSError
    the way it did and the wrapper's sh never runs it as a script instead."""
    gw_mod = load_gateway()

    def make(name: str, data: bytes, mode: int = 0o755) -> Path:
        f = tmp_path / name
        f.write_bytes(data)
        f.chmod(mode)
        return f

    assert gw_mod.execs_directly(make("script", b"#!/bin/sh\nexit 0\n"))
    assert gw_mod.execs_directly(make("spaced", b"#! /bin/sh -e\nexit 0\n"))
    assert gw_mod.execs_directly(make("nul", b"#!/bin/sh\0x\n"))  # the name ends at NUL
    assert gw_mod.execs_directly(make("tabbed", b"#!/bin/sh\t-e\nexit 0\n"))
    assert gw_mod.execs_directly(make("lead-tab", b"#!\t/bin/sh\nexit 0\n"))
    assert gw_mod.execs_directly(make("elf", b"\x7fELF\x02\x01\x01"))  # the header alone
    if sys.platform.startswith("linux"):
        assert gw_mod.execs_directly(Path(sys.executable).resolve())  # a real ELF program
    for f in (make("bare", b"echo 'svc: ok'\n"), make("gone", b"#!/nonexistent/sh\n"),
              make("relative", b"#!sh\n"), make("empty", b""),
              make("crlf", b"#!/bin/sh\r\necho 'svc: ok'\r\n"),
              make("plain", b"#!/bin/sh\n", 0o644)):
        assert not gw_mod.execs_directly(f), f.name
        assert gw_mod.scored_argv(f) == [str(f)], f.name
    (tmp_path / "dir").mkdir()
    assert not gw_mod.execs_directly(tmp_path / "dir")


def test_an_interpreter_name_that_fills_the_kernel_s_buffer_is_refused(tmp_path):
    """binfmt_script reads 256 bytes, zero-padded past a short file's end. With no newline in
    them it needs a space, a tab or a NUL after the name's start, the last byte included
    (next_terminator's loop is first <= last), or it takes the name as truncated: ENOEXEC.
    So a file of 256 bytes or more whose "#!" name runs to byte 255 is refused, though the
    interpreter it names exists; one byte shorter, or with a space at byte 255, it execs."""
    gw_mod = load_gateway()

    def interpreter(length: int, tag: str) -> bytes:
        # An existing executable whose absolute path is exactly `length` bytes long, built
        # from components of at most 99 bytes so that it never depends on tmp_path's length.
        d = tmp_path / tag
        d.mkdir()
        rest = length - len(os.fsencode(d)) - 1
        assert rest >= 1, f"tmp_path is {len(str(tmp_path))} bytes: no {length}-byte path fits"
        parts = []
        while rest > 100:
            parts.append("x" * 99)
            rest -= 100
        parts.append("x" * rest)
        p = d.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"#!/bin/sh\nexit 0\n")
        p.chmod(0o755)
        assert len(os.fsencode(p)) == length
        return os.fsencode(p)

    def script(name: str, data: bytes) -> Path:
        f = tmp_path / name
        f.write_bytes(data)
        f.chmod(0o755)
        return f

    i254, i253 = interpreter(254, "a"), interpreter(253, "b")
    full = script("full", b"#!" + i254)  # 256 bytes, the name to byte 255
    longer = script("longer", b"#!" + i254 + b"rest of the file")
    short = script("short", b"#!" + i253)  # 255 bytes: byte 255 is padding
    spaced = script("spaced", b"#!" + i253 + b" ")  # a space at byte 255
    newline = script("newline", b"#!" + i253 + b"\n")  # a newline at byte 255
    assert len(full.read_bytes()) == 256 and len(short.read_bytes()) == 255
    assert len(newline.read_bytes()) == 256
    for f in (full, longer):
        assert not gw_mod.execs_directly(f), f.name
        if sys.platform.startswith("linux"):  # elsewhere scored_argv never wraps anything
            assert gw_mod.scored_argv(f) == [str(f)], f.name
    for f in (short, spaced, newline):
        assert gw_mod.execs_directly(f), f.name


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="oom_score_adj is Linux's")
def test_a_check_with_no_interpreter_line_is_still_refused(start_gateway, tmp_path):
    """An executable data/check that is not a program the kernel can exec (no "#!") still
    fails to start, red, as before the wrapper: it is never run by the wrapper's sh as a
    script that could pass."""
    services = tmp_path / "services"
    d = write_service(services, "svc", "exec sleep 600", check="echo 'svc: ok'")
    (d / "data" / "check").write_text("echo 'svc: ok'\n")
    gw = start_gateway("svc", services)

    def red():
        status, report = services_report(gw)
        entry = report["services"][0]
        return entry if "cannot run" in entry["reason"] else None

    entry = wait_until(red, timeout_s=30)
    assert entry["state"] == "red" and entry["reason"].endswith(": OSError"), entry


def test_the_child_s_score_is_set_before_its_run_starts(tmp_path):
    """The score is written by the child itself, before it execs the service's run, so the
    service never runs (or forks) at the gateway's score: a write from the gateway after
    the start left a window, longer under load, in which a growing service at the
    gateway's score could make the kernel take the gateway. Off Linux the write fails
    quietly and the run still starts."""
    gw_mod = load_gateway()
    run = tmp_path / "run"
    run.write_text("#!/bin/sh\necho \"ran $1\"\n"
                   "cat /proc/self/oom_score_adj 2>/dev/null || echo no-proc\n")
    run.chmod(0o755)
    own = gw_mod.own_oom_score_adj()
    # A raise from wherever the test runs (a lower value could be refused or, above the
    # kernel's floor, really lower it).
    adj = 777 if own is None else gw_mod.child_oom_score_adj(own)
    argv = gw_mod.child_argv(run, adj)
    assert argv[0] == "/bin/sh" and argv[-2:] == [str(run), str(adj)], argv
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and proc.stderr == "", proc
    first, second = proc.stdout.splitlines()
    assert first == "ran ", proc.stdout  # the run gets no argument of the wrapper's
    if sys.platform.startswith("linux"):
        assert int(second) == adj >= own, proc.stdout  # raising needs no capability
    else:
        assert second == "no-proc", proc.stdout


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="oom_score_adj is Linux's")
def test_the_child_runs_with_the_raised_oom_score(start_gateway, tmp_path):
    services = tmp_path / "services"
    seen = tmp_path / "adj"
    # The service's very first instruction already runs at the raised score: the child set
    # it before it exec'd the run (no wait for the gateway's own write).
    write_service(services, "svc", f"cat /proc/self/oom_score_adj > {seen}; "
                                   "exec sleep 600")
    start_gateway("svc", services)
    own = int(Path("/proc/self/oom_score_adj").read_text())
    wait_until(lambda: seen.exists() and seen.read_text().strip())
    assert int(seen.read_text()) == min(1000, own + 1000)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="oom_score_adj is Linux's")
def test_a_check_runs_with_the_raised_oom_score(start_gateway, tmp_path):
    """The service's data/check, which the gateway runs beside itself, is started like the
    child (child_argv): at the raised score from its first instruction."""
    services = tmp_path / "services"
    seen = tmp_path / "check-adj"
    write_service(services, "svc", "exec sleep 600",
                  check=f"cat /proc/self/oom_score_adj >> {seen}; echo 'svc: ok'")
    gw = start_gateway("svc", services)
    own = int(Path("/proc/self/oom_score_adj").read_text())

    def checked():
        services_report(gw)  # a report runs the check
        return seen.exists() and seen.read_text().strip()

    wait_until(checked, timeout_s=30)
    assert {int(v) for v in seen.read_text().split()} == {min(1000, own + 1000)}
