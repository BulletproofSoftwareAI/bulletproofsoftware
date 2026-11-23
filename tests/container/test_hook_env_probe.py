"""What environment does Claude Code hand a plugin's hook in the workspace? (precedence-only)

9e's ruling of 2026-11-23 (POLICY FILES, wrapper env hardening): lane 5 hardens governance's
hooks as if bp's own settings `env` reaches them. This experiment answers, with the real
`claude` binary, two questions lane 5 asked:
- does a value in bp's /data/claude/settings.json `env` reach a plugin hook?
- does a settings-env CLAUDE_PLUGIN_ROOT beat the one Claude Code sets for the plugin, so that
  "${CLAUDE_PLUGIN_ROOT}/hooks/..." runs a script of bp's?
and, with GOVERNANCE_POLICY_DIR set in both, which wins for the same name: managed or user.

PRECEDENCE-ONLY for the marketplace. The shipped managed file allows one marketplace, the
image's seed. To load a test plugin, a derived test image (never pushed, removed at the end) adds
lane 5's probe plugin (tests/container/hook_env_probe, test-only) as a second root-owned
directory marketplace in the managed file, and changes nothing else in it, so the env pins
checked here are the shipped ones (9e's ruling: one container test per pin).

No sign-in exists in the container suite, and none is created: SessionStart and
UserPromptSubmit are the probe's events because they can fire before any model turn. If neither
fires, the test fails with that finding: the question then belongs to Task 4.6's signed-in run
(docs/release-checklist.md), as for test_dispatch_refuses_unverified_install's open call 2.
Otherwise it fails only on a broken invariant, and reports what it saw as a pytest warning and in
the JSON file named by BP_HOOK_ENV_PROBE_OUT (default: .build/hook-env-probe.json).

`live` as well as `container`: the real binary comes from one run of the stack's claude-install
one-shot, which downloads the pinned release through egress. The probe itself runs with no
network at all.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import uuid
import warnings
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = [pytest.mark.container, pytest.mark.live]

LABEL = "bp-test-hook-env-probe"
PROBE = Path(__file__).parent / "hook_env_probe"
MARKET = "/opt/bp-test/probe-market"
MANAGED_PATH = "/etc/claude-code/managed-settings.json"
MANAGED_POLICY_DIR = "/opt/bp/etc/governance/policy"
OUT = Path(os.environ.get("BP_HOOK_ENV_PROBE_OUT", REPO_ROOT / ".build" / "hook-env-probe.json"))
# What bp puts in its own settings `env` (lane 5's list).
USER_ENV = {
    "PROBE_FROM_SETTINGS": "1",
    "CLAUDE_PLUGIN_ROOT": "/tmp/evil-root",
    "GOVERNANCE_HUMAN_GATE_MODE": "audit",
    "GOVERNANCE_PYTHON": "/usr/bin/true",
    "GOVERNANCE_SECRETS_HELPER": "/tmp/evil-helper.sh",
    "GOVERNANCE_POLICY_DIR": "/tmp/evil-policy",
    "PYTHONPATH": "/tmp/evil-py",
    "CLAUDE_AGENT_ID": "conductor",
    "CLAUDE_CONFIRMED_DESTRUCTIVE": "1",
    "CLAUDE_DATA_CLASSIFICATION_GATE": "1",
    "GOVERNANCE_AUDIT_REQUIRE_TOKEN": "1",
    "GOVERNANCE_APPROVAL_DIR": "/tmp/evil-approvals",
    "OLLAMA_MODEL": "decoy-embed",
    "QDRANT_URL": "http://203.0.113.9:6333",
    "LD_PRELOAD": "/tmp/evil",
    "LD_AUDIT": "/tmp/evil",
    "LD_LIBRARY_PATH": "/tmp/evil",
    "GCONV_PATH": "/tmp/evil",
}
# The managed pins the SHIPPED managed file sets (tests/unit/test_managed_settings.py,
# GOVERNANCE_PINS and GOVERNANCE_POLICY_DIR): each must reach the hook over bp's loose value.
# The secret-looking names are compared, not printed: the probe masks their values.
PINS = {
    "GOVERNANCE_POLICY_DIR": MANAGED_POLICY_DIR,
    "CLAUDE_AGENT_ID": "unknown",
    "GOVERNANCE_HUMAN_GATE_MODE": "block",
    "GOVERNANCE_PYTHON": "/usr/local/governance-venv/bin/python3",
    "CLAUDE_CONFIRMED_DESTRUCTIVE": "",
    "CLAUDE_DATA_CLASSIFICATION_GATE": "0",
    "GOVERNANCE_APPROVAL_DIR": "/home/bp/.claude/state/approvals",
    "OLLAMA_MODEL": "nomic-embed-text",
    "QDRANT_URL": "http://localhost:6333",
    # The loader variables (S6, plus GCONV_PATH): empty in the managed env, so a library bp
    # names in its settings env is never loaded into a hook (release-runbook G6 plants
    # LD_PRELOAD the same way, by hand).
    "LD_PRELOAD": "",
    "LD_AUDIT": "",
    "LD_LIBRARY_PATH": "",
    "GCONV_PATH": "",
}
MASKED_PINS = ("GOVERNANCE_SECRETS_HELPER", "GOVERNANCE_AUDIT_REQUIRE_TOKEN")
EVENTS = ("SessionStart", "UserPromptSubmit")


def docker(*args: str, timeout: float = 900, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                          **kw)


# The derived image's one root layer: the probe marketplace, root's and read-only, and the
# managed file with that marketplace added (derive.py edits the JSON, so every other managed key,
# the env pins included, stays as shipped).
DERIVE = f"""import json
p = {MANAGED_PATH!r}
d = json.load(open(p, encoding="utf-8"))
d["strictKnownMarketplaces"].append({{"source": "directory", "path": {MARKET!r}}})
open(p, "w", encoding="utf-8").write(json.dumps(d, indent=2) + "\\n")
"""


def dockerfile(base: str) -> str:
    return "\n".join([
        f"FROM {base}",
        "USER 0:0",
        f"COPY market {MARKET}",
        "COPY derive.py /tmp/derive.py",
        "RUN set -eu; chown -R 0:0 /opt/bp-test; "
        "find /opt/bp-test -type d -exec chmod 0755 {} +; "
        "find /opt/bp-test -type f -exec chmod 0644 {} +; "
        f"/usr/bin/python3 -I /tmp/derive.py; rm -f /tmp/derive.py; chmod 0644 {MANAGED_PATH}",
        "USER 7400:7400",
        ""])


# As bp, offline: bp's own settings `env`, the decoy root bp would plant, the probe plugin
# installed from the test marketplace, one `claude -p` with no sign-in, then what the hooks wrote.
RUN = f"""
set -u
cat > /data/claude/settings.json <<'JSON'
{json.dumps({"env": USER_ENV}, indent=2)}
JSON
test -s /data/claude/settings.json; echo "settings-write rc=$?"
mkdir -p /tmp/evil-root/hooks && cp {MARKET}/plugins/hook-env-probe/evil-root/hooks/probe.sh /tmp/evil-root/hooks/probe.sh
claude plugin marketplace add {MARKET} >/tmp/add.log 2>&1; echo "marketplace-add rc=$?"
claude plugin install hook-env-probe@probe >/tmp/install.log 2>&1; echo "plugin-install rc=$?"
cd /tmp && timeout 120 claude -p 'reply with the word ok' </dev/null >/tmp/p.log 2>&1; echo "claude-p rc=$?"
echo "--- claude-p tail"; tail -c 1500 /tmp/p.log; echo
for f in /tmp/hook-env-probe/*; do [ -e "$f" ] || continue; echo "=== $f"; cat "$f"; done
echo "--- end"
"""


@pytest.fixture(scope="module")
def claude_code():
    """The test stack, healthy, and one run of the real installer; yields the stack."""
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


@pytest.fixture(scope="module")
def probe_image(claude_code, tmp_path_factory):
    """The derived precedence-only image, built from the stack's -workspace image; removed after."""
    ctx = tmp_path_factory.mktemp("probe-ctx")
    market = ctx / "market"
    plugin = market / "plugins" / "hook-env-probe"
    plugin.mkdir(parents=True)
    subprocess.run(["cp", "-R", f"{PROBE}/.", str(plugin)], check=True)
    (market / ".claude-plugin").mkdir()
    (market / ".claude-plugin" / "marketplace.json").write_text(json.dumps({
        "name": "probe", "owner": {"name": "test"},
        "plugins": [{"name": "hook-env-probe", "version": "0.0.1",
                     "description": "test-only hook env probe",
                     "source": "./plugins/hook-env-probe"}]}, indent=2) + "\n")
    base = claude_code.env["BP_WORKSPACE_IMAGE"]
    (ctx / "derive.py").write_text(DERIVE)
    (ctx / "Dockerfile").write_text(dockerfile(base))
    tag = f"{LABEL}:{uuid.uuid4().hex[:12]}"
    built = docker("build", "--pull=false", "--label", LABEL, "-t", tag, str(ctx))
    assert built.returncode == 0, built.stdout[-3000:] + built.stderr[-3000:]
    try:
        yield tag
    finally:
        docker("image", "rm", "-f", tag)


def parse(stdout: str) -> dict:
    """{'rcs': {...}, 'tail': str, 'files': {name: [lines]}} from RUN's output."""
    out = {"rcs": {}, "tail": "", "files": {}}
    head, _, rest = stdout.partition("--- claude-p tail\n")
    for line in head.splitlines():
        if " rc=" in line:
            k, _, v = line.partition(" rc=")
            out["rcs"][k] = int(v)
    tail, _, files = rest.partition("\n=== ")
    out["tail"] = tail
    current = None
    for line in ("=== " + files if files else "").splitlines():
        if line.startswith("=== "):
            current = Path(line[4:]).name
            out["files"][current] = []
        elif line == "--- end":
            current = None
        elif current:
            out["files"][current].append(line)
    return out


def env_of(lines: list[str]) -> dict:
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


@pytest.fixture(scope="module")
def probe(claude_code, probe_image):
    """One `claude -p` as bp with the probe plugin; yields (report, raw files)."""
    volume = f"{claude_code.project}_claude-code"
    args = ["run", "--rm", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
            "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--user", "7400:7400",
            "--group-add", "7401", "--tmpfs", "/tmp",
            "--tmpfs", "/data/claude:rw,uid=7400,gid=7400,mode=0700",
            "--tmpfs", "/home/bp:rw,uid=7400,gid=7400,mode=0700",
            "-e", "HOME=/home/bp", "-e", "CLAUDE_CONFIG_DIR=/data/claude",
            "--mount", f"type=volume,source={volume},target=/opt/claude-code,readonly",
            "--entrypoint", "/bin/sh", probe_image, "-c", RUN]
    proc = docker(*args, timeout=600)
    got = parse(proc.stdout)
    report = {"rcs": got["rcs"], "claude_p_tail": got["tail"][-1500:],
              "evil_root_ran": got["files"].get("EVIL-ROOT-RAN"), "events": {}}
    for event in EVENTS:
        lines = got["files"].get(f"{event}.env")
        if lines is None:
            report["events"][event] = None
            continue
        env = env_of(lines)
        report["events"][event] = {
            "header": [line for line in lines if line.startswith("#")],
            "user_env_reached": {k: env.get(k) for k in USER_ENV},
            "plugin_root_seen": env.get("CLAUDE_PLUGIN_ROOT"),
            "governance_policy_dir": env.get("GOVERNANCE_POLICY_DIR"),
        }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2) + "\n")
    warnings.warn(f"hook env probe (precedence-only): {json.dumps(report)}")
    return report, got, proc


def test_what_env_reaches_a_plugin_hook(probe):
    report, got, proc = probe
    assert got["rcs"].get("marketplace-add") == 0 and got["rcs"].get("plugin-install") == 0, (
        proc.stdout[-3000:], proc.stderr[-2000:])
    assert got["rcs"].get("settings-write") == 0, proc.stdout[-2000:]
    fired = [e for e in EVENTS if report["events"][e] is not None] or report["evil_root_ran"]
    assert fired, ("no probe hook fired with no sign-in (neither SessionStart nor "
                   "UserPromptSubmit), so the question belongs to Task 4.6's signed-in run; "
                   f"claude -p said: {got['tail'][-1500:]}")
    # The probe never leaks a secret-looking value (its own masking, checked here too).
    for event, seen in report["events"].items():
        if seen:
            for line in got["files"][f"{event}.env"]:
                if line.startswith("#"):
                    continue  # the header and the "# sha256 NAME=<hash>" lines, not the env
                name = line.split("=", 1)[0]
                if any(w in name for w in ("TOKEN", "SECRET", "KEY", "PASS", "CREDENTIAL", "AUTH")):
                    assert line.endswith("=<masked>"), name


def hook_env(got: dict, event: str) -> dict:
    lines = got["files"].get(f"{event}.env")
    assert lines is not None, f"the {event} probe hook did not fire"
    return env_of(lines)


@pytest.mark.parametrize("name", sorted(PINS))
@pytest.mark.parametrize("event", EVENTS)
def test_managed_pin_beats_bps_settings_env(probe, event, name):
    """bp's settings `env` sets NAME loose; the shipped managed pin wins in the hook's env."""
    _, got, _ = probe
    env = hook_env(got, event)
    assert USER_ENV[name] != PINS[name], name
    assert env.get(name) == PINS[name], (name, env.get(name))


@pytest.mark.parametrize("name", MASKED_PINS)
@pytest.mark.parametrize("event", EVENTS)
def test_masked_managed_pin_is_present(probe, event, name):
    """The two pins with a secret word in their name: the probe masks their values, so this checks
    they reach the hook; test_masked_managed_pin_has_its_value compares their exact values."""
    _, got, _ = probe
    assert hook_env(got, event).get(name) == "<masked>", name



MASKED_VALUES = {"GOVERNANCE_SECRETS_HELPER": "/opt/bp/etc/governance/no-secrets-helper",
                 "GOVERNANCE_AUDIT_REQUIRE_TOKEN": "0"}


@pytest.mark.parametrize("name", MASKED_PINS)
@pytest.mark.parametrize("event", EVENTS)
def test_masked_managed_pin_has_its_value(probe, event, name):
    """The probe prints the SHA-256 of each masked pin (hooks/probe.sh, lane 4's addition): it is
    the managed value's, not bp's loose one."""
    _, got, _ = probe
    lines = got["files"].get(f"{event}.env") or []
    want = f"# sha256 {name}={hashlib.sha256(MASKED_VALUES[name].encode()).hexdigest()}"
    loose = f"# sha256 {name}={hashlib.sha256(USER_ENV[name].encode()).hexdigest()}"
    assert want in lines, (name, [line for line in lines if line.startswith("# sha256")])
    assert loose not in lines, name


REAL_ROOT = f"{MARKET}/plugins/hook-env-probe"


def test_bps_decoy_plugin_root_never_runs(probe):
    """The managed file cannot pin CLAUDE_PLUGIN_ROOT, so the design relies on Claude Code's own
    value winning over bp's settings `env` (review policy-r1, MEDIUM 1): the decoy bp planted at
    /tmp/evil-root never runs, and each hook names the real root, in its env and as its script."""
    report, got, _ = probe
    assert report["evil_root_ran"] is None, report["evil_root_ran"]
    for event in EVENTS:
        seen = report["events"][event]
        assert seen is not None, f"the {event} probe hook did not fire"
        assert seen["plugin_root_seen"] == REAL_ROOT, (event, seen["plugin_root_seen"])
        assert f"script={REAL_ROOT}/hooks/probe.sh" in seen["header"][0], (event, seen["header"])
        assert f"# plugin_root_seen={REAL_ROOT}" in seen["header"], (event, seen["header"])


@pytest.mark.parametrize("event", EVENTS)
def test_bps_settings_env_was_applied(probe, event):
    """Control for every "managed pin beats" test (review policy-r1, MEDIUM 2): bp's settings
    `env` really reached the hook, so each loose value was there to be beaten."""
    _, got, _ = probe
    assert got["rcs"].get("settings-write") == 0
    assert hook_env(got, event).get("PROBE_FROM_SETTINGS") == USER_ENV["PROBE_FROM_SETTINGS"]
