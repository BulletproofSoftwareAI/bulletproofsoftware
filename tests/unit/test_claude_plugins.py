"""bp-claude-plugins, the offline plugin install from the image's seed (Task 4.2, M4 slice S5).

The program (images/workspace/rootfs/opt/bp/libexec/bp-claude-plugins) will run as bp (uid 7400)
at every start of the terminal (slice S9 wires it; nothing runs it yet). These tests load it
from the rootfs and run it in process with its Settings pointed at:
  - a real seed, built here by build/seed_marketplace.py from small staged trees
    (tests/unit/test_seed_marketplace.py's fixtures);
  - a fake `claude`: a Python program that records every argv, environment and working
    directory, keeps the marketplaces and installs it was given in a state file, answers the
    documented --json forms (Anthropic's plugins CLI reference: marketplace add and list,
    install, update, list with id, version, scope, enabled, installPath, readFromFolder, errors), and
    fails, lies or hangs where a test tells it to (a control file beside it).
The real binary's behaviour is the container suite's (tests/container/test_workspace_plugins.py).
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "libexec" / "bp-claude-plugins"
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO_ROOT / "build"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import seed_marketplace as sm  # noqa: E402
from test_seed_marketplace import plan, stage  # noqa: E402

# What Claude Code 2.1.317 printed in the -workspace image with no network (captured
# 2026-11-18, docs/m4-test-rules.md), byte for byte.
CAPTURED = Path(__file__).resolve().parent / "fixtures" / "claude-2.1.317"
NAMES = ["conductor-kernel", "conductor-dev", "context-guard", "governance",
         "bulletproof-orchestrator", "validation-gate", "bulletproof-compliance"]
# The plugins of the captured `plugin list` (2026-11-18, before the seed carried compliance's).
CAPTURED_NAMES = NAMES[:6]
CLAUDE_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/home/bp",
              "CLAUDE_CONFIG_DIR": "/data/claude", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}

FAKE = r'''
import json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))

def load(name, default):
    try:
        with open(os.path.join(HERE, name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return default

def save(name, data):
    with open(os.path.join(HERE, name), "w") as f:
        json.dump(data, f)

ctl = load("control.json", {})
state = load("state.json", {"markets": [], "installed": {}})
args = sys.argv[1:]
with open(os.path.join(HERE, "log.jsonl"), "a") as f:
    f.write(json.dumps({"argv": args, "env": dict(os.environ), "cwd": os.getcwd(),
                        "stdin_tty": os.isatty(0)}) + "\n")
if args[:2] == ["plugin", "marketplace"]:
    key = "marketplace " + args[2]
elif args[:2] == ["plugin", "install"]:
    key = "install " + args[2]
elif args[:2] == ["plugin", "update"]:
    key = "update " + args[2]
else:
    key = " ".join(args[:2])
time.sleep(ctl.get("sleep", {}).get(key, 0))
COMMAND = {"marketplace add": "marketplace-add"}.get(key, key.split(" ")[0])
def seed_version(pid):
    folder = os.path.join(state["markets"][0]["path"], "plugins", pid.split("@")[0])
    with open(os.path.join(folder, ".claude-plugin", "plugin.json")) as f:
        return folder, json.load(f)["version"]
def compact(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
if key in ctl.get("fail", {}):
    rc, message = ctl["fail"][key]
    print(compact({"command": COMMAND, "outcome": "failed", "message": message,
                   "failureCode": "test"}))
    print("\u2718 " + message, file=sys.stderr)
    sys.exit(rc)
if key == "marketplace add":
    if not any(m["path"] == args[3] for m in state["markets"]):
        state["markets"].append({"name": "bulletproof", "source": "directory", "path": args[3],
                                 "installLocation": args[3]})
    save("state.json", state)
    out = compact({"command": "marketplace-add", "outcome": ctl.get("add_outcome", "ok"),
                   "marketplace": "bulletproof",
                   "message": "Successfully added marketplace: bulletproof (declared in user settings)"})
elif key == "marketplace list":
    out = json.dumps(ctl.get("markets", state["markets"]), indent=2)
elif key.startswith("install "):
    # As 2.1.317: a plugin that is already installed keeps its recorded version.
    state["installed"].setdefault(args[2], seed_version(args[2])[1])
    save("state.json", state)
    out = compact({"command": "install", "outcome": "ok", "plugin": args[2], "pluginId": args[2],
                   "scope": "user",
                   "message": "Successfully installed plugin: " + args[2] + " (scope: user)"})
elif key.startswith("update "):
    old, new = state["installed"][args[2]], seed_version(args[2])[1]
    state["installed"][args[2]] = new
    save("state.json", state)
    out = compact({"command": "update", "outcome": "ok", "plugin": args[2], "pluginId": args[2],
                   "scope": "user",
                   "message": 'Plugin "%s" updated from %s to %s for scope user. Restart to apply '
                              'changes.' % (args[2].split("@")[0], old, new),
                   "updateOutcome": "updated", "oldVersion": old, "newVersion": new})
elif key == "plugin list":
    entries = []
    for pid, version in state["installed"].items():
        name = pid.split("@")[0]
        folder, in_seed = seed_version(pid)
        entry = {"id": pid, "version": version, "scope": "user", "enabled": True,
                 "installPath": os.path.join("/data/claude/plugins/cache/bulletproof", name, version),
                 "readFromFolder": folder, "folderVersion": in_seed}
        entry.update(ctl.get("patch", {}).get(name, {}))
        for drop in ctl.get("drop", {}).get(name, []):
            entry.pop(drop, None)
        entries.append(entry)
    entries += ctl.get("extra_entries", [])
    entries = [e for e in entries if e["id"].split("@")[0] not in ctl.get("hide", [])]
    out = json.dumps(entries, indent=2)
else:
    print("fake claude: unknown command " + " ".join(args), file=sys.stderr)
    sys.exit(1)
# Claude Code 2.1.317's own words (tests/unit/fixtures/claude-2.1.317), the seed's path and
# the plugin asked for put in; or a test's raw stdout.
if key in ctl.get("replay", {}):
    with open(ctl["replay"][key]) as f:
        text = f.read().replace("/opt/bp/claude-seed", ctl["seed"])
    if key.startswith("install "):
        text = text.replace("conductor-kernel@bulletproof", args[2])
    sys.stdout.write(text)
elif key in ctl.get("stdout", {}):
    sys.stdout.write(ctl["stdout"][key])
else:
    print(out)
if key in ctl.get("replay_stderr", {}):
    with open(ctl["replay_stderr"][key]) as f:
        sys.stderr.write(f.read())
sys.exit(ctl.get("exit", {}).get(key, 0))
'''


def load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mod():
    return load("bp_claude_plugins", SCRIPT)


@dataclasses.dataclass
class World:
    seed: Path
    bindir: Path
    claude: Path

    def control(self, **ctl) -> None:
        (self.bindir / "control.json").write_text(json.dumps(ctl))

    def record(self, **versions) -> None:
        """Another suite version's image recorded these versions (name with _ for -)."""
        path = self.bindir / "state.json"
        state = json.loads(path.read_text())
        for name, version in versions.items():
            state["installed"][f"{name.replace('_', '-')}@bulletproof"] = version
        path.write_text(json.dumps(state))

    def log(self) -> list[dict]:
        path = self.bindir / "log.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def argvs(self) -> list[list[str]]:
        return [e["argv"] for e in self.log()]


@pytest.fixture
def world(tmp_path) -> World:
    src = stage(tmp_path / "src")
    seed = tmp_path / "claude-seed"
    sm.build(src, seed, plan())
    bindir = tmp_path / "bin"
    bindir.mkdir()
    claude = bindir / "claude"
    claude.write_text(f"#!{sys.executable}\n" + FAKE)
    claude.chmod(0o755)
    return World(seed, bindir, claude)


def settings(mod, world: World, **kw):
    base = dict(claude=str(world.claude), seed=str(world.seed), uid=os.getuid(),
                owner=os.getuid(), timeout=20.0)
    base.update(kw)
    return mod.Settings(**base)


def expected_argvs(world: World) -> list[list[str]]:
    market = str(world.seed / "marketplace")
    return ([["plugin", "marketplace", "add", market, "--scope", "user", "--json"],
             ["plugin", "marketplace", "list", "--json"]]
            + [["plugin", "install", f"{n}@bulletproof", "--scope", "user", "--json"] for n in NAMES]
            + [["plugin", "list", "--json"]])


# --- the documented commands, and nothing else ---------------------------------------------


def test_it_runs_exactly_the_documented_commands_with_a_constant_environment(mod, world, capsys):
    assert mod.run(settings(mod, world)) == 0
    assert world.argvs() == expected_argvs(world)
    for entry in world.log():
        assert entry["env"] == CLAUDE_ENV or entry["env"] == {**CLAUDE_ENV, **_runtime_extras(entry)}
        assert entry["cwd"] == "/"
        assert entry["stdin_tty"] is False
    out = capsys.readouterr()
    lines = out.out.splitlines()
    assert lines and all(line.startswith("bp-claude-plugins: ") for line in lines), lines
    assert f"marketplace bulletproof is the seed at {world.seed / 'marketplace'}" in out.out
    for n in NAMES:
        assert f"installed {n}@bulletproof" in out.out
        assert f"{n}@bulletproof" in out.out and "loads in place from" in out.out
    assert lines[-1] == "bp-claude-plugins: 7 plugins installed at their locked versions, offline"
    assert out.err == ""


def _runtime_extras(entry: dict) -> dict:
    # macOS adds __CF_USER_TEXT_ENCODING to every process it starts; nothing else may appear.
    return {k: v for k, v in entry["env"].items() if k == "__CF_USER_TEXT_ENCODING"}


def test_the_program_constants_are_the_image_paths(mod):
    s = mod.Settings()
    assert (s.claude, s.seed, s.uid, s.owner) == ("/usr/local/bin/claude", "/opt/bp/claude-seed",
                                                  7400, 0)
    assert dict(s.env) == CLAUDE_ENV
    assert mod.MARKETPLACE == "bulletproof"
    assert SCRIPT.read_text().splitlines()[0] == "#!/usr/bin/python3 -I"
    assert os.access(SCRIPT, os.X_OK)


def test_a_hostile_environment_changes_nothing(mod, world, monkeypatch):
    """Proxy, config-directory, path and Python variables in the caller's environment reach
    neither the program's choices nor Claude Code."""
    decoy = world.bindir.parent / "decoy"
    decoy.mkdir()
    (decoy / "claude").write_text("#!/bin/sh\necho decoy >&2\nexit 9\n")
    (decoy / "claude").chmod(0o755)
    for key, value in {"HTTPS_PROXY": "http://evil:1", "https_proxy": "http://evil:1",
                       "CLAUDE_CONFIG_DIR": "/evil", "HOME": "/evil", "PATH": f"{decoy}:/bin",
                       "PYTHONPATH": "/evil", "ANTHROPIC_API_KEY": "sk-ant-not-a-key",
                       "CLAUDE_CODE_PLUGIN_CACHE_DIR": "/evil",
                       "CLAUDE_CODE_PLUGIN_SEED_DIR": "/evil"}.items():
        monkeypatch.setenv(key, value)
    assert mod.run(settings(mod, world)) == 0
    assert world.argvs() == expected_argvs(world)
    for entry in world.log():
        assert entry["env"] == {**CLAUDE_ENV, **_runtime_extras(entry)}


def test_a_repeat_run_succeeds(mod, world):
    assert mod.run(settings(mod, world)) == 0
    assert mod.run(settings(mod, world)) == 0
    assert world.argvs() == expected_argvs(world) * 2


def _update(name: str) -> list[str]:
    return ["plugin", "update", f"{name}@bulletproof", "--scope", "user", "--json"]


def test_plugins_recorded_at_another_version_are_updated_and_listed_again(mod, world, capsys):
    """After a suite upgrade (or a return to an older one) `plugin install` keeps the version
    recorded before: only those plugins are updated, in the seed's order, then listed again.
    The next start updates nothing."""
    assert mod.run(settings(mod, world)) == 0
    world.record(governance="99.0.0", conductor_dev="0.0.1", conductor_kernel="0.0.1")
    (world.bindir / "log.jsonl").unlink()
    capsys.readouterr()
    assert mod.run(settings(mod, world)) == 0, capsys.readouterr().err
    changed = ["conductor-kernel", "conductor-dev", "governance"]
    assert world.argvs() == (expected_argvs(world) + [_update(n) for n in changed]
                             + [["plugin", "list", "--json"]])
    out = capsys.readouterr().out
    versions = {p["name"]: p["version"]
                for p in json.loads(_manifest(world).read_text())["plugins"]}
    assert [line for line in out.splitlines() if ": updated " in line] == [
        f"bp-claude-plugins: updated {n}@bulletproof from {old} to {versions[n]}"
        for n, old in zip(changed, ["0.0.1", "0.0.1", "99.0.0"])]
    (world.bindir / "log.jsonl").unlink()
    assert mod.run(settings(mod, world)) == 0
    assert world.argvs() == expected_argvs(world)


def test_a_disabled_plugin_that_is_updated_is_still_refused(mod, world, capsys):
    assert mod.run(settings(mod, world)) == 0
    world.record(governance="0.0.1")
    world.control(patch={"governance": {"enabled": False}})
    assert mod.run(settings(mod, world)) == 1
    out = capsys.readouterr()
    assert "updated governance@bulletproof from 0.0.1" in out.out
    assert "governance@bulletproof is installed but not enabled" in out.err


@pytest.mark.parametrize("ctl, needle", [
    ({"fail": {"update conductor-kernel@bulletproof": [1, "Plugin not found"]}},
     "updating conductor-kernel@bulletproof failed (exit 1): Plugin not found"),
    ({"stdout": {"update conductor-kernel@bulletproof": "updated\n"}}, "unknown shape: updated"),
    ({"stdout": {"update conductor-kernel@bulletproof":
                 (CAPTURED / "update.stdout").read_text().replace("conductor-kernel", "governance")}},
     "unknown shape"),
])
def test_an_update_that_fails_or_answers_oddly_stops_there(mod, world, capsys, ctl, needle):
    assert mod.run(settings(mod, world)) == 0
    world.record(conductor_kernel="0.0.1", conductor_dev="0.0.1")
    (world.bindir / "log.jsonl").unlink()
    world.control(**ctl)
    assert mod.run(settings(mod, world)) == 1
    assert needle in capsys.readouterr().err
    assert world.argvs() == expected_argvs(world) + [_update("conductor-kernel")]


def test_the_captured_update_answer_is_accepted(mod, world, capsys):
    assert mod.run(settings(mod, world)) == 0
    world.record(conductor_kernel="0.6.1")
    world.control(seed=str(world.seed), replay={
        "update conductor-kernel@bulletproof": str(CAPTURED / "update.stdout")})
    assert mod.run(settings(mod, world)) == 0, capsys.readouterr().err


def test_it_takes_no_argument_and_runs_only_as_bp(mod, world, capsys):
    assert mod.main(["--seed", "/tmp"]) == 2
    assert "takes no argument" in capsys.readouterr().err
    assert mod.run(settings(mod, world, uid=os.getuid() + 1)) == 2
    assert f"runs as uid {os.getuid() + 1} only" in capsys.readouterr().err
    assert world.log() == []


def test_the_program_refuses_to_run_as_anyone_but_bp():
    """As a process, here (not uid 7400): exit 2 before anything else."""
    for argv in ([], ["x"]):
        proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *argv],
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2, proc.stderr
        assert proc.stdout == ""
    assert "runs as uid 7400 only" in proc.stderr or "takes no argument" in proc.stderr


# --- a missing or damaged seed, a missing Claude Code ---------------------------------------


def test_missing_claude_code_is_exit_1_and_runs_nothing(mod, world, capsys):
    world.claude.unlink()
    assert mod.run(settings(mod, world)) == 1
    assert "Claude Code is not installed" in capsys.readouterr().err
    (world.bindir / "claude").write_text("not executable")
    assert mod.run(settings(mod, world)) == 1
    assert world.log() == []


def _manifest(world: World) -> Path:
    return world.seed / "manifest.json"


def _edit_manifest(change):
    def apply(world: World) -> None:
        path = _manifest(world)
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))
    return apply


def _link_manifest(world: World) -> None:
    real = world.seed.parent / "manifest.json"
    _manifest(world).rename(real)
    os.symlink(real, _manifest(world))


DAMAGED = {
    "link": (_link_manifest, "cannot open the seed manifest"),
    "group-writable": (lambda w: _manifest(w).chmod(0o664), "not root's and read-only"),
    "not-json": (lambda w: _manifest(w).write_text("{"), "is not JSON"),
    "schema": (_edit_manifest(lambda d: d.update(schema="x")), "schema is not"),
    "other-marketplace": (_edit_manifest(lambda d: d["marketplace"].update(name="evil")),
                          "does not name the marketplace"),
    "marketplace-not-object": (_edit_manifest(lambda d: d.update(marketplace="bulletproof")),
                               "does not name the marketplace"),
    "files-not-object": (_edit_manifest(lambda d: d.update(files=[])), "lists no plugins or no files"),
    "file-entry-malformed": (_edit_manifest(lambda d: d["files"].update(x=1)),
                             "malformed file entry"),
    "no-plugins": (_edit_manifest(lambda d: d.update(plugins=[])), "lists no plugins"),
    "duplicate": (_edit_manifest(lambda d: d["plugins"].append(dict(d["plugins"][0]))),
                  "lists a plugin twice"),
    "path-elsewhere": (_edit_manifest(lambda d: d["plugins"][0].update(path="../../etc")),
                       "malformed plugin entry"),
    "odd-name": (_edit_manifest(lambda d: d["plugins"][0].update(
        name="x;rm", path="marketplace/plugins/x;rm")), "malformed plugin entry"),
    "missing": (lambda w: _manifest(w).unlink(), "cannot open the seed manifest"),
}


@pytest.mark.parametrize("case", sorted(DAMAGED))
def test_a_damaged_seed_manifest_is_exit_2_and_runs_nothing(mod, world, capsys, case):
    change, needle = DAMAGED[case]
    change(world)
    assert mod.run(settings(mod, world)) == 2
    assert needle in capsys.readouterr().err
    assert world.log() == []


def test_a_manifest_someone_else_owns_is_refused(mod, world, capsys):
    assert mod.run(settings(mod, world, owner=os.getuid() + 1)) == 2
    assert "not root's and read-only" in capsys.readouterr().err
    assert world.log() == []


# --- failures of Claude Code ----------------------------------------------------------------


def test_a_failed_marketplace_add_installs_nothing(mod, world, capsys):
    world.control(fail={"marketplace add": [1, "blocked by enterprise policy"]})
    assert mod.run(settings(mod, world)) == 1
    err = capsys.readouterr().err
    assert "adding the marketplace" in err and "blocked by enterprise policy" in err
    assert world.argvs() == expected_argvs(world)[:1]


def test_a_failed_outcome_with_exit_0_is_a_failure(mod, world, capsys):
    world.control(add_outcome="failed")
    assert mod.run(settings(mod, world)) == 1
    assert world.argvs() == expected_argvs(world)[:1]


@pytest.mark.parametrize("markets", [
    [{"name": "bulletproof", "source": "github", "repo": "BulletproofSoftwareAI/bulletproof-marketplace"}],
    [{"name": "bulletproof", "source": "directory", "path": "/tmp/elsewhere"}],
    [],
    "twice",
])
def test_a_marketplace_named_bulletproof_that_is_not_the_seed_is_refused(mod, world, capsys,
                                                                          markets):
    if markets == "twice":
        markets = [{"name": "bulletproof", "source": "directory", "path": str(world.seed / "marketplace")}] * 2
    world.control(markets=markets)
    assert mod.run(settings(mod, world)) == 1
    err = capsys.readouterr().err
    assert "the marketplace bulletproof is not the seed" in err
    assert "claude plugin marketplace remove bulletproof" in err
    assert world.argvs() == expected_argvs(world)[:2]


def test_an_install_failure_stops_at_that_plugin(mod, world, capsys):
    world.control(fail={"install governance@bulletproof": [1, "Plugin not found"]})
    assert mod.run(settings(mod, world)) == 1
    err = capsys.readouterr().err
    assert "installing governance@bulletproof failed (exit 1): Plugin not found" in err
    assert world.argvs() == expected_argvs(world)[:6]


def test_a_command_that_hangs_is_a_failure(mod, world, capsys):
    world.control(sleep={"install context-guard@bulletproof": 5})
    assert mod.run(settings(mod, world, timeout=1.0)) == 1
    assert "did not finish in 1 s" in capsys.readouterr().err


def test_claude_code_messages_are_one_flat_line(mod, world, capsys):
    world.control(fail={"marketplace add": [1, "bad\x1b[31m red\nsecond line\x07" + "x" * 500]})
    assert mod.run(settings(mod, world)) == 1
    err = capsys.readouterr().err
    assert "\x1b" not in err and "\x07" not in err
    assert err.count("\n") == 1 and err.rstrip().endswith("...")


# --- Claude Code 2.1.317's own answers (captured) --------------------------------------------


def captured(name: str) -> str:
    return (CAPTURED / name).read_text()


def test_the_captured_answers_are_one_json_document_each(mod):
    """2.1.317 prints each --json answer as the whole of stdout: one line for add, install
    and update, an indented array for the lists, whose last line alone ("]") is no JSON (what S5's
    last-line reading stopped at)."""
    for name in ("marketplace-add.stdout", "marketplace-add-again.stdout", "install.stdout",
                 "install-again.stdout", "install-failed.stdout", "update.stdout",
                 "marketplace-add-failed.stdout"):
        text = captured(name)
        assert text.count("\n") == 1 and text.endswith("}\n"), name
        assert isinstance(mod.json_output(text), dict), name
    assert mod.json_output(captured("marketplace-add.stdout"))["command"] == "marketplace-add"
    assert mod.json_output(captured("install.stdout"))["pluginId"] == "conductor-kernel@bulletproof"
    failed = mod.json_output(captured("install-failed.stdout"))
    assert (failed["outcome"], failed["failureCode"]) == ("failed", "not_found")
    assert mod.json_output(captured("marketplace-list-none.stdout")) == []
    [market] = mod.json_output(captured("marketplace-list.stdout"))
    assert market == {"name": "bulletproof", "source": "directory",
                      "path": "/opt/bp/claude-seed/marketplace",
                      "installLocation": "/opt/bp/claude-seed/marketplace"}
    plugins = mod.json_output(captured("plugin-list.stdout"))
    assert sorted(e["id"] for e in plugins) == sorted(f"{n}@bulletproof" for n in CAPTURED_NAMES)
    assert all(e["scope"] == "user" and e["enabled"] is True and e["readFromFolder"]
               .startswith("/opt/bp/claude-seed/marketplace/plugins/") for e in plugins)
    for name in ("marketplace-list.stdout", "plugin-list.stdout"):
        assert captured(name).rstrip().splitlines()[-1] == "]"


@pytest.mark.parametrize("again", [False, True], ids=["first-start", "next-start"])
def test_a_run_on_the_captured_answers_succeeds(mod, world, capsys, again):
    """The fake replays 2.1.317's own add, marketplace list and install answers (the seed's
    path and the plugin's id put in); a repeat start's "already on disk" and "already
    installed" answers pass as well."""
    world.control(seed=str(world.seed), replay={
        "marketplace add": str(CAPTURED / ("marketplace-add-again.stdout" if again
                                           else "marketplace-add.stdout")),
        "marketplace list": str(CAPTURED / "marketplace-list.stdout"),
        **{f"install {n}@bulletproof": str(CAPTURED / ("install-again.stdout" if again
                                                       else "install.stdout"))
           for n in NAMES}})
    assert mod.run(settings(mod, world)) == 0, capsys.readouterr()
    assert world.argvs() == expected_argvs(world)
    assert capsys.readouterr().out.splitlines()[-1] == (
        "bp-claude-plugins: 7 plugins installed at their locked versions, offline")


def test_a_captured_failure_is_reported_in_claude_code_s_words(mod, world, capsys):
    world.control(seed=str(world.seed),
                  replay={"install governance@bulletproof": str(CAPTURED / "install-failed.stdout")},
                  replay_stderr={"install governance@bulletproof":
                                 str(CAPTURED / "install-failed.stderr")},
                  exit={"install governance@bulletproof": 1})
    assert mod.run(settings(mod, world)) == 1
    err = capsys.readouterr().err
    assert "installing governance@bulletproof failed (exit 1): Plugin \"nonexistent-zz\" not " \
           "found in marketplace" in err, err
    assert world.argvs() == expected_argvs(world)[:6]


OK_ADD = captured("marketplace-add.stdout")
ODD_SHAPES = {
    "add-progress-line-first": ("marketplace add", "Adding marketplace...\n" + OK_ADD, 1,
                                "unknown shape"),
    "add-nothing": ("marketplace add", "", 1, "unknown shape: nothing"),
    "add-text-after": ("marketplace add", OK_ADD + "done\n", 1, "unknown shape"),
    "add-another-command": ("marketplace add", OK_ADD.replace("marketplace-add", "install"), 1,
                            "unknown shape"),
    "add-no-outcome": ("marketplace add", '{"command":"marketplace-add"}\n', 1, "unknown shape"),
    "add-a-list": ("marketplace add", "[]\n", 1, "unknown shape"),
    "install-another-plugin": ("install conductor-kernel@bulletproof",
                               captured("install.stdout").replace("conductor-kernel", "governance"),
                               3, "unknown shape"),
    "list-last-line-only": ("marketplace list", 'Listing...\n[{"name": "bulletproof"}]\n', 2,
                            "printed no JSON list"),
    "list-an-object": ("marketplace list", "{}\n", 2, "printed no JSON list"),
    "list-of-strings": ("marketplace list", '["bulletproof"]\n', 2, "printed no JSON list"),
    "list-cut-short": ("marketplace list", "[\n  {\n", 2, "printed no JSON list"),
    # The runs: marketplace add and list, one install per plugin, then plugin list.
    "plugins-two-documents": ("plugin list", "[]\n[]\n", 3 + len(NAMES), "printed no JSON list"),
}


@pytest.mark.parametrize("key, stdout, runs, needle", list(ODD_SHAPES.values()),
                         ids=list(ODD_SHAPES))
def test_an_answer_of_an_unknown_shape_is_refused(mod, world, capsys, key, stdout, runs, needle):
    """Strict reading: an answer that is not exactly the pinned version's shape stops the
    install there (exit 1), with what Claude Code printed shown on one line."""
    world.control(stdout={key: stdout})
    assert mod.run(settings(mod, world)) == 1
    err = capsys.readouterr().err
    assert needle in err and err.count("\n") == 1, err
    assert world.argvs() == expected_argvs(world)[:runs]


# --- what got installed --------------------------------------------------------------------

LIST_BREAKS = {
    "wrong-version": ({"patch": {"governance": {"version": "0.3.5"}}},
                      "governance@bulletproof is installed at version '0.3.5'"),
    "disabled": ({"patch": {"context-guard": {"enabled": False}}}, "installed but not enabled"),
    "load-errors": ({"patch": {"validation-gate": {"errors": ["path escapes plugin directory"]}}},
                    "has load errors: path escapes plugin directory"),
    "loads-elsewhere": ({"patch": {"conductor-dev": {"readFromFolder": "/data/claude/x"}}},
                        "conductor-dev@bulletproof loads from '/data/claude/x'"),
    "folder-version": ({"patch": {"conductor-kernel": {"folderVersion": "0.2.9"}}},
                       "loads version '0.2.9' from the seed"),
    "project-scope": ({"patch": {"governance": {"scope": "project"}}},
                      "governance@bulletproof is not installed at user scope"),
    "not-listed": ({"hide": ["bulletproof-orchestrator"]},
                   "bulletproof-orchestrator@bulletproof is not installed at user scope"),
    "copy-missing": ({"drop": {"governance": ["readFromFolder"]}},
                     "governance@bulletproof is installed at /data/claude/plugins/cache/"),
}


@pytest.mark.parametrize("case", sorted(LIST_BREAKS))
def test_an_installed_plugin_that_is_not_the_seed_is_reported(mod, world, capsys, case):
    ctl, needle = LIST_BREAKS[case]
    world.control(**ctl)
    assert mod.run(settings(mod, world)) == 1
    assert needle in capsys.readouterr().err


def _copy(world: World, name: str) -> Path:
    target = world.bindir.parent / "cache" / name
    shutil.copytree(world.seed / "marketplace" / "plugins" / name, target)
    world.control(drop={name: ["readFromFolder", "folderVersion"]},
                  patch={name: {"installPath": str(target)}})
    return target


def test_a_copied_install_equal_to_the_seed_passes(mod, world, capsys):
    _copy(world, "validation-gate")
    assert mod.run(settings(mod, world)) == 0
    assert "validation-gate@bulletproof 0.5.0 loads from a copy at" in capsys.readouterr().out


@pytest.mark.parametrize("change, needle", [
    (lambda t: (t / "hooks" / "run.sh").write_text("#!/bin/sh\nexit 1\n"), "hooks/run.sh differs"),
    (lambda t: (t / "hooks" / "more.sh").write_text("x"), "hooks/more.sh is not in the seed"),
    (lambda t: (t / "README.md").unlink(), "README.md is missing"),
    (lambda t: os.symlink("/etc/passwd", t / "passwd"), "passwd is not a regular file"),
])
def test_a_copied_install_that_differs_from_the_seed_is_reported(mod, world, capsys, change,
                                                                  needle):
    change(_copy(world, "governance"))
    assert mod.run(settings(mod, world)) == 1
    err = capsys.readouterr().err
    assert "governance@bulletproof is installed at" in err and needle in err


def test_an_install_path_equal_to_the_seed_is_in_place(mod, world, capsys):
    folder = str(world.seed / "marketplace" / "plugins" / "context-guard")
    world.control(drop={"context-guard": ["readFromFolder"]},
                  patch={"context-guard": {"installPath": folder}})
    assert mod.run(settings(mod, world)) == 0
    assert f"context-guard@bulletproof 3.10.1 loads in place from {folder}" in capsys.readouterr().out


# --- the source ----------------------------------------------------------------------------


def test_the_source_reads_no_environment_and_runs_no_shell():
    tree = ast.parse(SCRIPT.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("environ", "getenv", "environb", "putenv", "system",
                                     "popen", "execv", "execve", "spawnv"), node.attr
        if isinstance(node, ast.Name):
            assert node.id not in ("exec", "eval", "__import__", "compile"), node.id
        if isinstance(node, ast.keyword) and node.arg == "shell":
            assert isinstance(node.value, ast.Constant) and node.value.value is False
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module]
            assert set(names) <= {"dataclasses", "hashlib", "json", "os", "stat", "subprocess",
                                  "sys"}, names
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
             and n.func.value.id == "subprocess"]
    assert [c.func.attr for c in calls] == ["run"]
