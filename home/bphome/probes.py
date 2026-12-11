"""The sources behind the System lights (plan Revision 6, calls 1, 4 and 5; Revision 8, call 6).

Every store light is an authenticated request with a probe-only credential from
/secrets/bphome, never a port test:
  - postgres: log in as bp_health (SCRAM, pg8000) and run SELECT 1;
  - qdrant: GET /collections/bp_health with the read-only token, which must answer
    the collection (first start creates it);
  - valkey: AUTH as the ACL user health, then PING, which must answer PONG.
Each service container's light (plan Revision 8: one container per service) comes from
that container's gateway, GET /healthz/services on <service>:8099, whose one entry is the
gateway's verdict (the current child, the service's own check and the relay probe, the
same verdict as that container's Docker health check), or, while the service is down, red
with the gateway's restart count and last exit; no answer within the cap is "not
reachable". When the kernel killed the service for memory (Task 2.11), the gateway's reason
says "out of memory" and its note keeps the count and the time; the light passes them on and
its fix line says to give Docker more memory. The home app's own light, bphome, is the same
request to its own gateway, on loopback (Milestone 3, slice S1). The front light asks
GET /healthz/front on front:8080, which Caddy, alone in the front container since that
slice, answers itself. The project-state light is a service container's like the others
(Milestone 4, slice S8: the exporter runs under its own gateway). The band's authenticated
summary request (project.py) is one more source, which fills the current-project band and an
entry of its own that is not a light. The first-start light is not a container: it reads the
store steps' markers that firststart writes (/state/firststart/<name>.done, plan
Revision 7 call 5) through bphome's read-only mount of that directory, and is green only
when every store step this release ships is marked done (plan Revision 8, step A).
The ollama light (Task 3.5) is not part of the stack: health.py runs the setup form's
address check on the address setup stored, under a cap of its own. Nor is the codehardener
light: codehardener.py asks Code Hardener's own API, and fills the Code hardener view's cache.
Three sources fill no light: the band's (above), metrics-engine's outcomes for the System
view's panel (outcomes.py) and, in the running app, the Memory panel's (memory.py, Task 2.2).

Each probe keeps its own time limits under the collector's 4 s cap, reads at most
64 KiB, and returns Results; the collector turns an exception into a red light.

A tool's service container (a light with a ``tool``, lights.py) may not be installed: each
tool installs on its own. Where its light asks is configured, never listed: the variable
BP_HOST_<LIGHT> (tool_host) in the home app's environment. Unset, it is the light's compose
name, the container compose.yaml runs; set to a host name, the light asks that host (a tool
run from its own compose project); set empty, the tool is not installed and the light reads
"Not installed" (grey) without asking anything, and the panel that reads that container
(the Memory panel, the task-outcomes panel) is not asked either. A container that is
configured and does not answer stays red: only the configuration says "not installed",
never a failed request.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
from typing import Mapping

import pg8000.exceptions
import pg8000.native

from .collector import ProbeError, Result, Source
from .lights import ABSENT, BY_NAME, LIGHTS

__all__ = ["FRONT_HEALTH", "ProbeError", "SELF", "absent_source", "default_sources",
           "firststart_source", "front_source",
           "gateway_source", "gateway_target", "host_variable", "postgres_source",
           "qdrant_source", "tool_host", "valkey_source"]

TIMEOUT_S = 3.5
MAX_RESPONSE = 65536
SERVICES_SCHEMA = "bp-service-health/1"
# First start reconciles the bp_health role (the init image's lib/pg-health-role): it
# creates or repairs it on any database volume, so the fix reruns first start.
POSTGRES_ROLE_FIX = (
    "First start sets up the bp_health role this light logs in with and has not finished. "
    "Run docker compose --env-file images.lock up -d, which runs first start again, and "
    "read the firststart container's log if it fails")
# The collection the read-only token is scoped to; first start creates it (the init
# image's lib/qdrant-collection).
QDRANT_COLLECTION = "bp_health"
QDRANT_FIX = (
    "First start creates this collection and has not finished. Run docker compose "
    "--env-file images.lock up -d, which runs first start again, and read the "
    "firststart container's log if it fails")


def _first_line(data: bytes, limit: int = 160) -> str:
    text = data.decode("utf-8", "replace").strip()
    return (text.splitlines() or [""])[0][:limit]


def _header_safe(value: str) -> str:
    if any(c in value for c in "\r\n\0"):
        raise ProbeError("the credential holds a line break")
    return value


async def http_get(host: str, port: int, path: str,
                   headers: tuple[tuple[str, str], ...] = (),
                   limit: int = MAX_RESPONSE) -> tuple[int, bytes]:
    """One HTTP/1.0 GET; returns the status and the body (at most ``limit`` bytes, 64 KiB
    unless the caller allows more)."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TIMEOUT_S)
    try:
        lines = [f"GET {path} HTTP/1.0", f"Host: {host}:{port}", "User-Agent: bphome-light",
                 "Accept: */*", *(f"{k}: {_header_safe(v)}" for k, v in headers)]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        await writer.drain()
        data = b""
        while True:
            chunk = await asyncio.wait_for(reader.read(16384), TIMEOUT_S)
            if not chunk:
                break
            data += chunk
            if len(data) > limit:
                raise ProbeError(f"GET {path} answered more than {limit // 1024} KiB")
    finally:
        writer.close()
    head, sep, body = data.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
    if not sep or len(status_line) < 2 or not status_line[0].startswith("HTTP/1.") \
            or not status_line[1].isdigit():
        raise ProbeError(f"GET {path} did not answer HTTP")
    return int(status_line[1]), body


# --- postgres ---------------------------------------------------------------------------


def postgres_source(store, host: str = "postgres", port: int = 5432) -> Source:
    def select_one(password: str):
        conn = pg8000.native.Connection(user="bp_health", password=password, host=host, port=port,
                                        database="postgres", timeout=TIMEOUT_S,
                                        application_name="bphome-light")
        try:
            return conn.run("SELECT 1")
        finally:
            conn.close()

    async def probe() -> dict[str, Result]:
        password = store.read("postgres-bp-health")
        try:
            rows = await asyncio.to_thread(select_one, password)
        except pg8000.exceptions.DatabaseError as exc:
            info = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
            message = str(info.get("M") or exc)
            if info.get("C") in ("28P01", "28000"):
                return {"postgres": Result("red", f"postgres: bp_health was refused: {message}",
                                           POSTGRES_ROLE_FIX)}
            return {"postgres": Result("red", f"postgres: SELECT 1 failed: {message}")}
        except pg8000.exceptions.InterfaceError as exc:
            return {"postgres": Result("red", f"postgres: not reachable: {exc}")}
        if rows != [[1]]:
            return {"postgres": Result("red", "postgres: SELECT 1 did not answer 1")}
        return {"postgres": Result("green", "postgres: ok: bp_health logged in and ran SELECT 1")}

    return Source("postgres", ("postgres",), probe)


# --- valkey -----------------------------------------------------------------------------


def _resp(*parts: str) -> bytes:
    out = b"*%d\r\n" % len(parts)
    for part in parts:
        data = part.encode("ascii")
        out += b"$%d\r\n%s\r\n" % (len(data), data)
    return out


async def _reply(reader: asyncio.StreamReader) -> str:
    line = await asyncio.wait_for(reader.readline(), TIMEOUT_S)
    if not line:
        raise ProbeError("the connection closed before an answer")
    return line.decode("utf-8", "replace").rstrip("\r\n")[:160]


def valkey_source(store, host: str = "valkey", port: int = 6379) -> Source:
    async def probe() -> dict[str, Result]:
        password = store.read("valkey-health")
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TIMEOUT_S)
        try:
            # Both commands in one write: AUTH then PING.
            writer.write(_resp("AUTH", "health", password) + _resp("PING"))
            await writer.drain()
            auth = await _reply(reader)
            if auth.startswith("-"):
                return {"valkey": Result("red", f"valkey: the probe user health was refused: "
                                                f"{auth[1:]}")}
            if auth != "+OK":
                return {"valkey": Result("red", "valkey: AUTH did not answer OK")}
            ping = await _reply(reader)
        finally:
            writer.close()
        if ping == "+PONG":
            return {"valkey": Result("green", "valkey: ok: the probe user health got PONG")}
        if ping.startswith("-"):
            return {"valkey": Result("red", f"valkey: PING was refused: {ping[1:]}")}
        return {"valkey": Result("red", "valkey: PING did not answer PONG")}

    return Source("valkey", ("valkey",), probe)


# --- qdrant -----------------------------------------------------------------------------


def qdrant_source(store, host: str = "qdrant", port: int = 6333) -> Source:
    path = f"/collections/{QDRANT_COLLECTION}"

    async def probe() -> dict[str, Result]:
        token = store.read("qdrant-token")
        status, body = await http_get(host, port, path, (("api-key", token),))
        if status in (401, 403):
            return {"qdrant": Result("red", f"qdrant: the read-only token was refused: "
                                            f"HTTP {status} {_first_line(body)}".rstrip())}
        if status == 404:
            return {"qdrant": Result("red", f"qdrant: the {QDRANT_COLLECTION} collection does "
                                            f"not exist yet", QDRANT_FIX)}
        if status != 200:
            return {"qdrant": Result("red", f"qdrant: GET {path} answered {status}")}
        try:
            if not isinstance(json.loads(body)["result"], dict):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            return {"qdrant": Result("red", f"qdrant: GET {path} did not answer the "
                                            f"collection")}
        return {"qdrant": Result("green", f"qdrant: ok: the read-only token reads the "
                                          f"{QDRANT_COLLECTION} collection")}

    return Source("qdrant", ("qdrant",), probe)


# --- service containers, each through its own gateway (plan Revision 8, call 6) --------------

# The lights whose probe is their own code above or in health.py; every other light is a
# service container read through its gateway.
OWN_PROBES = ("first-start", "postgres", "qdrant", "valkey", "front", "ollama", "codehardener")
GATEWAY_HEALTH_PORT = 8099
# How the gateway's last exit begins when the kernel killed the service for memory (Task 2.11).
OUT_OF_MEMORY = "out of memory"
# This app's own service, and so its own container's gateway (Milestone 3, slice S1).
SELF = "bphome"


def out_of_memory_fix(service: str) -> str:
    """The fix line of a service light whose service ran out of memory."""
    return (f"Docker ran out of memory for {service}. Give Docker more memory (Docker Desktop: "
            f"Settings, Resources, Memory limit), then run docker compose up -d {service}")


def gateway_target(service: str) -> tuple[str, int]:
    """Where a service container's gateway answers health: its compose name, :8099. The
    app's own gateway is asked on loopback: it lets in only the names in its
    BP_GATEWAY_ALLOW (front) and loopback, and the app is its child, not a peer."""
    if service == SELF:
        return "127.0.0.1", GATEWAY_HEALTH_PORT
    return service, GATEWAY_HEALTH_PORT


# --- where a tool's container answers, or that it is not installed ------------------------

HOST_PREFIX = "BP_HOST_"
# A host name as Docker's DNS and compose take it: letters, digits, dots and hyphens.
HOST_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


class Unconfigured(Exception):
    """The tool's host variable holds something that is not a host name."""


def host_variable(light: str) -> str:
    """The variable that says where a tool's light asks: BP_HOST_<LIGHT>, upper case, with
    each hyphen an underscore (BP_HOST_EVENT_ROUTER)."""
    return HOST_PREFIX + light.upper().replace("-", "_")


def tool_host(light: str, environ: Mapping[str, str]) -> str | None:
    """Where the container of a tool's light answers: the light's compose name when its
    variable is unset, the host name it holds when it holds one, None when it is set empty
    (the tool is not installed). Unconfigured for any other value: a typo must not read as
    "not installed"."""
    value = environ.get(host_variable(light))
    if value is None:
        return light
    value = value.strip()
    if not value:
        return None
    if not HOST_NAME.fullmatch(value):
        raise Unconfigured
    return value


def not_installed_reason(light: str) -> str:
    return f"{light}: not installed: {host_variable(light)} is set empty"


def absent_source(light: str, reason: str) -> Source:
    """The light of a tool that is not installed: "Not installed" every round, nothing asked."""

    async def probe() -> dict[str, Result]:
        return {light: Result(ABSENT, reason)}

    return Source(light, (light,), probe)


def unconfigured_source(light: str) -> Source:
    """The light of a tool whose host variable is not a host name: red, with the fix."""
    variable = host_variable(light)

    async def probe() -> dict[str, Result]:
        return {light: Result("red", f"{light}: {variable} is not a host name",
                              f"Set {variable} to the host name of the {light} container, or "
                              f"set it empty if {light} is not installed")}

    return Source(light, (light,), probe)


def gateway_source(store, service: str, host: str | None = None,
                   port: int = GATEWAY_HEALTH_PORT) -> Source:
    """The light of one service container: its gateway's GET /healthz/services, whose one
    entry is the gateway's verdict on the container (the current child, the service's own
    check and the relay probe, the same verdict as the container's Docker health check), or,
    while the service is down, red with the gateway's restart count and last exit. No answer
    is the collector's red "not reachable"."""
    host = host or service

    async def probe() -> dict[str, Result]:
        status, body = await http_get(host, port, "/healthz/services")
        try:
            report = json.loads(body)
            services = report["services"]
            if report.get("schema") != SERVICES_SCHEMA or not isinstance(services, list):
                raise TypeError
        except (ValueError, KeyError, TypeError, AttributeError):
            return {service: Result("red", f"{service}: GET /healthz/services did not answer the "
                                           f"service list (HTTP {status})")}
        for entry in services:
            if (isinstance(entry, dict) and entry.get("name") == service
                    and all(isinstance(entry.get(k), str) for k in ("state", "reason"))):
                # Task 2.11: the gateway's last exit says the kernel killed the service for
                # memory; the reason already says "out of memory", the fix says what to do.
                last_exit = entry.get("last_exit")
                fix = (out_of_memory_fix(service)
                       if entry["state"] != "green" and isinstance(last_exit, str)
                       and last_exit.startswith(OUT_OF_MEMORY) else None)
                return {service: Result(entry["state"], entry["reason"], fix)}
        error = report.get("error")
        if isinstance(error, str):
            return {service: Result("red", f"{service}: {error[:300]}")}
        return {service: Result("red", f"{service}: the gateway reported no entry for it")}

    return Source(service, (service,), probe)


# --- first start ----------------------------------------------------------------------

# bphome's read-only mount of the state volume's marker directory (compose.yaml, bphome).
FIRSTSTART_MARKS = "/state/firststart"
# The store steps the init image of the same release runs, by the runner's name for each
# (images/init/rootfs/opt/bp/lib/firststart-stores/NN-<name>.sh; tests/unit/test_bphome.py
# pins the two equal). First start is complete for this image version only when each has
# its marker, so an image that adds a step reads red until first start has run it.
FIRSTSTART_STEPS: tuple[str, ...] = ("postgres-health-role", "qdrant-health-collection",
                                     "memory-postgres", "process-knowledge-collection")


def _marked(marks: str, name: str) -> bool:
    """Whether <marks>/<name>.done is a regular file (not a link, a directory or absent)."""
    try:
        return stat.S_ISREG(os.lstat(os.path.join(marks, f"{name}.done")).st_mode)
    except FileNotFoundError:
        return False


def step_marks(marks: str, steps: tuple[str, ...]) -> list[tuple[str, bool]]:
    """Each step with whether its marker is there, for the setup gate and its progress page
    (gate.py). A marker directory that is absent or cannot be read marks nothing: not done."""
    out = []
    for name in steps:
        try:
            out.append((name, _marked(marks, name)))
        except OSError:
            out.append((name, False))
    return out


def first_start_result(marks: str, steps: tuple[str, ...]) -> Result:
    """The first-start light from the marker directory: green only when every step is
    marked done."""
    try:
        if not stat.S_ISDIR(os.lstat(marks).st_mode):
            return Result("red", "first-start: the marker directory is not a directory")
        done = [name for name in steps if _marked(marks, name)]
    except FileNotFoundError:
        return Result("red", "first-start: first start has not run: there is no marker "
                             "directory")
    except PermissionError:
        return Result("red", "first-start: cannot read the markers: permission denied")
    except OSError as exc:
        return Result("red", f"first-start: cannot read the markers: "
                             f"{(exc.strerror or exc.__class__.__name__).lower()}")
    missing = [name for name in steps if name not in done]
    if missing:
        return Result("red", f"first-start: not complete: {len(done)} of {len(steps)} store "
                             f"steps done; not done: {', '.join(missing)}")
    return Result("green", f"first-start: complete: {len(steps)} of {len(steps)} store steps "
                           f"done")


def firststart_source(marks: str | None = None,
                      steps: tuple[str, ...] | None = None) -> Source:
    """The first-start light's source; by default FIRSTSTART_MARKS and FIRSTSTART_STEPS, read
    when the probe runs."""

    async def probe() -> dict[str, Result]:
        return {"first-start": first_start_result(marks or FIRSTSTART_MARKS,
                                                  steps if steps is not None
                                                  else FIRSTSTART_STEPS)}

    return Source("first-start", ("first-start",), probe)


# --- front ------------------------------------------------------------------------------


# Caddy, in the front container, by its compose name (Milestone 3, slice S1): it answers
# /healthz/front itself, so the light is Caddy's own and says nothing about this app.
FRONT_HEALTH = ("front", 8080)


def front_source(store, host: str = FRONT_HEALTH[0], port: int = FRONT_HEALTH[1]) -> Source:
    async def probe() -> dict[str, Result]:
        status, body = await http_get(host, port, "/healthz/front")
        if status != 200:
            return {"front": Result("red", f"front: GET /healthz/front answered {status}")}
        return {"front": Result("green", _first_line(body) or "front: ok")}

    return Source("front", ("front",), probe)


def default_sources(store, project, outcomes=None, memory=None,
                    codehardener=None, environ: Mapping[str, str] | None = None) -> list[Source]:
    """One source per light: the stores' and the front door's own probes, the Ollama check
    on the stored address (health.py), Code Hardener's own API (codehardener.py, which fills
    ``codehardener``, a CodeHardenerCache), and a gateway source for every other light, each
    service container by its compose name (the app's own on loopback), or by the host its
    BP_HOST_<LIGHT> names; a tool's light whose variable is set empty is "Not installed"
    (tool_host). Then the sources that are no light's: the band's summary request to the
    exporter (project.py), the System view's task-outcomes panel (outcomes.py) and, with
    ``memory`` (a MemoryCache), the Memory panel's source (Task 2.2, M11); the last two only
    while the container they read (metrics-engine, memory-dashboard) is installed.
    ``environ`` is the home app's environment unless one is given."""
    from . import health
    from .codehardener import CodeHardenerCache, codehardener_source
    from .memory import HOST as MEMORY_HOST
    from .outcomes import HOST as OUTCOMES_HOST
    from .outcomes import OutcomesCache, outcomes_source
    from .project import band_source
    env = os.environ if environ is None else environ
    outcomes = outcomes if outcomes is not None else OutcomesCache()
    codehardener = codehardener if codehardener is not None else CodeHardenerCache()
    own = {"first-start": firststart_source(),
           "postgres": postgres_source(store), "qdrant": qdrant_source(store),
           "valkey": valkey_source(store),
           "front": front_source(store), "ollama": health.ollama_source(),
           "codehardener": codehardener_source(store, codehardener)}
    assert set(own) == set(OWN_PROBES)
    hosts: dict[str, str | None] = {}
    sources = []
    for spec in LIGHTS:
        if spec.name in own:
            sources.append(own[spec.name])
            continue
        host, port = gateway_target(spec.name)
        if spec.tool is not None:
            try:
                host = hosts[spec.name] = tool_host(spec.name, env)
            except Unconfigured:
                sources.append(unconfigured_source(spec.name))
                hosts[spec.name] = None
                continue
            if host is None:
                sources.append(absent_source(spec.name, not_installed_reason(spec.name)))
                continue
        sources.append(gateway_source(store, spec.name, host, port))
    sources.append(band_source(store, project))
    # The panels' own requests go to the same host as their container's light, on its relay.
    assert BY_NAME[OUTCOMES_HOST].tool and BY_NAME[MEMORY_HOST].tool
    if hosts[OUTCOMES_HOST] is not None:
        sources.append(outcomes_source(store, outcomes, host=hosts[OUTCOMES_HOST]))
    if memory is not None and hosts[MEMORY_HOST] is not None:
        from .memory import memory_source
        sources.append(memory_source(store, memory, host=hosts[MEMORY_HOST]))
    return sources
