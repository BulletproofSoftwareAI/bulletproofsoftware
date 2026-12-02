"""The file modes that are wider than owner-only on purpose, pinned in one place.

Each of these files or folders is read by a second user or group by design, so its mode keeps
group (or, for root-owned image content, world) read. The constants are written with stat
flags and a comment naming the reader; this test pins their values, so a change to any of them
is a deliberate one, made here as well. The behaviour behind each (the files really written
with these modes) is tested next to its code.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import stat
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
for _path in (REPO_ROOT / "build", REPO_ROOT / "home",
              REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "lib"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import fetch_verified  # noqa: E402
import managed_guards  # noqa: E402
import seed_marketplace  # noqa: E402
from bpbackup import layout  # noqa: E402
from bphome import approvals, setupform  # noqa: E402

INSTALLER = (REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "libexec"
             / "bp-claude-install")


def _installer():
    loader = importlib.machinery.SourceFileLoader("bp_claude_install_modes", str(INSTALLER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod  # dataclasses look their module up while the class is made
    loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("name, value, want", [
    # The workspace's governance hook reads each decision through the volume's group.
    ("approvals.DECISION_MODE", approvals.DECISION_MODE, 0o640),
    # The workspace reads the judge choice through the judge directory's group.
    ("setupform.JUDGE_FILE_MODE", setupform.JUDGE_FILE_MODE, 0o640),
    # The tool one-shots' shared staging folders: setgid, owner and group only.
    ("layout.MODE_DIR", layout.MODE_DIR, 0o2770),
    # Root-owned image content that unprivileged service users run or read, never change.
    ("fetch_verified.BINARY_MODE", fetch_verified.BINARY_MODE, 0o755),
    ("managed_guards.DIR_MODE", managed_guards.DIR_MODE, 0o755),
    ("managed_guards.FILE_MODE", managed_guards.FILE_MODE, 0o644),
    ("seed_marketplace.DIR_MODE", seed_marketplace.DIR_MODE, 0o755),
    ("seed_marketplace.FILE_MODE", seed_marketplace.FILE_MODE, 0o644),
    ("seed_marketplace.EXEC_MODE", seed_marketplace.EXEC_MODE, 0o755),
])
def test_a_shared_mode_is_exactly_the_pinned_one(name, value, want):
    assert value == want, f"{name} is {value:#o}, pinned {want:#o}"


def test_seed_marketplace_accepts_exactly_its_two_file_modes():
    assert seed_marketplace.FILE_MODES == (0o644, 0o755)


def test_the_claude_code_install_is_the_install_group_s_to_run_and_nobody_else_s():
    installer = _installer()
    assert installer.MODE == installer.DIR_MODE == 0o750
    # Nothing for others, and the group can never write.
    assert not installer.MODE & (stat.S_IRWXO | stat.S_IWGRP)


@pytest.mark.parametrize("value", [approvals.DECISION_MODE, setupform.JUDGE_FILE_MODE,
                                   layout.MODE_DIR])
def test_a_group_shared_mode_gives_others_nothing(value):
    assert not value & stat.S_IRWXO


@pytest.mark.parametrize("value", [fetch_verified.BINARY_MODE, managed_guards.DIR_MODE,
                                   managed_guards.FILE_MODE, seed_marketplace.DIR_MODE,
                                   seed_marketplace.FILE_MODE, seed_marketplace.EXEC_MODE])
def test_root_owned_image_content_is_writable_by_its_owner_only(value):
    assert not value & (stat.S_IWGRP | stat.S_IWOTH)
