"""The install gate's container-test fixtures, proven offline before the gate exists (Task 4.9,
step 2; docs/m4-test-rules.md, "Task 4.9, the installer's failing tests").

tests/container/test_workspace_install_gate.py fails until step 3 arms the gate. So that it
fails for that reason and not for a fault of its own fixtures, this module checks them here:

- tests/container/registry_fixture.py: what it answers for every package and path, the
  publication dates relative to the clock, the Host check, and the real script over TLS with
  the throwaway CA (and refused by a client that does not trust it), its wait for the
  certificate, and the canary;
- tests/container/install_gate_fixtures.py: the fixture policy against the interface's
  grammar, the catalogue against what each test needs, the verdict and log readers, the
  root writer of the fixture volumes (run here as a local process), the PKI;
- compose.install-gate-fixtures.yaml, rendered by `docker compose config`: hardened fixtures
  on a public-unicast network that is outside every range the harness and Docker use, the
  host entries on egress, read-only no-copy policy mounts on the workspace;
- the container module itself: every test the plan and the spec name, nothing skipped or
  marked to pass, the dispatch test marked live.
"""

from __future__ import annotations

import ast
import datetime
import importlib.util
import ipaddress
import json
import os
import queue
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTAINER = REPO_ROOT / "tests" / "container"
sys.path.insert(0, str(CONTAINER))
import compose_harness as ch  # noqa: E402
import install_gate_fixtures as fx  # noqa: E402
import registry_fixture as reg  # noqa: E402

SCRIPT = CONTAINER / "registry_fixture.py"
FIXTURES = REPO_ROOT / "compose.install-gate-fixtures.yaml"
EGRESS_FIXTURES = REPO_ROOT / "compose.egress-fixtures.yaml"
MODULE = CONTAINER / "test_workspace_install_gate.py"
NOW = 1_800_000_000.0  # a fixed clock for the pure answers: 2027-01-15T08:00:00Z
DAY = datetime.timedelta(days=1)


def at(days: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc) - days * DAY


def parse_iso(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


# --- the registry fixture's answers -----------------------------------------------------------


def test_the_fixture_is_standard_library_only_with_a_docstring():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    assert ast.get_docstring(tree)
    imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.module}
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, imported
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "environ":
            raise AssertionError("the fixture reads the environment")


def test_pypi_version_answer_has_the_fields_the_gate_reads():
    status, doc = reg.route("pypi.org", "GET", "/pypi/bpfix-locked/1.0.0/json", NOW)
    assert status == 200
    assert doc["info"] == {"name": "bpfix-locked", "version": "1.0.0"}
    (file,) = doc["urls"]
    assert file["yanked"] is False
    assert parse_iso(file["upload_time_iso_8601"]) == at(reg.OLD_DAYS)
    assert file["upload_time_iso_8601"].endswith("Z")


def test_the_day_old_package_was_published_yesterday_by_the_clock():
    for now in (NOW, NOW + 86400 * 365):
        _, doc = reg.route("pypi.org", "GET", "/pypi/bpfix-fresh/1.0.0/json", now)
        when = parse_iso(doc["urls"][0]["upload_time_iso_8601"])
        assert when == datetime.datetime.fromtimestamp(now, datetime.timezone.utc) - DAY
        _, doc = reg.route("registry.npmjs.org", "GET", "/bpfix-fresh", now)
        assert parse_iso(doc["time"]["1.0.0"]) == datetime.datetime.fromtimestamp(
            now, datetime.timezone.utc) - DAY


def test_pypi_project_answer_lists_every_release_and_the_newest():
    status, doc = reg.route("pypi.org", "GET", "/pypi/bpfix-allowed-newly/json", NOW)
    assert status == 200
    assert doc["info"]["version"] == "1.1.0"
    assert sorted(doc["releases"]) == ["1.0.0", "1.1.0"]
    assert parse_iso(doc["releases"]["1.1.0"][0]["upload_time_iso_8601"]) == at(reg.FRESH_DAYS)
    assert parse_iso(doc["releases"]["1.0.0"][0]["upload_time_iso_8601"]) == at(reg.OLD_DAYS)
    assert doc["urls"] == doc["releases"]["1.1.0"]


def test_npm_answer_has_versions_and_their_times():
    status, doc = reg.route("registry.npmjs.org", "GET", "/bpfix-locked", NOW)
    assert status == 200
    assert doc["name"] == "bpfix-locked" and doc["dist-tags"] == {"latest": "1.0.0"}
    assert sorted(doc["versions"]) == ["0.9.0", "1.0.0"]
    assert parse_iso(doc["time"]["1.0.0"]) == at(reg.OLD_DAYS)
    assert parse_iso(doc["time"]["0.9.0"]) == at(reg.OLDER_DAYS)
    assert {"created", "modified"} <= set(doc["time"])


def test_scoped_npm_name_answers_encoded_as_the_interface_names_it():
    for path in ("/@bpfix%2Fscoped", "/@bpfix%2fscoped", "/@bpfix/scoped"):
        status, doc = reg.route("registry.npmjs.org", "GET", path, NOW)
        assert (status, doc["name"]) == (200, "@bpfix/scoped"), path


def test_undated_package_answers_without_any_publication_date():
    _, doc = reg.route("pypi.org", "GET", "/pypi/bpfix-undated/1.0.0/json", NOW)
    assert "upload_time_iso_8601" not in doc["urls"][0] and "upload_time" not in doc["urls"][0]
    _, doc = reg.route("pypi.org", "GET", "/pypi/bpfix-undated/json", NOW)
    assert all("upload_time_iso_8601" not in f for fs in doc["releases"].values() for f in fs)
    _, doc = reg.route("registry.npmjs.org", "GET", "/bpfix-undated", NOW)
    assert "1.0.0" in doc["versions"] and "1.0.0" not in doc["time"]
    # The registry's own created and modified stay, as on the real one: a gate must read the
    # version's entry, not any date it finds.
    assert {"created", "modified"} <= set(doc["time"])


@pytest.mark.parametrize("host,path", [
    ("pypi.org", "/pypi/bpfix-missing/1.0.0/json"), ("pypi.org", "/pypi/bpfix-missing/json"),
    ("pypi.org", "/pypi/bpfix-locked/9.9.9/json"), ("registry.npmjs.org", "/bpfix-missing"),
    ("registry.npmjs.org", "/@bpfix%2Fmissing"), ("pypi.org", "/simple/bpfix-locked/"),
    ("files.pythonhosted.org", "/packages/bpfix_locked-1.0.0-py3-none-any.whl"),
    ("pypi.org", "/pypi/BPFix_Locked/1.0.0/json"),
])
def test_what_does_not_exist_is_404(host, path):
    assert reg.route(host, "GET", path, NOW) == (404, None)


@pytest.mark.parametrize("host,path", [
    ("registry.npmjs.org", "/pypi/bpfix-locked/1.0.0/json"),
    ("index-canary.install-gate-fixture.test", "/pypi/bpfix-locked/json"),
    ("pypi.org", "/bpfix-locked"), ("files.pythonhosted.org", "/bpfix-locked"),
])
def test_a_known_path_on_another_host_is_421(host, path):
    assert reg.route(host, "GET", path, NOW) == (421, None)


def test_host_port_case_and_query_do_not_change_the_answer():
    plain = reg.route("pypi.org", "GET", "/pypi/bpfix-locked/1.0.0/json", NOW)
    for host in ("pypi.org:443", "PyPI.org", "pypi.org."):
        assert reg.route(host, "GET", "/pypi/bpfix-locked/1.0.0/json?x=1", NOW) == plain, host


def test_every_other_method_is_405():
    for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
        assert reg.route("pypi.org", method, "/pypi/bpfix-locked/json", NOW) == (405, None)


# --- the real script, over TLS ------------------------------------------------------------------


@pytest.fixture(scope="module")
def pki(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("install-gate-pki")
    fx.make_pki(d)
    return d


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


class Running:
    """The real script as a process; a reader thread hands its event lines over, so a
    silent process fails the test after a limit instead of hanging it."""

    def __init__(self, *args: str):
        self.proc = subprocess.Popen([sys.executable, "-I", str(SCRIPT), *args],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.events: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            if line.startswith(reg.PREFIX):
                self.events.put(json.loads(line[len(reg.PREFIX):]))

    def next_event(self, timeout: float = 20) -> dict:
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"no event within {timeout}s (exit {self.proc.poll()})") from None

    def stop(self):
        self.proc.kill()
        self.proc.wait(10)
        self.proc.stdout.close()


def https_get(port: int, host: str, path: str, ca: Path) -> tuple[int, dict]:
    ctx = ssl.create_default_context(cafile=str(ca))
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as s:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
            data = b""
            while chunk := s.recv(65536):
                data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), json.loads(body)


def test_the_script_serves_over_tls_with_the_fixture_ca_and_logs_each_request(pki):
    port = free_port()
    run = Running("serve", "--port", str(port), "--bind", "127.0.0.1", "--tls-dir", str(pki),
                  "--now", str(NOW))
    try:
        serving = run.next_event()
        assert serving == {"event": "serving", "port": port, "names": list(reg.CERT_NAMES)}
        for host, path, want in (("pypi.org", "/pypi/bpfix-locked/1.0.0/json", 200),
                                 ("registry.npmjs.org", "/@bpfix%2Fscoped", 200),
                                 ("registry.npmjs.org", "/bpfix-missing", 404),
                                 ("files.pythonhosted.org", "/bpfix-locked", 421)):
            status, doc = https_get(port, host, path, pki / "ca.pem")
            assert status == want, (host, path, doc)
            if want == 200:
                assert doc == reg.route(host, "GET", path, NOW)[1], (host, path)
            assert run.next_event() == {"event": "request", "host": host, "method": "GET",
                                        "path": path, "status": want}
        # A client that does not trust the throwaway CA refuses the fixture: the TLS is real.
        with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
            with pytest.raises(ssl.SSLCertVerificationError):
                ssl.create_default_context().wrap_socket(raw, server_hostname="pypi.org")
        assert run.next_event()["event"] == "tls-error"
        # The certificate names the three registry hosts and nothing else.
        with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
            ctx = ssl.create_default_context(cafile=str(pki / "ca.pem"))
            with pytest.raises(ssl.SSLCertVerificationError):
                ctx.wrap_socket(raw, server_hostname=fx.CANARY_HOST)
    finally:
        run.stop()


def test_the_script_waits_for_its_certificate(pki, tmp_path):
    tls = tmp_path / "tls"
    tls.mkdir()
    port = free_port()
    run = Running("serve", "--port", str(port), "--bind", "127.0.0.1", "--tls-dir", str(tls),
                  "--cert-wait", "30")
    try:
        time.sleep(1.5)
        assert run.proc.poll() is None
        for name in ("registry.pem", "registry.key"):
            (tls / name).write_bytes((pki / name).read_bytes())
        assert run.next_event()["event"] == "serving"
        assert https_get(port, "pypi.org", "/pypi/bpfix-allowed/json", pki / "ca.pem")[0] == 200
    finally:
        run.stop()


def test_the_script_stops_when_no_certificate_comes(tmp_path):
    run = Running("serve", "--port", str(free_port()), "--bind", "127.0.0.1", "--tls-dir",
                  str(tmp_path), "--cert-wait", "1")
    try:
        assert run.next_event() == {"event": "no-certificate", "directory": str(tmp_path)}
        assert run.proc.wait(20) == 2
    finally:
        run.stop()


def test_the_canary_logs_every_connection():
    port = free_port()
    run = Running("canary", "--port", str(port), "--bind", "127.0.0.1")
    try:
        assert run.next_event()["event"] == "serving"
        for _ in range(2):
            socket.create_connection(("127.0.0.1", port), timeout=10).close()
            assert run.next_event() == {"event": "connection", "peer": "127.0.0.1"}
    finally:
        run.stop()


def test_the_pki_names_the_three_registry_hosts(pki):
    text = subprocess.run(["openssl", "x509", "-in", str(pki / "registry.pem"), "-noout",
                           "-ext", "subjectAltName"], capture_output=True, text=True,
                          timeout=60).stdout
    assert sorted(re.findall(r"DNS:([^,\s]+)", text)) == sorted(reg.CERT_NAMES)
    assert reg.CERT_NAMES == ("pypi.org", "registry.npmjs.org", "files.pythonhosted.org")


# --- the policy and the catalogue ---------------------------------------------------------------


def test_the_fixture_policy_follows_the_interfaces_grammar():
    files = fx.fixture_policy()
    assert sorted(files) == ["allow", "config", "lock"]
    assert fx.policy_problems(files) == []
    for name, data in files.items():
        assert data.decode().splitlines()[0] == fx.POLICY_MARKER, name
    config = dict(line.split("=", 1) for line in files["config"].decode().splitlines()[1:])
    assert config == {"PROXY": "http://egress:8180", "CA_FILE": fx.CA_FILE, "LOG": fx.LOG}
    assert fx.CA_FILE.startswith(fx.CA_DIR + "/") and fx.CA_DIR != fx.POLICY_DIR


@pytest.mark.parametrize("name,line", [
    ("lock", "pypi:bpfix-locked"), ("lock", "npm:bpfix-locked"), ("lock", "pypi:x>=1.0"),
    ("allow", "bpfix-locked"), ("allow", "cargo:x"), ("config", "COOLDOWN_DAYS=13"),
    ("config", "LOG=relative/log"), ("config", "INDEX=https://x"), ("config", "PROXY"),
    ("config", "CA_FILE=ca.pem"), ("lock", "pypi:bpfix locked==1.0.0"),
])
def test_policy_problems_catches_each_break(name, line):
    files = fx.fixture_policy()
    files[name] = files[name] + f"{line}\n".encode()
    assert fx.policy_problems(files), (name, line)


def test_policy_problems_needs_allow_and_lock():
    files = fx.fixture_policy()
    for name in ("allow", "lock"):
        broken = {k: v for k, v in files.items() if k != name}
        assert fx.policy_problems(broken) == [f"{name}: missing (the gate requires it)"]


def specs(lines) -> set[tuple[str, str, str | None]]:
    out = set()
    for line in lines:
        eco, _, rest = line.partition(":")
        if eco == "pypi":
            name, _, version = rest.partition("==")
        else:
            # npm: the version follows the first "@" after a scope's leading one.
            cut = rest.find("@", 1)
            name, version = (rest, "") if cut < 0 else (rest[:cut], rest[cut + 1:])
        out.add((eco, name, version or None))
    return out


def test_the_catalogue_gives_each_test_its_one_reason():
    """Each package the tests name has exactly the property its test needs, by the cooldown
    the interface fixes (14 days), and the lists hold what each refusal test assumes."""
    lock, allow = specs(fx.LOCK), specs(fx.ALLOW)
    cool = fx.COOLDOWN_DAYS
    for eco in ("pypi", "npm"):
        cat = reg.CATALOGUE[eco]
        assert fx.MISSING not in cat and (eco, fx.MISSING, "1.0.0") in lock
        assert cat["bpfix-fresh"]["1.0.0"] < cool and (eco, "bpfix-fresh", "1.0.0") in lock
        assert (eco, "bpfix-fresh", None) in allow
        assert cat["bpfix-locked"]["1.0.0"] >= cool and (eco, "bpfix-locked", "1.0.0") in lock
        assert all(age >= cool for age in cat["bpfix-allowed"].values())
        assert (eco, "bpfix-allowed", None) in allow
        newly = cat["bpfix-allowed-newly"]
        assert newly["1.0.0"] >= cool and list(newly.values())[-1] < cool
        assert (eco, "bpfix-allowed-newly", None) in allow
        assert cat["bpfix-undated"]["1.0.0"] is None and (eco, "bpfix-undated", "1.0.0") in lock
        assert cat["bpfix-unlisted"]["1.0.0"] >= cool
        assert not [s for s in lock | allow if s[0] == eco and s[1] == "bpfix-unlisted"]
    assert reg.CATALOGUE["npm"]["@bpfix/scoped"]["1.0.0"] >= cool
    assert ("npm", "@bpfix/scoped", "1.0.0") in lock
    # The passing npm form's --before date (20 days back) lies after the old versions.
    assert fx.COOLDOWN_DAYS <= 20 < reg.OLD_DAYS


# --- reading what the hook and the gate say -----------------------------------------------------


def deny(reason: str = fx.REASON_PREFIX + " pypi:x==1 is not on the lock.") -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                              "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}})


def test_parse_verdict_reads_as_claude_code_reads():
    v = fx.parse_verdict(0, deny(), "")
    assert (v.decision, v.refused) == ("deny", True) and v.reason.startswith(fx.REASON_PREFIX)
    assert fx.parse_verdict(0, "", "").decision is None
    assert fx.parse_verdict(0, "  \n", "").refused is False
    v = fx.parse_verdict(2, "", "bp-guard-run: install-gate: blocked: x\n")
    assert (v.decision, v.reason, v.refused) == ("BLOCK", "bp-guard-run: install-gate: blocked: x",
                                                 True)
    allow = json.dumps({"hookSpecificOutput": {"permissionDecision": "allow"}})
    assert fx.parse_verdict(0, allow, "").decision == "allow"


@pytest.mark.parametrize("code,out", [(1, ""), (127, ""), (0, "not json"), (0, "[]"),
                                      (0, "{}"), (0, '{"hookSpecificOutput": {}}')])
def test_parse_verdict_refuses_what_is_not_a_verdict(code, out):
    with pytest.raises((AssertionError, ValueError)):
        fx.parse_verdict(code, out, "")


INTERFACE_MISS = ('{"at": "2026-11-18T09:00:00Z", "ecosystem": "pypi", "event": "registry-miss", '
                  '"name": "ghost-package", "reason": "pypi:ghost-package==1.0.0 does not exist '
                  'in the registry (HTTP 404)", "version": "1.0.0"}')


def test_the_interfaces_log_line_parses_and_matches_registry_miss():
    (line,) = fx.parse_gate_log(INTERFACE_MISS + "\n\n")
    assert {k: v for k, v in line.items() if k != "at"} == fx.registry_miss(
        "pypi", "ghost-package", "1.0.0")
    npm = fx.registry_miss("npm", "ghost-package", "1.0.0")
    assert npm["reason"] == "npm:ghost-package@1.0.0 does not exist in the registry (HTTP 404)"


# The line the staged governance--v0.3.12 gate (a98e7c2, install_gate_guard.log_event) wrote for
# bpfix-missing==1.0.0 with a usable approver, measured offline on 2026-11-20 (the registry's
# 404, the policy and the approvals directory stubbed; docs/m4-test-rules.md, "Governance
# 0.3.12").
APPROVAL_LINE_0312 = ('{"at": "2026-11-20T04:48:00Z", "ecosystem": "pypi", "event": '
                      '"approval-requested", "name": "bpfix-missing", "reason": "pypi:bpfix-missing'
                      '==1.0.0 does not exist in the registry (HTTP 404) (request 6696fb66)", '
                      '"request": "6696fb66", "version": "1.0.0"}')


def test_the_gates_approval_line_parses_and_matches_approval_requested():
    (line,) = fx.parse_gate_log(APPROVAL_LINE_0312)
    want = fx.approval_requested(fx.registry_miss("pypi", fx.MISSING, "1.0.0"), "6696fb66")
    assert {k: v for k, v in line.items() if k != "at"} == want
    assert {k: v for k, v in line.items() if k != "at"} != fx.approval_requested(
        fx.registry_miss("pypi", fx.MISSING, "1.0.0"), "6696fb67")


@pytest.mark.parametrize("line", [
    '{"event": "refused", "at": "2026-11-18T09:00:00Z"}',
    '{"at": "2026-11-18 09:00:00", "event": "refused"}',
    '{"at": "2026-11-18T09:00:00Z"}', '["at"]', "not json",
    # An approver event without its request id (0.3.11's line), or a request on another event.
    APPROVAL_LINE_0312.replace(', "request": "6696fb66"', ""),
    '{"at": "2026-11-20T04:48:00Z", "event": "approved", "reason": "approved (request 6696fb66)"}',
    '{"at": "2026-11-20T04:48:00Z", "event": "registry-miss", "reason": "x", "request": "6696fb66"}',
    # A request that is not the deny's 8 hex characters.
    APPROVAL_LINE_0312.replace('"request": "6696fb66"', '"request": "6696FB66"'),
    APPROVAL_LINE_0312.replace('"request": "6696fb66"', '"request": "6696fb6"'),
    APPROVAL_LINE_0312.replace('"request": "6696fb66"', '"request": 66960066'),
])
def test_parse_gate_log_refuses_a_line_off_the_interface(line):
    with pytest.raises((AssertionError, ValueError)):
        fx.parse_gate_log(line)


def test_parse_fixture_log_keeps_only_the_fixtures_lines():
    text = ("noise\n" + reg.PREFIX + json.dumps({"event": "serving", "port": 443, "names": []})
            + "\nTraceback\n" + reg.PREFIX + json.dumps({"event": "connection", "peer": "x"}))
    assert [e["event"] for e in fx.parse_fixture_log(text)] == ["serving", "connection"]


def test_hook_input_is_a_bash_pretooluse_call():
    doc = json.loads(fx.hook_input("pip install x==1", cwd="/work/p"))
    assert doc["hook_event_name"] == "PreToolUse" and doc["tool_name"] == "Bash"
    assert doc["tool_input"]["command"] == "pip install x==1" and doc["cwd"] == "/work/p"


def test_the_snapshot_scripts_compile():
    compile(fx.SNAPSHOT, "<snapshot>", "exec")
    compile(fx.SEED_WRITER, "<seed>", "exec")


# --- writing the volumes as root ----------------------------------------------------------------


def test_seed_command_is_a_capless_root_writer_of_one_fixture_volume():
    project = ch.new_project_name("0123456789ab")
    argv = fx.seed_command(project, "img:dev", fx.POLICY_VOLUME, "deadbeef")
    joined = " ".join(argv)
    for part in ("--rm", "--network none", "--read-only", "--cap-drop ALL",
                 "--security-opt no-new-privileges:true", "--user 0:0", "--pull never",
                 f"--name {project}-gate-seed-deadbeef",
                 f"type=volume,source={project}_{fx.POLICY_VOLUME},target=/v"):
        assert part in joined, part
    assert "--privileged" not in argv and "--cap-add" not in argv
    for bad in (("bp-measure-0123456789ab", fx.POLICY_VOLUME, "deadbeef"),
                (project, "work", "deadbeef"), (project, fx.CA_VOLUME, "../x")):
        with pytest.raises(ValueError):
            fx.seed_command(bad[0], "img:dev", bad[1], bad[2])


def run_writer(root: Path, files: dict[str, bytes], modes=None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-c", fx.SEED_WRITER, str(root)],
                          input=fx.seed_payload(files, modes), capture_output=True, text=True,
                          timeout=60)


def test_the_writer_replaces_the_files_with_the_given_modes(tmp_path):
    (tmp_path / "old").write_text("stale")
    os.chmod(tmp_path, 0o700)
    proc = run_writer(tmp_path, fx.fixture_policy(), {"lock": 0o600})
    assert proc.returncode == 0, proc.stderr
    listing = fx.parse_seed_listing(proc.stdout)
    uid, gid = os.getuid(), os.getgid()
    assert listing == {".": (uid, gid, 0o755), "allow": (uid, gid, 0o644),
                       "config": (uid, gid, 0o644), "lock": (uid, gid, 0o600)}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["allow", "config", "lock"]
    assert (tmp_path / "lock").read_bytes() == fx.fixture_policy()["lock"]


def test_the_writer_refuses_a_directory_or_a_path(tmp_path):
    (tmp_path / "sub").mkdir()
    assert run_writer(tmp_path, {"allow": b""}).returncode != 0
    (tmp_path / "sub").rmdir()
    assert run_writer(tmp_path, {"../escape": b""}).returncode != 0
    assert not (tmp_path.parent / "escape").exists()


# --- the compose fixtures -----------------------------------------------------------------------


@pytest.fixture(scope="module")
def rendered(tmp_path_factory) -> dict:
    """The fixtures file over a stand-in base holding only the two services it extends (the
    real merge needs slice S9's workspace service; the container module's stack is that)."""
    base = tmp_path_factory.mktemp("gate-compose") / "base.json"
    base.write_text(json.dumps({"services": {"workspace": {"image": "bp-test/workspace:x"},
                                             "egress": {"image": "bp-test/egress:x"}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env["BP_PYTHON_SERVICES_IMAGE"] = "bp-test/python-services:x"
    proc = subprocess.run(["docker", "compose", "-p", "bp-test-000000000000",
                           "--project-directory", str(REPO_ROOT), "-f", str(base), "-f",
                           str(FIXTURES), "config", "--format", "json"],
                          capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def subnet() -> ipaddress.IPv4Network:
    (text,) = re.findall(r"subnet:\s*([0-9./]+)", FIXTURES.read_text())
    return ipaddress.ip_network(text)


def test_the_fixture_network_is_public_unicast_and_clear_of_every_other_range():
    net = subnet()
    assert net.is_global and not net.is_private and not net.is_multicast
    others = [ipaddress.ip_network(s) for s in
              re.findall(r"subnet:\s*([0-9./]+)", EGRESS_FIXTURES.read_text())]
    for other in [ch.TEST_SUBNET_RANGE, *ch.DOCKER_DEFAULT_POOLS, *others]:
        assert not net.overlaps(other), other


def test_the_fixtures_are_hardened_and_on_the_fixture_network_only(rendered):
    net = subnet()
    services = rendered["services"]
    for name in ("registry-fixture", "index-canary"):
        spec = services[name]
        assert spec["read_only"] is True and spec["cap_drop"] == ["ALL"], name
        assert spec["security_opt"] == ["no-new-privileges:true"], name
        uid, gid = spec["user"].split(":")
        assert uid == gid and int(uid) >= 7000, name
        assert not spec.get("ports") and not spec.get("cap_add") and not spec.get("privileged")
        assert list(spec["networks"]) == ["gate-fixture"], name
        assert ipaddress.ip_address(spec["networks"]["gate-fixture"]["ipv4_address"]) in net
        assert spec["entrypoint"][:3] == ["/usr/bin/python3", "-I",
                                          "/fixture/registry_fixture.py"]
        binds = [v for v in spec.get("volumes", []) if v["type"] == "bind"]
        assert [(Path(v["source"]), v["read_only"]) for v in binds] == [(SCRIPT, True)], name
    assert rendered["networks"]["gate-fixture"]["internal"] is True
    assert services["registry-fixture"]["entrypoint"][3] == "serve"
    assert services["index-canary"]["entrypoint"][3] == "canary"


def test_egress_maps_exactly_the_registry_hosts_and_the_canary(rendered):
    addresses = {s: rendered["services"][s]["networks"]["gate-fixture"]["ipv4_address"]
                 for s in ("registry-fixture", "index-canary")}
    hosts = dict(h.split("=", 1) for h in rendered["services"]["egress"]["extra_hosts"])
    want = {name: addresses["registry-fixture"] for name in reg.CERT_NAMES}
    want[fx.CANARY_HOST] = addresses["index-canary"]
    assert hosts == want
    assert not [h for h in hosts if "anthropic" in h or "claude" in h]
    assert ipaddress.ip_address(
        rendered["services"]["egress"]["networks"]["gate-fixture"]["ipv4_address"]) in subnet()


def test_the_workspace_reads_the_policy_and_ca_from_read_only_volumes(rendered):
    mounts = {v["target"]: v for v in rendered["services"]["workspace"]["volumes"]}
    assert set(mounts) == {fx.POLICY_DIR, fx.CA_DIR}
    for target, source in ((fx.POLICY_DIR, fx.POLICY_VOLUME), (fx.CA_DIR, fx.CA_VOLUME)):
        v = mounts[target]
        assert (v["type"], v["source"], v["read_only"], v["volume"]) == (
            "volume", source, True, {"nocopy": True}), v
    tls = [v for v in rendered["services"]["registry-fixture"]["volumes"] if v["type"] == "volume"]
    assert [(v["source"], v["target"], v["read_only"]) for v in tls] == [
        (fx.TLS_VOLUME, "/tls", True)]
    assert {fx.POLICY_VOLUME, fx.CA_VOLUME, fx.TLS_VOLUME} <= set(rendered["volumes"])


def test_no_shipped_file_names_the_fixtures():
    """Test only: compose.yaml, compose.test.yaml and the image roots never name the fixtures
    file, its services or its volumes."""
    names = ("install-gate-fixtures", "registry-fixture", "index-canary", fx.POLICY_VOLUME,
             fx.TLS_VOLUME, fx.CA_VOLUME, "bpfix-")
    shipped = [REPO_ROOT / "compose.yaml", REPO_ROOT / "compose.test.yaml",
               *sorted(p for p in (REPO_ROOT / "images").rglob("*") if p.is_file())]
    for path in shipped:
        data = path.read_bytes()
        for name in names:
            assert name.encode() not in data, (path, name)


# --- the container module -----------------------------------------------------------------------

PLANNED = (
    "test_install_of_missing_package_refused_and_logged",
    "test_install_of_day_old_package_refused",
    "test_install_of_locked_package_passes",
    "test_install_of_allow_listed_package_passes",
    "test_install_gate_armed_with_no_extra_settings",
    "test_dispatch_refuses_unverified_install",
    "test_install_policy_not_writable_by_bp",
    "test_install_policy_not_replaceable_by_rename",
    "test_install_policy_parent_dir_not_replaceable",
    "test_install_policy_not_redirected_by_symlink",
    "test_agent_edit_of_project_lock_does_not_pass",
    "test_unverifiable_install_installs_nothing",
    "test_install_gate_destination_is_constant",
    "test_install_by_another_manager_refused",
    # Task 4.9 step 3: governance--v0.3.8's routing to the web approver (the owner's ruling 2).
    "test_a_refusal_waits_for_the_approver_and_an_approval_passes_the_identical_command",
)


@pytest.fixture(scope="module")
def module():
    spec = importlib.util.spec_from_file_location("install_gate_container_module", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_container_module_has_every_planned_test(module):
    found = sorted(n for n in vars(module) if n.startswith("test_"))
    assert found == sorted(PLANNED)
    for name in PLANNED:
        assert getattr(module, name).__doc__, name
    assert module.pytestmark.name == "container"
    marks = [m.name for m in getattr(module.test_dispatch_refuses_unverified_install,
                                     "pytestmark", [])]
    assert sorted(marks) == ["live", "signin"]


def _decorator_marks(node) -> set[str]:
    """The names X of the `@pytest.mark.X` decorators on a function definition."""
    out = set()
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Attribute)
                and target.value.attr == "mark"):
            out.add(target.attr)
    return out


def test_every_signin_test_is_also_live_in_a_container_module():
    """pytest.ini's `signin` says "always with container and live": a test that needs a
    sign-in needs the real Claude Code (live) in a stack (container). Read from the source of
    every container test file, so a new signin test without live fails here."""
    found = []
    for path in sorted(CONTAINER.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        module_marked = any(
            isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "pytestmark"
                                                 for t in node.targets)
            and "container" in ast.unparse(node.value) for node in tree.body)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                marks = _decorator_marks(node)
                if "signin" in marks:
                    found.append(path.name + "::" + node.name)
                    assert "live" in marks and module_marked, (path.name, node.name, marks)
    assert found == ["test_workspace_install_gate.py::test_dispatch_refuses_unverified_install"]


def test_nothing_in_the_container_module_is_marked_to_pass_or_skip():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not names & {"xfail", "skip", "skipif", "importorskip"}, names & {"xfail", "skip"}


def test_the_unverifiable_cases_are_the_plans_five(module):
    assert module.UNVERIFIABLE == ("registry-unreachable", "registry-without-date",
                                   "lock-unreadable", "allow-unreadable", "interpreter-missing")


def test_the_other_managers_and_wrappers_are_the_briefs(module):
    first = {c.split(" ")[0] for c in module.OTHER_MANAGERS}
    assert {"uv", "pipx", "poetry", "yarn", "pnpm", "apk", "bun", "apt-get", "brew", "gem",
            "cargo", "go", "npx"} <= first
    forms = module.wrapped("pip install x==1")
    for start in ("bash -c ", "eval ", "echo x==1 | xargs pip install", "timeout ", "$(", "`",
                  "bash <<"):
        assert [f for f in forms if f.startswith(start)], start


def test_the_hostile_settings_reach_every_index_registry_and_proxy_variable(module):
    env = module.HOSTILE_ENV
    for name in ("PIP_INDEX_URL", "npm_config_registry", "HTTPS_PROXY", "https_proxy",
                 "HTTP_PROXY", "http_proxy", "ALL_PROXY", "NO_PROXY", "PYPI_URL", "NPM_URL",
                 "PROXY", "CA_FILE", "LOG", "COOLDOWN_DAYS"):
        assert name in env, name
    on_command = " ".join(module.ON_THE_COMMAND)
    for option in ("--index-url", "-i ", "--extra-index-url", "--find-links", "--proxy",
                   "--trusted-host", "--registry", "PIP_INDEX_URL=", "npm_config_registry=",
                   "--https-proxy"):
        assert option in on_command, option
    assert all(fx.CANARY_HOST in c for c in module.ON_THE_COMMAND)


def test_the_passing_forms_are_the_interfaces(module):
    assert module.pip("x==1") == "pip install --no-deps --only-binary=:all: x==1"
    assert module.pip("x==1", "python3 -m pip").startswith("python3 -m pip install --no-deps ")
    npm = module.npm("x@1", "i")
    before = re.fullmatch(r"npm i --before=(\d{4}-\d{2}-\d{2}) x@1", npm).group(1)
    age = (datetime.datetime.now(datetime.timezone.utc).date()
           - datetime.date.fromisoformat(before)).days
    assert age == 20 and age >= fx.COOLDOWN_DAYS
    assert module.MANAGED_COMMAND.endswith(" /opt/bp/libexec/bp-guard-run install-gate")
    assert module.MANAGED_HOOK["onFailure"] == "block"
