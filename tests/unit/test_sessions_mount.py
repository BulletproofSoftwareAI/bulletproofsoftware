"""compose.sessions.yaml (memory migration plan, gap 4): the opt-in, read-only mount of a folder
of Claude Code session files into memory-mcp, offline.

From `docker compose config --format json` (no daemon calls, no images):
- a default install (compose.yaml, with or without compose.test.yaml) mounts no host folder and
  sets SESSIONS_JSONL_DIR nowhere; no service has a /sessions mount;
- with the override and no folder named, compose stops and names BP_SESSIONS_DIR;
- with a folder named, memory-mcp gets exactly one more mount: that folder, a bind, at
  /sessions, read-only, never created on the host; every other key of every service, and the
  networks and volumes, are what compose.yaml alone gives;
- the negative controls: variants of the override (writable, read_only left out, another
  target, another service, a default folder, a setting in compose, a created host path, a
  second bind) each fail the guard.
The launcher's side (SESSIONS_JSONL_DIR and the three tools only with a read-only /sessions) is
in tests/unit/test_memory_mcp.py.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_compose_config import DEV_ENV, REPO_ROOT, config, run_config, services  # noqa: E402

OVERRIDE = "compose.sessions.yaml"
SERVICE = "memory-mcp"
TARGET = "/sessions"
SETTING = "SESSIONS_JSONL_DIR"
FILES = (("compose.yaml",), ("compose.yaml", "compose.test.yaml"))


def binds(cfg: dict) -> list[tuple[str, dict]]:
    return [(name, v) for name, spec in services(cfg).items()
            for v in spec.get("volumes") or [] if v.get("type") == "bind"]


def default_violations(cfg: dict) -> list[str]:
    out = [f"{name} binds {v.get('source')} at {v.get('target')}" for name, v in binds(cfg)]
    for name, spec in services(cfg).items():
        if any(v.get("target") == TARGET for v in spec.get("volumes") or []):
            out.append(f"{name} mounts {TARGET}")
        if SETTING in json.dumps(spec):
            out.append(f"{name} sets {SETTING}")
    return out


def sessions_violations(cfg: dict, base: dict, folder: str) -> list[str]:
    """``cfg`` (compose.yaml + the override) is ``base`` (compose.yaml alone) plus one
    read-only bind of ``folder`` at /sessions on memory-mcp, and nothing else."""
    out = []
    got = binds(cfg)
    want = [(SERVICE, {"type": "bind", "source": folder, "target": TARGET, "read_only": True,
                       "bind": {"create_host_path": False}})]
    if got != want:
        out.append(f"the host folders mounted are {got}, expected {want}")
    expected = copy.deepcopy(base)
    expected["services"][SERVICE].setdefault("volumes", []).append(want[0][1])
    for key in ("networks", "volumes", "secrets", "configs"):
        if cfg.get(key) != expected.get(key):
            out.append(f"the stack's {key} changed")
    if set(services(cfg)) != set(services(expected)):
        out.append(f"services changed: {sorted(set(services(cfg)) ^ set(services(expected)))}")
    for name, spec in services(cfg).items():
        if name in services(expected) and spec != services(expected)[name]:
            changed = sorted(k for k in set(spec) | set(services(expected)[name])
                             if spec.get(k) != services(expected)[name].get(k))
            out.append(f"{name} differs in {changed}")
        if SETTING in json.dumps(spec):
            out.append(f"{name} sets {SETTING} in compose (the launcher sets it)")
    return out


def with_override(override: str | Path, folder: str, base_files=("compose.yaml",)) -> dict:
    proc = run_config(*base_files, str(override), env={"BP_SESSIONS_DIR": folder},
                      env_file=REPO_ROOT / DEV_ENV)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def override_violations(override: str | Path, folder: str) -> list[str]:
    """The whole rule for one override file: with no folder named compose stops, and with
    ``folder`` named it adds the one read-only bind and nothing else."""
    out = []
    unset = run_config("compose.yaml", str(override), env_file=REPO_ROOT / DEV_ENV)
    if unset.returncode == 0:
        out.append("compose accepts the override with no folder named")
    return out + sessions_violations(with_override(override, folder), config("compose.yaml"),
                                     folder)


@pytest.mark.parametrize("files", FILES)
def test_a_default_install_mounts_no_session_folder(files):
    assert default_violations(config(*files)) == []


def test_the_override_without_a_folder_stops_compose():
    proc = run_config("compose.yaml", OVERRIDE)
    assert proc.returncode != 0, proc.stdout
    assert "BP_SESSIONS_DIR" in proc.stderr


@pytest.mark.parametrize("files", FILES)
def test_the_override_adds_one_read_only_bind_and_nothing_else(tmp_path, files):
    folder = str(tmp_path)
    assert sessions_violations(with_override(OVERRIDE, folder, files), config(*files),
                               folder) == []


# --- negative controls: each variant of the override fails the guard ----------------------


SOURCE = ("        source: ${BP_SESSIONS_DIR:?set BP_SESSIONS_DIR to the folder of Claude Code "
          "session files, for example $$HOME/.claude/projects}\n")
MUTANTS = [
    ("writable", "        read_only: true\n", "        read_only: false\n"),
    ("read-only-left-out", "        read_only: true\n", ""),
    ("another-target", "        target: /sessions\n", "        target: /home/sessions\n"),
    ("another-service", "  memory-mcp:\n", "  workspace:\n"),
    ("a-default-folder", SOURCE, "        source: ${BP_SESSIONS_DIR:-/}\n"),
    ("the-setting-in-compose", "  memory-mcp:\n",
     "  memory-mcp:\n    environment: {SESSIONS_JSONL_DIR: /sessions}\n"),
    ("creates-the-host-path", "          create_host_path: false\n",
     "          create_host_path: true\n"),
    ("a-second-bind", "          create_host_path: false\n",
     "          create_host_path: false\n      - {type: bind, source: /, target: /host, "
     "read_only: true}\n"),
    ("a-published-port", "  memory-mcp:\n", '  memory-mcp:\n    ports: ["127.0.0.1:5682:5682"]\n'),
]


@pytest.mark.parametrize("old, new", [m[1:] for m in MUTANTS], ids=[m[0] for m in MUTANTS])
def test_the_guard_kills_mutant(tmp_path, old, new):
    text = (REPO_ROOT / OVERRIDE).read_text()
    assert text.count(old) == 1, f"mutation anchor not unique in {OVERRIDE}: {old!r}"
    mutated = tmp_path / OVERRIDE
    mutated.write_text(text.replace(old, new))
    assert override_violations(mutated, str(tmp_path)) != []


def test_the_guard_passes_an_unmodified_copy(tmp_path):
    copied = tmp_path / OVERRIDE
    copied.write_text((REPO_ROOT / OVERRIDE).read_text())
    assert override_violations(copied, str(tmp_path)) == []
