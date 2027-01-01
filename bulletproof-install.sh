#!/bin/sh
# bulletproof-install.sh: install any one Bulletproof tool, any few of them, or all of them.
#
#   sh bulletproof-install.sh                          a checklist; the recommended set is ticked
#   sh bulletproof-install.sh --tools memory,governance --yes
#   sh bulletproof-install.sh --profile recommended --yes      (or --profile all)
#   sh bulletproof-install.sh --add agentxdr           install one more tool and wire it in
#                                                      (one already installed: set it up again)
#   sh bulletproof-install.sh --remove agentxdr        back it up, then remove it (data kept)
#   sh bulletproof-install.sh --list                   every tool, one line each
#
# It only orchestrates: each tool still installs on its own, and this script runs that tool's
# own install. The tools and how each installs come from catalog.json beside this script (a
# local draft of catalog/v1; BP_CATALOG names another file):
#   - a plugin installs from the Bulletproof plugin marketplace (claude plugin install);
#   - a service is cloned from its own repository at the release the catalog names, checked
#     against the commit the catalog names, and started by its own install command or compose
#     file, in BP_HOME/tools/bp-<tool> (BP_HOME defaults to ~/.bulletproof);
#   - the dashboard is this release's own compose stack, started beside this script
#     (BP_STACK_DIR, default this script's folder, with compose.yaml and BP_STACK_ENV_FILE,
#     default images.lock).
# A hard dependency installs with the tool that needs it (conductor-dev needs conductor-kernel).
# A soft link wires two tools together only when both are installed; a missing partner turns a
# feature off and never fails the install. A tool the dashboard reaches beside its stack (catalog
# "stack_overlay": AgentXDR) gets the release's overlay as compose.override.yaml in its compose
# folder while the dashboard is installed, and loses it when the dashboard goes. Secrets it generates are written to the tool's own
# .env (mode 0600) and never printed.
#
# Needs: a POSIX shell, awk, sed, od, tar; claude for plugins; git and docker (with compose) for
# services; curl for a tool installed by its release's own script (AgentXDR). Nothing else.
#
# Exit codes: 0 done (or nothing to do); 1 a step failed, or --profile recommended holds a tool
# that cannot be installed yet (its message says which); 2 the command line is wrong (unknown
# option or tool, a tool named that cannot be installed yet, or no terminal to ask on).
set -eu

# AgentXDR (since 0.5.0) takes a mode from the shell its compose commands run in, and does not
# start when that differs from the one in its run/.env. Its mode is named there alone.
for mode_var in AGENTXDR_MODE AGENTDR_MODE; do
    eval "mode_val=\${$mode_var-}"
    [ -z "$mode_val" ] ||
        printf 'note: %s in your shell is not used by this script; name the mode in AgentXDR'\''s run/.env\n' "$mode_var" >&2
    unset "$mode_var"
done

PROG=bulletproof-install
TAB=$(printf '\t')
HERE=$(cd "$(dirname "$0")" && pwd)
CATALOG=${BP_CATALOG:-$HERE/catalog.json}
BP_HOME=${BP_HOME:-${HOME:?HOME is not set}/.bulletproof}
# Absolute, so a path handed to a release script that runs in its own folder still names this home.
case $BP_HOME in /*) ;; *) BP_HOME=$(pwd)/$BP_HOME ;; esac
STACK_DIR=${BP_STACK_DIR:-$HERE}
STACK_ENV=${BP_STACK_ENV_FILE:-images.lock}
CLAUDE_DIR=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
CODEX_DIR=${CODEX_HOME:-$HOME/.codex}
case $CODEX_DIR in /*) ;; *) CODEX_DIR=$(pwd)/$CODEX_DIR ;; esac
STATE=$BP_HOME/installed
PICKS=$BP_HOME/picked-in-dashboard
PROJECTS=$BP_HOME/projects
MINTED=$BP_HOME/minted
TOOLS_ENV=$STACK_DIR/tools.env
LINK_BEGIN='# >>> bulletproof-install links: written by bulletproof-install.sh, which replaces this block'
LINK_END='# <<< bulletproof-install links'

say() { printf '%s\n' "$*"; }
warn() { printf '%s: %s\n' "$PROG" "$*" >&2; }
die() {
    printf '%s: %s\n' "$PROG" "$*" >&2
    exit 1
}
usage_error() {
    printf '%s: %s\n' "$PROG" "$*" >&2
    printf "Run 'sh bulletproof-install.sh --help' for the options.\n" >&2
    exit 2
}

usage() {
    cat <<'EOF'
Usage: sh bulletproof-install.sh [options]

With no options it shows a checklist of the tools, one line each, with the recommended set
ticked, and installs what you tick. That needs a terminal; scripts use --tools or --profile.

  --tools a,b,c        install these tools (and what they need)
  --profile NAME       install a set: recommended or all
  --add TOOL           install one more tool and wire it to the tools already installed;
                       for one already installed, set it up again (the dashboard shows this
                       command for any tool it does not see)
  --remove TOOL        back up TOOL, then remove it; its data is kept
  --purge              with --remove: also delete its data (after the backup)
  --list               list every tool in the catalog and exit
  --dry-run            print what would run, change nothing
  --yes, -y            do not ask before changing anything (needed without a terminal)
  --help, -h           this text

Environment: BP_HOME (default ~/.bulletproof), BP_CATALOG (default catalog.json beside this
script), BP_STACK_DIR and BP_STACK_ENV_FILE (the dashboard stack: default this script's
folder and images.lock). For the core entries (off by default, never part of all): CODEX_HOME
(default ~/.codex), and BP_CORE_PYTHON, the Python that runs your LangGraph or Agents SDK program.
EOF
}

# ---------------------------------------------------------------------------------------------
# A JSON reader in awk: prints one "path<TAB>value" line per scalar, with paths such as
# tools.3.id, and "path.#<TAB>count" for every array. Strict: anything it does not understand
# is an error, never a guess, and a key given twice in one object is refused. In a string,
# \" \\ and \/ are read as themselves, \b \f \n \r and \t as a space (output is one line per
# value), and \uXXXX is kept as written; a raw control character is refused.
# shellcheck disable=SC2016
JSON_AWK='
function fail(m) { printf "%s at character %d\n", m, p > "/dev/stderr"; bad = 1; exit 1 }
function skip() { while (p <= n && index(" \t\r\n", substr(s, p, 1)) > 0) p++ }
function str(   out, c, e) {
    p++
    out = ""
    while (p <= n) {
        c = substr(s, p, 1)
        if (c == "\"") { p++; return out }
        if (c == "\\") {
            e = substr(s, p + 1, 1)
            if (e == "\"" || e == "\\" || e == "/") { out = out e; p += 2; continue }
            if (index("bfnrt", e) > 0) { out = out " "; p += 2; continue }
            if (e == "u" && substr(s, p + 2, 4) ~ /^[0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f]$/) {
                out = out substr(s, p, 6); p += 6; continue
            }
            fail("an unsupported escape \\" e " in a string")
        }
        if (c == "\n" || c == "\t" || c == "\r") fail("a control character in a string")
        out = out c
        p++
    }
    fail("a string that never ends")
}
function val(path,   c) {
    skip()
    if (p > n) fail("the text ends where a value should be")
    c = substr(s, p, 1)
    if (c == "{") obj(path)
    else if (c == "[") arr(path)
    else if (c == "\"") emit(path, str())
    else if (substr(s, p, 4) == "true") { p += 4; emit(path, "true") }
    else if (substr(s, p, 5) == "false") { p += 5; emit(path, "false") }
    else if (substr(s, p, 4) == "null") { p += 4; emit(path, "") }
    else if (match(substr(s, p), /^-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?/)) {
        emit(path, substr(s, p, RLENGTH)); p += RLENGTH
    }
    else fail("an unexpected character")
}
function obj(path,   k, c) {
    p++
    skip()
    if (substr(s, p, 1) == "}") { p++; return }
    while (1) {
        skip()
        if (substr(s, p, 1) != "\"") fail("a key was expected")
        k = str()
        if (k !~ /^[A-Za-z0-9_-]+$/) fail("a key holds a character other than letters, digits, - and _")
        if (((path == "") ? k : (path "." k)) in seen) fail("the key " k " appears twice in one object")
        seen[(path == "") ? k : (path "." k)] = 1
        skip()
        if (substr(s, p, 1) != ":") fail("a colon was expected")
        p++
        val((path == "") ? k : (path "." k))
        skip()
        c = substr(s, p, 1)
        if (c == ",") { p++; continue }
        if (c == "}") { p++; return }
        fail("a comma or } was expected")
    }
}
function arr(path,   i, c) {
    p++
    skip()
    i = 0
    if (substr(s, p, 1) == "]") { p++; emit(((path == "") ? "" : (path ".")) "#", 0); return }
    while (1) {
        val((path == "") ? i : (path "." i))
        i++
        skip()
        c = substr(s, p, 1)
        if (c == ",") { p++; continue }
        if (c == "]") { p++; emit(((path == "") ? "" : (path ".")) "#", i); return }
        fail("a comma or ] was expected")
    }
}
function emit(path, v) { print path "\t" v }
{ s = s $0 "\n" }
END {
    if (bad) exit 1
    n = length(s); p = 1
    val("")
    skip()
    if (p <= n) fail("text after the end of the document")
}'

json_flatten() { LC_ALL=C awk "$JSON_AWK" "$@"; }

# ---------------------------------------------------------------------------------------------
# Reading the flattened catalog ($FLAT).

# cat_get PATH: the value at PATH; status 1 when there is none.
cat_get() {
    awk -F "$TAB" -v k="$1" '$1 == k { sub(/^[^\t]*\t/, ""); print; f = 1; exit } END { exit f ? 0 : 1 }' "$FLAT"
}
# cat_list PATH: the values of the array at PATH, one per line, in order.
cat_list() {
    awk -F "$TAB" -v k="$1" 'index($1, k ".") == 1 { r = substr($1, length(k) + 2); if (r ~ /^[0-9]+$/) { sub(/^[^\t]*\t/, ""); print } }' "$FLAT"
}
# cat_map PATH: the "key<TAB>value" pairs of the object at PATH.
cat_map() {
    awk -F "$TAB" -v k="$1" 'index($1, k ".") == 1 { r = substr($1, length(k) + 2); if (r !~ /\./) print r "\t" $2 }' "$FLAT"
}
# tool_idx ID: the tool's index in tools; status 1 for an unknown id.
tool_idx() {
    awk -F "$TAB" -v id="$1" '$1 ~ /^tools\.[0-9]+\.name$/ && $2 == id { split($1, a, "."); print a[2]; f = 1; exit } END { exit f ? 0 : 1 }' "$FLAT"
}
# tf ID FIELD: a field of a tool ("" when it has none).
tf() { cat_get "tools.$(tool_idx "$1").$2" || true; }
tf_list() { cat_list "tools.$(tool_idx "$1").$2"; }
tool_dir() { printf '%s/tools/bp-%s' "$BP_HOME" "$1"; }

# home_id: a random id of this install home, for names that must not collide with another
# install's on the same Docker daemon (catalog "{home_id}": the broker's compose project), even
# one with the same BP_HOME path on another machine. ensure_home_id makes and keeps it in the
# home before any change uses it; this only reads it back ("new" in a dry run before it exists).
home_id() {
    if [ -f "$BP_HOME/home-id" ]; then
        cat "$BP_HOME/home-id"
    elif [ "${DRY:-0}" = 1 ]; then
        printf 'new\n'
    fi
}

# uses_home_id ID: some field of the tool's catalog entry names {home_id}, outside its optional
# links (a link's token name names it, but only once the partner, which made the id, is there).
uses_home_id() {
    awk -F "$TAB" -v p="tools.$(tool_idx "$1")." 'index($1, p) == 1 && index($1, p "optional_links.") != 1 && index($2, "{home_id}") { f = 1 } END { exit f ? 0 : 1 }' "$FLAT"
}

# ensure_home_id IDS: when one of IDS uses {home_id}, the home's id exists before any change
# uses it, or the run stops. Run in this shell, never in a command substitution, so a failure
# stops the installer. The id is written to a temporary file in the home (mode 0600) and
# linked to home-id, which fails when it already exists: of two first installs at once, the
# first to link wins, and both go on with its id.
ensure_home_id() {
    eh_need=0
    for eh_id in $1; do
        ! uses_home_id "$eh_id" || eh_need=1
    done
    [ "$eh_need" = 1 ] || return 0
    eh_file=$BP_HOME/home-id
    if [ -e "$eh_file" ] && [ ! -f "$eh_file" ]; then
        die "$eh_file is not a file, so this install home has no id; nothing was changed"
    fi
    if [ ! -e "$eh_file" ]; then
        # A kept tool folder may still record the project of an id this home lost: a new id
        # would name an empty project beside it. Stop with the way back instead (a dry run
        # too, so it shows the same stop).
        for eh_t in $1; do
            uses_home_id "$eh_t" || continue
            eh_dir=$(expand "$(cat_get "tools.$(tool_idx "$eh_t").compose.dir")" "$eh_t")
            eh_old=$(env_value "$eh_dir/.env" COMPOSE_PROJECT_NAME)
            [ -z "$eh_old" ] ||
                die "$eh_t: $eh_dir/.env still records the compose project $eh_old, but $eh_file is gone; nothing was changed. Write that project's id (the part after its last '-') to $eh_file and run this again"
        done
        if [ "$DRY" = 1 ]; then
            printf '  would make %s, a random id of this install home (mode 0600)\n' "$eh_file"
            return 0
        fi
        # 128 random bits: homes on one Docker daemon never meet by chance.
        eh_new=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
        [ -n "$eh_new" ] || die "could not make a random id for $eh_file; nothing was changed"
        eh_tmp=$BP_HOME/home-id.new.$$
        if ! { mkdir -p "$BP_HOME" && chmod 700 "$BP_HOME" &&
            (umask 077 && printf '%s\n' "$eh_new" >"$eh_tmp"); }; then
            rm -f "$eh_tmp"
            die "could not write $eh_file; nothing was changed"
        fi
        ln "$eh_tmp" "$eh_file" 2>/dev/null || :
        rm -f "$eh_tmp"
        [ -f "$eh_file" ] || die "could not write $eh_file; nothing was changed"
    fi
    eh_id=$(cat "$eh_file") || die "could not read $eh_file; nothing was changed"
    case $eh_id in
        '' | *[!a-z0-9_-]*) die "$eh_file holds no id (empty, or not lowercase letters and digits); nothing was changed" ;;
    esac
}

# check_project ID: before a backup or removal of a tool whose compose project (compose.args
# "-p") names {home_id}, the project is the one it runs in. Refused, before any change, when
# home-id is gone (a new id would name an empty project: its down would succeed and leave the
# tool running) or when the compose folder's .env records another COMPOSE_PROJECT_NAME. With
# "warn" (its restart late in a run, after its links block changed), the problem is a warning
# and it returns 1, so the caller runs no compose command for the tool; with "warn NOTE" (the
# caller acts on another tool that names its project) the warning says NOTE instead.
check_project() {
    cp_i=$(tool_idx "$1")
    cp_raw=$(cat_list "tools.$cp_i.compose.args" | awk 'p { print; exit } $0 == "-p" || $0 == "--project-name" { p = 1 }')
    case $cp_raw in *"{home_id}"*) ;; *) return 0 ;; esac
    cp_dir=$(expand "$(cat_get "tools.$cp_i.compose.dir")" "$1")
    cp_and=' and'
    if [ ! -f "$BP_HOME/home-id" ] || [ -z "$(tr -d '[:space:]' <"$BP_HOME/home-id")" ]; then
        cp_why="$BP_HOME/home-id, the id its compose project is named with, is missing, so the project it runs in is unknown"
        cp_fix="Write that id back to the file (COMPOSE_PROJECT_NAME in $cp_dir/.env names the project)"
    else
        cp_want=$(expand "$cp_raw" "$1")
        cp_have=$(env_value "$cp_dir/.env" COMPOSE_PROJECT_NAME)
        if [ -z "$cp_have" ]; then
            cp_why="$cp_dir/.env does not record its compose project (COMPOSE_PROJECT_NAME), so the project it runs in is unknown"
            cp_fix="Add COMPOSE_PROJECT_NAME=$cp_want there if that is its project"
            cp_and=', and'
        elif [ "$cp_have" != "$cp_want" ]; then
            cp_why="$cp_dir/.env records the compose project $cp_have, but $BP_HOME/home-id names $cp_want"
            cp_fix="Put back the home-id that names $cp_have"
        else
            return 0
        fi
    fi
    [ "${2-}" = warn ] || die "$1: $cp_why; nothing was changed. $cp_fix$cp_and run this again"
    if [ -n "${3-}" ]; then
        warn "$1: $cp_why: $3. $cp_fix"
    else
        warn "$1: $cp_why: it is not started again with its new links. $cp_fix, then start it with 'docker compose up -d' in $cp_dir"
    fi
    return 1
}

# expand TEXT ID: TEXT with {dir}, {stack}, {stack_env} and {home_id} filled in for tool ID.
expand() {
    x_hid=
    case $1 in *"{home_id}"*) x_hid=$(home_id) ;; esac
    X_TEXT=$1 X_DIR=$(tool_dir "$2") X_STACK=$STACK_DIR X_ENV=$STACK_ENV X_HOME_ID=$x_hid awk 'BEGIN {
        t = ENVIRON["X_TEXT"]
        t = rep(t, "{dir}", ENVIRON["X_DIR"]); t = rep(t, "{stack_env}", ENVIRON["X_ENV"])
        t = rep(t, "{home_id}", ENVIRON["X_HOME_ID"])
        t = rep(t, "{stack}", ENVIRON["X_STACK"]); print t }
        function rep(t, a, b,   o, i) { o = ""; while ((i = index(t, a)) > 0) { o = o substr(t, 1, i - 1) b; t = substr(t, i + length(a)) } return o t }'
}

load_catalog() {
    [ -f "$CATALOG" ] || die "no catalog at $CATALOG: download catalog.json from the same release as this script, or set BP_CATALOG"
    TMP=$(mktemp -d "${TMPDIR:-/tmp}/bulletproof-install.XXXXXX")
    trap 'pool_cleanup; rm -f "$TMP"/*; rmdir "$TMP" 2>/dev/null || true' EXIT
    FLAT=$TMP/catalog.flat
    if ! json_flatten "$CATALOG" >"$FLAT" 2>"$TMP/json.err"; then
        die "$CATALOG is not valid JSON: $(cat "$TMP/json.err")"
    fi
    check_catalog
}

# check_catalog: refuse a catalog this script would misread, naming the first problem.
check_catalog() {
    cat_get contract >/dev/null || die "catalog: no \"contract\" field"
    MP_NAME=$(cat_get marketplace.name) || die "catalog: no marketplace.name"
    MP_REPO=$(cat_get marketplace.repo) || die "catalog: no marketplace.repo"
    ALL_IDS=$(awk -F "$TAB" '$1 ~ /^tools\.[0-9]+\.name$/ { print $2 }' "$FLAT")
    [ -n "$ALL_IDS" ] || die "catalog: no tools"
    c_dup=$(printf '%s\n' "$ALL_IDS" | sort | uniq -d | head -n 1)
    [ -z "$c_dup" ] || die "catalog: the tool id $c_dup appears twice"
    for c_id in $ALL_IDS; do
        case $c_id in
            *[!a-z0-9-]* | -*) die "catalog: the tool id '$c_id' may hold only a-z, 0-9 and -" ;;
        esac
        c_kind=$(tf "$c_id" kind)
        c_status=$(tf "$c_id" status)
        if [ -z "$(tf "$c_id" title)" ] || [ -z "$(tf "$c_id" description)" ]; then
            die "catalog: $c_id needs a title and a description"
        fi
        case $c_status in
            available) ;;
            coming-soon) [ -n "$(tf "$c_id" reason)" ] || die "catalog: $c_id is coming soon but gives no reason" ;;
            *) die "catalog: $c_id has status '$c_status', not available or coming-soon" ;;
        esac
        case $c_kind in
            plugin | service | stack) ;;
            core)
                case $(tf "$c_id" core_for) in
                    codex | langgraph | openai-agents) ;;
                    *) die "catalog: $c_id has kind core, but its core_for is not codex, langgraph or openai-agents" ;;
                esac
                ;;
            *) die "catalog: $c_id has kind '$c_kind', not plugin, service, stack or core" ;;
        esac
        for c_req in $(tf_list "$c_id" requires); do
            tool_idx "$c_req" >/dev/null || die "catalog: $c_id requires $c_req, which is not in the catalog"
        done
        for c_b in $(tf_list "$c_id" bundles); do
            tool_idx "$c_b" >/dev/null || die "catalog: $c_id bundles $c_b, which is not in the catalog"
        done
        tf_list "$c_id" install.files >"$TMP/files"
        while IFS= read -r c_f; do
            case $c_f in
                '' | .* | *[!A-Za-z0-9._-]*) die "catalog: $c_id's install.files names '$c_f', which is not a plain file name" ;;
            esac
        done <"$TMP/files"
        c_ov=$(tf "$c_id" stack_overlay.file)
        case $c_ov in
            '') ;;
            .* | *[!A-Za-z0-9._-]*) die "catalog: $c_id's stack_overlay.file names '$c_ov', which is not a plain file name" ;;
        esac
        [ "$c_status" = available ] || continue
        case $c_kind in
            plugin) [ -n "$(tf "$c_id" plugin)" ] || die "catalog: the plugin $c_id names no plugin" ;;
            core)
                case $(tf "$c_id" install.wheel) in
                    *://*.whl) ;;
                    *) die "catalog: $c_id is available but has no wheel address (install.wheel)" ;;
                esac
                [ -n "$(tf "$c_id" version)" ] || die "catalog: $c_id is available but has no version"
                printf '%s' "$(tf "$c_id" install.sha256)" | grep -Eq '^[0-9a-f]{64}$' ||
                    die "catalog: $c_id's install.wheel has no 64-character install.sha256"
                ;;
            service | stack)
                [ -n "$(tf "$c_id" install.steps.#)" ] || die "catalog: $c_id has no install steps"
                [ -n "$(tf "$c_id" install.cwd)" ] || die "catalog: $c_id has no install.cwd"
                [ -n "$(tf "$c_id" compose.dir)" ] || die "catalog: $c_id has no compose.dir"
                case $(tf "$c_id" compose.networks) in
                    '' | *[!0-9]*) die "catalog: $c_id has no compose.networks (how many networks its compose project creates, a whole number)" ;;
                esac
                if [ -n "$(tf "$c_id" repo)" ]; then
                    printf '%s' "$(tf "$c_id" commit)" | grep -Eq '^[0-9a-f]{40}$' ||
                        die "catalog: $c_id's commit is not a 40-character commit id"
                    [ -n "$(tf "$c_id" ref)" ] || die "catalog: $c_id has a repo but no ref"
                fi
                if [ -n "$(tf "$c_id" install.script)" ]; then
                    printf '%s' "$(tf "$c_id" install.sha256)" | grep -Eq '^[0-9a-f]{64}$' ||
                        die "catalog: $c_id's install.script has no 64-character install.sha256"
                fi
                ;;
        esac
    done
    for c_id in $(cat_list profiles.recommended); do
        tool_idx "$c_id" >/dev/null || die "catalog: the recommended set names $c_id, which is not in the catalog"
    done
    all_links >"$TMP/links"
    while IFS="$TAB" read -r c_t c_p c_path; do
        tool_idx "$c_p" >/dev/null || die "catalog: $c_t has an optional link to $c_p, which is not in the catalog"
        cat_get "$c_path.without" >/dev/null || die "catalog: $c_t's optional link to $c_p does not say what is off without it"
        c_m=0
        c_mn=$(cat_get "$c_path.mint.#" || echo 0)
        [ "$c_mn" = 0 ] || [ -n "$(tf "$c_t" env_file)" ] || die "catalog: $c_t's link to $c_p mints a token, but $c_t has no env_file to keep it in"
        while [ "$c_m" -lt "$c_mn" ]; do
            c_k=$(cat_get "$c_path.mint.$c_m.key" || :)
            case $c_k in
                '' | [0-9]* | *[!A-Za-z0-9_]*) die "catalog: $c_t's link to $c_p mints into '$c_k', which is not a setting name" ;;
            esac
            c_n=$(cat_get "$c_path.mint.$c_m.name" || :)
            if [ -z "$(cat_get "$c_path.mint.$c_m.service" || :)" ] || [ -z "$c_n" ] ||
                ! cat_list "$c_path.mint.$c_m.command" | grep -qxF "$c_n"; then
                die "catalog: $c_t's link to $c_p mints $c_k without a service, a token name, or a command that names that token"
            fi
            c_m=$((c_m + 1))
        done
        if cat_get "$c_path.stale.key" >/dev/null || cat_get "$c_path.stale.text" >/dev/null; then
            case $(cat_get "$c_path.stale.key" || :) in
                '' | [0-9]* | *[!A-Za-z0-9_]*) die "catalog: $c_t's link to $c_p has a stale key that is not a setting name" ;;
            esac
            if [ -z "$(cat_get "$c_path.stale.text" || :)" ] || [ -z "$(tf "$c_t" env_file)" ]; then
                die "catalog: $c_t's link to $c_p has a stale key with no text, or $c_t has no env_file to read it in"
            fi
        fi
        if cat_get "$c_path.join.service" >/dev/null || cat_get "$c_path.join.network" >/dev/null; then
            case $(cat_get "$c_path.join.service" || :) in
                '' | *[!A-Za-z0-9_.-]*) die "catalog: $c_t's link to $c_p joins no service of $c_t (join.service)" ;;
            esac
            case $(cat_get "$c_path.join.network" || :) in
                '' | *[!a-z0-9_-]*) die "catalog: $c_t's link to $c_p joins no network of $c_p (join.network)" ;;
            esac
            cat_list "tools.$(tool_idx "$c_p").compose.args" | grep -qx -e -p -e --project-name ||
                die "catalog: $c_t joins $c_p's compose network, but $c_p's compose.args name no project (-p)"
        fi
    done <"$TMP/links"
}

# all_links: one "tool<TAB>partner<TAB>path" line per optional link, in catalog order, where
# path is the link's place in the catalog (tools.N.optional_links.M).
all_links() {
    awk -F "$TAB" '
        $1 ~ /^tools\.[0-9]+\.name$/ { split($1, a, "."); name[a[2]] = $2 }
        $1 ~ /^tools\.[0-9]+\.optional_links\.[0-9]+\.tool$/ {
            split($1, a, "."); n++; ti[n] = a[2]; pa[n] = $2; at[n] = "tools." a[2] ".optional_links." a[4]
        }
        END { for (i = 1; i <= n; i++) print name[ti[i]] "\t" pa[i] "\t" at[i] }' "$FLAT"
}

# ---------------------------------------------------------------------------------------------
# What is installed. $BP_HOME/installed holds one tool id per line: the tools this script
# installed on their own. A tool the dashboard stack runs is "in dashboard", derived from the
# dashboard's own entry. $BP_HOME/picked-in-dashboard holds the ones of those the user picked:
# the others were left out, and the dashboard shows them as "Not installed" (tools.env). A dry
# run works on copies and never writes either file.

load_state() {
    WSTATE=$TMP/state WPICKS=$TMP/picks
    if [ -f "$STATE" ]; then cp "$STATE" "$WSTATE"; else : >"$WSTATE"; fi
    if [ -f "$PICKS" ]; then cp "$PICKS" "$WPICKS"; else : >"$WPICKS"; fi
}
is_installed() { grep -qx "$1" "$WSTATE"; }
is_picked() { grep -qx "$1" "$WPICKS"; }
# is_present ID: installed on its own, or picked while the dashboard stack runs it.
is_present() { is_installed "$1" || { in_dashboard "$1" && is_picked "$1"; }; }
pick_add() {
    is_picked "$1" || printf '%s\n' "$1" >>"$WPICKS"
    save_picks
}
pick_del() {
    grep -vx "$1" "$WPICKS" >"$WPICKS.new" || true
    mv "$WPICKS.new" "$WPICKS"
    save_picks
}
save_picks() {
    [ "$DRY" = 1 ] && return 0
    mkdir -p "$BP_HOME"
    chmod 700 "$BP_HOME"
    cp "$WPICKS" "$PICKS.new"
    mv "$PICKS.new" "$PICKS"
}
state_add() {
    is_installed "$1" || printf '%s\n' "$1" >>"$WSTATE"
    save_state
}
state_del() {
    grep -vx "$1" "$WSTATE" >"$WSTATE.new" || true
    mv "$WSTATE.new" "$WSTATE"
    save_state
}
save_state() {
    [ "$DRY" = 1 ] && return 0
    mkdir -p "$BP_HOME"
    chmod 700 "$BP_HOME"
    cp "$WSTATE" "$STATE.new"
    mv "$STATE.new" "$STATE"
}
in_list() {
    case " $2 " in
        *" $1 "*) return 0 ;;
    esac
    return 1
}
# in_dashboard ID [SET]: ID is one of the dashboard's bundled services and the dashboard is
# installed (or in SET, a space-separated list of ids about to be installed).
in_dashboard() {
    tool_idx dashboard >/dev/null 2>&1 || return 1
    if is_installed dashboard || in_list dashboard "${2-}"; then
        in_list "$1" "$(tf_list dashboard bundles | tr '\n' ' ')"
    else
        return 1
    fi
}
status_of() {
    if is_installed "$1"; then
        echo installed
    elif is_present "$1"; then
        echo "in dashboard"
    elif in_dashboard "$1"; then
        echo "left out"
    elif [ "$(tf "$1" status)" = coming-soon ]; then
        echo "coming soon"
    else
        echo available
    fi
}

# A dashboard stack started by hand (docs/install.md, step 2) runs in STACK_DIR with no record
# here. Setting it up again would pull and start it a second way and name every tool it runs as
# "Not installed", so a tool that needs it, or that it runs, counts it as installed instead.

# stack_project: the stack's compose project: COMPOSE_PROJECT_NAME, else the last one the
# stack's env files set ($STACK_ENV, then tools.env, as its compose commands name them), else
# compose.yaml's name, else the folder's name as compose makes it (lower case; a-z, 0-9, - and
# _ only).
stack_project() {
    if [ -n "${COMPOSE_PROJECT_NAME:-}" ]; then
        printf '%s' "$COMPOSE_PROJECT_NAME"
        return 0
    fi
    sp_name=
    for sp_f in "$STACK_DIR/$STACK_ENV" "$TOOLS_ENV"; do
        sp_v=$(env_value "$sp_f" COMPOSE_PROJECT_NAME)
        [ -z "$sp_v" ] || sp_name=$sp_v
    done
    [ -n "$sp_name" ] || sp_name=$(sed -n 's/^name:[[:space:]]*["'"'"']\{0,1\}\([A-Za-z0-9_-]*\).*/\1/p' "$STACK_DIR/compose.yaml" 2>/dev/null | head -n 1)
    [ -n "$sp_name" ] || sp_name=$(basename "$STACK_DIR")
    printf '%s' "$sp_name" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C tr -cd 'a-z0-9_-'
}

# stack_running: a container of the stack's compose project is running (read-only: docker ps).
stack_running() {
    command -v docker >/dev/null 2>&1 || return 1
    [ -f "$STACK_DIR/compose.yaml" ] || return 1
    sr_proj=$(stack_project)
    [ -n "$sr_proj" ] || return 1
    sr_ids=$(docker ps -q --filter "label=com.docker.compose.project=$sr_proj" 2>/dev/null) || return 1
    [ -n "$sr_ids" ]
}

# stack_xdr_net: the name of the stack's xdr network, which a tool with a stack overlay joins:
# networks.xdr.name in the `docker compose config` of the dashboard's own compose command (with
# its env files, so a COMPOSE_PROJECT_NAME or a network name they set counts), read for that
# field alone and never shown or kept. When that fails, <stack project>_xdr. A name read from the
# config is asked once a run; the fallback is not kept, since the config can fail only until a
# file it names exists (tools.env, before write_tools_env first writes it).
stack_xdr_net() {
    if [ ! -s "$TMP/xdr-net" ]; then
        sx_net=
        if CI_CAPTURE=1 compose_in dashboard config --format json >"$TMP/stack-config.json" 2>/dev/null </dev/null &&
            json_flatten "$TMP/stack-config.json" >"$TMP/stack-config.flat" 2>/dev/null; then
            sx_net=$(awk -F "$TAB" '$1 == "networks.xdr.name" { print $2; exit }' "$TMP/stack-config.flat")
        fi
        rm -f "$TMP/stack-config.json" "$TMP/stack-config.flat"
        case $sx_net in
            '' | *[!A-Za-z0-9_.-]*)
                printf '%s_xdr\n' "$(compose_project dashboard || stack_project)"
                return 0 ;;
        esac
        printf '%s\n' "$sx_net" >"$TMP/xdr-net"
    fi
    cat "$TMP/xdr-net"
}

# stack_joined ID: ID's compose files join it to the stack's xdr network (stack_xdr_net), or
# will. With no override file of the user's in its compose folder, the one this script writes
# (sync_overlay) does, given the release file beside the stack. Beside one of the user's, which
# this script never writes next to, only when the effective `docker compose config` there (read
# for its network names alone, never shown or kept) names that network: the user's file may
# make the join itself.
stack_joined() {
    sj_id=$1
    sj_to=$(overlay_target "$sj_id")
    sj_dir=$(dirname "$sj_to")
    sj_user=0
    if [ -f "$sj_to" ] && [ "$(head -n 1 "$sj_to")" != "$OVERLAY_MARK" ]; then sj_user=1; fi
    for sj_n in $OVERLAY_OTHERS; do
        [ ! -f "$sj_dir/$sj_n" ] || sj_user=1
    done
    if [ "$sj_user" = 0 ]; then
        if [ -f "$STACK_DIR/$(tf "$sj_id" stack_overlay.file)" ]; then return 0; fi
        return 1
    fi
    sj_i=$(tool_idx "$sj_id")
    set -- docker compose
    while IFS= read -r sj_a; do
        [ -z "$sj_a" ] || set -- "$@" "$(expand "$sj_a" "$sj_id")"
    done <<EOF
$(cat_list "tools.$sj_i.compose.args")
EOF
    sj_net=$(stack_xdr_net)
    sj_ok=1
    if (cd "$sj_dir" 2>/dev/null && own_project "$sj_id" && "$@" config --format json) >"$TMP/joined.json" 2>/dev/null </dev/null &&
        json_flatten "$TMP/joined.json" >"$TMP/joined.flat" 2>/dev/null &&
        N="$sj_net" awk -F "$TAB" '$1 ~ /^networks\.[^.]+\.name$/ && $2 == ENVIRON["N"] { f = 1 } END { exit f ? 0 : 1 }' "$TMP/joined.flat"; then
        sj_ok=0
    fi
    rm -f "$TMP/joined.json" "$TMP/joined.flat"
    return "$sj_ok"
}

# adopt_stack IDS: when IDS (with what they need) holds the dashboard, a tool it runs, or a tool
# with a stack overlay (which joins the stack), the dashboard is not installed by this script,
# and its stack is running, count the stack as installed with every tool it runs picked: that is
# what its lights show with no tools.env. Only the working copies change here; save_adopted
# writes them once the user has said yes.
adopt_stack() {
    ADOPTED=0
    tool_idx dashboard >/dev/null 2>&1 || return 0
    is_installed dashboard && return 0
    as_bundles=$(tf_list dashboard bundles | tr '\n' ' ')
    as_hit=0
    for as_id in $(with_deps "$1"); do
        if [ "$as_id" = dashboard ] || in_list "$as_id" "$as_bundles" ||
            [ -n "$(tf "$as_id" stack_overlay.file)" ]; then
            as_hit=1
        fi
    done
    [ "$as_hit" = 1 ] || return 0
    stack_running || return 0
    say "The dashboard stack ($(stack_project)) is already running, started without this script: it counts as installed, with every tool it runs (${as_bundles% }), and is not set up again."
    printf 'dashboard\n' >>"$WSTATE"
    for as_id in $as_bundles; do
        is_picked "$as_id" || printf '%s\n' "$as_id" >>"$WPICKS"
    done
    ADOPTED=1
}
save_adopted() {
    [ "${ADOPTED:-0}" = 1 ] || return 0
    save_state
    save_picks
}

# ---------------------------------------------------------------------------------------------
# Running commands. Every command that changes something goes through run_in, so --dry-run
# prints exactly what a real run would do.

show_cmd() {
    sc_out=
    for sc_a in "$@"; do
        case $sc_a in
            '' | *[!A-Za-z0-9_./:=@,+%-]*) sc_a="'$(printf '%s' "$sc_a" | sed "s/'/'\\\\''/g")'" ;;
        esac
        sc_out="$sc_out $sc_a"
    done
    printf '%s' "${sc_out# }"
}
# run_in DIR CMD...: run CMD in DIR (or print it, for a dry run).
run_in() {
    ri_dir=$1
    shift
    if [ "$DRY" = 1 ]; then
        printf '  would run (in %s): %s\n' "$ri_dir" "$(show_cmd "$@")"
        return 0
    fi
    printf '  running (in %s): %s\n' "$ri_dir" "$(show_cmd "$@")"
    (cd "$ri_dir" && "$@")
}

random_hex() { od -An -tx1 -N32 /dev/urandom | tr -d ' \n'; }

# env_value FILE KEY: the last value FILE assigns to KEY ("" when none).
env_value() {
    [ -f "$1" ] || return 0
    K="$2" awk 'BEGIN { k = ENVIRON["K"] "=" } index($0, k) == 1 { v = substr($0, length(k) + 1) } END { print v }' "$1"
}
# set_env_value FILE KEY VALUE: replace every KEY= line of FILE with one KEY=VALUE at the end.
# The value travels in the environment, never on a command line or in the output.
set_env_value() {
    (
        umask 077
        K="$2" V="$3" awk 'BEGIN { k = ENVIRON["K"] "=" } index($0, k) != 1 { print } END { print k ENVIRON["V"] }' "$1" >"$1.new"
        mv "$1.new" "$1"
    )
}

# ---------------------------------------------------------------------------------------------
# Installing.

check_command() {
    command -v "$1" >/dev/null 2>&1 && return 0
    if [ "$DRY" = 1 ]; then
        warn "$1 is not on PATH (a real run stops here): $2"
        return 0
    fi
    die "$1 is not on PATH: $2"
}

# pool_preflight IDS: Docker can make the networks the compose projects of IDS create (catalog
# compose.networks: each project's default network and the ones its compose files declare),
# tried for real before any install changes anything: `docker info` cannot say (Docker Desktop
# reports no DefaultAddressPools), so it makes that many throwaway bridge networks,
# bp-preflight-<run>-<n>, labelled com.bulletproofsoftware.preflight=<run>, and removes them all
# again (pool_cleanup, also from the EXIT trap and on HUP, INT, QUIT or TERM; a KILL cannot be
# caught). <run> is this run's id, its pid and 4 random bytes: two runs in PID namespaces that
# share one Docker never collide. When Docker has no address pool left, the run stops there
# with how many networks it needs and how to free some. A dry run says what it would check and
# makes none.
POOL_NETS=
POOL_ID=
pool_cleanup() {
    [ -n "$POOL_ID" ] || return 0
    for pc_n in $POOL_NETS; do
        docker network rm "$pc_n" >/dev/null 2>&1 || :
    done
    # One whose create a signal cut short (made, but never recorded) is found by its label.
    for pc_n in $(docker network ls -q --filter "label=com.bulletproofsoftware.preflight=$POOL_ID" 2>/dev/null || :); do
        docker network rm "$pc_n" >/dev/null 2>&1 || :
    done
    POOL_NETS=
    POOL_ID=
}
pool_preflight() {
    pp_n=0
    for pp_id in $1; do
        case $(tf "$pp_id" kind) in service | stack) ;; *) continue ;; esac
        pp_c=$(tf "$pp_id" compose.networks)
        pp_n=$((pp_n + ${pp_c:-0}))
    done
    [ "$pp_n" -gt 0 ] || return 0
    if [ "$DRY" = 1 ]; then
        say "  would check that Docker can make the $pp_n network(s) this run's compose projects create (by making and removing $pp_n throwaway networks, bp-preflight-<run>-<n>)"
        return 0
    fi
    pp_id=$$-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')
    # The pipeline's status is tr's, so check the id itself: the pid alone could be another
    # run's in another PID namespace on the same Docker, and so could its cleanup by label.
    case $pp_id in
        "$$"-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;;
        *) die "could not read 4 random bytes from /dev/urandom for the address-pool check's run id; nothing was changed" ;;
    esac
    POOL_ID=$pp_id
    trap 'pool_cleanup; exit 129' HUP
    trap 'pool_cleanup; exit 130' INT
    trap 'pool_cleanup; exit 131' QUIT
    trap 'pool_cleanup; exit 143' TERM
    pp_i=1
    while [ "$pp_i" -le "$pp_n" ]; do
        pp_name=bp-preflight-$POOL_ID-$pp_i
        if ! pp_out=$(docker network create --driver bridge --label "com.bulletproofsoftware.preflight=$POOL_ID" "$pp_name" 2>&1); then
            pool_cleanup
            trap - HUP INT QUIT TERM
            case $pp_out in
                *"all predefined address pools have been fully subnetted"* | *"could not find an available, non-overlapping IPv4 address pool"*)
                    die "Docker has no free address pool for the $pp_n network(s) this run's compose projects create (it could make $((pp_i - 1))); nothing was changed. Free some, then run this again: 'docker network ls' lists the networks, and 'docker network prune' removes the ones no container uses (or widen default-address-pools in Docker's daemon settings)" ;;
            esac
            die "Docker could not make a throwaway network to check it can make the $pp_n network(s) this run's compose projects create ($(printf '%s\n' "$pp_out" | head -n 1)); nothing was changed"
        fi
        POOL_NETS="$POOL_NETS $pp_name"
        pp_i=$((pp_i + 1))
    done
    pool_cleanup
    trap - HUP INT QUIT TERM
    say "  Docker can make the $pp_n network(s) this run's compose projects create (checked by making and removing as many)"
}

# release_files IDS: the release files each tool's install runs (catalog install.files) are in
# its install folder, checked before any change. An install needs them; a removal does not.
release_files() {
    for rf_id in $1; do
        rf_cwd=$(expand "$(tf "$rf_id" install.cwd)" "$rf_id")
        for rf_f in $(tf_list "$rf_id" install.files); do
            [ -f "$rf_cwd/$rf_f" ] ||
                die "$rf_id needs $rf_f in $rf_cwd: download it from the same release as this script (docs/install.md); nothing was changed"
        done
    done
}

# ---------------------------------------------------------------------------------------------
# Stack overlays (C5.3). A tool that runs beside the dashboard stack, as its own compose project,
# and that the dashboard reaches (catalog "stack_overlay": AgentXDR, whose light the dashboard
# fills from its /health) has a compose.override.yaml in its compose folder while the dashboard
# is installed: the release file the catalog names (beside the stack's files, from the same
# release as this script), with the stack's compose project for ${BP_PROJECT:-...}. The tool's
# own `docker compose up -d` merges it unasked. Without the dashboard the file is not there. A
# compose.override.yaml this script did not write (its first line is not OVERLAY_MARK) is the
# user's own: it is never replaced or removed. So is an override under another name Compose
# loads unasked (OVERLAY_OTHERS): Compose merges only one, so beside it none is written.
#
# The same file joins a tool to a partner's compose project network (a link's "join": AgentXDR
# to a broker installed on its own, which it then reaches by its service name) while that
# partner is installed on its own: one more YAML document in it per partner, naming the
# partner's project network (its compose.args -p, then _<join.network>) as an external network
# for the tool's service (join.service). A partner run by the dashboard stack is joined to
# nothing this way.
OVERLAY_MARK='# Written by bulletproof-install.sh from the release overlay; it rewrites or removes this file.'
OVERLAY_OTHERS='compose.override.yml docker-compose.override.yml docker-compose.override.yaml'

overlay_target() { printf '%s/compose.override.yaml' "$(expand "$(tf "$1" compose.dir)" "$1")"; }

# has_overlay ID: this script may write ID a compose.override.yaml (a stack overlay, or a link
# with a "join").
has_overlay() {
    [ -z "$(tf "$1" stack_overlay.file)" ] || return 0
    awk -F "$TAB" -v i="$(tool_idx "$1")" '
        index($1, "tools." i ".optional_links.") == 1 && $1 ~ /\.join\.service$/ { f = 1 }
        END { exit f ? 0 : 1 }' "$FLAT"
}

# link_project PARTNER: the compose project PARTNER of a link runs in, as its own compose commands
# resolve it (compose_project: docker compose config with its compose.args, whose -p names it;
# check_catalog requires one, so no record is kept for it). When docker compose config fails
# there (its folder is not there yet in a dry run), the -p of its compose.args, filled in.
link_project() {
    compose_project "$1" && return 0
    lp_raw=$(cat_list "tools.$(tool_idx "$1").compose.args" | awk 'p { print; exit } $0 == "-p" || $0 == "--project-name" { p = 1 }')
    [ -z "$lp_raw" ] || expand "$lp_raw" "$1"
}

# link_on PARTNER [PLANNED]: a link to PARTNER is in place: PARTNER is installed on its own (or
# in PLANNED), not run by the dashboard stack, and not the tool being removed (LEAVING).
link_on() {
    [ "$1" != "${LEAVING:-}" ] || return 1
    { is_installed "$1" || in_list "$1" "${2-}"; } && ! in_dashboard "$1" "${2-}"
}

# join_partners ID: the partners whose compose network a link of ID joins.
join_partners() {
    all_links >"$TMP/links.jp"
    while IFS="$TAB" read -r jp_t jp_p jp_at; do
        [ "$jp_t" != "$1" ] || ! cat_get "$jp_at.join.service" >/dev/null || printf '%s\n' "$jp_p"
    done <"$TMP/links.jp"
}

# join_docs ID: one compose document, each after a "---" line, per link of ID that joins a
# partner's compose network while that link is in place.
join_docs() {
    all_links >"$TMP/links.jd"
    while IFS="$TAB" read -r jd_t jd_p jd_at; do
        [ "$jd_t" = "$1" ] || continue
        jd_s=$(cat_get "$jd_at.join.service") || continue
        link_on "$jd_p" || continue
        jd_net=$(link_project "$jd_p")_$(cat_get "$jd_at.join.network")
        printf '%s\n' '---' \
            "# The link to $jd_p (catalog \"join\"): $jd_t reaches it by its service names on its" \
            "# compose project's network, $jd_net, while $jd_p is installed on its own." \
            'services:' "  $jd_s:" '    networks:' '      default: {}' "      bp-link-$jd_p: {}" \
            'networks:' "  bp-link-$jd_p:" '    external: true' "    name: $jd_net"
    done <"$TMP/links.jd"
}

# dash_on [PLANNED]: 1 when the dashboard is installed (or in PLANNED), else 0.
dash_on() {
    if is_installed dashboard || in_list dashboard "${1-}"; then echo 1; else echo 0; fi
}

# overlay_files IDS PLANNED: with the dashboard installed or in PLANNED, every tool of IDS with a
# stack overlay needs its release file beside the stack; checked before any change.
overlay_files() {
    [ "$(dash_on "$2")" = 1 ] || return 0
    for of_id in $1; do
        of_f=$(tf "$of_id" stack_overlay.file)
        [ -n "$of_f" ] || continue
        [ -f "$STACK_DIR/$of_f" ] ||
            die "$of_id needs $of_f in $STACK_DIR: download it from the same release as this script (docs/install.md); nothing was changed"
    done
}

# sync_overlay ID WANT: ID's compose.override.yaml written with its stack overlay (WANT 1) or
# without it (WANT 0), and with a document per link join in place (join_docs); absent when it
# would hold neither. OVERLAY_CHANGED is 1 when it changed (for a dry run: would change);
# overlay_undo ID puts back what was there before.
sync_overlay() {
    OVERLAY_CHANGED=0
    has_overlay "$1" || return 0
    so_f=$(tf "$1" stack_overlay.file)
    so_stack=0
    [ "$2" = 0 ] || [ -z "$so_f" ] || so_stack=1
    join_docs "$1" >"$TMP/joins"
    so_want=0
    if [ "$so_stack" = 1 ] || [ -s "$TMP/joins" ]; then so_want=1; fi
    so_to=$(overlay_target "$1")
    so_user=
    if [ -f "$so_to" ] && [ "$(head -n 1 "$so_to")" != "$OVERLAY_MARK" ]; then
        so_user=$so_to
    fi
    # Beside an override under another name none is written; one this script wrote is still
    # removed (the user's may have come after it), and the user's is left as it is.
    if [ "$so_want" = 1 ] || [ ! -f "$so_to" ]; then
        for so_n in $OVERLAY_OTHERS; do
            [ -n "$so_user" ] || [ ! -f "$(dirname "$so_to")/$so_n" ] || so_user=$(dirname "$so_to")/$so_n
        done
    fi
    # The user's, under another name, came after the one this script wrote: Compose merges only
    # one override file of a folder, so the written one would shadow it. That one goes, and the
    # tool starts again (sync_overlays) with the user's file alone.
    if [ -n "$so_user" ] && [ "$so_user" != "$so_to" ] && [ -f "$so_to" ]; then
        OVERLAY_CHANGED=1
        if [ "$DRY" = 1 ]; then
            printf '  would remove %s, which this script wrote: %s, which it did not, came after it, and Compose merges only one override file of a folder\n' "$so_to" "$so_user"
            return 0
        fi
        cp "$so_to" "$TMP/overlay.undo"
        rm -f "$so_to"
        warn "$1: removed $so_to, which this script wrote: $so_user, which it did not, came after it, and Compose merges only one override file of a folder, so $1 runs with $so_user alone (it reaches the stack or a linked tool's network only while that file joins it)"
        return 0
    fi
    if [ -n "$so_user" ]; then
        if [ -n "$so_f" ]; then
            warn "$1: $so_user was not written by bulletproof-install.sh; it is left as it is (the dashboard reaches $1 only while that folder's compose files join it to the stack as $so_f does)"
        else
            warn "$1: $so_user was not written by bulletproof-install.sh; it is left as it is ($1 reaches a linked tool's compose network only while that folder's compose files join it)"
        fi
        return 0
    fi
    if [ "$so_want" = 0 ]; then
        [ -f "$so_to" ] || return 0
        OVERLAY_CHANGED=1
        so_why='nothing for it to join'
        [ -z "$so_f" ] || so_why='the dashboard is not installed'
        if [ "$DRY" = 1 ]; then
            printf '  would remove %s (%s)\n' "$so_to" "$so_why"
            return 0
        fi
        cp "$so_to" "$TMP/overlay.undo"
        rm -f "$so_to"
        say "  $1: removed $so_to ($so_why)"
        return 0
    fi
    if [ "$so_stack" = 1 ] && [ ! -f "$STACK_DIR/$so_f" ]; then
        warn "$1: $so_f is not in $STACK_DIR, so $so_to is not written and the dashboard cannot reach $1: download it from the same release as this script and run --add $1"
        return 0
    fi
    so_what=
    so_proj=
    so_net=
    if [ "$so_stack" = 1 ]; then
        # The stack's project as its own compose commands resolve it (compose_project: docker
        # compose config with the same env files, so a COMPOSE_PROJECT_NAME in $STACK_ENV and a
        # compose.override.yaml beside it count; when that fails, stack_project), and the name
        # of its xdr network as that config gives it (stack_xdr_net).
        so_proj=$(compose_project dashboard || stack_project)
        so_net=$(stack_xdr_net)
    fi
    {
        printf '%s\n' "$OVERLAY_MARK"
        if [ "$so_stack" = 1 ]; then
            P="$so_proj" N="$so_net" awk 'function rep(t, a, b,   o, i) { o = ""; while ((i = index(t, a)) > 0) { o = o substr(t, 1, i - 1) b; t = substr(t, i + length(a)) } return o t }
                { print rep(rep($0, "${BP_PROJECT:-bulletproofsoftware}_xdr", ENVIRON["N"]), "${BP_PROJECT:-bulletproofsoftware}", ENVIRON["P"]) }' "$STACK_DIR/$so_f"
            cat "$TMP/joins"
        else
            # The file's first document needs no "---" before it.
            sed '1d' "$TMP/joins"
        fi
    } >"$TMP/overlay"
    [ "$so_stack" = 0 ] || so_what="the dashboard stack $so_proj"
    sed -n 's/^    name: //p' "$TMP/joins" >"$TMP/joins.names"
    while IFS= read -r so_net; do
        so_what="${so_what:+$so_what, }the compose network $so_net"
    done <"$TMP/joins.names"
    if [ -f "$so_to" ] && cmp -s "$TMP/overlay" "$so_to"; then
        return 0
    fi
    OVERLAY_CHANGED=1
    if [ "$DRY" = 1 ]; then
        printf '  would write %s (joins %s to %s)\n' "$so_to" "$1" "$so_what"
        return 0
    fi
    if [ -f "$so_to" ]; then cp "$so_to" "$TMP/overlay.undo"; else rm -f "$TMP/overlay.undo"; fi
    mkdir -p "$(dirname "$so_to")"
    cp "$TMP/overlay" "$so_to.new"
    mv "$so_to.new" "$so_to"
    say "  $1: wrote $so_to (joins it to $so_what)"
}

# overlay_pending ID: ID's compose.override.yaml is about to change, so sync_overlays starts it
# again then (once).
overlay_pending() { [ -n "$(DRY=1 sync_overlay "$1" "$(dash_on)" 2>/dev/null)" ]; }

overlay_undo() {
    ou_to=$(overlay_target "$1")
    if [ -f "$TMP/overlay.undo" ]; then
        cp "$TMP/overlay.undo" "$ou_to.new"
        mv "$ou_to.new" "$ou_to"
    else
        rm -f "$ou_to"
    fi
}

# overlay_rollback ID: after ID's own install failed, the compose.override.yaml written for it
# goes back to what was there (overlay_undo), and when a container was started from its compose
# folder (docker ps -a by Compose's working_dir label), `docker compose up -d` there recreates
# it without that file, off the network it joined. A failure there is a warning: the install
# has failed already.
overlay_rollback() {
    overlay_undo "$1"
    orb_dir=$(expand "$(tf "$1" compose.dir)" "$1")
    say "  $1: its install failed, so $(overlay_target "$1") is put back as it was"
    orb_ids=$(docker ps -a --filter "label=com.docker.compose.project.working_dir=$orb_dir" --format '{{.ID}}' 2>/dev/null) || orb_ids=
    [ -n "$(printf '%s' "$orb_ids" | tr -d '[:space:]')" ] || return 0
    compose_in "$1" up -d </dev/null ||
        warn "$1: starting its container again without the overlay failed, so it may still be on the network that file joined; run 'docker compose up -d' in $orb_dir, or 'docker compose down' there if $1 is not coming back"
}

# sync_overlays WANT: sync_overlay every tool installed before this run (FRESH aside), and start
# again each whose file changed (docker compose up -d in its folder recreates it), so it joins or
# leaves the stack's network. When that start fails, the file is put back as it was, so the
# same command sees the change again and retries, and the run stops there: nothing after it (the
# stack's `down` on --remove dashboard) is done.
sync_overlays() {
    # Tool ids hold no spaces, and the loop body must not read the state file as its stdin.
    # shellcheck disable=SC2013
    for sy_id in $(cat "$WSTATE"); do
        in_list "$sy_id" "${FRESH:-}" && continue
        # A partner whose network a link of it joins, whose compose project names {home_id}:
        # with home-id missing or naming another id, that network's name is unknown, so its
        # file is left as it is (never rewritten to join a project of an empty or wrong id). A
        # partner this run installs (FRESH) is not checked: ensure_home_id made its id, or a dry
        # run names it "new".
        sy_skip=0
        for sy_p in $(join_partners "$sy_id"); do
            link_on "$sy_p" || continue
            in_list "$sy_p" "${FRESH:-}" && continue
            check_project "$sy_p" warn "$sy_id's compose.override.yaml, which joins $sy_p's network, is left as it is and $sy_id is not started again" || sy_skip=1
        done
        [ "$sy_skip" = 0 ] || continue
        sync_overlay "$sy_id" "$1"
        if [ "$OVERLAY_CHANGED" = 1 ]; then
            # What the file had become (a join alone is written with WANT 0 too).
            sy_did=removed
            [ ! -f "$(overlay_target "$sy_id")" ] || sy_did=written
            if tool_stopped "$sy_id"; then
                left_stopped "$sy_id" "its compose.override.yaml was $sy_did"
                continue
            fi
            compose_in "$sy_id" up -d && continue
            [ "$DRY" = 1 ] || overlay_undo "$sy_id"
            die "$sy_id: starting it again with its compose.override.yaml $sy_did failed, so that file is put back as it was. What was done before it is kept; run $([ "${SY_ADD:-0}" = 1 ] && echo "--add $sy_id" || echo "the same command") again to go on ('docker compose up -d' in $(expand "$(tf "$sy_id" compose.dir)" "$sy_id") shows why)"
        fi
    done
}

# preflight IDS: everything the tools about to be installed need, checked before any change.
preflight() {
    pf_plugin=0 pf_docker=0 pf_git=0 pf_stack=0 pf_curl=0
    for pf_id in $1; do
        case $(tf "$pf_id" kind) in
            plugin) pf_plugin=1 ;;
            service) pf_docker=1 ;;
            stack) pf_docker=1 pf_stack=1 ;;
        esac
        if [ -n "$(tf "$pf_id" install.script)" ]; then
            pf_curl=1
        elif [ -n "$(tf "$pf_id" repo)" ]; then
            pf_git=1
        fi
    done
    [ "$pf_curl" = 0 ] || check_command curl "a tool's own install script is downloaded from its release with curl"
    [ "$pf_plugin" = 0 ] || check_command claude "plugins install with Claude Code's own 'claude plugin install'; install Claude Code first"
    [ "$pf_git" = 0 ] || check_command git "services are fetched from their own repositories with git"
    if [ "$pf_docker" = 1 ]; then
        check_command docker "services run with Docker and its compose plugin"
        if [ "$DRY" = 0 ]; then
            docker compose version >/dev/null 2>&1 || die "'docker compose' does not work here: install Docker's compose plugin"
        fi
    fi
    if [ "$pf_stack" = 1 ]; then
        for pf_f in compose.yaml "$STACK_ENV"; do
            [ -f "$STACK_DIR/$pf_f" ] ||
                die "the dashboard needs $pf_f in $STACK_DIR: download compose.yaml and images.lock from the same release as this script (docs/install.md), or set BP_STACK_DIR (and BP_STACK_ENV_FILE=dev.env in a checkout)"
        done
    fi
}

# ensure_marketplace: the Bulletproof marketplace is configured, from the catalog's source.
ensure_marketplace() {
    [ "${MP_READY:-0}" = 1 ] && return 0
    MP_READY=1
    if [ "$DRY" = 1 ]; then
        printf '  would add the %s marketplace (%s) unless it is configured, or else update it\n' "$MP_NAME" "$MP_REPO"
        return 0
    fi
    claude plugin marketplace list --json >"$TMP/mp.json" 2>"$TMP/mp.err" ||
        die "'claude plugin marketplace list --json' failed: $(head -n 3 "$TMP/mp.err")"
    json_flatten "$TMP/mp.json" >"$TMP/mp.flat" 2>/dev/null ||
        die "'claude plugin marketplace list --json' printed something that is not JSON"
    mp_repo=$(N="$MP_NAME" awk -F "$TAB" '
        $1 ~ /^[0-9]+\.name$/ && $2 == ENVIRON["N"] { split($1, a, "."); i = a[1]; found = 1 }
        { v[$1] = $2 }
        END { if (found) print ((i ".repo") in v) ? v[i ".repo"] : "(a source that is not a GitHub repository)" }' "$TMP/mp.flat")
    if [ -z "$mp_repo" ]; then
        run_in "$HERE" claude plugin marketplace add "$MP_REPO" || die "adding the $MP_NAME marketplace failed"
    elif [ "$mp_repo" = "$MP_REPO" ]; then
        run_in "$HERE" claude plugin marketplace update "$MP_NAME" || die "updating the $MP_NAME marketplace failed"
    else
        die "a marketplace named $MP_NAME is already configured from $mp_repo, not $MP_REPO. Adding this one would re-point it, so nothing was changed; remove that one first (claude plugin marketplace remove $MP_NAME) if you mean to"
    fi
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d' ' -f1
    else
        shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

# fetch_script ID: the tool's own install script (or the core's wheel) from its release, checked against the
# catalog's sha256, into the tool's folder.
fetch_script() {
    fsc_url=$(tf "$1" install.script)
    [ -n "$fsc_url" ] || fsc_url=$(tf "$1" install.wheel)
    fsc_sum=$(tf "$1" install.sha256)
    fsc_dir=$(tool_dir "$1")
    fsc_file=$fsc_dir/${fsc_url##*/}
    if [ "$DRY" = 1 ]; then
        printf '  would download %s into %s and check its sha256 is %s\n' "$fsc_url" "$fsc_dir" "$fsc_sum"
        return 0
    fi
    if [ -f "$fsc_file" ] && [ "$(sha256_of "$fsc_file")" = "$fsc_sum" ]; then
        say "  $1: ${fsc_url##*/} is already in $fsc_dir (sha256 checked)"
        return 0
    fi
    mkdir -p "$fsc_dir"
    chmod 700 "$BP_HOME"
    run_in "$fsc_dir" curl -fsSL -o "$fsc_file.part" "$fsc_url" || die "$1: downloading $fsc_url failed"
    fsc_got=$(sha256_of "$fsc_file.part")
    if [ "$fsc_got" != "$fsc_sum" ]; then
        rm -f "$fsc_file.part"
        die "$1: the sha256 of $fsc_url is $fsc_got, not the catalog's $fsc_sum: not used"
    fi
    mv "$fsc_file.part" "$fsc_file"
    say "  $1: ${fsc_url##*/} checked (sha256 $fsc_sum)"
}

# fetch_source ID: the tool's repository at the catalog's ref, checked against its commit
# (or, for a tool installed by its release's own script, that script).
fetch_source() {
    if [ -n "$(tf "$1" install.script)$(tf "$1" install.wheel)" ]; then
        fetch_script "$1"
        return 0
    fi
    fs_repo=$(tf "$1" repo)
    [ -n "$fs_repo" ] || return 0
    fs_ref=$(tf "$1" ref)
    fs_sha=$(tf "$1" commit)
    fs_dir=$(tool_dir "$1")
    if [ "$DRY" = 0 ] && [ -e "$fs_dir" ] && [ ! -d "$fs_dir/.git" ]; then
        die "$1: $fs_dir exists but is not a checkout of $fs_repo; move it away and run this again"
    fi
    if [ "$DRY" = 0 ] && [ -d "$fs_dir/.git" ]; then
        fs_have=$(git -C "$fs_dir" rev-parse HEAD 2>/dev/null || echo unknown)
        if [ "$fs_have" = "$fs_sha" ]; then
            say "  $1: $fs_repo $fs_ref is already in $fs_dir"
            return 0
        fi
        die "$1: $fs_dir is at commit $fs_have, not $fs_sha ($fs_ref). This script does not upgrade a tool yet: keep the version you have, or move that folder away (its .env holds the tool's secrets) and run this again"
    fi
    if [ "$DRY" = 0 ]; then
        mkdir -p "$BP_HOME/tools"
        chmod 700 "$BP_HOME"
        if [ -e "$fs_dir.part" ]; then
            rm -rf "$fs_dir.part"
        fi
    fi
    run_in "$BP_HOME" git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$fs_ref" \
        "https://github.com/$fs_repo.git" "$fs_dir.part" || die "$1: cloning $fs_repo at $fs_ref failed"
    if [ "$DRY" = 1 ]; then
        printf '  would check that %s is commit %s\n' "$fs_ref" "$fs_sha"
        return 0
    fi
    fs_got=$(git -C "$fs_dir.part" rev-parse HEAD 2>/dev/null || echo unknown)
    if [ "$fs_got" != "$fs_sha" ]; then
        rm -rf "$fs_dir.part"
        die "$1: $fs_repo $fs_ref is commit $fs_got, not the catalog's $fs_sha: not used"
    fi
    mv "$fs_dir.part" "$fs_dir"
    say "  $1: $fs_repo $fs_ref checked (commit $fs_sha)"
}

# prepare_env ID: the tool's .env exists (from its example, when it names one) and holds a
# random value for every secret the catalog lists that is missing or empty. Never printed.
prepare_env() {
    pe_file=$(tf "$1" env_file)
    [ -n "$pe_file" ] || return 0
    pe_file=$(expand "$pe_file" "$1")
    pe_secrets=$(tf_list "$1" secrets | tr '\n' ' ')
    if [ "$DRY" = 1 ]; then
        printf '  would make sure %s exists (mode 0600)%s\n' "$pe_file" "${pe_secrets:+ with a random ${pe_secrets% } (not shown)}"
        return 0
    fi
    if [ ! -f "$pe_file" ]; then
        mkdir -p "$(dirname "$pe_file")"
        pe_example=$(tf "$1" env_example)
        [ -z "$pe_example" ] || pe_example=$(expand "$pe_example" "$1")
        (
            umask 077
            if [ -n "$pe_example" ] && [ -f "$pe_example" ]; then
                cp "$pe_example" "$pe_file"
            else
                : >"$pe_file"
            fi
        )
    fi
    chmod 600 "$pe_file"
    for pe_key in $pe_secrets; do
        if [ -z "$(env_value "$pe_file" "$pe_key")" ]; then
            set_env_value "$pe_file" "$pe_key" "$(random_hex)"
            say "  $1: wrote a random $pe_key to $pe_file (not shown)"
        fi
    done
}

# run_steps ID: the tool's own install steps, in its folder, with its environment.
run_steps() {
    rs_id=$1
    rs_i=$(tool_idx "$rs_id")
    rs_cwd=$(expand "$(cat_get "tools.$rs_i.install.cwd")" "$rs_id")
    rs_env=$(cat_map "tools.$rs_i.install.env")
    rs_n=$(cat_get "tools.$rs_i.install.steps.#")
    rs_k=0
    if [ "$DRY" = 0 ] && [ ! -d "$rs_cwd" ]; then
        die "$rs_id: its install folder $rs_cwd does not exist"
    fi
    # A service removed with its data kept still has its project record: its install starts it
    # again in that project (COMPOSE_PROJECT_NAME), with the volumes it kept. With no record, a
    # folder kept from before projects were recorded is started in the project Docker finds
    # its kept data in (kept_project).
    rs_proj=
    if records_project "$rs_id" && [ -f "$PROJECTS/$rs_id" ]; then
        rs_proj=$(cat "$PROJECTS/$rs_id")
        case $rs_proj in
            '' | *[!a-z0-9_-]* | [_-]*)
                die "$rs_id: $PROJECTS/$rs_id holds no compose project name (lower case letters, digits, - and _); write the name of the compose project its kept data is in there (one line), or delete the file to start it in the project its own files make, and run this again" ;;
        esac
        say "  $rs_id: its install starts it in the compose project $rs_proj, which $PROJECTS/$rs_id records from its earlier install"
    elif records_project "$rs_id" && [ -f "$TMP/kept.$rs_id" ]; then
        kept_project "$rs_id"
        rs_proj=$KP_PROJ
    fi
    while [ "$rs_k" -lt "$rs_n" ]; do
        set --
        if [ -n "$rs_env" ]; then
            set -- env
            while IFS="$TAB" read -r rs_ek rs_ev; do
                set -- "$@" "$rs_ek=$(expand "$rs_ev" "$rs_id")"
            done <<EOF
$rs_env
EOF
        fi
        while IFS= read -r rs_a; do
            set -- "$@" "$(expand "$rs_a" "$rs_id")"
        done <<EOF
$(cat_list "tools.$rs_i.install.steps.$rs_k")
EOF
        (own_project "$rs_id" && { [ -z "$rs_proj" ] || export COMPOSE_PROJECT_NAME="$rs_proj"; } &&
            run_in "$rs_cwd" "$@") || return 1
        rs_k=$((rs_k + 1))
    done
}

# own_project ID: in the subshell that runs ID's commands, COMPOSE_PROJECT_NAME is the dashboard
# stack's alone (stack_project): any other tool's compose commands, its install's included, use
# the project its own compose files make, so a name meant for the stack never moves a tool that
# runs beside it into the stack's project.
own_project() {
    [ "$(tf "$1" kind)" = stack ] || unset COMPOSE_PROJECT_NAME
}

# A service's install records the compose project its compose commands use (own_project: the
# one Compose resolves from its own files, compose_project) in $PROJECTS/<tool>, mode 0600, so a
# repair, a restart and its removal address that project whatever COMPOSE_PROJECT_NAME the
# caller has then. A removal that keeps its data keeps the record too, for a later --add; a
# --purge deletes it. A service whose compose.args name its project (-p: the broker, Code
# Hardener) needs no record.

# records_project ID: ID is a service whose compose project is recorded.
records_project() {
    [ "$(tf "$1" kind)" = service ] || return 1
    [ -n "$(tf "$1" compose.dir)" ] || return 1
    ! cat_list "tools.$(tool_idx "$1").compose.args" | grep -Eqx -e '-p.*' -e '--project-name(=.*)?'
}

# own_files_project ID: the compose project ID's own files make with COMPOSE_PROJECT_NAME unset,
# as Compose picks it: COMPOSE_PROJECT_NAME in its compose folder's .env, else the top-level name
# of its compose file, else the folder's name (lower case; a-z, 0-9, - and _ only).
own_files_project() {
    ofp_dir=$(expand "$(tf "$1" compose.dir)" "$1")
    ofp_name=$(env_value "$ofp_dir/.env" COMPOSE_PROJECT_NAME)
    if [ -z "$ofp_name" ]; then
        for ofp_f in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
            [ -f "$ofp_dir/$ofp_f" ] || continue
            ofp_name=$(sed -n 's/^name:[[:space:]]*["'"'"']\{0,1\}\([A-Za-z0-9_-]*\).*/\1/p' "$ofp_dir/$ofp_f" | head -n 1)
            break
        done
    fi
    [ -n "$ofp_name" ] || ofp_name=$(basename "$ofp_dir")
    printf '%s' "$ofp_name" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C tr -cd 'a-z0-9_-'
}

# compose_project ID: the compose project Compose itself resolves for ID with COMPOSE_PROJECT_NAME
# unset (own_project), in its compose folder with its compose.args: the top-level name that
# `docker compose config` prints, so a compose.override.yaml of the user's that names another
# project counts. Its output, which holds the values of the tool's .env, is read for that line
# alone and never shown or kept. Returns 1 when docker compose config fails or names no
# project. Asked once a run.
compose_project() {
    cp_id=$1
    if [ ! -s "$TMP/compose-project.$cp_id" ]; then
        cp_i=$(tool_idx "$cp_id")
        cp_dir=$(expand "$(cat_get "tools.$cp_i.compose.dir")" "$cp_id")
        set -- docker compose
        while IFS= read -r cp_a; do
            [ -z "$cp_a" ] || set -- "$@" "$(expand "$cp_a" "$cp_id")"
        done <<EOF
$(cat_list "tools.$cp_i.compose.args")
EOF
        cp_out=$(cd "$cp_dir" 2>/dev/null && own_project "$cp_id" && "$@" config 2>/dev/null) || return 1
        cp_name=$(printf '%s\n' "$cp_out" | sed -n 's/^name:[[:space:]]*//p' | head -n 1 | tr -d "\"'")
        cp_out=
        case $cp_name in
            '' | *[!a-z0-9_-]* | [_-]*) return 1 ;;
        esac
        printf '%s\n' "$cp_name" >"$TMP/compose-project.$cp_id"
    fi
    cat "$TMP/compose-project.$cp_id"
}

# install_project ID: the compose project ID's install just started it in, to record: the one
# Compose resolves (compose_project). Should docker compose config fail, its own files' project
# (own_files_project) stands in only when no container, running or stopped, was started from
# its compose folder; otherwise, or when docker ps fails, it returns 1.
install_project() {
    compose_project "$1" && return 0
    ip_dir=$(expand "$(tf "$1" compose.dir)" "$1")
    ip_found=$(docker ps -a --filter "label=com.docker.compose.project.working_dir=$ip_dir" --format '{{.Label "com.docker.compose.project"}}') || return 1
    [ -z "$(printf '%s\n' "$ip_found" | sed '/^$/d')" ] || return 1
    own_files_project "$1"
}

# write_project ID NAME: record NAME as ID's compose project (a dry run writes nothing).
write_project() {
    [ "$DRY" = 0 ] || return 0
    mkdir -p "$PROJECTS" && chmod 700 "$BP_HOME" "$PROJECTS" &&
        (umask 077 && printf '%s\n' "$2" >"$PROJECTS/$1.new") && mv "$PROJECTS/$1.new" "$PROJECTS/$1"
}

# resolve_project ID [strict]: PROJECT_ARG is the compose project to name (-p) on ID's compose
# commands, or "" when it is the one its own files make. That is the one $PROJECTS/ID records.
# A service installed before projects were recorded ran in whatever COMPOSE_PROJECT_NAME its
# install was given, so none is guessed: Docker says which project its containers, running or
# stopped, are in (Compose labels each with com.docker.compose.project.working_dir, the folder
# it was started from, and com.docker.compose.project). One found is used, and save_project
# records it. None found: a removal (strict) stops before any change, and anything else uses
# its own files' project, as no container of that folder exists. More than one, or Docker
# failing to say: a removal stops, and anything else returns 1 so the command is not run.
resolve_project() {
    PROJECT_ARG=
    pj_dir=$(expand "$(tf "$1" compose.dir)" "$1")
    pj_fix="Write the name of the compose project it runs in to $PROJECTS/$1 (one line) and run this again"
    if [ -f "$PROJECTS/$1" ]; then
        pj_rec=$(cat "$PROJECTS/$1")
        case $pj_rec in
            '' | *[!a-z0-9_-]* | [_-]*) pj_why="$PROJECTS/$1 holds no compose project name (lower case letters, digits, - and _)" ;;
            *) pj_why= ;;
        esac
    elif [ -f "$TMP/project.$1" ]; then
        pj_rec=$(cat "$TMP/project.$1") pj_why=
    elif ! pj_found=$(docker ps -a --filter "label=com.docker.compose.project.working_dir=$pj_dir" --format '{{.Label "com.docker.compose.project"}}'); then
        pj_rec='' pj_why="docker ps could not say which compose project the containers of $pj_dir are in"
    else
        pj_found=$(printf '%s\n' "$pj_found" | sed '/^$/d' | sort -u)
        pj_rec='' pj_why=''
        case $pj_found in
            '')
                [ "${2-}" != strict ] ||
                    die "$1: no container, running or stopped, was started from $pj_dir, so the compose project it runs in is unknown (it was installed before this script recorded it); nothing was changed. $pj_fix"
                : >"$TMP/project.$1"
                ;;
            *"
"*) pj_why="containers of more than one compose project were started from $pj_dir: $(printf '%s' "$pj_found" | tr '\n' ' ')" ;;
            *)
                pj_rec=$pj_found
                printf '%s\n' "$pj_rec" >"$TMP/project.$1"
                say "  $1: its containers run in the compose project $pj_rec (it was installed before this script recorded it): its compose commands name it, and $PROJECTS/$1 records it$([ "$DRY" = 0 ] || echo ' in a real run')"
                ;;
        esac
    fi
    if [ -n "$pj_why" ]; then
        [ "${2-}" != strict ] || die "$1: $pj_why, so the compose project it runs in is unknown; nothing was changed. $pj_fix"
        warn "$1: $pj_why, so its compose commands are not run. $pj_fix"
        return 1
    fi
    [ -n "$pj_rec" ] || return 0
    # Named (-p) unless it is the one Compose resolves from its files (compose_project). When
    # docker compose config fails, a removal stops, and anything else names it.
    if pj_own=$(compose_project "$1"); then
        [ "$pj_rec" = "$pj_own" ] || PROJECT_ARG=$pj_rec
    else
        [ "${2-}" != strict ] ||
            die "$1: 'docker compose config' failed in $pj_dir, so the compose project its files make is unknown; nothing was changed. Run 'docker compose config' there to see why, and run this again"
        PROJECT_ARG=$pj_rec
    fi
}

# save_project ID: record the project resolve_project found for ID by its containers.
save_project() {
    [ -s "$TMP/project.$1" ] && [ ! -f "$PROJECTS/$1" ] || return 0
    write_project "$1" "$(cat "$TMP/project.$1")" || die "$1: could not write $PROJECTS/$1"
}

# kept_project ID: KP_PROJ is the compose project of the data a removal kept beside ID's compose
# folder (there before this run) when no record names it: an installer from before projects
# were recorded installed it in whatever COMPOSE_PROJECT_NAME it was given and removed it with
# its volumes kept. Docker says which: the project of the containers started from that folder
# (resolve_project), else, with none left, the project of the volumes its compose file names
# (Compose labels each with com.docker.compose.project and com.docker.compose.volume). The one
# found is recorded (save_project) and its install starts it there; none found, KP_PROJ is ""
# (the project its own files make). More than one, or Docker failing to say, stops the install
# before it starts it. A folder with no such container and no compose file is not kept data:
# Compose never ran there. It is what an install that stopped early leaves (AgentXDR's
# install.sh, since 0.5.0, takes its compose.yaml away then), so the same command goes on.
kept_project() {
    KP_PROJ=
    kp_id=$1
    kp_dir=$(expand "$(tf "$kp_id" compose.dir)" "$kp_id")
    kp_fix="Write the name of the compose project its kept data is in to $PROJECTS/$kp_id (one line) and run this again"
    kp_found=$(docker ps -a --filter "label=com.docker.compose.project.working_dir=$kp_dir" --format '{{.Label "com.docker.compose.project"}}') ||
        die "$kp_id: docker ps could not say which compose project the containers of $kp_dir are in, so the project of its kept data is unknown; its install was not started. $kp_fix"
    kp_what="its containers are"
    if [ -z "$(printf '%s\n' "$kp_found" | sed '/^$/d')" ]; then
        kp_file=
        for kp_a in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
            [ ! -f "$kp_dir/$kp_a" ] || kp_file=$kp_a
        done
        [ -n "$kp_file" ] || return 0
        kp_i=$(tool_idx "$kp_id")
        set -- docker compose
        while IFS= read -r kp_a; do
            [ -z "$kp_a" ] || set -- "$@" "$(expand "$kp_a" "$kp_id")"
        done <<EOF
$(cat_list "tools.$kp_i.compose.args")
EOF
        if ! kp_keys=$(cd "$kp_dir" && own_project "$kp_id" && "$@" config --volumes 2>/dev/null) ||
            ! kp_vols=$(docker volume ls --format '{{.Label "com.docker.compose.project"}} {{.Label "com.docker.compose.volume"}}'); then
            die "$kp_id: 'docker compose config --volumes' in $kp_dir or 'docker volume ls' failed, so the compose project of its kept data is unknown; its install was not started. $kp_fix"
        fi
        kp_found=$(printf '%s\n' "$kp_vols" | K="$kp_keys" awk 'BEGIN { n = split(ENVIRON["K"], k, "\n"); for (i = 1; i <= n; i++) if (k[i] != "") want[k[i]] = 1 }
            $1 != "" && ($2 in want) { print $1 }')
        kp_what="the volumes of its compose file are"
    fi
    kp_found=$(printf '%s\n' "$kp_found" | sed '/^$/d' | sort -u)
    case $kp_found in
        '') return 0 ;;
        *"
"*) die "$kp_id: $kp_what in more than one compose project ($(printf '%s' "$kp_found" | tr '\n' ' ' | sed 's/ $//')), so the one its kept data is in is unknown; its install was not started. $kp_fix" ;;
        *[!a-z0-9_-]* | [_-]*) die "$kp_id: $kp_what in '$kp_found', which is no compose project name; its install was not started. $kp_fix" ;;
    esac
    # Volume names are matched across the whole Docker host, so the project found may be a live
    # install of the same tool from another folder: data a removal kept has no containers left,
    # and a project that still has any is never adopted (starting it from here would act on it).
    if [ "$kp_what" != "its containers are" ]; then
        kp_live=$(docker ps -a --filter "label=com.docker.compose.project=$kp_found" --format '{{.ID}}') ||
            die "$kp_id: docker ps could not say whether the compose project $kp_found still has containers, so the project of its kept data is unknown; its install was not started. $kp_fix"
        [ -z "$(printf '%s\n' "$kp_live" | sed '/^$/d')" ] ||
            die "$kp_id: $kp_what in the compose project $kp_found, which still has containers started from another folder, so it is not data a removal kept beside $kp_dir; its install was not started. $kp_fix"
    fi
    KP_PROJ=$kp_found
    printf '%s\n' "$KP_PROJ" >"$TMP/project.$kp_id"
    save_project "$kp_id"
    say "  $kp_id: $kp_what in the compose project $KP_PROJ (it was installed before this script recorded it): its install starts it there, and $PROJECTS/$kp_id records it$([ "$DRY" = 0 ] || echo ' in a real run')"
}

# compose_in ID ARGS...: docker compose <the tool's compose.args> ARGS, in its compose folder.
# With CI_CAPTURE=1 it runs quietly (also in a dry run) so its output can be read.
compose_in() {
    ci_id=$1
    shift
    ci_i=$(tool_idx "$ci_id")
    ci_dir=$(expand "$(cat_get "tools.$ci_i.compose.dir")" "$ci_id")
    ci_pre=$(cat_list "tools.$ci_i.compose.args" | while IFS= read -r ci_a; do expand "$ci_a" "$ci_id"; done)
    # A service's recorded project (resolve_project), named when its own files make another.
    ci_proj=
    if records_project "$ci_id"; then
        resolve_project "$ci_id" || return 1
        save_project "$ci_id"
        ci_proj=$PROJECT_ARG
    fi
    ci_n=$#
    set -- "$@" docker compose
    while IFS= read -r ci_a; do
        [ -z "$ci_a" ] || set -- "$@" "$ci_a"
    done <<EOF
$ci_pre
EOF
    [ -z "$ci_proj" ] || set -- "$@" -p "$ci_proj"
    # Move the caller's ARGS from the front to the end.
    while [ "$ci_n" -gt 0 ]; do
        set -- "$@" "$1"
        shift
        ci_n=$((ci_n - 1))
    done
    if [ "${CI_CAPTURE:-0}" = 1 ]; then
        (cd "$ci_dir" && own_project "$ci_id" && "$@")
    else
        (own_project "$ci_id" && run_in "$ci_dir" "$@")
    fi
}

# ---------------------------------------------------------------------------------------------
# Soft links. A link's env is written into the tool's .env, in one marked block, only while
# its partner is installed on its own; copy pairs copy a value (a token) from the partner's
# .env. Without the partner the block loses those lines and the feature stays off.

# link_block ID PLANNED: the lines the tool's block should hold.
link_block() {
    all_links >"$TMP/links.lb"
    while IFS="$TAB" read -r lb_t lb_p lb_at; do
        if [ "$lb_t" = "$1" ]; then
            if { is_installed "$lb_p" || in_list "$lb_p" "$2"; } && ! in_dashboard "$lb_p" "$2"; then
                cat_map "$lb_at.set" | while IFS="$TAB" read -r lb_k lb_v; do
                    [ -z "$lb_k" ] || printf '%s=%s\n' "$lb_k" "$(expand "$lb_v" "$lb_p")"
                done
                lb_pf=$(expand "$(tf "$lb_p" env_file)" "$lb_p")
                lb_c=0
                lb_cn=$(cat_get "$lb_at.copy.#" || echo 0)
                while [ "$lb_c" -lt "$lb_cn" ]; do
                    lb_to=$(cat_get "$lb_at.copy.$lb_c.0")
                    lb_from=$(cat_get "$lb_at.copy.$lb_c.1")
                    lb_val=$(env_value "$lb_pf" "$lb_from")
                    if [ -n "$lb_val" ]; then
                        printf '%s=%s\n' "$lb_to" "$lb_val"
                    elif [ "$DRY" = 0 ]; then
                        warn "$1: $lb_p's .env has no $lb_from yet, so $lb_to is not wired"
                    fi
                    lb_c=$((lb_c + 1))
                done
                # A minted token (mint_links): the one made in this run, else the one the block
                # already holds; none yet, and the line waits for mint_links.
                lb_tf=$(expand "$(tf "$1" env_file)" "$1")
                lb_c=0
                lb_cn=$(cat_get "$lb_at.mint.#" || echo 0)
                while [ "$lb_c" -lt "$lb_cn" ]; do
                    lb_to=$(cat_get "$lb_at.mint.$lb_c.key")
                    lb_val=$(minted_value "$1" "$lb_to")
                    [ -n "$lb_val" ] || lb_val=$(block_value "$lb_tf" "$lb_to")
                    [ -z "$lb_val" ] || printf '%s=%s\n' "$lb_to" "$lb_val"
                    lb_c=$((lb_c + 1))
                done
            fi
        fi
    done <"$TMP/links.lb"
}

# install_needs IDS: each tool's own install-time commands (catalog install.needs: the broker's
# install.sh needs cosign), checked before any change on the install path only, never on
# removal. Read from a file so a missing one stops the whole run, not a subshell.
install_needs() {
    for in_id in $1; do
        cat_map "tools.$(tool_idx "$in_id").install.needs" >"$TMP/needs"
        while IFS="$TAB" read -r in_c in_why; do
            [ -z "$in_c" ] || check_command "$in_c" "$in_id: $in_why"
        done <"$TMP/needs"
    done
}

# has_env_links ID: some link writes into this tool's .env.
has_env_links() {
    awk -F "$TAB" -v i="$(tool_idx "$1")" '
        index($1, "tools." i ".optional_links.") == 1 && $1 ~ /\.(set\.[^.]+|copy\.#|mint\.#)$/ { f = 1 }
        END { exit f ? 0 : 1 }' "$FLAT"
}

# wire ID PLANNED: bring the tool's links block up to date. WIRE_CHANGED is 1 when it changed.
# The values are never printed, only the names of the settings.
wire() {
    WIRE_CHANGED=0
    has_env_links "$1" || return 0
    w_file=$(tf "$1" env_file)
    [ -n "$w_file" ] || return 0
    w_file=$(expand "$w_file" "$1")
    w_new=$(link_block "$1" "$2")
    w_keys=$(printf '%s\n' "$w_new" | sed -n 's/=.*//p' | tr '\n' ' ')
    w_keys=${w_keys% }
    w_old=
    if [ -f "$w_file" ]; then
        w_old=$(B="$LINK_BEGIN" E="$LINK_END" awk '$0 == ENVIRON["E"] { on = 0 } on { print } $0 == ENVIRON["B"] { on = 1 }' "$w_file")
    fi
    [ "$w_old" = "$w_new" ] && return 0
    WIRE_CHANGED=1
    # A minted token the block is about to lose is kept first (keep_minted), never dropped;
    # not one a purged partner made (PURGED), which died with its data.
    all_links >"$TMP/links.w"
    while IFS="$TAB" read -r w_t w_p w_at; do
        if [ "$w_t" != "$1" ] || [ "$w_p" = "${PURGED:-}" ]; then continue; fi
        w_n=$(cat_get "$w_at.mint.#" || echo 0)
        w_m=0
        while [ "$w_m" -lt "$w_n" ]; do
            w_k=$(cat_get "$w_at.mint.$w_m.key")
            w_v=$(block_value "$w_file" "$w_k")
            if [ -n "$w_v" ] && ! printf '%s\n' "$w_new" | grep -q "^$w_k="; then
                keep_minted "$1" "$w_p" "$w_k" "$w_v"
            fi
            w_m=$((w_m + 1))
        done
    done <"$TMP/links.w"
    if [ "$DRY" = 1 ]; then
        printf '  would set the links in %s to: %s\n' "$w_file" "${w_keys:-nothing}"
        return 0
    fi
    if [ ! -f "$w_file" ]; then
        mkdir -p "$(dirname "$w_file")"
        (umask 077 && : >"$w_file")
    fi
    (
        umask 077
        B="$LINK_BEGIN" E="$LINK_END" awk '$0 == ENVIRON["B"] { skip = 1 } !skip { print } $0 == ENVIRON["E"] { skip = 0 }' "$w_file" >"$w_file.new"
        if [ -n "$w_new" ]; then
            printf '%s\n%s\n%s\n' "$LINK_BEGIN" "$w_new" "$LINK_END" >>"$w_file.new"
        fi
        mv "$w_file.new" "$w_file"
    )
    chmod 600 "$w_file"
    say "  $1: links in $w_file now set: ${w_keys:-nothing}"
}

# rewire_installed: re-wire every tool installed before this run and restart the ones whose
# links changed, so they read the new .env.
rewire_installed() {
    # Tool ids hold no spaces, and the loop body must not read the state file as its stdin.
    # shellcheck disable=SC2013
    for rw_id in $(cat "$WSTATE"); do
        in_list "$rw_id" "${FRESH:-}" && continue
        wire "$rw_id" ""
        if [ "$WIRE_CHANGED" = 1 ]; then
            # A tool whose compose project names {home_id} restarts only in the project its
            # folder records (check_project): with home-id missing, or naming another id, the
            # restart is skipped with a warning instead of running under a wrong project.
            check_project "$rw_id" warn || continue
            if tool_stopped "$rw_id"; then
                left_stopped "$rw_id" "its links changed"
                continue
            fi
            compose_in "$rw_id" up -d || warn "$rw_id: restarting it with its new links failed; run 'docker compose up -d' in its folder"
        fi
    done
}

# ---------------------------------------------------------------------------------------------
# Minted link values (catalog link "mint"). A token the partner makes for the tool: each entry's
# command runs in the partner's container, in the partner's own compose project (docker compose
# <its compose.args> exec -T SERVICE COMMAND), and its one line of output goes into the tool's
# links block like a copied value: mode 0600, the setting's name printed, the value never. A
# token the block already holds is kept, so each is made once. Then the partner's service
# restarts so it loads the new token, and the tool restarts so it reads it. A command that fails
# (the partner refuses a token name it already has, after the block lost its value) stops the
# run with the way back. $TMP/minted holds the tokens made in this run (tool<TAB>key<TAB>value)
# for link_block.
#
# A token is never just dropped: the partner cannot revoke it and refuses its name again. When
# one leaves the block while the partner keeps it (the dashboard comes and runs the partner, or
# the partner is removed with its data kept), wire first moves its value to the kept store,
# $MINTED/<tool>/<partner>/<KEY> (folders 0700, the file 0600, written whole). mint_one puts a
# kept value back, through wire, before it would make that token again, so only a key with
# neither a value in the block nor a kept one is minted. --purge of the partner deletes the
# values kept for its tokens (its data, and so the tokens, are gone), and drops them from the
# links block of a tool removed with its data kept, so its return mints new ones; --purge of
# the tool keeps them, and first moves there the ones its links block still holds, for each
# partner still installed (it still holds the tokens), and deletes the ones of a partner that
# is gone.

# kept_file ID PARTNER KEY: where the value of ID's KEY, which PARTNER made, is kept.
kept_file() { printf '%s/%s/%s/%s' "$MINTED" "$1" "$2" "$3"; }

# keep_minted ID PARTNER KEY VALUE: keep VALUE in kept_file, written whole (a dry run says so
# and writes nothing). The value travels in the environment, never on a command line.
keep_minted() {
    km_f=$(kept_file "$1" "$2" "$3")
    if [ "$DRY" = 1 ]; then
        say "  would keep $3 of $1 in $km_f (mode 0600; the value is never shown), for when its link to $2 is in place again"
        return 0
    fi
    (
        umask 077
        mkdir -p "$(dirname "$km_f")" &&
            chmod 700 "$MINTED" "$MINTED/$1" "$(dirname "$km_f")" &&
            rm -f "$km_f.new" &&
            V="$4" awk 'BEGIN { print ENVIRON["V"] }' >"$km_f.new" &&
            mv "$km_f.new" "$km_f"
    ) || die "$1: keeping $3 in $km_f failed, so its links block is left as it was; nothing further was changed"
    say "  $1: kept $3 in $km_f (mode 0600; the value is not shown): $2 still accepts it, and it goes back in the links block when the link to $2 is in place again"
}

# purge_kept ID: on --purge of ID, the values kept for the tokens ID made (as a partner) are
# deleted, and so are those still in the links block of a tool removed with its data kept (a dry
# run says so). As the tool, for each partner still installed, which still holds
# the tokens and refuses their names again, ID's kept values stay, and the minted ones its links
# block still holds are kept first, so installing ID beside it again puts them back and makes
# none; the ones kept for a partner removed with its data kept stay too. It runs before ID's folder, and
# so its links block, is deleted.
purge_kept() {
    if [ -d "$MINTED" ]; then
        for pk_d in "$MINTED"/*/"$1"; do
            [ -d "$pk_d" ] || continue
            pk_t=$(basename "$(dirname "$pk_d")")
            if [ "$DRY" = 1 ]; then
                printf '  would delete %s: the tokens %s made for %s die with its data\n' "$pk_d" "$1" "$pk_t"
            else
                rm -rf "$pk_d"
                say "  deleted $pk_d: the tokens $1 made for $pk_t, kept for its return, died with its data"
            fi
        done
    fi
    # A tool removed with its data kept (not installed now) still holds, in its links block, the
    # tokens ID made for it, which die with ID's data: they are dropped (their names said, never
    # their values), so installing that tool beside a new ID makes new ones instead of keeping
    # tokens nothing accepts. An installed tool loses them when it is re-wired (wire: PURGED).
    all_links >"$TMP/links.pkd"
    while IFS="$TAB" read -r pk_t pk_p pk_at; do
        [ "$pk_p" = "$1" ] || continue
        is_installed "$pk_t" && continue
        pk_n=$(cat_get "$pk_at.mint.#" || echo 0)
        pk_tf=$(tf "$pk_t" env_file)
        if [ "$pk_n" = 0 ] || [ -z "$pk_tf" ]; then continue; fi
        pk_tf=$(expand "$pk_tf" "$pk_t")
        pk_drop='' pk_m=0
        while [ "$pk_m" -lt "$pk_n" ]; do
            pk_k=$(cat_get "$pk_at.mint.$pk_m.key")
            [ -z "$(block_value "$pk_tf" "$pk_k")" ] || pk_drop="${pk_drop:+$pk_drop, }$pk_k"
            pk_m=$((pk_m + 1))
        done
        [ -n "$pk_drop" ] || continue
        if [ "$DRY" = 1 ]; then
            say "  would drop $pk_drop from the links block of $pk_tf ($pk_t, removed with its data kept; the values are never shown): the tokens $1 made for it die with its data, so installing $pk_t beside a new $1 makes new ones"
            continue
        fi
        block_drop "$pk_tf" "$(printf '%s' "$pk_drop" | tr -d ',')" ||
            die "$pk_t: taking $pk_drop out of the links block of $pk_tf failed; delete those lines from it before installing $pk_t beside a new $1"
        say "  $pk_t: dropped $pk_drop from the links block of $pk_tf (removed with its data kept; the values are not shown): the tokens $1 made for it died with its data, so installing $pk_t beside a new $1 makes new ones"
    done <"$TMP/links.pkd"
    pk_file=$(tf "$1" env_file)
    [ -z "$pk_file" ] || pk_file=$(expand "$pk_file" "$1")
    pk_keep=
    all_links >"$TMP/links.pk"
    while IFS="$TAB" read -r pk_t pk_p pk_at; do
        [ "$pk_t" = "$1" ] || continue
        pk_n=$(cat_get "$pk_at.mint.#" || echo 0)
        if [ "$pk_n" = 0 ] || ! is_installed "$pk_p"; then continue; fi
        pk_any=0
        [ ! -d "$MINTED/$1/$pk_p" ] || pk_any=1
        pk_m=0
        while [ "$pk_m" -lt "$pk_n" ]; do
            pk_k=$(cat_get "$pk_at.mint.$pk_m.key")
            pk_v=$(block_value "$pk_file" "$pk_k")
            if [ -n "$pk_v" ]; then
                keep_minted "$1" "$pk_p" "$pk_k" "$pk_v"
                pk_any=1
            fi
            pk_m=$((pk_m + 1))
        done
        [ "$pk_any" = 1 ] || continue
        pk_keep="$pk_keep $pk_p"
        if [ "$DRY" = 1 ]; then
            say "  would keep $MINTED/$1/$pk_p: the tokens $pk_p made for $1 stay kept because $pk_p still holds them; installing $1 beside it again puts them back and makes none, and --remove $pk_p --purge discards them"
        else
            say "  kept $MINTED/$1/$pk_p: the tokens $pk_p made for $1 stay kept because $pk_p still holds them; installing $1 beside it again puts them back and makes none, and --remove $pk_p --purge discards them"
        fi
    done <"$TMP/links.pk"
    # A partner that is no longer installed was removed with its data kept (its purge deletes
    # the values kept for it, above), so its data still holds these tokens: they stay too.
    [ -d "$MINTED/$1" ] || return 0
    for pk_d in "$MINTED/$1"/*; do
        [ -e "$pk_d" ] || continue
        pk_p=$(basename "$pk_d")
        in_list "$pk_p" "$pk_keep" && continue
        say "  $([ "$DRY" = 1 ] && echo 'would keep' || echo kept) $pk_d: $pk_p was removed with its data kept, which still holds these tokens; installing $1 beside it again puts them back and makes none (delete this folder only once $pk_p's data is gone)"
    done
}

# block_value FILE KEY: KEY's value in FILE's links block ("" when none).
block_value() {
    [ -f "$1" ] || return 0
    B="$LINK_BEGIN" E="$LINK_END" K="$2=" awk '$0 == ENVIRON["E"] { on = 0 }
        on && index($0, ENVIRON["K"]) == 1 { v = substr($0, length(ENVIRON["K"]) + 1) }
        $0 == ENVIRON["B"] { on = 1 } END { print v }' "$1"
}

# block_drop FILE KEYS: the lines of FILE's links block that set one of KEYS (space-separated)
# taken out; the rest of the block and of the file stay as they were (mode 0600).
block_drop() {
    (
        umask 077
        B="$LINK_BEGIN" E="$LINK_END" K=" $2 " awk '$0 == ENVIRON["E"] { on = 0 }
            on { k = $0; sub(/=.*/, "", k); if (index(ENVIRON["K"], " " k " ") > 0) next }
            $0 == ENVIRON["B"] { on = 1 } { print }' "$1" >"$1.new" &&
            mv "$1.new" "$1"
    ) && chmod 600 "$1"
}

# minted_value ID KEY: the token made for ID's KEY in this run ("" when none).
minted_value() {
    [ -f "$TMP/minted" ] || return 0
    T="$1" K="$2" awk -F "$TAB" '$1 == ENVIRON["T"] && $2 == ENVIRON["K"] { v = $3 } END { print v }' "$TMP/minted"
}

# pending_mints ID: one "partner<TAB>link path<TAB>entry" line per mint of ID's links in place
# whose key ID's links block does not hold yet (mint_one puts a kept one back before it mints).
pending_mints() {
    pm_file=$(tf "$1" env_file)
    [ -n "$pm_file" ] || return 0
    pm_file=$(expand "$pm_file" "$1")
    all_links >"$TMP/links.pm"
    while IFS="$TAB" read -r pm_t pm_p pm_at; do
        [ "$pm_t" = "$1" ] || continue
        link_on "$pm_p" || continue
        pm_n=$(cat_get "$pm_at.mint.#" || echo 0)
        pm_m=0
        while [ "$pm_m" -lt "$pm_n" ]; do
            pm_k=$(cat_get "$pm_at.mint.$pm_m.key")
            [ -n "$(block_value "$pm_file" "$pm_k")" ] || printf '%s\t%s\t%s\n' "$pm_p" "$pm_at" "$pm_m"
            pm_m=$((pm_m + 1))
        done
    done <"$TMP/links.pm"
}

# mint_one ID PARTNER PATH ENTRY: make the token of mint entry ENTRY of ID's link at PATH, with
# PARTNER, and write it into ID's links block.
mint_one() {
    mo_t=$1 mo_p=$2 mo_at=$3 mo_m=$4
    mo_k=$(cat_get "$mo_at.mint.$mo_m.key")
    mo_s=$(cat_get "$mo_at.mint.$mo_m.service")
    mo_raw=$(cat_get "$mo_at.mint.$mo_m.name")
    mo_name=$(expand "$mo_raw" "$mo_p")
    mo_file=$(expand "$(tf "$mo_t" env_file)" "$mo_t")
    mo_dir=$(expand "$(tf "$mo_p" compose.dir)" "$mo_p")
    # The home's id names the token and the partner's compose project: without it, no compose
    # command for the partner runs (put back, made, or restarted), so none runs in a project
    # named with an empty id.
    case $mo_raw in
        *"{home_id}"*)
            [ "$DRY" = 1 ] || [ -n "$(tr -d '[:space:]' <"$BP_HOME/home-id" 2>/dev/null)" ] ||
                die "$mo_t: the token $mo_k needs is named with this install home's id, but $BP_HOME/home-id is missing; no token was made and nothing further was changed. Write that id back to the file (COMPOSE_PROJECT_NAME in $mo_dir/.env ends with it) and run this again"
            ;;
    esac
    # The partner's compose project must be the one its folder records (an id that is wrong,
    # not only missing, names another project): checked before any compose command for it.
    [ "$DRY" = 1 ] || check_project "$mo_p"
    # A value kept when the token left the block (keep_minted) goes back, through wire: the
    # partner still has the token, so none is made. The partner and the tool restart as after
    # a mint (mint_links).
    mo_kept=$(kept_file "$mo_t" "$mo_p" "$mo_k")
    if [ -f "$mo_kept" ]; then
        if [ "$DRY" = 1 ]; then
            say "  would put $mo_k back for $mo_t from $mo_kept, kept since its link to $mo_p left (the value is never shown); no token is made"
        else
            (umask 077 && T="$mo_t" K="$mo_k" awk '{ sub(/^[ \t\r]+/, ""); sub(/[ \t\r]+$/, "") }
                $0 != "" { n++; v = $0 }
                END { if (n != 1 || v ~ /[ \t]/) exit 1; print ENVIRON["T"] "\t" ENVIRON["K"] "\t" v }' "$mo_kept" >>"$TMP/minted") ||
                die "$mo_t: $mo_kept, the value of $mo_k kept since its link to $mo_p left, holds no single token line, so it is not put back and nothing further was changed. Delete that file and remove the token named $mo_name from $mo_p's tokens file, then run this again"
            wire "$mo_t" ""
            rm -f "$mo_kept"
            say "  $mo_t: put $mo_k back from $mo_kept (the value is not shown): $mo_p made the token $mo_name before, so none is made"
        fi
        printf '%s\t%s\n' "$mo_p" "$mo_s" >>"$TMP/mint.partners"
        printf '%s\t%s\n' "$mo_t" "$mo_at" >>"$TMP/mint.tools"
        return 0
    fi
    set -- exec -T "$mo_s"
    while IFS= read -r mo_a; do
        set -- "$@" "$(expand "$mo_a" "$mo_p")"
    done <<EOF
$(cat_list "$mo_at.mint.$mo_m.command")
EOF
    if [ "$DRY" = 1 ]; then
        say "  would mint $mo_k for $mo_t: $mo_p makes the token $mo_name, in its compose project $(link_project "$mo_p") (the value is never shown)"
        compose_in "$mo_p" "$@" </dev/null
        printf '%s\t%s\n' "$mo_p" "$mo_s" >>"$TMP/mint.partners"
        printf '%s\t%s\n' "$mo_t" "$mo_at" >>"$TMP/mint.tools"
        return 0
    fi
    say "  $mo_t: minting $mo_k: $mo_p makes the token $mo_name, in its compose project $(link_project "$mo_p") (the value is not shown)"
    if ! (umask 077 && CI_CAPTURE=1 compose_in "$mo_p" "$@" </dev/null >"$TMP/mint.out" 2>"$TMP/mint.err"); then
        rm -f "$TMP/mint.out"
        mo_why=$(head -n 1 "$TMP/mint.err")
        mint_stop_restart
        die "$mo_t: $mo_p did not make the token $mo_name for $mo_k (${mo_why:-no reason given}); nothing further was changed. If $mo_p already has a token of that name, $mo_k was lost from $mo_file: remove the token named $mo_name from $mo_p's tokens file, or put $mo_k's value back in the links block of $mo_file, then run this again"
    fi
    # One line, trimmed, holding no blank: anything else is refused, never written.
    if ! (umask 077 && T="$mo_t" K="$mo_k" awk '{ sub(/^[ \t\r]+/, ""); sub(/[ \t\r]+$/, "") }
            $0 != "" { n++; v = $0 }
            END { if (n != 1 || v ~ /[ \t]/) exit 1; print ENVIRON["T"] "\t" ENVIRON["K"] "\t" v }' "$TMP/mint.out" >>"$TMP/minted"); then
        rm -f "$TMP/mint.out"
        mint_stop_restart
        die "$mo_t: making the token $mo_name with $mo_p printed no single token line, so $mo_k is not written and nothing further was changed. $mo_p may have made it anyway: remove the token named $mo_name from $mo_p's tokens file, then run this again"
    fi
    rm -f "$TMP/mint.out"
    printf '%s\t%s\n' "$mo_p" "$mo_s" >>"$TMP/mint.partners"
    wire "$mo_t" ""
    printf '%s\t%s\n' "$mo_t" "$mo_at" >>"$TMP/mint.tools"
}

# mint_stop_restart: before a stop, a partner that made a token earlier in this run restarts,
# so the token now in its tool's links block works.
mint_stop_restart() {
    [ -s "$TMP/mint.partners" ] || return 0
    sort -u "$TMP/mint.partners" >"$TMP/mint.restart"
    while IFS="$TAB" read -r ms_p ms_s; do
        compose_in "$ms_p" restart "$ms_s" </dev/null || :
    done <"$TMP/mint.restart"
}

# mint_links [kept]: make every token a link in place still needs (pending_mints), for every tool
# installed; then restart each partner that made one, then each tool that got one (unless its
# compose.override.yaml is about to change: sync_overlays starts it then). A dry run prints
# what it would run. With "kept" (a removal that puts a link back in place: the dashboard goes,
# so AgentXDR's broker installed on its own is linked again) only kept values go back and none
# is made; the removal's sync_overlays then starts a tool whose overlay changes.
mint_links() {
    ml_kept=${1-}
    : >"$TMP/mint.partners"
    : >"$TMP/mint.tools"
    # Tool ids hold no spaces, and the loop body must not read the state file as its stdin.
    # shellcheck disable=SC2013
    for ml_t in $(cat "$WSTATE"); do
        pending_mints "$ml_t" >"$TMP/mints"
        while IFS="$TAB" read -r ml_p ml_at ml_m; do
            [ -z "$ml_kept" ] || [ -f "$(kept_file "$ml_t" "$ml_p" "$(cat_get "$ml_at.mint.$ml_m.key")")" ] || continue
            mint_one "$ml_t" "$ml_p" "$ml_at" "$ml_m" </dev/null
        done <"$TMP/mints"
    done
    [ -s "$TMP/mint.partners" ] || return 0
    sort -u "$TMP/mint.partners" >"$TMP/mint.restart"
    while IFS="$TAB" read -r ml_p ml_s; do
        compose_in "$ml_p" restart "$ml_s" </dev/null || {
            warn "$ml_p: restarting $ml_s so it loads its new token failed; run 'docker compose restart $ml_s' in $(expand "$(tf "$ml_p" compose.dir)" "$ml_p")"
            EXIT_CODE=1
        }
    done <"$TMP/mint.restart"
    awk '!seen[$0]++' "$TMP/mint.tools" >"$TMP/mint.wired"
    ml_done=
    while IFS="$TAB" read -r ml_t ml_at; do
        if ! in_list "$ml_t" "$ml_done"; then
            ml_done="$ml_done $ml_t"
            if ! in_list "$ml_t" "${FRESH:-}" && ! overlay_pending "$ml_t" && tool_stopped "$ml_t"; then
                left_stopped "$ml_t" "its links block got its new token"
            elif in_list "$ml_t" "${FRESH:-}" || ! overlay_pending "$ml_t"; then
                compose_in "$ml_t" up -d </dev/null || {
                    warn "$ml_t: restarting it with its new token failed; run 'docker compose up -d' in $(expand "$(tf "$ml_t" compose.dir)" "$ml_t")"
                    EXIT_CODE=1
                }
            fi
        fi
        ml_note=$(cat_get "$ml_at.wired" || :)
        [ -z "$ml_note" ] || say "  $ml_t: $(expand "$ml_note" "$ml_t")"
    done <"$TMP/mint.wired"
}

# mint_notes ID: before ID is removed, the tokens its links made that stay behind (the partner
# that made one keeps it: the picker cannot take a token back). As the tool, its tokens stay on
# the partner; as the partner, kept (not purged), it keeps the tokens the tool loses from its
# links block, whose values are kept (keep_minted) and go back when the partner is added back.
mint_notes() {
    all_links >"$TMP/links.mn"
    while IFS="$TAB" read -r mn_t mn_p mn_at; do
        mn_n=$(cat_get "$mn_at.mint.#" || echo 0)
        if [ "$mn_n" = 0 ] || ! is_installed "$mn_t" || ! link_on "$mn_p"; then continue; fi
        [ "$mn_t" = "$1" ] || { [ "$mn_p" = "$1" ] && [ "$PURGE" = 0 ]; } || continue
        mn_names='' mn_m=0
        while [ "$mn_m" -lt "$mn_n" ]; do
            mn_names="${mn_names:+$mn_names, }$(expand "$(cat_get "$mn_at.mint.$mn_m.name")" "$mn_p")"
            mn_m=$((mn_m + 1))
        done
        if [ "$mn_t" = "$1" ]; then
            if [ "$PURGE" = 1 ]; then
                say "  $mn_t leaves the tokens $mn_names on $mn_p, which still accepts them: their values are kept in $MINTED/$mn_t/$mn_p (mode 0600) because $mn_p still holds them, and go back when $mn_t is installed beside it again, so none is made again; --remove $mn_p --purge discards them"
            else
                say "  $mn_t leaves the tokens $mn_names on $mn_p, which still accepts them (its kept settings hold them): remove them from $mn_p's tokens file if $mn_t is not coming back"
            fi
        else
            say "  $mn_p keeps the tokens $mn_names it made for $mn_t, which loses them from its links block: their values are kept in $MINTED/$mn_t/$mn_p (mode 0600) and go back in that block when $mn_p is added back, so none is made again"
        fi
    done <"$TMP/links.mn"
}

# tool_stopped ID: ID, installed before this run, has no running container: someone stopped it,
# or took it down. Asked read-only (docker compose ps), so a dry run asks too; when Docker cannot
# say, it counts as running (its start reports what is wrong). A tool this run installs (FRESH)
# is started by its install.
tool_stopped() {
    in_list "$1" "${FRESH:-}" && return 1
    ts_up=$(CI_CAPTURE=1 compose_in "$1" ps -q --status running </dev/null 2>/dev/null) || return 1
    [ -z "$(printf '%s' "$ts_up" | tr -d '[:space:]')" ]
}

# left_stopped ID WHAT: ID's WHAT changed while it is not running (tool_stopped): its files are
# up to date, but the picker never starts a tool someone stopped; say how to start it.
left_stopped() {
    if [ "$(tf "$1" kind)" = stack ]; then
        ls_how="'docker compose --env-file $STACK_ENV --env-file tools.env up -d' in $STACK_DIR"
    else
        ls_how="'docker compose up -d' in $(expand "$(tf "$1" compose.dir)" "$1")"
    fi
    warn "$1: $2, but it is not running (it was stopped, or taken down), so it is not started: it reads them when you start it with $ls_how"
}

# partners_running PLANNED [kept]: before any change, each partner installed before this run that a
# link in place makes a token in (mint: docker compose exec into its service) or joins (its
# compose network, which `docker compose down` removes) is running, when this run works on that
# link: its tool is in PLANNED, a token of the link is not in its tool's links block yet
# (pending_mints), or its tool's compose.override.yaml is not up to date (overlay_pending). A
# partner that is not (stopped, or taken down) stops the run here, before anything is changed,
# with the command that starts it: the picker never starts a tool someone stopped. A partner in
# PLANNED is started by its own install. Asking is read-only (docker compose ps), so a dry run
# shows the same stop. With "kept" (a removal that puts links back in place, run against the
# installed set without the tool removed), a token counts only when its value was kept: only
# those go back (mint_links kept), and their partner restarts to load them.
partners_running() {
    all_links >"$TMP/links.pr"
    while IFS="$TAB" read -r pr_t pr_p pr_at; do
        if in_list "$pr_p" "$1" || ! is_installed "$pr_p" || ! link_on "$pr_p" "$1"; then continue; fi
        is_installed "$pr_t" || in_list "$pr_t" "$1" || continue
        pr_n=$(cat_get "$pr_at.mint.#" || echo 0)
        pr_j=$(cat_get "$pr_at.join.service" || :)
        if [ -n "${2-}" ] && [ "$pr_n" != 0 ]; then
            pending_mints "$pr_t" >"$TMP/mints.pr"
            pr_n=0
            while IFS="$TAB" read -r pr_mp pr_mat pr_mm; do
                [ "$pr_mp" = "$pr_p" ] || continue
                [ "$pr_mat" = "$pr_at" ] || continue
                [ -f "$(kept_file "$pr_t" "$pr_p" "$(cat_get "$pr_at.mint.$pr_mm.key")")" ] || continue
                pr_n=$(cat_get "$pr_at.mint.#")
            done <"$TMP/mints.pr"
        fi
        if [ "$pr_n" = 0 ] && [ -z "$pr_j" ]; then continue; fi
        if ! in_list "$pr_t" "$1"; then
            pending_mints "$pr_t" | cut -f 1 | grep -qxF "$pr_p" ||
                { [ -n "$pr_j" ] && overlay_pending "$pr_t"; } || continue
        fi
        # Its compose project is the one its folder records before any compose command names it.
        check_project "$pr_p"
        pr_why=
        if [ -n "${2-}" ]; then
            [ "$pr_n" = 0 ] || pr_why="it restarts to load the tokens kept for the link, put back"
        else
            [ "$pr_n" = 0 ] || pr_why="a token the link needs is made inside it"
        fi
        [ -z "$pr_j" ] || pr_why="${pr_why:+$pr_why, and }$pr_t starts on its compose network"
        # The services its mints run in; a link that only joins needs any of its services.
        pr_ss='' pr_m=0
        while [ "$pr_m" -lt "$pr_n" ]; do
            pr_x=$(cat_get "$pr_at.mint.$pr_m.service")
            in_list "$pr_x" "$pr_ss" || pr_ss="$pr_ss $pr_x"
            pr_m=$((pr_m + 1))
        done
        [ -n "$pr_ss" ] || pr_ss=-
        for pr_x in $pr_ss; do
            [ "$pr_x" != - ] || pr_x=
            pr_up=$(CI_CAPTURE=1 compose_in "$pr_p" ps -q --status running ${pr_x:+"$pr_x"} </dev/null 2>/dev/null) || pr_up=
            [ -z "$(printf '%s' "$pr_up" | tr -d '[:space:]')" ] || continue
            pr_what="its service $pr_x is not running"
            [ -n "$pr_x" ] || pr_what="none of its services is running"
            die "$pr_t: its link to $pr_p${2:+, which this removal puts back in place,} needs $pr_p running ($pr_why), but $pr_what (it was stopped, or taken down with 'docker compose down'); nothing was changed. Start it with 'docker compose -p $(link_project "$pr_p") up -d${pr_x:+ $pr_x}' in $(expand "$(tf "$pr_p" compose.dir)" "$pr_p"), then run this again"
        done
    done <"$TMP/links.pr"
}

# degraded SET [check]: one line per soft link whose partner is not in SET (or runs inside the
# dashboard stack, out of reach of a tool beside it). A tool and a partner the dashboard stack
# both run are linked by the stack itself, whether the partner was picked or not: its container
# runs. With "check", instead, one line per link set up by hand (catalog "manual") with both in
# place: a step to check, not a link known to be down. A partner that is gone while the tool's
# own settings still name it (catalog "stale": its key set in the tool's env_file) gets that
# link's "stale" text instead of "without": the tool still calls it.
degraded() {
    all_links >"$TMP/links.dg"
    while IFS="$TAB" read -r dg_t dg_p dg_at; do
        if in_list "$dg_t" "$1"; then
            dg_w=$(cat_get "$dg_at.without")
            if ! in_list "$dg_p" "$1" && ! { in_dashboard "$dg_t" "$1" && in_dashboard "$dg_p" "$1"; }; then
                [ "${2-}" != check ] || continue
                dg_sk=$(cat_get "$dg_at.stale.key" || :)
                dg_tf=$(tf "$dg_t" env_file)
                if [ -n "$dg_sk" ] && [ -n "$dg_tf" ] && ! in_dashboard "$dg_t" "$1" &&
                    [ -n "$(env_value "$(expand "$dg_tf" "$dg_t")" "$dg_sk")" ]; then
                    printf '  %s still names %s (%s is set in %s): %s\n' "$dg_t" "$dg_p" "$dg_sk" "$(expand "$dg_tf" "$dg_t")" "$(expand "$(cat_get "$dg_at.stale.text")" "$dg_t")"
                else
                    printf '  %s without %s: %s\n' "$dg_t" "$dg_p" "$dg_w"
                fi
            elif ! in_list "$dg_p" "$1"; then
                :
            elif in_dashboard "$dg_p" "$1" && ! in_dashboard "$dg_t" "$1" && has_env_links "$dg_t"; then
                [ "${2-}" != check ] || continue
                printf '  %s is not wired to %s, which runs inside the dashboard stack: %s\n' "$dg_t" "$dg_p" "$dg_w"
            elif [ "${2-}" = check ] && ! in_dashboard "$dg_p" "$1" && ! in_dashboard "$dg_t" "$1" &&
                [ -n "$(cat_get "$dg_at.manual")" ]; then
                # Both installed is not both connected: a link marked manual is set up by hand
                # (catalog "manual" says how) until a release wires it, and whether it was is
                # not something the picker can see.
                printf '  %s and %s are linked by hand (the picker cannot tell whether it is done): %s\n' "$dg_t" "$dg_p" "$(expand "$(cat_get "$dg_at.manual")" "$dg_t")"
            fi
        fi
    done <"$TMP/links.dg"
}

# with_deps IDS: IDS plus everything they need, dependencies first.
wd_add() {
    in_list "$1" "$wd_out" && return 0
    in_list "$1" "$wd_seen" && die "catalog: a dependency cycle through $1"
    wd_seen="$wd_seen $1"
    for wd_r in $(tf_list "$1" requires); do
        wd_add "$wd_r"
    done
    wd_out="$wd_out $1"
}
with_deps() {
    wd_out=
    for wd_id in $1; do
        wd_seen=
        wd_add "$wd_id"
    done
    printf '%s' "${wd_out# }"
}

check_known() {
    tool_idx "$1" >/dev/null ||
        usage_error "unknown tool '$1'. The tools are: $(printf '%s' "$ALL_IDS" | tr '\n' ' ') (see --list)"
}

# check_ids IDS: every id is in the catalog and can be installed.
check_ids() {
    for ck_id in $1; do
        check_known "$ck_id"
        if [ "$(tf "$ck_id" status)" = coming-soon ]; then
            usage_error "$ck_id is coming soon and cannot be installed yet: $(tf "$ck_id" reason)"
        fi
    done
}

# blocked IDS: the ids that cannot be installed yet (coming soon).
blocked() {
    for bl_id in $1; do
        [ "$(tf "$bl_id" status)" = coming-soon ] && printf '%s ' "$bl_id"
    done
    return 0
}

# confirm QUESTION: yes with --yes or a dry run; ask on a terminal; refuse without one.
confirm() {
    if [ "$YES" = 1 ] || [ "$DRY" = 1 ]; then
        return 0
    fi
    [ -t 0 ] || usage_error "there is no terminal to ask on, so nothing was changed: add --yes to go ahead"
    printf '%s [Y/n] ' "$1"
    IFS= read -r cf_answer || cf_answer=n
    case $cf_answer in
        '' | y | Y | yes | YES | Yes) return 0 ;;
    esac
    say "Nothing was changed."
    exit 0
}

install_tools() {
    it_want=$(with_deps "$1")
    it_new='' it_have='' it_bundled='' it_own=''
    for it_id in $it_want; do
        if is_present "$it_id"; then
            it_have="$it_have $it_id"
        else
            it_new="$it_new $it_id"
        fi
    done
    for it_id in $it_new; do
        if in_dashboard "$it_id" "$it_new"; then
            it_bundled="$it_bundled $it_id"
        else
            it_own="$it_own $it_id"
        fi
    done
    it_own=${it_own# }
    it_after="$(tr '\n' ' ' <"$WSTATE") $it_own $it_bundled"

    [ -z "$it_have" ] || say "Already installed:$it_have"
    [ -z "$it_bundled" ] || say "Provided by the dashboard stack:$it_bundled"
    if [ -z "$it_own" ]; then
        if [ -z "$it_bundled" ] && [ "${ADOPTED:-0}" = 0 ]; then
            # A run that recorded the dashboard and then stopped at a tool that did not start
            # again with its stack overlay put that file back (sync_overlays), and one that
            # stopped at a token a link makes left it unmade (mint_links): the same command
            # goes on from there. A dry run of each, quiet, in a subshell, says whether one is
            # pending.
            it_ovp=$(DRY=1 sync_overlays "$(dash_on)" 2>/dev/null)
            it_mip=$(DRY=1 mint_links 2>/dev/null)
            it_alp=
            if alerts_joined && [ "$(alerts_held)" = none ]; then it_alp=1; fi
            if [ -n "$it_ovp" ] || [ -n "$it_mip" ] || [ -n "$it_alp" ]; then
                [ -z "$it_ovp" ] || say "Nothing to install, but a stack overlay is not up to date (a run before this one stopped there)."
                [ -z "$it_mip" ] || say "Nothing to install, but a token a link makes is not made yet (a run before this one stopped there, or a tool lost it from its links block)."
                [ -z "$it_alp" ] || say "Nothing to install, but the dashboard has no token to read AgentXDR's alerts with, or one that AgentXDR may not know."
                partners_running ""
                confirm "Bring it up to date and start its tool again?"
                [ -z "$it_mip" ] || mint_links
                [ -z "$it_ovp" ] || sync_overlays "$(dash_on)"
                connect_alerts
                [ "$DRY" = 0 ] || say "Dry run: nothing was changed."
                return 0
            fi
            say "Nothing to install."
            return 0
        fi
        [ "${ADOPTED:-0}" = 0 ] || it_bundled="${it_bundled:- dashboard}"
        # connect_alerts, below, restarts AgentXDR unless the dashboard holds its token.
        it_alr=
        if alerts_joined && ! tool_stopped dashboard && [ "$(alerts_held)" != held ]; then
            it_alr="; AgentXDR may restart too, to give the dashboard its alerts"
        fi
        confirm "Count$it_bundled as installed (the dashboard restarts to show it$it_alr)?"
        save_adopted
        for it_id in $it_bundled; do
            [ "$it_id" = dashboard ] || pick_add "$it_id"
        done
        sync_tools_env
        sync_overlays "$(dash_on)"
        connect_alerts
        say "Now counted as installed (the dashboard no longer shows them as Not installed):$it_bundled"
        return 0
    fi
    # A tool that joins the dashboard stack's network (a stack overlay) starts after the stack,
    # which makes that network: the dashboard goes first.
    if in_list dashboard "$it_own"; then
        it_join=0
        for it_id in $it_own; do
            [ -z "$(tf "$it_id" stack_overlay.file)" ] || it_join=1
        done
        if [ "$it_join" = 1 ]; then
            it_rest=
            for it_id in $it_own; do
                [ "$it_id" = dashboard ] || it_rest="$it_rest $it_id"
            done
            it_own="dashboard$it_rest"
        fi
    fi
    # A tool that joins a partner's compose network (a link's "join") starts after the partner,
    # whose start makes that network: the partner, with what it needs, goes first (after the
    # dashboard).
    it_lead=
    for it_id in $it_own; do
        for it_p in $(join_partners "$it_id"); do
            ! in_list "$it_p" "$it_own" || it_lead="$it_lead $it_p"
        done
    done
    if [ -n "$it_lead" ]; then
        it_lead=$(with_deps "$it_lead")
        it_first='' it_rest=
        for it_id in $it_own; do
            if [ "$it_id" = dashboard ]; then
                it_first="dashboard$it_first"
            elif in_list "$it_id" "$it_lead"; then
                it_first="$it_first $it_id"
            else
                it_rest="$it_rest $it_id"
            fi
        done
        it_own=$(printf '%s' "$it_first$it_rest" | sed 's/^ *//')
    fi
    say "To install: $it_own"
    it_deg=$(degraded "$it_after")
    if [ -n "$it_deg" ]; then
        say "Soft links not in place (the install still succeeds):"
        say "$it_deg"
    fi
    it_chk=$(degraded "$it_after" check)
    if [ -n "$it_chk" ]; then
        say "Soft links to check (set up by hand):"
        say "$it_chk"
    fi
    preflight "$it_own"
    core_checks "$it_own"
    install_needs "$it_own"
    release_files "$it_own"
    # An overlay's release file is needed only where this run makes the overlay: for the tools
    # about to be installed, and for every tool when the dashboard comes in this run (installed
    # or counted in). A tool already joined keeps the file it has.
    it_ovl=$it_own
    if in_list dashboard "$it_own" || [ "${ADOPTED:-0}" = 1 ]; then
        it_ovl=$it_after
    fi
    overlay_files "$it_ovl" "$it_after"
    partners_running "$it_own"
    if in_list dashboard "$it_after" && in_list agentxdr "$it_after"; then
        say "The dashboard gets a read-only token for AgentXDR's alerts, unless it holds one; AgentXDR makes it, then restarts."
    fi
    confirm "Install $(printf '%s' "$it_own" | wc -w | tr -d ' ') tool(s)?"
    pool_preflight "$it_own"
    save_adopted
    ensure_home_id "$it_own"

    # A tool that joins the stack's network, added to a dashboard installed before, needs that
    # network now: the stack may have been stopped, or taken down (docker compose down removes
    # it), since. As in repair_tool, the stack is started first (up -d starts what is stopped
    # and recreates only what changed), before any of the tool's files are touched.
    if ! in_list dashboard "$it_own" && [ "$(dash_on)" = 1 ]; then
        it_join=
        for it_id in $it_own; do
            [ -z "$(tf "$it_id" stack_overlay.file)" ] || it_join="$it_join $it_id"
        done
        if [ -n "$it_join" ]; then
            write_tools_env || :
            compose_in dashboard up -d ||
                die "dashboard: starting the stack, whose network$it_join joins, failed; nothing else was changed. Run 'docker compose --env-file $STACK_ENV --env-file tools.env up -d' in $STACK_DIR to see why"
        fi
    fi

    FRESH=$it_own
    # The dashboard reads tools.env when it starts, so it is written first, with the tools about
    # to be installed counted in (run_steps: every compose command of the stack names it).
    if in_list dashboard "$it_own"; then
        write_tools_env "$it_own $it_bundled" || :
    fi
    # Fetch every source and write every .env first, so a link can copy a partner's token
    # before either tool starts.
    for it_id in $it_own; do
        # A service's compose folder there before this run is one a removal kept, with its data
        # (kept_project).
        if records_project "$it_id" && [ -d "$(expand "$(tf "$it_id" compose.dir)" "$it_id")" ]; then
            : >"$TMP/kept.$it_id"
        fi
        fetch_source "$it_id"
        prepare_env "$it_id"
    done
    for it_id in $it_own; do
        wire "$it_id" "$it_own"
    done
    for it_id in $it_own; do
        say "Installing $it_id ($(tf "$it_id" title))"
        case $(tf "$it_id" kind) in
            plugin)
                ensure_marketplace
                run_in "$HERE" claude plugin install "$(tf "$it_id" plugin)@$MP_NAME" ||
                    die "$it_id: 'claude plugin install' failed. What installed before it is kept; run the same command again to go on"
                ;;
            core) install_core "$it_id" ;;
            *)
                # Its overlay is in place before its own install starts it.
                sync_overlay "$it_id" "$(dash_on "$it_after")"
                it_ovc=$OVERLAY_CHANGED
                if ! run_steps "$it_id"; then
                    # It never counts as installed, so no later run (--remove dashboard) detaches
                    # it: its new overlay goes back to what was there, and a container its install
                    # started joined by it is started again without it (overlay_rollback).
                    [ "$it_ovc" = 0 ] || [ "$DRY" = 1 ] || overlay_rollback "$it_id"
                    die "$it_id: its install failed. What installed before it is kept; run the same command again to go on"
                fi
                # The project its install started it in, for its later compose commands. A
                # record kept from an earlier install (run_steps started it there) stays.
                if [ "$DRY" = 0 ] && records_project "$it_id" && [ ! -f "$PROJECTS/$it_id" ]; then
                    it_proj=$(install_project "$it_id") ||
                        die "$it_id: it installed, but 'docker compose config' in its folder could not say which compose project it runs in; write that project's name to $PROJECTS/$it_id (one line) and run the same command again to go on"
                    write_project "$it_id" "$it_proj" ||
                        die "$it_id: it installed, but $PROJECTS/$it_id, which records its compose project, could not be written; run the same command again to go on"
                fi
                ;;
        esac
        state_add "$it_id"
        it_note=$(tf "$it_id" note)
        [ -z "$it_note" ] || say "  $it_id: $(expand "$it_note" "$it_id")"
    done
    # Every tool is running now, so a partner can make the tokens its links need.
    mint_links
    rewire_installed
    sync_overlays "$(dash_on)"
    for it_id in $it_bundled; do
        pick_add "$it_id"
    done
    sync_tools_env
    connect_alerts
    if [ "$DRY" = 1 ]; then
        say "Dry run: nothing was changed."
    else
        say "Installed: $it_own"
    fi
}

# ---------------------------------------------------------------------------------------------
# bulletproof-core in another tool (kind "core"): one release wheel, checked against the
# catalog's sha256. Each entry changes another program's setup, so it is picked one by one (by name,
# or ticked in the checklist): never in the recommended set or in "all", and the dashboard is not told about it.
#   core_for codex: the wheel is unpacked into the tool's folder, and one PreToolUse group is
#     appended to Codex's hooks.json. $dir/target records that file, "added", the Python in the
#     hooks, and the wheel's file name.
#   core_for langgraph | openai-agents: the wheel is installed with pip into the Python that
#     BP_CORE_PYTHON names. $dir/target records that Python, whether the package was
#     added here or found there, its version, and the wheel's file name.

CORE_POLICIES='destructive_action_guard self_kill_guard credential_write_guard'

# The edit of hooks.json: check | add | remove, FILE, our hook script, the Python to run it with,
# and the policies. "check" and a file already as wanted write nothing. It prints what it did.
# Ours is a PreToolUse group exactly as this writes it; one that differs at all is the user's.
# Our group goes last and nothing else moves, since Codex keys the trust of a hook by its place.
# shellcheck disable=SC2016
CORE_HOOKS_PY='
import json, os, shlex, shutil, sys, tempfile
action, path, script, python = sys.argv[1:5]
def stop(why):
    sys.exit("%s %s; it was not changed" % (path, why))
def once(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a key is given twice in one object")
    return dict(pairs)
real = os.path.realpath(path)
def read():
    if not os.path.lexists(path):
        return None
    with open(real, "rb") as f:
        return f.read()
doc, seen = {}, None
if os.path.lexists(path):
    try:
        seen = read()
        doc = json.loads(seen.decode("utf-8"), object_pairs_hook=once)
    except (OSError, ValueError) as e:
        stop("cannot be read as JSON (%s)" % e)
hooks = doc.get("hooks", {}) if isinstance(doc, dict) else None
groups = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
if not isinstance(groups, list) or not all(isinstance(g, dict) and isinstance(g.get("hooks", []), list) for g in groups):
    stop("does not have the form of a Codex hooks file")
ours = {"matcher": "*", "hooks": [
    {"type": "command", "timeout": 60,
     "command": " ".join(shlex.quote(a) for a in (python, "-I", script, p, "--hook-event", "PreToolUse"))}
    for p in sys.argv[5:]]}
if action == "check":
    sys.exit(0)
if (action == "add") == (ours in groups):
    print("unchanged")
    sys.exit(0)
if action == "add":
    groups.append(ours)
    hooks["PreToolUse"] = groups
    doc["hooks"] = hooks
    print("added")
else:
    moved = groups[-1] != ours
    groups[:] = [g for g in groups if g != ours]
    if not groups:
        del hooks["PreToolUse"]
    if not hooks:
        del doc["hooks"]
    print("removed, later hooks shifted" if moved else "removed")
fd, new = tempfile.mkstemp(dir=os.path.dirname(real), prefix=".hooks.json.")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    if os.path.exists(real):
        shutil.copymode(real, new)
    # A save by another program between this read and the replace below would still be lost.
    # Codex has no lock to take for this file, so that small gap stays.
    if read() != seen:
        sys.exit("%s was changed by another program just now, and is left as that program wrote it; run the same command again" % path)
    os.replace(new, real)
except BaseException:
    os.unlink(new)
    raise
'

# codex_hooks ACTION FILE PYTHON HOOK_PYTHON: run that edit with PYTHON for our hook script, as
# HOOK_PYTHON runs it.
codex_hooks() {
    # shellcheck disable=SC2086
    "$3" -I -c "$CORE_HOOKS_PY" "$1" "$2" "$(tool_dir core-codex)/lib/bulletproof_core/adapters/codex_hook.py" "$4" $CORE_POLICIES
}

# Takes the files of WHEEL out of the folder lib beside it, with the bytecode Python made of them,
# and each of their folders that is empty then. Any other file stays.
# shellcheck disable=SC2016
CORE_UNPACK_PY='
import glob, os, sys, zipfile
whl = sys.argv[1]
lib = os.path.join(os.path.dirname(whl), "lib")
dirs = {lib}
for name in zipfile.ZipFile(whl).namelist():
    path = os.path.join(lib, name)
    folder, base = os.path.split(path)
    cache = os.path.join(folder, "__pycache__")
    found = [path] if os.path.isfile(path) else []
    if base.endswith(".py"):
        found += glob.glob(os.path.join(glob.escape(cache), glob.escape(base[:-2]) + "*.pyc"))
    for f in found:
        os.unlink(f)
    dirs.add(cache)
    while folder != lib:
        dirs.add(folder)
        folder = os.path.dirname(folder)
for d in sorted(dirs, key=len, reverse=True):
    if os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
'

# core_found PYTHON [-I]: the version of bulletproof-core a program run with that Python finds first (""
# when none). Without -I, which hides the packages of pip install --user; from /, so that no
# file of the current folder counts. With -I: the one that "PYTHON -I -m pip uninstall" takes out.
core_found() {
    (cd / && "$1" ${2:+"$2"} -c 'from importlib import metadata as m
try: print(m.version("bulletproof-core"))
except m.PackageNotFoundError: pass')
}

# core_env PYTHON: the folder that Python's pip installs into, which tells one environment from
# another however its Python is named (bin/python, bin/python3); the name when it does not run.
core_env() {
    "$1" -I -c 'import os, sysconfig; print(os.path.realpath(sysconfig.get_path("purelib")))' 2>/dev/null || printf '%s\n' "$1"
}

# core_foreign ID: something in ID's folder when no install of this script is recorded there. A
# run that stopped early leaves at most the wheel.
core_foreign() {
    case $(core_target "$1" 2) in found | added) return 0 ;; esac
    cf_whl=$(tf "$1" install.wheel)
    # shellcheck disable=SC2010
    ls -A "$(tool_dir "$1")" 2>/dev/null | grep -vxF -e "${cf_whl##*/}" -e "${cf_whl##*/}.part" | head -n 1
}

# core_target ID N: line N of what the install of ID recorded ("" when nothing).
core_target() { sed -n "${2}p" "$(tool_dir "$1")/target" 2>/dev/null || :; }

# core_stop WHY: what a core entry needs is not there. A dry run says so and goes on.
core_stop() {
    [ "$DRY" = 1 ] || die "$1; nothing was changed"
    warn "$1 (a real run stops here)"
}
core_python_ok() {
    "$1" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null
}

# core_checks IDS: everything the core entries among IDS need, checked before any change.
core_checks() {
    for cc_id in $1; do
        [ "$(tf "$cc_id" kind)" = core ] || continue
        check_command curl "the core's wheel is downloaded from its release with curl"
        [ -z "$(core_foreign "$cc_id")" ] ||
            core_stop "$cc_id: $(tool_dir "$cc_id") holds files this script did not put there ($(core_foreign "$cc_id")): move that folder away and run this again"
        if [ "$(tf "$cc_id" core_for)" = codex ]; then
            check_command python3 "Codex runs the core's hook with python3"
            cc_py=$(command -v python3) || continue
            core_python_ok "$cc_py" || core_stop "$cc_id: $cc_py is not Python 3.9 or newer"
            if [ ! -d "$CODEX_DIR" ]; then
                core_stop "$cc_id: there is no Codex folder at $CODEX_DIR: start Codex once, or set CODEX_HOME to the folder yours uses"
            else
                codex_hooks check "$CODEX_DIR/hooks.json" "$cc_py" "$cc_py" || core_stop "$cc_id: Codex's hooks.json cannot be edited"
            fi
            continue
        fi
        cc_py=${BP_CORE_PYTHON:-}
        case $cc_py in
            /*) ;;
            *)
                core_stop "$cc_id goes into the Python that runs your program. Name it by its full path: BP_CORE_PYTHON=/path/to/venv/bin/python sh bulletproof-install.sh --add $cc_id"
                continue ;;
        esac
        core_python_ok "$cc_py" || { core_stop "$cc_id: $cc_py does not run, or is not Python 3.9 or newer"; continue; }
        "$cc_py" -I -m pip --version >/dev/null 2>&1 || core_stop "$cc_id: $cc_py has no pip"
        cc_have=$(core_found "$cc_py")
        [ -z "$cc_have" ] || [ "$cc_have" = "$(tf "$cc_id" version)" ] ||
            core_stop "$cc_id: $cc_py already has bulletproof-core $cc_have, and this release installs $(tf "$cc_id" version)"
    done
}

# install_core ID: the wheel is in the tool's folder and checked (fetch_script). Put it to use.
install_core() {
    ic_dir=$(tool_dir "$1")
    ic_url=$(tf "$1" install.wheel)
    ic_name=${ic_url##*/}
    ic_whl=$ic_dir/$ic_name
    if [ "$(tf "$1" core_for)" = codex ]; then
        ic_file=$CODEX_DIR/hooks.json
        if [ "$DRY" = 1 ]; then
            printf '  would unpack it into %s/lib, back up %s if it is there, and add a PreToolUse group to it that runs: %s\n' "$ic_dir" "$ic_file" "$CORE_POLICIES"
            return 0
        fi
        ic_py=$(command -v python3)
        codex_backup "$1" "$ic_file"
        if [ "$(core_target "$1" 1)" = "$ic_file" ]; then
            # A run before this one stopped here, maybe with another python3 in its hooks.
            ic_old=$(core_target "$1" 3)
            [ "$ic_old" = "$ic_py" ] || [ ! -e "$ic_file" ] || codex_hooks remove "$ic_file" "$ic_py" "$ic_old" >/dev/null ||
                die "$1: taking the hooks of an earlier run out of $ic_file failed"
        fi
        # Recorded before the first file is unpacked, so the folder is known as this script's.
        printf '%s\n' "$ic_file" added "$ic_py" "$ic_name" >"$ic_dir/target"
        "$ic_py" -I -m zipfile -e "$ic_whl" "$ic_dir/lib" || die "$1: unpacking $ic_whl failed"
        ic_did=$(codex_hooks add "$ic_file" "$ic_py" "$ic_py") || die "$1: adding the hook to $ic_file failed"
        say "  $1: hook $ic_did in $ic_file ($CORE_POLICIES)"
        say "  $1: Codex does not run the hook yet. Three steps are yours:"
        say "    1. In $CODEX_DIR/config.toml, under [features], set: unified_exec_tty = false"
        say "       (with it on, commands typed into an open terminal reach no hook)"
        say "    2. Start codex, open /hooks and trust the Bulletproof hooks. Codex skips a hook you have not trusted without a warning."
        say "    3. In each project (macOS only for now): PYTHONPATH=$(show_cmd "$ic_dir/lib") $(show_cmd "$ic_py") -m bulletproof_core.adapters.codex check"
        say "       Count on the hook only where this prints 'codex: protected'."
        return 0
    fi
    ic_py=${BP_CORE_PYTHON:-}
    if [ "$DRY" = 1 ]; then
        printf '  would install it with pip into %s, and print the lines to add to your program\n' "${ic_py:-the Python BP_CORE_PYTHON names}"
        return 0
    fi
    ic_ver=$(tf "$1" version)
    if [ -n "$(core_found "$ic_py")" ]; then
        # A package without a record of ours counts as the user's, and is kept on removal.
        [ "$(core_target "$1" 1)" = "$ic_py" ] || printf '%s\n' "$ic_py" found "$ic_ver" "$ic_name" >"$ic_dir/target"
        say "  $1: $ic_py already has bulletproof-core $ic_ver"
    else
        rm -f "$ic_dir/target"
        run_in "$ic_dir" "$ic_py" -I -m pip install --disable-pip-version-check --quiet --no-index --no-deps "$ic_whl" ||
            die "$1: installing the package into $ic_py failed"
        [ "$(core_found "$ic_py")" = "$ic_ver" ] ||
            die "$1: pip reported success, but $ic_py does not find bulletproof-core $ic_ver"
        # Only now: after a pip that failed, a package found later is the user's own.
        printf '%s\n' "$ic_py" added "$ic_ver" "$ic_name" >"$ic_dir/target"
    fi
    say "  $1: the package is there, and your program does not use it yet. This script does not change your program. Add, with your own tools' names:"
    if [ "$(tf "$1" core_for)" = langgraph ]; then
        say '    from bulletproof_core.adapters.langgraph import BulletproofMiddleware'
        say '    guard = BulletproofMiddleware(["destructive_action_guard"], {"your_shell_tool": "shell"})'
        say '    agent = create_agent(model, tools, middleware=[guard])  # after any other middleware'
    else
        say '    from bulletproof_core.adapters.openai_agents import protect'
        say '    agent = protect(agent, ["destructive_action_guard"], category_map={"your_shell_tool": "shell"})'
        say '    # on the finished agent, and again after each change to it'
    fi
    say "    A tool you do not list is not checked by the shell and file policies. If its argument is not called 'command', name it with input_map."
}

# codex_backup ID FILE: a copy of Codex's hooks.json, when there is one, before it is edited.
codex_backup() {
    cb_dir=$BP_HOME/backups/$1-$(date -u +%Y%m%dT%H%M%SZ)
    [ -e "$2" ] || return 0
    make_backup_dir "$cb_dir"
    (umask 077 && cp "$2" "$cb_dir/hooks.json") || die "$1: backing up $2 failed; it was not changed"
    say "  $1: $2 backed up to $cb_dir/hooks.json"
}

# remove_core ID: take out what its install put in, and nothing else.
remove_core() {
    rc_dir=$(tool_dir "$1")
    rc_target=$(core_target "$1" 1)
    rc_how=$(core_target "$1" 2)
    rc_ver=$(core_target "$1" 3) # for Codex: the Python in the hooks
    rc_whl=$(core_target "$1" 4)
    [ -n "$rc_target" ] && [ -n "$rc_ver" ] && [ -n "$rc_whl" ] ||
        die "$1: $rc_dir/target, which records what its install changed, is missing or not complete; nothing was changed"
    rc_codex=0
    [ "$(tf "$1" core_for)" != codex ] || rc_codex=1
    if [ "$rc_codex" = 1 ]; then
        say "Removing $1: its hooks in $rc_target, and $rc_dir"
        check_command python3 "Codex's hooks.json is edited with python3"
        rc_py=$(command -v python3) || rc_py=python3
        [ ! -e "$rc_target" ] || codex_hooks check "$rc_target" "$rc_py" "$rc_ver" || core_stop "$1: $rc_target cannot be edited"
    else
        say "Removing $1: the package in $rc_target if this script added it, and $rc_dir"
        say "  Take its lines out of your program first: the import fails once the package is gone."
    fi
    confirm "Remove $1?"
    if [ "$DRY" = 1 ]; then
        say "Dry run: nothing was changed."
        return 0
    fi
    if [ "$rc_codex" = 1 ] && [ -e "$rc_target" ]; then
        codex_backup "$1" "$rc_target"
        rc_did=$(codex_hooks remove "$rc_target" "$rc_py" "$rc_ver") || die "$1: taking the hooks out of $rc_target failed"
        say "  $1: hooks $rc_did in $rc_target"
        case $rc_did in *shifted) say "  $1: hooks of yours after them moved up. Codex keys trust by a hook's place: open /hooks in codex and trust them again, or it skips them." ;; esac
        ! grep -qF "$rc_dir/lib/" "$rc_target" ||
            warn "$1: a hook you wrote or changed in $rc_target still runs a script in $rc_dir/lib, which goes now. Take that hook out: Codex lets a command through when its hook fails"
    elif [ "$rc_codex" = 0 ] && [ "$rc_how" = added ]; then
        rc_other=
        rc_env=$(core_env "$rc_target")
        for rc_o in $ALL_IDS; do
            [ "$(tf "$rc_o" kind)" = core ] && [ "$(tf "$rc_o" core_for)" != codex ] || continue
            if [ "$rc_o" != "$1" ] && is_installed "$rc_o" && [ "$(core_env "$(core_target "$rc_o" 1)")" = "$rc_env" ]; then
                rc_other=$rc_o
            fi
        done
        if [ -n "$rc_other" ]; then
            rc_o=$(core_target "$rc_other" 1)
            rc_w=$(core_target "$rc_other" 4)
            printf '%s\n' "$rc_o" added "$rc_ver" "$rc_w" >"$(tool_dir "$rc_other")/target"
            say "  $1: kept the package in $rc_target: $rc_other uses it"
        elif [ ! -x "$rc_target" ]; then
            say "  $1: $rc_target is gone, and the package with it"
        elif [ "$(core_found "$rc_target" -I)" != "$rc_ver" ]; then
            say "  $1: $rc_target no longer has the version this script added ($rc_ver); left as it is"
        else
            run_in "$rc_dir" "$rc_target" -I -m pip uninstall --disable-pip-version-check --quiet --yes bulletproof-core ||
                die "$1: taking the package out of $rc_target failed"
        fi
    elif [ "$rc_codex" = 0 ]; then
        say "  $1: kept the package in $rc_target: it was there before"
    fi
    state_del "$1"
    # Only what this script put there, then the folder when nothing else is in it.
    [ "$rc_codex" = 0 ] || "$rc_py" -I -c "$CORE_UNPACK_PY" "$rc_dir/$rc_whl" || warn "$1: not every file in $rc_dir/lib could be removed"
    rm -f "$rc_dir/$rc_whl" "$rc_dir/target"
    rmdir "$rc_dir" 2>/dev/null ||
        say "  $1: kept $rc_dir: it holds files this script did not put there. Move it away before you add $1 again."
    say "Removed $1."
}

# repair_tool ID: --add of a tool that is already installed. For a tool it does not see, the
# dashboard shows one line, "--add ID", and it cannot tell a tool that was never installed from
# one it no longer sees: after a down -v of the stack, Code Hardener's pairing key went with the
# stack's volumes, and its page reads "Not installed". So --add sets the tool up again instead of
# stopping at "already installed":
#   - with the dashboard installed, tools.env is brought up to date and the stack is started
#     with it (docker compose up -d starts what is stopped and recreates only what changed), so
#     every light reads the current list;
#   - a tool the dashboard detects on its own (catalog self_detected: Code Hardener) runs its own
#     install again, which keeps what works and redoes what does not (codehardener-setup.sh
#     keeps a key that works and pairs again when the stack has none).
# Without the dashboard, a tool the dashboard does not detect has no light to put right, and
# nothing is changed.
repair_tool() {
    rp_id=$1
    if [ "$(tf "$rp_id" kind)" = core ]; then
        say "$rp_id is already installed (in $(core_target "$rp_id" 1)); nothing to add."
        return 0
    fi
    rp_self=$(tf "$rp_id" self_detected)
    rp_dash=0
    is_installed dashboard && rp_dash=1
    # A token a link makes that a run before this one did not make (it stopped there, or a
    # tool lost it from its links block) is made now: the same command goes on from there.
    rp_mint=$(DRY=1 mint_links 2>/dev/null)
    # So is a compose.override.yaml a run before this one put back when its tool did not start
    # with it (sync_overlays: a join to a partner's network, say), as on the --tools path.
    rp_ovp=$(DRY=1 sync_overlays "$(dash_on)" 2>/dev/null)
    if [ "$rp_dash" = 0 ] && [ -z "$rp_self" ] && [ -z "$rp_mint" ] && [ -z "$rp_ovp" ]; then
        say "$rp_id is already installed; nothing to add."
        return 0
    fi
    # A tool with a stack overlay is started again in its own folder, joined to the stack: its
    # overlay may be in place while the tool is stopped, or after a start that failed.
    rp_ov=
    [ "$rp_dash" = 0 ] || [ -z "$(tf "$rp_id" stack_overlay.file)" ] || rp_ov=$rp_id
    if [ "$rp_dash" = 0 ] && [ -z "$rp_self" ] && [ -n "$rp_mint" ]; then
        say "$rp_id is already installed; making the tokens links between installed tools need that are not made yet:"
    elif [ "$rp_dash" = 0 ] && [ -z "$rp_self" ]; then
        say "$rp_id is already installed; finishing the links between installed tools a run before this one left undone:"
    else
        say "$rp_id is already installed; setting it up again, so the dashboard sees it:"
    fi
    [ -z "$rp_mint" ] || say "  make each token a link needs that is not made yet (catalog \"mint\"), then restart the tools it concerns"
    [ -z "$rp_ovp" ] || say "  bring each compose.override.yaml that is not up to date up to date (a run before this one stopped there), then start its tool again"
    [ "$rp_dash" = 0 ] || say "  dashboard: bring $TOOLS_ENV up to date and start the stack with it"
    [ -z "$rp_self" ] || say "  $rp_id: run its own install again ($(tf "$rp_id" install.command)), which keeps what works"
    [ -z "$rp_ov" ] || say "  $rp_id: start it with its compose.override.yaml (docker compose up -d in its folder)"
    ! alerts_joined || [ "$(alerts_held)" = held ] ||
        say "  dashboard: give it a read-only token for AgentXDR's alerts, unless it holds one; AgentXDR makes it, then restarts"
    rp_need=
    [ "$rp_dash" = 0 ] || rp_need=dashboard
    [ -z "$rp_self" ] || rp_need="$rp_need $rp_id"
    preflight "$rp_need"
    [ -z "$rp_self" ] || release_files "$rp_id"
    # As in install_tools: an overlay's release file is needed only where this run makes the
    # overlay, the tool set up again, or every tool when the dashboard is counted in now.
    if [ "${ADOPTED:-0}" = 1 ]; then
        overlay_files "$(tr '\n' ' ' <"$WSTATE")" ""
    else
        overlay_files "$rp_id" ""
    fi
    # The project it is started in again is known before any change (resolve_project).
    [ -z "$rp_ov" ] || ! records_project "$rp_ov" || resolve_project "$rp_ov" ||
        die "$rp_id: nothing was changed"
    partners_running ""
    confirm "Set $rp_id up again?"
    save_adopted
    [ -z "$rp_self" ] || ensure_home_id "$rp_id"
    if [ "$rp_dash" = 1 ]; then
        write_tools_env || :
        compose_in dashboard up -d ||
            die "dashboard: starting the stack failed; nothing else was changed. Run 'docker compose --env-file $STACK_ENV --env-file tools.env up -d' in $STACK_DIR to see why"
    fi
    if [ -n "$rp_self" ]; then
        run_steps "$rp_id" ||
            die "$rp_id: its install failed; run the same command again to go on"
    fi
    [ -z "$rp_mint" ] || mint_links
    # sync_overlays starts a tool only when its file changed, so it leaves this one aside.
    FRESH=$rp_ov
    sync_overlays "$(dash_on)"
    if [ -n "$rp_ov" ]; then
        sync_overlay "$rp_id" 1
        compose_in "$rp_id" up -d ||
            die "$rp_id: starting it failed; run 'docker compose up -d' in $(expand "$(tf "$rp_id" compose.dir)" "$rp_id") to see why"
    fi
    connect_alerts
    if [ "$DRY" = 1 ]; then
        say "Dry run: nothing was changed."
    else
        say "Set up again: $rp_id"
    fi
}

# not_installed_ids [ASSUMED]: the tools the dashboard shows as "Not installed", comma-separated:
# every tool the user could have picked (status available) that is not present (nor in ASSUMED,
# the ones about to be installed), except a stack, a core entry (the dashboard has no light for
# it) and a tool the dashboard detects on its own (catalog "self_detected"). A coming-soon tool was never left out: nobody could pick it, and
# the stack may run it anyway, so naming it would grey a container that runs.
not_installed_ids() {
    ni_out=
    for ni_id in $ALL_IDS; do
        [ "$(tf "$ni_id" status)" = available ] || continue
        case $(tf "$ni_id" kind) in stack | core) continue ;; esac
        [ -z "$(tf "$ni_id" self_detected)" ] || continue
        is_present "$ni_id" && continue
        in_list "$ni_id" "${1-}" && continue
        { is_picked "$ni_id" && in_dashboard "$ni_id" "${1-}"; } && continue
        ni_out="$ni_out,$ni_id"
    done
    printf '%s' "${ni_out#,}"
}

# joined_ids [ASSUMED]: the tools beside the stack that the install joins to it (catalog
# "stack_overlay"), comma-separated: each one installed (or in ASSUMED) whose compose files join
# it to the stack's network (stack_joined: an override of the user's that skips the join is not
# counted, and one that makes it is). The dashboard asks only
# these (BP_TOOLS_JOINED, default none), so a list of tools left out that a stack kept from
# before, which never named AgentXDR, does not turn its light on.
joined_ids() {
    jo_out=
    for jo_id in $ALL_IDS; do
        [ -n "$(tf "$jo_id" stack_overlay.file)" ] || continue
        is_present "$jo_id" || in_list "$jo_id" "${1-}" || continue
        stack_joined "$jo_id" || continue
        jo_out="$jo_out,$jo_id"
    done
    printf '%s' "${jo_out#,}"
}

# write_tools_env [ASSUMED]: write tools.env beside the stack's files, which every compose
# command of the dashboard names: BP_TOOLS_NOT_INSTALLED, the tools left out, and
# BP_TOOLS_JOINED, the tools beside the stack joined to it. Returns 1 when the file already said
# that.
write_tools_env() {
    we_ids=$(not_installed_ids "${1-}")
    we_line="BP_TOOLS_NOT_INSTALLED=$we_ids"
    we_joined="BP_TOOLS_JOINED=$(joined_ids "${1-}")"
    if [ -f "$TOOLS_ENV" ] && grep -qxF "$we_line" "$TOOLS_ENV" && grep -qxF "$we_joined" "$TOOLS_ENV"; then
        return 1
    fi
    if [ "$DRY" = 1 ]; then
        printf '  would write %s: %s %s\n' "$TOOLS_ENV" "$we_line" "$we_joined"
        return 0
    fi
    {
        printf '# Written by bulletproof-install.sh, which rewrites it: the tools this install left out,\n'
        printf '# shown as "Not installed" on the dashboard. Every compose command of the stack names it:\n'
        printf '# docker compose --env-file %s --env-file tools.env ...\n' "$STACK_ENV"
        printf '%s\n' "$we_line"
        printf '# The tools beside the stack this install joined to it, which the dashboard asks.\n'
        printf '%s\n' "$we_joined"
    } >"$TOOLS_ENV.new"
    mv "$TOOLS_ENV.new" "$TOOLS_ENV"
    say "  wrote $TOOLS_ENV: ${we_ids:-no tool is left out}"
}

# sync_tools_env: while the dashboard is installed, bring tools.env up to date and, when it
# changed, start the stack again so the dashboard reads it (compose recreates the home app only).
sync_tools_env() {
    is_installed dashboard || return 0
    write_tools_env || return 0
    if tool_stopped dashboard; then
        left_stopped dashboard "tools.env changed"
        return 0
    fi
    compose_in dashboard up -d && return 0
    warn "dashboard: tools.env is up to date, but starting the stack again failed, so its lights still show the old list: run 'docker compose --env-file $STACK_ENV --env-file tools.env up -d' in $STACK_DIR"
    EXIT_CODE=1
}

# The dashboard's AgentXDR page reads AgentXDR's alerts with a token of AgentXDR's reading role,
# auditor (docs/dashboard.md, "AgentXDR's alerts": the same three steps by hand). It is made
# here once AgentXDR is joined to the stack. The value goes through a pipe from the one container
# into the other: never on the screen, in a file here, in an argument or in the environment.
ALERTS_FILE=agentxdr-read-token
# There while the token the dashboard may hold is one AgentXDR does not know: it has not
# restarted since, or it was purged. The next run then makes a new one.
ALERTS_REDO=$BP_HOME/agentxdr-alerts-redo

# alerts_joined: the dashboard and AgentXDR are installed, and AgentXDR is joined to the stack.
alerts_joined() { [ "$(dash_on)" = 1 ] && is_installed agentxdr && stack_joined agentxdr; }

# alerts_held: "held" or "none", whether the home app has that file (never its content), "none"
# too for one to make again (ALERTS_REDO); nothing when the home app is not running. Read-only,
# so a dry run asks too.
alerts_held() {
    # shellcheck disable=SC2016
    ah_has=$(CI_CAPTURE=1 compose_in dashboard exec -T bphome sh -c \
        'if [ -e "$1" ] || [ -L "$1" ]; then echo held; else echo none; fi' \
        sh "/secrets/bphome/$ALERTS_FILE" </dev/null 2>/dev/null) || :
    if [ "$ah_has" = held ] && [ -f "$ALERTS_REDO" ]; then ah_has=none; fi
    printf '%s\n' "$ah_has"
}

# alerts_line: of `agentxdr token create`'s output with a last line "made" (it exited 0), the
# token alone; nothing, and status 3, unless there is exactly one with a token's form. (Another
# status: the store stopped before it read it.)
alerts_line() {
    LC_ALL=C awk '{ sub(/^[ \t\r]+/, ""); sub(/[ \t\r]+$/, ""); last = $0 }
        /^adr_/ { n++; v = $0 }
        END { if (last != "made" || n != 1 || length(v) != 47 || v !~ /^adr_[A-Za-z0-9_-]+$/) exit 3; print v }' 2>/dev/null
}

alerts_off() {
    warn "AgentXDR's alerts are not connected to the dashboard yet: $1. Nothing else is affected; the dashboard's AgentXDR page shows the steps"
}

# connect_alerts: make and store that token, unless the dashboard holds one, and restart
# AgentXDR, which reads its tokens when it starts. A step that fails is one line, never a failed
# run: the page then says "Not connected", or "Refused" until AgentXDR has restarted.
connect_alerts() {
    alerts_joined || return 0
    ! tool_stopped dashboard || return 0
    ca_has=$(alerts_held)
    [ "$ca_has" != held ] || return 0
    ca_name=dashboard-$(date +%Y%m%d-%H%M%S)
    if [ "$DRY" = 1 ]; then
        say "  would connect the dashboard to AgentXDR's alerts, unless it holds a token by then: AgentXDR makes a read-only token (role auditor), piped into the dashboard's secrets (the value is never shown), and restarts"
        # One this run would install has no container yet, so Docker is not asked for its project.
        ! in_list agentxdr "${FRESH:-}" || : >"$TMP/project.agentxdr"
        compose_in agentxdr exec -T agentxdr agentxdr token create --name "$ca_name" --role auditor
        compose_in dashboard run --rm -T --no-deps --entrypoint /opt/bp/lib/secret init --put bphome "$ALERTS_FILE"
        compose_in agentxdr restart agentxdr
        return 0
    fi
    if [ "$ca_has" != none ]; then
        warn "AgentXDR's alerts may not be connected to the dashboard yet: its home app did not answer whether it holds a token, so none was made. Nothing else is affected; the dashboard's AgentXDR page shows the steps"
        return 0
    fi
    say "  dashboard: connecting it to AgentXDR's alerts: AgentXDR makes the read-only token $ca_name (role auditor; the value is not shown), then restarts"
    rm -f "$TMP/alerts.none"
    ca_stored=1
    # With no token the store gets an empty value, which it refuses.
    {
        CI_CAPTURE=1 compose_in agentxdr exec -T agentxdr agentxdr token create --name "$ca_name" --role auditor </dev/null 2>/dev/null &&
            echo made
    } | { alerts_line || [ "$?" != 3 ] || : >"$TMP/alerts.none"; } |
        CI_CAPTURE=1 compose_in dashboard run --rm -T --no-deps --entrypoint /opt/bp/lib/secret init --put bphome "$ALERTS_FILE" >/dev/null 2>&1 ||
        ca_stored=0
    # Until AgentXDR has restarted, also when this run is stopped there.
    [ "$ca_stored" = 0 ] || [ -f "$TMP/alerts.none" ] || touch "$ALERTS_REDO" || :
    if [ -f "$TMP/alerts.none" ]; then
        alerts_off "AgentXDR gave no token of the expected form, so none was stored"
    elif [ "$ca_stored" = 0 ]; then
        alerts_off "the dashboard did not store the token $ca_name, which stays unused in AgentXDR"
    elif ! CI_CAPTURE=1 compose_in agentxdr restart agentxdr </dev/null >/dev/null 2>&1; then
        alerts_off "the token is stored, but AgentXDR did not restart to load it (docker compose restart agentxdr in $(expand "$(tf agentxdr compose.dir)" agentxdr))"
    else
        rm -f "$ALERTS_REDO"
        say "  dashboard: connected to AgentXDR's alerts; they are on its AgentXDR page within about a minute"
    fi
}

# backup_volumes ID DIR: stop the tool, then copy every volume of its compose project into
# DIR/<volume>.tar with docker cp from a container that mounts it (no image needed). The
# project's volumes come from Docker itself (its compose project label), not from the
# containers, so one whose container is gone is still seen: --purge, which deletes them all,
# is refused unless every one was copied. On a failure the tool is started again and nothing
# is removed.
backup_volumes() {
    compose_in "$1" stop || die "$1: stopping it for the backup failed; nothing was removed"
    if [ "$DRY" = 1 ]; then
        printf '  would copy each volume of %s into %s\n' "$1" "$2"
        return 0
    fi
    CI_CAPTURE=1 compose_in "$1" config --format json >"$TMP/config.json" 2>/dev/null ||
        bv_fail "$1" "'docker compose config' failed, so its project and volumes are unknown"
    json_flatten "$TMP/config.json" >"$TMP/config.flat" 2>/dev/null ||
        bv_fail "$1" "'docker compose config' printed something that is not JSON"
    bv_proj=$(awk -F "$TAB" '$1 == "name" { print $2; exit }' "$TMP/config.flat")
    [ -n "$bv_proj" ] || bv_fail "$1" "'docker compose config' names no project"
    docker volume ls -q --filter "label=com.docker.compose.project=$bv_proj" >"$TMP/volumes" ||
        bv_fail "$1" "listing the volumes of $bv_proj failed"
    bv_ids=$(CI_CAPTURE=1 compose_in "$1" ps -a -q) || bv_fail "$1" "listing its containers failed"
    bv_n=0
    for bv_c in $bv_ids; do
        docker inspect --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{.Destination}}{{"\n"}}{{end}}{{end}}' "$bv_c" >"$TMP/mounts" ||
            bv_fail "$1" "reading the mounts of $bv_c failed"
        while read -r bv_v bv_dest; do
            [ -n "$bv_v" ] || continue
            [ -e "$2/$bv_v.tar" ] && continue
            grep -qxF "$bv_v" "$TMP/volumes" || continue
            (umask 077 && docker cp "$bv_c:$bv_dest" - >"$2/$bv_v.tar") || bv_fail "$1" "copying volume $bv_v failed"
            say "  backed up volume $bv_v ($bv_dest) to $2/$bv_v.tar"
            bv_n=$((bv_n + 1))
        done <"$TMP/mounts"
    done
    bv_missing=
    while IFS= read -r bv_v; do
        [ -z "$bv_v" ] || [ -e "$2/$bv_v.tar" ] || bv_missing="$bv_missing $bv_v"
    done <"$TMP/volumes"
    if [ -n "$bv_missing" ] && [ "$PURGE" = 1 ]; then
        bv_fail "$1" "no container is left that mounts$bv_missing, so --purge would delete it unsaved. Start the tool once (docker compose up -d in $(expand "$(tf "$1" compose.dir)" "$1")) and run this again, or remove without --purge"
    fi
    say "  $1: $bv_n volume(s) backed up"
    [ -z "$bv_missing" ] || say "  $1: kept, not backed up (no container mounts it):$bv_missing"
}
make_backup_dir() {
    [ "$DRY" = 0 ] || return 0
    mkdir -p "$1"
    chmod 700 "$BP_HOME" "$BP_HOME/backups" "$1"
}

# backup_settings ID DIR: copy every .env in the tool's folder, and the .env of its compose
# folder when that lies elsewhere (the secrets its kept or backed up data needs: a restored
# database opens only with its own password), into DIR/settings/. A first-run-tokens file left
# in the folder (the broker's --tokens-out file, not yet moved to a vault) is copied too: after
# a purge the node keeps only the tokens' hashes, so it is the last copy.
backup_settings() {
    bs_dir=$(tool_dir "$1")
    bs_cdir=$(expand "$(tf "$1" compose.dir)" "$1")
    case $bs_cdir in "$bs_dir" | "$bs_dir"/*) bs_cdir= ;; esac
    if [ "$DRY" = 1 ]; then
        printf '  would copy each .env and first-run-tokens in %s%s into %s/settings\n' "$bs_dir" "${bs_cdir:+ and $bs_cdir/.env}" "$2"
        return 0
    fi
    bs_n=0
    : >"$TMP/envs"
    [ ! -d "$bs_dir" ] || find "$bs_dir" -name .git -prune -o -type f \( -name .env -o -name first-run-tokens \) -print >"$TMP/envs"
    [ -z "$bs_cdir" ] || [ ! -f "$bs_cdir/.env" ] || printf '%s\n' "$bs_cdir/.env" >>"$TMP/envs"
    while IFS= read -r bs_f; do
        case $bs_f in
            "$bs_dir"/*) bs_rel=${bs_f#"$bs_dir"/} ;;
            *) bs_rel=compose/.env ;;
        esac
        (umask 077 && mkdir -p "$2/settings/$(dirname "$bs_rel")" && cp "$bs_f" "$2/settings/$bs_rel") ||
            bv_fail "$1" "copying $bs_f failed"
        bs_n=$((bs_n + 1))
    done <"$TMP/envs"
    say "  $1: $bs_n settings file(s) with its secrets backed up to $2/settings (mode 0600)"
}

# backup_stack ID DIR: the stack's own backup (README, "Backup, restore, status and doctor"):
# every volume and secret of the install, into its backups volume. With --purge that volume is
# deleted too, so the archive is first copied out into DIR with the stack's own `archive get`.
backup_stack() {
    if [ "$DRY" = 1 ]; then
        compose_in "$1" --profile tools run --rm backup
        [ "$PURGE" = 0 ] || printf '  would copy the archive out with: docker compose ... --profile tools run --rm -T archive get <archive> into %s\n' "$2"
        return 0
    fi
    CI_CAPTURE=1 compose_in "$1" --profile tools run --rm backup >"$TMP/backup.out" 2>&1 || {
        cat "$TMP/backup.out"
        die "$1: the stack's backup failed; nothing was removed"
    }
    cat "$TMP/backup.out"
    if [ "$PURGE" = 0 ]; then
        rm_bdir="the stack's backups volume"
        return 0
    fi
    bs_archive=$(sed -n 's/^bp backup: wrote \([^ /]*\) .*/\1/p' "$TMP/backup.out" | tail -n 1)
    [ -n "$bs_archive" ] || die "$1: the stack's backup did not name its archive, so it cannot be kept outside the volume --purge deletes; nothing was removed"
    make_backup_dir "$2"
    say "  copying $bs_archive out of the backups volume into $2"
    # The archive holds every secret of the install: mode 0600, like the settings copies.
    if ! (umask 077 && CI_CAPTURE=1 compose_in "$1" --profile tools run --rm -T archive get "$bs_archive" >"$2/$bs_archive") ||
        [ ! -s "$2/$bs_archive" ]; then
        die "$1: copying the archive out of the backups volume failed; nothing was removed"
    fi
}

bv_fail() {
    compose_in "$1" start >/dev/null 2>&1 || true
    die "$1: the backup failed ($2); it was started again and nothing was removed"
}

remove_tool() {
    rm_id=$1
    check_known "$rm_id"
    if in_dashboard "$rm_id" && ! is_installed "$rm_id"; then
        [ "$PURGE" = 0 ] ||
            die "$rm_id runs inside the dashboard stack and its data is the stack's: --remove dashboard --purge deletes it with the stack; nothing was changed"
        if ! is_picked "$rm_id"; then
            say "$rm_id is not installed (the dashboard already shows it as Not installed); nothing to remove."
            return 0
        fi
        confirm "Count $rm_id as not installed (its container keeps running; the dashboard restarts to show it)?"
        pick_del "$rm_id"
        sync_tools_env
        say "$rm_id now counts as not installed. Its container keeps running inside the dashboard stack, with its data; --remove dashboard removes the stack."
        return 0
    fi
    if ! is_installed "$rm_id"; then
        say "$rm_id is not installed; nothing to remove."
        return 0
    fi
    rm_users=
    # shellcheck disable=SC2013
    for rm_o in $(cat "$WSTATE"); do
        in_list "$rm_id" "$(tf_list "$rm_o" requires | tr '\n' ' ')" && rm_users="$rm_users $rm_o"
    done
    [ -z "$rm_users" ] || die "$rm_id is needed by$rm_users: remove$rm_users first; nothing was changed"
    rm_kind=$(tf "$rm_id" kind)
    if [ "$rm_kind" = core ]; then
        remove_core "$rm_id"
        return 0
    fi
    rm_bdir=$BP_HOME/backups/$rm_id-$(date -u +%Y%m%dT%H%M%SZ)
    if [ "$PURGE" = 1 ]; then
        say "Removing $rm_id and deleting its data, after a backup"
    else
        say "Removing $rm_id; its data is kept. A backup is taken first"
    fi
    [ "$rm_kind" != stack ] || say "The dashboard stack also runs: $(tf_list "$rm_id" bundles | tr '\n' ' ')"
    mint_notes "$rm_id"
    preflight "$rm_id"
    check_project "$rm_id"
    # The project its backup and its `down` address, known before any change (resolve_project).
    ! records_project "$rm_id" || resolve_project "$rm_id" strict
    # The links the removal puts back in place (the stack goes, so a broker installed on its own
    # is AgentXDR's again): their partners restart to load the tokens kept for them, and their
    # tools start on their networks, so each must be running; asked before any change, against
    # the installed set without the stack (partners_running kept).
    if [ "$rm_kind" = stack ]; then
        rm_ws=$WSTATE
        grep -vxF "$rm_id" "$rm_ws" >"$TMP/wstate.after" || :
        WSTATE=$TMP/wstate.after
        partners_running "" kept
        WSTATE=$rm_ws
    fi
    confirm "Remove $rm_id?"
    case $rm_kind in
        plugin)
            rm_plugin=$(tf "$rm_id" plugin)
            rm_data=$CLAUDE_DIR/plugins/data/$rm_plugin-$MP_NAME
            if [ -d "$rm_data" ]; then
                make_backup_dir "$rm_bdir"
                run_in "$CLAUDE_DIR/plugins/data" tar -cf "$rm_bdir/$rm_plugin-$MP_NAME.tar" "$rm_plugin-$MP_NAME" ||
                    die "$rm_id: backing up $rm_data failed; nothing was removed"
            else
                say "  $rm_id has no data folder ($rm_data); there is nothing to back up"
            fi
            if [ "$PURGE" = 1 ]; then
                run_in "$HERE" claude plugin uninstall "$rm_plugin@$MP_NAME" || die "$rm_id: 'claude plugin uninstall' failed"
            else
                run_in "$HERE" claude plugin uninstall --keep-data "$rm_plugin@$MP_NAME" || die "$rm_id: 'claude plugin uninstall' failed"
            fi
            ;;
        *)
            if [ "$(tf "$rm_id" backup)" = tools-profile ]; then
                # Its compose commands name tools.env, so it has to be there.
                write_tools_env || :
                backup_stack "$rm_id" "$rm_bdir"
            else
                make_backup_dir "$rm_bdir"
                backup_volumes "$rm_id" "$rm_bdir"
                backup_settings "$rm_id" "$rm_bdir"
            fi
            # A tool joined to the stack's network leaves it first, so the stack's `down` can
            # remove the network; so does a tool joined to this one's compose network (a link's
            # "join").
            if [ "$rm_kind" = stack ]; then
                sync_overlays 0
            else
                LEAVING=$rm_id
                sync_overlays "$(dash_on)"
                LEAVING=
            fi
            if [ "$PURGE" = 1 ]; then
                compose_in "$rm_id" down -v || die "$rm_id: 'docker compose down -v' failed"
            else
                compose_in "$rm_id" down || die "$rm_id: 'docker compose down' failed"
            fi
            # Its own compose.override.yaml (the one this script wrote; never the user's) goes
            # with it: kept, a later `docker compose up -d` in that folder would look for the
            # stack's network after the dashboard has gone.
            if [ "$rm_kind" != stack ] && has_overlay "$rm_id"; then
                rm_ov=$(overlay_target "$rm_id")
                if [ -f "$rm_ov" ] && [ "$(head -n 1 "$rm_ov")" = "$OVERLAY_MARK" ]; then
                    if [ "$DRY" = 1 ]; then
                        printf '  would remove %s (%s is removed)\n' "$rm_ov" "$rm_id"
                    else
                        rm -f "$rm_ov"
                        say "  $rm_id: removed $rm_ov"
                    fi
                fi
            fi
            ;;
    esac
    state_del "$rm_id"
    # Its project record goes with its data: kept with the volumes, a later --add starts it
    # again in that project (run_steps), and deleted with them on --purge.
    if [ "$PURGE" = 1 ]; then
        [ "$DRY" = 1 ] || rm -f "$PROJECTS/$rm_id"
    elif records_project "$rm_id"; then
        say "  kept $PROJECTS/$rm_id: a later --add $rm_id starts it again in the compose project of its kept data"
    fi
    if [ "$rm_kind" = stack ]; then
        # What the stack ran goes with it, and so do the picks among it.
        for rm_b in $(tf_list "$rm_id" bundles); do
            pick_del "$rm_b"
        done
    fi
    # Before its folder goes: a minted token its links block still holds is kept for a partner
    # still installed (purge_kept).
    [ "$PURGE" = 0 ] || purge_kept "$rm_id"
    if [ -n "$(tf "$rm_id" repo)$(tf "$rm_id" install.script)" ]; then
        rm_dir=$(tool_dir "$rm_id")
        if [ "$PURGE" = 0 ]; then
            say "  kept $rm_dir: its .env holds the secrets of the kept data"
        elif [ "$DRY" = 1 ]; then
            printf '  would delete %s\n' "$rm_dir"
        elif [ -d "$rm_dir" ]; then
            rm -rf "$rm_dir"
            say "  deleted $rm_dir"
        fi
    fi
    FRESH=
    # A link this removal puts back in place (the dashboard goes, so a broker installed on its
    # own is AgentXDR's again) gets back the tokens kept when it left; a link it takes away
    # keeps its tokens (wire), except the ones a purged partner made.
    [ "$PURGE" = 0 ] || PURGED=$rm_id
    # The purged AgentXDR knew the dashboard's token; a new one would refuse it. A dashboard
    # removed earlier may still hold it in its kept data, out of reach here: ALERTS_REDO.
    if [ "$PURGE" = 1 ] && [ "$rm_id" = agentxdr ]; then
        [ "$DRY" = 1 ] || touch "$ALERTS_REDO" || :
        if [ "$(dash_on)" = 1 ]; then
            say "  dashboard: its token for AgentXDR's alerts goes too, so a later --add agentxdr makes a new one"
            compose_in dashboard run --rm -T --no-deps --entrypoint /bin/rm init -f "/secrets/bphome/$ALERTS_FILE" </dev/null ||
                warn "dashboard: its token for the AgentXDR that was removed is still there; a later --add agentxdr replaces it"
        fi
    fi
    mint_links kept
    rewire_installed
    # Every tool's overlay again, the stack's removal too: a link it put back in place (AgentXDR
    # to a broker installed on its own) joins that partner's network again. Its tool is no
    # longer installed, so a failed start is retried with --add of the tool that did not start.
    SY_ADD=1 sync_overlays "$(dash_on)"
    sync_tools_env
    rm_deg=$(degraded "$(tr '\n' ' ' <"$WSTATE")")
    if [ -n "$rm_deg" ]; then
        say "Soft links not in place:"
        say "$rm_deg"
    fi
    rm_chk=$(degraded "$(tr '\n' ' ' <"$WSTATE")" check)
    if [ -n "$rm_chk" ]; then
        say "Soft links to check (set up by hand):"
        say "$rm_chk"
    fi
    if [ "$DRY" = 1 ]; then
        say "Dry run: nothing was changed."
    else
        say "Removed $rm_id. Backup: $rm_bdir"
    fi
}

list_tools() {
    lt_rec=$(cat_list profiles.recommended | tr '\n' ' ')
    say "Bulletproof tools (* = in the recommended set). Install: --tools a,b,c, --profile recommended|all, or no option for a checklist."
    for lt_id in $ALL_IDS; do
        lt_mark=' '
        in_list "$lt_id" "$lt_rec" && lt_mark='*'
        lt_extra=
        lt_req=$(tf_list "$lt_id" requires | tr '\n' ' ')
        [ -z "$lt_req" ] || lt_extra=" (needs ${lt_req% })"
        if [ "$(tf "$lt_id" status)" = coming-soon ]; then
            lt_extra="$lt_extra (coming soon: $(tf "$lt_id" reason))"
        fi
        printf '%s %-22s %-13s %s%s\n' "$lt_mark" "$lt_id" "$(status_of "$lt_id")" "$(tf "$lt_id" description)" "$lt_extra"
    done
}

# ---------------------------------------------------------------------------------------------
# The checklist. The recommended set starts ticked, including a recommended tool that cannot
# be installed yet: that one can be unticked, and the list will not install while it is ticked,
# so it is never dropped without the user seeing why.

recommended_sel() {
    for rs_id in $(cat_list profiles.recommended); do
        is_present "$rs_id" || printf ' %s' "$rs_id"
    done
}

picker() {
    pk_sel=$(recommended_sel)
    pk_msg=
    while :; do
        say ""
        say "Bulletproof: tick the tools to install. Each installs on its own; any mix works."
        pk_n=0
        for pk_id in $ALL_IDS; do
            pk_n=$((pk_n + 1))
            pk_line=$(tf "$pk_id" description)
            if is_installed "$pk_id"; then
                pk_box='[=]' pk_line="installed: $pk_line"
            elif is_present "$pk_id"; then
                pk_box='[=]' pk_line="in the dashboard: $pk_line"
            elif in_list "$pk_id" "$pk_sel"; then
                pk_box='[x]'
            elif [ "$(tf "$pk_id" status)" = coming-soon ]; then
                pk_box=' - '
            else
                pk_box='[ ]'
            fi
            [ "$(tf "$pk_id" status)" = available ] || pk_line="coming soon: $pk_line"
            if in_dashboard "$pk_id" && ! is_present "$pk_id"; then
                pk_line="runs in the dashboard, left out: $pk_line"
            fi
            pk_req=$(tf_list "$pk_id" requires | tr '\n' ' ')
            [ -z "$pk_req" ] || pk_line="$pk_line (needs ${pk_req% })"
            printf '  %s %2d  %-20s %s\n' "$pk_box" "$pk_n" "$(tf "$pk_id" title)" "$pk_line"
        done
        say "Type numbers to tick or untick (e.g. 3 7), a = all, n = none, r = recommended,"
        say "Enter = install the ticked tools, q = quit."
        [ -z "$pk_msg" ] || say "$pk_msg"
        pk_msg=
        printf '> '
        IFS= read -r pk_in || {
            say ""
            die "the input ended before a choice was made; nothing was changed"
        }
        case $pk_in in
            '')
                pk_block=$(blocked "$pk_sel")
                if [ -n "$pk_block" ]; then
                    for pk_id in $pk_block; do
                        pk_msg="$pk_msg$(tf "$pk_id" title) is ticked but cannot be installed yet: $(tf "$pk_id" reason). Untick it (its number) to install the others. "
                    done
                    continue
                fi
                break
                ;;
            q | Q)
                say "Nothing was changed."
                exit 0
                ;;
            a | A)
                pk_sel=
                for pk_id in $ALL_IDS; do
                    if [ "$(tf "$pk_id" kind)" = core ]; then
                        [ "$(tf "$pk_id" status)" = coming-soon ] || pk_msg="The core entries change another tool's setup, so 'a' leaves them out: tick them by number."
                        continue
                    fi
                    [ "$(tf "$pk_id" status)" = available ] && ! is_present "$pk_id" && pk_sel="$pk_sel $pk_id"
                done
                ;;
            n | N) pk_sel= ;;
            r | R) pk_sel=$(recommended_sel) ;;
            *)
                for pk_tok in $(printf '%s' "$pk_in" | tr ',' ' '); do
                    case $pk_tok in
                        *[!0-9]*)
                            pk_msg="'$pk_tok' is not a number in the list."
                            continue
                            ;;
                    esac
                    pk_id=
                    [ "$pk_tok" -lt 1 ] || pk_id=$(printf '%s\n' "$ALL_IDS" | sed -n "${pk_tok}p")
                    if [ -z "$pk_id" ]; then
                        pk_msg="$pk_tok is not a number in the list."
                    elif is_present "$pk_id"; then
                        pk_msg="$(tf "$pk_id" title) is already installed (--remove $pk_id removes it)."
                    elif in_list "$pk_id" "$pk_sel"; then
                        # Untick it and everything ticked that needs it.
                        pk_new=
                        for pk_o in $pk_sel; do
                            [ "$pk_o" = "$pk_id" ] && continue
                            in_list "$pk_id" "$(with_deps "$pk_o")" && continue
                            pk_new="$pk_new $pk_o"
                        done
                        pk_sel=$pk_new
                    elif [ "$(tf "$pk_id" status)" = coming-soon ]; then
                        pk_msg="$(tf "$pk_id" title) is coming soon: $(tf "$pk_id" reason)."
                    else
                        for pk_o in $(with_deps "$pk_id"); do
                            in_list "$pk_o" "$pk_sel" || is_present "$pk_o" || pk_sel="$pk_sel $pk_o"
                        done
                    fi
                done
                ;;
        esac
    done
    if [ -z "$pk_sel" ]; then
        say "Nothing is ticked; nothing was changed."
        exit 0
    fi
    PICKED=$pk_sel
}

# ---------------------------------------------------------------------------------------------
# The command line.

EXIT_CODE=0
ACTION='' ACTION_FLAG='' TOOLS_ARG='' PROFILE='' TARGET='' YES=0 PURGE=0 DRY=0
set_action() {
    if [ -n "$ACTION" ] && [ "$ACTION_FLAG" != "$2" ]; then
        usage_error "$2 cannot be combined with $ACTION_FLAG"
    fi
    ACTION=$1 ACTION_FLAG=$2
}
need_value() {
    [ "$2" -ge 2 ] || usage_error "$1 needs a value"
}
while [ "$#" -gt 0 ]; do
    case $1 in
        --tools) need_value "$1" "$#"; set_action install --tools; TOOLS_ARG=$2; shift ;;
        --tools=*) set_action install --tools; TOOLS_ARG=${1#*=} ;;
        --profile) need_value "$1" "$#"; set_action install --profile; PROFILE=$2; shift ;;
        --profile=*) set_action install --profile; PROFILE=${1#*=} ;;
        --add) need_value "$1" "$#"; set_action add --add; TARGET=$2; shift ;;
        --add=*) set_action add --add; TARGET=${1#*=} ;;
        --remove) need_value "$1" "$#"; set_action remove --remove; TARGET=$2; shift ;;
        --remove=*) set_action remove --remove; TARGET=${1#*=} ;;
        --purge) PURGE=1 ;;
        --list) set_action list --list ;;
        --dry-run) DRY=1 ;;
        --yes | -y) YES=1 ;;
        -h | --help)
            usage
            exit 0
            ;;
        *) usage_error "unknown option '$1'" ;;
    esac
    shift
done
[ "$PURGE" = 0 ] || [ "$ACTION" = remove ] || usage_error "--purge goes with --remove only"

load_catalog
load_state

case $ACTION in
    list) list_tools ;;
    install)
        if [ -n "$PROFILE" ]; then
            case $PROFILE in
                recommended)
                    TOOLS=$(cat_list profiles.recommended | tr '\n' ' ')
                    BLOCKED=$(blocked "$TOOLS")
                    if [ -n "$BLOCKED" ]; then
                        REST=
                        for p_id in $TOOLS; do
                            in_list "$p_id" "$BLOCKED" || REST="$REST,$p_id"
                        done
                        for p_id in $BLOCKED; do
                            warn "the recommended set includes $p_id ($(tf "$p_id" title)), which cannot be installed yet: $(tf "$p_id" reason)"
                        done
                        die "nothing was changed. To install the rest of the recommended set now: sh bulletproof-install.sh --tools ${REST#,} --yes"
                    fi
                    ;;
                all)
                    TOOLS='' BY_NAME=
                    for p_id in $ALL_IDS; do
                        [ "$(tf "$p_id" status)" = available ] || continue
                        if [ "$(tf "$p_id" kind)" = core ]; then
                            BY_NAME="$BY_NAME $p_id"
                        else
                            TOOLS="$TOOLS $p_id"
                        fi
                    done
                    [ -z "$BY_NAME" ] || say "Not in 'all', since they change another tool's setup (add them by name):$BY_NAME"
                    BLOCKED=$(blocked "$ALL_IDS")
                    [ -z "$BLOCKED" ] || say "Not installable yet, so not in 'all': ${BLOCKED% } (--list says why)"
                    ;;
                *) usage_error "unknown profile '$PROFILE': use recommended or all" ;;
            esac
        else
            TOOLS=$(printf '%s' "$TOOLS_ARG" | tr ',' ' ')
            [ -n "$(printf '%s' "$TOOLS" | tr -d ' ')" ] || usage_error "--tools needs at least one tool, e.g. --tools memory,governance"
        fi
        check_ids "$TOOLS"
        adopt_stack "$TOOLS"
        install_tools "$TOOLS"
        ;;
    add)
        check_ids "$TARGET"
        adopt_stack "$TARGET"
        if is_present "$TARGET"; then
            repair_tool "$TARGET"
        else
            install_tools "$TARGET"
        fi
        ;;
    remove) remove_tool "$TARGET" ;;
    '')
        [ -t 0 ] || usage_error "no options and no terminal to show the checklist on, so nothing was changed. Pick tools with --tools a,b,c or --profile recommended|all, and add --yes (--list shows the tools)"
        picker
        adopt_stack "$PICKED"
        install_tools "$PICKED"
        ;;
esac
exit "$EXIT_CODE"
