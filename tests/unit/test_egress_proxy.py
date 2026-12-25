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
# subscription and reach the model API, and (Task 4.9) the one registry the install gate at
# governance--v0.3.8 looks packages up in. Telemetry (Datadog), error reporting, update storage
# before 2.1.116 (storage.googleapis.com), plugin and marketplace hosts (GitHub, npm,
# raw.githubusercontent.com), connectors, documentation, SSO-organisation sign-in
# (sso.claude.com) and package downloads (O6: files.pythonhosted.org, registry.npmjs.org; no
# pip or npm in the image, spec open call N9 (b)) are not on it.
PINNED = {
    "downloads.claude.ai": "O2",   # the pinned binary and its manifest (Task 4.1)
    "claude.ai": "O3",             # claude.ai account sign-in
    "claude.com": "O3",            # sign-in opens a claude.com page that redirects to claude.ai
    "platform.claude.com": "O3",   # OAuth token exchange, refresh and revocation
    "api.anthropic.com": "O4",     # model requests
    "pypi.org": "O5",              # the install gate's lookups (PyPI's JSON API; Task 4.9)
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


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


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
                 own=(), ptr: dict | None = None, on_network: dict | None = None):
        self.answers = dict(answers or {})
        self.routes = dict(routes or {})
        # egress's own addresses, as the kernel gives them: (interface, network, address or
        # None), or the exception reading the tables raises. None of them by default.
        self.own = own
        # The embedded resolver: reverse answers by address, and "<name>.<network>" answers
        # (a list, an exception, or "hang"); a name not in the map does not exist.
        self.ptr = dict(ptr or {})
        self.on_network = dict(on_network or {})
        self.lookups: list[str] = []
        self.network_lookups: list[str] = []
        self.dials: list[tuple[str, int]] = []
        self.mod = None

    def interfaces(self) -> list:
        if isinstance(self.own, BaseException):
            raise self.own
        return [self.mod.Own(iface, ipaddress.ip_network(net),
                             ipaddress.ip_address(addr) if addr else None)
                for iface, net, addr in self.own]

    async def answer_of(self, table: dict, key: str):
        answer = table.get(key)
        if answer is None:
            raise self.mod.NoSuchName(key)
        if isinstance(answer, BaseException):
            raise answer
        if answer == "hang":
            await asyncio.sleep(3600)
        return list(answer)

    async def reverse(self, address: str) -> list[str]:
        return await self.answer_of(self.ptr, address)

    async def network_lookup(self, name: str, version: int) -> list[str]:
        self.network_lookups.append(name)
        return await self.answer_of(self.on_network, name)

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
        world.mod = mod
        self.proxy = mod.Proxy(frozenset(allow), resolve=world.resolve, connect=world.connect,
                               interfaces=world.interfaces, reverse=world.reverse,
                               network_lookup=world.network_lookup, log=self.lines.append,
                               **limits)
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


# --- egress's own networks (m4 diagnosis B; decided 2026-11-18, docs/m4-test-rules.md) -----
#
# Measured in egress on a fixture stack (project bp-test-48004c09719e): Docker's resolver
# answers "front" with front's address on edge only, "front.<project>_egress-fixture" with
# 11.0.0.20; the embedded resolver's reverse answer for each of egress's own addresses is
# "<container>.<project>_<network>."; the C library's reverse lookup gives the container's
# host name from /etc/hosts instead ("322073c07d95"). The worlds below are that stack.

P = "bp-test-48004c09719e"
EDGE, FIXTURE = f"{P}_edge", f"{P}_egress-fixture"
OWN = [("eth3", "10.231.156.32/27", "10.231.156.34"), ("eth0", "11.0.0.0/24", "11.0.0.5")]
PTR = {"10.231.156.34": [f"{P}-egress.{EDGE}."], "11.0.0.5": [f"{P}-egress.{FIXTURE}."]}
ON_NETWORK = {f"egress.{EDGE}": ["10.231.156.34"], f"egress.{FIXTURE}": ["11.0.0.5"],
              f"front.{EDGE}": ["10.231.156.35"], f"front.{FIXTURE}": ["11.0.0.20"]}
BARE = {"front": ["10.231.156.35"], "egress": ["10.231.156.34"]}
FIXTURE_LISTED = "11.0.0.10"     # fixture-listed: on egress-fixture, no stack service
FRONT_SECOND = "11.0.0.20"       # front's address on egress-fixture, its second network


def fixture_world(listed: list[str], ptr=None, on_network=None, own=None, routes=None):
    return World({**BARE, LISTED: listed}, routes or {},
                 own=OWN if own is None else own, ptr=PTR if ptr is None else ptr,
                 on_network=ON_NETWORK if on_network is None else on_network)


def own_network_lines(lines: list[str]) -> list[str]:
    """The proxy's notes on an own network it cannot name (not request lines)."""
    return [line for line in lines if re.search(r"Z own network \S+ on \S+ cannot be named ", line)]


def request_lines(lines: list[str]) -> list[tuple]:
    notes = own_network_lines(lines)
    return parsed([line for line in lines if line not in notes])


def test_a_stack_service_s_address_on_a_second_network_is_refused(mod):
    """front's address on egress-fixture is not among the bare names' answers (front ->
    its edge address): it is found as front.<project>_egress-fixture and refused (403)."""
    async def go():
        world = fixture_world([FRONT_SECOND], routes={FRONT_SECOND: 1})
        async with Run(mod, world) as r:
            _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert (status, body) == (403, mod.REFUSAL_BODY)
        assert world.dials == []
        [(decision, _, _, reason, _, _)] = request_lines(r.lines)
        assert decision == "refused" and FRONT_SECOND in reason and "stack service" in reason
        assert own_network_lines(r.lines) == []
        # Every stack name on every own network, and the bare names as before.
        assert set(world.network_lookups) == {f"{n}.{net}" for n in mod.STACK_NAMES
                                              for net in (EDGE, FIXTURE)}
        assert set(world.lookups) == {LISTED} | set(mod.STACK_NAMES)
    run(go())


def test_a_neighbour_on_an_own_network_that_is_no_stack_service_still_tunnels(mod):
    """The control, as the container suite's positive controls: fixture-listed sits on
    egress-fixture, a network egress joins, and is no stack service: it is dialled."""
    async def go():
        dest, dport, _ = await destination()
        world = fixture_world([FIXTURE_LISTED], routes={FIXTURE_LISTED: dport})
        try:
            async with Run(mod, world) as r:
                reader, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                assert await asyncio.wait_for(reader.readexactly(len(HELLO)), 5) == HELLO
                writer.close()
        finally:
            await closed(dest)
        assert world.dials == [(FIXTURE_LISTED, 443)]
        assert own_network_lines(r.lines) == []
    run(go())


UNNAMED = {
    "no-reverse-answer": {"11.0.0.5": None},
    "libc-host-name": {"11.0.0.5": ["322073c07d95"]},
    "reverse-times-out": {"11.0.0.5": "hang"},
    "reverse-fails": {"11.0.0.5": OSError(101, "Network is unreachable")},
    "not-docker-form": {"11.0.0.5": ["-x.bad name."]},
    "self-check-fails": {"11.0.0.5": [f"{P}-egress.{P}_other."]},
}


@pytest.mark.parametrize("ptr", list(UNNAMED.values()), ids=list(UNNAMED))
def test_an_own_network_that_cannot_be_named_is_refused_whole(mod, ptr):
    """Fail closed: when egress-fixture's name cannot be learned (no reverse answer, the C
    library's host-name form, a time limit, a failure, another shape, or a name whose
    egress.<network> is not egress's address), every address in 11.0.0.0/24 is refused, even
    one that is no stack service, and one line names the interface. Elsewhere (PUBLIC) the
    proxy still tunnels."""
    table = {k: v for k, v in {**PTR, **ptr}.items() if v is not None}

    async def go():
        dest, dport, _ = await destination()
        world = fixture_world([FIXTURE_LISTED], ptr=table,
                              routes={FIXTURE_LISTED: dport, PUBLIC: dport})
        try:
            async with Run(mod, world) as r:
                _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
                world.answers[LISTED] = [PUBLIC]
                reader, writer, second, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                writer.close()
        finally:
            await closed(dest)
        assert (status, body) == (403, mod.REFUSAL_BODY)
        assert second == 200
        assert world.dials == [(PUBLIC, 443)]
        first = request_lines(r.lines)[0]
        assert first[0] == "refused" and "11.0.0.0/24 (eth0)" in first[3], first
        notes = own_network_lines(r.lines)
        assert len(notes) == 1 and "11.0.0.0/24 on eth0" in notes[0], r.lines
        # The edge network was named, so its stack names were asked; egress-fixture's not.
        assert f"front.{EDGE}" in world.network_lookups
        assert not [n for n in world.network_lookups if n.endswith(f".{FIXTURE}")
                    and not n.startswith("egress.")]
        assert says_nothing_a_client_sent(notes[0])
    run(go())


def says_nothing_a_client_sent(line: str) -> bool:
    """A note on an own network says nothing a client sent (no name, no header)."""
    return LISTED not in line and "CONNECT" not in line and "Host" not in line


@pytest.mark.parametrize("failure", ["hang", OSError(110, "Connection timed out"),
                                     RuntimeError("an unforeseen resolver failure")],
                         ids=["times-out", "fails", "unforeseen"])
def test_a_network_lookup_that_fails_refuses_not_allows(mod, failure):
    """front.<project>_egress-fixture does not answer (a time limit or a failure, not "no
    such name"): front's second address is refused, never dialled. A failure the proxy did
    not foresee is its fixed 502, as for every unforeseen failure."""
    async def go():
        world = fixture_world([FRONT_SECOND], routes={FRONT_SECOND: 1},
                              on_network={**ON_NETWORK, f"front.{FIXTURE}": failure})
        async with Run(mod, world) as r:
            _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert status in (403, 502) and body == mod.REFUSAL_BODY
        assert status == (502 if isinstance(failure, RuntimeError) else 403)
        assert world.dials == []
    run(go())


def test_the_unnamed_network_is_logged_once_while_it_stays_unnamed(mod):
    async def go():
        world = fixture_world([PUBLIC], ptr={"10.231.156.34": PTR["10.231.156.34"]},
                              routes={PUBLIC: 1})
        async with Run(mod, world) as r:
            for _ in range(3):
                await r.ask(connect_head(f"{LISTED}:443"))
        assert len(own_network_lines(r.lines)) == 1, r.lines
    run(go())


@pytest.mark.parametrize("own", [FileNotFoundError(2, "No such file or directory"),
                                 ValueError("the route table has no header")],
                         ids=["no-table", "unreadable-table"])
def test_egress_refuses_when_it_cannot_read_its_own_networks(mod, own):
    """No route table, no tunnel: refused (502), nothing dialled."""
    async def go():
        world = fixture_world([PUBLIC], own=own, routes={PUBLIC: 1})
        async with Run(mod, world) as r:
            _, _, status, _, body = await r.ask(connect_head(f"{LISTED}:443"))
        assert (status, body) == (502, mod.REFUSAL_BODY)
        assert world.dials == []
        [(_, _, _, reason, _, _)] = request_lines(r.lines)
        assert "own networks" in reason and own.__class__.__name__ in reason, reason
    run(go())


def test_an_own_address_the_kernel_does_not_give_refuses_its_network(mod):
    """An on-link route with no source address of egress inside it: the network is refused
    whole (its services cannot be asked for)."""
    async def go():
        world = fixture_world([FIXTURE_LISTED], own=[OWN[0], ("eth0", "11.0.0.0/24", None)],
                              routes={FIXTURE_LISTED: 1})
        async with Run(mod, world) as r:
            _, _, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
        assert status == 403 and world.dials == []
        assert "no address" in own_network_lines(r.lines)[0]
    run(go())


# --- the stack lookups' pace and reuse (DNS speed must not refuse egress) -------------------
#
# Measured on a home network: Docker's embedded resolver forwards a name it does not hold to
# the upstream DNS one at a time, about 50 ms each (1/5/10/15/30 lookups at once took
# 82/243/467/672/1409 ms; 62 at once all passed the 2 s limit).


class SerialWorld(World):
    """Docker's embedded resolver as measured: every lookup (bare, reverse, on a network)
    waits its turn and takes ``delay`` seconds. ``peak`` is the most lookups begun and not
    yet answered at once (queued or asked); ``calls`` counts them all."""

    def __init__(self, *args, delay: float, **kwargs):
        super().__init__(*args, **kwargs)
        self.delay = delay
        self.queue: asyncio.Lock | None = None
        self.in_flight = 0
        self.peak = 0
        self.calls = 0

    async def serially(self, ask, *args):
        if self.queue is None:
            self.queue = asyncio.Lock()
        self.calls += 1
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            async with self.queue:
                await asyncio.sleep(self.delay)
                return await ask(*args)
        finally:
            self.in_flight -= 1

    async def resolve(self, name: str) -> list[str]:
        return await self.serially(super().resolve, name)

    async def network_lookup(self, name: str, version: int) -> list[str]:
        return await self.serially(super().network_lookup, name, version)

    async def reverse(self, address: str) -> list[str]:
        return await self.serially(super().reverse, address)


def many_networks(count: int):
    """``count`` own networks egress can name: (own, ptr, on_network) for a World."""
    own, ptr, on_network = [], {}, {}
    for i in range(count):
        net, address = f"{P}_net{i}", f"11.0.{i}.5"
        own.append((f"eth{i}", f"11.0.{i}.0/24", address))
        ptr[address] = [f"{P}-egress.{net}."]
        on_network[f"egress.{net}"] = [address]
    return own, ptr, on_network


def test_a_slow_serial_resolver_does_not_close_egress_s_networks(mod, monkeypatch):
    """Five own networks: 5 reverse, 5 egress.<network>, 23 bare and 115 "<name>.<network>"
    lookups, through a resolver that answers one at a time. The shipped pace (50 ms each, a
    2 s limit) is scaled by 5 to keep the test short (10 ms, 0.4 s): 40 lookups fit in one
    limit, so a burst of all of them at once (each timed from when it was begun) passes its
    limit in the queue and closes networks. A few at a time, each timed from its slot, every
    lookup answers, no network is closed and the listed name tunnels."""
    assert mod.STACK_RESOLVE_TIMEOUT_S == 2
    monkeypatch.setattr(mod, "STACK_RESOLVE_TIMEOUT_S", 0.4)
    own, ptr, on_network = many_networks(5)

    async def go():
        dest, dport, _ = await destination()
        world = SerialWorld({LISTED: [PUBLIC]}, {PUBLIC: dport}, own=own, ptr=ptr,
                            on_network=on_network, delay=0.01)
        try:
            async with Run(mod, world) as r:
                reader, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                assert status == 200
                assert await asyncio.wait_for(reader.readexactly(len(HELLO)), 5) == HELLO
                writer.close()
        finally:
            await closed(dest)
        return world, r

    world, r = run(go())
    stack_calls = world.calls - world.lookups.count(LISTED)
    assert stack_calls >= 125, stack_calls
    assert own_network_lines(r.lines) == [], r.lines
    assert world.dials == [(PUBLIC, 443)]
    # Never more stack lookups at the resolver than there are slots.
    assert world.peak <= mod.STACK_LOOKUPS_AT_ONCE, world.peak


def test_a_stack_lookup_s_time_limit_starts_when_it_takes_a_slot(mod, monkeypatch):
    """A resolver that serves STACK_LOOKUPS_AT_ONCE lookups at once, each just under the
    limit: three times as many lookups all answer, because each limit starts with its slot."""
    monkeypatch.setattr(mod, "STACK_RESOLVE_TIMEOUT_S", 0.5)
    slots = mod.STACK_LOOKUPS_AT_ONCE
    state = {"in": 0, "peak": 0}

    async def go():
        workers = asyncio.Semaphore(slots)

        async def ask(*_args):
            state["in"] += 1
            state["peak"] = max(state["peak"], state["in"])
            try:
                async with workers:
                    await asyncio.sleep(0.4)
                    return [PUBLIC]
            finally:
                state["in"] -= 1

        proxy = mod.Proxy(frozenset(), resolve=ask, network_lookup=ask, reverse=ask)
        return await asyncio.gather(
            *(proxy.on_network(f"front.{FIXTURE}", 4) for _ in range(2 * slots)),
            *(proxy.bare("front") for _ in range(slots)))

    assert run(go()) == [[PUBLIC]] * (3 * slots)
    assert state["peak"] == slots


def stack_lookups(world: World) -> int:
    """The stack lookups made so far (every lookup but the listed name's own)."""
    return len(world.network_lookups) + len(world.lookups) - world.lookups.count(LISTED)


def test_the_stack_addresses_are_reused_within_the_cache_time(mod):
    """Two requests within STACK_CACHE_S ask the stack names once; the reused addresses still
    refuse a stack service. Past STACK_CACHE_S they are asked again."""
    assert mod.Proxy(frozenset()).clock is time.monotonic
    now = [1000.0]

    async def go():
        dest, dport, _ = await destination()
        world = fixture_world([PUBLIC], routes={PUBLIC: dport, FRONT_SECOND: 1})
        try:
            async with Run(mod, world, clock=lambda: now[0]) as r:
                _, writer, first, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                writer.close()
                asked = stack_lookups(world)
                now[0] += mod.STACK_CACHE_S - 1
                world.answers[LISTED] = [FRONT_SECOND]
                _, _, second, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                reused = stack_lookups(world)
                now[0] += 1
                world.answers[LISTED] = [PUBLIC]
                _, writer, third, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                writer.close()
        finally:
            await closed(dest)
        return world, r, (first, second, third), asked, reused

    world, r, statuses, asked, reused = run(go())
    assert statuses == (200, 403, 200)
    assert asked > 0 and reused == asked
    assert stack_lookups(world) == 2 * asked
    assert world.lookups.count(LISTED) == 3
    [refused] = [line for line in request_lines(r.lines) if line[0] == "refused"]
    assert "stack service" in refused[3], r.lines


def test_the_stack_addresses_are_asked_again_when_egress_s_networks_change(mod):
    """The own networks are read for every request: another set of them asks again, and the
    set learned last is then reused."""
    async def go():
        dest, dport, _ = await destination()
        world = fixture_world([PUBLIC], routes={PUBLIC: dport})
        counts = []
        try:
            async with Run(mod, world, clock=lambda: 1000.0) as r:
                for own in (OWN, OWN[:1], OWN[:1], OWN):
                    world.own = own
                    _, writer, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                    writer.close()
                    assert status == 200
                    counts.append(stack_lookups(world))
        finally:
            await closed(dest)
        return counts

    first, second, third, fourth = run(go())
    assert 0 < first < second
    assert third == second
    assert fourth > third


def test_a_refused_network_is_never_reused(mod):
    """A lookup that fails closes egress-fixture: the next request asks again (and is still
    refused), so a failure is never hidden. Once it answers, that result is reused."""
    async def go():
        world = fixture_world([FRONT_SECOND], routes={FRONT_SECOND: 1},
                              on_network={**ON_NETWORK, f"front.{FIXTURE}":
                                          OSError(110, "Connection timed out")})
        statuses, asks = [], []
        async with Run(mod, world, clock=lambda: 1000.0) as r:
            for i in range(4):
                if i == 2:
                    world.on_network[f"front.{FIXTURE}"] = [FRONT_SECOND]
                _, _, status, _, _ = await r.ask(connect_head(f"{LISTED}:443"))
                statuses.append(status)
                asks.append(world.network_lookups.count(f"front.{FIXTURE}"))
        return world, r, statuses, asks

    world, r, statuses, asks = run(go())
    assert statuses == [403] * 4 and world.dials == []
    assert asks == [1, 2, 3, 3]
    # Identical refusals are counted, not repeated: one line for each reason.
    [closed_why, stack_why] = [line[3] for line in request_lines(r.lines)]
    assert "cannot name" in closed_why and "stack service" in stack_why, r.lines


# egress's /proc/net/route on the fixture stack, as measured (eth3 edge with the default
# route, eth2 agent, eth1 install, eth0 egress-fixture; trailing blanks as the kernel pads).
ROUTE_MEASURED = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT" + " " * 55 + "\n"
    "eth3\t00000000\t219CE70A\t0003\t0\t0\t0\t00000000\t0\t0\t0" + " " * 79 + "\n"
    "eth2\t009CE70A\t00000000\t0001\t0\t0\t0\tE0FFFFFF\t0\t0\t0" + " " * 79 + "\n"
    "eth3\t209CE70A\t00000000\t0001\t0\t0\t0\tE0FFFFFF\t0\t0\t0" + " " * 79 + "\n"
    "eth1\t409CE70A\t00000000\t0001\t0\t0\t0\tE0FFFFFF\t0\t0\t0" + " " * 79 + "\n"
    "eth0\t0000000B\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0" + " " * 79 + "\n")
IF_INET6_MEASURED = "00000000000000000000000000000001 01 80 10 80       lo\n"


def test_own_networks_are_the_on_link_routes_of_the_kernel_table(mod):
    """Up, no gateway (the default route is not a network of egress's)."""
    assert mod.parse_route_table(ROUTE_MEASURED) == [
        ("eth2", ipaddress.ip_network("10.231.156.0/27")),
        ("eth3", ipaddress.ip_network("10.231.156.32/27")),
        ("eth1", ipaddress.ip_network("10.231.156.64/27")),
        ("eth0", ipaddress.ip_network("11.0.0.0/24"))]
    assert mod.parse_address_table_v6(IF_INET6_MEASURED) == []
    line = "20010db8000000010000000000000005 0c 40 00 80     eth1\n"
    assert mod.parse_address_table_v6(IF_INET6_MEASURED + line) == [
        mod.Own("eth1", ipaddress.ip_network("2001:db8:0:1::/64"),
                ipaddress.ip_address("2001:db8:0:1::5"))]


@pytest.mark.parametrize("text", [
    "",
    "Iface\tDestination\n" "eth0\tnothex\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n",
    "Iface\tDestination\tGateway\n" "eth0\t0000E70A\n",
    "Iface\tDestination\tGateway\n" "eth0\t0000E70A\t00000000\t0001\t0\t0\t0\t00FF00FF\t0\t0\t0\n",
    "Iface\tDestination\tGateway\n" "eth0\tnothex!!\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n",
], ids=["empty", "no-header", "short-line", "non-contiguous-mask", "not-hex"])
def test_a_route_table_that_cannot_be_read_is_an_error(mod, text):
    """ValueError (the request is then refused), never a shorter list of networks."""
    with pytest.raises(ValueError):
        mod.parse_route_table(text)


def test_a_reverse_answer_names_a_network_only_in_docker_s_form(mod):
    assert mod.network_candidates(f"{P}-egress.{P}_agent.") == [f"{P}_agent"]
    # Dots are allowed in both parts: every split is a candidate, the SELF_NAME check picks.
    assert mod.network_candidates("my.egress.net.x") == ["egress.net.x", "net.x", "x"]
    for bad in ("322073c07d95", "", ".", "-a.b", "a..", "a.b c", "ä.b", "a/b.c"):
        assert mod.network_candidates(bad) == [], bad


def dns_reply(ident: int, qname: str, qtype: int, records=(), flags: int = 0x8180,
              qd: int = 1) -> bytes:
    def wire(name: str) -> bytes:
        return b"".join(bytes([len(x)]) + x.encode() for x in name.rstrip(".").split(".")) + b"\0"
    out = b"".join(v.to_bytes(2, "big") for v in (ident, flags, qd, len(records), 0, 0))
    out += wire(qname) + qtype.to_bytes(2, "big") + b"\0\1"
    for rtype, rdata in records:
        out += b"\xc0\x0c" + rtype.to_bytes(2, "big") + b"\0\1" + (600).to_bytes(4, "big")
        out += len(rdata).to_bytes(2, "big") + rdata
    return out


def ptr_rdata(name: str) -> bytes:
    return b"".join(bytes([len(x)]) + x.encode() for x in name.rstrip(".").split(".")) + b"\0"


REV = "5.0.0.11.in-addr.arpa"


def test_dns_answers_reads_the_embedded_resolver_s_reply(mod):
    ptr = f"{P}-egress.{FIXTURE}."
    reply = dns_reply(7, REV, 12, [(12, ptr_rdata(ptr))])
    assert mod.dns_answers(reply, 7, REV, 12) == [ptr]
    a = dns_reply(9, f"front.{FIXTURE}", 1, [(1, bytes([11, 0, 0, 20])), (5, b"\0")])
    assert mod.dns_answers(a, 9, f"front.{FIXTURE}", 1) == ["11.0.0.20"]
    assert mod.dns_answers(dns_reply(9, "x.y", 1), 9, "x.y", 1) == []
    with pytest.raises(mod.NoSuchName):
        mod.dns_answers(dns_reply(9, "x.y", 1, flags=0x8183), 9, "x.y", 1)


@pytest.mark.parametrize("reply", [
    dns_reply(7, REV, 12, flags=0x8182),                   # SERVFAIL
    dns_reply(7, REV, 12, flags=0x8380),                   # truncated
    dns_reply(8, REV, 12),                                 # another query's identifier
    dns_reply(7, REV, 12, flags=0x0100),                   # a query, not a reply
    dns_reply(7, "6.0.0.11.in-addr.arpa", 12),             # another question
    dns_reply(7, REV, 1),                                  # another type
    dns_reply(7, REV, 12, qd=0),
    dns_reply(7, REV, 12, [(12, b"\xc0\xff")]),            # a pointer out of the reply
    dns_reply(7, REV, 12, [(12, b"\x05ab")]),              # a cut label
    dns_reply(7, REV, 12, [(12, b"\xc0\x0c")])[:-1],        # a cut record
    b"\0\7\x81",
], ids=["servfail", "truncated", "other-id", "not-a-reply", "other-question", "other-type",
        "no-question", "bad-pointer", "cut-label", "cut-record", "short"])
def test_dns_answers_refuses_anything_but_a_plain_answer(mod, reply):
    with pytest.raises(mod.DnsFailure):
        mod.dns_answers(reply, 7, REV, 12)


def test_dns_answers_survives_a_pointer_loop(mod):
    reply = dns_reply(7, REV, 12, [(12, b"\x01a\xc0\x00")])
    loop = reply[:12] + b"\xc0\x0c" + reply[12:]
    with pytest.raises(mod.DnsFailure):
        mod.dns_name(b"\xc0\x00", 0)
    with pytest.raises(mod.DnsFailure):
        mod.dns_answers(loop, 7, REV, 12)


class FakeResolver:
    """A UDP resolver on loopback: answers each query with ``reply(query)``, after first
    sending one datagram with another identifier."""

    def __init__(self, reply):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.address = self.sock.getsockname()
        self.reply = reply
        self.queries: list[bytes] = []
        self.running = True
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self):
        while self.running:
            try:
                data, peer = self.sock.recvfrom(4096)
            except OSError:
                continue
            self.queries.append(data)
            ident = int.from_bytes(data[:2], "big")
            self.sock.sendto(((ident + 1) % 65536).to_bytes(2, "big") + b"\x81\x80" + b"\0" * 8, peer)
            answer = self.reply(data)
            if answer is not None:
                self.sock.sendto(answer, peer)

    def close(self):
        self.running = False
        self.thread.join(5)
        self.sock.close()


def test_the_reverse_lookup_asks_the_embedded_resolver_directly(mod, monkeypatch):
    """system_reverse asks EMBEDDED_DNS (never the C library, which answers from /etc/hosts)
    for the address's reverse name; a datagram with another identifier is ignored."""
    ptr = f"{P}-egress.{FIXTURE}."

    def reply(query: bytes) -> bytes:
        ident = int.from_bytes(query[:2], "big")
        return dns_reply(ident, REV, 12, [(12, ptr_rdata(ptr))])

    server = FakeResolver(reply)
    monkeypatch.setattr(mod, "EMBEDDED_DNS", server.address)
    try:
        got = asyncio.run(asyncio.wait_for(mod.system_reverse("11.0.0.5"), 5))
    finally:
        server.close()
    assert got == [ptr]
    [query] = server.queries
    assert query[2:4] == b"\x01\x00" and b"\x015\x010\x010\x0211\x07in-addr\x04arpa\0" in query


def test_a_network_lookup_asks_a_or_aaaa_of_the_embedded_resolver(mod, monkeypatch):
    def reply(query: bytes) -> bytes | None:
        ident = int.from_bytes(query[:2], "big")
        qtype = int.from_bytes(query[-4:-2], "big")
        if qtype == 1:
            return dns_reply(ident, f"front.{FIXTURE}", 1, [(1, bytes([11, 0, 0, 20]))])
        return dns_reply(ident, f"front.{FIXTURE}", 28, flags=0x8183)

    server = FakeResolver(reply)
    monkeypatch.setattr(mod, "EMBEDDED_DNS", server.address)
    try:
        got = asyncio.run(asyncio.wait_for(mod.system_network_lookup(f"front.{FIXTURE}", 4), 5))
        with pytest.raises(mod.NoSuchName):
            asyncio.run(asyncio.wait_for(mod.system_network_lookup(f"front.{FIXTURE}", 6), 5))
    finally:
        server.close()
    assert got == ["11.0.0.20"]


def test_a_resolver_that_never_answers_is_a_time_limit_not_an_answer(mod, monkeypatch):
    server = FakeResolver(lambda query: None)
    monkeypatch.setattr(mod, "EMBEDDED_DNS", server.address)
    try:
        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(asyncio.wait_for(mod.system_reverse("11.0.0.5"), 0.5))
    finally:
        server.close()


def test_the_shipped_proxy_learns_its_networks_from_the_kernel_and_docker_s_resolver(mod):
    """Constants only: the kernel's tables, Docker's embedded resolver, its own compose name.
    The process uses these defaults (amain builds Proxy(allow) with nothing else)."""
    assert mod.ROUTE_TABLE == "/proc/net/route"
    assert mod.ADDRESS_TABLE_V6 == "/proc/net/if_inet6"
    assert mod.EMBEDDED_DNS == ("127.0.0.11", 53)
    assert mod.SELF_NAME == "egress" and mod.SELF_NAME in mod.STACK_NAMES
    proxy = mod.Proxy(frozenset())
    assert proxy.interfaces is mod.system_interfaces
    assert proxy.reverse is mod.system_reverse
    assert proxy.network_lookup is mod.system_network_lookup
    amain = ast.get_source_segment(PROXY.read_text(), next(
        n for n in ast.parse(PROXY.read_text()).body
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "amain"))
    assert "proxy = Proxy(allow)\n" in amain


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
    assert first.startswith(f"egress-proxy: listening on 127.0.0.1:{port}; 6 names on port 443: ")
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
        0, "egress: ok: 6 names on port 443; other methods and unlisted names refused\n"), result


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
