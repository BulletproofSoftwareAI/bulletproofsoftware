"""Offline regression tests for two checks of the workspace image's seed test (review 58fix3,
LOW 2): tests/container/test_workspace_plugins.py's test_seed_in_the_image_is_roots_read_only_and_the_lock
refuses a rootfs that holds more than the two seeds at /opt/bp/claude-seed (so nothing there
can replace the manifest the build verified), and its SEED_PROBE fails when a directory under
the seed cannot be listed (so no file can hide from the hash check). Both were shown once, by
hand, with mutants; these tests keep them, with no image and no Docker.

The container module is loaded from its file under its own name, so pytest does not collect
its tests here and its `container` mark does not apply to this module.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CONTAINER_TESTS = Path(__file__).resolve().parents[1] / "container"
if str(CONTAINER_TESTS) not in sys.path:
    sys.path.append(str(CONTAINER_TESTS))  # for its `from compose_harness import ...`

_spec = importlib.util.spec_from_file_location(
    "_workspace_plugins_for_seed_checks", CONTAINER_TESTS / "test_workspace_plugins.py")
plugins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plugins)

PROBE_SEED_LINE = 'seed = "/opt/bp/claude-seed"\n'
PROBE_SCRATCH = '"/tmp/x"'


def rootfs_dir(tmp_path: Path, names, extra: str | None = None) -> Path:
    d = tmp_path / "rootfs-seed"
    d.mkdir()
    for name in names:
        (d / name).write_text("{}\n")
    if extra == "subdirectory":
        (d / "marketplace").mkdir()
    elif extra is not None:
        (d / extra).write_text("{}\n")
    return d


def test_seed_differences_accepts_the_two_rootfs_seeds_alone(tmp_path, monkeypatch):
    """The control: the two seeds and nothing else are not refused."""
    monkeypatch.setattr(plugins, "ROOTFS_SEED_DIR", rootfs_dir(tmp_path, plugins.ROOTFS_SEEDS))
    assert plugins.seed_differences({}, {}) == {
        "extra": [], "missing": sorted(plugins.ROOTFS_SEEDS), "changed": []}


@pytest.mark.parametrize("extra", ["manifest.json", ".manifest.json", "subdirectory"])
def test_seed_differences_refuses_a_third_entry_in_the_rootfs_seed_directory(tmp_path, monkeypatch,
                                                                               extra):
    """Any third entry next to the two seeds is refused: a file, a dotfile, a directory."""
    monkeypatch.setattr(plugins, "ROOTFS_SEED_DIR",
                        rootfs_dir(tmp_path, plugins.ROOTFS_SEEDS, extra))
    with pytest.raises(AssertionError, match="the rootfs seed directory holds"):
        plugins.seed_differences({}, {})


def seed_tree(root: Path) -> Path:
    """The least the probe reads before its walk: a manifest with no files and no plugins, and
    one directory, marketplace/hidden, holding a file."""
    seed = root / "seed"
    (seed / "marketplace" / "hidden").mkdir(parents=True)
    (seed / "manifest.json").write_text(json.dumps({"files": {}, "plugins": []}))
    (seed / "marketplace" / "hidden" / "plugin.json").write_text("{}\n")
    return seed


def run_probe(seed: Path, scratch: Path) -> subprocess.CompletedProcess:
    """SEED_PROBE as the test runs it in the image, with only its seed path and its scratch
    file (/tmp/x, the replace attempt's source) moved under this test's directory."""
    probe = plugins.SEED_PROBE
    assert probe.count(PROBE_SEED_LINE) == 1 and probe.count(PROBE_SCRATCH) == 2  # write, replace
    probe = probe.replace(PROBE_SEED_LINE, f"seed = {str(seed)!r}\n")
    probe = probe.replace(PROBE_SCRATCH, repr(str(scratch)))
    return subprocess.run([sys.executable, "-I", "-B", "-c", probe],
                          capture_output=True, text=True, timeout=60)


def test_seed_probe_fails_on_a_directory_it_cannot_list(tmp_path):
    """marketplace/hidden at 0311 (enter, not list): the probe exits non-zero with a
    PermissionError instead of skipping the directory's files. The same tree at 0755 is
    probed with exit 0 and the file hashed (the control)."""
    seed = seed_tree(tmp_path)
    hidden = seed / "marketplace" / "hidden"
    ok = run_probe(seed, tmp_path / "x")
    assert ok.returncode == 0, ok.stderr
    assert "marketplace/hidden/plugin.json" in json.loads(ok.stdout)["files"]
    os.chmod(hidden, 0o311)
    try:
        try:
            os.listdir(hidden)
        except PermissionError:
            pass
        else:
            pytest.skip("this user can list a 0311 directory (root): nothing to measure")
        proc = run_probe(seed, tmp_path / "x")
    finally:
        os.chmod(hidden, 0o755)
    assert proc.returncode != 0, proc.stdout
    assert "PermissionError" in proc.stderr and str(hidden) in proc.stderr, proc.stderr
