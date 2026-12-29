"""bulletproof-core as an option of the installer: off by default, one entry per tool.

Everything runs in a throwaway home (World). A small stand-in wheel with the core's layout serves
most tests. The test that compares verdicts needs the real core: BP_TEST_CORE_WHEEL names a wheel
built from it, and without one that test is skipped.
"""

import hashlib
import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


base = load("bp_install_tests", ROOT / "tests" / "install" / "test_bulletproof_install.py")
sc = load("sync_catalog", ROOT / "build" / "sync_catalog.py")
ok = base.ok
CORE = ["core-codex", "core-langgraph", "core-openai-agents"]
LIBRARY = CORE[1:]
POLICIES = ["destructive_action_guard", "self_kill_guard", "credential_write_guard"]
REAL_WHEEL = os.environ.get("BP_TEST_CORE_WHEEL", "")
MINE = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo 'mine — ü'"}]}


def stand_in(tmp: Path) -> Path:
    whl = tmp / "bulletproof_core-9.9.9-py3-none-any.whl"
    info = "bulletproof_core-9.9.9.dist-info"
    files = {
        "bulletproof_core/__init__.py": "",
        "bulletproof_core/adapters/__init__.py": "",
        "bulletproof_core/adapters/codex_hook.py": "",
        f"{info}/METADATA": "Metadata-Version: 2.1\nName: bulletproof-core\nVersion: 9.9.9\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{info}/RECORD"] = "".join(f"{n},,\n" for n in [*files, f"{info}/RECORD"])
    with zipfile.ZipFile(whl, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return whl


def released(world, whl: Path) -> None:
    """The world's catalog as it is once the core's pin names ``whl``, which curl then serves."""
    pin = {"repo": sc.CORE_REPO, "version": whl.name.split("-")[1],
           "sha256": hashlib.sha256(whl.read_bytes()).hexdigest()}
    cat, bad = sc.with_core(json.loads(world.catalog.read_text()), pin)
    assert bad == []
    world.catalog.write_text(json.dumps(cat))
    (world.stub / "download").write_bytes(whl.read_bytes())


@pytest.fixture
def world(tmp_path):
    w = base.World(tmp_path)
    (w.home / ".codex").mkdir()
    released(w, stand_in(tmp_path))
    return w


@pytest.fixture(scope="module")
def _venv(tmp_path_factory):
    d = tmp_path_factory.mktemp("program") / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(d)], check=True)
    return d / "bin" / "python"


@pytest.fixture
def program(_venv):
    """The Python of a user's program, without the core before and after each test."""
    assert version_in(_venv) == ""
    yield str(_venv)
    if version_in(_venv):
        subprocess.run([str(_venv), "-m", "pip", "uninstall", "-qy", "bulletproof-core"], check=True)


def version_in(python) -> str:
    return subprocess.run(
        [str(python), "-I", "-c", "from importlib import metadata as m\n"
         "try: print(m.version('bulletproof-core'))\nexcept m.PackageNotFoundError: pass"],
        capture_output=True, text=True, check=True).stdout.strip()


def tree(*roots: Path) -> dict:
    return {str(p): (stat.S_IMODE(p.stat().st_mode), p.read_bytes() if p.is_file() else None)
            for root in roots for p in sorted(root.rglob("*"))}


def hooks_file(world) -> Path:
    return world.home / ".codex" / "hooks.json"


def commands(world) -> list[list[str]]:
    groups = json.loads(hooks_file(world).read_text())["hooks"]["PreToolUse"]
    return [shlex.split(h["command"]) for h in groups[-1]["hooks"]]


# --- the pin --------------------------------------------------------------------------------

def test_the_catalog_says_what_the_cores_pin_says():
    pin = json.loads((ROOT / "catalog" / "core.pin.json").read_text())
    assert sc.with_core(base.CATALOG, pin) == (base.CATALOG, [])
    assert [t["name"] for t in base.CATALOG["tools"] if t["kind"] == "core"] == CORE


@pytest.mark.parametrize("tool", CORE)
def test_without_a_pin_a_core_entry_is_not_available(tmp_path, tool):
    w = base.World(tmp_path)
    cat, bad = sc.with_core(base.CATALOG, {"repo": sc.CORE_REPO, "version": "", "sha256": ""})
    assert bad == []
    w.catalog.write_text(json.dumps(cat))
    proc = w.run("--tools", tool, "--yes")
    assert proc.returncode == 2
    assert f"{tool} is coming soon and cannot be installed yet: bulletproof-core has no public release yet" in proc.stderr
    assert w.calls() == [] and not w.bp.exists()


@pytest.mark.parametrize("version, sha256", [("1.0.0", ""), ("", "a" * 64), ("1.0.0", "abc"), ("../1", "a" * 64)])
def test_half_a_pin_is_refused(version, sha256):
    out, bad = sc.with_core(base.CATALOG, {"repo": sc.CORE_REPO, "version": version, "sha256": sha256})
    assert out == base.CATALOG and len(bad) == 1


@pytest.mark.parametrize("field", ["wheel", "sha256"])
def test_an_available_core_entry_without_its_wheel_or_sha256_is_a_broken_catalog(world, field):
    cat = json.loads(world.catalog.read_text())
    del next(t for t in cat["tools"] if t["name"] == "core-codex")["install"][field]
    world.catalog.write_text(json.dumps(cat))
    proc = world.run("--tools", "core-codex", "--yes")
    assert proc.returncode == 1 and "catalog: core-codex" in proc.stderr
    assert not world.bp.exists()


# --- offered, and off by default ------------------------------------------------------------

def test_a_clean_install_offers_the_core_per_tool_and_picks_none(world):
    rows = {ln[2:].split()[0]: ln for ln in ok(world.run("--list")).stdout.splitlines()[1:]}
    for tool in CORE:
        assert rows[tool].startswith(" ") and " available " in rows[tool]
    proc = ok(world.run("--profile", "all", "--yes", "--dry-run"))
    assert "(add them by name): " + " ".join(CORE) in proc.stdout
    assert "Installing core-" not in proc.stdout
    ok(world.run("--profile", "recommended", "--yes"))
    assert not set(CORE) & set(world.installed())
    assert not hooks_file(world).exists()
    # The dashboard has no light for the core, so it is not told that it was left out.
    assert "core-" not in (world.stack / "tools.env").read_text()


def test_the_checklist_offers_each_unticked_and_a_leaves_them_out(world):
    tty = base.Tty(world)
    screen = tty.until("> ")
    for tool in CORE:
        assert f"  [ ] {base.number_of(tool):2d}  {base.TOOLS[tool]['title']}" in screen
    tty.send("a")
    screen = tty.until("> ")
    assert "'a' leaves them out: tick them by number" in screen
    assert f"[ ] {base.number_of('core-codex'):2d}" in screen
    tty.send(str(base.number_of("core-codex")))
    assert f"[x] {base.number_of('core-codex'):2d}" in tty.until("> ")
    tty.send("q")
    assert tty.finish() == 0


# --- Codex ----------------------------------------------------------------------------------

def test_codex_keeps_the_users_hooks_and_backs_them_up_and_removal_restores_them(world):
    f = hooks_file(world)
    before = {"description": "mine", "hooks": {"PreToolUse": [MINE], "Stop": [MINE]}}
    f.write_text(json.dumps(before))
    f.chmod(0o640)
    raw = f.read_bytes()

    proc = ok(world.run("--add", "core-codex", "--yes"))
    after = json.loads(f.read_text())
    assert after["hooks"]["PreToolUse"][0] == MINE and len(after["hooks"]["PreToolUse"]) == 2
    assert after["description"] == "mine" and after["hooks"]["Stop"] == [MINE]
    assert stat.S_IMODE(f.stat().st_mode) == 0o640
    assert [c[3] for c in commands(world)] == POLICIES
    assert all(Path(c[0]).is_absolute() and Path(c[2]).is_file() for c in commands(world))
    backup, = (world.bp / "backups").glob("core-codex-*/hooks.json")
    assert backup.read_bytes() == raw and stat.S_IMODE(backup.stat().st_mode) == 0o600
    # It says what is still to do, and does not say that Codex is protected.
    assert "unified_exec_tty = false" in proc.stdout and "/hooks" in proc.stdout
    assert "Codex does not run the hook yet" in proc.stdout
    assert not (world.home / ".codex" / "config.toml").exists()

    # A second run changes nothing.
    seen = tree(world.home, world.bp)
    for args in (("--add", "core-codex"), ("--tools", "core-codex")):
        ok(world.run(*args, "--yes"))
        assert tree(world.home, world.bp) == seen

    proc = ok(world.run("--remove", "core-codex", "--yes"))
    assert json.loads(f.read_text()) == before
    assert "trust them again" not in proc.stdout  # none of the user's hooks changed place
    assert world.installed() == [] and not world.tool_dir("core-codex").exists()


def test_codex_without_a_hooks_file_gets_one_and_removal_leaves_it_empty(world):
    """Deleting it could take a hook that another program saved just before."""
    ok(world.run("--add", "core-codex", "--yes"))
    assert len(commands(world)) == 3
    ok(world.run("--remove", "core-codex", "--yes"))
    assert [p.name for p in (world.home / ".codex").iterdir()] == ["hooks.json"]
    assert json.loads(hooks_file(world).read_text()) == {}


@pytest.mark.parametrize("change", [{"matcher": "Bash"}, {"matcher": None}])
def test_the_same_commands_in_a_group_of_the_users_are_the_users(world, change):
    ok(world.run("--add", "core-codex", "--yes"))
    standard, = json.loads(hooks_file(world).read_text())["hooks"]["PreToolUse"]
    ok(world.run("--remove", "core-codex", "--yes"))
    before = {"hooks": {"PreToolUse": [{**standard, **change}]}}
    hooks_file(world).write_text(json.dumps(before))
    ok(world.run("--add", "core-codex", "--yes"))
    assert json.loads(hooks_file(world).read_text())["hooks"]["PreToolUse"] == [{**standard, **change}, standard]
    ok(world.run("--remove", "core-codex", "--yes"))
    assert json.loads(hooks_file(world).read_text()) == before


@pytest.mark.parametrize("tool", CORE)
def test_a_record_that_is_not_complete_stops_the_removal(world, program, tool):
    ok(world.run("--add", tool, "--yes", BP_CORE_PYTHON=program))
    record = world.tool_dir(tool) / "target"
    record.write_text("".join(record.read_text().splitlines(keepends=True)[:2]))
    seen = tree(world.home, world.bp)
    proc = world.run("--remove", tool, "--yes")
    assert proc.returncode == 1 and "not complete; nothing was changed" in proc.stderr
    assert tree(world.home, world.bp) == seen and world.installed() == [tool]


def test_an_install_that_stopped_before_it_was_recorded_goes_on_without_a_second_group(world):
    ok(world.run("--add", "core-codex", "--yes"))
    seen = hooks_file(world).read_bytes()
    (world.bp / "installed").write_text("")
    ok(world.run("--add", "core-codex", "--yes"))
    assert hooks_file(world).read_bytes() == seen and world.installed() == ["core-codex"]
    ok(world.run("--remove", "core-codex", "--yes"))
    assert json.loads(hooks_file(world).read_text()) == {}


def test_removal_keeps_a_hook_added_later_and_says_to_trust_it_again(world):
    ok(world.run("--add", "core-codex", "--yes"))
    doc = json.loads(hooks_file(world).read_text())
    doc["hooks"]["PreToolUse"].append(MINE)
    hooks_file(world).write_text(json.dumps(doc))
    proc = ok(world.run("--remove", "core-codex", "--yes"))
    assert json.loads(hooks_file(world).read_text()) == {"hooks": {"PreToolUse": [MINE]}}
    assert "trust them again" in proc.stdout


def test_a_users_own_hook_on_the_same_script_is_not_the_installers(world):
    """Another policy on the same script neither stops the standard hooks from being added nor goes
    with them."""
    script = world.tool_dir("core-codex") / "lib/bulletproof_core/adapters/codex_hook.py"
    own = {"matcher": "Bash", "hooks": [
        {"type": "command", "command": f"python3 -I {script} my_policy --hook-event PreToolUse"}]}
    before = {"hooks": {"PreToolUse": [own]}}
    hooks_file(world).write_text(json.dumps(before))
    ok(world.run("--add", "core-codex", "--yes"))
    assert json.loads(hooks_file(world).read_text())["hooks"]["PreToolUse"][0] == own
    assert [c[3] for c in commands(world)] == POLICIES
    proc = ok(world.run("--remove", "core-codex", "--yes"))
    assert json.loads(hooks_file(world).read_text()) == before
    assert "a hook you wrote or changed" in proc.stdout + proc.stderr


def test_a_stopped_install_gone_on_with_another_python_leaves_one_set_of_hooks(world):
    ok(world.run("--add", "core-codex", "--yes"))
    (world.bp / "installed").write_text("")
    (world.bin / "python3").symlink_to(sys.executable)
    ok(world.run("--add", "core-codex", "--yes"))
    groups = json.loads(hooks_file(world).read_text())["hooks"]["PreToolUse"]
    assert len(groups) == 1 and [c[0] for c in commands(world)] == [str(world.bin / "python3")] * 3
    # Removal goes by the recorded Python, whatever python3 is by then.
    (world.bin / "python3").unlink()
    ok(world.run("--remove", "core-codex", "--yes"))
    assert json.loads(hooks_file(world).read_text()) == {}


@pytest.mark.parametrize("action", ["add", "remove"])
def test_a_save_by_another_program_during_the_edit_is_kept(world, action):
    """A python3 that saves hooks.json once the edit has read it, as another program would."""
    if action == "remove":
        ok(world.run("--add", "core-codex", "--yes"))
    else:
        hooks_file(world).write_text(json.dumps({"hooks": {}}))
    theirs = json.dumps({"hooks": {"Stop": [MINE]}})
    stub = world.bin / "python3"
    stub.write_text(f"""#!{sys.executable}
import os, sys, tempfile
a = sys.argv[1:]
if a[:2] != ["-I", "-c"] or a[3:4] != [{action!r}]:
    os.execv({sys.executable!r}, [{sys.executable!r}, *a])
real = tempfile.mkstemp
def mkstemp(*args, **kw):
    open(a[4], "w").write({theirs!r})
    return real(*args, **kw)
tempfile.mkstemp = mkstemp
sys.argv = ["-c", *a[3:]]
exec(a[2], {{"__name__": "__main__"}})
""")
    stub.chmod(0o755)
    proc = world.run(f"--{action}", "core-codex", "--yes")
    assert hooks_file(world).read_text() == theirs
    assert proc.returncode == 1 and "changed by another program" in proc.stderr
    assert [p.name for p in hooks_file(world).parent.iterdir()] == ["hooks.json"]  # no temp file left


@pytest.mark.parametrize("tool", CORE)
def test_a_folder_it_did_not_make_stops_it(world, program, tool):
    mine = world.tool_dir(tool) / "lib" / "local-policy.py"
    mine.parent.mkdir(parents=True)
    mine.write_text("mine")
    seen = tree(world.home, world.bp)
    proc = world.run("--add", tool, "--yes", BP_CORE_PYTHON=program)
    assert mine.exists() and proc.returncode == 1
    assert "files this script did not put there" in proc.stderr
    assert tree(world.home, world.bp) == seen and world.calls() == []


def test_another_wheel_in_the_folder_is_not_the_installers(world):
    folder = world.tool_dir("core-codex")
    folder.mkdir(parents=True)
    other = folder / "bulletproof_core-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("local/policy.py", "mine")
    proc = world.run("--add", "core-codex", "--yes")
    assert proc.returncode == 1 and "files this script did not put there" in proc.stderr
    # The same wheel put there after the install: it stays, and so do the files it lists.
    aside = world.tmp / other.name
    other.rename(aside)
    ok(world.run("--add", "core-codex", "--yes"))
    aside.rename(other)
    listed = folder / "lib/local/policy.py"
    listed.parent.mkdir()
    listed.write_text("mine")
    ok(world.run("--remove", "core-codex", "--yes"))
    assert sorted(p for p in folder.rglob("*") if p.is_file()) == sorted([other, listed])


def test_removal_takes_only_its_own_files_out_of_the_folder(world):
    ok(world.run("--add", "core-codex", "--yes"))
    folder = world.tool_dir("core-codex")
    # The bytecode Python makes of the installer's files goes with them.
    for name in ("__pycache__/__init__.cpython-39.pyc", "adapters/__pycache__/codex_hook.cpython-39.pyc"):
        pyc = folder / "lib/bulletproof_core" / name
        pyc.parent.mkdir()
        pyc.write_bytes(b"")
    mine = [folder / "notes.txt", folder / "lib/bulletproof_core/local-policy.py"]
    for f in mine:
        f.write_text("mine")
    proc = ok(world.run("--remove", "core-codex", "--yes"))
    assert sorted(p for p in folder.rglob("*") if p.is_file()) == sorted(mine)
    assert "did not put there" in proc.stdout and world.installed() == []


@pytest.mark.parametrize("text", ["{not json", "[]", '{"hooks": []}', '{"hooks": {"PreToolUse": {}}}',
                                  '{"hooks": {}, "hooks": {}}'])
def test_a_hooks_file_it_cannot_read_stops_it_before_any_change(world, text):
    hooks_file(world).write_text(text)
    proc = world.run("--add", "core-codex", "--yes")
    assert proc.returncode == 1 and "nothing was changed" in proc.stderr
    assert hooks_file(world).read_text() == text
    assert world.installed() == [] and world.calls() == []


def test_codex_home_is_honoured_and_a_missing_one_stops_it(world, tmp_path):
    other = tmp_path / "other codex"
    proc = world.run("--add", "core-codex", "--yes", CODEX_HOME=str(other))
    assert proc.returncode == 1 and "there is no Codex folder" in proc.stderr
    other.mkdir()
    ok(world.run("--add", "core-codex", "--yes", CODEX_HOME=str(other)))
    assert (other / "hooks.json").exists() and not hooks_file(world).exists()
    # Removal goes by what the install recorded, not by the shell it runs in.
    ok(world.run("--remove", "core-codex", "--yes"))
    assert json.loads((other / "hooks.json").read_text()) == {}


def test_a_wheel_with_another_sha256_is_not_used(world):
    (world.stub / "download").write_bytes(b"something else")
    proc = world.run("--add", "core-codex", "--yes")
    assert proc.returncode == 1 and "not used" in proc.stderr
    assert not hooks_file(world).exists() and world.installed() == []


@pytest.mark.parametrize("tool", CORE)
def test_a_dry_run_changes_nothing(world, tool):
    seen = tree(world.home)
    ok(world.run("--add", tool, "--yes", "--dry-run"))
    assert tree(world.home) == seen and world.installed() == []


# --- LangGraph and the Agents SDK -----------------------------------------------------------

@pytest.mark.parametrize("tool", LIBRARY)
def test_a_library_entry_installs_the_package_and_shows_the_lines(world, program, tool):
    proc = world.run("--add", tool, "--yes")
    assert proc.returncode == 1 and "BP_CORE_PYTHON=/path/to/venv/bin/python" in proc.stderr
    assert world.installed() == [] and world.calls() == []

    proc = ok(world.run("--add", tool, "--yes", BP_CORE_PYTHON=program))
    assert version_in(program) == "9.9.9"
    assert "your program does not use it yet" in proc.stdout
    line = {"core-langgraph": "middleware=[guard]", "core-openai-agents": "agent = protect(agent, "}[tool]
    assert line in proc.stdout
    seen = tree(world.bp)
    assert f"already installed (in {program})" in ok(world.run("--add", tool, "--yes", BP_CORE_PYTHON=program)).stdout
    assert tree(world.bp) == seen

    ok(world.run("--remove", tool, "--yes"))
    assert version_in(program) == "" and world.installed() == []


def test_two_library_entries_in_one_python_share_the_package(world, program):
    ok(world.run("--tools", ",".join(LIBRARY), "--yes", BP_CORE_PYTHON=program))
    ok(world.run("--remove", LIBRARY[0], "--yes"))
    assert version_in(program) == "9.9.9"
    ok(world.run("--remove", LIBRARY[1], "--yes"))
    assert version_in(program) == ""


def test_two_names_of_one_python_are_one_environment(world, program):
    other = str(Path(program).with_name("python3"))
    assert other != program and Path(other).exists()
    ok(world.run("--add", LIBRARY[0], "--yes", BP_CORE_PYTHON=program))
    ok(world.run("--add", LIBRARY[1], "--yes", BP_CORE_PYTHON=other))
    ok(world.run("--remove", LIBRARY[0], "--yes"))
    assert version_in(program) == "9.9.9"
    ok(world.run("--remove", LIBRARY[1], "--yes"))
    assert version_in(program) == ""


def test_a_copy_elsewhere_does_not_let_another_version_be_uninstalled(world, program, tmp_path):
    """The version is checked where pip uninstalls from. A venv searches its own packages before
    the user site, so PYTHONPATH stands in for the copy that is found first."""
    ok(world.run("--add", LIBRARY[0], "--yes", BP_CORE_PYTHON=program))
    site, = Path(program).parents[1].glob("lib/python*/site-packages")
    info = site / "bulletproof_core-9.9.9.dist-info"
    copy = tmp_path / "copy" / info.name
    copy.mkdir(parents=True)
    (copy / "METADATA").write_text((info / "METADATA").read_text())
    (info / "METADATA").write_text((info / "METADATA").read_text().replace("9.9.9", "8.0.0"))
    assert version_in(program) == "8.0.0"
    proc = ok(world.run("--remove", LIBRARY[0], "--yes", PYTHONPATH=str(copy.parent)))
    assert version_in(program) == "8.0.0" and "left as it is" in proc.stdout


@pytest.mark.skipif(os.getuid() == 0, reason="root writes to a read-only folder")
def test_a_package_the_user_adds_after_a_failed_pip_is_kept(world, program, tmp_path):
    site, = Path(program).parents[1].glob("lib/python*/site-packages")
    site.chmod(0o555)
    try:
        failed = world.run("--add", LIBRARY[0], "--yes", BP_CORE_PYTHON=program)
    finally:
        site.chmod(0o755)
    assert failed.returncode == 1 and "installing the package" in failed.stderr
    assert version_in(program) == "" and world.installed() == []
    subprocess.run([program, "-m", "pip", "install", "-q", "--no-index", str(stand_in(tmp_path))], check=True)
    ok(world.run("--add", LIBRARY[0], "--yes", BP_CORE_PYTHON=program))
    ok(world.run("--remove", LIBRARY[0], "--yes"))
    assert version_in(program) == "9.9.9"


def test_an_older_version_from_pip_install_user_stops_it(world, tmp_path):
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(venv)], check=True)
    python = str(venv / "bin" / "python")
    base_dir = {"PYTHONUSERBASE": str(tmp_path / "user")}
    site = subprocess.run([python, "-c", "import site; print(site.getusersitepackages())"], check=True,
                          capture_output=True, text=True, env={**os.environ, **base_dir}).stdout.strip()
    info = Path(site) / "bulletproof_core-1.0.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: bulletproof-core\nVersion: 1.0.0\n")
    proc = world.run("--add", LIBRARY[0], "--yes", BP_CORE_PYTHON=python, **base_dir)
    assert proc.returncode == 1 and "already has bulletproof-core 1.0.0" in proc.stderr
    assert version_in(python) == "" and world.calls() == []


def test_a_package_that_was_there_before_is_kept(world, program, tmp_path):
    subprocess.run([program, "-m", "pip", "install", "-q", "--no-index", str(stand_in(tmp_path))], check=True)
    ok(world.run("--add", LIBRARY[0], "--yes", BP_CORE_PYTHON=program))
    ok(world.run("--remove", LIBRARY[0], "--yes"))
    assert version_in(program) == "9.9.9"


# --- the same action, the same verdict ------------------------------------------------------

def run_hook(argv: list[str], command: str) -> dict:
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
               "session_id": "s", "tool_use_id": "t", "cwd": "/"}
    proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin"})
    assert proc.returncode == 0 and proc.stderr == "", proc.stderr
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


@pytest.mark.skipif(not REAL_WHEEL, reason="BP_TEST_CORE_WHEEL names no wheel of bulletproof-core")
def test_claude_code_and_codex_refuse_the_same_action_with_the_same_verdict(tmp_path):
    w = base.World(tmp_path)
    (w.home / ".codex").mkdir()
    released(w, Path(REAL_WHEEL))
    ok(w.run("--add", "core-codex", "--yes"))
    codex = commands(w)[0]
    assert codex[3] == "destructive_action_guard"
    claude = [codex[0], "-I", re.sub(r"codex_hook\.py$", "claude_code_hook.py", codex[2]), *codex[3:]]

    refused = [run_hook(argv, "rm -rf /srv/data")["hookSpecificOutput"] for argv in (claude, codex)]
    assert refused[0]["permissionDecision"] == refused[1]["permissionDecision"] == "deny"
    assert refused[0]["permissionDecisionReason"] == refused[1]["permissionDecisionReason"]
    assert run_hook(claude, "ls") == run_hook(codex, "ls") == {}
