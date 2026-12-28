"""lib/own-paired-keys: init's user takes over the keys Code Hardener's pairing left as root's.

A test cannot make another user's file, so ``repair`` is told that it runs as someone else:
every file here then has a foreign owner. tests/container/test_codehardener.py and
test_upgrade.py run it with root's files."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_init_scripts import ROOTFS, RUNNER, env, write_step  # noqa: E402,F401

HELPER = ROOTFS / "lib" / "own-paired-keys"
ME, OTHER = os.geteuid(), os.geteuid() + 1
VALUE = "a-key-that-must-not-be-shown"


@pytest.fixture
def tool():
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader("own_paired_keys", str(HELPER))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


@pytest.fixture
def root(tmp_path):
    for service, name in (("workspace", "codehardener-api-key"), ("bphome", "codehardener-read-key")):
        (tmp_path / service).mkdir()
        (tmp_path / service / name).write_text(VALUE)
        (tmp_path / service / name).chmod(0o400)
    return tmp_path


def key(root: Path) -> Path:
    return root / "workspace" / "codehardener-api-key"


def test_another_users_key_is_written_anew_with_the_same_bytes(tool, root, capsys):
    before = key(root).stat().st_ino
    tool.repair(str(root), OTHER)
    after = key(root).stat()
    assert after.st_ino != before and stat.S_IMODE(after.st_mode) == 0o440
    assert after.st_gid == (root / "workspace").stat().st_gid
    assert key(root).read_text() == VALUE and os.listdir(root / "workspace") == [key(root).name]
    err = capsys.readouterr().err
    assert err.count("now belongs to uid") == 2 and VALUE not in err


def test_a_key_init_owns_is_left_alone(tool, root, capsys):
    before = key(root).stat()
    tool.repair(str(root), ME)
    assert key(root).stat() == before and capsys.readouterr().err == ""


def test_a_key_the_pairing_replaced_meanwhile_stays(tool, root, capsys, monkeypatch):
    real = os.fsync

    def replace(fd):
        real(fd)
        new = root / "new"
        new.write_text("newer")
        os.replace(new, key(root))
        monkeypatch.setattr(tool.os, "fsync", real)
    monkeypatch.setattr(tool.os, "fsync", replace)
    tool.repair(str(root), OTHER)
    assert key(root).read_text() == "newer" and os.listdir(root / "workspace") == [key(root).name]
    assert "workspace/codehardener-api-key was replaced meanwhile" in capsys.readouterr().err


@pytest.mark.parametrize("kind", ["link", "folder", "unreadable", "pipe", "long"])
def test_a_key_that_cannot_be_repaired_only_warns(tool, root, capsys, kind):
    f = key(root)
    if kind != "unreadable":
        f.unlink()
    if kind == "link":
        f.symlink_to("/etc/passwd")
    elif kind == "folder":
        f.mkdir()
    elif kind == "pipe":
        os.mkfifo(f)
    elif kind == "long":
        f.write_text("x" * 70000)
    else:
        f.chmod(0)
    before = f.lstat()
    tool.repair(str(root), OTHER)
    assert f.lstat().st_ino == before.st_ino
    err = capsys.readouterr().err.splitlines()
    assert [x for x in err if "warning: " in x and "workspace/codehardener-api-key" in x]
    assert "bphome/codehardener-read-key now belongs to" in err[-1], "the other key was not repaired"


def test_an_old_unfinished_copy_is_removed_and_a_new_one_stays(tool, root, capsys):
    old, new = root / "workspace" / ".codehardener-api-key.tmp.31", root / "workspace" / ".codehardener-api-key.tmp.32"
    other = root / "workspace" / ".token.tmp.31"
    for f in (old, new, other):
        f.write_text("x")
    for f in (old, other):
        os.utime(f, (1, 1))
    tool.repair(str(root), ME)
    assert not old.exists() and new.exists() and other.exists()


def test_a_bad_key_does_not_stop_init(env):  # noqa: F811
    """The real bin/init with the real helper: a link in a key's place, and the steps run."""
    steps = env.tmp / "steps"
    steps.mkdir()
    write_step(steps, "10-one.sh", "exit 0\n")
    env.extra["BP_FIRSTSTART_DIR"] = str(steps)
    (env.root / "workspace").mkdir()
    (env.root / "workspace" / "codehardener-api-key").symlink_to("/etc/passwd")
    if os.lstat(env.root / "workspace" / "codehardener-api-key").st_uid != ME:
        pytest.skip("links here belong to someone else")
    proc = env.run(RUNNER)
    assert proc.returncode == 0 and "first start complete (1 steps)" in proc.stderr
    gone = subprocess.run([sys.executable, "-I", str(HELPER), "x"], capture_output=True, text=True)
    assert gone.returncode == 2


@pytest.mark.parametrize("version, runs", [("1.3.0", True), ("1.4.0", True), ("1.5.0", False)])
@pytest.mark.parametrize("mode", [[], ["early"]])
def test_init_runs_it_before_the_backup_and_never_on_newer_data(env, tmp_path, version, runs, mode):  # noqa: F811
    """A stand-in for the helper, in a copy of the image's lib: init early runs it on older
    data (before the backup an upgrade takes); init itself refuses that data first."""
    import shutil
    lib = tmp_path / "bp"
    shutil.copytree(ROOTFS / "lib", lib / "lib")
    shutil.copytree(ROOTFS / "bin", lib / "bin")
    shutil.copytree(ROOTFS / "etc", lib / "etc")
    ran = tmp_path / "helper-ran"
    (lib / "lib" / "own-paired-keys").write_text(f"open({str(ran)!r}, 'w').close()\nraise SystemExit(3)\n")
    steps, state = tmp_path / "steps", tmp_path / "state-volume"
    steps.mkdir()
    state.mkdir()
    write_step(steps, "10-one.sh", "exit 0\n")
    (state / "version").write_text(version + "\n")
    image = tmp_path / "image-version"
    image.write_text("1.4.0\n")
    env.extra.update(BP_FIRSTSTART_DIR=str(steps), BP_STATE_DIR=str(state), BP_VERSION_FILE=str(image))
    proc = env.run(lib / "bin" / "init", *mode)
    refused = {"1.3.0": 0 if mode else 8, "1.4.0": 0, "1.5.0": 7}[version]
    assert proc.returncode == refused, proc.stderr
    assert ran.exists() is (runs and refused == 0)
    assert ("warning: could not check who owns" in proc.stderr) is ran.exists()
