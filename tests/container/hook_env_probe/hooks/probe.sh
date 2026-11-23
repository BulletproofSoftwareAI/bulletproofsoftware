#!/bin/sh
# Test-only probe (never ship). Records what a plugin hook really receives:
#   - which script ran ($0), so a settings-env CLAUDE_PLUGIN_ROOT that won is visible;
#   - the full environment, sorted, values of secret-looking names masked.
# Output: /tmp/hook-env-probe/<event>.env (mode 0644, readable by bp). Prints {} so the
# session is never affected.
EVENT=${1:-unknown}
OUT=/tmp/hook-env-probe
umask 022
mkdir -p "$OUT" 2>/dev/null
F="$OUT/$EVENT.env"
{
  echo "# probe=real-root event=$EVENT script=$0 pid=$$ uid=$(id -u) time=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "# plugin_root_seen=${CLAUDE_PLUGIN_ROOT-<unset>}"
  env | LC_ALL=C sort | sed -E 's/^([A-Za-z0-9_]*(TOKEN|SECRET|KEY|PASSWORD|PASS|CREDENTIAL|AUTH)[A-Za-z0-9_]*)=.*/\1=<masked>/'
} > "$F" 2>/dev/null
cat >/dev/null 2>&1   # drain the hook's stdin
echo '{}'
