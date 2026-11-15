"""First-start step 90: the process_knowledge Qdrant collection (Task 2.10), offline.

process-knowledge-mcp (v1.0.4) reads the collection `process_knowledge`; its own
writer, ingest.py, creates it as 384-dim Cosine vectors (the default model
all-MiniLM-L6-v2) with keyword payload indexes on `id` and `domain`, and reuses a
collection that already exists. Step 90 makes exactly that collection at first start,
under Task 2.1's contract for store steps:
  - /opt/bp/lib/firststart-stores/90-process-knowledge-collection.sh, run by
    `init stores` in the firststart one-shot, once, with a marker;
  - its .check beside it: when the marker exists and the check fails (a replaced
    Qdrant volume), the runner runs the step again;
  - safe to repeat from any point: check before create, never drop or recreate;
  - Qdrant's key from the copy in /secrets/firststart, read through lib/secret, sent
    only in a header, never printed.
These tests drive both scripts against a fake Qdrant that keeps state.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[2] / "images" / "init" / "rootfs" / "opt" / "bp" / "lib"
STEP = LIB / "firststart-stores" / "90-process-knowledge-collection.sh"
CHECK = LIB / "firststart-stores" / "90-process-knowledge-collection.check"
SCRIPT = LIB / "process-knowledge-collection"
KEY = "q" * 20 + "-qdrant-api-key-EXAMPLE"
PATH = "/collections/process_knowledge"
GOOD = {"size": 384, "distance": "Cosine"}


class FakeQdrant(http.server.BaseHTTPRequestHandler):
    """A Qdrant that holds at most the one collection; ``state`` is shared with the test."""

    state: dict = {}

    def log_message(self, *args) -> None:
        pass

    def reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def handle_any(self, method: str) -> None:
        st = self.state
        payload = self.body() if method == "PUT" else None
        st["requests"].append((method, self.path, payload, self.headers.get("api-key")))
        if self.headers.get("api-key") != st.get("key", KEY):
            self.reply(403, {"status": {"error": "Must provide an API key or an Authorization "
                                                 "bearer token"}})
            return
        coll = st.get("collection")
        if method == "GET" and self.path == PATH:
            if coll is None:
                self.reply(404, {"status": {"error": "Not found: Collection `process_knowledge` "
                                                     "doesn't exist!"}})
            else:
                self.reply(200, {"result": {"status": "green", "config": {
                    "params": {"vectors": coll["vectors"]}},
                    "payload_schema": {f: {"data_type": t, "points": 0}
                                       for f, t in coll["indexes"].items()}}})
        elif method == "PUT" and self.path == PATH:
            if st.get("race"):
                st.pop("race")
                st["collection"] = {"vectors": dict(GOOD), "indexes": {}}
            if st.get("collection") is not None:
                self.reply(409, {"status": {"error": "Wrong input: Collection `process_knowledge` "
                                                     "already exists!"}})
                return
            st["collection"] = {"vectors": payload["vectors"], "indexes": {}}
            self.reply(200, {"result": True, "status": "ok"})
        elif method == "PUT" and self.path == PATH + "/index?wait=true":
            if coll is None:
                self.reply(404, {"status": {"error": "Not found"}})
                return
            coll["indexes"][payload["field_name"]] = payload["field_schema"]
            self.reply(200, {"result": {"status": "completed"}, "status": "ok"})
        else:
            self.reply(st.get("other_status", 404), {"status": {"error": "unexpected"}})

    def do_GET(self) -> None:  # noqa: N802
        self.handle_any("GET")

    def do_PUT(self) -> None:  # noqa: N802
        self.handle_any("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self.handle_any("DELETE")

    def do_POST(self) -> None:  # noqa: N802
        self.handle_any("POST")


@pytest.fixture
def qdrant():
    FakeQdrant.state = {"requests": [], "collection": None}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeQdrant)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", FakeQdrant.state
    srv.shutdown()
    srv.server_close()
    # Whatever a test did: the step never deletes or recreates anything.
    assert not [r for r in FakeQdrant.state["requests"] if r[0] in ("DELETE", "POST")]


@pytest.fixture
def helper(tmp_path):
    def make(key: str = KEY, rc: int = 0, stderr: str = "") -> Path:
        p = tmp_path / f"secret-{rc}"
        p.write_text(f"#!/bin/sh\n[ \"$1 $2\" = 'firststart qdrant-api-key' ] || exit 9\n"
                     f"printf '%s\\n' '{key}'\nprintf '%s\\n' '{stderr}' >&2\nexit {rc}\n")
        p.chmod(0o755)
        return p
    return make


def run(script: Path, url: str, helper_path: Path, **env: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ["PATH"], "BP_PYTHON": sys.executable,
                               "BP_PK_COLLECTION": str(SCRIPT), "BP_QDRANT_URL": url,
                               "BP_SECRET": str(helper_path), **env})
    assert KEY not in proc.stdout + proc.stderr, "the key reached the output"
    return proc


def calls(state: dict) -> list[tuple[str, str]]:
    return [(m, p) for m, p, _, _ in state["requests"]]


def test_fresh_qdrant_gets_the_collection_and_both_indexes(qdrant, helper):
    url, st = qdrant
    proc = run(STEP, url, helper())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert st["collection"] == {"vectors": GOOD, "indexes": {"id": "keyword", "domain": "keyword"}}
    # Read, create, read back what was created, add the indexes, then the final check.
    assert calls(st) == [("GET", PATH), ("PUT", PATH), ("GET", PATH),
                         ("PUT", PATH + "/index?wait=true"), ("PUT", PATH + "/index?wait=true"),
                         ("GET", PATH)]
    assert st["requests"][1][2] == {"vectors": GOOD}
    assert [r[2] for r in st["requests"][3:5]] == [
        {"field_name": "id", "field_schema": "keyword"},
        {"field_name": "domain", "field_schema": "keyword"}]
    # The key travels in the api-key header of every request and nowhere else.
    assert {r[3] for r in st["requests"]} == {KEY}
    assert proc.stdout.splitlines() == [
        "process-knowledge-collection: created process_knowledge (384 dimensions, Cosine)",
        "process-knowledge-collection: created the keyword index on id",
        "process-knowledge-collection: created the keyword index on domain",
        "process-knowledge-collection: ok: process_knowledge has 384 dimensions, Cosine, "
        "and keyword indexes on id and domain"]


def test_a_second_run_changes_nothing(qdrant, helper):
    url, st = qdrant
    assert run(STEP, url, helper()).returncode == 0
    st["requests"].clear()
    proc = run(STEP, url, helper())
    assert proc.returncode == 0, proc.stdout
    assert calls(st) == [("GET", PATH), ("GET", PATH)]
    assert proc.stdout.splitlines()[0] == ("process-knowledge-collection: process_knowledge "
                                           "exists (384 dimensions, Cosine)")


def test_a_run_killed_after_the_create_adds_only_the_missing_indexes(qdrant, helper):
    """A kill between the PUT and the indexes leaves the collection without them; the
    step then runs again in full (no marker), and adds what is missing."""
    url, st = qdrant
    st["collection"] = {"vectors": dict(GOOD), "indexes": {"id": "keyword"}}
    proc = run(STEP, url, helper())
    assert proc.returncode == 0, proc.stdout
    assert calls(st) == [("GET", PATH), ("PUT", PATH + "/index?wait=true"), ("GET", PATH)]
    assert st["collection"]["indexes"] == {"id": "keyword", "domain": "keyword"}


def test_a_collection_created_meanwhile_counts_as_created(qdrant, helper):
    """Qdrant answers 409 when the collection appeared between the GET and the PUT
    (measured on v1.20.0, Task 2.1 call 16); the step reads it back and checks it."""
    url, st = qdrant
    st["race"] = True
    proc = run(STEP, url, helper())
    assert proc.returncode == 0, proc.stdout
    assert "process-knowledge-collection: process_knowledge already exists (409); checking it" \
        in proc.stdout


@pytest.mark.parametrize("vectors, indexes, needle", [
    ({"size": 768, "distance": "Cosine"}, {}, "process_knowledge exists with 768 dimensions, "
                                              "Cosine; the MCP server's model needs 384, Cosine"),
    ({"size": 384, "distance": "Dot"}, {}, "process_knowledge exists with 384 dimensions, Dot; "
                                           "the MCP server's model needs 384, Cosine"),
    (dict(GOOD), {"id": "text"}, "process_knowledge has a text index on id, not keyword"),
])
def test_a_different_collection_is_reported_and_never_changed(qdrant, helper, vectors, indexes,
                                                               needle):
    url, st = qdrant
    st["collection"] = {"vectors": vectors, "indexes": dict(indexes)}
    proc = run(STEP, url, helper())
    assert proc.returncode == 1
    assert needle in proc.stdout, proc.stdout
    assert st["collection"] == {"vectors": vectors, "indexes": indexes}
    assert [m for m, _ in calls(st)] == ["GET"]


def test_the_check_passes_only_for_the_finished_collection(qdrant, helper):
    url, st = qdrant
    proc = run(CHECK, url, helper())
    assert (proc.returncode, proc.stdout) == (
        1, "process-knowledge-collection: process_knowledge does not exist\n")
    st["collection"] = {"vectors": dict(GOOD), "indexes": {"id": "keyword"}}
    proc = run(CHECK, url, helper())
    assert (proc.returncode, proc.stdout) == (
        1, "process-knowledge-collection: process_knowledge has no keyword index on domain\n")
    st["collection"]["indexes"]["domain"] = "keyword"
    proc = run(CHECK, url, helper())
    assert proc.returncode == 0, proc.stdout
    # The check only reads.
    assert {m for m, _ in calls(st)} == {"GET"}


def test_a_refused_key_or_an_unusable_secret_stops_the_step(qdrant, helper):
    url, st = qdrant
    st["key"] = "another-key-entirely-EXAMPLE"
    proc = run(STEP, url, helper())
    assert proc.returncode == 1
    assert proc.stdout == ("process-knowledge-collection: Qdrant refused the key: GET "
                           "/collections/process_knowledge answered 403\n")
    proc = run(STEP, url, helper(rc=4, stderr="secret: absent: firststart/qdrant-api-key"))
    assert proc.returncode == 1
    assert proc.stdout == ("process-knowledge-collection: Qdrant's key is not usable: secret: "
                           "absent: firststart/qdrant-api-key\n")


def test_an_unreachable_qdrant_stops_the_step(helper):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = run(STEP, f"http://127.0.0.1:{port}", helper())
    assert proc.returncode == 1
    assert proc.stdout.startswith("process-knowledge-collection: Qdrant is not reachable: "
                                  "ConnectionRefusedError")


@pytest.mark.parametrize("url", ["https://qdrant:6333", "http://user:pw@qdrant:6333",
                                 "file:///etc/passwd", "http://qdrant:6333/x"])
def test_only_a_plain_http_qdrant_address_is_accepted(helper, url):
    proc = run(STEP, url, helper())
    assert proc.returncode == 2
    assert "BP_QDRANT_URL must be http://<host>:<port>" in proc.stdout


def test_the_step_follows_the_store_step_contract():
    """Task 2.1 calls 4 and 6: firststart-stores/NN-<name>.sh with an optional
    NN-<name>.check, run with /bin/sh by `init stores` (step 90 is
    process-knowledge's, rules file 2026-11-15)."""
    for path in (STEP, CHECK):
        text = path.read_text()
        assert text.startswith("#!/bin/sh\n"), path
        assert os.access(path, os.X_OK), path
        proc = subprocess.run(["shellcheck", "-s", "sh", str(path)], capture_output=True,
                              text=True, timeout=60)
        assert proc.returncode == 0, proc.stdout
    assert SCRIPT.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert os.access(SCRIPT, os.X_OK)
    # Step number 90 is process-knowledge's, and only this step uses it.
    assert sorted(p.name for p in STEP.parent.iterdir() if p.name.startswith("90-")) == [
        "90-process-knowledge-collection.check", "90-process-knowledge-collection.sh"]
