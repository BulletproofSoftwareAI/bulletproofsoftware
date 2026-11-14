"""The System lights: one per long-running service (plan Revision 6, call 4).

Every long-running compose service has a light; -python-services expands into its
s6 services, except stack-gateway, which the -python-services light covers. The
one-shot init has none (tests/unit/test_bphome.py states that rule). ``source``
names the collector source that fills the light; ``fix`` is the one line shown
when the light is not green.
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
    LightSpec("postgres", "Postgres", "postgres",
              "run docker compose ps postgres and docker compose logs postgres"),
    LightSpec("qdrant", "Qdrant", "qdrant",
              "run docker compose ps qdrant and docker compose logs qdrant"),
    LightSpec("valkey", "Valkey", "valkey",
              "run docker compose ps valkey and docker compose logs valkey"),
    LightSpec("python-services", "Python services", "python-services",
              "run docker compose ps python-services and docker compose logs python-services"),
    LightSpec("event-router", "Event router", "python-services",
              "run docker compose logs python-services and look for event-router"),
    LightSpec("front", "Front door", "front",
              "run docker compose logs front and look for caddy and bphome"),
)

BY_NAME = {spec.name: spec for spec in LIGHTS}

# s6 services of -python-services that have no light of their own, and the light
# that covers each.
COVERED_BY = {"stack-gateway": "python-services"}

# Every state has its word: colour is never the only signal (plan Revision 6, call 22).
WORDS = {"green": "Healthy", "amber": "Degraded", "red": "Down", "checking": "Checking",
         "stale": "Stale"}

# What /healthz prints for a light that is not healthy.
HEALTHZ_WORDS = {"amber": "degraded", "red": "down", "checking": "checking", "stale": "stale"}
