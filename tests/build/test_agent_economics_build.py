"""agent-economics' install in the -node-services builder stage (v1.0.8).

build/components/agent-economics.sh follows memory.sh: the staged commit must be the pinned one,
the npm cooldown record is verified offline, `npm ci --ignore-scripts` installs from the lock,
the lock's own tsc builds, and only dist/, migrations/, the production node_modules,
package.json, LICENSE and NOTICE are copied. The component's own web dashboard stays out.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "build" / "components" / "agent-economics.sh"
RECORD = REPO / "build" / "components" / "agent-economics.npm-cooldown"
FILES = REPO / "build" / "components" / "agent-economics.files"
DOCKERFILE = REPO / "images" / "node-services" / "Dockerfile"


def entry() -> dict:
    return tomllib.loads((REPO / "components.lock").read_text())["components"]["agent-economics"]


def stages() -> list[str]:
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text())
    return re.split(r"(?m)^FROM ", text)[1:]


def test_the_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    assert entry()["build"] == "build/components/agent-economics.sh"
    assert f"ARG AGENT_ECONOMICS_COMMIT={entry()['commit']}\n" in DOCKERFILE.read_text()


def test_the_builder_installs_it_and_the_runtime_copies_only_the_tree():
    builder, runtime = stages()
    assert re.search(
        r"--mount=type=bind,from=bpcomponents,source=agent-economics,"
        r"target=/tmp/bp-src/agent-economics.*sh /tmp/bp-build/components/agent-economics\.sh "
        r"/tmp/bp-src/agent-economics\s+/opt/bp/agent-economics \"\$AGENT_ECONOMICS_COMMIT\" "
        r"/tmp/bp-build", builder), builder
    assert "COPY --from=builder /opt/bp/agent-economics /opt/bp/agent-economics" in runtime
    assert "agent-economics.sh" not in runtime


def test_the_install_script_checks_before_it_installs():
    text = re.sub(r"(?m)^#.*$", "", SCRIPT.read_text())
    order = ['[ "$staged" = "$COMMIT" ] || die', "check_npm_cooldown.py\" verify",
             "npm ci --ignore-scripts", ".bin/tsc", "npm prune --omit=dev", '"$DEST/dist"']
    places = [text.index(needle) for needle in order]
    assert places == sorted(places)
    assert SCRIPT.stat().st_mode & 0o111
    assert "dist/dashboard" in text and "-name '*.node'" in text


@pytest.mark.parametrize("path, refused", [
    ("api/server.js", False), ("api/latest.js", False), ("api/cost.test.js", True),
    ("api/cost.spec.js.map", True), ("api/__tests__/cost.js", True), ("tests/cost.js", True),
    ("test/cost.js", True)])
def test_a_build_with_compiled_tests_is_refused(tmp_path, path, refused):
    lines = [line for line in SCRIPT.read_text().splitlines() if "tests" in line and "dist" in line
             or '"$tests"' in line]
    made = tmp_path / "dist" / path
    made.parent.mkdir(parents=True)
    made.write_text("x")
    proc = subprocess.run(["sh", "-euc", "\n".join(['die() { echo "$*" >&2; exit 1; }', *lines])],
                          cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == refused and ("compiled tests" in proc.stderr) == refused, proc.stderr


def test_the_cooldown_record_covers_real_packages_with_integrity():
    rows = [line for line in RECORD.read_text().splitlines() if line and not line.startswith("#")]
    assert len(rows) > 200 and sum("sha512-" in row for row in rows) > 200


def test_only_the_source_the_build_needs_is_staged():
    wanted = {line for line in FILES.read_text().splitlines() if line and line[0] != "#"}
    assert wanted == {"package.json", "package-lock.json", "tsconfig.json", "src", "migrations",
                      "LICENSE", "NOTICE"}


def test_the_measure_workflow_stages_it():
    text = (REPO / ".github" / "workflows" / "measure.yml").read_text()
    assert "build/stage_component.py agent-economics\n" in text
