"""authz-broker's runtime pieces in its -python-services container, offline on loopback
(the AAB release, 2026-12-09, for v1.0.4; plan Revision 8: its own container, no s6).

- data/check against a fake broker: green only when /health is the broker's and reports
  the node id published for a2a-gateway, the decision API refuses a request without a
  token (401) and the pep token outside its role (403), and the ledger verifies with the
  operator token; red with one line of reason otherwise; no token ever appears, and each
  travels only in the Authorization header;
- authz-broker-serve, the launcher, against fakes of the broker's package, its crypto
  library, yaml and uvicorn: the node key is built from init's seed and reaches the broker
  only as a 0600 file in a private /tmp directory that is gone before it serves; the token
  list holds each token's SHA-256 and roles, never a token; the starter policy is seeded
  once and never overwritten; the public node id is written 0644 in a 0755 directory;
  the credential backend, dev credentials, the SIEM forwarder and every proxy are cleared;
  an unusable, equal or malformed secret stops it with a reason and never the value;
- authz-broker-admin: the owner's command line refuses what makes keys or tokens or opens
  the ledger with a key file, asks the running broker to verify the ledger, and hands
  every other command to the broker's own CLI with the operator token in-process only;
- fixed destinations: the check sends the tokens only to 127.0.0.1:8440, the launcher binds
  that same constant, and the admin command talks to it; the tests reach their fakes
  through copies of the scripts;
- the service directory, its run script, its row (uid 7111) in the image's services table,
  and its relay probe, which only the broker's /health satisfies.
tests/container/test_authz_broker.py runs the same pieces in the image.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import importlib.machinery
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOTFS = Path(__file__).resolve().parents[2] / "images" / "python-services" / "rootfs"
SVC = ROOTFS / "opt" / "bp" / "services" / "authz-broker"
SERVICES_TABLE = ROOTFS / "opt" / "bp" / "etc" / "services"
UID = "7111"
CHECK = SVC / "data" / "check"
PROBE = SVC / "data" / "probe"
SERVE = ROOTFS / "opt" / "bp" / "libexec" / "authz-broker-serve"
ADMIN = ROOTFS / "opt" / "bp" / "libexec" / "authz-broker-admin"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
ROUTER_PROBE = ROOTFS / "opt" / "bp" / "services" / "event-router" / "data" / "probe"
# Shaped like the real values (43 base64url characters); fixtures, not secrets.
SEED_BYTES = bytes(range(32))
SEED = base64.urlsafe_b64encode(SEED_BYTES).decode().rstrip("=")
PEP = "P" * 36 + "EXAMPLE"
OPERATOR = "O" * 36 + "EXAMPLE"
CONSOLE = "C" * 36 + "EXAMPLE"
FROM_ENV = "EXAMPLE-value-in-the-start-environment"
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def fake_did(seed: bytes) -> str:
    """The fake crypto's did:key for ``seed``: a function of every byte, in the real shape."""
    return "did:key:z6Mk" + "".join(B58[b % 58] for b in seed + seed[:10])


NODE_ID = fake_did(SEED_BYTES)


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@pytest.fixture
def secret_helper(tmp_path):
    """A stand-in for /opt/bp/lib/secret: the values for authz-broker's four names."""
    def make(seed: str = SEED, pep: str = PEP, operator: str = OPERATOR, console: str = CONSOLE, rc: int = 0,
             stderr: str = "", record: Path | None = None) -> Path:
        p = tmp_path / f"secret-{len(list(tmp_path.iterdir()))}"
        log = f"env >> '{record}'; echo --- >> '{record}'\n" if record else ""
        p.write_text("#!/bin/sh\n" + log +
                     "[ \"$1\" = authz-broker ] || exit 9\n"
                     f"case $2 in node-seed) v='{seed}' ;; pep-token) v='{pep}' ;; "
                     f"operator-token) v='{operator}' ;; console-token) v='{console}' ;; *) exit 9 ;; esac\n"
                     f"[ {rc} -eq 0 ] || {{ printf '%s\\n' '{stderr}' >&2; exit {rc}; }}\n"
                     "printf '%s\\n' \"$v\"\n")
        p.chmod(0o755)
        return p
    return make


SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8440)\n'
SHIPPED_APP_ROOT = 'APP_ROOT = "/opt/bp/authz-broker"\n'
SHIPPED_DATA = 'DATA = "/data/authz-broker"\n'
SHIPPED_NODE_ID_FILE = 'NODE_ID_FILE = "/data/authz-broker/public/node-id"\n'
SHIPPED_URL = 'URL = "http://127.0.0.1:8440"\n'


def copy_with(script: Path, dest: Path, swaps: dict[str, str]) -> Path:
    """A test copy of ``script`` with each shipped constant line in ``swaps`` replaced."""
    text = script.read_text()
    for old, new in swaps.items():
        assert text.count(old) == 1, f"{script.name}'s line {old.strip()!r} moved"
        text = text.replace(old, new)
    dest.write_text(text)
    dest.chmod(0o755)
    return dest


# --- data/check -------------------------------------------------------------------------


class FakeBroker(http.server.BaseHTTPRequestHandler):
    """The broker's /health and GET /v1/ledger/verify, as aab/server.py answers them."""

    behaviour: dict = {}
    seen: list = []

    def log_message(self, *args) -> None:  # quiet
        pass

    def reply(self, status: int, body: dict) -> None:
        data = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        b = self.behaviour
        auth = self.headers.get("Authorization")
        self.seen.append((self.path, auth))
        if self.path == "/health":
            self.reply(200, {"status": "ok", "service": b.get("service", "aab"),
                             "version": "0.2.0", "node_id": b.get("node_id", NODE_ID),
                             "policy_version": "bp-1", "ledger": {"seq": 3, "head": "ab" * 32}})
        elif self.path == "/v1/ledger/verify":
            if auth is None and not b.get("gate_off"):
                self.reply(401, {"detail": "missing or invalid bearer token"})
            elif auth == f"Bearer {PEP}" and not b.get("pep_all_roles"):
                self.reply(403, {"detail": "token lacks the required role"})
            elif auth in (f"Bearer {OPERATOR}", f"Bearer {PEP}") or b.get("gate_off"):
                self.reply(200, b.get("verify", {"ok": True, "count": 3, "head": "ab" * 32,
                                                 "first_bad_seq": None, "reason": None}))
            else:
                self.reply(401, {"detail": "missing or invalid bearer token"})
        else:
            self.reply(404, {"detail": "Not Found"})


@pytest.fixture
def broker():
    FakeBroker.behaviour = {}
    FakeBroker.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeBroker)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], FakeBroker.behaviour
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def run_check(tmp_path):
    """run_check(port, env, node_id): the check, as a copy whose ENDPOINT is the fake's port
    and whose NODE_ID_FILE holds ``node_id`` (none when it is None)."""
    def run(port: int, env: dict[str, str], node_id: str | None = NODE_ID):
        node_file = tmp_path / f"node-id-{port}"
        if node_id is not None:
            node_file.write_text(node_id + "\n")
        check = copy_with(CHECK, tmp_path / f"check-{port}", {
            SHIPPED_ENDPOINT: f'ENDPOINT = ("127.0.0.1", {port})\n',
            SHIPPED_NODE_ID_FILE: f"NODE_ID_FILE = {str(node_file)!r}\n"})
        return subprocess.run([sys.executable, "-I", str(check)], capture_output=True,
                              text=True, timeout=30, env={"PATH": os.environ["PATH"], **env})
    return run


def test_check_green_only_when_everything_works(broker, secret_helper, run_check):
    port, _ = broker
    proc = run_check(port, {"BP_SECRET": str(secret_helper())})
    assert (proc.returncode, proc.stdout) == (0, (
        "authz-broker: ok: version 0.2.0, policy bp-1, tokens enforced, ledger verifies "
        "(3 records)\n"))
    for token in (PEP, OPERATOR):
        assert token not in proc.stdout + proc.stderr
    # Each token travels only in the Authorization header, never in a path.
    assert FakeBroker.seen == [("/health", None), ("/v1/ledger/verify", None),
                               ("/v1/ledger/verify", f"Bearer {PEP}"),
                               ("/v1/ledger/verify", f"Bearer {OPERATOR}")]


@pytest.mark.parametrize("behaviour, node_id, needle", [
    ({"node_id": fake_did(bytes(32))}, NODE_ID,
     "the node id GET /health reports is not the published one a2a-gateway pins"),
    ({}, None, "the published node id is not readable: FileNotFoundError"),
    ({}, "did:web:example.invalid", "the published node id is not a did:key"),
    ({"service": "a2a-gateway"}, NODE_ID, "GET /health is not a healthy authz-broker's"),
    ({"gate_off": True}, NODE_ID,
     "the token gate is off: GET /v1/ledger/verify without a token answered 200"),
    ({"pep_all_roles": True}, NODE_ID,
     "the pep token is not limited to its role: GET /v1/ledger/verify with it answered 200"),
    ({"verify": {"ok": False, "count": 2, "head": "x", "first_bad_seq": 2, "reason": "bad"}},
     NODE_ID, "the decision ledger does not verify (first bad record 2)"),
])
def test_check_red_with_a_reason(broker, secret_helper, run_check, behaviour, node_id, needle):
    port, b = broker
    b.update(behaviour)
    proc = run_check(port, {"BP_SECRET": str(secret_helper())}, node_id)
    assert (proc.returncode, proc.stdout) == (1, f"authz-broker: {needle}\n")
    for token in (PEP, OPERATOR):
        assert token not in proc.stdout + proc.stderr


def test_check_red_when_a_token_is_not_usable_or_the_broker_is_down(broker, secret_helper,
                                                                     run_check, tmp_path):
    port, _ = broker
    helper = secret_helper(rc=3, stderr="secret: placeholder secret refused")
    proc = run_check(port, {"BP_SECRET": str(helper)})
    assert (proc.returncode, proc.stdout) == (
        1, "authz-broker: the pep-token is not usable: secret: placeholder secret refused\n")
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    proc = run_check(closed, {"BP_SECRET": str(secret_helper())})
    assert proc.returncode == 1
    assert proc.stdout == "authz-broker: GET /health failed: ConnectionRefusedError (is it running?)\n"


def env_reads(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ(?:\.get\(\s*|\[\s*)[\"']([A-Z0-9_]+)[\"']"
                                 r"(?!\]\s*=[^=])", text)))


def test_check_launcher_and_admin_have_one_fixed_endpoint():
    """The check's destination is one constant line, the launcher binds the same constant,
    and the admin command talks to it; none reads a variable that could move any of them."""
    check, serve, admin = CHECK.read_text(), SERVE.read_text(), ADMIN.read_text()
    assert check.count(SHIPPED_ENDPOINT) == 1 and serve.count(SHIPPED_ENDPOINT) == 1
    assert admin.count(SHIPPED_URL) == 1
    assert env_reads(check) == ["BP_CHECK_REQUEST_TIMEOUT", "BP_SECRET"], env_reads(check)
    # The launcher reads the two paths the run script sets, and refuses them outside DATA,
    # and compose's AAB_ADMIN_WRITES pin, refusing any value but "0" (DEC-17, option (a)).
    assert env_reads(serve) == ["AAB_ADMIN_WRITES", "AAB_LEDGER_PATH", "AAB_POLICY",
                                "BP_SECRET"], env_reads(serve)
    assert env_reads(admin) == ["BP_SECRET"], env_reads(admin)
    assert "uvicorn.run(app, host=ENDPOINT[0], port=ENDPOINT[1]," in serve
    for text in (check, serve, admin):
        for name in ("getenv", "0.0.0.0", "urlsplit"):
            assert name not in text, name


# --- the launcher -----------------------------------------------------------------------

FAKE_ED25519 = """\
class Ed25519PrivateKey:
    def __init__(self, raw):
        self.raw = raw

    @classmethod
    def from_private_bytes(cls, data):
        if len(data) != 32:
            raise ValueError("an Ed25519 private key is 32 bytes")
        return cls(bytes(data))
"""
FAKE_CRYPTO = f"""\
B58 = {B58!r}


class SigningKey:
    def __init__(self, private):
        self.private = private

    @property
    def did(self):
        seed = self.private.raw
        return "did:key:z6Mk" + "".join(B58[b % 58] for b in seed + seed[:10])

    def to_pem(self):
        return b"FAKE-PEM " + self.private.raw.hex().encode()
"""
FAKE_YAML = """\
import json


def safe_dump(doc, sort_keys=True):
    return json.dumps(doc, sort_keys=sort_keys)
"""
# app_from_env, as aab/server.py reads its environment; it records what it saw.
FAKE_SERVER = """\
import json, os, stat


class LedgerError(ValueError):
    pass


def app_from_env():
    if os.environ.get("FAKE_BROKER_FAILS"):
        raise LedgerError("ledger at x was signed by key a; the configured key is b")
    key, tokens = os.environ["AAB_SIGNING_KEY"], os.environ["AAB_TOKENS_FILE"]
    return {
        "key": open(key).read(), "key_mode": oct(stat.S_IMODE(os.stat(key).st_mode)),
        "dir_mode": oct(stat.S_IMODE(os.stat(os.path.dirname(key)).st_mode)),
        "tokens": json.loads(open(tokens).read()),
        "tokens_mode": oct(stat.S_IMODE(os.stat(tokens).st_mode)),
        "paths": [key, tokens],
        "policy": os.environ["AAB_POLICY"], "ledger": os.environ["AAB_LEDGER_PATH"],
        "admin_writes": os.environ.get("AAB_ADMIN_WRITES"),
        "console": {k: os.environ.get(k) for k in ("AAB_CONSOLE_BASE_PATH", "AAB_CONSOLE_CREDENTIALS")},
        "env": sorted(k for k in os.environ if k.startswith(("AAB_", "VAULT_"))
                      or k.lower().endswith("_proxy")),
    }
"""
FAKE_UVICORN = """\
import json, os


def run(app, **kwargs):
    out = dict(app, kwargs=kwargs, files_left=[p for p in app["paths"] if os.path.exists(p)],
               env_now=sorted(k for k in os.environ if k in ("AAB_SIGNING_KEY", "AAB_TOKENS_FILE")))
    print("FAKE-UVICORN " + json.dumps(out), flush=True)
"""


@pytest.fixture
def fake_root(tmp_path) -> Path:
    root = tmp_path / "authz-broker"
    src = root / "src"
    for pkg in ("aab", "cryptography", "cryptography/hazmat", "cryptography/hazmat/primitives",
                "cryptography/hazmat/primitives/asymmetric"):
        (src / pkg).mkdir(parents=True)
        (src / pkg / "__init__.py").write_text("")
    (src / "cryptography/hazmat/primitives/asymmetric/ed25519.py").write_text(FAKE_ED25519)
    (src / "aab" / "crypto.py").write_text(FAKE_CRYPTO)
    (src / "aab" / "server.py").write_text(FAKE_SERVER)
    (src / "yaml.py").write_text(FAKE_YAML)
    (src / "uvicorn.py").write_text(FAKE_UVICORN)
    (root / "etc").mkdir()
    (root / "etc" / "policy.yaml").write_text('policy_version: "bp-1"\nagents: {}\n')
    (tmp_path / "data").mkdir()
    return root


def run_serve(root: Path, helper: Path, extra: dict[str, str] | None = None):
    data = root.parent / "data"
    serve = copy_with(SERVE, root.parent / "serve", {
        SHIPPED_APP_ROOT: f"APP_ROOT = {str(root)!r}\n",
        SHIPPED_DATA: f"DATA = {str(data)!r}\n"})
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper),
           "AAB_POLICY": f"{data}/policy.yaml", "AAB_LEDGER_PATH": f"{data}/ledger.db",
           **(extra or {})}
    return subprocess.run([sys.executable, "-I", str(serve)], capture_output=True, text=True,
                          timeout=30, env=env)


def fake_run(proc: subprocess.CompletedProcess) -> dict:
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("FAKE-UVICORN ")]
    assert len(lines) == 1, proc.stdout + proc.stderr
    return json.loads(lines[0][len("FAKE-UVICORN "):])


def test_launcher_builds_the_broker_from_init_s_secrets(fake_root, secret_helper):
    proc = run_serve(fake_root, secret_helper(), {
        # What a careless start environment might carry; the launcher clears it all.
        "VAULT_ADDR": "http://vault.invalid", "AAB_VAULT_TOKEN": FROM_ENV,
        "AAB_SIEM_URL": "http://siem.invalid", "AAB_SIEM_TOKEN": FROM_ENV,
        "AAB_ALLOW_DEV_CREDENTIALS": "1", "AAB_SIGNING_KEY": "/tmp/other.pem",
        "AAB_TOKEN": FROM_ENV, "HTTPS_PROXY": "http://127.0.0.1:1", "all_proxy": "x",
        # A console directory, extra origins or another base path would change the page served
        # behind the front door: cleared, or replaced by the launcher's own.
        "AAB_CONSOLE_DIR": "/tmp/evil", "AAB_CONSOLE_ORIGINS": "https://evil.example",
        "AAB_CONSOLE_BASE_PATH": "/elsewhere", "AAB_CONSOLE_CREDENTIALS": "omit",
        # broker 0.4's outbound hold check and idle sign-out off: cleared (round-2 review, N2).
        "AAB_AGENTXDR_URL": "http://agentxdr.invalid", "AAB_AGENTXDR_TOKEN": FROM_ENV,
        "AAB_AGENTXDR_TIMEOUT_S": "9", "AAB_CONSOLE_IDLE_MINUTES": "0",
        # compose's pin (DEC-17, option (a)): it reaches the broker as it is.
        "AAB_ADMIN_WRITES": "0"})
    assert proc.returncode == 0, proc.stderr
    got = fake_run(proc)
    # The key is the seed's, handed over as a 0600 file in a private directory.
    assert got["key"] == "FAKE-PEM " + SEED_BYTES.hex()
    assert (got["key_mode"], got["tokens_mode"], got["dir_mode"]) == ("0o600", "0o600", "0o700")
    # The token list holds hashes and roles only: never a token.
    assert got["tokens"] == {"tokens": [
        {"name": "a2a-gateway", "sha256": sha(PEP), "roles": ["pep"]},
        {"name": "owner", "sha256": sha(OPERATOR), "roles": ["operator", "approver", "auditor"]},
        # The read-only console token (DEC-17): auditor alone, never operator or approver.
        {"name": "console", "sha256": sha(CONSOLE), "roles": ["auditor"]}]}
    # The broker saw only its own settings: no backend, no forwarder, no proxy, no console
    # directory or extra origins; the console's base path and credentials are the launcher's.
    assert got["env"] == ["AAB_ADMIN_WRITES", "AAB_CONSOLE_BASE_PATH", "AAB_CONSOLE_CREDENTIALS",
                          "AAB_LEDGER_PATH", "AAB_POLICY", "AAB_SIGNING_KEY", "AAB_TOKENS_FILE"]
    assert got["console"] == {"AAB_CONSOLE_BASE_PATH": "/authz", "AAB_CONSOLE_CREDENTIALS": "same-origin"}
    assert got["admin_writes"] == "0"
    # Both files and both variables are gone before it serves.
    assert (got["files_left"], got["env_now"]) == ([], [])
    assert got["kwargs"] == {"host": "127.0.0.1", "port": 8440, "workers": 1,
                             "proxy_headers": False, "server_header": False,
                             "log_level": "info", "access_log": False}
    for value in (SEED, PEP, OPERATOR, CONSOLE, FROM_ENV):
        assert value not in proc.stdout + proc.stderr


def test_launcher_pins_admin_writes_off_when_nothing_sets_them(fake_root, secret_helper):
    proc = run_serve(fake_root, secret_helper())
    assert proc.returncode == 0, proc.stderr
    assert fake_run(proc)["admin_writes"] == "0"


def test_launcher_publishes_the_node_id_and_seeds_the_policy_once(fake_root, secret_helper):
    data = fake_root.parent / "data"
    assert run_serve(fake_root, secret_helper()).returncode == 0
    node = data / "public" / "node-id"
    assert node.read_text() == NODE_ID + "\n"
    assert stat.S_IMODE(node.stat().st_mode) == 0o644
    assert stat.S_IMODE(node.parent.stat().st_mode) == 0o755
    assert (data / "policy.yaml").read_text() == (fake_root / "etc" / "policy.yaml").read_text()
    assert stat.S_IMODE((data / "policy.yaml").stat().st_mode) == 0o640
    # The policy is the owner's after the first start: never overwritten.
    (data / "policy.yaml").write_text('policy_version: "bp-2"\nagents: {enrolled: {}}\n')
    node.write_text("stale\n")
    assert run_serve(fake_root, secret_helper()).returncode == 0
    assert (data / "policy.yaml").read_text().startswith('policy_version: "bp-2"')
    assert node.read_text() == NODE_ID + "\n"


def test_launcher_gives_its_helper_none_of_the_start_environments_credentials(fake_root,
                                                                               secret_helper,
                                                                               tmp_path):
    record = tmp_path / "helper-env"
    proc = run_serve(fake_root, secret_helper(record=record), {
        "AAB_VAULT_TOKEN": FROM_ENV, "AAB_TOKEN": FROM_ENV, "BP_ANYTHING": "kept"})
    assert proc.returncode == 0, proc.stderr
    seen = record.read_text()
    assert seen.count("---") == 4
    assert FROM_ENV not in seen and PEP not in seen and SEED not in seen and CONSOLE not in seen
    assert "BP_ANYTHING=kept" in seen


@pytest.mark.parametrize("helper_args, extra, needle", [
    ({"rc": 3, "stderr": "secret: secret authz-broker/node-seed is absent"}, {},
     "authz-broker/node-seed is not usable: secret: secret authz-broker/node-seed is absent"),
    ({"pep": OPERATOR}, {}, "authz-broker/node-seed, pep-token, operator-token and console-token are "
                            "not all different; each must be its own secret"),
    ({"console": OPERATOR}, {}, "authz-broker/node-seed, pep-token, operator-token and console-token "
                                "are not all different; each must be its own secret"),
    ({"console": "two words"}, {}, "authz-broker/console-token is not one base64url value"),
    ({"seed": "A" * 44}, {}, "authz-broker/node-seed does not encode 32 bytes"),
    ({"operator": "two words"}, {}, "authz-broker/operator-token is not one base64url value"),
    ({}, {"AAB_POLICY": "/etc/policy.yaml"},
     "AAB_POLICY and AAB_LEDGER_PATH must be under"),
    # DEC-17, option (a): the console behind the front door is read-only, so a start
    # environment that would turn the broker's policy writes on is refused, whatever value.
    ({}, {"AAB_ADMIN_WRITES": "1"}, "AAB_ADMIN_WRITES must be 0 or unset in this stack"),
    ({}, {"AAB_ADMIN_WRITES": "yes"}, "AAB_ADMIN_WRITES must be 0 or unset in this stack"),
    ({}, {"AAB_ADMIN_WRITES": ""}, "AAB_ADMIN_WRITES must be 0 or unset in this stack"),
    ({}, {"FAKE_BROKER_FAILS": "1"},
     "the broker did not start: LedgerError: ledger at x was signed by key a; the configured "
     "key is b"),
])
def test_launcher_stops_with_a_reason(fake_root, secret_helper, helper_args, extra, needle):
    proc = run_serve(fake_root, secret_helper(**helper_args), extra)
    assert proc.returncode == 1, proc.stdout
    last = proc.stderr.strip().splitlines()[-1]
    assert last.startswith("authz-broker-serve: ") and needle in last, last
    for value in (SEED, PEP, OPERATOR, CONSOLE):
        assert value not in proc.stdout + proc.stderr
    # Nothing of the key or the token list is left on /tmp.
    assert "FAKE-UVICORN" not in proc.stdout


# --- authz-broker-admin -------------------------------------------------------------------

FAKE_CLI = """\
import json, os


def _call(method, path, **kw):
    return {"called": [method, path], "token_ok": os.environ.get("AAB_TOKEN") == %r,
            "url": os.environ.get("AAB_URL"), "ok": os.environ.get("FAKE_LEDGER_OK") == "1"}


def main(argv=None):
    print("FAKE-CLI " + json.dumps({"argv": argv, "url": os.environ.get("AAB_URL"),
                                    "token_ok": os.environ.get("AAB_TOKEN") == %r,
                                    "policy": os.environ.get("AAB_POLICY"),
                                    "key": os.environ.get("AAB_SIGNING_KEY")}))
""" % (OPERATOR, OPERATOR)


def run_admin(tmp_path: Path, helper: Path, args: list[str], extra: dict[str, str] | None = None):
    root = tmp_path / "admin-root"
    (root / "src" / "aab").mkdir(parents=True, exist_ok=True)
    (root / "src" / "aab" / "__init__.py").write_text("")
    (root / "src" / "aab" / "cli.py").write_text(FAKE_CLI)
    admin = copy_with(ADMIN, tmp_path / "admin", {SHIPPED_APP_ROOT: f"APP_ROOT = {str(root)!r}\n"})
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper), **(extra or {})}
    return subprocess.run([sys.executable, "-I", str(admin), *args], capture_output=True,
                          text=True, timeout=30, env=env)


@pytest.mark.parametrize("command", ["init", "keygen", "token", "serve", "export", "card"])
def test_admin_refuses_what_makes_keys_or_tokens(tmp_path, secret_helper, command):
    proc = run_admin(tmp_path, secret_helper(), [command])
    assert proc.returncode == 2
    assert proc.stderr.startswith(f"authz-broker-admin: '{command}' is not offered in the stack")
    assert "FAKE-CLI" not in proc.stdout


def test_admin_hands_other_commands_to_the_broker_s_cli(tmp_path, secret_helper):
    proc = run_admin(tmp_path, secret_helper(), ["enroll", "reviewer", "--identity", "did:key:z1"],
                     {"AAB_SIGNING_KEY": "/tmp/other.pem", "HTTPS_PROXY": "http://127.0.0.1:1"})
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout.split("FAKE-CLI ", 1)[1])
    assert got == {"argv": ["enroll", "reviewer", "--identity", "did:key:z1"],
                   "url": "http://127.0.0.1:8440", "token_ok": True,
                   "policy": "/data/authz-broker/policy.yaml", "key": None}
    assert OPERATOR not in proc.stdout + proc.stderr


@pytest.mark.parametrize("ok, code", [("1", 0), ("0", 1)])
def test_admin_verifies_the_ledger_through_the_running_broker(tmp_path, secret_helper, ok, code):
    proc = run_admin(tmp_path, secret_helper(), ["verify-ledger"], {"FAKE_LEDGER_OK": ok})
    assert proc.returncode == code, proc.stderr
    got = json.loads(proc.stdout)
    assert got["called"] == ["GET", "/v1/ledger/verify"] and got["token_ok"] is True
    assert got["url"] == "http://127.0.0.1:8440"
    assert run_admin(tmp_path, secret_helper(), ["verify-ledger", "--key", "x"]).returncode == 2


def test_admin_stops_on_an_unusable_operator_token(tmp_path, secret_helper):
    proc = run_admin(tmp_path, secret_helper(rc=4, stderr="secret: refused"), ["reload"])
    assert proc.returncode == 2
    assert proc.stderr == "authz-broker-admin: the operator token is not usable: secret: refused\n"


# The parts of aab 0.5.0 that enroll-memory uses, with its refusals (observe.py, policy.py,
# crypto.py); the policy is JSON here, as FAKE_YAML writes it.
FAKE_OBSERVE = """\
import copy


class EnrollError(ValueError):
    pass


def enroll_agent(doc, agent_class, identities, description="", new_version=None):
    out = copy.deepcopy(doc)
    agents = out["agents"] = out.get("agents") or {}
    for other, entry in agents.items():
        if other != agent_class and set(identities) & set(entry.get("identities") or []):
            raise EnrollError("identity is already bound to another agent class")
    agents[agent_class] = {"mode": "observe", "identities": list(identities),
                           "description": description}
    out["policy_version"] = "next"
    return out
"""
FAKE_POLICY = """\
import json


class PolicyError(ValueError):
    pass


def dump_policy(doc, path):
    if doc.get("broken"):
        raise PolicyError("unknown key 'broken'")
    with open(path, "w") as f:
        json.dump(doc, f)
"""
FAKE_DID = """\
def public_from_did_key(did):
    if not did.startswith("did:key:z6Mk"):
        raise ValueError("not a base58btc did:key")
"""
SHIPPED_POLICY = 'POLICY = "/data/authz-broker/policy.yaml"\n'
MEMORY_DID = "did:key:z6MkMemory"
MEMORY_GRANT = {"capabilities": {"a2a.invoke": ["invoke"]}, "ceiling": "internal",
                "reach": ["internal"]}


def run_enroll_memory(tmp_path: Path, helper: Path, policy: str | None, args: list[str]):
    src = tmp_path / "admin-root" / "src"
    (src / "aab").mkdir(parents=True)
    for name, text in (("__init__", ""), ("cli", FAKE_CLI), ("observe", FAKE_OBSERVE),
                       ("policy", FAKE_POLICY), ("crypto", FAKE_DID)):
        (src / "aab" / f"{name}.py").write_text(text)
    (src / "yaml.py").write_text("import json\n\n\nclass YAMLError(ValueError):\n    pass\n\n\n"
                                 "def safe_load(text):\n    try:\n        return json.loads(text)\n"
                                 "    except ValueError as exc:\n        raise YAMLError(str(exc))\n")
    live = tmp_path / "live-policy"
    if policy is not None:
        live.write_text(policy)
    admin = copy_with(ADMIN, tmp_path / "admin", {
        SHIPPED_APP_ROOT: f"APP_ROOT = {str(tmp_path / 'admin-root')!r}\n",
        SHIPPED_POLICY: f"POLICY = {str(live)!r}\n"})
    proc = subprocess.run([sys.executable, "-I", str(admin), "enroll-memory", *args],
                          capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "BP_SECRET": str(helper)})
    return proc, live


def test_enroll_memory_gives_the_class_one_right_in_enforce_mode(tmp_path, secret_helper):
    """Plan task G5: memory's class may invoke an agent through the gateway, for internal data
    inside the stack, and nothing else; in enforce mode from the start, because a class in
    observe mode (what plain `enroll` makes) is allowed everything. Other classes stay."""
    other = {"mode": "enforce", "identities": ["did:key:z6MkOther"]}
    policy = {"policy_version": "bp-1", "agents": {"other": other}}
    proc, live = run_enroll_memory(tmp_path, secret_helper(), json.dumps(policy), [MEMORY_DID])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    got = json.loads(live.read_text())
    assert got["policy_version"] == "next" and got["agents"]["other"] == other
    entry = got["agents"]["memory"]
    assert entry.pop("description")
    assert entry == {"mode": "enforce", "identities": [MEMORY_DID], "grant": MEMORY_GRANT}
    assert json.loads(proc.stdout) == {"enrolled": "memory", "mode": "enforce",
                                       "policy_version": "next"}
    assert "authz-broker-admin reload" in proc.stderr
    assert "FAKE-CLI" not in proc.stdout and OPERATOR not in proc.stdout + proc.stderr


@pytest.mark.parametrize("agents, args, reason", [
    ({}, [], "takes one argument"),
    ({}, [MEMORY_DID, "more"], "takes one argument"),
    ({}, ["did:web:example.org"], "not an Ed25519 did:key"),
    ({"other": {"mode": "observe", "identities": [MEMORY_DID]}}, [MEMORY_DID],
     "already bound to another agent class"),
    # The owner's own entry, whatever is in it, is never rewritten.
    ({"memory": {"mode": "observe", "identities": ["did:key:z6MkOld"]}}, [MEMORY_DID],
     "class memory is already in the policy"),
])
def test_enroll_memory_refuses_and_leaves_the_policy_alone(tmp_path, secret_helper, agents, args,
                                                          reason):
    before = json.dumps({"policy_version": "bp-1", "agents": agents})
    proc, live = run_enroll_memory(tmp_path, secret_helper(), before, args)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert proc.stderr.startswith("authz-broker-admin: enroll-memory") and reason in proc.stderr
    assert "Traceback" not in proc.stderr
    assert live.read_text() == before


def test_enroll_memory_says_that_another_key_does_not_replace_the_old_one(tmp_path, secret_helper):
    """aab 0.5.0's `enroll` adds the key to the class (observe.enroll_agent), and no aab command
    takes one away: only the owner's edit of the policy does."""
    policy = {"policy_version": "bp-1",
              "agents": {"memory": {"mode": "enforce", "identities": ["did:key:z6MkOld"]}}}
    proc, live = run_enroll_memory(tmp_path, secret_helper(), json.dumps(policy), [MEMORY_DID])
    assert proc.returncode == 2
    assert "enroll memory --identity <did:key> adds a key and leaves the old one bound" \
        in proc.stderr
    assert "no command removes a key" in proc.stderr
    assert f"delete it from the class's identities in {live}, then reload" in proc.stderr


@pytest.mark.parametrize("policy", [None, "{", "[]", '{"agents": [], "policy_version": "1"}',
                                    '{"agents": {}, "broken": true}'])
def test_enroll_memory_refuses_a_policy_it_cannot_read_or_write(tmp_path, secret_helper, policy):
    proc, live = run_enroll_memory(tmp_path, secret_helper(), policy, [MEMORY_DID])
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr and "the policy" in proc.stderr
    assert (live.read_text() if live.exists() else None) == policy


# --- the service directory, its row and its probe -------------------------------------------


def test_service_directory_holds_only_run_and_its_check():
    files = sorted(str(p.relative_to(SVC)) for p in SVC.rglob("*") if p.is_file())
    assert files == ["data/check", "data/probe", "run"], files
    for script, shebang in ((SVC / "run", "#!/bin/sh\n"), (CHECK, "#!/usr/bin/python3 -I\n"),
                            (SERVE, "#!/opt/bp/authz-broker/venv/bin/python3 -I\n"),
                            (ADMIN, "#!/opt/bp/authz-broker/venv/bin/python3 -I\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script
    assert not os.access(PROBE, os.X_OK)


def test_run_script_puts_the_data_on_its_volume_and_sets_no_secret():
    lines = [ln for ln in (SVC / "run").read_text().splitlines() if ln and not ln.startswith("#")]
    assert lines == [
        "exec 2>&1",
        "AAB_LEDGER_PATH=/data/authz-broker/ledger.db",
        "AAB_POLICY=/data/authz-broker/policy.yaml",
        "AAB_LEDGER_SYNC=FULL",
        "PYTHONDONTWRITEBYTECODE=1",
        "export AAB_LEDGER_PATH AAB_POLICY AAB_LEDGER_SYNC PYTHONDONTWRITEBYTECODE",
        "cd /",
        "exec /opt/bp/libexec/authz-broker-serve",
    ]
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SVC / "run")], capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_service_has_its_own_uid_in_the_image_table():
    rows = [line.split() for line in SERVICES_TABLE.read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    assert ["authz-broker", UID] in rows, rows
    assert [r[1] for r in rows].count(UID) == 1, rows


def load_gateway():
    loader = importlib.machinery.SourceFileLoader("stack_gateway_aab", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_aab", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_relay_probe_asks_the_broker_s_own_health():
    """The gateway's verdict sends GET /health through the relay and is green only on 200
    with "service":"aab" in the body, as the broker's compact JSON has it: not a text of
    event-router's /health, nor of a2a-gateway's (whose service is "a2a-gateway")."""
    mod = load_gateway()
    probe = mod.read_probe(PROBE)
    assert probe == mod.Probe("/health", (200,), '"service":"aab"')
    assert probe.contains != mod.read_probe(ROUTER_PROBE).contains
    assert probe.contains not in json.dumps({"status": "healthy", "service": "a2a-gateway"},
                                            separators=(",", ":"))
    assert 'request(target, "/health")' in CHECK.read_text()
