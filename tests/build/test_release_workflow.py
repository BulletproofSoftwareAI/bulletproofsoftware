"""The release workflow, `.github/workflows/release.yml`, and Task 8.3's release flow.

docs/plan.md Task 9.1 asks for a workflow on a tag `v*`; the owner's ruling of 2026-11-18 moves
the publishing itself to his Mac. So the workflow calls the same script, build/release.sh, and
in this state it cannot publish. Pinned here as text, as tests/build/test_ci_workflow.py does
for ci.yml (the test venv has no YAML parser):

- it fires on a tag `v*`, or by hand with one input, `ref`, a tag v<X.Y.Z> (a re-run of a tag's
  run uses that tag's workflow file, so a fixed workflow re-checks an old tag this way); the
  input reaches only the tag step, as an environment variable, which accepts exactly vX.Y.Z;
  the checkout is that tag (never a branch of the same name), and its commit must be on main;
- it has one job, and that job runs GitHub-hosted only: never on the owner's self-hosted
  runner, whatever a repository variable says;
- its first step fails outside this repository (a tag pushed to a fork), and nothing can skip
  that step or any other: there is no `if` and no `continue-on-error` anywhere;
- it asks for `contents: read` and nothing else, checks out without persisting the token, and
  uses no action but the two ci.yml uses, at the same commits, and docker/setup-qemu-action by
  commit with amd64-suite.yml's tonistiigi/binfmt digest;
- the tools the hosted image lacks (trivy, gitleaks, syft, cosign) are downloaded from their
  GitHub releases at exact versions at or above the script's minimums, each checked against a
  pinned SHA-256 before it is installed; cosign is only ever asked for its version;
- no step can publish: the script is called once, with `all`, without the publish flag and
  without the confirmation; no step pushes, signs, signs a tool in or creates a release;
- Task 8.3: users see only releases, so a push to main runs the tests only. Neither ci.yml nor
  measure.yml calls the release script or anything that publishes.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"

REPO = "BulletproofSoftwareAI/bulletproofsoftware"
CHECKOUT = ["      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4",
            "        with:",
            "          persist-credentials: false",
            "          ref: refs/tags/${{ steps.tag.outputs.tag }}"]
GUARD = ["      - name: Refuse to run outside this repository",
         "        run: |",
         f'          test "$GITHUB_REPOSITORY" = "{REPO}"']
# Every step but the three that read the personal-data patterns or need their check, which by
# the owner's ruling of 2026-11-28 ("Keep it off GitHub") run only on his Mac.
HOSTED_STEPS = "preflight components build export risk gitleaks placeholders sbom licences tests guard"
CALL = f'          sh build/release.sh --version "$VERSION" {HOSTED_STEPS}'
QEMU = "docker/setup-qemu-action@99012661954931238ded8c8b007157a8430204e1 # v4.4.0"
BINFMT = "tonistiigi/binfmt@sha256:400a4873b838d1b89194d982c45e5fb3cda4593fbfd7e08a02e76b03b21166f0"

BANNED_KEY = re.compile(r"""(?<![\w.-])(['"]?)(if|continue-on-error)\1\s*:""")
# What a step would need in order to publish, in any spelling the tools accept.
PUBLISHING = re.compile(
    r"--publish|--confirm|docker\s+(push|login)|--push|type=registry|cosign|gh\s+release|"
    r"gh\s+auth|git\s+(push|tag)|packages\s*:|id-token|contents\s*:\s*write|write-all|"
    r"GITHUB_TOKEN|GH_TOKEN|ghcr\.io|BP_COSIGN|COSIGN_", re.I)
# The only lines that may name cosign: the preflight asks for it, so it is downloaded, checked,
# installed and asked for its version, and nothing else.
COSIGN_LINES = [
    "          fetch cosign https://github.com/sigstore/cosign/releases/download/v3.1.4/"
    "cosign-linux-amd64 424e2c97d0b45fd7a6b608a87f090f35633f4c23ece5f092d48bba11aaf4bbfa",
    '          install -m 0755 "$dl/cosign" "$bin/cosign"',
    '          "$bin/cosign" version',
    "      - name: Install trivy, gitleaks, syft and cosign, each checked by SHA-256",
]
# tool: (release URL, the version in it, release.sh's minimum variable)
TOOLS = {
    "trivy": ("https://github.com/aquasecurity/trivy/releases/download/v{v}/trivy_{v}_Linux-64bit.tar.gz",
              "MIN_TRIVY"),
    "gitleaks": ("https://github.com/gitleaks/gitleaks/releases/download/v{v}/gitleaks_{v}_linux_x64.tar.gz",
                 "MIN_GITLEAKS"),
    "syft": ("https://github.com/anchore/syft/releases/download/v{v}/syft_{v}_linux_amd64.tar.gz",
             "MIN_SYFT"),
    "cosign": ("https://github.com/sigstore/cosign/releases/download/v{v}/cosign-linux-amd64",
               "MIN_COSIGN"),
}


def text() -> str:
    return RELEASE.read_text(encoding="utf-8")


def body() -> list[str]:
    """The workflow without its comment lines: comments explain, they do not run."""
    return [ln for ln in text().splitlines() if not ln.lstrip().startswith("#")]


def steps() -> list[str]:
    lines = body()
    start = lines.index("    steps:") + 1
    found: list[list[str]] = []
    for line in lines[start:]:
        if line.startswith("      - "):
            found.append([line])
        elif found:
            found[-1].append(line)
    return ["\n".join(s) for s in found]


def named(name: str) -> str:
    matches = [s for s in steps() if re.search(rf"name: {re.escape(name)}$", s, re.M)]
    assert len(matches) == 1, name
    return matches[0]


def run_script(step: str) -> str:
    """The shell text of a step's ``run: |`` block, as the runner would hand it to bash."""
    lines = step.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "run: |":
            indent = len(line) - len(line.lstrip()) + 2
            out = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) < indent:
                    break
                out.append(nxt[indent:] if len(nxt) >= indent else "")
            return "\n".join(out)
    return ""


def test_it_fires_on_a_version_tag_or_by_hand_with_one_tag_input():
    top = re.findall(r"^([^\s#][^:]*):", text(), re.M)
    assert top == ["name", "on", "permissions", "jobs"], top
    on = text().split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
    assert [ln for ln in on.splitlines() if not ln.lstrip().startswith("#")] == [
        "  push: { tags: ['v*'] }",
        "  workflow_dispatch:",
        "    inputs:",
        "      ref:",
        '        description: "The release tag to re-check: v<X.Y.Z>, a tag whose commit is on main."',
        "        type: string",
        "        default: v1.0.0",
    ]
    for trigger in ("branches", "pull_request", "workflow_run", "schedule", "workflow_call",
                    "repository_dispatch", "types:"):
        assert trigger not in "\n".join(body()), trigger


def test_the_input_reaches_only_the_tag_step_and_no_expression_reaches_shell_text():
    assert text().count("inputs.") == 1
    tag = named("The tag to check")
    assert "          INPUT_REF: ${{ inputs.ref }}" in tag.splitlines()
    assert "          EVENT: ${{ github.event_name }}" in tag.splitlines()
    for step in steps():
        assert "${{" not in run_script(step), step
    runs = re.findall(r"^\s+(?:-\s+)?run:(.*)$", text(), re.M)
    assert runs and all(r == " |" for r in runs), "every run is a block the checks above read"


def tag_step(tmp_path: Path, event: str, ref: str, ref_name: str = "") -> tuple[int, str, dict]:
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_OUTPUT": str(out),
           "EVENT": event, "INPUT_REF": ref, "GITHUB_REF_NAME": ref_name}
    proc = subprocess.run(["bash", "-e", "-c", run_script(named("The tag to check"))], env=env,
                          capture_output=True, text=True, check=False)
    pairs = dict(ln.split("=", 1) for ln in out.read_text(encoding="utf-8").splitlines())
    return proc.returncode, proc.stdout + proc.stderr, pairs


@pytest.mark.parametrize("event, ref, ref_name, tag", [
    ("workflow_dispatch", "v1.0.0", "ci/some-branch", "v1.0.0"),
    ("workflow_dispatch", "v10.20.30", "main", "v10.20.30"),
    ("push", "", "v1.2.3", "v1.2.3"),
    ("push", "v9.9.9", "v1.2.3", "v1.2.3"),
])
def test_the_tag_step_names_the_tag_and_version(tmp_path, event, ref, ref_name, tag):
    rc, out, got = tag_step(tmp_path, event, ref, ref_name)
    assert rc == 0, out
    assert got == {"tag": tag, "version": tag[1:]}


@pytest.mark.parametrize("event, ref, ref_name", [
    ("workflow_dispatch", "", "main"),
    ("workflow_dispatch", "1.0.0", "main"),
    ("workflow_dispatch", "v1.0", "main"),
    ("workflow_dispatch", "v01.0.0", "main"),
    ("workflow_dispatch", "main", "main"),
    ("workflow_dispatch", "v1.0.0\nv2.0.0", "main"),
    ("workflow_dispatch", "v1.0.0\n", "main"),
    ("workflow_dispatch", "v1.0.0 ", "main"),
    ("workflow_dispatch", "v1.0.0-rc1", "main"),
    ("workflow_dispatch", "refs/tags/v1.0.0", "main"),
    ("workflow_dispatch", "v1.0.0;id", "main"),
    ("workflow_dispatch", "vv1.0.0", "main"),
    ("push", "v1.0.0", "vnext"),
    ("schedule", "v1.0.0", "v1.0.0"),
])
def test_the_tag_step_refuses_anything_but_a_release_tag(tmp_path, event, ref, ref_name):
    rc, out, got = tag_step(tmp_path, event, ref, ref_name)
    assert rc == 1, out
    assert "::error::" in out and got == {}


def test_the_checkout_is_the_tag_and_its_commit_must_be_on_main():
    lines = body()
    names = [re.search(r"name: (.+)", s).group(1) if "name:" in s.splitlines()[0] else s
             for s in steps()]
    tag = names.index("The tag to check")
    checkout = next(i for i, s in enumerate(steps()) if "actions/checkout@" in s)
    on_main = names.index("The tag's commit is a commit of main")
    assert tag < checkout < on_main
    assert "          fetch-depth: 0" in steps()[checkout].splitlines()
    assert run_script(steps()[on_main]).splitlines() == [
        'test "$(git rev-parse HEAD)" = "$(git rev-parse --verify "refs/tags/$TAG^{commit}")"',
        "git merge-base --is-ancestor HEAD refs/remotes/origin/main",
        "git log -1 --format='checking %H'"]
    assert "          TAG: ${{ steps.tag.outputs.tag }}" in steps()[on_main].splitlines()
    # The input `ref` aside, the checkout's is the one `ref:` key.
    assert [ln for ln in lines if re.match(r"\s+ref:", ln)] == ["      ref:", CHECKOUT[3]]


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
    minutes = re.findall(r"^    timeout-minutes: ([0-9]+)$", text(), re.M)
    assert len(minutes) == 1 and 0 < int(minutes[0]) <= 360, "a hosted job ends at 360 minutes"


def test_the_first_step_fails_outside_this_repository_and_no_step_can_be_skipped():
    lines = body()
    steps_at = lines.index("    steps:")
    assert lines[steps_at + 1:steps_at + 1 + len(GUARD)] == GUARD
    assert [ln for ln in text().splitlines() if BANNED_KEY.search(ln)] == []


@pytest.mark.parametrize("line", ["    if: false", "      - { name: x, if: false, run: true }",
                                  "        continue-on-error: true", '    "if": false'])
def test_a_skipping_key_would_be_seen(line):
    assert BANNED_KEY.search(line)


def test_checkout_does_not_persist_the_token_and_only_pinned_actions_run():
    lines = body()
    start = lines.index(CHECKOUT[0])
    assert lines[start:start + len(CHECKOUT)] == CHECKOUT
    uses = [ln.split("uses:", 1)[1].strip() for ln in lines if "uses:" in ln]
    assert uses == ["actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4",
                    "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5",
                    QEMU], uses


def test_the_arm64_emulator_comes_from_the_pinned_binfmt_image_only():
    qemu = named("Register the arm64 emulator, for the arm64 half of the build")
    assert qemu.splitlines()[1:] == [
        f"        uses: {QEMU}",
        "        with:",
        f"          image: {BINFMT}",
        "          platforms: arm64",
        "          cache-image: 'false'"]
    # The same binfmt image, by the same digest, as the amd64 suite's.
    assert BINFMT in (WORKFLOWS / "amd64-suite.yml").read_text(encoding="utf-8")
    assert "--privileged" not in text()


def _version(text_: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text_.split("."))


def test_each_tool_is_an_exact_release_checked_by_sha256_and_meets_the_minimum():
    install = run_script(named("Install trivy, gitleaks, syft and cosign, each checked by SHA-256"))
    release_sh = (ROOT / "build" / "release.sh").read_text(encoding="utf-8")
    fetches = re.findall(r"^fetch (\S+) (\S+) (\S+)$", install, re.M)
    assert [f[0] for f in fetches] == ["trivy.tar.gz", "gitleaks.tar.gz", "syft.tar.gz", "cosign"]
    for (_, url, sha), (tool, (pattern, minimum)) in zip(fetches, TOOLS.items()):
        version = re.search(r"/download/v([0-9]+\.[0-9]+\.[0-9]+)/", url).group(1)
        assert url == pattern.format(v=version), url
        assert re.fullmatch(r"[0-9a-f]{64}", sha), sha
        floor = re.search(rf"^{minimum}=([0-9.]+)$", release_sh, re.M).group(1)
        assert _version(version) >= _version(floor), f"{tool} {version} < {floor}"
    # Checked before anything is unpacked or installed, by sha256sum, which fails on a mismatch.
    assert "sha256sum --check --strict -" in install
    assert install.index("fetch() {") < install.index("fetch trivy.tar.gz")
    assert install.index("fetch cosign") < install.index("tar -xzf")
    assert "--proto '=https'" in install and "curl -fsSL" in install
    assert 'printf \'%s\\n\' "$bin" >> "$GITHUB_PATH"' in install.splitlines()


def test_the_tool_fetch_refuses_a_file_whose_sha256_differs(tmp_path):
    """The fetch function of the install step, run in bash with a stand-in curl."""
    install = run_script(named("Install trivy, gitleaks, syft and cosign, each checked by SHA-256"))
    fn = install[install.index("fetch() {"):install.index("}", install.index("fetch() {")) + 1]
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "curl").write_text('#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\n'
                               'printf payload > "$2"\n')
    (fake / "curl").chmod(0o755)
    sha = subprocess.run(["sh", "-c", "printf payload | sha256sum"], capture_output=True,
                         text=True, check=True).stdout.split()[0]
    for want, rc in ((sha, 0), ("0" * 64, 1)):
        proc = subprocess.run(["bash", "-e", "-c", f'dl="{tmp_path}"\n{fn}\nfetch f https://x {want}'],
                              env={"PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}"},
                              capture_output=True, text=True, check=False)
        assert proc.returncode == rc, proc.stdout + proc.stderr


def test_the_containerd_store_is_turned_on_or_the_job_fails():
    script = run_script(named("Docker's containerd image store, which a two-platform image needs"))
    assert script.count("*io.containerd.snapshotter*") == 2
    assert '"containerd-snapshotter"] = True' in script
    assert "sudo systemctl restart docker" in script
    assert script.splitlines()[-4].strip().startswith("*) printf '::error::")


def test_the_browser_tests_image_is_pulled_by_the_test_s_own_digest_before_the_script():
    """test_browser.py runs its Playwright image with --pull never and the script does not fetch
    it; the hosted run 52408080362 failed the four browser tests with "No such image"."""
    name = "Pull the browser tests' Playwright image, by its digest"
    at = [text().index(f"- name: {n}\n") for n in (
        "Docker's containerd image store, which a two-platform image needs", name,
        "Build and check, all but the steps that need the personal-data patterns")]
    assert at == sorted(at)
    script = run_script(named(name)).strip().splitlines()
    assert [ln.strip() for ln in script[1:]] == ['test -n "$image"', 'docker pull "$image"']
    browser = (ROOT / "tests" / "container" / "test_browser.py").read_text(encoding="utf-8")
    pin = re.search(r'^PLAYWRIGHT_IMAGE = "([^"]+)"$', browser, re.M).group(1)
    got = subprocess.run(["sh", "-c", script[0] + '\nprintf "%s" "$image"'], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    assert got == pin and re.search(r"@sha256:[0-9a-f]{64}$", got)


def test_the_script_is_called_once_without_the_patterns_steps_and_cannot_publish():
    lines = body()
    assert [ln for ln in lines if "release.sh" in ln] == [CALL]
    assert lines[-1] == CALL
    call = named("Build and check, all but the steps that need the personal-data patterns")
    assert "          VERSION: ${{ steps.tag.outputs.version }}" in call.splitlines()
    assert [ln for ln in lines if PUBLISHING.search(ln) and ln not in COSIGN_LINES] == []


def test_the_hosted_steps_are_every_step_but_personal_manifest_and_publish():
    script = (ROOT / "build" / "release.sh").read_text(encoding="utf-8")
    all_steps = re.search(r'^ALL_STEPS="([^"]+)"$', script, re.M).group(1).split()
    left_out = {"personal", "manifest", "publish"}
    assert HOSTED_STEPS.split() == [s for s in all_steps if s not in left_out]
    # Each step left out reads the patterns or needs the personal check: preflight asks for them
    # only for personal or manifest, manifest scans its files with them, publish needs every check.
    assert '*" personal "* | *" manifest "*) check_patterns ;;' in script
    manifest = script.split("step_manifest() {")[1].split("\n}\n")[0]
    assert "release_files_are_clean" in manifest
    publish = script.split("step_publish() {")[1].split("\n}\n")[0]
    assert 'for _check in $CHECKS; do\n        require_check "$_check"' in publish


def test_cosign_is_only_installed_and_asked_for_its_version():
    named_lines = [ln for ln in body() if re.search("cosign", ln, re.I)]
    assert sorted(named_lines) == sorted(COSIGN_LINES)
    assert not re.search(r"cosign\s+(sign|attest|upload|copy|login|generate|import|save|"
                         r"initialize|triangulate|attach)", "\n".join(body()), re.I)


@pytest.mark.parametrize("line", [
    '          sh build/release.sh --version 1.2.3 --publish --confirm-publish v1.2.3 all',
    "          docker push ghcr.io/x/y:1", "          docker  login ghcr.io",
    "          docker buildx bake --push", "          cosign sign x", "          gh release create v1",
    "  packages: write", "      id-token: write", "  contents: write", "permissions: write-all",
    "          GH_TOKEN: ${{ secrets.X }}", "          git push origin v1.2.3", "          git tag v1",
    '          "$bin/cosign" sign --yes x',
])
def test_a_publishing_line_would_be_seen(line):
    assert PUBLISHING.search(line) and line not in COSIGN_LINES


def test_secrets_reach_a_step_only_as_environment_and_only_the_component_token():
    lines = body()
    named_ = re.findall(r"secrets\.([A-Za-z0-9_]+)", "\n".join(lines))
    assert named_ == ["BP_COMPONENT_READ_TOKEN"], named_
    for ln in lines:
        if "secrets." in ln:
            # `NAME: ${{ secrets.X }}` under an env: key; never inside a run: script.
            assert re.fullmatch(r"          [A-Z_]+: \$\{\{ secrets\.[A-Z_]+ \}\}", ln), ln
    # The personal-data patterns stay on the owner's Mac (ruling of 2026-11-28): nothing here
    # reads, writes or names them.
    assert not re.search(r"BP_SCRUB_PATTERNS|PATTERNS_TEXT|personal-data-patterns", "\n".join(lines))
    assert "set -x" not in text() and "echo" not in "\n".join(lines)


@pytest.mark.parametrize("name", ["ci.yml", "measure.yml"])
def test_a_push_to_main_runs_the_tests_only(name):
    """Task 8.3: users see only releases. No other workflow builds a release or publishes."""
    lines = [ln for ln in (WORKFLOWS / name).read_text(encoding="utf-8").splitlines()
             if not ln.lstrip().startswith("#")]
    assert [ln for ln in lines if "release.sh" in ln or PUBLISHING.search(ln)] == []
    assert "tags" not in "\n".join(lines)


def test_codeql_publishes_nothing():
    """codeql.yml uploads its findings to this repository's code scanning only. The two lines
    PUBLISHING matches are reads: the gate's token asks the API whether the repository is
    private, and `packages: read` lets CodeQL download query packs."""
    lines = [ln.strip() for ln in (WORKFLOWS / "codeql.yml").read_text(encoding="utf-8").splitlines()
             if not ln.lstrip().startswith("#")]
    assert [ln for ln in lines if "release.sh" in ln or PUBLISHING.search(ln)] == [
        "GH_TOKEN: ${{ github.token }}", "packages: read"]
    assert "tags" not in "\n".join(lines)


def test_no_other_workflow_exists():
    """amd64-suite.yml signs in to ghcr.io read-only, so it is not in the list above; its own
    pins, tests/build/test_amd64_suite_workflow.py, show it cannot publish. codeql.yml has its
    own check above."""
    assert sorted(p.name for p in WORKFLOWS.iterdir()) == [
        "amd64-suite.yml", "ci.yml", "codeql.yml", "measure.yml", "release.yml"]
