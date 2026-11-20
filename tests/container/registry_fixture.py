"""registry_fixture.py: a stand-in for PyPI's JSON API and npm's registry, for the install
gate's container tests (Task 4.9; spec M4, open call 9, option a: fixtures in every run).

    python3 -I registry_fixture.py serve --tls-dir DIR [--port N] [--bind ADDR] [--now EPOCH]
                                         [--cert-wait SECONDS]
    python3 -I registry_fixture.py canary [--port N] [--bind ADDR]

serve: HTTPS on PORT (default 443) with DIR/registry.pem and DIR/registry.key, a certificate
for pypi.org, registry.npmjs.org and files.pythonhosted.org that a throwaway CA made by the
test signed (tests/container/install_gate_fixtures.py, make_pki). It waits up to
--cert-wait seconds (default 300) for the two files, because the test writes them into the
fixture's volume after the stack has started. It answers only GET, only for these names:

  Host pypi.org            GET /pypi/<name>/<version>/json   info.name, info.version,
                                                             urls[] (upload_time_iso_8601,
                                                             upload_time, yanked)
                           GET /pypi/<name>/json             info, releases{version: [files]},
                                                             urls (the newest version's)
  Host registry.npmjs.org  GET /<name>, GET /@scope%2F<name>  name, dist-tags, versions{},
                                                             time{created, modified, version}

the names the install gate's interface reads (lane5-interface.md, section 2). A name or
version not in CATALOGUE is 404; a known path asked with another Host is 421 (so a lookup
that did not go to the constant host fails); every other method is 405 and every other path
404. files.pythonhosted.org gets 404 for everything: no package file is served (pip and npm
are not in the workspace image, spec open call N9, so no test downloads one).

Publication dates are computed at each request from the fixture's clock (or from --now, for
the offline tests): each version in CATALOGUE carries its age in days, so "published
yesterday" stays yesterday whenever the tests run. A version whose age is None answers
without any publication date.

canary: plain TCP on PORT; it logs each connection and closes it. It stands for an index a
hostile variable or option names: a test passes only if nothing ever connected to it.

Every event is one line on stdout, "registry-fixture: " and a JSON object with sorted keys:
{"event": "serving"|"request"|"connection"|"tls-error", ...}; a request line has host,
method, path and status. Standard library only, so it runs in the -python-services image.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PREFIX = "registry-fixture: "
PYPI_HOST = "pypi.org"
NPM_HOST = "registry.npmjs.org"
FILES_HOST = "files.pythonhosted.org"
CERT_NAMES = (PYPI_HOST, NPM_HOST, FILES_HOST)
CERT_FILE = "registry.pem"
KEY_FILE = "registry.key"
DAY_S = 86400.0

# ecosystem -> name -> version -> age in days at the moment of the request (None: no date).
# Versions are listed oldest first; the last one is the newest ("latest").
FRESH_DAYS = 1
OLD_DAYS = 40
OLDER_DAYS = 60
CATALOGUE: dict[str, dict[str, dict[str, float | None]]] = {
    "pypi": {
        "bpfix-fresh": {"1.0.0": FRESH_DAYS},
        "bpfix-locked": {"0.9.0": OLDER_DAYS, "1.0.0": OLD_DAYS},
        "bpfix-allowed": {"1.0.0": OLD_DAYS},
        "bpfix-allowed-newly": {"1.0.0": OLD_DAYS, "1.1.0": FRESH_DAYS},
        "bpfix-undated": {"1.0.0": None},
        "bpfix-unlisted": {"1.0.0": OLD_DAYS},
    },
    "npm": {
        "bpfix-fresh": {"1.0.0": FRESH_DAYS},
        "bpfix-locked": {"0.9.0": OLDER_DAYS, "1.0.0": OLD_DAYS},
        "bpfix-allowed": {"1.0.0": OLD_DAYS},
        "bpfix-allowed-newly": {"1.0.0": OLD_DAYS, "1.1.0": FRESH_DAYS},
        "bpfix-undated": {"1.0.0": None},
        "bpfix-unlisted": {"1.0.0": OLD_DAYS},
        "@bpfix/scoped": {"1.0.0": OLD_DAYS},
    },
}

_PYPI_VERSION = re.compile(r"^/pypi/([^/]+)/([^/]+)/json$")
_PYPI_PROJECT = re.compile(r"^/pypi/([^/]+)/json$")
_OUT = threading.Lock()


def emit(event: str, **fields) -> None:
    line = PREFIX + json.dumps({"event": event, **fields}, sort_keys=True)
    with _OUT:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def published(now: float, age_days: float | None) -> datetime.datetime | None:
    if age_days is None:
        return None
    return datetime.datetime.fromtimestamp(now - age_days * DAY_S, datetime.timezone.utc)


def iso_micro(when: datetime.datetime) -> str:
    """PyPI's upload_time_iso_8601 form, 2024-05-01T12:34:56.789012Z."""
    return when.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def iso_milli(when: datetime.datetime) -> str:
    """npm's time form, 2024-05-01T12:34:56.789Z."""
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def pypi_file(name: str, version: str, now: float) -> dict:
    stem = name.replace("-", "_")
    entry = {"filename": f"{stem}-{version}-py3-none-any.whl", "packagetype": "bdist_wheel",
             "python_version": "py3", "yanked": False, "yanked_reason": None,
             "url": f"https://{FILES_HOST}/packages/{stem}-{version}-py3-none-any.whl",
             "digests": {"sha256": _digest("pypi", name, version)}}
    when = published(now, CATALOGUE["pypi"][name][version])
    if when is not None:
        entry["upload_time"] = when.strftime("%Y-%m-%dT%H:%M:%S")
        entry["upload_time_iso_8601"] = iso_micro(when)
    return entry


def pypi_version_doc(name: str, version: str, now: float) -> dict:
    return {"info": {"name": name, "version": version}, "urls": [pypi_file(name, version, now)]}


def pypi_project_doc(name: str, now: float) -> dict:
    versions = list(CATALOGUE["pypi"][name])
    latest = versions[-1]
    return {"info": {"name": name, "version": latest},
            "releases": {v: [pypi_file(name, v, now)] for v in versions},
            "urls": [pypi_file(name, latest, now)]}


def npm_doc(name: str, now: float) -> dict:
    versions = CATALOGUE["npm"][name]
    base = name.rsplit("/", 1)[-1]
    out_versions = {}
    times: dict[str, str] = {}
    dated = []
    for version, age in versions.items():
        out_versions[version] = {
            "name": name, "version": version,
            "dist": {"tarball": f"https://{NPM_HOST}/{name}/-/{base}-{version}.tgz",
                     "shasum": _digest("npm", name, version)[:40]}}
        when = published(now, age)
        if when is not None:
            times[version] = iso_milli(when)
            dated.append(when)
    # created and modified are always there, as on the real registry; only a version's own
    # date can be missing (bpfix-undated), so a gate must read the version's entry.
    anchor = min(dated) if dated else published(now, OLDER_DAYS)
    newest = max(dated) if dated else anchor
    times = {"created": iso_milli(anchor), "modified": iso_milli(newest), **times}
    return {"_id": name, "name": name, "dist-tags": {"latest": list(versions)[-1]},
            "versions": out_versions, "time": times}


def route(host: str, method: str, raw_path: str, now: float) -> tuple[int, dict | None]:
    """(status, JSON body or None) for one request. Pure: the offline tests call it too."""
    if method != "GET":
        return 405, None
    host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    host = host.lower().rstrip(".")
    path = raw_path.split("?", 1)[0]
    pypi = _PYPI_VERSION.match(path) or _PYPI_PROJECT.match(path)
    if pypi:
        if host != PYPI_HOST:
            return 421, None
        name = urllib.parse.unquote(pypi.group(1))
        known = CATALOGUE["pypi"].get(name)
        if known is None:
            return 404, None
        if pypi.re is _PYPI_VERSION:
            version = urllib.parse.unquote(pypi.group(2))
            if version not in known:
                return 404, None
            return 200, pypi_version_doc(name, version, now)
        return 200, pypi_project_doc(name, now)
    if host == NPM_HOST and path.startswith("/") and path.count("/") <= 2:
        name = urllib.parse.unquote(path[1:])
        if name in CATALOGUE["npm"]:
            return 200, npm_doc(name, now)
        return 404, None
    if host != NPM_HOST and urllib.parse.unquote(path[1:]) in CATALOGUE["npm"]:
        return 421, None
    return 404, None


class TLSServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, context: ssl.SSLContext, now: float | None):
        self.context = context
        self.fixed_now = now
        super().__init__(address, handler)

    def handle_error(self, request, client_address) -> None:
        emit("tls-error", detail=sys.exc_info()[0].__name__)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: TLSServer

    def setup(self) -> None:
        # The handshake happens here, in the connection's own thread, with a limit, so a
        # client that never completes one blocks nobody else.
        self.request.settimeout(10)
        self.request = self.server.context.wrap_socket(self.request, server_side=True)
        super().setup()

    def log_message(self, *args) -> None:
        """Quiet: emit() writes the one line per request."""

    def _answer(self) -> None:
        host = self.headers.get("Host", "")
        now = self.server.fixed_now if self.server.fixed_now is not None else time.time()
        status, doc = route(host, self.command, self.path, now)
        body = json.dumps(doc).encode() if doc is not None else json.dumps(
            {"message": f"bp-registry-fixture: {status}"}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True
        emit("request", host=host, method=self.command, path=self.path, status=status)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _answer


def wait_for_files(paths: list[str], limit_s: float) -> bool:
    deadline = time.monotonic() + limit_s
    while True:
        if all(os.path.isfile(p) for p in paths):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def serve(args) -> int:
    cert = os.path.join(args.tls_dir, CERT_FILE)
    key = os.path.join(args.tls_dir, KEY_FILE)
    if not wait_for_files([cert, key], args.cert_wait):
        emit("no-certificate", directory=args.tls_dir)
        return 2
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = TLSServer((args.bind, args.port), Handler, context, args.now)
    emit("serving", port=server.server_address[1], names=list(CERT_NAMES))
    server.serve_forever()
    return 0


def canary(args) -> int:
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((args.bind, args.port))
    listener.listen(16)
    emit("serving", port=listener.getsockname()[1], names=[])
    while True:
        conn, peer = listener.accept()
        emit("connection", peer=peer[0])
        conn.close()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="registry_fixture.py")
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("serve", "canary"):
        p = sub.add_parser(mode)
        p.add_argument("--port", type=int, default=443)
        p.add_argument("--bind", default="0.0.0.0")
        if mode == "serve":
            p.add_argument("--tls-dir", required=True)
            p.add_argument("--now", type=float, default=None)
            p.add_argument("--cert-wait", type=float, default=300.0)
    args = parser.parse_args(argv[1:])
    return serve(args) if args.mode == "serve" else canary(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
