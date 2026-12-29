#!/usr/bin/env python3
"""Install and check the workspace image's root-owned guard copies (Task 4.8, M4 slice S6).

Claude Code's managed settings arm governance's four PreToolUse guards (destructive-action,
credential-write, secret-output and, since Task 4.9, install-gate) from copies outside the
plugin tree, launched through
/opt/bp/libexec/bp-guard-run (spec open call N4, option a). The copies are taken at build time
from the governance component that build/stage_component.py staged at its components.lock
commit; nothing of governance is copied into this repository.

Usage:
  managed_guards.py install STAGED ROOT PLAN
      In the image's final stage, as root. STAGED is the staged governance component
      (STAGED/COMMIT, STAGED/guards/...). Refuses unless STAGED/COMMIT is the governance commit
      of PLAN (build/components/claude-seed.json, kept equal to components.lock by
      tests/unit/test_seed_marketplace.py) and each of FILES is a regular file with one link in
      STAGED/guards. Then creates ROOT/opt/bp/guards (absent before), mode 0755, and copies
      FILES into it, mode 0644.

  managed_guards.py verify STAGED ROOT PLAN [--owner UID]
      In the image's final stage, after the rootfs and the managed settings are in place (ROOT is
      "/"; the owner is root, 0, unless given). Refuses unless:
      - STAGED/COMMIT is PLAN's governance commit;
      - every directory from ROOT down to opt/bp/guards and to opt/bp/libexec is a directory,
        not a link, owned by UID, mode exactly 0755;
      - opt/bp/guards holds exactly FILES, each a regular file with one link, owned by UID, mode
        exactly 0644, whose SHA-256 equals the staged file's and the plugin seed's copy
        (opt/bp/claude-seed/marketplace/plugins/governance/guards/<file>);
      - opt/bp/libexec/bp-guard-run is a regular file with one link, owned by UID, mode exactly
        0755, whose constants name the interpreter /usr/bin/python3, the directory
        /opt/bp/guards, guards that are all among FILES, and a TIMEOUT_S and REAP_S that are
        both numbers greater than 0;
      - guards/README.md has a library row for each of LIBRARIES (web_approval.py, which the
        install gate loads from its own directory);
      - etc/claude-code/managed-settings.json registers each of the launcher's guards exactly
        once, under PreToolUse, with the matcher governance's guards/README.md documents for it,
        the one constant command COMMAND, a timeout longer than the launcher's own limit, and
        "onFailure": "block", and registers no other hook;
      - the managed `env` pins each variable of HOOK_ENV to its value (the hook shell's PATH,
        SHELL, CLAUDE_CODE_SHELL and CLAUDE_CODE_SHELL_PREFIX, and the loader and shell
        start-up variables), so no lower settings file can choose, wrap or load the hooks' shell.
      - opt/bp/claude-policy holds exactly POLICY_FILES in directories of UID, 0755, each a
        regular file with one link, owned by UID, 0644, and opt/bp/libexec/bp-hook-list is
        UID's, 0755; the recheck mod's GUARDS are the managed registrations (name and matcher,
        in order), its limit is longer than the launcher's, and the managed file allows, adds,
        enables and prepends that mod, with the built-in sec-default kept after it.
      - each guard that judges Bash calls uses its input exactly as BASH_READS lists. The mod does
        not judge a Bash call again while its command is the same, so a guard that starts to read
        another field must fail here: change the mod first, then the list.
      - no launched guard's main() (nor what it calls in its file, nor the file's top level) names
        governance's bundled bulletproof-core, which is not among FILES: a guard whose decision
        needs it must fail here, not in the terminal.
      So none of the image's users (7300, 7400, 7401) can change a guard, the launcher, the
      recheck mod or the directories they are in, a guard copy is byte for byte governance's at the locked commit,
      and the managed file starts exactly the launcher on exactly the shipped guards.

Exit codes: 0 done; 1 refused; 2 usage, an unreadable file or a malformed plan.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import os
import re
import shutil
import stat
import sys
from pathlib import Path

# governance--v0.8.0 guards/ (these files are v0.6.1's but install_gate_guard.py; the four guards decide by themselves
# here: the core bundled under guards/_vendor is used by the plugin's own launcher, plugin_guard.py, and, since v0.8.0, by
# install_gate_guard.py when it is started as a script, while bp-guard-run calls its main(); check_core holds that; v0.4.1's were v0.4.0's, unchanged; v0.3.16's but destructive_action_guard.py, whose `git add`
# staging pattern no longer backtracks exponentially and matches the same strings,
# install_gate_guard.py, whose log file mode is written with stat constants, the same 0640,
# and telegram_approval.py, not among FILES): the
# four guards the managed settings arm, the secret-output
# guard's redactor (it falls open without it), the masking module the destructive-action
# guard imports, and the web approver the install gate loads from its own directory
# (importlib on a file path beside it; Task 4.9).
FILES = ("credential_write_guard.py", "destructive_action_guard.py", "install_gate_guard.py",
         "redact-secrets.py", "secret_output_guard.py", "text_masking.py", "web_approval.py")
# The libraries among FILES that a guard loads by file path from its own directory: each must
# have its own row in guards/README.md's table (second cell "(library)" or "(library + ...)"),
# as each guard must have its event and matcher there.
LIBRARIES = ("web_approval.py",)
GUARD_DIR = "/opt/bp/guards"
LAUNCHER = "/opt/bp/libexec/bp-guard-run"
PYTHON = "/usr/bin/python3"
MANAGED = "/etc/claude-code/managed-settings.json"
SEED_GUARDS = "/opt/bp/claude-seed/marketplace/plugins/governance/guards"
COMPONENT = "governance"
EVENT = "PreToolUse"
COMMAND = ("/usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B "
           + LAUNCHER + " {name}")
HOOK_KEYS = {"type", "command", "timeout", "onFailure"}
# The launcher's limit on a guard is TIMEOUT_S, then two reaping waits of REAP_S; the hook
# timeout must be longer. Both must be numbers above 0.
LIMITS = ("TIMEOUT_S", "REAP_S")
# What a managed hook command meets before `env -i` clears it, pinned in the managed `env`
# (which overrides the same variable from the shell and from every lower settings file): the
# shell's PATH, SHELL and CLAUDE_CODE_SHELL (both pinned so neither can choose a shell;
# CLAUDE_CODE_SHELL is the Bash tool's, pinned to /bin/bash because governance's secret-output
# rewrite needs bash or zsh: m38-s44, 2026-11-20), the
# wrapper CLAUDE_CODE_SHELL_PREFIX (it wraps every shell-form hook command; env-vars page), and
# what could load code into that shell or into /usr/bin/env (GCONV_PATH: glibc's
# iconv modules, 2026-11-23).
HOOK_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin", "SHELL": "/bin/sh", "LD_PRELOAD": "",
    "LD_LIBRARY_PATH": "", "LD_AUDIT": "", "GCONV_PATH": "", "BASH_ENV": "", "ENV": "", "SHELLOPTS": "", "PS4": "",
    "CLAUDE_CODE_SHELL_PREFIX": "", "CLAUDE_CODE_SHELL": "/bin/bash", "PYTHONPATH": "",
}
# 0755 and 0644: root-owned copies that Claude Code runs as the workspace's unprivileged
# user, who must read them and must not change them
# (tests/unit/test_shared_file_modes.py pins both).
DIR_MODE = stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
FILE_MODE = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH
LAUNCHER_MODE = 0o755
# The mod that runs the guards again on a call a person's own hook changed (gap G7), and the
# program that lists such hooks. The mod counts as the organisation's only from a folder that
# nobody but root can change, with the managed settings below.
POLICY_DIR = "/opt/bp/claude-policy"
POLICY_MARKET = "bulletproof-policy"
RECHECK = "recheck@" + POLICY_MARKET
RECHECK_JS = "plugins/recheck/hooks/register.js"
POLICY_FILES = (".claude-plugin/marketplace.json", "plugins/recheck/.claude-plugin/plugin.json",
                "plugins/recheck/hooks/hooks.json", RECHECK_JS)
HOOK_LIST = "/opt/bp/libexec/bp-hook-list"
# prependPlugins replaces Claude Code's own list, so its built-in guard must be named too.
PREPENDED = [RECHECK, "sec-default@builtin"]
# Every use of `payload` and `tool_input` in the guards that judge Bash calls. Of a Bash call
# they read only `command`; the other fields are those of the memory tools (destructive-action).
BASH_READS = {
    "destructive_action_guard.py": (
        "(payload.get('tool_input') or {}).get('command', '')",
        "isinstance(tool_input, dict)",
        "isinstance(tool_input, dict)",
        "json.dumps(tool_input)[:300]",
        "memory_curation_verdict(low, tool_input)",
        "payload.get('tool_input') or {}",
        "payload.get('tool_name') or ''",
        "record_child_curation(tool, tool_input)",
        "tool_input.get('confirm')",
        "tool_input.get('confirm')",
        "tool_input.get('memory_ids')",
        "tool_input.get('memory_ids')",
        "tool_input.get('mode') or ''",
        "tool_input.get('mode') or ''",
        "tool_input.get('query')",
        "tool_input.get('query')",
    ),
    "install_gate_guard.py": (
        "isinstance(payload, dict)",
        "isinstance(tool_input, dict)",
        "payload.get('cwd') or ''",
        "payload.get('session_id') or ''",
        "payload.get('tool_input')",
        "payload.get('tool_name')",
        "tool_input.get('command')",
    ),
    "secret_output_guard.py": (
        "payload.get('tool_input') or {}",
        "payload.get('tool_name')",
        "tool_input.get('command', '')",
        "{**tool_input, 'command': wrapped}",
    ),
}
# How a guard's code names governance's bundled core or its loader.
CORE_NAMES = ("bulletproof_core", "plugin_guard", "_vendor", "load_core")
MAX_JSON_BYTES = 1024 * 1024
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class UsageError(Exception):
    """Exit 2."""


class GuardError(Exception):
    """Exit 1."""


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def at(root: Path, image_path: str) -> Path:
    return root / image_path.lstrip("/")


def load_plan(path: Path) -> str:
    """PLAN's governance commit."""
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise UsageError(f"cannot read the plan {path}: {exc}") from None
    rows = [p for p in plan.get("plugins", []) if isinstance(p, dict)
            and p.get("component") == COMPONENT] if isinstance(plan, dict) else []
    if len(rows) != 1 or not COMMIT_RE.match(str(rows[0].get("commit", ""))):
        raise UsageError(f"the plan {path} has no single {COMPONENT} entry with a commit")
    return rows[0]["commit"]


def check_staged(staged: Path, commit: str) -> None:
    try:
        got = (staged / "COMMIT").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise GuardError(f"{staged} is not a staged component: {exc.strerror}") from None
    if got != commit:
        raise GuardError(f"the staged {COMPONENT} is at commit {got[:12]}, the lock's is "
                         f"{commit[:12]}")
    for name in FILES:
        p = staged / "guards" / name
        try:
            st = os.lstat(p)
        except OSError:
            raise GuardError(f"the staged {COMPONENT} has no guards/{name}") from None
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise GuardError(f"the staged guards/{name} is not a regular file with one link")


def install(staged: Path, root: Path, plan: Path) -> None:
    check_staged(staged, load_plan(plan))
    dest = at(root, GUARD_DIR)
    if os.path.lexists(dest):
        raise GuardError(f"{dest} exists already")
    dest.mkdir(mode=DIR_MODE)
    os.chmod(dest, DIR_MODE)
    for name in FILES:
        shutil.copyfile(staged / "guards" / name, dest / name, follow_symlinks=False)
        os.chmod(dest / name, FILE_MODE)


def check_node(path: Path, owner: int, kind: str, mode: int, bad: list) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        bad.append(f"{path} is missing")
        return False
    if stat.S_ISLNK(st.st_mode):
        bad.append(f"{path} is a symbolic link")
        return False
    is_kind = stat.S_ISDIR(st.st_mode) if kind == "dir" else stat.S_ISREG(st.st_mode)
    if not is_kind:
        bad.append(f"{path} is not a {'directory' if kind == 'dir' else 'regular file'}")
        return False
    if st.st_uid != owner:
        bad.append(f"{path} is owned by uid {st.st_uid}, not {owner}")
    if stat.S_IMODE(st.st_mode) != mode:
        bad.append(f"{path} has mode {stat.S_IMODE(st.st_mode):04o}, not {mode:04o}")
    if kind == "file" and st.st_nlink != 1:
        bad.append(f"{path} has {st.st_nlink} hard links")
    return True


def check_chain(root: Path, image_dir: str, owner: int, bad: list) -> None:
    """ROOT and every directory below it down to image_dir."""
    node = root
    check_node(node, owner, "dir", DIR_MODE, bad)
    for part in Path(image_dir.lstrip("/")).parts:
        node = node / part
        if not check_node(node, owner, "dir", DIR_MODE, bad):
            return


def launcher_constants(path: Path) -> dict:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        raise GuardError(f"cannot read the launcher {path}: {exc}") from None
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                continue
    return out


_CELL_SPLIT = re.compile(r"(?<!\\)\|")


def documented_matchers(readme: Path) -> dict:
    """guards/README.md's table: guard file -> (event, matcher), for the rows whose second
    cell is one `Event` / `matcher` pair, with or without one note "(the plugin adds ...)"
    after it (governance 0.6.1: what the plugin's own hook adds to the matcher)."""
    try:
        text = readme.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GuardError(f"cannot read {readme}: {exc}") from None
    out = {}
    for line in text.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [c.strip() for c in _CELL_SPLIT.split(line)[1:-1]]
        if len(cells) < 2:
            continue
        first = re.match(r"`([^`]+)`", cells[0])
        pair = re.fullmatch(r"`(\w+)` / `([^`]*)`(?: \(the plugin adds [^()]*\))?", cells[1])
        if first and pair:
            matcher = pair.group(2).replace("\\|", "|")
            out[first.group(1)] = (pair.group(1), "" if matcher == '""' else matcher)
    return out


def documented_libraries(readme: Path) -> set:
    """guards/README.md's table: the files whose row's second cell says they are a library."""
    try:
        text = readme.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GuardError(f"cannot read {readme}: {exc}") from None
    out = set()
    for line in text.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [c.strip() for c in _CELL_SPLIT.split(line)[1:-1]]
        if len(cells) < 2:
            continue
        first = re.fullmatch(r"`([^`]+)`", cells[0])
        if first and re.fullmatch(r"\(library(?: \+ [^)]+)?\)", cells[1]):
            out.add(first.group(1))
    return out


def read_managed(path: Path) -> dict:
    def pairs(items):
        keys = [k for k, _ in items]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate keys")
        return dict(items)

    try:
        raw = path.read_bytes()
        if len(raw) > MAX_JSON_BYTES:
            raise ValueError("too large")
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise GuardError(f"cannot read the managed settings {path}: {exc}") from None
    if not isinstance(doc, dict):
        raise GuardError(f"the managed settings {path} are not one JSON object")
    return doc


def check_env(managed: dict) -> list:
    env = managed.get("env")
    if not isinstance(env, dict):
        return ["the managed env is not one object, so nothing pins the hooks' shell"]
    return [f"the managed env does not pin {name} to {value!r} (it has {env.get(name)!r})"
            for name, value in HOOK_ENV.items() if env.get(name) != value]


def check_registration(managed: dict, guards: dict, launcher_limit: float,
                       documented: dict) -> list:
    bad = []
    hooks = managed.get("hooks")
    if not isinstance(hooks, dict) or set(hooks) != {EVENT}:
        # A dict's keys are JSON strings, so they sort; anything else is shown, cut short.
        shown = sorted(hooks) if isinstance(hooks, dict) else repr(hooks)[:200]
        return [f"the managed hooks are not exactly one {EVENT} list: {shown}"]
    entries = hooks[EVENT]
    if not isinstance(entries, list):
        return [f"the managed {EVENT} hooks are not a list"]
    seen = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict) or set(entry) != {"matcher", "hooks"} \
                or not isinstance(entry["hooks"], list) or len(entry["hooks"]) != 1:
            bad.append(f"{EVENT}[{i}] is not one matcher with one hook")
            continue
        hook = entry["hooks"][0]
        if not isinstance(hook, dict) or set(hook) != HOOK_KEYS:
            bad.append(f"{EVENT}[{i}] does not have exactly the keys {sorted(HOOK_KEYS)}")
            continue
        name = next((n for n in guards if hook["command"] == COMMAND.format(name=n)), None)
        if name is None:
            bad.append(f"{EVENT}[{i}] does not run the launcher on a shipped guard: "
                       f"{hook['command']!r}")
            continue
        seen.append(name)
        if hook["type"] != "command":
            bad.append(f"{name}: type is {hook['type']!r}, not 'command'")
        if hook["onFailure"] != "block":
            bad.append(f"{name}: onFailure is {hook['onFailure']!r}, not 'block'")
        if not isinstance(hook["timeout"], int) or isinstance(hook["timeout"], bool) \
                or hook["timeout"] <= launcher_limit:
            bad.append(f"{name}: timeout {hook['timeout']!r} is not a whole number of seconds "
                       f"above the launcher's own limit ({launcher_limit:g})")
        doc = documented.get(guards[name])
        if doc is None:
            bad.append(f"{name}: guards/README.md documents no event and matcher for "
                       f"{guards[name]}")
        elif doc != (EVENT, entry["matcher"]):
            bad.append(f"{name}: registered as {EVENT} / {entry['matcher']!r}, documented as "
                       f"{doc[0]} / {doc[1]!r}")
    if sorted(seen) != sorted(guards):
        bad.append(f"the managed file registers {sorted(seen)}, the launcher ships "
                   f"{sorted(guards)} (each exactly once)")
    return bad


def check_recheck(root: Path, managed: dict, launcher_limit: float, owner: int) -> list:
    """The recheck mod is in place, nobody but OWNER can change it, it runs the same guards as
    the managed hooks and the managed settings load it as the organisation's."""
    bad: list = []
    policy = at(root, POLICY_DIR)
    dirs = {str(d) for f in POLICY_FILES for d in Path(f).parents}
    for name in sorted(dirs):
        check_chain(root, os.path.join(POLICY_DIR, name), owner, bad)
    for name in POLICY_FILES:
        check_node(policy / name, owner, "file", FILE_MODE, bad)
    held = {str(p.relative_to(policy)) for p in policy.rglob("*")}
    extra = sorted(held - set(POLICY_FILES) - dirs)
    if extra:
        bad.append(f"{policy} also holds {extra}")
    check_node(at(root, HOOK_LIST), owner, "file", LAUNCHER_MODE, bad)
    if bad:
        return bad
    text = (policy / RECHECK_JS).read_text(encoding="utf-8")
    listed = re.search(r"^const GUARDS = (\[$.*?^\])$", text, re.M | re.S)
    limit = re.search(r"^const TIMEOUT_MS = (\d+)$", text, re.M)
    try:
        guards = json.loads(listed.group(1)) if listed else None
    except ValueError:
        guards = None
    armed = [[e["hooks"][0]["command"].rsplit(" ", 1)[-1], e["matcher"]]
             for e in managed["hooks"][EVENT]]
    if guards != armed:
        bad.append(f"the recheck mod runs {guards}, the managed hooks {armed}")
    if not limit or int(limit.group(1)) <= launcher_limit * 1000:
        bad.append("the recheck mod's TIMEOUT_MS is not above the launcher's own limit")
    source = {"source": "directory", "path": POLICY_DIR}
    if source not in managed.get("strictKnownMarketplaces", []):
        bad.append(f"the managed file does not allow the marketplace {POLICY_DIR}")
    if managed.get("extraKnownMarketplaces") != {POLICY_MARKET: {"source": source}}:
        bad.append(f"the managed file does not add exactly the marketplace {POLICY_MARKET}")
    if managed.get("enabledPlugins") != {RECHECK: True}:
        bad.append(f"the managed file does not enable exactly {RECHECK}")
    if managed.get("prependPlugins") != PREPENDED:
        bad.append(f"the managed file does not prepend exactly {PREPENDED}")
    return bad


def input_uses(source: str) -> list:
    """Every use of the names `payload` and `tool_input`, with the reads chained to it."""
    tree = ast.parse(source)
    parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) \
                and node.id in ("payload", "tool_input"):
            use = parent[node]
            while isinstance(use, ast.Attribute) or isinstance(
                    parent[use], (ast.Attribute, ast.BoolOp, ast.Subscript)):
                use = parent[use]
            out.append(ast.unparse(use))
    return sorted(out)


def check_reads(guard_dir: Path, managed: dict, guards: dict) -> list:
    """The managed registrations are already checked."""
    judging = {guards[entry["hooks"][0]["command"].split()[-1]] for entry in managed["hooks"][EVENT]
               if entry["matcher"] == "" or "Bash" in entry["matcher"].split("|")}
    if judging != set(BASH_READS):
        return [f"the guards that judge Bash calls are {sorted(judging)}, not those of BASH_READS"]
    bad = []
    for name in sorted(judging):
        try:
            uses = input_uses((guard_dir / name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            bad.append(f"cannot read guards/{name}: {exc}")
            continue
        if uses != sorted(BASH_READS[name]):
            changed = sorted(set(uses) ^ set(BASH_READS[name])) or "the same uses, in other numbers"
            bad.append(f"guards/{name} uses its input in another way than BASH_READS: {changed}")
    return bad


def as_imported(node: ast.stmt) -> list:
    """What runs of a top-level statement when the launcher imports the file: of exactly
    `if __name__ == "__main__":` only the else branch, of any other statement all of it."""
    if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'":
        return node.orelse
    return [node]


def core_uses(source: str) -> list:
    """Where the code that runs when the launcher calls main() names the bundled core: the file's
    top level (without the body of its `if __name__ == "__main__":`), main() and every function of the
    file that these name. Docstrings and comments do not count."""
    tree = ast.parse(source)
    functions = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    top = [part for n in tree.body if n not in functions.values() for part in as_imported(n)]
    todo, seen, out = [("the top level", top)], set(), set()
    if "main" in functions:
        seen.add("main")
        todo.append(("main", [functions["main"]]))
    while todo:
        where, nodes = todo.pop()
        for node in (n for root in nodes for n in ast.walk(root)):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                node.value.value = None  # a docstring; ast.walk meets it after this node
            text = [node.value] if isinstance(node, ast.Constant) else \
                [node.id] if isinstance(node, ast.Name) else \
                [node.attr] if isinstance(node, ast.Attribute) else \
                [node.module, *(a.name for a in node.names)] if isinstance(node, ast.ImportFrom) else \
                [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if any(isinstance(t, str) and name in t for t in text for name in CORE_NAMES):
                out.add(where)
            if isinstance(node, ast.Name) and node.id in functions and node.id not in seen:
                seen.add(node.id)
                todo.append((node.id, [functions[node.id]]))
    return sorted(out)


def check_core(guard_dir: Path, guards: dict) -> list:
    """FILES has no bulletproof-core, so no launched guard's decision may need it."""
    bad = []
    for name in sorted(guards.values()):
        try:
            uses = core_uses((guard_dir / name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            bad.append(f"cannot read guards/{name}: {exc}")
            continue
        if uses:
            bad.append(f"guards/{name} needs governance's bundled core, which is not shipped here: "
                       f"{', '.join(uses)}")
    return bad


def positive(value: object) -> bool:
    """A finite int or float above 0 (not a bool, not a string)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value) and value > 0


def verify(staged: Path, root: Path, plan: Path, owner: int = 0) -> list:
    commit = load_plan(plan)
    check_staged(staged, commit)
    bad: list = []
    check_chain(root, GUARD_DIR, owner, bad)
    check_chain(root, os.path.dirname(LAUNCHER), owner, bad)
    guard_dir = at(root, GUARD_DIR)
    if guard_dir.is_dir() and not guard_dir.is_symlink():
        held = sorted(os.listdir(guard_dir))
        if held != sorted(FILES):
            bad.append(f"{guard_dir} holds {held}, not exactly {sorted(FILES)}")
    for name in FILES:
        copy = guard_dir / name
        if not check_node(copy, owner, "file", FILE_MODE, bad):
            continue
        want = sha256(staged / "guards" / name)
        if sha256(copy) != want:
            bad.append(f"{copy} differs from the staged guards/{name} (sha256 {want[:16]})")
        seed = at(root, SEED_GUARDS) / name
        if not seed.is_file() or seed.is_symlink() or sha256(seed) != want:
            bad.append(f"the plugin seed's guards/{name} is not the staged file")
    launcher = at(root, LAUNCHER)
    if check_node(launcher, owner, "file", LAUNCHER_MODE, bad):
        consts = launcher_constants(launcher)
        guards = consts.get("GUARDS")
        if consts.get("PYTHON") != PYTHON:
            bad.append(f"the launcher's interpreter is {consts.get('PYTHON')!r}, not {PYTHON}")
        if consts.get("GUARD_DIR") != GUARD_DIR:
            bad.append(f"the launcher's guard directory is {consts.get('GUARD_DIR')!r}")
        if consts.get("OWNER_UID") != 0:
            bad.append("the launcher does not require root-owned guards")
        if not isinstance(guards, dict) or not guards \
                or not set(guards.values()) <= set(FILES):
            bad.append(f"the launcher's guards {guards!r} are not among {list(FILES)}")
        else:
            managed = read_managed(at(root, MANAGED))
            bad += check_env(managed)
            limits = [consts.get(n) for n in LIMITS]
            for n, value in zip(LIMITS, limits):
                if not positive(value):
                    bad.append(f"the launcher's {n} ({value!r}) is not a number greater than 0")
            if all(positive(v) for v in limits):
                timeout_s, reap_s = limits
                limit = timeout_s + 2 * reap_s
                wrong = check_registration(managed, guards, limit,
                                           documented_matchers(staged / "guards" / "README.md"))
                bad += wrong
                if not wrong:  # it reads the registrations just checked
                    bad += check_recheck(root, managed, limit, owner)
                    bad += check_reads(guard_dir, managed, guards)
                    bad += check_core(guard_dir, guards)
    libraries = documented_libraries(staged / "guards" / "README.md")
    for name in LIBRARIES:
        if name not in libraries:
            bad.append(f"guards/README.md documents no library row for {name}")
    return bad


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for cmd in ("install", "verify"):
        p = sub.add_parser(cmd, allow_abbrev=False)
        p.add_argument("staged", type=Path)
        p.add_argument("root", type=Path)
        p.add_argument("plan", type=Path)
        if cmd == "verify":
            p.add_argument("--owner", type=int, default=0)
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    try:
        if args.cmd == "install":
            install(args.staged, args.root, args.plan)
            print(f"managed_guards: {len(FILES)} files from {args.staged} into "
                  f"{at(args.root, GUARD_DIR)}")
            return 0
        bad = verify(args.staged, args.root, args.plan, args.owner)
    except UsageError as exc:
        print(f"managed_guards: error: {exc}", file=sys.stderr)
        return 2
    except GuardError as exc:
        print(f"managed_guards: refused: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"managed_guards: error: {exc}", file=sys.stderr)
        return 2
    if bad:
        print("managed_guards: refused: " + "; ".join(bad[:20])
              + (f"; and {len(bad) - 20} more" if len(bad) > 20 else ""), file=sys.stderr)
        return 1
    print(f"managed_guards: {at(args.root, GUARD_DIR)} holds {', '.join(FILES)}, each the "
          f"staged {COMPONENT} file, owned by uid {args.owner}, read-only; the launcher and the "
          "managed hooks agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
