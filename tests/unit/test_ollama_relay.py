"""The Ollama relay (Task 2.2, M10), offline: its own container since the merge of Milestone 3.

Owner ruling: in release one the only outbound traffic of memory and memory-dashboard is to
Ollama, at the one address the operator sets (BP_OLLAMA_URL, empty and off by default).
Milestone 3 made front Caddy alone, with no s6, so the relay that was front's third s6
longrun is now the one service of its own container, ollama-relay: the -python-services
image, uid 7109, started by stack-gateway, no secret mounted, on edge (the way out) and
internal (decision made autonomously on 2026-11-18, pending the owner's review;
docs/design.md, the containers table). It carries the same rules:
- the address: http or https, a host and a port, nothing else (no user name or password,
  path, query or fragment); never a name of the stack, the relay's own loopback, a link-local
  or multicast address, nor, at each connection, an address any stack name resolves to;
- callers: the gateway lets in only the names its BP_GATEWAY_ALLOW lists (memory and
  memory-dashboard, and bphome for the light) and relays them to the relay's loopback port;
  the relay serves loopback peers only, so nothing reaches it around the gateway;
- requests: only Ollama's API routes memory and its dashboard use, one request per
  connection, forwarded with an allow-list of headers (so no credential header ever leaves)
  and the upstream's Host; the answer streams back unchanged; GET /relay/status is the
  relay's own, never forwarded, for its check and its gateway's probe;
- the relay reads one variable, BP_OLLAMA_URL, and then empties its environment; every
  other value (listen address, routes) is a constant. Off, it still listens, answers its
  status route "off" and every other request 503, and dials nothing.
"""

from __future__ import annotations

import asyncio
import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
IMAGE = REPO / "images" / "python-services"
OPT = IMAGE / "rootfs" / "opt" / "bp"
RELAY = OPT / "libexec" / "ollama-relay"
SERVICE = OPT / "services" / "ollama-relay"
RUN = SERVICE / "run"
CHECK = SERVICE / "data" / "check"
PROBE = SERVICE / "data" / "probe"
GATEWAY = OPT / "libexec" / "stack-gateway"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_compose_config import base, services  # noqa: E402

SHIPPED_LISTEN = 'LISTEN = ("127.0.0.1", 11434)\n'
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 11434)\n'


def load(path: Path = RELAY, name: str = "ollama_relay"):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


try:
    relay_mod = load()
except FileNotFoundError:  # before M10's commit: every test below fails on its own
    relay_mod = None


# --- the address ------------------------------------------------------------------------


@pytest.mark.parametrize("value, want", [
    ("http://ollama.example:11434", ("http", "ollama.example", 11434)),
    ("  http://ollama.example:11434/  \n", ("http", "ollama.example", 11434)),
    ("https://ollama.example", ("https", "ollama.example", 443)),
    ("http://ollama.example", ("http", "ollama.example", 80)),
    ("HTTP://Ollama.Example:11434", ("http", "ollama.example", 11434)),
    ("http://192.168.1.20:11434", ("http", "192.168.1.20", 11434)),
    ("http://[2001:db8::1]:11434", ("http", "2001:db8::1", 11434)),
    ("http://host.docker.internal:11434", ("http", "host.docker.internal", 11434)),
])
def test_the_address_is_a_scheme_a_host_and_a_port(value, want):
    up = relay_mod.parse_url(value)
    assert (up.scheme, up.host, up.port) == want


@pytest.mark.parametrize("value, reason", [
    ("", "no Ollama address is set"),
    ("   ", "no Ollama address is set"),
    ("ftp://ollama.example", "must start with http:// or https://"),
    ("ollama.example:11434", "must start with http:// or https://"),
    ("http://admin:hunter2hunter2@ollama.example:11434", "user name or password"),
    ("http://hunter2hunter2@ollama.example", "user name or password"),
    ("http://ollama.example:11434/api", "no path, query or fragment"),
    ("http://ollama.example:11434/?x=1", "no path, query or fragment"),
    ("http://ollama.example:11434/#f", "no path, query or fragment"),
    ("http://ollama.example:11434;x", "neither a name nor an address"),
    ("http://ollama .example", "neither a name nor an address"),
    ("http://ollama.example:0", "port outside 1-65535"),
    ("http://ollama.example:99999", "port outside 1-65535"),
    ("http://ollama.example:port", "port outside 1-65535"),
    ("http://localhost:11434", "the relay's own loopback"),
    ("http://127.0.0.1:11434", "the relay's own loopback"),
    ("http://127.8.0.1:11434", "the relay's own loopback"),
    ("http://[::1]:11434", "the relay's own loopback"),
    ("http://0.0.0.0:11434", "not a host"),
    ("http://224.0.0.1:11434", "not a host"),
    ("http://169.254.169.254", "link-local"),
    ("http://[fe80::1]:11434", "link-local"),
    ("http://memory:11434", "a service inside the stack"),
    ("http://memory-dashboard:8180", "a service inside the stack"),
    ("http://front:11434", "a service inside the stack"),
    ("http://ollama-relay:8180", "a service inside the stack"),
    ("http://bphome:8180", "a service inside the stack"),
    ("http://qdrant:6333", "a service inside the stack"),
    ("http://" + "a" * 300 + ".example", "too long"),
])
def test_anything_else_is_refused_with_a_reason_that_never_repeats_a_password(value, reason):
    with pytest.raises(ValueError) as exc:
        relay_mod.parse_url(value)
    assert reason in str(exc.value)
    assert "hunter2" not in str(exc.value)


def test_the_stack_names_are_revision_8_s_compose_services():
    """Every compose service (and so every container name the relay could be pointed at)
    is refused as an upstream; the list is pinned to compose, so a new service joins it."""
    assert relay_mod.STACK_NAMES == frozenset(services(base()))


def test_the_callers_are_exactly_the_containers_that_call_ollama():
    """The relay binds its own loopback; its gateway relays :8180 to it, for memory and
    memory-dashboard, which call Ollama, workspace, whose validation-gate judge calls it
    (Task 4.3, spec M4 open call N15 a), and bphome, which reads every gateway's health for
    its light (an allow list covers both of a gateway's listeners). Nobody else."""
    assert relay_mod.ALLOW == ("memory", "memory-dashboard", "memory-mcp", "workspace")
    assert relay_mod.callers() == "memory, memory-dashboard, memory-mcp and workspace"
    assert relay_mod.LISTEN == ("127.0.0.1", 11434)
    env = services(base())["ollama-relay"]["environment"]
    assert env["BP_GATEWAY_FORWARD"] == f"8180:{relay_mod.LISTEN[1]}"
    assert env["BP_GATEWAY_ALLOW"].split(",") == ["bphome", *relay_mod.ALLOW]
    # Both callers' launchers send Ollama requests to the relay's gateway, a constant of each.
    want = '"OLLAMA_URL": "http://ollama-relay:8180"'
    for launcher in (REPO / "images" / "node-services" / "rootfs" / "opt" / "bp" / "libexec" / "memory-serve",
                     REPO / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec"
                     / "memory-dashboard-serve"):
        assert want in launcher.read_text(), launcher
    assert '"OLLAMA_HOST": "http://ollama-relay:8180"' in (
        REPO / "images" / "node-services" / "rootfs" / "opt" / "bp" / "libexec" / "memory-serve").read_text()


def test_only_ollama_s_api_routes_that_memory_uses_are_forwarded():
    assert relay_mod.ROUTES == frozenset({
        ("GET", "/api/tags"), ("GET", "/api/version"), ("POST", "/api/show"),
        ("POST", "/api/embed"), ("POST", "/api/embeddings"), ("POST", "/api/generate")})
    assert relay_mod.FORWARDED_HEADERS == ("content-type", "accept")


# --- the relay, in process ----------------------------------------------------------------


class Upstream(http.server.BaseHTTPRequestHandler):
    """A stand-in for Ollama: records each request; /api/generate streams three lines.
    ``connections`` counts every connection it accepts, parsed or not."""
    protocol_version = "HTTP/1.1"
    seen: list = []
    connections = 0

    def log_message(self, *a):
        pass

    def _record(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        Upstream.seen.append({"method": self.command, "path": self.path,
                              "headers": {k.lower(): v for k, v in self.headers.items()},
                              "body": body})

    def do_GET(self):
        self._record()
        self.send_json(200, {"models": [{"name": "nomic-embed-text"}]})

    def do_POST(self):
        self._record()
        if self.path == "/api/generate":
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            for i in range(3):
                line = json.dumps({"response": f"part {i}", "done": i == 2}).encode() + b"\n"
                self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                self.wfile.flush()
                time.sleep(0.05)
            self.wfile.write(b"0\r\n\r\n")
            return
        self.send_json(200, {"embedding": [0.25, 0.5, 0.75]})

    def send_json(self, status, doc):
        data = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)


class V6Server(http.server.ThreadingHTTPServer):
    """The stand-in listens on ::1, so its address is not the caller's (127.0.0.1), which is
    memory's in the name table: the relay refuses an upstream at any stack name's address."""
    address_family = socket.AF_INET6

    def verify_request(self, request, client_address):
        Upstream.connections += 1
        return True


def names_relay():
    """The shipped relay with a name table instead of Docker's DNS (for the stack's names and
    the upstream's), and its own loopback allowed as an upstream (the stand-in listens
    there). Callers are not looked up: the shipped peer rule (loopback) applies."""

    class NamesRelay(relay_mod.Relay):
        names: dict = {}
        looked_up: list = []

        async def addresses(self, name: str, port: int = 0) -> list[str]:
            self.looked_up.append(name)
            return list(self.names.get(name, ()))

        def forbidden(self, ip) -> str | None:
            return None if ip.is_loopback else super().forbidden(ip)

    return NamesRelay


@pytest.fixture
def stack():
    Upstream.seen = []
    Upstream.connections = 0
    up = V6Server(("::1", 0), Upstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    loop = asyncio.new_event_loop()
    upstream = relay_mod.parse_url("http://ollama.example:11434")
    relay = names_relay()(upstream)
    relay.names = {"memory": {"10.9.9.8"}, "memory-dashboard": {"10.9.9.9"},
                   "ollama.example": {"::1"}}
    relay.looked_up = []
    relay.upstream_port = up.server_address[1]
    # What asyncio would log as "Unhandled exception in client_connected_cb" (a traceback).
    relay.loop_errors = []
    loop.set_exception_handler(lambda _loop, ctx: relay.loop_errors.append(
        (ctx.get("message"), repr(ctx.get("exception")))))
    ready = threading.Event()
    holder = {}

    async def start():
        holder["server"] = await asyncio.start_server(relay.handle, "127.0.0.1", 0)
        ready.set()

    thread = threading.Thread(target=lambda: (loop.run_until_complete(start()), loop.run_forever()),
                              daemon=True)
    thread.start()
    ready.wait(5)
    port = holder["server"].sockets[0].getsockname()[1]
    yield relay, port
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    up.shutdown()
    up.server_close()


def raw(port: int, data: bytes, timeout: float = 5) -> bytes:
    """Everything the relay answers; a reset (closed with the request unread) is no answer."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        out = b""
        try:
            s.sendall(data)
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    return out
                out += chunk
        except ConnectionResetError:
            return out


def post(path: str, body: bytes, extra: str = "") -> bytes:
    return (f"POST {path} HTTP/1.1\r\nHost: ollama-relay:8180\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n{extra}\r\n").encode() + body


def test_an_allowed_caller_s_request_reaches_ollama_without_any_credential_header(stack):
    relay, port = stack
    body = json.dumps({"model": "nomic-embed-text", "prompt": "hello"}).encode()
    out = raw(port, post("/api/embeddings", body,
                         "Authorization: Bearer hunter2hunter2\r\nCookie: session=hunter2\r\n"
                         "X-Api-Key: hunter2hunter2\r\napi-key: hunter2hunter2\r\n"
                         "Proxy-Authorization: Basic aHVudGVyMg==\r\nAccept: application/json\r\n"))
    assert out.startswith(b"HTTP/1.1 200 "), out[:200]
    assert out.endswith(json.dumps({"embedding": [0.25, 0.5, 0.75]}).encode())
    (req,) = Upstream.seen
    assert (req["method"], req["path"], req["body"]) == ("POST", "/api/embeddings", body)
    assert req["headers"]["host"] == "ollama.example:11434"
    assert set(req["headers"]) == {"host", "content-type", "accept", "content-length",
                                   "connection", "user-agent"}
    assert "hunter2" not in json.dumps(req["headers"])


def test_a_streamed_answer_passes_through_unchanged(stack):
    relay, port = stack
    body = json.dumps({"model": "m", "prompt": "p"}).encode()
    out = raw(port, post("/api/generate", body))
    head, _, rest = out.partition(b"\r\n\r\n")
    assert b"Transfer-Encoding: chunked" in head
    assert rest.count(b'"response"') == 3 and rest.endswith(b"0\r\n\r\n")


@pytest.mark.parametrize("peer, allowed", [
    ("127.0.0.1", True), ("::1", True), ("127.8.0.1", True), ("::ffff:127.0.0.1", True),
    ("10.9.9.8", False), ("172.18.0.5", False), ("::ffff:10.9.9.8", False), ("", False),
    ("fe80::1%eth0", False), ("memory", False),
])
def test_only_a_loopback_peer_is_served_and_no_caller_name_is_looked_up(peer, allowed):
    """Behind stack-gateway every allowed caller arrives from loopback (the gateway's relay);
    an address of the network can only be one that went around the gateway."""
    relay = names_relay()(None)
    relay.looked_up = []
    assert asyncio.run(relay.peer_allowed(peer)) is allowed
    assert relay.looked_up == []


def test_a_caller_that_is_not_on_loopback_gets_no_answer(stack, capsys):
    """The shipped peer rule, on a connection the test makes look non-loopback."""
    relay, port = stack
    real = relay_mod.address
    relay.peer_allowed = lambda peer: asyncio.sleep(0, result=False)
    out = raw(port, b"GET /api/tags HTTP/1.1\r\nHost: ollama-relay:8180\r\n\r\n")
    assert out == b""
    assert Upstream.seen == [] and relay_mod.address is real


@pytest.mark.parametrize("request_line", [
    b"POST /api/pull HTTP/1.1", b"DELETE /api/delete HTTP/1.1", b"POST /api/create HTTP/1.1",
    b"POST /api/push HTTP/1.1", b"GET /api/generate HTTP/1.1", b"GET / HTTP/1.1",
    b"GET /api/tags?x=1 HTTP/1.1", b"GET http://evil.example/api/tags HTTP/1.1",
    b"CONNECT evil.example:443 HTTP/1.1", b"GET /api/../api/tags HTTP/1.1",
])
def test_any_other_route_is_refused_and_nothing_reaches_ollama(stack, request_line):
    relay, port = stack
    out = raw(port, request_line + b"\r\nHost: ollama-relay:8180\r\nContent-Length: 0\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403 "), out[:200]
    assert b"the relay forwards only Ollama's API" in out
    assert Upstream.seen == []


# The review's reproduction (t22c, finding 1), sent as memory: an allowed route whose Accept
# value carries bare LFs, so a server that ends a line at LF (Ollama's Go net/http) reads a
# second, pipelined request (DELETE, with its own Authorization) after the first.
SMUGGLED = (b"GET /api/tags HTTP/1.1\r\nAccept: x\nContent-Length: 0\n\nDELETE /api/delete HTTP/1.1\n"
            b"Host: o\nAuthorization: Bearer z\nX: y\r\n\r\n")


@pytest.mark.parametrize("head", [
    b"POST /api/embed HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n",
    b"POST /api/embed HTTP/1.1\r\nContent-Length: 999999999\r\n\r\n",
    b"POST /api/embed HTTP/1.1\r\nContent-Length: 2\r\nContent-Length: 3\r\n\r\nab",
    b"garbage\r\n\r\n",
    SMUGGLED,
], ids=["chunked", "too-large", "two-lengths", "garbage", "smuggled"])
def test_a_malformed_or_oversized_request_is_refused(stack, head):
    relay, port = stack
    out = raw(port, head)
    assert re.match(rb"HTTP/1\.1 (400|411|413) ", out), out[:200]
    assert Upstream.seen == [] and Upstream.connections == 0


CONTROL = b"a control character in the request head"


@pytest.mark.parametrize("head", [
    SMUGGLED,
    # In a header value: a bare LF, a bare CR, NUL, DEL, ESC, VT, FF.
    b"GET /api/tags HTTP/1.1\r\nAccept: application/json\nX: y\r\n\r\n",
    b"GET /api/tags HTTP/1.1\r\nAccept: application/json\rX: y\r\n\r\n",
    b"GET /api/tags HTTP/1.1\r\nAccept: application/\x00json\r\n\r\n",
    b"GET /api/tags HTTP/1.1\r\nAccept: application/json\x7f\r\n\r\n",
    b"GET /api/tags HTTP/1.1\r\nUser-Agent: a\x1bb\r\n\r\n",
    b"GET /api/tags HTTP/1.1\r\nX-Note: a\x0bb\x0cc\r\n\r\n",
    # A header the relay never forwards is held to the same rule: the head is refused whole.
    b"GET /api/tags HTTP/1.1\r\nX-Note: a\nGET /api/delete HTTP/1.1\r\n\r\n",
    # In a header name: NUL, a bare LF, a bare CR.
    b"GET /api/tags HTTP/1.1\r\nAcc\x00ept: application/json\r\n\r\n",
    b"GET /api/tags HTTP/1.1\r\nX\nAccept: application/json\r\n\r\n",
    b"GET /api/tags HTTP/1.1\r\nX\rAccept: application/json\r\n\r\n",
    # In the request line: NUL, a bare LF, a bare CR, DEL, HTAB.
    b"GET /api/tags\x00 HTTP/1.1\r\n\r\n",
    b"GET /api/tags HTTP/1.1\nAccept: application/json\r\n\r\n",
    b"GET /api/tags HTTP/1.1\rAccept: application/json\r\n\r\n",
    b"GET /api/tags\x7f HTTP/1.1\r\n\r\n",
    b"GET\t/api/tags HTTP/1.1\r\n\r\n",
], ids=["smuggled", "value-lf", "value-cr", "value-nul", "value-del", "value-esc",
        "value-vt-ff", "unforwarded-lf", "name-nul", "name-lf", "name-cr",
        "line-nul", "line-lf", "line-cr", "line-del", "line-tab"])
def test_a_control_byte_anywhere_in_the_head_is_a_400_and_nothing_reaches_ollama(stack, head):
    """Finding 1 of the t22c review: the head is split on CRLF only, so a bare LF or CR (or a
    NUL) inside a line was sent upstream. Every byte below 0x20 but the CRLF line ends (and
    HTAB inside a header line) and every DEL is refused with 400 before anything is dialled:
    the stand-in Ollama gets no connection at all."""
    relay, port = stack
    out = raw(port, head)
    assert out.startswith(b"HTTP/1.1 400 "), out[:200]
    assert CONTROL in out
    assert Upstream.seen == [] and Upstream.connections == 0


def test_htab_inside_a_header_line_is_not_a_control_character(stack):
    """HTAB is the one control byte a header line may hold (as white space around a value or
    inside one): such a request is served, with the forwarded value trimmed."""
    relay, port = stack
    out = raw(port, b"GET /api/tags HTTP/1.1\r\nHost: ollama-relay:8180\r\nAccept:\tapplication/json\t\r\n"
                     b"X-Note: a\tb\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 200 "), out[:200]
    (req,) = Upstream.seen
    assert req["headers"]["accept"] == "application/json"


@pytest.mark.parametrize("name, value", [
    ("Content-Type", "application/json"),
    ("Content-Type", "application/json; charset=utf-8"),
    ("Content-Type", "text/plain;charset=UTF-8"),
    ("Content-Type", 'text/plain; charset="utf-8"'),
    ("Accept", "*/*"),
    ("Accept", "application/json"),
    ("Accept", "application/json, text/plain;q=0.9, */*;q=0.1"),
    ("Accept", "application/x-ndjson,application/json"),
])
def test_a_media_type_in_content_type_or_accept_is_forwarded_as_sent(stack, name, value):
    relay, port = stack
    body = b'{"model": "m"}'
    out = raw(port, (f"POST /api/show HTTP/1.1\r\nHost: ollama-relay:8180\r\n{name}: {value}\r\n"
                     f"Content-Length: {len(body)}\r\n\r\n").encode() + body)
    assert out.startswith(b"HTTP/1.1 200 "), out[:200]
    (req,) = Upstream.seen
    assert req["headers"][name.lower()] == value


@pytest.mark.parametrize("name, value", [
    ("Accept", "x"),
    ("Accept", ""),
    ("Accept", "application/json garbage"),
    ("Accept", "application/json,"),
    ("Accept", "application/json; q"),
    ("Accept", "text/html, (comment)"),
    ("Content-Type", "application/json, text/plain"),
    ("Content-Type", "application/json;;"),
    ("Content-Type", "application/json; charset=utf 8"),
    ("Content-Type", 'text/plain; charset="utf-8'),
    ("Content-Type", "application/json\xa0"),
    ("Content-Type", "application/js\xe9on"),
    ("Content-Type", "application/json x-smuggle: 1"),
])
def test_a_content_type_or_accept_that_is_not_a_media_type_is_a_400(stack, name, value):
    """The two forwarded headers are held to RFC 9110's media-type grammar (Accept: a list of
    media ranges with parameters): anything else is a 400, and nothing is dialled. Only
    space and HTAB around a value are trimmed."""
    relay, port = stack
    out = raw(port, (f"GET /api/tags HTTP/1.1\r\nHost: ollama-relay:8180\r\n{name}: {value}\r\n\r\n")
              .encode("latin-1"))
    assert out.startswith(b"HTTP/1.1 400 "), out[:200]
    assert b"a malformed Content-Type or Accept" in out
    assert Upstream.seen == [] and Upstream.connections == 0


@pytest.mark.parametrize("length", [
    b"\xb2", b"\xb9\xb2", b"5" * 4301, b"9" * 5000, b"1" * 11, b"00000000001", b"+5", b"-1",
    b"5 5", b"0x10", b"", b"\xa05",
], ids=["superscript-two", "superscripts", "int-limit", "huge", "eleven-digits",
        "eleven-with-zeros", "plus", "minus", "inner-space", "hex", "empty", "nbsp"])
def test_a_content_length_that_is_not_one_to_ten_ascii_digits_is_a_400(stack, length):
    """Finding 2 of the t22c review: str.isdigit() took "²" (latin-1 0xB2), and int() then
    raised ValueError, as it does past 4300 digits; nothing caught it, so asyncio logged a
    traceback with the caller's input and the caller got no answer. Only 1 to 10 ASCII
    digits are a length; anything else is a 400, nothing is dialled and nothing escapes."""
    relay, port = stack
    out = raw(port, b"POST /api/embed HTTP/1.1\r\nHost: ollama-relay:8180\r\nContent-Type: application/json\r\n"
                    b"Content-Length: " + length + b"\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 400 "), out[:200]
    assert b"a malformed Content-Length" in out
    assert Upstream.seen == [] and Upstream.connections == 0
    assert relay.loop_errors == []


def test_ten_digits_are_a_length_and_past_the_limit_a_413(stack):
    relay, port = stack
    out = raw(port, b"POST /api/embed HTTP/1.1\r\nHost: ollama-relay:8180\r\nContent-Length: 0000000002\r\n\r\nab")
    assert out.startswith(b"HTTP/1.1 200 "), out[:200]
    assert Upstream.seen[0]["body"] == b"ab"
    out = raw(port, b"POST /api/embed HTTP/1.1\r\nHost: ollama-relay:8180\r\nContent-Length: 9999999999\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 413 "), out[:200]
    assert len(Upstream.seen) == 1 and relay.loop_errors == []


def test_an_unreachable_ollama_is_a_fixed_502_quickly(stack):
    relay, port = stack
    s = socket.socket(socket.AF_INET6)
    s.bind(("::1", 0))
    relay.upstream_port = s.getsockname()[1]
    s.close()
    started = time.monotonic()
    out = raw(port, b"GET /api/tags HTTP/1.1\r\nHost: ollama-relay:8180\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 502 ") and b"Ollama is not reachable through the relay" in out
    assert time.monotonic() - started < relay_mod.CONNECT_TIMEOUT_S + 1


def test_an_upstream_that_resolves_into_the_stack_is_never_dialled(stack):
    """A name can be re-pointed after start: at each connection the relay refuses an upstream
    address that any stack name resolves to (here: memory's), and dials nothing."""
    relay, port = stack
    relay.names = {**relay.names, "ollama.example": {"10.9.9.9"}, "qdrant": {"10.9.9.9"}}
    out = raw(port, b"GET /api/tags HTTP/1.1\r\nHost: ollama-relay:8180\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 502 ")
    assert Upstream.seen == []


# --- W34 (2026-11-24): every allowed address, IPv4 first, until one answers ------------------


def dial_log(monkeypatch, unreachable=()):
    """Record every address the relay dials; one in UNREACHABLE fails as an address with no
    route does (EHOSTUNREACH), the others are dialled for real."""
    import errno
    real = relay_mod.asyncio.open_connection
    dialled = []

    async def open_connection(host, port, **kw):
        dialled.append(host)
        if host in unreachable:
            raise OSError(errno.EHOSTUNREACH, "No route to host")
        return await real(host, port, **kw)

    monkeypatch.setattr(relay_mod.asyncio, "open_connection", open_connection)
    return dialled


TAGS = b"GET /api/tags HTTP/1.1\r\nHost: ollama-relay:8180\r\n\r\n"


def test_the_candidates_are_ipv4_first_in_the_resolver_s_order_each_once():
    relay = names_relay()(relay_mod.parse_url("http://ollama.example:11434"))
    relay.names = {"ollama.example": ["2001:db8::2", "10.0.0.5", "2001:db8::1", "10.0.0.6",
                                      "10.0.0.5", "::ffff:10.0.0.7"]}
    got = asyncio.run(relay.targets())
    assert [str(ip) for ip in got] == ["10.0.0.5", "10.0.0.6", "10.0.0.7", "2001:db8::2"]
    assert relay_mod.MAX_CANDIDATES == 4


def test_the_resolver_s_order_is_kept_not_a_set_s():
    """addresses() is a list in getaddrinfo's order: a set iterated in one order for the life
    of the process, and the relay took the same IPv6 address for every request."""
    relay = relay_mod.Relay(relay_mod.parse_url("http://ollama.example:11434"))
    answer_ = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fdc4:f303:9324::254", 11434, 0, 0)),
               (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.65.254", 11434)),
               (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fdc4:f303:9324::254", 11434, 0, 0))]

    async def go():
        loop = asyncio.get_running_loop()

        async def getaddrinfo(*a, **kw):
            return answer_

        loop.getaddrinfo = getaddrinfo
        return await relay.addresses("host.docker.internal", 11434)

    assert asyncio.run(go()) == ["fdc4:f303:9324::254", "192.168.65.254"]


def test_an_ipv6_first_answer_with_no_ipv6_route_still_reaches_ollama_over_ipv4(
        stack, monkeypatch, capsys):
    """The 4.6 case (W34): host.docker.internal answers its IPv6 address first, and IPv6 has no
    route. The relay dials the IPv4 address first and never the IPv6 one, request after
    request, and says once that it connected over IPv4."""
    relay, port = stack
    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    try:
        relay.upstream_port = up.server_address[1]
        relay.names = {**relay.names, "ollama.example": ["2001:db8::1", "127.0.0.1"]}
        dialled = dial_log(monkeypatch, unreachable={"2001:db8::1"})
        for _ in range(3):
            out = raw(port, TAGS)
            assert out.startswith(b"HTTP/1.1 200 "), out[:200]
        assert dialled == ["127.0.0.1"] * 3
        err = capsys.readouterr().err
        assert err == f"ollama-relay: Ollama at {relay.upstream.url}: connected over IPv4 (127.0.0.1)\n", err
    finally:
        up.shutdown()
        up.server_close()
    assert relay.loop_errors == []


def test_an_address_that_does_not_answer_is_logged_and_the_next_one_is_tried(
        stack, monkeypatch, capsys):
    relay, port = stack
    relay.names = {**relay.names, "ollama.example": ["::1", "192.0.2.7"]}
    dialled = dial_log(monkeypatch, unreachable={"192.0.2.7"})
    out = raw(port, TAGS)
    assert out.startswith(b"HTTP/1.1 200 "), out[:200]
    assert dialled == ["192.0.2.7", "::1"] and len(Upstream.seen) == 1
    err = capsys.readouterr().err
    assert err == (f"ollama-relay: Ollama at {relay.upstream.url}: connected over IPv6 (::1), "
                   "after IPv4 192.0.2.7 OSError\n"), err
    # The same fall-over again is not logged again: one line per change of address.
    assert raw(port, TAGS).startswith(b"HTTP/1.1 200 ") and capsys.readouterr().err == ""


def test_when_every_address_fails_it_is_one_fixed_502_after_trying_each(
        stack, monkeypatch, capsys):
    relay, port = stack
    relay.names = {**relay.names, "ollama.example": ["2001:db8::5", "192.0.2.7", "192.0.2.8",
                                                     "192.0.2.9", "192.0.2.10", "192.0.2.11"]}
    dialled = dial_log(monkeypatch, unreachable=set(relay.names["ollama.example"]))
    started = time.monotonic()
    out = raw(port, TAGS)
    assert out.startswith(b"HTTP/1.1 502 ") and b"Ollama is not reachable through the relay" in out
    assert time.monotonic() - started < relay_mod.MAX_CANDIDATES * relay_mod.CONNECT_TIMEOUT_S + 1
    # At most MAX_CANDIDATES, IPv4 first: the IPv6 one is fifth, so it is not tried.
    assert dialled == ["192.0.2.7", "192.0.2.8", "192.0.2.9", "192.0.2.10"]
    err = capsys.readouterr().err
    assert err == (f"ollama-relay: Ollama at {relay.upstream.url} is not reachable: Unreachable "
                   "(tried IPv4 192.0.2.7 OSError, IPv4 192.0.2.8 OSError, IPv4 192.0.2.9 "
                   "OSError, IPv4 192.0.2.10 OSError)\n"), err
    assert Upstream.seen == [] and relay.loop_errors == []


def test_addresses_that_never_answer_each_get_their_own_connect_timeout(stack, monkeypatch):
    """Each candidate that hangs is given up after CONNECT_TIMEOUT_S (0.3 s here), the next
    one tried, and the 502 comes after MAX_CANDIDATES of them: the documented bound."""
    relay, port = stack
    monkeypatch.setattr(relay_mod, "CONNECT_TIMEOUT_S", 0.3)
    relay.names = {**relay.names, "ollama.example": [f"192.0.2.{i}" for i in range(7, 13)]}
    dialled = []

    async def hang(host, port, **kw):
        dialled.append(host)
        await asyncio.sleep(60)

    monkeypatch.setattr(relay_mod.asyncio, "open_connection", hang)
    started = time.monotonic()
    out = raw(port, TAGS)
    took = time.monotonic() - started
    assert out.startswith(b"HTTP/1.1 502 "), out[:200]
    assert dialled == ["192.0.2.7", "192.0.2.8", "192.0.2.9", "192.0.2.10"]
    assert 4 * 0.3 <= took < 4 * 0.3 + 1, took
    assert relay.loop_errors == []


def test_an_address_the_rules_refuse_is_never_dialled_even_as_a_fallback(stack, monkeypatch):
    """Link-local (cloud metadata), unspecified, multicast and any stack name's address are
    never among the candidates, before or after one that fails."""
    relay, port = stack
    refused = ["169.254.169.254", "fe80::1", "0.0.0.0", "224.0.0.1", "10.9.9.8"]
    relay.names = {**relay.names, "ollama.example": [*refused, "192.0.2.7", "::1"]}
    dialled = dial_log(monkeypatch, unreachable={"192.0.2.7"})
    out = raw(port, TAGS)
    assert out.startswith(b"HTTP/1.1 200 "), out[:200]
    assert dialled == ["192.0.2.7", "::1"]
    relay.names = {**relay.names, "ollama.example": refused}
    dialled.clear()
    out = raw(port, TAGS)
    assert out.startswith(b"HTTP/1.1 502 ") and dialled == []


@pytest.mark.parametrize("ip, refused", [
    ("127.0.0.1", "loopback"), ("::1", "loopback"), ("169.254.169.254", "link-local"),
    ("fe80::1", "link-local"), ("0.0.0.0", "not a host"), ("224.0.0.1", "not a host"),
    ("10.0.0.5", None), ("192.168.1.20", None), ("2001:db8::1", None),
])
def test_the_upstream_address_rules(ip, refused):
    import ipaddress
    got = relay_mod.Relay.forbidden(relay_mod.Relay.__new__(relay_mod.Relay), ipaddress.ip_address(ip))
    assert (got is None) if refused is None else (refused in got), (ip, got)


@pytest.mark.parametrize("on", [True, False])
def test_the_status_route_is_answered_here_and_never_forwarded(stack, on):
    relay, port = stack
    if not on:
        relay.upstream = None
    out = raw(port, b"GET /relay/status HTTP/1.1\r\nHost: ollama-relay:8180\r\n\r\n")
    head, _, body = out.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200 ") and body == (
        b"ollama-relay: on (BP_OLLAMA_URL)\n" if on else b"ollama-relay: off\n"), out
    assert Upstream.seen == [] and Upstream.connections == 0
    # Any other method or spelling of the path is a route like any other: refused.
    for line in (b"POST /relay/status", b"GET /relay/status/", b"GET /RELAY/status"):
        out = raw(port, line + b" HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
        assert out.startswith(b"HTTP/1.1 403 "), (line, out[:80])


def test_off_every_route_is_a_fixed_503_and_nothing_is_dialled(stack):
    relay, port = stack
    relay.upstream = None
    body = json.dumps({"model": "m", "prompt": "p"}).encode()
    for data in (b"GET /api/tags HTTP/1.1\r\nHost: x\r\n\r\n", post("/api/generate", body)):
        out = raw(port, data)
        assert out.startswith(b"HTTP/1.1 503 ") and relay_mod.OFF.encode() in out, out[:200]
    assert Upstream.seen == [] and Upstream.connections == 0 and relay.looked_up == []


# --- the process ------------------------------------------------------------------------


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


def run_copy(tmp_path: Path, setting: str | None, port: int) -> subprocess.Popen:
    """The shipped relay on another loopback port, with BP_OLLAMA_URL as the gateway would
    pass it (absent when ``setting`` is None) and a variable it must not keep."""
    text = RELAY.read_text()
    assert text.count(SHIPPED_LISTEN) == 1
    text = text.replace(SHIPPED_LISTEN, f'LISTEN = ("127.0.0.1", {port})\n')
    copy = tmp_path / "ollama-relay"
    copy.write_text(text)
    env = {"PATH": "/usr/bin:/bin", "BP_SERVICE": "ollama-relay"}
    if setting is not None:
        env["BP_OLLAMA_URL"] = setting
    return subprocess.Popen([sys.executable, "-I", str(copy)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=env)


def wait_listening(port: int, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            assert time.monotonic() < deadline, f"nothing listens on {port}"
            time.sleep(0.05)


def check_copy(tmp_path: Path, port: int) -> subprocess.CompletedProcess:
    """The shipped data/check, its one ENDPOINT line pointing at ``port``."""
    text = CHECK.read_text()
    assert text.count(SHIPPED_ENDPOINT) == 1
    copy = tmp_path / "check"
    copy.write_text(text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n'))
    return subprocess.run([sys.executable, "-I", str(copy)], capture_output=True, text=True,
                          timeout=20, env={"PATH": "/usr/bin:/bin"})


def wait_line(proc: subprocess.Popen, timeout: float = 10) -> str:
    out = []

    def reader():
        out.append(proc.stdout.readline())

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(timeout)
    return out[0] if out else ""


@pytest.mark.parametrize("setting, reason", [
    (None, "no Ollama address is set"),
    ("", "no Ollama address is set"),
    ("http://admin:hunter2hunter2@ollama.example:11434\n", "user name or password"),
    ("http://memory:11434", "a service inside the stack"),
])
def test_off_by_default_and_on_a_refused_address_it_dials_nothing_and_says_off(
        tmp_path, setting, reason):
    """Off, the relay still runs and listens (its gateway would otherwise restart it in a
    loop and its light would be red), answers its status route "off", and its check is green
    with the off line."""
    port = free_port()
    proc = run_copy(tmp_path, setting, port)
    try:
        line = wait_line(proc)
        assert line.startswith("ollama-relay: off: ") and reason in line, line
        assert "hunter2" not in line and "up -d ollama-relay" in line
        wait_listening(port)
        out = raw(port, b"GET /relay/status HTTP/1.1\r\nHost: x\r\n\r\n")
        assert out.endswith(b"\r\n\r\nollama-relay: off\n"), out
        assert raw(port, b"GET /api/tags HTTP/1.1\r\nHost: x\r\n\r\n").startswith(
            b"HTTP/1.1 503 ")
        check = check_copy(tmp_path, port)
        assert (check.returncode, check.stdout) == (0, (
            "ollama-relay: ok: off: no usable Ollama address is set (BP_OLLAMA_URL); memory "
            "and memory-dashboard run without Ollama, and the terminal's judge falls back to "
            "claude -p\n")), check
        assert proc.poll() is None, "the relay must stay up"
    finally:
        proc.terminate()
        proc.wait(10)


def test_on_it_listens_and_says_where_it_relays(tmp_path):
    port = free_port()
    proc = run_copy(tmp_path, "https://ollama.example:11434\n", port)
    try:
        line = wait_line(proc)
        assert line == (f"ollama-relay: on (BP_OLLAMA_URL): relaying https://ollama.example:11434 on :{port} for "
                        "memory, memory-dashboard, memory-mcp and workspace\n"), line
        wait_listening(port)
        check = check_copy(tmp_path, port)
        assert (check.returncode, check.stdout) == (
            0, "ollama-relay: ok: on (BP_OLLAMA_URL), relaying for memory, memory-dashboard, "
            "memory-mcp and workspace\n"), check
    finally:
        proc.terminate()
        proc.wait(10)


# --- the image and compose ---------------------------------------------------------------


def env_reads(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ(?:\.get\(\s*|\[\s*)[\"']([A-Z0-9_]+)[\"']", text)))


def test_the_check_is_red_for_anything_but_the_relay_s_two_answers(tmp_path):
    """Nothing listening, another status, or a body that is not one of the two lines: red, and
    the line never repeats what the peer sent."""
    port = free_port()
    proc = check_copy(tmp_path, port)
    assert proc.returncode == 1 and proc.stdout.startswith(
        "ollama-relay: GET /relay/status failed: ConnectionRefusedError"), proc

    class Other(http.server.BaseHTTPRequestHandler):
        answers: list = []

        def log_message(self, *a):
            pass

        def do_GET(self):
            status, body = Other.answers.pop(0)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for status, body, want in ((503, b"ollama-relay: on\n", "answered 503"),
                                   (200, b"PEER-TEXT-91c3\n", "did not answer the relay's status"),
                                   (200, b"ollama-relay: on\nPEER-TEXT-91c3", "did not answer")):
            Other.answers.append((status, body))
            proc = check_copy(tmp_path, server.server_address[1])
            assert proc.returncode == 1 and want in proc.stdout, proc
            assert "PEER-TEXT" not in proc.stdout + proc.stderr
    finally:
        server.shutdown()
        server.server_close()


def env_reads(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ(?:\.get\(\s*|\[\s*)[\"']([A-Z0-9_]+)[\"']", text)))


def test_the_relay_reads_one_variable_and_keeps_none():
    text = RELAY.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n") and os.access(RELAY, os.X_OK)
    assert env_reads(text) == [] and "getenv" not in text
    assert 'SETTING = "BP_OLLAMA_URL"\n' in text
    assert text.count("os.environ") == 2 and "os.environ.get(SETTING, \"\")" in text
    assert "os.environ.clear()" in text and "/secrets" not in text
    run = RUN.read_text()
    assert run.startswith("#!/bin/sh\n") and os.access(RUN, os.X_OK)
    code = [ln for ln in run.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    assert code == ["exec 2>&1", "exec /opt/bp/libexec/ollama-relay"]
    proc = subprocess.run(["shellcheck", "-s", "sh", str(RUN)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_after_start_the_relay_s_environment_is_empty(monkeypatch):
    monkeypatch.setenv("BP_OLLAMA_URL", "http://ollama.example:11434")
    monkeypatch.setenv("BP_SERVICE", "ollama-relay")
    saved = dict(os.environ)
    try:
        assert relay_mod.read_setting() == "http://ollama.example:11434"
        assert dict(os.environ) == {}
    finally:
        os.environ.update(saved)


def test_the_relay_is_a_service_of_the_python_services_image():
    """Its run, data/check and data/probe; its row in the image's services table, 7109 (7107
    stays reserved for the scheduler, 7108 is bphome's); the gateway's own parser reads the
    probe; the image's build checks the relay is executable. front ships no relay."""
    files = sorted(p.relative_to(SERVICE).as_posix() for p in SERVICE.rglob("*") if p.is_file())
    assert files == ["data/check", "data/probe", "run"]
    assert os.access(CHECK, os.X_OK) and CHECK.read_text().startswith("#!/usr/bin/python3 -I\n")
    table = dict(line.split() for line in (OPT / "etc" / "services").read_text().splitlines()
                 if line.strip() and not line.startswith("#"))
    assert table["ollama-relay"] == "7109"
    assert services(base())["ollama-relay"]["user"] == "7109:7109"
    gateway = load(GATEWAY, "stack_gateway_for_relay_test")
    assert gateway.read_probe(PROBE) == gateway.Probe("/relay/status", (200,), "ollama-relay: o")
    dockerfile = re.sub(r"\\\n", " ", (IMAGE / "Dockerfile").read_text())
    (check,) = [ln for ln in dockerfile.splitlines()
                if ln.startswith("RUN ") and "missing or not executable" in ln]
    assert "/opt/bp/libexec/ollama-relay" in check
    front = REPO / "images" / "front"
    assert not [p for p in front.rglob("*ollama*")], "the relay is still in the front image"
    assert "ollama" not in (front / "Dockerfile").read_text().lower()


def test_compose_gives_the_setting_to_the_relay_only_empty_by_default_and_publishes_nothing():
    """BP_OLLAMA_URL reaches the relay's container and no other; the relay's container is on
    edge (its way out), internal (memory's and memory-dashboard's) and agent (workspace's,
    since Task 4.3; internal, so no second way out), mounts no secret and no volume, publishes
    nothing and resolves host.docker.internal as bphome does (Linux needs the line)."""
    cfg = base()
    for name, spec in services(cfg).items():
        env = spec.get("environment") or {}
        if name == "ollama-relay":
            assert env == {"BP_SERVICE": "ollama-relay", "BP_GATEWAY_FORWARD": "8180:11434",
                           "BP_GATEWAY_ALLOW": "bphome,memory,memory-dashboard,memory-mcp,"
                                               "workspace",
                           "BP_OLLAMA_URL": ""}, env
        else:
            assert "BP_OLLAMA_URL" not in env, name
    relay = services(cfg)["ollama-relay"]
    assert set(relay["networks"]) == {"edge", "internal", "agent"}
    # W12: the settings volume, read-only, through its group 7019 (the setup page's address).
    assert relay["volumes"] == [{"type": "volume", "source": "settings", "target": "/settings",
                                 "read_only": True}]
    assert relay["group_add"] == ["7019"]
    assert not relay.get("ports") and not relay.get("expose")
    assert relay["extra_hosts"] == services(cfg)["bphome"]["extra_hosts"]
    assert [p["target"] for p in services(cfg)["front"]["ports"]] == [8080]
    text = (REPO / "compose.yaml").read_text()
    assert 'BP_OLLAMA_URL: "${BP_OLLAMA_URL:-}"}' in text


def test_the_readme_says_where_the_ollama_address_is_set():
    text = (REPO / "README.md").read_text()
    section = text[text.index("## Known limitations"):text.index("## Development")]
    # W12: the setup page's address first, BP_OLLAMA_URL in the --env-file file as the override.
    assert "BP_OLLAMA_URL" in section and "--env-file" in section and "address setup stores" in section
    assert "overrides it" in section and "on (setup)" in section and "up -d front" not in section


# --- W12 (2026-11-23): the setup page's address, /settings/ollama-url ---------------------


def put_setup(f, data: bytes, mode: int = 0o440) -> None:
    if f.exists():
        os.chmod(f, 0o640)
    f.write_bytes(data)
    os.chmod(f, mode)


def test_the_setup_file_is_read_only_as_a_plain_ascii_file(tmp_path, monkeypatch):
    monkeypatch.setattr(relay_mod, "SETUP_UID", os.getuid())
    monkeypatch.setattr(relay_mod, "SETUP_GID", os.getgid())
    f = tmp_path / "ollama-url"
    assert relay_mod.read_setup(str(f)) == "" and relay_mod.setup_stamp(str(f)) is None
    put_setup(f, b"http://10.0.0.5:11434\n")
    assert relay_mod.read_setup(str(f)) == "http://10.0.0.5:11434"
    assert relay_mod.setup_stamp(str(f)) is not None
    put_setup(f, "http://hôst:11434".encode("utf-8"))
    assert relay_mod.read_setup(str(f)) == ""  # not ASCII: off
    put_setup(f, b"x" * (relay_mod.MAX_URL * 4 + 1))
    assert relay_mod.read_setup(str(f)) == ""  # too large: off
    target = tmp_path / "elsewhere"
    put_setup(target, b"http://10.0.0.5:11434")
    link = tmp_path / "link"
    link.symlink_to(target)
    assert relay_mod.read_setup(str(link)) == ""  # a link is never followed


@pytest.mark.parametrize("mode", [0o640, 0o460, 0o444, 0o441, 0o442, 0o600, 0o400])
def test_the_setup_file_must_be_bphome_s_0440_settings_file(tmp_path, monkeypatch, mode):
    """r1 finding 4: the file that chooses where memory's and the judge's traffic goes is
    read only when it is bphome's (7108), group settings (7019), with no write bit and
    nothing for others; 0400 and 0440 are the two modes that pass."""
    monkeypatch.setattr(relay_mod, "SETUP_UID", os.getuid())
    monkeypatch.setattr(relay_mod, "SETUP_GID", os.getgid())
    f = tmp_path / "ollama-url"
    put_setup(f, b"http://10.0.0.5:11434", mode)
    want = "http://10.0.0.5:11434" if mode in (0o400,) else ""
    assert relay_mod.read_setup(str(f)) == want, oct(mode)
    put_setup(f, b"http://10.0.0.5:11434")
    assert relay_mod.read_setup(str(f)) == "http://10.0.0.5:11434"
    monkeypatch.setattr(relay_mod, "SETUP_UID", os.getuid() + 1)
    assert relay_mod.read_setup(str(f)) == ""  # another owner
    monkeypatch.setattr(relay_mod, "SETUP_UID", os.getuid())
    monkeypatch.setattr(relay_mod, "SETUP_GID", os.getgid() + 1)
    assert relay_mod.read_setup(str(f)) == ""  # another group


def test_the_setup_file_s_owner_is_bphome_and_its_group_settings():
    assert (relay_mod.SETUP_UID, relay_mod.SETUP_GID) == (7108, 7019)
    assert not hasattr(relay_mod, "STATUS_ON")


def test_the_operator_value_wins_and_the_status_names_the_source():
    up = relay_mod.parse_url("http://10.0.0.5:11434")
    assert relay_mod.Relay(up).status_on == b"ollama-relay: on (BP_OLLAMA_URL)\n"
    assert relay_mod.Relay(up, source=relay_mod.SOURCE_SETUP).status_on == \
        b"ollama-relay: on (setup)\n"
    assert relay_mod.SETUP_FILE == "/settings/ollama-url"


def test_a_change_to_the_setup_file_ends_the_process(tmp_path, monkeypatch):
    f = tmp_path / "ollama-url"
    f.write_bytes(b"http://10.0.0.5:11434")
    monkeypatch.setattr(relay_mod, "SETUP_FILE", str(f))
    monkeypatch.setattr(relay_mod, "RELOAD_S", 0.05)

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(relay_mod.watch_setup(relay_mod.setup_stamp(), stop))
        await asyncio.sleep(0.2)
        assert not stop.is_set()  # unchanged: keeps running
        f.write_bytes(b"http://10.0.0.66:11434")
        await asyncio.wait_for(stop.wait(), 2)
        await task

    asyncio.run(scenario())


def test_the_check_knows_both_on_answers_and_off():
    text = (OPT / "services/ollama-relay/data/check").read_text()
    for line in ("ollama-relay: on (setup)", "ollama-relay: on (BP_OLLAMA_URL)", "ollama-relay: off"):
        assert f'b"{line}\\n"' in text, line
    assert 'b"ollama-relay: on\\n"' not in text
