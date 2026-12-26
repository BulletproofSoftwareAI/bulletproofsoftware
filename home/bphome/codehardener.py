"""The Code hardener view, its overview panel and its light (the owner's ruling, 2026-11-30:
"Own stack, auto-joined").

Code Hardener runs as its own compose project beside BPS.ai. Its API answers on the agent
network at codehardener:4000 (HOST and PORT: constants, no setting). Its pairing step writes a
API key into this app's secrets directory, KEY_FILE in /secrets/bphome (the key's permissions:
projects, scans, findings, reports and dashboard, each read, and scans:write, which starts a
scan and also allows cancelling one and running one again; any other write is 403). This module only reads; starting a scan, and one scan or one
finding in full, are codehardener_scans.py's.
The key is read through the stack's one secret reader (secrets.SecretStore) at every round,
and is sent as "Authorization: ApiKey <key>" on one request only. Two requests go at once:

  GET /health                    200 while the API runs (no key is sent);
  GET /api/v1/dashboard/summary  {"success": true, "data": {...}}: the quality score and its
                                 verdict, the project count, the scans this month, the open
                                 findings by severity and the newest scans, each with its
                                 project's name, status, time and open findings by severity
                                 (backend/src/controllers/dashboard.controller.ts,
                                 getDashboardSummary, Code Hardener v0.2.2).

Each request goes through probes.http_get, one plain socket to the constant address: no proxy
setting (HTTP_PROXY and the rest) is ever read. Each is cut off after CALL_S seconds. The
collector asks every 10 s like any source and the pages render from its cache; nothing is
written to disk.

The source fills one light, LIGHT, and the cache the view and the panel show:
  - "Not installed" (lights.ABSENT, grey) when the key's file is not there: Code Hardener's
    pairing writes it, so without it Code Hardener is not installed beside this stack. Nothing
    is asked; the view and the panel show the one line that adds it (lights.add_line);
  - red when the key is there and anything fails: the key cannot be read, no answer, a status
    but 200 (the reason gives it), an answer of the wrong shape, or one that holds a credential;
    the reason names the request and the status or the kind of error, never a trace;
  - green when /health and the summary both answer 200 and the summary has its shape.
The light is outside the stack (stack=False, as the user's Ollama's): Code Hardener is its own
product, so /healthz does not count it, installed or not.

Only numbers, the quality verdict and each newest scan's project name, status and time are
kept from the summary. Every string is untrusted text: checked, redacted of every current
credential value and escaped (project.text, Jinja2's autoescape). An answer that holds one of
this app's own credentials is dropped whole (memory.holds_credential).
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from .collector import ProbeError, Result, Source, describe
from .lights import ABSENT, BY_NAME, absent_view
from .memory import holds_credential
from .project import text as clean_text
from .secrets import Absent

LIGHT = "codehardener"
HOST = "codehardener"
PORT = 4000
KEY_FILE = "codehardener-read-key"
HEALTH_PATH = "/health"
SUMMARY_PATH = "/api/v1/dashboard/summary"
SUMMARY_LIMIT = 1024 * 1024
CALL_S = 3.0  # each request's limit
ASK_S = 3.5   # the whole round's, inside the collector's 4 s cap
STALE_AFTER_S = 30
MAX_SCANS = 5
MAX_WORD = 40
SCORE_MAX = 1000
# (key in the summary, label, the stylesheet's kind for its box)
SEVERITIES = (("critical", "Critical", "crit"), ("high", "High", "high"),
              ("medium", "Medium", ""), ("low", "Low", ""))
# Code Hardener's QualityLevel (backend/src/types/index.ts); "unknown" is its verdict for a
# score that assessed nothing, which is shown as not assessed, never as a number.
LEVELS = {"excellent": "excellent", "good": "good", "moderate": "moderate", "poor": "poor",
          "critical": "critical", "unknown": None}
NOT_MEASURED = "not measured"
INSTALL_COMMAND = "sh codehardener-setup.sh"
NOT_INSTALLED = (f"{LIGHT}: not installed: there is no read key from Code hardener's pairing "
                 f"({KEY_FILE})")
KEY_REFUSED = "Code hardener refused the home app's read key"
KEY_UNUSABLE = "the home app's read key for Code hardener cannot be used"
# A key Code Hardener refuses, or one this app cannot read: the containers may well be running;
# the setup keeps a key that works and replaces one that does not (codehardener-pair).
REPAIR_FIX = (f"Run {INSTALL_COMMAND} again from the release: it keeps a key that works and "
              "replaces one that does not")
DOWN_FIX = ("Check that Code hardener's own containers are running (docker ps). To start them, run "
            f"{INSTALL_COMMAND} in the folder where you installed the stack; scans and findings "
            "are kept")
STALE_FIX = ("This view has not been refreshed. Run docker compose logs bphome, then docker "
             "compose restart bphome")
# A scan's time: ISO 8601 ("2026-11-30T23:43:08.487Z"), or a timestamptz as Postgres prints it
# ("2026-11-30 23:43:08.487826+00", in the database's own zone), which is what Code Hardener
# 0.2.2's summary sends for each newest scan (its raw query's rows go out as they come). It
# must hold a date and a time; datetime.fromisoformat reads both forms and any offset.
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


@dataclass
class CodeHardenerCache:
    """The last summary Code Hardener answered, checked, and when."""
    view: dict | None = None
    fetched_at: float | None = None


class Shape(Exception):
    """An answer that is not what the summary route returns."""


# --- checking the summary ----------------------------------------------------------------


def count(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Shape
    return value


def word(value, secrets: list[str]) -> str:
    """A short label (a project's name, a scan's status): cleaned, at most MAX_WORD."""
    if not isinstance(value, str):
        raise Shape
    cleaned = clean_text(value, secrets)
    return cleaned if len(cleaned) <= MAX_WORD else cleaned[:MAX_WORD - 1] + "…"


def instant(value) -> datetime:
    """A scan's time (either form in ISO_TIME): in UTC when it carries an offset, as it is
    (naive) when it carries none; Shape for anything else."""
    if not isinstance(value, str) or not ISO_TIME.match(value):
        raise Shape
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise Shape from None
    return when.astimezone(timezone.utc) if when.tzinfo else when


def moment(value) -> str:
    """A scan's time as shown, "YYYY-MM-DD HH:MM": in UTC, and saying so, when the time carries
    an offset (any: "Z", "+00", "+05:30"); as it is, with no zone, when it carries none."""
    when = instant(value)
    return when.strftime("%Y-%m-%d %H:%M") + (" UTC" if when.tzinfo else "")


def order(value) -> float:
    """The sort key of a scan's time: the instant; a time with no offset is taken as UTC."""
    when = instant(value)
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def scan_findings(item: dict, open_: int) -> str:
    """What the summary says of a scan's findings: "" unless it completed. Code Hardener sends
    0 for every scan, so 0 counts only with a verdict: "unknown" (or none) means that no tool
    of the scan finished."""
    if item.get("status") != "completed":
        return ""
    if not open_ and LEVELS.get(item.get("qualityLevel")) is None:
        return f"findings {NOT_MEASURED}"
    return plural(open_, "open finding", "open findings")


def normalize(doc, secrets: list[str]) -> dict:
    """The parts of the summary this app shows, each checked; Shape for anything else."""
    if not isinstance(doc, dict) or doc.get("success") is not True \
            or not isinstance(doc.get("data"), dict):
        raise Shape
    data = doc["data"]
    score = data.get("qualityScore")
    if isinstance(score, bool) or not isinstance(score, (int, float)) \
            or not math.isfinite(score) or not 0 <= score <= SCORE_MAX:
        raise Shape
    level = data.get("qualityScoreLevel")
    if level not in LEVELS:
        raise Shape
    found = data.get("openFindings")
    if not isinstance(found, dict):
        raise Shape
    severities = [(label, count(found.get(key)), kind) for key, label, kind in SEVERITIES]
    info = count(found.get("info", 0))
    total = count(found.get("total"))
    scans_in = data.get("recentScans")
    if not isinstance(scans_in, list):
        raise Shape
    scans = []
    for item in scans_in:
        if not isinstance(item, dict) or not isinstance(item.get("findingsCount"), dict):
            raise Shape
        counts = item["findingsCount"]
        open_ = sum(count(counts.get(key, 0)) for key in ("critical", "high", "medium", "low",
                                                          "info"))
        if not isinstance(item.get("createdAt"), str):
            raise Shape
        scans.append((order(item["createdAt"]), {
            "project": word(item.get("projectName"), secrets),
            "status": word(item.get("status"), secrets),
            "when": moment(item["createdAt"]),
            "findings": scan_findings(item, open_)}))
    scans.sort(key=lambda s: s[0], reverse=True)
    rated = LEVELS[level]
    # 0 open findings says something only when a scan measured: see scan_findings.
    measured = total > 0 or rated is not None
    open_line = plural(total, "open finding", "open findings") if measured \
        else f"findings {NOT_MEASURED}"
    projects, this_month = count(data.get("projectCount")), count(data.get("scansThisMonth"))
    return {
        "score": f"{round(score)} of {SCORE_MAX}" if rated else "not assessed",
        "level": rated,
        "projects": projects,
        "scans_this_month": this_month,
        "open_total": total,
        "measured": measured,
        "open_line": open_line,
        "info": info,
        "totals": [plural(projects, "project", "projects"),
                   plural(this_month, "scan this month", "scans this month"),
                   open_line],
        "severities": severities,
        "scans": [scan for _, scan in scans[:MAX_SCANS]],
        # The same scans with their times as numbers, for the activity feed (activity.py).
        "scan_times": [at for at, _ in scans[:MAX_SCANS]],
    }


# --- the source --------------------------------------------------------------------------


def codehardener_source(store, cache: CodeHardenerCache, clock=time.time, host: str = HOST,
                        port: int = PORT) -> Source:
    """The light, LIGHT, and the view's cache: GET /health and the summary, at once."""
    from . import probes

    async def call(path: str, headers: tuple[tuple[str, str], ...] = (),
                   limit: int = probes.MAX_RESPONSE) -> tuple[int, bytes]:
        return await asyncio.wait_for(probes.http_get(host, port, path, headers, limit=limit),
                                      CALL_S)

    def down(line: str) -> Result:
        return Result("red", f"{LIGHT}: {line}", DOWN_FIX)

    async def ask() -> Result:
        try:
            key = store.read(KEY_FILE)
        except Absent:
            return Result(ABSENT, NOT_INSTALLED)
        except ProbeError as exc:
            return Result("red", f"{LIGHT}: {KEY_UNUSABLE}: {exc}", REPAIR_FIX)
        auth = (("Authorization", f"ApiKey {key}"),)
        try:
            answers = await asyncio.gather(call(HEALTH_PATH),
                                           call(SUMMARY_PATH, auth, SUMMARY_LIMIT),
                                           return_exceptions=True)
        finally:
            key, auth = "", ()
        for path, answer in zip((HEALTH_PATH, SUMMARY_PATH), answers):
            if isinstance(answer, TimeoutError):
                return down(f"GET {path} had no answer within {CALL_S:g} s")
            if isinstance(answer, ProbeError):
                return down(str(answer))
            if isinstance(answer, OSError):
                return down(f"not reachable: {describe(answer)}")
            if isinstance(answer, BaseException):
                return down(f"GET {path} failed: {answer.__class__.__name__}")
        (health_status, _), (status, body) = answers
        if health_status != 200:
            return down(f"GET {HEALTH_PATH} answered HTTP {health_status}")
        if status in (401, 403):
            return Result("red", f"{LIGHT}: GET {SUMMARY_PATH} answered HTTP {status}: "
                                 f"{KEY_REFUSED}", REPAIR_FIX)
        if status != 200:
            return down(f"GET {SUMMARY_PATH} answered HTTP {status}")
        secrets = store.values()
        if holds_credential(body, secrets):
            return down(f"the answer to GET {SUMMARY_PATH} held a credential; it was dropped")
        try:
            view = normalize(json.loads(body), secrets)
        except (ValueError, Shape, TypeError, AttributeError, KeyError, RecursionError):
            return down(f"GET {SUMMARY_PATH} did not answer the expected summary")
        cache.view, cache.fetched_at = view, clock()
        return Result("green", f"{LIGHT}: ok: Code hardener answers; "
                               f"{plural(view['projects'], 'project', 'projects')}, "
                               f"{view['open_line']}")

    async def probe() -> dict[str, Result]:
        try:
            result = await asyncio.wait_for(ask(), ASK_S)
        except TimeoutError:
            result = down(f"no answer within {ASK_S:g} s")
        except Exception as exc:  # noqa: BLE001 - this light's red, never a trace
            result = down(f"the summary could not be read: {exc.__class__.__name__}")
        return {LIGHT: result}

    # It decides presence (collector.ABSENT): without the pairing's key, Code Hardener is not
    # installed beside this stack.
    return Source(LIGHT, (LIGHT,), probe, decides_presence=True)


# --- the view and the panel --------------------------------------------------------------


def panel_view(entry, cache: CodeHardenerCache, now: float, when) -> dict:
    """What the view and the panel show now. ``entry`` is the light's cache entry."""
    if entry is None:
        return {"state": "checking", "word": "Checking", "dot": "checking"}
    if now - entry.checked_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale", "dot": "stale",
                "line": f"No answer from the check of Code hardener for "
                        f"{int(now - entry.checked_at)} s.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    if entry.state == ABSENT:
        return absent_view(BY_NAME[LIGHT].tool)
    if entry.state != "green":
        word = ("Refused" if KEY_REFUSED in entry.reason else
                "Key unusable" if KEY_UNUSABLE in entry.reason else "Not reachable")
        return {"state": "down", "word": word, "dot": "red", "line": entry.reason,
                "last_good": when(cache.fetched_at), "fix": entry.fix or DOWN_FIX}
    if cache.view is None or cache.fetched_at is None:
        return {"state": "checking", "word": "Checking", "dot": "checking"}
    if now - cache.fetched_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale", "dot": "stale",
                "line": f"The last summary from Code hardener is {int(now - cache.fetched_at)} "
                        f"s old.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    return {"state": "live", "word": "Live", "dot": "green", "checked": when(cache.fetched_at),
            **cache.view}
