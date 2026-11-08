"""Offline tests for images/init/rootfs/opt/bp/lib/firststart/00-volume-check.sh.

Fixtures:
- fixtures/mountinfo/docker-desktop-arm64.txt is a real /proc/self/mountinfo,
  captured on Docker Desktop (arm64, engine 29) from a cached alpine image run
  with --pull never --network none. Mounts: anonymous named volumes at /vol and
  /vol-ro (read-only), a host folder at /bind and /bind-ro, a host folder at
  "/with space", and a tmpfs at /scratch. Host paths are redacted to /HOST/.
- The Linux lines below are written from the kernel's mountinfo format
  (Documentation/filesystems/proc.rst), with Docker's volume layout.
BusyBox runs are in tests/container/test_scripts_busybox.py.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "lib" / "firststart" / \
    "00-volume-check.sh"
DESKTOP = Path(__file__).resolve().parent / "fixtures" / "mountinfo" / "docker-desktop-arm64.txt"
SHELLS = ("/bin/sh", "/bin/dash")

ROOT_LINE = ("1 0 0:30 / / rw,relatime - overlay overlay rw,lowerdir=/l,upperdir=/u,"
             "workdir=/w")
LINUX = "\n".join([
    ROOT_LINE,
    # named volume, default data root
    "2 1 8:1 /var/lib/docker/volumes/bulletproofsoftware_pg/_data /var/lib/postgresql/data "
    "rw,relatime master:1 - ext4 /dev/sda1 rw",
    # volume subpath (the per-service secrets directory)
    "3 1 8:1 /var/lib/docker/volumes/bulletproofsoftware_secrets/_data/postgres /run/secrets/pg "
    "ro,relatime master:1 - ext4 /dev/sda1 rw",
    # data root on its own filesystem
    "4 1 8:17 /volumes/bulletproofsoftware_qdrant/_data /qdrant/storage rw shared:5 master:2 - "
    "xfs /dev/sdb1 rw",
    # rootless Docker
    "5 1 8:1 /home/runner/.local/share/docker/volumes/v/_data /rootless rw - ext4 /dev/sda1 rw",
    # btrfs subvolume prefix
    "6 1 0:40 /@/var/lib/docker/volumes/v/_data /btrfs rw - btrfs /dev/nvme0n1p2 rw",
    # host folders on the same filesystem as the volumes
    "7 1 8:1 /home/user/project/data /data rw,relatime - ext4 /dev/sda1 rw",
    "8 1 8:1 /srv/bp /srv rw - ext4 /dev/sda1 rw",
    # look-alikes that are not volumes
    "9 1 8:1 /var/lib/docker/volumes/v/_database /lookalike1 rw - ext4 /dev/sda1 rw",
    "10 1 8:1 /var/lib/docker/volumes/_data /lookalike2 rw - ext4 /dev/sda1 rw",
    "11 1 8:1 /var/lib/docker/volumes/v/x_data /lookalike3 rw - ext4 /dev/sda1 rw",
    # other file-sharing filesystems
    "12 1 0:50 /Users/u/x /grpc rw - fuse.grpcfuse grpcfuse rw",
    "13 1 0:51 / /virtio rw - virtiofs mount0 rw",
    "14 1 0:52 / /wsl rw - 9p drvfs rw",
    # tmpfs and a stacked mount (the last line for a mount point wins)
    "15 1 0:60 / /run/tmp rw - tmpfs tmpfs rw",
    "16 1 8:1 /home/user/old /stacked rw - ext4 /dev/sda1 rw",
    "17 16 8:1 /var/lib/docker/volumes/s/_data /stacked rw - ext4 /dev/sda1 rw",
    # escaped mount point and root
    "18 1 8:1 /var/lib/docker/volumes/v/_data/a\\040b /mnt/with\\040space\\011tab rw - ext4 "
    "/dev/sda1 rw",
    # no optional fields, several optional fields
    "19 1 8:1 /var/lib/docker/volumes/w/_data /opt0 rw shared:1 master:2 propagate_from:3 "
    "unbindable - ext4 /dev/sda1 rw",
]) + "\n"


def bind_warning(path: str, fstype: str) -> str:
    return (f"WARNING: {path} is a bind mount of a host folder ({fstype}); use a named Docker "
            f"volume, because SQLite WAL on host file sharing corrupts databases")


def volume_ok(path: str) -> str:
    return f"volume-check: {path} is a named volume"


def run(shell: str, *args: str, mountinfo: Path | None = None, mounts_list: Path | None = None,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if not k.startswith("BP_")} if env is None else env
    if mountinfo is not None:
        base["BP_MOUNTINFO"] = str(mountinfo)
    if mounts_list is not None:
        base["BP_VOLUME_MOUNTS"] = str(mounts_list)
    return subprocess.run([shell, str(SCRIPT), *args], env=base, capture_output=True, text=True,
                          timeout=60)


@pytest.fixture(params=SHELLS)
def shell(request) -> str:
    return request.param


@pytest.fixture
def linux(tmp_path) -> Path:
    p = tmp_path / "mountinfo"
    p.write_text(LINUX)
    return p


# --- the real Docker Desktop capture -----------------------------------------------


def test_docker_desktop_capture(shell):
    proc = run(shell, "/vol", "/vol-ro", "/bind", "/bind-ro", "/with space", "/scratch",
               "/data", mountinfo=DESKTOP)
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert proc.stdout.splitlines() == [
        volume_ok("/vol"),
        volume_ok("/vol-ro"),
        bind_warning("/bind", "fakeowner"),
        bind_warning("/bind-ro", "fakeowner"),
        bind_warning("/with space", "fakeowner"),
        "WARNING: /scratch is not a volume (it is on tmpfs, so its data is lost when the "
        "container is removed)",
        "WARNING: /data is not a volume (nothing is mounted there, so its data is lost when "
        "the container is removed)",
    ]


def test_capture_is_redacted():
    text = DESKTOP.read_text()
    assert str(Path.home()) not in text
    assert "/Users/" not in text and "/home/" not in text
    assert "/HOST/bind-src" in text


# --- Linux layouts -----------------------------------------------------------------


@pytest.mark.parametrize("path", ["/var/lib/postgresql/data", "/run/secrets/pg", "/qdrant/storage",
                                  "/rootless", "/btrfs", "/stacked", "/mnt/with space\ttab",
                                  "/opt0"])
def test_linux_named_volumes(shell, linux, path):
    proc = run(shell, path, mountinfo=linux)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, volume_ok(path) + "\n", "")


@pytest.mark.parametrize("path, fstype", [
    ("/data", "ext4"), ("/srv", "ext4"), ("/lookalike1", "ext4"), ("/lookalike2", "ext4"),
    ("/lookalike3", "ext4"), ("/grpc", "fuse.grpcfuse"), ("/virtio", "virtiofs"), ("/wsl", "9p"),
])
def test_linux_bind_mounts_warn(shell, linux, path, fstype):
    proc = run(shell, path, mountinfo=linux)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, bind_warning(path, fstype) + "\n", "")


@pytest.mark.parametrize("path, why", [
    ("/run/tmp", "it is on tmpfs"),
    ("/", "it is on overlay"),
    ("/var/lib", "nothing is mounted there"),
    ("/var/lib/postgresql", "nothing is mounted there"),
    ("/var/lib/postgresql/data/sub", "nothing is mounted there"),
])
def test_paths_without_a_volume_warn(shell, linux, path, why):
    proc = run(shell, path, mountinfo=linux)
    assert proc.returncode == 0
    assert proc.stdout.startswith(f"WARNING: {path} is not a volume ({why}")


def test_trailing_slashes_are_ignored(shell, linux):
    proc = run(shell, "/var/lib/postgresql/data//", "/data/", "///", mountinfo=linux)
    assert proc.stdout.splitlines()[:2] == [volume_ok("/var/lib/postgresql/data"),
                                            bind_warning("/data", "ext4")]
    assert proc.stdout.splitlines()[2].startswith("WARNING: / is not a volume")


def test_every_argument_gets_one_line_in_order(shell, linux):
    paths = ["/data", "/var/lib/postgresql/data", "/missing", "/data"]
    proc = run(shell, *paths, mountinfo=linux)
    lines = proc.stdout.splitlines()
    assert len(lines) == 4
    assert [line.split()[1] for line in lines] == paths


# --- the default list -----------------------------------------------------------------


def test_default_list_is_read_when_no_arguments(shell, linux, tmp_path):
    lst = tmp_path / "volume-mounts"
    lst.write_text("# stack volumes\n\n   \n  # indented comment\n/var/lib/postgresql/data\n"
                   "/data\n/with trailing")
    proc = run(shell, mountinfo=linux, mounts_list=lst)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        volume_ok("/var/lib/postgresql/data"),
        bind_warning("/data", "ext4"),
        "WARNING: /with trailing is not a volume (nothing is mounted there, so its data is lost "
        "when the container is removed)",
    ]


def test_missing_default_list_exits_2(shell, linux):
    proc = run(shell, mountinfo=linux)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr == "volume-check: volume list /opt/bp/etc/volume-mounts is missing\n"


def test_empty_list_exits_2(shell, linux, tmp_path):
    lst = tmp_path / "volume-mounts"
    lst.write_text("# nothing\n\n")
    proc = run(shell, mountinfo=linux, mounts_list=lst)
    assert proc.returncode == 2
    assert f"volume list {lst} names no mount points" in proc.stderr


@pytest.mark.parametrize("bad", ["relative/path", "", "~/x", " lead/x"])
def test_relative_paths_exit_2(shell, linux, tmp_path, bad):
    proc = run(shell, bad, mountinfo=linux)
    assert proc.returncode == 2
    assert "must be an absolute path" in proc.stderr
    lst = tmp_path / "volume-mounts"
    lst.write_text(bad + "\n" if bad else "x\n")
    assert run(shell, mountinfo=linux, mounts_list=lst).returncode == 2


def test_arguments_are_not_trimmed(shell, linux):
    proc = run(shell, " /data", mountinfo=linux)
    assert proc.returncode == 2
    assert "must be an absolute path" in proc.stderr


def test_list_lines_are_trimmed_of_whitespace_and_cr(shell, linux, tmp_path):
    lst = tmp_path / "volume-mounts"
    lst.write_bytes(b"# stack volumes\r\n   /var/lib/postgresql/data  \n/data\r\n"
                    b"\t/qdrant/storage\t\r\n  # indented comment \r\n \r\n/mnt/with space\ttab\r\n")
    proc = run(shell, mountinfo=linux, mounts_list=lst)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        volume_ok("/var/lib/postgresql/data"),
        bind_warning("/data", "ext4"),
        volume_ok("/qdrant/storage"),
        volume_ok("/mnt/with space\ttab"),
    ]
    assert "\r" not in proc.stdout


def test_multiline_argument_exits_2(shell, linux):
    proc = run(shell, "/data\n/var/lib/postgresql/data", mountinfo=linux)
    assert proc.returncode == 2
    assert "more than one line" in proc.stderr


# --- the mount table ------------------------------------------------------------------


def test_default_mount_table_is_proc_self_mountinfo(shell, tmp_path):
    proc = run(shell, "/data")
    if Path("/proc/self/mountinfo").exists():
        assert proc.returncode == 0
    else:
        assert proc.returncode == 2
        assert proc.stderr == "volume-check: cannot read mount table /proc/self/mountinfo\n"


@pytest.mark.parametrize("content, message", [
    ("", "mount table is empty"),
    (ROOT_LINE + "\n2 1 8:1 /x /y rw ext4 /dev/sda1 rw\n", "malformed mount table line 2"),
    ("1 0 0:30 / / rw - overlay\n", "malformed mount table line 1"),
    ("garbage\n", "malformed mount table line 1"),
])
def test_bad_mount_table_exits_2(shell, tmp_path, content, message):
    mi = tmp_path / "mountinfo"
    mi.write_text(content)
    proc = run(shell, "/data", mountinfo=mi)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr == f"volume-check: {message}\n"


def test_unreadable_mount_table_exits_2(shell, tmp_path):
    proc = run(shell, "/data", mountinfo=tmp_path / "absent")
    assert proc.returncode == 2
    assert "cannot read mount table" in proc.stderr
    proc = run(shell, "/data", mountinfo=tmp_path)
    assert proc.returncode == 2


def test_script_is_executable_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    assert os.access(SCRIPT, os.X_OK)
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
