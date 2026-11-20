"""No text a peer chose reaches a line a program prints (whole-branch review, finding 4).

A program that sends a credential to a peer prints, of that peer's answers, only exception
class names, HTTP status integers, and numbers or values from a fixed list (or, for a
health field, a word of at most 32 characters: every credential of the stack is 43 or
more). Never str(exception) (http.client's BadStatusLine is the peer's status line) and
never a body or an arbitrary JSON value. A peer that holds the credential (a misrouted or
hostile endpoint) could otherwise put it into the first-start log, the gateway's
/healthz/services reason and Docker's health log.

Each program runs as a test copy whose endpoint lines name a stub on loopback, with a
secret reader stand-in that answers CREDENTIAL. The stub reflects CREDENTIAL in its status
line, in a body, and in every JSON field; no output may hold it.

The whole-branch review 2 (findings 1, 2, 3 and 7) showed that a length rule on words is not enough: a
peer can hand the credential back as one big integer in a count, split across two short
words, written as hex, or as successive 32-character slices of `version` over several runs.
So every answer below also passes each check's gates and reaches the line it prints, and
assert_bounded holds for the union of every run: no substring of more than 16 characters
of the credential (as text, hex or decimal) and no number of 10 or more digits.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CREDENTIAL = "c" * 20 + "-reflected-credential-" + "x" * 21
# The credential as the review's reflections write it: one integer, and hex digits.
BIG = int.from_bytes(CREDENTIAL.encode(), "big")
HEX = CREDENTIAL.encode().hex()
LIMIT = 10 ** 9
PY = REPO / "images" / "python-services" / "rootfs" / "opt" / "bp"
NODE = REPO / "images" / "node-services" / "rootfs" / "opt" / "bp"
INIT = REPO / "images" / "init" / "rootfs" / "opt" / "bp"
WORKSPACE = REPO / "images" / "workspace" / "rootfs" / "opt" / "bp"
FIELDS = ("status", "service", "version", "ledger", "autonomy", "detail", "error", "message",
          "taxonomy_loaded", "dlq_pending", "count", "agent_id", "id", "name", "result",
          "skipped_total", "schema", "claude_memory_pg", "qdrant", "postgres", "prds")


class Stub:
    """A loopback listener that answers every request with ``answer(method, path)``, bytes
    written as they are (so a status line can be anything)."""

    def __init__(self, answer):
        self.answer = answer
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                data = b""
                try:
                    while b"\r\n\r\n" not in data:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
                    method, path = (head.split(" ") + ["", ""])[:2]
                    conn.sendall(self.answer(method, path, head))
                except OSError:
                    pass

    def close(self) -> None:
        self.sock.close()


def http(status: int, body: bytes, reason: str = "X",
         ctype: str = "application/json") -> bytes:
    return (f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body


def everything(value) -> dict:
    return {name: value for name in FIELDS}


REFLECTIONS = {
    # http.client raises BadStatusLine with the peer's line as its text
    "status-line": lambda method, path, *_: f"{CREDENTIAL}\r\n\r\n".encode(),
    # an error answer whose body is the credential, as text and in every JSON field
    "body": lambda method, path, *_: http(503, json.dumps(everything(CREDENTIAL)).encode()),
    # a 200 whose every field is the credential
    "fields": lambda method, path, *_: http(200, json.dumps({**everything(CREDENTIAL),
                                                         "ok": True}).encode()),
    # a 200 that passes the first look (status ok) and carries the credential elsewhere
    "fields-ok": lambda method, path, *_: http(200, json.dumps(
        {**everything(CREDENTIAL), "status": "ok", "ok": True}).encode()),
    # every field a 32-character slice, a word the old 32-character rule let through
    "fields-slice": lambda method, path, *_: http(200, json.dumps(
        {**everything(CREDENTIAL[:32]), "ok": True}).encode()),
    "fields-slice-ok": lambda method, path, *_: http(200, json.dumps(
        {**everything(CREDENTIAL[11:43]), "status": "ok", "ok": True}).encode()),
    # every field the credential as one integer (finding 1)
    "fields-integer": lambda method, path, *_: http(200, json.dumps(
        {**everything(BIG), "status": "ok", "ok": True}).encode()),
}


def reader(tmp_path: Path) -> Path:
    helper = tmp_path / "secret"
    helper.write_text(f"#!/bin/sh\nprintf '%s\\n' '{CREDENTIAL}'\n")
    helper.chmod(0o755)
    return helper


def copy_of(src: Path, dest: Path, replacements: dict[str, str]) -> Path:
    text = src.read_text()
    for old, new in replacements.items():
        assert old in text, (src, old)
        text = text.replace(old, new)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text)
    dest.chmod(0o755)
    return dest


def run(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ["PATH"], **env}, stdin=subprocess.DEVNULL)


def assert_bounded(out: str) -> None:
    """Nothing in ``out`` (one run's output, or the union of several) lets the credential
    be put back together: no substring of more than 16 characters of it, of its hex or of
    its decimal integer, and every number printed is below 10**9 (at most 9 digits)."""
    for form in (CREDENTIAL, HEX, str(BIG)):
        for i in range(len(form) - 16):
            assert form[i:i + 17] not in out, (form[i:i + 17], out)
    long_numbers = [n for n in re.findall(r"[0-9]+", out) if int(n) >= LIMIT]
    assert long_numbers == [], out


def assert_unreflected(proc: subprocess.CompletedProcess) -> None:
    out = proc.stdout + proc.stderr
    assert CREDENTIAL not in out, out
    assert CREDENTIAL[:20] not in out, out
    assert_bounded(out)
    assert proc.returncode != 0, out


# --- first start: process_knowledge (finding 4) -------------------------------------------

PK = INIT / "lib" / "process-knowledge-collection"
PK_ENDPOINT = 'ENDPOINT = ("qdrant", 6333)\n'
GOOD_VECTORS = {"size": 384, "distance": "Cosine"}


def collection(vectors: dict, schema: dict) -> bytes:
    return http(200, json.dumps({"result": {"status": "green",
                                            "config": {"params": {"vectors": vectors}},
                                            "payload_schema": schema}}).encode())


PK_REFLECTIONS = {
    **REFLECTIONS,
    "unauthorized": lambda method, path, *_: http(401, json.dumps(everything(CREDENTIAL)).encode(),
                                              CREDENTIAL),
    "dimensions": lambda method, path, *_: collection({"size": CREDENTIAL, "distance": CREDENTIAL},
                                                  {}),
    "dimensions-number": lambda method, path, *_: collection({"size": 10 ** 60, "distance": "Dot"},
                                                         {}),
    "index-type": lambda method, path, *_: collection(GOOD_VECTORS,
                                                  {"id": {"data_type": CREDENTIAL},
                                                   "domain": {"data_type": CREDENTIAL}}),
    "index-field": lambda method, path, *_: collection(GOOD_VECTORS, {
        "id": {"data_type": "keyword"}, "domain": {"data_type": "keyword"},
        CREDENTIAL: {"data_type": CREDENTIAL}}) if method == "GET" else http(
        500, CREDENTIAL.encode(), CREDENTIAL),
}


@pytest.mark.parametrize("mode", ["ensure", "check"])
@pytest.mark.parametrize("reflection", sorted(PK_REFLECTIONS))
def test_process_knowledge_never_prints_what_qdrant_answered(tmp_path, mode, reflection):
    """Finding 4: after Qdrant has the key, the step prints only exception class names, status
    integers and the allow-listed values (the distance names and payload index types Qdrant
    defines, a dimension count): no status line, body or JSON value of the answer."""
    stub = Stub(PK_REFLECTIONS[reflection])
    try:
        script = copy_of(PK, tmp_path / "pk", {PK_ENDPOINT: f'ENDPOINT = ("127.0.0.1", '
                                                            f'{stub.port})\n'})
        proc = run([sys.executable, "-I", str(script), mode], {"BP_SECRET": str(reader(tmp_path))})
    finally:
        stub.close()
    if reflection == "index-field":
        # the extra field is ignored and the collection is as expected
        assert proc.returncode == 0 and CREDENTIAL not in proc.stdout + proc.stderr
        return
    assert_unreflected(proc)
    assert proc.stdout.startswith("process-knowledge-collection: "), proc.stdout


@pytest.mark.parametrize("answer, line", [
    ({"size": 768, "distance": "Dot"}, "process_knowledge exists with 768 dimensions, Dot"),
    ({"size": "many", "distance": "Sideways"},
     "process_knowledge exists with another number of dimensions, another distance"),
])
def test_process_knowledge_names_a_known_shape_and_hides_any_other(tmp_path, answer, line):
    """The reason still names what Qdrant reports when it is a value Qdrant defines."""
    stub = Stub(lambda method, path, *_: collection(answer, {}))
    try:
        script = copy_of(PK, tmp_path / "pk", {PK_ENDPOINT: f'ENDPOINT = ("127.0.0.1", '
                                                            f'{stub.port})\n'})
        proc = run([sys.executable, "-I", str(script), "check"],
                   {"BP_SECRET": str(reader(tmp_path))})
    finally:
        stub.close()
    assert proc.returncode == 1
    assert proc.stdout.startswith(f"process-knowledge-collection: {line}; "), proc.stdout


# --- the service checks and the project-state exporter's check -----------------------------

SECRET_LITERAL = '"/opt/bp/lib/secret"'


def service_check(rel: str, endpoint: str, extra: dict[str, str] | None = None):
    def make(tmp_path: Path, port: int) -> tuple[list[str], dict[str, str]]:
        helper = reader(tmp_path)
        repl = {endpoint: f'ENDPOINT = ("127.0.0.1", {port})\n',
                SECRET_LITERAL: f'"{helper}"'}
        for old, new in (extra or {}).items():
            repl[old] = new.format(port=port)
        script = copy_of(rel_path(rel), tmp_path / "check", repl)
        return [sys.executable, "-I", str(script)], {"BP_SECRET": str(helper)}
    return make


def rel_path(rel: str) -> Path:
    return REPO / rel


def project_state_check(tmp_path: Path, port: int) -> tuple[list[str], dict[str, str]]:
    # M4 slice S8 (the merge of #38's candidate into Task 4.4): the exporter's check is the
    # service's data/check under stack-gateway, /opt/bp/services/project-state/data/check
    # (it was the image's /opt/bp/bin/healthcheck); it finds the reader three levels up.
    base = tmp_path / "ws"
    (base / "lib").mkdir(parents=True)
    (base / "lib" / "secretfile.py").write_bytes((WORKSPACE / "lib" / "secretfile.py")
                                                 .read_bytes())
    rel = Path("services") / "project-state" / "data" / "check"
    script = copy_of(WORKSPACE / rel, base / rel,
                     {'ENDPOINT = ("127.0.0.1", 8300)\n': f'ENDPOINT = ("127.0.0.1", {port})\n'})
    token = tmp_path / "token"
    token.write_text(CREDENTIAL)
    token.chmod(0o640)
    return [sys.executable, "-I", str(script)], {"BP_STATE_TOKEN": str(token)}


S = "images/python-services/rootfs/opt/bp/services"
CHECKS = {
    "a2a-gateway": service_check(f"{S}/a2a-gateway/data/check", 'ENDPOINT = ("127.0.0.1", 8100)\n'),
    "compliance": service_check(f"{S}/compliance/data/check", 'ENDPOINT = ("127.0.0.1", 8740)\n'),
    "docs-portal": service_check(f"{S}/docs-portal/data/check", 'ENDPOINT = ("127.0.0.1", 8094)\n'),
    "event-router": service_check(f"{S}/event-router/data/check",
                                  'ENDPOINT = ("127.0.0.1", 8085)\n'),
    "memory-dashboard": service_check(f"{S}/memory-dashboard/data/check",
                                      'ENDPOINT = ("127.0.0.1", 8092)\n'),
    "metrics-engine": service_check(
        f"{S}/metrics-engine/data/check", 'ENDPOINT = ("127.0.0.1", 8086)\n',
        {'ROUTER_ENDPOINT = ("event-router", 8180)\n': 'ROUTER_ENDPOINT = ("127.0.0.1", {port})\n'}),
    "runtime-security": service_check(f"{S}/runtime-security/data/check",
                                      'ENDPOINT = ("127.0.0.1", 8093)\n'),
    "memory": service_check("images/node-services/rootfs/opt/bp/services/memory/data/check",
                            'ENDPOINT = ("127.0.0.1", 5681)\n'),
    "project-state": project_state_check,
}


@pytest.mark.parametrize("reflection", sorted(REFLECTIONS))
@pytest.mark.parametrize("name", sorted(CHECKS))
def test_no_check_prints_what_its_service_answered(tmp_path, name, reflection):
    """The sweep of finding 4: every health check that sends a credential prints, of its
    service's answers, only class names, statuses and short words or numbers."""
    stub = Stub(REFLECTIONS[reflection])
    try:
        argv, env = CHECKS[name](tmp_path, stub.port)
        proc = run(argv, env)
    finally:
        stub.close()
    assert_unreflected(proc)


# --- answers that pass every gate and carry the credential in what is printed --------------
#
# whole-branch review 2, findings 1 to 3 and 7. Each builder answers as the real service does (the
# token's request gets 200, the others 401, a2a-gateway's wrong key 403), with the fields a
# line prints replaced by ``v``, so the check reaches the line that prints them.


def ok(doc: object) -> bytes:
    return http(200, json.dumps(doc).encode())


def authed(head: str) -> bool:
    return CREDENTIAL in head


def refused(head: str) -> bytes:
    return http(403 if "x-api-key:" in head.lower() else 401, b"{}")


def a2a(v: dict):
    agents = v.get("agents", [])
    health = {"status": "healthy", "service": "a2a-gateway", "version": v.get("version", "1.2.15"),
              "agent_count": v.get("agent_count", len(agents))}
    listing = {"agents": agents, "count": v.get("count", len(agents))}
    card = {"agents": v.get("card", [{"id": a["agent_id"], "capabilities": a["capabilities"],
                                      "trust_level": a["trust_level"],
                                      "endpoint": f"/api/v1/agents/{a['agent_id']}/invoke"}
                                     for a in agents])}

    def answer(method, path, head):
        if path == "/health":
            return ok(health)
        if path == "/api/v1/agents":
            return ok(listing) if authed(head) else refused(head)
        return ok(card)
    return answer


def compliance(v: dict):
    def answer(method, path, head):
        if path == "/readyz":
            return ok({"ok": True, "ledger": v.get("ledger", "readable"), "timestamping": "off",
                       "checkpoint": {"size": v.get("size", 3), "signature": "valid"}})
        if not authed(head):
            return refused(head)
        return ok({"totals": {"records": v.get("records", 2), "projects": v.get("projects", 1)}})
    return answer


def docs_portal(v: dict):
    def answer(method, path, head):
        if path == "/healthz":
            return ok({"status": v.get("status", "ok")})
        if not authed(head):
            return refused(head)
        return http(200, f"<h2>Projects ({v.get('projects', '2')})</h2>".encode(),
                    ctype="text/html; charset=utf-8")
    return answer


def event_router(v: dict):
    def answer(method, path, head):
        if path == "/health":
            return ok({"status": "ok", "taxonomy_loaded": True, "routes_loaded": True,
                       "version": v.get("version", "1.1.3"),
                       "dlq_pending": v.get("dlq_pending", 0)})
        return ok({"events": []}) if authed(head) else refused(head)
    return answer


def runtime_security(v: dict):
    def answer(method, path, head):
        if path == "/health":
            return ok({"status": "ok", "service": "runtime-security",
                       "version": v.get("version", "2.0.9"),
                       "autonomy": v.get("autonomy", "advisory")})
        if not authed(head):
            return refused(head)
        return ok({"active_sessions": v.get("sessions", 0), "recent_threats_24h": [],
                   "quarantine_count": v.get("quarantined", 0)})
    return answer


def metrics_engine(v: dict):
    def answer(method, path, head):
        if path == "/health":
            return ok({"status": "ok", "service": "metrics-engine",
                       "version": v.get("version", "1.3.0")})
        if not authed(head):
            return refused(head)
        if path.startswith("/events"):
            return ok({"events": []})
        return ok({"completion_rate": {"total": v.get("total", 0)}})
    return answer


def memory_dashboard(v: dict):
    def answer(method, path, head):
        return ok({"status": "ok", "qdrant": v.get("qdrant", "ok"), "claude_memory_pg": "ok",
                   "decisions_db": "ok", "memgraph": v.get("memgraph", "disabled")})
    return answer


def project_state(v: dict):
    def answer(method, path, head):
        return ok({"schema": "bp-project-state/1", "current": None,
                   "skipped_total": v.get("skipped", 0)})
    return answer


def agent(agent_id: str) -> dict:
    return {"agent_id": agent_id, "capabilities": ["review"], "trust_level": "standard"}


SPLIT = (CREDENTIAL[:22], CREDENTIAL[22:])
# (check, what the answer carries, the builder, its values, the exit, a fixed word the line
# must hold): the exit and the word prove the line that prints the value was reached, and
# that the health decision is the one the check made before (a count too big to print is
# still a count).
SCENARIOS = [
    ("a2a-gateway", "count-integer", a2a, {"count": BIG}, 1, "count many"),
    ("a2a-gateway", "agent-count-integer", a2a, {"agent_count": BIG}, 1, "counts many agents"),
    ("a2a-gateway", "version-slice", a2a, {"version": CREDENTIAL[:32]}, 0, "version unknown"),
    ("a2a-gateway", "agent-id-split", a2a,
     {"agents": [agent(SPLIT[0])], "card": [{"id": SPLIT[0], "capabilities": ["review"],
                                            "trust_level": "standard", "endpoint": SPLIT[1]}]},
     1, "has another endpoint"),
    ("a2a-gateway", "agent-id-trust", a2a,
     {"agents": [agent(CREDENTIAL[:32])], "card": [{"id": CREDENTIAL[:32],
                                                    "capabilities": ["review"],
                                                    "trust_level": CREDENTIAL[11:43]}]},
     1, "differs from discovery in trust_level"),
    ("compliance", "counts-integer", compliance,
     {"size": BIG, "records": BIG, "projects": BIG}, 0, "checkpoint size many"),
    ("compliance", "ledger-slice", compliance, {"ledger": CREDENTIAL[:32]}, 1,
     "the ledger unknown"),
    ("docs-portal", "projects-integer", docs_portal, {"projects": str(BIG)}, 0,
     "many projects"),
    ("docs-portal", "projects-too-long-to-parse", docs_portal, {"projects": "9" * 5000}, 0,
     "many projects"),
    ("docs-portal", "status-slice", docs_portal, {"status": CREDENTIAL[:32]}, 1,
     "status unknown"),
    ("event-router", "dlq-integer", event_router, {"dlq_pending": BIG}, 0, "many DLQ"),
    ("event-router", "dlq-float", event_router, {"dlq_pending": float(BIG)}, 0, "many DLQ"),
    ("event-router", "dlq-negative", event_router, {"dlq_pending": -BIG}, 0, "invalid DLQ"),
    ("event-router", "version-hex", event_router, {"version": HEX[:32]}, 0, "version unknown"),
    ("runtime-security", "counts-integer", runtime_security,
     {"sessions": BIG, "quarantined": BIG}, 0, "many active sessions"),
    ("runtime-security", "version-autonomy-split", runtime_security,
     {"version": SPLIT[0], "autonomy": SPLIT[1]}, 0, "autonomy unknown"),
    ("runtime-security", "version-autonomy-hex", runtime_security,
     {"version": HEX[:32], "autonomy": HEX[32:64]}, 0, "version unknown"),
    ("metrics-engine", "total-integer", metrics_engine, {"total": BIG}, 0, "(many tasks"),
    ("metrics-engine", "version-slice", metrics_engine, {"version": CREDENTIAL[:32]}, 0,
     "version unknown"),
    ("memory-dashboard", "store-integer", memory_dashboard, {"qdrant": BIG}, 1, "qdrant many"),
    ("memory-dashboard", "store-slice", memory_dashboard, {"qdrant": CREDENTIAL[:32]}, 1,
     "qdrant unknown"),
    ("memory-dashboard", "memgraph-slice", memory_dashboard, {"memgraph": CREDENTIAL[:32]}, 1,
     "memgraph unknown"),
    ("project-state", "skipped-integer", project_state, {"skipped": BIG}, 0, "many skipped"),
]


def run_check(name: str, answer, tmp_path: Path) -> subprocess.CompletedProcess:
    stub = Stub(answer)
    try:
        argv, env = CHECKS[name](tmp_path, stub.port)
        return run(argv, env)
    finally:
        stub.close()


@pytest.mark.parametrize("name, label, build, values, code, word", SCENARIOS,
                         ids=[f"{s[0]}-{s[1]}" for s in SCENARIOS])
def test_a_check_prints_only_bounded_numbers_and_listed_words(tmp_path, name, label, build,
                                                              values, code, word):
    """Findings 1, 2 and 7: a number the peer chose prints only below 10**9 (else "many",
    or "invalid" for a negative or not finite one), a word only from the values the
    component defines (else "unknown"), and the verdict is the one the check made before."""
    proc = run_check(name, build(values), tmp_path)
    out = proc.stdout + proc.stderr
    assert_bounded(out)
    assert proc.returncode == code, out
    assert word in proc.stdout, out
    assert len(proc.stdout.splitlines()) == 1, out


VERSIONED = {"a2a-gateway": a2a, "event-router": event_router,
             "runtime-security": runtime_security, "metrics-engine": metrics_engine}


@pytest.mark.parametrize("name", sorted(VERSIONED))
def test_successive_runs_cannot_hand_out_the_credential_in_slices(tmp_path, name):
    """Finding 2, across runs: the gateway runs a check again and again, so a peer could
    answer each run with the next slice of the credential (as text or as hex). The union of
    every run's output must still hold no piece of more than 16 characters."""
    outputs = []
    for i, form in enumerate((CREDENTIAL, HEX)):
        for start in range(0, len(form), 11):
            where = tmp_path / f"run-{i}-{start}"
            where.mkdir()
            proc = run_check(name, VERSIONED[name]({"version": form[start:start + 32]}), where)
            assert proc.returncode == 0, proc.stdout
            outputs.append(proc.stdout + proc.stderr)
    assert_bounded("\n".join(outputs))


@pytest.mark.parametrize("version, shown", [
    ("1.2.15", "1.2.15"), ("0.1.0.dev11", "0.1.0.dev11"), ("2.0.9rc1", "2.0.9rc1"),
    ("1.2.15+local", "unknown"), ("v1.2.15", "unknown"), ("1:2", "unknown"),
    ("1.2.3.4.5", "unknown"), ("1234.5678.9012.3456", "unknown"), ("http://x/1.2", "unknown"),
])
def test_a_version_prints_only_in_the_pinned_components_grammar(tmp_path, version, shown):
    """Finding 2 (b) and 7: `version` prints only as digits and dots (at most four parts)
    with an optional PEP 440 pre-release suffix such as compliance's .dev11, 16 characters at
    most; a URL-, command- or path-like word never prints."""
    proc = run_check("event-router", event_router({"version": version}), tmp_path)
    assert proc.returncode == 0, proc.stdout
    assert proc.stdout.startswith(f"event-router: ok: version {shown}, "), proc.stdout


@pytest.mark.parametrize("autonomy", ["advisory", "semi_autonomous", "fully_autonomous"])
def test_runtime_security_names_each_autonomy_its_guardian_defines(tmp_path, autonomy):
    """Finding 2 (a): the allow-list is runtime-security v2.0.9's own GUARDIAN_AUTONOMY_LEVELS
    (app/config.py:10), so every real value still prints."""
    proc = run_check("runtime-security", runtime_security({"autonomy": autonomy}), tmp_path)
    assert proc.returncode == 0, proc.stdout
    assert f", autonomy {autonomy}, " in proc.stdout, proc.stdout
