#!/usr/bin/env python3
"""Measure the stack: per-image size and cold build time, start to ready, idle RAM per container.

Usage:
  measure.py [--json FILE] [--markdown FILE] [--samples N] [--interval S]
             [--ready-timeout S] [--build-timeout S] [--max-load L] [--allow-dirty]

docs/plan.md Task 1.6, as Revisions 2 to 5 change it: numbers per image, each
architecture measured on its own hardware, emulated numbers labelled as emulated.
Revision 8 (one container per service) re-runs it per container: a role image
(init, python-services, workspace, front) is built once, through the one compose
service that carries its build: key, and every container of it is measured on
its own idle RAM row, against the 8 GB target.
The stack is the one compose.yaml plus compose.test.yaml define, with the own
images dev.env names, run from the repo root. In order:

1. Preflight (creates nothing): docker answers; the working tree is clean (or
   --allow-dirty, which is recorded); every component staged under
   .build/components is at its components.lock commit with every path its
   build/components/NAME.files lists; the vendor store images are already
   present (this script never pulls: docker compose --env-file dev.env pull
   postgres qdrant valkey markdown-for-agents); no image already carries this run's tag.
2. Cold build of each own role image (init, python-services, workspace, front), one at a
   time, through its builder service (python-services through event-router):
   `docker compose build --no-cache SERVICE`, timed, tagged measure-<12 hex>,
   never :dev, so the developer's images are not replaced. --no-cache reuses no
   earlier layer. It does not re-download a base image that is already in the
   local image store; whether each base was present is recorded per build. The
   1-minute load is recorded at each build's start, and a build is refused at or
   above --max-load.
3. Size (`docker image inspect --format '{{.Size}}'`) and architecture of the
   own images and of the vendor store images.
4. Start to ready: from `docker compose up -d` until the container harness's
   own rule passes (tests/container/compose_harness.py, Stack.wait_healthy:
   GET /healthz answers 200 AND every long-running service is running, healthy
   when it has a check, and every one-shot exited 0). An open port is never
   taken as ready. The front door gets a random loopback port from
   compose.test.yaml; the project is bp-measure-<12 hex>.
5. Idle RAM: --samples readings of `docker stats --no-stream`, --interval
   seconds apart, per container (with the image it runs) and in total, reported
   as median and max, with the total set against the 8 GB target (8 x 10^9
   bytes). The readiness rule is checked again after the last reading.
6. Cleanup, on success, on failure and on SIGINT or SIGTERM: `docker compose
   down -v --remove-orphans` for the project, a check that no container, volume
   or network with the project's name or label is left, and `docker image rm`
   of the measure-<12 hex> images this run built. Nothing else is removed.

Every image row and every stack number says "native" or "emulated". It is
native only when the image's architecture, the Docker server's and the host's
(uname -m) are the same; otherwise it is emulated, with the reason. An unknown
architecture is refused rather than labelled.

Output: the JSON record to --json (default "-", stdout) and the Markdown tables
to --markdown when given. Neither holds a path, a host name or a user name.

Exit codes: 0 measured and cleaned up; 1 a measurement step failed (cleanup
still ran); 2 usage or preflight error (nothing was created); 3 cleanup failed
or left something behind (each item is listed); 130 interrupted (cleanup ran).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import signal
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO_ROOT / "tests" / "container"))
import compose_harness as ch  # noqa: E402
import fetch_components as fc  # noqa: E402
import stage_component as sc  # noqa: E402

PROJECT_PREFIX = "bp-measure-"
PROJECT_RE = re.compile(r"^bp-measure-[0-9a-f]{12}$")
TAG_PREFIX = "measure-"
TAG_RE = re.compile(r"^measure-[0-9a-f]{12}$")
# The own role images in build order, and the compose variable that names each one.
# Plan Revision 8: several containers can run one role image; exactly one of them
# (the builder) carries the build: key, so each role is built once.
OWN_ROLES = ("init", "python-services", "node-services", "workspace", "front")
OWN_IMAGE_VAR = {"init": "BP_INIT_IMAGE", "python-services": "BP_PYTHON_SERVICES_IMAGE",
                 "node-services": "BP_NODE_SERVICES_IMAGE",
                 "workspace": "BP_WORKSPACE_IMAGE", "front": "BP_FRONT_IMAGE"}
# The memory target the idle total is set against (plan Revision 8, call 8): 8 GB,
# read as 8 x 10^9 bytes (7629.4 MiB).
TARGET_BYTES = 8 * 10 ** 9
ARCH_ALIASES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
ADDRESS_POOL_ERROR = "all predefined address pools have been fully subnetted"
NO_SUCH_IMAGE = "no such image"
STAGED_DIR = REPO_ROOT / ".build" / "components"
LOCK_FILE = REPO_ROOT / "components.lock"

DEFAULT_SAMPLES = 5
DEFAULT_INTERVAL_S = 3.0
DEFAULT_READY_TIMEOUT_S = 300.0
DEFAULT_BUILD_TIMEOUT_S = 3600.0
DEFAULT_MAX_LOAD = 40.0
READY_POLL_S = 0.5
DOCKER_QUERY_TIMEOUT_S = 120

# docker stats prints memory in binary units (go-units BytesSize); the decimal
# units (HumanSize) are accepted too, so a CLI that switches is still read right.
_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4,
          "kB": 1000, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}
_MEM_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)$")
_FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.I | re.M)
_CACHE_MOUNT_RE = re.compile(r"--mount=\S*type=cache")
_INSPECT_FORMAT = "{{.Size}}\t{{.Architecture}}\t{{.Os}}\t{{.Id}}"


class PreflightError(Exception):
    """The measurement cannot start; nothing was created (exit 2)."""


class MeasureError(Exception):
    """A measurement step failed (exit 1); cleanup still runs."""


class Interrupted(Exception):
    """SIGTERM arrived; raised so that cleanup runs (exit 130)."""


# --- pure helpers ------------------------------------------------------------


def new_ids(hex_id: str | None = None) -> tuple[str, str]:
    """Return ``(bp-measure-<hex>, measure-<hex>)``, random unless ``hex_id`` is given."""
    value = uuid.uuid4().hex[:12] if hex_id is None else hex_id
    project, tag = f"{PROJECT_PREFIX}{value}", f"{TAG_PREFIX}{value}"
    if not PROJECT_RE.match(project) or not TAG_RE.match(tag):
        raise ValueError(f"id must be 12 lowercase hex characters, got {value!r}")
    return project, tag


def normalize_arch(value: str) -> str:
    """``uname -m`` or Docker's architecture name as ``amd64`` or ``arm64``."""
    key = str(value).strip().lower()
    if key not in ARCH_ALIASES:
        raise MeasureError(f"unknown architecture {value!r}: cannot tell native from emulated")
    return ARCH_ALIASES[key]


def execution_mode(image_arch: str, host_arch: str, server_arch: str) -> tuple[str, str]:
    """``("native" | "emulated", reason)`` for an image built or run on this machine.

    Native only when the image, the Docker server and the host are one
    architecture. A Docker server of another architecture than the host (a VM
    under emulation) makes everything it runs emulated.
    """
    image, host, server = (normalize_arch(a) for a in (image_arch, host_arch, server_arch))
    if server != host:
        return "emulated", f"the Docker server is {server} on a {host} host"
    if image != host:
        return "emulated", f"the image is {image} on a {host} host"
    return "native", f"image, Docker server and host are all {host}"


def overall_mode(modes: list[str]) -> str:
    """``native`` only when every mode is native (an empty list is not native)."""
    return "native" if modes and all(m == "native" for m in modes) else "emulated"


def parse_size(text: str) -> int:
    """``docker image inspect --format '{{.Size}}'`` output as an int."""
    value = text.strip()
    if not re.fullmatch(r"[0-9]+", value):
        raise MeasureError(f"unexpected image size {value!r}")
    return int(value)


def parse_inspect(text: str) -> dict:
    """One line of ``_INSPECT_FORMAT`` output."""
    parts = text.strip().split("\t")
    if len(parts) != 4 or not all(parts):
        raise MeasureError(f"unexpected `docker image inspect` output {text.strip()!r}")
    return {"size_bytes": parse_size(parts[0]), "architecture": parts[1], "os": parts[2],
            "id": parts[3]}


def parse_mem(text: str) -> int:
    """A ``docker stats`` memory figure (``453.5MiB``, ``0B``, ``1.2GB``) in bytes."""
    match = _MEM_RE.match(text.strip())
    if not match or match.group(2) not in _UNITS:
        raise MeasureError(f"unexpected memory figure {text.strip()!r}")
    return round(float(match.group(1)) * _UNITS[match.group(2)])


def parse_stats(text: str) -> dict[str, int]:
    """``docker stats --no-stream --format '{{json .}}'``: container name -> bytes in use."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            raise MeasureError(f"`docker stats` line is not JSON: {line[:200]!r}") from None
        name = row.get("Name") if isinstance(row, dict) else None
        usage = row.get("MemUsage") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name or not isinstance(usage, str):
            raise MeasureError(f"`docker stats` line has no Name or MemUsage: {line[:200]!r}")
        used, sep, _limit = usage.partition(" / ")
        if not sep:
            raise MeasureError(f"unexpected MemUsage {usage!r} for {name}")
        if name in out:
            raise MeasureError(f"`docker stats` listed {name} twice")
        out[name] = parse_mem(used)
    return out


def summarize_ram(samples: list[dict[str, int]], expected: list[str]) -> dict:
    """Median and max per container and of the per-sample total.

    Every sample must list exactly the expected containers: one that vanished
    or appeared while sampling means the stack was not idle.
    """
    if not samples:
        raise MeasureError("no RAM sample was taken")
    want = sorted(expected)
    for number, sample in enumerate(samples, 1):
        if sorted(sample) != want:
            raise MeasureError(f"RAM sample {number} lists {sorted(sample)}, expected {want}")
    containers = {}
    for name in want:
        values = [s[name] for s in samples]
        containers[name] = {"median_bytes": round(statistics.median(values)),
                            "max_bytes": max(values)}
    totals = [sum(s.values()) for s in samples]
    return {"containers": containers,
            "total": {"median_bytes": round(statistics.median(totals)), "max_bytes": max(totals)},
            "samples_bytes": [dict(sorted(s.items())) for s in samples]}


def role_builders(services: dict, refs: dict[str, str]) -> dict[str, str]:
    """The one compose service that builds each own role image (pure).

    ``refs`` maps each role to the image reference this run gives it. A service
    with a build: key must resolve to one of those references, and each role must
    be built by exactly one service; anything else is a PreflightError.
    """
    role_of = {ref: role for role, ref in refs.items()}
    built: dict[str, list[str]] = {role: [] for role in refs}
    for svc, spec in services.items():
        if "build" not in spec:
            continue
        role = role_of.get(spec.get("image"))
        if role is None:
            raise PreflightError(f"compose builds {svc}, which is not an own image (it resolves "
                                 f"{spec.get('image')!r}; this script builds "
                                 f"{', '.join(refs.values())})")
        built[role].append(svc)
    for role, svcs in built.items():
        if not svcs:
            raise PreflightError(f"{role} is built by no service: one service running "
                                 f"{refs[role]} must carry its build: key")
        if len(svcs) > 1:
            raise PreflightError(f"{role} is built by {len(svcs)} services ({', '.join(svcs)}); "
                                 f"only the first container of a role carries build:")
    return {role: svcs[0] for role, svcs in built.items()}


def container_images(services: dict, refs: dict[str, str]) -> dict[str, str]:
    """Each compose service and the image it runs: its role for an own image, else itself."""
    role_of = {ref: role for role, ref in refs.items()}
    return {svc: role_of.get(spec.get("image"), svc) for svc, spec in services.items()}


def dockerfile_facts(text: str) -> dict:
    """Base images a Dockerfile starts from (not its own stages) and its cache mounts."""
    stages: set[str] = set()
    bases: list[str] = []
    for match in _FROM_RE.finditer(text):
        ref, alias = match.group(1), match.group(2)
        if ref not in stages and ref not in bases:
            bases.append(ref)
        if alias:
            stages.add(alias)
    return {"bases": bases, "cache_mounts": len(_CACHE_MOUNT_RE.findall(text))}


def measure_env(base: dict[str, str], tag: str, project: str) -> dict[str, str]:
    """Environment for every compose call of the measurement stack.

    As the harness's ``compose_env``: compose overrides removed, the four own
    images set from dev.env's names, ``BP_VERSION`` (every own image's build
    argument) from dev.env, ``BP_NAME_PREFIX`` set to the project. The
    tag is always this run's ``measure-<hex>``, never dev.env's own tag.
    """
    if not PROJECT_RE.match(project):
        raise ValueError(f"project must match {PROJECT_RE.pattern}, got {project!r}")
    if not TAG_RE.match(tag):
        raise ValueError(f"tag must match {TAG_RE.pattern}, got {tag!r}")
    env = {k: v for k, v in base.items() if k not in ch.COMPOSE_ENV_OVERRIDES}
    for var, ref in ch.dev_images().items():
        env[var] = f"{ref.rpartition(':')[0]}:{tag}"
    env[ch.VERSION_VAR] = ch.dev_version()
    env["BP_NAME_PREFIX"] = project
    return env


def _mb(size: int) -> str:
    return f"{size / 1000 ** 2:.1f}"


def _mib(size: int) -> str:
    return f"{size / 1024 ** 2:.1f}"


def _gib(size: int) -> str:
    return f"{size / 1024 ** 3:.1f}"


def render_markdown(result: dict) -> str:
    """The Markdown tables for one measurement record (pure)."""
    machine, docker = result["machine"]["host"], result["machine"]["docker"]
    mode = result["mode"]
    arch = normalize_arch(docker["server_arch"])
    repo = result["repo"]
    lines = [f"### {arch}, {mode}", ""]
    if mode != "native":
        reasons = sorted({img["mode_reason"] for img in result["images"]
                          if img["mode"] != "native"})
        lines += [f"> [!warning] EMULATED: {'; '.join(reasons)}. These are not native "
                  f"{arch} numbers.", ""]
    tree = "clean tree" if not repo["dirty"] else "UNCOMMITTED CHANGES PRESENT"
    lines += [f"Measured {result['measured_at']} at commit `{repo['commit']}` ({tree}) with "
              f"`{result['command']}`.", ""]
    lines += ["| Machine | |", "|---|---|",
              f"| Host architecture (`uname -m`) | {machine['architecture']} |",
              f"| Docker server architecture | {docker['server_arch']} |",
              f"| Host | {machine['system']}, {machine['cpu_model']}, {machine['cpus']} CPUs, "
              f"{_gib(machine['memory_bytes'])} GiB memory |",
              f"| Given to Docker | {docker['cpus']} CPUs, {_gib(docker['memory_bytes'])} GiB "
              f"memory |",
              f"| Docker | Engine {docker['server_version']}, Compose {docker['compose_version']}, "
              f"buildx {docker['buildx_version']}, {docker['operating_system']}, image store "
              f"{docker['storage_driver']} |", ""]
    lines += ["| Image | Kind | Architecture | Mode | Size (bytes) | Size (MB) | Cold build (s) |",
              "|---|---|---|---|---:|---:|---:|"]
    for img in result["images"]:
        build = (f"{img['cold_build_seconds']:.1f}" if img["cold_build_seconds"] is not None
                 else "not built (vendor image)")
        lines.append(f"| {img['service']} | {img['kind']} | {img['architecture']} | {img['mode']} "
                     f"| {img['size_bytes']} | {_mb(img['size_bytes'])} | {build} |")
    own = [img for img in result["images"] if img["kind"] == "own"]
    lines.append(f"| own images, total | own | | {overall_mode([i['mode'] for i in own])} "
                 f"| {sum(i['size_bytes'] for i in own)} | {_mb(sum(i['size_bytes'] for i in own))} "
                 f"| {sum(i['cold_build_seconds'] for i in own):.1f} |")
    ready = result["start_to_ready"]
    ram = result["idle_ram"]
    lines += ["", "| Stack | Mode | Value |", "|---|---|---:|",
              f"| Start to ready (s) | {ready['mode']} | {ready['seconds']:.1f} |", ""]
    lines += [f"Idle RAM, {ram['samples']} samples of `docker stats --no-stream` "
              f"{ram['interval_seconds']:g} s apart, after ready, one row per container:", "",
              "| Container | Image | Mode | Median (MiB) | Max (MiB) |", "|---|---|---|---:|---:|"]
    # Records from before Revision 8 have no "images": each container then ran its own image.
    image_of = ram.get("images", {})
    for name, row in ram["containers"].items():
        lines.append(f"| {name} | {image_of.get(name, name)} | {ram['mode']} "
                     f"| {_mib(row['median_bytes'])} | {_mib(row['max_bytes'])} |")
    lines.append(f"| **total** | | {ram['mode']} | **{_mib(ram['total']['median_bytes'])}** "
                 f"| **{_mib(ram['total']['max_bytes'])}** |")
    if "target_bytes" in ram:
        target = ram["target_bytes"]
        share = 100 * ram["total"]["median_bytes"] / target
        lines += ["", f"Against the {target / 10 ** 9:g} GB target ({target / 10 ** 9:g} x 10^9 "
                      f"bytes, {_mib(target)} MiB): the idle median total is "
                      f"{_mib(ram['total']['median_bytes'])} MiB, {share:.1f} % of it."]
    if ram["not_running"]:
        lines += ["", f"Not running after ready (one-shot, exited 0): "
                      f"{', '.join(ram['not_running'])}."]
    return "\n".join(lines) + "\n"


def command_line(opts: argparse.Namespace) -> str:
    """The command, with the options that change a number (output paths left out).

    --samples, --interval and --ready-timeout are always written. --max-load and
    --build-timeout are written only when they differ from their defaults: a
    higher --max-load lets a cold build run on a busier machine, and
    --build-timeout bounds how long a build that gets recorded can take, so a
    non-default value changes which build times a run can report. Leaving the
    defaults out keeps a default run's command as the arm64 record has it.
    """
    parts = ["python3 build/measure.py", f"--samples {opts.samples}",
             f"--interval {opts.interval:g}", f"--ready-timeout {opts.ready_timeout:g}"]
    if opts.build_timeout != DEFAULT_BUILD_TIMEOUT_S:
        parts.append(f"--build-timeout {opts.build_timeout:g}")
    if opts.max_load != DEFAULT_MAX_LOAD:
        parts.append(f"--max-load {opts.max_load:g}")
    if opts.allow_dirty:
        parts.append("--allow-dirty")
    return " ".join(parts)


# --- docker and host queries -------------------------------------------------


def progress(message: str) -> None:
    print(f"measure: {message}", file=sys.stderr, flush=True)


def run(cmd: list[str], *, timeout_s: float = DOCKER_QUERY_TIMEOUT_S,
        check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s,
                              cwd=REPO_ROOT, env=env)
    except FileNotFoundError:
        raise MeasureError(f"{cmd[0]} is not on PATH") from None
    except subprocess.TimeoutExpired:
        raise MeasureError(f"`{' '.join(cmd[:3])}` did not finish within {timeout_s:g}s") from None
    if check and proc.returncode != 0:
        raise MeasureError(f"`{' '.join(cmd[:3])}` exited {proc.returncode}: "
                           f"{proc.stderr.strip()[-500:]}")
    return proc


def image_inspect(ref: str) -> dict | None:
    """Size, architecture, OS and id of a local image, or None when it is absent."""
    proc = run(["docker", "image", "inspect", "--format", _INSPECT_FORMAT, ref], check=False)
    if proc.returncode != 0:
        if NO_SUCH_IMAGE in proc.stderr.lower():
            return None
        raise MeasureError(f"`docker image inspect {ref}` exited {proc.returncode}: "
                           f"{proc.stderr.strip()[-500:]}")
    return parse_inspect(proc.stdout)


def _sysctl(name: str) -> str:
    return run(["sysctl", "-n", name], check=False).stdout.strip()


def host_facts() -> dict:
    """Architecture, OS, CPU model, CPU count and memory: no host or user name."""
    system = platform.system()
    cpu_model, memory = "unknown", 0
    if system == "Darwin":
        cpu_model = _sysctl("machdep.cpu.brand_string") or "unknown"
        mem = _sysctl("hw.memsize")
        memory = int(mem) if mem.isdigit() else 0
    else:
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                if line.lower().startswith("model name") and ":" in line:
                    cpu_model = line.split(":", 1)[1].strip()
                    break
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    memory = int(line.split()[1]) * 1024
                    break
        except (OSError, ValueError, IndexError):
            pass
    return {"architecture": platform.machine(), "system": f"{system} {platform.release()}",
            "cpu_model": cpu_model, "cpus": os.cpu_count() or 0, "memory_bytes": memory}


def docker_facts() -> dict:
    """Docker's version, architecture and what it was given; never the daemon's host name."""
    version = json.loads(run(["docker", "version", "--format", "{{json .}}"]).stdout)
    info = json.loads(run(["docker", "info", "--format", "{{json .}}"]).stdout)
    server = version.get("Server") or {}
    if not server.get("Arch") or not server.get("Version"):
        raise MeasureError("`docker version` reports no server: is the daemon running?")
    driver_type = dict(tuple(p) for p in info.get("DriverStatus") or [] if len(p) == 2)
    store = str(info.get("Driver", "unknown"))
    if driver_type.get("driver-type"):
        store += f" ({driver_type['driver-type']})"
    compose = run(["docker", "compose", "version", "--short"]).stdout.strip()
    buildx = run(["docker", "buildx", "version"]).stdout.split()
    return {"server_version": server["Version"], "server_arch": server["Arch"],
            "server_os": server.get("Os", ""),
            "client_version": (version.get("Client") or {}).get("Version", ""),
            "compose_version": compose, "buildx_version": buildx[1] if len(buildx) > 1 else "",
            "operating_system": str(info.get("OperatingSystem", "")),
            "storage_driver": store, "cpus": int(info.get("NCPU", 0)),
            "memory_bytes": int(info.get("MemTotal", 0)),
            "default_platform": os.environ.get("DOCKER_DEFAULT_PLATFORM", "")}


def repo_facts() -> dict:
    commit = run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"]).stdout.strip()
    status = run(["git", "-C", str(REPO_ROOT), "status", "--porcelain"]).stdout
    changed = [line for line in status.splitlines() if line.strip()]
    return {"commit": commit, "dirty": bool(changed), "changed_paths": len(changed)}


def check_staged(lock: Path = LOCK_FILE, staged: Path = STAGED_DIR) -> list[dict]:
    """Every component with a build/components/NAME.files is staged at its lock commit."""
    comps = fc.load_lock(lock, lock.resolve().parent)
    found = []
    for name in sorted(comps):
        listing = HERE / "components" / f"{name}.files"
        if not listing.is_file():
            continue
        comp, root = comps[name], staged / name
        hint = f"run python3 build/stage_component.py {name}"
        commit_file = root / "COMMIT"
        if not commit_file.is_file():
            raise PreflightError(f"{name} is not staged under .build/components: {hint}")
        got = commit_file.read_text(encoding="utf-8").strip()
        if got != comp.commit:
            raise PreflightError(f"{name}: staged commit {got} is not the components.lock commit "
                                 f"{comp.commit}: {hint}")
        missing = [rel for rel in sc.read_file_list(listing) if not (root / rel).exists()]
        if missing:
            raise PreflightError(f"{name}: staged tree lacks {', '.join(missing)}: {hint}")
        found.append({"name": name, "ref": comp.label, "commit": comp.commit})
    return found


# --- the measurement stack ---------------------------------------------------


class MeasureStack(ch.Stack):
    """The harness's ``Stack`` under a measurement project name and image tag.

    Compose plumbing, ``down``, ``leftovers`` and the readiness rule
    (``wait_healthy``) are the harness's own, unchanged. Only the name check and
    the environment differ: project ``bp-measure-<hex>``, own images tagged
    ``measure-<hex>``. ``Stack.__init__`` is not called because it accepts only
    ``bp-test-`` names; tests/build/test_measure.py pins that this sets every
    attribute it sets.
    """

    def __init__(self, project: str, tag: str, *, env: dict[str, str], root: Path = REPO_ROOT):
        self.project = project
        self.tag = tag
        self.root = root
        self.files = [root / f for f in ch.COMPOSE_FILES]
        self.env = measure_env(env, tag, project)
        self._front = None
        # The harness's sign-in state (Task 3.2); a measurement does not sign in.
        self.admin = None
        self.session = None
        self._last_step = -1

    def own_refs(self) -> dict[str, str]:
        return {svc: self.env[var] for svc, var in OWN_IMAGE_VAR.items()}


def preflight(stack: MeasureStack, opts: argparse.Namespace) -> tuple[dict, list[str], dict]:
    """Check everything a run needs, creating nothing; returns (config, vendor, facts)."""
    try:
        facts = {"host": host_facts(), "docker": docker_facts()}
        normalize_arch(facts["host"]["architecture"])
        normalize_arch(facts["docker"]["server_arch"])
        repo = repo_facts()
        if repo["dirty"] and not opts.allow_dirty:
            raise PreflightError(f"the working tree has {repo['changed_paths']} uncommitted "
                                 f"change(s), so HEAD is not what would be measured; commit them "
                                 f"or pass --allow-dirty (it is recorded)")
        staged = check_staged()
        config = stack.config()
    except (MeasureError, ch.HarnessError, fc.LockError, json.JSONDecodeError) as exc:
        raise PreflightError(str(exc)) from None
    services = config.get("services", {})
    own = stack.own_refs()
    role_builders(services, own)
    # Every service whose image is not an own role image is a vendor image (the stores);
    # a container that shares a role image without a build: key (firststart on init,
    # a second Python service) is neither built nor pulled.
    vendor = sorted(svc for svc, spec in services.items() if spec.get("image") not in own.values())
    try:
        missing = [services[svc]["image"] for svc in vendor
                   if image_inspect(services[svc]["image"]) is None]
        taken = [ref for ref in stack.own_refs().values() if image_inspect(ref) is not None]
    except MeasureError as exc:
        raise PreflightError(str(exc)) from None
    if missing:
        raise PreflightError(f"vendor image(s) not present locally: {', '.join(missing)}; this "
                             f"script never pulls: docker compose --env-file dev.env pull "
                             f"{' '.join(vendor)}")
    if taken:
        raise PreflightError(f"image(s) already exist: {', '.join(taken)}; refusing to build "
                             f"over or remove an image this run did not create")
    return config, vendor, {"machine": facts, "repo": repo, "staged_components": staged}


def measure(stack: MeasureStack, opts: argparse.Namespace, config: dict, vendor: list[str],
            facts: dict) -> dict:
    """Build, size, start, wait for ready and sample RAM; raises MeasureError."""
    host = facts["machine"]["host"]["architecture"]
    server = facts["machine"]["docker"]["server_arch"]
    services = config["services"]
    builders = role_builders(services, stack.own_refs())
    images = []
    for role, ref in stack.own_refs().items():
        svc = builders[role]
        build = services[svc]["build"]
        dockerfile = Path(build["context"]) / build.get("dockerfile", "Dockerfile")
        dfacts = dockerfile_facts(dockerfile.read_text(encoding="utf-8"))
        bases_present = {base: image_inspect(base) is not None for base in dfacts["bases"]}
        load = os.getloadavg()[0]
        if load >= opts.max_load:
            raise MeasureError(f"the 1-minute load is {load:.1f} (limit {opts.max_load:g}); a "
                               f"cold build now would measure the load, not the build")
        progress(f"cold build of {role} (docker compose build --no-cache {svc}), load {load:.1f}")
        started = time.monotonic()
        try:
            proc = stack.compose("--progress", "plain", "build", "--no-cache", svc,
                                 timeout_s=opts.build_timeout)
        except subprocess.TimeoutExpired:
            raise MeasureError(f"{role}: the build did not finish within "
                               f"{opts.build_timeout:g}s") from None
        seconds = time.monotonic() - started
        if proc.returncode != 0:
            tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-30:])
            raise MeasureError(f"{role}: `docker compose build --no-cache {svc}` exited "
                               f"{proc.returncode}; last lines:\n{tail}")
        info = image_inspect(ref)
        if info is None:
            raise MeasureError(f"{role}: the build succeeded but {ref} does not exist")
        mode, reason = execution_mode(info["architecture"], host, server)
        progress(f"{role}: {seconds:.1f} s, {info['size_bytes']} bytes, {mode}")
        images.append({"service": role, "built_by": svc, "kind": "own", "reference": ref, **info,
                       "mode": mode, "mode_reason": reason,
                       "cold_build_seconds": round(seconds, 1),
                       "load_1m_at_build_start": round(load, 2),
                       "dockerfile": dockerfile.resolve().relative_to(REPO_ROOT).as_posix(),
                       "base_images_present_before_build": bases_present,
                       "cache_mounts": dfacts["cache_mounts"]})
    for svc in vendor:
        ref = services[svc]["image"]
        info = image_inspect(ref)
        if info is None:
            raise MeasureError(f"{svc}: vendor image {ref} vanished during the run")
        mode, reason = execution_mode(info["architecture"], host, server)
        images.append({"service": svc, "built_by": None, "kind": "vendor", "reference": ref, **info,
                       "mode": mode, "mode_reason": reason, "cold_build_seconds": None})
    stack_mode = overall_mode([img["mode"] for img in images])

    progress("docker compose up -d, then waiting for the harness's readiness rule")
    started = time.monotonic()
    try:
        stack.up()
    except ch.HarnessError as exc:
        if ADDRESS_POOL_ERROR in str(exc):
            raise MeasureError("Docker has no free network address range for this stack (\""
                               f"{ADDRESS_POOL_ERROR}\"). Stop here: do not remove networks "
                               "this run did not create.") from None
        raise MeasureError(str(exc)) from None
    try:
        stack.wait_healthy(timeout_s=opts.ready_timeout, interval_s=READY_POLL_S)
    except ch.HarnessError as exc:
        raise MeasureError(f"the stack did not become ready: {exc}") from None
    ready_seconds = time.monotonic() - started
    progress(f"ready after {ready_seconds:.1f} s; sampling idle RAM")

    rows = stack.ps()
    running = {str(r["Name"]): str(r["Service"]) for r in rows if r.get("State") == "running"}
    not_running = sorted(str(r["Service"]) for r in rows if r.get("State") != "running")
    if not running:
        raise MeasureError("no container is running after ready")
    samples = []
    for number in range(opts.samples):
        if number:
            time.sleep(opts.interval)
        proc = run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *sorted(running)])
        samples.append({running.get(name, name): used
                        for name, used in parse_stats(proc.stdout).items()})
    ram = summarize_ram(samples, sorted(running.values()))
    image_of = container_images(services, stack.own_refs())
    ram["images"] = {svc: image_of.get(svc, svc) for svc in ram["containers"]}
    ram["target_bytes"] = TARGET_BYTES
    problems = ch.stack_problems(config, stack.ps())
    if problems:
        raise MeasureError("the stack stopped being ready while RAM was sampled: "
                           + "; ".join(problems))

    return {
        "schema": 1,
        "task": "docs/plan.md Task 1.6, re-run per container after plan Revision 8 step A",
        "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": command_line(opts),
        "repo": facts["repo"],
        "staged_components": facts["staged_components"],
        "machine": facts["machine"],
        "mode": stack_mode,
        "cold_build": {
            "definition": "docker compose build --no-cache SERVICE, one role image at a time, "
                          "through the service that carries its build: key: no "
                          "earlier layer is reused; a base image already in the local image "
                          "store is not downloaded again (recorded per image)",
            "cache_mounts": sum(img.get("cache_mounts", 0) for img in images),
        },
        "images": images,
        "start_to_ready": {
            "seconds": round(ready_seconds, 1), "mode": stack_mode,
            "from": "docker compose up -d (no build, no pull)",
            "until": "compose_harness.Stack.wait_healthy: GET /healthz 200, every long-running "
                     "service running and healthy when it has a check, every one-shot exited 0",
            "poll_interval_seconds": READY_POLL_S, "timeout_seconds": opts.ready_timeout,
        },
        "idle_ram": {"mode": stack_mode, "source": "docker stats --no-stream, MemUsage",
                     "samples": opts.samples, "interval_seconds": opts.interval,
                     "not_running": not_running, **ram},
    }


def cleanup(stack: MeasureStack) -> list[str]:
    """Remove what this run created; returns every problem (an empty list is clean)."""
    problems: list[str] = []
    try:
        proc = stack.down()
        if proc.returncode != 0:
            problems.append(f"`docker compose down -v --remove-orphans` exited {proc.returncode}: "
                            f"{proc.stderr.strip()[-500:]}")
    except subprocess.TimeoutExpired:
        problems.append("`docker compose down -v --remove-orphans` timed out")
    try:
        left = stack.leftovers()
        if left:
            problems.append(f"left behind: {', '.join(left)}")
    except (ch.HarnessError, subprocess.TimeoutExpired) as exc:
        problems.append(f"leftover check failed: {exc}")
    for svc, ref in stack.own_refs().items():
        if not ref.endswith(f":{stack.tag}"):
            problems.append(f"{svc}: refusing to remove {ref}: not this run's tag")
            continue
        try:
            if image_inspect(ref) is None:
                continue
            proc = run(["docker", "image", "rm", ref], check=False)
            if proc.returncode != 0:
                problems.append(f"`docker image rm {ref}` exited {proc.returncode}: "
                                f"{proc.stderr.strip()[-300:]}")
            elif image_inspect(ref) is not None:
                problems.append(f"{ref} is still present after `docker image rm`")
        except MeasureError as exc:
            problems.append(str(exc))
    return problems


def _on_sigterm(_signum, _frame):
    raise Interrupted("SIGTERM")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--json", default="-", help="where to write the JSON record (default stdout)")
    ap.add_argument("--markdown", help="where to write the Markdown tables")
    ap.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    ap.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    ap.add_argument("--ready-timeout", type=float, default=DEFAULT_READY_TIMEOUT_S)
    ap.add_argument("--build-timeout", type=float, default=DEFAULT_BUILD_TIMEOUT_S)
    ap.add_argument("--max-load", type=float, default=DEFAULT_MAX_LOAD)
    ap.add_argument("--allow-dirty", action="store_true")
    opts = ap.parse_args(argv)
    if not 1 <= opts.samples <= 100:
        ap.error("--samples must be 1 to 100")
    for name in ("interval", "ready_timeout", "build_timeout", "max_load"):
        if not getattr(opts, name) > 0:
            ap.error(f"--{name.replace('_', '-')} must be positive")
    return opts


def write_outputs(result: dict, opts: argparse.Namespace) -> None:
    text = json.dumps(result, indent=2) + "\n"
    if opts.json == "-":
        sys.stdout.write(text)
    else:
        Path(opts.json).write_text(text, encoding="utf-8")
    if opts.markdown:
        Path(opts.markdown).write_text(render_markdown(result), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    opts = parse_args(argv)
    project, tag = new_ids()
    stack = MeasureStack(project, tag, env=dict(os.environ))
    try:
        config, vendor, facts = preflight(stack, opts)
    except PreflightError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    progress(f"project {project}, own images tagged {tag}")
    previous = signal.signal(signal.SIGTERM, _on_sigterm)
    result, rc = None, 0
    try:
        result = measure(stack, opts, config, vendor, facts)
    except MeasureError as exc:
        print(f"measurement failed: {exc}", file=sys.stderr)
        rc = 1
    except (KeyboardInterrupt, Interrupted):
        print("measurement interrupted", file=sys.stderr)
        rc = 130
    finally:
        # A second signal must not cut the cleanup short.
        held = {s: signal.signal(s, signal.SIG_IGN) for s in (signal.SIGINT, signal.SIGTERM)}
        try:
            progress(f"cleaning up {project}")
            problems = cleanup(stack)
        finally:
            for sig, handler in held.items():
                signal.signal(sig, handler)
            signal.signal(signal.SIGTERM, previous)
    for problem in problems:
        print(f"cleanup: {problem}", file=sys.stderr)
    if result is not None:
        write_outputs(result, opts)
    if problems:
        return 3
    if rc == 0:
        progress(f"done; {project} removed: no container, volume or network left")
    return rc


if __name__ == "__main__":
    sys.exit(main())
