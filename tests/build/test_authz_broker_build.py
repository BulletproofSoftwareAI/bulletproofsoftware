"""The authz-broker build inputs (the AAB release, 2026-12-09, for v1.0.4), offline.

- the Dockerfile's AUTHZ_BROKER_COMMIT equals the components.lock commit (tag v0.2.2), the
  lock names the build script, and the runtime stage carries the finished tree, the launcher
  and the admin command;
- the venv lock is a2a-gateway's (one cooled set for both services): every package pinned by
  version and SHA-256, the same 26 pins and hashes, and the same wheel record, which proves
  the 14-day cooldown;
- the reviewed overrides move exactly the broker's 11 pins that differ from that set, so
  build/check_component_pins.py passes on the component's own requirements.txt (copied
  below) and fails when one of them moves;
- build/stage_component.py stages only the listed files; the stack's starter policy loads
  no agent; the install script keeps the gates of the other Python components.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.path.insert(0, str(BUILD))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_component_pins as ccp  # noqa: E402
import fetch_components as fc  # noqa: E402
import lock_pypi as lp  # noqa: E402
import stage_component as sc  # noqa: E402
from test_fetch_components import Remote  # noqa: E402

NAME = "authz-broker"
COMP = BUILD / "components"
REQS = COMP / f"{NAME}.requirements.txt"
RECORD = COMP / f"{NAME}.wheels.json"
OVERRIDES = COMP / f"{NAME}.overrides"
SCRIPT = COMP / f"{NAME}.sh"
POLICY = COMP / f"{NAME}.policy.yaml"
GATEWAY_REQS = COMP / "a2a-gateway.requirements.txt"
GATEWAY_RECORD = COMP / "a2a-gateway.wheels.json"
DOCKERFILE = REPO_ROOT / "images" / "python-services" / "Dockerfile"
LOCK_COMMIT = "5ef4282d9b118ed2c399ed0c71e6ff716aa9910b"

# bulletproof-authz-broker's requirements.txt at the lock commit (tag v0.5.0, the same file as
# v0.2.2's: git diff v0.2.2 v0.5.0 -- requirements.txt is empty), as uv wrote
# it: these are its 26 pins (read from v0.2.1's file on 2026-12-10, unchanged in v0.2.2;
# v0.2.1 moved fastapi, idna, opentelemetry-api, uvicorn and uvloop past the 14-day
# cooldown). A lock bump that
# changes one fails test_component_pins_match_the_lock until this copy and the overrides
# are reviewed.
COMPONENT_PINS = {
    "annotated-doc": "0.0.7", "annotated-types": "0.8.0", "anyio": "4.16.0",
    "certifi": "2026.11.20", "cffi": "2.1.1", "click": "8.5.1", "cryptography": "50.0.2",
    "fastapi": "0.165.0", "h11": "0.16.0", "httpcore": "1.0.9", "httptools": "0.9.0",
    "httpx": "0.29.0", "idna": "3.20", "opentelemetry-api": "1.45.2", "pycparser": "3.12",
    "pydantic": "2.14.4", "pydantic-core": "2.50.5", "python-dotenv": "1.2.4",
    "pyyaml": "6.0.4", "starlette": "1.10.0", "typing-extensions": "4.16.0",
    "typing-inspection": "0.4.5", "uvicorn": "0.54.0", "uvloop": "0.23.0",
    "watchfiles": "1.3.0", "websockets": "17.4",
}
# The 11 overrides: the broker's own releases that differ from a2a-gateway's, moved so the
# two services share one set (v0.2.0's six cooldown overrides: v0.2.1 pins four of them at
# the stack's versions, and fastapi 0.165.0 and httpx 0.29.0 are cooled but not needed).
OVERRIDDEN = {
    "fastapi": ("0.165.0", "0.162.0"), "httpx": ("0.29.0", "0.28.1"),
    "annotated-doc": ("0.0.7", "0.0.5"),
    "anyio": ("4.16.0", "4.15.1"), "certifi": ("2026.11.20", "2026.10.23"),
    "click": ("8.5.1", "8.5.0"), "pydantic": ("2.14.4", "2.14.1"), "pyyaml": ("6.0.4", "6.0.3"),
    "typing-inspection": ("0.4.5", "0.4.4"), "websockets": ("17.4", "17.3"),
    "pydantic-core": ("2.50.5", "2.50.1"),
}


def _pin_blocks(path: Path) -> dict[str, tuple[str, list[str]]]:
    text = path.read_text()
    return {name: (ver, re.findall(r"[0-9a-f]{64}", hashes)) for name, ver, hashes in re.findall(
        r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)", text, re.M)}


def test_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)[NAME]
    assert (comp.repo, comp.tag, comp.commit) == (
        "BulletproofSoftwareAI/bulletproof-authz-broker", "v0.5.0", LOCK_COMMIT)
    assert comp.build == f"build/components/{NAME}.sh"
    assert comp.containers == ("python-services",)
    text = DOCKERFILE.read_text()
    assert re.findall(r"^ARG AUTHZ_BROKER_COMMIT=([0-9a-f]{40})$", text, re.M) == [LOCK_COMMIT]
    assert (f"sh /tmp/bp-build/components/{NAME}.sh /tmp/bp-src/{NAME} /opt/bp/{NAME} \\\n"
            f"      \"$AUTHZ_BROKER_COMMIT\" /tmp/bp-build") in text
    assert f"#   python3 build/stage_component.py {NAME}\n" in text
    runtime = text[text.index("# --- runtime"):]
    assert f"COPY --from=builder /opt/bp/{NAME} /opt/bp/{NAME}" in runtime
    # The executables the runtime stage requires (missing or not executable fails the build).
    for path in (f"/opt/bp/{NAME}/venv/bin/python3", "/opt/bp/libexec/authz-broker-serve",
                 "/opt/bp/libexec/authz-broker-admin"):
        assert path in runtime, path


def test_the_lock_is_a2a_gateways_cooled_set():
    """One set for both services: the same 26 pins with the same hashes, so the image never
    holds two different files for one release, and the same wheel record."""
    mine, gateway = _pin_blocks(REQS), _pin_blocks(GATEWAY_REQS)
    assert len(mine) == len(ccp.locked_pins(REQS)) == 26
    assert mine == gateway
    for name in mine:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", REQS.read_text(),
                         re.M), name
    assert json.loads(RECORD.read_text()) == json.loads(GATEWAY_RECORD.read_text())


def test_the_committed_wheel_record_proves_the_cooldown():
    record = json.loads(RECORD.read_text())
    assert (record["schema"], record["python"], record["cutoff"], record["locked_on"]) == (
        "bp-wheel-record/1", "3.14", "2026-11-25", "2026-12-09")
    assert lp.verify_record(REQS, RECORD) == []
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "lock_pypi.py"), "--verify",
                           str(REQS), str(RECORD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("lock_pypi: 26 packages, ")


def test_overrides_match_the_lock():
    assert ccp.overrides(OVERRIDES) == OVERRIDDEN
    locked = ccp.locked_pins(REQS)
    for name, (component, stack) in OVERRIDDEN.items():
        assert COMPONENT_PINS[name] == component, name
        assert locked[name] == stack, name
    # Every pin the overrides leave alone is the component's own.
    for name, version in COMPONENT_PINS.items():
        if name not in OVERRIDDEN:
            assert locked[name] == version, name


def test_component_pins_match_the_lock(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("".join(f"{name}=={version} \\\n    --hash=sha256:{'0' * 64}\n"
                           for name, version in COMPONENT_PINS.items()))
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"), str(req),
                           str(REQS), str(OVERRIDES)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert ("26 component pins match the lock (11 reviewed overrides, 26 locked packages)"
            in proc.stdout)


def test_a_moved_component_pin_stops_the_build():
    moved = dict(COMPONENT_PINS, fastapi="0.167.0")
    assert ccp.problems(moved, ccp.locked_pins(REQS), ccp.overrides(OVERRIDES))


def test_the_shipped_file_list():
    """The package, its pins and the licence (the repository has no NOTICE): not its
    tests, examples, integrations, docs or Dockerfile."""
    assert sc.read_file_list(COMP / f"{NAME}.files") == ["src", "requirements.txt", "LICENSE"]


@pytest.fixture
def staged_remote(tmp_path):
    base = tmp_path / "remotes"
    remote = Remote(base, "bulletproof-authz-broker", tmp_path / "work")
    w = remote.work
    (w / "src" / "aab").mkdir(parents=True)
    (w / "src" / "aab" / "__init__.py").write_text('__version__ = "0.2.2"\n')
    for d in ("tests", "examples", "integrations", "docs"):
        (w / d).mkdir()
        (w / d / "x.txt").write_text(d + "\n")
    for name in ("requirements.txt", "LICENSE", "README.md", "Dockerfile"):
        (w / name).write_text(name + "\n")
    subprocess.run(["git", "add", "."], cwd=w, check=True, capture_output=True)
    commit = remote.commit("release")
    remote.tag("v0.2.2")
    lock = tmp_path / "components.lock"
    lock.write_text(textwrap.dedent(f"""\
        [components.authz-broker]
        repo = "BulletproofSoftwareAI/bulletproof-authz-broker"
        tag = "v0.2.2"
        commit = "{commit}"
        containers = ["python-services"]
        """))
    return base, lock, commit


def test_stage_exports_only_the_listed_files_at_the_commit(staged_remote, tmp_path):
    base, lock, commit = staged_remote
    env = fc.git_env({"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}, None)
    final = sc.stage(NAME, lock, tmp_path / "out", str(base), env)
    files = sorted(str(p.relative_to(final)) for p in final.rglob("*") if p.is_file())
    assert files == ["COMMIT", "LICENSE", "requirements.txt", "src/aab/__init__.py"]
    assert (final / "COMMIT").read_text() == commit + "\n"


def test_the_starter_policy_enrolls_no_agent():
    """The policy the launcher seeds an empty volume with: the broker's starter shape, no
    agent class enrolled, so every decision is a deny until the owner enrolls one."""
    lines = [ln for ln in POLICY.read_text().splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    assert lines[0] == 'policy_version: "bp-1"'
    assert lines[-1] == "agents: {}"
    # No line but the last names an agent class (the file is the starter shape: top-level
    # keys and their settings only).
    assert [ln for ln in lines if ln.startswith("agents")] == ["agents: {}"]


def test_install_script_is_posix_sh_and_clean_under_shellcheck():
    text = SCRIPT.read_text()
    assert text.startswith("#!/bin/sh\n")
    for needle in ('[ "$staged" = "$COMMIT" ]', "check_component_pins.py",
                   f'--verify "$B/components/{NAME}.requirements.txt" "$B/components/{NAME}.wheels.json"',
                   "--require-hashes --only-binary=:all: --no-deps", "pip uninstall --yes pip",
                   f'cp "$B/components/{NAME}.policy.yaml" "$DEST/etc/policy.yaml"',
                   "aab.policy.load_policy("):
        assert needle in text, needle
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
