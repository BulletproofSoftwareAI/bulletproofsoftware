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
    assert text[0] == "cutoff=2026-11-21" and text[1] == "scope=all", text[:2]
    # The one exception, the owner's ruling of 2026-12-07: cross-spawn 7.1.1 (v1.1.30's server).
    assert text[2] == ("exception=cross-spawn 7.1.1 ruling=owner-2026-12-07 "
                       "fixes=CVE-2026-137197,CVE-2026-137198,CVE-2026-137199"), text[2]
    # Every other line: name, version, publish time, integrity; none published after the
    # cutoff but the excepted package.
    for line in text[3:]:
        name, version, stamp, integrity = line.split()
        if (name, version) == ("cross-spawn", "7.1.1"):
            assert stamp == "2026-11-28T23:09:49Z", line
        else:
            assert stamp[:10] <= "2026-11-21", line
        assert integrity.startswith("sha512-"), line


@pytest.mark.skipif(not STAGED_LOCK.is_file(), reason="memory is not staged (build/stage_component.py memory)")
def test_the_record_verifies_the_staged_lock_offline():
    staged = (STAGED / "COMMIT").read_text().strip()
    assert staged == lock_commit(), "re-run build/stage_component.py memory"
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), "verify", str(STAGED_LOCK),
                           str(RECORD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_staged_file_list_is_the_server_and_the_dashboard_packages_only():
    """M3 the server's package; M8 (slice B) the dashboard's app, config and licence, which
    the -python-services builder installs (tests/build/test_memory_dashboard_build.py)."""
    lines = [ln for ln in FILES.read_text().splitlines() if ln and not ln.startswith("#")]
    assert lines == ["packages/mcp-server/package.json", "packages/mcp-server/package-lock.json",
                     "packages/mcp-server/tsconfig.json", "packages/mcp-server/src",
                     "packages/mcp-server/db", "packages/mcp-server/LICENSE",
                     "packages/mcp-server/NOTICE",
                     "packages/dashboard/app", "packages/dashboard/config.yaml",
                     "packages/dashboard/LICENSE", "packages/dashboard/NOTICE"]


# --- better-sqlite3's prebuilt binding (conductor's ruling after slice A) -----------------
#
# The proof engine opens SQLite through better-sqlite3, a native addon. npm ci runs no install
# script, so no binding is built; the builder fetches the addon's own prebuilt binding from its
# GitHub release, pinned in build/third-party.lock (size and sha256 per architecture), checks
# that the asset is for the builder's Node ABI and for glibc, unpacks only
# build/Release/better_sqlite3.node into node_modules/better-sqlite3 and opens an in-memory
# database with it. No toolchain, no Node headers and no rebuild, in any stage.

THIRD_PARTY = REPO / "build" / "third-party.lock"


def code_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def check_prebuilt(tmp_path, lock_text: str, arch: str, abi: str) -> subprocess.CompletedProcess:
    lock = tmp_path / "third-party.lock"
    lock.write_text(lock_text)
    return subprocess.run(["sh", str(SCRIPT), "--check-prebuilt", str(lock), arch, abi],
                          capture_output=True, text=True, timeout=30)


def test_the_prebuilt_matches_the_builder_s_abi_and_glibc(tmp_path):
    text = THIRD_PARTY.read_text()
    for arch in ("arm64", "amd64"):
        ok = check_prebuilt(tmp_path, text, arch, "147")
        assert ok.returncode == 0, ok.stderr
    other_abi = check_prebuilt(tmp_path, text, "arm64", "137")
    assert other_abi.returncode == 1 and "not built for Node ABI 137" in other_abi.stderr
    musl = check_prebuilt(tmp_path, text.replace("node-v147-linux-arm64", "node-v147-linuxmusl-arm64"),
                          "arm64", "147")
    assert musl.returncode == 1 and "not the glibc linux-arm64 asset" in musl.stderr
    swapped = check_prebuilt(tmp_path, text.replace("node-v147-linux-arm64", "node-v147-linux-x64", 1),
                             "arm64", "147")
    assert swapped.returncode == 1


@pytest.mark.skipif(not STAGED_LOCK.is_file(), reason="memory is not staged (build/stage_component.py memory)")
def test_the_prebuilt_version_is_the_lock_s_better_sqlite3():
    import json
    locked = json.loads(STAGED_LOCK.read_text())["packages"]["node_modules/better-sqlite3"]["version"]
    assert tomllib.loads(THIRD_PARTY.read_text())["better-sqlite3"]["version"] == locked


def test_the_build_ties_the_prebuilt_to_the_lock_and_proves_the_binding_loads():
    code = "\n".join(code_lines(SCRIPT.read_text()))
    for needle in (
        "process.versions.modules",
        '"$B/third-party.lock" better-sqlite3',
        "--member build/Release/better_sqlite3.node",
        "node_modules/better-sqlite3",
        "new Database(':memory:')",
        '"node_modules/better-sqlite3"]["version"]',
    ):
        assert needle in code, needle
    assert code.index("npm ci --ignore-scripts") < code.index("--member build/Release/better_sqlite3.node")


def test_install_scripts_stay_off_and_no_toolchain_enters_any_stage():
    script = code_lines(SCRIPT.read_text())
    (ci,) = [ln for ln in script if re.search(r"\bnpm ci\b", ln)]
    assert "--ignore-scripts" in ci
    texts = "\n".join(script) + "\n" + "\n".join(code_lines(DOCKERFILE.read_text()))
    for banned in (r"\bnpm rebuild\b", r"\bnode-gyp\b(?! 13)", r"\bgcc\b", r"\bg\+\+", r"\bmake\b",
                   r"build-base", r"--nodedir", r"node-v[0-9.]+-headers", r"\bprebuild-install\b"):
        assert not re.search(banned, texts), banned


def test_the_final_image_checks_the_binding_is_root_owned_and_read_only():
    runtime = stages()[1]
    assert "/opt/bp/memory/node_modules/better-sqlite3/build/Release/better_sqlite3.node" in runtime
    step = [s for s in re.split(r"(?m)^RUN ", runtime) if "better_sqlite3.node" in s]
    assert step and "-user 0" in step[0] and "not writable" in step[0], step


def test_nothing_is_downloaded_at_run_time():
    runtime = "\n".join(code_lines(stages()[1]))
    assert "fetch_verified" not in runtime and "curl" not in runtime and "wget" not in runtime
