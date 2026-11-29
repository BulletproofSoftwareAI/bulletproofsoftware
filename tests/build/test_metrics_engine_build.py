"""The metrics-engine build inputs (Task 2.5), offline.

- the Dockerfile's METRICS_ENGINE_COMMIT equals the components.lock commit, and the
  lock names build/components/metrics-engine.sh, which the builder stage runs;
- every package of its venv is pinned by version and wheel SHA-256 per architecture,
  and each package it shares with event-router's venv is the same build (one patch
  cycle for -python-services);
- the reviewed overrides (pydantic, pyyaml: no CPython 3.14 wheels at the component's
  pins, plan Task 2.0) match the lock, and check_component_pins.py accepts the
  component's own requirements.txt against them;
- the staged file list, the install script (POSIX sh, shellcheck-clean, refuses a
  stale staging) and the runtime stage's copy of the venv.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.path.insert(0, str(BUILD))

import check_component_pins as ccp  # noqa: E402
import fetch_components as fc  # noqa: E402
import stage_component as sc  # noqa: E402

COMPONENTS = BUILD / "components"
REQS = COMPONENTS / "metrics-engine.requirements.txt"
OVERRIDES = COMPONENTS / "metrics-engine.overrides"
SCRIPT = COMPONENTS / "metrics-engine.sh"
ROUTER_REQS = COMPONENTS / "event-router.requirements.txt"
DOCKERFILE = REPO_ROOT / "images" / "python-services" / "Dockerfile"
# metrics-engine v1.3.1's requirements.txt at the lock commit a91aded (v1.3.0's, a29de4d,
# byte for byte: read from the fetched source on 2026-11-15 and again on 2026-11-28); the
# build checks the real file, this pins the review.
COMPONENT_PINS = ("fastapi==0.140.7\nstarlette==1.3.1\nuvicorn[standard]==0.34.0\n"
                  "httpx==0.28.1\npyyaml==6.0.2\njinja2==3.1.6\npydantic==2.10.4\n")


def blocks(path: Path) -> dict[str, tuple[str, list[str]]]:
    """name -> (version, hashes) for every pinned block of a requirements file."""
    found = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                       path.read_text(), re.M)
    return {name: (ver, re.findall(r"sha256:([0-9a-f]{64})", hashes)) for name, ver, hashes in found}


def test_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)["metrics-engine"]
    text = DOCKERFILE.read_text()
    pins = re.findall(r"^ARG METRICS_ENGINE_COMMIT=([0-9a-f]{40})$", text, re.M)
    assert pins == [comp.commit] == ["a91adeda3a105ee33f15d68281a3727917f777f2"]
    assert (comp.tag, comp.containers) == ("v1.3.1", ("python-services",))
    assert comp.build == "build/components/metrics-engine.sh"
    assert ("sh /tmp/bp-build/components/metrics-engine.sh /tmp/bp-src/metrics-engine "
            "/opt/bp/metrics-engine \\\n      \"$METRICS_ENGINE_COMMIT\" /tmp/bp-build") in text
    assert "COPY --from=builder /opt/bp/metrics-engine /opt/bp/metrics-engine" in text
    # The runtime stage refuses to finish without the venv's interpreter.
    assert "/opt/bp/metrics-engine/venv/bin/python3" in text.split("# --- runtime")[1]


def test_every_locked_package_is_pinned_by_version_and_sha256():
    text = REQS.read_text()
    pins = ccp.locked_pins(REQS)
    found = blocks(REQS)
    assert len(found) == len(pins) == 24
    assert {name: ver for name, (ver, _) in found.items()} == pins
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", text, re.M), name
    assert "lock_pypi.py" in text and "--cutoff 2026-10-25" in text


def test_shared_packages_are_the_same_build_as_event_routers():
    """-python-services patches as one: a package both venvs carry is the same version
    with the same wheel hashes."""
    mine, router = blocks(REQS), blocks(ROUTER_REQS)
    shared = set(mine) & set(router)
    assert shared, "no package in common with event-router's venv"
    for name in sorted(shared):
        assert mine[name][0] == router[name][0], name
        assert sorted(mine[name][1]) == sorted(router[name][1]), name


def test_overrides_match_the_lock_and_the_component_pins(tmp_path):
    over = ccp.overrides(OVERRIDES)
    locked = ccp.locked_pins(REQS)
    assert over == {"pydantic": ("2.10.4", "2.14.1"), "pyyaml": ("6.0.2", "6.0.3")}
    for name, (_, stack) in over.items():
        assert locked[name] == stack, name
    component = tmp_path / "requirements.txt"
    component.write_text(COMPONENT_PINS)
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"),
                           str(component), str(REQS), str(OVERRIDES)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # A component that moves a pin is refused until the lock is reviewed.
    component.write_text(COMPONENT_PINS.replace("httpx==0.28.1", "httpx==0.28.2"))
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"),
                           str(component), str(REQS), str(OVERRIDES)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1, proc.stdout + proc.stderr


def test_the_shipped_file_list():
    assert sc.read_file_list(COMPONENTS / "metrics-engine.files") == [
        "app", "requirements.txt", "LICENSE", "NOTICE"]


def test_install_script_is_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("staged, needle", [
    (None, "no staged source at"),
    ("b" * 40, "is not the pinned"),
])
def test_install_script_refuses_a_missing_or_stale_staging(tmp_path, staged, needle):
    src = tmp_path / "src"
    src.mkdir()
    if staged is not None:
        (src / "COMMIT").write_text(staged + "\n")
    proc = subprocess.run(["sh", str(SCRIPT), str(src), str(tmp_path / "dest"), "a" * 40,
                           str(BUILD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and needle in proc.stderr, proc.stderr
    assert not (tmp_path / "dest").exists()


@pytest.mark.parametrize("commit", ["", "A" * 40, "a" * 39, "a" * 40 + "0"])
def test_install_script_refuses_a_malformed_commit(tmp_path, commit):
    proc = subprocess.run(["sh", str(SCRIPT), str(tmp_path), str(tmp_path / "dest"), commit,
                           str(BUILD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and "COMMIT must be 40 lowercase hex characters" in proc.stderr


def test_install_script_creates_the_static_folder_and_checks_the_import():
    """The app creates app/static at import, which fails on the read-only root, so the
    build makes it; the import check runs with the stack's settings and opens no
    database (the store opens in the app's lifespan)."""
    text = SCRIPT.read_text()
    assert 'mkdir "$DEST/app/static"' in text
    assert "SQLITE_PATH=/data/metrics-engine/metrics.sqlite" in text
    assert "import app.main" in text and "--require-hashes --only-binary=:all: --no-deps" in text
    assert "pip uninstall --yes pip" in text
