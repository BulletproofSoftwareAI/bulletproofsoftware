"""The activity feed: what the parts of the suite did, newest first, on the System view and, in
short, on the overview.

Nothing new is recorded or asked for it. Every line comes from a record this app already
reads, with the record's own time:

- Dashboard: the sign-in audit log (audit.py): sign-ins, refusals, setup, resets. The address
  of the client is left out; it stays in the log.
- Code hardener, also from the audit log: the scans asked for from this dashboard, and the
  starts that were refused or not confirmed. The ids in a line are left out as the address is.
- PRD, also from the audit log: versions saved, approved or withdrawn, and PRDs deleted,
  archived or restored. A decision that then could not be saved is listed as that only.
- Design, the same for designs. An image added or removed is a version saved.
- Approvals: the requests that wait (approvals.py) and the decisions of the audit log.
- Project: the changes this app recorded of the newest project (projectstatus.py): tasks,
  gates, decisions, releases.
- Memory: the newest memories and decisions of memory's dashboard (memory.feed_of).
- Code hardener: its newest scans (codehardener.py).
- Context Guard and Governance: compactions, and what a gate refused without asking anybody
  (agentrecord.py). A refusal of a request is the approvals' line, not a second one.

A source that is not installed, does not answer or that this app cannot read is named under
the feed with what to do, so a quiet feed is never mistaken for a quiet suite. A source whose
last answer is too old adds no lines: they could be out of date, and its panel says so.

Every text is untrusted (a task's name, a memory's title): cleaned and redacted where it was
read, cut here, and autoescaped by the template.
"""

from __future__ import annotations

import re
import time

from . import agentrecord
from .audit import DESIGN_NOT_SAVED, PRD_NOT_SAVED, SERVICE, VERSIONED
from .lights import ABSENT
from .project import age, iso_seconds
from .projectstatus import CLOCKS_S, approval_events

MAX_ROWS = 50
MAX_LINES = 2000  # of the audit log, the newest
MAX_TEXT = 220
DASHBOARD, APPROVALS, PROJECT = "Dashboard", "Approvals", "Project"
MEMORY, CODE_HARDENER, PRD, DESIGN = "Memory", "Code hardener", "PRD", "Design"

# Each audit event in plain words; the decisions are approval_events' lines.
WORDS = {
    "login-ok": "Signed in",
    "login-failed reason=credentials": "Sign-in refused: wrong password or code",
    "login-failed reason=rate-limited": "Sign-in refused: too many failed tries",
    "login-failed reason=csrf": "Sign-in refused: the form had expired",
    "login-failed reason=malformed": "Sign-in refused: the form was not complete",
    "logout": "Signed out",
    "setup-complete": "Setup finished",
    "setup-refused reason=already-done": "Setup refused: it was already done",
    "setup-refused reason=first-start": "Setup refused: first start had not finished",
    "setup-refused reason=csrf": "Setup refused: the form had expired",
    "setup-refused reason=code": "Setup refused: wrong authenticator code",
    "ollama-url-set": "Address of Ollama saved",
    "login-failures-reset reason=corrupt": "Count of failed sign-ins started again: its file "
                                           "could not be read",
    "admin-reset": "Admin account reset",
    "approval-refused reason=csrf": "Decision refused: the form had expired",
    "approval-refused reason=malformed": "Decision refused: the form was not complete",
    "approval-refused reason=not-waiting": "Decision refused: the request no longer waited",
    "approval-refused reason=changed": "Decision refused: the request had changed",
    "approval-refused reason=not-saved": "Decision refused: it could not be saved",
    "prd-saved": "PRD version saved",
    "prd-approve": "PRD version approved",
    "prd-withdraw": "Approval of a PRD withdrawn",
    "prd-delete": "PRD deleted",
    "prd-archive": "PRD archived",
    "prd-restore": "PRD restored from the archive",
    "prd-not-saved": "PRD decision not made: it could not be saved",
    "prd-refused reason=csrf": "PRD form refused: it had expired",
    "prd-refused reason=malformed":
        "PRD form refused: it was not complete, not valid or changed nothing",
    "prd-refused reason=changed": "PRD form refused: the PRD had changed",
    "prd-refused reason=not-saved": "PRD form refused: it could not be saved",
    "design-saved": "Design version saved",
    "design-approve": "Design version approved",
    "design-withdraw": "Approval of a design withdrawn",
    "design-delete": "Design deleted",
    "design-archive": "Design archived",
    "design-restore": "Design restored from the archive",
    "design-not-saved": "Design decision not made: it could not be saved",
    "design-refused reason=csrf": "Design form refused: it had expired",
    "design-refused reason=malformed":
        "Design form refused: it was not complete, not valid or changed nothing",
    "design-refused reason=changed": "Design form refused: the design had changed",
    "design-refused reason=not-saved": "Design form refused: it could not be saved",
    "codehardener-scan-start": "Scan asked for from the dashboard",
    "codehardener-scan-not-started": "Scan not started: Code hardener refused it or was not "
                                     "reachable",
    "codehardener-scan-not-confirmed": "Scan not confirmed: it may have started",
    "codehardener-scan-refused reason=csrf": "Scan refused: the form had expired",
    "codehardener-scan-refused reason=malformed": "Scan refused: the form was not complete or "
                                                  "not valid",
    "codehardener-scan-refused reason=rate-limited": "Scan refused: too many started in a short "
                                                     "time",
}
_LINE = re.compile(rf"([0-9TZ:-]{{20}}) {SERVICE} ([a-z-]+(?: reason=[a-z-]+)?)"
                   r"(?: id=([0-9a-f]{32})(?: version=[0-9]{1,3} sha256=[0-9a-f]{64})?"
                   r" by=[A-Za-z0-9_-]{22})? ip=\S+")
# What this app cannot read at all in this release, and where to look instead.
UNREAD = (
    ("Event router", "Not connected",
     "Events between the services are not read by this page. To see the service's own log, run "
     "docker compose logs event-router"),
    ("Compliance", "Not connected",
     "Evidence and gates are not read by this page. Open Compliance to see them"),
)
UNREAD_LIGHTS = {"Event router": "event-router", "Compliance": "compliance"}


def cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def audit_rows(audit_log: str) -> list[dict]:
    """The audit log's lines but the decisions, in plain words."""
    out = []
    decided: dict[str, dict] = {}  # each PRD's and each design's newest decision
    for line in audit_log.splitlines()[-MAX_LINES:]:
        found = _LINE.fullmatch(line)
        at = iso_seconds(found[1]) if found else None
        if at is not None and found[2] in WORDS:
            source = (APPROVALS if found[2].startswith("approval-") else
                      CODE_HARDENER if found[2].startswith("codehardener-") else
                      PRD if found[2].startswith("prd-") else
                      DESIGN if found[2].startswith("design-") else DASHBOARD)
            row = {"at": at, "source": source, "text": WORDS[found[2]]}
            if found[2] in VERSIONED:  # written before it takes effect
                decided[found[3]] = row
            elif found[2] in (PRD_NOT_SAVED, DESIGN_NOT_SAVED) and found[3] in decided:
                undone = decided.pop(found[3])
                out = [r for r in out if r is not undone]
            out.append(row)
    return out


def request_rows(waiting) -> list[dict]:
    out = []
    for r in waiting:
        at = iso_seconds(r.created)
        if at is not None:
            out.append({"at": at, "source": APPROVALS,
                        "text": f"Waits for your answer: {r.plain}"})
    return out


def scan_rows(view: dict) -> list[dict]:
    return [{"at": at, "source": CODE_HARDENER,
             "text": f"Scan of {s['project']}: {s['status']}"
                     + (f", {s['findings']}" if s["findings"] else "")}
            for s, at in zip(view["scans"], view["scan_times"])]


def note_of(name: str, state: dict) -> dict | None:
    """Why ``name`` adds no line now (its panel's own state), or None while it does."""
    if state["state"] == "live":
        return None
    if state["state"] == ABSENT:
        return {"name": name, "word": state["word"], "line": state["add"]["lead"],
                "command": state["add"]["command"]}
    if state["state"] == "checking":
        return {"name": name, "word": state["word"], "line": "Asked for the first time now.",
                "command": None}
    return {"name": name, "word": state["word"], "line": f"{state['line']} Fix: {state['fix']}",
            "command": None}


def grouped(rows: list[dict]) -> list[dict]:
    """Rows newest first; the same line several times in a row is one, with its count."""
    out: list[dict] = []
    for row in rows:
        last = out[-1] if out else None
        if last and (last["source"], last["text"]) == (row["source"], row["text"]):
            last["times"] += 1
        else:
            out.append({**row, "times": 1})
    return out


def feed(now: float, audit_log: str, waiting, history: dict | None, memory: dict,
         memory_rows: list[dict], codehardener: dict, lights: list[dict],
         context: dict | None = None, gates: dict | None = None) -> dict:
    """The feed: {"rows", "more", "notes"}. ``memory`` and ``codehardener`` are those panels'
    own views, ``lights`` the page's, ``history`` what is recorded of the newest project,
    ``context`` and ``gates`` those two pages' views."""
    rows = [*audit_rows(audit_log), *request_rows(waiting),
            *({**e, "source": APPROVALS} for e in approval_events(audit_log)),
            *({**e, "source": PROJECT} for e in (history or {}).get("events", []))]
    if memory["state"] == "live":
        rows += [{**e, "source": MEMORY} for e in memory_rows]
    if codehardener["state"] == "live":
        rows += scan_rows(codehardener)
    rows += agentrecord.feed_rows(context or {}, gates or {})
    # A time ahead of this clock is not something that happened.
    rows = sorted((r for r in rows if r["at"] <= now + CLOCKS_S), key=lambda r: r["at"],
                  reverse=True)
    rows = grouped(rows)
    absent = {light["name"]: light["add"] for light in lights if light["add"]}
    notes = [note_of(MEMORY, memory), note_of(CODE_HARDENER, codehardener)]
    if history is None:
        notes.append({"name": PROJECT, "word": "Nothing yet", "command": None,
                      "line": "Changes of a Conductor run appear from the second look on; start "
                              "one in the Terminal."})
    notes += [{"name": name, "word": state["word"], "command": None,
               "line": f"{state['line']} {state['fix']}."}
              for name, state in ((agentrecord.CONTEXT_SOURCE, context),
                                  (agentrecord.GATES_SOURCE, gates))
              if state and state["state"] != "live"]
    for name, word, line in UNREAD:
        add = absent.get(UNREAD_LIGHTS[name])
        notes.append({"name": name, "word": "Not installed", "line": add["lead"],
                      "command": add["command"]} if add else
                     {"name": name, "word": word, "line": f"{line}.", "command": None})
    return {"rows": [{"source": r["source"], "text": cut(r["text"]), "times": r["times"],
                      "age": age(now - r["at"]),
                      "when": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(r["at"])),
                      "iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["at"]))}
                     for r in rows[:MAX_ROWS]],
            "more": max(0, len(rows) - MAX_ROWS), "notes": [n for n in notes if n]}
