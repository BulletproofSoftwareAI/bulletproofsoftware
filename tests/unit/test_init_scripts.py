"""Offline tests for the init image's first-start runner, 10-secrets.sh and healthcheck.

The scripts run on the host under /bin/sh and /bin/dash with a temporary
secrets root, like tests/unit/test_secret.py: the group map points each
service at a group the test user belongs to, so chgrp works without root.
They run for real inside the init image in tests/container.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTFS = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp"
SECRET = ROOTFS / "lib" / "secret"
STEP = ROOTFS / "lib" / "firststart" / "10-secrets.sh"
RUNNER = ROOTFS / "bin" / "init"
HEALTH = ROOTFS / "bin" / "healthcheck"
PLACEHOLDERS = ROOTFS / "etc" / "placeholders.txt"
SHELLS = ("/bin/sh", "/bin/dash")


def service_gid() -> int:
    others = sorted(set(os.getgroups()) - {os.getgid()})
    return others[-1] if others else os.getgid()


class Env:
    def __init__(self, tmp: Path, shell: str):
        self.tmp = tmp
        self.shell = shell
        self.root = tmp / "secrets"
        self.root.mkdir()
        self.gid = service_gid()
        self.groups = tmp / "secret-groups"
        self.groups.write_text(f"# service gid\npostgres {self.gid}\nqdrant {self.gid}\n")
        self.list = tmp / "secrets.list"
        self.list.write_text("# service name\n\npostgres superuser\n  qdrant api-key  \n")
        self.extra: dict[str, str] = {}

    def environ(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("BP_")}
        env.update(BP_SECRETS_DIR=str(self.root), BP_SECRET_GROUPS=str(self.groups),
                   BP_PLACEHOLDERS=str(PLACEHOLDERS), BP_SECRETS_LIST=str(self.list),
                   BP_SECRET=str(SECRET))
        env.update(self.extra)
        return env

    def run(self, script: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([self.shell, str(script), *args], env=self.environ(),
                              capture_output=True, text=True, timeout=60)


@pytest.fixture(params=SHELLS)
def env(request, tmp_path) -> Env:
    return Env(tmp_path, request.param)


# --- 10-secrets.sh -------------------------------------------------------------------


def test_step_generates_every_listed_secret_once(env):
    first = env.run(STEP)
    assert first.returncode == 0, first.stderr
    assert first.stdout == ""
    assert first.stderr.splitlines() == ["secret: generated postgres/superuser",
                                         "secret: generated qdrant/api-key"]
    values = {p: p.read_text() for p in (env.root / "postgres" / "superuser",
                                         env.root / "qdrant" / "api-key")}
    for path, value in values.items():
        assert len(value) == 43, path
        assert value not in first.stdout + first.stderr
        assert stat.S_IMODE(path.stat().st_mode) == 0o440
        assert path.stat().st_gid == env.gid
    again = env.run(STEP)
    assert again.returncode == 0, again.stderr
    assert again.stderr.splitlines() == ["secret: kept postgres/superuser", "secret: kept qdrant/api-key"]
    assert {p: p.read_text() for p in values} == values


@pytest.mark.parametrize("content, message", [
    (None, "secrets list {list} is missing"),
    ("# only comments\n\n", "secrets list {list} names no secrets"),
    ("postgres\n", "malformed line 1"),
    ("postgres superuser extra\n", "malformed line 1"),
])
def test_step_refuses_a_bad_list(env, content, message):
    if content is None:
        env.list.unlink()
    else:
        env.list.write_text(content)
    proc = env.run(STEP)
    assert proc.returncode == 2
    assert message.format(list=env.list) in proc.stderr
    assert not any(env.root.iterdir())


def test_step_stops_on_a_placeholder_with_the_helper_code(env):
    (env.root / "postgres").mkdir()
    (env.root / "postgres" / "superuser").write_text("changeme\n")
    proc = env.run(STEP)
    assert proc.returncode == 3, proc.stderr
    assert "placeholder secret refused" in proc.stderr
    assert "could not generate postgres/superuser (secret exited 3)" in proc.stderr
    assert not (env.root / "qdrant").exists(), "a later secret was generated after a failure"


def test_step_refuses_an_unknown_service(env):
    env.list.write_text("memory governance-key\n")
    proc = env.run(STEP)
    assert proc.returncode == 2
    assert "has no group for service memory" in proc.stderr


def test_step_refuses_a_missing_helper(env):
    env.extra["BP_SECRET"] = str(env.tmp / "nope")
    proc = env.run(STEP)
    assert proc.returncode == 2
    assert "is missing or not executable" in proc.stderr


# --- the runner ----------------------------------------------------------------------


def write_step(directory: Path, name: str, body: str) -> None:
    (directory / name).write_text(f"#!/bin/sh\n{body}\n")


@pytest.fixture
def steps(env) -> Path:
    d = env.tmp / "firststart"
    d.mkdir()
    env.extra["BP_FIRSTSTART_DIR"] = str(d)
    return d


def test_runner_runs_steps_in_order(env, steps):
    log = env.tmp / "log"
    write_step(steps, "10-b.sh", f"echo b >> {log}")
    write_step(steps, "00-a.sh", f"echo a >> {log}")
    write_step(steps, "20-c.sh", f"echo c >> {log}")
    write_step(steps, "README", f"echo never >> {log}")
    write_step(steps, "5-x.sh", f"echo never >> {log}")
    proc = env.run(RUNNER)
    assert proc.returncode == 0, proc.stderr
    assert log.read_text().split() == ["a", "b", "c"]
    assert proc.stderr.splitlines()[-1] == "init: first start complete (3 steps)"


def test_runner_stops_at_the_first_failure_with_its_code(env, steps):
    log = env.tmp / "log"
    write_step(steps, "00-a.sh", f"echo a >> {log}")
    write_step(steps, "10-b.sh", "exit 7")
    write_step(steps, "20-c.sh", f"echo c >> {log}")
    proc = env.run(RUNNER)
    assert proc.returncode == 7
    assert log.read_text().split() == ["a"]
    assert "10-b.sh failed with exit code 7; first start stopped" in proc.stderr


def test_runner_refuses_no_steps_a_missing_dir_and_arguments(env, steps):
    proc = env.run(RUNNER)
    assert proc.returncode == 2 and "no first-start step" in proc.stderr
    env.extra["BP_FIRSTSTART_DIR"] = str(env.tmp / "absent")
    proc = env.run(RUNNER)
    assert proc.returncode == 2 and "is missing" in proc.stderr
    proc = env.run(RUNNER, "extra")
    assert proc.returncode == 2 and "takes no arguments" in proc.stderr


def test_runner_runs_the_real_steps(env, tmp_path):
    """The shipped 00-volume-check.sh and 10-secrets.sh, in order, end to end."""
    vol = tmp_path / "vol"
    vol.mkdir()
    mounts = tmp_path / "volume-mounts"
    mounts.write_text(f"{env.root}\n{vol}\n")
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        f"1 0 0:1 /docker/volumes/s/_data {env.root} rw - ext4 /dev/vda1 rw\n"
        f"2 0 0:1 /Users/me/folder {vol} rw - fakeowner /run/host_mark rw\n")
    env.extra.update(BP_FIRSTSTART_DIR=str(ROOTFS / "lib" / "firststart"),
                     BP_VOLUME_MOUNTS=str(mounts), BP_MOUNTINFO=str(mountinfo))
    proc = env.run(RUNNER)
    assert proc.returncode == 0, proc.stderr
    assert f"volume-check: {env.root} is a named volume" in proc.stdout
    assert f"WARNING: {vol} is a bind mount of a host folder" in proc.stdout
    assert (env.root / "postgres" / "superuser").is_file()
    assert proc.stderr.splitlines()[-1] == "init: first start complete (2 steps)"


# --- healthcheck ---------------------------------------------------------------------


def test_healthcheck_passes_only_with_every_secret_in_place(env):
    proc = env.run(HEALTH)
    assert proc.returncode == 1
    assert proc.stdout.startswith("healthcheck: postgres/superuser is not usable")
    assert env.run(STEP).returncode == 0
    ok = env.run(HEALTH)
    assert (ok.returncode, ok.stdout) == (0, "healthcheck: ok: 2 secrets in place\n"), ok.stderr
    for path in (env.root / "postgres" / "superuser", env.root / "qdrant" / "api-key"):
        assert path.read_text() not in ok.stdout + ok.stderr


def test_healthcheck_fails_on_a_wrong_mode(env):
    assert env.run(STEP).returncode == 0
    (env.root / "qdrant" / "api-key").chmod(0o444)
    proc = env.run(HEALTH)
    assert proc.returncode == 1
    assert "qdrant/api-key has mode -r--r--r--" in proc.stdout


def test_healthcheck_fails_on_a_placeholder(env):
    assert env.run(STEP).returncode == 0
    secret = env.root / "postgres" / "superuser"
    secret.chmod(0o640)
    secret.write_text("password\n")
    secret.chmod(0o440)
    proc = env.run(HEALTH)
    assert proc.returncode == 1
    assert "postgres/superuser is not usable: placeholder secret refused" in proc.stdout
    assert "password" not in proc.stdout


def test_healthcheck_fails_on_a_wrong_group(env):
    others = sorted((set(os.getgroups()) | {os.getgid()}) - {env.gid})
    if not others:
        pytest.fail("the test user needs a second group to check group enforcement")
    assert env.run(STEP).returncode == 0
    os.chown(env.root / "postgres" / "superuser", -1, others[0])
    proc = env.run(HEALTH)
    assert proc.returncode == 1
    assert f"and group {others[0]}, expected -r--r----- and {env.gid}" in proc.stdout


def test_healthcheck_fails_on_an_empty_list(env):
    env.list.write_text("# nothing\n")
    proc = env.run(HEALTH)
    assert (proc.returncode, proc.stdout) == (1, f"healthcheck: secrets list {env.list} names no secrets\n")
