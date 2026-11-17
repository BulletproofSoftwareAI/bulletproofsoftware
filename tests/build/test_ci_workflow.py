"""The CI workflow's one job, `offline`, and where it runs.

The owner's ruling of 2026-11-18: while GitHub refuses GitHub-hosted jobs for the org, the
required check `offline` may run on his self-hosted runner. Three things must hold, and this
file pins them as text (the test venv has no YAML parser):

- the job keeps its name, `offline`: branch protection requires a check of that name;
- code from a fork never runs on the owner's machine: a pull request from a fork gets the
  GitHub-hosted runner, whatever the repository variable says;
- the job is never skipped: a skipped required check counts as passed, so there is no job-level
  `if:` that could turn a fork's pull request into a free pass.

Without the repository variable BP_RUNNER_LINUX_SUDO the job runs GitHub-hosted, as before.
"""
from __future__ import annotations

import re
from pathlib import Path

CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"

RUNS_ON = ("    runs-on: ${{ (github.event_name == 'pull_request' && "
           "github.event.pull_request.head.repo.fork) && 'ubuntu-latest' || "
           "vars.BP_RUNNER_LINUX_SUDO || 'ubuntu-latest' }}")


def text() -> str:
    return CI.read_text(encoding="utf-8")


def job_block() -> list[str]:
    lines = text().splitlines()
    start = lines.index("  offline:")
    block = []
    for line in lines[start + 1:]:
        if line and not line.startswith("    ") and not line.startswith("#"):
            break
        block.append(line)
    return block


def test_the_one_job_is_named_offline():
    jobs = re.findall(r"^  ([A-Za-z0-9_-]+):\s*$", text().split("\njobs:\n", 1)[1], re.M)
    assert jobs == ["offline"], jobs


def test_offline_runs_on_the_owners_runner_except_for_forks():
    block = job_block()
    assert [line for line in block if line.lstrip().startswith("runs-on:")] == [RUNS_ON], block


def test_a_fork_is_tested_first_in_the_expression():
    # GitHub evaluates `a && b || c || d` left to right: the fork test must come before the
    # repository variable, or a fork's code could reach the self-hosted runner.
    expr = RUNS_ON.split("${{", 1)[1]
    assert expr.index("head.repo.fork") < expr.index("vars.BP_RUNNER_LINUX_SUDO")
    assert expr.count("'ubuntu-latest'") == 2


def test_offline_is_never_skipped():
    block = job_block()
    job_keys = [line.strip() for line in block if re.match(r"^    [a-z-]+:", line)]
    assert not any(key.startswith("if:") for key in job_keys), job_keys


def test_the_workflow_asks_for_read_only_contents():
    assert "permissions:\n  contents: read\n" in text()
    assert "pull_request_target" not in text()
