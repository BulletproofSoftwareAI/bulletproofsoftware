#!/usr/bin/env python3
"""Check that images.lock names every own image by digest.

Usage:
  check_images_lock.py IMAGES_LOCK

IMAGES_LOCK is the env file a release is installed with
(`docker compose --env-file images.lock up -d`). It must set exactly

  BP_INIT_IMAGE, BP_PYTHON_SERVICES_IMAGE, BP_NODE_SERVICES_IMAGE, BP_WORKSPACE_IMAGE,
  BP_FRONT_IMAGE

each to `ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-<role>@sha256:<64 hex>`,
with the role that belongs to the variable. A tag (with or without a digest), an
unknown key, a duplicate, a missing image, quoting or interpolation is
refused: a tag can be re-pointed after release, a digest cannot. Blank lines and
lines starting with "#" are allowed.

The release build writes the file from the digests the registry returned for
the images it pushed, runs this check, and publishes the file with compose.yaml.

Exit codes: 0 every own image is digest-pinned; 1 a reference is not; 2 the
file is missing or malformed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REGISTRY = "ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-"
ROLES = {"BP_INIT_IMAGE": "init", "BP_PYTHON_SERVICES_IMAGE": "python-services",
         "BP_NODE_SERVICES_IMAGE": "node-services", "BP_WORKSPACE_IMAGE": "workspace",
         "BP_FRONT_IMAGE": "front"}
LINE = re.compile(r"^([A-Z][A-Z0-9_]*)=(\S+)$")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


class LockError(Exception):
    """The file cannot be read as an images.lock (exit 2)."""


def parse(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LockError(f"cannot read {path}: {exc}") from None
    out: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = LINE.match(line)
        if not m:
            raise LockError(f"{path}:{number}: not a KEY=value line: {raw!r}")
        key, value = m.groups()
        if key in out:
            raise LockError(f"{path}:{number}: {key} is set twice")
        out[key] = value
    return out


def problems(entries: dict[str, str]) -> list[str]:
    out = []
    for key in sorted(set(entries) - set(ROLES)):
        out.append(f"{key}: not an own-image variable (allowed: {', '.join(sorted(ROLES))})")
    for key, role in sorted(ROLES.items()):
        if key not in entries:
            out.append(f"{key}: missing")
            continue
        value = entries[key]
        name, sep, digest = value.partition("@")
        if name != REGISTRY + role:
            out.append(f"{key}: {value!r} is not {REGISTRY}{role}@sha256:<digest> "
                       f"(a tag is not accepted)")
        elif not sep or not DIGEST.fullmatch(digest):
            out.append(f"{key}: {value!r} has no sha256 digest of 64 hex characters")
    return out


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        found = problems(parse(Path(args[0])))
    except LockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for line in found:
        print(f"error: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
