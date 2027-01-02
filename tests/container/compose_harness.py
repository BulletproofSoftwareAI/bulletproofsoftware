"""Compose test harness for the ``bulletproofsoftware`` stack.

Each test stack is its own compose project, ``bp-test-<12 hex>``, started from
the repo root with ``compose.yaml`` plus ``compose.test.yaml`` and the own images
``dev.env`` names (the locally built ``:dev`` images). The pure helpers at the top of this module
have offline unit tests in ``tests/unit/test_compose_harness.py``; ``Stack``
drives the real ``docker compose`` CLI.

Every network of a test stack gets an explicit subnet from ``TEST_SUBNET_RANGE`` through a
generated override, added last (m4net, docs/m4-test-rules.md "Test stacks address their own
networks"): a test stack never draws from Docker's default address pools, which a machine's
other projects may have used up. The shipped compose.yaml keeps Docker's own addressing.
Offline tests: ``tests/unit/test_compose_harness_addressing.py``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from argon2 import PasswordHasher

REPO_ROOT = Path(__file__).resolve().parents[2]
# The home app's own serialiser of the admin record (complete_setup): the record a test
# seeds is written by the code that reads it, so the two cannot drift.
sys.path.insert(0, str(REPO_ROOT / "home"))
from bphome.auth import Auth  # noqa: E402
from bphome.store import ADMIN_FILE, ADMIN_MODE, AdminRecord, Store, parse_admin  # noqa: E402

COMPOSE_FILES: tuple[str, ...] = ("compose.yaml", "compose.test.yaml")
PROJECT_PREFIX = "bp-test-"
PROJECT_RE = re.compile(r"^bp-test-[0-9a-f]{12}$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
FRONT_SERVICE = "front"
# The compose profile of bp backup, bp restore and bp doctor (Task 8.2).
TOOLS_PROFILE = "tools"
# The compose profile of the upgrade command (Task 8.1): the backup before the migrations.
UPGRADE_PROFILE = "upgrade"
FRONT_PORT = 8080
DEV_ENV_FILE = "dev.env"
OWN_IMAGE_VARS = ("BP_INIT_IMAGE", "BP_PYTHON_SERVICES_IMAGE", "BP_NODE_SERVICES_IMAGE",
                  "BP_WORKSPACE_IMAGE", "BP_FRONT_IMAGE")
_ENV_LINE_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=(\S+)$")
# dev.env's one variable that is not an image (plan Task 8.2, decision 10): the version
# every own image is built with, the build argument BP_VERSION.
VERSION_VAR = "BP_VERSION"
_VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
                         r"(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
LOOPBACK_HOSTS = ("127.0.0.1", "::1")
PROJECT_LABEL = "com.docker.compose.project"
# Variables that would silently change which files or project compose uses.
COMPOSE_ENV_OVERRIDES = ("COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES",
                         "COMPOSE_PATH_SEPARATOR")
DOCKER_TIMEOUT_S = 900
# /work's owner and group (images/init's volume-owners): the user a test seeds it as
# (Task 1.8; plan Revision 6, call 20).
WORK_SEED_USER = "7400:7300"
# The volumes a test may seed, with the target and the user (its volume-owners row) it is
# written as: work (Task 1.8), state (Task 2.1, spec call 12: the kill test's steps), and
# bphome-data (Task 3.1: the admin record, complete_setup).
SEED_VOLUMES: dict[str, tuple[str, str]] = {"work": ("/work", WORK_SEED_USER),
                                            "state": ("/state", "7000:7000"),
                                            "bphome-data": ("/data/bphome", "7108:7108")}
# The admin a test stack is set up with (Tasks 3.1 and 3.2) is a real one, made per stack
# by new_admin(): a random password, hashed by the home app's own code (auth.Auth) with
# argon2 at this small cost, passed explicitly, and a TOTP key from the same call. The
# cost is written into the hash, so the running app, whose own cost is the production one,
# verifies it as it stands; hashing at 64 MiB for every test stack would prove nothing more.
TEST_HASH_COST = {"time_cost": 1, "memory_cost": 8, "parallelism": 1, "hash_len": 32,
                  "salt_len": 16}
SESSION_COOKIE = "bp_session"
CSRF_COOKIE = "bp_csrf"
FORM_TYPE = "application/x-www-form-urlencoded"
_CSRF_FIELD = re.compile(r'<input type="hidden" name="csrf" value="([A-Za-z0-9_-]{43})">')
# The setup form against a stand-in Ollama (Task 3.3): the override that adds the stub to
# the edge network, the address the home app reaches it on, and the one model it lists.
OLLAMA_STUB_FILE = REPO_ROOT / "compose.ollama-stub.yaml"
OLLAMA_STUB_URL = "http://ollama-stub:11434"
OLLAMA_STUB_MODELS = ("example-model:1b",)
_KEY_ON_PAGE = re.compile(r'<p class="key"><code>((?:[A-Z2-7]{4} ?)+)</code></p>')
_SAID = re.compile(r'role="alert">([^<]*)<|<strong>([^<]*)</strong>')
# Runs in the seed container as the home app's uid, with the record on stdin: written
# beside its name with the record's mode, then renamed, so the app never reads half of it;
# a record that is already there is left alone (it is written once).
SEED_ADMIN = (f"set -eu; cd /data/bphome; [ ! -e {ADMIN_FILE} ] || exit 0; umask 0377; "
              f"cat > .seed-admin; chmod {ADMIN_MODE:04o} .seed-admin; "
              f"mv .seed-admin {ADMIN_FILE}")
_SUFFIX_RE = re.compile(r"^[0-9a-f]{8}$")
_PORT_LINE_RE = re.compile(r"^(\[[0-9A-Fa-f:]+\]|[0-9]{1,3}(?:\.[0-9]{1,3}){3}):([0-9]{1,5})$")
# Plan Revision 8: each -python-services container runs one service as its gateway's child,
# and there is no s6 to stop or start it. A test that needs the service down signals that
# process, found by its command line (what the kernel runs for /opt/bp/services/<svc>/run's
# exec); each component task adds its row.
SERVICE_COMMANDS: dict[str, str] = {
    "event-router": "/opt/bp/event-router/venv/bin/python3 -I /opt/bp/libexec/event-router-serve",
    "a2a-gateway": "/opt/bp/a2a-gateway/venv/bin/python3 -I /opt/bp/libexec/a2a-gateway-serve",
    # The AAB release (2026-12-09): the broker's launcher, for its venv's python.
    "authz-broker": ("/opt/bp/authz-broker/venv/bin/python3 -I "
                     "/opt/bp/libexec/authz-broker-serve"),
    "egress": "/usr/bin/python3 -I /opt/bp/libexec/egress-proxy",
    "runtime-security": ("/opt/bp/runtime-security/venv/bin/python3 -I "
                         "/opt/bp/libexec/runtime-security-serve"),
    "metrics-engine": "/opt/bp/metrics-engine/venv/bin/python3 -I /opt/bp/libexec/metrics-engine-serve",
    "docs-portal": "/opt/bp/docs-portal/venv/bin/python3 -I /opt/bp/libexec/docs-portal-serve",
    # memory-dashboard-serve execs uvicorn in the venv's python (Task 2.2, M8).
    "memory-dashboard": ("/opt/bp/memory-dashboard/venv/bin/python3 -I -B -m uvicorn "
                         "--app-dir /opt/bp/memory-dashboard/app"),
    # bpcd runs as its module (run execs it so); compliance-init's bpcd commands share the
    # prefix up to the subcommand, so "serve" is part of it.
    "compliance": ("/opt/bp/compliance/venv/bin/python3 -I -m bpc.server.cli --data-dir "
                   "/data/compliance/bpcd serve"),
    "bphome": "/opt/bp/bphome/venv/bin/python3 -I /opt/bp/libexec/bphome-serve",
    # ollama-relay is a script for the image's own python (its shebang, Task 2.2, M10), in
    # its own container since the merge of Milestone 3.
    "ollama-relay": "/usr/bin/python3 -I /opt/bp/libexec/ollama-relay",
    # M4 slice S9: the terminal's run script ends by exec'ing ttyd through env -i; its command
    # is bp-login-shell, which joins or starts the one lasting session (ruling 46).
    "workspace": "/opt/bp/libexec/ttyd -i 127.0.0.1 -p 7681 -b /terminal -W -O -m 2 -w /work "
                 "/opt/bp/libexec/bp-login-shell",
}

# M4 slice S9: a test stack scales claude-install to 0 (compose.test.yaml), so the terminal
# (workspace) starts without Claude Code, by design: its light is amber with this reason and
# its Docker health is not "healthy" (an amber verdict is a 503 from the gateway). That one
# light is the only one a "healthy" test stack may show not green, and only with exactly this
# reason (wait_healthy asks workspace's gateway itself). /healthz then reads
# "healthz: N-1 of N services healthy; not healthy: workspace".
EXPECTED_AMBER: dict[str, str] = {"workspace": "workspace: Claude Code is not installed ("}
# F2 (the owner's ruling, 2026-11-30: "Own stack, auto-joined"): Code Hardener is its own stack
# beside this one, so a stack without it (every test stack) shows its light grey "Not
# installed" (lights.ABSENT), with exactly this reason and add line, and no fix line
# (home/bphome/codehardener.py; tests/unit/test_bphome_not_installed.py pins both to the
# app's own). The light is outside the stack (stack=False, as the Ollama's): no gateway, no
# Docker health, and /healthz does not count it, so it is not in EXPECTED_AMBER. A paired
# stack passes its own (an empty dict: green) to test_home.wait_all_healthy and
# light_as_expected.
# AgentXDR (C5.3) is its own stack beside this one too, joined to it only by the installer
# (agentxdr/agentxdr.bps.yaml): a test stack is started without the installer, so
# BP_TOOLS_NOT_INSTALLED is unset, which compose.yaml makes "agentxdr", and its light is grey
# with the setting's reason (home/bphome/agentxdr.py).
CODEHARDENER_LIGHT = "codehardener"
AGENTXDR_LIGHT = "agentxdr"
EXPECTED_OUTSIDE_ABSENT: dict[str, tuple[str, str]] = {
    CODEHARDENER_LIGHT: ("codehardener: not installed: there is no read key from Code "
                         "hardener's pairing (codehardener-read-key)",
                         "Not installed — add it with bulletproof-install.sh --add codehardener"),
    AGENTXDR_LIGHT: ("agentxdr: not installed: BP_TOOLS_NOT_INSTALLED names agentxdr",
                     "Not installed — add it with bulletproof-install.sh --add agentxdr")}
HEALTHZ_TERMINAL_AMBER = re.compile(
    r"^healthz: ([0-9]+) of ([0-9]+) services healthy; not healthy: workspace\n$")
# Run in bphome's container (on agent with workspace): the terminal's gateway verdict, JSON.
WORKSPACE_VERDICT = ("import http.client as h; c = h.HTTPConnection('workspace', 8099, timeout=10); "
                     "c.request('GET', '/healthz/services'); r = c.getresponse(); "
                     "print(r.read().decode())")


def expected_amber(config: dict) -> dict[str, str]:
    """The lights a test stack of CONFIG shows amber by design, with their reasons' start:
    the terminal's (EXPECTED_AMBER) when no installer run precedes it, that is when
    claude-install is scaled to 0 (compose.test.yaml) or the terminal does not wait for
    claude-install to complete (compose.egress-fixtures.yaml, whose claude-install is a paused
    caller that never installs: container suite m38-s44); none otherwise, and none in a model
    without both services (build/measure.py's tests build one)."""
    services = config.get("services", {})
    if "workspace" not in services or "claude-install" not in services:
        return {}
    installer = services["claude-install"] or {}
    waits = ((services["workspace"].get("depends_on") or {}).get("claude-install") or {}).get(
        "condition") == "service_completed_successfully"
    if installer.get("scale") == 0 or not waits:
        return dict(EXPECTED_AMBER)
    return {}


def healthz_answer(lights: int, down: tuple[str, ...] = ()) -> tuple[int, str]:
    """What /healthz answers in a test stack of LIGHTS stack lights when DOWN (in page order)
    are not healthy besides the terminal, which a test stack shows amber by design
    (EXPECTED_AMBER): it is the last stack light on the page, so it is named last."""
    names = [*down, *EXPECTED_AMBER]
    return (503, f"healthz: {lights - len(names)} of {lights} services healthy; not healthy: "
                 f"{', '.join(names)}\n")


def host_port_bindings(inspect: dict) -> list[str]:
    """Every host binding of a container, from its `docker inspect` object, as
    "<container port> -> <host ip>:<host port>". Both places Docker keeps them are read: the
    requested ones (HostConfig.PortBindings) and the ones in effect (NetworkSettings.Ports).
    An exposed port without a binding maps to null or an empty list there, and counts as none.
    Replaces reading `docker compose port`, whose text for an unpublished port changed between
    Compose releases (":0" before, "invalid IP:0" in Compose 5.1.3, the hosted amd64 run
    46154179492)."""
    found = []
    for where in ((inspect.get("HostConfig") or {}).get("PortBindings"),
                  (inspect.get("NetworkSettings") or {}).get("Ports")):
        for port, bindings in sorted((where or {}).items()):
            for b in bindings or []:
                found.append(f"{port} -> {b.get('HostIp', '')}:{b.get('HostPort', '')}")
    return found


def healthz_problem(config: dict, status: int, body: str) -> str | None:
    """None when /healthz's answer is that of a whole, healthy test stack of CONFIG: 200 "ok"
    when no light is amber by design, else exactly N-1 of N with the terminal named alone."""
    if not expected_amber(config):
        return None if status == 200 else f"HTTP {status}: {body.strip()[:300]}"
    m = HEALTHZ_TERMINAL_AMBER.match(body)
    if status == 503 and m and int(m.group(1)) + 1 == int(m.group(2)):
        return None
    return (f"HTTP {status}: {body.strip()[:300]} (expected 503, every light healthy but the "
            f"terminal's, amber without Claude Code)")
SERVICE_SIGNALS = ("STOP", "CONT", "KILL", "TERM")

# --- test-stack addressing (m4net) ---
# The range test stacks take their subnets from. Inside 10.0.0.0/8; outside Docker's default
# pools and the egress fixtures' addresses (FORBIDDEN_RANGES); when chosen (2026-11-18) also
# outside every network on the development machine (10.213.44.0/24, 10.213.45.0/24 and
# 10.213.79.16/28 to .48/28 in 10/8) and its VPN route (10.5.0.0/16). A network created later
# in it is found at `up` time (stack_block's unavailable, then Docker's "Pool overlaps").
TEST_SUBNET_RANGE = ipaddress.IPv4Network("10.231.0.0/16")
# One block per stack, one subnet per network: 128 blocks of 16 subnets of 30 addresses. A
# stack addresses nine networks at most today, with every profile (eight without the
# host-stores profile), since G6 added web and web-health; 8 slots, the /24 blocks before G6,
# no longer held them. A fixture network that sets its own subnet, such as egress-fixture or
# web-fixture, takes no slot.
STACK_BLOCK_PREFIX = 23
NETWORK_PREFIX = 27
# `up` attempts on Docker's "Pool overlaps" before the harness gives up.
ADDRESS_ATTEMPTS = 5
# A stack that runs emulated (``emulation_override``, ``Stack.patience``).
EMULATED_TIMEOUT = "30s"
EMULATED_START_PERIOD = "300s"
EMULATED_PATIENCE = 4
# The engine's default-address-pools: what a network without a subnet draws from.
DOCKER_DEFAULT_POOLS: tuple[ipaddress.IPv4Network, ...] = (
    *(ipaddress.IPv4Network(f"172.{n}.0.0/16") for n in range(17, 32)),
    ipaddress.IPv4Network("192.168.0.0/16"))
# Never inside a test stack: the pools; compose.egress-fixtures.yaml's public-unicast network;
# compose.web-fixtures.yaml's (G6), the page host's network; and 10.0.0.1, the egress
# fixtures' "private" destination (claude.ai), which must stay a private address that is not a
# stack service's, as it is on a shipped stack.
FORBIDDEN_RANGES: tuple[ipaddress.IPv4Network, ...] = (
    *DOCKER_DEFAULT_POOLS, ipaddress.IPv4Network("11.0.0.0/24"),
    ipaddress.IPv4Network("11.0.1.0/24"), ipaddress.IPv4Network("10.0.0.1/32"))
# Docker's answer when an explicit subnet overlaps an existing network.
POOL_OVERLAP = "Pool overlaps"
# The compose commands that create the project's networks when they are missing.
NETWORK_CREATING_COMMANDS = frozenset({"up", "run", "create"})
NETWORK_LABEL = "com.docker.compose.network"


@dataclass
class _Addressing:
    """One project's addressing in this process: its block, the subnet of each network, and
    the override written for each list of compose files (in ``directory``)."""
    block: ipaddress.IPv4Network
    directory: Path
    subnets: dict[str, ipaddress.IPv4Network] = field(default_factory=dict)
    files: dict[tuple[str, ...], Path] = field(default_factory=dict)


# project -> its addressing, for the test stacks of this process; down() releases it.
_ADDRESSING: dict[str, _Addressing] = {}


class HarnessError(AssertionError):
    """The stack did not behave as a test expects; the message carries the evidence."""


@dataclasses.dataclass(frozen=True)
class StackAdmin:
    """A test stack's admin: the record that is seeded and the password that signs in. The
    password and the record's hash and key stay out of repr, so a failing assertion that
    prints a Stack shows none of them."""

    record: AdminRecord = dataclasses.field(repr=False)
    password: str = dataclasses.field(repr=False)


def new_admin() -> StackAdmin:
    """A real admin for one test stack (see TEST_HASH_COST)."""
    password = secrets.token_urlsafe(18)
    with tempfile.TemporaryDirectory() as scratch:
        enrollment = Auth(Store(scratch), hasher=PasswordHasher(**TEST_HASH_COST)
                          ).begin_enrollment(password)
    record = AdminRecord(admin_id=secrets.token_urlsafe(16),
                         created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                         password_hash=enrollment.password_hash,
                         totp_secret=enrollment.totp_secret)
    return StackAdmin(record, password)


def totp_code(key: str, step: int) -> str:
    """The 6-digit code of the base32 ``key`` for one 30 s step: RFC 6238 with HMAC-SHA1,
    written out here so the tests do not check the app's codes with the app's own code."""
    import base64

    raw = base64.b32decode(key + "=" * (-len(key) % 8))
    digest = hmac.new(raw, step.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return f"{(int.from_bytes(digest[offset:offset + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def step_1_fields(token: str, password: str, address: str = OLLAMA_STUB_URL,
                  again: str | None = None) -> dict[str, str]:
    """The fields of the setup form's step 1, exactly the set the home app requires of
    the password step (``again`` is the second password, the first when None): the one
    list, so that a test posting step 1 with its own cookies cannot drift from
    Stack.setup_step1. tests/unit/test_compose_harness.py holds it to the app's set."""
    return {"csrf": token, "step": "password", "password": password,
            "password2": password if again is None else again, "ollama": address}


def step_2_fields(token: str, code: str, judge: str = "") -> dict[str, str]:
    """The fields of the setup form's step 2, exactly the set the home app requires of
    the code step ("" is no judge model): the one list, so that a test posting step 2 with
    its own cookies cannot drift from Stack.setup_step2. tests/unit/test_compose_harness.py
    holds it to the app's set."""
    return {"csrf": token, "step": "code", "code": code, "judge": judge}


# A light whose container is stopped reads one of the collector's two red reasons
# (home/bphome/collector.py, Collector.run_source): "<name>: not reachable: <cause>" when the
# probe's connection fails, or "<name>: no answer within 4 s" when the probe runs out of time
# (any of its own 3.5 s limits, on the connection with its name lookup or on a read, or the
# collector's 4 s cap). Runs of the same commit have given either one for a stopped container;
# why is not known.
# tests/unit/test_compose_harness.py holds both strings to what the collector gives.
STOPPED_NO_ANSWER = "no answer within 4 s"
STOPPED_NOT_REACHABLE = "not reachable: "


def stopped_reason_ok(name: str, reason: str) -> bool:
    """True when ``reason`` is exactly "<name>: no answer within 4 s", or is
    "<name>: not reachable: " followed by a cause; nothing looser."""
    prefix = f"{name}: {STOPPED_NOT_REACHABLE}"
    return (reason == f"{name}: {STOPPED_NO_ANSWER}"
            or (reason.startswith(prefix) and len(reason) > len(prefix)))


def cookie_from(headers: list[tuple[str, str]], name: str) -> str | None:
    """The value a response's Set-Cookie gives the cookie ``name``, or None."""
    for key, value in headers:
        if key.lower() == "set-cookie" and value.startswith(f"{name}="):
            return value.split(";", 1)[0][len(name) + 1:]
    return None


def signal_command(service: str, sig: str) -> list[str]:
    """argv, run in ``service``'s container, that sends SIG``sig`` to the service process the
    gateway runs there and prints each pid it signalled, one per line."""
    if service not in SERVICE_COMMANDS:
        raise ValueError(f"no command line is known for service {service!r}")
    if sig not in SERVICE_SIGNALS:
        raise ValueError(f"signal must be one of {', '.join(SERVICE_SIGNALS)}, got {sig!r}")
    prefix = SERVICE_COMMANDS[service]
    script = ('for f in /proc/[0-9]*/cmdline; do '
              'c=$(tr "\\0" " " < "$f" 2>/dev/null) || continue; '
              'case "$c" in "$1 "*) p=${f#/proc/}; p=${p%/cmdline}; '
              'kill -"$2" "$p" && echo "$p";; esac; done')
    return ["sh", "-c", script, "signal", prefix, sig]


def signal_service(stack: "Stack", service: str, sig: str) -> list[int]:
    """Send SIG``sig`` to ``service``'s process in its container (the gateway's child); returns
    the pids signalled (none when the service is not running)."""
    proc = stack.exec(service, signal_command(service, sig))
    if proc.returncode != 0:
        raise HarnessError(f"signalling {service} with SIG{sig} exited {proc.returncode}: "
                           f"{proc.stderr.strip()[-500:]}")
    return [int(p) for p in proc.stdout.split()]


# --- pure helpers ------------------------------------------------------------


def new_project_name(hex_id: str | None = None) -> str:
    """Return ``bp-test-<12 lowercase hex>``, random unless ``hex_id`` is given."""
    value = uuid.uuid4().hex[:12] if hex_id is None else hex_id
    name = f"{PROJECT_PREFIX}{value}"
    if not PROJECT_RE.match(name):
        raise ValueError(f"project id must be 12 lowercase hex characters, got {value!r}")
    return name


def parse_port_output(text: str) -> tuple[str, int]:
    """Parse ``docker compose port`` output into ``(host, port)``.

    Every published address must be loopback: a front door reachable on any other
    interface fails the test instead of being silently used. IPv4 loopback wins
    when both families are listed.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise HarnessError("the front door port is not published (empty `docker compose port`)")
    found: list[tuple[str, int]] = []
    for line in lines:
        match = _PORT_LINE_RE.match(line)
        if not match:
            raise HarnessError(f"cannot parse `docker compose port` output line {line!r}")
        host = match.group(1).strip("[]")
        port = int(match.group(2))
        if not 1 <= port <= 65535:
            raise HarnessError(f"published port out of range: {line!r}")
        if host not in LOOPBACK_HOSTS:
            raise HarnessError(f"front door is published on non-loopback address {host}")
        found.append((host, port))
    found.sort(key=lambda hp: LOOPBACK_HOSTS.index(hp[0]))
    return found[0]


def front_url(host: str, port: int, path: str) -> str:
    """Build the front-door URL for an absolute request path."""
    if not path.startswith("/") or path.startswith("//") or "\n" in path or "\r" in path:
        raise ValueError(f"path must be absolute and on the front door, got {path!r}")
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}{path}"


def parse_ps_json(text: str) -> list[dict]:
    """Parse ``docker compose ps --format json``: a JSON array or one object per line."""
    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        rows = json.loads(stripped)
    else:
        rows = [json.loads(line) for line in stripped.splitlines() if line.strip()]
    if not all(isinstance(row, dict) for row in rows):
        raise HarnessError(f"unexpected `docker compose ps` JSON: {stripped[:200]!r}")
    return rows


def one_shot_services(config: dict) -> set[str]:
    """Services that run once and exit: those some other service waits on with
    ``service_completed_successfully``, and those with ``restart: "no"`` (Task 3.1: nothing
    built so far waits for firststart, which is still a one-shot)."""
    result: set[str] = {name for name, spec in config.get("services", {}).items()
                        if spec.get("restart") == "no"}
    for spec in config.get("services", {}).values():
        depends = spec.get("depends_on") or {}
        if isinstance(depends, dict):
            for dep, cond in depends.items():
                if isinstance(cond, dict) and cond.get("condition") == "service_completed_successfully":
                    result.add(dep)
    return result


def stack_problems(config: dict, ps_rows: list[dict],
                   tools: frozenset[str] | set[str] = frozenset()) -> list[str]:
    """List every way the running stack differs from "all services up".

    Long-running services must be ``running`` and, when they have a health check,
    ``healthy``. One-shot services must have exited with code 0. A service the config scales
    to 0 (compose.test.yaml's claude-install, Task 4.1) must have no container at all. A light
    that is amber by design (expected_amber: the terminal without Claude Code, M4 slice S9)
    must be running and NOT healthy (starting or unhealthy): healthy there would mean a green
    terminal with no Claude Code.

    ``tools`` (Task 8.2) names the services of the tools profile. They are not in
    ``config`` (compose leaves a profiled service out), and a run of one leaves the
    exited containers of the one-shots it depends on (``docker compose run --rm`` removes
    only its own). Such a container is not part of "the stack is up" either way: it is no
    problem unless it is still running. A test of a tool reads the tool's own exit code.
    """
    services = sorted(config.get("services", {}))
    if not services:
        return ["the compose config defines no services"]
    one_shot = one_shot_services(config)
    amber = expected_amber(config)
    by_service: dict[str, list[dict]] = {}
    for row in ps_rows:
        by_service.setdefault(str(row.get("Service", "")), []).append(row)
    problems: list[str] = []
    for svc in services:
        rows = by_service.get(svc, [])
        if config["services"][svc].get("scale") == 0:
            problems += [f"{row.get('Name', svc)}: the config scales {svc} to 0, but it has a "
                         f"container" for row in rows]
            continue
        if not rows:
            problems.append(f"{svc}: no container")
            continue
        for row in rows:
            state = str(row.get("State", ""))
            health = str(row.get("Health", ""))
            name = row.get("Name", svc)
            if svc in one_shot:
                if state != "exited" or int(row.get("ExitCode", -1)) != 0:
                    problems.append(f"{name}: one-shot is {state} with exit code {row.get('ExitCode')}")
            elif state != "running":
                problems.append(f"{name}: state {state}, expected running")
            elif svc in amber:
                if health not in ("starting", "unhealthy"):
                    problems.append(f"{name}: health {health or 'none'}, expected starting or "
                                    f"unhealthy (amber by design: {amber[svc]}...)")
            elif health not in ("", "healthy"):
                problems.append(f"{name}: health {health}, expected healthy")
    for svc in sorted(set(by_service) - set(services)):
        if svc in tools:
            problems += [f"{row.get('Name', svc)}: the tool is still running"
                         for row in by_service[svc] if str(row.get("State", "")) == "running"]
            continue
        problems.append(f"{svc}: container not in the compose config")
    return problems


def bind_override(config: dict, host_root: Path) -> tuple[dict, dict[str, Path]]:
    """Build a compose override that replaces every named-volume mount with a bind mount.

    Returns the override document (JSON is valid YAML, so it can be written with
    ``json.dumps``) and the host directory used for each ``service:target``. Compose
    merges a service's ``volumes`` by target path, so each entry replaces the mount
    at the same target.
    """
    services: dict[str, dict] = {}
    sources: dict[str, Path] = {}
    for svc, spec in sorted(config.get("services", {}).items()):
        mounts = []
        for vol in spec.get("volumes") or []:
            if not isinstance(vol, dict) or vol.get("type") != "volume":
                continue
            target = str(vol["target"])
            slug = re.sub(r"[^A-Za-z0-9]+", "-", target).strip("-") or "root"
            source = host_root / f"{svc}--{slug}"
            sources[f"{svc}:{target}"] = source
            mounts.append({"type": "bind", "source": str(source), "target": target,
                           "read_only": bool(vol.get("read_only", False))})
        if mounts:
            services[svc] = {"volumes": mounts}
    return {"services": services}, sources


def volume_targets(config: dict, service: str) -> list[str]:
    """Targets of the named-volume mounts of one service."""
    spec = config.get("services", {}).get(service)
    if spec is None:
        raise HarnessError(f"service {service!r} is not in the compose config")
    return [str(v["target"]) for v in spec.get("volumes") or []
            if isinstance(v, dict) and v.get("type") == "volume"]


def seed_command(project: str, image: str, script: str, suffix: str | None = None,
                 volume: str = "work") -> list[str]:
    """argv of the throwaway container that writes one of the project's volumes for a
    test (``SEED_VOLUMES``: work, state or bphome-data): the locally built init image, as the
    volume's owner, with no network, a read-only root, no capabilities, and the volume
    at its service's target; ``script`` runs in ``sh -c`` with the test's data on
    stdin. Its name carries the project's, so a leftover is found."""
    if not PROJECT_RE.match(project):
        raise ValueError(f"project must match {PROJECT_RE.pattern}, got {project!r}")
    if not image or any(c.isspace() for c in image):
        raise ValueError(f"invalid image reference {image!r}")
    if volume not in SEED_VOLUMES:
        raise ValueError(f"volume {volume!r} is not one a test may seed")
    target, user = SEED_VOLUMES[volume]
    suffix = uuid.uuid4().hex[:8] if suffix is None else suffix
    if not _SUFFIX_RE.match(suffix):
        raise ValueError(f"invalid name suffix {suffix!r}")
    return ["docker", "run", "--rm", "-i", "--pull", "never", "--name", f"{project}-seed-{suffix}",
            "--network", "none", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--user", user,
            "--mount", f"type=volume,source={project}_{volume},target={target}",
            "--entrypoint", "/bin/sh", image, "-c", script]


def down_args(tools: bool = False, upgrade: bool = False) -> list[str]:
    """Arguments of ``docker compose`` that remove the project: containers, volumes,
    networks. With ``tools``, the tools profile's containers too (Task 8.2); with
    ``upgrade``, the upgrade profile's (Task 8.1)."""
    profile = ["--profile", TOOLS_PROFILE] if tools else []
    profile += ["--profile", UPGRADE_PROFILE] if upgrade else []
    return [*profile, "down", "-v", "--remove-orphans"]


def upgrade_args() -> list[str]:
    """Arguments of ``docker compose`` for the upgrade command as the owner runs it
    (docs/backup.md, "Upgrades"): the whole stack with the profile upgrade, never built
    and never pulled."""
    return ["--profile", UPGRADE_PROFILE, "up", "-d", "--no-build", "--pull", "never"]


def compose_verb(args: tuple[str, ...] | list[str]) -> str:
    """The verb of ``docker compose`` arguments, past any leading ``--profile <name>`` pairs:
    ``up`` for ``upgrade_args()`` (Task 8.1), ``run`` for ``tool_args``; "" when there is none."""
    i = 0
    while i < len(args) and args[i] == "--profile":
        i += 2
    return args[i] if i < len(args) else ""


def tool_args(service: str, args: tuple[str, ...] | list[str] = ()) -> list[str]:
    """Arguments of ``docker compose`` for one run of a service of the tools profile
    (Task 8.2), as the owner runs it (docs/backup.md): ``--profile tools run --rm -T``.
    Compose starts the one-shots the service depends on first. Never builds, never pulls.
    ``args`` replace the service's command (``archive get <name>``)."""
    if not SERVICE_RE.match(service):
        raise ValueError(f"invalid service name {service!r}")
    return ["--profile", TOOLS_PROFILE, "run", "--rm", "-T", "--pull", "never", service, *args]


def volume_read_command(project: str, image: str, volume: str, user: str, script: str,
                        suffix: str | None = None) -> list[str]:
    """argv of a throwaway container that reads one of the project's volumes for a test
    (Task 8.2: what a restore put back): the locally built init image as ``user``, the
    volume read-only at /mnt/volume, no network, a read-only root, no capabilities;
    ``script`` is a Python program (``python3 -I -c``). The volume must exist."""
    if not PROJECT_RE.match(project):
        raise ValueError(f"project must match {PROJECT_RE.pattern}, got {project!r}")
    if not image or any(c.isspace() for c in image):
        raise ValueError(f"invalid image reference {image!r}")
    if not SERVICE_RE.match(volume):
        raise ValueError(f"invalid volume name {volume!r}")
    if not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", user):
        raise ValueError(f"invalid user {user!r}")
    suffix = uuid.uuid4().hex[:8] if suffix is None else suffix
    if not _SUFFIX_RE.match(suffix):
        raise ValueError(f"invalid name suffix {suffix!r}")
    return ["docker", "run", "--rm", "-i", "--pull", "never", "--name", f"{project}-read-{suffix}",
            "--network", "none", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--user", user,
            "--mount", f"type=volume,source={project}_{volume},target=/mnt/volume,readonly",
            "--entrypoint", "/usr/bin/python3", image, "-I", "-c", script]


def up_args(services: tuple[str, ...] | list[str] = ()) -> list[str]:
    """Arguments of ``docker compose up`` for the whole stack or the named services.

    Never builds and never pulls. Naming services starts them plus their
    dependencies only (compose's own rule), so a test of the stores does not
    depend on roles that later tasks fill in. Each name must be a plain service
    name; duplicates are refused.
    """
    names = list(services)
    for name in names:
        if not SERVICE_RE.match(name):
            raise ValueError(f"invalid service name {name!r}")
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate service in {names!r}")
    return ["up", "-d", "--no-build", "--pull", "never", *names]


def parse_dev_env(text: str) -> dict[str, str]:
    """Parse ``dev.env``: exactly the five own-image variables, each ``name:tag``.

    A digest, or a missing, extra or repeated variable, is refused: the harness
    starts the images a local build produced, and nothing else. The one line that is
    not an image, ``BP_VERSION=<version>`` (``parse_dev_version``), is checked and
    left out of the result.
    """
    found: dict[str, str] = {}
    versions = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _ENV_LINE_RE.match(line)
        if not match:
            raise HarnessError(f"dev.env: not a KEY=value line: {raw!r}")
        key, value = match.groups()
        if key == VERSION_VAR:
            versions += 1
            if versions > 1:
                raise HarnessError(f"dev.env: {key} is set twice")
            if not _VERSION_RE.match(value):
                raise HarnessError(f"dev.env: {key}={value!r} is not a version (x.y.z or "
                                   f"x.y.z-tag)")
            continue
        if key in found:
            raise HarnessError(f"dev.env: {key} is set twice")
        _name, sep, tag = value.rpartition(":")
        if not sep or "@" in value or not _TAG_RE.match(tag):
            raise HarnessError(f"dev.env: {key}={value!r} is not a name:tag reference")
        found[key] = value
    if sorted(found) != sorted(OWN_IMAGE_VARS):
        raise HarnessError(f"dev.env must set exactly {', '.join(OWN_IMAGE_VARS)}; "
                           f"it sets {', '.join(sorted(found)) or 'nothing'}")
    return found


def dev_images(root: Path = REPO_ROOT) -> dict[str, str]:
    """The own-image references the repo's ``dev.env`` names."""
    return parse_dev_env((root / DEV_ENV_FILE).read_text(encoding="utf-8"))


def parse_dev_version(text: str) -> str:
    """The development version ``dev.env`` sets (``BP_VERSION``), once; the rest of the
    file is checked as ``parse_dev_env`` checks it."""
    parse_dev_env(text)
    values = [line.strip().partition("=")[2] for line in text.splitlines()
              if line.strip().startswith(f"{VERSION_VAR}=")]
    if len(values) != 1:
        raise HarnessError(f"dev.env must set {VERSION_VAR} once; it sets it "
                           f"{len(values)} times")
    return values[0]


def dev_version(root: Path = REPO_ROOT) -> str:
    """The version a development build of the own images carries (dev.env)."""
    return parse_dev_version((root / DEV_ENV_FILE).read_text(encoding="utf-8"))


def images_under_test() -> dict[str, str]:
    """The own-image references of the build under test: each variable's value in this
    process's environment (build/release.sh's tests step sets all five to the release
    images, ``<name>:<version>``), else ``dev.env``'s. compose_env starts these by default."""
    return {var: os.environ.get(var) or ref for var, ref in dev_images().items()}


def version_under_test() -> str:
    """The version the build under test carries: ``BP_VERSION`` from this process's
    environment (build/release.sh's tests step sets the release version), else ``dev.env``'s.
    The 1.0.0 dry run of 2026-11-26 failed two upgrade tests that compared the release
    images' 1.0.0 with dev.env's 0.0.0-dev and started dev.env's :dev init beside them."""
    return os.environ.get(VERSION_VAR) or dev_version()


def compose_env(base: dict[str, str], tag: str | None, project: str) -> dict[str, str]:
    """Environment for every compose call.

    The five own-image variables are always set: to ``dev.env``'s reference with
    its tag replaced by ``tag`` when one is given, else to the caller's own value,
    else to ``dev.env``'s reference. ``BP_VERSION`` (the build argument of every own
    image; Task 8.2) is the caller's own value, else ``dev.env``'s: these calls name no
    env file, and a build without a version fails. Compose overrides are removed, and
    ``BP_NAME_PREFIX`` is the project name, so compose.yaml's ``container_name``
    values are unique per test stack and never collide with a real install.
    """
    if not PROJECT_RE.match(project):
        raise ValueError(f"project must match {PROJECT_RE.pattern}, got {project!r}")
    if tag is not None and not _TAG_RE.match(tag):
        raise ValueError(f"invalid image tag {tag!r}")
    env = {k: v for k, v in base.items() if k not in COMPOSE_ENV_OVERRIDES}
    for var, ref in dev_images().items():
        if tag:
            env[var] = f"{ref.rpartition(':')[0]}:{tag}"
        else:
            env[var] = base.get(var) or ref
    env[VERSION_VAR] = base.get(VERSION_VAR) or dev_version()
    env["BP_NAME_PREFIX"] = project
    return env


def stack_blocks() -> list[ipaddress.IPv4Network]:
    """Every block of ``TEST_SUBNET_RANGE``, in address order."""
    return list(TEST_SUBNET_RANGE.subnets(new_prefix=STACK_BLOCK_PREFIX))


def block_start(project: str) -> int:
    """Index of the project's first-choice block: SHA-256 of its name, so a project always
    starts at the same block and different projects spread over the range."""
    digest = hashlib.sha256(project.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % len(stack_blocks())


def stack_block(project: str, unavailable=()) -> ipaddress.IPv4Network:
    """The project's block: the first one, from ``block_start`` on (wrapping), that overlaps
    no ``unavailable`` subnet (existing networks, a test's own subnets, other live stacks'
    blocks, blocks Docker refused) and no ``FORBIDDEN_RANGES``."""
    avoid = [n for n in unavailable if n.version == 4]
    blocks = stack_blocks()
    start = block_start(project)
    for step in range(len(blocks)):
        block = blocks[(start + step) % len(blocks)]
        if not any(block.overlaps(n) for n in (*avoid, *FORBIDDEN_RANGES)):
            return block
    raise HarnessError(f"no free /{STACK_BLOCK_PREFIX} block left in {TEST_SUBNET_RANGE} for "
                       f"{project}: every one overlaps an existing network, another live test "
                       f"stack or a block Docker refused. Remove leftover bp-test-* stacks "
                       f"(`docker network ls --filter name=bp-test-`); never other projects'.")


def _own_subnet_texts(spec: dict) -> list[str]:
    ipam = spec.get("ipam") or {}
    return [str(c["subnet"]) for c in ipam.get("config") or []
            if isinstance(c, dict) and c.get("subnet")]


def addressable_networks(config: dict) -> list[str]:
    """Networks of a rendered config the harness gives a subnet: every one except external
    networks and those that already set a subnet (a test's own subnet wins)."""
    return sorted(name for name, spec in (config.get("networks") or {}).items()
                  if not (spec or {}).get("external") and not _own_subnet_texts(spec or {}))


def own_subnets(config: dict) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """The subnets a rendered config's networks set themselves, by network name."""
    found = []
    for name, spec in sorted((config.get("networks") or {}).items()):
        for text in _own_subnet_texts(spec or {}):
            try:
                found.append(ipaddress.ip_network(text, strict=False))
            except ValueError as exc:
                raise HarnessError(f"network {name}: subnet {text!r} is not a network") from exc
    return found


def assign_subnets(block: ipaddress.IPv4Network, names, keep: dict | None = None,
                   occupied=()) -> dict[str, ipaddress.IPv4Network]:
    """A /``NETWORK_PREFIX`` of ``block`` for each network name. A name in ``keep`` keeps its
    subnet (a network Docker already holds); the others take the block's free slots in name
    order, skipping slots that overlap ``keep`` or ``occupied`` (a test's own subnets)."""
    keep = dict(keep or {})
    result = {n: keep[n] for n in names if n in keep}
    busy = [*keep.values(), *(o for o in occupied if o.version == 4)]
    free = [s for s in block.subnets(new_prefix=NETWORK_PREFIX)
            if not any(s.overlaps(b) for b in busy)]
    todo = sorted(n for n in set(names) if n not in result)
    if len(todo) > len(free):
        raise HarnessError(f"{block} has {len(free)} free /{NETWORK_PREFIX} slots for "
                           f"{len(todo)} networks ({', '.join(todo)}): raise STACK_BLOCK_PREFIX's "
                           f"room in the harness")
    result.update(zip(todo, free))
    return result


def addressing_override(subnets: dict[str, ipaddress.IPv4Network]) -> dict:
    """The compose override that gives each network its subnet. It sets ``ipam`` only:
    compose merges it into the network, so ``internal`` and every other attribute stay."""
    return {"networks": {name: {"ipam": {"config": [{"subnet": str(subnet)}]}}
                         for name, subnet in sorted(subnets.items())}}


def emulation_override(config: dict) -> dict:
    """The compose override for a stack whose images run emulated (release.sh's smoke test on
    the other architecture): each health check may take EMULATED_TIMEOUT, and its failures do
    not count during the first EMULATED_START_PERIOD. A service still has to get healthy. The
    hosted run of v1.2.0 (53165909106) ended because valkey counted as unhealthy while the
    whole stack started under emulation."""
    return {"services": {
        name: {"healthcheck": {"timeout": EMULATED_TIMEOUT,
                               "start_period": EMULATED_START_PERIOD}}
        for name, service in sorted(config["services"].items())
        if service.get("healthcheck", {}).get("test")
        and not service["healthcheck"].get("disable")}}


def parse_network_inspect(text: str, project: str):
    """``docker network inspect`` output as (IPv4 subnets of every other network, this
    project's networks by compose name -> IPv4 subnet)."""
    rows = json.loads(text) if text.strip() else []
    if not isinstance(rows, list):
        raise HarnessError(f"unexpected `docker network inspect` output: {text[:200]!r}")
    taken: list[ipaddress.IPv4Network] = []
    mine: dict[str, ipaddress.IPv4Network] = {}
    for row in rows:
        labels = row.get("Labels") or {}
        v4 = []
        for entry in (row.get("IPAM") or {}).get("Config") or []:
            if isinstance(entry, dict) and entry.get("Subnet"):
                try:
                    subnet = ipaddress.ip_network(entry["Subnet"], strict=False)
                except ValueError as exc:
                    raise HarnessError(f"network {row.get('Name')}: subnet "
                                       f"{entry['Subnet']!r} is not a network") from exc
                if subnet.version == 4:
                    v4.append(subnet)
        if labels.get(PROJECT_LABEL) == project and labels.get(NETWORK_LABEL):
            if v4:
                mine[str(labels[NETWORK_LABEL])] = v4[0]
        else:
            taken.extend(v4)
    return taken, mine


def _said(out) -> str:
    """A process's output as text: ``Stack.tool`` captures bytes (an archive on stdout)."""
    if isinstance(out, bytes):
        return out.decode("utf-8", errors="replace")
    return out or ""


def is_pool_overlap(text: str) -> bool:
    """Docker refused an explicit subnet because an existing network overlaps it."""
    return POOL_OVERLAP in text
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx answer is returned to the test, never followed: the gate's redirects (Task 3.1)
    are what the tests assert, status and Location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# --- the stack ---------------------------------------------------------------


class Stack:
    """One compose project of the stack under test."""

    # Task 8.2: set on the instance by tool(); down and wait_healthy then count the tools
    # profile in. A class attribute, so a stack that never runs a tool is as it was.
    _tools_used = False
    # Task 8.1: the same for the upgrade profile, set by upgrade().
    _upgrade_used = False

    def __init__(self, project: str, *, root: Path = REPO_ROOT,
                 extra_files: tuple[Path, ...] | list[Path] = (),
                 env: dict[str, str] | None = None, tag: str | None = None):
        if not PROJECT_RE.match(project):
            raise ValueError(f"project must match {PROJECT_RE.pattern}, got {project!r}")
        self.project = project
        self.root = root
        self.files = [root / f for f in COMPOSE_FILES] + [Path(p) for p in extra_files]
        self.env = compose_env(dict(os.environ if env is None else env), tag, project)
        self._front: tuple[str, int] | None = None
        # Sign-in (Task 3.2): the admin complete_setup seeds, the session login() got, and
        # the last TOTP step a sign-in used (a code works once).
        self.admin: StackAdmin | None = None
        self.session: str | None = None
        self._last_step = -1

    # command plumbing

    def _cmd(self, files) -> list[str]:
        cmd = ["docker", "compose", "-p", self.project]
        for f in files:
            cmd += ["-f", str(f)]
        return cmd

    def base_cmd(self) -> list[str]:
        """``docker compose -p <project>`` with the compose files, then the addressing
        override once this file list has one."""
        files = list(self.files)
        state = _ADDRESSING.get(self.project)
        if state is not None and self._files_key() in state.files:
            files.append(state.files[self._files_key()])
        return self._cmd(files)

    def compose(self, *args: str, timeout_s: float = DOCKER_TIMEOUT_S,
                check: bool = False, stdin: str | None = None) -> subprocess.CompletedProcess:
        """Run ``docker compose`` for this project. ``stdin`` is fed to the command (None:
        no input), so a test hands a value to a process without putting it in an argv.

        A command that creates networks (``NETWORK_CREATING_COMMANDS``) of a test stack runs
        with the addressing override (``address``). When Docker refuses a subnet ("Pool
        overlaps": a network made since the block was chosen, by another run or a crashed
        one) and the project has no container yet, the attempt's networks are removed
        (``down --remove-orphans``, this project only), the block is refused and the next one
        tried, ``ADDRESS_ATTEMPTS`` times at most; then a HarnessError names every block."""
        def attempt() -> subprocess.CompletedProcess:
            return subprocess.run([*self.base_cmd(), *args], cwd=self.root, env=self.env,
                                  input=stdin, capture_output=True, text=True,
                                  timeout=timeout_s)

        # Task 8.1: the verb past a profile, so the upgrade command (``--profile upgrade up``)
        # is addressed as a plain ``up`` is.
        proc = self._addressed(compose_verb(args), attempt)
        if check and proc.returncode != 0:
            raise HarnessError(f"`docker compose {' '.join(args[:3])}` exited "
                               f"{proc.returncode}:\n{proc.stderr.strip()}")
        return proc

    def _addressed(self, verb: str, attempt) -> subprocess.CompletedProcess:
        """Run ``attempt`` (one docker compose call whose verb is ``verb``) once or, when the
        verb creates networks (``NETWORK_CREATING_COMMANDS``) of a test stack, with the
        addressing override and the "Pool overlaps" retry ``compose`` describes. ``compose``
        and ``tool`` share it (Task 8.2: a tool's run can be the first command of a stack that
        was never up), so no test stack's network takes a subnet from Docker's pools."""
        creates = verb in NETWORK_CREATING_COMMANDS and self.harness_addressed()
        refused: list[ipaddress.IPv4Network] = []
        while True:
            if creates:
                self.address(refused)
            proc = attempt()
            said = _said(proc.stdout) + _said(proc.stderr)
            if not (creates and proc.returncode != 0 and is_pool_overlap(said)):
                return proc
            block = _ADDRESSING[self.project].block
            refused.append(block)
            tried = ", ".join(str(b) for b in refused)
            if self._has_containers():
                raise HarnessError(
                    f"`docker compose {verb}`: Docker refused a subnet of {block} for "
                    f"{self.project}, which already has containers, so the harness does not "
                    f"remove its networks to try another block:\n{said.strip()[-2000:]}")
            if len(refused) >= ADDRESS_ATTEMPTS:
                raise HarnessError(
                    f"`docker compose {verb}`: no block of {TEST_SUBNET_RANGE} worked for "
                    f"{self.project} after {ADDRESS_ATTEMPTS} attempts ({tried}); "
                    f"Docker said:\n{said.strip()[-2000:]}")
            down = self.compose("down", "--remove-orphans", timeout_s=300)
            if down.returncode != 0:
                raise HarnessError(f"removing {self.project}'s networks after Docker refused "
                                   f"{block} failed:\n{down.stderr.strip()}")
            self.forget_address()

    # addressing (m4net)

    def harness_addressed(self) -> bool:
        """Only ``bp-test-`` stacks: build/measure.py's ``bp-measure-`` stacks share this
        class's ``up`` and measure a stack as a user runs it, on Docker's own addressing."""
        return bool(PROJECT_RE.match(self.project))

    def emulated(self) -> bool:
        """release.sh sets DOCKER_DEFAULT_PLATFORM for the smoke test on the other
        architecture, and for nothing else."""
        return bool(self.env.get("DOCKER_DEFAULT_PLATFORM"))

    def patience(self, timeout_s: float) -> float:
        """How long to wait for the stack to get healthy: longer when it runs emulated."""
        return timeout_s * EMULATED_PATIENCE if self.emulated() else timeout_s

    def _files_key(self) -> tuple[str, ...]:
        return tuple(str(f) for f in self.files)

    def address(self, refused=()) -> Path | None:
        """Write (once per file list) the override that gives every network the rendered
        config declares a subnet of this project's block, and return its path; None for a
        stack the harness does not address. The block is chosen once per project in this
        process: the one Docker already holds this project's networks in, else
        ``stack_block`` past existing networks, the config's own subnets, other live test
        stacks' blocks and ``refused``."""
        if not self.harness_addressed():
            return None
        key = self._files_key()
        state = _ADDRESSING.get(self.project)
        if state is not None and key in state.files:
            return state.files[key]
        config = self._declared_config()
        names = addressable_networks(config)
        own = own_subnets(config)
        if state is None:
            taken, mine = self._docker_networks()
            inside = sorted((s for s in mine.values() if s.subnet_of(TEST_SUBNET_RANGE)),
                            key=lambda s: int(s.network_address))
            if inside:
                block = inside[0].supernet(new_prefix=STACK_BLOCK_PREFIX)
            else:
                others = [s.block for p, s in _ADDRESSING.items() if p != self.project]
                block = stack_block(self.project, [*taken, *mine.values(), *own, *others,
                                                   *refused])
            directory = Path(tempfile.mkdtemp(prefix=f"{self.project}-addressing-"))
            state = _Addressing(block, directory, dict(mine))
            _ADDRESSING[self.project] = state
        subnets = assign_subnets(state.block, names, keep=state.subnets, occupied=own)
        state.subnets.update(subnets)
        digest = hashlib.sha256("\n".join(key).encode("utf-8")).hexdigest()[:12]
        path = state.directory / f"addressing-{digest}.json"
        override = addressing_override(subnets)
        if self.emulated():
            override.update(emulation_override(config))
        path.write_text(json.dumps(override, indent=2) + "\n",
                        encoding="utf-8")
        state.files[key] = path
        return path

    def forget_address(self) -> None:
        """Release this project's block in this process and remove its overrides."""
        state = _ADDRESSING.pop(self.project, None)
        if state is not None:
            shutil.rmtree(state.directory, ignore_errors=True)

    def _declared_config(self) -> dict:
        """The rendered config of the compose files alone (no addressing override)."""
        proc = subprocess.run([*self._cmd(self.files), "config", "--format", "json"],
                              cwd=self.root, env=self.env, capture_output=True, text=True,
                              timeout=120)
        if proc.returncode != 0:
            raise HarnessError(f"`docker compose config` exited {proc.returncode}:\n"
                               f"{proc.stderr.strip()}")
        return json.loads(proc.stdout)

    def _docker_networks(self):
        """``parse_network_inspect`` of every network Docker has now (read-only)."""
        ls = subprocess.run(["docker", "network", "ls", "-q", "--no-trunc"],
                            capture_output=True, text=True, timeout=120)
        if ls.returncode != 0:
            raise HarnessError(f"`docker network ls` failed: {ls.stderr.strip()}")
        ids = ls.stdout.split()
        if not ids:
            return [], {}
        proc = subprocess.run(["docker", "network", "inspect", *ids],
                              capture_output=True, text=True, timeout=120)
        # A network removed between the two calls makes inspect exit 1 after printing the rest.
        if proc.returncode != 0 and not proc.stdout.strip().startswith("["):
            raise HarnessError(f"`docker network inspect` failed: {proc.stderr.strip()}")
        return parse_network_inspect(proc.stdout, self.project)

    def _has_containers(self) -> bool:
        proc = subprocess.run(["docker", "ps", "-aq", "--filter",
                               f"label={PROJECT_LABEL}={self.project}"],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise HarnessError(f"`docker ps` failed: {proc.stderr.strip()}")
        return bool(proc.stdout.split())

    @staticmethod
    def _check_service(service: str) -> None:
        if not SERVICE_RE.match(service):
            raise ValueError(f"invalid service name {service!r}")

    # lifecycle

    def up(self, services: tuple[str, ...] | list[str] = ()) -> None:
        # Tests never build or pull: they run the prebuilt own images and
        # vendor images fetched beforehand (docker compose pull); a missing image
        # fails at once instead of starting a download.
        self.compose(*up_args(services), check=True)

    def upgrade(self) -> subprocess.CompletedProcess:
        """The upgrade command (Task 8.1, ``upgrade_args``); the finished process, which the
        test reads: a refused or failed upgrade makes compose exit non-zero."""
        self._upgrade_used = True
        self._front = None
        return self.compose(*upgrade_args())

    def down(self) -> subprocess.CompletedProcess:
        """Remove the project (volumes and orphans too) and release its block; a later
        ``up`` addresses it again."""
        self._front = None
        # Task 8.2: a run of a tool leaves the exited containers of the one-shots it
        # depends on, and they hold the volumes until they are removed. Compose leaves a
        # profiled service's container alone unless its profile is named (Task 8.1: the
        # upgrade profile's one-shots too).
        proc = self.compose(*down_args(tools=self._tools_used, upgrade=self._upgrade_used))
        self.forget_address()
        return proc

    def leftovers(self) -> list[str]:
        """Containers, volumes and networks still carrying this project's name or label."""
        found: set[str] = set()
        queries = [
            ("container", ["docker", "ps", "-a", "--format", "{{.Names}}"]),
            ("volume", ["docker", "volume", "ls", "--format", "{{.Name}}"]),
            ("network", ["docker", "network", "ls", "--format", "{{.Name}}"]),
        ]
        for kind, cmd in queries:
            for flt in (f"label={PROJECT_LABEL}={self.project}", f"name={self.project}"):
                proc = subprocess.run([*cmd, "--filter", flt], capture_output=True, text=True,
                                      timeout=120)
                if proc.returncode != 0:
                    raise HarnessError(f"`{' '.join(cmd[:3])}` failed: {proc.stderr.strip()}")
                found.update(f"{kind} {n}" for n in proc.stdout.split() if n)
        return sorted(found)

    # introspection

    def config(self, profile: str | None = None) -> dict:
        """The resolved model; with ``profile``, that profile's services too."""
        args = ["config", "--format", "json"]
        if profile is not None:
            args = ["--profile", profile, *args]
        proc = self.compose(*args, check=True, timeout_s=120)
        return json.loads(proc.stdout)

    def tool_services(self) -> frozenset[str]:
        """The services only the tools profile has (Task 8.2)."""
        return frozenset(self.config(TOOLS_PROFILE)["services"]) - frozenset(
            self.config()["services"])

    def upgrade_services(self) -> frozenset[str]:
        """The services only the upgrade profile has (Task 8.1)."""
        return frozenset(self.config(UPGRADE_PROFILE)["services"]) - frozenset(
            self.config()["services"])

    def ps(self) -> list[dict]:
        proc = self.compose("ps", "-a", "--format", "json", check=True, timeout_s=120)
        return parse_ps_json(proc.stdout)

    def ps_text(self) -> str:
        proc = self.compose("ps", "-a", timeout_s=120)
        return (proc.stdout + proc.stderr).strip()

    def logs(self, service: str | None = None) -> str:
        args = ["logs", "--no-color", "--no-log-prefix"]
        if service is not None:
            self._check_service(service)
            args.append(service)
        proc = self.compose(*args, check=True, timeout_s=120)
        return proc.stdout + proc.stderr

    # running commands

    def exec(self, container: str, cmd: list[str], user: str | None = None,
             timeout_s: float = 300, stdin: str | None = None) -> subprocess.CompletedProcess:
        """Run ``cmd`` in the running container of compose service ``container``."""
        self._check_service(container)
        args = ["exec", "-T"]
        if user is not None:
            args += ["-u", user]
        return self.compose(*args, container, *cmd, timeout_s=timeout_s, stdin=stdin)

    def run(self, service: str, cmd: list[str], user: str | None = None,
            entrypoint: str | None = None, timeout_s: float = 300,
            stdin: str | None = None, aliases: bool = False) -> subprocess.CompletedProcess:
        """Run ``cmd`` in a new, removed-after container of ``service`` (no dependencies).
        ``stdin`` is fed to it, as for ``compose`` (seeding a value without an argv).

        ``aliases``: the container holds the service's name on its networks
        (``--use-aliases``), as the container ``up`` starts does. Without it, `compose run`
        gives none, so a gateway that admits a peer by its compose name (egress's
        BP_GATEWAY_ALLOW lists claude-install) cannot resolve it and closes the connection."""
        self._check_service(service)
        args = ["run", "--rm", "--no-deps", "-T"]
        if user is not None:
            args += ["-u", user]
        if entrypoint is not None:
            args += ["--entrypoint", entrypoint]
        if aliases:
            args.append("--use-aliases")
        return self.compose(*args, service, *cmd, timeout_s=timeout_s, stdin=stdin)

    def tool(self, service: str, *args: str, env: dict[str, str] | None = None,
             stdin: bytes | None = None,
             timeout_s: float = DOCKER_TIMEOUT_S) -> subprocess.CompletedProcess:
        """Run one service of the tools profile as the owner does (``tool_args``) and
        return the finished process; stdout and stderr are bytes (``archive get`` writes an
        archive to stdout). ``env`` adds variables to compose's environment
        (BP_RESTORE_FILE); ``stdin`` is fed to the tool (``archive put``)."""
        self._tools_used = True
        feed = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
        argv = tool_args(service, args)

        def attempt() -> subprocess.CompletedProcess:
            return subprocess.run([*self.base_cmd(), *argv], cwd=self.root,
                                  env={**self.env, **(env or {})}, capture_output=True,
                                  timeout=timeout_s, **feed)

        # m4net: `--profile tools run ...` creates the project's networks when the stack was
        # never up (a restore into a fresh install), so it is addressed as compose's run is.
        return self._addressed(argv[argv.index("--profile") + 2], attempt)

    def read_volume(self, volume: str, user: str, script: str,
                    timeout_s: float = 300) -> str:
        """What the Python ``script`` prints with the stack's ``volume`` read-only at
        /mnt/volume, run as ``user`` in a throwaway init container (``volume_read_command``)."""
        cmd = volume_read_command(self.project, self.env["BP_INIT_IMAGE"], volume, user, script)
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout_s)
        if proc.returncode != 0:
            raise HarnessError(f"reading the volume {volume} as {user} exited "
                               f"{proc.returncode}: {proc.stderr[-2000:]}")
        return proc.stdout

    def seed(self, volume: str, script: str, data: bytes | None = None,
             timeout_s: float = 300) -> subprocess.CompletedProcess:
        """Write one of the stack's volumes (``SEED_VOLUMES``) through a throwaway init
        container (``seed_command``). The volume must already exist, made by ``up`` with
        the project's labels: a volume ``docker run`` made on its own would escape
        ``down -v``."""
        name = f"{self.project}_{volume}"
        found = subprocess.run(["docker", "volume", "ls", "-q", "--filter",
                                f"label={PROJECT_LABEL}={self.project}"],
                               capture_output=True, text=True, timeout=60)
        if name not in found.stdout.split():
            raise HarnessError(f"{name} does not exist yet: start the stack before seeding it")
        cmd = seed_command(self.project, self.env["BP_INIT_IMAGE"], script, volume=volume)
        proc = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout_s)
        if proc.returncode != 0:
            raise HarnessError(f"seeding {SEED_VOLUMES[volume][0]} exited {proc.returncode}: "
                               f"{proc.stderr.decode('utf-8', 'replace')[-2000:]}")
        return proc

    def seed_work(self, script: str, data: bytes | None = None,
                  timeout_s: float = 300) -> subprocess.CompletedProcess:
        """``seed("work", ...)``: the stack's /work (Task 1.8)."""
        return self.seed("work", script, data, timeout_s)

    # the front door

    def front(self) -> tuple[str, int]:
        if self._front is None:
            proc = self.compose("port", FRONT_SERVICE, str(FRONT_PORT), check=True, timeout_s=60)
            self._front = parse_port_output(proc.stdout)
        return self._front

    def http(self, path: str, timeout_s: float = 10, session: bool = True) -> tuple[int, str]:
        """GET ``path`` on the front door; returns ``(status, body)`` for any HTTP status."""
        return self.request("GET", path, timeout_s=timeout_s, session=session)

    def request(self, method: str, path: str, headers: dict[str, str] | None = None,
                body: bytes | None = None, timeout_s: float = 10,
                session: bool = True) -> tuple[int, str]:
        """Send ``method path`` to the front door; returns ``(status, body)`` for any status.

        Header values (tokens) never appear in an error message: only the method
        and URL do.
        """
        status, _, text = self.fetch(method, path, headers, body, timeout_s, session)
        return status, text

    def _with_session(self, headers: dict[str, str] | None, session: bool) -> dict[str, str]:
        """``headers`` plus the stack's session cookie (Task 3.2), when there is one, the
        caller wants it and sends no Cookie of its own."""
        out = dict(headers or {})
        if session and self.session and not any(k.lower() == "cookie" for k in out):
            out["Cookie"] = f"{SESSION_COOKIE}={self.session}"
        return out

    def fetch(self, method: str, path: str, headers: dict[str, str] | None = None,
              body: bytes | None = None, timeout_s: float = 10,
              session: bool = True) -> tuple[int, list[tuple[str, str]], str]:
        """Like ``request``, and also returns the response headers, in order. A redirect
        is returned as it is (its status and its Location header), not followed. The
        session cookie of ``login`` is sent by default; ``session=False`` sends none."""
        if method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            raise ValueError(f"unsupported method {method!r}")
        host, port = self.front()
        url = front_url(host, port, path)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        req = urllib.request.Request(url, data=body, method=method,
                                     headers=self._with_session(headers, session))
        try:
            with opener.open(req, timeout=timeout_s) as resp:
                return (resp.status, list(resp.headers.items()),
                        resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            return (exc.code, list(exc.headers.items()),
                    exc.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise HarnessError(f"{method} {url} failed: {reason}") from exc

    def raw(self, method: str, target: str, headers: dict[str, str] | None = None,
            timeout_s: float = 10, session: bool = False,
            body: bytes | None = None) -> tuple[int, dict[str, str], str]:
        """One request to the front door with the request target exactly as written
        (``//system``, ``/%2Fsystem``, ``/static/../system``: ``fetch`` refuses or tidies
        some of these) and, when ``headers`` names one, the test's own Host. Returns
        ``(status, headers by lower-case name, body)``; nothing is followed. No session
        cookie is sent unless ``session`` is true: these are the gate's own tests."""
        if not target.startswith("/") or any(c in target for c in " \r\n"):
            raise ValueError(f"not a request target: {target!r}")
        host, port = self.front()
        conn = http.client.HTTPConnection(host, port, timeout=timeout_s)
        try:
            conn.request(method, target, body=body, headers=self._with_session(headers, session))
            resp = conn.getresponse()
            return (resp.status, {k.lower(): v for k, v in resp.getheaders()},
                    resp.read().decode("utf-8", "replace"))
        except (http.client.HTTPException, OSError) as exc:
            raise HarnessError(f"{method} {target} on the front door failed: {exc}") from exc
        finally:
            conn.close()

    def complete_setup(self) -> None:
        """Make setup complete (Task 3.1): write this stack's admin (``new_admin``, made on
        the first call) as the home app's admin record into bphome-data, through a seed
        container running as the app's uid. The bytes are the app's own serialiser's,
        checked with its own parser, and go in on stdin, never in an argv. The stack must
        be up (the volume exists); a record already there is kept."""
        if self.admin is None:
            self.admin = new_admin()
        data = self.admin.record.to_json()
        if parse_admin(data) != self.admin.record:
            raise HarnessError("the test admin record does not read back as written")
        self.seed("bphome-data", SEED_ADMIN, data)

    def origin(self) -> str:
        """The front door's origin as a browser on this host names it (the Origin header
        of a form post)."""
        host, port = self.front()
        return front_url(host, port, "/")[:-1]

    def form(self, path: str, timeout_s: float = 10) -> tuple[str, str]:
        """GET a page with a form, without a session: (its bp_csrf cookie, its token)."""
        status, headers, page = self.fetch("GET", path, timeout_s=timeout_s, session=False)
        cookie, token = cookie_from(headers, CSRF_COOKIE), _CSRF_FIELD.search(page)
        if status != 200 or cookie is None or token is None:
            raise HarnessError(f"GET {path} gave no form (HTTP {status}): {page.strip()[:300]}")
        return cookie, token.group(1)

    def post_form(self, path: str, fields: dict[str, str], cookie: str | None,
                  headers: dict[str, str] | None = None, timeout_s: float = 30,
                  ) -> tuple[int, list[tuple[str, str]], str]:
        """POST a URL-encoded form to the front door as a browser on this origin would:
        Origin, Content-Type and the Cookie header ``cookie``. ``headers`` override."""
        sent = {"Content-Type": FORM_TYPE, "Origin": self.origin()}
        if cookie is not None:
            sent["Cookie"] = cookie
        sent.update(headers or {})
        return self.fetch("POST", path, sent, urllib.parse.urlencode(fields).encode(),
                          timeout_s, session=False)

    def setup_step1(self, password: str, address: str = OLLAMA_STUB_URL, again: str | None = None,
                    timeout_s: float = 60) -> tuple[int, str, str, str]:
        """Post step 1 of the real setup form from a new form: (status, page, the bp_csrf
        cookie, the token). On success the page is step 2 and holds the new key."""
        cookie, token = self.form("/setup")
        status, _headers, page = self.post_form(
            "/setup", step_1_fields(token, password, address, again),
            f"{CSRF_COOKIE}={cookie}", timeout_s=timeout_s)
        return status, page, cookie, token

    def setup_step2(self, cookie: str, token: str, code: str, timeout_s: float = 30,
                    judge: str = "") -> tuple[int, list[tuple[str, str]], str]:
        """Post step 2: the code and the judge select ("" is no judge model; Marc's ruling,
        2026-11-20: a name of the Ollama's own list, or none)."""
        return self.post_form("/setup", step_2_fields(token, code, judge),
                              f"{CSRF_COOKIE}={cookie}", timeout_s=timeout_s)

    @staticmethod
    def key_on(page: str) -> str | None:
        """The new TOTP key on a step-2 page, without its spaces, or None."""
        found = _KEY_ON_PAGE.search(page)
        return found.group(1).replace(" ", "") if found else None

    def setup_through_form(self, address: str = OLLAMA_STUB_URL, judge: str = "") -> str:
        """Set the stack up through the real form (Task 3.3), against the stub Ollama of
        compose.ollama-stub.yaml: a random password, the key read off the step-2 page, a
        code computed here, and ``judge`` as the judge model ("" for none). Keeps the admin
        (the record as the app wrote it, read back from
        its volume) and the session the form gave. Returns the step-2 page. A failure's
        message holds the status and the page's own sentence, never the password, the key
        or the code."""
        password = secrets.token_urlsafe(18)
        status, page, cookie, token = self.setup_step1(password, address)
        key = self.key_on(page)
        if status != 200 or key is None:
            said = _SAID.search(page)
            raise HarnessError(f"step 1 of setup answered HTTP {status}: "
                               f"{(said.group(1) or said.group(2)) if said else 'no sentence'}")
        status, headers, answer = self.setup_step2(cookie, token, self.next_code(key),
                                                   judge=judge)
        value = cookie_from(headers, SESSION_COOKIE)
        if status != 303 or dict(headers).get("Location") != "/" or not value:
            said = _SAID.search(answer)
            raise HarnessError(f"step 2 of setup answered HTTP {status}: "
                               f"{(said.group(1) or said.group(2)) if said else 'no sentence'}")
        proc = self.exec("bphome", ["cat", f"/data/bphome/{ADMIN_FILE}"])
        if proc.returncode != 0:
            raise HarnessError(f"the admin record cannot be read back: {proc.stderr.strip()}")
        record = parse_admin(proc.stdout.encode())
        if record.totp_secret != key:
            raise HarnessError("the admin record does not hold the key the form showed")
        self.admin = StackAdmin(record, password)
        self.session = value
        return page

    def next_code(self, key: str | None = None) -> str:
        """A code of the admin's TOTP key that was not used by this stack yet: for the
        current step, or the one after it (the app accepts one step either way). When the
        next unused step is further ahead than that, this waits for the clock."""
        key = key if key is not None else self._admin().record.totp_secret
        step = max(int(time.time() // 30), self._last_step + 1)
        while step > int(time.time() // 30) + 1:
            time.sleep(1)
        self._last_step = step
        return totp_code(key, step)

    def _admin(self) -> StackAdmin:
        if self.admin is None:
            raise HarnessError("the stack has no admin yet: complete_setup() comes first")
        return self.admin

    def login(self, timeout_s: float = 30) -> str:
        """Sign in through the real POST /login (Task 3.2): the admin's password and a code
        computed here. Returns the session cookie's value and keeps it: ``http``,
        ``request`` and ``fetch`` send it from now on. The message of a failure holds the
        status and the page's own sentence, never the password or the code."""
        admin = self._admin()
        cookie, token = self.form("/login")
        status, headers, page = self.post_form(
            "/login", {"csrf": token, "password": admin.password, "code": self.next_code()},
            f"{CSRF_COOKIE}={cookie}", timeout_s=timeout_s)
        value = cookie_from(headers, SESSION_COOKIE)
        if status != 303 or dict(headers).get("Location") != "/" or not value:
            said = re.search(r'role="alert">([^<]*)<|<strong>([^<]*)</strong>', page)
            raise HarnessError(f"sign-in answered HTTP {status}: "
                               f"{(said.group(1) or said.group(2)) if said else 'no sentence'}")
        self.session = value
        return value

    def wait_healthy(self, timeout_s: float = 300, interval_s: float = 2,
                     setup: bool = True) -> None:
        """Poll until ``GET /healthz`` returns 200 and Docker reports the whole stack up (M4
        slice S9: in a test stack without Claude Code, until /healthz names the terminal alone
        and its gateway reports it amber "not installed": expected_amber, healthz_problem);
        then, unless ``setup`` is false, complete setup, sign in and wait until ``GET /``
        is 200 with the session.

        /healthz is the whole stack's answer from the home app's collector (plan
        Revision 6, call 9), but Docker marks a container healthy only after its
        own first health check, so both are waited for:
        every long-running service running (and healthy when it has a check),
        every one-shot exited 0. Raises with evidence on timeout.

        Task 3.1: the home app serves its pages only once setup is complete, so a test
        that reads a page needs an admin record; ``complete_setup`` writes one after the
        stack is healthy (first start is then done), and ``/`` answering 200 shows the
        gate has opened. Task 3.2: a page also needs a session, so ``login`` signs in
        through the real form and every later ``http``/``request``/``fetch`` carries the
        cookie. A test about the gate itself passes ``setup=False``. The home
        app's own light is amber during its first collector round (about 10 s), so
        /healthz is not 200 right after start: the poll allows for it, as before.
        """
        deadline = time.monotonic() + self.patience(timeout_s)
        last = "no attempt"
        config = self.config()
        tools = self.tool_services() if self._tools_used else frozenset()
        if self._upgrade_used:
            # Task 8.1: the upgrade command leaves its exited one-shots, as a tool does.
            tools = tools | self.upgrade_services()
        while True:
            try:
                status, body = self.http("/healthz")
                wrong = healthz_problem(config, status, body)
                if wrong is None:
                    problems = (stack_problems(config, self.ps(), tools)
                                + self.amber_problems(config))
                    if not problems:
                        break
                    last = f"/healthz {status}, but: " + "; ".join(problems)
                else:
                    last = wrong
            except HarnessError as exc:
                self._front = None
                last = str(exc)
            if time.monotonic() >= deadline:
                raise HarnessError(f"/healthz did not return 200 within {timeout_s}s; "
                                   f"last result: {last}\n--- docker compose ps -a\n{self.ps_text()}")
            time.sleep(interval_s)
        if not setup:
            return
        self.complete_setup()
        self.login()
        while True:
            try:
                status, body = self.http("/")
                if status == 200:
                    return
                last = f"GET / answered HTTP {status}: {body.strip()[:300]}"
            except HarnessError as exc:
                self._front = None
                last = str(exc)
            if time.monotonic() >= deadline:
                raise HarnessError(f"GET / did not return 200 within {timeout_s}s of setup; "
                                   f"last result: {last}\n--- docker compose ps -a\n{self.ps_text()}")
            time.sleep(interval_s)

    def amber_problems(self, config: dict) -> list[str]:
        """Each light amber by design (expected_amber) as its own gateway reports it: amber,
        with the expected reason. Asked from bphome's container, which reads it for the page."""
        problems = []
        for service, reason in expected_amber(config).items():
            proc = self.exec("bphome", ["python3", "-I", "-c", WORKSPACE_VERDICT], timeout_s=60)
            try:
                entry = json.loads(proc.stdout)["services"][0]
            except (ValueError, KeyError, IndexError, TypeError):
                problems.append(f"{service}: no gateway verdict ({proc.stdout.strip()[:200]!r})")
                continue
            if entry.get("state") != "amber" or not str(entry.get("reason", "")).startswith(reason):
                problems.append(f"{service}: {entry.get('state')}: {str(entry.get('reason'))[:200]} "
                                f"(expected amber: {reason}...)")
        return problems

    def wait_exited(self, service: str, timeout_s: float = 300, interval_s: float = 2) -> int:
        """Wait until every container of ``service`` has exited; return the highest exit code."""
        self._check_service(service)
        deadline = time.monotonic() + timeout_s
        while True:
            rows = [r for r in self.ps() if r.get("Service") == service]
            if rows and all(r.get("State") == "exited" for r in rows):
                return max(int(r.get("ExitCode", -1)) for r in rows)
            if time.monotonic() >= deadline:
                raise HarnessError(f"{service} did not exit within {timeout_s}s\n"
                                   f"--- docker compose ps -a\n{self.ps_text()}")
            time.sleep(interval_s)
