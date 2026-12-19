"""bulletproof-install.sh: the top-level picker (reset plan section 3; Marc's decisions 10.3 and
10.4, and the recommended set of 2026-12-11 that adds Code Hardener and Compliance).

Offline: claude, git and docker are stubs on PATH that record every call, so these tests run in
CI with no Docker daemon, no network and no Claude Code. Each test gets its own HOME, BP_HOME,
stack folder and Claude config folder. The script runs under /bin/dash when there is one (the
CI runner's /bin/sh), so it is checked as POSIX sh, not as bash.

Covered: every tool alone; a pair with a soft link and the same tool without its partner; the
conductor-dev -> conductor-kernel pull-in; all; the recommended set (and, in a catalog whose
recommended set holds a tool that cannot install yet, the clear refusal); --add and --remove (with and without --purge, a plugin, the dashboard, and
a refusal); an unknown tool; no terminal and no flags; the checklist on a real pseudo-terminal;
--dry-run; a commit that does not match the catalog; a broken catalog. And the dashboard's own
"add it with" line (lights.add_command) for every tool with a light, in every state that shows
it, does something: --add of a tool already installed sets it up again, and a stack started by
hand is counted as installed instead of set up a second time.
"""

from __future__ import annotations

import hashlib
import json
import os
import pty
import select
import shutil
import stat
import subprocess
import time
from pathlib import Path

import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "home"))

from bphome.lights import LIGHTS, add_command  # noqa: E402
SCRIPT = ROOT / "bulletproof-install.sh"
CATALOG = json.loads((ROOT / "catalog.json").read_text())
TOOLS = {t["name"]: t for t in CATALOG["tools"]}
AVAILABLE = [t["name"] for t in CATALOG["tools"] if t["status"] == "available"]
COMING_SOON = [t["name"] for t in CATALOG["tools"] if t["status"] == "coming-soon"]
LINKS = [(t["name"], link) for t in CATALOG["tools"] for link in t.get("optional_links", [])]
# What the curl stub serves as a tool's release install script. It also says whether the
# picker's compose.override.yaml (C5.3) was in AGENTXDR_HOME when it ran, and, like the
# broker's release script, records the compose project it was given (AAB_PROJECT). Like the
# docker stub, it logs a COMPOSE_PROJECT_NAME it is given to projects.log.
DOWNLOAD = ('[ ! -f "${AGENTXDR_HOME-}/compose.override.yaml" ] || echo "override present" '
            '>>"$STUB_LOG"\n'
            '[ -z "${COMPOSE_PROJECT_NAME+set}" ] || printf \'%s | %s | install.sh\\n\' '
            '"$COMPOSE_PROJECT_NAME" "$(pwd)" >>"$STUB_DIR/projects.log"\n'
            'echo "install.sh ran in $(pwd) AGENTXDR_HOME=${AGENTXDR_HOME-}" >>"$STUB_LOG"\n'
            '[ -z "${AAB_PROJECT-}" ] || { mkdir -p "$AAB_HOME"; '
            'echo "COMPOSE_PROJECT_NAME=$AAB_PROJECT" >>"$AAB_HOME/.env"; }\n')
BUNDLED = set(TOOLS["dashboard"]["bundles"])
SHELL = "/bin/dash" if Path("/bin/dash").is_file() else "/bin/sh"

# The stubs log one line per call: "<tool> | <cwd> | <args>".
CLAUDE_STUB = r"""#!/bin/sh
printf 'claude | %s | %s\n' "$(pwd)" "$*" >>"$STUB_LOG"
case "$*" in
    "$STUB_FAIL") exit 1 ;;
    "plugin marketplace list --json")
        if [ -f "$STUB_DIR/marketplaces.json" ]; then cat "$STUB_DIR/marketplaces.json"; else echo '[]'; fi ;;
    "plugin marketplace add "*)
        printf '[{"name": "bulletproof", "source": "github", "repo": "%s"}]\n' "$4" >"$STUB_DIR/marketplaces.json" ;;
esac
exit 0
"""

GIT_STUB = r"""#!/bin/sh
dir=
while [ "$#" -gt 0 ]; do
    case $1 in
        -c) shift 2 ;;
        -C) dir=$2; shift 2 ;;
        *) break ;;
    esac
done
case $1 in
    clone)
        printf 'git | %s | %s\n' "$(pwd)" "$*" >>"$STUB_LOG"
        ref= url= dest=
        shift
        while [ "$#" -gt 0 ]; do
            case $1 in
                --branch) ref=$2; shift 2 ;;
                --depth) shift 2 ;;
                --*) shift ;;
                *) if [ -z "$url" ]; then url=$1; else dest=$1; fi; shift ;;
            esac
        done
        mkdir -p "$dest/.git"
        sha=$(awk -v k="$url $ref" '$1 " " $2 == k { print $3 }' "$STUB_DIR/shas")
        printf '%s\n' "${sha:-0000000000000000000000000000000000000000}" >"$dest/.git/stub-sha"
        printf 'echo "install.sh ran in $(pwd) AGENTXDR_HOME=${AGENTXDR_HOME-}" >>"$STUB_LOG"\n' >"$dest/install.sh"
        printf '# example\nEXAMPLE_SETTING=1\nA2A_AUDIT_EVENT_ROUTER_URL=http://localhost:8085/events\n' >"$dest/.env.example"
        ;;
    rev-parse) cat "$dir/.git/stub-sha" ;;
    *) echo "git stub: unexpected $*" >&2; exit 1 ;;
esac
"""

CURL_STUB = r"""#!/bin/sh
printf 'curl | %s | %s\n' "$(pwd)" "$*" >>"$STUB_LOG"
out=
while [ "$#" -gt 0 ]; do
    case $1 in
        -o) out=$2; shift 2 ;;
        *) shift ;;
    esac
done
cp "$STUB_DIR/download" "$out"
"""

DOCKER_STUB = r"""#!/bin/sh
printf 'docker | %s | %s\n' "$(pwd)" "$*" >>"$STUB_LOG"
# The compose project a caller's COMPOSE_PROJECT_NAME names, beside each call that sees one.
[ -z "${COMPOSE_PROJECT_NAME+set}" ] ||
    printf '%s | %s | %s\n' "$COMPOSE_PROJECT_NAME" "$(pwd)" "$*" >>"$STUB_DIR/projects.log"
case "$*" in
    "$STUB_FAIL") exit 1 ;;
    "compose version") echo "Docker Compose version v2.stub" ;;
    "ps -q --filter label=com.docker.compose.project=$STUB_RUNNING") echo c0 ;;
    # The project Compose resolves in a folder: COMPOSE_PROJECT_NAME, else a "<folder><TAB><name>"
    # line in $STUB_DIR/compose-names (what a user's compose.override.yaml names, say), else
    # compose.yaml's name, else the folder's name.
    # (Then a COMPOSE_PROJECT_NAME in an --env-file it is given, the last one's.)
    "compose config" | *" config")
        n=${COMPOSE_PROJECT_NAME-}
        p=
        for a in "$@"; do
            if [ -z "${COMPOSE_PROJECT_NAME-}" ] && [ "$p" = --env-file ] && [ -f "$a" ]; then
                v=$(sed -n 's/^COMPOSE_PROJECT_NAME=//p' "$a" | tail -n 1)
                [ -z "$v" ] || n=$v
            fi
            p=$a
        done
        [ -n "$n" ] || [ ! -f "$STUB_DIR/compose-names" ] ||
            n=$(awk -F '\t' -v d="$(pwd)" '$1 == d { print $2 }' "$STUB_DIR/compose-names")
        [ -n "$n" ] || [ ! -f compose.yaml ] || n=$(sed -n 's/^name: *//p' compose.yaml)
        echo "name: ${n:-$(basename "$(pwd)")}"
        echo "services: {}" ;;
    # The compose project of each container started from a folder: "<folder><TAB><project>"
    # lines in $STUB_DIR/containers.
    "ps -a --filter label=com.docker.compose.project.working_dir="*)
        [ ! -f "$STUB_DIR/containers" ] ||
            awk -F '\t' -v d="${4#label=com.docker.compose.project.working_dir=}" '$1 == d { print $2 }' "$STUB_DIR/containers" ;;
    # The containers of a compose project, from the same $STUB_DIR/containers lines.
    "ps -a --filter label=com.docker.compose.project="*)
        [ ! -f "$STUB_DIR/containers" ] ||
            awk -F '\t' -v p="${4#label=com.docker.compose.project=}" '$2 == p { print "id-" NR }' "$STUB_DIR/containers" ;;
    # The volumes a compose file names ($STUB_DIR/compose-volumes), and "<project> <volume>"
    # for each volume Docker has ($STUB_DIR/volumes).
    *" config --volumes") [ ! -f "$STUB_DIR/compose-volumes" ] || cat "$STUB_DIR/compose-volumes" ;;
    "volume ls --format "*) [ ! -f "$STUB_DIR/volumes" ] || cat "$STUB_DIR/volumes" ;;
    *" ps -a -q") [ -n "${STUB_NO_CONTAINERS-}" ] || echo c1 ;;
    *" config --format json") echo '{"name": "proj", "services": {"a": {"command": ["sh", "-c", "echo a\\nb"]}}}' ;;
    "volume ls -q --filter label=com.docker.compose.project=proj")
        echo proj_data
        [ -z "${STUB_EXTRA_VOLUME-}" ] || echo "$STUB_EXTRA_VOLUME" ;;
    "inspect --format {{index .Config.Labels \"com.docker.compose.project\"}} c1") echo proj ;;
    "inspect --format "*) echo "proj_data /data"; echo "other_work /work" ;;
    "volume inspect --format "*proj_data) echo proj ;;
    "volume inspect --format "*) echo someone-else ;;
    "cp c1:/data -") echo "tar of /data" ;;
    *"--profile tools run --rm backup") echo "bp backup: wrote bp-1.4.0-20261118T110640Z.tar.zst (48211 bytes) to the backups volume" ;;
    *"--profile tools run --rm -T archive get bp-1.4.0-20261118T110640Z.tar.zst") echo "the archive" ;;
esac
exit 0
"""


class World:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.home = tmp / "home"
        self.bp = tmp / "bp"
        self.stack = tmp / "stack"
        self.claude = tmp / "claude"
        self.stub = tmp / "stub"
        self.bin = tmp / "bin"
        self.log = tmp / "calls.log"
        for d in (self.home, self.stack, self.claude, self.stub, self.bin):
            d.mkdir(parents=True)
        for name, body in (("claude", CLAUDE_STUB), ("git", GIT_STUB), ("docker", DOCKER_STUB),
                           ("curl", CURL_STUB), ("cosign", "#!/bin/sh\nexit 0\n")):
            p = self.bin / name
            p.write_text(body)
            p.chmod(0o755)
        lines = []
        for t in CATALOG["tools"]:
            if "repo" in t:
                lines.append(f"https://github.com/{t['repo']}.git {t['ref']} {t['commit']}\n")
        (self.stub / "shas").write_text("".join(lines))
        # The real catalog, except that a release install script's checksum is the one of what
        # the curl stub serves (test_a_download_that_is_not_the_catalogs_is_refused uses the
        # real catalog).
        (self.stub / "download").write_text(DOWNLOAD)
        served = hashlib.sha256(DOWNLOAD.encode()).hexdigest()
        cat = json.loads(json.dumps(CATALOG))
        for t in cat["tools"]:
            if "script" in t.get("install", {}):
                t["install"]["sha256"] = served
        self.catalog = tmp / "catalog.json"
        self.catalog.write_text(json.dumps(cat))
        (self.stack / "compose.yaml").write_text("services: {}\n")
        (self.stack / "images.lock").write_text("BP_INIT_IMAGE=stub\n")
        (self.stack / "codehardener-setup.sh").write_text(
            'echo "codehardener-setup ran in $(pwd)" >>"$STUB_LOG"\n')
        (self.stack / "codehardener.bps.yaml").write_text("services: {}\n")
        # AgentXDR's overlay for the stack (C5.3), as the release ships it.
        (self.stack / "agentxdr.bps.yaml").write_text(
            (ROOT / "agentxdr" / "agentxdr.bps.yaml").read_text())
        self.log.write_text("")

    def env(self, **extra) -> dict:
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "BP_HOME": str(self.bp),
            "BP_STACK_DIR": str(self.stack),
            "CLAUDE_CONFIG_DIR": str(self.claude),
            "TMPDIR": str(self.tmp),
            "STUB_LOG": str(self.log),
            "STUB_DIR": str(self.stub),
            "STUB_FAIL": "none",
            "STUB_RUNNING": "none-running",
            "BP_CATALOG": str(self.catalog),
            "LC_ALL": "C",
        }
        env.update(extra)
        return env

    def run(self, *args: str, stdin=subprocess.DEVNULL, cwd=None, **extra) -> subprocess.CompletedProcess:
        return subprocess.run([SHELL, str(SCRIPT), *args], capture_output=True, text=True,
                              stdin=stdin, env=self.env(**extra), timeout=60, cwd=cwd)

    def calls(self) -> list[str]:
        # "docker compose version" is the preflight's probe, "docker ps" asks whether a stack
        # started by hand runs (adopt_stack) and "docker compose config" which project a
        # service's files, or the stack's with its env files, make (compose_project): none
        # changes anything.
        return [ln for ln in self.log.read_text().splitlines()
                if ln and not ln.endswith("| compose version")
                and not (" | compose " in ln and ln.endswith(" config"))
                and "| ps -q --filter label=com.docker.compose.project=" not in ln]

    def probes(self) -> list[str]:
        return [ln for ln in self.log.read_text().splitlines()
                if "| ps -q --filter label=com.docker.compose.project=" in ln]

    def installed(self) -> list[str]:
        f = self.bp / "installed"
        return f.read_text().split() if f.exists() else []

    def tool_dir(self, tool: str) -> Path:
        return self.bp / "tools" / f"bp-{tool}"

    def env_file(self, tool: str) -> Path:
        return Path(TOOLS[tool]["env_file"].replace("{dir}", str(self.tool_dir(tool))))


def env_values(path: Path) -> dict:
    out = {}
    for ln in path.read_text().splitlines():
        if "=" in ln and not ln.startswith("#"):
            k, v = ln.split("=", 1)
            out[k] = v
    return out


def links_block(path: Path) -> list[str]:
    lines = path.read_text().splitlines()
    begin = [i for i, ln in enumerate(lines) if ln.startswith("# >>> bulletproof-install links")]
    if not begin:
        return []
    end = lines.index("# <<< bulletproof-install links")
    return lines[begin[0] + 1:end]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def ok(proc: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    return proc


# --- the script itself ----------------------------------------------------------------------

def test_shellcheck_is_clean_as_posix_sh():
    if shutil.which("shellcheck") is None:
        pytest.fail("shellcheck is not installed (CI's runner has it)")
    proc = subprocess.run(["shellcheck", "--shell=sh", str(SCRIPT)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout


def test_dash_parses_it():
    if not Path("/bin/dash").is_file():
        pytest.skip("no /bin/dash here (CI's runner has it)")
    subprocess.run(["/bin/dash", "-n", str(SCRIPT)], check=True)


def test_the_catalog_holds_marcs_recommended_set_and_the_one_plugin_dependency():
    assert CATALOG["profiles"]["recommended"] == [
        "conductor-kernel", "conductor-dev", "governance", "validation-gate", "context-guard",
        "memory", "dashboard", "codehardener", "compliance"]
    plugin_deps = {t["name"]: t.get("requires", []) for t in CATALOG["tools"] if t["kind"] == "plugin"}
    assert {k: v for k, v in plugin_deps.items() if v} == {"conductor-dev": ["conductor-kernel"]}
    assert "process-knowledge-mcp" in COMING_SOON and {"authz-broker", "compliance"} <= set(AVAILABLE)
    assert CATALOG["contract"] == "catalog/v1-draft"
    for t in CATALOG["tools"]:
        assert t["description"] and len(t["description"]) <= 60, t["name"]
        if t.get("repo"):
            assert len(t["commit"]) == 40 and t["ref"] == "v" + t["version"], t["name"]
        if t["status"] == "available" and t["kind"] != "plugin":
            assert t["install"]["command"], t["name"]
    assert len(TOOLS["agentxdr"]["install"]["sha256"]) == 64
    for tool, link in LINKS:
        assert link["tool"] in TOOLS and link["without"], tool
        assert set(link.get("env", [])) == set(link.get("set", {})) | {c[0] for c in link.get("copy", [])}


def test_help_and_list_need_no_terminal(world):
    assert "--remove TOOL" in ok(world.run("--help")).stdout
    out = ok(world.run("--list")).stdout
    rows = {ln[2:].split()[0]: ln for ln in out.splitlines()[1:]}
    assert list(rows) == list(TOOLS)
    for tid, t in TOOLS.items():
        assert t["description"] in rows[tid]
        assert rows[tid].startswith("*") == (tid in CATALOG["profiles"]["recommended"])
        assert ("coming soon" in rows[tid]) == (t["status"] == "coming-soon")
    assert world.calls() == []


# --- one tool, alone ------------------------------------------------------------------------

@pytest.mark.parametrize("tool", AVAILABLE)
def test_every_tool_installs_alone(world, tool):
    proc = ok(world.run("--tools", tool, "--yes"))
    t = TOOLS[tool]
    want = [*t.get("requires", []), tool]
    assert world.installed() == want
    calls = world.calls()
    if t["kind"] == "plugin":
        assert "claude | " + str(ROOT) + " | plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace" in calls
        assert calls[-1].endswith(f"plugin install {t['plugin']}@bulletproof")
    elif t["kind"] == "stack":
        assert calls[-2:] == [f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env pull",
                              f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env up -d"]
    elif tool == "codehardener":
        assert any("compose --env-file images.lock --env-file tools.env up -d" in c for c in calls)
        assert calls[-1] == f"codehardener-setup ran in {world.stack}"
    else:
        d = world.tool_dir(tool)
        if "script" in t["install"]:
            assert f"curl | {d} | -fsSL -o {d}/install.sh.part {t['install']['script']}" in calls
            assert not any(c.startswith("git | ") for c in calls)
        else:
            assert any(c.startswith("git | ") and f"--branch {t['ref']} https://github.com/{t['repo']}.git" in c
                       for c in calls)
            assert (d / ".git").is_dir()
        step = t["install"]["steps"][0]
        if step[0] == "docker":
            assert calls[-1] == f"docker | {d} | {' '.join(step[1:])}"
        elif tool == "authz-broker":
            # The release script writes the first-run tokens to a 0600 file, never the screen,
            # and the note tells the operator to move them into a vault.
            assert calls[-1].startswith(f"install.sh ran in {d}")
            assert f"--tokens-out {d}/run/first-run-tokens" in proc.stdout
            assert "store them in your vault, then delete the file" in proc.stdout
        else:
            assert calls[-1].startswith(f"install.sh ran in {d}")
        if tool == "agentxdr":
            assert calls[-1].endswith(f"AGENTXDR_HOME={d}/run")
        for key in t.get("secrets", []):
            f = world.env_file(tool)
            assert stat.S_IMODE(f.stat().st_mode) == 0o600
            value = env_values(f)[key]
            assert len(value) == 64 and value not in proc.stdout + proc.stderr
        if t.get("env_example"):
            assert env_values(world.env_file(tool))["EXAMPLE_SETTING"] == "1"
    assert "Installed: " + tool in proc.stdout or tool in proc.stdout


@pytest.mark.parametrize("tool", COMING_SOON)
def test_a_coming_soon_tool_cannot_be_picked(world, tool):
    proc = world.run("--tools", tool, "--yes")
    assert proc.returncode == 2
    assert f"{tool} is coming soon and cannot be installed yet: {TOOLS[tool]['reason']}" in proc.stderr
    assert world.calls() == [] and world.installed() == []


def test_a_tool_alone_says_which_feature_its_missing_partner_turns_off(world):
    proc = ok(world.run("--tools", "metrics-engine", "--yes"))
    assert "metrics-engine without event-router: metrics-engine takes pushed events only" in proc.stdout
    assert links_block(world.env_file("metrics-engine")) == []


# --- a pair with a soft link ----------------------------------------------------------------

def test_a_pair_is_wired_together_and_the_token_is_never_printed(world):
    proc = ok(world.run("--tools", "metrics-engine,event-router", "--yes"))
    assert world.installed() == ["metrics-engine", "event-router"]
    token = env_values(world.env_file("event-router"))["EVENT_ROUTER_TOKEN"]
    assert links_block(world.env_file("metrics-engine")) == [
        "EVENT_ROUTER_URL=http://host.docker.internal:8085", f"EVENT_ROUTER_TOKEN={token}"]
    assert token not in proc.stdout + proc.stderr
    assert "metrics-engine without event-router" not in proc.stdout
    # Both .env files were written before either tool started.
    calls = world.calls()
    starts = [i for i, c in enumerate(calls) if c.endswith("compose up -d --build")]
    clones = [i for i, c in enumerate(calls) if c.startswith("git | ")]
    assert len(starts) == 2 and max(clones) < min(starts)


def test_a_link_into_the_dashboard_stack_is_reported_not_wired(world):
    proc = ok(world.run("--tools", "agentxdr,dashboard,event-router", "--yes"))
    assert "event-router" not in world.installed()
    assert "Provided by the dashboard stack: event-router" in proc.stdout
    assert "agentxdr is not wired to event-router, which runs inside the dashboard stack" in proc.stdout
    assert links_block(world.env_file("agentxdr")) == []


# --- hard dependency ------------------------------------------------------------------------

def test_conductor_dev_pulls_in_the_kernel_first(world):
    ok(world.run("--tools", "conductor-dev", "--yes"))
    installs = [c.rsplit(" ", 1)[-1] for c in world.calls() if "plugin install" in c]
    assert installs == ["conductor-kernel@bulletproof", "conductor-dev@bulletproof"]
    assert world.installed() == ["conductor-kernel", "conductor-dev"]


# --- all, and the recommended set -----------------------------------------------------------

def test_all_installs_every_available_tool(world):
    proc = ok(world.run("--profile", "all", "--yes"))
    own = [t for t in AVAILABLE if t not in BUNDLED]
    assert sorted(world.installed()) == sorted(own)
    assert f"Not installable yet, so not in 'all': {' '.join(COMING_SOON)}" in proc.stdout
    for t in BUNDLED:
        assert not world.tool_dir(t).exists(), t
    # A second run has nothing left to do.
    world.log.write_text("")
    assert "Nothing to install." in ok(world.run("--profile", "all", "--yes")).stdout
    assert world.calls() == []


def test_the_recommended_set_installs_every_tool_in_it_compliance_included(world):
    # Compliance can install since the marketplace pins bulletproof-compliance v0.1.0, whose
    # plugin installs bpc on first use.
    proc = ok(world.run("--profile", "recommended", "--yes"))
    assert "cannot be installed yet" not in proc.stderr
    recommended = CATALOG["profiles"]["recommended"]
    assert world.installed() == [t for t in recommended if t not in BUNDLED]
    installs = [c.rsplit(" ", 1)[-1] for c in world.calls() if "plugin install" in c]
    assert "bulletproof-compliance@bulletproof" in installs


def with_a_blocked_recommended_tool(world, tmp_path) -> Path:
    """The world's catalog with process-knowledge-mcp (coming soon) added to the recommended set."""
    cat = json.loads(world.catalog.read_text())
    cat["profiles"]["recommended"] = cat["profiles"]["recommended"] + ["process-knowledge-mcp"]
    path = tmp_path / "blocked-catalog.json"
    path.write_text(json.dumps(cat))
    return path


def test_the_recommended_set_fails_clearly_while_one_of_its_tools_cannot_install(world, tmp_path):
    blocked = str(with_a_blocked_recommended_tool(world, tmp_path))
    proc = world.run("--profile", "recommended", "--yes", BP_CATALOG=blocked)
    assert proc.returncode == 1
    assert "the recommended set includes process-knowledge-mcp (Process knowledge), which cannot be installed yet" in proc.stderr
    rest = CATALOG["profiles"]["recommended"]
    hint = f"sh bulletproof-install.sh --tools {','.join(rest)} --yes"
    assert hint in proc.stderr
    assert world.calls() == [] and world.installed() == []
    ok(world.run("--tools", ",".join(rest), "--yes", BP_CATALOG=blocked))
    assert world.installed() == [t for t in rest if t not in BUNDLED]


# --- add and remove -------------------------------------------------------------------------

def test_add_installs_the_partner_and_rewires_and_restarts_the_tool_already_there(world):
    ok(world.run("--tools", "metrics-engine", "--yes"))
    world.log.write_text("")
    proc = ok(world.run("--add", "event-router", "--yes"))
    token = env_values(world.env_file("event-router"))["EVENT_ROUTER_TOKEN"]
    assert f"EVENT_ROUTER_TOKEN={token}" in links_block(world.env_file("metrics-engine"))
    assert world.calls()[-1] == f"docker | {world.tool_dir('metrics-engine')} | compose up -d"
    assert "links in" in proc.stdout and token not in proc.stdout + proc.stderr
    # No dashboard, so no light to put right: --add of a tool already installed changes nothing.
    world.log.write_text("")
    assert "already installed; nothing to add" in ok(world.run("--add", "event-router", "--yes")).stdout
    assert world.calls() == []


def test_remove_backs_up_first_keeps_data_and_unwires_the_neighbour(world):
    ok(world.run("--tools", "metrics-engine,event-router", "--yes"))
    world.log.write_text("")
    proc = ok(world.run("--remove", "event-router", "--yes"))
    er, me = world.tool_dir("event-router"), world.tool_dir("metrics-engine")
    calls = world.calls()
    assert calls[0] == f"docker | {er} | compose stop"
    copy = [i for i, c in enumerate(calls) if c.endswith("| cp c1:/data -")]
    assert len(copy) == 1
    assert calls.index(f"docker | {er} | compose down") > copy[0]
    assert calls[-1] == f"docker | {me} | compose up -d"
    backups = list((world.bp / "backups").glob("event-router-*/proj_data.tar"))
    assert len(backups) == 1 and backups[0].read_text() == "tar of /data\n"
    # Only the tool's own volume is backed up, not one another project mounted into it.
    assert not list((world.bp / "backups").glob("*/other_work.tar"))
    assert links_block(world.env_file("metrics-engine")) == []
    assert world.installed() == ["metrics-engine"] and er.is_dir()
    assert "metrics-engine without event-router" in proc.stdout


def test_purging_a_service_keeps_its_secrets_in_the_backup(world):
    ok(world.run("--tools", "event-router", "--yes"))
    token = env_values(world.env_file("event-router"))["EVENT_ROUTER_TOKEN"]
    proc = ok(world.run("--remove", "event-router", "--purge", "--yes"))
    saved = list((world.bp / "backups").glob("event-router-*/settings/.env"))
    assert len(saved) == 1 and env_values(saved[0])["EVENT_ROUTER_TOKEN"] == token
    assert stat.S_IMODE(saved[0].stat().st_mode) == 0o600
    assert not world.tool_dir("event-router").exists() and token not in proc.stdout + proc.stderr


def test_purge_is_refused_when_no_container_is_left_to_back_up_from(world):
    ok(world.run("--tools", "agent-economics", "--yes"))
    world.log.write_text("")
    proc = world.run("--remove", "agent-economics", "--purge", "--yes", STUB_NO_CONTAINERS="1")
    assert proc.returncode == 1
    assert "no container is left that mounts proj_data, so --purge would delete it unsaved" in proc.stderr
    assert not any(c.endswith("down -v") or c.endswith("compose down") for c in world.calls())
    assert world.calls()[-1].endswith("compose start")
    assert "agent-economics" in world.installed() and world.tool_dir("agent-economics").is_dir()
    # Without --purge the volumes stay, so the removal goes ahead.
    ok(world.run("--remove", "agent-economics", "--yes", STUB_NO_CONTAINERS="1"))
    assert world.calls()[-1].endswith("compose down")


def test_purge_is_refused_when_one_volume_has_no_container_left(world):
    # agent-economics' Postgres volume is mounted by its postgres container only; if that one
    # is gone, the volume is still the project's and must not be deleted unsaved.
    ok(world.run("--tools", "agent-economics", "--yes"))
    world.log.write_text("")
    proc = world.run("--remove", "agent-economics", "--purge", "--yes", STUB_EXTRA_VOLUME="proj_pgdata")
    assert proc.returncode == 1
    assert "no container is left that mounts proj_pgdata" in proc.stderr
    assert not any(c.endswith("down -v") for c in world.calls())
    assert "agent-economics" in world.installed()
    proc = ok(world.run("--remove", "agent-economics", "--yes", STUB_EXTRA_VOLUME="proj_pgdata"))
    assert "kept, not backed up (no container mounts it): proj_pgdata" in proc.stdout
    assert world.calls()[-1].endswith("compose down")


def test_a_leftover_folder_that_is_not_a_checkout_is_refused(world):
    world.tool_dir("event-router").mkdir(parents=True)
    proc = world.run("--tools", "event-router", "--yes")
    assert proc.returncode == 1 and "exists but is not a checkout" in proc.stderr
    assert world.calls() == []


def test_purging_codehardener_keeps_the_env_of_its_compose_folder_in_the_backup(world):
    # Code Hardener's .env lives in its compose folder beside the stack, not in a tool folder.
    ok(world.run("--tools", "codehardener", "--yes"))
    ch = world.stack / "codehardener-0.2.2"
    ch.mkdir()
    (ch / ".env").write_text("CH_DB_PASSWORD=kept-for-the-restore\n")
    world.log.write_text("")
    ok(world.run("--remove", "codehardener", "--purge", "--yes"))
    saved = list((world.bp / "backups").glob("codehardener-*/settings/compose/.env"))
    assert len(saved) == 1 and saved[0].read_text() == "CH_DB_PASSWORD=kept-for-the-restore\n"
    assert stat.S_IMODE(saved[0].stat().st_mode) == 0o600
    calls = world.calls()
    assert calls[-1] == f"docker | {ch} | compose -p bulletproofsoftware-codehardener down -v"
    assert world.installed() == ["dashboard"]


def test_a_release_file_codehardener_needs_is_checked_before_any_change(world):
    (world.stack / "codehardener.bps.yaml").unlink()
    proc = world.run("--tools", "codehardener", "--yes")
    assert proc.returncode == 1
    assert f"codehardener needs codehardener.bps.yaml in {world.stack}" in proc.stderr
    assert world.calls() == [] and world.installed() == []
    # A removal runs none of them, so it does not need them.
    (world.stack / "codehardener.bps.yaml").write_text("services: {}\n")
    ok(world.run("--tools", "codehardener", "--yes"))
    (world.stack / "codehardener.bps.yaml").unlink()
    (world.stack / "codehardener-setup.sh").unlink()
    (world.stack / "codehardener-0.2.2").mkdir()
    ok(world.run("--remove", "codehardener", "--yes"))
    assert world.installed() == ["dashboard"]


# --- the dashboard's "Not installed" lights: tools.env ----------------------------------------

# Every tool the dashboard could be told about: one the user could have picked. The stack itself,
# Code Hardener (whose light reads its pairing key) and a coming-soon tool (nobody could pick it,
# and the stack may run it) are never named.
NAMEABLE = [t["name"] for t in CATALOG["tools"]
            if t["status"] == "available" and t["kind"] != "stack" and not t.get("self_detected")]


def not_installed(world) -> list[str]:
    lines = [ln for ln in (world.stack / "tools.env").read_text().splitlines()
             if ln.startswith("BP_TOOLS_NOT_INSTALLED=")]
    assert len(lines) == 1
    value = lines[0].split("=", 1)[1]
    return value.split(",") if value else []


def stack_up(world) -> str:
    return f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env up -d"


def test_tools_env_names_every_tool_left_out_before_the_dashboard_starts(world):
    assert "codehardener" not in NAMEABLE and "dashboard" not in NAMEABLE
    # authz-broker can be picked on its own (C5.2), so it is named when left out, like any bundled
    # tool; its light is core (lights.py), so a down broker still stays red, never grey.
    assert {"authz-broker", "compliance"} <= set(NAMEABLE)
    ok(world.run("--tools", "dashboard,memory,governance", "--yes"))
    left_out = [t for t in NAMEABLE if t not in ("memory", "governance")]
    assert not_installed(world) == left_out
    # The bundled tools the user did not pick are named even though the stack runs them.
    assert {"event-router", "metrics-engine", "docs-portal"} <= set(left_out)
    # Written once, before the stack started: no second start for it.
    assert world.calls().count(stack_up(world)) == 1
    assert "Code Hardener" not in (world.stack / "tools.env").read_text()


def test_tools_env_is_written_only_with_the_dashboard(world):
    ok(world.run("--tools", "governance", "--yes"))
    assert not (world.stack / "tools.env").exists()


def test_add_and_remove_keep_tools_env_current(world):
    ok(world.run("--tools", "dashboard", "--yes"))
    assert "event-router" in not_installed(world) and "agentxdr" in not_installed(world)

    # A tool the stack runs: --add only counts it in, and the dashboard restarts to read that.
    world.log.write_text("")
    proc = ok(world.run("--add", "event-router", "--yes"))
    assert "event-router" not in not_installed(world)
    assert world.calls() == [stack_up(world)]
    assert world.installed() == ["dashboard"]
    assert "Now counted as installed" in proc.stdout
    listed = [ln for ln in ok(world.run("--list")).stdout.splitlines() if " event-router " in ln]
    assert listed and "in dashboard" in listed[0]
    ok(world.run("--add", "event-router", "--yes"))
    assert "event-router" not in not_installed(world)

    # Removing it counts it out again; nothing is stopped or deleted.
    world.log.write_text("")
    proc = ok(world.run("--remove", "event-router", "--yes"))
    assert "event-router" in not_installed(world)
    assert world.calls() == [stack_up(world)]
    assert "keeps running inside the dashboard stack" in proc.stdout
    listed = [ln for ln in ok(world.run("--list")).stdout.splitlines() if " event-router " in ln]
    assert "left out" in listed[0]

    # --purge would delete the stack's data, so it is refused for a tool the stack runs.
    ok(world.run("--add", "event-router", "--yes"))
    proc = world.run("--remove", "event-router", "--purge", "--yes")
    assert proc.returncode == 1 and "--remove dashboard --purge" in proc.stderr
    assert "event-router" not in not_installed(world)

    # A tool installed on its own: the same list follows --add and --remove.
    ok(world.run("--add", "agentxdr", "--yes"))
    assert "agentxdr" not in not_installed(world)
    ok(world.run("--remove", "agentxdr", "--yes"))
    assert "agentxdr" in not_installed(world)
    assert stack_up(world) in world.calls()


def joined(world) -> list[str]:
    lines = [ln for ln in (world.stack / "tools.env").read_text().splitlines()
             if ln.startswith("BP_TOOLS_JOINED=")]
    assert len(lines) == 1
    value = lines[0].split("=", 1)[1]
    return value.split(",") if value else []


def test_tools_env_names_the_tools_joined_to_the_stack(world):
    # The dashboard asks AgentXDR only when the installer has joined it to the stack
    # (BP_TOOLS_JOINED), never because a list of tools left out does not name it.
    ok(world.run("--tools", "dashboard", "--yes"))
    assert joined(world) == []
    ok(world.run("--add", "agentxdr", "--yes"))
    assert joined(world) == ["agentxdr"]
    world.log.write_text("")
    ok(world.run("--remove", "agentxdr", "--yes"))
    assert joined(world) == [] and stack_up(world) in world.calls()
    other = World(world.tmp / "other")
    ok(other.run("--tools", "agentxdr", "--yes"))
    ok(other.run("--add", "dashboard", "--yes"))
    assert joined(other) == ["agentxdr"]
    # A tools.env that does not say it yet (an earlier install's) is brought up to date, and the
    # stack restarted to read it.
    lines = (other.stack / "tools.env").read_text().splitlines()
    (other.stack / "tools.env").write_text(
        "".join(ln + "\n" for ln in lines if not ln.startswith("BP_TOOLS_JOINED=")))
    other.log.write_text("")
    ok(other.run("--add", "event-router", "--yes"))
    assert joined(other) == ["agentxdr"] and stack_up(other) in other.calls()


def test_counting_a_stack_tool_in_asks_first(world):
    ok(world.run("--tools", "dashboard", "--yes"))
    world.log.write_text("")
    proc = world.run("--add", "event-router")
    assert proc.returncode == 2 and "add --yes to go ahead" in proc.stderr
    assert "event-router" in not_installed(world) and world.calls() == []


def test_a_failed_install_records_no_pick(world):
    proc = world.run("--tools", "dashboard,memory", "--yes",
                     STUB_FAIL="compose --env-file images.lock --env-file tools.env up -d")
    assert proc.returncode == 1
    picks = world.bp / "picked-in-dashboard"
    assert not picks.exists() or "memory" not in picks.read_text().split()


def test_a_failed_dashboard_restart_does_not_stop_a_removal_halfway(world):
    ok(world.run("--tools", "dashboard,agentxdr", "--yes"))
    proc = world.run("--remove", "agentxdr", "--purge", "--yes",
                     STUB_FAIL="compose --env-file images.lock --env-file tools.env up -d")
    assert proc.returncode == 1
    assert "starting the stack again failed" in proc.stderr
    assert world.installed() == ["dashboard"] and not world.tool_dir("agentxdr").exists()
    assert "agentxdr" in not_installed(world)


def test_a_dry_run_says_what_tools_env_would_say_and_writes_nothing(world):
    ok(world.run("--tools", "dashboard", "--yes"))
    before = (world.stack / "tools.env").read_text()
    world.log.write_text("")
    proc = ok(world.run("--add", "memory", "--yes", "--dry-run"))
    assert "would write" in proc.stdout and "tools.env" in proc.stdout
    assert (world.stack / "tools.env").read_text() == before and world.calls() == []


def test_removing_the_dashboard_drops_the_picks_among_what_it_ran(world):
    ok(world.run("--tools", "dashboard,memory", "--yes"))
    assert "memory" not in not_installed(world)
    ok(world.run("--remove", "dashboard", "--yes"))
    assert world.installed() == []
    assert (world.bp / "picked-in-dashboard").read_text().split() == []
    ok(world.run("--tools", "dashboard", "--yes"))
    assert "memory" in not_installed(world)


def test_remove_with_purge_deletes_the_volumes_after_the_backup(world):
    ok(world.run("--tools", "markdown-for-agents", "--yes"))
    world.log.write_text("")
    ok(world.run("--remove", "markdown-for-agents", "--purge", "--yes"))
    d = world.tool_dir("markdown-for-agents")
    calls = world.calls()
    copy = [i for i, c in enumerate(calls) if c.endswith("| cp c1:/data -")]
    assert copy and copy[0] < calls.index(f"docker | {d} | compose down -v")
    assert not d.exists() and world.installed() == []


def test_the_broker_stops_before_any_change_without_cosign(world):
    if shutil.which("cosign", path="/usr/bin:/bin"):
        pytest.skip("this host has cosign on the test PATH (/usr/bin or /bin)")
    (world.bin / "cosign").unlink()
    proc = world.run("--tools", "governance,authz-broker", "--yes")
    assert proc.returncode == 1
    assert "cosign is not on PATH: authz-broker:" in proc.stderr
    assert world.calls() == [] and world.installed() == []
    # The dashboard's own broker needs no cosign: it is not installed on its own.
    ok(world.run("--tools", "dashboard", "--yes"))


def test_removing_the_broker_does_not_need_cosign(world):
    # cosign checks an image before it runs; a backup and a compose down pull none.
    ok(world.run("--tools", "authz-broker", "--yes"))
    (world.bin / "cosign").unlink()
    ok(world.run("--remove", "authz-broker", "--yes"))
    assert world.installed() == []


def test_a_manual_link_is_reported_even_with_both_installed(world):
    # Both installed is not both connected: the gateway's broker link is set up by hand.
    proc = ok(world.run("--tools", "a2a-gateway,authz-broker", "--yes"))
    # It reads as a step to do by hand, not as a link known to be down: the picker cannot see
    # whether it was done.
    assert ("a2a-gateway and authz-broker are linked by hand (the picker cannot tell whether it is"
            " done): point the gateway") in proc.stdout
    assert "is not wired to authz-broker" not in proc.stdout
    assert "authz-broker and agentxdr are linked by hand" not in proc.stdout  # AgentXDR is not installed


def test_a_link_a_setup_script_pairs_is_not_called_manual(world):
    # conductor-dev's link to Code Hardener writes nothing: codehardener-setup.sh pairs them.
    proc = ok(world.run("--profile", "recommended", "--yes"))
    assert "and codehardener are linked by hand" not in proc.stdout
    assert "is not wired to codehardener" not in proc.stdout


def home_project(bp_home: Path) -> str:
    # The id the install made and kept in its home (random, not derived from the path).
    return "bp-authz-broker-" + (bp_home / "home-id").read_text().strip()


def test_the_broker_runs_in_a_compose_project_of_its_own(world):
    # Never the default "authz-broker" project a direct install of the release uses, nor
    # another install's on the same Docker daemon, even one with the same BP_HOME path.
    proc = ok(world.run("--tools", "authz-broker", "--yes"))
    project = home_project(world.bp)
    # 128 random bits, in hex.
    tail = project.rsplit("-", 1)[1]
    assert len(tail) == 32 and set(tail) <= set("0123456789abcdef")
    assert f"AAB_PROJECT={project} " in proc.stdout
    # An image or skip-verify setting left in the environment cannot bypass the cosign check.
    assert " AAB_IMAGE= " in proc.stdout and " AAB_SKIP_VERIFY= " in proc.stdout
    d = world.tool_dir("authz-broker")
    # What the broker's install.sh records in run/.env agrees with the home's id.
    with (d / "run" / ".env").open("a") as f:
        f.write(f"COMPOSE_PROJECT_NAME={project}\n")
    world.log.write_text("")
    ok(world.run("--remove", "authz-broker", "--yes"))
    downs = [c for c in world.calls() if c.endswith(" down")]
    # The broker's own compose file, as its install.sh uses: an exported COMPOSE_FILE never
    # points the removal at other services.
    assert downs == [f"docker | {d}/run | compose -f {d}/run/compose.yaml -p {project} down"]


def test_the_broker_keeps_its_project_when_the_home_is_spelled_another_way(world):
    # The id is kept in the home, so BP_HOME with a trailing slash removes the same project.
    ok(world.run("--tools", "authz-broker", "--yes"))
    project = home_project(world.bp)
    world.log.write_text("")
    ok(world.run("--remove", "authz-broker", "--yes", BP_HOME=f"{world.bp}/"))
    downs = [c for c in world.calls() if c.endswith(" down")]
    assert len(downs) == 1 and downs[0].endswith(f"-p {project} down")


def test_a_lost_home_id_beside_a_kept_broker_stops_the_reinstall(world):
    # Removed without --purge, the broker's run/.env still names its project. A new id would
    # name an empty project beside the kept node, so the reinstall stops and writes no id.
    ok(world.run("--tools", "authz-broker", "--yes"))
    project = home_project(world.bp)
    ok(world.run("--remove", "authz-broker", "--yes"))
    (world.bp / "home-id").unlink()
    world.log.write_text("")
    proc = world.run("--tools", "authz-broker", "--yes")
    assert proc.returncode == 1, proc.stdout
    assert f"still records the compose project {project}" in proc.stderr
    assert not (world.bp / "home-id").exists()
    assert not any("install.sh ran" in c for c in world.calls())


def test_the_home_id_is_made_before_the_install_or_the_install_stops(world):
    # Made in the installer's own shell: a home-id it cannot write stops the run before the
    # broker's install.sh runs, instead of starting it under an empty project name.
    world.bp.mkdir()
    (world.bp / "home-id").mkdir()
    proc = world.run("--tools", "authz-broker", "--yes")
    assert proc.returncode == 1, proc.stdout
    assert "home-id is not a file" in proc.stderr
    assert not any("install.sh ran" in c for c in world.calls()) and world.installed() == []


def test_a_dry_run_shows_a_new_home_id_and_writes_none(world):
    proc = ok(world.run("--tools", "authz-broker", "--yes", "--dry-run"))
    assert "AAB_PROJECT=bp-authz-broker-new " in proc.stdout
    assert "would make " + str(world.bp / "home-id") in proc.stdout
    assert not (world.bp / "home-id").exists()
    # A tool that names no {home_id} makes none.
    ok(world.run("--tools", "agentxdr", "--yes"))
    assert not (world.bp / "home-id").exists()


def test_the_home_id_is_made_once_atomically_and_kept(world):
    # ln stands in for a second first install that links its id between this one's check and
    # its own link: this one's link fails, and it goes on with the winner's id.
    (world.bin / "ln").write_text('#!/bin/sh\nfor a; do t=$a; done\n'
                                  '[ -e "$t" ] || printf \'4242\\n\' >"$t"\n'
                                  'PATH=/usr/bin:/bin exec ln "$@"\n')
    (world.bin / "ln").chmod(0o755)
    proc = ok(world.run("--tools", "authz-broker", "--yes"))
    assert (world.bp / "home-id").read_text() == "4242\n"
    assert "AAB_PROJECT=bp-authz-broker-4242 " in proc.stdout
    assert sorted(p.name for p in world.bp.glob("home-id*")) == ["home-id"]


def test_a_new_home_id_is_private_and_an_empty_one_is_refused(world):
    old = os.umask(0o022)
    try:
        ok(world.run("--tools", "authz-broker", "--yes"))
    finally:
        os.umask(old)
    hid = world.bp / "home-id"
    assert stat.S_IMODE(hid.stat().st_mode) == 0o600
    assert sorted(p.name for p in world.bp.glob("home-id*")) == ["home-id"]
    ok(world.run("--remove", "authz-broker", "--yes"))
    world.log.write_text("")
    hid.write_text("")
    proc = world.run("--tools", "authz-broker", "--yes")
    assert proc.returncode == 1, proc.stdout
    assert "home-id holds no id" in proc.stderr
    assert not any("install.sh ran" in c for c in world.calls()) and world.installed() == []


def test_removing_the_broker_without_its_home_id_changes_nothing(world):
    # A new id would name an empty project: its down would succeed and leave the broker running.
    ok(world.run("--tools", "authz-broker", "--yes"))
    d = world.tool_dir("authz-broker")
    (world.bp / "home-id").unlink()
    world.log.write_text("")
    proc = world.run("--remove", "authz-broker", "--purge", "--yes")
    assert proc.returncode == 1, proc.stdout
    assert "home-id, the id its compose project is named with, is missing" in proc.stderr
    assert world.calls() == [] and d.is_dir() and world.installed() == ["authz-broker"]
    assert not (world.bp / "home-id").exists() and not (world.bp / "backups").exists()


def test_removing_the_broker_refuses_a_project_its_env_does_not_record(world):
    # The broker's install.sh records its project as COMPOSE_PROJECT_NAME in run/.env.
    ok(world.run("--tools", "authz-broker", "--yes"))
    d = world.tool_dir("authz-broker")
    with (d / "run" / ".env").open("a") as f:
        f.write("COMPOSE_PROJECT_NAME=bp-authz-broker-4242\n")
    world.log.write_text("")
    proc = world.run("--remove", "authz-broker", "--purge", "--yes")
    assert proc.returncode == 1, proc.stdout
    assert "records the compose project bp-authz-broker-4242" in proc.stderr
    assert world.calls() == [] and d.is_dir() and world.installed() == ["authz-broker"]


def test_removing_the_broker_refuses_when_its_env_records_no_project(world):
    # Without the record a stale home-id could name another install's project, or an empty one.
    ok(world.run("--tools", "authz-broker", "--yes"))
    d = world.tool_dir("authz-broker")
    (d / "run" / ".env").write_text("EXAMPLE_SETTING=1\n")
    world.log.write_text("")
    proc = world.run("--remove", "authz-broker", "--purge", "--yes")
    assert proc.returncode == 1, proc.stdout
    assert "does not record its compose project" in proc.stderr
    assert world.calls() == [] and d.is_dir() and world.installed() == ["authz-broker"]


def test_a_relative_install_home_is_made_absolute(world, tmp_path):
    # The broker's install.sh runs in its own folder: a relative AAB_HOME would nest a second home.
    proc = ok(world.run("--tools", "authz-broker", "--yes", cwd=tmp_path, BP_HOME="rel-home"))
    home = tmp_path / "rel-home"
    assert f"AAB_HOME={home}/tools/bp-authz-broker/run " in proc.stdout
    assert (home / "installed").read_text().split() == ["authz-broker"]


def test_purging_the_broker_backs_up_first_run_tokens_not_yet_collected(world):
    # After --tokens-out the node keeps only the tokens' hashes: the file is the last copy.
    ok(world.run("--tools", "authz-broker", "--yes"))
    d = world.tool_dir("authz-broker")
    (d / "run" / "first-run-tokens").write_text("EXAMPLE first-run tokens\n")
    ok(world.run("--remove", "authz-broker", "--purge", "--yes"))
    assert not d.exists()
    kept = list(world.bp.glob("backups/*/settings/run/first-run-tokens"))
    assert [k.read_text() for k in kept] == ["EXAMPLE first-run tokens\n"]
    assert oct(kept[0].stat().st_mode & 0o777) == "0o600"


def test_remove_a_plugin_backs_up_its_data_and_keeps_it_unless_purged(world):
    ok(world.run("--tools", "governance", "--yes"))
    data = world.claude / "plugins" / "data" / "governance-bulletproof"
    data.mkdir(parents=True)
    (data / "audit.jsonl").write_text("{}\n")
    ok(world.run("--remove", "governance", "--yes"))
    assert world.calls()[-1].endswith("plugin uninstall --keep-data governance@bulletproof")
    assert len(list((world.bp / "backups").glob("governance-*/governance-bulletproof.tar"))) == 1
    ok(world.run("--tools", "governance", "--yes"))
    ok(world.run("--remove", "governance", "--purge", "--yes"))
    assert world.calls()[-1].endswith("plugin uninstall governance@bulletproof")


def test_remove_the_dashboard_uses_the_stacks_own_tools_profile_backup(world):
    ok(world.run("--tools", "dashboard", "--yes"))
    world.log.write_text("")
    proc = ok(world.run("--remove", "dashboard", "--yes"))
    assert world.calls() == [
        f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env --profile tools run --rm backup",
        f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env down"]
    assert "Backup: the stack's backups volume" in proc.stdout
    assert not (world.bp / "backups").exists()


def test_purging_the_dashboard_copies_its_archive_out_before_the_volume_goes(world):
    ok(world.run("--tools", "dashboard", "--yes"))
    world.log.write_text("")
    ok(world.run("--remove", "dashboard", "--purge", "--yes"))
    name = "bp-1.4.0-20261118T110640Z.tar.zst"
    assert world.calls() == [
        f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env --profile tools run --rm backup",
        f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env --profile tools run --rm -T archive get {name}",
        f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env down -v"]
    kept = list((world.bp / "backups").glob(f"dashboard-*/{name}"))
    assert len(kept) == 1 and kept[0].read_text() == "the archive\n"
    assert stat.S_IMODE(kept[0].stat().st_mode) == 0o600
    # A failed backup removes nothing.
    ok(world.run("--tools", "dashboard", "--yes"))
    world.log.write_text("")
    proc = world.run("--remove", "dashboard", "--purge", "--yes",
                     STUB_FAIL="compose --env-file images.lock --env-file tools.env --profile tools run --rm backup")
    assert proc.returncode == 1 and "the stack's backup failed; nothing was removed" in proc.stderr
    assert not any(c.endswith("down -v") for c in world.calls()) and "dashboard" in world.installed()


def test_remove_refuses_a_tool_another_needs_and_a_failed_backup_removes_nothing(world):
    ok(world.run("--tools", "conductor-dev,metrics-engine", "--yes"))
    world.log.write_text("")
    proc = world.run("--remove", "conductor-kernel", "--yes")
    assert proc.returncode == 1 and "conductor-kernel is needed by conductor-dev" in proc.stderr
    assert world.calls() == []
    proc = world.run("--remove", "metrics-engine", "--yes", STUB_FAIL="cp c1:/data -")
    assert proc.returncode == 1 and "the backup failed" in proc.stderr
    calls = world.calls()
    assert calls[-1].endswith("compose start") and not any(c.endswith("compose down") for c in calls)
    assert "metrics-engine" in world.installed()


def test_remove_of_something_not_installed_is_a_no_op(world):
    assert "not installed; nothing to remove" in ok(world.run("--remove", "agentxdr", "--yes")).stdout


# --- errors ---------------------------------------------------------------------------------

@pytest.mark.parametrize("args", [("--tools", "memory,nope", "--yes"), ("--add", "nope", "--yes"),
                                  ("--remove", "nope", "--yes")])
def test_an_unknown_tool_is_a_clear_error_and_changes_nothing(world, args):
    proc = world.run(*args)
    assert proc.returncode == 2
    assert "unknown tool 'nope'. The tools are: conductor-kernel conductor-dev" in proc.stderr
    assert "process-knowledge-mcp (see --list)" in proc.stderr
    assert world.calls() == [] and world.installed() == []


def test_no_terminal_and_no_flags_is_a_clear_error_not_a_hang(world):
    start = time.monotonic()
    proc = world.run()
    assert time.monotonic() - start < 30
    assert proc.returncode == 2
    assert "no options and no terminal to show the checklist on" in proc.stderr
    assert "--tools a,b,c or --profile recommended|all, and add --yes" in proc.stderr
    assert world.calls() == []


def test_a_change_without_a_terminal_needs_yes(world):
    proc = world.run("--tools", "governance")
    assert proc.returncode == 2 and "add --yes to go ahead" in proc.stderr
    assert world.calls() == [] and world.installed() == []


@pytest.mark.parametrize("args,message", [
    (("--purge",), "--purge goes with --remove only"),
    (("--tools", "memory", "--remove", "memory"), "--remove cannot be combined with --tools"),
    (("--profile", "some"), "unknown profile 'some'"),
    (("--bogus",), "unknown option '--bogus'"),
    (("--tools",), "--tools needs a value"),
])
def test_bad_command_lines(world, args, message):
    proc = world.run(*args)
    assert proc.returncode == 2 and message in proc.stderr


def test_dry_run_changes_nothing_and_prints_every_command(world):
    proc = ok(world.run("--profile", "all", "--dry-run"))
    assert world.calls() == [] and not world.bp.exists()
    assert "would run (in " in proc.stdout and "plugin install conductor-dev@bulletproof" in proc.stdout
    assert "Dry run: nothing was changed." in proc.stdout


def test_a_commit_that_is_not_the_catalogs_is_refused(world):
    (world.stub / "shas").write_text("")
    proc = world.run("--tools", "event-router", "--yes")
    assert proc.returncode == 1
    assert f"not the catalog's {TOOLS['event-router']['commit']}: not used" in proc.stderr
    assert not world.tool_dir("event-router").exists() and world.installed() == []


def test_a_download_that_is_not_the_catalogs_is_refused(world):
    proc = world.run("--tools", "agentxdr", "--yes", BP_CATALOG=str(ROOT / "catalog.json"))
    assert proc.returncode == 1
    assert f"not the catalog's {TOOLS['agentxdr']['install']['sha256']}: not used" in proc.stderr
    assert not (world.tool_dir("agentxdr") / "install.sh").exists() and world.installed() == []


def test_a_failed_install_keeps_what_came_before(world):
    proc = world.run("--tools", "governance,context-guard", "--yes",
                     STUB_FAIL="plugin install context-guard@bulletproof")
    assert proc.returncode == 1 and "context-guard: 'claude plugin install' failed" in proc.stderr
    assert world.installed() == ["governance"]


def test_a_marketplace_of_the_same_name_from_elsewhere_is_not_re_pointed(world):
    (world.stub / "marketplaces.json").write_text(
        '[{"name": "bulletproof", "source": "directory", "path": "/somewhere"}]')
    proc = world.run("--tools", "governance", "--yes")
    assert proc.returncode == 1 and "would re-point it" in proc.stderr
    assert not any("marketplace add" in c or "plugin install" in c for c in world.calls())


def test_a_broken_catalog_is_named(world, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"catalog": "x", "tools": [ }')
    proc = world.run("--list", BP_CATALOG=str(bad))
    assert proc.returncode == 1 and "is not valid JSON: " in proc.stderr
    worse = dict(CATALOG, tools=[dict(TOOLS["conductor-dev"], requires=["ghost"])], profiles={})
    bad.write_text(json.dumps(worse))
    proc = world.run("--list", BP_CATALOG=str(bad))
    assert proc.returncode == 1 and "conductor-dev requires ghost, which is not in the catalog" in proc.stderr
    bad.write_text('{"contract": "x", "contract": "y"}')
    proc = world.run("--list", BP_CATALOG=str(bad))
    assert proc.returncode == 1 and "the key contract appears twice in one object" in proc.stderr


def test_the_json_reader_takes_the_escapes_a_cli_may_print(world):
    (world.stub / "marketplaces.json").write_text(
        '[{"name": "other", "note": "a\\nb \\u00e9 \\t"}, '
        '{"name": "bulletproof", "repo": "BulletproofSoftwareAI/bulletproof-marketplace"}]')
    ok(world.run("--tools", "governance", "--yes"))
    calls = world.calls()
    assert any(c.endswith("plugin marketplace update bulletproof") for c in calls)
    assert not any("marketplace add" in c for c in calls)


# --- the checklist, on a real pseudo-terminal -----------------------------------------------

class Tty:
    def __init__(self, world: World, **extra):
        master, slave = pty.openpty()
        self.master = master
        self.proc = subprocess.Popen([SHELL, str(SCRIPT)], stdin=slave, stdout=slave, stderr=slave,
                                     env=world.env(TERM="dumb", **extra), close_fds=True)
        os.close(slave)
        self.out = ""

    def until(self, text: str, timeout: float = 30) -> str:
        end = time.monotonic() + timeout
        while text not in self.out:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"never saw {text!r}; screen:\n{self.out}")
            ready, _, _ = select.select([self.master], [], [], left)
            if ready:
                try:
                    chunk = os.read(self.master, 65536).decode(errors="replace")
                except OSError:
                    chunk = ""
                if not chunk:
                    raise AssertionError(f"ended before {text!r}; screen:\n{self.out}")
                self.out += chunk
        seen, self.out = self.out, self.out[self.out.index(text) + len(text):]
        return seen

    def send(self, line: str) -> None:
        os.write(self.master, (line + "\n").encode())

    def finish(self) -> int:
        try:
            while True:
                ready, _, _ = select.select([self.master], [], [], 30)
                if not ready:
                    break
                chunk = os.read(self.master, 65536)
                if not chunk:
                    break
                self.out += chunk.decode(errors="replace")
        except OSError:
            pass
        rc = self.proc.wait(timeout=30)
        os.close(self.master)
        return rc


def number_of(tool: str) -> int:
    return list(TOOLS).index(tool) + 1


def test_the_checklist_ticks_the_recommended_set_and_installs_it(world):
    tty = Tty(world)
    screen = tty.until("> ")
    for tid, t in TOOLS.items():
        box = "[x]" if tid in CATALOG["profiles"]["recommended"] else (" - " if t["status"] == "coming-soon" else "[ ]")
        assert f"  {box} {number_of(tid):2d}  {t['title']}" in screen, tid
    tty.send("")
    tty.until("[Y/n] ")
    tty.send("y")
    assert tty.finish() == 0, tty.out
    assert world.installed() == [t for t in CATALOG["profiles"]["recommended"] if t not in BUNDLED]


def test_the_checklist_will_not_drop_a_ticked_tool_that_cannot_install_silently(world, tmp_path):
    tty = Tty(world, BP_CATALOG=str(with_a_blocked_recommended_tool(world, tmp_path)))
    screen = tty.until("> ")
    assert f"  [x] {number_of('process-knowledge-mcp'):2d}  Process knowledge" in screen
    tty.send("")
    screen = tty.until("> ")
    assert "Process knowledge is ticked but cannot be installed yet" in screen
    tty.send(str(number_of("process-knowledge-mcp")))
    screen = tty.until("> ")
    assert f"   -  {number_of('process-knowledge-mcp'):2d}  Process knowledge" in screen
    tty.send("")
    tty.until("[Y/n] ")
    tty.send("y")
    assert tty.finish() == 0, tty.out
    assert world.installed() == [t for t in CATALOG["profiles"]["recommended"] if t not in BUNDLED]


def test_the_checklist_toggles_with_dependencies_and_q_changes_nothing(world):
    tty = Tty(world)
    tty.until("> ")
    tty.send("n")
    tty.until("> ")
    tty.send(str(number_of("conductor-dev")))
    screen = tty.until("> ")
    assert f"[x] {number_of('conductor-kernel'):2d}" in screen and f"[x] {number_of('conductor-dev'):2d}" in screen
    tty.send(str(number_of("conductor-kernel")))
    screen = tty.until("> ")
    assert f"[ ] {number_of('conductor-dev'):2d}" in screen
    tty.send(f"{number_of('process-knowledge-mcp')} 99 x")
    screen = tty.until("> ")
    assert "'x' is not a number in the list." in screen
    tty.send("q")
    assert tty.finish() == 0
    assert world.calls() == [] and world.installed() == []


# --- the dashboard's add line, in every state that shows it -------------------------------------

# The line the dashboard shows for a tool it does not see, from the app's own constants: one per
# tool with a light (lights.LightSpec.tool; the framed pages and panels use the same tools).
HINTS = {spec.tool: add_command(spec.tool) for spec in LIGHTS if spec.tool}
# A stack started by hand (docs/install.md, step 2), as compose names it: compose.yaml's name.
PROJECT = "bulletproofsoftware"
PROBE = "| ps -q --filter label=com.docker.compose.project="


def hint_args(tool: str) -> list[str]:
    script, *args = HINTS[tool].split()
    assert script == SCRIPT.name and args == ["--add", tool]
    return args


def started_by_hand(world) -> dict:
    """A stack started with step 2's own commands: no BP_HOME, no tools.env, and its compose
    project running."""
    (world.stack / "compose.yaml").write_text(f"name: {PROJECT}\nservices: {{}}\n")
    return {"STUB_RUNNING": PROJECT}


def shown(world, tool: str, state: str) -> bool:
    """Whether the dashboard shows the add line for ``tool`` in ``state``. Code Hardener's light
    reads its pairing key, which is not there in any state here (never set up, gone with a
    down -v). Every other light reads BP_TOOLS_NOT_INSTALLED from tools.env, which a stack
    started by hand does not have; once a tool is installed, a home app started before tools.env
    last changed can still name it."""
    if TOOLS[tool].get("self_detected") or state == "installed":
        return True
    env = world.stack / "tools.env"
    return state != "by-hand" and env.exists() and tool in not_installed(world)


def does_something(proc: subprocess.CompletedProcess) -> None:
    ok(proc)
    assert "nothing to add" not in proc.stdout and "Nothing to install" not in proc.stdout
    assert "would run (in " in proc.stdout or "would write " in proc.stdout, proc.stdout


def test_every_tool_with_a_light_is_in_the_catalog():
    assert set(HINTS) <= set(TOOLS)
    assert {"memory", "docs-portal", "compliance", "codehardener"} <= set(HINTS)


# Each state the dashboard can be in, set up with the installer's own commands (or none):
#   left-out:   installed with the dashboard alone, so every tool the stack runs is left out;
#   installed:  the tool installed too, and the dashboard does not see it (a down -v took Code
#               Hardener's key; a home app started before tools.env last changed);
#   by-hand:    a stack started by hand, which the installer has no record of.
STATES = ("left-out", "installed", "by-hand")


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("tool", sorted(HINTS))
def test_the_dashboards_add_line_does_something_in_every_state_that_shows_it(world, tool, state):
    running: dict = {}
    available = TOOLS[tool]["status"] == "available"
    if state == "by-hand":
        running = started_by_hand(world)
    else:
        ok(world.run("--tools", "dashboard", "--yes"))
        if state == "installed":
            if not available:
                pytest.skip(f"{tool} cannot be installed yet")
            ok(world.run("--add", tool, "--yes"))
    if not available:
        # A tool that cannot be installed yet is never named, so its light never asks for it.
        assert not shown(world, tool, state)
        return
    if not shown(world, tool, state):
        return
    world.log.write_text("")
    does_something(world.run(*hint_args(tool), "--dry-run", **running))
    assert world.calls() == []
    # For real, it leaves the tool counted as installed and the dashboard reading that, without
    # pulling or starting the stack a second way.
    proc = ok(world.run(*hint_args(tool), "--yes", **running))
    assert "nothing to add" not in proc.stdout
    assert tool not in not_installed(world)
    assert not any(c.endswith(" pull") for c in world.calls())


def test_add_codehardener_after_a_down_v_runs_its_setup_again(world):
    ok(world.run("--tools", "dashboard,codehardener", "--yes"))
    world.log.write_text("")
    proc = ok(world.run(*hint_args("codehardener"), "--yes"))
    assert "nothing to add" not in proc.stdout
    # The stack first, which the setup needs, then the setup, which keeps what works.
    assert world.calls() == [stack_up(world), f"codehardener-setup ran in {world.stack}"]
    assert world.installed() == ["dashboard", "codehardener"]
    assert "Set up again: codehardener" in proc.stdout
    # Without a terminal and --yes it asks first, as any change does.
    world.log.write_text("")
    proc = world.run(*hint_args("codehardener"))
    assert proc.returncode == 2 and "add --yes to go ahead" in proc.stderr and world.calls() == []


def test_add_codehardener_without_its_release_files_changes_nothing(world):
    ok(world.run("--tools", "dashboard,codehardener", "--yes"))
    (world.stack / "codehardener.bps.yaml").unlink()
    world.log.write_text("")
    proc = world.run(*hint_args("codehardener"), "--yes")
    assert proc.returncode == 1 and "codehardener needs codehardener.bps.yaml" in proc.stderr
    assert world.calls() == []


def test_add_of_a_tool_the_stack_runs_restarts_the_dashboard_with_the_current_tools_env(world):
    ok(world.run("--tools", "dashboard,memory", "--yes"))
    before = (world.stack / "tools.env").read_text()
    world.log.write_text("")
    ok(world.run(*hint_args("memory"), "--yes"))
    assert world.calls() == [stack_up(world)]
    assert (world.stack / "tools.env").read_text() == before
    assert world.installed() == ["dashboard"]


def test_a_failed_restart_while_setting_up_again_says_so(world):
    ok(world.run("--tools", "dashboard,codehardener", "--yes"))
    world.log.write_text("")
    proc = world.run(*hint_args("codehardener"), "--yes",
                     STUB_FAIL="compose --env-file images.lock --env-file tools.env up -d")
    assert proc.returncode == 1 and "starting the stack failed" in proc.stderr
    assert f"codehardener-setup ran in {world.stack}" not in world.calls()


def test_add_codehardener_on_a_stack_started_by_hand_counts_the_stack_in(world):
    running = started_by_hand(world)
    proc = ok(world.run(*hint_args("codehardener"), "--yes", **running))
    calls = world.calls()
    assert f"The dashboard stack ({PROJECT}) is already running" in proc.stdout
    # Not pulled or started a second way: the setup runs, then the stack reads tools.env.
    assert calls == [f"codehardener-setup ran in {world.stack}", stack_up(world)]
    assert world.installed() == ["dashboard", "codehardener"]
    assert sorted((world.bp / "picked-in-dashboard").read_text().split()) == sorted(BUNDLED)
    # Nothing the stack runs turns grey: tools.env names only tools outside it.
    assert set(not_installed(world)) == {t for t in NAMEABLE if t not in BUNDLED}


def test_a_stack_started_by_hand_is_counted_in_only_after_a_yes(world):
    running = started_by_hand(world)
    proc = world.run(*hint_args("codehardener"), **running)
    assert proc.returncode == 2 and "add --yes to go ahead" in proc.stderr
    assert world.calls() == [] and not world.bp.exists() and not (world.stack / "tools.env").exists()
    proc = ok(world.run(*hint_args("codehardener"), "--dry-run", **running))
    assert " pull" not in proc.stdout and "codehardener-setup.sh" in proc.stdout
    assert world.calls() == [] and not world.bp.exists()


def test_the_dashboard_on_a_stack_started_by_hand_is_counted_in_not_set_up_again(world):
    running = started_by_hand(world)
    proc = ok(world.run("--tools", "dashboard", "--yes", **running))
    assert "Now counted as installed" in proc.stdout
    assert world.calls() == [stack_up(world)]
    assert world.installed() == ["dashboard"]
    assert not BUNDLED & set(not_installed(world))


def test_a_stack_that_is_not_running_is_set_up_as_before(world):
    (world.stack / "compose.yaml").write_text(f"name: {PROJECT}\nservices: {{}}\n")
    ok(world.run(*hint_args("codehardener"), "--yes"))
    assert [p.split("| ", 2)[2] for p in world.probes()] == [
        f"ps -q --filter label=com.docker.compose.project={PROJECT}"]
    assert f"docker | {world.stack} | compose --env-file images.lock --env-file tools.env pull" in world.calls()
    assert BUNDLED <= set(not_installed(world))


def test_the_stacks_project_is_compose_project_name_then_compose_yamls_name_then_the_folder(world):
    ok(world.run("--tools", "dashboard", "--dry-run", COMPOSE_PROJECT_NAME="mine"))
    assert world.probes()[-1].endswith(PROBE + "mine")
    (world.stack / "compose.yaml").write_text("name: 'Quoted_Name'\nservices: {}\n")
    ok(world.run("--tools", "dashboard", "--dry-run"))
    assert world.probes()[-1].endswith(PROBE + "quoted_name")
    (world.stack / "compose.yaml").write_text("services: {}\n")
    ok(world.run("--tools", "dashboard", "--dry-run"))
    assert world.probes()[-1].endswith(PROBE + "stack")


def test_compose_project_name_is_the_stacks_alone(world):
    # The stack's commands use it; a tool beside the stack, installed or started again (AgentXDR
    # joining the stack on --add dashboard), keeps the compose project its own files make.
    ok(world.run("--tools", "agentxdr,markdown-for-agents", "--yes"))
    world.log.write_text("")
    ok(world.run("--add", "dashboard", "--yes", COMPOSE_PROJECT_NAME="mine"))
    ok(world.run("--add", "event-router", "--yes", COMPOSE_PROJECT_NAME="mine"))
    ok(world.run("--remove", "markdown-for-agents", "--yes", COMPOSE_PROJECT_NAME="mine"))
    ok(world.run("--add", "markdown-for-agents", "--yes", COMPOSE_PROJECT_NAME="mine"))
    restart = f"docker | {run_dir(world)} | compose up -d"
    assert restart in world.calls() and stack_up(world) in world.calls()
    # (docker ps and compose version, which only ask, aside.)
    seen = [ln for ln in (world.stub / "projects.log").read_text().splitlines()
            if " | compose " in ln and not ln.endswith(" | compose version")]
    # Its removal kept its data and its project record, so its reinstall is given that project
    # (the one its own files make), never the caller's.
    mfa = world.tool_dir("markdown-for-agents")
    reinstall = f"{mfa.name} | {mfa} | compose up -d --build"
    assert seen.count(reinstall) == 1, seen
    seen.remove(reinstall)
    assert seen and all(ln.startswith(f"mine | {world.stack} | ") for ln in seen), seen
    assert f"mine | {world.stack} | compose --env-file images.lock --env-file tools.env up -d" \
        in seen


def test_tools_away_from_the_stack_never_look_for_it(world):
    # (AgentXDR joins the stack with its overlay, so it looks: see the C5.3 tests below.)
    ok(world.run("--tools", "governance,markdown-for-agents", "--yes"))
    assert world.probes() == []


# --- AgentXDR beside the dashboard (C5.3) ------------------------------------------------------
# The dashboard's AgentXDR light asks http://agentxdr:8701/health on the stack's internal `xdr`
# network. AgentXDR runs as its own compose project in {dir}/run, so the picker writes
# agentxdr.bps.yaml (from beside the stack's files) there as compose.override.yaml, which a
# plain `docker compose up -d` in that folder merges unasked: while the dashboard is installed
# (or installed in the same run) and never otherwise.

OVERLAY_SOURCE = ROOT / "agentxdr" / "agentxdr.bps.yaml"


def overlay(world) -> Path:
    return world.tool_dir("agentxdr") / "run" / "compose.override.yaml"


def run_dir(world) -> str:
    return str(world.tool_dir("agentxdr") / "run")


def test_the_catalog_names_agentxdr_s_stack_overlay():
    assert TOOLS["agentxdr"]["stack_overlay"]["file"] == "agentxdr.bps.yaml"
    assert TOOLS["agentxdr"]["stack_overlay"]["why"]
    assert OVERLAY_SOURCE.is_file()
    assert [t for t in TOOLS if "stack_overlay" in TOOLS[t]] == ["agentxdr"]


@pytest.mark.parametrize("order", ["dashboard,agentxdr", "agentxdr,dashboard"])
def test_the_overlay_is_written_with_the_dashboard_before_agentxdr_installs(world, order):
    proc = ok(world.run("--tools", order, "--yes"))
    assert sorted(world.installed()) == ["agentxdr", "dashboard"]
    text = overlay(world).read_text()
    # The stack's own project (here the folder's name: its compose.yaml names none).
    assert "name: stack_xdr" in text and "${BP_PROJECT" not in text
    assert text.startswith("# Written by bulletproof-install.sh")
    body = OVERLAY_SOURCE.read_text().replace("${BP_PROJECT:-bulletproofsoftware}", "stack")
    assert text.endswith(body)
    calls = world.calls()
    # The dashboard starts first, so its network exists when AgentXDR's install starts it; the
    # file is there before AgentXDR's own install runs.
    stack_up = max(i for i, c in enumerate(calls) if c.startswith(f"docker | {world.stack} |")
                   and c.endswith(" up -d"))
    present = calls.index("override present")
    ran = next(i for i, c in enumerate(calls) if c.startswith("install.sh ran"))
    assert stack_up < present < ran
    assert f"wrote {overlay(world)}" in proc.stdout


def test_without_the_dashboard_there_is_no_overlay(world):
    proc = ok(world.run("--tools", "agentxdr", "--yes"))
    assert world.installed() == ["agentxdr"]
    assert not overlay(world).exists() and "override present" not in world.calls()
    assert "compose.override.yaml" not in proc.stdout
    # Nor is the released file needed.
    (world.stack / "agentxdr.bps.yaml").unlink()
    ok(world.run("--remove", "agentxdr", "--yes"))
    ok(world.run("--tools", "agentxdr", "--yes"))
    assert not overlay(world).exists()


def test_a_later_add_dashboard_writes_it_and_restarts_agentxdr(world):
    ok(world.run("--tools", "agentxdr", "--yes"))
    world.log.write_text("")
    ok(world.run("--add", "dashboard", "--yes"))
    assert overlay(world).is_file()
    calls = world.calls()
    stack_up = max(i for i, c in enumerate(calls) if c.startswith(f"docker | {world.stack} |")
                   and c.endswith(" up -d"))
    restart = calls.index(f"docker | {run_dir(world)} | compose up -d")
    assert stack_up < restart
    # AgentXDR's own install does not run again.
    assert not any(c.startswith("install.sh ran") for c in calls)


def test_add_agentxdr_to_an_installed_dashboard_starts_the_stack_first(world):
    # The stack may have been taken down since (its `xdr` network goes with it): it is started
    # before AgentXDR's own install starts AgentXDR with the overlay that needs that network.
    ok(world.run("--tools", "dashboard", "--yes"))
    world.log.write_text("")
    ok(world.run("--add", "agentxdr", "--yes"))
    calls = world.calls()
    assert stack_up(world) in calls
    assert calls.index(stack_up(world)) < calls.index("override present") < next(
        i for i, c in enumerate(calls) if c.startswith("install.sh ran"))
    assert world.installed() == ["dashboard", "agentxdr"]
    # When the stack cannot start, nothing of AgentXDR's is touched.
    ok(world.run("--remove", "agentxdr", "--purge", "--yes"))
    world.log.write_text("")
    proc = world.run("--add", "agentxdr", "--yes",
                     STUB_FAIL="compose --env-file images.lock --env-file tools.env up -d")
    assert proc.returncode == 1
    assert "dashboard: starting the stack, whose network agentxdr joins, failed; nothing else " \
           "was changed" in proc.stderr
    assert world.calls() == [stack_up(world)]
    assert not world.tool_dir("agentxdr").exists() and world.installed() == ["dashboard"]


def test_remove_dashboard_removes_it_and_restarts_agentxdr_before_the_stack_goes(world):
    ok(world.run("--tools", "dashboard,agentxdr", "--yes"))
    assert overlay(world).is_file()
    world.log.write_text("")
    ok(world.run("--remove", "dashboard", "--yes"))
    assert not overlay(world).exists()
    assert world.installed() == ["agentxdr"]
    calls = world.calls()
    restart = calls.index(f"docker | {run_dir(world)} | compose up -d")
    down = next(i for i, c in enumerate(calls) if c.startswith(f"docker | {world.stack} |")
                and c.endswith(" down"))
    # AgentXDR leaves the stack's network first, so the stack's `down` can remove it.
    assert restart < down
    # Removing another tool leaves it alone.
    world.log.write_text("")
    ok(world.run("--tools", "dashboard", "--yes"))
    assert overlay(world).is_file()
    world.log.write_text("")
    ok(world.run("--remove", "event-router", "--yes"))
    assert overlay(world).is_file()
    assert f"docker | {run_dir(world)} | compose up -d" not in world.calls()


def test_a_failed_restart_with_the_overlay_fails_the_run_and_the_same_command_retries(world):
    ok(world.run("--tools", "agentxdr", "--yes"))
    up = f"docker | {run_dir(world)} | compose up -d"
    # --add dashboard: AgentXDR does not start again joined to the stack. The run fails, and the
    # file is put back as it was (absent), so the same command writes it and starts it again.
    proc = world.run("--add", "dashboard", "--yes", STUB_FAIL="compose up -d")
    assert proc.returncode == 1 and "Installed: dashboard" not in proc.stdout
    assert ("agentxdr: starting it again with its compose.override.yaml written failed, so that "
            "file is put back as it was") in proc.stderr
    assert not overlay(world).exists()
    assert world.installed() == ["agentxdr", "dashboard"]
    world.log.write_text("")
    ok(world.run("--add", "dashboard", "--yes"))
    assert overlay(world).is_file() and up in world.calls()
    # --remove dashboard: AgentXDR still holds the stack's network, so the stack is not taken
    # down; the file is back and the same command retries.
    world.log.write_text("")
    proc = world.run("--remove", "dashboard", "--yes", STUB_FAIL="compose up -d")
    assert proc.returncode == 1
    assert "compose.override.yaml removed failed, so that file is put back" in proc.stderr
    assert overlay(world).is_file() and world.installed() == ["agentxdr", "dashboard"]
    assert not any(c.startswith(f"docker | {world.stack} |") and c.endswith(" down")
                   for c in world.calls())
    ok(world.run("--remove", "dashboard", "--yes"))
    assert not overlay(world).exists() and world.installed() == ["agentxdr"]


def test_the_same_tools_command_retries_a_failed_restart_with_the_overlay(world):
    # --tools records the dashboard before AgentXDR starts again joined to it; when that start
    # fails the file is put back, and the same --tools command, with nothing left to install,
    # still writes it and starts AgentXDR again (not only --add, which sets a tool up again).
    ok(world.run("--tools", "agentxdr", "--yes"))
    up = f"docker | {run_dir(world)} | compose up -d"
    proc = world.run("--tools", "dashboard", "--yes", STUB_FAIL="compose up -d")
    assert proc.returncode == 1 and "file is put back as it was" in proc.stderr
    assert not overlay(world).exists() and world.installed() == ["agentxdr", "dashboard"]
    proc = ok(world.run("--tools", "dashboard", "--dry-run"))
    assert f"would write {overlay(world)}" in proc.stdout and not overlay(world).exists()
    assert proc.stdout.count(f"would write {overlay(world)}") == 1
    world.log.write_text("")
    proc = ok(world.run("--tools", "dashboard", "--yes"))
    assert "a stack overlay is not up to date" in proc.stdout
    assert overlay(world).is_file() and world.calls() == [up]
    # Up to date: nothing to do, and nothing is run.
    world.log.write_text("")
    proc = ok(world.run("--tools", "dashboard", "--yes"))
    assert "Nothing to install." in proc.stdout and world.calls() == []


def test_a_dry_run_writes_nothing(world):
    proc = ok(world.run("--tools", "dashboard,agentxdr", "--dry-run"))
    assert f"would write {overlay(world)}" in proc.stdout
    assert not overlay(world).exists() and world.installed() == []
    ok(world.run("--tools", "agentxdr", "--yes"))
    proc = ok(world.run("--add", "dashboard", "--dry-run"))
    assert f"would write {overlay(world)}" in proc.stdout
    assert f"would run (in {run_dir(world)}): docker compose up -d" in proc.stdout
    assert not overlay(world).exists() and world.installed() == ["agentxdr"]
    ok(world.run("--add", "dashboard", "--yes"))
    proc = ok(world.run("--remove", "dashboard", "--dry-run"))
    assert f"would remove {overlay(world)}" in proc.stdout and overlay(world).is_file()


def test_the_released_file_is_needed_with_the_dashboard_and_checked_first(world):
    (world.stack / "agentxdr.bps.yaml").unlink()
    proc = world.run("--tools", "dashboard,agentxdr", "--yes")
    assert proc.returncode == 1
    assert (f"agentxdr needs agentxdr.bps.yaml in {world.stack}: download it from the same "
            f"release as this script") in proc.stderr
    assert world.installed() == [] and world.calls() == [] and not overlay(world).exists()
    # The same for a later --add dashboard while AgentXDR is installed.
    ok(world.run("--tools", "agentxdr", "--yes"))
    world.log.write_text("")
    proc = world.run("--add", "dashboard", "--yes")
    assert proc.returncode == 1 and "agentxdr needs agentxdr.bps.yaml" in proc.stderr
    assert world.installed() == ["agentxdr"] and world.calls() == []


def test_an_override_the_installer_did_not_write_is_left_alone(world):
    ok(world.run("--tools", "agentxdr", "--yes"))
    overlay(world).write_text("services: {agentxdr: {mem_limit: 1g}}\n")
    proc = ok(world.run("--add", "dashboard", "--yes"))
    assert overlay(world).read_text() == "services: {agentxdr: {mem_limit: 1g}}\n"
    assert "was not written by bulletproof-install.sh; it is left as it is" in proc.stderr
    proc = ok(world.run("--remove", "dashboard", "--yes"))
    assert overlay(world).read_text() == "services: {agentxdr: {mem_limit: 1g}}\n"


@pytest.mark.parametrize("name", ["compose.override.yml", "docker-compose.override.yml",
                                  "docker-compose.override.yaml"])
def test_an_override_under_another_name_compose_loads_is_left_active(world, name):
    # Compose merges one override file of the folder, so writing compose.override.yaml beside
    # the user's would shadow it (or be ignored): neither is written, and the user's stays.
    ok(world.run("--tools", "agentxdr", "--yes"))
    mine = overlay(world).parent / name
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text("services: {agentxdr: {mem_limit: 1g}}\n")
    proc = ok(world.run("--add", "dashboard", "--yes"))
    assert not overlay(world).exists()
    assert mine.read_text() == "services: {agentxdr: {mem_limit: 1g}}\n"
    assert f"{mine} was not written by bulletproof-install.sh; it is left as it is" in proc.stderr
    assert f"docker | {run_dir(world)} | compose up -d" not in world.calls()
    ok(world.run("--remove", "dashboard", "--yes"))
    assert mine.read_text() == "services: {agentxdr: {mem_limit: 1g}}\n"


@pytest.mark.parametrize("name", ["compose.override.yml", "docker-compose.override.yml",
                                  "docker-compose.override.yaml"])
def test_remove_dashboard_takes_the_written_overlay_beside_one_the_user_added_later(world, name):
    ok(world.run("--tools", "dashboard,agentxdr", "--yes"))
    mine = overlay(world).parent / name
    mine.write_text("services: {agentxdr: {mem_limit: 1g}}\n")
    world.log.write_text("")
    proc = ok(world.run("--remove", "dashboard", "--yes"))
    # The one this script wrote goes, and AgentXDR starts again off the stack's network before
    # the stack goes; the user's stays.
    assert not overlay(world).exists() and f"removed {overlay(world)}" in proc.stdout
    assert mine.read_text() == "services: {agentxdr: {mem_limit: 1g}}\n"
    calls = world.calls()
    down = next(i for i, c in enumerate(calls) if c.startswith(f"docker | {world.stack} |")
                and c.endswith(" down"))
    assert calls.index(f"docker | {run_dir(world)} | compose up -d") < down
    assert world.installed() == ["agentxdr"]


def test_add_agentxdr_on_a_stack_started_by_hand_counts_the_stack_in_and_joins_it(world):
    running = started_by_hand(world)
    proc = ok(world.run("--add", "agentxdr", "--yes", **running))
    assert f"The dashboard stack ({PROJECT}) is already running" in proc.stdout
    assert world.installed() == ["dashboard", "agentxdr"]
    # The overlay names the running stack's network, and is there before AgentXDR's install.
    assert f"name: {PROJECT}_xdr" in overlay(world).read_text()
    calls = world.calls()
    assert calls.index("override present") < next(
        i for i, c in enumerate(calls) if c.startswith("install.sh ran"))
    # tools.env is brought up to date and the stack reads it, without being pulled again.
    assert stack_up(world) in calls and not any(c.endswith(" pull") for c in calls)
    assert "agentxdr" not in not_installed(world) and not BUNDLED & set(not_installed(world))


def test_removing_agentxdr_takes_its_overlay_and_keeps_one_the_user_wrote(world, tmp_path):
    ok(world.run("--tools", "dashboard,agentxdr", "--yes"))
    proc = ok(world.run("--remove", "agentxdr", "--dry-run"))
    assert f"would remove {overlay(world)}" in proc.stdout and overlay(world).is_file()
    world.log.write_text("")
    proc = ok(world.run("--remove", "agentxdr", "--yes"))
    # Gone after its `down`; the folder, with its secrets, is kept.
    assert not overlay(world).exists() and world.env_file("agentxdr").is_file()
    assert f"docker | {run_dir(world)} | compose down" in world.calls()
    assert f"removed {overlay(world)}" in proc.stdout
    assert world.installed() == ["dashboard"]
    # One the user wrote stays.
    mine = World(tmp_path / "mine")
    ok(mine.run("--tools", "dashboard,agentxdr", "--yes"))
    overlay(mine).write_text("services: {agentxdr: {mem_limit: 1g}}\n")
    ok(mine.run("--remove", "agentxdr", "--yes"))
    assert overlay(mine).read_text() == "services: {agentxdr: {mem_limit: 1g}}\n"


def test_add_agentxdr_again_starts_it_when_its_overlay_is_already_in_place(world):
    ok(world.run("--tools", "dashboard,agentxdr,memory", "--yes"))
    before = overlay(world).read_text()
    world.log.write_text("")
    proc = ok(world.run("--add", "agentxdr", "--yes"))
    up = f"docker | {run_dir(world)} | compose up -d"
    calls = world.calls()
    # Started once, after the stack that makes its network; the file is unchanged.
    assert calls.count(up) == 1 and calls.index(stack_up(world)) < calls.index(up)
    assert overlay(world).read_text() == before and "Set up again: agentxdr" in proc.stdout
    proc = world.run("--add", "agentxdr", "--yes", STUB_FAIL="compose up -d")
    assert proc.returncode == 1 and "agentxdr: starting it failed" in proc.stderr
    # Setting another tool up again leaves it alone.
    world.log.write_text("")
    ok(world.run("--add", "memory", "--yes"))
    assert up not in world.calls()


def test_installing_another_tool_does_not_need_agentxdr_s_overlay_file(world):
    ok(world.run("--tools", "dashboard,agentxdr", "--yes"))
    before = overlay(world).read_text()
    (world.stack / "agentxdr.bps.yaml").unlink()
    ok(world.run("--add", "governance", "--yes"))
    assert world.installed() == ["dashboard", "agentxdr", "governance"]
    assert overlay(world).read_text() == before
    # Nor does setting up again a tool the stack runs (the repair path).
    ok(world.run("--add", "memory", "--yes"))
    assert overlay(world).read_text() == before
    # Setting AgentXDR itself up again still needs it, before any change.
    world.log.write_text("")
    proc = world.run("--add", "agentxdr", "--yes")
    assert proc.returncode == 1 and "agentxdr needs agentxdr.bps.yaml" in proc.stderr
    assert world.calls() == []


# --- the compose project a service runs in ---------------------------------------------------
# A service's install records the compose project its own files make (BP_HOME/projects/<tool>),
# and a later repair, restart or removal names it, whatever COMPOSE_PROJECT_NAME the caller has
# then. One installed before that record (the old installer gave its install the caller's
# COMPOSE_PROJECT_NAME) is looked up by its containers, never guessed.

DISCOVER = "| ps -a --filter label=com.docker.compose.project.working_dir="


def project_record(world) -> Path:
    return world.bp / "projects" / "agentxdr"


def containers(world, *projects: str) -> None:
    # What docker ps says: the compose projects of the containers started from AgentXDR's folder.
    (world.stub / "containers").write_text("".join(f"{run_dir(world)}\t{p}\n" for p in projects))


def test_an_install_records_its_compose_project_and_its_removal_uses_it(world):
    ok(world.run("--tools", "agentxdr", "--dry-run"))
    assert not (world.bp / "projects").exists()
    ok(world.run("--tools", "dashboard,agentxdr", "--yes"))
    # Its own files' project (the folder's name: its compose files name none), mode 0600; none
    # for the stack, whose project COMPOSE_PROJECT_NAME names.
    assert project_record(world).read_text() == "run\n"
    assert stat.S_IMODE(project_record(world).stat().st_mode) == 0o600
    assert [p.name for p in (world.bp / "projects").iterdir()] == ["agentxdr"]
    # A caller's name for the stack never moves it, and no container is asked about.
    world.log.write_text("")
    ok(world.run("--remove", "agentxdr", "--yes", COMPOSE_PROJECT_NAME="mine"))
    calls = world.calls()
    assert f"docker | {run_dir(world)} | compose down" in calls
    assert not any(DISCOVER in c for c in calls)
    assert not any(f"| {run_dir(world)} |" in ln
                   for ln in (world.stub / "projects.log").read_text().splitlines())
    # Its data is kept, and so is its record.
    assert project_record(world).read_text() == "run\n" and world.installed() == ["dashboard"]
    # The record, not what its files say now, names the project it was started in.
    ok(world.run("--add", "agentxdr", "--yes"))
    (Path(run_dir(world)) / "compose.yaml").write_text("name: renamed\nservices: {}\n")
    proc = ok(world.run("--remove", "agentxdr", "--dry-run", COMPOSE_PROJECT_NAME="mine"))
    assert f"would run (in {run_dir(world)}): docker compose -p run down" in proc.stdout


def test_a_service_installed_before_projects_were_recorded_keeps_the_project_it_runs_in(world, tmp_path):
    # Installed by the old installer under COMPOSE_PROJECT_NAME=custom: no record.
    ok(world.run("--tools", "agentxdr", "--yes"))
    project_record(world).unlink()
    containers(world, "custom")
    proc = ok(world.run("--remove", "agentxdr", "--dry-run", COMPOSE_PROJECT_NAME="mine"))
    assert f"would run (in {run_dir(world)}): docker compose -p custom down" in proc.stdout
    assert not project_record(world).exists()
    world.log.write_text("")
    proc = ok(world.run("--remove", "agentxdr", "--yes", COMPOSE_PROJECT_NAME="mine"))
    assert "its containers run in the compose project custom" in proc.stdout
    calls = world.calls()
    assert DISCOVER in calls[0]
    assert calls[1] == f"docker | {run_dir(world)} | compose -p custom stop"
    assert f"docker | {run_dir(world)} | compose -p custom down" in calls
    assert not any(c.startswith(f"docker | {run_dir(world)} | compose ") and " -p custom " not in c
                   for c in calls)
    # Its data is kept, and so is the record of the project it is in.
    assert world.installed() == [] and project_record(world).read_text() == "custom\n"
    # A restart (--add dashboard joins it to the stack) finds it the same way, and records it.
    old = World(tmp_path / "old")
    ok(old.run("--tools", "agentxdr", "--yes"))
    project_record(old).unlink()
    containers(old, "custom")
    old.log.write_text("")
    ok(old.run("--add", "dashboard", "--yes", COMPOSE_PROJECT_NAME="mine"))
    assert f"docker | {run_dir(old)} | compose -p custom up -d" in old.calls()
    assert project_record(old).read_text() == "custom\n"
    old.log.write_text("")
    ok(old.run("--remove", "agentxdr", "--yes"))
    assert not any(DISCOVER in c for c in old.calls())
    assert f"docker | {run_dir(old)} | compose -p custom down" in old.calls()


@pytest.mark.parametrize("found", [[], ["custom", "agentxdr"]])
def test_removing_a_service_whose_project_is_unknown_changes_nothing(world, found):
    ok(world.run("--tools", "agentxdr", "--yes"))
    project_record(world).unlink()
    containers(world, *found)
    for purge in ([], ["--purge"]):
        world.log.write_text("")
        proc = world.run("--remove", "agentxdr", *purge, "--yes")
        assert proc.returncode == 1 and "nothing was changed" in proc.stderr
        assert (f"Write the name of the compose project it runs in to {project_record(world)}"
                in proc.stderr)
        if found:
            assert "containers of more than one compose project" in proc.stderr
            assert "agentxdr custom" in proc.stderr
        else:
            assert f"no container, running or stopped, was started from {run_dir(world)}" in proc.stderr
        assert [c for c in world.calls() if DISCOVER not in c] == []
        assert world.installed() == ["agentxdr"] and world.tool_dir("agentxdr").is_dir()
        assert not project_record(world).exists()
    # A restart falls back to its own files' project only when no container of its folder
    # exists; beside more than one project it is not run.
    world.log.write_text("")
    proc = world.run("--add", "dashboard", "--yes")
    if found:
        assert proc.returncode == 1 and "its compose commands are not run" in proc.stderr
        assert not any(c.startswith(f"docker | {run_dir(world)} | compose") for c in world.calls())
    else:
        ok(proc)
        assert f"docker | {run_dir(world)} | compose up -d" in world.calls()
    assert not project_record(world).exists()
    # The name written there as the message says is used.
    project_record(world).write_text("custom\n")
    ok(world.run("--remove", "agentxdr", "--yes"))
    assert f"docker | {run_dir(world)} | compose -p custom down" in world.calls()


def test_a_removal_that_keeps_the_data_keeps_its_project_for_the_reinstall(world):
    # Installed by the old installer under COMPOSE_PROJECT_NAME=custom: no record, its
    # containers say which project it is in.
    ok(world.run("--tools", "agentxdr", "--yes"))
    project_record(world).unlink()
    containers(world, "custom")
    proc = ok(world.run("--remove", "agentxdr", "--yes"))
    assert f"docker | {run_dir(world)} | compose -p custom down" in world.calls()
    # Its volumes are kept, so the project they are in is too.
    assert world.installed() == [] and project_record(world).read_text() == "custom\n"
    assert f"kept {project_record(world)}" in proc.stdout
    # Its containers are gone; the reinstall starts it in that project, with its kept volume
    # and node identity, whatever COMPOSE_PROJECT_NAME the caller has.
    (world.stub / "containers").unlink()
    (world.stub / "projects.log").write_text("")
    world.log.write_text("")
    proc = ok(world.run("--add", "agentxdr", "--yes", COMPOSE_PROJECT_NAME="mine"))
    assert "its install starts it in the compose project custom" in proc.stdout
    assert [ln for ln in (world.stub / "projects.log").read_text().splitlines()
            if ln.endswith(" | install.sh")] == [f"custom | {world.tool_dir('agentxdr')} | install.sh"]
    assert world.installed() == ["agentxdr"] and project_record(world).read_text() == "custom\n"
    assert not any(DISCOVER in c for c in world.calls())
    # A purge deletes its volumes, and its record with them.
    world.log.write_text("")
    ok(world.run("--remove", "agentxdr", "--purge", "--yes"))
    assert f"docker | {run_dir(world)} | compose -p custom down -v" in world.calls()
    assert world.installed() == [] and not project_record(world).exists()


def test_the_project_recorded_is_the_one_compose_resolves_with_the_users_override(world):
    # The user's compose.override.yaml, which the install loads, names the project `custom`:
    # docker compose config says so (the stub, from compose-names).
    (world.stub / "compose-names").write_text(f"{run_dir(world)}\tcustom\n")
    ok(world.run("--tools", "agentxdr", "--yes", COMPOSE_PROJECT_NAME="mine"))
    assert project_record(world).read_text() == "custom\n"
    # While the override names it, its compose commands need no -p.
    proc = ok(world.run("--remove", "agentxdr", "--dry-run"))
    assert f"would run (in {run_dir(world)}): docker compose down" in proc.stdout
    # The override gone, its files make `run`: the recorded project is named, never the empty one.
    (world.stub / "compose-names").unlink()
    proc = ok(world.run("--remove", "agentxdr", "--dry-run"))
    assert f"would run (in {run_dir(world)}): docker compose -p custom down" in proc.stdout
    # docker compose config failing stops a removal before any change.
    world.log.write_text("")
    proc = world.run("--remove", "agentxdr", "--yes", STUB_FAIL="compose config")
    assert proc.returncode == 1 and "'docker compose config' failed" in proc.stderr
    assert "nothing was changed" in proc.stderr
    assert world.calls() == [] and world.installed() == ["agentxdr"]
    assert project_record(world).read_text() == "custom\n"


def test_a_reinstall_beside_data_an_old_installer_kept_starts_it_in_that_project(world):
    # Installed under COMPOSE_PROJECT_NAME=custom and removed with its data kept by the old
    # installer: its folder and its volumes are left, with no container and no record.
    ok(world.run("--tools", "agentxdr", "--yes"))
    ok(world.run("--remove", "agentxdr", "--yes"))
    project_record(world).unlink()
    assert world.installed() == [] and Path(run_dir(world)).is_dir()
    (world.stub / "compose-volumes").write_text("ledger\n")
    (world.stub / "volumes").write_text("custom ledger\nother cache\n data\n")
    (world.stub / "projects.log").write_text("")
    world.log.write_text("")
    # A dry run says so and records nothing.
    proc = ok(world.run("--add", "agentxdr", "--dry-run"))
    assert "the volumes of its compose file are in the compose project custom" in proc.stdout
    assert not project_record(world).exists()
    # Its install starts it there, whatever COMPOSE_PROJECT_NAME the caller has, and records it.
    proc = ok(world.run("--add", "agentxdr", "--yes", COMPOSE_PROJECT_NAME="mine"))
    assert "the volumes of its compose file are in the compose project custom" in proc.stdout
    assert [ln for ln in (world.stub / "projects.log").read_text().splitlines()
            if ln.endswith(" | install.sh")] == [f"custom | {world.tool_dir('agentxdr')} | install.sh"]
    assert world.installed() == ["agentxdr"] and project_record(world).read_text() == "custom\n"
    # Its volumes in more than one project: its install is not started, and nothing is recorded.
    ok(world.run("--remove", "agentxdr", "--yes"))
    project_record(world).unlink()
    (world.stub / "volumes").write_text("custom ledger\nrun ledger\n")
    world.log.write_text("")
    proc = world.run("--add", "agentxdr", "--yes")
    assert proc.returncode == 1 and "in more than one compose project (custom run)" in proc.stderr
    assert f"Write the name of the compose project its kept data is in to {project_record(world)}" \
        in proc.stderr
    assert not any(c.startswith("install.sh ran") for c in world.calls())
    assert world.installed() == [] and not project_record(world).exists()
    # The one project its volume names match is a live install from another folder: never
    # adopted, its install is not started, and nothing is recorded.
    (world.stub / "volumes").write_text("custom ledger\n")
    (world.stub / "containers").write_text("/elsewhere/agentxdr\tcustom\n")
    world.log.write_text("")
    proc = world.run("--add", "agentxdr", "--yes")
    assert proc.returncode == 1 and \
        "in the compose project custom, which still has containers started from another folder" \
        in proc.stderr
    assert not any(c.startswith("install.sh ran") for c in world.calls())
    assert world.installed() == [] and not project_record(world).exists()
    (world.stub / "containers").unlink()
    # A fresh install, with no folder kept, never asks.
    world.log.write_text("")
    ok(world.run("--add", "markdown-for-agents", "--yes"))
    assert not any(DISCOVER in c or "| volume ls " in c for c in world.calls())


def test_the_overlay_joins_the_network_of_the_project_the_stacks_env_file_names(world):
    # BP_STACK_ENV_FILE sets COMPOSE_PROJECT_NAME: the dashboard's compose commands, which name
    # that file, run the stack as `custom`, so its network is custom_xdr.
    (world.stack / "stack.env").write_text("BP_INIT_IMAGE=stub\nCOMPOSE_PROJECT_NAME=custom\n")
    proc = ok(world.run("--tools", "dashboard,agentxdr", "--yes", BP_STACK_ENV_FILE="stack.env"))
    assert "name: custom_xdr" in overlay(world).read_text()
    assert "joins it to the dashboard stack custom" in proc.stdout
    # COMPOSE_PROJECT_NAME in the caller's shell comes first, as Compose takes it.
    ok(world.run("--remove", "dashboard", "--yes", BP_STACK_ENV_FILE="stack.env"))
    ok(world.run("--add", "dashboard", "--yes", BP_STACK_ENV_FILE="stack.env",
                 COMPOSE_PROJECT_NAME="mine"))
    assert "name: mine_xdr" in overlay(world).read_text()
