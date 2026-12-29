"""compose.delegation.yaml (plan task G5): the owner's switch that lets memory hand tasks to other
agents through a2a-gateway, offline.

From `docker compose config --format json` (no daemon calls, no images):
- a default install (compose.yaml, with or without compose.test.yaml) mounts the directory
  memory-delegation into no container but init, gives its group to no service, and a2a-gateway's
  relay does not admit memory;
- with the override, memory gets that one directory, read-only, and its group, and a2a-gateway's
  relay admits memory too; every other key of every service, and the networks and volumes, are
  what compose.yaml alone gives;
- the negative controls: variants of the override each fail the guard.
The launcher's side (the setting only with the directory mounted) is in
tests/unit/test_memory_runtime.py; the whole way in tests/container/test_memory_delegation.py.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_compose_config import DEV_ENV, REPO_ROOT, config, profiled, read_table, run_config, services  # noqa: E402

OVERRIDE = "compose.delegation.yaml"
DIRECTORY = "memory-delegation"
TARGET = f"/secrets/{DIRECTORY}"
SETTING = "BPM_A2A_OVER_HTTP"
MOUNT = {"type": "volume", "source": "secrets", "target": TARGET, "read_only": True,
         "volume": {"subpath": DIRECTORY}}
FILES = (("compose.yaml",), ("compose.yaml", "compose.test.yaml"))
# The three containers that write the whole secrets volume, and so hold every group.
WRITERS = {"init", "pre-init", "restore-init"}


def gid() -> str:
    return dict(read_table("secret-groups"))[DIRECTORY]


def with_override(override: str | Path, base_files=("compose.yaml",)) -> dict:
    proc = run_config(*base_files, str(override), env_file=REPO_ROOT / DEV_ENV)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def switch_violations(cfg: dict, base: dict) -> list[str]:
    """``cfg`` (compose.yaml + the override) is ``base`` (compose.yaml alone) plus memory's one
    directory and group, and memory's name on a2a-gateway's list, and nothing else."""
    expected = copy.deepcopy(base)
    memory, gateway = (expected["services"][n] for n in ("memory", "a2a-gateway"))
    memory["volumes"].append(MOUNT)
    memory["group_add"].append(gid())
    gateway["environment"]["BP_GATEWAY_ALLOW"] += ",memory"
    out = [f"the stack's {key} changed" for key in ("networks", "volumes", "secrets", "configs")
           if cfg.get(key) != expected.get(key)]
    if set(services(cfg)) != set(services(expected)):
        out.append(f"services changed: {sorted(set(services(cfg)) ^ set(services(expected)))}")
    for name, want in services(expected).items():
        got = services(cfg).get(name, {})
        changed = sorted(k for k in set(got) | set(want) if got.get(k) != want.get(k))
        if changed:
            out.append(f"{name} differs in {changed}")
    return out


@pytest.mark.parametrize("files", FILES)
def test_a_default_install_gives_no_container_the_means_to_delegate(files):
    for name, spec in services(config(*files)).items():
        assert not [v for v in spec.get("volumes") or [] if DIRECTORY in json.dumps(v)], name
        assert gid() not in (spec.get("group_add") or []) or name in WRITERS, name
        assert SETTING not in json.dumps(spec), name
    allow = services(config(*files))["a2a-gateway"]["environment"]["BP_GATEWAY_ALLOW"]
    assert allow == "front,bphome"


def test_no_one_shot_of_a_profile_gets_the_delegation_group_or_directory():
    """The tools and upgrade profiles too: some of their one-shots mount the whole secrets
    volume, so the group alone would let them read the two files."""
    every = services(profiled())
    assert {"doctor", "backup"} <= set(every)
    for name, spec in every.items():
        assert not [v for v in spec.get("volumes") or [] if DIRECTORY in json.dumps(v)], name
        assert gid() not in (spec.get("group_add") or []) or name in WRITERS, name


def test_the_two_delegation_secrets_are_in_a_directory_of_their_own():
    """The agent key's seed and the copy of the gateway's API key: not in /secrets/memory, which
    memory always mounts. The seed is copied nowhere, the API key to this directory alone."""
    assert [r for r in read_table("secrets") if r[0] == DIRECTORY] == [[DIRECTORY, "agent-seed"]]
    shared = read_table("shared-secrets")
    assert [r for r in shared if DIRECTORY in r] == [["a2a-gateway", "api-key", DIRECTORY]]
    assert [r for r in shared if r[:2] == ["a2a-gateway", "api-key"]] == [
        ["a2a-gateway", "api-key", DIRECTORY]]


@pytest.mark.parametrize("files", FILES)
def test_the_override_gives_memory_its_directory_and_its_way_in_and_nothing_else(files):
    assert switch_violations(with_override(OVERRIDE, files), config(*files)) == []


# --- negative controls: each variant of the override fails the guard ----------------------


MOUNT_LINE = ("      - {type: volume, source: secrets, target: /secrets/memory-delegation, "
              "read_only: true, volume: {subpath: memory-delegation}}\n")
ALLOW = 'BP_GATEWAY_ALLOW: "front,bphome,memory"'
MUTANTS = [
    ("writable", "read_only: true", "read_only: false"),
    ("the-whole-secrets-volume", ", volume: {subpath: memory-delegation}", ""),
    ("the-gateways-own-directory", "subpath: memory-delegation", "subpath: a2a-gateway"),
    ("another-target", "target: /secrets/memory-delegation", "target: /secrets/other"),
    ("another-service", "  memory:\n", "  memory-mcp:\n"),
    ("no-mount", "    volumes:\n" + MOUNT_LINE, ""),
    ("another-group", 'group_add: ["7025"]', 'group_add: ["7008"]'),
    ("admits-the-terminals-server", ALLOW, 'BP_GATEWAY_ALLOW: "front,bphome,memory,memory-mcp"'),
    ("drops-the-home-app", ALLOW, 'BP_GATEWAY_ALLOW: "front,memory"'),
    ("the-setting-in-compose", "  memory:\n",
     '  memory:\n    environment: {BPM_A2A_OVER_HTTP: "true"}\n'),
    ("a-published-port", "  memory:\n", '  memory:\n    ports: ["127.0.0.1:5681:8180"]\n'),
]


@pytest.mark.parametrize("old, new", [m[1:] for m in MUTANTS], ids=[m[0] for m in MUTANTS])
def test_the_guard_kills_mutant(tmp_path, old, new):
    text = (REPO_ROOT / OVERRIDE).read_text()
    assert text.count(old) == 1, f"mutation anchor not unique in {OVERRIDE}: {old!r}"
    mutated = tmp_path / OVERRIDE
    mutated.write_text(text.replace(old, new))
    assert switch_violations(with_override(mutated), config("compose.yaml")) != []


def test_the_guard_passes_an_unmodified_copy(tmp_path):
    copied = tmp_path / OVERRIDE
    copied.write_text((REPO_ROOT / OVERRIDE).read_text())
    assert switch_violations(with_override(copied), config("compose.yaml")) == []
