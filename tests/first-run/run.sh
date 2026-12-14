#!/bin/bash
# Bulletproof first-run acceptance test: one command, a clean machine, every row of the
# acceptance table (README.md in this folder).
#
#   tests/first-run/run.sh [--host SSH_ALIAS] [--no-stack] [--keep]
#   tests/first-run/run.sh [--host SSH_ALIAS] --auth    bp-firstrun-<ts>
#   tests/first-run/run.sh [--host SSH_ALIAS] --cleanup bp-firstrun-<ts>
#
# It creates ONE throwaway container, bp-firstrun-<ts> (plus, for the stack tier, ONE volume
# of the same name for the nested Docker's data), installs Bulletproof in it as a new user
# would, runs the checks, copies the output to tests/first-run/out/<name>/ and removes what it
# created. It publishes no port and touches no other container, volume, network or image.
# With --keep the container (and its volume) stay so you can /login and run --auth.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
host="" stack=1 keep=0 mode=run target=""
while [ $# -gt 0 ]; do
  case $1 in
    --host) host=$2; shift 2 ;;
    --no-stack) stack=0; shift ;;
    --keep) keep=1; shift ;;
    --auth) mode=auth; target=$2; shift 2 ;;
    --cleanup) mode=cleanup; target=$2; shift 2 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "run.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
own_name() { [[ $1 =~ ^bp-firstrun-[0-9]{8}-[0-9]{6}$ ]]; }
if [ $mode != run ] && ! own_name "$target"; then
  echo "run.sh: '$target' is not a name this test creates (bp-firstrun-YYYYMMDD-HHMMSS)" >&2; exit 2
fi

# --host: ship this folder to a temp dir on the host, run there, bring the output back.
if [ -n "$host" ]; then
  rdir=$(ssh -o ConnectTimeout=15 "$host" 'mktemp -d /tmp/bp-firstrun-run.XXXXXX' 2>/dev/null)
  [ -n "$rdir" ] || { echo "run.sh: ssh $host failed (VPN?)" >&2; exit 1; }
  tar -C "$here" --exclude ./out -cf - . | ssh "$host" "tar -C '$rdir' -xf -" 2>/dev/null
  args=()
  [ $stack = 0 ] && args+=(--no-stack)
  [ $keep = 1 ] && args+=(--keep)
  [ $mode != run ] && args+=("--$mode" "$target")
  rc=0
  ssh -o ServerAliveInterval=30 "$host" "cd '$rdir' && BP_FIRSTRUN_VIA='$host' bash run.sh ${args[*]:-}" 2>/dev/null || rc=$?
  mkdir -p "$here/out"
  ssh "$host" "tar -C '$rdir/out' -cf - ." 2>/dev/null | tar -C "$here/out" -xf - || true
  ssh "$host" "case '$rdir' in /tmp/bp-firstrun-run.*) rm -rf -- '$rdir' ;; esac" 2>/dev/null
  echo "run.sh: output in $here/out/; temp dir $rdir on $host removed"
  exit $rc
fi

lists() {  # the host's Docker objects, for the before/after match
  docker ps -a --format '{{.Names}}' | sort >"$1/containers.txt"
  docker volume ls -q | sort >"$1/volumes.txt"
  docker network ls -q | sort >"$1/networks.txt"
  docker image ls -q --no-trunc | sort -u >"$1/images.txt"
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
  out="$here/out/$target"; mkdir -p "$out/before" "$out/after"
  if [ $mode = auth ]; then
    docker exec -u friend -w /home/friend -e OUT=/firstrun/out "$target" \
      python3 /firstrun/bin/checks.py --auth | tee "$out/checks-auth.txt"
    docker cp "$target:/firstrun/out/." "$out/" >/dev/null
    exit 0
  fi
  docker cp "$target:/firstrun/before/." "$out/before/" >/dev/null
  remove_run "$target" "$(cat "$out/before/pulled-image.txt" 2>/dev/null || true)"
  lists "$out/after"
  compare "$out/before" "$out/after" | tee "$out/cleanup.txt"
  exit 0
fi

name="bp-firstrun-$(date -u +%Y%m%d-%H%M%S)"
out="$here/out/$name"; mkdir -p "$out/before" "$out/after"
exec > >(tee "$out/run.log") 2>&1
echo "run.sh: $name on $(hostname), $(date -u +%FT%TZ)"
free_gb=$(df -Pk / | awk 'NR==2{print int($4/1048576)}')
echo "run.sh: free disk on / : ${free_gb} GB"
[ "$free_gb" -ge 10 ] || { echo "run.sh: less than 10 GB free; stopping" >&2; exit 1; }
lists "$out/before"
base=ubuntu:24.04
pulled=""
if ! docker image inspect "$base" >/dev/null 2>&1; then
  docker pull -q "$base" >/dev/null
  pulled=$(docker image inspect -f '{{.Id}}' "$base")
fi
echo "$pulled" >"$out/before/pulled-image.txt"
trap 'if [ $keep = 0 ]; then remove_run "$name" "$pulled"; fi' EXIT

runargs=(--name "$name" --hostname "$name" --memory 7g --cpus 2 --pids-limit 4096
         -e BP_FIRSTRUN_STACK=$stack)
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
"${as_friend[@]}" python3 /firstrun/bin/checks.py | tee "$out/checks.txt"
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
  exit 0
fi
trap - EXIT
remove_run "$name" "$pulled"
lists "$out/after"
compare "$out/before" "$out/after" | tee "$out/cleanup.txt"
