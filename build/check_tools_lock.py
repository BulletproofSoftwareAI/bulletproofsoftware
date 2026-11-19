#!/usr/bin/env python3
"""Check components.lock's [tools.*] tables: third-party tools pinned outside the images.

Usage:
  check_tools_lock.py [--lock FILE]                (default: components.lock beside build/)
  check_tools_lock.py [--lock FILE] --image-lock   print the -workspace image's copy of the pin

Today the only tool is Claude Code (Task 4.1). [tools.claude-code] pins an exact release:

  version   X.Y.Z, no pre-release or build tag
  published YYYY-MM-DD, the latest date any source gives the release (see the lock's comment)
  pinned    YYYY-MM-DD, the day the pin was taken; not after today (UTC)
  rule      "cooled": published at least 14 full days before pinned (15 dates, as the lock
            records dates only; fetch_verified.check_dates). No security exception: that one
            is for a base image's or OS package's own vendor (docs/plan.md, "Cooldown").
  license   the licence identifier
  source    exactly ORIGIN + "<version>/manifest.json", Anthropic's release manifest
  files.amd64, files.arm64   (and no other architecture)
            url    exactly ORIGIN + "<version>/<platform>/claude", the platform being
                   linux-x64 or linux-arm64 (glibc; never -musl, darwin or win32)
            sha256 64 lowercase hex characters
            size   bytes, 1 to MAX_BYTES

The manifest that downloads.claude.ai served for the version is committed byte for byte at
build/claude-code/<version>/manifest.json (with its detached signature manifest.json.sig and
the release key build/claude-code/claude-code.asc; tests/unit/test_tools_lock.py verifies the
signature offline). Each file's sha256 and size must equal the manifest's checksum and size
for its platform, the manifest's binary must be "claude", and its buildDate must fall on or
before published. So the lock cannot drift from the record Anthropic signed.

build/fetch_components.py runs the same checks when it reads the lock.

--image-lock prints, after the same checks, the file the -workspace image carries at
/opt/bp/etc/claude-code.lock (Task 4.1, M4 slice S3): the version and each architecture's url,
sha256 and size, nothing else, in the form /opt/bp/libexec/bp-claude-install reads. The copy
is committed at images/workspace/rootfs/opt/bp/etc/claude-code.lock;
tests/unit/test_claude_install.py keeps it byte-equal to this output, so the two cannot drift.

Exit codes: 0 every tool checked; 2 the lock is unreadable or a check failed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fetch_verified  # noqa: E402

# The one origin the install one-shot downloads from (m4-s0 facts, claim 7: every release
# publishes <ORIGIN><VERSION>/manifest.json and <ORIGIN><VERSION>/<platform>/claude).
ORIGIN = "https://downloads.claude.ai/claude-code-releases/"
# Build architecture (TARGETARCH) to Anthropic's platform name: Wolfi is glibc.
PLATFORMS = {"amd64": "linux-x64", "arm64": "linux-arm64"}
BINARY = "claude"
# Anthropic's Claude Code release signing key, as documented on code.claude.com/docs/en/setup.
RELEASE_KEY_FINGERPRINT = "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"
# The largest binary a pin may name. 2.1.317's linux binaries are about 316 MiB.
MAX_BYTES = 512 * 1024 * 1024
MANIFEST_DIR = Path("build") / "claude-code"
TOOLS = ("claude-code",)

REQUIRED = ("version", "published", "pinned", "rule", "license", "source", "files")
FILE_KEYS = ("url", "sha256", "size")
VERSION = re.compile(r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
BUILD_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class LockError(Exception):
    """The lock is unreadable or one of its tools fails a check (exit 2)."""


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate keys {sorted({k for k in keys if keys.count(k) > 1})}")
    return dict(pairs)


def read_manifest(root: Path, version: str) -> dict:
    """The committed release manifest of VERSION (a regular file, not a link)."""
    rel = MANIFEST_DIR / version / "manifest.json"
    path = root / rel
    if path.is_symlink() or not path.is_file():
        raise LockError(f"claude-code: no release manifest at {rel.as_posix()} (a regular file "
                        "committed beside the lock)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise LockError(f"claude-code: cannot read the release manifest {rel.as_posix()}: {exc}") from None
    if not isinstance(data, dict):
        raise LockError(f"claude-code: cannot read the release manifest {rel.as_posix()}: "
                        "not a JSON object")
    return data


def _check_dates(entry: dict, today: dt.date) -> None:
    try:
        fetch_verified.check_dates("claude-code", entry, today)
    except fetch_verified.LockError as exc:
        raise LockError(str(exc)) from None


def _check_file(arch: str, f: object, version: str) -> dict:
    label = f"claude-code.{arch}"
    if not isinstance(f, dict):
        raise LockError(f"{label}: must be a table with {', '.join(FILE_KEYS)}")
    for key in FILE_KEYS:
        if key not in f:
            raise LockError(f"{label}: missing {key}")
    for key in f:
        if key not in FILE_KEYS:
            raise LockError(f"{label}: unknown key {key!r}")
    want = f"{ORIGIN}{version}/{PLATFORMS[arch]}/{BINARY}"
    if f["url"] != want:
        raise LockError(f"{label}: url must be {want}, got {f['url']!r}")
    if not (isinstance(f["sha256"], str) and SHA256.match(f["sha256"])):
        raise LockError(f"{label}: sha256 must be 64 lowercase hex characters")
    size = f["size"]
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_BYTES:
        raise LockError(f"{label}: size must be a whole number of bytes between 1 and {MAX_BYTES}, "
                        f"got {size!r}")
    return {"url": f["url"], "sha256": f["sha256"], "size": size}


def _check_against_manifest(record: dict, version: str, published: str,
                            files: dict[str, dict]) -> None:
    if record.get("version") != version:
        raise LockError(f"claude-code: the release manifest is for version {record.get('version')!r}, "
                        f"the lock pins {version}")
    platforms = record.get("platforms")
    for arch, platform in PLATFORMS.items():
        row = platforms.get(platform) if isinstance(platforms, dict) else None
        if not isinstance(row, dict):
            raise LockError(f"claude-code: the release manifest has no {platform} platform")
        if row.get("binary") != BINARY:
            raise LockError(f"claude-code: the release manifest names {platform}'s binary "
                            f"{row.get('binary')!r}, not {BINARY!r}")
        if row.get("checksum") != files[arch]["sha256"]:
            raise LockError(f"claude-code.{arch}: sha256 does not match the release manifest's "
                            f"{platform} checksum {row.get('checksum')!r}")
        if row.get("size") != files[arch]["size"]:
            raise LockError(f"claude-code.{arch}: size does not match the release manifest's "
                            f"{platform} size {row.get('size')!r}")
    built = record.get("buildDate")
    if not (isinstance(built, str) and BUILD_DATE.match(built)):
        raise LockError(f"claude-code: the release manifest's buildDate must be "
                        f"YYYY-MM-DDTHH:MM:SSZ, got {built!r}")
    if built[:10] > published:
        raise LockError(f"claude-code: the release manifest's buildDate {built} is after published "
                        f"{published}; a release is not published before it is built")


def check_claude_code(entry: object, root: Path, today: dt.date) -> dict:
    """The checks of the module docstring for [tools.claude-code]; returns the entry."""
    if not isinstance(entry, dict):
        raise LockError("the tools table must hold a [tools.claude-code] table")
    for key in REQUIRED:
        if key not in entry:
            raise LockError(f"claude-code: missing {key}")
    for key in entry:
        if key not in REQUIRED:
            raise LockError(f"claude-code: unknown key {key!r}")
    version = entry["version"]
    if not (isinstance(version, str) and VERSION.match(version)):
        raise LockError(f"claude-code: version must be an exact X.Y.Z release, got {version!r}")
    if entry["rule"] != "cooled":
        raise LockError(f"claude-code: rule must be cooled (no security exception for this tool), "
                        f"got {entry['rule']!r}")
    _check_dates(entry, today)
    if not (isinstance(entry["license"], str) and entry["license"].strip()):
        raise LockError("claude-code: license must be a non-empty string")
    source = f"{ORIGIN}{version}/manifest.json"
    if entry["source"] != source:
        raise LockError(f"claude-code: source must be {source}, got {entry['source']!r}")
    raw_files = entry["files"]
    if isinstance(raw_files, dict):
        for arch in raw_files:
            if arch not in PLATFORMS:
                raise LockError(f"claude-code: unknown architecture {arch!r} "
                                f"(only {' and '.join(PLATFORMS)})")
    if not isinstance(raw_files, dict) or set(raw_files) != set(PLATFORMS):
        raise LockError(f"claude-code: needs files for {' and '.join(PLATFORMS)}")
    files = {arch: _check_file(arch, raw_files[arch], version) for arch in PLATFORMS}
    _check_against_manifest(read_manifest(root, version), version, entry["published"], files)
    return {**entry, "files": files}


def check_tools(tools: object, root: Path, today: dt.date) -> dict[str, dict]:
    """Check a whole [tools] table. ROOT is the directory the lock's paths are relative to."""
    if not isinstance(tools, dict):
        raise LockError("the tools table must hold a [tools.claude-code] table")
    for name in tools:
        if name not in TOOLS:
            raise LockError(f"unknown tool {name!r} (this validator knows {', '.join(TOOLS)})")
    if "claude-code" not in tools:
        raise LockError("the tools table must hold a [tools.claude-code] table")
    return {"claude-code": check_claude_code(tools["claude-code"], root, today)}


def load(lock: Path, root: Path | None = None, today: dt.date | None = None) -> dict[str, dict]:
    """Read LOCK and check its tools; ROOT defaults to the lock's directory, TODAY to UTC now."""
    if today is None:
        today = dt.datetime.now(dt.timezone.utc).date()
    try:
        data = tomllib.loads(lock.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise LockError(f"cannot read {lock}: {exc}") from None
    if "tools" not in data:
        raise LockError(f"{lock}: no [tools.claude-code] table")
    return check_tools(data["tools"], root if root is not None else lock.resolve().parent, today)


IMAGE_LOCK_HEADER = (
    "# /opt/bp/etc/claude-code.lock: the -workspace image's copy of components.lock\n"
    "# [tools.claude-code] (Task 4.1), read by /opt/bp/libexec/bp-claude-install. Generated by\n"
    "# build/check_tools_lock.py --image-lock; tests/unit/test_claude_install.py keeps it equal\n"
    "# to that output. Do not edit: change components.lock and regenerate.\n")


def image_lock(cc: dict) -> str:
    """The image's copy of a checked [tools.claude-code] entry (see the module docstring)."""
    lines = [IMAGE_LOCK_HEADER + "[claude-code]", f'version = "{cc["version"]}"']
    for arch in PLATFORMS:
        f = cc["files"][arch]
        lines += ["", f"[claude-code.{arch}]", f'url = "{f["url"]}"', f'sha256 = "{f["sha256"]}"',
                  f"size = {f['size']}"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--lock", type=Path, default=HERE.parent / "components.lock")
    ap.add_argument("--image-lock", action="store_true",
                    help="print the -workspace image's copy of the Claude Code pin")
    args = ap.parse_args(argv)
    try:
        tools = load(args.lock)
    except LockError as exc:
        print(f"check_tools_lock: {exc}", file=sys.stderr)
        return 2
    cc = tools["claude-code"]
    if args.image_lock:
        sys.stdout.write(image_lock(cc))
        return 0
    print(f"check_tools_lock: claude-code {cc['version']} ({', '.join(PLATFORMS)}) matches its "
          f"release manifest; published {cc['published']}, pinned {cc['pinned']}, cooled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
