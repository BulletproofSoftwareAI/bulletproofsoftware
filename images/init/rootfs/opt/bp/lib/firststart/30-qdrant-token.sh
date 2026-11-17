#!/bin/sh
# 30-qdrant-token.sh: derive Qdrant's read-only tokens (the home app's probe token
# and memory-dashboard's read token, Task 2.2).
#
# Where it runs: in the one-shot bulletproofsoftware-init container, after
# 10-secrets.sh has generated Qdrant's API key. It runs /opt/bp/lib/qdrant-token
# with the image's Python, which signs each token with the key and stores it as
# bphome/qdrant-token and memory-dashboard/qdrant-token through `secret --put`.
# Idempotent: the same key gives the same tokens (kept); a new key gives new tokens
# (replaced).
#
# Usage:
#   30-qdrant-token.sh
#
# Environment:
#   BP_PYTHON        the interpreter, default /usr/bin/python3
#   BP_QDRANT_TOKEN  the deriving script, default /opt/bp/lib/qdrant-token
#   BP_SECRET and the helper's own variables pass through to the script.
#
# Output: the helper's "secret: stored|kept|replaced <service>/qdrant-token" line
# per token on stderr; never the key or a token.
# Exit codes: 0 the token is in place; 2 the interpreter or the script is
# missing; otherwise the script's exit code (the helper's: 3 refused, 4 the key
# is absent, 5 I/O or permission).

set -u
LC_ALL=C
export LC_ALL

PROG=30-qdrant-token
PYTHON=${BP_PYTHON:-/usr/bin/python3}
SCRIPT=${BP_QDRANT_TOKEN:-/opt/bp/lib/qdrant-token}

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
  die 2 "the token script $SCRIPT is missing"
fi
exec "$PYTHON" -I "$SCRIPT" </dev/null
