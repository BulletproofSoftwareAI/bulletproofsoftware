"""The terminal's pinned tools, in the built images (Task 4.4, "Terminal tools pinned" in
docs/m4-test-rules.md). Needs Docker and the built images; no stack is started.

- -workspace: bash, git and jq at the versions build/wolfi-workspace.lock pins, working
  as bp (uid 7400) on a read-only root; /opt/bp/libexec/ttyd, root 0755, the bytes
  build/third-party.lock pins for the machine, version 1.7.7; and ttyd under the options the
  terminal's slice (S9) will start it with behaves as docs/base-images.md "ttyd (Task 4.4)"
  records (loopback only, the base path, the origin check, the "tty" subprotocol, the frames).
  No tmux since the owner's ruling W2: this file's ttyd runs a shell itself.
- -python-services: the Terminal page's screen, ghostty-web's module, its WebAssembly and the
  module it imports, and the fallback, xterm.js, its stylesheet and the fit addon, byte for byte
  the members of the pinned npm tarballs, root 0644, with their MIT licences.
"""

from __future__ import annotations

import json
import re
import tomllib

import pytest

from compose_harness import REPO_ROOT
from test_images import own_images, run_image

pytestmark = pytest.mark.container

BP = "7400:7400"
THIRD_PARTY = tomllib.loads((REPO_ROOT / "build" / "third-party.lock").read_text())
# SHA-256 of each member the home app's image takes from the pinned tarballs (computed on
# 2026-11-18 from the tarballs whose own SHA-256 is in build/third-party.lock).
XTERM_FILES = {
    "xterm.js": "14903579ff54664cd72f8e8699e6961a6272c21863ec1c3b118cdc8af5d4a972",
    "xterm.css": "854a7c0fb70e8b1a083c16797ab827299fb18744f5ad34f227b48337e33293c6",
    "addon-fit.js": "ba3ea256ce0620a0992a197d6c9baea64823fc93d8da07a9e366ca9943c18527",
}
XTERM_LICENSES = {
    "xterm": "b569f629d00f2626a8100df2a1798210535621e42164dfd426a6fe5aac7b0ccd",
    "xterm-addon-fit": "e256f01188af527e4d06d21d06fbf785ae9c50d4b328bf03cbe0ba7f0aa4228f",
}
# ghostty-web 0.4.0's members (computed on 2026-11-21 from the tarball whose SHA-256 is in
# build/third-party.lock, after its sha512 matched the registry's integrity value).
GHOSTTY_FILES = {
    "__vite-browser-external-2447137e.js": "f8c456031e5001c0cda4837cd9ee3a33d79beeba120ec633ec9d990632fb2aa6",
    "ghostty-vt.wasm": "d6f0326f1874ad2ce9f289e3a4a0c5f3507d4cb38d8747e4b287def470a0c60a",
    "ghostty-web.js": "078b3fe37e4ef469d3f3d7772ee263070f8613e5a6f5ff305c85778907f45e72",
}
GHOSTTY_LICENSE = "5eccd0eeca906db6d661b64dd05e1d4a4b2e49d37d43bbcfd2c8cce4d7832920"

# Runs inside the workspace image as bp: starts ttyd with the options of the lane's design on
# loopback, then speaks HTTP and WebSocket to it with the standard library and prints one JSON
# object. /tmp is the only writable place (a tmpfs), so it stands in for /work and bp's home.
TTYD_CLIENT = r'''
import base64, hashlib, json, os, socket, struct, subprocess, time
env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "SHELL": "/bin/bash", "LANG": "C.UTF-8"}
ttyd = subprocess.Popen(["/opt/bp/libexec/ttyd", "-i", "127.0.0.1", "-p", "7681", "-b", "/terminal",
                         "-W", "-O", "-m", "2", "-w", "/tmp", "/bin/bash", "-l"],
                        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
out = {}
try:
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", 7681), timeout=1).close()
            break
        except OSError:
            time.sleep(0.2)

    def http(path):
        s = socket.create_connection(("127.0.0.1", 7681), timeout=5)
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:7681\r\nConnection: close\r\n\r\n".encode())
        buf = b""
        while True:
            d = s.recv(65536)
            if not d:
                break
            buf += d
        s.close()
        head, _, body = buf.partition(b"\r\n\r\n")
        return head.split(b"\r\n")[0].decode(), body

    def upgrade(path, origin, protocol="tty"):
        s = socket.create_connection(("127.0.0.1", 7681), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET {path} HTTP/1.1", "Host: 127.0.0.1:7681", "Upgrade: websocket",
                 "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if protocol:
            lines.append(f"Sec-WebSocket-Protocol: {protocol}")
        if origin:
            lines.append(f"Origin: {origin}")
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            d = s.recv(4096)
            if not d:
                break
            buf += d
        head, _, rest = buf.partition(b"\r\n\r\n")
        return s, head.decode("latin-1"), rest

    def send(s, payload):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x82]) + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + struct.pack(">H", n))
        s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def frames(s, rest, seconds):
        """(opcode, payload) of every frame received in SECONDS; pings are not answered."""
        got, end = [], time.time() + seconds
        while time.time() < end:
            s.settimeout(max(0.05, end - time.time()))
            try:
                d = s.recv(65536)
            except OSError:
                break
            if not d:
                break
            rest += d
        while len(rest) >= 2:
            n, at = rest[1] & 0x7F, 2
            if n == 126:
                n, at = struct.unpack(">H", rest[2:4])[0], 4
            elif n == 127:
                n, at = struct.unpack(">Q", rest[2:10])[0], 10
            if len(rest) < at + n:
                break
            got.append((rest[0] & 0x0F, rest[at:at + n]))
            rest = rest[at + n:]
        return got

    out["page"] = http("/terminal")[0]
    status, body = http("/terminal/")
    out["page_slash"] = [status, b"<title>ttyd - Terminal</title>" in body]
    status, body = http("/terminal/token")
    out["token"] = [status, body.decode()]
    out["ws_no_upgrade"] = http("/terminal/ws")[0]
    out["root"] = http("/")[0]
    for name, origin in (("foreign", "http://evil.example"), ("none", None),
                         ("other_port", "http://127.0.0.1:9999")):
        s, head, _ = upgrade("/terminal/ws", origin)
        out["origin_" + name] = head.split("\r\n")[0]
        s.close()
    s, head, _ = upgrade("/ws", "http://127.0.0.1:7681")
    out["without_base_path"] = head.split("\r\n")[0]
    s.close()
    s, head, rest = upgrade("/terminal/ws", "http://127.0.0.1:7681")
    out["same_origin"] = head.split("\r\n")[0]
    out["subprotocol"] = [line.split(":", 1)[1].strip() for line in head.split("\r\n")
                          if line.lower().startswith("sec-websocket-protocol:")]
    out["before_first_message"] = len(frames(s, rest, 1.0))
    send(s, json.dumps({"AuthToken": "", "columns": 100, "rows": 30}).encode())
    first = frames(s, b"", 3.0)
    out["server_types"] = sorted({p[:1].decode("latin-1") for op, p in first if op == 2})
    send(s, b"0printf 'M=%s uid=%s pwd=%s size=%s\\n' $((40+2)) $(id -u) $(pwd) \"$(stty size)\"\n")
    text = b"".join(p[1:] for op, p in frames(s, b"", 3.0) if op == 2 and p[:1] == b"0").decode("utf-8", "replace")
    out["shell"] = [line.strip() for line in text.splitlines() if line.startswith("M=42 ")][:1]
    send(s, b"1" + json.dumps({"columns": 91, "rows": 27}).encode())
    frames(s, b"", 1.0)
    send(s, b"0stty size\n")
    text = b"".join(p[1:] for op, p in frames(s, b"", 2.0) if op == 2 and p[:1] == b"0").decode("utf-8", "replace")
    # Every whole line that is only `stty size`'s answer (the echoed command line is not).
    out["resized"] = [line.strip() for line in text.splitlines()
                      if line.strip() and all(w.isdigit() for w in line.split()) and len(line.split()) == 2]
    # IPv4 and IPv6 both: a listener on :: or ::1 shows only in tcp6.
    out["listen"] = [line.split()[1] for table in ("/proc/net/tcp", "/proc/net/tcp6")
                     for line in open(table).read().splitlines()[1:] if line.split()[3] == "0A"]
    uids = set()
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                uids.add(os.stat(f"/proc/{p}").st_uid)
            except FileNotFoundError:  # it exited after the listing
                pass
    out["uids"] = sorted(uids)
    s.close()
finally:
    ttyd.terminate()
    ttyd.wait(timeout=10)
print(json.dumps(out))
'''


def workspace() -> str:
    return own_images()["workspace"][0]


def lock_versions() -> dict[str, str]:
    text = (REPO_ROOT / "build" / "wolfi-workspace.lock").read_text()
    return dict(re.findall(r"^([a-z0-9.+_-]+)=(\S+) cooled ", text, re.M))


def test_ttyd_is_the_locked_binary_and_roots():
    proc = run_image(workspace(), BP, ["-c", "t=/opt/bp/libexec/ttyd; uname -m; stat -c '%u:%g:%a %F' $t; "
                                              "sha256sum $t | cut -d' ' -f1; $t --version"])
    assert proc.returncode == 0, proc.stderr
    machine, owner, digest, version = proc.stdout.strip().split("\n")
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[machine]
    assert owner == "0:0:755 regular file"
    entry = THIRD_PARTY["ttyd"]
    assert digest == entry["files"][arch]["sha256"]
    assert entry["files"][arch]["url"].endswith(f"/ttyd.{machine}")
    assert version.startswith(f"ttyd version {entry['version']}-"), version


def test_the_terminal_tools_run_as_bp_at_the_locked_versions():
    pins = lock_versions()
    # SHELL as the run script sets it: bp's passwd shell is nologin.
    script = ("set -e; export HOME=/tmp SHELL=/bin/bash; cd /tmp; bash --version | head -n 1; git --version; "
              "jq --version; git init -q -b main r; cd r; git config user.email bp@example.invalid; "
              "git config user.name bp; echo one > f; git add f; git commit -q -m one; "
              "git clone -q /tmp/r /tmp/c; git -C /tmp/c log --oneline | wc -l; "
              "echo '{\"a\":[1,2]}' | jq -c .a; bash -c 'true | false; echo ${PIPESTATUS[1]}'; "
              "id -u; TERM=xterm-256color infocmp >/dev/null && echo xterm-256color; "
              "if command -v tmux >/dev/null; then echo tmux; else echo no-tmux; fi")
    proc = run_image(workspace(), BP, ["-c", script], init=True)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.strip().split("\n")
    upstream = {name: pins[name].rsplit("-r", 1)[0] for name in ("bash", "git", "jq")}
    assert lines[0].startswith(f"GNU bash, version {upstream['bash']}."), lines[0]
    assert lines[1].startswith(f"git version {upstream['git']}"), lines[1]
    assert lines[2] == f"jq-{upstream['jq']}", lines[2]
    # No tmux since the owner's ruling W2 (build/wolfi-workspace.lock no longer pins it).
    assert lines[3:] == ["1", "[1,2]", "1", "7400", "xterm-256color", "no-tmux"], lines


def test_no_optional_git_helper_package_and_one_tls_library():
    """What the lock leaves out is not in the image either: apk's database lists exactly the
    lock (the build checks that); here, the files that would betray another source. curl is a
    terminal tool since 2026-11-30, so it is no longer among the commands that must be absent."""
    proc = run_image(workspace(), BP, ["-c", "ls /usr/lib/libssl.so.* /usr/lib/libcrypto.so.* | sort; "
                                              "command -v ssh perl ttyd || true; "
                                              "ls /usr/libexec/git-core/git-daemon 2>/dev/null || true"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["/usr/lib/libcrypto.so.4", "/usr/lib/libssl.so.4"], proc.stdout


def test_ttyd_under_the_terminals_options_behaves_as_measured():
    """docs/base-images.md, "ttyd (Task 4.4)": the facts slice S9's run script and Caddy route
    rely on, on the shipped binary, as bp, on a read-only root."""
    proc = run_image(workspace(), BP, ["-I", "-c", TTYD_CLIENT], entrypoint="/usr/bin/python3",
                     init=True, timeout_s=120)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout.strip().split("\n")[-1])
    assert got["page"].startswith("HTTP/1.1 302"), got
    assert got["page_slash"] == ["HTTP/1.1 200 OK", True], got
    assert got["token"] == ["HTTP/1.1 200 OK", '{"token": ""}'], got
    assert got["ws_no_upgrade"].startswith("HTTP/1.1 404") and got["root"].startswith("HTTP/1.1 404"), got
    # A refused upgrade gets no 101: ttyd closes the connection without a response.
    for name in ("origin_foreign", "origin_none", "origin_other_port", "without_base_path"):
        assert " 101 " not in got[name], (name, got[name])
    assert got["same_origin"].startswith("HTTP/1.1 101"), got
    assert got["subprotocol"] == ["tty"], got
    # Nothing is sent, and no process started, before the client's first JSON message.
    assert got["before_first_message"] == 0, got
    # Server frames: '1' window title, '2' preferences, '0' output.
    assert got["server_types"] == ["0", "1", "2"], got
    # Both sizes are inferred, measured in the trial: with no tmux status row, every row is the
    # shell's (with tmux, measured: size=29 100 and 26 91).
    assert got["shell"] == ["M=42 uid=7400 pwd=/tmp size=30 100"], got
    assert got["resized"] == ["27 91"], got
    # Loopback only (0100007F = 127.0.0.1), port 7681 (1E01), and every process is bp's.
    assert got["listen"] == ["0100007F:1E01"], got
    assert got["uids"] == [7400], got


def test_the_home_app_image_carries_the_pinned_xterm_files():
    image, user = own_images()["python-services"]
    proc = run_image(image, user, ["-c", "cd /opt/bp/bphome/app/bphome/static/xterm && ls -A | tr '\\n' ' '; echo; "
                                         "sha256sum addon-fit.js xterm.css xterm.js; stat -c '%u:%g:%a' . *; "
                                         "sha256sum /usr/share/licenses/xterm/LICENSE "
                                         "/usr/share/licenses/xterm-addon-fit/LICENSE"])
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.strip().split("\n")
    assert lines[0].split() == ["addon-fit.js", "xterm.css", "xterm.js"], lines[0]
    assert {name: digest for digest, name in (line.split() for line in lines[1:4])} == XTERM_FILES
    assert lines[4:8] == ["0:0:755", "0:0:644", "0:0:644", "0:0:644"], lines[4:8]
    assert [line.split()[0] for line in lines[8:10]] == [XTERM_LICENSES["xterm"],
                                                        XTERM_LICENSES["xterm-addon-fit"]]


def test_the_home_app_image_carries_the_pinned_ghostty_web_files():
    """The Terminal page's screen since the owner's ruling W2: the three members of ghostty-web
    0.4.0, byte for byte, root 0644 in a root 0755 folder, with the MIT licence."""
    image, user = own_images()["python-services"]
    proc = run_image(image, user, ["-c", "cd /opt/bp/bphome/app/bphome/static/ghostty && ls -A | tr '\\n' ' '; echo; "
                                         "sha256sum __vite-browser-external-2447137e.js ghostty-vt.wasm "
                                         "ghostty-web.js; stat -c '%u:%g:%a' . *; "
                                         "sha256sum /usr/share/licenses/ghostty-web/LICENSE"])
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.strip().split("\n")
    assert sorted(lines[0].split()) == sorted(GHOSTTY_FILES), lines[0]
    assert {name: digest for digest, name in (line.split() for line in lines[1:4])} == GHOSTTY_FILES
    assert lines[4:8] == ["0:0:755", "0:0:644", "0:0:644", "0:0:644"], lines[4:8]
    assert lines[8].split()[0] == GHOSTTY_LICENSE, lines[8]
