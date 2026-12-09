"""The a2a-gateway build inputs (Task 2.7), offline.

- the Dockerfile's A2A_GATEWAY_COMMIT equals the components.lock commit, and the
  lock names the build script;
- the venv lock pins every package by version and SHA-256, the overrides file
  changes no pin (v1.2.16 pins opentelemetry-api 1.45.2, the GHSA-mf5v-w3w3-f6cg fix the
  stack's override carried for v1.2.15; v1.2.17 adds cryptography, cffi and pycparser; every
  pin is past the cooldown on the stack's Python),
  and build/check_component_pins.py reads the component's own requirements.txt,
  which is uv's hash-pinned format;
- build/stage_component.py stages only the listed files (not the component's
  example registry or its deploy scripts) at the locked commit;
- the stack's own registry and the install script.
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

REQS = BUILD / "components" / "a2a-gateway.requirements.txt"
OVERRIDES = BUILD / "components" / "a2a-gateway.overrides"
DOCKERFILE = REPO_ROOT / "images" / "python-services" / "Dockerfile"
REGISTRY = BUILD / "components" / "a2a-gateway.registry.yaml"

# The component's requirements.txt at the lock commit (v1.2.17), as uv writes it: every
# pin is followed by its hashes on continuation lines and "# via" comments, and one pin
# carries an environment marker. These are the 26 pins it holds (v1.2.16's 23 plus
# cryptography and its cffi and pycparser, for the AAB decision signatures).
COMPONENT_PINS = {
    "annotated-doc": "0.0.5", "annotated-types": "0.8.0", "anyio": "4.15.1",
    "certifi": "2026.10.23", "cffi": "2.1.1", "click": "8.5.0", "cryptography": "50.0.2",
    "fastapi": "0.162.0", "h11": "0.16.0", "pycparser": "3.12",
    "httpcore": "1.0.9", "httptools": "0.9.0", "httpx": "0.28.1", "idna": "3.20",
    "opentelemetry-api": "1.45.2", "pydantic": "2.14.1", "pydantic-core": "2.50.1",
    "python-dotenv": "1.2.4", "pyyaml": "6.0.3", "starlette": "1.10.0",
    "typing-extensions": "4.16.0", "typing-inspection": "0.4.4", "uvicorn": "0.54.0",
    "uvloop": "0.23.0", "watchfiles": "1.3.0", "websockets": "17.3",
}


def test_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)["a2a-gateway"]
    text = DOCKERFILE.read_text()
    pins = re.findall(r"^ARG A2A_GATEWAY_COMMIT=([0-9a-f]{40})$", text, re.M)
    assert pins == [comp.commit]
    assert comp.tag == "v1.2.17"
    assert comp.build == "build/components/a2a-gateway.sh"
    assert comp.containers == ("python-services",)
    assert "sh /tmp/bp-build/components/a2a-gateway.sh" in text
    # The runtime stage copies the finished tree only (no pip came with it).
    assert "COPY --from=builder /opt/bp/a2a-gateway /opt/bp/a2a-gateway" in text


def test_every_locked_package_is_pinned_by_version_and_sha256():
    text = REQS.read_text()
    blocks = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                        text, re.M)
    pins = ccp.locked_pins(REQS)
    assert len(blocks) == len(pins) == 26
    assert {name: ver for name, ver, _ in blocks} == pins
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", text, re.M), name


# The stack changes no pin (a2a-gateway.overrides has no line): v1.2.16 pins
# opentelemetry-api 1.45.2 (GHSA-mf5v-w3w3-f6cg's patch release), which the stack's
# override gave v1.2.15.
OVERRIDDEN: dict[str, tuple[str, str]] = {}


def test_the_lock_is_the_component_pins_with_no_override():
    """Every pin of v1.2.17 has CPython 3.14 wheels for both architectures, so the stack
    installs the component's own set (the cooldown is checked from the wheel record)."""
    assert ccp.overrides(OVERRIDES) == OVERRIDDEN
    want = dict(COMPONENT_PINS, **{name: now for name, (_, now) in OVERRIDDEN.items()})
    assert ccp.locked_pins(REQS) == want
    assert ccp.problems(COMPONENT_PINS, ccp.locked_pins(REQS), ccp.overrides(OVERRIDES)) == []
    # v1.2.15's pin of opentelemetry-api would no longer match the lock without an override.
    assert ccp.problems(dict(COMPONENT_PINS, **{"opentelemetry-api": "1.45.1"}),
                        ccp.locked_pins(REQS), {}) == [
        "opentelemetry-api: the component pins 1.45.1, the lock has 1.45.2"]


# --- the wheel record: the cooldown, checked offline ------------------------------

RECORD = BUILD / "components" / "a2a-gateway.wheels.json"


def test_the_committed_wheel_record_proves_the_cooldown():
    """build/lock_pypi.py --record wrote, from PyPI's JSON, every wheel the lock allows:
    its file name, SHA-256 and upload time. Offline, every locked hash must be exactly
    one recorded wheel of that package and version, installable on CPython 3.14 for the
    recorded architectures, uploaded on or before the cutoff, and the cutoff at least 14
    days before the lock date."""
    record = json.loads(RECORD.read_text())
    assert (record["schema"], record["python"], record["cutoff"], record["locked_on"]) == (
        "bp-wheel-record/1", "3.14", "2026-11-25", "2026-12-09")
    assert lp.verify_record(REQS, RECORD) == []
    assert {w["name"] for w in record["wheels"]} == set(COMPONENT_PINS)
    hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", REQS.read_text())
    assert sorted(w["sha256"] for w in record["wheels"]) == sorted(hashes)


def mutate(tmp_path: Path, change) -> tuple[Path, Path]:
    record = json.loads(RECORD.read_text())
    locked = REQS.read_text()
    record, locked = change(record, locked)
    r, q = tmp_path / "wheels.json", tmp_path / "locked.txt"
    r.write_text(json.dumps(record))
    q.write_text(locked)
    return q, r


def _first(record: dict, name: str) -> dict:
    return next(w for w in record["wheels"] if w["name"] == name)


def _young(record, locked):
    _first(record, "pyyaml")["uploaded"] = "2026-11-26T00:00:01Z"
    return record, locked


def _late_cutoff(record, locked):
    record["cutoff"] = "2026-11-26"
    return record, locked


def _swapped_lock_hash(record, locked):
    old = _first(record, "fastapi")["sha256"]
    return record, locked.replace(old, "0" * 64)


def _swapped_record_hash(record, locked):
    _first(record, "fastapi")["sha256"] = "0" * 64
    return record, locked


def _musl_wheel(record, locked):
    w = _first(record, "pyyaml")
    w["filename"] = w["filename"].split("-cp314-cp314-")[0] + "-cp314-cp314-musllinux_1_2_aarch64.whl"
    return record, locked


def _other_version(record, locked):
    w = _first(record, "httpx")
    w["filename"] = w["filename"].replace("httpx-0.28.1-", "httpx-0.28.0-")
    return record, locked


def _dropped_wheel(record, locked):
    record["wheels"] = [w for w in record["wheels"] if w["name"] != "uvloop"]
    return record, locked


def _claimed_arch(record, locked):
    w = next(w for w in record["wheels"] if w["arches"] == ["aarch64"])
    w["arches"] = ["aarch64", "x86_64"]
    return record, locked


def _no_x86(record, locked):
    xs = [w for w in record["wheels"] if w["name"] == "uvloop" and w["arches"] == ["x86_64"]]
    record["wheels"] = [w for w in record["wheels"] if w not in xs]
    return record, locked.replace(xs[0]["sha256"], "")


@pytest.mark.parametrize("change, needle", [
    (_young, "pyyaml==6.0.3: pyyaml-6.0.3-"),
    (_late_cutoff, "the cutoff 2026-11-26 is less than 14 days before the lock date 2026-12-09"),
    (_swapped_lock_hash, "fastapi==0.162.0: locked hash"),
    (_swapped_record_hash, "fastapi==0.162.0: locked hash"),
    (_musl_wheel, "is not installable on CPython 3.14"),
    (_other_version, "httpx: httpx-0.28.0-"),
    (_dropped_wheel, "uvloop==0.23.0: locked hash"),
    (_claimed_arch, "records architectures"),
    (_no_x86, "uvloop==0.23.0: no recorded wheel for x86_64"),
])
def test_the_record_check_refuses_every_mutant(tmp_path, change, needle):
    locked, record = mutate(tmp_path, change)
    problems = lp.verify_record(locked, record)
    assert any(needle in p for p in problems), problems
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "lock_pypi.py"), "--verify",
                           str(locked), str(record)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and needle in proc.stderr, proc.stderr


def test_the_record_check_passes_from_the_command_line():
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "lock_pypi.py"), "--verify",
                           str(REQS), str(RECORD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("lock_pypi: 26 packages, ")


def test_the_record_writer_keeps_name_hash_upload_time_and_arches():
    """--record writes exactly what select() kept, with the PyPI upload time of each file."""
    files = [{"filename": "x-1-cp314-cp314-manylinux_2_17_aarch64.whl",
              "digests": {"sha256": "1" * 64}, "upload_time_iso_8601": "2026-10-01T00:00:00Z",
              "yanked": False},
             {"filename": "x-1-py3-none-any.whl", "digests": {"sha256": "2" * 64},
              "upload_time_iso_8601": "2026-10-02T00:00:00.5Z", "yanked": False},
             {"filename": "x-1.tar.gz", "digests": {"sha256": "3" * 64},
              "upload_time_iso_8601": "2026-10-02T00:00:00Z", "yanked": False}]
    cutoff = lp.cutoff_end("2026-11-01")
    assert lp.selected_wheels("x", "1", files, cutoff) == [
        {"name": "x", "version": "1", "filename": files[0]["filename"], "sha256": "1" * 64,
         "uploaded": "2026-10-01T00:00:00Z", "arches": ["aarch64"]},
        {"name": "x", "version": "1", "filename": files[1]["filename"], "sha256": "2" * 64,
         "uploaded": "2026-10-02T00:00:00.5Z", "arches": ["aarch64", "x86_64"]}]


def test_the_build_checks_the_record():
    text = (BUILD / "components" / "a2a-gateway.sh").read_text()
    assert ('python3 -I "$B/lock_pypi.py" --verify "$B/components/a2a-gateway.requirements.txt" '
            '"$B/components/a2a-gateway.wheels.json"') in text


HASH_FORMAT = textwrap.dedent("""\
    # This file was autogenerated by uv via the following command:
    #    uv pip compile requirements.in --universal --generate-hashes -o requirements.txt
    fastapi==0.162.0 \\
        --hash=sha256:{a} \\
        --hash=sha256:{b}
        # via -r requirements.in
    uvicorn==0.54.0 \\
        --hash=sha256:{c}
        # via
        #   -r requirements.in
    uvloop==0.23.0 ; platform_python_implementation != 'PyPy' and sys_platform != 'win32' \\
        --hash=sha256:{d}
        # via uvicorn
    """).format(a="a" * 64, b="b" * 64, c="c" * 64, d="d" * 64)
LOCKED = "".join(f"{n}=={v} \\\n    --hash=sha256:{h * 64}\n"
                 for n, v, h in (("fastapi", "0.162.0", "1"), ("uvicorn", "0.54.0", "2"),
                                 ("uvloop", "0.23.0", "3")))


def run_check(tmp_path: Path, component: str, locked: str, over: str) -> subprocess.CompletedProcess:
    files = []
    for name, text in (("req.txt", component), ("lock.txt", locked), ("over.txt", over)):
        (tmp_path / name).write_text(text)
        files.append(str(tmp_path / name))
    return subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"), *files],
                          capture_output=True, text=True, timeout=60)


def test_pin_check_reads_the_hash_pinned_format(tmp_path):
    proc = run_check(tmp_path, HASH_FORMAT, LOCKED, "# none\n")
    assert proc.returncode == 0, proc.stderr
    assert "3 component pins match the lock (0 reviewed overrides, 3 locked packages)" in proc.stdout
    assert ccp.component_pins(tmp_path / "req.txt") == {
        "fastapi": "0.162.0", "uvicorn": "0.54.0", "uvloop": "0.23.0"}


def test_pin_check_compares_hash_pinned_versions(tmp_path):
    proc = run_check(tmp_path, HASH_FORMAT.replace("uvloop==0.23.0", "uvloop==0.24.0"), LOCKED, "")
    assert proc.returncode == 1
    assert "uvloop: the component pins 0.24.0, the lock has 0.23.0" in proc.stderr


@pytest.mark.parametrize("line", [
    "-r other.txt",
    "--index-url https://example.invalid/simple",
    "-e git+https://example.invalid/x.git#egg=x",
    "fastapi==0.162.0 --hash=md5:" + "a" * 32,
    "fastapi==0.162.0 --no-binary=:all:",
    "fastapi==0.162.0 \\",
    # Every requirement form but "==" and a plain ">=" floor (conductor's ruling,
    # 2026-11-17, at the Task 2.8 merge; the floor is below).
    "fastapi~=0.162",
    "fastapi>0.162",
    "fastapi<1",
    "fastapi!=0.161.0",
    "fastapi>=0.162,<1",
    "fastapi>=0.162rc1",
    "fastapi>=0.162.dev1",
    "fastapi>=0.162+local",
    "fastapi>=0.162.post1",
    "fastapi",
    "https://example.invalid/fastapi-0.162.0-py3-none-any.whl",
    "./vendor/fastapi",
    "fastapi @ https://example.invalid/fastapi-0.162.0.tar.gz",
    # A floor is plain: no environment marker, no hash option.
    "fastapi>=0.162 ; python_version >= '3.12'",
    "fastapi>=0.162 --hash=sha256:" + "a" * 64,
])
def test_pin_check_refuses_anything_but_exact_pins_and_sha256_hashes(tmp_path, line):
    """Only "name==version" (with an optional marker and --hash=sha256 options) and a plain
    "name>=X" floor are read; any other option or requirement form, or a continuation with
    nothing after it, is a malformed file."""
    proc = run_check(tmp_path, f"uvicorn==0.54.0\n{line}\n", LOCKED, "")
    assert proc.returncode == 2, (proc.stdout, proc.stderr)


@pytest.mark.parametrize("locked_fastapi, rc, needle", [
    ("0.162.0", 0, None),
    ("0.163.1", 0, None),
    (None, 1, "fastapi: the component needs >=0.162, the lock has None"),
    ("0.161.9", 1, "fastapi: the component needs >=0.162, the lock has 0.161.9"),
    ("0.163.0rc1", 1,
     "fastapi: the lock's 0.163.0rc1 is not a plain release; compare it with >=0.162 by hand"),
])
def test_a_component_floor_holds_only_against_an_exact_lock_pin_at_or_above_it(
        tmp_path, locked_fastapi, rc, needle):
    """The conductor's ruling (2026-11-17, Task 2.8 merge): a floor in the COMPONENT's own
    requirements is accepted only when the stack's LOCKED file pins that package exactly,
    as a plain release at or above the floor; missing, lower or a pre-release fails (exit 1).
    What the stack installs stays the exact, hash-pinned version."""
    locked = "".join(f"{n}=={v} \\\n    --hash=sha256:{h * 64}\n"
                     for n, v, h in (("fastapi", locked_fastapi, "1"), ("uvicorn", "0.54.0", "2"))
                     if v is not None)
    proc = run_check(tmp_path, "uvicorn==0.54.0\nfastapi>=0.162\n", locked, "")
    assert proc.returncode == rc, (proc.stdout, proc.stderr)
    if needle:
        assert needle in proc.stderr, proc.stderr
    else:
        assert "2 component pins match the lock" in proc.stdout, proc.stdout


@pytest.mark.parametrize("locked_line", [
    "fastapi>=0.162.0 \\\n    --hash=sha256:" + "1" * 64,
    "fastapi~=0.162.0 \\\n    --hash=sha256:" + "1" * 64,
    "fastapi!=0.161.0 \\\n    --hash=sha256:" + "1" * 64,
    # Every pin carries a SHA-256 hash, and only SHA-256 hashes.
    "fastapi==0.162.0",
    "fastapi==0.162.0 \\\n    --hash=md5:" + "1" * 32,
    "fastapi==0.162.0 \\\n    --hash=sha256:" + "1" * 63,
    "fastapi==0.162.0 \\\n    --hash=sha256:" + "1" * 64 + " \\\n    --hash=sha512:" + "2" * 128,
    "fastapi==0.162.0 \\\n    --hash=sha256:" + "1" * 64 + " \\\n    --no-binary=:all:",
    "fastapi==0.162.0 \\\n    --hash=sha256:" + "1" * 64 + " \\",
    "fastapi==0.162.0 ; python_version >= '3.12' \\\n    --hash=sha256:" + "1" * 64,
])
def test_the_lock_must_be_exact_sha256_pins(tmp_path, locked_line):
    """The stack's LOCKED file is never loosened: every package is "name==version" with at
    least one --hash=sha256 option and nothing else; a floor, any other operator, a marker,
    a pin without a SHA-256 hash, another hash or option, or a dangling continuation is a
    malformed lock (exit 2)."""
    locked = f"{locked_line}\nuvicorn==0.54.0 \\\n    --hash=sha256:{'2' * 64}\n"
    proc = run_check(tmp_path, "uvicorn==0.54.0\nfastapi==0.162.0\n", locked, "")
    assert proc.returncode == 2, (proc.stdout, proc.stderr)


def test_pin_check_still_reads_plain_pins(tmp_path):
    """event-router's requirements.txt is plain "name==version" lines with extras."""
    proc = run_check(tmp_path, "fastapi==0.162.0\nuvicorn[standard]==0.54.0\nuvloop==0.23.0\n",
                     LOCKED, "")
    assert proc.returncode == 0, proc.stderr


def test_the_shipped_file_list():
    """Only the code, the pins and the licence: not the component's example registry
    (three sample agents), its deploy scripts (launchd, systemd) or its media."""
    assert sc.read_file_list(BUILD / "components" / "a2a-gateway.files") == [
        "src", "requirements.txt", "LICENSE", "NOTICE"]


@pytest.fixture
def staged_remote(tmp_path):
    base = tmp_path / "remotes"
    remote = Remote(base, "bulletproof-a2a-gateway", tmp_path / "work")
    w = remote.work
    (w / "src" / "adapters").mkdir(parents=True)
    (w / "src" / "main.py").write_text("app = None\n")
    (w / "src" / "adapters" / "mcp_bridge.py").write_text("router = None\n")
    (w / "registry").mkdir()
    (w / "registry" / "capabilities.yaml").write_text("agents: [example]\n")
    (w / "deploy").mkdir()
    (w / "deploy" / "run-gateway.sh").write_text("#!/bin/sh\n")
    for name in ("requirements.txt", "LICENSE", "NOTICE", "README.md"):
        (w / name).write_text(name + "\n")
    subprocess.run(["git", "add", "."], cwd=w, check=True, capture_output=True)
    commit = remote.commit("release")
    remote.tag("v1.2.15")
    lock = tmp_path / "components.lock"
    lock.write_text(textwrap.dedent(f"""\
        [components.a2a-gateway]
        repo = "BulletproofSoftwareAI/bulletproof-a2a-gateway"
        tag = "v1.2.15"
        commit = "{commit}"
        containers = ["python-services"]
        """))
    return base, lock, commit


def test_stage_exports_only_the_listed_files_at_the_commit(staged_remote, tmp_path):
    base, lock, commit = staged_remote
    env = fc.git_env({"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}, None)
    out = tmp_path / "out"
    final = sc.stage("a2a-gateway", lock, out, str(base), env)
    files = sorted(str(p.relative_to(final)) for p in final.rglob("*") if p.is_file())
    assert files == ["COMMIT", "LICENSE", "NOTICE", "requirements.txt", "src/adapters/mcp_bridge.py",
                     "src/main.py"]
    assert (final / "COMMIT").read_text() == commit + "\n"


def test_the_stack_registry_exposes_no_agent():
    """The stack's own registry replaces the component's example one (the install script
    copies it in and imports the app with it, so a malformed registry fails the build).
    Every agent the
    gateway could expose runs on an agent runtime (Claude Code), which lives in
    -workspace from Milestone 4 and is not reachable from -python-services, so no
    agent is listed: discovery answers truthfully with none, and no invocation is
    accepted that could only fail."""
    lines = [ln for ln in REGISTRY.read_text().splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    assert lines == ['version: "1.0.0"', "agents: []"]


def test_install_script_is_posix_sh_and_clean_under_shellcheck():
    script = BUILD / "components" / "a2a-gateway.sh"
    text = script.read_text()
    assert text.startswith("#!/bin/sh\n")
    # The same gates as event-router.sh: the staged commit, the pin check, hashes only,
    # pip removed, and an import of the app with the stack's registry.
    for needle in ('[ "$staged" = "$COMMIT" ]', "check_component_pins.py",
                   "--require-hashes --only-binary=:all: --no-deps", "pip uninstall --yes pip",
                   'A2A_REGISTRY_PATH="$DEST/registry/capabilities.yaml"',
                   'cp "$B/components/a2a-gateway.registry.yaml" "$DEST/registry/capabilities.yaml"'):
        assert needle in text, needle
    proc = subprocess.run(["shellcheck", "-s", "sh", str(script)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
