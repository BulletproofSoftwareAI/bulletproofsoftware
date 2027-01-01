"""The Context Guard page and the gate records: what context-guard and the governance gates
recorded of the agents' sessions in the dashboard's terminal.

One file holds both: agent-record.json, on the volume this app already mounts read-only for
the approval requests. bp-agent-record writes it in the workspace container, every 30 s, from
the two plugins' own records; its docstring says what it takes and what it leaves out. This app
asks no service and gets no other view of the workspace.

- /context: how full the context of each session is, against the point where Claude Code
  compacts it; the warnings context-guard gave; whether a state was saved; the compactions.
- /gates: which gate allowed or refused what, when and why. The page is a tab of Approvals.
  What waits for an answer, and what a person answered, stays on the Approvals page: this one
  lists what the gates decided and leads there.

The file is untrusted, as the approval requests are: the terminal's user can change it. Its size,
types and ranges are checked, a row that does not fit is left out, a text is cleaned and
redacted (project.text) and escaped by the template. A figure that is not there is "Not
measured". A record older than STALE_AFTER_S is not shown as live: its figures are left out.
"""

from __future__ import annotations

import os
import re
import time

from .approvals import _absent, _json, _open_dir, _read_regular
from .economics import MISSING, tokens
from .project import Redactions, age, iso_seconds
from .project import text as clean_text

RECORD_NAME = "agent-record.json"
FORMAT = "bp-agent-record/1"
MAX_RECORD = 256 * 1024
STALE_AFTER_S = 120
CLOCKS_S = 60
ACTIVE_S = 15 * 60      # a session whose figures are older is not at work now
MAX_ROWS = 40
OPEN_ROWS = 12          # of a longer list the page shows these, and the rest behind a line
MAX_SESSIONS = 12
MAX_FIGURE = 10**12
CONTEXT_PATH, GATES_PATH = "/context", "/gates"
CONTEXT_SOURCE, GATES_SOURCE = "Context Guard", "Governance"
FIX = "Run docker compose logs workspace, then docker compose restart workspace"

GATES = {"pre_tool_check": "Tool policy", "approval_gate": "Approval gate",
         "install_gate": "Install gate", "claude_code": "Claude Code's own permissions"}
LEVELS = {0: "None", 1: "Level 1 of 4", 2: "Level 2 of 4", 3: "Level 3 of 4", 4: "Level 4 of 4"}
# Said when a refusal has no reason of its own; an allowed call without one needs none.
UNSAID = "The gate recorded no reason."
APART = "The approval gate keeps its reason apart, because it can quote what was to be sent."

# A tool of a connector, by the two shapes known here; a name of another shape stays as it is.
_WORDS = "[A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)*"
_MCP = re.compile(f"mcp__(?!plugin_)(?:claude_ai_)?({_WORDS})__({_WORDS})")

CONTEXT_BASIS = (
    "To compaction is how many percent of the window are left before Claude Code compacts the "
    "session by itself. That happens before the window is full, by about 33,000 tokens; once "
    "compactions are recorded for a window of this size, context-guard goes by those, and so does "
    "this page. The bar is the share of the whole window that is used.",
    "context-guard warns at four levels, the last when almost nothing is left. The level starts "
    "again after a compaction.",
    "Saved means the session wrote down where it was, so that it can go on after a compaction. "
    "What it wrote is not shown here.",
    "Sessions of subagents, and Claude Code outside the dashboard's Terminal, are not recorded.")
GATES_BASIS = (
    "Each line is one gate's verdict. A tool call can pass more than one gate, so the figures "
    "count verdicts, not calls.",
    "The guards against destructive commands, written credentials and shown secrets keep no "
    "record of a refusal, so theirs are missing here.",
    "A call that was allowed has a reason only when the gate recorded one.",
    "A tool's input is not shown. For a request that waits for you, Approvals shows all of it.",
    "The plugins keep these records in files that the Terminal's user can change: a record, not "
    "proof.")


# --- reading ------------------------------------------------------------------------------


def read(directory: str, now: float) -> dict:
    """The record as {"state": "live" | "absent" | "stale" | "damaged", "written", "doc"}."""
    data, missing = None, False
    fd = _open_dir(directory)
    if fd is None:
        missing = _absent(directory)
    else:
        try:
            data = _read_regular(fd, RECORD_NAME, MAX_RECORD)
            missing = data is None and _absent(f"{directory}/{RECORD_NAME}")
        finally:
            os.close(fd)
    if missing:
        return {"state": "absent", "written": None, "doc": {}}
    doc = _json(data)
    written = iso_seconds(doc.get("written"))
    if doc.get("format") != FORMAT or written is None or written > now + CLOCKS_S:
        return {"state": "damaged", "written": None, "doc": {}}
    if now - written > STALE_AFTER_S:
        return {"state": "stale", "written": written, "doc": {}}
    return {"state": "live", "written": written, "doc": doc}


def _part(record: dict, name: str) -> dict:
    part = record["doc"].get(name)
    return part if isinstance(part, dict) else {}


def _rows(part: dict, name: str, most: int = MAX_ROWS) -> list[dict]:
    rows = part.get(name)
    return [r for r in rows[:most] if isinstance(r, dict)] if isinstance(rows, list) else []


def _figure(value, most: int = MAX_FIGURE) -> int | None:
    return value if type(value) is int and 0 <= value <= most else None


def _text(value, secrets) -> str | None:
    return (clean_text(value, secrets) or None) if isinstance(value, str) else None


def _at(row: dict, now: float, name: str = "at") -> float | None:
    at = iso_seconds(row.get(name))
    return at if at is not None and at <= now + CLOCKS_S else None


def _time(at: float, now: float) -> dict:
    return {"at": at, "age": age(now - at),
            "when": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at)),
            "iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))}


def _s(n: int, one: str) -> str:
    return f"{n:,} {one}{'' if n == 1 else 's'}"


def _why(record: dict, now: float, when) -> dict | None:
    """Why no figure of the record is shown, or None while it is live."""
    if record["state"] == "live":
        return None
    if record["state"] == "absent":
        return {"state": "empty", "word": "Nothing yet",
                "line": "The workspace has not written its record yet. It writes one while it "
                        "runs.", "fix": f"If this stays: {FIX}"}
    if record["state"] == "stale":
        return {"state": "stale", "word": "Stale",
                "line": f"The last record is from {age(now - record['written'])}.",
                "last_good": when(record["written"]), "fix": f"Fix: {FIX}"}
    return {"state": "down", "word": "Not readable",
            "line": "The workspace's record is not in the form this page reads.",
            "last_good": "unknown", "fix": f"Fix: {FIX}"}


# --- context-guard ------------------------------------------------------------------------


def _session(row: dict, now: float, secrets) -> dict | None:
    at = _at(row, now)
    if at is None:
        return None
    left, saved = _figure(row.get("left"), 100), _at(row, now, "saved")
    level, calls = _figure(row.get("level"), 4) or 0, _figure(row.get("calls"))
    return {**_time(at, now), "id": _text(row.get("id"), secrets) or "unknown",
            "folder": _text(row.get("folder"), secrets) or "No project folder",
            "model": _text(row.get("model"), secrets) or "Model not recorded",
            "left": _figure(row.get("to_compaction"), 100),
            "used": None if left is None else 100 - left,
            "tokens_word": _of_window(_figure(row.get("tokens")), _figure(row.get("window"))),
            "level": level, "level_word": LEVELS[level],
            "calls": None if calls is None else _s(calls, "tool call"),
            "saved": _time(saved, now) if saved is not None else None,
            "active": now - at <= ACTIVE_S}


def _of_window(used: int | None, window: int | None) -> str:
    if used is None or window is None:
        return "tokens not measured"
    return f"{tokens(used)} of {tokens(window)} tokens used"


def _warning(row: dict, now: float, secrets) -> dict | None:
    at, level = _at(row, now), _figure(row.get("level"), 4)
    if at is None or not level:
        return None
    used = _figure(row.get("tokens"))
    lead = ("Reminder: the state was still not saved" if row.get("trigger") == "unsaved-reminder"
            else "Context running low")
    about = [f"{tokens(used)} tokens used" if used else None, _text(row.get("model"), secrets),
             _named(row, secrets)]
    return {**_time(at, now), "level": level, "text": lead,
            "about": " · ".join(a for a in about if a)}


def _named(row: dict, secrets) -> str | None:
    name = _text(row.get("id"), secrets)
    return f"session {name}" if name else None


def _compaction(row: dict, now: float, secrets) -> dict | None:
    at = _at(row, now)
    if at is None:
        return None
    left, saved = _figure(row.get("left"), 100), row.get("saved")
    kind = ("Automatic compaction" if row.get("kind") == "auto" else
            "Compaction by hand" if left is not None else "Compaction")
    about = [f"{left}% of the window left" if left is not None else "Left: not measured",
             _text(row.get("model"), secrets), _named(row, secrets)]
    word, tone = {True: ("State saved", "ok"), False: ("Not saved", "hold")}.get(
        saved if isinstance(saved, bool) else None, ("Not recorded", "idle"))
    return {**_time(at, now), "text": kind, "saved": word, "tone": tone,
            "about": " · ".join(a for a in about if a)}


def _all(rows: list[dict], make, now: float, secrets) -> list[dict]:
    return [made for row in rows if (made := make(row, now, secrets))]


def context_view(record: dict, now: float, when, secrets=()) -> dict:
    """The Context Guard page. The tiles are the newest session's."""
    why = _why(record, now, when)
    if why:
        return why
    secrets, part = Redactions(list(secrets)), _part(record, "context")
    if part.get("state") not in ("read", "partly"):
        if part.get("state") == "none":
            return {"state": "empty", "word": "Nothing yet",
                    "line": "context-guard has recorded no session yet.",
                    "fix": "Its record begins with the first Claude Code session in the Terminal"}
        return {"state": "down", "word": "Not readable", "last_good": "unknown",
                "line": "context-guard's own record could not be read.", "fix": f"Fix: {FIX}"}
    sessions = _all(_rows(part, "sessions", MAX_SESSIONS), _session, now, secrets)
    warnings = _all(_rows(part, "warnings"), _warning, now, secrets)
    compactions = _all(_rows(part, "compactions"), _compaction, now, secrets)
    out = {"state": "live", "word": "Live", "checked": when(record["written"]),
           "sessions": sessions, "warnings": warnings, "compactions": compactions,
           "tiles": [], "newest": None, "active": False,
           "partly": "One of context-guard's logs could not be read, so lines may be missing."
                     if part["state"] == "partly" else None}
    if sessions:
        s = sessions[0]
        out["active"], out["left"] = s["active"], s["left"]
        out["newest"] = (f"The newest session: {s['folder']}, {s['model']}, session {s['id']}, "
                         f"last seen {s['age']}"
                         + (f", {s['calls']} since its last compaction." if s["calls"] else "."))
        out["tiles"] = [
            {"label": "To compaction", "value": MISSING if s["left"] is None else f"{s['left']}%",
             "note": s["tokens_word"][:1].upper() + s["tokens_word"][1:], "used": s["used"],
             "level": s["level"]},
            {"label": "Warning level", "value": s["level_word"],
             "note": "Since its last compaction"},
            {"label": "State saved", "value": s["saved"]["age"].capitalize() if s["saved"]
             else "Not yet", "note": s["saved"]["when"] if s["saved"] else
             "Nothing to go on from after a compaction"}]
    return out


# --- the gates ----------------------------------------------------------------------------


def _gate(value, secrets) -> str:
    return GATES.get(value) if isinstance(value, str) and value in GATES else (
        _text(value, secrets) or "No gate named")


def _tool(name: str | None) -> tuple[str | None, str | None]:
    """A tool's name in words, and the exact name when that is another."""
    found = _MCP.fullmatch(name) if name else None
    return (": ".join(w.replace("_", " ") for w in found.groups()), name) if found else (name, None)


def _verdict(row: dict, now: float, secrets) -> dict | None:
    at = _at(row, now)
    if at is None or not isinstance(row.get("allowed"), bool):
        return None
    apart = row.get("gate") == "approval_gate"
    tool, exact = _tool(_text(row.get("tool"), secrets))
    return {**_time(at, now), "gate": _gate(row.get("gate"), secrets),
            "tool": tool or ("A command" if row.get("gate") == "install_gate" else
                             "No tool named"),
            "exact": exact,
            "allowed": row["allowed"],
            "reason": _text(row.get("reason"), secrets) or (
                APART if apart else None if row["allowed"] else UNSAID),
            # Approvals, or its lines of the activity feed, tell of it already.
            "asked": row.get("request") is True}


def gates_view(record: dict, now: float, when, secrets=()) -> dict:
    """The gate records: the last 24 hours by gate, and the newest verdicts."""
    why = _why(record, now, when)
    if why:
        return why
    secrets, part = Redactions(list(secrets)), _part(record, "gates")
    states = [part.get("audit"), part.get("installs")]
    if "read" not in states:
        if states == ["none", "none"]:
            return {"state": "empty", "word": "Nothing yet",
                    "line": "No gate has recorded a verdict yet.",
                    "fix": "The records begin with the first Claude Code session in the Terminal"}
        return {"state": "down", "word": "Not readable", "last_good": "unknown",
                "line": "The governance records could not be read.", "fix": f"Fix: {FIX}"}
    day = []
    for row in _rows(part, "day"):
        allowed, refused = _figure(row.get("allowed")), _figure(row.get("refused"))
        if allowed is not None and refused is not None:
            day.append({"name": _gate(row.get("gate"), secrets), "allowed": allowed,
                        "refused": refused})
    refused = _all(_rows(part, "refused"), _verdict, now, secrets)
    allowed = _all(_rows(part, "allowed"), _verdict, now, secrets)
    counted = states[0] == "read"
    left_out = _figure(part.get("gates_left_out"))
    least = ("" if part.get("whole") is True and left_out == 0 and "unreadable" not in states
             else "at least ")

    def total(name: str) -> str:
        return f"{least}{sum(row[name] for row in day):,}".capitalize() if counted else MISSING

    missing = [text for state, text in (
        (states[0], "The gates' own audit store could not be read: only the install gate is "
                    "listed."),
        (states[1], "The install gate's log could not be read: its verdicts are missing."))
        if state == "unreadable"]
    if left_out:
        missing.append(f"Left out of the totals and of the list by gate: {_s(left_out, 'gate')} "
                       "with the fewest verdicts.")
    return {"state": "live", "word": "Live", "checked": when(record["written"]), "day": day,
            "refused": refused, "allowed": allowed, "missing": missing,
            "tiles": [
                {"label": "Refused", "value": total("refused"), "note": "In the last 24 hours"},
                {"label": "Allowed", "value": total("allowed"), "note": "In the last 24 hours"},
                {"label": "Newest refusal",
                 "value": refused[0]["age"].capitalize() if refused else "None recorded",
                 "note": f"{refused[0]['gate']} · {refused[0]['tool']}" if refused else
                 "No gate has refused anything"}]}


# --- the activity feed --------------------------------------------------------------------


def feed_rows(context: dict, gates: dict) -> list[dict]:
    """What the activity feed adds: the compactions, and the refusals nobody was asked about.
    A verdict on a request is told by the approvals' own lines there."""
    said = {"ok": "state saved", "hold": "state not saved",
            "idle": "whether a state was saved is not recorded"}
    rows = [{"at": c["at"], "source": CONTEXT_SOURCE,
             "text": f"{c['text']}, {said[c['tone']]} ({c['about']})"}
            for c in context.get("compactions", ())]
    return rows + [{"at": r["at"], "source": GATES_SOURCE,
                    "text": f"{r['gate']} refused {r['tool']}. {r['reason']}"}
                   for r in gates.get("refused", ()) if not r["asked"]]
