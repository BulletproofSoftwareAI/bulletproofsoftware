"""The runtime-security build inputs (Task 2.8), offline.

- the Dockerfile's RUNTIME_SECURITY_COMMIT equals the components.lock commit, and
  the lock names the build script; the runtime stage carries the finished tree;
- the venv lock pins every package by version and SHA-256 for both architectures,
  and the reviewed overrides stay consistent with it and with the component's own
  pins (requirements.txt at the lock commit, copied below);
- a package the overrides leave out (qdrant-client) is really absent from the lock,
  and the install script refuses an app that mentions it;
- a package both venvs of -python-services lock at one version carries the same
  hashes in both, so the image never holds two different files for one release.
"""

from __future__ import annotations

import os
import re
import shutil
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

NAME = "runtime-security"
REQS = BUILD / "components" / f"{NAME}.requirements.txt"
OVERRIDES = BUILD / "components" / f"{NAME}.overrides"
SCRIPT = BUILD / "components" / f"{NAME}.sh"
ROUTER_REQS = BUILD / "components" / "event-router.requirements.txt"
DOCKERFILE = REPO_ROOT / "images" / "python-services" / "Dockerfile"

# bulletproof-runtime-security requirements.txt at the components.lock commit
# (d8cd7af6611e, tag v2.0.10), byte for byte, read with build/fetch_components.py on
# 2026-11-15 at v2.0.9 (afe807854d8e) and again on 2026-11-28 at v2.0.10 (the same file). A lock bump that changes it fails test_component_pins_match_the_lock
# until this copy and the overrides are reviewed.
COMPONENT_REQUIREMENTS = """\
fastapi==0.140.7
starlette==1.3.1
uvicorn[standard]==0.34.0
httpx==0.28.1
anyio>=4.14.2  # floor: GHSA-82r6-8w77-94w6 / PYSEC-2026-4025 (transitive via fastapi/starlette, httpx)
pyyaml==6.0.2
jinja2==3.1.6
pydantic==2.10.4
qdrant-client==1.12.1
numpy==2.2.1
PyJWT==2.15.0
cryptography==50.0.0
"""
LOCK_COMMIT = "d8cd7af6611e3898905f890f9e9f0bcaa826d150"


def test_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)[NAME]
    assert comp.commit == LOCK_COMMIT and comp.tag == "v2.0.10"
    text = DOCKERFILE.read_text()
    pins = re.findall(r"^ARG RUNTIME_SECURITY_COMMIT=([0-9a-f]{40})$", text, re.M)
    assert pins == [comp.commit]
    assert comp.build == f"build/components/{NAME}.sh"
    assert comp.containers == ("python-services",)
    assert (f"sh /tmp/bp-build/components/{NAME}.sh /tmp/bp-src/{NAME} /opt/bp/{NAME} \\\n"
            f"      \"$RUNTIME_SECURITY_COMMIT\" /tmp/bp-build") in text
    runtime = text[text.index("# --- runtime"):]
    assert f"COPY --from=builder /opt/bp/{NAME} /opt/bp/{NAME}" in runtime
    assert f"/opt/bp/{NAME}/venv/bin/python3" in runtime


def test_every_locked_package_is_pinned_by_version_and_sha256():
    text = REQS.read_text()
    blocks = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                        text, re.M)
    pins = ccp.locked_pins(REQS)
    assert len(blocks) == len(pins) == 29
    assert {name: ver for name, ver, _ in blocks} == pins
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", text, re.M), name
    # The 14-day cooldown the lock was generated under (build/lock_pypi.py refuses a
    # wheel uploaded after it): 14 days before the pinning date, 2026-11-15.
    assert "lock_pypi.py resolved.txt --cutoff 2026-11-01" in text
    assert "--exclude-newer 2026-11-02T00:00:00Z" in text


def test_overrides_match_the_lock():
    over = ccp.overrides(OVERRIDES)
    locked = ccp.locked_pins(REQS)
    assert over == {"pydantic": ("2.10.4", "2.14.1"), "pyyaml": ("6.0.2", "6.0.3"),
                    "numpy": ("2.2.1", "2.5.4"), "qdrant-client": ("1.12.1", "-")}
    for name, (_, stack) in over.items():
        assert locked.get(name) == (None if stack == "-" else stack), name


def test_component_pins_match_the_lock(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text(COMPONENT_REQUIREMENTS)
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"), str(req),
                           str(REQS), str(OVERRIDES)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert ("12 component pins match the lock (4 reviewed overrides, 29 locked packages)"
            in proc.stdout)


def test_left_out_package_and_its_closure_are_absent():
    """qdrant-client is never imported by the app (README "No Qdrant integration"), and
    its closure would bring setuptools (through grpcio-tools), which the image refuses."""
    locked = ccp.locked_pins(REQS)
    for name in ("qdrant-client", "grpcio", "grpcio-tools", "protobuf", "setuptools", "pip",
                 "portalocker", "urllib3", "h2"):
        assert name not in locked, name


def test_shared_releases_carry_the_same_hashes_as_event_routers_lock():
    def blocks(path: Path) -> dict[str, tuple[str, frozenset[str]]]:
        text = path.read_text()
        return {name: (ver, frozenset(re.findall(r"[0-9a-f]{64}", hashes)))
                for name, ver, hashes in re.findall(
                    r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                    text, re.M)}
    mine, router = blocks(REQS), blocks(ROUTER_REQS)
    shared = [n for n in mine if n in router and mine[n][0] == router[n][0]]
    assert len(shared) >= 20, shared
    for name in shared:
        assert mine[name] == router[name], name


def test_the_shipped_file_list():
    assert sc.read_file_list(BUILD / "components" / f"{NAME}.files") == [
        "app", "requirements.txt", "LICENSE", "NOTICE"]


def test_install_script_is_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def staged(tmp_path: Path, app_text: str) -> Path:
    src = tmp_path / "src"
    (src / "app").mkdir(parents=True)
    (src / "app" / "main.py").write_text(app_text)
    (src / "requirements.txt").write_text(COMPONENT_REQUIREMENTS)
    (src / "COMMIT").write_text(LOCK_COMMIT + "\n")
    return src


def run_script(tmp_path: Path, src: Path) -> subprocess.CompletedProcess:
    # DEST exists, so a script that passes every source check stops at "already exists"
    # before it creates a venv: the test needs no network and no pip.
    dest = tmp_path / "dest"
    dest.mkdir()
    path = os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin"])
    return subprocess.run([shutil.which("dash") or "/bin/sh", str(SCRIPT), str(src), str(dest),
                           LOCK_COMMIT, str(BUILD)], capture_output=True, text=True, timeout=60,
                          env={"PATH": path})


def test_script_passes_a_clean_source_to_the_install_step(tmp_path):
    proc = run_script(tmp_path, staged(tmp_path, "import fastapi\n"))
    assert proc.returncode == 1
    assert "runtime-security.sh: " + str(tmp_path / "dest") + " already exists" in proc.stderr
    assert "12 component pins match the lock" in proc.stdout


@pytest.mark.parametrize("text", [
    "import qdrant_client\n",
    "from qdrant_client import QdrantClient\n",
    "def f():\n    import importlib\n    return importlib.import_module('qdrant_client')\n",
])
def test_script_refuses_an_app_that_uses_a_left_out_package(tmp_path, text):
    proc = run_script(tmp_path, staged(tmp_path, text))
    assert proc.returncode == 1
    assert ("runtime-security.sh: the app uses qdrant_client, which the overrides leave out of "
            "the venv; review build/components/runtime-security.overrides") in proc.stderr
    assert "already exists" not in proc.stderr


def test_script_refuses_a_stale_staging(tmp_path):
    src = staged(tmp_path, "import fastapi\n")
    (src / "COMMIT").write_text("0" * 40 + "\n")
    proc = run_script(tmp_path, src)
    assert proc.returncode == 1
    assert f"staged commit {'0' * 40} is not the pinned {LOCK_COMMIT}" in proc.stderr


# --- no package installer in the venvs ----------------------------------------------

# setuptools by its own names (the package, its dist-info, pkg_resources and the
# distutils hack it installs), not by prefix: cffi, which cryptography needs, ships its
# own module cffi/setuptools_ext.py, a helper for building extensions that imports
# setuptools only when called. 'setuptools*' refused it (found building this image,
# 2026-11-15).
NO_PIP_NAMES = ("-name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name setuptools "
                "-o -name 'setuptools-*' -o -name pkg_resources -o -name _distutils_hack "
                "-o -name '*.whl'")


def test_the_venv_checks_name_setuptools_exactly():
    final = DOCKERFILE.read_text()
    final = final[final.index("# Nothing any service runs is writable"):]
    assert f"find / -xdev \\( {NO_PIP_NAMES} \\)" in final.replace("\\\n      ", "")
    assert f'find "$DEST/venv" \\( {NO_PIP_NAMES} \\) -print' in SCRIPT.read_text()


def test_the_name_pattern_finds_installers_and_spares_cffi(tmp_path):
    site = tmp_path / "venv" / "lib" / "python3.14" / "site-packages"
    found = ["pip", "pip-26.2.2.dist-info", "setuptools", "setuptools-84.2.1.dist-info",
             "pkg_resources", "_distutils_hack", "pip3.14", "wheel-0.46.0-py3-none-any.whl"]
    spared = ["cffi", "cffi/setuptools_ext.py", "uvloop", "uvloop/pipe.pxd", "pipeline"]
    for rel in found + spared:
        p = site / rel
        if rel.endswith((".py", ".pxd", ".whl")):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("")
        else:
            p.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["sh", "-c", f"find {site} \\( {NO_PIP_NAMES} \\) -prune -print"],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert sorted(Path(line).relative_to(site).as_posix() for line in proc.stdout.split()) == \
        sorted(found)
    # Negative control: the old prefix pattern refuses cffi's module.
    old = proc.args[2].replace("-name setuptools -o -name 'setuptools-*'", "-name 'setuptools*'")
    again = subprocess.run(["sh", "-c", old], capture_output=True, text=True, timeout=30)
    assert str(site / "cffi" / "setuptools_ext.py") in again.stdout.split()
