"""Task 2.2 waits for the memory release: the list of what is left, and no half-wiring.

components.lock pins memory v1.1.19 (5ad44a5), and none of Task 2.2's three containers can
start correctly from it (docs/plan.md, Task 2.2, "Waits for the memory release"):
- memory: every credential only from the environment, main() only when index.js is
  argv[1] (no exported start()), Rekor publication always on (no REKOR_ENABLED), and a proof
  engine that only reads a key pair it cannot make;
- memory-dashboard: its credentials only from the environment, no read-only panel token,
  the Memgraph probe always dialling host.docker.internal:7687;
- memory's setup one-shot: bulletproof-memory-init is not in that release.
The owner ruled (2026-11-15) that stack builders do not bridge around a missing component
change, so nothing of these containers is built or wired until components.lock pins the
release of memory's feat/stack-integration (head 41b548b at this writing).

These tests are the switch-free TODO list: there is no flag that turns memory on. They pin
1. the lock, so bumping it fails here and sends the builder to the list;
2. that no piece of the three containers is wired before the release (a half-wired stack
   is worse than none: a secret group no container mounts, a light that is always red);
3. that the plan still lists every pending piece, by its number, with the lock bump that
   unblocks it.
Retire this file in the commit that wires the containers; their own tests replace it.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_compose_config import base, read_table, services  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN = REPO_ROOT / "docs" / "plan.md"
MEASUREMENTS = REPO_ROOT / "docs" / "measurements.md"

# The memory release components.lock pinned while the task waited (v1.1.19), and the
# unreleased branch whose release unblocks Task 2.2 (memory's feat/stack-integration, read
# 2026-11-16).
WAITED_ON_COMMIT = "5ad44a529fdab5c2fcbbff9bbfd0ef57390715d7"
INTEGRATION_HEAD = "41b548b"
# M1 (2026-11-17): the release that carries feat/stack-integration, v1.1.20. Its tag's peeled
# commit, read with `git ls-remote --tags .../bulletproof-memory.git 'v1.1.20*'`
# (refs/tags/v1.1.20^{}).
RELEASED_TAG = "v1.1.20"
RELEASED_COMMIT = "ab84968d79b4564663e59901ccf3690882fed1d3"

MEMORY_CONTAINERS = {"memory", "memory-setup", "memory-dashboard"}
# The pieces docs/plan.md lists under Task 2.2, "Waits for the memory release", in order.
PENDING = [f"M{n}" for n in range(1, 15)]

BUMP_MESSAGE = (
    "components.lock no longer pins memory {tag} at {commit}. If this is the release of "
    "memory's feat/stack-integration, Task 2.2 is unblocked: build and wire the pieces "
    "docs/plan.md lists under Task 2.2, 'Waits for the memory release' (M1 to M14), each "
    "test first, then retire tests/unit/test_memory_waits_for_release.py in the same series.")


def memory_lock() -> dict:
    return tomllib.loads((REPO_ROOT / "components.lock").read_text())["components"]["memory"]


def task_2_2_text() -> str:
    text = PLAN.read_text()
    start = text.index("### Task 2.2:")
    return text[start:text.index("### Task 2.3:", start)]


def test_memory_is_locked_to_the_stack_integration_release():
    """M1: components.lock pins v1.1.20, the release of memory's feat/stack-integration;
    repo and containers are unchanged."""
    lock = memory_lock()
    assert (lock["tag"], lock["commit"]) == (RELEASED_TAG, RELEASED_COMMIT), \
        BUMP_MESSAGE.format(tag=RELEASED_TAG, commit=RELEASED_COMMIT)
    assert lock["repo"] == "BulletproofSoftwareAI/bulletproof-memory"
    assert lock["containers"] == ["workspace", "node-services", "python-services"]


# Slice A of Task 2.2 (M4, M6, M7, the server's M9, M12, M13 rows): memory's server and its
# setup are wired. Slice B wires the dashboard (M8) with its light and rows (M9, M12, M13);
# front's Ollama relay (M10) and the panel (M11) are not half-wired before their pieces.
WIRED = {"memory", "memory-setup", "memory-dashboard"}


def test_no_memory_container_is_wired_before_the_release():
    cfg = base()
    assert MEMORY_CONTAINERS & set(services(cfg)) == WIRED, sorted(services(cfg))
    # The Node role image holds memory's runtime pieces since M4 and M6 (Task 2.2): the
    # service memory (row 7500, /opt/bp/services/memory) and the one-shot memory-setup (row
    # 7502 in etc/oneshots, its launcher), pinned by tests/unit/test_memory_runtime.py and
    # test_node_services_image.py; nothing else of memory, and no service directory for the
    # one-shot.
    node = REPO_ROOT / "images" / "node-services" / "rootfs" / "opt" / "bp"
    assert [p.name for p in (node / "services").glob("memory*")] == ["memory"]
    assert re.findall(r"^memory\S*", (node / "etc" / "services").read_text(), re.M) == ["memory"]
    assert re.findall(r"^memory\S*", (node / "etc" / "oneshots").read_text(), re.M) == [
        "memory-setup"]
    # Slice B, M8: the dashboard's runtime pieces are in the Python image (row 7106,
    # /opt/bp/services/memory-dashboard), pinned by tests/unit/test_memory_dashboard_runtime.py
    # and test_python_services_runtime.py; it is not in compose until its rows are.
    # M5, slice A and slice B (M9): the groups of all three, memory's Postgres password and
    # governance key, the dashboard's session secret and read token, and the copies the
    # setup, memory, the dashboard, firststart's step and the panel read.
    assert [r for r in read_table("secrets") if r[0].startswith("memory")] == [
        ["memory", "pg-password"], ["memory", "governance-key"],
        ["memory-dashboard", "session-secret"], ["memory-dashboard", "read-token"]]
    assert [r for r in read_table("shared-secrets") if any(c.startswith("memory") for c in r)] == [
        ["memory", "pg-password", "firststart"], ["qdrant", "api-key", "memory"],
        ["memory", "pg-password", "memory-setup"], ["qdrant", "api-key", "memory-setup"],
        ["memory", "pg-password", "memory-dashboard"], ["memory-dashboard", "read-token", "bphome"]]
    # No route and no relay yet; memory and memory-dashboard have their lights and no route
    # (the panel reads the dashboard from bphome, M11).
    caddyfile = (REPO_ROOT / "images" / "front" / "rootfs" / "etc" / "caddy" / "Caddyfile").read_text()
    assert "/api/memory" not in caddyfile and "memory-dashboard" not in caddyfile
    lights = (REPO_ROOT / "home" / "bphome" / "lights.py").read_text()
    assert re.findall(r"LightSpec\(\s*\"(memory[a-z-]*)\"", lights) == ["memory",
                                                                          "memory-dashboard"]
    assert not (REPO_ROOT / "images" / "front" / "rootfs" / "opt" / "bp" / "libexec" / "ollama-relay").exists()
    for spec in services(cfg).values():
        assert "BP_OLLAMA_URL" not in (spec.get("environment") or {})


def test_the_plan_lists_every_pending_piece_and_the_bump():
    text = task_2_2_text()
    assert "Waits for the memory release" in text
    found = re.findall(r"^- \*\*(M\d+)\b", text, re.M)
    assert found == PENDING, found
    # The bump names the branch whose release unblocks the task, and keeps the pinned one.
    assert INTEGRATION_HEAD in text and WAITED_ON_COMMIT[:7] in text
    assert "[components.memory]" in text


def test_the_measurements_table_says_the_containers_are_not_built():
    """All three are built (slice B, M8: the dashboard) and wait for the conductor's stack
    run (build/measure.py), which measures them."""
    rows = {r.split("|")[1].strip(): r for r in MEASUREMENTS.read_text().splitlines()
            if re.match(r"\| (memory|memory-dashboard|memory-setup) \|", r)}
    assert sorted(rows) == sorted(MEMORY_CONTAINERS), rows
    for name in WIRED:
        assert "built, not yet measured" in rows[name], rows[name]
        assert "waits for the memory release" not in rows[name], rows[name]


def test_the_readme_says_memory_has_no_scheduled_maintenance():
    """Release-one scope cut (2026-11-17): there is no scheduler, so memory ships with no
    scheduled maintenance, and the README says so as a known limitation."""
    text = (REPO_ROOT / "README.md").read_text()
    section = text[text.index("## Known limitations"):]
    assert "no scheduler, so memory ships with no scheduled maintenance" in section
