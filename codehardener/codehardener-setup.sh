#!/bin/sh
# codehardener-setup.sh: install Code Hardener 0.2.2 beside this BPS stack and connect it
# (F2; owner ruling 2026-11-30, "Own stack, auto-joined"). docs/install.md, "Code Hardener".
#
# Run it in the folder where the BPS stack was installed (compose.yaml, images.lock), after
# `docker compose --env-file images.lock up -d`, with codehardener.bps.yaml from the same
# release next to them:
#
#   sh codehardener-setup.sh
#
# It
#   1. checks that the BPS stack's volumes and network exist (BP_PROJECT, default
#      bulletproofsoftware, compose.yaml's name);
#   2. downloads Code Hardener's source release CH_URL once, keeps it, and checks it against
#      CH_SHA256 on every run, extracting the folder from it each time
#      (its schema, migrations and scanner configs come from that tree; its images, from ghcr,
#      are pulled by its own docker-compose.yml at the version it names);
#   3. writes the release's .env once, mode 0600: every secret Code Hardener's compose needs,
#      random (32 bytes from /dev/urandom, hex). Values are never printed;
#   4. starts postgres and redis as compose project <BP_PROJECT>-codehardener, with
#      codehardener.bps.yaml on top (no host port; Code Hardener's network has no way out),
#      and applies the migrations (init: only the failures Code Hardener expects pass);
#   5. starts backend and scanner (backend on BPS's agent network as codehardener; both read
#      BPS's /work), then pairs (pair: the service account and the two keys, written into
#      BPS's secrets for the terminal and the BPS Code Hardener page).
# Run it again at any time: what exists is kept, and pair keeps keys that still work.
# A Terminal session started after it has CODEHARDENER_API_KEY: end the running one with exit,
# then press Reconnect.
#
# Exit codes: 0 connected; 1 a step failed (its message says which).
set -eu

CH_VERSION=0.2.2
CH_URL="https://github.com/BulletproofSoftwareAI/bulletproof-codehardener/archive/refs/tags/v${CH_VERSION}.tar.gz"
CH_SHA256=3da267b9fbc2bdd6022d5e6db498ac4f04b6ec6b2ccec5c353c7e92db24f347b
CH_DIR="codehardener-${CH_VERSION}"
CH_SECRETS="DB_PASSWORD INTERNAL_API_KEY JWT_SECRET N8N_API_KEY N8N_PASSWORD DD_SECRET_KEY DD_AES_KEY"
PROJECT="${BP_PROJECT:-bulletproofsoftware}"

say() { printf 'codehardener-setup: %s\n' "$*"; }
die() { printf 'codehardener-setup: %s\n' "$*" >&2; exit 1; }

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

random_hex() {
  od -An -tx1 -N32 /dev/urandom | tr -d ' \n'
}

[ "$#" -eq 0 ] || die "takes no arguments (BP_PROJECT picks the BPS stack; default bulletproofsoftware)"
HERE=$(pwd)
for f in images.lock codehardener.bps.yaml; do
  [ -f "$f" ] || die "no $f here: run this in the folder you installed the BPS stack in, with $f from the same release"
done
BP_INIT_IMAGE=$(sed -n 's/^BP_INIT_IMAGE=//p' images.lock)
[ -n "$BP_INIT_IMAGE" ] || die "images.lock names no BP_INIT_IMAGE"
for v in "${PROJECT}_secrets" "${PROJECT}_work"; do
  docker volume inspect "$v" >/dev/null 2>&1 || die "the BPS stack '$PROJECT' is not installed here yet (no volume $v): run 'docker compose --env-file images.lock up -d' first"
done
docker network inspect "${PROJECT}_agent" >/dev/null 2>&1 || die "the BPS stack '$PROJECT' is not running (no network ${PROJECT}_agent): run 'docker compose --env-file images.lock up -d' first"

# The checked release is kept beside its folder and checked again on every run; the folder is
# extracted from it every run too, so a cut-off extraction or an edited file is put back.
if [ ! -f "$CH_DIR.tar.gz" ] || [ "$(sha256_of "$CH_DIR.tar.gz")" != "$CH_SHA256" ]; then
  say "downloading Code Hardener ${CH_VERSION}'s source release"
  curl -fsSL -o "$CH_DIR.tar.gz.part" "$CH_URL" || die "the download of $CH_URL failed"
  got=$(sha256_of "$CH_DIR.tar.gz.part")
  if [ "$got" != "$CH_SHA256" ]; then
    rm -f "$CH_DIR.tar.gz.part"
    die "the download's sha256 is $got, not $CH_SHA256: not used"
  fi
  mv "$CH_DIR.tar.gz.part" "$CH_DIR.tar.gz"
fi
# Under umask 022, whatever the caller's is: the containers read this tree through bind mounts as
# their own users. Under a caller's 077 or 027, on Linux, Postgres could not read its schema and
# left an empty database, so every migration failed (Docker Desktop hides the modes).
(umask 022 && mkdir -p "$CH_DIR" && tar xzf "$CH_DIR.tar.gz" -C "$CH_DIR" --strip-components 1) ||
  die "extracting $CH_DIR.tar.gz failed"
# Some tars leave a folder that is already there as it is, so the release's own folders are opened
# after it: the names the archive lists, not what a user put beside them, and none reached through
# a link (cd -P then ends elsewhere). The install folder itself may be a link: the folder it
# names is then the release's own, and its containers must be able to read it.
ch_names=$(tar tzf "$CH_DIR.tar.gz") || die "listing $CH_DIR.tar.gz failed"
ch_top=$(cd -P "./$CH_DIR" && pwd) || die "$CH_DIR cannot be entered"
printf '%s\n' "$ch_names" | while IFS= read -r name; do
  case "$name" in */) name=${name%/} ;; *) continue ;; esac
  case "$name" in */*) dir="$ch_top/${name#*/}" ;; *) dir=$ch_top ;; esac
  [ "$(cd -P "$dir" 2>/dev/null && pwd)" = "$dir" ] || continue
  chmod go+rx "$dir" || exit 1
done || die "opening the folders of $CH_DIR to its containers failed"
say "source release checked (sha256 $CH_SHA256)"

if [ ! -f "$CH_DIR/.env" ]; then
  (
    umask 077
    for name in $CH_SECRETS; do
      printf '%s=%s\n' "$name" "$(random_hex)"
    done > "$CH_DIR/.env.part"
    mv "$CH_DIR/.env.part" "$CH_DIR/.env"
  )
  say "wrote $CH_DIR/.env (mode 0600, random values, not shown)"
fi

cd "$CH_DIR"
export BP_PROJECT="$PROJECT" BP_INIT_IMAGE
set -- docker compose -p "${PROJECT}-codehardener" -f docker-compose.yml -f "$HERE/codehardener.bps.yaml"
say "pulling Code Hardener's images; the first pull of its scanner image is about 12 GB"
"$@" pull --quiet postgres redis init backend scanner || die "pulling Code Hardener's images failed"
say "starting its database"
"$@" up -d postgres redis || die "Code Hardener's database did not start"
say "applying its database migrations"
rc=0
"$@" run --rm --no-deps init || rc=$?
if [ "$rc" -eq 3 ]; then
  die "Code Hardener's database has none of its basic tables: its first start, in an earlier run of this script, failed before it made them, and it makes them on a first start only. Nothing was deleted. Its volume ${PROJECT}-codehardener_postgres_data is the whole Postgres: other databases in it, such as n8n and defectdojo, go with it if you delete it. If anything in it was ever used, save it first. What to do: docs/install.md, step 4, 'If the setup says the database has none of its basic tables'"
fi
[ "$rc" -eq 0 ] || die "the migrations failed (the line above names the one)"
say "starting Code Hardener (backend, scanner)"
"$@" up -d backend scanner || die "Code Hardener did not start"
say "connecting it to the BPS stack"
"$@" run --rm pair || die "pairing failed (its last line says why)"
say "done: in the Terminal, type exit and press Reconnect; the conductor's hardening step and the Code Hardener page use it"
