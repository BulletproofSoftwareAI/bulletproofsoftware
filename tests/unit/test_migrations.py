"""Offline tests of plan Task 8.1: the data's version against the image's, the refusal of
newer data, and the migrations first start runs on older data.

bin/init runs on the host under /bin/sh and /bin/dash with a fake state directory, as in
tests/unit/test_init_scripts.py (whose Env and Stores this file reuses). Each test
migration appends a line to effects/<name> as its first action, so the effects record
which migrations really ran, independently of the runner's own log. The same runner runs
in the init image in tests/container/test_upgrade.py.
"""

from __future__ import annotations

import io
import os
import re
import stat
import subprocess
import sys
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
from bpbackup import archive, cli, layout, upgrade  # noqa: E402

SHA = "ab" * 32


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
    upgrade.write_evidence(str(tmp_path), "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA)
    record = tmp_path / "pre-upgrade" / "1.3.0"
    assert record.read_text() == f"pre-upgrade-1.3.0.tar.zst {SHA}\n"
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert stat.S_IMODE(record.parent.stat().st_mode) == 0o700
    assert not [p for p in record.parent.iterdir() if p.name.startswith(".")]
    assert upgrade.evidence(str(tmp_path), "1.3.0") == ("pre-upgrade-1.3.0.tar.zst", SHA)
    assert upgrade.evidence(str(tmp_path), "1.2.0") is None
    for bad in ("bp-1.3.0-x.tar.zst " + SHA, "pre-upgrade-1.3.0.tar.zst short",
                "pre-upgrade-../x.tar.zst " + SHA, ""):
        record.write_text(bad + "\n")
        with pytest.raises(layout.Refused):
            upgrade.evidence(str(tmp_path), "1.3.0")
    with pytest.raises(layout.Refused):
        upgrade.write_evidence(str(tmp_path), "1.3.0", "bp-1.3.0.tar.zst", SHA)
    with pytest.raises(layout.Refused):
        upgrade.evidence(str(tmp_path), "../x")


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
    assert tool("evidence", str(state), "1.3.0").returncode == 1
    upgrade.write_evidence(str(state), "1.3.0", "pre-upgrade-1.3.0.tar.zst", SHA)
    assert tool("evidence", str(state), "1.3.0").stdout == f"pre-upgrade-1.3.0.tar.zst {SHA}\n"
    assert tool("relation").returncode == 2 and tool("nothing", "a", "b").returncode == 2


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
    env.extra.update(BP_FIRSTSTART_DIR=str(steps), BP_STATE_DIR=str(state))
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


@pytest.mark.parametrize("data", ["1.4.0", "1.3.0", "1.4.0-dev", None])
def test_init_runs_its_steps_on_data_of_this_or_an_older_version(every_start, data):
    env, state, witness = every_start
    if data is not None:
        (state / "version").write_text(data + "\n")
    proc = env.run(RUNNER)
    assert proc.returncode == 0, proc.stderr
    assert witness.read_text().split() == ["00-volume-check.sh", "10-secrets.sh", "20-more.sh"]
    # init never writes the state volume.
    assert sorted(p.name for p in state.iterdir()) == ([] if data is None else ["version"])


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
        env.extra["BP_MIGRATIONS_DIR"] = str(self.migrations)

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
    assert not [p for p in up.state.iterdir() if p.name.startswith(".")]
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
        "into the backups volume first; docs/backup.md, \"Upgrades\")"]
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
        "volume. Run docker compose --env-file images.lock --profile upgrade up -d again to "
        "resume once the cause is fixed, or restore that backup with version 1.3.0 "
        "(docs/backup.md, \"Upgrades\")")
    assert up.version() == "1.3.0\n"
    assert (up.runs("memory-one"), up.runs("memory-two"), up.runs("memory-three")) == (1, 1, 0)
    assert up.mig_marker("memory-one").exists() and not up.mig_marker("memory-two").exists()
    assert up.mig_events()[-1] == ("memory-two", "failed 4")
    assert not [p for p in up.state.iterdir() if p.name.startswith(".")]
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
    assert up.run().returncode == 0
    assert up.runs("memory-one") == 2 and up.version() == "1.4.0\n"


def test_a_marked_migration_with_a_failing_check_runs_again(up):
    up.data("1.3.0")
    up.backed_up("1.3.0")
    up.migration("10-memory-one.sh", check="exit 1")
    up.mig_marks.mkdir()
    up.mig_marker("memory-one").write_text("2026-01-01T00:00:00Z\n")
    proc = up.run()
    assert proc.returncode == 0, proc.stderr
    assert up.runs("memory-one") == 1
    assert ("memory-one", "stale") in up.mig_events()


def test_a_marker_of_a_retired_migration_is_reported_and_kept(up):
    up.data("1.3.0")
    up.backed_up("1.3.0")
    up.mig_marks.mkdir()
    up.mig_marker("retired").write_text("2026-01-01T00:00:00Z\n")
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
    """A backup site (tests/unit/backup_env.py) with the state volume first start keeps."""

    def __init__(self, root: Path, version: str = backup_env.VERSION):
        self.site = backup_env.Site(root, version=version)
        self.site.seed()
        self.state = root / "state"
        self.state.mkdir()

    def bp(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        ctx = self.site.ctx()
        ctx.state = str(self.state)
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
    # The manifest names the data's version: version 1.3.0 restores it.
    assert (manifest["name"], manifest["version"]) == ("pre-upgrade-1.3.0", "1.3.0")
    assert upgrade.evidence(str(install.state), "1.3.0") == ("pre-upgrade-1.3.0.tar.zst", sha)
    assert not (install.site.backups / layout.STAGING).exists()
    # The same command again (a migration failed, the owner reruns it): the backup of this
    # data before any migration is the one already made; nothing is saved again.
    again = install.pre_upgrade()
    assert all(code == 0 for _name, code, _out in again), again
    assert "nothing to back up before this start: the data of version 1.3.0 was backed up " \
           "for this upgrade already, as pre-upgrade-1.3.0.tar.zst" in again[0][2]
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


def test_restore_takes_only_an_archive_of_its_own_version(tmp_path, install):
    """An archive of an older version is refused (the restored state records the image's
    version, so its data would never be migrated); the version that wrote it restores it."""
    install.data("1.3.0")
    assert all(code == 0 for _n, code, _o in install.pre_upgrade())
    name = "pre-upgrade-1.3.0.tar.zst"
    newer = backup_env.Site(tmp_path / "newer")
    install.site.copy_archive_to(newer, name)
    code, out = newer.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 3, out
    assert ("the archive was written by version 1.3.0, which is older than this image "
            "(1.4.0); restore it with version 1.3.0, then upgrade") in out
    assert not (newer.backups / layout.RESTORE).exists()
    same = backup_env.Site(tmp_path / "same", version="1.3.0")
    install.site.copy_archive_to(same, name)
    same.restore(name)
    assert same.rows_of_events() == install.site.rows_of_events()
