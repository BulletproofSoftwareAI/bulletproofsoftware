"""Offline rules for compose.yaml and compose.test.yaml (design 3.6, plan Revision 3).

Every test reads the resolved model from `docker compose config --format json`,
which needs only the docker CLI: no daemon calls, no images, no network.
"""

from __future__ import annotations

import ast
import functools
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ETC = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
CONTAINER_TESTS = REPO_ROOT / "tests" / "container"
# The -python-services image's services (plan Revision 8, calls 1 and 2).
PY_ROOTFS = REPO_ROOT / "images" / "python-services" / "rootfs"
PY_SERVICES = PY_ROOTFS / "opt" / "bp" / "services"
# The -node-services image's services and one-shots (Task 2.2, M4 and M6).
NODE_ROOTFS = REPO_ROOT / "images" / "node-services" / "rootfs"
NODE_SERVICES = NODE_ROOTFS / "opt" / "bp" / "services"
# Where each gateway role image keeps its services (/opt/bp/services/<svc>/run).
SERVICE_TREES = {"python-services": PY_SERVICES, "node-services": NODE_SERVICES}

# firststart (Task 2.1, spec call 1): the second one-shot, on the init image, running the
# store steps (init stores).
# Plan Revision 8: one container per service; python-services became event-router (call 9).
# Task 2.7 added a2a-gateway's container, Task 2.5 metrics-engine's, Task 2.10
# docs-portal's, Task 2.8 runtime-security's, Task 2.3 compliance's (step B).
# Task 2.2 (M4, M6) added memory's governance HTTP and its store setup, memory-setup, a
# one-shot; both run the -node-services role image, which memory builds. Slice B (M8) added
# memory's dashboard, memory-dashboard, on the -python-services image.
# Milestone 3, slice S1: the front door is two containers, front (Caddy alone) and bphome
# (the home app, a -python-services service).
# Task 4.10 added egress, the workspace's one way out (spec M4, open call 7, option a). Task 4.1
# (M4 slice S3) added claude-install, the Claude Code installer: a one-shot of the -workspace
# image (open call N2, option a). M4 slice S8 (open call N1, option a): the project-state
# exporter left the service named workspace for its own, project-state, under stack-gateway.
# M4 slice S9 (Task 4.4): workspace is the browser terminal, bp under stack-gateway. Task 4.3
# follow-up (Marc's ruling (6), 2026-11-20): judge-dir, the one-shot that makes bphome-data's
# judge/ on an older volume.
# Task 8.1 review 1, finding 1: pre-init, init's twin (`init early`), which the two stores
# wait for, so that init can wait for the backup before an upgrade.
SERVICES = {"init", "pre-init", "firststart", "postgres", "qdrant", "valkey", "event-router",
            "a2a-gateway", "project-state", "runtime-security", "metrics-engine", "compliance",
            "docs-portal", "memory", "memory-setup", "memory-dashboard", "memory-mcp",
            "ollama-relay", "bphome", "front", "egress", "claude-install", "workspace",
            "judge-dir",
            # The AAB release (v1.0.4): the agent authorization broker, in its own container.
            "authz-broker",
            # G6: the converter of a2a-gateway's page-read route, the component's own image.
            "markdown-for-agents",
            # v1.0.8: the record of measured token use, and the one-shot that makes its tables.
            "agent-economics", "economics-setup"}
ONE_SHOT = {"init", "pre-init", "firststart", "memory-setup", "claude-install", "judge-dir",
            "economics-setup"}
# init and its twin pre-init (Task 8.1, review 1, finding 1): one block, two commands
# (init_twin_violations); what a rule says of init's mounts and groups holds for both.
INIT_TWINS = ("init", "pre-init")
STORES = {"postgres", "qdrant", "valkey"}
OWN_ROLES = {"init", "python-services", "node-services", "workspace", "front"}
# The one container of each role image that carries its build: key (Revision 8, call 11): the
# others run the same image: and have no build: key, the firststart pattern.
# S8: the -workspace image's build: key is project-state's (it was workspace's). S9 kept it
# there: the image's default user (7300) is project-state's, and the terminal gets its own uid
# from compose (docs/m4-test-rules.md, slice S9).
ROLE_BUILDER = {"init": "init", "python-services": "event-router", "node-services": "memory",
                "workspace": "project-state", "front": "front"}
OWN_IMAGE = "ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-{role}:{tag}"
OWN_IMAGE_VARS = {"init": "BP_INIT_IMAGE", "python-services": "BP_PYTHON_SERVICES_IMAGE",
                  "node-services": "BP_NODE_SERVICES_IMAGE", "workspace": "BP_WORKSPACE_IMAGE",
                  "front": "BP_FRONT_IMAGE"}
# The one tag an own image may carry without a digest: the locally built image of
# a development checkout (never pulled: tests/container runs with --pull never).
# Every other configuration must name own images by digest (images.lock).
DEV_TAG = "dev"
# The env file of a local build: the three own-image variables as the :dev names.
DEV_ENV = "dev.env"
NO_IMAGE_MESSAGE = ("use --env-file images.lock for a release or --env-file dev.env "
                    "for a local build")
DIGEST_REF = re.compile(r"[a-z0-9./-]+@sha256:[0-9a-f]{64}")
FAKE_DIGEST = "sha256:" + "0123456789abcdef" * 4  # shape only; names no real image
VENDOR_IMAGES = {
    "postgres": "pgvector/pgvector:0.8.7-pg16-trixie@sha256:"
                "c28c0b700f3f1b5eec14082b31ad6e7c8a566d14386323609c615315e7c0ffc8",
    "qdrant": "qdrant/qdrant:v1.20.2-unprivileged@sha256:"
              "f60765106f26981dabc593d88fe4d0c8138893442c7c59d62257390891b65277",
    "valkey": "valkey/valkey:8.1.12-alpine3.24@sha256:"
              "c3b7a10e8080c9de0c61791a78c791b293fa440e791d7b67bcd2be968f3446a7",
    # G6: markdown-for-agents' own signed release image (components.lock v1.2.1; its digest
    # is catalog/marketplace-services.json's), not one the stack builds.
    "markdown-for-agents": "ghcr.io/bulletproofsoftwareai/bulletproof-markdown-for-agents:1.2.1"
                           "@sha256:eb7e83bf16a784daa7d59bffec19b47caaa7774bdc3330cf649d537bfb8ee363",
}
# Vendor users, verified against the pulled images (compose.yaml "verified:" lines).
VENDOR_USERS = {"postgres": "999:999", "qdrant": "1000:1000", "valkey": "999:1000",
                "markdown-for-agents": "1002:1002"}
# Which secrets directory (secret-groups service) each container mounts. front, Caddy alone
# since Milestone 3 (slice S1), is not here: it mounts none. egress holds no credential (spec
# M4, section 2 table: "none (it holds no credential)"), so it has no row and mounts nothing of
# the secrets volume (test_init_mounts_secrets_read_write_and_others_read_only_subpaths,
# test_egress_holds_no_credential).
SECRET_DIRS = {"postgres": "postgres", "qdrant": "qdrant", "valkey": "valkey",
               "event-router": "event-router", "a2a-gateway": "a2a-gateway",
               "runtime-security": "runtime-security",
               # The AAB release: the broker's node seed and its two tokens (group 7022).
               "authz-broker": "authz-broker",
               "metrics-engine": "metrics-engine", "compliance": "compliance",
               "docs-portal": "docs-portal",
               "bphome": "bphome", "project-state": "project-state", "firststart": "firststart",
               # Task 2.2: memory's governance HTTP (M4); its group exists from M5 on, which
               # generates memory's Postgres password there and copies it to firststart.
               "memory": "memory",
               # Task 2.2, M6: the store setup's own directory, copies only (no governance key).
               "memory-setup": "memory-setup",
               # Task 2.2, M8 and M9: the dashboard's own directory (group 7010).
               "memory-dashboard": "memory-dashboard",
               # F3: memory's MCP server for the terminal (group 7016): its token and copies
               # of memory's two store credentials, never the governance key.
               "memory-mcp": "memory-mcp",
               # v1.0.8: the cost service (7023: its ingest token, its API's key and database
               # password, copies of event-router's token and its own Valkey password) and its
               # migrations (7024: the table owner's password, which the service never holds).
               "agent-economics": "agent-economics", "economics-setup": "economics-setup",
               # Task 4.5 (M4 slice S10; spec M4 open call N13, option a): the terminal's one
               # secret mount, /secrets/workspace, read-only. Empty in release one.
               "workspace": "workspace"}
# The work volume (Task 1.8): the conductor's runs, written by the terminal's user bp in
# workspace (M4 slice S9). Read, read-only, by the exporter in project-state and by
# docs-portal, whose DOCS_ROOT it is (plan Task 2.10; owner ruling 2026-11-15: "Docs portal
# may read the workspace read-only"); never by -front.
WORK_OWNER = ("7400", "7300", "0750")
WORK_READERS = {"project-state": "/work", "docs-portal": "/work"}
SECRETISH = re.compile(r"(PASS|PASSWORD|SECRET|TOKEN|KEY|AUTH|CREDENTIAL)", re.I)
SECRET_PATH = re.compile(r"/secrets/([a-z0-9][a-z0-9-]*)")


def _env(extra: dict[str, str] | None) -> dict[str, str]:
    """The environment of a compose call: no BP_* or COMPOSE_* from the caller's shell."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("BP_", "COMPOSE_"))}
    env.update(extra or {})
    return env


def run_config(*files: str, env: dict[str, str] | None = None, project: str | None = None,
               env_file: str | Path | None = DEV_ENV) -> subprocess.CompletedProcess:
    """`docker compose config` on ``files``.

    compose.yaml has no default reference for own images, so a call names an env
    file, as a user does: dev.env unless told otherwise; ``env_file=None`` for a
    call that must run with no file at all.
    """
    args = ["docker", "compose"]
    if env_file is not None:
        args += ["--env-file", str(env_file)]
    if project is not None:
        args += ["-p", project]
    for f in files:
        args += ["-f", f]
    return subprocess.run([*args, "config", "--format", "json"], cwd=REPO_ROOT, env=_env(env),
                          capture_output=True, text=True, timeout=120)


@functools.cache
def _config(files: tuple[str, ...], env_items: tuple[tuple[str, str], ...],
            env_file: str | None) -> dict:
    proc = run_config(*files, env=dict(env_items), env_file=env_file)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def config(*files: str, env_file: str | Path | None = DEV_ENV, **env: str) -> dict:
    return _config(files or ("compose.yaml",), tuple(sorted(env.items())),
                   None if env_file is None else str(env_file))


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
        for name, spec in role_containers(merged())[role].items():
            assert spec.get("pull_policy") == "never", (role, name)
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


def test_vendor_facts_are_verified_and_name_real_container_tests():
    """Every vendor-image fact was checked against the pulled image (2026-11-08): no
    "assumed:" line is left, and each "verified:" note names the command used and
    at least one container test that keeps it pinned."""
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert "# assumed:" not in text
    blocks = re.findall(r"# verified\b(.*?)pinned by\s*((?:#?\s*test_[a-z0-9_]+(?:\s+and)?\s*)+)\.",
                        text, re.S)
    assert len(blocks) >= 8, blocks
    defined = set()
    for path in CONTAINER_TESTS.glob("test_*.py"):
        defined |= set(re.findall(r"^def (test_[a-z0-9_]+)", path.read_text(), re.M))
    named = set()
    for body, tests in blocks:
        assert re.search(r"docker (run|image inspect|restart)|compose up", body), body
        named |= set(re.findall(r"test_[a-z0-9_]+", tests))
    missing = sorted(named - defined)
    assert not missing, f"compose.yaml names container tests that do not exist: {missing}"


# --- health --------------------------------------------------------------------------


PORT_ONLY = re.compile(r"\bpg_isready\b|\bnc\b|\bnetcat\b|-z\b")


def health_cmd(spec: dict) -> str:
    test = (spec.get("healthcheck") or {}).get("test") or []
    assert test and test[0] in ("CMD", "CMD-SHELL"), test
    return " ".join(test[1:])


def healthcheck_violations(cfg: dict) -> list[str]:
    """Every service except the one-shot init has an enabled, functional check."""
    out = []
    for name, spec in services(cfg).items():
        hc = spec.get("healthcheck") or {}
        if name in ONE_SHOT:
            if hc.get("test"):
                out.append(f"{name}: a one-shot service has a health check")
            continue
        if hc.get("disable"):
            out.append(f"{name}: health check disabled")
        test = hc.get("test") or []
        if len(test) < 2 or test[0] not in ("CMD", "CMD-SHELL"):
            out.append(f"{name}: no health check command ({test!r})")
            continue
        cmd = " ".join(test[1:])
        if PORT_ONLY.search(cmd):
            out.append(f"{name}: port-only health check")
        if ALWAYS_OK.match(cmd):
            out.append(f"{name}: the health check is a no-op ({cmd!r})")
        if CANNOT_FAIL.search(cmd):
            out.append(f"{name}: the health check cannot fail: {CANNOT_FAIL.search(cmd).group(0)!r}")
    return out


# A check that reports green without exercising the function (design 3.6,
# prohibited): a fallback that succeeds, a trailing success, or errors switched off.
CANNOT_FAIL = re.compile(
    r"\|\|\s*(?:true\b|(?:/usr)?/bin/true\b|:(?=[\s'\";)]|$)|exit\s+0\b|echo\b|printf\b)"
    r"|;\s*(?:true|(?:/usr)?/bin/true|:|exit\s+0)\s*['\"]?\s*$"
    r"|\bset\s+\+e\b")
ALWAYS_OK = re.compile(r"^\s*(?:true|(?:/usr)?/bin/true|:|exit\s+0)\s*$")


def test_every_long_running_service_has_a_functional_healthcheck():
    assert healthcheck_violations(base()) == []
    assert healthcheck_violations(merged()) == []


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


def test_stores_accept_only_scoped_probe_credentials():
    """Plan Revision 6, call 1: each store accepts the home app's probe credential, which
    can do one thing. tests/container/test_probe_credentials.py runs them for real."""
    cfg = base()
    pg = " ".join(services(cfg)["postgres"]["entrypoint"])
    assert re.search(r"CREATE ROLE bp_health LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
                     r"NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 4 PASSWORD '%s' ", pg), pg
    assert "GRANT" not in pg.upper() and pg.count("CREATE ROLE") == 1
    # Every statement logger the session can turn off is off, and checked, before the
    # password is sent (review of S3, finding 3; lib/pg-health-role does the same).
    switches = [("log_statement", "none"), ("log_min_error_statement", "panic"),
                ("log_min_duration_statement", "-1"), ("log_min_duration_sample", "-1"),
                ("log_statement_sample_rate", "0"), ("log_transaction_sample_rate", "0"),
                ("log_duration", "off")]
    create = pg.index("CREATE ROLE")
    for name, value in switches:
        assert 0 <= pg.find(f"SET {name} = '{value}' ") < create, name
    guard = pg.index("SELECT 1 / (")
    assert max(pg.index(f"SET {n} = ") for n, _ in switches) < guard < create
    assert 0 <= pg.find("set ON_ERROR_STOP on") < pg.index("SET log_statement")
    for name, value in switches:
        want = (f"current_setting('{name}')::float8 = {value}" if value.lstrip('-').isdigit()
                else f"current_setting('{name}') = '{value}'")
        assert want in pg[guard:create], name
    assert '"$$(cat /secrets/postgres/bp-health)" > /docker-entrypoint-initdb.d/10-bp-health.sql' in pg
    assert pg.startswith("/bin/sh -c umask 077 && ") and pg.endswith("&& exec docker-entrypoint.sh postgres")
    assert tmpfs_options(services(cfg)["postgres"])["/docker-entrypoint-initdb.d"] == {
        "uid": "999", "gid": "999", "mode": "0700"}
    vk = " ".join(services(cfg)["valkey"]["entrypoint"])
    # v1.0.8: agent-economics' user reaches its own keys only (econ:*), may publish on its one
    # channel, and holds no category, so no administrative command.
    assert ("printf 'user health on >%s resetkeys resetchannels -@all +ping\\n"
            "user economics on >%s resetkeys ~econ:* resetchannels &events -@all +ping ") in vk, vk
    economics = vk[vk.index("user economics"):vk.index("\\nrequirepass ")]
    assert "+@" not in economics and "allkeys" not in economics and economics.count("~") == 1
    for command in ("+config", "+acl", "+flushall", "+flushdb", "+keys", "+scan", "+save"):
        assert command not in economics, command
    assert ('"$$(cat /secrets/valkey/health)" "$$(cat /secrets/valkey/economics)" '
            '"$$(cat /secrets/valkey/password)" > ') in vk
    qd = " ".join(services(cfg)["qdrant"]["entrypoint"])
    assert "printf 'service:\\n  api_key: \"%s\"\\n  jwt_rbac: true\\n" in qd, qd


def test_own_images_use_the_in_image_check():
    """Every long-running container of an own image runs its image's check (Revision 8: every
    container of the -python-services image, not only the first)."""
    checked = set()
    for role in OWN_ROLES:
        for name, spec in role_containers(base())[role].items():
            if name in ONE_SHOT:
                continue
            assert spec["healthcheck"]["test"] == ["CMD", "/opt/bp/bin/healthcheck"], name
            checked.add(name)
    # G6: markdown-for-agents runs its own vendor image, with its own check (VENDOR_IMAGES).
    assert checked == set(long_running(base())) - set(VENDOR_IMAGES)


# --- networks ------------------------------------------------------------------------


def test_stores_only_on_internal_network():
    """Supersedes Task 1.3's test_internal_ports_loopback_only (plan Revision 3)."""
    cfg = base()
    assert cfg["networks"]["internal"].get("internal") is True
    assert not cfg["networks"]["edge"].get("internal")
    for name, spec in services(cfg).items():
        nets = set(spec.get("networks") or {})
        if name == "front":
            # Caddy alone (Milestone 3, slice S1): the published port's network and the
            # services it relays to. It no longer joins work. Since slice S9 agent too: the
            # terminal's relay, for /terminal/ws.
            assert nets == {"edge", "internal", "agent"}
        elif name == "bphome":
            # The home app: the stores and gateways it probes, the exporter on work, and
            # since Task 3.3 edge, the only way out, for the setup form's Ollama check; since
            # slice S9 agent, for the Terminal light (workspace:8099); since C5.3 xdr, for the
            # AgentXDR light (agentxdr:8701, AgentXDR's own project beside the stack); since G6
            # web-health, for the Page converter light (markdown-for-agents:8090), never web.
            assert nets == {"edge", "internal", "work", "agent", "xdr", "web-health"}
            assert not spec.get("ports") and not spec.get("expose")
        elif name == "egress":
            # Task 4.10: the one way out besides the front door (spec M4, section 2).
            assert nets == {"edge", "install", "agent"}
        elif name == "ollama-relay":
            # M10's relay to the user's Ollama, in its own container since the merge of
            # Milestone 3: edge, its way out, and internal, where memory and
            # memory-dashboard reach its gateway; since Task 4.3 agent too, where the
            # terminal's judge reaches it (spec M4, open call N15 a). Not work; nothing
            # published.
            assert nets == {"edge", "internal", "agent"}
            assert not spec.get("ports") and not spec.get("expose")
        elif name == "project-state":
            # The exporter: the home app's network and no other (S8; it was workspace).
            assert nets == {"work"}
        elif name == "claude-install":
            # Task 4.1: the installer reaches egress and nothing else (spec M4, section 2).
            assert nets == {"install"}
        elif name == "workspace":
            # Task 4.4: the terminal: egress, its one way out, and front and bphome, which
            # reach it (spec M4, section 2).
            assert nets == {"agent"}
        elif name == "memory-mcp":
            # F3: the stores and the Ollama relay on internal; agent, where the terminal
            # reaches its gateway. Both internal; nothing published.
            assert nets == {"internal", "agent"}
            assert not spec.get("ports") and not spec.get("expose")
        elif name == "agent-economics":
            # v1.0.8: its stores and event-router on internal; agent, where the terminal's
            # usage report reaches its gateway. Both internal; nothing published.
            assert nets == {"internal", "agent"}
            assert not spec.get("ports") and not spec.get("expose")
        elif name == "a2a-gateway":
            # G6: internal, as every service, and web, where it reaches markdown-for-agents,
            # the converter of its page-read route (v1.4.0). web is internal.
            assert nets == {"internal", "web"}
        elif name == "markdown-for-agents":
            # G6: web, where a2a-gateway reaches it, and web-health, where bphome reads its
            # health for its light; it reaches no store and nothing outside (both are
            # internal). Nothing published.
            assert nets == {"web", "web-health"}
            assert not spec.get("ports") and not spec.get("expose")
        elif name in INIT_TWINS:
            # init generates the secrets the stores read, so it runs before them, offline;
            # pre-init, its twin, before the stores (Task 8.1).
            assert spec.get("network_mode") == "none" and not nets
        elif name == "judge-dir":
            # Marc's ruling (6), 2026-11-20: the one-shot that makes bphome-data's judge/
            # reaches nothing.
            assert spec.get("network_mode") == "none" and not nets
        elif name == "firststart":
            # The store steps talk to Postgres and Qdrant (Task 2.1, spec call 1, rule split).
            assert nets == {"internal"} and spec.get("network_mode") is None
        else:
            assert nets == {"internal"}, (name, nets)


def test_work_network_joins_only_bphome_and_project_state():
    """Plan Revision 6, call 19: a dedicated internal network for the exporter, joined
    by the home app's container and the exporter's only (Milestone 3, slice S1: the home app
    is bphome's container; front, Caddy, is not on it; M4 slice S8: the exporter's container
    is project-state); project-state is on no other network and publishes nothing."""
    for cfg in (base(), merged()):
        assert cfg["networks"]["work"].get("internal") is True
        members = {n for n, s in services(cfg).items() if "work" in (s.get("networks") or {})}
        assert members == {"bphome", "project-state"}
        spec = services(cfg)["project-state"]
        assert set(spec["networks"]) == {"work"}
        assert not spec.get("ports") and not spec.get("expose")
        assert spec.get("network_mode") is None


# M4 slice S8 (spec M4, section 2 table; open call N1, option a): the exporter runs under
# stack-gateway in its own container. Its environment is the gateway's three settings and
# nothing else: the exporter's own variables (where /work and the token file are) keep their
# defaults, and the variable that named its callers (ALLOW_VARIABLE) is gone with its code:
# the gateway's list is the one allow list, and it names bphome, the exporter's only caller.
WS_ROOTFS = REPO_ROOT / "images" / "workspace" / "rootfs"
ALLOW_VARIABLE = "BP_STATE_" + "ALLOW"  # in two parts: this file is searched for it too
PROJECT_STATE_ENV = {"BP_SERVICE": "project-state", "BP_GATEWAY_FORWARD": "8180:8300",
                     "BP_GATEWAY_ALLOW": "bphome"}
PROJECT_STATE_MOUNTS = [
    ("volume", "work", "/work", True, None),
    ("volume", "secrets", "/secrets/project-state", True, "project-state")]


def project_state_violations(cfg: dict) -> list[str]:
    """The exporter's container: uid 7300 with its one secret group, the gateway's three
    variables and no other, the network work only, /work and its own secrets directory
    read-only and nothing else mounted, Docker's init and a plain /tmp for the gateway, the
    image's entrypoint (the gateway) and check, and nothing that could move a name or an
    address (no host entry, resolver, alias, port or command)."""
    spec = services(cfg).get("project-state")
    if spec is None:
        return ["there is no project-state service"]
    out = []
    if (spec.get("environment") or {}) != PROJECT_STATE_ENV:
        out.append(f"project-state environment is {sorted(spec.get('environment') or {})}")
    nets = spec.get("networks") or {}
    if set(nets) != {"work"} or spec.get("network_mode"):
        out.append(f"project-state joins {sorted(nets)}")
    for net, opts in nets.items():
        if opts:
            out.append(f"project-state sets {sorted(opts)} on {net}")
    if spec.get("user") != "7300:7300":
        out.append(f"project-state runs as {spec.get('user')}")
    if spec.get("group_add") != ["7006"]:
        out.append(f"project-state has groups {spec.get('group_add')}")
    mounts = [(v.get("type"), v.get("source"), v.get("target"), bool(v.get("read_only")),
               (v.get("volume") or {}).get("subpath")) for v in spec.get("volumes") or []]
    if mounts != PROJECT_STATE_MOUNTS:
        out.append(f"project-state mounts {mounts}")
    if spec.get("tmpfs") != ["/tmp"]:
        out.append(f"project-state tmpfs is {spec.get('tmpfs')}")
    if spec.get("init") is not True:
        out.append("project-state has no init: true (the gateway would be PID 1)")
    if spec.get("restart") != "unless-stopped":
        out.append(f"project-state restart is {spec.get('restart')!r}")
    health = spec.get("healthcheck") or {}
    if health.get("test") != ["CMD", "/opt/bp/bin/healthcheck"] or health.get("disable"):
        out.append(f"project-state health check is {health}")
    for key in ("entrypoint", "command", "extra_hosts", "dns", "dns_search", "dns_opt",
                "configs", "secrets", "env_file", "ports", "expose", "sysctls", "devices",
                "cap_add", "labels", "working_dir", "domainname", "hostname", "links",
                "external_links"):
        if spec.get(key):
            out.append(f"project-state sets {key}")
    deps = {s: d.get("condition") for s, d in (spec.get("depends_on") or {}).items()}
    if deps != {"init": "service_completed_successfully"}:
        out.append(f"project-state waits for {deps}")
    for key, want in (("read_only", True), ("cap_drop", ["ALL"]),
                      ("security_opt", ["no-new-privileges:true"])):
        if spec.get(key) != want:
            out.append(f"project-state {key} is {spec.get(key)}")
    return out


def test_the_exporter_runs_under_the_gateway_with_only_the_gateway_s_settings():
    """S8: project_state_violations on the shipped stack, the test stack and a release
    configuration; and the image side of the same facts. The -workspace image ships the
    service the gateway starts (services/project-state/run, data/check, data/probe); the
    relay's target is the exporter's one constant listener, on loopback; and no file of the
    stack, the image, the home app or the tests still knows the exporter's own allow
    variable, so there is one allow list, the gateway's.
    tests/container/test_project_band.py asks the exporter through the relay for real."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        assert project_state_violations(cfg) == []
    service = WS_ROOTFS / "opt" / "bp" / "services" / "project-state"
    for name in ("run", "data/check"):
        assert os.access(service / name, os.X_OK), name
    assert (service / "data" / "probe").is_file()
    exporter = (WS_ROOTFS / "opt" / "bp" / "libexec" / "bp-project-state").read_text()
    port = PROJECT_STATE_ENV["BP_GATEWAY_FORWARD"].split(":")[1]
    assert exporter.count(f'LISTEN = ("127.0.0.1", {port})\n') == 1
    assert "0.0.0.0" not in exporter
    searched = [REPO_ROOT / "compose.yaml", REPO_ROOT / "compose.test.yaml",
                REPO_ROOT / "compose.egress-fixtures.yaml",
                *sorted(p for p in WS_ROOTFS.rglob("*") if p.is_file()),
                *sorted((REPO_ROOT / "home" / "bphome").glob("*.py")),
                *sorted((REPO_ROOT / "tests").rglob("*.py"))]
    assert len(searched) > 100
    for path in searched:
        assert ALLOW_VARIABLE.encode() not in path.read_bytes(), path


def test_work_is_written_by_the_terminal_only_and_never_reaches_front():
    """docs/dashboard.md: the home app never mounts /work (nor the Docker socket). Since M4
    slice S9 the terminal (workspace, bp) mounts it read-write, its one writer; the exporter
    mounts it read-only; init mounts it read-only for the volume check; and docs-portal (Task
    2.10, owner ruling 2026-11-15) mounts it read-only, its DOCS_ROOT. No other service
    mounts it."""
    for cfg in (base(), merged()):
        users = {}
        for name, spec in services(cfg).items():
            for vol in spec.get("volumes") or []:
                if vol.get("source") == "work":
                    users[name] = (vol["target"], bool(vol.get("read_only")),
                                   (vol.get("volume") or {}).get("subpath"))
                assert vol.get("target") != "/work" or name in (*WORK_READERS, "workspace"), name
        assert users == {**{n: (t, True, None) for n, t in WORK_READERS.items()},
                         "workspace": ("/work", False, None),
                         **{n: ("/mnt/volumes/work", True, None) for n in INIT_TWINS}}
        # Neither half of the front door: not the home app, not Caddy.
        for name in ("bphome", "front"):
            assert all(v.get("source") != "work"
                       and not str(v.get("target", "")).startswith("/work")
                       for v in services(cfg)[name].get("volumes") or []), name


def test_stores_not_reachable_from_host_config():
    for store in STORES:
        spec = services(merged())[store]
        assert not spec.get("ports") and not spec.get("expose"), store
        assert set(spec["networks"]) == {"internal"}, store


# Task 4.10 (spec M4, section 2): the only containers on a network with a route out are the
# front door and egress; every other network is internal. The front door is two containers
# since Milestone 3: front (Caddy, the published port) and bphome, which joined edge in Task 3.3
# for the setup form's Ollama check (test_stores_only_on_internal_network pins its networks). install and agent are internal. Slice
# S3 (Task 4.1) put claude-install on install, its only network: the installer reaches egress
# and nothing else. S9 (Task 4.4): agent holds egress, the terminal (workspace), and front and
# bphome, the two containers that reach it (Caddy relays /terminal/ws; the home app reads its
# light). Each later slice adds its member here, with its reason. The merge of Milestone 2
# (main 9c6f52f): ollama-relay, memory's one way to the user's Ollama (Task 2.2, M10; owner
# ruling), is on edge and internal on main (SERVICE_NETWORKS pins both), so it is the fourth
# member of OUTSIDE, exactly. Task 4.3 (spec M4, open call N15 a): ollama-relay joins agent, so
# the terminal's validation-gate judge reaches the user's Ollama through it; agent is internal,
# so the relay gains no route out (JUDGE_ROUTE pins its allow list and networks).
OUTSIDE = {"front", "bphome", "egress", "ollama-relay"}
# G6: web holds a2a-gateway and markdown-for-agents, the converter of its page-read route, and
# nothing else; internal, so the converter has no route out in this release. web-health holds
# markdown-for-agents and bphome, which reads its health for the light, and nothing else.
NETWORK_MEMBERS = {"install": {"egress", "claude-install"},
                   "agent": {"egress", "workspace", "front", "bphome", "ollama-relay",
                             "memory-mcp",
                             # v1.0.8: where the terminal's usage report reaches it.
                             "agent-economics"},
                   "web": {"a2a-gateway", "markdown-for-agents"},
                   "web-health": {"bphome", "markdown-for-agents"}}
# The host-stores profile (opt-in, memory migration plan gap 7a): its relay publishes Postgres
# and Qdrant on 127.0.0.1, so its own network, host-stores, cannot be internal. The network
# holds the relay alone, which holds no secret, group or volume; a default install has neither
# (tests/unit/test_host_stores.py pins the rest).
HOST_STORES = "host-stores"


def outside_access_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """Who can reach outside the stack: only the front door (front and bphome), egress and
    the Ollama relay, through edge, and, with its profile, the host-stores relay, through its
    own network alone. ``raw`` (the
    --no-interpolate model) keeps declared networks no service joins, which the resolved model
    drops: none of them may be anything but internal either."""
    out = []
    for net, spec in sorted(((raw or {}).get("networks") or {}).items()):
        if net not in ("edge", HOST_STORES) and (spec or {}).get("internal") is not True:
            out.append(f"declared network {net} is not internal")
    nets = cfg.get("networks") or {}
    members: dict[str, set[str]] = {key: set() for key in nets}
    for name, spec in services(cfg).items():
        for net in spec.get("networks") or {}:
            members.setdefault(net, set()).add(name)
    for net, who in sorted(members.items()):
        if (nets.get(net) or {}).get("internal") is True:
            continue
        if net == HOST_STORES:
            if who != {HOST_STORES}:
                out.append(f"{sorted(who)} on {net}, which only the host-stores relay may join")
            continue
        if net != "edge":
            out.append(f"network {net} is not internal")
        if not who <= OUTSIDE:
            out.append(f"{sorted(who - OUTSIDE)} on {net}, a network with a route out")
    if members.get("edge", set()) != OUTSIDE:
        out.append(f"edge holds {sorted(members.get('edge', set()))}, expected {sorted(OUTSIDE)}")
    for net, want in NETWORK_MEMBERS.items():
        if (nets.get(net) or {}).get("internal") is not True:
            out.append(f"network {net} is missing or not internal")
        if members.get(net, set()) != want:
            out.append(f"{net} holds {sorted(members.get(net, set()))}, expected {sorted(want)}")
    egress = services(cfg).get("egress") or {}
    if set(egress.get("networks") or {}) != {"edge", "install", "agent"}:
        out.append(f"egress joins {sorted(egress.get('networks') or {})}, expected agent, edge "
                   f"and install")
    for name, spec in services(cfg).items():
        if spec.get("network_mode") not in (None, "none"):
            out.append(f"{name}: network_mode {spec.get('network_mode')}")
    return out


def test_only_egress_and_front_join_a_network_with_outside_access():
    """No existing container gained a route out: edge (the one network that is not internal)
    holds the front door (front, bphome), egress and ollama-relay only; install and agent are
    internal and hold exactly NETWORK_MEMBERS; egress is on no network with a store (internal)
    or with the exporter (work)."""
    for cfg in (base(), merged()):
        assert outside_access_violations(cfg) == []
        assert not {"internal", "work"} & set(services(cfg)["egress"]["networks"])


# The gateway's three settings, the only environment egress gets (Task 4.10): the proxy reads
# none, so nothing in compose chooses a host, a port, a list or an upstream proxy.
EGRESS_ENV = {"BP_SERVICE": "egress", "BP_GATEWAY_FORWARD": "8180:3128",
              "BP_GATEWAY_ALLOW": "bphome,workspace,claude-install"}


def egress_violations(cfg: dict) -> list[str]:
    """egress holds no credential and carries no switch: no volume of any kind (so nothing
    mounts over its allow-list), no secret group, only the gateway's three variables, no
    resolver, host-file, entrypoint or command override, and the stack's hardening."""
    spec = services(cfg).get("egress")
    if spec is None:
        return ["there is no egress service"]
    out = []
    if spec.get("volumes"):
        out.append(f"egress mounts {[v.get('target') for v in spec['volumes']]}")
    if spec.get("group_add"):
        out.append(f"egress has groups {spec['group_add']}")
    if (spec.get("environment") or {}) != EGRESS_ENV:
        out.append(f"egress environment is {sorted(spec.get('environment') or {})}")
    for key in ("extra_hosts", "dns", "dns_search", "dns_opt", "configs", "secrets", "env_file",
                "entrypoint", "command", "ports", "expose", "sysctls", "devices", "cap_add"):
        if spec.get(key):
            out.append(f"egress sets {key}")
    if spec.get("user") != "7110:7110":
        out.append(f"egress runs as {spec.get('user')}")
    if spec.get("tmpfs") != ["/tmp"]:
        out.append(f"egress tmpfs is {spec.get('tmpfs')}")
    return out


# Task 4.1 (M4 slice S3): the Claude Code installer, a one-shot of the -workspace image as uid
# 7401 (spec M4, open call N2, option a). It holds no credential and takes nothing from compose
# but its uid, its one network, its one volume and the installer as entrypoint: no variable,
# no command, no resolver or host-file entry, so nothing in compose chooses where it downloads
# from, through which proxy, or what it runs (the script's destinations are constants).
CLAUDE_INSTALL_ENTRYPOINT = ["/opt/bp/libexec/bp-claude-install"]
CLAUDE_INSTALL_MOUNTS = [("volume", "claude-code", "/opt/claude-code", False, None)]
CLAUDE_INSTALL_DEPENDS = {"init": "service_completed_successfully", "egress": "service_healthy"}


def claude_install_violations(cfg: dict) -> list[str]:
    spec = services(cfg).get("claude-install")
    if spec is None:
        return ["there is no claude-install service"]
    out = []
    # The -workspace image is the one project-state builds (S8; it was workspace's).
    workspace = services(cfg).get("project-state") or {}
    if spec.get("image") != workspace.get("image") or "build" in spec:
        out.append("claude-install does not run the -workspace image without a build key")
    if spec.get("user") != "7401:7401":
        out.append(f"claude-install runs as {spec.get('user')}")
    if spec.get("restart") != "no":
        out.append(f"claude-install restart is {spec.get('restart')!r}, not a one-shot")
    if spec.get("entrypoint") != CLAUDE_INSTALL_ENTRYPOINT:
        out.append(f"claude-install entrypoint is {spec.get('entrypoint')}")
    if spec.get("command"):
        out.append(f"claude-install has a command {spec.get('command')}")
    if spec.get("environment"):
        out.append(f"claude-install environment is {sorted(spec['environment'])}")
    if set(spec.get("networks") or {}) != {"install"} or spec.get("network_mode"):
        out.append(f"claude-install joins {sorted(spec.get('networks') or {})}")
    mounts = [(v.get("type"), v.get("source"), v.get("target"), bool(v.get("read_only")),
               (v.get("volume") or {}).get("subpath")) for v in spec.get("volumes") or []]
    if mounts != CLAUDE_INSTALL_MOUNTS:
        out.append(f"claude-install mounts {mounts}")
    if spec.get("tmpfs") != ["/tmp"]:
        out.append(f"claude-install tmpfs is {spec.get('tmpfs')}")
    for key in ("group_add", "extra_hosts", "dns", "dns_search", "dns_opt", "configs", "secrets",
                "env_file", "ports", "expose", "sysctls", "devices", "cap_add", "labels",
                "healthcheck", "working_dir", "domainname", "hostname", "links",
                "external_links"):
        if spec.get(key):
            out.append(f"claude-install sets {key}")
    deps = {s: d.get("condition") for s, d in (spec.get("depends_on") or {}).items()}
    if deps != CLAUDE_INSTALL_DEPENDS:
        out.append(f"claude-install waits for {deps}")
    for key, want in (("read_only", True), ("cap_drop", ["ALL"]),
                      ("security_opt", ["no-new-privileges:true"])):
        if spec.get(key) != want:
            out.append(f"claude-install {key} is {spec.get(key)}")
    return out


def test_claude_install_is_a_credential_free_one_shot_with_constant_destinations():
    """Spec M4, section 2 table: claude-install, uid 7401, no child under stack-gateway, no
    secret mount ("it holds no credential"), network install. In the shipped stack it runs at
    every `up` (a first start downloads, a later one finds the version in place); since slice S9
    the terminal, and nothing else, waits for it to complete."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        assert claude_install_violations(cfg) == []
    assert services(base())["claude-install"].get("scale") in (None, 1)
    assert [n for n, s in services(base()).items()
            if "claude-install" in (s.get("depends_on") or {})] == ["workspace"]


def test_test_stacks_never_run_the_installer():
    """Open call 9 (a): fixtures in every container run. The test override scales
    claude-install to 0, so no test stack downloads the 316 MiB release unless a test runs the
    service itself (tests/container/test_workspace_claude_install.py, marked live); scale and pull_policy
    are the only keys it changes."""
    shipped, test = services(base())["claude-install"], services(merged())["claude-install"]
    assert test.get("scale") == 0
    assert test.get("pull_policy") == "never"
    assert {k: v for k, v in test.items() if k not in ("scale", "pull_policy")} == {
        k: v for k, v in shipped.items() if k not in ("scale", "pull_policy")}
    for name, spec in services(merged()).items():
        if name != "claude-install":
            assert spec.get("scale") in (None, 1), name


def test_egress_holds_no_credential():
    """Spec M4, section 2 table: egress has no secret mount, "it holds no credential"."""
    for cfg in (base(), merged()):
        assert egress_violations(cfg) == []


def test_shipped_stack_has_no_enforcement_off_switch():
    """Plan Task 4.10: enforcement can be switched off only by a test-only override, never in
    the shipped compose file (nor in the test stack every container test starts). No service
    mounts anything under /opt/bp, where the list lives; egress has no variable, argument or
    resolver override (egress_violations); the proxy reads no variable and no argument."""
    for cfg in (base(), merged()):
        for name, spec in services(cfg).items():
            for vol in spec.get("volumes") or []:
                assert not str(vol.get("target", "")).startswith("/opt/bp"), (name, vol)
        assert egress_violations(cfg) == []
    tree = ast.parse((PY_ROOTFS / "opt" / "bp" / "libexec" / "egress-proxy").read_text())
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    modules = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not used & {"argv", "environ", "getenv"} and "argparse" not in modules, used


# --- secrets -------------------------------------------------------------------------


def secret_mounts(spec: dict) -> list[dict]:
    return [v for v in spec.get("volumes") or [] if v.get("source") == "secrets"]


def test_secret_groups_file():
    rows = read_table("secret-groups")
    assert all(len(r) == 2 and r[1].isdigit() for r in rows), rows
    groups = {svc: gid for svc, gid in rows}
    assert len(groups) == len(rows)
    # memory-delegation's directory is mounted by no container of a default install: the owner's
    # compose.delegation.yaml does (plan task G5, test_delegation_switch.py).
    assert set(groups) == set(SECRET_DIRS.values()) | {"memory-delegation"}
    assert len(set(groups.values())) == len(groups)


def test_init_mounts_secrets_read_write_and_others_read_only_subpaths():
    cfg = base()
    for twin in INIT_TWINS:
        init = secret_mounts(services(cfg)[twin])
        assert len(init) == 1 and init[0]["target"] == "/secrets"
        assert not init[0].get("read_only") and not (init[0].get("volume") or {}).get("subpath")
    for name, spec in services(cfg).items():
        if name in INIT_TWINS:
            continue
        mounts = secret_mounts(spec)
        if name not in SECRET_DIRS:
            assert mounts == [], name
            continue
        own = SECRET_DIRS[name]
        assert [(m["target"], m.get("read_only"), (m.get("volume") or {}).get("subpath"))
                for m in mounts] == [(f"/secrets/{own}", True, own)], name


# Groups a container adds that are no secret group (M4 slice S9): the terminal reads the
# installed Claude Code through claude-install's own group, 7401 (volume-owners: claude-code
# 7401 7401 0750). Task 4.5 (slice S10, lane 5's approvals): the terminal reads the 0640
# decisions through the home app's 7108 (approval-decisions 7108 7108 0750, read-only), and
# since Marc's ruling of 2026-11-20 the judge's model choice through the same group
# (bphome-data's judge/ 7108:7108 0750, by subpath, read-only, JUDGE_CHOICE_MOUNT), and
# bphome reads the requests through bp's 7400 (approval-requests 7400 7400 0750, read-only).
# No other container adds one, besides a /work reader's work group (WORK_READERS:
# docs-portal's 7300, Task 2.10).
READ_GROUPS = {"workspace": {"7401", "7108"}, "bphome": {"7400"}}
# The two volumes the home app hands one file each through (W12c and W12, 2026-11-23;
# home/bphome/shares.py): the step-up TOTP copy, group 7018, for compliance, and the Ollama
# address, group 7019, for the relay. bphome owns and writes both (7108, 2750); the reader
# mounts its one volume read-only. No other container holds either group or mounts either.
SHARES = {"step-up": ("7018", "/secrets/step-up", "compliance"),
          "settings": ("7019", "/settings", "ollama-relay")}
SHARE_GROUPS = {"bphome": {"7018", "7019"}, "compliance": {"7018"}, "ollama-relay": {"7019"}}


def test_the_share_volumes_reach_only_the_home_app_and_their_one_reader():
    owners = {r[0]: r[1:] for r in read_table("volume-owners")}
    cfg = base()
    for volume, (gid, target, reader) in SHARES.items():
        assert owners[volume] == ["7108", gid, "2750"], volume
        assert gid not in dict(read_table("secret-groups")).values(), volume
        holders = {name for name, spec in services(cfg).items()
                   if gid in (spec.get("group_add") or [])}
        assert holders == {"bphome", reader}, (volume, holders)
        mounts = {name: [(m["target"], bool(m.get("read_only")), m.get("volume"))
                         for m in spec.get("volumes") or []
                         if isinstance(m, dict) and m.get("source") == volume]
                  for name, spec in services(cfg).items()}
        mounted = {name: m for name, m in mounts.items() if m}
        assert mounted == {"bphome": [(target, False, None)], reader: [(target, True, None)],
                           **{twin: [(f"/mnt/volumes/{volume}", True, None)] for twin in INIT_TWINS}}, \
            (volume, mounted)


def test_secret_groups_reach_only_their_owner_and_init():
    groups = dict(read_table("secret-groups"))
    cfg = base()
    for twin in INIT_TWINS:
        init_groups = set(services(cfg)[twin].get("group_add") or [])
        assert init_groups == set(groups.values()), twin
    for name, spec in services(cfg).items():
        if name in INIT_TWINS:
            continue
        added = set(spec.get("group_add") or [])
        primary = spec["user"].split(":")[1]
        want = {groups[SECRET_DIRS[name]]} if name in SECRET_DIRS else set()
        # A /work reader whose own gid is not the work group reads it through that group
        # (volume-owners: 7400:7300 0750, Task 2.10), and through nothing else.
        if name in WORK_READERS and primary != WORK_OWNER[1]:
            want.add(WORK_OWNER[1])
        assert added - READ_GROUPS.get(name, set()) - SHARE_GROUPS.get(name, set()) == want, name
        assert not READ_GROUPS.get(name, set()) & set(groups.values()), name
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


def test_secrets_table_covers_every_secret_group():
    """Every secret group gets at least one secret written by init (generated, copied or
    derived), so its directory exists before a container mounts it as a volume subpath
    (a missing subpath fails the mount)."""
    name_re = r"[a-z0-9][a-z0-9-]{0,63}"
    groups = {r[0] for r in read_table("secret-groups")}
    rows = read_table("secrets")
    assert all(len(r) == 2 for r in rows), rows
    assert len({tuple(r) for r in rows}) == len(rows), "duplicate line in secrets"
    for service, name in rows:
        assert re.fullmatch(name_re, service), service
        assert re.fullmatch(name_re, name), name
    shared = read_table("shared-secrets")
    assert all(len(r) == 3 for r in shared), shared
    assert len({tuple(r) for r in shared}) == len(shared), "duplicate line in shared-secrets"
    for service, name, to in shared:
        # A copy's source is a generated secret or a token step 15 makes from one (before
        # step 20 copies), its target another secret group, and the copy's own name
        # (<service>-<name>) fits the helper's name rules.
        assert [service, name] in rows + [r[:2] for r in read_table("prefixed-secrets")], (
            service, name)
        assert to in groups and to != service, (service, name, to)
        assert re.fullmatch(name_re, f"{service}-{name}"), (service, name)
    derived = read_table("derived-secrets")
    assert all(len(r) == 2 and r[0] in groups for r in derived), derived
    assert not {tuple(r) for r in derived} & {tuple(r) for r in rows}, "derived and generated"
    # Task 4.5: a secrets directory with no secret in it yet (the terminal's) is made by
    # init's 12-secret-dirs.sh from the secret-dirs table, one service per line.
    dirs = read_table("secret-dirs")
    assert all(len(r) == 1 and r[0] in groups for r in dirs), dirs
    assert len({r[0] for r in dirs}) == len(dirs), "duplicate line in secret-dirs"
    written = {r[0] for r in rows} | {r[2] for r in shared} | {r[0] for r in derived} | {
        r[0] for r in dirs}
    assert written == groups
    assert set(SECRET_DIRS.values()) <= groups


def test_bphome_holds_only_its_credentials():
    """Plan Revision 6, calls 1 and 8: bphome's directory holds the copies of the two
    probe-only store passwords, the derived read-only Qdrant token, (Task 1.8) the
    copy of the project-state exporter's token and (Task 2.5) the copy of
    metrics-engine's API token, which the System view's outcomes panel reads with (the
    component has no read-only token class); each copy's source stays in its owner's own
    directory. Task 2.2, M9 and M11: plus the copy of memory-dashboard's read-only token,
    which the Memory panel presents on the dashboard's three GET routes (5 copies; the
    derived token is still one). Task 3.2 (Milestone 3 spec 2.3): and one generated secret
    of its own, the session key, which is copied to nobody. Milestone 3, slice S1: only
    bphome's container has the group; front, Caddy, holds no secret at all. Task 3.4: plus
    the copy of docs-portal's token, which its /auth/docs-portal answer gives Caddy for the
    request relayed to the portal (6 copies)."""
    assert [r for r in read_table("secrets") if r[0] == "bphome"] == [["bphome", "session-key"]]
    assert [r for r in read_table("shared-secrets") if r[0] == "bphome"] == []
    assert not [r for r in read_table("shared-secrets") if "session-key" in r]
    # W12 (2026-11-23): plus the copy of compliance's identity key, which signs the
    # X-Bp-Identity assertion of its /auth/compliance answer (identity.py).
    assert sorted(tuple(r) for r in read_table("shared-secrets") if r[2] == "bphome") == [
        ("compliance", "identity-key", "bphome"),
        # Its read-only summary token: the figures on the Compliance page.
        ("compliance", "summary-token", "bphome"), ("docs-portal", "token", "bphome"),
        ("memory-dashboard", "read-token", "bphome"), ("metrics-engine", "api-token", "bphome"),
        ("postgres", "bp-health", "bphome"), ("project-state", "token", "bphome"),
        ("valkey", "health", "bphome")]
    assert [tuple(r) for r in read_table("derived-secrets") if r[0] == "bphome"] == [
        ("bphome", "qdrant-token")]
    assert dict(read_table("secret-groups"))["bphome"] == "7005"
    # Its one secret group, 7005, bp's 7400 (Task 4.5: the approval requests, READ_GROUPS),
    # and the groups of its two share volumes (W12c and W12: SHARE_GROUPS).
    assert services(base())["bphome"]["group_add"] == ["7005", "7400", "7018", "7019"]
    front = services(base())["front"]
    assert not front.get("group_add") and secret_mounts(front) == []


def test_runtime_security_holds_its_two_secrets_and_no_copy():
    """Task 2.8 (plan Revision 8, calls 2 and 5): init generates the admin token and the JWT
    secret in runtime-security's own directory (group 7013); its container mounts only that
    directory with only that group; nothing is copied in or out (no other container reads
    them, and -front never holds the admin token). Its data volume belongs to its uid 7102,
    and init mounts it read-only for the volume check."""
    assert dict(read_table("secret-groups"))["runtime-security"] == "7013"
    assert sorted(tuple(r) for r in read_table("secrets") if r[0] == "runtime-security") == [
        ("runtime-security", "admin-token"), ("runtime-security", "jwt-secret")]
    assert [r for r in read_table("shared-secrets") if "runtime-security" in (r[0], r[2])] == []
    for cfg in (base(), merged()):
        spec = services(cfg)["runtime-security"]
        assert spec["user"] == "7102:7102" and spec["group_add"] == ["7013"]
        assert "7013" in services(cfg)["init"]["group_add"]
        assert [(v["source"], v["target"], bool(v.get("read_only")),
                 (v.get("volume") or {}).get("subpath")) for v in spec["volumes"]] == [
            ("runtime-security-data", "/data/runtime-security", False, None),
            ("secrets", "/secrets/runtime-security", True, "runtime-security")]
        init_mounts = {v["source"]: (v["target"], bool(v.get("read_only")))
                       for v in services(cfg)["init"]["volumes"]}
        assert init_mounts["runtime-security-data"] == (
            "/mnt/volumes/runtime-security-data", True)
    assert ["runtime-security-data", "7102", "7102", "0750"] in read_table("volume-owners")
    assert ["/mnt/volumes/runtime-security-data"] in read_table("volume-mounts")


def test_the_exporter_token_is_generated_once_and_copied_to_bphome():
    """Plan Revision 6, call 8 for Task 1.8: init generates the token in the exporter's
    own directory; the shared-secrets table copies it to bphome's; project-state (the
    exporter's container since M4 slice S8) mounts only its own directory with its own group."""
    assert ["project-state", "token"] in read_table("secrets")
    assert ["project-state", "token", "bphome"] in read_table("shared-secrets")
    assert dict(read_table("secret-groups"))["project-state"] == "7006"
    spec = services(base())["project-state"]
    assert spec["group_add"] == ["7006"] and spec["user"] == "7300:7300"
    assert [v["target"] for v in secret_mounts(spec)] == ["/secrets/project-state"]


def test_the_a2a_gateway_key_is_generated_in_its_own_directory_and_copied_for_delegation_alone():
    """Task 2.7: init generates the gateway's API key in a2a-gateway's own directory, with its
    own group; a2a-gateway's container (plan Revision 8) mounts only that directory and adds
    only that group. Its one copy is in memory-delegation (plan task G5), which no container
    mounts by default (test_delegation_switch.py); the home app's light reads the gateway's check
    through its own stack-gateway, never the key."""
    assert [r for r in read_table("secrets") if r[0] == "a2a-gateway"] == [["a2a-gateway", "api-key"]]
    assert [r for r in read_table("shared-secrets") if r[0] == "a2a-gateway"] == [
        ["a2a-gateway", "api-key", "memory-delegation"]]
    assert dict(read_table("secret-groups"))["a2a-gateway"] == "7008"
    spec = services(base())["a2a-gateway"]
    assert spec["group_add"] == ["7008"] and spec["user"] == "7101:7101"
    assert [v["target"] for v in secret_mounts(spec)] == ["/secrets/a2a-gateway"]
    assert "7008" in services(base())["init"]["group_add"]


def test_the_audit_token_is_copied_from_event_router_to_a2a_gateway():
    """Plan Revision 8, call 5: a2a-gateway sends its audit events to event-router with
    event-router's token. The token stays generated in event-router's own directory; init
    copies it into a2a-gateway's (a2a-gateway/event-router-token), the only copy that goes
    there, so a2a-gateway still mounts only its own directory and has only its own group.
    event-router's gateway lets a2a-gateway through (REACH)."""
    assert ["event-router", "token"] in read_table("secrets")
    # The AAB release adds the gateway's one other copy: the broker's pep token.
    assert [r for r in read_table("shared-secrets") if r[2] == "a2a-gateway"] == [
        ["event-router", "token", "a2a-gateway"], ["authz-broker", "pep-token", "a2a-gateway"]]
    # Task 2.5 adds metrics-engine's copy of event-router's token, v1.0.8 agent-economics'.
    assert [r for r in read_table("shared-secrets") if r[0] == "event-router"] == [
        ["event-router", "token", "a2a-gateway"], ["event-router", "token", "metrics-engine"],
        ["event-router", "token", "agent-economics"]]
    spec = services(base())["a2a-gateway"]
    assert spec["group_add"] == [dict(read_table("secret-groups"))["a2a-gateway"]]
    assert dict(read_table("secret-groups"))["event-router"] not in spec["group_add"]
    assert [v["target"] for v in secret_mounts(spec)] == ["/secrets/a2a-gateway"]
    allow = services(base())["event-router"]["environment"]["BP_GATEWAY_ALLOW"].split(",")
    assert "a2a-gateway" in allow


def test_metrics_engine_has_its_own_directory_volume_and_group():
    """Task 2.5, plan Revision 8: metrics-engine's API token is generated in its own
    directory, which its own container mounts, alone, with its own group. Its pull of the
    routing log reads init's copy of event-router's token from that directory (the
    component's EVENT_ROUTER_TOKEN_FILE), the only copy that goes there, and bphome gets a
    copy of the API token. Its SQLite store is its own volume, written by its own uid
    (call 2: 7103) and mounted read-only by init for the ownership step."""
    assert [r for r in read_table("secrets") if r[0] == "metrics-engine"] == [
        ["metrics-engine", "api-token"]]
    assert [r for r in read_table("shared-secrets") if r[2] == "metrics-engine"] == [
        ["event-router", "token", "metrics-engine"]]
    assert [r for r in read_table("shared-secrets") if r[0] == "metrics-engine"] == [
        ["metrics-engine", "api-token", "bphome"]]
    groups = dict(read_table("secret-groups"))
    assert groups["metrics-engine"] == "7012"
    spec = services(base())["metrics-engine"]
    assert spec["group_add"] == ["7012"] and spec["user"] == "7103:7103"
    assert groups["event-router"] not in spec["group_add"]
    assert [v["target"] for v in secret_mounts(spec)] == ["/secrets/metrics-engine"]
    data = [v for v in spec["volumes"] if v.get("source") == "metrics-engine-data"]
    assert [(v["target"], bool(v.get("read_only"))) for v in data] == [
        ("/data/metrics-engine", False)]
    init = {v["source"]: v for v in services(base())["init"]["volumes"]}
    assert init["metrics-engine-data"]["target"] == "/mnt/volumes/metrics-engine-data"
    assert init["metrics-engine-data"]["read_only"] is True
    assert "7012" in services(base())["init"]["group_add"]
    assert ["metrics-engine-data", "7103", "7103", "0750"] in read_table("volume-owners")


def test_metrics_engine_pulls_from_event_router_through_its_gateway():
    """Plan Revision 8, calls 3 to 5: metrics-engine's pull of the routing log crosses
    containers. It reaches event-router only through event-router's gateway (relay :8180),
    which lets metrics-engine through; it reads its own copy of the token, never
    event-router's directory; and nothing lets event-router, or anything but front, into
    metrics-engine (Task 2.4 adds event-router later) but bphome, the home app, for its light
    and the outcomes panel (Milestone 3, slice S1)."""
    cfg = base()
    router = services(cfg)["event-router"]["environment"]["BP_GATEWAY_ALLOW"].split(",")
    # Task 2.7 lets a2a-gateway through as well (its audit events); Milestone 3 bphome.
    # v1.0.8: agent-economics, which hands it each recorded estimate.
    assert router == ["front", "bphome", "a2a-gateway", "metrics-engine", "agent-economics"]
    assert services(cfg)["metrics-engine"]["environment"]["BP_GATEWAY_ALLOW"] == "front,bphome"
    assert ["event-router", "token", "metrics-engine"] in read_table("shared-secrets")
    assert not [s for s in strings_of(services(cfg)["metrics-engine"])
                if "/secrets/event-router" in s or ":8085" in s]


def test_nothing_in_compose_chooses_where_metrics_engine_sends_a_credential():
    """Step A review 5, finding 1, for metrics-engine: its check, its launcher and the
    component's pull send their tokens only to constants in the image's scripts (127.0.0.1:8086,
    event-router:8180), and the launcher sets the component's EVENT_ROUTER_URL from its
    constant. Compose carries no address for any of them: the container's environment is
    exactly its gateway's three variables, in the release, the dev and the test
    configuration, with old and proxy variables set in the shell that runs compose, and no
    env_file."""
    expected = {"BP_SERVICE": "metrics-engine", "BP_GATEWAY_FORWARD": "8180:8086",
                "BP_GATEWAY_ALLOW": "front,bphome"}
    shell = {name: "http://127.0.0.1:9" for name in (
        "EVENT_ROUTER_URL", "BP_EVENT_ROUTER_URL", "BP_METRICS_ENGINE_URL", "HTTP_PROXY",
        "http_proxy", "ALL_PROXY")}
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env()),
                config("compose.yaml", **shell),
                config("compose.yaml", "compose.test.yaml", **shell)):
        spec = services(cfg)["metrics-engine"]
        assert spec["environment"] == expected, spec["environment"]
        assert not spec.get("env_file")


# Task 2.4 (2026-11-17): no bridge is wired in release one. event-router v1.1.3's router
# posts webhooks with no header at all (app/main.py _dispatch_webhook), and its bridge
# daemon (runtime/bridge-daemon.py, not staged) sends runtime-security no token and takes
# metrics-engine's backfill secret and URL only from its environment; the owner's rules
# forbid both, so the fix belongs in the component. Until a release can send each target
# its own token from a file, to a constant address, event-router's container is given no
# bridge setting: these are every variable through which the component's router, bridge
# or hook would reach metrics-engine, runtime-security or agent-economics (Revision 9,
# open call 11, option (a): ECONOMICS_EVENTS_URL stays unset).
EVENT_ROUTER_ENV = {"BP_SERVICE": "event-router", "BP_GATEWAY_FORWARD": "8180:8085",
                    "BP_GATEWAY_ALLOW": "front,bphome,a2a-gateway,metrics-engine,agent-economics"}
BRIDGE_VARIABLES = ("METRICS_ENGINE_BASE_URL", "METRICS_BACKFILL_HMAC_SECRET",
                    "METRICS_BACKFILL_ENABLED", "RUNTIME_SECURITY_URL", "ECONOMICS_EVENTS_URL",
                    "ECONOMICS_TOKEN_PATH", "ECONOMICS_DSN", "EVENT_ROUTER_BASE_URL",
                    "DATA_PLANE_DSN", "N8N_BASE_URL", "CONDUCTOR_STATE_DIR")


def bridge_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """event-router's environment is exactly its gateway's three variables, with no env_file,
    and no container's environment names a bridge variable. Names only, never values."""
    out = []
    spec = services(cfg)["event-router"]
    env = spec.get("environment") or {}
    if env != EVENT_ROUTER_ENV:
        out.append(f"event-router: environment holds {sorted(env)}, expected exactly "
                   f"{sorted(EVENT_ROUTER_ENV)}")
    if spec.get("env_file"):
        out.append("event-router: reads an env_file")
    for name, other in services(cfg).items():
        for key in sorted(set(other.get("environment") or {}) & set(BRIDGE_VARIABLES)):
            out.append(f"{name}: sets the bridge variable {key}")
    return out


def test_no_bridge_setting_reaches_event_router():
    """Task 2.4, Revision 9 open call 11 (a): in the release, the dev and the test
    configuration, and with every bridge variable set in the shell that runs compose,
    event-router's container gets only its gateway's variables and no container gets a
    bridge variable."""
    shell = {name: "http://127.0.0.1:9" for name in BRIDGE_VARIABLES}
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env()),
                config("compose.yaml", **shell),
                config("compose.yaml", "compose.test.yaml", **shell)):
        assert bridge_violations(cfg) == []


def test_no_target_token_is_copied_to_event_router():
    """Task 2.4: no bridge is wired, so no `<target> <token-name> event-router` row exists:
    event-router's directory holds its own token and nothing copied in, and neither target
    lets event-router through its gateway (REACH). A copy nothing reads would only be one
    more place a target's credential can leak from."""
    assert [r for r in read_table("secrets") if r[0] == "event-router"] == [["event-router", "token"]]
    assert [r for r in read_table("shared-secrets") if r[2] == "event-router"] == []
    assert [r for r in read_table("derived-secrets") if r[0] == "event-router"] == []
    for target in ("metrics-engine", "runtime-security"):
        assert "event-router" not in REACH[target], target


def test_docs_portal_token_is_its_own_and_reaches_only_bphome():
    """Task 2.10: init generates docs-portal's token in its own directory (group 7015);
    docs-portal's container (plan Revision 8) mounts only that directory, read-only, and
    stays the token's owner. Task 3.4 (docs/trust.md, option 1 through the front door): one
    copy, to bphome's own directory (shared-secrets, group 7005), which the home app's
    /auth/docs-portal answer gives Caddy; front holds none (tests/unit/test_front_door_trust.py
    pins the rest of the wiring). No other container holds it."""
    assert [r for r in read_table("secrets") if r[0] == "docs-portal"] == [["docs-portal", "token"]]
    assert dict(read_table("secret-groups"))["docs-portal"] == "7015"
    assert [r for r in read_table("shared-secrets") if "docs-portal" in (r[0], r[2])] == [
        ["docs-portal", "token", "bphome"]]
    spec = services(base())["docs-portal"]
    assert spec["user"] == "7105:7105"
    # Its token's group, and the work group for reading /work (WORK_OWNER), nothing else.
    assert spec["group_add"] == ["7015", "7300"]
    assert [v["target"] for v in secret_mounts(spec)] == ["/secrets/docs-portal"]
    assert "7015" in services(base())["init"]["group_add"]


def test_compliance_secrets_stay_in_its_own_directory():
    """Task 2.3: init writes bpcd's secrets in compliance's own directory (group 7011, the
    step A spec's allocation): the admin password and TOTP secret and two seeds (generated),
    and the two token files bpcd reads, derived from the seeds with bpcd's prefixes (bpci_
    ingest, bpcr_ read-only summary; prefixed-secrets). The compliance container (plan
    Revision 8) mounts that one directory, read-only, with only that group. Nothing is
    copied in; the home app gets two copies: the identity key, and the summary token for
    the figures on its Compliance page. Who else gets the TOTP secret (its QR) is Milestone 3's. Each later
    reader is one shared-secrets row."""
    # W12 (2026-11-23): plus identity-key, which bpcd verifies X-Bp-Identity with.
    assert sorted(r[1] for r in read_table("secrets") if r[0] == "compliance") == [
        "admin-password", "identity-key", "ingest-seed", "summary-seed", "totp-secret"]
    assert sorted(r[1] for r in read_table("derived-secrets") if r[0] == "compliance") == [
        "ingest-token", "summary-token"]
    assert [tuple(r) for r in read_table("prefixed-secrets")] == [
        ("compliance", "ingest-token", "ingest-seed", "bpci"),
        ("compliance", "summary-token", "summary-seed", "bpcr")]
    # Its identity key, to bphome, which signs (W12), and its read-only summary token.
    assert [r for r in read_table("shared-secrets") if "compliance" in (r[0], r[2])] == [
        ["compliance", "identity-key", "bphome"],
        ["compliance", "summary-token", "bphome"]]
    assert dict(read_table("secret-groups"))["compliance"] == "7011"
    for cfg in (base(), merged()):
        spec = services(cfg)["compliance"]
        # 7018 (W12c): the step-up volume's group, read-only (SHARES).
        assert spec["user"] == "7104:7104" and spec["group_add"] == ["7011", "7018"]
        assert [(v["target"], v.get("read_only"), (v.get("volume") or {}).get("subpath"))
                for v in secret_mounts(spec)] == [("/secrets/compliance", True, "compliance")]
        assert "7011" in services(cfg)["init"]["group_add"]


def test_compliance_data_is_its_own_volume():
    """Task 2.3 (plan Revision 8, call 2): bpcd's ledger, keys and documents live on the
    compliance-data volume at /data/compliance (bpcd's own data directory is its bpcd/,
    which bpcd init makes 0700), written only by the compliance container (7104, the
    services table's uid), read-only in init for the volume check."""
    users = {}
    for name, spec in services(base()).items():
        for vol in spec.get("volumes") or []:
            if vol.get("source") == "compliance-data":
                users[name] = (vol["target"], bool(vol.get("read_only")))
    assert users == {"compliance": ("/data/compliance", False),
                     **{n: ("/mnt/volumes/compliance-data", True) for n in INIT_TWINS}}
    owners = {r[0]: tuple(r[1:]) for r in read_table("volume-owners")}
    assert owners["compliance-data"] == ("7104", "7104", "0750")
    assert ["/mnt/volumes/compliance-data"] in read_table("volume-mounts")


def test_nothing_in_compose_chooses_where_compliance_sends_a_credential():
    """Owner rulings (2026-11-17) for compliance: its check, its setup and bpcd itself name
    their address, their data directory and every secret path as constants in the image's
    scripts. Compose carries none of them, and nothing that would turn on an outbound
    integration (a GitHub token): the container's environment is exactly its gateway's three
    variables in the release, the dev and the test configuration, with such variables set in
    the shell that runs compose, and no env_file."""
    expected = {"BP_SERVICE": "compliance", "BP_GATEWAY_FORWARD": "8180:8740",
                "BP_GATEWAY_ALLOW": "front,bphome"}
    shell = {name: "http://127.0.0.1:9" for name in (
        "BP_BPCD_URL", "BP_BPCD", "BPCD_DATA_DIR", "BPC_GITHUB_TOKEN", "BP_COMPLIANCE_DATA",
        "BP_COMPLIANCE_SECRETS", "HTTP_PROXY", "https_proxy", "ALL_PROXY")}
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env()),
                config("compose.yaml", **shell),
                config("compose.yaml", "compose.test.yaml", **shell)):
        spec = services(cfg)["compliance"]
        assert spec["environment"] == expected, spec["environment"]
        assert not spec.get("env_file")


def test_postgres_initdb_uses_scram_for_every_connection():
    """initdb's default is trust, which put "127.0.0.1/32 trust" ahead of the SCRAM line
    and let the health check pass with any password (found 2026-11-08)."""
    env = services(base())["postgres"]["environment"]
    assert env["POSTGRES_INITDB_ARGS"] == "--auth=scram-sha-256"
    assert "POSTGRES_HOST_AUTH_METHOD" not in env


def test_secret_files_are_read_through_files_only():
    env = services(base())["postgres"]["environment"]
    assert env["POSTGRES_PASSWORD_FILE"] == "/secrets/postgres/superuser"
    assert "POSTGRES_PASSWORD" not in env
    for store, path in (("qdrant", "/run/qdrant/config.yaml"), ("valkey", "/run/valkey/valkey.conf")):
        script = " ".join(services(base())[store]["entrypoint"])
        assert "umask 077" in script and f"> {path}" in script, store
        assert path.rsplit("/", 1)[0] in tmpfs_paths(services(base())[store]), store


def tmpfs_paths(spec: dict) -> set[str]:
    """The mount paths of a service's tmpfs entries ("PATH" or "PATH:OPTIONS")."""
    return {entry.split(":", 1)[0] for entry in spec.get("tmpfs") or []}


def tmpfs_options(spec: dict) -> dict[str, dict[str, str]]:
    """Per tmpfs path, its key=value mount options (empty for a plain entry)."""
    out: dict[str, dict[str, str]] = {}
    for entry in spec.get("tmpfs") or []:
        path, _, opts = entry.partition(":")
        out[path] = dict(o.split("=", 1) for o in opts.split(",") if "=" in o)
    return out


def test_tmpfs_owner_options_match_the_service_user():
    """A tmpfs that names an owner names the service's own uid:gid, mode 0700."""
    for name, spec in services(base()).items():
        uid, gid = spec["user"].split(":")
        for path, opts in tmpfs_options(spec).items():
            if "uid" in opts or "gid" in opts:
                assert (opts.get("uid"), opts.get("gid"), opts.get("mode")) == (uid, gid, "0700"), \
                    (name, path, opts)


def role_containers(cfg: dict) -> dict[str, dict[str, dict]]:
    """Per own role, every container that runs its image (plan Revision 8, call 11)."""
    out: dict[str, dict[str, dict]] = {}
    for role, builder in ROLE_BUILDER.items():
        image = services(cfg)[builder]["image"]
        out[role] = {n: s for n, s in services(cfg).items() if s.get("image") == image}
    return out


def python_service_containers(cfg: dict) -> dict[str, dict]:
    """Every container that runs the -python-services image (plan Revision 8, call 1)."""
    return role_containers(cfg)["python-services"]


def service_containers(cfg: dict) -> dict[str, dict]:
    """Every service container of a gateway role image (-python-services, -node-services):
    the gateway runs one service in each. The one-shots of those images are not among them."""
    roles = role_containers(cfg)
    return {n: s for role in SERVICE_TREES for n, s in roles[role].items() if n not in ONE_SHOT}


def service_tree(cfg: dict, name: str) -> Path:
    roles = role_containers(cfg)
    (role,) = [r for r in SERVICE_TREES if name in roles[r]]
    return SERVICE_TREES[role]


def test_no_tmpfs_is_exec():
    """Milestone 3, slice S1: nothing in the stack runs s6 any more (front is Caddy alone,
    with Docker's own init as PID 1), so no tmpfs carries the exec option: Docker's default,
    noexec, holds for every one, and no container has a writable path it can run a binary
    from. Until this slice front's /run was the one exception (s6-overlay execs
    /run/s6/basedir/bin/init, found 2026-11-08). Every service container of the gateway role
    images (-python-services, -node-services), and front, has exactly one tmpfs, a plain
    /tmp, and init: true."""
    for files in (("compose.yaml",), ("compose.yaml", "compose.test.yaml")):
        cfg = config(*files)
        for name, spec in services(cfg).items():
            for entry in spec.get("tmpfs") or []:
                _, _, opts = entry.partition(":")
                assert "exec" not in opts.split(","), (name, entry)
        front = services(cfg)["front"]
        assert front["tmpfs"] == ["/tmp"], front.get("tmpfs")
        assert front.get("init") is True
        assert front["user"] == "7200:7200"
        containers = service_containers(cfg)
        assert set(python_service_containers(cfg)) & set(containers), \
            "no container runs the -python-services image"
        for name, spec in containers.items():
            assert spec["tmpfs"] == ["/tmp"], (name, spec.get("tmpfs"))
            assert spec.get("init") is True, name
            # The gateway, the entrypoint, starts the one service compose names (call 1).
            env = spec.get("environment") or {}
            assert (service_tree(cfg, name) / env.get("BP_SERVICE", "-") / "run").is_file(), \
                (name, env)
            assert re.fullmatch(r"8180:[0-9]+", env.get("BP_GATEWAY_FORWARD", "")), (name, env)


# --- one container per service (plan Revision 8) ----------------------------------------

# Call 2: the uid of each service container (the -python-services image's table
# images/python-services/rootfs/opt/bp/etc/services) and the port its service binds on its
# own loopback; the gateway relays :8180 to it and answers health on :8099.
# Task 2.2, M4: memory, the -node-services image's table (7500), its bridge on 5681; M8:
# memory-dashboard, the -python-services table's 7106, the dashboard on 8092. Milestone 3,
# slice S1: bphome, the home app, 7108 on 8001. The merge of Milestone 3: ollama-relay, M10's
# relay in its own container (front is Caddy alone), 7109 on 11434, the port it had in front.
# Task 4.10: egress, 7110 on 3128 (spec M4, section 2 table; 7109 until the merge of
# Milestone 2 gave 7109 to ollama-relay, conductor 2026-11-19).
SERVICE_UIDS = {"event-router": "7100", "a2a-gateway": "7101", "runtime-security": "7102",
                "metrics-engine": "7103", "compliance": "7104", "docs-portal": "7105",
                "memory": "7500", "memory-dashboard": "7106", "bphome": "7108",
                "ollama-relay": "7109", "egress": "7110", "memory-mcp": "7501",
                # The AAB release: the broker, 7111 (services table), on 8440.
                "authz-broker": "7111",
                # v1.0.8: the cost service, the Node image's 7503, its narrow door on 5683.
                "agent-economics": "7503"}
LOOPBACK_PORTS = {"event-router": 8085, "a2a-gateway": 8100, "runtime-security": 8093,
                  "metrics-engine": 8086, "compliance": 8740, "docs-portal": 8094,
                  "memory": 5681, "memory-dashboard": 8092, "bphome": 8001,
                  "ollama-relay": 11434, "egress": 3128, "memory-mcp": 5682,
                  "authz-broker": 8440, "agent-economics": 5683}
# Call 4: who may reach each service through its gateway (BP_GATEWAY_ALLOW), only what is
# built. A component task adds its callers (Task 2.7 adds a2a-gateway to event-router,
# Task 2.4 adds event-router to its targets).
# front, Caddy: every service it relays an /api/<svc>/* route to (event-router, a2a-gateway,
# runtime-security, metrics-engine, docs-portal, compliance), and bphome, the home routes.
# Milestone 3, slice S1: the home app left front's container, so each gateway whose health
# it reads (:8099) names bphome as well. One allow list covers both of a gateway's listeners,
# so bphome reaches the relays too, exactly as the shared front container did. bphome's own
# gateway lets only front (Caddy) in; the home app reads it on loopback.
# event-router: a2a-gateway sends its audit events there (Task 2.7, plan Revision 8, call 4),
# and metrics-engine pulls the routing log from it (Task 2.5, GET /events every minute with
# its copy of event-router's token). metrics-engine: front (Caddy's /api/metrics-engine/*)
# and bphome (its light and the System view's outcomes panel); Task 2.4 adds event-router.
# runtime-security (Task 2.8): front and bphome, until Task 2.4 adds event-router.
# Task 2.4 is blocked on the component (2026-11-17, BRIDGE_VARIABLES above): event-router
# v1.1.3 cannot send either target a token from a file, so neither lets it through yet.
# docs-portal: front and bphome (Task 2.10; Caddy's /docs/*, /api/docs-portal/* until W12).
# compliance: front and bphome (Task 2.3; Caddy's /api/compliance/readyz and /v1/summary).
# memory (M4): bphome only. Its one caller on Milestone 2 was the home app inside front's
# container (the light), and Caddy routes none of its paths, so front left its list with the
# home app (the merge of Milestone 3, 2026-11-18). memory-dashboard (M8): bphome (its light and
# the Memory panel's numbers, M11) and, since W12 (2026-11-23), front again, for Caddy's
# /memory/* route; its trusted-header sign-in makes this list the trust boundary
# (test_memory_dashboard_runtime.py).
# ollama-relay (M10, its own container since the same merge): memory and memory-dashboard,
# which call Ollama through it, and bphome, which reads its health for the light; since Task
# 4.3 workspace, whose validation-gate judge calls Ollama through it (spec M4, N15 a).
# egress (Task 4.10): the terminal and the Claude Code installer (spec M4, Task 4.10), and
# bphome first: its light reads the gateway's :8099, which the same list guards, and bphome
# already has its own route out on edge (Task 3.3), so the relay gives it nothing new. front
# was named here while the home app ran in front's container; Caddy relays nothing to egress,
# so since the merge of Milestone 3 front is not on the list (docs/m4-test-rules.md).
# authz-broker (the AAB release): a2a-gateway, its one policy enforcement point, which asks
# it for a decision before every invoke, and bphome, which reads its health for the light.
# Since the owner's decision DEC-17, option (a) (2026-12-17), front too: Caddy's read-only
# console route (/authz/console/ and the console's own reads); the operator still changes the
# policy with authz-broker-admin inside the container (docs/trust.md).
# a2a-gateway: memory only with the owner's compose.delegation.yaml (plan task G5,
# test_delegation_switch.py).
REACH = {"event-router": ["front", "bphome", "a2a-gateway", "metrics-engine",
                          "agent-economics"],
         "authz-broker": ["front", "bphome", "a2a-gateway"],
         "a2a-gateway": ["front", "bphome"], "runtime-security": ["front", "bphome"],
         "metrics-engine": ["front", "bphome"], "compliance": ["front", "bphome"],
         "docs-portal": ["front", "bphome"], "memory": ["bphome"],
         "memory-dashboard": ["front", "bphome"], "bphome": ["front"],
         "ollama-relay": ["bphome", "memory", "memory-dashboard", "memory-mcp", "workspace"],
         "egress": ["bphome", "workspace", "claude-install"],
         # F3: memory's MCP server for the terminal: workspace (bp-memory-mcp), and bphome,
         # whose light reads the gateway's :8099, which the same list guards.
         "memory-mcp": ["bphome", "workspace"],
         # v1.0.8: workspace sends the terminal's token counts; bphome reads its light. Never
         # front: the cost service has no route at the front door.
         "agent-economics": ["bphome", "workspace"]}
# The networks of a service container when they are not internal alone: the home app also
# asks the exporter (project-state) on work and, since Task 3.3, the user's Ollama through edge,
# and since slice S9 the terminal's light on agent. The Ollama relay (M10) reaches the user's
# Ollama through edge, and nothing on work, and is on agent for the terminal's judge (Task
# 4.3); egress is the workspace's way out (Task 4.10). C5.3: the home app is the one service
# on xdr, AgentXDR's way in (tests/unit/test_agentxdr_beside.py). G6: and on web-health, for
# the Page converter light.
SERVICE_NETWORKS = {"bphome": {"edge", "internal", "work", "agent", "xdr", "web-health"},
                    "ollama-relay": {"edge", "internal", "agent"},
                    "egress": {"edge", "install", "agent"},
                    # F3: internal for the stores and the Ollama relay, agent where the
                    # terminal reaches its gateway; both internal, so no way out.
                    "memory-mcp": {"internal", "agent"},
                    # v1.0.8: the same two, for its stores and for the terminal's counts.
                    "agent-economics": {"internal", "agent"},
                    # G6: web, where the page-read route reaches markdown-for-agents;
                    # internal, so no way out.
                    "a2a-gateway": {"internal", "web"}}
# The one service container that holds no secret and keeps no state (the merge of Milestone
# 3): the Ollama relay reads no credential and sends none. It mounts nothing but, since W12
# (2026-11-23), the settings volume, read-only: the setup page's Ollama address (SHARES).
MOUNTS_NOTHING = {"ollama-relay"}
# Service containers that hold no credential and so mount no secrets directory (Task 4.10).
# G6: markdown-for-agents too (the component's own image, not a gateway service container): no
# secret, no volume, nothing init writes; it waits for init alone (DEPENDS) and touches no data
# while a restore loads (restore_chain_violations).
CREDENTIAL_FREE = {"egress", "markdown-for-agents"}
# The uids containers share by design: the init image's three one-shots as 7000 (init,
# pre-init and firststart; Revision 7 and Task 8.1), and the home app's with judge-dir (Marc's
# ruling (6), 2026-11-20: the owner of bphome-data's root makes its judge/ as itself, so no
# chown step and no capability).
SHARED_UIDS = ({"init", "pre-init", "firststart"}, {"bphome", "judge-dir"})


def table_of(path: Path) -> dict[str, str]:
    rows = [line.split() for line in path.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    assert all(len(r) == 2 for r in rows), rows
    return dict(rows)


def image_services_table() -> dict[str, str]:
    """The services tables of both gateway role images (-python-services, -node-services)."""
    py = table_of(PY_ROOTFS / "opt" / "bp" / "etc" / "services")
    node = table_of(NODE_ROOTFS / "opt" / "bp" / "etc" / "services")
    assert not set(py) & set(node), (py, node)
    return {**py, **node}


# Task 2.2, M6: the -node-services image's one-shots, each with its own uid.
ONESHOT_UIDS = {"memory-setup": "7502", "economics-setup": "7504"}


def test_one_service_per_container():
    """Calls 1 and 5: each -python-services container names itself in BP_SERVICE (the gateway
    runs exactly that service), mounts exactly its own secrets directory, has Docker's init as
    PID 1, and no string it sees at start names another service's secrets, data or service
    directory. Its only other volume is its own <name>-data (bphome-data for bphome, since
    Task 3.1), except bphome's read-only view of the first-start markers
    (state_mount_violations pins its shape) and docs-portal's read-only /work (Task 2.10).
    The Ollama relay (MOUNTS_NOTHING) mounts no secrets directory, as it has no secret, and
    no volume but the settings volume, read-only (W12). bphome and compliance also mount
    their share volumes (SHARES)."""
    names = set(SERVICE_UIDS) | set(image_services_table()) | set(ONESHOT_UIDS)
    for cfg in (base(), merged()):
        containers = service_containers(cfg)
        assert set(containers) == set(SERVICE_UIDS)
        for name, spec in containers.items():
            env = spec.get("environment") or {}
            assert env.get("BP_SERVICE") == name, (name, env)
            assert (service_tree(cfg, name) / name / "run").is_file(), name
            assert spec.get("init") is True, name
            if name in MOUNTS_NOTHING:
                assert spec.get("volumes") == [{"type": "volume", "source": "settings",
                                                "target": "/settings", "read_only": True}] \
                    and name not in SECRET_DIRS, (name, spec)
                continue
            mounts = [(m["target"], m.get("read_only"), (m.get("volume") or {}).get("subpath"))
                      for m in secret_mounts(spec)]
            if name in CREDENTIAL_FREE:
                # Stricter than one own directory: none at all, and no secret group.
                assert mounts == [] and name not in SECRET_DIRS, name
                assert not spec.get("group_add"), name
            else:
                assert mounts == [(f"/secrets/{name}", True, name)], name
                assert SECRET_DIRS[name] == name
            seen = strings_of(spec) + [str(v.get("target", "")) for v in spec.get("volumes") or []]
            for other in names - {name}:
                path = re.compile(rf"/(?:secrets|data|opt/bp/services)/{re.escape(other)}(?![a-z0-9-])")
                assert not [s for s in seen if path.search(s)], (name, other)
            for vol in spec.get("volumes") or []:
                if vol.get("source") == "state":
                    assert name == "bphome", (name, vol)
                elif vol.get("source") == "approval-decisions":
                    # Task 5.2: the home app writes the governance decisions.
                    assert name == "bphome" and vol["target"] == "/data/approvals/decisions" \
                        and not vol.get("read_only"), (name, vol)
                elif vol.get("source") == "approval-requests":
                    # Task 4.5: the home app reads bp's requests, read-only.
                    assert name == "bphome" and vol["target"] == "/data/approvals/requests" \
                        and vol.get("read_only") is True, (name, vol)
                elif vol.get("source") in SHARES:
                    # W12c and W12: the home app's two hand-over volumes, pinned by
                    # test_the_share_volumes_reach_only_the_home_app_and_their_one_reader.
                    assert name in ("bphome", SHARES[vol["source"]][2]), (name, vol)
                elif vol.get("source") == "work" and name in WORK_READERS:
                    # docs-portal's DOCS_ROOT (Task 2.10): the work volume, read-only, whole.
                    assert (vol["target"], vol.get("read_only"), vol.get("volume")) == \
                        (WORK_READERS[name], True, None), (name, vol)
                elif vol.get("source") == "authz-broker-data" and name == "a2a-gateway":
                    # The AAB release: the gateway reads the broker's published node id, the
                    # public/ folder alone, read-only, never the seed or the ledger.
                    assert (vol["target"], vol.get("read_only"), vol.get("volume")) == \
                        ("/aab", True, {"subpath": "public"}), (name, vol)
                elif vol.get("source") != "secrets":
                    assert vol["source"] == f"{name}-data" and vol["target"] == f"/data/{name}", \
                        (name, vol)


def test_service_uids_are_distinct_and_match_the_image_table():
    """Call 2: compose user: equals the image's services table (uid = gid) for every
    -python-services container; no two containers share a uid except init and firststart;
    no service uid is a secret group."""
    assert image_services_table() == SERVICE_UIDS
    assert table_of(NODE_ROOTFS / "opt" / "bp" / "etc" / "oneshots") == ONESHOT_UIDS
    cfg = base()
    for name, spec in service_containers(cfg).items():
        uid = SERVICE_UIDS[name]
        assert spec["user"] == f"{uid}:{uid}", (name, spec["user"])
    for name, uid in ONESHOT_UIDS.items():
        assert services(cfg)[name]["user"] == f"{uid}:{uid}", name
    uids: dict[str, list[str]] = {}
    # Our own containers. The vendor stores keep their images' users, pinned by VENDOR_USERS
    # (postgres and valkey are both uid 999 in their images; each still mounts only its own
    # secrets directory, with its own group).
    for name, spec in services(cfg).items():
        if name in STORES:
            continue
        uids.setdefault(spec["user"].split(":")[0], []).append(name)
    for uid, holders in uids.items():
        assert len(holders) == 1 or set(holders) in SHARED_UIDS, (uid, holders)
    gids = {gid for _, gid in read_table("secret-groups")}
    assert not gids & set(SERVICE_UIDS.values()) and not gids & set(ONESHOT_UIDS.values())
    assert not gids & set(uids), gids & set(uids)


def test_reachability_matches_the_design():
    """Calls 3 and 4: every service container's gateway relays :8180 to its own loopback port
    and answers health on :8099 (the default; nothing overrides it, nor where it listens),
    and BP_GATEWAY_ALLOW is exactly the design's reachability row. Each service joins only
    internal (bphome also work, for the exporter, and edge, for the Ollama check) and
    publishes nothing."""
    for cfg in (base(), merged()):
        for name, spec in service_containers(cfg).items():
            env = spec.get("environment") or {}
            assert env["BP_GATEWAY_FORWARD"] == f"8180:{LOOPBACK_PORTS[name]}", name
            assert "BP_GATEWAY_HEALTH" not in env and "BP_GATEWAY_LISTEN" not in env, name
            assert env["BP_GATEWAY_ALLOW"].split(",") == REACH[name], name
            assert set(spec["networks"]) == SERVICE_NETWORKS.get(name, {"internal"}), name
            assert not spec.get("ports") and not spec.get("expose"), name
    assert set(REACH) == set(SERVICE_UIDS) == set(LOOPBACK_PORTS)
    assert set(SERVICE_NETWORKS) <= set(SERVICE_UIDS)
    gateway = (PY_ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway").read_text()
    assert 'env.get("BP_GATEWAY_HEALTH", "8099")' in gateway
    assert 'env.get("BP_GATEWAY_LISTEN", "0.0.0.0")' in gateway


def test_authz_broker_admin_writes_are_pinned_off():
    """The owner's decision DEC-17, option (a) (2026-12-17): the broker's console is reachable
    through the front door read-only, and its writes stay on the CLI. compose pins
    AAB_ADMIN_WRITES to "0" on the broker (its launcher refuses any other value,
    test_authz_broker_runtime.py), so enroll and apply-grant answer 403 with the command to
    run; no other service sets it."""
    for cfg in (base(), merged()):
        for name, spec in services(cfg).items():
            env = spec.get("environment") or {}
            if name == "authz-broker":
                assert env.get("AAB_ADMIN_WRITES") == "0", env
            else:
                assert "AAB_ADMIN_WRITES" not in env, name


def test_qdrant_writable_tmpfs_carry_its_user():
    """Verified 2026-11-08: a plain tmpfs takes the mount point's owner, so qdrant (1000)
    could not create /qdrant/snapshots/tmp (panic) nor, after a restart,
    /run/qdrant/config.yaml. Both need the owner options."""
    opts = tmpfs_options(services(base())["qdrant"])
    for path in ("/run/qdrant", "/qdrant/snapshots"):
        assert opts[path] == {"uid": "1000", "gid": "1000", "mode": "0700"}, (path, opts)


# --- volumes and ownership -----------------------------------------------------------


def test_init_mounts_every_volume_and_only_secrets_writable():
    cfg = base()
    mounts = {v["source"]: v for v in services(cfg)["init"]["volumes"] if v["type"] == "volume"}
    # Task 8.2, review finding 3: every volume but the backups volume. init runs as 7000, the
    # owner of every archive, on every start, so it must not mount it; doctor checks it.
    assert set(mounts) == set(cfg["volumes"]) - {"backups"}
    for name, vol in mounts.items():
        assert bool(vol.get("read_only")) is (name != "secrets"), name


def test_volume_mounts_file_matches_init():
    targets = {v["target"] for v in services(base())["init"]["volumes"] if v["type"] == "volume"}
    listed = [r[0] for r in read_table("volume-mounts")]
    assert len(listed) == len(set(listed))
    assert set(listed) == targets


# Task 8.2 (bp backup, bp restore): the one-writer rule below is unchanged for every service.
# The rows here are its only exceptions, one per service, each a one-shot behind the
# compose profile "tools" (never started by `docker compose up`) with the one volume it may
# write besides that volume's own service, and why. A service that is not in this table, or
# a row whose service is not profile-gated, still breaks the rule; a row nothing uses fails
# too. The backups volume has no service of its own: only rows of this table write it.
TOOLS_PROFILE = "tools"
# Task 8.1: the profile of the upgrade command, whose one-shots back the data up before
# firststart migrates it. Its rows below are exceptions on the same terms: profile-gated
# one-shots, never started by a plain `docker compose up`.
UPGRADE_PROFILE = "upgrade"
EXCEPTION_PROFILES = ([TOOLS_PROFILE], [UPGRADE_PROFILE])
# The tools' group (volume-owners: backups 7000 7020 2770); only tools carry it.
BACKUP_GID = "7020"
_PART = "writes its part of a backup into the backups volume, as the uid that owns the data"
_MARK = ("reads its part of a restore from the backups volume and writes its mark there (the "
         "volume it restores is its own row)")
VOLUME_WRITER_EXCEPTIONS: dict[str, list[tuple[str, str]]] = {
    # bp restore: the only containers besides a volume's own service that write it, each as
    # that volume's own uid, and only after every target was found fresh.
    "restore-init": [("secrets", "bp restore puts /secrets back before init and the stores "
                                 "first start (the stores read their secrets at initdb)"),
                     ("backups", _MARK)],
    "restore-event-router": [("event-router-data", "bp restore puts the router's database "
                                                   "and archives back, as uid 7100"),
                             ("backups", _MARK)],
    "restore-bphome": [("bphome-data", "bp restore puts the home app's data back, as uid 7108"),
                       ("backups", _MARK)],
    "restore-workspace": [("work", "bp restore puts the user's projects back, as /work's "
                                   "owner 7400"),
                          ("backups", _MARK)],
    "restore-metrics-engine": [("metrics-engine-data", "bp restore puts metrics-engine's SQLite store back, as uid 7103"),
                       ("backups", _MARK)],
    "restore-runtime-security": [("runtime-security-data", "bp restore puts runtime-security's databases and reports back, as uid 7102"),
                       ("backups", _MARK)],
    "restore-compliance": [("compliance-data", "bp restore puts bpcd's ledger, keys and documents back, as uid 7104"),
                       ("backups", _MARK)],
    "restore-authz-broker": [("authz-broker-data", "bp restore puts the broker's decision ledger and policy back, as uid 7111"),
                       ("backups", _MARK)],
    "restore-memory": [("memory-data", "bp restore puts the proof engine's database and key pair back, as uid 7500"),
                       ("backups", _MARK)],
    # The backups volume: the archives and, during a run, the parts.
    "backup-begin": [("backups", "opens a backup run: clears a killed run's leftovers")],
    "backup-init": [("backups", _PART)],
    "backup-postgres": [("backups", _PART)],
    "backup-qdrant": [("backups", _PART)],
    "backup-event-router": [("backups", _PART)],
    "backup-bphome": [("backups", _PART)],
    "backup-workspace": [("backups", _PART)],
    "backup-metrics-engine": [("backups", _PART)],
    "backup-runtime-security": [("backups", _PART)],
    "backup-compliance": [("backups", _PART)],
    "backup-authz-broker": [("backups", _PART)],
    "backup-memory": [("backups", _PART)],
    "backup": [("backups", "writes the archive from the parts and removes them")],
    "restore-begin": [("backups", "unpacks the checked archive into the backups volume")],
    "restore-postgres": [("backups", _MARK)],
    "restore-qdrant": [("backups", _MARK)],
    "restore": [("backups", "marks phase one of a restore complete"),
                ("state", "records a restore of older data in /state/restored (Task 8.1, "
                          "review 1, finding 3: Go back), as uid 7000, the volume's owner")],
    "restore-stores-postgres": [("backups", "marks each database it has loaded")],
    "restore-stores-qdrant": [("backups", "marks each collection it has loaded")],
    "restore-stores": [("backups", "removes the unpacked parts when the restore is complete"),
                       ("state", "records that restore as loaded, as uid 7000")],
    # Task 8.1, review 2, finding 1: firststart's block for the restore's second phase
    # (`init stores-for-restore`), which waits for pre-init where firststart waits for init.
    "restore-store-steps": [("state", "first start's markers and log for the restore's second "
                                      "phase, and the version of a restore of this version, "
                                      "as uid 7000, the state volume's owner")],
    "archive": [("backups", "bp archive put stores an archive the owner copies in")],
    # Task 8.1, the profile upgrade: the same exporters, in front of firststart.
    "pre-upgrade-begin": [("backups", "opens the pre-upgrade run, or one with nothing to do")],
    "pre-upgrade-init": [("backups", _PART)],
    "pre-upgrade-postgres": [("backups", _PART)],
    "pre-upgrade-qdrant": [("backups", _PART)],
    "pre-upgrade-event-router": [("backups", _PART)],
    "pre-upgrade-bphome": [("backups", _PART)],
    "pre-upgrade-workspace": [("backups", _PART)],
    "pre-upgrade-metrics-engine": [("backups", _PART)],
    "pre-upgrade-runtime-security": [("backups", _PART)],
    "pre-upgrade-compliance": [("backups", _PART)],
    "pre-upgrade-authz-broker": [("backups", _PART)],
    "pre-upgrade-memory": [("backups", _PART)],
    "pre-upgrade": [("backups", "writes pre-upgrade-<old>.tar.zst from the parts"),
                    ("state", "records /state/pre-upgrade/<old>, the backup firststart needs "
                              "before it migrates; as uid 7000, the state volume's owner")],
}
# Volumes with no long-running writer: the backups volume (tools only).
NO_SERVICE_WRITER = {"backups"}
# A volume's second writer outside the profiles: the one-shot that runs as its owner (Marc's
# ruling (6), 2026-11-20: judge-dir makes bphome-data's judge/ on an older volume).
OWNER_ONE_SHOTS = {"bphome-data": "judge-dir"}
# Volumes whose one writer runs as the owner's uid but not its gid: /work, which the terminal's
# user bp writes (M4 slice S9) and whose group is the exporter's (test_volume_owners_match_each_
# writer, WORK_OWNER).
# W12c and W12 (2026-11-23): the two share volumes, which the home app writes as 7108 with the
# reader's group (7018, 7019) on each file.
WRITER_UID_ONLY = {"work", "step-up", "settings"}


def tools() -> dict:
    """The model with the tools profile enabled: every service, the one-shots of bp
    backup, bp restore and bp doctor included."""
    return config("compose.yaml", COMPOSE_PROFILES=TOOLS_PROFILE)


def upgrading() -> dict:
    """The model of the upgrade command (Task 8.1): the stack and the profile upgrade."""
    return config("compose.yaml", COMPOSE_PROFILES=UPGRADE_PROFILE)


def profiled() -> dict:
    """Every service of compose.yaml: both profiles enabled."""
    return config("compose.yaml", COMPOSE_PROFILES=f"{TOOLS_PROFILE},{UPGRADE_PROFILE}")


def volume_writer_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """One writer per volume: the service whose uid:gid volume-owners names. The only
    other writers are the rows of VOLUME_WRITER_EXCEPTIONS, each profile-gated and a
    one-shot. Holds on any model (default profile or tools)."""
    out = []
    owners = {vol: (uid, gid, mode) for vol, uid, gid, mode in read_table("volume-owners")}
    for vol in sorted(cfg.get("volumes") or {}):
        if vol not in owners:
            out.append(f"{vol}: no row in volume-owners")
            continue
        uid, gid, _mode = owners[vol]
        writers = [n for n, sp in services(cfg).items()
                   if any(v.get("source") == vol and not v.get("read_only")
                          for v in sp.get("volumes") or [])]
        # pre-init is init's block with another command (init_twin_violations pins it):
        # one writer with init, not a second one.
        writers = [n for n in writers if not (n == "pre-init" and "init" in writers)]
        # judge-dir (Marc's ruling (6), 2026-11-20) makes bphome-data's judge/ at every start,
        # as the volume's owner: a second writer by design, a one-shot of the default profile.
        co = OWNER_ONE_SHOTS.get(vol)
        if co in writers:
            spec = services(cfg)[co]
            if spec.get("user") != f"{uid}:{gid}" or spec.get("restart") != "no":
                out.append(f"{co} writes {vol} but is not a one-shot as its owner {uid}:{gid}")
            writers = [n for n in writers if n != co]
        regular = []
        for name in writers:
            spec = services(cfg)[name]
            if vol in [v for v, _why in VOLUME_WRITER_EXCEPTIONS.get(name, [])]:
                if spec.get("profiles") not in EXCEPTION_PROFILES:
                    out.append(f"{name} writes {vol} as an exception but is not behind the "
                               f"{TOOLS_PROFILE} or the {UPGRADE_PROFILE} profile")
                if spec.get("restart") != "no":
                    out.append(f"{name} writes {vol} as an exception but is not a one-shot")
            else:
                regular.append(name)
        if vol in NO_SERVICE_WRITER:
            if regular:
                out.append(f"{vol} is written by {regular}; no service may write it")
        elif len(regular) != 1:
            out.append(f"{vol} has {len(regular)} writers besides the named exceptions: "
                       f"{regular}")
        elif vol in WRITER_UID_ONLY:
            if services(cfg)[regular[0]]["user"].split(":")[0] != uid:
                out.append(f"{vol}: its writer {regular[0]} is not uid {uid}")
        elif services(cfg)[regular[0]]["user"] != f"{uid}:{gid}":
            out.append(f"{vol}: its writer {regular[0]} is not {uid}:{gid}")
    return out


def test_volume_owners_match_each_writer():
    cfg = base()
    rows = read_table("volume-owners")
    assert all(len(r) == 4 for r in rows), rows
    owners = {vol: (uid, gid, mode) for vol, uid, gid, mode in rows}
    # Task 8.2, review finding 3: no service `up` starts mounts the backups volume, so
    # compose leaves it out of this model; the tools profile's model has it.
    assert set(owners) == set(cfg["volumes"]) | {"backups"} == set(tools()["volumes"])
    for vol, (uid, gid, mode) in owners.items():
        if vol == "backups":
            # Task 8.2: the one root with a setgid bit, so that every part a tool writes
            # there, whichever uid it runs as, carries the tools' group.
            assert (uid, gid, mode) == ("7000", BACKUP_GID, "2770")
        elif vol in SHARES:
            # W12c and W12: the home app's, with the reader's group, setgid, closed to others.
            assert (uid, gid, mode) == ("7108", SHARES[vol][0], "2750"), vol
        else:
            assert re.fullmatch(r"0[0-7]{3}", mode), (vol, mode)
        assert int(mode, 8) & 0o007 == 0, f"{vol} is world-accessible"
        writers = [n for n, s in services(cfg).items()
                   if any(v.get("source") == vol and not v.get("read_only")
                          for v in s.get("volumes") or [])]
        # pre-init writes the secrets volume as init's twin (init_twin_violations).
        writers = [n for n in writers if not (n == "pre-init" and "init" in writers)]
        if vol == "work":
            # The terminal's user bp writes /work (M4 slice S9) and owns its root; its group is
            # the exporter's (0750), so the writer's uid is the owner's and each reader reads
            # through the group: the exporter as its own gid, docs-portal (Task 2.10) as an
            # added one.
            assert writers == ["workspace"], (vol, writers)
            assert (uid, gid, mode) == WORK_OWNER
            assert services(cfg)["workspace"]["user"].split(":")[0] == uid
            readers = [n for n, s in services(cfg).items() if n not in (*INIT_TWINS, "workspace")
                       and any(v.get("source") == vol for v in s.get("volumes") or [])]
            assert set(readers) == set(WORK_READERS), readers
            # Each reader has the volume's group: the exporter as its own gid, docs-portal
            # as an added one (Task 2.10).
            for r in readers:
                spec = services(cfg)[r]
                assert gid in {spec["user"].split(":")[1], *(spec.get("group_add") or [])}, r
            continue
        if vol in SHARES:
            # The home app writes it as its uid; the files carry the volume's group, which
            # bphome holds through group_add (SHARE_GROUPS).
            assert writers == ["bphome"], (vol, writers)
            spec = services(cfg)["bphome"]
            assert spec["user"].split(":")[0] == uid and gid in spec["group_add"], vol
            continue
        if vol == "bphome-data":
            # The home app, and since Marc's ruling (6) of 2026-11-20 judge-dir, the one-shot
            # that makes judge/ on an older volume: both as the volume's owner.
            assert sorted(writers) == ["bphome", "judge-dir"], (vol, writers)
            for w in writers:
                assert services(cfg)[w]["user"] == f"{uid}:{gid}", (vol, w)
            continue
        if vol == "backups":
            # Without the tools profile nothing writes it and nothing mounts it, init
            # included (review finding 3).
            assert writers == [], (vol, writers)
            assert [n for n, s in services(cfg).items()
                    if any(v.get("source") == vol for v in s.get("volumes") or [])] == []
            continue
        assert len(writers) == 1, (vol, writers)
        assert services(cfg)[writers[0]]["user"] == f"{uid}:{gid}", (vol, writers[0])
    assert owners["postgres-data"][2] == "0700", "initdb needs PGDATA at 0700"
    # The same rule as violations, on every model: with the tools profile, the upgrade
    # profile (Task 8.1) or both, the only extra writers are the named rows, and every row
    # is in use.
    every = profiled()
    for model in (cfg, tools(), upgrading(), every):
        assert volume_writer_violations(model) == []
    used = {(n, v.get("source")) for n, sp in services(every).items()
            for v in sp.get("volumes") or [] if not v.get("read_only")}
    for name, rows_ in VOLUME_WRITER_EXCEPTIONS.items():
        assert name in services(every) and name not in services(cfg), name
        for vol, why in rows_:
            assert (name, vol) in used, f"the exception {name} -> {vol} is not in use"
            assert why.strip(), (name, vol)
        # An excepted writer of a service's volume runs as that volume's own uid:gid.
        for vol, _why in rows_:
            if vol != "backups":
                assert services(every)[name]["user"] == ":".join(owners[vol][:2]), name
    # Task 4.1: the installer owns the binary's volume; the terminal (S9) reads it through
    # group 7401 and can write none of it. 0750, not the spec's 0755: no volume root is
    # world-accessible (the rule above).
    assert owners["claude-code"] == ("7401", "7401", "0750")
    # S9: the terminal's own two, bp's alone.
    assert owners["claude-config"] == owners["workspace-home"] == ("7400", "7400", "0700")
    # Task 5.2 and Task 4.5, lane 5's CORRECTION: no setgid bit, no mixed owner; each reader
    # gets the writer's group through group_add (READ_GROUPS).
    assert owners["approval-decisions"] == ("7108", "7108", "0750")
    assert owners["approval-requests"] == ("7400", "7400", "0750")


def test_claude_code_volume_has_one_writer_and_one_reader():
    """Task 4.1: claude-install writes /opt/claude-code; init mounts it read-only for the volume
    check, and so does pre-init, its twin (Task 8.1: the same mounts); since slice S9 the
    terminal mounts it read-only too and reads it through claude-install's group, 7401, its one
    added group; nobody else mounts it. Both images pre-create the mount point with the
    volume's owner, so a fresh volume gets 7401:7401 0750 whichever of them mounts it first."""
    for cfg in (base(), merged()):
        users = {n: (v["target"], bool(v.get("read_only")))
                 for n, s in services(cfg).items() for v in s.get("volumes") or []
                 if v.get("source") == "claude-code"}
        assert users == {"claude-install": ("/opt/claude-code", False),
                         "workspace": ("/opt/claude-code", True),
                         "init": ("/mnt/volumes/claude-code", True),
                         "pre-init": ("/mnt/volumes/claude-code", True)}
        assert "7401" in services(cfg)["workspace"]["group_add"]
        assert services(cfg)["workspace"]["group_add"] == WORKSPACE_GROUPS
        assert services(cfg)["claude-install"]["user"] == "7401:7401"
    dockerfile = (REPO_ROOT / "images" / "workspace" / "Dockerfile").read_text()
    assert re.search(r"install -d -o 7401 -g 7401 -m 0750 /opt/claude-code", dockerfile)


def test_firststart_is_the_init_image_running_the_store_steps():
    """Task 2.1, spec call 1: the second one-shot runs the init image (no build key of its
    own, never pulled in tests) with the one argument `stores`, as init's user, with only its
    own secret group, the state volume read-write and its own secrets directory read-only."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        init, fs = services(cfg)["init"], services(cfg)["firststart"]
        assert fs["image"] == init["image"]
        assert "build" not in fs
        assert fs["command"] == ["stores"] and not fs.get("entrypoint")
        assert fs["user"] == init["user"] == "7000:7000"
        assert fs["group_add"] == ["7007"]
        assert fs["tmpfs"] == ["/tmp"]
        assert not fs.get("ports") and not fs.get("expose") and not fs.get("environment")
        assert [(v["source"], v["target"], bool(v.get("read_only")),
                 (v.get("volume") or {}).get("subpath")) for v in fs["volumes"]] == [
            ("state", "/state", False, None), ("secrets", "/secrets/firststart", True, "firststart")]
    assert services(merged())["firststart"]["pull_policy"] == "never"


def test_state_volume_has_one_writer_and_the_init_image_owns_it():
    """Task 2.1, spec call 5: firststart writes /state; init mounts it read-only for the
    volume check. Its root is init's uid, 0700, made in the image at both mount points so a
    fresh volume gets that owner whichever container mounts it first (a mount point the image
    lacks is root 0755: measured 2026-11-15). Plan Revision 8, step A: the home app mounts
    only the marker directory, read-only, by subpath, for the first-start light (Milestone 3,
    slice S1: that is bphome's container; front mounts nothing of it)."""
    for cfg in (base(), merged()):
        users = {n: (v["target"], bool(v.get("read_only")), (v.get("volume") or {}).get("subpath"))
                 for n, s in services(cfg).items() for v in s.get("volumes") or []
                 if v.get("source") == "state"}
        assert users == {"firststart": ("/state", False, None),
                         **{n: ("/mnt/volumes/state", True, None) for n in INIT_TWINS},
                         "bphome": ("/state/firststart", True, "firststart")}
    assert ["state", "7000", "7000", "0700"] in read_table("volume-owners")
    dockerfile = (REPO_ROOT / "images" / "init" / "Dockerfile").read_text()
    assert re.search(r"mkdir -p /state && chown 7000:7000 /state && chmod 0700 /state",
                     dockerfile), "the init image does not pre-create /state"
    # Task 3.1 (spec open call 6): bphome starts before firststart has run, and Docker
    # refuses a subpath that does not exist, so the init image carries the marker directory
    # at init's mount point (the runner's owner and mode) and Docker copies it into the empty
    # volume at init's first mount. After the mount points are made, so the parent exists.
    premade = ("RUN mkdir /mnt/volumes/state/firststart && chown 7000:7000 "
               "/mnt/volumes/state/firststart \\\n && chmod 0755 /mnt/volumes/state/firststart\n")
    assert premade in dockerfile, "the init image does not pre-create the marker directory"
    assert dockerfile.index("volume-owners creates") < dockerfile.index(premade) \
        < dockerfile.index("\nUSER 7000:7000\n")


UPGRADE_CHAIN = {"pre-upgrade-begin", "pre-upgrade"}


def test_first_start_waits_for_the_pre_upgrade_backup_only_by_choice():
    """Task 8.1: firststart depends on pre-upgrade, the end of the backup taken before an
    upgrade, as an optional dependency: compose waits for it when the upgrade command
    names the profile and leaves it out of a plain `up` (a required dependency on a
    profiled service makes that `up` an invalid project). firststart does not trust the
    order: it refuses older data without the backup's record (tests/unit/test_migrations.py).
    No other service of `up` waits for a one-shot of the profile."""
    for cfg in (base(), merged(), upgrading()):
        dep = services(cfg)["firststart"]["depends_on"]["pre-upgrade"]
        assert dep == {"condition": "service_completed_successfully", "required": False}
    up_names = set(services(base()))
    assert not {n for n in up_names if n.startswith("pre-upgrade")}
    profiled_names = set(services(upgrading())) - up_names
    assert profiled_names >= UPGRADE_CHAIN
    for name, spec in services(upgrading()).items():
        if name in profiled_names:
            continue
        # Review 1, finding 1: init waits for the backup too, optionally, as firststart does.
        if name in ("firststart", "init"):
            dep = spec["depends_on"]["pre-upgrade"]
            assert dep == {"condition": DONE, "required": False}, name
            assert set(spec["depends_on"]) & profiled_names == {"pre-upgrade"}, name
            continue
        assert not set(spec.get("depends_on") or {}) & profiled_names, name
    for name in profiled_names:
        spec = services(upgrading())[name]
        assert spec["profiles"] == [UPGRADE_PROFILE] and spec["restart"] == "no", name
    # The chain: pre-init, then pre-upgrade-begin, then each exporter, then pre-upgrade, and
    # only then init (review 1, finding 1).
    assert services(upgrading())["pre-upgrade-begin"]["depends_on"] == {
        "pre-init": {"condition": DONE, "required": True}}
    exporters = profiled_names - UPGRADE_CHAIN
    assert set(services(upgrading())["pre-upgrade"]["depends_on"]) == exporters
    for name in exporters:
        assert services(upgrading())[name]["depends_on"]["pre-upgrade-begin"]["condition"] == DONE


def init_twin_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """pre-init (Task 8.1, review 1, finding 1) is init's own block (x-init-base): the same
    image, user, groups, network, tmpfs, mounts and hardening. Only these differ: init alone
    carries the build and waits for pre-init (and the backup before an upgrade); pre-init has
    its own name, the one argument early, and waits for nothing."""
    out = []
    spec = services(cfg)
    if "pre-init" not in spec:
        return ["there is no pre-init"]
    init, twin = spec["init"], spec["pre-init"]
    own = {"build", "container_name", "command", "depends_on"}
    for key in sorted((set(init) | set(twin)) - own):
        if key == "keys":
            continue
        if init.get(key) != twin.get(key):
            out.append(f"pre-init's {key} is not init's: {twin.get(key)!r} != {init.get(key)!r}")
    if twin.get("command") != ["early"] or init.get("command"):
        out.append(f"pre-init runs {twin.get('command')!r} and init {init.get('command')!r}")
    if "build" in twin or twin.get("depends_on"):
        out.append("pre-init has a build or a dependency of its own")
    if set(init.get("depends_on") or {}) != {"pre-init", "pre-upgrade"}:
        out.append(f"init waits for {sorted(init.get('depends_on') or {})}")
    return out


def test_pre_init_is_init_s_block_with_the_argument_early():
    for cfg in (base(), merged(), upgrading(), profiled(),
                config("compose.yaml", env_file=None, **own_digest_env())):
        assert init_twin_violations(cfg) == []
        assert services(cfg)["pre-init"]["container_name"].endswith("-pre-init")


# Review 1, finding 1: what may start on older data before its backup, and why. Everything
# else that mounts a volume waits, directly or through other services, for init, which on
# older data runs no step and exits 8 until that backup is recorded and current.
BEFORE_THE_GATE = {
    "pre-init": "runs no step on older data (bin/init, `init early`); it only takes over the owner "
                "of Code Hardener's two keys, which that backup would refuse (lib/own-paired-keys)",
    "init": "the gate itself: it decides before any of its steps",
    "postgres": "the backup before an upgrade dumps it, so it must be running (pg_dump)",
    "qdrant": "the backup before an upgrade snapshots it through its API",
}


def _waits_for_init(spec: dict[str, dict], name: str, seen: frozenset = frozenset()) -> bool:
    deps = spec[name].get("depends_on") or {}
    if deps.get("init", {}).get("condition") == DONE and deps["init"].get("required", True):
        return True
    return any(_waits_for_init(spec, d, seen | {name}) for d in deps
               if d in spec and d not in seen and deps[d].get("required", True))


def test_nothing_that_mounts_a_volume_starts_on_older_data_before_its_backup():
    """Every service of `up`, with and without the profile upgrade, that mounts a volume
    waits (with required dependencies only) for init to complete, except BEFORE_THE_GATE
    and the profile's own one-shots, which must run before init and write only the backups
    volume and the record in /state (VOLUME_WRITER_EXCEPTIONS)."""
    for cfg in (base(), merged(), upgrading()):
        spec = services(cfg)
        profiled_names = {n for n, sp in spec.items() if sp.get("profiles")}
        for name, sp in spec.items():
            if not any(v.get("type") == "volume" for v in sp.get("volumes") or []):
                continue
            if name in BEFORE_THE_GATE:
                assert not _waits_for_init(spec, name), name
                continue
            if name in profiled_names:
                assert sp["profiles"] == [UPGRADE_PROFILE], name
                assert not _waits_for_init(spec, name), f"{name} waits for init: a cycle"
                for v in sp.get("volumes") or []:
                    if not v.get("read_only"):
                        assert v["source"] in {"backups", "state"}, (name, v["source"])
                continue
            assert _waits_for_init(spec, name), f"{name} can start before init's gate"
    # The stores that start early mount only their own data and their own secrets.
    for store in ("postgres", "qdrant"):
        assert {v["source"] for v in services(base())[store]["volumes"]} == {
            f"{store}-data", "secrets"}


# Review 2 of Task 8.1, finding 1: init refuses (exit 8) a restore of older data whose stores
# are still loading (tests/unit/test_migrations.py). The restore's second phase must then not
# wait for init, and every service that may not start on such data must.
RESTORE_PHASE_TWO = "restore-stores"
RESTORE_STORE_STEPS = "restore-store-steps"


def _required_chain(spec: dict[str, dict], name: str) -> set[str]:
    """``name`` and everything it waits for, through required dependencies."""
    chain, todo = set(), [name]
    while todo:
        n = todo.pop()
        if n in chain or n not in spec:
            continue
        chain.add(n)
        deps = spec[n].get("depends_on") or {}
        todo += [d for d, c in deps.items() if c.get("required", True)]
    return chain


# The one part of the backups volume restore-store-steps mounts (bpbackup.restore.OPEN_ID).
STORE_STEPS_BACKUPS = {"type": "volume", "source": "backups", "target": "/restore-id",
                       "read_only": True, "volume": {"subpath": ".restore/restore_id"}}


def store_steps_backups_violations(spec: dict) -> list[str]:
    """restore-store-steps mounts exactly one part of the backups volume: the folder of
    the open restore's id, read-only, by subpath; no other mount of that volume, and no
    other way in (a bind of a host path, an option that widens it)."""
    mounts = [v for v in spec.get("volumes") or [] if v.get("source") == "backups"
              or v.get("type") != "volume"]
    if mounts != [STORE_STEPS_BACKUPS]:
        return [f"{RESTORE_STORE_STEPS} mounts of the backups volume {mounts!r}, not "
                f"{STORE_STEPS_BACKUPS!r} alone"]
    return []


def restore_chain_violations(cfg: dict) -> list[str]:
    """On the tools profile's model: the restore's second phase reaches pre-init, the two
    stores and restore-store-steps, and neither init nor anything that waits for it;
    restore-store-steps is firststart's block (only its name, profile, command and
    dependencies differ); every other service of `up`, firststart included, waits for init,
    but a CREDENTIAL_FREE one that mounts no volume (egress)."""
    spec = services(cfg)
    out = []
    chain = _required_chain(spec, RESTORE_PHASE_TWO)
    for name in sorted(chain):
        if name == "init" or _waits_for_init(spec, name):
            out.append(f"{name}, in the restore's second phase, waits for init")
    for need in ("pre-init", "postgres", "qdrant", RESTORE_STORE_STEPS):
        if need not in chain:
            out.append(f"the restore's second phase does not start {need}")
    twin, first = spec.get(RESTORE_STORE_STEPS), spec["firststart"]
    if twin is None:
        return out + [f"there is no {RESTORE_STORE_STEPS}"]
    own = {"container_name", "command", "depends_on", "profiles", "volumes"}
    for key in sorted((set(twin) | set(first)) - own):
        if twin.get(key) != first.get(key):
            out.append(f"{RESTORE_STORE_STEPS}'s {key} is not firststart's")
    # Its mounts are firststart's and, of the backups volume, the folder of the open
    # restore's id alone, read-only, by subpath (review round 1 of the follow-ups, finding
    # 2; round 2, the High finding: never the whole volume, whose archives and unpacked
    # secrets are 7000's own).
    if [v for v in twin.get("volumes") or [] if v.get("source") != "backups"] \
            != first.get("volumes"):
        out.append(f"{RESTORE_STORE_STEPS} mounts {twin.get('volumes')!r}")
    out += store_steps_backups_violations(twin)
    if twin.get("command") != ["stores-for-restore"] or first.get("command") != ["stores"]:
        out.append(f"{RESTORE_STORE_STEPS} runs {twin.get('command')!r}")
    if twin.get("profiles") != [TOOLS_PROFILE]:
        out.append(f"{RESTORE_STORE_STEPS} is not behind the profile {TOOLS_PROFILE}")
    if {d: c["condition"] for d, c in (twin.get("depends_on") or {}).items()} != {
            "pre-init": DONE, "postgres": HEALTHY, "qdrant": HEALTHY}:
        out.append(f"{RESTORE_STORE_STEPS} waits for {sorted(twin.get('depends_on') or {})}")
    for name, sp in spec.items():
        if sp.get("profiles") or name in BEFORE_THE_GATE:
            continue
        # egress (Task 4.10, merged from main) holds no credential and mounts no volume, so
        # it touches no data and waits for nothing (DEPENDS); only while both hold.
        if name in CREDENTIAL_FREE and not sp.get("volumes"):
            continue
        if not _waits_for_init(spec, name):
            out.append(f"{name} can start while init refuses a restore that is loading")
    return out


RESTORE_CHAIN_MUTANTS = [
    # restore-stores-postgres waits for firststart, which waits for init, again.
    ("postgres-load-waits-for-firststart",
     "      restore-store-steps:\n        condition: service_completed_successfully\n\n"
     "  # Qdrant's snapshots",
     "      firststart:\n        condition: service_completed_successfully\n\n"
     "  # Qdrant's snapshots"),
    # restore-store-steps waits for init.
    ("store-steps-wait-for-init",
     "subpath: .restore/restore_id}}\n    depends_on:\n      <<: *after-pre-init\n",
     "subpath: .restore/restore_id}}\n    depends_on:\n      <<: *after-init\n"),
    # restore-store-steps runs the plain store steps (which would migrate older data).
    ("store-steps-run-stores", 'command: ["stores-for-restore"]', 'command: ["stores"]'),
    # restore-store-steps gains a group firststart does not have.
    ("store-steps-gain-a-group",
     "    command: [\"stores-for-restore\"]\n",
     "    command: [\"stores-for-restore\"]\n    group_add: [\"7020\"]\n"),
    # restore-store-steps writes the backups volume.
    ("store-steps-write-the-id",
     "target: /restore-id, read_only: true, volume:",
     "target: /restore-id, volume:"),
    # Review round 2 of the follow-ups, the High finding: the whole backups volume.
    ("store-steps-mount-the-backups",
     "target: /restore-id, read_only: true, volume: {subpath: .restore/restore_id}}",
     "target: /backups, read_only: true}"),
    ("store-steps-mount-all-of-restore",
     "volume: {subpath: .restore/restore_id}}",
     "volume: {subpath: .restore}}"),
    ("store-steps-mount-a-second-part",
     "volume: {subpath: .restore/restore_id}}\n",
     "volume: {subpath: .restore/restore_id}}\n"
     "      - {type: volume, source: backups, target: /backups, read_only: true}\n"),
    # A long-running service waits for pre-init, not init.
    ("valkey-waits-for-pre-init",
     "    depends_on:\n      <<: *after-init\n    healthcheck:\n      <<: *health\n"
     "      # An authenticated PING",
     "    depends_on:\n      <<: *after-pre-init\n    healthcheck:\n      <<: *health\n"
     "      # An authenticated PING"),
]


def test_the_restore_s_second_phase_does_not_wait_for_init_and_the_services_do():
    assert restore_chain_violations(tools()) == []
    assert restore_chain_violations(profiled()) == []
    # firststart waits for init, as before, on every model.
    for cfg in (base(), merged(), upgrading()):
        assert services(cfg)["firststart"]["depends_on"]["init"] == {
            "condition": DONE, "required": True}
        assert RESTORE_STORE_STEPS not in services(cfg)


@pytest.mark.parametrize("old, new", [m[1:] for m in RESTORE_CHAIN_MUTANTS],
                         ids=[m[0] for m in RESTORE_CHAIN_MUTANTS])
def test_the_restore_chain_rule_kills_its_mutants(tmp_path, old, new):
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(old) == 1, f"mutation anchor not unique in compose.yaml: {old!r}"
    mutated = tmp_path / "compose.yaml"
    mutated.write_text(text.replace(old, new))
    assert restore_chain_violations(config(str(mutated), COMPOSE_PROFILES=TOOLS_PROFILE)) != []


# Review 2 of Task 8.1, finding 2: init's gate and bp upgrade begin take the record's
# fingerprint from the same volumes, mounted at the same place, as the same user.
def test_the_fingerprint_s_volumes_are_mounted_where_init_mounts_them():
    sys.path.insert(0, str(REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "lib"))
    sys.dont_write_bytecode = True
    from bpbackup import table as bp_table, upgrade as bp_upgrade
    rows = bp_table.load(str(REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
                             / "backup-table"))
    covered = bp_upgrade.covered_volumes(rows)
    assert set(covered) == {
        r.target for r in rows if r.kind in ("files", "sqlite") and r.target != "secrets"}
    assert set(covered) == {"event-router-data", "bphome-data", "work", "metrics-engine-data",
                            "runtime-security-data", "compliance-data", "memory-data",
                            "authz-broker-data"}
    cfg = upgrading()
    begin, init = services(cfg)["pre-upgrade-begin"], services(cfg)["init"]
    assert begin["user"].split(":")[0] == init["user"].split(":")[0] == "7000"
    for name in covered:
        for spec in (begin, init):
            assert [(v["target"], v.get("read_only")) for v in spec["volumes"]
                    if v["source"] == name] == [(f"/mnt/volumes/{name}", True)], name
    assert {v["source"] for v in begin["volumes"]} == {
        "backups", "state", *covered}
    # The same view: init's added groups own no covered volume, and neither does 7000.
    owners = {vol: (uid, gid) for vol, uid, gid, _mode in read_table("volume-owners")}
    for name in covered:
        uid, gid = owners[name]
        assert "7000" not in (uid, gid), name
        assert gid not in (init.get("group_add") or []), name
        assert gid not in (begin.get("group_add") or []), name


def test_the_upgrade_profile_reads_and_records_in_the_state_volume_as_its_owner():
    """Task 8.1: pre-upgrade-begin reads /state/version, read-only; pre-upgrade writes the
    record of its backup into /state/pre-upgrade, as uid 7000, the volume's owner (a named
    exception). Everything else about the state volume is as `up` has it."""
    cfg = upgrading()
    assert state_mount_violations(cfg) == []
    users = {n: (v["target"], bool(v.get("read_only")))
             for n, s in services(cfg).items() for v in s.get("volumes") or []
             if v.get("source") == "state"}
    assert users == {"firststart": ("/state", False), "init": ("/mnt/volumes/state", True),
                     "pre-init": ("/mnt/volumes/state", True),
                     "bphome": ("/state/firststart", True), "pre-upgrade-begin": ("/state", True),
                     "pre-upgrade": ("/state", False)}
    commands = {"pre-upgrade-begin": ["upgrade", "begin"], "pre-upgrade": ["upgrade", "backup"]}
    for name, command in commands.items():
        assert services(cfg)[name]["user"] == "7000:7000"
        assert services(cfg)[name]["command"] == command
        assert services(cfg)[name]["entrypoint"] == ["/opt/bp/bin/bp"]


def relay_mount_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """The Ollama relay (the merge of Milestone 3) holds no secret and keeps no state, so any
    mount on its container, a secrets directory included, is a violation; the one exception,
    since W12 (2026-11-23), is the settings volume at /settings, read-only, whole: the setup
    page's Ollama address."""
    spec = services(cfg).get("ollama-relay") or {}
    return [f"ollama-relay mounts {vol.get('source')} at {vol.get('target')}"
            for vol in spec.get("volumes") or []
            if (vol.get("source"), vol.get("target"), vol.get("read_only"), vol.get("volume")) !=
            ("settings", "/settings", True, None)]


def bphome_data_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """bphome-data (Task 3.1; Milestone 3 spec 2.3): the home app's data, the admin record
    first of all. bphome is its one writer, at /data/bphome; init, and pre-init, its twin,
    mount it read-only for the volume check; since Marc's ruling of 2026-11-20 the terminal
    mounts its judge/ alone, read-only, by subpath (JUDGE_CHOICE_MOUNT); since his ruling (6)
    the same day judge-dir mounts it read-write at init's mount point of it, to make judge/
    (judge_dir_violations pins the rest); no other service mounts it at all, and nobody mounts
    another part of it."""
    out = []
    want = {"bphome": ("/data/bphome", False, None),
            "init": ("/mnt/volumes/bphome-data", True, None),
            "judge-dir": ("/mnt/volumes/bphome-data", False, None),
            "pre-init": ("/mnt/volumes/bphome-data", True, None),
            "workspace": JUDGE_CHOICE_MOUNT[2:]}
    got = {name: (v.get("target"), bool(v.get("read_only")), (v.get("volume") or {}).get("subpath"))
           for name, spec in services(cfg).items() for v in spec.get("volumes") or []
           if v.get("source") == "bphome-data"}
    if got != want:
        out.append(f"bphome-data is mounted as {got}, expected {want}")
    for name, spec in services(cfg).items():
        if name != "bphome" and any(str(v.get("target", "")).startswith("/data/bphome")
                                    for v in spec.get("volumes") or []):
            out.append(f"{name} mounts something at /data/bphome")
    return out


# The terminal's one view of the home app's data (Marc's ruling, 2026-11-20): the user's choice
# of validation-gate's judge model, bphome-data's judge/ (7108:7108 0750; made by the init
# image), read-only, at the path bp-claude-seed reads (CHOICE_DIR).
JUDGE_CHOICE_MOUNT = ("volume", "bphome-data", "/data/setup/judge", True, "judge")
JUDGE_CHOICE_PREMADE = ("RUN mkdir /mnt/volumes/bphome-data/judge && chown 7108:7108 "
                        "/mnt/volumes/bphome-data/judge \\\n && chmod 0750 "
                        "/mnt/volumes/bphome-data/judge\n")


def judge_choice_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """workspace mounts bphome-data exactly once: judge/ by subpath, read-only, at
    /data/setup/judge. A second mount of the volume, the whole volume, another subpath, another
    path or a writable mount is a violation."""
    spec = services(cfg).get("workspace") or {}
    mounts = [(v.get("type"), v.get("source"), v.get("target"), bool(v.get("read_only")),
               (v.get("volume") or {}).get("subpath")) for v in spec.get("volumes") or []
              if v.get("source") == "bphome-data"]
    if mounts != [JUDGE_CHOICE_MOUNT]:
        return [f"workspace mounts bphome-data as {mounts}, expected [{JUDGE_CHOICE_MOUNT}]"]
    return []


def test_the_terminal_reads_only_the_judge_choice_of_the_home_app_s_data():
    """The one bphome-data mount in workspace is judge/, read-only, by subpath; the init image
    makes that directory with the home app's owner, 0750 (bp reads it through 7108 and cannot
    write it), after the table's mount points, as it makes state's marker directory; the path is
    the one bp-claude-seed reads, and the uid the one it requires."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        assert judge_choice_violations(cfg) == []
        assert "7108" in services(cfg)["workspace"]["group_add"]
        assert services(cfg)["bphome"]["user"] == "7108:7108"
    dockerfile = (REPO_ROOT / "images" / "init" / "Dockerfile").read_text()
    assert JUDGE_CHOICE_PREMADE in dockerfile, "the init image does not make bphome-data's judge/"
    assert dockerfile.index("volume-owners creates") < dockerfile.index(JUDGE_CHOICE_PREMADE) \
        < dockerfile.index("\nUSER 7000:7000\n")
    seed = (WS_ROOTFS / "opt" / "bp" / "libexec" / "bp-claude-seed").read_text()
    assert f'CHOICE_DIR = "{JUDGE_CHOICE_MOUNT[2]}"' in seed and "CHOICE_UID = 7108" in seed


def test_bphome_data_has_one_writer_and_both_images_premake_it():
    """Task 3.1: the volume's root is the home app's uid alone, 0700 (volume-owners), made at
    init's mount point by the init image (the table) and at /data/bphome by the
    -python-services image, so an empty volume gets that owner whichever container meets it
    first. The path is a constant of the app, not an environment choice."""
    for cfg in (base(), merged()):
        assert bphome_data_violations(cfg) == []
        assert services(cfg)["bphome"]["user"] == "7108:7108"
        assert not [k for k in services(cfg)["bphome"].get("environment") or {}
                    if "DATA" in k], "the data directory became an environment choice"
    assert ["bphome-data", "7108", "7108", "0700"] in read_table("volume-owners")
    assert ["/mnt/volumes/bphome-data"] in read_table("volume-mounts")
    dockerfile = (REPO_ROOT / "images" / "python-services" / "Dockerfile").read_text()
    assert ("RUN mkdir -p /data/bphome && chown 7108:7108 /data/bphome && chmod 0700 "
            "/data/bphome\n") in dockerfile
    store = (REPO_ROOT / "home" / "bphome" / "store.py").read_text()
    assert 'DATA_DIR = "/data/bphome"' in store and "environ" not in store


# judge-dir (Task 4.3 follow-up; Marc's ruling (6), 2026-11-20, FINAL): the owner one-shot that
# makes bphome-data's judge/ on a volume made before the judge's choice existed.
JUDGE_DIR_MOUNT = ("volume", "bphome-data", "/mnt/volumes/bphome-data", False, None)
JUDGE_DIR_KEYS = {"image", "container_name", "restart", "entrypoint", "command", "user",
                  "network_mode", "volumes", "depends_on", "read_only", "cap_drop",
                  "security_opt", "pull_policy"}


def judge_dir_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """judge-dir runs the init image's /opt/bp/bin/judge-dir once, as 7108:7108, cap_drop ALL,
    no-new-privileges, a read-only root, network none, with bphome-data its one mount, read-write,
    and nothing else (no environment, secret, group, tmpfs or other key); it waits for init alone
    and the terminal waits for it to complete. Outside the home app it is the one read-write
    mount of bphome-data, and init still mounts every volume but secrets read-only."""
    out = []
    every = services(cfg)
    spec = every.get("judge-dir")
    if spec is None:
        return ["there is no judge-dir service"]
    extra = sorted(k for k in spec if k not in JUDGE_DIR_KEYS and spec[k] not in (None, [], {}))
    if extra:
        out.append(f"judge-dir sets {extra}")
    init = every.get("init") or {}
    if spec.get("image") != init.get("image") or "build" in spec:
        out.append(f"judge-dir runs {spec.get('image')}, not the init image without a build key")
    for key, want in (("user", "7108:7108"), ("cap_drop", ["ALL"]),
                      ("security_opt", ["no-new-privileges:true"]), ("read_only", True),
                      ("network_mode", "none"), ("restart", "no"),
                      ("entrypoint", ["/opt/bp/bin/judge-dir"]), ("command", None)):
        if spec.get(key) != want:
            out.append(f"judge-dir {key} is {spec.get(key)!r}, expected {want!r}")
    if spec.get("networks"):
        out.append(f"judge-dir joins {sorted(spec['networks'])}")
    mounts = [(v.get("type"), v.get("source"), v.get("target"), bool(v.get("read_only")),
               (v.get("volume") or {}).get("subpath")) for v in spec.get("volumes") or []]
    if mounts != [JUDGE_DIR_MOUNT]:
        out.append(f"judge-dir mounts {mounts}, expected [{JUDGE_DIR_MOUNT}]")
    deps = {s: d.get("condition") for s, d in (spec.get("depends_on") or {}).items()}
    if deps != {"init": DONE}:
        out.append(f"judge-dir waits for {deps}")
    ws = (every.get("workspace") or {}).get("depends_on") or {}
    if (ws.get("judge-dir") or {}).get("condition") != DONE:
        out.append(f"workspace waits for judge-dir as {ws.get('judge-dir')}")
    writers = sorted(name for name, s in every.items() for v in s.get("volumes") or []
                     if v.get("source") == "bphome-data" and not v.get("read_only"))
    if writers != ["bphome", "judge-dir"]:
        out.append(f"bphome-data is mounted read-write by {writers}")
    for v in init.get("volumes") or []:
        if v.get("source") != "secrets" and not v.get("read_only"):
            out.append(f"init mounts {v.get('source')} read-write")
    return out


def test_judge_dir_is_the_owner_one_shot_that_makes_judge():
    """Marc's ruling (6): judge_dir_violations on the shipped stack, the test stack and a release
    configuration; the init image ships the program, executable, and its constants are the
    ones compose relies on (compose sets no environment for it)."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        assert judge_dir_violations(cfg) == []
    program = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "bin" / "judge-dir"
    assert os.access(program, os.X_OK)
    text = program.read_text()
    assert text.startswith("#!/bin/sh\n")
    for line in ("DATA=${BP_BPHOME_DATA_DIR:-/mnt/volumes/bphome-data}\n",
                 "OWNER=${BP_JUDGE_UID:-7108}\n", "GROUP=${BP_JUDGE_GID:-7108}\n",
                 "umask 027\n"):
        assert line in text, line
    assert JUDGE_DIR_MOUNT[2] == "/mnt/volumes/bphome-data"
    assert [JUDGE_DIR_MOUNT[2]] in read_table("volume-mounts")


def test_firststart_holds_exactly_the_six_copies():
    """Task 2.1, spec call 3: its own directory (group 7007) holds copies of the Postgres
    superuser password, the probe password and Qdrant's key, and no generated secret.
    Task 2.2, M5: plus memory's Postgres password, which step 30-memory-postgres sets on role
    memory; v1.0.8: plus the passwords of agent-economics' two roles, which step
    40-economics-postgres sets (4 + 2 = 6 copies)."""
    assert dict(read_table("secret-groups"))["firststart"] == "7007"
    assert [r for r in read_table("secrets") if r[0] == "firststart"] == []
    assert sorted(tuple(r) for r in read_table("shared-secrets") if r[2] == "firststart") == [
        ("agent-economics", "pg-password", "firststart"),
        ("economics-setup", "pg-password", "firststart"),
        ("memory", "pg-password", "firststart"), ("postgres", "bp-health", "firststart"),
        ("postgres", "superuser", "firststart"), ("qdrant", "api-key", "firststart")]


def test_memory_s_postgres_password_is_generated_in_its_own_directory():
    """Task 2.2, M5 and M9: init generates memory's Postgres password in memory's directory
    (group 7009, the allocation table's) and copies it only where a store step or a container
    of memory needs it."""
    assert dict(read_table("secret-groups"))["memory"] == "7009"
    assert ["memory", "pg-password"] in read_table("secrets")
    assert "7009" in services(base())["init"]["group_add"]


def test_memory_holds_its_own_secrets_and_the_setup_only_copies():
    """Task 2.2, M4, M6 and M9 (the server's rows): memory's directory (group 7009) holds its
    Postgres password, its governance key and its audit key, all generated there, and init's
    copy of Qdrant's key; memory-setup's own directory (group 7017, the conductor's allocation) holds
    only copies of the Postgres password and Qdrant's key. The governance key is copied
    nowhere, and the audit key only to memory-mcp, which writes memory's audit log too, and to
    memory-dashboard, which reads it, so the setup holds neither. Each container mounts only its own directory and
    adds only its own group; init adds both."""
    groups = dict(read_table("secret-groups"))
    assert (groups["memory"], groups["memory-setup"]) == ("7009", "7017")
    assert [r for r in read_table("secrets") if r[0] == "memory"] == [
        ["memory", "pg-password"], ["memory", "governance-key"], ["memory", "audit-key"]]
    shared = read_table("shared-secrets")
    assert [r for r in shared if r[2] == "memory"] == [["qdrant", "api-key", "memory"]]
    assert [r for r in shared if r[2] == "memory-setup"] == [
        ["memory", "pg-password", "memory-setup"], ["qdrant", "api-key", "memory-setup"]]
    assert not [r for r in shared if r[:2] == ["memory", "governance-key"]]
    # Every writer of the audit log needs the same key, and nobody else holds it: not the
    # terminal, whose agent could otherwise test guesses of a deleted text.
    assert [r[2] for r in shared if r[:2] == ["memory", "audit-key"]] == ["memory-dashboard",
                                                                          "memory-mcp"]
    assert {"7009", "7017"} <= set(services(base())["init"]["group_add"])
    for name in ("memory", "memory-setup"):
        spec = services(base())[name]
        assert spec["group_add"] == [groups[name]], name
        assert [(v["target"], v.get("read_only"), (v.get("volume") or {}).get("subpath"))
                for v in secret_mounts(spec)] == [(f"/secrets/{name}", True, name)], name


def test_memory_dashboard_holds_its_own_secrets_and_only_read_credentials():
    """Task 2.2, M8 and M9: the dashboard's directory (group 7010, the allocation table's)
    holds its session secret and its read token, both generated there; init's copy of role
    memory's Postgres password (both its pools) and of memory's audit key; and the read-only Qdrant token first start
    derives for it (global read access), never Qdrant's key: in the stack the dashboard only
    reads. Its read token is copied to bphome only; memory's governance key never reaches
    it. It mounts only its own directory and adds only its own group; init adds it too."""
    groups = dict(read_table("secret-groups"))
    assert groups["memory-dashboard"] == "7010"
    assert [r for r in read_table("secrets") if r[0] == "memory-dashboard"] == [
        ["memory-dashboard", "session-secret"], ["memory-dashboard", "read-token"]]
    shared = read_table("shared-secrets")
    assert [r for r in shared if r[2] == "memory-dashboard"] == [
        ["memory", "pg-password", "memory-dashboard"], ["memory", "audit-key", "memory-dashboard"]]
    assert [r for r in shared if r[0] == "memory-dashboard"] == [
        ["memory-dashboard", "read-token", "bphome"]]
    assert ["memory-dashboard", "qdrant-token"] in read_table("derived-secrets")
    assert "7010" in services(base())["init"]["group_add"]
    spec = services(base())["memory-dashboard"]
    assert spec["group_add"] == ["7010"]
    assert [(v["target"], v.get("read_only"), (v.get("volume") or {}).get("subpath"))
            for v in secret_mounts(spec)] == [("/secrets/memory-dashboard", True,
                                               "memory-dashboard")]


def test_memory_dashboard_s_compose_block_sets_only_the_gateway_and_no_volume():
    """Task 2.2, M8: compose sets only the gateway's three settings (every endpoint the
    dashboard uses is a constant of its launcher, owner ruling), and the dashboard writes no
    file (memory v1.1.22 reads its config and logs to stderr), so it has no volume but its
    secrets."""
    spec = services(base())["memory-dashboard"]
    # Its callers are the home app (the light, and the Memory panel's read token), in bphome's
    # container since Milestone 3, and since W12 (2026-11-23) front, for Caddy's /memory/*.
    assert spec["environment"] == {"BP_SERVICE": "memory-dashboard",
                                   "BP_GATEWAY_FORWARD": "8180:8092",
                                   "BP_GATEWAY_ALLOW": "front,bphome"}
    assert [v for v in spec["volumes"] if v["source"] != "secrets"] == []
    assert "build" not in spec


def test_memory_setup_is_a_one_shot_of_the_node_image_run_by_its_launcher():
    """Task 2.2, M6: no gateway (it would restart the setup), so its launcher is the
    entrypoint; `restart: "no"`, no health check, nothing set in its environment (every
    setting is the launcher's constant), only internal, no volume but its secrets."""
    cfg = base()
    spec = services(cfg)["memory-setup"]
    assert spec["image"] == services(cfg)["memory"]["image"]
    assert "build" not in spec
    assert spec["entrypoint"] == ["/opt/bp/libexec/memory-setup"]
    assert not spec.get("command")
    assert spec["restart"] == "no" and spec.get("init") is True
    assert spec["tmpfs"] == ["/tmp"]
    assert set(spec["networks"]) == {"internal"}
    assert not spec.get("ports") and not spec.get("expose")
    assert not (spec.get("healthcheck") or {}).get("test")
    assert not spec.get("environment"), spec.get("environment")
    assert [v for v in spec.get("volumes") or [] if v.get("source") != "secrets"] == []


def test_memory_s_compose_block_sets_only_the_gateway_and_its_proof_volume():
    """Task 2.2, M4: compose names the service and its gateway's relay, nothing else (every
    endpoint memory uses is a constant of its launcher, owner ruling); the proof engine's
    state is on memory-data at /data/memory, which memory alone writes (7500:7500 0750) and
    init mounts read-only for its volume check."""
    spec = services(base())["memory"]
    # Its one caller is the home app's light, in bphome's container since Milestone 3; Caddy
    # routes none of memory's paths, so front is not let in.
    assert spec["environment"] == {"BP_SERVICE": "memory", "BP_GATEWAY_FORWARD": "8180:5681",
                                   "BP_GATEWAY_ALLOW": "bphome"}
    assert [(v["source"], v["target"], bool(v.get("read_only"))) for v in spec["volumes"]
            if v["source"] != "secrets"] == [("memory-data", "/data/memory", False)]
    assert ["memory-data", "7500", "7500", "0750"] in read_table("volume-owners")
    assert ["/mnt/volumes/memory-data"] in read_table("volume-mounts")


# --- order and images ----------------------------------------------------------------


DONE, HEALTHY = "service_completed_successfully", "service_healthy"
# Plan Revision 8, call 7: what each container waits for. init plus, per service, a healthy
# condition for each service or store it calls at start and firststart completed when it uses
# a store or a store step's output. Every row is pinned exactly, so a component task adds its
# own row (step B, call 10 d).
DEPENDS = {
    # Task 8.1, review 1, finding 1: init waits for pre-init and, as an optional dependency,
    # for the backup before an upgrade; it runs no step on older data without that backup.
    # pre-init waits for nothing, and the two stores wait for it, so that the backup can
    # read them while init waits.
    "init": {"pre-init": DONE, "pre-upgrade": DONE},
    "pre-init": {},
    # Task 8.1: and the pre-upgrade backup, an optional dependency (only the profile upgrade
    # has the service; test_first_start_waits_for_the_pre_upgrade_backup_only_by_choice).
    "firststart": {"init": DONE, "postgres": HEALTHY, "qdrant": HEALTHY, "pre-upgrade": DONE},
    "postgres": {"pre-init": DONE},
    "qdrant": {"pre-init": DONE},
    "valkey": {"init": DONE},
    # SQLite on its own volume, nothing else at start.
    "event-router": {"init": DONE},
    # No volume, and it calls nothing at start: its audit events go to event-router per
    # invocation (Task 2.7), so it does not wait for it.
    # The AAB release: every invoke asks the broker first, fail-closed (AAB_REQUIRED=1),
    # and the node id it checks comes from the broker's volume, so it waits for it healthy.
    "a2a-gateway": {"init": DONE, "authz-broker": HEALTHY},
    # The AAB release: its SQLite ledger and policy on its own volume, nothing else at start.
    "authz-broker": {"init": DONE},
    # runtime-security (Task 2.8): its SQLite databases on its own volume, nothing else at
    # start (no store, so no first-start step and no wait for firststart).
    "runtime-security": {"init": DONE},
    # SQLite on its own volume; its pull ingest calls event-router at once (app/main.py
    # lifespan starts the sync loop), so it waits for it to be healthy (call 7). No store.
    "metrics-engine": {"init": DONE, "event-router": HEALTHY},
    # bpcd (Task 2.3): SQLite and keys on its own volume, no store; its setup runs in its
    # own run, from its own secret files, so it waits for init only.
    "compliance": {"init": DONE},
    # No state and no store: it reads /work and its token, nothing else at start.
    "docs-portal": {"init": DONE},
    # The Ollama relay (M10): no state and no store; it dials the user's Ollama per request.
    "ollama-relay": {"init": DONE},
    # Task 2.2, M6: the store setup needs both stores and step 30-memory-postgres (role and
    # database memory), so firststart completed.
    "memory-setup": {"init": DONE, "postgres": HEALTHY, "qdrant": HEALTHY, "firststart": DONE},
    # M4: the server calls both stores at start, on what the setup made.
    "memory": {"init": DONE, "postgres": HEALTHY, "qdrant": HEALTHY, "firststart": DONE,
               "memory-setup": DONE},
    # M8: the dashboard opens both pools and reads Qdrant at start, on what the setup made.
    "memory-dashboard": {"init": DONE, "postgres": HEALTHY, "qdrant": HEALTHY, "firststart": DONE,
                         "memory-setup": DONE},
    # F3: each session starts memory's server, which calls both stores, on what the setup made.
    "memory-mcp": {"init": DONE, "postgres": HEALTHY, "qdrant": HEALTHY, "firststart": DONE,
                   "memory-setup": DONE},
    # v1.0.8: the migrations need the database and role step 40-economics-postgres makes; the
    # service needs its tables, both stores, and event-router, which it sends to at once.
    "economics-setup": {"init": DONE, "postgres": HEALTHY, "firststart": DONE},
    "agent-economics": {"init": DONE, "postgres": HEALTHY, "valkey": HEALTHY,
                        "event-router": HEALTHY, "economics-setup": DONE},
    # The exporter needs nothing but its token; the home app does not wait for it (the band
    # says so while it is down).
    "project-state": {"init": DONE},
    # The home app (Milestone 3, slice S1) waits for init alone (Task 3.1, spec 2.2 "Early
    # start"): it answers while first start runs, to show its progress on /setup, and its own
    # gate keeps every other page closed until first start and setup are done. It waits for
    # no service: one broken service would otherwise keep the dashboard, and its red light,
    # out of sight.
    "bphome": {"init": DONE},
    # Caddy opens the port once the home app answers, so 8080 never shows a 502 at start.
    # It waits for no other service, and no longer (through bphome) for first start.
    "front": {"init": DONE, "bphome": HEALTHY},
    # Task 4.10: no volume, no secret, nothing init writes; it waits for nothing.
    "egress": {},
    # G6: markdown-for-agents uses nothing init writes either, but waits for it like every
    # container but egress (tests/unit/test_bphome.py, the one-light rule): it starts only on
    # a stack whose version check passed. a2a-gateway does not wait for it (a page read while
    # it is down is refused, 502 content: the converter is unreachable).
    "markdown-for-agents": {"init": DONE},
    # Task 4.1: init first (it gives the empty claude-code volume its owner), and egress
    # healthy (its one way out). The terminal waits for it (slice S9).
    "claude-install": {"init": DONE, "egress": HEALTHY},
    # Task 4.4 (slice S9): init (the volumes' owners) and the installed Claude Code. It waits
    # for no service it reaches: egress may be down, and the light says so. Since Marc's
    # ruling (6) of 2026-11-20 judge-dir too, which reaches nothing (network none): judge/ is
    # then in bphome-data for the terminal's subpath mount.
    "workspace": {"init": DONE, "claude-install": DONE, "judge-dir": DONE},
    # Marc's ruling (6): after init (the volume check), and nothing else; not the home app.
    "judge-dir": {"init": DONE},
}


def test_dependencies():
    for cfg in (base(), merged()):
        assert set(DEPENDS) == set(services(cfg))
        for name, spec in services(cfg).items():
            deps = spec.get("depends_on") or {}
            assert {s: d["condition"] for s, d in deps.items()} == DEPENDS[name], name
    cfg = base()
    assert services(cfg)["init"]["restart"] == "no"
    assert services(cfg)["pre-init"]["restart"] == "no"
    assert services(cfg)["firststart"]["restart"] == "no"
    assert services(cfg)["memory-setup"]["restart"] == "no"
    assert services(cfg)["claude-install"]["restart"] == "no"
    # Task 2.1, spec calls 1 and 2 (Revision 8, call 7): firststart waits for init and the
    # two stores its steps use (not Valkey); its waiters are the services that use a store
    # (Task 2.2: memory-setup, memory and memory-dashboard; v1.0.8: economics-setup). Task 3.1: not the home app, and
    # so not front.
    waiters = {n for n, s in services(cfg).items() if "firststart" in (s.get("depends_on") or {})}
    assert waiters == {"memory-setup", "memory", "memory-dashboard", "memory-mcp",
                       "economics-setup"}
    assert {n for n, s in services(cfg).items() if "bphome" in (s.get("depends_on") or {})} == {
        "front"}
    for name in long_running(cfg):
        assert services(cfg)[name]["restart"] == "unless-stopped", name


def test_vendor_images_are_digest_pinned():
    for store, ref in VENDOR_IMAGES.items():
        spec = services(base())[store]
        assert spec["image"] == ref
        assert "build" not in spec, store


def own_repo(role: str) -> str:
    return OWN_IMAGE.format(role=role, tag="").rstrip(":")


def own_image_violations(cfg: dict) -> list[str]:
    """Own images that are neither digest references nor the development tag."""
    out = []
    for role in sorted(OWN_ROLES):
        image = services(cfg)[ROLE_BUILDER[role]]["image"]
        if DIGEST_REF.fullmatch(image) and image.startswith(own_repo(role) + "@"):
            continue
        if image == OWN_IMAGE.format(role=role, tag=DEV_TAG):
            continue
        out.append(f"{role}: {image}")
    return out


def own_digest_env() -> dict[str, str]:
    return {var: f"{own_repo(role)}@{FAKE_DIGEST}" for role, var in OWN_IMAGE_VARS.items()}


def parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            key, sep, value = line.partition("=")
            assert sep and key not in out, line
            out[key] = value
    return out


def assert_stops_for_a_missing_image(proc: subprocess.CompletedProcess, missing: set[str]) -> None:
    """Compose refused the model, named a variable that is missing, and said what to do."""
    assert proc.returncode != 0, proc.stdout
    assert "bulletproofsoftware-" not in proc.stdout, proc.stdout
    named = set(re.findall(r"required variable (\w+) is missing a value", proc.stderr))
    assert named and named <= missing, proc.stderr
    assert NO_IMAGE_MESSAGE in proc.stderr, proc.stderr


def test_own_images_have_no_default_reference():
    """No env file and no image reference set: compose must stop with the message that
    names the two env files, not fall back to a tag. One or two references are not
    enough either, and neither is an empty one; every own image needs its own."""
    digests = own_digest_env()
    every = set(OWN_IMAGE_VARS.values())
    assert_stops_for_a_missing_image(run_config("compose.yaml", env_file=None), every)
    for given in (["BP_INIT_IMAGE"], ["BP_INIT_IMAGE", "BP_FRONT_IMAGE"],
                  ["BP_PYTHON_SERVICES_IMAGE", "BP_FRONT_IMAGE"]):
        proc = run_config("compose.yaml", env={v: digests[v] for v in given}, env_file=None)
        assert_stops_for_a_missing_image(proc, every - set(given))
    for var in sorted(every):
        proc = run_config("compose.yaml", env={**digests, var: ""}, env_file=None)
        assert_stops_for_a_missing_image(proc, {var})


def test_no_env_file_is_read_by_default():
    """A bare `docker compose up` reads ./.env on its own. None is committed, so the
    refusal above is what a user without --env-file gets."""
    assert not (REPO_ROOT / ".env").exists()
    tracked = subprocess.run(["git", "ls-files", "--", ".env"], cwd=REPO_ROOT,
                             capture_output=True, text=True, timeout=60)
    assert tracked.returncode == 0 and tracked.stdout.strip() == "", tracked.stdout


def test_dev_env_names_exactly_the_three_local_dev_images():
    # Task 8.2 (decision 10): and one variable that is not an image, the version a
    # development build of every own image carries (the build argument BP_VERSION).
    assert parse_env_file(REPO_ROOT / DEV_ENV) == {
        **{var: OWN_IMAGE.format(role=role, tag=DEV_TAG) for role, var in OWN_IMAGE_VARS.items()},
        "BP_VERSION": "0.0.0-dev"}


def test_every_own_image_is_built_with_the_one_version():
    """Task 8.2 (decision 10): each own image's build takes exactly one argument,
    BP_VERSION, from the one variable; dev.env gives it for a local build, and a build
    without it fails in the Dockerfile (an empty value is never a default version)."""
    dev = config("compose.yaml", env_file=DEV_ENV)
    bare = config("compose.yaml", env_file=None, **own_digest_env())
    for role, builder in ROLE_BUILDER.items():
        assert services(dev)[builder]["build"]["args"] == {"BP_VERSION": "0.0.0-dev"}, role
        assert services(bare)[builder]["build"]["args"] == {"BP_VERSION": ""}, role
        dockerfile = (REPO_ROOT / "images" / role / "Dockerfile").read_text()
        assert dockerfile.count("\nARG BP_VERSION\n") == 1, role
        assert "> /opt/bp/etc/version" in dockerfile, role
        assert 'echo "BP_VERSION must be x.y.z or x.y.z-tag' in dockerfile, role
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count("BP_VERSION: ${BP_VERSION:-}") == 1
    assert text.count("args: *build-args") == len(ROLE_BUILDER)


def test_dev_checkout_uses_the_local_dev_tag_and_build_contexts():
    """The local build path, as a user runs it: --env-file dev.env."""
    cfg = config("compose.yaml", env_file=DEV_ENV)
    for role in OWN_ROLES:
        spec = services(cfg)[ROLE_BUILDER[role]]
        assert spec["image"] == OWN_IMAGE.format(role=role, tag=DEV_TAG)
        assert Path(spec["build"]["context"]) == REPO_ROOT / "images" / role
    assert own_image_violations(cfg) == []
    # tests/container never pulls an own image, whatever its tag.
    for role in OWN_ROLES:
        for name, spec in role_containers(merged())[role].items():
            assert spec["pull_policy"] == "never", name


def test_each_role_image_is_built_by_one_container_and_shared_by_the_rest():
    """Plan Revision 8, call 11: only the first container of each role carries build:; the
    others name the same image: and have no build: key, as firststart does for init. No
    other container runs an own image."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        built = {n: Path(s["build"]["context"]).name for n, s in services(cfg).items()
                 if "build" in s}
        assert built == {builder: role for role, builder in ROLE_BUILDER.items()}, built
        roles = role_containers(cfg)
        for role, containers in roles.items():
            image = services(cfg)[ROLE_BUILDER[role]]["image"]
            for name, spec in containers.items():
                assert spec["image"] == image, (role, name)
                assert ("build" in spec) is (name == ROLE_BUILDER[role]), (role, name)
        own = {n for c in roles.values() for n in c}
        # G6: and markdown-for-agents, the component's own released image (VENDOR_IMAGES).
        assert own == set(services(cfg)) - set(VENDOR_IMAGES), own
    assert set(role_containers(base())["init"]) == {"init", "pre-init", "firststart", "judge-dir"}
    assert set(role_containers(base())["python-services"]) == {"event-router", "a2a-gateway",
                                                                "runtime-security",
                                                                "metrics-engine", "compliance",
                                                                "docs-portal", "memory-dashboard",
                                                                "bphome", "ollama-relay",
                                                                "egress", "authz-broker"}
    assert set(role_containers(base())["node-services"]) == {"memory", "memory-setup",
                                                             "memory-mcp", "agent-economics",
                                                             "economics-setup"}
    assert set(role_containers(base())["workspace"]) == {"project-state", "claude-install",
                                                         "workspace"}


def test_the_workspace_image_takes_the_gateway_from_python_services():
    """Spec M4, section 1.2: the -workspace image takes stack-gateway's files from
    images/python-services/rootfs through the named build context bpgateway, as the Node image
    does, so there is one source. Since Task 4.2 (M4 slice S5) it also takes bpcomponents, the
    components build/stage_component.py staged at their components.lock commits, as
    -python-services does: the marketplace and the seven plugins for the seed, and governance for
    its venv (docs/m4-test-rules.md). No other context."""
    for cfg in (base(), config("compose.yaml", env_file=None, **own_digest_env())):
        contexts = services(cfg)["project-state"]["build"]["additional_contexts"]
        assert {k: Path(v) for k, v in contexts.items()} == {
            "bpbuild": REPO_ROOT / "build",
            "bpgateway": REPO_ROOT / "images" / "python-services" / "rootfs",
            "bpcomponents": REPO_ROOT / ".build" / "components"}
        assert Path(contexts["bpcomponents"]) == Path(
            services(cfg)["event-router"]["build"]["additional_contexts"]["bpcomponents"])


def test_release_configuration_names_every_image_by_digest():
    """The release path with the references in the environment: digests only, and
    nothing else needed."""
    cfg = config("compose.yaml", env_file=None, **own_digest_env())
    assert own_image_violations(cfg) == []
    for name, spec in services(cfg).items():
        assert re.search(r"@sha256:[0-9a-f]{64}$", spec["image"]), name


def test_release_env_file_names_every_image_by_digest(tmp_path):
    """The release path as a user runs it: --env-file images.lock, a file the release
    checker accepts, and no other variable."""
    lock = tmp_path / "images.lock"
    lock.write_text("# written by the release build\n"
                    + "".join(f"{k}={v}\n" for k, v in sorted(own_digest_env().items())))
    check = subprocess.run(["python3", str(REPO_ROOT / "build" / "check_images_lock.py"),
                            str(lock)], capture_output=True, text=True, timeout=60)
    assert check.returncode == 0, check.stderr
    proc = run_config("compose.yaml", env_file=lock)
    assert proc.returncode == 0, proc.stderr
    cfg = json.loads(proc.stdout)
    assert own_image_violations(cfg) == []
    for role, var in OWN_IMAGE_VARS.items():
        for name, spec in role_containers(cfg)[role].items():
            assert spec["image"] == own_digest_env()[var], (role, name)
    for name, spec in services(cfg).items():
        assert re.search(r"@sha256:[0-9a-f]{64}$", spec["image"]), name


@pytest.mark.parametrize("tag", ["rc1", "latest", "1.0.0"])
def test_a_mutable_tag_other_than_dev_is_a_violation(tag):
    """The variables can still name any local tag, but only "dev" passes the rule:
    a release that ships own images by tag fails here and in check_images_lock.py."""
    tagged = {var: OWN_IMAGE.format(role=role, tag=tag) for role, var in OWN_IMAGE_VARS.items()}
    cfg = config("compose.yaml", env_file=None, **tagged)
    assert own_image_violations(cfg) == sorted(
        f"{role}: {OWN_IMAGE.format(role=role, tag=tag)}" for role in OWN_ROLES)


def test_committed_images_lock_is_digest_only():
    """If a release has committed images.lock, the checker must accept it."""
    lock = REPO_ROOT / "images.lock"
    if not lock.exists():
        pytest.skip("no images.lock in this checkout (written at release time)")
    proc = subprocess.run(["python3", str(REPO_ROOT / "build" / "check_images_lock.py"),
                           str(lock)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


# --- secrets inside scripts ----------------------------------------------------------
#
# Where these rules stop. A secret is recognised by its NAME and the SHAPE of the
# code around it, not by its content:
# - an env key that looks secret-ish must be a *_FILE path (test above);
# - a config key that looks secret-ish (api_key, requirepass, password, token,
#   secret, auth) in a script must take a printf placeholder fed from the
#   service's own secret file, or a direct read of that file;
# - a secret file may be read only into a printf that writes a tmpfs file or a
#   socket, or into a client's env variable (PGPASSWORD, REDISCLI_AUTH) inside
#   the health check; never into an argv, stdout or a server's exec line.
# Entropy checks of arbitrary values (FOO: hunter2...) are not used: they flag
# digests, ids and paths, miss short secrets, and so would be noisy and still
# not a guarantee. The generated secrets never appear in compose at all.

SECRET_KEY = re.compile(r"(?i)(api[_-]?key|requirepass|password|passwd|token|secret|auth)"
                        r"([\"']?)(\s*[:=]\s*|\s+)")
SECRET_FLAG = re.compile(r"(?i)^-{1,2}[a-z0-9_-]*(api[_-]?key|requirepass|password|passwd|token"
                         r"|secret|auth)[a-z0-9_-]*$")
# A Valkey ACL rule's password: "user <name> on|off ... >PASSWORD". It has no key
# word, so SECRET_KEY cannot see it.
ACL_PASSWORD = re.compile(r"(?i)\buser\s+[a-z0-9_-]+\s+(?:on|off)\b[^>\n]*?\s>")
CLIENT_SECRET_ENV = {"PGPASSWORD", "REDISCLI_AUTH"}
COMMAND_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")
VALUE_END = r"(?=$|[\s\\'\";)&|>])"


def entry_strings(spec: dict) -> list[str]:
    out: list[str] = []
    for key in ("entrypoint", "command"):
        val = spec.get(key) or []
        out += [val] if isinstance(val, str) else list(val)
    return out


def health_strings(spec: dict) -> list[str]:
    return list((spec.get("healthcheck") or {}).get("test") or [])


def own_read(own: str) -> str:
    # docker compose config re-escapes "$" as "$$" in its output.
    return rf"\$\$?\(cat /secrets/{re.escape(own)}/[a-z0-9][a-z0-9-]*\)"


def literal_secret_violations(cfg: dict) -> list[str]:
    """Secret-ish keys in scripts take only %s (fed from the own file) or an own-file read."""
    out = []
    for name, spec in services(cfg).items():
        own = SECRET_DIRS.get(name)
        values = r"%s" + (f"|{own_read(own)}" if own else "")
        allowed = re.compile(rf"[\"']?(?:{values})[\"']?{VALUE_END}")
        argv = entry_strings(spec)
        # A list argv like ["--api-key", "x"] splits flag and value across items:
        # the flag item must be followed by a read of the own secret file.
        for i, item in enumerate(argv):
            if SECRET_FLAG.match(item):
                nxt = argv[i + 1] if i + 1 < len(argv) else ""
                if not (own and re.fullmatch(rf"[\"']?{own_read(own)}[\"']?", nxt)):
                    out.append(f"{name}: argv flag {item!r} is followed by a literal {nxt[:20]!r}")
        # The joined argv (entrypoint then command) is checked like one script.
        for text in argv + [" ".join(argv)] + health_strings(spec):
            for m in SECRET_KEY.finditer(text):
                rest = text[m.end():]
                if not allowed.match(rest):
                    out.append(f"{name}: {m.group(1)!r} takes a literal: {rest[:40]!r}")
                elif rest.lstrip("\"'").startswith("%s") and not (
                        own and re.search(own_read(own), text)):
                    out.append(f"{name}: {m.group(1)!r} placeholder is not fed from its own file")
            for m in ACL_PASSWORD.finditer(text):
                rest = text[m.end():]
                if not allowed.match(rest):
                    out.append(f"{name}: an ACL user's password is a literal: {rest[:40]!r}")
                elif not (own and re.search(own_read(own), text)):
                    out.append(f"{name}: an ACL user's password is not fed from its own file")
    return out


def secret_read_violations(cfg: dict) -> list[str]:
    """A secret file is read only into a tmpfs file, a socket or a client env variable."""
    out = []
    for name, spec in services(cfg).items():
        tmpfs = tmpfs_paths(spec)
        for kind, texts in (("entrypoint", entry_strings(spec)), ("healthcheck", health_strings(spec))):
            for text in texts:
                if "`" in text:
                    out.append(f"{name}: backtick command substitution in the {kind}")
                for cmd in COMMAND_SPLIT.split(text):
                    cmd = cmd.strip()
                    if cmd.startswith(("bash -c ", "sh -c ")):
                        cmd = cmd.split(" ", 2)[2].lstrip("'\"")
                    if "/secrets/" not in cmd:
                        continue
                    env = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=(\"\$\$?\(cat /secrets/[^)\s]*\)\""
                                   r"|\$\$?\(cat /secrets/[^)\s]*\))\s+(\S.*)$", cmd)
                    if env:
                        if kind != "healthcheck" or env.group(1) not in CLIENT_SECRET_ENV:
                            out.append(f"{name}: secret in env {env.group(1)} of the {kind}")
                        if "/secrets/" in env.group(3) or "$(" in env.group(3):
                            out.append(f"{name}: secret in the argv of {env.group(3).split()[0]}")
                        continue
                    if cmd.startswith("printf "):
                        target = re.search(r">\s*(\S+)\s*['\"]?$", cmd)
                        dest = target.group(1) if target else ""
                        if kind == "entrypoint" and dest.rsplit("/", 1)[0] in tmpfs:
                            continue
                        if kind == "healthcheck" and dest == "&3":
                            continue
                        out.append(f"{name}: printf of a secret to {dest or 'stdout'} in the {kind}")
                        continue
                    out.append(f"{name}: secret reaches the argv of {cmd.split()[0]!r} in the {kind}")
    return out


def final_exec_violations(cfg: dict) -> list[str]:
    """The exec line that becomes the long-running server carries no secret."""
    out = []
    for name, spec in services(cfg).items():
        script = " ".join(entry_strings(spec))
        execs = list(re.finditer(r"(?:^|[\s;&|])exec\s+([^;&|]*)", script))
        if not execs:
            continue
        line = execs[-1].group(1)
        if "$(" in line or "`" in line or "/secrets/" in line:
            out.append(f"{name}: secret on the exec line: {line[:80]!r}")
    return out


def test_scripts_take_secrets_only_from_their_own_files():
    for cfg in (base(), merged()):
        assert literal_secret_violations(cfg) == []
        assert secret_read_violations(cfg) == []
        assert final_exec_violations(cfg) == []


# --- top-level volumes ---------------------------------------------------------------

# state (Task 2.1, spec call 5): the store steps' markers and log.
# runtime-security-data (Task 2.8): its SQLite databases and reports.
# memory-data (Task 2.2, M4): the proof engine's database and key pair, memory its one writer.
# compliance-data (Task 2.3): bpcd's ledger, keys and documents.
# bphome-data (Task 3.1, Milestone 3 spec 2.3): the home app's data, the admin record.
# backups (Task 8.2): the archives of bp backup; mounted by the tools profile's one-shots.
# claude-code (Task 4.1, M4 slice S3): the installed Claude Code, written by claude-install only.
# claude-config and workspace-home (M4 slice S9): the terminal's Claude Code configuration and
# bp's home.
# approval-decisions (Task 5.2): the governance decisions the home app writes.
# approval-requests (Task 4.5): the governance hook's requests, written by bp in workspace.
# step-up and settings (W12c and W12): the files the home app hands compliance and the relay.
VOLUMES = {"secrets", "postgres-data", "qdrant-data", "valkey-data", "event-router-data",
           "metrics-engine-data", "memory-data", "work", "state", "runtime-security-data",
           "compliance-data", "bphome-data", "backups", "claude-code", "claude-config", "workspace-home",
           "approval-decisions", "approval-requests", "step-up", "settings",
           # The AAB release: the broker's ledger, policy and published node id.
           "authz-broker-data"}


def volume_violations(cfg: dict, raw: dict) -> list[str]:
    """Exactly the stack's volumes, local and project-named: no host binds, no sharing.

    ``raw`` is the model from ``config --no-interpolate``, which keeps volumes that
    no service uses (the normal model drops them); ``cfg`` has the resolved names.
    """
    out = []
    declared = raw.get("volumes") or {}
    if set(declared) != VOLUMES:
        out.append(f"declared volumes are {sorted(declared)}, expected {sorted(VOLUMES)}")
    for key, vol in (cfg.get("volumes") or {}).items():
        for field in ("driver", "driver_opts", "external", "labels"):
            if vol.get(field):
                out.append(f"volume {key}: {field} is set")
        if vol.get("name") != f"{cfg['name']}_{key}":
            out.append(f"volume {key}: name {vol.get('name')!r} is not project-scoped")
    for key, vol in declared.items():
        for field in ("driver", "driver_opts", "external", "labels"):
            if (vol or {}).get(field):
                out.append(f"declared volume {key}: {field} is set")
    return out


def models(*files: str, project: str | None = None) -> tuple[dict, dict]:
    """The resolved model and the --no-interpolate model of the same files."""
    resolved = run_config(*files, project=project)
    assert resolved.returncode == 0, resolved.stderr
    args = ["docker", "compose"] + (["-p", project] if project else [])
    for f in files:
        args += ["-f", f]
    raw = subprocess.run([*args, "config", "--format", "json", "--no-interpolate"],
                         cwd=REPO_ROOT, env=_env(None), capture_output=True, text=True,
                         timeout=120)
    assert raw.returncode == 0, raw.stderr
    return json.loads(resolved.stdout), json.loads(raw.stdout)


@pytest.mark.parametrize("project", [None, "bp-test-0123456789ab"])
def test_top_level_volumes_are_exactly_the_stack_volumes(project):
    assert volume_violations(*models("compose.yaml", project=project)) == []


def state_mount_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """The state volume (Task 2.1, spec call 5; plan Revision 8, step A): firststart is its one
    writer, at /state; init mounts it whole, read-only, for the volume check; any other
    service mounts only the marker directory (subpath firststart), read-only, at
    /state/firststart. The root, the log and anything else of the volume stay out of reach."""
    out = []
    for name, spec in services(cfg).items():
        for v in spec.get("volumes") or []:
            if v.get("source") != "state":
                continue
            got = (v.get("target"), bool(v.get("read_only")), (v.get("volume") or {}).get("subpath"))
            # Task 8.1, the profile upgrade: pre-upgrade-begin reads the data's version, and
            # pre-upgrade records the backup it made (VOLUME_WRITER_EXCEPTIONS); review 1,
            # finding 3: a restore of older data checks the state volume is fresh
            # (restore-begin) and records the data's version there (restore, restore-stores).
            want = {"firststart": ("/state", False, None),
                    "init": ("/mnt/volumes/state", True, None),
                    "pre-init": ("/mnt/volumes/state", True, None),
                    "pre-upgrade-begin": ("/state", True, None),
                    "pre-upgrade": ("/state", False, None),
                    "restore-begin": ("/state", True, None),
                    "restore": ("/state", False, None),
                    "restore-stores": ("/state", False, None),
                    # Review 2, finding 1: firststart's block, for the restore.
                    "restore-store-steps": ("/state", False, None)}.get(
                        name, ("/state/firststart", True, "firststart"))
            if got != want:
                out.append(f"{name} mounts state as {got}, expected {want}")
    return out


def test_bphome_mounts_only_the_first_start_markers_read_only():
    """Plan Revision 8, step A: the first-start light reads /state/firststart/<name>.done in
    the home app's container, so a hand start on a half-initialised stack never answers
    /healthz 200. Milestone 3, slice S1: that container is bphome. It gets the marker
    directory and nothing else of the volume, and no new secret group or port; front, Caddy
    alone, mounts no volume at all."""
    for cfg in (base(), merged()):
        bphome = services(cfg)["bphome"]
        assert [(v["source"], v["target"], bool(v.get("read_only")),
                 (v.get("volume") or {}).get("subpath")) for v in bphome["volumes"]] == [
            ("secrets", "/secrets/bphome", True, "bphome"),
            ("state", "/state/firststart", True, "firststart"),
            ("bphome-data", "/data/bphome", False, None),
            # Task 5.2: the governance decisions, written here only (bphome/approvals.py).
            ("approval-decisions", "/data/approvals/decisions", False, None),
            # Task 4.5: bp's approval requests, read through bp's group 7400 (READ_GROUPS).
            ("approval-requests", "/data/approvals/requests", True, None),
            # W12c and W12: the two share volumes, written here only (SHARES).
            ("step-up", "/secrets/step-up", False, None),
            ("settings", "/settings", False, None)]
        assert bphome["group_add"] == ["7005", "7400", "7018", "7019"]
        assert not services(cfg)["front"].get("volumes")
        assert state_mount_violations(cfg) == []


# --- the terminal (Task 4.4, M4 slice S9) ---------------------------------------------

# The gateway's three settings, the whole environment: HOME, CLAUDE_CONFIG_DIR, PATH, TERM,
# LANG and SHELL are constants of the run script, so nothing in compose chooses a host, a port,
# a URL, an interpreter or a script the terminal uses (owner ruling: no variable chooses where
# a credential goes; the sign-in is Claude Code's own file in claude-config).
WORKSPACE_ENV = {"BP_SERVICE": "workspace", "BP_GATEWAY_FORWARD": "8180:7681",
                 "BP_GATEWAY_ALLOW": "front,bphome"}
WORKSPACE_MOUNTS = [
    ("volume", "work", "/work", False, None),
    ("volume", "claude-code", "/opt/claude-code", True, None),
    ("volume", "claude-config", "/data/claude", False, None),
    ("volume", "workspace-home", "/home/bp", False, None),
    # Task 4.5 (M4 slice S10): its one secrets directory, read-only by subpath (spec M4 open
    # call N13, option a), and lane 5's two approval volumes, the workspace side: the
    # requests read-write, the decisions read-only (CORRECTION section of lane 5's interface).
    ("volume", "secrets", "/secrets/workspace", True, "workspace"),
    ("volume", "approval-requests", "/data/approvals/requests", False, None),
    ("volume", "approval-decisions", "/data/approvals/decisions", True, None),
    # Marc's ruling (2026-11-20): the user's choice of the judge's model, bphome-data's judge/.
    ("volume", "bphome-data", "/data/setup/judge", True, "judge")]
# bp's groups beside its own 7400 (Task 4.5): claude-install's 7401 (the installed Claude Code,
# S9), the home app's 7108 (the 0640 decisions, read-only) and its own secret group 7014.
WORKSPACE_GROUPS = ["7401", "7108", "7014"]
WORKSPACE_SECRET_GID = "7014"
WORKSPACE_DEPENDS = {"init": DONE, "claude-install": DONE, "judge-dir": DONE}
TERMINAL_VOLUMES = {"claude-config": "/data/claude", "workspace-home": "/home/bp"}


def workspace_violations(cfg: dict) -> list[str]:
    """The terminal's container: the -workspace image without a build key, as bp (7400:7400)
    with claude-install's group 7401, the home app's 7108 and its own secret group 7014 (Task
    4.5), the gateway's three settings and no other variable (none of them a secret's), agent
    only, exactly its eight volumes (one secrets directory, its own, read-only), Docker's init
    and a plain /tmp, the image's entrypoint (the gateway) and check, and nothing that could
    move a name, an address or what runs (no host entry, resolver, alias, port, command or
    entrypoint). It waits for init and claude-install."""
    spec = services(cfg).get("workspace")
    if spec is None:
        return ["there is no workspace service"]
    out = []
    image = (services(cfg).get("project-state") or {}).get("image")
    if spec.get("image") != image or "build" in spec:
        out.append("workspace does not run the -workspace image without a build key")
    if spec.get("user") != "7400:7400":
        out.append(f"workspace runs as {spec.get('user')}")
    if spec.get("group_add") != WORKSPACE_GROUPS:
        out.append(f"workspace has groups {spec.get('group_add')}")
    if (spec.get("environment") or {}) != WORKSPACE_ENV:
        out.append(f"workspace environment is {sorted(spec.get('environment') or {})}")
    for key in spec.get("environment") or {}:
        if SECRETISH.search(key):
            out.append(f"workspace has a secret variable {key}")
    nets = spec.get("networks") or {}
    if set(nets) != {"agent"} or spec.get("network_mode"):
        out.append(f"workspace joins {sorted(nets)}")
    for net, opts in nets.items():
        if opts:
            out.append(f"workspace sets {sorted(opts)} on {net}")
    mounts = [(v.get("type"), v.get("source"), v.get("target"), bool(v.get("read_only")),
               (v.get("volume") or {}).get("subpath")) for v in spec.get("volumes") or []]
    if mounts != WORKSPACE_MOUNTS:
        out.append(f"workspace mounts {mounts}")
    if spec.get("tmpfs") != ["/tmp"]:
        out.append(f"workspace tmpfs is {spec.get('tmpfs')}")
    if spec.get("init") is not True:
        out.append("workspace has no init: true (the gateway would be PID 1)")
    if spec.get("restart") != "unless-stopped":
        out.append(f"workspace restart is {spec.get('restart')!r}")
    health = spec.get("healthcheck") or {}
    if health.get("test") != ["CMD", "/opt/bp/bin/healthcheck"] or health.get("disable"):
        out.append(f"workspace health check is {health}")
    for key in ("entrypoint", "command", "extra_hosts", "dns", "dns_search", "dns_opt",
                "configs", "secrets", "env_file", "ports", "expose", "sysctls", "devices",
                "cap_add", "labels", "working_dir", "domainname", "hostname", "links",
                "external_links", "privileged", "pid", "ipc", "shm_size", "stdin_open", "tty"):
        if spec.get(key):
            out.append(f"workspace sets {key}")
    deps = {s: d.get("condition") for s, d in (spec.get("depends_on") or {}).items()}
    if deps != WORKSPACE_DEPENDS:
        out.append(f"workspace waits for {deps}")
    for key, want in (("read_only", True), ("cap_drop", ["ALL"]),
                      ("security_opt", ["no-new-privileges:true"])):
        if spec.get(key) != want:
            out.append(f"workspace {key} is {spec.get(key)}")
    return out


def terminal_volume_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """claude-config and workspace-home: workspace is the one container that mounts each, read-
    write at its path; init mounts each whole, read-only, for the volume check, and so does
    pre-init, its twin (Task 8.1); nobody else mounts either, nor anything at /data/claude or
    /home/bp."""
    out = []
    for vol, path in TERMINAL_VOLUMES.items():
        want = {"workspace": (path, False, None),
                **{n: (f"/mnt/volumes/{vol}", True, None) for n in INIT_TWINS}}
        got = {name: (v.get("target"), bool(v.get("read_only")),
                      (v.get("volume") or {}).get("subpath"))
               for name, spec in services(cfg).items() for v in spec.get("volumes") or []
               if v.get("source") == vol}
        if got != want:
            out.append(f"{vol} is mounted as {got}, expected {want}")
        for name, spec in services(cfg).items():
            if name != "workspace" and any(str(v.get("target", "")).startswith(path)
                                           for v in spec.get("volumes") or []):
                out.append(f"{name} mounts something at {path}")
    return out


def test_the_terminal_runs_under_the_gateway_as_bp_with_constant_destinations():
    """Spec M4, section 2 table: workspace, uid 7400, one child under stack-gateway, network
    agent; since Task 4.5 its one secret mount is its own directory, read-only.
    workspace_violations on the shipped stack, the test stack and a release configuration; and
    the image ships the service the gateway starts."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        assert workspace_violations(cfg) == []
        assert terminal_volume_violations(cfg) == []
        assert [(m["target"], m.get("read_only"), m["volume"]["subpath"])
                for m in secret_mounts(services(cfg)["workspace"])] == [
            ("/secrets/workspace", True, "workspace")]
    service = WS_ROOTFS / "opt" / "bp" / "services" / "workspace"
    for name in ("run", "data/check"):
        assert os.access(service / name, os.X_OK), name
    assert (service / "data" / "probe").is_file()
    # The relay's target is ttyd's constant listener, on loopback, in the run script.
    port = WORKSPACE_ENV["BP_GATEWAY_FORWARD"].split(":")[1]
    run = (service / "run").read_text()
    assert f"-i 127.0.0.1 -p {port} " in run and "0.0.0.0" not in run
    assert services(merged())["workspace"]["pull_policy"] == "never"


def test_the_terminal_volumes_are_bp_s_alone_and_init_premakes_them():
    """S9: claude-config (CLAUDE_CONFIG_DIR, with the sign-in) and workspace-home (bp's home):
    7400:7400 0700 in volume-owners, made at init's mount points by the init image (the table),
    which mounts each first. The -workspace image makes /home/bp (bp's home) but not
    /data/claude (container suite m38-s44: an image entry named claude fails the layer test,
    and a fresh volume took the image directory's owner instead of init's)."""
    for vol in TERMINAL_VOLUMES:
        assert [vol, "7400", "7400", "0700"] in read_table("volume-owners")
        assert [f"/mnt/volumes/{vol}"] in read_table("volume-mounts")
    dockerfile = (REPO_ROOT / "images" / "workspace" / "Dockerfile").read_text()
    assert "install -d -o 7400 -g 7400 -m 0700 /home/bp\n" in dockerfile
    assert "-m 0700 /data/claude" not in dockerfile


# --- bp's least privilege (Task 4.5, M4 slice S10) ------------------------------------------

# Lane 5's interface, CORRECTION section: each approval volume, who mounts it where and how.
APPROVAL_MOUNTS = {
    "approval-requests": {"workspace": ("/data/approvals/requests", False, None),
                          "bphome": ("/data/approvals/requests", True, None),
                          **{n: ("/mnt/volumes/approval-requests", True, None)
                             for n in INIT_TWINS}},
    "approval-decisions": {"bphome": ("/data/approvals/decisions", False, None),
                           "workspace": ("/data/approvals/decisions", True, None),
                           **{n: ("/mnt/volumes/approval-decisions", True, None)
                              for n in INIT_TWINS}},
}
# (init's twin pre-init, Task 8.1, mounts what init mounts: INIT_TWINS.)


def approval_volume_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """The approvals (Task 5.2 and Task 4.5): the governance hook, as bp in workspace, writes
    requests and must not be able to write a decision; the home app, bphome, writes decisions
    and reads requests. So each volume has its one writer, the other side mounts it read-only
    at the same path, init mounts it whole and read-only, nobody else mounts it or anything
    under /data/approvals, and each reader holds the writer's group, which no other container
    holds (bp 7108; bphome 7400)."""
    out = []
    for vol, want in APPROVAL_MOUNTS.items():
        got = {name: (v.get("target"), bool(v.get("read_only")),
                      (v.get("volume") or {}).get("subpath"))
               for name, spec in services(cfg).items() for v in spec.get("volumes") or []
               if v.get("source") == vol}
        if got != want:
            out.append(f"{vol} is mounted as {got}, expected {want}")
    for name, spec in services(cfg).items():
        for v in spec.get("volumes") or []:
            if str(v.get("target", "")).startswith("/data/approvals") and \
                    v.get("source") not in APPROVAL_MOUNTS:
                out.append(f"{name} mounts {v.get('source')} at {v.get('target')}")
    groups = {name: set(spec.get("group_add") or []) for name, spec in services(cfg).items()}
    if "7108" not in groups.get("workspace", set()):
        out.append("workspace cannot read the decisions (no group 7108)")
    if "7400" not in groups.get("bphome", set()):
        out.append("bphome cannot read the requests (no group 7400)")
    for name, held in groups.items():
        if name != "workspace" and "7108" in held:
            out.append(f"{name} holds the home app's group 7108")
        if name != "bphome" and "7400" in held:
            out.append(f"{name} holds bp's group 7400")
    return out


def test_the_approval_volumes_are_lane_5s_rows_and_mounts():
    """Lane 5's interface (CORRECTION, 2026-11-18): approval-requests 7400 7400 0750, written
    by bp in workspace at /data/approvals/requests and read-only in bphome, which adds group
    7400; approval-decisions 7108 7108 0750, written by bphome and read-only in workspace,
    which adds 7108. Each has a volume-mounts row, init's read-only mount, and a mount point in
    its writer's image with the volume's owner and mode."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        assert approval_volume_violations(cfg) == []
    rows = read_table("volume-owners")
    assert ["approval-requests", "7400", "7400", "0750"] in rows
    assert ["approval-decisions", "7108", "7108", "0750"] in rows
    for vol in APPROVAL_MOUNTS:
        assert [f"/mnt/volumes/{vol}"] in read_table("volume-mounts")
    dockerfile = (REPO_ROOT / "images" / "workspace" / "Dockerfile").read_text()
    dockerfile = re.sub(r"\\\n", " ", dockerfile)
    assert "install -d -o 0 -g 0 -m 0755 /data/approvals " in dockerfile
    assert "install -d -o 7400 -g 7400 -m 0750 /data/approvals/requests" in dockerfile


def test_workspace_secret_directory_is_its_own_and_holds_the_canary_and_memory_s_token():
    """Task 4.5 (spec M4 open call N13, option a; docs/m4-test-rules.md, slice S10): bp's tokens
    live in /secrets/workspace, read-only, the terminal's one secret mount, not in a copy under
    /home/bp. Its own secret group is the first free gid of the conductor's allocation, 7014
    (spec M4 section 2; 7009 to 7013, 7015 and 7017 are used on other branches). In release one
    no token ships there: the one file init generates there is the G4 canary (owner ruling
    2026-11-20, "Canary file"), a made-up value and no credential, and no table copies or
    derives a secret into it. A token added later must change this test, with its scope test
    (tests/container/test_workspace_privilege.py, test_workspace_tokens_are_scoped). F3 added
    the first: a copy of memory-mcp's token (plan Task 4.5, "memory MCP"), which opens memory's
    MCP server through memory-mcp's gateway and nothing else
    (tests/container/test_workspace_memory_mcp.py)."""
    groups = dict(read_table("secret-groups"))
    assert groups["workspace"] == WORKSPACE_SECRET_GID
    assert WORKSPACE_SECRET_GID not in {"7009", "7010", "7011", "7012", "7013", "7015", "7017"}
    assert read_table("secret-dirs") == [["workspace"]]
    assert [r for r in read_table("secrets") if r[0] == "workspace"] == [
        ["workspace", "canary-token"]]
    assert [r for r in read_table("shared-secrets") if r[2] == "workspace"] == [
        ["memory-mcp", "token", "workspace"],
        # v1.0.8: the cost service's ingest token, which records token counts and reads nothing.
        ["agent-economics", "ingest-token", "workspace"]]
    assert [r for r in read_table("derived-secrets") if r[0] == "workspace"] == []
    for cfg in (base(), merged()):
        spec = services(cfg)["workspace"]
        assert [(m["target"], m.get("read_only"), m["volume"]["subpath"])
                for m in secret_mounts(spec)] == [("/secrets/workspace", True, "workspace")]
        assert WORKSPACE_SECRET_GID in spec["group_add"]
        assert WORKSPACE_SECRET_GID in services(cfg)["init"]["group_add"]
        # The plan's /home/bp/.config/bulletproof/tokens 0600 is not used (N13 a): nothing in
        # compose names a tokens path, and no variable points at the directory.
        assert not [t for t in strings_of(spec) if "/.config/bulletproof" in t]
        assert not [k for k in (spec.get("environment") or {}) if SECRETISH.search(k)]


# --- Task 4.3: validation-gate's judge on the stack's Ollama relay ---------------------------

# Spec M4, open call N15 (a): the terminal's validation-gate judge reaches the user's Ollama
# through the stack's Ollama relay, workspace added to its callers, and never through egress
# (Ollama is not on egress's list). stack-gateway lets a peer in only when its address is one
# that a name of BP_GATEWAY_ALLOW resolves to (stack-gateway, Gateway.allowed), so the relay's
# list is exactly these four names: egress and front, which share agent with it, are not on it
# and get no answer. The relay joins exactly edge (its way out), internal (memory's and
# memory-dashboard's) and agent (workspace's); agent and internal are internal networks, so
# agent gives it no second way out, and egress's own list (EGRESS_ENV) does not name it.
JUDGE_ROUTE_ALLOW = ["bphome", "memory", "memory-dashboard", "memory-mcp", "workspace"]
JUDGE_ROUTE_NETWORKS = {"edge", "internal", "agent"}
JUDGE_SEED = (REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "claude-seed"
              / "validation-gate-config.json")


def judge_route_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """The relay's callers and networks are exactly the judge route's; workspace shares only
    agent with it; nothing on either side sets an alias; egress's list never names the relay."""
    out = []
    relay = services(cfg).get("ollama-relay") or {}
    env = relay.get("environment") or {}
    allow = (env.get("BP_GATEWAY_ALLOW") or "").split(",")
    if allow != JUDGE_ROUTE_ALLOW:
        out.append(f"ollama-relay lets in {allow}, expected {JUDGE_ROUTE_ALLOW}")
    if env.get("BP_GATEWAY_FORWARD") != "8180:11434":
        out.append(f"ollama-relay relays {env.get('BP_GATEWAY_FORWARD')}, expected 8180:11434")
    nets = relay.get("networks") or {}
    if set(nets) != JUDGE_ROUTE_NETWORKS:
        out.append(f"ollama-relay joins {sorted(nets)}, expected {sorted(JUDGE_ROUTE_NETWORKS)}")
    workspace = services(cfg).get("workspace") or {}
    for name, spec_nets in (("ollama-relay", nets), ("workspace", workspace.get("networks") or {})):
        for net, opts in spec_nets.items():
            if opts:
                out.append(f"{name} sets {sorted(opts)} on {net}")
    shared = set(workspace.get("networks") or {}) & set(nets)
    if shared != {"agent"}:
        out.append(f"workspace and ollama-relay share {sorted(shared)}, expected agent only")
    if ((cfg.get("networks") or {}).get("agent") or {}).get("internal") is not True:
        out.append("agent is not internal")
    egress = ((services(cfg).get("egress") or {}).get("environment") or {})
    if "ollama-relay" in (egress.get("BP_GATEWAY_ALLOW") or "").split(","):
        out.append("egress lets ollama-relay in")
    return out


def test_the_judge_reaches_the_relay_and_nothing_else_new():
    """The relay's allow list is exactly bphome, memory, memory-dashboard, memory-mcp (F3) and
    workspace, its
    networks exactly edge, internal and agent; egress's list and networks are unchanged; and
    the URL the seed gives validation-gate is this relay's gateway (the compose service name
    and the port its gateway listens on), so the seed and compose cannot drift apart."""
    for cfg in (base(), merged()):
        assert judge_route_violations(cfg) == []
        relay = services(cfg)["ollama-relay"]
        assert relay["environment"]["BP_GATEWAY_ALLOW"] == \
            "bphome,memory,memory-dashboard,memory-mcp,workspace"
        assert set(relay["networks"]) == {"edge", "internal", "agent"}
        assert services(cfg)["egress"]["environment"] == EGRESS_ENV
        assert set(services(cfg)["egress"]["networks"]) == {"edge", "install", "agent"}
        assert set(services(cfg)["workspace"]["networks"]) == {"agent"}
    url = urllib.parse.urlsplit(json.loads(JUDGE_SEED.read_text(encoding="utf-8"))["OLLAMA_URL"])
    listen = int(services(base())["ollama-relay"]["environment"]["BP_GATEWAY_FORWARD"].split(":")[0])
    assert (url.scheme, url.hostname, url.port, url.path) == ("http", "ollama-relay", listen,
                                                              "/api/generate")
    assert url.hostname in services(base())
# Process limits (owner ruling 2026-11-20, "Limit workspace + claude-install"): the terminal,
# where the untrusted agent runs, gets 2048; the installer 512, a conservative value, not
# measured at the install's peak (the conductor's correction of 2026-11-20: container suite
# m44full1 sampled it every 20 s, peak 3 tasks in 7 samples and its one-off runs 1,
# _handoff/2026-11-17/installer/pids-peaks-m44full1.tsv; Task 10.2's clean-machine run takes
# the measurement). No other service gets one: the stack services' thread counts scale with
# the host's CPUs (SECURITY.md, "Process limits").
PIDS_LIMITS = {"workspace": 2048, "claude-install": 512}


def pids_limit_violations(cfg: dict) -> list[str]:
    """Each service's pids_limit is exactly PIDS_LIMITS' (absent for every other service), and
    no service sets a process limit the other way, deploy.resources.limits.pids."""
    out = []
    for name, spec in services(cfg).items():
        got, want = spec.get("pids_limit"), PIDS_LIMITS.get(name)
        if got != want:
            out.append(f"{name} pids_limit is {got!r}, expected {want!r}")
        limits = ((spec.get("deploy") or {}).get("resources") or {}).get("limits") or {}
        if "pids" in limits:
            out.append(f"{name} sets deploy.resources.limits.pids {limits['pids']!r}")
    return out


def test_pids_limits_are_the_terminal_s_and_the_installer_s_only():
    """workspace 2048 and claude-install 512, in the shipped stack, the test stack and a
    release configuration; no other service sets a process limit, so none gains one by
    accident."""
    for cfg in (base(), merged(), config("compose.yaml", env_file=None, **own_digest_env())):
        assert pids_limit_violations(cfg) == []
        assert services(cfg)["workspace"]["pids_limit"] == 2048
        assert services(cfg)["claude-install"]["pids_limit"] == 512
        assert {n for n, s in services(cfg).items() if "pids_limit" in s} == {
            "workspace", "claude-install"}


# --- markdown-for-agents, the page-read route's converter (G6) -------------------------

# Its environment is the converter's own settings and nothing else: detection and the envelope
# on, no trusted host (a trusted host is served unframed, so every read of it is refused), and
# what the stack does not use off (documents, the Playwright browser, the classifier, which
# would call an Ollama it cannot reach). No variable names a secret, an address or a file.
MFA_ENV = {"INJECTION_DETECTION": "on", "INJECTION_ENVELOPE": "on", "INJECTION_TRUSTED_HOSTS": "",
           "INJECTION_CLASSIFIER": "off", "DOC_CONVERSION": "off", "PLAYWRIGHT_ENABLED": "false"}
MFA_KEYS = {"image", "container_name", "user", "init", "environment", "tmpfs", "networks",
            "healthcheck", "read_only", "cap_drop", "security_opt", "restart", "depends_on"}


def web_violations(cfg: dict, raw: dict | None = None) -> list[str]:
    """G6: markdown-for-agents runs its pinned release image as the image's user, hardened, on
    web and web-health, with the converter's own settings only (MFA_ENV), no volume, secret,
    group or port, waiting for init alone (DEPENDS), and a health check that fails unless its
    /health reports the envelope on and no trusted host. web is internal and holds it and
    a2a-gateway only; web-health is internal and holds it and bphome only (its light)."""
    out = []
    spec = services(cfg).get("markdown-for-agents")
    if spec is None:
        return ["there is no markdown-for-agents service"]
    for key in sorted(set(spec) - MFA_KEYS - {"command", "entrypoint", "pull_policy"}):
        out.append(f"markdown-for-agents sets {key}")
    if spec.get("command") or spec.get("entrypoint"):
        out.append("markdown-for-agents replaces its image's command")
    if spec.get("image") != VENDOR_IMAGES["markdown-for-agents"]:
        out.append(f"markdown-for-agents runs {spec.get('image')}")
    if spec.get("user") != VENDOR_USERS["markdown-for-agents"] or spec.get("init") is not True:
        out.append("markdown-for-agents is not the image's user under Docker's init")
    if (spec.get("environment") or {}) != MFA_ENV:
        out.append(f"markdown-for-agents' environment is {spec.get('environment')!r}")
    if spec.get("tmpfs") != ["/tmp:uid=1002,gid=1002,mode=0700"]:
        out.append(f"markdown-for-agents' tmpfs is {spec.get('tmpfs')!r}")
    if set(spec.get("networks") or {}) != {"web", "web-health"}:
        out.append(f"markdown-for-agents joins {sorted(spec.get('networks') or {})}")
    if set(spec.get("depends_on") or {}) != {"init"}:
        out.append(f"markdown-for-agents waits for {sorted(spec.get('depends_on') or {})}")
    test = " ".join((spec.get("healthcheck") or {}).get("test") or [])
    for needle in ('h.get("envelope") == "on"', 'h.get("trusted_hosts") == []',
                   'h.get("status") == "ok"', 'h.get("injection") == "on"',
                   "sys.exit(0 if ok else 1)", '"127.0.0.1", 8090'):
        if needle not in test:
            out.append(f"markdown-for-agents' health check does not check {needle}")
    web = (cfg.get("networks") or {}).get("web") or {}
    if web.get("internal") is not True:
        out.append("web is not internal")
    members = {n for n, sp in services(cfg).items() if "web" in (sp.get("networks") or {})}
    if members != {"a2a-gateway", "markdown-for-agents"}:
        out.append(f"web holds {sorted(members)}")
    health = (cfg.get("networks") or {}).get("web-health") or {}
    if health.get("internal") is not True:
        out.append("web-health is not internal")
    members = {n for n, sp in services(cfg).items()
               if "web-health" in (sp.get("networks") or {})}
    if members != {"bphome", "markdown-for-agents"}:
        out.append(f"web-health holds {sorted(members)}")
    return out


def test_markdown_for_agents_is_the_pinned_converter_on_web_and_web_health():
    for cfg in (base(), merged()):
        assert web_violations(cfg) == []


# --- mutants that must stay killed ---------------------------------------------------

# The exporter's health check lines in compose.yaml (M4 slice S8), the anchor of its mutants.
PROJECT_STATE_HEALTH = (
    "      # The gateway's one verdict on the exporter (child, data/check, relay probe).\n"
    '      test: ["CMD", "/opt/bp/bin/healthcheck"]')

RULES = {
    "literal": lambda cfg, raw: literal_secret_violations(cfg),
    "read": lambda cfg, raw: secret_read_violations(cfg),
    "exec": lambda cfg, raw: final_exec_violations(cfg),
    "health": lambda cfg, raw: healthcheck_violations(cfg),
    "volumes": volume_violations,
    "state": state_mount_violations,
    "bridge": bridge_violations,
    "bphome-data": bphome_data_violations,
    "writers": volume_writer_violations,
    "init-twin": init_twin_violations,
    "ollama-relay": relay_mount_violations,
    "outside": outside_access_violations,
    "egress": lambda cfg, raw: egress_violations(cfg),
    "install": lambda cfg, raw: claude_install_violations(cfg),
    "project-state": lambda cfg, raw: project_state_violations(cfg),
    "workspace": lambda cfg, raw: workspace_violations(cfg),
    "terminal-volumes": terminal_volume_violations,
    "approvals": approval_volume_violations,
    "judge-route": judge_route_violations,
    "judge-choice": judge_choice_violations,
    "judge-dir": judge_dir_violations,
    "pids": lambda cfg, raw: pids_limit_violations(cfg),
    "web": web_violations,
}
# The terminal's health check lines in compose.yaml (M4 slice S9), the anchor of its mutants.
WORKSPACE_HEALTH = (
    "      # The gateway's one verdict on the terminal (child, data/check, relay probe).\n"
    '      test: ["CMD", "/opt/bp/bin/healthcheck"]')
# judge-dir's one mount, with the two lines before it: since Task 8.2 restore-bphome mounts
# bphome-data at the same target, so the mount line alone is not a unique anchor.
JUDGE_DIR_LINE = ("    network_mode: none\n    volumes:\n"
                  "      - {type: volume, source: bphome-data, target: /mnt/volumes/bphome-data}\n")
JUDGE_DIR_DEPENDS = "      judge-dir:\n        condition: service_completed_successfully\n"
JUDGE_CHOICE_LINE = ("      - {type: volume, source: bphome-data, target: /data/setup/judge, "
                     "read_only: true, volume: {subpath: judge}}\n")
MUTANTS = [
    # Marc's ruling (2026-11-20): the terminal's one view of the home app's data.
    ("judge-choice-writable", JUDGE_CHOICE_LINE,
     JUDGE_CHOICE_LINE.replace("read_only: true, ", ""), "judge-choice"),
    ("judge-choice-whole-volume", JUDGE_CHOICE_LINE,
     JUDGE_CHOICE_LINE.replace(", volume: {subpath: judge}", ""), "judge-choice"),
    ("judge-choice-other-subpath", JUDGE_CHOICE_LINE,
     JUDGE_CHOICE_LINE.replace("subpath: judge", "subpath: judge/.."), "judge-choice"),
    ("judge-choice-other-path", JUDGE_CHOICE_LINE,
     JUDGE_CHOICE_LINE.replace("/data/setup/judge", "/data/bphome"), "judge-choice"),
    ("judge-choice-second-mount", JUDGE_CHOICE_LINE, JUDGE_CHOICE_LINE + JUDGE_CHOICE_LINE.replace(
        "/data/setup/judge, read_only: true, volume: {subpath: judge}",
        "/data/setup/all, read_only: true"), "judge-choice"),
    ("judge-choice-gone", JUDGE_CHOICE_LINE, "", "judge-choice"),
    ("judge-choice-on-bphome-data-rule", JUDGE_CHOICE_LINE,
     JUDGE_CHOICE_LINE.replace("subpath: judge", "subpath: setup"), "bphome-data"),
    # Marc's ruling (6): judge-dir, the owner one-shot that makes judge/.
    ("judge-dir-second-writable-mount", JUDGE_DIR_LINE, JUDGE_DIR_LINE
     + "      - {type: volume, source: claude-config, target: /mnt/volumes/claude-config}\n",
     "judge-dir"),
    ("judge-dir-second-bphome-data-mount", JUDGE_DIR_LINE, JUDGE_DIR_LINE
     + "      - {type: volume, source: bphome-data, target: /data/bphome}\n", "judge-dir"),
    ("judge-dir-joins-a-network", "    network_mode: none\n    volumes:\n      - {type: volume, "
     "source: bphome-data, target: /mnt/volumes/bphome-data}\n",
     "    networks: [internal]\n    volumes:\n      - {type: volume, "
     "source: bphome-data, target: /mnt/volumes/bphome-data}\n", "judge-dir"),
    ("judge-dir-init-bphome-data-writable",
     "target: /mnt/volumes/bphome-data, read_only: true}", "target: /mnt/volumes/bphome-data}",
     "judge-dir"),
    ("judge-dir-depends-on-started", JUDGE_DIR_DEPENDS,
     JUDGE_DIR_DEPENDS.replace("service_completed_successfully", "service_started"),
     "judge-dir"),
    ("judge-dir-depends-on-started-workspace-rule", JUDGE_DIR_DEPENDS,
     JUDGE_DIR_DEPENDS.replace("service_completed_successfully", "service_started"),
     "workspace"),
    ("judge-dir-depends-on-gone", JUDGE_DIR_DEPENDS, "", "judge-dir"),
    ("judge-dir-as-root", '    user: "7108:7108"\n    network_mode: none\n',
     '    user: "0:0"\n    network_mode: none\n', "judge-dir"),
    # Review m56-65, LOW 2: #56's one-writer rule allows judge-dir as bphome-data's second
    # writer only as a one-shot as the volume's owner (OWNER_ONE_SHOTS).
    ("judge-dir-as-root-writers-rule", '    user: "7108:7108"\n    network_mode: none\n',
     '    user: "0:0"\n    network_mode: none\n', "writers"),
    ("judge-dir-long-running-writers-rule",
     '-judge-dir\n    restart: "no"\n', '-judge-dir\n    restart: unless-stopped\n', "writers"),
    ("judge-dir-long-running",
     '-judge-dir\n    restart: "no"\n', '-judge-dir\n    restart: unless-stopped\n', "judge-dir"),
    ("judge-dir-gains-a-capability", '    user: "7108:7108"\n    network_mode: none\n',
     '    user: "7108:7108"\n    cap_add: [CHOWN]\n    network_mode: none\n', "judge-dir"),
    ("judge-dir-writable-root", '    user: "7108:7108"\n    network_mode: none\n',
     '    user: "7108:7108"\n    read_only: false\n    network_mode: none\n', "judge-dir"),
    ("judge-dir-new-privileges", '    user: "7108:7108"\n    network_mode: none\n',
     '    user: "7108:7108"\n    security_opt: []\n    network_mode: none\n', "judge-dir"),
    ("judge-dir-gains-environment", '    user: "7108:7108"\n    network_mode: none\n',
     '    user: "7108:7108"\n    environment: {BP_BPHOME_DATA_DIR: /tmp}\n'
     '    network_mode: none\n', "judge-dir"),
    # Task 8.1, review 1, finding 1: pre-init is init's block and nothing more.
    ("pre-init-gains-a-group", '    command: ["early"]\n',
     '    command: ["early"]\n    group_add: ["7020"]\n', "init-twin"),
    ("init-stops-waiting-for-the-backup",
     "      <<: *after-pre-init\n      pre-upgrade:\n        condition: "
     "service_completed_successfully\n        required: false\n",
     "      <<: *after-pre-init\n", "init-twin"),
    # finding 1: a literal secret in a script
    ("qdrant-api-key-literal", 'api_key: "%s"', 'api_key: "hunter2hunter2"', "literal"),
    ("valkey-requirepass-literal", 'requirepass "%s"', 'requirepass "hunter2hunter2"', "literal"),
    ("postgres-health-literal", 'PGPASSWORD="$$(cat /secrets/postgres/superuser)"',
     "PGPASSWORD=hunter2hunter2", "literal"),
    ("qdrant-health-header-literal", "api-key: %s", "api-key: hunter2hunter2", "literal"),
    ("qdrant-reads-valkey-secret", '"$$(cat /secrets/qdrant/api-key)" > /run/qdrant/config.yaml',
     '"$$(cat /secrets/valkey/password)" > /run/qdrant/config.yaml', "literal"),
    # finding 2: a secret in an argv, on stdout or on the exec line
    ("valkey-exec-requirepass", "exec valkey-server /run/valkey/valkey.conf",
     'exec valkey-server /run/valkey/valkey.conf --requirepass "$$(cat /secrets/valkey/password)"',
     "exec"),
    ("valkey-exec-requirepass-argv", "exec valkey-server /run/valkey/valkey.conf",
     'exec valkey-server /run/valkey/valkey.conf --requirepass "$$(cat /secrets/valkey/password)"',
     "read"),
    ("qdrant-exec-api-key", "exec /qdrant/qdrant --config-path",
     'exec /qdrant/qdrant --api-key "$$(cat /secrets/qdrant/api-key)" --config-path', "exec"),
    ("valkey-exec-backtick", "exec valkey-server /run/valkey/valkey.conf",
     "exec valkey-server /run/valkey/valkey.conf --requirepass `cat /secrets/valkey/password`",
     "exec"),
    ("valkey-health-cli-a", 'REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n'
                            "          valkey-cli -h 127.0.0.1 ping",
     'valkey-cli -a "$$(cat /secrets/valkey/password)" -h 127.0.0.1 ping', "read"),
    ("postgres-health-argv-too", "psql -h 127.0.0.1 -U postgres",
     'psql -h 127.0.0.1 -U postgres --password="$$(cat /secrets/postgres/superuser)"', "read"),
    ("valkey-printf-to-stdout", '"$$(cat /secrets/valkey/password)" > /run/valkey/valkey.conf &&',
     '"$$(cat /secrets/valkey/password)" &&', "read"),
    ("valkey-printf-off-tmpfs", "> /run/valkey/valkey.conf &&\n        exec",
     "> /data/valkey.conf &&\n        exec", "read"),
    ("valkey-secret-in-server-env", "exec valkey-server",
     'VALKEY_PASSWORD="$$(cat /secrets/valkey/password)" valkey-server', "read"),
    # finding 3: a disabled or missing health check
    ("postgres-health-disabled", "    healthcheck:\n      <<: *health\n      # An authenticated query",
     "    healthcheck:\n      <<: *health\n      disable: true\n      # An authenticated query",
     "health"),
    ("front-health-missing", "      # container's own job. /healthz stays the whole stack's answer.\n"
                             '      test: ["CMD", "/opt/bp/bin/healthcheck"]',
     "      # no test", "health"),
    # finding 4: host binds through a volume definition, extra, external or shared volumes
    ("postgres-data-driver-bind", "  postgres-data: {}",
     "  postgres-data: {driver: local, driver_opts: {type: none, o: bind, device: /etc}}",
     "volumes"),
    ("extra-volume", "  event-router-data: {}", "  event-router-data: {}\n  secrets2: {}", "volumes"),
    ("external-volume", "  valkey-data: {}", "  valkey-data: {external: true}", "volumes"),
    ("fixed-volume-name", "  qdrant-data: {}", "  qdrant-data: {name: bulletproofsoftware_qdrant-data}",
     "volumes"),
    # loop 2, A: a secret flag and its literal value in separate argv items
    ("qdrant-command-split-api-key", '    group_add: ["7002"]\n',
     '    group_add: ["7002"]\n    command: ["--api-key", "hunter2hunter2"]\n', "literal"),
    ("qdrant-command-split-service-token", '    group_add: ["7002"]\n',
     '    group_add: ["7002"]\n    command: ["--service-token", "hunter2hunter2"]\n', "literal"),
    ("qdrant-command-api-key-equals", '    group_add: ["7002"]\n',
     '    group_add: ["7002"]\n    command: ["--api-key=hunter2hunter2"]\n', "literal"),
    ("valkey-command-split-requirepass", '    user: "999:1000"\n',
     '    user: "999:1000"\n    command: ["--requirepass", "hunter2hunter2"]\n', "literal"),
    ("valkey-command-split-masterauth", '    user: "999:1000"\n',
     '    user: "999:1000"\n    command: ["valkey-server", "--masterauth", "hunter2hunter2"]\n',
     "literal"),
    ("valkey-command-split-auth-token", '    user: "999:1000"\n',
     '    user: "999:1000"\n    command: ["--auth-token", "hunter2hunter2"]\n', "literal"),
    # loop 2, B: a health check that cannot fail
    ("valkey-health-or-true", "ping | grep -qx PONG", "ping | grep -qx PONG || true", "health"),
    ("valkey-health-semicolon-true", "ping | grep -qx PONG", "ping | grep -qx PONG; true", "health"),
    ("valkey-health-set-plus-e", 'REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli',
     'set +e; REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli', "health"),
    ("postgres-health-or-exit-0", "grep -qx 1\n", "grep -qx 1 || exit 0\n", "health"),
    ("postgres-health-or-echo", "grep -qx 1\n", "grep -qx 1 || echo unhealthy\n", "health"),
    ("qdrant-health-or-colon", "| grep -q \" 200 \"'", "| grep -q \" 200 \" || :'", "health"),
    ("front-health-cmd-true", "      # container's own job. /healthz stays the whole stack's answer.\n"
                              '      test: ["CMD", "/opt/bp/bin/healthcheck"]',
     '      test: ["CMD", "true"]', "health"),
    # Plan Revision 8: the check lives in the x-python-service anchor; a service's own block
    # can still replace it, so a mutant is anchored on the block (step B, call 10 d) and one
    # on the anchor.
    ("event-router-health-exit-0", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-event-router\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-event-router\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("event-router-health-disabled", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-event-router\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-event-router\n"
     "    healthcheck: {disable: true}\n", "health"),
    ("a2a-gateway-health-exit-0", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-a2a-gateway\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-a2a-gateway\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("runtime-security-health-exit-0",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-runtime-security\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-runtime-security\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("runtime-security-health-disabled",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-runtime-security\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-runtime-security\n"
     "    healthcheck: {disable: true}\n", "health"),
    ("runtime-security-data-driver-bind", "  runtime-security-data: {}",
     "  runtime-security-data: {driver: local, driver_opts: {type: none, o: bind, device: /etc}}",
     "volumes"),
    ("metrics-engine-health-exit-0",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-metrics-engine\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-metrics-engine\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("compliance-health-exit-0", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-compliance\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-compliance\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("compliance-data-driver-bind", "  compliance-data: {}",
     "  compliance-data: {driver: local, driver_opts: {type: none, o: bind, device: /etc}}",
     "volumes"),
    ("docs-portal-health-exit-0", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-docs-portal\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-docs-portal\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    # Task 2.2: one mutant on each of memory's blocks, one on the Node anchor.
    ("memory-health-exit-0", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-memory\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-memory\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("memory-setup-has-a-health-check",
     "    # A one-shot has no health check: it exits, and memory waits for it to complete.\n"
     "    healthcheck: {disable: true}\n",
     '    healthcheck: {test: ["CMD", "/opt/bp/bin/healthcheck"]}\n', "health"),
    ("memory-dashboard-health-exit-0",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-memory-dashboard\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-memory-dashboard\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("node-service-anchor-health-exit-0",
     "    # Asks the gateway's one verdict (child, BP_SERVICE's data/check, relay probe) as well.\n"
     '    test: ["CMD", "/opt/bp/bin/healthcheck"]', '    test: ["CMD-SHELL", "exit 0"]', "health"),
    ("bphome-health-exit-0", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-bphome\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-bphome\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    ("python-service-anchor-health-exit-0",
     "    # Asks the gateway's one verdict (child, BP_SERVICE's data/check, relay probe).\n"
     '    test: ["CMD", "/opt/bp/bin/healthcheck"]', '    test: ["CMD-SHELL", "exit 0"]', "health"),
    # Task 1.8: the exporter's health check and its read-only /work
    ("project-state-health-cmd-true", PROJECT_STATE_HEALTH, '      test: ["CMD", "true"]', "health"),
    ("work-volume-host-bind", "  work: {}",
     "  work: {driver: local, driver_opts: {type: none, o: bind, device: /home}}", "volumes"),
    # Task 1.7: the probe-only credentials the stores accept
    ("valkey-acl-password-literal", "user health on >%s resetkeys",
     "user health on >hunter2hunter2 resetkeys", "literal"),
    ("postgres-bp-health-literal", "PASSWORD '%s'", "PASSWORD 'hunter2hunter2'", "literal"),
    ("postgres-initdb-step-off-tmpfs", "> /docker-entrypoint-initdb.d/10-bp-health.sql",
     "> /var/lib/postgresql/data/10-bp-health.sql", "read"),
    ("postgres-bp-health-on-exec-line", "exec docker-entrypoint.sh postgres",
     'exec docker-entrypoint.sh postgres -c "$$(cat /secrets/postgres/bp-health)"', "exec"),
    ("postgres-bp-health-in-server-env", "exec docker-entrypoint.sh postgres",
     'BP_HEALTH="$$(cat /secrets/postgres/bp-health)" docker-entrypoint.sh postgres', "read"),
    # Plan Revision 8, step A: the home app (bphome's container since Milestone 3, slice S1)
    # reads the first-start markers, read-only, and only them.
    ("bphome-state-read-write", "target: /state/firststart, read_only: true, volume",
     "target: /state/firststart, volume", "state"),
    ("bphome-state-whole-volume", "target: /state/firststart, read_only: true, volume: {subpath: "
                                  "firststart}}", "target: /state/firststart, read_only: true}",
     "state"),
    ("bphome-state-root", "target: /state/firststart, read_only: true, volume: {subpath: "
                          "firststart}}", "target: /state, read_only: true}", "state"),
    # Task 2.4: no bridge setting reaches event-router, nor any container (open call 11 (a)).
    ("event-router-metrics-bridge-url", 'BP_GATEWAY_ALLOW: "front,bphome,a2a-gateway,metrics-engine,agent-economics"}',
     'BP_GATEWAY_ALLOW: "front,bphome,a2a-gateway,metrics-engine", '
     "METRICS_ENGINE_BASE_URL: http://metrics-engine:8180}", "bridge"),
    ("event-router-runtime-security-url-from-shell",
     'BP_GATEWAY_ALLOW: "front,bphome,a2a-gateway,metrics-engine,agent-economics"}',
     'BP_GATEWAY_ALLOW: "front,bphome,a2a-gateway,metrics-engine", '
     'RUNTIME_SECURITY_URL: "${RUNTIME_SECURITY_URL:-}"}', "bridge"),
    # The mutated file is written to a scratch directory, so the env file is named absolutely.
    ("event-router-env-file", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-event-router\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-event-router\n"
     f"    env_file: [{json.dumps(str(REPO_ROOT / DEV_ENV))}]\n", "bridge"),
    ("metrics-engine-economics-url",
     'BP_GATEWAY_FORWARD: "8180:8086", BP_GATEWAY_ALLOW: "front,bphome"}',
     'BP_GATEWAY_FORWARD: "8180:8086", BP_GATEWAY_ALLOW: "front,bphome", '
     "ECONOMICS_EVENTS_URL: http://127.0.0.1:8097/economics/events}", "bridge"),
    # Task 3.1: the admin record's volume has one writer, the home app, and one read-only
    # reader, init's volume check.
    ("bphome-data-init-read-write", "target: /mnt/volumes/bphome-data, read_only: true}",
     "target: /mnt/volumes/bphome-data}", "bphome-data"),
    ("bphome-data-read-only", "source: bphome-data, target: /data/bphome}",
     "source: bphome-data, target: /data/bphome, read_only: true}", "bphome-data"),
    ("bphome-data-on-front", "    networks: [edge, internal, agent]\n    # Caddy opens the port",
     "    networks: [edge, internal, agent]\n    volumes:\n      - {type: volume, source: "
     "bphome-data, target: /data/bphome, read_only: true}\n    # Caddy opens the port",
     "bphome-data"),
    # The Ollama relay holds no secret: a secrets mount on it is refused.
    ("ollama-relay-mounts-secrets",
     "      - {type: volume, source: settings, target: /settings, read_only: true}\n",
     "      - {type: volume, source: settings, target: /settings, read_only: true}\n"
     "      - {type: volume, source: secrets, target: /secrets/ollama-relay, read_only: true, "
     "volume: {subpath: ollama-relay}}\n", "ollama-relay"),
    # W12: the relay may read the setup page's address, never write it.
    ("ollama-relay-writes-settings",
     "      - {type: volume, source: settings, target: /settings, read_only: true}\n",
     "      - {type: volume, source: settings, target: /settings}\n", "ollama-relay"),
    ("bphome-data-undeclared-extra", "  bphome-data: {}", "  bphome-data: {}\n  bphome-data2: {}",
     "volumes"),
    # Task 8.2: a tool is an exception to the one-writer rule only behind the tools profile
    # and only as a one-shot; and no service outside the named rows writes the backups
    # volume. (The archive tool is the one with no dependency on another tool, so it is the
    # one that can leave the profile and still be a valid compose file.)
    ("archive-tool-outside-the-profile",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-archive\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-archive\n"
     "    profiles: []\n", "writers"),
    ("archive-tool-restarts",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-archive\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-archive\n"
     "    profiles: []\n    restart: unless-stopped\n", "writers"),
    # Task 8.1: the same for the profile upgrade; pre-upgrade-begin needs no other one-shot,
    # so without its profile it is still a valid compose file.
    ("pre-upgrade-begin-outside-the-profile",
     "    profiles: [upgrade]\n"
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-pre-upgrade-begin\n",
     "    profiles: []\n"
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-pre-upgrade-begin\n", "writers"),
    # front (anchored on its Caddy comment: #39's ollama-relay is on edge and internal too).
    # (front's networks gained agent in M4 slice S9.)
    ("backups-written-by-a-service", "    networks: [edge, internal, agent]\n    # Caddy opens the port",
     "    networks: [edge, internal, agent]\n    volumes:\n      - {type: volume, source: backups, "
     "target: /backups}\n    # Caddy opens the port", "writers"),
    # Task 4.10: only front and egress reach outside; egress holds nothing and has no switch.
    ("egress-health-exit-0", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-egress\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-egress\n"
     '    healthcheck: {test: ["CMD-SHELL", "exit 0"]}\n', "health"),
    # G6: a2a-gateway's block names its networks (internal and web) since the page-read route.
    ("a2a-gateway-joins-edge", "    networks: [internal, web]\n",
     "    networks: [internal, web, edge]\n", "outside"),
    ("markdown-for-agents-joins-edge", "    networks: [web, web-health]\n",
     "    networks: [web, web-health, edge]\n", "outside"),
    ("markdown-for-agents-envelope-off", '      INJECTION_ENVELOPE: "on"\n',
     '      INJECTION_ENVELOPE: "off"\n', "web"),
    ("markdown-for-agents-trusts-a-host", '      INJECTION_TRUSTED_HOSTS: ""\n',
     '      INJECTION_TRUSTED_HOSTS: "pages.example.com"\n', "web"),
    ("markdown-for-agents-documents-on", '      DOC_CONVERSION: "off"\n',
     '      DOC_CONVERSION: "on"\n', "web"),
    ("markdown-for-agents-other-image",
     "    image: ghcr.io/bulletproofsoftwareai/bulletproof-markdown-for-agents:1.2.1@sha256:",
     "    image: ghcr.io/bulletproofsoftwareai/bulletproof-markdown-for-agents:1.2.2@sha256:",
     "web"),
    ("markdown-for-agents-health-skips-envelope", '          and h.get("envelope") == "on" and ',
     '          and ', "web"),
    ("markdown-for-agents-gains-a-volume", "    networks: [web, web-health]\n",
     "    networks: [web, web-health]\n    volumes: [{type: volume, source: settings, "
     "target: /settings, read_only: true}]\n", "web"),
    ("markdown-for-agents-joins-internal", "    networks: [web, web-health]\n",
     "    networks: [web, web-health, internal]\n", "web"),
    # G6: the home app reads the converter's health on web-health, never on web, where it
    # would be beside a2a-gateway past its relay.
    ("bphome-joins-web", "    networks: [edge, internal, work, agent, xdr, web-health]\n",
     "    networks: [edge, internal, work, agent, xdr, web-health, web]\n", "web"),
    ("a2a-gateway-joins-web-health", "    networks: [internal, web]\n",
     "    networks: [internal, web, web-health]\n", "web"),
    ("web-health-not-internal", "  web-health:\n    internal: true\n", "  web-health: {}\n",
     "outside"),

    ("project-state-joins-agent", "    networks: [work]\n", "    networks: [work, agent]\n",
     "outside"),
    ("project-state-joins-install", "    networks: [work]\n", "    networks: [work, install]\n",
     "outside"),
    ("egress-joins-internal", "    networks: [edge, install, agent]\n",
     "    networks: [edge, install, agent, internal]\n", "outside"),
    ("agent-not-internal", "  agent:\n    internal: true\n", "  agent: {}\n", "outside"),
    ("install-not-internal", "  install:\n    internal: true\n", "  install: {}\n", "outside"),
    ("internal-not-internal", "  internal:\n    internal: true\n", "  internal: {}\n", "outside"),
    ("second-open-network", "  edge: {}\n", "  edge: {}\n  wide: {}\n", "outside"),
    ("egress-secret-mount", "    environment: {BP_SERVICE: egress,",
     "    volumes:\n      - {type: volume, source: secrets, target: /secrets/egress, read_only: "
     "true, volume: {subpath: firststart}}\n    environment: {BP_SERVICE: egress,", "egress"),
    ("egress-list-mounted-over", "    environment: {BP_SERVICE: egress,",
     "    tmpfs: [/tmp, /opt/bp/etc/egress]\n    environment: {BP_SERVICE: egress,", "egress"),
    ("egress-extra-variable", "BP_GATEWAY_FORWARD: \"8180:3128\"",
     "BP_GATEWAY_FORWARD: \"8180:3128\", BP_EGRESS_ENFORCE: \"0\"", "egress"),
    ("egress-extra-hosts", "    environment: {BP_SERVICE: egress,",
     "    extra_hosts: [\"api.anthropic.com:10.0.0.1\"]\n    environment: {BP_SERVICE: egress,",
     "egress"),
    ("egress-command", "    environment: {BP_SERVICE: egress,",
     "    command: [\"--no-enforce\"]\n    environment: {BP_SERVICE: egress,", "egress"),
    # Task 4.1 (M4 slice S3): the installer takes nothing from compose that could move it, and
    # reaches egress only.
    ("claude-install-joins-internal", "    networks: [install]\n", "    networks: [install, internal]\n",
     "install"),
    ("claude-install-joins-edge", "    networks: [install]\n", "    networks: [install, edge]\n",
     "outside"),
    ("claude-install-proxy-variable", "    user: \"7401:7401\"\n",
     "    user: \"7401:7401\"\n    environment: {HTTPS_PROXY: \"http://10.0.0.1:3128\"}\n",
     "install"),
    ("claude-install-extra-hosts", "    user: \"7401:7401\"\n",
     "    user: \"7401:7401\"\n    extra_hosts: [\"egress:10.0.0.1\"]\n", "install"),
    ("claude-install-command", "    user: \"7401:7401\"\n",
     "    user: \"7401:7401\"\n    command: [\"--url\", \"https://example.org/claude\"]\n", "install"),
    ("claude-install-other-entrypoint", "    entrypoint: [\"/opt/bp/libexec/bp-claude-install\"]\n",
     "    entrypoint: [\"/bin/sh\", \"-c\", \"wget -O- https://claude.ai/install.sh | sh\"]\n",
     "install"),
    ("claude-install-secret-mount", "      - {type: volume, source: claude-code, target: /opt/claude-code}\n",
     "      - {type: volume, source: claude-code, target: /opt/claude-code}\n"
     "      - {type: volume, source: secrets, target: /secrets/firststart, read_only: true, "
     "volume: {subpath: firststart}}\n", "install"),
    ("claude-install-root", "    user: \"7401:7401\"\n", "    user: \"7400:7400\"\n", "install"),
    ("claude-install-restarts", "    restart: \"no\"\n    user: \"7401:7401\"\n",
     "    restart: unless-stopped\n    user: \"7401:7401\"\n", "install"),
    ("claude-code-host-bind", "  claude-code: {}",
     "  claude-code: {driver: local, driver_opts: {type: none, o: bind, device: /usr/local/bin}}",
     "volumes"),
    # M4 slice S8: the exporter's container gets the gateway's three variables and nothing
    # else, joins work only, mounts /work and its own secrets directory read-only, and runs
    # the image's entrypoint (the gateway) as 7300.
    # The merge of #38's candidate: memory and memory-dashboard end with the same allow list, so
    # each anchor below carries project-state's relay as well, to name project-state alone.
    ("project-state-extra-variable", 'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome"}',
     'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome", BP_STATE_ROOT: /secrets}',
     "project-state"),
    ("project-state-token-file-variable", 'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome"}',
     'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome", BP_STATE_TOKEN: /work/token}',
     "project-state"),
    ("project-state-old-allow-list", "    environment: {BP_SERVICE: project-state,",
     "    environment: {" + ALLOW_VARIABLE + ": front, BP_SERVICE: project-state,",
     "project-state"),
    ("project-state-allows-front", 'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome"}',
     'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome,front"}', "project-state"),
    ("project-state-allow-list-dropped", 'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome"}',
     'BP_GATEWAY_FORWARD: "8180:8300"}', "project-state"),
    ("project-state-relay-moved", 'BP_GATEWAY_FORWARD: "8180:8300"',
     'BP_GATEWAY_FORWARD: "8300:8301"', "project-state"),
    ("project-state-gateway-health-variable",
     'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome"}',
     'BP_GATEWAY_FORWARD: "8180:8300", BP_GATEWAY_ALLOW: "bphome", BP_GATEWAY_HEALTH: "8300"}',
     "project-state"),
    ("project-state-another-service", "    environment: {BP_SERVICE: project-state,",
     "    environment: {BP_SERVICE: workspace,", "project-state"),
    ("project-state-joins-internal", "    networks: [work]\n", "    networks: [work, internal]\n",
     "project-state"),
    ("project-state-joins-edge", "    networks: [work]\n", "    networks: [work, edge]\n",
     "project-state"),
    ("project-state-joins-edge-outside", "    networks: [work]\n", "    networks: [work, edge]\n",
     "outside"),
    ("project-state-network-alias", "    networks: [work]\n",
     "    networks: {work: {aliases: [bphome]}}\n", "project-state"),
    ("project-state-publishes-the-relay", "    networks: [work]\n",
     "    networks: [work]\n    ports: [\"127.0.0.1:8180:8180\"]\n", "project-state"),
    # docs-portal mounts /work read-only too (Task 2.10): the anchor names project-state's
    # next mount as well.
    ("project-state-work-read-write",
     "source: work, target: /work, read_only: true}\n      - {type: volume, source: secrets, "
     "target: /secrets/project-state",
     "source: work, target: /work}\n      - {type: volume, source: secrets, "
     "target: /secrets/project-state", "project-state"),
    ("project-state-secrets-read-write",
     "target: /secrets/project-state, read_only: true, volume: {subpath: project-state}}",
     "target: /secrets/project-state, volume: {subpath: project-state}}", "project-state"),
    ("project-state-whole-secrets-volume",
     "target: /secrets/project-state, read_only: true, volume: {subpath: project-state}}",
     "target: /secrets/project-state, read_only: true}", "project-state"),
    ("project-state-second-secret-mount",
     "target: /secrets/project-state, read_only: true, volume: {subpath: project-state}}\n",
     "target: /secrets/project-state, read_only: true, volume: {subpath: project-state}}\n"
     "      - {type: volume, source: secrets, target: /secrets/bphome, read_only: true, "
     "volume: {subpath: bphome}}\n", "project-state"),
    ("project-state-mounts-the-binary",
     "source: work, target: /work, read_only: true}\n      - {type: volume, source: secrets, "
     "target: /secrets/project-state",
     "source: work, target: /work, read_only: true}\n"
     "      - {type: volume, source: claude-code, target: /opt/claude-code, read_only: true}\n"
     "      - {type: volume, source: secrets, target: /secrets/project-state",
     "project-state"),
    ("project-state-as-bp", '    user: "7300:7300"\n', '    user: "7400:7400"\n', "project-state"),
    ("project-state-second-group", '    group_add: ["7006"]\n', '    group_add: ["7006", "7005"]\n',
     "project-state"),
    ("project-state-runs-the-exporter-bare", '    user: "7300:7300"\n',
     '    user: "7300:7300"\n    entrypoint: ["/opt/bp/libexec/bp-project-state"]\n',
     "project-state"),
    ("project-state-command", '    user: "7300:7300"\n',
     '    user: "7300:7300"\n    command: ["--listen", "0.0.0.0"]\n', "project-state"),
    ("project-state-extra-hosts", '    user: "7300:7300"\n',
     '    user: "7300:7300"\n    extra_hosts: ["bphome:10.0.0.1"]\n', "project-state"),
    ("project-state-no-docker-init", '    group_add: ["7006"]\n    init: true\n',
     '    group_add: ["7006"]\n', "project-state"),
    ("project-state-exec-tmpfs", '    group_add: ["7006"]\n    init: true\n    tmpfs:\n      - /tmp\n',
     '    group_add: ["7006"]\n    init: true\n    tmpfs:\n      - /tmp:exec\n', "project-state"),
    ("project-state-health-other-check", PROJECT_STATE_HEALTH,
     '      test: ["CMD", "/opt/bp/services/project-state/data/check"]', "project-state"),
    ("project-state-health-disabled", PROJECT_STATE_HEALTH,
     "      disable: true", "project-state"),
    ("project-state-waits-for-bphome", "    networks: [work]\n    depends_on: {<<: *after-init}\n",
     "    networks: [work]\n    depends_on: {<<: *after-init, bphome: {condition: "
     "service_healthy}}\n", "project-state"),
    # M4 slice S9: the terminal takes the gateway's three variables and nothing else, joins
    # agent only, holds no credential, reads Claude Code without writing it, and runs the
    # gateway as bp; its two volumes are its own; agent holds exactly its four members.
    ("workspace-extra-variable", 'BP_GATEWAY_FORWARD: "8180:7681"',
     'BP_GATEWAY_FORWARD: "8180:7681", ANTHROPIC_BASE_URL: "http://10.0.0.1:8080"', "workspace"),
    ("workspace-api-key-file-variable", 'BP_GATEWAY_FORWARD: "8180:7681"',
     'BP_GATEWAY_FORWARD: "8180:7681", ANTHROPIC_API_KEY_FILE: /data/claude/key', "workspace"),
    ("workspace-shell-variable", 'BP_GATEWAY_FORWARD: "8180:7681"',
     'BP_GATEWAY_FORWARD: "8180:7681", SHELL: /work/sh', "workspace"),
    ("workspace-proxy-variable", 'BP_GATEWAY_FORWARD: "8180:7681"',
     'BP_GATEWAY_FORWARD: "8180:7681", HTTPS_PROXY: "http://10.0.0.1:3128"', "workspace"),
    ("workspace-relay-moved", 'BP_GATEWAY_FORWARD: "8180:7681"', 'BP_GATEWAY_FORWARD: "8180:8099"',
     "workspace"),
    ("workspace-allows-another-peer", '"8180:7681", BP_GATEWAY_ALLOW: "front,bphome"}',
     '"8180:7681", BP_GATEWAY_ALLOW: "front,bphome,egress"}', "workspace"),
    ("workspace-another-service", "environment: {BP_SERVICE: workspace,",
     "environment: {BP_SERVICE: project-state,", "workspace"),
    # S10: the terminal has its own secrets directory now, so this mutant mounts another's.
    ("workspace-secret-mount", "      - {type: volume, source: work, target: /work}\n",
     "      - {type: volume, source: work, target: /work}\n"
     "      - {type: volume, source: secrets, target: /secrets/bphome, read_only: true, "
     "volume: {subpath: bphome}}\n", "workspace"),
    ("workspace-writes-claude-code", "source: claude-code, target: /opt/claude-code, read_only: true}",
     "source: claude-code, target: /opt/claude-code}", "workspace"),
    ("workspace-mounts-the-state", "      - {type: volume, source: work, target: /work}\n",
     "      - {type: volume, source: work, target: /work}\n"
     "      - {type: volume, source: state, target: /state/firststart, read_only: true, "
     "volume: {subpath: firststart}}\n", "workspace"),
    ("workspace-secret-group", '    group_add: ["7401", "7108", "7014"]\n',
     '    group_add: ["7401", "7108", "7014", "7005"]\n', "workspace"),
    ("workspace-no-claude-group", '    group_add: ["7401", "7108", "7014"]\n',
     '    group_add: ["7108", "7014"]\n', "workspace"),
    ("workspace-as-the-installer", '    user: "7400:7400"\n', '    user: "7401:7401"\n',
     "workspace"),
    ("workspace-joins-internal", "    networks: [agent]\n", "    networks: [agent, internal]\n",
     "workspace"),
    ("workspace-joins-work", "    networks: [agent]\n", "    networks: [agent, work]\n",
     "workspace"),
    ("workspace-joins-edge", "    networks: [agent]\n", "    networks: [agent, edge]\n",
     "outside"),
    ("workspace-network-alias", "    networks: [agent]\n",
     "    networks: {agent: {aliases: [egress]}}\n", "workspace"),
    ("workspace-publishes-the-relay", "    networks: [agent]\n",
     "    networks: [agent]\n    ports: [\"127.0.0.1:7681:8180\"]\n", "workspace"),
    ("workspace-extra-hosts", '    user: "7400:7400"\n',
     '    user: "7400:7400"\n    extra_hosts: ["egress:10.0.0.1"]\n', "workspace"),
    ("workspace-dns", '    user: "7400:7400"\n', '    user: "7400:7400"\n    dns: ["10.0.0.1"]\n',
     "workspace"),
    ("workspace-runs-ttyd-bare", '    user: "7400:7400"\n',
     '    user: "7400:7400"\n    entrypoint: ["/opt/bp/libexec/ttyd", "-a", "bash"]\n',
     "workspace"),
    ("workspace-command", '    user: "7400:7400"\n',
     '    user: "7400:7400"\n    command: ["--interface", "0.0.0.0"]\n', "workspace"),
    ("workspace-no-docker-init", '    group_add: ["7401", "7108", "7014"]\n    init: true\n',
     '    group_add: ["7401", "7108", "7014"]\n', "workspace"),
    ("workspace-exec-tmpfs",
     '    group_add: ["7401", "7108", "7014"]\n    init: true\n    tmpfs:\n      - /tmp\n',
     '    group_add: ["7401", "7108", "7014"]\n    init: true\n    tmpfs:\n      - /tmp:exec\n',
     "workspace"),
    ("workspace-does-not-wait-for-claude-code",
     "      claude-install:\n        condition: service_completed_successfully\n", "", "workspace"),
    ("workspace-health-other-check", WORKSPACE_HEALTH,
     '      test: ["CMD", "/opt/bp/services/workspace/data/check"]', "workspace"),
    ("workspace-health-disabled", WORKSPACE_HEALTH, "      disable: true", "health"),
    ("workspace-health-cmd-true", WORKSPACE_HEALTH, '      test: ["CMD", "true"]', "health"),
    ("claude-config-on-bphome", "      - {type: volume, source: bphome-data, target: /data/bphome}\n",
     "      - {type: volume, source: bphome-data, target: /data/bphome}\n"
     "      - {type: volume, source: claude-config, target: /data/claude, read_only: true}\n",
     "terminal-volumes"),
    ("workspace-home-init-read-write", "target: /mnt/volumes/workspace-home, read_only: true}",
     "target: /mnt/volumes/workspace-home}", "terminal-volumes"),
    ("claude-config-read-only", "source: claude-config, target: /data/claude}",
     "source: claude-config, target: /data/claude, read_only: true}", "terminal-volumes"),
    ("claude-config-host-bind", "  claude-config: {}",
     "  claude-config: {driver: local, driver_opts: {type: none, o: bind, device: /root}}",
     "volumes"),
    # Task 4.5 (slice S10): the terminal's secrets directory, groups and approval mounts.
    ("workspace-secret-dir-of-another", "target: /secrets/workspace, read_only: true, "
     "volume: {subpath: workspace}}", "target: /secrets/workspace, read_only: true, "
     "volume: {subpath: bphome}}", "workspace"),
    ("workspace-secret-dir-read-write", "target: /secrets/workspace, read_only: true, "
     "volume: {subpath: workspace}}", "target: /secrets/workspace, volume: {subpath: workspace}}",
     "workspace"),
    ("workspace-whole-secrets-volume", "target: /secrets/workspace, read_only: true, "
     "volume: {subpath: workspace}}", "target: /secrets, read_only: true}", "workspace"),
    ("workspace-no-secret-dir", "      - {type: volume, source: secrets, target: /secrets/workspace, "
     "read_only: true, volume: {subpath: workspace}}\n", "", "workspace"),
    ("workspace-no-secret-group", '    group_add: ["7401", "7108", "7014"]\n',
     '    group_add: ["7401", "7108"]\n', "workspace"),
    ("workspace-exporter-group", '    group_add: ["7401", "7108", "7014"]\n',
     '    group_add: ["7401", "7108", "7014", "7006"]\n', "workspace"),
    ("workspace-token-variable", 'BP_GATEWAY_FORWARD: "8180:7681"',
     'BP_GATEWAY_FORWARD: "8180:7681", BP_MEMORY_TOKEN_FILE: /secrets/workspace/memory-token',
     "workspace"),
    ("workspace-writes-decisions",
     "source: approval-decisions, target: /data/approvals/decisions, read_only: true}",
     "source: approval-decisions, target: /data/approvals/decisions}", "approvals"),
    ("workspace-writes-decisions-workspace-rule",
     "source: approval-decisions, target: /data/approvals/decisions, read_only: true}",
     "source: approval-decisions, target: /data/approvals/decisions}", "workspace"),
    ("workspace-decisions-elsewhere",
     "source: approval-decisions, target: /data/approvals/decisions, read_only: true}",
     "source: approval-decisions, target: /data/approvals/decided, read_only: true}", "approvals"),
    ("workspace-no-decisions", "      - {type: volume, source: approval-decisions, "
     "target: /data/approvals/decisions, read_only: true}\n", "", "approvals"),
    ("workspace-requests-read-only", "source: approval-requests, target: /data/approvals/requests}",
     "source: approval-requests, target: /data/approvals/requests, read_only: true}",
     "approvals"),
    ("workspace-requests-in-decisions",
     "source: approval-requests, target: /data/approvals/requests}",
     "source: approval-requests, target: /data/approvals/decisions/requests}", "approvals"),
    ("workspace-no-decisions-group", '    group_add: ["7401", "7108", "7014"]\n',
     '    group_add: ["7401", "7014"]\n', "approvals"),
    ("bphome-writes-requests",
     "source: approval-requests, target: /data/approvals/requests, read_only: true}",
     "source: approval-requests, target: /data/approvals/requests}", "approvals"),
    ("bphome-no-requests", "      - {type: volume, source: approval-requests, "
     "target: /data/approvals/requests, read_only: true}\n", "", "approvals"),
    ("bphome-no-requests-group", '    group_add: ["7005", "7400", "7018", "7019"]\n',
     '    group_add: ["7005", "7018", "7019"]\n',
     "approvals"),
    ("bphome-reads-decisions-only",
     "source: approval-decisions, target: /data/approvals/decisions}",
     "source: approval-decisions, target: /data/approvals/decisions, read_only: true}",
     "approvals"),
    ("init-writes-requests", "target: /mnt/volumes/approval-requests, read_only: true}",
     "target: /mnt/volumes/approval-requests}", "approvals"),
    # docs-portal mounts /work read-only too (Task 2.10): this anchor and the one of
    # other-volume-under-approvals name project-state's next mount as well.
    ("requests-on-project-state",
     "      - {type: volume, source: work, target: /work, read_only: true}\n"
     "      - {type: volume, source: secrets, target: /secrets/project-state",
     "      - {type: volume, source: work, target: /work, read_only: true}\n"
     "      - {type: volume, source: approval-requests, target: /data/approvals/requests, "
     "read_only: true}\n"
     "      - {type: volume, source: secrets, target: /secrets/project-state", "approvals"),
    ("project-state-holds-bp-group", '    group_add: ["7006"]\n',
     '    group_add: ["7006", "7400"]\n', "approvals"),
    # The two branches no mutant above kills alone (review 45-s10-c1, finding 3): another
    # volume under /data/approvals, and the home app's group 7108 on a third container.
    ("other-volume-under-approvals",
     "      - {type: volume, source: work, target: /work, read_only: true}\n"
     "      - {type: volume, source: secrets, target: /secrets/project-state",
     "      - {type: volume, source: work, target: /work, read_only: true}\n"
     "      - {type: volume, source: work, target: /data/approvals/x, read_only: true}\n"
     "      - {type: volume, source: secrets, target: /secrets/project-state", "approvals"),
    ("project-state-holds-decisions-group", '    group_add: ["7006"]\n',
     '    group_add: ["7006", "7108"]\n', "approvals"),
    ("requests-host-bind", "  approval-requests: {}",
     "  approval-requests: {driver: local, driver_opts: {type: none, o: bind, device: /root}}",
     "volumes"),
    ("front-leaves-agent", "    networks: [edge, internal, agent]\n    # Caddy opens the port",
     "    networks: [edge, internal]\n    # Caddy opens the port", "outside"),
    ("project-state-on-agent-beside-the-terminal", "    networks: [work]\n",
     "    networks: [work, agent]\n", "project-state"),
    # Task 4.3 (spec M4, N15 a): the judge's route is the relay, for workspace, and opens
    # nothing else: the relay lets in no other agent member, keeps its three networks, and
    # egress never lets the relay in.
    ("relay-allows-egress", 'BP_GATEWAY_ALLOW: "bphome,memory,memory-dashboard,memory-mcp,workspace"',
     'BP_GATEWAY_ALLOW: "bphome,memory,memory-dashboard,memory-mcp,workspace,egress"', "judge-route"),
    ("relay-allows-front", 'BP_GATEWAY_ALLOW: "bphome,memory,memory-dashboard,memory-mcp,workspace"',
     'BP_GATEWAY_ALLOW: "front,bphome,memory,memory-dashboard,memory-mcp,workspace"', "judge-route"),
    ("relay-drops-workspace", 'BP_GATEWAY_ALLOW: "bphome,memory,memory-dashboard,memory-mcp,workspace"',
     'BP_GATEWAY_ALLOW: "bphome,memory,memory-dashboard"', "judge-route"),
    ("relay-leaves-agent", "    networks: [edge, internal, agent]\n    extra_hosts",
     "    networks: [edge, internal]\n    extra_hosts", "judge-route"),
    ("relay-joins-install", "    networks: [edge, internal, agent]\n    extra_hosts",
     "    networks: [edge, internal, agent, install]\n    extra_hosts", "judge-route"),
    ("relay-alias-on-agent", "    networks: [edge, internal, agent]\n    extra_hosts",
     "    networks: {edge: {}, internal: {}, agent: {aliases: [egress]}}\n    extra_hosts",
     "judge-route"),
    ("workspace-joins-internal-for-the-judge", "    networks: [agent]\n",
     "    networks: [agent, internal]\n", "judge-route"),
    ("egress-allows-the-relay", 'BP_GATEWAY_ALLOW: "bphome,workspace,claude-install"',
     'BP_GATEWAY_ALLOW: "bphome,workspace,claude-install,ollama-relay"', "judge-route"),
    ("egress-allows-the-relay-egress-rule", 'BP_GATEWAY_ALLOW: "bphome,workspace,claude-install"',
     'BP_GATEWAY_ALLOW: "bphome,workspace,claude-install,ollama-relay"', "egress"),
    # Process limits (owner ruling 2026-11-20): the two limits exactly, and no third one.
    ("workspace-pids-raised", "    pids_limit: 2048\n", "    pids_limit: 4096\n", "pids"),
    ("workspace-pids-removed", "    pids_limit: 2048\n", "", "pids"),
    ("claude-install-pids-removed", "    pids_limit: 512\n", "", "pids"),
    ("claude-install-pids-unlimited", "    pids_limit: 512\n", "    pids_limit: -1\n", "pids"),
    ("project-state-gains-pids", '    group_add: ["7006"]\n',
     '    group_add: ["7006"]\n    pids_limit: 4096\n', "pids"),
    ("bphome-gains-deploy-pids", '    group_add: ["7005", "7400", "7018", "7019"]\n',
     '    group_add: ["7005", "7400", "7018", "7019"]\n'
     '    deploy: {resources: {limits: {pids: 4096}}}\n', "pids"),
]


def mutant_models(tmp_path: Path, old: str, new: str) -> tuple[dict, dict]:
    """compose.yaml with one mutation, written to a scratch copy (the repo file is untouched)."""
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(old) == 1, f"mutation anchor not unique in compose.yaml: {old!r}"
    mutated = tmp_path / "compose.yaml"
    mutated.write_text(text.replace(old, new))
    return models(str(mutated), project="bp-test-0123456789ab")


@pytest.mark.parametrize("rule", sorted(RULES))
def test_rules_hold_on_compose_yaml(rule):
    assert RULES[rule](*models("compose.yaml", project="bp-test-0123456789ab")) == []


@pytest.mark.parametrize("old, new, rule", [m[1:] for m in MUTANTS], ids=[m[0] for m in MUTANTS])
def test_rule_kills_mutant(tmp_path, old, new, rule):
    assert RULES[rule](*mutant_models(tmp_path, old, new)) != []


# Review round 2 of the Task 8.1 follow-ups, the High finding: restore-store-steps runs as
# 7000, the owner of every archive and of the secrets a restore unpacks into .restore, so of
# the backups volume it mounts the folder of the open restore's id alone.
def test_restore_store_steps_mounts_no_other_part_of_the_backups_volume():
    spec = services(config(str(REPO_ROOT / "compose.yaml"),
                           COMPOSE_PROFILES=TOOLS_PROFILE))[RESTORE_STORE_STEPS]
    assert store_steps_backups_violations(spec) == []
    others = [v for v in spec["volumes"] if v.get("source") != "backups"]
    whole = {"type": "volume", "source": "backups", "target": "/backups", "read_only": True}
    for volumes in (others + [whole], spec["volumes"] + [whole], others,
                    others + [{**STORE_STEPS_BACKUPS, "volume": {"subpath": ".restore"}}],
                    others + [{**STORE_STEPS_BACKUPS, "read_only": False}]):
        assert store_steps_backups_violations({**spec, "volumes": volumes}) != [], volumes
