"""How the project status page shows its data (templates/project.html): the filters, the words
for dates and amounts, and the geometry of the charts. Pure functions over
projectstatus.status_page()'s answer; they add no facts.

The charts are inline SVG drawn by the template. The content security policy allows no style
attribute, and the server does not know the width of the screen, so every horizontal position is
a percentage of the chart (0 to 100) and every vertical one is in pixels: text keeps its size at
any width. The lines, which SVG cannot draw in percentages, are paths in a box of 1000 by
PLOT_H that is stretched to the chart.

The only text of the workspace in a chart is an area's name and a release's version, which the
template writes as text. All times are UTC, as in projectstatus.
"""

from __future__ import annotations

import datetime
import math
from collections.abc import Mapping

from .projectstatus import CLOCKS_S, DAY_S, day_of, plural

PLOT_H = 220
MAX_MARKS = 130  # days that can be pointed at; the table has every day
MAX_AHEAD_DAYS = 60  # drawn ahead, or as many days as the chart goes back if that is more
MAX_BACK_DAYS = 400
DAY_STEPS = (1, 2, 7, 14, 28, 56, 91, 182, 365, 730, 1825)
MAX_DIAMONDS = 12
UNKNOWN = "Not known"
MAX_LINE = 70  # characters that fit in two lines on a phone; a longer text can be opened
MAX_DECIDED = 5  # the decided ones that are listed before "Show more"
MAX_LISTED = 5  # what waits and what is blocked, before "Show more"
MAX_PILL = 24  # characters of a name beside a title; the line below has all of it
INCOMPLETE = "Listed tasks only, may be incomplete"

# The filters: for each list its choices, the first one the default. A choice is a link, so a
# filter works without a script.
FILTERS = {"waits": (("all", "All"), ("you", "You"), ("agent", "Agents"), ("other", "Named")),
           "decisions": (("all", "All"), ("open", "Open"), ("decided", "Decided")),
           "events": (("all", "All"), ("tasks", "Tasks"), ("rest", "Other"))}
TASK_EVENTS = ("done", "started", "blocked", "failed", "skipped", "reopened", "unblocked", "plan")
STATES = (("done", "Done"), ("in_progress", "In progress"), ("blocked", "Blocked"),
          ("failed", "Failed"), ("todo", "To do"))


# --- words -------------------------------------------------------------------------------


def number(value: int | float) -> str:
    return f"{value:,}" if isinstance(value, int) else f"{value:,.2f}".rstrip("0").rstrip(".")


def amount(value: int | float, word: str) -> str:
    return f"{number(value)} {word}{'' if value == 1 else 's'}"


def day_text(day: str, now: float) -> str:
    """12 Mar, with the year when it is not this one."""
    d = datetime.date.fromisoformat(day)
    year = "" if day[:4] == day_of(now)[:4] else f" {d.year}"
    return f"{d.day} {d:%b}{year}"


def clock(at: float) -> str:
    return f"{int(at) % DAY_S // 3600:02d}:{int(at) % 3600 // 60:02d}"


def time_text(at: float | None, now: float) -> str:
    """The time of day for today, else the day; nothing when it is not known."""
    if at is None:
        return ""
    return clock(at) if day_of(at) == day_of(now) else day_text(day_of(at), now)


def past_text(at: float | None, now: float) -> str:
    """time_text of something that has happened: nothing for a time in the future."""
    return "" if at is None or at > now + CLOCKS_S else time_text(at, now)


# --- filters -----------------------------------------------------------------------------


def picked(query: Mapping[str, str]) -> dict[str, str]:
    """The choice for each list; anything but a known one is the default. Only these words,
    never the query's own text, are in the page's links."""
    return {name: next((c for c, _ in choices if c == query.get(name)), choices[0][0])
            for name, choices in FILTERS.items()}


def links(name: str, choice: dict[str, str], counts: dict[str, int] | None) -> list[dict]:
    out = []
    for value, label in FILTERS[name]:
        wanted = {**choice, name: value}
        query = "&".join(f"{k}={v}" for k, v in wanted.items() if v != FILTERS[k][0][0])
        out.append({"label": label if counts is None else f"{label} {number(counts[value])}",
                    "href": f"/project{'?' if query else ''}{query}#{name}",
                    "on": choice[name] == value})
    return out


# --- the scales --------------------------------------------------------------------------


def ordinal(day: str) -> int:
    return datetime.date.fromisoformat(day).toordinal()


def place(day: int, first: int, last: int) -> float:
    """Where a day is, in percent; a day outside the chart is at its edge."""
    return round(100 * (min(max(day, first), last) - first) / max(1, last - first), 2)


def day_ticks(first: int, last: int, now: float) -> list[dict]:
    span = max(1, last - first)
    step = next((s for s in DAY_STEPS if span / s <= 6), -(-span // 6))
    out = []
    for i, day in enumerate(range(first, last + 1, step)):
        d = datetime.date.fromordinal(day)
        x = place(day, first, last)
        out.append({"x": x, "label": f"{d:%b} {d.year}" if step > 31 else day_text(str(d), now),
                    "anchor": "start" if x < 4 else "end" if x > 96 else "middle",
                    "minor": i % 2 == 1})  # left out on a narrow screen
    return out


def value_step(top: float) -> int | float:
    """A round distance between the lines of the value axis."""
    raw = top / 5
    size = 10 ** math.floor(math.log10(raw))
    step = next(n * size for n in (1, 2, 5, 10) if n * size >= raw * 0.999)
    return int(step) if step >= 1 else step


# --- progress and forecast ---------------------------------------------------------------


def lines(points: list[tuple[float, float] | None], stairs: bool) -> str:
    """A path through the points, broken where one is not known. A point between two breaks is
    a short dash, as a path of one point draws nothing."""
    out, pen = [], False
    for i, point in enumerate(points):
        if point is None:
            pen = False
            continue
        x, y = point
        if not pen and (i + 1 == len(points) or points[i + 1] is None):
            out.append(f"M{max(0.0, x * 10 - 15):.1f} {y:.1f}H{min(1000.0, x * 10 + 15):.1f}")
        elif not pen:
            out.append(f"M{x * 10:.1f} {y:.1f}")
        elif stairs:
            out.append(f"H{x * 10:.1f}V{y:.1f}")
        else:
            out.append(f"L{x * 10:.1f} {y:.1f}")
        pen = True
    return "".join(out)


def progress_line(chart: dict, now: float) -> str:
    """The chart of less than two days, as a sentence."""
    day, unit = chart["days"][-1], chart["unit"][:-1]
    said = "What is done is not known" if None in (day["done"], day["planned"]) else \
        f"{number(day['done'])} of {amount(day['planned'], unit)} done"
    since = "Nothing is recorded yet" if chart["since"] is None else \
        f"Recorded since {day_text(chart['since'], now)}"
    more = "" if chart["recorded_until"] else "; the chart starts with the second day"
    return f"{said}. {since}{more}."


def progress_chart(status: dict, now: float) -> dict | None:
    """Done and planned per day, and with a known date the way to it."""
    chart = status["chart"]
    if chart is None:
        return None
    unit = chart["unit"][:-1]
    days = [{**d, "n": ordinal(d["day"])} for d in chart["days"]]
    first, today, now_day = days[0]["n"], days[-1]["n"], days[-1]
    end = status["live"]["forecast"] if status["live"] and chart["recorded_until"] is None else None
    last, ahead = today, None
    if (end and end["state"] == "known" and unit == "hour" and now_day["done"] is not None
            and now_day["planned"] is not None):
        room = today + max(MAX_AHEAD_DAYS, today - first)
        likely, latest = ordinal(end["likely"]), ordinal(end["latest"] or end["likely"])
        if likely <= room:  # further away, the days already worked would be a sliver
            last = max(today + 1, min(room, latest))
            ahead = (likely if end["earliest"] is None else ordinal(end["earliest"]), likely, latest)
    highest = max([v for d in days for v in (d["done"], d["planned"]) if v is not None], default=0)
    step = value_step(highest or 1)
    top = max(highest * 1.15, step)

    def x(day: int) -> float:
        return place(day, first, last)

    def y(value: float) -> float:
        return round(PLOT_H * (1 - value / top), 2)

    def point(day: dict, key: str) -> tuple[float, float] | None:
        return None if day[key] is None else (x(day["n"]), y(day[key]))

    def reading(day: dict) -> str:
        done = "done not known" if day["done"] is None else f"{amount(day['done'], unit)} done"
        planned = "planned not known" if day["planned"] is None else \
            f"{number(day['planned'])} planned"
        return f"{day_text(day['day'], now)}: {done}, {planned}"

    out = {"unit": unit, "ticks": day_ticks(first, last, now), "today": x(today),
           "rows": [{"y": y(i * step),
                      "label": number(i * step) if step >= 1 else f"{i * step:g}"}
                    for i in range(int(top / step + 1e-9) + 1)],
           "done": lines([point(d, "done") for d in days], False),
           "planned": lines([point(d, "planned") for d in days], True),
           "forecast": None, "end": None, "first_day": day_text(days[0]["day"], now),
           "reading": reading(now_day),
           "table": [[day_text(d["day"], now),
                      *(UNKNOWN if d[k] is None else number(d[k]) for k in ("done", "planned"))]
                     for d in reversed(days)]}
    # The days that can be pointed at: each has a strip as wide as the days it stands for.
    chosen = days[::-1][::-(-len(days) // MAX_MARKS)][::-1]
    edges = [0.0, *(round((x(a["n"]) + x(b["n"])) / 2, 2) for a, b in zip(chosen, chosen[1:])),
             round(min(100.0, x(today) + 50 / max(1, last - first)), 2)]
    out["marks"] = [{"x": x(d["n"]), "from": left, "width": round(max(0.0, right - left), 2),
                     "y": None if d["done"] is None else y(d["done"]), "reading": reading(d)}
                    for d, left, right in zip(chosen, edges, edges[1:])]
    if now_day["done"] is not None:
        at, height = x(today), y(now_day["done"])
        goal = None if now_day["planned"] is None else y(now_day["planned"])
        # Clear of the lines: beside the dashed one, or above a planned one that is near.
        near = goal is not None and height - goal < 30
        right = at < (75 if ahead else 65)
        out["end"] = {"x": at, "y": height, "label": f"{amount(now_day['done'], unit)} done",
                      "anchor": "start" if right else "end", "dx": 10 if right else -10,
                      "dy": 18 if ahead and height < PLOT_H - 26 else
                      round(goal - height) - 10 if near else -10}
    if ahead:
        early, likely, latest = ahead
        goal, start = y(now_day["planned"]), y(now_day["done"])
        at = x(likely)
        # A latest date beyond the chart: the fan is cut at the edge, at its true slope.
        low = start + (goal - start) * min(1.0, (last - today) / max(1, latest - today))
        out["forecast"] = {
            "fan": f"M{x(today) * 10:.1f} {start:.1f}L{x(early) * 10:.1f} {goal:.1f}"
                   f"H{x(last) * 10:.1f}V{low:.1f}Z" if end["latest"] else None,
            "line": f"M{x(today) * 10:.1f} {start:.1f}L{at * 10:.1f} {goal:.1f}",
            "goal": f"M{x(today) * 10:.1f} {goal:.1f}H1000",
            "likely": {"x": at, "y": goal, "label": f"Likely {day_text(end['likely'], now)}",
                       "anchor": "end" if at > 85 else "start" if at < 15 else "middle"}}
    return out


# --- the timeline ------------------------------------------------------------------------


def timeline_chart(status: dict, now: float) -> dict | None:
    """One bar per area: worked on, then the forecast; and the releases as diamonds."""
    live = status["live"]
    if live is None or not live["timeline"]:
        return None
    end = live["forecast"]
    today = ordinal(day_of(now))
    known = [ordinal(v) for row in live["timeline"] for v in (row["start"], row["finish"]) if v]
    latest = ordinal(end["latest"]) if end["latest"] else today
    first = max(today - MAX_BACK_DAYS, min([today - 1, *known]))
    last = max([today + 1, latest, *known])

    def bar(start: int, finish: int) -> dict:
        left, right = place(start, first, last), place(finish, first, last)
        left = min(left, 99.2)  # a day's work is still a mark that can be seen
        return {"x": left, "width": round(max(right - left, 0.8), 2)}

    rows, table = [], []
    for row in live["timeline"]:
        state = row["state"]
        start, finish = (None if row[k] is None else ordinal(row[k]) for k in ("start", "finish"))
        worked = ahead = None
        if state == "done" and finish is not None:
            worked = bar(finish if start is None else start, finish)
        elif state == "started":
            worked = None if start is None else bar(min(start, today), today)
            ahead = None if finish is None else bar(today, finish)
        elif state == "planned" and None not in (start, finish):
            ahead = bar(start, finish)
        begin, until = (UNKNOWN if row[k] is None else day_text(row[k], now)
                        for k in ("start", "finish"))
        until += " (forecast)" if state != "done" and finish else ""
        rows.append({"area": row["area"], "worked": worked, "ahead": ahead,
                     "dates": "Dates not known" if start is None and finish is None else
                     f"Until {until}" if start is None else f"From {begin}" if finish is None
                     else f"{begin} to {until}"})
        table.append([row["area"],
                      begin + (" (forecast)" if state == "planned" and start else ""), until])
    diamonds: list[dict] = []
    for release in live["releases"]["items"]:  # the newest first; a name only where it has room
        if (release["released_at"] is None or release["released_at"] > now
                or len(diamonds) == MAX_DIAMONDS):
            continue
        day = ordinal(day_of(release["released_at"]))
        if first <= day <= last:
            x = place(day, first, last)
            diamonds.append({
                "x": x, "name": release["version"][:12] if all(
                    abs(x - d["x"]) >= 14 for d in diamonds if d["name"]) else "",
                "anchor": "end" if x > 90 else "start" if x < 10 else "middle"})
    at = place(today, first, last)
    return {"rows": rows, "table": table, "ahead": any(r["ahead"] for r in rows),
            "ticks": day_ticks(first, last, now),
            "today": {"x": at, "anchor": "start" if at < 10 else "end" if at > 90 else "middle"},
            "latest": None if latest <= today else
            {"x": place(latest, first, last), "label": f"Latest {day_text(end['latest'], now)}"},
            "releases": diamonds,
            "phases": [[" ".join(p[k] for k in ("label", "name") if p[k]) or "No name",
                        *(past_text(p[k], now) or UNKNOWN for k in ("started_at", "completed_at"))]
                       for p in live["phases"]]}


# --- the sections ------------------------------------------------------------------------


def unread_text(live: dict) -> str:
    """Why a summary is partial. Without a count, a doubtful name can be the only reason."""
    return "Some tasks could not be read" + (
        " or told apart" if live["partial"] and live["partial"]["total"] is None else "")


def no_tasks_text(live: dict) -> str:
    skipped = live["task_states"]["skipped"]
    return "The run lists no tasks yet." if not skipped else \
        "The only task of the run is skipped." if skipped == 1 else \
        f"All {plural(skipped, 'task')} of the run are skipped."


def goes_on_text(live: dict) -> str:
    phase, gates = live["open_phase"], live["gates_ahead"]
    more = "Later phases can add tasks."
    if not phase:
        why = f"still has {plural(gates, 'gate')} ahead" if gates else \
            "still has planned phases ahead" if live["plan_open"] == "later_phases" else \
            "has not recorded its end"
        return f"The run {why}. {more}"
    name = phase["label"] or phase["name"]
    return f"The run is still in {f'phase {name}' if name else 'one of its phases'}. {more}"


def finish_of(live: dict, now: float) -> dict:
    """The "Likely finish" tile: a date, or why there is none."""
    end, recent = live["forecast"], live["recent"]
    if end["state"] == "no_estimates" and not live["estimated"]:
        return {"value": "No forecast", "note": "Tasks have no hour estimates."}
    if end["state"] == "known":
        days = end["pace_days"]
        pace = f"at the pace of the last {days} days" if days > 1 else "at the pace of today"
        if end["earliest"] is None:
            return {"value": day_text(end["likely"], now), "note":
                    f"{pace.capitalize()}. An earliest and a latest date need a week of work."}
        early = day_text(end["earliest"], now)
        return {"value": day_text(end["likely"], now), "note":
                f"Between {early} and {day_text(end['latest'], now)}, {pace}" if end["latest"] else
                f"{early} at the earliest, {pace}. The slowest week leaves the latest date open."}
    worked = any(recent[k]["hours"] for k in ("last_7_days", "7_days_before"))
    return {"value": "Finished" if end["state"] == "finished" else UNKNOWN, "note": {
        "finished": "Every task is done.",
        "stopped": "The run failed or was stopped before its end.",
        "goes_on": goes_on_text(live),
        "no_tasks": no_tasks_text(live),
        "partial": f"{unread_text(live)}, so a date would be wrong.",
        "no_estimates": "Needs an hour estimate on every task.",
        "not_enough": "Not enough finished work yet: a forecast needs at least five tasks finished "
                      "on known days of the last 14.",
        "no_hours_left": "The tasks that are left have no hours to count.",
        "no_recent_work": "At the pace of the last 14 days it is more than ten years away."
        if worked else "No finished hours are recorded for the last 14 days."}[end["state"]]}


def glance_of(live: dict, unit: str, now: float) -> dict:
    done, recent, blocked = live["complete"], live["recent"], live["blockers"]
    tasks = f"{number(done['tasks_done'])} of {plural(done['tasks_total'], 'task')}"
    if not done["tasks_total"]:
        note = f"{unread_text(live)}." if done["partial"] else no_tasks_text(live)
    elif unit == "hour":
        note = (f"{number(done['hours_done'])} of {number(done['hours_total'])} estimated hours, "
                f"{tasks}")
    else:
        note = f"{tasks}. Counted by tasks, because some have no hour estimate." \
            if live["estimated"] else tasks
    if (live["goes_on"] or done["partial"]) and done["tasks_total"]:
        note = f"Of the {'tasks listed so far' if live['goes_on'] else 'listed tasks'}: {note}"
    mine = [w for w in live["waits"]["items"] if w["who"] == "you"]
    kinds = [w["kind"] for w in mine]
    opened = {w["id"].casefold() for w in mine if w["kind"] == "decision" and w["id"]}
    by_you = sum(1 for b in blocked["items"] if (b["waiting_for"] or "").casefold() in opened)
    held = round(sum(b["hours"] or 0 for b in blocked["items"]), 2)
    parts = []
    if unit == "hour" and held and blocked["total"] == len(blocked["items"]):
        parts.append(amount(held, "hour"))
    if by_you:
        parts.append(f"{number(by_you)} by your decisions")
    you = [", ".join(plural(kinds.count(k), k) for k in ("decision", "approval", "task")
                     if k in kinds)] if len(mine) == live["waits"]["counts"]["you"] else []
    if "decisions" in live["unread"]:
        you.append("Some decisions could not be read")
    limits = [INCOMPLETE] if live["partial"] else []
    week, before = (recent[k][f"{unit}s"] or 0 for k in ("last_7_days", "7_days_before"))
    return {
        "percent": done["percent"], "note": note, "finish": finish_of(live, now),
        "you": number(live["waits"]["counts"]["you"]),
        "you_note": ". ".join(filter(None, you + limits)),
        "named": named_text(live["waits"]["named"], more=live["waits"]["counts"]["you"] > 0),
        "blocked": plural(live["task_states"]["blocked"], "task"),
        "blocked_note": ". ".join(filter(None, [", ".join(parts), *limits])),
        "by_you": by_you, "recent": amount(week, unit),
        "recent_note": ". ".join([
            f"finished; {number(before)} in the 7 days before",
            *([f"Not counted: {plural(recent['undated'], 'finished task')} without a date"]
              if recent["undated"] else []), *limits])}


def named_text(count: int, more: bool = False) -> str:
    """The open decisions that name their owner, who may be the reader; empty for none."""
    word = "more decision" if more else "decision"
    return "" if not count else \
        f"{plural(count, word)} {'waits' if count == 1 else 'wait'} for a named owner"


def short_name(name: str) -> str:
    return name if len(name) <= MAX_PILL else name[:MAX_PILL - 1].rstrip() + "…"


def wait_text(wait: dict, unit: str) -> str:
    """The line under the title. The template writes it as text."""
    out = []
    if wait["kind"] == "decision":
        named = wait["id"] and wait["id"] != wait["title"]
        out.append(f"Decision {wait['id']}" if named else "Decision")
        if wait["blocking"]:
            out.append("Blocks the run")
        if wait["who"] == "other":
            out.append(f"Waits for {wait['detail']}")
        if wait["tasks"]:
            size = f", {amount(wait['hours'], 'hour')}" if unit == "hour" and wait["hours"] else ""
            out.append(f"Holds up {plural(wait['tasks'], 'task')}{size}")
    elif wait["kind"] == "approval":
        out.append("Approval asked for by an agent")
        # A tool's internal name says nothing here; Approvals has the whole request.
        if wait["detail"] and not wait["detail"].startswith("mcp__"):
            out.append(wait["detail"])
    elif wait["who"] == "agent":
        out.append("In progress")
    else:
        out.append(f"Waits for {wait['detail']}")
    if wait["area"]:
        out.append(f"Area: {wait['area']}")
    return ". ".join(out)


def decision_notes(decision: dict) -> str:
    """The small line of a decision. The template writes it as text."""
    out = [f"{label}: {decision[key]}." for key, label in
           (("status", "Status"), ("owner", "Owner"), ("decided_by", "Decided by"))
           if decision[key]]
    if decision["open"] and decision["blocking"]:
        out.append("Blocks the run.")
    return " ".join(out)


def is_long(*texts: str) -> bool:
    """Whether one of an entry's texts may take more than two lines, so that the entry gets a
    "Show all". The server does not know the width; project.js takes it back where all fits."""
    return any(len(text) > MAX_LINE for text in texts)


def task_bar(states: dict[str, int]) -> list[dict]:
    """The tasks by state as parts of one bar. Skipped tasks are no work and not in it."""
    total, x, out = sum(states[k] for k, _ in STATES), 0.0, []
    for key, label in STATES:
        if states[key]:
            width = 100 * states[key] / total
            out.append({"key": key, "label": label, "count": number(states[key]),
                        "x": round(x, 2), "width": round(width, 2),
                        "middle": round(x + width / 2, 2), "wide": width >= 9})
            x += width
    return out


SEVERITY_WORDS = {"CRITICAL": ("Critical", "fail"), "HIGH": ("High", "fail"),
                  "MEDIUM": ("Medium", "other"), "LOW": ("Low", "low"), "INFO": ("Info", "low"),
                  None: ("Severity not recorded", "fail")}


def pause_view(run: dict, now: float) -> dict | None:
    """The run's pause at its token cap, with the command that goes on."""
    if (pause := run.get("pause")) is None:
        return None
    since = pause["since"]
    return {"since": f"{day_text(day_of(since), now)}, {clock(since)} UTC"
            if since and since <= now else None,
            "text": pause["text"], "resume": pause["resume"], "folder": run["folder"]}


def must_fix_view(run: dict) -> dict | None:
    """The open findings that block the release; None when there is none or none is known."""
    found = run.get("must_fix")
    if not found or not found["total"]:
        return None
    rows = []
    for f in found["items"]:
        word, kind = SEVERITY_WORDS[f["severity"]]
        where = [f["gate"].replace("_", " ")] if f["gate"] else []
        where += [f"phase {f['phase']}"] if f["phase"] else []
        rows.append({"title": f["title"] or f["id"] or "A finding without a name",
                     "id": f["id"] if f["title"] else None, "severity": word, "kind": kind,
                     "where": ", ".join(where)})
    one = found["total"] == 1
    return {"stopped": found["stopped"], "items": rows, "more": found["total"] - len(rows),
            "title": f"{plural(found['total'], 'finding')} stopped the run" if found["stopped"]
            else f"{plural(found['total'], 'must-fix finding')} {'blocks' if one else 'block'} "
                 "the release"}


def page_view(status: dict, band: dict, choice: dict[str, str], now: float) -> dict:
    """Everything templates/project.html draws below the band. "live" is None whenever the
    data's is; the decisions come from the band when an older exporter sends no details."""
    live, waiting = status["live"], status["approvals_waiting"]
    known = status["chart"]
    chart = progress_chart(status, now) if known and len(known["days"]) > 1 else None
    until = known["recorded_until"] if known else None
    run = band.get("run") or {}
    out = {"live": None, "chart": chart,
           "pause": pause_view(run, now), "must_fix": must_fix_view(run),
           "progress": progress_line(known, now) if known and not chart else None,
           "timeline": None, "plot_h": PLOT_H,
           "recorded_until": None if until is None else
           f"{day_text(day_of(until), now)}, {clock(until)}",
           "approvals": f"{plural(waiting, 'approval')} {'waits' if waiting == 1 else 'wait'} "
                        "for you" if waiting else "none waits for you",
           "unread": live["unread"] if live else [], "decisions": None, "decision_links": None,
           "decided_more": [], "decisions_more": 0, "listed": MAX_LISTED}
    found = live["decisions"]["items"] if live else []
    if found:
        out["decisions_more"] = live["decisions"]["total"] - len(found)
    elif band.get("decisions"):  # an exporter of another version
        # It sends its open_decisions whatever their status, so nobody is said to wait.
        found = [{**d, "open": True, "who": "listed", "date": None, "choice": None,
                  "decided_by": None} for d in band["decisions"]]
        out["decisions_more"] = band["decisions_more"]
    if found:
        wanted = {"all": (True, False), "open": (True,), "decided": (False,)}[choice["decisions"]]
        rows = [{**d, "when": past_text(d["date"], now),
                 "waits_for": short_name(d["owner"] or ""),
                 "notes": (notes := decision_notes(d)),
                 "long": is_long(d["text"], f"Choice: {d['choice'] or ''}", notes)}
                for d in found if d["open"] in wanted]
        opened, taken = ([d for d in rows if d["open"] is state] for state in (True, False))
        out["decisions"] = opened + taken[:MAX_DECIDED]
        out["decided_more"] = taken[MAX_DECIDED:]
        if len({d["open"] for d in found}) == 2 or choice["decisions"] != "all":
            out["decision_links"] = links("decisions", choice, None)
    if live is None:
        return out
    unit = "hour" if live["basis"] == "hours" else "task"
    counts = live["waits"]["counts"]
    counts = {"all": sum(counts.values()), **counts}
    waits = [w for w in live["waits"]["items"] if choice["waits"] in ("all", w["who"])]
    events = [e for e in live["events"]["items"] if choice["events"] == "all"
              or (e["kind"] in TASK_EVENTS) == (choice["events"] == "tasks")]
    in_band = (band.get("run") or {}).get("problems") or []
    named = named_text(live["waits"]["named"])
    out["live"] = {
        "partial": live["partial"]["text"] if live["partial"] else None,
        "partial_title": "Not everything could be read" + (
            " or told apart" if live["partial"] and live["partial"]["total"] is None else ""),
        "problems": [p for p in live["problems"] if p not in in_band],
        "changed": live["last_change"]["text"], "read_at": clock(now), "unit": unit,
        "goes_on": live["goes_on"],
        "glance": glance_of(live, unit, now), "dated": live["forecast"]["state"] == "known",
        "waits": [{**w, "when": past_text(w["since"], now), "text": (line := wait_text(w, unit)),
                   "long": is_long(w["title"], f"Agents {line}")} for w in waits],
        "waits_more": counts[choice["waits"]] - len(waits),
        "waits_empty": {"all": "Nothing waits.", "you": "Nothing waits for you." if not named else
                        f"Nothing is marked as waiting for you. {named}.",
                        "agent": "Nothing waits for an agent.",
                        "other": "Nothing waits for anybody by name."}[choice["waits"]],
        "wait_links": links("waits", choice, counts),
        "blockers": [{**b, "when": past_text(b["since"], now), "size":
                      amount(b["hours"], "hour") if unit == "hour" and b["hours"] else ""}
                     for b in live["blockers"]["items"]],
        "blockers_total": live["blockers"]["total"],
        "areas": [{**a, "tasks": f"{number(a['tasks_done'])} of {number(a['tasks_total'])}",
                   "hours": f"{number(a['hours_done'])} of {number(a['hours_total'])}"
                   if unit == "hour" else None} for a in live["areas"]],
        "states": task_bar(live["task_states"]), "skipped": live["task_states"]["skipped"],
        "tasks": plural(live["complete"]["tasks_total"],
                        "listed task" if live["partial"] else "task"),
        "events": [{**e, "when": time_text(e["at"], now)} for e in events],
        "events_more": live["events"]["total"] - len(live["events"]["items"]),
        "event_links": links("events", choice, None),
        "releases": [{**r, "when": time_text(r["released_at"], now),
                      "out": r["released_at"] is not None and r["released_at"] <= now}
                     for r in live["releases"]["items"]],
        "releases_more": live["releases"]["total"] - len(live["releases"]["items"])}
    out["timeline"] = timeline_chart(status, now)
    return out
