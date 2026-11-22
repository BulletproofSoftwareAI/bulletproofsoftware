"""Offline tests of plan Task 8.1: the data's version against the image's, the refusal of
newer data, and the migrations first start runs on older data.

bin/init runs on the host under /bin/sh and /bin/dash with a fake state directory, as in
tests/unit/test_init_scripts.py (whose Env and Stores this file reuses). Each test
migration appends a line to effects/<name> as its first action, so the effects record
which migrations really ran, independently of the runner's own log. The same runner runs
in the init image in tests/container/test_upgrade.py.
"""

from __future__ import annotations

import fcntl
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_init_scripts import (MARK, ROOTFS, RUNNER, SHELLS, TIME, Env, Stores,  # noqa: E402
                               write_step)

REPO_ROOT = Path(__file__).resolve().parents[2]
LIB = ROOTFS / "lib"
VERSION_TOOL = LIB / "bpversion"
MIGRATIONS = LIB / "migrations"
# No __pycache__ in the image's tree (tests/unit/backup_env.py does the same).
sys.dont_write_bytecode = True
sys.path.insert(0, str(LIB))

import backup_env  # noqa: E402
from bpbackup import archive, cli, layout, restore, table, upgrade  # noqa: E402

SHA = "ab" * 32
# The file volumes the record's fingerprint covers in the stack (review 2 of Task 8.1,
# finding 2): the shipped table's, as bin/init reads them through lib/bpversion.
SHIPPED_TABLE = ROOTFS / "etc" / "backup-table"
COVERED = upgrade.covered_volumes(table.load(str(SHIPPED_TABLE)))
# The fingerprint reads st_ctime alone (review round 1 of the follow-ups, finding 1): a
# time nobody can set, so a test's change "after the record" is a real change, made once
# the clock has moved past every time the record can carry.
_LATER_WAIT_NS = 5 * 10**9


def later(path: Path) -> None:
    """Change ``path`` (never a link's target) so that its change time is later than the
    clock at the call, and so later than every time recorded before it: its mode set to
    itself (a link: its owner set to itself) until the file system's clock has ticked. The
    wait is bounded; a file system whose clock does not move fails the test."""
    start = time.time_ns()
    while True:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            os.chown(path, info.st_uid, info.st_gid, follow_symlinks=False)
        else:
            os.chmod(path, stat.S_IMODE(info.st_mode))
        if os.lstat(path).st_ctime_ns > start:
            return
        assert time.time_ns() - start < _LATER_WAIT_NS, f"the change time of {path} stays"
        time.sleep(0.002)


@pytest.fixture(params=SHELLS)
def env(request, tmp_path) -> Env:
    """test_init_scripts.py's environment, under /bin/sh and /bin/dash."""
    return Env(tmp_path, request.param)
MIGRATION_LOG = re.compile(rf"^{TIME} ([a-z0-9][a-z0-9-]*|-) "
                           r"(start|done|failed [0-9]+|skipped|stale|unknown-marker|baseline"
                           r"|check-timeout [0-9]+|check-error|unrecognised-markers [0-9]+)$")


# --- the version compare -------------------------------------------------------------


@pytest.mark.parametrize("lower, higher", [
    ("1.2.3", "1.2.4"), ("1.2.9", "1.2.10"), ("1.9.0", "1.10.0"), ("0.9.9", "1.0.0"),
    ("9.0.0", "10.0.0"),
    # A pre-release sorts below its release, and below the next one.
    ("1.2.0-dev", "1.2.0"), ("1.2.0-rc.1", "1.2.0"), ("1.1.9", "1.2.0-dev"),
    # Pre-release identifiers: numeric below alphanumeric, numbers numerically, a shorter
    # list below a longer one that starts the same (semver.org, rule 11).
    ("1.0.0-alpha", "1.0.0-alpha.1"), ("1.0.0-alpha.1", "1.0.0-alpha.beta"),
    ("1.0.0-beta.2", "1.0.0-beta.11"), ("1.0.0-rc.1", "1.0.0-rc.1.1"),
    ("1.0.0-1", "1.0.0-alpha"), ("1.0.0-0", "1.0.0-0a"), ("1.0.0-9", "1.0.0-10"),
    # The container tests' "previous" build (tests/container/test_upgrade.py) is older
    # than the development version dev.env sets.
    ("0.0.0-0.prev", "0.0.0-dev"),
])
def test_versions_compare_by_semantic_version_precedence(lower, higher):
    assert layout.version_key(lower) < layout.version_key(higher)
    assert upgrade.relation(higher, lower) == "older"
    assert upgrade.relation(lower, higher) == "newer"
    assert upgrade.relation(lower, lower) == "same"
    assert upgrade.relation(lower, None) == "none"


def test_the_container_tests_previous_version_is_older_than_dev_env():
    dev = re.search(r"^BP_VERSION=(\S+)$", (REPO_ROOT / "dev.env").read_text(), re.M).group(1)
    assert upgrade.relation(dev, "0.0.0-0.prev") == "older"


@pytest.mark.parametrize("text", ["", "1.2", "1.2.3.4", "v1.2.3", "01.2.3", "1.02.3",
                                  "1.2.3-", "1.2.3-a..b", "1.2.3+build", " 1.2.3",
                                  "1.2.3 ", "1.2.3\n\n", "1.2.3\r\n", "１.2.3", "1.2.3\x1b[2J",
                                  # A numeric pre-release identifier has no leading zero
                                  # (review 1, finding 7): "1.0.0-01" would equal "1.0.0-1".
                                  "1.0.0-01", "1.0.0-rc.01", "1.0.0-00"])
def test_a_version_that_cannot_be_parsed_is_refused(tmp_path, text):
    (tmp_path / "version").write_bytes(text.encode())
    with pytest.raises(layout.Refused):
        upgrade.data_version(str(tmp_path))
    with pytest.raises(ValueError):
        layout.version_key(text)


BUILD_VERSION = re.compile(r'"\$\{BP_VERSION:-\}" \| grep -Eqx \\\n\s*\'([^\']+)\'')
VERSION_SAMPLES = ("1.0.0", "0.0.0-dev", "0.0.0-0.prev", "1.0.0-1", "1.0.0-0a", "1.0.0-x-y",
                   "1.0.0-alpha.0", "1.0.0-01", "1.0.0-rc.01", "01.0.0", "1.0", "1.0.0-",
                   "1.0.0-a..b", "1.0.0+b")


@pytest.mark.parametrize("role", ["init", "python-services", "node-services", "workspace",
                                  "front"])
def test_every_image_build_takes_exactly_the_versions_bp_takes(role):
    """The build's check of BP_VERSION (each own Dockerfile) and layout.VERSION agree, so no
    image carries a version that bp and first start refuse."""
    text = (REPO_ROOT / "images" / role / "Dockerfile").read_text()
    found = BUILD_VERSION.findall(text)
    assert len(found) == 1, role
    for sample in VERSION_SAMPLES:
        proc = subprocess.run(["grep", "-Eqx", found[0]], input=sample + "\n", text=True,
                              timeout=30)
        assert (proc.returncode == 0) == bool(layout.VERSION.fullmatch(sample)), (role, sample)


@pytest.mark.parametrize("how", ["link", "folder", "fifo", "too-long"])
def test_a_version_file_that_is_not_a_short_regular_file_is_refused(tmp_path, how):
    path = tmp_path / "version"
    if how == "link":
        (tmp_path / "elsewhere").write_text("1.0.0\n")
        path.symlink_to(tmp_path / "elsewhere")
    elif how == "folder":
        path.mkdir()
    elif how == "fifo":
        os.mkfifo(path)
    else:
        path.write_text("1" * 300)
    with pytest.raises(layout.Refused):
        upgrade.data_version(str(tmp_path))


def test_the_data_version_is_none_when_no_file_is_recorded(tmp_path):
    assert upgrade.data_version(str(tmp_path)) is None
    (tmp_path / "version").write_text("1.4.0\n")
    assert upgrade.data_version(str(tmp_path)) == "1.4.0"


def test_the_pre_upgrade_record_is_written_atomically_and_read_strictly(tmp_path):
    assert upgrade.evidence(str(tmp_path), "1.3.0") is None
    assert upgrade.backup_status(str(tmp_path), "1.3.0") == ("none", None)
    upgrade.write_evidence(str(tmp_path), "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA)
    record = tmp_path / "pre-upgrade" / "1.3.0"
    # An empty state volume, and no volumes named (review 2, finding 2): "state=0 volumes=-".
    assert record.read_text() == f"pre-upgrade-1.3.0.tar.zst {SHA} state=0 volumes=-\n"
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert stat.S_IMODE(record.parent.stat().st_mode) == 0o700
    assert not [p for p in record.parent.iterdir() if p.name.startswith(".")]
    assert upgrade.evidence(str(tmp_path), "1.3.0") == ("pre-upgrade-1.3.0.tar.zst", SHA,
                                                        "state=0 volumes=-")
    assert upgrade.evidence(str(tmp_path), "1.2.0") is None
    good = "state=1 volumes=2"
    for bad in ("bp-1.3.0-x.tar.zst " + SHA + " " + good, "pre-upgrade-1.3.0.tar.zst short",
                "pre-upgrade-../x.tar.zst " + SHA + " " + good,
                f"pre-upgrade-1.3.0.tar.zst {SHA}", f"pre-upgrade-1.3.0.tar.zst {SHA} log=1:2",
                f"pre-upgrade-1.3.0.tar.zst {SHA} state=x volumes=-",
                f"pre-upgrade-1.3.0.tar.zst {SHA} state=1 volumes=",
                f"pre-upgrade-1.3.0.tar.zst {SHA} volumes=1 state=2", ""):
        record.write_text(bad + "\n")
        with pytest.raises(layout.Refused):
            upgrade.evidence(str(tmp_path), "1.3.0")
    with pytest.raises(layout.Refused):
        upgrade.write_evidence(str(tmp_path), "1.3.0", "bp-1.3.0.tar.zst", SHA)
    with pytest.raises(layout.Refused):
        upgrade.evidence(str(tmp_path), "../x")


def fingerprinted_site(tmp_path: Path) -> tuple[Path, list[str], Path]:
    """A state volume with a version and first start's log, and two file volumes: one with
    a database at its root, one with a file two folders down."""
    state = tmp_path / "state"
    (state / "firststart").mkdir(parents=True)
    (state / "version").write_text("1.3.0\n")
    log = state / "firststart" / "log"
    log.write_text("2026-11-01T00:00:00Z bp-health-role skipped\n")
    events, home = tmp_path / "events-data", tmp_path / "home-data"
    (home / "deep" / "er").mkdir(parents=True)
    events.mkdir()
    (events / "dlq.sqlite").write_text("x")
    (home / "deep" / "er" / "admin.json").write_text("{}")
    return state, [str(events), str(home)], log


def record_now(state: Path, volumes: list[str] | None) -> None:
    upgrade.write_evidence(str(state), "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA,
                           upgrade.fingerprint(str(state), volumes))


def test_the_record_goes_stale_on_any_change_of_the_data_after_it(tmp_path):
    """Review 2 of Task 8.1, finding 2: the record carries the newest change time of the
    state volume and of the file volumes; an entry newer than it, in either, makes it stale;
    the record taken last is current. First start's view (the state volume alone) sees only
    the first part."""
    state, volumes, log = fingerprinted_site(tmp_path)
    record_now(state, volumes)
    line = (state / "pre-upgrade" / "1.3.0").read_text()
    assert re.fullmatch(rf"pre-upgrade-1\.3\.0\.tar\.zst {SHA} state=[1-9][0-9]* "
                        r"volumes=[1-9][0-9]*\n", line), line

    def status(view=volumes):
        return upgrade.backup_status(str(state), "1.3.0", volumes=view)[0]

    assert (status(), status(None)) == ("current", "current")
    events, home = (Path(v) for v in volumes)
    # Each change after the record, then the record taken again, which is current.
    changes = [
        ("first start appends to its log", lambda: later(log), "stale"),
        ("a marker is touched", lambda: (state / "firststart" / "x.done").touch()
         or later(state / "firststart" / "x.done"), "stale"),
        ("a migration's folder appears", lambda: (state / "migrations").mkdir()
         or later(state / "migrations"), "stale"),
        ("a database's journal at a volume's root", lambda: (events / "dlq.sqlite-journal")
         .write_text("j") or later(events / "dlq.sqlite-journal"), "current"),
        ("an entry made or removed in a volume's root", lambda: later(events), "current"),
        ("a file deep in a volume", lambda: later(home / "deep" / "er" / "admin.json"),
         "current"),
    ]
    for what, change, first_start_sees in changes:
        change()
        assert status() == "stale", what
        assert status(None) == first_start_sees, what
        record_now(state, volumes)
        assert (status(), status(None)) == ("current", "current"), what
    # The record itself and its folder are not the data.
    later(state / "pre-upgrade" / "1.3.0")
    later(state / "pre-upgrade")
    assert status() == "current"
    # A record of the state volume alone ("volumes=-") is compared on that part only.
    record_now(state, None)
    later(events)
    assert (status(), status(None)) == ("current", "current")
    later(log)
    assert status() == "stale"


def test_the_fingerprint_follows_no_link_and_lists_only_what_it_can(tmp_path):
    """Links are read with lstat, never followed; a folder of a file volume that this user
    cannot list counts with its own times only (in the stack that is every volume below its
    root); in the state volume it is refused; a walk past the limit is refused."""
    state, volumes, _log = fingerprinted_site(tmp_path)
    outside = tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    (outside / "new").write_text("n")
    # Review round 1 of the follow-ups, finding 6: links to a folder, in a volume, deep in
    # one, and in the state volume. A walk that followed one would see what changes below.
    os.symlink(outside, Path(volumes[0]) / "link")
    os.symlink(outside, Path(volumes[1]) / "deep" / "link")
    os.symlink(outside, state / "firststart" / "link")
    os.symlink(outside, state / "link")
    volumes_then, state_then = upgrade.volumes_newest(volumes), upgrade.state_newest(str(state))
    later(outside / "new")
    later(outside / "inner")
    later(outside)
    assert upgrade.volumes_newest(volumes) == volumes_then
    assert upgrade.state_newest(str(state)) == state_then
    with pytest.raises(layout.Refused, match="the volume .* is not mounted"):
        upgrade.volumes_newest([str(tmp_path / "absent")])
    with pytest.raises(layout.Refused, match="is not a directory"):
        upgrade.volumes_newest([str(Path(volumes[0]) / "link")])
    with pytest.raises(layout.Refused, match="the state volume .* is not a directory"):
        upgrade.state_newest(str(state / "link"))
    if os.geteuid() != 0:
        # Write and search, no read: the walk cannot list it, a test can still reach into it.
        closed = Path(volumes[1]) / "deep"
        before = upgrade.volumes_newest(volumes)
        later(closed / "er" / "admin.json")
        assert upgrade.volumes_newest(volumes) > before
        os.chmod(closed, 0o300)
        try:
            record_now(state, volumes)
            # Below a folder it cannot list it sees nothing, so the record stays current.
            later(closed / "er" / "admin.json")
            assert upgrade.backup_status(str(state), "1.3.0", volumes=volumes)[0] == "current"
            os.chmod(state / "firststart", 0)
            with pytest.raises(layout.Refused, match="cannot be (listed|read)"):
                upgrade.state_newest(str(state))
        finally:
            os.chmod(closed, 0o755)
            os.chmod(state / "firststart", 0o755)
    for limit, refused in ((3, True), (100, False)):
        old = upgrade.WALK_LIMIT
        upgrade.WALK_LIMIT = limit
        try:
            if refused:
                with pytest.raises(layout.Refused, match="more than 3 entries"):
                    upgrade.volumes_newest(volumes)
            else:
                upgrade.volumes_newest(volumes)
        finally:
            upgrade.WALK_LIMIT = old


YEAR_2100_NS = 4_102_444_800 * 10**9


def test_a_time_set_by_the_owner_hides_no_change(tmp_path):
    """Review round 1 of the follow-ups, finding 1: an entry's st_mtime is whatever its
    owner sets (a restore sets the archive's), so the fingerprint reads st_ctime alone. An
    entry stamped in 2100 neither moves the record to 2100 nor hides a change after it."""
    state, volumes, log = fingerprinted_site(tmp_path)
    events = Path(volumes[0])
    for entry in (events / "dlq.sqlite", log):
        os.utime(entry, ns=(YEAR_2100_NS, YEAR_2100_NS), follow_symlinks=False)
    record_now(state, volumes)
    print_ = upgrade.evidence(str(state), "1.3.0").fingerprint
    state_part, volumes_part = (int(p.split("=")[1]) for p in print_.split(" "))
    assert 0 < state_part < YEAR_2100_NS and 0 < volumes_part < YEAR_2100_NS, print_
    assert upgrade.backup_status(str(state), "1.3.0", volumes=volumes)[0] == "current"
    # A change in the root of a volume, after the record: stale.
    (events / "dlq.sqlite-journal").write_text("j")
    later(events / "dlq.sqlite-journal")
    assert upgrade.backup_status(str(state), "1.3.0", volumes=volumes)[0] == "stale"
    record_now(state, volumes)
    later(log)
    assert upgrade.backup_status(str(state), "1.3.0")[0] == "stale"


@pytest.mark.parametrize("where", ["volume", "state"])
def test_a_folder_swapped_for_a_link_during_the_walk_is_refused(tmp_path, monkeypatch, where):
    """Review round 1 of the follow-ups, finding 6: the walk opens each folder through its
    parent's descriptor with O_NOFOLLOW and O_DIRECTORY, so a folder that becomes a link
    between the listing of its parent and its own opening is refused by the kernel, never
    followed to where the link points."""
    state, volumes, _log = fingerprinted_site(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    if where == "volume":
        root, folder = Path(volumes[1]), Path(volumes[1]) / "deep"
    else:
        root, folder = state, state / "migrations"
        folder.mkdir()
    scan, calls = upgrade._scan, []

    def swap_after_the_root(fd, path, *rest):
        found = scan(fd, path, *rest)
        if not calls:
            folder.rename(tmp_path / "real")
            os.symlink(outside, folder)
        calls.append(path)
        return found

    monkeypatch.setattr(upgrade, "_scan", swap_after_the_root)
    with pytest.raises(layout.Refused, match=rf"{folder.name} changed while it was read"):
        if where == "volume":
            upgrade.volumes_newest([str(root)])
        else:
            upgrade.state_newest(str(state))
    # The link was never listed: the walk stopped at it.
    assert calls[0] == str(root) and str(folder) not in calls


FAR_LATER = "state=99999999999999999999 volumes=-"


def test_a_fingerprint_later_than_the_clock_is_refused(tmp_path):
    """Review round 1 of the follow-ups, finding 5: no change time is later than now, and
    a fingerprint later than now would hide every change before that time; refused when the
    record is written and when it is read."""
    state, volumes, _log = fingerprinted_site(tmp_path)
    for print_ in (FAR_LATER, f"state=1 volumes={time.time_ns() + 3600 * 10**9}"):
        with pytest.raises(layout.Refused, match="later than the clock"):
            upgrade.write_evidence(str(state), "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA,
                                   print_)
        assert not (state / "pre-upgrade" / "1.3.0").exists()
    record_now(state, volumes)
    record = state / "pre-upgrade" / "1.3.0"
    record.write_text(f"pre-upgrade-1.3.0.tar.zst {SHA} {FAR_LATER}\n")
    for view in (None, volumes):
        with pytest.raises(layout.Refused, match="later than the clock"):
            upgrade.backup_status(str(state), "1.3.0", volumes=view)
    with pytest.raises(layout.Refused, match="later than the clock"):
        upgrade.changed_since(FAR_LATER, str(state))
    # bin/init's view through the version tool: one line, exit 7, no answer.
    proc = tool("evidence", str(state), "1.3.0")
    assert proc.returncode == 7 and proc.stdout == "", proc
    assert proc.stderr.count("\n") == 1 and "later than the clock" in proc.stderr
    # A fingerprint of now is not refused.
    assert not upgrade.changed_since(upgrade.fingerprint(str(state), volumes), str(state),
                                     volumes)


def test_rebind_binds_the_record_to_the_state_volume_again(tmp_path):
    """Review 1, finding 2 and review 2, finding 2: first start of the new release, when it
    stops before the upgrade is complete, binds the record to the state volume as it is now,
    with "volumes=-" (init's steps and the services that wait for init have run on the data
    by then): the same backup counts on the next run."""
    state, volumes, log = fingerprinted_site(tmp_path)
    record_now(state, volumes)
    later(log)
    later(Path(volumes[0]))
    assert upgrade.backup_status(str(state), "1.3.0", volumes=volumes)[0] == "stale"
    found = upgrade.rebind(str(state), "1.3.0")
    assert found.archive == "pre-upgrade-1.3.0.tar.zst" and found.sha256 == SHA
    assert found.fingerprint.endswith(" volumes=-")
    assert upgrade.evidence(str(state), "1.3.0").fingerprint == found.fingerprint
    assert upgrade.backup_status(str(state), "1.3.0", volumes=volumes)[0] == "current"
    later(log)
    assert upgrade.backup_status(str(state), "1.3.0", volumes=volumes)[0] == "stale"
    with pytest.raises(layout.Refused):
        upgrade.rebind(str(state), "1.2.0")
    log.unlink()
    log.mkdir()
    with pytest.raises(layout.Refused, match="not a regular file"):
        upgrade.fingerprint(str(state))


@pytest.mark.parametrize("what", ["version", "record", "restored", "folder", "state",
                                  "firststart", "log"])
def test_a_file_that_decides_what_runs_is_refused_unless_it_is_this_user_s_alone(tmp_path,
                                                                                 what):
    """Review 1, finding 4: the version file, the record of the backup and of a restore,
    and the record's folder, each refused when another user owns it or it is writable by
    the group or others. Review 2, finding 4: so are the state volume's root, first start's
    folder and its log, which the fingerprint reads."""
    state = str(tmp_path)
    if what in ("state", "firststart", "log"):
        (tmp_path / "firststart").mkdir()
        (tmp_path / "firststart" / "log").write_text("a line\n")
        path = {"state": tmp_path, "firststart": tmp_path / "firststart",
                "log": tmp_path / "firststart" / "log"}[what]

        def read(uid=None):
            return upgrade.fingerprint(state, uid=uid)
    elif what == "version":
        path = tmp_path / "version"
        path.write_text("1.3.0\n")

        def read(uid=None):
            return upgrade.data_version(state, uid)
    elif what == "restored":
        upgrade.write_restored(state, "1.3.0", SHA, "loading")
        path = tmp_path / "restored"

        def read(uid=None):
            return upgrade.restored(state, uid)
    else:
        upgrade.write_evidence(state, "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA)
        path = tmp_path / "pre-upgrade"
        if what == "record":
            path = path / "1.3.0"

        def read(uid=None):
            return upgrade.evidence(state, "1.3.0", uid)
    assert read() is not None
    with pytest.raises(layout.Refused, match="is owned by user"):
        read(os.geteuid() + 1)
    mode = stat.S_IMODE(path.stat().st_mode)
    for bit in (0o020, 0o002):
        os.chmod(path, mode | bit)
        with pytest.raises(layout.Refused, match="can be written by others than its owner"):
            read()
    os.chmod(path, mode)
    assert read() is not None


def test_a_record_that_cannot_be_read_is_refused_with_one_line(tmp_path):
    """Review 1, finding 4: an OSError other than "absent" (here the state path is a file:
    NotADirectoryError) is refused with a message, never a traceback that bin/init would
    read as "no backup"."""
    not_a_folder = tmp_path / "state"
    not_a_folder.write_text("")
    with pytest.raises(layout.Refused, match="cannot be read"):
        upgrade.evidence(str(not_a_folder), "1.3.0")
    (tmp_path / "pre-upgrade").write_text("")
    with pytest.raises(layout.Refused, match="is not a directory"):
        upgrade.evidence(str(tmp_path), "1.3.0")
    proc = tool("evidence", str(not_a_folder), "1.3.0")
    assert proc.returncode == 7 and proc.stdout == "", proc
    assert proc.stderr.count("\n") == 1 and proc.stderr.startswith("init: ")
    assert "Traceback" not in proc.stderr


def test_the_record_of_a_restore_of_older_data_gives_the_data_s_version(tmp_path):
    """Review 1, finding 3 ("Go back"): with no version file, /state/restored gives the
    data's version; this image sees "restoring", then "restored"; the release the data is of
    sees a restore of its own ("none"); an older one sees newer data."""
    state = str(tmp_path)
    assert upgrade.standing("1.4.0", state) == ("none", None)
    upgrade.write_restored(state, "1.3.0", SHA, "loading")
    assert (tmp_path / "restored").read_text() == f"1.3.0 {SHA} loading\n"
    assert stat.S_IMODE((tmp_path / "restored").stat().st_mode) == 0o600
    assert upgrade.standing("1.4.0", state) == ("restoring", "1.3.0")
    upgrade.write_restored(state, "1.3.0", SHA, "loaded")
    assert upgrade.standing("1.4.0", state) == ("restored", "1.3.0")
    assert upgrade.standing("1.3.0", state) == ("none", None)
    assert upgrade.standing("1.2.0", state) == ("newer", "1.3.0")
    # A version file wins: the record is history once a release recorded its version.
    (tmp_path / "version").write_text("1.3.0\n")
    assert upgrade.standing("1.4.0", state) == ("older", "1.3.0")
    (tmp_path / "version").unlink()
    for bad in ("1.3.0 short loading", f"1.3 {SHA} loading", f"1.3.0 {SHA} done", ""):
        (tmp_path / "restored").write_text(bad + "\n")
        with pytest.raises(layout.Refused):
            upgrade.standing("1.4.0", state)
    with pytest.raises(layout.Refused):
        upgrade.write_restored(state, "1.3.0", SHA, "done")


def tool(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(VERSION_TOOL), *args], capture_output=True,
                          text=True, timeout=60)


def test_the_version_tool_answers_bin_init(tmp_path):
    image = tmp_path / "image-version"
    image.write_text("1.4.0\n")
    state = tmp_path / "state"
    state.mkdir()
    assert tool("relation", str(image), str(state)).stdout == "none 1.4.0 -\n"
    for data, rel in (("1.4.0", "same"), ("1.3.9", "older"), ("1.4.0-dev", "older"),
                      ("1.4.1", "newer")):
        (state / "version").write_text(data + "\n")
        proc = tool("relation", str(image), str(state))
        assert (proc.returncode, proc.stdout) == (0, f"{rel} 1.4.0 {data}\n"), proc.stderr
    (state / "version").write_text("next\n")
    proc = tool("relation", str(image), str(state))
    assert proc.returncode == 7 and proc.stdout == ""
    assert proc.stderr.count("\n") == 1 and proc.stderr.startswith("init: the data's version file")
    assert "next" not in proc.stderr
    image.write_text("latest\n")
    (state / "version").write_text("1.4.0\n")
    assert tool("relation", str(image), str(state)).returncode == 7
    assert tool("evidence", str(state), "1.3.0").stdout == "none\n"
    upgrade.write_evidence(str(state), "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA)
    assert tool("evidence", str(state), "1.3.0").stdout == \
        f"current pre-upgrade-1.3.0.tar.zst {SHA}\n"
    (state / "firststart").mkdir()
    (state / "firststart" / "log").write_text("a start of the old release\n")
    later(state / "firststart" / "log")
    assert tool("evidence", str(state), "1.3.0").stdout == \
        f"stale pre-upgrade-1.3.0.tar.zst {SHA}\n"
    assert tool("rebind", str(state), "1.3.0").returncode == 0
    assert tool("evidence", str(state), "1.3.0").stdout.startswith("current ")
    assert tool("rebind", str(state), "1.2.0").returncode == 7
    # With the file volumes (bin/init's view, review 2 of Task 8.1, finding 2): the shipped
    # table's, below the folder given.
    volumes = tmp_path / "volumes"
    for name in COVERED:
        (volumes / name).mkdir(parents=True)
    upgrade.write_evidence(str(state), "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA,
                           upgrade.fingerprint(str(state), [str(volumes / n) for n in COVERED]))
    assert tool("evidence", str(state), "1.3.0", str(volumes)).stdout.startswith("current ")
    later(volumes / "bphome-data")
    assert tool("evidence", str(state), "1.3.0", str(volumes)).stdout == \
        f"stale pre-upgrade-1.3.0.tar.zst {SHA}\n"
    assert tool("evidence", str(state), "1.3.0").stdout.startswith("current ")
    (volumes / "work").rmdir()
    proc = tool("evidence", str(state), "1.3.0", str(volumes))
    assert proc.returncode == 7 and proc.stdout == "", proc
    assert proc.stderr.count("\n") == 1 and "work is not mounted" in proc.stderr
    (volumes / "work").mkdir()
    image.write_text("1.4.0\n")
    (state / "version").unlink()
    upgrade.write_restored(str(state), "1.3.0", SHA, "loading")
    assert tool("relation", str(image), str(state)).stdout == "restoring 1.4.0 1.3.0\n"
    upgrade.write_restored(str(state), "1.3.0", SHA, "loaded")
    assert tool("relation", str(image), str(state)).stdout == "restored 1.4.0 1.3.0\n"
    assert tool("relation").returncode == 2 and tool("nothing", "a", "b").returncode == 2
    assert tool("evidence", "a", "b", "c", "d").returncode == 2


def test_the_version_tool_reads_the_image_s_backup_table():
    """bpversion finds the table beside itself, ../etc/backup-table: in the image that is
    /opt/bp/etc/backup-table, the table bp reads (bpbackup/table.py, TABLE)."""
    text = VERSION_TOOL.read_text()
    assert 'TABLE = os.path.normpath(os.path.join(HERE, "..", "etc", "backup-table"))' in text
    assert os.path.normpath("/opt/bp/lib/../etc/backup-table") == table.TABLE
    assert SHIPPED_TABLE.is_file() and VERSION_TOOL.parent.parent / "etc" == SHIPPED_TABLE.parent


# --- init: newer data is refused before anything is touched --------------------------


@pytest.fixture
def every_start(env: Env):
    """The default mode with three steps that each record that they ran, and a state
    directory, as init mounts the state volume (read-only)."""
    steps = env.tmp / "firststart"
    steps.mkdir()
    witness = env.tmp / "ran"
    for name in ("00-volume-check.sh", "10-secrets.sh", "20-more.sh"):
        write_step(steps, name, f'echo {name} >> "{witness}"\necho x > "{env.root}/{name}"\n')
    state = env.tmp / "state-volume"
    state.mkdir()
    # The file volumes, read-only in init (review 2 of Task 8.1, finding 2).
    volumes = env.tmp / "volumes"
    for name in COVERED:
        (volumes / name).mkdir(parents=True)
    env.extra.update(BP_FIRSTSTART_DIR=str(steps), BP_STATE_DIR=str(state),
                     BP_VOLUMES_DIR=str(volumes))
    return env, state, witness


def snapshot(root: Path) -> dict[str, tuple[int, bytes | None]]:
    out = {}
    for folder, dirs, names in os.walk(root):
        for name in dirs + names:
            path = Path(folder, name)
            info = path.lstat()
            out[str(path.relative_to(root))] = (
                info.st_mode, path.read_bytes() if stat.S_ISREG(info.st_mode) else None)
    return out


def test_init_refuses_newer_data_before_any_step(every_start):
    env, state, witness = every_start
    (state / "version").write_text("1.5.0\n")
    before = snapshot(env.tmp)
    proc = env.run(RUNNER)
    assert proc.returncode == 7, proc.stderr
    lines = proc.stderr.splitlines()
    assert lines == [
        "init: the data of this install was written by version 1.5.0, which is newer than "
        "this image (1.4.0); nothing was changed and nothing else starts. Start it with "
        "version 1.5.0 or later, or restore into fresh volumes a backup that version 1.4.0 "
        "wrote (docs/backup.md, \"Upgrades\")"]
    assert not witness.exists(), "a step ran on newer data"
    assert snapshot(env.tmp) == before, "init changed something on newer data"


STEPS = ["00-volume-check.sh", "10-secrets.sh", "20-more.sh"]


@pytest.mark.parametrize("mode", [[], ["early"]])
@pytest.mark.parametrize("data", ["1.4.0", None])
def test_init_and_pre_init_run_their_steps_on_new_data_or_data_of_this_version(every_start,
                                                                               data, mode):
    env, state, witness = every_start
    if data is not None:
        (state / "version").write_text(data + "\n")
    proc = env.run(RUNNER, *mode)
    assert proc.returncode == 0, proc.stderr
    assert witness.read_text().split() == STEPS
    # Neither writes the state volume.
    assert sorted(p.name for p in state.iterdir()) == ([] if data is None else ["version"])


def backed_up(state: Path, old: str, volumes: Path | None = None) -> None:
    """The record bp upgrade begin and backup leave: with ``volumes``, bin/init's view."""
    view = None if volumes is None else [str(volumes / name) for name in COVERED]
    upgrade.write_evidence(str(state), old, f"pre-upgrade-{old}.tar.zst", SHA,
                           upgrade.fingerprint(str(state), view))


@pytest.mark.parametrize("data", ["1.3.0", "1.4.0-dev"])
def test_init_runs_no_step_on_older_data_until_its_backup_is_recorded(every_start, data):
    """Review 1, finding 1: init refuses older data before any step (exit 8) without a
    current record of its backup; pre-init runs no step on it and exits 0, so the stores
    start for that backup. With the record, init runs every step and pre-init still none."""
    env, state, witness = every_start
    (state / "version").write_text(data + "\n")
    before = snapshot(env.tmp)
    proc = env.run(RUNNER)
    assert proc.returncode == 8, proc.stderr
    assert proc.stderr.splitlines() == [
        f"init: the data of this install is version {data} and this image is 1.4.0: it needs "
        "an upgrade, and no backup of it was made for one; nothing was changed. Upgrade "
        "with: docker compose --env-file images.lock --profile upgrade up -d (it backs the "
        "data up into the backups volume first; docs/backup.md, \"Upgrades\"). If that was "
        "the command, its backup failed: docker compose --env-file images.lock --profile "
        "upgrade logs pre-upgrade"]
    early = env.run(RUNNER, "early")
    assert early.returncode == 0, early.stderr
    assert early.stderr.splitlines() == [
        f"init: the data of this install is version {data} and this image is 1.4.0: no step "
        "runs before the data is backed up; init runs them after the backup, or refuses"]
    assert not witness.exists(), "a step ran on older data before its backup"
    assert snapshot(env.tmp) == before, "init or pre-init changed something on older data"
    # A record for another version does not count; a current one for this data does.
    backed_up(state, "1.2.0", env.tmp / "volumes")
    assert env.run(RUNNER).returncode == 8 and not witness.exists()
    backed_up(state, data, env.tmp / "volumes")
    proc = env.run(RUNNER)
    assert proc.returncode == 0, proc.stderr
    assert witness.read_text().split() == STEPS
    assert env.run(RUNNER, "early").returncode == 0
    assert witness.read_text().split() == STEPS, "pre-init ran a step on older data"


@pytest.mark.parametrize("change", ["log", "volume", "deep"])
def test_init_refuses_older_data_whose_backup_is_stale(every_start, change):
    """Review 1, finding 2: one more start of the old release after the backup (its first
    start appended to the log) makes the record stale: init refuses, exit 8, and says the
    upgrade command takes a new backup. Review 2, finding 2: so does any change of a file
    volume that init can see (here a volume's root, and a file below it)."""
    env, state, witness = every_start
    (state / "version").write_text("1.3.0\n")
    (state / "firststart").mkdir()
    log = state / "firststart" / "log"
    log.write_text("2026-11-01T00:00:00Z bp-health-role skipped\n")
    deep = env.tmp / "volumes" / "work" / "project"
    deep.mkdir()
    (deep / "notes.txt").write_text("n")
    backed_up(state, "1.3.0", env.tmp / "volumes")
    assert env.run(RUNNER).returncode == 0, "the record taken last is not current"
    witness.unlink()
    if change == "log":
        with log.open("a") as f:
            f.write("2026-11-02T00:00:00Z bp-health-role skipped\n")
        later(log)
    elif change == "volume":
        later(env.tmp / "volumes" / "event-router-data")
    else:
        later(deep / "notes.txt")
    proc = env.run(RUNNER)
    assert proc.returncode == 8, proc.stderr
    assert proc.stderr.splitlines() == [
        "init: the data of this install is version 1.3.0 and this image is 1.4.0: it needs "
        "an upgrade, and its backup pre-upgrade-1.3.0.tar.zst no longer matches it (a start "
        "since then changed the data); nothing was changed. Stop the stack, keeping its "
        "volumes: docker compose --env-file images.lock down; then upgrade with: docker "
        "compose --env-file images.lock --profile upgrade up -d (it takes a new backup first, "
        "while nothing writes the data; docs/backup.md, \"Upgrades\")"]
    assert not witness.exists()


@pytest.mark.parametrize("mode", [[], ["early"]])
def test_init_on_a_restore_of_older_data(every_start, mode):
    """Review 1, finding 3 ("Go back"), and review 2, finding 1: while that restore loads
    its stores, pre-init runs its steps (phase two of the restore waits for it) and init
    refuses before any step (exit 8) with the command that finishes the restore, so that no
    service that waits for init starts on that data; once it is loaded, init refuses (exit
    8) and pre-init runs no step."""
    env, state, witness = every_start
    upgrade.write_restored(str(state), "1.3.0", SHA, "loading")
    before = snapshot(env.tmp)
    proc = env.run(RUNNER, *mode)
    if mode:
        assert proc.returncode == 0, proc.stderr
        assert witness.read_text().split() == STEPS
        witness.unlink()
    else:
        assert proc.returncode == 8, proc.stderr
        assert proc.stderr.splitlines() == [
            "init: the data of this install is a restore of the data of version 1.3.0 "
            "(docs/backup.md, \"Go back\") whose stores are not loaded yet, and this image is "
            "1.4.0; nothing was changed and nothing else starts. Finish the restore with: "
            "docker compose --env-file images.lock --profile tools run --rm restore-stores"]
        assert not witness.exists(), "init ran a step on a restore that is loading"
        assert snapshot(env.tmp) == before
    upgrade.write_restored(str(state), "1.3.0", SHA, "loaded")
    proc = env.run(RUNNER, *mode)
    assert not witness.exists()
    if mode:
        assert proc.returncode == 0, proc.stderr
        assert proc.stderr.splitlines() == [
            "init: the data of this install is a restore of the data of version 1.3.0 and "
            "this image is 1.4.0: no step runs; init refuses it"]
    else:
        assert proc.returncode == 8, proc.stderr
        assert proc.stderr.splitlines() == [
            "init: the data of this install is a restore of the data of version 1.3.0 "
            "(docs/backup.md, \"Go back\") and this image is 1.4.0; nothing was changed and "
            "nothing else starts. Start version 1.3.0 on it (its compose.yaml and "
            "images.lock); upgrade from there later"]


@pytest.mark.parametrize("content", ["latest\n", "1.4\n", "1.4.0\n1.5.0\n", "\x1b]0;x\x07\n"])
def test_init_refuses_a_version_it_cannot_read(every_start, content):
    env, state, witness = every_start
    (state / "version").write_text(content)
    proc = env.run(RUNNER)
    assert proc.returncode == 7, proc.stderr
    assert len(proc.stderr.splitlines()) == 1 and "\x1b" not in proc.stderr
    assert "does not hold a version" in proc.stderr or "not one line" in proc.stderr
    assert not witness.exists()


def test_init_refuses_when_the_image_version_cannot_be_read(every_start):
    env, _state, witness = every_start
    env.version.write_text("")
    proc = env.run(RUNNER)
    assert proc.returncode == 7 and "does not hold a version" in proc.stderr
    env.extra["BP_VERSION_TOOL"] = str(env.tmp / "no-tool")
    env.version.write_text("1.4.0\n")
    proc = env.run(RUNNER)
    assert proc.returncode == 7 and "cannot compare" in proc.stderr
    assert not witness.exists()


# --- init stores: migrations ---------------------------------------------------------


class Upgrade(Stores):
    """Stores with a migrations folder, its marker directory, and the pre-upgrade record."""

    def __init__(self, env: Env):
        super().__init__(env)
        self.migrations = env.tmp / "migrations"
        self.migrations.mkdir()
        self.mig_marks = self.state / "migrations"
        # The folder of the open restore's id that restore-store-steps mounts (review
        # rounds 1 and 2 of the follow-ups): absent, no restore open; never the host's.
        self.restore_id = env.tmp / "restore-id"
        env.extra.update(BP_MIGRATIONS_DIR=str(self.migrations),
                         BP_RESTORE_ID_DIR=str(self.restore_id))

    def migration(self, file: str, body: str = "", check: str | None = None) -> None:
        name = file[3:-3]
        write_step(self.migrations, file,
                   f'echo run >> "{self.effects}/{name}"\n# component: memory\n{body}')
        if check is not None:
            write_step(self.migrations, file[:-3] + ".check", check)

    def data(self, version: str | None) -> None:
        path = self.state / "version"
        if version is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(version + "\n")

    def version(self) -> str | None:
        path = self.state / "version"
        return path.read_text() if path.exists() else None

    def backed_up(self, old: str) -> None:
        upgrade.write_evidence(str(self.state), old, f"pre-upgrade-{old}.tar.zst", SHA)

    def mig_marker(self, name: str) -> Path:
        return self.mig_marks / f"{name}.done"

    def mig_events(self) -> list[tuple[str, str]]:
        log = self.mig_marks / "log"
        if not log.exists():
            return []
        out = []
        for line in log.read_text().splitlines():
            m = MIGRATION_LOG.match(line)
            assert m, f"malformed migration log line {line!r}"
            out.append((m.group(1), m.group(2)))
        return out


@pytest.fixture
def up(env) -> Upgrade:
    return Upgrade(env)


def dot_names(state: Path) -> list[str]:
    """The dot-names in the state volume: only the store modes' lock (review round 1 of the
    follow-ups, finding 4), an empty regular file 0600, no half-written record."""
    names = sorted(p.name for p in state.iterdir() if p.name.startswith("."))
    if ".lock" in names:
        info = os.lstat(state / ".lock")
        assert stat.S_ISREG(info.st_mode) and info.st_size == 0
        assert stat.S_IMODE(info.st_mode) == 0o600
    return names


def test_a_new_install_marks_every_migration_done_without_running_it(up):
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    up.migration("20-memory-two.sh")
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert (up.runs("store"), up.runs("memory-one"), up.runs("memory-two")) == (1, 0, 0)
    assert up.version() == "1.4.0\n"
    assert proc.stderr.splitlines()[-1] == (
        "init: version 1.4.0 recorded (a new install or a restore: 2 migrations marked done "
        "without running)")
    assert up.mig_events() == [("memory-one", "baseline"), ("memory-two", "baseline")]
    for name in ("memory-one", "memory-two"):
        assert MARK.match(up.mig_marker(name).read_text())
        assert stat.S_IMODE(up.mig_marker(name).stat().st_mode) == 0o600
    assert stat.S_IMODE(up.mig_marks.stat().st_mode) == 0o700
    assert stat.S_IMODE((up.state / "version").stat().st_mode) == 0o600
    assert dot_names(up.state) == [".lock"]
    # Same version from now on: nothing more happens to the migrations.
    again = up.run()
    assert again.returncode == 0, again.stderr
    assert (up.runs("memory-one"), up.runs("memory-two")) == (0, 0)
    assert up.mig_events() == [("memory-one", "baseline"), ("memory-two", "baseline")]
    assert again.stderr.splitlines()[-1].startswith("init: first start of the stores complete")


def test_data_of_this_version_runs_the_store_steps_and_no_migration(up):
    up.data("1.4.0")
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert (up.runs("store"), up.runs("memory-one")) == (1, 0)
    assert not up.mig_marks.exists()
    assert up.version() == "1.4.0\n"


def test_older_data_without_its_backup_is_refused_with_nothing_changed(up):
    up.data("1.3.0")
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    before = snapshot(up.env.tmp)
    proc = up.run()
    assert proc.returncode == 8, proc.stderr
    assert proc.stderr.splitlines() == [
        "init: the data of this install is version 1.3.0 and this image is 1.4.0: it needs an "
        "upgrade, and no backup of it was made for one; nothing was changed. Upgrade with: "
        "docker compose --env-file images.lock --profile upgrade up -d (it backs the data up "
        "into the backups volume first; docs/backup.md, \"Upgrades\"). If that was the "
        "command, its backup failed: docker compose --env-file images.lock --profile upgrade "
        "logs pre-upgrade"]
    assert snapshot(up.env.tmp) == before
    # A backup recorded for another version does not count.
    up.backed_up("1.2.0")
    assert up.run().returncode == 8


def test_newer_data_is_refused_by_first_start_too(up):
    up.data("2.0.0")
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    before = snapshot(up.env.tmp)
    proc = up.run()
    assert proc.returncode == 7, proc.stderr
    assert "written by version 2.0.0, which is newer than this image (1.4.0)" in proc.stderr
    assert snapshot(up.env.tmp) == before


def test_first_start_refuses_older_data_whose_backup_is_stale(up):
    """Review 1, finding 2: a start of the old release after the backup (its first start
    appended to the log) makes the record stale: first start refuses too, exit 8, with
    nothing changed."""
    up.data("1.3.0")
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    up.marks.mkdir()
    up.log.write_text("2026-11-01T00:00:00Z store skipped\n")
    up.backed_up("1.3.0")
    with up.log.open("a") as f:
        f.write("2026-11-02T00:00:00Z store skipped\n")
    later(up.log)
    before = snapshot(up.env.tmp)
    proc = up.run()
    assert proc.returncode == 8, proc.stderr
    assert "its backup pre-upgrade-1.3.0.tar.zst no longer matches it" in proc.stderr
    assert snapshot(up.env.tmp) == before
    assert (up.runs("store"), up.runs("memory-one")) == (0, 0)


def test_first_start_on_a_restore_of_older_data_records_nothing_of_its_own(up):
    """Review 1, finding 3 ("Go back"): while that restore loads the stores, first start
    runs the store steps and neither marks a migration nor records a version, so that the
    release the data is of starts on it as on a restore of its own. Once it is loaded, first
    start refuses; the release the data is of records its version and drops the record."""
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    upgrade.write_restored(str(up.state), "1.3.0", SHA, "loading")
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr.splitlines()[-1] == (
        "init: the restored data is of version 1.3.0: no migration was marked and no version "
        "recorded, so that version 1.3.0 starts on it as on a restore of its own")
    assert (up.runs("store"), up.runs("memory-one")) == (1, 0)
    assert up.version() is None and not up.mig_marks.exists()
    upgrade.write_restored(str(up.state), "1.3.0", SHA, "loaded")
    before = snapshot(up.env.tmp)
    proc = up.run()
    assert proc.returncode == 8 and "a restore of the data of version 1.3.0" in proc.stderr
    assert snapshot(up.env.tmp) == before
    # Release 1.3.0 (this runner with that image version) on the same state volume.
    up.env.version.write_text("1.3.0\n")
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert up.version() == "1.3.0\n" and not (up.state / "restored").exists()
    assert up.mig_events() == [("memory-one", "baseline")]


def test_the_restore_s_store_steps_take_only_what_a_restore_leaves(up):
    """Review 2 of Task 8.1, finding 1: `init stores-for-restore` (restore-store-steps, which
    the restore's second phase waits for instead of firststart, after pre-init) runs the
    store steps as `init stores` does on a restore that is loading (no migration marked, no
    version), on new data (baseline, version) and on data of its version (a rerun); older
    data, even backed up, is refused before anything is changed (exit 8): it is upgraded
    through init's gate, never here; a finished restore is refused as by first start."""
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")

    def run():
        return up.env.run(RUNNER, "stores-for-restore")

    upgrade.write_restored(str(up.state), "1.3.0", SHA, "loading")
    proc = run()
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr.splitlines()[-1] == (
        "init: the restored data is of version 1.3.0: no migration was marked and no version "
        "recorded, so that version 1.3.0 starts on it as on a restore of its own")
    assert (up.runs("store"), up.runs("memory-one")) == (1, 0)
    assert up.version() is None and not up.mig_marks.exists()
    upgrade.write_restored(str(up.state), "1.3.0", SHA, "loaded")
    before = snapshot(up.env.tmp)
    proc = run()
    assert proc.returncode == 8 and "a restore of the data of version 1.3.0" in proc.stderr
    assert snapshot(up.env.tmp) == before
    (up.state / "restored").unlink()
    proc = run()
    assert proc.returncode == 0, proc.stderr
    assert up.version() == "1.4.0\n" and up.mig_events() == [("memory-one", "baseline")]
    assert run().returncode == 0 and up.runs("memory-one") == 0
    up.data("1.3.0")
    up.backed_up("1.3.0")
    before = snapshot(up.env.tmp)
    proc = run()
    assert proc.returncode == 8, proc.stderr
    assert proc.stderr.splitlines() == [
        "init: the data of this install is version 1.3.0 and this image is 1.4.0: the first "
        "start of a restore does not upgrade data; nothing was changed. Upgrade with: docker "
        "compose --env-file images.lock --profile upgrade up -d (docs/backup.md, "
        "\"Upgrades\")"]
    assert snapshot(up.env.tmp) == before
    assert up.runs("memory-one") == 0
    assert up.env.run(RUNNER, "stores", "extra").returncode == 2


def test_older_data_runs_the_store_steps_then_every_migration_in_order(up):
    up.data("1.3.0")
    up.backed_up("1.3.0")
    order = up.env.tmp / "order"
    up.step("10-store.sh", f'echo store >> "{order}"')
    up.migration("10-bulletproofsoftware-a.sh", f'echo a >> "{order}"')
    up.migration("20-memory-b.sh", f'echo b >> "{order}"')
    write_step(up.migrations, "README", f'echo never >> "{order}"')
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert order.read_text().split() == ["store", "a", "b"]
    assert up.version() == "1.4.0\n"
    lines = proc.stderr.splitlines()
    assert ("init: upgrading the data from version 1.3.0 to 1.4.0; its backup is "
            "pre-upgrade-1.3.0.tar.zst in the backups volume") in lines
    assert lines[-2:] == ["init: migrations complete (2 migrations: 2 run, 0 skipped)",
                          "init: version 1.4.0 recorded (upgraded from 1.3.0)"]
    assert up.mig_events() == [("bulletproofsoftware-a", "start"),
                               ("bulletproofsoftware-a", "done"),
                               ("memory-b", "start"), ("memory-b", "done")]
    assert stat.S_IMODE(up.mig_marker("memory-b").stat().st_mode) == 0o600
    # The store steps keep their own log and readable markers.
    assert up.events() == [("store", "start"), ("store", "done")]
    assert stat.S_IMODE(up.marker("store").stat().st_mode) == 0o644


def test_a_failed_migration_stops_keeps_the_old_version_and_a_rerun_resumes(up):
    up.data("1.3.0")
    up.backed_up("1.3.0")
    flag = up.env.tmp / "fail"
    flag.write_text("")
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    up.migration("20-memory-two.sh", f'if [ -e "{flag}" ]; then exit 4; fi')
    up.migration("30-memory-three.sh")
    proc = up.run()
    assert proc.returncode == 4, proc.stderr
    assert proc.stderr.splitlines()[-1] == (
        "init: 20-memory-two.sh failed with exit code 4; first start stopped; the data stays "
        "at version 1.3.0 and its backup pre-upgrade-1.3.0.tar.zst is kept in the backups "
        "volume. Once the cause is fixed, stop the stack, keeping its volumes (docker compose "
        "--env-file images.lock down), and run docker compose --env-file images.lock "
        "--profile upgrade up -d again to resume, or go back to version 1.3.0 with that "
        "backup (docs/backup.md, \"Go back\")")
    assert up.version() == "1.3.0\n"
    # Its own log lines are no start of the old release: on its way out it bound the
    # record to the data again (review 1, finding 2), so the same command resumes.
    assert upgrade.backup_status(str(up.state), "1.3.0")[0] == "current"
    assert (up.runs("memory-one"), up.runs("memory-two"), up.runs("memory-three")) == (1, 1, 0)
    assert up.mig_marker("memory-one").exists() and not up.mig_marker("memory-two").exists()
    assert up.mig_events()[-1] == ("memory-two", "failed 4")
    assert dot_names(up.state) == [".lock"]
    # The same command again, once the cause is gone: the marked migration is skipped, the
    # failed one runs again in full, and only then is the version written.
    flag.unlink()
    again = up.run()
    assert again.returncode == 0, again.stderr
    assert (up.runs("memory-one"), up.runs("memory-two"), up.runs("memory-three")) == (1, 2, 1)
    assert "init: migrations complete (3 migrations: 2 run, 1 skipped)" in again.stderr
    assert up.version() == "1.4.0\n"


def test_a_killed_migration_has_no_marker_and_runs_again(up):
    up.data("1.3.0")
    up.backed_up("1.3.0")
    up.migration("10-memory-one.sh", "kill -KILL $PPID; sleep 5")
    proc = up.run_bounded()
    assert proc.returncode != 0
    assert not up.mig_marker("memory-one").exists() and up.version() == "1.3.0\n"
    up.migration("10-memory-one.sh")
    # A kill skips the trap that binds the record again, and the run's own writes to the
    # state volume (the migrations' folder and log) make it stale (review 2 of Task 8.1,
    # finding 2; docs/backup.md, "When a migration fails"): first start refuses, and the
    # upgrade command takes a second backup before the migration runs again. (The log is
    # stamped later, so that no clock tick of the file system can hide the run's writes.)
    later(up.mig_marks / "log")
    stale = up.run()
    assert stale.returncode == 8 and "no longer matches it" in stale.stderr, stale.stderr
    assert up.runs("memory-one") == 1
    up.backed_up("1.3.0")
    assert up.run().returncode == 0
    assert up.runs("memory-one") == 2 and up.version() == "1.4.0\n"


def lock_message(state: Path) -> str:
    return (f"init: another first start is running on this state volume (it holds "
            f"{state}/.lock); nothing was changed. Run this again once it has ended")


@pytest.mark.parametrize("mode", ["stores", "stores-for-restore"])
def test_one_runner_of_the_store_modes_at_a_time(up, mode):
    """Review round 1 of the follow-ups, finding 4: firststart and restore-store-steps each
    take an exclusive flock on <state>/.lock before anything changes; a second runner
    refuses with one line (exit 9) and changes nothing; the lock is the kernel's, so it is
    free again once the holder ends, however it ends."""
    up.step("10-store.sh")
    up.migration("10-memory-one.sh")
    lock = up.state / ".lock"
    lock.touch(mode=0o600)
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = snapshot(up.env.tmp)
        proc = up.env.run(RUNNER, mode)
        assert proc.returncode == 9, proc.stderr
        assert proc.stderr.splitlines() == [lock_message(up.state)]
        assert snapshot(up.env.tmp) == before
        assert (up.runs("store"), up.runs("memory-one")) == (0, 0)
    # Released: the same command runs.
    proc = up.env.run(RUNNER, mode)
    assert proc.returncode == 0, proc.stderr
    assert up.runs("store") == 1 and up.version() == "1.4.0\n"
    # A link where the lock goes is refused before it is opened.
    lock.unlink()
    os.symlink(up.env.tmp / "elsewhere", lock)
    proc = up.env.run(RUNNER, mode)
    assert proc.returncode == 5 and "is not a regular file" in proc.stderr, proc.stderr
    assert not (up.env.tmp / "elsewhere").exists() and up.runs("store") == 1


def test_a_killed_runner_leaves_no_lock_held(up):
    """Review round 1 of the follow-ups, finding 4: the runner is killed (SIGKILL, no trap
    runs) while its step still runs; the step does not hold the lock (it does not inherit
    the descriptor), so the lock is free at once and the next run takes it."""
    alive = up.env.tmp / "step-pid"
    # The step lets go of the test's pipes, so that the run ends when the runner dies.
    up.step("10-store.sh", f'exec >/dev/null 2>&1 </dev/null\necho $$ > "{alive}"\n'
                           'kill -KILL $PPID\nexec sleep 5')
    proc = up.run_bounded()
    assert proc.returncode == -9, (proc.returncode, proc.stderr)
    step = int(alive.read_text())
    try:
        os.kill(step, 0)  # the step outlives its runner ...
        with (up.state / ".lock").open("a") as probe:  # ... and holds no lock
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe, fcntl.LOCK_UN)
    finally:
        os.kill(step, 9)
    up.step("10-store.sh")
    again = up.run_bounded()
    assert again.returncode == 0, again.stderr


def test_a_marked_migration_with_a_failing_check_runs_again(up):
    up.data("1.3.0")
    up.migration("10-memory-one.sh", check="exit 1")
    up.mig_marks.mkdir()
    up.mig_marker("memory-one").write_text("2026-01-01T00:00:00Z\n")
    # The record is taken of the data as it is (a marker written after it is a change).
    up.backed_up("1.3.0")
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert up.runs("memory-one") == 1
    assert ("memory-one", "stale") in up.mig_events()


def test_a_marker_of_a_retired_migration_is_reported_and_kept(up):
    up.data("1.3.0")
    up.mig_marks.mkdir()
    up.mig_marker("retired").write_text("2026-01-01T00:00:00Z\n")
    up.backed_up("1.3.0")
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert "init: unknown marker retired.done (no such migration); kept" in proc.stderr
    assert up.mig_marker("retired").exists()


@pytest.mark.parametrize("file, message", [
    ("10-Bad.sh", "invalid migration name in 10-Bad.sh"),
    ("10--x.sh", "invalid migration name in 10--x.sh"),
])
def test_bad_migration_names_are_refused_before_anything_runs(up, file, message):
    up.data("1.3.0")
    up.backed_up("1.3.0")
    up.step("10-store.sh")
    write_step(up.migrations, file, "exit 0")
    proc = up.run()
    assert proc.returncode == 2 and message in proc.stderr, proc.stderr
    assert up.runs("store") == 0 and up.version() == "1.3.0\n"


def test_a_duplicate_migration_name_and_a_missing_folder_are_refused(up):
    up.migration("10-memory-one.sh")
    up.migration("20-memory-one.sh")
    proc = up.run()
    assert proc.returncode == 2 and "duplicate migration name memory-one" in proc.stderr
    up.env.extra["BP_MIGRATIONS_DIR"] = str(up.env.tmp / "absent")
    proc = up.run()
    assert proc.returncode == 2 and "migration directory" in proc.stderr
    assert up.version() is None


def test_a_renumbered_migration_keeps_its_marker(up):
    up.data("1.3.0")
    up.backed_up("1.3.0")
    up.migration("10-memory-one.sh")
    assert up.run().returncode == 0
    (up.migrations / "10-memory-one.sh").rename(up.migrations / "40-memory-one.sh")
    up.data("1.3.0")
    # Back to the old version by hand: a change of the data, so a backup of it again.
    up.backed_up("1.3.0")
    assert up.run().returncode == 0
    assert up.runs("memory-one") == 1


# --- the shipped set -------------------------------------------------------------------


OWN = "bulletproofsoftware"


def lock_order() -> list[str]:
    """The stack's own migrations first, then each component in components.lock's order."""
    data = tomllib.loads((REPO_ROOT / "components.lock").read_text())
    return [OWN, *data["components"]]


def order_violations(files: dict[str, str], order: list[str]) -> list[str]:
    """``files`` maps a migration's file name to its text. Each must name its component on
    exactly one line "# component: <name>", a name of ``order``, and the files, taken in
    the order first start runs them, must follow ``order``."""
    out = []
    last = -1
    for file in sorted(files):
        names = re.findall(r"^# component: (\S+)$", files[file], re.M)
        if len(names) != 1:
            out.append(f"{file}: names {len(names)} components (one line "
                       f"'# component: <name>' wanted)")
            continue
        if names[0] not in order:
            out.append(f"{file}: {names[0]} is not in components.lock")
            continue
        at = order.index(names[0])
        if at < last:
            out.append(f"{file}: {names[0]} comes after {order[last]} in lock order")
        last = max(last, at)
    return out


def test_order_rule_catches_each_way_to_break_it():
    order = lock_order()
    assert order[0] == OWN and len(order) == len(set(order)) > 1, order
    good = {"10-own.sh": f"# component: {OWN}\n", "20-a.sh": "# component: a2a-gateway\n",
            "30-m.sh": "# component: memory\n", "31-m.sh": "# component: memory\n"}
    assert order_violations(good, order) == []
    assert order_violations({}, order) == []
    bad = [({"10-m.sh": "# component: memory\n", "20-a.sh": "# component: a2a-gateway\n"},
            "comes after memory"),
           ({"10-x.sh": "# component: nothing-locked\n"}, "not in components.lock"),
           ({"10-x.sh": "echo no header\n"}, "names 0 components"),
           ({"10-x.sh": "# component: memory\n# component: memory\n"}, "names 2 components")]
    for files, message in bad:
        found = order_violations(files, order)
        assert found and message in found[0], (files, found)


def test_the_shipped_migrations_are_a_documented_empty_set_in_lock_order():
    shipped = {p.name: p.read_text() for p in MIGRATIONS.glob("[0-9][0-9]-*.sh")}
    assert order_violations(shipped, lock_order()) == []
    # Task 8.1 ships the mechanism and no migration; the folder's README says the rules.
    assert shipped == {}
    assert sorted(p.name for p in MIGRATIONS.iterdir()) == ["README"]
    readme = (MIGRATIONS / "README").read_text()
    for rule in ("NN-<name>.sh", "/state/migrations/<name>.done", "safe to run again",
                 "components.lock", "# component: <name>", "baseline"):
        assert rule in readme, rule


def test_the_version_tool_is_executable_python_on_the_image_interpreter():
    text = VERSION_TOOL.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n") and os.access(VERSION_TOOL, os.X_OK)


# --- bp upgrade: the Task 8.2 exporters, unattended, before first start ----------------


class Install:
    """A backup site (tests/unit/backup_env.py) with the state volume first start keeps.

    No writer has work in flight during an upgrade: the owner stops the stack first
    (docs/backup.md). So the seed's live events database is checkpointed once, here, its WAL
    emptied, and the connection stays open.
    - Left with frames in its WAL, the export's read-only reader writes its read mark into
      dlq.sqlite-shm through a shared mapping. On Linux that moves the file's ctime once
      the kernel has written the page back, and the fingerprint's volumes part (ctime)
      moves with it. One offline run on 2026-11-22 failed by 7.7 ms that way.
    - Closing the connection instead would make the reader create -wal and -shm again.
    - Checkpointing in pre_upgrade would change the data between two runs of the chain."""

    def __init__(self, root: Path, version: str = backup_env.VERSION):
        self.site = backup_env.Site(root, version=version)
        self.site.seed()
        self.state = self.site.state
        busy, frames, _moved = self.site.live.execute(
            "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        assert (busy, frames) == (0, 0), (busy, frames)

    def bp(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        ctx = self.site.ctx()
        ctx.stdout = ctx.stderr = out
        return cli.main(["bp", *args], ctx), out.getvalue()

    def data(self, version: str) -> None:
        (self.state / "version").write_text(version + "\n")

    def pre_upgrade(self) -> list[tuple[str, int, str]]:
        """The chain compose runs with the profile upgrade: pre-upgrade-begin, every
        pre-upgrade-<row> (the Postgres one as backup_env writes its part), pre-upgrade."""
        done = [("begin", *self.bp("upgrade", "begin"))]
        assert done[0][1] == 0, done
        skip = archive.skipped(str(self.site.backups))
        for row in self.site.rows:
            if row.saved and row.kind != "pg-dump":
                done.append((row.service, *self.bp("export", row.service)))
        if not skip:
            self.site.postgres_part()
        done.append(("backup", *self.bp("upgrade", "backup")))
        return done

    def close(self) -> None:
        if self.site.live is not None:
            self.site.live.close()


@pytest.fixture
def install(tmp_path):
    made = Install(tmp_path / "a")
    yield made
    made.close()


def test_older_data_is_backed_up_as_pre_upgrade_old_and_recorded_for_first_start(install):
    install.data("1.3.0")
    steps = install.pre_upgrade()
    assert all(code == 0 for _name, code, _out in steps), steps
    assert "bp upgrade: started pre-upgrade-1.3.0: the data of version 1.3.0, before the " \
           "upgrade to 1.4.0" in steps[0][2]
    out = steps[-1][2]
    assert "bp upgrade: wrote pre-upgrade-1.3.0.tar.zst (" in out
    sha = re.search(r"bp upgrade: sha256 ([0-9a-f]{64})\n", out).group(1)
    manifest, _members = backup_env.read_archive(install.site.backups / "pre-upgrade-1.3.0.tar.zst")
    # The manifest names the data's version and its writer, this image (review 1, finding 3).
    assert (manifest["name"], manifest["version"], manifest["written_by"]) == (
        "pre-upgrade-1.3.0", "1.3.0", "1.4.0")
    # The fingerprint bp upgrade begin took, of the state volume and the file volumes (the
    # test table's: events-data and home-data; review 2 of Task 8.1, finding 2).
    view = [str(install.site.volume(n)) for n in upgrade.covered_volumes(install.site.rows)]
    assert view and all(Path(v).is_dir() for v in view)
    assert upgrade.evidence(str(install.state), "1.3.0") == (
        "pre-upgrade-1.3.0.tar.zst", sha, upgrade.fingerprint(str(install.state), view))
    assert not (install.site.backups / layout.STAGING).exists()
    # The same command again (a migration failed, the owner reruns it): the backup of this
    # data before any migration is the one already made; nothing is saved again.
    again = install.pre_upgrade()
    assert all(code == 0 for _name, code, _out in again), again
    assert "nothing to back up before this start: the data of version 1.3.0 was backed up " \
           "for this upgrade already, as pre-upgrade-1.3.0.tar.zst, and has not changed " \
           "since" in again[0][2]
    assert "no archive was written" in again[-1][2]
    assert sorted(p.name for p in install.site.backups.iterdir()) == ["pre-upgrade-1.3.0.tar.zst"]


@pytest.mark.parametrize("data, why", [
    (None, "no version is recorded: a new install, or a restore"),
    ("1.4.0", "the data is at this image's version, 1.4.0")])
def test_nothing_is_backed_up_without_an_upgrade(install, data, why):
    if data is not None:
        install.data(data)
    steps = install.pre_upgrade()
    assert all(code == 0 for _name, code, _out in steps), steps
    assert f"bp upgrade: nothing to back up before this start: {why}" in steps[0][2]
    assert all("nothing to do" in out for name, _c, out in steps[1:-1]), steps
    assert list(install.site.backups.iterdir()) == []
    assert not (install.state / "pre-upgrade").exists()


def test_newer_data_is_not_backed_up_and_a_taken_name_is_never_overwritten(install):
    install.data("1.5.0")
    code, out = install.bp("upgrade", "begin")
    assert code == 3 and "newer than this image (1.4.0); nothing was backed up" in out
    assert list(install.site.backups.iterdir()) == []
    install.data("1.3.0")
    taken = install.site.backups / "pre-upgrade-1.3.0.tar.zst"
    taken.write_bytes(b"an archive of an earlier upgrade")
    steps = install.pre_upgrade()
    assert all(code == 0 for _name, code, _out in steps), steps
    stamped = f"pre-upgrade-1.3.0-{layout.utc_stamp(backup_env.NOW)}.tar.zst"
    assert upgrade.evidence(str(install.state), "1.3.0")[0] == stamped
    assert taken.read_bytes() == b"an archive of an earlier upgrade"


def test_the_pre_upgrade_assembler_only_finishes_a_pre_upgrade_run(install):
    install.data("1.3.0")
    code, out = install.site.bp("backup", "begin")
    assert code == 0, out
    code, out = install.bp("upgrade", "backup")
    assert code == 2 and "not one opened for an upgrade" in out
    assert not (install.state / "pre-upgrade").exists()


def start_of_the_old_release(state: Path) -> None:
    """What every start of the old release does to the state volume: its first start
    appends to first start's log (stamped later than anything before it, as a start after
    the backup is, whatever the file system's clock tick)."""
    log = state / "firststart" / "log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a") as f:
        f.write("2026-11-20T00:00:00Z bp-health-role skipped\n")
    later(log)


def test_a_start_after_the_backup_makes_the_upgrade_take_a_new_archive(install):
    """Review 1, finding 2: a record, then one more start of the old release (an upgrade
    that failed, then weeks on the old release), then the upgrade: a NEW archive of the
    data as it is now, recorded in place of the stale one, which is kept."""
    install.data("1.3.0")
    start_of_the_old_release(install.state)
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    first = upgrade.evidence(str(install.state), "1.3.0")
    assert first.archive == "pre-upgrade-1.3.0.tar.zst"
    start_of_the_old_release(install.state)
    assert upgrade.backup_status(str(install.state), "1.3.0")[0] == "stale"
    steps = install.pre_upgrade()
    assert all(code == 0 for _n, code, _o in steps), steps
    assert ("bp upgrade: the backup pre-upgrade-1.3.0.tar.zst no longer matches the data (a "
            "start since then changed it); it is kept, and a new one is made") in steps[0][2]
    stamped = f"pre-upgrade-1.3.0-{layout.utc_stamp(backup_env.NOW)}.tar.zst"
    second = upgrade.evidence(str(install.state), "1.3.0")
    assert second.archive == stamped, (first, second)
    assert upgrade.backup_status(str(install.state), "1.3.0")[0] == "current"
    assert sorted(p.name for p in install.site.backups.iterdir()) == sorted(
        ["pre-upgrade-1.3.0.tar.zst", stamped])


def test_the_assembler_checks_the_run_against_the_state_volume(install):
    """Review 1, finding 5: the run's record is in the backups volume, which every tool can
    write, so the version it names is checked against /state; and the data must not have
    changed between the begin and the end of the backup."""
    install.data("1.3.0")
    assert install.bp("upgrade", "begin")[0] == 0
    run_path = install.site.backups / layout.STAGING / "run"
    run = json.loads(run_path.read_text())
    run_path.write_text(json.dumps({**run, "version": "1.2.0"}))
    code, out = install.bp("upgrade", "backup")
    assert code == 3, out
    assert ("the open backup run names the data's version as 1.2.0, but the state volume "
            "does not hold older data of that version; nothing was recorded") in out
    assert not (install.state / "pre-upgrade").exists()
    run_path.write_text(json.dumps(run))
    start_of_the_old_release(install.state)
    code, out = install.bp("upgrade", "backup")
    assert code == 3 and "the data changed while it was backed up" in out, out
    assert not (install.state / "pre-upgrade").exists()
    assert not list(install.site.backups.glob("*.tar.zst"))


def test_a_change_of_a_file_volume_after_the_backup_makes_the_upgrade_take_a_new_archive(
        install):
    """Review 2 of Task 8.1, finding 2: the old release started a service alone after the
    backup (no first start, so the state volume is as it was) and it changed its volume:
    bp upgrade begin sees what init sees, and makes a new archive."""
    install.data("1.3.0")
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    view = [str(install.site.volume(n)) for n in upgrade.covered_volumes(install.site.rows)]
    assert upgrade.backup_status(str(install.state), "1.3.0", volumes=view)[0] == "current"
    later(install.site.volume("home-data") / "admin.json")
    assert upgrade.backup_status(str(install.state), "1.3.0")[0] == "current"
    assert upgrade.backup_status(str(install.state), "1.3.0", volumes=view)[0] == "stale"
    steps = install.pre_upgrade()
    assert all(code == 0 for _n, code, _o in steps), steps
    assert "no longer matches the data" in steps[0][2]
    stamped = f"pre-upgrade-1.3.0-{layout.utc_stamp(backup_env.NOW)}.tar.zst"
    assert upgrade.evidence(str(install.state), "1.3.0").archive == stamped
    assert upgrade.backup_status(str(install.state), "1.3.0", volumes=view)[0] == "current"


def test_a_restore_of_older_data_is_refused_by_the_upgrade_command(install):
    install.data("1.3.0")
    (install.state / "version").unlink()
    upgrade.write_restored(str(install.state), "1.3.0", SHA, "loaded")
    code, out = install.bp("upgrade", "begin")
    assert code == 3 and "start version 1.3.0 on it first, then upgrade" in out, out
    upgrade.write_restored(str(install.state), "1.3.0", SHA, "loading")
    code, out = install.bp("upgrade", "begin")
    assert code == 0 and "a restore of the data of version 1.3.0 is loading its stores" in out


def test_go_back_the_pre_upgrade_archive_is_restored_by_the_table_that_wrote_it(tmp_path,
                                                                             install):
    """Review 1, finding 3: the archive the upgrade profile writes holds the data of 1.3.0,
    saved by 1.4.0's exporters and table. 1.4.0's restore takes it (its own writer), puts the
    data back and records it in the state volume as 1.3.0's, restoring, then restored; no
    other version restores it; an archive 1.3.0 itself wrote is still refused by 1.4.0."""
    install.data("1.3.0")
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    name = "pre-upgrade-1.3.0.tar.zst"
    fresh = backup_env.Site(tmp_path / "fresh")
    install.site.copy_archive_to(fresh, name)
    fresh.restore(name)
    assert fresh.rows_of_events() == install.site.rows_of_events()
    assert backup_env.tree(fresh.volume("home-data")) == \
        backup_env.tree(install.site.volume("home-data"))
    found = upgrade.restored(str(fresh.state))
    assert (found.version, found.phase) == ("1.3.0", "loaded")
    assert upgrade.standing("1.4.0", str(fresh.state)) == ("restored", "1.3.0")
    assert upgrade.standing("1.3.0", str(fresh.state)) == ("none", None)
    out = fresh.log.getvalue()
    assert ("bp restore: accepted pre-upgrade-1.3.0.tar.zst: the data of version 1.3.0, "
            "written by version 1.4.0 before an upgrade at ") in out
    assert "bp restore: recorded in the state volume: the data of version 1.3.0, restored" in out
    assert ("the data of version 1.3.0, which this image (1.4.0) does not start. Put the "
            "compose.yaml and images.lock of version 1.3.0 in this folder, then: docker "
            "compose --env-file images.lock up -d") in out
    # No other table restores it: not 1.3.0's (whose data it holds), not 1.5.0's.
    for version in ("1.3.0", "1.5.0"):
        other = backup_env.Site(tmp_path / version, version=version)
        install.site.copy_archive_to(other, name)
        code, out = other.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
        assert code == 3, out
        assert ("the archive holds the data of version 1.3.0 and was written by version 1.4.0 "
                "before an upgrade; only version 1.4.0 restores it") in out
        assert not (other.backups / layout.RESTORE).exists()
    # Choice 5 otherwise: an archive 1.3.0 wrote of its own data is 1.3.0's to restore.
    old = backup_env.Site(tmp_path / "old", version="1.3.0")
    old.seed()
    own = old.backup()
    newer = backup_env.Site(tmp_path / "newer")
    old.copy_archive_to(newer, own)
    code, out = newer.bp("restore", "begin", env={"BP_RESTORE_FILE": own})
    assert code == 3, out
    assert ("the archive was written by version 1.3.0, which is older than this image "
            "(1.4.0); restore it with version 1.3.0, then upgrade") in out
    old.live.close()


def test_go_back_needs_a_fresh_state_volume(tmp_path, install):
    install.data("1.3.0")
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    name = "pre-upgrade-1.3.0.tar.zst"
    fresh = backup_env.Site(tmp_path / "fresh")
    install.site.copy_archive_to(fresh, name)
    (fresh.state / "version").write_text("1.4.0\n")
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 3 and "the state volume holds the version of other data" in out, out
    (fresh.state / "version").unlink()
    upgrade.write_restored(str(fresh.state), "1.3.0", "cd" * 32, "loaded")
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 3 and "records a restore of another archive" in out, out
    (fresh.state / "restored").unlink()
    # Review 2 of Task 8.1, finding 5: a fresh state volume holds nothing but the empty
    # folder firststart; a record of a backup, a marker or a log, anything else is refused.
    (fresh.state / "firststart").mkdir()
    for leftover, shown in ((("pre-upgrade", "1.3.0"), "pre-upgrade"),
                            (("firststart", "bp-health-role.done"), "firststart/ with 1 entries"),
                            (("firststart", "log"), "firststart/ with 1 entries"),
                            (("migrations",), "migrations"), (("\x1b[2J",), "\\x1b[2J")):
        path = fresh.state.joinpath(*leftover)
        if len(leftover) > 1:
            path.parent.mkdir(exist_ok=True)
        path.write_text("x")
        code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
        assert code == 3, (leftover, out)
        assert ("the state volume is not fresh: it holds 1 entries besides the empty folder "
                f"firststart ({shown}); restore only goes into fresh volumes, the state volume "
                "too; nothing was restored") in out, (leftover, out)
        assert "\x1b" not in out
        path.unlink()
        if leftover[0] != "firststart" and len(leftover) > 1:
            path.parent.rmdir()
    # Refused at restore-begin: no volume was written.
    assert not [p for t in ("home-data", "secrets") for p in fresh.volume(t).iterdir()]
    # The empty folder alone (the init image's) is fresh.
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 0, out


class Killed(BaseException):
    """The one-shot killed between two of its writes."""


def stores_loaded(tmp_path: Path, install: Install) -> backup_env.Site:
    """1.3.0's data, backed up before an upgrade and restored by 1.4.0 into fresh volumes up
    to the end of phase two (every store loaded, `bp restore stores` not yet run)."""
    install.data("1.3.0")
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    name = "pre-upgrade-1.3.0.tar.zst"
    fresh = backup_env.Site(tmp_path / "fresh")
    install.site.copy_archive_to(fresh, name)
    results = fresh.phase_one(name)
    assert all(code == 0 for code, _ in results.values()), results
    code, out = fresh.bp("restore")
    assert code == 0, out
    fresh.postgres_load()
    code, out = fresh.bp("import-store", "qdrant")
    assert code == 0, out
    return fresh


FINISHED_LINE = ("init: the restore of the data of version 1.3.0 has loaded its stores; no "
                 "step runs, and restore-stores finishes it")


def open_id(site: backup_env.Site) -> Path:
    """The folder of the open restore's id, as restore-store-steps mounts it."""
    return site.backups / layout.RESTORE / restore.OPEN_ID


def test_restore_begin_writes_the_open_restore_s_id_alone(tmp_path, install):
    """Review round 2 of the follow-ups, the High finding: restore-store-steps mounts one
    folder of the backups volume, .restore/restore_id, holding the archive's SHA-256 alone,
    0600 in a 0700 folder of this user's; every run of restore-begin writes it, a run that
    continues the restore too, so a phase one that completes has it."""
    install.data("1.3.0")
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    name = "pre-upgrade-1.3.0.tar.zst"
    fresh = backup_env.Site(tmp_path / "fresh")
    install.site.copy_archive_to(fresh, name)
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 0, out
    folder = open_id(fresh)
    sha = archive.read_verified(str(fresh.backups))["sha256"]
    assert sorted(p.name for p in folder.iterdir()) == ["sha256"]
    assert (folder / "sha256").read_text() == sha + "\n"
    assert stat.S_IMODE(folder.lstat().st_mode) & 0o777 == 0o700
    assert stat.S_IMODE((folder / "sha256").lstat().st_mode) == 0o600
    assert upgrade.open_restore_id(str(folder)) == sha
    # A begin killed before it wrote the id: the next run (continuing) writes it.
    (folder / "sha256").unlink()
    folder.rmdir()
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 0 and "continuing with" in out, out
    assert upgrade.open_restore_id(str(folder)) == sha
    # A folder there that is not this user's alone is made anew.
    os.chmod(folder, 0o777)
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 0, out
    assert stat.S_IMODE(folder.lstat().st_mode) & 0o777 == 0o700


def test_the_open_restore_s_id_is_read_only_as_this_user_s_alone(tmp_path):
    """Review round 2 of the follow-ups, Low 2: the folder and its id are refused unless
    they are this user's with no group or other write bit; a link, or an id not in the form
    bp writes, is refused; no folder, or no id in it, is no restore open."""
    folder = tmp_path / "restore-id"
    assert upgrade.open_restore_id(str(folder)) is None
    folder.mkdir(mode=0o700)
    assert upgrade.open_restore_id(str(folder)) is None
    (folder / "sha256").write_text(SHA + "\n")
    os.chmod(folder / "sha256", 0o600)
    assert upgrade.open_restore_id(str(folder)) == SHA
    for how in ("folder-group-writable", "id-other-writable", "id-a-link", "id-not-a-sha",
                "folder-a-link"):
        if how == "folder-group-writable":
            os.chmod(folder, 0o770)
        elif how == "id-other-writable":
            os.chmod(folder / "sha256", 0o602)
        elif how == "id-a-link":
            (folder / "sha256").rename(tmp_path / "real")
            os.symlink(tmp_path / "real", folder / "sha256")
        elif how == "id-not-a-sha":
            (folder / "sha256").write_text("ab\n")
        else:
            folder.rename(tmp_path / "real-folder")
            os.symlink(tmp_path / "real-folder", folder)
        with pytest.raises(layout.Refused):
            upgrade.open_restore_id(str(folder))
        if folder.is_symlink():
            folder.unlink()
            (tmp_path / "real-folder").rename(folder)
        os.chmod(folder, 0o700)
        if (folder / "sha256").is_symlink():
            (folder / "sha256").unlink()
            (tmp_path / "real").rename(folder / "sha256")
        (folder / "sha256").write_text(SHA + "\n")
        os.chmod(folder / "sha256", 0o600)
        assert upgrade.open_restore_id(str(folder)) == SHA, how


@pytest.mark.parametrize("kill", ["before-the-rename", "after-the-rename"])
def test_a_second_phase_killed_at_its_end_is_safe_at_each_point(tmp_path, install, up,
                                                               monkeypatch, kill):
    """Review rounds 1 and 2 of the follow-ups: `bp restore stores` records the restore as
    loaded, then ends it with one rename of .restore (its id inside it goes with it), then
    removes what it renamed. Killed before the rename, the restore is open with its id:
    restore-store-steps (init stores-for-restore) sees the archive recorded as loaded in
    both, runs no step and exits 0, and restore-stores again finishes it. Killed after the
    rename, no restore is open and no id is there: restore-store-steps refuses (exit 8;
    in the stack compose cannot mount the folder at all), and what was renamed is removed
    by the next begin or backup. Another archive's id is refused (exit 8)."""
    fresh = stores_loaded(tmp_path, install)
    sha = archive.read_verified(str(fresh.backups))["sha256"]
    retire, remove = restore._retire, restore.remove_tree

    def killed_retire(_backups):
        raise Killed()

    def killed_remove(path):
        if restore.CLOSING in os.path.basename(path) and os.path.lexists(path):
            raise Killed()
        return remove(path)

    if kill == "before-the-rename":
        monkeypatch.setattr(restore, "_retire", killed_retire)
    else:
        monkeypatch.setattr(restore, "remove_tree", killed_remove)
    with pytest.raises(Killed):
        fresh.bp("restore", "stores")
    monkeypatch.undo()
    assert (restore._retire, restore.remove_tree) == (retire, remove)
    found = upgrade.restored(str(fresh.state))
    assert (found.version, found.phase, found.sha256) == ("1.3.0", "loaded", sha)
    up.step("10-store.sh")
    up.env.extra.update(BP_STATE_DIR=str(fresh.state), BP_RESTORE_ID_DIR=str(open_id(fresh)))

    def steps():
        return up.env.run(RUNNER, "stores-for-restore")

    if kill == "before-the-rename":
        assert (fresh.backups / layout.RESTORE).is_dir()
        assert upgrade.open_restore_id(str(open_id(fresh))) == sha
        # Another archive's id: refused, as a finished restore is.
        (open_id(fresh) / "sha256").write_text("cd" * 32 + "\n")
        proc = steps()
        assert proc.returncode == 8 and "a restore of the data of version 1.3.0" in proc.stderr
        (open_id(fresh) / "sha256").write_text(sha + "\n")
        before = snapshot(tmp_path / "fresh")
        proc = steps()
        assert proc.returncode == 0, proc.stderr
        assert proc.stderr.splitlines() == [FINISHED_LINE]
        assert up.runs("store") == 0 and snapshot(tmp_path / "fresh") == before
        # First start still refuses it: only the restore's own chain finishes it.
        assert up.env.run(RUNNER, "stores").returncode == 8
        code, out = fresh.bp("restore", "stores")
        assert code == 0, out
        assert ("the restore of pre-upgrade-1.3.0.tar.zst is complete: the data of version "
                "1.3.0") in out
    else:
        trash = [p.name for p in fresh.backups.iterdir() if p.name.startswith(restore.CLOSING)]
        assert len(trash) == 1, trash
        code, out = fresh.bp("restore", "stores")
        assert code == 2 and "no restore is open" in out, out
        assert archive.clear_leftovers(str(fresh.backups)) == trash
    # Either way: no restore open, no id, nothing renamed left; a rerun is refused.
    assert not (fresh.backups / layout.RESTORE).exists()
    assert not [p for p in fresh.backups.iterdir() if p.name.startswith(restore.CLOSING)]
    assert upgrade.restored(str(fresh.state)).phase == "loaded"
    proc = steps()
    assert proc.returncode == 8 and "a restore of the data of version 1.3.0" in proc.stderr
    assert up.runs("store") == 0


def test_a_close_killed_after_its_rename_is_cleared_by_the_next_begin(tmp_path, install,
                                                                      monkeypatch):
    """What a close killed after its rename leaves (.restore.tmp.<pid>, with the unpacked
    parts) is removed by the next restore-begin before anything else."""
    fresh = stores_loaded(tmp_path, install)
    remove = restore.remove_tree

    def killed_remove(path):
        if restore.CLOSING in os.path.basename(path) and os.path.lexists(path):
            raise Killed()
        return remove(path)

    monkeypatch.setattr(restore, "remove_tree", killed_remove)
    with pytest.raises(Killed):
        fresh.bp("restore", "stores")
    monkeypatch.undo()
    assert [p for p in fresh.backups.iterdir() if p.name.startswith(restore.CLOSING)]
    fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": "pre-upgrade-1.3.0.tar.zst"})
    assert not [p for p in fresh.backups.iterdir() if p.name.startswith(restore.CLOSING)]


@pytest.mark.parametrize("pid", ["1", "4194304"])
def test_a_half_written_record_of_the_restore_is_no_other_data(tmp_path, install, pid):
    """Review round 1 of the follow-ups, finding 3: a restore of older data killed while it
    wrote its record leaves .restored.tmp.<pid> in the state volume. The freshness check
    takes it for what it is, and the run that takes the restore up again removes it before
    it writes the record. Another name, or a folder under that name, is other data."""
    install.data("1.3.0")
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    name = "pre-upgrade-1.3.0.tar.zst"
    fresh = backup_env.Site(tmp_path / "fresh")
    install.site.copy_archive_to(fresh, name)
    (fresh.state / "firststart").mkdir()
    for other in (".restored.tmp.x", ".restored.tmp.", ".version.tmp.12"):
        (fresh.state / other).write_text("x")
        code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
        assert code == 3 and "the state volume is not fresh" in out, (other, out)
        (fresh.state / other).unlink()
    leftover = fresh.state / f".restored.tmp.{pid}"
    leftover.mkdir()
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 3 and "the state volume is not fresh" in out, out
    leftover.rmdir()
    leftover.write_text("1.3.0 ")
    results = fresh.phase_one(name)
    assert all(code == 0 for code, _ in results.values()), results
    assert leftover.exists(), "restore-begin changes nothing in the state volume"
    code, out = fresh.bp("restore")
    assert code == 0, out
    assert (f"removed .restored.tmp.{pid} from the state volume, left by a restore that was "
            "killed") in out
    assert not leftover.exists()
    assert sorted(p.name for p in fresh.state.iterdir()) == ["firststart", "restored"]
    assert upgrade.restored(str(fresh.state)).phase == "loading"
