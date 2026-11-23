#!/bin/sh
# governance.sh: build governance's Python environment under /opt/bp/governance (Task 4.2, M4
# slice S5; docs/design.md, "conductor-kernel, ... governance ...: PyYAML, httpx, numpy,
# qdrant-client").
#
# Runs in the workspace image's builder stage only (it needs ensurepip to make the venv); the
# final stage copies the finished tree and carries no pip. The plugin's own files are not here:
# they are in the plugin seed (build/seed_marketplace.py), which Claude Code loads in place.
# This tree holds only the interpreter environment governance's hooks look for. Its default
# path, /usr/local/governance-venv (hooks/pre_tool_check_wrapper.sh at the locked tag), is a
# link to /opt/bp/governance/venv in the final stage, so no GOVERNANCE_PYTHON variable is needed.
#
# Usage:
#   governance.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py governance)
#     DEST       install root, /opt/bp/governance
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins (its requirements.txt) must match
#      build/components/governance.requirements.txt, apart from the reviewed lines in
#      governance.overrides (one: portalocker, kept at 3.2.0); the committed wheel record must prove
#      the cooldown.
#   3. A venv on the stack's Python, filled with pip --require-hashes --only-binary=:all:
#      --no-deps from that file (every wheel pinned by SHA-256), then `pip check`, then pip
#      itself is uninstalled from the venv.
#   4. The venv's libraries are byte-compiled, and the four modules governance imports
#      (yaml, httpx, numpy, qdrant_client) must import with the venv's Python.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'governance.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: governance.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py governance)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py governance"

python3 -I "$B/check_component_pins.py" "$SRC/requirements.txt" \
  "$B/components/governance.requirements.txt" "$B/components/governance.overrides"
# The cooldown, from the committed wheel record: every allowed hash is a recorded wheel
# uploaded on or before the cutoff, 14+ days before the lock date.
python3 -I "$B/lock_pypi.py" --verify "$B/components/governance.requirements.txt" "$B/components/governance.wheels.json"

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/governance.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
left=$(find "$DEST" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' -o -name '*.whl' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/venv/lib" >/dev/null

(cd / && "$PY" -I -c "
import httpx, numpy, qdrant_client, yaml
from importlib.metadata import version
print('governance.sh: the venv imports yaml', yaml.__version__, '; httpx', httpx.__version__,
      '; numpy', numpy.__version__, '; qdrant-client', version('qdrant-client'))
")
