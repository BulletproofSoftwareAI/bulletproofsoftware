"""First-start step 30-memory-postgres (Task 2.2, M5): the superuser's part of memory's Postgres.

memory v1.1.22's docs/ADMINISTRATOR.md, "Superuser prerequisite": before the first
`bulletproof-memory-init postgres` run (memory-setup, M6), a superuser creates role memory
(LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE), database memory owned by it, and in that database
the four extensions db/init/000_init.sql names. The store step does exactly that, on Task 2.1's
review fixes: a constant endpoint (postgres:5432), both passwords only through `secret
firststart <name>`, no password text for any statement logger (the role statement carries a
SCRAM-SHA-256 verifier, after every logger the session can turn off is off and read back), and
a --check that fails on any drift of the role, its memberships, the database's owner, PUBLIC's
access or the extensions. The helper is loaded in-process and pg8000's Connection is replaced
by a recording fake (the real server is the container tests' job).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_init_scripts import (  # noqa: E402
    LOGGING_OFF, LOGGING_SHOW, PLACEHOLDERS, REPO_ROOT, ROOTFS, SECRET, VERIFIER, scram_login)

HELPER = ROOTFS / "lib" / "memory-postgres"
STEP = ROOTFS / "lib" / "firststart-stores" / "30-memory-postgres.sh"
CHECK = ROOTFS / "lib" / "firststart-stores" / "30-memory-postgres.check"
PG_ROLE = ROOTFS / "lib" / "pg-health-role"
SUPERUSER = "EXAMPLEsuperuser" + "s" * 27
PASSWORD = "EXAMPLEmemory-pw" + "m" * 27
# The role's attributes, written out here independently of the helper: ADMINISTRATOR.md's
# LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE, and every other attribute pg_roles holds set
# explicitly so that --check can compare each column.
CLAUSE = ("LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS "
          "CONNECTION LIMIT -1")
CLAUSE_ROW = [True, False, False, False, False, False, False, -1]
EXTENSIONS = ["pg_trgm", "vector", "pgcrypto", "btree_gin"]
ROLE_LOOKUP = "SELECT 1 FROM pg_roles WHERE rolname = 'memory'"
DB_LOOKUP = "SELECT 1 FROM pg_database WHERE datname = 'memory'"


def load():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("memory_postgres_under_test", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FakeConnection:
    """pg8000.native.Connection's stand-in: records every connection and statement. Class
    attributes are the server's state; ``fail`` maps a statement prefix to the exception it
    raises; SET is remembered and SHOW answers it unless the name is in ``ignored``."""
    instances: list["FakeConnection"] = []
    role = False
    database = False
    fail: dict[str, Exception] = {}
    connect_error: Exception | None = None
    ignored: set[str] = set()
    role_row: list | None = None
    memberships: list[list[str]] = []
    owner = "memory"
    public_acl = False
    extensions: list[str] = []

    def __init__(self, **kwargs):
        if FakeConnection.connect_error is not None:
            raise FakeConnection.connect_error
        self.kwargs = kwargs
        self.statements: list[str] = []
        self.settings: dict[str, str] = {}
        self.closed = False
        FakeConnection.instances.append(self)

    def run(self, sql, **params):
        assert not params, "a statement took bound parameters"
        self.statements.append(sql)
        for prefix, exc in FakeConnection.fail.items():
            if sql.startswith(prefix):
                raise exc
        m = re.fullmatch(r"SET ([a-z_.]+) = '([^']*)'", sql)
        if m:
            if m.group(1) not in FakeConnection.ignored:
                self.settings[m.group(1)] = m.group(2)
            return None
        m = re.fullmatch(r"SHOW ([a-z_.]+)", sql)
        if m:
            return [[self.settings.get(m.group(1), "on-at-the-server")]]
        if sql.startswith("SELECT name FROM pg_settings"):
            return []
        if sql == ROLE_LOOKUP:
            return [[1]] if FakeConnection.role else []
        if sql == DB_LOOKUP:
            return [[1]] if FakeConnection.database else []
        if sql.startswith("SELECT rolcanlogin"):
            row = FakeConnection.role_row
            return [list(row)] if row is not None else []
        if sql.startswith("SELECT r.rolname"):
            return [list(r) for r in FakeConnection.memberships]
        if sql.startswith("SELECT pg_get_userbyid(datdba)"):
            return [[FakeConnection.owner]]
        if sql.startswith("SELECT count(*) FROM aclexplode"):
            return [[1 if FakeConnection.public_acl else 0]]
        if sql.startswith("SELECT extname FROM pg_extension"):
            return [[e] for e in sorted(FakeConnection.extensions)]
        return None

    def close(self):
        self.closed = True


@pytest.fixture
def mp(tmp_path, monkeypatch):
    """The helper with the fake Connection, and the real secret helper over a test secrets
    root holding firststart's two copies."""
    import pg8000.exceptions
    root = tmp_path / "secrets"
    (root / "firststart").mkdir(parents=True)
    for name, value in (("postgres-superuser", SUPERUSER), ("memory-pg-password", PASSWORD)):
        (root / "firststart" / name).write_text(value)
        (root / "firststart" / name).chmod(0o640)
    for k in [k for k in os.environ if k.startswith("BP_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("BP_SECRET", str(SECRET))
    monkeypatch.setenv("BP_SECRETS_DIR", str(root))
    monkeypatch.setenv("BP_PLACEHOLDERS", str(PLACEHOLDERS))
    module = load()
    FakeConnection.instances = []
    FakeConnection.role = FakeConnection.database = False
    FakeConnection.fail = {}
    FakeConnection.connect_error = None
    FakeConnection.ignored = set()
    FakeConnection.role_row = list(CLAUSE_ROW)
    FakeConnection.memberships = []
    FakeConnection.owner = "memory"
    FakeConnection.public_acl = False
    FakeConnection.extensions = list(EXTENSIONS)
    monkeypatch.setattr(module, "Connection", FakeConnection)
    module.root = root
    module.exceptions = pg8000.exceptions
    return module


def db_error(code: str):
    import pg8000.exceptions
    return pg8000.exceptions.DatabaseError({"C": code, "M": f"server text quoting {PASSWORD}"})


def output(capsys) -> str:
    got = capsys.readouterr()
    return got.out + got.err


# --- the reconcile ----------------------------------------------------------------------


def test_the_clause_and_the_extensions_are_the_release_s_prerequisite(mp):
    assert mp.CLAUSE == CLAUSE
    assert list(mp.EXTENSIONS) == EXTENSIONS
    for attr in ("LOGIN", "NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE"):
        assert attr in mp.CLAUSE.split()
    # The extensions are the ones memory's own 000_init.sql creates, in its order.
    init_sql = REPO_ROOT / ".build" / "components" / "memory" / "packages" / "mcp-server" / \
        "db" / "init" / "000_init.sql"
    if init_sql.is_file():
        named = re.findall(r"CREATE EXTENSION IF NOT EXISTS\s+\"?([a-z_]+)", init_sql.read_text(), re.I)
        assert named == EXTENSIONS, named


def test_a_fresh_server_gets_the_role_the_database_and_the_extensions(mp, capsys):
    assert mp.main([]) == 0
    admin, db = FakeConnection.instances
    for conn in (admin, db):
        assert (conn.kwargs["host"], conn.kwargs["port"]) == ("postgres", 5432)
        assert (conn.kwargs["user"], conn.kwargs["password"]) == ("postgres", SUPERUSER)
        assert conn.closed
    assert admin.kwargs["database"] == "postgres" and db.kwargs["database"] == "memory"
    lookup = admin.statements.index(ROLE_LOOKUP)
    assert admin.statements[:lookup] == LOGGING_OFF + [mp.OPTIONAL_SQL] + LOGGING_SHOW
    (create,) = [s for s in admin.statements if s.startswith("CREATE ROLE")]
    m = re.fullmatch(rf"CREATE ROLE memory {re.escape(CLAUSE)} PASSWORD '({VERIFIER.pattern})'", create)
    assert m, create
    scram_login(m.group(1), PASSWORD)
    assert admin.statements[lookup + 1:] == [
        create, mp.MEMBERSHIPS_SQL, DB_LOOKUP, "CREATE DATABASE memory OWNER memory",
        "ALTER DATABASE memory OWNER TO memory", "REVOKE ALL ON DATABASE memory FROM PUBLIC"]
    assert db.statements == [f"CREATE EXTENSION IF NOT EXISTS {e}" for e in EXTENSIONS]
    assert not [s for c in (admin, db) for s in c.statements if PASSWORD in s or SUPERUSER in s]
    out = output(capsys)
    assert out.splitlines() == ["memory-postgres: created role memory, created database memory, "
                                "extensions pg_trgm, vector, pgcrypto, btree_gin in place"]


def test_an_existing_role_and_database_are_reconciled_never_dropped(mp, capsys):
    FakeConnection.role = FakeConnection.database = True
    FakeConnection.memberships = [["pg_read_all_data", "postgres"]]
    assert mp.main([]) == 0
    admin, db = FakeConnection.instances
    (alter,) = [s for s in admin.statements if s.startswith("ALTER ROLE")]
    assert alter.startswith(f"ALTER ROLE memory {CLAUSE} PASSWORD 'SCRAM-SHA-256$")
    assert 'REVOKE "pg_read_all_data" FROM memory GRANTED BY "postgres"' in admin.statements
    assert not [s for s in admin.statements if s.startswith(("CREATE ROLE", "CREATE DATABASE"))]
    assert not [s for c in (admin, db) for s in c.statements if s.startswith(("DROP", "TRUNCATE"))]
    assert "ALTER DATABASE memory OWNER TO memory" in admin.statements
    assert "updated role memory, kept database memory" in output(capsys)


@pytest.mark.parametrize("prefix, code", [("CREATE ROLE", "42710"), ("CREATE DATABASE", "42P04")])
def test_a_race_with_another_run_is_not_an_error(mp, prefix, code):
    FakeConnection.fail = {prefix: db_error(code)}
    assert mp.main([]) == 0
    admin, _ = FakeConnection.instances
    if prefix == "CREATE ROLE":
        assert [s for s in admin.statements if s.startswith("ALTER ROLE memory")]


@pytest.mark.parametrize("setting", [s.split()[1] for s in LOGGING_OFF])
def test_no_role_statement_unless_every_logger_is_off(mp, capsys, setting):
    FakeConnection.ignored = {setting}
    assert mp.main([]) == 1
    (admin,) = FakeConnection.instances
    assert not [s for s in admin.statements if "ROLE memory" in s or "DATABASE" in s]
    assert f"statement logging is still on ({setting}); the password was not sent" in output(capsys)


def test_failures_name_the_sqlstate_and_never_a_secret(mp, capsys):
    FakeConnection.fail = {"CREATE EXTENSION IF NOT EXISTS vector": db_error("0A000")}
    assert mp.main([]) == 1
    out = output(capsys)
    assert "memory-postgres: Postgres refused the extensions: SQLSTATE 0A000" in out
    FakeConnection.fail = {}
    FakeConnection.connect_error = db_error("28P01")
    assert mp.main([]) == 1
    FakeConnection.connect_error = OSError("refused")
    assert mp.main([]) == 1
    out += output(capsys)
    assert "Postgres refused the superuser: SQLSTATE 28P01" in out
    assert "cannot reach Postgres at postgres:5432: OSError" in out
    assert PASSWORD not in out and SUPERUSER not in out and "server text" not in out


def test_a_password_that_is_not_base64url_is_refused_before_any_connection(mp, capsys):
    (mp.root / "firststart" / "memory-pg-password").write_text("not base64url; " + "x" * 30)
    assert mp.main([]) == 3
    assert FakeConnection.instances == []
    assert "not base64url" in output(capsys)


def test_a_missing_copy_exits_with_the_secret_helper_s_code(mp):
    (mp.root / "firststart" / "memory-pg-password").unlink()
    assert mp.main([]) == 4
    assert FakeConnection.instances == []


@pytest.mark.parametrize("argv", [["--drop"], ["--check", "x"], ["postgres"]])
def test_unknown_arguments_are_refused(mp, argv):
    assert mp.main(argv) == 2
    assert FakeConnection.instances == []


# --- the check -------------------------------------------------------------------------


def test_the_check_logs_in_as_memory_and_changes_nothing(mp, capsys):
    assert mp.main(["--check"]) == 0
    (conn,) = FakeConnection.instances
    assert (conn.kwargs["user"], conn.kwargs["password"]) == ("memory", PASSWORD)
    assert (conn.kwargs["host"], conn.kwargs["port"], conn.kwargs["database"]) == \
        ("postgres", 5432, "memory")
    assert all(s.startswith("SELECT ") for s in conn.statements), conn.statements
    assert "memory-postgres: memory logs in to database memory" in output(capsys)


@pytest.mark.parametrize("drift", [
    ("role_row", [True, True, False, False, False, False, False, -1]),
    ("role_row", [True, False, True, False, False, False, False, -1]),
    ("role_row", [True, False, False, False, True, False, False, -1]),
    ("role_row", [True, False, False, False, False, False, False, 3]),
    ("role_row", None),
    ("memberships", [["pg_read_all_data", "postgres"]]),
    ("owner", "postgres"),
    ("public_acl", True),
    ("extensions", ["pg_trgm", "vector", "pgcrypto"]),
], ids=["superuser", "createdb", "inherit", "connlimit", "no-row", "membership", "owner",
        "public", "extension"])
def test_any_drift_makes_the_marker_stale(mp, drift):
    setattr(FakeConnection, drift[0], drift[1])
    assert mp.main(["--check"]) == 1


def test_the_check_fails_when_memory_cannot_log_in(mp, capsys):
    FakeConnection.connect_error = db_error("28P01")
    assert mp.main(["--check"]) == 1
    out = output(capsys)
    assert "memory cannot log in to database memory: SQLSTATE 28P01" in out
    assert PASSWORD not in out


def test_the_check_never_reads_the_superuser_password(mp):
    (mp.root / "firststart" / "postgres-superuser").unlink()
    assert mp.main(["--check"]) == 0


# --- fixed destination, one reader, the shipped wrappers -------------------------------


def test_the_helper_has_a_fixed_endpoint_and_reads_only_bp_secret():
    text = HELPER.read_text()
    assert text.count('ENDPOINT = ("postgres", 5432)\n') == 1
    assert re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text) == ["BP_SECRET"]
    assert "getenv" not in text and "os.environ[" not in text
    for name in ("BP_POSTGRES_HOST", "BP_POSTGRES_PORT", "PGHOST", "PGPORT"):
        assert name not in text


def test_the_helper_ignores_endpoint_variables(mp, monkeypatch):
    for name, value in (("BP_POSTGRES_HOST", "127.0.0.1"), ("BP_POSTGRES_PORT", "6543"),
                        ("PGHOST", "elsewhere"), ("PGPORT", "1")):
        monkeypatch.setenv(name, value)
    assert mp.main([]) == 0
    assert {(c.kwargs["host"], c.kwargs["port"]) for c in FakeConnection.instances} == \
        {("postgres", 5432)}


def test_the_session_safeguards_are_pg_health_role_s():
    """One list of statement loggers and one verifier format for every role step."""
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("pg_health_role_for_memory", str(PG_ROLE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    health = importlib.util.module_from_spec(spec)
    loader.exec_module(health)
    mine = load()
    for name in ("LOGGING_OFF", "OPTIONAL_LOGGING_OFF", "OPTIONAL_SQL", "SCRAM_ITERATIONS",
                 "KEYWORDS", "COLUMNS"):
        assert getattr(mine, name) == getattr(health, name), name
    salt = bytes(range(16))
    assert mine.scram_verifier(PASSWORD, salt=salt) == health.scram_verifier(PASSWORD, salt=salt)


@pytest.mark.parametrize("script, args", [(STEP, ""), (CHECK, " --check")], ids=["sh", "check"])
def test_the_wrappers_run_one_fixed_interpreter_and_script(script, args):
    """The owner's rule: no variable chooses an interpreter or a script used with a
    credential. Both are constants, and the helper gets no stdin."""
    text = script.read_text()
    assert "PYTHON=/opt/bp/venv/bin/python3\n" in text
    assert "SCRIPT=/opt/bp/lib/memory-postgres\n" in text
    assert f'exec "$PYTHON" -I "$SCRIPT"{args} </dev/null' in text
    assert not re.search(r"\$\{[A-Z_]+:-", text), "a variable with a default chooses something"
    assert os.access(script, os.X_OK)


def test_the_wrappers_refuse_when_the_venv_is_missing(tmp_path):
    for script in (STEP, CHECK):
        copy = tmp_path / script.name
        copy.write_text(script.read_text().replace("PYTHON=/opt/bp/venv/bin/python3",
                                                   f"PYTHON={tmp_path}/no-python"))
        proc = subprocess.run(["/bin/sh", str(copy)], capture_output=True, text=True, timeout=30)
        assert proc.returncode == 2, proc.stderr
        assert "is missing or not executable" in proc.stderr


def test_the_step_runs_under_the_runner_and_its_check_keeps_the_marker(tmp_path):
    """The runner sees step 30 by name and its check beside it (Revision 7, call 4)."""
    steps = sorted(p.name for p in STEP.parent.iterdir())
    assert "30-memory-postgres.sh" in steps and "30-memory-postgres.check" in steps
    assert shutil.which("sh")
