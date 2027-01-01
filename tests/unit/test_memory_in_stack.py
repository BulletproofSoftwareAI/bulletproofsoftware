"""Task 2.2: memory's release and its three containers' footprint in the stack.

These are the standing checks of tests/unit/test_memory_waits_for_release.py, which pinned
the task while it waited for memory's release and is retired now that M1 to M14 are built
(docs/plan.md, Task 2.2). Its to-do list (the plan's pending pieces) went with it; what stays
true after the wiring stays checked here:
1. components.lock pins memory v4.0.0, a release carrying feat/stack-integration, so a bump
   fails here and sends the builder back to what the containers read from that release;
2. the three containers are in compose and nothing else of memory is: the rows in the
   secret tables, no Caddy route, one light each for the two long-running containers;
3. the measurements table says they are built and waits for the conductor's stack run;
4. the README says memory ships with no scheduled maintenance (Revision 9).
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_compose_config import base, read_table, services  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
MEASUREMENTS = REPO_ROOT / "docs" / "measurements.md"

# M1 (2026-11-17) locked v1.1.20 (ab84968), the release of feat/stack-integration. Task 3.4
# (2026-11-20) moved the lock to v1.1.22, which keeps it and adds the dashboard's
# trusted-header sign-in (off in the stack); 2026-11-23 to v1.1.23, its Code Hardener fixes
# (the dashboard's requirements.txt and every launcher setting unchanged). Its tag's peeled
# commit; 2026-11-23 again to v1.1.24 (W12: the dashboard inside the frame) and v1.1.25 (its
# nulls for numbers it could not read), read with
# `git ls-remote --tags .../bulletproof-memory.git 'v1.1.27*'` (refs/tags/v1.1.27^{}),
# 2026-11-24 v1.1.27 (W24: the light dashboard, unused services hidden); 2026-11-28 v1.1.28
# (A2A_GATEWAY_URL's default 8420 -> 8100; the stack sets neither it nor A2A_GATEWAY_API_KEY,
# and the dashboard's requirements.txt and the server's package-lock.json dependencies are
# v1.1.27's); 2026-12-01 v1.1.29 (for v1.0.3: the dashboard's fastapi 0.165.0, pyyaml 6.0.4
# and python-multipart 0.0.34, the server's neo4j-driver 6.3.2 and dev fast-check 4.11.0; the
# staged source, db/ and every launcher setting unchanged); 2026-12-07 v1.1.30 (for v1.0.3:
# the server's cross-spawn 7.1.1, under the owner's 2026-12-07 cooldown exception; of the
# staged files only the server's package.json and package-lock.json changed); 2026-12-09
# v1.1.31 (for v1.0.4: the server's optional AAB signer, src/aab-principal.ts, off unless
# AAB_AGENT_KEY_FILE is set, which the stack does not set; no dependency changed); 2026-12-23 v3.1.0 (for v1.0.7: from release/1.1.x to
# memory's main; the dashboard's fastapi 0.166.0, uvicorn 0.56.0 and httpx 0.29.0);
# 2026-12-25 v3.1.1 (for v1.0.8: fixes in the server and the dashboard; no launcher setting is new);
# 2026-12-26 v3.3.1 (for v1.0.8: BPM_AUDIT_KEY for the three launchers that write the audit log; team
# memory's settings stay unset; no dependency changed); 2026-12-26 v3.4.0 (for v1.0.8: tasks for
# other agents over the HTTP bridge, off unless BPM_A2A_OVER_HTTP is true, which the stack does not
# set; no dependency changed); 2026-12-27 v3.4.2 (for v1.0.8: fixes; no dependency changed);
# 2026-12-30 v3.5.1 (fixes; a shared-only team server and its client, off unless BPM_SHARED_ONLY or
# BPM_TEAM_SERVER_URL is set, which the stack does not set; dev dependency tsx 4.23.16);
# 2026-12-30 v3.6.0 (the dashboard's dark theme, which data-theme on <html> decides, and fixes; no
# dependency changed); 2027-01-01 v4.0.0 (a session with no BPM_ACCESS_DEFAULT reads and writes only;
# the launchers set it; MCP SDK 1.32.3 and the dashboard's Python packages, all pinned now).
RELEASED_TAG = "v4.0.0"
RELEASED_COMMIT = "839f5a444b3b83b441179c8305ad6cb96ad1f11a"
MEMORY_CONTAINERS = {"memory", "memory-setup", "memory-dashboard", "memory-mcp"}

BUMP_MESSAGE = (
    "components.lock no longer pins memory {tag} at {commit}. memory, memory-setup and "
    "memory-dashboard are built from what that release reads (docs/plan.md, Task 2.2, M4 to "
    "M8): check each launcher's settings, the staged files and the pins against the new "
    "release, test first, before moving this.")


def memory_lock() -> dict:
    return tomllib.loads((REPO_ROOT / "components.lock").read_text())["components"]["memory"]


def test_memory_is_locked_to_the_stack_integration_release():
    """M1, Task 3.4, W12: components.lock pins v4.0.0, which carries memory's feat/stack-integration."""
    lock = memory_lock()
    assert (lock["tag"], lock["commit"]) == (RELEASED_TAG, RELEASED_COMMIT), \
        BUMP_MESSAGE.format(tag=RELEASED_TAG, commit=RELEASED_COMMIT)
    assert lock["repo"] == "BulletproofSoftwareAI/bulletproof-memory"
    assert lock["containers"] == ["workspace", "node-services", "python-services"]


def test_memory_s_three_containers_are_wired_and_nothing_else_of_memory():
    cfg = base()
    assert MEMORY_CONTAINERS & set(services(cfg)) == MEMORY_CONTAINERS, sorted(services(cfg))
    # The Node role image holds memory's runtime pieces (M4 and M6): the service memory (row
    # 7500, /opt/bp/services/memory), memory's MCP server for the terminal (F3: row 7501,
    # /opt/bp/services/memory-mcp) and the one-shot memory-setup (row 7502 in etc/oneshots,
    # its launcher); nothing else of memory, and no service directory for the one-shot. The dashboard's are in the Python image (M8, row 7106), pinned by
    # tests/unit/test_memory_dashboard_runtime.py and test_python_services_runtime.py.
    node = REPO_ROOT / "images" / "node-services" / "rootfs" / "opt" / "bp"
    assert sorted(p.name for p in (node / "services").glob("memory*")) == ["memory",
                                                                         "memory-mcp"]
    assert re.findall(r"^memory\S*", (node / "etc" / "services").read_text(), re.M) == [
        "memory", "memory-mcp"]
    assert re.findall(r"^memory\S*", (node / "etc" / "oneshots").read_text(), re.M) == [
        "memory-setup"]
    # M5 and M9: the groups of all three, memory's Postgres password, governance key and (since
    # memory v3.3.0) audit key, the
    # dashboard's session secret and read token, and the copies the setup, memory, the
    # dashboard, firststart's step and the panel read. F3: memory-mcp's token, and the copies
    # memory-mcp (the store credentials and the audit key, never the governance key) and the
    # terminal read.
    assert [r for r in read_table("secrets") if r[0].startswith("memory")] == [
        ["memory", "pg-password"], ["memory", "governance-key"], ["memory", "audit-key"],
        ["memory-delegation", "agent-seed"],
        ["memory-dashboard", "session-secret"], ["memory-dashboard", "read-token"],
        ["memory-mcp", "token"]]
    assert [r for r in read_table("shared-secrets") if any(c.startswith("memory") for c in r)] == [
        ["memory", "pg-password", "firststart"], ["qdrant", "api-key", "memory"],
        ["a2a-gateway", "api-key", "memory-delegation"],
        ["memory", "pg-password", "memory-setup"], ["qdrant", "api-key", "memory-setup"],
        ["memory", "pg-password", "memory-dashboard"], ["memory", "audit-key", "memory-dashboard"],
        ["memory-dashboard", "read-token", "bphome"],
        ["memory", "pg-password", "memory-mcp"], ["qdrant", "api-key", "memory-mcp"],
        ["memory", "audit-key", "memory-mcp"],
        ["memory-mcp", "token", "workspace"]]
    # memory has no route (its governance HTTP is bphome's to read); the dashboard has one
    # since W12 (2026-11-23), its read-only pages inside the frame, /memory/* to its gateway
    # alone (tests/unit/test_front_routes.py pins the route). No /api/memory route.
    caddyfile = (REPO_ROOT / "images" / "front" / "rootfs" / "etc" / "caddy" / "Caddyfile").read_text()
    code = "\n".join(ln for ln in caddyfile.splitlines() if not ln.lstrip().startswith("#"))
    assert "/api/memory" not in caddyfile
    assert re.findall(r"reverse_proxy (memory\S*)", code) == ["memory-dashboard:8180"]
    assert "memory:8180" not in code
    lights = (REPO_ROOT / "home" / "bphome" / "lights.py").read_text()
    assert re.findall(r"LightSpec\(\s*\"(memory[a-z-]*)\"", lights) == ["memory",
                                                                          "memory-mcp",
                                                                          "memory-dashboard"]


def test_the_measurements_table_says_the_containers_are_built_not_measured():
    """All four are built and wait for the conductor's stack run (build/measure.py), which
    measures them."""
    rows = {r.split("|")[1].strip(): r for r in MEASUREMENTS.read_text().splitlines()
            if re.match(r"\| (memory|memory-dashboard|memory-setup|memory-mcp) \|", r)}
    assert sorted(rows) == sorted(MEMORY_CONTAINERS), rows
    for name in MEMORY_CONTAINERS:
        assert "built, not yet measured" in rows[name], rows[name]
        assert "waits for the memory release" not in rows[name], rows[name]


def test_the_readme_says_memory_has_no_scheduled_maintenance():
    """Release-one scope cut (2026-11-17): there is no scheduler, so memory ships with no
    scheduled maintenance, and the README says so as a known limitation."""
    text = (REPO_ROOT / "README.md").read_text()
    section = text[text.index("## Known limitations"):]
    assert "no scheduler, so memory ships with no scheduled maintenance" in section
