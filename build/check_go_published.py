#!/usr/bin/env python3
"""Check, inside the Caddy build, that every compiled Go module is cooled.

Usage (in images/front/Dockerfile's builder stage, after `go build`):
  check_go_published.py RECORD BUILDINFO MODCACHE

RECORD is build/caddy/modules.published, written by build/check_go_cooldown.py:
a first line "cutoff=<YYYY-MM-DD>", then one "<module> <version>
<YYYY-MM-DDTHH:MM:SSZ>" line per module. BUILDINFO is `go version -m` of the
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


def escape(path: str) -> str:
    """The module proxy's case encoding: an upper-case letter becomes !lower
    (the same rule as check_go_cooldown.escape; tests/build checks they agree)."""
    return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), path)


def utc(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def read_record(text: str) -> tuple[dt.date, dict[tuple[str, str], dt.datetime]]:
    """The cutoff and {(module, version): publish time}; ValueError if malformed."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or not CUTOFF_LINE.match(lines[0]):
        raise ValueError("modules.published must start with cutoff=YYYY-MM-DD")
    cutoff = dt.date.fromisoformat(CUTOFF_LINE.match(lines[0])[1])
    rows: dict[tuple[str, str], dt.datetime] = {}
    for line in lines[1:]:
        m = ROW.match(line)
        if not m:
            raise ValueError(f"cannot read modules.published line {line!r}")
        if (m[1], m[2]) in rows:
            raise ValueError(f"modules.published lists {m[1]} {m[2]} twice")
        rows[(m[1], m[2])] = utc(m[3])
    if not rows:
        raise ValueError("modules.published records no module")
    return cutoff, rows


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
    cutoff, rows = read_record(record)
    deps, replaced = read_deps(buildinfo)
    problems: list[str] = []
    if cutoff > now.date() - COOLDOWN:
        problems.append(f"the cutoff {cutoff} is less than 14 days before this build "
                        f"({now.date()}): the record is not cooled yet")
    end_of_cutoff = dt.datetime.combine(cutoff, dt.time(23, 59, 59), dt.timezone.utc)
    for (mod, ver), when in rows.items():
        if when > end_of_cutoff:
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
        elif when + COOLDOWN > now:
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
    print(f"check_go_published: caddy: {n} compiled modules, all in modules.published, dated by the "
          f"module proxy as recorded and at least 14 days before this build")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
