"""memory's install in the -node-services builder stage (Task 2.2, M3).

build/components/memory.sh stages packages/mcp-server at the components.lock commit (refusing
any other, as event-router.sh does), verifies build/components/memory.npm-cooldown against the
staged package-lock.json offline (build/check_npm_cooldown.py verify), runs `npm ci
--ignore-scripts`, builds with the lock's own tsc, prunes to production and copies only dist/,
db/, the production node_modules, package.json, LICENSE and NOTICE. npm exists only in that
stage (build/wolfi-npm.lock); the runtime stage copies the finished tree.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "build" / "components" / "memory.sh"
RECORD = REPO / "build" / "components" / "memory.npm-cooldown"
FILES = REPO / "build" / "components" / "memory.files"
DOCKERFILE = REPO / "images" / "node-services" / "Dockerfile"
CHECKER = REPO / "build" / "check_npm_cooldown.py"
STAGED = REPO / ".build" / "components" / "memory"
STAGED_LOCK = STAGED / "packages" / "mcp-server" / "package-lock.json"


def lock_commit() -> str:
    return tomllib.loads((REPO / "components.lock").read_text())["components"]["memory"]["commit"]


def stages() -> list[str]:
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text())
    return re.split(r"(?m)^FROM ", text)[1:]


def test_the_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    lock = tomllib.loads((REPO / "components.lock").read_text())["components"]["memory"]
    assert lock["build"] == "build/components/memory.sh"
    assert f"ARG MEMORY_COMMIT={lock_commit()}\n" in DOCKERFILE.read_text()


def test_the_builder_installs_memory_and_the_runtime_copies_only_the_tree():
    builder, runtime = stages()
    assert re.search(r"--mount=type=bind,from=bpcomponents,source=memory,target=/tmp/bp-src/memory"
                     r".*sh /tmp/bp-build/components/memory\.sh /tmp/bp-src/memory /opt/bp/memory\s+"
                     r"\"\$MEMORY_COMMIT\" /tmp/bp-build", builder), builder
    assert "COPY --from=builder /opt/bp/memory /opt/bp/memory" in runtime
    code = re.sub(r"(?m)^#.*$", "", runtime).replace("command -v npm", "").replace("-name npm", "")
    assert "memory.sh" not in runtime and not re.search(r"\bnpm\b", code), code


def test_the_install_script_follows_m3():
    text = SCRIPT.read_text()
    for needle in (
        'staged=$(cat "$SRC/COMMIT")',
        '[ "$staged" = "$COMMIT" ] || die',
        'python3 -I "$B/check_npm_cooldown.py" verify "$PKG/package-lock.json" '
        '"$B/components/memory.npm-cooldown"',
        "npm ci --ignore-scripts",
        "./node_modules/.bin/tsc -p tsconfig.json",
        "npm prune --omit=dev --ignore-scripts",
    ):
        assert needle in text, needle
    # Copied into the image: only these.
    assert re.findall(r'cp -R "\$WORK/([a-z_]+)" "\$DEST/', text) == ["dist", "db", "node_modules"]
    # The verify runs before any npm command (the first line, not a comment, that runs npm).
    code = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    verify = next(i for i, ln in enumerate(code) if "check_npm_cooldown.py\" verify" in ln)
    npm = next(i for i, ln in enumerate(code) if re.search(r"\bnpm (ci|prune|install)\b", ln))
    assert verify < npm, (verify, npm)


def test_the_install_script_is_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    proc = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    shellcheck = subprocess.run(["sh", "-c", "command -v shellcheck"], capture_output=True)
    if shellcheck.returncode == 0:
        proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True,
                              text=True, timeout=60)
        assert proc.returncode == 0, proc.stdout


def test_the_install_script_refuses_a_foreign_staging(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "COMMIT").write_text("0" * 40 + "\n")
    proc = subprocess.run(["sh", str(SCRIPT), str(src), str(tmp_path / "dest"), lock_commit(),
                           str(REPO / "build")], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 1
    assert "is not the pinned" in proc.stderr
    assert not (tmp_path / "dest").exists()


def test_the_record_covers_every_package_and_is_cooled():
    text = RECORD.read_text().splitlines()
    assert text[0] == "cutoff=2026-11-03" and text[1] == "scope=all", text[:2]
    # Every line: name, version, publish time, integrity; none published after the cutoff.
    for line in text[2:]:
        name, version, stamp, integrity = line.split()
        assert stamp[:10] <= "2026-11-03", line
        assert integrity.startswith("sha512-"), line


@pytest.mark.skipif(not STAGED_LOCK.is_file(), reason="memory is not staged (build/stage_component.py memory)")
def test_the_record_verifies_the_staged_lock_offline():
    staged = (STAGED / "COMMIT").read_text().strip()
    assert staged == lock_commit(), "re-run build/stage_component.py memory"
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), "verify", str(STAGED_LOCK),
                           str(RECORD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_staged_file_list_is_the_server_package_only():
    lines = [ln for ln in FILES.read_text().splitlines() if ln and not ln.startswith("#")]
    assert lines == ["packages/mcp-server/package.json", "packages/mcp-server/package-lock.json",
                     "packages/mcp-server/tsconfig.json", "packages/mcp-server/src",
                     "packages/mcp-server/db", "packages/mcp-server/LICENSE",
                     "packages/mcp-server/NOTICE"]
