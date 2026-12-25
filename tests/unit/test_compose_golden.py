"""Golden pinning of what every container runs (owner ruling 2026-11-08: "Pin exact commands").

REVIEW RULE. tests/unit/golden/compose-commands*.json pin the resolved model as
`docker compose config --format json --profile '*'` emits it: every service
(profiled ones included) with the full value of every key it sets (entrypoint,
command, the whole health check, user, groups, capabilities, security options,
mounts, networks, ports, environment, image, the whole build section, ...) and
the set of its keys; and the stack's name, networks, volumes, secrets and configs
in full. Only build.context is rewritten, to its path relative to the repo root.
Any change to these is a change to what runs, so:
  1. a golden change is committed in the SAME commit as the compose change that
     causes it, never on its own;
  2. it is regenerated only with `python3 tests/unit/golden/regen.py
     --i-reviewed-the-diff`, after reading the diff that command prints;
  3. the reviewer reads the golden diff, not only the compose diff;
  4. no compose override file is committed: a bare `docker compose up` merges
     compose.override.yaml unasked, and these tests (explicit -f) never read it.
The pattern rules in test_compose_config.py stay as a second layer: they explain
why a command is unsafe; this test makes any unreviewed change fail, including
variants no pattern anticipates.
"""

from __future__ import annotations

import difflib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
sys.path.insert(0, str(GOLDEN_DIR))
import regen  # noqa: E402

REGEN = "python3 tests/unit/golden/regen.py --i-reviewed-the-diff"
# Plan Revision 8: python-services became event-router (one container per service); Task 2.7
# added a2a-gateway's container, Task 2.5 metrics-engine's, Task 2.10 docs-portal's, Task
# 2.8 runtime-security's, Task 2.3 compliance's; Task 2.2 memory's and its setup's (M4, M6)
# and memory-dashboard's; Milestone 3, slice S1, bphome's (the home app left front);
# Task 4.10 added egress; Task 4.1 added claude-install. M4 slice S8: the exporter's container
# is project-state (it was workspace, the name slice S9 gives the terminal). M4 slice S9: the
# terminal, workspace. Marc's ruling (6), 2026-11-20: judge-dir, the owner one-shot that makes
# bphome-data's judge/. F3: memory-mcp, memory's MCP server for the terminal.
# Task 8.1 review 1, finding 1: pre-init, init's twin, which the two stores wait for.
SERVICES = {"init", "pre-init", "firststart", "postgres", "qdrant", "valkey", "event-router",
            "a2a-gateway", "project-state", "runtime-security", "metrics-engine", "compliance",
            "docs-portal", "memory", "memory-setup", "memory-dashboard", "memory-mcp",
            "ollama-relay", "bphome", "front", "egress", "claude-install", "workspace",
            "judge-dir",
            # The AAB release (v1.0.4): the agent authorization broker.
            "authz-broker",
            # G6: markdown-for-agents, the converter of a2a-gateway's page-read route.
            "markdown-for-agents",
            # v1.0.8: the record of measured token use, and its tables' one-shot.
            "agent-economics", "economics-setup"}
# Task 8.2: the tools profile's one-shots (bp backup, bp restore, the archives, bp doctor).
# They are profiled, so `docker compose up` never starts one, and each is pinned in full
# like every other service. tests/unit/test_backup_compose.py pins the set to the backup
# table and applies the hardening rules to it.
TOOL_SERVICES = {
    "backup-begin", "backup-init", "backup-postgres", "backup-qdrant", "backup-event-router",
    "backup-bphome", "backup-workspace", "backup-metrics-engine", "backup-runtime-security",
    "backup-compliance", "backup-memory", "backup-authz-broker", "backup",
    "restore-begin", "restore-init", "restore-postgres", "restore-qdrant",
    "restore-event-router", "restore-bphome", "restore-workspace", "restore-metrics-engine",
    "restore-runtime-security", "restore-compliance", "restore-memory",
    "restore-authz-broker", "restore",
    "restore-stores-postgres", "restore-stores-qdrant", "restore-stores",
    # Task 8.1, review 2, finding 1: firststart's block for the restore's second phase.
    "restore-store-steps",
    "archive", "doctor"}
# Task 8.1: the profile upgrade's one-shots, the backup before the migrations: the exporters
# of the tools profile under other names, chained in front of firststart. Profiled too, so
# a plain `docker compose up` never starts one; tests/unit/test_backup_table.py pins each to
# its backup-<row> block.
UPGRADE_SERVICES = {
    "pre-upgrade-begin", "pre-upgrade-init", "pre-upgrade-postgres", "pre-upgrade-qdrant",
    "pre-upgrade-event-router", "pre-upgrade-bphome", "pre-upgrade-workspace",
    "pre-upgrade-metrics-engine", "pre-upgrade-runtime-security", "pre-upgrade-compliance",
    "pre-upgrade-memory", "pre-upgrade-authz-broker", "pre-upgrade"}
# The host-stores profile (memory migration plan, gap 7a): the opt-in relay that publishes
# Postgres and Qdrant on 127.0.0.1. Profiled, so a plain `docker compose up` never starts it;
# tests/unit/test_host_stores.py pins its rules.
HOST_STORE_SERVICES = {"host-stores"}
# The files `docker compose` reads on its own, next to compose.yaml, when no -f is given.
OVERRIDE_FILES = ("compose.override.yaml", "compose.override.yml",
                  "docker-compose.override.yaml", "docker-compose.override.yml")
ABSENT = object()


def golden(name: str) -> dict:
    return json.loads((GOLDEN_DIR / name).read_text())


def _show(value: object) -> str:
    return "<absent>\n" if value is ABSENT else regen.render(value)


def mismatch_report(want: dict, got: dict) -> str:
    """A unified diff per service, and per stack-level key, that differs.

    A missing service is shown as <absent>, never as an empty one; every top-level
    key of either side is compared, not a fixed list.
    """
    parts = []
    want_services = want.get("services") or {}
    got_services = got.get("services") or {}
    for name in sorted(set(want_services) | set(got_services)):
        a = _show(want_services.get(name, ABSENT)).splitlines(keepends=True)
        b = _show(got_services.get(name, ABSENT)).splitlines(keepends=True)
        if a != b:
            parts.append("".join(difflib.unified_diff(a, b, f"golden/{name}", f"compose/{name}")))
    for key in sorted((set(want) | set(got)) - {"services"}):
        a = _show(want.get(key, ABSENT)).splitlines(keepends=True)
        b = _show(got.get(key, ABSENT)).splitlines(keepends=True)
        if a != b:
            parts.append("".join(difflib.unified_diff(a, b, f"golden/{key}", f"compose/{key}")))
    return "".join(parts)


def check(golden_name: str, files: tuple[str, ...], root: Path = REPO_ROOT) -> str:
    got = regen.project(regen.compose_model(files, root), root)
    want = golden(golden_name)
    if got == want:
        return ""
    # Never let a difference pass with an empty report.
    return mismatch_report(want, got) or "".join(difflib.unified_diff(
        regen.render(want).splitlines(keepends=True), regen.render(got).splitlines(keepends=True),
        "golden", "compose"))


@pytest.mark.parametrize("golden_name, files", sorted(regen.GOLDENS.items()))
def test_service_runtime_matches_golden(golden_name, files):
    report = check(golden_name, files)
    assert not report, (f"{' + '.join(files)} differs from tests/unit/golden/{golden_name}:\n"
                        f"{report}\nIf the change is intended and reviewed, regenerate with:\n"
                        f"  {REGEN}\nand commit the golden with the compose change.")


def test_goldens_cover_every_service_and_no_host_path():
    paths = regen.host_paths(REPO_ROOT)
    assert {str(Path.home()), str(Path.home().resolve()), str(REPO_ROOT.resolve())} <= set(paths)
    for name in regen.GOLDENS:
        text = (GOLDEN_DIR / name).read_text()
        assert not [p for p in paths if p in text], name
        data = json.loads(text)
        # Exactly these services: a profiled extra one, once pinned, fails here.
        assert set(data["services"]) == \
            SERVICES | TOOL_SERVICES | UPGRADE_SERVICES | HOST_STORE_SERVICES, name
        assert {k for k, v in data["services"].items() if v.get("profiles")} == \
            TOOL_SERVICES | UPGRADE_SERVICES | HOST_STORE_SERVICES
        assert all(data["services"][k]["profiles"] == ["tools"] for k in TOOL_SERVICES), name
        assert all(data["services"][k]["profiles"] == ["upgrade"] for k in UPGRADE_SERVICES), name
        assert all(data["services"][k]["profiles"] == ["host-stores"]
                   for k in HOST_STORE_SERVICES), name
        assert {k: v["build"]["context"] for k, v in data["services"].items() if "build" in v} == {
            "init": "images/init", "event-router": "images/python-services",
            "memory": "images/node-services", "project-state": "images/workspace",
            "front": "images/front"}, name
        assert set(data) == {"name", "services", "networks", "volumes", "secrets", "configs"}, name


def override_files(root: Path) -> list[str]:
    return [name for name in OVERRIDE_FILES if (root / name).exists()]


def test_no_compose_override_file_is_committed(tmp_path):
    found = override_files(REPO_ROOT)
    assert not found, (
        f"{', '.join(found)} at the repo root: a bare `docker compose up` merges it into "
        "compose.yaml unasked, so whatever it sets (privileged, host mounts, other commands) "
        "would run unreviewed. These tests pass explicit -f files and never read it. Put the "
        "change in compose.yaml (with the golden) or in a file that is passed with -f.")
    # The check sees every name compose looks for.
    for name in OVERRIDE_FILES:
        (tmp_path / name).write_text("services: {}\n")
    assert override_files(tmp_path) == list(OVERRIDE_FILES)


def test_build_context_outside_the_root_is_refused(tmp_path):
    root = tmp_path / "repo"
    (root / "images").mkdir(parents=True)
    build = {"context": str(tmp_path / "elsewhere")}
    model = {"services": {"front": {"build": build}}}
    with pytest.raises(regen.ComposeError, match="outside the repo root"):
        regen.project(model, root)
    build["context"] = str(root / "images" / ".." / ".." / "elsewhere")
    with pytest.raises(regen.ComposeError, match="outside the repo root"):
        regen.project(model, root)
    build["context"] = "https://example.invalid/evil.git"
    with pytest.raises(regen.ComposeError, match="not a path inside the repo root"):
        regen.project(model, root)
    build["context"] = str(root / "images" / "front")
    assert regen.project(model, root)["services"]["front"]["build"] == {"context": "images/front"}


def test_additional_context_outside_the_root_is_refused(tmp_path):
    root = tmp_path / "repo"
    (root / "build").mkdir(parents=True)
    build = {"context": str(root / "images" / "front"),
             "additional_contexts": {"bpbuild": str(tmp_path / "elsewhere")}}
    model = {"services": {"front": {"build": build}}}
    with pytest.raises(regen.ComposeError, match="additional context bpbuild.*outside the repo root"):
        regen.project(model, root)
    build["additional_contexts"]["bpbuild"] = str(root / ".." / "elsewhere")
    with pytest.raises(regen.ComposeError, match="outside the repo root"):
        regen.project(model, root)
    build["additional_contexts"]["bpbuild"] = "docker-image://evil/img:latest"
    with pytest.raises(regen.ComposeError, match="not a path inside the repo root"):
        regen.project(model, root)
    build["additional_contexts"]["bpbuild"] = str(root / "build")
    assert regen.project(model, root)["services"]["front"]["build"] == {
        "context": "images/front", "additional_contexts": {"bpbuild": "build"}}


def test_regen_refuses_without_the_review_flag(tmp_path, monkeypatch, capsys):
    golden_copy = tmp_path / "golden"
    golden_copy.mkdir()
    for name in regen.GOLDENS:
        (golden_copy / name).write_text("{}\n")
    monkeypatch.setattr(regen, "HERE", golden_copy)
    assert regen.main([]) == 1
    out = capsys.readouterr()
    assert "refusing to write" in out.err
    assert "+++ b/tests/unit/golden/compose-commands.json" in out.out
    assert all((golden_copy / n).read_text() == "{}\n" for n in regen.GOLDENS)
    # No abbreviation: --i (or any prefix) is an argument error, never the review flag.
    for abbrev in (["--i"], ["--i-reviewed"], ["--i-reviewed-the-dif"]):
        with pytest.raises(SystemExit) as exc:
            regen.main(abbrev)
        assert exc.value.code == 2, abbrev
        assert all((golden_copy / n).read_text() == "{}\n" for n in regen.GOLDENS), abbrev
    assert regen.main(["--i-reviewed-the-diff"]) == 0
    assert all((golden_copy / n).read_text() == (GOLDEN_DIR / n).read_text() for n in regen.GOLDENS)


# --- near-variants the deny-list rules could miss; the golden must catch each -------

VALKEY_HEALTH = "ping | grep -qx PONG"
POSTGRES_HEALTH = "grep -qx 1\n"
FRONT_TEST = ("      # container's own job. /healthz stays the whole stack's answer.\n"
              '      test: ["CMD", "/opt/bp/bin/healthcheck"]')
# The x-python-service anchor's check (plan Revision 8), which every Python service inherits.
PY_TEST = ("    # Asks the gateway's one verdict (child, BP_SERVICE's data/check, relay probe).\n"
           '    test: ["CMD", "/opt/bp/bin/healthcheck"]')
QDRANT_GROUPS = '    group_add: ["7002"]\n'
VALKEY_USER = '    user: "999:1000"\n'
FRONT_BUILD = "      context: images/front\n"
FRONT_ARGS = ("      args: *build-args\n"
              "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-front\n")
FRONT_CONTEXTS = ("      context: images/front\n"
                  "      # build/check_arch.sh, the architecture guard every Dockerfile runs first.\n"
                  "      additional_contexts:\n        bpbuild: ./build\n")
EDGE = "  edge: {}\n"
NETWORKS_BLOCK = "\nnetworks:\n  edge: {}\n"
DEBUG_SERVICE = ("\n  debug:\n    image: alpine:3.22\n    profiles: [debug]\n    privileged: true\n"
                 "    pid: host\n    network_mode: host\n")
GOLDEN_MUTANTS = [
    ("or-subshell-true", VALKEY_HEALTH, VALKEY_HEALTH + " || (true)"),
    ("or-group-true", VALKEY_HEALTH, VALKEY_HEALTH + " || { true; }"),
    ("or-quoted-true", VALKEY_HEALTH, VALKEY_HEALTH + " || 'true'"),
    ("exit-quoted-0", PY_TEST, '    test: ["CMD-SHELL", "exit \'0\'"]'),
    ("set-plus-o-errexit", 'REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli',
     'set +o errexit; REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli'),
    ("cmd-echo-ok", FRONT_TEST, '      test: ["CMD", "echo", "ok"]'),
    ("semicolon-echo-ok", POSTGRES_HEALTH, "grep -qx 1; echo ok\n"),
    ("newline-trailing-true", FRONT_TEST, '      test: ["CMD-SHELL", "/opt/bp/bin/healthcheck\\ntrue"]'),
    ("valkey-cli-a-literal", 'REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli',
     "valkey-cli -a hunter2hunter2"),
    ("pass-flag", VALKEY_USER, VALKEY_USER + '    command: ["--pass", "hunter2hunter2"]\n'),
    ("token-file-value", QDRANT_GROUPS, QDRANT_GROUPS + '    command: ["--token-file-value=hunter2"]\n'),
    ("auth-header", QDRANT_GROUPS, QDRANT_GROUPS + '    command: ["--auth-header=hunter2"]\n'),
    ("split-flag-in-healthcheck", PY_TEST,
     '    test: ["CMD", "/opt/bp/bin/healthcheck", "--token", "hunter2hunter2"]'),
    # Fields the first projection reduced to a key name, or left out of the model.
    ("build-dockerfile", FRONT_BUILD, FRONT_BUILD + "      dockerfile: Dockerfile.evil\n"),
    # Task 8.2 (decision 10): every own image now has one build argument, BP_VERSION, so
    # the mutant adds a second one to it instead of a first args: key (a second args: key
    # in the same block is a YAML error, not a mutant).
    ("build-args", FRONT_ARGS, FRONT_ARGS.replace("*build-args",
                                                  "{BP_VERSION: 0.0.0-dev, BASE: evil/img}")),
    ("build-privileged", FRONT_BUILD, FRONT_BUILD + "      privileged: true\n"),
    ("build-additional-context-repointed", FRONT_CONTEXTS,
     FRONT_CONTEXTS.replace("bpbuild: ./build", "bpbuild: ./tests")),
    ("build-bphome-context-repointed", "        bphome: ./home\n", "        bphome: ./tests\n"),
    ("network-driver-opts", EDGE,
     '  edge: {driver_opts: {com.docker.network.bridge.host_binding_ipv4: "0.0.0.0"}}\n'),
    ("network-external", EDGE, "  edge: {external: true}\n"),
    ("profiled-privileged-service", NETWORKS_BLOCK, DEBUG_SERVICE + NETWORKS_BLOCK),
    ("healthcheck-start-interval", FRONT_TEST, FRONT_TEST + "\n      start_interval: 1h"),
]


def mutant_root(tmp_path: Path, old: str, new: str) -> Path:
    """A scratch copy of compose.yaml and compose.test.yaml with one mutation."""
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(old) == 1, f"mutation anchor not unique in compose.yaml: {old!r}"
    (tmp_path / "compose.yaml").write_text(text.replace(old, new))
    (tmp_path / "compose.test.yaml").write_text((REPO_ROOT / "compose.test.yaml").read_text())
    return tmp_path


def test_unmodified_copy_matches_golden(tmp_path):
    root = mutant_root(tmp_path, "name: bulletproofsoftware\n", "name: bulletproofsoftware\n")
    for golden_name, files in regen.GOLDENS.items():
        assert check(golden_name, files, root) == ""


@pytest.mark.parametrize("old, new", [m[1:] for m in GOLDEN_MUTANTS], ids=[m[0] for m in GOLDEN_MUTANTS])
def test_golden_kills_mutant(tmp_path, old, new):
    root = mutant_root(tmp_path, old, new)
    for golden_name, files in regen.GOLDENS.items():
        assert check(golden_name, files, root) != "", golden_name
