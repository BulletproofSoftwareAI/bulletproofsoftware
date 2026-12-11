"""The background collector behind the System lights (plan Revision 6, call 6).

Every 10 s it runs every source at once, each capped at 4 s (a source may carry a cap of
its own: the Ollama light's check has 5 s, Task 3.5), and caches each
light's result with the time it was taken and the time it was last green. The
page renders from this cache and never waits on a source. A source that hangs is
cut off by the cap and its lights turn red; one that fails or omits a light turns
that light red; the other lights are unaffected. Every reason and fix line is
sanitized against the current credential values before it is stored.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from .sanitize import sanitize

CAP_S = 4.0
INTERVAL_S = 10.0
# "absent": the source found its tool not installed (lights.ABSENT; only a light that belongs
# to a tool may say so, app.view).
STATES = ("green", "amber", "red", "absent")


class ProbeError(Exception):
    """A probe could not run; the message is the reason, without the light's name."""


@dataclass(frozen=True)
class Result:
    state: str
    reason: str
    fix: str | None = None


@dataclass(frozen=True)
class Entry:
    state: str
    reason: str
    fix: str | None
    checked_at: float
    last_good_at: float | None


@dataclass(frozen=True)
class Source:
    key: str
    lights: tuple[str, ...]
    fn: Callable[[], Awaitable[dict[str, Result]]]
    # This source's own cap in seconds; None is the collector's.
    cap: float | None = None


def describe(exc: BaseException) -> str:
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    if isinstance(exc, ConnectionResetError):
        return "the connection was reset"
    if isinstance(exc, socket.gaierror):
        return "the name does not resolve"
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return str(exc) or exc.__class__.__name__


def log(line: str) -> None:
    print(f"bphome: {line}", file=sys.stderr, flush=True)


class Collector:
    def __init__(self, sources: list[Source], store, clock: Callable[[], float] = time.time,
                 cap: float = CAP_S, interval: float = INTERVAL_S):
        self.sources = list(sources)
        self.store = store
        self.clock = clock
        self.cap = cap
        self.interval = interval
        self.entries: dict[str, Entry] = {}
        self.round_started_at: float | None = None

    async def run_source(self, source: Source) -> dict[str, Result]:
        cap = self.cap if source.cap is None else source.cap
        try:
            got = await asyncio.wait_for(source.fn(), cap)
        except TimeoutError:
            return {n: Result("red", f"{n}: no answer within {cap:g} s") for n in source.lights}
        except ProbeError as exc:
            return {n: Result("red", f"{n}: {exc}") for n in source.lights}
        except Exception as exc:  # noqa: BLE001 - any failure is this source's red light
            return {n: Result("red", f"{n}: not reachable: {describe(exc)}") for n in source.lights}
        out = {}
        for name in source.lights:
            result = got.get(name) if isinstance(got, dict) else None
            if not isinstance(result, Result):
                out[name] = Result("red", f"{name}: the source {source.key} reported nothing for it")
            elif result.state not in STATES:
                out[name] = Result("red", f"{name}: the source {source.key} reported an unknown "
                                          f"state")
            else:
                out[name] = result
        return out

    async def run_round(self) -> None:
        self.round_started_at = self.clock()
        outcomes = await asyncio.gather(*(self.run_source(s) for s in self.sources))
        secrets = self.store.values()
        now = self.clock()
        for results in outcomes:
            for name, result in results.items():
                before = self.entries.get(name)
                good = result.state == "green"
                entry = Entry(state=result.state, reason=sanitize(result.reason, secrets),
                              fix=sanitize(result.fix, secrets) if result.fix else None,
                              checked_at=now,
                              last_good_at=now if good else (before.last_good_at if before else None))
                self.entries[name] = entry
                if before is None or before.state != entry.state:
                    log(f"{name}: {entry.state}: {entry.reason}")

    async def run_forever(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                await self.run_round()
            except Exception as exc:  # noqa: BLE001 - the next round tries again
                log(f"a collector round failed: {sanitize(describe(exc), self.store.values())}")
            await asyncio.sleep(max(0.5, self.interval - (loop.time() - started)))
