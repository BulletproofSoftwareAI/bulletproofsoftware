#!/bin/sh
# compliance.sh: install bulletproof-compliance under /opt/bp/compliance: its server, bpcd, or
# (with "client") only its command, bpc.
#
# Runs in a builder stage only, python-services' for the server and workspace's for the client
# (it needs ensurepip to make the venv, and setuptools to build the component); the runtime
# stage copies the finished tree and carries no pip, setuptools or wheel.
#
# Usage:
#   compliance.sh SRC DEST COMMIT BUILD_DIR [client]
#     SRC        the staged source (build/stage_component.py compliance)
#     DEST       install root, /opt/bp/compliance
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#     client     install the base package from compliance-client.requirements.txt, no extra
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
#
# With "client", also: the staged source must have the digest that the plugin's bpc.lock pins
# (checked with the plugin's own source_digest.py), and the version its tag names. Then the venv
# is what the plugin's launcher (plugin/bin/bpc) would install itself, so it gets the launcher's
# mark, venv/.bpc-installed, and DEST/launcher-key holds the name of the launcher's directory for
# it, <tag>-<digest>; the terminal's start links that name to the venv (bp-bpc-link).
#
# cffi's own module cffi/setuptools_ext.py stays: it is not setuptools, and the
# image's checks name setuptools by its own names, not by prefix.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'compliance.sh: %s\n' "$*" >&2
  exit 1
}

case $#:${5-} in
  4:) reqs=compliance.requirements.txt tools="setuptools wheel" ;;
  # packaging is only what wheel needs here; bpcd's venv has it for its own packages too.
  5:client) reqs=compliance-client.requirements.txt tools="setuptools wheel packaging" ;;
  *) die "usage: compliance.sh SRC DEST COMMIT BUILD_DIR [client]" ;;
esac
SRC=$1
DEST=$2
COMMIT=$3
B=$4
WHAT=${5:-server}

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py compliance)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py compliance"

if [ "$WHAT" = server ]; then
  python3 -I "$B/check_component_ranges.py" "$SRC/pyproject.toml" \
    "$B/components/$reqs" --extra server
else
  python3 -I "$B/check_component_ranges.py" "$SRC/pyproject.toml" "$B/components/$reqs"
  tag=$(awk '$1 == "tag" { print $2; exit }' "$SRC/plugin/bpc.lock")
  want=$(awk '$1 == "source-sha256" { print $2; exit }' "$SRC/plugin/bpc.lock")
  got=$(python3 -I -B "$SRC/plugin/lib/source_digest.py" "$SRC") || die "the staged source has no digest"
  if [ -z "$want" ] || [ "$got" != "$want" ]; then
    die "the staged source has sha256 $got, but its plugin pins ${want:-nothing}"
  fi
fi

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
  -r "$B/components/$reqs"
"$PY" -I -m pip install --no-cache-dir --no-build-isolation --no-deps --no-index "$WORK/src"
"$PY" -I -m pip check
# shellcheck disable=SC2086  # a list of names from above
"$PY" -I -m pip uninstall --yes $tools pip
# By the names the three install (their packages, dist-info and entry points), not a
# prefix: cffi ships its own cffi/setuptools_ext.py, which is not setuptools.
left=$(find "$DEST/venv" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools' \
  -o -name 'setuptools-*' -o -name 'pkg_resources' -o -name '_distutils_hack' \
  -o -name 'distutils-precedence.pth' -o -name 'wheel' -o -name 'wheel-*' \) -print)
[ -z "$left" ] || die "a build tool is still in the venv: $left"

cp "$SRC/LICENSE" "$SRC/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/venv/lib" >/dev/null

if [ "$WHAT" = client ]; then
  # The package brings the server's command too, which cannot start without the server's packages.
  rm -f "$DEST/venv/bin/bpcd"
  for f in bpc bpc-hook; do
    [ -x "$DEST/venv/bin/$f" ] || die "the component installed no $f command"
  done
  (cd / && "$PY" -I -c "
import sys
from importlib.metadata import version
import bpc.cli, bpc.dossier, bpc.buildreport, cryptography.hazmat.primitives.asymmetric.ed25519
v = version('bulletproof-compliance')
assert 'v' + v == sys.argv[1], (v, 'is not the version of the tag', sys.argv[1])
print('compliance.sh: bulletproof-compliance', v, '(bpc) imports; cryptography', version('cryptography'))
" "$tag")
  : > "$DEST/venv/.bpc-installed"
  printf '%s-%s\n' "$tag" "$want" > "$DEST/launcher-key"
  exit 0
fi

[ -x "$DEST/venv/bin/bpcd" ] || die "the component installed no bpcd command"
(cd / && "$PY" -I -c "
from importlib.metadata import version
import bpc.server.app, bpc.server.cli, fastapi, uvicorn
print('compliance.sh: bulletproof-compliance', version('bulletproof-compliance'),
      'imports; fastapi', fastapi.__version__, '; uvicorn', uvicorn.__version__)
")
