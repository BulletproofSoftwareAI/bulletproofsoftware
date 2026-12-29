#!/bin/sh
# release.sh: build, check and (only when told twice) publish a release of the role images.
#
#   sh build/release.sh --version X.Y.Z --patterns FILE all
#   sh build/release.sh --version X.Y.Z --patterns FILE --publish --confirm-publish vX.Y.Z all
#   sh build/release.sh --version X.Y.Z <step>...          one step, or a few, by name
#
# docs/plan.md Tasks 9.1 and 9.2, run by a person (the owner's ruling of 2026-11-18: releases
# are built and published from his Mac). .github/workflows/release.yml calls this same script.
# The owner's guide is docs/release.md.
#
# Steps, in the order `all` runs them. Each is the function step_<name> and can be run alone:
#
#   preflight     clean tree, HEAD on origin/main, tools at their pinned minimums, an image
#                 store that keeps manifest lists
#   components    stage the component sources at their components.lock commits
#   build         one `docker buildx bake` of the role images for linux/amd64 and
#                 linux/arm64, loaded into the local image store; nothing is pushed
#   export        each image's filesystem, per platform, into the work directory
#   risk          image-risk: no fixable HIGH or CRITICAL (trivy)                    [blocks]
#   gitleaks      gitleaks over each exported filesystem                              [blocks]
#   placeholders  no placeholders.txt value outside that file and its allow list      [blocks]
#   personal      the owner's personal-data patterns, read from outside this repo     [blocks]
#   sbom          an SPDX SBOM per image and platform (syft)                          [blocks]
#   licences      the licence inventory from the SBOMs, non-permissive items listed   [blocks]
#   tests         the container suite on the host's architecture, the smoke test on
#                 the other one under emulation                                       [blocks]
#   guard         the release guard: the two login tests exist, ran and passed        [blocks]
#   manifest      images.lock (digests only), compose.yaml and its checksum, notes    [blocks]
#   publish       LAST. Without both --publish and --confirm-publish v<version> it prints
#                 what it would push and where, and exits 0 having pushed nothing.
#
# A check that fails ends the run non-zero at once. Each check that passes leaves a record
# bound to the commit and to the digests of the images just built; `publish` refuses unless
# every record is there, so no step can be skipped on the way to a push.
#
# This script never creates a key, never signs any tool in to anything, and never prints a
# credential. Credentials in its environment are removed before the first tool starts; three
# are handed on, each to the one tool that needs it: BP_GIT_TOKEN to the component fetch,
# COSIGN_PASSWORD to `cosign sign`, GH_TOKEN to `gh`. The personal-data patterns have no
# default path: --patterns FILE or BP_SCRUB_PATTERNS names a file outside this repository.
#
# Exit codes: 0 done (a dry run included); 1 a check or a prerequisite failed; 2 usage.
set -eu
LC_ALL=C
export LC_ALL
umask 077

REGISTRY=ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-
GH_REPO=BulletproofSoftwareAI/bulletproofsoftware
# The role images, their variables and their bake targets are read at the start from the one
# list the repository keeps, build/check_images_lock.py's ROLES, with the compose service that
# builds each (release_lib.py roles): a new own image is a release role without a change here.
ROLES=
role_table=
PLATFORMS="linux/amd64 linux/arm64"
ALL_STEPS="preflight components build export risk gitleaks placeholders personal sbom licences tests guard manifest publish"
CHECKS="risk gitleaks placeholders personal sbom licences tests guard manifest"
PLACEHOLDER_LIST=images/init/rootfs/opt/bp/etc/placeholders.txt
GUARD_TESTS="test_login_requires_totp test_all_paths_redirect_to_setup_before_complete"
SMOKE_TEST=tests/container/test_lights.py::test_lights_all_green_after_setup
# An exported image filesystem with fewer regular files than this was not exported.
ROOTFS_FLOOR=10
# A placeholder at least this long is searched for anywhere; a shorter one (admin, password,
# memory, changeme) only where it stands as a whole value.
PLACEHOLDER_LONG=12
# A key that holds a secret, for the short placeholders: matched without regard to case.
SECRET_KEY='(pass|pw|pwd|secret|token|key|auth|cred)[A-Za-z0-9_.-]*'
# The content scans run this many greps at once, each over at most SCAN_BATCH files.
SCAN_JOBS=$(getconf _NPROCESSORS_ONLN 2>/dev/null) || SCAN_JOBS=4
case $SCAN_JOBS in '' | *[!0-9]* | 0) SCAN_JOBS=4 ;; esac
SCAN_BATCH=64
# build/placeholder-allow.lock: the placeholder-scan hits read and judged not to be a secret.
PLACEHOLDER_ALLOW=build/placeholder-allow.lock

# Pinned minimum versions. docker: the first engine whose default image store keeps manifest
# lists. buildx, trivy, gitleaks, gh: the versions whose options this script was checked
# against on 2026-11-18. syft, cosign: the first releases with `syft scan` and `cosign sign
# --yes`; neither was installed when this was written (docs/release.md, "Not yet proven").
MIN_DOCKER=29.0.0
MIN_BUILDX=0.38.1
MIN_TRIVY=0.69.1
MIN_GITLEAKS=8.30.1
MIN_SYFT=1.0.0
MIN_COSIGN=2.0.0
MIN_GH=2.103.3
MIN_PYTHON=3.11.0

say() { printf '==> %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
warn() { printf '    %s\n' "$*" >&2; }
die() { printf 'release.sh: %s\n' "$*" >&2; exit 1; }
usage() {
    printf '%s\n' \
        "usage: release.sh --version X.Y.Z [--patterns FILE] [--work DIR]" \
        "                  [--publish --confirm-publish vX.Y.Z] <step>..." \
        "steps: all, or any of: $ALL_STEPS" >&2
    exit 2
}

tmpdir=
cleanup() { if [ -n "$tmpdir" ]; then rm -rf "$tmpdir"; fi; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# --- credentials ------------------------------------------------------------------------------

# Take every credential out of the environment before any tool starts. The three this script
# has a use for are kept in shell variables, which no child process inherits.
git_token=
cosign_password=
gh_token=
strip_credentials() {
    git_token=${BP_GIT_TOKEN-}
    cosign_password=${COSIGN_PASSWORD-}
    gh_token=${GH_TOKEN-}
    # shellcheck disable=SC2013  # awk prints variable names only: one word each
    for _name in $(awk 'BEGIN {
            for (k in ENVIRON)
                if (k ~ /^[A-Za-z_][A-Za-z0-9_]*$/ &&
                    toupper(k) ~ /TOKEN|PASSWORD|PASSWD|SECRET|CREDENTIAL|PRIVATE_KEY|API_KEY|AUTH_CONFIG/)
                    print k
                else if (k ~ /^(TRIVY|GITLEAKS|SYFT)_/)
                    print k
        }' </dev/null); do
        unset "$_name"
    done
    # GH_HOST would point gh, and the token it holds for that host, at another server.
    unset DOCKER_DEFAULT_PLATFORM GH_HOST
}

run_stage() {
    if [ -n "$git_token" ]; then
        BP_GIT_TOKEN=$git_token python3 -I build/stage_component.py "$@"
    else
        python3 -I build/stage_component.py "$@"
    fi
}

run_cosign() {
    if [ "$1" = sign ] && [ -n "$cosign_password" ]; then
        COSIGN_PASSWORD=$cosign_password cosign "$@"
    else
        cosign "$@"
    fi
}

run_gh() {
    if [ -n "$gh_token" ]; then
        GH_TOKEN=$gh_token gh "$@"
    else
        gh "$@"
    fi
}

# --- helpers ----------------------------------------------------------------------------------

# -B: this script's own Python writes no __pycache__ into the checkout (-I ignores the
# PYTHON* variables, PYTHONDONTWRITEBYTECODE included).
py() { python3 -I -B "$root/build/release_lib.py" "$@"; }

# load_roles: ROLES and role_table from build/check_images_lock.py and compose.yaml.
load_roles() {
    role_table=$(py roles compose.yaml) ||
        die "The role images could not be read from build/check_images_lock.py and compose.yaml."
    ROLES=$(printf '%s\n' "$role_table" | awk '{ printf "%s%s", sep, $1; sep = " " }')
    [ -n "$ROLES" ] || die "build/check_images_lock.py names no role image."
}

# role_var ROLE: the variable compose.yaml reads the image of ROLE from.
role_var() { printf '%s\n' "$role_table" | awk -v role="$1" '$1 == role { print $2 }'; }

# role_target ROLE: the compose service, and so the bake target, that builds ROLE.
role_target() { printf '%s\n' "$role_table" | awk -v role="$1" '$1 == role { print $3 }'; }

# with_images <command...>: the command, with every own-image variable naming this release's
# image by tag (what compose.yaml and the container harness read), BP_BUSYBOX_IMAGE naming
# its init image (tests/container/test_scripts_busybox.py would otherwise run the :dev one),
# and BP_VERSION set to this release's version: compose.yaml passes it to every own image's
# build (plan Task 8.2, decision 10), every own Dockerfile refuses an empty one, and the
# container harness would otherwise take dev.env's development version as the images'.
with_images() {
    for _image_role in $ROLES; do
        set -- "$(role_var "$_image_role")=${REGISTRY}$_image_role:$version" "$@"
    done
    # PYTHONDONTWRITEBYTECODE: the suite's pytest (started without -I) writes no __pycache__
    # into images/ or home/, which check_tree refuses again at the publish step.
    env "BP_VERSION=$version" "BP_BUSYBOX_IMAGE=${REGISTRY}init:$version" PYTHONDONTWRITEBYTECODE=1 "$@"
}

digest_of() { awk -v role="$1" '$1 == role { print $2 }' "$work/build/digests"; }

# tag_is_checked ROLE WHEN: the local tag <name>:<version> names the checked image of ROLE.
# Use it only where nothing has been pushed yet: it says so when it stops.
tag_is_checked() {
    tag_names_checked "$1" ||
        die "The tag ${REGISTRY}$1:$version does not name the checked image $(digest_of "$1") $2; nothing was pushed."
}

# tag_names_checked ROLE: true when the local tag <name>:<version> names the checked image.
tag_names_checked() {
    _named=$(docker image inspect --format '{{.Id}}' "${REGISTRY}$1:$version" 2>/dev/null) || _named=
    [ "$_named" = "$(digest_of "$1")" ]
}

# pin_tags WHEN: point every role's tag <name>:<version> back at the image that was checked,
# from that image by digest, and prove it. Another build of the same version moves the tags;
# this undoes that, or stops when the checked image is gone.
pin_tags() {
    for _role in $ROLES; do
        docker tag "${REGISTRY}$_role@$(digest_of "$_role")" "${REGISTRY}$_role:$version" ||
            die "The checked image of $_role, $(digest_of "$_role"), is no longer in the local image store; build and check again."
        tag_is_checked "$_role" "$1"
    done
}

native_arch() {
    case $(uname -m) in
        arm64 | aarch64) echo arm64 ;;
        x86_64 | amd64) echo amd64 ;;
        *) die "This machine's architecture is neither arm64 nor amd64." ;;
    esac
}

# version_ge A B: true when version A (x.y.z) is at least B.
version_ge() {
    _old=$IFS
    IFS=.
    # shellcheck disable=SC2086  # split the two versions on the dots
    set -- $1 $2
    IFS=$_old
    if [ "$1" -ne "$4" ]; then [ "$1" -gt "$4" ]; return; fi
    if [ "$2" -ne "$5" ]; then [ "$2" -gt "$5" ]; return; fi
    [ "$3" -ge "$6" ]
}

# need_tool NAME MINIMUM <command that prints the version...>
need_tool() {
    _tool=$1
    _min=$2
    shift 2
    command -v "$1" >/dev/null 2>&1 ||
        die "$_tool is not installed; install $_tool $_min or newer, then run this again."
    _out=$("$@" 2>&1) || die "$_tool did not report its version."
    _found=$(printf '%s\n' "$_out" | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1)
    [ -n "$_found" ] || die "$_tool did not report its version."
    version_ge "$_found" "$_min" || die "$_tool $_found is older than the minimum $_min."
    note "$_tool $_found (minimum $_min)"
}

check_version() {
    case $version in
        '' | *[!0-9.]*) return 1 ;;
    esac
    printf '%s\n' "$version" | grep -Eqx '(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
}

check_tree() {
    _dirty=$(git status --porcelain) || die "git could not read the working tree."
    [ -z "$_dirty" ] ||
        die "The working tree has uncommitted or untracked files; commit or remove them, then run this again."
    check_contexts "remove them, then run this again"
    git rev-parse -q --verify refs/remotes/origin/main >/dev/null ||
        die "There is no origin/main in this checkout; fetch it, then run this again."
    git merge-base --is-ancestor "$commit" refs/remotes/origin/main ||
        die "HEAD is not a commit of origin/main; a release is cut only from main."
    if _tagged=$(git rev-parse -q --verify "refs/tags/v$version^{commit}" 2>/dev/null); then
        [ "$_tagged" = "$commit" ] ||
            die "The tag v$version already exists and points at another commit; choose the next version."
    fi
}

# check_contexts ADVICE: images/ and home/ hold only what git tracks, as git has it. Those two
# folders are copied into the images whole (each role's rootfs, bpinit, bpgateway, the home
# app), so a file git ignores there ships too: the 1.0.0 dry run of 2026-11-26 found a test's
# __pycache__/bp-login-shellcpython-314.pyc in the workspace image, holding the path of this
# machine it was compiled at. A tracked file marked skip-worktree or assume-unchanged is
# refused as well, since git status does not show its edits. git reads this checkout only (no
# inherited GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE) and with no file-system monitor or
# untracked cache. Only names inside the repository are printed. Run at preflight, around the
# build, and at publish.
check_contexts() {
    _untracked=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git -c core.fsmonitor=false \
        -c core.untrackedCache=false status --porcelain --ignored --untracked-files=all \
        -- images home) || die "git could not read the working tree."
    if [ -n "$_untracked" ]; then
        # git's two status letters, then a space, then the path.
        printf '%s\n' "$_untracked" | awk '{ s = substr($0, 1, 2); p = substr($0, 4)
            if (s == "??" || s == "!!") print "    not in git: " p
            else print "    changed from the commit: " p }' | head -n 20 >&2
        die "images/ or home/ holds files that are not the commit's (listed above), which the images would copy; $1."
    fi
    _listed=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git ls-files -v -- images home) ||
        die "git could not list the tracked files."
    _flagged=$(printf '%s\n' "$_listed" | grep -v '^H ') || [ "$?" -eq 1 ] ||
        die "git could not list the tracked files."
    if [ -n "$_flagged" ]; then
        printf '%s\n' "$_flagged" | sed 's/^[^ ]* /    hidden from git status: /' | head -n 20 >&2
        die "A tracked file under images/ or home/ is marked skip-worktree or assume-unchanged (listed above), so its edits would ship unseen; $1."
    fi
    # git records no more of a mode than the owner's execute bit, so git status is silent about a
    # checkout made under umask 077. The images copy the modes as they are, with root as the owner:
    # their users could then not read a file or start a service (rebuild of 1.0.7, 2026-12-24).
    _closed=$(for _top in images home; do
        [ -d "$_top" ] || continue
        find "$_top" \( -type d ! -perm -0055 \) -print \
            -o \( -type f \( ! -perm -0044 -o -perm -0100 ! -perm -0011 \) \) -print || exit 1
    done) || die "The modes of images/ and home/ could not be read."
    if [ -n "$_closed" ]; then
        printf '%s\n' "$_closed" | sed 's/^/    closed to other users: /' | head -n 20 >&2
        die "images/ or home/ holds files that the images' users could not read or run (listed above); run 'chmod -R go+rX images home' here, then run this again."
    fi
}

# check_private_file WHAT PATH: PATH is a readable regular file, neither a link nor reached
# through one, that no other user can read or change and its group cannot change. A file
# another user can rewrite can be swapped for one that disables a check or signs with
# another key.
check_private_file() {
    # A '..' after a linked folder is resolved by text in cd's logical path but by the link
    # when the file is read, so the two checks below could look at different folders.
    case /$2/ in
        */./* | */../*) die "$1 is named with a '.' or '..' folder in its path; name it by its real path." ;;
    esac
    if [ ! -f "$2" ] || [ -L "$2" ] || [ ! -r "$2" ]; then
        die "$1 cannot be read (it must be a regular file, not a link)."
    fi
    _dir=$(dirname -- "$2")
    _logical=$(CDPATH='' cd -- "$_dir" && pwd -L) || die "$1 cannot be read."
    _physical=$(CDPATH='' cd -- "$_dir" && pwd -P) || die "$1 cannot be read."
    [ "$_logical" = "$_physical" ] ||
        die "$1 is reached through a link; name it by its real path."
    _open=$(find "$2" -prune \( -perm -0001 -o -perm -0002 -o -perm -0004 -o -perm -0020 \) -print) ||
        die "$1 cannot be read."
    [ -z "$_open" ] ||
        die "$1 can be read or changed by other users; make it private with chmod 600."
    # shellcheck disable=SC2012  # one named file; only the ACL markers are read, never the name
    _acl=$(ls "$(acl_ls_flags)" -- "$2" | acl_lines) || die "$1 cannot be read."
    [ -z "$_acl" ] ||
        die "$1 has an access control list that may let other users read or change it; remove it (chmod -N on macOS)."
}

# acl_ls_flags: the ls flags that show access control lists. On Linux ls puts a "+" after
# the mode; macOS shows "@" there when the file also has extended attributes, so there the
# entries themselves are listed with -e, each on its own line as " 0: group:everyone allow write".
acl_ls_flags() {
    if [ "$(uname -s)" = Darwin ]; then
        printf '%s\n' -lde
    else
        printf '%s\n' -ld
    fi
}

# acl_lines: from that ls output on stdin, print the lines that show an access control list.
acl_lines() {
    awk '/^ [0-9]+: / || substr($1, 11, 1) == "+"'
}

# from_start PATH: PATH made absolute. A relative path is read from the folder the script was
# started in (it runs from the repository root), without the leading "./" that a shell's
# completion adds: "./x" would otherwise reach the '.'-folder and real-path checks as "<start>/./x".
from_start() {
    _path=$1
    case $_path in
        /*) printf '%s\n' "$_path"; return 0 ;;
    esac
    while :; do
        case $_path in
            ./*) _path=${_path#./} ;;
            /*) _path=${_path#/} ;;
            *) break ;;
        esac
    done
    case $_path in
        '' | .) printf '%s\n' "$start_dir" ;;
        *) printf '%s/%s\n' "$start_dir" "$_path" ;;
    esac
}

# check_patterns: the personal-data patterns are a readable file outside this repository.
check_patterns() {
    [ -n "$patterns" ] ||
        die "The personal-data scan needs its patterns, which are kept outside this repository; pass --patterns FILE or set BP_SCRUB_PATTERNS."
    patterns=$(from_start "$patterns")
    check_private_file "The personal-data patterns file" "$patterns"
    _where=$(CDPATH='' cd -- "$(dirname -- "$patterns")" && pwd -P)
    case $_where/ in
        "$root"/*) die "The personal-data patterns file is inside this repository; keep it outside." ;;
    esac
}

# check_work: the work folder holds the build record and the pass records, which are plain
# checksums anyone could recompute. They are trusted only because no one but this user can
# change the folder: it must not be a link, and it, its folders and its files down to the
# records (two levels; the exported images below are scanned, not trusted) must belong to this
# user and give no write permission to the group or to others. A folder the script makes is
# private already (umask 077).
check_work() {
    # No folder above it that others can write without the sticky bit: there, another user
    # could rename the work folder away and put one of their own in its place.
    _above=$work
    while [ "$_above" != / ] && [ -n "$_above" ]; do
        _above=$(dirname -- "$_above")
        # A link above it is refused as a link: find would judge the link's own mode, which
        # Linux shows as 0777 and macOS as the umask's, so the reason would depend on the OS.
        if [ -L "$_above" ]; then
            die "The work folder $work is reached through a link ($_above is one); name it by its real path."
        fi
        [ -e "$_above" ] || continue
        _open=$(find "$_above" -prune -perm -0002 ! -perm -1000 -print) ||
            die "The folders above the work folder $work could not be read."
        [ -z "$_open" ] ||
            die "The folder $_above, above the work folder, can be changed by other users (no sticky bit); use a --work folder under one only you can change."
    done
    [ -e "$work" ] || [ -L "$work" ] || return 0
    if [ -L "$work" ] || [ ! -d "$work" ]; then
        die "The work folder $work is a link or not a folder; name a private folder of your own."
    fi
    _physical=$(CDPATH='' cd -- "$work" && pwd -P) || die "The work folder $work could not be read."
    [ "$_physical" = "$work" ] ||
        die "The work folder $work is reached through a link (its real path is $_physical); name it by its real path."
    _uid=$(id -u) || die "id could not name this user."
    _open=$(find "$work" -maxdepth 2 \( ! -user "$_uid" -o -perm -0020 -o -perm -0002 \) -print) ||
        die "The work folder $work could not be read."
    [ -z "$_open" ] ||
        die "The work folder $work, or something in it, belongs to or can be changed by other users; use a folder only you can change (chmod -R go-w, or a new --work folder)."
    _acl=$(find "$work" -maxdepth 2 -exec ls "$(acl_ls_flags)" {} + | acl_lines) ||
        die "The work folder $work could not be read."
    [ -z "$_acl" ] ||
        die "The work folder $work, or something in it, has an access control list that may let other users change it; remove it (chmod -R -N on macOS)."
}

need_tmpdir() {
    if [ -z "$tmpdir" ]; then
        tmpdir=$(mktemp -d "${TMPDIR:-/tmp}/bp-release.XXXXXX")
        # Where the scanners run: an empty folder, an empty home and an empty ignore file, so
        # no trivy.yaml, .trivyignore, .gitleaksignore or .syft.yaml is picked up from the
        # checkout, an image or the home folder.
        mkdir "$tmpdir/empty" "$tmpdir/scanner-home"
        : >"$tmpdir/trivyignore"
    fi
}

load_state() {
    [ -s "$work/build/digests" ] ||
        die "There is no build record in $work; run the build step first."
    if [ -z "$state" ]; then
        state=$(py state "$commit" "$version" "$work/build/digests")
    fi
}

begin_check() {
    load_state
    mkdir -p "$work/passed"
    rm -f "$work/passed/$1"
    say "$2"
}

# pass_check NAME [EXTRA]: the record of a passed check: the state, then EXTRA if given.
pass_check() {
    printf '%s\n' "$state${2:+ $2}" >"$work/passed/$1"
    note "$1: passed"
}

require_check() {
    _record=
    if [ -f "$work/passed/$1" ]; then _record=$(cat "$work/passed/$1"); fi
    if [ "${_record%% *}" != "$state" ]; then
        die "The check '$1' has not passed for this commit and these images; run it (or 'all') first."
    fi
}

check_rootfs() {
    if [ ! -d "$3" ] || [ ! -f "$3.digest" ] || [ "$(cat "$3.digest")" != "$(digest_of "$1")" ]; then
        die "The exported filesystem of $1 ($2) is missing or is not of the image just built; run the export step again."
    fi
    _count=$(find "$3" -type f | head -n "$ROOTFS_FLOOR" | wc -l | tr -d ' ')
    [ "$_count" -ge "$ROOTFS_FLOOR" ] ||
        die "The exported filesystem of $1 ($2) has too few files to be an image; nothing was scanned."
}

# for_each_rootfs FUNCTION: FUNCTION ROLE ARCH DIR for every role image and platform, after
# checking that DIR is the export of the image just built and is not empty.
for_each_rootfs() {
    for _role in $ROLES; do
        for _platform in $PLATFORMS; do
            check_rootfs "$_role" "${_platform#linux/}" "$work/rootfs/$_role/${_platform#linux/}"
            "$1" "$_role" "${_platform#linux/}" "$work/rootfs/$_role/${_platform#linux/}"
        done
    done
}

# files_matching -F|-E|-iE|-IF|-IE|-IiE PATTERNS DIR: the regular files under DIR with a line
# matching one of PATTERNS, one per line (with -I..., binary files are skipped). Links are not followed. Fails when the listing or any grep fails;
# a grep stopped by a signal is named as such. The greps run SCAN_JOBS at a time, each writing
# its own file, so no two outputs interleave (the -iE pass over an exported filesystem took up
# to 5 minutes alone). Each inner script reads grep's status as `|| rc=$?`: where /bin/sh is
# bash and SHELLOPTS is in the environment, this script's `set -e` reaches every `sh -c`, and
# a bare grep that matched nothing (status 1) would end it. That stopped the 1.0.0 dry run of
# 2026-11-26 ("could not read python-services (amd64)") at its first batch without a match.
files_matching() {
    need_tmpdir
    _fm=$(mktemp -d "$tmpdir/match.XXXXXX") || return 1
    # find's own status, not a pipeline's: a listing that failed part-way scanned too little.
    find "$3" -type f -print0 >"$_fm/files" || { rm -rf "$_fm"; return 1; }
    _fm_rc=0
    # shellcheck disable=SC2016  # the inner script must reach sh unexpanded
    xargs -0 -P "$SCAN_JOBS" -n "$SCAN_BATCH" sh -c '
        mode=$1; patterns=$2; out=$(mktemp "$3/hits.XXXXXX") || exit 2; dir=$4; shift 4
        rc=0
        grep "$mode" -l -f "$patterns" -- "$@" >"$out" || rc=$?
        if [ "$rc" -gt 128 ]; then
            printf "release.sh: grep was stopped by signal %s while scanning %s file(s) from %s\n" \
                "$((rc - 128))" "$#" "${1#"$dir"/}" >&2
            exit 2
        fi
        [ "$rc" -le 1 ] || exit 2' sh "$1" "$2" "$_fm" "$3" <"$_fm/files" || _fm_rc=$?
    if [ "$_fm_rc" -eq 0 ]; then
        find "$_fm" -name 'hits.*' -type f -exec cat {} + || _fm_rc=$?
    fi
    rm -rf "$_fm"
    return "$_fm_rc"
}

# --- steps ------------------------------------------------------------------------------------

# changelog_section: this version's section of the commit's CHANGELOG.md, for the release page,
# in $tmpdir/changes. A step can run on its own, so the folder is made here.
changelog_section() {
    need_tmpdir
    git show "$commit:CHANGELOG.md" >"$tmpdir/changelog" 2>/dev/null ||
        die "CHANGELOG.md could not be read from commit $commit."
    py changelog "$tmpdir/changelog" "$version" >"$tmpdir/changes" ||
        die "CHANGELOG.md needs one section \"## $version - YYYY-MM-DD\" that says what changed; the release page shows it."
}

step_preflight() {
    say "Preflight for v$version at commit $commit"
    check_tree
    case " $run_steps " in
        *" personal "* | *" manifest "*) check_patterns ;;
    esac
    need_tool python3 "$MIN_PYTHON" python3 --version
    case " $run_steps " in
        *" manifest "*) changelog_section ;;
    esac
    need_tool docker "$MIN_DOCKER" docker --version
    need_tool "docker buildx" "$MIN_BUILDX" docker buildx version
    need_tool trivy "$MIN_TRIVY" trivy --version
    need_tool gitleaks "$MIN_GITLEAKS" gitleaks version
    need_tool syft "$MIN_SYFT" syft --version
    need_tool cosign "$MIN_COSIGN" cosign version
    need_tool gh "$MIN_GH" gh --version
    _store=$(docker info --format '{{.DriverStatus}}' 2>/dev/null) ||
        die "Docker is not running; start it, then run this again."
    case $_store in
        *io.containerd.snapshotter*) ;;
        *) die "Docker is not using the containerd image store, which a two-platform image needs; turn it on in Docker's settings." ;;
    esac
    note "containerd image store: on"
}

step_components() {
    say "Staging the component sources at their components.lock commits"
    for _files in build/components/*.files; do
        [ -f "$_files" ] || die "build/components holds no component file list."
        _component=$(basename "$_files" .files)
        note "$_component"
        # The script's umask 077 would reach the clone and so the image: every component file
        # root's alone, unreadable to the service users (the 2026-11-25 dry run's memory-setup
        # failed on its package.json). Staging runs under 022, and a staged file or folder that
        # others cannot read stops the run.
        (umask 022 && run_stage "$_component") ||
            die "The component $_component could not be staged at its locked commit."
        if [ ! -d "$root/.build/components/$_component" ] || [ -L "$root/.build/components/$_component" ]; then
            die "The component $_component was not staged in .build/components."
        fi
        _closed=$(find "$root/.build/components/$_component" \( \( -type f ! -perm -0044 \) -o \
            \( -type d ! -perm -0055 \) \) -print) ||
            die "The staged component $_component could not be read."
        _closed=$(printf '%s\n' "$_closed" | head -n 1)
        [ -z "$_closed" ] ||
            die "The staged component $_component holds ${_closed#"$root/"}, which the image's service users could not read."
    done
}

step_build() {
    say "Building the role images for $PLATFORMS (nothing is pushed)"
    mkdir -p "$work/build"
    # A new build makes new images: every earlier export and every earlier pass is void.
    rm -rf "$work/passed" "$work/rootfs" "$work/release"
    rm -f "$work/build/digests" "$work/build/metadata.json"
    # No provenance or SBOM attestation in the image index: no scan reads one, and a provenance
    # record would carry this machine's build details to the registry. (buildx's own --print
    # shows both as "disabled" with these two options; checked 2026-11-18, buildx 0.38.1.)
    set -- docker buildx bake --file compose.yaml --metadata-file "$work/build/metadata.json" --load \
        --provenance=false --sbom=false
    _first=1
    for _platform in $PLATFORMS; do
        if [ "$_first" = 1 ]; then
            set -- "$@" --set "*.platform=$_platform"
            _first=0
        else
            set -- "$@" --set "*.platform+=$_platform"
        fi
    done
    set -- "$@" --set "*.labels.org.opencontainers.image.version=$version" \
        --set "*.labels.org.opencontainers.image.revision=$commit"
    _pairs=
    for _role in $ROLES; do
        set -- "$@" "$(role_target "$_role")"
        _pairs="$_pairs $_role=$(role_target "$_role")"
    done
    check_contexts "remove them, then build again"
    with_images "$@" || die "The image build failed."
    # Again after the build: a file that appeared while it read the folders may be in an image.
    # Before the digests are recorded, so no later step can use these images.
    check_contexts "the images just built may hold them: remove them, then build again"
    # shellcheck disable=SC2086  # one ROLE=TARGET argument per role
    py digests "$work/build/metadata.json" $_pairs >"$work/build/digests.new" ||
        die "The build did not record an image digest for every role; nothing can be checked."
    mv "$work/build/digests.new" "$work/build/digests"
    state=
    for _role in $ROLES; do
        note "${REGISTRY}$_role:$version  $(digest_of "$_role")"
    done
}

step_export() {
    load_state
    say "Exporting each image's filesystem, per platform"
    for _role in $ROLES; do
        for _platform in $PLATFORMS; do
            _arch=${_platform#linux/}
            _dest=$work/rootfs/$_role/$_arch
            rm -rf "$_dest" "$_dest.digest" "$_dest.tar"
            mkdir -p "$_dest"
            _digest=$(digest_of "$_role")
            _cid=$(docker create --platform "$_platform" "${REGISTRY}$_role@$_digest" /bin/true) ||
                die "The $_role image for $_platform is not in the local image store."
            docker export --output "$_dest.tar" "$_cid" ||
                die "The $_role ($_arch) filesystem could not be exported."
            docker rm "$_cid" >/dev/null
            # docker export adds the container runtime's character devices, which only root
            # may create: they are dropped by entry type (never by a name made into a pattern,
            # which the image could choose), with any hard link to them; everything else,
            # a regular file under dev/ included, is unpacked and scanned.
            tar -tf "$_dest.tar" >/dev/null ||
                die "The $_role ($_arch) filesystem export is not a whole tar."
            py strip-devices "$_dest.tar" "$_dest.files.tar" >/dev/null ||
                die "The $_role ($_arch) filesystem could not be read as a tar."
            mv -f "$_dest.files.tar" "$_dest.tar"
            tar -xf "$_dest.tar" -C "$_dest" ||
                die "The $_role ($_arch) filesystem could not be unpacked."
            rm -f "$_dest.tar"
            chmod -R u+rwX "$_dest"
            printf '%s\n' "$_digest" >"$_dest.digest"
            check_rootfs "$_role" "$_arch" "$_dest"
            note "$_role ($_arch): $_dest"
        done
    done
}

risk_one() {
    _report=$work/risk/$1-$2.json
    (cd "$tmpdir/empty" && trivy rootfs --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed \
        --ignorefile "$tmpdir/trivyignore" --skip-version-check --no-progress \
        --format json --output "$_report" "$3") ||
        die "image-risk: trivy could not scan $1 ($2); nothing was published."
    note "$1 ($2):"
    py trivy-verdict "$_report" ||
        die "image-risk: $1 ($2) has a fixable HIGH or CRITICAL finding, or was not scanned; nothing was published."
}

step_risk() {
    begin_check risk "image-risk: no fixable HIGH or CRITICAL (trivy)"
    need_tmpdir
    mkdir -p "$work/risk"
    for_each_rootfs risk_one
    pass_check risk
}

gitleaks_one() {
    note "$1 ($2)"
    # gitleaks would read a .gitleaks.toml and a .gitleaksignore at the root of what it scans:
    # the image's own. Either, as a file or as a link (even a dangling one), stops the run.
    for _own in .gitleaks.toml .gitleaksignore; do
        if [ -e "$3/$_own" ] || [ -L "$3/$_own" ]; then
            die "The image $1 ($2) holds a gitleaks configuration ($_own) at its root, which would decide its own scan; nothing was published."
        fi
    done
    # gitleaks exits 3 on a finding (--exit-code 3) and 1 on its own errors, so a scan that
    # failed is never read as one that found something the allow list accepts.
    rm -f "$work/gitleaks/$1-$2.json"
    _rc=0
    (cd "$tmpdir/empty" && gitleaks dir --no-banner --redact --exit-code 3 --ignore-gitleaks-allow \
        --gitleaks-ignore-path "$tmpdir/empty" --report-format json \
        --report-path "$work/gitleaks/$1-$2.json" "$3") || _rc=$?
    case $_rc in
        0 | 3) ;;
        *) die "gitleaks could not scan $1 ($2) (exit $_rc); nothing was published." ;;
    esac
    # A finding passes only when build/gitleaks-allow.lock names it by rule, path and line AND
    # the file still has the pinned SHA-256; an entry that matched nothing stops the run too.
    py gitleaks-allow "$work/gitleaks/$1-$2.json" "$3" "$1" "$root/build/gitleaks-allow.lock" >&2 ||
        die "gitleaks found a secret in $1 ($2) that build/gitleaks-allow.lock does not accept; nothing was published."
}

step_gitleaks() {
    begin_check gitleaks "gitleaks over each exported filesystem"
    need_tmpdir
    mkdir -p "$work/gitleaks"
    for_each_rootfs gitleaks_one
    pass_check gitleaks
}

# placeholder_patterns MODE ROLE ARCH DIR: for each file under DIR that a MODE pattern matches
# (but the installed list itself, when it is the list), one line "MODE<tab>N<tab>FILE" per
# pattern N (the line of that mode's pattern file) the file matches, in $tmpdir/attributed.
# Binary files are skipped (grep -I; the owner's ruling of 2026-11-28, "Make the scan skip
# binary files"): GNU grep reads a NUL byte in a binary file as a line end, so the whole-line
# patterns matched strings inside libc.so.6, libpython and other binaries (118 hits in the
# hosted re-check of v1.0.0, run 46154177310) that the Mac's grep does not match; with -I both
# greps give the same answer. A placeholder inside a binary file is not looked for.
placeholder_patterns() {
    case $1 in
        -F) _set=fixed ;;
        -E) _set=value ;;
        -iE) _set=keyed ;;
        *) die "No placeholder pattern set for grep mode $1." ;;
    esac
    [ -s "$tmpdir/placeholders.$_set" ] || return 0
    files_matching "-I${1#-}" "$tmpdir/placeholders.$_set" "$4" >"$tmpdir/hits" ||
        die "The placeholder scan could not read $2 ($3); nothing was published."
    : >"$tmpdir/hits.kept"
    while IFS= read -r _hit; do
        # The list itself is allowed where it is installed, and only when it is the list.
        if [ "${_hit#"$4"/}" = opt/bp/etc/placeholders.txt ] &&
            cmp -s "$_hit" "$root/$PLACEHOLDER_LIST"; then
            continue
        fi
        printf '%s\0' "$_hit" >>"$tmpdir/hits.kept"
    done <"$tmpdir/hits"
    [ -s "$tmpdir/hits.kept" ] || return 0
    _pa=$(mktemp -d "$tmpdir/attribute.XXXXXX") || die "Cannot make a temporary folder."
    # One file per invocation: each pattern of the mode in turn, so a hit names its patterns.
    # shellcheck disable=SC2016  # the inner script must reach sh unexpanded
    xargs -0 -P "$SCAN_JOBS" -n 1 sh -c '
        mode=$1; split=$2; count=$3; out=$(mktemp "$4/hits.XXXXXX") || exit 2; dir=$5; file=$6
        n=1; found=0
        while [ "$n" -le "$count" ]; do
            rc=0
            grep "$mode" -q -I -f "$split.$n" -- "$file" || rc=$?
            if [ "$rc" -eq 0 ]; then
                printf "%s\t%s\t%s\n" "${mode#-}" "$n" "$file" >>"$out"
                found=$((found + 1))
            elif [ "$rc" -gt 128 ]; then
                printf "release.sh: grep was stopped by signal %s while reading %s\n" \
                    "$((rc - 128))" "${file#"$dir"/}" >&2
                exit 2
            elif [ "$rc" -ne 1 ]; then
                exit 2
            fi
            n=$((n + 1))
        done
        # The whole set matched, so one pattern must: none is a hit this step cannot name.
        if [ "$found" -eq 0 ]; then
            printf "release.sh: %s matched the placeholder patterns but no single one\n" \
                "${file#"$dir"/}" >&2
            exit 2
        fi' sh "$1" "$tmpdir/split.$_set" "$(wc -l <"$tmpdir/placeholders.$_set" | tr -d ' ')" \
        "$_pa" "$4" <"$tmpdir/hits.kept" ||
        die "The placeholder scan could not read $2 ($3); nothing was published."
    find "$_pa" -name 'hits.*' -type f -exec cat {} + >>"$tmpdir/attributed" ||
        die "The placeholder scan could not read its own results for $2 ($3)."
    rm -rf "$_pa"
}

placeholders_one() {
    : >"$tmpdir/attributed"
    for _mode in -F -E -iE; do
        placeholder_patterns "$_mode" "$1" "$2" "$3"
    done
    # A hit passes only when build/placeholder-allow.lock names it by role, platform, mode,
    # patterns and path, the file still has the pinned SHA-256 and the list is the one the
    # lock was read against; an entry that matched nothing stops the run too.
    _status=0
    py placeholder-allow "$tmpdir/attributed" "$3" "$1" "$2" "$root/$PLACEHOLDER_ALLOW" \
        "$root/$PLACEHOLDER_LIST" "$tmpdir/placeholders.all" >&2 || _status=$?
    case $_status in
        0) ;;
        1) placeholder_refused=$((placeholder_refused + 1)) ;;
        *) die "The placeholder allow list could not be checked for $1 ($2); nothing was published." ;;
    esac
    note "$1 ($2): scanned"
}

step_placeholders() {
    begin_check placeholders "Placeholder scan: no placeholders.txt value outside that file"
    need_tmpdir
    : >"$tmpdir/placeholders.fixed"
    : >"$tmpdir/placeholders.value"
    : >"$tmpdir/placeholders.keyed"
    _quote="'"
    _values=0
    while IFS= read -r _line; do
        _value=$(printf '%s\n' "$_line" | sed 's/[[:space:]]*$//')
        case $_value in
            '' | '#'*) continue ;;
            *[!A-Za-z0-9_-]*)
                die "A line of $PLACEHOLDER_LIST cannot be scanned for safely (letters, digits, - and _ only)." ;;
        esac
        _values=$((_values + 1))
        if [ "${#_value}" -ge "$PLACEHOLDER_LONG" ]; then
            printf '%s\n' "$_value" >>"$tmpdir/placeholders.fixed"
        else
            # A short one is a common word (admin, password, memory, changeme), so it counts
            # where it stands as a value: a whole line; the value of a secret-like key
            # (pass, pw, secret, token, key, auth, cred, in any case), quoted and followed by
            # anything, or unquoted and followed by a space, ;, #, & or the line's end; or the
            # whole text of an element with such a name. Also: the password of a URL
            # (://user:VALUE@), the last field of a line of five or more fields split by
            # colons (a .pgpass line), and VALUE after requirepass, Bearer, Basic, SECRET_KEY
            # or a --flag with a secret-like name, separated by spaces. Not as a quoted word in
            # code or an HTML attribute such as type="password", which this repo's own home
            # app ships.
            {
                printf '^[[:space:]]*["%s]?%s["%s]?[[:space:]]*$\n' "$_quote" "$_value" "$_quote"
                printf '://[^/@:[:space:]]*:%s@\n' "$_value"
                printf '^([^:]*:){4,}["%s]?%s["%s]?[[:space:]]*$\n' "$_quote" "$_value" "$_quote"
                # Bearer and Basic only as the scheme of an Authorization header, in the case
                # the header uses: not the words of prose ("a basic memory cache").
                printf '([Aa]uthorization|AUTHORIZATION)["%s]?[[:space:]]*[=:][[:space:]]*["%s]?(Bearer|Basic)[[:space:]]+%s([^A-Za-z0-9_-]|$)\n' \
                    "$_quote" "$_quote" "$_value"
            } >>"$tmpdir/placeholders.value"
            {
                printf '(SECRET_KEY|requirepass)[[:space:]]+["%s]?%s([^A-Za-z0-9_-]|$)\n' \
                    "$_quote" "$_value"
                printf -- '--[A-Za-z0-9_.-]*%s[[:space:]]+["%s]?%s([^A-Za-z0-9_-]|$)\n' "$SECRET_KEY" \
                    "$_quote" "$_value"
                # A secret keyword as a whole word, spaces, then the value: SQL (PASSWORD 'x'),
                # .netrc (password x), valkey (masterauth x, requirepass x). Only these whole
                # words, not every secret-like stem: init's own secrets table has the line
                # "valkey password", where "key" is part of a name.
                printf '(^|[^A-Za-z0-9_])(password|passwd|pass|pwd|secret|token|auth|masterauth|requirepass)[[:space:]]+["%s]?%s["%s]?([^A-Za-z0-9_-]|$)\n' \
                    "$_quote" "$_value" "$_quote"
                printf '%s["%s]?[[:space:]]*[=:][[:space:]]*["%s]%s["%s]\n' "$SECRET_KEY" \
                    "$_quote" "$_quote" "$_value" "$_quote"
                printf '%s["%s]?[[:space:]]*[=:][[:space:]]*%s([[:space:];#&]|$)\n' "$SECRET_KEY" \
                    "$_quote" "$_value"
                printf '<[A-Za-z0-9_.:-]*%s[^>]*>[[:space:]]*%s[[:space:]]*</\n' "$SECRET_KEY" \
                    "$_value"
            } >>"$tmpdir/placeholders.keyed"
        fi
    done <"$root/$PLACEHOLDER_LIST"
    [ "$_values" -gt 0 ] || die "$PLACEHOLDER_LIST holds no values; nothing was scanned for."
    note "$_values placeholder values"
    # The three pattern files as one, for the lock's `patterns sha256=` line: the numbers in the
    # lock are lines of these files, which release.sh builds, not of placeholders.txt itself.
    # Each set's header names its grep mode too (placeholder_patterns), so a changed mode or
    # mapping changes the hash as a changed pattern does.
    for _set in fixed:-F value:-E keyed:-iE; do
        printf '# %s %s\n' "${_set%%:*}" "${_set#*:}"
        cat "$tmpdir/placeholders.${_set%%:*}"
    done >"$tmpdir/placeholders.all"
    # Before any scan: a lock read against another list or other patterns accepts nothing.
    _status=0
    py placeholder-lock "$root/$PLACEHOLDER_ALLOW" "$root/$PLACEHOLDER_LIST" \
        "$tmpdir/placeholders.all" >&2 || _status=$?
    case $_status in
        0) ;;
        1) die "$PLACEHOLDER_ALLOW was read against another placeholder list or other patterns; nothing was published." ;;
        *) die "$PLACEHOLDER_ALLOW cannot be read; nothing was published." ;;
    esac
    # Each pattern on its own too, numbered by its line, for naming which patterns a hit matched.
    for _set in fixed value keyed; do
        _n=0
        while IFS= read -r _pattern; do
            _n=$((_n + 1))
            printf '%s\n' "$_pattern" >"$tmpdir/split.$_set.$_n"
        done <"$tmpdir/placeholders.$_set"
    done
    placeholder_refused=0
    for_each_rootfs placeholders_one
    [ "$placeholder_refused" -eq 0 ] ||
        die "A known placeholder secret is in an image ($placeholder_refused image(s), listed above) that $PLACEHOLDER_ALLOW does not accept; nothing was published."
    pass_check placeholders
}

personal_one() {
    _list=$work/personal/$1-$2.files
    files_matching -E "$tmpdir/personal" "$3" >"$tmpdir/hits" ||
        die "The personal-data scan could not read $1 ($2); nothing was published."
    : >"$_list"
    while IFS= read -r _hit; do
        printf '%s\n' "${_hit#"$3"/}" >>"$_list"
    done <"$tmpdir/hits"
    _inside=$(wc -l <"$_list" | tr -d ' ')
    # find's own status, not a pipeline's: a listing that failed part-way scanned too little.
    (CDPATH='' cd -- "$3" && find .) >"$tmpdir/names" ||
        die "The personal-data scan could not read the path names of $1 ($2); nothing was published."
    # grep -c exits 1 when it counted none; anything above that is grep failing.
    _named=$(grep -cE -f "$tmpdir/personal" "$tmpdir/names") ||
        [ "$?" -eq 1 ] ||
        die "The personal-data scan could not read the path names of $1 ($2); nothing was published."
    note "$1 ($2): $_inside file(s) with a match, $_named path name(s) with a match"
    if [ "$_inside" -gt 0 ]; then
        warn "the files with a match in $1 ($2) are listed in $_list"
    fi
    personal_hits=$((personal_hits + _inside + _named))
}

# load_personal_patterns: the patterns, without blank and comment lines, in $tmpdir/personal.
load_personal_patterns() {
    check_patterns
    need_tmpdir
    grep -v '^[[:space:]]*$' "$patterns" | grep -v '^[[:space:]]*#' >"$tmpdir/personal" || true
    [ -s "$tmpdir/personal" ] || die "The personal-data patterns file holds no pattern."
    _status=0
    grep -qE -f "$tmpdir/personal" </dev/null 2>/dev/null || _status=$?
    [ "$_status" -le 1 ] ||
        die "A line of the personal-data patterns file is not a valid extended regular expression."
}

step_personal() {
    begin_check personal "Personal-data scan (patterns from outside this repository)"
    # Neither a pattern nor a matched text is ever printed: counts, and file names in a list.
    load_personal_patterns
    note "$(wc -l <"$tmpdir/personal" | tr -d ' ') pattern(s)"
    mkdir -p "$work/personal"
    personal_hits=0
    for_each_rootfs personal_one
    [ "$personal_hits" -eq 0 ] ||
        die "The personal-data scan found $personal_hits match(es) in the images; nothing was published."
    pass_check personal
}

sbom_one() {
    _sbom=$work/sbom/sbom-$1-$2.spdx.json
    # Named after the image, with paths relative to the export: never the path it lies at here.
    # For a folder, syft reads npm's lock files only, and finds none in the images: without the added
    # cataloger the SBOMs up to v1.0.7 left out every npm package. sbom-check compares.
    (cd "$tmpdir/empty" && HOME=$tmpdir/scanner-home XDG_CONFIG_HOME=$tmpdir/scanner-home \
        SYFT_CHECK_FOR_APP_UPDATE=false syft scan "dir:$3" --base-path "$3" \
        --select-catalogers +javascript-package-cataloger \
        --source-name "bulletproofsoftware-$1" --source-version "$version" \
        --output "spdx-json=$_sbom") ||
        die "The SBOM of $1 ($2) could not be made; nothing was published."
    _status=0
    _summary=$(py sbom-check "$_sbom" "$3") || _status=$?
    case $_status in
        0) ;;
        1) die "The SBOM of $1 ($2) lists no package; nothing was published." ;;
        3) die "The SBOM of $1 ($2) leaves out packages of the image (listed above); nothing was published." ;;
        *) die "The SBOM of $1 ($2) could not be checked; nothing was published." ;;
    esac
    note "$1 ($2): $_summary"
}

step_sbom() {
    begin_check sbom "SBOM per image and platform (syft, SPDX)"
    need_tmpdir
    rm -rf "$work/sbom"
    mkdir -p "$work/sbom"
    for_each_rootfs sbom_one
    pass_check sbom
}

step_licences() {
    begin_check licences "Licence inventory from the SBOMs"
    require_check sbom
    mkdir -p "$work/licences"
    _summary=$(py licences "$work/licences/licences.md" "$work/sbom"/sbom-*.spdx.json) ||
        die "The licence inventory could not be made from the SBOMs; nothing was published."
    note "$_summary; for the owner to read: $work/licences/licences.md"
    pass_check licences
}

# fetch_vendor_images ARCH: compose.yaml's vendor images (pgvector, qdrant, valkey and, since G6,
# markdown-for-agents' release image), each by its
# digest, for linux/ARCH. The suite never pulls these (tests/container/compose_harness.py), and with
# the containerd image store an image held for one platform is "found but does not provide" the
# other: the 1.0.0 dry run of 2026-11-27 failed its amd64 smoke test on qdrant that way. A pull
# by digest adds that platform's content and removes none; no own image or tag is touched
# (pin_tags and tag_is_checked still prove the own tags). The Playwright image of
# tests/container/test_browser.py is not in compose.yaml: it must already be local (docs/release.md).
fetch_vendor_images() {
    _vendor=$(py vendor-images compose.yaml) ||
        die "The vendor images could not be read from compose.yaml; nothing was published."
    _count=0
    for _ref in $_vendor; do
        docker pull --quiet --platform "linux/$1" "$_ref" >/dev/null ||
            die "The vendor image $_ref could not be fetched for linux/$1; nothing was published."
        _count=$((_count + 1))
    done
    note "$_count vendor image(s) fetched by digest for linux/$1"
}

step_tests() {
    begin_check tests "Container suite and smoke test, on this release's images"
    _native=$(native_arch)
    if [ "$_native" = arm64 ]; then _other=amd64; else _other=arm64; fi
    _python=${BP_RELEASE_PYTHON:-python3}
    rm -rf "$work/tests"
    mkdir -p "$work/tests"
    pin_tags "before the tests"
    fetch_vendor_images "$_native"
    fetch_vendor_images "$_other"
    note "the tests/container suite, all but the signin tests, on linux/$_native (native)"
    # Not `signin`: those tests need Claude Code signed in inside the test stack, which no
    # automated run has (pytest.ini); they fail by design, and docs/release-checklist.md row 4.1
    # covers their claim by hand. The merge trains' suites leave them out the same way. The
    # 1.0.0 dry run of 2026-11-26 failed test_dispatch_refuses_unverified_install on this.
    with_images "$_python" -m pytest -q -m "container and not signin" tests/container \
        -p no:cacheprovider \
        "--junitxml=$work/tests/container.xml" ||
        die "The container suite failed on linux/$_native; nothing was published."
    note "the smoke test (start, setup, lights green) on linux/$_other (emulated)"
    with_images env "DOCKER_DEFAULT_PLATFORM=linux/$_other" "$_python" -m pytest -q -m container \
        "$SMOKE_TEST" -p no:cacheprovider "--junitxml=$work/tests/smoke.xml" ||
        die "The smoke test failed on linux/$_other (emulated); nothing was published."
    py junit-passed "$work/tests/smoke.xml" "${SMOKE_TEST##*::}" >&2 ||
        die "The smoke test did not run and pass on linux/$_other (emulated); nothing was published."
    for _role in $ROLES; do
        tag_is_checked "$_role" "any more: it moved while the tests ran, so they did not test it"
    done
    printf '%s\n' "- Container suite (tests/container, all but the signin tests, which docs/release-checklist.md row 4.1 covers by hand): linux/$_native (native)" \
        "- Smoke test (start, setup, lights green): linux/$_other (emulated)" >"$work/tests/platforms"
    pass_check tests
}

step_guard() {
    begin_check guard "Release guard: the login tests exist, ran and passed"
    require_check tests
    _refusal="The release guard refuses to publish: $GUARD_TESTS must exist in tests/container, run and pass."
    for _test in $GUARD_TESTS; do
        grep -q "^def $_test(" tests/container/*.py 2>/dev/null || die "$_refusal"
    done
    # shellcheck disable=SC2086  # one argument per test name
    py junit-passed "$work/tests/container.xml" $GUARD_TESTS >&2 || die "$_refusal"
    pass_check guard
}

# write_lock FILE: the images.lock of this build, digests only.
write_lock() {
    {
        printf '%s\n' "# images.lock of bulletproofsoftware v$version (commit $commit)." \
            "# Install: docker compose --env-file images.lock up -d" \
            "# Every own image is named by digest; a tag is never followed."
        for _role in $ROLES; do
            printf '%s=%s%s@%s\n' "$(role_var "$_role")" "$REGISTRY" "$_role" "$(digest_of "$_role")"
        done
    } >"$1"
}

step_manifest() {
    begin_check manifest "Release files: images.lock, compose.yaml and its checksum, SBOMs, notes"
    require_check sbom
    require_check licences
    require_check tests
    _out=$work/release
    rm -rf "$_out"
    mkdir -p "$_out"
    write_lock "$_out/images.lock"
    python3 -I build/check_images_lock.py "$_out/images.lock" ||
        die "images.lock does not name every own image by digest; nothing was published."
    git show "$commit:compose.yaml" >"$_out/compose.yaml" ||
        die "compose.yaml could not be read from commit $commit."
    _sum=$(py sha256 "$_out/compose.yaml")
    printf '%s  compose.yaml\n' "$_sum" >"$_out/compose.yaml.sha256"
    # Code Hardener beside the stack (F2): the setup script and the override it puts on Code
    # Hardener's own compose file, from the same commit (docs/install.md, step 4).
    for _ch in codehardener-setup.sh codehardener.bps.yaml; do
        git show "$commit:codehardener/$_ch" >"$_out/$_ch" ||
            die "codehardener/$_ch could not be read from commit $commit."
    done
    # AgentXDR beside the stack (C5.3): the overlay the picker writes into AgentXDR's folder
    # while the dashboard is installed (catalog.json, stack_overlay), from the same commit.
    git show "$commit:agentxdr/agentxdr.bps.yaml" >"$_out/agentxdr.bps.yaml" ||
        die "agentxdr/agentxdr.bps.yaml could not be read from commit $commit."
    # The picker (reset plan section 3): one command for any one tool, any few, or all of them,
    # and the catalog it reads, from the same commit.
    for _pk in bulletproof-install.sh catalog.json; do
        git show "$commit:$_pk" >"$_out/$_pk" ||
            die "$_pk could not be read from commit $commit."
    done
    cp "$work/sbom"/sbom-*.spdx.json "$_out/"
    cp "$work/licences/licences.md" "$_out/licences.md"
    changelog_section
    {
        printf '%s\n' "# bulletproofsoftware v$version" "" "Commit: $commit" "" "## What changed" ""
        cat "$tmpdir/changes"
        printf '%s\n' "" "## Install" "" \
            "Download compose.yaml and images.lock from this release, then:" "" \
            "    docker compose --env-file images.lock up -d" "" \
            "## Images (linux/amd64 and linux/arm64, named by digest)" ""
        for _role in $ROLES; do
            printf '%s\n' "- ${REGISTRY}$_role@$(digest_of "$_role")"
        done
        printf '%s\n' "" "## How this release was tested" ""
        cat "$work/tests/platforms"
        printf '%s\n' "" "## Files" "" \
            "- compose.yaml and compose.yaml.sha256: the stack and its checksum." \
            "- images.lock: the images above, as the env file compose reads." \
            "- codehardener-setup.sh and codehardener.bps.yaml: Code Hardener beside the stack (optional; docs/install.md, step 4)." \
            "- agentxdr.bps.yaml: AgentXDR beside the stack, so the dashboard can read its health; the picker uses it (docs/install.md, \"Pick your tools\")." \
            "- bulletproof-install.sh and catalog.json: the picker, to install any one tool, any few or all of them (docs/install.md, \"Pick your tools\")." \
            "- sbom-<role>-<platform>.spdx.json: one SBOM per image and platform." \
            "- licences.md: the licence inventory made from the SBOMs." \
            "- SHA256SUMS: the checksum of every file above."
    } >"$_out/notes.md"
    py sums "$_out" >"$work/SHA256SUMS.new"
    mv "$work/SHA256SUMS.new" "$_out/SHA256SUMS"
    release_files_are_clean "$_out"
    note "$_out"
    # The record holds the checksum of SHA256SUMS: the list, and so every file, is fixed here.
    pass_check manifest "$(py sha256 "$_out/SHA256SUMS")"
}

# release_files_are_clean DIR: no file to be published holds a path of this machine (the
# checkout, the work directory, the home directory) or a match of the personal-data patterns.
# Only the names of the release files are printed, never a path or a match.
release_files_are_clean() {
    load_personal_patterns
    : >"$tmpdir/local-paths"
    for _path in "$root" "$work" "${HOME-}"; do
        case $_path in
            '' | /) continue ;;
        esac
        printf '%s\n' "$_path" >>"$tmpdir/local-paths"
    done
    files_matching -F "$tmpdir/local-paths" "$1" >"$tmpdir/hits" ||
        die "The release files could not be read; nothing was published."
    if [ -s "$tmpdir/hits" ]; then
        while IFS= read -r _hit; do
            warn "a local path of this machine is in ${_hit#"$1"/}"
        done <"$tmpdir/hits"
        die "A release file holds a local path of this machine (listed above); nothing was published."
    fi
    files_matching -E "$tmpdir/personal" "$1" >"$tmpdir/hits" ||
        die "The release files could not be read; nothing was published."
    if [ -s "$tmpdir/hits" ]; then
        while IFS= read -r _hit; do
            warn "a personal-data match is in ${_hit#"$1"/}"
        done <"$tmpdir/hits"
        die "The personal-data scan found a match in a release file (listed above); nothing was published."
    fi
    note "release files: no local path, no personal-data match"
}

# verify_release_files: the files about to be published are the ones the manifest step wrote.
verify_release_files() {
    _out=$work/release
    need_tmpdir
    write_lock "$tmpdir/images.lock"
    cmp -s "$tmpdir/images.lock" "$_out/images.lock" ||
        die "images.lock in $_out is not the lock of the images that were checked; run the manifest step again."
    _record=$(cat "$work/passed/manifest")
    if [ ! -f "$_out/SHA256SUMS" ] || [ "$(py sha256 "$_out/SHA256SUMS")" != "${_record#* }" ]; then
        die "A release file in $_out changed after the checks; run the manifest step again."
    fi
    py sums "$_out" >"$tmpdir/SHA256SUMS"
    cmp -s "$tmpdir/SHA256SUMS" "$_out/SHA256SUMS" ||
        die "A release file in $_out changed after the checks; run the manifest step again."
    git show "$commit:compose.yaml" >"$tmpdir/compose.yaml" ||
        die "compose.yaml could not be read from commit $commit."
    cmp -s "$tmpdir/compose.yaml" "$_out/compose.yaml" ||
        die "compose.yaml in $_out is not the commit's compose.yaml; run the manifest step again."
}

# signing_config: the owner's choice between a key pair and keyless signing. Until he has made
# it and set it, this fails with one sentence. It never creates a key.
signing_config() {
    case ${BP_COSIGN_MODE-} in
        key)
            case ${BP_COSIGN_KEY-} in
                awskms://* | gcpkms://* | azurekms://* | hashivault://* | k8s://*) ;;
                *) [ -z "${BP_COSIGN_KEY-}" ] || BP_COSIGN_KEY=$(from_start "$BP_COSIGN_KEY")
                if [ -z "${BP_COSIGN_KEY-}" ] || [ ! -e "$BP_COSIGN_KEY" ]; then
                    die "Signing with a key pair needs BP_COSIGN_KEY to name your private key's file or key service (docs/release.md, 'Signing')."
                fi
                check_private_file "The private key's file (BP_COSIGN_KEY)" "$BP_COSIGN_KEY" ;;
            esac
            [ -z "${BP_COSIGN_PUBLIC_KEY-}" ] || BP_COSIGN_PUBLIC_KEY=$(from_start "$BP_COSIGN_PUBLIC_KEY")
            if [ -z "${BP_COSIGN_PUBLIC_KEY-}" ] || [ ! -e "$BP_COSIGN_PUBLIC_KEY" ]; then
                die "Signing with a key pair needs BP_COSIGN_PUBLIC_KEY to name your public key's file (docs/release.md, 'Signing')."
            fi
            check_private_file "The public key's file (BP_COSIGN_PUBLIC_KEY)" "$BP_COSIGN_PUBLIC_KEY" ;;
        keyless)
            if [ -z "${BP_COSIGN_IDENTITY-}" ] || [ -z "${BP_COSIGN_ISSUER-}" ]; then
                die "Keyless signing needs BP_COSIGN_IDENTITY and BP_COSIGN_ISSUER, the identity the signature is checked against (docs/release.md, 'Signing')."
            fi ;;
        *) die "Signing is not configured: the owner decides between a key pair and keyless signing, then sets BP_COSIGN_MODE to key or keyless (docs/release.md, 'Signing')." ;;
    esac
}

# push_images: only the checked images. Every tag is pointed back at its checked image first,
# and checked again right before its own push.
push_images() {
    pin_tags "before the push"
    pushed_tags=
    signed_refs=
    for _role in $ROLES; do
        say "Pushing ${REGISTRY}$_role:$version"
        if ! tag_names_checked "$_role"; then
            [ -n "$pushed_tags" ] || tag_is_checked "$_role" "right before its push"
            die_after_push "The tag ${REGISTRY}$_role:$version no longer names the checked image $(digest_of "$_role"): another build of v$version ran meanwhile (run one release at a time)"
        fi
        if ! docker push "${REGISTRY}$_role:$version"; then
            [ -n "$pushed_tags" ] ||
                die "The push of $_role failed; nothing else was pushed, nothing was signed and no release was drafted. If the push of $_role got part of the way, delete its v$version tag on ghcr.io before running this again (docs/release.md, 'If a run fails after it pushed')."
            die_after_push "The push of $_role failed, perhaps part of the way"
        fi
        pushed_tags="$pushed_tags ${REGISTRY}$_role:$version"
    done
}

# die_after_push WHAT [draft]: stop once tags are on ghcr.io. Say which tags, which images are
# signed (each signature is a version tagged sha256-<digest>.sig in the same package), whether
# a draft release may exist, and that all of it must go. Every stop after the first push comes
# through here.
die_after_push() {
    _what="$1; already pushed:$pushed_tags."
    if [ -n "$signed_refs" ]; then
        _what="$_what Already signed:$signed_refs."
    else
        _what="$_what Nothing was signed."
    fi
    if [ "${2-}" = draft ]; then
        _what="$_what A draft release v$version may have been made part of the way: delete it on GitHub."
    else
        _what="$_what No release was drafted."
    fi
    if [ -n "$signed_refs" ]; then
        die "$_what Delete those tags and their signatures' .sig versions on ghcr.io before running this again (docs/release.md, 'If a run fails after it pushed')."
    fi
    die "$_what Delete those tags on ghcr.io before running this again (docs/release.md, 'If a run fails after it pushed')."
}

# verify_registry_digests: what the registry now serves under each tag is the manifest list
# that was built and checked, digest for digest.
verify_registry_digests() {
    for _role in $ROLES; do
        _served=$(docker buildx imagetools inspect --format '{{json .Manifest}}' \
            "${REGISTRY}$_role:$version" | py manifest-digest) ||
            die_after_push "The registry did not return a digest for $_role"
        [ "$_served" = "$(digest_of "$_role")" ] ||
            die_after_push "The registry serves another digest for $_role than images.lock names"
        note "$_role: the registry serves $_served"
    done
}

sign_images() {
    for _role in $ROLES; do
        say "Signing ${REGISTRY}$_role@$(digest_of "$_role")"
        if [ "$BP_COSIGN_MODE" = key ]; then
            run_cosign sign --yes --key "$BP_COSIGN_KEY" "${REGISTRY}$_role@$(digest_of "$_role")" ||
                die_after_push "cosign could not sign $_role (perhaps part of the way)"
        else
            run_cosign sign --yes "${REGISTRY}$_role@$(digest_of "$_role")" ||
                die_after_push "cosign could not sign $_role (perhaps part of the way)"
        fi
        signed_refs="$signed_refs ${REGISTRY}$_role@$(digest_of "$_role")"
    done
}

verify_signatures() {
    for _role in $ROLES; do
        if [ "$BP_COSIGN_MODE" = key ]; then
            run_cosign verify --key "$BP_COSIGN_PUBLIC_KEY" \
                "${REGISTRY}$_role@$(digest_of "$_role")" >/dev/null ||
                die_after_push "The signature of $_role does not verify"
        else
            run_cosign verify --certificate-identity "$BP_COSIGN_IDENTITY" \
                --certificate-oidc-issuer "$BP_COSIGN_ISSUER" \
                "${REGISTRY}$_role@$(digest_of "$_role")" >/dev/null ||
                die_after_push "The signature of $_role does not verify"
        fi
        note "$_role: signature verified"
    done
}

# draft_release: a DRAFT release with the release files. A draft makes no tag; the tag
# v<version> appears when the owner publishes the draft on GitHub.
draft_release() {
    _out=$work/release
    # Exactly the files SHA256SUMS lists, which verify_release_files has just checked.
    set --
    while read -r _sum _file; do
        case $_file in
            '' | *[!A-Za-z0-9._-]*) die "SHA256SUMS names a file that cannot be uploaded; run the manifest step again." ;;
        esac
        set -- "$@" "$_out/$_file"
    done <"$_out/SHA256SUMS"
    set -- "$@" "$_out/SHA256SUMS"
    if [ "$BP_COSIGN_MODE" = key ]; then
        # Beside the release files, not among them: they stay as the manifest step wrote them.
        mkdir -p "$work/signing"
        cp "$BP_COSIGN_PUBLIC_KEY" "$work/signing/cosign.pub"
        set -- "$@" "$work/signing/cosign.pub"
    fi
    run_gh release create "v$version" --repo "$GH_REPO" --draft --target "$commit" \
        --title "v$version" --notes-file "$_out/notes.md" "$@" ||
        die_after_push "The draft release could not be created" draft
}

step_publish() {
    load_state
    check_tree
    for _check in $CHECKS; do
        require_check "$_check"
    done
    verify_release_files
    if [ "$publish" != 1 ] || [ "$confirmed" != 1 ]; then
        say "Publish plan for v$version (commit $commit)"
        for _role in $ROLES; do
            note "would push ${REGISTRY}$_role:$version  $(digest_of "$_role")  ($PLATFORMS)"
        done
        for _role in $ROLES; do
            note "would sign ${REGISTRY}$_role@$(digest_of "$_role")"
        done
        note "would create the DRAFT release v$version on $GH_REPO at $commit, with the files in $work/release"
        say "Dry run: nothing was pushed, signed or uploaded."
        note "To publish, run this again with: --publish --confirm-publish v$version"
        return 0
    fi
    say "Publishing v$version (commit $commit)"
    signing_config
    py docker-login ghcr.io ||
        die "Docker has no stored login for ghcr.io; sign docker in to ghcr.io yourself (docs/release.md, 'Before the first release'), then run this again."
    run_gh auth status --hostname github.com >/dev/null 2>&1 ||
        die "gh has no login for github.com; sign gh in yourself (docs/release.md, 'Before the first release'), then run this again."
    # A release of this version, draft or not, may be one an earlier run left half-made: never
    # make a second one beside it. Every release is listed, drafts included (a draft has no tag
    # yet, only the name it will get); any error of the listing stops the run, so a failure is
    # never read as "no release yet".
    need_tmpdir
    run_gh api --hostname github.com --paginate "repos/$GH_REPO/releases" --jq '.[].tag_name' >"$tmpdir/releases" ||
        die "gh could not list the releases of $GH_REPO, so a release v$version may already exist; nothing was pushed. Run this again when GitHub answers."
    if grep -Fqx "v$version" "$tmpdir/releases"; then
        die "A release v$version already exists on $GH_REPO (perhaps a draft an earlier run left half-made); delete it on GitHub or choose the next version, then run this again."
    fi
    push_images
    verify_registry_digests
    sign_images
    verify_signatures
    draft_release
    say "Published: the images are pushed and signed, and a DRAFT release v$version is waiting."
    note "Open it on GitHub and press 'Publish release'; that creates the tag v$version."
}

# --- main -------------------------------------------------------------------------------------

strip_credentials

version=
version_given=0
work=
patterns=${BP_SCRUB_PATTERNS-}
publish=0
confirm=
confirm_given=0
steps=
while [ "$#" -gt 0 ]; do
    case $1 in
        --version) [ "$#" -ge 2 ] || usage; version=$2; version_given=1; shift 2 ;;
        --work) [ "$#" -ge 2 ] || usage; work=$2; shift 2 ;;
        --patterns) [ "$#" -ge 2 ] || usage; patterns=$2; shift 2 ;;
        --publish) publish=1; shift ;;
        --confirm-publish) [ "$#" -ge 2 ] || usage; confirm=$2; confirm_given=1; shift 2 ;;
        -*) usage ;;
        *) steps="$steps $1"; shift ;;
    esac
done
if [ -z "$steps" ] || [ "$version_given" != 1 ]; then usage; fi
if ! check_version; then
    printf 'release.sh: the version must be X.Y.Z, three numbers without a leading v or zero.\n' >&2
    exit 2
fi
confirmed=0
if [ "$confirm_given" = 1 ]; then
    if [ "$confirm" != "v$version" ]; then
        printf 'release.sh: --confirm-publish must be exactly v%s; nothing was run.\n' "$version" >&2
        exit 2
    fi
    confirmed=1
fi
run_steps=
for _step in $steps; do
    case " all $ALL_STEPS " in
        *" $_step "*) ;;
        *) usage ;;
    esac
    if [ "$_step" = all ]; then
        run_steps="$run_steps $ALL_STEPS"
    else
        run_steps="$run_steps $_step"
    fi
done

start_dir=$PWD
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
commit=$(git rev-parse HEAD) || die "This is not a git checkout."
load_roles
case $work in
    '') work=$root/.build/release/$version ;;
    *) work=$(from_start "$work") ;;
esac
while :; do
    case $work in
        ?*/) work=${work%/} ;;
        *) break ;;
    esac
done
check_work
state=

for _step in $run_steps; do
    "step_$_step"
done
