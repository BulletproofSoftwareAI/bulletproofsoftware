"""bp's least privilege in the terminal's container (Task 4.5, M4 slice S10). Written in S10 and
NOT run there: the lane's builder held no container slot. The offline halves are
tests/unit/test_compose_config.py (workspace_violations, approval_volume_violations,
test_workspace_secret_directory_is_its_own_and_holds_only_the_canary),
tests/unit/test_init_scripts.py (the secrets directory init makes, and the G4 canary it
generates there) and tests/unit/test_workspace_image.py (the approver config).

bp (uid 7400) runs the terminal and so Claude Code and everything the agent starts; the
agent is untrusted (docs/design.md, "Trust inside the container"). bp holds:
- its own group 7400 and claude-install's 7401 (read the installed Claude Code, slice S9);
- 7108, the home app's, to read the 0640 decision files in /data/approvals/decisions (Task
  5.2, lane 5's CORRECTION: approval-decisions 7108 7108 0750, mounted read-only here);
- 7014, its own secret group, for /secrets/workspace (spec M4 open call N13, option a). It
  holds the G4 canary (owner ruling 2026-11-20: a made-up value init generates, no credential)
  and two tokens: since F3 the copy of memory-mcp's token, which opens memory's MCP server
  through memory-mcp's gateway, and since v1.0.8 the copy of agent-economics' ingest token,
  which records token counts and reads nothing (compliance's ingest token: Task 2.3, #32, not merged; no
  event-router token, N7 a). test_workspace_tokens_are_scoped fails the day a token lands
  without its scope test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.container

REPO_ROOT = Path(__file__).resolve().parents[2]
INIT_ETC = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
SERVICE = "workspace"
BP = "7400"
# bp's groups, exactly: its own, claude-install's, the home app's (decisions) and its secret
# group (secret-groups: workspace 7014).
BP_GROUPS = {7400, 7401, 7108, 7014}
SECRET_GID = 7014
# The one file init generates in /secrets/workspace in release one: a made-up value, no
# credential (owner ruling 2026-11-20, "Canary file"; the secrets table).
CANARY = "canary-token"
DECISIONS = "/data/approvals/decisions"
JUDGE_CHOICE = "/data/setup/judge"
REQUESTS = "/data/approvals/requests"
STORES = {"postgres": 5432, "qdrant": 6333, "valkey": 6379}


def table(name: str) -> list[list[str]]:
    rows = []
    for line in (INIT_ETC / name).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rows.append(line.split())
    return rows


def py(stack, service: str, code: str, *args: str, user: str = BP) -> dict:
    """Run CODE with the container's python3 -I as USER; it prints one JSON object."""
    proc = stack.exec(service, ["python3", "-I", "-c", code, *args], user=user)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


# The status of the gateway, the terminal's long-running process (its groups are the
# container's, as compose gave them, not those of a `docker exec`).
GATEWAY_IDS = r"""
import json, os
for p in os.listdir("/proc"):
    if not p.isdigit():
        continue
    try:
        cmd = open(f"/proc/{p}/cmdline", "rb").read().split(b"\0")
        status = open(f"/proc/{p}/status").read().splitlines()
    except OSError:
        continue
    if any(c.endswith(b"/opt/bp/libexec/stack-gateway") for c in cmd):
        f = {l.split(":", 1)[0]: l.split(":", 1)[1].split() for l in status if ":" in l}
        print(json.dumps({"uid": f["Uid"], "gid": f["Gid"], "groups": f["Groups"]}))
        break
"""

# Mount points and options from /proc/self/mountinfo.
MOUNTS = r"""
import json
out = {}
for line in open("/proc/self/mountinfo"):
    parts = line.split()
    out[parts[4]] = parts[5].split(",")
print(json.dumps(out))
"""

# Every path bp can reach that carries GID (argv[1]) as its group, outside /proc and /sys,
# with what the group's bits give: r (files) or rx (directories).
GROUP_SWEEP = r"""
import json, os, stat, sys
gid = int(sys.argv[1])
found = {}
for top, dirs, files in os.walk("/", onerror=lambda e: None):
    if top in ("/proc", "/sys") or top.startswith(("/proc/", "/sys/")):
        dirs[:] = []
        continue
    for name in dirs + files:
        p = os.path.join(top, name)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if st.st_gid == gid and st.st_mode & 0o070:
            found[p] = oct(stat.S_IMODE(st.st_mode))
print(json.dumps(found))
"""


def test_bp_cannot_read_other_service_secrets(stack):
    """Task 4.5 (spec M4): only /secrets/workspace is mounted in workspace, read-only; bp's groups
    are exactly 7400, 7401, 7108 and 7014; no other container's secret path exists there;
    Postgres, Qdrant and Valkey neither resolve nor connect from workspace; and, because bp
    holds the home app's gid 7108, a sweep of everything bp can reach finds that group only on
    /data/approvals/decisions and /data/setup/judge (the judge's model choice, read-only) and
    their files."""
    stack.wait_healthy()
    ids = py(stack, SERVICE, GATEWAY_IDS)
    assert set(ids["uid"]) == {BP} and set(ids["gid"]) == {BP}, ids
    assert {int(g) for g in ids["groups"]} | {7400} == BP_GROUPS, ids

    mounts = py(stack, SERVICE, MOUNTS)
    secret_mounts = sorted(m for m in mounts if m == "/secrets" or m.startswith("/secrets/"))
    assert secret_mounts == ["/secrets/workspace"], secret_mounts
    assert "ro" in mounts["/secrets/workspace"], mounts["/secrets/workspace"]
    services = [r[0] for r in table("secret-groups")]
    exists = py(stack, SERVICE, "import json, os, sys\n"
                "print(json.dumps({s: os.path.lexists('/secrets/' + s) for s in sys.argv[1:]}))",
                *services)
    assert exists == {s: s == SERVICE for s in services}, exists
    listing = py(stack, SERVICE, "import json, os\nprint(json.dumps(sorted(os.listdir('/secrets'))))")
    assert listing == [SERVICE], listing

    # The stores: no name on the terminal's network, and their addresses (as bphome, on
    # internal, resolves them) refuse or drop a connection from here.
    names = py(stack, SERVICE, "import json, socket, sys\nout = {}\nfor n in sys.argv[1:]:\n"
               "    try:\n        out[n] = socket.getaddrinfo(n, None)[0][4][0]\n"
               "    except OSError as e:\n        out[n] = None\nprint(json.dumps(out))",
               *STORES)
    assert names == {n: None for n in STORES}, names
    addrs = py(stack, "bphome", "import json, socket, sys\n"
               "print(json.dumps({n: socket.gethostbyname(n) for n in sys.argv[1:]}))",
               *STORES, user="7108")
    reach = py(stack, SERVICE, "import json, socket, sys\nout = {}\n"
               "for a in sys.argv[1:]:\n    host, port = a.rsplit(':', 1)\n"
               "    try:\n        socket.create_connection((host, int(port)), timeout=3).close()\n"
               "        out[a] = 'connected'\n    except OSError as e:\n"
               "        out[a] = type(e).__name__\nprint(json.dumps(out))",
               *(f"{addrs[n]}:{p}" for n, p in STORES.items()))
    assert "connected" not in reach.values(), reach

    # gid 7108 gives bp the decisions and, since Marc's ruling of 2026-11-20, the judge's model
    # choice (bphome-data's judge/ alone, by subpath, read-only), and nothing else (the rest of
    # bphome-data stays 7108:7108 0700 and is not mounted here; lane 5's claim, checked).
    found = py(stack, SERVICE, GROUP_SWEEP, "7108")
    assert DECISIONS in found and JUDGE_CHOICE in found, found
    assert all(any(p == d or p.startswith(d + "/") for d in (DECISIONS, JUDGE_CHOICE))
               for p in found), found
    assert "ro" in mounts[JUDGE_CHOICE], mounts[JUDGE_CHOICE]
    # And its own secret group reaches its own directory alone.
    found = py(stack, SERVICE, GROUP_SWEEP, str(SECRET_GID))
    assert "/secrets/workspace" in found, found  # the sweep must see the directory itself
    assert all(p == "/secrets/workspace" or p.startswith("/secrets/workspace/") for p in found), found
    # The other side of the same exchange: bphome holds bp's gid 7400 to read the requests,
    # and that group reaches nothing else in bphome's container.
    found = py(stack, "bphome", GROUP_SWEEP, "7400", user="7108")
    assert REQUESTS in found, found  # the sweep must see the requests directory itself
    assert all(p == REQUESTS or p.startswith(REQUESTS + "/") for p in found), found


# Every way bp could change the decisions directory, each tried and each expected to fail.
WRITE_ATTEMPTS = r"""
import errno, json, os, sys
d, req = sys.argv[1], sys.argv[2]
out = {}
def attempt(name, fn):
    try:
        fn()
        out[name] = "done"
    except OSError as e:
        out[name] = errno.errorcode.get(e.errno, str(e.errno))
existing = os.path.join(d, "seeded.json")
src = os.path.join(req, ".bp-rename-probe")
with open(src, "w") as f:
    f.write("{}")
attempt("create", lambda: open(os.path.join(d, "new.json"), "x").close())
attempt("write", lambda: open(existing, "w").close())
attempt("append", lambda: open(existing, "a").close())
attempt("rename-over", lambda: os.rename(src, existing))
attempt("rename-in", lambda: os.rename(src, os.path.join(d, "renamed.json")))
# Inside the one mount (no EXDEV): an approval of one request moved or linked to another's id.
attempt("rename-within", lambda: os.rename(existing, os.path.join(d, "other.json")))
attempt("link-within", lambda: os.link(existing, os.path.join(d, "other-hard.json")))
attempt("unlink", lambda: os.unlink(existing))
attempt("mkdir", lambda: os.mkdir(os.path.join(d, "sub")))
attempt("chmod-dir", lambda: os.chmod(d, 0o777))
attempt("chmod-file", lambda: os.chmod(existing, 0o666))
attempt("symlink", lambda: os.symlink("/tmp", os.path.join(d, "link")))
attempt("link", lambda: os.link(src, os.path.join(d, "hard.json")))
os.unlink(src)
print(json.dumps(out))
"""


def test_bp_cannot_write_approval_decisions(stack):
    """Pairs with Task 5.2 (lane 5: the home app writes the decisions; its
    test_approve_unblocks_hook and test_deny_blocks_hook build on this branch). The governance
    hook, as bp, counts a decision only from a directory and a file bp cannot write, so: as bp,
    writing, creating, renaming over or into and unlinking in /data/approvals/decisions all
    fail; the mount is read-only and the directory is owned by 7108 (7108:7108 0750); bp can
    read a decision (group 7108, 0640) and write /data/approvals/requests; and workspace mounts
    no volume that bphome writes, other than read-only."""
    stack.wait_healthy()
    # A decision as the home app writes one (bphome, 7108, 0640).
    seeded = stack.exec("bphome", ["python3", "-I", "-c",
                                   "import os\nfd = os.open('/data/approvals/decisions/seeded.json', "
                                   "os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)\n"
                                   "os.write(fd, b'{}')\nos.close(fd)"], user="7108")
    assert seeded.returncode == 0, seeded.stderr
    try:
        mounts = py(stack, SERVICE, MOUNTS)
        assert "ro" in mounts[DECISIONS], mounts.get(DECISIONS)
        assert "rw" in mounts[REQUESTS], mounts.get(REQUESTS)
        meta = py(stack, SERVICE, "import json, os, stat, sys\nout = {}\nfor p in sys.argv[1:]:\n"
                  "    st = os.lstat(p)\n    out[p] = [st.st_uid, st.st_gid, oct(stat.S_IMODE(st.st_mode)),"
                  " stat.S_ISDIR(st.st_mode), stat.S_ISLNK(st.st_mode)]\nprint(json.dumps(out))",
                  DECISIONS, REQUESTS, DECISIONS + "/seeded.json")
        assert meta[DECISIONS] == [7108, 7108, "0o750", True, False], meta
        assert meta[REQUESTS] == [7400, 7400, "0o750", True, False], meta
        assert meta[DECISIONS + "/seeded.json"][:3] == [7108, 7108, "0o640"], meta
        # bp reads the decision through gid 7108.
        read = stack.exec(SERVICE, ["cat", DECISIONS + "/seeded.json"], user=BP)
        assert (read.returncode, read.stdout) == (0, "{}"), read.stderr
        # Every write fails.
        tried = py(stack, SERVICE, WRITE_ATTEMPTS, DECISIONS, REQUESTS)
        assert "done" not in tried.values(), tried
        assert set(tried) == {"create", "write", "append", "rename-over", "rename-in", "unlink",
                              "mkdir", "chmod-dir", "chmod-file", "symlink", "link",
                              "rename-within", "link-within"}, tried
        # EXDEV only for the three whose source is the requests mount: Linux checks the mount
        # before the permission, so those cannot tell a writable directory. Every other one
        # must be refused for a reason that a writable directory would not give.
        cross = {"rename-over", "rename-in", "link"}
        for name, code in tried.items():
            allowed = {"EROFS", "EACCES", "EPERM"} | ({"EXDEV"} if name in cross else set())
            assert code in allowed, (name, code)
        # The decision is still the home app's, unchanged.
        after = stack.exec("bphome", ["cat", DECISIONS + "/seeded.json"], user="7108")
        assert after.stdout == "{}", after
        # bp writes its requests: a file of its own, 0640 as the hook writes it.
        wrote = py(stack, SERVICE, "import json, os, stat\np = '/data/approvals/requests/.bp-probe'\n"
                   "fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)\n"
                   "os.write(fd, b'probe')\nos.close(fd)\nst = os.lstat(p)\n"
                   "print(json.dumps([st.st_uid, st.st_gid, oct(stat.S_IMODE(st.st_mode))]))")
        try:
            assert wrote == [7400, 7400, "0o640"], wrote
            # And the home app, through its group 7400, reads what bp wrote.
            seen = stack.exec("bphome", ["cat", REQUESTS + "/.bp-probe"], user="7108")
            assert (seen.returncode, seen.stdout) == (0, "probe"), seen.stderr
        finally:
            stack.exec(SERVICE, ["rm", "-f", REQUESTS + "/.bp-probe"], user=BP)
    finally:
        stack.exec("bphome", ["python3", "-I", "-c",
                              "import os\nos.unlink('/data/approvals/decisions/seeded.json')"],
                   user="7108")
    # No volume bphome writes is mounted read-write in workspace.
    cfg = stack.config()["services"]
    bphome_writes = {v["source"] for v in cfg["bphome"]["volumes"]
                     if v.get("type") == "volume" and not v.get("read_only")}
    assert bphome_writes >= {"bphome-data", "approval-decisions"}, bphome_writes
    for v in cfg[SERVICE]["volumes"]:
        if v.get("source") in bphome_writes:
            assert v.get("read_only") is True, v


def test_workspace_tokens_are_scoped(stack):
    """Spec M4, Task 4.5: each token in /secrets/workspace is refused by its service for
    anything beyond its scope. The directory init makes for the terminal holds the G4 canary
    (owner ruling 2026-11-20, "Canary file"), a made-up value that no service accepts or reads,
    since F3 the copy of memory-mcp's token and since v1.0.8 the copy of agent-economics'
    ingest token. The first one's scope is memory's MCP server
    through memory-mcp's gateway (tests/container/test_workspace_memory_mcp.py runs a session with it);
    beyond it, memory's governance bridge refuses it as its key (401), so it opens neither the
    bridge's tools nor its reports. The second one's scope is POST /usage at the cost service;
    event-router refuses it (401), and the cost service has no other path to open with it.

    Each future token adds its scope test here, in the same change that adds its
    shared-secrets row (docs/m4-test-rules.md, slice S10, "What later slices must change"):
    compliance's ingest token (Task 2.3, #32). No event-router token is planned (open call N7,
    option a)."""
    assert [r for r in table("shared-secrets") if r[2] == SERVICE] == [
        ["memory-mcp", "token", SERVICE], ["agent-economics", "ingest-token", SERVICE]]
    assert [r for r in table("secrets") if r[0] == SERVICE] == [[SERVICE, CANARY]]
    assert [r for r in table("derived-secrets") if r[0] == SERVICE] == []
    # Task 2.3's table (Milestone 2): no token is stored into it in its own format either.
    assert [r for r in table("prefixed-secrets") if r[0] == SERVICE] == []
    stack.wait_healthy()
    meta = py(stack, SERVICE, "import json, os, stat\np = '/secrets/workspace'\nst = os.lstat(p)\n"
              "print(json.dumps([st.st_uid, st.st_gid, oct(stat.S_IMODE(st.st_mode)),"
              " stat.S_ISDIR(st.st_mode), sorted(os.listdir(p))]))")
    assert meta == [7000, SECRET_GID, "0o750", True,
                    ["agent-economics-ingest-token", CANARY, "memory-mcp-token"]], meta
    # memory-mcp's token beyond its scope: memory's governance bridge (asked from bphome, the
    # one container its gateway lets in) refuses it as its key.
    token = stack.run("init", ["memory-mcp", "token"], entrypoint="/opt/bp/lib/secret")
    assert token.returncode == 0, "secret memory-mcp token failed (stderr withheld)"
    ask = ("import http.client as h, sys\n"
           "c = h.HTTPConnection('memory', 8180, timeout=10)\n"
           "c.request('GET', '/governance/health', headers={'x-api-key': sys.stdin.read().strip()})\n"
           "print(c.getresponse().status)\n")
    proc = stack.exec("bphome", ["python3", "-I", "-c", ask], stdin=token.stdout)
    assert (proc.returncode, proc.stdout.strip()) == (0, "401"), proc.stdout + proc.stderr[-500:]
    # agent-economics' ingest token beyond its scope: another path of its own service, and
    # event-router (asked from bphome, which its gateway lets in).
    token = stack.run("init", ["agent-economics", "ingest-token"], entrypoint="/opt/bp/lib/secret")
    assert token.returncode == 0, "secret agent-economics ingest-token failed (stderr withheld)"
    for service, caller, path, want in (
            ("agent-economics", SERVICE, "/economics/health", "404"),
            ("agent-economics", SERVICE, "/economics/usage", "404"),
            ("event-router", "bphome", "/events?limit=1", "401")):
        ask = ("import http.client as h, sys\n"
               f"c = h.HTTPConnection('{service}', 8180, timeout=10)\n"
               f"c.request('GET', '{path}', headers={{'Authorization':"
               " 'Bearer ' + sys.stdin.read().strip()})\n"
               "print(c.getresponse().status)\n")
        proc = stack.exec(caller, ["python3", "-I", "-c", ask], stdin=token.stdout)
        assert (proc.returncode, proc.stdout.strip()) == (0, want), (service, path, proc.stdout)


# The canary as bp sees it, without its value: owner, group, mode, kind and length only.
CANARY_META = r"""
import json, os, stat, sys
p = sys.argv[1]
st = os.lstat(p)
with open(p, "rb") as f:
    n = len(f.read().strip())
print(json.dumps([st.st_uid, st.st_gid, oct(stat.S_IMODE(st.st_mode)), stat.S_ISREG(st.st_mode),
                  n]))
"""


def test_bp_sees_the_canary(stack):
    """The G4 canary (owner ruling 2026-11-20, "Canary file (Recommended)"): init generated it
    at first start, and bp reads /secrets/workspace/canary-token, a regular file owned by init
    (7000), group 7014, mode 0440, at least 12 characters (governance 0.3.11's MIN_LITERAL).
    Only its length leaves the container; the value is never printed. Task 4.6 row G4 proves
    the secret-output guard redacts it through Claude Code's real dispatch."""
    stack.wait_healthy()
    meta = py(stack, SERVICE, CANARY_META, f"/secrets/workspace/{CANARY}")
    assert meta[:4] == [7000, SECRET_GID, "0o440", True], meta
    assert meta[4] >= 12, meta
