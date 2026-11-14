"""The current-project band (Task 1.8; plan Revision 6, calls 15, 17 and 19).

"Current project" is the live conductor run (owner ruling, docs/dashboard.md). The home
app never reads /work: bp-project-state in -workspace does, and serves a small summary
on the internal network "work" behind a token (/secrets/bphome/project-state-token, a
copy of the exporter's own). The collector asks for it every 10 s like any light; the
same request is the workspace light. The page renders the band from this cache and
never waits on the exporter.

Freshness (call 17): a summary older than 30 s is never shown as live. The band then
says "Stale" with the time of its last good answer and shows none of the run's data.
The run's own age, the state file's modification time, reads "last update X ago" and
is never called stale. When the exporter is down or refuses the token, the band says
so with the light's reason and fix line; the rest of the page is unaffected.

Untrusted text: everything in the summary was written by an agent. It is checked here
again (types, lengths, control characters, at most 300 characters per string), every
current secret value is redacted from it, and Jinja2's autoescape renders it as text.
Nothing from it becomes a link, a class name or a request.
"""

from __future__ import annotations

import json
import time
import unicodedata
from dataclasses import dataclass, field

from .collector import ProbeError, Result, Source
from .sanitize import REDACTED, _forms

SCHEMA = "bp-project-state/1"
TOKEN = "project-state-token"
MAX_TEXT = 300
MAX_BODY = 512 * 1024
MAX_ITEMS = 24
MAX_SKIPPED = 10
MAX_PROBLEMS = 10
STALE_AFTER_S = 30
STALE_FIX = ("The band has not been refreshed. Run docker compose logs front, then docker "
             "compose restart front")
TOKEN_FIX = ("The home app and the exporter hold different tokens. Run docker compose up -d "
             "--force-recreate init, then docker compose restart workspace front")
TOKEN_REFUSED = "refused the home app's token"
STATES = ("done", "current", "upcoming", "unknown")
# How a gate's value is drawn: a canonical value of the kernel schema's list gets its
# colour; the value itself is always the word, so colour is never the only signal.
GATE_OK = {"pass", "passed", "approved", "aligned", "completed", "advisory_pass_with_findings",
           "approved_with_conditions", "pass_with_notes", "true"}
GATE_FAIL = {"fail", "failed", "block", "blocked", "needs_rework", "drift", "false"}
GATE_WAIT = {"pending", "in_progress", "ambiguous", "waiting"}


@dataclass
class ProjectCache:
    """The last summary the exporter answered, and when."""
    summary: dict | None = None
    fetched_at: float | None = None
    secrets: list[str] = field(default_factory=list)


# --- checking the summary ----------------------------------------------------------------


def text(value, secrets: list[str]) -> str:
    """One untrusted string: control, format and line-separator characters become
    spaces, secret values are redacted, at most 300 characters."""
    if not isinstance(value, str):
        raise ValueError("a text field is not a string")
    out, space = [], False
    for ch in value[:MAX_TEXT * 4]:
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Cs"):
            space = True
            continue
        if space and out:
            out.append(" ")
        space = False
        out.append(ch)
    clean = "".join(out)
    for form in sorted({f for v in secrets if v for f in _forms(v) if f}, key=len, reverse=True):
        clean = clean.replace(form, REDACTED)
    if len(clean) > MAX_TEXT:
        clean = clean[:MAX_TEXT - 1] + "…"
    return clean


def optional_text(value, secrets: list[str]) -> str | None:
    return None if value is None else text(value, secrets)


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


def normalize(doc, secrets: list[str]) -> dict:
    """The exporter's answer, checked field by field; ValueError says what is wrong."""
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
    gates = None
    if cur.get("gates") is not None:
        gates = [{"name": text(g.get("name"), secrets), "value": text(g.get("value"), secrets)}
                 for g in items(cur["gates"])[:MAX_ITEMS] if isinstance(g, dict)]
    tasks = cur.get("tasks")
    if not isinstance(tasks, dict):
        raise ValueError("tasks is not an object")
    out["current"] = {
        "folder": text(cur.get("folder"), secrets),
        "updated_at": float(updated),
        "name": optional_text(cur.get("name"), secrets),
        "milestones": milestones,
        "milestones_total": count(cur.get("milestones_total", 0)),
        "step": step,
        "tasks": {k: tasks_of(tasks.get(k)) for k in ("completed", "blocked", "failed")},
        "gates": gates,
        "gates_total": count(cur.get("gates_total", 0)),
        "problems": [text(p, secrets) for p in items(cur.get("problems", []))[:MAX_PROBLEMS]],
    }
    return out


# --- the source --------------------------------------------------------------------------


def workspace_source(store, cache: ProjectCache, clock=time.time, host: str = "workspace",
                     port: int = 8300) -> Source:
    """The workspace light, and the band's data: GET /v1/summary with the token."""
    from .probes import _first_line, http_get

    async def probe() -> dict[str, Result]:
        token = store.read(TOKEN)
        status, body = await http_get(host, port, "/v1/summary",
                                      (("Authorization", f"Bearer {token}"),), limit=MAX_BODY)
        if status == 401:
            return {"workspace": Result("red", f"workspace: the project-state exporter "
                                               f"{TOKEN_REFUSED}", TOKEN_FIX)}
        if status == 503:
            try:
                reason = json.loads(body)["error"]
                if not isinstance(reason, str):
                    raise TypeError
            except (ValueError, KeyError, TypeError):
                reason = _first_line(body)
            return {"workspace": Result("red", f"workspace: the project-state exporter cannot "
                                               f"answer: {reason}")}
        if status != 200:
            return {"workspace": Result("red", f"workspace: GET /v1/summary answered {status}")}
        secrets = store.values()
        try:
            summary = normalize(json.loads(body), secrets)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ProbeError(f"the exporter's answer was refused: {exc}") from None
        cache.summary, cache.fetched_at = summary, clock()
        run = "a current run" if summary["current"] else "no run yet"
        return {"workspace": Result("green", f"workspace: ok: the project-state exporter read "
                                             f"/work ({run})")}

    return Source("workspace", ("workspace",), probe)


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
    v = value.strip().lower()
    if v in GATE_OK:
        return "ok"
    if v in GATE_FAIL:
        return "fail"
    if v in GATE_WAIT:
        return "wait"
    return "idle"


def tasks_line(tasks: dict) -> list[str]:
    parts = []
    for key, word in (("completed", "done"), ("blocked", "blocked"), ("failed", "failed")):
        t = tasks.get(key)
        if t is not None:
            parts.append(f"{t['count']}{'+' if t['more'] else ''} {word}")
    return parts


def band_view(entry, cache: ProjectCache, now: float, when, spec_fix: str) -> dict:
    """What the band shows now. ``entry`` is the workspace light's cache entry."""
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
    gates = [{**g, "kind": gate_kind(g["value"])} for g in cur["gates"] or []]
    return {**view, "state": "run", "word": "Live", "run": cur,
            "title": cur["name"] or cur["folder"],
            "age": age(now - cur["updated_at"]), "gates": gates,
            "gates_more": max(0, cur["gates_total"] - len(gates)),
            "milestones_more": max(0, cur["milestones_total"] - len(cur["milestones"] or [])),
            "tasks": tasks_line(cur["tasks"])}
