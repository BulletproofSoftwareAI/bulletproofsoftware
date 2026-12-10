#!/bin/sh
# a2a-gateway.sh: install bulletproof-a2a-gateway under /opt/bp/a2a-gateway.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv); the runtime stage copies the finished tree and carries no pip.
#
# Usage:
#   a2a-gateway.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py a2a-gateway)
#     DEST       install root, /opt/bp/a2a-gateway
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins (uv's hash-pinned requirements.txt) must match
#      build/components/a2a-gateway.requirements.txt, apart from the reviewed
#      lines in a2a-gateway.overrides (none today); and that lock must match its
#      wheel record, a2a-gateway.wheels.json (build/lock_pypi.py --verify: every
#      hash a recorded wheel, uploaded on or before the cutoff).
#   3. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by
#      SHA-256), then `pip check`, then pip itself is uninstalled from the venv.
#   4. The package src/, LICENSE and NOTICE are copied in, with the stack's own
#      agent registry (build/components/a2a-gateway.registry.yaml) as
#      registry/capabilities.yaml, and the code is byte-compiled.
#   5. The app must import with the venv's Python and that registry.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'a2a-gateway.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: a2a-gateway.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py a2a-gateway)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py a2a-gateway"

python3 -I "$B/check_component_pins.py" "$SRC/requirements.txt" \
  "$B/components/a2a-gateway.requirements.txt" "$B/components/a2a-gateway.overrides"
# The cooldown, from the committed wheel record: every allowed hash is a recorded
# wheel uploaded on or before the cutoff, 14+ days before the lock date.
python3 -I "$B/lock_pypi.py" --verify "$B/components/a2a-gateway.requirements.txt" "$B/components/a2a-gateway.wheels.json"

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/a2a-gateway.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
# setuptools by its own names, not by prefix: cffi (cryptography needs it, since v1.2.17)
# ships cffi/setuptools_ext.py, its own build helper, which is not setuptools.
left=$(find "$DEST/venv" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name setuptools -o -name 'setuptools-*' -o -name pkg_resources -o -name _distutils_hack -o -name '*.whl' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

cp -R "$SRC/src" "$DEST/src"
mkdir "$DEST/registry"
cp "$B/components/a2a-gateway.registry.yaml" "$DEST/registry/capabilities.yaml"
cp "$SRC/LICENSE" "$SRC/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/src" "$DEST/venv/lib" >/dev/null

# The app imports with the venv and the stack's registry (module-level code only: the
# registry is loaded and checked at import; no key is needed until a request arrives).
(cd / && A2A_REGISTRY_PATH="$DEST/registry/capabilities.yaml" "$PY" -I -c "
import sys
sys.path.insert(0, '$DEST')
import src.main, src.agents, pydantic, uvicorn
print('a2a-gateway.sh: app', src.main.SERVICE_VERSION, 'imports with',
      len(src.agents.list_agents()), 'agents registered; pydantic', pydantic.VERSION,
      '; uvicorn', uvicorn.__version__)
")
