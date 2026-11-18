"""bp-claude-install, the Claude Code installer one-shot (Task 4.1, M4 slice S3), offline.

The installer (images/workspace/rootfs/opt/bp/libexec/bp-claude-install) runs in the
claude-install container as uid 7401 (spec M4, open call N2, option a). It reads the image's
copy of components.lock [tools.claude-code], downloads the pinned binary for this machine
through egress:8180 only (a CONNECT tunnel to downloads.claude.ai:443, TLS checked against the
image's CA file), checks its size and sha256, and installs it atomically into the claude-code
volume; no Anthropic script runs (open call N3, option a). It never executes the binary.

These tests load the script from the rootfs and run it in process, with every constant it
uses replaced through its Settings (paths, the proxy address, the CA file, the machine, the
lock's owner), against:
  - a TLS fixture origin on loopback that answers as downloads.claude.ai, with a certificate
    from a throwaway CA made by the openssl CLI in a temporary directory;
  - the real egress proxy (images/python-services/rootfs/opt/bp/libexec/egress-proxy, the
    Proxy class) with the shipped allow-list, whose fake resolver maps downloads.claude.ai to a
    public address and whose dialler maps that address to the fixture origin.
A kill at a chosen point is a real SIGKILL of a separate interpreter running the same code.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTFS = REPO_ROOT / "images" / "workspace" / "rootfs"
INSTALLER = ROOTFS / "opt" / "bp" / "libexec" / "bp-claude-install"
IMAGE_LOCK = ROOTFS / "opt" / "bp" / "etc" / "claude-code.lock"
PROXY_SCRIPT = (REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec"
                / "egress-proxy")
ALLOW = REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "etc" / "egress" / "allow"
sys.path.insert(0, str(REPO_ROOT / "build"))
import check_tools_lock  # noqa: E402

HOST = "downloads.claude.ai"
PUBLIC = "93.184.215.14"     # a globally reachable address the fake dialler maps to the origin
VERSION = "2.1.317"
PATH_X64 = f"/claude-code-releases/{VERSION}/linux-x64/claude"
PATH_ARM = f"/claude-code-releases/{VERSION}/linux-arm64/claude"
# A marker the fixture origin and proxy put in every body they send; no output may show it.
BODY_MARK = "bp-fixture-body-must-never-be-printed"


def load(name: str, path: Path):
    sys.dont_write_bytecode = True  # no __pycache__ in a rootfs the image build copies
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses look their module up while the class is made
    loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mod():
    return load("bp_claude_install", INSTALLER)


@pytest.fixture(scope="module")
def proxy_mod():
    return load("egress_proxy_for_install", PROXY_SCRIPT)


# --- a throwaway PKI ------------------------------------------------------------------------


def openssl(*args: str, cwd: Path) -> None:
    proc = subprocess.run(["openssl", *args], cwd=cwd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def make_ca(d: Path, name: str) -> None:
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-keyout", f"{name}.key", "-out", f"{name}.pem", "-days", "3", "-subj",
            f"/CN=bp test {name}", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-addext", "subjectKeyIdentifier=hash", cwd=d)


def make_leaf(d: Path, ca: str, leaf: str, dns: str) -> None:
    (d / f"{leaf}.ext").write_text(
        f"subjectAltName=DNS:{dns}\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
    openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-keyout", f"{leaf}.key", "-out", f"{leaf}.csr", "-subj", f"/CN={dns}", cwd=d)
    openssl("x509", "-req", "-in", f"{leaf}.csr", "-CA", f"{ca}.pem", "-CAkey", f"{ca}.key",
            "-CAcreateserial", "-out", f"{leaf}.pem", "-days", "2", "-extfile", f"{leaf}.ext",
            cwd=d)


@pytest.fixture(scope="session")
def pki(tmp_path_factory) -> Path:
    """ca.pem trusted by the installer; host.pem for downloads.claude.ai signed by it;
    wrongname.pem for another name signed by it; stranger.pem for downloads.claude.ai signed
    by a CA the installer does not trust. Test keys in a temporary directory, never committed."""
    if shutil.which("openssl") is None:
        pytest.fail("the openssl CLI is needed to make the fixture certificates")
    d = tmp_path_factory.mktemp("pki")
    make_ca(d, "ca")
    make_ca(d, "otherca")
    make_leaf(d, "ca", "host", HOST)
    make_leaf(d, "ca", "wrongname", "files.example.org")
    make_leaf(d, "otherca", "stranger", HOST)
    return d


# --- the fixture origin ---------------------------------------------------------------------


@dataclasses.dataclass
class Answer:
    status: int = 200
    body: bytes = b""
    headers: tuple[tuple[str, str], ...] = ()
    length: int | None | str = "auto"   # "auto": len(body); None: no Content-Length
    cut_after: int | None = None         # close the connection after this many body bytes
    stall_after: int | None = None       # send this many body bytes, wait for release, send the rest


class Origin:
    """downloads.claude.ai on loopback: TLS with the chosen certificate, answers by path."""

    def __init__(self, pki: Path, cert: str = "host"):
        self.answers: dict[str, Answer] = {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.release = threading.Event()
        origin = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                origin.requests.append(("GET", self.path, {k.lower(): v for k, v in
                                                           self.headers.items()}))
                answer = origin.answers.get(self.path) or Answer(
                    404, f"not here {BODY_MARK}\n".encode())
                self.send_response(answer.status)
                for key, value in answer.headers:
                    self.send_header(key, value)
                if answer.length == "auto":
                    self.send_header("Content-Length", str(len(answer.body)))
                elif answer.length is not None:
                    self.send_header("Content-Length", str(answer.length))
                self.send_header("Connection", "close")
                self.end_headers()
                body = answer.body
                try:
                    if answer.stall_after is not None:
                        self.wfile.write(body[:answer.stall_after])
                        self.wfile.flush()
                        origin.release.wait(60)
                        self.wfile.write(body[answer.stall_after:])
                    elif answer.cut_after is not None:
                        self.wfile.write(body[:answer.cut_after])
                    else:
                        self.wfile.write(body)
                    self.wfile.flush()
                except OSError:
                    pass
                self.close_connection = True

        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(pki / f"{cert}.pem", pki / f"{cert}.key")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


class EgressInThread:
    """The real egress proxy (its Proxy class) on a loopback port, in its own event loop."""

    def __init__(self, proxy_mod, origin_port: int, allow: frozenset[str] | None = None):
        self.lines: list[str] = []
        self.dials: list[tuple[str, int]] = []
        self.lookups: list[str] = []
        if allow is None:
            allow = proxy_mod.read_allow_list(str(ALLOW))

        async def resolve(name: str) -> list[str]:
            self.lookups.append(name)
            if name == HOST:
                return [PUBLIC]
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

        async def connect(address: str, port: int):
            self.dials.append((address, port))
            if address != PUBLIC:
                raise ConnectionRefusedError(111, "Connection refused")
            return await asyncio.open_connection("127.0.0.1", origin_port)

        self.proxy = proxy_mod.Proxy(frozenset(allow), resolve=resolve, connect=connect,
                                     stack_names=frozenset(), interfaces=lambda: [],
                                     log=self.lines.append)
        self.loop = asyncio.new_event_loop()
        started = threading.Event()
        self.port = 0

        def run():
            asyncio.set_event_loop(self.loop)

            async def start():
                self.server = await asyncio.start_server(self.proxy.handle, "127.0.0.1", 0)
                self.port = self.server.sockets[0].getsockname()[1]
                started.set()

            self.loop.run_until_complete(start())
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert started.wait(10)

    def allowed(self) -> list[str]:
        return [line for line in self.lines if " allowed " in f" {line} "]

    def close(self):
        async def stop():
            self.server.close()
            if hasattr(self.server, "close_clients"):
                self.server.close_clients()
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        asyncio.run_coroutine_threadsafe(stop(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)


class Trap:
    """A listening socket that only counts connections: the proxy address of a run that must
    make no network request."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            self.accepted += 1
            conn.close()

    def close(self):
        self.stop.set()
        self.thread.join(5)
        self.sock.close()


# --- the world of one test ------------------------------------------------------------------


def fake_binary(marker: Path, size: int = 300_000) -> bytes:
    """A stand-in for the binary: a shell script that would leave MARKER if anything ran it."""
    head = f"#!/bin/sh\n: > '{marker}'\nexit 0\n".encode()
    filler = hashlib.sha256(b"bp-claude-install fixture").digest() * (size // 32 + 1)
    return (head + b"#" + filler)[:size]


def toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value)
    return str(value)


def lock_text(version: str = VERSION, **files: dict) -> str:
    lines = ["# fixture copy of components.lock [tools.claude-code]", "[claude-code]",
             f'version = "{version}"']
    for arch, f in files.items():
        lines += ["", f"[claude-code.{arch}]"]
        lines += [f"{key} = {toml_value(value)}" for key, value in f.items()]
    return "\n".join(lines) + "\n"


def wait_until(condition, within_s: float = 10) -> bool:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def file_entry(data: bytes, platform: str = "linux-x64", version: str = VERSION) -> dict:
    return {"url": f"https://downloads.claude.ai/claude-code-releases/{version}/{platform}/claude",
            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


class World:
    def __init__(self, mod, proxy_mod, pki: Path, tmp: Path, *, cert: str = "host",
                 allow: frozenset[str] | None = None):
        self.mod = mod
        self.tmp = tmp
        self.root = tmp / "claude-code"
        self.root.mkdir(mode=0o750)
        self.marker = tmp / "the-binary-ran"
        self.data = fake_binary(self.marker)
        self.lock = tmp / "claude-code.lock"
        self.lock.write_text(lock_text(amd64=file_entry(self.data),
                                       arm64=file_entry(self.data[::-1], "linux-arm64")))
        self.lock.chmod(0o644)
        self.origin = Origin(pki, cert)
        self.origin.answers[PATH_X64] = Answer(body=self.data)
        self.egress = EgressInThread(proxy_mod, self.origin.port, allow)
        self.ca = pki / "ca.pem"

    def settings(self, **change):
        base = dict(lock=str(self.lock), root=str(self.root), proxy=("127.0.0.1", self.egress.port),
                    ca_file=str(self.ca), lock_owner=os.getuid(), machine="x86_64")
        base.update(change)
        return self.mod.Settings(**base)

    def run(self, capsys=None, **change) -> tuple[int, str, str]:
        code = self.mod.install(self.settings(**change))
        out, err = capsys.readouterr() if capsys is not None else ("", "")
        return code, out, err

    @property
    def final(self) -> Path:
        return self.root / "versions" / VERSION / "claude"

    def tree(self) -> list[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))

    def executables(self) -> list[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")
                      if p.is_file() and not p.is_symlink() and os.stat(p).st_mode & 0o111)

    def close(self):
        self.egress.close()
        self.origin.close()


@pytest.fixture
def world(mod, proxy_mod, pki, tmp_path):
    w = World(mod, proxy_mod, pki, tmp_path)
    yield w
    w.close()


def assert_installed(w: World) -> None:
    st = os.lstat(w.final)
    assert stat.S_ISREG(st.st_mode)
    assert stat.S_IMODE(st.st_mode) == 0o750
    assert w.final.read_bytes() == w.data
    assert os.readlink(w.root / "current") == f"versions/{VERSION}"
    assert (w.root / "current" / "claude").read_bytes() == w.data
    assert not [p for p in w.tree() if ".tmp." in p], w.tree()
    assert not w.marker.exists(), "the installer ran the binary"


def assert_nothing_installed(w: World) -> None:
    assert not w.final.exists() and not w.final.is_symlink()
    assert not (w.root / "current").exists() and not (w.root / "current").is_symlink()
    assert w.executables() == [], w.executables()
    assert not [p for p in w.tree() if ".tmp." in p], w.tree()
    assert not w.marker.exists(), "the installer ran the binary"


def assert_no_body_printed(out: str, err: str) -> None:
    assert BODY_MARK not in out + err
    assert "bp-egress: refused" not in out + err


# --- constants: what the installer can reach, and from where it reads ------------------------


def test_every_destination_and_path_is_a_constant(mod):
    """No variable chooses a host, port, URL, interpreter or script: the proxy, the host, the
    port and the origin are constants of the image; the host and port are never taken from the
    lock, whose URL must equal the constant origin's path for its version and platform."""
    assert mod.PROXY == ("egress", 8180)
    assert (mod.HOST, mod.PORT) == (HOST, 443)
    assert mod.ORIGIN == check_tools_lock.ORIGIN == f"https://{HOST}/claude-code-releases/"
    assert mod.LOCK == "/opt/bp/etc/claude-code.lock"
    assert mod.ROOT == "/opt/claude-code"
    assert mod.CA_FILE == "/etc/ssl/certs/ca-certificates.crt"
    assert mod.PYTHON == "/usr/bin/python3"
    assert mod.SCRIPT == "/opt/bp/libexec/bp-claude-install"
    assert mod.CLEAN_ENV == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    assert mod.PLATFORMS == {"x86_64": ("amd64", "linux-x64"), "aarch64": ("arm64", "linux-arm64")}
    assert mod.MAX_BYTES == check_tools_lock.MAX_BYTES
    defaults = mod.Settings()
    assert (defaults.lock, defaults.root, defaults.proxy, defaults.ca_file, defaults.lock_owner,
            defaults.machine) == (mod.LOCK, mod.ROOT, mod.PROXY, mod.CA_FILE, 0, None)
    # The proxy lets the one host through (Task 4.10's list).
    assert HOST in {line.strip() for line in ALLOW.read_text().splitlines()}
    assert INSTALLER.read_text().splitlines()[0] == "#!/usr/bin/python3 -I"
    assert os.access(INSTALLER, os.X_OK)


ALLOWED_IMPORTS = {"dataclasses", "errno", "fcntl", "hashlib", "http.client", "os",
                   "re", "secrets", "shutil", "socket", "ssl", "stat", "sys", "time", "tomllib"}


def test_the_code_reads_no_variable_and_runs_nothing(mod):
    """The installer's code reads the environment in one place only, clean_start, which
    replaces it with CLEAN_ENV before anything else runs; it imports nothing that reads proxy
    variables (urllib) and nothing that starts a program (subprocess); the only exec is
    clean_start's re-exec of the constant interpreter on the constant script."""
    tree = ast.parse(INSTALLER.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert imported <= ALLOWED_IMPORTS, imported - ALLOWED_IMPORTS
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name, func in funcs.items():
        attrs = {n.attr for n in ast.walk(func) if isinstance(n, ast.Attribute)}
        names = {n.id for n in ast.walk(func) if isinstance(n, ast.Name)}
        if name == "clean_start":
            assert {"environ", "execve"} <= attrs, attrs
            attrs -= {"environ", "execve"}
        assert not attrs & {"environ", "environb", "getenv", "putenv", "argv"}, (name, attrs)
        assert not attrs & {"system", "popen", "execv", "execve", "execvp", "execvpe", "execl",
                            "execlp", "spawnv", "spawnl", "posix_spawn", "fork"}, (name, attrs)
        assert not names & {"eval", "exec", "compile", "__import__", "open_code"}, (name, names)
    # sys.argv is read once, by the main guard, and handed to main(), which refuses any argument.
    argv = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "argv"]
    guard = [n for n in tree.body if isinstance(n, ast.If) and "__main__" in ast.unparse(n.test)]
    assert len(argv) == 1 and len(guard) == 1 and argv[0] in list(ast.walk(guard[0])), argv


def test_clean_start_re_executes_the_constant_script_with_the_fixed_environment(mod, monkeypatch):
    """test_claude_install_reads_no_variable, part 1: whatever the environment holds (proxy
    variables, OpenSSL's configuration and CA paths, glibc's resolver aliases, Python's paths),
    the installer re-executes /usr/bin/python3 -I -B on its own constant path with exactly
    CLEAN_ENV, before it reads the lock or opens a socket; a run whose environment already is
    CLEAN_ENV goes on in place."""
    calls = []
    monkeypatch.setattr(mod.os, "execve", lambda *a: calls.append(a))
    hostile = {"HTTPS_PROXY": "http://198.51.100.7:3128", "HTTP_PROXY": "http://198.51.100.7:1",
               "https_proxy": "http://198.51.100.7:2", "ALL_PROXY": "socks5://198.51.100.7",
               "NO_PROXY": "*", "SSL_CERT_FILE": "/tmp/evil.pem", "SSL_CERT_DIR": "/tmp",
               "OPENSSL_CONF": "/tmp/evil.cnf", "OPENSSL_MODULES": "/tmp",
               "HOSTALIASES": "/tmp/aliases", "RES_OPTIONS": "ndots:0",
               "PYTHONPATH": "/tmp/evil", "PYTHONHOME": "/tmp", "LD_PRELOAD": "/tmp/evil.so"}
    monkeypatch.setattr(mod.os, "environ", dict(hostile))
    mod.clean_start()
    assert calls == [("/usr/bin/python3", ["/usr/bin/python3", "-I", "-B",
                                           "/opt/bp/libexec/bp-claude-install"],
                      {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})]
    calls.clear()
    monkeypatch.setattr(mod.os, "environ", {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    mod.clean_start()
    assert calls == []
    # Even one extra variable, or a changed value, is a reason to start clean.
    for env in ({"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/"},
                {"PATH": "/tmp:/usr/bin:/bin", "LANG": "C.UTF-8"}, {"PATH": "/usr/bin:/bin"}):
        monkeypatch.setattr(mod.os, "environ", env)
        mod.clean_start()
    assert len(calls) == 3


def test_claude_install_reads_no_variable(world, capsys, monkeypatch):
    """Part 2: with hostile proxy, CA and path variables set in the process, the download still
    goes to the constant host through the configured proxy only and is checked against the
    configured CA file only (the hostile SSL_CERT_FILE would not verify the fixture)."""
    for key, value in {"HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
                       "https_proxy": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9",
                       "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": "*",
                       "SSL_CERT_FILE": str(world.tmp / "missing.pem"),
                       "SSL_CERT_DIR": str(world.tmp), "PYTHONPATH": str(world.tmp)}.items():
        monkeypatch.setenv(key, value)
    code, out, err = world.run(capsys)
    assert code == 0, err
    assert_installed(world)
    assert world.egress.lookups == [HOST]
    assert world.egress.dials == [(PUBLIC, 443)]
    assert [(m, p) for m, p, _ in world.origin.requests] == [("GET", PATH_X64)]


def test_the_main_entry_refuses_any_argument(mod, capsys):
    for argv in (["--lock", "/tmp/x"], ["x"], ["-h"]):
        assert mod.main(argv) == 2
        assert "takes no argument" in capsys.readouterr().err


# --- the image's lock ------------------------------------------------------------------------


def test_the_image_lock_is_components_lock_s_entry():
    """The image carries components.lock's [tools.claude-code] version, URLs, sha256 and sizes
    for both architectures, byte for byte as build/check_tools_lock.py --image-lock writes them
    (no hand edit can let the two drift)."""
    entry = check_tools_lock.load(REPO_ROOT / "components.lock")["claude-code"]
    assert IMAGE_LOCK.read_text() == check_tools_lock.image_lock(entry)
    data = tomllib.loads(IMAGE_LOCK.read_text())
    assert data == {"claude-code": {"version": entry["version"],
                                    **{arch: dict(entry["files"][arch]) for arch in ("amd64", "arm64")}}}
    proc = subprocess.run([sys.executable, "-I", "-B", str(REPO_ROOT / "build" / "check_tools_lock.py"),
                           "--image-lock"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == IMAGE_LOCK.read_text()


@pytest.mark.parametrize("machine, arch", [("x86_64", "amd64"), ("aarch64", "arm64")])
def test_the_installer_accepts_the_shipped_lock(mod, machine, arch):
    entry = check_tools_lock.load(REPO_ROOT / "components.lock")["claude-code"]
    pin = mod.read_lock(str(IMAGE_LOCK), machine, IMAGE_LOCK.stat().st_uid)
    want = entry["files"][arch]
    assert (pin.version, pin.arch, pin.sha256, pin.size) == (
        entry["version"], arch, want["sha256"], want["size"])
    assert mod.ORIGIN + pin.path.removeprefix("/claude-code-releases/") == want["url"]
    assert pin.size > 256 * 1024 * 1024, "the cap is the lock's size, not fetch_verified's"


GOOD = {"url": "https://downloads.claude.ai/claude-code-releases/2.1.317/linux-x64/claude",
        "sha256": "a" * 64, "size": 1000}
GOOD_ARM = {**GOOD, "url": GOOD["url"].replace("linux-x64", "linux-arm64")}


@pytest.mark.parametrize("text, needle", [
    ("not = [toml", "not a readable lock"),
    ("", "no [claude-code] table"),
    (lock_text("2.1", amd64=GOOD, arm64=GOOD_ARM), "X.Y.Z"),
    (lock_text("2.1.317-beta.1", amd64=GOOD, arm64=GOOD_ARM), "X.Y.Z"),
    (lock_text(arm64=GOOD_ARM), "no amd64 entry"),
    (lock_text(amd64={**GOOD, "url": "https://downloads.claude.ai.evil.example/claude-code-releases/2.1.317/linux-x64/claude"},
               arm64=GOOD_ARM), "url must be"),
    (lock_text(amd64={**GOOD, "url": "http://downloads.claude.ai/claude-code-releases/2.1.317/linux-x64/claude"},
               arm64=GOOD_ARM), "url must be"),
    (lock_text(amd64={**GOOD, "url": "https://downloads.claude.ai:8443/claude-code-releases/2.1.317/linux-x64/claude"},
               arm64=GOOD_ARM), "url must be"),
    (lock_text(amd64={**GOOD, "url": GOOD["url"].replace("2.1.317", "2.1.318")}, arm64=GOOD_ARM),
     "url must be"),
    (lock_text(amd64={**GOOD, "url": GOOD["url"].replace("linux-x64", "linux-x64-musl")},
               arm64=GOOD_ARM), "url must be"),
    (lock_text(amd64={**GOOD, "url": GOOD["url"] + "?x=1"}, arm64=GOOD_ARM), "url must be"),
    (lock_text(amd64=GOOD_ARM, arm64=GOOD_ARM), "url must be"),
    (lock_text(amd64={**GOOD, "sha256": "A" * 64}, arm64=GOOD_ARM), "sha256"),
    (lock_text(amd64={**GOOD, "sha256": "a" * 63}, arm64=GOOD_ARM), "sha256"),
    (lock_text(amd64={**GOOD, "size": 0}, arm64=GOOD_ARM), "size"),
    (lock_text(amd64={**GOOD, "size": -5}, arm64=GOOD_ARM), "size"),
    (lock_text(amd64={**GOOD, "size": 512 * 1024 * 1024 + 1}, arm64=GOOD_ARM), "size"),
    (lock_text(amd64={**GOOD, "size": "1000"}, arm64=GOOD_ARM), "size"),
    (lock_text(amd64={**GOOD, "size": True}, arm64=GOOD_ARM), "size"),
    (lock_text(amd64={**GOOD, "extra": "x"}, arm64=GOOD_ARM), "unknown key"),
    (lock_text(amd64=GOOD, arm64=GOOD_ARM, riscv64=GOOD), "unknown key"),
    (lock_text(amd64=GOOD, arm64=GOOD_ARM) + "[other]\nx = 1\n", "unknown table"),
])
def test_a_malformed_lock_is_refused_with_exit_2_and_no_network(world, capsys, text, needle):
    trap = Trap()
    try:
        world.lock.write_text(text)
        code, out, err = world.run(capsys, proxy=("127.0.0.1", trap.port))
        assert code == 2, (out, err)
        assert needle in err, err
        assert trap.accepted == 0
    finally:
        trap.close()
    assert_nothing_installed(world)


def test_a_lock_that_is_a_link_writable_or_foreign_is_refused(world, capsys):
    real = world.lock.read_text()
    other = world.tmp / "elsewhere.lock"
    other.write_text(real)
    world.lock.unlink()
    world.lock.symlink_to(other)
    assert world.run(capsys)[0] == 2
    world.lock.unlink()
    world.lock.write_text(real)
    for mode in (0o664, 0o646):
        world.lock.chmod(mode)
        code, _, err = world.run(capsys)
        assert code == 2 and "writable" in err, err
    world.lock.chmod(0o644)
    code, _, err = world.run(capsys, lock_owner=os.getuid() + 1)
    assert code == 2 and "owned by" in err, err
    code, _, err = world.run(capsys, lock=str(world.tmp / "absent.lock"))
    assert code == 2 and "not a readable lock" in err, err
    assert world.egress.lines == []
    assert_nothing_installed(world)


def test_an_unknown_machine_is_refused(world, capsys):
    code, _, err = world.run(capsys, machine="riscv64")
    assert code == 2 and "riscv64" in err, err
    assert world.egress.lines == []


@pytest.mark.parametrize("machine, path", [("x86_64", PATH_X64), ("aarch64", PATH_ARM)])
def test_each_machine_downloads_its_own_platform(world, capsys, machine, path):
    data = world.data if machine == "x86_64" else world.data[::-1]
    world.origin.answers[path] = Answer(body=data)
    code, _, err = world.run(capsys, machine=machine)
    assert code == 0, err
    assert [p for _, p, _ in world.origin.requests] == [path]
    assert world.final.read_bytes() == data


# --- a first install -------------------------------------------------------------------------


def test_a_first_install_goes_through_egress_and_lands_atomically(world, capsys):
    code, out, err = world.run(capsys)
    assert code == 0, err
    assert_installed(world)
    # One tunnel, to the one listed host on 443, allowed by the shipped list.
    assert world.egress.lookups == [HOST]
    assert world.egress.dials == [(PUBLIC, 443)]
    assert wait_until(lambda: len(world.egress.allowed()) == 1), world.egress.lines
    assert f"name={HOST} port=443" in world.egress.allowed()[0]
    method, path, headers = world.origin.requests[0]
    assert (method, path, headers.get("host")) == ("GET", PATH_X64, HOST)
    assert headers.get("accept-encoding") == "identity"
    assert len(world.origin.requests) == 1
    # One line per stage on stdout, each with the program's name; nothing on stderr.
    lines = out.splitlines()
    assert lines and all(line.startswith("bp-claude-install: ") for line in lines), lines
    assert any("downloaded" in line and str(len(world.data)) in line for line in lines), lines
    assert any(f"current -> versions/{VERSION}" in line for line in lines), lines
    assert err == ""
    assert_no_body_printed(out, err)
    # The tree: the lock file for concurrent runs, the version, and current; nothing else.
    assert world.tree() == [".bp-claude-install.lock", "current", "versions",
                            f"versions/{VERSION}", f"versions/{VERSION}/claude"]
    for d in (world.root / "versions", world.root / "versions" / VERSION):
        assert stat.S_IMODE(os.lstat(d).st_mode) == 0o750, d
    assert stat.S_IMODE(os.lstat(world.root / ".bp-claude-install.lock").st_mode) == 0o600


def test_claude_install_refuses_checksum_mismatch(world, capsys):
    """A download with one byte changed: exit 1, nothing executable is left, nothing in the
    final place, no temporary file, no current."""
    bad = bytearray(world.data)
    bad[len(bad) // 2] ^= 0x01
    world.origin.answers[PATH_X64] = Answer(body=bytes(bad))
    code, out, err = world.run(capsys)
    assert code == 1
    assert "sha256" in err and "does not match" in err, err
    assert_nothing_installed(world)
    assert_no_body_printed(out, err)


@pytest.mark.parametrize("answer, needle", [
    # Content-Length differs from the lock: refused before the body is read.
    (lambda d: Answer(body=d + b"x"), "Content-Length"),
    (lambda d: Answer(body=d[:-1]), "Content-Length"),
    # No Content-Length, more bytes than the lock: stopped at size + 1.
    (lambda d: Answer(body=d * 3, length=None), "more than the lock's"),
    # No Content-Length, fewer bytes: truncated.
    (lambda d: Answer(body=d[:-10], length=None), "truncated"),
    # Content-Length right, the connection closes early: truncated.
    (lambda d: Answer(body=d, cut_after=len(d) // 2), "truncated"),
    (lambda d: Answer(body=b"", length=None), "truncated"),
])
def test_a_wrong_size_or_truncated_download_is_refused(world, capsys, answer, needle):
    world.origin.answers[PATH_X64] = answer(world.data)
    code, out, err = world.run(capsys)
    assert code == 1
    assert needle in err, err
    assert_nothing_installed(world)
    assert_no_body_printed(out, err)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_to_another_host_is_not_followed(world, capsys, status):
    world.origin.answers[PATH_X64] = Answer(
        status=status, body=f"moved {BODY_MARK}".encode(),
        headers=(("Location", f"https://files.example.org{PATH_X64}"),))
    code, out, err = world.run(capsys)
    assert code == 1
    assert f"answered {status}" in err and "redirect" in err, err
    assert "files.example.org" not in out + err
    assert world.egress.lookups == [HOST] and world.egress.dials == [(PUBLIC, 443)]
    assert len(world.origin.requests) == 1
    assert_nothing_installed(world)
    assert_no_body_printed(out, err)


@pytest.mark.parametrize("status", [403, 404, 500, 503])
def test_an_error_status_is_a_failure_and_its_body_is_never_shown(world, capsys, status):
    world.origin.answers[PATH_X64] = Answer(status=status, body=f"error {BODY_MARK}".encode())
    code, out, err = world.run(capsys)
    assert code == 1 and f"answered {status}" in err, err
    assert_nothing_installed(world)
    assert_no_body_printed(out, err)


def test_a_refusal_by_egress_is_a_failure_and_its_text_is_never_shown(mod, proxy_mod, pki,
                                                                    tmp_path, capsys):
    """The shipped proxy with a list that lacks the host refuses the CONNECT (403, its fixed
    body): exit 1 naming the status, nothing installed, the origin never asked."""
    w = World(mod, proxy_mod, pki, tmp_path, allow=frozenset({"api.anthropic.com"}))
    try:
        code, out, err = w.run(capsys)
        assert code == 1
        assert "egress refused" in err and "403" in err, err
        assert w.origin.requests == [] and w.egress.dials == []
        assert_nothing_installed(w)
        assert_no_body_printed(out, err)
    finally:
        w.close()


def test_a_proxy_that_is_not_there_is_a_failure(world, capsys):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    code, _, err = world.run(capsys, proxy=("127.0.0.1", port))
    assert code == 1 and "cannot reach egress" in err, err
    assert_nothing_installed(world)


def test_a_proxy_answer_that_is_not_http_is_a_failure(world, capsys):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        conn, _ = srv.accept()
        conn.recv(4096)
        conn.sendall(f"SSH-2.0-nope {BODY_MARK}\r\n\r\n".encode())
        conn.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        code, out, err = world.run(capsys, proxy=srv.getsockname())
    finally:
        t.join(5)
        srv.close()
    assert code == 1 and "egress" in err, err
    assert_nothing_installed(world)
    assert_no_body_printed(out, err)


@pytest.mark.parametrize("cert, needle", [("stranger", "certificate"), ("wrongname", "certificate")])
def test_tls_is_checked_against_the_image_ca_file_and_the_host_name(mod, proxy_mod, pki,
                                                                    tmp_path, capsys, cert, needle):
    """A certificate from a CA the image does not trust, or one for another name: exit 1 before
    any request is sent through the tunnel."""
    w = World(mod, proxy_mod, pki, tmp_path, cert=cert)
    try:
        code, out, err = w.run(capsys)
        assert code == 1 and needle in err and "TLS" in err, err
        assert w.origin.requests == []
        assert_nothing_installed(w)
    finally:
        w.close()


# --- reruns ----------------------------------------------------------------------------------


def test_claude_install_idempotent_without_network(world, capsys):
    """A second run with the version already in place makes no connection at all (the proxy
    address is a trap that counts accepts), keeps the same file (same inode) and exits 0."""
    assert world.run(capsys)[0] == 0
    inode = os.lstat(world.final).st_ino
    trap = Trap()
    try:
        code, out, err = world.run(capsys, proxy=("127.0.0.1", trap.port))
    finally:
        trap.close()
    assert code == 0, err
    assert trap.accepted == 0
    assert "already installed" in out, out
    assert os.lstat(world.final).st_ino == inode
    assert_installed(world)
    assert len(world.origin.requests) == 1


def test_a_rerun_repairs_current_and_the_mode_without_network(world, capsys):
    assert world.run(capsys)[0] == 0
    current = world.root / "current"
    for broken in ("missing", "elsewhere", "directory"):
        if current.is_symlink() or current.is_file():
            current.unlink()
        elif current.is_dir():
            shutil.rmtree(current)
        if broken == "elsewhere":
            current.symlink_to("/tmp")
        elif broken == "directory":
            current.mkdir()
            (current / "claude").write_text("not the binary")
        world.final.chmod(0o700)
        trap = Trap()
        try:
            code, _, err = world.run(capsys, proxy=("127.0.0.1", trap.port))
        finally:
            trap.close()
        assert code == 0, (broken, err)
        assert trap.accepted == 0, broken
        assert_installed(world)


def test_a_tampered_installed_file_is_replaced(world, capsys):
    assert world.run(capsys)[0] == 0
    world.final.write_bytes(b"#!/bin/sh\necho tampered\n")
    world.final.chmod(0o750)
    code, out, err = world.run(capsys)
    assert code == 0, err
    assert "does not match" in out, out
    assert_installed(world)
    assert len(world.origin.requests) == 2


def test_a_planted_link_in_the_final_place_is_replaced_not_followed(world, capsys):
    victim = world.tmp / "victim"
    victim.write_bytes(b"keep me")
    (world.root / "versions" / VERSION).mkdir(parents=True, mode=0o750)
    world.final.symlink_to(victim)
    (world.root / "current").symlink_to(str(victim.parent))
    code, _, err = world.run(capsys)
    assert code == 0, err
    assert_installed(world)
    assert victim.read_bytes() == b"keep me"
    # A version directory that is a link is replaced by a real directory.
    shutil.rmtree(world.root / "versions")
    elsewhere = world.tmp / "elsewhere"
    elsewhere.mkdir()
    (world.root / "versions").symlink_to(elsewhere)
    code, _, err = world.run(capsys)
    assert code == 0, err
    assert not (world.root / "versions").is_symlink()
    assert list(elsewhere.iterdir()) == []
    assert_installed(world)


def test_an_install_root_that_is_not_ours_is_refused(world, capsys):
    real = world.root
    link = world.tmp / "root-link"
    link.symlink_to(real)
    code, _, err = world.run(capsys, root=str(link))
    assert code == 1 and "install root" in err, err
    real.chmod(0o770)
    code, _, err = world.run(capsys)
    assert code == 1 and "install root" in err, err
    real.chmod(0o750)
    assert world.egress.lines == []


def test_temporary_files_of_a_killed_run_are_removed(world, capsys):
    versions = world.root / "versions"
    versions.mkdir(mode=0o750)
    left = [versions / f".{VERSION}.tmp.0123456789abcdef", versions / ".2.1.300.tmp.fedcba9876543210",
            world.root / ".current.tmp.00112233445566aa"]
    for p in left[:2]:
        p.write_bytes(b"partial")
    left[2].symlink_to("versions/nowhere")
    keep = versions / "notes.txt"
    keep.write_text("not ours to remove")
    code, out, err = world.run(capsys)
    assert code == 0, err
    assert not [p for p in left if p.exists() or p.is_symlink()]
    assert keep.read_text() == "not ours to remove"
    assert "removed 3 temporary" in out, out
    assert_installed(world)


# --- a kill at any point ---------------------------------------------------------------------

DRIVER = r"""
import importlib.machinery, importlib.util, json, os, signal, sys
sys.dont_write_bytecode = True
script, settings, mode = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]
loader = importlib.machinery.SourceFileLoader("bp_claude_install_killed", script)
mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
sys.modules[loader.name] = mod
loader.exec_module(mod)
real = os.replace
def replace(src, dst, *a, **k):
    if mode == "before-final" and str(dst).endswith("/claude"):
        os.kill(os.getpid(), signal.SIGKILL)
    if mode == "before-current" and str(dst).endswith("/current"):
        os.kill(os.getpid(), signal.SIGKILL)
    return real(src, dst, *a, **k)
mod.os.replace = replace
settings["proxy"] = tuple(settings["proxy"])
sys.exit(mod.install(mod.Settings(**settings)))
"""


def start_driver(world: World, tmp_path: Path, mode: str) -> subprocess.Popen:
    driver = tmp_path / "driver" / "kill_driver.py"
    driver.parent.mkdir(exist_ok=True)
    driver.write_text(DRIVER)
    s = dataclasses.asdict(world.settings())
    return subprocess.Popen([sys.executable, "-I", "-B", str(driver), str(INSTALLER),
                             json.dumps(s), mode], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def test_a_kill_between_download_and_rename_leaves_nothing_in_place(world, capsys, tmp_path):
    """SIGKILL after the download is verified, just before the rename into place: the final
    place and current stay empty, the verified file stays a temporary one; the next run
    removes it and installs from the network again."""
    proc = start_driver(world, tmp_path, "before-final")
    proc.communicate(timeout=120)
    assert proc.returncode == -signal.SIGKILL
    assert not world.final.exists() and not (world.root / "current").exists()
    temps = [p for p in world.tree() if ".tmp." in p]
    assert len(temps) == 1 and re.fullmatch(rf"versions/\.{re.escape(VERSION)}\.tmp\.[0-9a-f]{{16}}",
                                            temps[0]), temps
    code, out, err = world.run(capsys)
    assert code == 0, err
    assert "removed 1 temporary" in out, out
    assert_installed(world)
    assert len(world.origin.requests) == 2


def test_a_kill_during_the_download_leaves_nothing_in_place(world, capsys, tmp_path):
    world.origin.answers[PATH_X64] = Answer(body=world.data, stall_after=len(world.data) // 3)
    proc = start_driver(world, tmp_path, "none")
    deadline = time.monotonic() + 60
    temp = None
    while time.monotonic() < deadline:
        found = [p for p in (world.root / "versions").glob(".*.tmp.*")] if (
            world.root / "versions").is_dir() else []
        if found and found[0].stat().st_size > 0:
            temp = found[0]
            break
        time.sleep(0.05)
    assert temp is not None, "the download never started"
    assert stat.S_IMODE(temp.stat().st_mode) == 0o600, "a partial file must not be executable"
    proc.kill()
    proc.communicate(timeout=30)
    world.origin.release.set()
    assert not world.final.exists() and not (world.root / "current").exists()
    world.origin.answers[PATH_X64] = Answer(body=world.data)
    code, _, err = world.run(capsys)
    assert code == 0, err
    assert_installed(world)


def test_a_kill_before_current_is_switched_is_finished_without_network(world, capsys, tmp_path):
    proc = start_driver(world, tmp_path, "before-current")
    proc.communicate(timeout=120)
    assert proc.returncode == -signal.SIGKILL
    assert world.final.read_bytes() == world.data
    assert not (world.root / "current").exists()
    trap = Trap()
    try:
        code, _, err = world.run(capsys, proxy=("127.0.0.1", trap.port))
    finally:
        trap.close()
    assert code == 0, err
    assert trap.accepted == 0
    assert_installed(world)


def test_two_runs_at_once_take_turns(world, capsys, tmp_path):
    """The second run waits on the install root's lock file, then finds the version in place
    and makes no request of its own."""
    world.origin.answers[PATH_X64] = Answer(body=world.data, stall_after=len(world.data) // 2)
    first = start_driver(world, tmp_path, "none")
    assert wait_until(lambda: (world.root / "versions").is_dir()
                      and bool(list((world.root / "versions").glob(".*.tmp.*"))), 60), \
        "the first run never started its download"
    second = start_driver(world, tmp_path, "none")
    time.sleep(1.0)
    assert second.poll() is None, "the second run did not wait for the first"
    world.origin.answers[PATH_X64] = Answer(body=world.data)
    world.origin.release.set()
    out1, err1 = first.communicate(timeout=120)
    out2, err2 = second.communicate(timeout=120)
    assert first.returncode == 0, err1
    assert second.returncode == 0, err2
    assert "already installed" in out2, out2
    assert len(world.origin.requests) == 1
    assert_installed(world)
