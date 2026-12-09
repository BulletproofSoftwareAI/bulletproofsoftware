#!/bin/sh
# authz-broker.sh: install bulletproof-authz-broker under /opt/bp/authz-broker.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv); the runtime stage copies the finished tree and carries no pip.
#
# Usage:
#   authz-broker.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py authz-broker)
#     DEST       install root, /opt/bp/authz-broker
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins (uv's hash-pinned requirements.txt) must match
#      build/components/authz-broker.requirements.txt, apart from the reviewed
#      lines in authz-broker.overrides; and that lock must match its wheel record,
#      authz-broker.wheels.json (build/lock_pypi.py --verify: every hash a recorded
#      wheel, uploaded on or before the cutoff).
#   3. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by
#      SHA-256), then `pip check`, then pip itself is uninstalled from the venv.
#   4. The aab package (src/aab) and LICENSE are copied in, with the stack's starter
#      policy (build/components/authz-broker.policy.yaml) as etc/policy.yaml, and the
#      code is byte-compiled.
#   5. The package must import with the venv's Python, and the starter policy must load
#      through the broker's own policy loader (it refuses an invalid policy).
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'authz-broker.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: authz-broker.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py authz-broker)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py authz-broker"

python3 -I "$B/check_component_pins.py" "$SRC/requirements.txt" \
  "$B/components/authz-broker.requirements.txt" "$B/components/authz-broker.overrides"
# The cooldown, from the committed wheel record: every allowed hash is a recorded
# wheel uploaded on or before the cutoff, 14+ days before the lock date.
python3 -I "$B/lock_pypi.py" --verify "$B/components/authz-broker.requirements.txt" "$B/components/authz-broker.wheels.json"

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/authz-broker.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
# setuptools by its own names, not by prefix: cffi (cryptography needs it) ships
# cffi/setuptools_ext.py, its own build helper, which is not setuptools.
left=$(find "$DEST/venv" \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name setuptools -o -name 'setuptools-*' -o -name pkg_resources -o -name _distutils_hack -o -name '*.whl' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

mkdir "$DEST/src" "$DEST/etc"
cp -R "$SRC/src/aab" "$DEST/src/aab"
cp "$B/components/authz-broker.policy.yaml" "$DEST/etc/policy.yaml"
cp "$SRC/LICENSE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/src" "$DEST/venv/lib" >/dev/null

# The package imports with the venv (module-level code only: the key, tokens and ledger
# are read when the app is built, at start), and the starter policy loads.
(cd / && "$PY" -I -c "
import sys
sys.path.insert(0, '$DEST/src')
import aab, aab.server, aab.policy, cryptography, pydantic, uvicorn
policy = aab.policy.load_policy('$DEST/etc/policy.yaml')
print('authz-broker.sh: aab', aab.__version__, 'imports; starter policy', policy.version,
      'loads; cryptography', cryptography.__version__, '; pydantic', pydantic.VERSION,
      '; uvicorn', uvicorn.__version__)
")
