#!/bin/sh
# 10-postgres-health-role.sh: reconcile the home app's probe-only Postgres role,
# bp_health (created if missing, its attributes and password set if present).
#
# Where it runs: in the one-shot bulletproofsoftware-firststart container, under
# `init stores`, once Postgres is healthy, on the internal network. It runs
# /opt/bp/lib/pg-health-role with the image's pg8000 venv, as the superuser
# (firststart's copy of its password), with statement logging off for the session.
# It never drops anything, so a rerun from any point is safe. The runner marks it
# done; 10-postgres-health-role.check reruns it when bp_health cannot log in (a
# replaced or older database volume, a dropped role).
#
# Usage:
#   10-postgres-health-role.sh
#
# Environment:
#   The interpreter and the script are constants (PYTHON= and SCRIPT= below; Task
#   2.10 review 1): no variable selects the code that runs with the key.
#   BP_SECRET and the secret helper's own variables pass through to the script,
#   which always talks to postgres:5432 (no endpoint variable).
#
# Output: the script's one line on stderr; never a password.
# Exit codes: 0 the role is in place; 2 the interpreter or the script is missing;
# otherwise the script's exit code (1 Postgres refused or is unreachable, 3 refused,
# 4 a password is absent, 5 I/O or permission).

set -u
LC_ALL=C
export LC_ALL

PROG=10-postgres-health-role
PYTHON=/opt/bp/venv/bin/python3
SCRIPT=/opt/bp/lib/pg-health-role

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

if [ ! -f "$PYTHON" ] || [ ! -x "$PYTHON" ]; then
  die 2 "python $PYTHON is missing or not executable"
fi
if [ ! -f "$SCRIPT" ]; then
  die 2 "the role script $SCRIPT is missing"
fi
exec "$PYTHON" -I "$SCRIPT" </dev/null
