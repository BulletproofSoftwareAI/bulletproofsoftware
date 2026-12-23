"""The workspace image's bpc-hook: the bulletproof-compliance plugin's session start stays quiet.

Since 0.3.0 the plugin's hook starts an install of bpc from github.com whenever it finds no
bpc-hook, and says so at every session start. The terminal's egress refuses github.com
(images/python-services/rootfs/opt/bp/etc/egress/allow), so that could never succeed. The image
ships a bpc-hook that does nothing, or passes the event to a bpc the plugin's launcher installed.
The plugin's own hook is run here when compliance is staged.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN = REPO_ROOT / "images" / "workspace" / "rootfs" / "usr" / "local" / "bin"
HOOK = REPO_ROOT / ".build" / "components" / "compliance" / "plugin" / "hooks" / "bpc-hook.sh"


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
