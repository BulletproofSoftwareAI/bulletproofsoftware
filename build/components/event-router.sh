#!/bin/sh
# event-router.sh: install bulletproof-event-router under /opt/bp/event-router.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv); the runtime stage copies the finished tree and carries no pip.
#
# Usage:
#   event-router.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py event-router)
#     DEST       install root, /opt/bp/event-router
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins must match build/components/event-router.requirements.txt,
#      apart from the reviewed lines in event-router.overrides.
#   3. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by
#      SHA-256), then `pip check`, then pip itself is uninstalled from the venv.
#   4. The app, the component's taxonomy.yaml, its events/v1 contract (GET
#      /contracts/events/v1 serves it), LICENSE and NOTICE are copied in,
#      app/static is created (the app creates it at import otherwise, which fails
#      on the read-only root), and the code is byte-compiled.
#   5. The app must import with the venv's Python.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'event-router.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: event-router.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py event-router)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py event-router"

python3 -I "$B/check_component_pins.py" "$SRC/requirements.txt" \
  "$B/components/event-router.requirements.txt" "$B/components/event-router.overrides"

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/event-router.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
left=$(find "$DEST/venv" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

cp -R "$SRC/app" "$DEST/app"
mkdir "$DEST/app/static"
mkdir "$DEST/config"
cp "$SRC/config.example/taxonomy.yaml" "$DEST/config/taxonomy.yaml"
mkdir "$DEST/contracts"
cp "$SRC/contracts/events-v1.schema.json" "$DEST/contracts/"
cp "$SRC/LICENSE" "$SRC/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/app" "$DEST/venv/lib" >/dev/null

# The app imports with the venv (module-level code only; the database opens at start).
(cd / && EVENTS_DIR="$DEST/config" "$PY" -I -c "
import sys
sys.path.insert(0, '$DEST')
import app.main, pydantic, uvicorn
print('event-router.sh: app', app.main.__version__, 'imports; pydantic', pydantic.VERSION,
      '; uvicorn', uvicorn.__version__)
")
