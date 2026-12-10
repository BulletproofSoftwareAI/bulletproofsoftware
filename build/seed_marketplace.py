#!/usr/bin/env python3
"""Build and check the workspace image's Claude Code plugin seed (Task 4.2, M4 slice S5).

Usage:
  seed_marketplace.py plan [--lock FILE]
      Print the seed plan derived from components.lock: the marketplace's commit and, for each
      plugin of PLUGIN_COMPONENTS, its plugin name and version (from its release tag
      "<name>--v<X.Y.Z>"; for a plugin of SUBDIR_PLUGINS, which lives in a directory of its
      product's repository, the name is the table's, the version the product's tag
      "v<X.Y.Z>[.devN]" in plugin.json's spelling "<X.Y.Z>[-dev.N]", and "subdir" names the
      directory), repository, tag and commit. The committed copy is
      build/components/claude-seed.json; tests/unit/test_seed_marketplace.py keeps it equal to
      this output. Regenerate it after a lock change:
        python3 build/seed_marketplace.py plan > build/components/claude-seed.json

  seed_marketplace.py build SRC DEST PLAN
      In the image's builder stage. SRC holds the components build/stage_component.py staged
      (SRC/<component>/COMMIT and the paths of build/components/<component>.files). Refuses
      unless every staged COMMIT is the plan's; every plugin's .claude-plugin/plugin.json (and
      its root plugin.json, where one exists; both under the plan's "subdir", where it names
      one) names the plan's plugin and version; and the
      marketplace's own catalogue (.claude-plugin/marketplace.json at its locked commit) is
      named "bulletproof" and lists exactly the plan's plugins, each as a github source whose
      repo, ref and sha are the lock's (a plugin with a "subdir": a git-subdir source whose url
      is the lock's repository, whose path is the subdir and whose ref and sha are the lock's).
      A catalogue that disagrees with the lock is refused, never rewritten. Then it writes DEST
      (absent before):
        DEST/marketplace/.claude-plugin/marketplace.json  the seed catalogue: the same names and
            descriptions, each source the relative path "./plugins/<name>" and each version the
            plan's (Anthropic's marketplace reference: a relative source must start with "./"
            and resolves from the marketplace root, so the plugins live inside it);
        DEST/marketplace/plugins/<name>/                  each plugin's staged files (for a
            plugin with a "subdir", the files under it, as Claude Code loads a git-subdir
            source);
        DEST/marketplace/LICENSE                          the marketplace's other staged files;
        DEST/manifest.json                                what the seed holds: the plan's
            entries and every file's SHA-256 and mode.
      Directories are 0755 and files 0644, or 0755 where the staged file is executable. A
      symbolic link, a special file or a hard link anywhere in a staged tree is refused.

  seed_marketplace.py verify DEST PLAN [--owner UID]
      In the image's final stage (the owner is root, 0, unless given). Refuses unless DEST is
      exactly what build writes for PLAN: every entry a directory (0755) or a regular file
      (0644 or 0755) with one link, owned by UID, none writable by group or others, no symbolic
      link or special file, the files exactly the manifest's with its SHA-256 and mode, the seed
      catalogue naming exactly the plan's plugins at their versions, and each plugin's
      manifest at its version. So nothing in the seed is writable by the terminal's user (bp,
      uid 7400), and nothing in it points outside it.

Exit codes: 0 done; 1 refused (the content disagrees with the plan, or the seed is not what it
must be); 2 usage, an unreadable file or a malformed plan or lock.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fetch_components as fc  # noqa: E402

PLAN_SCHEMA = "bp-claude-seed-plan/1"
SEED_SCHEMA = "bp-claude-seed/1"
MARKETPLACE_COMPONENT = "marketplace"
MARKETPLACE_NAME = "bulletproof"
# The plugins the seed carries: the six release-one plugins (docs/plan.md, Task 4.2), then
# compliance's (the owner's ruling of 2026-11-29, "Teach seed builder": the seed carries every
# plugin the locked marketplace catalogue lists, and marketplace 468e199 lists seven). In
# install order: conductor-dev depends on conductor-kernel (its plugin.json "dependencies"), so
# the kernel comes first; compliance's plugin declares no dependency. The marketplace's own
# catalogue must list exactly these (check_upstream_catalogue), so a plugin added there and not
# here, or the reverse, is refused, never guessed.
PLUGIN_COMPONENTS = ("conductor-kernel", "conductor-dev", "context-guard", "governance",
                     "orchestrator", "validation-gate", "compliance")
# Plugins that live in a directory of their product's repository and are released with the
# product's own tag, "v<X.Y.Z>" or "v<X.Y.Z>.dev<N>" (PEP 440), not "<plugin>--v<X.Y.Z>". The
# marketplace lists them as git-subdir sources (bulletproof-marketplace scripts/check-release.py
# accepts that tag and plugin.json's semver spelling of it, "<X.Y.Z>-dev.<N>"). Component:
# (plugin name, directory in the repository).
SUBDIR_PLUGINS = {"compliance": ("bulletproof-compliance", "plugin")}
TAG_RE = re.compile(r"^(?P<name>[a-z0-9][a-z0-9-]*)--v(?P<version>(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
                    r"\.(0|[1-9][0-9]*))$")
REPO_TAG_RE = re.compile(r"^v(?P<release>(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))"
                         r"(\.dev(?P<dev>0|[1-9][0-9]*))?$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
# Keys a catalogue entry may carry. Anything else (hooks, mcpServers, strict, commands, ...)
# would let the catalogue add components the plugin itself does not declare: refused.
ENTRY_KEYS = frozenset({"name", "description", "source", "version"})
SOURCE_KEYS = frozenset({"source", "repo", "ref", "sha"})
CATALOGUE = Path(".claude-plugin") / "marketplace.json"
PLUGIN_MANIFEST = Path(".claude-plugin") / "plugin.json"
MANIFEST = "manifest.json"
# 0755, 0644 and 0755 for an executable: the image's root-owned plugin seed, which the
# workspace's unprivileged user reads and must not change
# (tests/unit/test_shared_file_modes.py pins all three).
DIR_MODE = stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
FILE_MODE = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH
EXEC_MODE = DIR_MODE
FILE_MODES = (FILE_MODE, EXEC_MODE)
MAX_JSON_BYTES = 16 * 1024 * 1024


class UsageError(Exception):
    """A usage error, an unreadable file or a malformed plan or lock (exit 2)."""


class SeedError(Exception):
    """The content disagrees with the plan, or the seed is not what it must be (exit 1)."""


# --- the plan ------------------------------------------------------------------------------


def plugin_identity(component: str, tag: object) -> tuple[str, str] | None:
    """The plugin name and version a release tag stands for, or None when the tag is not a
    plugin release tag: "<name>--v<X.Y.Z>", or for a plugin of SUBDIR_PLUGINS its product's
    "v<X.Y.Z>[.dev<N>]", whose version plugin.json spells "<X.Y.Z>[-dev.<N>]"."""
    if component in SUBDIR_PLUGINS:
        m = REPO_TAG_RE.match(tag) if isinstance(tag, str) else None
        if not m:
            return None
        version = m["release"] + (f"-dev.{m['dev']}" if m["dev"] is not None else "")
        return SUBDIR_PLUGINS[component][0], version
    m = TAG_RE.match(tag) if isinstance(tag, str) else None
    return (m["name"], m["version"]) if m else None


def plan_from_lock(lock: Path) -> dict:
    """The seed plan: what components.lock pins for the marketplace and the plugins."""
    try:
        comps = fc.load_lock(lock, lock.resolve().parent)
    except fc.LockError as exc:
        raise UsageError(str(exc)) from None
    for name in (MARKETPLACE_COMPONENT, *PLUGIN_COMPONENTS):
        if name not in comps:
            raise UsageError(f"components.lock has no [components.{name}]")
        if "workspace" not in comps[name].containers:
            raise UsageError(f"components.lock does not put {name} in the workspace image")
    market = comps[MARKETPLACE_COMPONENT]
    plugins = []
    for name in PLUGIN_COMPONENTS:
        comp = comps[name]
        ident = plugin_identity(name, comp.tag)
        if not ident:
            form = "'v<X.Y.Z>[.dev<N>]'" if name in SUBDIR_PLUGINS else "'<plugin>--v<X.Y.Z>'"
            raise UsageError(f"{name}: the plugin is not locked to a release tag {form} "
                             f"(got {comp.label})")
        entry = {"component": name, "name": ident[0], "version": ident[1], "repo": comp.repo,
                 "tag": comp.tag, "commit": comp.commit}
        if name in SUBDIR_PLUGINS:
            entry["subdir"] = SUBDIR_PLUGINS[name][1]
        plugins.append(entry)
    if len({p["name"] for p in plugins}) != len(plugins):
        raise UsageError("two plugins have the same name")
    entry = {"component": MARKETPLACE_COMPONENT, "name": MARKETPLACE_NAME, "repo": market.repo,
             "commit": market.commit}
    entry["tag" if market.tag else "branch"] = market.tag or market.branch
    return {"schema": PLAN_SCHEMA, "marketplace": entry, "plugins": plugins}


def render_plan(plan: dict) -> str:
    return json.dumps(plan, indent=2, sort_keys=True) + "\n"


def read_json(path: Path, what: str) -> object:
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise SeedError(f"{what}: cannot read {path}: {exc.strerror}") from None
    if not stat.S_ISREG(st.st_mode):
        raise SeedError(f"{what}: {path} is not a regular file")
    if st.st_size > MAX_JSON_BYTES:
        raise SeedError(f"{what}: {path} is larger than {MAX_JSON_BYTES} bytes")
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SeedError(f"{what}: {path} is not JSON: {exc}") from None


def load_plan(path: Path) -> dict:
    try:
        plan = read_json(path, "the plan")
    except SeedError as exc:
        raise UsageError(str(exc)) from None
    try:
        check_plan(plan)
    except ValueError as exc:
        raise UsageError(f"the plan {path} is malformed: {exc}") from None
    return plan


def check_plan(plan: object) -> None:
    if not isinstance(plan, dict) or set(plan) != {"schema", "marketplace", "plugins"}:
        raise ValueError("keys must be schema, marketplace, plugins")
    if plan["schema"] != PLAN_SCHEMA:
        raise ValueError(f"schema must be {PLAN_SCHEMA}")
    market = plan["marketplace"]
    if not isinstance(market, dict) or market.get("component") != MARKETPLACE_COMPONENT \
            or market.get("name") != MARKETPLACE_NAME \
            or not COMMIT_RE.match(str(market.get("commit", ""))):
        raise ValueError("the marketplace entry is malformed")
    plugins = plan["plugins"]
    if not isinstance(plugins, list) or [p.get("component") if isinstance(p, dict) else None
                                         for p in plugins] != list(PLUGIN_COMPONENTS):
        raise ValueError(f"the plugins must be exactly {', '.join(PLUGIN_COMPONENTS)}, in order")
    base = {"component", "name", "version", "repo", "tag", "commit"}
    for p in plugins:
        subdir = p["component"] in SUBDIR_PLUGINS
        keys = base | {"subdir"} if subdir else base
        if set(p) != keys:
            raise ValueError(f"{p.get('component')}: keys must be {sorted(keys)}")
        if subdir and p["subdir"] != SUBDIR_PLUGINS[p["component"]][1]:
            raise ValueError(f"{p['component']}: subdir must be "
                             f"{SUBDIR_PLUGINS[p['component']][1]!r}")
        if plugin_identity(p["component"], p["tag"]) != (p["name"], p["version"]):
            raise ValueError(f"{p['component']}: name and version must be the tag's")
        if not COMMIT_RE.match(str(p["commit"])):
            raise ValueError(f"{p['component']}: commit must be 40 lowercase hex characters")
    if len({p["name"] for p in plugins}) != len(plugins):
        raise ValueError("two plugins have the same name")


# --- checks shared by build and verify -----------------------------------------------------


def check_plugin_manifest(root: Path, plugin: dict, where: str) -> None:
    """The plugin's manifest, .claude-plugin/plugin.json (the one Claude Code reads, and the
    first source of the version it computes), names the plan's plugin at the plan's version.
    A root plugin.json is not Claude Code's manifest (conductor-dev's says so and carries no
    version) and is not checked."""
    rel = PLUGIN_MANIFEST
    data = read_json(root / rel, f"{where} {plugin['name']}")
    if not isinstance(data, dict):
        raise SeedError(f"{where} {plugin['name']}: {rel} is not a JSON object")
    if data.get("name") != plugin["name"]:
        raise SeedError(f"{where} {plugin['name']}: {rel} names {data.get('name')!r}, "
                        f"the lock's tag {plugin['tag']} names {plugin['name']!r}")
    if data.get("version") != plugin["version"]:
        raise SeedError(f"{where} {plugin['name']}: {rel} has version "
                        f"{data.get('version')!r}, the lock's tag {plugin['tag']} is "
                        f"version {plugin['version']}")


def upstream_source(plugin: dict) -> dict:
    """The source the marketplace's catalogue must give the plugin: the lock's repository, tag
    and commit, as a github source, or for a plugin with a "subdir" as a git-subdir source of
    that directory of the repository."""
    if "subdir" in plugin:
        return {"source": "git-subdir", "url": f"https://github.com/{plugin['repo']}.git",
                "path": plugin["subdir"], "ref": plugin["tag"], "sha": plugin["commit"]}
    return {"source": "github", "repo": plugin["repo"], "ref": plugin["tag"],
            "sha": plugin["commit"]}


def check_upstream_catalogue(catalogue: object, plan: dict) -> None:
    """The marketplace's own catalogue at its locked commit names exactly the plan's plugins,
    each pinned to the lock's repository, tag and commit."""
    if not isinstance(catalogue, dict):
        raise SeedError("the marketplace catalogue is not a JSON object")
    if catalogue.get("name") != MARKETPLACE_NAME:
        raise SeedError(f"the marketplace catalogue is named {catalogue.get('name')!r}, "
                        f"not {MARKETPLACE_NAME!r}")
    entries = catalogue.get("plugins")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise SeedError("the marketplace catalogue's plugins are not a list of objects")
    names = [e.get("name") for e in entries]
    want = [p["name"] for p in plan["plugins"]]
    if len(set(names)) != len(names):
        raise SeedError(f"the marketplace catalogue lists a plugin twice: {names}")
    extra, missing = sorted(set(names) - set(want), key=str), sorted(set(want) - set(names))
    if extra or missing:
        raise SeedError("the marketplace catalogue does not list exactly the locked plugins: "
                        f"extra {extra}, missing {missing}")
    by_name = {e["name"]: e for e in entries}
    for p in plan["plugins"]:
        e = by_name[p["name"]]
        if set(e) - ENTRY_KEYS:
            raise SeedError(f"the marketplace catalogue's {p['name']} entry has keys the seed "
                            f"does not allow: {sorted(set(e) - ENTRY_KEYS)}")
        src = e.get("source")
        want_src = upstream_source(p)
        if not isinstance(src, dict) or src != want_src:
            raise SeedError(f"the marketplace catalogue pins {p['name']} to {src!r}; "
                            f"components.lock pins {want_src!r}")
        if "version" in e and e["version"] != p["version"]:
            raise SeedError(f"the marketplace catalogue gives {p['name']} version "
                            f"{e['version']!r}, the lock's tag is {p['version']}")
        if not isinstance(e.get("description", ""), str):
            raise SeedError(f"the marketplace catalogue's {p['name']} description is not text")


def seed_catalogue(upstream: dict, plan: dict) -> dict:
    by_name = {e["name"]: e for e in upstream["plugins"]}
    out = {"name": MARKETPLACE_NAME, "plugins": [
        {"name": p["name"], "description": by_name[p["name"]].get("description", ""),
         "version": p["version"], "source": f"./plugins/{p['name']}"}
        for p in plan["plugins"]]}
    for key in ("description", "owner"):
        if key in upstream:
            out[key] = upstream[key]
    return out


def check_seed_catalogue(catalogue: object, plan: dict) -> None:
    if not isinstance(catalogue, dict) or catalogue.get("name") != MARKETPLACE_NAME:
        raise SeedError(f"the seed catalogue is not named {MARKETPLACE_NAME!r}")
    if set(catalogue) - {"name", "description", "owner", "plugins"}:
        raise SeedError(f"the seed catalogue has unexpected keys: "
                        f"{sorted(set(catalogue) - {'name', 'description', 'owner', 'plugins'})}")
    entries = catalogue.get("plugins")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise SeedError("the seed catalogue's plugins are not a list of objects")
    got = [(e.get("name"), e.get("version"), e.get("source")) for e in entries]
    want = [(p["name"], p["version"], f"./plugins/{p['name']}") for p in plan["plugins"]]
    if got != want:
        raise SeedError(f"the seed catalogue lists {got}, the plan {want}")
    for e in entries:
        if set(e) - ENTRY_KEYS:
            raise SeedError(f"the seed catalogue's {e['name']} entry has unexpected keys: "
                            f"{sorted(set(e) - ENTRY_KEYS)}")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def staged_files(root: Path, where: str) -> list[Path]:
    """Every regular file under root, relative; a link, a special file or a hard link is
    refused (a link could put a file from outside the tree into the seed)."""
    out = []
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs + files):
            p = Path(dirpath) / name
            st = os.lstat(p)
            rel = p.relative_to(root)
            if stat.S_ISLNK(st.st_mode):
                raise SeedError(f"{where}: {rel} is a symbolic link (to {os.readlink(p)!r})")
            if stat.S_ISDIR(st.st_mode):
                continue
            if not stat.S_ISREG(st.st_mode):
                raise SeedError(f"{where}: {rel} is not a regular file or a directory")
            if st.st_nlink != 1:
                raise SeedError(f"{where}: {rel} has {st.st_nlink} hard links")
            out.append(rel)
    return sorted(out)


# --- build ---------------------------------------------------------------------------------


def staged_root(src: Path, entry: dict) -> Path:
    root = src / entry["component"]
    if os.path.islink(root) or not root.is_dir():
        raise SeedError(f"{entry['component']} is not staged under {src} (run: python3 "
                        f"build/stage_component.py {entry['component']})")
    commit_file = root / "COMMIT"
    if os.path.islink(commit_file) or not commit_file.is_file():
        raise SeedError(f"{entry['component']}: {commit_file} is missing")
    got = commit_file.read_text(encoding="utf-8").strip()
    if got != entry["commit"]:
        raise SeedError(f"{entry['component']}: staged commit {got} is not the lock's "
                        f"{entry['commit']}; re-run build/stage_component.py "
                        f"{entry['component']}")
    return root


def plugin_root(staged: Path, plugin: dict) -> Path:
    """The plugin's own tree in its staged component: the component's root, or the plan's
    "subdir" of it, which must be a real directory (no link anywhere on the way)."""
    if "subdir" not in plugin:
        return staged
    root = staged
    for part in Path(plugin["subdir"]).parts:
        root = root / part
        if os.path.islink(root) or not root.is_dir():
            raise SeedError(f"{plugin['component']}: {plugin['subdir']} is not a directory of "
                            f"the staged component (build/components/{plugin['component']}.files "
                            f"must list it)")
    return root


def copy_tree(src: Path, dest: Path, files: list[Path], skip: set[Path]) -> None:
    for rel in files:
        if rel in skip:
            continue
        target = dest / rel
        for parent in reversed(target.relative_to(dest).parents):
            d = dest / parent
            if not d.exists():
                d.mkdir()
                os.chmod(d, DIR_MODE)
        mode = EXEC_MODE if os.lstat(src / rel).st_mode & 0o111 else FILE_MODE
        with open(src / rel, "rb") as fin, open(target, "xb") as fout:
            shutil.copyfileobj(fin, fout)
        os.chmod(target, mode)


def build(src: Path, dest: Path, plan: dict) -> dict:
    if os.path.lexists(dest):
        raise UsageError(f"{dest} already exists")
    market_root = staged_root(src, plan["marketplace"])
    upstream = read_json(market_root / CATALOGUE, "the marketplace catalogue")
    check_upstream_catalogue(upstream, plan)
    market_files = staged_files(market_root, "the marketplace")
    plugin_files = {}
    for p in plan["plugins"]:
        root = plugin_root(staged_root(src, p), p)
        where = f"{p['component']}/{p['subdir']}" if "subdir" in p else p["component"]
        plugin_files[p["name"]] = (root, staged_files(root, where))
        check_plugin_manifest(root, p, "staged")

    tmp = dest.parent / f".{dest.name}.tmp"
    if os.path.lexists(tmp):
        shutil.rmtree(tmp)
    try:
        tmp.mkdir()
        os.chmod(tmp, DIR_MODE)
        market = tmp / "marketplace"
        market.mkdir()
        os.chmod(market, DIR_MODE)
        copy_tree(market_root, market, market_files, {Path("COMMIT"), CATALOGUE})
        (market / ".claude-plugin").mkdir(exist_ok=True)
        os.chmod(market / ".claude-plugin", DIR_MODE)
        with open(market / CATALOGUE, "x", encoding="utf-8") as f:
            f.write(json.dumps(seed_catalogue(upstream, plan), indent=2) + "\n")
        os.chmod(market / CATALOGUE, FILE_MODE)
        (market / "plugins").mkdir()
        os.chmod(market / "plugins", DIR_MODE)
        for p in plan["plugins"]:
            root, files = plugin_files[p["name"]]
            target = market / "plugins" / p["name"]
            target.mkdir()
            os.chmod(target, DIR_MODE)
            copy_tree(root, target, files, {Path("COMMIT")})
        manifest = {
            "schema": SEED_SCHEMA,
            "marketplace": {"name": MARKETPLACE_NAME, "path": "marketplace",
                            "commit": plan["marketplace"]["commit"]},
            "plugins": [{"name": p["name"], "version": p["version"], "component": p["component"],
                         "tag": p["tag"], "commit": p["commit"],
                         "path": f"marketplace/plugins/{p['name']}"} for p in plan["plugins"]],
            "files": {str(rel): {"sha256": sha256(tmp / rel),
                                 "mode": f"{stat.S_IMODE(os.lstat(tmp / rel).st_mode):04o}"}
                      for rel in staged_files(tmp, "the seed")},
        }
        with open(tmp / MANIFEST, "x", encoding="utf-8") as f:
            f.write(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
        os.chmod(tmp / MANIFEST, FILE_MODE)
        tmp.rename(dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return manifest


# --- verify --------------------------------------------------------------------------------


def verify(dest: Path, plan: dict, owner: int = 0) -> dict:
    st = os.lstat(dest)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise SeedError(f"{dest} is not a directory")
    bad: list[str] = []
    files: dict[str, tuple[int, Path]] = {}
    for dirpath, dirs, names in os.walk(dest, followlinks=False):
        here = Path(dirpath)
        entries = [here] if here == dest else []
        entries += [here / n for n in dirs + names]
        for p in entries:
            pst = os.lstat(p)
            rel = "." if p == dest else str(p.relative_to(dest))
            mode = stat.S_IMODE(pst.st_mode)
            if stat.S_ISLNK(pst.st_mode):
                bad.append(f"{rel} is a symbolic link (to {os.readlink(p)!r})")
                continue
            if pst.st_uid != owner:
                bad.append(f"{rel} is owned by uid {pst.st_uid}, not {owner}")
            if mode & 0o022:
                bad.append(f"{rel} is writable by group or others (mode {mode:04o})")
            if stat.S_ISDIR(pst.st_mode):
                if mode != DIR_MODE:
                    bad.append(f"{rel} is a directory with mode {mode:04o}, not 0755")
            elif stat.S_ISREG(pst.st_mode):
                if mode not in FILE_MODES:
                    bad.append(f"{rel} has mode {mode:04o}, not 0644 or 0755")
                if pst.st_nlink != 1:
                    bad.append(f"{rel} has {pst.st_nlink} hard links")
                files[rel] = (mode, p)
            else:
                bad.append(f"{rel} is not a regular file or a directory")
    if bad:
        raise SeedError("the seed is not root's and read-only: " + "; ".join(bad[:20])
                        + (f"; and {len(bad) - 20} more" if len(bad) > 20 else ""))

    manifest = read_json(dest / MANIFEST, "the seed manifest")
    if not isinstance(manifest, dict) or manifest.get("schema") != SEED_SCHEMA:
        raise SeedError(f"the seed manifest's schema is not {SEED_SCHEMA}")
    want_plugins = [{"name": p["name"], "version": p["version"], "component": p["component"],
                     "tag": p["tag"], "commit": p["commit"],
                     "path": f"marketplace/plugins/{p['name']}"} for p in plan["plugins"]]
    if manifest.get("plugins") != want_plugins:
        raise SeedError("the seed manifest's plugins are not the plan's")
    if manifest.get("marketplace") != {"name": MARKETPLACE_NAME, "path": "marketplace",
                                       "commit": plan["marketplace"]["commit"]}:
        raise SeedError("the seed manifest's marketplace is not the plan's")
    listed = manifest.get("files")
    if not isinstance(listed, dict):
        raise SeedError("the seed manifest has no file list")
    present = set(files) - {MANIFEST}
    extra, missing = sorted(present - set(listed)), sorted(set(listed) - present)
    if extra or missing:
        raise SeedError(f"the seed differs from its manifest: extra {extra[:10]}, "
                        f"missing {missing[:10]}")
    changed = [rel for rel in sorted(present)
               if listed[rel] != {"sha256": sha256(files[rel][1]),
                                  "mode": f"{files[rel][0]:04o}"}]
    if changed:
        raise SeedError(f"the seed differs from its manifest: changed {changed[:10]}")

    top = sorted(os.listdir(dest))
    if top != sorted([MANIFEST, "marketplace"]):
        raise SeedError(f"the seed holds {top}, not exactly {MANIFEST} and marketplace")
    plugins_dir = dest / "marketplace" / "plugins"
    names = sorted(os.listdir(plugins_dir)) if plugins_dir.is_dir() else []
    if names != sorted(p["name"] for p in plan["plugins"]):
        raise SeedError(f"the seed's plugins directory holds {names}, not exactly the plan's")
    check_seed_catalogue(read_json(dest / "marketplace" / CATALOGUE, "the seed catalogue"), plan)
    for p in plan["plugins"]:
        check_plugin_manifest(plugins_dir / p["name"], p, "seeded")
    return manifest


# --- CLI -----------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_plan = sub.add_parser("plan", allow_abbrev=False)
    p_plan.add_argument("--lock", type=Path, default=HERE.parent / "components.lock")
    p_build = sub.add_parser("build", allow_abbrev=False)
    p_build.add_argument("src", type=Path)
    p_build.add_argument("dest", type=Path)
    p_build.add_argument("plan", type=Path)
    p_verify = sub.add_parser("verify", allow_abbrev=False)
    p_verify.add_argument("dest", type=Path)
    p_verify.add_argument("plan", type=Path)
    p_verify.add_argument("--owner", type=int, default=0)
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    try:
        if args.cmd == "plan":
            sys.stdout.write(render_plan(plan_from_lock(args.lock)))
            return 0
        plan = load_plan(args.plan)
        if args.cmd == "build":
            manifest = build(args.src, args.dest, plan)
            print(f"seed_marketplace: {MARKETPLACE_NAME} at {plan['marketplace']['commit'][:12]} "
                  f"with {len(manifest['plugins'])} plugins and {len(manifest['files'])} files "
                  f"into {args.dest}")
        else:
            manifest = verify(args.dest, plan, args.owner)
            print(f"seed_marketplace: {args.dest} holds {MARKETPLACE_NAME} with "
                  + ", ".join(f"{p['name']} {p['version']}" for p in manifest["plugins"])
                  + f"; {len(manifest['files'])} files, all owned by uid {args.owner}, "
                  "none writable by group or others")
        return 0
    except UsageError as exc:
        print(f"seed_marketplace: error: {exc}", file=sys.stderr)
        return 2
    except SeedError as exc:
        print(f"seed_marketplace: refused: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"seed_marketplace: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
