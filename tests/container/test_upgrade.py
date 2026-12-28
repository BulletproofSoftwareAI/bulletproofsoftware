"""Plan Task 8.1 in the real stack: upgrades, a failed migration, and a refused downgrade.

There is no previous release tag yet. "Previous" here is the same tree built with an older
BP_VERSION, 0.0.0-0.prev: a pre-release whose first identifier is numeric, so it sorts below
dev.env's 0.0.0-dev and below any release version such as 1.0.0, the version under test when
build/release.sh runs this suite (semantic-version precedence; "0.0.0-prev" would sort above
0.0.0-dev, because "prev" comes after "dev" as text). Only the init image is built again
(``previous_image``, once per module, from the build cache of the development build):
/opt/bp/etc/version of the init image is the one version every Task 8.1 check reads (init,
firststart and the pre-upgrade one-shots all run it). Switching a stack between the two is
switching BP_INIT_IMAGE, with `docker compose down` (volumes kept) in between, as an owner
stops the old release and starts the new one.

The upgrade itself is the owner's command (docs/backup.md, "Upgrades"):
docker compose --profile upgrade up -d (Stack.upgrade). The failed-migration test injects
test-only migrations into the state volume and points firststart at them with
BP_MIGRATIONS_DIR in an override of its own, which also holds the switch that makes one
fail (TEST_UPGRADE_FAIL): outside the data, as an owner's fix comes in a new image, since
any change to the state volume after the backup's record makes that backup stale; the
image ships no migration (Task 8.1).
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tarfile

import compression.zstd as zstd
import pytest

from compose_harness import (PROJECT_LABEL, REPO_ROOT, HarnessError, dev_images, down_args,
                             images_under_test, up_args, version_under_test)

PREV_VERSION = "0.0.0-0.prev"
PREV_TAG = "test-prev"
ARCHIVE = f"pre-upgrade-{PREV_VERSION}.tar.zst"
UPGRADE = "docker compose --env-file images.lock --profile upgrade up -d"
DOWN = "docker compose --env-file images.lock down"
UPGRADE_LOGS = "docker compose --env-file images.lock --profile upgrade logs pre-upgrade"
RESTORE_STORES = "docker compose --env-file images.lock --profile tools run --rm restore-stores"
# The services that wait for firststart (compose.yaml): nothing of them starts while first
# start has not succeeded.
AFTER_FIRSTSTART = ("memory-setup", "memory", "memory-dashboard", "memory-mcp",
                    "economics-setup", "agent-economics")

# Run in a throwaway init container as 7000 with the state volume at /mnt/volume
# (Stack.read_volume): the data's version, the pre-upgrade records, the migrations'
# markers, and the test migrations' witness. No secret is in this volume.
READ_STATE = r"""
import json, os
root = "/mnt/volume"
def text(path):
    return open(path).read() if os.path.exists(path) else None
def names(path, suffix=""):
    return sorted(n for n in os.listdir(path) if n.endswith(suffix)) if os.path.isdir(path) else []
pre = os.path.join(root, "pre-upgrade")
print(json.dumps({
    "version": text(os.path.join(root, "version")),
    "pre-upgrade": {n: text(os.path.join(pre, n)) for n in names(pre)},
    "markers": names(os.path.join(root, "migrations"), ".done"),
    "witness": (text(os.path.join(root, "test-witness")) or "").splitlines()}))
"""

# The same container, any volume: every entry, the root included, with its mode, owner and
# modification time in nanoseconds and, for a file, its size and SHA-256 (review 1 of Task
# 8.1, finding 8: a rewrite with the same bytes changes the time). Only hashes leave the
# container, never what a file holds.
HASH_VOLUME = r"""
import hashlib, json, os, stat
root = "/mnt/volume"
out = {}
def entry(path):
    info = os.lstat(path)
    found = [oct(info.st_mode), info.st_uid, info.st_gid, info.st_mtime_ns]
    if stat.S_ISREG(info.st_mode):
        with open(path, "rb") as f:
            found += [info.st_size, hashlib.sha256(f.read()).hexdigest()]
    return found
out["."] = entry(root)
for folder, dirs, files in os.walk(root):
    for name in sorted(dirs + files):
        path = os.path.join(folder, name)
        out[os.path.relpath(path, root)] = entry(path)
print(json.dumps(out, sort_keys=True))
"""
# Run inside restore-store-steps (review round 2 of the Task 8.1 follow-ups, the High
# finding): what it sees of the backups volume. Its mount of the open restore's id, which
# must hold the id alone and refuse a write, and anything anywhere in its file system that
# is an archive or of an unpacked restore (.restore, its secrets part init/, its record).
# Only names and the id (a SHA-256) leave the container.
STORE_STEPS_VIEW = r"""
import json, os
out = {"id": sorted(os.listdir("/restore-id"))}
with open("/restore-id/sha256") as f:
    out["sha256"] = f.read().strip()
try:
    open("/restore-id/x", "w").close()
    out["writable"] = True
except OSError:
    out["writable"] = False
out["backups"] = sorted(os.listdir("/backups")) if os.path.isdir("/backups") else None
found = []
for folder, dirs, names in os.walk("/", onerror=lambda e: None):
    if folder in ("/proc", "/sys", "/dev"):
        dirs[:] = []
        continue
    for name in dirs + names:
        if name.endswith(".tar.zst") or name in (".restore", "verified", "archive.sha256") \
                or (name == "init" and folder.endswith(".restore")):
            found.append(os.path.join(folder, name))
out["found"] = sorted(found)
print(json.dumps(out))
"""
VOLUME_OWNERS_TABLE = (REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
                       / "volume-owners")
# What may start on older data before its backup (tests/unit/test_compose_config.py,
# BEFORE_THE_GATE): the two stores that backup reads, after pre-init, which runs no step.
EARLY_STORES = {"postgres": "postgres-data", "qdrant": "qdrant-data"}
# Services with no volume, which the gate leaves alone (test_compose_config.py's gate test
# covers every service that mounts a volume): egress (Task 4.10, merged from main) holds no
# secret and keeps nothing on disk, and waits for nothing, so it may be up whatever the
# data's version. The tests below leave it out of what they count as started.
NO_DATA = {"egress"}


def volume_owners() -> dict[str, str]:
    """Every volume of the stack (all 21, main's claude-code of Task 4.1, pull request 47's
    approval-decisions of Task 5.2, train 1's claude-config and workspace-home (M4 slice
    S9) and approval-requests (Task 4.5), W12's step-up and settings, and the AAB release's
    authz-broker-data included: tests/unit/test_compose_config.py pins the table to
    compose.yaml's volumes), each with the owner it is read as."""
    rows = [line.split() for line in VOLUME_OWNERS_TABLE.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    owners = {row[0]: f"{row[1]}:{row[2]}" for row in rows}
    assert len(owners) == 21, owners
    # W12c and W12 (2026-11-23): the two shares bphome (7108) writes.
    assert (owners.get("step-up"), owners.get("settings")) == ("7108:7018", "7108:7019"), owners
    return owners

# The test-only migrations (failed-migration test), written into the state volume as 7000.
SEED_MIGRATIONS = f"""set -eu
d=/state/test-migrations
mkdir -p "$d"
cat > "$d/10-test-upgrade.sh" <<'EOF'
# component: bulletproofsoftware
# Test only (tests/container/test_upgrade.py): records that it ran, and whether the backup
# was recorded before it, then fails while first start's TEST_UPGRADE_FAIL is 1.
if [ -f /state/pre-upgrade/{PREV_VERSION} ]; then b=backed-up; else b=not-backed-up; fi
echo "test-upgrade $b" >> /state/test-witness
if [ "${{TEST_UPGRADE_FAIL:-}}" = 1 ]; then
  echo "test-upgrade: failing on purpose" >&2
  exit 3
fi
EOF
cat > "$d/20-test-after.sh" <<'EOF'
# component: bulletproofsoftware
echo test-after >> /state/test-witness
EOF
"""
KEEP = "printf 'kept across versions\\n' > /work/keep.txt"


@pytest.fixture(scope="module")
def previous_image() -> str:
    """The init image of this tree built with BP_VERSION=0.0.0-0.prev, tagged :test-prev
    (the build cache of the development build makes it quick; nothing is pulled)."""
    dev = dev_images()["BP_INIT_IMAGE"]  # dev.env's name; its own tag below
    ref = f"{dev.rpartition(':')[0]}:{PREV_TAG}"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BP_", "COMPOSE_"))}
    env.update(BP_INIT_IMAGE=ref, BP_VERSION=PREV_VERSION)
    proc = subprocess.run(["docker", "compose", "--env-file", "dev.env", "-f", "compose.yaml",
                           "build", "init"], cwd=REPO_ROOT, env=env, capture_output=True,
                          text=True, timeout=1800)
    assert proc.returncode == 0, proc.stderr[-3000:]
    shown = subprocess.run(["docker", "run", "--rm", "--pull", "never", "--network", "none",
                            "--read-only", "--cap-drop", "ALL", "--security-opt",
                            "no-new-privileges:true", "--user", "7000:7000", "--entrypoint",
                            "/bin/cat", ref, "/opt/bp/etc/version"],
                           capture_output=True, text=True, timeout=120)
    assert shown.stdout == f"{PREV_VERSION}\n", shown.stderr
    return ref


def with_image(ref: str) -> dict[str, str]:
    return {**os.environ, "BP_INIT_IMAGE": ref}


def stop(stack) -> None:
    """`docker compose down` with the volumes kept: the old release is stopped (with the
    containers of the profiles the stack has used, as Stack.down removes them)."""
    stack._front = None
    args = [a for a in down_args(tools=stack._tools_used, upgrade=stack._upgrade_used)
            if a != "-v"]
    proc = stack.compose(*args, timeout_s=600)
    if proc.returncode != 0:
        raise HarnessError(f"`docker compose down` exited {proc.returncode}: {proc.stderr}")


def state(stack) -> dict:
    return json.loads(stack.read_volume("state", "7000:7000", READ_STATE))


def archives(stack) -> list[str]:
    proc = stack.tool("archive", "list")
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return [line.split()[0] for line in proc.stdout.decode().splitlines() if line.strip()]


def manifest_of(stack, name: str) -> dict:
    """The manifest of an archive, read here with the standard library (not bp's reader)."""
    proc = stack.tool("archive", "get", name)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    with tarfile.open(fileobj=io.BytesIO(zstd.decompress(proc.stdout)), mode="r:") as tar:
        first = tar.next()
        assert first is not None and first.name == "manifest.json"
        return json.loads(tar.extractfile(first).read())


def profiled_logs(stack, service: str) -> str:
    proc = stack.compose("--profile", "upgrade", "logs", "--no-color", "--no-log-prefix",
                         service, check=True, timeout_s=120)
    return proc.stdout + proc.stderr


def states(stack) -> dict[str, str]:
    return {str(r.get("Service")): str(r.get("State")) for r in stack.ps()}


def read_kept(stack) -> str:
    return stack.read_volume("work", "7400:7300",
                             "print(open('/mnt/volume/keep.txt').read(), end='')")


PAIRED = {"workspace/codehardener-api-key": 7014, "bphome/codehardener-read-key": 7005}


def pair_as_1_0_7(stack) -> None:
    """The two keys as Code Hardener's pairing left them up to 1.0.7: root's, 0440, with the
    service's group; and what a killed run leaves. Root has the pairing's capabilities alone."""
    script = "".join(f"printf test-key-{gid} > /secrets/{path}; chgrp {gid} /secrets/{path}; "
                     f"chmod 0440 /secrets/{path}; " for path, gid in PAIRED.items())
    script += "f=/secrets/workspace/.codehardener-api-key.tmp.31; : > $f; touch -t 202001010000 $f"
    proc = subprocess.run(
        ["docker", "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
         "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE",
         "--cap-add", "FOWNER", "--security-opt", "no-new-privileges:true",
         "--mount", f"type=volume,source={stack.project}_secrets,target=/secrets",
         "--entrypoint", "/bin/sh", stack.env["BP_INIT_IMAGE"], "-euc", script],
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr


READ_PAIRED = """
import glob, os
for f in sorted(glob.glob("/mnt/volume/*/*codehardener-*") + glob.glob("/mnt/volume/*/.codehardener-*")):
    i = os.stat(f)
    print(os.path.relpath(f, "/mnt/volume"), i.st_uid, i.st_gid, oct(i.st_mode & 0o7777), open(f).read())
"""


def test_upgrade_from_previous_tag_keeps_data(stack_factory, previous_image):
    """The previous build installs and records its version; its data is kept. A plain `up`
    of the new build refuses the older data in init, before any of its steps: no volume
    changes (the two stores the backup reads aside: they are the only services that start),
    and init names the upgrade command (review 1, findings 1 and 8). The upgrade command
    backs the data up as pre-upgrade-0.0.0-0.prev (a manifest of the data's version,
    written by this build), records it, runs init's steps and the (empty) migrations, writes
    the new version and starts the whole stack, with the old data and the old admin. Run
    again, it backs up nothing."""
    stack = stack_factory(env=with_image(previous_image))
    stack.wait_healthy()
    stack.seed_work(KEEP)
    assert state(stack)["version"] == f"{PREV_VERSION}\n"
    stop(stack)
    before = snapshot(stack)

    stack.env["BP_INIT_IMAGE"] = images_under_test()["BP_INIT_IMAGE"]
    plain = stack.compose(*up_args())
    assert plain.returncode != 0 and "init" in plain.stderr, plain.stderr[-2000:]
    assert stack.wait_exited("pre-init") == 0
    assert stack.wait_exited("init") == 8
    assert stack.logs("pre-init").splitlines() == [
        f"init: the data of this install is version {PREV_VERSION} and this image is "
        f"{version_under_test()}: no step runs before the data is backed up; init runs them after "
        f"the backup, or refuses"]
    assert stack.logs("init").splitlines() == [
        f"init: the data of this install is version {PREV_VERSION} and this image is "
        f"{version_under_test()}: it needs an upgrade, and no backup of it was made for one; "
        f"nothing was changed. Upgrade with: {UPGRADE} (it backs the data up into the "
        f"backups volume first; docs/backup.md, \"Upgrades\"). If that was the command, its "
        f"backup failed: {UPGRADE_LOGS}"]
    running = {str(r.get("Service")) for r in stack.ps() if r.get("State") == "running"}
    # At most the two stores: compose starts them beside init and stops waiting once init
    # refuses, so one of them may not run yet.
    assert running - NO_DATA <= set(EARLY_STORES), stack.ps()
    after_plain = snapshot(stack, skip=EARLY_STORES.values())
    assert after_plain == {v: h for v, h in before.items() if v not in EARLY_STORES.values()}
    assert state(stack)["version"] == f"{PREV_VERSION}\n"
    assert state(stack)["pre-upgrade"] == {}

    # Code Hardener's keys as root's files, which the backup refuses: pre-init repairs them
    # before that backup, with their value kept.
    pair_as_1_0_7(stack)
    up = stack.upgrade()
    assert up.returncode == 0, up.stderr[-3000:]
    assert stack.wait_exited("firststart") == 0
    assert stack.logs("pre-init").count("now belongs to uid 7000") == 2
    assert stack.read_volume("secrets", "7000:7000", READ_PAIRED).splitlines() == [
        f"{path} 7000 {gid} 0o440 test-key-{gid}" for path, gid in sorted(PAIRED.items())]
    after = state(stack)
    assert after["version"] == f"{version_under_test()}\n"
    assert list(after["pre-upgrade"]) == [PREV_VERSION]
    # The record's fingerprint (review 2 of Task 8.1, finding 2): the newest change times of
    # the state volume and of the file volumes, as bp upgrade begin took them.
    assert re.fullmatch(rf"{re.escape(ARCHIVE)} [0-9a-f]{{64}} state=[0-9]+ volumes=[0-9]+\n",
                        after["pre-upgrade"][PREV_VERSION])
    assert archives(stack) == [ARCHIVE]
    manifest = manifest_of(stack, ARCHIVE)
    assert (manifest["name"], manifest["version"], manifest["written_by"]) == (
        ARCHIVE[:-len(".tar.zst")], PREV_VERSION, version_under_test())
    assert {row["service"] for row in manifest["rows"]} >= {"init", "postgres", "qdrant",
                                                           "bphome", "workspace"}
    log = stack.logs("firststart")
    assert (f"init: upgrading the data from version {PREV_VERSION} to {version_under_test()}; its "
            f"backup is {ARCHIVE} in the backups volume") in log
    assert f"init: version {version_under_test()} recorded (upgraded from {PREV_VERSION})" in log
    stack.wait_healthy()
    assert read_kept(stack) == "kept across versions\n"

    again = stack.upgrade()
    assert again.returncode == 0, again.stderr[-3000:]
    assert stack.wait_exited("firststart") == 0
    assert archives(stack) == [ARCHIVE]
    assert (f"nothing to back up before this start: the data is at this image's version, "
            f"{version_under_test()}") in profiled_logs(stack, "pre-upgrade-begin")
    stack.wait_healthy()


def test_failed_migration_stops_and_keeps_backup(stack_factory, previous_image, tmp_path):
    """A migration that fails stops first start with its code: the data keeps its old
    version, the backup stays, the migration after it does not run, and nothing that
    waits for firststart starts. With the record still current (the cause is fixed outside
    the data), the same command again resumes without a down step; the owner's line names
    one for the stale case, which test_resume_with_a_stale_record_takes_a_second_backup
    covers. The failed migration runs
    again in full, the next one runs, the version is written, nothing is backed up twice,
    and the stack comes up with its data."""
    stack = stack_factory(env=with_image(previous_image))
    stack.wait_healthy()
    stack.seed_work(KEEP)
    stack.seed("state", SEED_MIGRATIONS)
    stop(stack)

    override = tmp_path / "test-migrations.json"

    def migrations(fail: bool) -> None:
        environment = {"BP_MIGRATIONS_DIR": "/state/test-migrations"}
        if fail:
            environment["TEST_UPGRADE_FAIL"] = "1"
        override.write_text(json.dumps({"services": {"firststart": {
            "environment": environment}}}))

    migrations(fail=True)
    stack.files.append(override)
    stack.env["BP_INIT_IMAGE"] = images_under_test()["BP_INIT_IMAGE"]
    failed = stack.upgrade()
    assert failed.returncode != 0 and "firststart" in failed.stderr, failed.stderr[-2000:]
    assert stack.wait_exited("firststart") == 3
    log = stack.logs("firststart")
    assert "test-upgrade: failing on purpose" in log
    assert (f"init: 10-test-upgrade.sh failed with exit code 3; first start stopped; the data "
            f"stays at version {PREV_VERSION} and its backup {ARCHIVE} is kept in the backups "
            f"volume. Once the cause is fixed, stop the stack, keeping its volumes ({DOWN}), and "
            f"run {UPGRADE} again to resume, or go back to version {PREV_VERSION} with that "
            f"backup (docs/backup.md, \"Go back\")") in log
    now = state(stack)
    assert now["version"] == f"{PREV_VERSION}\n"
    assert list(now["pre-upgrade"]) == [PREV_VERSION]
    assert now["witness"] == ["test-upgrade backed-up"]
    assert now["markers"] == []
    assert archives(stack) == [ARCHIVE]
    running = states(stack)
    for service in AFTER_FIRSTSTART:
        assert running.get(service) in (None, "created"), (service, running)

    # The cause is fixed outside the data. Removing a switch from the state volume, as this
    # test did, is a change of the data after first start bound the record to it on its way
    # out (lib/bpbackup/upgrade.py, rebind), which makes the backup stale and the command
    # takes a second one (tests/unit/test_migrations.py, the record goes stale).
    migrations(fail=False)
    resumed = stack.upgrade()
    assert resumed.returncode == 0, resumed.stderr[-3000:]
    assert stack.wait_exited("firststart") == 0
    now = state(stack)
    assert now["version"] == f"{version_under_test()}\n"
    assert now["witness"] == ["test-upgrade backed-up", "test-upgrade backed-up", "test-after"]
    assert now["markers"] == ["test-after.done", "test-upgrade.done"]
    assert archives(stack) == [ARCHIVE]
    # First start bound the record to its own log lines on its way out (review 1, finding
    # 2), so the same backup counts: nothing is backed up twice.
    assert (f"the data of version {PREV_VERSION} was backed up for this upgrade already, as "
            f"{ARCHIVE}, and has not changed since") in profiled_logs(stack, "pre-upgrade-begin")
    assert "init: migrations complete (2 migrations: 2 run, 0 skipped)" in stack.logs("firststart")
    stack.wait_healthy()
    assert read_kept(stack) == "kept across versions\n"


def test_resume_with_a_stale_record_takes_a_second_backup(stack_factory, previous_image,
                                                          tmp_path):
    """Train 3: a resume whose record is stale (here a file made in /state after the failed
    first start; a killed first start does the same) takes a second backup, and init passes
    it. The services that wait only for init started in the failed attempt and keep running:
    the resume stops the stack first, as first start's line says (docs/backup.md, "When a
    migration fails"), so nothing writes the file volumes between pre-upgrade-begin's
    fingerprint and init's check."""
    stack = stack_factory(env=with_image(previous_image))
    stack.wait_healthy()
    stack.seed_work(KEEP)
    stack.seed("state", SEED_MIGRATIONS)
    stop(stack)

    override = tmp_path / "test-migrations.json"

    def migrations(fail: bool) -> None:
        environment = {"BP_MIGRATIONS_DIR": "/state/test-migrations"}
        if fail:
            environment["TEST_UPGRADE_FAIL"] = "1"
        override.write_text(json.dumps({"services": {"firststart": {
            "environment": environment}}}))

    migrations(fail=True)
    stack.files.append(override)
    stack.env["BP_INIT_IMAGE"] = images_under_test()["BP_INIT_IMAGE"]
    failed = stack.upgrade()
    assert failed.returncode != 0 and "firststart" in failed.stderr, failed.stderr[-2000:]
    assert stack.wait_exited("firststart") == 3
    assert archives(stack) == [ARCHIVE]

    migrations(fail=False)
    stack.seed("state", "touch /state/x")
    stop(stack)
    resumed = stack.upgrade()

    def evidence() -> str:
        return (f"{resumed.stderr[-2000:]}\n--- init\n{stack.logs('init')}\n"
                f"--- docker compose ps -a\n{stack.ps_text()}")

    assert resumed.returncode == 0, evidence()
    assert (f"the backup {ARCHIVE} no longer matches the data (a start since then changed "
            "it); it is kept, and a new one is made"
            ) in profiled_logs(stack, "pre-upgrade-begin"), evidence()
    assert stack.wait_exited("init") == 0, evidence()
    assert stack.wait_exited("firststart") == 0, evidence()
    # Order-free: "-" sorts before ".", so the time-stamped name would come first.
    kept = archives(stack)
    assert len(kept) == 2 and ARCHIVE in kept, kept
    (second,) = [k for k in kept if k != ARCHIVE]
    assert re.fullmatch(rf"pre-upgrade-{re.escape(PREV_VERSION)}-[0-9]{{8}}T[0-9]{{6}}Z\.tar\.zst",
                        second), kept
    now = state(stack)
    assert now["version"] == f"{version_under_test()}\n"
    assert now["witness"] == ["test-upgrade backed-up", "test-upgrade backed-up", "test-after"]
    assert now["markers"] == ["test-after.done", "test-upgrade.done"]
    stack.wait_healthy()
    assert read_kept(stack) == "kept across versions\n"


def snapshot(stack, skip=()) -> dict[str, dict | None]:
    """Every volume of the stack (volume_owners) but ``skip``, read as its owner: None for
    one that does not exist (the backups volume before any tool ran; reading it would make
    it outside the project)."""
    present = subprocess.run(["docker", "volume", "ls", "-q", "--filter",
                              f"label={PROJECT_LABEL}={stack.project}"],
                             capture_output=True, text=True, timeout=60, check=True).stdout.split()
    return {volume: (without_empty_root_mtime(json.loads(stack.read_volume(volume, user,
                                                                           HASH_VOLUME)))
                     if f"{stack.project}_{volume}" in present else None)
            for volume, user in volume_owners().items() if volume not in skip}


# Docker copies an image's directory onto an EMPTY named volume each time a container mounts
# the volume where that image has the directory, its modification time included: on Docker
# 29 a probe volume's root took the time of python:3.14-slim's /srv when mounted there, and
# kept its own time when mounted where the image has nothing. So the root time of a volume
# that holds nothing says which image mounted it last, not what this build did to the data
# (the hosted amd64 run 46154179492: only the empty 'settings' and 'step-up' roots differed).
# Only that one field is dropped, and only for an empty volume; its mode and owner, and every
# entry of a volume that holds anything, are still compared to the nanosecond.
def without_empty_root_mtime(entries: dict) -> dict:
    if set(entries) == {"."}:
        root = list(entries["."])
        root[3] = "mtime of an empty volume root: not compared"
        return {".": root}
    return entries


def test_downgrade_refused_and_data_untouched(stack_factory, previous_image):
    """Review Focus 3. The data of this build, started with the previous (older) init
    image: pre-init, the first one-shot, refuses before it touches anything, with one line
    naming both versions and what to do, and nothing else starts, because everything waits
    for it (the stores directly, everything else through init). Every volume of the stack,
    all 21, is as it was, byte for byte and to the nanosecond of every entry's modification
    time (review 1, finding 8), and this build starts on it again."""
    stack = stack_factory()
    stack.wait_healthy()
    stack.seed_work(KEEP)
    assert state(stack)["version"] == f"{version_under_test()}\n"
    stop(stack)
    before = snapshot(stack)

    stack.env["BP_INIT_IMAGE"] = previous_image
    down = stack.compose(*up_args())
    assert down.returncode != 0 and "pre-init" in down.stderr, down.stderr[-2000:]
    assert stack.wait_exited("pre-init") == 7
    assert stack.logs("pre-init").splitlines() == [
        f"init: the data of this install was written by version {version_under_test()}, which is "
        f"newer than this image ({PREV_VERSION}); nothing was changed and nothing else starts. "
        f"Start it with version {version_under_test()} or later, or restore into fresh volumes a "
        f"backup that version {PREV_VERSION} wrote (docs/backup.md, \"Upgrades\")"]
    rows = stack.ps()
    assert [r.get("Service") for r in rows
            if r.get("State") == "running" and r.get("Service") not in NO_DATA] == [], rows
    assert {r.get("Service") for r in rows if r.get("State") == "exited"} == {"pre-init"}, rows
    assert snapshot(stack) == before

    stop(stack)
    stack.env["BP_INIT_IMAGE"] = images_under_test()["BP_INIT_IMAGE"]
    stack.up()
    stack.wait_healthy()
    assert read_kept(stack) == "kept across versions\n"
    assert state(stack)["version"] == f"{version_under_test()}\n"


def test_go_back_while_the_stores_load_starts_nothing_on_the_data(stack_factory,
                                                                   previous_image):
    """Review 2 of Task 8.1, finding 1. "Go back" (docs/backup.md): the archive of an upgrade
    is restored with the new release into fresh volumes. Between its two steps a plain `up`
    starts nothing on the data that waits for init: init refuses (exit 8) with the command
    that finishes the restore, pre-init ran its steps, only the two stores run, and first
    start does not start. The second step then finishes, without init, through pre-init and
    restore-store-steps, and the previous release starts on the data with its own files."""
    a = stack_factory(env=with_image(previous_image))
    a.wait_healthy()
    a.seed_work(KEEP)
    stop(a)
    a.env["BP_INIT_IMAGE"] = images_under_test()["BP_INIT_IMAGE"]
    up = a.upgrade()
    assert up.returncode == 0, up.stderr[-3000:]
    assert a.wait_exited("firststart") == 0
    got = a.tool("archive", "get", ARCHIVE)
    assert got.returncode == 0, got.stderr.decode(errors="replace")

    b = stack_factory(start=False)
    put = b.tool("archive", "put", ARCHIVE, stdin=got.stdout)
    assert put.returncode == 0, put.stderr.decode(errors="replace")
    one = b.tool("restore", env={"BP_RESTORE_FILE": ARCHIVE})
    assert one.returncode == 0, one.stderr.decode(errors="replace")
    assert ("bp restore: recorded in the state volume: the data of version "
            f"{PREV_VERSION}, restored") in one.stderr.decode()

    plain = b.compose(*up_args())
    assert plain.returncode != 0 and "init" in plain.stderr, plain.stderr[-2000:]
    assert b.wait_exited("pre-init") == 0
    assert b.wait_exited("init") == 8
    assert b.logs("init").splitlines() == [
        f"init: the data of this install is a restore of the data of version {PREV_VERSION} "
        f"(docs/backup.md, \"Go back\") whose stores are not loaded yet, and this image is "
        f"{version_under_test()}; nothing was changed and nothing else starts. Finish the restore "
        f"with: {RESTORE_STORES}"]
    running = {str(r.get("Service")) for r in b.ps() if r.get("State") == "running"}
    # At most the two stores: compose starts them beside init and stops waiting once init
    # refuses, so one of them may not run yet.
    assert running - NO_DATA <= set(EARLY_STORES), b.ps()
    assert states(b).get("firststart") in (None, "created"), b.ps()
    assert state(b)["version"] is None
    # Review rounds 1 and 2 of the follow-ups: restore-store-steps reads which archive is
    # open (the rerun of a second phase killed after it recorded the restore as loaded),
    # from the one folder of the backups volume it mounts, read-only; no archive, nothing
    # else of .restore (the unpacked secrets in init/, the record) is visible to it.
    opened = re.search(r"sha256 ([0-9a-f]{64})", one.stderr.decode())
    assert opened, one.stderr.decode()
    view = b.compose("--profile", "tools", "run", "--rm", "-T", "--no-deps", "--pull", "never",
                     "--entrypoint", "/usr/bin/python3", "restore-store-steps", "-I", "-c",
                     STORE_STEPS_VIEW)
    assert view.returncode == 0, view.stderr[-2000:]
    seen = json.loads(view.stdout.strip().splitlines()[-1])
    assert seen == {"id": ["sha256"], "sha256": opened.group(1), "writable": False,
                    "backups": [], "found": []}, seen

    two = b.tool("restore-stores")
    assert two.returncode == 0, two.stderr.decode(errors="replace") + b.ps_text()
    assert (f"the restore of {ARCHIVE} is complete: the data of version {PREV_VERSION}, "
            f"which this image ({version_under_test()}) does not start") in two.stderr.decode()
    assert states(b).get("firststart") in (None, "created"), b.ps()
    assert state(b)["version"] is None and state(b)["markers"] == []

    stop(b)
    b.env["BP_INIT_IMAGE"] = previous_image
    b.up()
    # The restore brought back the first install's bphome-data, its admin record with it
    # (backup-table, row bphome): the first install's admin signs in with no setup, as in
    # test_backup's restore, so the record must have come back with the data.
    b.admin, b._last_step = a.admin, a._last_step
    b.wait_healthy(setup=False)
    b.login()
    assert b.http("/")[0] == 200
    assert read_kept(b) == "kept across versions\n"
    assert state(b)["version"] == f"{PREV_VERSION}\n"
