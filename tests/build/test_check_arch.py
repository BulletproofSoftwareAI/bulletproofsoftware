"""Tests for build/check_arch.sh, run under every POSIX shell the build may use."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "build" / "check_arch.sh"
SHELLS = ("/bin/sh", "/bin/dash")


def run(shell: str, arch: str | None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "TARGETARCH"}
    if arch is not None:
        env["TARGETARCH"] = arch
    return subprocess.run([shell, str(SCRIPT)], env=env, capture_output=True, text=True,
                          timeout=30)


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_supported_arch_passes_silently(shell, arch):
    proc = run(shell, arch)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("arch", ["riscv64", "386", "arm", "AMD64", "amd64 ", " arm64",
                                  "x86_64", "aarch64", "amd64|arm64", "*", "-n"])
def test_unsupported_arch_refused(shell, arch):
    proc = run(shell, arch)
    assert proc.returncode == 1
    assert proc.stderr == f"unsupported TARGETARCH {arch}\n"
    assert proc.stdout == ""


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("arch", [None, ""])
def test_empty_or_unset_arch_refused(shell, arch):
    proc = run(shell, arch)
    assert proc.returncode == 1
    assert proc.stderr == "unsupported TARGETARCH <empty>\n"


def test_script_is_executable_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    assert os.access(SCRIPT, os.X_OK)
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
