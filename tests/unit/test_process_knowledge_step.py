"""First-start step 90: the process_knowledge Qdrant collection (Task 2.10), offline.

process-knowledge-mcp (v1.0.7) reads the collection `process_knowledge`; its own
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
    only in a header, never printed;
  - and, as Task 2.1's store helpers (review of its S3, finding 2): the key goes only to
    qdrant:6333, one constant ENDPOINT line; nothing in the environment selects where it
    goes, and BP_SECRET is the only variable the helper reads.
These tests drive both scripts against a fake Qdrant that keeps state, through a test copy
of the helper whose ENDPOINT line names the fake, run by a test copy of the wrapper whose
PYTHON= and SCRIPT= lines name this interpreter and that helper (the shipped wrappers name
both as constants, Task 2.10 review 1); the image ships no such copy.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import tomllib
from pathlib import Path

import re

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "images" / "init" / "rootfs" / "opt" / "bp" / "lib"
STEP = LIB / "firststart-stores" / "90-process-knowledge-collection.sh"
CHECK = LIB / "firststart-stores" / "90-process-knowledge-collection.check"
SCRIPT = LIB / "process-knowledge-collection"
KEY = "q" * 20 + "-qdrant-api-key-EXAMPLE"
SHIPPED_ENDPOINT = 'ENDPOINT = ("qdrant", 6333)\n'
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
    yield srv.server_address[1], FakeQdrant.state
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


@pytest.fixture
def pointed(tmp_path):
    """A test copy of the shipped helper whose one ENDPOINT line is the fake on loopback."""
    def make(port: int) -> Path:
        text = SCRIPT.read_text()
        assert text.count(SHIPPED_ENDPOINT) == 1, "the helper's fixed endpoint line moved"
        dest = tmp_path / "process-knowledge-collection"
        dest.write_text(text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n'))
        dest.chmod(0o755)
        return dest
    return make


def patched_wrapper(script: Path, dest: Path, python: str, collection: Path) -> Path:
    """A copy of the shipped wrapper ``script`` whose one PYTHON= and one SCRIPT= line name
    ``python`` and ``collection``."""
    lines = script.read_text().splitlines(keepends=True)
    for prefix, value in (("PYTHON=", python), ("SCRIPT=", str(collection))):
        at = [i for i, line in enumerate(lines) if line.startswith(prefix)]
        assert len(at) == 1, f"{script.name}: want one {prefix} line, found {len(at)}"
        lines[at[0]] = f"{prefix}{value}\n"
    dest.write_text("".join(lines))
    dest.chmod(0o755)
    return dest


def run(script: Path, collection: Path, helper_path: Path,
        **env: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as d:
        copy = patched_wrapper(script, Path(d) / script.name, sys.executable, collection)
        proc = subprocess.run(["/bin/sh", str(copy)], capture_output=True, text=True,
                              timeout=60, env={"PATH": os.environ["PATH"],
                                               "BP_SECRET": str(helper_path), **env})
    assert KEY not in proc.stdout + proc.stderr, "the key reached the output"
    return proc


def calls(state: dict) -> list[tuple[str, str]]:
    return [(m, p) for m, p, _, _ in state["requests"]]


def test_fresh_qdrant_gets_the_collection_and_both_indexes(qdrant, pointed, helper):
    port, st = qdrant
    proc = run(STEP, pointed(port), helper())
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


def test_a_second_run_changes_nothing(qdrant, pointed, helper):
    port, st = qdrant
    assert run(STEP, pointed(port), helper()).returncode == 0
    st["requests"].clear()
    proc = run(STEP, pointed(port), helper())
    assert proc.returncode == 0, proc.stdout
    assert calls(st) == [("GET", PATH), ("GET", PATH)]
    assert proc.stdout.splitlines()[0] == ("process-knowledge-collection: process_knowledge "
                                           "exists (384 dimensions, Cosine)")


def test_a_run_killed_after_the_create_adds_only_the_missing_indexes(qdrant, pointed, helper):
    """A kill between the PUT and the indexes leaves the collection without them; the
    step then runs again in full (no marker), and adds what is missing."""
    port, st = qdrant
    st["collection"] = {"vectors": dict(GOOD), "indexes": {"id": "keyword"}}
    proc = run(STEP, pointed(port), helper())
    assert proc.returncode == 0, proc.stdout
    assert calls(st) == [("GET", PATH), ("PUT", PATH + "/index?wait=true"), ("GET", PATH)]
    assert st["collection"]["indexes"] == {"id": "keyword", "domain": "keyword"}


def test_a_collection_created_meanwhile_counts_as_created(qdrant, pointed, helper):
    """Qdrant answers 409 when the collection appeared between the GET and the PUT
    (measured on v1.20.0, Task 2.1 call 16); the step reads it back and checks it."""
    port, st = qdrant
    st["race"] = True
    proc = run(STEP, pointed(port), helper())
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
def test_a_different_collection_is_reported_and_never_changed(qdrant, pointed, helper, vectors, indexes,
                                                               needle):
    port, st = qdrant
    st["collection"] = {"vectors": vectors, "indexes": dict(indexes)}
    proc = run(STEP, pointed(port), helper())
    assert proc.returncode == 1
    assert needle in proc.stdout, proc.stdout
    assert st["collection"] == {"vectors": vectors, "indexes": indexes}
    assert [m for m, _ in calls(st)] == ["GET"]


def test_the_check_passes_only_for_the_finished_collection(qdrant, pointed, helper):
    port, st = qdrant
    proc = run(CHECK, pointed(port), helper())
    assert (proc.returncode, proc.stdout) == (
        1, "process-knowledge-collection: process_knowledge does not exist\n")
    st["collection"] = {"vectors": dict(GOOD), "indexes": {"id": "keyword"}}
    proc = run(CHECK, pointed(port), helper())
    assert (proc.returncode, proc.stdout) == (
        1, "process-knowledge-collection: process_knowledge has no keyword index on domain\n")
    st["collection"]["indexes"]["domain"] = "keyword"
    proc = run(CHECK, pointed(port), helper())
    assert proc.returncode == 0, proc.stdout
    # The check only reads.
    assert {m for m, _ in calls(st)} == {"GET"}


def test_a_refused_key_or_an_unusable_secret_stops_the_step(qdrant, pointed, helper):
    port, st = qdrant
    st["key"] = "another-key-entirely-EXAMPLE"
    proc = run(STEP, pointed(port), helper())
    assert proc.returncode == 1
    assert proc.stdout == ("process-knowledge-collection: Qdrant refused the key: GET "
                           "/collections/process_knowledge answered 403\n")
    proc = run(STEP, pointed(port), helper(rc=4, stderr="secret: absent: firststart/qdrant-api-key"))
    assert proc.returncode == 1
    assert proc.stdout == ("process-knowledge-collection: Qdrant's key is not usable: secret: "
                           "absent: firststart/qdrant-api-key\n")


INIT_SECRET = LIB / "secret"
PLACEHOLDERS = LIB.parent / "etc" / "placeholders.txt"
MODE_CASES = [
    ("file", 0o444, "secret: secret firststart/qdrant-api-key can be read or written by "
                    "others (mode 0444); refused"),
    ("file", 0o660, "secret: secret firststart/qdrant-api-key can be written by its group "
                    "(mode 0660); refused"),
    ("link", 0o440, "secret: secret firststart/qdrant-api-key is a symbolic link; refused"),
    ("fifo", 0o440, "secret: secret firststart/qdrant-api-key is not a regular file"),
    ("file", 0o640, None),
    ("file", 0o440, None),
]


@pytest.mark.parametrize("script", [STEP, CHECK], ids=lambda p: p.suffix)
@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_the_key_is_read_only_under_the_mode_rule(qdrant, pointed, tmp_path, script, kind, mode,
                                                  refused):
    """Plan Revision 8 step A review 4, finding 2: step 90 and its check read Qdrant's key
    through the real /opt/bp/lib/secret, so through the one reader (secretfile.py): a key
    others can read (0444) or its group can write (0660), a link or a file that is not
    regular is refused before any request reaches Qdrant; group read (0640, 0440 as init
    writes its copy) is allowed."""
    port, st = qdrant
    st["collection"] = {"vectors": dict(GOOD), "indexes": {"id": "keyword", "domain": "keyword"}}
    root = tmp_path / "secrets"
    d = root / "firststart"
    d.mkdir(parents=True)
    d.chmod(0o750)
    path = d / "qdrant-api-key"
    if kind == "file":
        path.write_text(KEY + "\n")
        path.chmod(mode)
    elif kind == "link":
        real = tmp_path / "elsewhere-key"
        real.write_text(KEY + "\n")
        real.chmod(mode)
        path.symlink_to(real)
    else:
        os.mkfifo(path, mode)
    proc = run(script, pointed(port), INIT_SECRET, BP_SECRETS_DIR=str(root),
               BP_PLACEHOLDERS=str(PLACEHOLDERS))
    if refused is None:
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert {r[3] for r in st["requests"]} == {KEY}
    else:
        assert (proc.returncode, proc.stdout) == (
            1, f"process-knowledge-collection: Qdrant's key is not usable: {refused}\n"), \
            proc.stdout + proc.stderr
        assert st["requests"] == [], "a request went out with a key the reader refuses"


def test_the_helper_reads_no_secret_file_itself():
    """Every file-based credential goes through lib/secret: the helper and both wrappers
    never open, cat or read_text a /secrets path themselves."""
    import ast
    for path in (SCRIPT, STEP, CHECK):
        text = path.read_text()
        if path == SCRIPT:
            # Its module docstring describes where the key lives; the code is the rest.
            text = text.replace(ast.get_docstring(ast.parse(text), clean=False), "", 1)
        code = "\n".join(line for line in text.splitlines()
                         if not line.lstrip().startswith("#"))
        assert "/secrets" not in code, path
        assert not re.search(r"\bcat\b|open\(|read_text\(|read_bytes\(", code), path


def test_an_unreachable_qdrant_stops_the_step(pointed, helper):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = run(STEP, pointed(port), helper())
    assert proc.returncode == 1
    assert proc.stdout.startswith(f"process-knowledge-collection: Qdrant at 127.0.0.1:{port} is "
                                  "not reachable: ConnectionRefusedError")


@pytest.mark.parametrize("script", [STEP, CHECK], ids=lambda p: p.suffix)
def test_the_shipped_helper_ignores_endpoint_variables(qdrant, helper, script):
    """Task 2.1's rule for store helpers (review of S3, finding 2): the shipped helper sends
    Qdrant's key only to qdrant:6333. Variables that name a listener on loopback (here the
    fake, ready to record the key) change nothing: the fake gets no request and the helper
    reports qdrant:6333 (unreachable on this host)."""
    port, st = qdrant
    url = f"http://127.0.0.1:{port}"
    proc = run(script, SCRIPT, helper(), BP_QDRANT_URL=url, BP_QDRANT_HOST="127.0.0.1",
               BP_QDRANT_PORT=str(port), QDRANT_URL=url)
    assert st["requests"] == [], "the key went to an endpoint the environment chose"
    assert proc.returncode == 1, (proc.returncode, proc.stdout + proc.stderr)
    assert "Qdrant at qdrant:6333 is not reachable" in proc.stdout, proc.stdout


def test_the_helper_has_a_fixed_endpoint_and_reads_only_bp_secret():
    """The endpoint is one constant line, and the only variable the shipped helper reads is
    BP_SECRET (the secret helper's path): nothing in the environment selects where the key
    goes. The wrappers name no endpoint variable either."""
    text = SCRIPT.read_text()
    assert text.count(SHIPPED_ENDPOINT) == 1
    assert re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text) == ["BP_SECRET"]
    assert "getenv" not in text and "os.environ[" not in text
    for path in (SCRIPT, STEP, CHECK):
        for name in ("BP_QDRANT_URL", "BP_QDRANT_HOST", "BP_QDRANT_PORT"):
            assert name not in path.read_text(), (path, name)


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


@pytest.mark.parametrize("script", [STEP, CHECK], ids=["sh", "check"])
def test_the_wrappers_name_their_interpreter_and_script_as_constants(script, tmp_path):
    """Task 2.10 review 1: no variable chooses the code that runs with Qdrant's key. The
    shipped wrapper reads neither BP_PYTHON nor BP_PK_COLLECTION; pointed at a planted
    script, it still looks for its own (absent on this host: exit 2) and the planted one
    never runs."""
    text = script.read_text()
    assert "\nPYTHON=/usr/bin/python3\n" in text
    assert "\nSCRIPT=/opt/bp/lib/process-knowledge-collection\n" in text
    for name in ("BP_PYTHON", "BP_PK_COLLECTION"):
        assert name not in text, name
    ran = tmp_path / "planted-ran"
    planted = tmp_path / "planted.py"
    planted.write_text(f"open({str(ran)!r}, 'w').write('ran')\n")
    proc = subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ["PATH"], "BP_PYTHON": sys.executable,
                               "BP_PK_COLLECTION": str(planted)})
    assert not ran.exists(), "a variable chose the code the step ran"
    assert proc.returncode == 2, (proc.returncode, proc.stderr)


# The release whose ingest.py and server.py this step's collection was checked against:
# `process_knowledge`, the default model's 384 dimensions, Cosine, keyword indexes on `id`
# and `domain`. A components.lock bump fails here until the new release's ingest.py has been
# read again and this pair moved with it. Read again at v1.0.6 (2026-11-23): ingest.py is
# v1.0.5's byte for byte, and server.py changes only its version and two log lines. Read again
# at v1.0.7 (2026-11-28): ingest.py is v1.0.6's byte for byte, and server.py changes only its
# version.
CHECKED_AGAINST = ("v1.0.7", "0baeea18885a0a5517c33a60bc64e14f62c31061")


def test_the_collection_was_checked_against_the_locked_release():
    lock = tomllib.loads((REPO / "components.lock").read_text())["components"]
    entry = lock["process-knowledge-mcp"]
    assert (entry["tag"], entry["commit"]) == CHECKED_AGAINST
    assert f"process-knowledge-mcp {CHECKED_AGAINST[0]} (components.lock)" in SCRIPT.read_text()
