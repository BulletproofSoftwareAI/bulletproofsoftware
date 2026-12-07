#!/usr/bin/env python3
"""The 14-day cooldown for a Node component's npm packages: record it, then verify it offline.

Usage:
  check_npm_cooldown.py record PACKAGE_LOCK CUTOFF OUT [--omit-dev]
      (by hand, when the component's package-lock.json changes; it needs the network)
  check_npm_cooldown.py verify PACKAGE_LOCK RECORD [--now YYYY-MM-DD] [--omit-dev]
      (offline: in tests/build and in the image's builder stage, before `npm ci`)

PACKAGE_LOCK is a component's package-lock.json, lockfileVersion 2 or 3. Every package
it locks (every "node_modules/..." entry; with --omit-dev, those not marked "dev") must
be an exact version, downloaded as the registry's own tarball
(https://registry.npmjs.org/<name>/-/<basename>-<version>.tgz) and pinned by a sha512
integrity. A link, a git or file dependency, another registry, a tarball URL that names
another package or version, and a bundled package (inBundle, no download of its own) are
refused: none of them can be dated by the registry.

record asks https://registry.npmjs.org/<name> (the full packument) for each package:
the time the version was published ("time") and the integrity the registry serves for it
("versions.<v>.dist.integrity"), which must equal the lock's. It writes OUT: a first line
"cutoff=<CUTOFF>", a second "scope=all" (or "scope=production" with --omit-dev), then one
"<name> <version> <YYYY-MM-DDTHH:MM:SSZ> <integrity>" line per package, sorted. It exits
1, after writing OUT, if any version was published after CUTOFF (YYYY-MM-DD, end of day
UTC), if a lookup failed or the registry's integrity differs.

verify needs no network: the record must list exactly the lock's packages (by the
record's scope) with the same integrity, each published on or before the record's
cutoff, and the cutoff must be at least 14 days before --now (default: today, UTC). npm
then checks every downloaded tarball against the same integrity, so what is installed is
what was dated.

The owner's exceptions: verify accepts a package published after the cutoff only when it is
an entry of EXCEPTIONS below (one exact name and version, the integrity the owner ruled on,
and the ruling's own words) and the record names it with an exception line, after the scope
line, that matches the entry character for character:
  exception=<name> <version> ruling=<who>-<YYYY-MM-DD> fixes=<CVE>,<CVE>,...
record never writes one: it is added by hand after a record run that reports the package
as younger than the cutoff. Any other exception line, an exception line for a package the
lock does not have younger than the cutoff, a lock integrity other than the ruled one, and
a young package without its exception line are each refused. The one entry today is the
owner's ruling of 2026-12-07: npm cross-spawn 7.1.1 (published 2026-11-28T23:09:49Z), which
fixes CVE-2026-137197 (HIGH), CVE-2026-137198 (HIGH) and CVE-2026-137199 (CRITICAL).

Exit codes: 0 every package cooled and recorded; 1 a package is younger than the cutoff,
a lookup failed, or (verify) the lock and the record differ; 2 usage, a malformed lock
or a malformed record.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REGISTRY = "https://registry.npmjs.org/"
COOLDOWN_DAYS = 14
# npm's rules for a package name: lower case, URL-safe, an optional @scope.
NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
# An exact semver version (no ranges, tags or URLs).
VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
INTEGRITY = re.compile(r"^sha512-[A-Za-z0-9+/]{86}==$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
SCOPES = {False: "all", True: "production"}
EXCEPTION = "exception="
# (name, version) -> (the integrity ruled on, the ruling as the record's exception line names
# it). Each entry is one owner's ruling; nothing else younger than the cutoff passes verify.
EXCEPTIONS: dict[tuple[str, str], tuple[str, str]] = {
    # The owner, 2026-12-07: memory v1.1.30's server overrides cross-spawn 7.0.6 -> 7.1.1.
    ("cross-spawn", "7.1.1"): (
        "sha512-5C1f5EJPk6MZcJQRmWrfv8T5Vo+9H/OIZTOJdrTAZlmQDeMdmZxMQD6IHJMkvmF253SajbDvJ8UHJy3xjj9tyA==",
        "ruling=owner-2026-12-07 fixes=CVE-2026-137197,CVE-2026-137198,CVE-2026-137199"),
}


class LockError(Exception):
    """The lock or the record cannot be read as such (exit 2)."""


@dataclass(frozen=True, order=True)
class Entry:
    name: str
    version: str
    integrity: str
    dev: bool


def tarball_url(name: str, version: str) -> str:
    return f"{REGISTRY}{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"


def entries(doc, omit_dev: bool = False) -> list[Entry]:
    """Every package the lock installs, sorted and without duplicates; LockError says why
    the lock is refused."""
    if not isinstance(doc, dict):
        raise LockError("not a package-lock.json document")
    if doc.get("lockfileVersion") not in (2, 3):
        raise LockError(f"need lockfileVersion 2 or 3, got {doc.get('lockfileVersion')!r}")
    packages = doc.get("packages")
    if not isinstance(packages, dict) or not packages:
        raise LockError("the lock has no packages section")
    found: dict[tuple[str, str], Entry] = {}
    for key, spec in packages.items():
        if key == "":
            continue  # the component itself
        if not key.startswith("node_modules/") or not isinstance(spec, dict):
            raise LockError(f"{key}: not under node_modules/")
        name = spec.get("name") or key.rsplit("node_modules/", 1)[1]
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise LockError(f"{key}: {name!r} is not a valid package name")
        if spec.get("link"):
            raise LockError(f"{key}: a link to a folder, not a registry package")
        if spec.get("inBundle"):
            raise LockError(f"{key}: bundled inside another package, with no download of its own")
        version = spec.get("version")
        if not isinstance(version, str) or not version:
            raise LockError(f"{key}: no version")
        if not VERSION.fullmatch(version):
            raise LockError(f"{key}: {version!r} is not an exact version")
        integrity = spec.get("integrity")
        if not isinstance(integrity, str) or not INTEGRITY.fullmatch(integrity):
            raise LockError(f"{key}: no sha512 integrity")
        resolved = spec.get("resolved")
        if not isinstance(resolved, str) or not resolved.startswith(REGISTRY) \
                or not resolved.endswith(".tgz") or "/-/" not in resolved:
            raise LockError(f"{key}: {resolved!r} is not a tarball on {REGISTRY}")
        if resolved != tarball_url(name, version):
            path_name = resolved[len(REGISTRY):].split("/-/", 1)[0]
            what = "another package" if path_name != name else "another version"
            raise LockError(f"{key}: the tarball {resolved} names {what}")
        dev = bool(spec.get("dev"))
        if omit_dev and dev:
            continue
        entry = Entry(name, version, integrity, dev)
        before = found.get((name, version))
        if before is not None and before.integrity != integrity:
            raise LockError(f"{key}: {name} {version} is locked twice with different integrity")
        if before is None or (before.dev and not dev):
            found[(name, version)] = entry
    return sorted(found.values())


# --- record ------------------------------------------------------------------------


def packument_url(name: str) -> str:
    return REGISTRY + urllib.parse.quote(name, safe="@")


def fetch_packument(name: str) -> dict:
    req = urllib.request.Request(packument_url(name), headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.load(resp)


def published(doc: dict, entry: Entry) -> dt.datetime:
    """When the registry says ``entry`` was published; ValueError if it does not confirm it."""
    version = (doc.get("versions") or {}).get(entry.version)
    when = (doc.get("time") or {}).get(entry.version)
    if not isinstance(version, dict) or not isinstance(when, str):
        raise ValueError("the registry lists no such version")
    served = (version.get("dist") or {}).get("integrity")
    if served != entry.integrity:
        raise ValueError(f"the registry serves integrity {str(served)[:11]}..., the lock "
                         f"pins {entry.integrity[:11]}...")
    return dt.datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def end_of_day(day: str) -> dt.datetime:
    return dt.datetime.combine(dt.date.fromisoformat(day), dt.time.max, dt.timezone.utc)


def record(lock_path: Path, cutoff_s: str, out: Path, omit_dev: bool) -> int:
    pkgs = entries(json.loads(lock_path.read_text(encoding="utf-8")), omit_dev)
    cutoff = end_of_day(cutoff_s)
    lines, young, failed = [], [], []
    cache: dict[str, dict] = {}
    for entry in pkgs:
        try:
            if entry.name not in cache:
                cache[entry.name] = fetch_packument(entry.name)
            when = published(cache[entry.name], entry)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            failed.append(f"{entry.name} {entry.version}: {exc}")
            continue
        stamp = when.strftime(STAMP)
        lines.append(f"{entry.name} {entry.version} {stamp} {entry.integrity}")
        if when > cutoff:
            young.append(f"{entry.name} {entry.version} published {stamp}")
    out.write_text(f"cutoff={cutoff_s}\nscope={SCOPES[omit_dev]}\n"
                   + "".join(f"{line}\n" for line in lines), encoding="utf-8")
    for item in failed:
        print(f"check_npm_cooldown: lookup failed: {item}", file=sys.stderr)
    for item in young:
        print(f"check_npm_cooldown: younger than {cutoff_s}: {item}", file=sys.stderr)
    print(f"check_npm_cooldown: {len(lines)} of {len(pkgs)} packages recorded in {out}; "
          f"{len(young)} younger than {cutoff_s}")
    return 1 if young or failed else 0


# --- verify ------------------------------------------------------------------------


def verify(doc, text: str, now: dt.date, omit_dev: bool = False) -> list[str]:
    """Every difference between the lock and the record; [] when the record covers the
    lock exactly and is cooled. LockError for a lock that cannot be read."""
    pkgs = entries(doc, omit_dev)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    problems: list[str] = []
    if not lines or not lines[0].startswith("cutoff=") or not DATE.fullmatch(lines[0][7:]):
        return ["the record must start with cutoff=YYYY-MM-DD"]
    cutoff_s = lines[0][7:]
    if len(lines) < 2 or lines[1] not in ("scope=all", "scope=production"):
        return ["the record's second line must be scope=all or scope=production"]
    scope = lines[1][6:]
    if scope != SCOPES[omit_dev]:
        problems.append(f"the record covers scope {scope}, the check asks for {SCOPES[omit_dev]}")
    if dt.date.fromisoformat(cutoff_s) > now - dt.timedelta(days=COOLDOWN_DAYS):
        problems.append(f"the cutoff {cutoff_s} is less than {COOLDOWN_DAYS} days before "
                        f"{now.isoformat()}: the record is not cooled yet")
    cutoff = end_of_day(cutoff_s)
    recorded: dict[tuple[str, str], tuple[dt.datetime, str]] = {}
    excepted: set[tuple[str, str]] = set()
    for line in lines[2:]:
        if line.startswith(EXCEPTION):
            parts = line[len(EXCEPTION):].split(" ", 2)
            key = (parts[0], parts[1]) if len(parts) == 3 else None
            if key not in EXCEPTIONS or parts[2] != EXCEPTIONS[key][1]:
                problems.append(f"the record's {line[:160]!r} is not an exception the owner ruled")
            else:
                excepted.add(key)
            continue
        parts = line.split()
        try:
            if len(parts) != 4 or not NAME.fullmatch(parts[0]) or not VERSION.fullmatch(parts[1]):
                raise ValueError
            when = dt.datetime.strptime(parts[2], STAMP).replace(tzinfo=dt.timezone.utc)
        except ValueError:
            problems.append(f"malformed record line: {line[:120]!r}")
            continue
        recorded[(parts[0], parts[1])] = (when, parts[3])
    locked = {(e.name, e.version): e for e in pkgs}
    used: set[tuple[str, str]] = set()
    for key, entry in locked.items():
        if key not in recorded:
            problems.append(f"{entry.name} {entry.version} is locked but not in the record")
            continue
        when, integrity = recorded[key]
        if integrity != entry.integrity:
            problems.append(f"{entry.name} {entry.version}: the lock's integrity differs from "
                            f"the record")
        if when > cutoff:
            if key in excepted and entry.integrity == EXCEPTIONS[key][0]:
                used.add(key)
                continue
            problems.append(f"{entry.name} {entry.version} was published {when.strftime(STAMP)}, "
                            f"after the cutoff {cutoff_s}"
                            + (": not the integrity the owner's exception names"
                               if key in excepted else ""))
    for name, version in sorted(excepted - used):
        problems.append(f"the record's exception for {name} {version} covers no locked package "
                        f"published after the cutoff {cutoff_s}")
    for name, version in sorted(set(recorded) - set(locked)):
        problems.append(f"{name} {version} is in the record but not locked")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="check_npm_cooldown", allow_abbrev=False,
                                 description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    rec = sub.add_parser("record", allow_abbrev=False)
    rec.add_argument("lock")
    rec.add_argument("cutoff")
    rec.add_argument("out")
    rec.add_argument("--omit-dev", action="store_true")
    ver = sub.add_parser("verify", allow_abbrev=False)
    ver.add_argument("lock")
    ver.add_argument("record")
    ver.add_argument("--now", default=None)
    ver.add_argument("--omit-dev", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    try:
        if args.mode == "record":
            if not DATE.fullmatch(args.cutoff):
                raise LockError(f"CUTOFF must be YYYY-MM-DD, got {args.cutoff!r}")
            return record(Path(args.lock), args.cutoff, Path(args.out), args.omit_dev)
        if args.now is not None and not DATE.fullmatch(args.now):
            raise LockError(f"--now must be YYYY-MM-DD, got {args.now!r}")
        now = dt.date.fromisoformat(args.now) if args.now else \
            dt.datetime.now(dt.timezone.utc).date()
        doc = json.loads(Path(args.lock).read_text(encoding="utf-8"))
        text = Path(args.record).read_text(encoding="utf-8")
        problems = verify(doc, text, now, args.omit_dev)
    except (OSError, ValueError, LockError) as exc:
        print(f"check_npm_cooldown: {exc}", file=sys.stderr)
        return 2
    if problems:
        for problem in problems:
            print(f"check_npm_cooldown: {problem}", file=sys.stderr)
        return 1
    cutoff = text.splitlines()[0][7:]
    excepted = [ln[len(EXCEPTION):] for ln in text.splitlines() if ln.startswith(EXCEPTION)]
    print(f"check_npm_cooldown: {len(entries(doc, args.omit_dev))} locked packages, all in the "
          f"record, published on or before {cutoff}"
          + "".join(f"; except under the owner's exception: {ex}" for ex in excepted))
    return 0


if __name__ == "__main__":
    sys.exit(main())
