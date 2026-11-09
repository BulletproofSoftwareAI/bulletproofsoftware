"""build/lock_pypi.py: which wheels a component venv may install, offline."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "build"))
import lock_pypi as lp  # noqa: E402

CUTOFF = dt.datetime(2026, 10, 25, 23, 59, 59, tzinfo=dt.timezone.utc)


@pytest.mark.parametrize("filename, arches", [
    ("fastapi-0.140.7-py3-none-any.whl", {"aarch64", "x86_64"}),
    ("pyyaml-6.0.3-cp314-cp314-manylinux2014_aarch64.manylinux_2_17_aarch64.whl", {"aarch64"}),
    ("websockets-17.3-cp314-cp314-manylinux1_x86_64.manylinux_2_28_x86_64.whl", {"x86_64"}),
    ("watchfiles-1.3.0-cp310-abi3-manylinux_2_17_aarch64.manylinux2014_aarch64.whl", {"aarch64"}),
    # Not installable on the role images' CPython 3.14 on Linux glibc:
    ("pyyaml-6.0.2-cp313-cp313-manylinux2014_aarch64.whl", set()),
    ("pyyaml-6.0.3-cp314-cp314t-manylinux2014_aarch64.whl", set()),
    ("pyyaml-6.0.3-cp314-cp314-musllinux_1_2_aarch64.whl", set()),
    ("pyyaml-6.0.3-cp314-cp314-macosx_11_0_arm64.whl", set()),
    ("pyyaml-6.0.3-cp314-cp314-win_amd64.whl", set()),
    ("watchfiles-1.3.0-cp315-abi3-manylinux_2_17_aarch64.whl", set()),
    ("legacy-1.0-py2-none-any.whl", set()),
])
def test_wheel_arches(filename, arches):
    assert lp.wheel_arches(filename) == arches


def files(*names: str, uploaded: str = "2026-10-01T00:00:00Z") -> list[dict]:
    return [{"filename": n, "digests": {"sha256": f"{i:064x}"}, "upload_time_iso_8601": uploaded,
             "yanked": False} for i, n in enumerate(names, 1)]


def test_select_keeps_every_usable_wheel_and_one_per_arch():
    fs = files("x-1-cp314-cp314-manylinux_2_17_aarch64.whl", "x-1-cp314-cp314-manylinux_2_28_x86_64.whl",
               "x-1-cp314-cp314-macosx_11_0_arm64.whl", "x-1.tar.gz")
    hashes, per_arch = lp.select("x", "1", fs, CUTOFF)
    assert hashes == [f"{1:064x}", f"{2:064x}"]
    assert per_arch == {"aarch64": fs[0]["filename"], "x86_64": fs[1]["filename"]}


def test_select_refuses_a_missing_architecture():
    with pytest.raises(lp.LockError, match="no CPython 3.14 wheel for x86_64"):
        lp.select("x", "1", files("x-1-cp314-cp314-manylinux_2_17_aarch64.whl"), CUTOFF)


def test_select_refuses_a_wheel_younger_than_the_cutoff():
    with pytest.raises(lp.LockError, match="uploaded 2026-10-26, after the cutoff 2026-10-25"):
        lp.select("x", "1", files("x-1-py3-none-any.whl", uploaded="2026-10-26T00:00:01Z"), CUTOFF)


def test_select_ignores_yanked_files():
    fs = files("x-1-py3-none-any.whl")
    fs[0]["yanked"] = True
    with pytest.raises(lp.LockError, match="no CPython 3.14 wheel"):
        lp.select("x", "1", fs, CUTOFF)


def test_malformed_wheel_names_are_errors():
    with pytest.raises(ValueError):
        lp.wheel_tags("x-1.tar.gz")
    with pytest.raises(ValueError):
        lp.wheel_tags("x-1-any.whl")
