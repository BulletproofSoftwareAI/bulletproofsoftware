#!/bin/sh
# install_wolfi_python.sh: install the role images' Python runtime from a lock.
#
# Usage (as root, in a Dockerfile RUN on the Wolfi base):
#   install_wolfi_python.sh LOCKFILE
#
# LOCKFILE is build/wolfi-python.lock. Its first non-comment line is the
# cooldown cutoff, "cutoff=<YYYY-MM-DD>"; then one "<name>=<version> <rule>
# built=<date> [fixes=<CVE,...> rebuild_of=<version>@<date>]" per line, blank and
# # lines ignored. <rule> is "cooled" (built on or before the cutoff), or
# "security" (built after it) with a fixes= list and the cooled build it
# rebuilds (docs/base-images.md): that build must be dated on or before the
# cutoff and be the same upstream version (only the -r<N> differs, and it is
# lower, built earlier); a new upstream release is not a security rebuild. Any
# other line is refused.
#
# The dates are not taken on trust. `apk update` fetches the repository's
# APKINDEX and verifies its signature against the keys in /etc/apk/keys (apk
# refuses an index it cannot verify). Every pin and every rebuild_of build must
# then be listed in that index, and the UTC date of its build time (the t:
# field) must equal the date the lock records. An index that cannot be fetched
# or read stops the build.
#
# It then runs `apk add --no-cache` with every pin, and fails unless `apk info
# -v` lists exactly the locked set: a package the lock does not name, or one at
# another version, stops the build. Finally `python3 --version` must report the
# locked Python 3.14. The index files `apk update` cached are removed.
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

[ "$#" -eq 1 ] || die 2 "usage: install_wolfi_python.sh LOCKFILE"
LOCK=$1
[ -f "$LOCK" ] && [ -r "$LOCK" ] || die 2 "lock $LOCK is missing or unreadable"

cutoff=
cutoff_n=
pins=
want=
checks=
python_pin=
count=0
rebuilds=0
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
      checks="$checks$name=$rb_ver $rb_date rebuild_of$NL"
      rebuilds=$((rebuilds + 1))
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
  checks="$checks$name=$version $built pin$NL"
  count=$((count + 1))
done < "$LOCK"

[ -n "$cutoff" ] || die 2 "lock $LOCK has no cutoff line"
[ "$count" -gt 0 ] || die 2 "lock $LOCK pins no package"
[ -n "$python_pin" ] || die 2 "lock $LOCK does not pin python-3.14"

# The signed index: fetched and verified by apk, then read for build times.
"$APK" update >/dev/null || die 1 "apk update failed: no verified APKINDEX to check the lock against"
tmp=$(mktemp -d) || die 1 "mktemp failed"
trap 'rm -f "$tmp/index" "$tmp/checks"; rmdir "$tmp" 2>/dev/null' EXIT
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
problems=$(awk '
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
    key = $1; date = $2; kind = $3
    if (!(key in when)) print kind " " key " is not in the signed APKINDEX"
    else if (when[key] != date) print kind " " key ": the signed APKINDEX dates it " when[key] ", the lock says " date
  }
' "$tmp/index" "$tmp/checks") || die 1 "cannot read the APKINDEX"
if [ -n "$problems" ]; then
  die 1 "the lock does not match the signed APKINDEX:$NL$problems"
fi
rm -f "$INDEX_DIR"/APKINDEX.*.tar.gz
printf '%s: signed APKINDEX: %s pins and %s rebuild_of builds listed with the recorded build dates (cutoff %s)\n' \
  "$PROG" "$count" "$rebuilds" "$cutoff"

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
