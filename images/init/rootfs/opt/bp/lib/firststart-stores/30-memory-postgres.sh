#!/bin/sh
# 30-memory-postgres.sh: the superuser's part of memory's Postgres (Task 2.2, M5): role
# memory, database memory owned by it with no rights for PUBLIC, and the extensions
# pg_trgm, vector, pgcrypto and btree_gin (memory v1.1.22, docs/ADMINISTRATOR.md,
# "Superuser prerequisite"). memory-setup's `bulletproof-memory-init postgres` then applies
# memory's schema as role memory.
#
# Where it runs: in the one-shot bulletproofsoftware-firststart container, under
# `init stores`, once Postgres is healthy, on the internal network. It runs
# /opt/bp/lib/memory-postgres with the image's pg8000 venv, as the superuser (firststart's
# copy of its password), with statement logging off for the session. It never drops
# anything, so a rerun from any point is safe. The runner marks it done;
# 30-memory-postgres.check reruns it when anything has drifted.
#
# The interpreter and the script are constants: no variable can choose what runs with the
# superuser's password (owner's ruling for Task 2.2).
#
# Usage:
#   30-memory-postgres.sh
#
# Environment: BP_SECRET and the secret helper's own variables pass through to the script,
# which always talks to postgres:5432.
#
# Output: the script's one line on stderr; never a password.
# Exit codes: 0 in place; 2 the interpreter or the script is missing; otherwise the
# script's exit code (1 Postgres refused or is unreachable, 3 refused, 4 a password is
# absent, 5 I/O or permission).

set -u
LC_ALL=C
export LC_ALL

PROG=30-memory-postgres
PYTHON=/opt/bp/venv/bin/python3
SCRIPT=/opt/bp/lib/memory-postgres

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
  die 2 "the script $SCRIPT is missing"
fi
exec "$PYTHON" -I "$SCRIPT" </dev/null
