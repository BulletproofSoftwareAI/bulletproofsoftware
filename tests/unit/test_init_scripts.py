"""Offline tests for the init image's first-start runner, its steps and healthcheck.

The scripts run on the host under /bin/sh and /bin/dash with a temporary
secrets root, like tests/unit/test_secret.py: the group map points each
service at a group the test user belongs to, so chgrp works without root.
They run for real inside the init image in tests/container.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTFS = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp"
SECRET = ROOTFS / "lib" / "secret"
STEP = ROOTFS / "lib" / "firststart" / "10-secrets.sh"
SHARED_STEP = ROOTFS / "lib" / "firststart" / "20-shared-secrets.sh"
# Task 4.5 (M4 slice S10): the secrets directories no table puts a file in yet.
DIRS_STEP = ROOTFS / "lib" / "firststart" / "12-secret-dirs.sh"
TOKEN_STEP = ROOTFS / "lib" / "firststart" / "30-qdrant-token.sh"
PREFIX_STEP = ROOTFS / "lib" / "firststart" / "15-prefixed-secrets.sh"
QDRANT_TOKEN = ROOTFS / "lib" / "qdrant-token"
RUNNER = ROOTFS / "bin" / "init"
STORE_STEPS = ROOTFS / "lib" / "firststart-stores"
QDRANT_STEP = STORE_STEPS / "20-qdrant-health-collection.sh"
QDRANT_CHECK = STORE_STEPS / "20-qdrant-health-collection.check"
QDRANT_COLLECTION = ROOTFS / "lib" / "qdrant-collection"
PG_STEP = STORE_STEPS / "10-postgres-health-role.sh"
PG_CHECK = STORE_STEPS / "10-postgres-health-role.check"
PG_ROLE = ROOTFS / "lib" / "pg-health-role"
HEALTH = ROOTFS / "bin" / "healthcheck"
PLACEHOLDERS = ROOTFS / "etc" / "placeholders.txt"
SHELLS = ("/bin/sh", "/bin/dash")


# Task 2.10 review 1: the shipped step wrappers name their interpreter (PYTHON=) and the
# script they run with a key (SCRIPT=) as constants, so a test runs a copy with those two
# lines replaced (step A's pattern); the image never ships such a copy.
WRAPPERS = {TOKEN_STEP: "qdrant-token", QDRANT_STEP: "qdrant-collection",
            QDRANT_CHECK: "qdrant-collection", PG_STEP: "pg-health-role",
            PG_CHECK: "pg-health-role"}


def patched_step(src: Path, dest: Path, python: str | None = None,
                 script: str | None = None) -> Path:
    """A copy of the wrapper ``src`` at ``dest`` whose PYTHON= and SCRIPT= lines (exactly
    one of each) name ``python`` and ``script`` (unchanged where None)."""
    lines = src.read_text().splitlines(keepends=True)
    for prefix, value in (("PYTHON=", python), ("SCRIPT=", script)):
        at = [i for i, line in enumerate(lines) if line.startswith(prefix)]
        assert len(at) == 1, f"{src.name}: want one {prefix} line, found {len(at)}"
        if value is not None:
            lines[at[0]] = f"{prefix}{value}\n"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(lines))
    dest.chmod(0o755)
    return dest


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
        self.groups.write_text(f"# service gid\npostgres {self.gid}\nqdrant {self.gid}\n"
                               f"bphome {self.gid}\nmemory-dashboard {self.gid}\n"
                               f"workspace {self.gid}\n")
        self.list = tmp / "secrets.list"
        self.list.write_text("# service name\n\npostgres superuser\n  qdrant api-key  \n")
        # Empty tables by default; the copy and token tests fill them.
        self.shared = tmp / "shared-secrets"
        self.shared.write_text("# service name to-service\n")
        self.derived = tmp / "derived-secrets"
        self.derived.write_text("# service name\n")
        # Task 4.5: empty by default; the directory tests fill it.
        self.dirs = tmp / "secret-dirs"
        self.dirs.write_text("# service\n")
        self.prefixed = tmp / "prefixed-secrets"
        self.prefixed.write_text("# service name from-name prefix\n")
        # The image's version (Task 8.1): both modes compare the data's with it first.
        self.version = tmp / "image-version"
        self.version.write_text("1.4.0\n")
        self.extra: dict[str, str] = {}
        # What a wrapper's test copy runs (WRAPPERS): the script per helper name, and the
        # interpreter per wrapper (the PG wrappers keep the shipped venv path by default).
        self.libs = {"qdrant-token": QDRANT_TOKEN, "qdrant-collection": QDRANT_COLLECTION,
                     "pg-health-role": PG_ROLE}
        self.pythons: dict[Path, str] = {TOKEN_STEP: sys.executable, QDRANT_STEP: sys.executable,
                                         QDRANT_CHECK: sys.executable}

    def environ(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("BP_")}
        env.update(BP_SECRETS_DIR=str(self.root), BP_SECRET_GROUPS=str(self.groups),
                   BP_PLACEHOLDERS=str(PLACEHOLDERS), BP_SECRETS_LIST=str(self.list),
                   BP_SECRET=str(SECRET), BP_SHARED_SECRETS=str(self.shared),
                   BP_DERIVED_SECRETS=str(self.derived), BP_SECRET_DIRS=str(self.dirs),
                   BP_PYTHON=sys.executable,
                   BP_PREFIXED_SECRETS=str(self.prefixed), BP_VERSION_FILE=str(self.version))
        env.update(self.extra)
        return env

    def wrapper(self, script: Path, dest: Path | None = None) -> Path:
        """The test copy of a shipped wrapper (WRAPPERS) that runs this test's interpreter
        and script."""
        return patched_step(script, dest or self.tmp / "wrappers" / script.name,
                            self.pythons.get(script), str(self.libs[WRAPPERS[script]]))

    def firststart_dir(self) -> Path:
        """The shipped first-start steps, the wrappers among them as test copies."""
        d = self.tmp / "firststart"
        d.mkdir(exist_ok=True)
        for f in sorted((ROOTFS / "lib" / "firststart").iterdir()):
            if f in WRAPPERS:
                self.wrapper(f, d / f.name)
            else:
                shutil.copy2(f, d / f.name)
        return d

    def run(self, script: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
        if script in WRAPPERS:
            script = self.wrapper(script)
        return subprocess.run([self.shell, str(script), *args], env=self.environ(),
                              capture_output=True, text=True, timeout=timeout)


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
    (env.root / "postgres" / "superuser").chmod(0o640)  # the reader's rule (review 4)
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


# --- the G4 canary (owner ruling 2026-11-20, "Canary file (Recommended)") ------------------
# One harmless file in the terminal's secrets directory, so Task 4.6 row G4 can prove that the
# secret-output guard redacts a value read from /secrets/workspace. Its value is made up at
# first start, like every generated secret, and is no credential: nothing reads or checks it.
CANARY = "canary-token"


def shipped_rows(name: str) -> list[list[str]]:
    return [line.split() for line in (ROOTFS / "etc" / name).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def test_the_canary_is_the_one_shipped_secret_of_the_terminal():
    """The secrets table generates exactly one file for workspace, named as a canary; the
    table and 10-secrets.sh say in a comment that it is one and holds no credential. Since F3
    one copy joins it, memory-mcp's token (bp's scoped token for memory's MCP server, plan
    Task 4.5), and since v1.0.8 agent-economics' (it records token counts); no table derives or prefixes one there."""
    assert [r for r in shipped_rows("secrets") if r[0] == "workspace"] == [["workspace", CANARY]]
    assert "canary" in CANARY
    for path in (ROOTFS / "etc" / "secrets", STEP):
        text = path.read_text()
        assert re.search(rf"^#.*\bworkspace {CANARY}\b", text, re.M), path
        assert re.search(r"^#.*\bnot a credential\b", text, re.M), path
    assert ["workspace", "7014"] in shipped_rows("secret-groups")
    # The other files of the terminal's directory: the copies of memory-mcp's token (F3) and
    # of agent-economics' (v1.0.8).
    assert [r for r in shipped_rows("shared-secrets") if r[2] == "workspace"] == [
        ["memory-mcp", "token", "workspace"], ["agent-economics", "ingest-token", "workspace"]]
    assert [r for r in shipped_rows("derived-secrets") if r[0] == "workspace"] == []
    assert [r for r in shipped_rows("prefixed-secrets") if r[0] == "workspace"] == []


def canary_state(env) -> tuple[str, int, int, int]:
    path = env.root / "workspace" / CANARY
    st = path.lstat()
    assert stat.S_ISREG(st.st_mode)
    return path.read_text(), st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)


def test_the_canary_is_generated_once_kept_and_recreated_if_missing(env):
    """With the shipped row: the file is the generator's (init's uid, as every secret it
    writes), group workspace's, mode 0440, at least 12 characters (governance 0.3.11's
    MIN_LITERAL) and never in the output; a second run keeps it byte for byte; removed, it is
    made again on the next run, with a new value."""
    env.list.write_text("".join(f"{s} {n}\n" for s, n in shipped_rows("secrets")
                                if s == "workspace"))
    first = env.run(STEP)
    assert first.returncode == 0, first.stderr
    assert first.stderr.splitlines() == [f"secret: generated workspace/{CANARY}"]
    value, uid, gid, mode = canary_state(env)
    assert (uid, gid, mode) == (os.getuid(), env.gid, 0o440)
    assert len(value) >= 12 and re.fullmatch(r"[A-Za-z0-9_-]{43}", value)
    assert value not in first.stdout + first.stderr
    assert stat.S_IMODE((env.root / "workspace").stat().st_mode) == 0o750
    again = env.run(STEP)
    assert again.returncode == 0, again.stderr
    assert again.stderr.splitlines() == [f"secret: kept workspace/{CANARY}"]
    assert canary_state(env) == (value, uid, gid, mode)
    (env.root / "workspace" / CANARY).unlink()
    third = env.run(STEP)
    assert third.returncode == 0, third.stderr
    assert third.stderr.splitlines() == [f"secret: generated workspace/{CANARY}"]
    remade, *rest = canary_state(env)
    assert rest == [uid, gid, mode] and len(remade) >= 12 and remade != value
    assert remade not in third.stdout + third.stderr


# --- memory's audit key (memory v3.3.0) ---------------------------------------------------


AUDIT_ROWS = (["memory", "audit-key"], ["memory", "audit-key", "memory-dashboard"],
              ["memory", "audit-key", "memory-mcp"])


def test_an_upgrade_gets_memory_s_audit_key_and_keeps_every_other_secret(env):
    """An install whose secrets were made before memory had an audit key: the next start makes
    it, puts the same value where the dashboard and memory-mcp read it, changes no other
    secret, and gives the terminal none. The start after that changes nothing."""
    secrets, shared = shipped_rows("secrets"), shipped_rows("shared-secrets")
    env.groups.write_text("".join(f"{s} {env.gid}\n" for s, _ in shipped_rows("secret-groups")))
    env.prefixed.write_text("".join(" ".join(r) + "\n" for r in shipped_rows("prefixed-secrets")))

    def start(own: list[list[str]], copies: list[list[str]]) -> dict[str, str]:
        env.list.write_text("".join(" ".join(r) + "\n" for r in own))
        env.shared.write_text("".join(" ".join(r) + "\n" for r in copies))
        for step in (STEP, PREFIX_STEP, SHARED_STEP):
            proc = env.run(step)
            assert proc.returncode == 0, proc.stderr
        return {str(p.relative_to(env.root)): p.read_text()
                for p in sorted(env.root.rglob("*")) if p.is_file()}

    before = start([r for r in secrets if r not in AUDIT_ROWS],
                   [r for r in shared if r not in AUDIT_ROWS])
    assert not [name for name in before if "audit-key" in name]
    after = start(secrets, shared)
    assert {k: v for k, v in after.items() if k in before} == before
    new = {k: v for k, v in after.items() if k not in before}
    assert sorted(new) == ["memory-dashboard/memory-audit-key", "memory-mcp/memory-audit-key",
                           "memory/audit-key"]
    (value,) = set(new.values())
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", value)
    assert start(secrets, shared) == after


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
    assert proc.returncode == 2 and "takes no other argument" in proc.stderr
    # Task 2.1, call 1: the one argument `stores` is accepted (the store steps, below);
    # anything else, and `stores` with anything after it, is still refused before any step.
    log = env.tmp / "log"
    write_step(steps, "00-a.sh", f"echo a >> {log}")
    env.extra["BP_FIRSTSTART_DIR"] = str(steps)
    # Task 8.1, review 1: and `early` (pre-init), alone; review 2: and `stores-for-restore`
    # (restore-store-steps), alone.
    for args in (["extra"], ["stores", "extra"], ["--stores"], ["STORES"], ["stores", "stores"],
                 [""], ["early", "extra"], ["early", "stores"], ["EARLY"], ["--early"],
                 ["stores-for-restore", "extra"], ["stores-for"], ["stores", "restore"]):
        proc = env.run(RUNNER, *args)
        assert proc.returncode == 2 and proc.stderr == (
            "init: usage: init [stores | early | stores-for-restore] (takes no other "
            "argument)\n"), args
    assert not log.exists(), "a refused call ran a step"
    state = env.tmp / "state"
    state.mkdir()
    env.extra["BP_STATE_DIR"] = str(state)
    proc = env.run(RUNNER, "stores")
    assert proc.returncode == 0, proc.stderr
    assert log.read_text().split() == ["a"]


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
    env.extra.update(BP_FIRSTSTART_DIR=str(env.firststart_dir()),
                     BP_VOLUME_MOUNTS=str(mounts), BP_MOUNTINFO=str(mountinfo))
    env.shared.write_text("postgres superuser bphome\n")
    env.derived.write_text("bphome qdrant-token\n")
    env.dirs.write_text("workspace\n")
    proc = env.run(RUNNER)
    assert proc.returncode == 0, proc.stderr
    assert f"volume-check: {env.root} is a named volume" in proc.stdout
    assert f"WARNING: {vol} is a bind mount of a host folder" in proc.stdout
    assert (env.root / "postgres" / "superuser").is_file()
    assert (env.root / "bphome" / "postgres-superuser").read_text() == \
        (env.root / "postgres" / "superuser").read_text()
    assert (env.root / "bphome" / "qdrant-token").is_file()
    # Task 2.3 added 15-prefixed-secrets.sh (an empty table here: nothing to store), and
    # Task 4.5 12-secret-dirs.sh.
    assert proc.stderr.splitlines()[-1] == "init: first start complete (6 steps)"
    # Task 4.5: the terminal's secrets directory, made by 12-secret-dirs.sh, empty.
    assert (env.root / "workspace").is_dir() and list((env.root / "workspace").iterdir()) == []
    health = env.run(HEALTH)
    assert (health.returncode, health.stdout) == (0, "healthcheck: ok: 4 secrets in place\n")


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
    # A mode the reader allows (owner read only) is still not the 0440 init writes.
    (env.root / "qdrant" / "api-key").chmod(0o400)
    proc = env.run(HEALTH)
    assert proc.returncode == 1
    assert "qdrant/api-key has mode -r--------" in proc.stdout
    # One others can read is refused by the reader before the mode is looked at
    # (step A review 4).
    (env.root / "qdrant" / "api-key").chmod(0o444)
    proc = env.run(HEALTH)
    assert proc.returncode == 1
    assert ("qdrant/api-key is not usable: secret qdrant/api-key can be read or written by "
            "others (mode 0444); refused") in proc.stdout, proc.stdout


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


def all_steps(env: Env) -> None:
    for step in (STEP, SHARED_STEP, TOKEN_STEP):
        proc = env.run(step)
        assert proc.returncode == 0, (step.name, proc.stderr)


def test_healthcheck_checks_every_copy_and_derived_secret(env):
    env.shared.write_text("postgres superuser bphome\n")
    env.derived.write_text("bphome qdrant-token\n")
    all_steps(env)
    ok = env.run(HEALTH)
    assert (ok.returncode, ok.stdout) == (0, "healthcheck: ok: 4 secrets in place\n"), ok.stderr
    copy = env.root / "bphome" / "postgres-superuser"
    original = copy.read_text()
    # A copy that no longer equals its source (a rotation the copy did not follow).
    copy.chmod(0o640)
    copy.write_text("S" * 43)
    copy.chmod(0o440)
    proc = env.run(HEALTH)
    assert (proc.returncode, proc.stdout) == (
        1, "healthcheck: bphome/postgres-superuser does not equal postgres/superuser\n")
    assert original not in proc.stdout and "S" * 43 not in proc.stdout
    copy.chmod(0o640)
    copy.write_text(original)
    copy.chmod(0o444)
    proc = env.run(HEALTH)
    assert proc.returncode == 1 and ("bphome/postgres-superuser is not usable: secret "
                                     "bphome/postgres-superuser can be read or written by others "
                                     "(mode 0444); refused") in proc.stdout, proc.stdout
    copy.chmod(0o440)
    (env.root / "bphome" / "qdrant-token").unlink()
    proc = env.run(HEALTH)
    assert (proc.returncode, proc.stdout) == (
        1, "healthcheck: bphome/qdrant-token is not usable: secret bphome/qdrant-token is absent\n")


def test_an_existing_install_gets_memorys_delegation_secrets_and_an_older_release_ignores_them(env):
    """Plan task G5, with the shipped rows of memory and a2a-gateway. Upgrade: the next init
    makes the two new files, keeps every value there was, and the health check, red before it,
    passes. Downgrade: the older tables pass with the two files left as they are. Upgrading
    again keeps them."""
    seed, copy = ["memory-delegation", "agent-seed"], ["a2a-gateway", "api-key", "memory-delegation"]
    secrets = [r for r in shipped_rows("secrets") if r[0] in ("memory-delegation", "memory", "a2a-gateway")]
    shared = [r for r in shipped_rows("shared-secrets") if r == copy]
    assert seed in secrets and shared == [copy]
    env.groups.write_text(f"memory {env.gid}\nmemory-delegation {env.gid}\na2a-gateway {env.gid}\n")

    def release(new: bool) -> None:
        env.list.write_text("".join(" ".join(r) + "\n" for r in secrets if new or r != seed))
        env.shared.write_text("".join(" ".join(r) + "\n" for r in shared if new))

    def values() -> dict[str, str]:
        return {str(p.relative_to(env.root)): p.read_text()
                for p in sorted(env.root.rglob("*")) if p.is_file()}

    def start() -> dict[str, str]:
        for step in (STEP, SHARED_STEP):
            proc = env.run(step)
            assert proc.returncode == 0, proc.stderr
        health = env.run(HEALTH)
        assert health.returncode == 0, health.stdout + health.stderr
        return values()

    release(new=False)
    old = start()
    release(new=True)
    assert env.run(HEALTH).returncode == 1
    upgraded = start()
    assert {k: upgraded[k] for k in old} == old
    assert set(upgraded) - set(old) == {"memory-delegation/agent-seed", "memory-delegation/a2a-gateway-api-key"}
    assert upgraded["memory-delegation/a2a-gateway-api-key"] == old["a2a-gateway/api-key"]
    assert len({v.strip() for v in upgraded.values()}) == len(upgraded) - 1, "a seed of its own"
    release(new=False)
    assert start() == upgraded
    release(new=True)
    assert start() == upgraded


@pytest.mark.parametrize("value, reason", [
    ("", "placeholder secret refused: {} is empty"),
    ("one line\nand another\n", "malformed secret refused: {} spans more than one line"),
])
@pytest.mark.parametrize("label, step, failed", [
    ("memory-delegation/agent-seed", STEP, "could not generate memory-delegation/agent-seed (secret exited 3)"),
    ("memory-delegation/a2a-gateway-api-key", SHARED_STEP,
     "could not copy a2a-gateway/api-key to memory-delegation (secret exited 3)"),
])
def test_a_damaged_delegation_secret_stops_init_until_it_is_removed(env, label, step, failed,
                                                                   value, reason):
    """docs/trust.md, Memory's agent-to-agent calls: like every other secret, a damaged one is
    reported by name and never replaced, so `up` stops; with the file removed, the next init
    makes the seed anew, or copies the gateway's key again."""
    env.groups.write_text(f"memory {env.gid}\nmemory-delegation {env.gid}\na2a-gateway {env.gid}\n")
    env.list.write_text("a2a-gateway api-key\nmemory-delegation agent-seed\n")
    env.shared.write_text("a2a-gateway api-key memory-delegation\n")
    for each in (STEP, SHARED_STEP):
        assert env.run(each).returncode == 0
    secret = env.root / label
    before = secret.read_text()
    secret.chmod(0o640)
    secret.write_text(value)
    proc = env.run(step)
    assert proc.returncode == 3, proc.stderr
    assert reason.format(label) in proc.stderr and failed in proc.stderr
    assert secret.read_text() == value
    secret.unlink()
    for each in (STEP, SHARED_STEP):
        proc = env.run(each)
        assert proc.returncode == 0, proc.stderr
    assert (secret.read_text() == before) is (step is SHARED_STEP)


def test_init_keeps_a_seed_of_the_wrong_length(env):
    """init knows no secret's own form, so a cut-off seed passes it: memory-serve reports that
    one (test_without_a_usable_seed_memory_starts_and_delegation_stays_off)."""
    env.groups.write_text(f"memory-delegation {env.gid}\n")
    env.list.write_text("memory-delegation agent-seed\n")
    assert env.run(STEP).returncode == 0
    seed = env.root / "memory-delegation" / "agent-seed"
    cut = seed.read_text()[:20]
    seed.chmod(0o640)
    seed.write_text(cut)
    proc = env.run(STEP)
    assert proc.returncode == 0, proc.stderr
    assert "secret: kept memory-delegation/agent-seed" in proc.stderr and seed.read_text() == cut


@pytest.mark.parametrize("which", ["shared", "derived", "dirs"])
def test_healthcheck_fails_on_a_missing_or_malformed_table(env, which):
    assert env.run(STEP).returncode == 0
    table = getattr(env, which)
    table.unlink()
    proc = env.run(HEALTH)
    assert proc.returncode == 1 and f"{table} is missing or unreadable" in proc.stdout
    table.write_text({"derived": "postgres\n", "shared": "postgres superuser\n",
                      "dirs": "workspace extra\n"}[which])
    proc = env.run(HEALTH)
    assert proc.returncode == 1 and f"{table} has a malformed line" in proc.stdout


def test_healthcheck_checks_every_listed_secrets_directory(env):
    """Task 4.5: a directory of the secret-dirs table must be there, a directory and no link,
    mode 0750, with its service's group, like the directory of a generated secret."""
    env.dirs.write_text("workspace\n")
    assert env.run(STEP).returncode == 0
    proc = env.run(HEALTH)
    assert (proc.returncode, proc.stdout) == (
        1, "healthcheck: secrets directory workspace is missing\n")
    assert env.run(DIRS_STEP).returncode == 0
    ok = env.run(HEALTH)
    assert (ok.returncode, ok.stdout) == (0, "healthcheck: ok: 2 secrets in place\n"), ok.stderr
    d = env.root / "workspace"
    d.chmod(0o755)
    proc = env.run(HEALTH)
    assert (proc.returncode, proc.stdout) == (
        1, f"healthcheck: secrets directory workspace has mode drwxr-xr-x and group {env.gid}, "
           f"expected drwxr-x--- and {env.gid}\n")
    d.chmod(0o750)
    d.rmdir()
    d.symlink_to(env.root / "postgres")
    proc = env.run(HEALTH)
    assert (proc.returncode, proc.stdout) == (
        1, "healthcheck: secrets directory workspace is not a directory\n")


# --- 12-secret-dirs.sh (Task 4.5, M4 slice S10) ------------------------------------------


def test_dirs_step_makes_every_listed_directory_empty(env):
    env.dirs.write_text("# service\n\nworkspace\n  bphome  \n")
    first = env.run(DIRS_STEP)
    assert first.returncode == 0, first.stderr
    assert first.stdout == ""
    assert first.stderr.splitlines() == ["secret: directory workspace", "secret: directory bphome"]
    for svc in ("workspace", "bphome"):
        d = env.root / svc
        assert d.is_dir() and not d.is_symlink() and list(d.iterdir()) == []
        assert (stat.S_IMODE(d.stat().st_mode), d.stat().st_gid) == (0o750, env.gid)
    again = env.run(DIRS_STEP)
    assert (again.returncode, again.stderr) == (0, first.stderr)


def test_dirs_step_accepts_an_empty_table_and_makes_nothing(env):
    proc = env.run(DIRS_STEP)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    assert not any(env.root.iterdir())


@pytest.mark.parametrize("content, message", [
    (None, "secret-dirs table {table} is missing"),
    ("workspace extra\n", "malformed line 1"),
    ("# ok\nworkspace bphome\n", "malformed line 2"),
])
def test_dirs_step_refuses_a_bad_table(env, content, message):
    if content is None:
        env.dirs.unlink()
    else:
        env.dirs.write_text(content)
    proc = env.run(DIRS_STEP)
    assert proc.returncode == 2
    assert message.format(table=env.dirs) in proc.stderr
    assert not any(env.root.iterdir())


def test_dirs_step_stops_with_the_helper_code(env):
    env.dirs.write_text("ghost\nworkspace\n")
    proc = env.run(DIRS_STEP)
    assert proc.returncode == 2, proc.stderr
    assert "could not make the secrets directory of ghost (secret exited 2)" in proc.stderr
    assert not (env.root / "workspace").exists()


# --- 20-shared-secrets.sh -----------------------------------------------------------


def test_shared_step_copies_every_listed_secret_once(env):
    assert env.run(STEP).returncode == 0
    env.shared.write_text("# service name to-service\n\npostgres superuser bphome\n"
                          "  qdrant api-key bphome  \n")
    first = env.run(SHARED_STEP)
    assert first.returncode == 0, first.stderr
    assert first.stdout == ""
    assert first.stderr.splitlines() == [
        "secret: copied postgres/superuser to bphome/postgres-superuser",
        "secret: copied qdrant/api-key to bphome/qdrant-api-key"]
    for (svc, name) in (("postgres", "superuser"), ("qdrant", "api-key")):
        source = env.root / svc / name
        copy = env.root / "bphome" / f"{svc}-{name}"
        assert copy.read_text() == source.read_text()
        assert source.read_text() not in first.stdout + first.stderr
        assert stat.S_IMODE(copy.stat().st_mode) == 0o440
        assert copy.stat().st_gid == env.gid
    again = env.run(SHARED_STEP)
    assert again.returncode == 0, again.stderr
    assert again.stderr.splitlines() == ["secret: kept bphome/postgres-superuser",
                                         "secret: kept bphome/qdrant-api-key"]


def test_shared_step_accepts_an_empty_table(env):
    proc = env.run(SHARED_STEP)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


@pytest.mark.parametrize("content, message", [
    (None, "shared-secrets table {table} is missing"),
    ("postgres superuser\n", "malformed line 1"),
    ("# ok\npostgres superuser bphome extra\n", "malformed line 2"),
])
def test_shared_step_refuses_a_bad_table(env, content, message):
    if content is None:
        env.shared.unlink()
    else:
        env.shared.write_text(content)
    proc = env.run(SHARED_STEP)
    assert proc.returncode == 2
    assert message.format(table=env.shared) in proc.stderr
    assert not any(env.root.iterdir())


def test_shared_step_stops_with_the_helper_code(env):
    env.shared.write_text("postgres superuser bphome\nqdrant api-key bphome\n")
    proc = env.run(SHARED_STEP)
    assert proc.returncode == 4, proc.stderr
    assert "could not copy postgres/superuser to bphome (secret exited 4)" in proc.stderr
    assert not (env.root / "bphome").exists()


# --- 30-qdrant-token.sh and lib/qdrant-token ----------------------------------------


def b64decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def verify_token(token: str, key: str) -> dict:
    """The token's claims, after checking its header and its HS256 signature with ``key``."""
    head, body, sig = token.split(".")
    assert json.loads(b64decode(head)) == {"alg": "HS256", "typ": "JWT"}
    want = hmac.new(key.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    assert hmac.compare_digest(b64decode(sig), want), "the signature does not verify with the key"
    assert "=" not in token
    return json.loads(b64decode(body))


# The tokens lib/qdrant-token derives, in its order: the home app's light reads one
# collection (Task 1.7); memory's dashboard reads every collection and writes none (Task 2.2,
# M8 and M9: the derived read-only token instead of Qdrant's key).
TOKENS = (("bphome", {"access": [{"collection": "bp_health", "access": "r"}]}),
          ("memory-dashboard", {"access": "r"}))


def token_lines(verb: str) -> str:
    return "".join(f"secret: {verb} {service}/qdrant-token\n" for service, _ in TOKENS)


def test_token_step_derives_a_read_only_scoped_token(env):
    assert env.run(STEP).returncode == 0
    proc = env.run(TOKEN_STEP)
    assert (proc.returncode, proc.stdout) == (0, ""), proc.stderr
    assert proc.stderr == token_lines("stored")
    key = (env.root / "qdrant" / "api-key").read_text()
    for service, claims in TOKENS:
        path = env.root / service / "qdrant-token"
        token = path.read_text()
        # Read access only (one collection for bphome); no expiry (see lib/qdrant-token).
        assert verify_token(token, key) == claims, service
        assert key not in proc.stderr and token not in proc.stderr
        assert (stat.S_IMODE(path.stat().st_mode), path.stat().st_gid) == (0o440, env.gid)


def test_token_follows_the_key_and_a_rerun_keeps_it(env):
    assert env.run(STEP).returncode == 0
    assert env.run(TOKEN_STEP).returncode == 0
    path = env.root / "bphome" / "qdrant-token"
    first = path.read_text()
    again = env.run(TOKEN_STEP)
    assert (again.returncode, again.stderr) == (0, token_lines("kept"))
    assert path.read_text() == first
    key_file = env.root / "qdrant" / "api-key"
    key_file.chmod(0o640)
    key_file.write_text("K" * 43)
    key_file.chmod(0o440)
    rotated = env.run(TOKEN_STEP)
    assert (rotated.returncode, rotated.stderr) == (0, token_lines("replaced"))
    token = path.read_text()
    assert token != first
    assert verify_token(token, "K" * 43)["access"] == [{"collection": "bp_health", "access": "r"}]
    assert verify_token((env.root / "memory-dashboard" / "qdrant-token").read_text(),
                        "K" * 43) == {"access": "r"}


@pytest.mark.parametrize("key, code, message", [
    (None, 4, "secret qdrant/api-key is absent"),
    ("changeme", 3, "placeholder secret refused: qdrant/api-key"),
])
def test_token_step_refuses_an_absent_or_placeholder_key(env, key, code, message):
    if key is not None:
        (env.root / "qdrant").mkdir()
        (env.root / "qdrant" / "api-key").write_text(key)
        (env.root / "qdrant" / "api-key").chmod(0o640)  # the reader's rule (review 4)
    proc = env.run(TOKEN_STEP)
    assert proc.returncode == code, proc.stderr
    assert message in proc.stderr
    assert not (env.root / "bphome").exists()
    assert not (env.root / "memory-dashboard").exists()


def test_token_step_needs_its_python_and_script(env):
    env.pythons[TOKEN_STEP] = str(env.tmp / "no-python")
    proc = env.run(TOKEN_STEP)
    assert proc.returncode == 2 and "is missing or not executable" in proc.stderr
    env.pythons[TOKEN_STEP] = sys.executable
    env.libs["qdrant-token"] = env.tmp / "no-script"
    proc = env.run(TOKEN_STEP)
    assert proc.returncode == 2 and "is missing" in proc.stderr


def test_shipped_tables_name_the_bphome_credentials():
    """The copies and the derived token Task 1.7's probes read (plan Revision 6, calls 1 and 8),
    the project-state exporter's token, which Task 1.8's band sends, and (Task 2.5)
    metrics-engine's copy of the router token and bphome's copy of its API token."""
    def rows(name: str) -> list[list[str]]:
        return [line.split() for line in (ROOTFS / "etc" / name).read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
    assert rows("shared-secrets") == [["postgres", "bp-health", "bphome"],
                                      ["valkey", "health", "bphome"],
                                      ["project-state", "token", "bphome"],
                                      # Task 2.1, spec call 3: the store steps' copies.
                                      ["postgres", "superuser", "firststart"],
                                      ["postgres", "bp-health", "firststart"],
                                      ["qdrant", "api-key", "firststart"],
                                      # Task 2.7, plan Revision 8 call 5: a2a-gateway's audit
                                      # token, event-router's.
                                      ["event-router", "token", "a2a-gateway"],
                                      # The AAB release: the gateway's broker token.
                                      ["authz-broker", "pep-token", "a2a-gateway"],
                                      # Task 2.5: metrics-engine's pull of the routing log and
                                      # the System view's outcomes panel.
                                      ["event-router", "token", "metrics-engine"],
                                      ["metrics-engine", "api-token", "bphome"],
                                      # Task 2.2, M5: memory's Postgres password for step
                                      # 30-memory-postgres.
                                      ["memory", "pg-password", "firststart"],
                                      # Task 2.2, M4 and M6: memory's copy of Qdrant's key,
                                      # and the setup's two copies.
                                      ["qdrant", "api-key", "memory"],
                                      # Plan task G5: memory's calls through a2a-gateway.
                                      ["a2a-gateway", "api-key", "memory-delegation"],
                                      ["memory", "pg-password", "memory-setup"],
                                      ["qdrant", "api-key", "memory-setup"],
                                      # Task 2.2, M8, M9 and M11: the dashboard's two pools,
                                      # and its read token for the Memory panel.
                                      ["memory", "pg-password", "memory-dashboard"],
                                      # memory v3.3.0: the key of the audit log's
                                      # fingerprints, one for all its writers.
                                      ["memory", "audit-key", "memory-dashboard"],
                                      ["memory-dashboard", "read-token", "bphome"],
                                      # Task 3.4: the home app's copy of docs-portal's token,
                                      # which its /auth/docs-portal answer gives Caddy.
                                      ["docs-portal", "token", "bphome"],
                                      # W12: the copy of compliance's identity key, which
                                      # signs its /auth/compliance answer.
                                      ["compliance", "identity-key", "bphome"],
                                      # Its read-only summary token, for the figures.
                                      ["compliance", "summary-token", "bphome"],
                                      # F3: memory-mcp starts memory per session as role
                                      # memory (its two store copies), and the terminal holds
                                      # a copy of memory-mcp's token.
                                      ["memory", "pg-password", "memory-mcp"],
                                      ["qdrant", "api-key", "memory-mcp"],
                                      ["memory", "audit-key", "memory-mcp"],
                                      ["memory-mcp", "token", "workspace"],
                                      # v1.0.8: the passwords of agent-economics' two Postgres
                                      # roles for step 40-economics-postgres, its Valkey password,
                                      # event-router's token, and the terminal's copy of its
                                      # ingest token.
                                      ["agent-economics", "pg-password", "firststart"],
                                      ["economics-setup", "pg-password", "firststart"],
                                      ["valkey", "economics", "agent-economics"],
                                      ["event-router", "token", "agent-economics"],
                                      ["agent-economics", "ingest-token", "workspace"]]
    assert ["metrics-engine", "api-token"] in rows("secrets")
    assert ["project-state", "token"] in rows("secrets")
    # The Qdrant tokens step 30 derives (bphome's, Task 2.2 memory-dashboard's), then the two
    # tokens step 15 derives from compliance's seeds (Task 2.3, prefixed-secrets).
    assert rows("derived-secrets") == [[service, "qdrant-token"] for service, _ in TOKENS] + [
        ["compliance", "ingest-token"], ["compliance", "summary-token"]]
    # Task 4.5 (M4 slice S10): the terminal's secrets directory, which in release one holds
    # only the G4 canary (the secrets table).
    assert rows("secret-dirs") == [["workspace"]]
    assert ["workspace", "7014"] in rows("secret-groups")
    assert ["postgres", "bp-health"] in rows("secrets") and ["valkey", "health"] in rows("secrets")
    script = QDRANT_TOKEN.read_text()
    assert script.startswith("#!/usr/bin/python3 -I\n") and os.access(QDRANT_TOKEN, os.X_OK)
    assert re.search(r'^NAME = "qdrant-token"$', script, re.M)
    assert re.findall(r'^    \("([a-z-]+)", (\{.*\})\),$', script, re.M) == [
        (service, json.dumps(claims)) for service, claims in TOKENS]


@pytest.mark.parametrize("script", [RUNNER, HEALTH, STEP, DIRS_STEP, SHARED_STEP, TOKEN_STEP,
                                    PREFIX_STEP, QDRANT_STEP, QDRANT_CHECK, PG_STEP, PG_CHECK],
                         ids=lambda p: p.name)
def test_init_shell_scripts_are_posix_sh_and_clean_under_shellcheck(script):
    assert script.read_text().startswith("#!/bin/sh\n")
    assert os.access(script, os.X_OK)
    proc = subprocess.run(["shellcheck", "-s", "sh", str(script)], capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- the runner's stores mode (Task 2.1) ---------------------------------------------
#
# `init stores` runs /opt/bp/lib/firststart-stores/NN-<name>.sh once each: a step that
# exits 0 gets the marker <state>/firststart/<name>.done (temporary file in the same
# directory, flush, rename), and a marked step is skipped unless its NN-<name>.check
# exits non-zero. Every event is one line of <state>/firststart/log. Each test step
# appends a line to effects/<name> as its first action, so the effects directory records
# which steps really ran, independently of the runner's own log.

LOG_CAP = 256 * 1024
TIME = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
LOG_LINE = re.compile(rf"^{TIME} ([a-z0-9][a-z0-9-]*|-) "
                      r"(start|done|failed [0-9]+|skipped|stale|unknown-marker"
                      r"|check-timeout [0-9]+|check-error|unrecognised-markers [0-9]+)$")
MARK = re.compile(rf"^{TIME}\n$")


class Stores:
    """A store-step directory, a state directory and the effects record, for one test."""

    def __init__(self, env: Env):
        self.env = env
        self.dir = env.tmp / "firststart-stores"
        self.dir.mkdir()
        self.state = env.tmp / "state"
        self.state.mkdir()
        self.marks = self.state / "firststart"
        self.log = self.marks / "log"
        self.effects = env.tmp / "effects"
        self.effects.mkdir()
        env.extra.update(BP_FIRSTSTART_DIR=str(self.dir), BP_STATE_DIR=str(self.state))

    def step(self, file: str, body: str = "", check: str | None = None) -> None:
        name = file[3:-3]
        write_step(self.dir, file, f'echo run >> "{self.effects}/{name}"\n{body}')
        if check is not None:
            write_step(self.dir, file[:-3] + ".check", check)

    def runs(self, name: str) -> int:
        f = self.effects / name
        return len(f.read_text().splitlines()) if f.exists() else 0

    def marker(self, name: str) -> Path:
        return self.marks / f"{name}.done"

    def run(self) -> subprocess.CompletedProcess:
        return self.env.run(RUNNER, "stores")

    def run_bounded(self, timeout: float = 15) -> subprocess.CompletedProcess:
        """``run`` with a short limit: a runner that blocks fails the test instead of
        hanging it."""
        try:
            return self.env.run(RUNNER, "stores", timeout=timeout)
        except subprocess.TimeoutExpired:
            pytest.fail(f"init stores did not finish within {timeout} s")

    def events(self) -> list[tuple[str, str]]:
        """The log as (name, event) pairs; every line must have the logged shape."""
        if not self.log.exists():
            return []
        out = []
        for line in self.log.read_text().splitlines():
            m = LOG_LINE.match(line)
            assert m, f"malformed first-start log line {line!r}"
            out.append((m.group(1), m.group(2)))
        return out

    def hidden(self) -> list[str]:
        """Dot files in the marker directory (a temporary marker left behind)."""
        return sorted(p.name for p in self.marks.iterdir() if p.name.startswith("."))


@pytest.fixture
def stores(env) -> Stores:
    return Stores(env)


def test_stores_runs_each_step_once_and_skips_marked_steps(stores):
    stores.step("10-alpha.sh")
    stores.step("20-beta.sh")
    write_step(stores.dir, "README", f'echo never >> "{stores.effects}/readme"')
    first = stores.run()
    assert first.returncode == 0, first.stderr
    assert (stores.runs("alpha"), stores.runs("beta"), stores.runs("readme")) == (1, 1, 0)
    for name in ("alpha", "beta"):
        assert MARK.match(stores.marker(name).read_text()), name
    assert stores.events() == [("alpha", "start"), ("alpha", "done"),
                               ("beta", "start"), ("beta", "done")]
    # Task 8.1: a new install records its version after the store steps.
    assert first.stderr.splitlines()[-2:] == [
        "init: first start of the stores complete (2 steps: 2 run, 0 skipped)",
        "init: version 1.4.0 recorded (a new install or a restore: 0 migrations marked done "
        "without running)"]
    again = stores.run()
    assert again.returncode == 0, again.stderr
    assert (stores.runs("alpha"), stores.runs("beta")) == (1, 1)
    assert stores.events()[4:] == [("alpha", "skipped"), ("beta", "skipped")]
    assert again.stderr.splitlines()[-1] == \
        "init: first start of the stores complete (2 steps: 0 run, 2 skipped)"
    assert not (stores.marks / "log.1").exists()
    assert stores.hidden() == []


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def test_stores_markers_are_readable_by_the_front_door_and_nothing_else_is(stores):
    """Plan Revision 8, step A: the home app's container (bphome since Milestone 3, slice S1)
    mounts the marker directory read-only (a subpath of the
    state volume, whose root stays 0700) and lights first start from the markers, so the
    directory is 0755 and each marker 0644. The log, temporary files and check results keep
    the runner's umask 077."""
    stores.step("10-alpha.sh", check="exit 0")
    stores.step("20-beta.sh")
    stores.state.chmod(0o700)
    first = stores.run()
    assert first.returncode == 0, first.stderr
    assert mode(stores.state) == 0o700
    assert mode(stores.marks) == 0o755
    assert {p.name: mode(p) for p in stores.marks.iterdir()} == {
        "alpha.done": 0o644, "beta.done": 0o644, "log": 0o600}
    again = stores.run()
    assert again.returncode == 0, again.stderr
    assert stores.events()[-2:] == [("alpha", "skipped"), ("beta", "skipped")]
    assert {p.name: mode(p) for p in stores.marks.iterdir()} == {
        "alpha.done": 0o644, "beta.done": 0o644, "log": 0o600}


def test_stores_opens_up_markers_written_before_the_front_door_read_them(stores):
    """A state volume from before step A has a 0700 directory and 0600 markers. The next run
    (every `up` reruns firststart) makes them readable, whether or not the step has a check,
    without rerunning a step."""
    stores.step("10-alpha.sh", check="exit 0")
    stores.step("20-beta.sh")
    stores.marks.mkdir(mode=0o700)
    for name in ("alpha", "beta"):
        stores.marker(name).write_text("2026-11-15T00:00:00Z\n")
        stores.marker(name).chmod(0o600)
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert (stores.runs("alpha"), stores.runs("beta")) == (0, 0)
    assert mode(stores.marks) == 0o755
    assert (mode(stores.marker("alpha")), mode(stores.marker("beta"))) == (0o644, 0o644)


def test_stores_runner_killed_inside_a_step_leaves_no_marker(stores):
    """The kill nearest the marker that a test can place without hooking the runner: the
    runner is SIGKILLed from the step's last line, with the step's work done. No marker
    (nor any final name) exists, at the step's end or after the kill; the later step has
    not run. The next run redoes the step in full and its marker is complete. What a kill
    during the marker's own write leaves (temporary files, no final name) is covered by
    test_stores_leftover_temporary_markers_never_count_and_are_cleaned."""
    gate = stores.env.tmp / "kill-the-runner"
    gate.touch()
    at_end = stores.env.tmp / "at-step-end"
    stores.step("10-alpha.sh",
                f'ls -a "{stores.marks}" > "{at_end}"\n'
                f'if [ -e "{gate}" ]; then kill -KILL "$PPID"; sleep 5; fi')
    stores.step("20-beta.sh")
    killed = stores.run()
    assert killed.returncode == -9, (killed.returncode, killed.stderr)
    assert "alpha.done" not in at_end.read_text().split(), "marked before the step ended"
    assert stores.runs("alpha") == 1 and stores.runs("beta") == 0
    assert not stores.marker("alpha").exists()
    assert stores.events() == [("alpha", "start")]
    gate.unlink()
    rerun = stores.run()
    assert rerun.returncode == 0, rerun.stderr
    assert (stores.runs("alpha"), stores.runs("beta")) == (2, 1)
    assert MARK.match(stores.marker("alpha").read_text()), "the marker is not complete"
    assert stores.hidden() == []


def test_stores_leftover_temporary_markers_never_count_and_are_cleaned(stores):
    """What a run killed while writing a marker can leave: temporary files, empty or with
    partial content, and no final name. They are never taken for a marker (the step still
    runs), the next run removes them, and the final marker it writes is complete."""
    stores.step("10-alpha.sh")
    stores.marks.mkdir()
    (stores.marks / ".alpha.done.tmp.12345").write_text("2026-")
    (stores.marks / ".alpha.done.tmp.999").write_text("")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert stores.runs("alpha") == 1, "a temporary file was taken for the marker"
    assert MARK.match(stores.marker("alpha").read_text())
    assert stores.hidden() == [], "a leftover temporary marker was not cleaned"
    assert stores.events() == [("alpha", "start"), ("alpha", "done")]


def test_stores_leftover_write_probes_and_check_results_are_cleaned(stores):
    """What a run killed between creating its write probe (or a check's result file) and
    removing it leaves: the next run removes those too, so kills never accumulate files in
    the state volume."""
    stores.step("10-alpha.sh")
    stores.marks.mkdir()
    (stores.marks / ".probe.4242").write_text("")
    (stores.marks / ".check-result.4242").write_text("exit 0\n")
    (stores.marks / ".check-result.4242.tmp").write_text("exit")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert stores.hidden() == [], "a leftover probe or check result was not cleaned"
    assert stores.events() == [("alpha", "start"), ("alpha", "done")]


def test_stores_failing_step_stops_the_run_and_is_not_marked(stores):
    gate = stores.env.tmp / "beta-fails"
    gate.touch()
    stores.step("10-alpha.sh")
    stores.step("20-beta.sh", f'if [ -e "{gate}" ]; then exit 7; fi')
    stores.step("30-gamma.sh")
    proc = stores.run()
    assert proc.returncode == 7
    assert "20-beta.sh failed with exit code 7; first start stopped" in proc.stderr
    assert (stores.runs("alpha"), stores.runs("beta"), stores.runs("gamma")) == (1, 1, 0)
    assert stores.marker("alpha").exists() and not stores.marker("beta").exists()
    assert stores.events() == [("alpha", "start"), ("alpha", "done"), ("beta", "start"),
                               ("beta", "failed 7")]
    gate.unlink()
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert (stores.runs("alpha"), stores.runs("beta"), stores.runs("gamma")) == (1, 2, 1)
    assert stores.events()[4:] == [("alpha", "skipped"), ("beta", "start"), ("beta", "done"),
                                   ("gamma", "start"), ("gamma", "done")]


def test_stores_stale_marker_with_a_failing_check_reruns_the_step(stores):
    ok = stores.env.tmp / "store-ok"
    fail = stores.env.tmp / "alpha-fails"
    stores.step("10-alpha.sh", f'if [ -e "{fail}" ]; then exit 4; fi',
                check=f'echo checked >> "{stores.effects}/alpha-check"\n[ -e "{ok}" ]')
    stores.step("20-beta.sh")
    # No marker yet: the step runs and the check is not consulted.
    assert stores.run().returncode == 0
    assert (stores.runs("alpha"), stores.runs("alpha-check")) == (1, 0)
    # A marker and a passing check: skipped.
    ok.touch()
    assert stores.run().returncode == 0
    assert (stores.runs("alpha"), stores.runs("alpha-check")) == (1, 1)
    # A marker and a failing check (the store lost what the step made): stale, rerun, marked.
    ok.unlink()
    stores.marker("alpha").write_text("old\n")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert (stores.runs("alpha"), stores.runs("alpha-check"), stores.runs("beta")) == (2, 2, 1)
    assert MARK.match(stores.marker("alpha").read_text()), "the stale marker was not replaced"
    assert stores.events()[-4:] == [("alpha", "stale"), ("alpha", "start"), ("alpha", "done"),
                                    ("beta", "skipped")]
    # A stale step whose rerun fails is left unmarked, so the next start tries again.
    fail.touch()
    proc = stores.run()
    assert proc.returncode == 4
    assert not stores.marker("alpha").exists(), "a failed rerun left the step marked done"
    assert stores.events()[-3:] == [("alpha", "stale"), ("alpha", "start"), ("alpha", "failed 4")]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_stores_check_that_never_returns_is_killed_and_keeps_the_marker(stores):
    """Review S1 finding 2: a .check that never returns is killed, with its children, after
    BP_CHECK_TIMEOUT seconds; that is a runner error (exit 6, logged "check-timeout"), the
    marker is kept and the step is not rerun, and no later step runs."""
    pids = stores.env.tmp / "check-pids"
    stores.step("10-alpha.sh", check=(
        f'echo $$ >> "{pids}"\n'
        f"/bin/sh -c 'echo $$ >> \"{pids}\"; while :; do :; done' &\n"
        "while :; do :; done"))
    stores.step("20-beta.sh")
    stores.marks.mkdir()
    stores.marker("alpha").write_text("2026-01-01T00:00:00Z\n")
    stores.env.extra["BP_CHECK_TIMEOUT"] = "2"
    started = time.monotonic()
    left: list[int] = []
    try:
        proc = stores.run_bounded(timeout=20)
        elapsed = time.monotonic() - started
    finally:
        found = [int(p) for p in pids.read_text().split()] if pids.exists() else []
        deadline = time.monotonic() + 3
        while any(alive(p) for p in found) and time.monotonic() < deadline:
            time.sleep(0.1)
        left = [p for p in found if alive(p)]
        for p in left:
            os.kill(p, signal.SIGKILL)
    assert len(found) == 2, f"the check and its child did not both start: {found}"
    assert left == [], f"the check or its child was left running: {left}"
    assert proc.returncode == 6, (proc.returncode, proc.stderr)
    assert "check of 10-alpha.sh did not finish within 2 s" in proc.stderr
    assert elapsed < 15, elapsed
    assert stores.marker("alpha").read_text() == "2026-01-01T00:00:00Z\n", "the marker changed"
    assert (stores.runs("alpha"), stores.runs("beta")) == (0, 0)
    assert stores.events() == [("alpha", "check-timeout 2")]


def test_stores_check_timeout_kills_a_detached_grandchild(stores):
    """Review S1 finding 2, loop 2: the time limit kills the check's whole process group,
    including a grandchild the check detached (its parent exits, so it is no longer the
    check's child and pgrep -P cannot find it). The grandchild writes a heartbeat; once
    the runner has returned, the heartbeat must stop."""
    beat = stores.env.tmp / "heartbeat"
    pidfile = stores.env.tmp / "grandchild-pid"
    stores.step("10-alpha.sh", check=(
        f"( /bin/sh -c 'echo $$ > \"{pidfile}\"; while :; do echo beat >> \"{beat}\"; "
        f"sleep 0.2; done' & )\n"
        "while :; do :; done"))
    stores.marks.mkdir()
    stores.marker("alpha").write_text("2026-01-01T00:00:00Z\n")
    stores.env.extra["BP_CHECK_TIMEOUT"] = "2"
    try:
        proc = stores.run_bounded(timeout=20)
        size = beat.stat().st_size if beat.exists() else 0
        time.sleep(1.2)
        after = beat.stat().st_size if beat.exists() else 0
    finally:
        pid = int(pidfile.read_text()) if pidfile.exists() and pidfile.read_text().strip() else 0
        survived = bool(pid) and alive(pid)
        if survived:
            os.kill(pid, signal.SIGKILL)
    assert pid, "the detached grandchild never started"
    assert size > 0, "the grandchild never wrote its heartbeat"
    assert after == size and not survived, "the detached grandchild survived the time limit"
    assert proc.returncode == 6, (proc.returncode, proc.stderr)
    assert stores.marker("alpha").read_text() == "2026-01-01T00:00:00Z\n"
    assert stores.runs("alpha") == 0
    assert stores.events() == [("alpha", "check-timeout 2")]


def test_stores_check_that_cannot_be_bounded_fails_closed(stores):
    """Without the means to bound a check (here: no supervisor script), the runner stops at
    once with exit 6, keeps the marker and does not run the step: it never runs a check it
    cannot stop. Task 8.1: with no interpreter at all, the version comparison, which comes
    first, stops it already (exit 7), with nothing run either."""
    stores.step("10-alpha.sh", check="exit 0")
    stores.marks.mkdir()
    stores.marker("alpha").write_text("2026-01-01T00:00:00Z\n")
    stores.env.extra["BP_RUN_BOUNDED"] = str(stores.env.tmp / "no-run-bounded")
    proc = stores.run_bounded()
    assert proc.returncode == 6, (proc.returncode, proc.stderr)
    assert "cannot run the check of 10-alpha.sh under its time limit" in proc.stderr
    assert stores.marker("alpha").read_text() == "2026-01-01T00:00:00Z\n"
    assert stores.runs("alpha") == 0
    del stores.env.extra["BP_RUN_BOUNDED"]
    stores.env.extra["BP_PYTHON"] = str(stores.env.tmp / "no-python")
    proc = stores.run_bounded()
    assert proc.returncode == 7, (proc.returncode, proc.stderr)
    assert "cannot compare the data's version with the image's" in proc.stderr
    assert stores.marker("alpha").read_text() == "2026-01-01T00:00:00Z\n"
    assert stores.runs("alpha") == 0


def test_stores_check_that_returns_in_time_is_unaffected_by_the_limit(stores):
    stores.step("10-alpha.sh", check="sleep 1; exit 0")
    stores.marks.mkdir()
    stores.marker("alpha").write_text("2026-01-01T00:00:00Z\n")
    stores.env.extra["BP_CHECK_TIMEOUT"] = "5"
    proc = stores.run_bounded()
    assert proc.returncode == 0, proc.stderr
    assert stores.events() == [("alpha", "skipped")]


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", " 3"])
def test_stores_refuses_a_bad_check_timeout(stores, value):
    stores.step("10-alpha.sh")
    stores.env.extra["BP_CHECK_TIMEOUT"] = value
    proc = stores.run_bounded()
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    assert "BP_CHECK_TIMEOUT must be a whole number of seconds from 1" in proc.stderr
    assert stores.runs("alpha") == 0


def test_stores_unknown_marker_is_logged_once_per_run_and_kept(stores):
    stores.step("10-alpha.sh")
    stores.marks.mkdir()
    stores.marker("retired").write_text("2026-01-01T00:00:00Z\n")
    for n in (1, 2):
        proc = stores.run()
        assert proc.returncode == 0, proc.stderr
        assert "unknown marker retired.done (no such store step); kept" in proc.stderr
        assert stores.events().count(("retired", "unknown-marker")) == n
    assert stores.marker("retired").read_text() == "2026-01-01T00:00:00Z\n"
    assert stores.runs("alpha") == 1


def test_stores_unknown_marker_with_a_hostile_name_is_counted_not_copied(stores):
    """Review S1 finding 3: a marker whose name is not a store-step name (here one that
    carries a newline and a forged log line, and one with a space and a capital) is never
    written to the log or stderr verbatim: one fixed line counts them. A well-formed
    unknown name is still logged by name. Every file is kept."""
    stores.step("10-alpha.sh")
    stores.marks.mkdir()
    forged = "x\n2026-01-01T00:00:00Z forged unknown-marker"
    hostile = [f"{forged}.done", "Bad Name.done"]
    for n in hostile:
        (stores.marks / n).write_text("2026-01-01T00:00:00Z\n")
    stores.marker("retired").write_text("2026-01-01T00:00:00Z\n")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    text = stores.log.read_text()
    assert "forged" not in text and "Bad" not in text, text
    assert "forged" not in proc.stderr and "Bad" not in proc.stderr, proc.stderr
    assert stores.events() == [("retired", "unknown-marker"), ("-", "unrecognised-markers 2"),
                               ("alpha", "start"), ("alpha", "done")]
    assert "2 marker files whose names are not store-step names; kept" in proc.stderr
    for n in hostile + ["retired.done"]:
        assert (stores.marks / n).exists(), n


def test_stores_renumbered_step_keeps_its_marker(stores):
    """The marker is keyed by the name without NN-, so renumbering does not rerun a step."""
    stores.step("10-alpha.sh")
    assert stores.run().returncode == 0
    (stores.dir / "10-alpha.sh").rename(stores.dir / "40-alpha.sh")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert stores.runs("alpha") == 1
    assert stores.events()[-1] == ("alpha", "skipped")


@pytest.mark.parametrize("files, message", [
    (("10-alpha.sh", "05-beta.sh", "20-alpha.sh"),
     "duplicate store step name alpha (10-alpha.sh and 20-alpha.sh)"),
    (("10-alpha.sh", "20-Bad.sh"), "invalid store step name in 20-Bad.sh"),
    (("10-alpha.sh", "20-.sh"), "invalid store step name in 20-.sh"),
])
def test_stores_refuses_bad_step_names_before_anything_runs(stores, files, message):
    for f in files:
        write_step(stores.dir, f, f'echo run >> "{stores.effects}/{f}"')
    proc = stores.run()
    assert proc.returncode == 2, proc.stderr
    assert message in proc.stderr
    assert list(stores.effects.iterdir()) == [], "a step ran before the refusal"
    assert list(stores.state.iterdir()) == [], "the state directory was written"


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes a read-only directory")
@pytest.mark.parametrize("how", ["state-read-only", "marks-read-only", "log-read-only",
                                 "state-missing", "state-is-a-link", "marks-is-a-file"])
def test_stores_unwritable_state_exits_5_before_any_step(stores, how):
    stores.step("10-alpha.sh")
    if how == "state-read-only":
        stores.state.chmod(0o500)
    elif how == "marks-read-only":
        stores.marks.mkdir()
        stores.marks.chmod(0o500)
    elif how == "log-read-only":
        stores.marks.mkdir()
        stores.log.write_text("")
        stores.log.chmod(0o400)
    elif how == "state-missing":
        stores.state.rmdir()
    elif how == "state-is-a-link":
        real = stores.env.tmp / "elsewhere"
        stores.state.rename(real)
        stores.state.symlink_to(real)
    elif how == "marks-is-a-file":
        stores.marks.write_text("")
    try:
        proc = stores.run()
    finally:
        for p in (stores.state, stores.marks):
            if p.is_dir() and not p.is_symlink():
                p.chmod(0o700)
    assert proc.returncode == 5, (proc.returncode, proc.stderr)
    assert "init: state directory" in proc.stderr or "init: cannot write" in proc.stderr, \
        proc.stderr
    assert stores.runs("alpha") == 0, "a step ran without a writable state directory"


def test_stores_log_is_rotated_once_past_256_kib(stores):
    stores.step("10-alpha.sh")
    stores.marks.mkdir()
    full = "x" * (LOG_CAP - 1) + "\n"
    stores.log.write_text(full)
    (stores.marks / "log.1").write_text("older\n")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    # Exactly 256 KiB is not past the cap, so "start" is appended to it. That append takes
    # it past the cap, so "done" goes to a new log and the old one replaces the older log.1.
    rotated = (stores.marks / "log.1").read_text()
    assert rotated.startswith(full) and "older" not in rotated
    assert re.fullmatch(rf"{TIME} alpha start\n", rotated[len(full):])
    assert stores.events() == [("alpha", "done")]
    assert sorted(p.name for p in stores.marks.iterdir()) == ["alpha.done", "log", "log.1"]


@pytest.mark.parametrize("how", ["log1-link-to-outside-dir", "log1-directory", "log-fifo",
                                 "log-directory", "log1-link-to-file"])
def test_stores_refuses_a_log_that_is_not_a_regular_file(stores, how):
    """Review S1 finding 1: log and log.1 must each be absent or a regular file that is not a
    link. Anything else exits 5 before any step, writes nothing outside the state directory,
    and never blocks (a FIFO at log would block the append)."""
    stores.step("10-alpha.sh")
    stores.marks.mkdir()
    outside = stores.env.tmp / "outside"
    outside.mkdir()
    full = "x" * LOG_CAP + "x\n"  # past the cap, so a rotation is due
    if how == "log1-link-to-outside-dir":
        stores.log.write_text(full)
        (stores.marks / "log.1").symlink_to(outside)
    elif how == "log1-directory":
        stores.log.write_text(full)
        (stores.marks / "log.1").mkdir()
    elif how == "log-fifo":
        os.mkfifo(stores.log)
    elif how == "log-directory":
        stores.log.mkdir()
    elif how == "log1-link-to-file":
        stores.log.write_text(full)
        (outside / "file").write_text("outside\n")
        (stores.marks / "log.1").symlink_to(outside / "file")
    proc = stores.run_bounded()
    assert proc.returncode == 5, (proc.returncode, proc.stderr)
    assert re.search(r"init: first-start log \S+/log(\.1)? is not a regular file", proc.stderr), \
        proc.stderr
    assert stores.runs("alpha") == 0, "a step ran with a hostile log in place"
    assert sorted(p.name for p in outside.iterdir()) == ([] if how != "log1-link-to-file"
                                                         else ["file"])
    if how == "log1-link-to-file":
        assert (outside / "file").read_text() == "outside\n"
    if how in ("log1-link-to-outside-dir", "log1-directory", "log1-link-to-file"):
        assert stores.log.read_text() == full, "the log was moved or written"


def test_stores_rotation_removes_an_accepted_old_log1_first(stores):
    """A regular old log.1 is removed and the log renamed onto the free name."""
    stores.step("10-alpha.sh")
    stores.marks.mkdir()
    full = "x" * LOG_CAP + "x\n"
    stores.log.write_text(full)
    (stores.marks / "log.1").write_text("older\n")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert (stores.marks / "log.1").read_text() == full
    assert stores.events() == [("alpha", "start"), ("alpha", "done")]


def test_stores_empty_or_absent_step_directory(stores):
    """No store step means nothing to do (exit 0); an unknown marker is still reported. A
    directory named by BP_FIRSTSTART_DIR that does not exist is an error, as in the default
    mode; the image's own default directory may be absent (no store step shipped)."""
    stores.marks.mkdir()
    stores.marker("retired").write_text("2026-01-01T00:00:00Z\n")
    proc = stores.run()
    assert proc.returncode == 0, proc.stderr
    assert "init: first start of the stores complete (0 steps: 0 run, 0 skipped)" in \
        proc.stderr.splitlines()
    assert stores.events() == [("retired", "unknown-marker")]
    stores.env.extra["BP_FIRSTSTART_DIR"] = str(stores.env.tmp / "absent")
    proc = stores.run()
    assert proc.returncode == 2 and "is missing" in proc.stderr
    if not Path("/opt/bp/lib/firststart-stores").exists():
        del stores.env.extra["BP_FIRSTSTART_DIR"]
        proc = stores.run()
        assert proc.returncode == 0, proc.stderr
        assert "(0 steps: 0 run, 0 skipped)" in proc.stderr


def test_default_mode_ignores_markers_and_writes_no_state(env, steps):
    """The four shipped steps run on every start (call 4): the default mode never skips a
    step, never consults a marker and never writes the state directory, even when one is
    named."""
    state = env.tmp / "state"
    (state / "firststart").mkdir(parents=True)
    (state / "firststart" / "a.done").write_text("2026-01-01T00:00:00Z\n")
    env.extra["BP_STATE_DIR"] = str(state)
    log = env.tmp / "log"
    write_step(steps, "10-a.sh", f"echo a >> {log}")
    for _ in range(2):
        proc = env.run(RUNNER)
        assert proc.returncode == 0, proc.stderr
    assert log.read_text().split() == ["a", "a"]
    assert sorted(p.name for p in (state / "firststart").iterdir()) == ["a.done"]


# --- 20-qdrant-health-collection (Task 2.1, spec calls 9 and 16) ----------------------
#
# The step makes sure Qdrant has the collection bp_health, which the home app's read-only
# token is scoped to: GET, and on 404 a PUT with the API key; 409 ("already exists", which
# Qdrant also answers when the parameters differ: measured 2026-11-15) is success. Its
# check is GET 200 only. A fake Qdrant on loopback answers from a script per request.
# The shipped helper has no endpoint override (review of S3, finding 2): it always talks
# to qdrant:6333. The tests reach the fake through a copy of the helper, written here,
# whose one ENDPOINT line names the fake; the wrapper's test copy runs it (its SCRIPT=
# line, Task 2.10 review 1). The image never ships such a copy.

COLLECTION_PATH = "/collections/bp_health"
COLLECTION_BODY = {"vectors": {"size": 1, "distance": "Dot"}}


class FakeQdrant:
    """HTTP on 127.0.0.1: ``answers`` maps a method to the statuses it answers, in turn
    (the last one repeats); every request is recorded with its headers and body."""

    def __init__(self, answers: dict[str, list[int]]):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.requests: list[dict] = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                fake.requests.append({"method": self.command, "path": self.path,
                                      "headers": dict(self.headers.items()), "body": body})
                queue = fake.answers.get(self.command) or [405]
                status = queue.pop(0) if len(queue) > 1 else queue[0]
                data = json.dumps({"status": "ok" if status < 300 else {"error": "x"}}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_PUT = do_DELETE = do_POST = _answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def calls(self) -> list[tuple[str, str]]:
        return [(r["method"], r["path"]) for r in self.requests]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def qdrant_key(env) -> str:
    """firststart's copy of Qdrant's key, in the test's secrets root."""
    value = "EXAMPLEqdrantkey" + "x" * 27
    (env.root / "firststart").mkdir()
    (env.root / "firststart" / "qdrant-api-key").write_text(value)
    (env.root / "firststart" / "qdrant-api-key").chmod(0o640)  # the reader's rule (review 4)
    return value


SHIPPED_QDRANT_ENDPOINT = 'ENDPOINT = ("qdrant", 6333)\n'
SHIPPED_PG_ENDPOINT = 'ENDPOINT = ("postgres", 5432)\n'


def helper_pointed_at(dest: Path, port: int) -> Path:
    """A test copy of the shipped Qdrant helper whose ENDPOINT is the fake on loopback."""
    text = QDRANT_COLLECTION.read_text()
    assert text.count(SHIPPED_QDRANT_ENDPOINT) == 1, "the helper's fixed endpoint line moved"
    dest.write_text(text.replace(SHIPPED_QDRANT_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n'))
    dest.chmod(0o755)
    return dest


@pytest.fixture
def qdrant(env):
    servers: list[FakeQdrant] = []

    def start(answers: dict[str, list[int]]) -> FakeQdrant:
        fake = FakeQdrant(answers)
        servers.append(fake)
        copy = helper_pointed_at(env.tmp / f"qdrant-collection-{fake.port}", fake.port)
        env.libs["qdrant-collection"] = copy
        return fake

    yield start
    for fake in servers:
        fake.close()


def test_qdrant_step_creates_the_collection_when_absent(env, qdrant, qdrant_key):
    fake = qdrant({"GET": [404], "PUT": [200]})
    proc = env.run(QDRANT_STEP)
    assert proc.returncode == 0, proc.stderr
    assert fake.calls() == [("GET", COLLECTION_PATH), ("PUT", COLLECTION_PATH)]
    for r in fake.requests:
        assert r["headers"].get("api-key") == qdrant_key
    put = fake.requests[1]
    assert json.loads(put["body"]) == COLLECTION_BODY
    assert put["headers"].get("Content-Type") == "application/json"
    assert proc.stderr.splitlines() == ["qdrant-collection: created bp_health"]
    assert qdrant_key not in proc.stdout + proc.stderr


@pytest.mark.parametrize("answers, message", [
    ({"GET": [200]}, "qdrant-collection: bp_health exists"),
    ({"GET": [404], "PUT": [409]}, "qdrant-collection: bp_health already exists"),
])
def test_qdrant_step_accepts_an_existing_collection(env, qdrant, qdrant_key, answers, message):
    fake = qdrant(answers)
    proc = env.run(QDRANT_STEP)
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr.splitlines() == [message]
    assert ("DELETE", COLLECTION_PATH) not in fake.calls()
    assert len(fake.calls()) == (1 if answers == {"GET": [200]} else 2)


@pytest.mark.parametrize("answers, message", [
    ({"GET": [401]}, "GET /collections/bp_health answered 401"),
    ({"GET": [500]}, "GET /collections/bp_health answered 500"),
    ({"GET": [404], "PUT": [403]}, "PUT /collections/bp_health answered 403"),
    ({"GET": [404], "PUT": [500]}, "PUT /collections/bp_health answered 500"),
])
def test_qdrant_step_fails_on_any_other_answer(env, qdrant, qdrant_key, answers, message):
    qdrant(answers)
    proc = env.run(QDRANT_STEP)
    assert proc.returncode == 1, proc.stderr
    assert message in proc.stderr
    assert qdrant_key not in proc.stdout + proc.stderr


def test_qdrant_step_fails_when_qdrant_cannot_be_reached(env, qdrant, qdrant_key):
    fake = qdrant({"GET": [200]})
    port = fake.port
    fake.close()
    proc = env.run(QDRANT_STEP, timeout=30)
    assert proc.returncode == 1, proc.stderr
    assert f"qdrant-collection: cannot reach Qdrant at 127.0.0.1:{port}" in proc.stderr


def test_qdrant_step_needs_the_key_and_sends_nothing_without_it(env, qdrant):
    fake = qdrant({"GET": [404], "PUT": [200]})
    proc = env.run(QDRANT_STEP)
    assert proc.returncode == 4, proc.stderr
    assert "secret firststart/qdrant-api-key is absent" in proc.stderr
    assert fake.calls() == []


@pytest.mark.parametrize("script", [QDRANT_STEP, QDRANT_CHECK], ids=lambda p: p.suffix)
def test_qdrant_shipped_helper_ignores_endpoint_variables(env, qdrant_key, script):
    """Review of S3, finding 2 (MEDIUM): the shipped helper sends the API key only to
    qdrant:6333. BP_QDRANT_HOST and BP_QDRANT_PORT pointing at a listener on loopback
    (here the fake, ready to record the key) change nothing: the fake gets no request and
    the helper reports qdrant:6333 (unreachable on this host)."""
    fake = FakeQdrant({"GET": [404], "PUT": [200]})
    env.extra.update(BP_QDRANT_HOST="127.0.0.1", BP_QDRANT_PORT=str(fake.port))
    try:
        proc = env.run(script, timeout=60)
    finally:
        fake.close()
    assert fake.calls() == [], "the key went to an endpoint the environment chose"
    assert proc.returncode == 1, (proc.returncode, proc.stderr)
    assert "cannot reach Qdrant at qdrant:6333" in proc.stderr
    assert qdrant_key not in proc.stdout + proc.stderr


@pytest.mark.parametrize("helper, endpoint", [(QDRANT_COLLECTION, SHIPPED_QDRANT_ENDPOINT),
                                              (PG_ROLE, SHIPPED_PG_ENDPOINT)],
                         ids=["qdrant", "postgres"])
def test_store_helpers_have_a_fixed_endpoint_and_read_only_bp_secret(helper, endpoint):
    """Finding 2: the endpoint is one constant line, and the only variable either shipped
    helper reads is BP_SECRET (the secret helper's path): nothing in the environment
    selects where a credential goes."""
    text = helper.read_text()
    assert text.count(endpoint) == 1
    assert re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text) == ["BP_SECRET"]
    assert "getenv" not in text and "os.environ[" not in text
    for name in ("BP_QDRANT_HOST", "BP_QDRANT_PORT", "BP_POSTGRES_HOST", "BP_POSTGRES_PORT"):
        assert name not in text


@pytest.mark.parametrize("answers, code", [({"GET": [200]}, 0), ({"GET": [404]}, 1),
                                           ({"GET": [403]}, 1)])
def test_qdrant_check_is_get_200_only(env, qdrant, qdrant_key, answers, code):
    fake = qdrant(answers)
    proc = env.run(QDRANT_CHECK)
    assert proc.returncode == code, proc.stderr
    assert fake.calls() == [("GET", COLLECTION_PATH)], "the check changed something"
    assert qdrant_key not in proc.stdout + proc.stderr


def test_qdrant_step_through_the_runner_once_skipped_then_stale(env, qdrant, qdrant_key):
    """The shipped step and check under `init stores`: created and marked; skipped while
    the collection is there; stale and created again when it is gone (a replaced volume)."""
    steps = env.tmp / "steps"
    steps.mkdir()
    state = env.tmp / "state"
    state.mkdir()
    env.extra.update(BP_FIRSTSTART_DIR=str(steps), BP_STATE_DIR=str(state))
    fake = qdrant({"GET": [404], "PUT": [200]})
    for f in (QDRANT_STEP, QDRANT_CHECK):  # after the fake: the copies run its helper
        env.wrapper(f, steps / f.name)
    first = env.run(RUNNER, "stores")
    assert first.returncode == 0, first.stderr
    assert fake.calls() == [("GET", COLLECTION_PATH), ("PUT", COLLECTION_PATH)]
    assert (state / "firststart" / "qdrant-health-collection.done").is_file()
    fake.answers["GET"] = [200]
    again = env.run(RUNNER, "stores")
    assert again.returncode == 0, again.stderr
    assert "20-qdrant-health-collection.sh skipped (marked done)" in again.stderr
    assert fake.calls()[2:] == [("GET", COLLECTION_PATH)]
    fake.answers["GET"] = [404]
    fake.answers["PUT"] = [200]
    stale = env.run(RUNNER, "stores")
    assert stale.returncode == 0, stale.stderr
    assert "is marked done but its check exited 1; running it again" in stale.stderr
    assert fake.calls()[3:] == [("GET", COLLECTION_PATH), ("GET", COLLECTION_PATH),
                                ("PUT", COLLECTION_PATH)]
    assert qdrant_key not in first.stderr + again.stderr + stale.stderr


# --- 10-postgres-health-role (Task 2.1, spec calls 9 and 18) ---------------------------
#
# The step reconciles the home app's probe-only role bp_health: created if missing, its
# attributes and password set to the stored probe password if present, with the one
# attribute clause the initdb step in compose.yaml also uses. The helper runs in the
# image's pg8000 venv; here it is loaded in-process and pg8000's Connection is replaced
# by a recording fake (the real server is the container tests' job).

PG_SUPERUSER = "EXAMPLEsuperuser" + "s" * 27
PG_PROBE = "EXAMPLEprobe-pw_" + "p" * 27
COMPOSE_CLAUSE = re.compile(r"CREATE ROLE bp_health (.+?) PASSWORD '%s'")
# What CLAUSE means in pg_roles, written out here independently of the helper.
CLAUSE_ATTRIBUTES = {"rolcanlogin": True, "rolsuper": False, "rolcreatedb": False,
                     "rolcreaterole": False, "rolinherit": False, "rolreplication": False,
                     "rolbypassrls": False, "rolconnlimit": 4}
CLAUSE_ROW = list(CLAUSE_ATTRIBUTES.values())
# Every statement logger a superuser session can turn off (review of S3, finding 3),
# written out here independently of the helper, in the order the step sets them.
LOGGING_OFF = ["SET log_statement = 'none'", "SET log_min_error_statement = 'panic'",
               "SET log_min_duration_statement = '-1'", "SET log_min_duration_sample = '-1'",
               "SET log_statement_sample_rate = '0'", "SET log_transaction_sample_rate = '0'",
               "SET log_duration = 'off'"]
LOGGING_SHOW = ["SHOW " + s.split()[1] for s in LOGGING_OFF]
ROLE_LOOKUP = "SELECT 1 FROM pg_roles WHERE rolname = 'bp_health'"
VERIFIER = re.compile(r"SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+")


def scram_login(verifier: str, password: str) -> None:
    """A full SCRAM-SHA-256 exchange (scramp, the library pg8000 logs in with) between a
    client holding ``password`` and a server holding only ``verifier``; raises
    scramp.ScramException when they do not match."""
    import base64

    import scramp
    m = re.fullmatch(r"SCRAM-SHA-256\$(\d+):([^$]+)\$([^:]+):(.+)", verifier)
    assert m, verifier
    info = (base64.b64decode(m[2]), base64.b64decode(m[3]), base64.b64decode(m[4]), int(m[1]))
    server = scramp.ScramMechanism("SCRAM-SHA-256").make_server(lambda _user: info)
    client = scramp.ScramClient(["SCRAM-SHA-256"], "bp_health", password)
    server.set_client_first(client.get_client_first())
    client.set_server_first(server.get_server_first())
    server.set_client_final(client.get_client_final())
    client.set_server_final(server.get_server_final())


def role_statement(conn, verb: str) -> str:
    (sql,) = [s for s in conn.statements if s.startswith(f"{verb} ROLE")]
    return sql


def load_pg_role():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("pg_health_role_under_test", str(PG_ROLE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FakePgConnection:
    """Stands in for pg8000.native.Connection: records the connection and every statement;
    ``exists`` is the answer to the role lookup; ``fail`` maps a statement prefix to the
    exception it raises."""
    instances: list["FakePgConnection"] = []
    exists = False
    fail: dict[str, Exception] = {}
    connect_error: Exception | None = None
    # bp_health's pg_roles row as the check reads it (None: no row), and its memberships
    # as [granted role, grantor] rows.
    role_row: list | None = None
    memberships: list[list[str]] = []
    # Session settings: a SET is remembered and SHOW answers it, unless the name is in
    # ``ignored`` (the server keeps its own value, "on-at-the-server"); ``optional`` are
    # the module settings (auto_explain, pg_stat_statements) the server has loaded.
    ignored: set[str] = set()
    optional: list[str] = []

    def __init__(self, **kwargs):
        if FakePgConnection.connect_error is not None:
            raise FakePgConnection.connect_error
        self.kwargs = kwargs
        self.statements: list[str] = []
        self.settings: dict[str, str] = {}
        self.closed = False
        FakePgConnection.instances.append(self)

    def run(self, sql, **params):
        assert not params, "a statement took bound parameters"
        self.statements.append(sql)
        for prefix, exc in FakePgConnection.fail.items():
            if sql.startswith(prefix):
                raise exc
        set_ = re.fullmatch(r"SET ([a-z_.]+) = '([^']*)'", sql)
        if set_:
            if set_.group(1) not in FakePgConnection.ignored:
                self.settings[set_.group(1)] = set_.group(2)
            return None
        show = re.fullmatch(r"SHOW ([a-z_.]+)", sql)
        if show:
            return [[self.settings.get(show.group(1), "on-at-the-server")]]
        if sql.startswith("SELECT name FROM pg_settings"):
            return [[n] for n in FakePgConnection.optional]
        if sql.startswith("SELECT 1 FROM pg_roles"):
            return [[1]] if FakePgConnection.exists else []
        if sql.startswith("SELECT rolcanlogin"):
            row = FakePgConnection.role_row
            return [list(row)] if row is not None else []
        if sql.startswith("SELECT r.rolname"):
            return [list(m) for m in FakePgConnection.memberships]
        if sql == "SELECT 1":
            return [[1]]
        return None

    def close(self):
        self.closed = True


@pytest.fixture
def pg(tmp_path, monkeypatch):
    """The helper module with a fake pg8000 Connection, the real secret helper over a test
    secrets root holding firststart's two copies, and a record of the helper's calls."""
    import pg8000.exceptions
    root = tmp_path / "secrets"
    (root / "firststart").mkdir(parents=True)
    (root / "firststart" / "postgres-superuser").write_text(PG_SUPERUSER)
    (root / "firststart" / "postgres-bp-health").write_text(PG_PROBE)
    for name in ("postgres-superuser", "postgres-bp-health"):  # the reader's rule (review 4)
        (root / "firststart" / name).chmod(0o640)
    calls = tmp_path / "helper-calls"
    wrapper = tmp_path / "secret-wrapper"
    wrapper.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\nexec /bin/sh "{SECRET}" "$@"\n')
    wrapper.chmod(0o755)
    for k in [k for k in os.environ if k.startswith("BP_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("BP_SECRET", str(wrapper))
    monkeypatch.setenv("BP_SECRETS_DIR", str(root))
    monkeypatch.setenv("BP_PLACEHOLDERS", str(PLACEHOLDERS))
    module = load_pg_role()
    FakePgConnection.instances = []
    FakePgConnection.exists = False
    FakePgConnection.fail = {}
    FakePgConnection.connect_error = None
    FakePgConnection.role_row = list(CLAUSE_ROW)
    FakePgConnection.memberships = []
    FakePgConnection.ignored = set()
    FakePgConnection.optional = []
    monkeypatch.setattr(module, "Connection", FakePgConnection)
    module.calls_file = calls
    module.root = root
    module.exceptions = pg8000.exceptions
    return module


def helper_calls(pg) -> list[str]:
    return pg.calls_file.read_text().splitlines() if pg.calls_file.exists() else []


def test_pg_role_clause_is_the_initdb_steps_clause(pg):
    """Spec call 18: the initdb step in compose.yaml stays; its attribute clause, the CREATE
    path and the ALTER path are one and the same."""
    found = COMPOSE_CLAUSE.findall((REPO_ROOT / "compose.yaml").read_text())
    assert len(found) == 1, found
    assert pg.CLAUSE == found[0]
    v = pg.scram_verifier(PG_PROBE)
    assert pg.create_sql(v) == f"CREATE ROLE bp_health {found[0]} PASSWORD '{v}'"
    assert pg.alter_sql(v) == f"ALTER ROLE bp_health {found[0]} PASSWORD '{v}'"


@pytest.mark.parametrize("bad", ["it's", "a b", "semi;colon", "back\\slash", "x\"y", ""])
def test_pg_role_verifier_refuses_a_password_that_is_not_base64url(pg, bad):
    with pytest.raises(ValueError):
        pg.scram_verifier(bad)


@pytest.mark.parametrize("value", [PG_PROBE, "SCRAM-SHA-256$4096:x'y$a:b", "md5abc", ""])
def test_pg_role_statements_take_only_a_scram_verifier(pg, value):
    """Review of S3, finding 3: a role statement can only carry a SCRAM-SHA-256 verifier,
    never a plaintext password, so no server log, statistics view or error can hold it."""
    for build in (pg.create_sql, pg.alter_sql):
        with pytest.raises(ValueError):
            build(value)


def test_pg_role_verifier_is_postgres_scram_and_logs_in(pg):
    """The verifier is Postgres's SCRAM-SHA-256 format (4096 iterations, a fresh 16-byte
    salt each time), equal to scramp's for the same salt, and a client with the probe
    password completes a SCRAM exchange against it; one with another password does not."""
    import base64

    import scramp
    salt = bytes(range(16))
    v = pg.scram_verifier(PG_PROBE, salt=salt)
    _, stored, server, n = scramp.ScramMechanism("SCRAM-SHA-256").make_auth_info(
        PG_PROBE, iteration_count=4096, salt=salt)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    assert v == f"SCRAM-SHA-256${n}:{b64(salt)}${b64(stored)}:{b64(server)}"
    fresh = pg.scram_verifier(PG_PROBE)
    assert VERIFIER.fullmatch(fresh) and fresh != pg.scram_verifier(PG_PROBE)
    assert len(base64.b64decode(fresh.split("$")[1].split(":")[1])) == 16
    scram_login(fresh, PG_PROBE)
    with pytest.raises(scramp.ScramException):
        scram_login(fresh, "EXAMPLEnot-the-probe-password")


def test_pg_role_creates_a_missing_role_with_logging_off_first(pg, capsys):
    assert pg.main([]) == 0
    (conn,) = FakePgConnection.instances
    assert conn.kwargs["user"] == "postgres" and conn.kwargs["password"] == PG_SUPERUSER
    assert conn.kwargs["host"] == "postgres" and conn.kwargs["port"] == 5432
    assert conn.kwargs["database"] == "postgres"
    lookup = conn.statements.index(ROLE_LOOKUP)
    assert conn.statements[:lookup] == LOGGING_OFF + [pg.OPTIONAL_SQL] + LOGGING_SHOW
    create = role_statement(conn, "CREATE")
    assert conn.statements[lookup + 1:] == [create, pg.MEMBERSHIPS_SQL]
    assert re.fullmatch(rf"CREATE ROLE bp_health {re.escape(pg.CLAUSE)} PASSWORD "
                        rf"'({VERIFIER.pattern})'", create)
    scram_login(create.split("'")[1], PG_PROBE)
    assert not [s for s in conn.statements if PG_PROBE in s], "a statement held the password"
    assert conn.closed
    err = capsys.readouterr().err
    assert err.splitlines() == ["pg-health-role: created bp_health"]
    assert PG_PROBE not in err and PG_SUPERUSER not in err
    assert PG_PROBE not in os.environ.values() and PG_SUPERUSER not in os.environ.values()
    assert helper_calls(pg) == ["firststart postgres-superuser", "firststart postgres-bp-health"]


def test_pg_role_alters_an_existing_role(pg, capsys):
    FakePgConnection.exists = True
    assert pg.main([]) == 0
    (conn,) = FakePgConnection.instances
    alter = role_statement(conn, "ALTER")
    assert conn.statements[conn.statements.index(ROLE_LOOKUP) + 1:] == [alter, pg.MEMBERSHIPS_SQL]
    scram_login(alter.split("'")[1], PG_PROBE)
    assert not [s for s in conn.statements if PG_PROBE in s]
    assert capsys.readouterr().err.splitlines() == ["pg-health-role: updated bp_health"]


def test_pg_role_falls_back_to_alter_when_create_races(pg, capsys):
    FakePgConnection.fail = {"CREATE ROLE": pg.exceptions.DatabaseError(
        {"S": "ERROR", "C": "42710", "M": 'role "bp_health" already exists'})}
    assert pg.main([]) == 0
    (conn,) = FakePgConnection.instances
    create, alter = role_statement(conn, "CREATE"), role_statement(conn, "ALTER")
    assert conn.statements[conn.statements.index(ROLE_LOOKUP) + 1:] == [
        create, alter, pg.MEMBERSHIPS_SQL]
    assert capsys.readouterr().err.splitlines() == ["pg-health-role: updated bp_health"]


@pytest.mark.parametrize("setting", [s.split()[1] for s in LOGGING_OFF])
def test_pg_role_sends_no_role_statement_unless_every_logger_is_off(pg, capsys, setting):
    """Review of S3, finding 3 (MEDIUM): log_statement and log_min_error_statement are not
    the only statement loggers. The step turns off every one a superuser session can,
    checks each with SHOW, and sends no role statement when any did not take effect."""
    FakePgConnection.exists = True
    FakePgConnection.ignored = {setting}
    assert pg.main([]) == 1
    (conn,) = FakePgConnection.instances
    assert not [s for s in conn.statements if " ROLE " in f" {s} "], conn.statements
    assert ROLE_LOOKUP not in conn.statements
    err = capsys.readouterr().err
    assert f"statement logging is still on ({setting}); the password was not sent" in err
    assert conn.closed


def test_pg_role_turns_off_the_module_loggers_it_finds(pg, capsys):
    """auto_explain and pg_stat_statements, when the server has loaded them, are turned off
    and checked too; when it has not, they are not touched (their settings do not exist)."""
    FakePgConnection.optional = ["auto_explain.log_min_duration",
                                 "pg_stat_statements.track_utility"]
    assert pg.main([]) == 0
    (conn,) = FakePgConnection.instances
    lookup = conn.statements.index(ROLE_LOOKUP)
    assert conn.statements[:lookup] == LOGGING_OFF + [
        pg.OPTIONAL_SQL, "SET auto_explain.log_min_duration = '-1'",
        "SET pg_stat_statements.track_utility = 'off'"] + LOGGING_SHOW + [
        "SHOW auto_explain.log_min_duration", "SHOW pg_stat_statements.track_utility"]
    assert pg.OPTIONAL_SQL == ("SELECT name FROM pg_settings WHERE name IN "
                               "('auto_explain.log_min_duration', "
                               "'pg_stat_statements.track_utility') ORDER BY 1")
    FakePgConnection.instances = []
    FakePgConnection.ignored = {"auto_explain.log_min_duration"}
    assert pg.main([]) == 1
    assert "statement logging is still on (auto_explain.log_min_duration)" in \
        capsys.readouterr().err


def test_pg_role_refuses_a_probe_password_that_is_not_base64url(pg, capsys):
    (pg.root / "firststart" / "postgres-bp-health").write_text("EXAMPLE'quote" + "q" * 30)
    assert pg.main([]) == 3
    assert FakePgConnection.instances == [], "it connected with a password it must refuse"
    err = capsys.readouterr().err
    assert "the probe password is not base64url" in err and "EXAMPLE'quote" not in err


@pytest.mark.parametrize("argv", [[], ["--check"]])
def test_pg_role_ignores_endpoint_variables(pg, monkeypatch, argv):
    """Review of S3, finding 2 (MEDIUM): the superuser and probe passwords go only to
    postgres:5432; BP_POSTGRES_HOST and BP_POSTGRES_PORT change nothing."""
    monkeypatch.setenv("BP_POSTGRES_HOST", "127.0.0.1")
    monkeypatch.setenv("BP_POSTGRES_PORT", "6543")
    pg.main(argv)
    assert FakePgConnection.instances, "it never connected"
    for conn in FakePgConnection.instances:
        assert (conn.kwargs["host"], conn.kwargs["port"]) == ("postgres", 5432)


def test_pg_role_reports_failures_without_any_secret(pg, capsys):
    FakePgConnection.fail = {"ALTER ROLE": pg.exceptions.DatabaseError(
        {"S": "ERROR", "C": "42501", "M": f"permission denied near '{PG_PROBE}'"})}
    FakePgConnection.exists = True
    assert pg.main([]) == 1
    err = capsys.readouterr().err
    assert "pg-health-role: Postgres refused the role step: SQLSTATE 42501" in err
    assert PG_PROBE not in err and "permission denied" not in err, \
        "the server's message (which can quote the statement) reached the output"
    assert FakePgConnection.instances[0].closed
    FakePgConnection.instances = []
    FakePgConnection.fail = {}
    FakePgConnection.connect_error = pg.exceptions.InterfaceError(
        f"Can't create a connection to host postgres {PG_SUPERUSER}")
    assert pg.main([]) == 1
    err = capsys.readouterr().err
    assert "pg-health-role: cannot reach Postgres at postgres:5432: InterfaceError" in err
    assert PG_SUPERUSER not in err


def test_pg_role_without_its_secrets_exits_with_the_helpers_code(pg, capsys):
    (pg.root / "firststart" / "postgres-superuser").unlink()
    assert pg.main([]) == 4
    assert FakePgConnection.instances == []
    assert "secret firststart/postgres-superuser is absent" in capsys.readouterr().err


def test_pg_role_check_logs_in_as_bp_health(pg, capsys):
    """The check: the role logs in with the probe password and its own pg_roles row and
    memberships are exactly CLAUSE. It never reads the superuser password and changes
    nothing."""
    assert pg.main(["--check"]) == 0
    (conn,) = FakePgConnection.instances
    assert conn.kwargs["user"] == "bp_health" and conn.kwargs["password"] == PG_PROBE
    assert conn.statements == [pg.ATTRIBUTES_SQL, pg.MEMBERSHIPS_SQL]
    assert pg.ATTRIBUTES_SQL == ("SELECT " + ", ".join(CLAUSE_ATTRIBUTES)
                                 + " FROM pg_roles WHERE rolname = current_user")
    assert helper_calls(pg) == ["firststart postgres-bp-health"]
    FakePgConnection.instances = []
    FakePgConnection.connect_error = pg.exceptions.DatabaseError(
        {"S": "FATAL", "C": "28P01", "M": 'password authentication failed for user "bp_health"'})
    assert pg.main(["--check"]) == 1
    assert "SQLSTATE 28P01" in capsys.readouterr().err


def test_pg_role_clause_attributes_are_parsed_from_the_clause(pg):
    """Review of S3, finding 4: the check's expected attributes come from CLAUSE itself, the
    one source; a token it does not know, or an attribute CLAUSE leaves out, is an error."""
    assert pg.expected_attributes() == CLAUSE_ATTRIBUTES
    assert list(pg.expected_attributes()) == list(CLAUSE_ATTRIBUTES)
    for bad in (pg.CLAUSE + " VALID UNTIL 'infinity'", pg.CLAUSE.replace("NOINHERIT ", ""),
                pg.CLAUSE.replace("LIMIT 4", "LIMIT four")):
        with pytest.raises(ValueError):
            pg.expected_attributes(bad)


@pytest.mark.parametrize("column, value", [
    ("rolsuper", True), ("rolcreatedb", True), ("rolcreaterole", True), ("rolinherit", True),
    ("rolreplication", True), ("rolbypassrls", True), ("rolconnlimit", -1),
    ("rolconnlimit", 5)])
def test_pg_role_check_fails_on_drift_from_the_clause(pg, capsys, column, value):
    """Review of S3, finding 4 (MEDIUM): a bp_health that gained an attribute or lost its
    connection limit still logs in, but the check exits 1 and names what drifted, so the
    marker goes stale and the step reconciles the role."""
    row = dict(CLAUSE_ATTRIBUTES, **{column: value})
    FakePgConnection.role_row = list(row.values())
    assert pg.main(["--check"]) == 1
    err = capsys.readouterr().err
    assert f"bp_health has drifted from its clause: {column}" in err
    assert PG_PROBE not in err


def test_pg_role_check_fails_without_its_row_or_with_a_membership(pg, capsys):
    FakePgConnection.role_row = None
    assert pg.main(["--check"]) == 1
    assert "bp_health has no pg_roles row" in capsys.readouterr().err
    FakePgConnection.role_row = list(CLAUSE_ROW)
    FakePgConnection.memberships = [["pg_read_all_data", "postgres"]]
    assert pg.main(["--check"]) == 1
    assert "bp_health is a member of 1 other role" in capsys.readouterr().err


def test_pg_role_step_revokes_every_membership(pg, capsys):
    """CLAUSE grants no role, so the step removes any membership bp_health has gained
    (each from its own grantor), quoting the names as identifiers."""
    FakePgConnection.exists = True
    FakePgConnection.memberships = [["pg_read_all_data", "postgres"], ['we"ird', "admin"]]
    assert pg.main([]) == 0
    (conn,) = FakePgConnection.instances
    tail = conn.statements[conn.statements.index(pg.MEMBERSHIPS_SQL):]
    assert tail == [pg.MEMBERSHIPS_SQL,
                    'REVOKE "pg_read_all_data" FROM bp_health GRANTED BY "postgres"',
                    'REVOKE "we""ird" FROM bp_health GRANTED BY "admin"']
    assert capsys.readouterr().err.splitlines() == ["pg-health-role: updated bp_health"]


def test_pg_role_refuses_unknown_arguments(pg):
    assert pg.main(["--drop"]) == 2
    assert FakePgConnection.instances == []


@pytest.mark.parametrize("script", [PG_STEP, PG_CHECK], ids=lambda p: p.suffix)
def test_pg_step_wrappers_need_the_venv_interpreter(env, script):
    env.pythons[script] = str(env.tmp / "no-venv-python")
    proc = env.run(script)
    assert proc.returncode == 2
    assert "is missing or not executable" in proc.stderr


@pytest.mark.parametrize("script, args", [(PG_STEP, ""), (PG_CHECK, " --check")],
                         ids=["sh", "check"])
def test_pg_step_wrappers_exec_the_helper_in_the_venv(script, args):
    text = script.read_text()
    assert "\nPYTHON=/opt/bp/venv/bin/python3\n" in text
    assert "\nSCRIPT=/opt/bp/lib/pg-health-role\n" in text
    assert f'exec "$PYTHON" -I "$SCRIPT"{args} </dev/null' in text


# --- Task 2.10 review 1: no variable selects the code a step runs with a key --------------

FIRSTSTART_FILES = sorted(p for d in (ROOTFS / "lib").glob("firststart*") for p in d.iterdir())
CODE_VARIABLES = ("BP_PYTHON", "BP_PK_COLLECTION", "BP_QDRANT_TOKEN", "BP_QDRANT_COLLECTION",
                  "BP_PG_PYTHON", "BP_PG_ROLE")


@pytest.mark.parametrize("path", FIRSTSTART_FILES, ids=lambda p: p.name)
def test_no_first_start_file_lets_the_environment_choose_its_code(path):
    """Every first-start step and check names its interpreter and script as absolute
    constants; none reads a variable for either (BP_SECRET, the secret helper's root, is the
    stack's own mechanism and out of this rule)."""
    text = path.read_text()
    for line in text.splitlines():
        if line.startswith(("PYTHON=", "SCRIPT=")):
            assert re.fullmatch(r"(PYTHON|SCRIPT)=/[A-Za-z0-9/._-]+", line), (path.name, line)
    for name in CODE_VARIABLES:
        assert f"${{{name}" not in text and f"${name}" not in text, (path.name, name)


@pytest.mark.parametrize("script", sorted(WRAPPERS), ids=lambda p: p.name)
def test_a_shipped_wrapper_ignores_variables_that_name_code(env, script):
    """Behaviour: variables that once chose the interpreter and the script, pointed at a
    planted script that records it ran, change nothing. The shipped wrapper looks for its
    own constants (absent on this host: exit 2) and the planted script never runs."""
    ran = env.tmp / "planted-ran"
    planted = env.tmp / "planted.py"
    planted.write_text(f"open({str(ran)!r}, 'w').write('ran')\n")
    env.extra.update({name: str(planted if name not in ("BP_PYTHON", "BP_PG_PYTHON")
                                else sys.executable) for name in CODE_VARIABLES})
    proc = subprocess.run([env.shell, str(script)], env=env.environ(), capture_output=True,
                          text=True, timeout=60)
    assert not ran.exists(), "a variable chose the code the step ran"
    assert proc.returncode == 2, (proc.returncode, proc.stderr)


# --- 15-prefixed-secrets.sh (Task 2.3) ------------------------------------------------
#
# A service that reads a token in its own format, "<prefix>_<43 base64url characters>"
# (bpcd: bpci_ ingest, bpcr_ read-only summary), gets it from a generated seed in its own
# directory: the step stores <service>/<name> as "<prefix>_" and the seed, with the same
# group, mode and keep or replace rules as every derived secret (secret --put).


def prefixed_env(env: Env) -> None:
    env.groups.write_text(env.groups.read_text() + f"compliance {env.gid}\n")
    env.list.write_text("compliance ingest-seed\ncompliance summary-seed\n")
    env.prefixed.write_text("# service name from-name prefix\n"
                            "compliance ingest-token ingest-seed bpci\n"
                            "  compliance summary-token summary-seed bpcr  \n")
    assert env.run(STEP).returncode == 0


def test_prefixed_step_stores_prefix_and_seed_and_a_rerun_keeps_it(env):
    prefixed_env(env)
    proc = env.run(PREFIX_STEP)
    assert (proc.returncode, proc.stdout) == (0, ""), proc.stderr
    assert proc.stderr.splitlines() == ["secret: stored compliance/ingest-token",
                                        "secret: stored compliance/summary-token"]
    for name, seed, prefix in (("ingest-token", "ingest-seed", "bpci"),
                               ("summary-token", "summary-seed", "bpcr")):
        value = (env.root / "compliance" / seed).read_text()
        path = env.root / "compliance" / name
        token = path.read_text()
        # bpcd's token file format: the prefix, "_" and 43 base64url characters, no newline.
        assert token == f"{prefix}_{value}" and re.fullmatch(rf"{prefix}_[A-Za-z0-9_-]{{43}}", token)
        assert (stat.S_IMODE(path.stat().st_mode), path.stat().st_gid) == (0o440, env.gid)
        assert value not in proc.stderr and token not in proc.stderr
    again = env.run(PREFIX_STEP)
    assert again.stderr.splitlines() == ["secret: kept compliance/ingest-token",
                                         "secret: kept compliance/summary-token"]
    # A rotated seed gives a new token file on the next start. This step checks only the
    # file: for the ingest token that is no rotation, since bpcd cannot revoke the token
    # it registered; compliance-init refuses the new one (exit 6, release one does not
    # support it), pinned in tests/unit/test_compliance_runtime.py and
    # tests/container/test_compliance.py.
    seed = env.root / "compliance" / "ingest-seed"
    seed.chmod(0o640)
    seed.write_text("S" * 43)
    seed.chmod(0o440)
    rotated = env.run(PREFIX_STEP)
    assert rotated.stderr.splitlines()[0] == "secret: replaced compliance/ingest-token"
    assert (env.root / "compliance" / "ingest-token").read_text() == "bpci_" + "S" * 43


def test_prefixed_step_runs_in_order_with_the_real_steps_and_the_healthcheck_checks_it(env):
    """The runner runs it after 10-secrets.sh (which makes the seeds) and before
    20-shared-secrets.sh (which may copy a token); the init healthcheck checks each token
    as a derived secret (derived-secrets)."""
    prefixed_env(env)
    env.derived.write_text("compliance ingest-token\ncompliance summary-token\n")
    names = sorted(p.name for p in (ROOTFS / "lib" / "firststart").iterdir())
    assert names.index("10-secrets.sh") < names.index(PREFIX_STEP.name) < names.index(
        "20-shared-secrets.sh")
    for step in (STEP, PREFIX_STEP, SHARED_STEP):
        assert env.run(step).returncode == 0, step.name
    ok = env.run(HEALTH)
    assert (ok.returncode, ok.stdout) == (0, "healthcheck: ok: 4 secrets in place\n"), ok.stderr
    (env.root / "compliance" / "summary-token").unlink()
    proc = env.run(HEALTH)
    assert proc.returncode == 1 and "compliance/summary-token is not usable" in proc.stdout


def test_prefixed_step_accepts_an_empty_table(env):
    proc = env.run(PREFIX_STEP)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


@pytest.mark.parametrize("content, code, message", [
    (None, 2, "prefixed-secrets table {table} is missing"),
    ("compliance ingest-token ingest-seed\n", 2, "malformed line 1"),
    ("compliance ingest-token ingest-seed bpci extra\n", 2, "malformed line 1"),
    ("compliance ingest-token ingest-seed BPCI\n", 2, "malformed line 1"),
    ("compliance ingest-token ingest-seed bp_ci\n", 2, "malformed line 1"),
    ("compliance ingest-token ingest-token bpci\n", 2, "malformed line 1"),
    ("compliance ingest-token ingest-seed bpci\ncompliance x\n", 2, "malformed line 2"),
    ("compliance ingest-token absent-seed bpci\n", 4, "secret compliance/absent-seed is absent"),
], ids=["missing", "three-fields", "five-fields", "upper-prefix", "prefix-underscore",
        "name-is-seed", "second-line-bad", "absent-seed"])
def test_prefixed_step_refuses_a_bad_row_or_an_absent_seed(env, content, code, message):
    """A malformed table is refused whole, before any token is stored."""
    prefixed_env(env)
    if content is None:
        env.prefixed.unlink()
    else:
        env.prefixed.write_text(content)
    proc = env.run(PREFIX_STEP)
    assert proc.returncode == code, proc.stderr
    assert message.format(table=env.prefixed) in proc.stderr
    assert not (env.root / "compliance" / "ingest-token").exists()


def test_prefixed_step_refuses_a_placeholder_or_linked_seed(env):
    prefixed_env(env)
    seed = env.root / "compliance" / "ingest-seed"
    seed.chmod(0o640)
    seed.write_text("changeme")
    proc = env.run(PREFIX_STEP)
    assert proc.returncode == 3 and "placeholder secret refused: compliance/ingest-seed" in proc.stderr
    assert not (env.root / "compliance" / "ingest-token").exists()
    seed.unlink()
    seed.symlink_to(env.root / "compliance" / "summary-seed")
    proc = env.run(PREFIX_STEP)
    assert proc.returncode == 5, proc.stderr
    assert not (env.root / "compliance" / "ingest-token").exists()


def test_prefixed_step_hands_the_seed_to_the_helper_by_stdin_only():
    """The seed is read into a shell variable and piped to secret --put by printf, a shell
    builtin: neither the seed nor the token reaches an argv or the environment. The table
    is read on its own descriptor, so the helper's stdin is never the table."""
    text = PREFIX_STEP.read_text()
    assert 'seed=$("$SECRET" "$1" "$3" </dev/null)' in text
    assert "printf '%s_%s\\n' \"$4\" \"$seed\" | \"$SECRET\" --put \"$1\" \"$2\"" in text
    assert "export seed" not in text and "env " not in text
    assert text.count('done 3< "$TABLE"') == 2


def test_shipped_prefixed_table_names_bpcd_s_two_tokens():
    """Task 2.3: bpcd's token files carry its own prefixes (bpci_ an ingest token for the
    default project, bpcr_ the read-only summary token), each derived from a generated seed
    in compliance's own directory, and each is a derived secret the healthcheck checks."""
    def rows(name: str) -> list[list[str]]:
        return [line.split() for line in (ROOTFS / "etc" / name).read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
    assert rows("prefixed-secrets") == [["compliance", "ingest-token", "ingest-seed", "bpci"],
                                        ["compliance", "summary-token", "summary-seed", "bpcr"]]
    for service, name, seed, _ in rows("prefixed-secrets"):
        assert [service, seed] in rows("secrets")
        assert [service, name] in rows("derived-secrets")
