"""bp backup and bp restore, offline (plan Task 8.2): the archive's layout and manifest, a
whole backup and restore between two installs, hostile archives, a target that is not
fresh, a killed run's leftovers, and what a child process is started with.

The installs are ``backup_env.Site``: folders for volumes, a Qdrant in memory. The same
code runs in the tools profile's one-shots; tests/container/test_backup.py runs it there.
"""

from __future__ import annotations

import compression.zstd as zstd
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tarfile
import time

import pytest

import backup_env as be
from backup_env import FakeQdrant, Site, archive, layout, read_archive, tree
from bpbackup import cli, files, restore, strictar


@pytest.fixture
def site(tmp_path) -> Site:
    s = Site(tmp_path / "a")
    s.seed()
    yield s
    if s.live is not None:
        s.live.close()


@pytest.fixture
def fresh(tmp_path) -> Site:
    return Site(tmp_path / "b")


def mode(path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


# --- the archive -------------------------------------------------------------------------


def test_archive_name_mode_layout_and_manifest(site):
    name = site.backup()
    assert name == f"bp-{be.VERSION}-{layout.utc_stamp(be.NOW)}.tar.zst"
    path = site.backups / name
    assert mode(path) == 0o600 and path.stat().st_uid == os.geteuid()
    # Nothing else is left in the volume: the parts are gone.
    assert sorted(p.name for p in site.backups.iterdir()) == [name]
    manifest, members = read_archive(path)
    assert members[0][0] == "manifest.json"
    assert manifest["format"] == "bp-backup/1" and manifest["version"] == be.VERSION
    assert manifest["name"] + ".tar.zst" == name
    assert manifest["created"] == layout.utc_text(be.NOW)
    # One row per saved row of the table, in the table's order, and every part file with
    # its size and SHA-256; the members are exactly those files, in that order.
    assert [(r["service"], r["kind"], r["target"]) for r in manifest["rows"]] == [
        ("init", "files", "secrets"), ("postgres", "pg-dump", "postgres-data"),
        ("qdrant", "qdrant-snapshot", "qdrant-data"), ("events", "sqlite", "events-data"),
        ("home", "files", "home-data")]
    listed = [(f"parts/{r['service']}/{f['name']}", f["size"], f["sha256"])
              for r in manifest["rows"] for f in r["files"]]
    assert [(n, len(data), hashlib.sha256(data).hexdigest()) for n, _m, data in members[1:]] \
        == listed
    by_row = {r["service"]: sorted(f["name"] for f in r["files"]) for r in manifest["rows"]}
    assert by_row == {"init": ["files.tar", "meta.json"],
                      "postgres": ["app.dump", "databases", "postgres.dump"],
                      "qdrant": ["bp_health.snapshot", "collections", "notes.snapshot"],
                      "events": ["files.tar", "meta.json"],
                      "home": ["files.tar", "meta.json"]}
    # What is not in the archive is named, with its reason.
    assert manifest["not_included"] == [
        {"service": "cache", "target": "cache-data",
         "reason": "it is a cache and is built again"},
        {"service": "gateway", "target": "-", "reason": "keeps nothing on disk"}]
    assert "not saved: cache (cache-data): it is a cache and is built again" in site.log.getvalue()
    assert "the archive holds every secret of this install and is not encrypted" \
        in site.log.getvalue()
    # The warning is the last line, and it is the fixed text, nothing taken from the run.
    assert site.log.getvalue().rstrip("\n").endswith(cli.ARCHIVE_WARNING)


def test_the_archive_warning_is_fixed_text_and_keeps_its_former_name():
    assert cli.ARCHIVE_WARNING.startswith("the archive holds every secret of this install")
    assert cli.SECRET_NOTE is cli.ARCHIVE_WARNING


def test_parts_are_0640_in_a_setgid_folder_while_a_run_is_open(site, fresh):
    """Every part but the secrets part is 0640 in a 2770 folder: the tools' group reads
    it. The secrets part (init's, target secrets) is uid 7000's alone, 0600 in a 0700
    folder, while it is saved and while it is restored: only 7000 writes and reads it, so
    no other one-shot can read, replace or remove it (review 1, finding 10)."""
    assert site.bp("backup", "begin")[0] == 0
    staging = site.backups / layout.STAGING
    assert mode(staging) == 0o2770
    for service in ("init", "events", "home", "qdrant"):
        assert site.bp("export", service)[0] == 0
        part = staging / service
        private = service == "init"
        assert mode(part) == (0o700 if private else 0o2770), service
        names = sorted(p.name for p in part.iterdir())
        assert "complete" in names and not [n for n in names if n.startswith(".")], names
        assert {mode(p) for p in part.iterdir()} == {0o600 if private else 0o640}, service
    for service in ("events", "home", "qdrant"):
        assert site.bp("export", service)[0] == 0
    site.postgres_part()
    code, out = site.bp("backup")
    assert code == 0, out
    name = next(p.name for p in site.backups.iterdir() if p.name.endswith(".tar.zst"))
    site.copy_archive_to(fresh, name)
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 0, out
    unpacked = fresh.backups / layout.RESTORE
    for part in unpacked.iterdir():
        if not part.is_dir():
            continue
        # The secrets part, and the open restore's id (review round 2 of the Task 8.1
        # follow-ups: restore-store-steps mounts that folder alone), are 7000's alone.
        private = part.name in ("init", restore.OPEN_ID)
        assert mode(part) == (0o700 if private else 0o2770), part.name
        assert {mode(p) for p in part.iterdir()} == {0o600 if private else 0o640}, part.name
    assert (unpacked / "init").is_dir()


def test_the_sqlite_database_is_one_consistent_copy_of_a_live_writer(site, tmp_path):
    """The router keeps writing while it is saved: the database in the archive is what
    SQLite's backup read, with every committed row and none of an open transaction, and the
    -wal and -shm files of the live database are not in the archive."""
    events = site.volume("events-data")
    assert (events / "dlq.sqlite-wal").stat().st_size > 0, "the log was checkpointed away"
    site.live.execute("INSERT INTO dlq (body) VALUES ('not committed')")  # an open transaction
    committed = 400
    name = site.backup()
    site.live.rollback()
    _manifest, members = read_archive(site.backups / name)
    tar_bytes = next(data for n, _m, data in members if n == "parts/events/files.tar")
    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tar:
        assert sorted(tar.getnames()) == ["archives", "archives/2026-11.jsonl", "dlq.sqlite"]
        copy = tmp_path / "copy.sqlite"
        copy.write_bytes(tar.extractfile("dlq.sqlite").read())
    import sqlite3
    conn = sqlite3.connect(copy)
    try:
        assert conn.execute("SELECT count(*) FROM dlq").fetchone() == (committed,)
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        conn.close()
    assert "1 SQLite database through SQLite's backup" in site.log.getvalue()
    # The exporter wrote nothing into the volume it read.
    assert sorted(p.name for p in events.iterdir()) == ["archives", "dlq.sqlite",
                                                        "dlq.sqlite-shm", "dlq.sqlite-wal"]


def test_backup_then_restore_into_a_fresh_install_reproduces_every_target(site, fresh):
    before = {t: tree(site.volume(t)) for t in ("secrets", "home-data")}
    rows_before = site.rows_of_events()
    collections = json.loads(json.dumps(site.qdrant.collections))
    name = site.backup()
    site.copy_archive_to(fresh, name)
    assert mode(fresh.backups / name) == 0o600
    fresh.restore(name)
    for target, want in before.items():
        assert tree(fresh.volume(target)) == want, target
    # The secrets keep their modes: 0440 files in 0750 folders.
    assert {v[1] for v in tree(fresh.volume("secrets")).values() if v[0] == "file"} == {0o440}
    assert {v[1] for v in tree(fresh.volume("secrets")).values() if v[0] == "dir"} == {0o750}
    # The database holds the same rows, and the plain files beside it are back.
    assert fresh.rows_of_events(fresh.volume("events-data")) == rows_before
    assert sorted(p.name for p in fresh.volume("events-data").iterdir()) == ["archives",
                                                                            "dlq.sqlite"]
    assert tree(fresh.volume("events-data") / "archives") \
        == tree(site.volume("events-data") / "archives")
    # Qdrant's collections, the empty one included, and the dumps the Postgres one-shot got.
    assert fresh.qdrant.collections == collections
    assert fresh.loaded_dumps == {"postgres": b"PGDMP-postgres" + b"\0" * 100,
                                  "app": b"PGDMP-app" + b"\1" * 300}
    # Volumes of rows that are not saved stay as they were, and nothing is left behind.
    assert list(fresh.volume("cache-data").iterdir()) == []
    assert sorted(p.name for p in fresh.backups.iterdir()) == [name]
    assert f"the restore of {name} is complete" in fresh.log.getvalue()


def test_qdrant_snapshots_are_fetched_and_deleted_one_at_a_time(site):
    site.qdrant.snapshots["notes"] = {"notes-old.snapshot": b"left by a killed backup"}
    site.backup()
    assert site.qdrant.snapshots == {"bp_health": {}, "notes": {}}
    assert site.qdrant.peak_snapshots == 1, "two snapshots were held at once"
    assert "removed an older snapshot of notes" in site.log.getvalue()


def test_a_collection_name_bp_cannot_hold_stops_the_backup(site):
    site.qdrant.collections["../escape"] = []
    assert site.bp("backup", "begin")[0] == 0
    code, out = site.bp("export", "qdrant")
    assert code == 1 and "a collection whose name bp cannot hold" in out
    assert not (site.backups / layout.STAGING / "qdrant" / "complete").exists()


# --- an unfinished or killed backup ------------------------------------------------------


def test_no_archive_without_every_part_complete(site):
    assert site.bp("backup", "begin")[0] == 0
    for service in ("init", "events", "qdrant"):
        assert site.bp("export", service)[0] == 0
    site.postgres_part()
    code, out = site.bp("backup")  # home's exporter never ran
    assert code == 1 and "the part home is missing" in out
    (site.backups / layout.STAGING / "home").mkdir()
    (site.backups / layout.STAGING / "home" / "files.tar").write_bytes(b"half")
    code, out = site.bp("backup")  # it was killed before it finished
    assert code == 1 and "the part home was not finished" in out
    assert not list(site.backups.glob("*.tar.zst"))


def test_a_killed_run_s_leftovers_are_removed_by_the_next_run(site):
    """What a kill can leave: the parts folder with finished and half-written parts, an
    exporter's temporary files, and an archive that was not renamed into place."""
    assert site.bp("backup", "begin")[0] == 0
    assert site.bp("export", "home")[0] == 0
    staging = site.backups / layout.STAGING
    (staging / "events").mkdir()
    (staging / "events" / ".files.tar.tmp.4242").write_bytes(b"x" * 1000)
    (staging / "events" / ".sqlite.tmp.4242").write_bytes(b"y" * 1000)
    unfinished = site.backups / ".bp-1.4.0-20261117T000000Z.tar.zst.tmp.4242"
    unfinished.write_bytes(b"z" * 1000)
    # Killed a while ago: a run written within FRESH_S is taken to be running (finding 11).
    age(staging)
    earlier = site.backups / "bp-1.3.0-20261101T000000Z.tar.zst"
    earlier.write_bytes(b"an earlier, finished archive")
    name = site.backup()
    assert sorted(p.name for p in site.backups.iterdir()) == sorted([earlier.name, name])
    assert earlier.read_bytes() == b"an earlier, finished archive"
    assert "removed what an earlier, unfinished backup left: .staging" in site.log.getvalue()
    assert f"removed what an earlier, unfinished backup left: {unfinished.name}" \
        in site.log.getvalue()
    # The archive holds this run's parts, not the killed run's.
    manifest, _members = read_archive(site.backups / name)
    assert [r["service"] for r in manifest["rows"]] == ["init", "postgres", "qdrant", "events",
                                                        "home"]


def test_an_exporter_replaces_its_own_older_part(site):
    assert site.bp("backup", "begin")[0] == 0
    assert site.bp("export", "home")[0] == 0
    first = (site.backups / layout.STAGING / "home" / "files.tar").read_bytes()
    (site.volume("home-data") / "new.txt").write_text("added between two runs\n")
    assert site.bp("export", "home")[0] == 0
    assert (site.backups / layout.STAGING / "home" / "files.tar").read_bytes() != first


def test_export_without_an_open_run_and_of_a_row_that_is_not_saved(site):
    code, out = site.bp("export", "home")
    assert code == 2 and "no backup run is open" in out
    assert site.bp("backup", "begin")[0] == 0
    code, out = site.bp("export", "cache")
    assert code == 2 and "cache is not saved (kind none: it is a cache" in out
    code, out = site.bp("export", "postgres")
    assert code == 2 and "saved by its own one-shot on the Postgres image" in out
    code, out = site.bp("export", "nobody")
    assert code == 2 and "no row for 'nobody'" in out


def test_an_unattended_run_has_its_own_name_and_can_have_nothing_to_do(site):
    """Task 8.1 runs the same one-shots as dependencies of first start: keyed by a name
    (pre-upgrade-<old>), and no-ops when the run was opened with nothing to do."""
    name = site.backup(env={"BP_BACKUP_NAME": "pre-upgrade-1.3.0"})
    assert name == "pre-upgrade-1.3.0.tar.zst"
    assert read_archive(site.backups / name)[0]["name"] == "pre-upgrade-1.3.0"
    code, out = site.bp("backup", "begin", env={"BP_BACKUP_NAME": "../x"})
    assert code == 2 and "the backup's name may hold" in out
    code, out = site.bp("backup", "begin", env={"BP_BACKUP_SKIP": "1"})
    assert code == 0 and "nothing to do" in out
    for service in ("init", "events", "home", "qdrant"):
        code, out = site.bp("export", service)
        assert code == 0 and "nothing to do" in out
    assert not (site.backups / layout.STAGING / "home").exists()
    code, out = site.bp("backup")
    assert code == 0 and "no archive was written" in out
    assert sorted(p.name for p in site.backups.iterdir()) == [name]


def test_an_archive_is_never_overwritten(site):
    name = site.backup()
    first = (site.backups / name).read_bytes()
    assert site.bp("backup", "begin")[0] == 0  # the same clock: the same name
    for service in ("init", "events", "home", "qdrant"):
        assert site.bp("export", service)[0] == 0
    site.postgres_part()
    code, out = site.bp("backup")
    assert code == 1 and "exists already; nothing was overwritten" in out
    assert (site.backups / name).read_bytes() == first


# --- what the files kinds refuse to save -------------------------------------------------


@pytest.mark.parametrize("make, said", [
    (lambda d: os.mkfifo(d / "pipe"), "pipe is not a regular file, a folder or a symbolic link"),
    (lambda d: os.mkfifo(d / "a" / "inner"),
     "a/inner is not a regular file, a folder or a symbolic link"),
])
def test_a_special_file_stops_the_backup(site, make, said):
    make(site.volume("home-data"))
    assert site.bp("backup", "begin")[0] == 0
    code, out = site.bp("export", "home")
    assert code == 1 and said in out, out
    part = site.backups / layout.STAGING / "home"
    assert sorted(p.name for p in part.iterdir()) == [], "a part was written all the same"


# Review finding 9 (the coordinator's ruling, which reverses decision 4): a symbolic link
# is saved as a link and put back as a link, and is never followed on either side. Its
# target is stored as it is, absolute or leaving the volume included.
LINKS = {
    "link-to-etc": "/etc/passwd",
    "a/inner": "../admin.json",
    "a/leaves-the-volume": "../../../../../outside/the/volume",
    "dangling": "nowhere",
    "folder-link": "a",
    "long-target": "t/" * 150 + "end",
}


def test_links_are_saved_as_links_and_never_followed(site, fresh, tmp_path):
    home = site.volume("home-data")
    for name, target in LINKS.items():
        os.symlink(target, home / name)
    # What the folder link points at is not saved twice: the walk does not go through it.
    before = tree(home)
    name = site.backup()
    _manifest, members = read_archive(site.backups / name)
    part = dict((n, d) for n, _m, d in members)["parts/home/files.tar"]
    saved = {m.shown: (m.kind, m.target.decode(), m.size)
             for m, _d in strictar.read(io.BytesIO(part), 1000, links=True)}
    for link, target in LINKS.items():
        assert saved[link] == (strictar.LINK, target, 0), link
    assert not [n for n in saved if n.startswith("folder-link/")], "the walk followed a link"
    site.copy_archive_to(fresh, name)
    outside = tmp_path / "outside"
    outside.mkdir()
    fresh.restore(name)
    back = fresh.volume("home-data")
    assert tree(back) == before
    for link, target in LINKS.items():
        assert os.path.islink(back / link) and os.readlink(back / link) == target, link
    assert list(outside.iterdir()) == [], "the restore wrote through a link"
    # The archive itself still holds no link: only a files part does.
    with pytest.raises(layout.Refused, match="holds a symbolic link"):
        list(strictar.read(io.BytesIO(part), 1000))


def test_an_entry_of_another_uid_stops_the_backup(site, tmp_path):
    part = tmp_path / "part"
    part.mkdir()
    with pytest.raises(layout.BpError, match=r"admin\.json is owned by uid \d+, not 4242"):
        files.export(str(site.volume("home-data")), str(part), uid=4242)
    assert list(part.iterdir()) == []


# --- restore: hostile archives -----------------------------------------------------------


def packed(members: list, manifest: dict | None = None, raw_manifest: bytes | None = None,
           tail: bytes = b"") -> bytes:
    """An archive made by hand with the standard library, so anything can be put in it.
    ``members`` are tarfile.TarInfo objects or (name, bytes) pairs."""
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w", format=tarfile.GNU_FORMAT) as tar:
        text = raw_manifest if raw_manifest is not None else json.dumps(manifest).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(text)
        tar.addfile(info, io.BytesIO(text))
        for member in members:
            if isinstance(member, tuple):
                info = tarfile.TarInfo(member[0])
                info.size = len(member[1])
                tar.addfile(info, io.BytesIO(member[1]))
            else:
                tar.addfile(member, io.BytesIO(b"\0" * member.size) if member.isreg() else None)
    return zstd.compress(plain.getvalue()) + tail


def manifest_for(parts: dict[str, dict[str, bytes]], version: str = be.VERSION,
                 kinds: dict | None = None) -> dict:
    kinds = kinds or {"home": ("files", "home-data"), "init": ("files", "secrets"),
                      "events": ("sqlite", "events-data"),
                      "postgres": ("pg-dump", "postgres-data"),
                      "qdrant": ("qdrant-snapshot", "qdrant-data")}
    return {"format": "bp-backup/1", "name": "hostile", "version": version,
            "created": "2026-11-18T00:00:00Z", "not_included": [],
            "rows": [{"service": service, "kind": kinds[service][0], "target": kinds[service][1],
                      "files": [{"name": n, "size": len(d),
                                 "sha256": hashlib.sha256(d).hexdigest()}
                                for n, d in files_.items()]}
                     for service, files_ in parts.items()]}


def special(name: str, kind: bytes, linkname: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    return info


GOOD = {"home": {"x.bin": b"12345"}}


def hostile_archives() -> list[tuple[str, bytes, str]]:
    good = manifest_for(GOOD)
    bad_hash = manifest_for(GOOD)
    bad_hash["rows"][0]["files"][0]["sha256"] = "0" * 64
    short = manifest_for(GOOD)
    short["rows"][0]["files"][0]["size"] = 3
    huge = manifest_for(GOOD)
    huge["rows"][0]["files"][0]["size"] = archive.MAX_TOTAL + 1
    pax = io.BytesIO()
    with tarfile.open(fileobj=pax, mode="w", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("manifest.json")
        text = json.dumps(good).encode()
        info.size = len(text)
        info.pax_headers = {"comment": "x" * 100}
        tar.addfile(info, io.BytesIO(text))
    valid = packed([("parts/home/x.bin", b"12345")], good)
    return [
        ("absolute-path", packed([("/etc/cron.d/x", b"12345")], good),
         "an absolute name"),
        ("dot-dot", packed([("parts/home/../../x.bin", b"12345")], good),
         "'.' or '..' component"),
        ("dot-dot-first", packed([("../x.bin", b"12345")], good), "'.' or '..' component"),
        ("symbolic-link", packed([special("parts/home/x.bin", tarfile.SYMTYPE, "/etc/passwd")],
                                 good), "holds a symbolic link"),
        ("hard-link", packed([special("parts/home/x.bin", tarfile.LNKTYPE, "manifest.json")],
                             good), "holds a hard link"),
        ("character-device", packed([special("parts/home/x.bin", tarfile.CHRTYPE)], good),
         "holds a character device"),
        ("block-device", packed([special("parts/home/x.bin", tarfile.BLKTYPE)], good),
         "holds a block device"),
        ("fifo", packed([special("parts/home/x.bin", tarfile.FIFOTYPE)], good), "holds a FIFO"),
        ("folder-member", packed([special("parts/home/x.bin", tarfile.DIRTYPE)], good),
         "not the ones its manifest lists"),
        ("pax-header", zstd.compress(pax.getvalue()), "holds a pax header"),
        ("member-not-in-the-manifest", packed([("parts/home/x.bin", b"12345"),
                                               ("parts/home/y.bin", b"extra")], good),
         "more members than its manifest lists"),
        ("member-of-another-name", packed([("parts/home/y.bin", b"12345")], good),
         "not the ones its manifest lists"),
        ("member-missing", packed([], good), "fewer members than its manifest lists"),
        ("oversize-member", packed([("parts/home/x.bin", b"12345" * 100_000)], short),
         "is not the size its manifest states"),
        ("oversize-stream", packed([("parts/home/x.bin", b"12345")], good,
                                   tail=b"")[:0] + zstd.compress(
            _tar_bytes(good, [("parts/home/x.bin", b"12345")], pad=64 * 1024 * 1024)),
         "more members than its manifest lists"),
        ("oversize-total", packed([("parts/home/x.bin", b"12345")], huge),
         "more bytes than a restore accepts"),
        ("oversize-manifest", packed([], raw_manifest=b" " * (archive.MAX_MANIFEST + 1)),
         "does not begin with a manifest of an accepted size"),
        ("bad-hash", packed([("parts/home/x.bin", b"12345")], bad_hash),
         "does not have the SHA-256 its manifest states"),
        ("newer-version", packed([("parts/home/x.bin", b"12345")],
                                 manifest_for(GOOD, version="1.4.1")),
         "written by version 1.4.1, which is newer than this image (1.4.0)"),
        ("newer-major", packed([("parts/home/x.bin", b"12345")],
                               manifest_for(GOOD, version="2.0.0-rc.1")),
         "is newer than this image"),
        # Task 8.1: a restore does not migrate, so an older archive is refused too.
        ("older-version", packed([("parts/home/x.bin", b"12345")],
                                 manifest_for(GOOD, version="1.4.0-rc.1")),
         "written by version 1.4.0-rc.1, which is older than this image (1.4.0)"),
        ("no-version", packed([("parts/home/x.bin", b"12345")],
                              manifest_for(GOOD, version="latest")), "no usable version"),
        ("other-format", packed([], {**good, "format": "bp-backup/2"}),
         "is not a bp-backup/1 manifest"),
        # Review 1, finding 6: `created` reaches the owner's terminal, so it must be the
        # time bp backup writes, not text of the archive maker's choice.
        ("created-with-escapes", packed([("parts/home/x.bin", b"12345")],
                                        {**good, "created": "\x1b]0;owned\x07\x1b[2J"}),
         "names no creation time in the form 2026-11-18T11:06:40Z"),
        ("created-with-a-newline", packed([("parts/home/x.bin", b"12345")],
                                          {**good, "created": "2026-11-18T00:00:00Z\nbp: ok"}),
         "names no creation time in the form 2026-11-18T11:06:40Z"),
        ("created-not-text", packed([("parts/home/x.bin", b"12345")],
                                    {**good, "created": 20261118}),
         "names no creation time in the form 2026-11-18T11:06:40Z"),
        ("created-missing", packed([("parts/home/x.bin", b"12345")],
                                   {k: v for k, v in good.items() if k != "created"}),
         "names no creation time in the form 2026-11-18T11:06:40Z"),
        ("manifest-not-json", packed([], raw_manifest=b"{not json"), "manifest is not JSON"),
        ("manifest-not-first", zstd.compress(_tar_bytes(None, [("parts/home/x.bin", b"1")])),
         "does not begin with a manifest"),
        ("row-the-table-does-not-save", packed(
            [("parts/cache/x.bin", b"12345")],
            manifest_for({"cache": {"x.bin": b"12345"}}, kinds={"cache": ("files", "cache-data")})),
         "holds a part for cache, which this image's backup table does not save"),
        ("row-of-another-kind", packed(
            [("parts/home/x.bin", b"12345")],
            manifest_for(GOOD, kinds={"home": ("files", "secrets")})),
         "this image's table says files of home-data"),
        ("part-file-name-with-a-slash", packed([], {**good, "rows": [
            {**good["rows"][0], "files": [{**good["rows"][0]["files"][0], "name": "a/b"}]}]}),
         "malformed file entry"),
        ("service-name-with-dots", packed([], {**good, "rows": [
            {**good["rows"][0], "service": ".."}]}), "malformed row"),
        ("not-zstd", b"this is not an archive at all" * 10, "zstd stream"),
        ("cut-short", valid[:len(valid) // 2], "zstd stream cannot be read"),
        ("no-end-mark", zstd.compress(no_end(_tar_bytes(good, [("parts/home/x.bin", b"12345")]))),
         "ends without its end mark"),
        ("empty-file", b"", "zstd stream"),
    ]


def no_end(tar: bytes) -> bytes:
    """The tar without its end mark: every trailing zero block cut off (the standard
    library pads to 10240 bytes, so cutting two blocks would leave an end mark)."""
    cut = tar.rstrip(b"\0")
    return cut + b"\0" * (-len(cut) % 512)


def _tar_bytes(manifest: dict | None, members: list[tuple[str, bytes]], pad: int = 0) -> bytes:
    """A plain tar by the standard library; ``pad`` appends that many more members' worth
    of zero-filled files after the listed ones (an archive larger than its manifest)."""
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w", format=tarfile.GNU_FORMAT) as tar:
        if manifest is not None:
            text = json.dumps(manifest).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text))
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if pad:
            info = tarfile.TarInfo("parts/home/zeros")
            info.size = pad
            tar.addfile(info, io.BytesIO(b"\0" * pad))
    return plain.getvalue()


@pytest.mark.parametrize("data, said", [(d, s) for _n, d, s in hostile_archives()],
                         ids=[n for n, _d, _s in hostile_archives()])
def test_a_hostile_archive_is_refused_and_nothing_is_changed(fresh, data, said):
    (fresh.volume("home-data") / "kept.txt").write_text("already here\n")
    before = tree(fresh.volumes)
    (fresh.backups / "hostile.tar.zst").write_bytes(data)
    results = fresh.phase_one("hostile.tar.zst")
    assert list(results) == ["begin"], "a restore one-shot ran after the archive was refused"
    code, out = results["begin"]
    assert code == 3 and said in out, out
    # No part of it was unpacked, and no volume was touched.
    assert sorted(p.name for p in fresh.backups.iterdir()) == ["hostile.tar.zst"]
    assert tree(fresh.volumes) == before
    code, out = fresh.bp("import", "home")
    assert code == 2 and "no restore is open" in out


@pytest.mark.parametrize("name", ["../etc/passwd", "/backups/x.tar.zst", ".hidden.tar.zst",
                                  "x.tar.gz", "a b.tar.zst", "sub/x.tar.zst", "x.tar.zst/..",
                                  "-x.tar.zst", ""])
def test_an_archive_is_named_by_a_plain_file_name_only(fresh, name):
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code in (2, 3), out
    assert "an archive is named by its file name alone" in out or "name the archive" in out
    for verb in ("get", "put"):
        code, out = fresh.bp("archive", verb, name, stdin=io.BytesIO(b"x"),
                             binary_out=io.BytesIO())
        assert code in (2, 3), (verb, out)
    assert list(fresh.backups.iterdir()) == []


def test_a_link_in_place_of_the_archive_is_refused(fresh, tmp_path):
    target = tmp_path / "elsewhere.tar.zst"
    target.write_bytes(packed([("parts/home/x.bin", b"12345")], manifest_for(GOOD)))
    os.symlink(target, fresh.backups / "linked.tar.zst")
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": "linked.tar.zst"})
    assert code == 3 and "there is no archive named linked.tar.zst" in out


def files_part(entries: list, uid: int | None = None,
               gid: int | None = None) -> dict[str, bytes]:
    """A files part made by hand: {"files.tar": ..., "meta.json": ...}. ``entries`` are
    tarfile.TarInfo objects or (name, bytes) pairs, owned by this process unless told."""
    uid = os.geteuid() if uid is None else uid
    gid = os.getegid() if gid is None else gid
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for entry in entries:
            if isinstance(entry, tuple):
                info = tarfile.TarInfo(entry[0])
                info.size = len(entry[1])
                data = entry[1]
            else:
                info, data = entry, b""
            info.uid, info.gid = uid, gid
            info.mode = info.mode or 0o600
            tar.addfile(info, io.BytesIO(data) if info.isreg() else None)
    return {"files.tar": plain.getvalue(), "meta.json": b"{}\n"}


# A group this process is not in.
OTHER_GID = max([os.getegid(), *os.getgroups()]) + 4242


def folder(name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o700
    return info


@pytest.mark.parametrize("part, said", [
    (files_part([("/etc/x", b"1")]), "an absolute name"),
    (files_part([folder("a"), ("a/../../x", b"1")]), "'.' or '..' component"),
    (files_part([special("d", tarfile.SYMTYPE, "/etc"), ("d/x", b"1")]),
     "puts d/x in a folder it does not hold"),
    (files_part([special("d", tarfile.SYMTYPE, "/tmp"), folder("d/e")]),
     "puts d/e in a folder it does not hold"),
    (files_part([special("x", tarfile.SYMTYPE, "")]),
     "a symbolic link with an empty or malformed target"),
    (files_part([special("x", tarfile.SYMTYPE, "a\0b")]),
     "a symbolic link with an empty or malformed target"),
    (files_part([special("x", tarfile.SYMTYPE, "y"), folder("x")]), "holds x twice"),
    (files_part([folder("x"), special("x", tarfile.SYMTYPE, "y")]), "holds x twice"),
    (files_part([folder("d"), special("d/x", tarfile.LNKTYPE, "d")]), "holds a hard link"),
    (files_part([special("null", tarfile.CHRTYPE)]), "holds a character device"),
    (files_part([special("disk", tarfile.BLKTYPE)]), "holds a block device"),
    (files_part([special("pipe", tarfile.FIFOTYPE)]), "holds a FIFO"),
    (files_part([("deep/x", b"1")]), "in a folder it does not hold"),
    (files_part([folder("d"), folder("d")]), "holds the folder d twice"),
    (files_part([("x", b"1")], uid=0), "for uid 0; this restore runs as uid"),
    (files_part([(files.IN_PROGRESS, b"1")]), f"holds a file named {files.IN_PROGRESS}"),
    # Review 1, finding 13: a group this restore is not in is refused here, before any
    # volume is written, not when the file is written.
    (files_part([folder("d"), ("d/x", b"1")], gid=OTHER_GID),
     f"gives d the group {OTHER_GID}; this restore is not in that group"),
    ({"files.tar": b"not a tar" * 100, "meta.json": b"{}"}, "a header with a malformed number"),
    ({"files.tar": no_end(files_part([("x", b"1")])["files.tar"]), "meta.json": b"{}"},
     "ends without its end mark"),
    ({"files.tar": files_part([("x", b"1")])["files.tar"]}, "is not a files part"),
    ({"files.tar": files_part([("x", b"1")])["files.tar"], "meta.json": b"{}", "more": b"x"},
     "is not a files part"),
], ids=["absolute-path", "dot-dot", "file-below-a-link", "folder-below-a-link",
        "link-with-no-target", "link-target-with-a-nul", "link-then-folder",
        "folder-then-link", "hard-link",
        "character-device",
        "block-device", "fifo", "missing-folder", "folder-twice", "another-uid",
        "the-in-progress-flag", "a-group-it-is-not-in", "not-a-tar", "cut-short", "no-meta", "an-extra-file"])
def test_a_hostile_files_part_is_refused_before_any_volume_is_written(fresh, part, said):
    """The archive's own hashes are right (whoever made it made the manifest too), so the
    part reaches the row's one-shot. It reads the part from end to end before it marks its
    volume fresh, and one refusal means no row writes."""
    good = files_part([folder("s"), ("s/secret", b"value")])
    parts = {"init": good, "home": part}
    data = packed([(f"parts/{s}/{n}", d) for s, fs in parts.items() for n, d in fs.items()],
                  manifest_for(parts))
    (fresh.backups / "crafted.tar.zst").write_bytes(data)
    results = fresh.phase_one("crafted.tar.zst")
    assert results["begin"][0] == 0, results["begin"]
    code, out = results["home"]
    assert code == 3 and said in out, out
    code, out = results["init"]
    assert code == 3 and "nothing was written to secrets: the restore was refused for home" in out
    for target in ("secrets", "home-data", "events-data"):
        assert list(fresh.volume(target).iterdir()) == [], target
    code, out = fresh.bp("restore")
    assert code == 1 and "the restore is not complete for" in out


# --- restore: only into fresh volumes ----------------------------------------------------


@pytest.mark.parametrize("target, service", [("home-data", "home"), ("secrets", "init"),
                                             ("events-data", "events"),
                                             ("postgres-data", "postgres"),
                                             ("qdrant-data", "qdrant")])
def test_restore_into_a_target_that_is_not_fresh_is_refused_with_nothing_changed(
        site, fresh, target, service):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    (fresh.volume(target) / "already-here").write_text("someone's data\n")
    before = tree(fresh.volumes)
    results = fresh.phase_one(name)
    assert results["begin"][0] == 0
    code, out = results[service]
    assert code == 3, out
    assert f"the volume {target} is not fresh: it holds 1 entry (already-here)" in out
    assert "Restore only goes into fresh volumes; nothing was changed" in out
    for other, (code, out) in results.items():
        if other not in ("begin", service):
            assert code == 3 and f"the restore was refused for {service}" in out, (other, out)
    assert tree(fresh.volumes) == before, "a volume was written although one target was not fresh"
    assert fresh.qdrant.collections == {}
    code, out = fresh.bp("restore")
    assert code == 1 and "the restore is not complete for" in out
    code, out = fresh.bp("import-store", "qdrant")
    assert code == 2 and "phase one of the restore is not complete" in out
    # Once the target is fresh, the same restore goes through.
    (fresh.volume(target) / "already-here").unlink()
    fresh.restore(name)
    assert tree(fresh.volume("home-data")) == tree(site.volume("home-data"))


def test_a_restore_one_shot_that_never_starts_stops_the_others_with_nothing_changed(site, fresh):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    assert fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})[0] == 0
    code, out = fresh.bp("import", "home", wait_s=0.5)  # the others never run
    assert code == 4 and "had not checked their volume: init, postgres, qdrant, events" in out
    assert list(fresh.volume("home-data").iterdir()) == []


def test_qdrant_collection_with_points_is_refused_and_nothing_is_loaded(site, fresh):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    results = fresh.phase_one(name)
    assert all(code == 0 for code, _ in results.values()), results
    assert fresh.bp("restore")[0] == 0
    fresh.qdrant.collections = {"notes": [{"id": 9}], "bp_health": []}
    code, out = fresh.bp("import-store", "qdrant")
    assert code == 3 and "the Qdrant collection notes already holds 1 points" in out
    assert fresh.qdrant.collections == {"notes": [{"id": 9}], "bp_health": []}
    assert not [r for r in fresh.qdrant.requests if "upload" in r[1]]
    # An empty collection of the same name (first start's bp_health) is not in the way.
    fresh.qdrant.collections = {"bp_health": []}
    code, out = fresh.bp("import-store", "qdrant")
    assert code == 0, out
    assert fresh.qdrant.collections == site.qdrant.collections


# --- restore: a killed run is run again --------------------------------------------------


def test_a_killed_restore_is_run_again_and_completes(site, fresh, monkeypatch):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    real = files.restore_into
    calls = []

    def dies_in_home(volume, tar_path, uid=None, **kw):
        if volume.endswith("home-data") and not calls:
            calls.append(volume)
            real(volume, tar_path, uid, **kw)
            os.unlink(os.path.join(volume, "audit.log"))  # as if it had not got that far
            raise KeyboardInterrupt  # the one-shot is killed here
        return real(volume, tar_path, uid, **kw)

    monkeypatch.setattr(files, "restore_into", dies_in_home)
    with pytest.raises(KeyboardInterrupt):
        fresh.restore(name)
    home = fresh.volume("home-data")
    assert (home / files.IN_PROGRESS).is_file() and not (home / "audit.log").exists()
    assert not (fresh.backups / layout.RESTORE / "home.done").exists()
    # The next run: the rows that are done are skipped, home is emptied and written again.
    fresh.log.truncate(0)
    fresh.restore(name)
    said = fresh.log.getvalue()
    assert f"continuing with {name}" in said
    assert "init: already restored by an earlier run of this restore; skipped" in said
    assert tree(home) == tree(site.volume("home-data"))
    assert tree(fresh.volume("secrets")) == tree(site.volume("secrets"))
    assert not (fresh.backups / layout.RESTORE).exists()


def test_a_half_written_volume_of_another_restore_is_not_touched(site, fresh):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    home = fresh.volume("home-data")
    (home / files.IN_PROGRESS).write_text("0" * 64 + "\n")  # another archive's restore
    (home / "theirs.txt").write_text("not ours\n")
    results = fresh.phase_one(name)
    code, out = results["home"]
    assert code == 3 and "the volume home-data is not fresh: it holds 2 entries" in out
    assert (home / "theirs.txt").read_text() == "not ours\n"


def test_unpacked_parts_that_changed_are_not_continued(site, fresh):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    assert fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})[0] == 0
    part = fresh.backups / layout.RESTORE / "home" / "files.tar"
    data = bytearray(part.read_bytes())
    data[700] ^= 0xFF
    part.write_bytes(bytes(data))
    (fresh.backups / layout.RESTORE / "home.refused").write_text("{}")
    code, out = fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
    assert code == 0 and f"accepted {name}" in out and "continuing" not in out
    assert hashlib.sha256(part.read_bytes()).hexdigest() == next(
        f["sha256"] for r in archive.read_verified(str(fresh.backups))["manifest"]["rows"]
        if r["service"] == "home" for f in r["files"] if f["name"] == "files.tar")
    assert not (fresh.backups / layout.RESTORE / "home.refused").exists()


def test_restore_marks_are_as_restore_py_says(site, fresh):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    results = fresh.phase_one(name)
    assert all(code == 0 for code, _ in results.values())
    marks = sorted(p.name for p in (fresh.backups / layout.RESTORE).iterdir() if p.is_file())
    assert marks == ["archive.sha256", "events.done", "events.fresh", "home.done", "home.fresh", "init.done",
                     "init.fresh", "postgres.fresh", "qdrant.fresh", "verified"]
    code, out = fresh.bp("restore")
    assert code == 0
    assert "restored: init (secrets), events (events-data), home (home-data)" in out
    assert "fresh, and loaded next: postgres (postgres-data), qdrant (qdrant-data)" in out
    assert "--profile tools run --rm restore-stores" in out
    assert (fresh.backups / layout.RESTORE / restore.PHASE_ONE).is_file()
    code, out = fresh.bp("restore", "stores")
    assert code == 1 and "the restore is not complete for: postgres, qdrant" in out


# --- the archives in the volume ----------------------------------------------------------


def test_archive_list_get_and_put(site, fresh):
    code, out = fresh.bp("archive", "list")
    assert code == 0 and "no archive in the backups volume" in out
    name = site.backup()
    code, out = site.bp("archive", "list")
    size = (site.backups / name).stat().st_size
    assert code == 0 and f"{name}  {size} bytes  " in out
    site.copy_archive_to(fresh, name)
    assert (fresh.backups / name).read_bytes() == (site.backups / name).read_bytes()
    digest = hashlib.sha256((site.backups / name).read_bytes()).hexdigest()
    assert f"sha256 {digest}" in fresh.log.getvalue()
    # put never replaces, and stores nothing when nothing arrives.
    code, out = fresh.bp("archive", "put", name, stdin=io.BytesIO(b"other bytes"))
    assert code == 3 and "exists already in the backups volume; nothing was overwritten" in out
    assert (fresh.backups / name).read_bytes() == (site.backups / name).read_bytes()
    code, out = fresh.bp("archive", "put", "empty.tar.zst", stdin=io.BytesIO(b""))
    assert code == 2 and "nothing arrived on standard input" in out
    assert sorted(p.name for p in fresh.backups.iterdir()) == [name]
    code, out = fresh.bp("archive", "get", "missing.tar.zst", binary_out=io.BytesIO())
    assert code == 1 and "there is no archive named missing.tar.zst" in out


# --- what a child process is started with ------------------------------------------------


def test_no_secret_reaches_an_argv_an_environment_or_the_output(tmp_path, monkeypatch):
    """A whole backup and restore with every child process recorded: its argv and its
    environment hold none of the secrets in /secrets and not Qdrant's key, and neither does
    anything bp printed. Qdrant's key comes from the secret helper through a pipe (here a
    stand-in helper that prints this run's key), and is sent in the request header only."""
    key = be.stand_in("qdrant-live")
    helper = tmp_path / "secret-helper"
    helper.write_text("#!/bin/sh\n[ \"$1 $2\" = 'firststart qdrant-api-key' ] || exit 4\n"
                      f"cat {tmp_path / 'key'}\n")
    helper.chmod(0o755)
    (tmp_path / "key").write_text(key + "\n")
    site = Site(tmp_path / "a", qdrant_server=FakeQdrant(key=key))
    site.seed()
    fresh = Site(tmp_path / "b", qdrant_server=FakeQdrant(key=key))
    children: list[tuple[list[str], dict]] = []

    class RecordingPopen(subprocess.Popen):
        """Every way the subprocess module starts a child ends here."""

        def __init__(self, argv, *args, **kwargs):
            assert not kwargs.get("shell"), "a child was started through a shell"
            env = kwargs.get("env")
            children.append(([os.fspath(a) for a in argv],
                             dict(os.environ if env is None else env)))
            super().__init__(argv, *args, **kwargs)

    def no_other_way(*args, **kwargs):
        raise AssertionError("bp started a child process another way")

    monkeypatch.setattr(subprocess, "Popen", RecordingPopen)
    # On Linux, Popen itself may start the child with os.posix_spawn; the recorded Popen is
    # allowed, so make it use its other path (fork and exec) rather than the patched one.
    monkeypatch.setattr(subprocess, "_USE_POSIX_SPAWN", False)
    for name in ("system", "popen", "execv", "execve", "execvp", "execvpe", "posix_spawn",
                 "posix_spawnp", "forkpty"):
        monkeypatch.setattr(os, name, no_other_way)
    # The key is read the way the image reads it: through the helper, not handed over.
    for s in (site, fresh):
        monkeypatch.setattr(s.qdrant, "client", lambda s=s: be.qdrant.Client(
            be.qdrant.read_key(str(helper)), s.qdrant.connect))
    try:
        name = site.backup()
        site.copy_archive_to(fresh, name)
        fresh.restore(name)
    finally:
        site.live.close()
    assert tree(fresh.volume("secrets")) == tree(site.volume("secrets"))
    values = site.values + [key]
    assert len(values) == 5 and all(len(v) > 30 for v in values)
    assert [argv for argv, _env in children] == [[str(helper), "firststart", "qdrant-api-key"]] * 2
    for argv, env in children:
        for value in values:
            assert value not in " ".join(argv), "a secret in a child's argv"
            assert not [k for k, v in env.items() if value in v], "a secret in a child's environment"
    printed = site.log.getvalue() + fresh.log.getvalue()
    assert not [v for v in values if v in printed], "a secret in bp's output"
    # The key travels in the api-key header and in no request line.
    sent = site.qdrant.requests + fresh.qdrant.requests
    assert sent and all(headers.get("api-key") == key for _m, _p, headers in sent)
    assert not [path for _m, path, _h in sent if key in path]
    # The secrets are in the archive, as the plan says, and nowhere else in the volume.
    assert any(v.encode() in data for _n, _m, data in read_archive(site.backups / name)[1]
               for v in site.values)


def test_strictar_reads_what_it_writes(tmp_path):
    long_name = b"d/" + b"n" * 180 + b"/\xff\xfe-not-utf8"
    out = io.BytesIO()
    writer = strictar.Writer(out)
    writer.add_dir(strictar.Member(b"d", strictar.DIR, 0o2750, 7100, 7020, 0, 1_700_000_000))
    writer.add_dir(strictar.Member(b"d/" + b"n" * 180, strictar.DIR, 0o700, 7100, 7100, 0, 5))
    writer.add_file(strictar.Member(long_name, strictar.FILE, 0o640, 3_000_000, 4_000_000, 5,
                                    2 ** 33), io.BytesIO(b"hello"))
    writer.add_file(strictar.Member(b"empty", strictar.FILE, 0o600, 1, 2, 0, 0), io.BytesIO(b""))
    writer.close()
    got = [(m.name, m.kind, m.mode, m.uid, m.gid, m.size, m.mtime, d.read())
           for m, d in strictar.read(io.BytesIO(out.getvalue()), 10)]
    assert got == [(b"d", "dir", 0o2750, 7100, 7020, 0, 1_700_000_000, b""),
                   (b"d/" + b"n" * 180, "dir", 0o700, 7100, 7100, 0, 5, b""),
                   (long_name, "file", 0o640, 3_000_000, 4_000_000, 5, 2 ** 33, b"hello"),
                   (b"empty", "file", 0o600, 1, 2, 0, 0, b"")]
    # The standard library reads it as the same tar.
    with tarfile.open(fileobj=io.BytesIO(out.getvalue())) as tar:
        assert [(m.isdir(), m.size, m.uid) for m in tar] == [(True, 0, 7100), (True, 0, 7100),
                                                             (False, 5, 3_000_000),
                                                             (False, 0, 1)]
    with pytest.raises(layout.Refused, match="more than 2 members"):
        list(strictar.read(io.BytesIO(out.getvalue()), 2))
    with pytest.raises(layout.Refused, match="checksum is wrong"):
        broken = bytearray(out.getvalue())
        broken[0] ^= 1
        list(strictar.read(io.BytesIO(bytes(broken)), 10))
    # A size no octal field can hold is written as a number, never as a pax header.
    big = strictar._header(b"big", b"0", 0o600, 1, 2, 8 ** 11 + 7, 0)
    assert strictar._parse_number(big[124:136]) == 8 ** 11 + 7


def test_strictar_reads_the_links_it_writes_only_when_told_to(tmp_path):
    """Review finding 9: a files part holds symbolic links; the archive around it does not.
    A target longer than a header holds goes in a GNU "K" record, as a long name goes in
    an "L" one, and the standard library reads both the same way."""
    long_target = b"/abs/" + b"x" * 200 + b"/\xff-not-utf8"
    long_name = b"n" * 150
    out = io.BytesIO()
    writer = strictar.Writer(out)
    writer.add_link(strictar.Member(b"short", strictar.LINK, 0o777, 7100, 7100, 0, 9,
                                    b"../up"))
    writer.add_link(strictar.Member(long_name, strictar.LINK, 0o777, 7100, 7020, 0, 10,
                                    long_target))
    writer.add_file(strictar.Member(b"after", strictar.FILE, 0o600, 7100, 7100, 2, 11),
                    io.BytesIO(b"ok"))
    writer.close()
    got = [(m.name, m.kind, m.uid, m.gid, m.size, m.mtime, m.target, d.read())
           for m, d in strictar.read(io.BytesIO(out.getvalue()), 10, links=True)]
    assert got == [(b"short", "link", 7100, 7100, 0, 9, b"../up", b""),
                   (long_name, "link", 7100, 7020, 0, 10, long_target, b""),
                   (b"after", "file", 7100, 7100, 2, 11, b"", b"ok")]
    with tarfile.open(fileobj=io.BytesIO(out.getvalue())) as tar:
        assert [(m.issym(), m.name, m.linkname) for m in tar][:2] == [
            (True, "short", "../up"),
            (True, long_name.decode(), long_target.decode("utf-8", "surrogateescape"))]
    with pytest.raises(layout.Refused, match="holds a symbolic link; only regular files"):
        list(strictar.read(io.BytesIO(out.getvalue()), 10))
    # A long-link record that is not followed by a link is refused.
    k_then_file = io.BytesIO()
    writer = strictar.Writer(k_then_file)
    writer._long_record(b"K", b"x" * 200)
    writer.add_file(strictar.Member(b"f", strictar.FILE, 0o600, 1, 1, 0, 0), io.BytesIO(b""))
    writer.close()
    with pytest.raises(layout.Refused, match="malformed long-link record"):
        list(strictar.read(io.BytesIO(k_then_file.getvalue()), 10, links=True))
    # Only links carry a target, and a link carries no data.
    with pytest.raises(ValueError):
        strictar.Writer(io.BytesIO()).add_link(
            strictar.Member(b"x", strictar.LINK, 0o777, 1, 1, 0, 0, b""))


def test_versions_compare_as_semantic_versions():
    ordered = ["0.0.0-dev", "0.0.0", "0.9.10", "0.10.0-alpha", "0.10.0-alpha.1",
               "0.10.0-alpha.beta", "0.10.0-rc.1", "0.10.0", "1.0.0", "10.0.0"]
    assert sorted(ordered, key=layout.version_key) == ordered
    for bad in ("1.2", "v1.2.3", "1.2.3.4", "01.2.3", "1.2.3-", "", "latest"):
        with pytest.raises(ValueError):
            layout.version_key(bad)


def test_only_the_version_whose_table_wrote_an_archive_restores_it():
    """Task 8.1, review 1, finding 3: "written_by" names the writer; "version" the data. An
    archive of older data is taken only by its writer (the archive of an upgrade); an
    archive without "written_by" (Task 8.2's first manifests) was written by its version."""
    accept = [("1.4.0", None), ("1.4.0", "1.4.0"), ("1.3.0", "1.4.0"), ("1.4.0-dev", "1.4.0")]
    refuse = [("1.3.0", None, "older than this image"), ("1.3.0", "1.3.0", "older than this image"),
              ("1.4.0", "1.5.0", "only version 1.5.0 restores it"),
              ("1.3.0", "1.3.5", "only version 1.3.5 restores it"),
              ("1.5.0", "1.5.0", "newer than this image"), ("1.5.0", "1.4.0", "writer older"),
              ("1.4.0", "1.4", "no usable version"), ("1.4.0", 140, "no usable version")]
    for data, writer in accept:
        manifest = manifest_for(GOOD, version=data)
        if writer is not None:
            manifest["written_by"] = writer
        assert archive.check_manifest(manifest, "1.4.0")["version"] == data
    for data, writer, message in refuse:
        manifest = manifest_for(GOOD, version=data)
        if writer is not None:
            manifest["written_by"] = writer
        with pytest.raises(layout.Refused, match=message):
            archive.check_manifest(manifest, "1.4.0")


# --- review round 1 ----------------------------------------------------------------------


@pytest.mark.parametrize("sidecar", ["-wal", "-shm", "-journal"])
def test_sqlite_is_read_without_locks_only_with_no_log_or_lock_file_beside_it(
        tmp_path, monkeypatch, sidecar):
    """Finding 1: when SQLite cannot open the database read-only (as on a read-only volume
    it may not), a read without locks (immutable=1) is the copy only if no -wal, -shm or
    -journal file is beside it, whatever its size. Otherwise the backup stops and says
    which file and what to do: such a read would ignore a writer and a hot journal."""
    import sqlite3
    db = tmp_path / "dlq.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (v)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    real = sqlite3.connect
    opened: list[str] = []

    def connect(target, *args, **kwargs):
        if isinstance(target, str) and target.startswith("file:"):
            opened.append(target.split("?", 1)[1])
            if "immutable" not in target:
                raise sqlite3.OperationalError("unable to open database file")
        return real(target, *args, **kwargs)

    monkeypatch.setattr(files.sqlite3, "connect", connect)
    files.sqlite_copy(str(db), str(tmp_path / "copy-1"))
    assert opened == ["mode=ro", "mode=ro&immutable=1"]
    assert (tmp_path / "copy-1").stat().st_size > 0
    (tmp_path / f"dlq.sqlite{sidecar}").write_bytes(b"")
    opened.clear()
    with pytest.raises(layout.BpError) as raised:
        files.sqlite_copy(str(db), str(tmp_path / "copy-2"), service="event-router")
    assert opened == ["mode=ro"], "a read without locks was made beside a log or lock file"
    said = str(raised.value)
    assert f"dlq.sqlite{sidecar} is beside it" in said, said
    assert ("docker compose --env-file images.lock stop event-router, run the backup again, "
            "then docker compose --env-file images.lock start event-router") in said, said
    assert not (tmp_path / "copy-2").exists()


def with_extra_part_file(path, service: str, name: str, data: bytes) -> bytes:
    """The archive at ``path`` with one more file in ``service``'s part, its manifest
    entry included: an archive bp would accept, as a crafted one could be."""
    manifest, members = read_archive(path)
    for row in manifest["rows"]:
        if row["service"] == service:
            row["files"].append({"name": name, "size": len(data),
                                 "sha256": hashlib.sha256(data).hexdigest()})
    ordered = [(f"parts/{r['service']}/{f['name']}") for r in manifest["rows"] for f in r["files"]]
    contents = {n: d for n, _m, d in members[1:]}
    contents[f"parts/{service}/{name}"] = data
    return packed([(n, contents[n]) for n in ordered], manifest)


def test_a_part_file_named_like_a_qdrant_mark_does_not_skip_the_collection(site, fresh):
    """Finding 4: a part file notes.snapshot.done is only a file of the archive; the
    collection notes is loaded all the same, and the restore's own marks are elsewhere."""
    name = site.backup()
    data = with_extra_part_file(site.backups / name, "qdrant", "notes.snapshot.done", b"")
    (fresh.backups / "crafted.tar.zst").write_bytes(data)
    fresh.restore("crafted.tar.zst")
    assert fresh.qdrant.collections == site.qdrant.collections


def test_a_restore_killed_after_a_volume_was_written_is_run_again(site, fresh, monkeypatch):
    """Finding 2, file rows: killed after every file is back but before the row's done mark
    is written, the volume still holds this restore's flag, so the next run empties it and
    writes it again instead of finding it "not fresh"."""
    name = site.backup()
    site.copy_archive_to(fresh, name)
    real = restore._set
    killed = []

    def dies_before_the_mark(backups, mark, data=None):
        if mark == "home.done" and not killed:
            killed.append(mark)
            raise KeyboardInterrupt
        return real(backups, mark, data)

    monkeypatch.setattr(restore, "_set", dies_before_the_mark)
    with pytest.raises(KeyboardInterrupt):
        fresh.restore(name)
    assert killed and (fresh.volume("home-data") / files.IN_PROGRESS).is_file()
    fresh.restore(name)
    assert tree(fresh.volume("home-data")) == tree(site.volume("home-data"))


def test_a_restore_killed_after_its_done_mark_skips_the_row_and_removes_the_flag(
        site, fresh, monkeypatch):
    """Finding 2: the done mark, which carries the archive's SHA-256, is written before the
    flag is removed; flag and mark together mean done, and the next run removes the flag."""
    name = site.backup()
    site.copy_archive_to(fresh, name)
    real = os.unlink
    killed = []

    def dies_before_the_flag_goes(path, *args, **kwargs):
        if str(path).endswith(files.IN_PROGRESS) and "home-data" in str(path) and not killed:
            killed.append(path)
            raise KeyboardInterrupt
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", dies_before_the_flag_goes)
    with pytest.raises(KeyboardInterrupt):
        fresh.restore(name)
    assert killed, "the flag was not removed after the mark"
    mark = json.loads((fresh.backups / layout.RESTORE / "home.done").read_text())
    record = archive.read_verified(str(fresh.backups))
    assert mark["sha256"] == record["sha256"]
    fresh.log.truncate(0)
    fresh.restore(name)
    assert ("home: already restored by an earlier run of this restore; skipped"
            in fresh.log.getvalue())
    assert tree(fresh.volume("home-data")) == tree(site.volume("home-data"))


def test_a_done_mark_of_another_archive_is_not_trusted(site, fresh):
    name = site.backup()
    site.copy_archive_to(fresh, name)
    assert fresh.bp("restore", "begin", env={"BP_RESTORE_FILE": name})[0] == 0
    (fresh.backups / layout.RESTORE / "home.done").write_text(
        '{"sha256": "' + "0" * 64 + '"}\n')
    code, out = fresh.bp("import", "home", wait_s=0.5)
    assert code == 3 and "home.done names another archive" in out, out
    assert list(fresh.volume("home-data").iterdir()) == []


def test_a_restore_killed_while_a_collection_was_loading_loads_it_again(site, fresh,
                                                                        monkeypatch):
    """Finding 2, phase two: "loading <collection> of <sha>" is recorded before the upload.
    Killed after Qdrant took the snapshot but before the done mark, the next run accepts
    that state for that one collection and uploads it again (Qdrant's snapshot recovery
    replaces the collection whole)."""
    name = site.backup()
    site.copy_archive_to(fresh, name)
    results = fresh.phase_one(name)
    assert all(code == 0 for code, _ in results.values()), results
    assert fresh.bp("restore")[0] == 0
    real = be.qdrant.write_atomic
    killed = []

    def dies_before_the_mark(directory, mark, data, *args, **kwargs):
        if mark == "qdrant@notes.done" and not killed:
            killed.append(mark)
            raise KeyboardInterrupt
        return real(directory, mark, data, *args, **kwargs)

    monkeypatch.setattr(be.qdrant, "write_atomic", dies_before_the_mark)
    with pytest.raises(KeyboardInterrupt):
        fresh.bp("import-store", "qdrant")
    assert fresh.qdrant.collections["notes"] == site.qdrant.collections["notes"]
    sha = archive.read_verified(str(fresh.backups))["sha256"]
    loading = fresh.backups / layout.RESTORE / "qdrant@notes.loading"
    assert loading.read_text() == f"loading notes of {sha}\n"
    code, out = fresh.bp("import-store", "qdrant")
    assert code == 0, out
    assert "loading notes again: a killed run of this restore was loading it" in out
    assert fresh.qdrant.collections == site.qdrant.collections
    # A loading mark that names another archive is refused, and nothing is loaded.
    (fresh.backups / layout.RESTORE / "qdrant.done").unlink()
    (fresh.backups / layout.RESTORE / "qdrant@notes.done").unlink()
    loading.write_text("loading notes of " + "0" * 64 + "\n")
    uploads = len([r for r in fresh.qdrant.requests if "upload" in r[1]])
    code, out = fresh.bp("import-store", "qdrant")
    assert code == 3 and "was being loaded by a restore of another archive" in out, out
    assert len([r for r in fresh.qdrant.requests if "upload" in r[1]]) == uploads


def test_what_the_owner_is_shown_is_printed_by_the_command_he_runs(site, fresh):
    """Review 1, finding 7: `docker compose run` shows the named service's output and not
    its dependencies'. So the leftovers a backup removed are said by `bp backup` (the
    backup service), not only by backup-begin, and the archive's SHA-256 by `bp restore`
    (the restore service), not only by restore-begin. A leftover's name is shown with its
    control characters escaped."""
    assert site.bp("backup", "begin")[0] == 0
    assert site.bp("export", "home")[0] == 0
    unfinished = site.backups / ".bp-1.4.0-20261117T000000Z.tar.zst.tmp.4242"
    unfinished.write_bytes(b"z")
    hostile = site.backups / ".x\x1b[2J.tmp.1"
    hostile.write_bytes(b"z")
    age(site.backups / layout.STAGING)
    assert site.bp("backup", "begin")[0] == 0
    for row in site.rows:
        if row.saved and row.kind != "pg-dump":
            assert site.bp("export", row.service)[0] == 0
    site.postgres_part()
    code, out = site.bp("backup")
    assert code == 0, out
    assert "bp backup: removed what an earlier, unfinished backup left: .staging\n" in out
    assert f"bp backup: removed what an earlier, unfinished backup left: {unfinished.name}\n" \
        in out
    assert "bp backup: removed what an earlier, unfinished backup left: .x\\x1b[2J.tmp.1\n" \
        in out
    assert "\x1b" not in out
    name = next(p.name for p in site.backups.iterdir() if p.name.endswith(".tar.zst"))
    site.copy_archive_to(fresh, name)
    results = fresh.phase_one(name)
    assert all(code == 0 for code, _ in results.values()), results
    code, out = fresh.bp("restore")
    assert code == 0, out
    sha = hashlib.sha256((fresh.backups / name).read_bytes()).hexdigest()
    assert f"bp restore: sha256 {sha}\n" in out
    # And the guide shows both where the owner reads them.
    guide = (be.REPO_ROOT / "docs" / "backup.md").read_text()
    restore_block = guide[guide.index("bp restore: bp-1.4.0-"):]
    assert restore_block.splitlines()[1].strip() == "bp restore: sha256 6f1c...e2a9"


# Every file of Task 8.2 whose strings reach the owner: the init image's bp and its library,
# and bp status in the home app.
HINT_SOURCES = sorted((be.BP_ROOT / "lib" / "bpbackup").glob("*.py")) + [
    be.BP_ROOT / "bin" / "bp", be.REPO_ROOT / "home" / "bphome" / "status.py",
    be.REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec" / "bp"]
ENV_FILE = " --env-file images.lock"


def compose_hints(path) -> list[tuple[int, str]]:
    """(line, problem) for each compose command in a string of ``path`` the owner could not
    type as it stands: compose without the env file (BP_INIT_IMAGE:? then stops it), or
    `run` and `logs` of a one-shot without the tools profile. A string built on
    layout.COMPOSE must not go on with run or logs: that is layout.TOOLS."""
    import ast
    problems = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            at = text.find("docker compose")
            while at >= 0:
                rest = text[at + len("docker compose"):]
                if not rest.startswith(ENV_FILE):
                    problems.append((node.lineno, "no --env-file: " + text[at:at + 60]))
                elif rest[len(ENV_FILE):].lstrip().startswith(("run ", "logs ")):
                    problems.append((node.lineno, "no --profile tools: " + text[at:at + 60]))
                at = text.find("docker compose", at + 1)
        if isinstance(node, ast.JoinedStr):
            for left, right in zip(node.values, node.values[1:]):
                name = getattr(left, "value", None)
                name = getattr(name, "id", None) or getattr(name, "attr", None)
                if isinstance(left, ast.FormattedValue) and name in ("COMPOSE", "ENV_FILE_HINT") \
                        and isinstance(right, ast.Constant) \
                        and str(right.value).lstrip().startswith(("run ", "logs ")):
                    problems.append((node.lineno, f"{name} then {right.value[:30]!r}"))
    return problems


@pytest.mark.parametrize("path", HINT_SOURCES, ids=[p.name for p in HINT_SOURCES])
def test_every_compose_command_the_code_prints_can_be_typed(path):
    """Review 1, finding 8: a hint the owner copies must work as it is."""
    assert compose_hints(path) == []


def test_the_three_hints_of_finding_8_are_commands(site, fresh, tmp_path):
    from bpbackup import doctor
    assert doctor.STATUS_LINE == f"{layout.COMPOSE} exec -T bphome /opt/bp/libexec/bp status"
    code, out = fresh.bp("restore", "begin")
    assert code == 2 and (f"BP_RESTORE_FILE=<archive> {layout.TOOLS} run --rm restore "
                          f"({layout.TOOLS} run --rm -T archive list shows the archives") \
        in out, out
    (fresh.volume("home-data") / "kept.txt").write_text("already here\n")
    name = site.backup()
    site.copy_archive_to(fresh, name)
    results = fresh.phase_one(name)
    assert f"({layout.TOOLS} logs restore-home)" in results["init"][1], results["init"]


def age(path, seconds: float = 3600) -> None:
    """Make everything at and below ``path`` look last written ``seconds`` ago: a run that
    was killed that long ago."""
    then = time.time() - seconds
    for folder, dirs, names in os.walk(path):
        for name in dirs + names:
            os.utime(os.path.join(folder, name), (then, then), follow_symlinks=False)
    os.utime(path, (then, then))


def test_a_second_backup_is_refused_while_a_run_is_fresh(site):
    """Review 1, finding 11: backup begin removes what an earlier run left, so a second
    backup started while one runs would mix the parts of two runs. It is refused while a
    one-shot of the open run holds the run's lock, or anything of the run was written in
    the last FRESH_S seconds; nothing of the open run is touched. A run that was killed is
    cleared once it is that old."""
    assert site.bp("backup", "begin")[0] == 0
    assert site.bp("export", "home")[0] == 0
    staging = site.backups / layout.STAGING
    before = tree(staging)
    code, out = site.bp("backup", "begin")
    assert code == 3, out
    assert (f"another backup is running: its parts were written 0 s ago. Wait for it to "
            f"end; a run that was killed is cleared by the next backup once nothing of it "
            f"was written for {archive.FRESH_S} s") in out, out
    assert tree(staging) == before
    # An exporter at work holds the run's lock, however long it has written nothing.
    age(staging)
    import fcntl
    with open(staging / "run", "rb") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_SH)
        code, out = site.bp("backup", "begin")
        assert code == 3 and "another backup is running: one of its one-shots is at work" \
            in out, out
    assert tree(staging) == before
    # Killed long ago and nobody at work: cleared, and said.
    code, out = site.bp("backup", "begin")
    assert code == 0, out
    assert "removed what an earlier, unfinished backup left: .staging" in out


def test_the_exporters_and_the_assembler_hold_the_run_s_lock(site, monkeypatch):
    import fcntl
    seen = []
    real = files.export

    def probing(*args, **kwargs):
        with open(site.backups / layout.STAGING / "run", "rb") as probe:
            try:
                fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("free")
            except BlockingIOError:
                seen.append("held")
        return real(*args, **kwargs)

    monkeypatch.setattr(be.cli.files, "export", probing)
    assert site.bp("backup", "begin")[0] == 0
    assert site.bp("export", "home")[0] == 0
    assert seen == ["held"]


def test_the_guide_says_to_restore_only_archives_you_made():
    """Review 1, finding 12: SECURITY.md says what a crafted archive can do; the owner's
    guide must say it too, where he reads how to restore."""
    guide = (be.REPO_ROOT / "docs" / "backup.md").read_text()
    restore_section = guide[guide.index("## Restore\n"):guide.index("### When restore refuses")]
    assert "**Restore only an archive you made yourself.**" in restore_section
    for why in ("shows that the archive is whole, not who made it",
                "runs SQL as the database superuser",
                "a program in the Postgres container",
                "Qdrant parses the snapshots"):
        assert why in restore_section, why


# --- the init image's own judge/ in bphome-data (Task 4.3 with Task 8.1/8.2) --------------
# restore-bphome runs the init image with bphome-data at init's mount point, so Docker copies
# the image's empty judge/ (images/init/Dockerfile) into the fresh volume before bp looks.

BPHOME_TABLE = be.TABLE + "bphome    files            bphome-data\n"


@pytest.fixture
def home_pair(tmp_path):
    """(site, fresh) with a bphome row; site's bphome-data holds the admin record and the
    judge's choice in judge/ 0750 (as the home app writes them)."""
    a = Site(tmp_path / "a", table_text=BPHOME_TABLE)
    a.seed()
    data = a.volume("bphome-data")
    (data / "admin.json").write_text('{"admin": "record"}\n')
    os.chmod(data / "admin.json", 0o600)
    (data / "judge").mkdir()
    (data / "judge" / "model.json").write_text('{"schema": "bp-judge/1"}\n')
    os.chmod(data / "judge" / "model.json", 0o640)
    os.chmod(data / "judge", 0o750)
    yield a, Site(tmp_path / "b", table_text=BPHOME_TABLE)
    if a.live is not None:
        a.live.close()


def premade_judge(volume, mode=0o750):
    (volume / "judge").mkdir()
    os.chmod(volume / "judge", mode)


def test_the_image_s_empty_judge_counts_as_fresh_and_the_archive_s_comes_back(home_pair):
    site, fresh = home_pair
    name = site.backup()
    site.copy_archive_to(fresh, name)
    premade_judge(fresh.volume("bphome-data"))
    fresh.restore(name)
    assert tree(fresh.volume("bphome-data")) == tree(site.volume("bphome-data"))
    assert mode(fresh.volume("bphome-data") / "judge") == 0o750
    assert (fresh.volume("bphome-data") / "judge" / "model.json").read_text() == \
        '{"schema": "bp-judge/1"}\n'


def test_an_archive_without_judge_leaves_none_and_judge_dir_makes_it_again(home_pair):
    """A backup from before judge/ existed: the image's empty one goes, the volume is the
    archive's (judge-dir makes judge/ at the next start, compose.yaml)."""
    site, fresh = home_pair
    for f in (site.volume("bphome-data") / "judge").iterdir():
        f.unlink()
    (site.volume("bphome-data") / "judge").rmdir()
    name = site.backup()
    site.copy_archive_to(fresh, name)
    premade_judge(fresh.volume("bphome-data"))
    fresh.restore(name)
    assert sorted(os.listdir(fresh.volume("bphome-data"))) == ["admin.json"]


@pytest.mark.parametrize("make", ["content", "link", "mode-0755", "mode-0700", "file",
                                  "other-volume"])
def test_anything_but_the_image_s_empty_judge_is_not_fresh(home_pair, tmp_path, make):
    site, fresh = home_pair
    name = site.backup()
    site.copy_archive_to(fresh, name)
    target = "home-data" if make == "other-volume" else "bphome-data"
    vol = fresh.volume(target)
    if make == "content":
        premade_judge(vol)
        (vol / "judge" / "model.json").write_text("{}\n")
    elif make == "link":
        (tmp_path / "elsewhere").mkdir()
        os.chmod(tmp_path / "elsewhere", 0o750)
        os.symlink(tmp_path / "elsewhere", vol / "judge")
    elif make.startswith("mode-"):
        premade_judge(vol, int(make[5:], 8))
    elif make == "file":
        (vol / "judge").write_text("")
        os.chmod(vol / "judge", 0o750)
    else:
        premade_judge(vol)
    before = tree(fresh.volumes)
    results = fresh.phase_one(name)
    service = "home" if make == "other-volume" else "bphome"
    code, out = results[service]
    assert code == 3, out
    assert f"the volume {target} is not fresh: it holds 1 entry (judge)" in out
    assert tree(fresh.volumes) == before, "a volume was written although one was not fresh"


def test_a_refused_restore_leaves_the_image_s_judge_in_place(home_pair):
    """The empty judge/ is removed only after the barrier: when another target is not
    fresh, bphome-data keeps it and nothing is changed."""
    site, fresh = home_pair
    name = site.backup()
    site.copy_archive_to(fresh, name)
    premade_judge(fresh.volume("bphome-data"))
    (fresh.volume("home-data") / "already-here").write_text("someone's data\n")
    before = tree(fresh.volumes)
    results = fresh.phase_one(name)
    assert results["home"][0] == 3
    assert results["bphome"][0] == 3 and "the restore was refused for home" in results["bphome"][1]
    assert tree(fresh.volumes) == before


def test_premade_is_the_init_image_s_judge_folder():
    """restore.PREMADE names exactly what images/init/Dockerfile makes at bphome-data's
    mount point, with its mode, and its owner is the volume's (volume-owners), which is
    restore-bphome's uid:gid (compose.yaml)."""
    dockerfile = (be.REPO_ROOT / "images" / "init" / "Dockerfile").read_text()
    made = re.findall(r"mkdir (/mnt/volumes/[^ ]+) && chown (\d+):(\d+) \S+ \\\n \&\& chmod (0\d+) ",
                      dockerfile)
    premade = {(vol, name, mode) for vol, names in restore.PREMADE.items()
               for name, mode in names.items()}
    # Every entry the image makes inside a volume a files row restores (state/firststart is
    # in the state volume, which no row restores).
    from bpbackup import table as bptable
    restored = {r.target for r in bptable.load(str(be.BP_ROOT / "etc" / "backup-table"))
                if r.saved and r.kind in ("files", "sqlite")}
    in_image = {(p.split("/")[3], "/".join(p.split("/")[4:]), int(m, 8))
                for p, _u, _g, m in made if p.count("/") > 3 and p.split("/")[3] in restored}
    assert premade == in_image == {("bphome-data", "judge", 0o750)}, (premade, made)
    # Every literal path below /mnt/volumes/<volume>/ or /secrets/ that a non-comment line
    # names is one of the parsed mkdir lines (so a mkdir -p, install -d or COPY to such a
    # path fails here), and the rootfs has no tree there. Not caught: an entry made through a
    # variable, a WORKDIR or a COPY to the mount point itself; the container round trip
    # (tests/container/test_backup.py) restores into fresh volumes and would fail on one.
    code = "\n".join(line for line in dockerfile.splitlines() if not line.lstrip().startswith("#"))
    named = set(re.findall(r"(/mnt/volumes/[A-Za-z0-9_.-]+/[^\s\\;&|]+|/secrets/[^\s\\;&|]+)",
                           code))
    assert named == {p for p, *_ in made}, (named, made)
    rootfs = be.REPO_ROOT / "images" / "init" / "rootfs"
    assert not (rootfs / "mnt").exists() and not (rootfs / "secrets").exists()
    owners = {r[0]: r[1:3] for r in (line.split() for line in (
        be.REPO_ROOT / "images/init/rootfs/opt/bp/etc/volume-owners").read_text().splitlines())
        if r and not r[0].startswith("#")}
    assert [(u, g) for p, u, g, _m in made if p.endswith("/bphome-data/judge")] == \
        [tuple(owners["bphome-data"])]


@pytest.mark.parametrize("who", ["uid", "gid"])
def test_a_judge_folder_of_another_owner_is_not_the_image_s(tmp_path, monkeypatch, who):
    """The image's judge/ is the volume owner's, which restore-bphome runs as; one of
    another uid or gid is not it (the unit tests cannot chown, so the process changes)."""
    vol = tmp_path / "bphome-data"
    vol.mkdir()
    premade_judge(vol)
    assert restore._premade(str(vol), "bphome-data", ["judge"]) == ["judge"]
    assert restore._premade(str(vol), "home-data", ["judge"]) == []
    real = os.geteuid() if who == "uid" else os.getegid()
    monkeypatch.setattr(os, "geteuid" if who == "uid" else "getegid", lambda: real + 1)
    assert restore._premade(str(vol), "bphome-data", ["judge"]) == []


# --- the backups folder's own sync (Code Hardener, 2026-11-23) ---------------------------

def failing_folder_sync(monkeypatch, errno_value: int = 5) -> list[int]:
    """os.fsync fails with ``errno_value`` for a folder and works for a file, until the
    returned list is given True as its first item; the folders it was asked to sync come
    after it."""
    real = os.fsync
    folders: list = [False]

    def fsync(fd: int) -> None:
        if not folders[0] and stat.S_ISDIR(os.fstat(fd).st_mode):
            folders.append(fd)
            raise OSError(errno_value, os.strerror(errno_value))
        real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    return folders


def test_a_backup_whose_folder_cannot_be_synced_is_not_reported_as_saved(site, monkeypatch):
    code, out = site.bp("backup", "begin")
    assert code == 0, out
    for row in site.rows:
        if row.saved and row.kind != "pg-dump":
            code, out = site.bp("export", row.service)
            assert code == 0, out
    site.postgres_part()
    folders = failing_folder_sync(monkeypatch)
    code, out = site.bp("backup")
    assert folders[1:], "the backups folder was never synced"
    assert code == layout.FAILED, out
    assert "was written to the backups volume, but the volume could not save it to disk" in out
    assert os.strerror(5) in out


def test_a_put_whose_folder_cannot_be_synced_is_not_reported_as_stored(fresh, monkeypatch):
    folders = failing_folder_sync(monkeypatch)
    code, out = fresh.bp("archive", "put", "x.tar.zst", stdin=io.BytesIO(b"some bytes"))
    assert folders[1:], "the backups folder was never synced"
    assert code == layout.FAILED, out
    assert "x.tar.zst was written to the backups volume, but the volume could not save it" in out
    # The control: with the folder's sync working, the same put succeeds. Only the fake's
    # own switch is turned, so every other patch of this test (conftest's) stays in place.
    folders[0] = True
    code, out = fresh.bp("archive", "put", "y.tar.zst", stdin=io.BytesIO(b"some bytes"))
    assert code == 0, out
