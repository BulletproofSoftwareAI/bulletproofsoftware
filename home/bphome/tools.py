"""The dashboard's tools: the menu, the tabs inside a tool, and the overview's one row for each.

The overview answers one question for each tool: is it well, and does it wait on you? A row is
the tool's name, its one-line job, a light, one key figure and a link. Every row is made from
what the pages themselves show (the collector's caches and the approvals that wait); a figure
that is not known is never drawn, the state's word stands in its place. Labels, jobs and units
are this file's; a word or a figure from a source is untrusted text, escaped by the template.
"""

from __future__ import annotations

from typing import NamedTuple


class Page(NamedTuple):
    """One address of a tool: its tab, and the line under its heading (the tool's job when
    None)."""

    path: str
    label: str
    line: str | None = None


class Tool(NamedTuple):
    """One entry of the menu. The first page is where the menu and the overview lead."""

    label: str
    job: str
    pages: tuple[Page, ...]

    @property
    def path(self) -> str:
        return self.pages[0].path


OVERVIEW = Tool("Overview", "Open a tool to see its page, one at a time.",
                (Page("/", "Overview"),))
TOOLS = (
    Tool("Conductor", "Runs each project phase by phase; in larger tasks, more of the "
                      "checks can stop it.", (
        Page("/project", "Project", "The current run: its milestones, tasks and gates, and what "
                                    "it waits for."),
        Page("/prd", "PRD", "What a project must do: written, compared and approved here."),
        Page("/design", "Design", "How a project will do it: text and images, checked against "
                                  "its PRD."))),
    Tool("Memory", "What your agents remember, by tier and by project.",
         (Page("/memory", "Memory"),)),
    Tool("Documentation", "Every project's documents in one place, readable and exportable as "
                          "PDF.", (Page("/docs", "Documentation"),)),
    Tool("Approvals", "The actions an agent may not take alone, waiting for your answer.",
         (Page("/approvals", "Approvals"),
          Page("/gates", "Gate records", "Which gate allowed or refused what, when and why."))),
    Tool("Compliance", "Controls, the evidence behind them, and the gates waiting on people.",
         (Page("/compliance", "Compliance"),)),
    Tool("Agent authorization", "Every decision an agent asks for, who has to approve it, and "
                                "the signed ledger behind it.",
         (Page("/authorization", "Agent authorization"),)),
    Tool("AgentXDR", "Watches what agent sessions do, for risky behavior.",
         (Page("/agentxdr", "AgentXDR"),)),
    Tool("Code hardener", "Findings across every project, with a quality score.",
         (Page("/codehardener", "Code hardener"),)),
    Tool("Economics", "The tokens used, and what they would have cost.",
         (Page("/economics", "Economics", "The tokens used and their API-equivalent value. An "
                                          "estimate, not a bill."),)),
    Tool("Context Guard", "How full each session's context is, and what was saved before it was "
                          "compacted.", (Page("/context", "Context Guard"),)),
)
STACK = Tool("Stack", "Services, a terminal with Claude Code, and one activity feed.", (
    Page("/system", "Services", "Every service the tools run on, from a live check every few "
                                "seconds."),
    Page("/terminal", "Terminal", "Claude Code in the workspace, in this browser."),
    Page("/activity", "Activity", "What the parts of BPS.ai did, newest first.")))
# The menu's three groups, with a rule between them.
MENU = ((OVERVIEW,), TOOLS, (STACK,))
# Every page as (path, title), in the menu's order.
NAV: tuple[tuple[str, str], ...] = tuple(
    (page.path, page.label) for group in MENU for tool in group for page in tool.pages)
# The pages that need the whole width: a component's own pages, the terminal, the editors.
WIDE = frozenset({"/memory", "/docs", "/compliance", "/terminal", "/prd", "/design"})


def tool_at(path: str) -> Tool | None:
    """The tool a page belongs to."""
    return next((tool for group in MENU for tool in group
                 if any(page.path == path for page in tool.pages)), None)


def line_at(path: str) -> str:
    """The line under a page's heading."""
    tool = tool_at(path)
    if tool is None:
        return ""
    return next(page.line for page in tool.pages if page.path == path) or tool.job


# What a row's light says; the legend and the words read to a screen reader are the same.
LEDS = {"ok": "Running, nothing needs you", "hold": "Waiting on you", "bad": "Needs a fix",
        "off": "Not installed, or nothing to show yet"}
# The state of a service's light (or a panel's dot) as a row's light. Degraded has a fix line
# on the tool's page, as down has.
LIGHT_LEDS = {"green": "ok", "amber": "bad", "red": "bad", "stale": "bad"}


def _row(path: str, led: str, value: str, unit: str = "") -> dict:
    """``unit`` is what ``value`` counts; without it the value is a word, drawn as one."""
    tool = tool_at(path)
    return {"path": path, "label": tool.label, "job": tool.job, "led": led, "says": LEDS[led],
            "value": value, "unit": unit}


def _figure(path: str, led: str, value: str, unit: str) -> dict:
    """A row for a source's own figure, which may be words ("not assessed") instead."""
    if any(ch.isdigit() for ch in value):
        return _row(path, led, value, unit)
    return _row(path, led, value[:1].upper() + value[1:])


def _conductor(band: dict) -> dict:
    """The current run: paused at its token cap or with an open decision, it waits on the
    owner; with a failed gate it needs a fix."""
    if band["state"] != "run":
        return _row("/project", {"down": "bad", "stale": "bad"}.get(band["state"], "off"),
                    band["word"])
    if band["paused"]:
        return _row("/project", "hold", band["word"])
    led = ("bad" if any(gate["kind"] == "fail" for gate in band["gates"]) else
           "hold" if band["decisions"] else "ok")
    steps = band["milestones"]
    if not steps:
        return _row("/project", led, band["word"])
    # The band's own reading of each step; the plan may hold more than the band shows.
    if band["milestones_more"] or any(m["state"] == "unknown" for m in steps):
        return _row("/project", led, str(len(steps) + band["milestones_more"]),
                    "milestones planned")
    done = sum(1 for m in steps if m["state"] == "done")
    return _row("/project", led, f"{done} of {len(steps)}", "milestones done")


def _memory(mem: dict | None, total: int | None, unread: str, light: dict) -> dict:
    """The dashboard's figures and the light of the memory service itself: the dashboard runs in
    its own container and still answers while that service is down."""
    if mem is None:
        return _row("/memory", "off", unread)
    service = LIGHT_LEDS.get(light["state"], "off")
    if mem["state"] == "live" and light["state"] in ("green", "amber"):
        if total is None:
            return _row("/memory", service, mem["word"] if service == "ok" else light["word"])
        return _row("/memory", service, f"{total:,}", "memory" if total == 1 else "memories")
    led = {"down": "bad", "stale": "bad"}.get(mem["state"], "off")
    if mem["state"] == "live" or (led == "off" and service == "bad"):
        return _row("/memory", service, light["word"])
    return _row("/memory", led, mem["word"])


def _service(path: str, light: dict) -> dict:
    return _row(path, LIGHT_LEDS.get(light["state"], "off"), light["word"])


def _compliance(light: dict, fig: dict | None) -> dict:
    """The figures while the service is well and sent them; its light otherwise."""
    if fig is None or fig["state"] != "live" or light["state"] != "green":
        return _service("/compliance", light)
    if fig["wrong"]:
        return _row("/compliance", "bad", "Ledger problem")
    if fig["gates"]:
        return _row("/compliance", "hold", fig["gates_said"],
                    "gate waiting on you" if fig["gates"] == 1 else "gates waiting on you")
    return _figure("/compliance", "ok", fig["have"], "controls with evidence")


def _agentxdr(ax: dict, alerts: dict | None = None) -> dict:
    led = LIGHT_LEDS.get(ax["dot"], "off")
    # Alerts nobody has reviewed come before its own checks, unless those need a fix.
    if led == "ok" and alerts is not None and alerts["state"] == "live" and alerts["count"]:
        return _row("/agentxdr", "hold", alerts["waiting_said"],
                    "alert to review" if alerts["waiting_said"] == "1" else "alerts to review")
    if ax["state"] != "live" or not ax["checks"]:
        return _row("/agentxdr", led, ax["word"])
    # A check that is switched off is not counted: it is no fault.
    counted = [check for check in ax["checks"] if check["word"] != "none"]
    good = sum(1 for check in counted if check["word"] == "green")
    return _row("/agentxdr", led, f"{good} of {len(counted)}", "checks healthy")


def _codehardener(ch: dict) -> dict:
    if ch["state"] == "live":
        return _figure("/codehardener", "ok", str(ch["score"]), "quality score")
    return _row("/codehardener", LIGHT_LEDS.get(ch["dot"], "off"), ch["word"])


def _economics(cost: dict) -> dict:
    """``broken``: the light of a service that new token use passes through is not well."""
    if cost["state"] == "live":
        return _figure("/economics", "bad" if cost.get("broken") else "ok",
                       str(cost["tiles"][0][1]), "API-equivalent value")
    led = "bad" if cost.get("broken") or cost["state"] in ("down", "stale") else "off"
    return _row("/economics", led, cost["word"])


def _context(context: dict) -> dict:
    """How far the newest session is from its compaction; a session that is not at work now has no figure."""
    if context["state"] != "live":
        return _row("/context", {"down": "bad", "stale": "bad"}.get(context["state"], "off"),
                    context["word"])
    if not context["active"]:
        return _row("/context", "ok", "No session at work")
    left = context["left"]
    return (_row("/context", "ok", "Not measured") if left is None else
            _row("/context", "ok", f"{left}%", "to compaction"))


def approvals_row(waiting: int) -> dict:
    return _row("/approvals", "hold" if waiting else "ok", str(waiting), "waiting on you")


def overview_rows(*, band: dict, mem: dict | None, memories: int | None, unread: str,
                  lights: dict[str, dict], ax: dict, ch: dict, cost: dict,
                  waiting: int, context: dict, compliance: dict | None = None,
                  alerts: dict | None = None) -> list[dict]:
    """One row for each tool, in the menu's order."""
    rows = {row["path"]: row for row in (
        _conductor(band), _memory(mem, memories, unread, lights["memory"]),
        _service("/docs", lights["docs-portal"]), approvals_row(waiting),
        _compliance(lights["compliance"], compliance),
        _service("/authorization", lights["authz-broker"]), _agentxdr(ax, alerts),
        _codehardener(ch),
        _economics(cost), _context(context))}
    return [rows[tool.path] for tool in TOOLS]


def stack_row(healthy: int, total: int, overall: str) -> dict:
    return _row("/system", LIGHT_LEDS.get(overall, "off"), f"{healthy} of {total}",
                "services healthy")
