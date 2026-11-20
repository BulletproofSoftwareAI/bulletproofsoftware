#!/bin/sh
# 12-secret-dirs.sh: make every secrets directory the secret-dirs table lists.
#
# A container mounts its secrets directory as a subpath of the secrets volume, and Docker
# refuses to start a container whose subpath does not exist. A service whose secrets are all
# still to come (the terminal's /secrets/workspace, Task 4.5: its tokens ship with their
# components) has no row in secrets, shared-secrets or derived-secrets to make it, so this
# table names it and this step makes it: `secret --directory <service>`, group <service>,
# mode 0750, with no file in it.
#
# Where it runs: in the one-shot bulletproofsoftware-init container, after 10-secrets.sh.
# Idempotent: an existing directory gets its group and mode again and keeps its files.
#
# Usage:
#   12-secret-dirs.sh
#
# Environment:
#   BP_SECRET_DIRS  "<service>" per line, default /opt/bp/etc/secret-dirs (blank and #
#                   lines ignored; the table must exist and may be empty)
#   BP_SECRET       the secret helper, default /opt/bp/lib/secret
#   The helper's own variables (BP_SECRETS_DIR, BP_SECRET_GROUPS) pass through unchanged.
#
# Output: the helper's "secret: directory <service>" lines on stderr.
# Exit codes: 0 every listed directory is in place; 2 for a missing or malformed table;
# otherwise the helper's exit code for the first directory that failed (2 unknown service,
# 5 I/O, permission or a link).

set -u
LC_ALL=C
export LC_ALL

PROG=12-secret-dirs
TABLE=${BP_SECRET_DIRS:-/opt/bp/etc/secret-dirs}
SECRET=${BP_SECRET:-/opt/bp/lib/secret}

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

if [ ! -f "$TABLE" ]; then
  die 2 "secret-dirs table $TABLE is missing"
fi
if [ ! -r "$TABLE" ]; then
  die 2 "secret-dirs table $TABLE is not readable"
fi
if [ ! -x "$SECRET" ]; then
  die 2 "secret helper $SECRET is missing or not executable"
fi

lineno=0
# The table is read on fd 3, so the helper's stdin is never the table.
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
  # Exactly one field; the helper validates its characters.
  set -f
  # shellcheck disable=SC2086
  set -- $line
  set +f
  if [ "$#" -ne 1 ]; then
    die 2 "secret-dirs table $TABLE: malformed line $lineno (want: service)"
  fi
  "$SECRET" --directory "$1" </dev/null
  rc=$?
  if [ "$rc" -ne 0 ]; then
    die "$rc" "could not make the secrets directory of $1 (secret exited $rc)"
  fi
done 3< "$TABLE"
