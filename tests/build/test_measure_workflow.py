""".github/workflows/measure.yml: run by hand only, read-only, pinned, the token kept out of sight.

Offline and standard library only (the suite has no YAML parser), so the checks
read the workflow's text: its top-level keys, its steps split at their ``- ``
markers, and every ``uses:``, ``secrets.`` and ``BP_GIT_TOKEN`` occurrence.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
MEASURE = WORKFLOWS / "measure.yml"
CI = WORKFLOWS / "ci.yml"
USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+?)@(\S+)(?:\s+#.*)?$", re.M)
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
STEP_INDENT = "      - "
MEASURE_CALL = "python -I build/measure.py"


def text() -> str:
    return MEASURE.read_text(encoding="utf-8")


def code_lines(source: str) -> list[str]:
    """Lines without full-line comments."""
    return [line for line in source.splitlines() if not line.lstrip().startswith("#")]


def block(source: str, key: str) -> list[str]:
    """The lines of top-level ``key:`` up to the next top-level key."""
    lines = code_lines(source)
    start = lines.index(f"{key}:")
    out = []
    for line in lines[start + 1:]:
        if line and not line.startswith(" "):
            break
        out.append(line)
    return [line for line in out if line.strip()]


def steps(source: str) -> list[str]:
    lines = code_lines(source)
    start = lines.index("    steps:") + 1
    found: list[list[str]] = []
    for line in lines[start:]:
        if line.startswith(STEP_INDENT):
            found.append([line])
        elif found:
            found[-1].append(line)
    return ["\n".join(s) for s in found]


def run_scripts(step: str) -> str:
    """The shell text of a step's ``run: |`` block."""
    lines = step.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "run: |":
            indent = len(line) - len(line.lstrip()) + 2
            body = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) < indent:
                    break
                body.append(nxt)
            return "\n".join(body)
    return ""


def test_runs_only_by_hand():
    assert block(text(), "on") == ["  workflow_dispatch: {}"]
    for trigger in ("push", "pull_request", "pull_request_target", "schedule", "workflow_run",
                    "workflow_call", "repository_dispatch", "issue_comment"):
        assert not re.search(rf"^\s*{trigger}:", text(), re.M), trigger


def test_read_only_permissions_at_the_top_and_nowhere_else():
    assert block(text(), "permissions") == ["  contents: read"]
    assert code_lines(text()).count("permissions:") == 1
    assert not re.search(r"^\s+permissions:", text(), re.M)
    assert "write" not in "\n".join(code_lines(text())).replace("GITHUB_STEP_SUMMARY", "")


def test_one_native_amd64_job_with_a_timeout():
    lines = code_lines(text())
    assert lines.count("    runs-on: ubuntu-latest") == 1
    assert len(re.findall(r"^\s+runs-on:", text(), re.M)) == 1
    minutes = re.findall(r"^    timeout-minutes: ([0-9]+)$", text(), re.M)
    assert len(minutes) == 1 and 0 < int(minutes[0]) <= 120
    assert "--platform" not in text() and "DOCKER_DEFAULT_PLATFORM" not in text()


def test_actions_are_ci_yml_s_pins_by_full_sha():
    ci = dict(USES_RE.findall(CI.read_text(encoding="utf-8")))
    used = USES_RE.findall(text())
    assert used, "no action is used"
    for action, ref in used:
        assert SHA_RE.match(ref), f"{action}@{ref} is not pinned by a full commit SHA"
        assert ci.get(action) == ref, f"{action}@{ref}: ci.yml pins {ci.get(action)}"
    assert len(re.findall(r"\buses:", text())) == len(used)
    assert "upload-artifact" not in "\n".join(code_lines(text()))


def test_checkout_keeps_no_credential():
    first = steps(text())[0]
    assert "actions/checkout@" in first and "persist-credentials: false" in first


def test_the_secret_reaches_only_the_two_steps_that_need_it_as_bp_git_token():
    assert set(re.findall(r"secrets\.([A-Za-z0-9_]+)", text())) == {"BP_COMPONENT_READ_TOKEN"}
    holders = [s for s in steps(text()) if "secrets." in s or "BP_GIT_TOKEN" in s]
    names = [re.search(r"name: (.+)", s).group(1) for s in holders]
    assert names == ["Require the component read token", "Stage the components at their locked commits"]
    for step in holders:
        env = re.findall(r"^\s+(\S+): \$\{\{ secrets\.BP_COMPONENT_READ_TOKEN \}\}$", step, re.M)
        assert env == ["BP_GIT_TOKEN"], step
    measure = [s for s in steps(text()) if MEASURE_CALL in s]
    assert len(measure) == 1 and "BP_GIT_TOKEN" not in measure[0] and "secrets" not in measure[0]


def test_the_token_is_never_echoed_or_put_on_a_command_line():
    for step in steps(text()):
        script = run_scripts(step)
        assert "${{" not in script, f"an expression is expanded into shell text:\n{script}"
        for line in script.splitlines():
            if "BP_GIT_TOKEN" in line:
                assert line.strip() == 'if [ -z "${BP_GIT_TOKEN}" ]; then', line
    assert "set -x" not in text() and "printenv" not in text() and "env |" not in text()


def test_an_empty_secret_fails_with_one_clear_line_before_any_fetch():
    first_steps = steps(text())
    check = next(i for i, s in enumerate(first_steps) if "Require the component read token" in s)
    stage = next(i for i, s in enumerate(first_steps) if "stage_component.py event-router" in s)
    assert check < stage
    script = run_scripts(first_steps[check])
    errors = [line for line in script.splitlines() if "::error::" in line]
    assert len(errors) == 1 and "BP_COMPONENT_READ_TOKEN" in errors[0]
    assert "exit 1" in script


def test_every_component_the_images_build_from_is_staged():
    """measure.py refuses to start unless every component with a build/components/NAME.files
    listing is staged (check_staged), so the workflow stages each of them, in one step."""
    listed = sorted(p.name.removesuffix(".files")
                    for p in (REPO_ROOT / "build" / "components").glob("*.files"))
    stage = next(s for s in steps(text()) if "Stage the components" in s)
    calls = re.findall(r"^\s*python -I build/stage_component\.py ([a-z0-9-]+)$", run_scripts(stage),
                       re.M)
    assert calls == listed


def test_stages_builds_measures_and_reports_in_order():
    order = ["stage_component.py event-router", "pull postgres qdrant valkey markdown-for-agents",
             "docker compose --env-file dev.env build", MEASURE_CALL,
             "GITHUB_STEP_SUMMARY"]
    joined = "\n".join(steps(text()))
    positions = [joined.index(needle) for needle in order]
    assert positions == sorted(positions)
    report = next(s for s in steps(text()) if "GITHUB_STEP_SUMMARY" in s)
    assert "if: ${{ !cancelled() }}" in report
    script = run_scripts(report)
    assert '"$RUNNER_TEMP/measure.md" >> "$GITHUB_STEP_SUMMARY"' in script
    begin, end = script.index("BEGIN measure.json"), script.index("END measure.json")
    assert begin < script.index('cat "$RUNNER_TEMP/measure.json"') < end


def test_every_built_component_is_staged_before_the_build():
    """Each component with a build/components/NAME.files is in a role image, so the
    measurement stages it at its lock commit before the compose build (Task 2.5 added
    metrics-engine)."""
    names = sorted(p.name.removesuffix(".files")
                   for p in (REPO_ROOT / "build" / "components").glob("*.files"))
    assert "event-router" in names and "metrics-engine" in names
    joined = "\n".join(steps(text()))
    build = joined.index("docker compose --env-file dev.env build")
    for name in names:
        line = f"python -I build/stage_component.py {name}\n"
        assert joined.count(line) == 1, name
        assert joined.index(line) < build, name


def test_outputs_stay_out_of_the_checkout():
    measure = next(s for s in steps(text()) if MEASURE_CALL in s)
    assert '--json "$RUNNER_TEMP/measure.json"' in measure
    assert '--markdown "$RUNNER_TEMP/measure.md"' in measure
