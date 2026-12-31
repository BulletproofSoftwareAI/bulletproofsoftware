"""Task 4.2 (M4 slice S5): the Bulletproof plugins are baked into the -workspace image and
installed offline as bp.

The image carries /opt/bp/claude-seed (build/seed_marketplace.py: the marketplace "bulletproof"
with its seven plugins at their components.lock tags, root's, read-only) and
governance's venv at /opt/bp/governance/venv (linked from /usr/local/governance-venv).
/opt/bp/libexec/bp-claude-plugins, as bp (uid 7400), runs `claude plugin marketplace add
/opt/bp/claude-seed/marketplace` and `claude plugin install <name>@bulletproof` for each of the
seven, then checks `claude plugin list --json`. The terminal's start (slice S9) will run it; here
the tests run it themselves, in throwaway containers of the image as the terminal will run:
uid 7400 with group 7401 (to read the claude-code volume, mounted read-only), a read-only root,
CLAUDE_CONFIG_DIR=/data/claude and HOME=/home/bp on tmpfs owned by 7400, and NO network
(`--network none`: not even the stack's internal networks). No sign-in: the config directory is
empty, with no credentials file.

Two groups:
  - the image alone (no network, no Claude Code): the seed and the venv as shipped;
  - `live` as well as `container`: they need the real `claude` binary, which no image carries
    (Task 4.1); the module installs it once through the stack's claude-install one-shot, which
    downloads the pinned release from Anthropic's host through egress. After that every plugin
    command runs with no network at all. They settle what the S0 facts file left open:
      claim 4 ("fully offline install" is not documented): test_plugin_install_offline;
      claim 5 (whether a reinstall replaces a changed file of an installed plugin is NOT
      DOCUMENTED): test_plugin_tamper_and_reinstall_experiment, which reports what it found
      as a pytest warning and fails only on a broken invariant, not on either answer.

Written with the slice; NOT run by its builder (the conductor runs the container suite). The
image build needs the seven components staged first (images/workspace/Dockerfile, "Task 4.2").
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import uuid
import warnings

import pytest

from compose_harness import REPO_ROOT, Stack, new_project_name

sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO_ROOT / "build"))
import seed_marketplace as sm  # noqa: E402

pytestmark = pytest.mark.container

LABEL = "bp-test-workspace-plugins"
SEED = "/opt/bp/claude-seed"
INSTALLER = "/opt/bp/libexec/bp-claude-plugins"
# The two seeds the image's rootfs (images/workspace/Dockerfile:170) puts at the top of
# /opt/bp/claude-seed after the plugins stage built the manifest and the build verified it
# (:155-160): slice S7's settings and Task 4.3's judge seed. The manifest does not list them, so
# the seed test checks each against the repository's bytes, and that the rootfs holds nothing
# else there (so nothing replaces the verified manifest); moving them into the manifest is a
# release-two follow-up (SECURITY.md).
ROOTFS_SEEDS = ("settings.json", "validation-gate-config.json")
ROOTFS_SEED_DIR = REPO_ROOT / "images" / "workspace" / "rootfs" / SEED.lstrip("/")


def locked() -> dict:
    """name -> version for the seed's plugins, from components.lock itself."""
    return {p["name"]: p["version"] for p in sm.plan_from_lock(REPO_ROOT / "components.lock")["plugins"]}


def seed_differences(found: dict, manifest_files: dict) -> dict:
    """found (every regular file under the seed but manifest.json -> its sha256) against what
    the seed must hold: the manifest's files at the manifest's sha256 and the two rootfs seeds
    at the repository's. Empty lists when they agree; a stray, a missing or a changed file
    each shows by name. The rootfs must hold exactly the two seeds at the seed's place, so it
    cannot replace the manifest that the build verified."""
    rootfs = sorted(p.name for p in ROOTFS_SEED_DIR.iterdir())
    assert rootfs == sorted(ROOTFS_SEEDS), f"the rootfs seed directory holds {rootfs}"
    want = {rel: entry["sha256"] for rel, entry in manifest_files.items()}
    for name in ROOTFS_SEEDS:
        assert name not in want, f"the manifest lists {name}, a rootfs seed"
        want[name] = hashlib.sha256((ROOTFS_SEED_DIR / name).read_bytes()).hexdigest()
    return {"extra": sorted(set(found) - set(want)), "missing": sorted(set(want) - set(found)),
            "changed": sorted(rel for rel in set(found) & set(want) if found[rel] != want[rel])}


def workspace_image() -> str:
    # The -workspace image, by the service that builds it (Milestone 4, slice S8).
    return Stack(new_project_name()).config()["services"]["project-state"]["image"]


def docker(*args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def terminal(image: str, argv: list[str], *, volume: str | None = None,
             user: str = "7400:7400") -> subprocess.CompletedProcess:
    """A throwaway container of the -workspace image as the terminal will run: bp, group 7401,
    read-only root, no capabilities, no network; /data/claude and /home/bp empty tmpfs of bp's;
    the claude-code volume read-only when given. argv runs with no shell around it."""
    args = ["run", "--rm", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
            "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--user", user, "--group-add", "7401",
            "--tmpfs", "/tmp", "--tmpfs", "/data/claude:rw,uid=7400,gid=7400,mode=0700",
            "--tmpfs", "/home/bp:rw,uid=7400,gid=7400,mode=0700",
            "-e", "HOME=/home/bp", "-e", "CLAUDE_CONFIG_DIR=/data/claude"]
    if volume:
        args += ["--mount", f"type=volume,source={volume},target=/opt/claude-code,readonly"]
    args += ["--entrypoint", argv[0], image, *argv[1:]]
    return docker(*args)


def python_in(image: str, script: str, **kw) -> subprocess.CompletedProcess:
    return terminal(image, ["/usr/bin/python3", "-I", "-B", "-c", script], **kw)


# --- the image alone -----------------------------------------------------------------------

SEED_PROBE = r"""
import hashlib, json, os, stat
seed = "/opt/bp/claude-seed"
out = {"bad": [], "writes": []}
manifest = json.load(open(os.path.join(seed, "manifest.json")))
files = {}
def unlistable(error):
    raise error  # a directory bp cannot list would hide its files from the hash check
for d, dirs, names in os.walk(seed, onerror=unlistable):
    for n in [""] + dirs + names:
        p = os.path.join(d, n) if n else d
        st = os.lstat(p)
        rel = os.path.relpath(p, seed)
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)) or st.st_uid != 0 \
                or st.st_gid != 0 or st.st_mode & 0o022:
            out["bad"].append([rel, oct(st.st_mode), st.st_uid, st.st_gid])
        if stat.S_ISREG(st.st_mode) and rel != "manifest.json":
            files[rel] = hashlib.sha256(open(p, "rb").read()).hexdigest()
out["files"] = files
out["manifest_files"] = manifest["files"]
out["plugins"] = {p["name"]: p["version"] for p in manifest["plugins"]}
target = os.path.join(seed, "marketplace", "plugins", "governance", "hooks", "hooks.json")
for attempt in ("append", "rename", "chmod", "create", "replace-catalogue"):
    try:
        if attempt == "append":
            open(target, "a").write("x")
        elif attempt == "rename":
            os.rename(target, target + ".x")
        elif attempt == "chmod":
            os.chmod(target, 0o666)
        elif attempt == "create":
            open(os.path.join(seed, "marketplace", "plugins", "x"), "w").write("x")
        else:
            with open("/tmp/x", "w") as f:
                f.write("{}")
            os.replace("/tmp/x", os.path.join(seed, "marketplace", ".claude-plugin", "marketplace.json"))
        out["writes"].append(attempt)
    except OSError:
        pass
print(json.dumps(out))
"""


def test_seed_in_the_image_is_roots_read_only_and_the_lock(tmp_path):
    """As bp: every entry of /opt/bp/claude-seed is root:root, no link, nothing writable by
    group or others, nothing but regular files and directories; append, rename, chmod, create
    and replace all fail; every file has the manifest's sha256 but the two rootfs seeds
    (slice S7's settings.json and Task 4.3's validation-gate-config.json, root's like the rest),
    which have the repository's bytes, and nothing else is there but the manifest itself; the
    manifest names the seven at the lock's versions."""
    image = workspace_image()
    proc = python_in(image, SEED_PROBE)
    assert proc.returncode == 0, proc.stderr
    found = json.loads(proc.stdout)
    assert found["bad"] == [], found["bad"][:20]
    assert found["writes"] == [], found["writes"]
    assert seed_differences(found["files"], found["manifest_files"]) == {
        "extra": [], "missing": [], "changed": []}
    assert found["plugins"] == locked()


def test_governance_venv_imports_offline_and_is_found_without_a_variable():
    """As bp, no network, no environment: governance's default interpreter path,
    /usr/local/governance-venv/bin/python3 (its hooks try it when GOVERNANCE_PYTHON is unset),
    is the venv and imports governance's four packages; the venv holds no pip and nothing bp can
    write."""
    image = workspace_image()
    script = ("import sys, httpx, numpy, qdrant_client, yaml; "
              "print(sys.prefix, yaml.__version__, numpy.__version__)")
    proc = terminal(image, ["/usr/local/governance-venv/bin/python3", "-I", "-B", "-c", script])
    assert proc.returncode == 0, proc.stderr
    prefix, yaml_version, _numpy = proc.stdout.split()
    assert prefix in ("/usr/local/governance-venv", "/opt/bp/governance/venv"), proc.stdout
    assert yaml_version == "6.0.3", proc.stdout
    # Every name pip and setuptools install (the package, its dist-info, the bin/pip* scripts,
    # pkg_resources, _distutils_hack and its .pth); not 'pip*', which also matches pydantic's
    # own pydantic/experimental/pipeline.py and its bytecode.
    installers = ("-name pip -o -name 'pip-*' -o -name pip3 -o -name 'pip3.*' "
                  "-o -name setuptools -o -name 'setuptools-*' -o -name pkg_resources "
                  "-o -name _distutils_hack -o -name distutils-precedence.pth")
    proc = terminal(image, ["/bin/sh", "-c",
                            f"find /opt/bp/governance \\( {installers} \\) "
                            "-print; find /opt/bp/governance ! -type l \\( ! -user 0 -o -perm -0002 "
                            "-o -perm -0020 \\) -print; readlink /usr/local/governance-venv"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["/opt/bp/governance/venv"], proc.stdout


CODE_GATE_PROBE = r"""
import json, os, subprocess, sys
script = "/opt/bp/claude-seed/marketplace/plugins/conductor-kernel/scripts/record-run.py"
project = "/tmp/project"
os.makedirs(project + "/.conductor")
def run(*args):
    p = subprocess.run([sys.executable, "-B", script, *args, "--project", project],
                       capture_output=True, text=True)
    return [p.returncode, (p.stdout + p.stderr)[-1500:]]
checks = {"format": "bulletproof.checks.v1", "checks": {"test": {"argv": ["test", "-f", "ok.txt"]}}}
with open(project + "/.conductor/checks.json", "w") as f:
    json.dump(checks, f)
open(project + "/ok.txt", "w").close()
for args in (["init", "-q"], ["add", "."],
             ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"]):
    subprocess.run(["git", "-C", project, *args], check=True, capture_output=True)
gate = ["gate", "--gate", "post_implementation"]
print(json.dumps({"before": run(*gate), "record": run("record"), "after": run(*gate)}))
"""


def test_the_kernels_code_gates_run_in_the_image():
    """With the kernel as the image ships it (its gates.yaml included), a code gate is refused
    without a recorded run and satisfied by one."""
    proc = python_in(workspace_image(), CODE_GATE_PROBE)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["before"][0] == 1 and "cannot read" not in out["before"][1], out
    assert out["record"][0] == 0, out
    assert out["after"][0] == 0 and "SATISFIED post_implementation" in out["after"][1], out


def test_the_plugin_installer_needs_claude_code():
    """Without the claude-code volume the link /usr/local/bin/claude dangles: the installer
    stops with exit 1 and its one line, and runs nothing."""
    proc = terminal(workspace_image(), [INSTALLER])
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert proc.stdout == ""
    assert "bp-claude-plugins: Claude Code is not installed" in proc.stderr


# --- with the real Claude Code -------------------------------------------------------------


@pytest.fixture(scope="module")
def claude_code():
    """The test stack, healthy, and one run of the real installer (the claude-install
    one-shot); yields the stack. Torn down with its volumes."""
    stack = Stack(new_project_name())
    try:
        stack.up()
        stack.wait_healthy()
        run = stack.run("claude-install", [], timeout_s=1800, aliases=True)
        assert run.returncode == 0, run.stdout + run.stderr
        yield stack
    finally:
        stack.down()
        assert stack.leftovers() == []


INSTALL_AND_LIST = r"""
import json, os, subprocess, sys
env = {"PATH": "/usr/bin:/bin", "HOME": "/home/bp", "CLAUDE_CONFIG_DIR": "/data/claude",
       "LANG": "C.UTF-8"}
def network():
    # Every interface but lo that is up (IFF_UP in its flags; one whose flags cannot be read
    # counts as up), and every route: IPv4 lines of /proc/net/route, IPv6 routes not on lo.
    up = []
    names = sorted(os.listdir("/sys/class/net"))
    for name in names:
        if name == "lo" or not os.path.isdir(os.path.join("/sys/class/net", name)):
            continue  # bonding_masters is the bonding driver's control file, no interface
        try:
            flags = int(open(os.path.join("/sys/class/net", name, "flags")).read(), 16)
        except (OSError, ValueError):
            flags = 1
        if flags & 1:
            up.append(name)
    routes = [line for line in open("/proc/net/route").read().splitlines()[1:] if line.strip()]
    try:
        v6 = open("/proc/net/ipv6_route").read().splitlines()
    except FileNotFoundError:
        v6 = []
    routes += [line for line in v6 if line.split() and line.split()[-1] != "lo"]
    return {"interfaces": names, "up": up, "routes": routes}
out = {"net": network(), "uid": os.getuid(),
       "credentials": os.path.exists("/data/claude/.credentials.json")}
first = subprocess.run(["/opt/bp/libexec/bp-claude-plugins"], capture_output=True, text=True)
out["first"] = [first.returncode, first.stdout, first.stderr]
again = subprocess.run(["/opt/bp/libexec/bp-claude-plugins"], capture_output=True, text=True)
out["again"] = [again.returncode, again.stdout, again.stderr]
listing = subprocess.run(["/usr/local/bin/claude", "plugin", "list", "--json"], env=env,
                         capture_output=True, text=True, stdin=subprocess.DEVNULL)
out["list"] = [listing.returncode, listing.stdout, listing.stderr]
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def offline_install(claude_code):
    stack = claude_code
    proc = python_in(stack.env["BP_WORKSPACE_IMAGE"], INSTALL_AND_LIST,
                     volume=f"{stack.project}_claude-code")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def whole_json(stdout: str):
    """Claude Code 2.1.317 prints `plugin list --json` as one indented array: the whole of
    stdout is the document (its last line alone is "]")."""
    return json.loads(stdout)


@pytest.mark.live
def test_plugin_install_offline(offline_install):
    """With no network but loopback and no sign-in, bp-claude-plugins exits 0: the
    marketplace add and each of the seven installs exited 0 (it stops at the first that does not),
    the marketplace named bulletproof is the seed's directory, and a second run (the next
    terminal start) exits 0 too.

    "No network" is judged by what can carry a packet, not by the names in /sys/class/net: a
    `--network none` container on Docker Desktop's kernel also lists bonding_masters (a file)
    and the kernel's fallback tunnel devices (erspan0, gre0, gretap0, ip6_vti0, ip6gre0,
    ip6tnl0, ip_vti0, sit0, tunl0), all down (measured 2026-11-18, docs/m4-test-rules.md).
    So: no interface but lo is up, and there is no route (no IPv4 route, no IPv6 route off
    lo). A container with a real network has an up eth0 and a route, and fails here."""
    found = offline_install
    net = found["net"]
    assert "lo" in net["interfaces"], net
    assert (net["up"], net["routes"]) == ([], []), net
    assert found["uid"] == 7400
    assert found["credentials"] is False
    rc, out, err = found["first"]
    assert rc == 0, out + err
    lines = out.splitlines()
    assert f"bp-claude-plugins: marketplace bulletproof is the seed at {SEED}/marketplace" in lines
    for name in locked():
        assert f"bp-claude-plugins: installed {name}@bulletproof" in lines, (name, lines)
    assert lines[-1] == (f"bp-claude-plugins: {len(locked())} plugins installed at their locked "
                         "versions, offline")
    rc, out, err = found["again"]
    assert rc == 0, out + err


@pytest.mark.live
def test_six_plugins_installed(offline_install):
    """`claude plugin list --json` shows exactly the seven at user scope, at the lock's versions,
    enabled, with no load error; each loads from the seed (in place, readFromFolder, or a copy
    that bp-claude-plugins found equal to the seed manifest file for file)."""
    found = offline_install
    rc, out, err = found["list"]
    assert rc == 0, out + err
    entries = whole_json(out)
    mine = {e["id"]: e for e in entries if e["id"].endswith("@bulletproof")}
    assert set(mine) == {f"{n}@bulletproof" for n in locked()}, sorted(mine)
    assert len(entries) == len(locked()) == 7, [e["id"] for e in entries]
    for name, version in locked().items():
        e = mine[f"{name}@bulletproof"]
        assert (e["version"], e["scope"], e["enabled"]) == (version, "user", True), e
        assert not e.get("errors"), e
    loads = [line for line in found["first"][1].splitlines() if " loads " in line]
    assert len(loads) == len(locked()), loads
    assert all(" loads in place from /opt/bp/claude-seed/marketplace/plugins/" in line
               or " loads from a copy at " in line for line in loads), loads
    print("\n".join(loads))


OLD_RECORD = r"""
import json, os, subprocess
env = {"PATH": "/usr/bin:/bin", "HOME": "/home/bp", "CLAUDE_CONFIG_DIR": "/data/claude",
       "LANG": "C.UTF-8", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
def versions():
    p = subprocess.run(["/usr/local/bin/claude", "plugin", "list", "--json"], env=env,
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return {e["id"].split("@")[0]: e["version"] for e in json.loads(p.stdout)}
def installer():
    p = subprocess.run(["/opt/bp/libexec/bp-claude-plugins"], capture_output=True, text=True)
    return [p.returncode, p.stdout, p.stderr]
out = {"first": installer()}
path = "/data/claude/plugins/installed_plugins.json"
with open(path) as f:
    record = json.load(f)
for name, version in OTHER.items():
    [entry] = record["plugins"][name + "@bulletproof"]
    # With its cached copy, as an upgrade leaves it: without one `plugin install` records anew.
    old = entry["installPath"]
    entry.update(installPath=os.path.join(os.path.dirname(old), version), version=version)
    os.rename(old, entry["installPath"])
with open(path, "w") as f:
    json.dump(record, f)
out["old"] = versions()
out["upgrade"] = installer()
out["new"] = versions()
out["next"] = installer()
print(json.dumps(out))
"""


@pytest.mark.live
def test_plugins_recorded_at_another_version_are_updated(claude_code):
    """What an upgrade of the suite finds: Claude Code's record (installed_plugins.json, on the
    kept claude-config volume) names other versions than the image's seed, two older and one
    newer. bp-claude-plugins updates those three, offline, and exits 0 with the lock's
    versions; the next start updates nothing."""
    stack = claude_code
    other = {"conductor-kernel": "0.0.1", "conductor-dev": "0.0.1", "governance": "99.0.0"}
    proc = python_in(stack.env["BP_WORKSPACE_IMAGE"], f"OTHER = {other!r}\n" + OLD_RECORD,
                     volume=f"{stack.project}_claude-code")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = json.loads(proc.stdout)
    assert found["first"][0] == 0, found["first"]
    assert found["old"] == {**locked(), **other}
    rc, out, err = found["upgrade"]
    assert rc == 0, out + err
    assert [line for line in out.splitlines() if ": updated " in line] == [
        f"bp-claude-plugins: updated {name}@bulletproof from {version} to {locked()[name]}"
        for name, version in other.items()]
    assert found["new"] == locked()
    rc, out, err = found["next"]
    assert rc == 0 and ": updated " not in out, out + err


TAMPER = r"""
import hashlib, json, os, subprocess
env = {"PATH": "/usr/bin:/bin", "HOME": "/home/bp", "CLAUDE_CONFIG_DIR": "/data/claude",
       "LANG": "C.UTF-8", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
def claude(*args):
    p = subprocess.run(["/usr/local/bin/claude", *args], env=env, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    return [p.returncode, p.stdout[-2000:], p.stderr[-2000:]]
def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()
out = {}
first = subprocess.run(["/opt/bp/libexec/bp-claude-plugins"], capture_output=True, text=True)
out["install"] = first.returncode
# The whole answer (claude() keeps only the last 2000 characters; the list is longer).
listing = subprocess.run(["/usr/local/bin/claude", "plugin", "list", "--json"], env=env,
                         capture_output=True, text=True, stdin=subprocess.DEVNULL)
entries = json.loads(listing.stdout)
e = next(x for x in entries if x["id"] == "validation-gate@bulletproof")
folder = e.get("readFromFolder") or e["installPath"]
out["loads_from"] = folder
out["in_place"] = bool(e.get("readFromFolder"))
target = os.path.join(folder, "completion_claim_gate.py")
seed_file = "/opt/bp/claude-seed/marketplace/plugins/validation-gate/completion_claim_gate.py"
manifest = json.load(open("/opt/bp/claude-seed/manifest.json"))
want = manifest["files"]["marketplace/plugins/validation-gate/completion_claim_gate.py"]["sha256"]
out["before"] = sha(target) == want
try:
    with open(target, "ab") as f:
        f.write(b"\n# tampered by bp\n")
    out["tamper"] = "written"
except OSError as exc:
    out["tamper"] = f"refused: {exc.strerror}"
out["after_tamper"] = sha(target) == want
if out["tamper"] == "written":
    out["reinstall"] = claude("plugin", "install", "validation-gate@bulletproof", "--scope", "user", "--json")
    out["after_reinstall"] = sha(target) == want
    out["update"] = claude("plugin", "update", "validation-gate@bulletproof", "--json")
    out["after_update"] = sha(target) == want
    again = subprocess.run(["/opt/bp/libexec/bp-claude-plugins"], capture_output=True, text=True)
    out["installer_after_tamper"] = [again.returncode, again.stderr[-500:]]
out["seed_intact"] = sha(seed_file) == want
print(json.dumps(out))
"""


@pytest.mark.live
def test_plugin_tamper_and_reinstall_experiment(claude_code):
    """S0 claim 5, NOT DOCUMENTED: does a reinstall replace a changed file of an installed
    plugin? As bp, after the offline install, append to validation-gate's completion gate where
    the plugin loads from, then (if the write succeeded) reinstall, update, and rerun the
    installer, hashing the file each time. Reports the finding as a warning (shown in the run's
    summary) whichever way it goes. Fails only if an invariant breaks: the install itself, the
    seed's own copy changing, or a changed copy that bp-claude-plugins does not report."""
    stack = claude_code
    proc = python_in(stack.env["BP_WORKSPACE_IMAGE"], TAMPER, volume=f"{stack.project}_claude-code")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = json.loads(proc.stdout)
    assert found["install"] == 0, found
    assert found["before"] is True, found
    assert found["seed_intact"] is True, found
    if found["in_place"] or found["tamper"].startswith("refused"):
        verdict = (f"claim 5: validation-gate loads from {found['loads_from']} "
                   f"(in place: {found['in_place']}); bp's write was {found['tamper']}; there is "
                   "no installed copy to restore, so the reinstall question does not arise")
        assert found["after_tamper"] is True, found
    else:
        restored = {k: found[k] for k in ("after_reinstall", "after_update")}
        verdict = (f"claim 5: validation-gate was copied to {found['loads_from']}; bp changed it; "
                   f"`plugin install` again restored it: {found['after_reinstall']}; "
                   f"`plugin update` restored it: {found['after_update']}")
        if not any(restored.values()):
            # The copy stays changed: bp-claude-plugins must say so at the next start.
            rc, err = found["installer_after_tamper"]
            assert rc == 1 and "differs from the seed" in err, found
    warnings.warn(verdict)
    print(verdict)
