"""Task 1.1: the compose harness starts the whole stack and removes it again."""

from __future__ import annotations

import pytest

from compose_harness import stack_problems

pytestmark = pytest.mark.container


def test_stack_starts_and_stops(stack_factory):
    st = stack_factory()
    st.wait_healthy(timeout_s=300)

    config = st.config()
    problems = stack_problems(config, st.ps())
    assert problems == [], "\n".join(problems) + "\n--- docker compose ps -a\n" + st.ps_text()

    down = st.down()
    assert down.returncode == 0, down.stderr
    assert st.leftovers() == []
