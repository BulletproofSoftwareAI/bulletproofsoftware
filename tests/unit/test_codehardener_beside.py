"""F2: Code Hardener beside the BPS stack, offline (owner ruling 2026-11-30, "Own stack,
auto-joined").

codehardener/codehardener.bps.yaml goes on top of Code Hardener 0.2.2's own docker-compose.yml
(its source release); codehardener/codehardener-setup.sh downloads that release, writes its
.env and runs both with the migrations and the pairing. Here, without Docker: the override's
promises (no host port, the backend on BPS's agent network as `codehardener`, the scanner and
backend reading BPS's work volume read-only, the external names follow BP_PROJECT, pair on
BPS's init image with the least it needs), the terminal's settings that point at it, and the
setup script's refusals before it touches anything.
tests/container/test_codehardener.py runs both stacks.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERRIDE = REPO_ROOT / "codehardener/codehardener.bps.yaml"
SETUP = REPO_ROOT / "codehardener/codehardener-setup.sh"
MANAGED = REPO_ROOT / "images/workspace/rootfs/etc/claude-code/managed-settings.json"


# The parts of Code Hardener 0.2.2's docker-compose.yml (its source release) that the override
# changes, as they are there: the ports, the code mounts, the networks, init's entrypoint.
CH_BASE = textwrap.dedent("""\
    services:
      postgres:
        image: postgres:16-alpine
        ports: ["${BIND_ADDR:-127.0.0.1}:${DB_PORT:-5432}:5432"]
        networks: [codehardener]
      redis:
        image: redis:7-alpine
        ports: ["${BIND_ADDR:-127.0.0.1}:${REDIS_PORT:-6379}:6379"]
        networks: [codehardener]
      backend:
        image: ghcr.io/bulletproofsoftwareai/codehardener-backend:0.2.2
        ports: ["${BIND_ADDR:-127.0.0.1}:${BACKEND_PORT:-4000}:4000"]
        volumes: [signing_keys:/data/keys, "${LOCAL_CODE_DIR:-~/Code}:/repos"]
        networks: [codehardener]
        healthcheck: {test: ["CMD-SHELL", "true"]}
      scanner:
        image: ghcr.io/bulletproofsoftwareai/codehardener-scanner:0.2.2
        volumes: [scan_results:/scan-results, "${LOCAL_CODE_DIR:-~/Code}:/host-code:ro"]
        networks: [codehardener, llm_runner, repo_code]
      init:
        image: postgres:16-alpine
        entrypoint: ["/bin/sh", "/app/scripts/init-all.sh"]
        networks: [codehardener]
    networks:
      codehardener: {driver: bridge}
      llm_runner: {driver: bridge}
      repo_code: {driver: bridge, internal: true}
    volumes:
      signing_keys: {}
      scan_results: {}
    """)


@pytest.fixture(scope="module")
def cfg(tmp_path_factory) -> dict:
    """The override on the stand-in base, as compose renders it for BP_PROJECT=bpx."""
    d = tmp_path_factory.mktemp("ch")
    (d / "docker-compose.yml").write_text(CH_BASE)
    # As test_compose_config's calls: the caller's environment without BP_* or COMPOSE_* (HOME
    # stays, where the compose plugin is), then this call's own.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BP_", "COMPOSE_"))}
    env.update({"BP_PROJECT": "bpx", "BP_INIT_IMAGE": "init@sha256:" + "0" * 64})
    proc = subprocess.run(["docker", "compose", "-p", "bpx-codehardener", "-f",
                           "docker-compose.yml", "-f", str(OVERRIDE), "config", "--format",
                           "json"], cwd=d, env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_nothing_of_code_hardener_listens_on_the_host(cfg):
    for name, svc in cfg["services"].items():
        assert not svc.get("ports"), name


def test_the_backend_is_codehardener_on_bps_agent_network(cfg):
    nets = cfg["services"]["backend"]["networks"]
    assert set(nets) == {"codehardener", "bp-agent"}
    assert nets["bp-agent"]["aliases"] == ["codehardener"]
    agent = cfg["networks"]["bp-agent"]
    assert (agent["name"], agent["external"]) == ("bpx_agent", True)
    assert set(cfg["services"]["pair"]["networks"]) == {"codehardener"}
    for name in ("postgres", "redis", "scanner"):
        assert set(cfg["services"][name]["networks"]) == {"codehardener"}, name


def test_code_hardener_has_no_way_out(cfg):
    # The owner's ruling, 2026-11-30, "No internet for CH": its own network is internal, and
    # every service joins only that and BPS's agent network (internal in compose.yaml), so
    # nothing a project names (a repository URL, a DAST target) can be fetched from outside.
    assert cfg["networks"]["codehardener"].get("internal") is True
    bps = json.loads(subprocess.run(
        ["docker", "compose", "-f", str(REPO_ROOT / "compose.yaml"), "config", "--format",
         "json", "--no-interpolate"], cwd=REPO_ROOT, capture_output=True, text=True,
        timeout=60, env={k: v for k, v in os.environ.items()
                         if not k.startswith(("BP_", "COMPOSE_"))}).stdout or "{}")
    assert bps["networks"]["agent"].get("internal") is True
    for name, svc in cfg["services"].items():
        assert set(svc["networks"]) <= {"codehardener", "bp-agent"}, name


def test_code_hardener_reads_bps_work_read_only(cfg):
    for service, target in (("backend", "/repos"), ("scanner", "/host-code")):
        mounts = [m for m in cfg["services"][service]["volumes"] if m["target"] == target]
        assert len(mounts) == 1, (service, mounts)
        assert mounts[0]["type"] == "volume" and mounts[0]["source"] == "bp-work"
        assert mounts[0]["read_only"] is True
        assert not any(m["type"] == "bind" for m in cfg["services"][service]["volumes"])
        # /work is 7400:7300 0750 (images/init/rootfs/opt/bp/etc/volume-owners): the work group
        # alone, the one docs-portal reads it through, and no other.
        assert cfg["services"][service]["group_add"] == ["7300"], service
    assert cfg["volumes"]["bp-work"] == {"name": "bpx_work", "external": True}
    assert cfg["volumes"]["bp-secrets"] == {"name": "bpx_secrets", "external": True}


def test_pair_runs_on_bps_init_image_with_the_least_it_needs(cfg):
    pair = cfg["services"]["pair"]
    assert pair["image"] == "init@sha256:" + "0" * 64
    assert pair["entrypoint"] == ["/usr/bin/python3", "-I", "/opt/bp/libexec/codehardener-pair"]
    assert pair["read_only"] is True and pair["cap_drop"] == ["ALL"]
    assert set(pair["cap_add"]) <= {"CHOWN", "DAC_OVERRIDE", "FOWNER"}
    assert "no-new-privileges:true" in pair["security_opt"]
    assert {m["target"]: m["source"] for m in pair["volumes"]} == {
        "/data/pair": "pair-state", "/secrets": "bp-secrets"}
    assert pair["depends_on"]["backend"]["condition"] == "service_healthy"


def test_init_applies_the_migrations_only(cfg):
    entry = cfg["services"]["init"]["entrypoint"]
    assert entry[:2] == ["/bin/sh", "-c"]
    assert "/app/migrations/*.sql" in entry[2] and "init-all.sh" not in entry[2]
    assert "n8n" not in entry[2] and "defectdojo" not in entry[2].lower()


def test_the_terminal_points_the_conductor_at_it():
    env = json.loads(MANAGED.read_text())["env"]
    assert env["CODEHARDENER_URL"] == "http://codehardener:4000"
    assert env["CODEHARDENER_CODE_DIR"] == "/work"
    assert "codehardener" in env["NO_PROXY"].split(",") and env["no_proxy"] == env["NO_PROXY"]
    assert "CODEHARDENER_API_KEY" not in env   # a secret: bp-login-shell exports it


def test_the_setup_script_pins_the_source_release():
    text = SETUP.read_text()
    assert 'CH_VERSION=0.2.2' in text
    assert ("CH_URL=\"https://github.com/BulletproofSoftwareAI/bulletproof-codehardener/archive/"
            "refs/tags/v${CH_VERSION}.tar.gz\"") in text
    assert "CH_SHA256=3da267b9fbc2bdd6022d5e6db498ac4f04b6ec6b2ccec5c353c7e92db24f347b" in text
    for host in ("bulletproofsoftware.ai", "bulletproofsoftware.tech", "platinumgoose",
                 "codehardener.com"):
        assert host not in text and host not in OVERRIDE.read_text()


def run_setup(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ["PATH"], "HOME": str(cwd)}
    return subprocess.run(["sh", str(SETUP), *args], cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=60)


def test_the_setup_script_refuses_before_touching_anything(tmp_path):
    proc = run_setup(tmp_path, "extra")
    assert proc.returncode == 1 and "takes no arguments" in proc.stderr
    proc = run_setup(tmp_path)
    assert proc.returncode == 1 and "no images.lock here" in proc.stderr
    (tmp_path / "images.lock").write_text("BP_VERSION=1\n")
    (tmp_path / "codehardener.bps.yaml").write_text("services: {}\n")
    proc = run_setup(tmp_path)
    assert proc.returncode == 1 and "names no BP_INIT_IMAGE" in proc.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == ["codehardener.bps.yaml", "images.lock"]


@pytest.mark.parametrize("umask", [0o022, 0o027, 0o077])
def test_the_source_tree_is_readable_by_its_containers_whatever_the_umask(tmp_path, umask):
    """Code Hardener's containers read the tree through bind mounts as their own users. Under
    release.sh's umask 077, on Linux, Postgres could not read its schema and every migration
    failed. A tree an earlier run left closed is opened again."""
    source = tmp_path / "src/ch/postgres"
    source.mkdir(parents=True)
    (source / "init.sql").write_text("select 1;\n")
    folder = tmp_path / "install"
    closed = folder / "codehardener-0.2.2/postgres"
    closed.mkdir(parents=True)
    (closed / "init.sql").write_text("old\n")
    for path, mode in ((source / "init.sql", 0o664), (source, 0o775), (source.parent, 0o775),
                       (closed / "init.sql", 0o600), (closed, 0o700), (closed.parent, 0o700)):
        path.chmod(mode)
    archive = folder / "codehardener-0.2.2.tar.gz"
    subprocess.run(["tar", "czf", str(archive), "-C", str(tmp_path / "src"), "ch"], check=True)
    (folder / "images.lock").write_text("BP_INIT_IMAGE=example.invalid/init:1\n")
    (folder / "codehardener.bps.yaml").write_text("services: {}\n")
    # The script as it is, but for the pinned checksum: this archive stands in for the release.
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    text, count = re.subn(r"(?m)^CH_SHA256=[0-9a-f]{64}$", f"CH_SHA256={digest}",
                          SETUP.read_text())
    assert count == 1
    script = tmp_path / "setup.sh"
    script.write_text(text)
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "docker").write_text("#!/bin/sh\nexit 0\n")
    (stub / "docker").chmod(0o755)
    proc = subprocess.run(["sh", str(script)], cwd=folder, capture_output=True, text=True,
                          timeout=60, umask=umask,
                          env={"PATH": f"{stub}:{os.environ['PATH']}", "HOME": str(tmp_path)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (closed / "init.sql").read_text() == "select 1;\n"
    assert [oct(p.stat().st_mode & 0o777) for p in (closed.parent, closed, closed / "init.sql")] \
        == ["0o755", "0o755", "0o644"]


def test_the_setup_script_is_posix_sh():
    proc = subprocess.run(["sh", "-n", str(SETUP)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
