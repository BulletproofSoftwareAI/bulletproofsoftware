#!/usr/bin/env python3
"""Check, inside the Caddy build, that every compiled Go module is cooled.

Usage (in images/front/Dockerfile's builder stage, after `go build`):
  check_go_published.py RECORD BUILDINFO MODCACHE

RECORD is build/caddy/modules.published, written by build/check_go_cooldown.py:
a first line "cutoff=<YYYY-MM-DD>", then any owner's exception lines (below), then
one "<module> <version> <YYYY-MM-DDTHH:MM:SSZ>" line per module. BUILDINFO is `go version -m` of the
built binary. MODCACHE is the module cache's download directory
($GOMODCACHE/cache/download), where `go mod download` left each module's .info
file as proxy.golang.org served it.

The build fails (exit 1) unless:
- the cutoff is at least 14 days (in UTC dates) before this build, and every
  recorded publish time is on or before the end of the cutoff day;
- BUILDINFO lists at least one dep, none replaced (no "=>" line), and every dep
  (path and version) is in RECORD;
- for every dep, the module proxy's .info names that version, dates it exactly
  as RECORD does, and dates it at least 14 days (1209600 s) before this build.

So the dates are not taken on trust from the repository: they are compared with
what the module proxy served this build. tests/build checks the same record
offline; this is the check that runs when an image is built.

The owner's exceptions: a module published after the cutoff is accepted only when it is
an entry of EXCEPTIONS below (one exact module and version, and the ruling's own words)
and the record names it, right after the cutoff line, with an exception line that matches
the entry character for character, its ruling and its fixes both present:
  exception=<module> <version> ruling=<who>-<YYYY-MM-DD> fixes=<CVE>,<CVE>,...
(the form of build/check_npm_cooldown.py's exceptions). check_go_cooldown.py never
writes one: it is added by hand after a record run that reports the module as younger
than the cutoff. An excepted module skips the 14-day check at build time; the module
proxy must still date it exactly as recorded. An exception line without its ruling or
its fixes, one the owner did not rule, one for a module the record does not list as
younger than the cutoff, and a young module without its exception line are each refused.
The one entry today is the owner's ruling of 2026-12-18 ("Fix the problem", v1.0.5):
golang.org/x/net v0.64.0 (published 2026-12-08T21:49:24Z), which fixes CVE-2026-97044
and CVE-2026-97047 (HIGH) in v0.62.0.

Exit codes: 0 every compiled module checked; 1 a check failed; 2 usage, or a
malformed record or build info.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

COOLDOWN = dt.timedelta(days=14)
CUTOFF_LINE = re.compile(r"^cutoff=(\d{4}-\d{2}-\d{2})$")
ROW = re.compile(r"^(\S+) (v\S+) (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)$")
EXCEPTION = "exception="
# (module, version) -> the ruling as the record's exception line names it. Each entry is one
# owner's ruling; nothing else younger than the cutoff passes.
EXCEPTIONS: dict[tuple[str, str], str] = {
    # The owner, 2026-12-18: x/net v0.64.0 fixes CVE-2026-97044 and CVE-2026-97047 (HIGH) in
    # Caddy's v0.62.0; it is cooled only from 2026-12-22.
    ("golang.org/x/net", "v0.64.0"): "ruling=owner-2026-12-18 fixes=CVE-2026-97044,CVE-2026-97047",
}


def escape(path: str) -> str:
    """The module proxy's case encoding: an upper-case letter becomes !lower
    (the same rule as check_go_cooldown.escape; tests/build checks they agree)."""
    return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), path)


def utc(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def read_record(text: str) -> tuple[dt.date, dict[tuple[str, str], dt.datetime], list[str]]:
    """The cutoff, {(module, version): publish time} and the exception lines (without their
    "exception=" prefix, unchecked); ValueError if malformed."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or not CUTOFF_LINE.match(lines[0]):
        raise ValueError("modules.published must start with cutoff=YYYY-MM-DD")
    cutoff = dt.date.fromisoformat(CUTOFF_LINE.match(lines[0])[1])
    exceptions: list[str] = []
    body = lines[1:]
    while body and body[0].startswith(EXCEPTION):
        exceptions.append(body.pop(0)[len(EXCEPTION):])
    rows: dict[tuple[str, str], dt.datetime] = {}
    for line in body:
        if line.startswith(EXCEPTION):
            raise ValueError(f"an exception line must come right after the cutoff line: {line!r}")
        m = ROW.match(line)
        if not m:
            raise ValueError(f"cannot read modules.published line {line!r}")
        if (m[1], m[2]) in rows:
            raise ValueError(f"modules.published lists {m[1]} {m[2]} twice")
        rows[(m[1], m[2])] = utc(m[3])
    if not rows:
        raise ValueError("modules.published records no module")
    return cutoff, rows, exceptions


def ruled_exceptions(exceptions: list[str], rows: dict[tuple[str, str], dt.datetime],
                     end_of_cutoff: dt.datetime) -> tuple[set[tuple[str, str]], list[str]]:
    """The (module, version) the record's exception lines admit, and the problems: a line
    without its ruling or fixes, one the owner did not rule (EXCEPTIONS, exactly), a second
    line for the same module, and one for a module the record does not list as younger
    than the cutoff."""
    admitted: set[tuple[str, str]] = set()
    problems: list[str] = []
    for line in exceptions:
        parts = line.split(" ", 2)
        shown = f"exception={line}"[:200]
        if len(parts) < 3 or not parts[2]:
            problems.append(f"the record's {shown!r} needs the owner's ruling and the fixes")
            continue
        key, words = (parts[0], parts[1]), parts[2].split(" ")
        if not any(w.startswith("ruling=") for w in words):
            problems.append(f"the record's {shown!r} needs the owner's ruling (ruling=)")
        elif not any(w.startswith("fixes=") for w in words):
            problems.append(f"the record's {shown!r} needs the CVEs it fixes (fixes=)")
        elif EXCEPTIONS.get(key) != parts[2]:
            problems.append(f"the record's {shown!r} is not an exception the owner ruled")
        elif key in admitted:
            problems.append(f"the record names the exception for {key[0]} {key[1]} twice")
        elif key not in rows or rows[key] <= end_of_cutoff:
            problems.append(f"the record's exception for {key[0]} {key[1]} covers no module it "
                            f"lists as published after the cutoff")
        else:
            admitted.add(key)
    return admitted, problems


def read_deps(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The (path, version) of every dep line, and every replacement line. go
    version -m separates fields with tabs and none holds whitespace; a dep or =>
    line in any other shape is malformed (ValueError), never skipped."""
    deps, replaced = [], []
    for line in text.splitlines():
        words = line.split()
        if not words or words[0] not in ("dep", "=>"):
            continue
        fields = line.strip().split("\t")
        if fields != words or len(fields) < 3:
            raise ValueError(f"cannot read build info line {line!r}")
        if fields[0] == "dep":
            deps.append((fields[1], fields[2]))
        else:
            replaced.append(line.strip())
    return deps, replaced


def check(record: str, buildinfo: str, modcache: Path, now: dt.datetime) -> tuple[int, list[str]]:
    """(number of deps, problems). ValueError if the record or build info is malformed."""
    cutoff, rows, exceptions = read_record(record)
    deps, replaced = read_deps(buildinfo)
    problems: list[str] = []
    if cutoff > now.date() - COOLDOWN:
        problems.append(f"the cutoff {cutoff} is less than 14 days before this build "
                        f"({now.date()}): the record is not cooled yet")
    end_of_cutoff = dt.datetime.combine(cutoff, dt.time(23, 59, 59), dt.timezone.utc)
    excepted, exception_problems = ruled_exceptions(exceptions, rows, end_of_cutoff)
    problems += exception_problems
    for (mod, ver), when in rows.items():
        if when > end_of_cutoff and (mod, ver) not in excepted:
            problems.append(f"{mod} {ver}: recorded as published {when:%Y-%m-%dT%H:%M:%SZ}, "
                            f"after the cutoff {cutoff}")
    problems += [f"a replaced module: {line}" for line in replaced]
    if not deps:
        problems.append("no dep lines in go version -m")
    for mod, ver in deps:
        if (mod, ver) not in rows:
            problems.append(f"not in modules.published: {mod} {ver}")
            continue
        info_file = modcache / escape(mod) / "@v" / f"{escape(ver)}.info"
        try:
            info = json.loads(info_file.read_text(encoding="utf-8"))
            served, when = info["Version"], utc(info["Time"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            problems.append(f"{mod} {ver}: cannot read the module proxy's {info_file}: {exc}")
            continue
        if served != ver:
            problems.append(f"{mod} {ver}: the module proxy's .info is for {served}")
        elif when.replace(microsecond=0) != rows[(mod, ver)]:
            problems.append(f"{mod} {ver}: the module proxy dates it {when:%Y-%m-%dT%H:%M:%SZ}, "
                            f"modules.published says {rows[(mod, ver)]:%Y-%m-%dT%H:%M:%SZ}")
        elif when + COOLDOWN > now and (mod, ver) not in excepted:
            problems.append(f"{mod} {ver}: published {when:%Y-%m-%dT%H:%M:%SZ}, "
                            f"less than 14 days before this build")
    return len(deps), problems


def main(argv: list[str], now: dt.datetime | None = None) -> int:
    if len(argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    record, buildinfo, modcache = Path(argv[0]), Path(argv[1]), Path(argv[2])
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        n, problems = check(record.read_text(encoding="utf-8"), buildinfo.read_text(encoding="utf-8"),
                            modcache, now)
    except (OSError, ValueError) as exc:
        print(f"check_go_published: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"check_go_published: {problem}", file=sys.stderr)
    if problems:
        print(f"check_go_published: {len(problems)} problems; the built caddy is not cooled as recorded",
              file=sys.stderr)
        return 1
    excepted = [line[len(EXCEPTION):] for line in record.read_text(encoding="utf-8").splitlines()
                if line.startswith(EXCEPTION)]
    print(f"check_go_published: caddy: {n} compiled modules, all in modules.published, dated by the "
          f"module proxy as recorded and at least 14 days before this build"
          + "".join(f"; except under the owner's exception: {ex}" for ex in excepted))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
