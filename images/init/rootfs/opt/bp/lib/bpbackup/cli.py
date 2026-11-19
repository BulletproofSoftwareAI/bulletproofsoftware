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
                           this image, else a run with nothing to do (pre-upgrade-begin)
  bp upgrade backup        make pre-upgrade-<old>.tar.zst from the parts, then record it in
                           /state/pre-upgrade/<old> for first start (pre-upgrade)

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
SECRET_NOTE = ("the archive holds every secret of this install and is not encrypted; it is "
               "in the backups volume, which no service mounts. A copy taken out of the "
               "volume is yours to protect")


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
    """Task 8.1, before first start: when the data is older than this image and no backup
    of it was recorded for the upgrade, open the run pre-upgrade-<old> (its manifest names
    the data's version, so the version that wrote the data can restore it); otherwise open
    a run with nothing to do, so every exporter and the assembler end at once."""
    rows = table.load(ctx.table)
    image = read_version(ctx.version_file)
    data = upgrade.data_version(ctx.state)
    rel = upgrade.relation(image, data)
    now = ctx.clock()
    if rel == "newer":
        raise Refused(f"the data of this install was written by version {data}, which is "
                      f"newer than this image ({image}); nothing was backed up")
    if rel == "older":
        found = upgrade.evidence(ctx.state, data)
        if found is None:
            name = f"pre-upgrade-{data}"
            if os.path.lexists(os.path.join(ctx.backups, name + SUFFIX)):
                # An archive of an earlier upgrade from the same version (an install that
                # was restored since): never overwritten, so this one carries the time too.
                name = f"{name}-{utc_stamp(now)}"
            run = archive.begin(ctx.backups, data, now, name)
            _say_removed(run, say)
            say(f"started {name}: the data of version {data}, before the upgrade to "
                f"{image}; to save: {_rows_text([r for r in rows if r.saved])}")
            return 0
        why = (f"the data of version {data} was backed up for this upgrade already, as "
               f"{found[0]}")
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
    with archive.hold_run(ctx.backups):
        made = archive.assemble(ctx.backups, rows)
    upgrade.write_evidence(ctx.state, run["version"], made["name"], made["sha256"])
    say(f"wrote {made['name']} ({made['size']} bytes) to the backups volume: the data of "
        f"version {run['version']}, before the upgrade")
    say(f"sha256 {made['sha256']}")
    say(f"saved: {_rows_text([r for r in rows if r.saved])}")
    say(SECRET_NOTE)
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
        made = archive.assemble(ctx.backups, rows)
    say(f"wrote {made['name']} ({made['size']} bytes) to the backups volume")
    say(f"sha256 {made['sha256']}")
    say(f"saved: {_rows_text([r for r in rows if r.saved])}")
    for row in rows:
        if not row.saved and row.target != table.NO_TARGET:
            say(f"not saved: {row.service} ({row.target}): {row.reason}")
    say(SECRET_NOTE)
    return 0


def _restore_begin(ctx: Context, say) -> int:
    name = ctx.env.get("BP_RESTORE_FILE") or ""
    if not name:
        raise BpError(f"name the archive to restore: BP_RESTORE_FILE=<archive> {TOOLS} run "
                      f"--rm restore ({TOOLS} run --rm -T archive list shows the archives in "
                      f"the backups volume)", USAGE)
    rows = table.load(ctx.table)
    record, continued = restore.begin(ctx.backups, name, read_version(ctx.version_file), rows)
    manifest = record["manifest"]
    count = sum(len(row["files"]) for row in manifest["rows"])
    say(f"{'continuing with' if continued else 'accepted'} {name}: written by version "
        f"{manifest.get('version')} at {manifest.get('created')}, {count} part files, every "
        f"SHA-256 as its manifest states")
    say(f"sha256 {record['sha256']}")
    return 0


def _import(ctx: Context, service: str, say) -> int:
    rows = table.load(ctx.table)
    row = table.row_for(rows, service)
    restore.import_row(ctx.backups, row, ctx.volume(row.target), rows, say, wait_s=ctx.wait_s)
    return 0


def _restore(ctx: Context, say) -> int:
    done = restore.finish_files(ctx.backups, table.load(ctx.table))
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
    done = restore.finish_stores(ctx.backups, table.load(ctx.table))
    say(f"loaded: {_rows_text(done['stores'])}")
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
