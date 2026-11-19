"""The version of the data against the image's, and the backup taken before an upgrade
(plan Task 8.1).

Two files of the state volume (/state, firststart's; init reads it at /mnt/volumes/state):

  version              the version of the stack's data: one line, x.y.z or x.y.z-tag. First
                       start (bin/init, `init stores`) writes it, atomically, only after every
                       store step and every migration has succeeded. It is absent on a new
                       install and after a restore: the state volume is not in an archive.
  pre-upgrade/<old>    written by the pre-upgrade one-shot (`bp upgrade backup`) once the
                       archive of the data at version <old> is complete, as one line
                       "<archive> <sha256>". First start migrates data older than its image
                       only when this file exists for the data's version, so a migration
                       never runs on data that was not backed up first, whatever compose
                       started before it.

Versions compare by semantic-version precedence (layout.version_key): numerically, and a
pre-release such as 1.2.0-dev sorts below 1.2.0. A version that is not x.y.z or x.y.z-tag
is refused, never guessed at. bin/init reaches these functions through lib/bpversion.
"""

from __future__ import annotations

import os
import re
import stat

from .layout import VERSION, Refused, version_key, write_atomic

STATE = "/state"
VERSION_NAME = "version"
EVIDENCE_DIR = "pre-upgrade"
# An archive name the pre-upgrade one-shot gives (layout.ARCHIVE_NAME, with the prefix).
EVIDENCE = re.compile(r"(pre-upgrade-[A-Za-z0-9][A-Za-z0-9._+-]{0,138}\.tar\.zst) "
                      r"([0-9a-f]{64})")
MAX_LINE = 256
MODE_FILE = 0o600
MODE_DIR = 0o700
RELATIONS = ("none", "same", "older", "newer")


def _read_line(path: str, what: str) -> str | None:
    """The one line of the regular file ``path`` without its newline; None when it is
    absent. Refused: a link, anything but a regular file, a file that cannot be read."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(f"{what} {path} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"{what} {path} is not a regular file")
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


def data_version(state: str = STATE) -> str | None:
    """The version recorded in ``state``/version, or None when none is recorded. Refused:
    a file that cannot be read or does not hold a version."""
    path = os.path.join(state, VERSION_NAME)
    text = _read_line(path, "the data's version file")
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


def evidence_path(state: str, old: str) -> str:
    if not VERSION.fullmatch(old):
        raise Refused("not a version")
    return os.path.join(state, EVIDENCE_DIR, old)


def evidence(state: str, old: str) -> tuple[str, str] | None:
    """(archive, sha256) of the backup taken of the data at version ``old`` before it is
    upgraded, or None when none was recorded. Refused: a record that is not one line in the
    form the pre-upgrade one-shot writes."""
    path = evidence_path(state, old)
    try:
        info = os.lstat(os.path.dirname(path))
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f"{os.path.dirname(path)} is not a directory")
    text = _read_line(path, "the record of the pre-upgrade backup")
    if text is None:
        return None
    m = EVIDENCE.fullmatch(text)
    if not m:
        raise Refused(f"the record of the pre-upgrade backup {path} is not in the form "
                      f"bp upgrade backup writes")
    return m.group(1), m.group(2)


def write_evidence(state: str, old: str, archive: str, sha256: str) -> None:
    """Record that ``archive`` (with ``sha256``) holds the data at version ``old``: written
    beside its name, flushed, then renamed, so first start never reads half a record."""
    line = f"{archive} {sha256}"
    if not EVIDENCE.fullmatch(line):
        raise Refused("the archive's name or hash is not in the form a record holds")
    path = evidence_path(state, old)
    folder = os.path.dirname(path)
    try:
        os.mkdir(folder, MODE_DIR)
    except FileExistsError:
        pass
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f"{folder} is not a directory")
    write_atomic(folder, old, (line + "\n").encode("ascii"), MODE_FILE)
