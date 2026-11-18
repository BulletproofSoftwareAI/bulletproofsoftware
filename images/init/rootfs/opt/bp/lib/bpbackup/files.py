"""The kinds "files" and "sqlite": a volume into one tar by the volume's own uid, and back.

Saving (``export``) reads the volume and writes nothing into it (the one-shot mounts it
read-only). It walks from the volume's root one folder at a time through folder
descriptors, never following a link. A symbolic link is saved as a link: its target as
readlink gives it, absolute or leaving the volume included, never what it points at (review
1, finding 9). A file with several hard links is saved under each of its names as a
regular file of its own (the archive holds no hard link, and a restore refuses one). A
device, a FIFO, a socket or an entry owned by another uid stops the backup with the paths
named: a restore, which is never root, could not put it back as it was, and an archive
that is silently short is worse than none.
For the kind "sqlite", a regular file that starts with SQLite's header is copied through
SQLite's online backup into the part's folder and that copy goes into the tar, so the bytes
are one consistent database even while its service writes; the database's -wal, -shm and
-journal files are left out (the copy holds their content).

Putting back (``restore_into``) writes only regular files, folders and symbolic links, each
created new (O_EXCL, or symlinkat, which never replaces a name) below the volume's root
through folder descriptors opened with O_NOFOLLOW, so nothing in the tar can reach outside
the volume: a link is made, never followed, and a member below a link is refused (``scan``
before any volume is written, and the descent again while writing). Modes are restored
(permission bits only; a link has none of its own), owners must be the uid that runs the
restore, and a group is restored when the caller is in it (init restoring /secrets, with
every secret group).
"""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import stat
import urllib.parse
from typing import BinaryIO

from . import strictar
from .layout import (CHUNK, COMPLETE, COMPOSE, MODE_PART, BpError, Refused, is_temporary,
                     open_regular, write_atomic)
from .strictar import DIR, FILE, LINK, Member

TAR = "files.tar"
META = "meta.json"
SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
MAX_PROBLEMS = 20
# A files part may hold this many entries; more is refused on restore.
MAX_MEMBERS = 5_000_000
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
# The flag a restore leaves in a volume while it writes it (restore.py).
IN_PROGRESS = ".bp-restore-in-progress"


def _shown(path: bytes) -> str:
    return path.decode("utf-8", "backslashreplace")


def _is_sqlite(dir_fd: int, name: bytes) -> bool:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return False
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode) and os.read(fd, 16) == SQLITE_MAGIC
    except OSError:
        return False
    finally:
        os.close(fd)


def _beside(source: str) -> str | None:
    """The first of the database's -wal, -shm and -journal files that exists, or None."""
    for side in SQLITE_SIDECARS:
        try:
            os.lstat(source + side)
        except FileNotFoundError:
            continue
        except OSError:
            pass
        return source + side
    return None


def sqlite_copy(source: str, dest: str, service: str | None = None) -> None:
    """One consistent copy of the SQLite database ``source`` at ``dest``, through the
    online backup API. The source is opened read-only. When SQLite cannot open it that way
    (on a read-only volume it may not), it is opened as immutable, which takes no lock and
    reads no journal, and only when none of its -wal, -shm and -journal files exists: then
    no writer has it open and none left a journal behind. Otherwise the backup stops and
    says what to do; ``service`` is the one that writes the volume."""
    quoted = urllib.parse.quote(source)
    last: Exception | None = None
    for option in ("mode=ro", "mode=ro&immutable=1"):
        if "immutable" in option:
            side = _beside(source)
            if side is not None:
                who = service or "<the service that writes it>"
                raise BpError(
                    f"cannot copy the SQLite database {source}: SQLite cannot open it "
                    f"read-only here ({last.__class__.__name__ if last else 'refused'}), and "
                    f"{os.path.basename(side)} is beside it, so a writer has it open or did "
                    f"not close it cleanly and a copy without SQLite's locks could be torn. "
                    f"Stop the service: {COMPOSE} stop {who}, run the backup again, then "
                    f"{COMPOSE} start {who}")
        src = dst = None
        try:
            src = sqlite3.connect(f"file:{quoted}?{option}", uri=True, timeout=30)
            dst = sqlite3.connect(dest)
            src.backup(dst)
            verdict = dst.execute("PRAGMA quick_check").fetchone()
            if not verdict or verdict[0] != "ok":
                raise BpError(f"the copy of the database {source} does not pass SQLite's check")
            return
        except sqlite3.Error as exc:
            last = exc
        finally:
            for conn in (dst, src):
                if conn is not None:
                    conn.close()
        for leftover in (dest, dest + "-journal", dest + "-wal", dest + "-shm"):
            try:
                os.unlink(leftover)
            except OSError:
                pass
    raise BpError(f"cannot copy the SQLite database {source}: "
                  f"{last.__class__.__name__ if last else 'its log cannot be read'}")


class _Exporter:
    def __init__(self, root: str, writer: strictar.Writer, sqlite: bool, scratch: str,
                 uid: int, service: str | None = None):
        self.root = root
        self.service = service
        self.writer = writer
        self.sqlite = sqlite
        self.scratch = scratch
        self.uid = uid
        self.problems: list[str] = []
        self.entries = 0
        self.bytes = 0
        self.databases = 0

    def problem(self, text: str) -> None:
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append(text)
        elif len(self.problems) == MAX_PROBLEMS:
            self.problems.append("... and more")

    def walk(self, dir_fd: int, prefix: bytes) -> None:
        try:
            names = sorted(os.fsencode(n) for n in os.listdir(dir_fd))
        except OSError as exc:
            raise BpError(f"cannot list {_shown(prefix) or 'the volume'}: "
                          f"{exc.strerror or exc.__class__.__name__}") from None
        databases = {n for n in names if self.sqlite and _is_sqlite(dir_fd, n)}
        skipped = {db + side.encode() for db in databases for side in SQLITE_SIDECARS}
        for name in names:
            path = prefix + b"/" + name if prefix else name
            try:
                info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError as exc:
                raise BpError(f"cannot read {_shown(path)}: "
                              f"{exc.strerror or exc.__class__.__name__}") from None
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)
                    or stat.S_ISLNK(info.st_mode)):
                self.problem(f"{_shown(path)} is not a regular file, a folder or a symbolic "
                             f"link")
                continue
            if info.st_uid != self.uid:
                self.problem(f"{_shown(path)} is owned by uid {info.st_uid}, not {self.uid}")
                continue
            if name in skipped:
                continue
            kind = DIR if stat.S_ISDIR(info.st_mode) else \
                LINK if stat.S_ISLNK(info.st_mode) else FILE
            member = Member(path, kind, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid,
                            info.st_size if kind == FILE else 0, int(info.st_mtime))
            try:
                strictar.check_name(path)
            except Refused:
                self.problem(f"{_shown(path)[:200]} has a name the archive cannot hold")
                continue
            self.entries += 1
            if kind == LINK:
                self.add_link(member, dir_fd, name)
            elif member.kind == DIR:
                self.writer.add_dir(member)
                try:
                    fd = os.open(name, DIR_FLAGS, dir_fd=dir_fd)
                except OSError as exc:
                    raise BpError(f"cannot open the folder {_shown(path)}: "
                                  f"{exc.strerror or exc.__class__.__name__}") from None
                try:
                    self.walk(fd, path)
                finally:
                    os.close(fd)
            elif name in databases:
                self.add_database(member, path)
            else:
                self.add_plain(member, dir_fd, name, info)

    def add_link(self, member: Member, dir_fd: int, name: bytes) -> None:
        """The link itself: readlink, which never follows it, and only its target."""
        try:
            target = os.readlink(name, dir_fd=dir_fd)
        except OSError:
            raise BpError(f"{member.shown} was replaced while it was read; run the backup "
                          f"again") from None
        try:
            strictar.check_target(target)
        except Refused:
            self.problem(f"{member.shown} is a symbolic link whose target the archive cannot "
                         f"hold")
            return
        self.writer.add_link(Member(member.name, LINK, member.mode, member.uid, member.gid, 0,
                                    member.mtime, target))

    def add_plain(self, member: Member, dir_fd: int, name: bytes, seen: os.stat_result) -> None:
        fd = open_regular(os.fsdecode(name), dir_fd=dir_fd)
        try:
            now = os.fstat(fd)
            if (now.st_dev, now.st_ino) != (seen.st_dev, seen.st_ino):
                raise BpError(f"{member.shown} was replaced while it was read; run the backup "
                              f"again")
            with os.fdopen(os.dup(fd), "rb") as source:
                self._add(member, source)
        finally:
            os.close(fd)

    def add_database(self, member: Member, path: bytes) -> None:
        copy = os.path.join(self.scratch, f".sqlite.tmp.{os.getpid()}")
        for leftover in (copy, copy + "-journal"):
            try:
                os.unlink(leftover)
            except FileNotFoundError:
                pass
        sqlite_copy(os.path.join(self.root, os.fsdecode(path)), copy, self.service)
        try:
            size = os.stat(copy).st_size
            member = Member(member.name, FILE, member.mode, member.uid, member.gid, size,
                            member.mtime)
            with open(copy, "rb") as source:
                self._add(member, source)
            self.databases += 1
        finally:
            os.unlink(copy)

    def _add(self, member: Member, source: BinaryIO) -> None:
        try:
            self.writer.add_file(member, source)
        except EOFError:
            raise BpError(f"{member.shown} became shorter while it was read; run the backup "
                          f"again") from None
        self.bytes += member.size


def export(volume: str, part: str, sqlite: bool = False,
           uid: int | None = None, service: str | None = None,
           file_mode: int = MODE_PART) -> dict:
    """Save the volume mounted at ``volume`` as ``part``/files.tar (and meta.json), then
    mark the part complete; each file is ``file_mode`` (layout.part_modes). ``part`` exists
    and is this exporter's own. Returns the counts. BpError names what could not be saved;
    nothing is marked complete then."""
    uid = os.geteuid() if uid is None else uid
    try:
        root_fd = os.open(volume, DIR_FLAGS)
    except OSError as exc:
        raise BpError(f"cannot open the volume at {volume}: "
                      f"{exc.strerror or exc.__class__.__name__}") from None
    tmp = os.path.join(part, f".{TAR}.tmp.{os.getpid()}")
    try:
        root = os.fstat(root_fd)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as out:
            writer = strictar.Writer(out)
            work = _Exporter(volume, writer, sqlite, part, uid, service)
            work.walk(root_fd, b"")
            if work.problems:
                raise BpError("cannot save " + volume + ": " + "; ".join(work.problems))
            writer.close()
            out.flush()
            os.fchmod(out.fileno(), file_mode)
            os.fsync(out.fileno())
        os.replace(tmp, os.path.join(part, TAR))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    finally:
        os.close(root_fd)
    counts = {"entries": work.entries, "bytes": work.bytes, "sqlite_databases": work.databases,
              "root": {"mode": stat.S_IMODE(root.st_mode), "uid": root.st_uid,
                       "gid": root.st_gid}}
    write_atomic(part, META, (json.dumps(counts, sort_keys=True) + "\n").encode(), file_mode)
    write_atomic(part, COMPLETE, b"", file_mode)
    return counts


# --- putting back ----------------------------------------------------------------------


def entries(volume: str) -> list[str]:
    """What is in the volume's root, by name."""
    try:
        return sorted(os.listdir(volume))
    except OSError as exc:
        raise BpError(f"cannot list the volume at {volume}: "
                      f"{exc.strerror or exc.__class__.__name__}") from None


def empty_volume(volume: str) -> None:
    """Remove everything in the volume's root, following no link (a restore's own
    half-written content, redone from the start)."""
    root_fd = os.open(volume, DIR_FLAGS)
    try:
        _empty(root_fd)
    finally:
        os.close(root_fd)


def _empty(dir_fd: int) -> None:
    for name in os.listdir(dir_fd):
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            os.chmod(name, 0o700, dir_fd=dir_fd)
            fd = os.open(name, DIR_FLAGS, dir_fd=dir_fd)
            try:
                _empty(fd)
            finally:
                os.close(fd)
            os.rmdir(name, dir_fd=dir_fd)
        else:
            os.unlink(name, dir_fd=dir_fd)


def _descend(root_fd: int, parts: list[bytes], member: Member) -> int:
    """A descriptor for the folder holding ``member``, reached from the root one real
    folder at a time. The caller closes it (it may be ``root_fd`` duplicated)."""
    fd = os.dup(root_fd)
    try:
        for part in parts:
            try:
                nfd = os.open(part, DIR_FLAGS, dir_fd=fd)
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    raise Refused(f"the archive puts {member.shown} in a folder it does not "
                                  f"hold") from None
                raise Refused(f"the archive puts {member.shown} below something that is not "
                              f"a folder") from None
            os.close(fd)
            fd = nfd
    except BaseException:
        os.close(fd)
        raise
    return fd


def _default_gid(root_fd: int) -> int:
    """The group a new entry of the volume gets: the root's when it is setgid, else ours."""
    info = os.fstat(root_fd)
    return info.st_gid if info.st_mode & stat.S_ISGID else os.getegid()


def restorable_groups(volume: str) -> set[int]:
    """The groups restore_into can give an entry of ``volume``: the one a new entry gets,
    and every group this process is in (fchown to any other is refused)."""
    root_fd = os.open(volume, DIR_FLAGS)
    try:
        return {_default_gid(root_fd), os.getegid(), *os.getgroups()}
    finally:
        os.close(root_fd)


def scan(tar_path: str, uid: int | None = None, max_members: int = MAX_MEMBERS,
         groups: set[int] | None = None) -> dict:
    """Read a files part from end to end and write nothing: every member is one strictar
    accepts, is owned by ``uid`` (this process's), has a group of ``groups`` when they are
    given (restorable_groups: review 1, finding 13), and sits in a folder the tar created
    before it, never below a link; no folder comes twice and no name is both a folder and a
    link. Returns the counts. A restore scans every part before any volume is written, so
    an archive that is refused changes nothing. (A regular file named twice is not found
    here, to keep no list of every name: it is refused when it is written, O_EXCL, and that
    restore starts the volume again on its next run.)"""
    uid = os.geteuid() if uid is None else uid
    folders: set[bytes] = set()
    linked: set[bytes] = set()
    count = size = 0
    with os.fdopen(open_regular(tar_path), "rb") as source:
        for member, _data in strictar.read(source, max_members, links=True):
            _check_member(member, uid)
            if groups is not None and member.gid not in groups:
                raise Refused(f"the archive gives {member.shown} the group {member.gid}; this "
                              f"restore is not in that group and cannot give it")
            parent = member.name.rpartition(b"/")[0]
            if parent and parent not in folders:
                raise Refused(f"the archive puts {member.shown} in a folder it does not hold")
            if member.kind in (DIR, LINK):
                if member.name in folders or member.name in linked:
                    what = "the folder " if member.kind == DIR and member.name in folders \
                        else ""
                    raise Refused(f"the archive holds {what}{member.shown} twice")
                (folders if member.kind == DIR else linked).add(member.name)
            count += 1
            size += member.size
    return {"entries": count, "bytes": size}


def _check_member(member: Member, uid: int) -> None:
    if member.uid != uid:
        raise Refused(f"the archive holds {member.shown} for uid {member.uid}; this restore "
                      f"runs as uid {uid} and cannot give a file away")
    if member.parts[0] == os.fsencode(IN_PROGRESS):
        raise Refused(f"the archive holds a file named {IN_PROGRESS}")


def restore_into(volume: str, tar_path: str, uid: int | None = None,
                 max_members: int = MAX_MEMBERS) -> dict:
    """Write the members of ``tar_path`` (a files part) into the volume at ``volume``.
    Every member is checked as in ``scan``. Returns the counts. The caller made sure the
    volume is fresh: a name that exists already is refused, never overwritten."""
    uid = os.geteuid() if uid is None else uid
    source_fd = open_regular(tar_path)
    root_fd = os.open(volume, DIR_FLAGS)
    default_gid = _default_gid(root_fd)
    folders: list[Member] = []
    count = size = 0
    try:
        with os.fdopen(source_fd, "rb") as source:
            for member, data in strictar.read(source, max_members, links=True):
                _check_member(member, uid)
                parent = _descend(root_fd, member.parts[:-1], member)
                try:
                    name = member.parts[-1]
                    if member.kind == LINK:
                        _make_link(parent, name, member, default_gid)
                    elif member.kind == DIR:
                        try:
                            os.mkdir(name, 0o700, dir_fd=parent)
                        except FileExistsError:
                            raise Refused(f"{member.shown} exists already; the volume is "
                                          f"not fresh") from None
                        folders.append(member)
                    else:
                        try:
                            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                         | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                        except FileExistsError:
                            raise Refused(f"{member.shown} exists already; the volume is "
                                          f"not fresh") from None
                        with os.fdopen(fd, "wb") as out:
                            while True:
                                chunk = data.read(CHUNK)
                                if not chunk:
                                    break
                                out.write(chunk)
                            out.flush()
                            if member.gid != default_gid:
                                _give_group(out.fileno(), member)
                            os.fchmod(out.fileno(), member.mode & 0o777)
                            os.utime(out.fileno(), (member.mtime, member.mtime))
                        size += member.size
                finally:
                    os.close(parent)
                count += 1
        # Folder modes last, deepest first: a folder its owner cannot write must still
        # take its files.
        for member in sorted(folders, key=lambda m: len(m.parts), reverse=True):
            parent = _descend(root_fd, member.parts[:-1], member)
            try:
                fd = os.open(member.parts[-1], DIR_FLAGS, dir_fd=parent)
                try:
                    if member.gid != default_gid:
                        _give_group(fd, member)
                    os.fchmod(fd, member.mode & 0o777)
                    os.utime(fd, (member.mtime, member.mtime))
                finally:
                    os.close(fd)
            finally:
                os.close(parent)
        os.fsync(root_fd)
    finally:
        os.close(root_fd)
    return {"entries": count, "bytes": size}


def _make_link(parent: int, name: bytes, member: Member, default_gid: int) -> None:
    """The link ``name`` in the folder ``parent``, made and never followed: symlinkat
    refuses a name that exists, and the group and time are set on the link itself."""
    try:
        os.symlink(member.target, name, dir_fd=parent)
    except FileExistsError:
        raise Refused(f"{member.shown} exists already; the volume is not fresh") from None
    if member.gid != default_gid:
        try:
            os.chown(name, -1, member.gid, dir_fd=parent, follow_symlinks=False)
        except OSError:
            raise Refused(f"cannot give {member.shown} its group {member.gid}: this restore "
                          f"is not in that group") from None
    os.utime(name, (member.mtime, member.mtime), dir_fd=parent, follow_symlinks=False)


def _give_group(fd: int, member: Member) -> None:
    try:
        os.fchown(fd, -1, member.gid)
    except OSError:
        raise Refused(f"cannot give {member.shown} its group {member.gid}: this restore is "
                      f"not in that group") from None


def read_meta(part: str) -> dict:
    fd = open_regular(os.path.join(part, META))
    with os.fdopen(fd, "rb") as f:
        try:
            meta = json.loads(f.read(65536).decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            raise Refused(f"{META} of a files part is not readable") from None
    if type(meta) is not dict:
        raise Refused(f"{META} of a files part is not an object")
    return meta


def is_plain_part(names: list[str]) -> bool:
    """A files part holds exactly files.tar and meta.json (and nothing unfinished)."""
    return sorted(n for n in names if not is_temporary(n)) == sorted((TAR, META))
