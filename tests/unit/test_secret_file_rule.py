"""The one secret-file reader and its mode rule (plan Revision 8, step A review 4, finding 2).

Every place in the image rootfs trees and the home app that reads a secret file reads it
through secretfile.py (images/init/rootfs/opt/bp/lib/secretfile.py; byte-identical copies
for the home app and the workspace image), which enforces on the descriptor it reads:
O_NOFOLLOW for the file and its directory, a regular file, no permission bit for others,
no write bit for the group (group read is allowed on purpose: init writes 0440 with the
service's group). The table of readers is in docs/rev8-step-a-test-rules.md.
Real files and processes, offline.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INIT_LIB = REPO / "images" / "init" / "rootfs" / "opt" / "bp" / "lib"
READER = INIT_LIB / "secretfile.py"
SECRET = INIT_LIB / "secret"
PLACEHOLDERS = REPO / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" / "placeholders.txt"
COPIES = (REPO / "home" / "bphome" / "secretfile.py",
          REPO / "images" / "workspace" / "rootfs" / "opt" / "bp" / "lib" / "secretfile.py")
WORKSPACE = REPO / "images" / "workspace" / "rootfs" / "opt" / "bp"
PY_DOCKERFILE = REPO / "images" / "python-services" / "Dockerfile"
VALUE = "v" * 43

ALLOWED = (0o400, 0o440, 0o600, 0o640)
REFUSED = (0o444, 0o404, 0o401, 0o402, 0o644, 0o666, 0o460, 0o620, 0o660, 0o642)


def load(path: Path, name: str = "secretfile"):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def secret_file(tmp_path: Path, mode: int, value: str = VALUE, name: str = "name") -> Path:
    d = tmp_path / "secrets" / "svc"
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o750)
    f = d / name
    f.write_text(value)
    f.chmod(mode)
    return f


# --- the reader ------------------------------------------------------------------------


def test_the_reader_is_one_file_in_every_place_that_reads_a_secret():
    """One implementation: the home app's and the workspace image's copies are the init
    image's byte for byte, and the python-services image copies it from the init image,
    next to lib/secret, which reads through it."""
    for copy in COPIES:
        assert copy.read_bytes() == READER.read_bytes(), copy
    assert READER.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert os.access(READER, os.X_OK)
    text = PY_DOCKERFILE.read_text()
    assert "COPY --from=bpinit opt/bp/lib/secretfile.py /opt/bp/lib/secretfile.py" in text


@pytest.mark.parametrize("mode", ALLOWED, ids=oct)
def test_reader_allows_owner_and_group_read(tmp_path, mode):
    assert load(READER).read(secret_file(tmp_path, mode)) == VALUE.encode()


@pytest.mark.parametrize("mode", REFUSED, ids=oct)
def test_reader_refuses_any_bit_for_others_and_group_write(tmp_path, mode):
    mod = load(READER)
    f = secret_file(tmp_path, mode)
    with pytest.raises(mod.SecretFileError) as err:
        mod.read(f, "svc/name")
    assert err.value.code == mod.REFUSED
    want = "others" if mode & 0o007 else "its group"
    assert err.value.reason == (f"secret svc/name can be {'read or ' if mode & 0o007 else ''}"
                                f"written by {want} (mode {mode:04o}); refused"), err.value.reason
    assert VALUE not in err.value.reason


def test_reader_refuses_links_non_regular_files_and_size(tmp_path):
    mod = load(READER)
    good = secret_file(tmp_path, 0o440)
    link = good.parent / "link"
    link.symlink_to(good)
    fifo = good.parent / "fifo"
    os.mkfifo(fifo, 0o440)
    (good.parent / "dir").mkdir(mode=0o750)
    linked_dir = tmp_path / "secrets" / "linked"
    linked_dir.symlink_to(good.parent)
    big = secret_file(tmp_path, 0o440, "x" * 9000, name="big")
    cases = {link: "secret L is a symbolic link; refused",
             fifo: "secret L is not a regular file",
             good.parent / "dir": "secret L is not a regular file",
             linked_dir / "name": "the directory of secret L is a symbolic link or not a "
                                  "directory; refused",
             big: "secret L is larger than 8192 bytes"}
    for path, want in cases.items():
        with pytest.raises(mod.SecretFileError) as err:
            mod.read(path, "L")
        assert (err.value.code, err.value.reason) == (mod.REFUSED, want), path
    with pytest.raises(mod.SecretFileError) as err:
        mod.read(good.parent / "absent", "L")
    assert (err.value.code, err.value.reason) == (mod.ABSENT, "secret L is absent")


def test_reader_command_line_prints_the_value_or_one_reason(tmp_path):
    good = secret_file(tmp_path, 0o440)
    proc = subprocess.run([sys.executable, "-I", str(READER), str(good), "svc/name"],
                          capture_output=True, text=True, timeout=30)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, VALUE, "")
    good.chmod(0o444)
    proc = subprocess.run([sys.executable, "-I", str(READER), str(good), "svc/name"],
                          capture_output=True, text=True, timeout=30)
    assert (proc.returncode, proc.stdout) == (5, "")
    assert proc.stderr == "secret: secret svc/name can be read or written by others (mode " \
                          "0444); refused\n"


# --- lib/secret (every image's /opt/bp/lib/secret) --------------------------------------


def run_secret(tmp_path: Path, *args: str, shell: str = "/bin/sh") -> subprocess.CompletedProcess:
    groups = tmp_path / "secret-groups"
    groups.write_text(f"svc {os.getgid()}\n")
    env = {"PATH": os.environ["PATH"], "BP_SECRETS_DIR": str(tmp_path / "secrets"),
           "BP_SECRET_GROUPS": str(groups), "BP_PLACEHOLDERS": str(PLACEHOLDERS)}
    return subprocess.run([shell, str(SECRET), *args], capture_output=True, text=True,
                          timeout=60, env=env)


@pytest.mark.parametrize("shell", ("/bin/sh", "/bin/dash"))
@pytest.mark.parametrize("mode", (0o444, 0o660, 0o640, 0o440), ids=oct)
def test_lib_secret_reads_only_under_the_mode_rule(tmp_path, shell, mode):
    if not Path(shell).exists():
        pytest.skip(f"{shell} is not installed")
    secret_file(tmp_path, mode)
    proc = run_secret(tmp_path, "svc", "name", shell=shell)
    if mode in (0o640, 0o440):
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, VALUE + "\n", "")
    else:
        assert (proc.returncode, proc.stdout) == (5, ""), proc
        assert f"(mode {mode:04o}); refused" in proc.stderr, proc.stderr
        assert VALUE not in proc.stderr


def test_lib_secret_generate_narrows_a_kept_secret_before_it_reads_it(tmp_path):
    """--generate keeps an existing secret and, as before, makes it 0440 with its group;
    that now happens BEFORE the read, which the rule would refuse at 0444. init's own
    writes (0440, the service's group) pass the rule."""
    f = secret_file(tmp_path, 0o444)
    proc = run_secret(tmp_path, "--generate", "svc", "name")
    assert (proc.returncode, proc.stderr) == (0, "secret: kept svc/name\n"), proc
    assert (f.read_text(), f.stat().st_mode & 0o777) == (VALUE, 0o440)
    proc = run_secret(tmp_path, "--generate", "svc", "fresh")
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "secrets" / "svc" / "fresh").stat().st_mode & 0o777 == 0o440
    assert run_secret(tmp_path, "svc", "fresh").returncode == 0


def test_lib_secret_reads_through_the_reader():
    code = [line for line in SECRET.read_text().splitlines() if not line.lstrip().startswith("#")]
    assert any("secretfile.py" in line for line in code), "lib/secret does not use the reader"
    assert not [line for line in code if "cat --" in line], "lib/secret still reads with cat"


# --- the home app (front) ------------------------------------------------------------------


def test_the_home_app_reads_credentials_through_the_reader(tmp_path):
    sys.path.insert(0, str(REPO / "home"))
    try:
        from bphome.collector import ProbeError
        from bphome.secrets import SecretStore
    finally:
        sys.path.remove(str(REPO / "home"))
    f = secret_file(tmp_path, 0o440)
    store = SecretStore(f.parent)
    assert store.read("name") == VALUE
    for mode in (0o444, 0o660):
        f.chmod(mode)
        with pytest.raises(ProbeError) as err:
            store.read("name")
        assert f"(mode {mode:04o})" in str(err.value), err.value
        assert store.values() == []
    f.chmod(0o640)
    assert store.values() == [VALUE]
    assert "secretfile" in (REPO / "home" / "bphome" / "secrets.py").read_text()


# --- the workspace image: the exporter and its health check ---------------------------------


def test_the_workspace_readers_refuse_a_token_others_can_read(tmp_path):
    token = secret_file(tmp_path, 0o444)
    proc = subprocess.run([sys.executable, "-I", str(WORKSPACE / "bin" / "healthcheck")],
                          capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "BP_STATE_PORT": "1",
                               "BP_STATE_TOKEN": str(token)})
    assert proc.returncode == 1
    assert proc.stdout.startswith(f"healthcheck: cannot read the token at {token}: "), proc.stdout
    assert "(mode 0444)" in proc.stdout, proc.stdout
    exporter = load(WORKSPACE / "libexec" / "bp-project-state", "bp_project_state")
    with pytest.raises(OSError) as err:
        exporter.read_token(str(token))
    assert "(mode 0444)" in str(err.value), err.value
    token.chmod(0o440)
    assert exporter.read_token(str(token)) == VALUE.encode()
