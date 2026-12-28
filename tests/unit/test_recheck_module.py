"""The recheck mod's parts that the pinned Claude Code cannot show offline (gap G7).

- What it makes of each answer a guard can give, and its answer to a PermissionRequest hook that
  changes the call (Claude Code lets only the organisation's mods hear that event where managed
  settings exist). Here node runs the module with a stand-in for Claude Code. That the real one
  asks it is proved only in a container (tests/container/test_recheck_mod.py).
- The list of hooks that could change a call (/opt/bp/libexec/bp-hook-list).
"""

import json
import pathlib
import shlex
import shutil
import subprocess
import sys
import time

import pytest

ROOTFS = pathlib.Path(__file__).resolve().parents[2] / "images/workspace/rootfs"
MODULE = ROOTFS / "opt/bp/claude-policy/plugins/recheck/hooks/register.js"
HOOK_LIST = ROOTFS / "opt/bp/libexec/bp-hook-list"
MANAGED = ROOTFS / "etc/claude-code/managed-settings.json"

# Runs one step with a stand-in for Claude Code. GUARDS: guard name -> what its process gives
# (null: it cannot start); a guard not named passes. BROKEN: Claude Code's own API fails.
HARNESS = """
import { register } from MODULE
const { step, tool, first, last, guards, broken } = SPEC
const handlers = {}
register((event, ...rest) => {
  const hook = { run: rest.at(-1) }
  handlers[event] = hook
  return { catch: (f) => { hook.failed = f } }
})
const started = []
const $ = {
  session: { cwd: async () => { if (broken) throw new Error('x'); return '/work' }, id: async () => 'session' },
  settings: { read: async () => ({}) },
  ui: { log() {} },
  process: { run: async (argv, options) => {
    if (argv.at(-1).endsWith('/bp-hook-list')) return { exitCode: 0, stdout: '[]', stderr: '' }
    const name = argv.at(-1)
    started.push([name, JSON.parse(options.stdin), argv.join(' ')])
    if (guards[name] === null) throw new Error('cannot start')
    return guards[name] ?? { exitCode: 0, stdout: '', stderr: '' }
  } }
}
async function hear(event, e, next) {
  const hook = handlers[event]
  try { return await hook.run($, e, next) } catch (error) {
    if (!hook.failed) throw error
    return hook.failed($, e, next)
  }
}
const check = () => hear('tool.check', { tool, tool_use_id: 'one', input: last }, async () => 'ran')
const call = (next) => hear('tool.call', { tool, tool_use_id: 'one', agentId: 'a', ...first }, next)
let answer
if (step === 'check') await call(async () => { answer = await check() })
if (step === 'check after the call') { await call(async () => {}); answer = await check() }
if (step === 'permission') {
  const e = { tool_name: tool, tool_input: first }
  answer = (await hear('classic.PermissionRequest', e, async () => ({ decision: last }))).decision
}
console.log(JSON.stringify({ answer, started }))
"""


def out(stdout="", code=0, stderr=""):
    return {"exitCode": code, "stdout": stdout, "stderr": stderr}


def says(**fields):
    return out(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **fields}}))


ORIGINAL = {"command": "echo ORIGINAL"}
LATE = {"command": "echo LATE"}
ALLOW_LATE = {"behavior": "allow", "updatedInput": LATE}
MASK = says(permissionDecision="allow", updatedInput={"command": "echo LATE | mask"})
# What a guard's process gives -> the reason Claude is told. The shipped guards refuse in the
# first way; the launcher in the third.
REFUSALS = {
    "deny": (says(permissionDecision="deny", permissionDecisionReason="no such package"),
             "no such package"),
    "deny without a reason": (says(permissionDecision="deny"), "The install-gate guard refused it."),
    "ask": (says(permissionDecision="ask", permissionDecisionReason="ask first"), "ask first"),
    "exit 2": (out(code=2, stderr="not this one"), "not this one"),
    "exit 2 in silence": (out(code=2), "The install-gate guard failed."),
    "not JSON": (out("passed!"), "gave an answer that cannot be read"),
    "JSON of another shape": (out("{}"), "gave an answer that cannot be read"),
    "JSON null": (out("null"), "gave an answer that cannot be read"),
    "cannot start": (None, "did not run or did not answer in time"),
}


def mod(tmp_path, step, last, first=ORIGINAL, tool="Bash", guards=None, broken=False):
    """The mod's answer to STEP, and the guards it started: [name, payload, command line]."""
    node = shutil.which("node")
    if not node:
        pytest.skip("no node here to run the mod's module")
    module = tmp_path / "register.mjs"
    shutil.copy(MODULE, module)
    spec = {"step": step, "tool": tool, "first": first, "last": last, "guards": guards or {},
            "broken": broken}
    script = tmp_path / "harness.mjs"
    script.write_text(HARNESS.replace("MODULE", json.dumps(str(module)))
                      .replace("SPEC", json.dumps(spec)))
    done = subprocess.run([node, script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    told = json.loads(done.stdout)
    return told.get("answer"), told["started"]


@pytest.mark.parametrize("step, last", [("check", LATE), ("permission", ALLOW_LATE)])
def test_a_changed_call_the_guards_pass_runs(tmp_path, step, last):
    answer, started = mod(tmp_path, step, last)
    assert answer == ("ran" if step == "check" else ALLOW_LATE)
    assert {name for name, _, _ in started} == {"destructive-action", "secret-output", "install-gate"}
    for _, payload, _ in started:
        assert payload == {"session_id": "session", "cwd": "/work", "hook_event_name": "PreToolUse",
                           "tool_name": "Bash", "tool_input": LATE}


@pytest.mark.parametrize("step, last", [("check", LATE), ("permission", ALLOW_LATE)])
@pytest.mark.parametrize("how", REFUSALS)
def test_one_guards_refusal_refuses_the_changed_call(tmp_path, step, last, how):
    gives, reason = REFUSALS[how]
    answer, _ = mod(tmp_path, step, last, guards={"install-gate": gives})
    if step == "check":
        assert answer["decision"] == "deny"
        told = answer["reason"]
    else:
        assert answer["behavior"] == "deny" and "updatedInput" not in answer
        told = answer["message"]
    assert reason in told and "A hook changed this Bash call" in told


@pytest.mark.parametrize("step, last", [("check", LATE), ("permission", ALLOW_LATE)])
def test_a_failure_of_the_check_itself_denies(tmp_path, step, last):
    answer, _ = mod(tmp_path, step, last, broken=True)
    assert "The second check of this call failed" in (answer.get("reason") or answer["message"])
    assert "deny" in (answer.get("decision"), answer.get("behavior"))


@pytest.mark.parametrize("last", [
    None,
    {"behavior": "deny", "message": "no"},
    {"behavior": "allow"},
    {"behavior": "allow", "updatedInput": ORIGINAL},
], ids=["no answer", "a denial", "an allow", "the same input"])
def test_a_permission_answer_that_changes_nothing_is_left_alone(tmp_path, last):
    assert mod(tmp_path, "permission", last) == (last, [])


def test_an_unchanged_call_is_not_judged_again_but_a_forgotten_one_is(tmp_path):
    """The noted input is dropped when its call ends, so the notes do not pile up in a session."""
    assert mod(tmp_path, "check", ORIGINAL) == ("ran", [])
    answer, started = mod(tmp_path, "check after the call", ORIGINAL)
    assert answer == "ran" and len(started) == 3


def test_a_command_that_needs_masking_is_refused(tmp_path):
    answer, _ = mod(tmp_path, "check", LATE, guards={"secret-output": MASK})
    assert "can no longer be masked" in answer["reason"]


def test_a_bash_call_whose_command_stands_is_not_judged_again(tmp_path):
    """The mod notes a command after the managed guards passed and masked it. They read nothing
    else of a Bash call, and refuse the mask itself: one would mask it again, and the install
    gate cannot read the `eval` in it (seen in the container)."""
    guards = {"secret-output": MASK, "install-gate": says(permissionDecision="deny")}
    last = {**ORIGINAL, "description": "changed", "run_in_background": True}
    assert mod(tmp_path, "check", last, guards=guards) == ("ran", [])


@pytest.mark.parametrize("first, last", [({}, {"description": "changed"}),
                                         (ORIGINAL, {"description": "changed"})])
def test_a_bash_call_without_a_command_is_judged(tmp_path, first, last):
    assert mod(tmp_path, "check", last, first=first)[1]


REDACTOR = "/opt/bp/claude-seed/marketplace/plugins/governance/guards/redact-secrets.py"


def plugin_mask(command, redactor=REDACTOR):
    """The governance plugin's mask (secret_output_guard.py, WRAP_TEMPLATE)."""
    return (f"{{ eval {shlex.quote(command)}\n}} 2>&1 | /usr/bin/python3 -I {redactor} ; "
            '(exit "${PIPESTATUS[0]:-${pipestatus[-2]}}")')


@pytest.mark.parametrize("tool", ["Bash", "Monitor"])
@pytest.mark.parametrize("command", ["env", "", "a 'b' \"c\" $& $1 `d`\ne", "gr\u00fcn", "\u0661"])
def test_the_plugins_own_mask_around_the_same_command_is_no_change(tmp_path, tool, command):
    guards = {"install-gate": says(permissionDecision="deny")}
    first = {"command": command, "description": "x"}
    last = {**first, "command": plugin_mask(command)}
    assert mod(tmp_path, "check", last, first=first, tool=tool, guards=guards) == ("ran", [])


@pytest.mark.parametrize("last", [
    {"command": plugin_mask("echo OTHER")},
    {"command": plugin_mask("echo ORIGINAL", "/tmp/redact-secrets.py")},
    {"command": plugin_mask("echo ORIGINAL") + "; echo MORE"},
    {"command": "echo MORE; " + plugin_mask("echo ORIGINAL")},
    {"command": plugin_mask(plugin_mask("echo ORIGINAL"))},
    {"command": plugin_mask("echo ORIGINAL"), "run_in_background": True}])
def test_anything_but_that_mask_is_still_judged(tmp_path, last):
    answer, started = mod(tmp_path, "check", last,
                          guards={"install-gate": says(permissionDecision="deny")})
    assert started and answer["decision"] == "deny"


def test_a_mask_around_a_command_that_was_never_noted_is_judged(tmp_path):
    answer, started = mod(tmp_path, "check after the call",
                          {"command": plugin_mask("echo ORIGINAL")},
                          guards={"install-gate": says(permissionDecision="deny")})
    assert started and answer["decision"] == "deny"


def test_a_monitor_command_is_never_taken_for_masked(tmp_path):
    last = {**ORIGINAL, "description": "changed"}
    answer, _ = mod(tmp_path, "check", last, tool="Monitor", guards={"secret-output": MASK})
    assert "can no longer be masked" in answer["reason"]


def managed_guards():
    return json.loads(MANAGED.read_text())["hooks"]["PreToolUse"]


@pytest.mark.parametrize("tool", ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read",
                                  "mcp__local__echo"])
def test_each_tool_gets_its_managed_guards_with_their_exact_commands(tmp_path, tool):
    """The command lines are the managed ones, so a guard gets the same cleared environment."""
    expected = {hook["command"] for group in managed_guards() for hook in group["hooks"]
                if not group["matcher"] or tool in group["matcher"].split("|")}
    _, started = mod(tmp_path, "check", {"text": "b"}, first={"text": "a"}, tool=tool)
    assert {line for _, _, line in started} == expected and len(started) == len(expected)


def hook_list(tmp_path, settings=None, enabled=None, tool=""):
    asked = {"settings": settings or {}, "enabled": enabled or {}, "tool": tool}
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", HOOK_LIST],
        input=json.dumps(asked),
        env={"CLAUDE_CONFIG_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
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


@pytest.mark.parametrize("command, name", [
    ("ACCESS=hunter2 python3 ~/bin/tidy.py --pass hunter2", "tidy.py"),
    ("ACCESS=hunter2 run", "run"),
    ('"$CLAUDE_PROJECT_DIR"/hooks/a.sh hunter2.sh', "a.sh"),
    ("/usr/bin/env -i A=hunter2 /usr/bin/python3 -I -B /x/b.py", "b.py"),
    ("tidy --key hunter2.py", "tidy"),
    ("cat /tmp/hunter2.json", "cat"),
    ("bash -c 'x hunter2.sh'", "bash"),
    ("node --require hunter2.js c.js", "node"),
    ("python3 -W hunter2 c.py", "python3"),
    ("'\x1b[31mhunter2'", "a command"),
    ("bash '\x1b[31mhunter2.sh'", "bash"),
    ("'unclosed hunter2", "a command"),
    ("", "a command"),
])
def test_a_hook_is_named_by_its_script_and_never_by_an_argument(tmp_path, command, name):
    found = hook_list(tmp_path, {"user": pre_tool_use(command)})
    assert found == [f"your settings (PreToolUse {name})"]


def test_a_hook_with_an_args_list_is_named_by_its_script(tmp_path):
    hook = {"type": "command", "command": "/usr/bin/python3", "args": ["-I", "/x/my tidy.py", "k.py"]}
    settings = {"user": {"PreToolUse": [{"hooks": [hook]}]}}
    assert hook_list(tmp_path, settings) == ["your settings (PreToolUse python3)"]
    hook["args"] = ["-I", "/my x/tidy.py", "hunter2.py"]
    assert hook_list(tmp_path, settings) == ["your settings (PreToolUse tidy.py)"]


@pytest.mark.parametrize("kind, name", [("http", "http hook"), ("\x1b[31mhunter2", "a hook")])
def test_a_hook_without_a_command_is_named_by_a_known_type_only(tmp_path, kind, name):
    settings = {"user": {"PreToolUse": [{"hooks": [{"type": kind, "url": "https://hunter2"}]}]}}
    assert hook_list(tmp_path, settings) == [f"your settings (PreToolUse {name})"]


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
    for name in ("mod@x", "hooks@x", "quiet@x", "off@x", "governance@bulletproof",
                 "odd\x1b[31m@x"):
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
    assert hook_list(tmp_path, enabled=enabled) == [
        "plugin mod@x", "plugin hooks@x", "a plugin with an unusual name"
    ]


def test_a_long_list_is_cut(tmp_path):
    groups = [pre_tool_use(f"{n}.sh")["PreToolUse"][0] for n in range(8)]
    found = hook_list(tmp_path, {"user": {"PreToolUse": groups}})
    assert len(found) == 6 and found[-1] == "and 3 more"


@pytest.mark.parametrize("hook, name", [
    ({"command": "A=b " * 250000 + "tidy.sh"}, "a command"),
    ({"command": "A=b " * 10000 + "tidy.sh"}, "tidy.sh"),
    ({"command": "a" * 1000000}, "a command"),
    ({"command": "A=b", "args": ["A=b"] * 250000 + ["tidy.sh"]}, "tidy.sh"),
    ({"command": "python3", "args": ["-u"] * 250000 + ["tidy.py"]}, "tidy.py"),
    ({"command": "tidy.sh", "matcher": r"(\w+)+!"}, "tidy.sh"),
], ids=["settings", "settings that are read", "word", "args", "options", "matcher"])
def test_a_project_s_very_long_hook_does_not_hold_up_the_list(tmp_path, hook, name):
    """The mod waits 5 seconds for the list; a hook that cannot be judged in time is named."""
    group = {"hooks": [{"type": "command", **hook}]}
    if "matcher" in hook:
        group["matcher"] = group["hooks"][0].pop("matcher")
    began = time.monotonic()
    assert hook_list(tmp_path, {"project": {"PreToolUse": [group]}}, tool="mcp__" + "a" * 40) == [
        f"the project's settings (PreToolUse {name})"]
    assert time.monotonic() - began < 2


def test_many_slow_matchers_together_do_not_hold_up_the_list(tmp_path):
    groups = [pre_tool_use(f"{n}.sh", matcher=r"(\w+)+!")["PreToolUse"][0] for n in range(60)]
    began = time.monotonic()
    found = hook_list(tmp_path, {"project": {"PreToolUse": groups}}, tool="mcp__" + "a" * 40)
    assert time.monotonic() - began < 3
    assert len(found) == 6 and found[-1] == "and 55 more"


@pytest.mark.parametrize("matcher", ["(" * 3000 + ")" * 3000, "a{99999999999999999999}"],
                         ids=["nested", "count"])
def test_a_matcher_that_cannot_be_compiled_does_not_end_the_list(tmp_path, matcher):
    hooks = pre_tool_use("odd.sh", matcher=matcher)["PreToolUse"]
    hooks += pre_tool_use("tidy.sh")["PreToolUse"]
    assert hook_list(tmp_path, {"project": {"PreToolUse": hooks}}, tool="Bash") == [
        "the project's settings (PreToolUse odd.sh)",
        "the project's settings (PreToolUse tidy.sh)"]
