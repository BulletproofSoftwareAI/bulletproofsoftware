"""build/wolfi-python.lock and build/install_wolfi_python.sh (plan Revision 3 "Bases").

The lock names every apk package of the role images' Python runtime with its
cooldown rule, under one cutoff line; the installer checks every recorded build
date against the signed APKINDEX, installs exactly the lock and refuses any other
result. These tests run offline: the installer is driven with a fake `apk`
(BP_APK) whose `update` writes an APKINDEX fixture (BP_APK_INDEX_DIR) and a fake
`python3` on PATH. The real index check runs in every image build
(tests/container/test_images.py and the compose builds).

build/wolfi-node.lock (Task 2.2) is the Node 26 runtime of the -node-services role image,
a further lock on top of build/wolfi-python.lock: the owner's ruling (plan Revision 8,
answer 3) puts the stack's one Python in the Node image too, so the Node lock carries only
what Node adds and the installer checks `node --version` when a lock pins nodejs-26 (a
fake `node` on PATH here).
"""

from __future__ import annotations

import datetime as dt
import io
import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK = REPO_ROOT / "build" / "wolfi-python.lock"
SCRIPT = REPO_ROOT / "build" / "install_wolfi_python.sh"
NODE_LOCK = REPO_ROOT / "build" / "wolfi-node.lock"
LINE = re.compile(r"^(?P<name>[a-z0-9.+_-]+)=(?P<ver>[A-Za-z0-9._+-]+-r[0-9]+) "
                  r"(?P<rule>cooled|security|exception) built=(?P<built>\d{4}-\d{2}-\d{2})"
                  r"(?: fixes=(?P<fixes>CVE-[0-9]+-[0-9]+(?:,CVE-[0-9]+-[0-9]+)*))?"
                  r"(?: rebuild_of=(?P<rb_ver>[A-Za-z0-9._+-]+-r[0-9]+)@(?P<rb_built>\d{4}-\d{2}-\d{2}))?"
                  r"(?: ruling=(?P<ruling>\d{4}-\d{2}-\d{2}))?$")
CUTOFF_LINE = re.compile(r"^cutoff=(\d{4}-\d{2}-\d{2})$")
# The owner's cooldown exceptions, each a new upstream release, admitted for these packages,
# this version and these fixes only; install_wolfi_python.sh (check_exception) enforces the
# same scope.
# 2026-12-07 ("Exception for both, ship now"; docs/base-images.md, "Re-pin of python-3.14 and
# openssl-4.0 (2026-12-07)"): Wolfi's OpenSSL 4.0.4-r0.
EXCEPTION_RULING = "2026-12-07"
EXCEPTION_PINS = ("openssl-4.0", "openssl-4.0-libcrypto", "openssl-4.0-libssl")
EXCEPTION_VERSION = "4.0.4-r0"
EXCEPTION_FIXES = "CVE-2026-107494,CVE-2026-124709"
# 2026-12-18 ("Exception now, v1.0.5"; docs/base-images.md, "Re-pin of nodejs-26
# (2026-12-18)"): Wolfi's nodejs-26 26.15.1-r0, for the five HIGH in 26.13.1-r0.
NODE_EXCEPTION_RULING = "2026-12-18"
NODE_EXCEPTION_FIXES = ("CVE-2026-143941,CVE-2026-143942,CVE-2026-143943,CVE-2026-143945,"
                        "CVE-2026-143948")
# ruling -> (packages, version, fixes)
EXCEPTIONS = {
    EXCEPTION_RULING: (EXCEPTION_PINS, EXCEPTION_VERSION, EXCEPTION_FIXES),
    NODE_EXCEPTION_RULING: (("nodejs-26",), "26.15.1-r0", NODE_EXCEPTION_FIXES),
}


def lock_cutoff(text: str | None = None) -> dt.date:
    """The one cutoff line, which must come before every pin."""
    lines = [ln for ln in (LOCK.read_text() if text is None else text).splitlines()
             if ln and not ln.startswith("#")]
    found = [CUTOFF_LINE.match(ln) for ln in lines]
    assert found and found[0], "the lock does not start with cutoff=YYYY-MM-DD"
    assert sum(1 for m in found if m) == 1, "more than one cutoff line"
    return dt.date.fromisoformat(found[0][1])


def lock_rows(text: str | None = None) -> list[re.Match]:
    rows = []
    for line in (LOCK.read_text() if text is None else text).splitlines():
        if not line or line.startswith("#") or CUTOFF_LINE.match(line):
            continue
        m = LINE.match(line)
        assert m, f"malformed lock line: {line!r}"
        rows.append(m)
    return rows


def upstream(version: str) -> str:
    """The upstream version: the apk version without its -r<N> build number."""
    return re.sub(r"-r[0-9]+$", "", version)


def build_no(version: str) -> int:
    return int(version.rsplit("-r", 1)[1])


def rule_problems(rows: list[re.Match], cutoff: dt.date) -> list[str]:
    """Every way the lock rows break the cooldown rules; [] when they follow them."""
    problems = []
    names = [m["name"] for m in rows]
    if len(names) != len(set(names)):
        problems.append("a package is pinned twice")
    for m in rows:
        built = dt.date.fromisoformat(m["built"])
        if m["ruling"] and m["rule"] != "exception":
            problems.append(f"{m['name']}: only an exception pin names a ruling")
        if m["rule"] == "exception":
            # One of the owner's rulings, and nothing wider.
            if built <= cutoff:
                problems.append(f"{m['name']} is cooled; it needs no exception")
            if m["rb_ver"]:
                problems.append(f"{m['name']}: an exception pin names no rebuild_of")
            if not m["fixes"]:
                problems.append(f"{m['name']}: an exception pin must name the CVEs it fixes")
            if m["ruling"] not in EXCEPTIONS:
                problems.append(f"{m['name']}: an exception pin must name one of the owner's "
                                f"rulings ({', '.join(f'ruling={r}' for r in EXCEPTIONS)})")
                continue
            ruling = m["ruling"]
            pins, version, fixes = EXCEPTIONS[ruling]
            if m["name"] not in pins:
                problems.append(f"{m['name']}: the {ruling} exception does not admit it")
            if m["ver"] != version:
                problems.append(f"{m['name']}: the {ruling} exception admits "
                                f"{version} only, not {m['ver']}")
            if m["fixes"] and m["fixes"] != fixes:
                problems.append(f"{m['name']}: the {ruling} exception fixes "
                                f"{fixes}, not {m['fixes']}")
            continue
        if m["rule"] == "cooled":
            if built > cutoff:
                problems.append(f"{m['name']} is marked cooled but was built {built}")
            if m["fixes"] or m["rb_ver"]:
                problems.append(f"{m['name']}: a cooled pin carries no fixes or rebuild_of")
            continue
        if built <= cutoff:
            problems.append(f"{m['name']} is cooled; it needs no exception")
        if not m["fixes"]:
            problems.append(f"{m['name']}: a security pin must name the CVEs it fixes")
        if not m["rb_ver"]:
            problems.append(f"{m['name']}: a security pin must name the cooled build it rebuilds")
            continue
        # The strict reading (D1): a rebuild of the same upstream version as a
        # cooled build, not a new upstream release.
        if dt.date.fromisoformat(m["rb_built"]) > cutoff:
            problems.append(f"{m['name']}: rebuild_of {m['rb_ver']} is not a cooled build")
        if upstream(m["ver"]) != upstream(m["rb_ver"]):
            problems.append(f"{m['name']}: {m['ver']} is a new upstream release, not a rebuild "
                            f"of the cooled {m['rb_ver']}")
        if build_no(m["ver"]) <= build_no(m["rb_ver"]):
            problems.append(f"{m['name']}: {m['ver']} is not a later build than {m['rb_ver']}")
    return problems


def test_lock_rows_follow_the_cooldown_rules():
    # Re-pinned 2026-12-07 (python-3.14 cooled, openssl-4.0 under the owner's exception):
    # the cutoff is 14 days before that date.
    assert lock_cutoff() == dt.date(2026, 11, 23)
    assert rule_problems(lock_rows(), lock_cutoff()) == []


@pytest.mark.parametrize("line, problem", [
    ("busybox=1.38.0-r3 cooled built=2026-10-09 fixes=CVE-1-2",
     "busybox: a cooled pin carries no fixes or rebuild_of"),
    ("busybox=1.38.0-r3 cooled built=2026-10-09 rebuild_of=1.38.0-r2@2026-10-01",
     "busybox: a cooled pin carries no fixes or rebuild_of"),
    ("busybox=1.38.0-r4 security built=2026-11-02 rebuild_of=1.38.0-r3@2026-10-09",
     "busybox: a security pin must name the CVEs it fixes"),
    ("busybox=1.38.0-r4 security built=2026-11-02 fixes=CVE-1-2",
     "busybox: a security pin must name the cooled build it rebuilds"),
    ("busybox=1.38.0-r4 security built=2026-11-02",
     "busybox: a security pin must name the cooled build it rebuilds"),
])
def test_rule_check_reports_missing_or_extra_fields(line, problem):
    """L1: a problem is reported for each rule a row breaks, never a TypeError."""
    assert problem in rule_problems(lock_rows(line), dt.date(2026, 10, 25))


def test_lock_pins_one_python_314_and_no_pip():
    pins = {m["name"]: m["ver"] for m in lock_rows()}
    assert re.fullmatch(r"3\.14\.\d+(_git\d{8})?-r\d+", pins["python-3.14"]), pins["python-3.14"]
    assert pins["python-3.14-base"] == pins["python-3.14"]
    assert not [n for n in pins if re.match(r"python-3\.(?!14)", n)], "a second Python is locked"
    assert not [n for n in pins if n.startswith(("py3-pip", "py3.14-pip")) and n != "py3-pip-wheel"]
    assert not [n for n in pins if n.startswith("nodejs")], "Node is not part of these roles"


def test_exceptions_are_exactly_the_recorded_one():
    """The only pins younger than the cutoff are the OpenSSL 4.0 libraries at 4.0.4-r0, under
    the owner's exception of 2026-12-07, and glibc 2.44-r34 (its four packages), a security
    pin under D1 since 2026-12-19: Wolfi's rebuild of the same upstream 2.44 as the cooled
    2.44-r9, the fix for CVE-2026-136270 (HIGH, the v1.0.5 release scan) and CVE-2026-146838.

    The re-pin of 2026-11-16 (decision D1) moved the cutoff to 2026-11-02. libexpat1's
    fix, the new upstream release 2.10.0-r0 (built 2026-11-02), is now cooled, and
    the one former exception, py3-pip-wheel 26.2.2-r2 (built 2026-10-29), is on or
    before the new cutoff, so the rules require it to be pinned as cooled too. The re-pin
    of 2026-12-07 moved the cutoff to 2026-11-23 and python-3.14 to the cooled
    3.14.10_git20261118-r0 (CVE-2026-115791).
    """
    young = {m["name"]: (m["ver"], m["fixes"], m["rb_ver"], m["rb_built"]) for m in lock_rows()
             if m["rule"] == "security"}
    assert young == {name: ("2.44-r34", "CVE-2026-136270,CVE-2026-146838", "2.44-r9",
                            "2026-10-21")
                     for name in ("glibc-2.44", "glibc-2.44-locale-posix", "ld-linux-2.44",
                                  "libcrypt1-2.44")}
    excepted = {m["name"]: (m["ver"], m["built"], m["fixes"], m["ruling"]) for m in lock_rows()
                if m["rule"] == "exception"}
    assert excepted == {name: ("4.0.4-r0", "2026-12-01", "CVE-2026-107494,CVE-2026-124709",
                               "2026-12-07")
                        for name in ("openssl-4.0-libcrypto", "openssl-4.0-libssl")}
    pins = {m["name"]: (m["ver"], m["rule"], m["built"]) for m in lock_rows()}
    assert pins["libexpat1"] == ("2.10.0-r0", "cooled", "2026-11-02")
    assert pins["py3-pip-wheel"] == ("26.2.2-r2", "cooled", "2026-10-29")
    for name in ("python-3.14", "python-3.14-base", "python-3.14-runtime"):
        assert pins[name] == ("3.14.10_git20261118-r0", "cooled", "2026-11-18"), name


# --- the installer, with a fake apk and an APKINDEX fixture ----------------------


def stamp(day: str, hms: str = "12:00:00") -> int:
    """Unix seconds for <day>T<hms>Z, as APKINDEX's t: field records a build."""
    return int(dt.datetime.fromisoformat(f"{day}T{hms}+00:00").timestamp())


def apkindex(records: list[tuple[str, str, int]]) -> bytes:
    """An APKINDEX.tar.gz like Wolfi's: signature members, DESCRIPTION, APKINDEX."""
    text = "".join(f"C:Q1fake=\nP:{p}\nV:{v}\nA:aarch64\nS:1\nI:1\nT:{p}\nL:MIT\no:{p}\nt:{t}\n\n"
                   for p, v, t in records)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in ((".SIGN.RSA256.chainguard-test.rsa.pub", b"sig"),
                           ("DESCRIPTION", b"test"), ("APKINDEX", text.encode())):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# The index the GOOD lock is checked against: the pins, the cooled build the
# security pin rebuilds, and neighbours that are not pinned.
INDEX = [
    ("busybox", "1.38.0-r2", stamp("2026-09-01")),
    ("busybox", "1.38.0-r3", stamp("2026-10-09", "04:58:57")),
    ("python-3.14", "3.14.8_git20261021-r2", stamp("2026-10-23", "23:59:59")),
    ("py3-pip-wheel", "26.2.2-r0", stamp("2026-10-21", "00:11:00")),
    ("py3-pip-wheel", "26.2.2-r1", stamp("2026-10-29", "09:47:00")),
    ("py3-pip-wheel", "26.2.2-r2", stamp("2026-10-29", "19:04:00")),
    ("libexpat1", "2.9.0-r0", stamp("2026-10-06", "00:03:00")),
    ("libexpat1", "2.10.0-r0", stamp("2026-11-02", "11:55:00")),
    ("libexpat1", "2.10.0-r1", stamp("2026-11-04", "19:22:00")),
]


# The build time the installer tests run at (its cooldown checks count from it).
NOW = "2026-11-09T12:00:00"


@pytest.fixture
def fake(tmp_path: Path):
    """A fake apk (BP_APK) and python3, recording what the installer asks for.

    `apk update` writes the APKINDEX fixture into BP_APK_INDEX_DIR, or fails, or
    writes nothing or a corrupt file, as the test asks."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    index_dir = tmp_path / "apk-cache"
    index_dir.mkdir()
    apk = bin_dir / "apk"
    apk.write_text(
        "#!/bin/sh\n"
        f"S={state}\n"
        f"I={index_dir}\n"
        'case $1 in\n'
        '  update) rc=$(cat "$S/update-rc"); [ "$rc" = 0 ] || exit "$rc"\n'
        '          [ -f "$S/index.tar.gz" ] && cp "$S/index.tar.gz" "$I/APKINDEX.0a1b2c3d.tar.gz"\n'
        '          exit 0 ;;\n'
        '  add) shift; printf "%s\\n" "$@" > "$S/add-args"\n'
        '       case $(cat "$S/add-index") in\n'
        '         change) printf x >> "$I/APKINDEX.0a1b2c3d.tar.gz" ;;\n'
        '         remove) rm -f "$I"/APKINDEX.*.tar.gz ;;\n'
        '         another) cp "$S/index.tar.gz" "$I/APKINDEX.ffff0000.tar.gz" ;;\n'
        '       esac\n'
        '       exit "$(cat "$S/add-rc" 2>/dev/null || echo 0)" ;;\n'
        '  info) cat "$S/installed" ;;\n'
        '  *) exit 9 ;;\n'
        'esac\n')
    apk.chmod(0o755)
    py = bin_dir / "python3"
    py.write_text(f'#!/bin/sh\ncat "{state}/pyver"\n')
    py.chmod(0o755)
    # node: answers only --version, and records that it was asked; no nodever file means
    # there is no node (the shell's "not found", exit 127).
    node = bin_dir / "node"
    node.write_text(f'#!/bin/sh\n[ "$*" = "--version" ] || exit 9\n: > "{state}/node-ran"\n'
                    f'[ -f "{state}/nodever" ] || {{ echo "node: not found" >&2; exit 127; }}\n'
                    f'cat "{state}/nodever"\n')
    node.chmod(0o755)
    # date(1): the installer asks only `date -u +%s`, the build time.
    date = bin_dir / "date"
    date.write_text(f'#!/bin/sh\n[ "$*" = "-u +%s" ] || exit 9\ncat "{state}/now"\n')
    date.chmod(0o755)

    class Fake:
        def __init__(self) -> None:
            self.state = state
            self.index_dir = index_dir

        def run(self, lock_text: str, installed: list[str], pyver: str = "Python 3.14.8",
                add_rc: int = 0, index: list[tuple[str, str, int]] | bytes | None = INDEX,
                update_rc: int = 0, now: str = NOW,
                add_index: str = "keep",
                extra: tuple[str, ...] = (),
                nodever: str | None = "v26.12.1") -> subprocess.CompletedProcess:
            lock = tmp_path / "test.lock"
            lock.write_text(lock_text)
            # Further locks (a role's own packages, Task 2.10), installed with the first.
            extra_paths = []
            for i, text in enumerate(extra, 1):
                path = tmp_path / f"extra-{i}.lock"
                path.write_text(text)
                extra_paths.append(str(path))
            (state / "installed").write_text("".join(f"{p}\n" for p in installed))
            (state / "pyver").write_text(pyver + "\n")
            for name in ("nodever", "node-ran"):
                if (state / name).exists():
                    (state / name).unlink()
            if nodever is not None:
                (state / "nodever").write_text(nodever + "\n")
            (state / "add-rc").write_text(str(add_rc))
            (state / "update-rc").write_text(str(update_rc))
            (state / "add-index").write_text(add_index)
            (state / "now").write_text(now if not now[:4].isdigit() or "T" not in now
                                       else str(stamp(*now.split("T"))) + "\n")
            blob = state / "index.tar.gz"
            if blob.exists():
                blob.unlink()
            if index is not None:
                blob.write_bytes(index if isinstance(index, bytes) else apkindex(index))
            env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "BP_APK": str(apk),
                   "BP_APK_INDEX_DIR": str(index_dir)}
            return subprocess.run(["sh", str(SCRIPT), str(lock), *extra_paths],
                                  capture_output=True, text=True, env=env, timeout=60)

        def add_args(self) -> list[str]:
            return (state / "add-args").read_text().split()

        def apk_ran_add(self) -> bool:
            return (state / "add-args").exists()

        def node_ran(self) -> bool:
            return (state / "node-ran").exists()

    return Fake()


GOOD = ("# comment\n\ncutoff=2026-10-25\n"
        "busybox=1.38.0-r3 cooled built=2026-10-09\n"
        "python-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n"
        "py3-pip-wheel=26.2.2-r2 security built=2026-10-29 fixes=CVE-2026-114613,CVE-2026-111943 "
        "rebuild_of=26.2.2-r0@2026-10-21\n")
GOOD_SET = ["busybox-1.38.0-r3", "python-3.14-3.14.8_git20261021-r2", "py3-pip-wheel-26.2.2-r2"]
INDEX_OK = ("install_wolfi_python: signed APKINDEX: 3 pins and 1 rebuild_of builds listed with "
            "the recorded build dates (cutoff 2026-10-25)\n")


def test_installs_every_pin_and_accepts_the_exact_set(fake):
    proc = fake.run(GOOD, GOOD_SET)
    assert proc.returncode == 0, proc.stderr
    # The index apk installs from is the one whose dates were checked: apk add
    # keeps the cached index (no --no-cache, which fetches a new one).
    assert fake.add_args() == ["--cache-max-age", "525600", "busybox=1.38.0-r3",
                               "python-3.14=3.14.8_git20261021-r2", "py3-pip-wheel=26.2.2-r2"]
    assert proc.stdout == INDEX_OK + "install_wolfi_python: 3 packages installed as locked; Python 3.14.8\n"
    assert list(fake.index_dir.iterdir()) == [], "the cached APKINDEX was left in the image"


@pytest.mark.parametrize("installed, needle", [
    (GOOD_SET + ["libstdc++-16.2.0-r2"], "not in the lock: [libstdc++-16.2.0-r2]"),
    (GOOD_SET[:2] + ["py3-pip-wheel-26.2.2-r1"], "not in the lock: [py3-pip-wheel-26.2.2-r1]; "
                                                 "locked but not installed: [py3-pip-wheel-26.2.2-r2]"),
    (GOOD_SET[:2], "locked but not installed: [py3-pip-wheel-26.2.2-r2]"),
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


# --- M1: the cutoff is the lock's, and every date is checked against the index ---


@pytest.mark.parametrize("edit, needle", [
    # (a) The cutoff binds: a cooled pin built after it, a security pin built on
    # or before it, and a rebuild_of dated after it are refused.
    (lambda t: t.replace("busybox=1.38.0-r3 cooled built=2026-10-09",
                         "busybox=1.38.0-r3 cooled built=2026-10-26"),
     "busybox 1.38.0-r3 is marked cooled but was built 2026-10-26, after the cutoff 2026-10-25"),
    (lambda t: t.replace("security built=2026-10-29", "security built=2026-10-25"),
     "py3-pip-wheel 26.2.2-r2 was built 2026-10-25, on or before the cutoff 2026-10-25: pin it as cooled"),
    (lambda t: t.replace("rebuild_of=26.2.2-r0@2026-10-21", "rebuild_of=26.2.2-r1@2026-10-26"),
     "py3-pip-wheel rebuild_of 26.2.2-r1 is dated 2026-10-26, after the cutoff 2026-10-25: "
     "it is not a cooled build"),
    # The fixture the first rule shipped with: an uncooled rebuild_of.
    (lambda t: t.replace(
        "py3-pip-wheel=26.2.2-r2 security built=2026-10-29 fixes=CVE-2026-114613,CVE-2026-111943 "
        "rebuild_of=26.2.2-r0@2026-10-21",
        "libexpat1=2.10.0-r1 security built=2026-11-04 fixes=CVE-2026-113351 "
        "rebuild_of=2.10.0-r0@2026-11-02"),
     "libexpat1 rebuild_of 2.10.0-r0 is dated 2026-11-02, after the cutoff 2026-10-25"),
    (lambda t: t.replace("cutoff=2026-10-25\n", ""), "the lock must start with cutoff=YYYY-MM-DD"),
    (lambda t: t.replace("cutoff=2026-10-25\n", "cutoff=2026-10-25\ncutoff=2026-11-08\n"),
     "a second cutoff line"),
    (lambda t: t.replace("cutoff=2026-10-25", "cutoff=25.10.2026"),
     "the lock must start with cutoff=YYYY-MM-DD, got 'cutoff=25.10.2026'"),
])
def test_the_lock_cutoff_binds_every_date(fake, edit, needle):
    proc = fake.run(edit(GOOD), GOOD_SET)
    assert proc.returncode == 2, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add(), "apk add ran on a refused lock"


@pytest.mark.parametrize("edit, needle", [
    # (b) A fabricated rebuild_of: a build of the new upstream release, dated
    # before the cutoff to pass the date rules. The index dates it 2026-11-02.
    (lambda t: t.replace(
        "py3-pip-wheel=26.2.2-r2 security built=2026-10-29 fixes=CVE-2026-114613,CVE-2026-111943 "
        "rebuild_of=26.2.2-r0@2026-10-21",
        "libexpat1=2.10.0-r1 security built=2026-11-04 fixes=CVE-2026-113351 "
        "rebuild_of=2.10.0-r0@2026-10-01"),
     "rebuild_of libexpat1=2.10.0-r0: the signed APKINDEX dates it 2026-11-02, the lock says 2026-10-01"),
    # A rebuild_of build that does not exist.
    (lambda t: t.replace("security built=2026-10-29", "security built=2026-11-05").replace(
        "py3-pip-wheel=26.2.2-r2", "py3-pip-wheel=26.2.2-r7").replace(
        "rebuild_of=26.2.2-r0@2026-10-21", "rebuild_of=26.2.2-r6@2026-10-20"),
     "rebuild_of py3-pip-wheel=26.2.2-r6 is not in the signed APKINDEX"),
    # A pin's own built= that the index does not confirm, and a pin it does not list.
    (lambda t: t.replace("busybox=1.38.0-r3 cooled built=2026-10-09",
                         "busybox=1.38.0-r3 cooled built=2026-10-08"),
     "pin busybox=1.38.0-r3: the signed APKINDEX dates it 2026-10-09, the lock says 2026-10-08"),
    (lambda t: t.replace("busybox=1.38.0-r3 cooled", "busybox=1.38.0-r1 cooled"),
     "pin busybox=1.38.0-r1 is not in the signed APKINDEX"),
    # t: 2026-10-23T23:59:59Z is still 2026-10-23 in UTC; the next second is not.
    (lambda t: t.replace("python-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23",
                         "python-3.14=3.14.8_git20261021-r2 cooled built=2026-10-24"),
     "pin python-3.14=3.14.8_git20261021-r2: the signed APKINDEX dates it 2026-10-23, "
     "the lock says 2026-10-24"),
])
def test_every_date_is_checked_against_the_signed_index(fake, edit, needle):
    proc = fake.run(edit(GOOD), GOOD_SET)
    assert proc.returncode == 1, proc.stderr
    assert "the lock does not match the signed APKINDEX" in proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add(), "apk add ran although the index check failed"


@pytest.mark.parametrize("kwargs, needle", [
    ({"update_rc": 1}, "apk update failed: no verified APKINDEX to check the lock against"),
    ({"index": None}, "no APKINDEX.*.tar.gz in"),
    ({"index": b"not a tarball"}, "cannot read APKINDEX from"),
    ({"index": []}, "the APKINDEX lists no package"),
])
def test_an_unreadable_index_stops_the_build(fake, kwargs, needle):
    proc = fake.run(GOOD, GOOD_SET, **kwargs)
    assert proc.returncode == 1, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add(), "apk add ran without an index check"


@pytest.mark.parametrize("day, hms", [("2028-02-29", "23:59:59"), ("2024-12-31", "00:00:00"),
                                      ("2026-03-01", "00:00:01"), ("2000-01-01", "12:00:00")])
def test_build_times_become_utc_dates(fake, day, hms):
    lock = f"cutoff=2030-01-01\npython-3.14=3.14.8_git20261021-r2 cooled built={day}\n"
    proc = fake.run(lock, ["python-3.14-3.14.8_git20261021-r2"],
                    index=[("python-3.14", "3.14.8_git20261021-r2", stamp(day, hms))],
                    now="2030-02-01T00:00:00")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("line, needle", [
    ("busybox 1.38.0-r3 cooled built=2026-10-09", "want <name>=<version>"),
    ("busybox=1.38.0 cooled built=2026-10-09", "has no -r<N> build number"),
    ("busybox=1.38.0-r3 latest built=2026-10-09", "rule must be cooled, security or exception"),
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
    proc = fake.run("cutoff=2026-10-25\n" + line +
                    "\npython-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n", GOOD_SET)
    assert proc.returncode == 2, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add(), "apk ran on a malformed lock"


# The libexpat1 line the first Wolfi switch pinned (7056839): Wolfi's fix was the
# new upstream release 2.10.0. Under the strict reading it is refused, whether it
# names the cooled 2.9.0 build or names nothing. (Since the 2026-11-16 re-pin the
# real lock pins that build as cooled; these tests keep the 2026-10-25 cutoff.)
OLD_LIBEXPAT = ("libexpat1=2.10.0-r0 security built=2026-11-02 "
                "fixes=CVE-2026-113351,CVE-2026-115506")


@pytest.mark.parametrize("line, needle", [
    (OLD_LIBEXPAT + " rebuild_of=2.9.0-r0@2026-10-06",
     "libexpat1 2.10.0-r0 is upstream 2.10.0, but the cooled build it names is upstream 2.9.0: "
     "a new upstream release is not a same-version security rebuild"),
    (OLD_LIBEXPAT, "a security pin needs rebuild_of=<cooled version>@<YYYY-MM-DD>, got 'nothing'"),
])
def test_refuses_the_old_libexpat1_new_upstream_pin(fake, line, needle):
    lock = "cutoff=2026-10-25\npython-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n" + line + "\n"
    proc = fake.run(lock, ["python-3.14-3.14.8_git20261021-r2", "libexpat1-2.10.0-r0"])
    assert proc.returncode == 2, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add(), "apk ran on a refused lock"


def test_lock_rule_check_refuses_the_old_libexpat1_line():
    """Negative control for test_lock_rows_follow_the_cooldown_rules: the real lock
    with libexpat1 swapped for the old line breaks the rules, with or without a
    rebuild_of. Under the real lock's cutoff (2026-11-23) its build is also cooled,
    so a security pin for it is refused on that count too."""
    cooled = "libexpat1 is cooled; it needs no exception"
    for tail, want in (
            (" rebuild_of=2.9.0-r0@2026-10-06",
             [cooled,
              "libexpat1: 2.10.0-r0 is a new upstream release, not a rebuild of the cooled 2.9.0-r0",
              "libexpat1: 2.10.0-r0 is not a later build than 2.9.0-r0"]),
            ("", [cooled, "libexpat1: a security pin must name the cooled build it rebuilds"])):
        text = re.sub(r"^libexpat1=.*$", OLD_LIBEXPAT + tail, LOCK.read_text(), flags=re.M)
        assert rule_problems(lock_rows(text), lock_cutoff(text)) == want


def test_refuses_a_lock_without_cutoff_python_or_any_pin(fake):
    proc = fake.run("cutoff=2026-10-25\nbusybox=1.38.0-r3 cooled built=2026-10-09\n", GOOD_SET)
    assert (proc.returncode, proc.stderr.strip()) == (2, f"install_wolfi_python: lock {fake.state.parent}"
                                                         "/test.lock does not pin python-3.14")
    proc = fake.run("# nothing\n", GOOD_SET)
    assert proc.returncode == 2 and "has no cutoff line" in proc.stderr
    proc = fake.run("cutoff=2026-10-25\n", GOOD_SET)
    assert proc.returncode == 2 and "pins no package" in proc.stderr


def real_lock_index(times: dict[str, int] | None = None) -> list[tuple[str, str, int]]:
    """An index listing the real lock's pins at noon UTC of their recorded dates,
    or a named package at the t: given for it."""
    rows = lock_rows()
    times = times or {}
    index = [(m["name"], m["ver"], times.get(m["name"], stamp(m["built"]))) for m in rows]
    index += [(m["name"], m["rb_ver"], stamp(m["rb_built"])) for m in rows if m["rb_ver"]]
    return index


def real_lock_run(fake, index, now):
    rows = lock_rows()
    installed = [f"{m['name']}-{m['ver']}" for m in rows]
    pyver = "Python " + next(m["ver"] for m in rows if m["name"] == "python-3.14").split("_")[0]
    return fake.run(LOCK.read_text(), installed, pyver=pyver, index=index, now=now)


def test_real_lock_passes_the_installer(fake):
    """The real lock against an index that lists its pins at their recorded dates
    (the real signed index is checked in every image build). The build runs on the day of
    the 2026-12-19 re-pin, after the youngest pin (glibc 2.44-r34, built 2026-12-13) and more
    than 14 days after the cutoff. Each of glibc's four security pins names its cooled
    2.44-r9 build, so the installer checks four rebuild_of builds too."""
    rows = lock_rows()
    rebuilds = [m for m in rows if m["rb_ver"]]
    assert len(rebuilds) == 4
    proc = real_lock_run(fake, real_lock_index(), now="2026-12-19T12:00:00")
    assert proc.returncode == 0, proc.stderr
    assert len(fake.add_args()) == len(rows) + 2
    assert (f"signed APKINDEX: {len(rows)} pins and {len(rebuilds)} rebuild_of builds listed "
            "with the recorded build dates (cutoff 2026-11-23)") in proc.stdout


# The build times of the 2026-12-07 re-pin in the APKINDEX of packages.wolfi.dev/os, the
# same on aarch64 and x86_64 (fetched 2026-12-07): python-3.14* 3.14.10_git20261118-r0 at
# 2026-11-18T02:51:34Z and openssl-4.0* 4.0.4-r0 at 2026-12-01T21:01:42Z.
PYTHON_3_14_10_T = 1794970294
OPENSSL_4_0_4_R0_T = 1796158902


def test_real_lock_builds_only_from_2026_12_07(fake):
    """Since the 2026-12-07 re-pin the cutoff, 2026-11-23, binds an image build of the real
    lock: refused until 2026-12-07T00:00:00Z. python-3.14, the youngest cooled pin, is 14
    days old from 2026-12-02T02:51:34Z, before that. The two OpenSSL pins, under the owner's
    exception, are 5 days old at that build and skip the cooldown."""
    assert PYTHON_3_14_10_T == stamp("2026-11-18", "02:51:34")
    assert OPENSSL_4_0_4_R0_T == stamp("2026-12-01", "21:01:42")
    index = real_lock_index({
        "python-3.14": PYTHON_3_14_10_T, "python-3.14-base": PYTHON_3_14_10_T,
        "python-3.14-runtime": PYTHON_3_14_10_T, "openssl-4.0-libcrypto": OPENSSL_4_0_4_R0_T,
        "openssl-4.0-libssl": OPENSSL_4_0_4_R0_T})
    proc = real_lock_run(fake, index, now="2026-12-06T23:59:59")
    assert proc.returncode == 2, proc.stderr
    assert ("the cutoff 2026-11-23 is less than 14 days before this build: the lock is not "
            "cooled yet") in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()
    proc = real_lock_run(fake, index, now="2026-12-07T00:00:00")
    assert proc.returncode == 0, proc.stderr


# --- the owner's exception of 2026-12-07: OpenSSL 4.0.4-r0, and nothing else ------------

EXC_TAIL = " exception built=2026-12-01 fixes=CVE-2026-107494,CVE-2026-124709 ruling=2026-12-07"
EXC_HEAD = "cutoff=2026-11-23\npython-3.14=3.14.10_git20261118-r0 cooled built=2026-11-18\n"
EXC_LOCK = EXC_HEAD + "".join(f"{name}=4.0.4-r0{EXC_TAIL}\n" for name in EXCEPTION_PINS)
EXC_SET = ["python-3.14-3.14.10_git20261118-r0"] + [f"{name}-4.0.4-r0" for name in EXCEPTION_PINS]
EXC_INDEX = ([("python-3.14", "3.14.10_git20261118-r0", PYTHON_3_14_10_T)]
             + [(name, "4.0.4-r0", OPENSSL_4_0_4_R0_T) for name in EXCEPTION_PINS]
             + [("openssl-4.0-libssl", "4.0.3-r8", stamp("2026-10-19", "22:00:20")),
                ("openssl-4.0-libssl", "4.0.4-r1", stamp("2026-12-03")),
                ("openssl-provider-legacy-allowed", "4.1.1-r0", stamp("2026-12-01", "17:05:39")),
                ("python-3.14-base", "3.14.10_git20261202-r0", stamp("2026-12-02", "01:19:27"))])
EXC_NOW = "2026-12-07T00:00:00"


def test_the_owners_exception_admits_openssl_4_0_4_r0(fake):
    """The three OpenSSL 4.0 packages at 4.0.4-r0, with the ruling and its two fixes, are
    installed although they are 5 days old at this build: the exception skips the cooldown,
    as the security rule does, and their build dates are still checked against the index."""
    proc = fake.run(EXC_LOCK, EXC_SET, pyver="Python 3.14.10", index=EXC_INDEX, now=EXC_NOW)
    assert proc.returncode == 0, proc.stderr
    assert fake.add_args() == ["--cache-max-age", "525600", "python-3.14=3.14.10_git20261118-r0",
                               "openssl-4.0=4.0.4-r0", "openssl-4.0-libcrypto=4.0.4-r0",
                               "openssl-4.0-libssl=4.0.4-r0"]
    assert proc.stdout == ("install_wolfi_python: signed APKINDEX: 4 pins and 0 rebuild_of builds "
                           "listed with the recorded build dates (cutoff 2026-11-23)\n"
                           "install_wolfi_python: 4 packages installed as locked; Python 3.14.10\n")


def test_an_exception_pin_is_dated_by_the_signed_index(fake):
    text = EXC_LOCK.replace("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01",
                            "openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-02")
    proc = fake.run(text, EXC_SET, pyver="Python 3.14.10", index=EXC_INDEX, now=EXC_NOW)
    assert proc.returncode == 1, proc.stderr
    assert ("pin openssl-4.0-libssl=4.0.4-r0: the signed APKINDEX dates it 2026-12-01, the lock "
            "says 2026-12-02") in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()


EXC_NOT_ADMITTED = ("the 2026-12-07 exception admits only openssl-4.0, openssl-4.0-libcrypto and "
                    "openssl-4.0-libssl, not ")
EXC_NO_RULING = ("an exception pin needs the owner's ruling, ruling=2026-12-07 or ruling=2026-12-18, "
                 "got ")
EXC_NO_FIXES = "an exception pin needs fixes=<CVE,...> before its ruling, got "


@pytest.mark.parametrize("line, needle", [
    # Another package: OpenSSL's provider (a separate origin) and a newer Python.
    ("openssl-provider-legacy-allowed=4.1.1-r0" + EXC_TAIL,
     EXC_NOT_ADMITTED + "openssl-provider-legacy-allowed"),
    ("python-3.14-base=3.14.10_git20261202-r0 exception built=2026-12-02 "
     "fixes=CVE-2026-107494,CVE-2026-124709 ruling=2026-12-07",
     EXC_NOT_ADMITTED + "python-3.14-base"),
    ("openssl-4.0-dev=4.0.4-r0" + EXC_TAIL, EXC_NOT_ADMITTED + "openssl-4.0-dev"),
    # Another OpenSSL version: a later rebuild of 4.0.4, or the next upstream release.
    ("openssl-4.0-libssl=4.0.4-r1 exception built=2026-12-03 "
     "fixes=CVE-2026-107494,CVE-2026-124709 ruling=2026-12-07",
     "the 2026-12-07 exception admits openssl-4.0-libssl only at 4.0.4-r0, not 4.0.4-r1"),
    ("openssl-4.0-libssl=4.0.5-r0" + EXC_TAIL,
     "the 2026-12-07 exception admits openssl-4.0-libssl only at 4.0.4-r0, not 4.0.5-r0"),
    # Without the ruling field, with another ruling, or with a rebuild_of in its place.
    ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 fixes=CVE-2026-107494,CVE-2026-124709",
     EXC_NO_RULING + "'nothing'"),
    ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 fixes=CVE-2026-107494,CVE-2026-124709 "
     "ruling=2026-11-08",
     EXC_NO_RULING + "'ruling=2026-11-08'"),
    ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 fixes=CVE-2026-107494,CVE-2026-124709 "
     "rebuild_of=4.0.3-r8@2026-10-19",
     EXC_NO_RULING + "'rebuild_of=4.0.3-r8@2026-10-19'"),
    ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 ruling=2026-12-07",
     EXC_NO_FIXES + "'ruling=2026-12-07'"),
    # The other ruling does not cover OpenSSL.
    ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 fixes=CVE-2026-107494,CVE-2026-124709 "
     "ruling=2026-12-18",
     "the 2026-12-18 exception admits only nodejs-26, not openssl-4.0-libssl"),
    # Other fixes than the ruling's two.
    ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 fixes=CVE-2026-107494 ruling=2026-12-07",
     "the 2026-12-07 exception needs fixes=CVE-2026-107494,CVE-2026-124709, got "
     "'fixes=CVE-2026-107494'"),
    # The security rule cannot admit 4.0.4-r0: it is a new upstream release (D1).
    ("openssl-4.0-libssl=4.0.4-r0 security built=2026-12-01 fixes=CVE-2026-107494,CVE-2026-124709 "
     "rebuild_of=4.0.3-r8@2026-10-19",
     "openssl-4.0-libssl 4.0.4-r0 is upstream 4.0.4, but the cooled build it names is upstream "
     "4.0.3: a new upstream release is not a same-version security rebuild"),
])
def test_the_exception_refuses_anything_wider(fake, line, needle):
    proc = fake.run(EXC_HEAD + line + "\n", EXC_SET, pyver="Python 3.14.10", index=EXC_INDEX,
                    now=EXC_NOW)
    assert proc.returncode == 2, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add(), "apk ran on a refused lock"


def test_an_exception_pin_on_or_before_the_cutoff_is_cooled(fake):
    proc = fake.run(EXC_LOCK.replace("cutoff=2026-11-23", "cutoff=2026-12-01"), EXC_SET,
                    pyver="Python 3.14.10", index=EXC_INDEX, now=EXC_NOW)
    assert proc.returncode == 2, proc.stderr
    assert ("openssl-4.0 4.0.4-r0 was built 2026-12-01, on or before the cutoff 2026-12-01: "
            "pin it as cooled") in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()


RULE_NO_RULING = ("openssl-4.0-libssl: an exception pin must name one of the owner's rulings "
                  "(ruling=2026-12-07, ruling=2026-12-18)")


def test_rule_check_admits_the_exception_and_nothing_wider():
    """The Python rule check (which the lock tests run on every real lock) has the same
    scope as the installer."""
    cutoff = dt.date(2026, 11, 23)
    assert rule_problems(lock_rows(EXC_LOCK), cutoff) == []
    for line, want in (
            ("openssl-provider-legacy-allowed=4.1.1-r0" + EXC_TAIL,
             ["openssl-provider-legacy-allowed: the 2026-12-07 exception does not admit it",
              "openssl-provider-legacy-allowed: the 2026-12-07 exception admits 4.0.4-r0 only, "
              "not 4.1.1-r0"]),
            ("openssl-4.0-libssl=4.0.4-r1" + EXC_TAIL,
             ["openssl-4.0-libssl: the 2026-12-07 exception admits 4.0.4-r0 only, not 4.0.4-r1"]),
            ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 "
             "fixes=CVE-2026-107494,CVE-2026-124709",
             [RULE_NO_RULING]),
            ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 "
             "fixes=CVE-2026-107494,CVE-2026-124709 ruling=2026-11-08",
             [RULE_NO_RULING]),
            ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-12-01 fixes=CVE-2026-107494 "
             "ruling=2026-12-07",
             ["openssl-4.0-libssl: the 2026-12-07 exception fixes CVE-2026-107494,CVE-2026-124709, "
              "not CVE-2026-107494"]),
            ("openssl-4.0-libssl=4.0.4-r0 exception built=2026-11-23 "
             "fixes=CVE-2026-107494,CVE-2026-124709 ruling=2026-12-07",
             ["openssl-4.0-libssl is cooled; it needs no exception"]),
            ("openssl-4.0-libssl=4.0.4-r0 cooled built=2026-11-23 ruling=2026-12-07",
             ["openssl-4.0-libssl: only an exception pin names a ruling"])):
        assert rule_problems(lock_rows(line), cutoff) == want, line


# --- Gemini round-2 LOW 2: apk installs from the index whose dates were checked ---


@pytest.mark.parametrize("add_index", ["change", "remove", "another"])
def test_an_index_that_changes_during_apk_add_stops_the_build(fake, add_index):
    proc = fake.run(GOOD, GOOD_SET, add_index=add_index)
    assert proc.returncode == 1, proc.stderr
    assert ("install_wolfi_python: the APKINDEX changed during apk add: apk did not install "
            "from the index whose dates were checked") in proc.stderr, proc.stderr


# --- Gemini round-2 LOW 3: the cooldown is checked in the build ---------------------


@pytest.mark.parametrize("now, ok", [
    ("2026-11-08T00:00:00", True),   # 14 days after the cutoff 2026-10-25
    ("2026-11-07T23:59:59", False),  # 13 days
    ("2026-10-20T12:00:00", False),  # before the cutoff itself
])
def test_the_cutoff_must_be_14_days_before_the_build(fake, now, ok):
    # Dates only: the pins' own build times are checked separately (below), so
    # this lock's one pin is old enough at any of these build times.
    lock = "cutoff=2026-10-25\npython-3.14=3.14.8_git20261021-r2 cooled built=2026-10-01\n"
    proc = fake.run(lock, ["python-3.14-3.14.8_git20261021-r2"],
                    index=[("python-3.14", "3.14.8_git20261021-r2", stamp("2026-10-01"))], now=now)
    if ok:
        assert proc.returncode == 0, proc.stderr
    else:
        assert proc.returncode == 2, proc.stderr
        assert ("the cutoff 2026-10-25 is less than 14 days before this build: "
                "the lock is not cooled yet") in proc.stderr, proc.stderr
        assert not fake.apk_ran_add()


def test_a_cooled_build_younger_than_14_days_is_refused(fake):
    """The cutoff counts in dates; each cooled build is also checked to the second.
    python built 2026-10-23T23:59:59Z, cutoff 2026-10-23, build 2026-11-06T12:00Z:
    the dates pass, but the build is 13.5 days old."""
    lock = "cutoff=2026-10-23\npython-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n"
    proc = fake.run(lock, ["python-3.14-3.14.8_git20261021-r2"], now="2026-11-06T12:00:00")
    assert proc.returncode == 1, proc.stderr
    assert ("pin python-3.14=3.14.8_git20261021-r2: built 2026-10-23, less than 14 days before "
            "this build") in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()
    proc = fake.run(lock, ["python-3.14-3.14.8_git20261021-r2"], now="2026-11-07T00:00:00")
    assert proc.returncode == 0, proc.stderr


def test_a_rebuild_of_build_younger_than_14_days_is_refused(fake):
    """A security pin skips the cooldown; the cooled build it rebuilds does not."""
    lock = ("cutoff=2026-10-21\n"
            "python-3.14=3.14.8_git20261021-r2 cooled built=2026-10-01\n"
            "py3-pip-wheel=26.2.2-r2 security built=2026-10-29 fixes=CVE-2026-114613 "
            "rebuild_of=26.2.2-r0@2026-10-21\n")
    index = [("python-3.14", "3.14.8_git20261021-r2", stamp("2026-10-01"))] + \
        [r for r in INDEX if r[0] == "py3-pip-wheel"]
    installed = ["python-3.14-3.14.8_git20261021-r2", "py3-pip-wheel-26.2.2-r2"]
    # r0 was built 2026-10-21T00:11Z; at 2026-11-04T00:00Z it is 13 days 23 h old.
    proc = fake.run(lock, installed, index=index, now="2026-11-04T00:00:00")
    assert proc.returncode == 1, proc.stderr
    assert ("rebuild_of py3-pip-wheel=26.2.2-r0: built 2026-10-21, less than 14 days before "
            "this build") in proc.stderr, proc.stderr
    # The security pin itself, built 2026-10-29, is 6 days old here and still passes.
    proc = fake.run(lock, installed, index=index, now="2026-11-04T00:11:00")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("now", ["", "yesterday\n", "-5\n"])
def test_an_unreadable_build_time_stops_the_build(fake, now):
    proc = fake.run(GOOD, GOOD_SET, now=now)
    assert proc.returncode == 1, proc.stderr
    assert "cannot read the build time from date -u +%s" in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()


def test_script_is_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    assert os.access(SCRIPT, os.X_OK)
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- further locks: a role's own packages on top of the runtime (Task 2.10) ------------
#
# -python-services also needs WeasyPrint's Pango and fonts (docs-portal), which no other
# role carries. They come from a second lock, build/wolfi-weasyprint.lock, given after the
# runtime's: each lock keeps its own cutoff, and the installed set must be the union.

EXTRA = ("cutoff=2026-11-01\n"
         "pango=1.58.2-r1 cooled built=2026-08-29\n"
         "harfbuzz=15.0.0-r3 cooled built=2026-10-30\n")
EXTRA_SET = ["pango-1.58.2-r1", "harfbuzz-15.0.0-r3"]
EXTRA_INDEX = INDEX + [("pango", "1.58.2-r1", stamp("2026-08-29")),
                       ("harfbuzz", "15.0.0-r3", stamp("2026-10-30", "08:00:00")),
                       ("harfbuzz", "15.0.0-r4", stamp("2026-11-03"))]
EXTRA_NOW = "2026-11-15T12:00:00"


def test_a_further_lock_adds_its_pins_and_the_set_is_the_union(fake):
    proc = fake.run(GOOD, GOOD_SET + EXTRA_SET, index=EXTRA_INDEX, now=EXTRA_NOW, extra=(EXTRA,))
    assert proc.returncode == 0, proc.stderr
    assert fake.add_args() == ["--cache-max-age", "525600", "busybox=1.38.0-r3",
                               "python-3.14=3.14.8_git20261021-r2", "py3-pip-wheel=26.2.2-r2",
                               "pango=1.58.2-r1", "harfbuzz=15.0.0-r3"]
    assert proc.stdout == ("install_wolfi_python: signed APKINDEX: 5 pins and 1 rebuild_of builds "
                           "listed with the recorded build dates (cutoff 2026-10-25, 2026-11-01)\n"
                           "install_wolfi_python: 5 packages installed as locked; Python 3.14.8\n")


@pytest.mark.parametrize("installed, needle", [
    (GOOD_SET, "locked but not installed: [harfbuzz-15.0.0-r3\npango-1.58.2-r1]"),
    (GOOD_SET + EXTRA_SET + ["cairo-1.18.6-r1"], "not in the lock: [cairo-1.18.6-r1]"),
])
def test_a_further_lock_must_be_installed_exactly(fake, installed, needle):
    proc = fake.run(GOOD, installed, index=EXTRA_INDEX, now=EXTRA_NOW, extra=(EXTRA,))
    assert proc.returncode == 1, proc.stderr
    assert needle in proc.stderr.replace("\n]", "]"), proc.stderr


@pytest.mark.parametrize("text, code, needle", [
    # Each lock has its own cutoff line, first.
    ("pango=1.58.2-r1 cooled built=2026-08-29\n", 2,
     "line 1: the lock must start with cutoff=YYYY-MM-DD"),
    ("cutoff=2026-11-01\n", 2, "extra-1.lock pins no package"),
    # Its cutoff binds its own pins, not the first lock's.
    ("cutoff=2026-11-01\nharfbuzz=15.0.0-r4 cooled built=2026-11-03\n", 2,
     "harfbuzz 15.0.0-r4 is marked cooled but was built 2026-11-03, after the cutoff 2026-11-01"),
    # And it must itself be 14 days before the build.
    ("cutoff=2026-11-02\npango=1.58.2-r1 cooled built=2026-08-29\n", 2,
     "the cutoff 2026-11-02 is less than 14 days before this build"),
    # A package pinned in two locks is refused, whichever version.
    ("cutoff=2026-11-01\nbusybox=1.38.0-r2 cooled built=2026-09-01\n", 2, "busybox is pinned twice"),
    # Python belongs to the runtime lock only.
    ("cutoff=2026-11-01\npython-3.14=3.14.8_git20261021-r2 cooled built=2026-10-23\n", 2,
     "python-3.14 is pinned twice"),
    # Its dates are checked against the signed index like the first lock's.
    ("cutoff=2026-11-01\npango=1.58.2-r1 cooled built=2026-08-30\n", 1,
     "pin pango=1.58.2-r1: the signed APKINDEX dates it 2026-08-29, the lock says 2026-08-30"),
])
def test_a_further_lock_follows_every_rule_on_its_own(fake, text, code, needle):
    proc = fake.run(GOOD, GOOD_SET + EXTRA_SET, index=EXTRA_INDEX, now=EXTRA_NOW, extra=(text,))
    assert proc.returncode == code, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()


def test_a_missing_further_lock_stops_the_build(fake, tmp_path):
    lock = tmp_path / "only.lock"
    lock.write_text(GOOD)
    proc = subprocess.run(["sh", str(SCRIPT), str(lock), str(tmp_path / "absent.lock")],
                          capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", "BP_APK": "/bin/false"})
    assert proc.returncode == 2
    assert f"lock {tmp_path}/absent.lock is missing or unreadable" in proc.stderr


# --- build/wolfi-node.lock: Node 26 on top of the Python runtime (Task 2.2) ----------
#
# The -node-services role image installs `install_wolfi_python.sh wolfi-python.lock
# wolfi-node.lock`: the stack's one Python (the gateway and the health checks are the
# Python image's own files, owner's answer 3 in plan Revision 8) and Node 26 for the
# services. The Node lock pins only what Node adds; a package is pinned in one lock only.

# The nodejs-26=26.15.1-r0 closure on the pinned base, minus what wolfi-python.lock
# already pins (read from `apk add` in throwaway containers on linux/amd64 and linux/arm64 on
# 2026-12-18, the build dates from the signed APKINDEX of apk.cgr.dev/chainguard, the same on
# aarch64 and x86_64). The same six packages as 26.13.1-r0's closure.
NODE_ADDS = {"c-ares", "icu79-data-full", "libicu79", "libnghttp2-14", "libuv", "nodejs-26"}
# The real lock's Node, as `node --version` prints it.
REAL_NODEVER = "v26.15.1"
# nodejs-26 26.15.1-r0's build time in the signed APKINDEX of apk.cgr.dev/chainguard, the
# same on aarch64 and x86_64 (fetched 2026-12-18): 2026-12-17T15:37:20Z.
NODEJS_26_15_1_R0_T = 1797521840
NODE_EXC_TAIL = (" exception built=2026-12-17 fixes=" + NODE_EXCEPTION_FIXES
                 + " ruling=" + NODE_EXCEPTION_RULING)


def node_rows() -> list[re.Match]:
    return lock_rows(NODE_LOCK.read_text())


def test_node_lock_rows_follow_the_cooldown_rules():
    text = NODE_LOCK.read_text()
    rows = node_rows()
    # Re-pinned 2026-12-18: the cutoff is 14 days before that date.
    assert lock_cutoff(text) == dt.date(2026, 12, 4)
    assert rule_problems(rows, lock_cutoff(text)) == []
    # Every Node package is cooled but nodejs-26, under the owner's exception of 2026-12-18.
    assert [m["name"] for m in rows if m["rule"] != "cooled"] == ["nodejs-26"]
    node = next(m for m in rows if m["name"] == "nodejs-26")
    assert (node["ver"], node["rule"], node["built"], node["fixes"], node["ruling"]) == (
        "26.15.1-r0", "exception", "2026-12-17", NODE_EXCEPTION_FIXES, NODE_EXCEPTION_RULING)


def test_node_lock_pins_node_26_on_top_of_the_python_runtime():
    pins = {m["name"]: m["ver"] for m in node_rows()}
    assert pins["nodejs-26"] == "26.15.1-r0"
    assert set(pins) == NODE_ADDS
    assert not [n for n in pins if n.startswith(("python", "py3"))], "Python belongs to its lock"
    assert not [n for n in pins if n in ("npm", "corepack", "yarn", "pnpm")
                or n.startswith(("npm-", "nodejs-26-npm"))], "a package manager in the runtime"
    # One base package set for the stack: nothing the Python runtime lock pins is pinned
    # again here (the installer refuses that too), so the shared libraries are one build.
    assert not set(pins) & {m["name"] for m in lock_rows()}


def real_node_index(node_t: int | None = None) -> list[tuple[str, str, int]]:
    rows = lock_rows() + node_rows()
    index = [(m["name"], m["ver"], node_t if node_t and m["name"] == "nodejs-26"
              else stamp(m["built"])) for m in rows]
    index += [(m["name"], m["rb_ver"], stamp(m["rb_built"])) for m in rows if m["rb_ver"]]
    return index


def real_node_run(fake, node_text: str, index, now: str) -> subprocess.CompletedProcess:
    rows = lock_rows() + node_rows()
    installed = [f"{m['name']}-{m['ver']}" for m in rows]
    pyver = "Python " + next(m["ver"] for m in rows if m["name"] == "python-3.14").split("_")[0]
    return fake.run(LOCK.read_text(), installed, pyver=pyver, index=index, extra=(node_text,),
                    now=now, nodever=REAL_NODEVER)


def test_real_node_lock_passes_the_installer_with_the_runtime_lock(fake):
    """Both real locks against an index that lists their pins at their recorded dates
    (the real signed index is checked by the -node-services build)."""
    rows = lock_rows() + node_rows()
    pyver = "Python " + next(m["ver"] for m in rows if m["name"] == "python-3.14").split("_")[0]
    # The build runs when both locks' cutoffs (the Node lock's 2026-12-04, the nodejs-26
    # re-pin; the runtime lock's 2026-11-23, the 2026-12-07 re-pin) are 14 days old.
    proc = real_node_run(fake, NODE_LOCK.read_text(), real_node_index(), now="2026-12-18T00:00:00")
    assert proc.returncode == 0, proc.stderr
    assert len(fake.add_args()) == len(rows) + 2
    assert "nodejs-26=26.15.1-r0" in fake.add_args()
    assert proc.stdout.endswith(f"install_wolfi_python: {len(rows)} packages installed as "
                                f"locked; {pyver}, node {REAL_NODEVER}\n"), proc.stdout


def test_real_node_lock_builds_from_2026_12_18_under_the_exception(fake):
    """Since the 2026-12-18 re-pin the Node lock's cutoff, 2026-12-04, binds a build: refused
    until 2026-12-18T00:00:00Z. nodejs-26 26.15.1-r0 is then 8 hours old, and the owner's
    exception lets it skip the 14-day cooldown; its build date is still checked against the
    signed index."""
    assert NODEJS_26_15_1_R0_T == stamp("2026-12-17", "15:37:20")
    index = real_node_index(NODEJS_26_15_1_R0_T)
    proc = real_node_run(fake, NODE_LOCK.read_text(), index, now="2026-12-17T23:59:59")
    assert proc.returncode == 2, proc.stderr
    assert ("the cutoff 2026-12-04 is less than 14 days before this build: the lock is not "
            "cooled yet") in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()
    proc = real_node_run(fake, NODE_LOCK.read_text(), index, now="2026-12-18T00:00:00")
    assert proc.returncode == 0, proc.stderr
    (fake.state / "add-args").unlink()
    # A wrong build date for the excepted pin is still refused by the signed index.
    text = NODE_LOCK.read_text().replace("nodejs-26=26.15.1-r0 exception built=2026-12-17",
                                         "nodejs-26=26.15.1-r0 exception built=2026-12-16")
    proc = real_node_run(fake, text, index, now="2026-12-18T00:00:00")
    assert proc.returncode == 1, proc.stderr
    assert ("pin nodejs-26=26.15.1-r0: the signed APKINDEX dates it 2026-12-17, the lock says "
            "2026-12-16") in proc.stderr, proc.stderr
    assert not fake.apk_ran_add()


# --- the owner's exception of 2026-12-18: nodejs-26 26.15.1-r0, and nothing else -------------

NODE_EXC_HEAD = "cutoff=2026-12-04\n"
NODE_EXC_NOW = "2026-12-18T00:00:00"
NODE_NO_RULING = ("an exception pin needs the owner's ruling, ruling=2026-12-07 or "
                  "ruling=2026-12-18, got ")
NODE_NO_FIXES = "an exception pin needs fixes=<CVE,...> before its ruling, got "


def node_exc_run(fake, line: str) -> subprocess.CompletedProcess:
    return fake.run(GOOD, GOOD_SET + ["nodejs-26-26.15.1-r0"],
                    index=INDEX + [("nodejs-26", "26.15.1-r0", NODEJS_26_15_1_R0_T),
                                   ("nodejs-26", "26.15.0-r1", stamp("2026-12-14", "23:08:47")),
                                   ("libicu79", "79.1-r3", stamp("2026-12-08", "17:57:27"))],
                    extra=(NODE_EXC_HEAD + line + "\n",), now=NODE_EXC_NOW, nodever=REAL_NODEVER)


def test_the_owners_node_exception_admits_nodejs_26_15_1_r0(fake):
    proc = node_exc_run(fake, "nodejs-26=26.15.1-r0" + NODE_EXC_TAIL)
    assert proc.returncode == 0, proc.stderr
    assert fake.add_args()[-1] == "nodejs-26=26.15.1-r0"
    assert proc.stdout.endswith("4 packages installed as locked; Python 3.14.8, node v26.15.1\n")


@pytest.mark.parametrize("line, needle", [
    # Without its ruling, or without its fixes (both are required).
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=" + NODE_EXCEPTION_FIXES,
     NODE_NO_RULING + "'nothing'"),
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17 ruling=2026-12-18",
     NODE_NO_FIXES + "'ruling=2026-12-18'"),
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17",
     NODE_NO_FIXES + "'nothing'"),
    # Another ruling, or the right date in another spelling.
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=" + NODE_EXCEPTION_FIXES
     + " ruling=2026-12-17", NODE_NO_RULING + "'ruling=2026-12-17'"),
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=" + NODE_EXCEPTION_FIXES
     + " ruling=owner-2026-12-18", NODE_NO_RULING + "'ruling=owner-2026-12-18'"),
    # The OpenSSL ruling does not cover Node.
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=CVE-2026-107494,CVE-2026-124709 "
     "ruling=2026-12-07", EXC_NOT_ADMITTED + "nodejs-26"),
    # Other fixes than the ruling's five, in part or in another order.
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=CVE-2026-143945 ruling=2026-12-18",
     "the 2026-12-18 exception needs fixes=" + NODE_EXCEPTION_FIXES + ", got 'fixes=CVE-2026-143945'"),
    ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=CVE-2026-143948,CVE-2026-143945,"
     "CVE-2026-143943,CVE-2026-143942,CVE-2026-143941 ruling=2026-12-18",
     "the 2026-12-18 exception needs fixes=" + NODE_EXCEPTION_FIXES),
    # Another Node build: 26.15.0-r1 (no fix for CVE-2026-143945) or a later rebuild.
    ("nodejs-26=26.15.0-r1 exception built=2026-12-14 fixes=" + NODE_EXCEPTION_FIXES
     + " ruling=2026-12-18",
     "the 2026-12-18 exception admits nodejs-26 only at 26.15.1-r0, not 26.15.0-r1"),
    ("nodejs-26=26.15.1-r1 exception built=2026-12-19 fixes=" + NODE_EXCEPTION_FIXES
     + " ruling=2026-12-18",
     "the 2026-12-18 exception admits nodejs-26 only at 26.15.1-r0, not 26.15.1-r1"),
    # Another package riding on the Node ruling: a young dependency is not admitted.
    ("libicu79=79.1-r3 exception built=2026-12-08 fixes=" + NODE_EXCEPTION_FIXES
     + " ruling=2026-12-18", "the 2026-12-18 exception admits only nodejs-26, not libicu79"),
    # The young pin without an exception: as cooled, or as a security rebuild (it is a new
    # upstream release).
    ("nodejs-26=26.15.1-r0 cooled built=2026-12-17",
     "nodejs-26 26.15.1-r0 is marked cooled but was built 2026-12-17, after the cutoff 2026-12-04"),
    ("nodejs-26=26.15.1-r0 security built=2026-12-17 fixes=" + NODE_EXCEPTION_FIXES
     + " rebuild_of=26.13.1-r0@2026-11-11",
     "nodejs-26 26.15.1-r0 is upstream 26.15.1, but the cooled build it names is upstream "
     "26.13.1: a new upstream release is not a same-version security rebuild"),
])
def test_the_node_exception_refuses_anything_wider(fake, line, needle):
    proc = node_exc_run(fake, line)
    assert proc.returncode == 2, proc.stderr
    assert needle in proc.stderr, proc.stderr
    assert not fake.apk_ran_add(), "apk ran on a refused lock"


def test_a_young_node_pin_without_an_exception_is_refused_at_build_time(fake):
    """Pinned as cooled under a cutoff that would admit it (2026-12-17), the 26.15.1-r0 build
    is refused: the cutoff is not 14 days old, and nor is the build."""
    line = "nodejs-26=26.15.1-r0 cooled built=2026-12-17"
    proc = fake.run(GOOD, GOOD_SET + ["nodejs-26-26.15.1-r0"],
                    index=INDEX + [("nodejs-26", "26.15.1-r0", NODEJS_26_15_1_R0_T)],
                    extra=("cutoff=2026-12-17\n" + line + "\n",), now=NODE_EXC_NOW,
                    nodever=REAL_NODEVER)
    assert proc.returncode == 2, proc.stderr
    assert "the cutoff 2026-12-17 is less than 14 days before this build" in proc.stderr
    assert not fake.apk_ran_add()


def test_rule_check_admits_the_node_exception_and_nothing_wider():
    cutoff = dt.date(2026, 12, 4)
    assert rule_problems(lock_rows("nodejs-26=26.15.1-r0" + NODE_EXC_TAIL), cutoff) == []
    for line, want in (
            ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=" + NODE_EXCEPTION_FIXES,
             ["nodejs-26: an exception pin must name one of the owner's rulings "
              "(ruling=2026-12-07, ruling=2026-12-18)"]),
            ("nodejs-26=26.15.1-r0 exception built=2026-12-17 ruling=2026-12-18",
             ["nodejs-26: an exception pin must name the CVEs it fixes"]),
            ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=CVE-2026-143945 "
             "ruling=2026-12-18",
             ["nodejs-26: the 2026-12-18 exception fixes " + NODE_EXCEPTION_FIXES
              + ", not CVE-2026-143945"]),
            ("nodejs-26=26.15.0-r1 exception built=2026-12-14 fixes=" + NODE_EXCEPTION_FIXES
             + " ruling=2026-12-18",
             ["nodejs-26: the 2026-12-18 exception admits 26.15.1-r0 only, not 26.15.0-r1"]),
            ("libicu79=79.1-r3 exception built=2026-12-08 fixes=" + NODE_EXCEPTION_FIXES
             + " ruling=2026-12-18",
             ["libicu79: the 2026-12-18 exception does not admit it",
              "libicu79: the 2026-12-18 exception admits 26.15.1-r0 only, not 79.1-r3"]),
            ("nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=CVE-2026-107494,"
             "CVE-2026-124709 ruling=2026-12-07",
             ["nodejs-26: the 2026-12-07 exception does not admit it",
              "nodejs-26: the 2026-12-07 exception admits 4.0.4-r0 only, not 26.15.1-r0"]),
            ("nodejs-26=26.15.1-r0 cooled built=2026-12-17",
             ["nodejs-26 is marked cooled but was built 2026-12-17"])):
        assert rule_problems(lock_rows(line), cutoff) == want, line


NODE = "cutoff=2026-10-25\nnodejs-26=26.12.1-r2 cooled built=2026-10-21\n"
NODE_SET = GOOD_SET + ["nodejs-26-26.12.1-r2"]
NODE_INDEX = INDEX + [("nodejs-26", "26.12.1-r2", stamp("2026-10-21", "20:31:00"))]


def test_installer_checks_the_locked_node_version(fake):
    proc = fake.run(GOOD, NODE_SET, index=NODE_INDEX, extra=(NODE,))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith("4 packages installed as locked; Python 3.14.8, node v26.12.1\n"), \
        proc.stdout
    proc = fake.run(GOOD, NODE_SET, index=NODE_INDEX, extra=(NODE,), nodever="v26.11.0")
    assert proc.returncode == 1
    assert "node reports 'v26.11.0', lock pins 26.12.1" in proc.stderr, proc.stderr
    proc = fake.run(GOOD, NODE_SET, index=NODE_INDEX, extra=(NODE,), nodever=None)
    assert proc.returncode == 1
    assert "node does not run: node: not found" in proc.stderr, proc.stderr


def test_node_is_not_asked_when_no_lock_pins_it(fake):
    """A Python-only role prints exactly what it printed before, and never runs node."""
    proc = fake.run(GOOD, GOOD_SET, nodever=None)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == INDEX_OK + "install_wolfi_python: 3 packages installed as locked; Python 3.14.8\n"
    assert not fake.node_ran()


def test_the_python_runtime_is_still_checked_beside_node(fake):
    proc = fake.run(GOOD, NODE_SET, index=NODE_INDEX, extra=(NODE,), pyver="Python 3.14.7")
    assert proc.returncode == 1
    assert "python3 reports 'Python 3.14.7', lock pins 3.14.8" in proc.stderr, proc.stderr


# --- build/wolfi-npm.lock: npm for the -node-services BUILDER stage only (Task 2.6) ---------
#
# The builder stage installs `install_wolfi_python.sh wolfi-python.lock wolfi-node.lock
# wolfi-npm.lock` and runs `npm ci` there; the runtime stage installs the first two only, so no
# package manager ships (tests/unit/test_node_services_image.py pins the stages).

NPM_LOCK = REPO_ROOT / "build" / "wolfi-npm.lock"
# `apk add --simulate npm-12=12.2.1-r1` on the pinned base with both runtime locks installed
# adds exactly these (2026-11-17, linux/arm64; the same builds and dates in both indexes).
NPM_ADDS = {"node-gyp": "13.1.0-r1", "npm-12": "12.2.1-r1"}


def npm_rows() -> list[re.Match]:
    return lock_rows(NPM_LOCK.read_text())


def test_npm_lock_rows_follow_the_cooldown_rules():
    text = NPM_LOCK.read_text()
    rows = npm_rows()
    assert rule_problems(rows, lock_cutoff(text)) == []
    assert [m["name"] for m in rows if m["rule"] != "cooled"] == []


def test_npm_lock_pins_only_npm_and_what_it_adds():
    pins = {m["name"]: m["ver"] for m in npm_rows()}
    assert pins == NPM_ADDS
    # One base package set: nothing either runtime lock pins is pinned again here.
    assert not set(pins) & ({m["name"] for m in lock_rows()} | {m["name"] for m in node_rows()})


def test_real_npm_lock_passes_the_installer_with_both_runtime_locks(fake):
    rows = lock_rows() + node_rows() + npm_rows()
    index = [(m["name"], m["ver"], stamp(m["built"])) for m in rows]
    index += [(m["name"], m["rb_ver"], stamp(m["rb_built"])) for m in rows if m["rb_ver"]]
    installed = [f"{m['name']}-{m['ver']}" for m in rows]
    pyver = "Python " + next(m["ver"] for m in rows if m["name"] == "python-3.14").split("_")[0]
    proc = fake.run(LOCK.read_text(), installed, pyver=pyver, index=index,
                    extra=(NODE_LOCK.read_text(), NPM_LOCK.read_text()), now="2026-12-18T00:00:00",
                    nodever=REAL_NODEVER)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith(f"install_wolfi_python: {len(rows)} packages installed as "
                                f"locked; {pyver}, node {REAL_NODEVER}\n"), proc.stdout
