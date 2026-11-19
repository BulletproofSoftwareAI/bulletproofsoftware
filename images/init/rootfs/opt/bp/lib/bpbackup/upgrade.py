"""The version of the data against the image's, and the backup taken before an upgrade
(plan Task 8.1).

Files of the state volume (/state, firststart's; init reads it at /mnt/volumes/state):

  version              the version of the stack's data: one line, x.y.z or x.y.z-tag. First
                       start (bin/init, `init stores`) writes it, atomically, only after every
                       store step and every migration has succeeded. It is absent on a new
                       install and after a restore: the state volume is not in an archive.
  pre-upgrade/<old>    written by the pre-upgrade one-shot (`bp upgrade backup`) once the
                       archive of the data at version <old> is complete, as one line
                       "<archive> <sha256> log=<fingerprint>". init runs its steps on data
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

The fingerprint (review 1 of Task 8.1, finding 2) is the size and the modification time, in
nanoseconds, of first start's log, <state>/firststart/log, or "none" when there is none:
every start of every release appends to that log (a line per store step, run or skipped),
so a start of the old release after the backup makes the record stale, and the upgrade
command then takes a new backup. First start of the new release appends to it as well; it
binds the record to the log again when it stops before the upgrade is complete (rebind), so
running the upgrade command again resumes with the same backup.

Every file read here must be a regular file of at most one short line, owned by the user
who reads it (the state volume's owner, 7000) and writable by no one else (review 1,
finding 4). Versions compare by semantic-version precedence (layout.version_key):
numerically, and a pre-release such as 1.2.0-dev sorts below 1.2.0. A version that is not
x.y.z or x.y.z-tag is refused, never guessed at. bin/init reaches these functions through
lib/bpversion.
"""

from __future__ import annotations

import os
import re
import stat
from typing import NamedTuple

from .layout import VERSION, Refused, version_key, write_atomic

STATE = "/state"
VERSION_NAME = "version"
EVIDENCE_DIR = "pre-upgrade"
RESTORED_NAME = "restored"
# What every start writes (see above): first start's log, in its marker directory.
FINGERPRINT_OF = ("firststart", "log")
FINGERPRINT = r"none|[0-9]{1,20}:[0-9]{1,25}"
# An archive name the pre-upgrade one-shot gives (layout.ARCHIVE_NAME, with the prefix).
EVIDENCE = re.compile(r"(pre-upgrade-[A-Za-z0-9][A-Za-z0-9._+-]{0,138}\.tar\.zst) "
                      rf"([0-9a-f]{{64}}) log=({FINGERPRINT})")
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


def fingerprint(state: str) -> str:
    """What every start changes (see above): "<size>:<mtime_ns>" of first start's log, or
    "none" when there is no log."""
    path = os.path.join(state, *FINGERPRINT_OF)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "none"
    except OSError as exc:
        raise Refused(f"first start's log {path} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"first start's log {path} is not a regular file")
    return f"{info.st_size}:{info.st_mtime_ns}"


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


def backup_status(state: str, old: str, uid: int | None = None) -> tuple[str, Record | None]:
    """("none", None) when no backup of the data at ``old`` is recorded, ("current", record)
    when one is and the data has not changed since (its fingerprint is the data's now),
    ("stale", record) when it has: a start of the old release came after the backup."""
    found = evidence(state, old, uid)
    if found is None:
        return "none", None
    return ("current" if found.fingerprint == fingerprint(state) else "stale"), found


def write_evidence(state: str, old: str, archive: str, sha256: str,
                   print_: str | None = None) -> None:
    """Record that ``archive`` (with ``sha256``) holds the data at version ``old`` as it is
    now (``print_``, default: its fingerprint now): written beside its name, flushed, then
    renamed, so first start never reads half a record."""
    line = f"{archive} {sha256} log={fingerprint(state) if print_ is None else print_}"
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
    """Bind the record of the backup of ``old`` to the data as it is now. First start of
    the new release calls it when it stops before the upgrade is complete: what it wrote
    itself (its log) does not make the backup stale, and the upgrade command resumes."""
    found = evidence(state, old)
    if found is None:
        raise Refused(f"no backup of the data of version {old} is recorded")
    write_evidence(state, old, found.archive, found.sha256)
    return Record(found.archive, found.sha256, fingerprint(state))
