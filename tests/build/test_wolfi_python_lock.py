"""build/wolfi-python.lock and build/install_wolfi_python.sh (plan Revision 3 "Bases").

The lock names every apk package of the role images' Python runtime with its
cooldown rule; the installer installs exactly it and refuses any other result.
These tests run offline: the installer is driven with a fake `apk` (BP_APK) and a
fake `python3` on PATH, and the real install is covered by the image builds and
tests/container/test_images.py.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK = REPO_ROOT / "build" / "wolfi-python.lock"
SCRIPT = REPO_ROOT / "build" / "install_wolfi_python.sh"
LINE = re.compile(r"^(?P<name>[a-z0-9.+_-]+)=(?P<ver>[A-Za-z0-9._+-]+-r[0-9]+) "
                  r"(?P<rule>cooled|security) built=(?P<built>\d{4}-\d{2}-\d{2})"
                  r"(?: fixes=(?P<fixes>CVE-[0-9]+-[0-9]+(?:,CVE-[0-9]+-[0-9]+)*)"
                  r" rebuild_of=(?P<rb_ver>[A-Za-z0-9._+-]+-r[0-9]+)@(?P<rb_built>\d{4}-\d{2}-\d{2}))?$")
PINNED_ON = dt.date(2026, 11, 8)
CUTOFF = PINNED_ON - dt.timedelta(days=14)


def lock_rows(text: str | None = None) -> list[re.Match]:
    rows = []
    for line in (LOCK.read_text() if text is None else text).splitlines():
        if not line or line.startswith("#"):
            continue
        m = LINE.match(line)
        assert m, f"malformed lock line: {line!r}"
        rows.append(m)
    return rows


def rule_problems(rows: list[re.Match]) -> list[str]:
    """Every way the lock rows break the cooldown rules; [] when they follow them."""
    problems = []
    names = [m["name"] for m in rows]
    if len(names) != len(set(names)):
        problems.append("a package is pinned twice")
    for m in rows:
        built = dt.date.fromisoformat(m["built"])
        if m["rule"] == "cooled":
            if built > CUTOFF:
                problems.append(f"{m['name']} is marked cooled but was built {built}")
            continue
        if built <= CUTOFF:
            problems.append(f"{m['name']} is cooled; it needs no exception")
        # The strict reading (D1): a rebuild of the same upstream version as a
        # cooled build, not a new upstream release.
        if dt.date.fromisoformat(m["rb_built"]) > CUTOFF:
            problems.append(f"{m['name']}: rebuild_of {m['rb_ver']} is not a cooled build")
        if upstream(m["ver"]) != upstream(m["rb_ver"]):
            problems.append(f"{m['name']}: {m['ver']} is a new upstream release, not a rebuild "
                            f"of the cooled {m['rb_ver']}")
        if build_no(m["ver"]) <= build_no(m["rb_ver"]):
            problems.append(f"{m['name']}: {m['ver']} is not a later build than {m['rb_ver']}")
    return problems


def test_lock_rows_follow_the_cooldown_rules():
    assert rule_problems(lock_rows()) == []


def upstream(version: str) -> str:
    """The upstream version: the apk version without its -r<N> build number."""
    return re.sub(r"-r[0-9]+$", "", version)


def build_no(version: str) -> int:
    return int(version.rsplit("-r", 1)[1])


def test_lock_pins_one_python_314_and_no_pip():
    pins = {m["name"]: m["ver"] for m in lock_rows()}
    assert re.fullmatch(r"3\.14\.\d+(_git\d{8})?-r\d+", pins["python-3.14"]), pins["python-3.14"]
    assert pins["python-3.14-base"] == pins["python-3.14"]
    assert not [n for n in pins if re.match(r"python-3\.(?!14)", n)], "a second Python is locked"
    assert not [n for n in pins if n.startswith(("py3-pip", "py3.14-pip")) and n != "py3-pip-wheel"]
    assert not [n for n in pins if n.startswith("nodejs")], "Node is not part of these roles"


def test_exceptions_are_exactly_the_recorded_one():
    """Only the vendor security rebuild docs/base-images.md records is younger.

    libexpat1 is back at its newest cooled build (decision D1): its fix is the
    new upstream release 2.10.0, which the strict reading does not admit.
    """
    young = {m["name"]: (m["ver"], m["fixes"], m["rb_ver"]) for m in lock_rows()
             if m["rule"] == "security"}
    assert young == {
        "py3-pip-wheel": ("26.2.2-r2", "CVE-2026-114613,CVE-2026-111943", "26.2.2-r0"),
    }
    pins = {m["name"]: (m["ver"], m["rule"]) for m in lock_rows()}
    assert pins["libexpat1"] == ("2.9.0-r0", "cooled")


@pytest.fixture
def fake(tmp_path: Path):
    """A fake apk (BP_APK) and python3, recording what the installer asks for."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    apk = bin_dir / "apk"
    apk.write_text(
        "#!/bin/sh\n"
        f"S={state}\n"
        'case $1 in\n'
        '  add) shift; printf "%s\\n" "$@" > "$S/add-args"; exit "$(cat "$S/add-rc" 2>/dev/null || echo 0)" ;;\n'
        '  info) cat "$S/installed" ;;\n'
        '  *) exit 9 ;;\n'
        'esac\n')
    apk.chmod(0o755)
    py = bin_dir / "python3"
    py.write_text(f'#!/bin/sh\ncat "{state}/pyver"\n')
    py.chmod(0o755)

    class Fake:
        def __init__(self) -> None:
            self.state = state

        def run(self, lock_text: str, installed: list[str], pyver: str = "Python 3.14.8",
                add_rc: int = 0) -> subprocess.CompletedProcess:
            lock = tmp_path / "test.lock"
            lock.write_text(lock_text)
            (state / "installed").write_text("".join(f"{p}\n" for p in installed))
            (state / "pyver").write_text(pyver + "\n")
            (state / "add-rc").write_text(str(add_rc))
            env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "BP_APK": str(apk)}
            return subprocess.run(["sh", str(SCRIPT), str(lock)], capture_output=True, text=True,
                                  env=env, timeout=60)

        def add_args(self) -> list[str]:
            return (state / "add-args").read_text().split()

    return Fake()


GOOD = ("# comment\n\n"
        "busybox=1.38.0-r3 cooled built=2026-10-09\n"
        "python-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n"
        "libexpat1=2.10.0-r1 security built=2026-11-04 fixes=CVE-2026-113351 "
        "rebuild_of=2.10.0-r0@2026-11-02\n")
GOOD_SET = ["busybox-1.38.0-r3", "python-3.14-3.14.8_git20261021-r2", "libexpat1-2.10.0-r1"]


def test_installs_every_pin_and_accepts_the_exact_set(fake):
    proc = fake.run(GOOD, GOOD_SET)
    assert proc.returncode == 0, proc.stderr
    assert fake.add_args() == ["--no-cache", "busybox=1.38.0-r3",
                               "python-3.14=3.14.8_git20261021-r2", "libexpat1=2.10.0-r1"]
    assert proc.stdout == "install_wolfi_python: 3 packages installed as locked; Python 3.14.8\n"


@pytest.mark.parametrize("installed, needle", [
    (GOOD_SET + ["libstdc++-16.2.0-r2"], "not in the lock: [libstdc++-16.2.0-r2]"),
    (GOOD_SET[:2] + ["libexpat1-2.10.0-r2"], "not in the lock: [libexpat1-2.10.0-r2]; "
                                             "locked but not installed: [libexpat1-2.10.0-r1]"),
    (GOOD_SET[:2], "locked but not installed: [libexpat1-2.10.0-r1]"),
])
def test_refuses_any_other_installed_set(fake, installed, needle):
    proc = fake.run(GOOD, installed)
    assert proc.returncode == 1
    assert needle in proc.stderr, proc.stderr


def test_refuses_a_failed_apk_add_and_a_wrong_python(fake):
    proc = fake.run(GOOD, GOOD_SET, add_rc=3)
    assert (proc.returncode, proc.stderr) == (1, "install_wolfi_python: apk add failed\n")
    proc = fake.run(GOOD, GOOD_SET, pyver="Python 3.14.7")
    assert proc.returncode == 1
    assert "python3 reports 'Python 3.14.7', lock pins 3.14.8" in proc.stderr


@pytest.mark.parametrize("line, needle", [
    ("busybox 1.38.0-r3 cooled built=2026-10-09", "want <name>=<version>"),
    ("busybox=1.38.0 cooled built=2026-10-09", "has no -r<N> build number"),
    ("busybox=1.38.0-r3 latest built=2026-10-09", "rule must be cooled or security"),
    ("busybox=1.38.0-r3 cooled", "want built=YYYY-MM-DD"),
    ("busybox=1.38.0-r3 security built=2026-11-02", "a security pin needs fixes=CVE-"),
    ("busybox=1.38.0-r3 cooled built=2026-10-09 fixes=CVE-1-2", "a cooled pin lists no fixes"),
    ("busybox=1.38.0-r3 cooled built=2026-10-09 x y z", "too many fields"),
    ("busybox=1.38.0-r4 security built=2026-11-02 fixes=CVE-1-2",
     "a security pin needs rebuild_of=<cooled version>@<YYYY-MM-DD>, got 'nothing'"),
    ("busybox=1.38.0-r4 security built=2026-11-02 fixes=CVE-1-2 rebuild_of=1.38.0-r3",
     "a security pin needs rebuild_of="),
    ("busybox=1.38.0-r4 security built=2026-11-02 fixes=CVE-1-2 rebuild_of=1.38.0-r5@2026-10-01",
     "must be a later build than rebuild_of 1.38.0-r5"),
    ("busybox=1.38.0-r4 security built=2026-11-02 fixes=CVE-1-2 rebuild_of=1.38.0-r3@2026-11-03",
     "rebuild_of 1.38.0-r3 must be built before 2026-11-02"),
    ("Busy$box=1.38.0-r3 cooled built=2026-10-09", "invalid package name"),
    ("busybox=1.38.0-r3 cooled built=2026-10-09\nbusybox=1.38.0-r4 cooled built=2026-10-09",
     "busybox is pinned twice"),
])
def test_refuses_a_malformed_lock(fake, line, needle):
    proc = fake.run(line + "\npython-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n", GOOD_SET)
    assert proc.returncode == 2, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not (fake.state / "add-args").exists(), "apk ran on a malformed lock"


# The libexpat1 line the first Wolfi switch pinned (7056839): Wolfi's fix was the
# new upstream release 2.10.0. Under the strict reading it is refused, whether it
# names the cooled 2.9.0 build or names nothing.
OLD_LIBEXPAT = ("libexpat1=2.10.0-r0 security built=2026-11-02 "
                "fixes=CVE-2026-113351,CVE-2026-115506")


@pytest.mark.parametrize("line, needle", [
    (OLD_LIBEXPAT + " rebuild_of=2.9.0-r0@2026-10-06",
     "libexpat1 2.10.0-r0 is upstream 2.10.0, but the cooled build it names is upstream 2.9.0: "
     "a new upstream release is not a same-version security rebuild"),
    (OLD_LIBEXPAT, "a security pin needs rebuild_of=<cooled version>@<YYYY-MM-DD>, got 'nothing'"),
])
def test_refuses_the_old_libexpat1_new_upstream_pin(fake, line, needle):
    lock = "python-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n" + line + "\n"
    proc = fake.run(lock, ["python-3.14-3.14.8_git20261021-r2", "libexpat1-2.10.0-r0"])
    assert proc.returncode == 2, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not (fake.state / "add-args").exists(), "apk ran on a refused lock"


def test_lock_rule_check_refuses_the_old_libexpat1_line():
    """Negative control for test_lock_rows_follow_the_cooldown_rules: the real lock
    with libexpat1 swapped for the old line breaks the rules; without rebuild_of the
    line does not even parse."""
    text = re.sub(r"^libexpat1=.*$", OLD_LIBEXPAT + " rebuild_of=2.9.0-r0@2026-10-06",
                  LOCK.read_text(), flags=re.M)
    assert rule_problems(lock_rows(text)) == [
        "libexpat1: 2.10.0-r0 is a new upstream release, not a rebuild of the cooled 2.9.0-r0",
        "libexpat1: 2.10.0-r0 is not a later build than 2.9.0-r0"]
    assert LINE.match(OLD_LIBEXPAT) is None


def test_refuses_a_lock_without_python_or_any_pin(fake):
    proc = fake.run("busybox=1.38.0-r3 cooled built=2026-10-09\n", GOOD_SET)
    assert (proc.returncode, proc.stderr.strip()) == (2, f"install_wolfi_python: lock {fake.state.parent}"
                                                         "/test.lock does not pin python-3.14")
    proc = fake.run("# nothing\n", GOOD_SET)
    assert proc.returncode == 2 and "pins no package" in proc.stderr


def test_real_lock_passes_the_installer_parser(fake):
    rows = lock_rows()
    installed = [f"{m['name']}-{m['ver']}" for m in rows]
    pyver = "Python " + next(m["ver"] for m in rows if m["name"] == "python-3.14").split("_")[0]
    proc = fake.run(LOCK.read_text(), installed, pyver=pyver)
    assert proc.returncode == 0, proc.stderr
    assert len(fake.add_args()) == len(rows) + 1


def test_script_is_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    assert os.access(SCRIPT, os.X_OK)
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
