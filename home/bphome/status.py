"""bp status: every light, as the home page shows it, on a terminal (plan Task 8.2).

    docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status

It runs in the home app's container, as its own user, because the lights live here: the
table (lights.LIGHTS), their sources (probes.default_sources) and the page's view of them
(health.collect, which is app.view). This module adds no light and no check of its own. It
builds the same collector the app builds, with the same sources, lets it run one round, and
prints what ``health.collect`` returns: so a light that is added, renamed or changed on the
page is added, renamed or changed here without a line of this file changing
(tests/unit/test_bp_status.py, tests/container/test_backup.py::test_status_matches_home_lights).

One line per light, in the table's order (the page puts what needs a look first):

    <name>: <colour> (<reason>)

``colour`` is the light's state (green, amber or red, or absent for a tool that is not
installed; "checking" or "stale" cannot follow a round that has just run, and are printed as
they are if they ever do). ``reason`` is the
light's own reason line without its leading name. The reasons are sanitized by the
collector, as on the page, and hold no credential.

Exit codes: 0 every light is green, or absent (a tool that is not installed is no fault);
1 one is not; 2 not called as the usage says, or the round could not be run.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import time
from typing import Callable, TextIO

from . import health
from .collector import Collector
from .health import Light
from .lights import ABSENT

NAME = "bp"
USAGE = (f"usage: {NAME} status\n"
         f"       (backup, restore and doctor are compose one-shots: docker compose "
         f"--env-file images.lock --profile tools run --rm backup | restore | doctor)")


def line(light: Light) -> str:
    """``<name>: <colour> (<reason>)`` for one light of health.collect."""
    reason = light.reason
    prefix = f"{light.name}: "
    if reason.startswith(prefix):
        reason = reason[len(prefix):]
    return f"{light.name}: {light.state} ({reason})"


def live_collector() -> Collector:
    """The collector the app builds in ``serve``: the same sources, the same credentials."""
    from .probes import default_sources
    from .project import ProjectCache
    from .secrets import SecretStore

    store = SecretStore(os.environ.get("BP_HOME_SECRETS", "/secrets/bphome"))
    return Collector(default_sources(store, ProjectCache()), store)


def main(argv: list[str], stdout: TextIO, stderr: TextIO,
         collector: Collector | None = None, clock: Callable[[], float] = time.time,
         run_round: bool = True) -> int:
    """Print every light; see the module's text for the format and the exit codes.
    ``collector`` and ``run_round`` are for the offline tests (a collector with their own
    sources, or one whose cache is already filled)."""
    if argv[1:] != ["status"]:
        print(USAGE, file=stderr)
        return 2
    try:
        collector = collector if collector is not None else live_collector()
        if run_round:
            # The collector logs each light's change for the container's log; here the
            # lines below are the output.
            with contextlib.redirect_stderr(io.StringIO()):
                asyncio.run(collector.run_round())
        lights = health.collect(collector, clock())
    except Exception as exc:  # noqa: BLE001 - one line, never a traceback with a value in it
        print(f"{NAME} status: the lights could not be read: {exc.__class__.__name__}",
              file=stderr)
        return 2
    for light in lights:
        print(line(light), file=stdout)
    return 0 if all(light.state in ("green", ABSENT) for light in lights) else 1
