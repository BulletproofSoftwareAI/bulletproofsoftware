"""bp-agent-record: what context-guard (3.10.1) and the governance gates (0.8.0) recorded, as one
small file for the dashboard. The plugins' records here are made up, in the shapes they write,
but for fixtures/governance-0.8.0.json, which governance itself wrote ("made" in it says how). The
home app's side of the file is tests/unit/test_bphome_agentrecord.py.
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = REPO_ROOT / "images/workspace/rootfs/opt/bp/libexec/bp-agent-record"
NOW = 1_796_040_000.0  # 2026-11-30T12:00:00Z
SID = "5f0c2f1e-1111-4222-8333-944455566677"
REAL = json.loads((REPO_ROOT / "tests/unit/fixtures/governance-0.8.0.json").read_text())
PRIVATE = "PRIVATE-TEXT-THAT-MUST-STAY"
ADMIN = "EXAMPLE-admin-id-22chr"
TABLE = """CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT,
 timestamp TEXT NOT NULL, audit_session_id TEXT, event_type TEXT NOT NULL, agent_id TEXT,
 tool_name TEXT, detail TEXT, outcome TEXT)"""


def load():
    loader = importlib.machinery.SourceFileLoader("bp_agent_record", str(PROGRAM))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


@pytest.fixture
def ar():
    return load()


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def clock(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def session(root: Path, sid: str = SID, at: float = NOW - 60, *, raw=None, effective=None,
            level: str | None = None, calls: int = 0, saved: str | None = None) -> Path:
    d = root / "sessions" / sid
    d.mkdir(parents=True)
    raw = {"model": {"display_name": "Example Model"}, "session_id": sid, "prompt": PRIVATE,
           "workspace": {"project_dir": f"/work/shop/{PRIVATE}"}} if raw is None else raw
    effective = {"remaining_percentage": 38, "used_percentage": 62, "effective_window": 167000,
                 "tokens": 103540} if effective is None else effective
    (d / "raw").write_text(raw if isinstance(raw, str) else json.dumps(raw))
    (d / "effective").write_text(
        effective if isinstance(effective, str) else json.dumps(effective))
    if level is not None:
        (d / "notified").write_text(level)
    if calls:
        (d / "calls").write_text("." * calls)
    if saved is not None:
        (d / "session-state.md").write_text(saved)
    for path in d.iterdir():
        os.utime(path, (at, at))
    return d


def store(root: Path, rows) -> Path:
    """An audit store with ROWS of (age in seconds, event type, tool, outcome, detail)."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "audit.db"
    db = sqlite3.connect(path)
    db.execute(TABLE)
    db.executemany("INSERT INTO audit_events (timestamp, event_type, tool_name, outcome, detail, "
                   "audit_session_id) VALUES (?, ?, ?, ?, ?, ?)",
                   [(iso(NOW - before), kind, tool, outcome,
                     detail if isinstance(detail, str) else json.dumps(detail), SID)
                    for before, kind, tool, outcome, detail in rows])
    db.commit()
    db.close()
    return path


def policy(action: str, reason: str) -> dict:
    return {"hook": "pre_tool_check", "action": action, "reason": reason}


def install_log(root: Path, *rows) -> Path:
    path = root / "logs" / "install-gate.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))
    return path


def real_records(root: Path) -> tuple[float, str, str]:
    """What governance wrote, put back: a time just after it, its folder and the approver's log."""
    path = store(root, [])
    db = sqlite3.connect(path)
    db.executemany("INSERT INTO audit_events (timestamp, event_type, tool_name, outcome, detail) "
                   "VALUES (:timestamp, :event_type, :tool_name, :outcome, :detail)",
                   [{**r, "detail": json.dumps(r["detail"])} for r in REAL["audit_events"]])
    db.commit()
    db.close()
    install_log(root, *REAL["install_log"])
    asked = root / "audit.jsonl"
    asked.write_text("".join(json.dumps(r) + "\n" for r in REAL["requests_audit"]))
    return load().seconds(REAL["audit_events"][-1]["timestamp"]) + 5, str(root), str(asked)


# --- context-guard ------------------------------------------------------------------------


def test_a_session_is_its_figures_and_nothing_it_said(ar, tmp_path):
    session(tmp_path, level="2", calls=45, saved=PRIVATE)
    doc = ar.context(str(tmp_path))
    (s,) = doc["sessions"]
    assert re.fullmatch(r"[0-9a-f]{8}", s.pop("id"))
    assert s == {"at": iso(NOW - 60), "folder": "shop", "model": "Example Model", "used": 62,
                 "left": 38, "to_compaction": 18, "window": 167000, "tokens": 103540, "level": 2, "calls": 45,
                 "saved": iso(NOW - 60)}
    assert doc["state"] == "read" and doc["warnings"] == doc["compactions"] == []
    assert PRIVATE not in json.dumps(doc) and SID not in json.dumps(doc)


@pytest.mark.parametrize("effective", [
    {"remaining_percentage": -1, "used_percentage": -1, "effective_window": -1, "tokens": -1},
    {"remaining_percentage": "38", "used_percentage": 101, "effective_window": True,
     "tokens": 1.5}, "[]", "{", "[" * 4000])
def test_a_figure_that_is_not_known_is_none_never_a_number(ar, tmp_path, effective):
    session(tmp_path, effective=effective, raw="{")
    (s,) = ar.context(str(tmp_path))["sessions"]
    assert [s[k] for k in ("used", "left", "to_compaction", "window", "tokens", "model", "folder",
                           "calls", "saved")] == [None] * 9
    assert s["level"] == 0


# What context-guard 3.10.1's own statusline.sh works out (its DISTANCE) for the same records.
@pytest.mark.parametrize("left, window, log, want", [
    (8, 400_000, [], 0), (38, 400_000, [], 30), (38, 967_000, [], 35), (38, None, [], 22),
    (60, 60_000, [], 10), (38, 400_000, ["remaining=4 model=M window=400K thread=main",
                                         "remaining=7 model=M window=400K thread=main"], 33),
    (38, 400_000, ["remaining=4 model=M window=400K thread=subagent",
                   "remaining=4 model=M window=1M thread=main",
                   "remaining=94 model=M window=400K thread=main",
                   "remaining=unknown model=M window=400K thread=main"], 30),
    (38, 400_000, ["remaining=20 model=M window=400K thread=main"]
     + ["remaining=2 model=M window=400K thread=main"] * 10, 36)])
def test_to_compaction_is_context_guards_own_distance(ar, tmp_path, left, window, log, want):
    session(tmp_path, effective={"remaining_percentage": left, "used_percentage": 100 - left,
                                 "effective_window": window or -1, "tokens": -1})
    (tmp_path / "compaction.log").write_text(
        "".join(f"[{clock(NOW)}] [{SID}] {row}\n" for row in log))
    assert ar.context(str(tmp_path))["sessions"][0]["to_compaction"] == want


def test_only_a_folder_under_work_is_named(ar, tmp_path):
    session(tmp_path, raw={"cwd": "/home/someone/private"})
    assert ar.context(str(tmp_path))["sessions"][0]["folder"] is None


def test_the_newest_sessions_are_kept_and_links_are_not_followed(ar, tmp_path):
    root, other = tmp_path / "state", tmp_path / "other"
    for n in range(15):
        session(root, f"s{n:02d}", at=NOW - n * 60)
    d = session(other, "elsewhere", at=NOW)
    (root / "sessions" / "linked").symlink_to(d, target_is_directory=True)
    (root / "sessions" / "s00" / "effective").unlink()
    (root / "sessions" / "s00" / "effective").symlink_to(d / "effective")
    got = ar.context(str(root))["sessions"]
    assert [s["at"] for s in got] == [iso(NOW - n * 60) for n in range(12)]
    assert got[0]["left"] is None and got[1]["left"] == 38


def test_a_session_folder_that_vanishes_meanwhile_leaves_the_others(ar, tmp_path, monkeypatch):
    for n in range(3):
        session(tmp_path, f"s{n}", at=NOW - n * 60)
    scandir = os.scandir

    class Vanished:
        name = "s1"

        def is_dir(self, **_):
            return True

        def stat(self, **_):
            raise FileNotFoundError(self.name)

    @contextlib.contextmanager
    def scan(path):
        with scandir(path) as entries:
            yield [Vanished() if e.name == "s1" else e for e in entries]

    monkeypatch.setattr(ar.os, "scandir", scan)
    got = ar.context(str(tmp_path))
    assert got["state"] == "read"
    assert [s["at"] for s in got["sessions"]] == [iso(NOW), iso(NOW - 120)]


def test_warnings_and_compactions_are_read_and_a_compaction_is_listed_once(ar, tmp_path):
    at = NOW - 600
    (tmp_path / "warnings.log.1").write_text(
        f"[{clock(at - 900)}] [{SID}] tier=1 trigger=new-escalation chars=210 call=12 "
        "ctx=118000 model=Example Model (167K window)\n")
    (tmp_path / "warnings.log").write_text(
        f"[{clock(at - 300)}] [{SID}] tier=4 trigger=unsaved-reminder chars=90 call=80 ctx=0 "
        "model=Example Model (167K window)\n"
        f"[{clock(at - 200)}] [{SID}] tier=0 trigger=session-start chars=90 call=80 \n"
        f"[{clock(at)}] [{SID}] tier=0 trigger=compaction chars=0 call=81 saved=yes "
        "state_chars=900\nnot a line of the log\n")
    (tmp_path / "compaction.log").write_text(
        f"[{clock(at + 1)}] [{SID}] remaining=2 model=Example Model window=167K thread=main\n")
    (tmp_path / "compaction-skipped.log").write_text(
        f"[{clock(at + 60)}] [{SID}] remaining=unknown model=Example Model window=unknown "
        "thread=main reason=non-auto-compaction\n")
    doc = ar.context(str(tmp_path))
    name = ar.short(SID)
    assert doc["warnings"] == [
        {"at": iso(at - 300), "id": name, "level": 4, "trigger": "unsaved-reminder",
         "tokens": None, "model": "Example Model"},
        {"at": iso(at - 900), "id": name, "level": 1, "trigger": "new-escalation",
         "tokens": 118000, "model": "Example Model"}]
    assert doc["compactions"] == [
        {"at": iso(at + 60), "id": name, "kind": "other", "model": "Example Model",
         "window": "unknown", "left": None, "saved": None},
        {"at": iso(at + 1), "id": name, "kind": "auto", "model": "Example Model",
         "window": "167K", "left": 2, "saved": True}]


def test_a_log_that_is_no_file_is_said_and_only_the_end_of_a_long_one_is_read(ar, tmp_path):
    row = f"[{clock(NOW)}] [{SID}] remaining=2 model=M window=167K thread=main\n"
    (tmp_path / "compaction.log").write_text("x" * (ar.TAIL + 10) + "\n" + row)
    os.mkfifo(tmp_path / "warnings.log")
    doc = ar.context(str(tmp_path))
    assert doc["state"] == "partly" and len(doc["compactions"]) == 1


def test_no_context_guard_state_is_none(ar, tmp_path):
    assert ar.context(str(tmp_path / "missing")) == {"state": "none"}


# --- the gates ----------------------------------------------------------------------------


def test_each_verdict_is_listed_once_with_its_gate_tool_and_reason(ar, tmp_path):
    store(tmp_path, [
        (90, "tool_invoked", "Read", "allow", {}),
        (90, "decision", "Read", "allow", policy("allow", "")),
        (80, "policy_deny", "Bash", "deny", {"deny_reason": "tier"}),
        (80, "refusal", "Bash", "deny", policy("deny", "Tool not in agent's permitted_tools")),
        (70, "gate_verdict", "mcp__mail__send", "deny",
         {"gate": "approval_gate", "action": "deny", "gated": False, "reason": PRIVATE}),
        (60, "refusal", "Write", "deny",
         {"hook_event": "PermissionDenied", "reason": f"the command {PRIVATE} is refused"}),
        (50, "refusal", "Odd", "maybe", policy("deny", "no such outcome"))])
    install_log(tmp_path,
                {"at": iso(NOW - 40), "event": "refused", "ecosystem": "npm",
                 "reason": "npm:left-pad@9.9.9 was published 0.2 days ago; the gate lets through "
                           "only what is at least 14 days old; no approver is configured here",
                 "name": "left-pad", "version": "9.9.9"},
                {"at": iso(NOW - 30), "event": "approval-requested", "reason": "waits",
                 "request": "ab12cd34"},
                {"at": iso(NOW - 20), "event": "approved", "request": "ab12cd34",
                 "reason": f"approved in the home app by {ADMIN} (request ab12cd34)",
                 "ecosystem": "pypi",
                 "name": "example", "version": "1.0"},
                "not json", ["a", "list"], {"at": iso(NOW), "event": ["refused"]})
    doc = ar.gates(NOW, str(tmp_path))
    assert [(r["gate"], r["tool"], r["reason"], r["request"]) for r in doc["refused"]] == [
        ("install_gate", "npm left-pad 9.9.9",
         "Published 0.2 days ago; the gate waits until 14 days have passed.", False),
        ("claude_code", "Write", ar.OTHER, False),
        ("approval_gate", "mcp__mail__send", None, False),
        ("pre_tool_check", "Bash", "The agent's manifest does not permit this tool.", False)]
    assert [(r["gate"], r["tool"], r["reason"]) for r in doc["allowed"]] == [
        ("install_gate", "pypi example 1.0", "Approved on the dashboard."),
        ("pre_tool_check", "Read", None)]
    assert doc["day"] == [
        {"gate": "install_gate", "allowed": 1, "refused": 1},
        {"gate": "pre_tool_check", "allowed": 1, "refused": 1},
        {"gate": "approval_gate", "allowed": 0, "refused": 1},
        {"gate": "claude_code", "allowed": 0, "refused": 1}]
    assert doc["audit"] == doc["installs"] == "read" and doc["whole"] is True
    assert not any(t in json.dumps(doc) for t in (PRIVATE, ADMIN, SID))


def test_the_day_is_the_last_24_hours_and_says_when_it_is_not_whole(ar, tmp_path):
    old = [(90_000, "decision", "Read", "allow", policy("allow", ""))]
    new = [(100 - n, "decision", "Read", "allow", policy("allow", "")) for n in range(30)]
    store(tmp_path, old + new)
    doc = ar.gates(NOW, str(tmp_path))
    assert doc["day"][0]["allowed"] == 30 and doc["whole"] is True
    ar.ROWS = 30      # the old row is left out: what is counted begins within the day
    doc = ar.gates(NOW, str(tmp_path))
    assert doc["day"][0]["allowed"] == 30 and doc["whole"] is False
    ar.ROWS = 10
    assert ar.gates(NOW, str(tmp_path))["day"][0]["allowed"] == 10
    assert len(doc["allowed"]) == ar.SHOWN_ALLOWED


def test_the_gates_that_are_left_out_are_counted(ar, tmp_path):
    rows = [(60, "decision", "Bash", "deny", {"hook": f"gate{n}"}) for n in range(ar.MAX_GATES)]
    store(tmp_path / "all", rows)
    assert ar.gates(NOW, str(tmp_path / "all"))["gates_left_out"] == 0
    store(tmp_path / "more", rows + [(60, "decision", "Bash", "deny", {"hook": h}) for h in "xy"])
    doc = ar.gates(NOW, str(tmp_path / "more"))
    assert len(doc["day"]) == ar.MAX_GATES and doc["gates_left_out"] == 2


def test_a_store_that_is_missing_broken_or_too_slow_is_said(ar, tmp_path):
    assert ar.gates(NOW, str(tmp_path))["audit"] == "none"
    assert ar.gates(NOW, str(tmp_path))["installs"] == "none"
    (tmp_path / "audit.db").write_text("no database " * 200)
    os.makedirs(tmp_path / "logs" / "install-gate.log")
    doc = ar.gates(NOW, str(tmp_path))
    assert doc["audit"] == doc["installs"] == "unreadable" and doc["day"] == []
    slow = tmp_path / "slow"
    store(slow, [(9, "decision", "Read", "allow", policy("allow", ""))] * 5000)
    ar.QUERY_S = -1
    assert ar.audit(str(slow / "audit.db"))["state"] == "unreadable"


def test_the_store_is_only_read_also_while_it_is_written(ar, tmp_path):
    path = store(tmp_path, [(9, "decision", "Read", "allow", policy("allow", ""))])
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT INTO audit_events (timestamp, event_type, outcome) VALUES ('x','y','z')")
    assert len(ar.audit(str(path))["rows"]) == 1
    db.execute("ROLLBACK")
    db.close()


def test_only_the_verdicts_on_a_request_are_marked_as_one(ar, tmp_path):
    """Governance's own rows: no channel, two tries to write an approval, a request denied, one
    approved, one that nobody answered, and no channel again a second later."""
    mail = "mcp__claude_ai_Gmail__send_message"
    doc = ar.gates(*real_records(tmp_path))
    got = sorted((r["at"], r["tool"], r["allowed"], r["request"])
                 for r in doc["refused"] + doc["allowed"] if r["gate"] == "approval_gate")
    assert {g[1:] for g in got[:3]} == {   # in the same second
        (mail, False, False), ("Write", False, False), ("Bash", False, False)}
    assert [g[1:] for g in got[3:]] == [
        (mail, False, True), (mail, True, True), (mail, False, True), (mail, False, False)]
    # Without the approver's log nothing is taken for a request.
    now = ar.seconds(REAL["audit_events"][-1]["timestamp"])
    doc = ar.gates(now, str(tmp_path), str(tmp_path / "missing"))
    assert not any(r["request"] for r in doc["refused"] if r["gate"] == "approval_gate")


def test_no_word_of_a_command_is_in_the_record(ar, tmp_path):
    """The install gate's own log of six commands and four packages, and a refusal of Claude
    Code's own, whose words quote the command."""
    doc = ar.gates(*real_records(tmp_path))
    kept = [(r["tool"], r["reason"]) for r in doc["refused"] + doc["allowed"]
            if r["gate"] in ("install_gate", "claude_code")]
    named = "It names an install tool, and only the exact form of pip install passes without a person."
    assert sorted(kept, key=str) == sorted([(None, named)] * 5 + [
        (None, "The gate could not read the command plainly."), ("Bash", ar.OTHER),
        ("pypi young 1.0", "Published 1.5 days ago; the gate waits until 14 days have passed."),
        ("pypi missing 1.0", "The registry does not have it."),
        ("pypi unlisted 1.0", "It is neither in the gate's lock nor on its allow-list."),
        ("pypi unlisted 1.0", "The registry's record of it passed the gate's checks.")], key=str)
    text = json.dumps(REAL)
    assert "private note" in text and "mysql" in text, "the fixture quotes commands"
    assert not any(word in json.dumps(doc) for word in ("private note", "mysql", "npm", "--"))


@pytest.mark.parametrize("given, want", [
    ("Agent 'my private note' not in permitted delegations",
     "This agent may not hand a task to that one."),
    ("Delegation breadth limit reached (5/5)", "The limit of tasks handed on is reached (5 of 5)."),
    (f"password={PRIVATE}: pypi:x==1 is yanked", None), (f"verified {PRIVATE}", None),
    (f"pypi:{PRIVATE} my note was published 1.0 days ago", None)])
def test_a_reason_is_said_in_fixed_words_or_not_at_all(ar, given, want):
    assert ar.reason(given) == (want or ar.OTHER)
    assert ar.reason("") is None and ar.reason(7) is None


@pytest.mark.parametrize("change, want", [
    ({}, "npm @scope/left-pad 1.0"), ({"version": None}, "npm @scope/left-pad"),
    ({"version": f"1 {PRIVATE}"}, "npm @scope/left-pad"), ({"name": f"a {PRIVATE}"}, None),
    ({"name": f"../{PRIVATE}"}, None), ({"ecosystem": PRIVATE}, None), ({"name": ["x"]}, None)])
def test_a_package_is_named_only_when_its_parts_are_sound(ar, change, want):
    assert ar.package({"ecosystem": "npm", "name": "@scope/left-pad", "version": "1.0",
                       **change}) == want


def test_a_refusal_by_a_person_is_said_without_who_or_what(ar, tmp_path):
    install_log(tmp_path, {"at": iso(NOW), "event": "approver-denied", "request": "ab12cd34",
                           "reason": f"the command mentions `pip`; denied by {ADMIN}"})
    (row,) = ar.gates(NOW, str(tmp_path))["refused"]
    assert (row["reason"], row["request"]) == (ar.DENIED, True)


# --- the file and the program --------------------------------------------------------------


def test_the_record_is_replaced_whole_for_bps_group_and_stays_small(ar, tmp_path):
    ar.CONTEXT, ar.GOVERNANCE = str(tmp_path / "cg"), str(tmp_path / "gov")
    for n in range(20):
        session(tmp_path / "cg", f"s{n}", raw={"model": {"display_name": "\u6f22" * 500}})
    store(tmp_path / "gov", [(n, "refusal", "\u6f22" * 500, "deny", policy("deny", "\u6f22" * 900))
                             for n in range(200)])
    ar.context.__defaults__ = (ar.CONTEXT,)
    ar.gates.__defaults__ = (ar.GOVERNANCE, str(tmp_path / "asked"))
    out = tmp_path / "requests"
    out.mkdir()
    path = out / "agent-record.json"
    path.write_text("old")
    before = os.umask(0o077)      # the program's own (main)
    try:
        ar.replace(str(path), ar.record(NOW))
    finally:
        os.umask(before)
    doc = json.loads(path.read_bytes())
    assert doc["format"] == ar.FORMAT and doc["written"] == iso(NOW)
    assert len(doc["gates"]["refused"]) == 40 and len(doc["context"]["sessions"]) == 12
    assert stat.S_IMODE(path.stat().st_mode) == 0o640 and os.listdir(out) == [path.name]
    assert path.stat().st_size < 256 * 1024, "the home app reads no more (agentrecord.py)"


def test_nothing_beside_the_record_can_block_its_writer(ar, tmp_path, monkeypatch):
    path = tmp_path / "agent-record.json"
    monkeypatch.setattr(ar.secrets, "token_hex", lambda n: "0" * 2 * n)
    planted = f"{path}.{'0' * 16}.new"
    os.mkfifo(f"{path}.new")
    os.mkfifo(planted)
    child = os.fork()
    if child == 0:
        with open(os.devnull, "wb"):
            try:
                ar.replace(str(path), b"{}")
            except FileExistsError:
                os._exit(3)
            os._exit(0)
    until = time.monotonic() + 10
    while not (done := os.waitpid(child, os.WNOHANG))[0]:
        if time.monotonic() > until:
            os.kill(child, 9)
            os.waitpid(child, 0)
            pytest.fail("the writer waits on what was there")
        time.sleep(0.02)
    assert os.waitstatus_to_exitcode(done[1]) == 3
    ar.sweep(str(path))
    ar.replace(str(path), b"{}")
    assert path.read_bytes() == b"{}" and not os.path.lexists(planted)


def test_no_temporary_file_is_left(ar, tmp_path):
    path = tmp_path / "agent-record.json"
    path.mkdir()                                    # the rename fails
    for _ in range(3):
        with pytest.raises(OSError):
            ar.replace(str(path), b"{}")
    assert os.listdir(tmp_path) == [path.name]
    other = tmp_path / f"{path.name}.notes.new"
    for name in (f"{path.name}.{'a1' * 8}.new", f"{path.name}.{'b2' * 8}.new", other.name):
        (tmp_path / name).write_text("half")
    ar.sweep(str(path))
    assert sorted(os.listdir(tmp_path)) == [path.name, other.name]


def test_the_program_takes_no_argument_and_is_run_isolated():
    assert PROGRAM.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert os.access(PROGRAM, os.X_OK)
    done = subprocess.run([sys.executable, "-I", str(PROGRAM), "--anything"], timeout=20,
                          capture_output=True, text=True)
    assert done.returncode == 2 and "takes no argument" in done.stderr


def test_a_reader_that_ends_is_started_again_and_a_second_program_is_not(ar, tmp_path):
    """In a process of its own: supervise forks. One worker is killed, one fails, one finds
    the program running already."""
    count = tmp_path / "count"
    code = f"""
import importlib.machinery, importlib.util, os, signal, sys
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("r", {str(PROGRAM)!r})
r = importlib.util.module_from_spec(importlib.util.spec_from_loader("r", loader))
loader.exec_module(r)
def work():
    with open({str(count)!r}, "a") as f:
        f.write("x")
    n = os.path.getsize({str(count)!r})
    if n == 1:
        os.kill(os.getpid(), signal.SIGKILL)
    if n == 2:
        raise ValueError("{PRIVATE}")
    return r.RUNNING
sys.exit(r.supervise(work, 0.01))
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    assert done.returncode == 1 and count.read_text() == "xxx"
    assert done.stderr.count("starting it again") == 2
    assert "ValueError" in done.stderr and PRIVATE not in done.stderr


def test_a_round_that_cannot_write_says_so_once_and_goes_on(ar, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ar, "LOCK", str(tmp_path / "lock"))
    monkeypatch.setattr(ar, "RECORD", str(tmp_path / "missing" / "agent-record.json"))
    monkeypatch.setattr(ar, "record", lambda now: b"{}")
    swept = []
    monkeypatch.setattr(ar, "sweep", swept.append)
    rounds = []

    def pause(_seconds):
        rounds.append(1)
        if len(rounds) == 2:
            (tmp_path / "missing").mkdir()
        if len(rounds) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(ar.time, "sleep", pause)
    with pytest.raises(KeyboardInterrupt):
        ar.work()
    assert swept == [ar.RECORD], "what a killed writer left goes at the start"
    said = capsys.readouterr().err
    assert said.count("cannot write its record") == 1 and said.count("being written again") == 1
    assert (tmp_path / "missing" / "agent-record.json").read_bytes() == b"{}"
