#!/bin/sh
# ci_docker_cli.sh: gives a CI job the docker client and the Compose plugin when the runner has
# none. Used only by .github/workflows/ci.yml.
#
# Why: the offline suite runs `docker compose config` (the compose goldens). That needs the
# client and the plugin, never a daemon. GitHub-hosted runners ship both; the owner's
# self-hosted runner image ships no docker client on purpose (its jobs get no daemon). When
# `docker compose version` already works this script changes nothing.
#
# What it installs, for this user only (nothing system-wide, no sudo):
#   $HOME/.local/bp-ci/bin/docker              the client, taken alone out of Docker's static archive
#   $HOME/.docker/cli-plugins/docker-compose   the plugin
# and it adds the first directory to the job's PATH through $GITHUB_PATH.
#
# Pins: exact versions, each archive checked against the SHA-256 below before anything is
# extracted or made executable; nothing is piped to a shell. Both obey the 14-day cooldown
# (docs/base-images.md, "Third-party tools") on the day they were pinned, 2026-11-18:
#   Docker client 29.9.2   published 2026-10-20 (download.docker.com Last-Modified); 29.9.3,
#                          the version the goldens were made beside, was 13 days old
#   Compose       v5.7.0   published 2026-11-02 (GitHub release date); the goldens' version
# The SHA-256 values were computed on 2026-11-18 from the downloaded files; Compose's equal the
# .sha256 files published next to each binary. Docker publishes none for its static archives.
# tests/build/test_ci_workflow.py pins this table and the order of the steps.
set -eu

DOCKER_VERSION=29.9.2
COMPOSE_VERSION=v5.7.0

if docker compose version >/dev/null 2>&1; then
    echo "docker compose is already here: $(docker compose version)"
    exit 0
fi

case "$(uname -s)-$(uname -m)" in
    Linux-aarch64 | Linux-arm64)
        arch=aarch64
        docker_sha256=873b3e0207857c3b2f28392fb922f3ea6efe37620c16d4d4aaf2fef409c90b73
        compose_sha256=15861535d14e26555736b49376c95e14bfd94285366c8446bfac7156a972e76f
        ;;
    Linux-x86_64 | Linux-amd64)
        arch=x86_64
        docker_sha256=9ac225999fd5e863f7694c728ef23d480616b1e5639328fa309befd4243d69eb
        compose_sha256=7758048ad38e580f22559603312874fec8bb638d021a9e64182385fc17cc12a2
        ;;
    *)
        echo "ci_docker_cli.sh: no pinned docker client for $(uname -s)-$(uname -m)" >&2
        exit 1
        ;;
esac

docker_url="https://download.docker.com/linux/static/stable/${arch}/docker-${DOCKER_VERSION}.tgz"
compose_url="https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-${arch}"

[ -n "${HOME:-}" ] || { echo "ci_docker_cli.sh: HOME is not set" >&2; exit 1; }
[ -n "${GITHUB_PATH:-}" ] || { echo "ci_docker_cli.sh: GITHUB_PATH is not set (not a CI job)" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# curl reads https_proxy from the job's environment (the owner's runner has no other way out).
fetch() {
    curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 \
        --retry 3 --max-time 300 --output "$2" "$1"
}

fetch "$docker_url" "$work/docker.tgz"
fetch "$compose_url" "$work/docker-compose"
# Checked before anything is extracted or made executable. Two spaces: sha256sum's text mode.
printf '%s  %s\n%s  %s\n' \
    "$docker_sha256" "$work/docker.tgz" \
    "$compose_sha256" "$work/docker-compose" | sha256sum -c -

bin="$HOME/.local/bp-ci/bin"
plugins="$HOME/.docker/cli-plugins"
mkdir -p "$bin" "$plugins" "$work/x"
# Only the client leaves the archive; the daemon and its helpers are never unpacked.
tar -xzf "$work/docker.tgz" -C "$work/x" docker/docker
install -m 0755 "$work/x/docker/docker" "$bin/docker"
install -m 0755 "$work/docker-compose" "$plugins/docker-compose"
printf '%s\n' "$bin" >> "$GITHUB_PATH"

"$bin/docker" compose version
