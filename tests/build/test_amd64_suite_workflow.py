""".github/workflows/amd64-suite.yml: the container suite on a GitHub-hosted amd64 runner.

docs/release.md ("After the script", step 1) asks for the tests/container suite on amd64 against
the images a release pushed, before "Publish release"; the owner chose a GitHub-hosted runner
for it (2026-11-27). Pinned here as text, as tests/build/test_measure_workflow.py does for
measure.yml (the test venv has no YAML parser):

- it runs by hand only, on one GitHub-hosted amd64 job, with a read-only job token;
- it cannot publish: nothing is pushed, tagged, signed or released, and the one registry
  sign-in reads a read-only key from stdin and is undone at the end;
- each secret reaches only the step that needs it, as an environment variable, and no input
  or expression is expanded into shell text; both secrets are optional (the component repos
  and the images are public), and without one its step says so and goes on anonymously;
- the lock step accepts only the release script's own images.lock header and gives the
  checkout a 40-hex commit (it is run here, in sh, on good and bad input);
- the release images are the lock's, checked by build/check_images_lock.py before anything
  reads the lock as shell assignments, and the suite is the release script's: the container
  tests but the signin tests.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SUITE = WORKFLOWS / "amd64-suite.yml"
CI = WORKFLOWS / "ci.yml"
USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+?)@(\S+)(?:\s+#.*)?$", re.M)
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
STEP_INDENT = "      - "
COMMIT = "2828eeab6d6cac5a59af48414e81b9041b93be01"
# build/release.sh write_lock's first line, with this version and commit put in: if that line
# changes, test_the_header_is_release_sh_s fails here instead of every real lock failing.
WRITE_LOCK_HEADER = '"# images.lock of bulletproofsoftware v$version (commit $commit)."'
HEADER = WRITE_LOCK_HEADER.strip('"').replace("$version", "1.0.0").replace("$commit", COMMIT)


def text() -> str:
    return SUITE.read_text(encoding="utf-8")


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


def named(name: str) -> str:
    matches = [s for s in steps(text()) if re.search(rf"name: {re.escape(name)}$", s, re.M)]
    assert len(matches) == 1, name
    return matches[0]


def run_scripts(step: str) -> str:
    """The shell text of a step's ``run: |`` block (comment lines are already gone)."""
    lines = step.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "run: |":
            indent = len(line) - len(line.lstrip()) + 2
            body = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) < indent:
                    break
                body.append(nxt[indent:] if len(nxt) >= indent else "")
            return "\n".join(body)
    return ""


def condition(step: str) -> str | None:
    found = re.findall(r"^        if: (.+)$", step, re.M)
    assert len(found) <= 1
    return found[0] if found else None


def test_runs_only_by_hand_with_two_inputs():
    on = block(text(), "on")
    assert on[0] == "  workflow_dispatch:" and on[1] == "    inputs:"
    assert re.findall(r"^      ([a-z_]+):$", "\n".join(on), re.M) == ["images", "images_lock"]
    assert "        options: [release, build]" in on and "        default: release" in on
    for trigger in ("push", "pull_request", "pull_request_target", "schedule", "workflow_run",
                    "workflow_call", "repository_dispatch", "issue_comment"):
        assert not re.search(rf"^\s*{trigger}:", text(), re.M), trigger


def test_read_only_permissions_at_the_top_and_nowhere_else():
    assert block(text(), "permissions") == ["  contents: read"]
    assert code_lines(text()).count("permissions:") == 1
    assert not re.search(r"^\s+permissions:", text(), re.M)
    assert "write" not in "\n".join(code_lines(text())).replace("GITHUB_STEP_SUMMARY", "")


def test_one_hosted_amd64_job_with_a_timeout():
    lines = code_lines(text())
    assert lines.count("    runs-on: ubuntu-latest") == 1
    assert len(re.findall(r"^\s+runs-on:", text(), re.M)) == 1
    assert "vars." not in text(), "a repository variable could move the job to another runner"
    minutes = re.findall(r"^    timeout-minutes: ([0-9]+)$", text(), re.M)
    assert len(minutes) == 1 and 0 < int(minutes[0]) <= 360
    assert "--platform" not in text() and "DOCKER_DEFAULT_PLATFORM" not in text()
    first = run_scripts(steps(text())[0])
    assert first.splitlines() == ['test "$GITHUB_REPOSITORY" = "BulletproofSoftwareAI/bulletproofsoftware"',
                                  'test "$(uname -m)" = x86_64']
    assert condition(steps(text())[0]) is None


def test_actions_are_ci_yml_s_pins_by_full_sha():
    ci = dict(USES_RE.findall(CI.read_text(encoding="utf-8")))
    used = USES_RE.findall(text())
    assert sorted(a for a, _ in used) == ["actions/checkout", "actions/setup-python"]
    for action, ref in used:
        assert SHA_RE.match(ref), f"{action}@{ref} is not pinned by a full commit SHA"
        assert ci.get(action) == ref, f"{action}@{ref}: ci.yml pins {ci.get(action)}"
    assert len(re.findall(r"\buses:", text())) == len(used)


def test_checkout_keeps_no_credential_and_takes_only_the_checked_commit():
    checkout = next(s for s in steps(text()) if "actions/checkout@" in s)
    assert "persist-credentials: false" in checkout and "fetch-depth: 0" in checkout
    assert re.findall(r"^\s+ref: (.+)$", checkout, re.M) == ["${{ steps.lock.outputs.commit }}"]
    order = [i for i, s in enumerate(steps(text())) if "id: lock" in s or "actions/checkout@" in s]
    assert len(order) == 2 and "id: lock" in steps(text())[order[0]]
    ancestor = named("The commit tested is a commit of main")
    assert "git merge-base --is-ancestor HEAD origin/main" in run_scripts(ancestor)
    assert condition(ancestor) is None, "both modes test a commit of main"


def test_it_cannot_publish():
    code = "\n".join(code_lines(text()))
    for banned in (r"docker\s+push", r"--push", r"type=registry", r"cosign", r"gh\s+release",
                   r"gh\s+auth", r"git\s+(push|tag)", r"packages\s*:", r"id-token",
                   r"write-all", r"GITHUB_TOKEN", r"GH_TOKEN", r"build/release\.sh",
                   r"buildx\s+bake", r"BP_COSIGN", r"--publish", r"--confirm"):
        assert not re.search(banned, code, re.I), banned
    logins = [s for s in steps(text()) if "docker login" in s]
    assert len(logins) == 1
    login = run_scripts(logins[0]).splitlines()[-1]
    assert login == ('printf \'%s\' "${BP_PACKAGES_READ_TOKEN}" | '
                     'docker login ghcr.io -u bulletproofsoftware-ai --password-stdin')
    logout = named("Sign out of ghcr.io")
    assert condition(logout) == "always() && steps.lock.outputs.mode == 'release'"
    assert run_scripts(logout).strip() == "docker logout ghcr.io"
    assert steps(text())[-1] == logout


def test_each_secret_reaches_only_its_one_step_as_an_environment_variable():
    assert set(re.findall(r"secrets\.([A-Za-z0-9_]+)", text())) == {
        "BP_COMPONENT_READ_TOKEN", "BP_PACKAGES_READ_TOKEN"}
    want = {"BP_COMPONENT_READ_TOKEN": ("Stage the components at their locked commits", "BP_GIT_TOKEN",
                                        None),
            "BP_PACKAGES_READ_TOKEN": ("Sign in to ghcr.io, read-only", "BP_PACKAGES_READ_TOKEN",
                                       "steps.lock.outputs.mode == 'release'")}
    for secret, (name, var, when) in want.items():
        holders = [s for s in steps(text()) if f"secrets.{secret}" in s or var in s]
        assert [re.search(r"name: (.+)", s).group(1) for s in holders] == [name], secret
        env = re.findall(rf"^\s+(\S+): \$\{{\{{ secrets\.{secret} \}}\}}$", holders[0], re.M)
        assert env == [var]
        assert condition(holders[0]) == when


def test_no_expression_is_expanded_into_shell_text_and_no_secret_is_echoed():
    for step in steps(text()):
        script = run_scripts(step)
        assert "${{" not in script, f"an expression is expanded into shell text:\n{script}"
        for line in script.splitlines():
            for var in ("BP_GIT_TOKEN", "BP_PACKAGES_READ_TOKEN"):
                if re.search(rf"\$\{{?{var}\b", line):
                    assert line.strip() in (f'if [ -z "${{{var}}}" ]; then',
                                            f'printf \'%s\' "${{{var}}}" | docker login ghcr.io '
                                            f'-u bulletproofsoftware-ai --password-stdin'), line
    assert "set -x" not in text() and "printenv" not in text() and "env |" not in text()
    # The two inputs are read once each, into the lock step's environment, and nowhere else.
    assert text().count("inputs.") == 2
    lock = named("Read the images to test")
    assert "          IMAGES: ${{ inputs.images }}" in lock.splitlines()
    assert "          LOCK_TEXT: ${{ inputs.images_lock }}" in lock.splitlines()


def test_both_secrets_are_optional_and_their_absence_is_said_in_one_line():
    """The component repos and the ghcr.io images are public (2026-11-28): without the
    component token the components are cloned anonymously (an empty BP_GIT_TOKEN is no token
    to build/stage_component.py), and without the packages key there is no sign-in."""
    stage = run_scripts(named("Stage the components at their locked commits")).splitlines()
    assert stage[0] == 'if [ -z "${BP_GIT_TOKEN}" ]; then'
    assert "::notice::" in stage[1] and "BP_COMPONENT_READ_TOKEN" in stage[1]
    assert stage[2] == "fi" and "exit" not in "\n".join(stage)
    login = run_scripts(named("Sign in to ghcr.io, read-only")).splitlines()
    assert login[0] == 'if [ -z "${BP_PACKAGES_READ_TOKEN}" ]; then'
    assert "::notice::" in login[1] and "BP_PACKAGES_READ_TOKEN" in login[1]
    assert login[2].strip() == "exit 0" and login[3] == "fi" and len(login) == 5
    assert "::error::" not in "\n".join(stage + login)


@pytest.mark.parametrize("token, logged_in", [("", False), ("k3y", True)])
def test_the_sign_in_step_skips_docker_login_without_a_key(tmp_path, token, logged_in):
    """Run the sign-in step's shell text in sh with a stand-in docker that records its call."""
    fake = tmp_path / "bin"
    fake.mkdir()
    calls = tmp_path / "calls"
    (fake / "docker").write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{calls}"\ncat >/dev/null\n')
    (fake / "docker").chmod(0o755)
    env = {"PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}",
           "BP_PACKAGES_READ_TOKEN": token}
    proc = subprocess.run(["sh", "-eu", "-c", run_scripts(named("Sign in to ghcr.io, read-only"))],
                          env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    recorded = calls.read_text(encoding="utf-8") if calls.exists() else ""
    assert recorded == ("login ghcr.io -u bulletproofsoftware-ai --password-stdin\n" if logged_in
                        else "")
    assert ("::notice::" in proc.stdout) is not logged_in


def test_both_modes_stage_every_listed_component_and_build_mode_builds_once():
    """Both modes stage, as build/release.sh does before its tests step: the suite's
    test_build_refuses_unknown_arch builds every role with the staged components."""
    assert condition(named("Stage the components at their locked commits")) is None
    stage = run_scripts(named("Stage the components at their locked commits"))
    assert "for f in build/components/*.files; do" in stage
    assert 'python -I build/stage_component.py "$name"' in stage
    assert list((REPO_ROOT / "build" / "components").glob("*.files")), "no component is listed"
    build = run_scripts(named("Build the stack"))
    assert build.splitlines() == ["docker compose --env-file dev.env pull postgres qdrant valkey "
                                  "markdown-for-agents",
                                  "docker compose --env-file dev.env build"]
    assert condition(named("Build the stack")) == "steps.lock.outputs.mode == 'build'"


def test_release_mode_checks_the_lock_before_it_is_read_as_assignments():
    names = [re.search(r"name: (.+)", s).group(1) if re.search(r"name: (.+)", s) else s.split()[2]
             for s in steps(text())]
    check = names.index("The images.lock names every own image by digest")
    pull = names.index("Pull the release images and the stores")
    suite = names.index("Container suite (all but the signin tests), natively")
    assert check < pull < suite
    assert run_scripts(steps(text())[check]).strip() == 'python3 -I build/check_images_lock.py "$LOCK"'
    assert run_scripts(steps(text())[pull]).strip() == 'docker compose --env-file "$LOCK" pull'
    for i in (check, pull):
        assert condition(steps(text())[i]) == "steps.lock.outputs.mode == 'release'"
    script = run_scripts(steps(text())[suite])
    assert condition(steps(text())[suite]) is None
    assert script.index("set -a") < script.index('. "$LOCK"') < script.index("set +a")
    assert 'export BP_BUSYBOX_IMAGE="$BP_INIT_IMAGE"' in script
    assert 'export BP_VERSION="$VERSION"' in script


def test_the_browser_tests_image_is_pulled_by_the_test_s_own_digest_before_the_suite(tmp_path):
    """test_browser.py runs its Playwright image with --pull never; the hosted run 46154179492
    failed its three tests with "No such image". The step reads the pin from that file."""
    name = "Pull the browser tests' Playwright image, by its digest"
    step = named(name)
    assert condition(step) is None, "both modes run the browser tests"
    names = [re.search(r"name: (.+)", s).group(1) if re.search(r"name: (.+)", s) else ""
             for s in steps(text())]
    assert names.index(name) < names.index("Container suite (all but the signin tests), natively")
    script = run_scripts(step).splitlines()
    assert script[1:] == ['test -n "$image"', 'docker pull "$image"']
    browser = (REPO_ROOT / "tests" / "container" / "test_browser.py").read_text(encoding="utf-8")
    pin = re.search(r'^PLAYWRIGHT_IMAGE = "([^"]+)"$', browser, re.M).group(1)
    got = subprocess.run(["sh", "-c", script[0] + '\nprintf "%s" "$image"'], cwd=REPO_ROOT,
                         capture_output=True, text=True, check=True).stdout
    assert got == pin and re.search(r"@sha256:[0-9a-f]{64}$", got)
    # A pin that is not by digest is not pulled: the step stops at `test -n`.
    fake = tmp_path / "tests" / "container"
    fake.mkdir(parents=True)
    (fake / "test_browser.py").write_text(browser.replace(pin, pin.split("@")[0]), encoding="utf-8")
    got = subprocess.run(["sh", "-c", script[0] + '\nprintf "%s" "$image"'], cwd=tmp_path,
                         capture_output=True, text=True, check=True).stdout
    assert got == ""


def test_the_suite_is_the_release_script_s_and_its_result_is_the_job_s():
    script = run_scripts(named("Container suite (all but the signin tests), natively"))
    release = (REPO_ROOT / "build" / "release.sh").read_text(encoding="utf-8")
    assert '-m "container and not signin"' in release
    assert ('python -m pytest -q -m "container and not signin" tests/container -p no:cacheprovider \\\n'
            '  --deselect tests/container/test_images.py::test_build_refuses_unknown_arch \\\n'
            '  > "$RUNNER_TEMP/suite.out" 2>&1 || rc=$?') in script
    assert "rc=0" in script and "|| rc=$?" in script and script.rstrip().endswith('exit "$rc"')
    assert ">> \"$GITHUB_STEP_SUMMARY\"" in script
    assert 'cat "$RUNNER_TEMP/suite.out"' in script.splitlines() and "tail -n 6" not in script
    assert "PYTHONDONTWRITEBYTECODE: '1'" in named("Container suite (all but the signin tests), natively")


def lock_step(tmp_path: Path, images: str, lock_text: str) -> tuple[int, str, dict[str, str]]:
    """Run the lock step's shell text in sh, as the runner would, with its two inputs."""
    script = run_scripts(named("Read the images to test"))
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "RUNNER_TEMP": str(tmp_path),
           "GITHUB_OUTPUT": str(out), "IMAGES": images, "LOCK_TEXT": lock_text}
    proc = subprocess.run(["sh", "-eu", "-c", script], env=env, capture_output=True, text=True,
                          check=False)
    pairs = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
    return proc.returncode, proc.stdout + proc.stderr, pairs


def test_lock_step_reads_version_and_commit_from_the_release_header(tmp_path):
    lock = HEADER + "\n# Install: docker compose --env-file images.lock up -d\nBP_INIT_IMAGE=x\n"
    rc, out, got = lock_step(tmp_path, "release", lock)
    assert rc == 0, out
    assert got == {"mode": "release", "version": "1.0.0", "commit": COMMIT,
                   "lock": str(tmp_path / "images.lock")}
    assert (tmp_path / "images.lock").read_text(encoding="utf-8") == lock + "\n"


def test_lock_step_build_mode_takes_no_lock(tmp_path):
    rc, out, got = lock_step(tmp_path, "build", "")
    assert rc == 0, out
    assert got == {"mode": "build", "commit": ""}
    rc, out, got = lock_step(tmp_path, "build", HEADER)
    assert rc == 1 and "images_lock must be empty" in out and "mode" not in got


@pytest.mark.parametrize("lock_text", [
    "",
    "BP_INIT_IMAGE=x",
    HEADER.replace(COMMIT, COMMIT[:39]),
    HEADER.replace(COMMIT, COMMIT.upper()),
    HEADER.replace("v1.0.0", "v1.0"),
    HEADER.replace("v1.0.0", "1.0.0"),
    HEADER[:-1],
    HEADER + " extra",
    " " + HEADER,
    HEADER.replace(COMMIT, COMMIT[:-1] + "'"),
    HEADER.replace(COMMIT, "main" + COMMIT[4:]),
    "\n" + HEADER,
    HEADER + "\nBP_INIT_IMAGE=x\x1c#;id",
    HEADER + "\nBP_INIT_IMAGE=x\x85",
    HEADER + "\r\nBP_INIT_IMAGE=x",
    HEADER + "\nBP_INIT_IMAGE=x\t",
    HEADER + "\nBP_INIT_IMAGE=\u00e9",
    HEADER + "\nBP_INIT_IMAGE=x\x0b",
])
def test_lock_step_refuses_anything_but_the_release_header(tmp_path, lock_text):
    rc, out, got = lock_step(tmp_path, "release", lock_text)
    assert rc == 1, out
    assert "::error::" in out and got == {}


def test_lock_step_refuses_an_unknown_mode(tmp_path):
    rc, out, got = lock_step(tmp_path, "publish", HEADER)
    assert rc == 1 and "images must be release or build" in out and got == {}


def test_the_header_is_release_sh_s():
    release = (REPO_ROOT / "build" / "release.sh").read_text(encoding="utf-8")
    assert f'printf \'%s\\n\' {WRITE_LOCK_HEADER} \\' in release


def test_every_run_is_a_block():
    """A one-line `run:` would escape the checks above, which read `run: |` blocks only."""
    runs = re.findall(r"^\s+(?:-\s+)?run:(.*)$", text(), re.M)
    assert not re.search(r"^\s+-\s+run:", text(), re.M), "every step starts with its name"
    assert runs and all(r == " |" for r in runs), runs


def test_the_arm64_emulator_is_registered_only_after_the_native_suite_for_one_test():
    """Review amd64-r2narrow finding 1: with the emulator registered, any arm64 image or
    binary would run under qemu, so the suite runs first, natively, and refuses a runner that
    already has the emulator; only the arm64 build test runs after it is registered."""
    step = named("Register the arm64 emulator (test_build_refuses_unknown_arch builds for arm64)")
    assert condition(step) is None
    assert run_scripts(step).strip() == (
        "docker run --privileged --rm tonistiigi/binfmt@sha256:"
        "400a4873b838d1b89194d982c45e5fb3cda4593fbfd7e08a02e76b03b21166f0 --install arm64")
    names = [re.search(r"name: (.+)", s).group(1) if re.search(r"name: (.+)", s) else ""
             for s in steps(text())]
    native = names.index("Container suite (all but the signin tests), natively")
    emulator = names.index("Register the arm64 emulator (test_build_refuses_unknown_arch builds for arm64)")
    arm64 = names.index("The arm64 build test, under the emulator")
    assert native + 1 == emulator and emulator + 1 == arm64 and names[arm64 + 1] == "Sign out of ghcr.io"
    assert text().count("tonistiigi/binfmt@") == 1 and text().count("--privileged") == 1
    guard = run_scripts(steps(text())[native])
    assert guard.index("for h in /proc/sys/fs/binfmt_misc/*; do") < guard.index("python -m pytest")
    last = run_scripts(steps(text())[arm64])
    assert last.rstrip().endswith('python -m pytest -q -m "container and not signin" -p no:cacheprovider \\\n'
                                  '  tests/container/test_images.py::test_build_refuses_unknown_arch')
    assert condition(steps(text())[arm64]) is None


def test_lock_step_refuses_a_lock_character_the_shell_and_python_split_differently(tmp_path):
    """Review amd64-r1 finding 1: \\x1c is a line break to Python's splitlines() (the lock
    checker) and an ordinary byte to the shell that reads the lock."""
    rc, out, got = lock_step(tmp_path, "release", HEADER + "\nBP_INIT_IMAGE=x\x1c#;id")
    assert rc == 1 and "only printable ASCII" in out and got == {}


def binfmt_guard(tmp_path: Path, entries: dict[str, str]) -> subprocess.CompletedProcess:
    """Run the native step's binfmt loop in sh against a fake binfmt_misc folder."""
    script = run_scripts(named("Container suite (all but the signin tests), natively"))
    start = script.index("for h in /proc/sys/fs/binfmt_misc/*; do")
    loop = script[start:script.index("done", start) + len("done")]
    fake = tmp_path / "binfmt_misc"
    fake.mkdir()
    for name, body in entries.items():
        (fake / name).write_text(body, encoding="utf-8")
    loop = loop.replace("/proc/sys/fs/binfmt_misc/*", f"{fake}/*")
    return subprocess.run(["sh", "-eu", "-c", loop], capture_output=True, text=True, check=False,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})


ELF_HANDLER = "enabled\ninterpreter /usr/bin/qemu-x\nflags: F\noffset 0\nmagic 7f454c460201010000\n"


@pytest.mark.parametrize("entries", [
    {},
    {"register": "", "status": "enabled\n"},
    {"python3.12": "enabled\ninterpreter /usr/bin/python3.12\nflags:\noffset 0\nmagic cb0d0d0a\n"},
    {"qemu-aarch64": ELF_HANDLER.replace("enabled", "disabled", 1)},
])
def test_binfmt_guard_lets_a_native_runner_through(tmp_path, entries):
    proc = binfmt_guard(tmp_path, entries)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("name", ["qemu-aarch64", "qemu-riscv64", "box64", "custom"])
def test_binfmt_guard_refuses_any_enabled_elf_handler(tmp_path, name):
    proc = binfmt_guard(tmp_path, {"status": "enabled\n", name: ELF_HANDLER})
    assert proc.returncode == 1
    assert f"The binfmt handler {name} runs other platforms' programs" in proc.stdout
