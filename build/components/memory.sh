#!/bin/sh
# memory.sh: install bulletproof-memory's server package (packages/mcp-server: the governance
# HTTP server and bulletproof-memory-init) under /opt/bp/memory (Task 2.2, M3).
#
# Runs in the -node-services builder stage only, the one stage with npm (build/wolfi-npm.lock);
# the runtime stage copies the finished tree and carries no package manager.
#
# Usage:
#   memory.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py memory)
#     DEST       install root, /opt/bp/memory
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. build/check_npm_cooldown.py verify, offline: every package the staged package-lock.json
#      locks is in build/components/memory.npm-cooldown with the same sha512 integrity and was
#      published at least 14 days before this build.
#   3. npm ci --ignore-scripts from that lock: every tarball checked against its integrity, no
#      lifecycle script of any package run.
#   4. The lock's own TypeScript compiler builds dist/; then npm prune --omit=dev.
#   5. dist/, db/, the production node_modules, package.json, LICENSE and NOTICE are copied to
#      DEST; nothing of the development tree is.
#   6. bulletproof-memory-init answers --help with the stack's Node.
#
# Known gap (reported for Task 2.2, not bridged): better-sqlite3, a production dependency of
# the proof engine, is a native addon whose binding its install script would fetch or compile.
# With --ignore-scripts no binding is built, so this tree serves bulletproof-memory-init (pg
# only) but not a server with PROOF_STATE_DIR set. The script says so on its last line.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'memory.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: memory.sh SRC DEST COMMIT BUILD_DIR"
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

PKG=$SRC/packages/mcp-server
python3 -I "$B/check_npm_cooldown.py" verify "$PKG/package-lock.json" "$B/components/memory.npm-cooldown"

[ ! -e "$DEST" ] || die "$DEST already exists"
WORK=$(mktemp -d /tmp/bp-memory.XXXXXX)
cp -R "$PKG/." "$WORK/"
cd "$WORK"
npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false \
  npm ci --ignore-scripts --no-audit --no-fund
./node_modules/.bin/tsc -p tsconfig.json
[ -f dist/index.js ] && [ -f dist/store-init.js ] || die "the build made no dist/index.js or dist/store-init.js"
npm_config_update_notifier=false npm prune --omit=dev --ignore-scripts --no-audit --no-fund
for dev in typescript vitest tsx fast-check; do
  [ ! -e "node_modules/$dev" ] || die "a development package survived the prune: $dev"
done

mkdir -p "$DEST"
cp -R "$WORK/dist" "$DEST/dist"
cp -R "$WORK/db" "$DEST/db"
cp -R "$WORK/node_modules" "$DEST/node_modules"
cp "$WORK/package.json" "$WORK/LICENSE" "$WORK/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
cd /
rm -rf "$WORK"

node "$DEST/dist/store-init.js" --help >/dev/null || die "bulletproof-memory-init does not run"
if [ -e "$DEST/node_modules/better-sqlite3/build/Release/better_sqlite3.node" ]; then
  echo "memory.sh: installed at $COMMIT; better-sqlite3's binding is present"
else
  echo "memory.sh: installed at $COMMIT; better-sqlite3 has no binding (--ignore-scripts): the proof engine cannot open its database"
fi
