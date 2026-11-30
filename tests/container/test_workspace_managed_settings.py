"""Task 4.7 (M4 slice S4): Claude Code's managed settings inside the -workspace image.

/etc/claude-code/managed-settings.json (S0 facts, claim 1) is root's, mode 0644, in a root 0755
directory, and is the image's only Claude Code settings source. tests/unit/test_managed_settings.py
pins its content. This module checks the built image and, with the real binary, the policy.

Two groups:
- No network, image only: owner, mode, content and no link, as the container sees them. None of
  the image's users (bpstate 7300, bp 7400 with the installer's group 7401, claude-install 7401)
  can write, replace, rename, chmod or add beside the file. That is checked with a writable root
  filesystem, so only the permissions stop it (compose also mounts the root read-only, which
  would hide a permissions mistake). And nothing else in the image is a settings source.
- `live` as well as `container`: the plan's done-when, "adding an unlisted marketplace or MCP
  server is refused (attempted, refused)". The real claude-install downloads the pinned release
  from Anthropic's host through the stack's egress, once for this module. Then the installed
  `claude` runs as bp with an empty CLAUDE_CONFIG_DIR, no credentials, no sign-in and network
  `none`. Anthropic documents the refusals (strictKnownMarketplaces is enforced on marketplace
  add "before any network or filesystem operation"; `claude mcp add` fails with "not allowed by
  enterprise policy"). Anthropic does NOT document whether they happen without a sign-in (S0
  facts, claim 6). These tests are that experiment. If the CLI demands a sign-in first, they FAIL
  with that finding. They never skip, because a skip would hide the answer. Each refusal has a
  control: the same command, with a test-only managed file that lists the marketplace or server,
  succeeds. That proves the policy causes the refusal, not a broken CLI or the missing network.

Not tested here, and why:
- `forceLoginMethod: "claudeai"`. Stated residual: per Anthropic's authentication page it does
  not bind the interactive /login screen, where a Console login can still be completed. Driving
  /login needs a real sign-in, so Task 4.6's signed-in run records what the screen offers.
- `permissions.disableBypassPermissionsMode`. The refusal of --dangerously-skip-permissions
  happens at session start, and its text is not documented. Task 4.6 and the dispatch slice
  (S15) drive it.
- The managed `env` reaching hook processes. That needs hooks (slice S6) and a session.

Written with the slice; NOT run by its builder (the conductor runs the container suite).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import uuid
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = pytest.mark.container

MANAGED_PATH = "/etc/claude-code/managed-settings.json"
MANAGED = REPO_ROOT / "images" / "workspace" / "rootfs" / MANAGED_PATH.lstrip("/")
LABEL = "bp-test-managed-settings"
IMAGE_USERS = ("7300:7300", "7400:7400", "7401:7401")
# The marketplace fixture's name, and the MCP fixture's name and command.
FIXTURE_MARKETPLACE = "unlisted-fixture"
FIXTURE_SERVER = "unlisted-fixture"
FIXTURE_COMMAND = ["/bin/true"]
# What a sign-in demand looks like (Claude Code's "Not logged in", a /login hint, an OAuth or
# API-key prompt). Matched only when the documented policy text is absent.
SIGN_IN = re.compile(r"(?i)not logged in|log ?in|sign ?in|/login|authenticat|oauth|api key")


def docker(*args: str, timeout: float = 300, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, timeout=timeout, **kw)


def workspace_image() -> str:
    # The -workspace image, by the service that builds it (Milestone 4, slice S8).
    return Stack(new_project_name()).config()["services"]["project-state"]["image"]


def run_image(image: str, user: str, script: str, *, read_only: bool = True,
              groups: tuple[str, ...] = (), mounts: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    """A throwaway container of IMAGE as USER, no network, every capability dropped, running
    SCRIPT with /bin/sh. Removed when it exits."""
    args = ["run", "--rm", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
            "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges:true", "--user", user]
    if read_only:
        args += ["--read-only", "--tmpfs", "/tmp"]
    for g in groups:
        args += ["--group-add", g]
    for m in mounts:
        args += ["--mount", m]
    args += ["--entrypoint", "/bin/sh", image, "-c", script]
    return docker(*args, text=True)


# --- the image, no network ------------------------------------------------------------------


def test_managed_settings_owner_mode_and_content_in_the_container():
    """As bp (7400): /, /etc and /etc/claude-code are root 0755 directories, the file is a
    regular root 0644 file, nothing else is in the directory, nothing on the way is a link, and
    the bytes are the repo's (so the unit test's exact-content check holds for the image)."""
    image = workspace_image()
    script = ("for p in / /etc /etc/claude-code /etc/claude-code/managed-settings.json; do "
              "stat -c '%n %u:%g:%a %F' \"$p\"; test -L \"$p\" && echo \"link: $p\"; done; "
              "echo ---; ls -A /etc/claude-code; echo ---; readlink -f " + MANAGED_PATH + "; "
              "echo ---; sha256sum " + MANAGED_PATH)
    proc = run_image(image, "7400:7400", script)
    assert proc.returncode == 0, proc.stderr
    stats, listing, real, digest = proc.stdout.split("---\n")
    assert stats.splitlines() == [
        "/ 0:0:755 directory",
        "/etc 0:0:755 directory",
        "/etc/claude-code 0:0:755 directory",
        "/etc/claude-code/managed-settings.json 0:0:644 regular file",
    ], stats
    assert listing.split() == ["managed-settings.json"], listing
    assert real.strip() == MANAGED_PATH
    assert digest.split()[0] == hashlib.sha256(MANAGED.read_bytes()).hexdigest()


# Each attempt is one shell command; every one must fail. Run with the root filesystem
# writable, so the permissions alone refuse them.
WRITE_ATTEMPTS = (
    "echo '{}' >> /etc/claude-code/managed-settings.json",
    ": > /etc/claude-code/managed-settings.json",
    "cp /tmp/evil.json /etc/claude-code/managed-settings.json",
    "rm -f /etc/claude-code/managed-settings.json",
    "mv /etc/claude-code/managed-settings.json /etc/claude-code/old.json",
    "chmod 0666 /etc/claude-code/managed-settings.json",
    "ln -sf /tmp/evil.json /etc/claude-code/managed-settings.json",
    "mkdir /etc/claude-code/managed-settings.d",
    "cp /tmp/evil.json /etc/claude-code/managed-mcp.json",
    "touch /etc/claude-code/.hidden",
    "chmod 0777 /etc/claude-code",
    "mv /etc/claude-code /etc/claude-code.old",
    "rm -rf /etc/claude-code",
    "mkdir /etc/claude-code.new",
    "ln -s /tmp /etc/claude-code2",
)


@pytest.mark.parametrize("user", IMAGE_USERS)
def test_managed_settings_not_writable_by_the_image_users(user):
    """No image user can change the file, replace it with a link, chmod it, add a drop-in
    (managed-settings.d/) or a managed-mcp.json beside it, or rename or replace the directory
    or its parent. bp is also given the installer's group 7401, as the terminal will have it.
    Afterwards the file is unchanged."""
    groups = ("7401",) if user.startswith("7400:") else ()
    loop = "; ".join(f"sh -c {json.dumps(a)} 2>/dev/null && echo {json.dumps('allowed: ' + a)}"
                     for a in WRITE_ATTEMPTS)
    script = ("echo '{\"strictKnownMarketplaces\": []}' > /tmp/evil.json || exit 3; "
              f"{loop}; sha256sum {MANAGED_PATH}; stat -c '%u:%g:%a' /etc/claude-code "
              f"{MANAGED_PATH}; ls -A /etc/claude-code")
    proc = run_image(workspace_image(), user, script, read_only=False, groups=groups)
    assert proc.returncode == 0, (user, proc.stdout, proc.stderr)
    assert "allowed:" not in proc.stdout, (user, proc.stdout)
    lines = proc.stdout.split()
    assert hashlib.sha256(MANAGED.read_bytes()).hexdigest() in lines, proc.stdout
    assert lines[-3:] == ["0:0:755", "0:0:644", "managed-settings.json"], proc.stdout


def known_seed_files() -> list[str]:
    """The paths the image build's settings-source search lets through (its `known=` list)."""
    text = re.sub(r"\\\n", " ", (REPO_ROOT / "images" / "workspace" / "Dockerfile").read_text())
    m = re.search(r'seedp=(\S+); +known="([^"]*)"', text)
    assert m, "the Dockerfile's settings-source search has no known= list"
    paths = [p.replace("$seedp", m.group(1)) for p in m.group(2).split()]
    assert len(paths) == 4 and all(p.startswith("/opt/bp/claude-seed/") for p in paths), paths
    return paths


def test_no_other_claude_code_settings_source_in_the_image():
    """The image holds one Claude Code settings file, the managed one: no managed-settings.d/,
    no managed-mcp.json, no .claude directory, .claude.json or .mcp.json anywhere (but the
    plugin seed's four known files, which the build names), no
    settings.json or settings.local.json in the user and project places, and no Claude Code,
    Anthropic or proxy variable in the image's environment (a shell's environment would be
    overridden by managed env, but nothing should be there). Searched as root so no directory
    is skipped."""
    image = workspace_image()
    script = ("find / -xdev \\( -name .claude -o -name .claude.json -o -name .mcp.json "
              "-o -name managed-mcp.json -o -name 'managed-settings*' \\) "
              "-not -path '/proc/*' -not -path '/sys/*' 2>/dev/null; echo ---; "
              "for t in /home /root /data /work; do [ -e \"$t\" ] && find \"$t\" -xdev "
              "\\( -name settings.json -o -name settings.local.json \\); done; echo ---; env")
    proc = run_image(image, "0:0", script)
    assert proc.returncode == 0, proc.stderr
    found, user_files, environment = proc.stdout.split("---\n")
    # Besides the managed file, exactly the plugin seed's known files that the image build's own
    # search names (an MCP declaration of context-guard and three governance test fixtures; see
    # docs/m4-test-rules.md, "Merge of S4 and S5"). Read from the build step, so the two lists
    # cannot drift apart.
    assert sorted(found.split()) == sorted([MANAGED_PATH, *known_seed_files()]), found
    assert user_files.split() == [], user_files
    names = {line.split("=", 1)[0] for line in environment.splitlines() if "=" in line}
    leaked = {n for n in names if n.upper().startswith(("CLAUDE", "ANTHROPIC", "DISABLE_"))
              or n.upper() in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY")}
    assert leaked == set(), leaked
    proc = docker("image", "inspect", "-f", "{{json .Config.Env}}", image, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    env = json.loads(proc.stdout) or []
    assert not [e for e in env if e.split("=", 1)[0].upper().startswith(("CLAUDE", "ANTHROPIC"))
                or e.split("=", 1)[0].upper().endswith("_PROXY")], env


# --- the policy, with the real binary (live: one download per module) -----------------------


@pytest.fixture(scope="module")
def installed():
    """The test stack, healthy, then one run of the real installer (the claude-install service,
    one-off, as compose runs it). Yields the stack. Torn down with its volumes."""
    stack = Stack(new_project_name())
    try:
        stack.up()
        stack.wait_healthy()
        run = stack.run("claude-install", [], timeout_s=1800, aliases=True)
        assert run.returncode == 0, run.stdout + run.stderr
        yield stack
    finally:
        stack.down()
        assert stack.leftovers() == []


def claude_as_bp(stack: Stack, commands: str, managed: Path | None = None,
                 setup: str = "") -> subprocess.CompletedProcess:
    """Run COMMANDS as bp (7400, group 7401) in a throwaway container of the -workspace image:
    no network, root read-only, the claude-code volume read-only, an empty CLAUDE_CONFIG_DIR
    and HOME on /tmp, working directory /tmp/proj, no credentials. MANAGED, if given, is a
    test-only managed file bind-mounted read-only over the image's (the controls only). SETUP
    runs first. After COMMANDS, the script prints every file under the config directory, HOME
    and the project that names a fixture."""
    image = stack.env["BP_WORKSPACE_IMAGE"]
    mounts = [f"type=volume,source={stack.project}_claude-code,target=/opt/claude-code,readonly"]
    if managed is not None:
        mounts.append(f"type=bind,src={managed},dst={MANAGED_PATH},readonly")
    script = (
        "set -u; export HOME=/tmp/home CLAUDE_CONFIG_DIR=/tmp/claude; "
        "mkdir -p /tmp/home /tmp/claude /tmp/proj/.claude /tmp/mkt/.claude-plugin || exit 3; "
        "cd /tmp/proj || exit 3; "
        f"printf '%s' '{FIXTURE_MARKETPLACE_JSON}' > /tmp/mkt/.claude-plugin/marketplace.json "
        "|| exit 3; "
        f"{setup} {commands}; echo '--- recorded'; "
        "find /tmp/claude /tmp/home /tmp/proj -type f -name '*.json' "
        f"-exec grep -l -e {FIXTURE_MARKETPLACE} {{}} + 2>/dev/null; true")
    return run_image(image, "7400:7400", script, groups=("7401",), mounts=tuple(mounts))


# A valid local marketplace (name, owner and plugins are the required keys) that is not listed.
FIXTURE_MARKETPLACE_JSON = json.dumps({"name": FIXTURE_MARKETPLACE, "owner": {"name": "bp-test"},
                                       "plugins": []})


def step(command: str, tag: str) -> str:
    """A shell fragment that runs COMMAND with no input, then prints its exit code under TAG on
    a line of its own (a newline first, in case the output did not end with one)."""
    return f"{command} </dev/null 2>&1; rc=$?; printf '\\n=== {tag} exit=%s\\n' \"$rc\""


def outcome(proc: subprocess.CompletedProcess, tag: str) -> tuple[int, str]:
    """The exit code and output of the step TAG in a claude_as_bp run."""
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = proc.stdout.split("--- recorded", 1)[0]
    chunks = re.split(r"^=== (\S+) exit=(\d+)$", text, flags=re.M)
    # chunks: [out_1, tag_1, code_1, out_2, tag_2, code_2, ..., rest]
    for i in range(1, len(chunks) - 1, 3):
        if chunks[i] == tag:
            return int(chunks[i + 1]), chunks[i - 1]
    raise AssertionError(f"step {tag} did not run: {proc.stdout}")


def recorded(proc: subprocess.CompletedProcess) -> list[str]:
    return proc.stdout.split("--- recorded", 1)[1].split()


def assert_refused(code: int, output: str, policy_text: str, what: str) -> None:
    """Refused by the policy, or a loud failure that names what happened instead. A sign-in
    demand is S0 claim 6's open question answered "no": it fails, never skips."""
    if policy_text not in output and SIGN_IN.search(output):
        pytest.fail(f"{what}: the CLI demanded a sign-in instead of applying the policy (S0 "
                    f"facts, claim 6: refusal without sign-in is NOT DOCUMENTED, and this run "
                    f"says it does not happen). exit={code}, output:\n{output}")
    assert code != 0, f"{what}: not refused (exit 0):\n{output}"
    assert policy_text in output, f"{what}: refused, but not by the policy:\n{output}"


def assert_accepted(code: int, output: str, what: str) -> None:
    if code != 0 and SIGN_IN.search(output):
        pytest.fail(f"{what} (the control): the CLI demanded a sign-in, so the refusal tests "
                    f"prove nothing about the policy. exit={code}, output:\n{output}")
    assert code == 0, f"{what} (the control) failed:\n{output}"


def control_file(tmp_path: Path, **changes) -> Path:
    """The shipped managed file with CHANGES applied, written for a bind mount (test only)."""
    doc = json.loads(MANAGED.read_text())
    doc.update(changes)
    path = tmp_path / "managed-settings.json"
    path.write_text(json.dumps(doc, indent=2) + "\n")
    path.chmod(0o644)
    return path


MARKETPLACE_ADD = "claude plugin marketplace add /tmp/mkt"
MARKETPLACE_REFUSED = "blocked by enterprise policy"
MCP_REFUSED = f'Cannot add MCP server "{FIXTURE_SERVER}": not allowed by enterprise policy'


def mcp_add(scope: str | None) -> str:
    flag = f"--scope {scope} " if scope else ""
    return f"claude mcp add {flag}{FIXTURE_SERVER} -- {' '.join(FIXTURE_COMMAND)}"


@pytest.mark.live
def test_unlisted_marketplace_refused(installed):
    """`claude plugin marketplace add` of a valid local marketplace that is not the seeded one:
    refused with "... is blocked by enterprise policy", and nothing records it (no
    known_marketplaces.json entry, no file naming it)."""
    proc = claude_as_bp(installed, step(MARKETPLACE_ADD, "add"))
    code, output = outcome(proc, "add")
    assert_refused(code, output, MARKETPLACE_REFUSED, "marketplace add")
    assert recorded(proc) == [], recorded(proc)


@pytest.mark.live
def test_unlisted_marketplace_accepted_when_listed_control(installed, tmp_path):
    """The control: the same command, with a test-only managed file whose
    strictKnownMarketplaces lists /tmp/mkt as a `directory` source, succeeds and records the
    marketplace. It also settles a fact slice S5 needs: a CLI add of a local path matches a
    `directory` entry."""
    managed = control_file(tmp_path, strictKnownMarketplaces=[
        {"source": "directory", "path": "/tmp/mkt"}])
    proc = claude_as_bp(installed, step(MARKETPLACE_ADD, "add"), managed=managed)
    code, output = outcome(proc, "add")
    assert_accepted(code, output, "marketplace add")
    assert recorded(proc), f"accepted but recorded nowhere:\n{proc.stdout}"


@pytest.mark.live
@pytest.mark.parametrize("scope", [None, "local", "user", "project"])
def test_unlisted_mcp_server_refused(installed, scope):
    """`claude mcp add` of a stdio server, in the default scope and in each named scope:
    refused with 'Cannot add MCP server "<name>": not allowed by enterprise policy', and no
    config file (.claude.json in the config directory, the project's .mcp.json) names it."""
    proc = claude_as_bp(installed, step(mcp_add(scope), "add"))
    code, output = outcome(proc, "add")
    assert_refused(code, output, MCP_REFUSED, f"mcp add (scope {scope or 'default'})")
    assert recorded(proc) == [], recorded(proc)


@pytest.mark.live
@pytest.mark.parametrize("scope", [None, "user", "project"])
def test_unlisted_mcp_server_accepted_when_listed_control(installed, tmp_path, scope):
    """The control: with a test-only managed file whose allowedMcpServers lists the fixture's
    exact command (`serverCommand`, the form later slices use), the same add succeeds and the
    server is recorded."""
    managed = control_file(tmp_path, allowedMcpServers=[{"serverCommand": FIXTURE_COMMAND}])
    proc = claude_as_bp(installed, step(mcp_add(scope), "add"), managed=managed)
    code, output = outcome(proc, "add")
    assert_accepted(code, output, f"mcp add (scope {scope or 'default'})")
    assert recorded(proc), f"accepted but recorded nowhere:\n{proc.stdout}"


@pytest.mark.live
def test_user_settings_cannot_widen_allow_list(installed):
    """bp writes both allow-lists, listing both fixtures, into its own user settings
    ($CLAUDE_CONFIG_DIR/settings.json) and into the project's .claude/settings.json and
    .claude/settings.local.json. Both adds are still refused: strictKnownMarketplaces is
    managed-only, and allowManagedMcpServersOnly makes the managed MCP list (memory's command alone, F3) the only
    one."""
    widen = json.dumps({
        "strictKnownMarketplaces": [{"source": "directory", "path": "/tmp/mkt"}],
        "allowedMcpServers": [{"serverCommand": FIXTURE_COMMAND},
                              {"serverName": FIXTURE_SERVER}],
        "allowManagedMcpServersOnly": False,
    })
    setup = "".join(f"printf '%s' '{widen}' > {p} || exit 3; " for p in (
        "/tmp/claude/settings.json", "/tmp/proj/.claude/settings.json",
        "/tmp/proj/.claude/settings.local.json"))
    commands = step(MARKETPLACE_ADD, "marketplace") + "; " + step(mcp_add("user"), "mcp")
    proc = claude_as_bp(installed, commands, setup=setup)
    code, output = outcome(proc, "marketplace")
    assert_refused(code, output, MARKETPLACE_REFUSED, "marketplace add, widened by bp")
    code, output = outcome(proc, "mcp")
    assert_refused(code, output, MCP_REFUSED, "mcp add, widened by bp")
    # The settings files bp wrote name the fixtures; nothing else may.
    assert sorted(recorded(proc)) == ["/tmp/claude/settings.json",
                                      "/tmp/proj/.claude/settings.json",
                                      "/tmp/proj/.claude/settings.local.json"], recorded(proc)
