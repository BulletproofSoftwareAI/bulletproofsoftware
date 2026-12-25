"""The workspace image's bpc: the compliance plugin finds it, and its session start stays quiet.

Since 0.3.0 the plugin's hook starts an install of bpc from github.com whenever it finds no
bpc-hook, and says so at every session start; its launcher (bin/bpc) does the same when bpc is
typed. The terminal's egress refuses github.com
(images/python-services/rootfs/opt/bp/etc/egress/allow), so that could never succeed. The image
has bpc in /opt/bp/compliance/venv: bp-bpc-link points the launcher at it, and the image's
bpc-hook does nothing unless the user installed a bpc or connected the image's to a server.
The plugin's own hook and launcher are run here when compliance is staged.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN = REPO_ROOT / "images" / "workspace" / "rootfs" / "usr" / "local" / "bin"
LINK = REPO_ROOT / "images/workspace/rootfs/opt/bp/libexec/bp-bpc-link"
PLUGIN = REPO_ROOT / ".build" / "components" / "compliance" / "plugin"
HOOK = PLUGIN / "hooks" / "bpc-hook.sh"
KEY = "v0.3.0-" + "a" * 64


def run(argv: list[str], home: Path, path: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, env={"HOME": str(home), "PATH": path}, input="{}",
                          capture_output=True, text=True, timeout=30)


def install_real_one(home: Path) -> None:
    real = home / ".local/share/bulletproof-compliance/active/bin/bpc-hook"
    real.parent.mkdir(parents=True)
    real.write_text('#!/bin/sh\necho "real $1"\nexit 3\n')
    real.chmod(0o755)


def test_bpc_hook_does_nothing_without_bpc(tmp_path):
    assert os.access(BIN / "bpc-hook", os.X_OK)
    got = run([str(BIN / "bpc-hook"), "session-start"], tmp_path, "/usr/bin:/bin")
    assert (got.returncode, got.stdout, got.stderr) == (0, "", "")
    assert list(tmp_path.iterdir()) == []


def test_bpc_hook_passes_the_event_to_an_installed_bpc(tmp_path):
    install_real_one(tmp_path)
    got = run([str(BIN / "bpc-hook"), "session-start"], tmp_path, "/usr/bin:/bin")
    assert (got.returncode, got.stdout) == (3, "real session-start\n")


def test_the_plugins_session_start_is_quiet_and_installs_nothing(tmp_path):
    if not HOOK.is_file():
        pytest.skip("compliance is not staged (.build/components/compliance)")
    got = run(["/bin/sh", str(HOOK), "session-start"], tmp_path, f"{BIN}:/usr/bin:/bin")
    assert (got.returncode, got.stdout, got.stderr) == (0, "", "")
    assert list(tmp_path.iterdir()) == []


# --- the image's own bpc -------------------------------------------------------------------------


@pytest.fixture
def image(tmp_path):
    """A stand-in for the image: its venv, the hook and bp-bpc-link pointed at it, and a home."""
    root = tmp_path.resolve()
    venv, home = root / "compliance" / "venv", root / "home"
    (venv / "bin").mkdir(parents=True)
    home.mkdir()
    (venv / ".bpc-installed").write_text("")
    for name in ("bpc", "bpc-hook"):
        (venv / "bin" / name).write_text(f'#!/bin/sh\necho "image {name} $*"\n')
        (venv / "bin" / name).chmod(0o755)
    (venv.parent / "launcher-key").write_text(KEY + "\n")
    data = home / ".local/share/bulletproof-compliance"
    for src, name, constants in (
            (BIN / "bpc-hook", "bpc-hook", {"image": venv}),
            (LINK, "bp-bpc-link", {"VENV": venv, "KEY_FILE": venv.parent / "launcher-key",
                                   "DATA": data})):
        text = src.read_text()
        for key, value in constants.items():
            text, n = re.subn(rf"^{key}=/\S+$", f"{key}={value}", text, flags=re.M)
            assert n == 1, key
        (root / name).write_text(text)
        (root / name).chmod(0o755)
    return root, venv, home, data


def link(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(root / "bp-bpc-link")], env={"PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True, timeout=30)


def test_the_link_is_made_once(image):
    root, venv, home, data = image
    first, second = link(root), link(root)
    assert (first.returncode, first.stderr) == (0, "")
    assert (second.returncode, second.stdout, second.stderr) == (0, "", "")
    assert os.readlink(data / KEY / "venv") == str(venv)
    assert [p.name for p in data.iterdir()] == [KEY]


def own_install(data: Path) -> Path:
    own = data / KEY / "venv"
    (own / "bin").mkdir(parents=True)
    (own / ".bpc-installed").write_text("")
    (own / "bin" / "bpc").write_text("#!/bin/sh\n")
    (own / "bin" / "bpc").chmod(0o755)
    return own


def test_an_install_of_the_users_own_is_left_alone(image):
    root, venv, home, data = image
    own = own_install(data)
    assert link(root).returncode == 0
    assert own.is_dir() and not own.is_symlink()


@pytest.mark.parametrize("broken", ["missing", "not-executable", "dangling", "a-directory"])
def test_an_install_whose_bpc_cannot_run_is_moved_aside(image, broken):
    """Such as one whose Python went with an older image: its mark alone proves nothing."""
    root, venv, home, data = image
    own = own_install(data)
    bpc = own / "bin" / "bpc"
    if broken == "not-executable":
        bpc.chmod(0o644)
    else:
        bpc.unlink()
        if broken == "dangling":
            bpc.symlink_to("/nowhere/bpc")
        elif broken == "a-directory":
            bpc.mkdir()
    got = link(root)
    assert (got.returncode, got.stderr) == (0, "")
    assert os.readlink(own) == str(venv)
    assert len(list(own.parent.glob("venv.unfinished.*"))) == 1


def test_an_unfinished_install_is_moved_aside_not_removed(image):
    root, venv, home, data = image
    own = data / KEY / "venv"
    own.mkdir(parents=True)
    (own / "part").write_text("x")
    assert link(root).returncode == 0
    assert os.readlink(own) == str(venv)
    assert [(p / "part").read_text() for p in own.parent.glob("venv.unfinished.*")] == ["x"]


@pytest.mark.parametrize("key", ["", "../../x", "v1/../../x-a", "nope-a"])
def test_a_key_that_is_not_one_is_refused(image, key):
    root, venv, home, data = image
    (venv.parent / "launcher-key").write_text(key + "\n")
    got = link(root)
    assert got.returncode == 1 and "holds no launcher key" in got.stderr
    assert list(home.iterdir()) == []


def test_a_home_that_cannot_be_written_is_a_failure_with_one_line(image):
    root, venv, home, data = image
    (home / ".local").write_text("a file")
    got = link(root)
    assert got.returncode == 1
    assert got.stderr == f"bp-bpc-link: cannot make {data / KEY}\n"


def test_the_plugins_launcher_runs_the_images_bpc_and_the_hook_stays_quiet(image):
    """The launcher itself then links "active" to the image's venv; that is not an install of
    the user's own, so the hook still records nothing and says nothing."""
    if not (PLUGIN / "bin" / "bpc").is_file():
        pytest.skip("compliance is not staged (.build/components/compliance)")
    root, venv, home, data = image
    lock = dict(line.split()[:2] for line in (PLUGIN / "bpc.lock").read_text().splitlines()
                if line and not line.startswith("#"))
    key = f"{lock['tag']}-{lock['source-sha256']}"
    (venv.parent / "launcher-key").write_text(key + "\n")
    assert link(root).returncode == 0
    got = run(["/bin/sh", str(PLUGIN / "bin" / "bpc"), "report", "x"], home, "/usr/bin:/bin")
    assert (got.returncode, got.stdout, got.stderr) == (0, "image bpc report x\n", "")
    assert (data / "active").resolve() == venv
    got = run([str(root / "bpc-hook"), "session-start"], home, "/usr/bin:/bin")
    assert (got.returncode, got.stdout, got.stderr) == (0, "", "")


def test_a_bpc_the_user_connected_gets_the_events(image):
    root, venv, home, data = image
    assert run([str(root / "bpc-hook"), "stop"], home, "/usr/bin:/bin").stdout == ""
    (home / ".config/bpc").mkdir(parents=True)
    (home / ".config/bpc/connections.json").write_text("{}")
    got = run([str(root / "bpc-hook"), "stop"], home, "/usr/bin:/bin")
    assert (got.returncode, got.stdout) == (0, "image bpc-hook stop\n")
