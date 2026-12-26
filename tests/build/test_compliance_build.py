"""The build inputs of compliance (bpcd, Task 2.3; and bpc in the workspace image), offline.

- components.lock pins bulletproof-compliance v0.3.0 (with dev12's Code Hardener fixes of
  v0.1.0.dev11, the release made for this task: unattended init from files, /readyz, the
  read-only summary credential; and dev13's sign-in log with no typed identifier), and the
  Dockerfile's COMPLIANCE_COMMIT equals it; the lock names the build script;
- the venv lock pins every package by version and SHA-256 for both architectures;
- build/check_component_ranges.py, the check that the lock satisfies the version ranges the
  component declares in its pyproject.toml (it has no requirements.txt of exact pins, unlike
  the other components), accepts what is in range and refuses a version out of range, a
  missing package and anything it cannot read exactly; and the real lock meets every range
  v0.3.0 declares;
- the file list, the install script, and the image's render-and-seal check;
- the workspace image's bpc: the same component and pins without bpcd's packages, its digest
  checked against the plugin's bpc.lock, and its command on the terminal's PATH.
The image build itself proves the rest: the range check against the staged pyproject.toml,
the hash-checked install, and a PDF rendered and sealed (build/components/compliance.sh and
the Dockerfile).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.path.insert(0, str(BUILD))
import check_component_pins as ccp  # noqa: E402
import fetch_components as fc  # noqa: E402
import stage_component as sc  # noqa: E402

REQS = BUILD / "components" / "compliance.requirements.txt"
SCRIPT = BUILD / "components" / "compliance.sh"
DOCKERFILE = REPO_ROOT / "images" / "python-services" / "Dockerfile"
CLIENT_REQS = BUILD / "components" / "compliance-client.requirements.txt"
WORKSPACE = REPO_ROOT / "images" / "workspace" / "Dockerfile"
CHECK = BUILD / "check_component_ranges.py"
# The release locked (verified on 2026-12-22: the tag v0.3.0 is this commit; it replaces
# v0.1.0.dev15, 3f0af92).
TAG, COMMIT = "v0.3.0", "0dfac1b94887fbdfaffdda3bbe0ce5aa0f6752b6"
# What pyproject.toml declares at that commit: [build-system] requires, [project]
# dependencies and the "server" extra the image installs. Unchanged since v0.1.0.dev10.
DECLARED = {
    "build-system": ["setuptools>=68", "wheel"],
    "dependencies": ["cryptography>=50.0.2,<51"],
    "server": ["fastapi>=0.140,<0.141", "starlette>=1.3,<2", "uvicorn>=0.34,<0.35",
               "httpx>=0.28,<0.29", "jinja2>=3.1.6,<4", "python-multipart>=0.0.31,<0.1",
               "weasyprint>=70,<71", "pyhanko>=0.34,<0.35"],
}


def test_the_lock_pins_the_release_made_for_this_task():
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)["compliance"]
    assert (comp.repo, comp.tag, comp.commit) == (
        "BulletproofSoftwareAI/bulletproof-compliance", TAG, COMMIT)
    assert comp.build == "build/components/compliance.sh"
    assert comp.containers == ("python-services", "workspace")


def test_dockerfile_pins_the_lock_commit_and_installs_the_venv():
    text = DOCKERFILE.read_text()
    assert re.findall(r"^ARG COMPLIANCE_COMMIT=([0-9a-f]{40})$", text, re.M) == [COMMIT]
    assert ("sh /tmp/bp-build/components/compliance.sh /tmp/bp-src/compliance "
            "/opt/bp/compliance \\\n      \"$COMPLIANCE_COMMIT\" /tmp/bp-build") in text
    assert "COPY --from=builder /opt/bp/compliance /opt/bp/compliance" in text
    assert "python3 build/stage_component.py compliance" in text
    # The final check of the image: bpcd and its venv's Python are there and executable.
    assert "/opt/bp/compliance/venv/bin/python3 /opt/bp/compliance/venv/bin/bpcd" in text


def test_the_image_renders_and_seals_a_pdf_with_bpcd_s_own_code():
    """bpcd refuses to serve without a PDF renderer, and it seals every document: the
    runtime stage (the one bpcd runs in, with the locked Pango and fonts) renders a page with
    bpc.docs.pdf and seals and validates it with bpc.docs.seal, so a missing library or font
    fails the build, not the first document."""
    text = DOCKERFILE.read_text()
    runtime = text[text.index("# --- runtime"):]
    check = runtime[runtime.index("import bpc.docs.pdf as P"):]
    check = check[:check.index('"$d"')]
    for needle in ("P.renderer_problem()", "P.render_pdf(", "S.create_seal(", "P.seal_pdf(",
                   "P.validate_seal(", "assert s.ok", "b'%PDF-'"):
        assert needle in check, needle
    assert runtime.index("COPY --from=builder /opt/bp/compliance") < runtime.index(
        "import bpc.docs.pdf as P")
    # build/measure.py reads a line that starts with "from" as a FROM instruction.
    assert not [ln for ln in text.splitlines() if re.match(r"\s*from\b", ln, re.I)
                and not ln.startswith("FROM ")]


def test_every_locked_package_is_pinned_by_version_and_sha256():
    text = REQS.read_text()
    blocks = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                        text, re.M)
    pins = ccp.locked_pins(REQS)
    assert len(blocks) == len(pins) == 47
    assert {name: ver for name, ver, _ in blocks} == pins
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", text, re.M), name
    # WeasyPrint and pyHanko (bpcd refuses to serve without a PDF renderer), and the two
    # build tools the component's own build needs; the script removes those after it.
    for name in ("weasyprint", "pyhanko", "fastapi", "uvicorn", "cryptography", "setuptools",
                 "wheel"):
        assert name in pins, name
    # The cooldown the file records: every wheel uploaded on or before 2026-10-31.
    assert "python3 build/lock_pypi.py resolved.txt --cutoff 2026-10-31" in text


def pyproject(groups: dict[str, list[str]]) -> str:
    q = lambda reqs: ", ".join(f'"{r}"' for r in reqs)  # noqa: E731
    out = f"[build-system]\nrequires = [{q(groups['build-system'])}]\n\n[project]\nname = \"x\"\n"
    out += f"dependencies = [{q(groups['dependencies'])}]\n\n[project.optional-dependencies]\n"
    return out + "".join(f"{k} = [{q(v)}]\n" for k, v in groups.items()
                         if k not in ("build-system", "dependencies"))


def test_the_lock_meets_every_range_the_release_declares(tmp_path):
    """The build runs the same check against the staged pyproject.toml; this pins that the
    shipped lock passes it for what v0.1.0.dev15 declares (and that a "dev" range, which the
    image does not install, is not asked for)."""
    declared = {**DECLARED, "dev": ["pytest>=8.3,<10"]}
    (tmp_path / "pyproject.toml").write_text(pyproject(declared))
    proc = subprocess.run([sys.executable, "-I", str(CHECK), str(tmp_path / "pyproject.toml"),
                           str(REQS), "--extra", "server"], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ("check_component_ranges: 11 declared requirements (build-system, "
                           "dependencies, server) are met by the lock (47 locked packages)\n")


PYPROJECT = textwrap.dedent("""\
    [build-system]
    requires = ["setuptools>=68", "wheel"]

    [project]
    name = "demo"
    dependencies = ["cryptography>=50.0.2,<51"]

    [project.optional-dependencies]
    server = ["fastapi>=0.140,<0.141", "uvicorn ~= 0.34.0", "jinja2>=3.1.6,<4"]
    dev = ["pytest>=8.3,<10"]
    """)


def locked(**pins: str) -> str:
    return "".join(f"{n}=={v} \\\n    --hash=sha256:{'a' * 64}\n" for n, v in pins.items())


GOOD = locked(setuptools="84.2.1", wheel="0.48.0", cryptography="50.0.2", fastapi="0.140.7",
              uvicorn="0.34.3", jinja2="3.1.6", markupsafe="3.0.4")


def run_check(tmp_path: Path, pyproject_text: str, lock: str,
              *extras: str) -> subprocess.CompletedProcess:
    (tmp_path / "pyproject.toml").write_text(pyproject_text)
    (tmp_path / "lock.txt").write_text(lock)
    args = [a for e in extras for a in ("--extra", e)]
    return subprocess.run([sys.executable, "-I", str(CHECK), str(tmp_path / "pyproject.toml"),
                           str(tmp_path / "lock.txt"), *args],
                          capture_output=True, text=True, timeout=60)


def test_range_check_accepts_a_lock_inside_every_range(tmp_path):
    proc = run_check(tmp_path, PYPROJECT, GOOD, "server")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ("check_component_ranges: 6 declared requirements (build-system, "
                           "dependencies, server) are met by the lock (7 locked packages)\n")


@pytest.mark.parametrize("lock, needle", [
    (GOOD.replace("fastapi==0.140.7", "fastapi==0.141.0"),
     "fastapi: the component asks for >=0.140,<0.141 (server), the lock has 0.141.0"),
    (GOOD.replace("cryptography==50.0.2", "cryptography==50.0.1"),
     "cryptography: the component asks for >=50.0.2,<51 (dependencies), the lock has 50.0.1"),
    (GOOD.replace("uvicorn==0.34.3", "uvicorn==0.35.0"),
     "uvicorn: the component asks for ~=0.34.0 (server), the lock has 0.35.0"),
    (GOOD.replace("jinja2==3.1.6 \\\n    --hash=sha256:" + "a" * 64 + "\n", ""),
     "jinja2: the component asks for >=3.1.6,<4 (server), the lock has none"),
    (GOOD.replace("setuptools==84.2.1", "setuptools==67.0"),
     "setuptools: the component asks for >=68 (build-system), the lock has 67.0"),
], ids=["fastapi-above", "cryptography-below", "uvicorn-compatible", "jinja2-missing",
        "setuptools-below"])
def test_range_check_refuses_what_is_out_of_range_or_missing(tmp_path, lock, needle):
    proc = run_check(tmp_path, PYPROJECT, lock, "server")
    assert proc.returncode == 1, proc.stdout
    assert f"check_component_ranges: {needle}\n" in proc.stderr, proc.stderr


def test_range_check_reads_only_the_extras_it_is_given(tmp_path):
    """dev is not installed in the image, so its pytest range is not asked for."""
    assert run_check(tmp_path, PYPROJECT, GOOD, "server").returncode == 0
    proc = run_check(tmp_path, PYPROJECT, GOOD, "server", "dev")
    assert proc.returncode == 1 and "pytest: the component asks for" in proc.stderr
    proc = run_check(tmp_path, PYPROJECT, GOOD, "nope")
    assert proc.returncode == 2 and "declares no extra 'nope'" in proc.stderr


@pytest.mark.parametrize("pyproject_text", [
    PYPROJECT.replace('"jinja2>=3.1.6,<4"', '"jinja2[i18n]>=3.1.6,<4"'),
    PYPROJECT.replace('"jinja2>=3.1.6,<4"', '"jinja2>=3.1.6,<4; python_version < \'3.15\'"'),
    PYPROJECT.replace('"jinja2>=3.1.6,<4"', '"jinja2 @ https://example.invalid/j.whl"'),
    PYPROJECT.replace('"jinja2>=3.1.6,<4"', '"jinja2>=3.1.*"'),
    PYPROJECT.replace('"jinja2>=3.1.6,<4"', '"jinja2>=3.1.6rc1"'),
    "not toml [",
], ids=["extra", "marker", "url", "wildcard", "pre-release", "not-toml"])
def test_range_check_refuses_what_it_cannot_read_exactly(tmp_path, pyproject_text):
    """Fail closed: an extra, a marker, a URL, a wildcard or a pre-release is a change to
    review by hand, never something the check silently skips."""
    proc = run_check(tmp_path, pyproject_text, GOOD, "server")
    assert proc.returncode == 2, (proc.stdout, proc.stderr)


def test_range_check_refuses_a_pre_release_in_the_lock(tmp_path):
    proc = run_check(tmp_path, PYPROJECT, GOOD.replace("fastapi==0.140.7", "fastapi==0.140.8rc1"),
                     "server")
    assert proc.returncode == 2 and "not a plain release" in proc.stderr, proc.stderr


def test_range_check_refuses_a_lock_pin_without_a_sha256_hash(tmp_path):
    """The stack's lock stays exact pins with SHA-256 hashes (Task 2.8 merge ruling): the
    range check reads it with the same reader and refuses an unhashed pin."""
    lock = GOOD.replace("wheel==0.48.0 \\\n    --hash=sha256:" + "a" * 64 + "\n", "wheel==0.48.0\n")
    proc = run_check(tmp_path, PYPROJECT, lock, "server")
    assert proc.returncode == 2 and "has no --hash=sha256 option" in proc.stderr, proc.stderr


def test_the_shipped_file_list():
    """The package and what its build reads, and the Claude Code plugin directory for the
    workspace's seed (build/seed_marketplace.py; setuptools finds packages under src only)."""
    assert sc.read_file_list(BUILD / "components" / "compliance.files") == [
        "src/bpc", "pyproject.toml", "README.md", "LICENSE", "NOTICE",
        "deploy/constraints.txt", "plugin"]


def test_install_script_is_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_install_script_refuses_a_foreign_staging(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "COMMIT").write_text("0" * 40 + "\n")
    proc = subprocess.run(["sh", str(SCRIPT), str(src), str(tmp_path / "dest"), "1" * 40,
                           str(BUILD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1
    assert f"staged commit {'0' * 40} is not the pinned {'1' * 40}" in proc.stderr
    assert not (tmp_path / "dest").exists()


def test_install_script_checks_ranges_removes_build_tools_and_keeps_no_pip():
    text = SCRIPT.read_text()
    assert '4:) reqs=compliance.requirements.txt tools="setuptools wheel" ;;' in text
    assert ('5:client) reqs=compliance-client.requirements.txt '
            'tools="setuptools wheel packaging" ;;') in text
    assert ('python3 -I "$B/check_component_ranges.py" "$SRC/pyproject.toml" \\\n'
            '    "$B/components/$reqs" --extra server') in text
    assert "--require-hashes --only-binary=:all: --no-deps" in text
    assert "--no-build-isolation --no-deps --no-index" in text
    assert "pip uninstall --yes $tools pip\n" in text
    assert '[ -z "$left" ] || die "a build tool is still in the venv: $left"' in text
    # The server's modules import with the venv's Python before the stage ends.
    assert "import bpc.server.app, bpc.server.cli" in text


# --- bpc in the workspace image -----------------------------------------------------------------


def blocks(path: Path) -> dict[str, str]:
    """Each locked package's lines: its wheel names, its pin and its hashes."""
    found = re.findall(r"^(# ([a-z0-9-]+): aarch64 \S+\.whl; x86_64 \S+\.whl\n\2==\S+ \\\n"
                       r"(?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)", path.read_text(), re.M)
    return {name: block for block, name in found}


def test_the_client_lock_is_the_server_lock_without_the_servers_packages():
    client, server = blocks(CLIENT_REQS), blocks(REQS)
    assert set(client) == {"cffi", "cryptography", "packaging", "pycparser", "setuptools",
                           "wheel"}
    assert set(ccp.locked_pins(CLIENT_REQS)) == set(client)
    for name, block in client.items():
        assert block == server[name], f"{name} is not what bpcd's venv has"


def test_the_client_lock_meets_the_base_ranges(tmp_path):
    (tmp_path / "pyproject.toml").write_text(pyproject(DECLARED))
    proc = subprocess.run([sys.executable, "-I", str(CHECK), str(tmp_path / "pyproject.toml"),
                           str(CLIENT_REQS)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "3 declared requirements (build-system, dependencies) are met" in proc.stdout


def test_the_workspace_image_builds_bpc_from_the_locked_commit_and_puts_it_on_path():
    text = WORKSPACE.read_text()
    flat = re.sub(r"\s+", " ", text.replace("\\\n", " "))
    assert re.findall(r"^ARG COMPLIANCE_COMMIT=([0-9a-f]{40})$", text, re.M) == [COMMIT]
    assert ('sh /tmp/bp-build/components/compliance.sh /tmp/bp-src/compliance /opt/bp/compliance '
            '"$COMPLIANCE_COMMIT" /tmp/bp-build client') in flat
    copy = flat.index("COPY --from=plugins /opt/bp/compliance /opt/bp/compliance")
    link = flat.index("ln -s /opt/bp/compliance/venv/bin/bpc /usr/local/bin/bpc;")
    assert copy < link < flat.index("/usr/local/bin/bpc dossier --help >/dev/null;")
    assert "/opt/bp/libexec/bp-bpc-link" in flat


def client_source(tmp_path: Path, digest: str) -> Path:
    """A staged component whose plugin pins the digest "a"*64 and whose own is DIGEST."""
    src = tmp_path / "src"
    (src / "plugin" / "lib").mkdir(parents=True)
    (src / "COMMIT").write_text("1" * 40 + "\n")
    (src / "pyproject.toml").write_text(pyproject(DECLARED))
    (src / "plugin" / "bpc.lock").write_text(f"tag v0.3.0\nsource-sha256 {'a' * 64}\n")
    (src / "plugin" / "lib" / "source_digest.py").write_text(f"print({digest!r})\n")
    return src


def run_script(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True,
                          timeout=60, env=env)


def test_the_client_install_refuses_a_source_its_plugin_does_not_pin(tmp_path):
    src, dest = client_source(tmp_path, "b" * 64), tmp_path / "dest"
    proc = run_script(str(src), str(dest), "1" * 40, str(BUILD), "client")
    assert proc.returncode == 1
    assert f"the staged source has sha256 {'b' * 64}, but its plugin pins {'a' * 64}" in proc.stderr
    assert not dest.exists()


FAKE_PYTHON = """\
#!/bin/sh
# python3 for compliance.sh without a network: the two checks run, the venv and pip are stand-ins.
case "$*" in
  *check_component_ranges.py*|*source_digest.py*) exec {real} "$@" ;;
  *"-m venv "*) for d; do :; done; mkdir -p "$d/bin" "$d/lib"; cp "$0" "$d/bin/python3" ;;
  *"pip install"*--no-index*)
    for c in {commands}; do printf '#!/bin/sh\\n' >"${{0%/*}}/$c"; chmod 755 "${{0%/*}}/$c"; done ;;
esac
"""


def test_the_client_venv_has_no_server_command(tmp_path):
    """The package's wheel brings bpcd too; without the server's packages it can only fail."""
    src, dest, fake = client_source(tmp_path, "a" * 64), tmp_path / "dest", tmp_path / "fake"
    (src / "LICENSE").write_text("x\n")
    (src / "NOTICE").write_text("x\n")
    fake.mkdir()
    (fake / "python3").write_text(FAKE_PYTHON.format(real=sys.executable,
                                                     commands="bpc bpc-hook bpcd bp-audit"))
    (fake / "python3").chmod(0o755)
    proc = subprocess.run(["sh", str(SCRIPT), str(src), str(dest), "1" * 40, str(BUILD), "client"],
                          capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}"})
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in (dest / "venv" / "bin").iterdir()) == [
        "bp-audit", "bpc", "bpc-hook", "python3"]
    assert (dest / "launcher-key").read_text() == f"v0.3.0-{'a' * 64}\n"


def test_the_install_script_knows_only_the_client_as_a_part(tmp_path):
    proc = run_script(str(tmp_path), str(tmp_path / "dest"), "1" * 40, str(BUILD), "all")
    assert proc.returncode == 1 and "BUILD_DIR [client]" in proc.stderr


BUILD_TOOLS = {"setuptools", "wheel", "packaging"}


def constraint_problems(lock: Path, constraints: str) -> list[str]:
    """Where the client's lock differs from the versions the component itself was released with
    (deploy/constraints.txt, which the plugin's launcher installs). The build tools are the
    image's own choice and not in that file."""
    want = {}
    for line in constraints.splitlines():
        if line.strip() and not line.startswith("#"):
            name, version = line.split("==")
            want[re.sub(r"[-_.]+", "-", name.strip()).lower()] = version.strip()
    have = {n: v for n, v in ccp.locked_pins(lock).items() if n not in BUILD_TOOLS}
    return [f"{n}: the client lock has {v}, the component {want.get(n, 'none')}"
            for n, v in sorted(have.items()) if want.get(n) != v]


def test_a_client_lock_that_differs_from_the_constraints_is_found():
    pins = ccp.locked_pins(CLIENT_REQS)
    same = "".join(f"{n}=={v}\n" for n, v in pins.items() if n not in BUILD_TOOLS)
    assert constraint_problems(CLIENT_REQS, "# x\n" + same + "PyYAML==6.0.3\n") == []
    assert constraint_problems(CLIENT_REQS, same.replace(
        f"cryptography=={pins['cryptography']}", "cryptography==99.0")) == [
        f"cryptography: the client lock has {pins['cryptography']}, the component 99.0"]
    assert constraint_problems(CLIENT_REQS, same.replace(f"cffi=={pins['cffi']}\n", "")) == [
        f"cffi: the client lock has {pins['cffi']}, the component none"]


def test_the_client_lock_is_what_the_staged_component_was_released_with():
    """A dependency that a new release moves or adds fails here, before an image is built: its
    version against deploy/constraints.txt, a new one against the ranges of pyproject.toml."""
    src = REPO_ROOT / ".build" / "components" / "compliance"
    if not (src / "deploy" / "constraints.txt").is_file():
        pytest.skip("compliance is not staged (.build/components/compliance)")
    assert constraint_problems(CLIENT_REQS, (src / "deploy" / "constraints.txt").read_text()) == []
    proc = subprocess.run([sys.executable, "-I", str(CHECK), str(src / "pyproject.toml"),
                           str(CLIENT_REQS)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_the_staged_source_is_the_one_the_plugin_pins():
    """What the plugin's launcher would fetch from github.com is what the image installs."""
    src = REPO_ROOT / ".build" / "components" / "compliance"
    if not (src / "deploy" / "constraints.txt").is_file():
        pytest.skip("compliance is not staged (.build/components/compliance)")
    want = re.search(r"^source-sha256\s+(\S+)$", (src / "plugin/bpc.lock").read_text(), re.M)
    proc = subprocess.run([sys.executable, "-I", "-B", str(src / "plugin/lib/source_digest.py"),
                           str(src)], capture_output=True, text=True, timeout=60)
    assert proc.stdout.strip() == want.group(1), proc.stderr
