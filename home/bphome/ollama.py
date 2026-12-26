"""The setup form's Ollama address check (Milestone 3 spec 2.5, open calls 2 and 14).

Setup asks for the address the user's Ollama answers on and proves it with one request,
``GET <prefix>/api/tags``, sent from this container. The address is typed into a form, so
the request is built to be useless as a way to reach anything else:

  - The URL is http or https, a host and an optional port and path prefix; userinfo, a
    query, a fragment and an IPv6 zone id are refused (``parse_url``).
  - The host name is looked up once. Every address it has is checked, and the connection
    is made to one of those checked addresses, never to the name, so a name whose answer
    changes between the check and the use (DNS rebinding) gains nothing. The Host header
    and the TLS server name are still the host that was typed.
  - Refused addresses: loopback, unspecified (all of 0.0.0.0/8), link-local (169.254.0.0/16
    and fe80::/10, so cloud metadata), multicast, reserved, an IPv6 address that carries
    one of these as an IPv4 address inside it, this container's own addresses, and every
    address of a compose service of this stack (``STACK_NAMES``). Private addresses are
    allowed: the user's Ollama is usually on the host or the local network.
  - The request goes through ``http.client`` on a socket this module opened: no proxy
    variable is read, a redirect is an error and is not followed, https is verified with
    the default context (the image's CA bundle). Connecting takes at most 3 s, the whole
    check (lookup, connection, request, answer) at most 5 s, and at most 1 MiB is read.
  - The answer must be JSON ``{"models": [{"name": str, ...}, ...]}``. The names go on a
    page, so each must be 1 to 200 printable ASCII characters without a space, at most 500
    of them.

Every failure is one of five fixed sentences with a type (``kind``) and a finer reason
(``category``) beside it. No sentence carries a byte of the answer's body or headers, of an
exception's text, or of a URL that did not parse (it may hold a credential): only the
address as ``parse_url`` rewrote it and the three-digit status.

The stack's addresses are read by looking up each service name, at most 1 s, alongside the
user's name. A service name that does not resolve from here adds nothing to the refused
set: Docker's resolver answers at once for every container this one shares a network with,
and a container it shares none with cannot be reached by its address either. Waiting longer
or refusing would lock setup on a host with no DNS upstream, where the names of exited
containers (init, firststart) never get an answer.

Not wired to a route here; the setup page and the admin command call ``check``.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Callable

__all__ = ["CONNECT_S", "MAX_BODY", "MAX_MODELS", "MAX_MODEL_NAME", "MAX_URL", "STACK_NAMES",
           "TOTAL_S", "OllamaAnswer", "OllamaUrl", "UrlRefused", "check", "open_connection",
           "parse_url", "refusal", "resolve", "tls_context"]

# Every service of compose.yaml, and bphome, this app's own container
# (tests/unit/test_bphome_ollama.py pins the two equal).
STACK_NAMES: tuple[str, ...] = ("init", "pre-init", "firststart", "postgres", "qdrant", "valkey",
                                "event-router", "a2a-gateway", "project-state", "front", "bphome",
                                "egress", "claude-install", "workspace",
                                # Milestone 2's services (the merge of Milestone 3).
                                "runtime-security", "metrics-engine", "compliance",
                                "docs-portal", "memory-setup", "memory", "memory-dashboard",
                                "ollama-relay",
                                # F3: memory's MCP server for the terminal.
                                "memory-mcp",
                                # Marc's ruling (6), 2026-11-20: the one-shot that makes judge/.
                                "judge-dir",
                                # The AAB release (2026-12-09): a2a-gateway's decision point.
                                "authz-broker",
                                # The host-stores profile's relay (opt-in, gap 7a): on internal,
                                # where this app is, while it runs.
                                "host-stores",
                                # G6: a2a-gateway's page-read converter (on web, not internal).
                                "markdown-for-agents",
                                # v1.0.8: the cost service and its tables' one-shot.
                                "economics-setup", "agent-economics")

CONNECT_S = 3.0
TOTAL_S = 5.0
MAX_BODY = 1024 * 1024
MAX_URL = 512
MAX_MODELS = 500
MAX_MODEL_NAME = 200
# How long the stack's own names may take to resolve before the check goes on without
# the ones still missing (the module docstring says why that is safe).
STACK_LOOKUP_S = 1.0
# How often a waiting thread looks at the clock.
POLL_S = 0.02

DEFAULT_PORTS = {"http": 80, "https": 443}
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# A last label a C resolver would read as a number ("127.1", "0x7f.1", "2130706433").
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")
_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")
_THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")

# The types of answer, and the sentence of each failure.
OK = "ok"
NO_ANSWER = "no-answer"
REFUSED = "refused"
STATUS = "status"
REDIRECT = "redirect"
NOT_ALLOWED = "not-allowed"
_SENTENCES = {
    NO_ANSWER: "Ollama did not answer at {url} within 5 seconds.",
    REFUSED: "{url} refused the connection.",
    STATUS: "{url} answered HTTP {status}, not Ollama's model list.",
    REDIRECT: "{url} answered a redirect; enter the address Ollama itself answers on.",
    NOT_ALLOWED: "{url} is not an address setup may use.",
}
# In place of a URL that did not parse, which is never repeated.
UNSHOWN_URL = "The address you entered"

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class UrlRefused(ValueError):
    """The text is not a URL setup may use. ``category`` says which rule refused it; the
    text itself is never part of the message."""

    def __init__(self, category: str):
        super().__init__(category)
        self.category = category


@dataclass(frozen=True)
class OllamaUrl:
    """A parsed address: ``host`` is a lower-case name or an address literal without
    brackets, ``prefix`` is empty or starts with a slash and does not end with one."""
    scheme: str
    host: str
    port: int
    prefix: str

    @property
    def display(self) -> str:
        """The address as it is shown and stored: no default port, no trailing slash."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        port = "" if self.port == DEFAULT_PORTS[self.scheme] else f":{self.port}"
        return f"{self.scheme}://{host}{port}{self.prefix}"

    @property
    def path(self) -> str:
        return f"{self.prefix}/api/tags"

    @property
    def literal(self) -> Address | None:
        """The host as an address, or None when it is a name."""
        try:
            return ipaddress.ip_address(self.host)
        except ValueError:
            return None


@dataclass(frozen=True)
class OllamaAnswer:
    """What the check found. ``ok`` with the model names, or a failure: ``kind`` is its
    type, ``category`` the finer reason, ``message`` the fixed sentence to show. ``url`` is
    the address as parsed (None when it did not parse), ``status`` the HTTP status if one
    arrived."""
    ok: bool
    kind: str
    url: str | None
    models: tuple[str, ...] = ()
    category: str | None = None
    status: int | None = None
    message: str = ""


class _Failure(Exception):
    def __init__(self, kind: str, category: str | None = None, status: int | None = None):
        super().__init__(kind)
        self.kind, self.category, self.status = kind, category, status


# --- the URL ------------------------------------------------------------------------------


def _host_name(name: str) -> str:
    name = name.lower()
    if not name or len(name) > 253:
        raise UrlRefused("host")
    try:
        return str(ipaddress.IPv4Address(name))
    except ValueError:
        pass
    labels = name.split(".")
    if not all(_LABEL.fullmatch(label) for label in labels) or _NUMBER.fullmatch(labels[-1]):
        raise UrlRefused("host")
    return name


def _port(text: str, scheme: str, given: bool) -> int:
    if not given:
        return DEFAULT_PORTS[scheme]
    if not (text.isascii() and text.isdigit() and len(text) <= 5 and 1 <= int(text) <= 65535):
        raise UrlRefused("port")
    return int(text)


def parse_url(text: object) -> OllamaUrl:
    """The address typed into the form, or UrlRefused with the rule that refused it:
    empty, too-long, characters (anything but printable ASCII), scheme, fragment, query,
    userinfo, host, zone, port or path. Surrounding blanks and a trailing slash are dropped;
    the scheme and the host are lower-cased."""
    if not isinstance(text, str):
        raise UrlRefused("empty")
    text = text.strip(" \t\r\n")
    if not text:
        raise UrlRefused("empty")
    if len(text) > MAX_URL:
        raise UrlRefused("too-long")
    if any(not 0x21 <= ord(c) <= 0x7e for c in text):
        raise UrlRefused("characters")
    scheme, sep, rest = text.partition("://")
    scheme = scheme.lower()
    if not sep or scheme not in DEFAULT_PORTS:
        raise UrlRefused("scheme")
    if "#" in rest:
        raise UrlRefused("fragment")
    if "?" in rest:
        raise UrlRefused("query")
    if "@" in rest:
        raise UrlRefused("userinfo")
    authority, _, path = rest.partition("/")
    if authority.startswith("["):
        inside, bracket, tail = authority[1:].partition("]")
        if "%" in authority:
            raise UrlRefused("zone")
        if not bracket or (tail and not tail.startswith(":")):
            raise UrlRefused("host")
        try:
            host = ipaddress.IPv6Address(inside).compressed
        except ValueError:
            raise UrlRefused("host") from None
        port = _port(tail[1:], scheme, bool(tail))
    else:
        name, colon, port_text = authority.partition(":")
        if ":" in port_text:
            raise UrlRefused("host")
        host = _host_name(name)
        port = _port(port_text, scheme, bool(colon))
    segments = path.rstrip("/").split("/") if path.rstrip("/") else []
    if any(not _SEGMENT.fullmatch(s) or s in (".", "..") for s in segments):
        raise UrlRefused("path")
    return OllamaUrl(scheme, host, port, "".join(f"/{s}" for s in segments))


# --- addresses ----------------------------------------------------------------------------


def _plain(address: Address) -> Address:
    """The address without a zone, and an IPv4-mapped IPv6 address as its IPv4 address, so
    the two spellings of one address compare equal."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address.scope_id is not None:
            return ipaddress.IPv6Address(int(address))
    return address


def refusal(address: Address) -> str | None:
    """Why setup may not send a request to this address by its range (loopback,
    unspecified, link-local, multicast or reserved), or None. An IPv6 address that carries
    an IPv4 address (mapped, 6to4, Teredo) is refused when that address is."""
    address = _plain(address)
    forms: list[Address] = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address.sixtofour is not None:
            forms.append(address.sixtofour)
        if address.teredo is not None:
            forms.extend(address.teredo)
    for form in forms:
        if form.is_loopback:
            return "loopback"
        if form.is_unspecified or (form.version == 4 and form in _THIS_NETWORK):
            return "unspecified"
        if form.is_link_local:
            return "link-local"
        if form.is_multicast:
            return "multicast"
        if form.is_reserved:
            return "reserved"
    return None


def resolve(host: str) -> list[str]:
    """Every address the system resolver has for the name, each once, in its order."""
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


def open_connection(address: str, port: int, timeout: float) -> socket.socket:
    """A TCP connection to an address literal. A name is a ValueError: this function never
    looks anything up, so a connection can only go to an address the check has seen."""
    target = ipaddress.ip_address(address)
    sock = socket.socket(socket.AF_INET6 if target.version == 6 else socket.AF_INET,
                         socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect((str(target), port))
    except BaseException:
        sock.close()
        raise
    return sock


def tls_context() -> ssl.SSLContext:
    """The default client context: the system's CA bundle, the certificate and its host
    name checked, and never below TLS 1.2 whatever the system's OpenSSL defaults allow (as
    ollama-relay and bp-claude-install set it)."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _Lookup:
    """One name looked up on a thread of its own, so a resolver that hangs cannot hold the
    check past its limit. ``addresses`` is None when the lookup failed."""

    def __init__(self, resolver: Callable[[str], list[str]], name: str):
        self.addresses: list[str] | None = None
        self._done = threading.Event()
        threading.Thread(target=self._run, args=(resolver, name), daemon=True,
                         name="bphome-ollama-lookup").start()

    def _run(self, resolver, name: str) -> None:
        try:
            self.addresses = [str(a) for a in resolver(name)]
        except Exception:  # noqa: BLE001 - any failure is "no address"; its text is dropped
            self.addresses = None
        finally:
            self._done.set()

    def wait(self, clock: Callable[[], float], deadline: float) -> bool:
        """Whether the lookup finished before the clock reached the deadline."""
        while not self._done.wait(POLL_S):
            if clock() >= deadline:
                return False
        return True


def _checked_addresses(target: OllamaUrl, resolver, clock, deadline: float) -> list[Address]:
    """The addresses a connection may go to: the literal, or every address of the name
    after one lookup, none of them refused by range or as one of the stack's."""
    literal = target.literal
    if literal is not None:
        category = refusal(literal)
        if category:
            raise _Failure(NOT_ALLOWED, category)
    if target.host in STACK_NAMES:
        raise _Failure(NOT_ALLOWED, "stack")
    own_name = socket.gethostname()
    stack = {name: _Lookup(resolver, name) for name in (*STACK_NAMES, own_name)}
    if literal is not None:
        addresses = [literal]
    else:
        lookup = _Lookup(resolver, target.host)
        if not lookup.wait(clock, deadline):
            raise _Failure(NO_ANSWER, "timeout")
        if not lookup.addresses:
            raise _Failure(NO_ANSWER, "name-not-found")
        try:
            addresses = [ipaddress.ip_address(a) for a in lookup.addresses]
        except ValueError:
            raise _Failure(NOT_ALLOWED, "resolver") from None
        for address in addresses:
            category = refusal(address)
            if category:
                raise _Failure(NOT_ALLOWED, category)
    stack_deadline = min(deadline, clock() + STACK_LOOKUP_S)
    forbidden: dict[Address, str] = {}
    for name, lookup in stack.items():
        if not lookup.wait(clock, stack_deadline):
            continue
        for text in lookup.addresses or ():
            try:
                found = _plain(ipaddress.ip_address(text))
            except ValueError:
                continue
            forbidden.setdefault(found, "stack" if name in STACK_NAMES else "own")
    for address in addresses:
        category = forbidden.get(_plain(address))
        if category:
            raise _Failure(NOT_ALLOWED, category)
    return addresses


# --- the exchange -------------------------------------------------------------------------


class _Watch(threading.Thread):
    """Ends the exchange when the clock reaches the deadline, by shutting the socket down
    under whatever read is waiting on it. A socket timeout bounds one read; a server that
    sends a byte now and then would never trip it."""

    def __init__(self, sock: socket.socket, clock: Callable[[], float], deadline: float):
        super().__init__(daemon=True, name="bphome-ollama-watch")
        self.sock = sock
        self.fired = False
        self._clock, self._deadline = clock, deadline
        self._stopped = threading.Event()

    def run(self) -> None:
        while not self._stopped.wait(POLL_S):
            if self._clock() >= self._deadline:
                self.fired = True
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return

    def stop(self) -> None:
        self._stopped.set()
        self.join()


def _connect(target: OllamaUrl, addresses: list[Address], connect, clock,
             deadline: float) -> socket.socket:
    """A connection to the first checked address that accepts one, each try within the 3 s
    connect limit and what is left of the whole limit."""
    failure = _Failure(NO_ANSWER, "timeout")
    for address in addresses:
        remaining = deadline - clock()
        if remaining <= 0:
            raise _Failure(NO_ANSWER, "timeout")
        try:
            return connect(str(_plain(address)), target.port, min(CONNECT_S, remaining))
        except TimeoutError:
            failure = _Failure(NO_ANSWER, "timeout")
        except ConnectionRefusedError:
            failure = _Failure(REFUSED)
        except OSError:
            failure = _Failure(NO_ANSWER, "unreachable")
    raise failure


def _models(body: bytes, status: int) -> tuple[str, ...]:
    """The model names of an /api/tags answer, each checked."""
    try:
        document = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise _Failure(STATUS, "not-json", status) from None
    listed = document.get("models") if isinstance(document, dict) else None
    if not isinstance(listed, list):
        raise _Failure(STATUS, "shape", status)
    if len(listed) > MAX_MODELS:
        raise _Failure(STATUS, "too-many", status)
    names = []
    for entry in listed:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str):
            raise _Failure(STATUS, "shape", status)
        if not 1 <= len(name) <= MAX_MODEL_NAME or any(not 0x21 <= ord(c) <= 0x7e for c in name):
            raise _Failure(STATUS, "model-name", status)
        names.append(name)
    return tuple(names)


def _exchange(target: OllamaUrl, sock: socket.socket, clock, deadline: float) -> tuple[int, bytes]:
    """One GET on the open connection: the status and, for a 200, at most 1 MiB of body.
    Closes the connection."""
    watch = _Watch(sock, clock, deadline)
    watch.start()
    try:
        sock.settimeout(max(deadline - clock(), POLL_S))
        if target.scheme == "https":
            context = tls_context()
            sock = context.wrap_socket(sock, server_hostname=target.host,
                                       do_handshake_on_connect=False)
            watch.sock = sock
            sock.do_handshake()
            connection = http.client.HTTPSConnection(target.host, target.port, context=context)
        else:
            connection = http.client.HTTPConnection(target.host, target.port)
        # http.client is only the protocol here: it is handed the open socket and never
        # connects (or looks a name up) itself.
        connection.sock = sock
        connection.request("GET", target.path, headers={
            "Accept": "application/json", "User-Agent": "bphome-setup", "Connection": "close"})
        response = connection.getresponse()
        status = response.status
        if 300 <= status < 400:
            raise _Failure(REDIRECT, "redirect", status)
        if status != 200:
            raise _Failure(STATUS, "status", status)
        body = bytearray()
        while len(body) <= MAX_BODY:
            chunk = response.read(min(65536, MAX_BODY + 1 - len(body)))
            if not chunk:
                break
            body += chunk
        if watch.fired:
            raise _Failure(NO_ANSWER, "timeout")
        if len(body) > MAX_BODY:
            raise _Failure(STATUS, "too-large", status)
        return status, bytes(body)
    except _Failure:
        raise
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # The exception's text is dropped: only its class picks the reason.
        if watch.fired or isinstance(exc, TimeoutError):
            raise _Failure(NO_ANSWER, "timeout") from None
        if isinstance(exc, ssl.SSLCertVerificationError):
            raise _Failure(NOT_ALLOWED, "certificate") from None
        if isinstance(exc, ssl.SSLError):
            raise _Failure(NO_ANSWER, "tls") from None
        if isinstance(exc, OSError):
            raise _Failure(NO_ANSWER, "closed") from None
        raise _Failure(NO_ANSWER, "not-http") from None
    finally:
        watch.stop()
        try:
            sock.close()
        except OSError:
            pass


def _answer(target: OllamaUrl | None, failure: _Failure) -> OllamaAnswer:
    shown = target.display if target is not None else UNSHOWN_URL
    message = _SENTENCES[failure.kind].format(url=shown, status=failure.status)
    return OllamaAnswer(False, failure.kind, target.display if target is not None else None,
                        category=failure.category, status=failure.status, message=message)


def check(url: str | OllamaUrl, *, resolver: Callable[[str], list[str]] = resolve,
          connect: Callable[[str, int, float], socket.socket] = open_connection,
          clock: Callable[[], float] = time.monotonic) -> OllamaAnswer:
    """Ask the Ollama at ``url`` for its model list: the names, or a typed failure with its
    fixed sentence. Never raises for anything the address or the server does. Blocks for at
    most about 5 s (call it off the event loop).

    ``resolver(name)`` returns the name's addresses as text, ``connect(address, port,
    timeout)`` returns a connected socket to an address literal, ``clock`` is a monotonic
    clock in seconds; the defaults are the system's."""
    try:
        target = url if isinstance(url, OllamaUrl) else parse_url(url)
    except UrlRefused as refused:
        return _answer(None, _Failure(NOT_ALLOWED, refused.category))
    deadline = clock() + TOTAL_S
    try:
        addresses = _checked_addresses(target, resolver, clock, deadline)
        sock = _connect(target, addresses, connect, clock, deadline)
        status, body = _exchange(target, sock, clock, deadline)
        names = _models(body, status)
    except _Failure as failure:
        return _answer(target, failure)
    return OllamaAnswer(True, OK, target.display, models=names, status=status)
