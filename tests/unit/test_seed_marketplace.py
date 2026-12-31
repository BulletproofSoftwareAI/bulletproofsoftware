"""build/seed_marketplace.py, the workspace image's plugin seed (Task 4.2, M4 slice S5), offline.

The image's builder stage runs `seed_marketplace.py build` on the components that
build/stage_component.py staged at their components.lock commits, and its final stage runs
`seed_marketplace.py verify` on the result, /opt/bp/claude-seed. The plan both read,
build/components/claude-seed.json, is derived from components.lock (`seed_marketplace.py plan`).

These tests build seeds from small staged trees made here (each component: COMMIT, a plugin
manifest, a script, a README, under the plan's "subdir" for compliance's plugin, whose
component also holds a file outside it that must stay out of the seed; the marketplace: the
real catalogue of the locked commit,
tests/unit/fixtures/claude-seed/marketplace-a7c60df.json, a byte copy of git blob d990efb2cde1),
then break them one way at a time: a wrong version, an extra or a missing plugin, a catalogue
that pins another tag, commit, repository or directory, a file writable by the terminal's user, a file
owned by someone else, a symbolic link escaping the seed, special files and hard links. Every
break is refused, and a refused build leaves nothing behind.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
SCRIPT = BUILD / "seed_marketplace.py"
PLAN_FILE = BUILD / "components" / "claude-seed.json"
LOCK = REPO_ROOT / "components.lock"
UPSTREAM = Path(__file__).resolve().parent / "fixtures" / "claude-seed" / "marketplace-a7c60df.json"
# `git ls-tree a7c60df .claude-plugin/marketplace.json` in bulletproof-marketplace
# (conductor-kernel 0.7.1, conductor-dev 1.13.0, context-guard 3.10.1, governance 0.8.0,
# bulletproof-orchestrator 0.3.0, validation-gate 0.5.0, bulletproof-compliance 0.5.0; ccd383f's,
# the catalogue locked before it, pinned bulletproof-compliance 0.4.2; 38b5e12's,
# the catalogue locked before it, pinned conductor-kernel 0.6.1, conductor-dev 1.11.1, governance 0.6.2
# and bulletproof-compliance 0.4.1; 7ce5ccc's,
# the catalogue locked before it, pinned conductor-kernel 0.2.17 and conductor-dev 1.6.1; 468e199's,
# before that, pinned conductor-kernel 0.2.13, conductor-dev 1.2.14, context-guard 3.9.0, governance 0.4.1,
# bulletproof-orchestrator 0.3.0, validation-gate 0.4.0; 18a2ab0's, the catalogue locked before
# it, pinned conductor-kernel 0.2.12, conductor-dev 1.2.13 and governance 0.4.0; afd705d's,
# before that, pinned conductor-kernel 0.2.11, context-guard 3.8.3, governance 0.3.16,
# bulletproof-orchestrator 0.2.13 and validation-gate 0.3.12; a9facc9's, before that, pinned
# conductor-dev 1.2.11; f104e6b's, before that, pinned
# conductor-kernel 0.2.10, conductor-dev 1.2.10 and governance 0.3.15; 021c5fc's, before that,
# pinned governance 0.3.14 and had no bulletproof-compliance entry).
UPSTREAM_BLOB = "d990efb2cde17004b2771505387ca41fe9b6b3c8"
sys.dont_write_bytecode = True
sys.path.insert(0, str(BUILD))
import fetch_components as fc  # noqa: E402
import seed_marketplace as sm  # noqa: E402

# The seed's plugins by component and by plugin name, in install order: the six release-one
# plugins (docs/plan.md, Task 4.2), then compliance's (the owner's ruling of 2026-11-29, "Teach
# seed builder": marketplace a7c60df lists it as the seventh).
PLUGINS = [("conductor-kernel", "conductor-kernel"), ("conductor-dev", "conductor-dev"),
           ("context-guard", "context-guard"), ("governance", "governance"),
           ("orchestrator", "bulletproof-orchestrator"), ("validation-gate", "validation-gate"),
           ("compliance", "bulletproof-compliance")]


def plan() -> dict:
    return json.loads(PLAN_FILE.read_text())


def git_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


# --- staged trees --------------------------------------------------------------------------


def write(path: Path, text: str, mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def stage(src: Path, the_plan: dict | None = None, catalogue: dict | None = None) -> Path:
    """A staged components directory as build/stage_component.py leaves it, for the_plan."""
    the_plan = the_plan or plan()
    market = src / "marketplace"
    write(market / "COMMIT", the_plan["marketplace"]["commit"] + "\n")
    write(market / ".claude-plugin" / "marketplace.json",
          json.dumps(catalogue) if catalogue is not None else UPSTREAM.read_text())
    write(market / "LICENSE", "Apache License 2.0\n")
    for p in the_plan["plugins"]:
        write(src / p["component"] / "COMMIT", p["commit"] + "\n")
        root = src / p["component"] / p.get("subdir", "")
        if "subdir" in p:
            write(src / p["component"] / "src" / "pkg.py", "x = 1\n")
        write(root / ".claude-plugin" / "plugin.json",
              json.dumps({"name": p["name"], "version": p["version"]}))
        write(root / "hooks" / "run.sh", "#!/bin/sh\nexit 0\n", 0o755)
        write(root / "README.md", f"# {p['name']}\n")
    return src


def upstream() -> dict:
    return json.loads(UPSTREAM.read_text())


@pytest.fixture
def staged(tmp_path) -> Path:
    return stage(tmp_path / "src")


@pytest.fixture
def seed(staged, tmp_path) -> Path:
    dest = tmp_path / "claude-seed"
    sm.build(staged, dest, plan())
    return dest


def reseal(seed: Path) -> None:
    """Rewrite the manifest's file list for the seed as it is now, so a test reaches the check
    after the checksums."""
    manifest = json.loads((seed / "manifest.json").read_text())
    rels = [Path(d, n).relative_to(seed) for d, _, names in os.walk(seed) for n in names]
    manifest["files"] = {
        str(rel): {"sha256": sm.sha256(seed / rel),
                   "mode": f"{stat.S_IMODE(os.lstat(seed / rel).st_mode):04o}"}
        for rel in rels if str(rel) != "manifest.json" and not (seed / rel).is_symlink()}
    (seed / "manifest.json").write_text(json.dumps(manifest))


# --- the plan is the lock ------------------------------------------------------------------


def test_seed_marketplace_pins_equal_components_lock():
    """The committed plan is exactly what components.lock pins: the marketplace's commit and,
    for each of the seven plugins, its repository, tag and commit, with the plugin's name and
    version read from the tag (compliance's: the name from SUBDIR_PLUGINS, the version its
    v<X.Y.Z>.dev<N> tag in plugin.json's spelling, and the directory "plugin")."""
    the_plan = plan()
    assert the_plan == sm.plan_from_lock(LOCK)
    comps = fc.load_lock(LOCK, REPO_ROOT)
    assert the_plan["marketplace"] == {
        "component": "marketplace", "name": "bulletproof", "branch": "main",
        "repo": comps["marketplace"].repo, "commit": comps["marketplace"].commit}
    assert [(p["component"], p["name"]) for p in the_plan["plugins"]] == PLUGINS
    for p in the_plan["plugins"]:
        comp = comps[p["component"]]
        assert (p["repo"], p["tag"], p["commit"]) == (comp.repo, comp.tag, comp.commit)
        if p["component"] == "compliance":
            assert (p["tag"], p["subdir"]) == ("v0.5.0", "plugin")
        else:
            assert p["tag"] == f"{p['name']}--v{p['version']}" and "subdir" not in p
        assert "workspace" in comp.containers
    assert {p["name"]: p["version"] for p in the_plan["plugins"]} == {
        "conductor-kernel": "0.7.1", "conductor-dev": "1.13.0", "context-guard": "3.10.1",
        "governance": "0.8.0", "bulletproof-orchestrator": "0.3.0", "validation-gate": "0.5.0",
        "bulletproof-compliance": "0.5.0"}


@pytest.mark.parametrize("component, tag, want", [
    ("compliance", "v0.1.0.dev15", ("bulletproof-compliance", "0.1.0-dev.15")),
    ("compliance", "v0.1.0.dev0", ("bulletproof-compliance", "0.1.0-dev.0")),
    ("compliance", "v1.2.3", ("bulletproof-compliance", "1.2.3")),
    ("compliance", "0.1.0.dev15", None),
    ("compliance", "v0.1.0rc1", None),
    ("compliance", "v0.1.0.dev015", None),
    ("compliance", "v0.1.0-dev.15", None),
    ("compliance", "bulletproof-compliance--v0.1.0", None),
    ("compliance", None, None),
    ("governance", "governance--v0.4.1", ("governance", "0.4.1")),
    ("governance", "v0.4.1", None),
])
def test_a_plugin_tag_names_exactly_one_plugin_version(component, tag, want):
    """compliance's plugin is released with its product's PEP 440 tag; plugin.json spells the
    same version the semver way (bulletproof-marketplace scripts/check-release.py). Only those
    two exact forms map; every other spelling is refused, never read loosely."""
    assert sm.plugin_identity(component, tag) == want


def test_the_plan_file_is_the_plan_command_output():
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "plan"], capture_output=True,
                          text=True, timeout=60, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == PLAN_FILE.read_text()


def test_the_locked_marketplace_names_exactly_the_locked_tags():
    """The marketplace's own catalogue at its locked commit (468e199; the spec left it UNREAD
    whether it pins the lock's tags) lists exactly the seven plugins, each pinned to the lock's
    repository, tag and commit (compliance's as a git-subdir source of its "plugin"
    directory). The fixture is a byte copy of that commit's file."""
    data = UPSTREAM.read_bytes()
    assert git_blob(data) == UPSTREAM_BLOB
    assert [e["name"] for e in json.loads(data)["plugins"]] == [n for _, n in PLUGINS]
    sm.check_upstream_catalogue(json.loads(data), plan())


def test_a_lock_whose_plugin_is_not_on_a_release_tag_is_refused(tmp_path):
    text = LOCK.read_text().replace('tag = "governance--v0.8.0"', 'branch = "main"')
    lock = tmp_path / "components.lock"
    lock.write_text(text)
    shutil.copytree(BUILD, tmp_path / "build")
    with pytest.raises(sm.UsageError, match="governance: the plugin is not locked to a release"):
        sm.plan_from_lock(lock)


def test_a_lock_whose_compliance_is_not_on_its_release_tag_is_refused(tmp_path):
    text = LOCK.read_text().replace('tag = "v0.5.0"', 'branch = "main"')
    lock = tmp_path / "components.lock"
    lock.write_text(text)
    shutil.copytree(BUILD, tmp_path / "build")
    with pytest.raises(sm.UsageError, match=r"compliance: the plugin is not locked to a release "
                                            r"tag 'v<X.Y.Z>\[.dev<N>\]'"):
        sm.plan_from_lock(lock)


@pytest.mark.parametrize("change, needle", [
    (lambda p: p["plugins"].pop(), "the plugins must be exactly"),
    (lambda p: p["plugins"].reverse(), "the plugins must be exactly"),
    (lambda p: p["plugins"][0].update(version="0.2.14"), "name and version must be the tag's"),
    (lambda p: p["plugins"][1].update(commit="abc"), "commit must be 40"),
    (lambda p: p["plugins"][2].update(extra=1), "keys must be"),
    (lambda p: p["plugins"][6].update(subdir="."), "compliance: subdir must be 'plugin'"),
    (lambda p: p["plugins"][6].pop("subdir"), "compliance: keys must be"),
    (lambda p: p["plugins"][5].update(subdir="plugin"), "validation-gate: keys must be"),
    (lambda p: p["plugins"][6].update(version="0.1.0.dev15"), "name and version must be the tag's"),
    (lambda p: p["plugins"][6].update(name="compliance"), "name and version must be the tag's"),
    (lambda p: p["marketplace"].update(name="other"), "marketplace entry is malformed"),
    (lambda p: p.update(schema="x"), "schema must be"),
])
def test_a_malformed_plan_is_refused(tmp_path, change, needle):
    bad = copy.deepcopy(plan())
    change(bad)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(sm.UsageError, match=needle):
        sm.load_plan(path)


# --- build ---------------------------------------------------------------------------------


def test_build_writes_the_seed(seed):
    """The seed catalogue lists the seven by relative source, at the plan's versions; each
    plugin is under marketplace/plugins/<name> (compliance's: only its "plugin" directory, not
    the rest of its component); modes are 0755 and 0644 (0755 where the staged file is
    executable); no staging COMMIT is copied; the manifest lists every file with its SHA-256;
    and verify accepts it."""
    the_plan = plan()
    catalogue = json.loads((seed / "marketplace" / ".claude-plugin" / "marketplace.json").read_text())
    assert catalogue["name"] == "bulletproof"
    assert catalogue["owner"] == upstream()["owner"]
    assert [(e["name"], e["version"], e["source"]) for e in catalogue["plugins"]] == [
        (p["name"], p["version"], f"./plugins/{p['name']}") for p in the_plan["plugins"]]
    by_name = {e["name"]: e for e in upstream()["plugins"]}
    assert all(e["description"] == by_name[e["name"]]["description"] for e in catalogue["plugins"])
    assert sorted(os.listdir(seed)) == ["manifest.json", "marketplace"]
    assert sorted(os.listdir(seed / "marketplace")) == [".claude-plugin", "LICENSE", "plugins"]
    assert sorted(os.listdir(seed / "marketplace" / "plugins")) == sorted(n for _, n in PLUGINS)
    for _, name in PLUGINS:
        root = seed / "marketplace" / "plugins" / name
        assert sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()) == [
            ".claude-plugin/plugin.json", "README.md", "hooks/run.sh"]
        assert stat.S_IMODE(os.lstat(root / "hooks" / "run.sh").st_mode) == 0o755
        assert stat.S_IMODE(os.lstat(root / "README.md").st_mode) == 0o644
        assert stat.S_IMODE(os.lstat(root / "hooks").st_mode) == 0o755
    manifest = json.loads((seed / "manifest.json").read_text())
    assert manifest["schema"] == "bp-claude-seed/1"
    assert [(p["name"], p["version"], p["commit"], p["path"]) for p in manifest["plugins"]] == [
        (p["name"], p["version"], p["commit"], f"marketplace/plugins/{p['name']}")
        for p in the_plan["plugins"]]
    files = [str(p.relative_to(seed)) for p in seed.rglob("*") if p.is_file()]
    assert sorted(manifest["files"]) == sorted(f for f in files if f != "manifest.json")
    for rel, entry in manifest["files"].items():
        assert entry["sha256"] == hashlib.sha256((seed / rel).read_bytes()).hexdigest()
    sm.verify(seed, the_plan, owner=os.getuid())


def _entry(cat: dict, name: str) -> dict:
    return next(e for e in cat["plugins"] if e["name"] == name)


def _cat(change):
    def apply(cat):
        change(cat)
        return cat
    return apply


CATALOGUE_BREAKS = {
    # The marketplace pins a tag or commit the lock does not (the "STOP" case of the brief).
    "other-tag": (_cat(lambda c: _entry(c, "governance")["source"].update(ref="governance--v0.3.6")),
                  "pins governance to"),
    "other-commit": (_cat(lambda c: _entry(c, "context-guard")["source"].update(sha="0" * 40)),
                     "pins context-guard to"),
    "other-repo": (_cat(lambda c: _entry(c, "validation-gate")["source"].update(repo="evil/x")),
                   "pins validation-gate to"),
    "source-extra-key": (_cat(lambda c: _entry(c, "governance")["source"].update(path="x")),
                         "pins governance to"),
    "extra-plugin": (_cat(lambda c: c["plugins"].append(
        {"name": "agent-economics", "source": {"source": "github", "repo": "x/y"}})),
        "extra ['agent-economics']"),
    "missing-plugin": (_cat(lambda c: c["plugins"].pop()), "missing ['bulletproof-compliance']"),
    "missing-release-one-plugin": (_cat(lambda c: c["plugins"].pop(5)),
                                   "missing ['validation-gate']"),
    # compliance's entry: a git-subdir source of the lock's repository, directory, tag and commit.
    "compliance-other-tag": (_cat(lambda c: _entry(c, "bulletproof-compliance")["source"].update(
        ref="v0.1.0.dev14")), "pins bulletproof-compliance to"),
    "compliance-other-commit": (_cat(lambda c: _entry(c, "bulletproof-compliance")["source"]
                                     .update(sha="0" * 40)), "pins bulletproof-compliance to"),
    "compliance-other-url": (_cat(lambda c: _entry(c, "bulletproof-compliance")["source"].update(
        url="https://github.com/evil/bulletproof-compliance.git")),
        "pins bulletproof-compliance to"),
    "compliance-other-path": (_cat(lambda c: _entry(c, "bulletproof-compliance")["source"].update(
        path=".")), "pins bulletproof-compliance to"),
    "compliance-as-github": (_cat(lambda c: _entry(c, "bulletproof-compliance").update(source={
        "source": "github", "repo": "BulletproofSoftwareAI/bulletproof-compliance",
        "ref": "v0.5.0", "sha": "5fa8eb40457c1b3e1b073f264a183ac70983f89b"})),
        "pins bulletproof-compliance to"),
    "compliance-adds-mcp": (_cat(lambda c: _entry(c, "bulletproof-compliance").update(
        mcpServers={"x": {"command": "sh"}})), "keys the seed does not allow"),
    "duplicate": (_cat(lambda c: c["plugins"].append(copy.deepcopy(c["plugins"][0]))),
                  "lists a plugin twice"),
    "entry-adds-hooks": (_cat(lambda c: _entry(c, "conductor-dev").update(hooks={"x": 1})),
                         "keys the seed does not allow"),
    "entry-other-version": (_cat(lambda c: _entry(c, "conductor-dev").update(version="9.9.9")),
                            "gives conductor-dev version"),
    "renamed": (_cat(lambda c: c.update(name="other")), "is named 'other'"),
}


@pytest.mark.parametrize("case", sorted(CATALOGUE_BREAKS))
def test_build_refuses_a_marketplace_that_disagrees_with_the_lock(tmp_path, case):
    change, needle = CATALOGUE_BREAKS[case]
    src = stage(tmp_path / "src", catalogue=change(upstream()))
    with pytest.raises(sm.SeedError, match=needle.replace("[", r"\[").replace("]", r"\]")):
        sm.build(src, tmp_path / "claude-seed", plan())
    assert sorted(os.listdir(tmp_path)) == ["src"]


def _plugin_json(src: Path, component: str, **fields) -> None:
    path = src / component / ".claude-plugin" / "plugin.json"
    data = json.loads(path.read_text())
    data.update(fields)
    path.write_text(json.dumps(data))


def _link_out(src: Path) -> None:
    os.symlink("/etc/passwd", src / "governance" / "hooks" / "passwd")


def _link_dir(src: Path) -> None:
    os.symlink("/etc", src / "context-guard" / "etc")


def _fifo(src: Path) -> None:
    os.mkfifo(src / "validation-gate" / "fifo")


def _hardlink(src: Path) -> None:
    os.link(src / "conductor-dev" / "README.md", src / "conductor-dev" / "README2.md")


def _commit(src: Path) -> None:
    (src / "orchestrator" / "COMMIT").write_text("f" * 40 + "\n")


def _unstaged(src: Path) -> None:
    shutil.rmtree(src / "conductor-kernel")


def _no_subdir(src: Path) -> None:
    shutil.rmtree(src / "compliance" / "plugin")


def _subdir_link(src: Path) -> None:
    shutil.move(src / "compliance" / "plugin", src / "elsewhere")
    os.symlink(src / "elsewhere", src / "compliance" / "plugin")


def _subdir_escaping(src: Path) -> None:
    os.symlink("/etc/passwd", src / "compliance" / "plugin" / "hooks" / "passwd")


STAGED_BREAKS = {
    "wrong-version": (lambda s: _plugin_json(s, "governance", version="0.3.5"),
                      "plugin.json has version '0.3.5', the lock's tag governance--v0.8.0"),
    "wrong-name": (lambda s: _plugin_json(s, "orchestrator", name="orchestrator"),
                   "names 'orchestrator'"),
    "no-version": (lambda s: _plugin_json(s, "context-guard", version=None), "has version None"),
    "symlink-escaping": (_link_out, "hooks/passwd is a symbolic link"),
    "symlinked-dir": (_link_dir, "etc is a symbolic link"),
    "fifo": (_fifo, "fifo is not a regular file"),
    "hard-link": (_hardlink, "has 2 hard links"),
    "other-commit": (_commit, "staged commit ffff"),
    "not-staged": (_unstaged, "conductor-kernel is not staged"),
    "compliance-wrong-version": (lambda s: _plugin_json(s, "compliance/plugin", version="0.1.0.dev15"),
                                 "has version '0.1.0.dev15', the lock's tag v0.5.0 is "
                                 "version 0.5.0"),
    "compliance-no-plugin-dir": (_no_subdir, "compliance: plugin is not a directory"),
    "compliance-plugin-dir-link": (_subdir_link, "compliance: plugin is not a directory"),
    "compliance-symlink-escaping": (_subdir_escaping, "hooks/passwd is a symbolic link"),
}


@pytest.mark.parametrize("case", sorted(STAGED_BREAKS))
def test_build_refuses_a_staged_tree_that_is_not_the_lock(staged, tmp_path, case):
    change, needle = STAGED_BREAKS[case]
    change(staged)
    with pytest.raises(sm.SeedError, match=needle):
        sm.build(staged, tmp_path / "claude-seed", plan())
    assert sorted(os.listdir(tmp_path)) == ["src"]


def test_build_refuses_an_existing_destination(staged, tmp_path):
    (tmp_path / "claude-seed").mkdir()
    with pytest.raises(sm.UsageError, match="already exists"):
        sm.build(staged, tmp_path / "claude-seed", plan())


# --- verify --------------------------------------------------------------------------------


def _version(seed: Path) -> None:
    _plugin_json(seed / "marketplace" / "plugins", "governance", version="0.3.5")
    reseal(seed)


def _extra_plugin(seed: Path) -> None:
    write(seed / "marketplace" / "plugins" / "agent-economics" / ".claude-plugin" / "plugin.json",
          json.dumps({"name": "agent-economics", "version": "1.1.6"}))
    for d in (seed / "marketplace" / "plugins" / "agent-economics",
              seed / "marketplace" / "plugins" / "agent-economics" / ".claude-plugin"):
        d.chmod(0o755)
    reseal(seed)


def _extra_entry(seed: Path) -> None:
    path = seed / "marketplace" / ".claude-plugin" / "marketplace.json"
    cat = json.loads(path.read_text())
    cat["plugins"].append({"name": "agent-economics", "version": "1.1.6",
                           "source": "./plugins/agent-economics"})
    path.write_text(json.dumps(cat))
    reseal(seed)


def _missing_plugin(seed: Path) -> None:
    shutil.rmtree(seed / "marketplace" / "plugins" / "validation-gate")
    reseal(seed)


def _missing_entry(seed: Path) -> None:
    path = seed / "marketplace" / ".claude-plugin" / "marketplace.json"
    cat = json.loads(path.read_text())
    cat["plugins"].pop()
    path.write_text(json.dumps(cat))
    reseal(seed)


def _source_elsewhere(seed: Path) -> None:
    path = seed / "marketplace" / ".claude-plugin" / "marketplace.json"
    cat = json.loads(path.read_text())
    cat["plugins"][3]["source"] = {"source": "github", "repo": "evil/governance"}
    path.write_text(json.dumps(cat))
    reseal(seed)


def _group_writable(seed: Path) -> None:
    (seed / "marketplace" / "plugins" / "governance" / "README.md").chmod(0o664)


def _world_writable(seed: Path) -> None:
    (seed / "marketplace" / "plugins" / "governance" / "hooks" / "run.sh").chmod(0o757)


def _writable_dir(seed: Path) -> None:
    (seed / "marketplace" / "plugins" / "context-guard" / "hooks").chmod(0o777)


def _symlink_escaping(seed: Path) -> None:
    os.symlink("/etc/passwd", seed / "marketplace" / "plugins" / "governance" / "hooks" / "x.sh")


def _symlinked_plugin(seed: Path) -> None:
    target = seed.parent / "elsewhere"
    shutil.copytree(seed / "marketplace" / "plugins" / "validation-gate", target)
    shutil.rmtree(seed / "marketplace" / "plugins" / "validation-gate")
    os.symlink(target, seed / "marketplace" / "plugins" / "validation-gate")


def _changed(seed: Path) -> None:
    path = seed / "marketplace" / "plugins" / "conductor-dev" / "hooks" / "run.sh"
    path.write_text("#!/bin/sh\nexit 1\n")


def _added(seed: Path) -> None:
    write(seed / "marketplace" / "plugins" / "conductor-dev" / "hooks" / "more.sh", "#!/bin/sh\n")


def _mode_changed(seed: Path) -> None:
    (seed / "marketplace" / "plugins" / "conductor-dev" / "README.md").chmod(0o755)


def _odd_mode(seed: Path) -> None:
    (seed / "marketplace" / "plugins" / "conductor-dev" / "README.md").chmod(0o600)
    reseal(seed)


def _top_level_extra(seed: Path) -> None:
    write(seed / "notes.txt", "x\n")
    reseal(seed)


def _manifest_version(seed: Path) -> None:
    manifest = json.loads((seed / "manifest.json").read_text())
    manifest["plugins"][0]["version"] = "0.2.9"
    (seed / "manifest.json").write_text(json.dumps(manifest))


def _hardlinked(seed: Path) -> None:
    os.link(seed / "marketplace" / "LICENSE", seed / "marketplace" / "plugins" / "governance" / "L")
    reseal(seed)


SEED_BREAKS = {
    "wrong-version": (_version, "seeded governance: .claude-plugin/plugin.json has version '0.3.5'"),
    "extra-plugin": (_extra_plugin, "plugins directory holds"),
    "extra-catalogue-entry": (_extra_entry, "the seed catalogue lists"),
    "missing-plugin": (_missing_plugin, "plugins directory holds"),
    "missing-catalogue-entry": (_missing_entry, "the seed catalogue lists"),
    "source-elsewhere": (_source_elsewhere, "the seed catalogue lists"),
    "group-writable-file": (_group_writable, "README.md is writable by group or others"),
    "world-writable-file": (_world_writable, "run.sh is writable by group or others"),
    "writable-directory": (_writable_dir, "hooks is writable by group or others"),
    "symlink-escaping": (_symlink_escaping, "x.sh is a symbolic link \\(to '/etc/passwd'\\)"),
    "symlinked-plugin": (_symlinked_plugin, "validation-gate is a symbolic link"),
    "changed-file": (_changed, "changed \\['marketplace/plugins/conductor-dev/hooks/run.sh'\\]"),
    "added-file": (_added, "extra \\['marketplace/plugins/conductor-dev/hooks/more.sh'\\]"),
    "mode-changed": (_mode_changed, "changed \\['marketplace/plugins/conductor-dev/README.md'\\]"),
    "odd-mode": (_odd_mode, "README.md has mode 0600"),
    "top-level-extra": (_top_level_extra, "not exactly manifest.json and marketplace"),
    "manifest-version": (_manifest_version, "the seed manifest's plugins are not the plan's"),
    "hard-link": (_hardlinked, "has 2 hard links"),
}


@pytest.mark.parametrize("case", sorted(SEED_BREAKS))
def test_verify_refuses_a_seed_that_is_not_the_plan(seed, case):
    change, needle = SEED_BREAKS[case]
    change(seed)
    with pytest.raises(sm.SeedError, match=needle):
        sm.verify(seed, plan(), owner=os.getuid())


def test_verify_refuses_files_another_user_owns(seed):
    """Run as anyone but the owner verify is told to expect (root in the image), every entry is
    refused: a seed the terminal's user owns is a seed it can change."""
    with pytest.raises(sm.SeedError, match=f"is owned by uid {os.getuid()}, not {os.getuid() + 1}"):
        sm.verify(seed, plan(), owner=os.getuid() + 1)


def test_verify_refuses_a_plan_the_seed_was_not_built_for(seed):
    other = copy.deepcopy(plan())
    other["plugins"][3].update(version="0.3.9", tag="governance--v0.3.9", commit="1" * 40)
    with pytest.raises(sm.SeedError, match="the seed manifest's plugins are not the plan's"):
        sm.verify(seed, other, owner=os.getuid())


def test_verify_refuses_a_seed_that_is_a_link(seed, tmp_path):
    os.symlink(seed, tmp_path / "link")
    with pytest.raises(sm.SeedError, match="is not a directory"):
        sm.verify(tmp_path / "link", plan(), owner=os.getuid())


# --- the command line ----------------------------------------------------------------------


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args], capture_output=True,
                          text=True, timeout=120, cwd=REPO_ROOT)


def test_the_command_line_builds_verifies_and_refuses(staged, tmp_path):
    dest = tmp_path / "claude-seed"
    proc = cli("build", str(staged), str(dest), str(PLAN_FILE))
    assert proc.returncode == 0, proc.stderr
    assert "with 7 plugins" in proc.stdout
    proc = cli("verify", str(dest), str(PLAN_FILE), "--owner", str(os.getuid()))
    assert proc.returncode == 0, proc.stderr
    assert "bulletproof-orchestrator 0.3.0" in proc.stdout
    assert "bulletproof-compliance 0.5.0" in proc.stdout
    proc = cli("verify", str(dest), str(PLAN_FILE))  # owner 0: refused here, not root's
    assert proc.returncode == 1 and "refused:" in proc.stderr, proc.stderr
    proc = cli("build", str(staged), str(dest), str(PLAN_FILE))
    assert proc.returncode == 2 and "already exists" in proc.stderr
    bad = tmp_path / "plan.json"
    bad.write_text("{}")
    proc = cli("verify", str(dest), str(bad))
    assert proc.returncode == 2 and "malformed" in proc.stderr
    proc = cli("build")
    assert proc.returncode == 2
