"""Compliance figures: controls with current evidence, gates that wait and evidence records, in
total and for each project, as the Compliance page and the Overview's row show them.

They come from bpcd (bulletproof-compliance), which works them out itself. Two reads, every
round of the collector, through the compliance container's gateway relay:

  GET /v1/summary  with the read-only summary token (init's copy, ``TOKEN_FILE``): for each
                   project and in total the records, the open gates and the controls by status.
                   bpcd answers 503 while it counts for the first time, and the same 503 when
                   the count failed or took over 120 s: 503s for longer than COUNTING_S are
                   named as a failure. An answer that it could not count anew it marks
                   ``"stale": true``.
  GET /readyz      without a credential: the newest signed checkpoint, whether its signature
                   holds, and whether timestamping is on. It fills one line; without it that line
                   says "not measured" and the figures stay.

Freshness is the other panels': figures older than STALE_AFTER_S are not shown as live. A figure
bpcd does not send is "Not measured", never 0. A project's name is untrusted text (project.text,
then autoescape).
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from .collector import ProbeError, Result, Source, describe
from .memory import holds_credential
from .project import MAX_FIGURE, Redactions, iso_seconds
from .project import text as clean_text

KEY = "compliance-summary"
HOST = "compliance"
PORT = 8180
TOKEN_FILE = "compliance-summary-token"
SUMMARY = "/v1/summary"
READY = "/readyz"
CALL_S = 3.0  # each request's limit
ASK_S = 3.5   # the whole round's, inside the collector's 4 s cap
STALE_AFTER_S = 30
COUNTING_S = 130  # bpcd gives a count up after 120 s; then a round to see it
MAX_ANSWER = 512 * 1024
MAX_PROJECTS = 12
MAX_NAME = 60
MISSING = "Not measured"
# bpcd's statuses of a control (its SUMMARY_STATUSES), in the order shown, with what each means
# there (its controls/engine.py).
STATUSES = (
    ("satisfied", "Satisfied", "ok", "Accepted evidence, inside its time limit"),
    ("risk_accepted", "Risk accepted", "run", "A person accepted the gap until a date"),
    ("stale", "Evidence too old", "wait", "The newest evidence is past its time limit"),
    ("failing", "Missing or failed", "fail", "No accepted evidence, or a check failed"),
    ("no_population", "Nothing to check yet", "off", "Nothing happened that the control covers"),
)
DOWN_FIX = "Run docker compose logs compliance to see why, then docker compose up -d compliance"
TOKEN_FIX = ("The home app's copy of the summary token is missing or does not match. Run docker "
             "compose up -d init, then docker compose restart compliance bphome")
COUNT_FIX = ("Run docker compose logs compliance and look for the lines with \"summary:\"; they "
             "say whether the count failed or ran too long")
STALE_FIX = ("The figures have not been refreshed. Run docker compose logs bphome, then docker "
             "compose restart bphome")


@dataclass
class ComplianceCache:
    """The last figures bpcd answered, checked, and when; and why the newest ask gave none."""
    view: dict | None = None
    fetched_at: float | None = None
    trouble: dict | None = None  # {"state", "word", "line", "fix"}
    trouble_at: float | None = None
    counting_since: float | None = None  # the first of the 503s without a figure in between
    counting_at: float | None = None     # the newest of them


def figure(value) -> int | None:
    """A count as sent, or None (not measured) when it was not sent or is no count."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_FIGURE:
        return None
    return value


def controls_of(value) -> dict:
    value = value if isinstance(value, dict) else {}
    return {key: figure(value.get(key))
            for key in ("total", "with_current_evidence", *(s[0] for s in STATUSES))}


def share(controls: dict) -> float:
    """The part of the controls that has current evidence, in percent; 0 when not measured."""
    have, total = controls["with_current_evidence"], controls["total"]
    return round(min(have / total, 1) * 100, 1) if have is not None and total else 0


def normalize(doc, secrets: list[str]) -> dict:
    """The parts of GET /v1/summary this app shows; ValueError for another shape."""
    if not isinstance(doc, dict) or not isinstance(doc.get("projects"), list) \
            or not isinstance(doc.get("totals"), dict):
        raise ValueError("not the summary document")
    projects = []
    for item in doc["projects"]:
        if not isinstance(item, dict):
            raise ValueError("a project is not an object")
        name = item.get("name") if isinstance(item.get("name"), str) else item.get("id")
        projects.append({"name": name, "gates": figure(item.get("open_gates")),
                         "records": figure(item.get("records")),
                         "controls": controls_of(item.get("controls"))})
    # What waits first, then what has the least current evidence. Only the ones shown are cleaned.
    projects.sort(key=lambda p: (-(p["gates"] or 0), share(p["controls"])))
    shown, redact = projects[:MAX_PROJECTS], Redactions(secrets)
    for p in shown:
        name = clean_text(p["name"], redact) if isinstance(p["name"], str) else ""
        p["name"] = (name if len(name) <= MAX_NAME else name[:MAX_NAME - 1] + "…") or "No name"
    totals = doc["totals"]
    return {"as_of": iso_seconds(doc.get("as_of")), "old": doc.get("stale") is True,
            "count": len(projects), "projects": shown,
            "gates": figure(totals.get("open_gates")), "records": figure(totals.get("records")),
            "controls": controls_of(totals.get("controls"))}


def ledger_of(status: int, body: bytes) -> dict | None:
    """What /readyz says of the ledger, or None when it is not that document."""
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if status not in (200, 503) or not isinstance(doc, dict):
        return None
    if doc.get("ledger") == "unreadable":
        return {"state": "unreadable"}
    if doc.get("ledger") != "readable" or "checkpoint" not in doc:
        return None
    stamped = True if doc.get("timestamping") == "on" else \
        False if doc.get("timestamping") == "off" else None
    point = doc["checkpoint"]
    if point is None:
        return {"state": "none", "stamped": stamped}
    if not isinstance(point, dict) or point.get("signature") not in ("valid", "invalid"):
        return None
    return {"state": point["signature"], "size": figure(point.get("size")), "stamped": stamped}


# --- the source --------------------------------------------------------------------------


def compliance_source(store, cache: ComplianceCache, clock=time.time, host: str = HOST,
                      port: int = PORT) -> Source:
    """The figures' source: no light (compliance has its own); it fills ``cache``."""
    from . import probes

    def failed(word: str, line: str, fix: str = DOWN_FIX, state: str = "down") -> None:
        cache.trouble = {"state": state, "word": word, "line": line, "fix": fix}
        cache.trouble_at = clock()

    async def ready(secrets: list[str]) -> dict | None:
        try:
            status, body = await asyncio.wait_for(probes.http_get(host, port, READY), CALL_S)
        except (TimeoutError, ProbeError, OSError):
            return None
        return None if holds_credential(body, secrets) else ledger_of(status, body)

    async def ask() -> None:
        try:
            bearer = store.read(TOKEN_FILE)
        except ProbeError as exc:
            failed("Not connected", f"The home app {exc}.", TOKEN_FIX)
            return
        secrets = store.values()
        # Both at once, so a slow /readyz takes no time from the figures.
        checkpoint = asyncio.ensure_future(ready(secrets))
        try:
            await read(bearer, secrets, checkpoint)
        finally:
            checkpoint.cancel()

    async def read(bearer: str, secrets: list[str], checkpoint: asyncio.Future) -> None:
        try:
            status, body = await asyncio.wait_for(
                probes.http_get(host, port, SUMMARY, (("Authorization", f"Bearer {bearer}"),),
                                limit=MAX_ANSWER), CALL_S)
        except TimeoutError:
            failed("Not reachable", f"GET {SUMMARY} had no answer within {CALL_S:g} s.")
            return
        except ProbeError as exc:
            failed("Not readable", f"{exc}.")
            return
        except OSError as exc:
            failed("Not reachable", f"Compliance is not reachable: {describe(exc)}.")
            return
        if status != 503:
            cache.counting_since = None
        else:
            # A long silence between two 503s (Compliance was down) begins a new count.
            if cache.counting_since is None or clock() - cache.counting_at > STALE_AFTER_S:
                cache.counting_since = clock()
            cache.counting_at = clock()
            waited = int(clock() - cache.counting_since)
            if waited > COUNTING_S:
                failed("No figures", f"Compliance has given no figures for {waited // 60} min: "
                                     "counting them fails or takes too long, so they are not "
                                     "coming by themselves.", COUNT_FIX)
                return
            failed("Counting", "Compliance is working out its figures. They appear here in a "
                               "moment.", "", state="counting")
            return
        if status in (401, 403):
            failed("Refused", "Compliance refused the home app's summary token.", TOKEN_FIX)
            return
        if status != 200:
            failed("Not readable", f"GET {SUMMARY} answered HTTP {status}.")
            return
        if holds_credential(body, secrets):
            failed("Not readable", f"The answer to GET {SUMMARY} held a credential; it was "
                                   "dropped.")
            return
        try:
            view = normalize(json.loads(body), secrets)
        except (ValueError, RecursionError):
            failed("Not readable", f"GET {SUMMARY} did not answer the summary document.")
            return
        view["ledger"] = await checkpoint
        cache.view, cache.fetched_at = view, clock()
        cache.trouble = cache.trouble_at = None

    async def probe() -> dict[str, Result]:
        try:
            await asyncio.wait_for(ask(), ASK_S)
        except TimeoutError:
            failed("Not reachable", f"Compliance had no answer within {ASK_S:g} s.")
        except Exception as exc:  # noqa: BLE001 - this panel's trouble, never a trace
            failed("Not readable", f"The figures could not be read: {exc.__class__.__name__}.")
        return {}

    return Source(KEY, (), probe)


# --- the panel ---------------------------------------------------------------------------


def said(n: int | None) -> str:
    return MISSING if n is None else f"{n:,}"


def of_total(controls: dict) -> str:
    have, total = controls["with_current_evidence"], controls["total"]
    return MISSING if have is None or total is None else f"{have:,} of {total:,}"


def ledger_line(ledger: dict | None) -> tuple[str, bool]:
    """The ledger's line, and whether something is wrong with it."""
    if ledger is None:
        return "Signed checkpoint: not measured.", False
    if ledger["state"] == "unreadable":
        return "Compliance cannot read its evidence ledger.", True
    stamps = {True: " Timestamping is on.", False: " Timestamping is off.", None: ""}[
        ledger["stamped"]]
    if ledger["state"] == "none":
        return "No signed checkpoint yet." + stamps, False
    size = ledger["size"]
    of = "" if size is None else f" covers {size:,} record{'' if size == 1 else 's'} and"
    if ledger["state"] == "invalid":
        return f"The newest checkpoint{of} has a signature that does not hold.{stamps}", True
    return f"The newest checkpoint{of} has a valid signature.{stamps}", False


def figures_view(cache: ComplianceCache, now: float, when) -> dict:
    """What the Compliance page and the Overview show now."""
    fresh = cache.fetched_at is not None and now - cache.fetched_at <= STALE_AFTER_S
    trouble = cache.trouble
    # While bpcd counts anew, figures that are still fresh stay.
    if trouble is not None and now - cache.trouble_at <= STALE_AFTER_S \
            and not (trouble["state"] == "counting" and fresh):
        return {**trouble, "last_good": when(cache.fetched_at)}
    if cache.fetched_at is None and trouble is None:
        return {"state": "checking", "word": "Checking"}
    if not fresh:
        latest = max(t for t in (cache.fetched_at, cache.trouble_at) if t is not None)
        return {"state": "stale", "word": "Stale", "last_good": when(cache.fetched_at),
                "line": f"No answer from Compliance for {int(now - latest)} s.",
                "fix": STALE_FIX}
    v = cache.view
    if not v["count"]:
        return {"state": "empty", "word": "No project yet", "checked": when(cache.fetched_at),
                "line": "Compliance holds no project, so there is no control to show. A project "
                        "appears here once it is set up in Compliance."}
    controls = v["controls"]
    line, wrong = ledger_line(v["ledger"])
    statuses = [{"label": label, "kind": kind, "means": means, "value": said(controls[key])}
                for key, label, kind, means in STATUSES]
    known = [controls[key] for key, *_ in STATUSES]
    if controls["total"] is not None and None not in known and controls["total"] > sum(known):
        statuses.append({"label": "Another status", "kind": "off",
                         "value": said(controls["total"] - sum(known)),
                         "means": "A status this page does not know"})
    have = of_total(controls)
    return {
        "state": "live", "have": have, "measured": have != MISSING, "percent": share(controls),
        "gates": v["gates"], "gates_said": said(v["gates"]), "records": said(v["records"]),
        "count": v["count"], "statuses": statuses, "ledger": line, "wrong": wrong,
        "projects": [{"name": p["name"], "have": of_total(p["controls"]),
                      "percent": share(p["controls"]), "gates": said(p["gates"]),
                      "waits": bool(p["gates"]), "records": said(p["records"])}
                     for p in v["projects"]],
        "more": v["count"] - len(v["projects"]), "old": v["old"],
        "as_of": when(v["as_of"]) if v["as_of"] is not None else MISSING.lower(),
        "checked": when(cache.fetched_at)}
