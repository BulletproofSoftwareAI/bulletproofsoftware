"""Offline tests for images/init/rootfs/opt/bp/lib/secret.

The script runs on the host under /bin/sh and /bin/dash with a temporary
secrets root. The group map points the service at a group the test user
belongs to, so chgrp works without root. BusyBox runs are in
tests/container/test_scripts_busybox.py.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTFS = REPO_ROOT / "images" / "init" / "rootfs"
SCRIPT = ROOTFS / "opt" / "bp" / "lib" / "secret"
PLACEHOLDERS = ROOTFS / "opt" / "bp" / "etc" / "placeholders.txt"
SHELLS = ("/bin/sh", "/bin/dash")
B64URL_43 = re.compile(r"[A-Za-z0-9_-]{43}")
SEED = [
    "changeme-governance-key", "changeme-webhook-key", "changeme-encryption-key",
    "bpm-dev-local-key-change-me", "memory", "dev-secret-change-in-production",
    "dev-internal-key-change-in-production", "codehardener_dev", "changeme", "password", "admin",
]


def service_gid() -> int:
    """A group the test user is in; a secondary one when available, so chgrp really changes it."""
    others = sorted(set(os.getgroups()) - {os.getgid()})
    return others[-1] if others else os.getgid()


def foreign_gid() -> int:
    mine = set(os.getgroups()) | {os.getgid()}
    return next(g for g in range(4242, 65000) if g not in mine)


def home_gid() -> int:
    """A second group of the test user, so a copy's group really differs from its source's.

    0 when the user has only one group; the copy tests then fail instead of passing
    with a group that a broken chgrp would leave unchanged.
    """
    others = sorted({os.getgid(), *os.getgroups()} - {service_gid()})
    return others[0] if others else 0


class Env:
    def __init__(self, tmp: Path, shell: str):
        self.shell = shell
        self.root = tmp / "secrets"
        self.root.mkdir()
        self.groups = tmp / "secret-groups"
        self.gid = service_gid()
        self.home_gid = home_gid()
        self.groups.write_text(f"# service gid\n\nmemory {self.gid}\npostgres {self.gid}\n"
                               f"foreign {foreign_gid()}\nhome {self.home_gid}\n")
        self.placeholders = PLACEHOLDERS
        self.extra: dict[str, str] = {}

    def environ(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("BP_")}
        env.update(BP_SECRETS_DIR=str(self.root), BP_SECRET_GROUPS=str(self.groups),
                   BP_PLACEHOLDERS=str(self.placeholders))
        env.update(self.extra)
        return env

    def run(self, *args: str, env: dict[str, str] | None = None,
            input: str | bytes | None = None) -> subprocess.CompletedProcess:
        binary = isinstance(input, bytes)
        return subprocess.run([self.shell, str(SCRIPT), *args],
                              env=self.environ() if env is None else env,
                              input=input if input is not None else ("" if not binary else b""),
                              capture_output=True, text=not binary, timeout=60)

    def path(self, service: str, name: str) -> Path:
        return self.root / service / name


@pytest.fixture(params=SHELLS)
def sec(request, tmp_path) -> Env:
    return Env(tmp_path, request.param)


def leftovers(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.startswith("."))


# --- generate ------------------------------------------------------------------


def test_generate_creates_group_owned_0440_base64url(sec):
    proc = sec.run("--generate", "postgres", "superuser")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
    assert proc.stderr == "secret: generated postgres/superuser\n"
    f = sec.path("postgres", "superuser")
    value = f.read_text()
    assert B64URL_43.fullmatch(value)
    assert value not in proc.stderr
    st = f.stat()
    assert stat.S_IMODE(st.st_mode) == 0o440
    assert st.st_gid == sec.gid
    dst = f.parent.stat()
    assert stat.S_IMODE(dst.st_mode) == 0o750
    assert dst.st_gid == sec.gid
    assert leftovers(f.parent) == []


def test_generate_is_idempotent_and_read_returns_the_same_value(sec):
    first = sec.run("--generate", "postgres", "superuser")
    value = sec.path("postgres", "superuser").read_text()
    second = sec.run("--generate", "postgres", "superuser")
    assert (first.returncode, second.returncode) == (0, 0)
    assert second.stderr == "secret: kept postgres/superuser\n"
    assert second.stdout == ""
    assert sec.path("postgres", "superuser").read_text() == value
    read = sec.run("postgres", "superuser")
    assert (read.returncode, read.stdout, read.stderr) == (0, value + "\n", "")


def test_each_secret_is_random(sec):
    values = set()
    for name in ("a", "b", "c", "d"):
        assert sec.run("--generate", "memory", name).returncode == 0
        values.add(sec.path("memory", name).read_text())
    assert len(values) == 4


def test_concurrent_generate_agrees_on_one_value(sec):
    with ThreadPoolExecutor(max_workers=8) as pool:
        procs = list(pool.map(lambda _: sec.run("--generate", "memory", "race"), range(8)))
    assert all(p.returncode == 0 for p in procs), [p.stderr for p in procs]
    statuses = sorted(p.stderr for p in procs)
    assert statuses.count("secret: generated memory/race\n") == 1
    assert statuses.count("secret: kept memory/race\n") == 7
    value = sec.path("memory", "race").read_text()
    assert B64URL_43.fullmatch(value)
    assert {sec.run("memory", "race").stdout for _ in range(3)} == {value + "\n"}
    assert leftovers(sec.path("memory", "race").parent) == []


def test_generate_reapplies_group_and_mode_on_an_existing_secret(sec):
    sec.run("--generate", "postgres", "superuser")
    f = sec.path("postgres", "superuser")
    value = f.read_text()
    os.chmod(f, 0o644)
    os.chmod(f.parent, 0o777)
    proc = sec.run("--generate", "postgres", "superuser")
    assert proc.returncode == 0, proc.stderr
    assert stat.S_IMODE(f.stat().st_mode) == 0o440
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o750
    assert f.read_text() == value


def test_generate_refuses_an_existing_placeholder_and_keeps_it(sec):
    d = sec.root / "memory"
    d.mkdir()
    (d / "governance-key").write_text("changeme-governance-key\n")
    (d / "governance-key").chmod(0o640)  # the reader's rule (review 4)
    proc = sec.run("--generate", "memory", "governance-key")
    assert proc.returncode == 3
    assert "placeholder secret refused" in proc.stderr
    assert (d / "governance-key").read_text() == "changeme-governance-key\n"


def test_generate_fails_cleanly_when_chgrp_is_not_allowed(sec):
    if os.geteuid() == 0:
        pytest.fail("run the offline suite as a non-root user: root may chgrp to any group")
    proc = sec.run("--generate", "foreign", "token")
    assert proc.returncode == 5
    assert "cannot set group" in proc.stderr
    d = sec.root / "foreign"
    assert not (d / "token").exists()
    assert leftovers(d) == [] if d.exists() else True


def test_generate_needs_the_group_map(sec):
    sec.groups.unlink()
    proc = sec.run("--generate", "memory", "token")
    assert proc.returncode == 2
    assert proc.stderr == f"secret: secret group map {sec.groups} is missing\n"
    assert list(sec.root.iterdir()) == []


@pytest.mark.parametrize("content, message", [
    ("postgres 20\n", "has no group for service memory"),
    ("memory 20\nmemory 21\n", "maps service memory more than once"),
    ("memory\n", "malformed line 1"),
    ("# ok\n\nmemory 2x\n", "malformed line 3"),
    ("memory 20 extra\n", "malformed line 1"),
    ("", "has no group for service memory"),
])
def test_generate_refuses_a_bad_group_map(sec, content, message):
    sec.groups.write_text(content)
    proc = sec.run("--generate", "memory", "token")
    assert proc.returncode == 2
    assert message in proc.stderr
    assert list(sec.root.iterdir()) == []


def test_generate_needs_an_existing_root(sec, tmp_path):
    sec.extra["BP_SECRETS_DIR"] = str(tmp_path / "absent")
    proc = sec.run("--generate", "memory", "token")
    assert proc.returncode == 2
    assert f"secrets root {tmp_path / 'absent'} does not exist" in proc.stderr
    assert not (tmp_path / "absent").exists()


def test_defaults_point_at_the_image_paths(sec):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BP_")}
    proc = sec.run("--generate", "memory", "token", env=env)
    assert proc.returncode == 2
    assert proc.stderr == "secret: placeholder list /opt/bp/etc/placeholders.txt is missing\n"
    env["BP_PLACEHOLDERS"] = str(PLACEHOLDERS)
    proc = sec.run("--generate", "memory", "token", env=env)
    assert proc.stderr == "secret: secret group map /opt/bp/etc/secret-groups is missing\n"
    env["BP_SECRET_GROUPS"] = str(sec.groups)
    assert not Path("/secrets").exists(), "this host has a /secrets directory"
    proc = sec.run("--generate", "memory", "token", env=env)
    assert proc.stderr == "secret: secrets root /secrets does not exist\n"
    proc = sec.run("memory", "token", env=env)
    assert proc.returncode == 4
    assert proc.stderr == "secret: secret memory/token is absent\n"


# --- read ----------------------------------------------------------------------


def write_secret(sec: Env, service: str, name: str, value: str) -> Path:
    d = sec.root / service
    d.mkdir(exist_ok=True)
    f = d / name
    f.write_text(value)
    f.chmod(0o640)  # the reader's rule (step A review 4): no bit for others
    return f


@pytest.mark.parametrize("placeholder", SEED)
@pytest.mark.parametrize("suffix", ["", "\n", "\n\n"])
def test_every_seed_placeholder_is_refused(sec, placeholder, suffix):
    write_secret(sec, "memory", "governance-key", placeholder + suffix)
    proc = sec.run("memory", "governance-key")
    assert proc.returncode == 3
    assert proc.stdout == ""
    assert proc.stderr == ("secret: placeholder secret refused: memory/governance-key "
                           "matches a known placeholder\n")


def test_seed_list_is_exactly_the_plan_values():
    lines = [line for line in PLACEHOLDERS.read_text().splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    assert lines == SEED


@pytest.mark.parametrize("value", ["changeme-governance-key-2", "xchangeme", "change me",
                                   "admin1", "# memory", "-n", "\\n"])
def test_only_whole_line_matches_are_refused(sec, value):
    write_secret(sec, "memory", "k", value)
    proc = sec.run("memory", "k")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == value + "\n"


def test_comments_and_blank_lines_in_the_list_are_ignored(sec, tmp_path):
    sec.placeholders = tmp_path / "placeholders.txt"
    sec.placeholders.write_text("# a comment\n  # indented comment\n\n   \nbad-one\n")
    for value, code in [("# a comment", 0), ("# indented comment", 0), ("bad-one", 3)]:
        write_secret(sec, "memory", "k", value)
        assert sec.run("memory", "k").returncode == code, value


@pytest.mark.parametrize("value, why", [
    ("changeme\r", "contains a control character"),
    ("changeme\r\n", "contains a control character"),
    ("password\t", "contains a control character"),
    ("pass\x1bword", "contains a control character"),
    ("pass\x7fword", "contains a control character"),
    (" changeme", "has a leading or trailing space"),
    ("changeme ", "has a leading or trailing space"),
    ("   ", "has a leading or trailing space"),
])
def test_disguised_values_refused_as_malformed(sec, value, why):
    write_secret(sec, "memory", "k", value)
    for args in (("memory", "k"), ("--generate", "memory", "k")):
        proc = sec.run(*args)
        assert proc.returncode == 3, (args, proc.stderr)
        assert proc.stdout == ""
        assert proc.stderr == f"secret: malformed secret refused: memory/k {why}\n"
    assert sec.path("memory", "k").read_bytes() == value.encode()


@pytest.mark.parametrize("raw", [
    b"\xc2\xa0changeme",          # NBSP before
    b"changeme\xc2\xa0",          # NBSP after
    b"\xef\xbb\xbfchangeme",      # UTF-8 byte order mark
    b"chang\xc3\xa9me",           # e-acute look-alike
    b"\x80",                      # lone continuation byte
    b"\xff",                      # lone 0xff
    b"Zm9vYmFyLWJhei1xdXgtMDEyMzQ1Njc4OS1BQkNERU\xc6\x92",  # base64url-looking tail
])
def test_non_ascii_bytes_refused_as_malformed(sec, raw):
    d = sec.root / "memory"
    d.mkdir()
    (d / "k").write_bytes(raw)
    (d / "k").chmod(0o640)  # the reader's rule (review 4)
    for args in (("memory", "k"), ("--generate", "memory", "k")):
        proc = subprocess.run([sec.shell, str(SCRIPT), *args], env=sec.environ(),
                              capture_output=True, timeout=60)
        assert proc.returncode == 3, (args, proc.stderr)
        assert proc.stdout == b""
        assert proc.stderr == b"secret: malformed secret refused: memory/k contains a non-ASCII byte\n"
        assert raw not in proc.stderr
    assert (d / "k").read_bytes() == raw


@pytest.mark.parametrize("value", ["ChangeMe", "CHANGEME-GOVERNANCE-KEY", "Password", "aDmIn",
                                   "Codehardener_Dev"])
def test_placeholders_match_case_insensitively(sec, value):
    write_secret(sec, "memory", "k", value)
    for args in (("memory", "k"), ("--generate", "memory", "k")):
        proc = sec.run(*args)
        assert proc.returncode == 3, (args, proc.stderr)
        assert proc.stdout == ""
        assert "placeholder secret refused: memory/k matches a known placeholder" in proc.stderr


def test_placeholder_list_lines_are_trimmed_and_crlf_safe(sec, tmp_path):
    sec.placeholders = tmp_path / "placeholders.txt"
    sec.placeholders.write_bytes(b"# list\r\nfoo-bar\r\n  Baz-Key \t\r\n\r\n\tqux\n")
    for value in ("foo-bar", "FOO-BAR", "baz-key", "BAZ-KEY", "qux"):
        write_secret(sec, "memory", "k", value)
        proc = sec.run("memory", "k")
        assert proc.returncode == 3, value
        assert "matches a known placeholder" in proc.stderr
    for value in ("foo-bar2", "# list", "baz"):
        write_secret(sec, "memory", "k", value)
        assert sec.run("memory", "k").returncode == 0, value


def test_real_base64url_values_still_pass(sec):
    assert sec.run("--generate", "memory", "fresh").returncode == 0
    generated = sec.path("memory", "fresh").read_text()
    for value in (generated, "Zm9vYmFyLWJhei1xdXgtMDEyMzQ1Njc4OS1BQkNERUZH", "-" * 43,
                  "AbC_dEf-" * 5 + "XyZ"):
        sec.path("memory", "k").unlink(missing_ok=True)
        write_secret(sec, "memory", "k", value)
        proc = sec.run("memory", "k")
        assert (proc.returncode, proc.stdout) == (0, value + "\n"), proc.stderr
        assert sec.run("--generate", "memory", "k").returncode == 0


def test_values_compare_as_strings_not_numbers(sec, tmp_path):
    sec.placeholders = tmp_path / "placeholders.txt"
    sec.placeholders.write_text("1000\n")
    write_secret(sec, "memory", "k", "1e3")
    assert sec.run("memory", "k").returncode == 0
    write_secret(sec, "memory", "k", "1000")
    assert sec.run("memory", "k").returncode == 3


def test_empty_secret_refused(sec):
    write_secret(sec, "memory", "k", "\n")
    proc = sec.run("memory", "k")
    assert proc.returncode == 3
    assert proc.stderr == "secret: placeholder secret refused: memory/k is empty\n"


def test_multiline_secret_refused(sec):
    write_secret(sec, "memory", "k", "realvalue\nchangeme\n")
    proc = sec.run("memory", "k")
    assert proc.returncode == 3
    assert "malformed secret refused" in proc.stderr
    assert proc.stdout == ""


def test_absent_secret_exits_4(sec):
    proc = sec.run("memory", "nope")
    assert (proc.returncode, proc.stdout) == (4, "")
    assert proc.stderr == "secret: secret memory/nope is absent\n"
    (sec.root / "memory").mkdir()
    assert sec.run("memory", "nope").returncode == 4


def test_unreadable_secret_exits_5(sec):
    if os.geteuid() == 0:
        pytest.fail("run the offline suite as a non-root user: root reads mode 000 files")
    f = write_secret(sec, "memory", "k", "x" * 43)
    os.chmod(f, 0)
    try:
        proc = sec.run("memory", "k")
    finally:
        os.chmod(f, 0o600)
    assert proc.returncode == 5
    assert "permission denied reading memory/k" in proc.stderr


def test_untraversable_service_dir_exits_5(sec):
    if os.geteuid() == 0:
        pytest.fail("run the offline suite as a non-root user")
    f = write_secret(sec, "memory", "k", "x" * 43)
    os.chmod(f.parent, 0o600)
    try:
        proc = sec.run("memory", "k")
    finally:
        os.chmod(f.parent, 0o700)
    assert proc.returncode == 5


def test_directory_in_place_of_a_secret_exits_5(sec):
    (sec.root / "memory" / "k").mkdir(parents=True)
    assert sec.run("memory", "k").returncode == 5


# --- symbolic links ----------------------------------------------------------------


@pytest.fixture
def victim(sec) -> tuple[Path, str, int, int]:
    """postgres/superuser, with a group and mode that a followed chgrp/chmod would change.

    The group map sends memory to sec.gid; the victim's group is the user's other
    group when there is one, and its mode is 0400 instead of 0440.
    """
    assert sec.run("--generate", "postgres", "superuser").returncode == 0
    f = sec.path("postgres", "superuser")
    groups = sorted({os.getgid(), *os.getgroups()} - {sec.gid})
    gid = groups[0] if groups else sec.gid
    os.chown(f, -1, gid)
    os.chown(f.parent, -1, gid)
    os.chmod(f, 0o400)
    os.chmod(f.parent, 0o700)
    return f, f.read_text(), gid, 0o400


def assert_untouched(f: Path, value: str, gid: int, mode: int) -> None:
    st = f.stat()
    assert (stat.S_IMODE(st.st_mode), st.st_gid) == (mode, gid)
    dst = f.parent.stat()
    assert (stat.S_IMODE(dst.st_mode), dst.st_gid) == (0o700, gid)
    os.chmod(f, 0o600)
    assert f.read_text() == value
    os.chmod(f, mode)


def assert_refused(proc: subprocess.CompletedProcess, value: str, what: str) -> None:
    assert proc.returncode == 5, proc.stderr
    assert proc.stdout == ""
    assert f"{what} is a symbolic link; refused" in proc.stderr
    assert value not in proc.stderr


def test_symlinked_secret_file_refused_on_read(sec, victim):
    f, value, gid, mode = victim
    (sec.root / "memory").mkdir()
    sec.path("memory", "k").symlink_to(f)
    proc = sec.run("memory", "k")
    assert_refused(proc, value, "secret memory/k")
    assert_untouched(f, value, gid, mode)


def test_symlinked_secret_file_refused_on_generate(sec, victim):
    f, value, gid, mode = victim
    (sec.root / "memory").mkdir()
    sec.path("memory", "k").symlink_to(Path("..") / "postgres" / "superuser")
    proc = sec.run("--generate", "memory", "k")
    assert_refused(proc, value, "secret memory/k")
    assert_untouched(f, value, gid, mode)
    assert sec.path("memory", "k").is_symlink()


def test_dangling_symlinked_secret_file_refused_on_generate(sec, victim):
    f, value, gid, mode = victim
    (sec.root / "memory").mkdir()
    sec.path("memory", "k").symlink_to(f.parent / "planted")
    proc = sec.run("--generate", "memory", "k")
    assert_refused(proc, value, "secret memory/k")
    assert not (f.parent / "planted").exists()
    assert_untouched(f, value, gid, mode)


def test_symlinked_service_dir_refused_on_read(sec, victim):
    f, value, gid, mode = victim
    (sec.root / "memory").symlink_to(f.parent)
    proc = sec.run("memory", "superuser")
    assert_refused(proc, value, "secret directory memory")
    assert_untouched(f, value, gid, mode)


@pytest.mark.parametrize("name", ["superuser", "fresh"])
def test_symlinked_service_dir_refused_on_generate(sec, victim, name):
    f, value, gid, mode = victim
    (sec.root / "memory").symlink_to(Path("postgres"))
    proc = sec.run("--generate", "memory", name)
    assert_refused(proc, value, "secret directory memory")
    assert_untouched(f, value, gid, mode)
    assert sorted(p.name for p in f.parent.iterdir()) == ["superuser"]


def test_symlinked_service_dir_outside_the_root_refused(sec, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "k").write_text("x" * 43)
    (sec.root / "memory").symlink_to(outside)
    proc = sec.run("memory", "k")
    assert_refused(proc, "x" * 43, "secret directory memory")
    proc = sec.run("--generate", "memory", "new")
    assert_refused(proc, "x" * 43, "secret directory memory")
    assert sorted(p.name for p in outside.iterdir()) == ["k"]


@pytest.mark.parametrize("trailing", ["", "/", "//"])
def test_symlinked_secrets_root_refused(sec, victim, tmp_path, trailing):
    f, value, gid, mode = victim
    link = tmp_path / "root-link"
    link.symlink_to(sec.root)
    sec.extra["BP_SECRETS_DIR"] = str(link) + trailing
    for args in (("postgres", "superuser"), ("--generate", "postgres", "superuser"),
                 ("--generate", "memory", "fresh")):
        proc = sec.run(*args)
        assert proc.returncode == 5, (args, proc.stderr)
        assert proc.stdout == ""
        assert proc.stderr == f"secret: secrets root {link} is a symbolic link; refused\n"
        assert value not in proc.stderr
    assert_untouched(f, value, gid, mode)
    assert sorted(p.name for p in sec.root.iterdir()) == ["postgres"]


def test_dangling_symlinked_secrets_root_refused(sec, tmp_path):
    link = tmp_path / "root-link"
    link.symlink_to(tmp_path / "planted-root")
    sec.extra["BP_SECRETS_DIR"] = str(link)
    for args in (("memory", "k"), ("--generate", "memory", "k")):
        proc = sec.run(*args)
        assert proc.returncode == 5, (args, proc.stderr)
        assert "is a symbolic link; refused" in proc.stderr
    assert not (tmp_path / "planted-root").exists()


def test_secrets_root_with_trailing_slash_still_works(sec):
    sec.extra["BP_SECRETS_DIR"] = str(sec.root) + "//"
    assert sec.run("--generate", "memory", "k").returncode == 0
    proc = sec.run("memory", "k")
    assert (proc.returncode, proc.stdout) == (0, sec.path("memory", "k").read_text() + "\n")


def test_read_needs_the_placeholder_list(sec, tmp_path):
    write_secret(sec, "memory", "k", "x" * 43)
    sec.placeholders = tmp_path / "absent.txt"
    proc = sec.run("memory", "k")
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "placeholder list" in proc.stderr and "is missing" in proc.stderr


# --- copy (etc/shared-secrets) and put (derived secrets) ---------------------------
#
# secret --copy <service> <name> <to> writes <root>/<to>/<service>-<name>: the same
# value, group <to>, mode 0440. secret --put <service> <name> stores the one line on
# stdin. Both refuse what a read refuses, at the source and at the destination, and
# both keep an equal value and replace a different one (the source was rotated).


@pytest.fixture
def two_groups(sec) -> Env:
    if not sec.home_gid or sec.home_gid == sec.gid:
        pytest.fail("the copy tests need a test user with at least two groups")
    return sec


def assert_secret_file(f: Path, value: str, gid: int) -> None:
    st = f.stat()
    assert (stat.S_IMODE(st.st_mode), st.st_gid) == (0o440, gid), f
    dst = f.parent.stat()
    assert (stat.S_IMODE(dst.st_mode), dst.st_gid) == (0o750, gid), f.parent
    assert f.read_text() == value
    assert leftovers(f.parent) == []


def test_copy_writes_the_value_with_the_target_group(two_groups):
    sec = two_groups
    assert sec.run("--generate", "memory", "k").returncode == 0
    value = sec.path("memory", "k").read_text()
    proc = sec.run("--copy", "memory", "k", "home")
    assert (proc.returncode, proc.stdout) == (0, ""), proc.stderr
    assert proc.stderr == "secret: copied memory/k to home/memory-k\n"
    assert value not in proc.stderr
    assert_secret_file(sec.path("home", "memory-k"), value, sec.home_gid)
    # The source is untouched, and the copy reads back through the helper.
    assert_secret_file(sec.path("memory", "k"), value, sec.gid)
    read = sec.run("home", "memory-k")
    assert (read.returncode, read.stdout) == (0, value + "\n")


def test_copy_keeps_an_equal_copy_and_replaces_a_stale_one(two_groups):
    sec = two_groups
    assert sec.run("--generate", "memory", "k").returncode == 0
    assert sec.run("--copy", "memory", "k", "home").returncode == 0
    copy = sec.path("home", "memory-k")
    os.chmod(copy, 0o644)
    again = sec.run("--copy", "memory", "k", "home")
    assert (again.returncode, again.stderr) == (0, "secret: kept home/memory-k\n")
    assert_secret_file(copy, sec.path("memory", "k").read_text(), sec.home_gid)
    # The source is rotated: the next copy follows it.
    rotated = "R" * 43
    sec.path("memory", "k").chmod(0o640)
    sec.path("memory", "k").write_text(rotated)
    proc = sec.run("--copy", "memory", "k", "home")
    assert (proc.returncode, proc.stderr) == (0, "secret: replaced home/memory-k\n")
    assert rotated not in proc.stderr
    assert_secret_file(copy, rotated, sec.home_gid)


def test_concurrent_copies_agree(two_groups):
    sec = two_groups
    assert sec.run("--generate", "memory", "k").returncode == 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        procs = list(pool.map(lambda _: sec.run("--copy", "memory", "k", "home"), range(8)))
    assert all(p.returncode == 0 for p in procs), [p.stderr for p in procs]
    assert_secret_file(sec.path("home", "memory-k"), sec.path("memory", "k").read_text(),
                       sec.home_gid)


@pytest.mark.parametrize("value, code, why", [
    ("changeme-governance-key", 3, "placeholder secret refused: memory/k matches a known placeholder"),
    ("pass\tword", 3, "malformed secret refused: memory/k contains a control character"),
    ("\xe9" + "x" * 42, 3, "malformed secret refused: memory/k contains a non-ASCII byte"),
    ("", 3, "placeholder secret refused: memory/k is empty"),
])
def test_copy_refuses_a_bad_source(two_groups, value, code, why):
    sec = two_groups
    write_secret(sec, "memory", "k", value)
    proc = sec.run("--copy", "memory", "k", "home")
    assert (proc.returncode, proc.stdout) == (code, "")
    assert proc.stderr == f"secret: {why}\n"
    assert not (sec.root / "home").exists()


def test_copy_refuses_an_absent_source(two_groups):
    sec = two_groups
    proc = sec.run("--copy", "memory", "nope", "home")
    assert (proc.returncode, proc.stderr) == (4, "secret: secret memory/nope is absent\n")
    assert not (sec.root / "home").exists()


def test_copy_refuses_a_symlinked_source(two_groups, victim):
    sec = two_groups
    f, value, gid, mode = victim
    (sec.root / "memory").mkdir()
    sec.path("memory", "k").symlink_to(f)
    proc = sec.run("--copy", "memory", "k", "home")
    assert_refused(proc, value, "secret memory/k")
    assert not (sec.root / "home").exists()
    (sec.root / "memory2").symlink_to(f.parent)
    sec.groups.write_text(sec.groups.read_text() + f"memory2 {sec.gid}\n")
    proc = sec.run("--copy", "memory2", "superuser", "home")
    assert_refused(proc, value, "secret directory memory2")
    assert not (sec.root / "home").exists()
    assert_untouched(f, value, gid, mode)


def test_copy_refuses_a_symlinked_or_bad_destination(two_groups, victim):
    sec = two_groups
    f, value, gid, mode = victim
    assert sec.run("--generate", "memory", "k").returncode == 0
    source = sec.path("memory", "k").read_text()
    home = sec.root / "home"
    home.mkdir()
    # A link at the copy's name, pointing at another service's secret.
    (home / "memory-k").symlink_to(f)
    proc = sec.run("--copy", "memory", "k", "home")
    assert_refused(proc, source, "secret home/memory-k")
    assert (home / "memory-k").is_symlink()
    assert_untouched(f, value, gid, mode)
    # A placeholder sitting at the copy's name is refused and left for a person.
    (home / "memory-k").unlink()
    (home / "memory-k").write_text("changeme\n")
    (home / "memory-k").chmod(0o640)  # the reader's rule (review 4)
    proc = sec.run("--copy", "memory", "k", "home")
    assert proc.returncode == 3 and "placeholder secret refused: home/memory-k" in proc.stderr
    assert (home / "memory-k").read_text() == "changeme\n"
    # A directory at the copy's name.
    (home / "memory-k").unlink()
    (home / "memory-k").mkdir()
    proc = sec.run("--copy", "memory", "k", "home")
    assert proc.returncode == 5 and "is not a regular file" in proc.stderr
    assert source not in proc.stderr
    # The target service directory itself is a link.
    (home / "memory-k").rmdir()
    home.rmdir()
    home.symlink_to(f.parent)
    proc = sec.run("--copy", "memory", "k", "home")
    assert_refused(proc, source, "secret directory home")
    assert sorted(p.name for p in f.parent.iterdir()) == ["superuser"]
    assert_untouched(f, value, gid, mode)


def test_copy_to_its_own_service_is_refused(two_groups):
    sec = two_groups
    assert sec.run("--generate", "memory", "k").returncode == 0
    proc = sec.run("--copy", "memory", "k", "memory")
    assert proc.returncode == 2
    assert proc.stderr == "secret: a secret is copied to another service, not to memory itself\n"
    assert sorted(p.name for p in (sec.root / "memory").iterdir()) == ["k"]


def test_copy_to_an_unknown_service_is_refused_before_reading(two_groups):
    sec = two_groups
    proc = sec.run("--copy", "memory", "nope", "unknown")
    assert proc.returncode == 2, proc.stderr
    assert "has no group for service unknown" in proc.stderr
    assert list(sec.root.iterdir()) == []


def test_copy_name_must_fit_the_name_rules(two_groups):
    sec = two_groups
    # memory- (7) + 57 = 64 characters: the longest copy name.
    assert sec.run("--generate", "memory", "a" * 57).returncode == 0
    assert sec.run("--copy", "memory", "a" * 57, "home").returncode == 0
    assert sec.run("--generate", "memory", "b" * 58).returncode == 0
    proc = sec.run("--copy", "memory", "b" * 58, "home")
    assert proc.returncode == 2
    assert proc.stderr == "secret: invalid secret name (longer than 64 characters)\n"
    assert not sec.path("home", "memory-" + "b" * 58).exists()


def test_copy_fails_cleanly_when_chgrp_is_not_allowed(sec):
    if os.geteuid() == 0:
        pytest.fail("run the offline suite as a non-root user: root may chgrp to any group")
    assert sec.run("--generate", "memory", "k").returncode == 0
    proc = sec.run("--copy", "memory", "k", "foreign")
    assert proc.returncode == 5
    assert "cannot set group" in proc.stderr
    d = sec.root / "foreign"
    assert not (d / "memory-k").exists()
    assert leftovers(d) == [] if d.exists() else True


# A token-shaped fixture (dots, dashes, underscores), not a credential.
TOKEN = "EXAMPLE-header.EXAMPLE_payload.EXAMPLE-signature"


@pytest.mark.parametrize("stdin", [TOKEN, TOKEN + "\n"])
def test_put_stores_the_line_on_stdin(two_groups, stdin):
    sec = two_groups
    proc = sec.run("--put", "home", "token", input=stdin)
    assert (proc.returncode, proc.stdout) == (0, ""), proc.stderr
    assert proc.stderr == "secret: stored home/token\n"
    assert_secret_file(sec.path("home", "token"), TOKEN, sec.home_gid)
    again = sec.run("--put", "home", "token", input=TOKEN)
    assert (again.returncode, again.stderr) == (0, "secret: kept home/token\n")
    changed = sec.run("--put", "home", "token", input=TOKEN + "x")
    assert (changed.returncode, changed.stderr) == (0, "secret: replaced home/token\n")
    assert_secret_file(sec.path("home", "token"), TOKEN + "x", sec.home_gid)


@pytest.mark.parametrize("stdin, why", [
    (b"", "placeholder secret refused: home/token is empty"),
    (b"changeme\n", "placeholder secret refused: home/token matches a known placeholder"),
    (b"line-one\nline-two\n", "malformed secret refused: home/token spans more than one line"),
    (b"tok\ten", "malformed secret refused: home/token contains a control character"),
    (b" token", "malformed secret refused: home/token has a leading or trailing space"),
    (b"tok\xc3\xa9n", "malformed secret refused: home/token contains a non-ASCII byte"),
])
def test_put_refuses_a_bad_value(two_groups, stdin, why):
    sec = two_groups
    proc = sec.run("--put", "home", "token", input=stdin)
    assert (proc.returncode, proc.stdout) == (3, b"")
    assert proc.stderr == f"secret: {why}\n".encode()
    assert not sec.path("home", "token").exists()
    assert leftovers(sec.root / "home") == [] if (sec.root / "home").exists() else True


def test_put_refuses_a_symlinked_destination(two_groups, victim):
    sec = two_groups
    f, value, gid, mode = victim
    (sec.root / "home").mkdir()
    sec.path("home", "token").symlink_to(f)
    proc = sec.run("--put", "home", "token", input=TOKEN)
    assert_refused(proc, value, "secret home/token")
    assert TOKEN not in proc.stderr
    assert_untouched(f, value, gid, mode)


@pytest.mark.parametrize("args", [("--copy",), ("--copy", "memory", "k"),
                                  ("--copy", "memory", "k", "home", "x"), ("--put",),
                                  ("--put", "home"), ("--put", "home", "token", "x")])
def test_copy_and_put_usage_errors_exit_2(sec, args):
    proc = sec.run(*args)
    assert (proc.returncode, proc.stdout) == (2, "")
    assert proc.stderr.startswith("usage: secret --generate <service> <name>")
    assert list(sec.root.iterdir()) == []


@pytest.mark.parametrize("bad", ["", "..", "a/b", "Memory", "a b", "café"])
def test_copy_and_put_refuse_bad_names(two_groups, bad):
    sec = two_groups
    for args in (("--copy", bad, "k", "home"), ("--copy", "memory", bad, "home"),
                 ("--copy", "memory", "k", bad), ("--put", bad, "k"), ("--put", "home", bad)):
        proc = sec.run(*args, input=TOKEN)
        assert proc.returncode == 2, (args, proc.stderr)
        assert "invalid" in proc.stderr
    assert list(sec.root.iterdir()) == []


# --- names and usage -------------------------------------------------------------


BAD_NAMES = ["", ".", "..", "../etc", "a/b", "/abs", "A", "Memory", "-x", "x_y", "a b", "a\nb",
             "a.b", "a" * 65, "café", "a\tb", "*"]


@pytest.mark.parametrize("bad", BAD_NAMES)
def test_bad_service_and_secret_names_refused(sec, bad):
    outside = sec.root.parent
    before = sorted(p.name for p in outside.iterdir())
    for args in (("--generate", bad, "k"), ("--generate", "memory", bad), (bad, "k"),
                 ("memory", bad)):
        proc = sec.run(*args)
        assert proc.returncode == 2, (args, proc.stderr)
        assert "invalid" in proc.stderr or "usage" in proc.stderr
    assert sorted(p.name for p in outside.iterdir()) == before
    assert list(sec.root.iterdir()) == []


def test_longest_allowed_name(sec):
    name = "a" * 64
    assert sec.run("--generate", "memory", name).returncode == 0


@pytest.mark.parametrize("args", [(), ("memory",), ("--generate",), ("--generate", "memory"),
                                  ("--generate", "memory", "a", "b"), ("memory", "a", "b"),
                                  ("--print", "memory", "a"), ("--bogus",)])
def test_usage_errors_exit_2(sec, args):
    proc = sec.run(*args)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr.startswith("usage: secret --generate <service> <name>")


def test_help_exits_0(sec):
    proc = sec.run("--help")
    assert proc.returncode == 0
    assert proc.stdout.startswith("usage: secret --generate")


def test_script_is_executable_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    assert os.access(SCRIPT, os.X_OK)
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- directory (Task 4.5, M4 slice S10) ----------------------------------------------
# `secret --directory <service>`: init's 12-secret-dirs.sh makes a service's secrets directory
# that no table puts a file in yet (the terminal's /secrets/workspace), so the container's
# subpath mount finds it. Group <service>, mode 0750, no file, nothing removed.


def test_directory_makes_an_empty_group_owned_0750_directory(sec):
    proc = sec.run("--directory", "memory")
    assert proc.returncode == 0, proc.stderr
    assert (proc.stdout, proc.stderr) == ("", "secret: directory memory\n")
    d = sec.root / "memory"
    st = d.lstat()
    assert stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o750
    assert st.st_gid == sec.gid
    assert list(d.iterdir()) == []


def test_directory_is_idempotent_and_keeps_what_is_there(sec):
    assert sec.run("--generate", "memory", "token").returncode == 0
    f = sec.path("memory", "token")
    value = f.read_text()
    os.chmod(f.parent, 0o777)
    proc = sec.run("--directory", "memory")
    assert proc.returncode == 0, proc.stderr
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o750
    assert f.read_text() == value and stat.S_IMODE(f.stat().st_mode) == 0o440
    assert sorted(p.name for p in f.parent.iterdir()) == ["token"]


def test_directory_refuses_an_unknown_service_and_makes_nothing(sec):
    proc = sec.run("--directory", "ghost")
    assert proc.returncode == 2
    assert "has no group for service ghost" in proc.stderr
    assert list(sec.root.iterdir()) == []


@pytest.mark.parametrize("args", [("--directory",), ("--directory", "memory", "extra"),
                                  ("--directory", "Memory"), ("--directory", "-memory"),
                                  ("--directory", "../memory")])
def test_directory_refuses_bad_arguments(sec, args):
    proc = sec.run(*args)
    assert proc.returncode == 2, (args, proc.stderr)
    assert list(sec.root.iterdir()) == []


def test_directory_refuses_a_symlinked_service_dir(sec, victim):
    f, value, gid, mode = victim
    (sec.root / "memory").symlink_to(f.parent)
    proc = sec.run("--directory", "memory")
    assert_refused(proc, value, "secret directory memory")
    assert_untouched(f, value, gid, mode)


def test_directory_refuses_a_file_in_its_place(sec):
    (sec.root / "memory").write_text("not a directory\n")
    proc = sec.run("--directory", "memory")
    assert proc.returncode == 5
    assert "cannot create" in proc.stderr
    assert (sec.root / "memory").read_text() == "not a directory\n"


def test_directory_needs_an_existing_root(sec, tmp_path):
    sec.extra["BP_SECRETS_DIR"] = str(tmp_path / "absent")
    proc = sec.run("--directory", "memory")
    assert proc.returncode == 2
    assert f"secrets root {tmp_path / 'absent'} does not exist" in proc.stderr
    assert not (tmp_path / "absent").exists()


# --- the owner (the backup saves only files init's user owns) ------------------------
#
# A test user cannot be root or make another user's file, so `id`, `ls` and `chown` are
# replaced on PATH: they say who runs and who owns, and record each chown.


def shims(sec, tmp_path, uid: int, owners: dict[str, int]) -> Path:
    """Put stand-ins first on PATH; ``owners`` maps the end of a path to its owner."""
    folder, log = tmp_path / "shims", tmp_path / "chown.log"
    folder.mkdir()
    log.write_text("")
    cases = "".join(f"    *{end}) o={owner} ;;\n" for end, owner in owners.items())
    for name, body in (("id", f"echo {uid}\n"),
                       ("ls", 'for p; do :; done\no=7000\ncase $p in\n' + cases +
                        '  esac\nprintf -- "-r--r----- 1 %s 1 1 x\\n" "$o"\n'),
                       ("chown", f'printf "%s\\n" "$*" >> "{log}"\n')):
        (folder / name).write_text("#!/bin/sh\n" + body)
        (folder / name).chmod(0o755)
    sec.extra["PATH"] = f"{folder}:{os.environ['PATH']}"
    return log


def test_put_as_root_gives_the_root_directorys_owner(two_groups, tmp_path):
    sec = two_groups
    log = shims(sec, tmp_path, 0, {"/home/token": 0})
    proc = sec.run("--put", "home", "token", input=TOKEN)
    assert (proc.returncode, proc.stderr) == (0, "secret: stored home/token\n")
    new_dir, new_file = log.read_text().splitlines()
    assert new_dir == f"-- 7000 {sec.root / 'home'}"
    assert new_file.startswith(f"-- 7000 {sec.root / 'home'}/.token.tmp.")
    log.write_text("")   # kept: the file is repaired where it is
    proc = sec.run("--put", "home", "token", input=TOKEN)
    assert (proc.returncode, proc.stderr) == (0, "secret: kept home/token\n")
    assert log.read_text().splitlines() == [f"-- 7000 {sec.path('home', 'token')}"]


@pytest.mark.parametrize("owner, said, same_file", [(0, "replaced", False), (7000, "kept", True)])
def test_put_writes_another_users_file_anew(two_groups, tmp_path, owner, said, same_file):
    sec = two_groups
    assert sec.run("--put", "home", "token", input=TOKEN).returncode == 0
    f = sec.path("home", "token")
    before, value = f.stat().st_ino, f.read_text()
    log = shims(sec, tmp_path, 7000, {"/home/token": owner})
    proc = sec.run("--put", "home", "token", input=TOKEN)
    assert (proc.returncode, proc.stderr) == (0, f"secret: {said} home/token\n")
    assert_secret_file(f, value, sec.home_gid)
    assert (f.stat().st_ino == before) is same_file
    assert log.read_text() == ""


PAIRED = ROOTFS / "opt" / "bp" / "lib" / "firststart" / "25-paired-secrets.sh"


def test_the_first_start_step_takes_over_a_paired_key(two_groups, tmp_path):
    sec = two_groups
    sec.groups.write_text(f"workspace {sec.gid}\nbphome {sec.home_gid}\n")
    sec.extra["BP_SECRET"] = str(SCRIPT)

    def step():
        return subprocess.run([sec.shell, str(PAIRED)], capture_output=True, text=True,
                              timeout=60, env=sec.environ())
    none = step()
    assert (none.returncode, none.stdout, none.stderr) == (0, "", "")
    for service, name in (("workspace", "codehardener-api-key"), ("bphome", "codehardener-read-key")):
        assert sec.run("--put", service, name, input=TOKEN).returncode == 0
    value = sec.path("bphome", "codehardener-read-key").read_text()
    shims(sec, tmp_path, 7000, {"/bphome/codehardener-read-key": 0})
    proc = step()
    assert (proc.returncode, proc.stdout) == (0, "")
    assert proc.stderr == ("secret: kept workspace/codehardener-api-key\n"
                           "secret: replaced bphome/codehardener-read-key\n")
    assert_secret_file(sec.path("bphome", "codehardener-read-key"), value, sec.home_gid)
