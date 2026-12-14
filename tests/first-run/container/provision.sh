#!/bin/bash
# Runs as root inside the throwaway container. Gives it what a typical developer's Linux
# machine already has (curl, git, python3) and a fresh user, `friend`, with an empty HOME.
# It installs nothing of Bulletproof: that is install.sh's job, timed, as `friend`.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
log() { printf 'provision: %s\n' "$*"; }

log "apt: curl git python3 jq sqlite3 ca-certificates"
apt-get update -qq >/dev/null
apt-get install -y -qq --no-install-recommends curl git python3 jq sqlite3 ca-certificates \
  gnupg procps iproute2 iptables >/dev/null

if [ "${BP_FIRSTRUN_STACK:-1}" = 1 ]; then
  # Docker Engine + Compose from Docker's own apt repository: the stack tier needs them,
  # exactly as docs/install.md asks ("Docker with Compose"). dockerd runs inside this
  # container (it is privileged), with its data on the run's one volume.
  log "docker engine + compose plugin (Docker's apt repository)"
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  # shellcheck source=/dev/null
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq >/dev/null
  apt-get install -y -qq --no-install-recommends docker-ce docker-ce-cli containerd.io docker-compose-plugin >/dev/null
  nohup dockerd >/var/log/dockerd.log 2>&1 &
  for _ in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 1; done
  docker info --format 'provision: inner dockerd {{.ServerVersion}}, storage {{.Driver}}'
fi

id friend >/dev/null 2>&1 || useradd -m -s /bin/bash friend
if getent group docker >/dev/null; then usermod -aG docker friend; fi
log "user friend: HOME=/home/friend, $(find /home/friend -mindepth 1 -maxdepth 1 | wc -l) entries, no ~/.claude: $([ -e /home/friend/.claude ] && echo NO || echo yes)"
