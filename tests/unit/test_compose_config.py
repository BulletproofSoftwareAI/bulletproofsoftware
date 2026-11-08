"""Offline rules for compose.yaml and compose.test.yaml (design 3.6, plan Revision 3).

Every test reads the resolved model from `docker compose config --format json`,
which needs only the docker CLI: no daemon calls, no images, no network.
"""

from __future__ import annotations

import functools
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ETC = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
CONTAINER_TESTS = REPO_ROOT / "tests" / "container"

SERVICES = {"init", "postgres", "qdrant", "valkey", "python-services", "front"}
ONE_SHOT = {"init"}
STORES = {"postgres", "qdrant", "valkey"}
OWN_ROLES = {"init", "python-services", "front"}
OWN_IMAGE = "ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-{role}:{tag}"
VENDOR_IMAGES = {
    "postgres": "pgvector/pgvector:0.8.6-pg16-trixie@sha256:"
                "c8483555ce48101872f888c1df8a895ff689d6c7c7a5f7ac266475f9dfe89e0b",
    "qdrant": "qdrant/qdrant:v1.20.0-unprivileged@sha256:"
              "8c215051dc7bc15221b5f89c100a84a4b04d0dd8497fb73e6fa86fc948d1a41d",
    "valkey": "valkey/valkey:8.1.10-alpine3.24@sha256:"
              "081c2f5cb575efc901aa80ff9cdbd1ec6a301682fd35e1ebb4b0990a4a4a8507",
}
# Vendor users assumed until the images are pulled (compose.yaml "assumed:" lines).
VENDOR_USERS = {"postgres": "999:999", "qdrant": "1000:1000", "valkey": "999:1000"}
# Which secrets directory (secret-groups service) each container mounts.
SECRET_DIRS = {"postgres": "postgres", "qdrant": "qdrant", "valkey": "valkey",
               "python-services": "event-router"}
SECRETISH = re.compile(r"(PASS|PASSWORD|SECRET|TOKEN|KEY|AUTH|CREDENTIAL)", re.I)
SECRET_PATH = re.compile(r"/secrets/([a-z0-9][a-z0-9-]*)")


def _env(extra: dict[str, str] | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("BP_", "COMPOSE_"))}
    env.update(extra or {})
    return env


def run_config(*files: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    args = ["docker", "compose"]
    for f in files:
        args += ["-f", f]
    return subprocess.run([*args, "config", "--format", "json"], cwd=REPO_ROOT, env=_env(env),
                          capture_output=True, text=True, timeout=120)


@functools.cache
def _config(files: tuple[str, ...], env_items: tuple[tuple[str, str], ...]) -> dict:
    proc = run_config(*files, env=dict(env_items))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def config(*files: str, **env: str) -> dict:
    return _config(files or ("compose.yaml",), tuple(sorted(env.items())))


def base() -> dict:
    return config("compose.yaml")


def merged() -> dict:
    return config("compose.yaml", "compose.test.yaml")


def services(cfg: dict) -> dict[str, dict]:
    return cfg["services"]


def long_running(cfg: dict) -> dict[str, dict]:
    return {n: s for n, s in services(cfg).items() if n not in ONE_SHOT}


def read_table(name: str) -> list[list[str]]:
    rows = []
    for line in (ETC / name).read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            rows.append(line.split())
    return rows


def strings_of(spec: dict) -> list[str]:
    """Every string a container sees at start: environment, entrypoint, command, healthcheck, labels."""
    out: list[str] = []
    env = spec.get("environment") or {}
    out += [f"{k}={v}" for k, v in env.items()]
    for key in ("entrypoint", "command"):
        val = spec.get(key) or []
        out += [val] if isinstance(val, str) else list(val)
    out += list((spec.get("healthcheck") or {}).get("test") or [])
    out += [f"{k}={v}" for k, v in (spec.get("labels") or {}).items()]
    return out


# --- shape ---------------------------------------------------------------------------


def test_project_and_services():
    cfg = base()
    assert cfg["name"] == "bulletproofsoftware"
    assert set(services(cfg)) == SERVICES
    assert set(services(merged())) == SERVICES


@pytest.mark.parametrize("prefix", [None, "bp-test-0123456789ab"])
def test_container_names_follow_the_prefix(prefix):
    cfg = config("compose.yaml", "compose.test.yaml",
                 **({"BP_NAME_PREFIX": prefix} if prefix else {}))
    want = prefix or "bulletproofsoftware"
    for name, spec in services(cfg).items():
        assert spec["container_name"] == f"{want}-{name}"


# --- ports ---------------------------------------------------------------------------


def test_only_front_published_config():
    for name, spec in services(base()).items():
        if name != "front":
            assert not spec.get("ports"), f"{name} publishes a port"
    ports = services(base())["front"]["ports"]
    assert [(p["host_ip"], str(p["published"]), p["target"], p.get("protocol", "tcp"))
            for p in ports] == [("127.0.0.1", "8080", 8080, "tcp")]


def test_front_port_override_stays_on_loopback():
    ports = services(config("compose.yaml", BP_FRONT_PORT="9000"))["front"]["ports"]
    assert [(p["host_ip"], str(p["published"])) for p in ports] == [("127.0.0.1", "9000")]


@pytest.mark.parametrize("value", ["0.0.0.0:80", "80:80", "abc", "127.0.0.1:80"])
def test_front_port_cannot_change_the_address(value):
    proc = run_config("compose.yaml", env={"BP_FRONT_PORT": value})
    assert proc.returncode != 0, proc.stdout


def test_test_override_gives_one_random_loopback_port():
    for name, spec in services(merged()).items():
        if name != "front":
            assert not spec.get("ports"), f"{name} publishes a port"
    ports = services(merged())["front"]["ports"]
    assert len(ports) == 1
    assert ports[0]["host_ip"] == "127.0.0.1"
    assert ports[0]["target"] == 8080
    assert not ports[0].get("published")


def test_test_override_never_pulls_own_images():
    for role in OWN_ROLES:
        assert services(merged())[role].get("pull_policy") == "never", role
    for store in STORES:
        assert services(merged())[store].get("pull_policy") in (None, "missing"), store


# --- hardening -----------------------------------------------------------------------


@pytest.mark.parametrize("files", [("compose.yaml",), ("compose.yaml", "compose.test.yaml")])
def test_every_service_is_hardened(files):
    for name, spec in services(config(*files)).items():
        assert not spec.get("privileged"), name
        assert not spec.get("cap_add"), name
        assert not spec.get("devices"), name
        assert not spec.get("env_file"), name
        assert spec.get("cap_drop") == ["ALL"], name
        assert spec.get("security_opt") == ["no-new-privileges:true"], name
        assert spec.get("read_only") is True, name
        for key in ("network_mode", "pid", "ipc", "uts", "userns_mode", "cgroup"):
            assert spec.get(key) in (None, "none") if key == "network_mode" else \
                spec.get(key) in (None, ""), (name, key)
        user = spec.get("user", "")
        assert re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", user), (name, user)


@pytest.mark.parametrize("files", [("compose.yaml",), ("compose.yaml", "compose.test.yaml")])
def test_no_host_mounts_or_docker_socket(files):
    for name, spec in services(config(*files)).items():
        for vol in spec.get("volumes") or []:
            assert vol["type"] in ("volume", "tmpfs"), (name, vol)
            assert "docker.sock" not in json.dumps(vol), name
        assert "docker.sock" not in json.dumps(spec), name


def test_vendor_users_are_pinned():
    for store, user in VENDOR_USERS.items():
        assert services(base())[store]["user"] == user


def test_assumed_vendor_facts_name_real_container_tests():
    text = (REPO_ROOT / "compose.yaml").read_text()
    blocks = re.findall(r"# assumed:(.*?)verified by\s*#?\s*(test_[a-z0-9_]+)", text, re.S)
    assert len(blocks) >= 8, blocks
    defined = set()
    for path in CONTAINER_TESTS.glob("test_*.py"):
        defined |= set(re.findall(r"^def (test_[a-z0-9_]+)", path.read_text(), re.M))
    missing = sorted({name for _, name in blocks} - defined)
    assert not missing, f"compose.yaml names container tests that do not exist: {missing}"


# --- health --------------------------------------------------------------------------


PORT_ONLY = re.compile(r"\bpg_isready\b|\bnc\b|\bnetcat\b|-z\b")


def health_cmd(spec: dict) -> str:
    test = (spec.get("healthcheck") or {}).get("test") or []
    assert test and test[0] in ("CMD", "CMD-SHELL"), test
    return " ".join(test[1:])


def test_every_long_running_service_has_a_functional_healthcheck():
    for name, spec in long_running(base()).items():
        cmd = health_cmd(spec)
        assert not PORT_ONLY.search(cmd), (name, cmd)
    for name in ONE_SHOT:
        assert not services(base())[name].get("healthcheck", {}).get("test"), name


def test_store_healthchecks_authenticate_with_their_own_secret():
    cfg = base()
    pg = health_cmd(services(cfg)["postgres"])
    assert "/secrets/postgres/superuser" in pg and "-h 127.0.0.1" in pg
    assert "-U postgres" in pg and "SELECT 1" in pg
    qd = health_cmd(services(cfg)["qdrant"])
    assert "/secrets/qdrant/api-key" in qd and "GET /collections" in qd and " 200 " in qd
    assert "api-key:" in qd
    vk = health_cmd(services(cfg)["valkey"])
    assert "/secrets/valkey/password" in vk and "REDISCLI_AUTH=" in vk
    assert "ping" in vk and "PONG" in vk


def test_own_images_use_the_in_image_check():
    for role in ("python-services", "front"):
        assert services(base())[role]["healthcheck"]["test"] == ["CMD", "/opt/bp/bin/healthcheck"]


# --- networks ------------------------------------------------------------------------


def test_stores_only_on_internal_network():
    """Supersedes Task 1.3's test_internal_ports_loopback_only (plan Revision 3)."""
    cfg = base()
    assert cfg["networks"]["internal"].get("internal") is True
    assert not cfg["networks"]["edge"].get("internal")
    for name, spec in services(cfg).items():
        nets = set(spec.get("networks") or {})
        if name == "front":
            assert nets == {"edge", "internal"}
        elif name in ONE_SHOT:
            assert spec.get("network_mode") == "none" and not nets
        else:
            assert nets == {"internal"}, (name, nets)


def test_stores_not_reachable_from_host_config():
    for store in STORES:
        spec = services(merged())[store]
        assert not spec.get("ports") and not spec.get("expose"), store
        assert set(spec["networks"]) == {"internal"}, store


# --- secrets -------------------------------------------------------------------------


def secret_mounts(spec: dict) -> list[dict]:
    return [v for v in spec.get("volumes") or [] if v.get("source") == "secrets"]


def test_secret_groups_file():
    rows = read_table("secret-groups")
    assert all(len(r) == 2 and r[1].isdigit() for r in rows), rows
    groups = {svc: gid for svc, gid in rows}
    assert len(groups) == len(rows)
    assert set(groups) == set(SECRET_DIRS.values())
    assert len(set(groups.values())) == len(groups)


def test_init_mounts_secrets_read_write_and_others_read_only_subpaths():
    cfg = base()
    init = secret_mounts(services(cfg)["init"])
    assert len(init) == 1 and init[0]["target"] == "/secrets"
    assert not init[0].get("read_only") and not (init[0].get("volume") or {}).get("subpath")
    for name, spec in services(cfg).items():
        if name == "init":
            continue
        mounts = secret_mounts(spec)
        if name not in SECRET_DIRS:
            assert mounts == [], name
            continue
        own = SECRET_DIRS[name]
        assert [(m["target"], m.get("read_only"), (m.get("volume") or {}).get("subpath"))
                for m in mounts] == [(f"/secrets/{own}", True, own)], name


def test_secret_groups_reach_only_their_owner_and_init():
    groups = dict(read_table("secret-groups"))
    cfg = base()
    init_groups = set(services(cfg)["init"].get("group_add") or [])
    assert init_groups == set(groups.values())
    for name, spec in services(cfg).items():
        if name == "init":
            continue
        added = set(spec.get("group_add") or [])
        primary = spec["user"].split(":")[1]
        want = {groups[SECRET_DIRS[name]]} if name in SECRET_DIRS else set()
        assert added == want, name
        assert primary not in set(groups.values()), name


def test_no_secret_value_in_env_argv_or_labels():
    for name, spec in services(base()).items():
        own = SECRET_DIRS.get(name)
        for key, val in (spec.get("environment") or {}).items():
            if SECRETISH.search(key):
                assert key.endswith("_FILE"), (name, key)
                assert own and str(val).startswith(f"/secrets/{own}/"), (name, key, val)
        for text in strings_of(spec):
            for svc in SECRET_PATH.findall(text):
                assert svc == own, (name, text)
        assert not spec.get("labels"), name
        assert not spec.get("secrets"), name


def test_secret_files_are_read_through_files_only():
    env = services(base())["postgres"]["environment"]
    assert env["POSTGRES_PASSWORD_FILE"] == "/secrets/postgres/superuser"
    assert "POSTGRES_PASSWORD" not in env
    for store, path in (("qdrant", "/run/qdrant/config.yaml"), ("valkey", "/run/valkey/valkey.conf")):
        script = " ".join(services(base())[store]["entrypoint"])
        assert "umask 077" in script and f"> {path}" in script, store
        assert path.rsplit("/", 1)[0] in services(base())[store]["tmpfs"], store


# --- volumes and ownership -----------------------------------------------------------


def test_init_mounts_every_volume_and_only_secrets_writable():
    cfg = base()
    mounts = {v["source"]: v for v in services(cfg)["init"]["volumes"] if v["type"] == "volume"}
    assert set(mounts) == set(cfg["volumes"])
    for name, vol in mounts.items():
        assert bool(vol.get("read_only")) is (name != "secrets"), name


def test_volume_mounts_file_matches_init():
    targets = {v["target"] for v in services(base())["init"]["volumes"] if v["type"] == "volume"}
    listed = [r[0] for r in read_table("volume-mounts")]
    assert len(listed) == len(set(listed))
    assert set(listed) == targets


def test_volume_owners_match_each_writer():
    cfg = base()
    rows = read_table("volume-owners")
    assert all(len(r) == 4 for r in rows), rows
    owners = {vol: (uid, gid, mode) for vol, uid, gid, mode in rows}
    assert set(owners) == set(cfg["volumes"])
    for vol, (uid, gid, mode) in owners.items():
        assert re.fullmatch(r"0[0-7]{3}", mode), (vol, mode)
        assert int(mode, 8) & 0o007 == 0, f"{vol} is world-accessible"
        writers = [n for n, s in services(cfg).items()
                   if any(v.get("source") == vol and not v.get("read_only")
                          for v in s.get("volumes") or [])]
        assert len(writers) == 1, (vol, writers)
        assert services(cfg)[writers[0]]["user"] == f"{uid}:{gid}", (vol, writers[0])
    assert owners["postgres-data"][2] == "0700", "initdb needs PGDATA at 0700"


# --- order and images ----------------------------------------------------------------


def test_dependencies():
    cfg = base()
    for name, spec in services(cfg).items():
        deps = spec.get("depends_on") or {}
        if name == "init":
            assert not deps
            continue
        assert deps["init"]["condition"] == "service_completed_successfully", name
    py = services(cfg)["python-services"]["depends_on"]
    assert {s: py[s]["condition"] for s in STORES} == {s: "service_healthy" for s in STORES}
    assert services(cfg)["front"]["depends_on"]["python-services"]["condition"] == "service_healthy"
    assert services(cfg)["init"]["restart"] == "no"
    for name in long_running(cfg):
        assert services(cfg)[name]["restart"] == "unless-stopped", name


def test_vendor_images_are_digest_pinned():
    for store, ref in VENDOR_IMAGES.items():
        spec = services(base())[store]
        assert spec["image"] == ref
        assert "build" not in spec, store


@pytest.mark.parametrize("tag", [None, "rc1"])
def test_own_images_have_build_contexts_and_tags(tag):
    cfg = config("compose.yaml", **({"BP_TAG": tag} if tag else {}))
    for role in OWN_ROLES:
        spec = services(cfg)[role]
        assert spec["image"] == OWN_IMAGE.format(role=role, tag=tag or "dev")
        assert Path(spec["build"]["context"]) == REPO_ROOT / "images" / role
    for name, spec in services(cfg).items():
        assert "@sha256:" in spec["image"] or name in OWN_ROLES, name
