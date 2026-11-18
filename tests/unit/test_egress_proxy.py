"""egress, the workspace's one way out (Task 4.10; spec open call 7, option a), offline.

The proxy (images/python-services/rootfs/opt/bp/libexec/egress-proxy) runs in its own
container under stack-gateway and opens CONNECT tunnels to port 443 of the names in
/opt/bp/etc/egress/allow, and to nothing else:
- the allow-list is pinned here entry for entry, each entry with the outbound row of the spec
  it serves (O2 download, O3 sign-in, O4 model API; facts file claim 8), and its parser
  refuses wildcards, addresses and anything that is not a lower-case host name;
- every other request is refused with one fixed body before any name is looked up;
- the proxy resolves a listed name itself and refuses it when any answer is loopback,
  private, carrier-grade NAT, link-local, multicast, reserved, unspecified, not global, or an
  address of a stack service (STACK_NAMES, equal to compose.yaml's services); it dials the
  address it checked, never the name again;
- it reads no environment variable, so no proxy, index or path variable can choose where it
  connects; it never chains to another proxy;
- it logs one line per request (time, decision, name, port, reason, bytes each way) and never
  a header or a byte of a tunnel; repeated identical refusals are counted, not repeated;
- the tunnel cap, the head, idle and total time limits hold.
The in-process tests give the proxy a fake resolver and a fake dialler (a public address
mapped to a local fixture), so the address rules run on real answers and nothing leaves the
machine. tests/container/test_workspace_egress.py drives the shipped image.
"""

from __future__ import annotations

import ast
import asyncio
import http.server
import importlib.machinery
import importlib.util
import ipaddress
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_compose_config import base, services  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGE = REPO_ROOT / "images" / "python-services"
ROOTFS = IMAGE / "rootfs"
PROXY = ROOTFS / "opt" / "bp" / "libexec" / "egress-proxy"
ALLOW = ROOTFS / "opt" / "bp" / "etc" / "egress" / "allow"
SERVICE = ROOTFS / "opt" / "bp" / "services" / "egress"
CHECK = SERVICE / "data" / "check"
RUN = SERVICE / "run"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"

# The shipped allow-list (Task 4.10): only the hosts the S0 facts file (claim 8, "Network
# access requirements") CONFIRMS Claude Code needs to download itself, sign in with a
# subscription and reach the model API. Telemetry (Datadog), error reporting, update storage
# before 2.1.116 (storage.googleapis.com), plugin and marketplace hosts (GitHub, npm,
# raw.githubusercontent.com), connectors, documentation and SSO-organisation sign-in
# (sso.claude.com) are not on it.
PINNED = {
    "downloads.claude.ai": "O2",   # the pinned binary and its manifest (Task 4.1)
    "claude.ai": "O3",             # claude.ai account sign-in
    "claude.com": "O3",            # sign-in opens a claude.com page that redirects to claude.ai
    "platform.claude.com": "O3",   # OAuth token exchange, refresh and revocation
    "api.anthropic.com": "O4",     # model requests
}
PUBLIC = "93.184.215.14"           # a globally reachable address the fake dialler maps
PUBLIC6 = "2606:4700::6810:84e5"
LISTED = "api.anthropic.com"
HELLO = b"fixture destination says hello\n"
LOG_LINE = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ (allowed|refused) name=(\S+) port=(\S+) '
                      r'reason="([^"]*)" up=(\d+) down=(\d+)$')


def load_module(name: str, path: Path):
    # No bytecode next to the script: the image build copies the rootfs as it is.
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mod():
    return load_module("egress_proxy", PROXY)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- constants: where it listens, what it reads ----------------------------------------


def test_listens_on_a_constant_and_reads_its_list_from_the_image_only(mod):
    """Configuration comes from the image: a constant listener behind the gateway's relay
    (8180:3128), a constant list path, port 443 only. Nothing in compose can move them."""
    assert mod.LISTEN == ("127.0.0.1", 3128)
    assert mod.ALLOW_LIST == "/opt/bp/etc/egress/allow"
    assert mod.PORT == 443
    assert services(base())["egress"]["environment"]["BP_GATEWAY_FORWARD"] == "8180:3128"


def test_the_proxy_reads_no_environment_variable_and_terminates_no_tls():
    """No variable chooses a host, a port or an upstream proxy (owner ruling): the source
    touches no environment API. It never terminates TLS (end to end), so it imports no ssl,
    and it makes no HTTP request of its own (no urllib or http.client that would honour
    proxy variables). -I keeps PYTHON* variables and the script's directory out."""
    text = PROXY.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n")
    assert os.access(PROXY, os.X_OK)
    used, imported = code_names(text)
    assert not used & {"environ", "environb", "getenv", "getenvb", "putenv", "unsetenv", "argv",
                       "system", "popen", "exec", "eval", "__import__", "ssl"}, used
    assert imported <= {"__future__", "asyncio", "ipaddress", "os", "re", "signal", "socket",
                        "stat", "sys", "time", "typing"}, imported


def code_names(text: str) -> tuple[set[str], set[str]]:
    """Every name and attribute the code uses, and every module it imports (docstrings and
    comments are not code)."""
    tree = ast.parse(text)
    used: set[str] = set()
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
        elif isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
            used |= {alias.name for alias in node.names}
    return used, imported


def test_stack_names_are_compose_services(mod):
    """The stack-service refusal knows every compose service, as front's relay does."""
    assert mod.STACK_NAMES == frozenset(services(base()))


# --- the allow-list --------------------------------------------------------------------


def test_egress_allow_list_pinned(mod):
    """The shipped list equals the pinned list entry for entry, each entry directly under a
    comment naming the outbound row it serves, and the file is plain ASCII, mode 0644."""
    text = ALLOW.read_text(encoding="ascii")
    assert mod.parse_allow_list(text) == frozenset(PINNED)
    assert mod.read_allow_list(str(ALLOW)) == frozenset(PINNED)
    lines = text.splitlines()
    entries = [i for i, line in enumerate(lines) if line and not line.startswith("#")]
    assert [lines[i] for i in entries] == list(PINNED)
    for i in entries:
        above = lines[i - 1] if i else ""
        assert above.startswith(f"# {PINNED[lines[i]]}: "), (lines[i], above)
    assert ALLOW.stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("entry, needle", [
    ("*.anthropic.com", "wildcard"),
    ("*", "wildcard"),
    ("api.*.com", "wildcard"),
    ("160.79.104.10", "address"),
    ("[2607:6bc0::10]", "address"),
    ("2607:6bc0::10", "address"),
    ("API.anthropic.com", "lower case"),
    ("api.anthropic.com.", "trailing dot"),
    ("api.anthropic.com:443", "port"),
    ("localhost", "host name"),
    ("api..anthropic.com", "host name"),
    ("-api.anthropic.com", "host name"),
    ("api-.anthropic.com", "host name"),
    ("api.anthropic.123", "host name"),
    ("a" * 64 + ".com", "host name"),
    ("api_x.anthropic.com", "host name"),
    ("api.anthropic.com extra", "host name"),
    ("bücher.example", "ASCII"),
])
def test_allow_list_parser_refuses_anything_but_a_lower_case_host_name(mod, entry, needle):
    with pytest.raises(ValueError, match=needle):
        mod.parse_allow_list(f"# a comment\n{entry}\n")


def test_allow_list_parser_refuses_duplicates_and_an_empty_list(mod):
    with pytest.raises(ValueError, match="twice"):
        mod.parse_allow_list("api.anthropic.com\napi.anthropic.com\n")
    for text in ("", "# only a comment\n\n"):
        with pytest.raises(ValueError, match="no name"):
            mod.parse_allow_list(text)
    assert mod.parse_allow_list("# x\n\n  \nclaude.ai\n") == frozenset({"claude.ai"})


def test_read_allow_list_refuses_a_link_or_a_non_file(mod, tmp_path):
    real = tmp_path / "allow"
    real.write_text("claude.ai\n")
    link = tmp_path / "link"
    link.symlink_to(real)
    for path in (link, tmp_path, tmp_path / "missing"):
        with pytest.raises(ValueError):
            mod.read_allow_list(str(path))
    assert mod.read_allow_list(str(real)) == frozenset({"claude.ai"})


# --- the address rules -------------------------------------------------------------------


@pytest.mark.parametrize("address, needle", [
    ("127.0.0.1", "loopback"), ("127.8.9.10", "loopback"), ("::1", "loopback"),
    ("10.0.0.1", "private"), ("172.16.5.4", "private"), ("192.168.1.1", "private"),
    ("fd12:3456::1", "private"),
    ("100.64.0.1", "carrier-grade NAT"), ("100.127.255.254", "carrier-grade NAT"),
    ("169.254.169.254", "link-local"), ("fe80::1", "link-local"), ("fe80::1%eth0", "link-local"),
    ("224.0.0.251", "multicast"), ("ff02::1", "multicast"),
    ("0.0.0.0", "unspecified"), ("::", "unspecified"),
    ("240.0.0.1", "reserved"),
    ("255.255.255.255", None), ("192.0.2.10", None), ("198.18.0.1", None),
    ("::ffff:10.0.0.1", "private"), ("::ffff:127.0.0.1", "loopback"),
    ("64:ff9b::a9fe:a9fe", "link-local"),          # NAT64 of 169.254.169.254
    ("2002:a00:1::1", "private"),                  # 6to4 of 10.0.0.1
    ("2001:0:4136:e378:8000:63bf:3fff:fdd2", None),  # Teredo
    ("not-an-address", "not an address"),
])
def test_forbidden_addresses(mod, address, needle):
    why = mod.forbidden_address(address)
    assert why is not None, address
    if needle:
        assert needle in why, (address, why)


@pytest.mark.parametrize("address", [PUBLIC, PUBLIC6, "160.79.104.10", "::ffff:93.184.215.14"])
def test_global_addresses_are_allowed(mod, address):
    assert mod.forbidden_address(address) is None


# --- in-process proxy -------------------------------------------------------------------


class World:
    """A fake DNS and a fake network for an in-process proxy: ``answers`` maps a name to its
    addresses (or an exception, or "hang"), ``routes`` a public address to a local fixture's
    port (or an exception, or "hang")."""

    def __init__(self, answers: dict | None = None, routes: dict | None = None,
                 links: list[str] | BaseException = ()):
        self.answers = dict(answers or {})
        self.routes = dict(routes or {})
        # egress's own networks, as its route table would give them (or the error reading it).
        self.links = links
        self.lookups: list[str] = []
        self.dials: list[tuple[str, int]] = []

    def networks(self) -> list:
        if isinstance(self.links, BaseException):
            raise self.links
        return [ipaddress.ip_network(n) for n in self.links]

    async def resolve(self, name: str) -> list[str]:
        self.lookups.append(name)
        answer = self.answers.get(name)
        if answer is None:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        if isinstance(answer, BaseException):
            raise answer
        if answer == "hang":
            await asyncio.sleep(3600)
        return list(answer)

    async def connect(self, address: str, port: int):
        self.dials.append((address, port))
        target = self.routes.get(address)
        if target == "hang":
            await asyncio.sleep(3600)
        if isinstance(target, BaseException):
            raise target
        if target is None:
            raise ConnectionRefusedError(111, "Connection refused")
        return await asyncio.open_connection("127.0.0.1", target)


async def destination() -> tuple[asyncio.AbstractServer, int, list[bytes]]:
    """A fixture destination: says hello, then echoes until the client closes."""
    received: list[bytes] = []

    async def serve(reader, writer):
        writer.write(HELLO)
        await writer.drain()
        try:
            while data := await reader.read(65536):
                received.append(data)
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], received


async def closed(server: asyncio.AbstractServer) -> None:
    server.close()
    if hasattr(server, "close_clients"):
        server.close_clients()
    try:
        await asyncio.wait_for(server.wait_closed(), 5)
    except asyncio.TimeoutError:
        pass


class Run:
    """An in-process proxy on a free loopback port, its world and its log."""

    def __init__(self, mod, world: World, allow=frozenset(PINNED), **limits):
        self.lines: list[str] = []
        self.world = world
        self.proxy = mod.Proxy(frozenset(allow), resolve=world.resolve, connect=world.connect,
                               networks=world.networks, log=self.lines.append, **limits)
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.proxy.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        await closed(self.server)

    async def ask(self, head: bytes):
        """Send one request head; (reader, writer, status, headers, body or None for 200)."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(head)
        await writer.drain()
        status_line = await asyncio.wait_for(reader.readline(), 10)
        fields = status_line.decode("latin-1").split(" ", 2)
        status = int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else 0
        headers: dict[str, str] = {}
        while (line := await asyncio.wait_for(reader.readline(), 10)) not in (b"\r\n", b""):
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        body = None
        if status != 200:
            body = await asyncio.wait_for(reader.read(), 10)
            writer.close()
        return reader, writer, status, headers, body


def connect_head(target: str, *extra: str) -> bytes:
    return ("\r\n".join([f"CONNECT {target} HTTP/1.1", f"Host: {target}", *extra, "", ""])
            ).encode("latin-1")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def parsed(lines: list[str]) -> list[tuple]:
    out = []
    for line in lines:
        m = LOG_LINE.match(line)
        assert m, line
        out.append(m.groups())
    return out


def test_a_listed_name_on_443_opens_a_tunnel_to_the_checked_address(mod):
    async def go():
        dest, dport, received = await destination()
        world = World({LISTED: [PUBLIC]}, {PUBLIC: dport})
        try:
            async with Run(mod, world) as r:
                reader, writer, status, headers, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                assert await asyncio.wait_for(reader.readexactly(len(HELLO)), 5) == HELLO
                writer.write(b"tls bytes, end to end")
                await writer.drain()
                assert await asyncio.wait_for(reader.readexactly(21), 5) == b"tls bytes, end to end"
                writer.close()
                await asyncio.sleep(0.3)
        finally:
            await closed(dest)
        # The proxy dialled the address it checked, on 443, and looked the listed name up once.
        assert world.dials == [(PUBLIC, 443)]
        assert world.lookups.count(LISTED) == 1
        assert received == [b"tls bytes, end to end"]
        [(decision, name, port, reason, up, down)] = parsed(r.lines)
        assert (decision, name, port) == ("allowed", LISTED, "443")
        assert (int(up), int(down)) == (21, len(HELLO) + 21), r.lines
        assert reason
    run(go())


def test_a_listed_name_is_compared_without_case(mod):
    async def go():
        dest, dport, _ = await destination()
        world = World({LISTED: [PUBLIC]}, {PUBLIC: dport})
        try:
            async with Run(mod, world) as r:
                reader, writer, status, _, _ = await r.ask(connect_head("API.Anthropic.COM:443"))
                assert status == 200
                writer.close()
        finally:
            await closed(dest)
        assert world.lookups[0] == LISTED
    run(go())


REFUSED_BEFORE_ANY_LOOKUP = [
    ("unlisted", connect_head("example.com:443"), 403),
    ("listed-port-80", connect_head(f"{LISTED}:80"), 403),
    ("listed-port-4430", connect_head(f"{LISTED}:4430"), 403),
    ("ipv4-literal", connect_head("160.79.104.10:443"), 403),
    ("ipv6-literal", connect_head("[2607:6bc0::10]:443"), 403),
    ("ipv6-loopback", connect_head("[::1]:443"), 403),
    ("numeric-name", connect_head("2130706433:443"), 400),
    ("trailing-dot", connect_head(f"{LISTED}.:443"), 400),
    ("no-port", connect_head(LISTED), 400),
    ("absolute-form-connect", connect_head(f"https://{LISTED}:443"), 400),
    ("plain-http-get", f"GET http://{LISTED}/ HTTP/1.1\r\nHost: {LISTED}\r\n\r\n".encode(), 405),
    ("origin-get", b"GET / HTTP/1.1\r\nHost: egress\r\n\r\n", 405),
    ("post", f"POST https://{LISTED}/v1/messages HTTP/1.1\r\n\r\n".encode(), 405),
    ("lower-case-connect", f"connect {LISTED}:443 HTTP/1.1\r\n\r\n".encode(), 405),
    ("http2", f"CONNECT {LISTED}:443 HTTP/2.0\r\n\r\n".encode(), 400),
    ("no-version", f"CONNECT {LISTED}:443\r\n\r\n".encode(), 400),
    ("double-space", f"CONNECT  {LISTED}:443 HTTP/1.1\r\n\r\n".encode(), 400),
    ("not-ascii", "CONNECT bücher.example:443 HTTP/1.1\r\n\r\n".encode(), 400),
    ("control-character", f"CONNECT {LISTED}\x1b:443 HTTP/1.1\r\n\r\n".encode(), 400),
    ("padded-port", connect_head(f"{LISTED}:000443"), 400),
]


@pytest.mark.parametrize("head, status", [c[1:] for c in REFUSED_BEFORE_ANY_LOOKUP],
                         ids=[c[0] for c in REFUSED_BEFORE_ANY_LOOKUP])
def test_everything_else_is_refused_with_the_fixed_body_before_any_lookup(mod, head, status):
    async def go():
        world = World({LISTED: [PUBLIC], "example.com": [PUBLIC]})
        async with Run(mod, world) as r:
            _, _, got, headers, body = await r.ask(head)
        assert (got, body) == (status, mod.REFUSAL_BODY)
        assert headers["content-length"] == str(len(mod.REFUSAL_BODY))
        assert headers["connection"] == "close"
        if status == 405:
            assert headers["allow"] == "CONNECT"
        assert world.lookups == [] and world.dials == []
        [(decision, *_rest)] = parsed(r.lines)
        assert decision == "refused"
    run(go())


def test_the_refusal_body_echoes_nothing_the_client_sent(mod):
    """One body for every refusal, a constant: no name, header or path the client sent."""
    assert isinstance(mod.REFUSAL_BODY, bytes) and mod.REFUSAL_BODY.endswith(b"\n")
    assert mod.REFUSAL_BODY.startswith(b"bp-egress: refused")
    assert b"{" not in mod.REFUSAL_BODY and b"%" not in mod.REFUSAL_BODY


def test_a_head_that_is_too_large_is_refused(mod):
    async def go():
        world = World({LISTED: [PUBLIC]})
        async with Run(mod, world) as r:
            head = connect_head(f"{LISTED}:443", "X-Pad: " + "a" * (mod.HEAD_LIMIT + 10))
            _, _, status, _, body = await r.ask(head)
        assert (status, body) == (400, mod.REFUSAL_BODY)
        assert world.lookups == []
    run(go())


def test_a_slow_head_is_refused_at_the_head_time_limit(mod):
    async def go():
        world = World({LISTED: [PUBLIC]})
        async with Run(mod, world, head_timeout=0.3) as r:
            reader, writer = await asyncio.open_connection("127.0.0.1", r.port)
            writer.write(b"CONNECT api.anth")
            await writer.drain()
            began = time.monotonic()
            answer = await asyncio.wait_for(reader.read(), 10)
            assert time.monotonic() - began < 5
            writer.close()
        assert answer.startswith(b"HTTP/1.1 408 ") and answer.endswith(mod.REFUSAL_BODY)
        assert world.lookups == []
    run(go())


@pytest.mark.parametrize("answers", [
    ["10.0.0.1"], ["169.254.169.254"], ["127.0.0.1"], ["100.64.0.7"], ["::1"],
    ["fe80::1"], ["::ffff:192.168.0.1"], [PUBLIC, "10.0.0.1"], ["10.0.0.1", PUBLIC],
    [PUBLIC6, "fd00::1"],
])
def test_a_listed_name_that_resolves_to_a_forbidden_address_is_refused(mod, answers):
    async def go():
        world = World({LISTED: answers}, {PUBLIC: 1, PUBLIC6: 1})
        async with Run(mod, world) as r:
            _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert (status, body) == (403, mod.REFUSAL_BODY)
        assert world.dials == []
        [(decision, name, port, reason, up, down)] = parsed(r.lines)
        assert (decision, name, port, up, down) == ("refused", LISTED, "443", "0", "0")
        bad = next(a for a in answers if mod.forbidden_address(a))
        assert bad in reason or str(ipaddress.ip_address(bad)) in reason, reason
    run(go())


def test_a_listed_name_that_resolves_to_a_stack_service_is_refused(mod):
    """Docker may hand out public-looking addresses (a user's address pool): an answer equal
    to what a compose service name resolves to is refused, even when it is global."""
    async def go():
        world = World({LISTED: [PUBLIC], "postgres": [PUBLIC]}, {PUBLIC: 1})
        async with Run(mod, world) as r:
            _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert (status, body) == (403, mod.REFUSAL_BODY)
        assert world.dials == []
        assert set(world.lookups) == {LISTED} | set(mod.STACK_NAMES)
        [(_, _, _, reason, _, _)] = parsed(r.lines)
        assert "stack service" in reason, reason
    run(go())


def test_a_listed_name_on_one_of_egress_own_networks_is_refused(mod):
    """Docker's resolver answers a compose name with its address on ONE network it shares
    with the asker, so a stack service's address on another shared network (front on edge and
    on egress-fixture, in the container test; front on edge and agent after S9), or the
    network's gateway (the Docker host), is not among STACK_NAMES' answers. Every address on
    a network egress is attached to is refused: a neighbour on a bridge is never the internet,
    whatever its address class."""
    async def go():
        world = World({LISTED: [PUBLIC], "front": ["11.0.0.20"]}, {PUBLIC: 1},
                      links=["11.0.0.0/24", "93.184.215.0/24"])
        async with Run(mod, world) as r:
            _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert (status, body) == (403, mod.REFUSAL_BODY)
        assert world.dials == []
        [(decision, _, _, reason, _, _)] = parsed(r.lines)
        assert decision == "refused" and PUBLIC in reason and "93.184.215.0/24" in reason, reason
        assert "stack service" in reason and "own networks" in reason, reason
    run(go())


def test_an_address_outside_egress_own_networks_still_tunnels(mod):
    """The control: the same global answer, with egress's networks elsewhere, is dialled."""
    async def go():
        dest, dport, _ = await destination()
        world = World({LISTED: [PUBLIC]}, {PUBLIC: dport}, links=["11.0.0.0/24", "10.231.0.0/27"])
        try:
            async with Run(mod, world) as r:
                reader, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                assert await asyncio.wait_for(reader.readexactly(len(HELLO)), 5) == HELLO
                writer.close()
        finally:
            await closed(dest)
        assert world.dials == [(PUBLIC, 443)]
    run(go())


def test_egress_refuses_when_it_cannot_read_its_own_networks(mod):
    """No route table, no tunnel: the check fails closed (502), nothing is dialled."""
    async def go():
        world = World({LISTED: [PUBLIC]}, {PUBLIC: 1},
                      links=FileNotFoundError(2, "No such file or directory"))
        async with Run(mod, world) as r:
            _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert (status, body) == (502, mod.REFUSAL_BODY)
        assert world.dials == []
        [(_, _, _, reason, _, _)] = parsed(r.lines)
        assert "own networks" in reason and "FileNotFoundError" in reason, reason
    run(go())


# A container's /proc/net/route (host byte order, as the kernel prints it on little-endian
# machines) and /proc/net/ipv6_route: a default route via a gateway, two on-link networks,
# a route via a gateway that is not on-link, and a route that is down.
ROUTE_V4 = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "eth0\t00000000\t0100E70A\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
    "eth0\t0000E70A\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
    "eth1\t0000000B\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
    "eth1\t0000A8C0\t0100000B\t0003\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
    "eth2\t000010AC\t00000000\t0000\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
)
Z = "0" * 32
ROUTE_V6 = (
    f"20010db8000000010000000000000000 40 {Z} 00 {Z} 00000100 00000001 00000000 00000001     eth0\n"
    f"00000000000000000000000000000000 00 {Z} 00 20010db8000000010000000000000001 00000400 "
    f"00000001 00000000 00000003     eth0\n"
    f"20010db8000000020000000000000000 40 {Z} 00 20010db8000000010000000000000001 00000400 "
    f"00000001 00000000 00000003     eth0\n"
    f"00000000000000000000000000000000 00 {Z} 00 {Z} ffffffff 00000001 00000000 00200200       lo\n"
)


def test_egress_own_networks_are_the_on_link_routes(mod):
    """Only routes that are up, have no gateway and are not the default: the networks egress
    reaches without a router, so every container on them and their gateway."""
    assert mod.parse_routes(ROUTE_V4, ROUTE_V6) == [
        ipaddress.ip_network("10.231.0.0/24"), ipaddress.ip_network("11.0.0.0/24"),
        ipaddress.ip_network("2001:db8:0:1::/64")]
    assert mod.parse_routes(ROUTE_V4, "") == [
        ipaddress.ip_network("10.231.0.0/24"), ipaddress.ip_network("11.0.0.0/24")]


@pytest.mark.parametrize("v4, v6", [
    ("Iface\tDestination\n" "eth0\tnothex\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n", ""),
    ("Iface\tDestination\n" "eth0\t0000E70A\n", ""),
    ("Iface\tDestination\n" "eth0\t0000E70A\t00000000\t0001\t0\t0\t0\t00FF00FF\t0\t0\t0\n", ""),
    (ROUTE_V4, "20010db8 40\n"),
    ("", ""),
])
def test_a_route_table_that_cannot_be_read_is_an_error(mod, v4, v6):
    """A line it cannot read, a non-contiguous mask or no header: ValueError (the request is
    then refused as for an unreadable table), never a narrower set of networks."""
    with pytest.raises(ValueError):
        mod.parse_routes(v4, v6)


def test_the_shipped_reader_uses_the_kernel_tables(mod):
    """The default reads the kernel's own tables, constants; the IPv6 one may be absent (a
    kernel without IPv6 has no IPv6 network)."""
    assert mod.ROUTE_TABLES == ("/proc/net/route", "/proc/net/ipv6_route")
    assert mod.Proxy(frozenset()).networks is mod.system_networks


@pytest.mark.parametrize("answer, route, status, needle", [
    (socket.gaierror(socket.EAI_NONAME, "unknown"), None, 502, "does not resolve"),
    ([], None, 502, "does not resolve"),
    (["not-an-address"], None, 502, "not an address"),
    ("hang", None, 504, "time"),
    ([PUBLIC], ConnectionRefusedError(111, "refused"), 502, "cannot connect"),
    ([PUBLIC], "hang", 504, "time"),
])
def test_an_unresolvable_or_unreachable_listed_name_is_a_gateway_error(mod, answer, route,
                                                                        status, needle):
    async def go():
        world = World({LISTED: answer}, {PUBLIC: route} if route is not None else {})
        async with Run(mod, world, resolve_timeout=0.3, connect_timeout=0.3) as r:
            _, _, got, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert (got, body) == (status, mod.REFUSAL_BODY)
        [(decision, _, _, reason, _, _)] = parsed(r.lines)
        assert decision == "refused" and needle in reason, reason
    run(go())


def test_every_checked_address_is_tried_in_order(mod):
    async def go():
        dest, dport, _ = await destination()
        world = World({LISTED: [PUBLIC6, PUBLIC]},
                      {PUBLIC6: ConnectionRefusedError(111, "refused"), PUBLIC: dport})
        try:
            async with Run(mod, world) as r:
                reader, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                assert await asyncio.wait_for(reader.readexactly(len(HELLO)), 5) == HELLO
                writer.close()
        finally:
            await closed(dest)
        assert world.dials == [(PUBLIC6, 443), (PUBLIC, 443)]
    run(go())


def test_the_log_never_holds_a_header_or_a_byte_of_the_tunnel(mod):
    # A fixture marker standing for a credential a client might send; it is no credential.
    marker = "EXAMPLE-marker-the-log-must-never-show"

    async def go():
        dest, dport, _ = await destination()
        world = World({LISTED: [PUBLIC]}, {PUBLIC: dport})
        try:
            async with Run(mod, world) as r:
                head = connect_head(f"{LISTED}:443", f"Proxy-Authorization: Basic {marker}",
                                    f"User-Agent: agent-{marker}", f"X-Forwarded-For: {marker}")
                reader, writer, status, _, _ = await r.ask(head)
                assert status == 200
                writer.write(f"tunnel {marker}".encode())
                await writer.drain()
                await asyncio.wait_for(reader.readexactly(len(HELLO)), 5)
                writer.close()
                await asyncio.sleep(0.3)
                _, _, status, _, body = await r.ask(
                    f"GET /{marker} HTTP/1.1\r\nCookie: {marker}\r\n\r\n".encode())
                assert status == 405 and marker.encode() not in body
        finally:
            await closed(dest)
        text = "\n".join(r.lines)
        assert marker not in text and "agent-" not in text and "Proxy-Authorization" not in text
        assert len(parsed(r.lines)) == 2
    run(go())


@pytest.mark.parametrize("target", ["evil\x1b[31m.example:443", "x" * 300 + ".com:443",
                                    "a b:443", "%41%42.example:443"])
def test_a_malformed_name_is_logged_as_a_dash(mod, target):
    async def go():
        async with Run(mod, World()) as r:
            await r.ask(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode("latin-1"))
        [(decision, name, _, _, _, _)] = parsed(r.lines)
        assert (decision, name) == ("refused", "-")
    run(go())


def test_repeated_refusals_are_counted_not_repeated(mod):
    """The gateway's probe and the service's check ask every few seconds; a looping client
    can ask thousands of times. The first refusal of a kind is logged in full, the rest are
    counted and logged as one line per window, with the name, port and reason."""
    async def go():
        async with Run(mod, World()) as r:
            for _ in range(4):
                await r.ask(connect_head("example.com:443"))
            await r.ask(connect_head("example.org:443"))
            assert len(r.lines) == 2
            r.proxy.flush_repeats()
            assert len(r.lines) == 3
            assert re.fullmatch(r'\S+ refused name=example\.com port=443 reason="[^"]+" '
                                r'repeated=3 window=\d+s', r.lines[2]), r.lines[2]
            r.proxy.flush_repeats()
            assert len(r.lines) == 3
            await r.ask(connect_head("example.com:443"))
            assert len(r.lines) == 4 and LOG_LINE.match(r.lines[3])
    run(go())


def test_the_tunnel_cap_refuses_one_more(mod):
    async def go():
        dest, dport, _ = await destination()
        world = World({LISTED: [PUBLIC]}, {PUBLIC: dport})
        try:
            async with Run(mod, world, tunnels=1) as r:
                reader, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                _, _, second, _, body = await r.ask(connect_head(f"{LISTED}:443"))
                assert (second, body) == (503, mod.REFUSAL_BODY)
                writer.close()
                await asyncio.sleep(0.3)
                _, w3, third, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert third == 200
                w3.close()
        finally:
            await closed(dest)
    run(go())


def test_an_idle_tunnel_is_closed_at_the_idle_limit(mod):
    async def go():
        dest, dport, _ = await destination()
        world = World({LISTED: [PUBLIC]}, {PUBLIC: dport})
        try:
            async with Run(mod, world, idle_timeout=0.4) as r:
                reader, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                began = time.monotonic()
                rest = await asyncio.wait_for(reader.read(), 10)
                assert rest == HELLO and time.monotonic() - began < 5
                writer.close()
                await asyncio.sleep(0.2)
        finally:
            await closed(dest)
        [(_, _, _, reason, _, _)] = parsed(r.lines)
        assert "idle" in reason, reason
    run(go())


def test_a_busy_tunnel_is_closed_at_the_total_limit(mod):
    async def go():
        dest, dport, _ = await destination()
        world = World({LISTED: [PUBLIC]}, {PUBLIC: dport})
        try:
            async with Run(mod, world, idle_timeout=5, total_timeout=0.8) as r:
                reader, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                began = time.monotonic()
                with pytest.raises((ConnectionError, OSError)):
                    for _ in range(100):
                        writer.write(b"x")
                        await writer.drain()
                        if not await asyncio.wait_for(reader.read(65536), 5):
                            raise ConnectionResetError("closed")
                        await asyncio.sleep(0.05)
                assert time.monotonic() - began < 4
                writer.close()
                await asyncio.sleep(0.2)
        finally:
            await closed(dest)
        [(_, _, _, reason, _, _)] = parsed(r.lines)
        assert "total" in reason, reason
    run(go())


def test_an_unforeseen_failure_is_a_refusal_logged_by_its_class_only(mod):
    """A failure the proxy did not foresee (here the resolver raises something no rule names)
    still gets the fixed 502 and one log line naming the exception's class, never its text or
    a traceback, which could quote what the client sent."""
    marker = "EXAMPLE-text-that-must-not-reach-the-log"

    class Broken(World):
        async def resolve(self, name: str) -> list[str]:
            self.lookups.append(name)
            raise RuntimeError(marker)

    async def go():
        unhandled: list[dict] = []
        asyncio.get_running_loop().set_exception_handler(lambda loop, ctx: unhandled.append(ctx))
        async with Run(mod, Broken()) as r:
            reader, writer = await asyncio.open_connection("127.0.0.1", r.port)
            writer.write(connect_head(f"{LISTED}:443"))
            await writer.drain()
            answer = await asyncio.wait_for(reader.read(), 10)
            writer.close()
            await asyncio.sleep(0.1)
        return answer, r.lines, unhandled

    answer, lines, unhandled = run(go())
    assert answer.startswith(b"HTTP/1.1 502 ") and answer.endswith(mod.REFUSAL_BODY), answer[:80]
    [(decision, name, _, reason, _, _)] = parsed(lines)
    assert (decision, name, reason) == ("refused", LISTED, "an internal error: RuntimeError")
    assert marker not in "\n".join(lines)
    assert unhandled == []


# --- the real script, run as a process -----------------------------------------------------

SHIPPED_LISTEN = 'LISTEN = ("127.0.0.1", 3128)\n'
SHIPPED_ALLOW_LIST = 'ALLOW_LIST = "/opt/bp/etc/egress/allow"\n'


def proxy_copy(tmp_path: Path, port: int, allow: Path) -> Path:
    """The shipped script with only its two constants pointed at a test port and list."""
    text = PROXY.read_text()
    assert text.count(SHIPPED_LISTEN) == 1 and text.count(SHIPPED_ALLOW_LIST) == 1
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    copy = d / "egress-proxy"
    copy.write_text(text.replace(SHIPPED_LISTEN, f'LISTEN = ("127.0.0.1", {port})\n')
                    .replace(SHIPPED_ALLOW_LIST, f'ALLOW_LIST = "{allow}"\n'))
    return copy


def start_proxy(copy: Path, env: dict[str, str] | None = None,
                cwd: Path | None = None) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-I", str(copy)],
                            env=env if env is not None else {"PATH": "/usr/bin:/bin"},
                            cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def wait_listening(port: int, proc: subprocess.Popen, within_s: float = 15) -> None:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        assert proc.poll() is None, proc.communicate(timeout=5)
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("the proxy did not listen")


def stop(proc: subprocess.Popen) -> tuple[int, str]:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=15)
    return proc.returncode, out


def raw_request(port: int, head: bytes, timeout: float = 15) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.sendall(head)
        chunks = []
        while data := s.recv(65536):
            chunks.append(data)
        return b"".join(chunks)


class Trap:
    """A listener that counts connections: what a hostile proxy variable would point at."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.hits = 0
        self.running = True
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            self.hits += 1
            conn.close()

    def close(self):
        self.running = False
        self.thread.join(5)
        self.sock.close()


def test_the_proxy_never_follows_a_client_chosen_upstream_proxy(tmp_path):
    """Hostile proxy variables, a planted module on PYTHONPATH and next to the script: the
    proxy still looks the name up itself and never connects to the variables' listener."""
    allow = tmp_path / "allow"
    allow.write_text("egress-test.invalid\n")
    port = free_port()
    copy = proxy_copy(tmp_path, port, allow)
    planted = tmp_path / "planted"
    planted.mkdir()
    for d in (planted, copy.parent):
        (d / "ipaddress.py").write_text("raise SystemExit('planted module imported')\n")
    trap = Trap()
    hostile = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(planted)}
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY",
                "all_proxy"):
        hostile[var] = f"http://127.0.0.1:{trap.port}"
    hostile["NO_PROXY"] = ""
    proc = start_proxy(copy, hostile, cwd=planted)
    try:
        wait_listening(port, proc)
        answer = raw_request(port, connect_head("egress-test.invalid:443"))
        assert answer.startswith((b"HTTP/1.1 502 ", b"HTTP/1.1 504 ")), answer[:80]
        answer = raw_request(port, connect_head("example.com:443"))
        assert answer.startswith(b"HTTP/1.1 403 "), answer[:80]
    finally:
        code, out = stop(proc)
        trap.close()
    assert trap.hits == 0
    assert "planted" not in out
    assert code == 0, out


def test_the_proxy_refuses_to_start_on_a_bad_list(tmp_path):
    allow = tmp_path / "allow"
    allow.write_text("*.anthropic.com\n")
    port = free_port()
    proc = subprocess.run([sys.executable, "-I", str(proxy_copy(tmp_path, port, allow))],
                          capture_output=True, text=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin"})
    assert proc.returncode == 2, proc.stderr
    lines = proc.stderr.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith("egress-proxy: not started: "), lines
    assert "wildcard" in lines[0]
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()


def test_the_proxy_starts_with_the_shipped_list_and_stops_on_sigterm(tmp_path):
    port = free_port()
    proc = start_proxy(proxy_copy(tmp_path, port, ALLOW))
    try:
        wait_listening(port, proc)
        answer = raw_request(port, b"GET / HTTP/1.1\r\n\r\n")
        assert answer.startswith(b"HTTP/1.1 405 ")
    finally:
        code, out = stop(proc)
    assert code == 0, out
    first = out.splitlines()[0]
    assert first.startswith(f"egress-proxy: listening on 127.0.0.1:{port}; 5 names on port 443: ")
    for name in PINNED:
        assert name in first


# --- the service: run, check, probe ------------------------------------------------------


def test_run_execs_the_proxy_and_sets_nothing():
    text = RUN.read_text()
    assert text.startswith("#!/bin/sh\n") and os.access(RUN, os.X_OK)
    lines = [line for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    assert lines == ["exec 2>&1", "cd /", "exec /opt/bp/libexec/egress-proxy"]


SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 3128)\n'
SHIPPED_CHECK_PROXY = 'PROXY = "/opt/bp/libexec/egress-proxy"\n'
SHIPPED_CHECK_LIST = 'ALLOW_LIST = "/opt/bp/etc/egress/allow"\n'


def check_copy(tmp_path: Path, port: int, allow: Path = ALLOW) -> Path:
    text = CHECK.read_text()
    for line in (SHIPPED_ENDPOINT, SHIPPED_CHECK_PROXY, SHIPPED_CHECK_LIST):
        assert text.count(line) == 1, line
    copy = tmp_path / "check"
    copy.write_text(text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n')
                    .replace(SHIPPED_CHECK_PROXY, f'PROXY = "{PROXY}"\n')
                    .replace(SHIPPED_CHECK_LIST, f'ALLOW_LIST = "{allow}"\n'))
    return copy


def run_check(copy: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(copy)], capture_output=True, text=True,
                          timeout=30, env={"PATH": "/usr/bin:/bin"})


def test_check_has_one_fixed_endpoint_and_reads_no_destination_variable():
    text = CHECK.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n") and os.access(CHECK, os.X_OK)
    for line in (SHIPPED_ENDPOINT, SHIPPED_CHECK_PROXY, SHIPPED_CHECK_LIST):
        assert text.count(line) == 1, line
    assert re.findall(r"environ(?:\.get)?\(\s*\"([A-Z_]+)\"", text) == ["BP_CHECK_REQUEST_TIMEOUT"]
    assert "getenv" not in text


def test_check_green_against_the_proxy(tmp_path):
    port = free_port()
    proc = start_proxy(proxy_copy(tmp_path, port, ALLOW))
    try:
        wait_listening(port, proc)
        result = run_check(check_copy(tmp_path, port))
    finally:
        stop(proc)
    assert (result.returncode, result.stdout) == (
        0, "egress: ok: 5 names on port 443; other methods and unlisted names refused\n"), result


class Impostor(http.server.BaseHTTPRequestHandler):
    """A listener that is not the proxy: it answers ``mode``."""

    mode = "ok"
    refusal = b""

    def log_message(self, *args):
        pass

    def answer(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.mode == "ok":
            self.answer(200, b"ok\n")
        else:
            self.answer(405, self.refusal)

    def do_CONNECT(self):  # noqa: N802
        self.answer(200, b"")


@pytest.mark.parametrize("mode, needle", [("ok", "GET / answered 200"),
                                          ("connects", "an unlisted name was not refused")])
def test_check_red_when_the_listener_is_not_the_proxy(mod, tmp_path, mode, needle):
    Impostor.mode = mode
    Impostor.refusal = mod.REFUSAL_BODY
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Impostor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = run_check(check_copy(tmp_path, server.server_address[1]))
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode == 1 and result.stdout.startswith("egress: ")
    assert needle in result.stdout, result.stdout


def test_check_red_when_nothing_listens_or_the_list_is_bad(tmp_path):
    result = run_check(check_copy(tmp_path, free_port()))
    assert result.returncode == 1 and "is it running?" in result.stdout, result.stdout
    bad = tmp_path / "bad-allow"
    bad.write_text("*.example.com\n")
    result = run_check(check_copy(tmp_path, free_port(), bad))
    assert result.returncode == 1 and "wildcard" in result.stdout, result.stdout


def test_the_relay_probe_asks_for_the_fixed_refusal(mod):
    """The gateway's probe is a GET, which the proxy refuses: so egress's probe declares the
    refusal, 405 with a marker from the fixed body, which only this proxy answers."""
    probe = load_module("stack_gateway", GATEWAY).read_probe(SERVICE / "data" / "probe")
    assert probe.path == "/" and probe.statuses == (405,)
    assert probe.contains.encode() in mod.REFUSAL_BODY
    assert probe.contains.startswith("bp-egress: refused")


def test_the_image_build_checks_the_list_is_root_s_and_read_only():
    """Root 0644 in a root 0755 directory, checked in the build; the proxy and its check are
    among the files no service user may write."""
    text = re.sub(r"\\\n", " ", (IMAGE / "Dockerfile").read_text())
    runs = [line for line in text.splitlines() if line.startswith("RUN ")]
    check = [r for r in runs if "/opt/bp/etc/egress/allow" in r]
    assert len(check) == 1, check
    assert "stat -c '%u:%g:%a' /opt/bp/etc/egress/allow" in check[0], check[0]
    assert '"0:0:644"' in check[0] and '"0:0:755"' in check[0], check[0]
    executables = [r for r in runs if "missing or not executable" in r]
    assert len(executables) == 1 and "/opt/bp/libexec/egress-proxy" in executables[0]
