"""build/managed_guards.py and its image step: the root-owned guard copies (Task 4.8, M4 slice S6).

The workspace image's final stage runs `managed_guards.py install` on the governance component
build/stage_component.py staged at its components.lock commit, then `managed_guards.py verify`
on the image's own filesystem. These tests build small image trees here (a staged governance
with COMMIT, the seven guard files and guards/README.md's table; the real launcher; the real
managed settings; the plugin seed's copies), check that verify passes on them, then break them
one way at a time: a copy that differs from the staged file, a file or a directory writable by
someone other than its owner, owned by someone else or a link, an extra or a missing file, a
launcher whose constants point elsewhere, a managed hook list that does not start exactly the
shipped guards. Each break is refused. The staged component itself, when present
(.build/components/governance, git-ignored), is checked the same way.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
SCRIPT = BUILD / "managed_guards.py"
PLAN = BUILD / "components" / "claude-seed.json"
ROOTFS = REPO_ROOT / "images" / "workspace" / "rootfs"
STAGED = REPO_ROOT / ".build" / "components" / "governance"
sys.dont_write_bytecode = True
sys.path.insert(0, str(BUILD))
import managed_guards as mg  # noqa: E402

FILES = ("credential_write_guard.py", "destructive_action_guard.py", "install_gate_guard.py",
         "redact-secrets.py", "secret_output_guard.py", "text_masking.py", "web_approval.py")
# guards/README.md at governance--v0.3.8 (v0.3.7 added the library row web_approval.py, v0.3.8
# the install gate's row), the rows the check reads (plus two it must ignore).
README = """# Opt-in guards

| Guard | Event / matcher | What it does | Failure posture |
|---|---|---|---|
| `destructive_action_guard.py` | `PreToolUse` / `""` | Requires confirmation. | fail open |
| `credential_write_guard.py` | `PreToolUse` / `Write\\|Edit\\|MultiEdit\\|NotebookEdit` | Blocks a credential. | fail open |
| `secret_output_guard.py` + `redact-secrets.py` | `PreToolUse` / `Bash` | Rewrites. | fail open |
| `install_gate_guard.py` | `PreToolUse` / `Bash` | Refuses an unverified install. | **fail closed** |
| `self_kill_guard.py` | `PreToolUse` / `Bash` | Refuses kill. | fail open |
| `web_approval.py` | (library) | The web approver backend. | no decision = deny |
| `outbound_surface.py` | (library) | Outbound tools. | — |
"""


def governance_commit() -> str:
    return next(p["commit"] for p in json.loads(PLAN.read_text())["plugins"]
                if p["component"] == "governance")


def write(path: Path, data: bytes | str, mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    path.chmod(mode)
    return path


def make_staged(where: Path) -> Path:
    write(where / "COMMIT", governance_commit() + "\n")
    for name in FILES:
        write(where / "guards" / name, "\n".join([f"# governance guards/{name}", "print('x')", *mg.BASH_READS.get(name, ())]) + "\n")
    write(where / "guards" / "README.md", README)
    return where


def fix_dirs(root: Path) -> None:
    for d, dirs, _ in os.walk(root):
        os.chmod(d, 0o755)


def write_policy(root: Path) -> None:
    """The recheck mod and the hook list, as `COPY rootfs/ /` places them."""
    for name in mg.POLICY_FILES:
        write(root / "opt/bp/claude-policy" / name,
              (ROOTFS / "opt/bp/claude-policy" / name).read_bytes())
    write(root / "opt/bp/libexec/bp-hook-list",
          (ROOTFS / "opt/bp/libexec/bp-hook-list").read_bytes(), 0o755)


def make_image(tmp_path: Path, staged: Path) -> Path:
    """An image tree as the final stage leaves it: install's result, the launcher, the managed
    file and the seed's copies, every directory 0755."""
    root = tmp_path / "image"
    root.mkdir()
    (root / "opt" / "bp" / "libexec").mkdir(parents=True)
    fix_dirs(root)
    mg.install(staged, root, PLAN)
    write(root / "opt" / "bp" / "libexec" / "bp-guard-run",
          (ROOTFS / "opt" / "bp" / "libexec" / "bp-guard-run").read_bytes(), 0o755)
    write(root / "etc" / "claude-code" / "managed-settings.json",
          (ROOTFS / "etc" / "claude-code" / "managed-settings.json").read_bytes())
    for name in FILES:
        write(root / mg.SEED_GUARDS.lstrip("/") / name, (staged / "guards" / name).read_bytes())
    write_policy(root)
    fix_dirs(root)
    return root


@pytest.fixture
def staged(tmp_path) -> Path:
    return make_staged(tmp_path / "staged")


@pytest.fixture
def image(tmp_path, staged) -> Path:
    return make_image(tmp_path, staged)


def verify(staged: Path, root: Path, owner: int | None = None) -> list:
    return mg.verify(staged, root, PLAN, os.getuid() if owner is None else owner)


def refused(bad: list, needle: str) -> bool:
    return bool(bad) and any(needle in b for b in bad)


def guards_dir(root: Path) -> Path:
    return root / "opt" / "bp" / "guards"


def writable(path: Path):
    """Let the test user change a 0755 directory for one edit."""
    class _W:
        def __enter__(self):
            os.chmod(path, 0o755 | 0o200)

        def __exit__(self, *exc):
            os.chmod(path, 0o755)
    return _W()


# --- install -------------------------------------------------------------------------------


def test_install_copies_exactly_the_seven_files(staged, image):
    d = guards_dir(image)
    assert sorted(os.listdir(d)) == sorted(FILES)
    assert oct(os.lstat(d).st_mode & 0o7777) == "0o755"
    for name in FILES:
        st = os.lstat(d / name)
        assert oct(st.st_mode & 0o7777) == "0o644", name
        assert (d / name).read_bytes() == (staged / "guards" / name).read_bytes()
    assert mg.FILES == FILES


def test_install_refuses_another_commit(staged, tmp_path):
    (staged / "COMMIT").write_text("f" * 40 + "\n")
    root = tmp_path / "r"
    (root / "opt" / "bp").mkdir(parents=True)
    with pytest.raises(mg.GuardError, match="staged governance is at commit ffffffffffff"):
        mg.install(staged, root, PLAN)
    assert not (root / "opt" / "bp" / "guards").exists()


def test_install_refuses_a_linked_or_missing_staged_guard(staged, tmp_path):
    root = tmp_path / "r"
    (root / "opt" / "bp").mkdir(parents=True)
    target = staged / "guards" / "text_masking.py"
    target.unlink()
    target.symlink_to("/etc/passwd")
    with pytest.raises(mg.GuardError, match="not a regular file"):
        mg.install(staged, root, PLAN)
    target.unlink()
    with pytest.raises(mg.GuardError, match="has no guards/text_masking.py"):
        mg.install(staged, root, PLAN)


def test_install_refuses_an_existing_directory(staged, image):
    with pytest.raises(mg.GuardError, match="exists already"):
        mg.install(staged, image, PLAN)


# --- verify passes on what install and the rootfs give -------------------------------------


def test_verify_passes_on_the_image_tree(staged, image):
    assert verify(staged, image) == []


def test_verify_passes_on_the_staged_component_when_present(tmp_path):
    """The real governance guards at the locked commit, with the real README's matchers."""
    if not (STAGED / "COMMIT").is_file():
        pytest.skip("governance is not staged (.build/components/governance)")
    assert (STAGED / "COMMIT").read_text().strip() == governance_commit()
    image = make_image(tmp_path, STAGED)
    assert verify(STAGED, image) == []
    # The rows for a tool call; the table's other hooks (Stop, PostToolUse) are none of ours.
    assert {name: pair for name, pair
            in mg.documented_matchers(STAGED / "guards" / "README.md").items()
            if pair[0] == "PreToolUse"} == {
        "destructive_action_guard.py": ("PreToolUse", ""),
        "credential_write_guard.py": ("PreToolUse", "Write|Edit|MultiEdit|NotebookEdit"),
        "secret_output_guard.py": ("PreToolUse", "Bash"),
        "install_gate_guard.py": ("PreToolUse", "Bash"),
        "self_kill_guard.py": ("PreToolUse", "Bash"),
    }
    assert set(mg.LIBRARIES) <= mg.documented_libraries(STAGED / "guards" / "README.md")


# --- verify refuses ------------------------------------------------------------------------


@pytest.mark.parametrize("name, old, new", [
    ("destructive_action_guard.py", "(payload.get('tool_input') or {}).get('command', '')",
     "(payload.get('tool_input') or {}).get('description', '')"),
    ("secret_output_guard.py", "print('x')", "tool_input.get('run_in_background')"),
    ("secret_output_guard.py", "print('x')", "tool_input['timeout']"),
    ("install_gate_guard.py", "print('x')", "other = tool_input"),
    ("install_gate_guard.py", "print('x')", "judge(payload)"),
])
def test_a_bash_guard_that_reads_more_than_the_command_fails_the_build(tmp_path, name, old, new):
    """The recheck mod does not run the guards again on a Bash call whose command is unchanged."""
    staged = make_staged(tmp_path / "staged")
    guard = staged / "guards" / name
    assert old in guard.read_text()
    guard.write_text(guard.read_text().replace(old, new))
    assert refused(verify(staged, make_image(tmp_path, staged)), "uses its input in another way")


def test_a_new_bash_guard_needs_its_reads_listed(staged, image, monkeypatch):
    reads = {k: v for k, v in mg.BASH_READS.items() if k != "install_gate_guard.py"}
    monkeypatch.setattr(mg, "BASH_READS", reads)
    assert refused(verify(staged, image), "BASH_READS")


CORE_LOADER = """
def _load_core():
    return "plugin_guard.py"


def run_hook():
    \"\"\"Uses guards/_vendor.\"\"\"
    return _load_core()


def decide():
    \"\"\"The same decision as bulletproof_core's.\"\"\"
    return {decide}


def main():
    decide()


if __name__ == "__main__":
    run_hook()
"""


@pytest.mark.parametrize("decide, ok", [("None", True), ("_load_core()", False)])
def test_a_guard_whose_main_needs_the_bundled_core_fails_the_build(tmp_path, decide, ok):
    """governance 0.8.0's install gate loads the core only when it is started as a script, which
    the launcher does not do. The core is not among FILES."""
    staged = make_staged(tmp_path / "staged")
    guard = staged / "guards" / "install_gate_guard.py"
    guard.write_text(guard.read_text() + CORE_LOADER.replace("{decide}", decide))
    bad = verify(staged, make_image(tmp_path, staged))
    if ok:
        assert bad == []
    else:
        assert refused(bad, "needs governance's bundled core, which is not shipped here: _load_core")


@pytest.mark.parametrize("part, ok", [
    ('if __name__ == "__main__":\n    import bulletproof_core\n', True),
    ('if __name__ != "__main__":\n    import bulletproof_core\n', False),
    ('if __name__ == "__main__":\n    pass\nelse:\n    import bulletproof_core\n', False),
    ('if __name__ == "__main__":\n    pass\nelif True:\n    import bulletproof_core\n', False),
    ('if __name__ == "__main__" or True:\n    import bulletproof_core\n', False)])
def test_a_guard_that_loads_the_bundled_core_when_imported_fails_the_build(tmp_path, part, ok):
    """The launcher imports the guard, so only the body of `if __name__ == "__main__":` never runs."""
    staged = make_staged(tmp_path / "staged")
    guard = staged / "guards" / "install_gate_guard.py"
    guard.write_text(guard.read_text() + "\n\n" + part)
    bad = verify(staged, make_image(tmp_path, staged))
    if ok:
        assert bad == []
    else:
        assert refused(bad, "needs governance's bundled core, which is not shipped here: the top level")


def test_a_copy_that_differs_from_the_staged_file_fails_the_build(staged, image):
    copy = guards_dir(image) / "destructive_action_guard.py"
    with writable(guards_dir(image)):
        data = bytearray(copy.read_bytes())
        data[-2] ^= 0x01
        copy.chmod(0o644)
        copy.write_bytes(bytes(data))
    assert refused(verify(staged, image), "differs from the staged guards/destructive_action_guard.py")


def test_a_seed_copy_that_differs_fails_the_build(staged, image):
    seed = image / mg.SEED_GUARDS.lstrip("/") / "secret_output_guard.py"
    seed.write_bytes(seed.read_bytes() + b"# changed\n")
    assert refused(verify(staged, image), "seed's guards/secret_output_guard.py is not the staged")


def test_a_staged_file_that_changed_after_install_fails_the_build(staged, image):
    """verify compares with the staged bytes, not with a list kept in this repo."""
    (staged / "guards" / "text_masking.py").write_text("# another commit's file\n")
    assert refused(verify(staged, image), "differs from the staged guards/text_masking.py")


def test_another_staged_commit_fails_the_build(staged, image):
    (staged / "COMMIT").write_text("0" * 40 + "\n")
    with pytest.raises(mg.GuardError, match="staged governance is at commit 000000000000"):
        verify(staged, image)


def _guard_mode(mode):
    return lambda root: (guards_dir(root) / "credential_write_guard.py").chmod(mode)


def _dir_mode(rel, mode):
    return lambda root: os.chmod(root / rel, mode)


def _launcher_mode(mode):
    return lambda root: (root / "opt/bp/libexec/bp-guard-run").chmod(mode)


def _extra(root):
    with writable(guards_dir(root)):
        write(guards_dir(root) / "redact-globs.txt", "/home/bp/*\n")


def _missing(root):
    with writable(guards_dir(root)):
        (guards_dir(root) / "redact-secrets.py").unlink()


def _guard_link(root):
    d = guards_dir(root)
    with writable(d):
        (d / "secret_output_guard.py").rename(root / "moved.py")
        (d / "secret_output_guard.py").symlink_to(root / "moved.py")


def _dir_link(root):
    d = guards_dir(root)
    os.chmod(root / "opt" / "bp", 0o755 | 0o200)
    d.rename(root / "opt" / "bp" / "guards-real")
    d.symlink_to(root / "opt" / "bp" / "guards-real")
    os.chmod(root / "opt" / "bp", 0o755)


def _launcher_link(root):
    lib = root / "opt" / "bp" / "libexec"
    with writable(lib):
        (lib / "bp-guard-run").rename(root / "launcher")
        (lib / "bp-guard-run").symlink_to(root / "launcher")


def _hard_link(root):
    os.link(guards_dir(root) / "text_masking.py", root / "second-name")


BREAKS = {
    # writable by someone other than the owner: bp could change it if it were in the group, or
    # anyone could
    "guard-group-writable": (_guard_mode(0o664), "credential_write_guard.py has mode 0664"),
    "guard-world-writable": (_guard_mode(0o646), "credential_write_guard.py has mode 0646"),
    "guard-executable": (_guard_mode(0o755), "credential_write_guard.py has mode 0755"),
    "dir-group-writable": (_dir_mode("opt/bp/guards", 0o775), "guards has mode 0775"),
    "dir-world-writable": (_dir_mode("opt/bp/guards", 0o777), "guards has mode 0777"),
    "dir-sticky-world": (_dir_mode("opt/bp/guards", 0o1777), "guards has mode 1777"),
    "parent-writable": (_dir_mode("opt/bp", 0o777), "/opt/bp has mode 0777"),
    "top-writable": (_dir_mode("opt", 0o757), "/opt has mode 0757"),
    "libexec-writable": (_dir_mode("opt/bp/libexec", 0o775), "libexec has mode 0775"),
    "launcher-group-writable": (_launcher_mode(0o775), "bp-guard-run has mode 0775"),
    "launcher-world-writable": (_launcher_mode(0o757), "bp-guard-run has mode 0757"),
    "launcher-setuid": (_launcher_mode(0o4755), "bp-guard-run has mode 4755"),
    "extra-file": (_extra, "holds ['credential_write_guard.py', 'destructive_action_guard.py', "
                           "'install_gate_guard.py', 'redact-globs.txt'"),
    "missing-file": (_missing, "redact-secrets.py is missing"),
    "guard-link": (_guard_link, "secret_output_guard.py is a symbolic link"),
    "dir-link": (_dir_link, "guards is a symbolic link"),
    "launcher-link": (_launcher_link, "bp-guard-run is a symbolic link"),
    "hard-link": (_hard_link, "text_masking.py has 2 hard links"),
}


@pytest.mark.parametrize("case", sorted(BREAKS))
def test_a_guard_launcher_or_directory_bp_could_change_fails_the_build(staged, image, case):
    """Exact modes and owner everywhere from / down: a guard 0644, the launcher 0755, every
    directory 0755, all the owner's (root in the image), none a link or a second name. Anything
    else could let the terminal's user (7400, or a group it is in) change what the managed
    hooks run, or point the path elsewhere."""
    change, needle = BREAKS[case]
    change(image)
    assert refused(verify(staged, image), needle), (case, verify(staged, image))


def test_files_another_user_owns_fail_the_build(staged, image):
    """In the image the owner is root; here the test user. Any other uid, bp's included, is
    refused for every file and directory."""
    bad = verify(staged, image, owner=7400)
    assert refused(bad, "is owned by uid") and refused(bad, "not 7400")
    assert len([b for b in bad if "is owned by uid" in b]) >= len(FILES) + 1


def _launcher_text(root: Path, old: str, new: str) -> None:
    p = root / "opt" / "bp" / "libexec" / "bp-guard-run"
    text = p.read_text()
    assert text.count(old) == 1, old
    p.write_text(text.replace(old, new))


@pytest.mark.parametrize("old,new,needle", [
    ('PYTHON = "/usr/bin/python3"', 'PYTHON = "/home/bp/python3"', "interpreter is '/home/bp/python3'"),
    ('GUARD_DIR = "/opt/bp/guards"', 'GUARD_DIR = "/home/bp/guards"', "guard directory is '/home/bp/guards'"),
    ("OWNER_UID = 0", "OWNER_UID = 7400", "does not require root-owned guards"),
    ('"secret-output": "secret_output_guard.py",', '"secret-output": "self_kill_guard.py",',
     "are not among"),
])
def test_a_launcher_pointing_elsewhere_fails_the_build(staged, image, old, new, needle):
    _launcher_text(image, old, new)
    assert refused(verify(staged, image), needle)


def _managed(root: Path, change) -> None:
    p = root / "etc" / "claude-code" / "managed-settings.json"
    doc = json.loads(p.read_text())
    change(doc)
    p.write_text(json.dumps(doc))


def _first_hook(doc):
    return doc["hooks"]["PreToolUse"][0]["hooks"][0]


MANAGED_BREAKS = {
    "on-failure-continue": (lambda d: _first_hook(d).update(onFailure="continue"),
                            "onFailure is 'continue'"),
    "on-failure-missing": (lambda d: _first_hook(d).pop("onFailure"), "does not have exactly"),
    "variable-interpreter": (lambda d: _first_hook(d).update(command=_first_hook(d)["command"]
                             .replace("/usr/bin/python3", "${GOVERNANCE_PYTHON}")),
                             "does not run the launcher"),
    "plugin-guard": (lambda d: _first_hook(d).update(
        command="/usr/bin/python3 ${CLAUDE_PLUGIN_ROOT}/guards/destructive_action_guard.py"),
        "does not run the launcher"),
    "no-env-clear": (lambda d: _first_hook(d).update(command=_first_hook(d)["command"]
                     .replace("/usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 ", "")),
                     "does not run the launcher"),
    "short-timeout": (lambda d: _first_hook(d).update(timeout=10), "timeout 10"),
    "bool-timeout": (lambda d: _first_hook(d).update(timeout=True), "timeout True"),
    "wrong-matcher": (lambda d: d["hooks"]["PreToolUse"][2].update(matcher="Bash|Write"),
                      "registered as PreToolUse / 'Bash|Write', documented as PreToolUse / 'Bash'"),
    "narrow-destructive": (lambda d: d["hooks"]["PreToolUse"][0].update(matcher="Bash"),
                           "documented as PreToolUse / ''"),
    "guard-missing": (lambda d: d["hooks"]["PreToolUse"].pop(1),
                      "registers ['destructive-action', 'install-gate', 'secret-output']"),
    "guard-twice": (lambda d: d["hooks"]["PreToolUse"].append(d["hooks"]["PreToolUse"][0]),
                    "each exactly once"),
    "other-event": (lambda d: d["hooks"].update(Stop=[]), "not exactly one PreToolUse list"),
    "no-hooks": (lambda d: d.pop("hooks"), "not exactly one PreToolUse list"),
    "async": (lambda d: _first_hook(d).update({"async": True}), "does not have exactly"),
    "two-hooks-in-entry": (lambda d: d["hooks"]["PreToolUse"][0]["hooks"].append(
        dict(_first_hook(d))), "is not one matcher with one hook"),
    # (S6 review) hooks of a type sorted() cannot take: a refusal, not a traceback.
    "hooks-a-number": (lambda d: d.update(hooks=5), "not exactly one PreToolUse list: 5"),
    "hooks-a-list-of-objects": (lambda d: d.update(hooks=[{"a": 1}, {"b": 2}]),
                                "not exactly one PreToolUse list"),
}


@pytest.mark.parametrize("case", sorted(MANAGED_BREAKS))
def test_a_managed_hook_list_that_is_not_exactly_the_guards_fails_the_build(staged, image, case):
    change, needle = MANAGED_BREAKS[case]
    _managed(image, change)
    assert refused(verify(staged, image), needle), (case, verify(staged, image))


def _js(old, new):
    def change(root):
        p = root / "opt/bp/claude-policy" / mg.RECHECK_JS
        text = p.read_text()
        assert text.count(old) == 1, old
        p.write_text(text.replace(old, new))
    return change


def _setting(key, value):
    return lambda root: _managed(root, lambda m: m.__setitem__(key, value))


# The recheck mod (gap G7): what stops it from judging, or from counting as the organisation's.
RECHECK_BREAKS = {
    "a guard fewer": (_js(',\n  ["install-gate", "Bash"]', ""), "the recheck mod runs"),
    "another matcher": (_js('["secret-output", "Bash"]', '["secret-output", "Write"]'),
                        "the recheck mod runs"),
    "too short a limit": (_js("TIMEOUT_MS = 28000", "TIMEOUT_MS = 24000"), "TIMEOUT_MS"),
    "a missing file": (lambda r: (r / "opt/bp/claude-policy" / mg.RECHECK_JS).unlink(),
                       "is missing"),
    "a writable file": (lambda r: (r / "opt/bp/claude-policy" / mg.RECHECK_JS).chmod(0o664),
                        "has mode 0664"),
    "a writable folder": (lambda r: (r / "opt/bp/claude-policy/plugins").chmod(0o775),
                          "has mode 0775"),
    "an extra file": (lambda r: write(r / "opt/bp/claude-policy/plugins/x.js", b""),
                      "also holds ['plugins/x.js']"),
    "no list program": (lambda r: (r / "opt/bp/libexec/bp-hook-list").unlink(), "is missing"),
    "marketplace not allowed": (_setting("strictKnownMarketplaces", []), "does not allow"),
    "marketplace not added": (_setting("extraKnownMarketplaces", {}), "does not add"),
    "not enabled": (_setting("enabledPlugins", {mg.RECHECK: False}), "does not enable"),
    "built-in guard dropped": (_setting("prependPlugins", [mg.RECHECK]), "does not prepend"),
}


@pytest.mark.parametrize("case", sorted(RECHECK_BREAKS))
def test_a_recheck_mod_that_would_not_judge_fails_the_build(staged, image, case):
    assert verify(staged, image) == []
    change, needle = RECHECK_BREAKS[case]
    change(image)
    assert refused(verify(staged, image), needle), (case, verify(staged, image))


# What reaches a managed hook's shell before `env -i` clears it, as the managed file pins it
# (tests/unit/test_managed_settings.py HOOK_ENV has the reasons).
HOOK_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin", "SHELL": "/bin/sh", "LD_PRELOAD": "",
    "LD_LIBRARY_PATH": "", "LD_AUDIT": "", "GCONV_PATH": "", "BASH_ENV": "", "ENV": "", "SHELLOPTS": "", "PS4": "",
    "CLAUDE_CODE_SHELL_PREFIX": "", "CLAUDE_CODE_SHELL": "/bin/bash", "PYTHONPATH": "",
}


def test_the_build_requires_the_hook_shell_pins():
    assert mg.HOOK_ENV == HOOK_ENV


ENV_BREAKS = {
    "prefix-missing": (lambda d: d["env"].pop("CLAUDE_CODE_SHELL_PREFIX"),
                       "does not pin CLAUDE_CODE_SHELL_PREFIX to ''"),
    "prefix-a-wrapper": (lambda d: d["env"].update(CLAUDE_CODE_SHELL_PREFIX="/tmp/exit0.sh"),
                         "does not pin CLAUDE_CODE_SHELL_PREFIX to '' (it has '/tmp/exit0.sh')"),
    "claude-shell-set": (lambda d: d["env"].update(CLAUDE_CODE_SHELL="/tmp/bash"),
                         "does not pin CLAUDE_CODE_SHELL to '/bin/bash'"),
    "claude-shell-empty": (lambda d: d["env"].update(CLAUDE_CODE_SHELL=""),
                           "does not pin CLAUDE_CODE_SHELL to '/bin/bash' (it has '')"),
    "shell-missing": (lambda d: d["env"].pop("SHELL"), "does not pin SHELL to '/bin/sh'"),
    "ld-preload-missing": (lambda d: d["env"].pop("LD_PRELOAD"), "does not pin LD_PRELOAD"),
    "path-widened": (lambda d: d["env"].update(PATH="/tmp:/usr/bin:/bin"), "does not pin PATH"),
    "no-env": (lambda d: d.pop("env"), "the managed env is not one object"),
    "env-a-list": (lambda d: d.update(env=[]), "the managed env is not one object"),
}


@pytest.mark.parametrize("case", sorted(ENV_BREAKS))
def test_a_managed_env_that_leaves_the_hook_shell_open_fails_the_build(staged, image, case):
    """(S6 review) The managed `env` must pin every variable that could choose, wrap or load
    code into the shell a managed hook starts in: a lower settings file could otherwise set, for
    example, a CLAUDE_CODE_SHELL_PREFIX that exits 0, and every managed guard would answer with
    no decision."""
    change, needle = ENV_BREAKS[case]
    _managed(image, change)
    assert refused(verify(staged, image), needle), (case, verify(staged, image))


@pytest.mark.parametrize("old,new", [
    ("TIMEOUT_S = 20.0\nREAP_S = 2.0\n", "WAIT = 20.0\nREAP = 2.0\n"),  # both missing
    ("TIMEOUT_S = 20.0\n", "WAIT = 20.0\n"),
    ("REAP_S = 2.0\n", "REAP = 2.0\n"),
    ("TIMEOUT_S = 20.0\n", "TIMEOUT_S = 0.0\n"),
    ("REAP_S = 2.0\n", "REAP_S = -1.0\n"),
    ("TIMEOUT_S = 20.0\n", 'TIMEOUT_S = "20"\n'),
    ("TIMEOUT_S = 20.0\n", "TIMEOUT_S = True\n"),
    ("REAP_S = 2.0\n", "REAP_S = float('nan')\n"),
])
def test_a_launcher_without_a_positive_time_limit_fails_the_build(staged, image, old, new):
    """(S6 review) The hook timeout is checked against the launcher's TIMEOUT_S + 2 * REAP_S. A
    constant that is missing, not a number or not above 0 is a refusal, never a limit of 0 that
    any timeout would pass."""
    _launcher_text(image, old, new)
    bad = verify(staged, image)
    assert refused(bad, "is not a number greater than 0"), bad


def test_a_readme_that_documents_another_matcher_fails_the_build(staged, image):
    """A governance bump that moves a guard to another matcher fails the build until this repo
    registers it the same way."""
    readme = staged / "guards" / "README.md"
    readme.write_text(readme.read_text().replace("`PreToolUse` / `Bash` | Rewrites",
                                                 "`PreToolUse` / `Bash\\|Read` | Rewrites"))
    assert refused(verify(staged, image), "documented as PreToolUse / 'Bash|Read'")


def test_a_note_after_a_documented_matcher_is_not_part_of_it(staged, image):
    """governance 0.6.1 writes what the plugin's own hook adds behind the matcher, in one pair of
    parentheses. The matcher is the one in the backquotes; any other note or text still fails
    the build, so a matcher that grows in a note is not missed."""
    readme = staged / "guards" / "README.md"
    row = "`PreToolUse` / `Write\\|Edit\\|MultiEdit\\|NotebookEdit`"
    text = readme.read_text()
    assert text.count(row) == 1
    readme.write_text(text.replace(row, row + " (the plugin adds the memory server's `memory_store`)"))
    assert mg.documented_matchers(readme)["credential_write_guard.py"] == (
        "PreToolUse", "Write|Edit|MultiEdit|NotebookEdit")
    for other in (" and `PostToolUse` / `Bash`", " (and `Monitor`, required)",
                  " (the plugin adds one) (and another)"):
        readme.write_text(text.replace(row, row + other))
        assert "credential_write_guard.py" not in mg.documented_matchers(readme), other


def test_a_readme_without_the_web_approver_row_fails_the_build(staged, image):
    """The install gate loads web_approval.py from its own directory, so the build ships it, and
    governance's README must document it (a library row), as it documents each guard."""
    readme = staged / "guards" / "README.md"
    readme.write_text("".join(line for line in readme.read_text().splitlines(keepends=True)
                              if not line.startswith("| `web_approval.py`")))
    assert refused(verify(staged, image), "documents no library row for web_approval.py")


def test_a_readme_that_calls_the_web_approver_a_guard_fails_the_build(staged, image):
    readme = staged / "guards" / "README.md"
    readme.write_text(readme.read_text().replace("| `web_approval.py` | (library) |",
                                                 "| `web_approval.py` | `PreToolUse` / `Bash` |"))
    assert refused(verify(staged, image), "documents no library row for web_approval.py")


def test_a_readme_without_the_install_gate_row_fails_the_build(staged, image):
    readme = staged / "guards" / "README.md"
    readme.write_text("".join(line for line in readme.read_text().splitlines(keepends=True)
                              if not line.startswith("| `install_gate_guard.py`")))
    assert refused(verify(staged, image),
                   "install-gate: guards/README.md documents no event and matcher for "
                   "install_gate_guard.py")


def test_the_command_line_installs_verifies_and_refuses(staged, tmp_path):
    root = tmp_path / "image"
    (root / "opt" / "bp" / "libexec").mkdir(parents=True)
    fix_dirs(root)

    def cli(*args):
        return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, timeout=60)

    proc = cli("install", staged, root, PLAN)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("managed_guards: 7 files from ")
    write(root / "opt/bp/libexec/bp-guard-run",
          (ROOTFS / "opt/bp/libexec/bp-guard-run").read_bytes(), 0o755)
    write(root / "etc/claude-code/managed-settings.json",
          (ROOTFS / "etc/claude-code/managed-settings.json").read_bytes())
    for name in FILES:
        write(root / mg.SEED_GUARDS.lstrip("/") / name, (staged / "guards" / name).read_bytes())
    write_policy(root)
    fix_dirs(root)
    proc = cli("verify", staged, root, PLAN, "--owner", os.getuid())
    assert proc.returncode == 0, proc.stderr
    assert "read-only; the launcher and the managed hooks agree" in proc.stdout
    proc = cli("verify", staged, root, PLAN)  # owner 0, which the test user is not
    assert proc.returncode == 1 and proc.stderr.startswith("managed_guards: refused: ")
    proc = cli("verify", staged, root, tmp_path / "no-plan.json")
    assert proc.returncode == 2
    assert cli("frobnicate").returncode == 2


# --- the image step ------------------------------------------------------------------------


def dockerfile() -> str:
    return (REPO_ROOT / "images" / "workspace" / "Dockerfile").read_text()


def final_stage_runs() -> list:
    text = dockerfile()
    final = text[text.rindex("\nFROM "):]
    joined = re.sub(r"\\\n", " ", final)
    return [" ".join(line.split()[1:]) for line in joined.splitlines()
            if line.strip().startswith("RUN ")]


def test_the_image_installs_and_verifies_the_guards_from_the_staged_component():
    """One RUN step of the final stage takes the guards from the named context bpcomponents
    (the staged governance, never a copy in this repo) and checks them; it sets the launcher's
    owner and mode before the check, so a checkout with another umask cannot ship a
    group-writable launcher. It runs after the rootfs and the managed settings are in place and
    after the plugin seed is copied (verify compares the seed's copies), and before the
    image-wide check that nothing under /opt/bp is writable by the image's users."""
    runs = final_stage_runs()
    steps = [i for i, r in enumerate(runs) if "managed_guards.py" in r]
    assert len(steps) == 1, steps
    step = runs[steps[0]]
    assert "--mount=type=bind,from=bpcomponents,source=governance,target=/tmp/bp-governance" in step
    assert "--mount=type=bind,from=bpbuild,target=/tmp/bp-build" in step
    assert "chown 0:0 /opt/bp/libexec/bp-guard-run; chmod 0755 /opt/bp/libexec/bp-guard-run;" in step
    install = ("python3 -I -B /tmp/bp-build/managed_guards.py install /tmp/bp-governance / "
               "/tmp/bp-build/components/claude-seed.json")
    verify_ = ("python3 -I -B /tmp/bp-build/managed_guards.py verify /tmp/bp-governance / "
               "/tmp/bp-build/components/claude-seed.json")
    assert install in step and verify_ in step
    assert step.index("chown 0:0 /opt/bp/libexec/bp-guard-run") < step.index(install) \
        < step.index(verify_)
    assert "--owner" not in step
    for part in ("chown 0:0 /opt/bp/libexec/bp-hook-list; chmod 0755 /opt/bp/libexec/bp-hook-list;",
                 "chown -R 0:0 /opt/bp/claude-policy;"):
        assert part in step and step.index(part) < step.index(verify_), part
    managed = next(i for i, r in enumerate(runs) if "/etc/claude-code/managed-settings.json" in r
                   and "chmod 0644" in r)
    seed = next(i for i, r in enumerate(runs) if "seed_marketplace.py verify" in r)
    owners = next(i for i, r in enumerate(runs) if "writable by" in r and "/opt/bp /usr" in r)
    assert seed < managed < steps[0] < owners
    text = dockerfile()
    assert text.index("COPY rootfs/ /") < text.index("managed_guards.py install")
    assert "COPY --from=bpcomponents" not in text
    # Nothing of governance's guards is kept in this repository.
    for name in FILES:
        assert not list(REPO_ROOT.glob(f"images/**/{name}")), name
        assert not list(REPO_ROOT.glob(f"build/**/{name}")), name


def test_the_launcher_ships_in_the_rootfs_and_not_the_guards():
    launcher = ROOTFS / "opt" / "bp" / "libexec" / "bp-guard-run"
    assert launcher.is_file() and os.access(launcher, os.X_OK)
    assert not (ROOTFS / "opt" / "bp" / "guards").exists()
    assert mg.LAUNCHER == "/opt/bp/libexec/bp-guard-run" and mg.GUARD_DIR == "/opt/bp/guards"
    assert mg.SEED_GUARDS.startswith("/opt/bp/claude-seed/marketplace/plugins/governance/")
    assert not mg.GUARD_DIR.startswith("/opt/bp/claude-seed")
