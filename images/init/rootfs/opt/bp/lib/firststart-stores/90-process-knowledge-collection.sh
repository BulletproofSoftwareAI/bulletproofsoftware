#!/bin/sh
# 90-process-knowledge-collection.sh: first-start store step 90 (Task 2.10): the
# Qdrant collection process_knowledge that process-knowledge-mcp reads.
#
# Where it runs: in the firststart one-shot (`init stores`, Task 2.1), once Qdrant
# is healthy. The runner marks it done after exit 0 and skips it next time, unless
# 90-process-knowledge-collection.check fails (a replaced Qdrant volume), when it
# runs again. A kill at any point is safe: the step reads before it creates, adds
# only what is missing and never deletes (/opt/bp/lib/process-knowledge-collection).
#
# Usage:
#   90-process-knowledge-collection.sh
#
# Environment:
#   BP_PYTHON         the interpreter, default /usr/bin/python3
#   BP_PK_COLLECTION  the script, default /opt/bp/lib/process-knowledge-collection
#   BP_SECRET and the secret helper's own variables pass through to the script,
#   which always talks to qdrant:6333 (no endpoint variable).
#
# Output: the script's lines on stdout; never Qdrant's key.
# Exit codes: 2 the interpreter or the script is missing; otherwise the script's.

set -u
LC_ALL=C
export LC_ALL

PROG=90-process-knowledge-collection
PYTHON=${BP_PYTHON:-/usr/bin/python3}
SCRIPT=${BP_PK_COLLECTION:-/opt/bp/lib/process-knowledge-collection}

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
exec "$PYTHON" -I "$SCRIPT" ensure </dev/null
