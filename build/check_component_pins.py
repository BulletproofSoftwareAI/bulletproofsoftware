#!/usr/bin/env python3
"""Check a component's own pins against the stack's hash-pinned venv lock.

Usage:
  check_component_pins.py COMPONENT_REQUIREMENTS LOCKED OVERRIDES

COMPONENT_REQUIREMENTS is the component's requirements.txt at its locked
commit ("name[extras]==version" lines, or "name>=version" for a floor). LOCKED is
the stack's hash-pinned file (build/components/<name>.requirements.txt).
OVERRIDES lists the pins the stack changes, one "name component-version
stack-version reason..." per line; a stack version "-" means the stack leaves the
package out of the venv on purpose.

Every component pin must appear in LOCKED at the component's version, unless
OVERRIDES names it with exactly that component version and LOCKED has the
override's stack version (for "-": LOCKED has no such package). A floor holds
when LOCKED pins a plain release at or above it. An override whose component pin
no longer matches (the component moved its pin) or that names no component pin
fails, so a lock bump forces a review of every override.

Exit codes: 0 consistent; 1 a pin differs; 2 a file is malformed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REQ = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?==([A-Za-z0-9._+!-]+)$")
# A floor ("name>=1.2.3", runtime-security's anyio): plain release numbers only.
FLOOR = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?>=([0-9]+(?:\.[0-9]+)*)$")
RELEASE = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")
LEFT_OUT = "-"


class PinError(Exception):
    pass


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PinError(f"cannot read {path}: {exc}") from None
    return [ln.split("#", 1)[0].strip() for ln in text.splitlines()]


def component_pins(path: Path) -> dict[str, str]:
    out = {}
    for line in _lines(path):
        if not line or line.startswith("-"):
            if line.startswith("-"):
                raise PinError(f"{path}: options are not supported: {line!r}")
            continue
        m = REQ.match(line)
        if not m:
            floor = FLOOR.match(line)
            if not floor:
                raise PinError(f"{path}: not an exact pin: {line!r}")
            out[norm(floor.group(1))] = ">=" + floor.group(3)
            continue
        out[norm(m.group(1))] = m.group(3)
    return out


def locked_pins(path: Path) -> dict[str, str]:
    out = {}
    for line in _lines(path):
        if not line or line.startswith("--hash="):
            continue
        line = line.rstrip("\\").strip()
        m = REQ.match(line)
        if not m or m.group(2):
            raise PinError(f"{path}: not a plain exact pin: {line!r}")
        name = norm(m.group(1))
        if name in out:
            raise PinError(f"{path}: {name} is pinned twice")
        out[name] = m.group(3)
    return out


def overrides(path: Path) -> dict[str, tuple[str, str]]:
    out = {}
    for line in _lines(path):
        if not line:
            continue
        parts = line.split(None, 3)
        if len(parts) < 4:
            raise PinError(f"{path}: want 'name component-version stack-version reason': {line!r}")
        out[norm(parts[0])] = (parts[1], parts[2])
    return out


def _release(version: str) -> tuple[int, ...]:
    parts = [int(p) for p in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def floor_problem(name: str, floor: str, have: str | None) -> str | None:
    """Why the locked version ``have`` does not prove the floor ``>=floor``, or None."""
    if have is None:
        return f"{name}: the component needs >={floor}, the lock has None"
    if not RELEASE.match(have):
        return (f"{name}: the lock's {have} is not a plain release; compare it with "
                f">={floor} by hand")
    if _release(have) < _release(floor):
        return f"{name}: the component needs >={floor}, the lock has {have}"
    return None


def problems(component: dict[str, str], locked: dict[str, str],
             over: dict[str, tuple[str, str]]) -> list[str]:
    out = []
    for name, ver in sorted(component.items()):
        if name in over:
            was, now = over[name]
            if was != ver:
                out.append(f"{name}: the component now pins {ver}, the override was written for "
                           f"{was}; review the override")
            elif now == LEFT_OUT:
                if name in locked:
                    out.append(f"{name}: the override leaves it out, the lock has {locked[name]}")
            elif locked.get(name) != now:
                out.append(f"{name}: the override says {now}, the lock has {locked.get(name)}")
        elif ver.startswith(">="):
            problem = floor_problem(name, ver[2:], locked.get(name))
            if problem:
                out.append(problem)
        elif locked.get(name) != ver:
            out.append(f"{name}: the component pins {ver}, the lock has {locked.get(name)}")
    for name in sorted(set(over) - set(component)):
        out.append(f"{name}: the override names no pin of the component")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: check_component_pins.py COMPONENT_REQUIREMENTS LOCKED OVERRIDES",
              file=sys.stderr)
        return 2
    try:
        comp = component_pins(Path(argv[0]))
        locked = locked_pins(Path(argv[1]))
        over = overrides(Path(argv[2]))
    except PinError as exc:
        print(f"check_component_pins: {exc}", file=sys.stderr)
        return 2
    found = problems(comp, locked, over)
    for p in found:
        print(f"check_component_pins: {p}", file=sys.stderr)
    if found:
        return 1
    print(f"check_component_pins: {len(comp)} component pins match the lock "
          f"({len(over)} reviewed overrides, {len(locked)} locked packages)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
