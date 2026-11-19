"""The failed sign-in limit: 5 per 15 minutes per client address (Milestone 3 spec 2.4).

After five failed sign-ins from one address inside 15 minutes, that address is locked
until the oldest of the five is 15 minutes old; the caller then answers without running
a hash, even for the right password (auth.sign_in keeps that order). A success clears
the address.

The count lives in the data directory (login-failures.json, {"<address>": [<unix
time>, ...]}, through store.py; open call 4a), not in memory: it is read for every
question and replaced atomically on every change, so a restart or a crash does not
reset it, and the documented reset command, which removes the file from another
process, takes effect at once. At most five times are kept per address and at most 1024
addresses; at the cap the address whose last failure is oldest makes room. Failures 15
minutes old are dropped on the next write.

The address is the one Caddy reports, re-printed by audit.client_ip; anything that is
not an address shares the one bucket "invalid", so an odd or missing value is limited
too. Through the published port every host client arrives from the same address, so in
practice this is one limit per install (spec 2.4, F4).

Two rules for faults, both chosen so that a fault is a delay at most and never a way
round the limit:
- A counter file that cannot be read or is not in the shape written here starts a fresh
  count, with one audit line (login-failures-reset reason=corrupt). It is not treated as
  "locked": nothing could say when such a lock ends, and the admin would be shut out
  until someone repaired the volume. It is not a way to reset the limit either: a crash
  cannot produce such a file (every write is a whole new file renamed into place), so it
  takes a writer with the home app's own uid, who could as well delete the file, which
  must read as "no failures" for a new install to work at all.
- A failure stamped later than now (the clock was set back) is not counted. Otherwise it
  would lock the address until the old clock's time came round again; so no lock outlasts
  15 minutes.
A failure that cannot be written is an error for the caller (StoreError), never a
silent success.
"""

from __future__ import annotations

import json
import math
import threading

from . import audit
from .audit import Audit, client_ip
from .store import Store, StoreError

MAX_FAILURES = 5
WINDOW = 900  # seconds
MAX_IPS = 1024
FAILURES_FILE = "login-failures.json"
# 1024 addresses of 45 characters with five 10-digit times each fit in half of this.
MAX_FILE_BYTES = 256 * 1024
_MAX_TIME = 10 ** 12


def _parse(data: bytes) -> dict[str, list[int]]:
    """The table in ``data``; ValueError unless it has exactly the shape _dump writes."""
    table = json.loads(data.decode("ascii"))
    if type(table) is not dict or len(table) > MAX_IPS:
        raise ValueError("not a table of at most 1024 addresses")
    for key, times in table.items():
        if client_ip(key) != key:
            raise ValueError("a key is not a re-printed address")
        if type(times) is not list or not 1 <= len(times) <= MAX_FAILURES \
                or any(type(t) is not int or not 0 <= t <= _MAX_TIME for t in times):
            raise ValueError("an entry is not one to five times")
    return table


def _dump(table: dict[str, list[int]]) -> bytes:
    return json.dumps(table, separators=(",", ":"), sort_keys=True).encode("ascii") + b"\n"


def _recent(times: list[int], now: float) -> list[int]:
    """The failures that still count at ``now``, oldest first."""
    return sorted(t for t in times if 0 <= now - t < WINDOW)


class RateLimit:
    def __init__(self, store: Store, log: Audit):
        self.store = store
        self.log = log
        self._lock = threading.Lock()

    def _load(self, ip: object, now: float) -> dict[str, list[int]]:
        try:
            data = self.store.read(FAILURES_FILE, MAX_FILE_BYTES)
            return {} if data is None else _parse(data)
        except (StoreError, ValueError, RecursionError):
            # The line first: if it cannot be written, the file stays as it is and the
            # next call comes here again, so a reset is never unrecorded.
            self.log.write(audit.LOGIN_FAILURES_RESET, ip, now)
            self.store.write(FAILURES_FILE, _dump({}))
            return {}

    def locked(self, ip: object, now: float) -> int:
        """Seconds until ``ip`` may try again, rounded up; 0 when it is not locked."""
        key = client_ip(ip)
        with self._lock:
            times = _recent(self._load(ip, now).get(key, []), now)
        if len(times) < MAX_FAILURES:
            return 0
        return max(1, math.ceil(times[-MAX_FAILURES] + WINDOW - now))

    def record_failure(self, ip: object, now: float) -> None:
        """Count one failed sign-in from ``ip`` at ``now``."""
        key = client_ip(ip)
        with self._lock:
            table = {k: recent for k, times in self._load(ip, now).items()
                     if (recent := _recent(times, now))}
            table[key] = (table.get(key, []) + [int(now)])[-MAX_FAILURES:]
            while len(table) > MAX_IPS:
                # Never the address just counted: it is new, with the latest time of all,
                # and min takes the first of equals, which a new last entry is not.
                del table[min(table, key=lambda k: table[k][-1])]
            self.store.write(FAILURES_FILE, _dump(table))

    def clear(self, ip: object, now: float) -> None:
        """Forget the failures of ``ip`` (it signed in)."""
        key = client_ip(ip)
        with self._lock:
            table = self._load(ip, now)
            if key in table:
                del table[key]
                self.store.write(FAILURES_FILE, _dump(table))
