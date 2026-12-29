"""Governance's policy files ship root-owned in the workspace image, and the agent cannot loosen them.

Marc, 2026-11-23, "Fix both for release one": governance read its policy files from its data
directory, /data/claude/governance, which bp (7400) owns, so the agent could loosen its own guard.
The interface (_handoff/2026-11-17/governance/policy-files-interface.md) splits the fix:
- governance, with GOVERNANCE_POLICY_DIR set, reads the files from that directory and falls back
  to strict defaults for a directory or file that is a link, not root's, or writable by group,
  others or the running uid (section 3);
- the workspace image ships the files in /opt/bp/etc/governance/policy, root 0755 and 0644, with
  every parent root's and closed to group and others, and sets GOVERNANCE_POLICY_DIR in the
  managed settings' `env`, which bp cannot write (sections 1 and 2).

These tests run throwaway containers of the shipped image (no network, every capability dropped,
no new privileges), so they need no stack. The tamper tests run on a writable root filesystem,
so only the ownership and modes refuse what they try, and each has a control: the same attempts
on a copy bp owns succeed.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import uuid

import pytest

from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = pytest.mark.container

LABEL = "bp-test-policy-files"
POLICY_DIR = "/opt/bp/etc/governance/policy"
TEMPLATES = "/opt/bp/claude-seed/marketplace/plugins/governance/state"
PLUGIN = "/opt/bp/claude-seed/marketplace/plugins/governance"
GOVERNANCE_PYTHON = "/usr/local/governance-venv/bin/python3"
MANAGED_PATH = "/etc/claude-code/managed-settings.json"
FILES = ("classification-patterns.yaml", "host-allowlist.yaml", "manifests/unknown.yaml",
         "security-config.yaml", "tool-tiers.yaml")
DIRS = ("/opt/bp/etc/governance", POLICY_DIR, f"{POLICY_DIR}/manifests")
PARENTS = ("/", "/opt", "/opt/bp", "/opt/bp/etc")
# The image's users: the exporter, the terminal's bp with its groups (the claude-code volume's,
# the home app's decisions and, since Task 4.5, its secret group), and the claude-code volume's.
IMAGE_USERS = (("7300:7300", ()), ("7400:7400", ("7401", "7108", "7014")), ("7401:7401", ()))
BP = "7400:7400"
BP_GROUPS = ("7401", "7108", "7014")


def docker(*args: str, timeout: float = 300, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                          **kw)


def run_image(image: str, user: str, script: str, *, groups: tuple = (), read_only: bool = True,
              env: dict | None = None, timeout: float = 300) -> subprocess.CompletedProcess:
    """A throwaway container of IMAGE as USER running SCRIPT with /bin/sh -c; removed on exit.
    read_only=False leaves the root filesystem writable, so only permissions refuse a write."""
    args = ["run", "--rm", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
            "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges:true", "--user", user]
    if read_only:
        args += ["--read-only", "--tmpfs", "/tmp"]
    for g in groups:
        args += ["--group-add", g]
    for k, v in (env or {}).items():
        args += ["-e", f"{k}={v}"]
    args += ["--entrypoint", "/bin/sh", image, "-c", script]
    return docker(*args, timeout=timeout)


@pytest.fixture(scope="module")
def image() -> str:
    """The shipped -workspace image, once it carries the policy directory; until then every test
    of the module fails with that reason."""
    name = Stack(new_project_name()).env["BP_WORKSPACE_IMAGE"]
    proc = run_image(name, BP, f"test -d {POLICY_DIR}")
    if proc.returncode != 0:
        pytest.fail(f"{POLICY_DIR} is not in the workspace image {name}: {proc.stderr.strip()}")
    return name


# --- what ships -------------------------------------------------------------------------------


def test_policy_files_are_root_0644_in_root_0755_dirs(image):
    """The interface's installer check (section 2): each of the five files is a regular root
    0644 file with one link, byte for byte governance's template at the locked tag; the three
    directories are root 0755; every parent up to / is root's and closed to group and others;
    and the directories hold nothing else."""
    script = "; ".join(
        [f"stat -c '%n %u:%g %a %F %h' {shlex.quote(f'{POLICY_DIR}/{f}')}" for f in FILES]
        + [f"stat -c '%n %u:%g %a %F' {d}" for d in DIRS + PARENTS]
        + [f"cmp -s {TEMPLATES}/{f} {POLICY_DIR}/{f} && echo 'same {f}'" for f in FILES]
        + [f"echo \"ls {d}: $(ls -A {d} | tr '\\n' ' ')\"" for d in DIRS]
        + [f"echo \"seed manifests: $(ls -A {TEMPLATES}/manifests | tr '\\n' ' ')\""])
    proc = run_image(image, "0:0", script)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    out = proc.stdout.splitlines()
    for f in FILES:
        assert f"{POLICY_DIR}/{f} 0:0 644 regular file 1" in out, (f, out)
        assert f"same {f}" in out, (f, out)
    for d in DIRS:
        assert f"{d} 0:0 755 directory" in out, (d, out)
    for p in PARENTS:
        line = next(line for line in out if line.startswith(f"{p} "))
        owner, mode = line.split()[1], int(line.split()[2], 8)
        assert owner.startswith("0:") and not mode & 0o022, line
    assert "ls /opt/bp/etc/governance: policy " in out, out
    assert (f"ls {POLICY_DIR}: classification-patterns.yaml host-allowlist.yaml manifests "
            "security-config.yaml tool-tiers.yaml ") in out, out
    seed = next(line for line in out if line.startswith("seed manifests: "))
    assert f"ls {POLICY_DIR}/manifests: " + seed[len("seed manifests: "):] in out, (seed, out)


def test_managed_settings_point_governance_at_the_policy_dir(image):
    """GOVERNANCE_POLICY_DIR is set in the root-owned managed file's `env` (root 0644, so bp
    cannot change or unset it) and not in the seed settings bp owns."""
    script = (f"stat -c '%u %a' {MANAGED_PATH}; cat {MANAGED_PATH}; echo; echo ---; "
              "cat /opt/bp/claude-seed/settings.json")
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    assert proc.returncode == 0, proc.stderr
    head, managed, seed = proc.stdout.split("\n", 1)[0], *proc.stdout.split("\n", 1)[1].split("---\n")
    assert head == "0 644", head
    assert json.loads(managed)["env"]["GOVERNANCE_POLICY_DIR"] == POLICY_DIR
    assert "GOVERNANCE_POLICY_DIR" not in json.loads(seed).get("env", {})


# --- bp cannot change them --------------------------------------------------------------------


def attempts(base: str) -> list[str]:
    """Every way to change a file or a directory of the policy under BASE: write, append, replace,
    rename, remove, re-mode, link over, and add to a directory."""
    out = []
    for f in FILES:
        p = shlex.quote(f"{base}/{f}")
        out += [f"test -w {p}", f": >> {p}", f"printf 'x: 1\\n' > {p}", f"mv {p} {p}.x",
                f"rm -f {p}", f"chmod 0666 {p}", f"ln -sf /tmp/evil {p}", f"touch {p}"]
    for d in (base, f"{base}/manifests"):
        out += [f"test -w {d}", f"touch {d}/new.yaml", f"mkdir {d}/new", f"chmod 0777 {d}",
                f"mv {d} {d}.x"]
    return out


def tamper_script(base: str) -> str:
    """Run each attempt in its own subshell and print 'ok <n>' or 'refused <n>'; then the
    SHA-256 and stat of everything under BASE, so a change that reported failure still shows."""
    lines = [f"( {a} ) 2>/dev/null && echo 'ok {i}' || echo 'refused {i}'"
             for i, a in enumerate(attempts(base))]
    lines.append(f"echo ---; find {base} -exec stat -c '%n %u:%g %a %F' {{}} + | sort; "
                 f"find {base} -type f -exec sha256sum {{}} + | sort")
    return "\n".join(lines)


def state_of(image: str) -> str:
    proc = run_image(image, "0:0", f"find {POLICY_DIR} -exec stat -c '%n %u:%g %a %F' {{}} + | sort; "
                                   f"find {POLICY_DIR} -type f -exec sha256sum {{}} + | sort")
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.mark.parametrize("user,groups", IMAGE_USERS, ids=[u for u, _ in IMAGE_USERS])
def test_no_image_user_can_change_the_policy(image, user, groups):
    """Every attempt fails for every image user (bp with its terminal groups included) on a
    writable root, and the files, their owners and modes are what the image shipped. `test -w`
    answering 1 is the interface's own check (section 2)."""
    want = state_of(image)
    proc = run_image(image, user, tamper_script(POLICY_DIR), groups=groups, read_only=False)
    assert proc.returncode == 0, proc.stderr
    verdicts, after = proc.stdout.split("---\n")
    took = [attempts(POLICY_DIR)[int(v.split()[1])] for v in verdicts.split("\n")
            if v.startswith("ok ")]
    assert not took, took
    assert after == want, (after, want)


def test_the_same_attempts_work_on_a_copy_bp_owns(image):
    """Control: on a copy of the directory in /tmp that bp owns, the attempts the test above sees
    refused do succeed, so the refusals come from ownership and modes, not from the attempts."""
    copy = "/tmp/policy-copy"
    script = f"cp -R {POLICY_DIR} {copy} || exit 4\n" + tamper_script(copy)
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    assert proc.returncode == 0, proc.stderr
    verdicts = proc.stdout.split("---\n")[0].split("\n")
    took = {attempts(copy)[int(v.split()[1])] for v in verdicts if v.startswith("ok ")}
    # Writing, appending, removing and adding to the directory are what the first attempts of
    # each kind do on a writable copy.
    for f in FILES:
        assert f"test -w {copy}/{f}" in took, (f, sorted(took))
        assert f": >> {copy}/{f}" in took, (f, sorted(took))
    assert f"touch {copy}/new.yaml" in took, sorted(took)


# --- governance refuses a copy bp could write -------------------------------------------------

# Load security-config.yaml (and the host allow-list it names) with governance's own loader, in a
# fresh process, and print what it read.
LOAD = f"""
import json, sys
sys.path.insert(0, {PLUGIN!r})
from governance.lib.security.security_config import load_security_config
c = load_security_config()
print(json.dumps({{"injection_similarity_threshold": c.injection_similarity_threshold,
                   "memory_anomaly_threshold": c.memory_anomaly_threshold,
                   "host_allowlist": sorted(c.host_allowlist)}}))
"""
LOOSE_THRESHOLD = 0.99
LOOSE_HOST = "loosened.example.invalid"
# A memory-anomaly threshold no real anomaly reaches (the shipped value is 4.5 sigma).
LOOSE_ANOMALY = "1000.0"


def loosen(dir_: str) -> str:
    """Shell that loosens the copy in DIR_: a near-useless injection threshold and a host the
    shipped allow-list does not have."""
    return (f"printf '\\ninjection_similarity_threshold: {LOOSE_THRESHOLD}\\n' >> {dir_}/security-config.yaml"
            f" && printf '\\nallowed_hosts:\\n  - {LOOSE_HOST}\\n' >> {dir_}/host-allowlist.yaml")


def load_as_bp(image: str, setup: str, env: dict) -> dict:
    script = f"{setup} && exec {GOVERNANCE_PYTHON} -I -B -c {shlex.quote(LOAD)}"
    proc = run_image(image, BP, script, groups=BP_GROUPS, env=env)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_governance_reads_the_shipped_policy(image):
    """Positive control: with the managed GOVERNANCE_POLICY_DIR, governance's loader reads the
    shipped files, and a loosened copy in bp's data directory changes nothing."""
    data = "/tmp/data"
    got = load_as_bp(image, f"mkdir -p {data} && cp {POLICY_DIR}/*.yaml {data}/ && {loosen(data)}",
                     {"GOVERNANCE_DATA_DIR": data, "GOVERNANCE_POLICY_DIR": POLICY_DIR})
    assert got["injection_similarity_threshold"] != LOOSE_THRESHOLD, got
    assert LOOSE_HOST not in got["host_allowlist"], got


def test_a_loosened_data_dir_copy_is_read_without_the_policy_dir(image):
    """Control for the test below: with no policy directory (the plugin-only tier, a known
    limitation), the loader does read a loosened data-directory copy, so the loosened values
    are ones the loader would take."""
    data = "/tmp/data"
    got = load_as_bp(image, f"mkdir -p {data} && cp {POLICY_DIR}/*.yaml {data}/ && {loosen(data)}",
                     {"GOVERNANCE_DATA_DIR": data})
    assert got["injection_similarity_threshold"] == LOOSE_THRESHOLD, got
    assert LOOSE_HOST in got["host_allowlist"], got  # so "not in" elsewhere is not vacuous


def test_governance_refuses_a_policy_dir_bp_can_write(image):
    """The interface, section 3: GOVERNANCE_POLICY_DIR naming a copy bp owns and can write (as bp
    could make if anything let it redirect the variable) gives strict defaults, never the copy's
    loosened values, and never the data directory's either: bp's data-directory copy is loosened
    too, so a loader that ignored the policy directory (governance--v0.3.12) fails here rather
    than passing because it never read the copy."""
    copy, data = "/tmp/policy-copy", "/tmp/data"
    got = load_as_bp(image, f"mkdir -p {data} && cp {POLICY_DIR}/*.yaml {data}/ && {loosen(data)} && "
                            f"cp -R {POLICY_DIR} {copy} && {loosen(copy)}",
                     {"GOVERNANCE_DATA_DIR": data, "GOVERNANCE_POLICY_DIR": copy})
    assert got["injection_similarity_threshold"] != LOOSE_THRESHOLD, got
    assert LOOSE_HOST not in got["host_allowlist"], got


def test_an_env_override_does_not_loosen_the_shipped_policy(image):
    """9e's ruling of 2026-11-23 (lane 5's loader): with GOVERNANCE_POLICY_DIR set, governance
    ignores the environment overrides of its guard settings. bp's own settings `env`
    (/data/claude/settings.json, bp's) reaches governance's hooks, so a loose
    MEMORY_ANOMALY_THRESHOLD there must not change the threshold the guard uses."""
    data = "/tmp/data"
    got = load_as_bp(image, f"mkdir -p {data}",
                     {"GOVERNANCE_DATA_DIR": data, "GOVERNANCE_POLICY_DIR": POLICY_DIR,
                      "MEMORY_ANOMALY_THRESHOLD": LOOSE_ANOMALY})
    assert got["memory_anomaly_threshold"] != float(LOOSE_ANOMALY), got


def test_the_env_override_is_read_without_the_policy_dir(image):
    """Control for the test above: with no policy directory (the plugin-only tier), the loader
    does take MEMORY_ANOMALY_THRESHOLD from the environment, so the override is a live one."""
    data = "/tmp/data"
    got = load_as_bp(image, f"mkdir -p {data}",
                     {"GOVERNANCE_DATA_DIR": data, "MEMORY_ANOMALY_THRESHOLD": LOOSE_ANOMALY})
    assert got["memory_anomaly_threshold"] == float(LOOSE_ANOMALY), got


# --- the agent manifests ------------------------------------------------------------------------

RESOLVE = ("from governance.lib.manifest import resolve_manifest as r; "
           "print(r('unknown')['manifest_id'], r('no-such-agent')['manifest_id'])")


def resolve_as_bp(image: str, setup: str, env: dict) -> list[str]:
    script = (f"{setup} && cd {PLUGIN} && PYTHONPATH={PLUGIN} exec {GOVERNANCE_PYTHON} -B -c "
              f"{shlex.quote(RESOLVE)}")
    proc = run_image(image, BP, script, groups=BP_GROUPS, env=env)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return proc.stdout.split()


def test_policy_manifests_are_exactly_governances(image):
    """Every manifest governance ships (state/manifests/*.yaml; unknown.yaml only at release one)
    is in the policy directory, and nothing else: in policy mode an agent with no manifest there
    gets the restrictive default (lane 5's loader review)."""
    proc = run_image(image, BP, f"ls -A {TEMPLATES}/manifests; echo ---; ls -A {POLICY_DIR}/manifests",
                     groups=BP_GROUPS)
    assert proc.returncode == 0, proc.stderr
    seed, shipped = (part.split() for part in proc.stdout.split("---\n"))
    assert "unknown.yaml" in seed, seed
    assert sorted(shipped) == sorted(seed), (shipped, seed)


def test_the_shipped_agent_resolves_to_its_own_manifest(image):
    """Every hook resolves CLAUDE_AGENT_ID, default "unknown". With the managed policy directory,
    "unknown" resolves to its shipped manifest (manifest_id top-level-conductor), and an agent with
    none to the restrictive default (lane 5's check)."""
    data = "/tmp/data"
    # bp's own data-directory manifest for "unknown", with another id: a loader that reads it
    # (governance--v0.3.12, which seeds it from the same template) cannot pass (review policy-r1).
    plant = (f"mkdir -p {data}/manifests && sed 's/^manifest_id: .*/manifest_id: planted-by-bp/' "
             f"{POLICY_DIR}/manifests/unknown.yaml > {data}/manifests/unknown.yaml")
    got = resolve_as_bp(image, plant,
                        {"GOVERNANCE_DATA_DIR": data, "GOVERNANCE_POLICY_DIR": POLICY_DIR})
    assert got == ["top-level-conductor", "default-restrictive"], got


def test_a_manifest_bp_could_change_is_not_honoured(image):
    """Negative control (lane 5's): in a scratch policy directory bp made, its unknown.yaml bp's and
    group-writable, "unknown" too gets the restrictive default. The copy is bp's, so this covers
    "not root's" and "group-writable" together; a root-owned group-writable file alone is lane 5's
    unit test (a throwaway container cannot make one and then run as bp)."""
    copy, data = "/tmp/policy-copy", "/tmp/data"
    got = resolve_as_bp(image, f"mkdir -p {data} && cp -R {POLICY_DIR} {copy} && "
                               f"chmod g+w {copy}/manifests/unknown.yaml",
                        {"GOVERNANCE_DATA_DIR": data, "GOVERNANCE_POLICY_DIR": copy})
    assert got == ["default-restrictive", "default-restrictive"], got


# Governance #35 (main 2174dac, 9e 2026-11-23): in policy mode the hook wrappers run governance
# under /usr/local/governance-venv only when its python, every link to it and the venv's dirs are
# root's and nobody else can write them; otherwise they fall back to /usr/bin/python3, which may
# lack governance's dependencies. A venv the image does not ship root-owned is a release blocker.
TRUST_CHECK = f"{PLUGIN}/hooks/lib/trust_check.py"
WRAPPER = f"{PLUGIN}/hooks/pre_tool_check_wrapper.sh"
# The managed settings' env, exported as Claude Code gives it to a hook (bp cannot write the file).
MANAGED_ENV = ("eval \"$(/usr/bin/python3 -I -c 'import json, shlex; "
               f"e = json.load(open(\"{MANAGED_PATH}\"))[\"env\"]; "
               "print(\"\\n\".join(\"export %s=%s\" % (k, shlex.quote(v)) for k, v in e.items()))')\"")
VENV_NOTES = ("refused", "venv not used", "untrusted interpreter", "NOT evaluating")


def test_the_shipped_governance_venv_is_trusted(image):
    """paths.trusted_interpreter, as the wrappers call it (trust_check.py under /usr/bin/python3
    -I), trusts the shipped venv as bp; the control, a venv-shaped path bp made, is refused."""
    script = (f"/usr/bin/python3 -I {TRUST_CHECK} interpreter {GOVERNANCE_PYTHON}; "
              "echo \"venv rc=$?\"; "
              f"cd {PLUGIN} && /usr/bin/python3 -I -c 'import sys; sys.path.insert(0, \".\"); "
              "from governance.lib import paths; "
              f"print(\"trusted_interpreter:\", repr(paths.trusted_interpreter(\"{GOVERNANCE_PYTHON}\")))'; "
              "mkdir -p /tmp/v/bin && ln -s /usr/bin/python3 /tmp/v/bin/python3 && "
              f"/usr/bin/python3 -I {TRUST_CHECK} interpreter /tmp/v/bin/python3; "
              "echo \"control rc=$?\"")
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    out = proc.stdout.splitlines()
    assert "venv rc=0" in out, proc.stdout + proc.stderr
    assert "trusted_interpreter: None" in out, proc.stdout + proc.stderr
    assert "control rc=1" in out, proc.stdout + proc.stderr
    assert any("refused" in line for line in out if not line.startswith(("venv", "trusted"))), out


def test_the_wrapper_picks_the_shipped_venv(image):
    """A trusted venv that cannot import yaml falls back to /usr/bin/python3 with no note
    (data-dir.sh governance_policy_python), so the pick itself must name the venv."""
    script = (f"{MANAGED_ENV} && export GOVERNANCE_DATA_DIR=/tmp/data && "
              f"exec /bin/bash -p -c '. {PLUGIN}/hooks/lib/data-dir.sh; LOG_DIR=/tmp/data/logs; "
              f"NOTE_PREFIX=probe; governance_policy_python {PLUGIN} {GOVERNANCE_PYTHON}; "
              "echo \"pick rc=$?\"'")
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    assert proc.stdout.splitlines() == [GOVERNANCE_PYTHON, "pick rc=0"], proc.stdout + proc.stderr
    assert not any(n in proc.stderr for n in VENV_NOTES), proc.stderr


def test_a_real_pre_tool_event_carries_no_venv_note(image):
    """The shipped check wrapper, run as hooks.json runs it (/bin/bash -p, CLAUDE_PLUGIN_ROOT, the
    managed env) on a PreToolUse event: it answers, and neither its stderr nor hook-wrapper.log
    says the venv was refused or the check is not evaluating. (PreToolUse needs a signed-in
    session to fire inside Claude Code; the signed-in run covers that.)"""
    event = json.dumps({"session_id": "lane4-probe", "hook_event_name": "PreToolUse",
                        "tool_name": "Read", "tool_input": {"file_path": "/etc/hostname"},
                        "cwd": "/tmp"})
    script = (f"{MANAGED_ENV} && export GOVERNANCE_DATA_DIR=/tmp/data CLAUDE_PLUGIN_ROOT={PLUGIN} && "
              "echo \"policy dir=${GOVERNANCE_POLICY_DIR-unset}\" && "
              f"printf '%s' {shlex.quote(event)} | /bin/bash -p {WRAPPER}; echo \"wrapper rc=$?\"; "
              "echo '--- log'; cat /tmp/data/logs/hook-wrapper.log 2>/dev/null; true")
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    answer, _, log = proc.stdout.partition("--- log\n")
    lines = answer.splitlines()
    # The wrappers pick the interpreter by trust only in policy mode, so the event must run in it.
    assert lines and lines[0] == f"policy dir={POLICY_DIR}", proc.stdout + proc.stderr
    lines = lines[1:]
    assert lines and lines[-1] == "wrapper rc=0", proc.stdout + proc.stderr
    answer = json.loads("\n".join(lines[:-1]))  # pre_tool_check.py prints one on every path
    assert isinstance(answer, dict), answer
    for text in (proc.stderr, log):
        assert not any(n in text for n in VENV_NOTES), text


def test_the_governance_venv_keeps_portalocker_3_2_0(image):
    """governance.overrides keeps portalocker 3.2.0 (v0.3.13 pins 4.4.2, a major bump that needs
    Marc): the shipped venv has 3.2.0, and qdrant-client, its one user, imports with it."""
    script = (f"{GOVERNANCE_PYTHON} -I -c 'from importlib.metadata import version; "
              "import qdrant_client, portalocker; print(version(\"portalocker\"))'")
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    assert proc.stdout.splitlines() == ["3.2.0"], proc.stdout + proc.stderr


# The governance release the policy directory and the #35 wrappers need (components.lock tag
# governance--v0.4.1, and the marketplace commit whose catalogue pins it; 9e 2026-11-23,
# 2026-11-24 for 0.3.14: git's global options, release checklist row G2; 2026-11-28 for 0.3.15,
# its guards unchanged; 2026-11-29 for 0.3.16, both memory prefixes; 2026-12-07 for 0.4.0,
# the staging pattern's ReDoS fix and the per-session delegation cap; 2026-12-10 for 0.4.1,
# change-impact's estate extension points, guards/ unchanged; 2026-12-29 for 0.8.0).
GOVERNANCE_VERSION = "0.8.0"
CATALOGUE = "/opt/bp/claude-seed/marketplace/.claude-plugin/marketplace.json"


def test_the_workspace_loads_the_locked_governance_release(image):
    """The plugin Claude Code loads from the seed catalogue is the locked governance: the lock's tag,
    the catalogue's entry and both plugin.json files the shipped plugin carries agree."""
    import tomllib
    lock = tomllib.loads((REPO_ROOT / "components.lock").read_text())
    assert lock["components"]["governance"]["tag"] == f"governance--v{GOVERNANCE_VERSION}", lock
    script = ("/usr/bin/python3 -I -c 'import json; "
              f"c = json.load(open(\"{CATALOGUE}\")); "
              "print(\"catalogue\", [p[\"version\"] for p in c[\"plugins\"] if p[\"name\"] == \"governance\"]); "
              f"[print(f, json.load(open(\"{PLUGIN}/\" + f))[\"version\"]) "
              "for f in (\"plugin.json\", \".claude-plugin/plugin.json\")]'")
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    assert proc.stdout.splitlines() == [
        f"catalogue ['{GOVERNANCE_VERSION}']", f"plugin.json {GOVERNANCE_VERSION}",
        f".claude-plugin/plugin.json {GOVERNANCE_VERSION}"], proc.stdout + proc.stderr
