"""Task 4.7 (M4 slice S4): Claude Code's managed settings in the -workspace image, offline.

The file is /etc/claude-code/managed-settings.json, the Linux system path Anthropic documents
(S0 facts, claim 1). Managed settings rank above user, project, local and --settings values, so
the terminal's user bp (7400) cannot override them. The image's copy is root-owned, 0644, in a
root 0755 directory, and is the only Claude Code settings source the image ships.

Every key comes from S0 facts claim 2, with that claim's corrections:
- the marketplace allow-list is `strictKnownMarketplaces` (managed-only), with one entry, the
  Bulletproof marketplace seeded at /opt/bp/claude-seed/marketplace (slice S5);
- the MCP allow-list is `allowedMcpServers`. Since F3 it holds one entry, memory's MCP server
  for the terminal, by its exact command (`serverCommand`: /opt/bp/libexec/bp-memory-mcp, the
  image's root-owned pipe to the memory-mcp container); compliance adds its entry with its slice
  (S11). Leaving the key out would allow every server. `allowManagedMcpServersOnly` makes the
  managed list the only one that counts; without it, the lists from every scope merge and a
  user's own settings could widen it;
- bypass-permissions mode is the NESTED key `permissions.disableBypassPermissionsMode`, value
  "disable";
- the login method is `forceLoginMethod: "claudeai"`, with the residual stated in
  test_login_method_is_the_subscription;
- auto-update, telemetry, error reporting and non-essential traffic have no settings key: they
  are environment variables in the managed `env` block, as is the egress proxy address;
- the managed hooks are slice S6's (Task 4.8, open call N4, option a): governance's three
  PreToolUse guards, and since Task 4.9 its install gate as a fourth, each started by one constant command through the root-owned launcher
  /opt/bp/libexec/bp-guard-run, each with "onFailure": "block" (claim 12: a hook fails open
  unless that is set; it needs 2.1.295, the pin is 2.1.317). S6 also pins in `env` what reaches
  the hook's shell and loader before the launcher clears the environment. The hooks lock
  `allowManagedHooksOnly` is NOT set; test_the_hooks_lock_is_not_set says why.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGE = REPO_ROOT / "images" / "workspace"
ROOTFS = IMAGE / "rootfs"
# S0 facts, claim 1: the Linux system path. Only this one file is in the system directory.
MANAGED_PATH = "/etc/claude-code/managed-settings.json"
MANAGED = ROOTFS / MANAGED_PATH.lstrip("/")
SEEDED_MARKETPLACE = "/opt/bp/claude-seed/marketplace"
# The egress service (Task 4.10): its gateway relays 8180 to the proxy's 3128 (compose.yaml).
PROXY = "http://egress:8180"
# Task 4.3 (2026-11-20; spec M4, open call N15 a): the one name a request goes to directly, not
# through egress: the stack's Ollama relay, for validation-gate's judge. The judge is a hook
# (python3, no env -i), so it meets this env; its requests use urllib with the environment's
# proxies (validation-gate completion_claim_gate.py:1595-1598, judge_urlopen), and egress
# answers a plain-HTTP request 405 (egress-proxy: CONNECT only). The workspace reaches nothing
# directly but agent's members, so the name opens no way out.
# F2 (owner ruling 2026-11-30, "Own stack, auto-joined"): Code Hardener's backend joins agent as
# `codehardener`, where conductor-dev's hardening step reaches it (CODEHARDENER_URL below); it is
# an agent member like the relay, so naming it opens no way out either.
DIRECT = "ollama-relay,codehardener"
# conductor-dev's Code Hardener settings: constants (the key is not here; bp-login-shell exports it).
CODEHARDENER = {"CODEHARDENER_URL": "http://codehardener:4000", "CODEHARDENER_CODE_DIR": "/work"}

# Every settings key S0 facts claim 2 confirms, with the value type the docs give. The file may
# hold only keys from this table. Nested keys are written with a dot.
CONFIRMED_KEYS = {
    "strictKnownMarketplaces": list,
    # These three: Claude Code's pages for mods and managed settings, read for 2.1.317
    # (2026-12-24), not the S0 facts.
    "extraKnownMarketplaces": dict,
    "enabledPlugins": dict,
    "prependPlugins": list,
    "blockedMarketplaces": list,
    "allowedMcpServers": list,
    "deniedMcpServers": list,
    "allowManagedMcpServersOnly": bool,
    "hooks": dict,
    "allowManagedHooksOnly": bool,
    "env": dict,
    "forceLoginMethod": str,
    "forceLoginOrgUUID": str,
    "permissions": dict,
    "permissions.disableBypassPermissionsMode": str,
    "disableAllHooks": bool,
    "autoUpdatesChannel": str,
}
# Claim 2's corrections: these are not keys. Auto-update and telemetry are environment
# variables, and the bypass key is nested, not top-level. None may appear at any depth, except
# that the variable names may appear inside `env`, which is where they belong.
NOT_KEYS = {
    "disableBypassPermissionsMode",  # only as permissions.disableBypassPermissionsMode
    "autoUpdates", "autoUpdate", "autoUpdater", "autoUpdaterStatus", "disableAutoUpdate",
    "disableAutoUpdates", "disableAutoUpdater", "telemetry", "disableTelemetry",
    "disableErrorReporting", "nonEssentialTraffic", "disableNonEssentialTraffic",
}
ENV_ONLY = {"DISABLE_AUTOUPDATER", "DISABLE_UPDATES", "DISABLE_TELEMETRY",
            "DISABLE_ERROR_REPORTING", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DO_NOT_TRACK",
            "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"}
# Confirmed keys this file deliberately leaves unset (test_the_hooks_lock_is_not_set).
NOT_SET = {"allowManagedHooksOnly"}
# disableAllHooks must never be present: in the managed file it turns off the managed guards.
NEVER = {"disableAllHooks"}

# Slice S6: governance's guards at governance--v0.3.8 (the first three unchanged since v0.3.6;
# Task 4.9 adds the install gate), by the launcher's names, with the event
# and matcher governance's guards/README.md documents for each (build/managed_guards.py checks
# the matchers against the staged README in the image build).
GUARD_HOOKS = (
    ("destructive-action", "destructive_action_guard.py", ""),
    ("credential-write", "credential_write_guard.py", "Write|Edit|MultiEdit|NotebookEdit"),
    ("secret-output", "secret_output_guard.py", "Bash"),
    ("install-gate", "install_gate_guard.py", "Bash"),
)
LAUNCHER = "/opt/bp/libexec/bp-guard-run"
GUARD_COMMAND = ("/usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B "
                 f"{LAUNCHER} {{name}}")
GUARD_TIMEOUT = 30
# What reaches a hook command before `env -i` clears it: the shell Claude Code starts it with
# (`sh -c`, hooks page) and the dynamic loader of that shell and of /usr/bin/env. Pinned empty
# (a set, empty value; each of these reads empty as unset), and PATH pinned, so that neither bp's
# own settings `env` nor its shell can choose the hook's shell or load code into it. The first
# six are the spec's (Task 4.7, from governance's scripts/hook_env_wrap.py).
# The three shell-choosing variables (S6 review): CLAUDE_CODE_SHELL_PREFIX wraps every
# shell-form hook command (env-vars page), so a prefix that exits 0 would turn a managed guard
# into no decision; pinned empty. CLAUDE_CODE_SHELL chooses the Bash tool's shell (a value that
# is not a working bash or zsh path is ignored, env-vars page): pinned to /bin/bash, so that the
# Bash tool does not depend on auto-detection, since governance's secret-output rewrite works in
# bash or zsh only and /bin/sh here is busybox (container suite m38-s44, 2026-11-20); a lower
# file cannot change it, and if it reaches hooks too, it names the image's own bash. SHELL: the docs do not say an empty value is safe, so it is
# pinned to /bin/sh, which the image has (busybox, build/wolfi-workspace.lock).
# Governance's policy files (Marc, 2026-11-23, "Fix both for release one"; the interface:
# _handoff/2026-11-17/governance/policy-files-interface.md, section 1): the root-owned directory
# the workspace image ships them in. Set here, in the managed file, and nowhere bp can write.
POLICY_DIR = "/opt/bp/etc/governance/policy"
# Governance's kill switches and repoints, pinned to their strict values (9e's ruling of 2026-11-23
# after the hook-env probe: bp's own settings `env` reaches plugin hooks, and a managed value wins
# for the same name; values and readers from lane 5, governance's loader branch):
# - CLAUDE_AGENT_ID: the manifest every hook resolves (pre_tool_check.py:54 and four more);
# - GOVERNANCE_HUMAN_GATE_MODE: anything but "audit" blocks (pre_tool_check.py:144);
# - GOVERNANCE_PYTHON: the wrappers' own default venv (pre_tool_check_wrapper.sh:25);
# - GOVERNANCE_SECRETS_HELPER: SOURCED by the wrappers when readable (pre_tool_check_wrapper.sh:54-56);
#   its default is bp's ~/.claude/scripts/vault-env.sh, so it names a path that does not exist in
#   a root-owned directory (no Qdrant from the hook: one note per session);
# - CLAUDE_CONFIRMED_DESTRUCTIVE: any non-empty value confirms (destructive_action_guard.py:78), so
#   empty is the only not-confirmed value (bp-guard-run clears it for the managed guards anyway);
# - CLAUDE_DATA_CLASSIFICATION_GATE, GOVERNANCE_AUDIT_REQUIRE_TOKEN: "0", today's value (each is on
#   only for 1/true/yes: approval_gate_hook.py:303, audit_bus.py:64-65). Turned on by bp, the token
#   check would refuse every audit write (the hooks' emitter has no token), blinding the audit trail;
# - GOVERNANCE_APPROVAL_DIR: today's default, bp's ~/.claude/state/approvals (approval_gate_hook.py
#   :155-159), the store whose direct writes the gate refuses; repointed, that refusal would move.
# - OLLAMA_MODEL, QDRANT_URL (lane 5 and 9e, 2026-11-23): the endpoints whose answers memory
#   integrity and threat detection use for an allow decision (security_config.py:402-403,
#   qdrant_client.py:140 at governance--v0.3.13, 5cc1831). Each is governance's default: the shipped
#   workspace sets neither (services/workspace/run, compose.yaml and the image set none), and every
#   other reader in the image wants the same value or reads another name (2026-11-23 sweep of the
#   staged components: conductor-kernel defaults QDRANT_URL to http://localhost:6333,
#   scripts/lib/paths.sh:240 and lib/stream/stream-state-get.sh:47; validation-gate reads
#   OLLAMA_VERIFIER_MODEL and SUBAGENT_GATE_MODEL, not OLLAMA_MODEL). Nothing answers on localhost
#   in the workspace, so these checks degrade to allow today, and still do.
# Not pinned: OLLAMA_URL (review policy-bump r1, HIGH). validation-gate reads the same name from the
#   env before its config file (completion_claim_gate.py:155-158 and :193, subagent_completion_gate.py
#   :360), and wants the full generate URL the seed gives it (http://ollama-relay:8180/api/generate,
#   validation-gate-config.json), where governance wants a base URL; one pin cannot serve both, and
#   a managed value would replace the judge's. Known gap, release two: in policy mode governance
#   reads its Ollama endpoint only from the root policy file (SECURITY.md). It opens no new hole:
#   with nothing answering, the embedding checks already allow.
# Not pinned: GOVERNANCE_DATA_DIR (the seed sets it, and the seed must not set what the managed file
# pins; bp owns the directory anyway, and in policy mode no policy is read from it); the audit DB
# (inside that directory); GOVERNANCE_LEGACY_ROOTS (its automatic list includes the current plugin
# root, so a pin would change first-run migration); the thresholds (ignored in policy mode).
GOVERNANCE_PINS = {
    "CLAUDE_AGENT_ID": "unknown",
    "GOVERNANCE_HUMAN_GATE_MODE": "block",
    "GOVERNANCE_PYTHON": "/usr/local/governance-venv/bin/python3",
    "GOVERNANCE_SECRETS_HELPER": "/opt/bp/etc/governance/no-secrets-helper",
    "CLAUDE_CONFIRMED_DESTRUCTIVE": "",
    "CLAUDE_DATA_CLASSIFICATION_GATE": "0",
    "GOVERNANCE_AUDIT_REQUIRE_TOKEN": "0",
    "GOVERNANCE_APPROVAL_DIR": "/home/bp/.claude/state/approvals",
    "OLLAMA_MODEL": "nomic-embed-text",
    "QDRANT_URL": "http://localhost:6333",
}

HOOK_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "SHELL": "/bin/sh",
    "LD_PRELOAD": "",
    "LD_LIBRARY_PATH": "",
    "LD_AUDIT": "",
    # GCONV_PATH (lane 5's PR 2 review, relayed by 9e 2026-11-23): glibc loads iconv modules from it,
    # so it can load code into a process before the wrapper acts. Empty: the shipped workspace sets
    # none of the four loader variables (no ENV in images/workspace/Dockerfile, none in compose.yaml
    # or services/workspace/run; the built image's Env is PATH and SSL_CERT_FILE only), and nothing
    # in it relies on LD_LIBRARY_PATH (/etc/ld.so.conf.d holds glibc's own libc.conf only).
    "GCONV_PATH": "",
    "BASH_ENV": "",
    "ENV": "",
    "SHELLOPTS": "",
    "PS4": "",
    "CLAUDE_CODE_SHELL_PREFIX": "",
    "CLAUDE_CODE_SHELL": "/bin/bash",
    "PYTHONPATH": "",
}

# F3: memory's MCP server for the terminal's Claude Code. The managed list allows it by its
# exact command; bp-claude-mcp registers it at user scope under MEMORY_MCP_NAME, the name the
# conductor's agents and governance's guards use (mcp__bulletproof-memory__*).
MEMORY_MCP_COMMAND = "/opt/bp/libexec/bp-memory-mcp"
MEMORY_MCP_NAME = "bulletproof-memory"
POLICY = {"source": "directory", "path": "/opt/bp/claude-policy"}
RECHECK = "recheck@bulletproof-policy"

EXPECTED = {
    "strictKnownMarketplaces": [
        {"source": "directory", "path": SEEDED_MARKETPLACE},
        POLICY,
    ],
    "extraKnownMarketplaces": {"bulletproof-policy": {"source": POLICY}},
    "enabledPlugins": {RECHECK: True},
    "prependPlugins": [RECHECK, "sec-default@builtin"],
    "allowedMcpServers": [
        {"serverCommand": [MEMORY_MCP_COMMAND]},
    ],
    "allowManagedMcpServersOnly": True,
    "permissions": {
        "disableBypassPermissionsMode": "disable",
    },
    "forceLoginMethod": "claudeai",
    "env": {
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_UPDATES": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "HTTPS_PROXY": PROXY,
        "https_proxy": PROXY,
        "HTTP_PROXY": PROXY,
        "http_proxy": PROXY,
        "NO_PROXY": DIRECT,
        "no_proxy": DIRECT,
        **CODEHARDENER,
        **HOOK_ENV,
        "GOVERNANCE_POLICY_DIR": POLICY_DIR,
        **GOVERNANCE_PINS,
    },
    "hooks": {
        "PreToolUse": [
            {"matcher": matcher,
             "hooks": [{"type": "command", "command": GUARD_COMMAND.format(name=name),
                        "timeout": GUARD_TIMEOUT, "onFailure": "block"}]}
            for name, _, matcher in GUARD_HOOKS
        ],
    },
}


def strict_load(text: str) -> object:
    """json.loads that refuses duplicate keys and the non-JSON constants NaN and Infinity."""
    def pairs(items):
        keys = [k for k, _ in items]
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        if dupes:
            raise ValueError(f"duplicate keys: {dupes}")
        return dict(items)

    def constant(name):
        raise ValueError(f"not JSON: {name}")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


@pytest.fixture(scope="module")
def settings() -> dict:
    return strict_load(MANAGED.read_text(encoding="utf-8"))


def key_paths(node: object, prefix: str = "") -> list[str]:
    """Every object key in the document, as a dotted path; `env`'s own keys are left out (they
    are variable names, not settings keys), and so are `hooks`' (event names, checked exactly by
    test_the_guards_are_registered_exactly) and the two plugin tables' (names)."""
    out = []
    if isinstance(node, dict):
        for k, v in node.items():
            path = f"{prefix}{k}"
            out.append(path)
            if path not in ("env", "hooks", "extraKnownMarketplaces", "enabledPlugins"):
                out += key_paths(v, path + ".")
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, dict):
                continue  # list entries are values (source objects), not settings keys
            out += key_paths(item, prefix)
    return out


def scalars(node: object, path: str = "") -> list[tuple[str, object]]:
    if isinstance(node, dict):
        return [s for k, v in node.items() for s in scalars(v, f"{path}.{k}" if path else k)]
    if isinstance(node, list):
        return [s for i, v in enumerate(node) for s in scalars(v, f"{path}[{i}]")]
    return [(path, node)]


# --- the document ----------------------------------------------------------------------------


def test_the_file_is_one_valid_json_object():
    """UTF-8 without a byte-order mark, strict JSON (no duplicate key, no NaN), one object,
    ending with a newline. Claude Code drops each entry of a managed file that fails validation
    and keeps the rest (managed-settings page), so a typo would silently lose a control. The
    exact-value test below catches that."""
    raw = MANAGED.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8")
    assert text.endswith("\n") and not text.endswith("\n\n")
    doc = strict_load(text)
    assert isinstance(doc, dict) and doc


def test_strict_load_refuses_duplicates_and_constants():
    with pytest.raises(ValueError):
        strict_load('{"env": {}, "env": {}}')
    with pytest.raises(ValueError):
        strict_load('{"x": NaN}')


def test_every_key_is_a_confirmed_one(settings):
    """Every key, at every depth outside `env`, is one S0 facts claim 2 confirms, with the value
    type the docs give. Not one of claim 2's not-keys appears anywhere."""
    paths = key_paths(settings)
    unknown = [p for p in paths if p not in CONFIRMED_KEYS]
    assert unknown == [], f"keys S0 did not confirm: {unknown}"
    for path in paths:
        node = settings
        for part in path.split("."):
            node = node[part]
        assert isinstance(node, CONFIRMED_KEYS[path]), (path, node)
    # A not-key may not appear at any path other than a confirmed one (the bypass key is
    # confirmed only nested, as permissions.disableBypassPermissionsMode).
    misplaced = [p for p in paths if p.rsplit(".", 1)[-1] in NOT_KEYS and p not in CONFIRMED_KEYS]
    assert misplaced == [], misplaced
    assert "disableBypassPermissionsMode" not in CONFIRMED_KEYS
    # The variable names are keys only inside env.
    assert not ({p.rsplit(".", 1)[-1] for p in paths} & ENV_ONLY)


def test_values_are_exactly_the_expected_ones(settings):
    """The whole document equals EXPECTED, and the file's bytes are its canonical form
    (two-space indent, keys in EXPECTED's order), so every change is a reviewed diff of this
    test and the file together."""
    assert settings == EXPECTED
    assert MANAGED.read_text(encoding="utf-8") == json.dumps(EXPECTED, indent=2) + "\n"


def test_the_marketplace_allow_list_is_the_two_of_the_image(settings):
    """Two entries, each a `directory` source by its absolute path: the marketplace seeded in the
    image (S5) and the recheck mod's (gap G7). No pattern entry (`hostPattern`, `pathPattern`, a `github` owner wildcard)
    that could admit another marketplace, and no network source. An empty list would block
    the Bulletproof marketplace too; a missing key would allow every marketplace."""
    entries = settings["strictKnownMarketplaces"]
    assert entries == [{"source": "directory", "path": SEEDED_MARKETPLACE}, POLICY]
    for path in (entry["path"] for entry in entries):
        assert path.startswith("/") and Path(path).as_posix() == path
        assert ".." not in path.split("/")
    assert "blockedMarketplaces" not in settings


SEED = "/opt/bp/claude-seed"


def test_the_marketplace_entry_is_where_the_seed_puts_it(settings, tmp_path):
    """Cross-check of slices S4 and S5 (added with their merge). Its managed entry is exactly
    `{"source": "directory", "path": "/opt/bp/claude-seed/marketplace"}`, and that directory is
    the one S5's seed holds the marketplace in, by every step that places it:
    - the image builds the seed at SEED in its builder stage, copies it to the same path in the
      final stage, and verifies it there (images/workspace/Dockerfile);
    - build/seed_marketplace.py writes the catalogue at DEST/marketplace/.claude-plugin/
      marketplace.json and records "marketplace" as the marketplace's path in the manifest
      (shown by building a seed from the S5 tests' staged trees);
    - bp-claude-plugins adds SEED/marketplace, with SEED the same constant.
    A seed moved by one of them and not the managed file would make Claude Code refuse the
    Bulletproof marketplace itself (strictKnownMarketplaces admits only the listed path)."""
    assert settings["strictKnownMarketplaces"][0] == {
        "source": "directory", "path": "/opt/bp/claude-seed/marketplace"}
    assert SEEDED_MARKETPLACE == f"{SEED}/marketplace"

    joined = re.sub(r"\\\n", " ", dockerfile())
    built = re.findall(r"seed_marketplace\.py build \S+ (\S+) ", joined)
    verified = re.findall(r"seed_marketplace\.py verify (\S+) ", joined)
    copied = re.findall(r"^COPY --from=plugins (\S+) (\S+)$", dockerfile(), re.M)
    assert built == [SEED] and verified == [SEED], (built, verified)
    assert (SEED, SEED) in copied, copied

    import sys
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(REPO_ROOT / "build"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import seed_marketplace as sm
    from test_seed_marketplace import plan, stage
    dest = tmp_path / "claude-seed"
    sm.build(stage(tmp_path / "src"), dest, plan())
    assert (dest / "marketplace" / ".claude-plugin" / "marketplace.json").is_file()
    manifest = json.loads((dest / "manifest.json").read_text())
    assert manifest["marketplace"]["path"] == "marketplace"

    import ast
    plugins = (ROOTFS / "opt" / "bp" / "libexec" / "bp-claude-plugins").read_text()
    consts = {t.id: n.value.value for n in ast.parse(plugins).body if isinstance(n, ast.Assign)
              for t in n.targets if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)}
    assert consts["SEED"] == SEED
    assert 'os.path.join(settings.seed, "marketplace")' in plugins


def test_the_mcp_allow_list_is_memory_alone_and_authoritative(settings):
    """`allowedMcpServers` is present and holds memory's MCP server alone (F3): no other server
    a user, a project or a plugin adds is allowed (unset would allow every server).
    `allowManagedMcpServersOnly` is the boolean true, so a user's or project's own
    allowedMcpServers cannot widen the list. Every entry is a `serverCommand` (compliance adds
    its own with S11, by `serverCommand` or `serverUrl`), never `serverName` alone: a name is
    the label a user picks, so it is not a control."""
    assert "allowedMcpServers" in settings
    assert settings["allowedMcpServers"] == [{"serverCommand": [MEMORY_MCP_COMMAND]}]
    for entry in settings["allowedMcpServers"]:
        assert set(entry) == {"serverCommand"}, entry
    assert settings["allowManagedMcpServersOnly"] is True
    assert "deniedMcpServers" not in settings


def test_mcp_servers_listed(settings):
    """Plan Task 4.3's test_mcp_servers_listed (memory, process-knowledge, compliance), for what
    release one ships: memory. The managed allow-list names memory's command; that command is a
    root-owned executable of the image that reads its token from /secrets/workspace and
    connects to memory-mcp's gateway relay and nowhere else; and the terminal's start registers
    exactly that command, under the name the conductor's agents use, with no argument and no
    environment (bp-claude-mcp). process-knowledge and compliance's `bpc mcp` are not in the
    workspace in release one (docs/components.md), so they are not listed."""
    import ast
    allowed = [e["serverCommand"] for e in settings["allowedMcpServers"]]
    assert allowed == [[MEMORY_MCP_COMMAND]]
    client = ROOTFS / MEMORY_MCP_COMMAND.lstrip("/")
    assert client.is_file() and not client.is_symlink()
    assert client.stat().st_mode & 0o111, "bp-memory-mcp is not executable"
    text = client.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n")
    consts = {t.id: ast.literal_eval(n.value) for n in ast.parse(text).body
              if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)
              and isinstance(n.value, (ast.Constant, ast.Tuple))}
    assert consts["TOKEN"] == "/secrets/workspace/memory-mcp-token"
    assert consts["ADDRESS"] == ("memory-mcp", 8180)
    # It reads no variable; it only removes the resolver's own (test_resolver_variables.py).
    assert "getenv" not in text and text.count("os.environ") == 1
    assert "    for name in RESOLVER:\n        os.environ.pop(name, None)\n" in text
    register = (ROOTFS / "opt/bp/libexec/bp-claude-mcp").read_text()
    reg = {t.id: n.value.value for n in ast.parse(register).body if isinstance(n, ast.Assign)
           for t in n.targets if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)}
    assert reg["COMMAND"] == MEMORY_MCP_COMMAND
    assert reg["SERVER"] == MEMORY_MCP_NAME
    assert '["mcp", "add", "--scope", "user", SERVER, "--", COMMAND]' in register
    run = (ROOTFS / "opt/bp/services/workspace/run").read_text()
    assert "MCP=/opt/bp/libexec/bp-claude-mcp" in run and 'step mcp "$MCP"' in run


def test_bypass_permissions_mode_is_disabled(settings):
    """The nested key, with the one value the docs give. Claude Code then rejects
    --dangerously-skip-permissions. Its exact refusal text is not documented, and the refusal
    needs a session start, so it is driven in Task 4.6's signed-in run, not here."""
    assert settings["permissions"] == {"disableBypassPermissionsMode": "disable"}
    assert "disableBypassPermissionsMode" not in settings


def test_login_method_is_the_subscription(settings):
    """`forceLoginMethod` is "claudeai", the subscription sign-in.

    Stated residual (S0 facts, claim 2, from Anthropic's authentication page): this key does NOT
    bind the interactive `/login` screen. There, `/login` "pre-selects a claudeai or console
    method without enforcing it, so even with forceLoginMethod set to claudeai, a developer can
    still complete a Console login there." So a user who chooses to can still sign in with a
    Console (metered API) account in the terminal. This file does not prevent that, and no test
    claims it does. What holds: Claude Code refuses sessions that authenticate with
    ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or apiKeyHelper, even when managed settings supply
    them (same page). The egress list has no Console-only host it could refuse, because
    platform.claude.com carries the token exchange for both sign-ins (facts claim 8). Task 4.6's
    signed-in run records which method the screen offers."""
    assert settings["forceLoginMethod"] == "claudeai"
    assert "forceLoginOrgUUID" not in settings


def test_env_pins_updates_telemetry_and_the_proxy(settings):
    """The managed `env` block holds exactly what S0 found to be environment variables, not
    settings keys:
    - auto-update off: DISABLE_AUTOUPDATER, and DISABLE_UPDATES, which also blocks a manual
      `claude update` or `claude install` (the binary is on a volume bp cannot write anyway);
    - non-essential traffic, telemetry and error reporting off. Error reporting is on by default
      for Pro, Max and Ultra sign-ins, so it is turned off explicitly. Each of these reads any
      non-empty value as "off";
    - the egress proxy as a constant, in all four names. Claude Code takes the first one set, in
      the order https_proxy, HTTPS_PROXY, http_proxy, HTTP_PROXY, and a managed value overrides
      only the same name in a lower file. So pinning only HTTPS_PROXY would let a user's
      https_proxy win. A wrong value can only make requests fail: the workspace's networks are
      internal (open call 7, option a);
    - (Task 4.3) NO_PROXY and no_proxy, both exactly ollama-relay: validation-gate's judge, a
      hook that meets this env, reaches the stack's Ollama relay directly (agent), not through
      egress, which refuses anything but CONNECT. Pinned in both names so a user's value can
      neither drop it nor widen it; a wider value could only send traffic direct, which the
      internal networks do not route;
    - (slice S6) HOOK_ENV: what a hook command meets before `env -i` clears it, pinned, so bp's
      settings `env` cannot choose the hook's shell (PATH) or load code into the shell or into
      /usr/bin/env (LD_PRELOAD, LD_LIBRARY_PATH, LD_AUDIT, BASH_ENV, ENV, SHELLOPTS with PS4).
      PYTHONPATH is the spec's sixth; the managed guards run Python with -I, which ignores it,
      and it is pinned for every other Python a hook or a tool starts.
    A managed `env` value overrides the same variable from the shell and from every lower
    settings file (settings-reference page, `env`; S0 facts claim 2)."""
    env = settings["env"]
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()), env
    for name in ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_AUTOUPDATER",
                 "DISABLE_UPDATES", "DISABLE_TELEMETRY", "DISABLE_ERROR_REPORTING"):
        assert env[name] == "1", name
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        assert env[name] == PROXY, name
    # Task 4.3: NO_PROXY names the Ollama relay and (F2) Code Hardener alone, in both spellings
    # (Python reads either, the lowercase one winning), so a user's value cannot widen or drop it.
    assert env["NO_PROXY"] == env["no_proxy"] == DIRECT
    for name, value in CODEHARDENER.items():
        assert env[name] == value, name
    for name, value in HOOK_ENV.items():
        assert env[name] == value, name
    # The spec's six (Task 4.7) are all there.
    assert {"PYTHONPATH", "BASH_ENV", "ENV", "SHELLOPTS", "PS4", "LD_PRELOAD"} <= set(env)
    # PATH holds only root's system directories, and none bp can write (the image build checks
    # /usr; /usr/local/bin holds the claude link).
    assert env["PATH"].split(":") == ["/usr/local/bin", "/usr/bin", "/bin"]
    # (S6 review) Nothing a lower file sets can wrap or choose the hook's shell.
    assert env["CLAUDE_CODE_SHELL_PREFIX"] == "" and env["CLAUDE_CODE_SHELL"] == "/bin/bash"
    assert env["SHELL"] == "/bin/sh"
    assert set(env) == set(EXPECTED["env"])


def test_env_points_governance_at_the_root_owned_policy(settings):
    """GOVERNANCE_POLICY_DIR names the image's root-owned policy directory, so governance reads its
    policy files from there and not from /data/claude/governance, which bp owns (the interface,
    section 1). A managed `env` value overrides the same variable from the shell and from every
    lower settings file (S0 facts claim 2), so bp can neither unset nor redirect it; the seed
    settings, which bp owns, must not set it at all."""
    assert settings["env"]["GOVERNANCE_POLICY_DIR"] == POLICY_DIR
    seed = json.loads((ROOTFS / "opt/bp/claude-seed/settings.json").read_text(encoding="utf-8"))
    assert "GOVERNANCE_POLICY_DIR" not in seed.get("env", {}), seed


def test_the_pinned_shell_is_one_the_image_has():
    """SHELL is pinned to /bin/sh, which busybox provides; busybox is in the workspace's apk
    lock, the one the build installs exactly (install_wolfi_python.sh refuses any other set)."""
    lock = (REPO_ROOT / "build" / "wolfi-workspace.lock").read_text()
    assert re.search(r"^busybox=\S+", lock, re.M), "busybox (/bin/sh) is not in the lock"
    assert HOOK_ENV["SHELL"] == "/bin/sh"


def test_the_bash_tools_shell_is_the_images_bash():
    """CLAUDE_CODE_SHELL names /bin/bash, which the workspace's apk lock installs (Task 4.4,
    bash 5.3): governance's secret-output rewrite needs bash or zsh (governance 0.3.9 to 0.3.12 state a
    POSIX sh is not supported), so the Bash tool's shell is pinned instead of auto-detected."""
    lock = (REPO_ROOT / "build" / "wolfi-workspace.lock").read_text()
    assert re.search(r"^bash=\S+", lock, re.M), "bash (/bin/bash) is not in the lock"
    assert HOOK_ENV["CLAUDE_CODE_SHELL"] == "/bin/bash"


def test_the_proxy_constant_is_the_egress_service():
    """PROXY names compose's egress service at its gateway's relay port, and the gateway lets
    the workspace in."""
    text = (REPO_ROOT / "compose.yaml").read_text()
    block = re.search(r"^  egress:\n((?:    .*\n|\s*\n)+)", text, re.M)
    assert block, "compose.yaml has no egress service"
    forward = re.search(r'BP_GATEWAY_FORWARD: "(\d+):3128"', block.group(1))
    allow = re.search(r'BP_GATEWAY_ALLOW: "([^"]+)"', block.group(1))
    assert forward and allow, block.group(1)
    assert PROXY == f"http://egress:{forward.group(1)}"
    assert "workspace" in allow.group(1).split(",")


def test_no_anthropic_credential_or_endpoint(settings):
    """Nothing that chooses Anthropic credentials or the API endpoint: no ANTHROPIC_* or
    CLAUDE_CODE_OAUTH_* variable, no apiKeyHelper, no base URL (subscription sign-in only; a
    base URL is a variable choosing a host that receives a credential)."""
    env = settings["env"]
    assert not [k for k in env if k.upper().startswith(("ANTHROPIC_", "CLAUDE_CODE_OAUTH_"))]
    text = MANAGED.read_text()
    for word in ("apiKeyHelper", "ANTHROPIC_", "OAUTH", "BASE_URL", "awsCredentialExport",
                 "otelHeadersHelper"):
        assert word not in text, word


# Words that name a credential, matched against the words of a key name (camelCase and
# snake_case split), so "disableBypassPermissionsMode" is not read as "pass".
SECRET_WORDS = {"pass", "passwd", "password", "passphrase", "secret", "token", "key", "apikey",
                "auth", "credential", "credentials", "bearer", "cookie", "session", "private"}
SECRET_VALUE = (
    re.compile(r"sk-ant-"),
    re.compile(r"(?i)bearer\s"),
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}"),           # a JWT
    re.compile(r"[A-Fa-f0-9]{32,}"),                # a long hex string
    re.compile(r"[A-Za-z0-9+_-]{32,}={0,2}"),      # a long base64-like run (a path's slashes split it)
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),          # user:password in a URL
)


def name_words(name: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+", name)}


# The two governance pins whose names hold a secret word, with their only allowed values: a helper
# path that must not exist, and the flag that keeps the audit token check off (today's value).
NAMED_NOT_SECRETS = {
    "GOVERNANCE_SECRETS_HELPER": "/opt/bp/etc/governance/no-secrets-helper",
    "GOVERNANCE_AUDIT_REQUIRE_TOKEN": "0",
}


def test_no_secret_looking_value(settings):
    """No value looks like a credential, and no key that names one carries a value. The file
    is world-readable by design, so nothing in it may be secret."""
    for path, value in scalars(settings):
        leaf = path.rsplit(".", 1)[-1].split("[", 1)[0]
        if isinstance(value, str):
            for pattern in SECRET_VALUE:
                assert not pattern.search(value), (path, pattern.pattern)
        if name_words(leaf) & SECRET_WORDS:
            if leaf in NAMED_NOT_SECRETS:
                # A governance pin whose NAME holds a secret word: its value is fixed exactly,
                # so it can never carry one.
                assert value == NAMED_NOT_SECRETS[leaf], (path, value)
                continue
            assert value in ("", None, True, False), (path, value)
    # The detectors themselves.
    assert name_words("ANTHROPIC_API_KEY") & SECRET_WORDS
    assert name_words("authToken") & SECRET_WORDS
    assert not name_words("disableBypassPermissionsMode") & SECRET_WORDS
    assert all(p.search(v) for p, v in zip(SECRET_VALUE, (
        "sk-ant-x", "Bearer x", "eyJhbGciOiJI", "a" * 32, "Zm9v" * 8, "http://u:p@h")))


def test_the_hooks_lock_is_not_set(settings):
    """`allowManagedHooksOnly` is confirmed (S0 facts claim 2) and deliberately left unset.

    The brief's rule: set it only if the key exists AND the plugins' own hooks would still load.
    The second part fails. Under the lock only managed hooks, and hooks of plugins that managed
    settings force-enable, run (claim 2: "Force-enabled managed plugins still run; user, project
    and local hooks do not"). The six Bulletproof plugins are installed by bp at user scope
    (bp-claude-plugins), and the managed file force-enables only the recheck mod. So the lock would silence context-guard's, the conductor's,
    validation-gate's and governance's own hooks, and narrow the status line to managed settings.

    What that costs, recorded for the owner: bp can add hooks of its own (user, project, local).
    It cannot remove or disable the managed ones: only managed settings can disable managed
    hooks (claim 2), so bp's `disableAllHooks: true` leaves them running, and on PreToolUse a
    deny from any hook wins over an allow (hooks page: deny > defer > ask > allow). A hook that
    rewrites a call after the managed guards passed it is judged by the recheck mod
    (tests/unit/test_personal_hooks.py).

    disableAllHooks is never set here: in the managed file it would turn off the managed guards."""
    for key in NOT_SET | NEVER:
        assert key not in settings, key
    assert NOT_SET <= set(CONFIRMED_KEYS) and NEVER <= set(CONFIRMED_KEYS)


def test_the_guards_are_registered_exactly(settings):
    """`hooks` holds one event, PreToolUse (the event governance documents for all four guards
    and S0 facts claims 10 and 12 name), with one entry per guard, in GUARD_HOOKS' order: the
    matcher governance's README gives it and one command hook. Each hook has exactly the fields
    `type`, `command`, `timeout` and `onFailure` (claim 12, and the command-hook field table of
    Anthropic's hooks page; no `args`, which the facts file does not confirm, no `async`, no
    `if`, no `shell`, no `once`)."""
    hooks = settings["hooks"]
    assert list(hooks) == ["PreToolUse"]
    entries = hooks["PreToolUse"]
    assert [e["matcher"] for e in entries] == [m for _, _, m in GUARD_HOOKS]
    for entry, (name, _, matcher) in zip(entries, GUARD_HOOKS, strict=True):
        assert set(entry) == {"matcher", "hooks"}
        assert len(entry["hooks"]) == 1
        hook = entry["hooks"][0]
        assert list(hook) == ["type", "command", "timeout", "onFailure"]
        assert hook["type"] == "command"
        assert hook["command"] == GUARD_COMMAND.format(name=name)


def test_every_hook_fails_closed(settings):
    """`"onFailure": "block"` on every hook in the file, whatever event or entry: a hook that
    cannot start, crashes or times out then blocks the call instead of letting it through
    (claim 12: the default is to let it through; the option needs 2.1.295, the pin is
    2.1.317, checked against components.lock here)."""
    hooks = [h for entries in settings["hooks"].values() for e in entries for h in e["hooks"]]
    assert hooks and all(h.get("onFailure") == "block" for h in hooks), hooks
    lock = (REPO_ROOT / "components.lock").read_text()
    pinned = re.search(r'^\[tools\.claude-code\]\n(?:.*\n)*?version = "([0-9.]+)"', lock, re.M)
    assert pinned, "components.lock has no [tools.claude-code] version"
    assert tuple(map(int, pinned.group(1).split("."))) >= (2, 1, 295), pinned.group(1)


def test_each_command_is_a_constant_with_no_variable(settings):
    """The command is the same constant for every guard but its last word, the launcher's name
    for it. Claude Code runs it through `sh -c` (hooks page, shell form), so it holds nothing
    the shell would expand or chain: no `$`, backtick, quote, glob, redirection, `;`, `&`, `|`
    or newline. Its programs are absolute paths: /usr/bin/env, which clears the environment and
    sets PATH and LANG; /usr/bin/python3 with -I (no PYTHON* variable, no user site, no script
    directory on the path), -S (no site module) and -B (no bytecode written); the launcher by
    its absolute path. No variable chooses the interpreter or the script (the plugin's own hooks
    take theirs from GOVERNANCE_PYTHON; these do not)."""
    for entry in settings["hooks"]["PreToolUse"]:
        command = entry["hooks"][0]["command"]
        assert not re.search(r"[$`'\"*?\[\]<>;&|\n\\(){}~]", command), command
        words = command.split(" ")
        assert words[:6] == ["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
                             "/usr/bin/python3", "-I"]
        assert words[6:9] == ["-S", "-B", LAUNCHER]
        assert len(words) == 10 and words[9] in {n for n, _, _ in GUARD_HOOKS}
        assert "GOVERNANCE_PYTHON" not in command and "CLAUDE_PLUGIN_ROOT" not in command


def test_the_registrations_are_the_launchers_guards():
    """Each name the managed file passes is a row of bp-guard-run's GUARDS table, mapped to the
    guard file GUARD_HOOKS names, and every row is registered: no guard ships unarmed and no
    registration names a guard the launcher would refuse."""
    import ast
    text = (ROOTFS / LAUNCHER.lstrip("/")).read_text()
    consts = {t.id: ast.literal_eval(n.value) for n in ast.parse(text).body
              if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)
              and isinstance(n.value, (ast.Dict, ast.Constant))}
    assert consts["GUARDS"] == {name: file for name, file, _ in GUARD_HOOKS}
    assert consts["PYTHON"] == "/usr/bin/python3" and consts["GUARD_DIR"] == "/opt/bp/guards"


def test_the_hook_timeout_outlasts_the_launchers_own(settings):
    """Claude Code's timeout for each hook (seconds) is longer than the launcher's limit on the
    guard plus its two reaping waits, so a slow guard is answered by the launcher's own refusal
    with its reason, not by Claude Code's timeout (which onFailure also turns into a block)."""
    import ast
    text = (ROOTFS / LAUNCHER.lstrip("/")).read_text()
    consts = {t.id: n.value.value for n in ast.parse(text).body if isinstance(n, ast.Assign)
              for t in n.targets if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)}
    limit = consts["TIMEOUT_S"] + 2 * consts["REAP_S"]
    for entry in settings["hooks"]["PreToolUse"]:
        timeout = entry["hooks"][0]["timeout"]
        assert isinstance(timeout, int) and not isinstance(timeout, bool)
        assert limit < timeout == GUARD_TIMEOUT < 600


# --- the image -------------------------------------------------------------------------------


def dockerfile() -> str:
    return (IMAGE / "Dockerfile").read_text()


def runs() -> list[str]:
    joined = re.sub(r"\\\n", " ", dockerfile())
    out = []
    for line in joined.splitlines():
        line = line.strip()
        if line.startswith("RUN "):
            out.append(line[4:].strip())
    return out


def managed_step() -> str:
    steps = [r for r in runs() if MANAGED_PATH in r]
    assert len(steps) == 1, f"one RUN step must place and check {MANAGED_PATH}: {steps}"
    return steps[0]


def test_the_build_places_it_root_owned_0644_in_a_root_0755_directory():
    """The rootfs carries the file at the confirmed path (COPY rootfs/ / puts it there). One RUN
    step sets the owner and modes, then checks them, so a checkout with another umask cannot
    ship a group-writable file. `/`, `/etc` and `/etc/claude-code` are root 0755 directories
    and not links. The file is a regular root 0644 file, not a link (Claude Code would follow a
    link out of the directory, managed-settings page). It is the only entry in the directory
    (no managed-settings.d/ drop-in, no managed-mcp.json), and it parses as a JSON object."""
    assert MANAGED.is_file() and not MANAGED.is_symlink()
    assert [p.name for p in MANAGED.parent.iterdir()] == ["managed-settings.json"]
    step = managed_step()
    for want in ("chown 0:0 /etc/claude-code /etc/claude-code/managed-settings.json",
                 "chmod 0755 /etc/claude-code",
                 "chmod 0644 /etc/claude-code/managed-settings.json",
                 '"0:0:755"', '"0:0:644"', "-L", "-f",
                 'ls -A /etc/claude-code)" = managed-settings.json',
                 "json.load", "exit 1"):
        assert want in step, want
    for d in ("/ ", "/etc ", "/etc/claude-code"):
        assert d in step, d
    assert "COPY rootfs/ /" in dockerfile()


def test_nothing_else_in_the_image_defines_claude_code_settings():
    """Managed settings outrank user and project settings, but a second managed source would
    merge with this one. A managed-settings.d/ drop-in or a managed-mcp.json adds entries, and
    managed-mcp.json servers skip the allow-list. A user or project settings file in the image
    would also be confusing. So the rootfs holds no other managed-settings*, managed-mcp.json,
    .claude directory, .claude.json, .mcp.json, settings.json or settings.local.json. The build
    step checks the same thing in the built image: the system directory, and the user and
    project places Claude Code reads (/home, /root, /data, /work, and any .claude directory).
    The Dockerfile has no ENV instruction, so the image sets no variable (CLAUDE_CONFIG_DIR, a
    proxy, an Anthropic variable) under the managed env.

    One exception, by its full path (slice S7, docs/m4-test-rules.md): the seed
    /opt/bp/claude-seed/settings.json. Claude Code never reads it (it reads CLAUDE_CONFIG_DIR's
    settings.json and the project's, S0 facts, claim 11); bp-claude-seed merges it into
    /data/claude/settings.json, and tests/unit/test_claude_seed.py proves it sets nothing this
    file owns. It must exist, so the exception cannot outlive the seed."""
    banned = {".claude", ".claude.json", ".mcp.json", "managed-mcp.json", "managed-settings.d",
              "settings.json", "settings.local.json"}
    seed = "/opt/bp/claude-seed/settings.json"
    assert (ROOTFS / seed.lstrip("/")).is_file()
    found = []
    for p in ROOTFS.rglob("*"):
        rel = "/" + p.relative_to(ROOTFS).as_posix()
        if rel == seed:
            continue
        if p.name in banned or (p.name.startswith("managed-settings") and rel != MANAGED_PATH):
            found.append(rel)
    assert found == [], found
    assert [p for p in ROOTFS.rglob("*") if "claude-code" in p.parts and p.is_file()] == [MANAGED]
    words = [line.split(None, 1)[0].upper() for line in dockerfile().splitlines()
             if line.strip() and not line.lstrip().startswith("#") and not line.startswith(" ")]
    assert "ENV" not in words
    step = managed_step()
    for want in ("-name .claude", "-name .claude.json", "-name .mcp.json",
                 "-name managed-mcp.json", "-name 'managed-settings*'",
                 "/home", "/root", "/data", "/work", "-name settings.json",
                 "-name settings.local.json"):
        assert want in step, want


# The plugin seed's files (slice S5) that carry a name the search refuses and are not settings
# sources. Found when S4 and S5 were merged: the merged image failed this very step.
KNOWN_SEED_FILES = (
    # context-guard's own MCP declaration, a plugin component; the managed MCP allow-list
    # (allowedMcpServers, allowManagedMcpServersOnly) governs it like any other server.
    "/opt/bp/claude-seed/marketplace/plugins/context-guard/.mcp.json",
    # governance's test fixtures (its change_impact and scripts suites ship whole).
    "/opt/bp/claude-seed/marketplace/plugins/governance/change_impact/tests/fixtures/"
    "managed-settings.sample.json",
    "/opt/bp/claude-seed/marketplace/plugins/governance/change_impact/tests/fixtures/"
    "managed-settings.workstation-2.sample.json",
    "/opt/bp/claude-seed/marketplace/plugins/governance/scripts/tests/fixtures/"
    "managed-settings.pre-hardening.json",
)


def test_the_settings_search_excepts_exactly_the_known_seed_files():
    """The image-wide search for other settings sources lets through exactly KNOWN_SEED_FILES
    and nothing else: each named by its full path (no pattern, no directory), each inside the
    root-owned seed, each a plugin's .mcp.json at a plugin root or a managed-settings*.json under
    a tests/fixtures directory, and each required to exist as a regular file (so the list fails
    the build instead of going stale when a governance bump moves one). Every other hit still
    fails the build."""
    step = managed_step()
    m = re.search(r'seedp=(\S+); +known="([^"]*)"', step)
    assert m, "the step names its known seed files in one list"
    seedp, listed = m.group(1), m.group(2).split()
    assert seedp == "/opt/bp/claude-seed/marketplace/plugins"
    paths = tuple(p.replace("$seedp", seedp) for p in listed)
    assert paths == KNOWN_SEED_FILES
    for p in paths:
        assert "*" not in p and "?" not in p and ".." not in p.split("/"), p
        rel = p.removeprefix(seedp + "/").split("/")
        name = rel[-1]
        assert (len(rel) == 2 and name == ".mcp.json") or (
            name.startswith("managed-settings") and name.endswith(".json")
            and rel[-3:-1] == ["tests", "fixtures"]), p
    assert 'for k in $known; do [ -f "$k" ] && [ ! -L "$k" ]' in step
    assert 'grep -vxF "$k"' in step
    assert '[ -z "$other" ] || { echo "another Claude Code settings source: $other"' in step


def test_the_image_users_cannot_write_it():
    """Root-owned with group root and no group or world write bit, in root 0755 directories up
    to /, so none of the image's users (bpstate 7300, bp 7400, claude-install 7401) can change,
    replace, rename or add beside it. The image's user check (no file under /opt/bp or /usr
    writable by them) is extended in the same step to /etc/claude-code."""
    step = managed_step()
    for uid in ("7300", "7400", "7401"):
        assert uid in step, uid
    assert "-perm -0002" in step and "-perm -0020" in step


def test_only_the_relay_is_reached_directly_and_everything_else_through_egress(settings,
                                                                             monkeypatch):
    """With the managed env's proxy variables as the whole environment, urllib's own
    ProxyHandler (the default handler validation-gate's judge_urlopen keeps) sends the judge's
    URL, the seed's http://ollama-relay:8180/api/generate, and the relay's subdomains directly,
    and every other http or https URL to egress. A control without NO_PROXY sends the relay through egress too (where
    the proxy would answer 405), so the check is not vacuous."""
    env = {k: v for k, v in settings["env"].items() if k.lower().endswith("_proxy")}
    assert set(env) == {"HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY",
                        "no_proxy"}

    def route(variables: dict, url: str) -> str:
        for name in list(os.environ):
            monkeypatch.delenv(name)
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        req = urllib.request.Request(url)
        handler = urllib.request.ProxyHandler()
        opener = getattr(handler, f"{req.type}_open", None)
        if opener is not None:
            opener(req)
        return req.host if req.host != urllib.parse.urlsplit(url).netloc else "direct"

    egress = urllib.parse.urlsplit(PROXY).netloc
    assert route(env, "http://ollama-relay:8180/api/generate") == "direct"
    assert route(env, "http://ollama-relay:8180/api/tags") == "direct"
    # NO_PROXY is a domain suffix (urllib's proxy_bypass_environment, as curl and Node read
    # it): a subdomain of the relay's name goes direct too (observed). It opens no route: the
    # terminal's only network, agent, is internal.
    assert route(env, "http://x.ollama-relay:8180/") == "direct"
    for url in ("https://api.anthropic.com/v1/messages", "http://bphome:8180/",
                "http://memory:8180/", "http://ollama-relay.example:8180/api/generate",
                "http://x-ollama-relay:8180/", "http://host.docker.internal:11434/api/tags",
                "http://10.0.0.1:8180/"):
        assert route(env, url) == egress, url
    without = {k: v for k, v in env.items() if k.lower() != "no_proxy"}
    assert route(without, "http://ollama-relay:8180/api/generate") == egress


def test_env_pins_governances_kill_switches_and_repoints(settings):
    """Each pin holds its strict value in the managed `env`, which beats bp's own settings `env` for
    the same name (hook-env probe, 2026-11-23); each is today's effective value. The helper the
    wrappers would source names a path that must not exist; the data directory stays the seed's."""
    env = settings["env"]
    for name, value in GOVERNANCE_PINS.items():
        assert env[name] == value, name
    helper = env["GOVERNANCE_SECRETS_HELPER"]
    assert helper.startswith("/opt/bp/etc/governance/"), helper
    assert not (ROOTFS / helper.lstrip("/")).exists(), helper
    for name in ("GOVERNANCE_DATA_DIR", "GOVERNANCE_AUDIT_DB", "GOVERNANCE_LEGACY_ROOTS"):
        assert name not in env, name
