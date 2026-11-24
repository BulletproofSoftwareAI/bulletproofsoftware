#!/bin/sh
# memory-dashboard.sh: install memory's dashboard under /opt/bp/memory-dashboard (Task 2.2, M8).
#
# Runs in the python-services builder stage only (it needs ensurepip to make the venv); the
# runtime stage copies the finished tree and carries no pip. The source is memory's staging
# (build/stage_component.py memory), which holds packages/dashboard next to the server.
#
# Usage:
#   memory-dashboard.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged memory source (.build/components/memory)
#     DEST       install root, /opt/bp/memory-dashboard
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The dashboard's own pins (packages/dashboard/app/requirements.txt, version-only) must
#      be in build/components/memory-dashboard.requirements.txt at their versions, apart from
#      the reviewed lines in memory-dashboard.overrides (none today); and that lock must match
#      its wheel record, memory-dashboard.wheels.json (build/lock_pypi.py --verify: every
#      hash a recorded wheel, uploaded on or before the cutoff).
#   3. A venv on the stack's Python, filled with pip --require-hashes --only-binary=:all:
#      --no-deps from that file (every wheel pinned by SHA-256), then `pip check`, then pip
#      itself is uninstalled from the venv.
#   4. Only the app's modules (app/*.py) and templates, config.yaml, LICENSE and NOTICE are
#      copied in (not the app's requirements.txt, the dashboard's Dockerfile, tests or
#      example environment), and the code is byte-compiled.
#   5. The app must import with the venv's Python and an empty environment (module-level
#      code only: no setting and no secret is needed until the launcher starts it).
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'memory-dashboard.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: memory-dashboard.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py memory)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py memory"

PKG=$SRC/packages/dashboard
APP=$PKG/app
[ -f "$APP/main.py" ] || die "the staging has no packages/dashboard/app (extend build/components/memory.files)"

python3 -I "$B/check_component_pins.py" "$APP/requirements.txt" \
  "$B/components/memory-dashboard.requirements.txt" "$B/components/memory-dashboard.overrides"
# The cooldown, from the committed wheel record: every allowed hash is a recorded wheel
# uploaded on or before the cutoff, 14+ days before the lock date.
python3 -I "$B/lock_pypi.py" --verify "$B/components/memory-dashboard.requirements.txt" "$B/components/memory-dashboard.wheels.json"

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/memory-dashboard.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
left=$(find "$DEST/venv" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

mkdir "$DEST/app"
cp "$APP"/*.py "$DEST/app/"
cp -R "$APP/templates" "$DEST/app/templates"
# v1.1.24: the pages' two scripts (Chart.js, d3) and their licences, served by the app itself
# from /static (main.py mounts it; StaticFiles refuses to start without the directory).
cp -R "$APP/static" "$DEST/app/static"
cp "$PKG/config.yaml" "$DEST/config.yaml"
cp "$PKG/LICENSE" "$DEST/LICENSE"
cp "$PKG/NOTICE" "$DEST/NOTICE"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/app" "$DEST/venv/lib" >/dev/null

# Every option memory-dashboard-serve passes exists in this uvicorn (its --help names it), so
# a uvicorn that dropped one fails here, not at the first start.
usage=$("$PY" -I -m uvicorn --help)
for option in --app-dir --host --port --workers --no-proxy-headers --no-server-header --log-level; do
  printf '%s\n' "$usage" | grep -q -e "$option" || die "uvicorn has no option $option"
done

# The app imports with the venv, nothing on sys.path but its own directory, and an empty
# environment: no *_FILE is set, so it reads no secret, and it opens no connection at import.
(cd / && env -i PATH=/usr/bin:/bin "$PY" -I -B -c "
import sys
sys.path.insert(0, '$DEST/app')
import main, fastapi, uvicorn, asyncpg
assert main.READ_TOKEN_CONFIGURED is False
print('memory-dashboard.sh: the dashboard imports; fastapi', fastapi.__version__,
      '; uvicorn', uvicorn.__version__, '; asyncpg', asyncpg.__version__)
" 2>&1)
