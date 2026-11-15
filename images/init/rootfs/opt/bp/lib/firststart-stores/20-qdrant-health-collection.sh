#!/bin/sh
# 20-qdrant-health-collection.sh: make sure Qdrant has the collection bp_health,
# which the home app's read-only token is scoped to and its Qdrant light reads.
#
# Where it runs: in the one-shot bulletproofsoftware-firststart container, under
# `init stores`, once Qdrant is healthy, on the internal network. It runs
# /opt/bp/lib/qdrant-collection with the image's Python: GET the collection, and on
# 404 create it with Qdrant's API key (firststart's copy). An existing collection is
# success, nothing is ever deleted, so a rerun from any point is safe. The runner
# marks it done; 20-qdrant-health-collection.check reruns it when the collection is
# gone (a replaced Qdrant volume).
#
# Usage:
#   20-qdrant-health-collection.sh
#
# Environment:
#   BP_PYTHON             the interpreter, default /usr/bin/python3
#   BP_QDRANT_COLLECTION  the script, default /opt/bp/lib/qdrant-collection
#   BP_SECRET and the secret helper's own variables pass through to the script,
#   which always talks to qdrant:6333 (no endpoint variable).
#
# Output: the script's one line on stderr; never the key.
# Exit codes: 0 the collection exists; 2 the interpreter or the script is missing;
# otherwise the script's exit code (1 Qdrant answered otherwise or is unreachable,
# 3 refused, 4 the key is absent, 5 I/O or permission).

set -u
LC_ALL=C
export LC_ALL

PROG=20-qdrant-health-collection
PYTHON=${BP_PYTHON:-/usr/bin/python3}
SCRIPT=${BP_QDRANT_COLLECTION:-/opt/bp/lib/qdrant-collection}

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
  die 2 "the collection script $SCRIPT is missing"
fi
exec "$PYTHON" -I "$SCRIPT" </dev/null
