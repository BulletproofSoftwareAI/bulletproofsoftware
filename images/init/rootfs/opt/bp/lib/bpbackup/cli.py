"""The command line of /opt/bp/bin/bp in the init image (plan Task 8.2).

What the owner runs (README, docs/backup.md), each a compose one-shot of the tools profile:

  backup    docker compose --env-file images.lock --profile tools run --rm backup
  restore   BP_RESTORE_FILE=<archive> docker compose --env-file images.lock --profile tools
              run --rm restore
            docker compose --env-file images.lock --profile tools run --rm restore-stores
  archives  docker compose --env-file images.lock --profile tools run --rm -T archive
              list | get <a> | put <a>
  doctor    docker compose --env-file images.lock --profile tools run --rm doctor
  upgrade   docker compose --env-file images.lock --profile upgrade up -d (Task 8.1): the
            whole stack, after a backup of data that is older than the images

Every command it prints for the owner is built on layout.COMPOSE and layout.TOOLS, so it
can be typed as it stands (review 1, finding 8).

and what those one-shots and the ones they depend on run:

  bp backup begin          open a backup run in the backups volume (backup-begin)
  bp export <service>      save one row of the backup table as its part (backup-<service>)
  bp backup                make the archive from the parts and remove them (backup)
  bp restore begin         check and unpack the archive BP_RESTORE_FILE names (restore-begin)
  bp import <service>      phase one for one row: check its volume is fresh, wait for the
                           others, put its files back (restore-<service>)
  bp restore               end of phase one (restore)
  bp import-store <service>  phase two for a store row this image loads (restore-stores-qdrant)
  bp restore stores        end of phase two (restore-stores)
  bp archive list | get <name> | put <name>
  bp doctor
  bp version
  bp upgrade begin         open the pre-upgrade run when the data in /state is older than
                           this image and not backed up as it is now, else a run with
                           nothing to do (pre-upgrade-begin)
  bp upgrade backup        make pre-upgrade-<old>.tar.zst from the parts, then record it in
                           /state/pre-upgrade/<old>, bound to the data as it is now, for
                           init and first start (pre-upgrade)

restore begin, restore and restore stores also read /state (restore and restore stores
write it) when the archive holds data older than this image (an archive this image wrote
before an upgrade: docs/backup.md, "Go back"): the restore then records that version in
/state/restored, so that this image refuses to start on the data and that version starts
on it as on a restore of its own.

bp status is not here: the lights and their collector live in the home app, so it runs in
bphome's container (docker compose --env-file images.lock exec -T bphome
/opt/bp/libexec/bp status).

Environment, read only where named: BP_RESTORE_FILE (restore begin: the archive's file
name); BP_BACKUP_NAME and BP_BACKUP_SKIP=1 (backup begin: an unattended run's archive name,
and a run with nothing to do). No value that is secret is read from the
environment or the command line, and none is printed.

Exit codes: 0 done; 1 failed; 2 not called as the usage says, or out of order; 3 refused
(a target that is not fresh, an archive that is not trusted, a newer version): nothing was
changed; 4 gave up waiting for the other restore one-shots; the secret helper's own code
when it refuses Qdrant's key.
"""

from __future__ import annotations

import os
import stat
import sys
import time
from dataclasses import dataclass, field
from typing import BinaryIO, Callable, Mapping, TextIO

from . import archive, doctor, files, qdrant, restore, table, upgrade
from .layout import (BACKUPS, COMPOSE, SUFFIX, TOOLS, USAGE, VERSION_FILE, BpError, Refused,
                     part_modes, read_version, utc_stamp, utc_text, volume_path)
from .table import FILE_KINDS

PROG = "bp"
USAGE_TEXT = (
    "usage: bp backup [begin] | export <service> | restore [begin | stores] | "
    "import <service> | import-store <service> | archive list | archive get <name> | "
    "archive put <name> | doctor | version | upgrade begin | upgrade backup")
STATUS_HINT = ("bp status runs in the home app's container, where the lights are: "
               + doctor.STATUS_LINE)
# A fixed warning printed after a backup: it names no secret and holds none.
ARCHIVE_WARNING = ("the archive holds every secret of this install and is not encrypted; it "
                   "is in the backups volume, which no service mounts. A copy taken out of the "
                   "volume is yours to protect")
# The warning's former name, kept for any caller that imports it.
SECRET_NOTE = ARCHIVE_WARNING


@dataclass
class Context:
    """Where bp reads and writes. The defaults are the image's; the offline tests pass
    their own folders, clock and Qdrant client."""

    backups: str = BACKUPS
    table: str = table.TABLE
    version_file: str = VERSION_FILE
    state: str = upgrade.STATE
    volume: Callable[[str], str] = volume_path
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    stdout: TextIO = field(default_factory=lambda: sys.stdout)
    stderr: TextIO = field(default_factory=lambda: sys.stderr)
    stdin: BinaryIO | None = None
    binary_out: BinaryIO | None = None
    clock: Callable[[], float] = time.time
    qdrant_client: Callable[[], qdrant.Client] | None = None
    volume_check: str = doctor.VOLUME_CHECK
    wait_s: float = restore.WAIT_S

    def client(self) -> qdrant.Client:
        if self.qdrant_client is not None:
            return self.qdrant_client()
        return qdrant.Client(qdrant.read_key())


def _rows_text(rows) -> str:
    return ", ".join(f"{r.service} ({r.target})" for r in rows) or "none"


def _plain(name: str) -> str:
    """A file name of the backups volume as it can be printed: control characters and
    anything not ASCII escaped, so a name cannot drive the owner's terminal."""
    return name.encode("unicode_escape", "backslashreplace").decode("ascii")


def _say_removed(run: dict, say) -> None:
    removed = run.get("removed")
    for name in removed if type(removed) is list else []:
        if isinstance(name, str):
            say(f"removed what an earlier, unfinished backup left: {_plain(name)}")


def _older_note(manifest: dict) -> str:
    """How a restore names an archive of the data of an older version than its writer."""
    return (f"the data of version {manifest.get('version')}, written by version "
            f"{manifest.get('written_by')} before an upgrade")


def _state_fresh(ctx: Context, sha256: str) -> None:
    """A restore of older data records its version in /state: refused unless the state
    volume is fresh. A fresh one holds nothing but the folder firststart, empty, which the
    init image pre-creates at init's mount point (review 2 of Task 8.1, finding 5), and this
    restore's own record, from a run that was killed (taken up again), and the half-written
    copies of that record such a run leaves (.restored.tmp.<pid>, removed before the record
    is written). No version, no record of another restore, no record of a backup, no marker
    or log of first start."""
    if upgrade.data_version(ctx.state) is not None:
        raise Refused(f"the state volume holds the version of other data ({ctx.state}/"
                      f"{upgrade.VERSION_NAME}); restore only goes into fresh volumes, the "
                      f"state volume too; nothing was restored")
    found = upgrade.restored(ctx.state)
    if found is not None and found.sha256 != sha256:
        raise Refused("the state volume records a restore of another archive; restore only "
                      "goes into fresh volumes, the state volume too; nothing was restored")
    try:
        # A record of this restore that a killed run left half written is not other data
        # (review round 1 of the follow-ups, finding 3): _restore removes it.
        leftovers = set(upgrade.restored_leftovers(ctx.state))
        names = sorted(n for n in os.listdir(ctx.state) if n not in leftovers)
        folder = os.path.join(ctx.state, upgrade.FIRSTSTART_DIR)
        info = os.lstat(folder) if upgrade.FIRSTSTART_DIR in names else None
        inside = os.listdir(folder) if info is not None and stat.S_ISDIR(info.st_mode) else []
    except OSError as exc:
        raise Refused(f"the state volume {ctx.state} cannot be read: "
                      f"{exc.strerror or exc.__class__.__name__}; nothing was restored") from None
    other = [_plain(n) for n in names if n != upgrade.FIRSTSTART_DIR
             and not (n == upgrade.RESTORED_NAME and found is not None)]
    if info is not None and not stat.S_ISDIR(info.st_mode):
        other.append(f"{upgrade.FIRSTSTART_DIR}, not a folder")
    elif inside:
        other.append(f"{upgrade.FIRSTSTART_DIR}/ with {len(inside)} entries")
    if other:
        shown = ", ".join(other[:5]) + (", ..." if len(other) > 5 else "")
        raise Refused(f"the state volume is not fresh: it holds {len(other)} entries besides "
                      f"the empty folder {upgrade.FIRSTSTART_DIR} ({shown}); restore only goes "
                      f"into fresh volumes, the state volume too; nothing was restored")


def _backup_begin(ctx: Context, say) -> int:
    rows = table.load(ctx.table)
    version = read_version(ctx.version_file)
    run = archive.begin(ctx.backups, version, ctx.clock(),
                        ctx.env.get("BP_BACKUP_NAME") or None,
                        ctx.env.get("BP_BACKUP_SKIP") == "1")
    _say_removed(run, say)
    if run["skip"]:
        say(f"{run['name']}: nothing to do (this run was opened with nothing to save)")
        return 0
    say(f"started {run['name']} (version {version}); to save: "
        f"{_rows_text([r for r in rows if r.saved])}")
    return 0


def _upgrade_begin(ctx: Context, say) -> int:
    """Task 8.1, before init and first start: when the data is older than this image and
    no backup of it as it is now was recorded for the upgrade, open the run
    pre-upgrade-<old> (its manifest names the data's version and this image as its
    writer); otherwise open a run with nothing to do, so every exporter and the assembler
    end at once."""
    rows = table.load(ctx.table)
    image = read_version(ctx.version_file)
    rel, data = upgrade.standing(image, ctx.state)
    now = ctx.clock()
    if rel == "newer":
        raise Refused(f"the data of this install was written by version {data}, which is "
                      f"newer than this image ({image}); nothing was backed up")
    if rel == "restored":
        raise Refused(f"the data of this install is a restore of the data of version {data} "
                      f"(docs/backup.md, \"Go back\"); start version {data} on it first, then "
                      f"upgrade; nothing was backed up")
    # What init's gate compares (bin/init, lib/bpbackup/upgrade.py): the state volume and
    # the archive's file volumes, mounted here where init mounts them, as init's user.
    volumes = [ctx.volume(name) for name in upgrade.covered_volumes(rows)]
    if rel == "older":
        status, found = upgrade.backup_status(ctx.state, data, volumes=volumes)
        if status != "current":
            name = f"pre-upgrade-{data}"
            if os.path.lexists(os.path.join(ctx.backups, name + SUFFIX)):
                # An archive of an earlier backup of the same version (a stale one, or an
                # install that was restored since): never overwritten, so this one carries
                # the time too.
                name = f"{name}-{utc_stamp(now)}"
            run = archive.begin(ctx.backups, data, now, name,
                                extra={"fingerprint": upgrade.fingerprint(ctx.state, volumes)})
            _say_removed(run, say)
            if status == "stale":
                say(f"the backup {found.archive} no longer matches the data (a start since "
                    f"then changed it); it is kept, and a new one is made")
            say(f"started {name}: the data of version {data}, before the upgrade to "
                f"{image}; to save: {_rows_text([r for r in rows if r.saved])}")
            return 0
        why = (f"the data of version {data} was backed up for this upgrade already, as "
               f"{found.archive}, and has not changed since")
    elif rel == "restoring":
        why = f"a restore of the data of version {data} is loading its stores"
    elif rel == "same":
        why = f"the data is at this image's version, {image}"
    else:
        why = "no version is recorded: a new install, or a restore"
    run = archive.begin(ctx.backups, image, now, None, True)
    _say_removed(run, say)
    say(f"nothing to back up before this start: {why}")
    return 0


def _upgrade_backup(ctx: Context, say) -> int:
    """Task 8.1: the archive of a pre-upgrade run, then its record in /state, which first
    start needs before it migrates anything. A run with nothing to do ends here."""
    rows = table.load(ctx.table)
    run = archive.read_run(ctx.backups)
    _say_removed(run, say)
    if archive.skipped(ctx.backups):
        archive.clear_leftovers(ctx.backups)
        say("nothing to back up before this start; no archive was written")
        return 0
    if not run["name"].startswith("pre-upgrade-"):
        raise BpError(f"the open backup run is {run['name']}, not one opened for an upgrade; "
                      f"start the upgrade again: {COMPOSE} --profile upgrade up -d", USAGE)
    # The run's record is in the backups volume, which every one-shot of group 7020 can
    # write: the version it names is checked against /state itself (review 1, finding 5),
    # and so is the data, which must not have changed since the run began.
    image = read_version(ctx.version_file)
    rel, data = upgrade.standing(image, ctx.state)
    if rel != "older" or data != run["version"]:
        raise Refused(f"the open backup run names the data's version as {run['version']}, "
                      f"but the state volume does not hold older data of that version; "
                      f"nothing was recorded. Start the upgrade again: "
                      f"{COMPOSE} --profile upgrade up -d")
    # The fingerprint bp upgrade begin took: this one-shot mounts the state volume alone, so
    # it compares that part; a change of the file volumes since then makes the record stale
    # at init's gate, which compares both.
    then_print = run.get("fingerprint")
    if not isinstance(then_print, str) or upgrade.changed_since(then_print, ctx.state):
        raise Refused(f"the data changed while it was backed up (the state volume changed "
                      f"since the backup began); nothing was recorded. Start the upgrade "
                      f"again: {COMPOSE} --profile upgrade up -d")
    with archive.hold_run(ctx.backups):
        made = archive.assemble(ctx.backups, rows, written_by=image)
    upgrade.write_evidence(ctx.state, data, made["name"], made["sha256"], then_print)
    say(f"wrote {made['name']} ({made['size']} bytes) to the backups volume: the data of "
        f"version {data}, before the upgrade to {image}")
    say(f"sha256 {made['sha256']}")
    say(f"saved: {_rows_text([r for r in rows if r.saved])}")
    say(ARCHIVE_WARNING)
    return 0


def _export(ctx: Context, service: str, say) -> int:
    rows = table.load(ctx.table)
    row = table.row_for(rows, service)
    if not row.saved:
        raise BpError(f"{service} is not saved (kind none: {row.reason})", USAGE)
    archive.read_run(ctx.backups)
    if archive.skipped(ctx.backups):
        say(f"{service}: nothing to do")
        return 0
    if row.kind == "pg-dump":
        raise BpError(f"{service} (pg-dump) is saved by its own one-shot on the Postgres "
                      f"image (compose.yaml, backup-{service}), not by bp export", USAGE)
    with archive.hold_run(ctx.backups):
        part = archive.new_part(ctx.backups, service, row.target)
        if row.kind in FILE_KINDS:
            counts = files.export(ctx.volume(row.target), part, sqlite=row.kind == "sqlite",
                                  service=service, file_mode=part_modes(row.target)[1])
        else:
            counts = qdrant.export(ctx.client(), part,
                                   lambda text: say(f"{service}: {text}"))
    if row.kind in FILE_KINDS:
        extra = (f", {counts['sqlite_databases']} SQLite "
                 f"{'database' if counts['sqlite_databases'] == 1 else 'databases'} through "
                 f"SQLite's backup" if row.kind == "sqlite" else "")
        say(f"{service}: saved {row.target} ({counts['entries']} files and folders, "
            f"{counts['bytes']} bytes{extra})")
    else:
        say(f"{service}: saved {counts['collections']} "
            f"{'collection' if counts['collections'] == 1 else 'collections'} "
            f"({counts['bytes']} bytes)")
    return 0


def _backup(ctx: Context, say) -> int:
    rows = table.load(ctx.table)
    run = archive.read_run(ctx.backups)
    # Said again here: `docker compose run backup` shows this service's lines and not
    # backup-begin's (review 1, finding 7).
    _say_removed(run, say)
    if archive.skipped(ctx.backups):
        archive.clear_leftovers(ctx.backups)
        say(f"{run['name']}: nothing to do; no archive was written")
        return 0
    with archive.hold_run(ctx.backups):
        made = archive.assemble(ctx.backups, rows, written_by=read_version(ctx.version_file))
    say(f"wrote {made['name']} ({made['size']} bytes) to the backups volume")
    say(f"sha256 {made['sha256']}")
    say(f"saved: {_rows_text([r for r in rows if r.saved])}")
    for row in rows:
        if not row.saved and row.target != table.NO_TARGET:
            say(f"not saved: {row.service} ({row.target}): {row.reason}")
    say(ARCHIVE_WARNING)
    return 0


def _restore_begin(ctx: Context, say) -> int:
    name = ctx.env.get("BP_RESTORE_FILE") or ""
    if not name:
        raise BpError(f"name the archive to restore: BP_RESTORE_FILE=<archive> {TOOLS} run "
                      f"--rm restore ({TOOLS} run --rm -T archive list shows the archives in "
                      f"the backups volume)", USAGE)
    rows = table.load(ctx.table)
    image = read_version(ctx.version_file)
    record, continued = restore.begin(ctx.backups, name, image, rows)
    manifest = record["manifest"]
    older = upgrade.relation(image, manifest.get("version")) == "older"
    if older:
        # Checked before any volume is written (restore-begin mounts /state read-only).
        _state_fresh(ctx, record["sha256"])
    count = sum(len(row["files"]) for row in manifest["rows"])
    what = (_older_note(manifest) if older
            else f"written by version {manifest.get('version')}")
    say(f"{'continuing with' if continued else 'accepted'} {name}: {what} at "
        f"{manifest.get('created')}, {count} part files, every SHA-256 as its manifest states")
    say(f"sha256 {record['sha256']}")
    return 0


def _import(ctx: Context, service: str, say) -> int:
    rows = table.load(ctx.table)
    row = table.row_for(rows, service)
    restore.import_row(ctx.backups, row, ctx.volume(row.target), rows, say, wait_s=ctx.wait_s)
    return 0


def _restore(ctx: Context, say) -> int:
    image = read_version(ctx.version_file)
    done = restore.finish_files(ctx.backups, table.load(ctx.table))
    if upgrade.relation(image, done["version"]) == "older":
        # "Go back": the data is of an older version than this image, so the state volume
        # says so before anything starts on it (init, first start and this image's other
        # services refuse it; that version starts on it as on a restore of its own).
        _state_fresh(ctx, done["sha256"])
        for name in upgrade.remove_restored_leftovers(ctx.state):
            say(f"removed {name} from the state volume, left by a restore that was killed")
        upgrade.write_restored(ctx.state, done["version"], done["sha256"], "loading")
        say(f"recorded in the state volume: the data of version {done['version']}, restored")
    say(f"{done['archive']} (version {done['version']}, written {done['created']})")
    # restore-begin printed it too, but compose run does not show a dependency's lines.
    say(f"sha256 {done['sha256']}")
    say(f"restored: {_rows_text(done['files'])}")
    say(f"fresh, and loaded next: {_rows_text(done['stores'])}")
    say(f"next: {TOOLS} run --rm restore-stores")
    return 0


def _import_store(ctx: Context, service: str, say) -> int:
    rows = table.load(ctx.table)
    restore.import_store(ctx.backups, table.row_for(rows, service), say, ctx.client)
    return 0


def _restore_stores(ctx: Context, say) -> int:
    image = read_version(ctx.version_file)
    older: list[str] = []

    def loaded(record: dict) -> None:
        # "Go back": recorded as loaded before .restore goes, so a killed run never leaves
        # a finished restore that this image would start on.
        version = record["manifest"].get("version")
        if upgrade.relation(image, version) == "older":
            upgrade.write_restored(ctx.state, version, record["sha256"], "loaded")
            older.append(version)

    done = restore.finish_stores(ctx.backups, table.load(ctx.table), loaded)
    say(f"loaded: {_rows_text(done['stores'])}")
    if older:
        say(f"the restore of {done['archive']} is complete: the data of version {older[0]}, "
            f"which this image ({image}) does not start. Put the compose.yaml and images.lock "
            f"of version {older[0]} in this folder, then: {COMPOSE} up -d")
        return 0
    say(f"the restore of {done['archive']} is complete; start the stack: "
        f"{COMPOSE} up -d")
    return 0


def _archive(ctx: Context, args: list[str], say) -> int:
    if args == ["list"]:
        found = archive.list_archives(ctx.backups)
        for name, size, mtime in found:
            print(f"{name}  {size} bytes  {utc_text(mtime)}", file=ctx.stdout)
        if not found:
            say("no archive in the backups volume")
        return 0
    if len(args) == 2 and args[0] == "get":
        out = ctx.binary_out if ctx.binary_out is not None else sys.stdout.buffer
        if getattr(out, "isatty", lambda: False)():
            raise BpError(f"an archive is not written to a terminal: redirect the output to "
                          f"a file, with -T: {TOOLS} run --rm -T archive get <name> > <name>",
                          USAGE)
        size = archive.get(ctx.backups, args[1], out)
        say(f"sent {args[1]} ({size} bytes)")
        return 0
    if len(args) == 2 and args[0] == "put":
        source = ctx.stdin if ctx.stdin is not None else sys.stdin.buffer
        if getattr(source, "isatty", lambda: False)():
            raise BpError(f"an archive is read from standard input: redirect a file into the "
                          f"command, with -T: {TOOLS} run --rm -T archive put <name> < <name>",
                          USAGE)
        size, digest = archive.put(ctx.backups, args[1], source)
        say(f"stored {args[1]} ({size} bytes) in the backups volume")
        say(f"sha256 {digest}")
        return 0
    raise BpError("usage: bp archive list | get <name> | put <name>", USAGE)


def main(argv: list[str], ctx: Context | None = None) -> int:
    ctx = ctx or Context()
    args = argv[1:]
    command = " ".join(args[:1]) or "?"

    def say(text: str) -> None:
        print(f"{PROG} {command}: {text}", file=ctx.stderr, flush=True)

    os.umask(0o027)
    try:
        if args == ["backup", "begin"]:
            return _backup_begin(ctx, say)
        if args == ["upgrade", "begin"]:
            return _upgrade_begin(ctx, say)
        if args == ["upgrade", "backup"]:
            return _upgrade_backup(ctx, say)
        if args == ["backup"]:
            return _backup(ctx, say)
        if len(args) == 2 and args[0] == "export":
            return _export(ctx, args[1], say)
        if args == ["restore", "begin"]:
            return _restore_begin(ctx, say)
        if args == ["restore"]:
            return _restore(ctx, say)
        if args == ["restore", "stores"]:
            return _restore_stores(ctx, say)
        if len(args) == 2 and args[0] == "import":
            return _import(ctx, args[1], say)
        if len(args) == 2 and args[0] == "import-store":
            return _import_store(ctx, args[1], say)
        if args[:1] == ["archive"]:
            return _archive(ctx, args[1:], say)
        if args == ["doctor"]:
            return doctor.run(lambda line: print(line, file=ctx.stdout, flush=True),
                              read_version(ctx.version_file), ctx.volume_check)
        if args == ["version"]:
            print(read_version(ctx.version_file), file=ctx.stdout)
            return 0
        if args == ["status"]:
            print(f"{PROG}: {STATUS_HINT}", file=ctx.stderr)
            return USAGE
        # Arguments are never repeated in a message.
        print(USAGE_TEXT, file=ctx.stderr)
        return USAGE
    except table.TableError as exc:
        say(f"the backup table cannot be used: {exc}")
        return USAGE
    except BpError as exc:
        say(str(exc))
        return exc.code
    except OSError as exc:
        say(f"failed: {exc.strerror or exc.__class__.__name__}"
            + (f" ({exc.filename})" if isinstance(exc.filename, str) else ""))
        return 1
