"""tests/container/compose_harness.py host_port_bindings: what test_stores_not_reachable_from_host
reads instead of `docker compose port` (whose text for an unpublished port changed to
"invalid IP:0" in Compose 5.1.3, the hosted amd64 run 46154179492). The shapes below are
`docker inspect` objects as Docker 29 writes them."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "container"))
from compose_harness import host_port_bindings  # noqa: E402


@pytest.mark.parametrize("inspect", [
    {},
    {"HostConfig": {"PortBindings": {}}, "NetworkSettings": {"Ports": {}}},
    {"HostConfig": {"PortBindings": None}, "NetworkSettings": {"Ports": None}},
    # An exposed port (the image's EXPOSE, or compose `expose:`) with no binding.
    {"HostConfig": {"PortBindings": {}}, "NetworkSettings": {"Ports": {"5432/tcp": None}}},
    {"HostConfig": {"PortBindings": {}}, "NetworkSettings": {"Ports": {"6379/tcp": []}}},
])
def test_an_unpublished_container_has_no_host_binding(inspect):
    assert host_port_bindings(inspect) == []


@pytest.mark.parametrize("inspect, want", [
    # `ports: ["127.0.0.1:5432:5432"]`, as requested and as in effect.
    ({"HostConfig": {"PortBindings": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]}},
      "NetworkSettings": {"Ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]}}},
     ["5432/tcp -> 127.0.0.1:5432", "5432/tcp -> 127.0.0.1:5432"]),
    # `ports: ["6333"]`: a random host port, requested with an empty HostPort.
    ({"HostConfig": {"PortBindings": {"6333/tcp": [{"HostIp": "", "HostPort": ""}]}}},
     ["6333/tcp -> :"]),
    # In effect only (a binding the request does not show still counts).
    ({"NetworkSettings": {"Ports": {"6379/tcp": None,
                                    "6380/tcp": [{"HostIp": "0.0.0.0", "HostPort": "49153"}]}}},
     ["6380/tcp -> 0.0.0.0:49153"]),
])
def test_a_published_port_is_found(inspect, want):
    assert host_port_bindings(inspect) == want
