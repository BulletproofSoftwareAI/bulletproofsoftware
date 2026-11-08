#!/bin/sh
# 00-volume-check.sh: warn when a stack volume is a host bind mount, or is not
# mounted at all.
#
# Where it runs: once, in the one-shot bulletproofsoftware-init container.
# -init mounts every stack volume READ-ONLY for this check, because the check
# only reads mountinfo. The secrets volume is the exception: -init writes it,
# and it is checked the same way. A container sees only its own mounts, so the
# check is complete only if -init mounts every volume.
#
# Usage:
#   00-volume-check.sh [MOUNT_POINT...]
#       With no arguments, the mount points come from BP_VOLUME_MOUNTS (default
#       /opt/bp/etc/volume-mounts): one absolute path per line, blank and #
#       lines ignored. A missing or empty list is an error, never a default.
#
# Environment:
#   BP_MOUNTINFO      mount table to read, default /proc/self/mountinfo
#   BP_VOLUME_MOUNTS  list of mount points, default /opt/bp/etc/volume-mounts
#
# Output, one line per mount point on stdout:
#   volume-check: <path> is a named volume
#   WARNING: <path> is a bind mount of a host folder (<fstype>); ...
#   WARNING: <path> is not a volume (...)
# Exit codes: 0 after checking (warnings do not fail first start); 2 for usage
# errors or an unreadable, empty or malformed mount table.
#
# How a named volume is told apart from a host folder. A mountinfo line is
#   ID PARENT MAJ:MIN ROOT MOUNT_POINT OPTIONS [OPTIONAL...] - FSTYPE SOURCE SUPER
# with spaces, tabs, newlines and backslashes escaped as \040 \011 \012 \134.
# ROOT is the path, inside the source filesystem, that is mounted at
# MOUNT_POINT. Docker keeps a local named volume at <data-root>/volumes/<name>/
# _data, so its ROOT always contains "/volumes/<name>/_data", followed by "/"
# for a volume subpath:
#   - Linux: /var/lib/docker/volumes/<name>/_data; "/volumes/<name>/_data" when
#     the data root is its own filesystem; also under rootless Docker
#     (~/.local/share/docker/volumes/...), podman, or btrfs "/@/var/lib/...".
#   - Docker Desktop: volumes live on the VM's ext4 disk, which is mounted at
#     /var/lib, so ROOT is "/docker/volumes/<name>/_data" (FSTYPE ext4, SOURCE
#     /dev/vda1).
# A host folder's ROOT is its host path instead. On Linux that path sits on the
# same ext4/xfs/btrfs filesystem as the volumes, so FSTYPE cannot tell them
# apart and ROOT has to. On Docker Desktop the host folder also arrives through
# a file-sharing filesystem (fakeowner over /run/host_mark, virtiofs,
# fuse.grpcfuse, osxfs or 9p). That filesystem is printed with the warning.
# FSTYPE tmpfs or overlay at a checked path means there is no persistent volume.

set -u
LC_ALL=C
export LC_ALL

PROG=volume-check
MOUNTINFO=${BP_MOUNTINFO:-/proc/self/mountinfo}
LIST=${BP_VOLUME_MOUNTS:-/opt/bp/etc/volume-mounts}
NL='
'
paths=

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

add_path() {
  p=$1
  case $p in
    *"$NL"*) die 2 "mount point spans more than one line" ;;
    /*) ;;
    *) die 2 "mount point must be an absolute path: $p" ;;
  esac
  while [ "$p" != / ] && [ "${p%/}" != "$p" ]; do
    p=${p%/}
  done
  paths=$paths$p$NL
}

if [ "$#" -gt 0 ]; then
  for arg in "$@"; do
    add_path "$arg"
  done
else
  if [ ! -f "$LIST" ]; then
    die 2 "volume list $LIST is missing"
  fi
  if [ ! -r "$LIST" ]; then
    die 2 "volume list $LIST is not readable"
  fi
  while IFS= read -r line || [ -n "$line" ]; do
    case $line in
      *[![:space:]]*) ;;
      *) continue ;;
    esac
    # Trim surrounding whitespace, CR included ([:space:]), so indented and
    # CRLF lines name the same path.
    line=${line#"${line%%[![:space:]]*}"}
    line=${line%"${line##*[![:space:]]}"}
    case $line in
      '#'*) continue ;;
    esac
    add_path "$line"
  done < "$LIST"
  if [ -z "$paths" ]; then
    die 2 "volume list $LIST names no mount points"
  fi
fi

if [ ! -r "$MOUNTINFO" ] || [ -d "$MOUNTINFO" ]; then
  die 2 "cannot read mount table $MOUNTINFO"
fi

# The checked paths reach awk on stdin (first input), the mount table second.
out=$(printf '%s' "$paths" | awk '
  function oct(d) {
    return (substr(d, 1, 1) + 0) * 64 + (substr(d, 2, 1) + 0) * 8 + (substr(d, 3, 1) + 0)
  }
  function unesc(s,    out, i, d) {
    out = ""
    while ((i = index(s, "\\")) > 0) {
      d = substr(s, i + 1, 3)
      if (d ~ /^[0-7][0-7][0-7]$/) {
        out = out substr(s, 1, i - 1) sprintf("%c", oct(d))
        s = substr(s, i + 4)
      } else {
        out = out substr(s, 1, i)
        s = substr(s, i + 1)
      }
    }
    return out s
  }
  NR == FNR { n++; want[n] = $0; next }
  {
    lines++
    sep = 0
    for (i = 7; i <= NF; i++) if ($i == "-") { sep = i; break }
    if (sep == 0 || NF < sep + 2) { bad = FNR; exit }
    mp = unesc($5)
    seen[mp] = 1
    root[mp] = unesc($4)
    fstype[mp] = $(sep + 1)
  }
  END {
    if (bad) { print "malformed mount table line " bad; exit 2 }
    if (!lines) { print "mount table is empty"; exit 2 }
    for (k = 1; k <= n; k++) {
      p = want[k]
      if (!(p in seen)) {
        print "WARNING: " p " is not a volume (nothing is mounted there, so its data is lost when the container is removed)"
        continue
      }
      r = root[p]
      t = fstype[p]
      if (r ~ /\/volumes\/[^\/]+\/_data$/ || r ~ /\/volumes\/[^\/]+\/_data\//) {
        print "volume-check: " p " is a named volume"
      } else if (t == "tmpfs" || t == "overlay") {
        print "WARNING: " p " is not a volume (it is on " t ", so its data is lost when the container is removed)"
      } else {
        print "WARNING: " p " is a bind mount of a host folder (" t "); use a named Docker volume, because SQLite WAL on host file sharing corrupts databases"
      }
    }
  }
' - "$MOUNTINFO")
rc=$?

if [ "$rc" -ne 0 ]; then
  if [ -z "$out" ]; then
    out="cannot read mount table $MOUNTINFO"
  fi
  die 2 "$out"
fi
printf '%s\n' "$out"
