"""Task 4.7 (M4 slice S4): Claude Code's managed settings in the -workspace image, offline.

The file is /etc/claude-code/managed-settings.json, the Linux system path Anthropic documents
(S0 facts, claim 1). Managed settings rank above user, project, local and --settings values, so
the terminal's user bp (7400) cannot override them. The image's copy is root-owned, 0644, in a
root 0755 directory, and is the only Claude Code settings source the image ships.

Every key comes from S0 facts claim 2, with that claim's corrections:
- the marketplace allow-list is `strictKnownMarketplaces` (managed-only), with one entry, the
  Bulletproof marketplace seeded at /opt/bp/claude-seed/marketplace (slice S5);
- the MCP allow-list is `allowedMcpServers`. It is empty in this slice (open call 10, option a:
  memory and compliance add their entries with their slices, S12 and S11). An empty array
  allows no server; leaving the key out would allow every server. `allowManagedMcpServersOnly`
  makes the managed list the only one that counts; without it, the lists from every scope merge
  and a user's own settings could widen it;
- bypass-permissions mode is the NESTED key `permissions.disableBypassPermissionsMode`, value
  "disable";
- the login method is `forceLoginMethod: "claudeai"`, with the residual stated in
  test_login_method_is_the_subscription;
- auto-update, telemetry, error reporting and non-essential traffic have no settings key: they
  are environment variables in the managed `env` block, as is the egress proxy address;
- the managed hooks and their lock (`hooks`, `allowManagedHooksOnly`) are slice S6's. They are
  absent here, and S6 adds them to this same object (LATER).
"""

from __future__ import annotations

import json
import re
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

# Every settings key S0 facts claim 2 confirms, with the value type the docs give. The file may
# hold only keys from this table. Nested keys are written with a dot.
CONFIRMED_KEYS = {
    "strictKnownMarketplaces": list,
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
# Slice S6 adds these (managed hooks from root-owned copies, and the hooks lock). Until then,
# none may be present. disableAllHooks must never be present: it would also unload the
# managed guards' siblings, and only managed settings could turn it back off.
LATER = {"hooks": "S6", "allowManagedHooksOnly": "S6"}
NEVER = {"disableAllHooks"}

EXPECTED = {
    "strictKnownMarketplaces": [
        {"source": "directory", "path": SEEDED_MARKETPLACE},
    ],
    "allowedMcpServers": [],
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
    are variable names, not settings keys)."""
    out = []
    if isinstance(node, dict):
        for k, v in node.items():
            path = f"{prefix}{k}"
            out.append(path)
            if path != "env":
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


def test_the_marketplace_allow_list_is_the_one_seeded_marketplace(settings):
    """One entry, a `directory` source for the marketplace seeded in the image (S5), by its
    absolute path. No pattern entry (`hostPattern`, `pathPattern`, a `github` owner wildcard)
    that could admit a second marketplace, and no network source. An empty list would block
    the Bulletproof marketplace too; a missing key would allow every marketplace."""
    entries = settings["strictKnownMarketplaces"]
    assert len(entries) == 1, entries
    assert entries[0] == {"source": "directory", "path": SEEDED_MARKETPLACE}
    path = entries[0]["path"]
    assert path.startswith("/") and Path(path).as_posix() == path and ".." not in path.split("/")
    assert "blockedMarketplaces" not in settings


SEED = "/opt/bp/claude-seed"


def test_the_marketplace_entry_is_where_the_seed_puts_it(settings, tmp_path):
    """Cross-check of slices S4 and S5 (added with their merge). The managed entry is exactly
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
    assert settings["strictKnownMarketplaces"] == [
        {"source": "directory", "path": "/opt/bp/claude-seed/marketplace"}]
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


def test_the_mcp_allow_list_is_empty_and_authoritative(settings):
    """`allowedMcpServers` is present and empty: no server a user, a project or a plugin adds is
    allowed (unset would allow every server). `allowManagedMcpServersOnly` is the boolean true,
    so a user's or project's own allowedMcpServers cannot widen the list. Memory and compliance
    add their entries with their slices (S12, S11), by `serverCommand` or `serverUrl`, never by
    `serverName` alone (a name is the label a user picks, so it is not a control)."""
    assert "allowedMcpServers" in settings
    assert settings["allowedMcpServers"] == []
    assert settings["allowManagedMcpServersOnly"] is True
    assert "deniedMcpServers" not in settings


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
      internal (open call 7, option a).
    A managed `env` value overrides the same variable from the shell and from every lower
    settings file (settings-reference page, `env`)."""
    env = settings["env"]
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()), env
    for name in ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_AUTOUPDATER",
                 "DISABLE_UPDATES", "DISABLE_TELEMETRY", "DISABLE_ERROR_REPORTING"):
        assert env[name] == "1", name
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        assert env[name] == PROXY, name
    assert "NO_PROXY" not in env and "no_proxy" not in env
    assert set(env) == set(EXPECTED["env"])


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


def test_no_secret_looking_value(settings):
    """No value looks like a credential, and no key that names one carries a value. The file
    is world-readable by design, so nothing in it may be secret."""
    for path, value in scalars(settings):
        leaf = path.rsplit(".", 1)[-1].split("[", 1)[0]
        if isinstance(value, str):
            for pattern in SECRET_VALUE:
                assert not pattern.search(value), (path, pattern.pattern)
        if name_words(leaf) & SECRET_WORDS:
            assert value in ("", None, True, False), (path, value)
    # The detectors themselves.
    assert name_words("ANTHROPIC_API_KEY") & SECRET_WORDS
    assert name_words("authToken") & SECRET_WORDS
    assert not name_words("disableBypassPermissionsMode") & SECRET_WORDS
    assert all(p.search(v) for p, v in zip(SECRET_VALUE, (
        "sk-ant-x", "Bearer x", "eyJhbGciOiJI", "a" * 32, "Zm9v" * 8, "http://u:p@h")))


def test_hooks_are_left_for_slice_s6(settings):
    """The managed guards and their lock are slice S6's. Until S6, no hooks key and no hooks
    lock. disableAllHooks is never set: it would turn off every hook, the managed guards
    included."""
    for key, owner in LATER.items():
        assert key not in settings, f"{key} is slice {owner}'s"
    for key in NEVER:
        assert key not in settings, key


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
    proxy, an Anthropic variable) under the managed env."""
    banned = {".claude", ".claude.json", ".mcp.json", "managed-mcp.json", "managed-settings.d",
              "settings.json", "settings.local.json"}
    found = []
    for p in ROOTFS.rglob("*"):
        rel = "/" + p.relative_to(ROOTFS).as_posix()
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
