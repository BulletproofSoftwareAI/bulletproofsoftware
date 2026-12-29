#!/bin/sh
# agent-economics.sh: install bulletproof-agent-economics' API and its database migrations
# under /opt/bp/agent-economics.
#
# Runs in the -node-services builder stage only, the one stage with npm (build/wolfi-npm.lock);
# the runtime stage copies the finished tree and carries no package manager.
#
# Usage:
#   agent-economics.sh SRC DEST COMMIT BUILD_DIR
#     SRC        the staged source (build/stage_component.py agent-economics)
#     DEST       install root, /opt/bp/agent-economics
#     COMMIT     the commit pinned in the Dockerfile (equal to components.lock)
#     BUILD_DIR  the repo's build/ folder (the "bpbuild" context)
#
# Steps, each fatal on failure:
#   1. SRC/COMMIT must equal COMMIT: a stale or foreign staging is refused.
#   2. build/check_npm_cooldown.py verify, offline: every package the staged package-lock.json
#      locks is in build/components/agent-economics.npm-cooldown with the same sha512 integrity
#      and was published at least 14 days before this build.
#   3. npm ci --ignore-scripts from that lock: every tarball checked against its integrity, no
#      lifecycle script of any package run.
#   4. The lock's own TypeScript compiler builds dist/; then npm prune --omit=dev. No native
#      addon may be left: every production package is JavaScript.
#   5. dist/, migrations/, the production node_modules, package.json, LICENSE and NOTICE are
#      copied to DEST. The component's own web dashboard is not part of the suite, whose home
#      app shows the figures.
#   6. The API's price table loads with the stack's Node.
set -eu
LC_ALL=C
export LC_ALL

die() {
  printf 'agent-economics.sh: %s\n' "$*" >&2
  exit 1
}

[ "$#" -eq 4 ] || die "usage: agent-economics.sh SRC DEST COMMIT BUILD_DIR"
SRC=$1
DEST=$2
COMMIT=$3
B=$4

case $COMMIT in
  *[!0-9a-f]* | '') die "COMMIT must be 40 lowercase hex characters" ;;
esac
[ "${#COMMIT}" -eq 40 ] || die "COMMIT must be 40 lowercase hex characters"
[ -f "$SRC/COMMIT" ] || die "no staged source at $SRC (run: python3 build/stage_component.py agent-economics)"
staged=$(cat "$SRC/COMMIT")
[ "$staged" = "$COMMIT" ] || die "staged commit $staged is not the pinned $COMMIT; re-run build/stage_component.py agent-economics"

python3 -I "$B/check_npm_cooldown.py" verify "$SRC/package-lock.json" "$B/components/agent-economics.npm-cooldown"

[ ! -e "$DEST" ] || die "$DEST already exists"
WORK=$(mktemp -d /tmp/bp-agent-economics.XXXXXX)
cp -R "$SRC/." "$WORK/"
cd "$WORK"
npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false \
  npm ci --ignore-scripts --no-audit --no-fund
./node_modules/.bin/tsc -p tsconfig.json
if ! { [ -f dist/api/server.js ] && [ -f dist/run-migrations.js ]; }; then
  die "the build made no dist/api/server.js or dist/run-migrations.js"
fi
[ ! -e dist/dashboard ] || die "the build holds the component's web dashboard"
tests=$(find dist -name '*.test.*' -o -name '*.spec.*' -o -type d -name test -o -name tests -o -name __tests__)
[ -z "$tests" ] || die "the build holds compiled tests: $tests"
npm_config_update_notifier=false npm prune --omit=dev --ignore-scripts --no-audit --no-fund
for dev in typescript vitest tsx supertest; do
  [ ! -e "node_modules/$dev" ] || die "a development package survived the prune: $dev"
done
native=$(find node_modules -name '*.node')
[ -z "$native" ] || die "a native addon is in the production packages: $native"

mkdir -p "$DEST"
cp -R "$WORK/dist" "$DEST/dist"
cp -R "$WORK/migrations" "$DEST/migrations"
cp -R "$WORK/node_modules" "$DEST/node_modules"
cp "$WORK/package.json" "$WORK/LICENSE" "$WORK/NOTICE" "$DEST/"
printf '%s\n' "$COMMIT" > "$DEST/COMMIT"
cd /
rm -rf "$WORK"

node --input-type=module -e "
import { knownTiers } from '$DEST/dist/metering/pricing-registry.js';
for (const tier of ['haiku', 'sonnet', 'opus', 'fable']) {
  if (!knownTiers().includes(tier)) throw new Error('no price for ' + tier);
}
" || die "the price table does not load"
echo "agent-economics.sh: installed at $COMMIT"
