#!/usr/bin/env python3
"""Check a component's own pins against the stack's hash-pinned venv lock.

Usage:
  check_component_pins.py COMPONENT_REQUIREMENTS LOCKED OVERRIDES

COMPONENT_REQUIREMENTS is the component's requirements.txt at its locked
commit: "name[extras]==version" lines, or uv's hash-pinned output (each pin
followed by --hash=sha256 continuation lines, optionally with an environment
marker). LOCKED is the stack's hash-pinned file
(build/components/<name>.requirements.txt). OVERRIDES lists the pins the stack
changes, one "name component-version stack-version reason..." per line.

Every component pin must appear in LOCKED at the component's version, unless
OVERRIDES names it with exactly that component version and LOCKED has the
override's stack version. An override whose component pin no longer matches
(the component moved its pin) or that names no component pin fails, so a lock
bump forces a review of every override.

Exit codes: 0 consistent; 1 a pin differs; 2 a file is malformed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REQ = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?==([A-Za-z0-9._+!-]+)$")
HASH_OPTION = re.compile(r"--hash=sha256:[0-9a-f]{64}")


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


def _logical_lines(path: Path) -> list[str]:
    """Comment-free lines with backslash continuations joined (uv's hash-pinned format)."""
    out: list[str] = []
    pending = ""
    for line in _lines(path):
        if pending and (not line or not line.startswith("--hash=")):
            raise PinError(f"{path}: a continuation is not followed by a --hash option: "
                           f"{pending.strip()!r}")
        if line.endswith("\\"):
            pending += line[:-1].strip() + " "
            continue
        joined = (pending + line).strip()
        pending = ""
        if joined:
            out.append(joined)
    if pending:
        raise PinError(f"{path}: the file ends in a continuation: {pending.strip()!r}")
    return out


def component_pins(path: Path) -> dict[str, str]:
    """``name: version`` of every pin in a component's requirements.txt.

    Two formats: plain ``name[extras]==version`` lines (event-router), and uv's
    hash-pinned output (a2a-gateway), where a pin may carry an environment marker
    (``; ...``, read as applying: the images are CPython on Linux) and is followed by
    ``--hash=sha256:...`` options on continuation lines. Any other option, a range,
    or a hash that is not SHA-256 makes the file malformed.
    """
    out = {}
    for line in _logical_lines(path):
        if line.startswith("-"):
            raise PinError(f"{path}: options are not supported: {line!r}")
        words = line.split()
        req_words, options = [], []
        for word in words:
            (options if word.startswith("-") else req_words).append(word)
            if options and not word.startswith("-"):
                raise PinError(f"{path}: text after an option: {line!r}")
        for opt in options:
            if not HASH_OPTION.fullmatch(opt):
                raise PinError(f"{path}: only --hash=sha256 options are supported: {line!r}")
        requirement = " ".join(req_words).split(";", 1)[0].strip()
        m = REQ.match(requirement)
        if not m:
            raise PinError(f"{path}: not an exact pin: {line!r}")
        name = norm(m.group(1))
        if name in out:
            raise PinError(f"{path}: {name} is pinned twice")
        out[name] = m.group(3)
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


def problems(component: dict[str, str], locked: dict[str, str],
             over: dict[str, tuple[str, str]]) -> list[str]:
    out = []
    for name, ver in sorted(component.items()):
        if name in over:
            was, now = over[name]
            if was != ver:
                out.append(f"{name}: the component now pins {ver}, the override was written for "
                           f"{was}; review the override")
            elif locked.get(name) != now:
                out.append(f"{name}: the override says {now}, the lock has {locked.get(name)}")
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
