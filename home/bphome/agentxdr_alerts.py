"""AgentXDR's alerts: the list on its page and one alert's own view (?alert=<id>).

AgentXDR answers them at GET /v1/alerts, which needs a token of a reading role. The home app
holds one once the installer, or the owner by hand, stored it (``TOKEN_FILE``, made in AgentXDR
with the role auditor: docs/dashboard.md). Without it the page says "Not connected" and how to
connect, never that there are no alerts; when AgentXDR refuses, fails or does not answer, it says
that.

While AgentXDR is installed, three reads at once, at most every ASK_EVERY_S: for each list
AgentXDR reads its whole ledger. The rounds in between only look whether the token is there.

  GET /v1/alerts?limit=N&status=new  what nobody has reviewed, the newest N;
  GET /v1/alerts?limit=N             the newest N of any status, for the ones reviewed lately;
  GET /v1/catalog                    AgentXDR's own words for each signal. It changes only with
                                     a release, so it is asked again after CATALOG_S; without
                                     it a signal is shown by its id.

AgentXDR gives no total: a list that comes back full is "N or more". An alert keeps AgentXDR's
own facts (time, agent, signals with their notes, review), never a message's content. Reviewing
is done in AgentXDR's console: this app only reads. Every string is untrusted text: cleaned,
redacted, cut, then autoescaped; an id goes into a link only when it has an id's form.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from .agentxdr import HOST, PORT, TOOL, joined
from .codehardener_scans import block, line
from .collector import ProbeError, Result, Source, describe
from .memory import holds_credential
from .project import Redactions, iso_seconds
from .secrets import Absent

KEY = "agentxdr-alerts"
TOKEN_FILE = "agentxdr-read-token"
LIMIT = 100
ALERTS = f"/v1/alerts?limit={LIMIT}"
CATALOG = "/v1/catalog"
CATALOG_S = 600
CALL_S = 3.0  # each request's limit
ASK_S = 3.5   # the whole round's, inside the collector's 4 s cap
ASK_EVERY_S = 60
STALE_AFTER_S = 90  # one reading, the rounds around it and a slow answer
MAX_ANSWER = 1024 * 1024
MAX_SIGNALS = 8   # of one alert
MAX_NAME = 80
MAX_NOTE = 1000   # AgentXDR's own limit for a review's note
SHOWN = 20        # rows open on the page; the rest of a list is folded
CONSOLE = "http://127.0.0.1:8701/console"
MISSING = "Not given"
ALERT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
SEVERITIES = {"high": ("High", "crit"), "medium": ("Medium", "high"), "low": ("Low", "off")}
REVIEWS = {"new": ("Not reviewed", "wait"), "acknowledged": ("Acknowledged", "ok"),
           "escalated": ("Escalated", "crit"), "false_positive": ("False alarm", "off")}
MODES = {"shadow": "Shadow: it only watched", "enforce": "Enforce: it may stop a step"}
TIERS = {1: "A fixed rule on one step", 2: "A pattern over the session",
         3: "A local model's judgement"}
# How to connect, as the page and docs/dashboard.md give it: (where, command). AgentXDR refuses
# a token name it already has, so the name carries the time: the same steps work again after a
# token was lost or pasted wrongly.
CONNECT = (
    ("In AgentXDR's folder, make a token that can only read. It is shown once.",
     "docker compose exec agentxdr agentxdr token create --name dashboard-$(date +%Y%m%d-%H%M%S) "
     "--role auditor"),
    ("In the folder of this stack, store it: run this, paste the token, press Enter, then "
     "Ctrl-D.",
     "docker compose --env-file images.lock --env-file tools.env run --rm -T --no-deps "
     "--entrypoint /opt/bp/lib/secret init --put bphome agentxdr-read-token"),
    ("In AgentXDR's folder, restart it, so that it knows the token.",
     "docker compose restart agentxdr"),
)
REFUSED_FIX = ("Restart AgentXDR if the token is new (docker compose restart agentxdr, in its "
               "folder) and wait a minute. Otherwise do the three steps of docs/dashboard.md, "
               "\"AgentXDR's alerts\", again: they make a new token under a new name and store "
               "it in place of the old one")
DOWN_FIX = ("Run docker compose logs agentxdr in the folder the installer put AgentXDR in; this "
            "page asks again every minute")
STALE_FIX = ("The alerts have not been refreshed. Run docker compose logs bphome, then docker "
             "compose restart bphome")


@dataclass
class AlertsCache:
    """The last alerts AgentXDR answered, checked, and when; and why the newest ask gave none."""
    alerts: list[dict] | None = None
    asked_at: float | None = None  # answered or not; None: ask in the next round
    full: bool = False         # the list of what is not reviewed came back full
    latest_full: bool = False  # so did the list of any status
    unreadable: int = 0
    fetched_at: float | None = None
    catalog: dict[str, dict] = field(default_factory=dict)
    catalog_at: float | None = None
    trouble: dict | None = None  # {"state", "word", "line", "fix"}
    trouble_at: float | None = None


def cut(value, redact: Redactions, limit: int = MAX_NAME) -> str:
    """A string of one line, cleaned and cut; "" for one that is not there."""
    cleaned = line(value, redact)
    return cleaned if len(cleaned) <= limit else cleaned[:limit - 1] + "…"


def one_of(value, known: Mapping):
    return value if isinstance(value, str) and value in known else None


def detection(item: dict, redact: Redactions) -> dict:
    tiers = item.get("tiers") if isinstance(item.get("tiers"), list) else [item.get("tier")]
    sure = item.get("confidence")
    return {"signal": cut(item.get("signal"), redact),
            "severity": one_of(item.get("severity"), SEVERITIES),
            "note": line(item.get("note"), redact), "maps_to": line(item.get("maps_to"), redact),
            "tiers": [t for t in tiers[:3] if type(t) is int and t in TIERS],
            "sure": sure if type(sure) is int and 0 <= sure <= 100 else None}


def alert_of(item: dict, redact: Redactions) -> dict:
    """The parts of one alert this app shows, each checked; ValueError for another shape."""
    ident = item.get("alert_id")
    if not isinstance(ident, str) or not ALERT_ID.fullmatch(ident) \
            or not isinstance(item.get("detections"), list):
        raise ValueError("not an alert")
    detections = [d for d in item["detections"] if isinstance(d, dict)]
    review = item.get("triage") if isinstance(item.get("triage"), dict) else {}
    agent = cut(item.get("agent_id"), redact)
    return {"id": ident, "at": iso_seconds(item.get("ts")),
            "severity": one_of(item.get("severity"), SEVERITIES),
            # AgentXDR writes "unknown" for a notice about itself and an agent it cannot name.
            "agent": "" if agent == "unknown" else agent,
            "mode": one_of(item.get("mode"), MODES), "trace": line(item.get("trace_id"), redact),
            "record": line(item.get("record_id"), redact),
            "tenant": cut(item.get("tenant"), redact),
            "detections": [detection(d, redact) for d in detections[:MAX_SIGNALS]],
            "more": max(0, len(detections) - MAX_SIGNALS),
            "review": one_of(review.get("status"), REVIEWS),
            "review_said": cut(review.get("status"), redact),
            "note": block(review.get("note"), redact, MAX_NOTE),
            "reviewer": cut(review.get("actor"), redact), "reviewed": iso_seconds(review.get("ts"))}


def alerts_of(body: bytes, secrets: list[str]) -> tuple[list[dict], int, int]:
    """(the alerts, newest first; how many could not be read; how many were sent). ValueError
    for a body that is not the list."""
    doc = json.loads(body)
    if not isinstance(doc, dict) or not isinstance(doc.get("alerts"), list):
        raise ValueError("not the list of alerts")
    redact, out = Redactions(secrets), []
    sent = doc["alerts"]
    for item in sent[-LIMIT:]:
        try:
            out.append(alert_of(item, redact))
        except (ValueError, AttributeError):
            continue  # one that cannot be read must not hide the others: it is counted
    return out[::-1], min(len(sent), LIMIT) - len(out), len(sent)


def catalog_of(body: bytes, secrets: list[str]) -> dict[str, dict]:
    """AgentXDR's words for each signal: its name, what it is and what it suggests."""
    doc = json.loads(body)
    if not isinstance(doc, dict) or not isinstance(doc.get("detections"), list):
        raise ValueError("not the catalog")
    redact = Redactions(secrets)
    return {cut(d.get("id"), redact): {"name": cut(d.get("behavior"), redact),
                                       "what": line(d.get("description"), redact),
                                       "hint": line(d.get("response_hint"), redact)}
            for d in doc["detections"][:100] if isinstance(d, dict)}


# --- the source --------------------------------------------------------------------------


def installed(environ: Mapping[str, str]) -> bool:
    """As agentxdr.agentxdr_source decides it."""
    from . import probes
    return TOOL not in probes.not_installed(environ) and TOOL in joined(environ)


def alerts_source(store, cache: AlertsCache, clock=time.time, host: str = HOST,
                  port: int = PORT) -> Source:
    """The alerts' source: no light (AgentXDR has its own); it fills ``cache``."""
    from . import probes

    def failed(word: str, why: str, fix: str = DOWN_FIX, state: str = "down") -> None:
        cache.trouble = {"state": state, "word": word, "line": why, "fix": fix}
        cache.trouble_at = clock()

    async def get(path: str, bearer: str) -> tuple[int, bytes]:
        return await asyncio.wait_for(
            probes.http_get(host, port, path, (("Authorization", f"Bearer {bearer}"),),
                            limit=MAX_ANSWER), CALL_S)

    async def learn(bearer: str, secrets: list[str]) -> None:
        """The catalog; without it the page shows the signals by their ids."""
        if cache.catalog_at is not None and 0 <= clock() - cache.catalog_at < CATALOG_S:
            return
        try:
            status, body = await get(CATALOG, bearer)
            if status == 200 and not holds_credential(body, secrets):
                cache.catalog, cache.catalog_at = catalog_of(body, secrets), clock()
        except (TimeoutError, ProbeError, OSError, ValueError, RecursionError):
            return

    async def ask() -> None:
        try:
            bearer = store.read(TOKEN_FILE)
        except Absent:
            cache.asked_at = None  # a token stored now is used in the next round
            failed("Not connected", "The dashboard has no token to read AgentXDR's alerts with, "
                                    "so it cannot say whether there are any.", "",
                   state="unconnected")
            return
        except ProbeError as exc:
            cache.asked_at = None
            failed("Not connected", f"The home app {exc}.", REFUSED_FIX)
            return
        if cache.asked_at is not None and 0 <= clock() - cache.asked_at < ASK_EVERY_S:
            return
        cache.asked_at = clock()
        secrets = store.values()
        try:
            fresh, newest, _ = await asyncio.gather(
                get(ALERTS + "&status=new", bearer), get(ALERTS, bearer), learn(bearer, secrets))
        except TimeoutError:
            failed("Not reachable", f"GET /v1/alerts had no answer within {CALL_S:g} s.")
            return
        except ProbeError as exc:
            failed("Not readable", f"{exc}.")
            return
        except OSError as exc:
            failed("Not reachable", f"AgentXDR is not reachable: {describe(exc)}.")
            return
        for status, body in (fresh, newest):
            if status in (401, 403):
                failed("Refused", "AgentXDR refused the dashboard's token.", REFUSED_FIX)
                return
            if status != 200:
                failed("Not readable", f"GET /v1/alerts answered HTTP {status}.")
                return
            if holds_credential(body, secrets):
                failed("Not readable", "The answer to GET /v1/alerts held a credential; it was "
                                       "dropped.")
                return
        try:
            waiting, bad, sent = alerts_of(fresh[1], secrets)
            latest, bad_latest, sent_latest = alerts_of(newest[1], secrets)
        except (ValueError, RecursionError):
            failed("Not readable", "GET /v1/alerts did not answer the list of alerts.")
            return
        # An alert reviewed between the two answers is in both: its newest word counts.
        merged = {a["id"]: a for a in (*waiting, *latest)}
        cache.alerts = sorted(merged.values(), key=lambda a: a["at"] or 0, reverse=True)
        cache.full, cache.latest_full = sent >= LIMIT, sent_latest >= LIMIT
        cache.unreadable = max(bad, bad_latest)
        cache.fetched_at = clock()
        cache.trouble = cache.trouble_at = None

    async def probe() -> dict[str, Result]:
        try:
            await asyncio.wait_for(ask(), ASK_S)
        except TimeoutError:
            failed("Not reachable", f"AgentXDR had no answer within {ASK_S:g} s.")
        except Exception as exc:  # noqa: BLE001 - this list's trouble, never a trace
            failed("Not readable", f"The alerts could not be read: {exc.__class__.__name__}.")
        return {}

    return Source(KEY, (), probe)


# --- the views ---------------------------------------------------------------------------


def named(signal: str, catalog: dict[str, dict]) -> str:
    """AgentXDR's name for a signal, or its id in plain letters."""
    name = catalog.get(signal, {}).get("name")
    return name or signal.replace("_", " ").strip().capitalize() or "A signal without a name"


def severity(key: str | None) -> dict:
    label, kind = SEVERITIES.get(key, ("Not rated", "off"))
    return {"severity": label, "kind": kind}


def review(a: dict) -> dict:
    label, kind = REVIEWS.get(a["review"], (a["review_said"] or "Review not given", "off"))
    return {"review": label, "review_kind": kind}


def title_of(a: dict, catalog: dict[str, dict]) -> str:
    names = list(dict.fromkeys(named(d["signal"], catalog) for d in a["detections"]))
    if not names:
        return "An alert without a signal"
    rest = len(names) - 1 + a["more"]
    return names[0] + (f", and {rest} more signal{'' if rest == 1 else 's'}" if rest else "")


def row(a: dict, catalog: dict[str, dict], when) -> dict:
    return {"id": a["id"], "title": title_of(a, catalog), "agent": a["agent"],
            "note": next((d["note"] for d in a["detections"] if d["note"]), ""),
            "at": when(a["at"]) if a["at"] is not None else "Time not given",
            **severity(a["severity"]), **review(a)}


def trouble_now(cache: AlertsCache, now: float, when) -> dict | None:
    """Why no alert can be shown now; None while the cached ones are live."""
    if cache.trouble is not None and now - cache.trouble_at <= STALE_AFTER_S:
        return {**cache.trouble, "last_good": when(cache.fetched_at)}
    if cache.fetched_at is None and cache.trouble is None:
        return {"state": "checking", "word": "Checking"}
    if cache.fetched_at is not None and now - cache.fetched_at <= STALE_AFTER_S:
        return None
    latest = max(t for t in (cache.fetched_at, cache.trouble_at) if t is not None)
    return {"state": "stale", "word": "Stale", "last_good": when(cache.fetched_at),
            "line": f"No answer about AgentXDR's alerts for {int(now - latest)} s.",
            "fix": STALE_FIX}


def alerts_view(cache: AlertsCache, now: float, when) -> dict:
    """The list as the AgentXDR page and the Overview show it now."""
    trouble = trouble_now(cache, now, when)
    if trouble is not None:
        return trouble
    waiting = [a for a in cache.alerts if a["review"] == "new"]
    # A status this app does not know is listed with the reviewed ones, by its own word.
    reviewed = [a for a in cache.alerts if a["review"] != "new"]
    high = sum(1 for a in waiting if a["severity"] == "high")
    many = " or more" if cache.full else ""
    return {"state": "live", "none": not cache.alerts and not cache.unreadable,
            "count": len(waiting), "waiting_said": f"{len(waiting)}{many}",
            "high": high, "high_said": f"{high}{many}",
            "newest": when(cache.alerts[0]["at"])
            if cache.alerts and cache.alerts[0]["at"] is not None else None,
            "waiting": [row(a, cache.catalog, when) for a in waiting],
            "reviewed": [row(a, cache.catalog, when) for a in reviewed],
            "shown": SHOWN, "full": cache.full, "latest_full": cache.latest_full, "limit": LIMIT,
            "unreadable": cache.unreadable,
            "checked": when(cache.fetched_at)}


def alert_view(cache: AlertsCache, ident: str, now: float, when) -> tuple[dict, int]:
    """One alert's view and its HTTP status: {"trouble"} when none can be shown now, {"gone"}
    when it is not among the ones read."""
    trouble = trouble_now(cache, now, when)
    if trouble is not None:
        return {"trouble": trouble}, 503
    a = next((a for a in cache.alerts if a["id"] == ident), None)
    if a is None:
        return {"trouble": None, "gone": True, "limit": LIMIT}, 404
    facts = [("Agent", a["agent"] or "Not named"),
             ("Time", when(a["at"]) if a["at"] is not None else MISSING),
             ("Mode at the time", MODES.get(a["mode"], MISSING)),
             ("Session", a["trace"] or MISSING), ("Step", a["record"] or MISSING),
             ("Alert", a["id"])]
    if a["tenant"]:
        facts.insert(1, ("Tenant", a["tenant"]))
    signals = []
    for d in a["detections"]:
        words = cache.catalog.get(d["signal"], {})
        found = ", ".join(TIERS[t].lower() if n else TIERS[t] for n, t in enumerate(d["tiers"]))
        if d["sure"] is not None:
            found += f"{', ' if found else 'Judged '}{d['sure']}% sure"
        signals.append({"name": named(d["signal"], cache.catalog), "note": d["note"],
                        "what": words.get("what", ""), "hint": words.get("hint", ""),
                        "maps_to": d["maps_to"], "found": found, **severity(d["severity"])})
    return {"trouble": None, "gone": False, "title": title_of(a, cache.catalog),
            "signals": signals, "more": a["more"], "facts": facts, "note": a["note"],
            "reviewer": a["reviewer"],
            "reviewed": when(a["reviewed"]) if a["reviewed"] is not None else None,
            "console": CONSOLE, "waits": a["review"] == "new",
            **severity(a["severity"]), **review(a)}, 200
