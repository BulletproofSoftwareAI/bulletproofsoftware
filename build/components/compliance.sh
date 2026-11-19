#!/bin/sh
# compliance.sh: install bulletproof-compliance's server, bpcd, under /opt/bp/compliance.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv, and setuptools to build the component); the runtime stage copies the
# finished tree and carries no pip, setuptools or wheel.
#
# Usage:
#   compliance.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py compliance)
#     DEST       install root, /opt/bp/compliance
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component declares version ranges (pyproject.toml), not exact pins:
#      build/components/compliance.requirements.txt must meet every range of its
#      dependencies, its "server" extra and its build-system requires
#      (build/check_component_ranges.py).
#   3. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by SHA-256).
#   4. The component itself is built from a copy of SRC and installed with
#      --no-build-isolation --no-deps --no-index: the locked setuptools and wheel
#      build it, nothing is downloaded, and it is a real distribution, so documents
#      record its version (importlib.metadata) and venv/bin/bpcd exists.
#   5. `pip check`, then setuptools, wheel and pip are uninstalled from the venv and
#      the build fails if any of them is left.
#   6. LICENSE, NOTICE and COMMIT are copied in, the code is byte-compiled, and the
#      server modules must import with the venv's Python. The runtime stage, the one
#      bpcd runs in, then renders and seals a PDF with bpcd's own code (Dockerfile).
# cffi's own module cffi/setuptools_ext.py stays: it is not setuptools, and the
# image's checks name setuptools by its own names, not by prefix.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'compliance.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: compliance.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py compliance)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py compliance"

python3 -I "$B/check_component_ranges.py" "$SRC/pyproject.toml" \
  "$B/components/compliance.requirements.txt" --extra server

[ ! -e "$DEST" ] || die "$DEST already exists"
WORK=$(mktemp -d) || die "mktemp failed"
trap 'rm -rf "$WORK"' EXIT
# pip builds in the source tree; the staged source is a read-only bind mount.
cp -R "$SRC/." "$WORK/src"

python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1
"$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/compliance.requirements.txt"
"$PY" -I -m pip install --no-cache-dir --no-build-isolation --no-deps --no-index "$WORK/src"
"$PY" -I -m pip check
"$PY" -I -m pip uninstall --yes setuptools wheel pip
# By the names the three install (their packages, dist-info and entry points), not a
# prefix: cffi ships its own cffi/setuptools_ext.py, which is not setuptools.
left=$(find "$DEST/venv" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools' \
  -o -name 'setuptools-*' -o -name 'pkg_resources' -o -name '_distutils_hack' \
  -o -name 'distutils-precedence.pth' -o -name 'wheel' -o -name 'wheel-*' \) -print)
[ -z "$left" ] || die "a build tool is still in the venv: $left"

cp "$SRC/LICENSE" "$SRC/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/venv/lib" >/dev/null
[ -x "$DEST/venv/bin/bpcd" ] || die "the component installed no bpcd command"

(cd / && "$PY" -I -c "
from importlib.metadata import version
import bpc.server.app, bpc.server.cli, fastapi, uvicorn
print('compliance.sh: bulletproof-compliance', version('bulletproof-compliance'),
      'imports; fastapi', fastapi.__version__, '; uvicorn', uvicorn.__version__)
")
