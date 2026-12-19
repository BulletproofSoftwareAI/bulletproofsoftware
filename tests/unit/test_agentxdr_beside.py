"""C5.3: AgentXDR beside the BPS stack, reachable by the home app's AgentXDR light, offline.

AgentXDR runs as its own compose project from the compose.yaml its release's install.sh writes
into AGENTXDR_HOME (the picker's {dir}/run). When the dashboard is installed, the picker also
writes agentxdr/agentxdr.bps.yaml there as compose.override.yaml, which a plain `docker compose
up -d` in that folder merges unasked. Here, without Docker containers (compose config only):

  - the stack has a network of its own for this, `xdr`: internal (no way out), and only the
    home app (bphome) is on it, never the terminal, which is on `agent`;
  - the overlay joins AgentXDR's one service to that network as `agentxdr`, by the stack's
    external name (BP_PROJECT, as Code Hardener's overlay), keeps it on its own network (its
    host port and its way to its feeds stay as they were), and changes nothing else;
  - the overlay never names the `agent` network.
tests/install/test_bulletproof_install.py pins when the picker writes and removes the file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERLAY = REPO_ROOT / "agentxdr" / "agentxdr.bps.yaml"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_compose_config import config, services  # noqa: E402

# The compose.yaml AgentXDR 0.4.4's install.sh writes (bulletproof-agentxdr, install.sh), the
# parts the overlay meets: the one service, its host port, its data volume.
AGENTXDR_BASE = textwrap.dedent("""\
    name: agentxdr
    services:
      agentxdr:
        image: ghcr.io/bulletproofsoftwareai/bulletproof-agentxdr:${AGENTXDR_VERSION:-0.4.4}
        restart: unless-stopped
        ports:
          - "127.0.0.1:${AGENTXDR_PORT:-8701}:8701"
        volumes:
          - agentxdr-data:/data
        read_only: true
        cap_drop: [ALL]
        security_opt:
          - no-new-privileges:true
    volumes:
      agentxdr-data:
    """)


def render(folder: Path, *files: str, project: str | None = "bpx") -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BP_", "COMPOSE_"))}
    if project is not None:
        env["BP_PROJECT"] = project
    args = [a for f in files for a in ("-f", f)]
    proc = subprocess.run(["docker", "compose", *args, "config", "--format", "json"],
                          cwd=folder, env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def folder(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("agentxdr")
    (d / "compose.yaml").write_text(AGENTXDR_BASE)
    return d


def test_the_stack_has_an_internal_network_for_agentxdr_with_bphome_alone():
    cfg = config("compose.yaml")
    assert cfg["networks"]["xdr"]["internal"] is True
    on_it = sorted(name for name, svc in services(cfg).items() if "xdr" in (svc.get("networks")
                                                                            or {}))
    assert on_it == ["bphome"]
    # The untrusted terminal is not on it, and AgentXDR is not on the terminal's network.
    assert "xdr" not in services(cfg)["workspace"]["networks"]


def test_the_overlay_joins_agentxdr_to_the_stack_s_xdr_network_as_agentxdr(folder):
    plain = render(folder, "compose.yaml")
    (folder / "compose.override.yaml").write_text(OVERLAY.read_text())
    try:
        # A bare `docker compose config` merges compose.override.yaml unasked, as `up -d` does.
        merged = render(folder, "compose.yaml", "compose.override.yaml")
        unasked = subprocess.run(["docker", "compose", "config", "--format", "json"],
                                 cwd=folder, capture_output=True, text=True, timeout=60,
                                 env={**{k: v for k, v in os.environ.items()
                                         if not k.startswith(("BP_", "COMPOSE_"))},
                                      "BP_PROJECT": "bpx"})
        assert unasked.returncode == 0, unasked.stderr
        assert json.loads(unasked.stdout) == merged
    finally:
        (folder / "compose.override.yaml").unlink()
    svc = merged["services"]["agentxdr"]
    assert svc["networks"]["bp-xdr"]["aliases"] == ["agentxdr"]
    # Its own network stays: the host port and its way out to its feeds are as they were.
    assert set(svc["networks"]) == {"default", "bp-xdr"}
    assert svc["ports"] == plain["services"]["agentxdr"]["ports"]
    assert {k: v for k, v in merged["networks"]["bp-xdr"].items() if k != "ipam"} == {
        "name": "bpx_xdr", "external": True}
    # Nothing else of the service changes.
    rest = {k: v for k, v in svc.items() if k != "networks"}
    assert rest == {k: v for k, v in plain["services"]["agentxdr"].items() if k != "networks"}
    assert set(merged["services"]) == {"agentxdr"}


def test_the_external_name_follows_bp_project_with_the_stack_s_default(folder):
    (folder / "x.yaml").write_text(OVERLAY.read_text())
    try:
        cfg = render(folder, "compose.yaml", "x.yaml", project=None)
    finally:
        (folder / "x.yaml").unlink()
    stack_name = config("compose.yaml")["name"]
    assert cfg["networks"]["bp-xdr"]["name"] == f"{stack_name}_xdr"


def test_the_overlay_never_names_the_terminal_s_network():
    text = OVERLAY.read_text()
    body = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    assert "agent" not in body.replace("agentxdr", "")
    assert "_xdr" in body and "internal" not in body  # the stack owns the network's settings
