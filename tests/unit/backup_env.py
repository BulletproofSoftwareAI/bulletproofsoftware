"""Offline stand-ins for the bp backup tests (plan Task 8.2): folders for the volumes, a
table, a version file, a Qdrant that lives in memory, and what the Postgres one-shot writes.

Nothing here runs Docker. ``Site`` is one install: its "volumes" are folders under a
temporary root, and bp's own code (images/init/rootfs/opt/bp/lib/bpbackup) runs in this
process through ``cli.main`` with a ``Context`` that names those folders. The restore
one-shots wait for one another, so ``Site.restore`` runs them in threads, as compose runs
them side by side.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets as random
import sqlite3
import stat
import sys
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BP_ROOT = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp"
# The image's own files are imported from where they are; no bytecode is left beside them
# (the image's rootfs is copied into the image as it is).
sys.dont_write_bytecode = True
if str(BP_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(BP_ROOT / "lib"))

from bpbackup import archive, cli, layout, qdrant, table  # noqa: E402

VERSION = "1.4.0"
NOW = 1_795_000_000.0  # every test's clock
TABLE = """\
# a test table with every kind
init      files            secrets
postgres  pg-dump          postgres-data
qdrant    qdrant-snapshot  qdrant-data
events    sqlite           events-data
home      files            home-data
cache     none             cache-data   it is a cache and is built again
gateway   none             -            keeps nothing on disk
"""


def stand_in(label: str) -> str:
    """A value that stands in for a credential in one test run: random, base64url, and
    marked, so a test can assert that it reaches no argv, environment or output."""
    return f"stand-in-{label}-{random.token_urlsafe(24)}"


# The fake Qdrant's key for this run.
QDRANT_KEY = stand_in("qdrant")


def tree(root: str | os.PathLike) -> dict[str, tuple]:
    """Every entry below ``root``: relative path -> ("dir", mode) or ("file", mode,
    sha256). What two volumes must have in common to hold the same data."""
    out: dict[str, tuple] = {}
    root = str(root)
    for base, dirs, names in os.walk(root):
        for name in sorted(dirs + names):
            path = os.path.join(base, name)
            rel = os.path.relpath(path, root)
            info = os.lstat(path)
            if stat.S_ISDIR(info.st_mode):
                out[rel] = ("dir", stat.S_IMODE(info.st_mode))
            elif stat.S_ISREG(info.st_mode):
                with open(path, "rb") as f:
                    out[rel] = ("file", stat.S_IMODE(info.st_mode),
                                hashlib.sha256(f.read()).hexdigest())
            else:
                out[rel] = ("other", stat.S_IFMT(info.st_mode))
    return out


class _Response:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = io.BytesIO(body)
        self._length = len(body)

    def read(self, n: int = -1) -> bytes:
        return self._body.read(n)

    def getheader(self, name: str, default=None):
        return str(self._length) if name.lower() == "content-length" else default


class _Connection:
    def __init__(self, server: "FakeQdrant"):
        self.server = server
        self.answer: _Response | None = None

    def request(self, method, path, body=None, headers=None):
        if body is not None and not isinstance(body, (bytes, bytearray)):
            body = b"".join(body)
        self.server.requests.append((method, path, dict(headers or {})))
        self.answer = self.server.handle(method, path, body or b"", dict(headers or {}))

    def getresponse(self):
        return self.answer

    def close(self):
        pass


class FakeQdrant:
    """The part of Qdrant's API bp uses, over collections held in memory. A collection is
    a list of points; its snapshot is those points as JSON behind a fixed header."""

    MAGIC = b"FAKE-QDRANT-SNAPSHOT\n"

    def __init__(self, collections: dict[str, list] | None = None, key: str | None = None):
        self.key = key or QDRANT_KEY
        self.collections = {name: list(points) for name, points in (collections or {}).items()}
        self.snapshots: dict[str, dict[str, bytes]] = {}
        self.requests: list[tuple[str, str, dict]] = []
        self.peak_snapshots = 0
        self.counter = 0

    def connect(self, timeout: float) -> _Connection:
        return _Connection(self)

    def client(self) -> qdrant.Client:
        return qdrant.Client(self.key, self.connect)

    def _json(self, status: int, result) -> _Response:
        return _Response(status, json.dumps({"result": result, "status": "ok"}).encode())

    def handle(self, method: str, path: str, body: bytes, headers: dict) -> _Response:
        if headers.get("api-key") != self.key:
            return _Response(401, b'{"status":{"error":"unauthorized"}}')
        path, _, _query = path.partition("?")
        if method == "GET" and path == "/collections":
            return self._json(200, {"collections": [{"name": n} for n in self.collections]})
        m = re.fullmatch(r"/collections/([^/]+)(/.*)?", path)
        if not m:
            return _Response(404, b"{}")
        name, rest = m.group(1), m.group(2) or ""
        if rest == "/snapshots/upload" and method == "POST":
            boundary = headers["Content-Type"].split("boundary=")[1].encode()
            data = body.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--" + boundary + b"--", 1)[0]
            if not data.startswith(self.MAGIC) or int(headers["Content-Length"]) != len(body):
                return _Response(500, b'{"status":{"error":"not a snapshot"}}')
            self.collections[name] = json.loads(data[len(self.MAGIC):])
            return self._json(200, True)
        if name not in self.collections:
            return _Response(404, b'{"status":{"error":"Not found"}}')
        if rest == "" and method == "GET":
            return self._json(200, {"status": "green"})
        if rest == "/points/count" and method == "POST":
            return self._json(200, {"count": len(self.collections[name])})
        held = self.snapshots.setdefault(name, {})
        if rest == "/snapshots" and method == "GET":
            return self._json(200, [{"name": n} for n in held])
        if rest == "/snapshots" and method == "POST":
            self.counter += 1
            snap = f"{name}-{self.counter}.snapshot"
            held[snap] = self.MAGIC + json.dumps(self.collections[name]).encode()
            self.peak_snapshots = max(self.peak_snapshots,
                                      sum(len(v) for v in self.snapshots.values()))
            return self._json(200, {"name": snap})
        m = re.fullmatch(r"/snapshots/([^/]+)", rest)
        if m and method == "GET" and m.group(1) in held:
            return _Response(200, held[m.group(1)])
        if m and method == "DELETE":
            return self._json(200, held.pop(m.group(1), None) is not None)
        return _Response(404, b"{}")


class Site:
    """One install, offline: a backups volume, a folder per volume, a table and a version."""

    def __init__(self, root: Path, version: str = VERSION, table_text: str = TABLE,
                 qdrant_server: FakeQdrant | None = None):
        self.root = Path(root)
        self.backups = self.root / "backups"
        self.volumes = self.root / "volumes"
        self.table_path = self.root / "backup-table"
        self.version_path = self.root / "version"
        # The state volume (Task 8.1): bp reads it before an upgrade and for a restore of
        # older data; never the host's /state.
        self.state = self.root / "state"
        self.backups.mkdir(parents=True)
        self.state.mkdir()
        os.chmod(self.backups, 0o2770)
        self.volumes.mkdir()
        self.table_path.write_text(table_text)
        self.version_path.write_text(version + "\n")
        self.rows = table.parse(table_text)
        for row in self.rows:
            if row.target != table.NO_TARGET:
                (self.volumes / row.target).mkdir()
        self.qdrant = qdrant_server or FakeQdrant()
        self.log = io.StringIO()
        self.lock = threading.Lock()
        self.live: sqlite3.Connection | None = None
        self.values: list[str] = []
        self.loaded_dumps: dict[str, bytes] = {}

    def volume(self, target: str) -> Path:
        return self.volumes / target

    def ctx(self, env: dict | None = None, stdin=None, binary_out=None,
            wait_s: float = 20.0) -> cli.Context:
        return cli.Context(
            backups=str(self.backups), table=str(self.table_path),
            version_file=str(self.version_path), state=str(self.state),
            volume=lambda t: str(self.volumes / t),
            env=dict(env or {}), stdout=self.log, stderr=self.log, stdin=stdin,
            binary_out=binary_out, clock=lambda: NOW, qdrant_client=self.qdrant.client,
            wait_s=wait_s)

    def bp(self, *args: str, **kw) -> tuple[int, str]:
        """Run ``bp <args>``; (exit code, what it printed)."""
        out = io.StringIO()
        ctx = self.ctx(**kw)
        ctx.stdout = ctx.stderr = out
        code = cli.main(["bp", *args], ctx)
        with self.lock:
            self.log.write(out.getvalue())
        return code, out.getvalue()

    # what the stack holds

    def seed(self) -> None:
        """Data in every saved volume: secrets with their modes, a live SQLite database
        in WAL mode with a log that is not checkpointed, plain files, nested folders."""
        secrets = self.volume("secrets")
        for service, names in {"postgres": ["superuser", "bp-health"], "qdrant": ["api-key"],
                               "bphome": ["session-key"]}.items():
            (secrets / service).mkdir()
            for name in names:
                f = secrets / service / name
                value = stand_in(f"{service}-{name}")
                self.values.append(value)
                f.write_text(value)
                os.chmod(f, 0o440)
            os.chmod(secrets / service, 0o750)
        events = self.volume("events-data")
        self.live = sqlite3.connect(events / "dlq.sqlite")
        self.live.execute("PRAGMA journal_mode=WAL")
        self.live.execute("PRAGMA wal_autocheckpoint=0")
        self.live.execute("CREATE TABLE dlq (id INTEGER PRIMARY KEY, body TEXT)")
        self.live.executemany("INSERT INTO dlq (body) VALUES (?)",
                              [(f"event {i} " + "p" * 200,) for i in range(400)])
        self.live.commit()
        (events / "archives").mkdir()
        (events / "archives" / "2026-11.jsonl").write_text('{"n": 1}\n' * 50)
        home = self.volume("home-data")
        (home / "admin.json").write_text('{"schema": "bp-admin/1"}\n')
        os.chmod(home / "admin.json", 0o600)
        (home / "audit.log").write_text("line\n" * 1000)
        deep = home / "a" / ("b" * 120) / "c"
        deep.mkdir(parents=True)
        (deep / "long-path.txt").write_text("deep\n")
        (home / "empty-folder").mkdir()
        (home / "empty-file").write_bytes(b"")
        os.chmod(home / "a", 0o750)
        self.qdrant.collections = {"bp_health": [], "notes": [{"id": 1, "v": [0.1, 0.2]},
                                                              {"id": 2, "v": [0.3, 0.4]}]}

    def rows_of_events(self, volume: Path | None = None) -> tuple[int, str]:
        """(row count, a hash of every row) of the events database, read as a fresh client."""
        conn = sqlite3.connect(volume / "dlq.sqlite" if volume is not None
                               else self.volume("events-data") / "dlq.sqlite")
        try:
            rows = conn.execute("SELECT id, body FROM dlq ORDER BY id").fetchall()
        finally:
            conn.close()
        return len(rows), hashlib.sha256(repr(rows).encode()).hexdigest()

    # the Postgres one-shot's side, as compose.yaml's backup-postgres writes it

    def postgres_part(self, databases: dict[str, bytes] | None = None) -> None:
        databases = databases if databases is not None else {
            "postgres": b"PGDMP-postgres" + b"\0" * 100, "app": b"PGDMP-app" + b"\1" * 300}
        part = self.backups / layout.STAGING / "postgres"
        part.mkdir()
        os.chmod(part, 0o2770)
        for name, dump in databases.items():
            (part / f"{name}.dump").write_bytes(dump)
        (part / "databases").write_text("".join(f"{n}\n" for n in sorted(databases)))
        (part / "complete").write_bytes(b"")

    # whole runs

    def backup(self, env: dict | None = None) -> str:
        """A whole backup, as `docker compose run backup` chains it; the archive's name."""
        code, out = self.bp("backup", "begin", env=env)
        assert code == 0, out
        for row in self.rows:
            if row.saved and row.kind != "pg-dump":
                code, out = self.bp("export", row.service)
                assert code == 0, out
        self.postgres_part()
        code, out = self.bp("backup")
        assert code == 0, out
        return re.search(r"wrote (\S+\.tar\.zst) ", out).group(1)

    def copy_archive_to(self, other: "Site", name: str) -> None:
        """Out of this install's backups volume and into ``other``'s: bp archive get | put."""
        data = io.BytesIO()
        code, out = self.bp("archive", "get", name, binary_out=data)
        assert code == 0, out
        code, out = other.bp("archive", "put", name, stdin=io.BytesIO(data.getvalue()))
        assert code == 0, out

    def phase_one(self, name: str, wait_s: float = 20.0) -> dict[str, tuple[int, str]]:
        """restore-begin, then every restore-<service> side by side, as compose starts
        them; {service: (exit code, output)}, "begin" included."""
        results: dict[str, tuple[int, str]] = {}
        results["begin"] = self.bp("restore", "begin", env={"BP_RESTORE_FILE": name})
        if results["begin"][0] != 0:
            return results
        saved = [r.service for r in self.rows if r.saved]

        died: list[BaseException] = []

        def run(service: str) -> None:
            try:
                results[service] = self.bp("import", service, wait_s=wait_s)
            except BaseException as exc:  # a one-shot that is killed: raised again below
                died.append(exc)

        threads = [threading.Thread(target=run, args=(s,)) for s in saved]
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
        if died:
            raise died[0]
        return results

    def restore(self, name: str) -> None:
        """A whole restore: phase one, then the stores, then the end of each phase."""
        results = self.phase_one(name)
        assert all(code == 0 for code, _ in results.values()), results
        code, out = self.bp("restore")
        assert code == 0, out
        self.postgres_load()
        code, out = self.bp("import-store", "qdrant")
        assert code == 0, out
        code, out = self.bp("restore", "stores")
        assert code == 0, out

    def postgres_load(self) -> dict[str, bytes]:
        """What restore-stores-postgres does with its part, without a Postgres: reads each
        dump the list names and marks it; returns {database: dump}."""
        restore = self.backups / layout.RESTORE
        assert (restore / "files.done").is_file() and (restore / "postgres.fresh").is_file()
        loaded = {}
        for name in (restore / "postgres" / "databases").read_text().split():
            loaded[name] = (restore / "postgres" / f"{name}.dump").read_bytes()
            (restore / f"postgres@{name}.done").write_bytes(b"")
        (restore / "postgres.done").write_bytes(b"")
        self.loaded_dumps = loaded
        return loaded


def read_archive(path: Path) -> tuple[dict, list[tuple[str, int, bytes]]]:
    """An archive as the standard library reads it (not bp's own reader): the manifest
    and [(member name, mode, bytes)] in the archive's order."""
    import compression.zstd as zstd
    import tarfile

    members = []
    with zstd.open(path, "rb") as packed, tarfile.open(fileobj=packed, mode="r|") as tar:
        for member in tar:
            assert member.isreg(), member.name
            members.append((member.name, member.mode, tar.extractfile(member).read()))
    return json.loads(members[0][2]), members


__all__ = ["BP_ROOT", "FakeQdrant", "NOW", "QDRANT_KEY", "REPO_ROOT", "Site", "TABLE",
           "VERSION", "archive", "cli", "layout", "qdrant", "read_archive", "stand_in",
           "table", "tree"]
