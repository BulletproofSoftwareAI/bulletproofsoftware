"""The System lights: one per long-running container (plan Revision 6, call 4; Revision 8, call 6).

Every long-running compose service has a light, and since plan Revision 8 every service
runs in its own container, so there is no s6 bundle to expand and no light covers another.
The one-shots init, firststart, memory-setup, economics-setup, claude-install and judge-dir
have none
(tests/unit/test_bphome.py states that rule).
markdown-for-agents (G6) is the one service container without a gateway: it runs the
component's own release image, so its light is its own probe of GET /health
(probes.markdown_for_agents_source), green only while it reports the envelope on and no
trusted host (the broker's adapter checks each page's envelope itself).
One light is not a container: first-start, green only when every store step the init
image ships has its marker on the state volume (plan Revision 8, step A), so the stack is
never reported healthy while first start is unfinished.
``source`` names the collector source that fills the light: each service container's light
comes from its own gateway (probes.gateway_source), named after it. ``fix`` is the one line
shown when the light is not green.

One more light is not part of the stack at all (Task 3.5): ollama, the user's own Ollama at
the address setup stored (health.py). ``stack`` is False for it: it has its row on the page
and is left out of /healthz, the stack's own answer, because an Ollama that is down degrades
the stack and does not take it down. That light is green or amber, never red, and its
source always sends its own fix line. codehardener (the owner's ruling, 2026-11-30) is outside
the stack too: Code Hardener is its own compose project, so /healthz does not count its light,
which is red when it is installed and does not answer (codehardener.py). agentxdr (C5.3) is
outside the stack the same way: AgentXDR is its own compose project, which the installer joins
to this stack's `xdr` network while the dashboard is installed; its light is green, amber or
red as AgentXDR's own health document says, and red when it is installed and does not answer
(agentxdr.py).

``tool`` names the Bulletproof tool a light belongs to, as the installer's ``--add`` takes it
(each tool installs on its own, and the user picks which tools to install). A light with a
tool may read "Not installed" (ABSENT, grey): its source found that tool not there, from what
the install set up (BP_TOOLS_NOT_INSTALLED, which compose passes to the home app,
probes.not_installed, which AgentXDR's own source reads too, agentxdr.py; or the key Code
Hardener's pairing writes, codehardener.py), never from a list kept here. A light that is not installed is never red or amber, /healthz does
not count it, ``bp status`` does not fail on it, and NEEDS does not follow it; it shows the
one line that adds the tool (add_line). A light with no tool is the dashboard's own (its
stores, its front door, its terminal) and is always there: a source that says one of those
is not installed is turned red (app.view).

``NEEDS`` says which lights need which: while a needed light is amber, a light that is
green on its own check reads amber too, with the needed light's fix line (health.py).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LightSpec:
    name: str
    label: str
    source: str
    fix: str
    stack: bool = True
    tool: str | None = None


LIGHTS: tuple[LightSpec, ...] = (
    LightSpec("first-start", "First start", "first-start",
              "Run docker compose --env-file images.lock up -d, which runs first start "
              "again, and read docker compose logs firststart if it stops"),
    LightSpec("postgres", "Postgres", "postgres",
              "Run docker compose logs postgres to see why, then docker compose up -d postgres"),
    LightSpec("qdrant", "Qdrant", "qdrant",
              "Run docker compose logs qdrant to see why, then docker compose up -d qdrant"),
    LightSpec("valkey", "Valkey", "valkey",
              "Run docker compose logs valkey to see why, then docker compose up -d valkey"),
    LightSpec("event-router", "Event router", "event-router",
              "Run docker compose logs event-router to see why, then docker compose up -d "
              "event-router", tool="event-router"),
    LightSpec("a2a-gateway", "Agent gateway", "a2a-gateway",
              "Run docker compose logs a2a-gateway to see why, then docker compose up -d "
              "a2a-gateway", tool="a2a-gateway"),
    # The AAB release (2026-12-09): the gateway's policy decision point. Its line is its own
    # authenticated check: the published node id is the one it signs with, the token gate
    # and the pep token's role hold, and the decision ledger verifies.
    # Core, not a tool (C5.2, 2026-12-19): the broker can be picked on its own now, but the stack
    # always runs its own and the gateway blocks on it, so a down broker stays red, never "Not
    # installed".
    LightSpec("authz-broker", "Agent authorization", "authz-broker",
              "Run docker compose logs authz-broker to see why, then docker compose up -d "
              "authz-broker"),
    # G6: a2a-gateway's page-read converter, the component's own release image (no gateway):
    # its own GET /health, green only while it reports status ok, detection and the envelope
    # on and no trusted host (each read's envelope is checked by the broker's adapter). Part
    # of the a2a-gateway tool, as memory's other containers are memory's: it serves that
    # tool's page-read route alone.
    LightSpec("markdown-for-agents", "Page converter", "markdown-for-agents",
              "Run docker compose logs markdown-for-agents to see why, then docker compose up -d "
              "markdown-for-agents", tool="a2a-gateway"),
    # egress: the workspace's one way out (Task 4.10), its own container's gateway.
    LightSpec("egress", "Outbound proxy", "egress",
              "Run docker compose logs egress to see why, then docker compose up -d egress"),
    # project-state: the project-state exporter's own container, from its gateway's verdict
    # (Milestone 4, slice S8; until then the light "Workspace" was the band's own request).
    LightSpec("project-state", "Project state", "project-state",
              "Run docker compose logs project-state to see why, then docker compose up -d "
              "project-state"),
    # Task 2.8: its line carries the security dashboard's figures (sessions, threats,
    # quarantined writes), read by its own authenticated check in its container.
    LightSpec("runtime-security", "Runtime security", "runtime-security",
              "Run docker compose logs runtime-security to see why, then docker compose up -d "
              "runtime-security", tool="runtime-security"),
    LightSpec("metrics-engine", "Metrics engine", "metrics-engine",
              "Run docker compose logs metrics-engine to see why, then docker compose up -d "
              "metrics-engine", tool="metrics-engine"),
    # Task 2.3: bpcd's own check (the ledger readable, the summary gate on, timestamping off)
    # through compliance's own container's gateway.
    LightSpec("compliance", "Compliance", "compliance",
              "Run docker compose logs compliance to see why, then docker compose up -d "
              "compliance", tool="compliance"),
    LightSpec("docs-portal", "Documentation portal", "docs-portal",
              "Run docker compose logs docs-portal to see why, then docker compose up -d "
              "docs-portal", tool="docs-portal"),
    # v1.0.8: the record of measured token use, through its own container's gateway. No tool,
    # as authz-broker: the stack always runs it, also where the tool of its name was left out.
    LightSpec("agent-economics", "Token use records", "agent-economics",
              "Run docker compose logs economics-setup and docker compose logs agent-economics to "
              "see why, then docker compose up -d agent-economics"),
    LightSpec("memory", "Memory", "memory",
              "Run docker compose logs memory-setup and docker compose logs memory to see why, "
              "then docker compose up -d memory", tool="memory"),
    # memory's MCP server for the terminal's Claude Code (F3), its own container's gateway.
    LightSpec("memory-mcp", "Memory for Claude Code", "memory-mcp",
              "Run docker compose logs memory-mcp to see why, then docker compose up -d "
              "memory-mcp", tool="memory"),
    LightSpec("memory-dashboard", "Memory dashboard", "memory-dashboard",
              "Run docker compose logs memory-dashboard to see why, then docker compose up -d "
              "memory-dashboard", tool="memory"),
    # memory's relay to the user's Ollama (Task 2.2, M10), in its own container since the
    # merge of Milestone 3: green on or off (off is the default, no BP_OLLAMA_URL).
    LightSpec("ollama-relay", "Ollama relay", "ollama-relay",
              "Run docker compose logs ollama-relay to see why, then docker compose up -d "
              "ollama-relay", tool="memory"),
    # The home app's own container (Milestone 3, slice S1), from its own gateway's verdict.
    LightSpec("bphome", "Dashboard", "bphome",
              "Run docker compose logs bphome to see why, then docker compose up -d bphome"),
    # Caddy alone since the same slice: GET /healthz/front, which Caddy answers itself.
    LightSpec("front", "Front door", "front",
              "Run docker compose logs front to see why, then docker compose up -d front"),
    # The browser terminal's container (Task 4.4, M4 slice S9), from its gateway's verdict:
    # amber until Claude Code is signed in (the reason says to run /login in the terminal).
    # The check runs as bp, whom the terminal serves, so this light is bp's own report: it
    # can tell the user what is wrong, and it is no control (docs/trust.md).
    LightSpec("workspace", "Terminal", "workspace",
              "Run docker compose logs workspace to see why, then docker compose up -d "
              "workspace"),
    # The user's Ollama (Task 3.5), outside the stack. Its source sends the fix line of each
    # state; this one stands for a result that has gone stale or missing.
    LightSpec("ollama", "Ollama", "ollama",
              "Run docker compose logs bphome to see why the check of your Ollama's address "
              "did not run", stack=False),
    # Code Hardener (the owner's ruling, 2026-11-30), its own stack beside this one. Its source
    # sends the fix line of each state; this one stands for a result gone stale or missing.
    LightSpec("codehardener", "Code hardener", "codehardener",
              "Run docker compose logs bphome to see why the check of Code hardener did not "
              "run", stack=False, tool="codehardener"),
    # AgentXDR (C5.3), its own stack beside this one, joined to it by the installer. Its
    # source sends the fix line of each state; this one stands for a result gone stale or
    # missing.
    LightSpec("agentxdr", "AgentXDR", "agentxdr",
              "Run docker compose logs bphome to see why the check of AgentXDR did not run",
              stack=False, tool="agentxdr"),
)

BY_NAME = {spec.name: spec for spec in LIGHTS}

# A light's fix line for one known reason of its own check, where the light's ``fix`` (read
# the logs, start it again) would send the user the wrong way: (light, the reason's end, the
# fix). The Terminal is amber until Claude Code is signed in, which no restart changes; the
# workspace check's sentence is NOT_SIGNED_IN in images/workspace/.../data/check.
REASON_FIXES: tuple[tuple[str, str, str], ...] = (
    ("workspace", "Claude Code is not signed in: open the terminal and run /login",
     "Open Terminal, run claude, then /login, and sign in with your own Claude subscription"),
)


def reason_fix(light: str, reason: str) -> str | None:
    """The fix line REASON_FIXES names for ``light`` when ``reason`` ends with its sentence."""
    for name, ending, fix in REASON_FIXES:
        if name == light and reason.endswith(ending):
            return fix
    return None

# Light -> the lights its service needs. The rows are the components that need a model
# from the user's Ollama (models.REQUIRED_MODELS; tests/unit/test_bphome_health.py pins the
# two equal): memory alone since validation-gate's judge became the user's choice, with
# `claude -p` when there is none (Marc's ruling, 2026-11-20). A row whose service is not in
# the stack yet has no light and does nothing until that service brings its light, under the
# same name.
NEEDS: dict[str, tuple[str, ...]] = {
    "memory": ("ollama",),
}

# A tool's light when its source found the tool not there: grey.
ABSENT = "absent"
# The installer's command that adds one tool to an install.
INSTALLER = "bulletproof-install.sh"

# Every state has its word: colour is never the only signal (plan Revision 6, call 22).
WORDS = {"green": "Healthy", "amber": "Degraded", "red": "Down", "checking": "Checking",
         "stale": "Stale", ABSENT: "Not installed"}


# The line's words before the command, which the pages set as code.
ADD_LEAD = f"{WORDS[ABSENT]} \u2014 add it with"


def add_command(tool: str) -> str:
    """The one command that adds ``tool``."""
    return f"{INSTALLER} --add {tool}"


def add_line(tool: str) -> str:
    """The line a light or a panel shows for a tool that is not installed."""
    return f"{ADD_LEAD} {add_command(tool)}"


def add_view(tool: str) -> dict:
    """The add line as the templates set it: the lead, then the command as code."""
    return {"lead": ADD_LEAD, "command": add_command(tool), "line": add_line(tool)}


def absent_view(tool: str) -> dict:
    """What a panel shows for a tool that is not installed: the word, the grey dot and the
    add line (add_view)."""
    return {"state": ABSENT, "word": WORDS[ABSENT], "dot": ABSENT, "add": add_view(tool)}
