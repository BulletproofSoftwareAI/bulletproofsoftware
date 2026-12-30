"""The governance approval hook and the home app's approvals page, end to end (Task 5.2).

The terminal's container runs governance's approval gate with the `web` approver: its
root-owned /usr/local/governance-lib/governance-approver.env (Task 4.5) names the
approvals directory /data/approvals, the home app's uid 7108 as the only approver and bp's
group 7400. A gated call (an e-mail send) makes the hook write a request into
/data/approvals/requests and wait; the home app lists it on /approvals and its form writes
the decision, as 7108, into /data/approvals/decisions, which the workspace mounts read-only.

These tests run the plugin's own launcher, as bp, exactly as hooks/hooks.json registers it
(`/bin/bash -p .../approval_gate_run.sh .../approval_gate_hook.py`), from the plugin seed the
image installs, and decide through the real POST /approvals/decide with a signed-in session
and the page's own form token. Nothing is written into either directory by the test.

The other two named tests of Task 5.2 are offline: tests/unit/test_bphome_approvals.py
(test_pending_request_listed, test_decision_in_audit_trail_with_approver).
"""

from __future__ import annotations

import html
import json
import re
import threading
import time

import pytest

from compose_harness import SESSION_COOKIE

pytestmark = pytest.mark.container

SERVICE = "workspace"
BP = "7400"
SEED = "/opt/bp/claude-seed/marketplace/plugins/governance"
HOOK = ["/bin/bash", "-p", f"{SEED}/hooks/approval_gate_run.sh",
        f"{SEED}/hooks/approval_gate_hook.py"]
TOOL = "mcp__claude_ai_Gmail__send_message"
IN_WORDS = "An agent wants to send an email with Gmail"
LISTED_WITHIN_S = 60
ANSWERED_WITHIN_S = 60
ITEM_RE = re.compile(r'<li data-id="([^"]+)">(.*?)</li>', re.S)


class Hook:
    """The approval hook running in the terminal's container, in a thread."""

    def __init__(self, stack, marker: str):
        payload = json.dumps({
            "hook_event_name": "PreToolUse", "tool_name": TOOL,
            "tool_input": {"to": "operator@example.invalid", "subject": marker,
                           "body": f"Task 5.2 container test {marker}"}})
        self.proc = None
        self.error = None

        def run():
            try:
                self.proc = stack.exec(SERVICE, HOOK, user=BP, stdin=payload, timeout_s=600)
            except Exception as exc:  # noqa: BLE001 - reported by answer()
                self.error = exc

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def answer(self, timeout_s: float = ANSWERED_WITHIN_S) -> dict:
        """The hook's JSON answer ({} for a plain allow), once it has exited."""
        self.thread.join(timeout_s)
        assert not self.thread.is_alive(), f"the hook did not answer within {timeout_s} s"
        assert self.error is None, self.error
        assert self.proc.returncode == 0, (self.proc.returncode, self.proc.stderr[-2000:])
        out = self.proc.stdout.strip()
        return json.loads(out) if out else {}

    def running(self) -> bool:
        return self.thread.is_alive()


def pending(stack) -> dict[str, dict[str, str]]:
    """The requests /approvals lists: {id: {words, sha, csrf, raw, text}}."""
    status, page = stack.http("/approvals")
    assert status == 200, status
    items = {}
    for rid, body in ITEM_RE.findall(page):
        sha = re.search(r'name="sha" value="([^"]*)"', body)
        token = re.search(r'name="csrf" value="([^"]*)"', body)
        words = re.search(r"<b>([^<]*)</b>", body)
        raw = re.search(r"<pre>([^<]*)</pre>", body)
        items[html.unescape(rid)] = {
            "words": html.unescape(words.group(1)) if words else "",
            "sha": html.unescape(sha.group(1)) if sha else "",
            "csrf": html.unescape(token.group(1)) if token else "",
            "raw": html.unescape(raw.group(1)) if raw else "",
            "text": html.unescape(body)}
    return items


def wait_listed(stack, hook: Hook, before: set[str]) -> tuple[str, dict[str, str]]:
    """The new request the hook wrote, once the home app lists it."""
    deadline = time.monotonic() + LISTED_WITHIN_S
    while True:
        new = {k: v for k, v in pending(stack).items() if k not in before}
        if new:
            assert len(new) == 1, sorted(new)
            return next(iter(new.items()))
        assert hook.running(), f"the hook ended before its request was listed: {hook.answer()}"
        assert time.monotonic() < deadline, f"no request listed within {LISTED_WITHIN_S} s"
        time.sleep(1)


def decide(stack, rid: str, item: dict[str, str], decision: str) -> None:
    status, headers, page = stack.post_form(
        "/approvals/decide",
        {"csrf": item["csrf"], "id": rid, "sha": item["sha"], "decision": decision},
        f"{SESSION_COOKIE}={stack.session}")
    # Not the page: a refused decision renders /approvals again, with its form token.
    assert (status, dict(headers).get("Location")) == (303, "/approvals"), status


def audit_lines(stack) -> list[str]:
    proc = stack.exec("bphome", ["cat", "/data/bphome/audit.log"])
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.splitlines()


def run_round(stack, decision: str) -> tuple[dict, str]:
    stack.wait_healthy()
    marker = f"t52-{decision}-{time.time_ns()}"
    before = set(pending(stack))
    hook = Hook(stack, marker)
    rid, item = wait_listed(stack, hook, before)
    # Messages name the tool and the hash only: never the form token or the item's markup.
    assert item["words"] == IN_WORDS, item["words"]
    assert json.loads(item["raw"])["tool"] == TOOL, "the complete request names another tool"
    assert re.fullmatch(r"[0-9a-f]{64}", item["sha"]), item["sha"]
    assert item["csrf"], "the page offered no decision form"
    assert hook.running(), "the hook stopped waiting before the decision"
    decide(stack, rid, item, decision)
    answer = hook.answer()
    # The home app's side: it stops listing a request once its decision file exists.
    assert rid not in pending(stack), "a decided request is still listed"
    lines = [ln for ln in audit_lines(stack) if f"id={rid}" in ln]
    assert any(f"approval-{decision} id={rid} by=" in ln for ln in lines), lines
    return answer, rid


def test_approve_unblocks_hook(stack):
    """Approve on /approvals: the waiting hook lets the send go on (no deny), and shows the
    one-line notice in the terminal."""
    answer, rid = run_round(stack, "approve")
    decision = answer.get("hookSpecificOutput", {}).get("permissionDecision")
    assert decision != "deny", answer
    # This request, released by this decision (governance approval_gates.py and
    # guards/web_approval.py: "released (approved in the web home by <admin>)").
    assert (f"approval request {rid[:8]} released (approved in the web home by "
            in answer.get("systemMessage", "")), answer


def test_deny_blocks_hook(stack):
    """Deny on /approvals: the waiting hook denies the send at once, and says so."""
    answer, rid = run_round(stack, "deny")
    out = answer.get("hookSpecificOutput", {})
    assert out.get("permissionDecision") == "deny", answer
    assert out.get("permissionDecisionReason"), answer
    # This request, refused by this decision, not by the hook's own time limit or an
    # early refusal (the same notice, "not released (denied in the web home by <admin>)").
    assert (f"approval request {rid[:8]} not released (denied in the web home by "
            in answer.get("systemMessage", "")), answer
