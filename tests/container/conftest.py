"""Fixtures for the container tests: each test gets its own compose project.

Every test in this directory carries the ``container`` marker, so
``pytest -m "not container"`` selects the offline suite. Missing Docker or
missing compose files FAIL a test; nothing here skips.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from compose_harness import COMPOSE_FILES, REPO_ROOT, HarnessError, Stack, new_project_name

HERE = Path(__file__).resolve().parent


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if HERE in Path(str(item.path)).resolve().parents:
            item.add_marker(pytest.mark.container)


def preflight() -> None:
    """Fail (never skip) when the stack cannot be started at all."""
    if shutil.which("docker") is None:
        pytest.fail("docker is not on PATH; container tests need Docker with compose v2")
    proc = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True,
                          timeout=60)
    if proc.returncode != 0:
        pytest.fail(f"`docker compose version` failed: {proc.stderr.strip()}")
    missing = [f for f in COMPOSE_FILES if not (REPO_ROOT / f).is_file()]
    if missing:
        pytest.fail(f"compose file(s) missing from the repo root: {', '.join(missing)}")


@pytest.fixture
def stack_factory() -> Iterator[Callable[..., Stack]]:
    """Start stacks on demand; every one is torn down and checked for leftovers."""
    created: list[Stack] = []

    def make(extra_files: tuple[Path, ...] | list[Path] = (), env: dict[str, str] | None = None,
             tag: str | None = None, start: bool = True,
             services: tuple[str, ...] | list[str] = ()) -> Stack:
        """``services`` starts only those services and their dependencies (default: all)."""
        preflight()
        st = Stack(new_project_name(), extra_files=extra_files, env=env, tag=tag)
        created.append(st)
        if start:
            st.up(services)
        return st

    yield make

    errors: list[str] = []
    for st in reversed(created):
        proc = st.down()
        if proc.returncode != 0:
            errors.append(f"{st.project}: `down -v --remove-orphans` exited {proc.returncode}: "
                          f"{proc.stderr.strip()}")
        try:
            left = st.leftovers()
        except HarnessError as exc:
            errors.append(f"{st.project}: leftover check failed: {exc}")
            continue
        if left:
            errors.append(f"{st.project}: left behind {', '.join(left)}")
    if errors:
        pytest.fail("teardown: " + "; ".join(errors))


@pytest.fixture
def stack(stack_factory: Callable[..., Stack]) -> Stack:
    """A started stack (``up -d`` done); call ``.wait_healthy()`` before using it."""
    return stack_factory()
