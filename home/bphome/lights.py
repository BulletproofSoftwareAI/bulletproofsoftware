"""The System lights: one per long-running container (plan Revision 6, call 4; Revision 8, call 6).

Every long-running compose service has a light, and since plan Revision 8 every service
runs in its own container, so there is no s6 bundle to expand and no light covers another.
The one-shots init and firststart have none (tests/unit/test_bphome.py states that rule).
One light is not a container: first-start, green only when every store step the init
image ships has its marker on the state volume (plan Revision 8, step A), so the stack is
never reported healthy while first start is unfinished.
``source`` names the collector source that fills the light: each service container's light
comes from its own gateway (probes.gateway_source), named after it. ``fix`` is the one line
shown when the light is not green.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LightSpec:
    name: str
    label: str
    source: str
    fix: str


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
              "event-router"),
    LightSpec("a2a-gateway", "Agent gateway", "a2a-gateway",
              "Run docker compose logs a2a-gateway to see why, then docker compose up -d "
              "a2a-gateway"),
    # Task 2.8: its line carries the security dashboard's figures (sessions, threats,
    # quarantined writes), read by its own authenticated check in its container.
    LightSpec("runtime-security", "Runtime security", "runtime-security",
              "Run docker compose logs runtime-security to see why, then docker compose up -d "
              "runtime-security"),
    LightSpec("metrics-engine", "Metrics engine", "metrics-engine",
              "Run docker compose logs metrics-engine to see why, then docker compose up -d "
              "metrics-engine"),
    # Task 2.3: bpcd's own check (the ledger readable, the summary gate on, timestamping off)
    # through compliance's own container's gateway.
    LightSpec("compliance", "Compliance", "compliance",
              "Run docker compose logs compliance to see why, then docker compose up -d "
              "compliance"),
    LightSpec("docs-portal", "Documentation portal", "docs-portal",
              "Run docker compose logs docs-portal to see why, then docker compose up -d "
              "docs-portal"),
    LightSpec("memory", "Memory", "memory",
              "Run docker compose logs memory-setup and docker compose logs memory to see why, "
              "then docker compose up -d memory"),
    LightSpec("memory-dashboard", "Memory dashboard", "memory-dashboard",
              "Run docker compose logs memory-dashboard to see why, then docker compose up -d "
              "memory-dashboard"),
    LightSpec("workspace", "Workspace", "workspace",
              "Run docker compose logs workspace to see why, then docker compose up -d "
              "workspace"),
    LightSpec("front", "Front door", "front",
              "Run docker compose logs front and look for caddy or bphome; docker compose restart "
              "front restarts them"),
)

BY_NAME = {spec.name: spec for spec in LIGHTS}

# Every state has its word: colour is never the only signal (plan Revision 6, call 22).
WORDS = {"green": "Healthy", "amber": "Degraded", "red": "Down", "checking": "Checking",
         "stale": "Stale"}

# What /healthz prints for a light that is not healthy.
HEALTHZ_WORDS = {"amber": "degraded", "red": "down", "checking": "checking", "stale": "stale"}
