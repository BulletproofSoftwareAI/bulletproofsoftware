#!/bin/sh
# memory.sh: install bulletproof-memory's server package (packages/mcp-server: the governance
# HTTP server and bulletproof-memory-init) under /opt/bp/memory (Task 2.2, M3).
#
# Runs in the -node-services builder stage only, the one stage with npm (build/wolfi-npm.lock);
# the runtime stage copies the finished tree and carries no package manager.
#
# Usage:
#   memory.sh SRC DEST COMMIT BUILD_DIR
#   memory.sh --check-prebuilt THIRD_PARTY_LOCK PACKAGE_LOCK
#     (the prebuilt binding's pin check alone, as step 5 runs it; tests/build)
#     SRC        the staged source (build/stage_component.py memory)
#     DEST       install root, /opt/bp/memory
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. build/check_npm_cooldown.py verify, offline: every package the staged package-lock.json
#      locks is in build/components/memory.npm-cooldown with the same sha512 integrity and was
#      published at least 14 days before this build, but for a package the owner's exception
#      names (check_npm_cooldown.py, EXCEPTIONS: cross-spawn 7.1.1, 2026-12-07).
#   3. npm ci --ignore-scripts from that lock: every tarball checked against its integrity, no
#      lifecycle script of any package run.
#   4. The lock's own TypeScript compiler builds dist/; then npm prune --omit=dev.
#   5. better-sqlite3's binding (the proof engine's SQLite, a native addon; conductor's
#      ruling, 2026-11-17: its own prebuilt binding, pinned, nothing compiled). From 13.0.0
#      the npm package itself carries Node-API prebuilds for glibc Linux
#      (prebuilds/linux-<x64|arm64>.node, one binary for every Node version) and has no
#      install script. The pin in build/third-party.lock is that package's registry tarball,
#      by size and sha256, and its version must equal the package-lock's better-sqlite3.
#      There must be no build/ directory (the loader would prefer a compiled binding).
#      fetch_verified.py unpacks only package/prebuilds/linux-<arch>.node of the pinned
#      tarball; npm's copy must be byte-identical to it; every other prebuild is removed, so
#      the binding that loads is the one checked. No script from either archive runs. An
#      in-memory database must open.
#   6. dist/, db/, the production node_modules, package.json, LICENSE and NOTICE are copied to
#      DEST; nothing of the development tree is.
#   7. bulletproof-memory-init answers --help with the stack's Node.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'memory.sh: %s\n' "$*" >&2
  exit 1
}

# The third-party lock's better-sqlite3 pin must be the registry tarball of exactly the
# version PACKAGE_LOCK locks, one archive for every architecture (its prebuilds are Node-API,
# so there is no Node ABI to match).
check_prebuilt() {
  python3 -I - "$1" "$2" <<'EOF'
import json, sys, tomllib
lock, package_lock = sys.argv[1], sys.argv[2]
entry = tomllib.load(open(lock, "rb"))["better-sqlite3"]
version = entry["version"]
packages = json.load(open(package_lock))["packages"]
copies = sorted(k for k in packages if k == "node_modules/better-sqlite3" or k.endswith("/node_modules/better-sqlite3"))
if copies != ["node_modules/better-sqlite3"]:
    sys.exit(f"memory.sh: the package-lock must lock exactly one better-sqlite3, at node_modules/; it has {copies}")
locked = packages["node_modules/better-sqlite3"]["version"]
if locked != version:
    sys.exit(f"memory.sh: memory locks better-sqlite3 {locked}, build/third-party.lock pins "
             f"{version}: review the prebuilt pin")
if set(entry["files"]) != {"noarch"}:
    sys.exit("memory.sh: the better-sqlite3 pin must be one noarch file, the npm tarball")
url = entry["files"]["noarch"]["url"]
if url != f"https://registry.npmjs.org/better-sqlite3/-/better-sqlite3-{version}.tgz":
    sys.exit(f"memory.sh: the pinned better-sqlite3 file {url} is not the registry tarball of {version}")
EOF
}

if [ "$#" -eq 3 ] && [ "$1" = "--check-prebuilt" ]; then
  check_prebuilt "$2" "$3"
  exit 0
fi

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
if ! { [ -f dist/index.js ] && [ -f dist/store-init.js ]; }; then
  die "the build made no dist/index.js or dist/store-init.js"
fi
npm_config_update_notifier=false npm prune --omit=dev --ignore-scripts --no-audit --no-fund
for dev in typescript vitest tsx fast-check; do
  [ ! -e "node_modules/$dev" ] || die "a development package survived the prune: $dev"
done

case $(uname -m) in
  aarch64 | arm64) ARCH=arm64 PREBUILD=linux-arm64.node ;;
  x86_64 | amd64) ARCH=amd64 PREBUILD=linux-x64.node ;;
  *) die "unsupported machine $(uname -m)" ;;
esac
check_prebuilt "$B/third-party.lock" "$WORK/package-lock.json"
BSQ=$WORK/node_modules/better-sqlite3
{ [ ! -e "$BSQ/build" ] && [ ! -L "$BSQ/build" ]; } || die "better-sqlite3 has a build directory; its binding must be the pinned prebuild"
PIN=$(mktemp -d /tmp/bp-better-sqlite3.XXXXXX)
python3 -I "$B/fetch_verified.py" "$B/third-party.lock" better-sqlite3 "$ARCH" \
  "$PIN" --member "package/prebuilds/$PREBUILD"
python3 -I - "$PIN/package/prebuilds/$PREBUILD" "$BSQ/prebuilds" "$PREBUILD" <<'EOF'
import os, stat, sys
pinned, prebuilds, keep = sys.argv[1], sys.argv[2], sys.argv[3]
if not (os.path.lexists(prebuilds) and stat.S_ISDIR(os.lstat(prebuilds).st_mode)):
    sys.exit("memory.sh: better-sqlite3's prebuilds/ is not a real directory")
mine = os.path.join(prebuilds, keep)
st = os.lstat(mine) if os.path.lexists(mine) else None
if st is None or not stat.S_ISREG(st.st_mode):
    sys.exit(f"memory.sh: npm installed no regular file prebuilds/{keep}")
if open(pinned, "rb").read() != open(mine, "rb").read():
    sys.exit(f"memory.sh: npm's prebuilds/{keep} differs from the pinned tarball's")
for name in os.listdir(prebuilds):
    if name != keep:
        path = os.path.join(prebuilds, name)
        if os.path.isdir(path) and not os.path.islink(path):
            sys.exit(f"memory.sh: unexpected directory prebuilds/{name}")
        os.unlink(path)
if os.listdir(prebuilds) != [keep]:
    sys.exit("memory.sh: prebuilds/ must hold the one checked binding")
EOF
rm -rf "$PIN"
node -e "
const Database = require('./node_modules/better-sqlite3');
const db = new Database(':memory:');
const row = db.prepare('SELECT sqlite_version() AS v').get();
db.close();
console.log('memory.sh: better-sqlite3 opens a database (SQLite ' + row.v + ', Node ABI ' + process.versions.modules + ')');
"

mkdir -p "$DEST"
cp -R "$WORK/dist" "$DEST/dist"
cp -R "$WORK/db" "$DEST/db"
cp -R "$WORK/node_modules" "$DEST/node_modules"
cp "$WORK/package.json" "$WORK/LICENSE" "$WORK/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
cd /
rm -rf "$WORK"

node "$DEST/dist/store-init.js" --help >/dev/null || die "bulletproof-memory-init does not run"
echo "memory.sh: installed at $COMMIT"
