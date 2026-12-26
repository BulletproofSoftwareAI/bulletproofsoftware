"""The backup table (plan Task 8.2): its parser, and the table of this repo against
compose.yaml.

The table is to bp backup what lights.LIGHTS is to the home page: one row per service that
keeps data and one row per volume. A compose volume or a service without a row fails here,
and so does a saved row without its backup-<service> and restore-<service> one-shots, as
that row's uid, with that row's volume and nothing more.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import backup_env  # noqa: E402,F401  (puts the init image's lib on the path)
from bpbackup import layout, table  # noqa: E402
from bpbackup.table import Row, TableError  # noqa: E402
from test_compose_config import (BACKUP_GID, ETC, base, profiled, read_table,  # noqa: E402
                                 services, tools, upgrading)
from test_compose_golden import TOOL_SERVICES, UPGRADE_SERVICES  # noqa: E402

TABLE_FILE = ETC / "backup-table"
BEGIN = {"condition": "service_completed_successfully", "required": True}
# A row for a service's second volume, named <service>-<what>, and the service that writes
# that volume. Task 5.2: bphome writes bphome-data and approval-decisions. Milestone 4 (slices
# S9 and S10, Task 4.5): the terminal, workspace, writes work, claude-config, workspace-home
# and approval-requests.
SECOND_VOLUME_ROWS = {"bphome-approvals": "bphome", "bphome-step-up": "bphome",
                      "bphome-settings": "bphome", "workspace-claude": "workspace",
                      "workspace-home": "workspace", "workspace-approvals": "workspace"}


# --- the parser --------------------------------------------------------------------------


def test_parse_reads_rows_in_order_with_comments_and_blank_lines():
    rows = table.parse("# a comment\n\n"
                       "init   files  secrets\n"
                       "  db\tpg-dump\tdb-data  \n"
                       "vectors qdrant-snapshot vector-data\n"
                       "router sqlite router-data\n"
                       "cache  none   cache-data   it is a cache,   built again\n"
                       "edge   none   -   keeps nothing\n")
    assert rows == [Row("init", "files", "secrets"), Row("db", "pg-dump", "db-data"),
                    Row("vectors", "qdrant-snapshot", "vector-data"),
                    Row("router", "sqlite", "router-data"),
                    Row("cache", "none", "cache-data", "it is a cache,   built again"),
                    Row("edge", "none", "-", "keeps nothing")]
    assert [r.saved for r in rows] == [True, True, True, True, False, False]
    assert table.row_for(rows, "router").target == "router-data"
    with pytest.raises(TableError, match="no row for 'nobody'"):
        table.row_for(rows, "nobody")
    assert table.KINDS == ("files", "sqlite", "pg-dump", "qdrant-snapshot", "none")
    assert set(table.FILE_KINDS) | set(table.STORE_KINDS) | {"none"} == set(table.KINDS)


@pytest.mark.parametrize("text, said", [
    ("", "the table has no row"),
    ("# only a comment\n\n", "the table has no row"),
    ("init files\n", "line 1: expected <service> <kind> <target>"),
    ("init\n", "line 1: expected"),
    ("a files v\nInit files secrets\n", "line 2: invalid service name"),
    ("../x files secrets\n", "line 1: invalid service name"),
    ("-x files secrets\n", "line 1: invalid service name"),
    ("init tar secrets\n", "line 1: unknown kind for init"),
    ("init FILES secrets\n", "line 1: unknown kind for init"),
    ("init files ../secrets\n", "line 1: invalid target for init"),
    ("init files /secrets\n", "line 1: invalid target for init"),
    ("init files Secrets\n", "line 1: invalid target for init"),
    ("init files secrets\ninit sqlite other\n", "line 2: init has a row already"),
    ("init files secrets\nother files secrets\n", "line 2: the volume secrets has a row already"),
    ("init files secrets\nother none secrets a reason\n", "line 2: the volume secrets has a row"),
    ("cache none cache-data\n", "line 1: a none row needs its reason"),
    ("cache none -\n", "line 1: a none row needs its reason"),
    ("init files -\n", "line 1: init is saved but names no volume"),
    ("db pg-dump -\n", "line 1: db is saved but names no volume"),
    ("init files secrets and more\n", "line 1: unexpected text after the target of init"),
])
def test_parse_refuses(text, said):
    with pytest.raises(TableError, match=said):
        table.parse(text)


def test_two_services_may_keep_nothing():
    rows = table.parse("a none - nothing on disk\nb none - nothing on disk either\n")
    assert [r.target for r in rows] == ["-", "-"]


def test_load_says_which_file_cannot_be_read(tmp_path):
    with pytest.raises(TableError, match="cannot read .*absent"):
        table.load(str(tmp_path / "absent"))
    bad = tmp_path / "table"
    bad.write_bytes(b"init files secrets \xff\n")
    with pytest.raises(TableError, match="is not UTF-8 text"):
        table.load(str(bad))
    assert table.TABLE == "/opt/bp/etc/backup-table"


# --- the table of this repo, against compose.yaml ----------------------------------------


def rows() -> list[Row]:
    return table.load(str(TABLE_FILE))


def test_every_volume_and_every_service_has_a_row():
    """A new volume or service with no row fails here, as a service without a light does."""
    cfg, everything = base(), tools()
    by_target = {r.target: r for r in rows() if r.target != table.NO_TARGET}
    # The tools profile's model: no service `up` starts mounts the backups volume.
    assert set(by_target) == set(everything["volumes"]), (
        "every compose volume needs one row in etc/backup-table: saved, or `none` with why")
    assert set(by_target) == {vol for vol, *_ in read_table("volume-owners")}
    named = {r.service for r in rows()}
    missing = sorted(set(services(cfg)) - named)
    assert not missing, f"services without a row in etc/backup-table: {missing}"
    # A row names a service of the stack, the backup tool itself (the archives' volume), or
    # a service's second volume (SECOND_VOLUME_ROWS).
    assert named - set(services(cfg)) == {"backup", *SECOND_VOLUME_ROWS}
    assert set(SECOND_VOLUME_ROWS.values()) <= named & set(services(cfg))
    assert set(named) - set(SECOND_VOLUME_ROWS) <= set(services(everything))
    assert by_target["backups"] == Row("backup", "none", "backups", "the archives live here")
    for row in rows():
        if not row.saved:
            assert len(row.reason) >= 15, row
    # A service's row is its own volume: the one it writes, when it writes one. A second
    # volume it writes has a row of its own (SECOND_VOLUME_ROWS).
    targets: dict[str, list[str]] = {}
    for row in rows():
        if row.target == table.NO_TARGET or row.service in ("backup", "init"):
            continue
        targets.setdefault(SECOND_VOLUME_ROWS.get(row.service, row.service), []).append(row.target)
    for writer, covered in targets.items():
        writes = [v["source"] for v in services(cfg)[writer].get("volumes") or []
                  if v.get("type") == "volume" and not v.get("read_only")]
        assert sorted(writes) == sorted(covered), (writer, writes, covered)


def test_the_saved_rows_are_what_the_plan_names():
    saved = {(r.service, r.kind, r.target) for r in rows() if r.saved}
    assert saved == {("init", "files", "secrets"), ("postgres", "pg-dump", "postgres-data"),
                     ("qdrant", "qdrant-snapshot", "qdrant-data"),
                     ("event-router", "sqlite", "event-router-data"),
                     ("bphome", "files", "bphome-data"), ("workspace", "files", "work"),
                     # Pull request 39's four volumes, each SQLite (docs/design.md).
                     ("metrics-engine", "sqlite", "metrics-engine-data"),
                     ("runtime-security", "sqlite", "runtime-security-data"),
                     ("compliance", "sqlite", "compliance-data"),
                     ("memory", "sqlite", "memory-data"),
                     # The AAB release: the broker's decision ledger.
                     ("authz-broker", "sqlite", "authz-broker-data")}
    assert {r.service for r in rows() if not r.saved} == {
        "valkey", "firststart", "a2a-gateway", "front", "backup", "docs-portal",
        "memory-setup", "memory-dashboard", "ollama-relay",
        # F3: memory's MCP server for the terminal writes only to memory's stores.
        "memory-mcp",
        # Task 8.1, review 1: init's twin, whose secrets the init row saves.
        "pre-init",
        # Milestone 4 (main): egress keeps nothing; claude-install's volume is reinstalled.
        "egress", "claude-install",
        # v1.0.8: the cost service and its migrations write to Postgres only (its row).
        "agent-economics", "economics-setup",
        # G6: markdown-for-agents keeps nothing (no volume; its cache is in memory).
        "markdown-for-agents",
        # Marc's ruling (6), 2026-11-20: judge-dir writes only judge/, which the bphome row saves.
        "judge-dir",
        # Task 5.2: a decision answers a hook that waits; the audit log (bphome) has its line.
        "bphome-approvals",
        # W12c and W12 (2026-11-23): bphome writes both copies again from bphome-data.
        "bphome-step-up", "bphome-settings",
        # Milestone 4: the terminal's other three volumes (its settings and plugins are
        # written again on every start; whether to save the sign-in is not settled), and the
        # exporter, which keeps nothing.
        "workspace-claude", "workspace-home", "workspace-approvals", "project-state"}


def volume_mounts(spec: dict) -> dict[str, tuple[str, bool]]:
    return {v["source"]: (v["target"], bool(v.get("read_only")))
            for v in spec.get("volumes") or [] if v.get("type") == "volume"}


def test_every_saved_row_has_its_one_shots_as_the_volume_s_owner():
    cfg = tools()
    owners = {vol: f"{uid}:{gid}" for vol, uid, gid, _mode in read_table("volume-owners")}
    mount_points = {line[0] for line in read_table("volume-mounts")}
    # restore-store-steps: firststart's block for the second phase (Task 8.1, review 2,
    # finding 1; tests/unit/test_compose_config.py, restore_chain_violations).
    expected = {"backup-begin", "backup", "restore-begin", "restore", "restore-stores",
                "archive", "doctor", "restore-store-steps"}
    for row in rows():
        if not row.saved:
            assert f"backup-{row.service}" not in services(cfg), row
            assert f"restore-{row.service}" not in services(cfg), row
            continue
        where = layout.volume_path(row.target)
        assert where in mount_points, where
        save, load = services(cfg)[f"backup-{row.service}"], services(cfg)[f"restore-{row.service}"]
        expected |= {f"backup-{row.service}", f"restore-{row.service}"}
        # Phase one of a restore: the row's volume at init's mount point, as its owner.
        assert load["user"] == owners[row.target], row
        assert load["command"] == ["import", row.service] and load["entrypoint"] == ["/opt/bp/bin/bp"]
        assert volume_mounts(load) == {
            "backups": ("/backups", False),
            row.target: (where, row.kind in table.STORE_KINDS)}, row
        assert load["depends_on"] == {"restore-begin": BEGIN}, row
        assert load.get("network_mode") == "none", row
        if row.kind in table.FILE_KINDS:
            # The exporter: the same uid, the volume read-only, and no network.
            assert save["user"] == owners[row.target], row
            assert save["command"] == ["export", row.service]
            assert save["entrypoint"] == ["/opt/bp/bin/bp"]
            assert volume_mounts(save) == {"backups": ("/backups", False),
                                           row.target: (where, True)}, row
            assert save["depends_on"] == {"backup-begin": BEGIN}, row
            assert save.get("network_mode") == "none", row
        else:
            # A store is saved and loaded over the network, by a client that mounts no
            # volume of the store; the store must be healthy first.
            again = services(cfg)[f"restore-stores-{row.service}"]
            expected.add(f"restore-stores-{row.service}")
            for spec in (save, again):
                assert row.target not in volume_mounts(spec), row
                assert set(spec["networks"]) == {"internal"} and not spec.get("network_mode")
                assert spec["depends_on"][row.service]["condition"] == "service_healthy"
            assert save["depends_on"]["backup-begin"] == BEGIN
            assert again["depends_on"]["restore-store-steps"] == BEGIN
            assert set(again["depends_on"]) == {row.service, "restore-store-steps"}, row
        for spec in (save, load):
            assert BACKUP_GID in spec["group_add"], row
    saved = [r for r in rows() if r.saved]
    assert set(services(cfg)["backup"]["depends_on"]) == {f"backup-{r.service}" for r in saved}
    assert set(services(cfg)["restore"]["depends_on"]) == {f"restore-{r.service}" for r in saved}
    assert set(services(cfg)["restore-stores"]["depends_on"]) == {
        f"restore-stores-{r.service}" for r in saved if r.kind in table.STORE_KINDS}
    for name in ("backup", "restore", "restore-stores"):
        assert all(dep == BEGIN for dep in services(cfg)[name]["depends_on"].values()), name
    assert not services(cfg)["backup-begin"].get("depends_on")
    assert not services(cfg)["restore-begin"].get("depends_on")
    assert not services(cfg)["archive"].get("depends_on")
    # Exactly these tools, the ones the goldens pin; no other service is in the profile.
    assert expected == TOOL_SERVICES
    assert set(services(cfg)) - set(services(base())) == TOOL_SERVICES


def test_the_pre_upgrade_exporters_are_the_backup_exporters_under_another_name():
    """Task 8.1: before firststart migrates older data, the Task 8.2 exporters run
    unattended (profile upgrade). Each pre-upgrade-<row> is its backup-<row> block with
    three keys changed: its name, its profile, and pre-upgrade-begin in place of
    backup-begin. pre-upgrade waits for every one of them, as backup does."""
    cfg = upgrading()
    whole = profiled()
    saved = [r for r in rows() if r.saved]
    expected = {"pre-upgrade-begin", "pre-upgrade"}
    for row in saved:
        name = f"pre-upgrade-{row.service}"
        expected.add(name)
        mine, theirs = dict(services(cfg)[name]), dict(whole["services"][f"backup-{row.service}"])
        assert mine.pop("profiles") == ["upgrade"] and theirs.pop("profiles") == ["tools"]
        assert mine.pop("container_name").endswith(f"-{name}")
        theirs.pop("container_name")
        deps, old = mine.pop("depends_on"), dict(theirs.pop("depends_on"))
        old["pre-upgrade-begin"] = old.pop("backup-begin")
        assert deps == old, row
        assert mine == theirs, row
    assert set(services(cfg)["pre-upgrade"]["depends_on"]) == {
        f"pre-upgrade-{r.service}" for r in saved}
    assert all(dep == BEGIN for dep in services(cfg)["pre-upgrade"]["depends_on"].values())
    assert expected == UPGRADE_SERVICES
    assert set(services(cfg)) - set(services(base())) == UPGRADE_SERVICES


def test_the_one_shots_run_bp_with_the_commands_cli_py_names():
    cfg = tools()
    commands = {name: (services(cfg)[name]["entrypoint"], services(cfg)[name].get("command"))
                for name in ("backup-begin", "backup", "restore-begin", "restore",
                             "restore-stores", "archive", "doctor", "backup-qdrant",
                             "restore-stores-qdrant")}
    bp = ["/opt/bp/bin/bp"]
    assert commands == {
        "backup-begin": (bp, ["backup", "begin"]), "backup": (bp, ["backup"]),
        "restore-begin": (bp, ["restore", "begin"]), "restore": (bp, ["restore"]),
        "restore-stores": (bp, ["restore", "stores"]),
        "archive": ([*bp, "archive"], ["list"]), "doctor": (bp, ["doctor"]),
        "backup-qdrant": (bp, ["export", "qdrant"]),
        "restore-stores-qdrant": (bp, ["import-store", "qdrant"])}
    launcher = ETC.parent / "bin" / "bp"
    assert launcher.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert launcher.stat().st_mode & 0o111 == 0o111
    # The archive's name reaches restore-begin through one variable, and nothing else is
    # read from the caller's environment by any tool.
    for name in TOOL_SERVICES:
        env = services(cfg)[name].get("environment") or {}
        assert env == ({"BP_RESTORE_FILE": ""} if name == "restore-begin" else {}), (name, env)


def test_volume_paths_are_init_s_mount_points():
    assert layout.volume_path("secrets") == "/secrets"
    assert layout.volume_path("bphome-data") == "/mnt/volumes/bphome-data"
    assert layout.BACKUPS == "/backups"
    # It is only ever given a target of the table, which the parser has checked.
    points = {line[0] for line in read_table("volume-mounts")}
    # The backups volume's row is not saved and init does not mount it (review finding 3).
    assert {layout.volume_path(r.target) for r in rows()
            if r.target not in (table.NO_TARGET, "backups")} == points
