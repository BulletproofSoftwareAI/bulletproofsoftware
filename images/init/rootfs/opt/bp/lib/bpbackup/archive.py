"""The archive: its manifest, the archive from the parts, and an archive back into parts.

Parts. While a backup runs, <backups>/.staging holds one folder per saved row of the backup
table, written by that row's one-shot as the row's own uid: regular files only, directly in
the folder, each 0640 with the tools' group, and last of all an empty file named "complete".
  files, sqlite      files.tar, meta.json                        (files.py)
  qdrant-snapshot    <collection>.snapshot ..., collections      (qdrant.py)
  pg-dump            <database>.dump ..., databases              (compose.yaml, backup-postgres)
A part with no "complete" was not finished and nothing is made from it.

The archive, <name>.tar.zst, mode 0600, is a tar (strictar) compressed with zstd:
  manifest.json                    first
  parts/<service>/<file> ...       in the manifest's order
The manifest names the format, the version of the data in it ("version"), the version whose
image and table wrote it ("written_by"), the time, every part file with its size and
SHA-256, and every row that is not in the archive with its reason. The two versions are the
same, except in the archive the upgrade profile writes before an upgrade (Task 8.1): the new
release's exporters and table save the data of the old release, so "version" is the old
one and "written_by" the new one (review 1 of Task 8.1, finding 3).

Reading an archive (``unpack``) trusts nothing in it. Its name must be a plain file name in
the backups volume. The manifest comes first and is at most MAX_MANIFEST bytes; the stream is
cut off as soon as it has given more bytes than the manifest accounts for, so a file that
expands without end is refused early. Every member must be a regular file the manifest
lists, in its order, with its size; each is hashed while it is written to <backups>/.restore,
and one wrong hash removes everything that was unpacked. An archive is restored only by the
version whose table wrote it ("written_by"): another table may not save the same rows. Its
data must be of that version or, for the archive of an upgrade, older (docs/backup.md, "Go
back"); a restore does not migrate. Every other archive is refused: one of newer data, one
another version wrote (restore it with that version, then upgrade).
"""

from __future__ import annotations

import compression.zstd as zstd
import contextlib
import fcntl
import hashlib
import io
import json
import os
import stat
import time
from typing import Iterator

from . import strictar
from .layout import (ARCHIVE_NAME, CHUNK, COMPLETE, MODE_ARCHIVE, PART_FILE, RESTORE,
                     RUN_NAME, STAGING, SUFFIX, UTC_TEXT, BpError, Refused, is_temporary,
                     make_dir, open_regular, part_modes, real_dir, remove_tree, utc_stamp,
                     utc_text, version_key, write_atomic)
from .strictar import FILE, Member
from .table import NAME, Row

FORMAT = "bp-backup/1"
MANIFEST = "manifest.json"
RUN = "run"
SKIP = "skip"
VERIFIED = "verified"
# The archive's SHA-256 alone, for the Postgres one-shot's shell script (a dot: never a
# service's part folder).
SHA_FILE = "archive.sha256"
MAX_MANIFEST = 4 * 1024 * 1024
MAX_PART_FILES = 10_000
# What a restore accepts in total, uncompressed: a guard against an archive that claims
# more than any volume holds, not a size anyone is expected to reach.
MAX_TOTAL = 1024 ** 4
HEADER_ROOM = 4 * strictar.BLOCK
# Members of an archive: the manifest and every part file of every row.
MAX_MEMBERS = 1_000_000
# A run whose parts were written this recently is taken to be running, and a second
# backup is refused (review 1, finding 11). Every exporter writes its part as it goes and
# compose starts the next one-shot within seconds; one that writes nothing for a while (a
# Qdrant snapshot being made) holds the run's lock instead (hold_run).
FRESH_S = 120


# --- a backup run -----------------------------------------------------------------------


def clear_leftovers(backups: str) -> list[str]:
    """Remove what a killed backup left in the backups volume: its parts and an archive
    that was not finished (a dot-name ending in .tmp.<pid>). Returns what was removed."""
    removed = []
    if remove_tree(os.path.join(backups, STAGING)):
        removed.append(STAGING)
    for name in sorted(os.listdir(backups)):
        if name.startswith(".") and ".tmp." in name and name not in (STAGING, RESTORE):
            remove_tree(os.path.join(backups, name))
            removed.append(name)
    return removed


def _running(backups: str) -> str | None:
    """Why the run in .staging looks alive, or None: one of its one-shots holds the run's
    lock (hold_run), or something of it was written in the last FRESH_S seconds."""
    staging = os.path.join(backups, STAGING)
    try:
        fd = os.open(os.path.join(staging, RUN), os.O_RDONLY | os.O_NOFOLLOW
                     | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        fd = None
    if fd is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "one of its one-shots is at work"
        finally:
            os.close(fd)
    newest = None
    for folder, dirs, names in os.walk(staging):
        for name in [folder, *(os.path.join(folder, n) for n in dirs + names)]:
            try:
                mtime = os.lstat(name).st_mtime
            except OSError:
                continue
            newest = mtime if newest is None else max(newest, mtime)
    if newest is None:
        return None
    ago = time.time() - newest
    if ago < FRESH_S:
        return f"its parts were written {max(0, int(ago))} s ago"
    return None


@contextlib.contextmanager
def hold_run(backups: str) -> Iterator[None]:
    """The open run's lock, shared, for as long as an exporter or the assembler works on
    it: a backup begun meanwhile sees it and is refused (begin)."""
    fd = open_regular(os.path.join(backups, STAGING, RUN))
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def begin(backups: str, version: str, now: float, name: str | None = None,
          skip: bool = False, extra: dict | None = None) -> dict:
    """Open a backup run: clear the leftovers of a killed one and make the parts folder
    with the run's record. ``name`` is the archive's name without .tar.zst (default
    bp-<version>-<UTC>). ``skip`` opens a run with nothing to do: every exporter and the
    assembler then end at once, successfully (an unattended run, Task 8.1)."""
    real_dir(backups, "the backups volume at")
    name = name or f"bp-{version}-{utc_stamp(now)}"
    if not RUN_NAME.fullmatch(name) or not ARCHIVE_NAME.fullmatch(name + SUFFIX):
        raise BpError("the backup's name may hold letters, digits, '.', '_', '+' and '-' only",
                      2)
    running = _running(backups)
    if running:
        raise Refused(f"another backup is running: {running}. Wait for it to end; a run that "
                      f"was killed is cleared by the next backup once nothing of it was "
                      f"written for {FRESH_S} s")
    removed = clear_leftovers(backups)
    staging = os.path.join(backups, STAGING)
    make_dir(staging)
    run = {**(extra or {}), "name": name, "version": version, "created": utc_text(now),
           "skip": bool(skip), "removed": removed}
    write_atomic(staging, RUN, (json.dumps(run, sort_keys=True) + "\n").encode())
    if skip:
        write_atomic(staging, SKIP, b"")
    return run


def read_run(backups: str) -> dict:
    """The record of the open backup run; BpError when none is open."""
    path = os.path.join(backups, STAGING, RUN)
    try:
        with os.fdopen(open_regular(path), "rb") as f:
            run = json.loads(f.read(65536).decode("ascii"))
    except (BpError, ValueError, UnicodeDecodeError):
        raise BpError("no backup run is open in the backups volume: start the backup with "
                      "the backup service, which opens one", 2) from None
    if type(run) is not dict or not isinstance(run.get("name"), str) \
            or not RUN_NAME.fullmatch(run["name"]) or not isinstance(run.get("version"), str):
        raise BpError("the record of the backup run cannot be used; start the backup again", 2)
    return run


def skipped(backups: str) -> bool:
    return os.path.lexists(os.path.join(backups, STAGING, SKIP))


def part_dir(backups: str, service: str, folder: str = STAGING) -> str:
    if not NAME.fullmatch(service):
        raise BpError("invalid service name", 2)
    return os.path.join(backups, folder, service)


def new_part(backups: str, service: str, target: str) -> str:
    """This exporter's own, empty part folder (an older one of its own is replaced), with
    the folder mode of the row's target (layout.part_modes)."""
    path = part_dir(backups, service)
    remove_tree(path)
    make_dir(path, part_modes(target)[0])
    return path


def part_files(path: str) -> list[tuple[str, int]]:
    """(name, size) of every file of a finished part, by name. BpError when the part is
    missing, unfinished, or holds anything but regular files with plain names."""
    try:
        info = os.lstat(path)
    except OSError:
        raise BpError(f"the part {os.path.basename(path)} is missing: its one-shot did not "
                      f"run") from None
    if not stat.S_ISDIR(info.st_mode):
        raise BpError(f"the part {os.path.basename(path)} is not a folder")
    names = sorted(n for n in os.listdir(path) if not is_temporary(n))
    if COMPLETE not in names:
        raise BpError(f"the part {os.path.basename(path)} was not finished")
    out = []
    for name in names:
        if name == COMPLETE:
            continue
        if not PART_FILE.fullmatch(name):
            raise BpError(f"the part {os.path.basename(path)} holds a file with a name bp "
                          f"does not accept")
        info = os.lstat(os.path.join(path, name))
        if not stat.S_ISREG(info.st_mode):
            raise BpError(f"the part {os.path.basename(path)} holds {name}, which is not a "
                          f"regular file")
        out.append((name, info.st_size))
    if len(out) > MAX_PART_FILES:
        raise BpError(f"the part {os.path.basename(path)} holds more than {MAX_PART_FILES} "
                      f"files")
    return out


def _hash_file(path: str, size: int) -> str:
    digest = hashlib.sha256()
    with os.fdopen(open_regular(path), "rb") as f:
        left = size
        while left:
            chunk = f.read(min(CHUNK, left))
            if not chunk:
                raise BpError(f"{path} became shorter while it was read")
            digest.update(chunk)
            left -= len(chunk)
    return digest.hexdigest()


class _Hashing:
    """Reads a file and hashes what was read."""

    def __init__(self, f):
        self.f = f
        self.digest = hashlib.sha256()

    def read(self, n: int = -1) -> bytes:
        data = self.f.read(n)
        self.digest.update(data)
        return data


def assemble(backups: str, rows: list[Row], uid: int | None = None,
             written_by: str | None = None) -> dict:
    """Make <backups>/<name>.tar.zst from the finished parts of the open run, then remove
    the parts. Returns {"name", "path", "size", "sha256", "manifest"}. Nothing is published
    unless every saved row's part is there and complete; a part that changes between the
    manifest and the archive stops the run. ``written_by`` is the version of the image
    that assembles (and whose table ``rows`` is), default the run's version."""
    run = read_run(backups)
    written_by = run["version"] if written_by is None else written_by
    try:
        version_key(run["version"]), version_key(written_by)
    except ValueError:
        raise BpError("the record of the backup run cannot be used; start the backup again",
                      2) from None
    uid = os.geteuid() if uid is None else uid
    final = os.path.join(backups, run["name"] + SUFFIX)
    if os.path.lexists(final):
        raise BpError(f"{run['name'] + SUFFIX} exists already; nothing was overwritten")
    saved = []
    for row in rows:
        if not row.saved:
            continue
        path = part_dir(backups, row.service)
        entries = [{"name": name, "size": size,
                    "sha256": _hash_file(os.path.join(path, name), size)}
                   for name, size in part_files(path)]
        saved.append({"service": row.service, "kind": row.kind, "target": row.target,
                      "files": entries})
    manifest = {
        "format": FORMAT, "name": run["name"], "version": run["version"],
        "written_by": written_by, "created": run["created"], "rows": saved,
        "not_included": [{"service": r.service, "target": r.target, "reason": r.reason}
                         for r in rows if not r.saved]}
    text = (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode()
    if len(text) > MAX_MANIFEST:
        raise BpError("the manifest is larger than a restore accepts")
    tmp = os.path.join(backups, f".{run['name']}{SUFFIX}.tmp.{os.getpid()}")
    digest = hashlib.sha256()
    mtime = 0
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as raw:
            os.fchmod(raw.fileno(), MODE_ARCHIVE)
            out = _Tee(raw, digest)
            with zstd.ZstdFile(out, "w") as packed:
                writer = strictar.Writer(packed)
                writer.add_file(Member(MANIFEST.encode(), FILE, 0o600, uid, 0, len(text), mtime),
                                io.BytesIO(text))
                for row in saved:
                    for entry in row["files"]:
                        name = f"parts/{row['service']}/{entry['name']}".encode()
                        source = os.path.join(part_dir(backups, row["service"]), entry["name"])
                        with os.fdopen(open_regular(source), "rb") as f:
                            hashing = _Hashing(f)
                            try:
                                writer.add_file(Member(name, FILE, 0o600, uid, 0,
                                                       entry["size"], mtime), hashing)
                            except EOFError:
                                raise BpError(f"the part file {row['service']}/{entry['name']} "
                                              f"changed while the archive was made") from None
                            if hashing.digest.hexdigest() != entry["sha256"]:
                                raise BpError(f"the part file {row['service']}/{entry['name']} "
                                              f"changed while the archive was made")
                writer.close()
            raw.flush()
            os.fsync(raw.fileno())
            size = raw.tell()
        os.link(tmp, final)  # never replaces a file that appeared meanwhile
        os.unlink(tmp)
    except FileExistsError:
        _forget(tmp)
        raise BpError(f"{run['name'] + SUFFIX} exists already; nothing was overwritten") from None
    except BaseException:
        _forget(tmp)
        raise
    remove_tree(os.path.join(backups, STAGING))
    _sync_dir(backups, run["name"] + SUFFIX)
    return {"name": run["name"] + SUFFIX, "path": final, "size": size,
            "sha256": digest.hexdigest(), "manifest": manifest}


class _Tee:
    """What zstd writes goes to the file and into the archive's own hash."""

    def __init__(self, raw, digest):
        self.raw, self.digest = raw, digest

    def write(self, data) -> int:
        self.digest.update(data)
        return self.raw.write(data)

    def flush(self) -> None:
        self.raw.flush()


def _forget(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _sync_dir(path: str, name: str) -> None:
    """Make the new entry ``name`` in the folder ``path`` durable. The file's own bytes were
    synced before it was linked in; without this sync its name can still be lost when the
    machine stops, so a failure here is an error, not a success (files.py syncs a restored
    volume's root the same way)."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    except OSError as exc:
        raise BpError(f"{name} was written to the backups volume, but the volume could not "
                      f"save it to disk ({exc.strerror or exc}); it can be lost if the machine "
                      f"stops now. Check the disk before relying on it") from None
    finally:
        os.close(fd)


# --- the archives in the volume ---------------------------------------------------------


def archive_path(backups: str, name: str) -> str:
    """The path of the archive ``name`` in the backups volume; Refused unless ``name`` is
    a plain archive file name (no folder, no leading dot)."""
    if not isinstance(name, str) or not ARCHIVE_NAME.fullmatch(name):
        raise Refused("an archive is named by its file name alone, ending in .tar.zst: "
                      "letters, digits, '.', '_', '+' and '-'")
    return os.path.join(backups, name)


def list_archives(backups: str) -> list[tuple[str, int, float]]:
    """(name, size, modification time) of every archive in the volume, by name."""
    real_dir(backups, "the backups volume at")
    out = []
    for name in sorted(os.listdir(backups)):
        if not ARCHIVE_NAME.fullmatch(name):
            continue
        info = os.lstat(os.path.join(backups, name))
        if stat.S_ISREG(info.st_mode):
            out.append((name, info.st_size, info.st_mtime))
    return out


def put(backups: str, name: str, source) -> tuple[int, str]:
    """Store the bytes of ``source`` as the archive ``name``, mode 0600; (size, SHA-256).
    An archive of that name is never replaced."""
    final = archive_path(backups, name)
    real_dir(backups, "the backups volume at")
    if os.path.lexists(final):
        raise Refused(f"{name} exists already in the backups volume; nothing was overwritten")
    tmp = os.path.join(backups, f".{name}.tmp.{os.getpid()}")
    digest = hashlib.sha256()
    size = 0
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), MODE_ARCHIVE)
            while True:
                chunk = source.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        if size == 0:
            raise BpError("nothing arrived on standard input; no archive was stored", 2)
        os.link(tmp, final)
        os.unlink(tmp)
    except FileExistsError:
        _forget(tmp)
        raise Refused(f"{name} exists already in the backups volume; nothing was "
                      f"overwritten") from None
    except BaseException:
        _forget(tmp)
        raise
    _sync_dir(backups, name)
    return size, digest.hexdigest()


def get(backups: str, name: str, out) -> int:
    """Write the archive ``name`` to ``out``; returns its size."""
    path = archive_path(backups, name)
    try:
        fd = open_regular(path)
    except BpError:
        raise BpError(f"there is no archive named {name} in the backups volume") from None
    size = 0
    with os.fdopen(fd, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            out.write(chunk)
            size += len(chunk)
    out.flush()
    return size


# --- reading an archive -----------------------------------------------------------------


class _Capped:
    """A read-only stream that refuses to give more than ``limit`` bytes."""

    def __init__(self, stream, limit: int):
        self.stream = stream
        self.limit = limit
        self.given = 0

    def read(self, n: int = -1) -> bytes:
        room = self.limit - self.given
        if room <= 0:
            raise Refused("the archive holds more than its manifest accounts for; it is "
                          "larger than it says")
        data = self.stream.read(room if n is None or n < 0 else min(n, room))
        self.given += len(data)
        return data


def check_manifest(manifest: object, version: str) -> dict:
    """The manifest when it is one this image can restore; Refused otherwise."""
    if type(manifest) is not dict or manifest.get("format") != FORMAT:
        raise Refused(f"the archive's manifest is not a {FORMAT} manifest")
    theirs = manifest.get("version")
    # An archive of Task 8.2's first format names one version: its data's and its writer's.
    writer = manifest.get("written_by", theirs)
    try:
        newer = version_key(theirs) > version_key(version)
        older = version_key(theirs) < version_key(version)
        mine = version_key(writer) == version_key(version)
        backwards = version_key(writer) < version_key(theirs)
    except (ValueError, TypeError, AttributeError):
        raise Refused("the archive's manifest names no usable version") from None
    if backwards:
        raise Refused("the archive's manifest names a writer older than its data")
    if newer:
        raise Refused(f"the archive was written by version {theirs}, which is newer than this "
                      f"image ({version}); restore it with that version or a later one")
    # Task 8.1: only the table that wrote an archive restores it; this one saves other rows
    # or the same rows another way (review 1, finding 3). And a restore does not migrate.
    if not mine:
        if writer != theirs:
            raise Refused(f"the archive holds the data of version {theirs} and was written by "
                          f"version {writer} before an upgrade; only version {writer} "
                          f"restores it (docs/backup.md, \"Go back\")")
        if older:
            raise Refused(f"the archive was written by version {theirs}, which is older than "
                          f"this image ({version}); restore it with version {theirs}, then "
                          f"upgrade (docs/backup.md, \"Upgrades\")")
    # bp restore prints it: only the form utc_text writes, never the maker's own text.
    created = manifest.get("created")
    if type(created) is not str or not UTC_TEXT.fullmatch(created):
        raise Refused("the archive's manifest names no creation time in the form "
                      "2026-11-18T11:06:40Z")
    rows = manifest.get("rows")
    if type(rows) is not list:
        raise Refused("the archive's manifest lists no rows")
    seen: set[str] = set()
    total = count = 0
    for row in rows:
        if type(row) is not dict or not isinstance(row.get("service"), str) \
                or not NAME.fullmatch(row["service"]) or row["service"] in seen \
                or not isinstance(row.get("kind"), str) or not isinstance(row.get("target"), str) \
                or type(row.get("files")) is not list:
            raise Refused("the archive's manifest has a malformed row")
        seen.add(row["service"])
        names: set[str] = set()
        for entry in row["files"]:
            if type(entry) is not dict or not isinstance(entry.get("name"), str) \
                    or not PART_FILE.fullmatch(entry["name"]) or entry["name"] in names \
                    or entry["name"] == COMPLETE \
                    or type(entry.get("size")) is not int or entry["size"] < 0 \
                    or not isinstance(entry.get("sha256"), str) \
                    or len(entry["sha256"]) != 64 \
                    or any(c not in "0123456789abcdef" for c in entry["sha256"]):
                raise Refused("the archive's manifest has a malformed file entry")
            names.add(entry["name"])
            total += entry["size"]
            count += 1
        if len(names) > MAX_PART_FILES:
            raise Refused("the archive's manifest lists too many files for one row")
    if total > MAX_TOTAL:
        raise Refused("the archive's manifest accounts for more bytes than a restore accepts")
    manifest["_total"], manifest["_count"] = total, count
    return manifest


def check_rows(manifest: dict, rows: list[Row]) -> None:
    """Every row of the archive is a saved row of this image's table, with the same kind
    and volume: a restore never guesses what to do with a part."""
    table = {r.service: r for r in rows if r.saved}
    for row in manifest["rows"]:
        mine = table.get(row["service"])
        if mine is None:
            raise Refused(f"the archive holds a part for {row['service']}, which this image's "
                          f"backup table does not save; nothing was restored")
        if (mine.kind, mine.target) != (row["kind"], row["target"]):
            raise Refused(f"the archive saved {row['service']} as {row['kind']} of "
                          f"{row['target']}; this image's table says {mine.kind} of "
                          f"{mine.target}; nothing was restored")


def unpack(backups: str, name: str, version: str, rows: list[Row]) -> dict:
    """Check the archive ``name`` and unpack its parts into <backups>/.restore, each file
    0640 for the tools' group. Returns the manifest. On any refusal or failure .restore is
    removed again, so no part of an archive that was not accepted whole is ever used."""
    path = archive_path(backups, name)
    real_dir(backups, "the backups volume at")
    try:
        fd = open_regular(path)
    except BpError:
        raise Refused(f"there is no archive named {name} in the backups volume (bp archive "
                      f"list shows what is there)") from None
    restore = os.path.join(backups, RESTORE)
    remove_tree(restore)
    archive_digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "rb") as raw:
            hashed = _HashedSource(raw, archive_digest)
            try:
                packed = zstd.ZstdFile(hashed, "r")
            except (zstd.ZstdError, OSError, EOFError):
                raise Refused("the archive is not a zstd stream") from None
            with packed:
                capped = _Capped(packed, MAX_MANIFEST + HEADER_ROOM)
                manifest = _unpack_stream(capped, backups, version, rows)
            # What follows the compressed stream is hashed too, so the record names the
            # file as it is.
            while hashed.read(CHUNK):
                pass
    except (zstd.ZstdError, EOFError):
        remove_tree(restore)
        raise Refused("the archive is damaged: its zstd stream cannot be read") from None
    except BaseException:
        remove_tree(restore)
        raise
    record = {"archive": name, "sha256": archive_digest.hexdigest(),
              "manifest": {k: v for k, v in manifest.items() if not k.startswith("_")}}
    write_atomic(restore, SHA_FILE, (record["sha256"] + "\n").encode())
    write_atomic(restore, VERIFIED, (json.dumps(record, sort_keys=True) + "\n").encode())
    return record


class _HashedSource:
    """The archive file as zstd reads it, hashed as it goes."""

    def __init__(self, raw, digest):
        self.raw, self.digest = raw, digest

    def read(self, n: int = -1) -> bytes:
        data = self.raw.read(n)
        self.digest.update(data)
        return data

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def writable(self) -> bool:
        return False

    @property
    def closed(self) -> bool:
        return self.raw.closed

    def close(self) -> None:
        pass


def _unpack_stream(capped: _Capped, backups: str, version: str, rows: list[Row]) -> dict:
    members = strictar.read(capped, MAX_MEMBERS)
    try:
        first, data = next(members)
    except StopIteration:
        raise Refused("the archive is empty") from None
    if first.name != MANIFEST.encode() or first.size > MAX_MANIFEST:
        raise Refused("the archive does not begin with a manifest of an accepted size")
    try:
        manifest = json.loads(data.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Refused("the archive's manifest is not JSON") from None
    manifest = check_manifest(manifest, version)
    check_rows(manifest, rows)
    expected = [(row["service"], entry) for row in manifest["rows"] for entry in row["files"]]
    capped.limit = (capped.given + manifest["_total"]
                    + (manifest["_count"] + 4) * 2 * strictar.BLOCK)
    restore = os.path.join(backups, RESTORE)
    make_dir(restore)
    # check_rows made each row's target the table's, so the secrets part is known here.
    modes = {row["service"]: part_modes(row["target"]) for row in manifest["rows"]}
    for row in manifest["rows"]:
        make_dir(os.path.join(restore, row["service"]), modes[row["service"]][0])
    position = 0
    for member, data in members:
        if position >= len(expected):
            raise Refused("the archive holds more members than its manifest lists")
        service, entry = expected[position]
        position += 1
        if member.kind != FILE or member.name != f"parts/{service}/{entry['name']}".encode():
            raise Refused("the archive's members are not the ones its manifest lists, in "
                          "its order")
        if member.size != entry["size"]:
            raise Refused(f"the archive's {service}/{entry['name']} is not the size its "
                          f"manifest states")
        digest = hashlib.sha256()
        dest = os.path.join(restore, service, entry["name"])
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = data.read(CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fchmod(out.fileno(), modes[service][1])
            os.fsync(out.fileno())
        if digest.hexdigest() != entry["sha256"]:
            raise Refused(f"the archive's {service}/{entry['name']} does not have the SHA-256 "
                          f"its manifest states; the archive is damaged or was changed")
    if position != len(expected):
        raise Refused("the archive holds fewer members than its manifest lists")
    return manifest


def read_verified(backups: str) -> dict:
    """The record of the archive that was unpacked into .restore; BpError when none is."""
    path = os.path.join(backups, RESTORE, VERIFIED)
    try:
        with os.fdopen(open_regular(path), "rb") as f:
            record = json.loads(f.read(MAX_MANIFEST + 65536).decode("utf-8"))
    except (BpError, ValueError, UnicodeDecodeError):
        raise BpError("no restore is open in the backups volume: start it with the restore "
                      "service, which checks and unpacks the archive first", 2) from None
    if type(record) is not dict or type(record.get("manifest")) is not dict \
            or not isinstance(record.get("sha256"), str) \
            or len(record["sha256"]) != 64 \
            or any(c not in "0123456789abcdef" for c in record["sha256"]):
        raise BpError("the record of the restore cannot be used; start the restore again", 2)
    return record
