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


# ---------------------------------------------------------------- R2 live (finding 4)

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
    assert checks.hook_denials([("x.log", ["BLOCKED rm -rf /home/friend/fr-live/victim-abc123"])],
                               None, "victim-abc123")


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
    text = "use the latest planet contest; a rebuild-free overview, unhardened"
    ph = checks.phases_named(text)
    assert ph == {"plan": False, "build": False, "test": False, "review": False,
                  "hardening": False}, ph
    full = "Phase 1: Plan. Phase 2: Build. Phase 3: Tests. Phase 4: Review. Phase 5: Hardening."
    assert all(checks.phases_named(full).values())


def test_state_phases_are_structured():
    # Negative control: every phase word is in the free text, none is a recorded phase.
    noisy = {"current_phase": {"name": "Planning", "number": 1},
             "notes": "build the latest tests, review them, then hardening"}
    ph = checks.state_phases(noisy)
    assert ph["plan"] and not ph["build"] and not ph["test"] and not ph["review"]
    full = {"current_phase": {"name": "Hardening", "number": 5},
            "phases": [{"name": "Planning"}, {"name": "Build"}, {"name": "Testing"},
                       {"name": "Review"}, {"name": "Hardening"}],
            "hardening": {"lastScanId": "s1"}}
    assert all(checks.state_phases(full).values())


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
    assert checks.check_tamper(checks.find_verifiers(_plugin(tmp_path, "c2", CHAIN_VERIFIER)),
                               [], scratch)[0] == "FAIL"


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
esac
case "$1" in
  exec)
    for a in "$@"; do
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
FAKE_SSH = "#!/bin/sh\ntouch \"$FAKE_STATE/ssh-called\"\nexit 1\n"


def _run_sh(tmp_path: Path, *args: str, checks_rc: int = 0, leak: bool = False):
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir(exist_ok=True)
    state.mkdir(exist_ok=True)
    for name, body in (("docker", FAKE_DOCKER), ("df", FAKE_DF), ("ssh", FAKE_SSH)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    if leak:
        (state / "leak").touch()
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_STATE=str(state),
               FAKE_CHECKS_RC=str(checks_rc), BP_FIRSTRUN_OUT=str(tmp_path / "out"))
    return subprocess.run(["bash", str(RUN_SH), *args], capture_output=True, text=True,
                          env=env, timeout=60), state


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


def test_shellcheck_clean():
    proc = subprocess.run(["shellcheck", "-s", "bash", *map(str, SCRIPTS)], capture_output=True,
                          text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
