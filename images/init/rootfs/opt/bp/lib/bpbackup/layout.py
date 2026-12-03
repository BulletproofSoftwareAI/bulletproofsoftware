"""Fixed paths, names and limits of bp backup and bp restore, and small file helpers.

Nothing here is chosen by the environment: the backups volume is /backups, a row's volume
is where the init image mounts it (/secrets, or /mnt/volumes/<volume>: etc/volume-mounts),
and the version is the image's own file. The offline tests pass other paths as arguments.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time

BACKUPS = "/backups"
# In the backups volume: the parts of a backup that is running, and of a restore.
STAGING = ".staging"
RESTORE = ".restore"
VERSION_FILE = "/opt/bp/etc/version"
SUFFIX = ".tar.zst"
# An archive's file name: bp-<version>-<UTC>.tar.zst, or the name an unattended run was
# given (Task 8.1: pre-upgrade-<old>). No folder, no leading dot or dash.
ARCHIVE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,150}\.tar\.zst")
RUN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,150}")
# A file inside a part: <database>.dump, <collection>.snapshot, files.tar, ...
PART_FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,150}")
# x.y.z or x.y.z-<pre-release>, as semver.org writes them: a number has no leading zero, in
# the pre-release too ("1.0.0-01" is refused: it would compare equal to "1.0.0-1"), and an
# identifier with a letter or a dash may start with digits (review 1 of Task 8.1, finding 7).
_NUMBER = r"(?:0|[1-9][0-9]*)"
_IDENT = rf"(?:{_NUMBER}|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
VERSION = re.compile(rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})(?:-({_IDENT}(?:\.{_IDENT})*))?")
# Folders in the backups volume: the tool one-shots' group (7020) reads and writes them,
# and new entries keep that group. A part file: its writer, and the group to read.
# MODE_DIR is 02770 (setgid, rwx for the owner and the group, nothing for others);
# tests/unit/test_shared_file_modes.py pins it.
MODE_DIR = stat.S_ISGID | stat.S_IRWXU | stat.S_IRWXG
MODE_PART = 0o640
# The secrets part (the row whose target is secrets: init's) is written and read by uid
# 7000 alone, in backup and in restore, so it is kept from the tools' group: no other
# one-shot can read, replace or remove it (review 1, finding 10).
PRIVATE_TARGET = "secrets"
MODE_PRIVATE_DIR = 0o700
MODE_PRIVATE_PART = 0o600
MODE_ARCHIVE = 0o600
COMPLETE = "complete"
CHUNK = 1024 * 1024
# How every command bp prints begins: the owner's own command line (docs/backup.md).
COMPOSE = "docker compose --env-file images.lock"
TOOLS = f"{COMPOSE} --profile tools"

OK, FAILED, USAGE, REFUSED, WAITED = 0, 1, 2, 3, 4


class BpError(Exception):
    """bp stops with ``code`` and prints the message; nothing else is said."""

    code = FAILED

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code


class Refused(BpError):
    """Something bp will not act on: a target that is not fresh, an archive it does not
    trust, a newer version. Nothing was changed."""

    code = REFUSED


def volume_path(target: str) -> str:
    """Where a row's volume is mounted in a tool one-shot: init's own mount points."""
    return "/secrets" if target == "secrets" else f"/mnt/volumes/{target}"


def read_version(path: str = VERSION_FILE) -> str:
    try:
        with open(path, encoding="ascii") as f:
            text = f.read(256).strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise BpError(f"cannot read the version file {path}: "
                      f"{getattr(exc, 'strerror', None) or exc.__class__.__name__}") from None
    if not VERSION.fullmatch(text):
        raise BpError(f"the version file {path} does not hold a version (x.y.z or x.y.z-tag)")
    return text


def version_key(version: str) -> tuple:
    """Sort key by semantic-version precedence: 1.2.3-dev sorts before 1.2.3."""
    m = VERSION.fullmatch(version)
    if not m:
        raise ValueError("not a version")
    core = tuple(int(m.group(i)) for i in (1, 2, 3))
    if m.group(4) is None:
        return core + ((1,),)
    tags = tuple((0, int(t), "") if t.isdigit() else (1, 0, t) for t in m.group(4).split("."))
    return core + ((0,) + tags,)


def utc_stamp(now: float) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))


def utc_text(now: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


# What utc_text writes, and the only `created` a restore prints (review 1, finding 6).
UTC_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def real_dir(path: str, what: str) -> None:
    """BpError unless ``path`` is a directory and not a link."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise BpError(f"{what} {path} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise BpError(f"{what} {path} is not a directory")


def part_modes(target: str) -> tuple[int, int]:
    """(folder mode, file mode) of the part of the row whose target is ``target``."""
    if target == PRIVATE_TARGET:
        return MODE_PRIVATE_DIR, MODE_PRIVATE_PART
    return MODE_DIR, MODE_PART


def make_dir(path: str, mode: int = MODE_DIR) -> None:
    """A folder of the backups volume, ``mode`` (MODE_DIR) whatever the umask."""
    os.mkdir(path, 0o700)
    os.chmod(path, mode)


def remove_tree(path: str) -> bool:
    """Remove ``path`` and everything in it, following no link; False when it is absent.
    A link at ``path`` itself is removed, never what it names."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISDIR(info.st_mode):
        shutil.rmtree(path)
    else:
        os.unlink(path)
    return True


def write_atomic(directory: str, name: str, data: bytes, mode: int = MODE_PART) -> None:
    """``directory/name`` with ``data``: written beside its name, flushed, then renamed."""
    tmp = os.path.join(directory, f".{name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(directory, name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def open_regular(path: str, dir_fd: int | None = None) -> int:
    """A read descriptor for the regular file ``path``; BpError for a link or anything else."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_CLOEXEC", 0), dir_fd=dir_fd)
    except OSError as exc:
        raise BpError(f"cannot open {path}: {exc.strerror or exc.__class__.__name__}") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise BpError(f"{path} is not a regular file")
    return fd


def is_temporary(name: str) -> bool:
    """A name bp gives a file it has not finished: never part of anything."""
    return name.startswith(".")
