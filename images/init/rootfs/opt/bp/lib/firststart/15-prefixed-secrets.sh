#!/bin/sh
# 15-prefixed-secrets.sh: store each token a service needs in its own format,
# "<prefix>_<seed>", from a generated seed in the same directory (the
# prefixed-secrets table).
#
# Where it runs: in the one-shot bulletproofsoftware-init container, after
# 10-secrets.sh has generated the seeds and before 20-shared-secrets.sh copies
# any of the tokens. bpcd (Task 2.3) reads its ingest token as bpci_<43
# base64url characters> and its read-only summary token as bpcr_<43 ...>.
# Idempotent: the same seed gives the same token (kept); a rotated seed gives a
# new token file (replaced) on the next start. For compliance's ingest token that
# is not a rotation: bpcd cannot revoke the token it registered, so
# compliance-init refuses a token other than the one it registered at the first
# start (release one does not support rotating compliance/ingest-seed). The
# summary token, which bpcd reads at each start, follows its seed.
#
# Usage:
#   15-prefixed-secrets.sh
#
# Environment:
#   BP_PREFIXED_SECRETS  "<service> <name> <from-name> <prefix>" per line,
#                        default /opt/bp/etc/prefixed-secrets (blank and # lines
#                        ignored; a missing table is an error, an empty one
#                        stores nothing). <prefix> is lower-case letters only,
#                        and <name> differs from <from-name>.
#   BP_SECRET            the secret helper, default /opt/bp/lib/secret
#   The helper's own variables (BP_SECRETS_DIR, BP_SECRET_GROUPS,
#   BP_PLACEHOLDERS) pass through unchanged.
#
# Output: the helper's "secret: stored|kept|replaced <service>/<name>" lines on
# stderr; never a seed or a token. The seed is read into a shell variable and
# handed to the helper's stdin by printf, a shell builtin, so neither value
# reaches an argv, the environment or a log line.
# Exit codes: 0 every token present and equal to its prefix and seed; 2 for a
# missing or malformed table; otherwise the helper's exit code for the first
# seed or token that failed (3 placeholder or malformed, 4 seed absent, 5 I/O
# or permission).

set -u
LC_ALL=C
export LC_ALL

PROG=15-prefixed-secrets
TABLE=${BP_PREFIXED_SECRETS:-/opt/bp/etc/prefixed-secrets}
SECRET=${BP_SECRET:-/opt/bp/lib/secret}

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

if [ ! -f "$TABLE" ]; then
  die 2 "prefixed-secrets table $TABLE is missing"
fi
if [ ! -r "$TABLE" ]; then
  die 2 "prefixed-secrets table $TABLE is not readable"
fi
if [ ! -x "$SECRET" ]; then
  die 2 "secret helper $SECRET is missing or not executable"
fi

lineno=0
# Validate the whole table before the first token, so a malformed line never
# leaves half the tokens stored.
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
  bad=
  if [ "$#" -ne 4 ]; then
    bad=1
  else
    case $4 in
      '' | *[!a-z]*) bad=1 ;;
    esac
    if [ "$2" = "$3" ]; then
      bad=1
    fi
  fi
  if [ -n "$bad" ]; then
    die 2 "prefixed-secrets table $TABLE: malformed line $lineno (want: service name from-name prefix, prefix a-z only, name not from-name)"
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
  # The read form refuses an absent, linked, placeholder or malformed seed.
  seed=$("$SECRET" "$1" "$3" </dev/null)
  rc=$?
  if [ "$rc" -ne 0 ]; then
    seed=
    die "$rc" "could not read $1/$3 for $1/$2 (secret exited $rc)"
  fi
  printf '%s_%s\n' "$4" "$seed" | "$SECRET" --put "$1" "$2"
  rc=$?
  seed=
  if [ "$rc" -ne 0 ]; then
    die "$rc" "could not store $1/$2 (secret exited $rc)"
  fi
done 3< "$TABLE"
