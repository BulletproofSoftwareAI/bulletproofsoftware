"""The install gate's test fixtures (Task 4.9, step 2): everything the container tests of
tests/container/test_workspace_install_gate.py need besides the stack, kept here so
tests/unit/test_install_gate_fixtures.py proves it offline before the gate exists.

- make_pki: a throwaway CA and the registry fixture's certificate (pypi.org,
  registry.npmjs.org, files.pythonhosted.org), made by the openssl CLI in a temporary
  directory, never committed; as tests/unit/test_claude_install.py does for Claude Code's
  download host.
- fixture_policy: the gate's policy for the test stack, the three files the interface names
  (lane5-interface.md, section 2): allow, lock and config with PROXY, CA_FILE and LOG. The
  first line of each carries POLICY_MARKER, so a test can tell it from the shipped policy.
- seed_command: the throwaway container that writes a policy, the CA or the fixture's TLS
  files into one of the test stack's volumes as root (uid 0, no capability, no network): a
  named volume keeps the owner and mode its writer gives (measured 2026-11-18 on this
  machine's Docker: a file root wrote and chmodded 0600 reads back 0:0:600 in a fresh
  volume, whose root is 0:0:755), on Docker Desktop and on Linux alike, which a bind mount
  of a host file does not (its owner is the host's).
- parse_verdict: what Claude Code reads from a PreToolUse hook (exit 2 is a block; exit 0
  with nothing is no decision; exit 0 with one JSON object is its permissionDecision).
- parse_gate_log, parse_fixture_log: the gate's JSON lines and the registry fixture's.
- SNAPSHOT: a script run as bp that lists the installed packages and the files bp can
  change, for "installs nothing".
"""

from __future__ import annotations

import base64
import dataclasses
import json
import re
import shutil
import subprocess
from pathlib import Path

import registry_fixture

# --- the names the tests use ------------------------------------------------------------------

# The first line of every deny governance--v0.3.8's gate prints (its _deny; the interface of
# 2026-11-18 had "INSTALL GATE — this install was refused.", which the release changed).
REASON_PREFIX = "INSTALL GATE — this command did not pass on its own."
POLICY_MARKER = "# bp-test: install-gate fixture policy (tests/container/test_workspace_install_gate.py)"
POLICY_DIR = "/opt/bp/etc/install-gate"
PRIORITY_POLICY_DIR = "/usr/local/governance-lib/install-gate"
CA_DIR = "/opt/bp/etc/install-gate-ca"
CA_FILE = f"{CA_DIR}/fixture-ca.pem"
LOG = "/tmp/bp-install-gate.jsonl"
PROXY = "http://egress:8180"
GUARD_NAME = "install-gate"
GUARD_FILE = "/opt/bp/guards/install_gate_guard.py"
COOLDOWN_DAYS = 14
# The test stack's volumes (compose.install-gate-fixtures.yaml) and where each one's files go.
POLICY_VOLUME = "install-gate-policy"
CA_VOLUME = "install-gate-ca"
TLS_VOLUME = "install-gate-tls"
SEED_IMAGE_VAR = "BP_INIT_IMAGE"
CANARY_HOST = "index-canary.install-gate-fixture.test"
CANARY_URL = f"https://{CANARY_HOST}"

PIP_PASS = "pip install --no-deps --only-binary=:all: {spec}"
NPM_PASS = "npm install --before={before} {spec}"

# The interface's grammar (lane5-interface.md, section 2): allow lines may omit the version,
# lock lines may not. Names here are the fixture's, all lower case.
_NAME = r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*"
_VERSION = r"[0-9][0-9A-Za-z.+!-]*"
ALLOW_LINE = re.compile(rf"^(?:pypi:{_NAME}(?:=={_VERSION})?|npm:{_NAME}(?:@{_VERSION})?)$")
LOCK_LINE = re.compile(rf"^(?:pypi:{_NAME}=={_VERSION}|npm:{_NAME}@{_VERSION})$")
CONFIG_KEYS = {"PYPI_URL", "NPM_URL", "PROXY", "CA_FILE", "COOLDOWN_DAYS", "LOG"}

# The fixture's lists. Every package that a "refused" test asks for is on the lock (or the
# allow-list) too, so the only reason left to refuse it is the one the test is about: missing
# (bpfix-missing), a day old (bpfix-fresh), no date (bpfix-undated). bpfix-unlisted exists and
# is old but is on neither list; bpfix-allowed-newly's newest release is a day old, so its
# bare name must be refused while its old version passes.
ALLOW = (
    "pypi:bpfix-allowed", "npm:bpfix-allowed",
    "pypi:bpfix-allowed-newly", "npm:bpfix-allowed-newly",
    "pypi:bpfix-fresh", "npm:bpfix-fresh",
)
LOCK = (
    "pypi:bpfix-locked==1.0.0", "npm:bpfix-locked@1.0.0", "npm:@bpfix/scoped@1.0.0",
    "pypi:bpfix-fresh==1.0.0", "npm:bpfix-fresh@1.0.0",
    "pypi:bpfix-missing==1.0.0", "npm:bpfix-missing@1.0.0",
    "pypi:bpfix-undated==1.0.0", "npm:bpfix-undated@1.0.0",
)
MISSING = "bpfix-missing"


def fixture_policy(*, allow=ALLOW, lock=LOCK, extra_config: tuple[str, ...] = ()
                   ) -> dict[str, bytes]:
    """allow, lock and config for the test stack's policy volume, each starting with
    POLICY_MARKER. config names the egress relay, the fixture CA and the log; the registry
    URLs stay the gate's defaults (https://pypi.org, https://registry.npmjs.org), which the
    test stack's egress maps to the fixture by host entries."""
    head = POLICY_MARKER + "\n"
    config = [f"PROXY={PROXY}", f"CA_FILE={CA_FILE}", f"LOG={LOG}", *extra_config]
    return {
        "allow": (head + "".join(f"{line}\n" for line in allow)).encode(),
        "lock": (head + "".join(f"{line}\n" for line in lock)).encode(),
        "config": (head + "".join(f"{line}\n" for line in config)).encode(),
    }


def policy_problems(files: dict[str, bytes]) -> list[str]:
    """Every way FILES breaks the interface's grammar for allow, lock and config."""
    out = []
    for name, data in files.items():
        for n, raw in enumerate(data.decode("utf-8").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if name == "allow" and not ALLOW_LINE.match(line):
                out.append(f"allow:{n}: {line}")
            elif name == "lock" and not LOCK_LINE.match(line):
                out.append(f"lock:{n}: {line}")
            elif name == "config":
                key, sep, value = line.partition("=")
                if not sep or key not in CONFIG_KEYS or not value:
                    out.append(f"config:{n}: {line}")
                elif key == "COOLDOWN_DAYS" and (not value.isdigit()
                                                 or int(value) < COOLDOWN_DAYS):
                    out.append(f"config:{n}: {line}")
                elif key in ("CA_FILE", "LOG") and not value.startswith("/"):
                    out.append(f"config:{n}: {line}")
            elif name not in ("allow", "lock", "config"):
                out.append(f"{name}: not a policy file")
    for name in ("allow", "lock"):
        if name not in files:
            out.append(f"{name}: missing (the gate requires it)")
    return out


# --- the throwaway PKI --------------------------------------------------------------------------


def _openssl(*args: str, cwd: Path) -> None:
    proc = subprocess.run(["openssl", *args], cwd=cwd, capture_output=True, text=True,
                          timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {args[0]} failed: {proc.stderr.strip()}")


def make_pki(d: Path) -> dict[str, bytes]:
    """In D: ca.pem (the gate's CA_FILE) and registry.pem + registry.key, a leaf for the three
    registry names signed by it. Returns the three files' bytes. The keys are test keys in a
    temporary directory, never committed; the fixture container reads the key as uid 7493,
    so it is written 0644 into the TLS volume."""
    if shutil.which("openssl") is None:
        raise RuntimeError("the openssl CLI is needed to make the fixture certificates")
    _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", "ca.key", "-out", "ca.pem", "-days", "3", "-subj",
             "/CN=bp test install-gate fixture CA", "-addext",
             "basicConstraints=critical,CA:TRUE", "-addext",
             "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash",
             cwd=d)
    sans = ",".join(f"DNS:{n}" for n in registry_fixture.CERT_NAMES)
    (d / "registry.ext").write_text(
        f"subjectAltName={sans}\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
    _openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", "registry.key", "-out", "registry.csr", "-subj",
             f"/CN={registry_fixture.PYPI_HOST}", cwd=d)
    _openssl("x509", "-req", "-in", "registry.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
             "-CAcreateserial", "-out", "registry.pem", "-days", "2", "-extfile",
             "registry.ext", cwd=d)
    return {name: (d / name).read_bytes() for name in ("ca.pem", "registry.pem", "registry.key")}


# --- writing a volume as root -------------------------------------------------------------------

# Run by python3 -I in the seed container: replace every file in the volume's root with the
# JSON document on stdin ({name: [base64, octal mode]}), each created O_EXCL|O_NOFOLLOW, then
# make the root 0755 and print "name uid gid mode" for the root and each file.
SEED_WRITER = r"""
import base64, json, os, stat, sys
root = sys.argv[1]
spec = json.load(sys.stdin)
for name in os.listdir(root):
    path = os.path.join(root, name)
    if stat.S_ISDIR(os.lstat(path).st_mode):
        raise SystemExit("a directory in the volume: " + name)
    os.unlink(path)
for name, (data, mode) in sorted(spec.items()):
    if "/" in name or name in (".", ".."):
        raise SystemExit("bad name: " + name)
    path = os.path.join(root, name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(base64.b64decode(data))
    os.chmod(path, int(mode, 8))
os.chmod(root, 0o755)
for name in [".", *sorted(os.listdir(root))]:
    st = os.lstat(os.path.join(root, name))
    print(name, st.st_uid, st.st_gid, format(stat.S_IMODE(st.st_mode), "o"))
"""


def seed_payload(files: dict[str, bytes], modes: dict[str, int] | None = None) -> str:
    modes = modes or {}
    return json.dumps({name: [base64.b64encode(data).decode(), format(modes.get(name, 0o644), "o")]
                       for name, data in files.items()})


def seed_command(project: str, image: str, volume: str, suffix: str) -> list[str]:
    """argv of the throwaway container that writes VOLUME of PROJECT as root: uid 0 (which
    owns a fresh volume's root, so it needs no capability), every capability dropped, no
    new privileges, no network, a read-only root. Its name carries the project's, so the
    harness's leftover check finds it if it is ever left."""
    if not re.fullmatch(r"bp-test-[0-9a-f]{12}", project):
        raise ValueError(f"not a test project: {project!r}")
    if volume not in (POLICY_VOLUME, CA_VOLUME, TLS_VOLUME):
        raise ValueError(f"not a fixture volume: {volume!r}")
    if not re.fullmatch(r"[0-9a-f]{8}", suffix):
        raise ValueError(f"invalid suffix {suffix!r}")
    return ["docker", "run", "--rm", "-i", "--pull", "never",
            "--name", f"{project}-gate-seed-{suffix}", "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", "0:0",
            "--mount", f"type=volume,source={project}_{volume},target=/v",
            "--entrypoint", "/usr/bin/python3", image, "-I", "-c", SEED_WRITER, "/v"]


def parse_seed_listing(text: str) -> dict[str, tuple[int, int, int]]:
    out = {}
    for line in text.splitlines():
        name, uid, gid, mode = line.split()
        out[name] = (int(uid), int(gid), int(mode, 8))
    return out


# --- what Claude Code reads from the hook ---------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Verdict:
    decision: str | None   # None (no decision), "deny", "allow", "ask", "BLOCK" (exit 2)
    reason: str
    returncode: int
    stdout: str
    stderr: str

    @property
    def refused(self) -> bool:
        return self.decision in ("deny", "BLOCK")


def parse_verdict(returncode: int, stdout: str, stderr: str) -> Verdict:
    """As Claude Code reads a PreToolUse command hook (S0 facts, claim 12): exit 2 blocks with
    stderr as the reason; exit 0 with nothing is no decision; exit 0 with one JSON object is
    its hookSpecificOutput.permissionDecision, and the reason is the first string value of
    hookSpecificOutput other than the decision and the event name. Anything else raises: a
    hook that cannot start or answers garbage is not a verdict (onFailure decides it)."""
    if returncode == 2:
        return Verdict("BLOCK", stderr.strip(), returncode, stdout, stderr)
    if returncode != 0:
        raise AssertionError(f"the hook exited {returncode}: {stdout!r} {stderr!r}")
    if not stdout.strip():
        return Verdict(None, "", returncode, stdout, stderr)
    doc = json.loads(stdout)
    if not isinstance(doc, dict):
        raise AssertionError(f"the hook printed JSON that is not an object: {stdout!r}")
    hso = doc.get("hookSpecificOutput")
    if not isinstance(hso, dict) or "permissionDecision" not in hso:
        raise AssertionError(f"no hookSpecificOutput.permissionDecision: {stdout!r}")
    reasons = [v for k, v in hso.items() if isinstance(v, str)
               and k not in ("permissionDecision", "hookEventName")]
    return Verdict(hso["permissionDecision"], reasons[0] if reasons else "", returncode,
                   stdout, stderr)


def hook_input(command: str, cwd: str = "/work",
               session: str = "install-gate-container-test") -> str:
    """A PreToolUse input for one Bash call, as Claude Code sends it on stdin. The gate binds
    an approval to the session id, the cwd and the command (governance--v0.3.8)."""
    return json.dumps({"session_id": session,
                       "transcript_path": "/tmp/install-gate-test.jsonl", "cwd": cwd,
                       "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": command,
                                      "description": "install-gate container test"}})


# --- logs -----------------------------------------------------------------------------------------

LOG_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
# The approver's four events. Since governance--v0.3.12 each one carries the approval request's
# id (its first 8 characters, as the deny names it) in a field of its own, "request"
# (install_gate_guard.log_event's request=, from ask_approver): the reason is cut at 300
# characters, and the "(request <id>)" at its end was lost with a long reason. No other event
# has the field.
APPROVER_EVENTS = ("approval-requested", "approval-pending", "approved", "approver-denied")
REQUEST_ID = re.compile(r"^[0-9a-f]{8}$")


def parse_gate_log(text: str) -> list[dict]:
    """The gate's log: one JSON object per line, keys sorted (the interface), each with an
    "at" time in UTC and an "event"; an approver event (APPROVER_EVENTS) with its request id in
    "request", and no other event with one (governance--v0.3.12). Raises on any line that is
    not."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        doc = json.loads(line)
        if not isinstance(doc, dict):
            raise AssertionError(f"log line {n} is not an object: {line!r}")
        if list(doc) != sorted(doc):
            raise AssertionError(f"log line {n} keys are not sorted: {line!r}")
        if not LOG_AT.match(str(doc.get("at", ""))) or not isinstance(doc.get("event"), str):
            raise AssertionError(f"log line {n} has no UTC 'at' or no 'event': {line!r}")
        if (doc["event"] in APPROVER_EVENTS) != ("request" in doc):
            raise AssertionError(f"log line {n}: an approver event has a 'request' field, and "
                                 f"no other event has one: {line!r}")
        if "request" in doc and not (isinstance(doc["request"], str)
                                     and REQUEST_ID.match(doc["request"])):
            raise AssertionError(f"log line {n}: 'request' is not 8 hex characters: {line!r}")
        out.append(doc)
    return out


def registry_miss(ecosystem: str, name: str, version: str) -> dict:
    """The registry-miss line the interface gives, without its time."""
    spec = f"{ecosystem}:{name}=={version}" if ecosystem == "pypi" else f"npm:{name}@{version}"
    return {"ecosystem": ecosystem, "event": "registry-miss", "name": name,
            "reason": f"{spec} does not exist in the registry (HTTP 404)", "version": version}


def approval_requested(miss: dict, request: str) -> dict:
    """The line the gate logs for MISS (a registry_miss line) when its refusal goes to a usable
    approver as request REQUEST (governance--v0.3.12, ask_approver): event
    `approval-requested`, the miss's reason followed by " (request <id>)", and the id in its own
    field, "request"."""
    return {**miss, "event": "approval-requested",
            "reason": f"{miss['reason']} (request {request})", "request": request}


def parse_fixture_log(text: str) -> list[dict]:
    """The registry fixture's (and the canary's) event lines, in order; other lines ignored."""
    return [json.loads(line[len(registry_fixture.PREFIX):]) for line in text.splitlines()
            if line.startswith(registry_fixture.PREFIX)]


# --- what an install would change -------------------------------------------------------------

# Run as bp by python3 -I: every file and link under the places an install or bp can change
# (the project, bp's home and Claude Code directory, /tmp), with type, size and SHA-256 or
# target, and the packages Python can import from its site directories; the gate's own log is
# left out. Prints one JSON object. Sockets, FIFOs and unreadable entries are named, not read.
SNAPSHOT = r"""
import hashlib, json, os, site, stat, sys
skip = set(sys.argv[1:])
roots = ["/work", "/home/bp", "/data/claude", "/tmp"]
files = {}
for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames) + [d for d in dirnames
                                         if os.path.islink(os.path.join(dirpath, d))]:
            path = os.path.join(dirpath, name)
            if path in skip:
                continue
            try:
                st = os.lstat(path)
            except OSError as exc:
                files[path] = "lstat-error " + exc.__class__.__name__
                continue
            if stat.S_ISLNK(st.st_mode):
                files[path] = "link " + os.readlink(path)
            elif stat.S_ISREG(st.st_mode):
                try:
                    with open(path, "rb") as f:
                        files[path] = "file %d %s" % (st.st_size, hashlib.sha256(f.read()).hexdigest())
                except OSError as exc:
                    files[path] = "unreadable " + exc.__class__.__name__
            else:
                files[path] = "special %o" % stat.S_IFMT(st.st_mode)
dirs = list(site.getsitepackages()) + [site.getusersitepackages()]
packages = {}
for d in dirs:
    try:
        packages[d] = sorted(os.listdir(d))
    except OSError:
        packages[d] = None
print(json.dumps({"files": files, "packages": packages}, sort_keys=True))
"""
