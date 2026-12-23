#!/usr/bin/env python3
"""Download a pinned third-party archive (or the one pinned release binary), verify its
SHA-256, then extract it (or write the binary).

Usage (in a Dockerfile builder stage, after check_arch.sh):
  fetch_verified.py LOCK NAME ARCH DEST [--member PATH ...]

LOCK is build/third-party.lock. For entry NAME it fetches files.noarch (if
listed) and files.<ARCH> (ARCH is amd64 or arm64, the build's TARGETARCH). Each
archive is read fully into memory and its SHA-256 compared with the lock before
anything is written; a mismatch, a URL that is not an https GitHub release
archive, a Go toolchain archive from dl.google.com/go, one of the six pinned
npm registry packages (the two IBM Plex fonts, @xterm/xterm,
@xterm/addon-fit, ghostty-web and better-sqlite3) or the ttyd release binary, an unknown entry or a missing
architecture stops with no file extracted. An entry lists files for both
architectures (and optionally noarch), or a noarch file only (the npm packages:
one archive for every architecture). Archives (.tar.xz, .tar.gz or .tgz) are extracted under DEST with tarfile's "tar" filter, which refuses members that
would land outside DEST. With --member, only those members are extracted (and
each must exist). A file may also record its size in bytes; a download of any
other length stops before the checksum, with nothing extracted.

One entry is not an archive: ttyd (Task 4.4; Wolfi packages none, and the project
releases bare static binaries). Its two files are
https://github.com/tsl0922/ttyd/releases/download/<version>/ttyd.<machine>, with
machine x86_64 for amd64 and aarch64 for arm64, and nothing else: no noarch
file, no archive beside it. The build architecture's file is verified like an
archive and then written as the one file DEST/ttyd, mode 0755 whatever the
umask; it is never unpacked and never executed here, --member is refused, and an
existing DEST/ttyd (a link included) is not followed or replaced.

Every entry's dates are checked too, so the cooldown holds in the build and not
only in tests/build: published and pinned are YYYY-MM-DD, published is not after
pinned, pinned is not after today (UTC), and a "cooled" entry was published at
least 14 full days before it was pinned (15 dates, since the lock records dates
only), so it is at least that old at every build; "security" entries skip the
cooldown, and so do "exception" entries: the owner's ruling for one exact entry and
version (EXCEPTIONS below), which must carry both `ruling` and `fixes`, each equal to
the ruling's own. Any other exception, or one without its ruling or its fixes, is
refused. The one today is the owner's ruling of 2026-12-18 ("Fix the problem", v1.0.5):
the Go toolchain 1.26.12, which fixes CVE-2026-97044, CVE-2026-97047, CVE-2026-97048,
CVE-2026-97049 and CVE-2026-97053 (HIGH) in the standard library Caddy is built with.

Exit codes: 0 fetched and extracted; 1 download or checksum failure; 2 usage or
lock error.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import os
import re
import stat
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path

ARCHES = ("amd64", "arm64")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
# The one release binary (Task 4.4; spec M4 open call N12, option b): ttyd's static
# binary for a machine, from that project's own GitHub release, a plain version
# as the tag. BINARY_MACHINE is the machine each build architecture must name;
# the file is always written under the fixed name and mode below.
BINARY = re.compile(r"^https://github\.com/tsl0922/ttyd/releases/download/[0-9]+\.[0-9]+\.[0-9]+/"
                    r"ttyd\.(?P<machine>x86_64|aarch64)\Z")
BINARY_MACHINE = {"amd64": "x86_64", "arm64": "aarch64"}
BINARY_NAME = "ttyd"
# 0755: an image's release binary, owned by root and run by the image's unprivileged
# service users, who must not be able to change it (tests/unit/test_shared_file_modes.py
# pins it).
BINARY_MODE = (stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH
               | stat.S_IXOTH)
# The download origins: GitHub release archives, the Go project's own toolchain
# archives (go.dev/dl serves them from dl.google.com/go), the npm registry for
# exactly the two IBM Plex font packages (plan Revision 6, call 14) and the two
# xterm.js packages of the Terminal page (Task 4.4, now its recorded fallback) and the
# unscoped ghostty-web package that is its screen (Task 4.4, the owner's ruling W2) and the
# unscoped better-sqlite3 package whose Node-API prebuild memory loads (Task 2.2), each
# tarball named by its own package and a version, and the ttyd binary above. \Z, not $: a URL ends where
# the pattern does, with no newline after it.
URL = re.compile(r"^(?:https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/releases/download/"
                 r"[A-Za-z0-9._+-]+/[A-Za-z0-9._+-]+\.tar\.(?:xz|gz)"
                 r"|https://dl\.google\.com/go/go[0-9]+\.[0-9]+(?:\.[0-9]+)?\.linux-(?:amd64|arm64)\.tar\.gz"
                 r"|https://registry\.npmjs\.org/@ibm/(?P<pkg>plex-sans|plex-sans-condensed)/-/"
                 r"(?P=pkg)-[0-9]+\.[0-9]+\.[0-9]+\.tgz"
                 r"|https://registry\.npmjs\.org/@xterm/(?P<xpkg>xterm|addon-fit)/-/"
                 r"(?P=xpkg)-[0-9]+\.[0-9]+\.[0-9]+\.tgz"
                 r"|https://registry\.npmjs\.org/ghostty-web/-/ghostty-web-[0-9]+\.[0-9]+\.[0-9]+\.tgz"
                 r"|https://registry\.npmjs\.org/better-sqlite3/-/better-sqlite3-[0-9]+\.[0-9]+\.[0-9]+\.tgz"
                 r"|https://github\.com/tsl0922/ttyd/releases/download/[0-9]+\.[0-9]+\.[0-9]+/"
                 r"ttyd\.(?:x86_64|aarch64))\Z")
REQUIRED = ("version", "published", "pinned", "rule", "license", "source", "files")


# (entry, version) -> (ruling, fixes): the owner's cooldown exceptions, each one exact
# version of one entry. The lock's `ruling` and `fixes` must equal these.
EXCEPTIONS: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {
    # The owner, 2026-12-18: Go 1.26.12 (dl.google.com Last-Modified 2026-12-08, cooled only
    # from 2026-12-23) for the standard-library HIGH trivy finds in the v1.0.4 front image.
    ("go", "1.26.12"): ("owner-2026-12-18", ("CVE-2026-97044", "CVE-2026-97047", "CVE-2026-97048",
                                             "CVE-2026-97049", "CVE-2026-97053")),
}
COOLDOWN = dt.timedelta(days=14)
FULL_COOLDOWN_DATES = COOLDOWN + dt.timedelta(days=1)
# A pre-release or build tag right after a version (-rc1, .rc.1, _alpha, .beta2,
# ~pre1, -dev, -canary.4, -next.1, -unstable, b1, -a1, +build4), any case. A
# version followed by another dotted number (an OS or libc version such as
# -ubuntu-22.04) is refused too, by the tail check below: that fails closed.
PRERELEASE = re.compile(r"\+|[-_.~]?(?:rc|alpha|beta|pre|preview|dev|snapshot|nightly"
                        r"|canary|next|unstable)"
                        r"|[-_.~]?[ab][0-9]", re.I)
DOTTED = re.compile(r"(?<![0-9.])[0-9]+(?:\.[0-9]+)+")


def names_version(url: str, version: str) -> bool:
    """True when URL names VERSION as a whole and names no other version.

    VERSION must appear not preceded by a digit or a dot, and not followed by a
    digit or by a dot and a digit; no place it appears may be followed by a
    pre-release or build tag. So "v1.26.10/", "go1.26.10.linux", "#go1.26.10"
    and "t-1.2.3-amd64" name their version, but
    "go1.26.10" does not name 1.26.1 or 26.10, "1.26.10" does not name 1.26, and
    "v1.2.3-rc1", "1.2.3b1" and "1.2.3+build4" do not name 1.2.3. And every dotted
    number in the URL's last two path segments (the release tag and the file, or
    a source page and its anchor) must be VERSION, so "v1.2.3/t-1.2.4.tar.gz"
    names no version. The sha256 in the lock fixes the bytes; this keeps what the
    URL claims honest too."""
    ends = [m.end() for m in re.finditer(rf"(?<![0-9.]){re.escape(version)}(?![0-9]|\.[0-9])", url)]
    if not ends or any(PRERELEASE.match(url, end) for end in ends):
        return False
    tail = "/".join(url.split("/")[-2:])
    return all(number == version for number in DOTTED.findall(tail))


def check_dates(name: str, entry: dict, today: dt.date) -> None:
    """The cooldown rules for one entry, in the build (see the module docstring)."""
    days = {}
    for key in ("published", "pinned"):
        value = entry[key]
        try:
            if not (isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
                raise ValueError
            days[key] = dt.date.fromisoformat(value)
        except ValueError:
            raise LockError(f"{name}: {key} must be a YYYY-MM-DD date, got {value!r}") from None
    published, pinned = days["published"], days["pinned"]
    if pinned > today:
        raise LockError(f"{name}: pinned {pinned} is in the future (today is {today}, UTC)")
    if published > pinned:
        raise LockError(f"{name}: published {published} is after pinned {pinned}")
    # Dates only: published at 23:59:59 on day P is 14 full days old from day P + 15.
    # Pinned is not after today, so every build is then at least that old too.
    if entry["rule"] == "cooled" and published + FULL_COOLDOWN_DATES > pinned:
        raise LockError(f"{name}: a cooled pin must be published at least 14 full days before it "
                        f"is pinned (15 dates, as the lock records dates only): published "
                        f"{published}, pinned {pinned}")


def check_exception(name: str, entry: dict) -> None:
    """An exception pin: the owner's ruling and its fixes both present, and exactly an entry
    of EXCEPTIONS."""
    if not entry.get("ruling"):
        raise LockError(f"{name}: an exception pin needs the owner's ruling (ruling)")
    if not entry.get("fixes"):
        raise LockError(f"{name}: an exception pin must list fixes")
    ruled = EXCEPTIONS.get((name, str(entry["version"])))
    if ruled is None:
        raise LockError(f"{name} {entry['version']}: not an exception the owner ruled")
    if entry["ruling"] != ruled[0]:
        raise LockError(f"{name} {entry['version']}: the exception's ruling is {ruled[0]}, "
                        f"not {entry['ruling']}")
    if not isinstance(entry["fixes"], list) or tuple(entry["fixes"]) != ruled[1]:
        raise LockError(f"{name} {entry['version']}: the {ruled[0]} exception fixes "
                        f"{', '.join(ruled[1])}, not {entry['fixes']}")


MAX_BYTES = 256 * 1024 * 1024


class FetchError(Exception):
    """A download or checksum failure (exit 1)."""


class LockError(Exception):
    """The lock or the arguments are invalid (exit 2)."""


def load(lock: Path, today: dt.date | None = None) -> dict:
    if today is None:
        today = dt.datetime.now(dt.timezone.utc).date()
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
        if entry["rule"] not in ("cooled", "security", "exception"):
            raise LockError(f"{name}: rule must be cooled, security or exception")
        if entry["rule"] == "security" and not entry.get("fixes"):
            raise LockError(f"{name}: a security pin must list fixes")
        if "ruling" in entry and entry["rule"] != "exception":
            raise LockError(f"{name}: only an exception pin names a ruling")
        if entry["rule"] == "exception":
            check_exception(name, entry)
        check_dates(name, entry, today)
        for key, f in entry["files"].items():
            if key not in ("noarch", *ARCHES):
                raise LockError(f"{name}: unknown file key {key!r}")
            if not URL.match(f.get("url", "")):
                raise LockError(f"{name}.{key}: url must be an https GitHub release archive, "
                                "a Go toolchain archive from https://dl.google.com/go/, an "
                                "IBM Plex font, xterm.js, ghostty-web or better-sqlite3 package from "
                                "https://registry.npmjs.org/ or the ttyd release binary")
            if not names_version(f["url"], entry["version"]):
                raise LockError(f"{name}.{key}: url does not name version {entry['version']}")
            if not SHA256.match(f.get("sha256", "")):
                raise LockError(f"{name}.{key}: sha256 must be 64 lowercase hex characters")
            if "size" in f and not (type(f["size"]) is int and f["size"] > 0):
                raise LockError(f"{name}.{key}: size must be a positive whole number of bytes")
        arch_files = [a for a in ARCHES if a in entry["files"]]
        if not arch_files and "noarch" not in entry["files"]:
            raise LockError(f"{name}: needs a noarch file, or files for {', '.join(ARCHES)}")
        if arch_files and len(arch_files) != len(ARCHES):
            raise LockError(f"{name}: needs files for {', '.join(ARCHES)}")
        # A release binary is one machine's file: both architectures, each naming its
        # own machine, and no archive (which would be extracted beside it).
        binaries = {key: BINARY.match(f["url"]) for key, f in entry["files"].items()}
        if any(binaries.values()):
            if set(binaries) != set(ARCHES) or not all(binaries.values()):
                raise LockError(f"{name}: a release binary needs one file for each of "
                                f"{', '.join(ARCHES)} and no archive")
            for key, match in binaries.items():
                if match["machine"] != BINARY_MACHINE[key]:
                    raise LockError(f"{name}.{key}: url names the {match['machine']} binary, "
                                    f"not {BINARY_MACHINE[key]}")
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


def write_binary(data: bytes, dest: Path) -> str:
    """Write the verified binary as the one file DEST/BINARY_NAME, mode BINARY_MODE.

    The file is created, never opened if it exists (O_EXCL also refuses a link, dangling or
    not), and its mode is set on the open file, so the umask does not matter."""
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / BINARY_NAME
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, BINARY_MODE)
    except FileExistsError:
        raise FetchError(f"{target} already exists; it is not replaced") from None
    except OSError as exc:
        raise FetchError(f"cannot create {target}: {exc}") from None
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        os.fchmod(out.fileno(), BINARY_MODE)
    return BINARY_NAME


def fetch(lock: Path, name: str, arch: str, dest: Path, members: list[str] | None,
          get=download) -> list[str]:
    if arch not in ARCHES:
        raise LockError(f"unsupported architecture {arch!r} (want {', '.join(ARCHES)})")
    data = load(lock)
    if name not in data:
        raise LockError(f"{lock} has no entry {name!r}")
    files = data[name]["files"]
    keys = [k for k in ("noarch", arch) if k in files]
    binary = any(BINARY.match(files[k]["url"]) for k in keys)
    if binary and members:
        raise LockError(f"{name} is a single binary: --member applies to archives only")
    blobs = []
    for key in keys:
        blob = get(files[key]["url"])
        if "size" in files[key] and len(blob) != files[key]["size"]:
            raise FetchError(f"{name}.{key}: the download is {len(blob)} bytes, the lock says "
                             f"{files[key]['size']}; nothing extracted")
        verify(blob, files[key]["sha256"], f"{name}.{key}")
        blobs.append(blob)
    if binary:  # load() allows a binary entry no other file, so this is its one blob
        return [write_binary(blobs[0], dest)]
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
    if any(BINARY.match(f["url"]) for f in entry["files"].values()):
        print(f"fetch_verified: {args.name} {entry['version']} ({args.arch}) verified; written "
              f"as {args.dest / BINARY_NAME}, mode {BINARY_MODE:04o}")
    else:
        print(f"fetch_verified: {args.name} {entry['version']} ({args.arch}) verified; "
              f"{len(names)} members extracted into {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
