"""The plugin seed's and governance venv's build inputs (Task 4.2, M4 slice S5), offline.

- each of the eight components (the marketplace and the seven plugins) has a file list that
  build/stage_component.py reads, holding the plugin as Claude Code loads it and none of the
  repository's tests, media, CI or development files (compliance's holds its plugin directory
  beside the package bpcd is built from);
- images/workspace/Dockerfile builds the seed and the venv in a builder stage ("plugins") from
  the staged components, pins governance's commit to components.lock and to the seed plan,
  copies only the finished trees into the final stage and checks them there (owner, modes,
  links, checksums, the venv's imports, no pip), before the image-wide ownership check;
- governance's venv lock pins every package by version and SHA-256, is exactly the
  component's own 21 pins (no override), and its wheel record proves the 14-day cooldown;
- build/components/governance.sh refuses a foreign staging and is clean under shellcheck.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.dont_write_bytecode = True
sys.path.insert(0, str(BUILD))
import check_component_pins as ccp  # noqa: E402
import fetch_components as fc  # noqa: E402
import lock_pypi as lp  # noqa: E402
import seed_marketplace as sm  # noqa: E402
import stage_component as sc  # noqa: E402

DOCKERFILE = REPO_ROOT / "images" / "workspace" / "Dockerfile"
REQS = BUILD / "components" / "governance.requirements.txt"
RECORD = BUILD / "components" / "governance.wheels.json"
OVERRIDES = BUILD / "components" / "governance.overrides"
SCRIPT = BUILD / "components" / "governance.sh"
PLAN = BUILD / "components" / "claude-seed.json"
SEED_COMPONENTS = ("marketplace", "conductor-kernel", "conductor-dev", "context-guard",
                   "governance", "orchestrator", "validation-gate", "compliance")
# governance's requirements.txt at governance--v0.6.1 (3bd79a47; v0.4.1's, v0.4.0's, v0.3.16's, v0.3.15's, v0.3.14's and v0.3.13's, unchanged: v0.3.6's but portalocker 4.4.2),
# pip-compile's hash-pinned
# output: these are its 21 pins (httpx with the http2 extra).
COMPONENT_PINS = {
    "annotated-types": "0.8.0", "anyio": "4.14.2", "certifi": "2026.10.18", "grpcio": "1.83.0",
    "h11": "0.16.0", "h2": "4.4.1", "hpack": "4.2.0", "httpcore": "1.0.9", "httpx": "0.28.1",
    "hyperframe": "6.1.0", "idna": "3.18", "numpy": "2.4.6", "portalocker": "4.4.2",
    "protobuf": "7.35.1", "pydantic": "2.13.4", "pydantic-core": "2.46.4", "pyyaml": "6.0.3",
    "qdrant-client": "1.20.0", "typing-extensions": "4.16.0", "typing-inspection": "0.4.2",
    "urllib3": "2.8.0",
}


def text() -> str:
    return DOCKERFILE.read_text()


def stages() -> list[list[tuple[str, str]]]:
    joined = re.sub(r"\\\n", " ", text())
    out: list[list[tuple[str, str]]] = []
    for line in joined.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        if word.upper() == "FROM":
            out.append([])
        out[-1].append((word.upper(), rest.strip()))
    return out


# --- the file lists ------------------------------------------------------------------------


def test_every_seed_component_has_a_file_list_of_runtime_paths_only():
    for name in SEED_COMPONENTS:
        paths = sc.read_file_list(BUILD / "components" / f"{name}.files")
        assert len(paths) == len(set(paths)), name
        for p in paths:
            first = Path(p).parts[0]
            assert first not in ("tests", "media", ".github", ".git", "launchd"), (name, p)
            assert not p.startswith("docs/media"), (name, p)
            assert Path(p).name not in ("conftest.py", "CONTRIBUTING.md", ".gitignore",
                                        ".gitleaks.toml", "requirements-dev.txt",
                                        "requirements-dev.in", ".env.example"), (name, p)
        if name == "marketplace":
            # The catalogue and the licence: not the README's GitHub install instructions.
            assert paths == [".claude-plugin/marketplace.json", "LICENSE"]
        elif name in sm.SUBDIR_PLUGINS:
            # The plugin's directory, whole (as a git-subdir source installs it), and the licence.
            assert sm.SUBDIR_PLUGINS[name][1] in paths and "LICENSE" in paths, name
        else:
            assert ".claude-plugin" in paths and "LICENSE" in paths, name
    assert "requirements.txt" in sc.read_file_list(BUILD / "components" / "governance.files")
    assert ".mcp.json" in sc.read_file_list(BUILD / "components" / "context-guard.files")


def test_a_plugins_list_names_what_it_leaves_out_and_a_file_in_neither_is_refused(tmp_path):
    # conductor-kernel 0.2.16 added gates.yaml, its list did not, and the code gates could not
    # run in the image. With a "!" line, a list is complete or the build stops.
    for name in SEED_COMPONENTS:
        if name != "marketplace" and name not in sm.SUBDIR_PLUGINS:
            assert sc.read_left_out(BUILD / "components" / f"{name}.files"), name
    assert "gates.yaml" in sc.read_file_list(BUILD / "components" / "conductor-kernel.files")

    listing = tmp_path / "x.files"
    listing.write_text("# comment\nhooks\nplugin.json\n!tests\n!docs/media\n")
    paths, left_out = sc.read_file_list(listing), sc.read_left_out(listing)
    assert (paths, left_out) == (["hooks", "plugin.json"], ["tests", "docs/media"])
    src = tmp_path / "src"
    for rel in ("hooks/a/b.sh", "plugin.json", "tests/t.py", "docs/media/x.png", ".git/config"):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("x")
    sc.refuse_unaccounted(src, paths, left_out)
    for rel in ("gates.yaml", "docs/NEW.md", "hooks2/c.sh"):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("x")
    with pytest.raises(fc.ResolveError, match=r": docs/NEW\.md, gates\.yaml, hooks2/c\.sh$"):
        sc.refuse_unaccounted(src, paths, left_out)
    for bad in ("hooks/a", "hooks", "hooks/a/b.sh"):
        with pytest.raises(fc.LockError, match=f"both exports and leaves out: {bad}$"):
            sc.refuse_unaccounted(src, paths, [*left_out, bad])
    with pytest.raises(fc.LockError, match="does not have: gone.md$"):
        sc.refuse_unaccounted(src, paths, [*left_out, "gone.md"])


@pytest.mark.parametrize("line", ["!", "!/etc", "!../x", "!.git", "!.git/config"])
def test_an_unsafe_left_out_line_is_refused(tmp_path, line):
    listing = tmp_path / "x.files"
    listing.write_text(f"hooks\n{line}\n")
    with pytest.raises(fc.LockError, match="unsafe path"):
        sc.read_left_out(listing)


def test_the_lock_names_governances_build_script_and_the_plan_is_the_lock():
    comps = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)
    assert comps["governance"].build == "build/components/governance.sh"
    assert json.loads(PLAN.read_text()) == sm.plan_from_lock(REPO_ROOT / "components.lock")


# --- the Dockerfile ------------------------------------------------------------------------


def test_the_builder_stage_builds_the_seed_and_the_venv_from_the_staged_components():
    all_stages = stages()
    # Three since Task 4.4 ("Terminal tools pinned", docs/m4-test-rules.md): the stage "ttyd"
    # between the two fetches the terminal server and takes nothing from the components.
    assert len(all_stages) == 3
    builder, ttyd, final = all_stages
    assert builder[0][1].endswith(" AS plugins")
    assert ttyd[0][1].endswith(" AS ttyd")
    assert not [rest for _, rest in ttyd if "bpcomponents" in rest or "GOVERNANCE" in rest]
    assert " AS " not in final[0][1]
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)["governance"]
    pins = re.findall(r"^ARG GOVERNANCE_COMMIT=([0-9a-f]{40})$", text(), re.M)
    assert pins == [comp.commit]
    plan = json.loads(PLAN.read_text())
    assert next(p for p in plan["plugins"] if p["component"] == "governance")["commit"] == comp.commit
    runs = [rest for word, rest in builder if word == "RUN"]
    step = runs[-1]
    assert "--mount=type=bind,from=bpcomponents,target=/tmp/bp-src" in step
    assert "--mount=type=bind,from=bpbuild,target=/tmp/bp-build" in step
    assert ("python3 -I -B /tmp/bp-build/seed_marketplace.py build /tmp/bp-src /opt/bp/claude-seed "
            "/tmp/bp-build/components/claude-seed.json") in re.sub(r"\s+", " ", step)
    assert ('sh /tmp/bp-build/components/governance.sh /tmp/bp-src/governance /opt/bp/governance '
            '"$GOVERNANCE_COMMIT" /tmp/bp-build') in re.sub(r"\s+", " ", step)
    assert step.index("seed_marketplace.py build") < step.index("governance.sh")


def test_the_final_stage_takes_only_the_finished_trees_and_checks_them():
    final = stages()[-1]
    copies = [rest for word, rest in final if word == "COPY" and "--from=plugins" in rest]
    assert copies == ["--from=plugins /opt/bp/claude-seed /opt/bp/claude-seed",
                      "--from=plugins /opt/bp/governance /opt/bp/governance",
                      "--from=plugins /opt/bp/compliance /opt/bp/compliance"]
    runs = [rest for word, rest in final if word == "RUN"]
    check = next(r for r in runs if "seed_marketplace.py verify" in r)
    flat = re.sub(r"\s+", " ", check)
    assert ("python3 -I -B /tmp/bp-build/seed_marketplace.py verify /opt/bp/claude-seed "
            "/tmp/bp-build/components/claude-seed.json;") in flat
    assert "--owner" not in flat  # root, the default
    assert "ln -s /opt/bp/governance/venv /usr/local/governance-venv" in flat
    assert "/usr/local/governance-venv/bin/python3 -I -B -c 'import httpx, numpy, qdrant_client, yaml;" in flat
    for needle in ("-name pip -o", "-name 'pip[0-9]*'", "-name 'pip-*'", "-name 'setuptools*'",
                   "-name '*.whl'", "/opt/bp/governance /opt/bp/claude-seed", "exit 1"):
        assert needle in flat, needle
    # Copied and checked before the rootfs and before the one RUN that searches for a file
    # named claude and for anything 7300, 7400 or 7401 can write, so those image-wide checks
    # cover the seed and the venv too.
    order = [i for i, (word, rest) in enumerate(final)
             if ("--from=plugins /opt/bp/claude-seed" in rest or "seed_marketplace.py verify" in rest
                 or rest == "rootfs/ /" or "-name claude" in rest)]
    assert len(order) == 4 and order == sorted(order)
    assert final[order[2]][1] == "rootfs/ /"
    last = final[order[3]][1]
    assert "-name claude" in last and "writable by" in last and "/opt/bp /usr" in last


def test_the_terminals_plugin_installer_ships_in_the_rootfs():
    script = REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "libexec" / "bp-claude-plugins"
    assert script.is_file() and script.stat().st_mode & 0o111
    assert script.read_text().startswith("#!/usr/bin/python3 -I\n")


# --- governance's venv lock ----------------------------------------------------------------


def test_every_locked_package_is_pinned_by_version_and_sha256():
    body = REQS.read_text()
    blocks = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                        body, re.M)
    pins = ccp.locked_pins(REQS)
    assert len(blocks) == len(pins) == 21
    assert {name: ver for name, ver, _ in blocks} == pins
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", body, re.M), name
    assert "setuptools" not in pins and "pip" not in pins


# The one override (coordinator, 2026-11-23): v0.3.13's portalocker 4.4.2 is a major bump, which needs
# Marc, so the stack keeps 3.2.0 until he rules.
OVERRIDES_WANTED = {"portalocker": ("4.4.2", "3.2.0")}


def test_the_lock_is_the_component_pins_but_the_one_reviewed_override():
    assert ccp.overrides(OVERRIDES) == OVERRIDES_WANTED
    want = dict(COMPONENT_PINS)
    for name, (component, stack) in OVERRIDES_WANTED.items():
        assert want[name] == component, name
        want[name] = stack
    assert ccp.locked_pins(REQS) == want


def test_the_committed_wheel_record_proves_the_cooldown():
    record = json.loads(RECORD.read_text())
    assert (record["schema"], record["python"], record["cutoff"], record["locked_on"]) == (
        "bp-wheel-record/1", "3.14", "2026-11-04", "2026-11-23")
    assert lp.verify_record(REQS, RECORD) == []
    assert {w["name"] for w in record["wheels"]} == set(COMPONENT_PINS)
    hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", REQS.read_text())
    assert sorted(w["sha256"] for w in record["wheels"]) == sorted(hashes)
    assert max(w["uploaded"] for w in record["wheels"]) <= "2026-11-04T23:59:59Z"


# --- governance.sh -------------------------------------------------------------------------


def test_the_venv_script_is_posix_sh_and_clean_under_shellcheck():
    body = SCRIPT.read_text()
    assert body.startswith("#!/bin/sh\n")
    for needle in ('[ "$staged" = "$COMMIT" ]', "check_component_pins.py", "lock_pypi.py\" --verify",
                   "--require-hashes --only-binary=:all: --no-deps", "pip check",
                   "pip uninstall --yes pip", "import httpx, numpy, qdrant_client, yaml"):
        assert needle in body, needle
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_venv_script_refuses_a_foreign_staging_before_anything_else(tmp_path):
    src = tmp_path / "governance"
    src.mkdir()
    (src / "COMMIT").write_text("f" * 40 + "\n")
    dest = tmp_path / "out"
    commit = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)["governance"].commit
    for args, needle in (([str(src), str(dest), commit, str(BUILD)], "is not the pinned"),
                         ([str(tmp_path / "none"), str(dest), commit, str(BUILD)], "no staged source"),
                         ([str(src), str(dest), "abc", str(BUILD)], "40 lowercase hex"),
                         ([str(src)], "usage")):
        proc = subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True,
                              timeout=60)
        assert proc.returncode == 1 and needle in proc.stderr, (args, proc.stderr)
        assert not dest.exists()
