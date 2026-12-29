"""First-start step 40-economics-postgres (v1.0.8): agent-economics' database and two roles.

The API's role may read, add and update rows and nothing more; the role that may change the
tables is the migrations one-shot's. Every part that handles a password is memory-postgres' own
code (tests/unit/test_memory_postgres.py), loaded by this script; here pg8000's Connection is a
recording stand-in. The real server is the container tier's job.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_init_scripts import PLACEHOLDERS, ROOTFS, SECRET  # noqa: E402

HELPER = ROOTFS / "lib" / "economics-postgres"
STEPS = ROOTFS / "lib" / "firststart-stores"
SECRETS = {"postgres-superuser": "EXAMPLEsuperuser" + "s" * 27,
           "economics-setup-pg-password": "EXAMPLEowner" + "o" * 31,
           "agent-economics-pg-password": "EXAMPLEapi" + "a" * 33}
CLAUSE_ROW = [True, False, False, False, False, False, False, -1]


TABLES, SEQUENCES = "r", "S"
ALL = {TABLES: ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"],
       SEQUENCES: ["USAGE", "SELECT", "UPDATE"]}
API, PUBLIC, OWNER = 11, 0, 10  # role ids; 0 is PUBLIC in an ACL
ROLES = {OWNER: "economics_owner", API: "economics", 12: "someone_else"}
EVERYWHERE, IN_PUBLIC = 0, 2200  # schema ids; 0 is a default for every schema


def rows(schema, kind, grantee, *rights, maker=OWNER):
    return {(maker, schema, kind, grantee, right) for right in rights}


RIGHT = (rows(IN_PUBLIC, TABLES, API, "SELECT", "INSERT", "UPDATE")
         | rows(IN_PUBLIC, SEQUENCES, API, "USAGE", "SELECT"))


def ask_defaults(sql, defaults):
    """Run the query itself on the rows of pg_default_acl, in sqlite. Only Postgres' own
    spellings are changed: the casts, and the join that takes an ACL apart."""
    db = sqlite3.connect(":memory:")
    db.create_function("pg_get_userbyid", 1, lambda i: ROLES.get(i, f"unknown (OID={i})"))
    db.execute("CREATE TABLE pg_default_acl "
               "(defaclrole, defaclnamespace, defaclobjtype, defaclacl)")
    db.execute("CREATE TABLE exploded (acl, grantee, privilege_type)")
    for acl, (maker, schema, kind, grantee, right) in enumerate(sorted(defaults)):
        db.execute("INSERT INTO pg_default_acl VALUES (?, ?, ?, ?)", (maker, schema, kind, acl))
        db.execute("INSERT INTO exploded VALUES (?, ?, ?)", (acl, grantee, right))
    sql = sql.replace("'public'::regnamespace", str(IN_PUBLIC)).replace("::text", "")
    sql = sql.replace("CROSS JOIN LATERAL aclexplode(d.defaclacl) a WHERE",
                      "JOIN exploded a ON a.acl = d.defaclacl WHERE")
    return [list(row) for row in db.execute(sql)]


def change_defaults(sql, defaults):
    """ALTER DEFAULT PRIVILEGES, on the same rows."""
    m = re.fullmatch(r"ALTER DEFAULT PRIVILEGES FOR ROLE economics_owner (IN SCHEMA public )?"
                     r"(GRANT|REVOKE) ([A-Z, ]+) ON (TABLES|SEQUENCES) (?:TO|FROM) ([A-Za-z, ]+)",
                     sql)
    kind = TABLES if m[4] == "TABLES" else SEQUENCES
    rights = ALL[kind] if m[3] == "ALL" else m[3].split(", ")
    for name in m[5].split(", "):
        changed = rows(IN_PUBLIC if m[1] else EVERYWHERE, kind,
                       {"PUBLIC": PUBLIC, "economics": API}[name], *rights)
        (defaults.update if m[2] == "GRANT" else defaults.difference_update)(changed)


class Fake:
    """pg8000.native.Connection's stand-in. `state` is what the server answers."""
    made: list["Fake"] = []
    state: dict = {}

    def __init__(self, **kwargs):
        self.kwargs, self.statements, self.settings = kwargs, [], {}
        Fake.made.append(self)

    def run(self, sql):
        self.statements.append(sql)
        if m := re.fullmatch(r"SET ([a-z_.]+) = '([^']*)'", sql):
            if m.group(1) != Fake.state.get("ignored"):
                self.settings[m.group(1)] = m.group(2)
            return None
        if m := re.fullmatch(r"SHOW ([a-z_.]+)", sql):
            return [[self.settings.get(m.group(1), "on")]]
        if "pg_default_acl" in sql:
            return ask_defaults(sql, Fake.state["defaults"])
        if sql.startswith("ALTER DEFAULT PRIVILEGES"):
            return change_defaults(sql, Fake.state["defaults"])
        for prefix, answer in Fake.state["answers"].items():
            if sql.startswith(prefix):
                return answer
        return []

    def close(self):
        pass


@pytest.fixture
def step(tmp_path, monkeypatch):
    root = tmp_path / "secrets" / "firststart"
    root.mkdir(parents=True)
    for name, value in SECRETS.items():
        (root / name).write_text(value)
        (root / name).chmod(0o640)
    for name in [k for k in os.environ if k.startswith("BP_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("BP_SECRET", str(SECRET))
    monkeypatch.setenv("BP_SECRETS_DIR", str(root.parent))
    monkeypatch.setenv("BP_PLACEHOLDERS", str(PLACEHOLDERS))
    loader = importlib.machinery.SourceFileLoader("economics_postgres", str(HELPER))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    monkeypatch.setattr(module.base, "Connection", Fake)
    Fake.made = []
    Fake.state = {"defaults": set(RIGHT), "answers": {
        "SELECT rolcanlogin": [CLAUSE_ROW],
        "SELECT pg_get_userbyid(datdba)": [["economics_owner"]],
        "SELECT count(*) FROM aclexplode": [[0]],
        "SELECT has_database_privilege": [[False]],
        "SELECT NOT has_schema_privilege": [[False]]}}
    return module


def test_a_fresh_server_gets_both_roles_the_database_and_the_rights(step, capsys):
    assert step.main([]) == 0
    admin, inside = Fake.made
    assert (admin.kwargs["host"], admin.kwargs["user"]) == ("postgres", "postgres")
    assert (admin.kwargs["database"], inside.kwargs["database"]) == ("postgres", "economics")
    roles = [s for s in admin.statements if s.startswith("CREATE ROLE")]
    assert [s.split()[2] for s in roles] == ["economics_owner", "economics"]
    for statement in roles:
        assert "NOSUPERUSER NOCREATEDB NOCREATEROLE" in statement
        assert "PASSWORD 'SCRAM-SHA-256$" in statement
    assert "CREATE DATABASE economics OWNER economics_owner" in admin.statements
    assert "REVOKE ALL ON DATABASE economics FROM PUBLIC, economics" in admin.statements
    assert "GRANT CONNECT ON DATABASE economics TO economics" in admin.statements
    first_role = admin.statements.index(roles[0])
    assert max(i for i, s in enumerate(admin.statements) if s.startswith("SHOW ")) < first_role
    everything = "\n".join(s for c in Fake.made for s in c.statements) + capsys.readouterr().err
    assert not [v for v in SECRETS.values() if v in everything]


def test_the_api_s_rights_are_read_add_and_update_only(step):
    assert step.main([]) == 0
    grants = [s for s in Fake.made[1].statements if "GRANT" in s]
    assert len(grants) == 5 and all(s.endswith(" TO economics") for s in grants)
    text = " ".join(grants)
    assert not re.search(r"\b(DELETE|TRUNCATE|ALL PRIVILEGES|CREATE|TRIGGER|REFERENCES)\b", text)
    assert sum("FOR ROLE economics_owner" in s for s in grants) == 2
    assert not [s for c in Fake.made for s in c.statements if s.startswith("DROP")]


def test_the_step_takes_back_every_right_its_check_refuses(step):
    """--check fails while economics may create, delete or truncate, also through PUBLIC. A step
    that left such a right in place would run again at every start and never pass."""
    assert step.main([]) == 0
    inside = Fake.made[1].statements
    assert "REVOKE CREATE ON SCHEMA public FROM PUBLIC, economics" in inside
    # A table made under an old "all rights" default keeps them when the default is reset.
    assert ("REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA public "
            "FROM PUBLIC, economics" in inside)
    assert "'DELETE, TRUNCATE, REFERENCES, TRIGGER'" in step.TOO_MUCH_SQL
    # With UPDATE, setval() sets a sequence back.
    assert "REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, economics" in inside


@pytest.mark.parametrize("defaults", [
    set(),
    rows(IN_PUBLIC, TABLES, API, "SELECT") | rows(IN_PUBLIC, SEQUENCES, API, "SELECT"),
    RIGHT - rows(IN_PUBLIC, SEQUENCES, API, "USAGE"),
    RIGHT | rows(IN_PUBLIC, TABLES, API, *ALL[TABLES]),
    RIGHT | rows(IN_PUBLIC, SEQUENCES, API, *ALL[SEQUENCES]),
    RIGHT | rows(EVERYWHERE, TABLES, API, "DELETE"),
    RIGHT | rows(EVERYWHERE, SEQUENCES, API, "UPDATE"),
    RIGHT | rows(IN_PUBLIC, TABLES, PUBLIC, "TRUNCATE"),
    RIGHT | rows(EVERYWHERE, SEQUENCES, PUBLIC, "UPDATE"),
], ids=["none", "only SELECT", "no USAGE", "ALL on tables", "ALL on sequences", "tables, global",
        "sequences, global", "tables, PUBLIC", "sequences, PUBLIC and global"])
def test_wrong_rights_on_what_is_still_to_be_made_fail_the_check_and_the_step_mends_them(
        step, capsys, defaults):
    """Without the first the marker stays good, and the step never puts them right."""
    Fake.state["defaults"] = set(defaults)
    assert step.main(["--check"]) == 1
    assert "on a new table or sequence" in capsys.readouterr().err
    assert step.main([]) == 0
    assert Fake.state["defaults"] == RIGHT
    assert step.main(["--check"]) == 0


@pytest.mark.parametrize("defaults", [
    {(maker, EVERYWHERE, *rest) for maker, _, *rest in RIGHT},
    RIGHT | rows(EVERYWHERE, TABLES, OWNER, *ALL[TABLES]),
    RIGHT | rows(IN_PUBLIC, TABLES, API, "DELETE", maker=12),
    RIGHT | rows(2201, TABLES, API, "DELETE"),
], ids=["all global", "the owner's own", "another role's tables", "another schema"])
def test_the_check_passes_defaults_that_give_the_api_exactly_its_rights(step, defaults):
    Fake.state["defaults"] = set(defaults)
    assert step.main(["--check"]) == 0


def test_a_second_run_alters_and_keeps(step):
    Fake.state["answers"] |= {"SELECT 1 FROM pg_roles": [[1]], "SELECT 1 FROM pg_database": [[1]]}
    assert step.main([]) == 0
    text = "\n".join(Fake.made[0].statements)
    assert "ALTER ROLE economics_owner" in text and "ALTER ROLE economics " in text
    assert "CREATE ROLE" not in text and "CREATE DATABASE" not in text


def test_a_membership_a_role_gained_is_revoked(step):
    Fake.state["answers"]["SELECT r.rolname"] = [["pg_read_all_data", "postgres"]]
    assert step.main([]) == 0
    assert ('REVOKE "pg_read_all_data" FROM economics GRANTED BY "postgres"'
            in Fake.made[0].statements)


def test_no_role_statement_is_sent_while_a_statement_logger_is_on(step, capsys):
    Fake.state["ignored"] = "log_statement"
    assert step.main([]) == 1
    assert "statement logging is still on" in capsys.readouterr().err
    assert not [s for s in Fake.made[0].statements if " ROLE " in s]


def test_the_check_logs_in_as_each_role_and_never_as_the_superuser(step, capsys):
    assert step.main(["--check"]) == 0
    assert [c.kwargs["user"] for c in Fake.made] == ["economics_owner", "economics"]
    assert "may only read, add and update rows" in capsys.readouterr().err
    assert all(s.startswith("SELECT") for c in Fake.made for s in c.statements)


@pytest.mark.parametrize(("query", "answer", "reason"), [
    ("SELECT rolcanlogin", [[True, True] + CLAUSE_ROW[2:]], "drifted"),
    ("SELECT r.rolname", [["x", "postgres"]], "member of 1"),
    ("SELECT pg_get_userbyid(datdba)", [["postgres"]], "not owned by economics_owner"),
    ("SELECT count(*) FROM aclexplode", [[1]], "PUBLIC has rights"),
    ("SELECT has_database_privilege", [[True]], "more than read, add and update"),
    ("SELECT NOT has_schema_privilege", [[True]], "may not read, add and update")])
def test_the_check_fails_on_any_drift(step, capsys, query, answer, reason):
    Fake.state["answers"][query] = answer
    assert step.main(["--check"]) == 1
    assert reason in capsys.readouterr().err


def test_the_step_and_its_check_run_the_script_with_constants_only():
    for name, tail in (("40-economics-postgres.sh", ""), ("40-economics-postgres.check",
                                                          " --check")):
        text = (STEPS / name).read_text()
        assert "\nPYTHON=/opt/bp/venv/bin/python3\nSCRIPT=/opt/bp/lib/economics-postgres\n" in text
        assert text.endswith(f'exec "$PYTHON" -I "$SCRIPT"{tail} </dev/null\n')
        assert os.access(STEPS / name, os.X_OK)
