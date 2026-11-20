"""bp restore: an archive into fresh volumes, in two phases, changing nothing unless every
target is fresh.

Restore runs as one one-shot per saved row of the backup table, each as its volume's own
uid, because no container can write every volume. They agree through small mark files in
<backups>/.restore, beside the unpacked parts:

  <service>.fresh     the row's volume was found fresh (empty) and its part was read
                      from end to end and accepted
  <service>.refused   it was not; the reason is in that one-shot's output
  <service>.done      the row's data is back (a file row's carries the archive's SHA-256)
  <service>@<name>.loading  phase two: "loading <name> of <sha256>", before the load
  <service>@<name>.done   phase two: one database or collection of the row is loaded
  files.done          phase one is complete

The marks are never in a part's own folder, so no file of the archive can stand for one
(a service name has no "@").

Phase one (the restore service; before init and the stores start, since the stores read
their secrets when they first initialise). ``begin`` checks and unpacks the archive
(archive.unpack). Then every row's one-shot runs ``import_row``: it checks its own volume,
writes its mark, and waits until every saved row is marked. Only when all are fresh does any
of them write; one refusal and none writes. The file rows (kinds files and sqlite) then put
their files back. The store rows (pg-dump, qdrant-snapshot) only check here that the store's
raw volume is empty: their data goes in through the store itself, in phase two.

Phase two (the restore-stores service; compose starts init, the stores and first start for
it). ``import_store`` loads Qdrant's snapshots (qdrant.restore); the Postgres one-shot in
compose.yaml loads the dumps. ``finish_stores`` ends the restore and removes .restore.

A restore that was killed is run again with the same archive and the same commands. Each
mark is written before the step it ends is undone: a file row's volume holds the
in-progress flag (with the archive's hash) while it is written, the row's done mark is
written next, and the flag is removed last. So on the next run a row that is done is
skipped (and a flag it left is removed), and a volume this restore was writing is emptied
and written again. In phase two a database or collection with this archive's loading mark
is loaded again. Anything else in a volume is never touched.
"""

from __future__ import annotations

import json
import os
import stat
import time
from typing import Callable

from . import archive, files, qdrant, upgrade
from .layout import (MODE_PRIVATE_DIR, MODE_PRIVATE_PART, RESTORE, TOOLS, WAITED, BpError,
                     Refused, is_temporary, remove_tree, write_atomic)
from .table import FILE_KINDS, STORE_KINDS, Row

FRESH, REFUSED_MARK, DONE = ".fresh", ".refused", ".done"
PHASE_ONE = "files.done"
# Between a row's service and one of its databases or collections in a mark's name.
TARGET_MARK = "@"
WAIT_S = 600.0
POLL_S = 0.2
# The open restore's id (review round 2 of the Task 8.1 follow-ups, the High finding):
# .restore/<OPEN_ID>/<OPEN_ID_FILE> holds the archive's SHA-256 alone, 0600 in a 0700
# folder of user 7000. restore-store-steps mounts that folder alone, read-only, by
# subpath; it sees nothing else of the backups volume. The id is inside .restore, so it
# goes when .restore goes, in one rename (close). Not a service name (table.NAME).
OPEN_ID = "restore_id"
OPEN_ID_FILE = upgrade.OPEN_ID_FILE
# What close renames .restore to before it removes it; a kill leaves it, and the next
# begin, close or backup (archive.clear_leftovers: a dot-name with .tmp.) removes it.
CLOSING = RESTORE + ".tmp."
# What the init image itself holds at a volume's mount point (images/init/Dockerfile), which
# Docker copies into an empty volume at its first mount: a restore one-shot runs that image
# with the volume at the same place, so it finds these in a volume nothing has written. Since
# Task 4.3 (Marc's ruling, 2026-11-20) bphome-data's judge/, an empty folder 0750 of the
# volume's owner (7108:7108, the restoring uid:gid). Exactly that counts as fresh and is
# removed after the barrier (unless the archive holds nothing for the row, when it stays), so
# the archive's own judge/ goes in with its own mode; anything else of that name (a file, a
# link, another mode or owner, a folder with content) is not.
PREMADE = {"bphome-data": {"judge": 0o750}}


def _mark(backups: str, name: str) -> str:
    return os.path.join(backups, RESTORE, name)


def _has(backups: str, name: str) -> bool:
    return os.path.lexists(_mark(backups, name))


def _set(backups: str, name: str, data: dict | None = None) -> None:
    write_atomic(os.path.join(backups, RESTORE), name,
                 (json.dumps(data or {}, sort_keys=True) + "\n").encode())


def _manifest_row(record: dict, service: str) -> dict | None:
    for row in record["manifest"].get("rows") or []:
        if row.get("service") == service:
            return row
    return None


def _parts_intact(backups: str, record: dict) -> bool:
    """Every unpacked part file still has the size and SHA-256 of the manifest."""
    try:
        for row in record["manifest"]["rows"]:
            folder = archive.part_dir(backups, row["service"], RESTORE)
            for entry in row["files"]:
                path = os.path.join(folder, entry["name"])
                if os.lstat(path).st_size != entry["size"] \
                        or archive._hash_file(path, entry["size"]) != entry["sha256"]:
                    return False
    except (OSError, BpError, KeyError, TypeError):
        return False
    return True


def write_open_id(backups: str, sha256: str) -> None:
    """Write the open restore's id into .restore/OPEN_ID (see above), the folder made anew
    unless it is already this user's folder, 0700. Every run of restore-begin writes it, so
    a phase one that completes has it, whatever run of begin was killed before."""
    folder = os.path.join(backups, RESTORE, OPEN_ID)
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        info = None
    if info is None or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        remove_tree(folder)
        os.mkdir(folder, 0o700)
    os.chmod(folder, MODE_PRIVATE_DIR)
    write_atomic(folder, OPEN_ID_FILE, (sha256 + "\n").encode("ascii"), MODE_PRIVATE_PART)


def _retire(backups: str) -> str:
    """Rename .restore out of the way in one step (the id goes with it); returns the new
    path. A kill after this leaves no open restore, only a folder to remove."""
    trash = os.path.join(backups, f"{CLOSING}{os.getpid()}")
    remove_tree(trash)
    os.rename(os.path.join(backups, RESTORE), trash)
    return trash


def clear_closed(backups: str) -> list[str]:
    """Remove what a close that was killed left (CLOSING<pid>); returns the names."""
    removed = []
    for name in sorted(os.listdir(backups)):
        if name.startswith(CLOSING) and name[len(CLOSING):].isdigit():
            remove_tree(os.path.join(backups, name))
            removed.append(name)
    return removed


def close(backups: str) -> None:
    """Remove .restore: renamed first, then removed (see _retire)."""
    remove_tree(_retire(backups))


def begin(backups: str, name: str, version: str, rows: list[Row]) -> tuple[dict, bool]:
    """Open the restore of the archive ``name``: (its record, whether an earlier run of
    the same restore is being continued). A restore of the same archive (same SHA-256)
    whose unpacked parts are intact is continued; anything else in .restore is removed and
    the archive is checked and unpacked anew."""
    path = archive.archive_path(backups, name)
    clear_closed(backups)
    try:
        previous = archive.read_verified(backups)
    except BpError:
        previous = None
    if previous is not None and previous.get("archive") == name:
        try:
            same = archive._hash_file(path, os.lstat(path).st_size) == previous["sha256"]
        except (OSError, BpError):
            same = False
        if same and archive.check_manifest(dict(previous["manifest"]), version) \
                and _parts_intact(backups, previous):
            archive.check_rows(previous["manifest"], rows)
            folder = os.path.join(backups, RESTORE)
            for entry in os.listdir(folder):
                # Marks of a phase one that did not complete say nothing any more.
                stale = entry.endswith(REFUSED_MARK) or (
                    entry.endswith(FRESH) and not _has(backups, PHASE_ONE))
                if stale or (is_temporary(entry) and ".tmp." in entry):
                    remove_tree(os.path.join(folder, entry))
            write_open_id(backups, previous["sha256"])
            return previous, True
    record = archive.unpack(backups, name, version, rows)
    write_open_id(backups, record["sha256"])
    return record, False


def _wait_for_all(backups: str, row: Row, rows: list[Row], wait_s: float,
                  clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    deadline = clock() + wait_s
    saved = [r for r in rows if r.saved]
    while True:
        refused = [r.service for r in saved if _has(backups, r.service + REFUSED_MARK)]
        if refused:
            raise Refused(f"nothing was written to {row.target}: the restore was refused for "
                          f"{', '.join(refused)} ({TOOLS} logs restore-{refused[0]})")
        if all(_has(backups, r.service + FRESH) or _has(backups, r.service + DONE)
               for r in saved):
            return
        if clock() >= deadline:
            missing = [r.service for r in saved if not (_has(backups, r.service + FRESH)
                                                        or _has(backups, r.service + DONE))]
            raise BpError(f"nothing was written to {row.target}: after {wait_s:g} s these "
                          f"rows had not checked their volume: {', '.join(missing)}", WAITED)
        sleep(POLL_S)


def _own_flag(volume: str, record: dict) -> bool | None:
    """Whether the volume's in-progress flag names this archive; None when there is none."""
    try:
        with os.fdopen(os.open(os.path.join(volume, files.IN_PROGRESS),
                               os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            return f.read(200).decode("ascii", "replace").strip() == record["sha256"]
    except FileNotFoundError:
        return None
    except OSError:
        return False


def _check_done(backups: str, row: Row, record: dict) -> None:
    try:
        with os.fdopen(archive.open_regular(_mark(backups, row.service + DONE)), "rb") as f:
            mark = json.loads(f.read(65536).decode("ascii"))
    except (BpError, ValueError, UnicodeDecodeError):
        mark = None
    if type(mark) is not dict or mark.get("sha256") != record["sha256"]:
        raise Refused(f"{row.service}{DONE} names another archive than the one being restored; "
                      f"nothing was written to {row.target}")


def _remove_own_flag(volume: str, record: dict) -> None:
    """A row that is done may still hold its flag (killed after the mark): it goes."""
    ours = _own_flag(volume, record)
    if ours is None:
        return
    if not ours:
        raise Refused(f"the volume at {volume} holds the flag of another restore; nothing "
                      f"was changed")
    os.unlink(os.path.join(volume, files.IN_PROGRESS))


def _premade(volume: str, target: str, names: list[str]) -> list[str]:
    """The names among ``names`` that are the init image's own entries for ``target``
    (PREMADE) exactly as Docker copies them: a real folder (no link followed), empty, of the
    mode PREMADE names, owned by this process's uid and gid."""
    out = []
    for name in names:
        want = PREMADE.get(target, {}).get(name)
        if want is None:
            continue
        # One descriptor, opened without following a link, for both the check and the
        # listing (review premade, LOW 2): a link swapped in between cannot pass.
        try:
            fd = os.open(os.path.join(volume, name),
                         os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if (stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == want
                    and st.st_uid == os.geteuid() and st.st_gid == os.getegid()
                    and not os.listdir(fd)):
                out.append(name)
        except OSError:
            pass
        finally:
            os.close(fd)
    return out


def _check_fresh(backups: str, row: Row, volume: str, record: dict, uid: int | None) -> None:
    """Refused unless the row's volume is empty (or holds only this restore's own
    half-written content, which is removed, or the init image's own PREMADE entries) and,
    for a file row, its part is acceptable."""
    names = files.entries(volume)
    if files.IN_PROGRESS in names and row.kind in FILE_KINDS:
        if _own_flag(volume, record):
            files.empty_volume(volume)
            names = files.entries(volume)
    premade = _premade(volume, row.target, names)
    names = [n for n in names if n not in premade]
    if names:
        shown = ", ".join(repr(n)[1:-1][:60] for n in names[:3])
        raise Refused(f"the volume {row.target} is not fresh: it holds {len(names)} "
                      f"{'entry' if len(names) == 1 else 'entries'} ({shown}"
                      f"{', ...' if len(names) > 3 else ''}). Restore only goes into fresh "
                      f"volumes; nothing was changed")
    part = _manifest_row(record, row.service)
    if part is not None and row.kind in FILE_KINDS:
        folder = archive.part_dir(backups, row.service, RESTORE)
        if not files.is_plain_part(os.listdir(folder)):
            raise Refused(f"the archive's part for {row.service} is not a files part "
                          f"({files.TAR} and {files.META})")
        # Every group too, before the barrier: a group this one-shot is not in would
        # otherwise be refused only while the volume is written (review 1, finding 13).
        files.scan(os.path.join(folder, files.TAR), uid,
                   groups=files.restorable_groups(volume))


def import_row(backups: str, row: Row, volume: str, rows: list[Row],
               say: Callable[[str], None], uid: int | None = None, wait_s: float = WAIT_S,
               clock: Callable[[], float] = time.monotonic,
               sleep: Callable[[float], None] = time.sleep) -> str:
    """Phase one for one row, run as the row's own uid with its volume at ``volume``.
    Returns what happened: "skipped", "checked" (a store row) or "restored"."""
    record = archive.read_verified(backups)
    if not row.saved:
        raise BpError(f"{row.service} is not saved (kind none); there is nothing to restore", 2)
    if _has(backups, row.service + DONE):
        if row.kind in FILE_KINDS:
            _check_done(backups, row, record)
            _remove_own_flag(volume, record)
        say(f"{row.service}: already restored by an earlier run of this restore; skipped")
        return "skipped"
    if row.kind in STORE_KINDS and _has(backups, row.service + FRESH):
        say(f"{row.service}: {row.target} was checked by an earlier run of this restore")
        return "skipped"
    try:
        _check_fresh(backups, row, volume, record, uid)
    except Refused:
        _set(backups, row.service + REFUSED_MARK)
        raise
    _set(backups, row.service + FRESH)
    say(f"{row.service}: {row.target} is fresh; waiting for the other targets")
    _wait_for_all(backups, row, rows, wait_s, clock, sleep)
    if row.kind in STORE_KINDS:
        say(f"{row.service}: {row.target} is fresh; its data goes in through the store "
            f"(restore-stores)")
        return "checked"
    part = _manifest_row(record, row.service)
    if part is None:
        _set(backups, row.service + DONE, {"entries": 0, "bytes": 0})
        say(f"{row.service}: the archive holds nothing for {row.target}; it stays empty")
        return "restored"
    # The init image's own entries go now, after the barrier (so a refusal changes nothing)
    # and before the flag: the archive's copy goes in with its own mode (PREMADE). When the
    # archive holds nothing for the row (above), they stay, as on a fresh install.
    names = files.entries(volume)
    for name in _premade(volume, row.target, names):
        try:
            os.rmdir(os.path.join(volume, name))
        except OSError as exc:
            raise BpError(f"cannot remove the image's {name} from {row.target}: "
                          f"{exc.strerror or exc.__class__.__name__}") from None
    flag = os.path.join(volume, files.IN_PROGRESS)
    fd = os.open(flag, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(record["sha256"] + "\n")
        f.flush()
        os.fsync(f.fileno())
    counts = files.restore_into(
        volume, os.path.join(archive.part_dir(backups, row.service, RESTORE), files.TAR), uid)
    os.sync()
    # The mark before the flag goes: killed between the two, the next run finds both and
    # knows the row is done; killed before the mark, it finds the flag and starts again.
    _set(backups, row.service + DONE, {**counts, "sha256": record["sha256"]})
    os.unlink(flag)
    say(f"{row.service}: restored {row.target} ({counts['entries']} files and folders, "
        f"{counts['bytes']} bytes)")
    return "restored"


def finish_files(backups: str, rows: list[Row]) -> dict:
    """The end of phase one: every file row is done and every store row is fresh. Marks
    the phase complete and returns {"archive", "sha256", "version", "created", "files",
    "stores"}."""
    record = archive.read_verified(backups)
    file_rows = [r for r in rows if r.kind in FILE_KINDS]
    store_rows = [r for r in rows if r.kind in STORE_KINDS]
    missing = [r.service for r in file_rows if not _has(backups, r.service + DONE)] \
        + [r.service for r in store_rows
           if not (_has(backups, r.service + FRESH) or _has(backups, r.service + DONE))]
    if missing:
        raise BpError(f"the restore is not complete for: {', '.join(missing)}")
    _set(backups, PHASE_ONE)
    manifest = record["manifest"]
    return {"archive": record["archive"], "sha256": record["sha256"],
            "version": manifest.get("version"),
            "created": manifest.get("created"), "files": file_rows, "stores": store_rows}


def _phase_two(backups: str, row: Row) -> dict | None:
    """The record when the row's store data is still to load; None when it is done."""
    record = archive.read_verified(backups)
    if row.kind not in STORE_KINDS:
        raise BpError(f"{row.service} is not a store row; its files go back in phase one", 2)
    if not _has(backups, PHASE_ONE) or not _has(backups, row.service + FRESH):
        raise BpError("phase one of the restore is not complete: run the restore service "
                      "first", 2)
    return None if _has(backups, row.service + DONE) else record


def import_store(backups: str, row: Row, say: Callable[[str], None],
                 make_client: Callable[[], qdrant.Client]) -> str:
    """Phase two for a store row this image loads itself (qdrant-snapshot). ``make_client``
    is called only when there is something to load."""
    record = _phase_two(backups, row)
    if record is None:
        say(f"{row.service}: already loaded by an earlier run of this restore; skipped")
        return "skipped"
    if row.kind != "qdrant-snapshot":
        raise BpError(f"{row.service} ({row.kind}) is loaded by its own one-shot in "
                      f"compose.yaml, not by bp import-store", 2)
    if _manifest_row(record, row.service) is None:
        _set(backups, row.service + DONE, {"collections": 0})
        say(f"{row.service}: the archive holds nothing for it")
        return "restored"
    counts = qdrant.restore(make_client(), archive.part_dir(backups, row.service, RESTORE),
                            lambda text: say(f"{row.service}: {text}"),
                            os.path.join(backups, RESTORE), row.service + TARGET_MARK,
                            record["sha256"])
    _set(backups, row.service + DONE, {**counts, "sha256": record["sha256"]})
    say(f"{row.service}: loaded {counts['loaded']} of {counts['collections']} "
        f"{'collection' if counts['collections'] == 1 else 'collections'}")
    return "restored"


def finish_stores(backups: str, rows: list[Row],
                  on_complete: Callable[[dict], None] | None = None) -> dict:
    """The end of phase two: every store row is done. Calls ``on_complete`` with the
    restore's record (bp records a restore of older data as loaded: Task 8.1), then removes
    .restore and returns {"archive", "sha256", "stores"}."""
    record = archive.read_verified(backups)
    store_rows = [r for r in rows if r.kind in STORE_KINDS]
    if not _has(backups, PHASE_ONE):
        raise BpError("phase one of the restore is not complete: run the restore service "
                      "first", 2)
    missing = [r.service for r in store_rows if not _has(backups, r.service + DONE)]
    if missing:
        raise BpError(f"the restore is not complete for: {', '.join(missing)}")
    if on_complete is not None:
        on_complete(record)
    # One rename ends the restore, its id with it (review round 2 of the follow-ups): a
    # kill before it leaves the restore open with its id, which a rerun finishes; a kill
    # after it leaves no open restore, and the folder is removed by the next run.
    close(backups)
    clear_closed(backups)
    return {"archive": record["archive"], "sha256": record["sha256"], "stores": store_rows}
