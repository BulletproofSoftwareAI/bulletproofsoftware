"""build/ci_docker_cli.sh: the docker client and Compose for a CI runner that has none.

The owner's self-hosted runner image ships no docker client; the offline suite needs
`docker compose config`. The script downloads two pinned files and must:

- change nothing when `docker compose version` already works (GitHub-hosted runners);
- check every download against its pinned SHA-256 before anything is extracted, made
  executable or put on PATH, and install nothing when a download is wrong;
- fetch over https only, pipe nothing to a shell, and need no sudo;
- obey the 14-day cooldown on the day of the pin.

The workflow runs it before the step that demands the tools. The real downloads are never made
here: curl and docker are stubs on a private PATH.
"""
from __future__ import annotations

import datetime
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "build" / "ci_docker_cli.sh"
CI = ROOT / ".github" / "workflows" / "ci.yml"

PINS = {
    "aarch64": ("873b3e0207857c3b2f28392fb922f3ea6efe37620c16d4d4aaf2fef409c90b73",
                "15861535d14e26555736b49376c95e14bfd94285366c8446bfac7156a972e76f"),
    "x86_64": ("9ac225999fd5e863f7694c728ef23d480616b1e5639328fa309befd4243d69eb",
               "7758048ad38e580f22559603312874fec8bb638d021a9e64182385fc17cc12a2"),
}
STEP = ["      - name: Docker client and Compose, when the runner has none",
        "        # The owner's runner image ships no docker client; the goldens need "
        "`docker compose config`",
        "        # (no daemon). Exact pins, checked by SHA-256; a no-op where docker compose "
        "already works.",
        "        run: |",
        "          sh build/ci_docker_cli.sh",
        "      - name: Tool versions"]


def source() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def code() -> str:
    """The script without its comment lines."""
    return "\n".join(ln for ln in source().splitlines() if not ln.lstrip().startswith("#"))


def test_the_workflow_runs_it_once_right_before_the_tools_are_demanded():
    lines = CI.read_text(encoding="utf-8").splitlines()
    start = lines.index(STEP[0])
    assert lines[start:start + len(STEP)] == STEP
    assert CI.read_text(encoding="utf-8").count("ci_docker_cli.sh") == 1
    assert "sudo" not in CI.read_text(encoding="utf-8")


def test_the_pins_are_exact_and_only_these():
    assert re.findall(r"^DOCKER_VERSION=(\S+)$", source(), re.M) == ["29.9.2"]
    assert re.findall(r"^COMPOSE_VERSION=(\S+)$", source(), re.M) == ["v5.7.0"]
    found = re.findall(r"\b[0-9a-f]{64}\b", code())
    assert found == [PINS["aarch64"][0], PINS["aarch64"][1], PINS["x86_64"][0], PINS["x86_64"][1]]
    assert re.findall(r"https?://[^\s\"']+", code()) == [
        "https://download.docker.com/linux/static/stable/${arch}/docker-${DOCKER_VERSION}.tgz",
        "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/"
        "docker-compose-linux-${arch}"]
    assert "latest" not in code()


def test_the_pins_were_past_the_cooldown_on_the_day_they_were_pinned():
    pinned = datetime.date.fromisoformat(re.search(r"pinned, (\d{4}-\d\d-\d\d)", source()).group(1))
    published = [datetime.date.fromisoformat(d)
                 for d in re.findall(r"published (\d{4}-\d\d-\d\d)", source())]
    assert len(published) == 2
    for day in published:
        assert (pinned - day).days >= 14, (pinned, day)


def test_the_checksum_comes_before_anything_is_unpacked_or_installed():
    text = code()
    check = text.index("sha256sum -c -")
    for later in ("tar -xzf", "install -m 0755", '>> "$GITHUB_PATH"'):
        assert text.index(later) > check, later
    assert text.count("tar -xzf") == 1 and "docker/docker\n" in text
    assert "--proto '=https'" in text and "--fail" in text
    assert not re.search(r"\|\s*(sh|bash|dash)\b", text)
    assert "sudo" not in text and "chmod" not in text and "eval" not in text


def test_shellcheck_passes():
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- runs with stubs -------------------------------------------------------------------------

SHA256SUM = shutil.which("sha256sum")


def stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)


def run(tmp_path: Path, bindir: Path, machine: str = "aarch64"):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    stub(bindir / "uname", f'case "$1" in -s) echo Linux;; -m) echo {machine};; esac\n')
    for tool in ("mktemp", "rm", "mkdir", "tar", "install", "printf", "cat", "sh"):
        real = shutil.which(tool)
        if real and not (bindir / tool).exists():
            (bindir / tool).symlink_to(real)
    if SHA256SUM and not (bindir / "sha256sum").exists():
        (bindir / "sha256sum").symlink_to(SHA256SUM)
    github_path = tmp_path / "github_path"
    github_path.touch()
    env = {"PATH": str(bindir), "HOME": str(home), "GITHUB_PATH": str(github_path)}
    proc = subprocess.run(["/bin/sh", str(SCRIPT)], env=env, capture_output=True, text=True,
                          timeout=60)
    return proc, home, github_path


def test_it_changes_nothing_where_docker_compose_already_works(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub(bindir / "docker", 'echo "Docker Compose version v9.9.9"\n')
    stub(bindir / "curl", "echo curl-was-called >&2; exit 97\n")
    proc, home, github_path = run(tmp_path, bindir)
    assert proc.returncode == 0, proc.stderr
    assert "curl-was-called" not in proc.stderr
    assert list(home.iterdir()) == [] and github_path.read_text() == ""


@pytest.mark.skipif(SHA256SUM is None, reason="sha256sum is a Linux tool; CI has it")
def test_a_download_that_does_not_match_its_pin_installs_nothing(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # No docker at all, as on the owner's runner; curl hands back an archive that is not the pin.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"#!/bin/sh\necho planted\n"
        info = tarfile.TarInfo("docker/docker")
        info.size, info.mode = len(data), 0o755
        tar.addfile(info, io.BytesIO(data))
    planted = tmp_path / "planted.tgz"
    planted.write_bytes(buf.getvalue())
    assert hashlib.sha256(planted.read_bytes()).hexdigest() not in sum(PINS.values(), ())
    stub(bindir / "curl",
         'out=; while [ $# -gt 0 ]; do [ "$1" = --output ] && out=$2; shift; done\n'
         f'cat "{planted}" > "$out"\n')
    proc, home, github_path = run(tmp_path, bindir)
    assert proc.returncode != 0
    assert "FAILED" in proc.stdout + proc.stderr
    assert not (home / ".local").exists() and not (home / ".docker").exists()
    assert github_path.read_text() == ""


def test_an_unknown_machine_is_refused_before_any_download(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub(bindir / "curl", "echo curl-was-called >&2; exit 97\n")
    proc, home, github_path = run(tmp_path, bindir, machine="riscv64")
    assert proc.returncode == 1 and "no pinned docker client" in proc.stderr
    assert "curl-was-called" not in proc.stderr and github_path.read_text() == ""


def test_the_script_is_not_marked_executable_and_is_run_through_sh():
    # The workflow calls `sh build/ci_docker_cli.sh`; nothing depends on the file's mode.
    assert "sh build/ci_docker_cli.sh" in CI.read_text(encoding="utf-8")
    assert os.access(SCRIPT, os.R_OK)


# --- build/ci_two_groups.sh ------------------------------------------------------------------

TWO = ROOT / "build" / "ci_two_groups.sh"


def two_code() -> str:
    return "\n".join(ln for ln in TWO.read_text(encoding="utf-8").splitlines()
                     if not ln.lstrip().startswith("#"))


def test_two_groups_shellcheck_passes():
    proc = subprocess.run(["shellcheck", "-s", "sh", str(TWO)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_two_groups_is_a_plain_exec_when_the_user_already_has_two(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub(bindir / "id", 'case "$1" in -G) echo "1001 27";; -un) echo runner;; esac\n')
    stub(bindir / "sudo", "echo sudo-was-called >&2; exit 97\n")
    (bindir / "wc").symlink_to(shutil.which("wc"))
    stub(bindir / "probe", 'echo "ran:$#:$1:$2"\n')
    proc = subprocess.run(["/bin/sh", str(TWO), "probe", "a b", "c"], env={"PATH": str(bindir)},
                          capture_output=True, text=True, timeout=30)
    assert (proc.returncode, proc.stdout.strip()) == (0, "ran:2:a b:c"), proc.stderr
    assert "sudo-was-called" not in proc.stderr


def sudo_world(tmp_path, groups_after="1001 1002", gid_after="1001"):
    """A private PATH where sudo really runs what it is given. `id` answers from a state file
    that the fake usermod rewrites, as the real one changes what a NEW process sees."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    state, log = tmp_path / "groups", tmp_path / "sudo.log"
    state.write_text("1001\n")
    gidfile = tmp_path / "gid"
    gidfile.write_text("1001\n")
    stub(bindir / "id", f'case "$1" in -G) cat "{state}";; -g) cat "{gidfile}";; '
                        '-un) echo runner;; esac\n')
    stub(bindir / "sudo",
         f'printf "%s\\n" "$*" >> "{log}"\n'
         '[ "$1" = -n ] || exit 90\nshift\n'
         'case "$1" in\n'
         '  true) exit 0;;\n'
         '  groupadd) exit 0;;\n'
         f'  usermod) echo "{groups_after}" > "{state}"; echo "{gid_after}" > "{gidfile}"; exit 0;;\n'
         '  -E) [ "$2" = -u ] && [ "$3" = runner ] && [ "$4" = -g ] && [ "$5" = "#1001" ] || exit 91\n'
         '      shift 5; exec "$@";;\n'
         'esac\nexit 92\n')
    for tool in ("wc", "env", "sh", "cat"):
        (bindir / tool).symlink_to(shutil.which(tool))
    stub(bindir / "probe", 'echo "ran:$#:$1:$2:LD=${LD_LIBRARY_PATH-unset}:FOO=${FOO-unset}"\n'
                           'exit "${PROBE_EXIT:-0}"\n')
    return bindir, log


def two_run(bindir, *args, **extra):
    env = {"PATH": str(bindir), **extra}
    return subprocess.run(["/bin/sh", str(TWO), *args], env=env, capture_output=True, text=True,
                          timeout=30)


def test_two_groups_adds_one_group_and_runs_the_command_as_the_same_user(tmp_path):
    bindir, log = sudo_world(tmp_path)
    proc = two_run(bindir, "probe", "a b", "c'd", FOO="kept", LD_LIBRARY_PATH="/x/lib")
    assert (proc.returncode, proc.stdout.strip()) == (0, "ran:2:a b:c'd:LD=/x/lib:FOO=kept"), \
        proc.stderr
    calls = log.read_text().splitlines()
    assert calls[:3] == ["-n true", "-n groupadd -f bp-ci-second",
                         "-n usermod -a -G bp-ci-second runner"]
    # The fourth call's text runs over several lines: the inner script is part of it.
    assert sum(c.startswith("-n ") for c in calls) == 4 and calls[3].startswith(
        f"-n -E -u runner -g #1001 env PATH={bindir} LD_LIBRARY_PATH=/x/lib sh -c ")


def test_two_groups_adds_no_library_path_that_was_not_set(tmp_path):
    bindir, log = sudo_world(tmp_path)
    proc = two_run(bindir, "probe", "a", "b")
    assert (proc.returncode, proc.stdout.strip()) == (0, "ran:2:a:b:LD=unset:FOO=unset"), proc.stderr
    assert "LD_LIBRARY_PATH" not in log.read_text()


@pytest.mark.parametrize("status", [1, 2, 5, 137])
def test_two_groups_hands_back_the_commands_exit_status(tmp_path, status):
    # pytest's failure must stay the step's failure, on both paths.
    bindir, _ = sudo_world(tmp_path)
    assert two_run(bindir, "probe", "a", "b", PROBE_EXIT=str(status)).returncode == status
    stub(bindir / "id", 'case "$1" in -G) echo "1001 27";; -g) echo 1001;; -un) echo runner;; esac\n')
    assert two_run(bindir, "probe", "a", "b", PROBE_EXIT=str(status)).returncode == status


def test_two_groups_never_runs_the_command_while_the_user_still_has_one_group(tmp_path):
    bindir, _ = sudo_world(tmp_path, groups_after="1001")
    proc = two_run(bindir, "probe", "a", "b")
    assert proc.returncode == 1 and "ran:" not in proc.stdout
    assert "still one group" in proc.stderr


def test_two_groups_never_runs_the_command_under_another_primary_group(tmp_path):
    bindir, _ = sudo_world(tmp_path, gid_after="1002")
    proc = two_run(bindir, "probe", "a", "b")
    assert proc.returncode == 1 and "ran:" not in proc.stdout
    assert "the primary group changed" in proc.stderr


def test_two_groups_fails_without_sudo_and_never_runs_the_command_with_one_group(tmp_path):
    bindir, _ = sudo_world(tmp_path)
    stub(bindir / "sudo", "exit 1\n")
    proc = two_run(bindir, "probe")
    assert proc.returncode == 1 and "ran:" not in proc.stdout
    assert "one group and no passwordless sudo" in proc.stderr


def test_two_groups_without_a_command_is_a_usage_error(tmp_path):
    bindir, _ = sudo_world(tmp_path)
    assert two_run(bindir).returncode == 2


def test_two_groups_changes_nothing_else():
    text = two_code()
    assert re.findall(r"sudo -n (\S+)", text) == ["true", "groupadd", "usermod", "-E", "-E"]
    assert "root" not in text and "chmod" not in text and "curl" not in text
