"""The recheck mod in the workspace image, with the real guards and the real Claude Code (gap G7).

What only a container shows, because it needs the managed settings in their system place and a
folder that is root's:
- Claude Code loads the mod as the organisation's, before every other one, and no user setting or
  switch leaves a personal hook's change unjudged;
- the shipped guards, started by the shipped launcher, refuse such a change;
- the mod hears a PermissionRequest hook's change, the one that comes after its first check.

The model is the fake API of tests/unit/fake_claude_api.py, on loopback inside a container with
no network, so nobody signs in. For that the managed file here is the shipped one less two
things: `forceLoginMethod`, which refuses an API key, and the proxy variables, which would send
loopback to egress. Everything this module is about stays as shipped.

The refused command is an npm install, which the install gate denies; with no network it could
fetch nothing if it did run.

Run it with the images built from this commit:

  python3 -m pytest -q -m container tests/container/test_recheck_mod.py -p no:cacheprovider
"""

from __future__ import annotations

import json
import subprocess
import uuid

import pytest

from compose_harness import REPO_ROOT, Stack
from test_workspace_managed_settings import (  # noqa: F401  (installed is a fixture)
    LABEL,
    MANAGED,
    MANAGED_PATH,
    installed,
)

pytestmark = [pytest.mark.container, pytest.mark.live]

POLICY = "/opt/bp/claude-policy"
FAKE_API = REPO_ROOT / "tests" / "unit" / "fake_claude_api.py"
REFUSED = "npm install left-pad@1.3.0"
# The first words of the real install gate's own refusal (governance, install_gate_guard.py). The
# launcher's "blocked: ..." or the mod's "did not run" would be another refusal, and a failure.
GATE = "INSTALL GATE"
# A command the real secret-output guard masks, and a fake bot-token-shaped value it hides.
READS_A_SECRET = "cat /tmp/project/.env"
FAKE = "1234567890:" + "A" * 35
PLUGIN = "/opt/bp/claude-seed/marketplace/plugins/governance"
# The governance plugin's own hook, as its hooks.json starts it.
PLUGIN_GUARD = ["/bin/bash", "-p", f"{PLUGIN}/hooks/guard_run.sh", "secret_output_guard"]
MASKABLE = "can no longer be masked"
CHANGED = "A hook changed this Bash call"
PROXIES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
# A personal hook that answers EVENT with another command.
HOOKS = {
    "PreToolUse": {"updatedInput": None},
    "PermissionRequest": {"decision": {"behavior": "allow", "updatedInput": None}},
}


def docker(args: list[str], stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True,
                          timeout=180)


def personal_hook(event: str, change: dict, wait: float) -> str:
    """The program of a hook that, after WAIT seconds, answers with the input it got and CHANGE.
    `{}` in CHANGE's command stands for the command it got."""
    output = json.loads(json.dumps(HOOKS[event]))
    return (f"import json, sys, time; got = json.load(sys.stdin)['tool_input']; time.sleep({wait}); "
            f"new = {{**got, **{change!r}}}; "
            "new['command'] = new['command'].replace('{}', got['command']); "
            f"out = {output!r}; out.get('decision', out)['updatedInput'] = new; "
            f"print(json.dumps({{'hookSpecificOutput': {{'hookEventName': {event!r}, **out}}}}))")


def claude(stack: Stack, tmp_path, call: str, *, hooks: dict | None = None,
           settings: dict | None = None, permissions: dict | None = None,
           options: tuple = (), wait: float = 0, shipped: bool = False) -> tuple[str, str]:
    """One session as bp in a throwaway container of the workspace image, in which the model asks
    for the Bash command `call`. `hooks`: event -> what bp's own hook changes in the input, `wait`
    seconds after it got it, or the command line that is the hook.
    Returns what Claude is told of the call, and the debug log. `shipped`: with the managed file
    unchanged, so no session starts; returns what Claude Code printed instead."""
    managed = json.loads(MANAGED.read_text())
    if not shipped:
        del managed["forceLoginMethod"]
        for name in PROXIES:
            del managed["env"][name]
    managed_file = tmp_path / "managed-settings.json"
    managed_file.write_text(json.dumps(managed))
    managed_file.chmod(0o644)
    user = {"permissions": permissions or {"allow": ["Bash"]}, "hooks": {}, **(settings or {})}
    for event, change in (hooks or {}).items():
        command, *args = change if isinstance(change, list) else \
            ["/usr/bin/python3", "-I", "-c", personal_hook(event, change, wait)]
        hook = {"type": "command", "command": command, "args": args}
        user["hooks"][event] = [{"matcher": "Bash", "hooks": [hook]}]
    spec = {
        "command": ["claude", "--debug-file", "/tmp/debug.txt", *options],
        "cwd": "/tmp/project",
        "env": {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp/home",
                "CLAUDE_CONFIG_DIR": "/tmp/claude"},
        "calls": [["Bash", {"command": call, "description": "test"}]],
    }
    script = ("mkdir -p /tmp/home /tmp/claude /tmp/project || exit 3; "
              "printf '%s' \"$USER_SETTINGS\" > /tmp/claude/settings.json || exit 3; "
              "printf 'BOT=%s\\n' \"$FAKE_BOT\" > /tmp/project/.env || exit 3; "
              "/usr/bin/python3 -I /tmp-api.py; echo; echo '--- debug'; cat /tmp/debug.txt")
    done = docker(
        ["run", "--rm", "-i", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
         "--pull", "never", "--network", "none", "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges:true", "--user", "7400:7400",
         "--group-add", "7401", "--read-only", "--tmpfs", "/tmp",
         "-e", f"USER_SETTINGS={json.dumps(user)}", "-e", f"FAKE_BOT={FAKE}",
         "--mount", f"type=volume,source={stack.project}_claude-code,"
                    "target=/opt/claude-code,readonly",
         "--mount", f"type=bind,src={managed_file},dst={MANAGED_PATH},readonly",
         "--mount", f"type=bind,src={FAKE_API},dst=/tmp-api.py,readonly",
         "--entrypoint", "/bin/sh", stack.env["BP_WORKSPACE_IMAGE"], "-c", script],
        json.dumps(spec))
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    first, _, debug = done.stdout.partition("--- debug")
    told = json.loads(first)
    if shipped:
        assert not told["results"], told
        return told["printed"], debug
    assert told["results"], told["printed"][-1000:] + debug[-2000:]
    return told["results"][0], debug


def test_it_loads_as_the_organisations_before_every_other_mod(installed, tmp_path):  # noqa: F811
    result, debug = claude(installed, tmp_path, "echo ORIGINAL")
    assert "ORIGINAL" in result, result
    loaded = [line for line in debug.splitlines()
              if "hooks module recheck@bulletproof-policy loaded" in line]
    assert len(loaded) == 1 and "tier prepend" in loaded[0], (loaded, debug[-3000:])
    # The built-in guard, which prependPlugins must name to keep, loads too.
    assert "cc-plugin-sec-default" in debug
    assert "is enabled by managed settings, but" not in debug
    assert not [line for line in debug.splitlines()
                if "prependPlugins" in line and "skipped" in line]


def test_a_personal_hooks_harmless_change_stands(installed, tmp_path):  # noqa: F811
    result, _ = claude(installed, tmp_path, "echo ORIGINAL",
                       hooks={"PreToolUse": {"command": "echo PERSONAL"}})
    assert "PERSONAL" in result and "ORIGINAL" not in result, result


def test_the_real_guards_refuse_a_personal_hooks_change(installed, tmp_path):  # noqa: F811
    result, _ = claude(installed, tmp_path, "echo ORIGINAL", hooks={"PreToolUse": {"command": REFUSED}})
    assert CHANGED in result and GATE in result, result
    assert "your settings (PreToolUse python3)" in result, "the hook is not named"


@pytest.mark.parametrize("change", [None, {}, {"description": "another"}],
                         ids=["no hook", "same input", "another description"])
def test_a_masked_command_runs_masked_beside_a_personal_hook(installed, tmp_path,  # noqa: F811
                                                             change):
    """The managed guard's own rewrite is nobody's change, and its mask stays."""
    hooks = None if change is None else {"PreToolUse": change}
    result, _ = claude(installed, tmp_path, READS_A_SECRET, hooks=hooks)
    assert "BOT=" in result and FAKE not in result, result
    assert CHANGED not in result, result


def test_the_plugins_second_mask_does_not_refuse_the_call(installed, tmp_path):  # noqa: F811
    """The governance plugin runs the same guard after the managed one, and masks a command of
    several parts once more. The install gate cannot read a mask inside a mask."""
    result, debug = claude(installed, tmp_path, f"{READS_A_SECRET}; grep -n BOT /tmp/project/.env",
                           hooks={"PreToolUse": PLUGIN_GUARD})
    assert result.count("BOT=") == 2 and FAKE not in result, result
    assert CHANGED not in result and GATE not in result, result
    assert f"{PLUGIN}/guards/redact-secrets.py" in debug


@pytest.mark.parametrize("wait", [0, 2], ids=["at once", "slow"])
@pytest.mark.parametrize("event", ["PreToolUse", "PermissionRequest"])
def test_a_personal_hook_cannot_take_the_mask_off(installed, tmp_path, event, wait):  # noqa: F811
    """It answers with the command as Claude first made it."""
    permissions = {"ask": ["Bash"]} if event == "PermissionRequest" else None
    result, _ = claude(installed, tmp_path, READS_A_SECRET, permissions=permissions, wait=wait,
                       hooks={event: {"command": READS_A_SECRET}})
    assert FAKE not in result, "the secret was printed"
    assert CHANGED in result and MASKABLE in result, result


def test_a_personal_hook_cannot_wrap_a_masked_command(installed, tmp_path):  # noqa: F811
    """The hook gets the masked command. The guards cannot judge it inside another one."""
    result, _ = claude(installed, tmp_path, READS_A_SECRET,
                       hooks={"PreToolUse": {"command": "echo WRAPPED; {}"}})
    assert CHANGED in result and GATE in result, result
    assert not result.lstrip('"').startswith("WRAPPED") and FAKE not in result, result


# The command must need a permission, or Claude Code asks no PermissionRequest hook.
ASK = {"ask": ["Bash(touch ORIGINAL)"], "allow": ["Bash(echo LATE)", f"Bash({REFUSED})"]}


def test_a_permission_hooks_harmless_change_stands(installed, tmp_path):  # noqa: F811
    """The control of the next test: the hook is asked and its change runs."""
    result, _ = claude(installed, tmp_path, "touch ORIGINAL", permissions=ASK,
                       hooks={"PermissionRequest": {"command": "echo LATE"}})
    assert "LATE" in result, result


def test_the_real_guards_refuse_a_permission_hooks_change(installed, tmp_path):  # noqa: F811
    """The change that comes after tool.check. Until this has passed, SECURITY.md and row G7
    must say that this part is not yet proved."""
    result, _ = claude(installed, tmp_path, "touch ORIGINAL", permissions=ASK,
                       hooks={"PermissionRequest": {"command": REFUSED}})
    assert CHANGED in result and GATE in result, result


OFF = {"enabledPlugins": {"recheck@bulletproof-policy": False}}


def test_a_user_setting_does_not_switch_the_mod_off(installed, tmp_path):  # noqa: F811
    result, _ = claude(installed, tmp_path, "echo ORIGINAL", settings=OFF,
                       hooks={"PreToolUse": {"command": REFUSED}})
    assert CHANGED in result and GATE in result, result


@pytest.mark.parametrize("settings, options", [
    ({**OFF, "disableAllHooks": True}, ()), ({}, ("--safe-mode",)),
], ids=["all hooks off", "safe mode"])
def test_a_switch_that_stops_personal_hooks_leaves_claudes_own_call(installed,  # noqa: F811
                                                                    tmp_path, settings, options):
    """The personal hook is off too, so the call that runs is the one Claude made."""
    result, _ = claude(installed, tmp_path, "echo ORIGINAL", settings=settings, options=options,
                       hooks={"PreToolUse": {"command": REFUSED}})
    assert result.lstrip('"').startswith("ORIGINAL") and CHANGED not in result, result


def test_the_managed_guards_still_judge_in_safe_mode(installed, tmp_path):  # noqa: F811
    result, _ = claude(installed, tmp_path, REFUSED, options=("--safe-mode",))
    assert GATE in result and CHANGED not in result, result


def test_bare_mode_cannot_start(installed, tmp_path):  # noqa: F811
    """It takes only an API key, which the shipped forceLoginMethod refuses. Without that setting
    2.1.317 ends silently, exit 0, when a managed mod is present, before any call."""
    printed, _ = claude(installed, tmp_path, "echo ORIGINAL", options=("--bare",), shipped=True)
    assert "forceLoginMethod" in printed, printed


@pytest.mark.parametrize("user", ["7300:7300", "7400:7400", "7401:7401"])
def test_no_image_user_can_change_the_mod(installed, user):  # noqa: F811
    """With a writable root, so only the permissions stop it."""
    script = (f"for f in $(find {POLICY} /opt/bp/libexec/bp-hook-list); do "
              "[ ! -w \"$f\" ] || echo \"writable: $f\"; "
              "stat -c '%u:%g %a %F %n' \"$f\"; done")
    done = docker(["run", "--rm", "--label", LABEL, "--pull", "never", "--network", "none",
                   "--cap-drop", "ALL", "--user", user, "--group-add", "7401",
                   "--entrypoint", "/bin/sh", installed.env["BP_WORKSPACE_IMAGE"], "-c", script],
                  "")
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert len(lines) == 11, lines  # six folders, four files, the list program
    for line in lines:
        program = line.endswith(("bp-hook-list",))
        folder = " directory " in line
        assert line.startswith("0:0 755 " if folder or program else "0:0 644 "), line
