"""build/wolfi-workspace.lock: the -workspace image's apk lock (Task 4.1, M4 slice S3).

The workspace image installs from its own lock, through the same build/install_wolfi_python.sh,
so the packages only it needs (Task 4.4: bash, tmux, git, jq, the terminal server) are added
without touching the other role images. It must still carry the stack's one Python runtime:
every pin of build/wolfi-python.lock is in it at the same version and build date, under the
same cutoff, and every line follows the same cooldown rules (tests/build/test_wolfi_python_lock.py).
In this slice it adds nothing: Claude Code's binary needs only glibc, which the Python runtime
already pins (its exact need is measured by tests/container/test_workspace_claude_install.py).
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import test_wolfi_python_lock as py_lock
from test_wolfi_python_lock import fake  # noqa: F401  (the fixture)

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK = REPO_ROOT / "build" / "wolfi-workspace.lock"
# The packages the workspace pins beyond the Python runtime, each with the slice that added it.
EXTRA: dict[str, str] = {}


def rows(text: str) -> dict[str, re.Match]:
    return {m["name"]: m for m in py_lock.lock_rows(text)}


def test_the_workspace_lock_follows_the_cooldown_rules():
    text = LOCK.read_text()
    assert py_lock.rule_problems(py_lock.lock_rows(text), py_lock.lock_cutoff(text)) == []


def test_the_workspace_lock_carries_the_one_python_runtime():
    """Every wolfi-python.lock pin at the same version, rule and date; the same cutoff; nothing
    else but EXTRA."""
    text = LOCK.read_text()
    assert py_lock.lock_cutoff(text) == py_lock.lock_cutoff()
    mine, python = rows(text), rows(py_lock.LOCK.read_text())
    for name, m in python.items():
        assert name in mine, f"{name} is in wolfi-python.lock but not in the workspace lock"
        assert mine[name].group(0) == m.group(0), name
    assert set(mine) - set(python) == set(EXTRA)
    assert re.search(r"^glibc-2\.44=2\.44-r\d+ ", text, re.M), "the workspace's glibc moved"


def test_the_real_workspace_lock_passes_the_installer(fake):  # noqa: F811
    text = LOCK.read_text()
    pins = py_lock.lock_rows(text)
    index = [(m["name"], m["ver"], py_lock.stamp(m["built"])) for m in pins]
    index += [(m["name"], m["rb_ver"], py_lock.stamp(m["rb_built"])) for m in pins if m["rb_ver"]]
    installed = [f"{m['name']}-{m['ver']}" for m in pins]
    pyver = "Python " + next(m["ver"] for m in pins if m["name"] == "python-3.14").split("_")[0]
    proc = fake.run(text, installed, pyver=pyver, index=index, now="2026-11-17T12:00:00")
    assert proc.returncode == 0, proc.stderr
    assert len(fake.add_args()) == len(pins) + 2
    assert py_lock.lock_cutoff(text) <= dt.date(2026, 11, 17) - dt.timedelta(days=14)
