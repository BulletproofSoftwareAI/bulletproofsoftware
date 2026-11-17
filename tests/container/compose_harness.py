"""Compose test harness for the ``bulletproofsoftware`` stack.

Each test stack is its own compose project, ``bp-test-<12 hex>``, started from
the repo root with ``compose.yaml`` plus ``compose.test.yaml`` and the own images
``dev.env`` names (the locally built ``:dev`` images). The pure helpers at the top of this module
have offline unit tests in ``tests/unit/test_compose_harness.py``; ``Stack``
drives the real ``docker compose`` CLI.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
# The home app's own serialiser of the admin record (complete_setup): the record a test
# seeds is written by the code that reads it, so the two cannot drift.
sys.path.insert(0, str(REPO_ROOT / "home"))
from bphome.store import ADMIN_FILE, ADMIN_MODE, AdminRecord, parse_admin  # noqa: E402

COMPOSE_FILES: tuple[str, ...] = ("compose.yaml", "compose.test.yaml")
PROJECT_PREFIX = "bp-test-"
PROJECT_RE = re.compile(r"^bp-test-[0-9a-f]{12}$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
FRONT_SERVICE = "front"
FRONT_PORT = 8080
DEV_ENV_FILE = "dev.env"
OWN_IMAGE_VARS = ("BP_INIT_IMAGE", "BP_PYTHON_SERVICES_IMAGE", "BP_WORKSPACE_IMAGE",
                  "BP_FRONT_IMAGE")
_ENV_LINE_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=(\S+)$")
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
# The admin record a test stack is set up with (Task 3.1). Sign-in arrives with Task 3.2:
# until then no test signs in, so the password field is a well-formed argon2id string that
# is the hash of no password (salt and hash of zero bytes), and the TOTP key is 20 zero
# bytes in base32. Neither is a credential of anything.
TEST_ADMIN = AdminRecord(
    admin_id="bp-test-admin-00000000", created="2026-11-17T00:00:00Z",
    password_hash="$argon2id$v=19$m=65536,t=3,p=4$" + "A" * 22 + "$" + "A" * 43,
    totp_secret="A" * 32)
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
    "bphome": "/opt/bp/bphome/venv/bin/python3 -I /opt/bp/libexec/bphome-serve",
}
SERVICE_SIGNALS = ("STOP", "CONT", "KILL", "TERM")


class HarnessError(AssertionError):
    """The stack did not behave as a test expects; the message carries the evidence."""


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


def stack_problems(config: dict, ps_rows: list[dict]) -> list[str]:
    """List every way the running stack differs from "all services up".

    Long-running services must be ``running`` and, when they have a health check,
    ``healthy``. One-shot services must have exited with code 0.
    """
    services = sorted(config.get("services", {}))
    if not services:
        return ["the compose config defines no services"]
    one_shot = one_shot_services(config)
    by_service: dict[str, list[dict]] = {}
    for row in ps_rows:
        by_service.setdefault(str(row.get("Service", "")), []).append(row)
    problems: list[str] = []
    for svc in services:
        rows = by_service.get(svc, [])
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
            elif health not in ("", "healthy"):
                problems.append(f"{name}: health {health}, expected healthy")
    for svc in sorted(set(by_service) - set(services)):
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
    """Parse ``dev.env``: exactly the four own-image variables, each ``name:tag``.

    A digest, or a missing, extra or repeated variable, is refused: the harness
    starts the images a local build produced, and nothing else.
    """
    found: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _ENV_LINE_RE.match(line)
        if not match:
            raise HarnessError(f"dev.env: not a KEY=value line: {raw!r}")
        key, value = match.groups()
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


def compose_env(base: dict[str, str], tag: str | None, project: str) -> dict[str, str]:
    """Environment for every compose call.

    The four own-image variables are always set: to ``dev.env``'s reference with
    its tag replaced by ``tag`` when one is given, else to the caller's own value,
    else to ``dev.env``'s reference. Compose overrides are removed, and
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
    env["BP_NAME_PREFIX"] = project
    return env


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx answer is returned to the test, never followed: the gate's redirects (Task 3.1)
    are what the tests assert, status and Location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# --- the stack ---------------------------------------------------------------


class Stack:
    """One compose project of the stack under test."""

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

    # command plumbing

    def base_cmd(self) -> list[str]:
        cmd = ["docker", "compose", "-p", self.project]
        for f in self.files:
            cmd += ["-f", str(f)]
        return cmd

    def compose(self, *args: str, timeout_s: float = DOCKER_TIMEOUT_S,
                check: bool = False, stdin: str | None = None) -> subprocess.CompletedProcess:
        """Run ``docker compose`` for this project. ``stdin`` is fed to the command (None:
        no input), so a test hands a value to a process without putting it in an argv."""
        proc = subprocess.run([*self.base_cmd(), *args], cwd=self.root, env=self.env,
                              input=stdin, capture_output=True, text=True, timeout=timeout_s)
        if check and proc.returncode != 0:
            raise HarnessError(f"`docker compose {' '.join(args[:3])}` exited "
                               f"{proc.returncode}:\n{proc.stderr.strip()}")
        return proc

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

    def down(self) -> subprocess.CompletedProcess:
        self._front = None
        return self.compose("down", "-v", "--remove-orphans")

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

    def config(self) -> dict:
        proc = self.compose("config", "--format", "json", check=True, timeout_s=120)
        return json.loads(proc.stdout)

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
            stdin: str | None = None) -> subprocess.CompletedProcess:
        """Run ``cmd`` in a new, removed-after container of ``service`` (no dependencies).
        ``stdin`` is fed to it, as for ``compose`` (seeding a value without an argv)."""
        self._check_service(service)
        args = ["run", "--rm", "--no-deps", "-T"]
        if user is not None:
            args += ["-u", user]
        if entrypoint is not None:
            args += ["--entrypoint", entrypoint]
        return self.compose(*args, service, *cmd, timeout_s=timeout_s, stdin=stdin)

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

    def http(self, path: str, timeout_s: float = 10) -> tuple[int, str]:
        """GET ``path`` on the front door; returns ``(status, body)`` for any HTTP status."""
        return self.request("GET", path, timeout_s=timeout_s)

    def request(self, method: str, path: str, headers: dict[str, str] | None = None,
                body: bytes | None = None, timeout_s: float = 10) -> tuple[int, str]:
        """Send ``method path`` to the front door; returns ``(status, body)`` for any status.

        Header values (tokens) never appear in an error message: only the method
        and URL do.
        """
        status, _, text = self.fetch(method, path, headers, body, timeout_s)
        return status, text

    def fetch(self, method: str, path: str, headers: dict[str, str] | None = None,
              body: bytes | None = None,
              timeout_s: float = 10) -> tuple[int, list[tuple[str, str]], str]:
        """Like ``request``, and also returns the response headers, in order. A redirect
        is returned as it is (its status and its Location header), not followed."""
        if method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            raise ValueError(f"unsupported method {method!r}")
        host, port = self.front()
        url = front_url(host, port, path)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        req = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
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
            timeout_s: float = 10) -> tuple[int, dict[str, str], str]:
        """One request to the front door with the request target exactly as written
        (``//system``, ``/%2Fsystem``, ``/static/../system``: ``fetch`` refuses or tidies
        some of these) and, when ``headers`` names one, the test's own Host. Returns
        ``(status, headers by lower-case name, body)``; nothing is followed."""
        if not target.startswith("/") or any(c in target for c in " \r\n"):
            raise ValueError(f"not a request target: {target!r}")
        host, port = self.front()
        conn = http.client.HTTPConnection(host, port, timeout=timeout_s)
        try:
            conn.request(method, target, headers=dict(headers or {}))
            resp = conn.getresponse()
            return (resp.status, {k.lower(): v for k, v in resp.getheaders()},
                    resp.read().decode("utf-8", "replace"))
        except (http.client.HTTPException, OSError) as exc:
            raise HarnessError(f"{method} {target} on the front door failed: {exc}") from exc
        finally:
            conn.close()

    def complete_setup(self) -> None:
        """Make setup complete (Task 3.1): write ``TEST_ADMIN`` as the home app's admin
        record into bphome-data, through a seed container running as the app's uid. The
        bytes are the app's own serialiser's, checked with its own parser, and go in on
        stdin. The stack must be up (the volume exists); a record already there is kept."""
        data = TEST_ADMIN.to_json()
        if parse_admin(data) != TEST_ADMIN:
            raise HarnessError("the test admin record does not read back as written")
        self.seed("bphome-data", SEED_ADMIN, data)

    def wait_healthy(self, timeout_s: float = 300, interval_s: float = 2,
                     setup: bool = True) -> None:
        """Poll until ``GET /healthz`` returns 200 and Docker reports the whole stack up;
        then, unless ``setup`` is false, complete setup and wait until ``GET /`` is 200.

        /healthz is the whole stack's answer from the home app's collector (plan
        Revision 6, call 9), but Docker marks a container healthy only after its
        own first health check, so both are waited for:
        every long-running service running (and healthy when it has a check),
        every one-shot exited 0. Raises with evidence on timeout.

        Task 3.1: the home app serves its pages only once setup is complete, so a test
        that reads a page needs an admin record; ``complete_setup`` writes one after the
        stack is healthy (first start is then done), and ``/`` answering 200 shows the
        gate has opened. A test about the gate itself passes ``setup=False``. The home
        app's own light is amber during its first collector round (about 10 s), so
        /healthz is not 200 right after start: the poll allows for it, as before.
        """
        deadline = time.monotonic() + timeout_s
        last = "no attempt"
        config = self.config()
        while True:
            try:
                status, body = self.http("/healthz")
                if status == 200:
                    problems = stack_problems(config, self.ps())
                    if not problems:
                        break
                    last = "/healthz 200, but: " + "; ".join(problems)
                else:
                    last = f"HTTP {status}: {body.strip()[:300]}"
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
