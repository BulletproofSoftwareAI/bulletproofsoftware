"""build/check_tools_lock.py and components.lock's [tools.claude-code], offline (Task 4.1, M4 S1).

Claude Code is pinned in components.lock as [tools.claude-code]: an exact X.Y.Z version, the
linux-x64 and linux-arm64 (glibc) binaries by URL, SHA-256 and size, the publication date and
the 14-day cooldown (the rules of build/third-party.lock, through fetch_verified.check_dates).
Anthropic's release manifest for that version is committed byte for byte beside the lock, at
build/claude-code/<version>/manifest.json with its detached signature; the validator refuses
a lock that disagrees with it. Nothing here downloads or runs Claude Code: the install
one-shot (slice S3) checks the downloaded bytes against the same SHA-256.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK = REPO_ROOT / "components.lock"
sys.path.insert(0, str(REPO_ROOT / "build"))
import fetch_components as fc  # noqa: E402

ORIGIN = "https://downloads.claude.ai/claude-code-releases/"
# The release key's fingerprint as Anthropic's setup page prints it (docs/base-images.md,
# "Claude Code"); typed here independently of the module's constant.
DOCUMENTED_FINGERPRINT = "31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE".replace(" ", "")
VERSION = "2.1.300"
TODAY = dt.date(2026, 11, 17)
PLATFORMS = ("linux-x64", "linux-arm64", "linux-x64-musl", "linux-arm64-musl", "darwin-arm64",
             "darwin-x64", "win32-x64", "win32-arm64")
SHA = {p: hashlib.sha256(p.encode()).hexdigest() for p in PLATFORMS}
SIZE = {p: 331_000_000 + i for i, p in enumerate(PLATFORMS)}
ARCH_PLATFORM = {"amd64": "linux-x64", "arm64": "linux-arm64"}


@pytest.fixture(scope="module")
def ctl():
    """The validator, imported per test so that each test fails on its own before it exists."""
    import check_tools_lock
    return check_tools_lock


def manifest(version: str = VERSION) -> dict:
    """A release manifest in the shape downloads.claude.ai serves (build/claude-code/*/)."""
    return {
        "version": version,
        "manifestSignatureEnforcement": "flag",
        "commit": "0" * 40,
        "buildDate": "2026-10-13T22:39:48Z",
        "platforms": {p: {"binary": "claude.exe" if p.startswith("win32") else "claude",
                          "checksum": SHA[p], "size": SIZE[p]} for p in PLATFORMS},
    }


def entry(version: str = VERSION) -> dict:
    """A valid [tools.claude-code] table for the manifest above."""
    return {
        "version": version,
        "published": "2026-10-14",
        "pinned": "2026-11-17",
        "rule": "cooled",
        "license": "LicenseRef-Anthropic-Proprietary",
        "source": f"{ORIGIN}{version}/manifest.json",
        "files": {arch: {"url": f"{ORIGIN}{version}/{p}/claude", "sha256": SHA[p], "size": SIZE[p]}
                  for arch, p in ARCH_PLATFORM.items()},
    }


def write_manifest(root: Path, data, version: str = VERSION) -> Path:
    path = root / "build" / "claude-code" / version / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data, indent=2))
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write_manifest(tmp_path, manifest())
    return tmp_path


def check(ctl, root: Path, e: dict, today: dt.date = TODAY):
    return ctl.check_tools({"claude-code": e}, root, today)


def toml_lock(e: dict) -> str:
    """components.lock text with one component and the [tools.claude-code] table E."""
    lines = ['[components.governance]', 'repo = "BulletproofSoftwareAI/bulletproof-governance-plugin"',
             'tag = "governance--v0.3.6"', 'commit = "bb6a65dc16bdf7c68a5fcd04c00baf9570989287"',
             'containers = ["workspace"]', "", "[tools.claude-code]"]
    for key, value in e.items():
        if key != "files":
            lines.append(f"{key} = {json.dumps(value)}")
    for arch, f in e.get("files", {}).items():
        lines.append(f"[tools.claude-code.files.{arch}]")
        lines += [f"{k} = {json.dumps(v)}" for k, v in f.items()]
    return "\n".join(lines) + "\n"


# --- a valid entry -----------------------------------------------------------


def test_a_matching_entry_passes(ctl, root):
    tools = check(ctl, root, entry())
    assert set(tools) == {"claude-code"}
    files = tools["claude-code"]["files"]
    assert files["amd64"] == {"url": f"{ORIGIN}{VERSION}/linux-x64/claude",
                              "sha256": SHA["linux-x64"], "size": SIZE["linux-x64"]}
    assert files["arm64"]["sha256"] == SHA["linux-arm64"]


def test_the_origin_is_one_fixed_constant(ctl):
    assert ctl.ORIGIN == ORIGIN
    assert ctl.PLATFORMS == ARCH_PLATFORM


# --- 1. a missing or malformed checksum -------------------------------------


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_a_missing_checksum_is_refused(ctl, root, arch):
    e = entry()
    del e["files"][arch]["sha256"]
    with pytest.raises(ctl.LockError, match=re.escape(f"claude-code.{arch}: missing sha256")):
        check(ctl, root, e)


@pytest.mark.parametrize("value", ["", SHA["linux-x64"].upper(), SHA["linux-x64"][:63],
                                   SHA["linux-x64"] + "0", "g" * 64, " " + SHA["linux-x64"][1:], 0])
def test_a_checksum_that_is_not_64_lowercase_hex_is_refused(ctl, root, value):
    e = entry()
    e["files"]["amd64"]["sha256"] = value
    with pytest.raises(ctl.LockError, match="sha256 must be 64 lowercase hex characters"):
        check(ctl, root, e)


# --- 2. a version younger than the cooldown ----------------------------------


@pytest.mark.parametrize("published", ["2026-11-03", "2026-11-10", "2026-11-17"])
def test_a_version_younger_than_the_cooldown_is_refused(ctl, root, published):
    e = entry()
    e["published"] = published
    with pytest.raises(ctl.LockError, match="at least 14 full days before it is pinned"):
        check(ctl, root, e)


def test_the_cooldown_counts_fifteen_dates_as_the_lock_records_dates_only(ctl, root):
    """Published on 2026-11-02 (at any time) is 14 full days old on 2026-11-17."""
    e = entry()
    e["published"] = "2026-11-02"
    check(ctl, root, e)


def test_a_pin_dated_after_today_is_refused(ctl, root):
    e = entry()
    e["pinned"] = "2026-11-18"
    with pytest.raises(ctl.LockError, match="in the future"):
        check(ctl, root, e)


@pytest.mark.parametrize("rule", ["security", "exempt", ""])
def test_only_the_cooled_rule_is_accepted(ctl, root, rule):
    """No same-vendor security exception: Claude Code is neither a base image nor an OS package
    (docs/plan.md, "Cooldown"), so a younger pin cannot skip the 14 days."""
    e = entry()
    e["rule"] = rule
    with pytest.raises(ctl.LockError, match="rule must be cooled"):
        check(ctl, root, e)


@pytest.mark.parametrize("key", ["published", "pinned"])
@pytest.mark.parametrize("value", [dt.date(2026, 10, 14), "2026-10-14T00:00:00Z", "14 Oct 2026", 20261014])
def test_dates_must_be_quoted_yyyy_mm_dd(ctl, root, key, value):
    e = entry()
    e[key] = value
    with pytest.raises(ctl.LockError, match=f"{key} must be a YYYY-MM-DD date"):
        check(ctl, root, e)


def test_an_unquoted_toml_date_is_refused_through_the_file(ctl, root):
    text = toml_lock(entry()).replace('published = "2026-10-14"', "published = 2026-10-14")
    (root / "components.lock").write_text(text)
    with pytest.raises(ctl.LockError, match="published must be a YYYY-MM-DD date"):
        ctl.load(root / "components.lock", today=TODAY)


# --- 3. an unlisted or missing architecture ----------------------------------


@pytest.mark.parametrize("extra", ["riscv64", "noarch", "x86_64", "aarch64", "amd64-musl",
                                   "linux-x64", "darwin-arm64"])
def test_an_unlisted_architecture_is_refused(ctl, root, extra):
    e = entry()
    e["files"][extra] = copy.deepcopy(e["files"]["amd64"])
    with pytest.raises(ctl.LockError, match=re.escape(f"claude-code: unknown architecture {extra!r}")):
        check(ctl, root, e)


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_a_missing_architecture_is_refused(ctl, root, arch):
    e = entry()
    del e["files"][arch]
    with pytest.raises(ctl.LockError, match="claude-code: needs files for amd64 and arm64"):
        check(ctl, root, e)


@pytest.mark.parametrize("files", [{}, [], "amd64"])
def test_files_must_be_a_table_of_both_architectures(ctl, root, files):
    e = entry()
    e["files"] = files
    with pytest.raises(ctl.LockError, match="claude-code: needs files for amd64 and arm64"):
        check(ctl, root, e)


# --- 4. a URL outside the fixed origin, or not this version's binary ---------


GOOD_URL = f"{ORIGIN}{VERSION}/linux-x64/claude"


@pytest.mark.parametrize("url", [
    GOOD_URL.replace("https://", "http://"),
    GOOD_URL.replace("downloads.claude.ai", "downloads.claude.ai.example.com"),
    GOOD_URL.replace("downloads.claude.ai", "downloads.claude.ai@evil.example"),
    GOOD_URL.replace("downloads.claude.ai", "DOWNLOADS.claude.ai"),
    GOOD_URL.replace("downloads.claude.ai", "downloads.claude.ai:8443"),
    GOOD_URL.replace("downloads.claude.ai", "claude.ai"),
    f"https://evil.example/{GOOD_URL}",
    f"https://storage.googleapis.com/claude-code-dist/claude-code-releases/{VERSION}/linux-x64/claude",
    GOOD_URL.replace("claude-code-releases/", "claude-code-releases/../claude-code-releases/"),
    GOOD_URL.replace("claude-code-releases", "other-releases"),
    GOOD_URL + "?v=1",
    GOOD_URL + "#a",
    GOOD_URL + "/",
    GOOD_URL + ".exe",
    GOOD_URL.replace("linux-x64", "linux-x64-musl"),
    GOOD_URL.replace("linux-x64", "linux-arm64"),
    GOOD_URL.replace("linux-x64", "darwin-x64"),
    GOOD_URL.replace(VERSION, "2.1.299"),
    GOOD_URL.replace(VERSION, "latest"),
    GOOD_URL.replace("/claude", "/install.sh"),
    "https://claude.ai/install.sh",
    "",
    7,
])
def test_a_url_off_the_fixed_origin_or_path_is_refused(ctl, root, url):
    e = entry()
    e["files"]["amd64"]["url"] = url
    with pytest.raises(ctl.LockError, match=re.escape(f"claude-code.amd64: url must be {GOOD_URL}")):
        check(ctl, root, e)


def test_a_missing_url_is_refused(ctl, root):
    e = entry()
    del e["files"]["arm64"]["url"]
    with pytest.raises(ctl.LockError, match=re.escape("claude-code.arm64: missing url")):
        check(ctl, root, e)


@pytest.mark.parametrize("source", [
    f"https://www.npmjs.com/package/@anthropic-ai/claude-code/v/{VERSION}",
    f"{ORIGIN}2.1.299/manifest.json",
    f"{ORIGIN}{VERSION}/manifest.json.sig",
    f"http://downloads.claude.ai/claude-code-releases/{VERSION}/manifest.json",
])
def test_the_source_is_the_release_manifest_of_this_version(ctl, root, source):
    e = entry()
    e["source"] = source
    with pytest.raises(ctl.LockError, match=re.escape(f"claude-code: source must be {ORIGIN}{VERSION}/manifest.json")):
        check(ctl, root, e)


# --- 5. a version that is not an exact release -------------------------------


@pytest.mark.parametrize("version", ["2.1.300-rc1", "2.1.300-beta.1", "2.1.300+build4", "2.1",
                                     "2.1.300.1", "v2.1.300", "02.1.300", "2.1.0300", "latest",
                                     "stable", "", 2.1])
def test_a_version_that_is_not_an_exact_release_is_refused(ctl, root, version):
    e = entry()
    e["version"] = version
    with pytest.raises(ctl.LockError, match="claude-code: version must be an exact X.Y.Z release"):
        check(ctl, root, e)


# --- 6. a lock that disagrees with the manifest committed beside it -----------


def edit_platform(platform: str, key: str, value):
    def edit(m: dict) -> None:
        m["platforms"][platform][key] = value
    return edit


@pytest.mark.parametrize("edit, message", [
    (edit_platform("linux-x64", "checksum", SHA["linux-x64-musl"]),
     "claude-code.amd64: sha256 does not match the release manifest's linux-x64 checksum"),
    (edit_platform("linux-arm64", "checksum", SHA["darwin-arm64"]),
     "claude-code.arm64: sha256 does not match the release manifest's linux-arm64 checksum"),
    (edit_platform("linux-arm64", "size", SIZE["linux-arm64"] + 1),
     "claude-code.arm64: size does not match the release manifest's linux-arm64 size"),
    (edit_platform("linux-x64", "binary", "claude.exe"),
     "release manifest names linux-x64's binary 'claude.exe'"),
    (lambda m: m.update(version="2.1.301"), "release manifest is for version '2.1.301'"),
    (lambda m: m["platforms"].pop("linux-arm64"), "release manifest has no linux-arm64 platform"),
    (lambda m: m.pop("platforms"), "release manifest has no linux-x64 platform"),
    (lambda m: m.update(platforms=[]), "release manifest has no linux-x64 platform"),
    (lambda m: m.update(buildDate="2026-10-15T00:00:00Z"),
     "release manifest's buildDate 2026-10-15T00:00:00Z is after published 2026-10-14"),
    (lambda m: m.update(buildDate="2026-10-13"), "release manifest's buildDate must be"),
    (lambda m: m.pop("buildDate"), "release manifest's buildDate must be"),
])
def test_a_lock_that_disagrees_with_the_committed_manifest_is_refused(ctl, root, edit, message):
    m = manifest()
    edit(m)
    write_manifest(root, m)
    with pytest.raises(ctl.LockError, match=re.escape(message)):
        check(ctl, root, entry())


@pytest.mark.parametrize("arch, key, value, message", [
    ("amd64", "sha256", SHA["linux-x64-musl"], "sha256 does not match the release manifest's linux-x64"),
    ("arm64", "sha256", SHA["linux-x64"], "sha256 does not match the release manifest's linux-arm64"),
    ("amd64", "size", SIZE["linux-x64"] - 1, "size does not match the release manifest's linux-x64"),
])
def test_a_lock_edited_away_from_the_manifest_is_refused(ctl, root, arch, key, value, message):
    e = entry()
    e["files"][arch][key] = value
    with pytest.raises(ctl.LockError, match=re.escape(message)):
        check(ctl, root, e)


def test_a_version_with_no_committed_manifest_is_refused(ctl, tmp_path):
    with pytest.raises(ctl.LockError, match=re.escape(
            f"claude-code: no release manifest at build/claude-code/{VERSION}/manifest.json")):
        check(ctl, tmp_path, entry())


def test_a_manifest_for_another_version_does_not_stand_in(ctl, tmp_path):
    write_manifest(tmp_path, manifest("2.1.299"), version="2.1.299")
    with pytest.raises(ctl.LockError, match="no release manifest"):
        check(ctl, tmp_path, entry())


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"version": "2.1.300", "version": "2.1.301"}'])
def test_an_unreadable_or_ambiguous_manifest_is_refused(ctl, root, text):
    write_manifest(root, text)
    with pytest.raises(ctl.LockError, match="cannot read the release manifest"):
        check(ctl, root, entry())


def test_a_manifest_that_is_a_symbolic_link_is_refused(ctl, root, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "manifest.json"
    elsewhere.write_text(json.dumps(manifest()))
    path = root / "build" / "claude-code" / VERSION / "manifest.json"
    path.unlink()
    path.symlink_to(elsewhere)
    with pytest.raises(ctl.LockError, match="no release manifest"):
        check(ctl, root, entry())


# --- the entry's other keys ---------------------------------------------------


@pytest.mark.parametrize("key", ["version", "published", "pinned", "rule", "license", "source", "files"])
def test_every_required_key_is_required(ctl, root, key):
    e = entry()
    del e[key]
    with pytest.raises(ctl.LockError, match=re.escape(f"claude-code: missing {key}")):
        check(ctl, root, e)


@pytest.mark.parametrize("key", ["url", "manifest", "channel", "fixes"])
def test_an_unknown_entry_key_is_refused(ctl, root, key):
    e = entry()
    e[key] = "x"
    with pytest.raises(ctl.LockError, match=re.escape(f"claude-code: unknown key {key!r}")):
        check(ctl, root, e)


@pytest.mark.parametrize("key", ["sha512", "binary", "platform"])
def test_an_unknown_file_key_is_refused(ctl, root, key):
    e = entry()
    e["files"]["arm64"][key] = "x"
    with pytest.raises(ctl.LockError, match=re.escape(f"claude-code.arm64: unknown key {key!r}")):
        check(ctl, root, e)


@pytest.mark.parametrize("size", [True, "331362672", 0, -1, 1.5, 2 ** 40])
def test_the_size_is_a_positive_whole_number_under_the_cap(ctl, root, size):
    e = entry()
    e["files"]["amd64"]["size"] = size
    with pytest.raises(ctl.LockError, match="claude-code.amd64: size must be a whole number of bytes"):
        check(ctl, root, e)


@pytest.mark.parametrize("license_", ["", 1, ["MIT"]])
def test_the_license_is_a_non_empty_string(ctl, root, license_):
    e = entry()
    e["license"] = license_
    with pytest.raises(ctl.LockError, match="claude-code: license must be a non-empty string"):
        check(ctl, root, e)


def test_an_unknown_tool_is_refused(ctl, root):
    """Each tool has its own fixed origin in the validator; a table it does not know is
    refused, never accepted unchecked."""
    with pytest.raises(ctl.LockError, match=re.escape("unknown tool 'ttyd'")):
        ctl.check_tools({"claude-code": entry(), "ttyd": entry()}, root, TODAY)


@pytest.mark.parametrize("tools", [{}, [], "claude-code", {"claude-code": "2.1.300"}])
def test_the_tools_table_must_hold_a_claude_code_table(ctl, root, tools):
    with pytest.raises(ctl.LockError, match=re.escape("[tools.claude-code]")):
        ctl.check_tools(tools, root, TODAY)


def test_a_lock_file_with_no_tools_table_is_refused_by_the_validator(ctl, root):
    text = toml_lock(entry())
    (root / "components.lock").write_text(text.split("[tools.claude-code]")[0])
    with pytest.raises(ctl.LockError, match=re.escape("no [tools.claude-code] table")):
        ctl.load(root / "components.lock", today=TODAY)


# --- fetch_components.py validates the tools table through the validator ------


def test_fetch_components_validates_the_tools_table(ctl, root):
    e = entry()
    del e["files"]["amd64"]["sha256"]
    lock = root / "components.lock"
    lock.write_text(toml_lock(e))
    with pytest.raises(fc.LockError, match=re.escape("claude-code.amd64: missing sha256")):
        fc.load_lock(lock, root)


def test_fetch_components_refuses_a_tools_table_that_disagrees_with_its_manifest(ctl, root):
    e = entry()
    e["files"]["arm64"]["sha256"] = SHA["linux-x64"]
    lock = root / "components.lock"
    lock.write_text(toml_lock(e))
    with pytest.raises(fc.LockError, match="does not match the release manifest"):
        fc.load_lock(lock, root)


def test_fetch_components_reads_a_valid_tools_table_and_a_lock_without_one(ctl, root):
    lock = root / "components.lock"
    lock.write_text(toml_lock(entry()))
    assert set(fc.load_lock(lock, root)) == {"governance"}
    lock.write_text(toml_lock(entry()).split("[tools.claude-code]")[0])
    assert set(fc.load_lock(lock, root)) == {"governance"}


# --- the CLI --------------------------------------------------------------------


def test_the_cli_passes_the_repo_lock(ctl, capsys):
    assert ctl.main([]) == 0
    out = capsys.readouterr().out
    version = ctl.load(LOCK)["claude-code"]["version"]
    assert f"claude-code {version}" in out and "release manifest" in out


def test_the_cli_refuses_a_bad_lock_with_exit_2(ctl, root, capsys):
    e = entry()
    e["published"] = "2026-11-10"
    lock = root / "components.lock"
    lock.write_text(toml_lock(e))
    assert ctl.main(["--lock", str(lock)]) == 2
    assert "at least 14 full days" in capsys.readouterr().err


def test_the_cli_refuses_a_missing_lock_with_exit_2(ctl, tmp_path, capsys):
    assert ctl.main(["--lock", str(tmp_path / "absent.lock")]) == 2
    assert "cannot read" in capsys.readouterr().err


# --- the shipped pin --------------------------------------------------------------


def test_the_repo_lock_pins_claude_code_for_both_linux_glibc_architectures(ctl):
    tools = ctl.load(LOCK)
    cc = tools["claude-code"]
    v = cc["version"]
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v)
    assert cc["files"]["amd64"]["url"] == f"{ORIGIN}{v}/linux-x64/claude"
    assert cc["files"]["arm64"]["url"] == f"{ORIGIN}{v}/linux-arm64/claude"
    assert cc["rule"] == "cooled" and cc["source"] == f"{ORIGIN}{v}/manifest.json"
    published, pinned = dt.date.fromisoformat(cc["published"]), dt.date.fromisoformat(cc["pinned"])
    assert published + dt.timedelta(days=15) <= pinned


def test_the_repo_lock_matches_its_committed_manifest_byte_for_byte(ctl):
    """The committed record is what downloads.claude.ai served: the lock's checksums and sizes are
    its linux-x64 and linux-arm64 values (no other platform's), and its buildDate is on or before
    the recorded publication date."""
    cc = ctl.load(LOCK)["claude-code"]
    record = json.loads((REPO_ROOT / "build" / "claude-code" / cc["version"] / "manifest.json").read_text())
    assert record["version"] == cc["version"]
    for arch, platform in ARCH_PLATFORM.items():
        assert record["platforms"][platform]["checksum"] == cc["files"][arch]["sha256"]
        assert record["platforms"][platform]["size"] == cc["files"][arch]["size"]
    assert record["buildDate"][:10] <= cc["published"]


def test_the_repo_lock_passes_fetch_components_with_its_tools_table():
    assert "claude-code" in tomllib.loads(LOCK.read_text(encoding="utf-8")).get("tools", {})
    comps = fc.load_lock(LOCK, REPO_ROOT)
    assert "governance" in comps


def run(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=60, check=False)


@pytest.mark.skipif(shutil.which("gpg") is None or shutil.which("gpgv") is None,
                    reason="gpg and gpgv are not installed")
def test_the_committed_manifest_is_signed_by_anthropics_release_key(ctl, tmp_path):
    """Offline: the detached signature committed beside the manifest verifies with the committed
    release key, whose fingerprint is the one Anthropic documents; a copy with one byte added
    does not. gpgv reads a plain keyring file and uses no agent, so no socket is made under
    pytest's (long) temporary path."""
    gpg, gpgv = shutil.which("gpg"), shutil.which("gpgv")
    assert gpg is not None and gpgv is not None
    assert ctl.RELEASE_KEY_FINGERPRINT == DOCUMENTED_FINGERPRINT
    v = ctl.load(LOCK)["claude-code"]["version"]
    record = REPO_ROOT / "build" / "claude-code"
    home = tmp_path / "g"
    home.mkdir(mode=0o700)
    gpg_args = (gpg, "--batch", "--no-autostart", "--homedir", str(home))
    shown = run(*gpg_args, "--with-colons", "--show-keys", str(record / "claude-code.asc"))
    assert shown.returncode == 0, shown.stderr
    assert [ln.split(":")[9] for ln in shown.stdout.splitlines() if ln.startswith("fpr:")] == \
        [DOCUMENTED_FINGERPRINT]
    keyring = tmp_path / "claude-code.gpg"
    dearmored = run(*gpg_args, "--dearmor", "-o", str(keyring), str(record / "claude-code.asc"))
    assert dearmored.returncode == 0, dearmored.stderr

    def verify(data: Path) -> subprocess.CompletedProcess[str]:
        return run(gpgv, "--homedir", str(home), "--keyring", str(keyring), "--status-fd", "1",
                   str(record / v / "manifest.json.sig"), str(data))

    verified = verify(record / v / "manifest.json")
    assert verified.returncode == 0, verified.stderr
    valid = [ln.split() for ln in verified.stdout.splitlines() if ln.startswith("[GNUPG:] VALIDSIG ")]
    assert len(valid) == 1 and valid[0][2] == DOCUMENTED_FINGERPRINT and valid[0][-1] == DOCUMENTED_FINGERPRINT
    assert "[GNUPG:] BADSIG" not in verified.stdout
    tampered = tmp_path / "manifest.json"
    tampered.write_bytes((record / v / "manifest.json").read_bytes() + b" ")
    refused = verify(tampered)
    assert refused.returncode != 0 and "[GNUPG:] BADSIG" in refused.stdout


def test_the_lock_comment_names_every_publication_source():
    """Where the date comes from is written beside it, because no Anthropic page documents a
    publication date (m4-s0 facts, claim 7)."""
    lines = LOCK.read_text().splitlines()
    at = lines.index("[tools.claude-code]")
    comment = []
    for line in reversed(lines[:at]):
        if not line.startswith("#"):
            break
        comment.insert(0, line)
    block = "\n".join(comment)
    for source in ("registry.npmjs.org", "buildDate", "Last-Modified", "signature", "not an "
                   "Anthropic-documented publication date"):
        assert source in block, source
