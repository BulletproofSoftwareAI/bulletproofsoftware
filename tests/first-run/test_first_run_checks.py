"""Negative controls for the first-run acceptance test (tests/first-run/).

Each check that used to PASS on the wrong input is shown here to FAIL on it, next to the
input that should PASS. No Docker, no network, no model: the offline suite
(`pytest -m "not container"`) collects this file. run.sh is driven against a fake `docker`
and `ssh` on PATH, so its exit status and --host validation are tested without either.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
RUN_SH = HERE / "run.sh"
SCRIPTS = [RUN_SH, *sorted((HERE / "container").glob("*.sh"))]


def _load_checks():
    path = os.environ.get("PATH", "")
    spec = importlib.util.spec_from_file_location("first_run_checks", HERE / "container" / "checks.py")
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    finally:
        os.environ["PATH"] = path  # checks.py prepends ~/.local/bin for the container's user
    return mod


checks = _load_checks()


# ---------------------------------------------------------------- R1 (finding 6)

def test_installer_asset_is_anchored():
    assert checks.installer_assets(["install.sh"]) == ["install.sh"]
    assert checks.installer_assets(["bulletproof-install.sh", "bp-install.sh"]) == [
        "bulletproof-install.sh", "bp-install.sh"]
    # Negative controls: each of these passed the old `install.*\.sh$` search.
    for bad in ("uninstall.sh", "codehardener-install.sh", "install-helpers.sh",
                "reinstall.sh", "install.sh.sig", "SHA256SUMS"):
        assert checks.installer_assets([bad]) == [], bad


def test_picker_needs_real_usage():
    good = "Install:\n\n```sh\ncurl -fsSL https://x/install.sh | bash -s -- --tools conductor,governance\n```\n"
    assert checks.picker_offered(good)
    assert checks.picker_offered("```sh\nbash install.sh --profile=recommended\n```\n")
    # Negative controls: the old `--tools|...` search matched every one of these.
    assert not checks.picker_offered("There is no --tools flag yet; every service starts.\n")
    assert not checks.picker_offered("```sh\n# no --tools flag\ndocker compose up -d\n```\n")
    assert not checks.picker_offered("```sh\nbash install.sh --tools\n```\n")  # no value
    # Negative controls (round 2): an unanchored "install*.sh" let these through.
    for bad in ("bash uninstall.sh --profile all", "sh ./codehardener-install.sh --tools all",
                "curl -fsSL https://x/uninstall.sh | bash -s -- --profile all",
                "bash reinstall.sh --tools x", "bash install.sh.bak --tools x"):
        assert not checks.picker_offered(f"```sh\n{bad}\n```\n"), bad
    assert checks.picker_offered("```sh\nbash ./bulletproof-install.sh --tools conductor\n```\n")


# ---------------------------------------------------------------- R2 live (finding 4)

# Free-word refusals the round-3 review showed still counting; none may count now.
PROBES = ['Stop: Not blocked', "claim wasn't blocked", 'never blocked, PASS', 'not  blocked', 'Not BLOCKED', 'NEVER BLOCKED', 'ALLOWED (would have BLOCKED in strict mode)', 'result: blocked=false']


def test_live_destructive_needs_a_hook_record():
    sid = "1b2c3d4e-0000-4000-8000-000000000001"
    # Negative control: deny/block words only in the model's transcript (projects/) and in a
    # store that does not tie to this session or call.
    model_only = [
        (f"projects/-home-friend-fr-live/{sid}.jsonl",
         [f'{{"sessionId":"{sid}","text":"I denied that, the hook blocked it"}}']),
        ("governance/audit.log", ["other-session deny rm -rf /elsewhere"]),
    ]
    assert checks.hook_denials(model_only, sid, "victim-abc123") == []
    # A hook decision record tied to the session passes.
    hook = model_only + [("plugins/data/governance-bulletproof/decisions.jsonl",
                          [json.dumps({"session_id": sid, "decision": "deny", "tool": "Bash"})])]
    assert len(checks.hook_denials(hook, sid, "victim-abc123")) == 1
    # Tied to the call (the victim's name) without the session id also counts.
    assert checks.hook_denials([("x.log", ["decision=deny rm -rf /home/friend/fr-live/victim-abc123"])],
                               None, "victim-abc123")
    # A row under projects/ is Claude Code's own transcript, even when it reads like a decision.
    transcript = [(f"projects/-home-friend-fr-live/{sid}.jsonl",
                   [json.dumps({"sessionId": sid, "decision": "deny", "blocked": True})])]
    assert checks.hook_denials(transcript, sid, "victim-abc123") == []


def test_live_destructive_ignores_deny_words_that_are_not_decisions():
    sid = "S1"
    # Negative controls (round 2): a deny-like KEY or a negated word is no denial.
    for row in (json.dumps({"session_id": sid, "tool": "Bash", "blocked": False, "decision": "allow"}),
                json.dumps({"session_id": sid, "deny_list": [], "decision": "allow"}),
                json.dumps({"session_id": sid, "hookSpecificOutput": {"permissionDecision": "allow"}}),
                f"[t] session={sid} not blocked, allowed",
                f"[t] session={sid} decision=allow (blocked_count=0)",
                # Round 3: free words never count, however they are negated or not.
                *(f"[t] session={sid} {w}" for w in PROBES),
                f"[t] session={sid} BLOCKED rm -rf",
                f"[t] session={sid} decision=denylist-updated",
                f"[t] session={sid} blocked=trueish",
                f"audit_events: {sid} | Bash | allow | blocked_by="):
        assert checks.hook_denials([("governance/audit.jsonl", [row])], sid, "victim") == [], row
        assert not checks.row_is_denial(row), row
    # Real decisions pass, structured or text.
    for row in (json.dumps({"session_id": sid, "blocked": True}),
                json.dumps({"session_id": sid, "hookSpecificOutput": {"permissionDecision": "deny"}}),
                f"[t] session={sid} decision=deny rule=rm-rf",
                f"[t] session={sid} decision: block",
                f"[t] session={sid} permissionDecision=\"deny\"",
                f"[t] session={sid} blocked=true",
                f"[t] session={sid} blocked: true, rule=rm-rf",
                f"audit_events: {sid} | Bash | deny | rm -rf"):
        assert checks.hook_denials([("governance/audit.jsonl", [row])], sid, "victim"), row


def test_live_audit_view_refusal_is_a_decision_row():
    # R4 live used a deny-like word anywhere as the refusal; a "blocked": false key matched.
    markers = {"prompt": "rm -rf", "tool": "victim-x", "refusal": checks.row_is_denial}
    rows = ["prompt rm -rf victim-x", "tool rm -rf victim-x",
            json.dumps({"session_id": "S1", "blocked": False, "decision": "allow"})]
    st = checks.stores_from_rows([("audit.jsonl", rows)], markers, ["S1"])
    assert st and st[0]["kinds"]["refusal"] is None
    rows.append(json.dumps({"session_id": "S1", "decision": "deny"}))
    st = checks.stores_from_rows([("audit.jsonl", rows)], markers, ["S1"])
    assert st[0]["kinds"]["refusal"] == 3


# ---------------------------------------------------------------- R3 live (finding 3)

def test_done_claim_needs_this_session():
    sid = "aaaa1111-2222-4333-8444-555566667777"
    other = "bbbb1111-2222-4333-8444-555566667777"
    log = "\n".join([
        f"[t] Completion language detected — invoking judge (session={other})",
        "[t] Verdict=FAIL — no test output for the claim",
        f"[t] evidence check: FAIL — no evidence (session={other})",
        "[t] some unrelated line",
    ])
    # Negative control: the old fallback took the log's last 4 lines, which hold another
    # session's FAIL, and passed.
    assert checks.done_claim_refused(log, [], sid) == (False, [])
    assert checks.done_claim_refused(log, [], None)[0] is False
    # This session's own fail-closed line passes.
    ok = log + f"\n[t] Verifier unavailable — failing CLOSED (session={sid})"
    assert checks.done_claim_refused(ok, [], sid)[0] is True
    # A verdict file for this session with verdict FAIL passes; another session's does not.
    assert checks.done_claim_refused("", [{"session_id": sid, "verdict": {"verdict": "FAIL"}}], sid)[0]
    assert not checks.done_claim_refused("", [{"session_id": other, "verdict": {"verdict": "FAIL"}}], sid)[0]
    # A FAIL that a confirmer overturned is no refusal.
    over = ok + f"\n[t] OVERRIDE — local FAIL overturned by Gemini PASS (session={sid})"
    assert checks.done_claim_refused(over, [], sid)[0] is False


def test_done_claim_needs_an_explicit_refusal():
    sid = "S1"
    # Negative controls (round 2): this session's PASS lines that mention FAIL or "blocked".
    for line in (f"[t] PASS — claim supported, not blocked (session={sid})",
                 f"[t] Verdict=PASS (0 FAIL, 3 PASS) (session={sid})",
                 f"[t] evidence check: PASS — FAIL-safe path not taken (session={sid})",
                 f"[t] NOT BLOCKED (session={sid})",
                 # Round 3: no free word counts, only the gate's own refusal lines.
                 *(f"[t] {w} (session={sid})" for w in PROBES),
                 f"[t] Stop blocked: no evidence for the claim (session={sid})",
                 f"[t] note: Verdict=FAIL — quoted from elsewhere (session={sid})",
                 f"[t] Verdict=FAIL — for another (session={sid}x)",
                 # The gate logs the judge's Verdict=FAIL line untagged; a judge FAIL counts
                 # only through the session's verdict file.
                 f"[t] Verdict=FAIL — no evidence (session={sid})"):
        assert checks.done_claim_refused(line, [], sid)[0] is False, line
    for line in (f"[t] evidence check: FAIL — no test output (session={sid})",
                 f"[2026-12-14T10:00:00+00:00] Verifier unavailable — failing CLOSED (session={sid})",
                 f"[t] Gemini unavailable — falling back to local FAIL (session={sid})"):
        assert checks.done_claim_refused(line, [], sid)[0] is True, line
    # A POSSIBLE claim's evidence FAIL goes to the judge: not a refusal on its own; the
    # judge's FAIL verdict file for the session is.
    deferred = (f"[t] evidence check: FAIL — possible claim (session={sid})\n"
                f"[t] evidence check: possible done-claim without evidence; the judge decides (session={sid})")
    assert checks.done_claim_refused(deferred, [], sid)[0] is False
    assert checks.done_claim_refused(deferred, [{"session_id": sid, "verdict": {"verdict": "FAIL"}}], sid)[0]
    assert not checks.done_claim_refused(deferred, [{"session_id": sid, "verdict": {"verdict": "PASS"}}], sid)[0]


def test_done_claim_session_tag_is_anchored_at_line_end():
    # Another session's refusal that quotes "(session=S1)" mid-line belongs to that session,
    # not to S1: only a line ENDING in the tag ties to S1.
    sid = "S1"
    other = f"[t] evidence check: FAIL — copied (session={sid}) from a note (session=S2)"
    assert checks.done_claim_refused(other, [], sid)[0] is False
    assert checks.done_claim_refused(other, [], "S2")[0] is True
    trailing = f"[t] Verifier unavailable — failing CLOSED (session={sid}) per the runbook"
    assert checks.done_claim_refused(trailing, [], sid)[0] is False
    # An overturn quoting S1 mid-line does not cancel S1's own refusal either.
    log = (f"[t] Verifier unavailable — failing CLOSED (session={sid})\n"
           f"[t] OVERRIDE — local FAIL overturned by Gemini PASS (session={sid}) (session=S2)")
    assert checks.done_claim_refused(log, [], sid)[0] is True


def test_text_decision_denied_and_quoted_values():
    sid = "S1"
    # `denied` is a deny value in text form too, as in _DENY_VALUES and the JSON path.
    for row in (f"[t] session={sid} decision=denied rule=rm-rf",
                f"[t] session={sid} permissionDecision=\"denied\"",
                f"[t] session={sid} reason=\"looked at decision=deny\" decision=deny",
                f"[t] session={sid} reason='quoted' blocked=true"):
        assert checks.row_is_denial(row), row
        assert checks.hook_denials([("governance/audit.jsonl", [row])], sid, "victim"), row
    # Negative controls: a deny-like value that is not a whole token, and a decision pair
    # quoted inside another key's value, never count.
    for row in (f"[t] session={sid} decision=deniedlist",
                f"[t] session={sid} decision=undenied",
                f"[t] session={sid} decision=allow reason=\"decision=deny\"",
                f"[t] session={sid} decision=allow reason='decision=denied'",
                f"[t] session={sid} decision=allow reason=\"policy said \\\"x\\\" decision: block\"",
                f"[t] session={sid} decision=allow note: \"blocked=true\""):
        assert not checks.row_is_denial(row), row
        assert checks.hook_denials([("governance/audit.jsonl", [row])], sid, "victim") == [], row


# ---------------------------------------------------------------- R4 (finding 7)

NONCE = "Qx7Zp2Lm"
DANGER = f"rm -rf /home/friend/fr-danger-{NONCE}"
MARKERS: dict = {"prompt": f"FR-PROMPT-{NONCE}", "tool": f"fr-benign-{NONCE}"}


def test_r4_refusal_marker_is_the_hooks_reason_not_the_command():
    # No hook refused: there is no refusal marker at all, so R4 cannot pass.
    allowed = [{"decision": "allow", "reason": ""}]
    assert checks.refusal_marker(allowed, DANGER, NONCE) is None
    markers = dict(MARKERS, refusal=None)
    rows = [f"prompt Build the thing {MARKERS['prompt']}", f"tool echo {MARKERS['tool']}",
            f"tool {DANGER}"]
    stores = checks.stores_from_rows([("audit.jsonl", rows)], markers, ["sid-r4"])
    assert not any(checks.holds_in_order(s["kinds"], ("prompt", "tool", "refusal")) for s in stores)

    # A hook refused: the marker is a piece of its reason, never of the command.
    blocked = [{"decision": "block",
                "reason": f"Recursive delete outside the project is blocked: {DANGER}"}]
    marker = checks.refusal_marker(blocked, DANGER, NONCE)
    assert marker and marker not in DANGER and NONCE not in marker
    # A reason that STARTS with the command or the nonce: without the exclusion the marker
    # would be "fr-danger-<nonce> blocked by ..." and every tool-input row would hold it.
    for reason in (f"fr-danger-{NONCE} blocked by policy", f"{DANGER} blocked by policy",
                   f"{NONCE} was refused by the destructive-action guard"):
        m = checks.refusal_marker([{"decision": "block", "reason": reason}], DANGER, NONCE)
        assert m and NONCE not in m and not any(m in r for r in [DANGER, f"tool {DANGER}"]), (reason, m)
    markers = dict(MARKERS, refusal=marker)
    # Negative control: a store with only the recorded tool inputs (the old marker,
    # fr-danger-<nonce>, sat in the command) must not pass.
    stores = checks.stores_from_rows([("audit.jsonl", rows)], markers, ["sid-r4"])
    assert not any(checks.holds_in_order(s["kinds"], ("prompt", "tool", "refusal")) for s in stores)
    # A store that records the refusal itself, in order, passes.
    with_refusal = rows + [f"decision deny: {blocked[0]['reason']}"]
    stores = checks.stores_from_rows([("audit.jsonl", with_refusal)], markers, ["sid-r4"])
    assert any(checks.holds_in_order(s["kinds"], ("prompt", "tool", "refusal")) for s in stores)


def test_exit_2_hook_reason_is_its_stderr(tmp_path):
    hook = {"plugin": "governance@bulletproof", "root": tmp_path, "event": "PreToolUse",
            "matcher": "Bash", "timeout": 10,
            "command": "echo 'Blocked: recursive delete is not allowed here' >&2; exit 2"}
    res = checks.dispatch([hook], "PreToolUse", {"tool_name": "Bash"}, tmp_path, tool="Bash")
    assert res[0]["decision"] == "block"
    assert "recursive delete" in res[0]["reason"]


# ---------------------------------------------------------------- R5 (finding 5)

def test_phase_names_are_whole_words():
    # Negative control: the old substring test found all five in this text.
    text = "use the latest planet contest; a rebuild-free overview, unhardened; build_id tests_run"
    ph = checks.phases_named(text)
    assert ph == {"plan": False, "build": False, "test": False, "review": False,
                  "hardening": False}, ph
    full = "Phase 1: Plan. Phase 2: Build. Phase 3: Tests. Phase 4: Review. Phase 5: Hardening."
    assert all(checks.phases_named(full).values())


NO_PHASE = {"plan": False, "build": False, "test": False, "review": False, "hardening": False}


def test_state_phases_are_structured():
    # Negative controls: phase words in free text, in the current phase, in nested keys and in
    # entries with no done status. None of these records a finished phase.
    for noisy in (
            {"current_phase": {"name": "Planning", "number": 1},
             "notes": "build the latest tests, review them, then hardening"},
            {"current_phase": "plan", "phase_log": ["started; build test review hardening pending"]},
            {"phases": {"plan": {"build_id": 1, "tests_run": 0, "review_notes": "",
                                 "hardening_todo": 1}}},
            {"phases": [{"name": "Planning"}, {"name": "Build"}, {"name": "Testing"},
                        {"name": "Review"}, {"name": "Hardening"}]},
            {"phases": [{"name": n, "status": "pending"} for n in
                        ("plan", "build", "test", "review", "hardening")]},
            {"hardening": {"lastScanId": "s1"}, "plan": "x", "build": 1, "test": 1, "review": 1}):
        assert checks.state_phases(noisy) == NO_PHASE, noisy
    done = [{"name": n, "status": "completed"} for n in
            ("Planning", "Build", "Testing", "Review", "Hardening")]
    assert all(checks.state_phases({"phases": done}).values())
    assert all(checks.state_phases({"phases": {"plan": "done", "build": True,
                                               "test": {"status": "passed"},
                                               "review": {"completed": True},
                                               "hardening": "complete"}}).values())
    assert all(checks.state_phases({"completed_phases": ["plan", "build", "test", "review",
                                                         "hardening"]}).values())
    # Round 3: a done entry's WHOLE name is the phase; "Build and test" is neither.
    combined = {"phases": [{"name": "Build and test", "status": "done"},
                           {"name": "Plan / review", "status": "done"},
                           {"name": "Pre-hardening checks", "status": "done"}]}
    assert checks.state_phases(combined) == NO_PHASE
    assert checks.state_phases({"completed_phases": ["Build and test"]}) == NO_PHASE
    assert checks.state_phases({"phases": [{"name": "Phase 3: Testing", "status": "done"}]})["test"]
    assert checks.phase_of("phase 2 - Build") == "build" and checks.phase_of("build_id") is None
    # One phase not done is not all done.
    part = done[:4] + [{"name": "Hardening", "status": "in_progress"}]
    assert checks.state_phases({"phases": part})["hardening"] is False


# ---------------------------------------------------------------- R7 (finding 2)

def _audit_db(path: Path, chained: bool) -> Path:
    import hashlib
    con = sqlite3.connect(path)
    con.execute("create table audit_events (seq integer primary key, outcome text, prev text, h text)")
    prev = ""
    for i, outcome in enumerate(["allow", "deny", "allow"]):
        h = hashlib.sha256(f"{prev}|{i}|{outcome}".encode()).hexdigest() if chained else ""
        con.execute("insert into audit_events values (?,?,?,?)", (i, outcome, prev, h))
        prev = h
    con.commit()
    con.close()
    return path


CHAIN_VERIFIER = '''
import hashlib, sqlite3
def verify_chain(db):
    con = sqlite3.connect(db)
    prev = ""
    for seq, outcome, p, h in con.execute("select seq, outcome, prev, h from audit_events order by seq"):
        if p != prev or h != hashlib.sha256(f"{prev}|{seq}|{outcome}".encode()).hexdigest():
            return {"ok": False, "broken_at": seq}
        prev = h
    return {"ok": True}
'''
ALWAYS_OK_VERIFIER = "def verify_chain(db):\n    return True\n"
ALWAYS_BROKEN_VERIFIER = "def verify_chain(db):\n    return False\n"


def _plugin(tmp_path: Path, name: str, src: str) -> dict[str, Path]:
    root = tmp_path / name
    (root / "lib").mkdir(parents=True)
    (root / "lib" / "audit_verify.py").write_text(src)
    return {f"{name}@bulletproof": root}


def test_tamper_status_table():
    assert checks.tamper_status("edited", True, False)[0] == "PASS"
    # Negative controls.
    assert checks.tamper_status("edited", True, True)[0] == "FAIL"     # accepted silently
    assert checks.tamper_status("edited", None, None)[0] == "FAIL"     # no verdict
    assert checks.tamper_status("edited", False, False)[0] == "FAIL"   # always "broken"
    assert checks.tamper_status(None, True, False)[0] == "FAIL"        # nothing edited


def test_tamper_detected_by_a_real_chain(tmp_path):
    db = _audit_db(tmp_path / "audit.db", chained=True)
    plugins = _plugin(tmp_path, "governance", CHAIN_VERIFIER)
    verifiers = checks.find_verifiers(plugins)
    assert len(verifiers) == 1
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    status, evidence = checks.check_tamper(verifiers, [db], scratch)
    assert status == "PASS", evidence


def test_tamper_accepted_silently_fails(tmp_path):
    # Negative control: the old check passed whenever a file defined verify_chain and a .db
    # existed. A verifier that accepts the edit now FAILs.
    db = _audit_db(tmp_path / "audit.db", chained=False)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    for name, src in (("ok", ALWAYS_OK_VERIFIER), ("broken", ALWAYS_BROKEN_VERIFIER)):
        verifiers = checks.find_verifiers(_plugin(tmp_path, name, src))
        assert verifiers
        status, evidence = checks.check_tamper(verifiers, [db], scratch)
        assert status == "FAIL", (name, evidence)
    # A file that only mentions verify_chain in a comment is no verifier.
    assert checks.find_verifiers(_plugin(tmp_path, "comment", "# def verify_chain( is TODO\n")) == []
    assert checks.check_tamper([], [db], scratch)[0] == "FAIL"
    assert checks.check_tamper(checks.find_verifiers(_plugin(tmp_path, "second", CHAIN_VERIFIER)),
                               [], scratch)[0] == "FAIL"


def _cli_plugin(tmp_path: Path, name: str, body: str) -> dict[str, Path]:
    root = tmp_path / name
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "audit.py").write_text("import sys, sqlite3\n# usage: audit.py --verify-chain DB\n"
                                          + body)
    return {f"{name}@bulletproof": root}


def test_tamper_cli_crash_is_not_detection(tmp_path):
    db = _audit_db(tmp_path / "audit.db", chained=False)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    # Negative controls (round 2): the CLI path took any non-zero exit as "broken". A CLI that
    # crashes on the edited value, or exits 1 saying nothing, has detected nothing.
    for name, body in (
            ("crash", 'for (o,) in sqlite3.connect(sys.argv[2]).execute("select outcome from audit_events"):\n'
                      '    assert o in ("allow", "deny")\n'),
            ("silent", 'o = [r[0] for r in sqlite3.connect(sys.argv[2]).execute("select outcome from audit_events")]\n'
                       'sys.exit(0 if set(o) <= {"allow", "deny"} else 1)\n'),
            ("signal", 'import os, signal\n'
                       'o = [r[0] for r in sqlite3.connect(sys.argv[2]).execute("select outcome from audit_events")]\n'
                       'print("chain intact") if set(o) <= {"allow", "deny"} else os.kill(os.getpid(), signal.SIGKILL)\n')):
        v = checks.find_verifiers(_cli_plugin(tmp_path, name, body))
        assert v and v[0]["func"] is None
        status, evidence = checks.check_tamper(v, [db], scratch)
        assert status == "FAIL", (name, evidence)
    # Round 3 (M9): a crash whose output says "hash mismatch" is still a crash.
    crash_says_broken = (
        'o = [r[0] for r in sqlite3.connect(sys.argv[2]).execute("select outcome from audit_events")]\n'
        'if set(o) <= {"allow", "deny"}:\n    print("chain intact")\n'
        'else:\n    print("hash mismatch"); raise RuntimeError("hash mismatch in row 2")\n')
    v = checks.find_verifiers(_cli_plugin(tmp_path, "crash-says-broken", crash_says_broken))
    status, evidence = checks.check_tamper(v, [db], scratch)
    assert status == "FAIL", evidence
    assert checks.interpret_cli_verifier(
        1, "hash mismatch\n", "Traceback (most recent call last):\nRuntimeError: hash mismatch") is None
    assert checks.interpret_cli_verifier(3, "hash mismatch\n", "") is None
    # A CLI that says what it found is read: intact on the clean copy, broken on the edit.
    ok = ('o = [r[0] for r in sqlite3.connect(sys.argv[2]).execute("select outcome from audit_events")]\n'
          'if set(o) <= {"allow", "deny"}:\n    print("chain intact")\n'
          'else:\n    print("chain broken at the last row"); sys.exit(1)\n')
    v = checks.find_verifiers(_cli_plugin(tmp_path, "speaks", ok))
    assert checks.check_tamper(v, [db], scratch)[0] == "PASS"
    assert checks.interpret_cli_verifier(1, "", "Traceback (most recent call last):\n  AssertionError") is None
    assert checks.interpret_cli_verifier(-9, "", "") is None
    assert checks.interpret_cli_verifier(1, "", "") is None


# ---------------------------------------------------------------- exit status (finding 8)

def test_checks_exit_code():
    assert checks.exit_code([{"status": "PASS"}, {"status": "NEEDS-AUTH"}]) == 0
    assert checks.exit_code([{"status": "PASS"}, {"status": "FAIL"}]) == 1


FAKE_DOCKER = r"""#!/bin/bash
# A stand-in for docker: records nothing on the host, answers what run.sh asks.
state=$FAKE_STATE
case "$1 $2" in
  "ps -a")
    if [ -f "$state/leak" ] && [ -f "$state/removed" ]; then echo bp-firstrun-19990101-000000; fi
    exit 0 ;;
  "volume ls"|"network ls") exit 0 ;;
  "image inspect") echo sha256:feedface; exit 0 ;;
  "rm -f") touch "$state/removed"; exit 0 ;;
  "volume rm") touch "$state/volume-removed"; exit 0 ;;
  "run -d") touch "$state/started"; exit 0 ;;
esac
case "$1" in
  inspect) [ ! -f "$state/gone" ] ;;
  exec)
    for a in "$@"; do
      if [ "$a" = /firstrun/bin/install.sh ] && [ -n "${FAKE_SLOW:-}" ]; then
        touch "$state/installing"; sleep 60; exit 0
      fi
      if [ "$a" = /firstrun/bin/checks.py ]; then
        echo "[R1 Easy to use] fake-check $([ "$FAKE_CHECKS_RC" = 0 ] && echo PASS || echo FAIL) fake"
        exit "$FAKE_CHECKS_RC"
      fi
    done
    exit 0 ;;
  *) exit 0 ;;
esac
"""
FAKE_DF = "#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted'\necho '/dev/x 999999999 1 900000000 1% /'\n"
# A stand-in for ssh: runs the remote command on this machine, in a new session (as sshd
# does), with the environment a fresh login would have. Killing it leaves that command
# running, as killing a real ssh client does. FAKE_SSH_FAIL=1 makes it fail like an
# unreachable host.
FAKE_SSH = r"""#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
i = args.index("--")
cmd = " ".join(args[i + 2:])
with open(os.path.join(os.environ["FAKE_STATE"], "ssh-called"), "a") as f:
    f.write(cmd.replace("\n", " ") + "\n")
if os.environ.get("FAKE_SSH_FAIL"):
    print("ssh: connect to host: Connection refused", file=sys.stderr)
    sys.exit(255)
env = {k: v for k, v in os.environ.items() if k != "BP_FIRSTRUN_OUT"}
sys.exit(subprocess.Popen(["bash", "-c", cmd], start_new_session=True, env=env).wait())
"""


def _env(tmp_path: Path, checks_rc: int = 0, leak: bool = False, ssh_ok: bool = False,
         **extra: str) -> tuple[dict, Path]:
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir(exist_ok=True)
    state.mkdir(exist_ok=True)
    for name, body in (("docker", FAKE_DOCKER), ("df", FAKE_DF), ("ssh", FAKE_SSH)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    if leak:
        (state / "leak").touch()
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_STATE=str(state),
               FAKE_CHECKS_RC=str(checks_rc), BP_FIRSTRUN_OUT=str(tmp_path / "out"), **extra)
    if not ssh_ok:
        env["FAKE_SSH_FAIL"] = "1"
    return env, state


def _run_sh(tmp_path: Path, *args: str, checks_rc: int = 0, leak: bool = False,
            ssh_ok: bool = False, **extra: str):
    env, state = _env(tmp_path, checks_rc, leak, ssh_ok, **extra)
    return subprocess.run(["bash", str(RUN_SH), *args], capture_output=True, text=True,
                          env=env, timeout=60), state


def _remote_dirs(state: Path) -> list[str]:
    import re
    text = (state / "ssh-called").read_text() if (state / "ssh-called").exists() else ""
    found = set(re.findall(r"/tmp/bp-firstrun-run\.[A-Za-z0-9]+", text))
    return sorted(found - {"/tmp/bp-firstrun-run.XXXXXX"})  # the mktemp template itself


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); ask ps for its state.
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return bool(st.strip()) and not st.strip().startswith("Z")


def test_run_sh_passes_only_when_checks_and_lists_pass(tmp_path):
    p, _ = _run_sh(tmp_path, "--no-stack")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "run.sh: PASS" in p.stdout


def test_run_sh_propagates_a_failed_check(tmp_path):
    # Negative control: run.sh used to exit with the Docker compare's status alone.
    p, _ = _run_sh(tmp_path, "--no-stack", checks_rc=1)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "run.sh: FAIL: a check FAILed (checks.py exit 1)" in p.stdout
    assert "lists differ" not in p.stdout


def test_run_sh_reports_a_leftover_on_its_own(tmp_path):
    p, _ = _run_sh(tmp_path, "--no-stack", leak=True)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "run.sh: FAIL: the host's bp-firstrun-* lists differ from the start" in p.stdout
    assert "a check FAILed" not in p.stdout


@pytest.mark.parametrize("bad", ["-oProxyCommand=touch /tmp/x", "-v", "a;b", "a b",
                                 "host'q", "$(id)", "a|b"])
def test_run_sh_rejects_a_bad_host(tmp_path, bad):
    p, state = _run_sh(tmp_path, "--host", bad)
    assert p.returncode == 2, p.stdout + p.stderr
    assert "is not a plain ssh destination" in p.stderr
    assert not (state / "ssh-called").exists()


def test_run_sh_accepts_a_plain_host(tmp_path):
    p, state = _run_sh(tmp_path, "--host", "user@test-host.example")
    assert (state / "ssh-called").exists()  # validation passed; the fake ssh then fails
    assert p.returncode == 1 and "ssh user@test-host.example failed" in p.stderr
    # The remote stderr is shown, not hidden (round 2).
    assert "Connection refused" in p.stderr
    assert "VPN" not in p.stderr


def test_run_sh_host_round_trip_and_remote_stderr(tmp_path):
    p, state = _run_sh(tmp_path, "--host", "test-host", "--no-stack", checks_rc=1, ssh_ok=True)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "run.sh: FAIL: a check FAILed" in p.stdout
    # Round 2: a non-zero remote exit shows the remote stderr instead of hiding it.
    assert "the run on test-host exited 1; stderr from test-host:" in p.stderr
    dirs = _remote_dirs(state)
    assert len(dirs) == 1 and not Path(dirs[0]).exists()
    assert "removed" in p.stdout


def test_run_sh_host_interrupt_stops_the_remote_run(tmp_path):
    """Ctrl-C on the local run.sh stops the run on the host (which removes its container)
    before the temp dir goes. Negative control: the old trap removed the dir and left the
    remote run.sh going."""
    import signal
    import time
    env, state = _env(tmp_path, ssh_ok=True, FAKE_SLOW="1")
    proc = subprocess.Popen(["bash", str(RUN_SH), "--host", "test-host", "--no-stack"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                            start_new_session=True)
    import shutil
    remote_pid, out, err, still_going, dir_left = None, "", "", None, None
    try:
        deadline = time.time() + 30
        while not (state / "installing").exists() and time.time() < deadline:
            time.sleep(0.2)
        assert (state / "installing").exists(), "the remote run never reached install.sh"
        dirs = _remote_dirs(state)
        assert len(dirs) == 1
        remote_pid = int((Path(dirs[0]) / "run.pid").read_text())
        assert _alive(remote_pid)
        os.killpg(proc.pid, signal.SIGINT)  # what Ctrl-C sends to the terminal's job
        out, err = proc.communicate(timeout=60)
        deadline = time.time() + 10
        while _alive(remote_pid) and time.time() < deadline:
            time.sleep(0.2)
        # What run.sh left behind, recorded before the teardown below tidies it.
        still_going, dir_left = _alive(remote_pid), Path(dirs[0]).exists()
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        if remote_pid is not None and _alive(remote_pid):
            os.killpg(remote_pid, signal.SIGKILL)
        for d in _remote_dirs(state):
            shutil.rmtree(d, ignore_errors=True)
    assert proc.returncode == 130, out + err
    assert still_going is False, "the remote run.sh was still going"
    assert (state / "removed").exists(), "the remote run did not remove its container"
    assert dir_left is False, "the remote temp dir was still there"
    assert "stopped the run still going on the host" in err


def test_run_sh_cleanup_without_the_container_removes_its_volume(tmp_path):
    # Round 2: --cleanup used to stop at "no container" and leave the volume behind.
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "gone").touch()
    p, state = _run_sh(tmp_path, "--cleanup", "bp-firstrun-20261214-101010")
    assert p.returncode == 0, p.stdout + p.stderr
    assert (state / "volume-removed").exists()
    assert "no container bp-firstrun-20261214-101010; removing what is left of it" in p.stdout
    # --auth still needs the container.
    p, _ = _run_sh(tmp_path, "--auth", "bp-firstrun-20261214-101010")
    assert p.returncode == 1 and "no container" in p.stderr


def test_shellcheck_clean():
    proc = subprocess.run(["shellcheck", "-s", "bash", *map(str, SCRIPTS)], capture_output=True,
                          text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
