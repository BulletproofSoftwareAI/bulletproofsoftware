"""The Economics view and the overview's Economics panel: token use and what it would cost on
the API, from what the suite records.

Three sources can hold such figures; each is shown for what it is, and a figure nobody
measured is said to be missing, never filled in:

1. Cost events. metrics-engine keeps the ``cost.recorded`` events event-router hands on,
   each with its tokens and its price, and answers the newest at GET /api/cost-events
   (through its gateway relay and with the token outcomes.py uses). agent-economics sends
   them: it takes the terminal's token counts (bp-usage-report, in the workspace container)
   and prices them. Until the first count a new install has none; the page then says so and
   shows no zero as if it were measured. The service rounds each record's value down to whole
   cents, and the event does not carry its cache reads, so the value of a record of less than
   a cent is unknown here: such records are counted by number and tokens, never as $0.00.
2. The current run's own figures, when its conductor-state.json holds some (project.usage_of).
   The run's agents wrote them, so they are an estimate and are labelled as one.
3. Conductor's own token count. It lies in the home directory of the user who runs
   Conductor, which no page can read; the view names the command that shows it.

Every dollar figure is an estimate, the API-equivalent value of the tokens, not a bill: on a
subscription nothing is paid per token. This app holds no price list; it adds up the prices the
events carry. The price of an event covers its cache reads; its token figures do not.

Freshness is the outcomes panel's: the collector asks every 10 s, the pages render from the
cache, and figures older than 30 s are not shown as live. An event's numbers are checked for
type and range; its agent's name is untrusted text (project.text, then autoescape).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

from .collector import ProbeError, Result, Source
from .lights import ABSENT, LIGHTS
from .outcomes import (DEGRADED_PREFIX, FIX, HOST, PORT, STALE_AFTER_S, TOKEN_FIX,
                       TOKEN_REFUSED)
from .project import MAX_FIGURE, Redactions, iso_seconds
from .project import text as clean_text

KEY = "metrics-cost-events"
LIMIT = 200  # the most metrics-engine answers at once
PATH = f"/api/cost-events?limit={LIMIT}"
MAX_ANSWER = 512 * 1024
MAX_NAME = 60
MAX_DAYS = 14
MAX_AGENTS = 8
NO_AGENT = "No agent named"
MISSING = "Not measured"
STALE_FIX = ("The cost events have not been refreshed. Run docker compose logs bphome, then "
             "docker compose restart bphome")
VALUE = "Estimated value"
VALUE_NOTE = "API-equivalent value, not a bill"
COUNTED = "Only Claude Code in the dashboard's Terminal is counted, not Claude Code elsewhere."
# How the figures come about; the page keeps it folded under its one line (tools.py).
BASIS = (
    "Dollar figures are the API-equivalent value of the tokens. On a subscription you do not pay "
    "per token.",
    "Each event carries its own value: its tokens times the price list of the tool that sent it. "
    "This page only adds them up.",
    "The value includes cache reads, which the token figures leave out.",
    "It runs low: cache writes are priced as plain input, and each event is rounded down to a "
    "whole cent.",
    "Use recorded while event-router is down never reaches this page, also not after it is back.")
SERVICE = "agent-economics"
ROUTER = "event-router"  # it passes each event on once; agent-economics does not send it again
REPORTER = "workspace"  # the light of the container bp-usage-report runs in
# How the terminal's check ends a reason about the reporter, and names what it skipped.
UNRECORDED = ": token use is not being recorded"
SKIPPED = re.compile(r"[:;] ([0-9]{1,12}) token counts? skipped(?:;|$)")
SMALL = "Less than $0.01 a record"
SMALL_CELL = "< $0.01 each"  # the same in a table, whose names need the width
EMPTY = ("Nothing recorded yet. While Claude Code works in the dashboard's terminal, its token "
         "counts arrive here every few minutes. Use from before this version was installed is not "
         "added.")
NOT_RECORDING = "New token use is not being recorded now"
NOT_ARRIVING = "New token use does not reach this page now"
COUNT_COMMAND = "/conductor-dev:conduct status"
SERVICE_FIX = next(spec.fix for spec in LIGHTS if spec.name == SERVICE)
REPORTER_FIX = next(spec.fix for spec in LIGHTS if spec.name == REPORTER)
ROUTER_FIX = next(spec.fix for spec in LIGHTS if spec.name == ROUTER)
EMPTY_FIX = (f"For the tokens of a Conductor run, type {COUNT_COMMAND} in Claude Code, in the "
             "run's project folder.")


@dataclass
class CostCache:
    """The last cost events metrics-engine answered, and when."""
    events: dict | None = None
    fetched_at: float | None = None


# --- checking the answer -----------------------------------------------------------------


def _figure(value, kinds: tuple[type, ...]):
    """A number in range, or None: a figure that is missing or damaged is not measured."""
    # Compared before anything else: NaN is in no range, and an int of any size compares.
    if type(value) not in kinds or not 0 <= value <= MAX_FIGURE:
        return None
    return value


def _agent(value, secrets) -> str | None:
    if not isinstance(value, str):
        return None
    name = clean_text(value, secrets).strip()
    return (name if len(name) <= MAX_NAME else name[:MAX_NAME - 1] + "…") or None


def normalize(doc, secrets: list[str]) -> dict:
    """metrics-engine's answer: {"events", "skipped", "full"}. An event without a time, or with
    no figure at all, is counted as skipped; ValueError when the answer has another shape."""
    if not isinstance(doc, dict) or not isinstance(doc.get("events"), list):
        raise ValueError("the answer holds no list of events")
    secrets = Redactions(secrets)
    events, skipped = [], 0
    for item in doc["events"][:LIMIT]:
        at = iso_seconds(item.get("timestamp")) if isinstance(item, dict) else None
        figures = {} if at is None else {
            "input": _figure(item.get("input_tokens"), (int,)),
            "output": _figure(item.get("output_tokens"), (int,)),
            "cents": _figure(item.get("cost_cents"), (int, float))}
        if all(v is None for v in figures.values()):
            skipped += 1
            continue
        events.append({"at": at, "agent": _agent(item.get("agent_id"), secrets), **figures})
    events.sort(key=lambda e: e["at"], reverse=True)
    return {"events": events, "skipped": skipped, "full": len(doc["events"]) >= LIMIT}


# --- the source --------------------------------------------------------------------------


def cost_source(store, cache: CostCache, clock=time.time, host: str = HOST,
                port: int = PORT) -> Source:
    """The view's data: GET /api/cost-events with the token."""
    from .probes import http_get

    async def probe() -> dict[str, Result]:
        bearer = store.read("metrics-engine-api-token")
        status, body = await http_get(host, port, PATH, (("Authorization", f"Bearer {bearer}"),),
                                      limit=MAX_ANSWER)
        if status == 401:
            return {KEY: Result("red", f"{KEY}: metrics-engine {TOKEN_REFUSED}", TOKEN_FIX)}
        if status == 503:
            return {KEY: Result("red", f"{KEY}: metrics-engine runs without its API token")}
        if status != 200:
            return {KEY: Result("red", f"{KEY}: GET /api/cost-events answered {status}")}
        try:
            doc = json.loads(body)
        except (ValueError, RecursionError):
            raise ProbeError("the cost events were refused: not JSON") from None
        try:
            events = normalize(doc, store.values())
        except ValueError as exc:
            raise ProbeError(f"the cost events were refused: {exc}") from None
        cache.events, cache.fetched_at = events, clock()
        n = len(events["events"])
        return {KEY: Result("green", f"{KEY}: ok: metrics-engine answered {n} cost "
                                     f"event{'' if n == 1 else 's'}")}

    return Source(KEY, (KEY,), probe)


# --- the words ---------------------------------------------------------------------------


def tokens(n: int | None) -> str:
    """A token count, short: 950, 12.4 K, 3.1 M."""
    if n is None:
        return MISSING
    if n < 1000:
        return str(n)
    for size, unit in ((10**12, "T"), (10**9, "B"), (10**6, "M"), (10**3, "K")):
        # 999,960 is "1 M", never "1000 K".
        if n >= size * 0.99995:
            return f"{n / size:.1f}".removesuffix(".0") + f" {unit}"
    raise AssertionError(n)


def dollars(cents: float | None) -> str:
    if cents is None:
        return MISSING
    if 0 < cents < 1:
        return "under $0.01"
    return f"${cents / 100:,.2f}"


def _sum(events: list[dict], key: str):
    values = [e[key] for e in events if e[key] is not None]
    return sum(values) if values else None


def _total(events: list[dict]) -> int | None:
    parts = [v for v in (_sum(events, "input"), _sum(events, "output")) if v is not None]
    return sum(parts) if parts else None


def _value(events: list[dict]) -> str:
    """The value of the events that carry one; 0 cents is "less than a cent", not nothing."""
    cents = _sum(events, "cents")
    return SMALL if cents == 0 else dollars(cents)


def _uncounted(events: list[dict]) -> str | None:
    small = [e for e in events if e["cents"] == 0]
    if not small:
        return None
    n = len(small)
    return (f"{n} record{' of less than $0.01 is' if n == 1 else 's of less than $0.01 each are'} "
            f"not counted in the value ({tokens(_total(small))} input and output tokens).")


def _measured(events: list[dict], key: str) -> str:
    n = sum(1 for e in events if e[key] is not None and not (key == "cents" and e[key] == 0))
    of = len(events)
    return f"from {n} event{'' if n == 1 else 's'}" if n == of else f"from {n} of {of} events"


def bars(groups: list[tuple[str, list[dict]]]) -> list[dict]:
    """One row per group: its tokens, its value and the length of its bar."""
    totals = [_total(events) for _, events in groups]
    most = max((t for t in totals if t is not None), default=0)
    return [{"name": name, "events": len(events), "tokens": tokens(total),
             "value": SMALL_CELL if _sum(events, "cents") == 0 else _value(events),
             "percent": round(total / most * 100, 1) if total else 0}
            for (name, events), total in zip(groups, totals)]


def by_day(events: list[dict]) -> list[dict]:
    days: dict[str, list[dict]] = {}
    for e in events:
        days.setdefault(day_of(e["at"]), []).append(e)
    return bars(sorted(days.items(), reverse=True)[:MAX_DAYS])


def by_agent(events: list[dict]) -> list[dict]:
    agents: dict[str, list[dict]] = {}
    for e in events:
        agents.setdefault(e["agent"] or NO_AGENT, []).append(e)
    ranked = sorted(agents.items(), key=lambda kv: (-(_total(kv[1]) or 0), kv[0]))
    if len(ranked) > MAX_AGENTS:
        rest = ranked[MAX_AGENTS - 1:]
        ranked = [*ranked[:MAX_AGENTS - 1],
                  (f"{len(rest)} other agents", [e for _, events in rest for e in events])]
    return bars(ranked)


def day_of(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


# --- the views ---------------------------------------------------------------------------


def not_recording(service, now: float) -> dict | None:
    """Why the service that records token use cannot do so now, from its light; None while it
    works or was not asked yet."""
    if service is None:
        return None
    if now - service.checked_at > STALE_AFTER_S:
        return {"line": f"{SERVICE}: no answer for {int(now - service.checked_at)} s",
                "fix": STALE_FIX}
    if service.state == "green":
        return None
    return {"line": service.reason, "fix": service.fix or SERVICE_FIX}


def not_reported(reporter, now: float) -> dict | None:
    """Why the terminal's reporter sends no token counts now, from the terminal's light; None
    while it does or was not asked yet. That light is amber for other reasons too."""
    if reporter is None:
        return None
    if now - reporter.checked_at > STALE_AFTER_S:
        return {"line": f"{REPORTER}: no answer for {int(now - reporter.checked_at)} s",
                "fix": STALE_FIX}
    if reporter.state == "green" or (reporter.state == "amber"
                                     and UNRECORDED not in reporter.reason):
        return None
    return {"line": reporter.reason.partition(UNRECORDED)[0], "fix": REPORTER_FIX}


def not_arriving(router, now: float) -> dict | None:
    """Why recorded use does not reach this page now, from event-router's light; None while it
    does or was not asked yet, or is not installed: its container runs then too, and nobody asks
    it, so its light's age says nothing. ENGINE's light tells when it cannot pull from it."""
    if router is None or router.state == ABSENT:
        return None
    if now - router.checked_at > STALE_AFTER_S:
        return {"line": f"{ROUTER}: no answer for {int(now - router.checked_at)} s",
                "fix": STALE_FIX, "lead": NOT_ARRIVING}
    if router.state == "green":
        return None
    return {"line": router.reason, "fix": router.fix or ROUTER_FIX, "lead": NOT_ARRIVING}


def not_counted(engine, now: float) -> dict | None:
    """Why metrics-engine, which this page asks, takes in no new events now, from its light;
    None while it does or was not asked yet. It still answers then, with what it has."""
    if engine is None:
        return None
    if now - engine.checked_at > STALE_AFTER_S:
        return {"line": f"{HOST}: no answer for {int(now - engine.checked_at)} s",
                "fix": STALE_FIX, "lead": NOT_ARRIVING}
    if engine.state == "green" and not engine.reason.startswith(DEGRADED_PREFIX):
        return None
    return {"line": engine.reason, "fix": engine.fix or FIX, "lead": NOT_ARRIVING}


def cost_view(entry, cache: CostCache, now: float, when, service=None, reporter=None,
              router=None, engine=None) -> dict:
    """The recorded cost events as the pages show them now. SERVICE is the light of the
    service that records them, REPORTER that of the terminal, whose reporter sends them,
    ROUTER that of event-router, which passes them on, and ENGINE that of metrics-engine, which
    counts them: without any one, no new event arrives."""
    if entry is None:
        return {"state": "checking", "word": "Checking"}
    if now - entry.checked_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale",
                "line": f"No answer from metrics-engine for {int(now - entry.checked_at)} s.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    if entry.state != "green":
        word = ("Refused" if TOKEN_REFUSED in entry.reason else
                "Not reachable" if "not reachable" in entry.reason
                or "no answer within" in entry.reason else "Down")
        return {"state": "down", "word": word, "line": entry.reason,
                "last_good": when(cache.fetched_at), "fix": entry.fix or FIX}
    if cache.events is None or cache.fetched_at is None:
        return {"state": "checking", "word": "Checking"}
    if now - cache.fetched_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale",
                "line": "The last cost events from metrics-engine are "
                        f"{int(now - cache.fetched_at)} s old.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    events, skipped = cache.events["events"], cache.events["skipped"]
    checked = when(cache.fetched_at)
    left_out = (f"{skipped} event{' was' if skipped == 1 else 's were'} left out: no usable time "
                "or figure.") if skipped else None
    never_taken = SKIPPED.search(reporter.reason) if reporter is not None else None
    if never_taken and never_taken[1] == "1":
        left_out = (f"{left_out} " if left_out else "") + (
            f"1 token count was skipped: {SERVICE} cannot take or price it.")
    elif never_taken:
        left_out = (f"{left_out} " if left_out else "") + (
            f"{never_taken[1]} token counts were skipped: {SERVICE} cannot take or price them.")
    broken = (not_recording(service, now) or not_reported(reporter, now)
              or not_arriving(router, now) or not_counted(engine, now))
    lead = broken and broken.get("lead", NOT_RECORDING)
    if not events and broken is not None:
        return {"state": "empty", "word": "Not connected", "left_out": left_out,
                "broken": True,
                "line": f"{lead}: {broken['line']}.", "fix": f"Fix: {broken['fix']}",
                "checked": checked}
    if not events:
        # Connected only when all four were asked and work.
        asked = None not in (service, reporter, router, engine)
        return {"state": "empty", "word": "Connected" if asked else "Checking",
                "line": EMPTY, "fix": EMPTY_FIX, "left_out": left_out, "checked": checked}
    first, last = day_of(events[-1]["at"]), day_of(events[0]["at"])
    span = f"on {last}" if first == last else f"{first} to {last}"
    n = len(events)
    return {"state": "live", "word": "Live", "checked": checked, "left_out": left_out,
            "broken": broken and f"{lead}: {broken['line']}. Fix: {broken['fix']}",
            "span": (f"The newest {n} events, {span}. Older ones are not counted here."
                     if cache.events["full"] else
                     f"{n} recorded event{'' if n == 1 else 's'}, {span}."),
            "newest": f"Newest record: {when(events[0]['at'])}.",
            "uncounted": _uncounted(events),
            "tiles": [(VALUE, _value(events),
                       f"{VALUE_NOTE}, {_measured(events, 'cents')}"),
                      ("Input tokens", tokens(_sum(events, "input")), _measured(events, "input")),
                      ("Output tokens", tokens(_sum(events, "output")),
                       _measured(events, "output"))],
            "days": by_day(events), "max_days": MAX_DAYS,
            "agents": by_agent(events)}


def run_view(band: dict) -> dict:
    """The current run's own figures, or why there are none."""
    if band["state"] == "empty":
        return {"figures": None, "title": None, "line": "No Conductor run is in the workspace."}
    if band["state"] != "run":
        return {"figures": None, "title": None,
                "line": "The current run cannot be read now. The Project page says why."}
    usage = band["run"].get("usage")
    if usage is None:
        return {"figures": None, "title": band["title"],
                "line": "This run's state file holds no token figures. Conductor counts tokens in "
                        "its own record instead."}
    cost = usage["cost_usd"]
    return {"figures": [("Input tokens", tokens(usage["input_tokens"])),
                        ("Output tokens", tokens(usage["output_tokens"])),
                        (VALUE, dollars(None if cost is None else cost * 100))],
            "title": band["title"], "line": None}
