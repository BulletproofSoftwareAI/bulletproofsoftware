#!/bin/bash
# Runs as `friend` (fresh HOME). Installs Bulletproof's Claude Code plugins word for word as
# the catalog README tells a new user (BulletproofSoftwareAI/bulletproof-marketplace, "Install"),
# and times each step. Writes $OUT/install.json; never exits non-zero for a failed step,
# because a failed step is a finding the checks report.
set -uo pipefail
OUT=${OUT:-/firstrun/out}
mkdir -p "$OUT"
export PATH="$HOME/.local/bin:$PATH"
PLUGINS=(conductor-kernel conductor-dev context-guard governance bulletproof-orchestrator validation-gate bulletproof-compliance)
steps=()
now() { date +%s.%N; }
step() {  # step <id> <cmd...>: run, capture, time
  local id=$1; shift
  local t0 t1 rc
  t0=$(now)
  "$@" >"$OUT/install-$id.log" 2>&1; rc=$?
  t1=$(now)
  steps+=("$(jq -cn --arg id "$id" --arg cmd "$*" --argjson rc "$rc" \
    --argjson s "$(echo "$t1 - $t0" | bc -l 2>/dev/null || python3 -c "print($t1-$t0)")" \
    --rawfile tail <(tail -c 1500 "$OUT/install-$id.log") \
    '{id:$id,cmd:$cmd,rc:$rc,seconds:$s,tail:$tail}')")
  printf 'install: %-34s rc=%s\n' "$id" "$rc"
  return $rc
}

T0=$(now)
# The official installer, given the version run.sh read from components.lock (its argument is
# stable, latest or X.Y.Z); with none, the installer's own default.
CLAUDE_VERSION=${BP_FIRSTRUN_CLAUDE_VERSION:-}
if [[ -n $CLAUDE_VERSION && ! $CLAUDE_VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "install: BP_FIRSTRUN_CLAUDE_VERSION '$CLAUDE_VERSION' is not X.Y.Z" >&2; exit 2
fi
# shellcheck disable=SC2016  # $1 expands in the child bash, on purpose
step claude-code bash -c 'curl -fsSL https://claude.ai/install.sh | bash -s -- ${1:+"$1"}' _ "$CLAUDE_VERSION"
claude --version >"$OUT/claude-version.txt" 2>&1 || true

# A new machine has no GitHub SSH key. First the command exactly as the README's shell block
# prints it; only if that fails, the README's own fallback (CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1).
https_needed=false
if ! step marketplace-add claude plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace; then
  https_needed=true
  export CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1
  step marketplace-add-https claude plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace || true
fi
for p in "${PLUGINS[@]}"; do
  step "install-$p" claude plugin install "$p@bulletproof" || true
done
step plugin-list claude plugin list || true
T1=$(now)

printf '%s\n' "${steps[@]}" | jq -s --argjson total "$(python3 -c "print($T1-$T0)")" \
  --argjson https "$https_needed" '{total_seconds:$total, https_fallback_needed:$https, steps:.}' \
  >"$OUT/install.json"
echo "install: total $(python3 -c "print(round($T1-$T0,1))") s"
