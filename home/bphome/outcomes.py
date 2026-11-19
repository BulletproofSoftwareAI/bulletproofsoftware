"""The System view's task-outcomes panel (plan Task 2.5; docs/dashboard.md, System).

metrics-engine measures the tasks the conductor's agents finish, from the routing log
it pulls from event-router. The home app reads its figures for the last 7 days,
GET /api/outcomes?period=7d, through the gateway relay of metrics-engine's own
container (metrics-engine:8180, plan Revision 8), with its copy of metrics-engine's API token
(/secrets/bphome/metrics-engine-api-token, the shared-secrets copy; the component has
one token for reads and writes, so the copy is the full token until it has a
read-only class). The collector asks every 10 s, like any light; the answer is not a
light (the metrics-engine light is its own check, through its gateway's
/healthz/services on metrics-engine:8099), so it never changes /healthz or the health
count. The page
renders the panel from this cache and never waits on the source.

Freshness (plan Revision 6, call 17): figures older than 30 s are never shown as live;
the panel then says "Stale" with the time of its last good answer and shows none of
them. When metrics-engine is down or refuses the token, the panel says so with the
reason and a fix line. Only numbers are taken from the answer, each checked for its
type and range; no text from it reaches the page. Cost per outcome is left out: a
value figure belongs to Economics, never here.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass

from .collector import ProbeError, Result, Source
from .lights import BY_NAME

KEY = "metrics-outcomes"
HOST = "metrics-engine"
PORT = 8180
PATH = "/api/outcomes?period=7d"
STALE_AFTER_S = 30
TOKEN_REFUSED = "refused the home app's token"
# The first words of the metrics-engine check's line when it serves its numbers but
# cannot pull new events (images/python-services/rootfs/opt/bp/services/metrics-engine/
# data/check).
DEGRADED_PREFIX = "metrics-engine: degraded: "
FIX = BY_NAME["metrics-engine"].fix
TOKEN_FIX = ("The home app and metrics-engine hold different tokens. Run docker compose up -d "
             "--force-recreate init, then docker compose restart metrics-engine front")
STALE_FIX = ("The outcomes have not been refreshed. Run docker compose logs front, then docker "
             "compose restart front")
EMPTY = ("No task has finished in the last 7 days. Each task that ends, done, failed or "
         "handed on, is counted here once metrics-engine reads it from the event router.")


@dataclass
class OutcomesCache:
    """The last figures metrics-engine answered, and when."""
    figures: dict | None = None
    fetched_at: float | None = None


# --- checking the answer -----------------------------------------------------------------


def _field(doc: dict, section: str, name: str):
    part = doc.get(section)
    if not isinstance(part, dict) or name not in part:
        raise ValueError(f"{section}.{name} is missing")
    return part[name]


def _count(doc: dict, section: str, name: str) -> int:
    value = _field(doc, section, name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{section}.{name} is not a count")
    return value


def _rate(doc: dict, section: str, name: str) -> float:
    value = _field(doc, section, name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError(f"{section}.{name} is not a rate between 0 and 1")
    return float(value)


def _seconds(doc: dict, section: str, name: str) -> float | None:
    value = _field(doc, section, name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise ValueError(f"{section}.{name} is not a number of seconds")
    return float(value)


def normalize(doc) -> dict:
    """metrics-engine's answer, checked field by field; ValueError names the field."""
    if not isinstance(doc, dict):
        raise ValueError("the answer is not an object")
    total = _count(doc, "completion_rate", "total")
    completed = _count(doc, "completion_rate", "completed")
    if completed > total:
        raise ValueError("completion_rate counts more completed tasks than finished")
    figures = {
        "total": total,
        "completed": completed,
        "completed_rate": _rate(doc, "completion_rate", "value"),
        "first_pass_rate": _rate(doc, "first_pass_rate", "value"),
        "median_s": _seconds(doc, "ttr", "median_sec"),
        "ttr_samples": _count(doc, "ttr", "samples"),
        "recovered": _count(doc, "recovery_rate", "recovered"),
        "failed": _count(doc, "recovery_rate", "failed_initially"),
    }
    if figures["recovered"] > figures["failed"]:
        raise ValueError("recovery_rate counts more recovered tasks than failed")
    return figures


# --- the source --------------------------------------------------------------------------


def outcomes_source(store, cache: OutcomesCache, clock=time.time, host: str = HOST,
                    port: int = PORT) -> Source:
    """The panel's data: GET /api/outcomes?period=7d with the token."""
    from .probes import http_get

    async def probe() -> dict[str, Result]:
        bearer = store.read("metrics-engine-api-token")
        status, body = await http_get(host, port, PATH, (("Authorization", f"Bearer {bearer}"),))
        if status == 401:
            return {KEY: Result("red", f"{KEY}: metrics-engine {TOKEN_REFUSED}", TOKEN_FIX)}
        if status == 503:
            return {KEY: Result("red", f"{KEY}: metrics-engine runs without its API token")}
        if status != 200:
            return {KEY: Result("red", f"{KEY}: GET /api/outcomes answered {status}")}
        try:
            doc = json.loads(body)
        except ValueError:
            raise ProbeError("the outcomes were refused: not JSON") from None
        try:
            figures = normalize(doc)
        except ValueError as exc:
            raise ProbeError(f"the outcomes were refused: {exc}") from None
        cache.figures, cache.fetched_at = figures, clock()
        n = figures["total"]
        return {KEY: Result("green", f"{KEY}: ok: metrics-engine answered the last 7 days ({n} "
                                     f"task{'' if n == 1 else 's'} finished)")}

    return Source(KEY, (KEY,), probe)


# --- the panel's view --------------------------------------------------------------------


def duration(seconds: float) -> str:
    """A time to result, in words."""
    if seconds < 1:
        return "under 1 s"
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60} s"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    days = s // 86400
    return f"{days} day{'' if days == 1 else 's'}"


def percent(rate: float) -> str:
    return f"{round(rate * 100)}%"


def figures_view(f: dict) -> list[tuple[str, str, str | None]]:
    """(label, figure, detail) per line, in the panel's order."""
    measured = f["completed"] > 0
    median = f["median_s"] if f["ttr_samples"] > 0 else None
    return [
        ("Tasks finished", str(f["total"]), None),
        ("Completed", percent(f["completed_rate"]), f"{f['completed']} of {f['total']}"),
        ("First pass", percent(f["first_pass_rate"]) if measured else "not measured", None),
        ("Median time to result", duration(median) if median is not None else "not measured",
         None),
        ("Recovered after a failure",
         f"{f['recovered']} of {f['failed']}" if f["failed"] else "no failures", None),
    ]


def degraded_note(light) -> str | None:
    """The metrics-engine light's reason when it is up but not counting new events."""
    if light is None:
        return None
    if light.state == "amber" or light.reason.startswith(DEGRADED_PREFIX):
        return f"Not counting new events: {light.reason}"
    return None


def panel_view(entry, light, cache: OutcomesCache, now: float, when) -> dict:
    """What the panel shows now. ``entry`` is this source's cache entry, ``light`` the
    metrics-engine light's."""
    view = {"note": None, "checked": None, **panel_state(entry, cache, now, when)}
    if view["state"] in ("live", "empty") and light is not None \
            and now - light.checked_at <= STALE_AFTER_S:
        view["note"] = degraded_note(light)
    return view


def panel_state(entry, cache: OutcomesCache, now: float, when) -> dict:
    if entry is None:
        return {"state": "checking", "word": "Checking"}
    if now - entry.checked_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale",
                "line": f"No answer from metrics-engine for {int(now - entry.checked_at)} s.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    if entry.state != "green":
        if TOKEN_REFUSED in entry.reason:
            word = "Refused"
        elif "not reachable" in entry.reason or "no answer within" in entry.reason:
            word = "Not reachable"
        else:
            word = "Down"
        return {"state": "down", "word": word, "line": entry.reason,
                "last_good": when(cache.fetched_at), "fix": entry.fix or FIX}
    if cache.figures is None or cache.fetched_at is None:
        return {"state": "checking", "word": "Checking"}
    if now - cache.fetched_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale",
                "line": f"The last figures from metrics-engine are {int(now - cache.fetched_at)} "
                        f"s old.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    checked = when(cache.fetched_at)
    if cache.figures["total"] == 0:
        return {"state": "empty", "word": "No tasks yet", "line": EMPTY, "checked": checked}
    return {"state": "live", "word": "Live", "figures": figures_view(cache.figures),
            "checked": checked}
