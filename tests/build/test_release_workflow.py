"""The release workflow, `.github/workflows/release.yml`, and Task 8.3's release flow.

docs/plan.md Task 9.1 asks for a workflow on a tag `v*`; the owner's ruling of 2026-11-18 moves
the publishing itself to his Mac. So the workflow calls the same script, build/release.sh, and
in this state it cannot publish. Pinned here as text, as tests/build/test_ci_workflow.py does
for ci.yml (the test venv has no YAML parser):

- it fires only on a tag `v*`, has one job, and that job runs GitHub-hosted only: never on the
  owner's self-hosted runner, whatever a repository variable says;
- its first step fails outside this repository (a tag pushed to a fork), and nothing can skip
  that step or any other: there is no `if` and no `continue-on-error` anywhere;
- it asks for `contents: read` and nothing else, checks out without persisting the token, and
  uses no action but the two ci.yml uses, at the same commits;
- no step can publish: the script is called once, with `all`, without the publish flag and
  without the confirmation; no step pushes, signs, signs a tool in or creates a release;
- Task 8.3: users see only releases, so a push to main runs the tests only. Neither ci.yml nor
  measure.yml calls the release script or anything that publishes.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"

REPO = "BulletproofSoftwareAI/bulletproofsoftware"
CHECKOUT = ["      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4",
            "        with:",
            "          persist-credentials: false"]
GUARD = ["      - name: Refuse to run outside this repository",
         "        run: |",
         f'          test "$GITHUB_REPOSITORY" = "{REPO}"']
CALL = '          sh build/release.sh --version "${GITHUB_REF_NAME#v}" all'

BANNED_KEY = re.compile(r"""(?<![\w.-])(['"]?)(if|continue-on-error)\1\s*:""")
# What a step would need in order to publish, in any spelling the tools accept.
PUBLISHING = re.compile(
    r"--publish|--confirm|docker\s+(push|login)|--push|type=registry|cosign|gh\s+release|"
    r"gh\s+auth|git\s+(push|tag)|packages\s*:|id-token|contents\s*:\s*write|write-all|"
    r"GITHUB_TOKEN|GH_TOKEN|ghcr\.io|BP_COSIGN|COSIGN_", re.I)


def text() -> str:
    return RELEASE.read_text(encoding="utf-8")


def body() -> list[str]:
    """The workflow without its comment lines: comments explain, they do not run."""
    return [ln for ln in text().splitlines() if not ln.lstrip().startswith("#")]


def test_it_fires_only_on_a_version_tag():
    top = re.findall(r"^([^\s#][^:]*):", text(), re.M)
    assert top == ["name", "on", "permissions", "jobs"], top
    assert "\nname: Release\non:\n  push: { tags: ['v*'] }\npermissions:\n" in text()
    for trigger in ("branches", "pull_request", "workflow_run", "workflow_dispatch", "schedule",
                    "workflow_call", "types:"):
        assert trigger not in "\n".join(body()), trigger


def test_it_asks_for_read_only_contents_once_and_nothing_else():
    assert "\n".join(body()).count("permissions") == 1
    assert "\npermissions:\n  contents: read\njobs:\n" in text()


def test_the_one_job_runs_github_hosted_only():
    jobs = re.findall(r"^  ([A-Za-z0-9_-]+):\s*$", text().split("\njobs:\n", 1)[1], re.M)
    assert jobs == ["release"], jobs
    runs_on = [ln for ln in body() if ln.lstrip().startswith("runs-on:")]
    # A literal: no expression, no repository variable, no self-hosted label can reach it.
    assert runs_on == ["    runs-on: ubuntu-latest"], runs_on
    assert "vars." not in "\n".join(body()) and "self-hosted" not in "\n".join(body())


def test_the_first_step_fails_outside_this_repository_and_no_step_can_be_skipped():
    lines = body()
    steps = lines.index("    steps:")
    assert lines[steps + 1:steps + 1 + len(GUARD)] == GUARD
    assert [ln for ln in text().splitlines() if BANNED_KEY.search(ln)] == []


@pytest.mark.parametrize("line", ["    if: false", "      - { name: x, if: false, run: true }",
                                  "        continue-on-error: true", '    "if": false'])
def test_a_skipping_key_would_be_seen(line):
    assert BANNED_KEY.search(line)


def test_checkout_does_not_persist_the_token_and_only_pinned_first_party_actions_run():
    lines = body()
    start = lines.index(CHECKOUT[0])
    assert lines[start:start + len(CHECKOUT)] == CHECKOUT
    uses = [ln.split("uses:", 1)[1].strip() for ln in lines if "uses:" in ln]
    assert uses == ["actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4",
                    "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5"], uses


def test_the_script_is_called_once_with_every_step_and_cannot_publish():
    lines = body()
    assert [ln for ln in lines if "release.sh" in ln] == [CALL]
    assert lines[-1] == CALL
    assert [ln for ln in lines if PUBLISHING.search(ln)] == []


@pytest.mark.parametrize("line", [
    '          sh build/release.sh --version 1.2.3 --publish --confirm-publish v1.2.3 all',
    "          docker push ghcr.io/x/y:1", "          docker  login ghcr.io",
    "          docker buildx bake --push", "          cosign sign x", "          gh release create v1",
    "  packages: write", "      id-token: write", "  contents: write", "permissions: write-all",
    "          GH_TOKEN: ${{ secrets.X }}", "          git push origin v1.2.3", "          git tag v1",
])
def test_a_publishing_line_would_be_seen(line):
    assert PUBLISHING.search(line)


def test_secrets_reach_a_step_only_as_environment_and_only_these_two():
    lines = body()
    named = re.findall(r"secrets\.([A-Za-z0-9_]+)", "\n".join(lines))
    assert named == ["BP_SCRUB_PATTERNS", "BP_COMPONENT_READ_TOKEN"], named
    for ln in lines:
        if "secrets." in ln:
            # `NAME: ${{ secrets.X }}` under an env: key; never inside a run: script.
            assert re.fullmatch(r"          [A-Z_]+: \$\{\{ secrets\.[A-Z_]+ \}\}", ln), ln
    # The patterns go to a file outside the checkout; the script is given the path, not the text.
    assert '          printf \'%s\\n\' "$PATTERNS_TEXT" > "$RUNNER_TEMP/personal-data-patterns"' in lines
    assert "          BP_SCRUB_PATTERNS: ${{ runner.temp }}/personal-data-patterns" in lines
    assert "set -x" not in text() and "echo" not in "\n".join(lines)


@pytest.mark.parametrize("name", ["ci.yml", "measure.yml"])
def test_a_push_to_main_runs_the_tests_only(name):
    """Task 8.3: users see only releases. No other workflow builds a release or publishes."""
    lines = [ln for ln in (WORKFLOWS / name).read_text(encoding="utf-8").splitlines()
             if not ln.lstrip().startswith("#")]
    assert [ln for ln in lines if "release.sh" in ln or PUBLISHING.search(ln)] == []
    assert "tags" not in "\n".join(lines)


def test_no_other_workflow_exists():
    """amd64-suite.yml signs in to ghcr.io read-only, so it is not in the list above; its own
    pins, tests/build/test_amd64_suite_workflow.py, show it cannot publish."""
    assert sorted(p.name for p in WORKFLOWS.iterdir()) == [
        "amd64-suite.yml", "ci.yml", "measure.yml", "release.yml"]
