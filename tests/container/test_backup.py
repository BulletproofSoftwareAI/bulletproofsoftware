"""Task 8.2 on the running stack: bp backup, bp restore, bp status and bp doctor.

Every command is run as docs/backup.md tells the owner to run it (Stack.tool: ``docker
compose --profile tools run --rm -T <service>``; ``docker compose exec -T bphome
/opt/bp/libexec/bp status``).

The roundtrip: a stack with data in every saved target is backed up while it runs, the
archive is taken out of its backups volume and put into a second project's, which has no
other volume yet; the restore runs there, and the content of every restored target is
compared with the first stack's: hashes and row counts, not exit codes.
tests/unit/test_backup_archive.py runs the same code offline, with every refusal.

Not run in the lane that wrote them until the shared suite lock was free (the report of
Task 8.2 says which had run): they were written against the offline behaviour.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shlex
import subprocess
import time

import pytest

from compose_harness import EXPECTED_OUTSIDE_ABSENT, HarnessError, one_shot_services
from test_first_start import inspect
from test_home import LIGHT_NAMES, OLLAMA_LIGHT, page_lights, wait_all_healthy, wait_light

from bphome import lights as home_lights  # the harness put home/ on the path
from bphome.app import STALE_AFTER_S

pytestmark = pytest.mark.container

ARCHIVE = re.compile(r"bp-(\S+)-[0-9]{8}T[0-9]{6}Z\.tar\.zst")
BACKUP_GID = "7020"
# The saved file targets: volume -> the uid:gid that owns it (etc/volume-owners), which is
# the only one that can read all of it.
FILE_TARGETS = {"secrets": "7000:7000", "event-router-data": "7100:7100",
                "bphome-data": "7108:7108", "work": "7400:7300"}

# Runs with the volume at /mnt/volume: every entry as [kind, mode, uid, gid, size, sha256];
# for a symbolic link the last is its target (review 1, finding 9: saved as a link).
# SKIP are names at the volume's root that are compared another way (the live database).
TREE = r'''
import hashlib, json, os, stat, sys
root, skip, out = "/mnt/volume", set(SKIP), {}
for folder, dirs, names in os.walk(root):
    if folder == root:
        dirs[:] = [d for d in dirs if d not in skip]
        names = [n for n in names if n not in skip]
    for name in sorted(dirs) + sorted(names):
        path = os.path.join(folder, name)
        st = os.lstat(path)
        rel = os.path.relpath(path, root)
        if stat.S_ISREG(st.st_mode):
            with open(path, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            out[rel] = ["file", stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, st.st_size, digest]
        elif stat.S_ISDIR(st.st_mode):
            out[rel] = ["dir", stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, 0, ""]
        elif stat.S_ISLNK(st.st_mode):
            out[rel] = ["link", 0, st.st_uid, st.st_gid, 0, os.readlink(path)]
        else:
            out[rel] = ["other", stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, 0, ""]
st = os.lstat(root)
out["."] = ["dir", stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, 0, ""]
print(json.dumps(out, sort_keys=True))
'''
DLQ_FILES = ("dlq.sqlite", "dlq.sqlite-wal", "dlq.sqlite-shm", "dlq.sqlite-journal")

# Every table of the router's database as [row count, sha256 of its rows in rowid order].
# URI is the database to open: the live one in the router's container, or the restored
# file, read-only and unchanging, in a throwaway container.
SQLITE_ROWS = r'''
import hashlib, json, sqlite3
conn = sqlite3.connect(URI, uri=True, timeout=30)
out = {}
for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
    rows = conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
    out[name] = [len(rows), hashlib.sha256(repr(rows).encode()).hexdigest()]
out["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
out["journal_mode"] = conn.execute("PRAGMA journal_mode").fetchone()[0]
conn.close()
print(json.dumps(out, sort_keys=True))
'''

# Runs in the router's container as its own user while the router runs: a table of this
# test's own, written in two transactions so that the write-ahead log holds pages.
SEED_ROUTER = r'''
import os, sqlite3
conn = sqlite3.connect("/data/event-router/dlq.sqlite", timeout=30)
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("CREATE TABLE bp_roundtrip (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
conn.executemany("INSERT INTO bp_roundtrip (body) VALUES (?)",
                 [(f"row {i} " + os.urandom(64).hex(),) for i in range(700)])
conn.commit()
conn.executemany("INSERT INTO bp_roundtrip (body) VALUES (?)",
                 [(f"later row {i} " + os.urandom(64).hex(),) for i in range(300)])
conn.commit()
conn.close()
os.makedirs("/data/event-router/archives", exist_ok=True)
with open("/data/event-router/archives/bp-roundtrip.jsonl", "w") as f:
    f.write('{"roundtrip": true}\n' * 200)
'''

# A second writer of the router's database, kept open across the backup: it commits rows
# that stay in the write-ahead log (no checkpoint while it lives), says "ready" and the
# database's journal mode, and ends when its standard input closes.
HOLD_ROUTER = r'''
import sqlite3, sys
conn = sqlite3.connect("/data/event-router/dlq.sqlite", timeout=30)
conn.execute("PRAGMA wal_autocheckpoint=0")
conn.execute("CREATE TABLE bp_roundtrip_live (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
conn.executemany("INSERT INTO bp_roundtrip_live (body) VALUES (?)",
                 [(f"live row {i}",) for i in range(50)])
conn.commit()
print("ready " + conn.execute("PRAGMA journal_mode").fetchone()[0], flush=True)
sys.stdin.read()
conn.close()
'''

# Runs as /work's owner with the volume at /work; random bytes arrive on stdin.
SEED_WORK = r'''
import os, sys
data = sys.stdin.buffer.read()
os.makedirs("/work/roundtrip/src/deep/" + "d" * 150, mode=0o750)
for i, name in enumerate(("README.md", "src/main.py", "src/deep/" + "d" * 150 + "/leaf.bin")):
    with open("/work/roundtrip/" + name, "wb") as f:
        f.write(data[i * 1000:(i + 1) * 1000 + i * 50000])
os.chmod("/work/roundtrip/src/main.py", 0o750)
os.makedirs("/work/roundtrip/empty", mode=0o700)
open("/work/roundtrip/empty-file", "wb").close()
# Review 1, finding 9: links are saved as links, and never followed, whatever they name.
os.symlink("../README.md", "/work/roundtrip/src/readme-link")
os.symlink("/etc/passwd", "/work/roundtrip/absolute-link")
os.symlink("../../../../secrets", "/work/roundtrip/leaves-the-volume")
os.symlink("src", "/work/roundtrip/folder-link")
'''

# Runs in the terminal itself (the workspace service, bp, 7400:7400, umask 022 as its run
# script sets for ttyd): what bp and Claude Code write in /work has group 7400, not the root's
# 7300, as the volume's root has no setgid bit (review of the train 2 merge, finding 2).
SEED_AS_TERMINAL = r'''
import os
os.umask(0o022)
os.makedirs("/work/terminal/sub")
for name in ("notes.md", "sub/made-by-claude.py"):
    with open("/work/terminal/" + name, "w") as f:
        f.write("written by bp in the terminal\n")
'''
TERMINAL_ENTRIES = ("terminal", "terminal/sub", "terminal/notes.md", "terminal/sub/made-by-claude.py")

# Run in a throwaway firststart container (the internal network and its copy of Qdrant's
# key, read by the image's own client). MODE is "seed" or "read"; prints, per collection,
# [points, sha256 of every point with its payload and vector].
QDRANT = r'''
import hashlib, json, sys
sys.path.insert(0, "/opt/bp/lib")
from bpbackup import qdrant
client = qdrant.Client(qdrant.read_key())
def call(method, path, body=None):
    status, answer = client.json(method, path, body)
    if status != 200:
        raise SystemExit(f"{method} {path} answered {status}")
    return answer["result"]
if MODE == "seed":
    call("PUT", "/collections/bp_roundtrip", {"vectors": {"size": 4, "distance": "Euclid"}})
    points = [{"id": i, "vector": [i / 7, i / 11, i / 13, 1.0],
               "payload": {"n": i, "text": f"point {i}", "tags": ["a", "b"][: i % 3]}}
              for i in range(1, 301)]
    call("PUT", "/collections/bp_roundtrip/points?wait=true", {"points": points})
out = {}
for name in sorted(c["name"] for c in call("GET", "/collections")["collections"]):
    got = call("POST", f"/collections/{name}/points/scroll",
               {"limit": 10000, "with_payload": True, "with_vector": True})["points"]
    got.sort(key=lambda p: str(p["id"]))
    out[name] = [len(got), hashlib.sha256(json.dumps(got, sort_keys=True).encode()).hexdigest()]
print(json.dumps(out, sort_keys=True))
'''

# Runs in a throwaway postgres container (entrypoint /bin/sh) as `sh -c SCRIPT sh DB SQL`.
PSQL = ('PGPASSWORD="$(cat /secrets/postgres/superuser)" psql -h postgres -U postgres '
        '-d "$1" -v ON_ERROR_STOP=1 -XtAc "$2"')
PG_SEED = {
    "postgres": [
        "CREATE TABLE bp_roundtrip_notes (id serial PRIMARY KEY, body text NOT NULL)",
        "INSERT INTO bp_roundtrip_notes (body) SELECT 'note ' || g || ' ' || md5(random()::text) "
        "FROM generate_series(1, 500) g",
    ],
    "bp_roundtrip": [
        "CREATE EXTENSION vector",
        "CREATE TABLE items (id bigserial PRIMARY KEY, name text NOT NULL, embedding vector(3))",
        "INSERT INTO items (name, embedding) SELECT 'item ' || g, "
        "('[' || g || ',' || g * 2 || ',' || g * 3 || ']')::vector FROM generate_series(1, 1200) g",
        "CREATE INDEX items_name ON items (name)",
        "CREATE VIEW item_names AS SELECT name FROM items",
    ],
}
# One line per table of the database: name|rows|md5 of every row in key order.
PG_TABLES = ("SELECT c.relname FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace "
             "WHERE c.relkind = 'r' AND s.nspname = 'public' ORDER BY 1")


def psql(stack, database: str, sql: str) -> str:
    proc = stack.run("postgres", ["-c", PSQL, "sh", database, sql], entrypoint="/bin/sh")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip()


def postgres_content(stack) -> dict[str, dict[str, list]]:
    """{database: {table: [rows, md5 of every row]}} for every database that takes
    connections, with each sequence's next value and the views' names."""
    out: dict[str, dict[str, list]] = {}
    names = psql(stack, "postgres", "SELECT datname FROM pg_database WHERE datallowconn "
                                    "AND NOT datistemplate ORDER BY 1").split()
    for database in names:
        tables = {}
        for table in psql(stack, database, PG_TABLES).split():
            assert re.fullmatch(r"[a-z_][a-z0-9_]*", table), table
            tables[table] = psql(
                stack, database,
                f"SELECT count(*) || ' ' || coalesce(md5(string_agg(t::text, ',' ORDER BY t.id)), "
                f"'') FROM {table} t").split()
        tables["(views)"] = psql(stack, database, "SELECT viewname FROM pg_views WHERE "
                                                  "schemaname = 'public' ORDER BY 1").split()
        tables["(sequences)"] = psql(
            stack, database, "SELECT sequencename || '=' || coalesce(last_value, 0) FROM "
                             "pg_sequences WHERE schemaname = 'public' ORDER BY 1").split()
        tables["(extensions)"] = psql(stack, database,
                                      "SELECT extname FROM pg_extension ORDER BY 1").split()
        out[database] = tables
    return out


def qdrant_content(stack, mode: str = "read") -> dict[str, list]:
    proc = stack.run("firststart", ["-I", "-c", f"MODE = {mode!r}\n{QDRANT}"],
                     entrypoint="/usr/bin/python3")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def tree(stack, volume: str, skip: tuple[str, ...] = ()) -> dict[str, list]:
    return json.loads(stack.read_volume(volume, FILE_TARGETS[volume],
                                        f"SKIP = {list(skip)!r}\n{TREE}"))


def said(proc: subprocess.CompletedProcess) -> str:
    return (proc.stdout if isinstance(proc.stdout, str) else
            proc.stdout.decode("utf-8", "replace")) + \
        (proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode("utf-8", "replace"))


def backup(stack) -> str:
    """One `run --rm backup`; the name of the archive it wrote."""
    proc = stack.tool("backup")
    assert proc.returncode == 0, said(proc) + stack.ps_text()
    text = proc.stderr.decode()
    wrote = re.search(r"bp backup: wrote (\S+) \(([0-9]+) bytes\) to the backups volume", text)
    assert wrote and ARCHIVE.fullmatch(wrote.group(1)), text
    assert wrote.group(1).startswith(f"bp-{stack.env['BP_VERSION']}-"), wrote.group(1)
    # What the owner is told: what was saved, what was not and why, and what the archive is.
    assert ("bp backup: saved: init (secrets), postgres (postgres-data), qdrant (qdrant-data), "
            "event-router (event-router-data), bphome (bphome-data), workspace (work), "
            "metrics-engine (metrics-engine-data), runtime-security (runtime-security-data), "
            "authz-broker (authz-broker-data), compliance (compliance-data), memory (memory-data)"
            ) in text
    assert "bp backup: not saved: valkey (valkey-data): " in text
    assert "holds every secret of this install and is not encrypted" in text
    return wrote.group(1)


def long_running(stack) -> list[str]:
    config = stack.config()
    return sorted(set(config["services"]) - one_shot_services(config))


def test_backup_restore_into_fresh_volume_roundtrip(stack_factory):
    a = stack_factory()
    a.wait_healthy()
    wait_all_healthy(a)

    # Data in every saved target. /secrets is init's; bphome-data holds the admin record
    # setup wrote (and the sign-in's audit lines).
    for database, statements in PG_SEED.items():
        if database != "postgres":
            psql(a, "postgres", f"CREATE DATABASE {database}")
        for sql in statements:
            psql(a, database, sql)
    qdrant_content(a, "seed")
    seeded = a.exec("event-router", ["python3", "-I", "-c", SEED_ROUTER])
    assert seeded.returncode == 0, seeded.stderr
    a.seed_work(f"exec python3 -I -c {shlex.quote(SEED_WORK)}", os.urandom(200_000))
    as_bp = a.exec("workspace", ["python3", "-I", "-c", SEED_AS_TERMINAL])
    assert as_bp.returncode == 0, as_bp.stderr

    def measure_files(stack) -> dict[str, dict[str, list]]:
        return {"secrets": tree(stack, "secrets"), "bphome-data": tree(stack, "bphome-data"),
                "work": tree(stack, "work"),
                "event-router-data": tree(stack, "event-router-data", DLQ_FILES)}

    def router_rows() -> dict:
        proc = a.exec("event-router", ["python3", "-I", "-c",
                                       "URI = 'file:/data/event-router/dlq.sqlite'\n" + SQLITE_ROWS])
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    # A writer that stays connected to the router's database until the backup is done.
    holder = subprocess.Popen(
        [*a.base_cmd(), "exec", "-T", "event-router", "python3", "-I", "-c", HOLD_ROUTER],
        cwd=a.root, env=a.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    try:
        ready = holder.stdout.readline().split()
        assert ready[:1] == ["ready"], (ready, holder.stderr.read() if holder.poll() else "")
        journal_mode = ready[1]
        _roundtrip(a, stack_factory, measure_files, router_rows, journal_mode, holder)
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait(60)


def _roundtrip(a, stack_factory, measure_files, router_rows, journal_mode, holder) -> None:
    before = measure_files(a)
    rows_before = router_rows()
    pg_before = postgres_content(a)
    qdrant_before = qdrant_content(a)
    assert pg_before["bp_roundtrip"]["items"][0] == "1200", pg_before
    assert pg_before["postgres"]["bp_roundtrip_notes"][0] == "500", pg_before
    assert qdrant_before["bp_roundtrip"][0] == 300 and "bp_health" in qdrant_before
    assert rows_before["bp_roundtrip"][0] == 1000 and rows_before["bp_roundtrip_live"][0] == 50
    assert rows_before["journal_mode"] == journal_mode
    assert before["bphome-data"]["admin.json"][0] == "file"
    # The judge's directory (Marc's ruling, 2026-11-20): the init image or judge-dir makes it,
    # 7108:7108 0750, and the restore below must bring it back as it was.
    assert before["bphome-data"]["judge"] == ["dir", 0o750, 7108, 7108, 0, ""], before["bphome-data"]
    assert len(before["secrets"]) > 10 and len(before["work"]) >= 8
    # The terminal's own entries: bp's uid and bp's group, one folder and one file at least.
    assert {k: before["work"][k][2:4] for k in TERMINAL_ENTRIES} == {
        k: [7400, 7400] for k in TERMINAL_ENTRIES}, before["work"]
    assert {before["work"][k][0] for k in TERMINAL_ENTRIES} == {"dir", "file"}
    links = {k: v[5] for k, v in before["work"].items() if v[0] == "link"}
    assert links == {"roundtrip/src/readme-link": "../README.md",
                     "roundtrip/absolute-link": "/etc/passwd",
                     "roundtrip/leaves-the-volume": "../../../../secrets",
                     "roundtrip/folder-link": "src"}, links
    # The router's database is live: a second writer is connected, and when the database
    # is in WAL mode (it is unless the router itself holds it in another mode) its log
    # holds pages that are in no other file.
    if journal_mode == "wal":
        wal = a.exec("event-router", ["stat", "-c", "%s", "/data/event-router/dlq.sqlite-wal"])
        assert wal.returncode == 0 and int(wal.stdout) > 0, wal.stdout + wal.stderr
    # The source has no bits for others: the router made its database under its run
    # script's umask 027 (the dead-letter queue may hold event payloads). The restored copy
    # is held to the same rule below; a restore is faithful, so the two must agree.
    source = a.exec("event-router", ["stat", "-c", "%a", "/data/event-router/dlq.sqlite"])
    assert source.returncode == 0, source.stdout + source.stderr
    assert int(source.stdout.strip(), 8) & 0o007 == 0, source.stdout

    # The backup, with every service running.
    name = backup(a)
    assert holder.poll() is None, "the second writer ended during the backup"
    holder.stdin.close()
    assert holder.wait(60) == 0, holder.stderr.read()
    wait_all_healthy(a)  # nothing was stopped or disturbed
    after = measure_files(a)
    rows_after = router_rows()
    # A file a running service wrote between the two measurements cannot be compared
    # exactly; everything else must come back as it was. The seeded data is never such.
    stable = {target: {k: v for k, v in entries.items() if after[target].get(k) == v}
              for target, entries in before.items()}
    for target, keep in (("work", "roundtrip/src/main.py"), ("bphome-data", "admin.json"),
                         ("bphome-data", "judge"),
                         ("event-router-data", "archives/bp-roundtrip.jsonl")):
        assert keep in stable[target], (target, sorted(stable[target]))
    assert stable["secrets"] == before["secrets"] and stable["work"] == before["work"]
    assert rows_after["bp_roundtrip"] == rows_before["bp_roundtrip"]
    assert rows_after["bp_roundtrip_live"] == rows_before["bp_roundtrip_live"]

    # The archive in the volume: 0600, uid 7000, and nothing else left of the run.
    listing = json.loads(a.read_volume("backups", f"7000:{BACKUP_GID}", f"SKIP = []\n{TREE}"))
    assert listing["."][:4] == ["dir", 0o2770, 7000, int(BACKUP_GID)], listing["."]
    assert sorted(k for k in listing if k != ".") == [name], sorted(listing)
    kind, mode, uid, _gid, size, digest = listing[name]
    assert (kind, mode, uid) == ("file", 0o600, 7000), listing[name]

    # Out of the first install and into a second one that has nothing yet.
    got = a.tool("archive", "get", name)
    assert got.returncode == 0, got.stderr.decode()
    assert len(got.stdout) == size and hashlib.sha256(got.stdout).hexdigest() == digest
    # A second backup of the same install: compose runs the exited one-shots again, and
    # the first archive is left as it was.
    time.sleep(1)  # an archive's name is its second
    second = backup(a)
    assert second != name
    listed = a.tool("archive", "list")
    assert listed.returncode == 0, said(listed)
    assert f"{name}  {size} bytes  " in listed.stdout.decode(), listed.stdout.decode()
    assert sorted(m.group(0) for m in ARCHIVE.finditer(listed.stdout.decode())) \
        == sorted([name, second])
    again = a.tool("archive", "get", name)
    assert again.returncode == 0 and again.stdout == got.stdout

    b = stack_factory(start=False)
    put = b.tool("archive", "put", name, stdin=got.stdout)
    assert put.returncode == 0, said(put)
    assert f"sha256 {digest}" in put.stderr.decode(), put.stderr.decode()

    # Phase one: the files, before init and the stores have ever started.
    one = b.tool("restore", env={"BP_RESTORE_FILE": name})
    assert one.returncode == 0, said(one) + b.ps_text() + b.logs()[-6000:]
    text = one.stderr.decode()
    assert ("bp restore: restored: init (secrets), event-router (event-router-data), "
            "bphome (bphome-data), workspace (work), metrics-engine (metrics-engine-data), "
            "runtime-security (runtime-security-data), authz-broker (authz-broker-data), "
            "compliance (compliance-data), memory (memory-data)") in text, text
    assert "bp restore: fresh, and loaded next: postgres (postgres-data), qdrant (qdrant-data)" \
        in text
    # Printed by the restore service itself, which compose run shows (review 1, finding 7).
    assert f"bp restore: sha256 {digest}\n" in text, text
    assert "--profile tools run --rm restore-stores" in text
    running = [r.get("Service") for r in b.ps() if r.get("State") == "running"]
    assert running == [], f"phase one started {running}"

    # Phase two: compose starts pre-init, the stores and restore-store-steps (first start's
    # block for a restore; Task 8.1, review 2, finding 1); the dumps go in.
    two = b.tool("restore-stores")
    assert two.returncode == 0, said(two) + b.ps_text() + b.logs()[-6000:]
    assert f"bp restore: the restore of {name} is complete" in two.stderr.decode()
    assert "bp restore: loaded: postgres (postgres-data), qdrant (qdrant-data)" \
        in two.stderr.decode()

    # Every file target, before any service of the second install has written to it.
    restored = measure_files(b)
    for target, entries in stable.items():
        missing = sorted(set(entries) - set(restored[target]))
        assert not missing, f"{target}: not restored: {missing[:5]}"
        different = {k: (v, restored[target][k]) for k, v in entries.items()
                     if restored[target][k] != v}
        assert not different, f"{target}: restored differently: {different}"
        extra = sorted(set(restored[target]) - set(before[target]) - set(after[target]))
        assert not extra, f"{target}: the restore added {extra[:5]}"
    assert restored["secrets"] == before["secrets"]
    assert restored["work"] == before["work"]
    # Each gid came back: bp's 7400 for the terminal's entries (the owner's seed is 7300, as
    # before; restore-workspace carries 7400, and without it phase one refuses such a member).
    assert {k: restored["work"][k][3] for k in TERMINAL_ENTRIES} == {k: 7400 for k in TERMINAL_ENTRIES}
    # The router's database: one file, no log beside it, and the rows SQLite's backup read.
    router = tree(b, "event-router-data")
    assert sorted(k for k in router if k.startswith("dlq.sqlite")) == ["dlq.sqlite"], sorted(router)
    assert (router["dlq.sqlite"][0], router["dlq.sqlite"][2:4]) == ("file", [7100, 7100])
    assert router["dlq.sqlite"][1] & 0o007 == 0, router["dlq.sqlite"]
    rows = json.loads(b.read_volume(
        "event-router-data", FILE_TARGETS["event-router-data"],
        "URI = 'file:/mnt/volume/dlq.sqlite?immutable=1'\n" + SQLITE_ROWS))
    assert rows["integrity"] == "ok", rows
    assert rows["bp_roundtrip"] == rows_before["bp_roundtrip"], "the seeded rows differ"
    assert rows["bp_roundtrip_live"] == rows_before["bp_roundtrip_live"], \
        "the rows that were only in the write-ahead log differ"
    assert set(rows) == set(rows_before), (sorted(rows), sorted(rows_before))
    for table, value in rows_before.items():
        if rows_after[table] == value and table != "journal_mode":
            assert rows[table] == value, table
    # The backups volume holds the archive and nothing of the restore.
    left = json.loads(b.read_volume("backups", f"7000:{BACKUP_GID}", f"SKIP = []\n{TREE}"))
    assert sorted(k for k in left if k != ".") == [name], sorted(left)

    # The stores, through the stores.
    assert postgres_content(b) == pg_before
    assert qdrant_content(b) == qdrant_before

    # The whole stack starts on the restored volumes, and the first install's admin signs
    # in with the same password and authenticator key.
    b.up()
    b.admin, b._last_step = a.admin, a._last_step
    b.wait_healthy(setup=False)
    b.login()
    assert b.http("/")[0] == 200
    wait_all_healthy(b)
    assert postgres_content(b) == pg_before
    assert qdrant_content(b) == qdrant_before

    # A second restore into the same install is refused: its targets are not fresh.
    work_before = tree(b, "work")
    again = b.tool("restore", env={"BP_RESTORE_FILE": name})
    assert again.returncode != 0, said(again)
    refused = said(b.compose("--profile", "tools", "logs", "--no-color", "--no-log-prefix",
                             "restore-workspace", check=True, timeout_s=120))
    assert "the volume work is not fresh" in refused and "nothing was changed" in refused, refused
    assert tree(b, "work") == work_before
    assert postgres_content(b) == pg_before
    wait_all_healthy(b)


# --- bp status ---------------------------------------------------------------------------


STATUS = ["/opt/bp/libexec/bp", "status"]
STATUS_LINE = re.compile(r"([a-z0-9-]+): ([a-z]+) \((.*)\)")
# A relative time in a reason ("the collector started a round 2 s ago"). The two numbers
# are not one clock read twice. bp status runs a round of its own (status.py; plan: "The
# home app and `bp status` both run these checks"), and its bphome probe measures the app
# collector's latest round at that moment. The page shows the entry the app's last round
# stored, measured then. So the two may describe different rounds: train 3c saw "1 s ago"
# from bp status against the page's "9 s ago". The likely reason the page's number is a
# round old for a round that has just started (not confirmed against train 3c's logs): the
# stack-gateway shares one verdict run among the requests that arrive while it runs
# (shared_verdict), so the app's probe can join a run that Docker's health check began
# before the new round's start was set. Each side holds
# only the product's promise: an ok bphome line is given only while the collector started
# a round within STALE_AFTER_S (app.py). The bound is applied to every light, which
# assumes only bphome's reason carries an age; today it is the only one that does (the
# project band's "N s ago", up to 59, is not a light).
AGO = re.compile(r"\b([0-9]+) s ago\b")


def ago_matches(reason: str, page_reason: str) -> bool:
    """The two reasons are the same once every ``<digits> s ago`` reads ``N s ago``, and
    every one of those numbers, on either side, is an age from 0 to STALE_AFTER_S."""
    ages = [int(n) for n in AGO.findall(reason) + AGO.findall(page_reason)]
    return (AGO.sub("N s ago", reason) == AGO.sub("N s ago", page_reason)
            and all(0 <= age <= STALE_AFTER_S for age in ages))


def status_and_page(stack, attempts: int = 10) -> tuple[int, list[tuple[str, str, str]],
                                                     list[tuple[str, str, str]]]:
    """bp status, taken between two readings of the home page that agree with each other
    (a light may change while the three are taken; then they are taken again). Returns
    (exit code, bp status's lines, the page's lights), each as (name, state, reason) in
    its own order."""
    for _ in range(attempts):
        _, first = page_lights(stack)
        proc = stack.exec("bphome", STATUS)
        _, second = page_lights(stack)

        def shown(lights):
            return [(name, light["state"], html.unescape(light["reason"]))
                    for name, light in lights.items()]

        if shown(first) != shown(second):
            time.sleep(2)
            continue
        assert proc.stderr == "", proc.stderr
        lines = proc.stdout.splitlines()
        parsed = [STATUS_LINE.fullmatch(line) for line in lines]
        assert all(parsed), lines
        return proc.returncode, [m.groups() for m in parsed], shown(first)
    raise HarnessError("the home page's lights did not hold still for one bp status")


def test_status_matches_home_lights(stack):
    """bp status prints the System page's lights: the same names, in the table's order, each
    with the page's state and the page's reason (its "N s ago" ages aside, AGO), read when
    the page reads the same before and after. It follows the page through a change: a store
    that is stopped turns its light red on the page and in bp status alike, with the same
    reason (ages aside), and the exit code says whether every light is green or not
    installed."""
    stack.wait_healthy()
    wait_all_healthy(stack)

    def check(expect_red: set[str]) -> None:
        code, lines, page = status_and_page(stack)
        # bp status prints the table's lights, in the table's order.
        assert [name for name, _s, _r in lines] == [spec.name for spec in home_lights.LIGHTS]
        # The page puts what needs a look first, then the healthy, then what is not installed,
        # each group in the table's order.
        lines = sorted(lines, key=lambda light: {"green": 1, "absent": 2}.get(light[1], 0))
        # F2 (2026-11-30, "Own stack, auto-joined"): Code hardener's light, grey "Not installed";
        # AgentXDR's too (C5.3): neither runs beside a test stack.
        assert sorted(name for name, _s, _r in page) == sorted([*LIGHT_NAMES, OLLAMA_LIGHT,
                                                                *EXPECTED_OUTSIDE_ABSENT])
        assert [name for name, _s, _r in lines] == [name for name, _s, _r in page]
        for (name, state, reason), (_n, page_state, page_reason) in zip(lines, page):
            assert state == page_state, (name, state, page_state)
            # The page's reason line begins with the light's name; bp status prints the
            # name once, before the colour. A relative time is bounded, not paired (AGO).
            assert ago_matches(f"{name}: {reason}", page_reason), (name, reason, page_reason)
        assert {name for name, state, _r in lines if state == "red"} == expect_red, lines
        # A tool that is not installed (grey) does not fail bp status (bphome status.py).
        assert code == (0 if all(state in ("green", "absent") for _n, state, _r in lines) else 1)

    check(set())
    # These stacks have no stored Ollama address: that light is amber, so the exit code is 1.
    code, lines, _page = status_and_page(stack)
    assert dict((n, s) for n, s, _r in lines)[OLLAMA_LIGHT] == "amber" and code == 1

    stack.compose("stop", "valkey", check=True, timeout_s=120)
    try:
        wait_light(stack, "valkey", "Down", timeout_s=90)
        # agent-economics' own check asks Valkey (test_home.USES_STORE).
        wait_light(stack, "agent-economics", "Down", timeout_s=90)
        check({"valkey", "agent-economics"})
    finally:
        stack.compose("start", "valkey", check=True, timeout_s=120)
    wait_all_healthy(stack, timeout_s=180)
    check(set())

    # Anything else is the usage, and nothing is printed to standard output.
    for args in ([], ["backup"], ["status", "extra"]):
        proc = stack.exec("bphome", ["/opt/bp/libexec/bp", *args])
        assert proc.returncode == 2 and proc.stdout == "" and "usage: bp status" in proc.stderr


# --- who can reach the archives; bp doctor ------------------------------------------------


def test_archives_are_out_of_reach_of_every_service_and_doctor_reports(stack):
    """After a backup: the archive is 0600 and uid 7000's; no long-running service mounts the
    backups volume or carries the tools' group, and none could read the volume or the
    archive with the user and groups it runs as if it were mounted. The two one-shots of
    every start, init and firststart, run as 7000 themselves, so they are kept away by not
    mounting the volume at all (review finding 3): their containers have no such mount and
    neither carries the tools' group. Then bp doctor, with every volume named."""
    stack.wait_healthy()
    name = backup(stack)
    config = stack.config()
    services = long_running(stack)
    assert len(services) >= 8, services
    for service in services:
        mounts = json.loads(inspect(stack, service, "{{json .Mounts}}"))
        assert not [m for m in mounts if "backups" in str(m.get("Name", ""))
                    or str(m.get("Destination", "")).startswith("/backups")], (service, mounts)
        groups = stack.exec(service, ["id", "-G"])
        assert groups.returncode == 0, (service, groups.stderr)
        assert BACKUP_GID not in groups.stdout.split(), (service, groups.stdout)
        # With the volume in front of it, as the user and groups the service runs as:
        # neither the folder nor the archive can be read.
        user = config["services"][service]["user"]
        extra = []
        for group in config["services"][service].get("group_add") or []:
            extra += ["--group-add", str(group)]
        probe = subprocess.run(
            ["docker", "run", "--rm", "--pull", "never", "--name",
             f"{stack.project}-read-{service}", "--network", "none", "--read-only",
             "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", user,
             *extra, "--mount",
             f"type=volume,source={stack.project}_backups,target=/mnt/volume,readonly",
             "--entrypoint", "/bin/sh", stack.env["BP_INIT_IMAGE"], "-c",
             f"ls /mnt/volume; cat /mnt/volume/{name} | wc -c"],
            capture_output=True, text=True, timeout=120)
        assert probe.stdout.split() == ["0"], (service, probe.stdout)
        assert probe.stderr.count("Permission denied") == 2, (service, probe.stderr)
    for service in ("init", "pre-init", "firststart"):
        assert service in config["services"], service
        mounts = json.loads(inspect(stack, service, "{{json .Mounts}}"))
        assert mounts, (service, "no mount at all: not the container that ran")
        assert not [m for m in mounts if "backups" in str(m.get("Name", ""))
                    or "backups" in str(m.get("Destination", ""))], (service, mounts)
        added = [str(g) for g in config["services"][service].get("group_add") or []]
        assert BACKUP_GID not in added, (service, added)
        assert BACKUP_GID not in config["services"][service]["user"].split(":"), service
    # The tools' own containers are gone or exited; none is left running.
    assert not [r for r in stack.ps() if r.get("Service") in stack.tool_services()
                and r.get("State") == "running"]

    doctor = stack.tool("doctor")
    out = doctor.stdout.decode()
    assert doctor.returncode in (0, 1), said(doctor)
    assert out.startswith(f"bp doctor (version {stack.env['BP_VERSION']})\n"), out
    volumes = out.split("Volumes", 1)[1].split("Memory:", 1)[0]
    assert "  volume-check: /secrets is a named volume\n" in volumes, volumes
    assert "  volume-check: /backups is a named volume\n" in volumes, volumes
    for volume in ("postgres-data", "qdrant-data", "valkey-data", "event-router-data",
                   "work", "state", "bphome-data"):
        assert f"  volume-check: /mnt/volumes/{volume} is a named volume\n" in volumes, volumes
    assert "WARNING" not in volumes and "not checked" not in volumes, volumes
    assert re.search(r"Docker offers [0-9.]+ GiB of memory; the design needs 8 GB", out), out
    assert re.search(r"this container's memory limit: (none set|[0-9]+)\n", out), out
    assert re.search(r"this container's pids limit: (none set|[0-9]+)\n", out), out
    assert "docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status" \
        in out
    assert (doctor.returncode == 1) == ("WARNING" in out), out
    # Doctor can read none of the volumes it mounts.
    reads = subprocess.run(
        ["docker", "run", "--rm", "--pull", "never", "--name", f"{stack.project}-read-doctor",
         "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt",
         "no-new-privileges:true", "--user", config_user(stack, "doctor"), "--mount",
         f"type=volume,source={stack.project}_backups,target=/mnt/volume,readonly",
         "--entrypoint", "/bin/sh", stack.env["BP_INIT_IMAGE"], "-c", "ls /mnt/volume"],
        capture_output=True, text=True, timeout=120)
    assert reads.returncode != 0 and "Permission denied" in reads.stderr, reads.stderr


def config_user(stack, service: str) -> str:
    return stack.config("tools")["services"][service]["user"]
