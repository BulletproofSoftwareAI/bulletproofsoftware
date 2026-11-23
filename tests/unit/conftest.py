"""Shared by the unit tests: the home app's approvals directories (Task 5.2).

create_app() without ``approvals=`` uses the stack's /data/approvals; on a host where that
path exists, a test would read its requests and sweep its temporary files. Every unit test
gets an empty test directory instead.
"""

from __future__ import annotations

import sys
from pathlib import Path

import os

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "home"))

from bphome import approvals as _approvals  # noqa: E402


@pytest.fixture(autouse=True)
def _no_host_approvals(tmp_path_factory, monkeypatch):
    base = tmp_path_factory.mktemp("approvals")
    monkeypatch.setattr(_approvals, "REQUESTS_DIR", str(base / "requests"))
    monkeypatch.setattr(_approvals, "DECISIONS_DIR", str(base / "decisions"))


@pytest.fixture(autouse=True)
def _no_host_shares(tmp_path_factory, monkeypatch):
    """No test writes the host's /secrets/step-up or /settings (W12, home/bphome/shares.py):
    each test gets its own two share directories, this uid's, with its own group."""
    from bphome import shares as _shares
    base = tmp_path_factory.mktemp("shares")
    for attr in ("STEP_UP", "SETTINGS"):
        share = getattr(_shares, attr)
        d = base / share.directory.name
        d.mkdir()
        os.chmod(d, 0o2750)
        monkeypatch.setattr(_shares, attr, _shares.Share(d, share.name, os.getgid(), share.label))
