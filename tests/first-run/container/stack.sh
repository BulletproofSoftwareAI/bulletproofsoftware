#!/bin/bash
# Runs as `friend`. Follows docs/install.md of the latest bulletproofsoftware release, steps
# 1-3, word for word: download compose.yaml, images.lock and SHA256SUMS, check them, pull,
# up, and wait for the setup form. Times each step. Writes $OUT/stack.json. The stack runs on
# the dockerd inside this throwaway container, so nothing reaches the host's Docker.
set -uo pipefail
OUT=${OUT:-/firstrun/out}
REPO=BulletproofSoftwareAI/bulletproofsoftware
WAIT_SETUP_S=${BP_FIRSTRUN_SETUP_WAIT_S:-900}
dir=$HOME/bulletproofsoftware
mkdir -p "$dir" && cd "$dir" || exit 1
now() { python3 -c 'import time;print(time.time())'; }
j=()
rec() { j+=("$(jq -cn --arg id "$1" --argjson rc "$2" --argjson s "$3" --arg note "$4" '{id:$id,rc:$rc,seconds:$s,note:$note}')"); printf 'stack: %-16s rc=%s %ss %s\n' "$1" "$2" "$3" "$4"; }
timed() { local id=$1; shift; local t0 rc; t0=$(now); "$@" >"$OUT/stack-$id.log" 2>&1; rc=$?; rec "$id" "$rc" "$(python3 -c "print(round($(now)-$t0,1))")" "$(tail -n 2 "$OUT/stack-$id.log" | tr '\n' ' ' | cut -c1-300)"; return $rc; }

T0=$(now)
tag=$(curl -fsS "https://api.github.com/repos/$REPO/releases/latest" | jq -r .tag_name)
echo "stack: release $tag"
dl() { for f in compose.yaml images.lock SHA256SUMS; do curl -fsSLO "https://github.com/$REPO/releases/download/$tag/$f" || return 1; done; }
timed download dl
timed checksums bash -c "grep -E '  (compose\.yaml|images\.lock)\$' SHA256SUMS | sha256sum -c"
timed pull docker compose --env-file images.lock pull
timed up docker compose --env-file images.lock up -d
t0=$(now); state=timeout; title=""
while python3 -c "import sys,time;sys.exit(0 if time.time()-$t0 < $WAIT_SETUP_S else 1)"; do
  title=$(curl -fsS -L --max-time 5 http://127.0.0.1:8080/setup 2>/dev/null | grep -o '<h1[^>]*>[^<]*' | head -1 | sed 's/<h1[^>]*>//')
  if [ "$title" = "Set up BPS.ai" ]; then state=ready; break; fi
  sleep 5
done
rec setup-form "$([ $state = ready ] && echo 0 || echo 1)" "$(python3 -c "print(round($(now)-$t0,1))")" "page heading: ${title:-none}"
docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status >"$OUT/stack-bp-status.log" 2>&1
docker compose --env-file images.lock ps -a --format '{{.Name}} {{.State}} {{.Status}}' >"$OUT/stack-ps.log" 2>&1
T1=$(now)
printf '%s\n' "${j[@]}" | jq -s --arg tag "$tag" --argjson total "$(python3 -c "print(round($T1-$T0,1))")" \
  --rawfile status "$OUT/stack-bp-status.log" '{release:$tag,total_seconds:$total,steps:.,bp_status:$status}' >"$OUT/stack.json"
docker compose --env-file images.lock down -v >"$OUT/stack-down.log" 2>&1
echo "stack: total $(python3 -c "print(round($T1-$T0,1))") s; stack removed (down -v)"
