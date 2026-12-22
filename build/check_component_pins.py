#!/usr/bin/env python3
"""Check a component's own pins against the stack's hash-pinned venv lock.

Usage:
  check_component_pins.py COMPONENT_REQUIREMENTS LOCKED OVERRIDES

COMPONENT_REQUIREMENTS is the component's requirements.txt at its locked
commit: "name[extras]==version" lines (or "name>=version" for a floor), or uv's
hash-pinned output (each pin followed by --hash=sha256 continuation lines,
optionally with an environment marker), in which one more form is read: a
GitHub source archive at a full commit, "name @ https://github.com/<owner>/<repo>/
archive/<40 hex>.tar.gz" with its --hash=sha256 options, whose version is the
commit (G6: a2a-gateway v1.4.0's bulletproof-authz-broker). LOCKED is the stack's hash-pinned file
(build/components/<name>.requirements.txt). OVERRIDES lists the pins the stack
changes, one "name component-version stack-version reason..." per line; a stack
version "-" means the stack leaves the package out of the venv on purpose.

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
HASH_OPTION = re.compile(r"--hash=sha256:[0-9a-f]{64}")
# A floor ("name>=1.2.3", runtime-security's anyio): plain release numbers only.
FLOOR = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?>=([0-9]+(?:\.[0-9]+)*)$")
RELEASE = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")
# A source dependency pinned to one commit (G6: a2a-gateway v1.4.0's bulletproof-authz-broker):
# a GitHub archive of a full 40-hex commit and nothing else in the URL (no other host or
# scheme, no branch or tag, no query or fragment, no extras, no marker), with at least one
# --hash=sha256 option. Its version is the commit. LOCKED installs wheels only, so such a
# pin can only be an override that leaves it out ("-"); a build script that brings the
# package in another way checks the commit itself (build/components/a2a-gateway.sh).
ARCHIVE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*) @ https://github\.com/[A-Za-z0-9-]+/"
                     r"[A-Za-z0-9._-]+/archive/([0-9a-f]{40})\.tar\.gz$")
LEFT_OUT = "-"


class PinError(Exception):
    pass


class SourcePin(str):
    """The commit of an ARCHIVE pin. It compares as the commit string, and keeps the pin's
    kind, so problems() can refuse every override of it but "-" (and a lock that would
    seem to hold it)."""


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
    ``--hash=sha256:...`` options on continuation lines. One more form is read: a plain
    floor ``name>=X`` (X plain release numbers, no marker, no option; runtime-security's
    anyio), returned as ``">=X"``; it holds only when LOCKED pins the package exactly at a
    plain release at or above X (floor_problem). And one source form (G6): a GitHub archive
    at a full commit (ARCHIVE; a2a-gateway v1.4.0's bulletproof-authz-broker), with at least
    one hash, returned as the commit (a SourcePin, which keeps its kind). Any other option
    or requirement form (``~=``, ``>``, ``<``, ``!=``, a comma range, a pre-release, dev or
    local floor, a bare name, any other URL or a path), or a hash that is not SHA-256, makes
    the file malformed.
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
        archive = ARCHIVE.match(" ".join(req_words))
        if archive:
            if not options:
                raise PinError(f"{path}: a source archive pin needs a --hash=sha256 option: "
                               f"{line!r}")
            name, version = norm(archive.group(1)), SourcePin(archive.group(2))
        elif not m:
            floor = FLOOR.match(line)
            if not floor:
                raise PinError(f"{path}: not an exact pin: {line!r}")
            name, version = norm(floor.group(1)), ">=" + floor.group(3)
        else:
            name, version = norm(m.group(1)), m.group(3)
        if name in out:
            raise PinError(f"{path}: {name} is pinned twice")
        out[name] = version
    return out


def locked_pins(path: Path) -> dict[str, str]:
    """``name: version`` of the stack's lock. Every entry is exactly ``name==version`` (no
    extras, no marker) followed by one or more ``--hash=sha256:<64 hex>`` options and
    nothing else, so the lock never admits a range or an unhashed package."""
    out = {}
    for line in _logical_lines(path):
        words = line.split()
        pin, options = words[0], words[1:]
        m = REQ.match(pin)
        if not m or m.group(2):
            raise PinError(f"{path}: not a plain exact pin: {line!r}")
        if not options:
            raise PinError(f"{path}: {pin} has no --hash=sha256 option")
        for opt in options:
            if not HASH_OPTION.fullmatch(opt):
                raise PinError(f"{path}: only --hash=sha256 options may follow a pin: {line!r}")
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
        source = isinstance(ver, SourcePin)
        if name in over:
            was, now = over[name]
            if was != ver:
                out.append(f"{name}: the component now pins {ver}, the override was written for "
                           f"{was}; review the override")
            elif source and now != LEFT_OUT:
                out.append(f"{name}: the component pins source commit {ver}, which the lock "
                           f"cannot install; its override must leave it out ('-'), not say {now}")
            elif now == LEFT_OUT:
                if name in locked:
                    out.append(f"{name}: the override leaves it out, the lock has {locked[name]}")
            elif locked.get(name) != now:
                out.append(f"{name}: the override says {now}, the lock has {locked.get(name)}")
        elif source:
            out.append(f"{name}: the component pins source commit {ver}, which the lock cannot "
                       f"install; only a reviewed override that leaves it out ('-') passes")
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
