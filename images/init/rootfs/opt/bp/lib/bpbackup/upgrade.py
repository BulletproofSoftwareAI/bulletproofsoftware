"""The version of the data against the image's, and the backup taken before an upgrade
(plan Task 8.1).

Files of the state volume (/state, firststart's; init reads it at /mnt/volumes/state):

  version              the version of the stack's data: one line, x.y.z or x.y.z-tag. First
                       start (bin/init, `init stores`) writes it, atomically, only after every
                       store step and every migration has succeeded. It is absent on a new
                       install and after a restore: the state volume is not in an archive.
  pre-upgrade/<old>    written by the pre-upgrade one-shot (`bp upgrade backup`) once the
                       archive of the data at version <old> is complete, as one line
                       "<archive> <sha256> <fingerprint>". init runs its steps on data
                       older than its image, and first start migrates it, only when this file
                       exists for the data's version AND its fingerprint is the data's now, so
                       nothing of the new release touches data that was not backed up first,
                       whatever compose started before it.
  restored             written by a restore of an archive whose data is older than the image
                       (an archive its own table wrote before an upgrade: "Go back",
                       docs/backup.md), as "<old> <sha256> loading", and "... loaded" once
                       its stores are loaded. With no version file, it gives the data's
                       version: this image then runs only what the restore needs and refuses
                       to start on the data, and release <old> starts on it as on a restore of
                       its own.

The fingerprint (review 1 of Task 8.1, finding 2; review 2, finding 2) is the newest change
time, in nanoseconds, of two sets of entries, "state=<ns> volumes=<ns>". The change time is
st_ctime_ns alone, never st_mtime, which an entry's owner (or a restore, with an archive's
times) can set to any time; each folder is opened with O_DIRECTORY|O_NOFOLLOW through its
parent's descriptor and each entry read with fstatat on it, so no link is followed, even one
swapped in during the walk (review round 1 of the follow-ups, findings 1 and 6):

  state    every entry of the state volume below its root; the root's own times, the
           records' folder pre-upgrade/ and the store modes' lock .lock are left out (the
           record and its folder are made after the fingerprint is taken, the lock holds
           no data; so a removal directly in the root is not seen).
           First start of every release appends to its log there and touches every marker,
           so a start of the old release that reaches first start changes it. The root, its
           folder firststart and the log are refused unless they are this user's and
           writable by no one else (review 2, finding 4).
  volumes  the file volumes of the archive (covered_volumes: the backup table's rows of
           kind files and sqlite, secrets aside), each walked as deep as this user can
           list it: its root and, below a folder this user cannot list, nothing more. init
           and bp upgrade begin run as 7000, which owns none of them and is in none of
           their groups, so in the stack that is each volume's root alone: it changes when
           an entry directly in it is made, removed or renamed (the journal or WAL of a
           SQLite database kept there, a file replaced by a rename), not when a file below
           it is rewritten in place. Postgres and Qdrant are not covered: the backup reads
           them through their servers, which run through it and keep writing their
           folders. Neither are the secrets (init of the new release writes them after its
           gate, before first start can bind the record again) and valkey-data (not in the
           archive).

bp upgrade begin takes the fingerprint before the first part is read and keeps it in the
run; the record carries it. The record is stale when a newest time now is later than the one
it carries: a change after the backup began. bin/init compares both parts, and so does bp
upgrade begin, which mounts the same volumes where init does, as the same user; first start
mounts the state volume alone and compares that part, after init's gate. A change stamped no
later than the newest one before the backup (in the same tick of the file system's clock, or
under a clock set back) is not seen. A fingerprint later than the clock is refused, when it
is recorded and when it is read: it could only be damaged or forged, and it would hide every
change before that time (review round 1 of the follow-ups, finding 5). When first start of
the new release stops before the upgrade is complete, it binds the record to the state
volume again (rebind) and writes
"volumes=-": by then init's steps and the services that wait for init have run on the data
too, and only the state part tells a start of the old release from them; running the upgrade
command again resumes with the same backup. A walk that meets more than WALK_LIMIT entries is
refused, never cut short: the state volume holds tens of them, and this user lists no other
volume.

Every file read here must be a regular file of at most one short line, owned by the user
who reads it (the state volume's owner, 7000) and writable by no one else (review 1,
finding 4). Versions compare by semantic-version precedence (layout.version_key):
numerically, and a pre-release such as 1.2.0-dev sorts below 1.2.0. A version that is not
x.y.z or x.y.z-tag is refused, never guessed at. bin/init reaches these functions through
lib/bpversion.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import time
from typing import NamedTuple

from .layout import PRIVATE_TARGET, VERSION, Refused, version_key, write_atomic
from .table import FILE_KINDS, Row

STATE = "/state"
VERSION_NAME = "version"
EVIDENCE_DIR = "pre-upgrade"
RESTORED_NAME = "restored"
# The file of the open restore's id in its folder (bpbackup.restore.OPEN_ID_FILE).
OPEN_ID_FILE = "sha256"
# The state volume's entries that the fingerprint checks by owner and mode (see above).
FIRSTSTART_DIR = "firststart"
FIRSTSTART_LOG = ("firststart", "log")
WALK_LIMIT = 100_000
UNBOUND = "-"
# The store modes' lock (bin/init): no data, so not part of the fingerprint; nor are the
# records (the record and its folder are made after the fingerprint is taken).
LOCK_NAME = ".lock"
STATE_SKIP = frozenset({EVIDENCE_DIR, LOCK_NAME})
FINGERPRINT = r"state=[0-9]{1,20} volumes=(?:[0-9]{1,20}|-)"
# An archive name the pre-upgrade one-shot gives (layout.ARCHIVE_NAME, with the prefix).
EVIDENCE = re.compile(r"(pre-upgrade-[A-Za-z0-9][A-Za-z0-9._+-]{0,138}\.tar\.zst) "
                      rf"([0-9a-f]{{64}}) ({FINGERPRINT})")
SHA256 = re.compile(r"[0-9a-f]{64}")
PHASES = ("loading", "loaded")
MAX_LINE = 256
MODE_FILE = 0o600
MODE_DIR = 0o700
RELATIONS = ("none", "same", "older", "newer", "restoring", "restored")


class Record(NamedTuple):
    """The record of a pre-upgrade backup: the archive, its SHA-256, and the fingerprint
    of the data when it was taken."""

    archive: str
    sha256: str
    fingerprint: str


class Restored(NamedTuple):
    """The record of a restore of older data: its version, the archive's SHA-256, and
    whether the restore's stores are loaded."""

    version: str
    sha256: str
    phase: str


def _owned(info: os.stat_result, path: str, what: str, uid: int | None) -> None:
    """Refused unless ``info`` is owned by ``uid`` (default: this process's user) and has
    no group or other write bit: such a file decides what runs."""
    want = os.geteuid() if uid is None else uid
    if info.st_uid != want:
        raise Refused(f"{what} {path} is owned by user {info.st_uid}, not {want}")
    if info.st_mode & 0o022:
        raise Refused(f"{what} {path} can be written by others than its owner "
                      f"(mode {stat.S_IMODE(info.st_mode):04o})")


def _read_line(path: str, what: str, uid: int | None = None) -> str | None:
    """The one line of the regular file ``path`` without its newline; None when it is
    absent. Refused: a link, anything but a regular file, a file of another owner or that
    others can write, a file that cannot be read."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(f"{what} {path} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"{what} {path} is not a regular file")
    _owned(info, path, what, uid)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_LINE + 1)
    except OSError as exc:
        raise Refused(f"{what} {path} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    if len(data) > MAX_LINE:
        raise Refused(f"{what} {path} is longer than one line")
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise Refused(f"{what} {path} is not plain text") from None
    if text.endswith("\n"):
        text = text[:-1]
    if "\n" in text or "\r" in text:
        raise Refused(f"{what} {path} is not one line")
    return text


def _folder(path: str, what: str, uid: int | None = None) -> bool:
    """False when the folder ``path`` is absent; Refused when it is anything but a folder
    of this user that no one else can write, or cannot be read."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise Refused(f"{what} {path} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f"{what} {path} is not a directory")
    _owned(info, path, what, uid)
    return True


def data_version(state: str = STATE, uid: int | None = None) -> str | None:
    """The version recorded in ``state``/version, or None when none is recorded. Refused:
    a file that cannot be read or does not hold a version."""
    path = os.path.join(state, VERSION_NAME)
    text = _read_line(path, "the data's version file", uid)
    if text is None:
        return None
    if not VERSION.fullmatch(text):
        raise Refused(f"the data's version file {path} does not hold a version (x.y.z or "
                      f"x.y.z-tag); first start did not write it")
    return text


def relation(image: str, data: str | None) -> str:
    """How the data's version stands to the image's: none (no version recorded), same,
    older or newer. Both must be versions."""
    if data is None:
        return "none"
    mine, theirs = version_key(image), version_key(data)
    if theirs == mine:
        return "same"
    return "older" if theirs < mine else "newer"


def restored(state: str = STATE, uid: int | None = None) -> Restored | None:
    """The record a restore of older data left in ``state``, or None."""
    path = os.path.join(state, RESTORED_NAME)
    text = _read_line(path, "the record of the restore", uid)
    if text is None:
        return None
    parts = text.split(" ")
    if len(parts) != 3 or not VERSION.fullmatch(parts[0]) or not SHA256.fullmatch(parts[1]) \
            or parts[2] not in PHASES:
        raise Refused(f"the record of the restore {path} is not in the form bp restore "
                      f"writes")
    return Restored(*parts)


def write_restored(state: str, version: str, sha256: str, phase: str) -> None:
    """Record that the data in the stack is the restore of an archive of ``version``."""
    if not VERSION.fullmatch(version) or not SHA256.fullmatch(sha256) or phase not in PHASES:
        raise Refused("the record of the restore is not in the form it is written in")
    write_atomic(state, RESTORED_NAME, f"{version} {sha256} {phase}\n".encode("ascii"),
                 MODE_FILE)


# What write_restored leaves beside its name when it is killed before the rename
# (layout.write_atomic: ".<name>.tmp.<pid>"). Review round 1 of the follow-ups, finding 3.
RESTORED_LEFTOVER = re.compile(r"\." + re.escape(RESTORED_NAME) + r"\.tmp\.[0-9]+")


def restored_leftovers(state: str) -> list[str]:
    """The names in ``state`` of regular files a killed write_restored left behind. Anything
    else under such a name (a folder, a link) is not one and is not listed."""
    found = []
    for name in sorted(os.listdir(state)):
        if not RESTORED_LEFTOVER.fullmatch(name):
            continue
        try:
            info = os.lstat(os.path.join(state, name))
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            found.append(name)
    return found


def remove_restored_leftovers(state: str) -> list[str]:
    """Remove what restored_leftovers lists; returns the names removed."""
    removed = []
    for name in restored_leftovers(state):
        try:
            os.unlink(os.path.join(state, name))
        except FileNotFoundError:
            continue
        removed.append(name)
    return removed


def open_restore_id(folder: str, uid: int | None = None) -> str | None:
    """The SHA-256 of the archive whose restore is open, from the folder of its id that
    restore-store-steps mounts read-only (bpbackup.restore.OPEN_ID); None when there is no
    such folder or no id in it (no restore open). Refused: a folder or file that is not
    this user's alone (_owned), a link, an id not in the form bp writes. Review round 2 of
    the follow-ups: the High finding (the mount) and Low 2 (the owner and mode)."""
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(f"the folder of the open restore's id {folder} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f"the folder of the open restore's id {folder} is not a directory")
    _owned(info, folder, "the folder of the open restore's id", uid)
    text = _read_line(os.path.join(folder, OPEN_ID_FILE), "the open restore's id", uid)
    if text is None:
        return None
    if not SHA256.fullmatch(text):
        raise Refused(f"the open restore's id in {folder} is not in the form bp restore "
                      f"writes")
    return text


def standing(image: str, state: str = STATE, uid: int | None = None) -> tuple[str, str | None]:
    """(relation, data version) of the data in ``state`` to the image's version, the
    record of a restore of older data included: with no version file, that record gives
    the data's version, and the relation is "restoring" while the restore loads the stores
    and "restored" after that. Its own version's data (the record of a newer release's
    restore, for going back to this one) stands as "none": a restore."""
    data = data_version(state, uid)
    if data is not None:
        return relation(image, data), data
    found = restored(state, uid)
    if found is None:
        return "none", None
    rel = relation(image, found.version)
    if rel == "same":
        return "none", None
    if rel == "newer":
        return "newer", found.version
    return ("restoring" if found.phase == "loading" else "restored"), found.version


def covered_volumes(rows: list[Row]) -> list[str]:
    """The volumes part's volumes (see above): the targets of the table's rows of kind files
    and sqlite, the secrets aside. init and bp upgrade begin mount each read-only at
    layout.volume_path (tests/unit/test_compose_config.py pins both mounts)."""
    return [r.target for r in rows if r.kind in FILE_KINDS and r.target != PRIVATE_TARGET]


def _times(info: os.stat_result) -> int:
    """An entry's change time: st_ctime_ns alone (review round 1 of the follow-ups, finding
    1). Its owner can set st_mtime to any time, as a restore does with the times an archive
    holds, but not st_ctime, which every write, chmod, chown and rename moves to now."""
    return info.st_ctime_ns


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW \
    | getattr(os, "O_CLOEXEC", 0)


def _oserror(what: str, path: str, exc: OSError) -> Refused:
    if isinstance(exc, FileNotFoundError) or exc.errno in (errno.ELOOP, errno.ENOTDIR):
        return Refused(f"{what} {path} changed while it was read; stop what writes it")
    return Refused(f"{what} {path} cannot be read: {exc.strerror or exc.__class__.__name__}")


def _open_dir(name: str, dir_fd: int | None) -> int:
    """A descriptor of the folder ``name`` (relative to ``dir_fd``), never through a link:
    O_DIRECTORY and O_NOFOLLOW, so a folder swapped for a link or a file is refused by the
    kernel, not followed (review round 1 of the follow-ups, finding 6)."""
    return os.open(name, _DIR_FLAGS, dir_fd=dir_fd)


def _scan(fd: int, path: str, what: str, skip: frozenset[str],
          seen: list[int]) -> tuple[int, list[str]]:
    """(newest change time, names of the folders) of the entries in the open folder ``fd``,
    each read with fstatat on that descriptor, links never followed."""
    newest, folders = 0, []
    try:
        with os.scandir(fd) as entries:
            found = list(entries)
    except OSError as exc:
        raise _oserror(what, path, exc) from None
    for entry in found:
        if entry.name in skip:
            continue
        seen[0] += 1
        if seen[0] > WALK_LIMIT:
            raise Refused(f"{what} holds more than {WALK_LIMIT} entries, more than the check "
                          f"of the backup before an upgrade reads")
        try:
            info = os.stat(entry.name, dir_fd=fd, follow_symlinks=False)
        except OSError as exc:
            raise _oserror(what, os.path.join(path, entry.name), exc) from None
        newest = max(newest, _times(info))
        if stat.S_ISDIR(info.st_mode):
            folders.append(entry.name)
    return newest, folders


def _walk(root_fd: int, root: str, what: str, skip: frozenset[str], listable_only: bool,
          seen: list[int]) -> int:
    """The newest change time of every entry below the open folder ``root_fd`` (not of the
    folder itself), depth first, each folder opened through its parent's descriptor, links
    never followed; ``skip`` (names directly in the root) left out with all they hold. A
    folder that cannot be opened for listing: refused, or with ``listable_only`` its own
    time and nothing below it. ``seen`` counts the entries across one fingerprint. The
    descriptors open at once are one per level, the root's included (the caller's)."""
    newest, folders = _scan(root_fd, root, what, skip, seen)
    stack: list[tuple[int, str, list[str]]] = [(root_fd, root, folders)]
    try:
        while stack:
            fd, path, todo = stack[-1]
            if not todo:
                stack.pop()
                if fd != root_fd:
                    os.close(fd)
                continue
            name = todo.pop()
            child = os.path.join(path, name)
            try:
                child_fd = _open_dir(name, fd)
            except PermissionError:
                if listable_only:
                    continue
                raise Refused(f"{what} {child} cannot be listed") from None
            except OSError as exc:
                raise _oserror(what, child, exc) from None
            try:
                found, below = _scan(child_fd, child, what, frozenset(), seen)
            except BaseException:
                os.close(child_fd)
                raise
            newest = max(newest, found)
            stack.append((child_fd, child, below))
    finally:
        for fd, _path, _todo in stack:
            if fd != root_fd:
                os.close(fd)
    return newest


def _stat_in(dir_fd: int, name: str, path: str, what: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _oserror(what, path, exc) from None


def state_newest(state: str, uid: int | None = None) -> int:
    """The state part of the fingerprint (see above); 0 when the volume holds nothing below
    its root."""
    try:
        fd = _open_dir(state, None)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) or exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refused(f"the state volume {state} is not a directory") from None
        raise _oserror("the state volume", state, exc) from None
    try:
        _owned(os.fstat(fd), state, "the state volume", uid)
        folder = os.path.join(state, FIRSTSTART_DIR)
        info = _stat_in(fd, FIRSTSTART_DIR, folder, "first start's folder")
        if info is not None:
            if not stat.S_ISDIR(info.st_mode):
                raise Refused(f"first start's folder {folder} is not a directory")
            _owned(info, folder, "first start's folder", uid)
            log = os.path.join(state, *FIRSTSTART_LOG)
            try:
                sub = _open_dir(FIRSTSTART_DIR, fd)
            except OSError as exc:
                raise _oserror("first start's folder", folder, exc) from None
            try:
                info = _stat_in(sub, FIRSTSTART_LOG[1], log, "first start's log")
            finally:
                os.close(sub)
            if info is not None:
                if not stat.S_ISREG(info.st_mode):
                    raise Refused(f"first start's log {log} is not a regular file")
                _owned(info, log, "first start's log", uid)
        return _walk(fd, state, "the state volume", STATE_SKIP, False, [0])
    finally:
        os.close(fd)


def volumes_newest(paths: list[str]) -> int:
    """The volumes part of the fingerprint (see above): each volume's root and what this
    user can list below it. A root this user cannot open for listing counts with its own
    times (read with lstat: it is a mount point)."""
    newest = 0
    seen = [0]
    for path in paths:
        try:
            fd = _open_dir(path, None)
        except PermissionError:
            fd = None
        except FileNotFoundError:
            raise Refused(f"the volume {path} is not mounted") from None
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise Refused(f"the volume {path} is not a directory") from None
            raise _oserror("the volume", path, exc) from None
        if fd is None:
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise _oserror("the volume", path, exc) from None
            if not stat.S_ISDIR(info.st_mode):
                raise Refused(f"the volume {path} is not a directory")
            newest = max(newest, _times(info))
            continue
        try:
            newest = max(newest, _times(os.fstat(fd)),
                         _walk(fd, path, "the volume", frozenset(), True, seen))
        finally:
            os.close(fd)
    return newest


def fingerprint(state: str, volumes: list[str] | None = None, uid: int | None = None) -> str:
    """"state=<ns> volumes=<ns>" (see above); "volumes=-" without the volumes."""
    part = UNBOUND if volumes is None else str(volumes_newest(volumes))
    return f"state={state_newest(state, uid)} volumes={part}"


def _parts(print_: str, now_ns: int | None = None) -> tuple[int, int | None]:
    """The two times of a fingerprint. Refused: one not in the form bp writes, or later than
    the clock (review round 1 of the follow-ups, finding 5): no change time of an entry is
    later than now, and a later one would make every change after it look older, so a
    damaged or forged value fails closed."""
    if not re.fullmatch(FINGERPRINT, print_):
        raise Refused("the fingerprint of the data is not in the form bp upgrade writes")
    state_part, volumes_part = (p.split("=", 1)[1] for p in print_.split(" "))
    parts = int(state_part), None if volumes_part == UNBOUND else int(volumes_part)
    limit = time.time_ns() if now_ns is None else now_ns
    if any(p is not None and p > limit for p in parts):
        raise Refused("the fingerprint of the data is later than the clock; nothing can be "
                      "compared with it. Start the upgrade again: it takes a new backup")
    return parts


def changed_since(print_: str, state: str, volumes: list[str] | None = None,
                  uid: int | None = None) -> bool:
    """True when the data changed after ``print_`` was taken: a newest time now later than
    the one it carries. The volumes are compared only when both name them.

    It reads change times, so it holds only while nothing but a start of the stack writes a
    covered volume between the fingerprint and the check. SQLite reading a live WAL database
    where it may write can move them: it writes its read mark into the -shm file, and it
    creates -wal and -shm again where they are missing, which moves the volume root's change
    time. Every covered volume a one-shot of the upgrade profile mounts, it mounts read-only
    (tests/unit/test_backup_compose.py, fingerprint_write_violations)."""
    then_state, then_volumes = _parts(print_)
    if state_newest(state, uid) > then_state:
        return True
    if volumes is None or then_volumes is None:
        return False
    return volumes_newest(volumes) > then_volumes


def evidence_path(state: str, old: str) -> str:
    if not VERSION.fullmatch(old):
        raise Refused("not a version")
    return os.path.join(state, EVIDENCE_DIR, old)


def evidence(state: str, old: str, uid: int | None = None) -> Record | None:
    """The record of the backup taken of the data at version ``old`` before it is
    upgraded, or None when none was recorded. Refused: a record that is not one line in the
    form the pre-upgrade one-shot writes, or that cannot be read."""
    path = evidence_path(state, old)
    if not _folder(os.path.dirname(path), "the folder of the pre-upgrade backups' records",
                   uid):
        return None
    text = _read_line(path, "the record of the pre-upgrade backup", uid)
    if text is None:
        return None
    m = EVIDENCE.fullmatch(text)
    if not m:
        raise Refused(f"the record of the pre-upgrade backup {path} is not in the form "
                      f"bp upgrade backup writes")
    return Record(m.group(1), m.group(2), m.group(3))


def backup_status(state: str, old: str, uid: int | None = None,
                  volumes: list[str] | None = None) -> tuple[str, Record | None]:
    """("none", None) when no backup of the data at ``old`` is recorded, ("current", record)
    when one is and the data has not changed since it began (changed_since: the state
    volume, and ``volumes`` when given), ("stale", record) when it has: a start of the old
    release came after the backup."""
    found = evidence(state, old, uid)
    if found is None:
        return "none", None
    return ("stale" if changed_since(found.fingerprint, state, volumes, uid)
            else "current"), found


def write_evidence(state: str, old: str, archive: str, sha256: str,
                   print_: str | None = None) -> None:
    """Record that ``archive`` (with ``sha256``) holds the data at version ``old`` as it was
    when ``print_`` was taken (default: the state volume's fingerprint now, "volumes=-"):
    written beside its name, flushed, then renamed, so first start never reads half a
    record."""
    print_ = fingerprint(state) if print_ is None else print_
    _parts(print_)
    line = f"{archive} {sha256} {print_}"
    if not EVIDENCE.fullmatch(line):
        raise Refused("the archive's name or hash is not in the form a record holds")
    path = evidence_path(state, old)
    folder = os.path.dirname(path)
    try:
        os.mkdir(folder, MODE_DIR)
    except FileExistsError:
        pass
    if not _folder(folder, "the folder of the pre-upgrade backups' records"):
        raise Refused(f"{folder} cannot be made")
    write_atomic(folder, old, (line + "\n").encode("ascii"), MODE_FILE)


def rebind(state: str, old: str) -> Record:
    """Bind the record of the backup of ``old`` to the state volume as it is now, with
    "volumes=-" (see above). First start of the new release calls it when it stops before
    the upgrade is complete: what it wrote itself (its log) does not make the backup stale,
    and the upgrade command resumes."""
    found = evidence(state, old)
    if found is None:
        raise Refused(f"no backup of the data of version {old} is recorded")
    write_evidence(state, old, found.archive, found.sha256)
    return Record(found.archive, found.sha256, fingerprint(state))
