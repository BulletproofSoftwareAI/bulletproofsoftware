"""The current-project band (Task 1.8; plan Revision 6, calls 15, 17 and 19).

"Current project" is the live conductor run (owner ruling, docs/dashboard.md). The home
app never reads /work: bp-project-state, in its own container project-state, does, and
serves a small summary on the internal network "work" behind a token
(/secrets/bphome/project-state-token, a copy of the exporter's own). The collector asks for
it every 10 s like any light, through that container's gateway (project-state:8180), and
keeps the outcome under an entry of its own, BAND_ENTRY, which no page lists as a light:
the light "Project state" is that container's gateway verdict, like every service light
(Milestone 4, slice S8; until then this request was also the light, named workspace). The
page renders the band from this cache and never waits on the exporter.

Freshness (call 17): a summary older than 30 s is never shown as live. The band then
says "Stale" with the time of its last good answer and shows none of the run's data.
The run's own age, the state file's modification time, reads "last update X ago" and
is never called stale. When the exporter is down or refuses the token, the band says
so with the light's reason and fix line; the rest of the page is unaffected.

Untrusted text: everything in the summary was written by an agent. It is checked here
again (types, lengths, control characters, at most 300 characters per string), every
current secret value is redacted from it, and Jinja2's autoescape renders it as text.
Nothing from it becomes a link, a class name or a request. A gate whose value is not
one word of the status shape is left out here too, never shown as a placeholder; a word
the page does not know (not rooted in GATE_STATUSES) is shown, in the neutral colour.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .collector import ProbeError, Result, Source
from .sanitize import REDACTED, _forms

SCHEMA = "bp-project-state/1"
TOKEN = "project-state-token"
# The collector entry of the band's own request: the band's, not a light.
BAND_ENTRY = "project-band"
# Where the exporter answers: its container's gateway relay, by its compose name. Constants,
# as every address a credential is sent to (the token goes in this request's header).
EXPORTER = ("project-state", 8180)
MAX_TEXT = 300
MAX_BODY = 512 * 1024
MAX_ITEMS = 24
MAX_SKIPPED = 10
MAX_PROBLEMS = 10
# The limits of the exporter's "progress" (docs/project-status-data.md).
MAX_TASKS = 1000
MAX_CHOICES = 50
MAX_HOURS = 10_000
MAX_TIME = 4102444800  # 2100-01-01
TASK_STATES = ("done", "in_progress", "blocked", "failed", "todo", "skipped")
RECORD_WAIT_S = 1  # the longest the band waits for the history to be written
STALE_AFTER_S = 30
RUN_LIVE_S = 86400  # a run that was last updated longer ago is not called live
MAX_STEP = 24  # characters of a milestone's name on the track
STALE_FIX = ("The band has not been refreshed. Run docker compose logs bphome, then docker "
             "compose restart bphome")
TOKEN_FIX = ("The home app and the exporter hold different tokens. Run docker compose up -d "
             "--force-recreate init, then docker compose restart project-state bphome")
TOKEN_REFUSED = "refused the home app's token"
STATES = ("done", "current", "upcoming", "unknown")
# The status words of a gate, by colour: the exporter's GATE_STATUSES (the kernel
# schema's canonical values and the long-tail words it names; a test compares the two
# lists). A status word may be followed by "-" or "_" and more of the same shape, up to
# MAX_STATUS characters, and then takes the colour of the word it starts with. A word of
# that shape rooted in none of them is an unrecognized status: shown, in the neutral
# colour ("idle"). The value itself is always shown as the word, so colour is never the
# only signal.
GATE_KINDS = {
    "ok": frozenset({"pass", "approved", "aligned", "completed", "advisory_pass_with_findings",
                     "approved_with_conditions", "pass_with_notes"}),
    "fail": frozenset({"fail", "block", "needs_rework", "drift"}),
    "wait": frozenset({"pending", "in_progress", "ambiguous"}),
    "idle": frozenset({"skipped", "skip", "not_applicable"}),
}
GATE_STATUSES = frozenset().union(*GATE_KINDS.values())
# The exporter's STATUS_FORMS, each with the status word whose colour it takes.
STATUS_FORMS = {"passed": "pass", "failed": "fail", "blocked": "block"}
MIN_PART = 4  # the shortest beginning of a secret value that is redacted at a cut
UNNAMED = "unnamed"  # a gate whose name is empty
# What holds a run up, as the exporter sends it (its SEVERITIES, MAX_FIGURE and RESUME). The
# command is shown to be copied into a terminal, so nothing but its exact form is kept.
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
MAX_FIGURE = 10**15
RESUME = re.compile(r"/conductor-dev:conduct resume --token-cap "
                    r"(?:none|[0-9]{1,12}(?:\.[0-9]{1,3})?[kKmM]?)")
STATUS_SHAPE = re.compile(r"[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*")
MAX_STATUS = 64


@dataclass
class ProjectCache:
    """The last summary the exporter answered, and when."""
    summary: dict | None = None
    fetched_at: float | None = None
    secrets: list[str] = field(default_factory=list)


# --- checking the summary ----------------------------------------------------------------


def collapse(value: str) -> str:
    """value with control, format and line-separator characters and runs of white space
    as one space each, none at either end: what the exporter's clean() does too."""
    out, space = [], False
    for ch in value:
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Cs"):
            space = True
            continue
        if space and out:
            out.append(" ")
        space = False
        out.append(ch)
    return "".join(out)


class Redactions(list):
    """The secret values with their written forms worked out once, for a summary of many
    texts; text() takes it wherever it takes the plain list."""

    def __init__(self, secrets: list[str]):
        super().__init__(secrets)
        self.forms = forms_of(secrets)


def forms_of(secrets: list[str]) -> list[str]:
    # A secret value may hold a tab or a line break: it is looked for as it is, before
    # the spaces are collapsed, and as it reads once collapsed (the exporter has already
    # collapsed the text it sends).
    forms = {f for v in secrets if v for f in _forms(v) if f}
    return sorted(forms | {c for f in forms if (c := collapse(f))}, key=len, reverse=True)


def text(value, secrets: list[str], partial: bool = True) -> str:
    """One untrusted string: control, format and line-separator characters become
    spaces, secret values are redacted (and, unless partial is False, the beginning of
    one, MIN_PART characters or more, at the end of the text, where a cut may have left
    it), at most 300 characters."""
    if not isinstance(value, str):
        raise ValueError("a text field is not a string")
    forms = secrets.forms if isinstance(secrets, Redactions) else forms_of(secrets)
    raw = value[:MAX_TEXT * 4]
    for form in forms:
        raw = raw.replace(form, REDACTED)
    clean = collapse(raw)
    for form in forms:
        clean = clean.replace(form, REDACTED)
    # A length limit (the exporter's or the one above) or the exporter's cut of a gate
    # value to its status word may have cut a secret value short, with or without a "…"
    # to show it: the beginning of a secret at the end of any text goes as well.
    ended = clean.endswith("…")
    body = clean[:-1] if ended else clean
    part = max((k for form in forms if form[:MIN_PART] in body
                for k in range(MIN_PART, len(form))
                if body.endswith(form[:k])), default=0) if partial else 0
    if part:
        body = body[:-part] + REDACTED
    clean = body + ("…" if ended else "")
    if len(clean) > MAX_TEXT:
        clean = clean[:MAX_TEXT - 1] + "…"
    return clean


def optional_text(value, secrets: list[str]) -> str | None:
    return None if value is None else text(value, secrets)


def iso_seconds(value) -> float | None:
    """An ISO 8601 time as seconds since 1970 (UTC when it names no offset); None for
    anything else."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        t = datetime.fromisoformat(value)
        t = (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError):
        return None
    return t if t >= 0 else None


def count(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("a count is not a non-negative integer")
    return value


def items(value) -> list:
    if not isinstance(value, list):
        raise ValueError("a list field is not a list")
    return value


def tasks_of(value) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("more"), bool):
        raise ValueError("a task count is malformed")
    return {"count": min(count(value.get("count")), 200), "more": value["more"]}


def status_of(value) -> str | None:
    """The gate value as one lower-case word of the status shape, or None when it is not
    one: free text, a date, a number, anything too long. The exporter has already cut a
    status followed by text down to its word."""
    if not isinstance(value, str):
        return None
    word = value.strip().lower()
    if len(word) > MAX_STATUS or not STATUS_SHAPE.fullmatch(word):
        return None
    return word


def status_root(value) -> str | None:
    """The known status word a gate value is or starts with, or None: not a status at
    all, or a status the kernel schema does not list (advisory). "-" and "_" are read
    alike (needs-rework is needs_rework); a form in STATUS_FORMS is its status word."""
    word = status_of(value)
    if word is None:
        return None
    canon = word.replace("-", "_")
    known = GATE_STATUSES | set(STATUS_FORMS)
    roots = [w for w in known if canon == w or canon.startswith(w + "_")]
    if not roots:
        return None
    root = max(roots, key=len)
    return STATUS_FORMS.get(root, root)


def gate_of(gate: dict, secrets: list[str]) -> dict | None:
    """One gate of the summary, or None when its value is not a status. Secret values
    are redacted before the value is lowered and checked, so a redacted value is never
    a status and no lowered copy of a secret passes."""
    value = gate.get("value")
    if not isinstance(value, str):
        return None
    word = status_of(text(value, secrets))
    if word is None:
        # A word of the fixed status vocabulary tells nothing about a secret that happens
        # to begin with it ("pass" and a secret "passphrase…"): it stays a gate.
        plain = status_of(text(value, secrets, partial=False))
        if plain is None or plain.replace("-", "_") not in GATE_STATUSES | set(STATUS_FORMS):
            return None
        word = plain
    return {"name": text(gate.get("name"), secrets) or UNNAMED, "value": word}


def time_of(value) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= MAX_TIME:
        raise ValueError("a time is not Unix seconds")
    return value


def hours_of(value) -> int | float | None:
    if value is None:
        return None
    # NaN is in no range.
    if type(value) not in (int, float) or not 0 <= value <= MAX_HOURS:
        raise ValueError("an estimate is not a number of hours")
    return value


def progress_of(value, secrets: list[str]) -> dict:
    """The status page's part of the summary, checked field by field; ValueError says what
    is wrong. Every field is present in the result, and unknown ones are left out."""
    if not isinstance(value, dict):
        raise ValueError("progress is not an object")
    listed = items(value.get("tasks"))
    tasks = [{"id": optional_text(t.get("id"), secrets), "name": text(t.get("name"), secrets),
              "state": t.get("state") if t.get("state") in TASK_STATES else "todo",
              "area": optional_text(t.get("area"), secrets),
              "hours": hours_of(t.get("estimate_hours")),
              "started_at": time_of(t.get("started_at")),
              "completed_at": time_of(t.get("completed_at")),
              "blocked_reason": optional_text(t.get("blocked_reason"), secrets),
              "blocked_since": time_of(t.get("blocked_since")),
              "waiting_for": optional_text(t.get("waiting_for"), secrets)}
             for t in listed[:MAX_TASKS]]
    decisions = [{**{k: optional_text(d.get(k), secrets)
                     for k in ("id", "status", "owner", "choice", "decided_by")},
                  "text": text(d.get("text"), secrets), "open": d.get("open") is True,
                  "blocking": d.get("blocking") is True, "date": time_of(d.get("date"))}
                 for d in items(value.get("decisions", []))[:MAX_CHOICES]]
    releases = [{"version": text(r.get("version"), secrets),
                 "released_at": time_of(r.get("released_at")),
                 "summary": optional_text(r.get("summary"), secrets)}
                for r in items(value.get("releases", []))[:MAX_ITEMS]]
    phases = [{**{k: optional_text(p.get(k), secrets) for k in ("label", "name")},
               **{k: time_of(p.get(k)) for k in ("started_at", "completed_at")}}
              for p in items(value.get("phases", []))[:MAX_ITEMS]]
    plan = value.get("plan")
    if plan is not None:
        updated = plan.get("updated_at")
        if type(updated) not in (int, float) or not 0 <= updated <= MAX_TIME:
            raise ValueError("the plan's time is not a time")
        plan = {"updated_at": updated}
    total = max(len(listed), count(value.get("tasks_total")))
    return {"tasks": tasks, "tasks_total": total,
            "partial": value.get("partial") is True or total > len(tasks),
            "decisions": decisions,
            "decisions_total": max(len(decisions), count(value.get("decisions_total", 0))),
            "releases": releases,
            "releases_total": max(len(releases), count(value.get("releases_total", 0))),
            "phases": phases, "plan": plan,
            "ended": next((e for e in ("finished", "stopped") if e == value.get("ended")), None),
            "unread": [k for k in ("decisions", "releases") if k in items(value.get("unread", []))],
            "problems": [text(p, secrets) for p in items(value.get("problems", []))[:MAX_PROBLEMS]]}


def optional_progress(value, secrets: list[str]) -> dict | None:
    """progress, or None when the exporter sends none or one this version cannot read: the
    band and the rest of the page work without it."""
    try:
        return progress_of(value, secrets)
    except (ValueError, TypeError, AttributeError):
        return None


def pause_of(value, secrets: list[str]) -> dict | None:
    """The run's pause at its token cap. The exporter sends one only for a paused run, so a
    detail that cannot be read is left out and the pause stays."""
    if value is None:
        return None
    try:
        since, note = time_of(value.get("since")), optional_text(value.get("text"), secrets)
        command = value.get("resume")
    except (ValueError, TypeError, AttributeError):
        return {"since": None, "text": None, "resume": None}
    return {"since": since, "text": note or None,
            "resume": command if isinstance(command, str) and RESUME.fullmatch(command) else None}


def must_fix_of(value, secrets: list[str]) -> dict | None:
    """The findings that block the release, or None when none are sent or they cannot be
    read."""
    try:
        found = [{**{k: optional_text(f.get(k), secrets) or None
                     for k in ("id", "title", "phase", "gate")},
                  "severity": f.get("severity") if f.get("severity") in SEVERITIES else None}
                 for f in items(value["items"])[:MAX_ITEMS]]
        return {"stopped": value.get("stopped") is True,
                "total": max(len(found), count(value.get("total"))), "items": found}
    except (ValueError, TypeError, AttributeError, KeyError):
        return None


def usage_of(value) -> dict | None:
    """The token use the state file reports, or None without a single good figure."""
    if not isinstance(value, dict):
        return None
    out = {}
    for key, kinds in (("input_tokens", (int,)), ("output_tokens", (int,)),
                       ("cost_usd", (int, float))):
        figure = value.get(key)
        # NaN is in no range.
        out[key] = figure if type(figure) in kinds and 0 <= figure <= MAX_FIGURE else None
    return out if any(v is not None for v in out.values()) else None


def normalize(doc, secrets: list[str]) -> dict:
    """The exporter's answer, checked field by field; ValueError says what is wrong."""
    secrets = Redactions(secrets)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ValueError(f"the answer is not a {SCHEMA} document")
    skipped = [{"folder": text(s["folder"], secrets), "reason": text(s["reason"], secrets)}
               for s in items(doc.get("skipped"))[:MAX_SKIPPED] if isinstance(s, dict)]
    out = {"other_runs": count(doc.get("other_runs")),
           "more_runs": bool(doc.get("more_runs") is True),
           "skipped": skipped, "skipped_total": count(doc.get("skipped_total")),
           "current": None}
    cur = doc.get("current")
    if cur is None:
        return out
    if not isinstance(cur, dict):
        raise ValueError("current is not an object")
    updated = cur.get("updated_at")
    if isinstance(updated, bool) or not isinstance(updated, (int, float)):
        raise ValueError("updated_at is not a time")
    milestones = None
    if cur.get("milestones") is not None:
        milestones = []
        for m in items(cur["milestones"])[:MAX_ITEMS]:
            if not isinstance(m, dict) or m.get("state") not in STATES:
                raise ValueError("a milestone is malformed")
            milestones.append({"label": text(m.get("label"), secrets),
                               "name": text(m.get("name"), secrets), "state": m["state"]})
    step = None
    if cur.get("step") is not None:
        s = cur["step"]
        if not isinstance(s, dict):
            raise ValueError("step is not an object")
        number = s.get("number")
        if number is not None:
            count(number)
        step = {"number": number, "name": optional_text(s.get("name"), secrets),
                "status": optional_text(s.get("status"), secrets)}
    gates, dropped = None, 0
    gates_total = count(cur.get("gates_total", 0))
    if cur.get("gates") is not None:
        listed = [g for g in items(cur["gates"])[:MAX_ITEMS] if isinstance(g, dict)]
        gates = [gate for g in listed if (gate := gate_of(g, secrets)) is not None]
        dropped = len(listed) - len(gates)
    tasks = cur.get("tasks")
    if not isinstance(tasks, dict):
        raise ValueError("tasks is not an object")
    # The open decisions (W12, 2026-11-23); an exporter without them sends neither field.
    decisions = None
    if cur.get("decisions") is not None:
        decisions = []
        for d in items(cur["decisions"])[:MAX_ITEMS]:
            if not isinstance(d, dict) or d.get("blocking") not in (None, True, False):
                raise ValueError("a decision is malformed")
            decisions.append({"text": text(d.get("text"), secrets),
                              **{k: optional_text(d.get(k), secrets)
                                 for k in ("id", "status", "owner")},
                              "blocking": d.get("blocking")})
    out["current"] = {
        "folder": text(cur.get("folder"), secrets),
        "updated_at": float(updated),
        "name": optional_text(cur.get("name"), secrets),
        "milestones": milestones,
        "milestones_total": count(cur.get("milestones_total", 0)),
        "step": step,
        "tasks": {k: tasks_of(tasks.get(k)) for k in ("completed", "blocked", "failed")},
        "gates": gates,
        # What the page left out is not counted as more gates than shown.
        "gates_total": max(len(gates or []), gates_total - dropped),
        "decisions": decisions,
        "decisions_total": max(len(decisions or []), count(cur.get("decisions_total", 0))),
        "problems": [text(p, secrets) for p in items(cur.get("problems", []))[:MAX_PROBLEMS]],
        "pause": pause_of(cur.get("pause"), secrets),
        "must_fix": must_fix_of(cur.get("must_fix"), secrets),
        "usage": usage_of(cur.get("usage")),
        "progress": optional_progress(cur.get("progress"), secrets),
    }
    return out


# --- the source --------------------------------------------------------------------------


def band_source(store, cache: ProjectCache, clock=time.time, host: str = EXPORTER[0],
                port: int = EXPORTER[1], history=None) -> Source:
    """The band's data, and the band's own entry (BAND_ENTRY): GET /v1/summary with the
    token, through the exporter's gateway. Each good summary is then recorded in
    ``history`` (projectstatus.ProjectHistory), which can neither fail nor delay the band."""
    from .probes import _first_line, http_get
    name = BAND_ENTRY

    async def probe() -> dict[str, Result]:
        token = store.read(TOKEN)
        status, body = await http_get(host, port, "/v1/summary",
                                      (("Authorization", f"Bearer {token}"),), limit=MAX_BODY)
        if status == 401:
            return {name: Result("red", f"{name}: the project-state exporter "
                                        f"{TOKEN_REFUSED}", TOKEN_FIX)}
        if status == 503:
            try:
                reason = json.loads(body)["error"]
                if not isinstance(reason, str):
                    raise TypeError
            except (ValueError, KeyError, TypeError):
                reason = _first_line(body)
            return {name: Result("red", f"{name}: the project-state exporter cannot "
                                        f"answer: {reason}")}
        if status != 200:
            return {name: Result("red", f"{name}: GET /v1/summary answered {status}")}
        secrets = store.values()
        try:
            # In a thread: a summary of 1000 tasks takes long enough to hold up a page.
            summary = await asyncio.to_thread(lambda: normalize(json.loads(body), secrets))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ProbeError(f"the exporter's answer was refused: {exc}") from None
        cache.summary, cache.fetched_at = summary, clock()
        if history is not None and summary["current"]:
            await asyncio.wait({asyncio.ensure_future(asyncio.to_thread(
                history.record, summary["current"], cache.fetched_at))}, timeout=RECORD_WAIT_S)
        run = "a current run" if summary["current"] else "no run yet"
        return {name: Result("green", f"{name}: ok: the project-state exporter read "
                                      f"/work ({run})")}

    return Source(name, (name,), probe)


# --- the band's view ---------------------------------------------------------------------


def age(seconds: float) -> str:
    """A run's own age, in words; never "stale"."""
    s = max(0, int(seconds))
    if s < 60:
        return "just now" if s < 5 else f"{s} s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    days = s // 86400
    return f"{days} day{'' if days == 1 else 's'} ago"


def gate_kind(value: str) -> str:
    root = status_root(value)
    return next((kind for kind, words in GATE_KINDS.items() if root in words), "idle")


# The words the page has for each status of GATE_KINDS.
GATE_WORDS = {
    "pass": "Passed", "approved": "Approved", "aligned": "Aligned", "completed": "Completed",
    "advisory_pass_with_findings": "Advisory pass with findings",
    "approved_with_conditions": "Approved with conditions", "pass_with_notes": "Passed with notes",
    "fail": "Failed", "block": "Blocked", "needs_rework": "Needs rework", "drift": "Drift",
    "pending": "Not started", "in_progress": "Running", "ambiguous": "Ambiguous",
    "skipped": "Skipped", "skip": "Skipped", "not_applicable": "Not applicable"}
# More gates than this stand below the milestones in columns: beside them they would make the
# band several times as high as its other half.
MAX_GATES_BESIDE = 12


def gate_words(value: str) -> str:
    """A gate's status in plain words; one the page has no words for as the
    summary has it (in small letters), underscores as spaces."""
    known = value.casefold().replace("-", "_")
    return GATE_WORDS.get(STATUS_FORMS.get(known, known), value.replace("_", " "))


def gate_name(name: str) -> str:
    said = name.replace("_", " ")
    return said[:1].upper() + said[1:]


def task_counts(tasks: list[dict]) -> dict[str, int]:
    """How many tasks are in each state: the numbers of the band and of the status page."""
    return {state: sum(1 for t in tasks if t["state"] == state) for state in TASK_STATES}


def tasks_line(run: dict) -> list[str]:
    """The band's counts, from the tasks the status page counts. An older exporter sends only
    the lengths of the state file's lists, which miss what its task_queue says."""
    if (progress := run.get("progress")) is not None:
        counts = task_counts(progress["tasks"])
        return [f"{counts[k]:,} {k}" for k in ("done", "blocked", "failed")] \
            if progress["tasks"] else []
    tasks, parts = run["tasks"], []
    for key, word in (("completed", "done"), ("blocked", "blocked"), ("failed", "failed")):
        t = tasks.get(key)
        if t is not None:
            parts.append(f"{t['count']:,}{'+' if t['more'] else ''} {word}")
    return parts


def short_milestone(name: str) -> str:
    """A milestone's name as the track has room for: without a leading "Milestone 2:", up to
    its first bracket or semicolon, and whole words of at most MAX_STEP characters."""
    rest = re.sub(r"(?i)^\s*(?:milestone|phase|step)\s+\d\w*\s*:\s*", "", name)
    short = re.split(r"[(\[{;]", rest, maxsplit=1)[0].strip() or name
    if len(short) <= MAX_STEP:
        return short
    cut = short[:MAX_STEP]
    return (cut.rsplit(" ", 1)[0] if " " in cut else cut[:-1]).rstrip(" ,.:-") + "\u2026"


def band_view(entry, cache: ProjectCache, now: float, when, spec_fix: str) -> dict:
    """What the band shows now. ``entry`` is the collector's entry of the band's own
    request (BAND_ENTRY)."""
    view = band_state(entry, cache, now, when, spec_fix)
    return {"skipped": [], "skipped_total": 0, "other_runs": 0, "more_runs": False, **view}


def band_state(entry, cache: ProjectCache, now: float, when, spec_fix: str) -> dict:
    if entry is None:
        return {"state": "checking", "word": "Checking"}
    if now - entry.checked_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale",
                "line": f"No answer from the project-state exporter for "
                        f"{int(now - entry.checked_at)} s.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    if entry.state != "green":
        refused = TOKEN_REFUSED in entry.reason
        return {"state": "down", "word": "Refused" if refused else "Not reachable",
                "line": entry.reason, "last_good": when(cache.fetched_at),
                "fix": entry.fix or spec_fix}
    if cache.summary is None or cache.fetched_at is None:
        return {"state": "checking", "word": "Checking"}
    if now - cache.fetched_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale",
                "line": "The last summary from the project-state exporter is "
                        f"{int(now - cache.fetched_at)} s old.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    summary = cache.summary
    view = {"skipped": summary["skipped"], "skipped_total": summary["skipped_total"],
            "other_runs": summary["other_runs"], "more_runs": summary["more_runs"]}
    cur = summary["current"]
    if cur is None:
        return {**view, "state": "empty", "word": "No run yet"}
    # Drawn in plain words; what the state file records stays beside them.
    gates = [{**g, "kind": gate_kind(g["value"]), "says": gate_name(g["name"]),
              "result": gate_words(g["value"])} for g in cur["gates"] or []]
    since = now - cur["updated_at"]
    old = since > RUN_LIVE_S
    partial = cur.get("progress") is not None and cur["progress"]["partial"]
    paused = cur.get("pause") is not None
    return {**view, "state": "run", "paused": paused,
            "word": "Paused" if paused else f"Last update {age(since)}" if old else "Live",
            "run": cur, "title": cur["name"] or cur["folder"],
            "age": None if old and not paused else age(since), "gates": gates,
            "milestones": [{**m, "short": short_milestone(m["name"])}
                           for m in cur["milestones"] or []],
            "gates_many": len(gates) > MAX_GATES_BESIDE,
            "gates_more": max(0, cur["gates_total"] - len(gates)),
            "milestones_more": max(0, cur["milestones_total"] - len(cur["milestones"] or [])),
            "decisions": cur["decisions"],
            # open_decisions present but out of form: the exporter sends none and says why
            # in problems, so the view must not say the run has none.
            "decisions_unreadable": cur["decisions"] is None and any(
                p.startswith("open_decisions:") for p in cur["problems"]),
            "decisions_more": max(0, cur["decisions_total"] - len(cur["decisions"] or [])),
            "tasks": tasks_line(cur), "tasks_label": "Listed tasks" if partial else "Tasks"}
