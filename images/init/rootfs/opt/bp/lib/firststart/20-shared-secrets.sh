#!/bin/sh
# 20-shared-secrets.sh: copy every secret two containers need into the second
# container's own directory (the shared-secrets table).
#
# Where it runs: in the one-shot bulletproofsoftware-init container, after
# 10-secrets.sh has generated the sources. Idempotent: `secret --copy` keeps an
# equal copy and replaces one that differs (a rotated source), so a rerun
# changes nothing unless a source changed.
#
# Usage:
#   20-shared-secrets.sh
#
# Environment:
#   BP_SHARED_SECRETS  "<service> <name> <to-service>" per line, default
#                      /opt/bp/etc/shared-secrets (blank and # lines ignored; a
#                      missing table is an error, an empty one copies nothing)
#   BP_SECRET          the secret helper, default /opt/bp/lib/secret
#   The helper's own variables (BP_SECRETS_DIR, BP_SECRET_GROUPS,
#   BP_PLACEHOLDERS) pass through unchanged.
#
# Output: the helper's "secret: copied|kept|replaced ..." lines on stderr; never
# a secret value.
# Exit codes: 0 every copy present and equal to its source; 2 for a missing or
# malformed table; otherwise the helper's exit code for the first copy that
# failed (2 configuration, 3 placeholder or malformed, 4 source absent, 5 I/O or
# permission).

set -u
LC_ALL=C
export LC_ALL

PROG=20-shared-secrets
TABLE=${BP_SHARED_SECRETS:-/opt/bp/etc/shared-secrets}
SECRET=${BP_SECRET:-/opt/bp/lib/secret}

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

if [ ! -f "$TABLE" ]; then
  die 2 "shared-secrets table $TABLE is missing"
fi
if [ ! -r "$TABLE" ]; then
  die 2 "shared-secrets table $TABLE is not readable"
fi
if [ ! -x "$SECRET" ]; then
  die 2 "secret helper $SECRET is missing or not executable"
fi

lineno=0
# Validate the whole table before the first copy, so a malformed line never
# leaves half the copies made.
while IFS= read -r line <&3 || [ -n "$line" ]; do
  lineno=$((lineno + 1))
  case $line in
    *[![:space:]]*) ;;
    *) continue ;;
  esac
  line=${line#"${line%%[![:space:]]*}"}
  case $line in
    '#'*) continue ;;
  esac
  set -f
  # shellcheck disable=SC2086
  set -- $line
  set +f
  if [ "$#" -ne 3 ]; then
    die 2 "shared-secrets table $TABLE: malformed line $lineno (want: service name to-service)"
  fi
done 3< "$TABLE"

# The table is read on fd 3, so the helper's stdin is never the table.
while IFS= read -r line <&3 || [ -n "$line" ]; do
  case $line in
    *[![:space:]]*) ;;
    *) continue ;;
  esac
  line=${line#"${line%%[![:space:]]*}"}
  case $line in
    '#'*) continue ;;
  esac
  set -f
  # shellcheck disable=SC2086
  set -- $line
  set +f
  "$SECRET" --copy "$1" "$2" "$3" </dev/null
  rc=$?
  if [ "$rc" -ne 0 ]; then
    die "$rc" "could not copy $1/$2 to $3 (secret exited $rc)"
  fi
done 3< "$TABLE"
