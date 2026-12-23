"""memory-dashboard's install in the -python-services builder stage (Task 2.2, M8), offline.

build/components/memory-dashboard.sh installs memory's packages/dashboard (staged with
memory, at the components.lock commit; it refuses any other) under /opt/bp/memory-dashboard:
- the dashboard's own pins (packages/dashboard/app/requirements.txt, version-only) must be
  in build/components/memory-dashboard.requirements.txt at the component's versions
  (build/check_component_pins.py, no override), and that lock must match its wheel record
  (build/lock_pypi.py --verify: every hash a recorded wheel, uploaded on or before the
  cutoff, 14 days before the lock date);
- a venv on the stack's Python from that file only (--require-hashes --only-binary=:all:
  --no-deps), pip check, pip removed;
- only app/*.py, app/templates, app/static (the vendored scripts, since v1.1.24), config.yaml, LICENSE
  and NOTICE are copied, byte-compiled,
  and the app must import with the venv's Python (no setting, no secret).
The runtime stage copies the finished tree only.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BUILD = REPO / "build"
sys.path.insert(0, str(BUILD))
import check_component_pins as ccp  # noqa: E402
import lock_pypi as lp  # noqa: E402
import stage_component as sc  # noqa: E402

SCRIPT = BUILD / "components" / "memory-dashboard.sh"
REQS = BUILD / "components" / "memory-dashboard.requirements.txt"
RECORD = BUILD / "components" / "memory-dashboard.wheels.json"
OVERRIDES = BUILD / "components" / "memory-dashboard.overrides"
DOCKERFILE = REPO / "images" / "python-services" / "Dockerfile"
STAGED = REPO / ".build" / "components" / "memory"
STAGED_REQS = STAGED / "packages" / "dashboard" / "app" / "requirements.txt"

# packages/dashboard/app/requirements.txt of memory's next release (main, 2210b0d): eight
# version-only pins.
COMPONENT_PINS = {
    "fastapi": "0.166.0", "uvicorn": "0.56.0", "httpx": "0.29.0", "jinja2": "3.1.6",
    "pyyaml": "6.0.4", "asyncpg": "0.32.0", "python-multipart": "0.0.34", "itsdangerous": "2.2.0",
}
# Their dependencies on CPython 3.14, at the versions the stack already locks elsewhere
# (event-router, a2a-gateway, bphome), so one version of each runs in the stack.
DEPENDENCIES = {
    "annotated-doc": "0.0.5", "annotated-types": "0.8.0", "anyio": "4.15.1",
    "certifi": "2026.10.23", "click": "8.5.0", "h11": "0.16.0", "httpcore": "1.0.9",
    "idna": "3.20", "markupsafe": "3.0.4", "opentelemetry-api": "1.45.2", "pydantic": "2.14.1",
    "pydantic-core": "2.50.1", "starlette": "1.10.0", "typing-extensions": "4.16.0",
    "typing-inspection": "0.4.4",
}


def lock_commit() -> str:
    return tomllib.loads((REPO / "components.lock").read_text())["components"]["memory"]["commit"]


def stages() -> list[str]:
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text())
    return re.split(r"(?m)^FROM ", text)[1:]


def code_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def test_the_dockerfile_pins_the_lock_commit_and_installs_from_memory_s_staging():
    text = DOCKERFILE.read_text()
    assert re.findall(r"^ARG MEMORY_COMMIT=([0-9a-f]{40})$", text, re.M) == [lock_commit()]
    lock = tomllib.loads((REPO / "components.lock").read_text())["components"]["memory"]
    assert "python-services" in lock["containers"]
    builder, runtime = stages()
    assert re.search(r"--mount=type=bind,from=bpcomponents,source=memory,target=/tmp/bp-src/memory"
                     r".*sh /tmp/bp-build/components/memory-dashboard\.sh /tmp/bp-src/memory "
                     r"/opt/bp/memory-dashboard\s+\"\$MEMORY_COMMIT\" /tmp/bp-build", builder), builder
    assert "COPY --from=builder /opt/bp/memory-dashboard /opt/bp/memory-dashboard" in runtime
    assert "memory-dashboard.sh" not in runtime


def test_every_locked_package_is_pinned_by_version_and_sha256():
    text = REQS.read_text()
    blocks = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                        text, re.M)
    pins = ccp.locked_pins(REQS)
    assert len(blocks) == len(pins) == 23
    assert {name: ver for name, ver, _ in blocks} == pins == {**COMPONENT_PINS, **DEPENDENCIES}
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", text, re.M), name


def test_the_overrides_change_nothing():
    """Every pin of v1.1.22's dashboard has CPython 3.14 wheels for both architectures and is
    past the cooldown, so the stack installs the component's own versions."""
    assert ccp.overrides(OVERRIDES) == {}


@pytest.mark.skipif(not STAGED_REQS.is_file(), reason="memory is not staged with the dashboard "
                                                      "(build/stage_component.py memory)")
def test_the_component_s_own_pins_are_in_the_lock():
    assert (STAGED / "COMMIT").read_text().strip() == lock_commit()
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"),
                           str(STAGED_REQS), str(REQS), str(OVERRIDES)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ccp.component_pins(STAGED_REQS) == COMPONENT_PINS


def test_the_committed_wheel_record_proves_the_cooldown():
    record = json.loads(RECORD.read_text())
    assert (record["schema"], record["python"], record["cutoff"], record["locked_on"]) == (
        "bp-wheel-record/1", "3.14", "2026-12-09", "2026-12-23")
    assert lp.verify_record(REQS, RECORD) == []
    assert {w["name"] for w in record["wheels"]} == set(COMPONENT_PINS) | set(DEPENDENCIES)
    hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", REQS.read_text())
    assert sorted(w["sha256"] for w in record["wheels"]) == sorted(hashes)
    assert max(w["uploaded"] for w in record["wheels"])[:10] <= "2026-12-09"


def test_the_record_check_refuses_a_wheel_younger_than_the_cutoff(tmp_path):
    record = json.loads(RECORD.read_text())
    next(w for w in record["wheels"] if w["name"] == "asyncpg")["uploaded"] = "2026-12-10T00:00:01Z"
    young = tmp_path / "wheels.json"
    young.write_text(json.dumps(record))
    problems = lp.verify_record(REQS, young)
    assert problems and any("asyncpg" in p for p in problems), problems


def test_the_staged_file_list_takes_the_dashboard_app_and_its_licence():
    paths = sc.read_file_list(BUILD / "components" / "memory.files")
    for path in ("packages/dashboard/app", "packages/dashboard/config.yaml",
                 "packages/dashboard/LICENSE", "packages/dashboard/NOTICE"):
        assert path in paths, path
    # Not the dashboard's own image recipe, its tests or its example environment.
    assert not [p for p in paths if p.startswith("packages/dashboard/")
                and p.rsplit("/", 1)[1] in ("Dockerfile", "tests", ".env.example", "README.md")]


def test_the_install_script_follows_m8():
    text = SCRIPT.read_text()
    code = "\n".join(code_lines(text))
    for needle in (
        'staged=$(cat "$SRC/COMMIT")',
        '[ "$staged" = "$COMMIT" ] || die',
        'python3 -I "$B/check_component_pins.py" "$APP/requirements.txt"',
        'python3 -I "$B/lock_pypi.py" --verify "$B/components/memory-dashboard.requirements.txt" '
        '"$B/components/memory-dashboard.wheels.json"',
        "--require-hashes --only-binary=:all: --no-deps",
        "pip check",
        "pip uninstall --yes pip",
        "compileall",
    ):
        assert needle in code, needle
    # Only the app's modules, templates and static scripts, the config and the licence reach
    # the image.
    assert re.findall(r'cp (?:-R )?"\$(?:APP|PKG)/([^"]+)" "\$DEST/', code) == [
        "templates", "static", "config.yaml", "LICENSE", "NOTICE"]
    assert 'cp "$APP"/*.py "$DEST/app/"' in code
    # The pin checks run before pip installs anything.
    lines = code.splitlines()
    first_pip = next(i for i, ln in enumerate(lines) if "pip install" in ln)
    assert next(i for i, ln in enumerate(lines) if "lock_pypi.py\" --verify" in ln) < first_pip
    assert next(i for i, ln in enumerate(lines) if "check_component_pins.py" in ln) < first_pip


def test_the_install_script_imports_the_app_with_an_empty_environment():
    code = "\n".join(code_lines(SCRIPT.read_text()))
    assert re.search(r"env -i PATH=/usr/bin:/bin \"\$PY\" -I -B -c", code), code
    assert "import main" in code


def test_the_install_script_is_posix_sh_and_clean_under_shellcheck():
    text = SCRIPT.read_text()
    assert text.startswith("#!/bin/sh\n")
    proc = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_install_script_refuses_a_foreign_staging(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "COMMIT").write_text("0" * 40 + "\n")
    proc = subprocess.run(["sh", str(SCRIPT), str(src), str(tmp_path / "dest"), lock_commit(),
                           str(BUILD)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 1
    assert "is not the pinned" in proc.stderr
    assert not (tmp_path / "dest").exists()
