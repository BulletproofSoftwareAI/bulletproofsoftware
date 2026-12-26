"""The version beside each light on the System view: what the service itself reports, or
"Version not measured". A gateway names the release its image was built as
(images/python-services/.../stack-gateway, "release"), Postgres names its own version at login,
AgentXDR in its health document; nothing is guessed.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import (FakePg, FakeServer, collect, home, home_app, http,  # noqa: E402,F401
                         run_round, secrets_dir)

from bphome import collector as collecting  # noqa: E402
from bphome import probes  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
GATEWAY = REPO_ROOT / "images/python-services/rootfs/opt/bp/libexec/stack-gateway"


@pytest.fixture(scope="module")
def gateway():
    loader = SourceFileLoader("stack_gateway_versions", str(GATEWAY))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    before, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        sys.modules[loader.name] = module
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


def answered(version) -> Result:
    return Result("green", "event-router: ok", version=version)


def versions_of(page: str) -> dict[str, str]:
    return dict(re.findall(r'<li class="light" data-light="([a-z0-9-]+)"(?:(?!</li>).)*?'
                           r'<span class="version">([^<]*)</span>', page, re.S))


# --- the page ----------------------------------------------------------------------------


def test_the_system_view_shows_each_reported_version_and_says_what_is_not_measured(home):
    client, collector, _, fakes = home
    fakes["event-router"].answer = {"event-router": answered("1.0.8")}
    fakes["postgres"].answer = {"postgres": Result("green", "postgres: ok", version="17.6")}
    fakes["agentxdr"].answer = {"agentxdr": Result("green", "agentxdr: ok", version="0.4.4")}
    run_round(collector)
    got = versions_of(client.get("/system").text)
    assert got["event-router"] == "Release 1.0.8" and got["postgres"] == "Version 17.6"
    assert got["agentxdr"] == "Version 0.4.4" and got["valkey"] == "Version not measured"
    # The overview's small lights stay as they were.
    assert 'class="version"' not in client.get("/").text


def test_a_light_that_is_not_live_shows_no_version(home):
    client, collector, clock, fakes = home
    fakes["event-router"].answer = {"event-router": answered("1.0.8")}
    assert versions_of(client.get("/system").text) == {}
    run_round(collector)
    clock.t += 31
    assert versions_of(client.get("/system").text) == {}


# --- what is kept ------------------------------------------------------------------------


@pytest.mark.parametrize("sent, kept", [
    ("1.0.8", "1.0.8"), ("v2.0.0-rc.1", "v2.0.0-rc.1"), ("17.6", "17.6"), (None, None),
    (17, None), ("", None), ("latest", None), ("1.0 <b>", None), ("1.0\n", None),
    ("1" * 60, None), (["1.0"], None)])
def test_only_a_short_plain_version_is_kept(secrets_dir, sent, kept):
    async def probe():
        return {"event-router": answered(sent)}
    source = Source("event-router", ("event-router",), probe)
    store = SecretStore(secrets_dir)
    collector = Collector([source], store)
    run_round(collector)
    assert collector.entries["event-router"].version == kept
    assert collector.entries["event-router"].state == "green"


def test_a_version_that_holds_a_credential_is_dropped():
    assert collecting.checked_version("1234567890123456", ["1234567890123456"]) is None


# --- the sources -------------------------------------------------------------------------


@pytest.mark.parametrize("more, version", [({"release": "1.0.8"}, "1.0.8"), ({}, None),
                                           ({"release": None}, None)])
def test_the_gateways_release_is_read_and_an_older_gateway_has_none(secrets_dir, more, version):
    body = json.dumps({"schema": "bp-service-health/1", **more, "services": [
        {"name": "event-router", "state": "green", "reason": "event-router: ok"}]})
    server = FakeServer(lambda d: http(200, body))
    store = SecretStore(secrets_dir)
    try:
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", server.port), store)
    finally:
        server.close()
    assert (r["event-router"].state, r["event-router"].version) == ("green", version)


@pytest.mark.parametrize("sent, version", [("17.6 (Debian 17.6-1.pgdg13+1)", "17.6"),
                                           ("18.1", "18.1"), (None, None), (17, None)])
def test_postgres_names_its_own_version_at_login(secrets_dir, monkeypatch, sent, version):
    import pg8000.native

    class Named(FakePg):
        parameter_statuses = {"server_version": sent}
    monkeypatch.setattr(pg8000.native, "Connection", Named)
    FakePg.calls, FakePg.behaviour, FakePg.rows = [], None, None
    store = SecretStore(secrets_dir)
    r = collect(probes.postgres_source(store, "db.invalid", 5432), store)["postgres"]
    assert (r.state, r.version) == ("green", version)


# --- the gateway -------------------------------------------------------------------------


@pytest.mark.parametrize("body, release", [
    (b"1.0.8\n", "1.0.8"), (b"1.1.0-dev", "1.1.0-dev"), (b"", None), (b"two words", None),
    (b"\xff\xfe", None), (b"1" * 500, None), (b'1.0"}', None)])
def test_the_gateway_reads_the_images_release_file(gateway, tmp_path, body, release):
    path = tmp_path / "version"
    path.write_bytes(body)
    assert gateway.read_release(str(path)) == release


def test_a_missing_release_file_is_no_release(gateway, tmp_path):
    assert gateway.read_release(str(tmp_path / "none")) is None
    assert gateway.read_release(str(tmp_path)) is None
    assert gateway.VERSION_FILE == "/opt/bp/etc/version"


@pytest.mark.parametrize("image", ["front", "node-services", "python-services", "workspace"])
def test_every_image_with_a_gateway_writes_the_file_the_gateway_reads(image):
    text = (REPO_ROOT / "images" / image / "Dockerfile").read_text()
    assert """printf '%s\\n' "$BP_VERSION" > /opt/bp/etc/version""" in text
    assert "chmod 0644 /opt/bp/etc/version" in text
