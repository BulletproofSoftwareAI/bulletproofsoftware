"""build/fetch_verified.py and build/third-party.lock, offline.

Downloads are replaced by an in-memory getter: the checksum gate, extraction
and the lock rules are what is tested; the real downloads run in every image
build (tests/container/test_images.py checks the shipped versions).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import os
import re
import stat
import sys
import tarfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK = REPO_ROOT / "build" / "third-party.lock"
# The build date the lock tests run as (load() takes the UTC date now by default).
TODAY = dt.date(2026, 11, 20)
sys.path.insert(0, str(REPO_ROOT / "build"))
import fetch_verified as fv  # noqa: E402


def tarball(files: dict[str, bytes], mode: str = "w:gz", symlinks: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return buf.getvalue()


def write_lock(tmp_path: Path, blobs: dict[str, bytes], name: str = "tool") -> Path:
    lines = [f"[{name}]", 'version = "1.2.3"', 'published = "2026-10-01"', 'pinned = "2026-11-08"',
             'rule = "cooled"', 'license = "MIT"', 'source = "https://github.com/o/r/releases/tag/v1.2.3"']
    for key, blob in blobs.items():
        lines += [f"[{name}.files.{key}]",
                  f'url = "https://github.com/o/r/releases/download/v1.2.3/tool-{key}.tar.gz"',
                  f'sha256 = "{hashlib.sha256(blob).hexdigest()}"']
    path = tmp_path / "third-party.lock"
    path.write_text("\n".join(lines) + "\n")
    return path


def getter(blobs: dict[str, bytes]):
    def get(url: str) -> bytes:
        key = url.rsplit("tool-", 1)[1].split(".tar", 1)[0]
        return blobs[key]
    return get


def test_fetch_verifies_then_extracts_noarch_and_the_arch(tmp_path):
    blobs = {"noarch": tarball({"etc/a": b"n"}), "amd64": tarball({"bin/x": b"amd"}),
             "arm64": tarball({"bin/x": b"arm"})}
    lock = write_lock(tmp_path, blobs)
    dest = tmp_path / "out"
    names = fv.fetch(lock, "tool", "arm64", dest, None, get=getter(blobs))
    assert names == ["etc/a", "bin/x"]
    assert (dest / "bin" / "x").read_bytes() == b"arm" and (dest / "etc" / "a").read_bytes() == b"n"


def test_a_wrong_checksum_extracts_nothing(tmp_path):
    blobs = {"amd64": tarball({"bin/x": b"amd"}), "arm64": tarball({"bin/x": b"arm"})}
    lock = write_lock(tmp_path, blobs)
    tampered = {**blobs, "arm64": tarball({"bin/x": b"evil"})}
    dest = tmp_path / "out"
    with pytest.raises(fv.FetchError, match="does not match the lock"):
        fv.fetch(lock, "tool", "arm64", dest, None, get=getter(tampered))
    assert not dest.exists()


def test_members_are_selected_and_must_exist(tmp_path):
    blobs = {"amd64": tarball({"caddy": b"bin", "LICENSE": b"l", "README.md": b"r"}),
             "arm64": tarball({"caddy": b"bin", "LICENSE": b"l"})}
    lock = write_lock(tmp_path, blobs)
    dest = tmp_path / "out"
    assert fv.fetch(lock, "tool", "amd64", dest, ["caddy", "LICENSE"], get=getter(blobs)) == [
        "caddy", "LICENSE"]
    assert sorted(p.name for p in dest.iterdir()) == ["LICENSE", "caddy"]
    with pytest.raises(fv.FetchError, match="no member nope"):
        fv.fetch(lock, "tool", "arm64", tmp_path / "out2", ["nope"], get=getter(blobs))


def test_an_entry_without_an_architecture_fetches_its_noarch_file_only(tmp_path):
    """Plan Revision 6, call 14: the fonts are one archive for every architecture."""
    blobs = {"noarch": tarball({"fonts/a.woff2": b"wOF2", "LICENSE.txt": b"OFL"})}
    lock = write_lock(tmp_path, blobs)
    for arch in fv.ARCHES:
        dest = tmp_path / arch
        assert fv.fetch(lock, "tool", arch, dest, ["fonts/a.woff2"], get=getter(blobs)) == [
            "fonts/a.woff2"]
        assert (dest / "fonts" / "a.woff2").read_bytes() == b"wOF2"


def test_an_entry_with_one_architecture_is_still_refused(tmp_path):
    blobs = {"noarch": tarball({"a": b""}), "amd64": tarball({"a": b""})}
    with pytest.raises(fv.LockError, match=re.escape("tool: needs files for amd64, arm64")):
        fv.load(write_lock(tmp_path, blobs), today=TODAY)


def test_an_entry_with_no_file_is_refused(tmp_path):
    lock = write_lock(tmp_path, {})
    lock.write_text(lock.read_text() + "[tool.files]\n")
    with pytest.raises(fv.LockError, match=re.escape("tool: needs a noarch file, or files for "
                                                     "amd64, arm64")):
        fv.load(lock, today=TODAY)


def test_members_outside_the_destination_are_refused(tmp_path):
    blobs = {"amd64": tarball({"../escape": b"x"}), "arm64": tarball({"ok": b"x"})}
    lock = write_lock(tmp_path, blobs)
    with pytest.raises(tarfile.TarError):
        fv.fetch(lock, "tool", "amd64", tmp_path / "out", None, get=getter(blobs))
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("arch", ["riscv64", "", "x86_64", "aarch64"])
def test_unsupported_architectures_are_refused(tmp_path, arch):
    blobs = {"amd64": tarball({"a": b""}), "arm64": tarball({"a": b""})}
    with pytest.raises(fv.LockError, match="unsupported architecture"):
        fv.fetch(write_lock(tmp_path, blobs), "tool", arch, tmp_path / "o", None, get=getter(blobs))


@pytest.mark.parametrize("edit, message", [
    (lambda t: t.replace("https://github.com/o/r/releases/download", "http://github.com/o/r/releases/download"),
     "https GitHub release archive"),
    (lambda t: t.replace("https://github.com/o/r/releases/download", "https://example.com/o/r/releases/download"),
     "https GitHub release archive"),
    (lambda t: t.replace('version = "1.2.3"', 'version = "1.2.4"'), "source must be an https URL naming"),
    (lambda t: t.replace('source = "https://github.com/o/r/releases/tag/v1.2.3"',
                         'source = "http://github.com/o/r/releases/tag/v1.2.3"'),
     "source must be an https URL naming version 1.2.3"),
    # Only the URL disagrees: a substring of the version is not the version.
    (lambda t: t.replace("download/v1.2.3/tool-amd64", "download/v1.2.30/tool-amd64"),
     "tool.amd64: url does not name version 1.2.3"),
    # A pre-release behind the pinned version, in a URL whose sha256 still matches.
    (lambda t: t.replace("download/v1.2.3/tool-amd64", "download/v1.2.3-rc1/tool-amd64"),
     "tool.amd64: url does not name version 1.2.3"),
    # The date rules are enforced by the build, not only by these tests (Gemini round-2 LOW 3).
    (lambda t: t.replace('published = "2026-10-01"', 'published = "2026-10-26"'),
     "tool: a cooled pin must be published at least 14 full days before it is pinned (15 dates, "
     "as the lock records dates only): published 2026-10-26, pinned 2026-11-08"),
    (lambda t: t.replace('published = "2026-10-01"', 'published = "2026-11-09"')
                .replace('rule = "cooled"', 'rule = "security"\nfixes = ["CVE-1-2"]'),
     "tool: published 2026-11-09 is after pinned 2026-11-08"),
    (lambda t: t.replace('pinned = "2026-11-08"', 'pinned = "2026-11-21"'),
     "tool: pinned 2026-11-21 is in the future"),
    (lambda t: t.replace('published = "2026-10-01"', 'published = "1 Oct 2026"'),
     "tool: published must be a YYYY-MM-DD date"),
    (lambda t: t.replace('pinned = "2026-11-08"', 'pinned = 2026-11-08'),
     "tool: pinned must be a YYYY-MM-DD date"),
    (lambda t: t.replace('rule = "cooled"', 'rule = "latest"'), "rule must be cooled, security or exception"),
    (lambda t: t.replace('rule = "cooled"', 'rule = "security"'), "must list fixes"),
    (lambda t: t.replace('license = "MIT"\n', ""), "missing license"),
    (lambda t: t[:t.index("[tool.files.arm64]")], "needs files for amd64, arm64"),
])
def test_lock_rules(tmp_path, edit, message):
    blobs = {"amd64": tarball({"a": b""}), "arm64": tarball({"a": b""})}
    lock = write_lock(tmp_path, blobs)
    lock.write_text(edit(lock.read_text()))
    with pytest.raises(fv.LockError, match=re.escape(message)):
        fv.load(lock, today=TODAY)


def test_a_security_pin_skips_the_cooldown_but_not_the_dates(tmp_path):
    blobs = {"amd64": tarball({"a": b""}), "arm64": tarball({"a": b""})}
    lock = write_lock(tmp_path, blobs)
    lock.write_text(lock.read_text().replace('published = "2026-10-01"', 'published = "2026-11-07"')
                    .replace('rule = "cooled"', 'rule = "security"\nfixes = ["CVE-1-2"]'))
    assert fv.load(lock, today=TODAY)["tool"]["rule"] == "security"


@pytest.mark.parametrize("published, ok", [
    ("2026-10-24", True),   # 15 dates before pinning: at least 14 full days
    ("2026-10-25", False),  # 14 dates: as little as 13 days and 1 s (23:59:59 to 00:00:00)
])
def test_the_cooldown_is_14_full_days_in_dates(tmp_path, published, ok):
    """The lock has dates only, so cooled means 15 dates between published and
    pinned; pinned is not after today, so every build is at least that old."""
    blobs = {"amd64": tarball({"a": b""}), "arm64": tarball({"a": b""})}
    lock = write_lock(tmp_path, blobs)
    lock.write_text(lock.read_text().replace('published = "2026-10-01"', f'published = "{published}"'))
    if ok:
        fv.load(lock, today=dt.date(2026, 11, 8))  # buildable on its pinning date
    else:
        with pytest.raises(fv.LockError, match="at least 14 full days before it is pinned"):
            fv.load(lock, today=TODAY)


def test_today_is_the_utc_date_by_default(tmp_path):
    """Without today=, load() takes the UTC date now: a pin dated tomorrow fails."""
    blobs = {"amd64": tarball({"a": b""}), "arm64": tarball({"a": b""})}
    lock = write_lock(tmp_path, blobs)
    tomorrow = (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)).isoformat()
    lock.write_text(lock.read_text().replace('pinned = "2026-11-08"', f'pinned = "{tomorrow}"'))
    with pytest.raises(fv.LockError, match="is in the future"):
        fv.load(lock)


def test_short_or_uppercase_checksums_are_refused(tmp_path):
    blobs = {"amd64": tarball({"a": b""}), "arm64": tarball({"a": b""})}
    lock = write_lock(tmp_path, blobs)
    digest = hashlib.sha256(blobs["amd64"]).hexdigest()
    for bad in (digest[:63], digest.upper()):
        lock.write_text(write_lock(tmp_path, blobs).read_text().replace(digest, bad))
        with pytest.raises(fv.LockError, match="64 lowercase hex"):
            fv.load(lock)


@pytest.mark.parametrize("url, ok", [
    ("https://dl.google.com/go/go1.26.10.linux-amd64.tar.gz", True),
    ("https://dl.google.com/go/go1.26.10.linux-arm64.tar.gz", True),
    ("https://dl.google.com/go/go1.26.10.darwin-arm64.tar.gz", False),
    ("https://dl.google.com/go/go1.26.10.linux-amd64.zip", False),
    ("https://dl.google.com/other/go1.26.10.linux-amd64.tar.gz", False),
    ("http://dl.google.com/go/go1.26.10.linux-amd64.tar.gz", False),
    ("https://dl.google.com.example.net/go/go1.26.10.linux-amd64.tar.gz", False),
    ("https://go.dev/dl/go1.26.10.linux-amd64.tar.gz", False),
])
def test_go_toolchain_archives_are_the_only_other_origin(url, ok):
    assert bool(fv.URL.match(url)) is ok


@pytest.mark.parametrize("url, ok", [
    ("https://registry.npmjs.org/@ibm/plex-sans/-/plex-sans-1.1.0.tgz", True),
    ("https://registry.npmjs.org/@ibm/plex-sans-condensed/-/plex-sans-condensed-1.1.0.tgz", True),
    # Exactly these two packages, each with its own file name.
    ("https://registry.npmjs.org/@ibm/plex-sans/-/plex-sans-condensed-1.1.0.tgz", False),
    ("https://registry.npmjs.org/@ibm/plex-mono/-/plex-mono-1.1.0.tgz", False),
    ("https://registry.npmjs.org/@ibm/plex-serif/-/plex-serif-1.1.0.tgz", False),
    ("https://registry.npmjs.org/@evil/plex-sans/-/plex-sans-1.1.0.tgz", False),
    ("https://registry.npmjs.org/plex-sans/-/plex-sans-1.1.0.tgz", False),
    ("https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz", False),
    ("http://registry.npmjs.org/@ibm/plex-sans/-/plex-sans-1.1.0.tgz", False),
    ("https://registry.npmjs.org.example.net/@ibm/plex-sans/-/plex-sans-1.1.0.tgz", False),
    ("https://registry.yarnpkg.com/@ibm/plex-sans/-/plex-sans-1.1.0.tgz", False),
    ("https://registry.npmjs.org/@ibm/plex-sans/-/plex-sans-1.1.0.tar.gz", False),
    ("https://registry.npmjs.org/@ibm/plex-sans/-/plex-sans-latest.tgz", False),
])
def test_the_npm_registry_is_an_origin_for_the_plex_fonts_only(url, ok):
    """Plan Revision 6, call 14: one more origin, the npm registry, for exactly the two
    IBM Plex packages, as .tgz files named by their own package and a version."""
    assert bool(fv.URL.match(url)) is ok


@pytest.mark.parametrize("url, version, ok", [
    ("https://dl.google.com/go/go1.26.10.linux-amd64.tar.gz", "1.26.10", True),
    ("https://dl.google.com/go/go1.26.10.linux-amd64.tar.gz", "1.26.1", False),
    ("https://dl.google.com/go/go1.26.10.linux-amd64.tar.gz", "26.10", False),
    ("https://dl.google.com/go/go1.26.10.linux-amd64.tar.gz", "1.26", False),
    ("https://github.com/o/r/releases/download/v3.2.3.2/s6-overlay-noarch.tar.xz", "3.2.3.2", True),
    ("https://github.com/o/r/releases/download/v3.2.3.2/s6-overlay-noarch.tar.xz", "3.2.3", False),
    ("https://github.com/o/r/releases/download/v13.2.3/t.tar.gz", "3.2.3", False),
    ("https://go.dev/dl/#go1.26.10", "1.26.10", True),
    ("https://go.dev/dl/#go1.26.100", "1.26.10", False),
    # A pre-release or build of the version is not the version (Gemini round-2 LOW 1).
    ("https://github.com/o/r/releases/download/v1.2.3-rc1/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3/t-1.2.3-rc.1.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3_alpha/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3.beta2/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3+build4/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3~pre1/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3-dev/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3b1/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3-a1/t.tar.gz", "1.2.3", False),
    ("https://dl.google.com/go/go1.26.10rc1.linux-amd64.tar.gz", "1.26.10", False),
    ("https://github.com/o/r/releases/download/v1.2.3-RC1/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3-canary.4/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3-next.1/t.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3-unstable/t.tar.gz", "1.2.3", False),
    # The tag names the version but the file names another one.
    ("https://github.com/o/r/releases/download/v1.2.3/t-1.2.4.tar.gz", "1.2.3", False),
    ("https://github.com/o/r/releases/download/v1.2.3/t-1.2.3.1-linux.tar.gz", "1.2.3", False),
    # Architecture and platform words after the version still name it.
    ("https://github.com/o/r/releases/download/v1.2.3/t-1.2.3-amd64.tar.gz", "1.2.3", True),
    ("https://github.com/o/r/releases/download/v1.2.3/t-1.2.3_arm64.tar.gz", "1.2.3", True),
    ("https://github.com/o/r/releases/download/v1.2.3/t-1.2.3-aarch64.tar.xz", "1.2.3", True),
    ("https://github.com/o/r/releases/download/v1.2.3/t-1.2.3.darwin-arm64.tar.gz", "1.2.3", True),
    ("https://github.com/o/r/releases/download/v3.2.3.2/s6-overlay-x86_64.tar.xz", "3.2.3.2", True),
    # Digits elsewhere in the owner or repository name are not a second version.
    ("https://github.com/o2.0/r/releases/download/v1.2.3/t.tar.gz", "1.2.3", True),
])
def test_names_version_is_exact(url, version, ok):
    assert fv.names_version(url, version) is ok


@pytest.mark.parametrize("url, ok", [
    ("https://registry.npmjs.org/@xterm/xterm/-/xterm-6.0.0.tgz", True),
    ("https://registry.npmjs.org/@xterm/addon-fit/-/addon-fit-0.11.0.tgz", True),
    # Exactly these two packages of the scope, each with its own file name.
    ("https://registry.npmjs.org/@xterm/xterm/-/addon-fit-0.11.0.tgz", False),
    ("https://registry.npmjs.org/@xterm/addon-fit/-/xterm-6.0.0.tgz", False),
    ("https://registry.npmjs.org/@xterm/addon-webgl/-/addon-webgl-0.19.0.tgz", False),
    ("https://registry.npmjs.org/@xterm/headless/-/headless-6.0.0.tgz", False),
    ("https://registry.npmjs.org/xterm/-/xterm-5.3.0.tgz", False),
    ("https://registry.npmjs.org/@evil/xterm/-/xterm-6.0.0.tgz", False),
    ("https://registry.npmjs.org/@ibm/xterm/-/xterm-6.0.0.tgz", False),
    ("https://registry.npmjs.org/@xterm/plex-sans/-/plex-sans-1.1.0.tgz", False),
    ("http://registry.npmjs.org/@xterm/xterm/-/xterm-6.0.0.tgz", False),
    ("https://registry.npmjs.org.example.net/@xterm/xterm/-/xterm-6.0.0.tgz", False),
    ("https://registry.yarnpkg.com/@xterm/xterm/-/xterm-6.0.0.tgz", False),
    ("https://registry.npmjs.org/@xterm/xterm/-/xterm-6.0.0.tar.gz", False),
    ("https://registry.npmjs.org/@xterm/xterm/-/xterm-latest.tgz", False),
    ("https://registry.npmjs.org/@xterm/xterm/-/xterm-6.1.0-beta.338.tgz", False),
    ("https://registry.npmjs.org/@xterm/xterm/-/../../left-pad/-/xterm-6.0.0.tgz", False),
])
def test_the_npm_registry_is_an_origin_for_the_two_xterm_packages_too(url, ok):
    """Task 4.4: the Terminal page's screen, @xterm/xterm and @xterm/addon-fit, as strict as the
    fonts' branch: these two packages only, as .tgz files named by their own package and a
    plain version."""
    assert bool(fv.URL.match(url)) is ok


@pytest.mark.parametrize("url, ok", [
    ("https://registry.npmjs.org/ghostty-web/-/ghostty-web-0.4.0.tgz", True),
    # The unscoped package only, under its own name, a plain version, a .tgz.
    ("https://registry.npmjs.org/@coder/ghostty-web/-/ghostty-web-0.4.0.tgz", False),
    ("https://registry.npmjs.org/@xterm/ghostty-web/-/ghostty-web-0.4.0.tgz", False),
    ("https://registry.npmjs.org/ghostty-web/-/xterm-6.0.0.tgz", False),
    ("https://registry.npmjs.org/ghostty-web-fork/-/ghostty-web-fork-0.4.0.tgz", False),
    ("https://registry.npmjs.org/ghostty/-/ghostty-0.4.0.tgz", False),
    ("https://registry.npmjs.org/ghostty-web/-/ghostty-web-0.4.0-next.25.g835eb27.tgz", False),
    ("https://registry.npmjs.org/ghostty-web/-/ghostty-web-latest.tgz", False),
    ("https://registry.npmjs.org/ghostty-web/-/ghostty-web-0.4.0.tar.gz", False),
    ("http://registry.npmjs.org/ghostty-web/-/ghostty-web-0.4.0.tgz", False),
    ("https://registry.npmjs.org.example.net/ghostty-web/-/ghostty-web-0.4.0.tgz", False),
    ("https://registry.npmjs.org/ghostty-web/-/../../left-pad/-/ghostty-web-0.4.0.tgz", False),
])
def test_the_npm_registry_is_an_origin_for_ghostty_web_too(url, ok):
    """Task 4.4, the owner's ruling W2: the Terminal page's screen, the unscoped ghostty-web
    package, as strict as the xterm branch: that package only, a .tgz named by it and a plain
    version (no pre-release such as the registry's `next`)."""
    assert bool(fv.URL.match(url)) is ok


@pytest.mark.parametrize("url, ok", [
    ("https://registry.npmjs.org/better-sqlite3/-/better-sqlite3-13.2.0.tgz", True),
    # The unscoped package only, under its own name, a plain version, a .tgz.
    ("https://registry.npmjs.org/@evil/better-sqlite3/-/better-sqlite3-13.2.0.tgz", False),
    ("https://registry.npmjs.org/better-sqlite3/-/sqlite3-5.1.7.tgz", False),
    ("https://registry.npmjs.org/sqlite3/-/sqlite3-5.1.7.tgz", False),
    ("https://registry.npmjs.org/better-sqlite3-multiple-ciphers/-/better-sqlite3-multiple-ciphers-12.4.1.tgz", False),
    ("https://registry.npmjs.org/better-sqlite3/-/better-sqlite3-13.2.0-beta.1.tgz", False),
    ("https://registry.npmjs.org/better-sqlite3/-/better-sqlite3-latest.tgz", False),
    ("https://registry.npmjs.org/better-sqlite3/-/better-sqlite3-13.2.0.tar.gz", False),
    ("http://registry.npmjs.org/better-sqlite3/-/better-sqlite3-13.2.0.tgz", False),
    ("https://registry.npmjs.org.example.net/better-sqlite3/-/better-sqlite3-13.2.0.tgz", False),
    ("https://registry.npmjs.org/better-sqlite3/-/../../left-pad/-/better-sqlite3-13.2.0.tgz", False),
])
def test_the_npm_registry_is_an_origin_for_better_sqlite3_too(url, ok):
    """Task 2.2: from 13.0.0 better-sqlite3 publishes its prebuilt bindings only inside its
    npm package, so memory's pin is that package's tarball: the unscoped package only, a .tgz
    named by it and a plain version."""
    assert bool(fv.URL.match(url)) is ok


# --- a single release binary: ttyd (Task 4.4; spec M4 open call N12, option b) ----------------

TTYD = "https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd"


@pytest.mark.parametrize("url, ok", [
    (f"{TTYD}.x86_64", True),
    (f"{TTYD}.aarch64", True),
    # An architecture the stack does not build for, or no architecture.
    (f"{TTYD}.armhf", False), (f"{TTYD}.riscv64", False), (f"{TTYD}.i686", False),
    (f"{TTYD}.win32.exe", False), (f"{TTYD}", False), (f"{TTYD}.", False),
    (f"{TTYD}.x86_64.sig", False), (f"{TTYD}.x86_64 ", False), (f"{TTYD}.x86_64\n", False),
    (f"{TTYD}.X86_64", False),
    # A name with a path separator, encoded or not; a query; a fragment.
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/sub/ttyd.x86_64", False),
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/..%2fttyd.x86_64", False),
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64/..", False),
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64?x=1", False),
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64#x", False),
    # Another file of the release, another project, another host, another scheme.
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/SHA256SUMS", False),
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/other.x86_64", False),
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd2.x86_64", False),
    ("https://github.com/evil/ttyd/releases/download/1.7.7/ttyd.x86_64", False),
    ("https://github.com/tsl0922/other/releases/download/1.7.7/ttyd.x86_64", False),
    ("https://github.com/o/r/releases/download/v1.2.3/tool.x86_64", False),
    ("https://github.com/o/r/releases/download/v1.2.3/tool", False),
    ("https://github.com.example.net/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64", False),
    ("https://raw.githubusercontent.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64", False),
    ("http://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64", False),
    # Not a release download, or a tag that is not a plain version.
    ("https://github.com/tsl0922/ttyd/archive/1.7.7/ttyd.x86_64", False),
    ("https://github.com/tsl0922/ttyd/releases/latest/download/ttyd.x86_64", False),
    ("https://github.com/tsl0922/ttyd/releases/download/latest/ttyd.x86_64", False),
    ("https://github.com/tsl0922/ttyd/releases/download/1.7.7-rc1/ttyd.x86_64", False),
])
def test_the_one_release_binary_is_ttyd_for_the_two_architectures(url, ok):
    """Every origin but this one is an archive. The binary branch is one project's release,
    a plain version as the tag and the file ttyd.<machine> for x86_64 or aarch64, nothing after."""
    assert bool(fv.URL.match(url)) is ok
    assert bool(fv.BINARY.match(url)) is ok
    if not ok:  # and no other branch lets a non-archive through
        assert not fv.URL.match(url)


def binary_lock(tmp_path: Path, blobs: dict[str, bytes], edit=lambda text: text) -> Path:
    lines = ["[ttyd]", 'version = "1.7.7"', 'published = "2024-03-30"', 'pinned = "2026-11-08"',
             'rule = "cooled"', 'license = "MIT"',
             'source = "https://github.com/tsl0922/ttyd/releases/tag/1.7.7"']
    for key, blob in blobs.items():
        machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(key, key)
        lines += [f"[ttyd.files.{key}]", f'url = "{TTYD}.{machine}"',
                  f'sha256 = "{hashlib.sha256(blob).hexdigest()}"']
    path = tmp_path / "third-party.lock"
    path.write_text(edit("\n".join(lines) + "\n"))
    return path


def binary_getter(blobs: dict[str, bytes], asked: list[str] | None = None):
    def get(url: str) -> bytes:
        if asked is not None:
            asked.append(url)
        return blobs[{"x86_64": "amd64", "aarch64": "arm64"}[url.rsplit(".", 1)[1]]]
    return get


ELF = {"amd64": b"\x7fELF-amd64-" + b"a" * 64, "arm64": b"\x7fELF-arm64-" + b"b" * 64}


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
@pytest.mark.parametrize("umask", [0o022, 0o077, 0o000])
def test_a_binary_is_verified_then_written_as_one_file_0755(tmp_path, arch, umask):
    """Only the build's architecture is downloaded; the file is DEST/ttyd, a regular file, mode
    0755 whatever the umask, with exactly the verified bytes; nothing else is created."""
    lock = binary_lock(tmp_path, ELF)
    dest = tmp_path / "out" / "libexec"
    asked: list[str] = []
    old = os.umask(umask)
    try:
        names = fv.fetch(lock, "ttyd", arch, dest, None, get=binary_getter(ELF, asked))
    finally:
        os.umask(old)
    assert names == ["ttyd"]
    assert asked == [f"{TTYD}.{'x86_64' if arch == 'amd64' else 'aarch64'}"]
    assert [p.name for p in dest.iterdir()] == ["ttyd"]
    info = os.lstat(dest / "ttyd")
    assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o755
    assert (dest / "ttyd").read_bytes() == ELF[arch]


def test_a_binary_with_a_wrong_checksum_writes_nothing(tmp_path):
    lock = binary_lock(tmp_path, ELF)
    tampered = {**ELF, "arm64": ELF["arm64"] + b"evil"}
    dest = tmp_path / "out"
    with pytest.raises(fv.FetchError, match="does not match the lock"):
        fv.fetch(lock, "ttyd", "arm64", dest, None, get=binary_getter(tampered))
    assert not dest.exists()
    # The other architecture's bytes are not this one's either.
    swapped = {"amd64": ELF["arm64"], "arm64": ELF["amd64"]}
    with pytest.raises(fv.FetchError, match="does not match the lock"):
        fv.fetch(lock, "ttyd", "amd64", dest, None, get=binary_getter(swapped))
    assert not dest.exists()


def test_a_binary_is_never_unpacked_or_run(tmp_path, monkeypatch):
    """A tarball served as the binary is written as the one file, not extracted; no process is
    started and tarfile is not opened."""
    import subprocess
    evil = tarball({"../escape": b"x", "ttyd": b"y"})
    blobs = {"amd64": evil, "arm64": evil}
    lock = binary_lock(tmp_path, blobs)

    def refuse(*args, **kwargs):
        raise AssertionError("a binary must not be opened as an archive or executed")
    for target, name in ((tarfile, "open"), (subprocess, "run"), (subprocess, "Popen"),
                         (os, "system"), (os, "execv"), (os, "execve"), (os, "posix_spawn")):
        monkeypatch.setattr(target, name, refuse)
    dest = tmp_path / "out"
    assert fv.fetch(lock, "ttyd", "amd64", dest, None, get=binary_getter(blobs)) == ["ttyd"]
    assert (dest / "ttyd").read_bytes() == evil
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out", "third-party.lock"]


def test_a_binary_takes_no_member_and_never_replaces_a_file(tmp_path):
    lock = binary_lock(tmp_path, ELF)
    with pytest.raises(fv.LockError, match="--member"):
        fv.fetch(lock, "ttyd", "arm64", tmp_path / "m", ["ttyd"], get=binary_getter(ELF))
    assert not (tmp_path / "m").exists()
    # An existing file, or a link (even a dangling one), at DEST/ttyd is not followed or replaced.
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "ttyd").write_bytes(b"old")
    with pytest.raises(fv.FetchError, match="already exists"):
        fv.fetch(lock, "ttyd", "arm64", dest, None, get=binary_getter(ELF))
    assert (dest / "ttyd").read_bytes() == b"old"
    (dest / "ttyd").unlink()
    (dest / "ttyd").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(fv.FetchError, match="already exists"):
        fv.fetch(lock, "ttyd", "arm64", dest, None, get=binary_getter(ELF))
    assert not (tmp_path / "elsewhere").exists()


def served(monkeypatch, blobs: dict[str, bytes]) -> list[str]:
    """Replace the network under fv.download (urllib's urlopen): no test reaches a host."""
    asked: list[str] = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout=None):
        asked.append(request.full_url)
        return Response(binary_getter(blobs)(request.full_url))
    monkeypatch.setattr(fv.urllib.request, "urlopen", urlopen)
    return asked


def test_main_reports_the_binary_and_exits_like_the_archives(tmp_path, capsys, monkeypatch):
    lock = binary_lock(tmp_path, ELF)
    asked = served(monkeypatch, ELF)
    assert fv.main([str(lock), "ttyd", "arm64", str(tmp_path / "out")]) == 0
    assert asked == [f"{TTYD}.aarch64"]
    assert "ttyd 1.7.7 (arm64) verified" in capsys.readouterr().out
    assert stat.S_IMODE(os.lstat(tmp_path / "out" / "ttyd").st_mode) == 0o755
    served(monkeypatch, {**ELF, "arm64": b"other"})
    assert fv.main([str(lock), "ttyd", "arm64", str(tmp_path / "bad")]) == 1
    assert "does not match the lock" in capsys.readouterr().err
    assert not (tmp_path / "bad").exists()
    assert fv.main([str(lock), "ttyd", "riscv64", str(tmp_path / "bad")]) == 2
    assert fv.main([str(lock), "ttyd", "arm64", str(tmp_path / "bad"), "--member", "ttyd"]) == 2
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("edit, message", [
    # The URL and the entry disagree on the version (the tag, then the whole entry).
    (lambda t: t.replace("download/1.7.7/ttyd.x86_64", "download/1.7.6/ttyd.x86_64"),
     "ttyd.amd64: url does not name version 1.7.7"),
    (lambda t: t.replace('version = "1.7.7"', 'version = "1.7.8"'),
     "source must be an https URL naming version 1.7.8"),
    (lambda t: t.replace('version = "1.7.7"', 'version = "1.7.8"').replace("tag/1.7.7", "tag/1.7.8"),
     "ttyd.amd64: url does not name version 1.7.8"),
    # Each architecture gets its own machine's file.
    (lambda t: t.replace("ttyd.x86_64", "ttyd.aarch64"),
     "ttyd.amd64: url names the aarch64 binary, not x86_64"),
    (lambda t: t.replace("ttyd.aarch64", "ttyd.x86_64"),
     "ttyd.arm64: url names the x86_64 binary, not aarch64"),
    # An architecture that is not listed, a path separator, an archive beside a binary.
    (lambda t: t.replace("ttyd.aarch64", "ttyd.armhf"), "ttyd.arm64: url must be"),
    (lambda t: t.replace("1.7.7/ttyd.x86_64", "1.7.7/bin/ttyd.x86_64"), "ttyd.amd64: url must be"),
    (lambda t: t.replace("1.7.7/ttyd.x86_64", "1.7.7/..%2fttyd.x86_64"), "ttyd.amd64: url must be"),
    (lambda t: t.replace("download/1.7.7/ttyd.x86_64", "download/1.7.7/ttyd-1.7.7.tar.gz"),
     "ttyd: a release binary needs one file for each of amd64, arm64 and no archive"),
    (lambda t: t[:t.index("[ttyd.files.arm64]")], "ttyd: needs files for amd64, arm64"),
    (lambda t: t.replace('pinned = "2026-11-08"', 'pinned = "2024-04-10"'),
     "ttyd: a cooled pin must be published at least 14 full days before it is pinned"),
])
def test_binary_lock_rules(tmp_path, edit, message):
    lock = binary_lock(tmp_path, ELF, edit)
    with pytest.raises(fv.LockError, match=re.escape(message)):
        fv.load(lock, today=TODAY)


def test_a_binary_entry_has_no_noarch_file(tmp_path):
    """A binary is one machine's: an entry cannot add a noarch file (an archive that would be
    extracted beside it), nor be a noarch binary."""
    extra = ('[ttyd.files.noarch]\nurl = "https://github.com/tsl0922/ttyd/releases/download/1.7.7/'
             f'ttyd-1.7.7.tar.gz"\nsha256 = "{"0" * 64}"\n')
    lock = binary_lock(tmp_path, ELF, lambda t: t + extra)
    with pytest.raises(fv.LockError, match=re.escape(
            "ttyd: a release binary needs one file for each of amd64, arm64 and no archive")):
        fv.load(lock, today=TODAY)
    lock = binary_lock(tmp_path, {"noarch": ELF["amd64"]})
    with pytest.raises(fv.LockError, match=re.escape("ttyd.noarch: url must be")):
        fv.load(lock, today=TODAY)


def test_the_repo_lock_is_valid_and_cooled():
    data = fv.load(LOCK)
    # Task 2.2: better-sqlite3's prebuilt bindings, for memory (its npm tarball, noarch).
    assert set(data) == {"s6-overlay", "go", "plex-sans", "plex-sans-condensed", "ttyd", "xterm",
                         "xterm-addon-fit", "better-sqlite3", "ghostty-web"}
    for name, entry in data.items():
        published = dt.date.fromisoformat(entry["published"])
        pinned = dt.date.fromisoformat(entry["pinned"])
        if entry["rule"] == "cooled":
            assert published <= pinned - dt.timedelta(days=14), name
        # Every entry, go included: the source names exactly this version.
        assert entry["source"].startswith("https://"), name
        assert fv.names_version(entry["source"], entry["version"]), (name, entry["source"])
        for f in entry["files"].values():
            assert fv.names_version(f["url"], entry["version"]), (name, f["url"])
    assert data["s6-overlay"]["source"].endswith(f"/releases/tag/v{data['s6-overlay']['version']}")
    assert data["go"]["source"] == "https://go.dev/dl/#go1.26.12"
    assert set(data["s6-overlay"]["files"]) == {"noarch", "amd64", "arm64"}
    # The Go toolchain that builds Caddy from source (images/front/Dockerfile):
    # 1.26.12 carries the standard-library fixes trivy names for the v1.0.4 front image, under
    # the owner's exception of 2026-12-18 (published 2026-12-08, cooled only from 2026-12-23).
    assert data["go"]["version"] == "1.26.12"
    assert (data["go"]["rule"], data["go"]["ruling"], data["go"]["published"]) == (
        "exception", "owner-2026-12-18", "2026-12-08")
    assert data["go"]["fixes"] == ["CVE-2026-97044", "CVE-2026-97047", "CVE-2026-97048",
                                   "CVE-2026-97049", "CVE-2026-97053"]
    assert {arch: f["sha256"] for arch, f in data["go"]["files"].items()} == {
        "amd64": "625e6b3f7170876645a980a9c5813c1bba8b3182ba2d06f002b8dcbb599b9f1f",
        "arm64": "f9d17b1a3568a74cf5ff519f43de64dd6b90460fb0fc875324b3df8aba991428"}
    assert set(data["go"]["files"]) == {"amd64", "arm64"}
    for arch, f in data["go"]["files"].items():
        assert f["url"] == f"https://dl.google.com/go/go1.26.12.linux-{arch}.tar.gz", arch
    # The fonts (call 14): IBM Plex 1.1.0, SIL OFL 1.1, one npm tarball each, no architecture.
    for name in ("plex-sans", "plex-sans-condensed"):
        entry = data[name]
        assert (entry["version"], entry["license"], entry["rule"]) == ("1.1.0", "OFL-1.1", "cooled")
        assert set(entry["files"]) == {"noarch"}, name
        assert entry["files"]["noarch"]["url"] == (
            f"https://registry.npmjs.org/@ibm/{name}/-/{name}-1.1.0.tgz")
        assert entry["source"] == f"https://www.npmjs.com/package/@ibm/{name}/v/1.1.0"
    # The terminal server (Task 4.4; spec M4 open call N12, option b: Wolfi packages no ttyd):
    # the upstream static binaries of release 1.7.7, one per architecture, MIT.
    ttyd = data["ttyd"]
    assert (ttyd["version"], ttyd["license"], ttyd["rule"], ttyd["published"]) == (
        "1.7.7", "MIT", "cooled", "2024-03-30")
    assert ttyd["source"] == "https://github.com/tsl0922/ttyd/releases/tag/1.7.7"
    assert {arch: (f["url"], f["sha256"]) for arch, f in ttyd["files"].items()} == {
        "amd64": (f"{TTYD}.x86_64",
                  "8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55"),
        "arm64": (f"{TTYD}.aarch64",
                  "b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165")}
    # The Terminal page's screen (Task 4.4): xterm.js and its fit addon, MIT, one npm tarball
    # each, no architecture; the two were published together and neither is a pre-release.
    for name, package, version, sha256 in (
            ("xterm", "xterm", "6.0.0",
             "908e66e04af6c8dc6b00dd3b54de088e2e81e5ed866284fd6c2fb3c2d1c7a3f6"),
            ("xterm-addon-fit", "addon-fit", "0.11.0",
             "26003b4517a132b64e4ff228fd88a5fda3fff5e606c76093f6dcff772e9ecec0")):
        entry = data[name]
        assert (entry["version"], entry["license"], entry["rule"], entry["published"]) == (
            version, "MIT", "cooled", "2025-12-22"), name
        assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", entry["version"]), name
        assert entry["files"] == {"noarch": {
            "url": f"https://registry.npmjs.org/@xterm/{package}/-/{package}-{version}.tgz",
            "sha256": sha256}}, name
        assert entry["source"] == f"https://www.npmjs.com/package/@xterm/{package}/v/{version}"
    for name in ("ttyd", "xterm", "xterm-addon-fit"):
        assert data[name]["pinned"] == "2026-11-18", name
    # The screen since the owner's ruling W2 (Task 4.4): ghostty-web 0.4.0, MIT, one npm
    # tarball, no architecture, published 2025-12-09T03:11:18.721Z (the registry's time).
    ghostty = data["ghostty-web"]
    assert (ghostty["version"], ghostty["license"], ghostty["rule"], ghostty["published"],
            ghostty["pinned"]) == ("0.4.0", "MIT", "cooled", "2025-12-09", "2026-11-21")
    assert ghostty["files"] == {"noarch": {
        "url": "https://registry.npmjs.org/ghostty-web/-/ghostty-web-0.4.0.tgz",
        "sha256": "90bf473b6c7f43ab5e52ee98d8295e04fb1c6b07b928e9795489df1e8cb8802e"}}
    assert ghostty["source"] == "https://www.npmjs.com/package/ghostty-web/v/0.4.0"


# --- the optional size of a file (Task 2.2: better-sqlite3's release assets) -------------


def sized_lock(tmp_path: Path, blobs: dict[str, bytes], sizes: dict[str, object]) -> Path:
    lock = write_lock(tmp_path, blobs)
    text = lock.read_text()
    for key, size in sizes.items():
        anchor = f'tool-{key}.tar.gz"\n'
        text = text.replace(anchor, anchor + f"size = {size}\n")
    lock.write_text(text)
    return lock


def test_a_file_with_a_size_must_be_exactly_that_long(tmp_path):
    blobs = {"amd64": tarball({"bin/x": b"amd"}), "arm64": tarball({"bin/x": b"arm"})}
    lock = sized_lock(tmp_path, blobs, {k: len(v) for k, v in blobs.items()})
    assert fv.fetch(lock, "tool", "arm64", tmp_path / "ok", None, get=getter(blobs)) == ["bin/x"]
    lock = sized_lock(tmp_path, blobs, {"amd64": len(blobs["amd64"]), "arm64": len(blobs["arm64"]) + 1})
    dest = tmp_path / "out"
    with pytest.raises(fv.FetchError, match="bytes, the lock says"):
        fv.fetch(lock, "tool", "arm64", dest, None, get=getter(blobs))
    assert not dest.exists()


@pytest.mark.parametrize("size", ["0", "-5", '"12"', "1.5", "true"])
def test_a_size_is_a_positive_whole_number(tmp_path, size):
    blobs = {"amd64": tarball({"bin/x": b"amd"}), "arm64": tarball({"bin/x": b"arm"})}
    with pytest.raises(fv.LockError, match="size must be a positive whole number of bytes"):
        fv.load(sized_lock(tmp_path, blobs, {"arm64": size}))


def test_the_better_sqlite3_pin_is_its_npm_tarball():
    """Task 2.2 (conductor's ruling): better-sqlite3's own prebuilt binding, which from 13.0.0
    ships only in its npm package (Node-API prebuilds for glibc Linux), so the pin is that
    package's registry tarball, sized and hashed, one archive for both architectures."""
    entry = fv.load(LOCK)["better-sqlite3"]
    assert (entry["version"], entry["rule"], entry["license"], entry["published"], entry["pinned"]) == (
        "13.2.0", "cooled", "MIT", "2026-11-14", "2026-12-19")
    assert entry["source"] == "https://www.npmjs.com/package/better-sqlite3/v/13.2.0"
    assert entry["files"] == {"noarch": {
        "url": "https://registry.npmjs.org/better-sqlite3/-/better-sqlite3-13.2.0.tgz",
        "size": 11623888,
        "sha256": "40487589df3496f2ee0079d22b73c63fccebe7db0e8ee9a2c42421861e321e0b"}}


# --- the owner's exception of 2026-12-18: the Go toolchain 1.26.12, and nothing else ----------

GO_EXC = """[go]
version = "1.26.12"
published = "2026-12-08"
pinned = "2026-12-18"
rule = "exception"
ruling = "owner-2026-12-18"
fixes = ["CVE-2026-97044", "CVE-2026-97047", "CVE-2026-97048", "CVE-2026-97049", "CVE-2026-97053"]
license = "BSD-3-Clause"
source = "https://go.dev/dl/#go1.26.12"

[go.files.amd64]
url = "https://dl.google.com/go/go1.26.12.linux-amd64.tar.gz"
sha256 = "625e6b3f7170876645a980a9c5813c1bba8b3182ba2d06f002b8dcbb599b9f1f"

[go.files.arm64]
url = "https://dl.google.com/go/go1.26.12.linux-arm64.tar.gz"
sha256 = "f9d17b1a3568a74cf5ff519f43de64dd6b90460fb0fc875324b3df8aba991428"
"""
GO_EXC_TODAY = dt.date(2026, 12, 18)
GO_FIXES = '["CVE-2026-97044", "CVE-2026-97047", "CVE-2026-97048", "CVE-2026-97049", "CVE-2026-97053"]'


def test_the_owners_exception_admits_go_1_26_12(tmp_path):
    """Published 2026-12-08, pinned 2026-12-18: 10 dates, not cooled; the exception skips the
    cooldown, while the other date rules still hold."""
    assert fv.EXCEPTIONS == {("go", "1.26.12"): ("owner-2026-12-18", (
        "CVE-2026-97044", "CVE-2026-97047", "CVE-2026-97048", "CVE-2026-97049", "CVE-2026-97053"))}
    lock = tmp_path / "third-party.lock"
    lock.write_text(GO_EXC)
    assert fv.load(lock, today=GO_EXC_TODAY)["go"]["rule"] == "exception"


@pytest.mark.parametrize("edit, message", [
    # Without its ruling, without its fixes, or with neither.
    (lambda t: t.replace('ruling = "owner-2026-12-18"\n', ""),
     "go: an exception pin needs the owner's ruling (ruling)"),
    (lambda t: t.replace(f"fixes = {GO_FIXES}\n", ""), "go: an exception pin must list fixes"),
    (lambda t: t.replace(f"fixes = {GO_FIXES}\n", "fixes = []\n"), "go: an exception pin must list fixes"),
    (lambda t: t.replace('ruling = "owner-2026-12-18"\n', "").replace(f"fixes = {GO_FIXES}\n", ""),
     "go: an exception pin needs the owner's ruling (ruling)"),
    # Another ruling, or other, partial or reordered fixes.
    (lambda t: t.replace('ruling = "owner-2026-12-18"', 'ruling = "owner-2026-12-17"'),
     "go 1.26.12: the exception's ruling is owner-2026-12-18, not owner-2026-12-17"),
    (lambda t: t.replace(GO_FIXES, '["CVE-2026-97044"]'),
     "go 1.26.12: the owner-2026-12-18 exception fixes CVE-2026-97044, CVE-2026-97047"),
    (lambda t: t.replace(GO_FIXES, '["CVE-2026-97053", "CVE-2026-97049", "CVE-2026-97048", '
                                   '"CVE-2026-97047", "CVE-2026-97044"]'),
     "go 1.26.12: the owner-2026-12-18 exception fixes"),
    (lambda t: t.replace(GO_FIXES, '"CVE-2026-97044,CVE-2026-97047,CVE-2026-97048,CVE-2026-97049,'
                                   'CVE-2026-97053"'),
     "go 1.26.12: the owner-2026-12-18 exception fixes"),
    # Another Go version (not ruled), even with the same ruling and fixes.
    (lambda t: t.replace("1.26.12", "1.26.11"), "go 1.26.11: not an exception the owner ruled"),
    # Another entry riding on the ruling.
    (lambda t: t.replace("[go]", "[ttyd]").replace("[go.files", "[ttyd.files"),
     "ttyd 1.26.12: not an exception the owner ruled"),
    # A ruling on a pin that is not an exception, and the young pin as cooled.
    (lambda t: t.replace('rule = "exception"', 'rule = "security"'),
     "go: only an exception pin names a ruling"),
    (lambda t: t.replace('rule = "exception"', 'rule = "cooled"').replace(
        'ruling = "owner-2026-12-18"\n', "").replace(f"fixes = {GO_FIXES}\n", ""),
     "go: a cooled pin must be published at least 14 full days before it is pinned"),
    # The exception skips the cooldown only: the other date rules still hold.
    (lambda t: t.replace('published = "2026-12-08"', 'published = "2026-12-19"'),
     "go: published 2026-12-19 is after pinned 2026-12-18"),
])
def test_the_go_exception_refuses_anything_wider(tmp_path, edit, message):
    lock = tmp_path / "third-party.lock"
    lock.write_text(edit(GO_EXC))
    with pytest.raises(fv.LockError, match=re.escape(message)):
        fv.load(lock, today=GO_EXC_TODAY)
