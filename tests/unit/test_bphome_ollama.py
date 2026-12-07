"""Offline tests for the setup form's Ollama address check (Milestone 3 spec, slice S3).

home/bphome/ollama.py and home/bphome/models.py are library code, not yet wired to a route.
The check refuses loopback by rule, so every exchange here runs against a fake server on a
real loopback socket that only the injected connect function reaches: the URL under test
names a documentation address, the fake resolver answers it, and the test's connect records
the address it was asked for before dialling the fake server. No test needs a stack or the
network; the clock is an argument, so nothing patches time.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import re
import socket
import ssl
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import models, ollama  # noqa: E402
from bphome.ollama import STACK_NAMES, OllamaUrl, UrlRefused, check, parse_url  # noqa: E402

URL = "http://ollama.example:11434"
ADDRESS = "203.0.113.10"
# Planted in every fake body and every fake exception: no answer may carry either.
BODY_MARK = "BODY-MARK-7c1e"
EXC_MARK = "EXC-MARK-52ad"

NO_ANSWER = f"Ollama did not answer at {URL} within 5 seconds."
REFUSED = f"{URL} refused the connection."
REDIRECT = f"{URL} answered a redirect; enter the address Ollama itself answers on."
NOT_ALLOWED = "{} is not an address setup may use."
UNSHOWN = "The address you entered"


def not_the_list(code: int) -> str:
    return f"{URL} answered HTTP {code}, not Ollama's model list."


def fast_clock() -> float:
    """A clock on which the 5 s limit passes in 50 ms, so a stalled server costs no wait."""
    return time.monotonic() * 100


class FakeResolver:
    """Answers from a table; every call is recorded. An unknown name fails as a real lookup
    does, with a marked message that must never be shown."""

    def __init__(self, table: dict[str, list[str]] | None = None):
        self.table = {"ollama.example": [ADDRESS]} if table is None else table
        self.calls: list[str] = []

    def __call__(self, host: str) -> list[str]:
        self.calls.append(host)
        if host not in self.table:
            raise socket.gaierror(socket.EAI_NONAME, EXC_MARK)
        return list(self.table[host])


class NoConnect:
    """A connect function for checks that must stop before any connection."""

    def __init__(self):
        self.calls: list[tuple] = []

    def __call__(self, address: str, port: int, timeout: float):
        self.calls.append((address, port))
        raise ConnectionRefusedError(EXC_MARK)


class FakeServer:
    """One loopback listener. ``respond(conn, request)`` runs for each connection after the
    request head has arrived; ``connect`` is the function to inject into check().
    ``record_delay_s`` holds the head that long before recording it: a server thread a
    loaded runner schedules late. ``recorded`` is set once a request head is recorded."""

    def __init__(self, respond, read_request: bool = True, record_delay_s: float = 0):
        self.respond = respond
        self.read_request = read_request
        self.record_delay_s = record_delay_s
        self.requests: list[bytes] = []
        self.recorded = threading.Event()
        self.dialled: list[tuple[str, int, float]] = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(10)
            head = b""
            try:
                while self.read_request and b"\r\n\r\n" not in head:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    head += chunk
                time.sleep(self.record_delay_s)
                self.requests.append(head)
                self.recorded.set()
                self.respond(conn, head)
            except OSError:
                pass

    def connect(self, address: str, port: int, timeout: float) -> socket.socket:
        self.dialled.append((address, port, timeout))
        return socket.create_connection(("127.0.0.1", self.port), timeout)

    def close(self) -> None:
        self.listener.close()


@contextlib.contextmanager
def serving(respond, **kwargs):
    server = FakeServer(respond, **kwargs)
    try:
        yield server
    finally:
        server.close()


def http(status: int, body: bytes = b"", headers: tuple[tuple[str, str], ...] = (),
         reason: str = "X") -> bytes:
    lines = [f"HTTP/1.1 {status} {reason}", f"Content-Length: {len(body)}",
             "Connection: close", *(f"{k}: {v}" for k, v in headers)]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def sends(payload: bytes):
    def respond(conn, _request):
        conn.sendall(payload)
    return respond


def tags(*names: str) -> bytes:
    return json.dumps({"models": [{"name": n, "size": 1, "digest": BODY_MARK} for n in names]}
                      ).encode()


def ask(payload: bytes, url: str = URL, **kwargs) -> tuple[ollama.OllamaAnswer, FakeServer]:
    with serving(sends(payload)) as server:
        answer = check(url, resolver=kwargs.pop("resolver", FakeResolver()),
                       connect=server.connect, **kwargs)
    return answer, server


def assert_failure(answer, message: str, kind: str, category: str | None = None) -> None:
    """A failed answer: the fixed sentence, its type, no models, and no byte of a body or of
    an exception's text anywhere in it."""
    assert answer.ok is False and answer.models == ()
    assert answer.message == message
    assert answer.kind == kind
    if category is not None:
        assert answer.category == category
    assert BODY_MARK not in repr(answer) and EXC_MARK not in repr(answer)


# --- the URL ------------------------------------------------------------------------------


@pytest.mark.parametrize("text, expected, shown", [
    ("http://host.docker.internal:11434", ("http", "host.docker.internal", 11434, ""),
     "http://host.docker.internal:11434"),
    ("http://ollama.example", ("http", "ollama.example", 80, ""), "http://ollama.example"),
    ("https://ollama.example", ("https", "ollama.example", 443, ""), "https://ollama.example"),
    ("https://ollama.example:443/", ("https", "ollama.example", 443, ""),
     "https://ollama.example"),
    ("HTTP://Ollama.Example:11434/", ("http", "ollama.example", 11434, ""),
     "http://ollama.example:11434"),
    ("HtTpS://ollama.example:8443", ("https", "ollama.example", 8443, ""),
     "https://ollama.example:8443"),
    ("http://192.168.1.20:11434", ("http", "192.168.1.20", 11434, ""),
     "http://192.168.1.20:11434"),
    ("http://[2001:db8::1]:11434", ("http", "2001:db8::1", 11434, ""),
     "http://[2001:db8::1]:11434"),
    ("http://[2001:DB8:0:0:0:0:0:1]", ("http", "2001:db8::1", 80, ""), "http://[2001:db8::1]"),
    ("http://ollama.example:11434/proxy/ollama/", ("http", "ollama.example", 11434,
                                                   "/proxy/ollama"),
     "http://ollama.example:11434/proxy/ollama"),
    ("http://ollama.example/a", ("http", "ollama.example", 80, "/a"), "http://ollama.example/a"),
    ("  http://ollama.example:11434\n", ("http", "ollama.example", 11434, ""),
     "http://ollama.example:11434"),
    ("http://box:11434", ("http", "box", 11434, ""), "http://box:11434"),
])
def test_parse_url_accepts(text, expected, shown):
    url = parse_url(text)
    assert (url.scheme, url.host, url.port, url.prefix) == expected
    assert url.display == shown
    assert url.path == expected[3] + "/api/tags"


@pytest.mark.parametrize("text, category", [
    ("", "empty"),
    ("   ", "empty"),
    (None, "empty"),
    (b"http://ollama.example", "empty"),
    ("http://ollama.example/" + "a" * 600, "too-long"),
    ("ollama.example:11434", "scheme"),
    ("//ollama.example:11434", "scheme"),
    ("ftp://ollama.example", "scheme"),
    ("file:///etc/hostname", "scheme"),
    ("http:/ollama.example", "scheme"),
    ("http://user@ollama.example:11434", "userinfo"),
    ("http://user:EXAMPLE-pass@ollama.example:11434", "userinfo"),
    ("http://@ollama.example", "userinfo"),
    ("http://ollama.example/a@b", "userinfo"),
    ("http://ollama.example:11434?x=1", "query"),
    ("http://ollama.example:11434/?", "query"),
    ("http://ollama.example:11434/#top", "fragment"),
    ("http://ollama.example#", "fragment"),
    ("http://", "host"),
    ("http:///api", "host"),
    ("http://:11434", "host"),
    ("http://ollama..example", "host"),
    ("http://ollama.example.", "host"),
    ("http://-ollama.example", "host"),
    ("http://ollama_box", "host"),
    ("http://" + "a" * 64 + ".example", "host"),
    ("http://" + ".".join(["a" * 60] * 5), "host"),
    ("http://2130706433", "host"),          # one number: 127.0.0.1 to a C resolver
    ("http://127.1", "host"),
    ("http://0x7f.0.0.1", "host"),
    ("http://ollama.0x7f", "host"),
    ("http://0177.0.0.1", "host"),
    ("http://1.2.3.4.5", "host"),
    ("http://2001:db8::1", "host"),         # an IPv6 literal needs its brackets
    ("http://[2001:db8::1", "host"),
    ("http://[2001:db8::1]x", "host"),
    ("http://[ollama.example]", "host"),
    ("http://[192.168.1.20]", "host"),
    ("http://[fe80::1%eth0]:11434", "zone"),
    ("http://[fe80::1%25eth0]:11434", "zone"),
    ("http://[fe80::1%]", "zone"),
    ("http://ollama.example:", "port"),
    ("http://ollama.example:0", "port"),
    ("http://ollama.example:65536", "port"),
    ("http://ollama.example:114340", "port"),
    ("http://ollama.example:11434x", "port"),
    ("http://ollama.example:+80", "port"),
    ("http://ollama.example:１１", "characters"),
    ("http://[2001:db8::1]:", "port"),
    ("http://ollama.example/a//b", "path"),
    ("http://ollama.example/../x", "path"),
    ("http://ollama.example/./x", "path"),
    ("http://ollama.example/a%2fb", "path"),
    ("http://ollama.example/a\\b", "path"),
    ("http://ollama.example/a;b", "path"),
    ("http://ollama.example/a b", "characters"),
    ("http://ollama.example/\x00", "characters"),
    ("http://ollama.example/\r\nHost: x", "characters"),
    ("http://öllama.example", "characters"),
])
def test_parse_url_refuses(text, category):
    with pytest.raises(UrlRefused) as refused:
        parse_url(text)
    assert refused.value.category == category
    # The refusal never repeats what was typed: it may hold a credential.
    assert str(refused.value) == category


def test_parse_url_length_cap_is_exact():
    base = "http://ollama.example/"
    fits = base + "a" * (ollama.MAX_URL - len(base))
    assert len(fits) == ollama.MAX_URL and parse_url(fits).prefix == "/" + "a" * 490
    with pytest.raises(UrlRefused):
        parse_url(fits + "a")


def test_a_refused_url_is_answered_without_a_lookup_or_a_connection():
    for text, category in (("", "empty"), ("ftp://ollama.example", "scheme"),
                           ("http://[fe80::1%eth0]:11434", "zone"),
                           ("http://ollama.example/?q=" + BODY_MARK, "query"),
                           ("http://" + "a" * 600, "too-long")):
        resolver, connect = FakeResolver(), NoConnect()
        answer = check(text, resolver=resolver, connect=connect)
        assert_failure(answer, NOT_ALLOWED.format(UNSHOWN), "not-allowed", category)
        assert answer.url is None
        assert resolver.calls == [] and connect.calls == []


# --- the request and a good answer --------------------------------------------------------


def test_check_sends_exactly_one_get_for_the_model_list(monkeypatch):
    """One request, GET <prefix>/api/tags, to the resolved address, named by the original
    host; a proxy variable changes nothing."""
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")
    resolver = FakeResolver()
    answer, server = ask(http(200, tags("gemma4:26b", "nomic-embed-text:latest")),
                         resolver=resolver)
    assert answer.ok is True and answer.kind == "ok" and answer.message == ""
    assert answer.url == URL and answer.status == 200
    assert answer.models == ("gemma4:26b", "nomic-embed-text:latest")
    assert [(a, p) for a, p, _ in server.dialled] == [(ADDRESS, 11434)]
    assert 0 < server.dialled[0][2] <= 3
    assert len(server.requests) == 1
    head = server.requests[0].decode("latin-1")
    assert head.startswith("GET /api/tags HTTP/1.1\r\n")
    headers = dict(line.split(": ", 1) for line in head.split("\r\n")[1:] if line)
    assert headers["Host"] == "ollama.example:11434"
    assert headers["Connection"] == "close"
    assert not {"Authorization", "Cookie", "Proxy-Authorization"} & set(headers)
    assert head.endswith("\r\n\r\n")                  # no request body


def test_check_asks_under_the_path_prefix_and_the_scheme_port():
    answer, server = ask(http(200, tags("a")), url="http://ollama.example/proxy/ollama/")
    assert answer.ok and answer.url == "http://ollama.example/proxy/ollama"
    assert [(a, p) for a, p, _ in server.dialled] == [(ADDRESS, 80)]
    head = server.requests[0].decode("latin-1")
    assert head.startswith("GET /proxy/ollama/api/tags HTTP/1.1\r\n")
    assert "\r\nHost: ollama.example\r\n" in head


def test_check_takes_a_parsed_url_and_an_address_literal():
    resolver = FakeResolver({})
    answer, server = ask(http(200, tags()), url=parse_url("http://[2001:db8::10]:11434"),
                         resolver=resolver)
    assert answer.ok and answer.models == () and answer.url == "http://[2001:db8::10]:11434"
    assert [(a, p) for a, p, _ in server.dialled] == [("2001:db8::10", 11434)]
    assert "\r\nHost: [2001:db8::10]:11434\r\n" in server.requests[0].decode("latin-1")
    assert "2001:db8::10" not in resolver.calls        # a literal is never looked up


def test_check_accepts_a_chunked_answer_and_one_without_a_length():
    body = tags("a:1", "b")
    chunked = (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
               + b"%x\r\n" % 10 + body[:10] + b"\r\n"
               + b"%x\r\n" % (len(body) - 10) + body[10:] + b"\r\n0\r\n\r\n")
    assert ask(chunked)[0].models == ("a:1", "b")
    assert ask(b"HTTP/1.0 200 OK\r\n\r\n" + body)[0].models == ("a:1", "b")


def test_the_tls_floor_is_1_2_even_where_the_system_default_allows_less(monkeypatch):
    """The floor is the app's own, not whatever the system's OpenSSL configuration makes
    the default context allow: a default that still offers TLS 1.0 is raised to 1.2."""
    class LaxDefault:
        verify_mode = ssl.CERT_REQUIRED
        check_hostname = True
        minimum_version = ssl.TLSVersion.TLSv1

    monkeypatch.setattr(ollama.ssl, "create_default_context", lambda *a, **k: LaxDefault())
    assert ollama.tls_context().minimum_version == ssl.TLSVersion.TLSv1_2


def test_https_verifies_with_the_default_context_and_never_speaks_plain_http():
    context = ollama.tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    # A server that is not TLS: the handshake fails, no request is sent in the clear and
    # nothing of what it said is shown.
    seen = []

    def respond(conn, _request):
        seen.append(conn.recv(4096))
        conn.sendall(http(200, tags(BODY_MARK)))

    with serving(respond, read_request=False) as server:
        answer = check("https://ollama.example", resolver=FakeResolver(),
                       connect=server.connect)
    assert [(a, p) for a, p, _ in server.dialled] == [(ADDRESS, 443)]
    assert_failure(answer, "Ollama did not answer at https://ollama.example within 5 seconds.",
                   "no-answer", "tls")
    assert seen and b"GET" not in seen[0] and b"ollama.example" in seen[0]   # a ClientHello, SNI


# --- failures: each its fixed sentence, never the body -------------------------------------


def assert_a_stalled_server_is_no_answer(record_delay_s: float = 0) -> None:
    """A server that takes the whole request and never answers: "no answer" in time, and
    exactly one request was made, the GET."""
    hold = threading.Event()
    with serving(lambda conn, _request: hold.wait(10),
                 record_delay_s=record_delay_s) as server:
        # The clock runs at real speed until the server has recorded the whole request
        # (its Event), then jumps past the 5 s limit: the stall is after the request, never
        # a deadline that beat the send on a loaded runner (fast_clock here gave up after
        # 50 ms of real time, sometimes before the GET was written: CI run 44629432627).
        jumped: list[float] = []

        def stalls_after_the_request() -> float:
            now = time.monotonic()
            if server.recorded.is_set():
                jumped.append(now)
                return now + 1000 * ollama.TOTAL_S
            return now

        started = time.monotonic()
        answer = check(URL, resolver=FakeResolver(), connect=server.connect,
                       clock=stalls_after_the_request)
        took = time.monotonic() - started
    hold.set()
    assert_failure(answer, NO_ANSWER, "no-answer", "timeout")
    # The check read the jumped clock, so it ran until the server held the request, and it
    # ended before the real 5 s limit, which is when its socket timeout would have fired: the
    # limit it hit is the jumped one. Before, `took < 2` timed the server thread instead
    # (Linux CI flaked there), not what the check did.
    assert jumped and took < ollama.TOTAL_S, (took, len(jumped))
    assert len(server.requests) == 1, server.requests
    assert server.requests[0].startswith(b"GET /api/tags HTTP/1.1\r\n"), server.requests[0][:40]


def test_setup_ollama_a_server_slow_to_take_the_request_is_still_one_request():
    """The stalled server on a loaded runner, whose server thread records the request 2.2 s
    after it arrived (the stalled case flaked on the Linux CI runner at `took < 2`): still
    "no answer", one GET, and the limit hit is the one after the request."""
    assert_a_stalled_server_is_no_answer(record_delay_s=2.2)


def test_setup_ollama_unreachable_message():
    # A refused port: a real loopback port nothing listens on.
    def closed_port(address, port, timeout):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            free = probe.getsockname()[1]
        return socket.create_connection(("127.0.0.1", free), timeout)

    assert_failure(check(URL, resolver=FakeResolver(), connect=closed_port), REFUSED, "refused")

    # No answer in time: the connection times out, or it opens and nothing comes back.
    def timing_out(address, port, timeout):
        raise TimeoutError(EXC_MARK)

    assert_failure(check(URL, resolver=FakeResolver(), connect=timing_out),
                   NO_ANSWER, "no-answer", "timeout")
    assert_a_stalled_server_is_no_answer()

    # Not JSON, with a body that must not be shown.
    page = f"<html><script>{BODY_MARK}</script></html>".encode()
    assert_failure(ask(http(200, page))[0], not_the_list(200), "status", "not-json")
    assert_failure(ask(http(200, b""))[0], not_the_list(200), "status", "not-json")
    assert_failure(ask(http(200, b"\xff\xfe" + BODY_MARK.encode()))[0], not_the_list(200),
                   "status", "not-json")
    assert_failure(ask(http(200, b"[" * 100_000))[0], not_the_list(200), "status", "not-json")

    # A redirect is an error, and it is not followed.
    for code in (301, 302, 303, 307, 308):
        answer, server = ask(http(code, BODY_MARK.encode(),
                                  (("Location", f"http://127.0.0.1:9/{BODY_MARK}"),)))
        assert_failure(answer, REDIRECT, "redirect")
        assert answer.status == code and len(server.requests) == 1 and len(server.dialled) == 1

    # Any other status: its number and nothing else from the answer.
    for code in (204, 401, 403, 404, 500, 503):
        answer, _ = ask(http(code, tags("a") + BODY_MARK.encode(), reason=BODY_MARK))
        assert_failure(answer, not_the_list(code), "status", "status")
        assert answer.status == code

    # JSON of the wrong shape.
    for document in ([], {}, "models", 7, None, {"models": None}, {"models": {}},
                     {"models": "a"}, {"models": [BODY_MARK]}, {"models": [{}]},
                     {"models": [{"name": 7}]}, {"models": [{"name": None}]},
                     {"models": [{"name": "a"}, [BODY_MARK]]}, {"Models": [{"name": "a"}]}):
        answer, _ = ask(http(200, json.dumps(document).encode()))
        assert_failure(answer, not_the_list(200), "status", "shape")

    # The address does not answer HTTP at all, or closes without a word.
    assert_failure(ask(f"SSH-2.0-{BODY_MARK}\r\n".encode() * 3)[0], NO_ANSWER, "no-answer",
                   "not-http")
    assert_failure(ask(b"")[0], NO_ANSWER, "no-answer")

    # The name is not known, or the network has no way there.
    resolver, connect = FakeResolver({}), NoConnect()
    assert_failure(check(URL, resolver=resolver, connect=connect), NO_ANSWER, "no-answer",
                   "name-not-found")
    assert connect.calls == []
    assert_failure(check(URL, resolver=FakeResolver({"ollama.example": []}), connect=connect),
                   NO_ANSWER, "no-answer", "name-not-found")

    def unreachable(address, port, timeout):
        raise OSError(101, EXC_MARK)

    assert_failure(check(URL, resolver=FakeResolver(), connect=unreachable), NO_ANSWER,
                   "no-answer", "unreachable")


def test_model_names_are_checked_before_they_are_shown():
    """Names end up on a page: printable ASCII without spaces, 1 to 200 characters, at most
    500 of them. One bad name fails the whole answer and is not repeated."""
    longest = "m" * 200
    assert ask(http(200, tags(longest, "library/x:7b-q4_K_M")))[0].models == (
        longest, "library/x:7b-q4_K_M")
    for bad in ("", "m" * 201, "a b", "a\tb", "a\nb", "ä", "a\x7f", "a\x00", "\x1b[31m" + BODY_MARK):
        answer, _ = ask(http(200, json.dumps({"models": [{"name": "ok"}, {"name": bad}]}).encode()))
        assert_failure(answer, not_the_list(200), "status", "model-name")
    names = [f"m{i}" for i in range(501)]
    assert len(ask(http(200, tags(*names[:500])))[0].models) == 500
    assert_failure(ask(http(200, tags(*names)))[0], not_the_list(200), "status", "too-many")


def test_answer_is_read_up_to_one_mebibyte():
    assert ollama.MAX_BODY == 1024 * 1024
    body = tags("a")
    at_the_cap = body + b" " * (ollama.MAX_BODY - len(body))
    assert ask(http(200, at_the_cap))[0].models == ("a",)
    assert_failure(ask(http(200, at_the_cap + b" "))[0], not_the_list(200), "status",
                   "too-large")

    # A server that never stops sending is cut off at the cap, not read to its end.
    sent = []

    def endless(conn, _request):
        conn.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
        block = (BODY_MARK.encode() + b" ") * 4096
        total = 0
        try:
            while total < 64 * ollama.MAX_BODY:
                conn.sendall(block)
                total += len(block)
        finally:
            sent.append(total)

    with serving(endless) as server:
        answer = check(URL, resolver=FakeResolver(), connect=server.connect)
        for _ in range(200):
            if sent:
                break
            time.sleep(0.01)
    assert_failure(answer, not_the_list(200), "status", "too-large")
    assert sent and sent[0] < 16 * ollama.MAX_BODY


def test_whole_exchange_is_cut_off_at_five_seconds():
    assert (ollama.CONNECT_S, ollama.TOTAL_S) == (3.0, 5.0)

    # A server that keeps every single read short of a timeout by dripping, first its
    # headers and then its body, still loses the connection when the 5 s are over.
    def drip(prefix: bytes):
        def respond(conn, _request):
            conn.sendall(prefix)
            for _ in range(2000):
                conn.sendall(b" ")
                time.sleep(0.005)
        return respond

    for prefix in (b"HTTP/1.1 200 OK\r\nX-" + BODY_MARK.encode() + b": ",
                   b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n" + tags("a")):
        with serving(drip(prefix)) as server:
            started = time.monotonic()
            answer = check(URL, resolver=FakeResolver(), connect=server.connect,
                           clock=fast_clock)
            took = time.monotonic() - started
        assert_failure(answer, NO_ANSWER, "no-answer", "timeout")
        assert took < 2

    # The limit covers the lookup and the connection as well: time already spent comes off
    # the connect timeout, and when none is left no connection is made.
    now = [1000.0]

    def slow_resolver(host):
        if host == "ollama.example":
            now[0] += 4.0
            return [ADDRESS]
        return []

    answer, server = ask(http(200, tags("a")), resolver=slow_resolver, clock=lambda: now[0])
    assert answer.ok and 0 < server.dialled[0][2] <= 1.0

    def slower_resolver(host):
        if host == "ollama.example":
            now[0] += 5.0
            return [ADDRESS]
        return []

    connect = NoConnect()
    assert_failure(check(URL, resolver=slower_resolver, connect=connect, clock=lambda: now[0]),
                   NO_ANSWER, "no-answer", "timeout")
    assert connect.calls == []

    # A lookup that never returns does not hold the check either.
    release = threading.Event()

    def stuck(host):
        if host == "ollama.example":
            release.wait(10)
        return []

    started = time.monotonic()
    answer = check(URL, resolver=stuck, connect=connect, clock=fast_clock)
    release.set()
    assert_failure(answer, NO_ANSWER, "no-answer", "timeout")
    assert time.monotonic() - started < 2 and connect.calls == []


# --- refused addresses --------------------------------------------------------------------


def stack_table() -> dict[str, list[str]]:
    """What Docker's resolver would say inside the stack: one address per service."""
    return {name: [f"172.30.0.{10 + i}"] for i, name in enumerate(STACK_NAMES)}


def test_ollama_check_refuses_reserved_and_stack_addresses():
    def refused(url: str, category: str, table: dict[str, list[str]] | None = None,
                shown: str | None = None) -> None:
        resolver, connect = FakeResolver(table or {}), NoConnect()
        answer = check(url, resolver=resolver, connect=connect)
        assert connect.calls == [], f"{url}: a connection was attempted"
        assert_failure(answer, NOT_ALLOWED.format(shown or parse_url(url).display),
                       "not-allowed", category)

    # Address literals.
    for host, category in (
            ("127.0.0.1", "loopback"), ("127.8.9.10", "loopback"), ("[::1]", "loopback"),
            ("169.254.169.254", "link-local"), ("169.254.0.1", "link-local"),
            ("[fe80::1]", "link-local"), ("[febf::1]", "link-local"),
            ("0.0.0.0", "unspecified"), ("0.1.2.3", "unspecified"), ("[::]", "unspecified"),
            ("224.0.0.1", "multicast"), ("239.255.255.250", "multicast"),
            ("[ff02::1]", "multicast"),
            ("240.0.0.1", "reserved"), ("255.255.255.255", "reserved"), ("[100::1]", "reserved"),
            ("[::ffff:127.0.0.1]", "loopback"), ("[::ffff:7f00:1]", "loopback"),
            ("[::ffff:169.254.169.254]", "link-local"), ("[::ffff:0.0.0.0]", "unspecified"),
            ("[::ffff:224.0.0.1]", "multicast"), ("[::ffff:240.0.0.1]", "reserved"),
            ("[2002:7f00:1::]", "loopback"),               # 6to4 around 127.0.0.1
            ("[64:ff9b::7f00:1]", "reserved")):            # NAT64 around 127.0.0.1
        refused(f"http://{host}:11434", category)
        refused(f"https://{host}", category)

    # Names that resolve to such an address, alone or beside a good one: every address
    # the name has is checked.
    for addresses, category in (
            (["127.0.0.1"], "loopback"), (["::1"], "loopback"),
            (["169.254.169.254"], "link-local"), (["fe80::1%eth0"], "link-local"),
            (["::ffff:127.0.0.1"], "loopback"), (["0.0.0.0"], "unspecified"),
            ([ADDRESS, "127.0.0.1"], "loopback"), (["2001:db8::1", "::ffff:a9fe:a9fe"],
                                                   "link-local"),
            ([ADDRESS, "not an address"], "resolver"), ([f"{EXC_MARK}"], "resolver")):
        refused(URL, category, {"ollama.example": addresses})
    refused("http://localhost:11434", "loopback", {"localhost": ["127.0.0.1", "::1"]})

    # The stack's own services: by name, by address, and by another name for that address.
    table = stack_table()
    assert len(table) >= 10
    for name, (address,) in table.items():
        refused(f"http://{name}:11434", "stack", table)
        refused(f"http://{name.upper()}", "stack", table)
        refused(f"http://{address}:5432", "stack", table)
        refused(f"http://[::ffff:{address}]:5432", "stack", table)
        refused(URL, "stack", table | {"ollama.example": [address]})
        refused(URL, "stack", table | {"ollama.example": [ADDRESS, f"::ffff:{address}"]})
    # A service name is refused even where it does not resolve.
    refused("http://postgres:5432", "stack", {})

    # This container's own addresses, under whatever name it has.
    own = {socket.gethostname(): ["172.30.0.99", "192.168.77.5"]}
    refused("http://192.168.77.5:11434", "own", own)
    refused(URL, "own", own | {"ollama.example": ["172.30.0.99"]})

    # Userinfo is refused before anything is looked up, and is not repeated.
    for url in (f"http://user:{BODY_MARK}@ollama.example:11434",
                f"http://{BODY_MARK}@127.0.0.1", "http://@ollama.example"):
        resolver, connect = FakeResolver(), NoConnect()
        answer = check(url, resolver=resolver, connect=connect)
        assert resolver.calls == [] and connect.calls == []
        assert_failure(answer, NOT_ALLOWED.format(UNSHOWN), "not-allowed", "userinfo")


def test_private_and_public_addresses_are_allowed():
    """The user's Ollama is usually on the host or the local network: those are not refused,
    and the stack lookups do not stand in the way where the stack's names do not resolve."""
    for address in ("192.168.1.20", "10.0.0.5", "172.17.0.1", "192.168.65.254", "100.64.0.9",
                    "8.8.8.8", "2001:db8::10", "fd00::10", "::ffff:192.168.1.20"):
        assert ollama.refusal(ipaddress.ip_address(address)) is None, address
        resolver = FakeResolver({"ollama.example": [address]})
        answer, server = ask(http(200, tags("a")), resolver=resolver)
        assert answer.ok, address
        # An IPv4-mapped address is dialled as the IPv4 address it is.
        assert [(a, p) for a, p, _ in server.dialled] == [(address.removeprefix("::ffff:"), 11434)]
    answer, _ = ask(http(200, tags("a")), resolver=FakeResolver(
        stack_table() | {"ollama.example": [ADDRESS]}))
    assert answer.ok


def test_ollama_check_connects_to_the_checked_address():
    """A name whose answer changes between lookups (DNS rebinding): the name is looked up
    once, that answer is checked, and the connection goes to it."""
    answers = [[ADDRESS], ["127.0.0.1"], ["169.254.169.254"]]
    calls = []

    def rebinding(host):
        calls.append(host)
        if host != "ollama.example":
            raise socket.gaierror(socket.EAI_NONAME, EXC_MARK)
        return answers[min(calls.count(host), len(answers)) - 1]

    with serving(sends(http(200, tags("a")))) as server:
        answer = check(URL, resolver=rebinding, connect=server.connect)
    assert answer.ok
    assert calls.count("ollama.example") == 1
    assert [(a, p) for a, p, _ in server.dialled] == [(ADDRESS, 11434)]
    assert set(calls) - {"ollama.example"} == set(STACK_NAMES) | {socket.gethostname()}

    # The other order: a first answer that is refused stays refused.
    calls.clear()
    answers.reverse()
    connect = NoConnect()
    assert_failure(check(URL, resolver=rebinding, connect=connect), NOT_ALLOWED.format(URL),
                   "not-allowed", "link-local")
    assert calls.count("ollama.example") == 1 and connect.calls == []


def test_check_tries_each_checked_address_in_turn():
    resolver = FakeResolver({"ollama.example": ["2001:db8::10", ADDRESS]})
    tried = []
    with serving(sends(http(200, tags("a")))) as server:
        def connect(address, port, timeout):
            tried.append(address)
            if address == "2001:db8::10":
                raise OSError(65, EXC_MARK)
            return server.connect(address, port, timeout)
        answer = check(URL, resolver=resolver, connect=connect)
    assert answer.ok and tried == ["2001:db8::10", ADDRESS]
    assert resolver.calls.count("ollama.example") == 1


def test_default_resolver_and_connect_use_no_second_lookup():
    """The production connect dials the address it is given: handed a name, it fails rather
    than look it up, so a connection can only go to an address the check has seen."""
    with pytest.raises(ValueError):
        ollama.open_connection("localhost", 9, 0.5)
    with serving(sends(http(200, tags("a")))) as server:
        with ollama.open_connection("127.0.0.1", server.port, 2.0) as sock:
            assert sock.getpeername() == ("127.0.0.1", server.port)
    assert ollama.resolve("127.0.0.1") == ["127.0.0.1"]
    assert check.__kwdefaults__ == {"resolver": ollama.resolve,
                                    "connect": ollama.open_connection, "clock": time.monotonic}


def test_stack_names_are_the_compose_services():
    """STACK_NAMES is every service of compose.yaml plus the home app's own container
    (bphome, which another slice adds to the file)."""
    text = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
    block = re.search(r"^services:\n(.*?)(?=^\S)", text, re.S | re.M).group(1)
    # A service line may carry an anchor (firststart's, which restore-store-steps merges:
    # Task 8.1, review 2).
    services = set(re.findall(r"^  ([A-Za-z0-9][A-Za-z0-9_.-]*):(?: &[A-Za-z0-9_-]+)?"
                              r"\s*(?:#.*)?$", block, re.M))
    assert {"postgres", "qdrant", "valkey", "front"} <= services
    # Task 8.2: the one-shots of the tools profile (bp backup, bp restore, bp doctor) are
    # not stack names. Each is the block of a service that is `profiles: [tools]`, by the
    # x-bp-tool anchors or written out; none listens on a port, and only four join the
    # internal network, for as long as one run takes, so an address that resolved to one
    # would reach nothing. Every other service of the file is still required here.
    blocks = dict(re.findall(r"^  ([A-Za-z0-9][A-Za-z0-9_.-]*):(?: &[A-Za-z0-9_-]+)?\s*(?:#.*)?\n"
                             r"((?:(?:    .*)?\n)+)", block, re.M))
    tools = {name for name, body in blocks.items()
             if re.search(r"^    (?:<<: \*bp-tool(?:-base)?|profiles: \[(?:tools|upgrade)\])$",
                          body, re.M)}
    assert tools and not tools & set(STACK_NAMES)
    # Task 8.1: and the one-shots of the profile upgrade, on the same terms.
    assert all(name.startswith(("backup", "restore", "archive", "doctor", "pre-upgrade"))
               for name in tools)
    services -= tools
    assert services | {"bphome"} == set(STACK_NAMES)
    assert isinstance(STACK_NAMES, tuple) and len(set(STACK_NAMES)) == len(STACK_NAMES)
    assert all(name == name.lower() for name in STACK_NAMES)


def test_ollama_module_uses_only_the_standard_library_and_no_environment():
    import ast
    for module in (ollama, models):
        source = Path(module.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imported.add(node.module.split(".")[0])
        assert imported <= set(sys.stdlib_module_names), imported
        assert not imported & {"urllib", "os", "subprocess"}, imported
        assert "environ" not in source and "getenv" not in source


# --- required models ----------------------------------------------------------------------


def test_setup_lists_missing_models_with_pull_command():
    """memory's embedding model is the one requirement. validation-gate's judge is not one
    (Marc's ruling, 2026-11-20): it is the user's pick from their own list, so no judge name
    is ever missing and none gets a pull line."""
    required = {component: model for component, model, _ in models.REQUIRED_MODELS}
    assert required == {"memory": "nomic-embed-text"}
    pull_embed = ("memory", "nomic-embed-text", "ollama pull nomic-embed-text")

    assert models.missing([]) == [pull_embed]
    assert models.missing(()) == [pull_embed]
    # A stub Ollama without the model: exactly its line; with it, none for any other.
    answer, _ = ask(http(200, tags("gemma4:26b", "llama3.2:3b")))
    assert models.missing(answer.models) == [pull_embed]
    answer, _ = ask(http(200, tags("nomic-embed-text:latest")))
    assert models.missing(answer.models) == []
    # A required name without a tag means :latest, and Ollama lists it as x:latest.
    assert models.missing(["nomic-embed-text:latest", "gemma4:26b"]) == []
    assert models.missing(["nomic-embed-text"]) == []
    assert models.missing(iter(["gemma4:26b", "nomic-embed-text:latest"])) == []
    # Another tag, a longer tag or a longer name is another model.
    assert models.missing(["nomic-embed-text:v1.5", "gemma4:26b"]) == [pull_embed]
    assert models.missing(["nomic-embed-text-v2:latest", "gemma4:26b"]) == [pull_embed]
    assert models.missing(["library/nomic-embed-text:latest", "gemma4:26b"]) == [pull_embed]

    # The same rule on any table: an untagged requirement, a tagged one, a registry with a
    # port in front of an untagged name.
    table = (("one", "x", "s"), ("two", "y:latest", "s"), ("three", "reg.example:5000/ns/z", "s"))
    assert models.missing(["x:latest", "y", "reg.example:5000/ns/z:latest"], table) == []
    assert models.missing(["x:1", "y:1", "reg.example:5000/ns/z:1"], table) == [
        ("one", "x", "ollama pull x"), ("two", "y:latest", "ollama pull y:latest"),
        ("three", "reg.example:5000/ns/z", "ollama pull reg.example:5000/ns/z")]


def test_required_models_name_the_locked_commits():
    """Each row says where its name was read: repo@commit:file:line (VARIABLE). The commit
    is the one components.lock pins, so a lock bump fails here until the name is re-read."""
    lock = tomllib.loads((REPO_ROOT / "components.lock").read_text(encoding="utf-8"))
    assert [component for component, _, _ in models.REQUIRED_MODELS] == ["memory"]
    for component, model, source in models.REQUIRED_MODELS:
        match = re.fullmatch(r"([a-z0-9-]+)@([0-9a-f]{40}):([A-Za-z0-9._/-]+):([1-9][0-9]*) "
                             r"\(([A-Z][A-Z0-9_]*)\)", source)
        assert match, source
        repo, commit, _path, _line, _variable = match.groups()
        locked = lock["components"][component]
        assert locked["repo"].split("/")[-1] == repo
        assert locked["commit"] == commit, (
            f"{component}: components.lock moved to {locked['commit']}; read the model name "
            f"again at that commit and update home/bphome/models.py")
        assert re.fullmatch(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?", model), model
    assert models.REQUIRED_MODELS == (
        ("memory", "nomic-embed-text",
         "bulletproof-memory@5e26dd26f6c03e5f11f943cc11a067cfc0625255:"
         "packages/mcp-server/src/index.ts:432 "
         "(EMBED_MODEL)"),)


# --- the stub for the container tests -------------------------------------------------------


def test_ollama_stub_is_small_and_standard_library_only():
    import ast
    path = REPO_ROOT / "tests" / "container" / "ollama_stub.py"
    source = path.read_text(encoding="utf-8")
    assert len(source.splitlines()) < 60
    tree = ast.parse(source)
    assert ast.get_docstring(tree)
    imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom)}
    assert imported <= set(sys.stdlib_module_names)
