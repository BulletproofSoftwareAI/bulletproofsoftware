"""Shared by every test: no file is left in images/ or home/ that git does not track.

images/ and home/ are copied into the images whole, and a .pyc compiled on the host keeps the
host path it was compiled at. The 1.0.0 dry run of 2026-11-26 found one in the workspace image,
__pycache__/bp-login-shellcpython-314.pyc: tests/unit/test_workspace_terminal.py ran a driver
that loads images/workspace/rootfs/opt/bp/libexec/bp-login-shell with SourceFileLoader, under
`python -I` without -B. build/release.sh's check_tree and step_build now refuse any file git
does not track under images/ or home/.

This process writes no bytecode, and the session fails when the tests leave such a file (one a
child process wrote included), naming it, so a new writer is found here rather than by a
release run.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]


def untracked_in_image_folders() -> set[str] | None:
    """The files git does not track under images/ and home/, or None (with a warning) when git
    cannot say. Like build/release.sh's check_contexts: this checkout's own index (no inherited
    GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE, as a git hook sets), no fsmonitor, no untracked
    cache."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        proc = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c",
                               "core.untrackedCache=false", "-C", str(ROOT), "status",
                               "--porcelain", "--ignored", "--untracked-files=all", "--",
                               "images", "home"],
                              capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"\ntests/conftest.py: git could not list images/ and home/ ({exc}); "
                         "the untracked-file check is off for this session\n")
        return None
    if proc.returncode != 0:
        sys.stderr.write(f"\ntests/conftest.py: git status exited {proc.returncode}; the "
                         "untracked-file check is off for this session\n")
        return None
    return {line for line in proc.stdout.splitlines() if line}


def pytest_sessionstart(session):
    session.config._bp_untracked_before = untracked_in_image_folders()


def pytest_sessionfinish(session, exitstatus):
    before = getattr(session.config, "_bp_untracked_before", None)
    after = untracked_in_image_folders()
    if before is None or after is None:
        return
    new = sorted(after - before)
    if new:
        sys.stderr.write("\nThe tests left files that git does not track in images/ or home/, "
                         "which an image build would copy:\n"
                         + "".join(f"    {line}\n" for line in new))
        if session.exitstatus == 0:
            session.exitstatus = 1
