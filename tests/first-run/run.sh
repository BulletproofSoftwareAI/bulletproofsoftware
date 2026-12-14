#!/bin/bash
# Bulletproof first-run acceptance test: one command, a clean machine, every row of the
# acceptance table (README.md in this folder).
#
#   tests/first-run/run.sh [--host SSH_DEST] [--no-stack] [--keep]
#   tests/first-run/run.sh [--host SSH_DEST] --auth    bp-firstrun-<ts>
#   tests/first-run/run.sh [--host SSH_DEST] --cleanup bp-firstrun-<ts>
#
# It creates ONE throwaway container, bp-firstrun-<ts> (plus, for the stack tier, ONE volume
# of the same name for the nested Docker's data), installs Bulletproof in it as a new user
# would, runs the checks, copies the output to tests/first-run/out/<name>/ and removes what it
# created. It publishes no port and touches no other container, volume, network or image.
# With --keep the container (and its volume) stay so you can /login and run --auth.
# Exit status: 0 only when no check FAILed and the host's bp-firstrun-* lists match; 1 otherwise.
# Use a disposable VM or host, never a production one (README.md, "Warnings").
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out_root=${BP_FIRSTRUN_OUT:-$here/out}
# The base image, pinned by digest (ubuntu:24.04 as published 2026-11-23).
base=${BP_FIRSTRUN_BASE:-ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391}
host="" stack=1 keep=0 mode=run target=""
need() { [ "$2" -ge 2 ] || { echo "run.sh: $1 needs a value" >&2; exit 2; }; }
while [ $# -gt 0 ]; do
  case $1 in
    --host) need "$1" $#; host=$2; shift 2 ;;
    --no-stack) stack=0; shift ;;
    --keep) keep=1; shift ;;
    --auth) need "$1" $#; mode=auth; target=$2; shift 2 ;;
    --cleanup) need "$1" $#; mode=cleanup; target=$2; shift 2 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "run.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
own_name() { [[ $1 =~ ^bp-firstrun-[0-9]{8}-[0-9]{6}$ ]]; }
if [ $mode != run ] && ! own_name "$target"; then
  echo "run.sh: '$target' is not a name this test creates (bp-firstrun-YYYYMMDD-HHMMSS)" >&2; exit 2
fi
# An ssh destination only: [user@]host or an ssh alias. Never an option (leading '-'), never a
# space, quote or shell character, so it can become neither an ssh option nor a remote command.
if [ -n "$host" ] && { [[ ! $host =~ ^[A-Za-z0-9._@-]+$ ]] || [[ $host == -* ]]; }; then
  echo "run.sh: --host '$host' is not a plain ssh destination ([user@]host: letters, digits, . _ @ -)" >&2
  exit 2
fi
# Claude Code's version: the one components.lock pins (the official installer takes it as its
# argument). Empty when this folder runs outside the repository: then the installer's latest.
claude_version=${BP_FIRSTRUN_CLAUDE_VERSION:-}
lock="$here/../../components.lock"
if [ -z "$claude_version" ] && [ -f "$lock" ]; then
  claude_version=$(awk '/^\[tools\.claude-code\]/{f=1;next} /^\[/{f=0}
    f && /^version *=/ {gsub(/[" ]/,""); sub(/^version=/,""); print; exit}' "$lock")
fi
if [ -n "$claude_version" ] && [[ ! $claude_version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "run.sh: Claude Code version '$claude_version' is not X.Y.Z" >&2; exit 2
fi

# --host: ship this folder to a temp dir on the host, run there, bring the output back. The
# temp dir is removed on any exit, Ctrl-C and TERM included.
if [ -n "$host" ]; then
  ssh_() { ssh -o ConnectTimeout=15 -o ServerAliveInterval=30 -- "$host" "$@"; }
  rdir=$(ssh_ 'mktemp -d /tmp/bp-firstrun-run.XXXXXX' 2>/dev/null) || true
  [[ $rdir =~ ^/tmp/bp-firstrun-run\.[A-Za-z0-9]+$ ]] || { echo "run.sh: ssh $host failed (VPN?)" >&2; exit 1; }
  # shellcheck disable=SC2329  # invoked by the EXIT trap
  cleanup_remote() {
    if ssh_ "rm -rf -- '$rdir'" 2>/dev/null; then
      echo "run.sh: temp dir $rdir on $host removed"
    else
      echo "run.sh: could not remove $rdir on $host" >&2
    fi
  }
  trap cleanup_remote EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  tar -C "$here" --exclude ./out -cf - . | ssh_ "tar -C '$rdir' -xf -" 2>/dev/null
  args=()
  [ $stack = 0 ] && args+=(--no-stack)
  [ $keep = 1 ] && args+=(--keep)
  [ $mode != run ] && args+=("--$mode" "$target")
  rc=0
  # Every word is one of run.sh's own flags or a validated name, host or version; %q quotes
  # each for the remote shell all the same.
  ssh_ "cd '$rdir' && BP_FIRSTRUN_VIA=$(printf %q "$host") BP_FIRSTRUN_CLAUDE_VERSION=$(printf %q "$claude_version") bash run.sh ${args[*]+$(printf '%q ' "${args[@]}")}" 2>/dev/null || rc=$?
  mkdir -p "$out_root"
  ssh_ "tar -C '$rdir/out' -cf - ." 2>/dev/null | tar -C "$out_root" -xf - || true
  echo "run.sh: output in $out_root/"
  exit $rc
fi

lists() {  # this test's Docker objects on the host: bp-firstrun-* and the base image only
  docker ps -a --filter name=bp-firstrun- --format '{{.Names}}' | sort >"$1/containers.txt"
  docker volume ls -q --filter name=bp-firstrun- | sort >"$1/volumes.txt"
  docker network ls --filter name=bp-firstrun- --format '{{.Name}}' | sort >"$1/networks.txt"
  { docker image inspect -f '{{.Id}}' "$base" 2>/dev/null || true; } | sort -u >"$1/images.txt"
}
compare() {  # compare <before dir> <after dir>
  local ok=1 k
  for k in containers volumes networks images; do
    if diff "$1/$k.txt" "$2/$k.txt" >"$2/$k.diff"; then
      echo "match: $k ($(wc -l <"$2/$k.txt" | tr -d ' ') before = after)"
    else
      ok=0; echo "DIFFERS: $k"; cat "$2/$k.diff"
    fi
  done
  [ $ok = 1 ]
}
remove_run() {  # remove_run <name> [pulled image id]: only what this run created
  own_name "$1" || return 1
  docker rm -f "$1" >/dev/null 2>&1 || true
  docker volume rm "$1" >/dev/null 2>&1 || true
  if [ -n "${2:-}" ]; then docker image rm "$2" >/dev/null 2>&1 || true; fi
}

if [ $mode = auth ] || [ $mode = cleanup ]; then
  docker inspect "$target" >/dev/null 2>&1 || { echo "run.sh: no container $target" >&2; exit 1; }
  out="$out_root/$target"; mkdir -p "$out/before" "$out/after"
  if [ $mode = auth ]; then
    rc=0
    docker exec -u friend -w /home/friend -e OUT=/firstrun/out "$target" \
      python3 /firstrun/bin/checks.py --auth | tee "$out/checks-auth.txt" || rc=$?
    docker cp "$target:/firstrun/out/." "$out/" >/dev/null
    [ $rc = 0 ] || echo "run.sh: FAIL: a model-driven check FAILed (checks.py exit $rc)"
    exit $rc
  fi
  docker cp "$target:/firstrun/before/." "$out/before/" >/dev/null
  remove_run "$target" "$(cat "$out/before/pulled-image.txt" 2>/dev/null || true)"
  lists "$out/after"
  rc=0
  compare "$out/before" "$out/after" | tee "$out/cleanup.txt" || rc=$?
  [ $rc = 0 ] || echo "run.sh: FAIL: the host's bp-firstrun-* lists differ from the start"
  exit $rc
fi

name="bp-firstrun-$(date -u +%Y%m%d-%H%M%S)"
out="$out_root/$name"; mkdir -p "$out/before" "$out/after"
exec > >(tee "$out/run.log") 2>&1
echo "run.sh: $name on $(hostname), $(date -u +%FT%TZ)"
echo "run.sh: base $base; Claude Code ${claude_version:-latest (no components.lock pin found)}"
free_gb=$(df -Pk / | awk 'NR==2{print int($4/1048576)}')
echo "run.sh: free disk on / : ${free_gb} GB"
[ "$free_gb" -ge 10 ] || { echo "run.sh: less than 10 GB free; stopping" >&2; exit 1; }
lists "$out/before"
pulled=""
if ! docker image inspect "$base" >/dev/null 2>&1; then
  docker pull -q "$base" >/dev/null
  pulled=$(docker image inspect -f '{{.Id}}' "$base")
fi
echo "$pulled" >"$out/before/pulled-image.txt"
trap 'if [ $keep = 0 ]; then remove_run "$name" "$pulled"; fi' EXIT

runargs=(--name "$name" --hostname "$name" --memory 7g --cpus 2 --pids-limit 4096
         -e "BP_FIRSTRUN_STACK=$stack" -e "BP_FIRSTRUN_CLAUDE_VERSION=$claude_version")
if [ $stack = 1 ]; then
  docker volume create "$name" >/dev/null
  runargs+=(--privileged -v "$name:/var/lib/docker")
fi
docker run -d "${runargs[@]}" "$base" sleep infinity >/dev/null
docker exec "$name" mkdir -p /firstrun/bin /firstrun/out /firstrun/before
docker cp "$here/container/." "$name:/firstrun/bin/" >/dev/null
docker cp "$out/before/." "$name:/firstrun/before/" >/dev/null
docker exec "$name" chmod -R a+rX /firstrun/bin
docker exec "$name" bash /firstrun/bin/provision.sh
docker exec "$name" chown -R friend: /firstrun/out
as_friend=(docker exec -u friend -w /home/friend -e OUT=/firstrun/out "$name")
"${as_friend[@]}" bash /firstrun/bin/install.sh
if [ $stack = 1 ]; then "${as_friend[@]}" bash /firstrun/bin/stack.sh || true; fi
checks_rc=0
"${as_friend[@]}" python3 /firstrun/bin/checks.py | tee "$out/checks.txt" || checks_rc=$?
docker cp "$name:/firstrun/out/." "$out/" >/dev/null

if [ $keep = 1 ]; then
  if [ $stack = 1 ]; then  # empty the nested Docker so the kept volume holds nothing big
    docker exec "$name" bash -c 'docker system prune -af --volumes >/dev/null 2>&1; pkill -x dockerd || true'
  fi
  cat <<EOF

run.sh: KEPT for the model-driven checks: container $name$([ $stack = 1 ] && echo " and its volume $name").
  1. ${BP_FIRSTRUN_VIA:+ssh -t $BP_FIRSTRUN_VIA }docker exec -it -u friend -w /home/friend $name bash -lc claude
     (type /login, sign in with your Claude subscription, then /exit)
  2. tests/first-run/run.sh ${BP_FIRSTRUN_VIA:+--host $BP_FIRSTRUN_VIA }--auth $name
  3. tests/first-run/run.sh ${BP_FIRSTRUN_VIA:+--host $BP_FIRSTRUN_VIA }--cleanup $name
EOF
  [ $checks_rc = 0 ] || echo "run.sh: FAIL: a check FAILed (checks.py exit $checks_rc)"
  exit $checks_rc
fi
trap - EXIT
remove_run "$name" "$pulled"
lists "$out/after"
compare_rc=0
compare "$out/before" "$out/after" | tee "$out/cleanup.txt" || compare_rc=$?
# Two separate failure reasons, each reported on its own line.
[ $checks_rc = 0 ] || echo "run.sh: FAIL: a check FAILed (checks.py exit $checks_rc)"
[ $compare_rc = 0 ] || echo "run.sh: FAIL: the host's bp-firstrun-* lists differ from the start"
if [ $checks_rc != 0 ] || [ $compare_rc != 0 ]; then exit 1; fi
echo "run.sh: PASS: no check FAILed and the host's lists match"
