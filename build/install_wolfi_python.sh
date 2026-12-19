#!/bin/sh
# install_wolfi_python.sh: install the role images' Python runtime from a lock.
#
# Usage (as root, in a Dockerfile RUN on the Wolfi base):
#   install_wolfi_python.sh LOCKFILE [LOCKFILE...]
#
# The first LOCKFILE is build/wolfi-python.lock, the runtime every role image
# carries. A role that needs more packages names its own lock after it
# (-python-services: build/wolfi-weasyprint.lock, WeasyPrint's Pango and fonts,
# Task 2.10; -node-services: build/wolfi-node.lock, Node 26, Task 2.2). Each lock follows every rule below on its own, under its own
# cutoff; a package may be pinned in only one of them, python-3.14 among them,
# and the installed set must be exactly their union.
#
# Each LOCKFILE's first non-comment line is the
# cooldown cutoff, "cutoff=<YYYY-MM-DD>"; then one "<name>=<version> <rule>
# built=<date> [fixes=<CVE,...> rebuild_of=<version>@<date> | ruling=<date>]" per
# line, blank and # lines ignored. <rule> is "cooled" (built on or before the
# cutoff), or "security" (built after it) with a fixes= list and the cooled build it
# rebuilds (docs/base-images.md): that build must be dated on or before the
# cutoff and be the same upstream version (only the -r<N> differs, and it is
# lower, built earlier); a new upstream release is not a security rebuild. Or
# "exception" (built after the cutoff), one of the owner's two rulings and nothing
# wider (check_exception below), each a new upstream release: 2026-12-07,
# "fixes=CVE-2026-107494,CVE-2026-124709 ruling=2026-12-07", for openssl-4.0,
# openssl-4.0-libcrypto and openssl-4.0-libssl at 4.0.4-r0 only; 2026-12-18,
# "fixes=CVE-2026-143941,CVE-2026-143942,CVE-2026-143943,CVE-2026-143945,CVE-2026-143948
# ruling=2026-12-18", for nodejs-26 at 26.15.1-r0 only. An exception line needs both
# its fixes and its ruling. Any other line is refused.
#
# The dates are not taken on trust. `apk update` fetches the repository's
# APKINDEX and verifies its signature against the keys in /etc/apk/keys (apk
# refuses an index it cannot verify). Every pin and every rebuild_of build must
# then be listed in that index, and the UTC date of its build time (the t:
# field) must equal the date the lock records. An index that cannot be fetched
# or read stops the build.
#
# The cooldown is checked here too, not only in tests/build: the cutoff must be
# at least 14 days (in UTC dates) before this build, and every cooled pin and
# every rebuild_of build must be at least 14 days (1209600 s) old at this
# build's time (date -u +%s) by its t: field. Security and exception pins skip
# the cooldown (their own build dates are still checked against the index).
#
# It then runs `apk add` with every pin from that same cached index
# (--cache-max-age 525600 keeps it; --no-cache would fetch a new one), and fails
# if the index files changed during the install. It fails unless `apk info -v`
# lists exactly the locked set: a package the lock does not name, or one at
# another version, stops the build. Finally `python3 --version` must report the
# locked Python 3.14 and, when a lock pins nodejs-26, `node --version` the locked
# Node 26. The index files `apk update` cached are removed.
#
# Environment: BP_APK (default apk) names the apk binary and BP_APK_INDEX_DIR
# (default /var/cache/apk) where `apk update` leaves APKINDEX.*.tar.gz; tests
# point both at fakes. Exit codes: 0 installed and verified; 1 install or
# verification failed; 2 usage or malformed lock.
set -u
LC_ALL=C
export LC_ALL

PROG=install_wolfi_python
APK=${BP_APK:-apk}
INDEX_DIR=${BP_APK_INDEX_DIR:-/var/cache/apk}
NL='
'

die() {
  code=$1
  shift
  printf '%s: %s\n' "$PROG" "$*" >&2
  exit "$code"
}

ymd() {
  printf '%s' "$1" | tr -d -
}

# epoch_day YYYY-MM-DD: days since 1970-01-01 (days-from-civil; portable awk).
epoch_day() {
  printf '%s\n' "$1" | awk -F- '{
    y = $1 + 0; m = $2 + 0; d = $3 + 0
    if (m <= 2) y--
    era = int(y / 400); yoe = y - era * 400
    doy = int((153 * ((m + 9) % 12) + 2) / 5) + d - 1
    print era * 146097 + yoe * 365 + int(yoe / 4) - int(yoe / 100) + doy - 719468
  }'
}

# check_rebuild LINENO NAME VERSION BUILT FIELD: FIELD must be
# rebuild_of=<version>@<YYYY-MM-DD>, naming an earlier, cooled build of the same
# upstream version (VERSION without its -r<N>) with a lower build number. Sets
# rb_ver and rb_date.
check_rebuild() {
  case $5 in
    rebuild_of=?*-r[0-9]*@[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
    *) die 2 "line $1: a security pin needs rebuild_of=<cooled version>@<YYYY-MM-DD>, got '${5:-nothing}'" ;;
  esac
  rb=${5#rebuild_of=}
  rb_date=${rb##*@}
  rb_ver=${rb%@*}
  case $rb_ver in
    *[!A-Za-z0-9._+-]* | *-r | *-r*[!0-9]) die 2 "line $1: invalid rebuild_of version '$rb_ver'" ;;
  esac
  if [ "${3%-r*}" != "${rb_ver%-r*}" ]; then
    die 2 "line $1: $2 $3 is upstream ${3%-r*}, but the cooled build it names is upstream ${rb_ver%-r*}: a new upstream release is not a same-version security rebuild"
  fi
  [ "${3##*-r}" -gt "${rb_ver##*-r}" ] ||
    die 2 "line $1: $2 $3 must be a later build than rebuild_of $rb_ver"
  [ "$(ymd "$4")" -gt "$(ymd "$rb_date")" ] ||
    die 2 "line $1: $2 rebuild_of $rb_ver must be built before $4, got $rb_date"
  [ "$(ymd "$rb_date")" -le "$cutoff_n" ] ||
    die 2 "line $1: $2 rebuild_of $rb_ver is dated $rb_date, after the cutoff $cutoff: it is not a cooled build"
}

# check_exception LINENO NAME VERSION FIXES RULING: the owner's cooldown exceptions,
# each scoped to exactly one Wolfi build, its packages and the CVEs it fixes, and nothing
# else (docs/base-images.md). An exception needs both fields: fixes=<CVE,...>, then the
# ruling.
#   ruling=2026-12-07 ("Exception for both, ship now"; "Re-pin of python-3.14 and
#     openssl-4.0 (2026-12-07)"): Wolfi's OpenSSL 4.0.4-r0, which fixes CVE-2026-107494
#     and CVE-2026-124709, for the three packages of that build the role images carry.
#   ruling=2026-12-18 ("Exception now, v1.0.5"; "Re-pin of nodejs-26 (2026-12-18)"):
#     Wolfi's nodejs-26 26.15.1-r0, which fixes CVE-2026-143941, -143942, -143943,
#     -143945 and -143948 (HIGH, in 26.13.1-r0, the v1.0.4 node-services image).
check_exception() {
  case $4 in
    fixes=CVE-*) ;;
    *) die 2 "line $1: an exception pin needs fixes=<CVE,...> before its ruling, got '${4:-nothing}'" ;;
  esac
  case $5 in
    ruling=2026-12-07)
      case $2 in
        openssl-4.0 | openssl-4.0-libcrypto | openssl-4.0-libssl) ;;
        *) die 2 "line $1: the 2026-12-07 exception admits only openssl-4.0, openssl-4.0-libcrypto and openssl-4.0-libssl, not $2" ;;
      esac
      [ "$3" = 4.0.4-r0 ] ||
        die 2 "line $1: the 2026-12-07 exception admits $2 only at 4.0.4-r0, not $3"
      [ "$4" = fixes=CVE-2026-107494,CVE-2026-124709 ] ||
        die 2 "line $1: the 2026-12-07 exception needs fixes=CVE-2026-107494,CVE-2026-124709, got '$4'"
      ;;
    ruling=2026-12-18)
      [ "$2" = nodejs-26 ] ||
        die 2 "line $1: the 2026-12-18 exception admits only nodejs-26, not $2"
      [ "$3" = 26.15.1-r0 ] ||
        die 2 "line $1: the 2026-12-18 exception admits $2 only at 26.15.1-r0, not $3"
      [ "$4" = fixes=CVE-2026-143941,CVE-2026-143942,CVE-2026-143943,CVE-2026-143945,CVE-2026-143948 ] ||
        die 2 "line $1: the 2026-12-18 exception needs fixes=CVE-2026-143941,CVE-2026-143942,CVE-2026-143943,CVE-2026-143945,CVE-2026-143948, got '$4'"
      ;;
    *) die 2 "line $1: an exception pin needs the owner's ruling, ruling=2026-12-07 or ruling=2026-12-18, got '${5:-nothing}'" ;;
  esac
}

[ "$#" -ge 1 ] || die 2 "usage: install_wolfi_python.sh LOCKFILE [LOCKFILE...]"
FIRST=$1
LOCKS=$*
for LOCK in "$@"; do
  { [ -f "$LOCK" ] && [ -r "$LOCK" ]; } || die 2 "lock $LOCK is missing or unreadable"
done

cutoffs=
pins=
want=
checks=
python_pin=
node_pin=
count=0
rebuilds=0
# One pass per lock; `set --` below reuses the positional parameters, which the
# for list has already expanded.
for LOCK in "$@"; do
cutoff=
cutoff_n=
lock_count=0
lineno=0
while IFS= read -r line || [ -n "$line" ]; do
  lineno=$((lineno + 1))
  case $line in
    '' | '#'*) continue ;;
  esac
  if [ -z "$cutoff" ]; then
    case $line in
      cutoff=[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
      *) die 2 "line $lineno: the lock must start with cutoff=YYYY-MM-DD, got '$line'" ;;
    esac
    cutoff=${line#cutoff=}
    cutoff_n=$(ymd "$cutoff")
    continue
  fi
  case $line in
    cutoff=*) die 2 "line $lineno: a second cutoff line" ;;
  esac
  set -f
  # shellcheck disable=SC2086
  set -- $line
  set +f
  pin=${1-}
  rule=${2-}
  built=${3-}
  fixes=${4-}
  rebuild=${5-}
  [ "$#" -le 5 ] || die 2 "line $lineno: too many fields"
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
  built=${built#built=}
  case $rule in
    cooled)
      [ -z "$fixes" ] || die 2 "line $lineno: a cooled pin lists no fixes"
      [ "$(ymd "$built")" -le "$cutoff_n" ] ||
        die 2 "line $lineno: $name $version is marked cooled but was built $built, after the cutoff $cutoff"
      ;;
    security)
      case $fixes in
        fixes=CVE-*) ;;
        *) die 2 "line $lineno: a security pin needs fixes=CVE-..." ;;
      esac
      [ "$(ymd "$built")" -gt "$cutoff_n" ] ||
        die 2 "line $lineno: $name $version was built $built, on or before the cutoff $cutoff: pin it as cooled"
      check_rebuild "$lineno" "$name" "$version" "$built" "$rebuild"
      checks="$checks$name=$rb_ver $rb_date rebuild_of cooled$NL"
      rebuilds=$((rebuilds + 1))
      ;;
    exception)
      check_exception "$lineno" "$name" "$version" "$fixes" "$rebuild"
      [ "$(ymd "$built")" -gt "$cutoff_n" ] ||
        die 2 "line $lineno: $name $version was built $built, on or before the cutoff $cutoff: pin it as cooled"
      ;;
    *) die 2 "line $lineno: rule must be cooled, security or exception, got '$rule'" ;;
  esac
  case "$NL$want" in
    *"$NL$name-"[0-9]*) die 2 "line $lineno: $name is pinned twice" ;;
  esac
  if [ "$name" = python-3.14 ]; then
    python_pin=$version
  fi
  if [ "$name" = nodejs-26 ]; then
    node_pin=$version
  fi
  pins="$pins $pin"
  want="$want$name-$version$NL"
  checks="$checks$name=$version $built pin $rule$NL"
  count=$((count + 1))
  lock_count=$((lock_count + 1))
done < "$LOCK"

[ -n "$cutoff" ] || die 2 "lock $LOCK has no cutoff line"
[ "$lock_count" -gt 0 ] || die 2 "lock $LOCK pins no package"
cutoffs="${cutoffs:+$cutoffs }$cutoff"
done

[ -n "$python_pin" ] || die 2 "lock $FIRST does not pin python-3.14"

# The build's own time, for the cooldown.
now=$(date -u +%s 2>/dev/null) || now=
case $now in
  '' | *[!0-9]*) die 1 "cannot read the build time from date -u +%s (got '$now')" ;;
esac
for cutoff in $cutoffs; do
  [ "$(epoch_day "$cutoff")" -le $((now / 86400 - 14)) ] ||
    die 2 "the cutoff $cutoff is less than 14 days before this build: the lock is not cooled yet"
done

# The signed index: fetched and verified by apk, then read for build times.
"$APK" update >/dev/null || die 1 "apk update failed: no verified APKINDEX to check the lock against"
tmp=$(mktemp -d) || die 1 "mktemp failed"
trap 'rm -f "$tmp/index" "$tmp/checks" "$tmp"/index-copy/APKINDEX.*.tar.gz; rmdir "$tmp/index-copy" "$tmp" 2>/dev/null' EXIT
found=0
for f in "$INDEX_DIR"/APKINDEX.*.tar.gz; do
  [ -f "$f" ] || continue
  tar -xzOf "$f" APKINDEX >> "$tmp/index" || die 1 "cannot read APKINDEX from $f"
  printf '\n' >> "$tmp/index"
  found=$((found + 1))
done
[ "$found" -gt 0 ] || die 1 "no APKINDEX.*.tar.gz in $INDEX_DIR after apk update"
printf '%s' "$checks" > "$tmp/checks"
# Records are blank-line separated; P: name, V: version, t: build time (Unix
# seconds), turned into a UTC date with the civil-from-days algorithm (portable
# awk, no date(1) dialects).
problems=$(awk -v now="$now" '
  function utc_date(t,   z, era, doe, yoe, doy, mp, d, m, y) {
    z = int(t / 86400) + 719468
    era = int(z / 146097)
    doe = z - era * 146097
    yoe = int((doe - int(doe / 1460) + int(doe / 36524) - int(doe / 146096)) / 365)
    y = yoe + era * 400
    doy = doe - (365 * yoe + int(yoe / 4) - int(yoe / 100))
    mp = int((5 * doy + 2) / 153)
    d = doy - int((153 * mp + 2) / 5) + 1
    m = mp < 10 ? mp + 3 : mp - 9
    if (m <= 2) y++
    return sprintf("%04d-%02d-%02d", y, m, d)
  }
  function flush() {
    if (p != "" && v != "") {
      when[p "=" v] = (t ~ /^[0-9]+$/) ? utc_date(t) : "no build time"
      secs[p "=" v] = t
      n++
    }
    p = ""; v = ""; t = ""
  }
  FNR == NR {
    if ($0 == "") { flush(); next }
    k = substr($0, 1, 2)
    if (k == "P:") p = substr($0, 3)
    else if (k == "V:") v = substr($0, 3)
    else if (k == "t:") t = substr($0, 3)
    next
  }
  FNR == 1 { flush(); if (n == 0) { print "the APKINDEX lists no package"; exit } }
  {
    key = $1; date = $2; kind = $3; rule = $4
    if (!(key in when)) print kind " " key " is not in the signed APKINDEX"
    else if (when[key] != date) print kind " " key ": the signed APKINDEX dates it " when[key] ", the lock says " date
    else if (rule == "cooled" && secs[key] + 1209600 > now + 0)
      print kind " " key ": built " date ", less than 14 days before this build"
  }
' "$tmp/index" "$tmp/checks") || die 1 "cannot read the APKINDEX"
if [ -n "$problems" ]; then
  die 1 "the lock does not match the signed APKINDEX:$NL$problems"
fi
printf '%s: signed APKINDEX: %s pins and %s rebuild_of builds listed with the recorded build dates (cutoff %s)\n' \
  "$PROG" "$count" "$rebuilds" "$(printf '%s' "$cutoffs" | sed 's/ /, /g')"

# Install from the index just checked: keep a byte copy, let apk use its cache
# (a year's --cache-max-age, so it never refreshes), then require the same files
# with the same bytes afterwards.
mkdir "$tmp/index-copy" || die 1 "mkdir failed"
cp "$INDEX_DIR"/APKINDEX.*.tar.gz "$tmp/index-copy/" || die 1 "cannot copy the checked APKINDEX"
# shellcheck disable=SC2086
"$APK" add --cache-max-age 525600 $pins || die 1 "apk add failed"
same=yes
for f in "$INDEX_DIR"/APKINDEX.*.tar.gz; do
  if ! { [ -f "$f" ] && [ -f "$tmp/index-copy/${f##*/}" ] && cmp -s "$f" "$tmp/index-copy/${f##*/}"; }; then
    same=no
  fi
done
for f in "$tmp/index-copy"/APKINDEX.*.tar.gz; do
  [ -f "$INDEX_DIR/${f##*/}" ] || same=no
done
[ "$same" = yes ] ||
  die 1 "the APKINDEX changed during apk add: apk did not install from the index whose dates were checked"
rm -f "$INDEX_DIR"/APKINDEX.*.tar.gz

have=$("$APK" info -v 2>/dev/null | sort) || die 1 "apk info -v failed"
want=$(printf '%s' "$want" | sort)
if [ "$have" != "$want" ]; then
  extra=$(printf '%s\n' "$have" | grep -vxF "$want" || true)
  missing=$(printf '%s\n' "$want" | grep -vxF "$have" || true)
  die 1 "installed packages differ from $LOCKS; not in the lock: [${extra:-none}]; locked but not installed: [${missing:-none}]"
fi

pyver=$(python3 --version 2>&1) || die 1 "python3 does not run: $pyver"
upstream=${python_pin%%_*}
upstream=${upstream%%-r*}
[ "$pyver" = "Python $upstream" ] || die 1 "python3 reports '$pyver', lock pins $upstream"
runtimes=$pyver
if [ -n "$node_pin" ]; then
  nodever=$(node --version 2>&1) || die 1 "node does not run: $nodever"
  upstream=${node_pin%%-r*}
  [ "$nodever" = "v$upstream" ] || die 1 "node reports '$nodever', lock pins $upstream"
  runtimes="$runtimes, node $nodever"
fi
printf '%s: %s packages installed as locked; %s\n' "$PROG" "$count" "$runtimes"
