"""The browser terminal through the running stack (Task 4.4, M4 slice S9). Written in S9 and
NOT run there: the lane's builder held no container slot (lane 1's pull request 39 had the
suite lock). The offline halves are tests/unit/test_workspace_terminal.py,
test_front_routes.py and test_compose_config.py.

A test stack scales claude-install to 0, so the terminal runs without Claude Code: its light
is amber "Claude Code is not installed" (compose_harness.EXPECTED_AMBER) and ttyd still starts.
Each WebSocket here is spoken with the standard library: the handshake through the front door,
then ttyd's first message, as the Terminal page sends it (static/terminal.js).
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import subprocess
import time
import uuid

import pytest

from compose_harness import (EXPECTED_AMBER, OLLAMA_STUB_FILE, OLLAMA_STUB_MODELS, REPO_ROOT,
                             SESSION_COOKIE, healthz_answer)

pytestmark = pytest.mark.container

SERVICE = "workspace"
# bp-login-shell, which resets SIGPIPE and joins or starts the one lasting session (ruling 46).
TTYD_LINE = ("/opt/bp/libexec/ttyd -i 127.0.0.1 -p 7681 -b /terminal -W -O -m 2 -w /work "
             "/opt/bp/libexec/bp-login-shell")
TTYD_ENV = {"HOME=/home/bp", "CLAUDE_CONFIG_DIR=/data/claude", "PATH=/usr/local/bin:/usr/bin:/bin",
            "TERM=xterm-256color", "LANG=C.UTF-8", "SHELL=/bin/bash"}
CSP = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
TERMINAL_CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; frame-ancestors 'self'; "
                "base-uri 'none'; form-action 'self'")


def upgrade(stack, path: str = "/terminal/ws", origin: str | None = "same",
            session: bool = True, host: str | None = None, extra: dict[str, str] | None = None):
    """Send a WebSocket upgrade to the front door; returns (status line or "closed", headers,
    the open socket or None)."""
    fhost, fport = stack.front()
    sock = socket.create_connection((fhost, fport), timeout=10)
    hostport = host or f"localhost:{fport}"
    lines = [f"GET {path} HTTP/1.1", f"Host: {hostport}", "Upgrade: websocket",
             "Connection: Upgrade", f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}",
             "Sec-WebSocket-Version: 13", "Sec-WebSocket-Protocol: tty"]
    if origin == "same":
        lines.append(f"Origin: http://{hostport}")
    elif origin is not None:
        lines.append(f"Origin: {origin}")
    if session and stack.session:
        lines.append(f"Cookie: {SESSION_COOKIE}={stack.session}; other=1")
    for k, v in (extra or {}).items():
        lines.append(f"{k}: {v}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            return "closed", {}, None
        head += chunk
    text, _, rest = head.partition(b"\r\n\r\n")
    first, *hdrs = text.decode("latin-1").split("\r\n")
    headers = {}
    for h in hdrs:
        k, _, v = h.partition(":")
        headers.setdefault(k.strip().lower(), []).append(v.strip())
    if " 101 " not in first + " ":
        sock.close()
        return first, headers, None
    sock.settimeout(10)
    return first, headers, (sock, rest)


def send_frame(sock, payload: bytes, op: int = 2) -> None:
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
    sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def read_frames(conn, until: bytes, timeout_s: float = 20, typed: bytes = b"") -> bytes:
    """Server frames until the joined output frames ("0" type) hold UNTIL. TYPED is what the first
    page of a new session sent at once: when its shell was faster than the page, the holder asks
    its query first and drops what came before the answer. So answer, as a browser does, and type
    it again."""
    sock, buf = conn
    out = b""
    deadline = time.monotonic() + timeout_s

    def more() -> bytes:
        """What comes next. A closed connection gives b"" for ever: that is a failure, not a wait."""
        assert time.monotonic() < deadline, out[-500:]
        data = sock.recv(65536)
        assert data, ("the connection was closed", out[-500:])
        return data

    while until not in out:
        assert time.monotonic() < deadline, out[-500:]
        while len(buf) < 2:
            buf += more()
        n = buf[1] & 0x7f
        off = 2
        if n == 126:
            while len(buf) < 4:
                buf += more()
            n, off = struct.unpack(">H", buf[2:4])[0], 4
        elif n == 127:
            while len(buf) < 10:
                buf += more()
            n, off = struct.unpack(">Q", buf[2:10])[0], 10
        while len(buf) < off + n:
            buf += more()
        payload, buf = buf[off:off + n], buf[off + n:]
        if payload[:1] == b"0":
            out += payload[1:]
        if typed and b"\x1b[5n" in out:
            send_frame(sock, b"0\x1b[0n")
            send_frame(sock, typed)
            typed = b""
    return out


def open_terminal(stack):
    status, headers, conn = upgrade(stack)
    assert conn is not None, (status, headers)
    send_frame(conn[0], json.dumps({"AuthToken": "", "columns": 100, "rows": 30}).encode(), op=1)
    return conn


SESSION_SOCKET = "/tmp/bp-terminal/socket"
# End the holder, bp-terminal-session, which is no child of ttyd's; its shell gets SIGHUP.
END_HOLDER = r'''import glob, os, signal
for path in glob.glob("/proc/[0-9]*/cmdline"):
    try:
        if b"/opt/bp/libexec/bp-terminal-session" in open(path, "rb").read().split(b"\0")[:4]:
            os.kill(int(path.split("/")[2]), signal.SIGKILL)
    except OSError:
        pass
try:
    os.unlink("/tmp/bp-terminal/socket")
except FileNotFoundError:
    pass
'''


def session_there(stack) -> bool:
    return stack.exec(SERVICE, ["test", "-S", SESSION_SOCKET], user="7400").returncode == 0


def end_session(stack) -> None:
    """End the terminal's one session whatever runs in it, and see it gone: the next page starts
    a new one."""
    proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", END_HOLDER], user="7400")
    assert proc.returncode == 0, proc.stderr


def wait_closed(conn, timeout_s: float = 20) -> None:
    """The server closes CONN. ttyd pings every 5 s, so a recv timeout alone would never end."""
    deadline = time.monotonic() + timeout_s
    conn[0].settimeout(2)
    while time.monotonic() < deadline:
        try:
            if not conn[0].recv(65536):
                return
        except TimeoutError:
            pass
    raise AssertionError("the page was not sent away")


def join_terminal(stack):
    """A page that joins the running session, and answers the holder's query as a browser does."""
    conn = open_terminal(stack)
    old = read_frames(conn, b"\x1b[5n")
    send_frame(conn[0], b"0\x1b[0n")
    return conn, old


def run_in_terminal(stack, command: str, marker: str) -> str:
    """COMMAND in a session of its own: the session outlives its socket (ruling 46), so it is
    ended here, or the next caller would read this one's screen."""
    conn = open_terminal(stack)
    try:
        typed = b"0" + f"{command}; echo {marker}-$((40+2))\r".encode()
        send_frame(conn[0], typed)
        return read_frames(conn, f"{marker}-42".encode(), typed=typed).decode("utf-8", "replace")
    finally:
        conn[0].close()
        end_session(stack)


def test_a_session_outlives_its_connection_and_ends_with_its_shell(stack):
    """The owner's ruling 46 (2026-12-24): a job started in the terminal keeps running when the
    socket closes without a close frame, and the next page returns to the same shell and sees its
    output again, every line of it. A page that joins
    sends the other away, and `exit` ends the session, so the page after that has a new shell."""
    stack.wait_healthy()
    end_session(stack)
    first = open_terminal(stack)
    typed = (b"0" + b"KEPT=yes; seq 1 3000; echo PID=$$.; (sleep 4; echo job-$((40+2)) > /tmp/r46) & "
                    b"echo up-$((40+2))\r")
    send_frame(first[0], typed)
    pid = re.search(rb"PID=(\d+)\.", read_frames(first, b"up-42", typed=typed)).group(1)
    first[0].close()
    time.sleep(6)
    assert stack.exec(SERVICE, ["cat", "/tmp/r46"], user="7400").stdout.strip() == "job-42"
    second, old = join_terminal(stack)
    assert re.findall(rb"(?<=[\r\n])(\d+)\r\n", old) == [str(n).encode() for n in range(1, 3001)]
    send_frame(second[0], b"0" + b"echo again=$KEPT:$$:$((40+2))\r")
    read_frames(second, b"again=yes:" + pid + b":42")
    third, _ = join_terminal(stack)
    send_frame(third[0], b"0" + b"echo third=$$:$((40+2))\r")
    read_frames(third, b"third=" + pid + b":42")
    wait_closed(second)
    send_frame(third[0], b"0exit\r")
    wait_closed(third)
    assert not session_there(stack)
    stack.exec(SERVICE, ["rm", "-f", "/tmp/r46"], user="7400")
    out = run_in_terminal(stack, "echo new=${KEPT:-none}:$$.", "fresh")
    assert re.search(r"new=none:(\d+)\.", out) and f"new=none:{pid.decode()}." not in out, out[-500:]


def verdict(stack) -> dict:
    proc = stack.exec("bphome", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('workspace', 8099, "
                                 "timeout=10); c.request('GET', '/healthz/services'); "
                                 "print(c.getresponse().read().decode())"])
    return json.loads(proc.stdout)["services"][0]



def started_at(stack, service: str = "workspace") -> str:
    cid = stack.compose("ps", "-q", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", "{{.State.StartedAt}}", cid],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def new_session(stack, marker: str) -> str:
    """What a user does after setup (W34, 2026-11-24): open a terminal session, with no
    restart. bp-login-shell runs bp-claude-seed --judge-only before the shell; what the session
    shows up to the marker is returned, and the container must not have restarted."""
    before = started_at(stack)
    out = run_in_terminal(stack, "true", marker)
    assert started_at(stack) == before, "the terminal restarted"
    assert "bp-login-shell:" not in out, out[-2000:]
    return out


def test_terminal_volumes_are_bps_on_a_fresh_stack(stack):
    """Since m38-s44's fix the -workspace image has no /data/claude (its build check fails if it
    has one), so on a fresh stack, with the root file system read-only, the claude-config
    volume's mount point comes from Docker and its owner and mode from init's volume-owners row
    alone: both of the terminal's volumes must be bp's, 7400:7400 0700, real directories, and
    bp must be able to write in them."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["sh", "-c", "for d in /data/claude /home/bp; do "
                                "[ -d \"$d\" ] && [ ! -L \"$d\" ] || echo \"$d: not a directory\"; "
                                "echo \"$d $(stat -c %u:%g:%a \"$d\")\"; done; "
                                "t=/data/claude/.bp-probe-$$ && : > \"$t\" && rm \"$t\" && echo writable"],
                      user="7400")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split("\n") == ["/data/claude 7400:7400:700", "/home/bp 7400:7400:700",
                                       "writable", ""], proc.stdout
    mounts = stack.exec(SERVICE, ["sh", "-c", "cat /proc/self/mountinfo"]).stdout.splitlines()
    points = [line.split()[4] for line in mounts]
    assert "/data/claude" in points and "/home/bp" in points, points
    assert [line.split()[5].split(",")[0] for line in mounts if line.split()[4] == "/"] == ["ro"], mounts


def test_the_bash_tools_pinned_shell_is_bash(stack):
    """The managed env pins CLAUDE_CODE_SHELL=/bin/bash (governance's secret-output rewrite needs
    bash or zsh; /bin/sh here is busybox ash): in the running terminal that path is a real bash
    5.3, not a link to busybox, and the managed file there says so. That Claude Code's Bash tool
    then runs it needs a signed-in Claude Code (Task 4.6 row G8)."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["/bin/sh", "-c", "[ -f /bin/bash ] && [ ! -L /bin/bash ] && "
                                "[ -x /bin/bash ] && echo regular; "
                                "/bin/bash -c 'echo \"bash=${BASH_VERSION}\"'"], user="7400")
    lines = proc.stdout.splitlines()
    assert proc.returncode == 0 and lines[:1] == ["regular"], (proc.stdout, proc.stderr)
    assert len(lines) == 2 and lines[1].startswith("bash=5.3."), lines
    managed = json.loads(stack.exec(SERVICE, ["cat", "/etc/claude-code/managed-settings.json"],
                                    user="7400").stdout)
    assert managed["env"]["CLAUDE_CODE_SHELL"] == "/bin/bash", managed["env"]


def test_terminal_requires_login(stack):
    """No session, no socket: the route's forward_auth answers the login redirect, and no
    upgrade reaches the workspace container; the page itself is behind the same gate."""
    stack.wait_healthy()
    status, headers, conn = upgrade(stack, session=False)
    assert conn is None and " 302 " in status + " ", (status, headers)
    assert headers.get("location") == ["/login"], headers
    status, got, _ = stack.raw("GET", "/terminal")
    assert (status, got.get("location")) == (302, "/login")
    # With the session: the page is the home app's, under its own policy.
    status, headers, body = stack.fetch("GET", "/terminal")
    # fetch keeps the header names as sent (Content-Security-Policy): compare them lower-cased.
    assert status == 200 and {k.lower(): v for k, v in headers}["content-security-policy"] == TERMINAL_CSP
    assert '<script type="module" src="/static/terminal.js"></script>' in body
    assert {k.lower(): v for k, v in stack.fetch("GET", "/system")[1]}["content-security-policy"] == CSP


def test_terminal_runs_as_bp_in_work(stack):
    """Through the front door: the session is a login bash, as bp (7400:7400 with groups 7401,
    and since Task 4.5 7108 and 7014: tests/container/test_workspace_privilege.py), in /work,
    with exactly the run script's environment, run by ttyd through bp-login-shell and
    bp-terminal-session: no tmux."""
    stack.wait_healthy()
    out = run_in_terminal(stack, 'echo "R=$(id -u):$(id -g):$(id -G | tr " " ,):$(pwd):$SHELL:$HOME:'
                                 '$CLAUDE_CONFIG_DIR:${TMUX:-no-tmux}:$(shopt -q login_shell && echo login)"',
                          "done")
    found = re.search(r"R=7400:7400:([0-9,]+):/work:/bin/bash:/home/bp:/data/claude:no-tmux:login", out)
    assert found, out[-800:]
    # The kernel keeps the supplementary groups sorted, so compare them as a set.
    assert set(found.group(1).split(",")) == {"7400", "7401", "7108", "7014"}, found.group(0)
    # The ttyd process: its argv and environment, read from /proc as bp.
    proc = stack.exec(SERVICE, ["sh", "-c", "for p in /proc/[0-9]*; do "
                                "c=$(tr '\\0' ' ' < $p/cmdline 2>/dev/null); case $c in "
                                "/opt/bp/libexec/ttyd*) echo \"$c\"; tr '\\0' '\\n' < $p/environ;; esac; done"],
                      user="7400")
    lines = proc.stdout.splitlines()
    assert lines and lines[0].strip() == TTYD_LINE, proc.stdout
    assert set(line for line in lines[1:] if line) == TTYD_ENV, proc.stdout


# The negative control of the test below, run by docker exec as bp in the same container: the
# same pipe with SIGPIPE set to its default and then ignored (subprocess resets signals before
# preexec_fn, so the setting is the one bash and yes start with). It prints yes's exit status
# from bash's PIPESTATUS. Measured in the image (2026-11-22, busybox yes, 3 of 3 each): at the
# default, yes is killed by SIGPIPE (141); ignored, it gets EPIPE, says "Broken pipe" and exits 1.
# Each runs in a session of its own, killed as a group if the deadline passes.
PIPE_CONTROL = """
import os, signal, subprocess
def run(handler):
    p = subprocess.Popen(["/bin/bash", "-c", "yes | head -c 1 >/dev/null; echo ${PIPESTATUS[0]}"],
                         start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, preexec_fn=lambda: signal.signal(signal.SIGPIPE, handler))
    try:
        return p.communicate(timeout=10)[0].strip()
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        return "hung"
print("DFL=" + run(signal.SIG_DFL) + " IGN=" + run(signal.SIG_IGN))
"""


def test_terminal_programs_start_with_sigpipe_at_its_default(stack):
    """ttyd ignores SIGPIPE (libwebsockets) and resets nothing before it execs its command;
    bp-login-shell and bp-terminal-session reset it, so a program run from the
    terminal starts with SIGPIPE at its default, as after a normal login: `yes | head` ends with
    yes killed by SIGPIPE (status 141). With SIGPIPE ignored, yes would get EPIPE and exit 1
    instead; the control shows the two statuses in this image, so the test tells them apart."""
    stack.wait_healthy()
    out = run_in_terminal(stack, 'echo "IGN=$(sed -n "s/^SigIgn:[[:space:]]*//p" /proc/self/status)"; '
                                 'yes 2>/dev/null | head -c 1 >/dev/null; echo "YES=${PIPESTATUS[0]}"',
                          "done")
    ign = re.search(r"IGN=([0-9a-f]+)\b", out)
    assert ign, out[-800:]
    # SigIgn is a hex bit mask; bit signo-1 is set when the signal is ignored. SIGPIPE is 13.
    assert int(ign.group(1), 16) & (1 << 12) == 0, ign.group(0)
    assert re.search(r"YES=141\b", out), out[-800:]
    control = stack.exec(SERVICE, ["python3", "-I", "-c", PIPE_CONTROL], user="7400", timeout_s=60)
    assert control.returncode == 0, control.stderr
    assert control.stdout.strip() == "DFL=141 IGN=1", control.stdout


def test_terminal_websocket_refuses_foreign_origin(stack):
    """Caddy compares Origin with the request's own http://host:port exactly (ttyd's -O ignores
    the scheme and reads past the port): every other origin is 403 and nothing is relayed."""
    stack.wait_healthy()
    _, port = stack.front()
    for origin in ("http://evil.example", f"https://localhost:{port}", f"http://localhost:{port}.evil.example",
                   f"http://localhost:{port + 1}", "null", f"http://LOCALHOST:{port}",
                   f"http://localhost:{port}/x", None):
        status, headers, conn = upgrade(stack, origin=origin)
        assert conn is None and " 403 " in status + " ", (origin, status)
    for path in ("/terminal/ws?arg=-c", "/TERMINAL/WS", "//terminal/ws", "/terminal/ws/",
                 "/terminal/", "/terminal/token", "/terminal/index.html", "/terminal/x/../ws"):
        status, headers, conn = upgrade(stack, path=path)
        assert conn is None and (" 404 " in status + " " or " 405 " in status + " "), (path, status)
    status, headers, body = stack.raw("POST", "/terminal/ws", session=True)
    assert (status, headers.get("allow")) == (405, "GET")
    status, _, _ = stack.raw("GET", "/terminal/ws", session=True)
    assert status == 404, "a plain GET of the socket path is no upgrade"


def test_terminal_reachable_only_through_front(stack):
    """ttyd listens on the container's loopback alone, the gateway relays :8180 only for front
    and bphome, and no other container of the stack can reach the relay or the health port."""
    stack.wait_healthy()
    listen = stack.exec(SERVICE, ["sh", "-c", "cat /proc/net/tcp /proc/net/tcp6"], user="7400").stdout
    ports = {int(m.group(2), 16): m.group(1) for m in
             re.finditer(r"^\s*\d+: ([0-9A-F]+):([0-9A-F]{4}) [0-9A-F]+:0000 0A ", listen, re.M)}
    assert ports.get(7681) == "0100007F", ports  # 127.0.0.1 only
    # The whole reply is read (to the close, at most 64 KiB): ttyd's headers alone fill the
    # first hundred bytes, so a shorter read could not tell a relayed reply from a refusal.
    probe = ("import socket, sys\ntry:\n    s = socket.create_connection(('workspace', 8180), timeout=5)\n"
             "    s.sendall(b'GET /terminal/token HTTP/1.0\\r\\n\\r\\n'); data = b''\n"
             "    while len(data) < 65536:\n        part = s.recv(65536)\n"
             "        if not part:\n            break\n        data += part\n"
             "    print(data.decode('latin-1') if data else 'closed')\n"
             "except OSError as e:\n    print('refused', e.__class__.__name__)\n")
    for other in ("egress", "project-state", "event-router", "a2a-gateway"):
        out = stack.exec(other, ["python3", "-I", "-c", probe]).stdout.strip()
        assert out == "closed" or out.startswith("refused "), (other, out)
    # exec hands back text with plain newlines, so the reply's CRLF arrive as "\n".
    out = stack.exec("bphome", ["python3", "-I", "-c", probe]).stdout.replace("\r\n", "\n")
    assert out.startswith("HTTP/1.") and " 200 " in out.split("\n", 1)[0] + " ", out
    assert "\n\n" in out and out.split("\n\n", 1)[1].strip() == '{"token": ""}', out
    ps = stack.compose("port", SERVICE, "8180", timeout_s=60)
    assert ps.returncode != 0 or not ps.stdout.strip(), ps.stdout


def test_terminal_relay_gets_no_cookie(stack):
    """The upgrade the workspace container receives carries no Cookie and no Authorization, and
    the 101 the browser gets has no Set-Cookie: no live session reaches the container bp
    controls. Measured at the relay: tcpdump is not in the image, so a stand-in listener
    replaces ttyd for one connection (the run script is stopped first)."""
    stack.wait_healthy()
    # The stand-in answers the relayed upgrade only. The gateway (its "does something still
    # answer on the service's port" check before a restart) and the service check connect to
    # 127.0.0.1:7681 too, and close without sending a request; a stand-in that took the first
    # connection alone would spin on that one and never accept the upgrade. So it reads each
    # connection to its blank line or its end, drops what is not the socket path, and goes on.
    recorder = r"""
import socket, time
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", 7681))
s.listen(8)
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    s.settimeout(max(0.1, deadline - time.monotonic()))
    try:
        c, _ = s.accept()
    except socket.timeout:
        break
    c.settimeout(5)
    head = b""
    try:
        while b"\r\n\r\n" not in head:
            part = c.recv(4096)
            if not part:
                break
            head += part
    except OSError:
        pass
    if not head.startswith(b"GET /terminal/ws "):
        c.close()
        continue
    open("/tmp/seen-head", "wb").write(head)
    c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
              b"Sec-WebSocket-Accept: x\r\nSet-Cookie: bp_session=from-workspace\r\n\r\n")
    c.close()
    break
"""
    pids = stack.exec(SERVICE, ["sh", "-c", "pkill -STOP -f '^/opt/bp/libexec/ttyd ' ; "
                                "pkill -KILL -f '^/opt/bp/libexec/ttyd '"], user="7400")
    assert pids.returncode in (0, 1), pids.stderr
    # The code goes in as an argument ("$1"), not inside the shell string: in double quotes
    # the shell keeps "\n" as two characters and Python would get one unparsable line.
    started = stack.exec(SERVICE, ["sh", "-c", 'python3 -I -c "$1" >/tmp/rec.log 2>&1 &', "sh",
                                   recorder], user="7400")
    assert started.returncode == 0, started.stderr
    time.sleep(1)
    try:
        status, headers, conn = upgrade(stack, extra={"Authorization": "Bearer EXAMPLE-not-a-token"})
    except TimeoutError:
        rec_log = stack.exec(SERVICE, ["cat", "/tmp/rec.log"], user="7400").stdout
        procs = stack.exec(SERVICE, ["ps", "-o", "pid,ppid,args"], user="7400").stdout
        pytest.fail(f"no answer to the upgrade; recorder log: {rec_log!r}; processes: {procs!r}")
    seen = stack.exec(SERVICE, ["cat", "/tmp/seen-head"], user="7400").stdout
    rec_log = stack.exec(SERVICE, ["cat", "/tmp/rec.log"], user="7400").stdout
    assert seen.startswith("GET /terminal/ws HTTP/1.1"), (seen, rec_log)
    lowered = seen.lower()
    assert "\ncookie:" not in lowered and "\nauthorization:" not in lowered, seen
    assert "set-cookie" not in headers, headers
    if conn:
        conn[0].close()
    stack.compose("restart", SERVICE, check=True, timeout_s=120)


def test_terminal_page_loads_nothing_outside(stack):
    """The page's files are the home app's own: every script and stylesheet it names is under
    /static on this origin, and none of them is the workspace container's; so are the
    ghostty-web module and WebAssembly its script imports and fetches."""
    stack.wait_healthy()
    status, headers, body = stack.fetch("GET", "/terminal")
    assert status == 200
    refs = re.findall(r'(?:src|href)="([^"]+)"', body)
    # Same-page anchors (base.html's skip link, "#main") load nothing; every other reference
    # is a path on this origin.
    assert all(r.startswith("#") or (r.startswith("/") and not r.startswith("//")) for r in refs), refs
    assert any(r == "/static/terminal.js" for r in refs), refs
    assert "/static/terminal.js" in refs and not [r for r in refs if "/static/xterm/" in r], refs
    for ref in ("/static/terminal.js", "/static/ghostty/ghostty-web.js",
                "/static/ghostty/__vite-browser-external-2447137e.js", "/static/ghostty/ghostty-vt.wasm"):
        got_status, got_headers, got = stack.fetch("GET", ref)
        # Not ttyd's own page (terminal.js names ttyd in its comments, so the word alone says
        # nothing): no HTML document, no ttyd title.
        assert got_status == 200 and "<title>ttyd" not in got.lower(), ref
        assert "<html" not in got[:500].lower() and "<!doctype" not in got[:500].lower(), ref
    # And terminal.js is byte for byte the home app's file in this repository.
    served = stack.fetch("GET", "/static/terminal.js")[2]
    assert served == (REPO_ROOT / "home/bphome/static/terminal.js").read_text(encoding="utf-8")
    assert "<title>ttyd" not in body


def test_workspace_runs_one_child_under_the_gateway(stack):
    """PID 1 is Docker's init, then stack-gateway, whose one child is the run script's exec,
    ttyd; every process is bp's; the light is amber, Claude Code not installed (a test stack)."""
    stack.wait_healthy()
    end_session(stack)
    # A process can exit between the glob and the reads (the 2026-11-26 dry run on ecac89b:
    # a row ['57', '', '', '']): one whose uid or parent cannot be read is skipped. A zombie
    # still has both, so its uid is checked; its command line is empty.
    proc = stack.exec(SERVICE, ["sh", "-c", "for p in /proc/[0-9]*; do "
                                "u=$(stat -c %u $p 2>/dev/null) && "
                                "pp=$(awk '/^PPid/{print $2}' $p/status 2>/dev/null) && "
                                "[ -n \"$pp\" ] || continue; "
                                "c=$(tr '\\0' ' ' 2>/dev/null < $p/cmdline); "
                                "echo \"${p#/proc/} $u $pp $c\"; done"], user="7400")
    rows = [line.split(" ", 3) for line in proc.stdout.splitlines() if line.strip()]
    assert {uid for _, uid, _, _ in rows} == {"7400"}, rows
    # The gateway itself: not docker-init, whose command line names it too, and not the health
    # check's /opt/bp/libexec/stack-gateway-check, which the same prefix would match.
    gateway = [r for r in rows
               if r[3].split()[:3] == ["/usr/bin/python3", "-I", "/opt/bp/libexec/stack-gateway"]]
    assert len(gateway) == 1, rows
    # No page is open and no session runs, so no holder either: the gateway's children are ttyd
    # and, at times, data/check.
    children = [r for r in rows
                if r[2] == gateway[0][0] and r[3].strip() and "data/check" not in r[3]]
    assert [c[3].strip() for c in children] == [TTYD_LINE], rows
    entry = verdict(stack)
    assert entry["state"] == "amber" and entry["reason"].startswith(EXPECTED_AMBER[SERVICE]), entry
    state = stack.exec(SERVICE, ["sh", "-c", "cat /tmp/bp-workspace/phase /tmp/bp-workspace/seed "
                                 "/tmp/bp-workspace/plugins"], user="7400").stdout
    assert state == "ready\nok\nskipped: Claude Code is not installed\n", state
    # The seed step ran as the real service: bp's settings hold the seed's keys.
    settings = json.loads(stack.exec(SERVICE, ["cat", "/data/claude/settings.json"], user="7400").stdout)
    seed = json.loads(stack.exec(SERVICE, ["cat", "/opt/bp/claude-seed/settings.json"], user="7400").stdout)
    assert set(seed) <= set(settings), (sorted(seed), sorted(settings))
    assert stack.http("/healthz") == healthz_answer(22)


def test_workspace_reaches_front_only_as_an_unauthenticated_client(stack):
    """From inside the terminal's container, front:8080 is a front door like any other: no
    session, so every page and the socket answer the login redirect, and the setup and API
    paths are closed to it as to anyone."""
    stack.wait_healthy()
    probe = ("import http.client, sys\nfor path in sys.argv[1:]:\n"
             "    c = http.client.HTTPConnection('front', 8080, timeout=10)\n"
             "    c.request('GET', path, headers={'Host': 'front:8080'})\n"
             "    r = c.getresponse(); print(path, r.status, r.getheader('Location'))\n")
    proc = stack.exec(SERVICE, ["python3", "-I", "-c", probe, "/", "/system", "/terminal",
                                "/terminal/ws", "/api/event-router/health"], user="7400")
    rows = dict((line.split(" ", 1)[0], line.split(" ", 1)[1]) for line in proc.stdout.splitlines())
    for path in ("/", "/system", "/terminal", "/terminal/ws"):
        assert rows[path] == "302 /login", (path, rows)
    # The event-router API is behind /auth/ready and event-router's own keys, not the session
    # (Caddyfile, block 6), so from here it answers what it answers any client without one.
    outside, _, _ = stack.raw("GET", "/api/event-router/health")
    assert rows["/api/event-router/health"].split(" ", 1)[0] == str(outside), (rows, outside)
    # It holds no session to replay: nothing of the home app's data is mounted.
    # Since Task 4.5 (slice S10) its one secret mount is its own, /secrets/workspace (bp's
    # scoped tokens, empty in release one); no other service's secrets directory is mounted.
    mounts = stack.exec(SERVICE, ["cat", "/proc/self/mounts"], user="7400").stdout
    points = [line.split()[1] for line in mounts.splitlines() if len(line.split()) > 1]
    assert not [p for p in points if p.startswith("/data/bphome")], mounts
    assert [p for p in points if p == "/secrets" or p.startswith("/secrets/")] == [
        "/secrets/workspace"], mounts


# --- Task 4.3 (2026-11-20; spec M4, open call N15 a): validation-gate's judge on the relay -----
#
# The terminal's judge reaches the user's Ollama through the stack's Ollama relay
# (ollama-relay:8180, workspace on its gateway's list, the relay on agent), never through
# egress. A stub Ollama outside the stack, on edge, as test_memory.py's roundtrip runs one:
# it lists one model of "the user's" (no table names it: Marc's ruling, 2026-11-20, the judge
# is the user's pick on the setup page), answers /api/generate with a PASS verdict, and prints
# one JSON line per request (method, path, Host, header names, the body's model).
STUB_MODEL = "users-own-judge:7b"
JUDGE_STUB = r"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
MODEL = "users-own-judge:7b"
class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def answer(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        try:
            model = json.loads(body).get("model") if body else None
        except ValueError:
            model = "unreadable"
        print(json.dumps({"method": method, "path": self.path, "host": self.headers.get("Host"),
                          "headers": sorted(k.lower() for k in self.headers.keys()),
                          "model": model}), flush=True)
        if (method, self.path) == ("GET", "/api/tags"):
            doc, status = {"models": [{"name": MODEL}]}, 200
        elif (method, self.path) == ("POST", "/api/generate"):
            doc, status = {"response": json.dumps({"verdict": "PASS", "reason": "stub"}),
                           "done": True}, 200
        else:
            doc, status = {"error": "not found"}, 404
        out = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(out)
    def do_GET(self):
        self.answer("GET")
    def do_POST(self):
        self.answer("POST")
    def log_message(self, *args):
        pass
print("stub: listening", flush=True)
ThreadingHTTPServer(("0.0.0.0", 11434), Stub).serve_forever()
"""

# Run in the terminal's container as bp: validation-gate from the image's seed, as a hook of
# Claude Code meets it (the run script's constants plus the managed env, its proxy variables
# and NO_PROXY included), with the config bp-claude-seed wrote at the terminal's start. It
# resolves the judge (auto) and asks it once.
JUDGE_PROBE = r"""
import json, os, sys
managed = json.load(open("/etc/claude-code/managed-settings.json", encoding="utf-8"))
os.environ.clear()
os.environ.update({"HOME": "/home/bp", "CLAUDE_CONFIG_DIR": "/data/claude", "LANG": "C.UTF-8",
                   "TERM": "xterm-256color"})
os.environ.update(managed["env"])
sys.path.insert(0, "/opt/bp/claude-seed/marketplace/plugins/validation-gate")
import completion_claim_gate as g
backend, problem = g.resolve_judge()
verdict = (g.call_verifier("All tests pass.", "(no transcript)", backend=backend)
           if backend == "ollama" else None)
print(json.dumps({"source": g.CONFIG_SOURCE, "problem": g.CONFIG_PROBLEM, "url": g.OLLAMA_URL,
                  "model": g.OLLAMA_MODEL, "judge": g.JUDGE_SETTING, "metered": g.ALLOW_METERED,
                  "backend": backend, "why": problem,
                  "verdict": None if verdict is None else verdict.get("verdict")}))
"""

# One connection to HOST:PORT; what came back in five seconds ("" when the peer closed it).
PEER_PROBE = r"""
import json, socket, sys
out = {}
try:
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=5)
except OSError as exc:
    print(json.dumps({"error": exc.__class__.__name__}))
    sys.exit(0)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /api/tags HTTP/1.1\r\nHost: x\r\n\r\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
print(json.dumps(out))
"""

RESOLVES = ("import socket, sys\nfor name in sys.argv[1:]:\n    try:\n"
            "        socket.getaddrinfo(name, 8180)\n        print(name, 'resolved')\n"
            "    except OSError:\n        print(name, 'no answer')\n")


def stub_seen(name: str) -> list[dict]:
    proc = subprocess.run(["docker", "logs", name], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    return [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]


def test_the_judge_reaches_ollama_through_the_relay_and_nothing_new(stack_factory):
    """With BP_OLLAMA_URL naming a stub Ollama outside the stack, and the stub's model picked as
    the judge on the setup page (then a new terminal session, no restart: W34): the
    terminal's validation-gate reads the seeded config (/data/claude/validation-gate/
    config.json), resolves its judge to Ollama at http://ollama-relay:8180/api/generate with
    the chosen model, and gets the
    stub's PASS through the relay, directly (NO_PROXY), not through egress; the stub saw only
    the relay's requests, with no credential header. Nothing else is new: egress, also on
    agent, gets no answer from the relay's gateway (nor does a stranger on agent); the relay
    gets none from egress's; the terminal still resolves none of the internal services; and
    egress's list in the image is the repository's."""
    stack = stack_factory(start=False)
    stub = f"{stack.project}-ollama-stub"
    stack.env["BP_OLLAMA_URL"] = f"http://{stub}:11434"
    stack.up()
    try:
        run = subprocess.run(["docker", "run", "-d", "--rm", "--pull", "never", "--name", stub,
                              "--network", f"{stack.project}_edge", "--read-only",
                              "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                              "--user", "7000:7000", "--entrypoint", "python3",
                              stack.env["BP_INIT_IMAGE"], "-I", "-u", "-c", JUDGE_STUB],
                             capture_output=True, text=True, timeout=120)
        assert run.returncode == 0, run.stderr[-1000:]
        stack.wait_healthy(setup=False)
        stack.setup_through_form(address=f"http://{stub}:11434", judge=STUB_MODEL)
        new_session(stack, "judge-session")
        deadline = time.monotonic() + 60
        # The line names its source (W12): BP_OLLAMA_URL, set above, wins over setup's.
        while (f"ollama-relay: on (BP_OLLAMA_URL): relaying http://{stub}:11434 on :11434"
               not in stack.logs("ollama-relay")):
            assert time.monotonic() < deadline, "the relay did not turn on"
            time.sleep(2)

        proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", JUDGE_PROBE], user="7400")
        assert proc.returncode == 0, proc.stderr[-2000:]
        got = json.loads(proc.stdout.strip().splitlines()[-1])
        assert got["source"] == "/data/claude/validation-gate/config.json", got
        assert got["problem"] is None, got
        assert got["url"] == "http://ollama-relay:8180/api/generate", got
        assert got["model"] == STUB_MODEL and got["judge"] == "auto", got
        assert got["metered"] is False, got
        assert (got["backend"], got["verdict"]) == ("ollama", "PASS"), got

        seen = stub_seen(stub)
        assert ("GET", "/api/tags") in [(r["method"], r["path"]) for r in seen], seen
        generate = [r for r in seen if (r["method"], r["path"]) == ("POST", "/api/generate")]
        assert len(generate) == 1 and generate[0]["model"] == STUB_MODEL, seen
        for request in seen:
            assert request["host"] == f"{stub}:11434", request
            # Accept-Encoding is Python urllib's own "identity" (train 2b, 2026-11-20): it names
            # no one and carries nothing; a credential header would still fail here.
            assert set(request["headers"]) <= {"host", "content-type", "accept",
                                               "accept-encoding", "content-length",
                                               "connection", "user-agent"}, request
        # Directly, not through egress: egress answers a plain-HTTP request 405 and logs it;
        # its own health probe sends a GET, so only a POST would be the judge's.
        assert 'reason="method POST; only CONNECT is served"' not in stack.logs("egress")

        # egress shares agent with the relay; the relay's gateway does not let it in.
        refused = stack.exec("egress", ["/usr/bin/python3", "-I", "-c", PEER_PROBE,
                                        "ollama-relay", "8180"])
        assert refused.returncode == 0, refused.stderr[-1000:]
        out = json.loads(refused.stdout)
        assert out.get("reply") == "", out
        assert (f"stack-gateway: refused a connection from {out['ip']} (allowed: bphome, "
                f"memory, memory-dashboard, memory-mcp, workspace and loopback)") \
            in stack.logs("ollama-relay")
        # A stranger on agent (standing for front, which has no Python) gets no answer either.
        peer = f"{stack.project}-peer-{uuid.uuid4().hex[:8]}"
        probe = subprocess.run(["docker", "run", "--rm", "--pull", "never", "--name", peer,
                                "--network", f"{stack.project}_agent", "--read-only",
                                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                                "--user", "7000:7000", "--entrypoint", "python3",
                                stack.env["BP_INIT_IMAGE"], "-I", "-c", PEER_PROBE,
                                "ollama-relay", "8180"],
                               capture_output=True, text=True, timeout=120)
        assert probe.returncode == 0, probe.stderr[-1000:]
        assert json.loads(probe.stdout).get("reply") == "", probe.stdout
        # The relay gained no way out through agent: egress's gateway does not let it in.
        relay_out = stack.exec("ollama-relay", ["/usr/bin/python3", "-I", "-c", PEER_PROBE,
                                                "egress", "8180"])
        assert relay_out.returncode == 0, relay_out.stderr[-1000:]
        assert json.loads(relay_out.stdout).get("reply") == "", relay_out.stdout
        # The terminal resolves the relay and still none of the internal services.
        names = ["ollama-relay", "postgres", "qdrant", "valkey", "memory", "memory-dashboard",
                 "event-router", "metrics-engine", "project-state", "claude-install"]
        proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", RESOLVES, *names], user="7400")
        rows = dict(line.split(" ", 1) for line in proc.stdout.splitlines())
        assert rows == {n: ("resolved" if n == "ollama-relay" else "no answer") for n in names}, rows
        # egress's list is unchanged: the image's file is the repository's, and names no Ollama.
        listed = stack.exec("egress", ["cat", "/opt/bp/etc/egress/allow"]).stdout
        repo = (REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "etc" /
                "egress" / "allow").read_text()
        assert listed == repo and "ollama" not in listed.lower()
    finally:
        subprocess.run(["docker", "rm", "-f", stub], capture_output=True, text=True, timeout=120)


# Run in the terminal's container as bp: one request per argument (METHOD PATH), each on its
# own connection straight to the relay's gateway (http.client uses no proxy), with a JSON body;
# prints [status, body] for each.
RELAY_REQUESTS = r"""
import http.client, json, sys
out = []
for item in sys.argv[1:]:
    method, path = item.split(" ", 1)
    body = json.dumps({"model": "gemma4:26b", "name": "gemma4:26b", "prompt": "x",
                       "stream": False}).encode()
    c = http.client.HTTPConnection("ollama-relay", 8180, timeout=30)
    c.request(method, path, body=body, headers={"Content-Type": "application/json"})
    r = c.getresponse()
    out.append([r.status, r.read().decode("utf-8", "replace")])
    c.close()
print(json.dumps(out))
"""


def test_the_relay_refuses_model_management_from_the_terminal(stack_factory):
    """Review 1 of Task 4.3 (SECURITY.md, the relay's residual): the terminal reaches the same
    six routes through the relay as every caller (ollama-relay ROUTES) and nothing else. With a
    stub Ollama behind the relay, DELETE /api/delete and POST /api/pull from the terminal are
    refused 403 with the relay's fixed body and never reach the stub; POST /api/generate does."""
    stack = stack_factory(start=False)
    stub = f"{stack.project}-ollama-stub"
    stack.env["BP_OLLAMA_URL"] = f"http://{stub}:11434"
    stack.up()
    try:
        run = subprocess.run(["docker", "run", "-d", "--rm", "--pull", "never", "--name", stub,
                              "--network", f"{stack.project}_edge", "--read-only",
                              "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                              "--user", "7000:7000", "--entrypoint", "python3",
                              stack.env["BP_INIT_IMAGE"], "-I", "-u", "-c", JUDGE_STUB],
                             capture_output=True, text=True, timeout=120)
        assert run.returncode == 0, run.stderr[-1000:]
        stack.wait_healthy()
        deadline = time.monotonic() + 60
        # The line names its source (W12): BP_OLLAMA_URL, set above, wins over setup's.
        while (f"ollama-relay: on (BP_OLLAMA_URL): relaying http://{stub}:11434 on :11434"
               not in stack.logs("ollama-relay")):
            assert time.monotonic() < deadline, "the relay did not turn on"
            time.sleep(2)
        proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", RELAY_REQUESTS,
                                    "DELETE /api/delete", "POST /api/pull", "POST /api/generate"],
                          user="7400")
        assert proc.returncode == 0, proc.stderr[-2000:]
        delete, pull, generate = json.loads(proc.stdout.strip().splitlines()[-1])
        refusal = json.dumps({"error": "the relay forwards only Ollama's API"})
        assert delete == [403, refusal], delete
        assert pull == [403, refusal], pull
        assert generate[0] == 200 and json.loads(generate[1])["done"] is True, generate
        seen = [(r["method"], r["path"]) for r in stub_seen(stub)]
        assert ("POST", "/api/generate") in seen, seen
        assert not [s for s in seen if s[1] in ("/api/delete", "/api/pull")], seen
    finally:
        subprocess.run(["docker", "rm", "-f", stub], capture_output=True, text=True, timeout=120)


# --- Marc's ruling (2026-11-20): the judge's model is the user's choice ------------------------

# As bp in the terminal's container: the home app's judge directory and file as bp sees them,
# whether bp can write either, and validation-gate's config as bp-claude-seed wrote it.
CHOICE_STATE = r"""
import json, os, stat
d, f, c = "/data/setup/judge", "/data/setup/judge/model.json", "/data/claude/validation-gate/config.json"
def st(p):
    s = os.lstat(p)
    return [s.st_uid, s.st_gid, oct(stat.S_IMODE(s.st_mode)), stat.S_ISDIR(s.st_mode),
            stat.S_ISLNK(s.st_mode)]
out = {"dir": st(d), "dir_w": os.access(d, os.W_OK), "config": json.load(open(c, encoding="utf-8"))}
if os.path.lexists(f):
    out.update(file=st(f), file_w=os.access(f, os.W_OK), choice=json.load(open(f, encoding="utf-8")))
print(json.dumps(out))
"""


def test_a_judge_chosen_on_the_setup_page_reaches_the_next_session_without_a_restart(
        stack_factory):
    """Through bphome's real setup POST against the stub Ollama (compose.ollama-stub.yaml, which
    lists example-model:1b): before setup the terminal's judge is claude-cli with no model; the
    pick is judge/model.json in bphome-data, which the terminal sees read-only at
    /data/setup/judge (the home app's 7108, 0750 and 0640, writable by bp in neither); at the
    next terminal session, with no restart (W34, 2026-11-24: bp-login-shell runs bp-claude-seed
    --judge-only), validation-gate's config names the pick, with auto, owned by the seed."""
    pick = OLLAMA_STUB_MODELS[0]
    stack = stack_factory(extra_files=[OLLAMA_STUB_FILE])
    stack.wait_healthy(setup=False)

    def state() -> dict:
        proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", CHOICE_STATE], user="7400")
        assert proc.returncode == 0, proc.stderr[-2000:]
        return json.loads(proc.stdout.strip().splitlines()[-1])

    before = state()
    assert before["dir"] == [7108, 7108, "0o750", True, False], before
    assert before["dir_w"] is False and "choice" not in before, before
    assert before["config"]["VALIDATION_GATE_JUDGE"] == "claude-cli", before
    assert "OLLAMA_VERIFIER_MODEL" not in before["config"], before

    stack.setup_through_form(judge=pick)
    settings_before = stack.exec(SERVICE, ["stat", "-c", "%i %Y %s", "/data/claude/settings.json"],
                                 user="7400").stdout
    new_session(stack, "judge-pick")
    after = state()
    assert after["choice"] == {"schema": "bp-judge/1", "model": pick,
                               "models": list(OLLAMA_STUB_MODELS)}, after
    assert after["file"] == [7108, 7108, "0o640", False, False], after
    assert after["file_w"] is False and after["dir_w"] is False, after
    config = after["config"]
    assert config["OLLAMA_VERIFIER_MODEL"] == pick and config["VALIDATION_GATE_JUDGE"] == "auto"
    assert config["bp-claude-seed:owns"] == {"VALIDATION_GATE_JUDGE": "auto",
                                             "OLLAMA_VERIFIER_MODEL": pick}, config
    assert config["OLLAMA_URL"] == "http://ollama-relay:8180/api/generate", config
    # The session's run refused nothing (new_session: no bp-login-shell line), and wrote the
    # judge's config alone: settings.json keeps its inode, mtime and size.
    assert "bp-claude-seed: refused" not in stack.logs(SERVICE)
    assert stack.exec(SERVICE, ["stat", "-c", "%i %Y %s", "/data/claude/settings.json"],
                      user="7400").stdout == settings_before
    # A second session finds nothing to change: config.json keeps its inode and mtime.
    stamp = stack.exec(SERVICE, ["stat", "-c", "%i %Y",
                                 "/data/claude/validation-gate/config.json"], user="7400").stdout
    new_session(stack, "judge-again")
    assert stack.exec(SERVICE, ["stat", "-c", "%i %Y",
                                "/data/claude/validation-gate/config.json"],
                      user="7400").stdout == stamp
