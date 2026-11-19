#!/bin/sh
# runtime-security.sh: install bulletproof-runtime-security under /opt/bp/runtime-security.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv); the runtime stage copies the finished tree and carries no pip.
#
# Usage:
#   runtime-security.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py runtime-security)
#     DEST       install root, /opt/bp/runtime-security
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins must match build/components/runtime-security.requirements.txt,
#      apart from the reviewed lines in runtime-security.overrides.
#   3. Every package an override leaves out (stack version "-", today qdrant-client)
#      must stay unused: the build stops if the app's code names its module at all.
#   4. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by
#      SHA-256), then `pip check`, then pip itself is uninstalled from the venv.
#   5. The app, LICENSE and NOTICE are copied in, app/static is created (the app
#      creates it at import otherwise, which fails on the read-only root), and the
#      code is byte-compiled.
#   6. The app must import with the venv's Python, and a left-out module must not.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'runtime-security.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: runtime-security.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4
OVERRIDES=$B/components/runtime-security.overrides

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py runtime-security)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py runtime-security"

python3 -I "$B/check_component_pins.py" "$SRC/requirements.txt" \
  "$B/components/runtime-security.requirements.txt" "$OVERRIDES"

# The modules of the packages left out: the override's name with - and . as _.
left_out=$(awk '!/^[[:space:]]*#/ && NF >= 4 && $3 == "-" { m = tolower($1); gsub(/[-.]/, "_", m); print m }' "$OVERRIDES") \
  || die "cannot read $OVERRIDES"
for module in $left_out; do
  case $module in
    *[!a-z0-9_]* | '') die "$OVERRIDES: unusable package name for a left-out module: $module" ;;
  esac
  if grep -rIqw -- "$module" "$SRC/app"; then
    die "the app uses $module, which the overrides leave out of the venv; review build/components/runtime-security.overrides"
  fi
done

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/runtime-security.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
# setuptools by its own names, not by prefix: cffi (cryptography needs it) ships
# cffi/setuptools_ext.py, its own build helper, which is not setuptools.
left=$(find "$DEST/venv" \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name setuptools -o -name 'setuptools-*' -o -name pkg_resources -o -name _distutils_hack -o -name '*.whl' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

cp -R "$SRC/app" "$DEST/app"
mkdir "$DEST/app/static"
cp "$SRC/LICENSE" "$SRC/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/app" "$DEST/venv/lib" >/dev/null

# The app imports with the venv (module-level code only: the databases open at start,
# and with no token set every route but /health answers 503, so nothing here serves).
(cd / && "$PY" -I -c "
import importlib.util, sys
sys.path.insert(0, '$DEST')
import app.main, numpy, pydantic, uvicorn
gone = [m for m in sys.argv[1].split() if importlib.util.find_spec(m) is not None]
if gone:
    sys.exit('runtime-security.sh: left-out modules are importable: ' + ', '.join(gone))
print('runtime-security.sh: app', app.main.__version__, 'imports; pydantic', pydantic.VERSION,
      '; numpy', numpy.__version__, '; uvicorn', uvicorn.__version__)
" "$left_out")
