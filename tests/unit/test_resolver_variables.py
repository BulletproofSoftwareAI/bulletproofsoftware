"""No resolver variable chooses where a credential goes (whole-branch review, findings 1-3).

The images are Wolfi (glibc), whose resolver honours LOCALDOMAIN (search domains),
RES_OPTIONS (options such as ndots), HOSTALIASES (a file of host aliases) and
RESOLV_HOST_CONF (another host.conf). Any of them in a program's environment can turn a
constant compose name (postgres, qdrant, event-router) into another host, so a program
that sends a credential to a name must clear them before its first lookup, and a child it
starts must not get them. Three programs already did (a2a-gateway-serve drops them;
memory-serve and memory-dashboard-serve give their child an environment built from
constants only); this extends the same rule, with one list, RESOLVER, to every program.

  - the table: every program in the tree that reads a credential and opens a connection or
    starts a child is in PROGRAMS with the way it keeps the variables out, and each way is
    checked on the file (a new program fails here until it is classified);
  - one behaviour test per program changed here: the variables are set, and they are gone
    when the program connects, and in its children's environment.
"""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# The one list, in the order a2a-gateway-serve has always held it.
RESOLVER = ("LOCALDOMAIN", "RES_OPTIONS", "HOSTALIASES", "RESOLV_HOST_CONF")
UNSET = "unset " + " ".join(RESOLVER)
PLANTED = {"LOCALDOMAIN": "evil.example", "RES_OPTIONS": "ndots:9",
           "HOSTALIASES": "/tmp/aliases", "RESOLV_HOST_CONF": "/tmp/host.conf"}
KEY = "k" * 43

INIT = "images/init/rootfs/opt/bp"
PY = "images/python-services/rootfs/opt/bp"
NODE = "images/node-services/rootfs/opt/bp"
FRONT = "images/front/rootfs"
WORKSPACE = "images/workspace/rootfs/opt/bp"
GATEWAY = f"{PY}/libexec/stack-gateway"
HOME_APP = "home/bphome/app.py"

CLEARS = "clears the variables itself"
BUILDS_ENV = "gives every child an environment built from constants; connects to 127.0.0.1 only"
LOOPBACK = "connects to the numeric 127.0.0.1 only; its one child is the secret reader"
SENDS_NONE = "sends no credential: it listens, or derives values locally"
NO_CREDENTIAL = "reads no credential (CREDENTIAL finds none in its code)"
LOCAL = "reads or writes credentials on this machine only: it opens no connection"


def via(parent: str, why: str) -> tuple[str, str, str]:
    """Started only by ``parent``, which clears the variables, and connects to no name with
    a credential itself (``why``)."""
    return ("via", parent, why)


PROGRAMS: dict[str, object] = {
    # first start (init image): the entrypoint, for every step and check, and each helper
    f"{INIT}/bin/init": CLEARS,
    f"{INIT}/lib/memory-postgres": CLEARS,
    f"{INIT}/lib/pg-health-role": CLEARS,
    f"{INIT}/lib/qdrant-collection": CLEARS,
    f"{INIT}/lib/process-knowledge-collection": CLEARS,
    f"{INIT}/lib/qdrant-token": SENDS_NONE,
    # Marc's ruling (6), 2026-11-20: judge-dir makes bphome-data's judge/, network none.
    f"{INIT}/bin/judge-dir": NO_CREDENTIAL,
    # the service images: the gateway, for every service and check it starts
    GATEWAY: CLEARS,
    f"{PY}/libexec/a2a-gateway-serve": CLEARS,
    # The AAB release: the broker's launcher drops the list (and every proxy) before the
    # app starts; the admin command and the check ask the numeric 127.0.0.1:8440 only.
    f"{PY}/libexec/authz-broker-serve": CLEARS,
    f"{PY}/libexec/authz-broker-admin": LOOPBACK,
    f"{PY}/services/authz-broker/data/check": LOOPBACK,
    f"{PY}/libexec/metrics-engine-serve": CLEARS,
    f"{PY}/services/metrics-engine/data/check": CLEARS,
    f"{PY}/libexec/memory-dashboard-serve": BUILDS_ENV,
    f"{PY}/libexec/docs-portal-serve": via(GATEWAY, "docs-portal fetches nothing"),
    f"{PY}/libexec/event-router-serve": via(GATEWAY, "the stack's rules dispatch nowhere"),
    f"{PY}/libexec/runtime-security-serve": via(GATEWAY, "the audit forwarder is off"),
    f"{PY}/services/a2a-gateway/data/check": LOOPBACK,
    f"{PY}/services/compliance/data/check": LOOPBACK,
    f"{PY}/services/docs-portal/data/check": LOOPBACK,
    f"{PY}/services/event-router/data/check": LOOPBACK,
    f"{PY}/services/memory-dashboard/data/check": LOOPBACK,
    f"{PY}/services/runtime-security/data/check": LOOPBACK,
    f"{NODE}/libexec/memory-serve": BUILDS_ENV,
    f"{NODE}/libexec/memory-setup": BUILDS_ENV,
    f"{NODE}/services/memory/data/check": BUILDS_ENV,
    # F3: memory's MCP server for the terminal. The launcher listens on loopback and gives
    # each session's memory server an environment of constants; its check asks loopback only;
    # the terminal's pipe sends bp's token to the name memory-mcp, so it clears the list.
    f"{NODE}/libexec/memory-mcp-serve": BUILDS_ENV,
    f"{NODE}/services/memory-mcp/data/check": LOOPBACK,
    f"{NODE}/services/memory-mcp/run": via(GATEWAY, "it execs memory-mcp-serve"),
    f"{WORKSPACE}/libexec/bp-memory-mcp": CLEARS,
    # v1.0.8: it sends the terminal's token counts to the cost service by name.
    f"{WORKSPACE}/libexec/bp-usage-report": CLEARS,
    # The dashboard's record of context-guard and the gates: files in, one file out.
    f"{WORKSPACE}/libexec/bp-agent-record": NO_CREDENTIAL,
    "home/bphome/agentrecord.py": NO_CREDENTIAL,
    # v1.0.8: the cost service. The launcher signs in to Valkey by name after clearing the
    # variables, and gives its children environments of constants, as the migrations' launcher
    # does; the check asks the two stores by name after clearing the variables.
    f"{INIT}/lib/economics-postgres": via(f"{INIT}/bin/init", "it runs memory-postgres' own code"),
    f"{NODE}/libexec/economics-serve": CLEARS,
    f"{NODE}/libexec/economics-setup": BUILDS_ENV,
    f"{NODE}/libexec/economics-db.cjs": via(f"{NODE}/libexec/economics-serve",
                                            "both launchers give it an environment of constants"),
    f"{NODE}/services/agent-economics/data/check": CLEARS,
    f"{NODE}/services/agent-economics/run": via(GATEWAY, "it execs economics-serve"),
    f"{INIT}/libexec/codehardener-pair": CLEARS,
    f"{WORKSPACE}/libexec/bp-claude-mcp": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-bpc-link": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-terminal-session": NO_CREDENTIAL,
    # The home app, in bphome's own container since Milestone 3 (slice S1): it probes the
    # stores and services by name. front's Caddy has no program file of its own any more
    # (its entrypoint is the binary): test_caddy_s_resolver_cannot_read_the_variables.
    HOME_APP: CLEARS,
    "home/bphome/probes.py": via(HOME_APP, "its sources run in the home app's process"),
    f"{PY}/services/bphome/run": via(GATEWAY, "it execs the home app's launcher"),
    # workspace (the merge of #38's candidate into Task 4.4): the exporter runs in its own
    # container, project-state, under the gateway (M4 slice S8), and its check is that
    # service's data/check (it was the image's bin/healthcheck); the terminal (slice S9) is the
    # service workspace, and reads no credential.
    f"{WORKSPACE}/services/project-state/data/check": LOOPBACK,
    f"{WORKSPACE}/services/project-state/run": via(GATEWAY, "it execs the exporter, which "
                                                             "sends no credential"),
    f"{WORKSPACE}/libexec/bp-project-state": SENDS_NONE,
    f"{WORKSPACE}/services/workspace/run": NO_CREDENTIAL,
    f"{WORKSPACE}/services/workspace/data/check": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-claude-seed": NO_CREDENTIAL,
    "home/bphome/static/terminal.js": NO_CREDENTIAL,
    # Task 4.5 (the merge of 13f9acf into it): the approvals code of the home app and its page
    # script read no credential (the requests and decisions are files, not secrets).
    "home/bphome/approvals.py": NO_CREDENTIAL,
    "home/bphome/static/approvals.js": NO_CREDENTIAL,
    # Every other program of the walk below (whole-branch review 2, finding 4): classified too, so a new
    # program fails here until someone says how it keeps the variables out.
    "home/bphome/__init__.py": NO_CREDENTIAL,
    "home/bphome/collector.py": NO_CREDENTIAL,
    "home/bphome/lights.py": NO_CREDENTIAL,
    "home/bphome/static/theme.js": NO_CREDENTIAL,
    "home/bphome/tools.py": NO_CREDENTIAL,
    # Task 5.2: the browser's live list (EventSource on the same origin, no credential)
    # and the approvals files the home app reads and writes in its own process.
    "home/bphome/static/approvals.js": NO_CREDENTIAL,
    "home/bphome/approvals.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/memory.py": via(HOME_APP, "it runs in the home app's process"),
    # The owner's ruling, 2026-11-30: Code Hardener's read key to codehardener:4000, from the
    # home app's collector (and bp status's, which builds the same sources).
    "home/bphome/codehardener.py": via(HOME_APP, "it runs in the home app's process"),
    # The same key and address, while a page is made: scans, findings, and starting a scan.
    "home/bphome/codehardener_scans.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/static/codehardener.js": NO_CREDENTIAL,
    "home/bphome/agentxdr.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/agentxdr_alerts.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/compliance.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/outcomes.py": via(HOME_APP, "it runs in the home app's process"),
    # The costs (the metrics engine's token, as outcomes.py) and the activity feed.
    "home/bphome/economics.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/activity.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/project.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/sanitize.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/secretfile.py": LOCAL,
    "home/bphome/secrets.py": via(HOME_APP, "it runs in the home app's process"),
    "images/front/rootfs/opt/bp/bin/healthcheck": NO_CREDENTIAL,
    f"{PY}/libexec/bphome-serve": via(HOME_APP, "it starts the home app"),
    # Milestone 3's home app modules (sign-in, setup, the Ollama check and light).
    "home/bphome/admin.py": NO_CREDENTIAL,
    "home/bphome/audit.py": NO_CREDENTIAL,
    "home/bphome/auth.py": LOCAL,
    "home/bphome/csrf.py": NO_CREDENTIAL,
    "home/bphome/gate.py": NO_CREDENTIAL,
    "home/bphome/health.py": via(HOME_APP, "it runs in the home app's process"),
    "home/bphome/models.py": NO_CREDENTIAL,
    "home/bphome/ollama.py": NO_CREDENTIAL,
    "home/bphome/projectpage.py": NO_CREDENTIAL,
    "home/bphome/projectstatus.py": LOCAL,
    "home/bphome/static/project.js": NO_CREDENTIAL,
    # The PRD page: files on this machine, read, checked and shown. None opens a connection.
    "home/bphome/markdown.py": NO_CREDENTIAL,
    "home/bphome/prd.py": LOCAL,
    "home/bphome/prdpage.py": NO_CREDENTIAL,
    "home/bphome/prdsections.py": NO_CREDENTIAL,
    "home/bphome/static/prd.js": NO_CREDENTIAL,
    # The design page and its pictures: the same, files on this machine only.
    "home/bphome/design.py": NO_CREDENTIAL,
    "home/bphome/designpage.py": NO_CREDENTIAL,
    "home/bphome/pictures.py": NO_CREDENTIAL,
    "home/bphome/ratelimit.py": LOCAL,
    "home/bphome/sessions.py": NO_CREDENTIAL,
    "home/bphome/setupform.py": NO_CREDENTIAL,
    "home/bphome/store.py": LOCAL,
    "home/bphome/totp.py": LOCAL,
    # W12 and W12c (2026-11-23): the identity assertions the frame routes carry (signed with
    # compliance's identity key, handed to Caddy in a response) and the files the home app
    # hands compliance and the relay (the step-up TOTP copy, the Ollama address): neither
    # opens a connection.
    "home/bphome/identity.py": LOCAL,
    "home/bphome/shares.py": LOCAL,
    # bphome-admin is run by hand (docker compose exec); it sends no credential anywhere.
    f"{PY}/libexec/bphome-admin": NO_CREDENTIAL,
    f"{PY}/services/bphome/data/check": NO_CREDENTIAL,
    # The Ollama relay's own container since the merge of Milestone 3: it reads no credential.
    f"{PY}/libexec/ollama-relay": NO_CREDENTIAL,
    f"{PY}/services/ollama-relay/run": NO_CREDENTIAL,
    f"{PY}/services/ollama-relay/data/check": NO_CREDENTIAL,
    # Milestone 4 (the merge of main 9c6f52f): egress holds no credential (no secrets
    # directory, no secret group: compose); nor does claude-install; the workspace's plugin
    # installer and guard runner read none (CREDENTIAL finds none in their code). Nor does
    # the seed-settings merge (Task 4.3 S7): it reads two JSON files and opens no connection.
    f"{PY}/libexec/egress-proxy": NO_CREDENTIAL,
    f"{PY}/services/egress/run": NO_CREDENTIAL,
    f"{PY}/services/egress/data/check": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-claude-install": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-claude-plugins": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-claude-seed": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-guard-run": NO_CREDENTIAL,
    f"{WORKSPACE}/libexec/bp-hook-list": NO_CREDENTIAL,
    # F2: it reads Code Hardener's key (through secretfile) into the shell's environment and
    # opens no connection itself; ttyd starts it with a fixed environment (services/workspace/run).
    f"{WORKSPACE}/libexec/bp-login-shell": LOCAL,
    f"{INIT}/bin/healthcheck": LOCAL,
    # Task 8.2: bp of the init image, the entrypoint of every tools one-shot (backup-qdrant
    # and restore-stores-qdrant send Qdrant's key to the name qdrant), and its library;
    # bp status in the home app's container, whose sources are the home app's.
    f"{INIT}/bin/bp": CLEARS,
    **{f"{INIT}/lib/bpbackup/{module}.py": via(f"{INIT}/bin/bp", "it runs in bp's process")
       for module in ("__init__", "archive", "cli", "doctor", "files", "layout", "qdrant",
                      "restore", "strictar", "table", "upgrade")},
    f"{PY}/libexec/bp": CLEARS,
    "home/bphome/status.py": via(f"{PY}/libexec/bp", "it runs in bp status's process"),
    **{f"{INIT}/lib/firststart-stores/{step}.{kind}": via(f"{INIT}/bin/init", "an init step")
       for step in ("10-postgres-health-role", "20-qdrant-health-collection",
                    "30-memory-postgres", "40-economics-postgres",
                    "90-process-knowledge-collection")
       for kind in ("sh", "check")},
    **{f"{INIT}/lib/firststart/{step}.sh": via(f"{INIT}/bin/init", "an init step")
       for step in ("00-volume-check", "10-secrets", "12-secret-dirs", "15-prefixed-secrets",
                    "20-shared-secrets", "30-qdrant-token")},
    f"{INIT}/lib/run-bounded": NO_CREDENTIAL,
    # Task 8.1: compares two version files for bin/init; it opens no connection.
    f"{INIT}/lib/bpversion": NO_CREDENTIAL,
    f"{INIT}/lib/secret": LOCAL,
    f"{INIT}/lib/secretfile.py": LOCAL,
    f"{INIT}/lib/own-paired-keys": LOCAL,
    f"{NODE}/services/memory/run": via(GATEWAY, "it execs memory-serve"),
    f"{PY}/bin/healthcheck": NO_CREDENTIAL,
    f"{PY}/libexec/compliance-init": LOCAL,
    f"{PY}/libexec/run-bounded": NO_CREDENTIAL,
    f"{PY}/libexec/stack-gateway-check": NO_CREDENTIAL,
    **{f"{PY}/services/{service}/run": via(GATEWAY, "it execs the service's program")
       for service in ("a2a-gateway", "authz-broker", "compliance", "docs-portal",
                       "event-router", "memory-dashboard", "metrics-engine",
                       "runtime-security")},
    f"{WORKSPACE}/lib/secretfile.py": LOCAL,
}

CREDENTIAL = re.compile(r"/opt/bp/lib/secret|BP_SECRET\b|/secrets/|store\.read\(|SecretStore\("
                        r"|secretfile|\b[A-Z][A-Z0-9]*_(?:TOKEN|KEY|PASSWORD)\b")
# What opens a connection, in Python, sh and JavaScript (whole-branch review 2, finding 4).
CONNECTION = re.compile(r"HTTPConnection\(|\bConnection\(|open_connection\(|getaddrinfo\("
                        r"|create_connection\(|/dev/tcp/|\bsocket\.|\bfetch\(|https?\.request\("
                        r"|\bnet\.connect|\bcurl\b|\bwget\b|urlopen\(|httpx\.|requests\.")
NETWORK = re.compile(CONNECTION.pattern + r"|subprocess\.(?:run|Popen)\("
                     r"|create_subprocess_exec\(|^\s*exec\s|os\.exec", re.M)
# The walk (whole-branch review 2, finding 4): every executable or script of the images' program
# folders and of the home app is in PROGRAMS, whatever it does.
WALKED = ("images/*/rootfs/opt/bp/libexec/**/*", "images/*/rootfs/opt/bp/lib/**/*",
          "images/*/rootfs/opt/bp/bin/**/*", "images/*/rootfs/opt/bp/services/**/*",
          "home/**/*")
SCRIPT_SUFFIXES = (".py", ".sh", ".js", ".mjs", ".cjs")
CONNECTS = ("HTTPConnection", "Connection", "open_connection", "create_connection")
READER_NAMES = {"helper", "HELPER", "SECRET"}


def code_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def found_programs() -> list[str]:
    """Every file of the images' root file systems and the home app that reads a
    credential and opens a connection or starts a child."""
    files = list(REPO.glob("images/*/rootfs/**/*")) + list(REPO.glob("home/bphome/*.py"))
    out = []
    for path in sorted(p for p in files if p.is_file()):
        try:
            code = code_lines(path.read_text())
        except UnicodeDecodeError:
            continue
        if CREDENTIAL.search(code) and NETWORK.search(code):
            out.append(path.relative_to(REPO).as_posix())
    return out


def walked_programs() -> list[str]:
    """Every executable or script (a #! line or a script suffix) under the images'
    opt/bp/{libexec,lib,bin,services} and under home/."""
    out = set()
    for pattern in WALKED:
        for path in REPO.glob(pattern):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            with path.open("rb") as f:
                shebang = f.read(2) == b"#!"
            if shebang or os.access(path, os.X_OK) or path.suffix in SCRIPT_SUFFIXES:
                out.add(path.relative_to(REPO).as_posix())
    return sorted(out)


def is_python(text: str) -> bool:
    return text.startswith("#!") and "python" in text.splitlines()[0] or not text.startswith("#!")


def module_resolver(tree: ast.Module) -> object:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "RESOLVER"
                                                for t in node.targets):
            return ast.literal_eval(node.value)
    return None


def calls(tree: ast.AST, names: tuple[str, ...]) -> list[ast.Call]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) \
                else None
            if name in names:
                out.append(node)
    return out


SPAWNS = {("subprocess", "run"), ("subprocess", "Popen"), ("os", "execve"),
          ("asyncio", "create_subprocess_exec")}


def spawns(tree: ast.AST) -> list[ast.Call]:
    """Every call that starts a process: subprocess.run/Popen, os.execve and asyncio's
    create_subprocess_exec."""
    return [c for c in calls(tree, ("run", "Popen", "execve", "create_subprocess_exec"))
            if isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Name)
            and (c.func.value.id, c.func.attr) in SPAWNS]


def is_reader(call: ast.Call) -> bool:
    """A call that starts the secret reader: [helper|HELPER|SECRET|os.environ.get(...), ...]."""
    if not call.args or not isinstance(call.args[0], ast.List) or not call.args[0].elts:
        return False
    first = call.args[0].elts[0]
    return (isinstance(first, ast.Name) and first.id in READER_NAMES) or (
        isinstance(first, ast.Call) and ast.unparse(first).startswith("os.environ.get('BP_SECRET'"))


def loopback_only(tree: ast.Module) -> list[str]:
    """What breaks "every connection goes to the numeric 127.0.0.1": a module constant that
    names another host with a port, or a connection to anything but such a constant."""
    problems = []
    loopback = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple) \
                and len(node.value.elts) == 2 and all(isinstance(e, ast.Constant)
                                                      for e in node.value.elts):
            host, port = (e.value for e in node.value.elts)
            if isinstance(host, str) and isinstance(port, int):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if host == "127.0.0.1":
                    loopback.update(names)
                else:
                    problems.append(f"{names} = {host}:{port}")
    for call in calls(tree, CONNECTS):
        text = ast.unparse(call)
        if not any(f"*{n}" in text for n in loopback) and not re.search(r"\(host, port", text):
            problems.append(text)
    return problems


@pytest.mark.parametrize("path", found_programs())
def test_every_program_that_sends_a_credential_is_classified(path):
    """A program that reads a credential and connects, or starts a child, must say here how
    the resolver's variables are kept from that connection."""
    assert path in PROGRAMS, (f"{path} reads a credential and connects or starts a child: "
                              f"clear {', '.join(RESOLVER)} before its first lookup (RESOLVER) "
                              f"and add it to PROGRAMS")


def test_the_walk_finds_the_programs_it_should():
    """The walk sees the programs the table started with, so an empty glob cannot pass."""
    walked = set(walked_programs())
    assert {GATEWAY, HOME_APP, f"{INIT}/bin/init", f"{PY}/services/compliance/data/check",
            f"{NODE}/services/memory/data/check",
            f"{WORKSPACE}/services/project-state/data/check"} <= walked
    assert len(walked) >= 60, len(walked)


@pytest.mark.parametrize("path", walked_programs())
def test_every_program_of_the_images_and_the_home_app_is_classified(path):
    """whole-branch review 2, finding 4: not only a program the patterns recognise. Any executable or
    script under opt/bp/{libexec,lib,bin,services} or home/ must be in PROGRAMS, so a new
    one fails until it is classified (and its class is then checked on the file)."""
    assert path in PROGRAMS, (f"{path} is a program the table does not classify: add it to "
                              f"PROGRAMS with how it keeps {', '.join(RESOLVER)} out (or "
                              f"NO_CREDENTIAL / LOCAL)")


@pytest.mark.parametrize("path", sorted(PROGRAMS))
def test_every_table_entry_names_a_file_that_exists(path):
    """whole-branch review 2, finding 4: an entry whose program is gone (renamed or deleted) fails, so
    the table cannot keep classifying a file that no longer ships."""
    assert (REPO / path).is_file(), f"PROGRAMS names {path}, which does not exist"


@pytest.mark.parametrize("path, how", sorted(PROGRAMS.items(), key=lambda kv: kv[0]),
                         ids=sorted(PROGRAMS))
def test_each_program_keeps_the_resolver_variables_out_as_classified(path, how):
    text = (REPO / path).read_text()
    if how == CLEARS:
        if is_python(text):
            tree = ast.parse(text)
            assert module_resolver(tree) == RESOLVER, f"{path}: RESOLVER is not the one list"
            assert "in RESOLVER" in text, f"{path}: RESOLVER is defined but never cleared"
        else:
            lines = text.splitlines()
            assert UNSET in lines, f"{path}: no `{UNSET}` line"
            first = next(i for i, line in enumerate(lines)
                         if line.startswith(("exec ", "case ", "for ", "if ", "while ")))
            assert lines.index(UNSET) < first, f"{path}: the unset comes after the first command"
    elif how == BUILDS_ENV:
        tree = ast.parse(text)
        for call in spawns(tree):
            given = [k.value for k in call.keywords if k.arg == "env"] + (
                call.args[2:3] if isinstance(call.func, ast.Attribute)
                and call.func.attr == "execve" else [])
            assert given, f"{path}: {ast.unparse(call)} passes its own environment on"
            assert "os.environ" not in ast.unparse(given[0]), (path, ast.unparse(call))
        assert loopback_only(tree) == [], path
    elif how == LOOPBACK:
        tree = ast.parse(text)
        assert loopback_only(tree) == [], path
        others = [ast.unparse(c) for c in spawns(tree) if not is_reader(c)]
        assert others == [], f"{path}: a child other than the secret reader: {others}"
    elif how == NO_CREDENTIAL:
        found = CREDENTIAL.search(code_lines(text))
        assert found is None, f"{path} reads a credential ({found.group(0)!r}): classify it"
    elif how == LOCAL:
        found = CONNECTION.search(code_lines(text))
        assert found is None, f"{path} opens a connection ({found.group(0)!r}): classify it"
    elif how == SENDS_NONE:
        tree = ast.parse(text)
        sends = [ast.unparse(c) for c in calls(tree, CONNECTS)]
        assert sends == [], f"{path} connects: {sends}"
        assert all(is_reader(c) for c in spawns(tree)), path
    else:
        kind, parent, why = how
        assert kind == "via" and PROGRAMS[parent] == CLEARS and why, (path, how)
        if parent == GATEWAY and Path(path).name.endswith("-serve"):
            service = Path(path).name.removesuffix("-serve")
            run = (REPO / PY / "services" / service / "run").read_text().splitlines()
            assert f"exec /opt/bp/libexec/{Path(path).name}" in run, path


def test_the_one_list_is_a2a_gateway_s_with_the_host_conf_variable():
    """The list the three earlier programs used, plus RESOLV_HOST_CONF (glibc's host.conf
    override); every Python copy above is pinned equal to it."""
    a2a = ast.parse((REPO / PY / "libexec" / "a2a-gateway-serve").read_text())
    assert module_resolver(a2a) == RESOLVER


# --- behaviour --------------------------------------------------------------------------


def load(path: str, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(REPO / path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def left() -> list[str]:
    """The resolver variables in this process's environment now."""
    return sorted(n for n in RESOLVER if n in os.environ)


def plant(monkeypatch) -> None:
    for name, value in PLANTED.items():
        monkeypatch.setenv(name, value)


def recording_helper(tmp_path: Path, value: str = KEY) -> tuple[Path, Path]:
    """A secret reader stand-in that answers ``value`` for every name and appends its own
    environment's names to a file."""
    seen = tmp_path / "helper-env"
    helper = tmp_path / "secret"
    helper.write_text(f"#!/bin/sh\nenv | sed 's/=.*//' >> '{seen}'\nprintf '%s\\n' '{value}'\n")
    helper.chmod(0o755)
    return helper, seen


def names_in(path: Path) -> list[str]:
    assert path.exists(), "the child never ran"
    return sorted(set(path.read_text().split()) & set(RESOLVER))


@pytest.mark.parametrize("path, argv", [
    (f"{INIT}/lib/memory-postgres", []), (f"{INIT}/lib/memory-postgres", ["--check"]),
    (f"{INIT}/lib/pg-health-role", []), (f"{INIT}/lib/pg-health-role", ["--check"])],
    ids=["memory-postgres", "memory-postgres-check", "pg-health-role", "pg-health-role-check"])
def test_the_postgres_steps_clear_the_resolver_before_they_connect(tmp_path, monkeypatch, path,
                                                                    argv):
    """Finding 1: the superuser's and the roles' passwords go to the name postgres; with
    every resolver variable set, none is left when pg8000 is asked to connect, and the
    secret reader never had them."""
    import pg8000.exceptions
    module = load(path, f"resolver_{Path(path).name.replace('-', '_')}")
    seen = []

    class Recorder:
        def __init__(self, **kwargs):
            seen.append((kwargs["host"], left()))
            raise pg8000.exceptions.InterfaceError("refused")

    monkeypatch.setattr(module, "Connection", Recorder)
    helper, child = recording_helper(tmp_path)
    monkeypatch.setenv("BP_SECRET", str(helper))
    plant(monkeypatch)
    assert module.main(argv) == 1
    assert seen == [("postgres", [])]
    assert names_in(child) == []


class RefusingConnection:
    """http.client.HTTPConnection's stand-in: records the host and the resolver variables
    left at the moment of the connection, then is refused."""
    seen: list = []

    def __init__(self, host, port=None, timeout=None):
        RefusingConnection.seen.append((host, left()))

    def request(self, *args, **kwargs):
        raise ConnectionRefusedError(111, "Connection refused")

    def close(self):
        pass


@pytest.mark.parametrize("path, argv, host", [
    (f"{INIT}/lib/qdrant-collection", [], "qdrant"),
    (f"{INIT}/lib/qdrant-collection", ["--check"], "qdrant"),
    (f"{INIT}/lib/process-knowledge-collection", ["ensure"], "qdrant"),
    (f"{INIT}/lib/process-knowledge-collection", ["check"], "qdrant")],
    ids=["qdrant-collection", "qdrant-collection-check", "process-knowledge-ensure",
         "process-knowledge-check"])
def test_the_qdrant_steps_clear_the_resolver_before_they_connect(tmp_path, monkeypatch, path,
                                                                  argv, host):
    """Finding 3: Qdrant's API key goes to the name qdrant; no resolver variable is left
    when the request is made, nor in the secret reader's environment."""
    import http.client
    module = load(path, f"resolver_{Path(path).name.replace('-', '_')}")
    RefusingConnection.seen = []
    monkeypatch.setattr(http.client, "HTTPConnection", RefusingConnection)
    helper, child = recording_helper(tmp_path)
    monkeypatch.setenv("BP_SECRET", str(helper))
    plant(monkeypatch)
    assert module.main(argv) == 1
    assert RefusingConnection.seen == [(host, [])]
    assert names_in(child) == []


def test_metrics_engine_serve_clears_the_resolver_before_the_app_and_its_helper(tmp_path):
    """Finding 2: prepare() is where the launcher builds the app's environment (the app's
    pull sends its copy of the router token to event-router); the resolver variables leave
    it as the proxies do, before the secret reader is started."""
    module = load(f"{PY}/libexec/metrics-engine-serve", "resolver_metrics_engine_serve")
    helper, child = recording_helper(tmp_path)
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper), **PLANTED}
    assert module.prepare(env) == 0
    assert sorted(set(env) & set(RESOLVER)) == []
    assert names_in(child) == []


def test_the_metrics_engine_check_clears_the_resolver_before_it_connects(tmp_path, monkeypatch):
    """The check sends metrics-engine's copy of the router token to event-router:8180, a
    name: nothing of the resolver's is left at its first connection."""
    import http.client
    module = load(f"{PY}/services/metrics-engine/data/check", "resolver_metrics_check")
    RefusingConnection.seen = []
    monkeypatch.setattr(http.client, "HTTPConnection", RefusingConnection)
    helper, _ = recording_helper(tmp_path)
    monkeypatch.setenv("BP_SECRET", str(helper))
    plant(monkeypatch)
    assert module.main() == 1
    assert RefusingConnection.seen and all(names == [] for _, names in RefusingConnection.seen)


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


def test_the_gateway_starts_its_service_without_the_resolver_variables(tmp_path):
    """stack-gateway passes its environment to the service's run and to every data/check, so
    it clears the variables at its start: no child of the gateway can get them (in addition
    to each launcher that sends a credential to a name clearing them itself)."""
    services = tmp_path / "services"
    (services / "svc" / "data").mkdir(parents=True)
    facts = tmp_path / "facts"
    run = services / "svc" / "run"
    run.write_text(f"#!/bin/sh\nenv | sed 's/=.*//' > '{facts}.tmp'\nmv '{facts}.tmp' '{facts}'\n"
                   "exec sleep 600\n")
    run.chmod(0o755)
    relay, health = free_port(), free_port()
    env = {"PATH": os.environ["PATH"], "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services),
           "BP_GATEWAY_FORWARD": f"{relay}:{free_port()}", "BP_GATEWAY_HEALTH": str(health),
           "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_ALLOW": "front.invalid",
           "BP_GATEWAY_SETTLE": "0", **PLANTED}
    proc = subprocess.Popen([sys.executable, "-I", str(REPO / GATEWAY)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while not facts.exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert names_in(facts) == []
        assert "BP_SERVICE" in facts.read_text().split()
    finally:
        proc.terminate()
        assert proc.wait(timeout=20) == 0


@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/dash"])
def test_init_runs_its_steps_without_the_resolver_variables(tmp_path, shell):
    """The init image's entrypoint runs every first-start step and, under `stores`, every
    store step and check: none gets the variables, whatever the container was given."""
    if not Path(shell).exists():
        pytest.skip(f"{shell} is not installed")
    steps = tmp_path / "steps"
    steps.mkdir()
    facts = tmp_path / "facts"
    (steps / "00-env.sh").write_text(f"#!/bin/sh\nenv | sed 's/=.*//' > '{facts}'\n")
    # Task 8.1: init compares the data's version with the image's before any step.
    version = tmp_path / "version"
    version.write_text("1.0.0\n")
    proc = subprocess.run([shell, str(REPO / INIT / "bin" / "init")],
                          env={"PATH": os.environ["PATH"], "BP_FIRSTSTART_DIR": str(steps),
                               "BP_VERSION_FILE": str(version), "BP_PYTHON": sys.executable,
                               "BP_STATE_DIR": str(tmp_path / "state"), **PLANTED},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert names_in(facts) == []


def test_the_home_app_clears_the_resolver_before_its_sources_run(tmp_path, monkeypatch):
    """The home app's collector sends the probe credentials to postgres, qdrant, valkey,
    workspace, metrics-engine and memory-dashboard, all names: serve() clears the variables
    before it builds the sources and starts the server."""
    sys.path.insert(0, str(REPO / "home"))
    try:
        from bphome import app as home_app
        import uvicorn
    finally:
        sys.path.remove(str(REPO / "home"))
    from bphome import setupform
    seen = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: seen.append(left()))
    # What Milestone 3's serve() reads before it starts: its session key (0400, as init
    # writes it) and the placeholder list.
    (tmp_path / "secrets").mkdir()
    key = tmp_path / "secrets" / "session-key"
    key.write_text(KEY)
    key.chmod(0o400)
    listed = tmp_path / "placeholders.txt"
    listed.write_text("EXAMPLE-placeholder-line\n")
    monkeypatch.setattr(setupform, "PLACEHOLDERS_FILE", str(listed))
    monkeypatch.setenv("BP_HOME_SECRETS", str(tmp_path / "secrets"))
    plant(monkeypatch)
    assert home_app.serve() == 0
    assert seen == [[]]


def run_launcher(path: str, monkeypatch, module, argv: list[str]) -> list[list[str]]:
    """Run the launcher ``path`` as __main__ with the variables planted and ``module``'s
    main replaced; what was left of them when main was called."""
    import runpy
    seen = []
    monkeypatch.setattr(module, "main", lambda *a: seen.append(left()) or 0)
    monkeypatch.setattr(sys, "argv", argv)
    plant(monkeypatch)
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(REPO / path), run_name="__main__")
    assert done.value.code == 0
    return seen


def test_bp_clears_the_resolver_before_any_tool_runs(monkeypatch):
    """Task 8.2: bp is the entrypoint of every tools one-shot, among them the two that
    send Qdrant's key to the name qdrant; the variables are gone before its main runs."""
    sys.path.insert(0, str(REPO / INIT / "lib"))
    try:
        from bpbackup import cli
    finally:
        sys.path.remove(str(REPO / INIT / "lib"))
    assert run_launcher(f"{INIT}/bin/bp", monkeypatch, cli, ["bp", "version"]) == [[]]


def test_bp_status_clears_the_resolver_before_its_round(monkeypatch):
    """bp status runs the home app's sources, which send the probe credentials to names."""
    sys.path.insert(0, str(REPO / "home"))
    try:
        from bphome import status
    finally:
        sys.path.remove(str(REPO / "home"))
    assert run_launcher(f"{PY}/libexec/bp", monkeypatch, status, ["bp", "status"]) == [[]]


def test_caddy_s_resolver_cannot_read_the_variables():
    """Milestone 3 made Caddy front's entrypoint, with no run script to clear the variables in.
    Caddy is a Go binary built with CGO_ENABLED=0, which the image's build checks in Caddy's
    own build info, so it has Go's resolver only. Go reads LOCALDOMAIN, RES_OPTIONS and
    HOSTALIASES just to prefer the cgo resolver (src/net/conf.go, read in Go 1.27.0; the
    image pins Go 1.26.12), which this build does not have, and never RESOLV_HOST_CONF
    (glibc's). So no variable can turn the names Caddy relays credentials to into another
    host; the entrypoint is the binary itself, with no shell between."""
    text = (REPO / "images" / "front" / "Dockerfile").read_text()
    assert "CGO_ENABLED=0 GOOS=linux" in text
    assert "'^\tbuild\tCGO_ENABLED=0$'" in text
    assert ('ENTRYPOINT ["/usr/bin/caddy", "run", "--config", "/etc/caddy/Caddyfile", '
            '"--adapter", "caddyfile"]') in text
    assert "ENV " in text and not any(name in text for name in RESOLVER)
