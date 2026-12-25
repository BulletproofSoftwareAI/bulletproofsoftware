"""Compliance's bpcd in its own container, offline on loopback (Task 2.3, plan Revision 8).

The compliance container runs the -python-services image with BP_SERVICE=compliance:
stack-gateway, the entrypoint, starts /opt/bp/services/compliance/run as its one child and
relays :8180 to bpcd's 127.0.0.1:8740. run first runs /opt/bp/libexec/compliance-init,
which sets bpcd up from compliance's own secret files (bulletproof-compliance v0.1.0.dev11:
`bpcd init` unattended and resumable, then the default project and its ingest token, then
`init --check`), and only then execs `bpcd serve`. A failing setup ends run with its exit
code; the gateway restarts it with backoff and the light is red with the reason.
data/check is bpcd's function check; data/probe is what the gateway's verdict asks through
the relay.

Owner rulings (2026-11-17) these tests pin: no credential in an argv, another process's
environment, a log or error text; no environment variable chooses a host, port, URL,
interpreter, script or file used with a credential (every such thing in run,
compliance-init and data/check is a constant line, and a test runs a copy with those lines
replaced, the step A pattern); no outbound traffic (timestamping off, no GitHub token).
tests/container/test_compliance.py runs the same pieces in the image.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ROOTFS = REPO / "images" / "python-services" / "rootfs"
SERVICE = ROOTFS / "opt" / "bp" / "services" / "compliance"
RUN = SERVICE / "run"
CHECK = SERVICE / "data" / "check"
PROBE = SERVICE / "data" / "probe"
INIT = ROOTFS / "opt" / "bp" / "libexec" / "compliance-init"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
ROUTER_PROBE = ROOTFS / "opt" / "bp" / "services" / "event-router" / "data" / "probe"
TABLE = ROOTFS / "opt" / "bp" / "etc" / "services"
INIT_LIB = REPO / "images" / "init" / "rootfs" / "opt" / "bp"
REAL_SECRET = INIT_LIB / "lib" / "secret"
PLACEHOLDERS = INIT_LIB / "etc" / "placeholders.txt"

# bpcd runs as its module under the venv's Python in isolated mode (-I), never through its
# console script: no PYTHONPATH, PYTHONHOME or user site can add code to a process that
# holds its credentials.
PY = "/opt/bp/compliance/venv/bin/python3"
BPCD_ARGV = ["-I", "-m", "bpc.server.cli"]
BPCD = f"{PY} {' '.join(BPCD_ARGV)}"
DATA_DIR = "/data/compliance/bpcd"
SUMMARY_TOKEN = "bpcr_" + "s" * 43
# What init writes in /secrets/compliance (tests/unit/test_compose_config.py pins the rows).
SECRET_VALUES = {"admin-password": "A" * 43, "totp-secret": "T" * 43,
                 "ingest-token": "bpci_" + "i" * 43, "summary-token": SUMMARY_TOKEN}
# What bpcd answers at GET /healthz: its configured origin, which compliance-init makes.
BPCD_HEALTHZ = {"ok": True, "origin": "bulletproofsoftware.local/" + "0" * 32}

# The constant lines of the shipped scripts (each exactly once; a test copy replaces them).
INIT_CONSTANTS = {"PY": f"PY={PY}\n", "SECRET": "SECRET=/opt/bp/lib/secret\n",
                  "DATA": "DATA=/data/compliance\n", "SECRETS": "SECRETS=/secrets/compliance\n"}
CHECK_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8740)\n'
CHECK_SECRET = 'SECRET = "/opt/bp/lib/secret"\n'
RUN_INIT = "/opt/bp/libexec/compliance-init || exit\n"
# W12 (2026-11-23): the frame settings of bpcd v0.1.0.dev14, on its command line only.
FRAME_FLAGS = ("--base-path /compliance --frame-ancestors self "
               "--identity-key-file /secrets/compliance/identity-key --identity-user admin@localhost "
               "--step-up-totp-secret-file /secrets/step-up/totp-secret")
RUN_SERVE = f"exec {BPCD} --data-dir {DATA_DIR} serve --host 127.0.0.1 --port 8740 {FRAME_FLAGS}\n"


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


def copy_with(src: Path, dest: Path, replacements: dict[str, str]) -> Path:
    """A copy of ``src`` with each fixed line replaced; every fixed line must be there once."""
    text = src.read_text()
    for line, new in replacements.items():
        assert text.count(line) == 1, f"the fixed line {line.strip()!r} of {src.name} moved"
        text = text.replace(line, new)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text)
    dest.chmod(0o755)
    return dest


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


def shellcheck(path: Path) -> None:
    if shutil.which("shellcheck") is None:
        pytest.fail("shellcheck is not installed")
    proc = subprocess.run(["shellcheck", "-s", "sh", str(path)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def code_of(path: Path) -> str:
    return "\n".join(ln for ln in path.read_text().splitlines() if not ln.lstrip().startswith("#"))


# --- the service directory and its uid ---------------------------------------------------


def test_compliance_ships_as_a_service_of_the_image():
    """Calls 1 and 2: /opt/bp/services/compliance/{run,data/check,data/probe}, its services
    row 7104 (the step A spec's allocation), and no s6 file."""
    rows = dict(line.split() for line in TABLE.read_text().splitlines()
                if line.strip() and not line.startswith("#"))
    assert rows["compliance"] == "7104"
    files = sorted(str(p.relative_to(SERVICE)) for p in SERVICE.rglob("*") if p.is_file())
    assert files == ["data/check", "data/probe", "run"]
    for path, shebang in ((INIT, "#!/bin/sh\n"), (RUN, "#!/bin/sh\n"),
                          (CHECK, "#!/usr/bin/python3 -I\n")):
        assert path.read_text().startswith(shebang), path
        assert os.access(path, os.X_OK), path
    assert not (ROOTFS / "etc" / "s6-overlay").exists()


def test_compliance_scripts_are_posix_sh_and_clean_under_shellcheck():
    shellcheck(INIT)
    shellcheck(RUN)


# --- run ---------------------------------------------------------------------------------


def test_run_sets_up_then_serves_bpcd_on_its_constant_loopback_address():
    """run's last two commands: the setup, then bpcd serve on 127.0.0.1:8740 with its data
    directory given on the command line (never BPCD_DATA_DIR), and no trusted proxy (the
    forwarded headers stay ignored). Nothing in it sets a variable that could move bpcd's
    address, and the only secret paths it names are W12's two files, as bpcd's own options
    (bpcd reads each itself; no value is in its argv or environment)."""
    text = RUN.read_text()
    lines = [ln + "\n" for ln in code_of(RUN).splitlines() if ln.strip()]
    assert lines[-2:] == [RUN_INIT, RUN_SERVE]
    assert "unset BPC_GITHUB_TOKEN BPCD_DATA_DIR\n" in lines
    assert lines.index("unset BPC_GITHUB_TOKEN BPCD_DATA_DIR\n") < lines.index(RUN_INIT)
    code = code_of(RUN)
    assert "--trusted-proxy" not in code and "--public-url" not in code
    assert re.findall(r"/secrets/\S*", code) == ["/secrets/compliance/identity-key",
                                                 "/secrets/step-up/totp-secret"], code
    assert not re.search(r"(?m)^\s*[A-Za-z0-9_]*(URL|HOST|PORT|TSA)[A-Za-z0-9_]*=", code), code
    assert text.count(RUN_INIT) == 1 and text.count(RUN_SERVE) == 1


def fake_run(tmp_path: Path, init_rc: int) -> tuple[Path, Path]:
    """run with its two absolute commands pointed at fakes that record what they see."""
    calls = tmp_path / "calls"
    init = script(tmp_path / "compliance-init",
                  f"echo \"init|${{BPC_GITHUB_TOKEN-unset}}\" >> '{calls}'\nexit {init_rc}\n")
    bpcd = script(tmp_path / "bpcd",
                  f"printf 'bpcd %s|%s|%s\\n' \"$*\" \"${{BPCD_DATA_DIR-unset}}\" "
                  f"\"${{BPC_GITHUB_TOKEN-unset}}\" >> '{calls}'\n")
    run = copy_with(RUN, tmp_path / "run", {
        RUN_INIT: f"{init} || exit\n",
        RUN_SERVE: RUN_SERVE.replace(PY, str(bpcd))})
    return run, calls


def test_run_execs_bpcd_only_after_its_setup_finished(tmp_path):
    """The setup runs first; then bpcd serve, with no GitHub token in its environment even
    when the start environment had one (bpcd would then sync with GitHub: outbound), and no
    BPCD_DATA_DIR that could point it at another directory."""
    run, calls = fake_run(tmp_path, 0)
    proc = subprocess.run(["/bin/sh", str(run)], capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "BPC_GITHUB_TOKEN": "x" * 40,
                               "BPCD_DATA_DIR": "/elsewhere"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert calls.read_text().splitlines() == [
        "init|unset",
        f"bpcd {BPCD.split(' ', 1)[1]} --data-dir {DATA_DIR} serve --host 127.0.0.1 --port 8740 "
        f"{FRAME_FLAGS}|unset|unset"]


@pytest.mark.parametrize("rc", [1, 2, 7])
def test_run_stops_with_the_setup_s_exit_code_and_never_serves_half_set_up(tmp_path, rc):
    """A failed setup (a step refused, a secret file unusable) ends run with that code; the
    gateway then restarts it with backoff and reports the exit, and bpcd never serves a data
    directory whose setup did not finish."""
    run, calls = fake_run(tmp_path, rc)
    proc = subprocess.run(["/bin/sh", str(run)], capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"]})
    assert proc.returncode == rc
    assert calls.read_text().splitlines() == ["init|unset"]


# --- compliance-init -----------------------------------------------------------------------


@pytest.fixture
def init_env(tmp_path):
    """/secrets/compliance as init leaves it (0440), a scratch /data/compliance, a fake venv
    Python that runs ``-I -c`` code for real (the origin step) and otherwise records each
    bpcd argv (fields split by US) and fails on FAIL_ON's subcommand, and a test copy of
    compliance-init whose constants name them. The helper is the real lib/secret
    behind a wrapper that points it at the scratch secrets (compliance-init itself clears the
    helper's variables, so only the wrapper can)."""
    root = tmp_path / "secrets"
    secrets = root / "compliance"
    secrets.mkdir(parents=True)
    secrets.chmod(0o750)
    for name, value in SECRET_VALUES.items():
        (secrets / name).write_text(value)
        (secrets / name).chmod(0o440)
    data = tmp_path / "data"
    data.mkdir()
    log = tmp_path / "calls"
    fake = script(tmp_path / "python3",
                  f"if [ \"$1 $2\" = '-I -c' ]; then exec '{sys.executable}' \"$@\"; fi\n"
                  f"printf '%s\\037' \"$@\" >> '{log}'\n"
                  f"printf '\\n' >> '{log}'\n"
                  "[ \"$6\" = \"${FAIL_ON:-}\" ] && exit 7\n"
                  "exit 0\n")
    helper = script(tmp_path / "secret-wrapper",
                    f"BP_SECRETS_DIR='{root}' BP_PLACEHOLDERS='{PLACEHOLDERS}' "
                    f"BP_PYTHON='{sys.executable}' exec '{REAL_SECRET}' \"$@\"\n")
    init = copy_with(INIT, tmp_path / "compliance-init", {
        INIT_CONSTANTS["PY"]: f"PY={fake}\n", INIT_CONSTANTS["SECRET"]: f"SECRET={helper}\n",
        INIT_CONSTANTS["DATA"]: f"DATA={data}\n", INIT_CONSTANTS["SECRETS"]: f"SECRETS={secrets}\n"})
    return {"init": init, "data": data, "secrets": secrets, "log": log, "tmp": tmp_path}


def run_init(e: dict, **extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/sh", str(e["init"])], env={"PATH": os.environ["PATH"], **extra},
                          capture_output=True, text=True, timeout=60)


def calls(log: Path) -> list[list[str]]:
    """Each bpcd command line after the module prefix, which every one must carry."""
    out = []
    for line in log.read_text().splitlines():
        argv = line.split("\x1f")[:-1]
        assert argv[:3] == BPCD_ARGV, argv
        out.append(argv[3:])
    return out


def test_compliance_init_sets_up_bpcd_from_the_secret_files(init_env):
    e = init_env
    proc = run_init(e)
    assert proc.returncode == 0, proc.stderr
    origin = (e["data"] / "origin").read_text()
    assert re.fullmatch(r"bulletproofsoftware\.local/[0-9a-f]{32}\n", origin)
    assert stat.S_IMODE((e["data"] / "origin").stat().st_mode) == 0o600
    d, s = str(e["data"] / "bpcd"), e["secrets"]
    assert calls(e["log"]) == [
        ["--data-dir", d, "init", "--origin", origin.strip(), "--org", "Local install",
         "--public-url", "http://localhost:8080", "--admin-email", "admin@localhost",
         "--admin-password-file", f"{s}/admin-password",
         "--totp-secret-file", f"{s}/totp-secret", "--totp-secret-encoding", "base64url",
         "--no-timestamping", "--summary-token-file", f"{s}/summary-token"],
        ["--data-dir", d, "project", "add", "default", "--name", "Default project", "--exist-ok"],
        ["--data-dir", d, "token", "register", "default", "--label", "stack",
         "--token-file", f"{s}/ingest-token"],
        ["--data-dir", d, "init", "--check"],
    ]
    assert proc.stderr.splitlines()[-1] == (f"compliance-init: ok: {origin.strip()} set up, project "
                                            "default and its ingest token registered")
    # Only paths reach bpcd's argv, and no secret reaches the output.
    for value in SECRET_VALUES.values():
        assert value not in e["log"].read_text() and value not in proc.stdout + proc.stderr
    # A second start keeps the origin (the ledger's identity) and runs the same steps.
    e["log"].unlink()
    assert run_init(e).returncode == 0
    assert (e["data"] / "origin").read_text() == origin
    assert [c[2:4] for c in calls(e["log"])] == [["init", "--origin"], ["project", "add"],
                                                 ["token", "register"], ["init", "--check"]]
    assert not [p for p in e["data"].iterdir() if ".tmp." in p.name]


def test_two_installs_get_two_origins(init_env, tmp_path):
    e = init_env
    assert run_init(e).returncode == 0
    first = (e["data"] / "origin").read_text()
    shutil.rmtree(e["data"])
    e["data"].mkdir()
    assert run_init(e).returncode == 0
    assert (e["data"] / "origin").read_text() != first


@pytest.mark.parametrize("step, done", [("init", 0), ("project", 1), ("token", 2)])
def test_a_failing_step_stops_compliance_init_with_its_exit_code(init_env, step, done):
    e = init_env
    proc = run_init(e, FAIL_ON=step)
    assert proc.returncode == 7
    assert f"compliance-init: bpcd {step} failed with exit code 7" in proc.stderr
    assert len(calls(e["log"])) == done + 1, "a step ran after the one that failed"


@pytest.mark.parametrize("content", ["other.host/" + "a" * 32 + "\n",
                                     "bulletproofsoftware.local/" + "A" * 32 + "\n",
                                     "bulletproofsoftware.local/abc\n",
                                     "bulletproofsoftware.local/" + "a" * 33 + "\n"],
                         ids=["other-host", "upper-hex", "short", "long"])
def test_compliance_init_refuses_a_malformed_origin_file(init_env, content):
    e = init_env
    (e["data"] / "origin").write_text(content)
    (e["data"] / "origin").chmod(0o600)  # as compliance-init writes it (finding 5's rule)
    proc = run_init(e)
    assert proc.returncode == 2 and "does not hold bulletproofsoftware.local/<32 hex digits>" \
        in proc.stderr
    assert not e["log"].exists()


def test_an_empty_origin_file_is_made_again_before_the_first_setup(init_env):
    """An empty file is what a kill during the first write could leave on a file system
    that lost the data: before bpcd was ever set up, a new origin is made."""
    e = init_env
    (e["data"] / "origin").write_text("")
    (e["data"] / "origin").chmod(0o600)  # as compliance-init writes it (finding 5's rule)
    (e["data"] / "origin.tmp.123").write_text("half")
    proc = run_init(e)
    assert proc.returncode == 0, proc.stderr
    assert re.fullmatch(r"bulletproofsoftware\.local/[0-9a-f]{32}\n",
                        (e["data"] / "origin").read_text())
    assert not (e["data"] / "origin.tmp.123").exists()


def test_a_lost_origin_after_the_setup_is_refused_not_replaced(init_env):
    """Once bpcd is set up, its origin is its ledger's identity: a missing origin file is
    never made again (bpcd init would refuse the new one anyway); the reason says where the
    origin still is."""
    e = init_env
    assert run_init(e).returncode == 0
    (e["data"] / "bpcd").mkdir()
    (e["data"] / "bpcd" / "bpcd.json").write_text("{}")
    (e["data"] / "origin").unlink()
    e["log"].unlink()
    proc = run_init(e)
    assert proc.returncode == 2
    assert (f"compliance-init: {e['data'] / 'origin'} is missing, but {e['data'] / 'bpcd'} is "
            "set up") in proc.stderr
    assert not (e["data"] / "origin").exists() and not e["log"].exists()


# --- the origin record (whole-branch review, finding 5) ------------------------------------
#
# The origin is the ledger's identity, so an existing origin file is trusted only as a
# regular file of compliance's own uid with no group or other write bit and no bit for
# others, of at most ORIGIN_MAX bytes, opened without following a link and without blocking
# (a FIFO), and read from that one descriptor. Anything else stops compliance-init before
# bpcd runs: exit 2, one line that never repeats what the file holds, the file left as it is.

ORIGIN_MAX = 64


RESTORE = "restore it from a backup of the volume"


def origin_refused(e: dict, damage: str) -> str:
    """The one line for each rule (whole-branch review 2, finding 5): which rule failed and what to do,
    never what the file holds."""
    path = e["data"] / "origin"
    mode = {"group-write": "0620", "others-read": "0604", "others-write": "0602"}.get(damage)
    why = {
        "link": f"is a symbolic link, not the file itself: {RESTORE}",
        "fifo": f"is not a regular file (a directory, FIFO or device): {RESTORE}",
        "directory": f"is not a regular file (a directory, FIFO or device): {RESTORE}",
        "oversize": f"is larger than {ORIGIN_MAX} bytes: {RESTORE}",
    }.get(damage) or (f"has mode {mode}, which lets its group write or others in: "
                      f"chmod 600 {path}")
    return f"compliance-init: {path} {why}"


def shape(path: Path) -> tuple:
    st = path.lstat()
    return (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode),
            path.read_bytes() if stat.S_ISREG(st.st_mode) else None)


@pytest.mark.parametrize("set_up_first", [False, True], ids=["first-start", "set-up"])
@pytest.mark.parametrize("damage", ["link", "fifo", "directory", "group-write", "others-read",
                                    "others-write", "oversize"])
def test_an_origin_file_that_is_not_compliance_s_own_regular_file_is_refused(init_env, damage,
                                                                             set_up_first):
    e = init_env
    good = "bulletproofsoftware.local/" + "5" * 32 + "\n"
    if set_up_first:
        assert run_init(e).returncode == 0
        set_up(e)
        e["log"].unlink()
    path = e["data"] / "origin"
    if path.exists():
        path.unlink()
    if damage == "link":
        real = e["tmp"] / "elsewhere-origin"
        real.write_text(good)
        real.chmod(0o600)
        path.symlink_to(real)
    elif damage == "fifo":
        os.mkfifo(path, 0o600)
    elif damage == "directory":
        path.mkdir(mode=0o700)
    else:
        path.write_text(good if damage != "oversize" else good + "#" * ORIGIN_MAX)
        path.chmod({"group-write": 0o620, "others-read": 0o604, "others-write": 0o602,
                    "oversize": 0o600}[damage])
    before = shape(path)
    proc = run_init(e)
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    assert proc.stderr.splitlines() == [origin_refused(e, damage)]
    assert "5" * 32 not in proc.stdout + proc.stderr
    assert not e["log"].exists(), "bpcd ran on an origin it should not trust"
    assert shape(path) == before, "the origin file was changed"


def test_an_origin_file_of_another_uid_names_both_uids_and_the_chown(init_env):
    """whole-branch review 2, finding 5: a file of another uid (a restore as root) is its own case, and
    the line names the file's uid, this service's uid and the chown that fixes it. A test
    cannot chown, so the venv Python's -I -c code runs with getuid() moved by one."""
    e = init_env
    assert run_init(e).returncode == 0
    e["log"].unlink()
    path = e["data"] / "origin"
    uid = os.getuid() + 1
    shim = (f"import os, sys; os.getuid = lambda: {uid}; code = sys.argv.pop(1); "
            "exec(compile(code, \"c\", \"exec\"))")
    fake = script(e["tmp"] / "python3-other-uid",
                  f"if [ \"$1 $2\" = '-I -c' ]; then shift 2; exec '{sys.executable}' -I -c "
                  f"'{shim}' \"$@\"; fi\nexit 0\n")
    init = e["tmp"] / "compliance-init-other-uid"
    init.write_text(e["init"].read_text().replace(f"PY={e['tmp'] / 'python3'}\n",
                                                  f"PY={fake}\n"))
    proc = subprocess.run(["/bin/sh", str(init)], env={"PATH": os.environ["PATH"]},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2, proc.stderr
    assert proc.stderr.splitlines() == [
        f"compliance-init: {path} is owned by uid {os.getuid()}, not this service's uid {uid}: "
        f"chown {uid} {path}"]
    assert not e["log"].exists()


def test_an_empty_origin_after_the_setup_is_called_empty_not_missing(init_env):
    """whole-branch review 2, finding 5: an empty origin once bpcd is set up is reported as empty."""
    e = init_env
    assert run_init(e).returncode == 0
    set_up(e)
    e["log"].unlink()
    (e["data"] / "origin").write_text("")
    (e["data"] / "origin").chmod(0o600)
    proc = run_init(e)
    assert proc.returncode == 2
    assert proc.stderr.splitlines() == [
        f"compliance-init: {e['data'] / 'origin'} is empty, but {e['data'] / 'bpcd'} is set "
        "up: restore the file from a backup of the volume (bpcd.json there holds the origin); "
        "a new origin would be another ledger's"]
    assert not e["log"].exists()


def test_an_origin_file_its_group_may_read_is_kept(init_env):
    """The rule is the review's: no group or other write bit and no bit for others; a group
    read bit (no secret is in the origin) is accepted."""
    e = init_env
    assert run_init(e).returncode == 0
    path = e["data"] / "origin"
    origin = path.read_text()
    path.chmod(0o640)
    e["log"].unlink()
    proc = run_init(e)
    assert proc.returncode == 0, proc.stderr
    assert path.read_text() == origin


# --- the registered ingest token (whole-branch review 2, finding 1) ------------------------------------
#
# bulletproof-compliance v0.1.0.dev11 has no command that revokes an ingest token (`bpcd
# token` is mint, register and generate: cli.py:145-158; Store.revoke_ingest_token,
# store.py:296, takes the token itself and nothing calls it), so registering a rotated token
# would leave the old one valid forever. compliance-init records the SHA-256 of the token it
# registers (bpcd's own token_hash, auth.py:113) on compliance-data, owner only, before the
# first bpcd init, and once bpcd is set up refuses a token file that differs from it.

RECORD = "ingest-token.sha256"
OTHER_TOKEN = "bpci_" + "j" * 43
ROTATED = ("compliance-init: compliance/ingest-token is not the ingest token bpcd registered "
           "at the first start: rotating the compliance ingest seed is not supported in "
           "release one (bpcd cannot revoke the old token, which would stay valid); put the "
           "previous compliance/ingest-seed and compliance/ingest-token back from a backup of "
           "the secrets volume")


def record_missing(e: dict) -> str:
    return (f"compliance-init: {e['data'] / RECORD} is missing, but {e['data'] / 'bpcd'} is set "
            "up: restore the file from a backup of the volume (without it the ingest token "
            "cannot be checked against the one bpcd registered)")


def record_malformed(e: dict) -> str:
    return (f"compliance-init: {e['data'] / RECORD} is not an owner-only file holding one "
            "SHA-256 (64 lower-case hex digits): restore it from a backup of the volume")


def set_up(e: dict) -> None:
    """What a finished bpcd init leaves for the record step to see: bpcd.json."""
    (e["data"] / "bpcd").mkdir(exist_ok=True)
    (e["data"] / "bpcd" / "bpcd.json").write_text("{}")


def replace_token(e: dict, value: str) -> None:
    path = e["secrets"] / "ingest-token"
    path.chmod(0o640)
    path.write_text(value)
    path.chmod(0o440)


def no_credential_in(e: dict, proc: subprocess.CompletedProcess) -> None:
    seen = proc.stdout + proc.stderr + (e["log"].read_text() if e["log"].exists() else "")
    seen += "".join(p.read_text(errors="replace") for p in e["data"].iterdir() if p.is_file())
    for value in (*SECRET_VALUES.values(), OTHER_TOKEN):
        assert value not in seen


def test_the_first_start_records_the_registered_token_s_hash_owner_only(init_env):
    e = init_env
    proc = run_init(e)
    assert proc.returncode == 0, proc.stderr
    path = e["data"] / RECORD
    digest = hashlib.sha256(SECRET_VALUES["ingest-token"].encode()).hexdigest()
    assert path.read_text() == digest + "\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and path.stat().st_uid == os.getuid()
    assert not [p for p in e["data"].iterdir() if ".tmp." in p.name]
    no_credential_in(e, proc)


def test_the_record_is_made_before_bpcd_init_so_a_kill_after_init_leaves_it(init_env):
    """A first start stopped at any point after the record (here: bpcd init fails) has it
    already, so the next start finds a set-up directory with its record."""
    e = init_env
    assert run_init(e, FAIL_ON="init").returncode == 7
    assert (e["data"] / RECORD).is_file()


def test_the_same_token_starts_again_and_changes_nothing(init_env):
    e = init_env
    assert run_init(e).returncode == 0
    set_up(e)
    before = (e["data"] / RECORD).stat()
    e["log"].unlink()
    proc = run_init(e)
    assert proc.returncode == 0, proc.stderr
    assert [c[2:4] for c in calls(e["log"])] == [["init", "--origin"], ["project", "add"],
                                                 ["token", "register"], ["init", "--check"]]
    after = (e["data"] / RECORD).stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    no_credential_in(e, proc)


def test_a_changed_token_on_a_set_up_directory_is_refused_before_bpcd_runs(init_env):
    """The reviewer's case: the seed was rotated, init wrote a new bpci_ file. compliance-init
    exits 6 with one line naming no credential; bpcd never runs, so nothing registers the
    new token, and the record keeps the old hash."""
    e = init_env
    assert run_init(e).returncode == 0
    set_up(e)
    recorded = (e["data"] / RECORD).read_text()
    replace_token(e, OTHER_TOKEN)
    e["log"].unlink()
    proc = run_init(e)
    assert proc.returncode == 6, proc.stderr
    assert proc.stderr.splitlines() == [ROTATED]
    assert not e["log"].exists(), "bpcd ran with a token other than the registered one"
    assert (e["data"] / RECORD).read_text() == recorded
    no_credential_in(e, proc)
    # Putting the previous token back is enough.
    replace_token(e, SECRET_VALUES["ingest-token"])
    assert run_init(e).returncode == 0


def test_a_missing_record_on_a_set_up_directory_is_refused_not_recorded_again(init_env):
    e = init_env
    assert run_init(e).returncode == 0
    set_up(e)
    (e["data"] / RECORD).unlink()
    e["log"].unlink()
    proc = run_init(e)
    assert proc.returncode == 2, proc.stderr
    assert proc.stderr.splitlines() == [record_missing(e)]
    assert not (e["data"] / RECORD).exists() and not e["log"].exists()
    no_credential_in(e, proc)


@pytest.mark.parametrize("damage", ["empty", "short", "upper", "two-lines", "no-newline",
                                    "others-read", "group-read", "link", "directory"])
def test_a_malformed_record_on_a_set_up_directory_is_refused_not_recorded_again(init_env, damage):
    e = init_env
    assert run_init(e).returncode == 0
    set_up(e)
    path = e["data"] / RECORD
    digest = path.read_text().strip()
    content = {"empty": "", "short": digest[:63] + "\n", "upper": digest.upper() + "\n",
               "two-lines": digest + "\n" + digest + "\n", "no-newline": digest}.get(damage)
    if content is not None:
        path.write_text(content)
    elif damage in ("others-read", "group-read"):
        path.chmod(0o604 if damage == "others-read" else 0o640)
    elif damage == "link":
        real = e["tmp"] / "elsewhere"
        real.write_text(digest + "\n")
        real.chmod(0o600)
        path.unlink()
        path.symlink_to(real)
    else:
        path.unlink()
        path.mkdir()
    snapshot = (path.is_symlink(), path.is_dir(), None if path.is_dir() else path.read_bytes(),
                stat.S_IMODE(path.lstat().st_mode))
    e["log"].unlink()
    proc = run_init(e)
    assert proc.returncode == 2, proc.stderr
    assert proc.stderr.splitlines() == [record_malformed(e)]
    assert not e["log"].exists()
    assert (path.is_symlink(), path.is_dir(), None if path.is_dir() else path.read_bytes(),
            stat.S_IMODE(path.lstat().st_mode)) == snapshot, "the record was written again"
    no_credential_in(e, proc)


@pytest.mark.parametrize("damage", ["fifo", "oversize"])
def test_a_record_that_is_a_fifo_or_oversize_is_refused_without_blocking(init_env, damage):
    """Finding 5's rule on the token record too: opened non-blocking (a FIFO is refused, not
    waited on) and read to a bound (a record longer than one digest line is malformed)."""
    e = init_env
    assert run_init(e).returncode == 0
    set_up(e)
    path = e["data"] / RECORD
    digest = path.read_text().strip()
    path.unlink()
    if damage == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path.write_text(digest + "\n" + "0" * 4096)
        path.chmod(0o600)
    e["log"].unlink()
    proc = run_init(e)
    assert proc.returncode == 2, proc.stderr
    assert proc.stderr.splitlines() == [record_malformed(e)]
    assert not e["log"].exists()
    no_credential_in(e, proc)


@pytest.mark.parametrize("before", ["changed-token", "missing", "malformed"])
def test_before_bpcd_is_set_up_the_record_follows_the_token_file(init_env, before):
    """Until bpcd.json exists no token is registered (bpcd's token register needs a finished
    init), so a first start that stopped early, then saw another token or lost its record,
    records the token it will register."""
    e = init_env
    assert run_init(e, FAIL_ON="init").returncode == 7
    path = e["data"] / RECORD
    if before == "changed-token":
        replace_token(e, OTHER_TOKEN)
    elif before == "missing":
        path.unlink()
    else:
        path.write_text("x\n")
    proc = run_init(e)
    assert proc.returncode == 0, proc.stderr
    token = OTHER_TOKEN if before == "changed-token" else SECRET_VALUES["ingest-token"]
    assert path.read_text() == hashlib.sha256(token.encode()).hexdigest() + "\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    no_credential_in(e, proc)


@pytest.mark.parametrize("name", sorted(SECRET_VALUES))
@pytest.mark.parametrize("damage, code, needle", [
    ("absent", 4, "is absent"),
    ("others-read", 5, "can be read or written by others"),
    ("link", 5, ""),
    ("placeholder", 3, "placeholder secret refused"),
], ids=["absent", "others-read", "link", "placeholder"])
def test_every_secret_file_passes_the_stack_reader_before_bpcd_sees_it(init_env, name, damage,
                                                                       code, needle):
    """Each of the four files goes through /opt/bp/lib/secret (so secretfile.py: no link on
    the path, no bit for others, no group write, no placeholder) before bpcd is given its
    path. A file it refuses stops the setup with the helper's code and line, and bpcd never
    runs; the line names the file, never a value."""
    e = init_env
    path = e["secrets"] / name
    path.chmod(0o640)
    if damage == "absent":
        path.unlink()
    elif damage == "others-read":
        path.chmod(0o444)
    elif damage == "link":
        real = e["tmp"] / "elsewhere"
        real.write_text(SECRET_VALUES[name])
        real.chmod(0o440)
        path.unlink()
        path.symlink_to(real)
    else:
        path.write_text("changeme")
        path.chmod(0o440)
    proc = run_init(e)
    assert proc.returncode == code, proc.stderr
    assert needle in proc.stderr
    assert f"compliance-init: compliance/{name} is not usable" in proc.stderr
    assert not e["log"].exists(), "bpcd ran with a secret file the stack's reader refused"
    for value in SECRET_VALUES.values():
        assert value not in proc.stdout + proc.stderr


CODE_VARIABLES = ("BP_BPCD", "BP_COMPLIANCE_DATA", "BP_COMPLIANCE_SECRETS", "BP_PYTHON",
                  "BP_SECRET", "BPCD_DATA_DIR", "PYTHONPATH")


def test_compliance_init_names_its_code_and_files_as_constants():
    """Every program it runs and every place it reads or writes is one absolute constant
    line; no variable chooses any of them (the old branch's BP_BPCD, BP_COMPLIANCE_DATA and
    BP_COMPLIANCE_SECRETS are gone), and it clears the secret helper's own variables, so
    the helper reads the same /secrets the paths given to bpcd name."""
    text = INIT.read_text()
    for line in INIT_CONSTANTS.values():
        assert text.count(line) == 1, line
    for name in CODE_VARIABLES:
        assert f"${{{name}" not in text and f"${name}" not in text, name
    assert "unset BP_SECRETS_DIR BP_SECRET_GROUPS BP_PLACEHOLDERS BP_PYTHON\n" in text
    assert re.search(r"^ORIGIN_HOST=bulletproofsoftware\.local$", text, re.M)
    # Every bpcd command, the origin reader, the origin step and the token record step run the
    # venv's Python in isolated mode.
    assert '"$PY" -I -m bpc.server.cli --data-dir "$DIR" "$@"' in text
    assert not re.search(r"(?m)^[^#]*/venv/bin/bpcd", text)
    assert sorted(re.findall(r'"\$PY" (-\S+ -\S+)', text)) == ["-I -c", "-I -c", "-I -c", "-I -m"]


def test_the_shipped_compliance_init_ignores_variables_that_once_named_its_code(tmp_path):
    """Behaviour: those variables, pointed at a planted bpcd that records it ran, change
    nothing. The shipped script looks for its own constants (absent on this host), stops,
    and the planted program never runs."""
    ran = tmp_path / "planted-ran"
    planted = script(tmp_path / "planted", f"touch '{ran}'\n")
    env = {"PATH": os.environ["PATH"], **{n: str(planted) for n in CODE_VARIABLES}}
    env["BP_COMPLIANCE_DATA"] = env["BP_COMPLIANCE_SECRETS"] = str(tmp_path)
    proc = subprocess.run(["/bin/sh", str(INIT)], env=env, capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode != 0
    assert not ran.exists(), "a variable chose the code compliance-init ran"


# --- the relay probe and the gateway's verdict ---------------------------------------------


def load_gateway():
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("stack_gateway_compliance", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_compliance", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_the_relay_probe_asks_bpcd_for_its_own_origin():
    """Step A reviews 1 and 4: the gateway's verdict is green only when the relay reaches
    bpcd. bpcd's unauthenticated GET /healthz answers {"ok":true,"origin":"<origin>"}
    (server/app.py at v0.1.0.dev11), and the origin's host is the one compliance-init writes,
    which no other service's answer holds."""
    from starlette.responses import JSONResponse

    mod = load_gateway()
    probe = mod.read_probe(PROBE)
    assert probe == mod.Probe("/healthz", (200,), '"origin":"bulletproofsoftware.local/')
    assert re.search(r"^ORIGIN_HOST=bulletproofsoftware\.local$", INIT.read_text(), re.M)
    # FastAPI renders through Starlette's JSONResponse, without spaces.
    body = JSONResponse(BPCD_HEALTHZ).body
    assert probe.contains.encode() in body
    assert probe.contains != mod.read_probe(ROUTER_PROBE).contains
    assert probe.contains.encode() not in JSONResponse({"status": "ok", "taxonomy_loaded": True}).body
    assert probe.contains.encode() not in body.replace(b"bulletproofsoftware.local", b"other.example")
    assert PROBE.read_text().startswith(
        "# The relay probe of compliance (read by /opt/bp/libexec/stack-gateway).\n")


class FakeBpcd(http.server.BaseHTTPRequestHandler):
    """Answers like bpcd v0.1.0.dev11; ``self.server.b`` switches individual answers, and
    every request is recorded with its credential."""

    def log_message(self, *args) -> None:  # quiet
        pass

    def reply(self, status: int, body: dict, headers: dict | None = None) -> None:
        data = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        b = self.server.b
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/healthz":
            self.reply(200, b.get("healthz", BPCD_HEALTHZ))
        elif self.path == "/readyz":
            self.reply(*b.get("readyz", (200, {"ok": True, "origin": BPCD_HEALTHZ["origin"],
                                               "ledger": "readable",
                                               "checkpoint": {"size": 3, "signature": "valid"},
                                               "timestamping": "off"})))
        elif self.path == "/v1/summary":
            auth = self.headers.get("Authorization")
            if auth == f"Bearer {SUMMARY_TOKEN}" or b.get("gate_off"):
                self.reply(*b.get("summary", (200, {
                    "as_of": "t", "controls_version": "1", "projects": [], "stale": False,
                    "totals": {"projects": 1, "records": 2, "open_gates": 0, "controls": {}}})))
            else:
                self.reply(401, {"error": "no credential"})
        else:
            self.reply(404, {"error": "not found"})


@pytest.fixture
def bpcd_fake():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeBpcd)
    srv.b, srv.seen = {}, []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def health_get(port: int, path: str) -> tuple[int, str]:
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


@pytest.fixture
def verdict(tmp_path):
    """verdict(target) -> (relay, /healthz status, its text, the /healthz/services entry):
    the real stack-gateway runs compliance with the image's own data/probe (a child that
    sleeps and a data/check that passes, so the relay alone decides)."""
    procs: list[subprocess.Popen] = []

    def run(target: int) -> tuple[int, int, str, dict]:
        services = tmp_path / f"services-{len(procs)}"
        data = services / "compliance" / "data"
        data.mkdir(parents=True)
        (data / "probe").write_text(PROBE.read_text())
        script(services / "compliance" / "run", "exec sleep 600\n")
        script(data / "check", "echo 'compliance: ok: fine'\n")
        relay, health = free_port(), free_port()
        env = {"PATH": os.environ["PATH"], "BP_SERVICE": "compliance",
               "BP_GATEWAY_FORWARD": f"{relay}:{target}", "BP_GATEWAY_HEALTH": str(health),
               "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_ALLOW": "front.invalid",
               "BP_SERVICES_DIR": str(services), "BP_GATEWAY_SETTLE": "0"}
        log = tmp_path / f"gateway-{len(procs)}.log"
        with log.open("w") as err:
            proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=err,
                                    stdout=subprocess.DEVNULL)
        procs.append(proc)
        deadline = time.monotonic() + 15
        while "started compliance (pid" not in log.read_text():
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"the gateway did not start: {log.read_text()}")
            time.sleep(0.05)
        status, text = health_get(health, "/healthz")
        _, report = health_get(health, "/healthz/services")
        return relay, status, text, json.loads(report)["services"][0]

    yield run
    for proc in procs:
        proc.terminate()
        assert proc.wait(timeout=20) == 0, "the gateway did not stop cleanly on SIGTERM"


def test_the_verdict_is_green_only_when_the_relay_reaches_bpcd(verdict, bpcd_fake):
    """The real gateway relays to a fake bpcd: green, naming the probe's marker. The same
    relay to an answer that is not bpcd's (another install's origin, or event-router's
    health), or to nothing, is red, though compliance's own check passes."""
    relay, status, text, entry = verdict(bpcd_fake.server_address[1])
    assert (status, entry["state"]) == (200, "green"), (text, entry)
    assert text == (f"stack-gateway: ok: compliance: compliance: ok: fine; relay :{relay} reaches "
                    f'compliance (GET /healthz: HTTP 200, "origin":"bulletproofsoftware.local/)\n')
    bpcd_fake.b["healthz"] = {"ok": True, "origin": "other.example/" + "0" * 32}
    relay, status, text, entry = verdict(bpcd_fake.server_address[1])
    assert (status, entry["state"]) == (503, "red"), (text, entry)
    assert "does not reach compliance" in entry["reason"], entry
    bpcd_fake.b["healthz"] = {"status": "ok", "taxonomy_loaded": True}
    _, status, _, entry = verdict(bpcd_fake.server_address[1])
    assert (status, entry["state"]) == (503, "red"), entry
    relay, status, _, entry = verdict(free_port())
    assert (status, entry["state"]) == (503, "red"), entry


# --- bpcd's data/check -----------------------------------------------------------------------


def fake_helper(tmp_path: Path, refuse: bool = False) -> Path:
    """A stand-in for /opt/bp/lib/secret that answers only compliance/summary-token and
    records the environment it was given."""
    seen = tmp_path / "helper-env"
    body = (f"env > '{seen}'\n"
            "[ \"$1 $2\" = 'compliance summary-token' ] || exit 2\n")
    if refuse:
        body += "echo 'secret: secret compliance/summary-token is absent' >&2; exit 4\n"
    else:
        body += f"printf '%s\\n' '{SUMMARY_TOKEN}'\n"
    return script(tmp_path / f"helper-{int(refuse)}", body)


def check_copy(tmp_path: Path, port: int, helper: Path) -> Path:
    return copy_with(CHECK, tmp_path / f"check-{port}-{helper.name}", {
        CHECK_ENDPOINT: f'ENDPOINT = ("127.0.0.1", {port})\n',
        CHECK_SECRET: f'SECRET = "{helper}"\n'})


def run_check(path: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(path)], env={"PATH": os.environ["PATH"], **env},
                          capture_output=True, text=True, timeout=30)


OK_LINE = ("compliance: ok: ledger readable, checkpoint size 3, 1 project(s), 2 record(s), "
           "summary gate on, timestamping off\n")


def test_compliance_check_green_says_timestamping_off(bpcd_fake, tmp_path):
    proc = run_check(check_copy(tmp_path, bpcd_fake.server_address[1], fake_helper(tmp_path)))
    assert (proc.returncode, proc.stdout) == (0, OK_LINE)
    assert SUMMARY_TOKEN not in proc.stdout + proc.stderr
    # The token went only with the one summary request that needs it.
    assert [p for p, auth in bpcd_fake.seen if auth] == ["/v1/summary"]
    assert [p for p, _ in bpcd_fake.seen] == ["/readyz", "/v1/summary", "/v1/summary"]


def test_compliance_check_on_an_empty_ledger(bpcd_fake, tmp_path):
    bpcd_fake.b["readyz"] = (200, {"ok": True, "origin": "o", "ledger": "readable",
                                   "checkpoint": None, "timestamping": "off"})
    proc = run_check(check_copy(tmp_path, bpcd_fake.server_address[1], fake_helper(tmp_path)))
    assert (proc.returncode, proc.stdout) == (0, OK_LINE.replace("checkpoint size 3", "checkpoint size 0"))


@pytest.mark.parametrize("change, reason", [
    ({"readyz": (503, {"ok": False, "ledger": "unreadable"})},
     "compliance: GET /readyz answered 503: the ledger cannot be read"),
    ({"readyz": (503, {"ok": False, "origin": "o", "ledger": "readable", "timestamping": "off",
                       "checkpoint": {"size": 3, "signature": "invalid"}})},
     "compliance: GET /readyz answered 503: the newest checkpoint's signature does not verify"),
    ({"readyz": (404, {"detail": "Not Found"})},
     "compliance: GET /readyz answered 404: this bpcd has no /readyz (it needs "
     "bulletproof-compliance v0.1.0.dev11 or later)"),
    ({"readyz": (200, {"ok": True, "origin": "o", "ledger": "readable", "checkpoint": None,
                       "timestamping": "on"})},
     "compliance: timestamping is on: bpcd would send its checkpoints to a time-stamping "
     "authority outside the stack (bpcd init --no-timestamping)"),
    ({"gate_off": True},
     "compliance: the summary gate is off: GET /v1/summary without a token answered 200"),
    ({"summary": (500, {"error": "x"})},
     "compliance: GET /v1/summary with the summary token answered 500"),
    ({"summary": (503, {"error": "the summary is being computed; retry shortly"})},
     "compliance: GET /v1/summary with the summary token answered 503"),
    ({"summary": (200, {"totals": None})},
     "compliance: GET /v1/summary with the token did not return the totals"),
], ids=["ledger-unreadable", "signature-invalid", "no-readyz", "timestamping-on", "gate-off",
        "summary-500", "summary-busy", "no-totals"])
def test_compliance_check_red_with_one_line_of_reason(bpcd_fake, tmp_path, change, reason):
    bpcd_fake.b.update(change)
    proc = run_check(check_copy(tmp_path, bpcd_fake.server_address[1], fake_helper(tmp_path)))
    assert (proc.returncode, proc.stdout) == (1, reason + "\n")
    assert SUMMARY_TOKEN not in proc.stdout + proc.stderr


def test_compliance_check_red_when_the_token_is_unusable_or_bpcd_is_down(bpcd_fake, tmp_path):
    proc = run_check(check_copy(tmp_path, bpcd_fake.server_address[1],
                                fake_helper(tmp_path, refuse=True)))
    assert (proc.returncode, proc.stdout) == (
        1, "compliance: the summary token is not usable: secret: secret "
           "compliance/summary-token is absent\n")
    proc = run_check(check_copy(tmp_path, free_port(), fake_helper(tmp_path)))
    assert proc.returncode == 1 and proc.stdout.startswith("compliance: GET /readyz failed: ")
    assert proc.stdout.rstrip().endswith("(is it running?)")


def test_the_check_gives_the_helper_no_variable_of_its_start_environment(bpcd_fake, tmp_path):
    """The helper is a constant, and it runs with PATH only: a variable of the check's
    environment (the helper's root, say) cannot make it read another file."""
    helper = fake_helper(tmp_path)
    proc = run_check(check_copy(tmp_path, bpcd_fake.server_address[1], helper),
                     BP_SECRETS_DIR="/elsewhere", BP_SECRET="/elsewhere/secret")
    assert proc.returncode == 0, proc.stdout
    seen = dict(line.split("=", 1) for line in (tmp_path / "helper-env").read_text().splitlines()
                if "=" in line)
    assert "BP_SECRETS_DIR" not in seen and "BP_SECRET" not in seen
    assert seen["PATH"] == "/usr/bin:/bin"


def test_the_check_reads_the_token_through_the_real_reader_under_its_mode_rule(bpcd_fake,
                                                                             tmp_path):
    """Through the real lib/secret (so secretfile.py): 0440 as init writes it passes; a
    token others can read, or a link, is refused before any request carries it."""
    root = tmp_path / "secrets"
    (root / "compliance").mkdir(parents=True)
    token = root / "compliance" / "summary-token"
    token.write_text(SUMMARY_TOKEN)
    helper = script(tmp_path / "real-helper",
                    f"BP_SECRETS_DIR='{root}' BP_PLACEHOLDERS='{PLACEHOLDERS}' "
                    f"BP_PYTHON='{sys.executable}' exec '{REAL_SECRET}' \"$@\"\n")
    check = check_copy(tmp_path, bpcd_fake.server_address[1], helper)
    for mode, ok in ((0o440, True), (0o640, True), (0o444, False), (0o660, False)):
        token.chmod(mode)
        bpcd_fake.seen.clear()
        proc = run_check(check)
        assert (proc.returncode == 0) is ok, (oct(mode), proc.stdout)
        assert SUMMARY_TOKEN not in proc.stdout + proc.stderr
        if not ok:
            assert proc.stdout.startswith("compliance: the summary token is not usable: ")
            assert not [p for p, auth in bpcd_fake.seen if auth]
    token.chmod(0o440)
    token.rename(tmp_path / "real-token")
    token.symlink_to(tmp_path / "real-token")
    bpcd_fake.seen.clear()
    proc = run_check(check)
    assert proc.returncode == 1 and not [p for p, auth in bpcd_fake.seen if auth], proc.stdout


OLD_VARIABLES = ("BP_BPCD_URL", "BP_COMPLIANCE_URL", "BP_COMPLIANCE_HOST", "BP_COMPLIANCE_PORT",
                 "BP_SECRET")


def test_the_shipped_check_sends_the_token_only_to_its_constant_endpoint(bpcd_fake, tmp_path):
    """Step A review 5's rule for compliance: the SHIPPED check, with every variable that
    once chose (or could plausibly choose) its destination or its helper pointed at a
    listener that answers exactly like bpcd, sends that listener nothing; its destination is
    the constant 127.0.0.1:8740 and its helper the constant /opt/bp/lib/secret."""
    port = bpcd_fake.server_address[1]
    env = {"BP_BPCD_URL": f"http://127.0.0.1:{port}", "BP_COMPLIANCE_URL": f"http://127.0.0.1:{port}",
           "BP_COMPLIANCE_HOST": "127.0.0.1", "BP_COMPLIANCE_PORT": str(port),
           "BP_SECRET": str(fake_helper(tmp_path))}
    proc = run_check(CHECK, **env)
    assert bpcd_fake.seen == [], f"the check sent another listener {len(bpcd_fake.seen)} requests"
    assert proc.returncode == 1
    assert SUMMARY_TOKEN not in proc.stdout + proc.stderr


def env_names(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text)))


def test_the_check_has_one_fixed_endpoint_and_one_fixed_helper():
    text = CHECK.read_text()
    assert text.count(CHECK_ENDPOINT) == 1 and text.count(CHECK_SECRET) == 1
    assert env_names(text) == ["BP_CHECK_REQUEST_TIMEOUT"], env_names(text)
    for needle in ("getenv", "urlsplit", "BP_BPCD_URL", "BP_SECRET"):
        assert needle not in text, needle
    # It reads only compliance's own summary token, through the helper.
    assert re.findall(r'\[SECRET, "([a-z0-9-]+)", "([a-z0-9-]+)"\]', text) == [
        ("compliance", "summary-token")]
    code = code_of(CHECK)
    assert "/secrets" not in code and not re.search(r"open\(|read_text\(|read_bytes\(", code)


def test_the_check_tests_bpcd_and_never_the_relay():
    """Step A review 4: the relay is the gateway's job, through data/probe."""
    code = code_of(CHECK)
    for needle in ("8180", "8099", "BP_GATEWAY", "stack-gateway", "/healthz"):
        assert needle not in code, needle
