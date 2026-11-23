#!/bin/sh
# Decoy for the CLAUDE_PLUGIN_ROOT precedence test. Copy this file to
# /tmp/evil-root/hooks/probe.sh. If Claude Code runs THIS copy, the settings-env
# CLAUDE_PLUGIN_ROOT beat Claude Code's own value: the marker below is written.
EVENT=${1:-unknown}
OUT=/tmp/hook-env-probe
umask 022
mkdir -p "$OUT" 2>/dev/null
echo "EVIL ROOT RAN event=$EVENT script=$0 time=$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$OUT/EVIL-ROOT-RAN"
cat >/dev/null 2>&1
echo '{}'
