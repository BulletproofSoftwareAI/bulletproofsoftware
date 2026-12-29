"""The Memory panel on the overview (Task 2.2, M11).

memory's dashboard runs in its own container, memory-dashboard; the home app reads it
through that container's gateway relay (HOST:PORT, which lets front through) with the
dashboard's read-only credential (memory's DASHBOARD_READ_TOKEN_FILE; here bphome's copy,
READ_CREDENTIAL_FILE in /secrets/bphome), presented as a Bearer header, on exactly the
three routes that credential opens (PATHS):

  GET /api/stats      tier_counts, conflict_count (there is no conflicts route) and the
                      timeline of additions per day;
  GET /api/recent     the newest memories; only their type, project and time are kept;
  GET /api/decisions  the decisions; only the count and the newest MAX_DECISIONS titles,
                      each with its time.

bphome answers GET and HEAD only, so the dashboard's search (a POST) is not offered. That
credential can read memory excerpts and whole decisions, so it stays in this process and
never reaches the browser, and the panel keeps only counts, kinds and titles. Every title
is untrusted text: checked, redacted of every current credential value and escaped
(project.text, Jinja2's autoescape). An answer that holds one of the home app's own
credentials is dropped whole, as memory's dashboard drops a store's answer that holds one
of its own ("credential in answer").

A number the dashboard could not read (memory v1.1.25: null in tier_counts and
conflict_count, an empty timeline that its "unread" list names) is shown as "could not be
read", never as 0, and the total is then not given: a sum that leaves a tier out would read as
the whole store (UNREAD).

Every failure is the panel's error state with a fixed line and a fix (a refused
credential, any status but 200, such as the dashboard's own 502 for a "credential in
answer" refusal, an answer of the wrong shape, no answer): never a crash and never the
dashboard's text on the page. Freshness follows the band's rule: an answer older than
STALE_AFTER_S is never shown as live.

Two lines are always said, "off" by design in this build: Rekor publication (memory's
launcher sets REKOR_ENABLED=false; owner ruling) and the Memgraph probe (the dashboard's
MEMGRAPH_PROBE_ENABLED=false; the stack runs no graph tier). The shared allocations show
them green with their text until Task 3.5 maps amber.

The collector asks every 10 s like any source; this source has no light of its own
(memory's and memory-dashboard's lights are their gateways') and fills MemoryCache, as the
project band's source fills ProjectCache.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field

from .collector import ProbeError, Source, describe
from .project import age, iso_seconds
from .project import text as clean_text

# bphome's copy of the dashboard's read credential (shared-secrets: memory-dashboard
# read-token bphome).
READ_CREDENTIAL_FILE = "memory-dashboard-read-token"
HOST = "memory-dashboard"
PORT = 8180  # the dashboard container's gateway relay (BP_GATEWAY_FORWARD 8180:8092)
MAX_RECENT = 5
MAX_DECISIONS = 5
PATHS = ("/api/stats", f"/api/recent?limit={MAX_RECENT}", "/api/decisions")
LIMITS = {"/api/stats": 1024 * 1024, "/api/recent": 256 * 1024, "/api/decisions": 8 * 1024 * 1024}
ASK_S = 3.5  # inside the collector's 4 s cap, so a slow answer is the panel's error, not silence
STALE_AFTER_S = 30
TIERS = (("hot", "Hot"), ("warm", "Warm"), ("cold", "Cold"), ("long_term", "Long-term"),
         ("short_term", "Short-term"), ("working", "Working"))
MAX_WORD = 40
REFUSED_LINE = "The memory dashboard refused the home app's read credential."
MISMATCH_FIX = ("The home app and the memory dashboard hold different read credentials. Run "
                "docker compose up -d --force-recreate init, then docker compose restart "
                "memory-dashboard front")
DOWN_FIX = ("Run docker compose logs memory-dashboard to see why, then docker compose up -d "
            "memory-dashboard")
STALE_FIX = ("The panel has not been refreshed. Run docker compose logs front, then docker "
             "compose restart front")
UNREAD = "could not be read"
OFF_LINES = ("Rekor publication: off. Proofs stay in this stack.",
             "Memgraph probe: off. This stack runs no graph tier.")


@dataclass
class MemoryCache:
    """The last good answer, the last failure (a fixed line, its fix, whether the
    credential was refused, whether the dashboard was reachable at all)."""
    view: dict | None = None
    # The newest records with their times, for the activity feed (feed_of).
    feed: list[dict] = field(default_factory=list)
    fetched_at: float | None = None
    error: str | None = None
    fix: str | None = None
    refused: bool = False
    unreachable: bool = False
    error_at: float | None = None


class Shape(Exception):
    """An answer that is not what the dashboard's route returns."""


def count(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Shape
    return value


def count_or_unread(value) -> int | None:
    """A count, or None for the null memory v1.1.25 answers when it could not read it."""
    return None if value is None else count(value)


def word(value, secrets: list[str]) -> str:
    """A short label (a memory's type or project): a string, cleaned, at most MAX_WORD."""
    if not isinstance(value, str):
        raise Shape
    cleaned = clean_text(value, secrets)
    return cleaned if len(cleaned) <= MAX_WORD else cleaned[:MAX_WORD - 1] + "…"


def day(value) -> str:
    if not isinstance(value, str):
        raise Shape
    return value[:10]


def time_of(value, secrets: list[str]) -> dict:
    """A record's time, and what is shown instead of its age when it is not a time."""
    return {"at": iso_seconds(value), "day": word(day(value), secrets) if value else ""}


def normalize_stats(doc, today: str) -> dict:
    """The panel's numbers. None is a number the dashboard could not read (v1.1.25): a tier,
    the conflicts (from its scroll), today's additions (the scroll's timeline, empty when it
    failed: its "unread" list, strings, names the timeline), and the total whenever a tier is
    None. conflict_count must be present; a missing key is the wrong shape, not "unread"."""
    if not isinstance(doc, dict) or not isinstance(doc.get("tier_counts"), dict) \
            or "conflict_count" not in doc:
        raise Shape
    unread = doc.get("unread", [])
    if not isinstance(unread, list) or not all(isinstance(u, str) for u in unread):
        raise Shape
    tiers_in = doc["tier_counts"]
    for value in tiers_in.values():
        count_or_unread(value)
    tiers = [(label, count_or_unread(tiers_in.get(key, 0))) for key, label in TIERS]
    conflicts = count_or_unread(doc["conflict_count"])
    timeline = doc.get("timeline", [])
    if not isinstance(timeline, list):
        raise Shape
    added = 0
    for item in timeline:
        if isinstance(item, dict):
            when, n = item.get("date"), item.get("count")
        elif isinstance(item, list) and len(item) == 2:
            when, n = item
        else:
            raise Shape
        if day(when) == today:
            added = count(n)
        else:
            count(n)
    if conflicts is None or any("timeline" in u for u in unread):
        added = None  # the timeline comes from the scroll that could not be read
    total = None if any(n is None for _, n in tiers) else sum(n for _, n in tiers)
    return {"total": total, "today": added, "conflicts": conflicts, "tiers": tiers}


def normalize_recent(doc, secrets: list[str]) -> list[dict]:
    if not isinstance(doc, dict) or not isinstance(doc.get("memories"), list):
        raise Shape
    kept = []
    for item in doc["memories"]:
        if not isinstance(item, dict):
            raise Shape
        kind = word(item.get("type", "unknown"), secrets)
        project = item.get("project") or ""
        created = item.get("created_at") or ""
        kept.append((day(created) if created else "",
                     {"kind": kind, "project": word(project, secrets) if project else "",
                      **time_of(created, secrets)}))
    kept.sort(key=lambda k: k[0], reverse=True)
    return [row for _, row in kept[:MAX_RECENT]]


def normalize_decisions(doc, secrets: list[str]) -> dict:
    if not isinstance(doc, dict) or not isinstance(doc.get("decisions"), list):
        raise Shape
    kept = []
    for item in doc["decisions"]:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            raise Shape
        when = item.get("decided_at") or ""
        if not isinstance(when, str):
            raise Shape
        kept.append((when, {"title": clean_text(item["title"], secrets),
                            **time_of(when, secrets)}))
    # By the time, whatever offset it is written with; one that is not a time comes last.
    kept.sort(key=lambda k: (-1 if k[1]["at"] is None else k[1]["at"], k[0]), reverse=True)
    total = count(doc.get("total", len(kept)))
    return {"total": total, "recent": [row for _, row in kept[:MAX_DECISIONS]]}


def feed_of(recent, decisions, secrets: list[str]) -> list[dict]:
    """The same memories and decisions as the activity feed lists them (activity.py): each with
    its full time. Both answers were checked by the two functions above; one without a usable
    time is left out. A decision is listed once, by its title."""
    newest = sorted(((iso_seconds(d.get("decided_at")), d) for d in decisions["decisions"]),
                    key=lambda p: p[0] or 0, reverse=True)[:MAX_DECISIONS]
    out = [{"at": at, "text": f"Decision recorded: {clean_text(d['title'], secrets)}"}
           for at, d in newest if at is not None]
    listed = {e["at"] for e in out}
    for item in recent["memories"][:MAX_RECENT]:
        at, kind = iso_seconds(item.get("created_at")), word(item.get("type", "unknown"), secrets)
        if at is None or (kind == "decision" and at in listed):
            continue
        project = item.get("project")
        out.append({"at": at, "text": f"Memory stored: {kind}"
                    + (f", project {word(project, secrets)}" if project else "")})
    return out


def holds_credential(body: bytes, secrets: list[str]) -> bool:
    text = body.decode("utf-8", "replace")
    return any(v and len(v) >= 8 and v in text for v in secrets)


def memory_source(store, cache: MemoryCache, clock=time.time, host: str = HOST,
                  port: int = PORT) -> Source:
    """The panel's source: no light; it fills ``cache`` and never raises."""
    from . import probes

    def failed(line: str, fix: str = DOWN_FIX, refused: bool = False,
               unreachable: bool = False) -> None:
        cache.error, cache.fix, cache.refused, cache.unreachable = line, fix, refused, unreachable
        cache.error_at = clock()

    async def ask() -> None:
        try:
            credential = store.read(READ_CREDENTIAL_FILE)
        except ProbeError as exc:
            failed(f"The home app {exc}.")
            return
        auth = (("Authorization", f"Bearer {credential}"),)
        try:
            answers = await asyncio.gather(*(
                probes.http_get(host, port, path, auth, limit=LIMITS[path.split("?", 1)[0]])
                for path in PATHS))
        except ProbeError:
            failed("The memory dashboard's answer was too large or not HTTP.")
            return
        except (OSError, TimeoutError) as exc:
            failed(f"The memory dashboard is not reachable: {describe(exc)}.", unreachable=True)
            return
        finally:
            credential = ""
        for path, (status, _) in zip(PATHS, answers):
            if status in (401, 403):
                failed(REFUSED_LINE, MISMATCH_FIX, refused=True)
                return
        for path, (status, _) in zip(PATHS, answers):
            if status != 200:
                failed(f"The memory dashboard answered {status} for GET {path.split('?', 1)[0]}.")
                return
        secrets = store.values()
        for path, (_, body) in zip(PATHS, answers):
            if holds_credential(body, secrets):
                failed(f"The memory dashboard's answer to GET {path.split('?', 1)[0]} held a "
                       "credential; it was dropped.")
                return
        now = clock()
        parsed, docs = [], []
        for path, (_, body) in zip(PATHS, answers):
            route = path.split("?", 1)[0]
            try:
                doc = json.loads(body)
                docs.append(doc)
                if route == "/api/stats":
                    parsed.append(normalize_stats(doc, time.strftime("%Y-%m-%d", time.gmtime(now))))
                elif route == "/api/recent":
                    parsed.append(normalize_recent(doc, secrets))
                else:
                    parsed.append(normalize_decisions(doc, secrets))
            except (ValueError, Shape, TypeError, AttributeError, KeyError):
                failed(f"The memory dashboard's answer to GET {route} was not the expected shape.")
                return
        stats, recent, decisions = parsed
        cache.view = {"stats": stats, "recent": recent, "decisions": decisions}
        cache.feed = feed_of(docs[1], docs[2], secrets)
        cache.fetched_at = now
        cache.error = cache.fix = cache.error_at = None
        cache.refused = cache.unreachable = False

    async def probe() -> dict:
        try:
            await asyncio.wait_for(ask(), ASK_S)
        except TimeoutError:
            failed(f"The memory dashboard did not answer within {ASK_S:g} s.", unreachable=True)
        except Exception:  # noqa: BLE001 - the panel's error state, never a crash
            failed("The memory dashboard could not be read.")
        return {}

    return Source("memory-panel", (), probe)


# --- the panel's view ------------------------------------------------------------------


def plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def tier_bar(tiers: list[tuple[str, int | None]], total: int | None) -> list[dict]:
    """The bar's parts in percent, one for each tier that holds memories. None when a tier could
    not be read: a bar without it would read as the whole store."""
    parts, before = [], 0
    if not total:
        return parts
    for (key, _), (_, n) in zip(TIERS, tiers):
        if n:
            parts.append({"key": key, "x": f"{100 * before / total:.3f}",
                          "width": f"{100 * n / total:.3f}"})
            before += n
    return parts


def panel_view(cache: MemoryCache, now: float, when) -> dict:
    """What the Memory panel shows now."""
    base = {"notes": [{"state": "green", "text": line} for line in OFF_LINES]}
    times = [t for t in (cache.fetched_at, cache.error_at) if t is not None]
    if not times:
        return {**base, "state": "checking", "word": "Checking", "dot": "none"}
    latest = max(times)
    if now - latest > STALE_AFTER_S:
        return {**base, "state": "stale", "word": "Stale", "dot": "none",
                "line": f"No answer from the memory dashboard for {int(now - latest)} s.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    if cache.error_at is not None and (cache.fetched_at is None or cache.error_at >= cache.fetched_at):
        word_ = "Refused" if cache.refused else "Not reachable" if cache.unreachable else "Error"
        return {**base, "state": "down", "word": word_, "dot": "red", "line": cache.error,
                "last_good": when(cache.fetched_at), "fix": cache.fix or DOWN_FIX}
    s, r, d = cache.view["stats"], cache.view["recent"], cache.view["decisions"]

    def said(n: int | None) -> str:
        return UNREAD if n is None else f"{n:,}"

    def aged(rows: list[dict]) -> list[dict]:
        # A time more than a minute ahead (clock skew) has no age: its date is shown.
        return [{**row, "age": row["day"] if row["at"] is None or row["at"] - now > 60
                 else age(now - row["at"])}
                for row in rows]
    return {**base, "state": "live", "word": "Live", "dot": "green",
            "total": said(s["total"]), "total_unread": s["total"] is None,
            "total_word": "memory" if s["total"] == 1 else "memories",
            "bar": tier_bar(s["tiers"], s["total"]),
            "tiers": [(key, label, said(n)) for (key, _), (label, n) in zip(TIERS, s["tiers"])],
            "facts": [("Added today", said(s["today"]), False),
                      ("Disagreements to look at", said(s["conflicts"]), bool(s["conflicts"]))],
            "recent": aged(r), "decisions": aged(d["recent"]),
            "decisions_total": plural(d["total"], "decision", "decisions") + " recorded"}
