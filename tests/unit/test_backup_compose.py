"""The tools profile of compose.yaml (plan Task 8.2): bp backup, bp restore, bp doctor.

tests/unit/test_compose_config.py states the stack's rules on the services `docker compose
up` starts. The one-shots of the tools profile are not among them, so the same rules are
applied to them here, on the model with the profile enabled; where a tool needs something
no service has (another service's secrets directory, a volume of another service), the
exception is a named row of a table in this file or in test_compose_config.py
(VOLUME_WRITER_EXCEPTIONS), with its reason, and anything outside the table fails.

The two one-shots on the Postgres image are shell scripts in compose.yaml; the last tests
run them here against stand-ins for psql, pg_dump and pg_restore that record how they
were started.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import backup_env  # noqa: E402
from test_compose_config import (BACKUP_GID, REPO_ROOT, SECRETISH, VENDOR_IMAGES,  # noqa: E402
                                 base, config, entry_strings, profiled, read_table, services,
                                 strings_of, tmpfs_paths, tools, upgrading,
                                 volume_writer_violations)
from test_compose_golden import TOOL_SERVICES, UPGRADE_SERVICES  # noqa: E402

# Task 8.1: the profile upgrade's one-shots are held to every rule of this file, as tools.
ONE_SHOTS = TOOL_SERVICES | UPGRADE_SERVICES
PROFILE = {**{n: "tools" for n in TOOL_SERVICES}, **{n: "upgrade" for n in UPGRADE_SERVICES}}
DOCTOR_USER = "7021:7021"
# The groups a restore one-shot carries besides the tools' group, beyond its own uid's: a
# restore gives an entry back only a group it is in (lib/bpbackup/files.py,
# restorable_groups), so it needs the group each writer of its volume gives what it writes.
# The terminal writes /work as bp, 7400:7400, under a root of group 7300 with no setgid bit
# (review of the train 2 merge, finding 1): restore-workspace also carries 7400, bp's own
# group, which is no secret group. A file bp moves to one of its added groups (7401, 7108,
# 7014) is refused by the restore (docs/backup.md).
RESTORE_GROUPS = {"restore-workspace": ["7400", BACKUP_GID]}
POSTGRES_TOOLS = {"backup-postgres", "restore-stores-postgres", "pre-upgrade-postgres"}
# Task 8.1, review 2, finding 1: firststart's block for the restore's second phase, on
# firststart's network (tests/unit/test_compose_config.py, restore_chain_violations).
STORE_STEPS = "restore-store-steps"
NETWORKED = POSTGRES_TOOLS | {"backup-qdrant", "restore-stores-qdrant", "pre-upgrade-qdrant",
                              STORE_STEPS}
# The tools that mount secrets, and exactly how: (target, read-only, subpath). Every other
# tool mounts none. Each row is an exception to "a service mounts only its own secrets
# directory" (test_init_mounts_secrets_read_write_and_others_read_only_subpaths), with why.
SECRET_MOUNTS = {
    # The saved row itself: /secrets is init's volume, read whole by init's uid.
    "backup-init": ("/secrets", True, None),
    # And written back whole, before init and the stores first start.
    "restore-init": ("/secrets", False, None),
    # pg_dump and pg_restore run as the superuser, whose password is in postgres' directory.
    "backup-postgres": ("/secrets/postgres", True, "postgres"),
    "restore-stores-postgres": ("/secrets/postgres", True, "postgres"),
    # Snapshots need Qdrant's API key; firststart's copy is the one a client of the store
    # already holds (the firststart service reads the same file).
    "backup-qdrant": ("/secrets/firststart", True, "firststart"),
    "restore-stores-qdrant": ("/secrets/firststart", True, "firststart"),
    # The bind-mount check reads the mount table, not the volume: doctor's uid is in no
    # group and can read no file of it (tests/container/test_backup.py).
    "doctor": ("/secrets", True, None),
    # Task 8.1: the profile upgrade's exporters are the same blocks as the three above.
    "pre-upgrade-init": ("/secrets", True, None),
    "pre-upgrade-postgres": ("/secrets/postgres", True, "postgres"),
    "pre-upgrade-qdrant": ("/secrets/firststart", True, "firststart"),
    # Review 2 of Task 8.1, finding 1: firststart's own mount, as firststart's block.
    STORE_STEPS: ("/secrets/firststart", True, "firststart"),
}


def tool_services(cfg: dict | None = None) -> dict[str, dict]:
    """The one-shots of the tools and upgrade profiles, from the model with both."""
    cfg = cfg or profiled()
    return {name: spec for name, spec in services(cfg).items() if name in ONE_SHOTS}


def test_the_tools_are_behind_the_profile_and_never_started_by_up():
    assert not set(services(base())) & ONE_SHOTS
    assert set(tool_services()) == ONE_SHOTS
    assert set(tool_services(tools())) == TOOL_SERVICES
    assert set(tool_services(upgrading())) == UPGRADE_SERVICES
    for name, spec in tool_services().items():
        assert spec["profiles"] == [PROFILE[name]], name
        assert spec["restart"] == "no", name
        assert not spec.get("healthcheck"), name
        assert not spec.get("ports") and not spec.get("expose"), name
    # No service of the stack waits for a tool, so `up` never pulls one in. firststart
    # and init wait for pre-upgrade only as an optional dependency (Task 8.1, review 1,
    # finding 1; test_compose_config.py,
    # test_first_start_waits_for_the_pre_upgrade_backup_only_by_choice).
    for name, spec in services(base()).items():
        deps = spec.get("depends_on") or {}
        assert not set(deps) & TOOL_SERVICES, name
        assert [d for d in deps if d in UPGRADE_SERVICES] == (
            ["pre-upgrade"] if name in ("firststart", "init") else []), name


@pytest.mark.parametrize("files", [("compose.yaml",), ("compose.yaml", "compose.test.yaml")])
def test_every_tool_is_hardened(files):
    """test_every_service_is_hardened and test_no_host_mounts_or_docker_socket, on the tools."""
    cfg = config(*files, COMPOSE_PROFILES="tools,upgrade")
    assert set(tool_services(cfg)) == ONE_SHOTS
    for name, spec in tool_services(cfg).items():
        assert not spec.get("privileged"), name
        assert not spec.get("cap_add"), name
        assert not spec.get("devices"), name
        assert not spec.get("env_file"), name
        assert spec.get("cap_drop") == ["ALL"], name
        assert spec.get("security_opt") == ["no-new-privileges:true"], name
        assert spec.get("read_only") is True, name
        for key in ("pid", "ipc", "uts", "userns_mode", "cgroup"):
            assert spec.get(key) in (None, ""), (name, key)
        assert re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", spec.get("user", "")), name
        assert not spec.get("labels") and not spec.get("secrets"), name
        for vol in spec.get("volumes") or []:
            assert vol["type"] in ("volume", "tmpfs"), (name, vol)
        assert "docker.sock" not in json.dumps(spec), name
        # /tmp is the only writable place outside the volumes, and it is not exec.
        assert tmpfs_paths(spec) == {"/tmp"}, name
        assert not [t for t in spec.get("tmpfs") or [] if "exec" in str(t).split(":")[-1].split(",")
                    and "noexec" not in str(t)], name
        if name in NETWORKED:
            assert set(spec["networks"]) == {"internal"} and not spec.get("network_mode"), name
        else:
            assert spec.get("network_mode") == "none" and not spec.get("networks"), name


def test_the_test_override_never_pulls_a_tool_on_an_own_image():
    merged = config("compose.yaml", "compose.test.yaml", COMPOSE_PROFILES="tools,upgrade")
    assert set(tool_services(merged)) == ONE_SHOTS
    init_image = services(merged)["init"]["image"]
    for name, spec in tool_services(merged).items():
        if name in POSTGRES_TOOLS:
            assert spec["image"] == VENDOR_IMAGES["postgres"], name
            assert spec.get("pull_policy") in (None, "missing"), name
        else:
            assert spec["image"] == init_image, name
            assert spec.get("pull_policy") == "never", name
    assert services(tools())["backup-postgres"]["image"] == services(base())["postgres"]["image"]


def test_the_tools_group_is_carried_by_the_tools_alone():
    """7020 is the backups volume's group (volume-owners). No service of the stack has it,
    as a primary or an added group, and none mounts the volume, init included (review
    finding 3: init runs as 7000, the archives' owner, on every start; it does not mount the
    volume, and doctor makes the bind-mount check of it)."""
    owners = {vol: (uid, gid, mode) for vol, uid, gid, mode in read_table("volume-owners")}
    assert owners["backups"] == ("7000", BACKUP_GID, "2770")
    taken = {gid for _svc, gid in read_table("secret-groups")}
    assert BACKUP_GID not in taken and DOCTOR_USER.split(":")[0] not in taken
    for name, spec in services(base()).items():
        assert BACKUP_GID not in (spec.get("group_add") or []), name
        assert BACKUP_GID not in spec["user"].split(":"), name
        assert DOCTOR_USER.split(":")[0] not in spec["user"].split(":"), name
        mounts = [v for v in spec.get("volumes") or [] if v.get("source") == "backups"]
        assert mounts == [], f"{name} mounts the backups volume"
    for name, spec in tool_services().items():
        mounts = [v for v in spec.get("volumes") or [] if v.get("source") == "backups"]
        if name == "doctor":
            assert spec["user"] == DOCTOR_USER and not spec.get("group_add"), spec
            assert [(m["target"], m.get("read_only")) for m in mounts] == [("/backups", True)]
            continue
        if name == STORE_STEPS:
            # firststart's block and, of the backups volume, the folder of the open
            # restore's id alone, read-only, by subpath, without the tools' group (review
            # rounds 1 and 2 of the follow-ups; test_compose_config.py pins the rest).
            assert [(m["target"], m.get("read_only"), (m.get("volume") or {}).get("subpath"))
                    for m in mounts] == [("/restore-id", True, ".restore/restore_id")]
            assert BACKUP_GID not in spec["group_add"], spec
            assert spec["group_add"] == services(base())["firststart"]["group_add"]
            continue
        assert BACKUP_GID in spec["group_add"], name
        assert [(m["target"], bool(m.get("read_only"))) for m in mounts] == [("/backups", False)], name
        assert spec["user"].split(":")[0] != "0", name
    assert volume_writer_violations(tools()) == []
    assert volume_writer_violations(upgrading()) == []
    # 7009-7019 were another lane's while Task 8.2 was built (plan Task 8.2 note); pull
    # request 39 made them secret groups. A tool holds one only as restore-init, which has
    # every secret group to give each secret back its group; no tool runs as one.
    for name, spec in tool_services().items():
        ids = set(spec["user"].split(":")) | set(spec.get("group_add") or [])
        allowed = taken if name == "restore-init" else set()
        assert not [i for i in ids if 7009 <= int(i) <= 7019 and i not in allowed], (name, ids)
        assert not [i for i in spec["user"].split(":") if 7009 <= int(i) <= 7019], name


def test_doctor_mounts_every_volume_read_only_as_init_does():
    """Doctor mounts what init mounts, where init mounts it, and the backups volume at the
    tools' /backups, which init does not mount (review finding 3)."""
    cfg = tools()
    doctor = services(cfg)["doctor"]
    init = services(cfg)["init"]
    assert {(v["source"], v["target"]) for v in doctor["volumes"]} == {
        (v["source"], v["target"]) for v in init["volumes"]} | {("backups", "/backups")}
    assert {v["source"] for v in doctor["volumes"]} == set(cfg["volumes"])
    assert all(v.get("read_only") is True for v in doctor["volumes"]), doctor["volumes"]
    assert doctor.get("network_mode") == "none" and not doctor.get("depends_on")
    # Its uid and gid own no volume and are no secret group.
    for _vol, uid, gid, _mode in read_table("volume-owners"):
        assert "7021" not in (uid, gid)


def test_the_secret_mounts_of_the_tools_are_the_named_ones():
    groups = dict(read_table("secret-groups"))
    for name, spec in tool_services().items():
        mounts = [(m["target"], bool(m.get("read_only")), (m.get("volume") or {}).get("subpath"))
                  for m in spec.get("volumes") or [] if m.get("source") == "secrets"]
        assert mounts == ([SECRET_MOUNTS[name]] if name in SECRET_MOUNTS else []), name
        added = set(spec.get("group_add") or []) - {BACKUP_GID}
        if name == "restore-init":
            # It gives every secret back its group, so it has every group init has: a
            # secret group added to secret-groups must be added here too.
            assert added == set(groups.values()), sorted(set(groups.values()) - added)
            assert spec["group_add"] == services(base())["init"]["group_add"] + [BACKUP_GID]
        elif name in SECRET_MOUNTS and SECRET_MOUNTS[name][2]:
            assert added == {groups[SECRET_MOUNTS[name][2]]}, name
        else:
            # backup-init reads /secrets as its owner (uid 7000) and needs no group; no
            # other tool has a secret group. RESTORE_GROUPS' extra groups are no secret group.
            extra = set(RESTORE_GROUPS.get(name, [])) - {BACKUP_GID}
            assert added == extra and not extra & set(groups.values()), (name, added)
    assert set(SECRET_MOUNTS) <= ONE_SHOTS


def test_no_secret_is_in_a_tool_s_environment_or_argv():
    """test_no_secret_value_in_env_argv_or_labels, on the tools: no secret-ish variable,
    and a /secrets path only in the two Postgres scripts, where the one file is read by a
    shell builtin into a file on tmpfs."""
    read = 'printf \'postgres:5432:*:postgres:%s\\n\' "$$(cat /secrets/postgres/superuser)" > /tmp/pgpass'
    for name, spec in tool_services().items():
        for key in spec.get("environment") or {}:
            assert not SECRETISH.search(key), (name, key)
        texts = strings_of(spec)
        with_path = [t for t in texts if "/secrets/" in t and t not in (
            "/secrets/postgres", "/secrets/firststart")]
        if name in POSTGRES_TOOLS:
            script = spec["entrypoint"][2]
            assert with_path == [script], name
            assert script.count("/secrets/") == 1 and read in script, name
            assert "/tmp" in tmpfs_paths(spec)
        else:
            assert with_path == [], (name, with_path)
        for text in entry_strings(spec):
            assert "`" not in text, name
            assert not re.search(r"(?i)PGPASSWORD|--password|password=", text), name


# --- the two Postgres scripts, run against stand-ins -------------------------------------


STUB = r'''#!/bin/sh
# Stands in for psql, pg_dump and pg_restore: records how it was started, then answers.
name=${0##*/}
{
  printf 'CHILD %s\n' "$name"
  for a in "$@"; do printf 'ARG %s\n' "$a"; done
  env | sed 's/^/ENV /'
  if [ -n "${PGPASSFILE:-}" ]; then printf 'PASSFILE-MODE %s\n' "$(ls -l "$PGPASSFILE" | cut -c1-10)"; fi
  printf 'END\n'
} >> "$BP_STUB_LOG"
case "$name" in
  psql)
    case "$*" in
      *"FROM pg_database WHERE NOT datallowconn"*) cat "$BP_STUB_DIR/closed" ;;
      *"FROM pg_database WHERE datallowconn"*) cat "$BP_STUB_DIR/databases" ;;
      *"FROM pg_database WHERE datname"*) cat "$BP_STUB_DIR/exists" ;;
      *"FROM pg_class"*) cat "$BP_STUB_DIR/relations" ;;
      *"CREATE DATABASE"*) : ;;
    esac ;;
  pg_dump)
    prev=
    for a in "$@"; do
      if [ "$prev" = -f ]; then printf 'PGDMP dump of %s' "${a##*/}" > "$a"; fi
      prev=$a
    done ;;
  pg_restore) if [ -e "$BP_STUB_DIR/restore-fails" ]; then exit 1; fi ;;
esac
'''


class PgSite:
    """The two scripts of compose.yaml with their three fixed paths moved under a
    temporary folder, and psql, pg_dump and pg_restore replaced by STUB on the PATH."""

    def __init__(self, root: Path):
        self.root = root
        self.backups = root / "backups"
        self.backups.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        self.log = root / "children.log"
        self.value = backup_env.stand_in("pg-superuser")
        (root / "superuser").write_text(self.value + "\n")
        for tool in ("psql", "pg_dump", "pg_restore"):
            (self.bin / tool).write_text(STUB)
            (self.bin / tool).chmod(0o755)
        self.answer(databases="app\npostgres\n", exists="0\n", relations="0\n", closed="0\n")

    def answer(self, **files: str) -> None:
        for name, text in files.items():
            (self.root / name).write_text(text)

    def script(self, service: str) -> str:
        entrypoint = services(tools())[service]["entrypoint"]
        assert entrypoint[:2] == ["/bin/sh", "-c"] and len(entrypoint) == 3, entrypoint
        text = entrypoint[2].replace("$$", "$")
        for fixed, here in (("/backups/", f"{self.backups}/"),
                            ("/secrets/postgres/superuser", str(self.root / "superuser")),
                            ("/tmp/pgpass", str(self.root / "pgpass"))):
            assert fixed in text, (service, fixed)
            text = text.replace(fixed, here)
        assert "/backups" not in text.replace(str(self.backups), "") and "/secrets" not in text
        return text

    def run(self, service: str) -> subprocess.CompletedProcess:
        self.log.write_text("")
        return subprocess.run(
            ["/bin/sh", "-c", self.script(service)], capture_output=True, text=True, timeout=60,
            env={"PATH": f"{self.bin}:/usr/bin:/bin", "BP_STUB_LOG": str(self.log),
                 "BP_STUB_DIR": str(self.root), "HOME": str(self.root)})

    def children(self) -> list[dict]:
        out, current = [], None
        for line in self.log.read_text().splitlines():
            if line.startswith("CHILD "):
                current = {"name": line[6:], "argv": [], "env": {}, "passfile_mode": None}
            elif line.startswith("ARG "):
                current["argv"].append(line[4:])
            elif line.startswith("ENV "):
                key, _, value = line[4:].partition("=")
                current["env"][key] = value
            elif line.startswith("PASSFILE-MODE "):
                current["passfile_mode"] = line[14:]
            elif line == "END":
                out.append(current)
        return out

    def open_run(self) -> Path:
        staging = self.backups / ".staging"
        staging.mkdir()
        (staging / "run").write_text("{}")
        return staging

    def unpacked(self, databases: dict[str, bytes]) -> Path:
        restore = self.backups / ".restore"
        (restore / "postgres").mkdir(parents=True)
        for name, dump in databases.items():
            (restore / "postgres" / f"{name}.dump").write_bytes(dump)
        (restore / "postgres" / "databases").write_text("".join(f"{n}\n" for n in databases))
        (restore / "files.done").write_text("")
        (restore / "postgres.fresh").write_text("")
        # What archive.unpack writes beside the parts: the archive's SHA-256 alone.
        (restore / "archive.sha256").write_text(hashlib.sha256(b"an archive").hexdigest() + "\n")
        return restore


@pytest.fixture
def pg(tmp_path) -> PgSite:
    return PgSite(tmp_path)


def assert_no_secret(site: PgSite, proc: subprocess.CompletedProcess) -> None:
    """How each child was started: the superuser's value is in no argv and no environment;
    each is told never to prompt and finds the 0600 pgpass file through PGPASSFILE."""
    children = site.children()
    assert children, "no child was started"
    for child in children:
        assert site.value not in " ".join(child["argv"]), child["name"]
        assert not [k for k, v in child["env"].items() if site.value in v], child["name"]
        assert "PGPASSWORD" not in child["env"], child["name"]
        assert child["env"]["PGPASSFILE"] == str(site.root / "pgpass"), child["name"]
        assert child["passfile_mode"] == "-rw-------", child
        assert "-w" in child["argv"] and "-W" not in child["argv"], child
        assert child["argv"][child["argv"].index("-h") + 1] == "postgres", child
        assert child["argv"][child["argv"].index("-U") + 1] == "postgres", child
    assert site.value not in proc.stdout + proc.stderr
    assert (site.root / "pgpass").read_text() == f"postgres:5432:*:postgres:{site.value}\n"


def test_backup_postgres_dumps_every_database_and_no_secret_reaches_a_child(pg):
    staging = pg.open_run()
    proc = pg.run("backup-postgres")
    assert proc.returncode == 0, proc.stderr
    part = staging / "postgres"
    assert sorted(p.name for p in part.iterdir()) == ["app.dump", "complete", "databases",
                                                      "postgres.dump"]
    assert (part / "databases").read_text() == "app\npostgres\n"
    assert (part / "app.dump").read_text() == "PGDMP dump of .app.dump.tmp"
    assert os.stat(part).st_mode & 0o7777 == 0o2770
    assert {os.stat(p).st_mode & 0o777 for p in part.iterdir()} == {0o640}
    assert_no_secret(pg, proc)
    dumps = [c["argv"] for c in pg.children() if c["name"] == "pg_dump"]
    assert [argv[-1] for argv in dumps] == ["app", "postgres"]
    assert all("-Fc" in argv for argv in dumps)
    assert "backup-postgres: saved the database app" in proc.stderr


def test_backup_postgres_stops_without_an_open_run_and_skips_an_empty_one(pg):
    proc = pg.run("backup-postgres")
    assert proc.returncode == 2 and "no backup run is open" in proc.stderr
    assert pg.children() == []
    staging = pg.open_run()
    (staging / "skip").write_text("")
    proc = pg.run("backup-postgres")
    assert proc.returncode == 0 and pg.children() == []
    assert not (staging / "postgres").exists()


@pytest.mark.parametrize("names", ["app\nbad name\n", "app\n../x\n", "app\nx;y\n", "1app\n",
                                   "app\n$(id)\n", "a" * 64 + "\n"])
def test_backup_postgres_refuses_a_database_name_it_cannot_hold(pg, names):
    staging = pg.open_run()
    pg.answer(databases=names)
    proc = pg.run("backup-postgres")
    assert proc.returncode == 1 and "nothing was saved" in proc.stderr
    assert not [c for c in pg.children() if c["name"] == "pg_dump"]
    assert not (staging / "postgres" / "complete").exists()


def test_backup_postgres_refuses_a_database_that_takes_no_connections(pg):
    """Review 1, finding 11: pg_dump cannot save a database whose datallowconn is false,
    and the list of databases leaves it out. The backup no longer goes on without it in
    silence: it stops, says how many there are and what to do, and saves nothing."""
    staging = pg.open_run()
    pg.answer(closed="2\n")
    proc = pg.run("backup-postgres")
    assert proc.returncode == 1, proc.stderr
    assert ("backup-postgres: databases that do not accept connections (datallowconn is "
            "false): 2; none can be dumped, so nothing was saved. Let each accept "
            "connections (ALTER DATABASE <name> ALLOW_CONNECTIONS true) or drop it, then run "
            "the backup again") in proc.stderr, proc.stderr
    assert not [c for c in pg.children() if c["name"] == "pg_dump"]
    assert not (staging / "postgres" / "complete").exists()
    asked = [c["argv"][-1] for c in pg.children() if c["name"] == "psql"]
    assert asked[0] == ("SELECT count(*) FROM pg_database WHERE NOT datallowconn AND NOT "
                        "datistemplate"), asked


def test_backup_postgres_refuses_a_superuser_file_that_is_not_one_token(pg):
    pg.open_run()
    (pg.root / "superuser").write_text("two words\n")
    proc = pg.run("backup-postgres")
    assert proc.returncode != 0 and pg.children() == []


def test_restore_stores_postgres_loads_each_dump_once(pg):
    restore = pg.unpacked({"app": b"PGDMP app", "postgres": b"PGDMP postgres"})
    pg.answer(exists="1\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 0, proc.stderr
    assert_no_secret(pg, proc)
    loads = [c["argv"] for c in pg.children() if c["name"] == "pg_restore"]
    assert [(argv[argv.index("-d") + 1], argv[-1]) for argv in loads] == [
        ("app", str(restore / "postgres" / "app.dump")),
        ("postgres", str(restore / "postgres" / "postgres.dump"))]
    for argv in loads:
        assert "--exit-on-error" in argv and "--single-transaction" in argv
    assert (restore / "postgres.done").is_file()
    assert (restore / "postgres@app.done").is_file()
    assert not [c for c in pg.children() if "CREATE DATABASE" in " ".join(c["argv"])]
    # Run again: it is done, and no child is started.
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 0 and pg.children() == []


def test_restore_stores_postgres_creates_a_database_that_is_missing(pg):
    pg.unpacked({"app": b"PGDMP app"})
    proc = pg.run("restore-stores-postgres")  # the stand-in answers 0: no such database
    assert proc.returncode == 0, proc.stderr
    created = [c["argv"][-1] for c in pg.children() if "CREATE DATABASE" in c["argv"][-1]]
    assert created == ['CREATE DATABASE "app"']
    assert_no_secret(pg, proc)


def test_restore_stores_postgres_refuses_a_store_that_is_not_fresh_before_any_load(pg):
    restore = pg.unpacked({"app": b"PGDMP app", "postgres": b"PGDMP postgres"})
    pg.answer(exists="1\n", relations="3\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 3, proc.stderr
    assert "the database app is not fresh (it holds 3 tables, views, indexes or sequences)" \
        in proc.stderr and "nothing was loaded" in proc.stderr
    assert not [c for c in pg.children() if c["name"] == "pg_restore"]
    assert not (restore / "postgres.done").exists()
    assert not list(restore.glob("postgres@*.done"))


def test_restore_stores_postgres_continues_a_killed_run(pg):
    restore = pg.unpacked({"app": b"PGDMP app", "postgres": b"PGDMP postgres"})
    pg.answer(exists="1\n")
    (restore / "postgres@app.done").write_text("")  # loaded before the kill
    # app now holds its tables; the stand-in answers "not fresh" for every database, so a
    # second look at app would refuse the run.
    pg.answer(relations="5\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 3 and "the database postgres is not fresh" in proc.stderr
    pg.answer(relations="0\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 0, proc.stderr
    loads = [c["argv"] for c in pg.children() if c["name"] == "pg_restore"]
    assert [argv[argv.index("-d") + 1] for argv in loads] == ["postgres"]
    assert (restore / "postgres.done").is_file()


def test_restore_stores_postgres_stops_when_a_load_fails(pg):
    restore = pg.unpacked({"app": b"PGDMP app", "postgres": b"PGDMP postgres"})
    pg.answer(exists="1\n")
    (pg.root / "restore-fails").write_text("")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 1
    assert len([c for c in pg.children() if c["name"] == "pg_restore"]) == 1
    assert not (restore / "postgres.done").exists()
    assert not list(restore.glob("postgres@*.done"))


@pytest.mark.parametrize("names, said", [
    ("app\nx y\n", "the list of databases in the archive is not usable"),
    ("app\n../../etc\n", "the list of databases in the archive is not usable"),
    ("app\nx'; DROP DATABASE app; --\n", "the list of databases in the archive is not usable"),
    ("app\nmissing\n", "the archive has no dump of missing"),
])
def test_restore_stores_postgres_refuses_a_list_it_cannot_trust(pg, names, said):
    restore = pg.unpacked({"app": b"PGDMP app"})
    (restore / "postgres" / "databases").write_text(names)
    pg.answer(exists="1\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 3 and said in proc.stderr and "nothing was loaded" in proc.stderr
    assert not [c for c in pg.children() if c["name"] == "pg_restore"]
    assert not [c for c in pg.children() if "DROP" in " ".join(c["argv"])]


def test_restore_stores_postgres_waits_for_phase_one(pg):
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 2 and "phase one of the restore is not complete" in proc.stderr
    assert pg.children() == []
    # Nothing for Postgres in the archive: marked done, and no child is started.
    restore = pg.backups / ".restore"
    restore.mkdir()
    (restore / "files.done").write_text("")
    (restore / "postgres.fresh").write_text("")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 0 and pg.children() == []
    assert (restore / "postgres.done").is_file()


def test_the_postgres_scripts_are_pinned_to_the_store_s_image_and_documented():
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(f"image: {VENDOR_IMAGES['postgres']}") == 3
    for name in POSTGRES_TOOLS:
        spec = services(profiled())[name]
        assert spec["user"] == services(base())["postgres"]["user"], name
        script = spec["entrypoint"][2]
        assert "set -x" not in script and "PGPASSWORD" not in script, name
        for client in re.findall(r"\b(psql|pg_dump|pg_restore) ", script):
            assert client in ("psql", "pg_dump", "pg_restore")
        assert len(re.findall(r"\b(?:psql|pg_dump|pg_restore) -h postgres -U postgres\b", script)) \
            == len(re.findall(r"\b(?:psql|pg_dump|pg_restore) ", script)), name


def test_a_part_file_named_like_a_mark_is_loaded_not_skipped(pg):
    """Review finding 4: the marks of a restore are not in the part folders, so a part
    file of the archive named <db>.dump.done is only a file, and the database is loaded."""
    restore = pg.unpacked({"app": b"PGDMP app", "postgres": b"PGDMP postgres"})
    (restore / "postgres" / "app.dump.done").write_text("")
    pg.answer(exists="1\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 0, proc.stderr
    loads = [c["argv"] for c in pg.children() if c["name"] == "pg_restore"]
    assert [argv[argv.index("-d") + 1] for argv in loads] == ["app", "postgres"]
    assert (restore / "postgres@app.done").is_file()
    assert (restore / "postgres@postgres.done").is_file()


def relations_per_database(site: "PgSite", answers: dict[str, str]) -> None:
    """The psql stand-in answers the freshness query per database (``-d <db>``)."""
    cases = " ".join(f'*" -d {db} "*) echo {n} ;;' for db, n in answers.items())
    (site.bin / "psql").write_text(STUB.replace(
        '*"FROM pg_class"*) cat "$BP_STUB_DIR/relations" ;;',
        f'*"FROM pg_class"*) case " $* " in {cases} *) echo 0 ;; esac ;;'))


def test_restore_stores_postgres_loads_again_a_database_a_killed_run_was_loading(pg):
    """Review finding 2, phase two: "loading <db> of <sha>" is written before each load. A
    run killed after pg_restore committed but before the done mark leaves that mark; the
    next run does not call that database "not fresh": it removes that one database, which
    this restore made or loaded, and loads it again. Every other database is still checked."""
    restore = pg.unpacked({"app": b"PGDMP app", "postgres": b"PGDMP postgres"})
    sha = (restore / "archive.sha256").read_text().strip()
    assert len(sha) == 64
    (restore / "postgres@app.loading").write_text(f"loading app of {sha}\n")
    pg.answer(exists="1\n")
    relations_per_database(pg, {"app": "4", "postgres": "2"})
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 3 and "the database postgres is not fresh" in proc.stderr
    assert "the database app is not fresh" not in proc.stderr
    assert not [c for c in pg.children() if c["name"] == "pg_restore"]
    relations_per_database(pg, {"app": "4"})
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 0, proc.stderr
    sql = [c["argv"][-1] for c in pg.children() if c["name"] == "psql"]
    assert sql.count('DROP DATABASE IF EXISTS "app" WITH (FORCE)') == 1, sql
    assert [s for s in sql if s.startswith("DROP")] == ['DROP DATABASE IF EXISTS "app" WITH (FORCE)']
    # Every query that is not about one database goes to template1, which a restore never
    # removes, so a run killed between the two steps can still be run again.
    for child in pg.children():
        if child["name"] == "psql" and "FROM pg_class" not in child["argv"][-1]:
            assert child["argv"][child["argv"].index("-d") + 1] == "template1", child["argv"]
    loads = [c["argv"] for c in pg.children() if c["name"] == "pg_restore"]
    assert [argv[argv.index("-d") + 1] for argv in loads] == ["app", "postgres"]
    assert ("dropped the database app, which a killed run of this restore was loading, to "
            "load it again") in proc.stderr
    assert (restore / "postgres@app.done").is_file() and (restore / "postgres.done").is_file()
    assert not (restore / "postgres@app.loading").exists()
    assert_no_secret(pg, proc)


def test_database_names_are_lowercase_and_created_as_quoted_identifiers(pg):
    """Review finding 5: a name with a capital letter is refused on both sides (unquoted,
    Postgres would fold it, and pg_restore -d would name another database), and a name that
    is a reserved word is created as a quoted identifier."""
    pg.open_run()
    pg.answer(databases="MyDb\npostgres\n")
    proc = pg.run("backup-postgres")
    assert proc.returncode == 1 and "nothing was saved" in proc.stderr
    assert not [c for c in pg.children() if c["name"] == "pg_dump"]
    restore = pg.unpacked({"select": b"PGDMP select"})
    (restore / "postgres" / "databases").write_text("MyDb\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 3 and "the list of databases in the archive is not usable" in proc.stderr
    (restore / "postgres" / "databases").write_text("select\n")
    proc = pg.run("restore-stores-postgres")  # the stand-in answers 0: no such database
    assert proc.returncode == 0, proc.stderr
    created = [c["argv"][-1] for c in pg.children() if c["argv"][-1].startswith("CREATE")]
    assert created == ['CREATE DATABASE "select"'], created


def test_restore_stores_postgres_refuses_a_loading_mark_of_another_archive(pg):
    restore = pg.unpacked({"app": b"PGDMP app"})
    (restore / "postgres@app.loading").write_text("loading app of " + "0" * 64 + "\n")
    pg.answer(exists="1\n")
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 3, proc.stderr
    assert "the database app was being loaded by a restore of another archive" in proc.stderr
    assert not [c for c in pg.children() if c["name"] == "pg_restore"]
    assert not [c for c in pg.children() if c["argv"][-1].startswith("DROP")]


def restore_group_violations(cfg: dict) -> list[str]:
    """Each saved files row's restore one-shot is in the group of every writer of its volume
    (its own gid or an added one), so it can give each entry it restores its group back; and
    RESTORE_GROUPS is exactly what those one-shots carry."""
    from bpbackup import table
    out = []
    every = services(cfg)
    for row in table.load(str(REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
                              / "backup-table")):
        if not row.saved or row.kind not in table.FILE_KINDS:
            continue
        load = every[f"restore-{row.service}"]
        gids = {load["user"].split(":")[1], *(load.get("group_add") or [])}
        for name, spec in every.items():
            if spec.get("profiles"):
                continue
            if any(v.get("source") == row.target and not v.get("read_only")
                   for v in spec.get("volumes") or []):
                gid = spec["user"].split(":")[1]
                if gid not in gids:
                    out.append(f"restore-{row.service} cannot give back group {gid}, which "
                               f"{name} gives what it writes in {row.target}")
    for name, want in RESTORE_GROUPS.items():
        if every[name].get("group_add") != want:
            out.append(f"{name}: group_add {every[name].get('group_add')}, expected {want}")
    return out


def test_each_restore_can_give_back_its_writers_groups():
    assert restore_group_violations(tools()) == []


@pytest.mark.parametrize("old, new", [
    # Finding 1 of the review of the train 2 merge: without 7400 no restore of /work works.
    ('    group_add: ["7400", "7020"]\n    command: ["import", "workspace"]',
     '    group_add: ["7020"]\n    command: ["import", "workspace"]'),
    # The terminal writing as a group its restore does not hold.
    ('    user: "7400:7400"\n    group_add: ["7401", "7108", "7014"]',
     '    user: "7400:7401"\n    group_add: ["7401", "7108", "7014"]'),
], ids=["restore-workspace-drops-7400", "terminal-writes-as-another-group"])
def test_restore_groups_kill_mutant(tmp_path, old, new):
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(old) == 1, old
    mutated = tmp_path / "compose.yaml"
    mutated.write_text(text.replace(old, new))
    assert restore_group_violations(config(str(mutated), COMPOSE_PROFILES="tools")) != []


# bp upgrade's resume check (lib/bpbackup/upgrade.py, changed_since) calls a backup stale
# when a change time on a volume it covers is later than the backup's fingerprint. Reading a
# file does not move its change time, but reading a live WAL database through SQLite can,
# where the mount lets it write. SQLite writes its read mark into the -shm file even to
# read, and creates -wal and -shm again where they are missing (tests/unit/test_migrations.py,
# Install). In the stack the fingerprint sees each volume's root only (upgrade.py), so it is
# the second that would show there: an entry made in the root moves the root's change time.
# So no one-shot of the upgrade profile may mount a covered volume writable, even one the
# table of exceptions to "one writer per volume" (VOLUME_WRITER_EXCEPTIONS) would allow. The state volume's one writer there, pre-upgrade, writes only its record, under a
# folder the fingerprint skips (upgrade.STATE_SKIP; test_compose_config.py pins it).
def fingerprint_write_violations(cfg: dict) -> list[str]:
    """Each mount, by a one-shot of the upgrade profile, of a volume the upgrade's fingerprint
    covers (upgrade.covered_volumes) that is not read-only."""
    from bpbackup import table, upgrade
    covered = set(upgrade.covered_volumes(table.load(str(
        REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" / "backup-table"))))
    return [f"{name} mounts {v['source']} at {v.get('target')} without read_only, and the "
            f"upgrade's fingerprint covers it"
            for name, spec in sorted(services(cfg).items()) if name in UPGRADE_SERVICES
            for v in spec.get("volumes") or []
            if v.get("source") in covered and v.get("read_only") is not True]


def test_no_upgrade_one_shot_can_write_a_volume_the_fingerprint_covers():
    assert fingerprint_write_violations(upgrading()) == []


def test_the_fingerprint_write_rule_kills_its_mutant(tmp_path):
    """bphome's exporter, which pre-upgrade-bphome is, mounting its store writable."""
    old = ('    command: ["export", "bphome"]\n    volumes:\n'
           '      - {type: volume, source: backups, target: /backups}\n'
           '      - {type: volume, source: bphome-data, read_only: true, '
           'target: /mnt/volumes/bphome-data}')
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(old) == 1, old
    mutated = tmp_path / "compose.yaml"
    mutated.write_text(text.replace(old, old.replace("read_only: true, ", "")))
    assert fingerprint_write_violations(config(str(mutated), COMPOSE_PROFILES="upgrade")) == [
        "pre-upgrade-bphome mounts bphome-data at /mnt/volumes/bphome-data without read_only, "
        "and the upgrade's fingerprint covers it"]


def test_the_economics_database_is_saved_and_its_roles_exist_before_it_is_loaded(pg):
    """v1.0.8: pg_dump saves the database economics with its owner and its rights, but no role.
    The restore therefore makes both roles first (restore-store-steps, from the restored
    passwords) and loads the database after them."""
    pg.answer(databases="app\neconomics\npostgres\n")
    staging = pg.open_run()
    proc = pg.run("backup-postgres")
    assert proc.returncode == 0, proc.stderr
    assert (staging / "postgres" / "economics.dump").is_file()
    for child in pg.children():
        assert not {"-O", "--no-owner", "-x", "--no-privileges", "--no-acl"} & set(child["argv"])

    pg.unpacked({"economics": b"PGDMP economics"})
    pg.answer(exists="1\n")   # made, and empty: by restore-store-steps
    proc = pg.run("restore-stores-postgres")
    assert proc.returncode == 0, proc.stderr
    [load] = [c["argv"] for c in pg.children() if c["name"] == "pg_restore"]
    assert load[load.index("-d") + 1] == "economics"
    assert not {"-O", "--no-owner", "-x", "--no-privileges", "--no-acl"} & set(load)

    waits = services(tools())["restore-stores-postgres"]["depends_on"][STORE_STEPS]
    assert waits["condition"] == "service_completed_successfully"
    init = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp"
    assert (init / "lib/firststart-stores/40-economics-postgres.sh").is_file()
    step = (init / "lib" / "economics-postgres").read_text()
    # Its passwords come from /secrets, which the restore's first phase brings back.
    shared = (init / "etc" / "shared-secrets").read_text().splitlines()
    for service in ("economics-setup", "agent-economics"):
        assert f'"{service}-pg-password"' in step
        assert f"{service} pg-password firststart" in shared
