#!/usr/bin/env python3
"""Download a pinned third-party archive, verify its SHA-256, then extract it.

Usage (in a Dockerfile builder stage, after check_arch.sh):
  fetch_verified.py LOCK NAME ARCH DEST [--member PATH ...]

LOCK is build/third-party.lock. For entry NAME it fetches files.noarch (if
listed) and files.<ARCH> (ARCH is amd64 or arm64, the build's TARGETARCH). Each
archive is read fully into memory and its SHA-256 compared with the lock before
anything is written; a mismatch, a URL that is not an https GitHub release
archive or a Go toolchain archive from dl.google.com/go, an unknown entry or a
missing architecture stops with no file extracted. Archives (.tar.xz or .tar.gz) are
extracted under DEST with tarfile's "tar" filter, which refuses members that
would land outside DEST. With --member, only those members are extracted (and
each must exist).

Exit codes: 0 fetched and extracted; 1 download or checksum failure; 2 usage or
lock error.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path

ARCHES = ("amd64", "arm64")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
# The two download origins: GitHub release archives, and the Go project's own
# toolchain archives (go.dev/dl serves them from dl.google.com/go).
URL = re.compile(r"^(?:https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/releases/download/"
                 r"[A-Za-z0-9._+-]+/[A-Za-z0-9._+-]+\.tar\.(?:xz|gz)"
                 r"|https://dl\.google\.com/go/go[0-9]+\.[0-9]+(?:\.[0-9]+)?\.linux-(?:amd64|arm64)\.tar\.gz)$")
REQUIRED = ("version", "published", "pinned", "rule", "license", "source", "files")


def names_version(url: str, version: str) -> bool:
    """True when URL names VERSION as a whole: not preceded by a digit or a dot,
    and not followed by a digit or by a dot and a digit. So "v1.26.10/",
    "go1.26.10.linux" and "#go1.26.10" name 1.26.10, but "go1.26.10" does not
    name 1.26.1 or 26.10, and "1.26.10" does not name 1.26."""
    return re.search(rf"(?<![0-9.]){re.escape(version)}(?![0-9]|\.[0-9])", url) is not None
MAX_BYTES = 256 * 1024 * 1024


class FetchError(Exception):
    """A download or checksum failure (exit 1)."""


class LockError(Exception):
    """The lock or the arguments are invalid (exit 2)."""


def load(lock: Path) -> dict:
    try:
        data = tomllib.loads(lock.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise LockError(f"cannot read {lock}: {exc}") from None
    for name, entry in data.items():
        missing = [k for k in REQUIRED if k not in entry]
        if missing:
            raise LockError(f"{name}: missing {', '.join(missing)}")
        if not (str(entry["source"]).startswith("https://")
                and names_version(str(entry["source"]), str(entry["version"]))):
            raise LockError(f"{name}: source must be an https URL naming version {entry['version']}")
        if entry["rule"] not in ("cooled", "security"):
            raise LockError(f"{name}: rule must be cooled or security")
        if entry["rule"] == "security" and not entry.get("fixes"):
            raise LockError(f"{name}: a security pin must list fixes")
        for key, f in entry["files"].items():
            if key not in ("noarch", *ARCHES):
                raise LockError(f"{name}: unknown file key {key!r}")
            if not URL.match(f.get("url", "")):
                raise LockError(f"{name}.{key}: url must be an https GitHub release archive "
                                "or a Go toolchain archive from https://dl.google.com/go/")
            if not names_version(f["url"], entry["version"]):
                raise LockError(f"{name}.{key}: url does not name version {entry['version']}")
            if not SHA256.match(f.get("sha256", "")):
                raise LockError(f"{name}.{key}: sha256 must be 64 lowercase hex characters")
        if not all(a in entry["files"] for a in ARCHES):
            raise LockError(f"{name}: needs files for {', '.join(ARCHES)}")
    return data


def download(url: str) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=120) as resp:
            data = resp.read(MAX_BYTES + 1)
    except OSError as exc:
        raise FetchError(f"download of {url} failed: {exc}") from None
    if len(data) > MAX_BYTES:
        raise FetchError(f"{url} is larger than {MAX_BYTES} bytes")
    return data


def verify(data: bytes, want: str, label: str) -> None:
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise FetchError(f"{label}: SHA-256 {got} does not match the lock ({want}); nothing extracted")


def extract(data: bytes, dest: Path, members: list[str] | None) -> list[str]:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        if members:
            names = set(tar.getnames())
            absent = [m for m in members if m not in names]
            if absent:
                raise FetchError(f"archive has no member {', '.join(absent)}")
            chosen = [tar.getmember(m) for m in members]
        else:
            chosen = tar.getmembers()
        tar.extractall(dest, members=chosen, filter="tar")
        return [m.name for m in chosen]


def fetch(lock: Path, name: str, arch: str, dest: Path, members: list[str] | None,
          get=download) -> list[str]:
    if arch not in ARCHES:
        raise LockError(f"unsupported architecture {arch!r} (want {', '.join(ARCHES)})")
    data = load(lock)
    if name not in data:
        raise LockError(f"{lock} has no entry {name!r}")
    files = data[name]["files"]
    keys = [k for k in ("noarch", arch) if k in files]
    blobs = []
    for key in keys:
        blob = get(files[key]["url"])
        verify(blob, files[key]["sha256"], f"{name}.{key}")
        blobs.append(blob)
    extracted: list[str] = []
    for blob in blobs:
        extracted += extract(blob, dest, members)
    return extracted


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("lock", type=Path)
    ap.add_argument("name")
    ap.add_argument("arch")
    ap.add_argument("dest", type=Path)
    ap.add_argument("--member", action="append", default=None)
    args = ap.parse_args(argv)
    try:
        names = fetch(args.lock, args.name, args.arch, args.dest, args.member)
    except LockError as exc:
        print(f"fetch_verified: {exc}", file=sys.stderr)
        return 2
    except (FetchError, tarfile.TarError) as exc:
        print(f"fetch_verified: {exc}", file=sys.stderr)
        return 1
    entry = load(args.lock)[args.name]
    print(f"fetch_verified: {args.name} {entry['version']} ({args.arch}) verified; "
          f"{len(names)} members extracted into {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
