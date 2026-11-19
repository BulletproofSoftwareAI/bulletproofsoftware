#!/usr/bin/env python3
"""Check that a component's declared version ranges are met by the stack's venv lock.

Usage:
  check_component_ranges.py PYPROJECT LOCKED [--extra NAME ...]

For a component that declares ranges in its pyproject.toml instead of exact pins in a
requirements.txt (compliance: "fastapi>=0.140,<0.141"), the counterpart of
check_component_pins.py. PYPROJECT is the component's pyproject.toml at its locked
commit; LOCKED the stack's hash-pinned file (build/components/<name>.requirements.txt).
The requirements read are [build-system] requires, [project] dependencies and each
[project.optional-dependencies] extra named with --extra (the ones the image
installs). Every one of them must name a package the lock pins, at a version inside
its range.

It reads exactly what it understands and refuses the rest (exit 2), so a component
change it cannot judge is reviewed by hand: a requirement with extras ("x[y]"), an
environment marker, a URL, a wildcard ("==1.*") or a pre-release bound, and a locked
version that is not a plain release (digits and dots). The operators are ==, !=, <,
<=, >, >= and ~=.

Exit codes: 0 every requirement is met; 1 one is out of range or not locked; 2 a file
is malformed or holds something this check does not read.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_component_pins import PinError, locked_pins, norm  # noqa: E402

NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
CLAUSE = re.compile(r"\s*(==|!=|<=|>=|~=|<|>)\s*([0-9]+(?:\.[0-9]+)*)\s*")
RELEASE = re.compile(r"[0-9]+(?:\.[0-9]+)*")


class RangeError(Exception):
    """Something this check does not read exactly (exit 2)."""


def release(version: str) -> tuple[int, ...]:
    if not RELEASE.fullmatch(version):
        raise RangeError(f"{version!r} is not a plain release version")
    return tuple(int(p) for p in version.split("."))


def _cmp(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    width = max(len(a), len(b))
    a, b = a + (0,) * (width - len(a)), b + (0,) * (width - len(b))
    return (a > b) - (a < b)


def parse(requirement: str) -> tuple[str, list[tuple[str, tuple[int, ...]]], str]:
    """(normalised name, [(operator, version)], the specifier as written)."""
    if any(c in requirement for c in ";@[]*"):
        raise RangeError(f"requirement {requirement!r}: extras, markers, URLs and wildcards are "
                         "not read by this check")
    m = NAME.match(requirement.strip())
    if not m:
        raise RangeError(f"requirement {requirement!r} has no package name")
    name, rest = m.group(0), requirement.strip()[m.end():]
    clauses: list[tuple[str, tuple[int, ...]]] = []
    spec = rest.replace(" ", "")
    if rest.strip():
        for part in rest.split(","):
            c = CLAUSE.fullmatch(part)
            if not c:
                raise RangeError(f"requirement {requirement!r}: cannot read the clause {part!r}")
            clauses.append((c.group(1), release(c.group(2))))
    return norm(name), clauses, spec


def satisfies(version: tuple[int, ...], op: str, bound: tuple[int, ...]) -> bool:
    c = _cmp(version, bound)
    if op == "~=":
        if len(bound) < 2:
            raise RangeError("~= needs at least two release numbers")
        prefix = bound[:-1]
        return c >= 0 and version[:len(prefix)] == prefix
    return {"==": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0, ">": c > 0, ">=": c >= 0}[op]


def declared(pyproject: Path, extras: list[str]) -> list[tuple[str, str]]:
    """[(group, requirement)] in the order the groups are read."""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RangeError(f"cannot read {pyproject}: {exc}") from None
    out = [("build-system", r) for r in data.get("build-system", {}).get("requires", [])]
    project = data.get("project", {})
    out += [("dependencies", r) for r in project.get("dependencies", [])]
    optional = project.get("optional-dependencies", {})
    for extra in extras:
        if extra not in optional:
            raise RangeError(f"{pyproject} declares no extra {extra!r}")
        out += [(extra, r) for r in optional[extra]]
    if not all(isinstance(r, str) for _, r in out):
        raise RangeError(f"{pyproject}: a requirement is not a string")
    return out


def problems(requirements: list[tuple[str, str]], locked: dict[str, str]) -> list[str]:
    out = []
    for group, requirement in requirements:
        name, clauses, spec = parse(requirement)
        have = locked.get(name)
        if have is None:
            out.append(f"{name}: the component asks for {spec or 'any version'} ({group}), "
                       "the lock has none")
            continue
        version = release(have)
        if not all(satisfies(version, op, bound) for op, bound in clauses):
            out.append(f"{name}: the component asks for {spec} ({group}), the lock has {have}")
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="check_component_ranges.py")
    ap.add_argument("pyproject")
    ap.add_argument("locked")
    ap.add_argument("--extra", action="append", default=[])
    args = ap.parse_args(argv)
    try:
        locked = locked_pins(Path(args.locked))
        for name, version in locked.items():
            try:
                release(version)
            except RangeError:
                raise RangeError(f"the lock pins {name}=={version}, not a plain release") from None
        requirements = declared(Path(args.pyproject), args.extra)
        found = problems(requirements, locked)
    except (RangeError, PinError) as exc:
        print(f"check_component_ranges: {exc}", file=sys.stderr)
        return 2
    for p in found:
        print(f"check_component_ranges: {p}", file=sys.stderr)
    if found:
        return 1
    groups = ", ".join(dict.fromkeys(g for g, _ in requirements))
    print(f"check_component_ranges: {len(requirements)} declared requirements ({groups}) are met "
          f"by the lock ({len(locked)} locked packages)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
