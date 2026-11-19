"""build/fetch_verified.py and build/third-party.lock, offline.

Downloads are replaced by an in-memory getter: the checksum gate, extraction
and the lock rules are what is tested; the real downloads run in every image
build (tests/container/test_images.py checks the shipped versions).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import re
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
    (lambda t: t.replace('rule = "cooled"', 'rule = "latest"'), "rule must be cooled or security"),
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


def test_the_repo_lock_is_valid_and_cooled():
    data = fv.load(LOCK)
    # Task 2.2: better-sqlite3's prebuilt binding, for memory (one file per architecture).
    assert set(data) == {"s6-overlay", "go", "plex-sans", "plex-sans-condensed", "better-sqlite3"}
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
    assert data["go"]["source"] == "https://go.dev/dl/#go1.26.10"
    assert set(data["s6-overlay"]["files"]) == {"noarch", "amd64", "arm64"}
    # The Go toolchain that builds Caddy from source (images/front/Dockerfile):
    # 1.26.10 carries the standard-library fixes trivy names for Caddy 2.11.7.
    assert data["go"]["version"] == "1.26.10"
    assert set(data["go"]["files"]) == {"amd64", "arm64"}
    for arch, f in data["go"]["files"].items():
        assert f["url"] == f"https://dl.google.com/go/go1.26.10.linux-{arch}.tar.gz", arch
    # The fonts (call 14): IBM Plex 1.1.0, SIL OFL 1.1, one npm tarball each, no architecture.
    for name in ("plex-sans", "plex-sans-condensed"):
        entry = data[name]
        assert (entry["version"], entry["license"], entry["rule"]) == ("1.1.0", "OFL-1.1", "cooled")
        assert set(entry["files"]) == {"noarch"}, name
        assert entry["files"]["noarch"]["url"] == (
            f"https://registry.npmjs.org/@ibm/{name}/-/{name}-1.1.0.tgz")
        assert entry["source"] == f"https://www.npmjs.com/package/@ibm/{name}/v/1.1.0"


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


def test_the_better_sqlite3_pin_is_the_glibc_node_147_release_asset():
    """Task 2.2 (conductor's ruling): better-sqlite3's own prebuilt binding, v12.11.1 for Node
    ABI 147 on glibc Linux, one sized and hashed asset per architecture."""
    entry = fv.load(LOCK)["better-sqlite3"]
    assert (entry["version"], entry["rule"], entry["license"]) == ("12.11.1", "cooled", "MIT")
    assert entry["source"] == "https://github.com/WiseLibs/better-sqlite3/releases/tag/v12.11.1"
    names = {"arm64": "linux-arm64", "amd64": "linux-x64"}
    assert set(entry["files"]) == set(names)
    for arch, f in entry["files"].items():
        assert f["url"] == ("https://github.com/WiseLibs/better-sqlite3/releases/download/v12.11.1/"
                            f"better-sqlite3-v12.11.1-node-v147-{names[arch]}.tar.gz"), arch
        assert isinstance(f["size"], int) and f["size"] > 0, arch
    assert entry["files"]["arm64"]["size"] == 1074678
    assert entry["files"]["amd64"]["size"] == 1114012
