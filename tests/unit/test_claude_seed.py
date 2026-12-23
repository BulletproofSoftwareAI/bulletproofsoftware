"""bp-claude-seed and the seed settings (Task 4.3, M4 slice S7), offline.

The program (images/workspace/rootfs/opt/bp/libexec/bp-claude-seed) merges the image's seed
(/opt/bp/claude-seed/settings.json, root's) into bp's Claude Code user settings
(/data/claude/settings.json) at every start of the terminal, as bp (uid 7400), before the plugin
install and before ttyd (slice S9 wires it; nothing runs it yet). The rules it keeps:
  - a key absent from the user's file is added, at any depth (nested objects merge by key);
  - a key present in the user's file is never changed, at any depth, whatever its value
    (null, false, "", [], {} included); a list that is not a hooks list is the user's whole;
  - a hooks list (settings `hooks.<event>`) gains a seed entry only when no entry of the
    user's list has the same command;
  - a key the user deleted comes back at the next start because it is absent: that is the
    rule, not an accident. To keep a seed value away, set the key to a value of your own;
  - nothing to add means nothing is written: the file keeps its bytes, inode, mode and mtime;
  - a write is a temp file in the same directory (mode 0600), fsync, rename, fsync of the
    directory; the target is only ever replaced by that rename;
  - a target that is a link or not a regular file, or holds invalid JSON or a non-object, is
    refused (exit 1, one stderr line) and left untouched.

The tests load the program from the rootfs and run it in process with its Settings pointed at a
temporary directory and this test's uid; a few run it as a real process. The image's behaviour
is the container suite's (tests/container/test_workspace_settings.py).
"""

from __future__ import annotations

import ast
import dataclasses
import errno
import hashlib
import importlib.machinery
import importlib.util
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTFS = REPO_ROOT / "images" / "workspace" / "rootfs"
SCRIPT = ROOTFS / "opt" / "bp" / "libexec" / "bp-claude-seed"
SEED = ROOTFS / "opt" / "bp" / "claude-seed" / "settings.json"
MANAGED = ROOTFS / "etc" / "claude-code" / "managed-settings.json"
DOCKERFILE = REPO_ROOT / "images" / "workspace" / "Dockerfile"
SEED_PLAN = REPO_ROOT / "build" / "components" / "claude-seed.json"
TEMP_NAME = re.compile(r"^\.settings\.json\.bp-claude-seed\.[0-9a-f]{16}\.tmp$")
sys.dont_write_bytecode = True

# What the seed holds in this slice, and where each value comes from (docs/m4-test-rules.md, S7):
# - statusLine: context-guard docs/INSTALL.md:45-58 at fa35b396 (the shape
#   {"type": "command", "command": "<plugin-path>/scripts/statusline.sh"}, set in
#   $CLAUDE_CONFIG_DIR/settings.json); Anthropic's settings reference, `statusLine` (an object
#   with type "command" and a command string, any settings file). <plugin-path> is the seed's
#   own directory: a relative-path plugin of a marketplace added from a local directory loads in
#   place (S0 facts, claim 4), and S5 lists context-guard at marketplace/plugins/context-guard.
# - env.CONTEXT_GUARD_STATE_DIR: context-guard docs/CONFIGURATION.md:10 and hooks/state_dir.sh:13-26
#   (the default ${CLAUDE_CONFIG_DIR}/context-guard/state, made explicit).
# - env.GOVERNANCE_DATA_DIR: governance docs/CONFIGURATION.md:26 and :72, hooks/lib/data-dir.sh:12-13,
#   governance/lib/paths.py:122-124 at bb6a65dc (first match wins); the directory name is the
#   plugin's own fallback, ${CLAUDE_CONFIG_DIR}/governance (paths.py:18, data-dir.sh:28), and
#   README.md:66-72 says to set it outside plugins/data/ so an uninstall cannot delete the audit
#   trail, before the first session.
# - env itself: S0 facts, claim 2 (an object of string to string; settings env reaches every
#   subprocess Claude Code starts, claim 12).
STATUS_COMMAND = "/opt/bp/claude-seed/marketplace/plugins/context-guard/scripts/statusline.sh"
EXPECTED_SEED = {
    "statusLine": {"type": "command", "command": STATUS_COMMAND},
    "env": {
        "CONTEXT_GUARD_STATE_DIR": "/data/claude/context-guard/state",
        "GOVERNANCE_DATA_DIR": "/data/claude/governance",
    },
}

# Settings keys that would weaken a control, whatever file holds them. None may be in the seed at
# any depth. From S0 facts, claim 2 (and claim 8's skipWebFetchPreflight), plus the plugin and
# MCP keys a seed must not set before their slices (S11, S12).
NEVER_KEYS = {
    "disableAllHooks", "allowManagedHooksOnly", "strictKnownMarketplaces", "blockedMarketplaces",
    "extraKnownMarketplaces", "allowedMcpServers", "deniedMcpServers", "allowManagedMcpServersOnly",
    "mcpServers", "enabledMcpjsonServers", "enableAllProjectMcpServers", "permissions",
    "disableBypassPermissionsMode", "forceLoginMethod", "forceLoginOrgUUID", "apiKeyHelper",
    "skipWebFetchPreflight", "autoUpdatesChannel", "enabledPlugins",
}
# Variables the seed's env must never set: the Anthropic credential and endpoint (the ruling:
# subscription only), the proxy, the config and home directories, governance's interpreter and
# secrets helper (S5 and S6: no GOVERNANCE_PYTHON anywhere), Qdrant's key and URL (N8).
NEVER_ENV = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CONFIG_DIR", "HOME",
    "NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "GOVERNANCE_PYTHON",
    "GOVERNANCE_SECRETS_HELPER", "QDRANT_API_KEY", "QDRANT_URL", "NODE_EXTRA_CA_CERTS",
    "CLAUDE_CODE_CERT_STORE",
}
SECRET_NAME = re.compile(r"(?i)(key|token|secret|password|passwd|credential)s?$")
# Keys whose value Claude Code runs as a program, by shape rather than by a list of names: any
# key named `command` (statusLine, hooks entries) and any key ending in Helper, Refresh or Export.
# Every such value in the seed must be an absolute path under /opt/bp, where the image's build
# lets no user of the image write (Dockerfile, the ownership search over /opt/bp and /usr); the
# container suite checks each one is root's in the image.
COMMAND_KEY = re.compile(r"(?:^command|Helper|Refresh|Export)$")


def load():
    loader = importlib.machinery.SourceFileLoader("bp_claude_seed", str(SCRIPT))
    spec = importlib.util.spec_from_loader("bp_claude_seed", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture()
def cs():
    return load()


@dataclasses.dataclass
class Place:
    settings: object
    seed: Path
    dir: Path
    target: Path

    def write_seed(self, data) -> None:
        self.seed.write_text(json.dumps(data))
        os.chmod(self.seed, 0o644)

    def write_user(self, data, *, raw: str | bytes | None = None, mode: int = 0o600) -> None:
        if raw is None:
            raw = json.dumps(data, indent=2)
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        self.target.write_bytes(raw)
        os.chmod(self.target, mode)

    def user(self):
        return json.loads(self.target.read_text(encoding="utf-8"))

    def leftovers(self) -> list[str]:
        return sorted(n for n in os.listdir(self.dir) if n != "settings.json")


@pytest.fixture()
def place(cs, tmp_path):
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    data = tmp_path / "claude"
    data.mkdir(mode=0o700)
    os.chmod(data, 0o700)
    p = Place(settings=None, seed=seed_dir / "settings.json", dir=data,
              target=data / "settings.json")
    # The settings rules alone: no judge seed (judge_place, below, adds it).
    p.settings = cs.Settings(source=str(p.seed), target=str(p.target), uid=os.getuid(),
                             owner=os.getuid(), judge_source=None)
    p.write_seed(EXPECTED_SEED)
    return p


def run(cs, place, capsys, *args):
    rc = cs.main(list(args), place.settings)
    out, err = capsys.readouterr()
    return rc, out, err


def snapshot(path: Path):
    st = os.lstat(path)
    return (path.read_bytes() if stat.S_ISREG(st.st_mode) else None, st.st_ino, st.st_mode,
            st.st_mtime_ns, st.st_size)


# --- the merge rules ------------------------------------------------------------------------


def test_statusline_configured(cs, place, capsys):
    """No user file: the program writes the whole seed, statusLine included, mode 0600, and
    says so in one line naming what it added."""
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    assert place.user() == EXPECTED_SEED
    assert place.user()["statusLine"] == {"type": "command", "command": STATUS_COMMAND}
    assert stat.S_IMODE(os.stat(place.target).st_mode) == 0o600
    assert out.count("\n") == 1 and out.startswith("bp-claude-seed: ")
    for k in ("statusLine", "env"):
        assert k in out
    assert place.leftovers() == []


def test_absent_keys_are_added_at_every_depth(cs, place, capsys):
    place.write_seed({"a": 1, "b": {"c": 2, "d": {"e": 3, "f": {"g": 4, "h": 5}}}})
    place.write_user({"x": 0, "b": {"d": {"e": "mine", "f": {"g": "mine too"}}}})
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    assert place.user() == {"x": 0, "a": 1,
                            "b": {"c": 2, "d": {"e": "mine", "f": {"g": "mine too", "h": 5}}}}
    for path in ("a", "b.c", "b.d.f.h"):
        assert path in out, out
    for path in ("b.d.e", "b.d.f.g", "x"):
        assert path not in out.split(": added ", 1)[1].strip().split(", "), out


@pytest.mark.parametrize("mine", [None, False, True, 0, 7, "", "off", [], [1, 2], {}, 1.5])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_present_keys_are_never_changed_at_any_depth(cs, place, capsys, mine, depth):
    """Whatever the user put there, of whatever type, stays exactly as it is; only absent
    siblings are added. An empty object is present (it gains only absent keys inside it)."""
    seed_leaf = {"type": "command", "command": "seed"}
    seed, user = {"k": seed_leaf, "other": "seed"}, {"k": mine}
    for _ in range(depth - 1):
        seed, user = {"n": seed, "sibling": 1}, {"n": user}
    place.write_seed(seed)
    place.write_user(user)
    rc, _out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    got = place.user()
    inner = got
    for _ in range(depth - 1):
        assert inner["sibling"] == 1
        inner = inner["n"]
    assert inner["other"] == "seed"
    if mine == {}:
        assert inner["k"] == seed_leaf
    else:
        assert inner["k"] == mine and type(inner["k"]) is type(mine)


def test_a_present_object_gains_only_its_absent_keys(cs, place, capsys):
    place.write_user({"statusLine": {"type": "command", "command": "/home/bp/mine.sh",
                                     "padding": 3},
                      "env": {"GOVERNANCE_DATA_DIR": "/work/gov", "FOO": "bar"}})
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    assert place.user() == {
        "statusLine": {"type": "command", "command": "/home/bp/mine.sh", "padding": 3},
        "env": {"GOVERNANCE_DATA_DIR": "/work/gov", "FOO": "bar",
                "CONTEXT_GUARD_STATE_DIR": "/data/claude/context-guard/state"}}
    assert "env.CONTEXT_GUARD_STATE_DIR" in out and "statusLine" not in out


def test_a_list_that_is_not_hooks_is_the_users_whole(cs, place, capsys):
    place.write_seed({"a": [1, 2, 3], "b": {"c": ["x"]}})
    place.write_user({"a": [9], "b": {"c": []}})
    rc, out, err = run(cs, place, capsys)
    assert (rc, err, out.split(": ", 1)[1].strip()) == (0, "", f"{place.target}: nothing to add")
    assert place.user() == {"a": [9], "b": {"c": []}}


def test_settings_merge_keeps_user_values(cs, place, capsys):
    """A user's file after a first start: own values, own keys, and a seed key changed. A second
    start changes nothing in it, byte for byte."""
    assert run(cs, place, capsys)[0] == 0
    user = place.user()
    user["statusLine"]["command"] = "/home/bp/bin/my-status"
    user["env"]["GOVERNANCE_DATA_DIR"] = "/data/claude/gov-elsewhere"
    user["permissions"] = {"allow": ["Bash(ls:*)"]}
    user["model"] = "whatever-the-user-likes"
    place.write_user(user, raw=json.dumps(user, separators=(",", ":")))
    before = snapshot(place.target)
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "") and "nothing to add" in out
    assert snapshot(place.target) == before


def test_a_deleted_key_comes_back_because_it_is_absent(cs, place, capsys):
    """The rule: the program cannot tell a key the user deleted from one never there, so a
    deleted seed key is added again at the next start. Set it to a value to keep it yours."""
    assert run(cs, place, capsys)[0] == 0
    user = place.user()
    del user["statusLine"]
    del user["env"]["CONTEXT_GUARD_STATE_DIR"]
    place.write_user(user)
    rc, out, _ = run(cs, place, capsys)
    assert rc == 0 and "statusLine" in out and "env.CONTEXT_GUARD_STATE_DIR" in out
    assert place.user() == EXPECTED_SEED
    user = place.user()
    user["statusLine"] = None
    user["env"]["CONTEXT_GUARD_STATE_DIR"] = ""
    place.write_user(user)
    before = snapshot(place.target)
    rc, out, _ = run(cs, place, capsys)
    assert rc == 0 and "nothing to add" in out
    assert snapshot(place.target) == before
    assert place.user()["statusLine"] is None


# --- hooks ----------------------------------------------------------------------------------


def group(command: str, matcher: str = "Bash", **extra) -> dict:
    return {"matcher": matcher, "hooks": [{"type": "command", "command": command, **extra}]}


def test_hooks_absent_are_added_whole(cs, place, capsys):
    place.write_seed({"hooks": {"PreToolUse": [group("/opt/x pre")],
                                "SessionStart": [group("/opt/x start", "")]}})
    place.write_user({"hooks": {"Stop": [group("mine stop", "")]}})
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    assert place.user() == {"hooks": {"Stop": [group("mine stop", "")],
                                      "PreToolUse": [group("/opt/x pre")],
                                      "SessionStart": [group("/opt/x start", "")]}}
    assert "hooks.PreToolUse" in out and "hooks.SessionStart" in out


def test_a_hooks_list_gains_an_entry_only_without_the_same_command(cs, place, capsys):
    """The user's list keeps its entries and order; the seed's entry is appended only if no
    entry of the list has its command, whatever the matcher, type or timeout around it."""
    place.write_seed({"hooks": {"PreToolUse": [group("/opt/a"), group("/opt/b", "Write")]}})
    mine = [group("/opt/a", "Edit", timeout=5), group("user's own")]
    place.write_user({"hooks": {"PreToolUse": mine}})
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    assert place.user()["hooks"]["PreToolUse"] == [*mine, group("/opt/b", "Write")]
    assert out.count("hooks.PreToolUse") == 1
    before = snapshot(place.target)
    rc, out, _ = run(cs, place, capsys)
    assert rc == 0 and "nothing to add" in out and snapshot(place.target) == before


def test_a_seed_entry_brings_only_its_missing_commands(cs, place, capsys):
    two = {"matcher": "", "hooks": [{"type": "command", "command": "/opt/one"},
                                    {"type": "command", "command": "/opt/two"}]}
    place.write_seed({"hooks": {"PreToolUse": [two]}})
    place.write_user({"hooks": {"PreToolUse": [group("/opt/two", "")]}})
    assert run(cs, place, capsys)[0] == 0
    assert place.user()["hooks"]["PreToolUse"] == [
        group("/opt/two", ""), {"matcher": "", "hooks": [{"type": "command", "command": "/opt/one"}]}]


@pytest.mark.parametrize("mine", [
    {"hooks": None}, {"hooks": []}, {"hooks": "off"}, {"hooks": {"PreToolUse": None}},
    {"hooks": {"PreToolUse": {"not": "a list"}}}, {"hooks": {"PreToolUse": "x"}},
])
def test_hooks_of_another_shape_are_the_users(cs, place, capsys, mine):
    place.write_seed({"hooks": {"PreToolUse": [group("/opt/a")]}})
    place.write_user(mine)
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "") and "nothing to add" in out
    assert place.user() == mine


def test_the_hooks_rule_is_only_the_top_level_hooks_key(cs, place, capsys):
    """A list under some other key named hooks is a plain list: the user's whole."""
    place.write_seed({"x": {"hooks": {"E": [group("/opt/a")]}}})
    place.write_user({"x": {"hooks": {"E": [group("user")]}}})
    rc, out, _ = run(cs, place, capsys)
    assert rc == 0 and "nothing to add" in out
    assert place.user() == {"x": {"hooks": {"E": [group("user")]}}}


def test_user_hook_entries_of_odd_shapes_still_count_and_survive(cs, place, capsys):
    place.write_seed({"hooks": {"PreToolUse": [group("/opt/a")]}})
    odd = ["text", 3, {"hooks": "x"}, {"hooks": [None, {"command": 5}]}, {"command": "/opt/a"}]
    place.write_user({"hooks": {"PreToolUse": odd}})
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "") and "nothing to add" in out
    assert place.user()["hooks"]["PreToolUse"] == odd


# --- idempotence and the write --------------------------------------------------------------


def test_a_second_start_changes_nothing(cs, place, capsys):
    assert run(cs, place, capsys)[0] == 0
    before = snapshot(place.target)
    for _ in range(2):
        rc, out, err = run(cs, place, capsys)
        assert (rc, err) == (0, "") and out.strip().endswith("nothing to add")
        assert snapshot(place.target) == before
    assert place.leftovers() == []


def test_an_unchanged_file_keeps_its_bytes_and_mode_even_if_not_0600(cs, place, capsys):
    """Nothing to add means the file is not touched at all: no reformatting, no chmod."""
    raw = '{"env":{"GOVERNANCE_DATA_DIR":"/x","CONTEXT_GUARD_STATE_DIR":"/y"},  "statusLine":1}'
    place.write_user(None, raw=raw, mode=0o640)
    before = snapshot(place.target)
    rc, out, _ = run(cs, place, capsys)
    assert rc == 0 and "nothing to add" in out
    assert snapshot(place.target) == before


@pytest.mark.parametrize("mode", [0o600, 0o644, 0o666, 0o400])
def test_a_write_is_mode_0600_whatever_the_umask(cs, place, capsys, mode):
    place.write_user({"other": True}, mode=mode)
    old = os.umask(0)
    try:
        rc, _out, err = run(cs, place, capsys)
    finally:
        os.umask(old)
    assert (rc, err) == (0, "")
    st = os.stat(place.target)
    assert stat.S_IMODE(st.st_mode) == 0o600 and st.st_uid == os.getuid()
    assert place.user() == {"other": True, **EXPECTED_SEED}


def test_unicode_and_numbers_round_trip(cs, place, capsys):
    mine = {"name": "Zoë ✓ 中文", "big": 123456789012345678901234567890, "f": 0.1, "neg": -2.5e-7,
            "esc": "line\nbreak \"quoted\" \\ back"}
    place.write_user(mine)
    assert run(cs, place, capsys)[0] == 0
    got = place.user()
    for k, v in mine.items():
        assert got[k] == v and type(got[k]) is type(v), k


def test_a_lone_surrogate_escape_is_carried_through_unchanged(cs, place, capsys):
    """A lone surrogate escape is valid JSON (Claude Code's parser and the program's reader both
    take it). A rewrite keeps it as the same escape, in a value and in a key, and the file stays
    valid UTF-8; other text keeps the UTF-8 it was written in. The next start reads it back and
    has nothing to add."""
    raw = (b'{"lone": "\\ud800", "low": "x\\udc00y", "\\ud801key": 1, '
           b'"pair": "\\ud83d\\ude00", "text": "Zo\xc3\xab"}')
    place.write_user(None, raw=raw)
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, ""), err
    body = place.target.read_bytes()
    got = json.loads(body.decode("utf-8"))
    assert got["lone"] == "\ud800" and got["low"] == "x\udc00y" and got["\ud801key"] == 1
    assert got["pair"] == "\U0001f600" and got["text"] == "Zoë"
    assert b'"\\ud800"' in body and b'"x\\udc00y"' in body and b'"\\ud801key"' in body
    assert "Zoë".encode("utf-8") in body
    assert got["statusLine"] == EXPECTED_SEED["statusLine"] and "statusLine" in out
    before = snapshot(place.target)
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "") and "nothing to add" in out
    assert snapshot(place.target) == before


@pytest.mark.parametrize("number", [str(10**400), "-" + str(10**400), str(2**1024 - 2**970),
                                    "-" + str(2**1024 - 2**970), "1" + "0" * 5000],
                         ids=["10**400", "-10**400", "first-to-infinity", "-first-to-infinity",
                              "5001-digits"])
def test_an_integer_beyond_a_double_is_refused(cs, place, capsys, number):
    """Rule 7: a number Claude Code would read as Infinity is refused, integers included.
    2**1024 - 2**970 is the first integer a double rounds to Infinity (half way, to even)."""
    place.write_user(None, raw='{"mine": {"n": [' + number + "]}}")
    before = snapshot(place.target)
    assert_refused(*run(cs, place, capsys), "not valid JSON")
    assert snapshot(place.target) == before and place.leftovers() == []


def test_the_largest_integer_below_infinity_is_kept_exactly(cs, place, capsys):
    n = 2**1024 - 2**970 - 1
    place.write_user({"n": n, "m": -n})
    rc, _out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    got = place.user()
    assert (got["n"], got["m"]) == (n, -n) and type(got["n"]) is int


def test_minus_zero_is_never_rewritten(cs, place, capsys):
    """An integer -0 is a value of its own to Claude Code's parser (minus zero), but Python
    reads it as 0 and would write it back as 0. So a file holding one that needs a write is
    refused and left byte for byte as it is; with nothing to add it is not written, and not
    refused. A -0.0 is a float that keeps its sign, so it merges."""
    raw = b'{"mine": -0, "list": [1, {"x": -0}]}'
    place.write_user(None, raw=raw)
    before = snapshot(place.target)
    assert_refused(*run(cs, place, capsys), "-0")
    assert snapshot(place.target) == before and place.leftovers() == []
    full = ('{"mine": -0, "statusLine": 1, '
            '"env": {"GOVERNANCE_DATA_DIR": "/a", "CONTEXT_GUARD_STATE_DIR": "/b"}}')
    place.write_user(None, raw=full)
    before = snapshot(place.target)
    rc, out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "") and "nothing to add" in out
    assert snapshot(place.target) == before
    place.write_user(None, raw=b'{"f": -0.0, "z": 0}')
    rc, _out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    got = place.user()
    assert got["f"] == 0 and math.copysign(1, got["f"]) == -1 and got["z"] == 0
    assert b'"z": 0' in place.target.read_bytes() and b'-0.0' in place.target.read_bytes()


def test_the_target_is_only_replaced_by_a_rename(cs, place, capsys, monkeypatch):
    """Every open for writing is of a new temp file in the target's directory (O_CREAT|O_EXCL,
    never following a link), named .settings.json.bp-claude-seed.<16 hex>.tmp; the target is
    never opened for writing; the one rename moves that temp onto the target; the file and the
    directory are fsynced in that order."""
    place.write_user({"mine": 1}, mode=0o644)
    events = []
    real_open, real_rename, real_fsync = os.open, os.rename, os.fsync
    writes = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_TRUNC | os.O_CREAT

    def spy_open(path, flags, mode=0o777, *, dir_fd=None):
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        events.append(("open", os.fspath(path), flags, fd))
        return fd

    def spy_rename(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        events.append(("rename", os.fspath(src), os.fspath(dst)))
        return real_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    def spy_fsync(fd):
        events.append(("fsync", fd))
        return real_fsync(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "rename", spy_rename)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    rc, _out, err = run(cs, place, capsys)
    monkeypatch.undo()
    assert (rc, err) == (0, "")
    opened_for_write = [e for e in events if e[0] == "open" and e[2] & writes]
    assert len(opened_for_write) == 1, events
    _, name, flags, tmp_fd = opened_for_write[0]
    assert TEMP_NAME.match(name), name
    assert flags & os.O_CREAT and flags & os.O_EXCL and flags & os.O_NOFOLLOW
    assert not [e for e in events if e[0] == "open" and e[1].endswith("settings.json")
                and e[2] & writes]
    renames = [e for e in events if e[0] == "rename"]
    assert renames == [("rename", name, "settings.json")]
    order = [e[0] for e in events if e[0] in ("rename", "fsync")]
    dir_fd = next(e[3] for e in events if e[0] == "open" and e[2] & os.O_DIRECTORY)
    fsyncs = [e[1] for e in events if e[0] == "fsync"]
    assert fsyncs == [tmp_fd, dir_fd] and order == ["fsync", "rename", "fsync"], events
    assert place.leftovers() == []


DRIVER = r"""
import importlib.machinery, importlib.util, json, os, sys, time
loader = importlib.machinery.SourceFileLoader("bp_claude_seed", sys.argv[1])
spec = importlib.util.spec_from_loader("bp_claude_seed", loader)
cs = importlib.util.module_from_spec(spec)
loader.exec_module(cs)
# The driver (not the program) reads the judge seed's path from its environment.
settings = cs.Settings(source=sys.argv[2], target=sys.argv[3], uid=os.getuid(), owner=os.getuid(),
                       judge_source=os.environ.get("BP_TEST_JUDGE_SEED") or None,
                       choice_dir=os.environ.get("BP_TEST_CHOICE_DIR") or "/nonexistent/bp-test",
                       choice_uid=os.getuid())
if sys.argv[4] == "die-before-rename":
    def die(*a, **k):
        os._exit(137)
    os.rename = die
if sys.argv[4] == "pause-before-rename":
    real_rename = os.rename
    def paused(*a, **k):
        open(sys.argv[5], "w").close()
        for _ in range(400):
            if os.path.exists(sys.argv[6]):
                break
            time.sleep(0.025)
        return real_rename(*a, **k)
    os.rename = paused
# BP_TEST_JUDGE_ONLY (the driver's, too): the --judge-only run of each terminal session.
sys.exit(cs.main(["--judge-only"] if os.environ.get("BP_TEST_JUDGE_ONLY") else [], settings))
"""


def test_a_kill_between_write_and_rename_leaves_the_target_whole(place, tmp_path):
    """A real process that dies (no cleanup, no finally) just before its rename: the target is
    byte for byte what it was, and the only other entry is one complete temp file, 0600, named by
    the pattern. The next start removes it and merges as usual."""
    place.write_user({"mine": 1}, mode=0o600)
    before = snapshot(place.target)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    argv = [sys.executable, "-I", "-B", str(driver), str(SCRIPT), str(place.seed), str(place.target)]
    proc = subprocess.run([*argv, "die-before-rename"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 137, proc.stderr
    assert snapshot(place.target) == before
    left = place.leftovers()
    assert len(left) == 1 and TEMP_NAME.match(left[0]), left
    tmp = place.dir / left[0]
    assert stat.S_IMODE(os.lstat(tmp).st_mode) == 0o600
    assert json.loads(tmp.read_text()) == {"mine": 1, **EXPECTED_SEED}
    proc = subprocess.run([*argv, "normal"], capture_output=True, text=True, timeout=60)
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    assert place.leftovers() == []
    assert place.user() == {"mine": 1, **EXPECTED_SEED}


def test_stale_temp_files_are_removed_and_nothing_else(cs, place, capsys):
    """Temp files of a killed run (the exact pattern, regular files) go; a file merely like the
    pattern, a directory or a link of that name stays."""
    stale = place.dir / ".settings.json.bp-claude-seed.0123456789abcdef.tmp"
    stale.write_text("{partial")
    keep = [place.dir / ".settings.json.bp-claude-seed.0123.tmp",
            place.dir / "settings.json.bak", place.dir / ".settings.json.bp-claude-seed.x.tmp"]
    for k in keep:
        k.write_text("keep")
    d = place.dir / ".settings.json.bp-claude-seed.fedcba9876543210.tmp"
    d.mkdir()
    link = place.dir / ".settings.json.bp-claude-seed.aaaaaaaaaaaaaaaa.tmp"
    link.symlink_to(place.seed)
    rc, _out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    assert not stale.exists()
    assert sorted(place.leftovers()) == sorted(p.name for p in [*keep, d, link])
    assert place.seed.read_text() == json.dumps(EXPECTED_SEED)


def test_a_target_changed_during_the_merge_is_left_to_the_other_writer(cs, place, capsys,
                                                                       monkeypatch):
    """If the file changes between the read and the rename (another writer), the program does
    not replace it: exit 1, one line, the other writer's bytes kept, no temp left."""
    place.write_user({"mine": 1})
    real_fsync = os.fsync
    calls = []

    def racing_fsync(fd):
        if not calls:
            place.target.write_text('{"other writer": true}')
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", racing_fsync)
    rc, out, err = run(cs, place, capsys)
    monkeypatch.undo()
    assert rc == 1 and out == "" and err.count("\n") == 1, (out, err)
    assert "changed" in err
    assert place.target.read_text() == '{"other writer": true}'
    assert place.leftovers() == []


def test_a_same_size_rewrite_that_keeps_the_mtime_is_still_seen(cs, place, capsys, monkeypatch):
    """Another writer rewrites the file in place, same inode and size, and sets its mtime back
    (as a rewrite within one coarse clock tick would leave it). Its ctime still moved, so the
    program sees the change and leaves the file to it."""
    place.write_user(None, raw='{"mine": 1}')
    st0 = os.stat(place.target)
    real_fsync = os.fsync
    calls = []

    def racing_fsync(fd):
        if not calls:
            with open(place.target, "r+b") as f:
                f.write(b'{"mine": 2}')
            os.utime(place.target, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", racing_fsync)
    rc, out, err = run(cs, place, capsys)
    monkeypatch.undo()
    st1 = os.stat(place.target)
    assert (st1.st_ino, st1.st_size, st1.st_mtime_ns) == (st0.st_ino, st0.st_size, st0.st_mtime_ns)
    assert st1.st_ctime_ns != st0.st_ctime_ns
    assert rc == 1 and out == "" and err.count("\n") == 1, (out, err)
    assert "changed" in err
    assert place.target.read_bytes() == b'{"mine": 2}'
    assert place.leftovers() == []


def test_a_directory_fsync_that_fails_after_the_rename_says_the_file_was_written(
        cs, place, capsys, monkeypatch):
    """The rename has already replaced the file when the directory's fsync runs. If that fsync
    fails, the one stderr line says the file WAS written (and what was added), not that it was
    left as it is; the exit is 1."""
    place.write_user({"mine": 1})
    real_fsync = os.fsync
    calls = []

    def failing_fsync(fd):
        calls.append(fd)
        if len(calls) == 2:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", failing_fsync)
    rc, out, err = run(cs, place, capsys)
    monkeypatch.undo()
    assert len(calls) == 2
    assert rc == 1 and out == "" and err.count("\n") == 1, (out, err)
    assert err.startswith("bp-claude-seed: ") and "was written" in err, err
    assert "statusLine" in err and os.strerror(errno.EIO) in err, err
    assert "left as it is" not in err and "refused" not in err, err
    assert place.user() == {"mine": 1, **EXPECTED_SEED}
    assert place.leftovers() == []


def test_a_report_that_cannot_be_printed_still_says_the_file_was_written(place, tmp_path):
    """As a real process whose stdout is a pipe nobody reads: the write succeeds, the stdout
    line fails, and the one stderr line says the file was written; exit 1."""
    place.write_user({"mine": 1})
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    r, w = os.pipe()
    os.close(r)
    try:
        proc = subprocess.run([sys.executable, "-I", "-B", str(driver), str(SCRIPT),
                               str(place.seed), str(place.target), "normal"], stdout=w,
                              stderr=subprocess.PIPE, text=True, timeout=60)
    finally:
        os.close(w)
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr.count("\n") == 1 and proc.stderr.startswith("bp-claude-seed: "), proc.stderr
    assert "was written" in proc.stderr and "statusLine" in proc.stderr, proc.stderr
    assert "left as it is" not in proc.stderr and "refused" not in proc.stderr, proc.stderr
    assert place.user() == {"mine": 1, **EXPECTED_SEED}
    assert place.leftovers() == []


def test_a_second_start_never_removes_the_temp_file_of_a_running_one(place, tmp_path):
    """Start A is paused between writing its temp file and its rename. Start B, meanwhile,
    leaves A's temp file alone (it is not stale: A is alive) and does not touch the target: it
    is refused with one line. A then finishes as usual."""
    place.write_user({"mine": 1})
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    ready, go = tmp_path / "ready", tmp_path / "go"
    argv = [sys.executable, "-I", "-B", str(driver), str(SCRIPT), str(place.seed),
            str(place.target)]
    a = subprocess.Popen([*argv, "pause-before-rename", str(ready), str(go)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(400):
            if ready.exists() or a.poll() is not None:
                break
            time.sleep(0.025)
        assert ready.exists(), a.communicate(timeout=10)
        left = place.leftovers()
        assert len(left) == 1 and TEMP_NAME.match(left[0]), left
        temp_bytes = (place.dir / left[0]).read_bytes()
        target_before = snapshot(place.target)
        b = subprocess.run([*argv, "normal"], capture_output=True, text=True, timeout=10)
        assert place.leftovers() == left and (place.dir / left[0]).read_bytes() == temp_bytes
        assert snapshot(place.target) == target_before
        assert_refused(b.returncode, b.stdout, b.stderr, "another")
        go.touch()
        out, err = a.communicate(timeout=10)
    finally:
        if a.poll() is None:
            a.kill()
            a.wait()
    assert (a.returncode, err) == (0, ""), err
    assert "statusLine" in out
    assert place.user() == {"mine": 1, **EXPECTED_SEED}
    assert place.leftovers() == []


# --- refusals -------------------------------------------------------------------------------


def assert_refused(rc, out, err, why: str):
    assert rc == 1, (rc, out, err)
    assert out == ""
    assert err.count("\n") == 1 and err.startswith("bp-claude-seed: refused: "), err
    assert why in err, err


def test_a_symlink_target_is_refused(cs, place, capsys, tmp_path):
    real = tmp_path / "elsewhere.json"
    real.write_text('{"x": 1}')
    place.target.symlink_to(real)
    link_before, real_before = os.readlink(place.target), snapshot(real)
    assert_refused(*run(cs, place, capsys), "symbolic link")
    assert os.readlink(place.target) == link_before and snapshot(real) == real_before
    assert place.leftovers() == []


def test_a_dangling_symlink_target_is_refused(cs, place, capsys, tmp_path):
    place.target.symlink_to(tmp_path / "nothing-here.json")
    assert_refused(*run(cs, place, capsys), "symbolic link")
    assert not (tmp_path / "nothing-here.json").exists()
    assert os.path.islink(place.target)


def test_a_directory_target_is_refused(cs, place, capsys):
    place.target.mkdir()
    assert_refused(*run(cs, place, capsys), "not a regular file")
    assert place.target.is_dir() and os.listdir(place.target) == []


def test_a_fifo_target_is_refused_without_blocking(place, tmp_path):
    """As a real process with a 10 s timeout, so a program that blocked on the FIFO's open
    would fail this test rather than hang the suite."""
    os.mkfifo(place.target, 0o600)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    proc = subprocess.run([sys.executable, "-I", "-B", str(driver), str(SCRIPT), str(place.seed),
                           str(place.target), "normal"], capture_output=True, text=True,
                          timeout=10)
    assert_refused(proc.returncode, proc.stdout, proc.stderr, "not a regular file")
    assert stat.S_ISFIFO(os.lstat(place.target).st_mode)


@pytest.mark.parametrize("raw", [
    b"", b"   \n", b"{", b'{"a": 1,}', b"{'a': 1}", b'{"a": NaN}', b'{"a": Infinity}',
    b'{"a": -Infinity}', b'{"a": 1e400}', b'{"a": 1, "a": 2}', b'{"a": {"b": 1, "b": 1}}',
    b"\xef\xbb\xbf{}", b'{"a": "\xff"}', b'{"a": 1} {"b": 2}', b"// comment\n{}",
])
def test_invalid_json_is_refused_and_never_overwritten(cs, place, capsys, raw):
    place.write_user(None, raw=raw)
    before = snapshot(place.target)
    assert_refused(*run(cs, place, capsys), "not valid JSON")
    assert snapshot(place.target) == before
    assert place.leftovers() == []


@pytest.mark.parametrize("levels", [33, 1000, 100000])
def test_a_nesting_too_deep_is_refused_untouched(cs, place, capsys, levels):
    """Python reads and writes 100 000 nested lists, but an indented rewrite grows with the
    square of the depth (a few hundred kilobytes in, gigabytes out), so a file nested deeper
    than MAX_DEPTH (32) is refused, left as it was, quickly, with no temp file."""
    assert cs.MAX_DEPTH == 32
    k = levels - 1
    place.write_user(None, raw=b'{"deep": ' + b"[" * k + b"]" * k + b"}")
    before = snapshot(place.target)
    assert_refused(*run(cs, place, capsys), "too deeply nested")
    assert snapshot(place.target) == before and place.leftovers() == []


def deep_parser_overflows(monkeypatch, marker: str) -> None:
    """json.loads raises RecursionError for any text holding MARKER, as Python's decoder does
    when a nesting outgrows the stack. Where that happens depends on the platform (Linux's CI
    overflows at 100 000 levels, the Mac does not), so the tests make it happen everywhere."""
    real = json.loads

    def loads(text, *args, **kwargs):
        if marker in text:
            raise RecursionError("Stack overflow (used 8156 kB) while decoding a JSON array")
        return real(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads)


def test_a_nesting_that_overflows_the_parser_is_too_deep_not_invalid(cs, place, capsys,
                                                                      monkeypatch):
    """A file so deep that the parser itself runs out of stack is refused as too deeply
    nested, the same words as a file the parser could read, never as invalid JSON."""
    place.write_user(None, raw=b'{"deep": [[[]]]}')
    before = snapshot(place.target)
    deep_parser_overflows(monkeypatch, '"deep"')
    rc, out, err = run(cs, place, capsys)
    monkeypatch.undo()
    assert_refused(rc, out, err, "too deeply nested")
    assert "not valid JSON" not in err and "Stack overflow" not in err, err
    assert snapshot(place.target) == before and place.leftovers() == []


def test_a_seed_that_overflows_the_parser_is_nested_deeper_not_invalid(cs, place, capsys,
                                                                        monkeypatch):
    place.write_user({"mine": 1})
    before = snapshot(place.target)
    place.write_seed({"seedDeep": [[[]]]})
    deep_parser_overflows(monkeypatch, '"seedDeep"')
    rc, out, err = run(cs, place, capsys)
    monkeypatch.undo()
    assert rc == 2 and out == "" and err.count("\n") == 1, (rc, out, err)
    assert "seed" in err and f"nested deeper than {cs.MAX_DEPTH} levels" in err, err
    assert "not valid JSON" not in err, err
    assert snapshot(place.target) == before


def test_a_nesting_at_the_limit_merges(cs, place, capsys):
    k = 31
    place.write_user(None, raw=b'{"deep": ' + b"[" * k + b"]" * k + b"}")
    rc, _out, err = run(cs, place, capsys)
    assert (rc, err) == (0, "")
    assert place.user()["statusLine"] == EXPECTED_SEED["statusLine"]
    assert cs.depth(place.user()) == 32 and cs.depth({}) == 1 and cs.depth(3) == 0


def test_a_rewrite_that_would_grow_too_large_is_refused(cs, place, capsys, monkeypatch):
    place.write_user({"mine": "x" * 2000})
    before = snapshot(place.target)
    monkeypatch.setattr(cs, "MAX_WRITE_BYTES", 1000)
    assert_refused(*run(cs, place, capsys), "would grow over")
    assert snapshot(place.target) == before and place.leftovers() == []


@pytest.mark.parametrize("raw", [b"[]", b'[{"statusLine": 1}]', b'"text"', b"3", b"null",
                                 b"true"])
def test_a_top_level_that_is_not_an_object_is_refused(cs, place, capsys, raw):
    place.write_user(None, raw=raw)
    before = snapshot(place.target)
    assert_refused(*run(cs, place, capsys), "not a JSON object")
    assert snapshot(place.target) == before


def test_a_target_too_large_is_refused(cs, place, capsys):
    place.write_user(None, raw=b'{"a": "' + b"x" * (cs.MAX_BYTES + 1) + b'"}')
    before = snapshot(place.target)
    assert_refused(*run(cs, place, capsys), "too large")
    assert snapshot(place.target) == before


def test_an_unreadable_target_is_refused(cs, place, capsys):
    if os.geteuid() == 0:
        pytest.fail("this test needs a non-root user: root reads a 0000 file")
    place.write_user({"a": 1}, mode=0o000)
    assert_refused(*run(cs, place, capsys), "cannot be read")
    os.chmod(place.target, 0o600)
    assert place.user() == {"a": 1}


def test_the_directory_must_be_a_real_directory_of_bp(cs, place, capsys, tmp_path):
    """The target's directory is opened without following a link and must be bp's and not
    writable by group or others; a missing one is not created."""
    link = tmp_path / "claude-link"
    link.symlink_to(place.dir, target_is_directory=True)
    for target, why in ((link / "settings.json", "not a directory"),
                        (tmp_path / "missing" / "settings.json", "does not exist")):
        s = dataclasses.replace(place.settings, target=str(target))
        rc = cs.main([], s)
        out, err = capsys.readouterr()
        assert_refused(rc, out, err, why)
    assert not (tmp_path / "missing").exists() and place.leftovers() == []
    os.chmod(place.dir, 0o770)
    try:
        assert_refused(*run(cs, place, capsys), "writable by group or others")
    finally:
        os.chmod(place.dir, 0o700)
    s = dataclasses.replace(place.settings, uid=os.getuid() + 1)
    assert cs.check_directory(os.stat(place.dir), s) is not None


@pytest.mark.parametrize("mode", [0o701, 0o704, 0o705, 0o755, 0o751, 0o711], ids=oct)
def test_a_directory_open_to_others_is_refused(cs, place, capsys, mode):
    """The directory holds every file of bp's Claude Code configuration, credentials included,
    so one that others may read or enter is refused, and nothing in it is read or written. A
    0644 settings file in it stays as it is: the program changes no mode."""
    place.write_user({"mine": 1}, mode=0o644)
    before = snapshot(place.target)
    os.chmod(place.dir, mode)
    try:
        assert_refused(*run(cs, place, capsys), "others")
    finally:
        os.chmod(place.dir, 0o700)
    assert snapshot(place.target) == before and place.leftovers() == []


@pytest.mark.parametrize("mode", [0o750, 0o710, 0o740], ids=oct)
def test_a_directory_open_to_its_group_but_not_others_is_accepted(cs, place, capsys, mode):
    place.write_user({"mine": 1})
    os.chmod(place.dir, mode)
    try:
        rc, _out, err = run(cs, place, capsys)
    finally:
        os.chmod(place.dir, 0o700)
    assert (rc, err) == (0, "")
    assert place.user() == {"mine": 1, **EXPECTED_SEED}


# --- usage, user and the seed itself --------------------------------------------------------


def test_no_argument_is_accepted(cs, place, capsys):
    rc, out, err = run(cs, place, capsys, "--target", "/tmp/x")
    assert rc == 2 and out == "" and err.count("\n") == 1
    assert not place.target.exists()


def test_only_bp_runs_it(cs, place, capsys):
    s = dataclasses.replace(place.settings, uid=os.getuid() + 1)
    rc = cs.main([], s)
    out, err = capsys.readouterr()
    assert rc == 2 and out == "" and err.count("\n") == 1 and "uid" in err
    assert not place.target.exists()


@pytest.mark.parametrize("damage", ["link", "group-writable", "world-writable", "owner",
                                    "not-json", "list", "missing", "dir", "hooks-shape",
                                    "hooks-command", "nan", "duplicate"])
def test_a_damaged_seed_is_a_usage_error_and_the_target_is_untouched(cs, place, capsys, damage,
                                                                     tmp_path):
    place.write_user({"mine": 1})
    before = snapshot(place.target)
    settings = place.settings
    if damage == "link":
        real = tmp_path / "real-seed.json"
        real.write_text("{}")
        place.seed.unlink()
        place.seed.symlink_to(real)
    elif damage == "group-writable":
        os.chmod(place.seed, 0o664)
    elif damage == "world-writable":
        os.chmod(place.seed, 0o646)
    elif damage == "owner":
        settings = dataclasses.replace(settings, owner=os.getuid() + 1)
    elif damage == "not-json":
        place.seed.write_text("{")
    elif damage == "list":
        place.seed.write_text("[]")
    elif damage == "missing":
        place.seed.unlink()
    elif damage == "dir":
        place.seed.unlink()
        place.seed.mkdir()
    elif damage == "hooks-shape":
        place.seed.write_text(json.dumps({"hooks": {"PreToolUse": {"x": 1}}}))
    elif damage == "hooks-command":
        place.seed.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"type": "command"}]}]}}))
    elif damage == "nan":
        place.seed.write_text('{"a": NaN}')
    elif damage == "duplicate":
        place.seed.write_text('{"a": 1, "a": 2}')
    rc = cs.main([], settings)
    out, err = capsys.readouterr()
    assert rc == 2 and out == "" and err.count("\n") == 1 and "seed" in err, (rc, out, err)
    assert snapshot(place.target) == before


def test_the_program_reads_no_environment_and_runs_nothing(cs):
    """Constants, not settings: no os.environ, getenv, argv path, subprocess, shell or exec;
    stdlib only; the defaults are the constant source, target and bp's uid."""
    tree = ast.parse(SCRIPT.read_text())
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for bad in ("environ", "getenv", "environb", "putenv", "system", "popen", "execv", "execve",
                "spawnv", "fork"):
        assert bad not in attrs and bad not in names, bad
    imported = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imported |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            imported.add((n.module or "").split(".")[0])
    # time: the --judge-only run's bounded wait for the lock (JUDGE_LOCK_WAIT_S, review w34 r1).
    assert imported <= {"copy", "dataclasses", "errno", "fcntl", "json", "math", "os", "secrets",
                        "stat", "sys", "time"}, imported
    assert "subprocess" not in imported and "shutil" not in imported
    assert SCRIPT.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert os.access(SCRIPT, os.X_OK)
    s = cs.Settings()
    assert (s.source, s.target, s.uid, s.owner) == ("/opt/bp/claude-seed/settings.json",
                                                    "/data/claude/settings.json", 7400, 0)
    assert (cs.SOURCE, cs.TARGET, cs.BP_UID, cs.FILE_MODE) == (s.source, s.target, 7400, 0o600)


def test_hostile_environment_changes_nothing(place, tmp_path):
    """As a real process with variables that would move a config path elsewhere: the same
    file gets the same content, and nothing appears in the places they name."""
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(elsewhere), "CLAUDE_CONFIG_DIR": str(elsewhere),
           "TMPDIR": str(elsewhere), "XDG_CONFIG_HOME": str(elsewhere),
           "PYTHONPATH": str(elsewhere), "BP_SEED": str(elsewhere / "x.json")}
    proc = subprocess.run([sys.executable, "-B", str(driver), str(SCRIPT), str(place.seed),
                           str(place.target), "normal"], capture_output=True, text=True,
                          timeout=60, env=env)
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    assert place.user() == EXPECTED_SEED
    assert os.listdir(elsewhere) == []


# --- the seed that ships --------------------------------------------------------------------


def walk(value, path=()):
    """Every (path, key, value) of a JSON value, objects and lists alike."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield path, k, v
            yield from walk(v, (*path, k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from walk(v, (*path, i))


def secret_findings(data) -> list:
    """Secret-looking keys with a value, and values that look like a credential or point at a
    secret. Used on the seed and, as a control, on planted values."""
    found = []
    for path, key, value in walk(data):
        if isinstance(key, str) and SECRET_NAME.search(key.replace("-", "_")) and value not in (
                None, "", [], {}):
            found.append((path, key))
        if isinstance(value, str) and (value.startswith(("/secrets", "/run/secrets"))
                                       or re.search(r"sk-ant-|ghp_|AKIA[0-9A-Z]{16}|-----BEGIN",
                                                    value)):
            found.append((path, key, "value"))
    return found


def weakening_findings(data, managed) -> list:
    """Anything in DATA that the managed file owns or that would weaken a control."""
    found = []
    for path, key, _value in walk(data):
        if key in NEVER_KEYS:
            found.append(("never", path, key))
    for key in managed:
        if key not in ("env", "hooks") and key in data:
            found.append(("managed", key))
    env = data.get("env", {})
    if isinstance(env, dict):
        for name in env:
            if name in managed.get("env", {}) or name in NEVER_ENV or name.upper().endswith(
                    "_PROXY") or name.upper().startswith(("ANTHROPIC_", "CLAUDE_CODE_")):
                found.append(("env", name))
    managed_commands = {h["command"] for groups in managed.get("hooks", {}).values()
                        for g in groups for h in g["hooks"]}
    for groups in (data.get("hooks") or {}).values():
        for g in groups:
            for h in g.get("hooks", []):
                if h.get("command") in managed_commands or "bp-guard-run" in str(h.get("command")):
                    found.append(("hook", h.get("command")))
    return found


def shipped():
    return json.loads(SEED.read_text(encoding="utf-8"))


def test_the_seed_holds_exactly_what_this_slice_can_verify():
    """statusLine and the two data directories, nothing else: no compliance or memory entry
    (S11, S12), no MCP server, no hook. The judge is not a Claude Code setting: since Task 4.3
    (2026-11-20) it is validation-gate's own config, from its own seed (the tests below)."""
    assert shipped() == EXPECTED_SEED
    assert list(shipped()) == ["statusLine", "env"]
    assert SEED.read_text(encoding="utf-8") == json.dumps(EXPECTED_SEED, indent=2) + "\n"


def test_the_status_line_runs_the_root_owned_seed_copy_of_context_guard():
    """The command names context-guard's sensor in the seed's own plugin directory (root's,
    read-only, loaded in place), by an absolute path with no shell syntax and no variable, so
    neither bp nor a plugin update can point it elsewhere."""
    command = shipped()["statusLine"]["command"]
    plan = json.loads(SEED_PLAN.read_text())
    names = [p["name"] for p in plan["plugins"]]
    assert "context-guard" in names
    assert command == "/opt/bp/claude-seed/marketplace/plugins/context-guard/scripts/statusline.sh"
    assert os.path.normpath(command) == command and os.path.isabs(command)
    assert not re.search(r"[\s$`;|&<>(){}*?~'\"\\]", command), command
    assert shipped()["statusLine"]["type"] == "command"


def test_the_data_directories_are_under_the_claude_config_volume():
    env = shipped()["env"]
    assert all(isinstance(v, str) for v in env.values())
    for name, value in env.items():
        assert os.path.isabs(value) and os.path.normpath(value) == value, name
        assert value.startswith("/data/claude/") and value != "/data/claude/plugins", name
        assert not value.startswith("/data/claude/plugins/"), name
    assert env["GOVERNANCE_DATA_DIR"] == "/data/claude/governance"
    assert env["CONTEXT_GUARD_STATE_DIR"] == "/data/claude/context-guard/state"


def test_seed_settings_hold_no_secret_value():
    """No secret-looking key (*_KEY, *_TOKEN, *_SECRET, *_PASSWORD, ...) with a value, no value
    shaped like a credential, no path into a secret directory. The scanner itself is checked
    on planted values, so it cannot pass by matching nothing."""
    assert secret_findings(shipped()) == []
    for planted in ({"env": {"QDRANT_API_KEY": "x"}}, {"env": {"BP_TOKEN": "x"}},
                    {"a": {"client_secret": "x"}}, {"env": {"DB_PASSWORD": "x"}},
                    {"x": [{"apiKey": "x"}]}, {"env": {"F": "/secrets/workspace/t"}},
                    {"env": {"F": "sk-ant-api03-abc"}}, {"mcp": {"token": "y"}}):
        assert secret_findings(planted) != [], planted
    assert secret_findings({"env": {"BP_TOKEN": ""}}) == []


def test_seed_sets_nothing_the_managed_file_owns():
    """The seed is user settings: whatever it sets ranks below managed settings, but it must not
    even try. No top-level key of the managed file (marketplaces, the MCP allow-list,
    permissions, the login method) but env and hooks; no env entry for any variable the managed
    file pins; no hook with a managed command or the guard launcher; and no key that would
    weaken a control at any depth (disableAllHooks, allowManagedHooksOnly, apiKeyHelper, ...).
    The check is run against planted seeds too, so it is not vacuous."""
    managed = json.loads(MANAGED.read_text(encoding="utf-8"))
    assert {"strictKnownMarketplaces", "allowedMcpServers", "allowManagedMcpServersOnly",
            "permissions", "forceLoginMethod", "env", "hooks"} <= set(managed)
    assert weakening_findings(shipped(), managed) == []
    assert not set(shipped().get("env", {})) & set(managed["env"])
    pinned = sorted(managed["env"])
    some_command = managed["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    plants = [{"permissions": {"allow": ["Bash"]}}, {"strictKnownMarketplaces": []},
              {"allowedMcpServers": [{"serverName": "x"}]}, {"forceLoginMethod": "console"},
              {"x": {"disableAllHooks": True}}, {"apiKeyHelper": "/bin/true"},
              {"env": {"ANTHROPIC_BASE_URL": "http://x"}}, {"env": {"GOVERNANCE_PYTHON": "/x"}},
              {"env": {"https_proxy": ""}}, {"hooks": {"PreToolUse": [group(some_command)]}},
              {"mcpServers": {"x": {}}}, {"enabledPlugins": {}}]
    plants += [{"env": {name: "x"}} for name in pinned]
    for plant in plants:
        assert weakening_findings(plant, managed) != [], plant


def command_findings(data) -> list:
    """Every value of a command-valued key (COMMAND_KEY) that is not an absolute, normalised,
    shell-free path under /opt/bp/ (where no user of the image can write)."""
    found = []
    for path, key, value in walk(data):
        if not (isinstance(key, str) and COMMAND_KEY.search(key)):
            continue
        if not (isinstance(value, str) and os.path.isabs(value)
                and os.path.normpath(value) == value and value.startswith("/opt/bp/")
                and not re.search(r"[\s$`;|&<>(){}*?~'\"\\]", value)):
            found.append((path, key, value))
    return found


def seed_commands(data) -> list:
    return [v for _p, k, v in walk(data) if isinstance(k, str) and COMMAND_KEY.search(k)]


def test_every_command_in_the_seed_is_a_root_owned_path_under_opt_bp():
    """Any key whose value Claude Code runs (a `command`, or a key ending in Helper, Refresh or
    Export) names an absolute path under /opt/bp, which the build leaves writable by no user of
    the image; the container suite checks each one is root's. Checked on planted seeds too."""
    assert seed_commands(shipped()) == [STATUS_COMMAND]
    assert command_findings(shipped()) == []
    for plant in ({"statusLine": {"type": "command", "command": "/data/claude/mine.sh"}},
                  {"hooks": {"Stop": [group("/usr/bin/curl")]}},
                  {"hooks": {"Stop": [group("/opt/bp/x;id")]}},
                  {"x": {"command": "/opt/bp/../../tmp/x"}}, {"x": {"command": "opt/bp/x"}},
                  {"x": {"command": ["/opt/bp/x"]}}, {"otelHeadersHelper": "/tmp/h"},
                  {"a": {"awsAuthRefresh": "aws sso login"}},
                  {"awsCredentialExport": "/home/bp/x"}, {"apiKeyHelper": "/opt/claude-code/x"},
                  {"fileSuggestion": {"type": "command", "command": "$HOME/x"}}):
        assert command_findings(plant) != [], plant


def test_the_seed_file_ships_as_data_and_the_program_accepts_it(cs):
    """The seed is a plain 0644 regular file in git (root's in the image by COPY), the program
    an executable; the program's own reader accepts the shipped seed."""
    assert SEED.is_file() and not SEED.is_symlink()
    assert stat.S_IMODE(os.stat(SEED).st_mode) & 0o111 == 0
    s = cs.Settings(source=str(SEED), owner=os.stat(SEED).st_uid)
    assert cs.read_seed(s) == EXPECTED_SEED


def test_the_image_build_checks_the_seed_with_the_programs_own_reader():
    """A RUN step after `COPY rootfs/ /` makes the seed root 0644 and the program root 0755
    (checked with stat) and loads the program to read the image's seed, so an image whose seed
    the program would refuse cannot be built."""
    text = "\n".join(line for line in DOCKERFILE.read_text().splitlines()
                     if not line.lstrip().startswith("#"))
    flat = re.sub(r"\\\n", " ", text)
    steps = [s for s in re.split(r"\n(?=[A-Z]+ )", flat) if s.startswith("RUN ")]
    step = next((s for s in steps if "bp-claude-seed" in s), None)
    assert step is not None, "no build step checks the seed"
    for want in ('"0:0:644"', '"0:0:755"', "/opt/bp/claude-seed/settings.json",
                 'SourceFileLoader("bp_claude_seed", "/opt/bp/libexec/bp-claude-seed")',
                 "read_seed(", "exit 1"):
        assert want in step, want
    assert flat.index("COPY rootfs/ /") < flat.index(step)
    owner = next(s for s in steps if "writable by" in s and "-perm -0002" in s)
    assert flat.index(step) < flat.index(owner)


def test_the_seed_hash_is_what_the_container_suite_compares():
    """The container suite compares the image's seed with this file by SHA-256; this pins that
    the file it reads is this one."""
    assert hashlib.sha256(SEED.read_bytes()).hexdigest() == hashlib.sha256(
        (json.dumps(EXPECTED_SEED, indent=2) + "\n").encode()).hexdigest()


# --- the judge's config (Task 4.3, 2026-11-20; spec M4, open call N15 a) ---------------------
#
# validation-gate at its locked tag (build/components/claude-seed.json, validation-gate--v0.5.0,
# commit 934dec1; the keys below read again there on 2026-12-22, all four still read) reads
# every setting from the environment first, then from ONE JSON config file,
# the first of $VALIDATION_GATE_CONFIG, <the gate's directory>/validation-gate.json and
# ${CLAUDE_CONFIG_DIR:-~/.claude}/validation-gate/config.json (completion_claim_gate.py:84-207,
# _load_config and _setting, line numbers here and below at 0.4.0; the same copy in subagent_completion_gate.py), except a setting the
# admin file <the gate's directory>/validation-gate.json lists under "locked" (new in 0.4.0,
# _load_admin_locks, :168-191), which takes that file's value over both; the seed ships no admin
# file, so nothing is locked. The keys this seed
# sets, with the gate's defaults: OLLAMA_URL (:242, http://localhost:11434/api/generate, the full
# generate URL the request is POSTed to, :2299; /api/tags, for the probe, is derived from it,
# :1785-1790), OLLAMA_VERIFIER_MODEL (:249, llama3.2:3b; the subagent gate follows it unless
# SUBAGENT_GATE_MODEL is set, subagent_completion_gate.py:414), VALIDATION_GATE_JUDGE (:310,
# auto: Ollama when it answers and lists the model, else `claude -p` on the user's own login,
# else a metered API only with VALIDATION_GATE_ALLOW_METERED, :2088-2144; while an admin file is
# present but refused, auto stops after Ollama, :2121-2126),
# VALIDATION_GATE_ALLOW_METERED (:311, off) and VALIDATION_GATE_CLAUDE_CLI_CMD (:315, claude).
# No model: the judge's model is the user's choice from their own Ollama's list (Marc's ruling,
# 2026-11-20), which the home app's setup form stores as /data/setup/judge/model.json
# (bp-judge/1) and the program follows into OLLAMA_VERIFIER_MODEL; with none the judge is
# claude-cli (`claude -p`).
JUDGE_SEED = ROOTFS / "opt" / "bp" / "claude-seed" / "validation-gate-config.json"
MODELS = REPO_ROOT / "home" / "bphome" / "models.py"
JUDGE_TEMP = re.compile(r"^\.config\.json\.bp-claude-seed\.[0-9a-f]{16}\.tmp$")
VALIDATION_GATE_COMMIT = "934dec175fae10d7de80e7285d4adfecdf8655d8"
OWNS = "bp-claude-seed:owns"

EXPECTED_JUDGE_SEED = {
    "VALIDATION_GATE_JUDGE": "auto",
    "VALIDATION_GATE_ALLOW_METERED": False,
    "OLLAMA_URL": "http://ollama-relay:8180/api/generate",
    "VALIDATION_GATE_CLAUDE_CLI_CMD": "claude",
}
# What a start with no choice writes: the seed, the judge on claude -p, and the record of the
# one key the program owns.
NO_CHOICE = {**EXPECTED_JUDGE_SEED, "VALIDATION_GATE_JUDGE": "claude-cli",
             OWNS: {"VALIDATION_GATE_JUDGE": "claude-cli"}}
# A model of the user's that no table names, and the list their Ollama sent with it.
PICK = "users-own-judge:7b"
LISTED = ["example-model:1b", PICK]


def chosen(model: str) -> dict:
    """What a start with a valid choice of MODEL writes."""
    return {**EXPECTED_JUDGE_SEED, "OLLAMA_VERIFIER_MODEL": model,
            OWNS: {"VALIDATION_GATE_JUDGE": "auto", "OLLAMA_VERIFIER_MODEL": model}}


@pytest.fixture()
def judge_place(cs, place):
    """place, with the judge's seed as well: the program as main() runs it, both files. The
    home app's judge directory (CHOICE_DIR, the read-only mount of bphome-data's judge/) is a
    directory of this test's uid, 0750, with no choice in it until a test makes one."""
    judge_seed = place.seed.parent / "validation-gate-config.json"
    judge_seed.write_text(json.dumps(EXPECTED_JUDGE_SEED))
    os.chmod(judge_seed, 0o644)
    choice_dir = place.seed.parent.parent / "setup-judge"
    choice_dir.mkdir()
    os.chmod(choice_dir, 0o750)
    place.settings = dataclasses.replace(place.settings, judge_source=str(judge_seed),
                                         choice_dir=str(choice_dir), choice_uid=os.getuid())
    place.judge_seed = judge_seed
    place.judge_dir = place.dir / "validation-gate"
    place.judge = place.judge_dir / "config.json"
    place.choice_dir = choice_dir
    place.choice = choice_dir / "model.json"
    return place


def choose(place, model, models=None, *, raw: bytes | None = None, mode: int = 0o640) -> None:
    """The home app's file as its setup form writes it (bp-judge/1), or RAW."""
    if raw is None:
        raw = json.dumps({"schema": "bp-judge/1", "model": model,
                          "models": LISTED if models is None else models},
                         separators=(",", ":")).encode() + b"\n"
    place.choice.write_bytes(raw)
    os.chmod(place.choice, mode)


def judge_of(place):
    return json.loads(place.judge.read_text(encoding="utf-8"))


def judge_leftovers(place) -> list[str]:
    return sorted(n for n in os.listdir(place.judge_dir) if n != "config.json")


def test_the_judge_seed_names_the_relay_no_model_and_claude_p_as_fallback():
    """The shipped seed: Ollama through the stack's relay (spec M4, N15 a), auto (Ollama, else
    `claude -p`), no metered API, the claude CLI by name, and no model: the product assumes
    none, gemma4:26b included (Marc's ruling, 2026-11-20)."""
    shipped_judge = json.loads(JUDGE_SEED.read_text(encoding="utf-8"))
    assert shipped_judge == EXPECTED_JUDGE_SEED
    assert JUDGE_SEED.read_text(encoding="utf-8") == json.dumps(EXPECTED_JUDGE_SEED, indent=2) + "\n"
    assert "OLLAMA_VERIFIER_MODEL" not in shipped_judge and OWNS not in shipped_judge
    assert "gemma" not in JUDGE_SEED.read_text(encoding="utf-8")
    assert shipped_judge["OLLAMA_URL"] == "http://ollama-relay:8180/api/generate"
    assert shipped_judge["VALIDATION_GATE_JUDGE"] == "auto"
    assert shipped_judge["VALIDATION_GATE_ALLOW_METERED"] is False
    assert shipped_judge["VALIDATION_GATE_CLAUDE_CLI_CMD"] == "claude"


def test_the_judge_keys_were_read_at_the_locked_validation_gate():
    """The key names and the config path above were read at validation-gate's locked commit.
    A lock bump fails here until they are read again. models.py names no judge any more."""
    plan = json.loads(SEED_PLAN.read_text())
    gate = [p for p in plan["plugins"] if p["name"] == "validation-gate"]
    assert [(p["tag"], p["commit"]) for p in gate] == [("validation-gate--v0.5.0",
                                                        VALIDATION_GATE_COMMIT)]
    assert "validation-gate" not in MODELS.read_text().split("REQUIRED_MODELS: ")[1]


def test_the_judge_seed_holds_no_secret_and_no_metered_backend():
    """No secret-looking key or value, no key of a metered backend (the ruling: subscription
    only), only scalar settings, and no command-valued key."""
    shipped_judge = json.loads(JUDGE_SEED.read_text(encoding="utf-8"))
    assert secret_findings(shipped_judge) == []
    assert not [k for k in shipped_judge if "ANTHROPIC" in k or "OPENAI" in k or "GEMINI" in k]
    assert all(isinstance(v, (str, bool)) for v in shipped_judge.values())
    assert seed_commands(shipped_judge) == []


def test_the_judge_seed_ships_as_data_and_the_program_accepts_it(cs):
    assert JUDGE_SEED.is_file() and not JUDGE_SEED.is_symlink()
    assert stat.S_IMODE(os.stat(JUDGE_SEED).st_mode) & 0o111 == 0
    s = cs.Settings(judge_source=str(JUDGE_SEED), owner=os.stat(JUDGE_SEED).st_uid)
    assert cs.read_judge_seed(s) == EXPECTED_JUDGE_SEED


def test_the_judge_constants(cs):
    """The judge's source and target are constants too, the target under TARGET's directory."""
    s = cs.Settings()
    assert s.judge_source == cs.JUDGE_SOURCE == "/opt/bp/claude-seed/validation-gate-config.json"
    assert s.judge_target == cs.JUDGE_TARGET == "/data/claude/validation-gate/config.json"
    assert (cs.JUDGE_DIR, cs.JUDGE_NAME, cs.DIR_MODE) == ("validation-gate", "config.json", 0o700)


def test_the_judge_config_is_written_on_a_first_start(cs, judge_place, capsys):
    """No file at all and no choice: both are written, each 0600; the judge's directory is
    made bp's 0700 whatever the umask; the judge is claude-cli, owned; one stdout line names
    what each got."""
    old = os.umask(0o277)
    try:
        rc, out, err = run(cs, judge_place, capsys)
    finally:
        os.umask(old)
    assert (rc, err) == (0, ""), err
    assert judge_place.user() == EXPECTED_SEED and judge_of(judge_place) == NO_CHOICE
    st = os.lstat(judge_place.judge_dir)
    assert stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o700
    assert st.st_uid == os.getuid()
    jst = os.lstat(judge_place.judge)
    assert stat.S_ISREG(jst.st_mode) and stat.S_IMODE(jst.st_mode) == 0o600
    assert out.count("\n") == 1 and out.startswith("bp-claude-seed: ")
    assert f"{judge_place.target}: added statusLine, env" in out
    assert f"{judge_place.judge}: added VALIDATION_GATE_ALLOW_METERED, OLLAMA_URL, " \
           f"VALIDATION_GATE_CLAUDE_CLI_CMD, VALIDATION_GATE_JUDGE, {OWNS}\n" in out
    assert "gemma4" not in out and "ollama-relay" not in out
    assert judge_leftovers(judge_place) == [] and judge_place.leftovers() == ["validation-gate"]


def test_the_judge_config_merge_keeps_user_values(cs, judge_place, capsys):
    """bp's own judge settings (another Ollama, another model, a key of their own) are never
    changed; only absent seed keys are added. The next start writes nothing: same bytes, inode
    and mtime, and the line says nothing to add for both files."""
    judge_place.judge_dir.mkdir(mode=0o700)
    mine = {"OLLAMA_URL": "http://my-ollama:11434/api/generate", "OLLAMA_VERIFIER_MODEL": "x:1b",
            "VALIDATION_GATE_JUDGE": "claude-cli", "SUBAGENT_GATE_SKIP_TYPES": "Explore"}
    judge_place.judge.write_text(json.dumps(mine))
    os.chmod(judge_place.judge, 0o600)
    rc, out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, ""), err
    got = judge_of(judge_place)
    assert got == {**mine, "VALIDATION_GATE_ALLOW_METERED": False,
                   "VALIDATION_GATE_CLAUDE_CLI_CMD": "claude"}
    assert "VALIDATION_GATE_ALLOW_METERED, VALIDATION_GATE_CLAUDE_CLI_CMD" in out
    assert "OLLAMA_URL" not in out and "OLLAMA_VERIFIER_MODEL" not in out
    before, settings_before = snapshot(judge_place.judge), snapshot(judge_place.target)
    rc, out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "")
    assert out == (f"bp-claude-seed: {judge_place.target}: nothing to add; "
                   f"{judge_place.judge}: nothing to add\n")
    assert snapshot(judge_place.judge) == before and snapshot(judge_place.target) == settings_before


@pytest.mark.parametrize("mine", [None, False, True, 0, "", "off", [], {}, 1.5])
def test_a_present_judge_key_is_never_changed(cs, judge_place, capsys, mine):
    judge_place.judge_dir.mkdir(mode=0o700)
    judge_place.judge.write_text(json.dumps({"OLLAMA_URL": mine}))
    os.chmod(judge_place.judge, 0o600)
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "")
    got = judge_of(judge_place)
    assert got["OLLAMA_URL"] == mine and type(got["OLLAMA_URL"]) is type(mine)
    assert {k: v for k, v in got.items() if k != "OLLAMA_URL"} == {
        k: v for k, v in NO_CHOICE.items() if k != "OLLAMA_URL"}


def test_a_deleted_judge_key_comes_back(cs, judge_place, capsys):
    assert run(cs, judge_place, capsys)[0] == 0
    got = judge_of(judge_place)
    del got["OLLAMA_URL"]
    judge_place.judge.write_text(json.dumps(got))
    rc, out, _ = run(cs, judge_place, capsys)
    assert rc == 0 and f"{judge_place.judge}: added OLLAMA_URL" in out
    assert judge_of(judge_place) == NO_CHOICE


def test_a_symlink_judge_config_is_refused_and_not_followed(cs, judge_place, capsys, tmp_path):
    """A link in place of config.json: refused, the link and the file it names untouched. The
    settings file was written first, so the one stderr line says so, and exit is 1."""
    judge_place.judge_dir.mkdir(mode=0o700)
    real = tmp_path / "elsewhere.json"
    real.write_text('{"x": 1}')
    judge_place.judge.symlink_to(real)
    real_before = snapshot(real)
    rc, out, err = run(cs, judge_place, capsys)
    assert rc == 1 and out == "" and err.count("\n") == 1, (rc, out, err)
    assert err.startswith(f"bp-claude-seed: {judge_place.target} was written (added statusLine, "
                          "env), but then refused: ") and "symbolic link" in err, err
    assert os.readlink(judge_place.judge) == str(real) and snapshot(real) == real_before
    assert judge_place.user() == EXPECTED_SEED and judge_leftovers(judge_place) == []


def test_a_judge_refusal_with_nothing_else_written_is_a_plain_refusal(cs, judge_place, capsys):
    """settings.json already complete: the judge's refusal is the usual one line, refused."""
    judge_place.write_user(EXPECTED_SEED)
    judge_place.judge_dir.mkdir(mode=0o700)
    judge_place.judge.write_text("{not json")
    before = snapshot(judge_place.judge)
    assert_refused(*run(cs, judge_place, capsys), "not valid JSON")
    assert snapshot(judge_place.judge) == before and judge_leftovers(judge_place) == []


def test_a_write_error_in_the_judge_directory_names_the_judge_file(cs, judge_place, capsys):
    """Review 1, Low 1: settings.json complete, the judge's directory bp's but 0500 (the mode
    check accepts it: no group or other bit), so the temp file cannot be made. The one stderr
    line is a refusal that names the judge's file, not settings.json, which the light shows."""
    if os.geteuid() == 0:
        pytest.fail("this test needs a non-root user: root writes in a 0500 directory")
    judge_place.write_user(EXPECTED_SEED)
    settings_before = snapshot(judge_place.target)
    judge_place.judge_dir.mkdir(mode=0o700)
    os.chmod(judge_place.judge_dir, 0o500)
    try:
        rc, out, err = run(cs, judge_place, capsys)
    finally:
        os.chmod(judge_place.judge_dir, 0o700)
    assert_refused(rc, out, err, f"refused: {judge_place.judge}: ")
    assert os.strerror(errno.EACCES) in err and "left as it is" in err, err
    assert str(judge_place.target) not in err, err
    assert snapshot(judge_place.target) == settings_before
    assert os.listdir(judge_place.judge_dir) == []


def test_a_link_in_place_of_the_judge_directory_is_refused(cs, judge_place, capsys, tmp_path):
    """The judge's directory is opened without following a link: a link to another directory
    is refused, and nothing is made or written in the directory it names."""
    judge_place.write_user(EXPECTED_SEED)
    other = tmp_path / "other-dir"
    other.mkdir(mode=0o700)
    judge_place.judge_dir.symlink_to(other, target_is_directory=True)
    assert_refused(*run(cs, judge_place, capsys), "not a directory")
    assert os.listdir(other) == [] and os.path.islink(judge_place.judge_dir)


def test_a_file_in_place_of_the_judge_directory_is_refused(cs, judge_place, capsys):
    judge_place.write_user(EXPECTED_SEED)
    judge_place.judge_dir.write_text("not a directory")
    assert_refused(*run(cs, judge_place, capsys), "not a directory")
    assert judge_place.judge_dir.read_text() == "not a directory"


@pytest.mark.parametrize("mode, why", [(0o770, "writable by group or others"),
                                       (0o720, "writable by group or others"),
                                       (0o701, "open to others"), (0o705, "open to others"),
                                       (0o755, "open to others")], ids=lambda v: str(v))
def test_a_judge_directory_open_to_group_writes_or_others_is_refused(cs, judge_place, capsys,
                                                                       mode, why):
    """The same mode checks as TARGET's directory, and its mode is never changed."""
    judge_place.write_user(EXPECTED_SEED)
    judge_place.judge_dir.mkdir()
    os.chmod(judge_place.judge_dir, mode)
    try:
        assert_refused(*run(cs, judge_place, capsys), why)
        assert stat.S_IMODE(os.lstat(judge_place.judge_dir).st_mode) == mode
    finally:
        os.chmod(judge_place.judge_dir, 0o700)
    assert not judge_place.judge.exists()


def test_a_judge_directory_of_another_uid_is_refused(cs, judge_place):
    judge_place.judge_dir.mkdir(mode=0o700)
    s = dataclasses.replace(judge_place.settings, uid=os.getuid() + 1)
    assert "is not owned by uid" in cs.check_directory(os.stat(judge_place.judge_dir), s)


def test_an_existing_judge_directory_keeps_its_mode(cs, judge_place, capsys):
    judge_place.judge_dir.mkdir()
    os.chmod(judge_place.judge_dir, 0o750)
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "")
    assert stat.S_IMODE(os.lstat(judge_place.judge_dir).st_mode) == 0o750
    assert judge_of(judge_place) == NO_CHOICE


@pytest.mark.parametrize("raw", [b'{"OLLAMA_URL": {"nested": 1}}', b'{"OLLAMA_URL": [1]}',
                                 b'{"OLLAMA_URL": null}', b"[]", b"{", b'{"a": 1, "a": 2}'])
def test_a_damaged_judge_seed_is_a_usage_error_and_nothing_is_written(cs, judge_place, capsys,
                                                                       raw):
    """Both seeds are read before anything is opened for writing: a damaged judge seed is exit
    2 with one line, and neither file nor the judge's directory is made."""
    judge_place.judge_seed.write_bytes(raw)
    rc, out, err = run(cs, judge_place, capsys)
    assert rc == 2 and out == "" and err.count("\n") == 1 and "seed" in err, (rc, out, err)
    assert not judge_place.target.exists() and not judge_place.judge_dir.exists()


def test_a_group_writable_judge_seed_is_refused(cs, judge_place, capsys):
    os.chmod(judge_place.judge_seed, 0o664)
    rc, _out, err = run(cs, judge_place, capsys)
    assert rc == 2 and "read-only" in err and not judge_place.target.exists()


def test_minus_zero_in_the_judge_config_is_never_rewritten(cs, judge_place, capsys):
    judge_place.write_user(EXPECTED_SEED)
    judge_place.judge_dir.mkdir(mode=0o700)
    judge_place.judge.write_bytes(b'{"OLLAMA_VERIFIER_TIMEOUT_S": -0}')
    before = snapshot(judge_place.judge)
    assert_refused(*run(cs, judge_place, capsys), "-0")
    assert snapshot(judge_place.judge) == before


def test_the_judge_config_is_only_replaced_by_a_rename(cs, judge_place, capsys, monkeypatch):
    """As for TARGET: the one open for writing in the judge's directory is a new temp file
    named .config.json.bp-claude-seed.<16 hex>.tmp (O_CREAT|O_EXCL|O_NOFOLLOW), renamed onto
    config.json; config.json itself is never opened for writing; both directories are opened
    without following a link."""
    judge_place.write_user(EXPECTED_SEED)
    judge_place.judge_dir.mkdir(mode=0o700)
    judge_place.judge.write_text('{"mine": 1}')
    events = []
    real_open, real_rename = os.open, os.rename
    writes = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_TRUNC | os.O_CREAT

    def spy_open(path, flags, mode=0o777, *, dir_fd=None):
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        events.append(("open", os.fspath(path), flags))
        return fd

    def spy_rename(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        events.append(("rename", os.fspath(src), os.fspath(dst)))
        return real_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "rename", spy_rename)
    rc, _out, err = run(cs, judge_place, capsys)
    monkeypatch.undo()
    assert (rc, err) == (0, "")
    opened = [e for e in events if e[0] == "open" and e[2] & writes]
    assert len(opened) == 1 and JUDGE_TEMP.match(opened[0][1]), events
    assert opened[0][2] & os.O_EXCL and opened[0][2] & os.O_NOFOLLOW
    assert [e for e in events if e[0] == "rename"] == [("rename", opened[0][1], "config.json")]
    dirs = [e for e in events if e[0] == "open" and e[2] & os.O_DIRECTORY]
    # TARGET's, the judge's and (read only) the home app's judge directory.
    assert len(dirs) == 3 and all(e[2] & os.O_NOFOLLOW for e in dirs), events
    assert [e[1] for e in dirs if e[2] & writes] == []
    assert judge_of(judge_place) == {"mine": 1, **NO_CHOICE}


def test_a_kill_before_the_judge_rename_leaves_it_whole_and_the_next_start_resumes(judge_place,
                                                                                    tmp_path):
    """A real process dies just before the judge's rename (settings.json needs nothing, so
    that is the only rename): config.json is byte for byte what it was, one complete 0600 temp
    file is left beside it; the next start removes it and merges as usual."""
    judge_place.write_user(EXPECTED_SEED)
    judge_place.judge_dir.mkdir(mode=0o700)
    judge_place.judge.write_text('{"mine": 1}')
    os.chmod(judge_place.judge, 0o600)
    before = snapshot(judge_place.judge)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    argv = [sys.executable, "-I", "-B", str(driver), str(SCRIPT), str(judge_place.seed),
            str(judge_place.target)]
    # The driver, not the program, reads BP_TEST_JUDGE_SEED (-I ignores only PYTHON* variables).
    env = {"PATH": "/usr/bin:/bin", "BP_TEST_JUDGE_SEED": str(judge_place.judge_seed),
           "BP_TEST_CHOICE_DIR": str(judge_place.choice_dir)}
    proc = subprocess.run([*argv, "die-before-rename"], capture_output=True, text=True,
                          timeout=60, env=env)
    assert proc.returncode == 137, proc.stderr
    assert snapshot(judge_place.judge) == before
    left = judge_leftovers(judge_place)
    assert len(left) == 1 and JUDGE_TEMP.match(left[0]), left
    tmp = judge_place.judge_dir / left[0]
    assert stat.S_IMODE(os.lstat(tmp).st_mode) == 0o600
    assert json.loads(tmp.read_text()) == {"mine": 1, **NO_CHOICE}
    proc = subprocess.run([*argv, "normal"], capture_output=True, text=True, timeout=60, env=env)
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    assert judge_leftovers(judge_place) == []
    assert judge_of(judge_place) == {"mine": 1, **NO_CHOICE}


def test_only_the_judge_configs_own_stale_temp_files_are_removed(cs, judge_place, capsys):
    judge_place.judge_dir.mkdir(mode=0o700)
    stale = judge_place.judge_dir / ".config.json.bp-claude-seed.0123456789abcdef.tmp"
    stale.write_text("{partial")
    keep = [judge_place.judge_dir / ".settings.json.bp-claude-seed.0123456789abcdef.tmp",
            judge_place.judge_dir / ".config.json.bp-claude-seed.0123.tmp",
            judge_place.judge_dir / "completion_gate.log"]
    for k in keep:
        k.write_text("keep")
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "")
    assert not stale.exists() and all(k.exists() for k in keep)


def test_a_second_start_is_refused_while_one_holds_the_lock_and_touches_no_judge_file(
        judge_place, tmp_path):
    """Start A pauses before its first rename with the lock held; start B is refused with one
    line, makes no judge directory and writes nothing; A then completes both files."""
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    ready, go = tmp_path / "ready", tmp_path / "go"
    env = {"PATH": "/usr/bin:/bin", "BP_TEST_JUDGE_SEED": str(judge_place.judge_seed),
           "BP_TEST_CHOICE_DIR": str(judge_place.choice_dir)}
    argv = [sys.executable, "-I", "-B", str(driver), str(SCRIPT), str(judge_place.seed),
            str(judge_place.target)]
    a = subprocess.Popen([*argv, "pause-before-rename", str(ready), str(go)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        for _ in range(400):
            if ready.exists() or a.poll() is not None:
                break
            time.sleep(0.025)
        assert ready.exists(), a.communicate(timeout=10)
        b = subprocess.run([*argv, "normal"], capture_output=True, text=True, timeout=10, env=env)
        assert_refused(b.returncode, b.stdout, b.stderr, "another")
        assert not judge_place.judge_dir.exists()
        go.touch()
        out, err = a.communicate(timeout=10)
    finally:
        if a.poll() is None:
            a.kill()
            a.wait()
    assert (a.returncode, err) == (0, ""), err
    assert judge_place.user() == EXPECTED_SEED and judge_of(judge_place) == NO_CHOICE



# --- --judge-only: the judge's config at each terminal session (the owner's ruling W34) --------


def driver_env(place, judge_only: bool = True) -> dict:
    env = {"PATH": "/usr/bin:/bin", "BP_TEST_JUDGE_SEED": str(place.judge_seed),
           "BP_TEST_CHOICE_DIR": str(place.choice_dir)}
    if judge_only:
        env["BP_TEST_JUDGE_ONLY"] = "1"
    return env


@pytest.mark.parametrize("args", [["--judge-only", "--judge-only"], ["--judge-only", "x"],
                                  ["--judge"], ["--judge-only=1"], ["-j"], [""]])
def test_any_argument_but_judge_only_alone_is_refused(cs, judge_place, capsys, args):
    rc, out, err = run(cs, judge_place, capsys, *args)
    assert rc == 2 and out == "" and err.count("\n") == 1 and "--judge-only" in err, err
    assert not judge_place.target.exists() and not judge_place.judge_dir.exists()


def test_judge_only_follows_the_choice_and_never_touches_settings_json(cs, judge_place,
                                                                         capsys):
    """settings.json lacks every seed key, so a full start would write it: --judge-only leaves
    its bytes, inode, mode and mtime, and writes only the judge's config, with the choice."""
    judge_place.write_user({"mine": 1})
    before = snapshot(judge_place.target)
    choose(judge_place, PICK)
    rc, out, err = run(cs, judge_place, capsys, "--judge-only")
    assert (rc, err) == (0, ""), err
    assert snapshot(judge_place.target) == before and judge_place.leftovers() == ["validation-gate"]
    assert judge_of(judge_place) == chosen(PICK)
    assert out.count("\n") == 1 and out.startswith(f"bp-claude-seed: {judge_place.judge}: added ")
    assert str(judge_place.target) + ":" not in out and PICK not in out, out


def test_judge_only_makes_no_settings_json_and_reads_no_settings_seed(cs, judge_place, capsys):
    """The judge half alone: a damaged settings seed (a usage error for a full start) is not
    even read, and an absent settings.json stays absent."""
    judge_place.seed.write_text("{")
    rc, _out, err = run(cs, judge_place, capsys, "--judge-only")
    assert (rc, err) == (0, ""), err
    assert not judge_place.target.exists() and judge_of(judge_place) == NO_CHOICE
    rc, _out, err = run(cs, judge_place, capsys)
    assert rc == 2 and "seed" in err


def test_judge_only_is_idempotent(cs, judge_place, capsys):
    choose(judge_place, PICK)
    rc, _out, err = run(cs, judge_place, capsys, "--judge-only")
    assert (rc, err) == (0, "")
    before = snapshot(judge_place.judge)
    rc, out, err = run(cs, judge_place, capsys, "--judge-only")
    assert (rc, err) == (0, "")
    assert out == f"bp-claude-seed: {judge_place.judge}: nothing to add\n"
    assert snapshot(judge_place.judge) == before and judge_leftovers(judge_place) == []


def test_each_session_applies_the_choice_as_it_is_now(cs, judge_place, capsys):
    """A first terminal start before setup (no choice: claude-cli), then sessions: each picks up
    the setup page's choice as it is then, the way a restart did before W34."""
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == NO_CHOICE
    settings_before = snapshot(judge_place.target)
    for model in (PICK, LISTED[0], PICK):
        choose(judge_place, model)
        rc, _out, err = run(cs, judge_place, capsys, "--judge-only")
        assert (rc, err) == (0, "") and judge_of(judge_place) == chosen(model)
    judge_place.choice.unlink()
    rc, _out, err = run(cs, judge_place, capsys, "--judge-only")
    assert (rc, err) == (0, "") and judge_of(judge_place) == NO_CHOICE
    assert snapshot(judge_place.target) == settings_before


def test_judge_only_says_a_refused_choice_as_a_start_does(cs, judge_place, capsys):
    choose(judge_place, "not-listed:1b")
    rc, out, err = run(cs, judge_place, capsys, "--judge-only")
    assert rc == 1 and out.count("\n") == 1, (out, err)
    assert err.startswith("bp-claude-seed: refused: ") and "not-listed" not in err, err
    assert err.endswith("; validation-gate's judge uses claude -p\n"), err
    assert judge_of(judge_place) == NO_CHOICE and not judge_place.target.exists()


def test_judge_only_waits_for_a_start_holding_the_lock_then_applies_the_choice(judge_place,
                                                                                tmp_path):
    """A full start pauses before its first rename, lock held: a session's --judge-only run
    waits (it is not refused, and writes nothing meanwhile), then applies the choice."""
    choose(judge_place, PICK)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    ready, go = tmp_path / "ready", tmp_path / "go"
    argv = [sys.executable, "-I", "-B", str(driver), str(SCRIPT), str(judge_place.seed),
            str(judge_place.target)]
    a = subprocess.Popen([*argv, "pause-before-rename", str(ready), str(go)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=driver_env(judge_place, judge_only=False))
    b = None
    try:
        for _ in range(400):
            if ready.exists() or a.poll() is not None:
                break
            time.sleep(0.025)
        assert ready.exists(), a.communicate(timeout=10)
        b = subprocess.Popen([*argv, "normal"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=driver_env(judge_place))
        time.sleep(1.0)
        assert b.poll() is None, b.communicate(timeout=10)
        assert not judge_place.judge_dir.exists()
        go.touch()
        out_a, err_a = a.communicate(timeout=10)
        out_b, err_b = b.communicate(timeout=10)
    finally:
        for p in (a, b):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait()
    assert (a.returncode, err_a) == (0, ""), err_a
    assert (b.returncode, err_b) == (0, ""), err_b
    assert out_b == f"bp-claude-seed: {judge_place.judge}: nothing to add\n", out_b
    assert judge_place.user() == EXPECTED_SEED and judge_of(judge_place) == chosen(PICK)
    assert judge_leftovers(judge_place) == [] and judge_place.leftovers() == ["validation-gate"]



def test_judge_only_gives_up_on_a_lock_held_past_its_own_bound(cs, judge_place, capsys,
                                                                monkeypatch):
    """A lock held longer than JUDGE_LOCK_WAIT_S (3 s shipped, under bp-login-shell's 5 s; 0.3 s
    here): the run is refused with one line after about that long, and writes nothing."""
    import fcntl
    assert (cs.JUDGE_LOCK_WAIT_S, cs.LOCK_POLL_S) == (3.0, 0.05)
    monkeypatch.setattr(cs, "JUDGE_LOCK_WAIT_S", 0.3)
    choose(judge_place, PICK)
    fd = os.open(judge_place.dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = time.monotonic()
        rc, out, err = run(cs, judge_place, capsys, "--judge-only")
        took = time.monotonic() - started
    finally:
        os.close(fd)
    assert_refused(rc, out, err, "another")
    assert 0.3 <= took < 1.5, took
    assert not judge_place.judge_dir.exists()
    rc, _out, err = run(cs, judge_place, capsys, "--judge-only")
    assert (rc, err) == (0, "") and judge_of(judge_place) == chosen(PICK)


def test_the_choice_is_read_with_the_lock_held(cs, judge_place, capsys, monkeypatch):
    """Review w34 r1: a run that waited for the lock must apply the choice as it is once it
    holds it, not as it was when it started waiting."""
    events = []
    real_lock, real_read = cs.lock_directory, cs.read_choice
    monkeypatch.setattr(cs, "lock_directory",
                        lambda *a, **k: (events.append("lock"), real_lock(*a, **k))[1])
    monkeypatch.setattr(cs, "read_choice",
                        lambda *a, **k: (events.append("choice"), real_read(*a, **k))[1])
    for args in (["--judge-only"], []):
        events.clear()
        rc, _out, err = run(cs, judge_place, capsys, *args)
        assert (rc, err) == (0, "") and events == ["lock", "choice"], (args, events)

def test_two_sessions_opened_at_once_both_apply_the_choice_20_times(judge_place, tmp_path):
    """ttyd allows two clients (-m 2): two --judge-only runs started together, 20 rounds, the
    choice changed before each. Both exit 0 with no stderr line, the config is whole and names
    that round's choice, and no temp file is left."""
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    argv = [sys.executable, "-I", "-B", str(driver), str(SCRIPT), str(judge_place.seed),
            str(judge_place.target), "normal"]
    env = driver_env(judge_place)
    for i in range(20):
        model = LISTED[i % 2]
        choose(judge_place, model)
        procs = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=env) for _ in range(2)]
        results = [p.communicate(timeout=30) for p in procs]
        for p, (_out, err) in zip(procs, results):
            assert (p.returncode, err) == (0, ""), (i, err)
        assert judge_of(judge_place) == chosen(model), i
        assert judge_leftovers(judge_place) == [], i
        assert stat.S_IMODE(os.lstat(judge_place.judge).st_mode) == 0o600
    assert not judge_place.target.exists()


def test_the_image_build_checks_the_judge_seed_with_the_programs_own_reader():
    """The same build step makes the judge's seed root 0644 (checked with stat) and reads it
    with the program's own reader, so an image whose judge seed it would refuse cannot be
    built."""
    text = "\n".join(line for line in DOCKERFILE.read_text().splitlines()
                     if not line.lstrip().startswith("#"))
    flat = re.sub(r"\\\n", " ", text)
    steps = [s for s in re.split(r"\n(?=[A-Z]+ )", flat) if s.startswith("RUN ")]
    step = next((s for s in steps if "bp-claude-seed" in s), None)
    assert step is not None, "no build step checks the seed"
    for want in ("judge=/opt/bp/claude-seed/validation-gate-config.json", "read_judge_seed(",
                 '"$(stat -c \'%u:%g:%a\' "$judge")" = "0:0:644"', 'chmod 0644 "$seed" "$judge"'):
        assert want in step, want


# --- the judge's model, the user's choice (Marc's ruling, 2026-11-20) --------------------------
#
# The home app's setup form stores the pick as judge/model.json in bphome-data (bp-judge/1: the
# name and the list it was checked against; judge/ 0750 and the file 0640, the home app's uid
# 7108); workspace mounts that subpath alone, read-only, at /data/setup/judge, and the program
# follows it into OLLAMA_VERIFIER_MODEL, and into VALIDATION_GATE_JUDGE claude-cli without one.


def home_modules():
    sys.path.insert(0, str(REPO_ROOT / "home"))
    try:
        from bphome import ollama, setupform  # noqa: PLC0415
        from bphome.store import Store  # noqa: PLC0415
    finally:
        sys.path.remove(str(REPO_ROOT / "home"))
    return ollama, setupform, Store


def assert_choice_refused(rc, out, err, place, why: str):
    """The run went on (both files merged, the judge on claude -p, the stdout line), then one
    stderr line said what was refused, naming the file or directory and never a model."""
    assert rc == 1, (rc, out, err)
    assert out.count("\n") == 1 and out.startswith("bp-claude-seed: "), out
    assert err.count("\n") == 1 and err.startswith("bp-claude-seed: refused: "), err
    assert err.endswith("; validation-gate's judge uses claude -p\n") and why in err, err
    for name in (PICK, *LISTED, "gemma"):
        assert name not in err, err
    assert place.user() == EXPECTED_SEED and judge_of(place) == NO_CHOICE


def test_the_choice_constants_are_the_home_apps(cs):
    """The path, schema, uid and name limits are the home app's own: its file, its uid (the
    compose user of bphome), and its check of Ollama's answer."""
    ollama, setupform, _store = home_modules()
    s = cs.Settings()
    assert (s.choice_dir, s.choice_uid, s.choice_path) == (
        cs.CHOICE_DIR, cs.CHOICE_UID, "/data/setup/judge/model.json")
    assert (cs.CHOICE_DIR, cs.CHOICE_UID) == ("/data/setup/judge", 7108)
    assert (cs.CHOICE_NAME, cs.CHOICE_SCHEMA) == (setupform.JUDGE_FILE, setupform.JUDGE_SCHEMA)
    assert (cs.MAX_MODELS, cs.MAX_MODEL_NAME) == (ollama.MAX_MODELS, ollama.MAX_MODEL_NAME)
    assert cs.OWNED_SETTINGS == ("VALIDATION_GATE_JUDGE", "OLLAMA_VERIFIER_MODEL")
    assert (cs.OWNED_RECORD, cs.FALLBACK_JUDGE) == (OWNS, "claude-cli")


def test_the_choice_the_home_app_stores_reaches_the_judge_config(cs, judge_place, capsys,
                                                                  tmp_path):
    """The setup form's own writer (setupform.write_judge into a Store) and this program's
    reader agree: the stored pick becomes OLLAMA_VERIFIER_MODEL, with auto; the line names keys
    and never the model."""
    _ollama, setupform, Store = home_modules()
    data = tmp_path / "bphome-data"
    data.mkdir(mode=0o700)
    setupform.write_judge(Store(data), PICK, tuple(LISTED))
    settings = dataclasses.replace(judge_place.settings, choice_dir=str(data / "judge"))
    rc = cs.main([], settings)
    out, err = capsys.readouterr()
    assert (rc, err) == (0, ""), err
    assert judge_of(judge_place) == chosen(PICK)
    assert "OLLAMA_VERIFIER_MODEL" in out and PICK not in out


def test_no_choice_file_or_no_directory_is_claude_p_and_no_refusal(cs, judge_place, capsys):
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == NO_CHOICE
    os.rmdir(judge_place.choice_dir)
    rc, out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == NO_CHOICE
    assert out.endswith(f"{judge_place.judge}: nothing to add\n")


def test_a_seed_owned_value_follows_each_new_choice(cs, judge_place, capsys):
    """Choice, another choice, no choice: each start sets the two keys the program owns, the
    record follows, a start with nothing new writes nothing."""
    choose(judge_place, PICK)
    rc, out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == chosen(PICK)
    choose(judge_place, "example-model:1b")
    rc, out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == chosen("example-model:1b")
    assert out.endswith(f"{judge_place.judge}: changed OLLAMA_VERIFIER_MODEL, {OWNS}\n"), out
    before = snapshot(judge_place.judge)
    rc, out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and out.endswith(f"{judge_place.judge}: nothing to add\n")
    assert snapshot(judge_place.judge) == before
    os.unlink(judge_place.choice)
    rc, out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == NO_CHOICE
    assert out.endswith(f"{judge_place.judge}: changed VALIDATION_GATE_JUDGE, {OWNS}, "
                        "removed OLLAMA_VERIFIER_MODEL\n"), out


def test_a_hand_edited_value_is_kept_and_forgotten_by_the_record(cs, judge_place, capsys):
    """bp changes the model by hand: a new choice leaves it, the record drops it (so it is
    never taken back), and the key the program still owns keeps following. A judge bp set by
    hand is kept too."""
    choose(judge_place, PICK)
    assert run(cs, judge_place, capsys)[0] == 0
    mine = judge_of(judge_place)
    mine["OLLAMA_VERIFIER_MODEL"] = "my-own:3b"
    judge_place.judge.write_text(json.dumps(mine))
    choose(judge_place, "example-model:1b")
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "")
    got = judge_of(judge_place)
    assert got["OLLAMA_VERIFIER_MODEL"] == "my-own:3b"
    assert got[OWNS] == {"VALIDATION_GATE_JUDGE": "auto"}
    # The same value again is still bp's: the record never takes it back.
    got["OLLAMA_VERIFIER_MODEL"] = "example-model:1b"
    judge_place.judge.write_text(json.dumps(got))
    assert run(cs, judge_place, capsys)[0] == 0
    assert judge_of(judge_place)[OWNS] == {"VALIDATION_GATE_JUDGE": "auto"}
    # No choice: the owned judge goes to claude-cli, bp's model stays.
    os.unlink(judge_place.choice)
    assert run(cs, judge_place, capsys)[0] == 0
    got = judge_of(judge_place)
    assert (got["VALIDATION_GATE_JUDGE"], got["OLLAMA_VERIFIER_MODEL"]) == ("claude-cli",
                                                                           "example-model:1b")
    # bp sets the judge by hand: it is kept whatever the choice, and nothing is owned.
    got["VALIDATION_GATE_JUDGE"] = "ollama"
    judge_place.judge.write_text(json.dumps(got))
    choose(judge_place, PICK)
    assert run(cs, judge_place, capsys)[0] == 0
    got = judge_of(judge_place)
    assert (got["VALIDATION_GATE_JUDGE"], got["OLLAMA_VERIFIER_MODEL"]) == ("ollama",
                                                                           "example-model:1b")
    assert OWNS not in got


@pytest.mark.parametrize("record", [None, "x", [], 1, {"OLLAMA_VERIFIER_MODEL": True},
                                    {"OLLAMA_VERIFIER_MODEL": 1.0}, {"VALIDATION_GATE_JUDGE": "y"}])
def test_a_record_that_is_not_the_programs_owns_nothing(cs, judge_place, capsys, record):
    """A record bp changed does not make bp's values the program's: only a value equal, and of
    the same type, to the one recorded is."""
    judge_place.judge_dir.mkdir(mode=0o700)
    judge_place.judge.write_text(json.dumps({"OLLAMA_VERIFIER_MODEL": 1, OWNS: record,
                                             "VALIDATION_GATE_JUDGE": "x"}))
    os.chmod(judge_place.judge, 0o600)
    choose(judge_place, PICK)
    assert run(cs, judge_place, capsys)[0] == 0
    got = judge_of(judge_place)
    assert (got["OLLAMA_VERIFIER_MODEL"], got["VALIDATION_GATE_JUDGE"]) == (1, "x")
    assert OWNS not in got


def test_an_unknown_name_is_refused_at_the_seed(cs, judge_place, capsys):
    """A model that is not in the list stored with it: refused, the judge on claude -p, the
    terminal's start goes on and settings.json is written."""
    choose(judge_place, "gemma4:26b")
    rc, out, err = run(cs, judge_place, capsys)
    assert_choice_refused(rc, out, err, judge_place,
                          f"{judge_place.choice} names a model that is not in the list")
    assert "added statusLine, env" in out


LONG = "m" * 201


@pytest.mark.parametrize("raw, why", [
    (b"{not json", "is not valid JSON"),
    (b"[]", "is not a bp-judge/1 object"),
    (b'{"schema":"bp-judge/1","model":"users-own-judge:7b"}', "is not a bp-judge/1 object"),
    (b'{"schema":"bp-judge/1","model":"users-own-judge:7b","models":["users-own-judge:7b"],'
     b'"x":1}', "is not a bp-judge/1 object"),
    (b'{"schema":"bp-judge/2","model":"users-own-judge:7b","models":["users-own-judge:7b"]}',
     "is not bp-judge/1"),
    (b'{"schema":"bp-judge/1","model":"users-own-judge:7b","models":[]}', "holds no list"),
    (b'{"schema":"bp-judge/1","model":"users-own-judge:7b","models":"users-own-judge:7b"}',
     "holds no list"),
    (json.dumps({"schema": "bp-judge/1", "model": "m:1",
                 "models": ["m:1"] + [f"m{i}" for i in range(500)]}).encode(), "holds no list"),
    (b'{"schema":"bp-judge/1","model":"a b","models":["a b"]}', "not a model name"),
    (b'{"schema":"bp-judge/1","model":"caf\\u00e9","models":["caf\\u00e9"]}', "not a model name"),
    (b'{"schema":"bp-judge/1","model":"a\\nb","models":["a\\nb"]}', "not a model name"),
    (b'{"schema":"bp-judge/1","model":"","models":[""]}', "not a model name"),
    (json.dumps({"schema": "bp-judge/1", "model": LONG, "models": [LONG]}).encode(),
     "not a model name"),
    (b'{"schema":"bp-judge/1","model":7,"models":[7]}', "not a model name"),
    (b'{"schema":"bp-judge/1","model":"m:1","models":["m:1","bad name"]}', "not a model name"),
    (b'{"schema":"bp-judge/1","model":"m:1","model":"m:1","models":["m:1"]}', "not valid JSON"),
    (b"[" * 40 + b"]" * 40, "is not a bp-judge/1 object"),
    (b"[" * 200000 + b"]" * 200000, "is not valid JSON"),  # the parser runs out of stack
], ids=lambda v: v[:40] if isinstance(v, bytes) else v)
def test_a_choice_file_that_is_not_bp_judge_1_is_refused(cs, judge_place, capsys, raw, why):
    choose(judge_place, None, raw=raw)
    rc, out, err = run(cs, judge_place, capsys)
    assert_choice_refused(rc, out, err, judge_place, why)
    assert f"refused: {judge_place.choice} " in err, err


def test_a_name_at_the_limits_is_accepted(cs, judge_place, capsys):
    edge = "!" + "~" * 199
    models = [edge] + [f"m{i}" for i in range(499)]
    choose(judge_place, edge, models)
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == chosen(edge)


def test_a_symlinked_choice_file_is_refused_and_not_followed(cs, judge_place, capsys, tmp_path):
    """A link in place of model.json, to a valid file of the right owner, or dangling."""
    real = tmp_path / "elsewhere.json"
    real.write_text(json.dumps({"schema": "bp-judge/1", "model": PICK, "models": LISTED}))
    os.chmod(real, 0o640)
    judge_place.choice.symlink_to(real)
    assert_choice_refused(*run(cs, judge_place, capsys), judge_place, "is a symbolic link")
    judge_place.choice.unlink()
    judge_place.choice.symlink_to(tmp_path / "nowhere.json")
    assert_choice_refused(*run(cs, judge_place, capsys), judge_place, "is a symbolic link")


def test_a_symlinked_choice_directory_is_refused_and_not_followed(cs, judge_place, capsys,
                                                                   tmp_path):
    other = tmp_path / "other-judge"
    other.mkdir(mode=0o750)
    os.chmod(other, 0o750)
    (other / "model.json").write_text(json.dumps({"schema": "bp-judge/1", "model": PICK,
                                                  "models": LISTED}))
    os.chmod(other / "model.json", 0o640)
    os.rmdir(judge_place.choice_dir)
    judge_place.choice_dir.symlink_to(other, target_is_directory=True)
    assert_choice_refused(*run(cs, judge_place, capsys), judge_place,
                          f"{judge_place.choice_dir} is not a directory")


def test_a_choice_of_another_owner_is_refused(cs, judge_place, capsys):
    """Not the home app's uid: the directory (checked first) and the file, by their stat."""
    choose(judge_place, PICK)
    other = dataclasses.replace(judge_place.settings, choice_uid=os.getuid() + 1)
    rc = cs.main([], other)
    out, err = capsys.readouterr()
    assert_choice_refused(rc, out, err, judge_place,
                          f"{judge_place.choice_dir} is not owned by uid {os.getuid() + 1}")
    file_stat = os.stat(judge_place.choice)
    assert cs.choice_problem(file_stat, other, directory=False) == (
        f"is not owned by uid {os.getuid() + 1}")
    assert cs.choice_problem(file_stat, judge_place.settings, directory=False) is None
    assert cs.choice_problem(file_stat, judge_place.settings, directory=True) == (
        "is not a directory")


@pytest.mark.parametrize("which, mode", [("dir", 0o770), ("dir", 0o752), ("dir", 0o755),
                                         ("dir", 0o751), ("dir", 0o754), ("file", 0o660),
                                         ("file", 0o642), ("file", 0o662), ("file", 0o644),
                                         ("file", 0o604), ("file", 0o641)])
def test_a_choice_writable_by_group_or_open_to_others_is_refused(cs, judge_place, capsys, which,
                                                                 mode):
    """Review 2, MEDIUM: the stack's reader rule (home/bphome/secretfile.py), as the seed's own
    check_directory: no group write bit and no bit at all for others; group read is allowed."""
    choose(judge_place, PICK)
    os.chmod(judge_place.choice_dir if which == "dir" else judge_place.choice, mode)
    try:
        where = judge_place.choice_dir if which == "dir" else judge_place.choice
        assert_choice_refused(*run(cs, judge_place, capsys), judge_place,
                              f"{where} is writable by its group or open to others "
                              f"(mode {mode:04o})")
    finally:
        os.chmod(judge_place.choice_dir, 0o750)


@pytest.mark.parametrize("mode", [0o640, 0o600, 0o400])
def test_a_choice_readable_by_its_group_only_is_accepted(cs, judge_place, capsys, mode):
    """The file 0640 (as the home app writes it), 0600 or 0400, in its 0750 directory (as the
    init image makes it); 0700 and 0710 directories too."""
    choose(judge_place, PICK, mode=mode)
    for dir_mode in (0o700, 0o710):
        os.chmod(judge_place.choice_dir, dir_mode)
        rc, _out, err = run(cs, judge_place, capsys)
        assert (rc, err) == (0, "") and judge_of(judge_place) == chosen(PICK)
    os.chmod(judge_place.choice_dir, 0o750)
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == chosen(PICK)


def test_a_fifo_or_a_directory_as_the_choice_is_refused_without_blocking(cs, judge_place,
                                                                          capsys):
    os.mkfifo(judge_place.choice, 0o640)
    assert_choice_refused(*run(cs, judge_place, capsys), judge_place, "is not a regular file")
    os.unlink(judge_place.choice)
    judge_place.choice.mkdir(mode=0o750)
    assert_choice_refused(*run(cs, judge_place, capsys), judge_place, "is not a regular file")


def test_a_choice_too_large_is_refused(cs, judge_place, capsys):
    choose(judge_place, None, raw=b" " * (cs.MAX_BYTES + 1))
    assert_choice_refused(*run(cs, judge_place, capsys), judge_place, "is too large")


def test_a_refused_choice_never_blocks_settings_or_a_choice_made_later(cs, judge_place, capsys):
    """A refused file does not stop the start: settings.json is merged on a first start, the
    judge is claude-cli; once the home app's file is right again, the next start follows it."""
    choose(judge_place, None, raw=b"{")
    rc, out, err = run(cs, judge_place, capsys)
    assert_choice_refused(rc, out, err, judge_place, "is not valid JSON")
    assert f"{judge_place.target}: added statusLine, env" in out
    choose(judge_place, PICK)
    rc, _out, err = run(cs, judge_place, capsys)
    assert (rc, err) == (0, "") and judge_of(judge_place) == chosen(PICK)


@pytest.mark.parametrize("seed, why", [
    ({**EXPECTED_JUDGE_SEED, "OLLAMA_VERIFIER_MODEL": "gemma4:26b"}, "the user's choice"),
    ({**EXPECTED_JUDGE_SEED, OWNS: "x"}, "the user's choice"),
    ({k: v for k, v in EXPECTED_JUDGE_SEED.items() if k != "VALIDATION_GATE_JUDGE"},
     "names no VALIDATION_GATE_JUDGE"),
    ({**EXPECTED_JUDGE_SEED, "VALIDATION_GATE_JUDGE": 1}, "names no VALIDATION_GATE_JUDGE"),
])
def test_a_judge_seed_that_names_a_model_is_a_damaged_seed(cs, judge_place, capsys, seed, why):
    """The image cannot ship a model again: a seed with one (or the record, or without the
    judge key) is exit 2 before anything is written."""
    judge_place.judge_seed.write_text(json.dumps(seed))
    rc, out, err = run(cs, judge_place, capsys)
    assert rc == 2 and out == "" and why in err, (rc, out, err)
    assert not judge_place.target.exists() and not judge_place.judge_dir.exists()
