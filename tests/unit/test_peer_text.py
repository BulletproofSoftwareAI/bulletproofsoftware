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
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CREDENTIAL = "c" * 20 + "-reflected-credential-" + "x" * 21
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
                    conn.sendall(self.answer(method, path))
                except OSError:
                    pass

    def close(self) -> None:
        self.sock.close()


def http(status: int, body: bytes, reason: str = "X") -> bytes:
    return (f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body


def everything(value) -> dict:
    return {name: value for name in FIELDS}


REFLECTIONS = {
    # http.client raises BadStatusLine with the peer's line as its text
    "status-line": lambda method, path: f"{CREDENTIAL}\r\n\r\n".encode(),
    # an error answer whose body is the credential, as text and in every JSON field
    "body": lambda method, path: http(503, json.dumps(everything(CREDENTIAL)).encode()),
    # a 200 whose every field is the credential
    "fields": lambda method, path: http(200, json.dumps({**everything(CREDENTIAL),
                                                         "ok": True}).encode()),
    # a 200 that passes the first look (status ok) and carries the credential elsewhere
    "fields-ok": lambda method, path: http(200, json.dumps(
        {**everything(CREDENTIAL), "status": "ok", "ok": True}).encode()),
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


def assert_unreflected(proc: subprocess.CompletedProcess) -> None:
    out = proc.stdout + proc.stderr
    assert CREDENTIAL not in out, out
    assert CREDENTIAL[:20] not in out, out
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
    "unauthorized": lambda method, path: http(401, json.dumps(everything(CREDENTIAL)).encode(),
                                              CREDENTIAL),
    "dimensions": lambda method, path: collection({"size": CREDENTIAL, "distance": CREDENTIAL},
                                                  {}),
    "dimensions-number": lambda method, path: collection({"size": 10 ** 60, "distance": "Dot"},
                                                         {}),
    "index-type": lambda method, path: collection(GOOD_VECTORS,
                                                  {"id": {"data_type": CREDENTIAL},
                                                   "domain": {"data_type": CREDENTIAL}}),
    "index-field": lambda method, path: collection(GOOD_VECTORS, {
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
    stub = Stub(lambda method, path: collection(answer, {}))
    try:
        script = copy_of(PK, tmp_path / "pk", {PK_ENDPOINT: f'ENDPOINT = ("127.0.0.1", '
                                                            f'{stub.port})\n'})
        proc = run([sys.executable, "-I", str(script), "check"],
                   {"BP_SECRET": str(reader(tmp_path))})
    finally:
        stub.close()
    assert proc.returncode == 1
    assert proc.stdout.startswith(f"process-knowledge-collection: {line}; "), proc.stdout


# --- the service checks and the workspace's health check -----------------------------------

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


def workspace_check(tmp_path: Path, port: int) -> tuple[list[str], dict[str, str]]:
    base = tmp_path / "ws"
    (base / "lib").mkdir(parents=True)
    (base / "lib" / "secretfile.py").write_bytes((WORKSPACE / "lib" / "secretfile.py")
                                                 .read_bytes())
    script = copy_of(WORKSPACE / "bin" / "healthcheck", base / "bin" / "healthcheck",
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
    "workspace": workspace_check,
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
