"""Governance approvals in the home app (Task 5.2): bphome.approvals and its routes.

The governance plugin's `web` approver (bulletproof-governance-plugin 0.3.8) writes
requests/<id>.json from the workspace and accepts decisions/<id>.json only from another
account, bound to the request's id and to the SHA-256 of the request file's bytes. These
tests check this side: what is listed, what decide() writes, and that every decision has
its audit line. The container tests test_approve_unblocks_hook and test_deny_blocks_hook
run the real hook against the running stack.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import re
import stat
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bphome import (Clock, Source, cheap_hasher, example_admin, fake_sources,  # noqa: E402
                         open_gate, secrets_dir)  # noqa: F401

from bphome import app as home_app  # noqa: E402
from bphome import approvals  # noqa: E402
from bphome.approvals import Approvals, DecisionRefused  # noqa: E402
from bphome.collector import Collector  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402

HOST = "bphome:8180"
ORIGIN = f"http://{HOST}"
NOW = 1_800_000_000.0
ADMIN = example_admin().admin_id
RID = "0123456789abcdef0123456789abcdef"
OTHER = "fedcba9876543210fedcba9876543210"
ISO = "%Y-%m-%dT%H:%M:%SZ"
CSRF = re.compile(r'<input type="hidden" name="csrf" value="([A-Za-z0-9_-]{43})">')
SHA = re.compile(r'<input type="hidden" name="sha" value="([0-9a-f]{64})">')


def iso(t: float) -> str:
    return time.strftime(ISO, time.gmtime(t))


def put_request(d: Path, rid: str = RID, *, created: float = NOW - 5, expires: float = NOW + 300,
                summary: str = "Gmail send to a@example.com: Quarterly report",
                tool: str = "mcp__claude_ai_Gmail__send_message", **extra) -> bytes:
    """A request file shaped like the plugin's (guards/web_approval.py write_request)."""
    d.mkdir(parents=True, exist_ok=True)
    doc = {"version": 1, "id": rid, "created": iso(created), "expires": iso(expires),
           "tool": tool, "summary": summary, "requester": "bp", "requester_uid": 7400,
           "content_sha256": "ab" * 32, **extra}
    data = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode()
    (d / f"{rid}.json").write_bytes(data)
    return data


@pytest.fixture
def dirs(tmp_path):
    requests, decisions = tmp_path / "approvals" / "requests", tmp_path / "approvals" / "decisions"
    decisions.mkdir(parents=True, mode=0o750)
    return requests, decisions


@pytest.fixture
def box(dirs):
    clock = Clock(NOW)
    return Approvals(*dirs, clock=clock), clock


@pytest.fixture
def site(secrets_dir, tmp_path, dirs):  # noqa: F811
    """(client, clock, audit stream, gate data dir): the app, signed in, with these dirs."""
    clock = Clock(NOW)
    fakes = fake_sources()
    collector = Collector([Source(k, f.lights, f) for k, f in fakes.items()],
                          SecretStore(secrets_dir), clock=clock)
    stream = io.StringIO()
    app = home_app.create_app(collector, clock=clock, start_collector=False,
                              gate=open_gate(tmp_path), hasher=cheap_hasher(),
                              audit_stream=stream, approvals=Approvals(*dirs, clock=clock))
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set("bp_session", app.state.sessions.issue(ADMIN, clock()))
    return client, clock, stream, tmp_path / "gate-data"


def post_decision(client, rid: str, decision: str, *, sha: str | None = None,
                  token: str | None = None, page: str | None = None, **headers):
    page = page if page is not None else client.get("/approvals").text
    token = token if token is not None else CSRF.search(page).group(1)
    if sha is None:
        found = SHA.search(page)
        sha = found.group(1) if found else "0" * 64
    return client.post("/approvals/decide", data={"csrf": token, "id": rid, "sha": sha,
                                                   "decision": decision},
                       headers={"origin": ORIGIN, **headers}, follow_redirects=False)


# --- the plan's two offline tests ------------------------------------------------------------


def test_pending_request_listed(box, dirs, site):
    a, _clock = box
    requests, decisions = dirs
    data = put_request(requests)
    listed = a.pending()
    assert [r.id for r in listed] == [RID]
    assert listed[0].request_sha256 == hashlib.sha256(data).hexdigest()
    assert listed[0].summary == "Gmail send to a@example.com: Quarterly report"
    # The overview counts it; the approvals view lists it, with Approve and Deny.
    client = site[0]
    overview = client.get("/").text
    row = re.search(r'<a class="tool" href="/approvals".*?</a>', overview, re.S).group(0)
    assert 'data-led="hold"' in row and "<b>1</b><span>waiting on you</span>" in row
    assert "Quarterly report" not in overview and "decide" not in overview
    view = client.get("/approvals").text
    assert f'<li data-id="{RID}">' in view
    assert f'<input type="hidden" name="id" value="{RID}">' in view
    assert f'<input type="hidden" name="sha" value="{hashlib.sha256(data).hexdigest()}">' in view
    assert view.count('<form method="post" action="/approvals/decide" class="decide">') == 1
    # The event stream (one snapshot for a client that does not ask for a stream).
    events = client.get("/approvals/events")
    assert events.status_code == 200
    assert events.headers["content-type"].startswith("text/event-stream")
    rows = json.loads(events.text.split("data: ", 1)[1])
    assert [r["id"] for r in rows] == [RID] and rows[0]["sha"] == listed[0].request_sha256


def test_decision_in_audit_trail_with_approver(site, dirs):
    client, _clock, stream, data_dir = site
    requests, decisions = dirs
    data = put_request(requests)
    answer = post_decision(client, RID, "approve")
    assert answer.status_code == 303 and answer.headers["location"] == "/approvals"
    doc = json.loads((decisions / f"{RID}.json").read_text())
    assert doc == {"id": RID, "decision": "approve", "by": ADMIN, "decided": iso(NOW),
                   "request_sha256": hashlib.sha256(data).hexdigest()}
    line = f"{iso(NOW)} bphome approval-approve id={RID} by={ADMIN} ip=invalid\n"
    assert line in stream.getvalue()
    assert line in (data_dir / "audit.log").read_text()
    # A denial too, by the same admin.
    put_request(requests, OTHER)
    assert post_decision(client, OTHER, "deny").status_code == 303
    assert json.loads((decisions / f"{OTHER}.json").read_text())["decision"] == "deny"
    assert f"bphome approval-deny id={OTHER} by={ADMIN} ip=invalid\n" in \
        (data_dir / "audit.log").read_text()
    # Nothing waits any more.
    assert client.get("/approvals").text.count("<li data-id=") == 0


# --- what is listed --------------------------------------------------------------------------


def test_missing_requests_directory_means_nothing_waits(tmp_path):
    assert Approvals(tmp_path / "none", tmp_path / "none2").pending() == []


def test_expired_answered_finished_and_foreign_requests_are_not_listed(box, dirs):
    a, _ = box
    requests, decisions = dirs
    put_request(requests, "1" * 32, expires=NOW - 1)                         # expired
    put_request(requests, "2" * 32)
    (decisions / ("2" * 32 + ".json")).write_text("{}")                     # answered here
    put_request(requests, "3" * 32)
    (requests / ("3" * 32 + ".result.json")).write_text("{}")               # the hook stopped
    put_request(requests, "4" * 32)
    doc = json.loads((requests / ("4" * 32 + ".json")).read_text())
    doc["id"] = "5" * 32
    (requests / ("4" * 32 + ".json")).write_text(json.dumps(doc))           # names another id
    (requests / "audit.jsonl").write_text("{}\n")
    (requests / "not-an-id.json").write_text("{}")
    (requests / ("6" * 32 + ".json")).write_bytes(b"\xff\xfe not json")
    (requests / ("7" * 32 + ".json")).write_bytes(b"x" * (approvals.MAX_REQUEST_BYTES + 1))
    put_request(requests, "8" * 32)
    doc = json.loads((requests / ("8" * 32 + ".json")).read_text())
    doc["expires"] = "soon"
    (requests / ("8" * 32 + ".json")).write_text(json.dumps(doc))           # no expiry
    put_request(requests, "9" * 32)
    assert [r.id for r in a.pending()] == ["9" * 32]


def test_deeply_nested_request_is_skipped_not_raised(box, dirs, site, monkeypatch):
    """json.loads can raise RecursionError (a RuntimeError, not a ValueError) on deep
    nesting: Python 3.11 does for 64 KiB of "["; 3.14, the image's, only past the size cap.
    A request file that makes the parser raise it must not take the pages down. The parser
    is made to raise it here, so the test does not depend on the Python's depth limit."""
    a, _ = box
    requests, _ = dirs
    requests.mkdir(parents=True)
    (requests / ("d" * 32 + ".json")).write_bytes(b"[" * (approvals.MAX_REQUEST_BYTES - 1))
    put_request(requests)
    real_loads = approvals.json.loads

    def loads(text, *a, **k):
        if text.startswith("[["):
            raise RecursionError("maximum recursion depth exceeded")
        return real_loads(text, *a, **k)
    monkeypatch.setattr(approvals.json, "loads", loads)
    assert [r.id for r in a.pending()] == [RID]
    client = site[0]
    assert client.get("/").status_code == 200
    assert client.get("/approvals").status_code == 200
    assert client.get("/approvals/events").status_code == 200


def test_untrusted_files_cannot_hold_the_listing(box, dirs):
    """requests/ is the workspace's: a FIFO, a link or a directory where a request should
    be is skipped at once, never read."""
    a, _ = box
    requests, _ = dirs
    requests.mkdir(parents=True)
    os.mkfifo(requests / ("a" * 32 + ".json"))
    # A link to a valid request for its own id, elsewhere: listed only if links were followed.
    put_request(requests.parent / "elsewhere", "b" * 32)
    (requests / ("b" * 32 + ".json")).symlink_to(requests.parent / "elsewhere" / ("b" * 32 + ".json"))
    (requests / ("c" * 32 + ".json")).mkdir()
    put_request(requests)
    done = {}
    worker = threading.Thread(target=lambda: done.update(r=a.pending()), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "the listing blocked"
    assert [r.id for r in done["r"]] == [RID]


def test_listing_reads_a_bounded_number_of_bytes(box, dirs, monkeypatch):
    a, _ = box
    requests, _ = dirs
    for n in range(6):
        put_request(requests, f"{n:032x}", summary="x" * 1500)
    size = len((requests / f"{0:032x}.json").read_bytes())
    # Room for three files and ten bytes: the fourth does not fit and nothing after it is read.
    monkeypatch.setattr(approvals, "MAX_LISTING_BYTES", size * 3 + 10)
    assert len(a.pending()) == 3, "a listing read past its byte budget"


def test_listing_is_bounded(box, dirs, monkeypatch):
    a, _ = box
    requests, _ = dirs
    for n in range(approvals.MAX_LISTED + 5):
        put_request(requests, f"{n:032x}", created=NOW - 100 + n)
    listed = a.pending()
    assert len(listed) == approvals.MAX_LISTED
    assert listed[0].id == f"{0:032x}", "oldest first"
    monkeypatch.setattr(approvals, "MAX_SCANNED", 3)
    assert len(a.pending()) <= 3


def test_fields_are_one_line_of_text_and_escaped_on_the_page(site, dirs):
    client = site[0]
    requests, _ = dirs
    put_request(requests, summary="<script>alert(1)</script>\nline two\x07", tool="<b>t</b>")
    page = client.get("/approvals").text
    assert "<script>alert" not in page and "&lt;script&gt;alert(1)&lt;/script&gt; line two" in page
    assert "&lt;b&gt;t&lt;/b&gt;" in page


# --- what decide() writes ---------------------------------------------------------------------


def test_decision_file_is_owned_here_0640_and_never_replaced(box, dirs):
    a, _ = box
    requests, decisions = dirs
    put_request(requests)
    a.decide(RID, False, ADMIN)
    st = os.lstat(decisions / f"{RID}.json")
    assert stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o640
    assert st.st_uid == os.getuid() and st.st_nlink == 1
    assert sorted(os.listdir(decisions)) == [f"{RID}.json"], "no temporary file is left"
    with pytest.raises(DecisionRefused, match="no longer waiting|answered already"):
        a.decide(RID, True, ADMIN)
    assert json.loads((decisions / f"{RID}.json").read_text())["decision"] == "deny"


def test_decision_binds_the_request_as_shown(box, dirs):
    """A request rewritten after it was shown is not decided: the hook would ignore the
    decision anyway (its hash is of the bytes the hook wrote), and the admin did not see it."""
    a, _ = box
    requests, decisions = dirs
    shown = hashlib.sha256(put_request(requests)).hexdigest()
    put_request(requests, summary="something else")
    with pytest.raises(DecisionRefused, match="changed after it was shown"):
        a.decide(RID, True, ADMIN, shown)
    assert not (decisions / f"{RID}.json").exists()


@pytest.mark.parametrize("rid,by", [("../" + RID[3:], ADMIN), (RID.upper(), ADMIN), ("", ADMIN),
                                    (RID, "admin"), (RID, ADMIN + "x"), (RID, None)])
def test_decide_refuses_a_bad_id_or_approver(box, dirs, rid, by):
    a, _ = box
    put_request(dirs[0])
    with pytest.raises(DecisionRefused):
        a.decide(rid, True, by)
    assert os.listdir(dirs[1]) == []


def test_no_decision_without_its_audit_line(box, dirs):
    a, _ = box
    requests, decisions = dirs
    put_request(requests)

    def fail():
        raise OSError("the audit log cannot be written")
    with pytest.raises(DecisionRefused) as refused:
        a.decide(RID, True, ADMIN, record=fail)
    assert refused.value.kind == "not-saved" and refused.value.recorded is False
    assert os.listdir(decisions) == [], "the decision took effect without its audit line"


def test_request_the_hook_stopped_waiting_on_is_not_decided(box, dirs):
    a, _ = box
    requests, decisions = dirs
    put_request(requests)
    (requests / f"{RID}.result.json").write_text("{}")
    with pytest.raises(DecisionRefused, match="no longer waiting") as refused:
        a.decide(RID, True, ADMIN)
    assert refused.value.kind == "not-waiting" and os.listdir(decisions) == []


def test_publish_that_fails_after_the_audit_line_says_so(site, dirs, monkeypatch):
    """The decision's line was written, then the rename failed: the log says it was not
    saved, the page says so with 503, and no decision is left."""
    client, _clock, stream, data_dir = site
    requests, decisions = dirs
    put_request(requests)
    page = client.get("/approvals").text

    def broken(*_a, **_k):
        raise OSError("read-only file system")
    monkeypatch.setattr(approvals.os, "rename", broken)
    r = post_decision(client, RID, "approve", page=page)
    assert r.status_code == 503 and "could not be saved" in r.text
    log = (data_dir / "audit.log").read_text()
    assert f"approval-approve id={RID} by={ADMIN}" in log
    assert f"approval-not-saved id={RID} by={ADMIN}" in log
    assert log.index("approval-approve") < log.index("approval-not-saved")
    assert os.listdir(decisions) == []


def fail_directory_sync(monkeypatch, directory: Path) -> list[int]:
    """Make fsync of ``directory`` fail with EIO, and nothing else (the audit log's own
    syncs go on). Returns the list the failed calls are counted in."""
    real, target, failed = os.fsync, os.stat(directory), []

    def fsync(fd):
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) == (target.st_dev, target.st_ino):
            failed.append(fd)
            raise OSError(errno.EIO, "Input/output error")
        return real(fd)
    monkeypatch.setattr(approvals.os, "fsync", fsync)
    return failed


def test_decision_published_but_not_synced_says_so(box, dirs, monkeypatch):
    """The rename worked and the directory's fsync failed: the decision stands, and decide()
    says it is not yet durable instead of passing it off as synced."""
    a, _ = box
    requests, decisions = dirs
    put_request(requests)
    put_request(requests, OTHER)
    assert a.decide(OTHER, False, ADMIN) is True
    failed = fail_directory_sync(monkeypatch, decisions)
    assert a.decide(RID, True, ADMIN) is False
    assert failed, "the directory was never synced"
    assert json.loads((decisions / f"{RID}.json").read_text())["decision"] == "approve"


def test_page_says_a_decision_not_synced_was_made(site, dirs, monkeypatch):
    """The approver is told the decision took effect but may not survive a power loss (not
    that it was not saved), and the log has the decision followed by approval-not-synced."""
    client, _clock, _stream, data_dir = site
    requests, decisions = dirs
    put_request(requests)
    page = client.get("/approvals").text
    fail_directory_sync(monkeypatch, decisions)
    r = post_decision(client, RID, "approve", page=page)
    assert r.status_code == 200, r.status_code
    assert "saved and takes effect" in r.text and "Nothing was decided" not in r.text
    assert (decisions / f"{RID}.json").exists()
    log = (data_dir / "audit.log").read_text()
    assert f"approval-not-synced id={RID} by={ADMIN}" in log
    assert log.index("approval-approve") < log.index("approval-not-synced")
    assert "approval-not-saved" not in log


def test_each_refusal_is_logged_with_its_reason(site, dirs):
    client, _clock, stream, _data = site
    requests, decisions = dirs
    put_request(requests)
    page = client.get("/approvals").text
    put_request(requests, summary="rewritten")
    assert post_decision(client, RID, "approve", page=page).status_code == 409
    assert "approval-refused reason=changed" in stream.getvalue()
    assert post_decision(client, RID, "approve", page=page, sha="zz").status_code == 400
    assert "approval-refused reason=malformed" in stream.getvalue()
    decisions.chmod(0o500)
    try:
        fresh = client.get("/approvals").text
        assert post_decision(client, RID, "approve", page=fresh).status_code == 503
    finally:
        decisions.chmod(0o750)
    assert "approval-refused reason=not-saved" in stream.getvalue()
    assert os.listdir(decisions) == []


def test_audit_store_failure_leaves_no_decision_and_answers_503(site, dirs, monkeypatch):
    """The real audit failure is StoreError (not an OSError): the decision is removed and
    the page says it was not recorded."""
    from bphome.audit import Audit
    from bphome.store import StoreError
    client, _clock, _stream, _data = site
    requests, decisions = dirs
    put_request(requests)
    page = client.get("/approvals").text

    def refuse(self, event, *a, **k):
        if event.startswith("approval-approve"):
            raise StoreError("audit.log cannot be appended to")
        return ""
    monkeypatch.setattr(Audit, "write", refuse)
    r = post_decision(client, RID, "approve", page=page)
    assert r.status_code == 503 and "could not be recorded" in r.text
    assert os.listdir(decisions) == []


def test_expired_request_is_not_decided(box, dirs):
    a, clock = box
    put_request(dirs[0], expires=NOW + 10)
    clock.t = NOW + 11
    with pytest.raises(DecisionRefused, match="no longer waiting"):
        a.decide(RID, True, ADMIN)


def test_sweep_removes_only_temporary_files(box, dirs):
    a, _ = box
    _, decisions = dirs
    (decisions / f".{RID}.0011223344556677.tmp").write_text("x")
    (decisions / f"{RID}.json").write_text("{}")
    a.sweep()
    assert os.listdir(decisions) == [f"{RID}.json"]


# --- the routes -------------------------------------------------------------------------------


def test_decide_needs_the_session_its_token_and_this_origin(site, dirs):
    client, _clock, stream, _data = site
    requests, decisions = dirs
    put_request(requests)
    page = client.get("/approvals").text
    token = CSRF.search(page).group(1)
    other = TestClient(client.app, base_url=ORIGIN)            # no session
    r = other.post("/approvals/decide", data={"csrf": token, "id": RID, "sha": "0" * 64,
                                              "decision": "approve"},
                   headers={"origin": ORIGIN}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"
    assert post_decision(client, RID, "approve", page=page,
                         origin="http://evil.example").status_code == 403
    assert post_decision(client, RID, "approve", page=page, token="x" * 43).status_code == 403
    assert post_decision(client, RID, "maybe", page=page).status_code == 400
    assert os.listdir(decisions) == []
    log = stream.getvalue()
    assert log.count("approval-refused reason=csrf") == 2
    assert log.count("approval-refused reason=malformed") == 1
    # A form with an extra field is refused too.
    r = client.post("/approvals/decide", data={"csrf": token, "id": RID, "sha": "0" * 64,
                                               "decision": "approve", "by": "someone"},
                    headers={"origin": ORIGIN}, follow_redirects=False)
    assert r.status_code == 403 and os.listdir(decisions) == []  # malformed, as every form


def test_stale_decision_says_why(site, dirs):
    client = site[0]
    requests, _ = dirs
    put_request(requests)
    page = client.get("/approvals").text
    put_request(requests, summary="rewritten")
    r = post_decision(client, RID, "approve", page=page)
    assert r.status_code == 409 and "changed after it was shown" in r.text


def test_event_stream_sends_each_change_and_ends(site, dirs, monkeypatch):
    client = site[0]
    requests, _ = dirs
    monkeypatch.setattr(home_app, "STREAM_SECONDS", 1.2)
    monkeypatch.setattr(home_app, "STREAM_POLL_S", 0.1)

    def later():
        time.sleep(0.4)
        put_request(requests)
    threading.Thread(target=later, daemon=True).start()
    started = time.time()
    with client.stream("GET", "/approvals/events",
                       headers={"accept": "text/event-stream"}) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    assert time.time() - started < 10, "the stream did not end"
    assert body.startswith(f"retry: {home_app.RETRY_MS}\n\n")
    events = [json.loads(chunk.split("data: ", 1)[1]) for chunk in body.split("\n\n")
              if chunk.startswith("event: pending")]
    assert events[0] == [] and [r["id"] for r in events[-1]] == [RID]


def test_event_stream_needs_a_session(site):
    other = TestClient(site[0].app, base_url=ORIGIN)
    r = other.get("/approvals/events", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"


def test_the_routes_ask_for_the_session_themselves(site, dirs, monkeypatch):
    """Behind a gate that lets everything pass, the routes still refuse a request without a
    session (never trust one check)."""
    from bphome import gate as gate_module
    client = site[0]
    put_request(dirs[0])
    token = CSRF.search(client.get("/approvals").text).group(1)
    monkeypatch.setattr(gate_module.GateMiddleware, "redirect", lambda self, scope: None)
    other = TestClient(client.app, base_url=ORIGIN)
    r = other.get("/approvals/events", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"
    r = other.post("/approvals/decide", data={"csrf": token, "id": RID, "sha": "0" * 64,
                                              "decision": "approve"},
                   headers={"origin": ORIGIN}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"
    assert os.listdir(dirs[1]) == []


def test_live_list_script_builds_text_never_markup():
    js = (Path(home_app.STATIC_DIR) / "approvals.js").read_text()
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", js, flags=re.S)
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                   "new Function", "fetch(", "XMLHttpRequest", "http:", "https:", "WebSocket"):
        assert banned not in code, banned
    assert 'new window.EventSource("/approvals/events")' in code
    assert "textContent" in code


def test_the_volume_is_written_by_the_home_app_only():
    """The decisions volume: bphome writes it at /data/approvals/decisions, as 7108:7108
    0750; the init image's tables and the -python-services image agree."""
    root = Path(home_app.__file__).resolve().parents[2]
    owners = (root / "images/init/rootfs/opt/bp/etc/volume-owners").read_text().split("\n")
    assert "approval-decisions 7108 7108 0750" in owners
    assert "/mnt/volumes/approval-decisions" in \
        (root / "images/init/rootfs/opt/bp/etc/volume-mounts").read_text().split("\n")
    dockerfile = (root / "images/python-services/Dockerfile").read_text()
    assert ("RUN mkdir -p /data/approvals/decisions && chown 7108:7108 /data/approvals/decisions "
            "\\\n && chmod 0750 /data/approvals/decisions\n") in dockerfile
    source = Path(approvals.__file__).read_text()   # conftest.py moves the constants in tests
    assert 'DECISIONS_DIR = "/data/approvals/decisions"' in source
    assert 'REQUESTS_DIR = "/data/approvals/requests"' in source
    assert "environ" not in source


# --- the Decided list ------------------------------------------------------------------------


def decided_of(page: str) -> list[tuple[str, str]]:
    part = re.search(r'<section class="panel view c5" data-panel="decided">.*?</section>', page,
                     re.S).group(0)
    return re.findall(r'<li data-outcome="([a-z]+)">(.*?)</li>', part, re.S)


def test_the_page_lists_what_was_decided_and_what_expired_newest_first(site, dirs):
    client, clock, _, _ = site
    requests, _ = dirs
    put_request(requests, "1" * 32, tool="Bash", summary="git push origin main",
                created=NOW - 900, expires=NOW - 600)
    assert [o for o, _ in decided_of(client.get("/approvals").text)] == ["expired"]
    put_request(requests)
    post_decision(client, RID, "approve")
    clock.t += 60
    put_request(requests, OTHER, summary="Mail <b>two</b>")
    post_decision(client, OTHER, "deny")
    rows = decided_of(client.get("/approvals").text)
    assert [o for o, _ in rows] == ["deny", "approve", "expired"]
    assert "Denied" in rows[0][1] and "Mail &lt;b&gt;two&lt;/b&gt;" in rows[0][1]
    assert "An agent wants to send an email with Gmail" in rows[1][1] and "Approved" in rows[1][1]
    assert "Expired" in rows[2][1] and "git push origin main" in rows[2][1]
    assert iso(NOW + 60)[:10] in rows[0][1] and iso(NOW + 60)[11:16] in rows[0][1]
    assert not any("<form" in body or "<b>two" in body for _, body in rows)


def test_nothing_decided_says_so(site):
    assert "Nothing decided yet" in site[0].get("/approvals").text


def test_a_waiting_request_is_not_in_the_decided_list(box, dirs):
    a, _ = box
    put_request(dirs[0])
    assert a.decided() == ([], True)


def test_a_request_rewritten_after_its_decision_does_not_lend_it_its_words(box, dirs):
    a, _ = box
    requests, _ = dirs
    put_request(requests)
    a.decide(RID, True, ADMIN)
    put_request(requests, summary="something harmless")
    [row], _ = a.decided()
    assert (row.outcome, row.summary) == ("approve", "") and "changed" in row.plain
    (requests / f"{RID}.json").unlink()
    [row], _ = a.decided()
    assert (row.outcome, row.summary) == ("approve", "") and "no longer" in row.plain


@pytest.mark.parametrize("result, outcome", [
    (None, "expired"), ({"outcome": "expired", "winner": "none"}, "expired"),
    ({"outcome": "approved", "winner": "telegram"}, "elsewhere"),
    ({"outcome": "denied", "winner": "web"}, "elsewhere"), ([1], "elsewhere"),
    (b"\xff not json", "elsewhere")])
def test_a_request_answered_by_another_approver_is_not_called_expired(box, dirs, result, outcome):
    """The hook can take another approver's answer; it leaves no decision here, only the
    hook's own <id>.result.json, which the workspace writes: enough not to say "expired",
    never enough to say who approved."""
    a, _ = box
    requests, _ = dirs
    put_request(requests, expires=NOW - 10)
    if result is not None:
        (requests / f"{RID}.result.json").write_bytes(
            result if isinstance(result, bytes) else json.dumps(result).encode())
    assert [r.outcome for r in a.decided()[0]] == [outcome]


def test_a_request_answered_elsewhere_before_it_lapsed_is_listed(box, dirs):
    a, _ = box
    requests, _ = dirs
    put_request(requests)
    (requests / f"{RID}.result.json").write_text(json.dumps(
        {"outcome": "approved", "winner": "telegram", "finished": iso(NOW - 2)}))
    [row], _ = a.decided()
    assert (row.outcome, row.at) == ("elsewhere", NOW - 2)


def test_the_decided_list_is_bounded_and_forged_requests_do_not_push_decisions_off(
        box, dirs, monkeypatch):
    a, clock = box
    requests, _ = dirs
    for i in range(3):
        put_request(requests, f"{i:032x}")
        a.decide(f"{i:032x}", True, ADMIN)
    for i in range(3, 40):
        put_request(requests, f"{i:032x}", expires=NOW - 1)
    rows, whole = a.decided()
    assert whole and [r.outcome for r in rows].count("approve") == 3
    assert [r.outcome for r in rows].count("expired") == approvals.MAX_LAPSED
    monkeypatch.setattr(approvals, "MAX_SCANNED", 5)
    assert a.decided()[1] is False


def test_the_decided_list_reads_only_well_formed_decisions_and_regular_files(box, dirs):
    a, _ = box
    requests, decisions = dirs
    requests.mkdir(parents=True)
    for i, text in enumerate(("{}", "not json", "[1]", json.dumps(
            {"id": "3" * 32, "decision": "maybe", "decided": iso(NOW)}), "[" * 4000)):
        (decisions / (str(i) * 32 + ".json")).write_text(text)
    (decisions / f"prd-{RID}.json").write_text("{}")
    os.mkfifo(requests / ("a" * 32 + ".json"))
    os.symlink("/etc/hosts", requests / ("b" * 32 + ".json"))
    assert a.decided() == ([], True)
    assert Approvals("/nonexistent/r", "/nonexistent/d", clock=Clock(NOW)).decided() == ([], True)


def test_a_long_request_is_shortened_in_the_decided_list(box, dirs):
    a, _ = box
    put_request(dirs[0], summary="word " * 300)
    a.decide(RID, False, ADMIN)
    [row], _ = a.decided()
    assert len(row.summary) <= approvals.DECIDED_CHARS and row.summary.endswith("\u2026")


@pytest.mark.parametrize("decide", [True, False])
def test_a_decided_request_of_several_lines_does_not_read_as_one_command(site, dirs, decide):
    client, clock, _, _ = site
    put_request(dirs[0], tool="Bash", summary="echo ONE\r\n\n  echo <b>TWO</b>\u2028echo 3\n")
    if decide:
        post_decision(client, RID, "approve")
    else:
        clock.t += 400
    [(_, body)] = decided_of(client.get("/approvals").text)
    assert ('<p class="asked">echo ONE\\r \u21b5  \u21b5   echo &lt;b&gt;TWO&lt;/b&gt;\\u2028echo 3</p>'
            in body)


@pytest.mark.parametrize("spoil", [
    lambda f: f.unlink(), lambda f: f.write_bytes(f.read_bytes() + b" "),
    lambda f: f.write_bytes(f.read_bytes() + b" " * approvals.MAX_REQUEST_BYTES),
    lambda f: f.write_bytes(b"not json")], ids=["gone", "changed", "too large", "unreadable"])
def test_one_line_says_that_the_decided_text_cannot_be_shown(box, dirs, spoil):
    a, _ = box
    put_request(dirs[0])
    a.decide(RID, True, ADMIN)
    spoil(dirs[0] / f"{RID}.json")
    [row], _ = a.decided()
    assert (row.plain, row.summary) == (
        "The request's text is no longer there or has changed since the decision", "")


@pytest.mark.parametrize("left", [0, 100])
def test_a_scan_that_runs_out_of_bytes_says_the_list_may_be_incomplete(
        site, box, dirs, monkeypatch, left):
    """Also when a few bytes are left, but not enough for the next file."""
    a, _ = box
    requests, _ = dirs
    put_request(requests, expires=NOW - 1)
    os.utime(requests / f"{RID}.json", (1, 1))   # the oldest file
    newer = [len(put_request(requests, f"{i:032x}")) for i in range(3)]
    monkeypatch.setattr(approvals, "MAX_REQUEST_BYTES", max(newer))
    monkeypatch.setattr(approvals, "MAX_LISTING_BYTES", sum(newer) + left)
    assert a.decided() == ([], False)
    assert "some may be missing here" in site[0].get("/approvals").text
    monkeypatch.setattr(approvals, "MAX_LISTING_BYTES", 10 * sum(newer))
    rows, whole = a.decided()
    assert [r.id for r in rows] == [RID] and whole


def test_a_full_decided_list_is_not_an_incomplete_scan(box, dirs):
    a, _ = box
    for i in range(approvals.MAX_DECIDED + 2):
        put_request(dirs[0], f"{i:032x}")
        a.decide(f"{i:032x}", True, ADMIN)
    for i in range(20, 20 + approvals.MAX_LAPSED + 2):
        put_request(dirs[0], f"{i:032x}", expires=NOW - 1)
    rows, whole = a.decided()
    assert len(rows) == approvals.MAX_DECIDED + approvals.MAX_LAPSED and whole


def test_a_request_that_lapses_while_the_page_is_made_stands_in_one_list(site, dirs, monkeypatch):
    client, clock, _, _ = site
    put_request(dirs[0])
    pending = Approvals.pending

    def then_it_lapses(self):
        found = pending(self)
        clock.t = NOW + 301
        return found

    monkeypatch.setattr(Approvals, "pending", then_it_lapses)
    page = client.get("/approvals").text
    assert f'<li data-id="{RID}">' in page and decided_of(page) == []
    page = client.get("/approvals").text
    assert f'<li data-id="{RID}">' not in page
    assert [o for o, _ in decided_of(page)] == ["expired"]


def test_the_spaces_of_a_decided_command_stay_as_they_were(box, dirs):
    """Two spaces in a file's name are another file. What draws nothing is shown as its code."""
    a, _ = box
    put_request(dirs[0], tool="Bash", summary='cat "July  report.txt"\tx\u200b\nrm  -r  "a  b"')
    a.decide(RID, True, ADMIN)
    [row], _ = a.decided()
    assert row.summary == 'cat "July  report.txt"\tx\\u200b \u21b5 rm  -r  "a  b"'


@pytest.mark.parametrize("which", [0, 1], ids=["requests", "decisions"])
@pytest.mark.parametrize("how", ["not a directory", "no permission"])
def test_a_directory_that_cannot_be_opened_is_an_incomplete_scan(site, box, dirs, which, how):
    """One that does not exist holds nothing (the workspace has not written one yet)."""
    a, _ = box
    there = dirs[which]
    if there.exists():
        there.rmdir()
    assert a.decided() == ([], True)
    if how == "no permission":
        if os.geteuid() == 0:
            pytest.skip("root opens every directory")
        there.mkdir(parents=True, mode=0)
    else:
        there.write_text("")
    try:
        assert a.decided() == ([], False)
        assert "some may be missing here" in site[0].get("/approvals").text
    finally:
        there.chmod(0o700)
