"""The host-stores profile (memory migration plan, gap 7a): Postgres and Qdrant on this
computer's loopback, opt-in, offline.

compose.yaml's block "the host-stores profile" has the why. What these tests pin, from
`docker compose config --format json` (no daemon calls, no images):
- a default install (no profile named) has no host-stores service and no host-stores network,
  and front's 127.0.0.1:8080 is the only published port;
- with the profile, the relay publishes exactly two ports, both on 127.0.0.1 (5432 and 6333
  inside, 15432 and 16333 on the host unless BP_POSTGRES_HOST_PORT or BP_QDRANT_HOST_PORT
  move them), and no published port of the whole stack has another host address;
- a port variable cannot carry an address (compose stops);
- the relay holds nothing (no secret, group or volume), relays to the two stores alone, joins
  internal and host-stores only, and host-stores holds it alone; the stores stay unpublished
  and on internal only;
- the negative controls: mutants of compose.yaml (a 0.0.0.0 bind, a bind with no address,
  [::], a published store, the relay on edge, a secret on the relay, ...) each fail the guard;
- the relay's own code (compose's argv, run here with the host's python3 on loopback): it
  pipes both ways, passes a half-close on, and closes a connection whose target does not
  answer.
A live listener check needs `docker compose up`, which no unit test runs.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_compose_config import (DEV_ENV, REPO_ROOT, config, outside_access_violations,  # noqa: E402
                                 run_config, services)

PROFILE = "host-stores"
RELAY = "host-stores"
NETWORK = "host-stores"
LOOPBACK = "127.0.0.1"
# (host port variable, its default, the relay's port inside its container, the store's route)
ROUTES = (("BP_POSTGRES_HOST_PORT", "15432", 5432, "5432=postgres:5432"),
          ("BP_QDRANT_HOST_PORT", "16333", 6333, "6333=qdrant:6333"))
RELAY_ARGS = ["0.0.0.0", *(r[3] for r in ROUTES)]
RELAY_UID = "7201"
STORES = ("postgres", "qdrant")
FILES = (("compose.yaml",), ("compose.yaml", "compose.test.yaml"))


def with_profile(*files: str, **env: str) -> dict:
    return config(*files, COMPOSE_PROFILES=PROFILE, **env)


def published_port_violations(cfg: dict) -> list[str]:
    """The stack-wide rule: every published port, of any service, is on 127.0.0.1. An empty
    host address means every address (0.0.0.0 and [::]), as does [::] itself."""
    out = []
    for name, spec in sorted(services(cfg).items()):
        for port in spec.get("ports") or []:
            if port.get("host_ip") != LOOPBACK:
                out.append(f"{name} publishes {port.get('target')} on "
                           f"{port.get('host_ip') or 'every address'!r}")
    return out


def default_violations(cfg: dict) -> list[str]:
    """No profile named: no relay, no host-stores network, front's port the only one."""
    out = published_port_violations(cfg)
    if RELAY in services(cfg):
        out.append("host-stores starts without its profile")
    if NETWORK in (cfg.get("networks") or {}):
        out.append("the host-stores network exists without its profile")
    for name, spec in services(cfg).items():
        if spec.get("ports") and name != "front":
            out.append(f"{name} publishes a port")
    return out


def host_stores_violations(cfg: dict, project: str = "bulletproofsoftware") -> list[str]:
    """The profile named: the relay, its two loopback ports, its networks, and nothing it
    holds."""
    out = published_port_violations(cfg)
    spec = services(cfg).get(RELAY)
    if spec is None:
        return out + ["there is no host-stores service"]
    if spec.get("profiles") != [PROFILE]:
        out.append(f"host-stores has profiles {spec.get('profiles')}, expected [{PROFILE}]")
    ports = [(p.get("host_ip"), p.get("target"), p.get("protocol", "tcp"))
             for p in spec.get("ports") or []]
    if ports != [(LOOPBACK, r[2], "tcp") for r in ROUTES]:
        out.append(f"host-stores publishes {ports}")
    entry = spec.get("entrypoint") or []
    if entry[:3] != ["python3", "-I", "-c"] or entry[4:] != RELAY_ARGS:
        out.append(f"host-stores runs {entry[:3] + entry[4:]}, expected the relay to the stores")
    if set(spec.get("networks") or {}) != {"internal", NETWORK}:
        out.append(f"host-stores joins {sorted(spec.get('networks') or {})}")
    members = {n for n, s in services(cfg).items() if NETWORK in (s.get("networks") or {})}
    if members != {RELAY}:
        out.append(f"the host-stores network holds {sorted(members)}")
    net = (cfg.get("networks") or {}).get(NETWORK) or {}
    if net.get("external") or net.get("driver") not in (None, "bridge"):
        out.append(f"the host-stores network is {net}")
    if spec.get("volumes"):
        out.append(f"host-stores mounts {[v.get('target') for v in spec['volumes']]}")
    for key in ("group_add", "environment", "secrets", "env_file", "extra_hosts", "expose"):
        if spec.get(key):
            out.append(f"host-stores sets {key}")
    if spec.get("image") != services(cfg)["init"]["image"]:
        out.append(f"host-stores runs {spec.get('image')}, not the init image")
    if spec.get("user") != f"{RELAY_UID}:{RELAY_UID}":
        out.append(f"host-stores runs as {spec.get('user')}")
    for other, s in services(cfg).items():
        if other != RELAY and str(s.get("user", "")).split(":")[0] == RELAY_UID:
            out.append(f"{other} shares host-stores' uid")
    if not (spec.get("read_only") is True and spec.get("cap_drop") == ["ALL"]
            and spec.get("security_opt") == ["no-new-privileges:true"]
            and not spec.get("privileged") and not spec.get("cap_add")):
        out.append("host-stores is not hardened")
    if spec.get("container_name") != f"{project}-host-stores":
        out.append(f"host-stores is named {spec.get('container_name')}")
    for store in STORES:
        s = services(cfg)[store]
        if s.get("ports") or s.get("expose"):
            out.append(f"{store} publishes a port")
        if set(s.get("networks") or {}) != {"internal"}:
            out.append(f"{store} joins {sorted(s.get('networks') or {})}")
    return out + outside_access_violations(cfg)


# --- the default install ---------------------------------------------------------------


@pytest.mark.parametrize("files", FILES)
def test_a_default_install_publishes_no_store(files):
    cfg = config(*files)
    assert default_violations(cfg) == []
    for store in STORES:
        assert not services(cfg)[store].get("ports"), store


# --- the profile -----------------------------------------------------------------------


@pytest.mark.parametrize("files", FILES)
def test_the_profile_publishes_the_two_stores_on_loopback_only(files):
    cfg = with_profile(*files)
    assert host_stores_violations(cfg) == []
    ports = services(cfg)[RELAY]["ports"]
    if files == ("compose.yaml",):
        assert [(p["host_ip"], str(p["published"]), p["target"]) for p in ports] == \
            [(LOOPBACK, r[1], r[2]) for r in ROUTES]


def test_the_profile_follows_the_name_prefix():
    cfg = with_profile("compose.yaml", "compose.test.yaml", BP_NAME_PREFIX="bp-test-0123456789ab")
    assert host_stores_violations(cfg, project="bp-test-0123456789ab") == []


def test_host_store_ports_move_but_stay_on_loopback():
    cfg = with_profile("compose.yaml", BP_POSTGRES_HOST_PORT="25432", BP_QDRANT_HOST_PORT="26333")
    ports = services(cfg)[RELAY]["ports"]
    assert [(p["host_ip"], str(p["published"]), p["target"]) for p in ports] == \
        [(LOOPBACK, "25432", 5432), (LOOPBACK, "26333", 6333)]
    assert host_stores_violations(cfg) == []


@pytest.mark.parametrize("var", [r[0] for r in ROUTES])
@pytest.mark.parametrize("value", ["0.0.0.0:80", "80:80", "abc", "127.0.0.1:80", "[::]:80"])
def test_host_store_ports_cannot_change_the_address(var, value):
    proc = run_config("compose.yaml", env={"COMPOSE_PROFILES": PROFILE, var: value})
    assert proc.returncode != 0, proc.stdout


def test_the_compose_file_names_no_other_address_for_the_stores():
    """The address is written in compose.yaml, once per port, and is no variable."""
    text = (REPO_ROOT / "compose.yaml").read_text()
    code = [line.strip() for line in text.splitlines() if not line.lstrip().startswith("#")]
    for var, default, target, _ in ROUTES:
        assert [line for line in code if var in line] == \
            [f'- "127.0.0.1:${{{var}:-{default}}}:{target}"'], var


# --- negative controls: each mutant of compose.yaml fails the guard -----------------------


PG_PORT = '      - "127.0.0.1:${BP_POSTGRES_HOST_PORT:-15432}:5432"\n'
QD_PORT = '      - "127.0.0.1:${BP_QDRANT_HOST_PORT:-16333}:6333"\n'
RELAY_NETS = "    networks: [internal, host-stores]\n"
RELAY_USER = '    user: "7201:7201"\n'
POSTGRES_NETS = ("    networks: [internal]\n    depends_on:\n      <<: *after-pre-init\n"
                 "    healthcheck:\n      <<: *health\n      # An authenticated query")
MUTANTS = [
    ("binds-0.0.0.0", PG_PORT, PG_PORT.replace("127.0.0.1:", "0.0.0.0:"), "profile"),
    ("binds-every-address", QD_PORT, QD_PORT.replace("127.0.0.1:", ""), "profile"),
    ("binds-ipv6-any", QD_PORT, QD_PORT.replace("127.0.0.1:", "[::]:"), "profile"),
    ("binds-from-a-variable", PG_PORT,
     PG_PORT.replace("127.0.0.1:", "${BP_HOST_STORES_ADDRESS:-0.0.0.0}:"), "profile"),
    ("third-port", QD_PORT, QD_PORT + '      - "127.0.0.1:16334:6334"\n', "profile"),
    ("store-published", POSTGRES_NETS,
     '    ports: ["127.0.0.1:15432:5432"]\n' + POSTGRES_NETS, "profile"),
    ("store-on-host-stores", POSTGRES_NETS,
     POSTGRES_NETS.replace("networks: [internal]", "networks: [internal, host-stores]", 1),
     "profile"),
    ("relay-on-edge", RELAY_NETS, "    networks: [internal, host-stores, edge]\n", "profile"),
    ("relay-without-profile", "    profiles: [host-stores]\n", "", "default"),
    ("relay-in-the-tools-profile-too", "    profiles: [host-stores]\n",
     "    profiles: [host-stores, tools]\n", "profile"),
    ("relay-to-valkey", "      - 6333=qdrant:6333\n", "      - 6333=valkey:6379\n", "profile"),
    ("relay-holds-a-secret", RELAY_USER,
     RELAY_USER + "    volumes:\n      - {type: volume, source: secrets, target: /secrets/qdrant, "
                  "read_only: true, volume: {subpath: qdrant}}\n", "profile"),
    ("relay-joins-a-secret-group", RELAY_USER, RELAY_USER + '    group_add: ["7002"]\n', "profile"),
    ("relay-shares-a-uid", RELAY_USER, '    user: "7000:7000"\n', "profile"),
    ("relay-writable-root", "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-host-stores\n",
     "    container_name: ${BP_NAME_PREFIX:-bulletproofsoftware}-host-stores\n    read_only: false\n",
     "profile"),
]


def mutant(tmp_path: Path, old: str, new: str) -> Path:
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(old) == 1, f"mutation anchor not unique in compose.yaml: {old!r}"
    path = tmp_path / "compose.yaml"
    path.write_text(text.replace(old, new))
    return path


def mutant_model(path: Path, profiles: str | None) -> dict:
    env = {"COMPOSE_PROFILES": profiles} if profiles else {}
    proc = run_config(str(path), env=env, env_file=REPO_ROOT / DEV_ENV)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("old, new, mode", [m[1:] for m in MUTANTS], ids=[m[0] for m in MUTANTS])
def test_the_guard_kills_mutant(tmp_path, old, new, mode):
    path = mutant(tmp_path, old, new)
    if mode == "default":
        assert default_violations(mutant_model(path, None)) != []
    else:
        assert host_stores_violations(mutant_model(path, PROFILE)) != []


def test_the_guard_passes_an_unmodified_copy(tmp_path):
    """The mutants' baseline: the same scratch copy with nothing changed passes both guards."""
    path = mutant(tmp_path, RELAY_NETS, RELAY_NETS)
    assert default_violations(mutant_model(path, None)) == []
    assert host_stores_violations(mutant_model(path, PROFILE)) == []


def test_published_port_guard_rejects_every_non_loopback_address():
    """The rule on its own, fed the shapes compose writes for each kind of bind."""
    def model(host_ip):
        port = {"mode": "ingress", "target": 5432, "published": "15432", "protocol": "tcp"}
        if host_ip is not None:
            port["host_ip"] = host_ip
        return {"services": {RELAY: {"ports": [port]}}}
    assert published_port_violations(model(LOOPBACK)) == []
    for host_ip in ("0.0.0.0", "", None, "::", "192.168.1.10", "127.0.0.2"):
        assert published_port_violations(model(host_ip)) != [], host_ip


# --- the relay's own code ---------------------------------------------------------------


def relay_script() -> str:
    return services(with_profile("compose.yaml"))[RELAY]["entrypoint"][3]


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    while True:
        with socket.socket() as s:
            s.bind((LOOPBACK, 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


class Upstream:
    """A loopback stand-in for a store: answers each connection with what it received, after
    the client's half-close, then closes."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind((LOOPBACK, 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                got = b""
                while chunk := conn.recv(65536):
                    got += chunk
                conn.sendall(b"got:" + got)


@pytest.fixture
def relay():
    """The relay script from compose, run by this host's python3 on loopback only, with two
    routes: one to a stand-in store and one to a port nothing listens on."""
    upstream = Upstream()
    good, dead = free_port(), free_port()
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", relay_script(), LOOPBACK,
         f"{good}={LOOPBACK}:{upstream.port}", f"{dead}={LOOPBACK}:{free_port()}"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 10
    while True:
        try:
            socket.create_connection((LOOPBACK, dead), 1).close()
            socket.create_connection((LOOPBACK, good), 1).close()
            break
        except OSError:
            assert proc.poll() is None, proc.communicate()
            assert time.monotonic() < deadline, "the relay did not listen"
            time.sleep(0.05)
    yield good, dead
    proc.terminate()
    proc.wait(timeout=10)
    upstream.sock.close()


def test_the_relay_pipes_both_ways_and_passes_the_half_close_on(relay):
    good, _ = relay
    payload = bytes(range(256)) * 1024  # 256 KiB, more than one read
    with socket.create_connection((LOOPBACK, good), 5) as s:
        s.settimeout(5)
        s.sendall(payload)
        s.shutdown(socket.SHUT_WR)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
    assert got == b"got:" + payload


def test_the_relay_closes_a_connection_whose_store_does_not_answer(relay):
    _, dead = relay
    with socket.create_connection((LOOPBACK, dead), 5) as s:
        s.settimeout(15)
        assert s.recv(1) == b""
