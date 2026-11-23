#!/usr/bin/env python3
"""Write a hash-pinned requirements file for one component's venv.

Usage:
  lock_pypi.py RESOLVED.txt --cutoff YYYY-MM-DD [--python 3.14]
               [--record RECORD.json [--locked-on YYYY-MM-DD]] > LOCKED.txt
  lock_pypi.py --verify LOCKED.txt RECORD.json

--record also writes the wheel record (bp-wheel-record/1): every kept wheel's file
name, SHA-256, PyPI upload time and architectures, with the cutoff and the lock
date. --verify checks a lock against its record offline (verify_record): the
hashes are exactly the recorded wheels, each wheel is that package and version and
installable for its recorded architectures, each was uploaded on or before the
cutoff, and the cutoff is at least 14 days before the lock date. Exit 0 or 1.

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
from pathlib import Path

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


def parse_time(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def cutoff_end(day: str) -> dt.datetime:
    """The last instant (UTC) of the cutoff day YYYY-MM-DD."""
    return dt.datetime.fromisoformat(day).replace(hour=23, minute=59, second=59,
                                                   tzinfo=dt.timezone.utc)


def selected_wheels(name: str, version: str, files: list[dict], cutoff: dt.datetime,
                    python: str = "3.14") -> list[dict]:
    """Every wheel pip may install on the role images, in PyPI's order, as the records
    --record writes: name, version, filename, sha256, upload time and architectures.
    LockError for a wheel uploaded after the cutoff or an architecture with no wheel."""
    out: list[dict] = []
    for f in files:
        fn = f["filename"]
        if not fn.endswith(".whl") or f.get("yanked"):
            continue
        arches = wheel_arches(fn, python)
        if not arches:
            continue
        uploaded = parse_time(f["upload_time_iso_8601"])
        if uploaded > cutoff:
            raise LockError(f"{name}=={version}: {fn} was uploaded {uploaded:%Y-%m-%d}, "
                            f"after the cutoff {cutoff:%Y-%m-%d}")
        out.append({"name": name, "version": version, "filename": fn,
                    "sha256": f["digests"]["sha256"], "uploaded": f["upload_time_iso_8601"],
                    "arches": [a for a in ARCHES if a in arches]})
    missing = [a for a in ARCHES if not any(a in w["arches"] for w in out)]
    if missing:
        raise LockError(f"{name}=={version}: no CPython {python} wheel for {', '.join(missing)}")
    return out


def select(name: str, version: str, files: list[dict], cutoff: dt.datetime,
           python: str = "3.14") -> tuple[list[str], dict[str, str]]:
    """The sha256 of every usable wheel, and one example wheel per architecture."""
    wheels = selected_wheels(name, version, files, cutoff, python)
    per_arch: dict[str, str] = {}
    for w in wheels:
        for a in w["arches"]:
            per_arch.setdefault(a, w["filename"])
    return sorted({w["sha256"] for w in wheels}), per_arch


# --- the wheel record (bp-wheel-record/1) ----------------------------------------------

RECORD_SCHEMA = "bp-wheel-record/1"
COOLDOWN_DAYS = 14
LOCKED_PIN = re.compile(r"^([a-z0-9][a-z0-9-]*)==(\S+)")
LOCKED_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")
SHA256 = re.compile(r"[0-9a-f]{64}")


def locked_hashes(path: str) -> dict[str, tuple[str, set[str]]]:
    """Per package of a file this script wrote: its version and its set of hashes."""
    out: dict[str, tuple[str, set[str]]] = {}
    current = None
    for line in Path(path).read_text(encoding="utf-8").split("\n"):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = LOCKED_PIN.match(line)
        if m:
            current = normalise(m.group(1))
            out[current] = (m.group(2), set())
        for h in LOCKED_HASH.findall(line):
            if current is None:
                raise LockError(f"{path}: a hash before any pin")
            out[current][1].add(h)
    return out


def verify_record(locked_path, record_path, python: str | None = None) -> list[str]:
    """Every problem between a hash-pinned lock and its wheel record, offline.

    The record (written by --record from PyPI's JSON) lists each wheel the lock allows:
    name, version, filename, sha256, upload time and architectures. It must hold, for
    every locked package and version, exactly the locked hashes; each wheel's file name
    must be that package and version and installable on the record's CPython for exactly
    the recorded architectures; each upload must be on or before the cutoff, the cutoff
    at least COOLDOWN_DAYS before the lock date, and every architecture covered.
    """
    problems: list[str] = []
    try:
        record = json.loads(Path(record_path).read_text(encoding="utf-8"))
        locked = locked_hashes(str(locked_path))
        cutoff_day = dt.date.fromisoformat(record["cutoff"])
        locked_on = dt.date.fromisoformat(record["locked_on"])
        python = python or record["python"]
        wheels = record["wheels"]
        if record.get("schema") != RECORD_SCHEMA or not isinstance(wheels, list):
            raise ValueError("not a bp-wheel-record/1")
    except (OSError, ValueError, KeyError, TypeError, LockError) as exc:
        return [f"the record or the lock cannot be read: {exc}"]
    if (locked_on - cutoff_day).days < COOLDOWN_DAYS:
        problems.append(f"the cutoff {cutoff_day} is less than {COOLDOWN_DAYS} days before the "
                        f"lock date {locked_on}")
    cutoff = cutoff_end(cutoff_day.isoformat())
    by_package: dict[str, list[dict]] = {}
    for w in wheels:
        try:
            name, version, fn = normalise(w["name"]), w["version"], w["filename"]
            sha, uploaded, arches = w["sha256"], parse_time(w["uploaded"]), w["arches"]
            parts = fn[:-4].split("-") if fn.endswith(".whl") else []
            tags = wheel_arches(fn, python)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            problems.append(f"a malformed wheel entry: {exc}")
            continue
        label = f"{name}=={version}"
        if not isinstance(sha, str) or not SHA256.fullmatch(sha):
            problems.append(f"{label}: {fn} has no SHA-256")
        if len(parts) < 5 or normalise(parts[0]) != name or parts[1] != version:
            problems.append(f"{name}: {fn} is not {label}")
        if not tags:
            problems.append(f"{label}: {fn} is not installable on CPython {python} for any of "
                            f"{', '.join(ARCHES)}")
        elif sorted(tags) != sorted(arches):
            problems.append(f"{label}: {fn} records architectures {sorted(arches)}, its tags give "
                            f"{sorted(tags)}")
        if uploaded > cutoff:
            problems.append(f"{label}: {fn} was uploaded {uploaded:%Y-%m-%d}, after the cutoff "
                            f"{cutoff_day}")
        by_package.setdefault(name, []).append(w)
    for name, (version, hashes) in sorted(locked.items()):
        recorded = [w for w in by_package.get(name, []) if w.get("version") == version]
        label = f"{name}=={version}"
        if {w.get("sha256") for w in recorded} != hashes or len(recorded) != len(hashes):
            problems.append(f"{label}: locked hashes and recorded wheels differ")
            continue
        for a in ARCHES:
            if not any(a in w.get("arches", []) for w in recorded):
                problems.append(f"{label}: no recorded wheel for {a}")
    for name in sorted(set(by_package) - set(locked)):
        problems.append(f"{name}: recorded but not locked")
    return problems


def verify_main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: lock_pypi.py --verify LOCKED.txt RECORD.json", file=sys.stderr)
        return 2
    problems = verify_record(argv[0], argv[1])
    for p in problems:
        print(f"lock_pypi: {p}", file=sys.stderr)
    if problems:
        return 1
    record = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    print(f"lock_pypi: {len(locked_hashes(argv[0]))} packages, {len(record['wheels'])} wheels, "
          f"every one uploaded on or before {record['cutoff']}, {COOLDOWN_DAYS}+ days before the "
          f"lock date {record['locked_on']}")
    return 0


def fetch(name: str, version: str) -> list[dict]:
    url = f"https://pypi.org/pypi/{normalise(name)}/{version}/json"
    with urllib.request.urlopen(urllib.request.Request(url), timeout=60) as resp:
        return json.load(resp)["urls"]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--verify"]:
        return verify_main(argv[1:])
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("resolved")
    ap.add_argument("--cutoff", required=True, help="last allowed upload day (UTC), YYYY-MM-DD")
    ap.add_argument("--python", default="3.14")
    ap.add_argument("--record", help="also write the wheel record (bp-wheel-record/1) here")
    ap.add_argument("--locked-on", help="the lock date the record names, YYYY-MM-DD "
                                        "(default: today, UTC)")
    args = ap.parse_args(argv)
    cutoff = cutoff_end(args.cutoff)
    locked_on = args.locked_on or dt.datetime.now(dt.timezone.utc).date().isoformat()
    record: list[dict] = []
    pins = []
    for line in Path(args.resolved).read_text(encoding="utf-8").split("\n"):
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
            record += selected_wheels(name, version, files, cutoff, args.python)
            out.append(f"# {name}: " + "; ".join(f"{a} {per_arch[a]}" for a in ARCHES))
            out.append(f"{name}=={version} \\\n" + " \\\n".join(
                f"    --hash=sha256:{h}" for h in hashes))
    except LockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("\n".join(out))
    if args.record:
        doc = {"schema": RECORD_SCHEMA, "python": args.python, "cutoff": args.cutoff,
               "locked_on": locked_on, "source": "https://pypi.org/pypi/<name>/<version>/json",
               "wheels": sorted(record, key=lambda w: (w["name"], w["filename"]))}
        with open(args.record, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
