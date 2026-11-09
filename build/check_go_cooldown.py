#!/usr/bin/env python3
"""Record when every Go module a build compiles was published, and refuse young ones.

Usage (by hand, when build/caddy/go.mod changes; it needs the network):
  check_go_cooldown.py GO_MOD CUTOFF OUT

GO_MOD is a tidy go.mod (go 1.17 or later lists every module that provides a
package to the build, indirect ones included). For each `require` it asks
https://proxy.golang.org/<module>/@v/<version>.info for the publish time and
writes OUT: a first line "cutoff=<CUTOFF>", then one "<module> <version>
<YYYY-MM-DDTHH:MM:SSZ>" line per module, sorted. build/check_go_published.py
reads OUT inside the image build and checks every compiled module's date
against the .info the build itself downloaded. It exits 1, after writing OUT, if any module was published after CUTOFF
(YYYY-MM-DD, end of day UTC). tests/build/test_caddy_build.py checks OUT against
go.mod offline, so a changed go.mod without a new record fails the tests.

Exit codes: 0 every module cooled; 1 a module is younger than CUTOFF or a
lookup failed; 2 usage or a malformed go.mod.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

REQUIRE_LINE = re.compile(r"^\s*([A-Za-z0-9._~/-]+)\s+(v[0-9][A-Za-z0-9.+-]*)(?:\s*//.*)?$")


def requires(go_mod: str) -> list[tuple[str, str]]:
    """Every (module, version) in the go.mod's require directives."""
    out: list[tuple[str, str]] = []
    in_block = False
    for raw in go_mod.splitlines():
        line = raw.strip()
        if in_block:
            if line == ")":
                in_block = False
                continue
            if not line or line.startswith("//"):
                continue
            m = REQUIRE_LINE.match(line)
            if not m:
                raise ValueError(f"cannot read require line {raw!r}")
            out.append((m[1], m[2]))
        elif line == "require (":
            in_block = True
        elif line.startswith("require "):
            m = REQUIRE_LINE.match(line[len("require "):])
            if not m:
                raise ValueError(f"cannot read require line {raw!r}")
            out.append((m[1], m[2]))
        elif line.startswith(("replace", "exclude", "retract")):
            raise ValueError(f"go.mod must not use {line.split()[0]}: {raw!r}")
    if in_block:
        raise ValueError("unterminated require block")
    return sorted(set(out))


def escape(path: str) -> str:
    """The module proxy's case encoding: an upper-case letter becomes !lower."""
    return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), path)


def published(module: str, version: str) -> dt.datetime:
    url = (f"https://proxy.golang.org/{urllib.parse.quote(escape(module))}/@v/"
           f"{urllib.parse.quote(escape(version))}.info")
    with urllib.request.urlopen(url, timeout=60) as resp:
        info = json.load(resp)
    return dt.datetime.fromisoformat(info["Time"].replace("Z", "+00:00"))


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    go_mod, cutoff_s, out = Path(argv[0]), argv[1], Path(argv[2])
    try:
        mods = requires(go_mod.read_text(encoding="utf-8"))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cutoff_s):
            raise ValueError(f"CUTOFF must be YYYY-MM-DD, got {cutoff_s!r}")
        cutoff = dt.datetime.combine(dt.date.fromisoformat(cutoff_s), dt.time.max, dt.timezone.utc)
    except (OSError, ValueError) as exc:
        print(f"check_go_cooldown: {exc}", file=sys.stderr)
        return 2
    lines, young, failed = [], [], []
    for module, version in mods:
        try:
            when = published(module, version)
        except (OSError, ValueError, KeyError) as exc:
            failed.append(f"{module} {version}: {exc}")
            continue
        stamp = when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(f"{module} {version} {stamp}")
        if when > cutoff:
            young.append(f"{module} {version} published {stamp}")
    out.write_text(f"cutoff={cutoff_s}\n" + "".join(f"{line}\n" for line in lines), encoding="utf-8")
    for item in failed:
        print(f"check_go_cooldown: lookup failed: {item}", file=sys.stderr)
    for item in young:
        print(f"check_go_cooldown: younger than {cutoff_s}: {item}", file=sys.stderr)
    print(f"check_go_cooldown: {len(lines)} of {len(mods)} modules recorded in {out}; "
          f"{len(young)} younger than {cutoff_s}")
    return 1 if young or failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
