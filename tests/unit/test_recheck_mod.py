"""The recheck mod's parts that the pinned Claude Code cannot show offline (gap G7).

- Its answer to a PermissionRequest hook that changes the call. Claude Code lets only the
  organisation's mods hear that event where managed settings exist, so here node runs the module
  with a stand-in for Claude Code. That the real one asks it is proved only in a container
  (tests/container/test_recheck_mod.py).
- The list of hooks that could change a call (/opt/bp/libexec/bp-hook-list).
"""

import json
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOTFS = pathlib.Path(__file__).resolve().parents[2] / "images/workspace/rootfs"
MODULE = ROOTFS / "opt/bp/claude-policy/plugins/recheck/hooks/register.js"
HOOK_LIST = ROOTFS / "opt/bp/libexec/bp-hook-list"

# Hears one PermissionRequest whose hooks answered DECISION, with guards that answer GUARD.
HARNESS = """
import { register } from MODULE
const handlers = {}
register((event, ...rest) => {
  const hook = { run: rest.at(-1) }
  handlers[event] = hook
  return { catch: (f) => { hook.failed = f } }
})
const started = []
const guard = GUARD
const $ = {
  session: { cwd: async () => '/work', id: async () => 'session' },
  settings: { read: async () => ({}) },
  ui: { log() {} },
  process: { run: async (argv, options) => {
    started.push([argv.at(-1), JSON.parse(options.stdin).tool_input])
    if (!guard) throw new Error('cannot start')
    return guard
  } }
}
const e = { tool_name: 'Bash', tool_input: { command: 'echo ORIGINAL' } }
const hook = handlers['classic.PermissionRequest']
const next = async () => { if (DECISION === 'throw') throw new Error('x'); return { decision: DECISION } }
let answer
try { answer = await hook.run($, e, next) } catch { answer = await hook.failed($, e, next) }
console.log(JSON.stringify({ decision: answer.decision, started }))
"""
PASSED = {"exitCode": 0, "stdout": "", "stderr": ""}
REFUSED = {"exitCode": 2, "stdout": "", "stderr": "not this one"}
CHANGED = {"behavior": "allow", "updatedInput": {"command": "echo LATE"}}


def permission_request(tmp_path, decision, guard):
    node = shutil.which("node")
    if not node:
        pytest.skip("no node here to run the mod's module")
    module = tmp_path / "register.mjs"
    shutil.copy(MODULE, module)
    text = HARNESS.replace("MODULE", json.dumps(str(module)))
    text = text.replace("DECISION", json.dumps(decision))
    text = text.replace("GUARD", json.dumps(guard))
    script = tmp_path / "harness.mjs"
    script.write_text(text)
    done = subprocess.run([node, script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    return answer.get("decision"), answer["started"]


def test_a_changed_call_the_guards_pass_is_allowed(tmp_path):
    decision, started = permission_request(tmp_path, CHANGED, PASSED)
    assert decision == CHANGED
    judged = {name for name, given in started if given == CHANGED["updatedInput"]}
    assert judged == {"destructive-action", "secret-output", "install-gate"}


@pytest.mark.parametrize("guard", [REFUSED, None], ids=["refuses", "cannot start"])
def test_a_changed_call_is_denied(tmp_path, guard):
    decision, _ = permission_request(tmp_path, CHANGED, guard)
    assert decision["behavior"] == "deny" and "updatedInput" not in decision
    assert "A hook changed this Bash call" in decision["message"]


def test_a_failure_of_the_check_denies(tmp_path):
    decision, _ = permission_request(tmp_path, "throw", PASSED)
    assert decision["behavior"] == "deny"


@pytest.mark.parametrize(
    "decision",
    [
        None,
        {"behavior": "deny", "message": "no"},
        {"behavior": "allow"},
        {"behavior": "allow", "updatedInput": {"command": "echo ORIGINAL"}},
    ],
    ids=["no answer", "a denial", "an allow", "the same input"],
)
def test_an_unchanged_call_is_left_alone(tmp_path, decision):
    assert permission_request(tmp_path, decision, REFUSED) == (decision, [])


def hook_list(tmp_path, settings=None, enabled=None, tool=""):
    asked = {"settings": settings or {}, "enabled": enabled or {}, "tool": tool}
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", HOOK_LIST],
        input=json.dumps(asked),
        env={"CLAUDE_CONFIG_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def pre_tool_use(command, matcher="Bash", event="PreToolUse", kind="command"):
    hook = {"type": kind, "command": command}
    return {event: [{"matcher": matcher, "hooks": [hook]}]}


def test_no_hooks_give_an_empty_list(tmp_path):
    assert hook_list(tmp_path) == []
    other = pre_tool_use("x.sh", event="PostToolUse")
    judge = pre_tool_use("", kind="prompt")
    assert hook_list(tmp_path, {"user": other, "project": judge}) == []


def test_a_hook_is_named_by_its_script_and_never_by_its_arguments(tmp_path):
    command = "ACCESS=hunter2 python3 ~/bin/tidy.py --pass hunter2"
    found = hook_list(tmp_path, {"user": pre_tool_use(command)})
    assert found == ["your settings (PreToolUse tidy.py)"]
    found = hook_list(tmp_path, {"local": pre_tool_use("ACCESS=hunter2 run")})
    assert found == ["the project's local settings (PreToolUse command)"]


def test_only_hooks_of_the_tool_are_listed(tmp_path):
    settings = {
        "user": pre_tool_use("a.sh", "Write|Edit"),
        "project": pre_tool_use("b.sh", "*", "PermissionRequest"),
    }
    assert hook_list(tmp_path, settings, tool="Bash") == [
        "the project's settings (PermissionRequest b.sh)"
    ]
    assert len(hook_list(tmp_path, settings)) == 2


def test_enabled_plugins_are_listed_but_not_the_suites_own(tmp_path):
    installed = {}
    for name in ("mod@x", "hooks@x", "quiet@x", "off@x", "governance@bulletproof"):
        folder = tmp_path / name
        (folder / "hooks").mkdir(parents=True)
        doc = {"hooks": pre_tool_use("a.sh")}
        if name == "mod@x":
            doc = {"modules": ["./m.js"]}
        if name == "quiet@x":
            doc = {"hooks": pre_tool_use("a.sh", event="Stop")}
        (folder / "hooks/hooks.json").write_text(json.dumps(doc))
        installed[name] = [{"installPath": str(folder)}]
    (tmp_path / "plugins").mkdir()
    record = tmp_path / "plugins/installed_plugins.json"
    record.write_text(json.dumps({"version": 2, "plugins": installed}))
    enabled = {name: name != "off@x" for name in installed}
    assert hook_list(tmp_path, enabled=enabled) == ["plugin mod@x", "plugin hooks@x"]


def test_a_long_list_is_cut(tmp_path):
    groups = [pre_tool_use(f"{n}.sh")["PreToolUse"][0] for n in range(8)]
    found = hook_list(tmp_path, {"user": {"PreToolUse": groups}})
    assert len(found) == 6 and found[-1] == "and 3 more"
