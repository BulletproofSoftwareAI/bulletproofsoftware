#!/usr/bin/env python3
"""Write a hash-pinned requirements file for one component's venv.

Usage:
  lock_pypi.py RESOLVED.txt --cutoff YYYY-MM-DD [--python 3.14] > LOCKED.txt

RESOLVED.txt holds exact "name==version" lines, the resolution of the
component's requirements on the stack's Python (for example the output of
`uv pip compile --python-version 3.14 --exclude-newer <cutoff+1> --only-binary :all:`
for each architecture; both must agree). For every pin this script reads the
PyPI JSON API and keeps the wheels pip may choose on the role images: CPython
3.14 (cp314, abi3 or py3-none), Linux glibc (manylinux) or any platform, for
aarch64 and x86_64. It refuses a version with no such wheel for either
architecture, and any wheel uploaded after the cutoff (the 14-day cooldown).
Each output line is "name==version" with one --hash=sha256 per kept wheel, and a
comment naming the wheel each architecture gets.

pip then installs with --require-hashes --only-binary=:all: --no-deps, so every
download in the image build is pinned by version and SHA-256 per architecture.

Exit codes: 0 written; 1 a pin has no usable wheel or breaks the cooldown;
2 usage or network error.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.request

ARCHES = ("aarch64", "x86_64")
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9._+!-]+)$")


class LockError(Exception):
    pass


def normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def wheel_tags(filename: str) -> tuple[set[str], set[str], set[str]]:
    """(python tags, abi tags, platform tags) of a wheel filename."""
    if not filename.endswith(".whl"):
        raise ValueError(f"not a wheel: {filename}")
    parts = filename[:-4].split("-")
    if len(parts) not in (5, 6):
        raise ValueError(f"malformed wheel name: {filename}")
    py, abi, plat = parts[-3], parts[-2], parts[-1]
    return set(py.split(".")), set(abi.split(".")), set(plat.split("."))


def wheel_arches(filename: str, python: str = "3.14") -> set[str]:
    """The architectures (of ARCHES) on which pip may install this wheel for CPython ``python``."""
    major, minor = python.split(".")
    cp = f"cp{major}{minor}"
    pys, abis, plats = wheel_tags(filename)

    def compatible(py: str, abi: str) -> bool:
        if py == cp:
            return abi in (cp, "abi3", "none")
        stable = re.fullmatch(rf"cp{major}(\d+)", py)
        if stable and abi == "abi3":
            return int(stable.group(1)) <= int(minor)
        return py in (f"py{major}", f"py{major}{minor}") and abi == "none"

    if not any(compatible(p, a) for p in pys for a in abis):
        return set()
    out: set[str] = set()
    for plat in plats:
        if plat == "any":
            out |= set(ARCHES)
            continue
        m = re.fullmatch(r"(manylinux(?:_\d+_\d+|1|2010|2014))_(aarch64|x86_64)", plat)
        if m:
            out.add(m.group(2))
    return out


def select(name: str, version: str, files: list[dict], cutoff: dt.datetime,
           python: str = "3.14") -> tuple[list[str], dict[str, str]]:
    """The sha256 of every usable wheel, and one example wheel per architecture."""
    hashes: list[str] = []
    per_arch: dict[str, str] = {}
    for f in files:
        fn = f["filename"]
        if not fn.endswith(".whl") or f.get("yanked"):
            continue
        arches = wheel_arches(fn, python)
        if not arches:
            continue
        uploaded = dt.datetime.fromisoformat(f["upload_time_iso_8601"].replace("Z", "+00:00"))
        if uploaded > cutoff:
            raise LockError(f"{name}=={version}: {fn} was uploaded {uploaded:%Y-%m-%d}, "
                            f"after the cutoff {cutoff:%Y-%m-%d}")
        hashes.append(f["digests"]["sha256"])
        for a in arches:
            per_arch.setdefault(a, fn)
    missing = [a for a in ARCHES if a not in per_arch]
    if missing:
        raise LockError(f"{name}=={version}: no CPython {python} wheel for {', '.join(missing)}")
    return sorted(set(hashes)), per_arch


def fetch(name: str, version: str) -> list[dict]:
    url = f"https://pypi.org/pypi/{normalise(name)}/{version}/json"
    with urllib.request.urlopen(urllib.request.Request(url), timeout=60) as resp:
        return json.load(resp)["urls"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("resolved")
    ap.add_argument("--cutoff", required=True, help="last allowed upload day (UTC), YYYY-MM-DD")
    ap.add_argument("--python", default="3.14")
    args = ap.parse_args(argv)
    cutoff = dt.datetime.fromisoformat(args.cutoff).replace(
        hour=23, minute=59, second=59, tzinfo=dt.timezone.utc)
    pins = []
    for line in open(args.resolved, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = PIN.match(line)
        if not m:
            print(f"error: not an exact pin: {line!r}", file=sys.stderr)
            return 2
        pins.append((normalise(m.group(1)), m.group(2)))
    out = []
    try:
        for name, version in sorted(pins):
            try:
                files = fetch(name, version)
            except OSError as exc:
                print(f"error: PyPI lookup for {name}=={version} failed: {exc}", file=sys.stderr)
                return 2
            hashes, per_arch = select(name, version, files, cutoff, args.python)
            out.append(f"# {name}: " + "; ".join(f"{a} {per_arch[a]}" for a in ARCHES))
            out.append(f"{name}=={version} \\\n" + " \\\n".join(
                f"    --hash=sha256:{h}" for h in hashes))
    except LockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
