#!/bin/sh
# docs-portal.sh: install bulletproof-docs-portal under /opt/bp/docs-portal.
#
# Runs in the python-services builder stage only (it needs ensurepip to make the
# venv); the runtime stage copies the finished tree and carries no pip. The
# builder stage has WeasyPrint's system libraries (build/wolfi-weasyprint.lock),
# so step 5 renders a real PDF.
#
# Usage:
#   docs-portal.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py docs-portal)
#     DEST       install root, /opt/bp/docs-portal
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. The component's own pins must match build/components/docs-portal.requirements.txt
#      (build/components/docs-portal.overrides lists no change).
#   3. A venv on the stack's Python, filled with pip --require-hashes
#      --only-binary=:all: --no-deps from that file (every wheel pinned by
#      SHA-256), then `pip check`, then pip itself is uninstalled from the venv.
#   4. app.py, LICENSE and NOTICE are copied in, and the code is byte-compiled.
#   5. The app imports with the venv's Python (WeasyPrint loads Pango, HarfBuzz and
#      fontconfig at import), and a page rendered through the portal's own
#      no-fetch fetcher gives a PDF that embeds a Liberation font: the libraries,
#      fontconfig and the font package all work, not only load.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'docs-portal.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: docs-portal.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py docs-portal)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py docs-portal"

python3 -I "$B/check_component_pins.py" "$SRC/requirements.txt" \
  "$B/components/docs-portal.requirements.txt" "$B/components/docs-portal.overrides"

[ ! -e "$DEST" ] || die "$DEST already exists"
python3 -I -m venv "$DEST/venv"
PY=$DEST/venv/bin/python3
PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$PY" -I -m pip install --no-cache-dir \
  --require-hashes --only-binary=:all: --no-deps \
  -r "$B/components/docs-portal.requirements.txt"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip check
PIP_DISABLE_PIP_VERSION_CHECK=1 "$PY" -I -m pip uninstall --yes pip
# cffi ships cffi/setuptools_ext.py, its hook for building C extensions with
# setuptools. Nothing here builds anything (WeasyPrint uses cffi in ABI mode,
# ffi.dlopen), and the name would trip the image's no-setuptools check, so exactly
# that module and its bytecode go; the check below then runs unchanged.
site=$("$PY" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
[ -f "$site/cffi/setuptools_ext.py" ] || die "cffi/setuptools_ext.py is not where this script expects it"
rm -f "$site/cffi/setuptools_ext.py" "$site"/cffi/__pycache__/setuptools_ext.*.pyc
left=$(find "$DEST/venv" \( -name 'pip' -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \) -print)
[ -z "$left" ] || die "pip is still in the venv: $left"

mkdir "$DEST/app"
cp "$SRC/app.py" "$DEST/app/app.py"
cp "$SRC/LICENSE" "$SRC/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
"$PY" -I -m compileall -q "$DEST/app" "$DEST/venv/lib" >/dev/null

# Import (module-level code: the token gate reads its variable, WeasyPrint loads its
# libraries), then one PDF through the same path doc_pdf uses when fetching is off.
probe=$(mktemp -d)
(cd / && DOCS_ROOT="$probe" HOME="$probe" "$PY" -I -c "
import sys
sys.path.insert(0, '$DEST/app')
import app as m, weasyprint
assert not m.PDF_FETCH, 'PDF fetching is on'
pdf = m.HTML(string='<h1>docs-portal</h1><p>Build check: Liberation text.</p>',
             url_fetcher=m._NO_FETCH).write_pdf(uncompressed_pdf=True)
assert pdf.startswith(b'%PDF-'), 'not a PDF'
assert b'Liberation' in pdf, 'the PDF embeds no Liberation font'
print('docs-portal.sh: app', m.__version__, 'imports; weasyprint', weasyprint.__version__,
      '; a PDF of', len(pdf), 'bytes embeds Liberation')
")
rm -rf "$probe"
