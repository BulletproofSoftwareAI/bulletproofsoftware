"""The project status page's data (docs/project-status-data.md): the history of each project
and status_page(), the one pure function that gives the page everything it shows.

The history. The conductor's state says how a project is, not how it got there. So each good
summary the band's source gets (project.py, every 10 s) is compared with the last one, and what
changed is kept in the data directory: one total per day, the changes as events, and the last
summary's tasks to compare the next one with. Rules:

- One file per project, project-history-0.json to -7.json (bp-project-history/1, 0600), written
  by Store.write (atomic: a crash leaves the old file) and only when something changed or a new
  day began. A ninth project takes the file of the one that changed longest ago.
- Bounded: MAX_DAYS days, MAX_EVENTS events, the summary's own limit of tasks, MAX_FILE bytes.
- A file with other content is named in the log, kept, and used again only when no other is
  free. One that cannot be read is tried again each time; for a day no new project begins, as
  its history may be in that file. A file of a newer schema (left by a newer version) is never
  read or replaced. Of two files of one project the newest counts.
- A partial summary is not recorded: a task missing from it is not a removed one. Decisions or
  releases that could not be read stay as they were.
- A clock behind the last recorded change is not believed for a day: a moment with a wrong
  clock must not cost the days after it. Then the history goes on from the earlier time.
- Days are UTC days, as every time the dashboard shows.
- The summary's texts are already redacted (project.normalize), so no secret value is stored.

The files are in the data volume bphome-data, which a backup saves whole. An older version
reads its files by name, so it ignores these.
"""

from __future__ import annotations

import calendar
import json
import math
import re
import threading
import time

from .approvals import _when as approval_time
from .audit import (APPROVAL_APPROVE, APPROVAL_DENY, APPROVAL_NOT_SAVED, LOG_FILE, ROTATE_BYTES,
                    SERVICE)
from .collector import describe, log
from .project import MAX_TIME, TASK_STATES, age, gate_kind, task_counts
from .store import Store, StoreError

SCHEMA = "bp-project-history/1"
SLOTS = 8
MAX_FILE = 2 * 1024 * 1024
MAX_DAYS = 400
MAX_EVENTS = 200
MAX_ALIKE = 10  # of one kind at one time, listed one by one; the rest is one event
MAX_TEXT = 300
DAY_S = 86400
CLOCKS_S = 600  # two clocks may differ by this much
PATIENCE_S = DAY_S  # for a clock that is behind and a file that cannot be read

FORECAST_DAYS = 14
WEEK = 7
MIN_FINISHED = 5
MAX_FORECAST_DAYS = 3650  # later than ten years is not a date
MAX_AREAS = 24
MAX_SHOWN = 50
NO_AREA = "No area"
OTHER_AREAS = "Other areas"
OWNER_WORDS = frozenset({"you", "owner", "the owner", "user", "the user", "operator",
                         "the operator", "admin", "the admin"})
# Written where an owner's name would stand; the decision then has none.
NO_OWNER = frozenset({"", "tbd", "tba", "none", "nobody", "unknown", "agent", "the agent"})
VERSIONS_LINE = ("The project-state exporter sends no task details that this home app can read: "
                 "the two are of different versions.")
VERSIONS_FIX = "Run docker compose up -d, which starts both from the same release"
OVER = ("done", "skipped")  # the states with nothing left to do


# --- numbers and days --------------------------------------------------------------------


def day_of(seconds: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(seconds))


def day_after(day: str, days: int) -> str:
    return day_of(calendar.timegm(time.strptime(day, "%Y-%m-%d")) + days * DAY_S)


def cents(hours: float | None) -> int:
    """Hours in hundredths: sums and divisions of whole numbers are exact."""
    return round((hours or 0) * 100)


def hours(value: int) -> int | float:
    return value // 100 if value % 100 == 0 else value / 100


def percent(done: int, total: int, complete: bool) -> int | None:
    """Rounded, and 100 only when nothing is left."""
    if not total:
        return None
    return 100 if complete else min(99, (200 * done + total) // (2 * total))


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def sentence(text: str) -> str:
    return text if text.endswith((".", "?", "!", "…")) else text + "."


# --- comparing two summaries -------------------------------------------------------------


def matched(before: list[dict], now: list[dict], name: str = "name") -> list[dict | None]:
    """For each entry of ``now`` the one of ``before`` that is the same: by id, else by name
    unless both have an id. Each is used once, so entries that share one pair up in order."""
    ids: dict[str, list[int]] = {}
    names: dict[str, list[int]] = {}
    for i, row in enumerate(before):
        if row["id"]:
            ids.setdefault(row["id"].casefold(), []).append(i)
        names.setdefault(row[name].casefold(), []).append(i)
    used: set[int] = set()
    out: list[dict | None] = [None] * len(now)
    for n, row in enumerate(now):
        for i in ids.get(row["id"].casefold(), ()) if row["id"] else ():
            if i not in used:
                used.add(i)
                out[n] = before[i]
                break
    for n, row in enumerate(now):
        if out[n] is not None:
            continue
        for i in names.get(row[name].casefold(), ()):
            if i not in used and not (row["id"] and before[i]["id"]):
                used.add(i)
                out[n] = before[i]
                break
    return out


def with_times(tasks: list[dict], history: dict | None, now: float
               ) -> tuple[list[dict], list[dict | None]]:
    """(tasks, the recorded task of each): every task with done_at and started_at, the time
    in the state file, else the time the home app saw it happen, else None: it was so when the
    home app first saw the task. A time in the future is not believed."""
    known = matched(history["tasks"], tasks) if history else [None] * len(tasks)
    rows = []
    for task, old in zip(tasks, known):
        done_at = started_at = None
        if task["state"] == "done":
            if task["completed_at"] is not None and task["completed_at"] <= now:
                done_at = task["completed_at"]
            elif old is not None:
                done_at = old["done_at"] if old["state"] == "done" else int(now)
        if task["started_at"] is not None and task["started_at"] <= now:
            started_at = task["started_at"]
        elif old is not None:
            started_at = old["started_at"]
            if started_at is None and old["state"] == "todo" \
                    and task["state"] not in ("todo", "skipped"):
                started_at = int(now)
        rows.append({**task, "done_at": done_at, "started_at": started_at})
    return rows, known


def totals(rows: list[dict]) -> dict:
    """What is done and what there is, without the skipped tasks. The hours only when every
    task has an estimate and they are not all zero."""
    counts = task_counts(rows)
    counted = [r for r in rows if r["state"] != "skipped"]
    done = [r for r in counted if r["state"] == "done"]
    total = sum(cents(r["hours"]) for r in counted)
    known = total > 0 and all(r["hours"] is not None for r in counted)
    return {"tasks_done": counts["done"], "tasks_total": sum(counts.values()) - counts["skipped"],
            "hours_done": hours(sum(cents(r["hours"]) for r in done)) if known else None,
            "hours_total": hours(total) if known else None}


def share(total: dict) -> int | None:
    """The percentage of a day's totals: by hours when it has them, else by tasks."""
    complete = total["tasks_done"] == total["tasks_total"]
    if total["hours_total"] is not None:
        return percent(cents(total["hours_done"]), cents(total["hours_total"]), complete)
    return percent(total["tasks_done"], total["tasks_total"], complete)


WORDS = {"done": "Finished", "started": "Started", "blocked": "Blocked", "failed": "Failed",
         "skipped": "Skipped", "reopened": "Opened again", "unblocked": "No longer blocked"}


def change_of(old: str, new: str) -> str | None:
    """The kind of event a task's change of state is."""
    if old == new:
        return None
    if new in ("done", "blocked", "failed", "skipped"):
        return new
    if old in OVER:
        return "reopened"
    if old == "blocked":
        return "unblocked"
    return "started" if new == "in_progress" else None


def task_events(rows: list[dict], known: list[dict | None], now: int) -> list[dict]:
    found: dict[str, list[dict]] = {}
    for row, old in zip(rows, known):
        kind = change_of(old["state"] if old else "todo", row["state"])
        if kind is None:
            continue
        text = f"{WORDS[kind]}: {row['name']}"
        if kind == "blocked" and row["blocked_reason"]:
            text = f"{sentence(text)} {row['blocked_reason']}"
        at = {"done": row["done_at"], "started": row["started_at"]}.get(kind)
        if at is None and old is None and kind in ("done", "started"):
            continue  # when it happened is not known, only that it was not today's news
        found.setdefault(kind, []).append({"at": now if at is None else at, "kind": kind,
                                           "text": cut(text)})
    out = []
    for kind, events in found.items():
        if len(events) > MAX_ALIKE + 1:
            rest = len(events) - MAX_ALIKE
            events = [*events[:MAX_ALIKE],
                      {"at": now, "kind": kind, "text": f"{WORDS[kind]}: {rest} more tasks"}]
        out += events
    return out


def plan_event(before: dict, rows: list[dict], known: list[dict | None], total: dict,
               now: int) -> list[dict]:
    """One event for tasks added or removed and estimates changed, with what that did to the
    percentage when nothing was finished or opened again at the same time."""
    kept = {id(old) for old in known if old is not None}
    gone = [old for old in before["tasks"] if id(old) not in kept]
    added = sum(1 for row, old in zip(rows, known) if old is None and row["state"] not in OVER)
    removed = sum(1 for old in gone if old["state"] not in OVER)
    changed = sum(1 for row, old in zip(rows, known)
                  if old is not None and row["hours"] != old["hours"])
    undated = sum(1 for row, old in zip(rows, known)
                  if old is None and row["state"] == "done" and row["done_at"] is None)
    parts = [text for n, text in ((added, f"{plural(added, 'task')} added"),
                                  (undated, f"{plural(undated, 'finished task')} added"),
                                  (removed, f"{plural(removed, 'task')} removed"),
                                  (changed, f"{plural(changed, 'estimate')} changed")) if n]
    if not parts:
        return []
    text = ", ".join(parts)
    was = before["days"][-1]
    same_basis = (was["hours_total"] is None) == (total["hours_total"] is None)
    key, unit = ("tasks_total", "") if total["hours_total"] is None else ("hours_total", " h")
    if same_basis and was[key] != total[key]:
        text += f" ({total[key]}{unit} planned, before {was[key]}{unit})"
    finished = any(((old["state"] if old else "todo") == "done") != (row["state"] == "done")
                   for row, old in zip(rows, known)) or any(o["state"] == "done" for o in gone)
    old_share, new_share = share(was), share(total)
    if same_basis and not finished and None not in (old_share, new_share) \
            and old_share != new_share:
        text += f". Complete: {new_share}%, before {old_share}%"
    return [{"at": now, "kind": "plan", "text": text}]


def decision_events(before: dict, progress: dict, now: int) -> list[dict]:
    listed = progress["decisions"]
    if before["decisions"] is None or "decisions" in progress["unread"]:
        return []  # nothing to compare with
    # With more decisions than the summary lists, one that comes or goes proves nothing.
    whole = progress["decisions_total"] <= len(listed) and len(before["decisions"]) < MAX_SHOWN
    known = matched(before["decisions"], listed, "text")
    lines = []
    for row, old in zip(listed, known):
        if row["open"]:
            if old is None:
                lines.append(f"New open decision: {row['text']}")
            elif not old["open"]:
                lines.append(f"Decision open again: {row['text']}")
        elif old["open"] if old is not None else whole:
            line = f"Decided: {row['text']}"
            lines.append(f"{sentence(line)} Choice: {row['choice']}" if row["choice"] else line)
    if whole:
        kept = {id(old) for old in known if old is not None}
        lines += [f"No longer open: {old['text']}" for old in before["decisions"]
                  if old["open"] and id(old) not in kept]
    return [{"at": now, "kind": "decision", "text": cut(line)} for line in lines]


def advance(before: dict | None, current: dict, now: float) -> dict:
    """The history after ``current``, a project's checked summary with its progress. The
    first one is only a starting point: it makes no events."""
    progress, now = current["progress"], int(now)
    rows, known = with_times(progress["tasks"], before, now)
    total, today = totals(rows), day_of(now)
    released = {r["version"]: r["released_at"] for r in progress["releases"]
                if r["released_at"] is not None and r["released_at"] <= now}
    decisions = [{k: d[k] for k in ("id", "text", "open")} for d in progress["decisions"]]
    versions = list(released)
    # What could not be read stays as it was; None is not known yet.
    if "decisions" in progress["unread"]:
        decisions = before["decisions"] if before else None
    if "releases" in progress["unread"]:
        released, versions = {}, before["releases"] if before else None
    gates = {g["name"]: g["value"] for g in current["gates"] or []}
    if before is None:
        events, days = [], []
    else:
        events = [*task_events(rows, known, now), *plan_event(before, rows, known, total, now),
                  *decision_events(before, progress, now)]
        if current["gates"] is None:
            gates = before["gates"]
        for name, value in gates.items():
            if (old := before["gates"].get(name)) != value:
                events.append({"at": now, "kind": "gate", "text": cut(
                    f"Gate {name}: {value}" + (f", before {old}" if old else ""))})
        events += [{"at": at, "kind": "release", "text": cut(f"Released: {version}")}
                   for version, at in released.items()
                   if before["releases"] is not None and version not in before["releases"]]
        # A clock that went back: what is after today did not happen.
        events += [e for e in before["events"] if e["at"] <= now]
        events = sorted(events, key=lambda e: e["at"])[-MAX_EVENTS:]
        days = [d for d in before["days"] if d["day"] < today]
    return {"schema": SCHEMA, "folder": current["folder"],
            "title": current["name"] or current["folder"],
            "began_at": before["began_at"] if before else now, "recorded_at": now,
            "days": [*days, {"day": today, **total}][-MAX_DAYS:], "events": events,
            "tasks": [{k: r[k] for k in TASK_KEYS} for r in rows],
            "decisions": decisions, "gates": gates, "releases": versions}


# --- the files ---------------------------------------------------------------------------

TASK_KEYS = ("id", "name", "area", "state", "hours", "started_at", "done_at")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def is_text(value) -> bool:
    return type(value) is str


def is_time(value) -> bool:
    return type(value) is int and 0 <= value <= MAX_TIME


def is_number(value) -> bool:
    return type(value) in (int, float) and 0 <= value < 1e9


def is_day(value) -> bool:
    if type(value) is not str or not _DAY.fullmatch(value):
        return False
    try:
        return day_after(value, 0) == value
    except (ValueError, OverflowError):
        return False


def optional(check):
    return lambda value: value is None or check(value)


def is_list_of(fields: dict):
    def check(value) -> bool:
        return isinstance(value, list) and all(
            isinstance(row, dict) and set(row) == set(fields)
            and all(ok(row[key]) for key, ok in fields.items()) for row in value)
    return check


FORM = {
    "schema": lambda v: v == SCHEMA, "folder": is_text, "title": is_text,
    "began_at": is_time, "recorded_at": is_time,
    "days": is_list_of({"day": is_day, "tasks_done": is_number, "tasks_total": is_number,
                        "hours_done": optional(is_number), "hours_total": optional(is_number)}),
    "events": is_list_of({"at": is_time, "kind": is_text, "text": is_text}),
    "tasks": is_list_of({"id": optional(is_text), "name": is_text, "area": optional(is_text),
                         "state": lambda v: v in TASK_STATES, "hours": optional(is_number),
                         "started_at": optional(is_time), "done_at": optional(is_time)}),
    "decisions": optional(is_list_of({"id": optional(is_text), "text": is_text,
                                      "open": lambda v: type(v) is bool})),
    "gates": lambda v: isinstance(v, dict) and all(is_text(x) for x in v.values()),
    "releases": optional(lambda v: isinstance(v, list) and all(is_text(x) for x in v)),
}


def in_form(doc) -> bool:
    return isinstance(doc, dict) and set(doc) == set(FORM) \
        and all(ok(doc[key]) for key, ok in FORM.items()) and bool(doc["days"])


def encode(doc: dict) -> bytes:
    """The file's bytes; the oldest events go first when it would be too large."""
    while True:
        data = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(data) <= MAX_FILE:
            return data
        if not doc["events"]:
            raise StoreError("a project's history is larger than 2 MB")
        doc["events"] = doc["events"][len(doc["events"]) // 2 + 1:]


def changed_at(doc: dict, now: float) -> int:
    """When a project last changed; a time in the future is the oldest, not the newest."""
    return doc["recorded_at"] if doc["recorded_at"] <= now else -1


class ProjectHistory:
    """The history files of one data directory. record() runs in a thread of the band's
    source, view() in one of a page's; a history once made is replaced, never altered."""

    def __init__(self, store: Store):
        self.store = store
        self.docs: dict[int, dict] | None = None  # by slot; None until the files are read
        self.damaged: set[int] = set()
        self.free: set[int] = set()
        self.unread: set[int] = set()  # refused or failed: tried again
        self.waits: dict[str | None, float] = {}  # by folder (None: the files): since when
        self.seen: dict[str, int] = {}  # by folder: when it was last found up to date
        self.logged: str | None = None
        self._lock = threading.Lock()

    def _log(self, line: str) -> None:
        if line != self.logged:  # every 10 s the same line would fill the log
            log(line)
            self.logged = line

    def _waited(self, key: str | None, now: float) -> bool:
        """Whether the trouble of ``key`` has lasted for PATIENCE_S."""
        self.waits[key] = min(self.waits.get(key, now), now)
        return now - self.waits[key] >= PATIENCE_S

    def _load(self) -> dict[int, dict]:
        """The files, read once; one that could not be read is tried again."""
        first = self.docs is None
        docs = dict(self.docs or {})
        for slot in range(SLOTS) if first else sorted(self.unread):
            name = f"project-history-{slot}.json"
            doc, why = None, f"not a {SCHEMA} document"
            try:
                data = self.store.read(name, MAX_FILE)
                self.unread.discard(slot)
                if data is None:
                    self.free.add(slot)
                    continue
                doc = json.loads(data.decode("utf-8"))
            except StoreError as exc:
                if slot not in self.unread:
                    log(f"{name} cannot be read: {exc.reason}; it is tried again")
                self.unread.add(slot)
                continue
            except (ValueError, RecursionError):
                why = "not JSON"
            schema = doc.get("schema") if isinstance(doc, dict) else None
            if is_text(schema) and schema.startswith("bp-project-history/") and schema != SCHEMA:
                log(f"{name} is of another version ({schema[:40]!r}); it is left alone")
            elif in_form(doc):
                docs[slot] = doc
            else:
                self.damaged.add(slot)
                log(f"{name} cannot be used: {why}; that project's history starts again")
        for slot, doc in list(docs.items()):
            if any(d["folder"] == doc["folder"] and (d["recorded_at"], -n) >
                   (doc["recorded_at"], -slot) for n, d in docs.items()):
                del docs[slot]
                self.damaged.add(slot)
                log(f"project-history-{slot}.json is an older one of the same project; not used")
        if not self.unread:
            self.waits.pop(None, None)
        self.docs = docs
        return docs

    def _slot(self, docs: dict[int, dict], folder: str, now: float) -> int | None:
        """The project's own file, else an unused one, a damaged one, or the one of the
        project that changed longest ago; None when there is none to take, or not yet."""
        own = next((slot for slot, doc in docs.items() if doc["folder"] == folder), None)
        if own is not None:
            return own
        if self.unread and not self._waited(None, now):
            return None  # the project's history may be in the file that cannot be read
        if spare := self.free or self.damaged or self.unread:
            return min(spare)
        if not docs:
            self._log("no project history is kept: every file is of another version")
            return None
        return min(docs, key=lambda slot: changed_at(docs[slot], now))

    def record(self, current: dict, now: float) -> None:
        """Compare a checked summary with the last one and keep what changed. A problem is a
        line in the log, never an error: the next summary is compared with the same last
        one, so nothing is lost."""
        progress, folder = current.get("progress"), current["folder"]
        if progress is None or progress["partial"] or not self._lock.acquire(blocking=False):
            return
        try:
            docs = self._load()
            slot = self._slot(docs, folder, now)
            if slot is None:
                return
            before = docs.get(slot)
            if before is not None and before["folder"] != folder:
                before = None
            if before is not None and int(now) < before["recorded_at"] \
                    and not self._waited(folder, now):
                self._log("the project history waits: the clock is behind its last change")
                return
            self.waits.pop(folder, None)
            doc = advance(before, current, now)
            if before is None or {**doc, "recorded_at": 0} != {**before, "recorded_at": 0}:
                self.store.write(f"project-history-{slot}.json", encode(doc))
                self.docs = {**docs, slot: doc}
                for spare in (self.free, self.damaged, self.unread):
                    spare.discard(slot)
            kept = {d["folder"] for d in self.docs.values()}
            self.seen = {f: at for f, at in {**self.seen, folder: int(now)}.items() if f in kept}
            self.logged = None
        except StoreError as exc:
            self._log(f"the project history is not kept: {exc.reason}")
        except Exception as exc:  # the band and the page work without it
            self._log(f"the project history is not kept: {type(exc).__name__}: {describe(exc)}")
        finally:
            self._lock.release()

    def view(self, folder: str | None, now: float = math.inf) -> dict | None:
        """The history of ``folder``, or of the project that changed last, with seen_at, the
        last time it was found up to date; None when there is none, or none yet: a page
        neither waits for the files nor fails because of them."""
        if self.docs is None and self._lock.acquire(blocking=False):
            try:
                self._load()
            except Exception as exc:
                self._log(f"the project history cannot be read: {type(exc).__name__}: "
                          f"{describe(exc)}")
            finally:
                self._lock.release()
        docs = [d for d in (self.docs or {}).values() if folder is None or d["folder"] == folder]
        if not docs:
            return None
        doc = max(docs, key=lambda d: changed_at(d, now))
        return {**doc, "seen_at": max(doc["recorded_at"], self.seen.get(doc["folder"], 0))}


# --- approvals ---------------------------------------------------------------------------

_DECISION = re.compile(rf"([0-9TZ:-]{{20}}) {SERVICE} "
                       rf"({APPROVAL_APPROVE}|{APPROVAL_DENY}|{APPROVAL_NOT_SAVED}) "
                       r"id=([0-9a-f]{32}) by=\S+ ip=\S+")


def approval_log(store: Store) -> str:
    """The audit log's two files as one text, oldest first; what cannot be read is empty."""
    out = []
    for name in (f"{LOG_FILE}.1", LOG_FILE):
        try:
            out.append((store.read(name, 2 * ROTATE_BYTES) or b"").decode("ascii", "replace"))
        except StoreError:
            continue
    return "".join(out)


def approval_events(audit_log: str) -> list[dict]:
    """The decisions of the audit log. One that could not be saved was not made."""
    out: list[dict | None] = []
    made: dict[str, list[int]] = {}  # each request's decisions: their places in out
    for line in audit_log.splitlines():
        found = _DECISION.fullmatch(line)
        at = approval_time(found[1]) if found else None
        if at is None:
            continue
        if found[2] == APPROVAL_NOT_SAVED:
            if made.get(found[3]):
                out[made[found[3]].pop()] = None
            continue
        word = "granted" if found[2] == APPROVAL_APPROVE else "denied"
        made.setdefault(found[3], []).append(len(out))
        out.append({"at": int(at), "kind": "approval",
                    "text": f"Approval {word}: request {found[3][:8]}"})
    return [event for event in out if event is not None]


# --- what the page shows -----------------------------------------------------------------


def shown(rows: list, total: int | None = None) -> dict:
    return {"items": rows[:MAX_SHOWN], "total": len(rows) if total is None else total}


def finished_per_day(rows: list[dict], now: float) -> list[tuple[int, int]]:
    """(hundredths of hours, tasks) finished on each of the last 14 days, today last."""
    days = [day_after(day_of(now), i - FORECAST_DAYS + 1) for i in range(FORECAST_DAYS)]
    out = {day: (0, 0) for day in days}
    for row in rows:
        if row["state"] == "done" and row["done_at"] is not None:
            day = day_of(row["done_at"])
            if day in out:
                out[day] = (out[day][0] + cents(row["hours"]), out[day][1] + 1)
    return [out[day] for day in days]


def date_for(left: int, done: int, days: int, now: float) -> str | None:
    """The day ``left`` is finished at ``done`` per ``days`` days; None without a pace, or
    beyond ten years."""
    if done <= 0:
        return None
    ahead = -(-left * days // done)
    return day_after(day_of(now), ahead) if ahead <= MAX_FORECAST_DAYS else None


def days_of_work(rows: list[dict], now: float) -> int:
    """How many of the last 14 days the project has existed: from its first dated work, or all
    of them when a finished task has no date, as the work is then older than the dates say."""
    if any(r["state"] == "done" and r["done_at"] is None for r in rows):
        return FORECAST_DAYS
    first = min((t for r in rows for t in (r["started_at"], r["done_at"]) if t is not None),
                default=0)
    return min(FORECAST_DAYS, max(0, int(now) // DAY_S - first // DAY_S) + 1)


def open_phase(phases: list[dict]) -> dict | None:
    """The phase the run is in: the last one of its history, when it has begun and not ended.
    The tasks of the phases after it are often not listed yet."""
    last = phases[-1] if phases else None
    return last if last and last["started_at"] is not None and last["completed_at"] is None \
        else None


def waiting_gates(run: dict) -> int:
    """The gates a run still has ahead. Between two phases none is open, and these are what
    says that the run goes on; a run that records no phases can have them too."""
    return sum(gate_kind(g["value"]) == "wait" for g in run["gates"] or [])


def plan_open(run: dict) -> str | None:
    """Why a run that lists its phases ahead of time may go on, while it has not recorded its end:
    "later_phases" are planned, or only "no_end" is known. None without such a list."""
    if run["milestones"] is None:
        damaged = any(p.startswith("phases_planned:") for p in run["problems"])
        return "no_end" if damaged else None
    return "later_phases" if any(m["state"] == "upcoming" for m in run["milestones"]) else "no_end"


def forecast(total: dict, per_day: list[tuple[int, int]], span: int, partial: bool,
             now: float, goes_on: bool = False, stopped: bool = False) -> dict:
    """``per_day``: finished_per_day's; ``span``: days_of_work's; ``goes_on``: the run is in a
    phase, has gates ahead or lists its phases without a recorded end; ``stopped``: it ended
    before its end, so no date can be right."""
    out = {"state": "known", "likely": None, "earliest": None, "latest": None,
           "hours_left": None, "hours_per_day": None, "pace_days": span}
    if stopped:
        return {**out, "state": "stopped"}
    if partial:
        return {**out, "state": "partial"}
    if not total["tasks_total"]:
        return {**out, "state": "no_tasks"}
    if total["tasks_done"] == total["tasks_total"]:
        return {**out, "state": "goes_on" if goes_on else "finished"}
    if total["hours_total"] is None:
        return {**out, "state": "no_estimates"}
    left = cents(total["hours_total"]) - cents(total["hours_done"])
    out["hours_left"] = hours(left)
    if not left:
        return {**out, "state": "no_hours_left"}
    pace, counted = [h for h, _ in per_day], sum(n for _, n in per_day)
    if total["tasks_done"] < MIN_FINISHED or 0 < counted < MIN_FINISHED:
        return {**out, "state": "not_enough"}
    likely = date_for(left, sum(pace), span, now)
    if likely is None:
        return {**out, "state": "no_recent_work"}
    # The project's own weeks; one younger than a week has none to compare. In 8 to 13 days
    # no week has the work of both ends, so the whole time can be faster, or slower, than each
    # of its weeks: it is then the best, or the worst, pace that was kept.
    weeks = [sum(pace[i:i + WEEK]) for i in range(FORECAST_DAYS - span, FORECAST_DAYS - WEEK + 1)]
    best, worst = (date_for(left, pick(weeks), WEEK, now) if weeks else None
                   for pick in (max, min))
    return {**out, "likely": likely,
            "earliest": min(best or likely, likely) if weeks else None,
            "latest": None if worst is None else max(worst, likely),
            "hours_per_day": hours(round(sum(pace) / span))}


def areas_of(rows: list[dict], by_hours: bool, known: bool, pace: int, span: int, partial: bool,
             now: float) -> list[dict]:
    """The areas in the order the tasks name them, the last one standing for the rest when
    there are more than MAX_AREAS. Their dates take the areas one after the other."""
    groups: dict[str, tuple[str, list[dict]]] = {}
    for row in rows:
        if row["state"] != "skipped":
            name = row["area"] or NO_AREA
            groups.setdefault(name.casefold(), (name, []))[1].append(row)
    found = list(groups.values())
    if len(found) > MAX_AREAS:
        rest = [row for _, tasks in found[MAX_AREAS - 1:] for row in tasks]
        found = [*found[:MAX_AREAS - 1], (OTHER_AREAS, rest)]
    out, ahead = [], 0
    for name, tasks in found:
        done = [r for r in tasks if r["state"] == "done"]
        complete = len(done) == len(tasks) and not partial
        all_h, done_h = (sum(cents(r["hours"]) for r in some) for some in (tasks, done))
        ahead += all_h - done_h
        begun = [t for r in tasks for t in (r["started_at"], r["done_at"]) if t is not None]
        ends = [r["done_at"] for r in done]
        out.append({
            "name": name,
            "percent": None if partial else percent(done_h, all_h, complete)
            if by_hours and all_h else percent(len(done), len(tasks), complete),
            "hours_done": hours(done_h) if by_hours else None,
            "hours_total": hours(all_h) if by_hours else None,
            "tasks_done": len(done), "tasks_total": len(tasks),
            "blocked": sum(1 for r in tasks if r["state"] == "blocked"),
            "state": "done" if complete else
            "planned" if all(r["state"] == "todo" for r in tasks) else "started",
            "started": day_of(min(begun)) if begun else None,
            "finished": day_of(max(ends)) if complete and None not in ends else None,
            "likely": date_for(ahead, pace, span, now) if known and not complete
            else None})
    return out


def timeline_of(areas: list[dict], now: float) -> list[dict]:
    """One bar per area. A planned one starts when the one before it is likely finished."""
    out, free = [], day_of(now)
    for area in areas:
        out.append({"area": area["name"],
                    "start": free if area["state"] == "planned" else area["started"],
                    "finish": area["finished"] or area["likely"], "state": area["state"]})
        free = area["likely"] or free
    return out


def asked(decision: dict) -> str | None:
    """Who an open decision waits for: you, unless it names its owner. That
    can still be the reader, whose name nobody tells the home app: the page shows the name."""
    if not decision["open"]:
        return None
    owner = (decision["owner"] or "").casefold().strip(" .,:;?!-")
    return "you" if owner in NO_OWNER or owner in OWNER_WORDS else "other"


def waits_of(rows: list[dict], decisions: list[dict], approvals: list, by_hours: bool) -> dict:
    """What waits for whom: you (open decisions, approvals, tasks marked so), the agent
    (tasks in progress) and others (tasks and decisions that wait for somebody they name).
    "named" counts those decisions."""
    def item(who, kind, title, since, detail=None, held=(), **more) -> dict:
        return {"who": who, "kind": kind, "title": title, "detail": detail, "since": since,
                "tasks": len(held),
                "hours": hours(sum(cents(r["hours"]) for r in held)) if by_hours else None,
                "id": None, "area": None, "blocking": False, **more}

    opened = [d for d in decisions if d["open"]]
    held: dict[str, list[dict]] = {d["id"].casefold(): [] for d in opened if d["id"]}
    # With the decision made, the task no longer waits for it.
    made = {d["id"].casefold() for d in decisions if d["id"] and not d["open"]} - set(held)
    you, agent, other = [], [], []
    for row in rows:
        if row["state"] in OVER:
            continue
        wanted = (row["waiting_for"] or "").casefold()
        more = {"id": row["id"], "area": row["area"], "held": (row,)}
        if wanted in held:
            held[wanted].append(row)
        elif wanted and wanted not in made:
            mine = wanted in OWNER_WORDS
            (you if mine else other).append(item(
                "you" if mine else "other", "task", row["name"], row["blocked_since"],
                row["waiting_for"], **more))
        elif row["state"] == "in_progress":
            agent.append(item("agent", "task", row["name"], row["started_at"], row["area"], **more))
    questions = [item(asked(d), "decision", d["text"], d["date"], d["owner"],
                      held.get((d["id"] or "").casefold(), ()), id=d["id"],
                      blocking=d["blocking"]) for d in opened]
    for request in approvals:
        at = approval_time(request.created)
        questions.append(item("you", "approval", request.plain, None if at is None else int(at),
                              request.summary, id=request.id))
    you = [q for q in questions if q["who"] == "you"] + you
    other = [q for q in questions if q["who"] == "other"] + other
    # Each group is cut on its own, so a long one never hides the next.
    return {"items": [*you[:MAX_SHOWN], *agent[:MAX_SHOWN], *other[:MAX_SHOWN]],
            "counts": {"you": len(you), "agent": len(agent), "other": len(other)},
            "named": sum(1 for d in opened if asked(d) == "other")}


def blockers_of(rows: list[dict], now: float) -> dict:
    """The blocked tasks, the longest blocked first and those without a time last."""
    found = [{"title": r["name"], "id": r["id"], "area": r["area"], "reason": r["blocked_reason"],
              "since": r["blocked_since"],
              "days": None if r["blocked_since"] is None
              else max(0, int(now - r["blocked_since"])) // DAY_S,
              "waiting_for": r["waiting_for"], "hours": r["hours"]}
             for r in rows if r["state"] == "blocked"]
    found.sort(key=lambda b: MAX_TIME + 1 if b["since"] is None else b["since"])
    return shown(found)


def chart_of(history: dict | None, rows: list[dict], total: dict | None, now: float
             ) -> dict | None:
    """Done and planned per day. ``total`` is today's live total; without it the chart is the
    recorded one and says until when. Days before the history are filled from the times of the
    finished tasks when all of them have one ("planned" is not known for those days). A day the
    home app did not run repeats the day before."""
    days = {d["day"]: d for d in history["days"] if d["day"] <= day_of(now)} if history else {}
    if total is not None:
        days[day_of(now)] = total
    if not days or not any(d["tasks_total"] for d in days.values()):
        return None
    first, last = min(days), max(days)
    first = max(first, day_after(last, 1 - MAX_DAYS))
    unit = "tasks" if days[last]["hours_total"] is None else "hours"
    points = []
    done = [r for r in rows if r["state"] == "done"]
    if done and all(r["done_at"] is not None for r in done):
        ended: dict[str, int] = {}
        for r in done:
            day = day_of(r["done_at"])
            ended[day] = ended.get(day, 0) + (cents(r["hours"]) if unit == "hours" else 100)
        day = max(min(ended), day_after(last, 1 - MAX_DAYS))
        sofar = sum(n for when, n in ended.items() if when < day)
        while day < first:
            sofar += ended.get(day, 0)
            points.append({"day": day, "done": hours(sofar), "planned": None})
            day = day_after(day, 1)
    day, known = first, days[max(d for d in days if d <= first)]
    while day <= last:
        known = days.get(day, known)
        # None on a day whose tasks did not all have an estimate, in a chart of hours.
        points.append({"day": day, "done": known[f"{unit}_done"],
                       "planned": known[f"{unit}_total"]})
        day = day_after(day, 1)
    return {"unit": unit, "days": points,
            "since": min((d["day"] for d in history["days"] if d["day"] <= last), default=None)
            if history else None,
            "recorded_until": None if total is not None else
            min(int(now), history.get("seen_at", history["recorded_at"]))}


def partial_of(progress: dict) -> dict | None:
    """What the page must say first when tasks are missing from the summary."""
    if not progress["partial"]:
        return None
    listed, total = len(progress["tasks"]), progress["tasks_total"]
    if total > listed:
        return {"listed": listed, "total": total,
                "text": f"Only {listed:,} of {plural(total, 'task')} could be read. The numbers "
                        "here cover those tasks only."}
    return {"listed": listed, "total": None,
            "text": "Some tasks could not be read or told apart. The numbers here cover the "
                    f"{plural(listed, 'task')} listed."}


def live_of(run: dict, rows: list[dict], total: dict, history: dict | None, approvals: list,
            audit_log: str, now: float) -> dict:
    progress = run["progress"]
    partial = partial_of(progress)
    by_hours = total["hours_total"] is not None
    per_day = finished_per_day(rows, now)
    span = days_of_work(rows, now)
    # What the conductor says about the end counts more than a phase it left open. A waiting gate
    # counts more than "finished", which the first completed step of phase 7 already gives.
    ended = progress["ended"]
    phase = None if ended else open_phase(progress["phases"])
    # Without phases a recorded end is all there is, so it stands.
    over = ended == "stopped" or ended and not progress["phases"]
    gates = 0 if over else waiting_gates(run)
    planned = plan_open(run)
    if over or ended and planned == "no_end":
        planned = None  # but an end with planned phases still ahead is not the end of the plan
    goes_on = phase is not None or gates > 0 or planned is not None or ended == "stopped"
    end = forecast(total, per_day, span, partial is not None, now, goes_on,
                   ended == "stopped")
    # No share of a whole that is not known, or that the run never reached.
    no_share = partial is not None or end["state"] in ("goes_on", "stopped")
    areas = areas_of(rows, by_hours, end["state"] == "known", sum(h for h, _ in per_day), span,
                     partial is not None, now)

    def week(days: list[tuple[int, int]]) -> dict:
        return {"hours": hours(sum(h for h, _ in days)) if by_hours else None,
                "tasks": sum(n for _, n in days)}

    complete = total["tasks_done"] == total["tasks_total"]
    by_tasks = percent(total["tasks_done"], total["tasks_total"], complete)
    by_basis = percent(cents(total["hours_done"]), cents(total["hours_total"]), complete) \
        if by_hours else by_tasks
    times = [run["updated_at"], (progress["plan"] or run)["updated_at"]]
    changed = max([t for t in times if t <= now + CLOCKS_S], default=None)
    changed = max(0, int(now if changed is None else changed))
    events = [*(e for e in (history["events"] if history else []) if e["at"] <= now),
              *approval_events(audit_log)]
    events.sort(key=lambda e: e["at"])
    return {
        "last_change": {"at": changed, "days": max(0, int(now - changed)) // DAY_S,
                        "text": f"Last change {age(now - changed)}" if min(times) <= now + CLOCKS_S else
                        "The project's files are dated in the future"},
        "partial": partial,
        "unread": progress["unread"],
        "problems": list(dict.fromkeys([*run["problems"], *progress["problems"]])),
        "basis": None if by_tasks is None else "hours" if by_hours else "tasks",
        # A share of the tasks that were read, or listed so far, is not one of the project.
        "complete": {"percent": None if no_share else by_basis,
                     "percent_by_tasks": None if no_share else by_tasks, **total,
                     "partial": partial is not None},
        "estimated": any(r["hours"] is not None for r in rows if r["state"] != "skipped"),
        "forecast": end,
        "open_phase": phase,
        "gates_ahead": gates,
        "plan_open": planned,
        "ended": ended,
        "goes_on": goes_on,
        "recent": {"last_7_days": week(per_day[WEEK:]), "7_days_before": week(per_day[:WEEK]),
                   "undated": sum(r["state"] == "done" and r["done_at"] is None for r in rows)},
        "areas": areas,
        "task_states": task_counts(rows),
        "waits": waits_of(rows, progress["decisions"], approvals, by_hours),
        "blockers": blockers_of(rows, now),
        "timeline": timeline_of(areas, now) if end["state"] in ("known", "finished", "goes_on")
        or end["state"] == "stopped" and complete and rows and not partial else None,
        "phases": progress["phases"],
        "decisions": shown([{**d, "who": asked(d)} for d in progress["decisions"]],
                           progress["decisions_total"]),
        "events": shown(events[::-1]),
        "releases": shown(progress["releases"], progress["releases_total"])}


def status_page(band: dict, history: dict | None, approvals: list, audit_log: str,
                now: float) -> dict:
    """Everything the page shows, from what the app already holds: ``band`` is
    project.band_view's answer, ``history`` ProjectHistory.view's (or None), ``approvals``
    Approvals.pending's and ``audit_log`` approval_log's.

    "live" holds every section that needs a current summary, and is None whenever there is
    none to show ("stale", "down", "checking", "empty", or an exporter of another version):
    old data cannot be shown as live by mistake. "chart" stays then, with recorded_until."""
    run = band.get("run")
    if run is not None and history is not None and history["folder"] != run["folder"]:
        history = None
    out = {"state": band["state"], "word": band["word"], "line": band.get("line"),
           "fix": band.get("fix"), "last_good": band.get("last_good"), "title": band.get("title"),
           "approvals_waiting": len(approvals), "live": None, "chart": None}
    if out["state"] in ("empty", "checking"):
        return out
    old = None if history is None else chart_of(history, history["tasks"], None, now)
    if run is None:
        return {**out, "title": history["title"] if history else None, "chart": old}
    if run.get("progress") is None:
        return {**out, "line": VERSIONS_LINE, "fix": VERSIONS_FIX, "chart": old}
    rows, _ = with_times(run["progress"]["tasks"], history, now)
    total = totals(rows)
    # A partial summary's total is not a day's total: the chart stays the recorded one.
    return {**out, "live": live_of(run, rows, total, history, approvals, audit_log, now),
            "chart": old if run["progress"]["partial"] else chart_of(history, rows, total, now)}
