#!/bin/sh
# a2a-gateway.sh: install bulletproof-a2a-gateway under /opt/bp/a2a-gateway.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv); the runtime stage copies the finished tree and carries no pip.
#
# Usage:
#   a2a-gateway.sh SRC DEST COMMIT BUILD_DIR AAB_SRC
#     SRC        the staged source (build/stage_component.py a2a-gateway)
#     DEST       install root, /opt/bp/a2a-gateway
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#     AAB_SRC    the staged authz-broker source (build/stage_component.py authz-broker)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins (uv's hash-pinned requirements.txt) must match
#      build/components/a2a-gateway.requirements.txt, apart from the reviewed
#      lines in a2a-gateway.overrides (one: the authz broker's source pin, left
#      out of the venv); and that lock must match its wheel record,
#      a2a-gateway.wheels.json (build/lock_pypi.py --verify: every hash a recorded
#      wheel, uploaded on or before the cutoff).
#   3. Since v1.4.0 (G6) the component pins bulletproof-authz-broker as a GitHub
#      archive of one commit (its page-read route, src/web_read.py, imports
#      aab.pep.web). requirements.txt must hold exactly one such line, naming
#      BulletproofSoftwareAI/bulletproof-authz-broker, and AAB_SRC/COMMIT must be that
#      commit: the aab package is taken from the staged broker source (fetched at its
#      components.lock commit and checked by build/stage_component.py), never from
#      the archive.
#   4. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by
#      SHA-256), then `pip check`, then pip itself is uninstalled from the venv.
#      The aab package (AAB_SRC/src/aab) goes into the venv's site-packages, and
#      the broker's LICENSE and COMMIT into DEST/authz-broker.
#   5. The package src/, LICENSE and NOTICE are copied in, with the stack's own
#      agent registry (build/components/a2a-gateway.registry.yaml) as
#      registry/capabilities.yaml, and the code is byte-compiled.
#   6. The app must import with the venv's Python and that registry, and so must
#      aab.pep.web, the broker's web adapter.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'a2a-gateway.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 5 ] || die "usage: a2a-gateway.sh SRC DEST COMMIT BUILD_DIR AAB_SRC"
SRC=$1
DEST=$2
COMMIT=$3
B=$4
AAB_SRC=$5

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

# The authz broker's source pin: one line, this repository, one full commit, which must be
# the commit of the staged broker source the aab package is copied from.
AAB_URL_RE='^bulletproof-authz-broker @ https://github\.com/BulletproofSoftwareAI/bulletproof-authz-broker/archive/[0-9a-f]\{40\}\.tar\.gz \\$'
[ "$(grep -c '^bulletproof-authz-broker' "$SRC/requirements.txt")" -eq 1 ] \
  || die "requirements.txt must pin bulletproof-authz-broker exactly once"
aab_line=$(grep "$AAB_URL_RE" "$SRC/requirements.txt") \
  || die "requirements.txt pins bulletproof-authz-broker in another form than its GitHub archive at one commit"
aab_commit=$(printf '%s\n' "$aab_line" | sed 's|^.*/archive/\([0-9a-f]*\)\.tar\.gz .*$|\1|')
[ -f "$AAB_SRC/COMMIT" ] || die "no staged authz-broker source at $AAB_SRC (run: python3 build/stage_component.py authz-broker)"
aab_staged=$(cat "$AAB_SRC/COMMIT")
[ "$aab_staged" = "$aab_commit" ] || die "the staged authz-broker is $aab_staged, a2a-gateway pins $aab_commit; components.lock must pin authz-broker at the gateway's commit"
[ -f "$AAB_SRC/src/aab/pep/web.py" ] || die "the staged authz-broker has no src/aab/pep/web.py"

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

# The broker's aab package, as pip would have placed it (its dependencies are pins above).
purelib=$("$PY" -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
case $purelib in
  "$DEST"/venv/*) ;;
  *) die "the venv's site-packages ($purelib) is not under $DEST/venv" ;;
esac
[ ! -e "$purelib/aab" ] || die "the venv already holds an aab package"
cp -R "$AAB_SRC/src/aab" "$purelib/aab"
mkdir "$DEST/authz-broker"
cp "$AAB_SRC/LICENSE" "$DEST/authz-broker/LICENSE"
printf '%s\n' "$aab_commit" > "$DEST/authz-broker/COMMIT"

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
import src.main, src.agents, src.web_read, pydantic, uvicorn
import aab, aab.pep.web
assert aab.pep.web.__file__.startswith('$DEST/venv/'), aab.pep.web.__file__
print('a2a-gateway.sh: app', src.main.SERVICE_VERSION, 'imports with',
      len(src.agents.list_agents()), 'agents registered; pydantic', pydantic.VERSION,
      '; uvicorn', uvicorn.__version__, '; aab', aab.__version__, '(web adapter)')
")
