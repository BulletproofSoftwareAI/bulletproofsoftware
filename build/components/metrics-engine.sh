#!/bin/sh
# metrics-engine.sh: install bulletproof-metrics-engine under /opt/bp/metrics-engine.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv); the runtime stage copies the finished tree and carries no pip.
#
# Usage:
#   metrics-engine.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py metrics-engine)
#     DEST       install root, /opt/bp/metrics-engine
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins must match build/components/metrics-engine.requirements.txt,
#      apart from the reviewed lines in metrics-engine.overrides.
#   3. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by
#      SHA-256), then `pip check`, then pip itself is uninstalled from the venv.
#   4. The app (its templates included), LICENSE and NOTICE are copied in,
#      app/static is created (the app creates it at import otherwise, which fails
#      on the read-only root), and the code is byte-compiled.
#   5. The app must import with the venv's Python and the stack's settings. The
#      import opens no database: the store opens in the app's lifespan, at start.
#      Its pull must still read its router token through app.ingest.router_token(),
#      the function /opt/bp/libexec/metrics-engine-serve replaces with a read through
#      the one secret reader (the component's own read is a plain file read).
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'metrics-engine.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: metrics-engine.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py metrics-engine)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py metrics-engine"

python3 -I "$B/check_component_pins.py" "$SRC/requirements.txt" \
  "$B/components/metrics-engine.requirements.txt" "$B/components/metrics-engine.overrides"

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/metrics-engine.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
left=$(find "$DEST/venv" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

[ -f "$SRC/app/templates/dashboard.html" ] || die "the staged app has no templates/dashboard.html"
[ ! -e "$SRC/app/static" ] || die "the staged app already has app/static; review what it serves"
cp -R "$SRC/app" "$DEST/app"
mkdir "$DEST/app/static"
cp "$SRC/LICENSE" "$SRC/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/app" "$DEST/venv/lib" >/dev/null

# The app imports with the venv and the stack's settings (module-level code only).
(cd / && SQLITE_PATH=/data/metrics-engine/metrics.sqlite EVENT_ROUTER_URL=http://event-router:8180 \
  "$PY" -I -c "
import inspect, sys
sys.path.insert(0, '$DEST')
import app.main, app.ingest, pydantic, uvicorn
from app.config import Config
assert str(Config.SQLITE_PATH) == '/data/metrics-engine/metrics.sqlite', Config.SQLITE_PATH
assert callable(app.ingest.router_token), 'app.ingest.router_token is gone'
assert issubclass(app.ingest.RouterAuthError, Exception), 'app.ingest.RouterAuthError is gone'
assert 'token = router_token()' in inspect.getsource(app.ingest.sync_from_router), \
    'sync_from_router no longer reads its token through router_token()'
print('metrics-engine.sh: app', app.__version__, 'imports; pydantic', pydantic.VERSION,
      '; uvicorn', uvicorn.__version__)
")
