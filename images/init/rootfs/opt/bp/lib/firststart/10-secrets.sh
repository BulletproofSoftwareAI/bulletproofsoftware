#!/bin/sh
# 10-secrets.sh: generate every per-install secret listed in the secrets table.
#
# Where it runs: in the one-shot bulletproofsoftware-init container, after
# 00-volume-check.sh. Idempotent: `secret --generate` keeps an existing secret
# (and refuses it if it is a placeholder), so a rerun changes nothing; a missing
# one is generated again.
#
# One row is a canary: workspace canary-token, the G4 canary (owner ruling
# 2026-11-20), a made-up value and not a credential. It is generated like every
# other secret, so /secrets/workspace holds one file whose redaction Task 4.6
# row G4 can check; no service reads or accepts it.
#
# Usage:
#   10-secrets.sh
#
# Environment:
#   BP_SECRETS_LIST  "<service> <name>" per line, default /opt/bp/etc/secrets
#                    (blank and # lines ignored; a missing or empty list is an
#                    error, never a default)
#   BP_SECRET        the secret helper, default /opt/bp/lib/secret
#   The helper's own variables (BP_SECRETS_DIR, BP_SECRET_GROUPS,
#   BP_PLACEHOLDERS) pass through unchanged.
#
# Output: the helper's "secret: generated|kept <service>/<name>" lines on
# stderr; never a secret value.
# Exit codes: 0 every secret present and valid; 2 for a missing, empty or
# malformed list; otherwise the helper's exit code for the first secret that
# failed (3 placeholder or malformed, 5 I/O or permission).

set -u
LC_ALL=C
export LC_ALL

PROG=10-secrets
LIST=${BP_SECRETS_LIST:-/opt/bp/etc/secrets}
SECRET=${BP_SECRET:-/opt/bp/lib/secret}

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

if [ ! -f "$LIST" ]; then
  die 2 "secrets list $LIST is missing"
fi
if [ ! -r "$LIST" ]; then
  die 2 "secrets list $LIST is not readable"
fi
if [ ! -x "$SECRET" ]; then
  die 2 "secret helper $SECRET is missing or not executable"
fi

count=0
lineno=0
# The list is read on fd 3, so the helper's stdin is never the list.
while IFS= read -r line <&3 || [ -n "$line" ]; do
  lineno=$((lineno + 1))
  case $line in
    *[![:space:]]*) ;;
    *) continue ;;
  esac
  line=${line#"${line%%[![:space:]]*}"}
  line=${line%"${line##*[![:space:]]}"}
  case $line in
    '#'*) continue ;;
  esac
  # Exactly two fields; the helper validates their characters.
  set -f
  # shellcheck disable=SC2086
  set -- $line
  set +f
  if [ "$#" -ne 2 ]; then
    die 2 "secrets list $LIST: malformed line $lineno (want: service name)"
  fi
  "$SECRET" --generate "$1" "$2" </dev/null
  rc=$?
  if [ "$rc" -ne 0 ]; then
    die "$rc" "could not generate $1/$2 (secret exited $rc)"
  fi
  count=$((count + 1))
done 3< "$LIST"

if [ "$count" -eq 0 ]; then
  die 2 "secrets list $LIST names no secrets"
fi
