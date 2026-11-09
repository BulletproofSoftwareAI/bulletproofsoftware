#!/bin/sh
# install_wolfi_python.sh: install the role images' Python runtime from a lock.
#
# Usage (as root, in a Dockerfile RUN on the Wolfi base):
#   install_wolfi_python.sh LOCKFILE
#
# LOCKFILE is build/wolfi-python.lock: one "<name>=<version> <rule> built=<date>
# [fixes=<CVE,...>]" per line, blank and # lines ignored. <rule> is "cooled", or
# "security" with a fixes= list (docs/base-images.md). Any other line is refused.
#
# It runs `apk add --no-cache` with every pin, then fails unless `apk info -v`
# lists exactly the locked set: a package the lock does not name, or one at
# another version, stops the build. Finally `python3 --version` must report the
# locked Python 3.14.
#
# Environment: BP_APK (default apk) names the apk binary; tests point it at a
# fake. Exit codes: 0 installed and verified; 1 install or verification failed;
# 2 usage or malformed lock.
set -u
LC_ALL=C
export LC_ALL

PROG=install_wolfi_python
APK=${BP_APK:-apk}
NL='
'

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

[ "$#" -eq 1 ] || die 2 "usage: install_wolfi_python.sh LOCKFILE"
LOCK=$1
[ -f "$LOCK" ] && [ -r "$LOCK" ] || die 2 "lock $LOCK is missing or unreadable"

pins=
want=
python_pin=
count=0
lineno=0
while IFS= read -r line || [ -n "$line" ]; do
  lineno=$((lineno + 1))
  case $line in
    '' | '#'*) continue ;;
  esac
  set -f
  # shellcheck disable=SC2086
  set -- $line
  set +f
  pin=${1-}
  rule=${2-}
  built=${3-}
  fixes=${4-}
  [ "$#" -le 4 ] || die 2 "line $lineno: too many fields"
  case $pin in
    *=*) ;;
    *) die 2 "line $lineno: want <name>=<version>, got '$pin'" ;;
  esac
  name=${pin%%=*}
  version=${pin#*=}
  case $name in
    '' | *[!a-z0-9.+_-]*) die 2 "line $lineno: invalid package name '$name'" ;;
  esac
  case $version in
    '' | *[!A-Za-z0-9._+-]* | *=*) die 2 "line $lineno: invalid version '$version'" ;;
  esac
  case $version in
    *-r[0-9]*) ;;
    *) die 2 "line $lineno: version '$version' has no -r<N> build number" ;;
  esac
  case $built in
    built=[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
    *) die 2 "line $lineno: want built=YYYY-MM-DD, got '$built'" ;;
  esac
  case $rule in
    cooled)
      [ -z "$fixes" ] || die 2 "line $lineno: a cooled pin lists no fixes"
      ;;
    security)
      case $fixes in
        fixes=CVE-*) ;;
        *) die 2 "line $lineno: a security pin needs fixes=CVE-..." ;;
      esac
      ;;
    *) die 2 "line $lineno: rule must be cooled or security, got '$rule'" ;;
  esac
  case "$NL$want" in
    *"$NL$name-"[0-9]*) die 2 "line $lineno: $name is pinned twice" ;;
  esac
  if [ "$name" = python-3.14 ]; then
    python_pin=$version
  fi
  pins="$pins $pin"
  want="$want$name-$version$NL"
  count=$((count + 1))
done < "$LOCK"

[ "$count" -gt 0 ] || die 2 "lock $LOCK pins no package"
[ -n "$python_pin" ] || die 2 "lock $LOCK does not pin python-3.14"

# shellcheck disable=SC2086
"$APK" add --no-cache $pins || die 1 "apk add failed"

have=$("$APK" info -v 2>/dev/null | sort) || die 1 "apk info -v failed"
want=$(printf '%s' "$want" | sort)
if [ "$have" != "$want" ]; then
  extra=$(printf '%s\n' "$have" | grep -vxF "$want" || true)
  missing=$(printf '%s\n' "$want" | grep -vxF "$have" || true)
  die 1 "installed packages differ from $LOCK; not in the lock: [${extra:-none}]; locked but not installed: [${missing:-none}]"
fi

pyver=$(python3 --version 2>&1) || die 1 "python3 does not run: $pyver"
upstream=${python_pin%%_*}
upstream=${upstream%%-r*}
[ "$pyver" = "Python $upstream" ] || die 1 "python3 reports '$pyver', lock pins $upstream"
printf '%s: %s packages installed as locked; %s\n' "$PROG" "$count" "$pyver"
