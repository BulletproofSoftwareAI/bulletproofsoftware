#!/bin/sh
# 25-paired-secrets.sh: make init's user the owner of the two keys Code Hardener's pairing
# stored (codehardener-pair).
#
# Where it runs: in the one-shot bulletproofsoftware-init container. Up to 1.0.7 the pairing,
# which runs as root, left its keys owned by root, and the backup refuses a secret another
# user owns. `secret --put` writes such a file anew with the same value; a file init's user
# already owns is kept. Without Code Hardener there is no key and nothing happens.
#
# Usage:
#   25-paired-secrets.sh
#
# Environment:
#   BP_SECRET  the secret helper, default /opt/bp/lib/secret
#   The helper's own variables (BP_SECRETS_DIR, BP_SECRET_GROUPS, BP_PLACEHOLDERS) pass
#   through unchanged.
#
# Output: the helper's lines on stderr; never a secret value.
# Exit codes: 0 done; 2 no helper; otherwise the helper's exit code for the first key that
# failed (3 placeholder or malformed, 5 I/O or permission).

set -u
LC_ALL=C
export LC_ALL

PROG=25-paired-secrets
SECRET=${BP_SECRET:-/opt/bp/lib/secret}
ROOT=${BP_SECRETS_DIR:-/secrets}

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

if [ ! -x "$SECRET" ]; then
  die 2 "secret helper $SECRET is missing or not executable"
fi

own() {
  if [ ! -e "$ROOT/$1/$2" ] && [ ! -L "$ROOT/$1/$2" ]; then
    return 0
  fi
  key=$("$SECRET" "$1" "$2" </dev/null)
  rc=$?
  [ "$rc" -eq 0 ] || die "$rc" "could not read $1/$2 (secret exited $rc)"
  printf '%s\n' "$key" | "$SECRET" --put "$1" "$2"
  rc=$?
  key=
  [ "$rc" -eq 0 ] || die "$rc" "could not store $1/$2 (secret exited $rc)"
}

own workspace codehardener-api-key
own bphome codehardener-read-key
