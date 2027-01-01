"""AgentXDR's alerts on the dashboard, from a real AgentXDR (docs/dashboard.md, "AgentXDR's
alerts"; home/bphome/agentxdr_alerts.py).

The smallest part of the stack that serves the dashboard (front, the home app, first start and
the two stores it needs) with the AgentXDR release the catalog pins beside it, joined as the
installer does it: AgentXDR's own compose.yaml with agentxdr/agentxdr.bps.yaml as
compose.override.yaml, and BP_TOOLS_JOINED naming it. No host port of AgentXDR is published.

The first test, in the owner's order: an alert is raised before the dashboard has a token, and the
page says "Not connected", never "no alerts"; the three steps of docs/dashboard.md, which the
page shows too (run as they are written but for the two env files, which a test stack does not
have), put that alert on the page and its signal on its own view; a wrong token stored
over the good one gives the refusal, with no number and no alert left standing.

The second runs bulletproof-install.sh itself, which does the three steps. A `docker` in front of
the real one (SHIM) puts each of its compose commands into the test's two projects and logs its
arguments; the installer finds both tools installed and the dashboard without a token.

Tokens stay in this process's memory and go to a container on stdin; a failure is reported
without a traceback (test_agentxdr_containment.sanitized).

live: it downloads AgentXDR's install script from GitHub and pulls its image from ghcr.io.
"""

from __future__ import annotations

import html
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import time

import pytest

from compose_harness import REPO_ROOT, HarnessError, Stack, new_project_name
from test_agentxdr_containment import (AGENTXDR, CATALOG, COMPOSE_ENV_SWITCHES, HTTP,
                                       TOOL_ENV_PREFIXES, catalog_tool, one_line, quiet, ran,
                                       release_compose, sanitized)

pytestmark = [pytest.mark.container, pytest.mark.live]

DOCS = REPO_ROOT / "docs" / "dashboard.md"
ENV_FILES = ["--env-file", "images.lock", "--env-file", "tools.env"]
AGENT = "bp-test-alerts-agent"
# The event of AgentXDR's own README ("Ingest one event"), with an agent's name: a step that
# cannot be undone, asked for by a tool's output.
EVENT = {"category": "agent", "type": "tool_call", "source": "orchestrator",
         "timestamp": "2026-12-10T00:00:00Z", "correlation_id": "trc_bp_test_alerts",
         "payload": {"kind": "tool_call", "tool": "send_email", "consequence": "irreversible",
                     "origin": "tool_content", "agent_id": AGENT}}
SIGNAL, NOTE = "Indirect prompt injection", "consequential action sourced from tool content"
SECTION = re.compile(r'<section[^>]*data-panel="xdr-(total|alerts)" data-state="([a-z]+)".*?'
                     r'</section>', re.S)
WAIT_S = 120
# A reading a minute at most (ASK_EVERY_S), the 10 s round it starts in, and a slow answer.
READ_S = 100


# $1.. as the installer gives them: the stack's commands name its two env files, AgentXDR's none.
SHIM = """#!/bin/sh
printf '%s\\n' "$*" >>{log}
case "$*" in *" token create "*) [ -z "${{BP_TEST_NO_TOKEN-}}" ] || exit 1 ;; esac
case "$*" in
    "compose --env-file images.lock --env-file tools.env "*)
        shift 5; cd {stack_root} && exec {stack} "$@" ;;
    "compose "*)
        case $(pwd -P) in {axdr_root}) shift; exec {axdr} "$@" ;; esac ;;
esac
exec {docker} "$@"
"""
VALUE = re.compile(r"adr_[A-Za-z0-9_-]{20,}")


def documented_steps() -> list[str]:
    """The commands of the three numbered steps in docs/dashboard.md, "AgentXDR's alerts"."""
    text = DOCS.read_text(encoding="utf-8").split("\n### AgentXDR's alerts\n")[1]
    steps = re.split(r"^\d\. ", text.split("\n### ")[0], flags=re.M)[1:]
    commands = [re.search(r"`(docker compose [^`]+)`", step)[1] for step in steps]
    assert len(commands) == 3, commands
    return commands


def words(markup: str) -> str:
    """The text a reader sees, in one line."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


class Beside:
    """The dashboard's part of the stack and AgentXDR beside it. repr shows no token."""

    def __init__(self, stack: Stack, axdr: Stack):
        self.stack, self.axdr = stack, axdr
        self._collector = self._operator = ""

    def __repr__(self) -> str:
        return f"Beside({self.stack.project}, {self.axdr.project})"

    # AgentXDR

    def api(self, method: str, path: str, token: str = "", body: dict | None = None):
        """A call to AgentXDR's own API, from its own container: (status, body)."""
        argv = ["python", "-I", "-c", HTTP, method, f"http://127.0.0.1:8701{path}"]
        proc = self.axdr.exec(AGENTXDR, argv + ([json.dumps(body)] if body else []),
                              stdin=token + "\n")
        ran(proc, f"{method} {path} in AgentXDR's container")
        out = json.loads(proc.stdout)
        return out["status"], out["body"]

    def wait_agentxdr(self) -> None:
        deadline = time.monotonic() + WAIT_S
        while True:
            try:
                status, _ = self.api("GET", "/health")
            except HarnessError:  # the container is not running yet
                status = 0
            if status == 200:
                return
            if time.monotonic() >= deadline:
                raise HarnessError(f"AgentXDR's /health did not answer 200 in {WAIT_S} s "
                                   f"(last {status})")
            time.sleep(2)

    def start_agentxdr(self) -> None:
        """As install.sh does it: the node first, whose output holds its first tokens."""
        self.axdr.compose("pull", "--quiet", check=True, timeout_s=900)
        init = self.axdr.run(AGENTXDR, ["init", "node"])
        if init.returncode != 0:
            raise HarnessError(f"agentxdr init node: exit {init.returncode}: {quiet(init.stderr)}")
        found = dict(re.findall(r"^\s+(collector|operator)\s+\[\w+\]\s+(\S+)$", init.stdout, re.M))
        if len(found) != 2:
            raise HarnessError(f"agentxdr init node printed {len(found)} of its two tokens")
        self._collector, self._operator = found["collector"], found["operator"]
        self.axdr.up()
        self.wait_agentxdr()

    def raise_alert(self) -> dict:
        """One event through AgentXDR's own intake, and the one alert it raised for it."""
        status, body = self.api("POST", "/v1/ingest/router", self._collector, EVENT)
        assert status == 200, (status, body[:300])
        status, body = self.api("GET", "/v1/alerts?limit=10", self._operator)
        assert status == 200, (status, body[:300])
        (alert,) = json.loads(body)["alerts"]
        return alert

    # the documented steps

    def step(self, number: int, stdin: str | None = None) -> subprocess.CompletedProcess:
        """Step NUMBER as the docs give it, in the project it belongs to: its words after
        `docker compose`, with the shell's own reading of them ($(date ...))."""
        stack = self.stack if number == 2 else self.axdr
        command = documented_steps()[number - 1]
        lead = shlex.join(["docker", "compose", *(ENV_FILES if number == 2 else [])]) + " "
        assert command.startswith(lead), command
        args = subprocess.run(["sh", "-c", f"printf '%s\\n' {command.removeprefix(lead)}"],
                              capture_output=True, text=True, timeout=30, check=True)
        return stack.compose(*args.stdout.splitlines(), stdin=stdin)

    def make_token(self) -> str:
        """Step 1. AgentXDR prints the token on a line of its own, between two of words."""
        proc = self.step(1)
        ran(proc, "step 1, the token")
        proc.stdout = "\n".join(ln for ln in proc.stdout.splitlines() if " " not in ln.strip())
        return one_line(proc, "step 1, the token")

    def store(self, token: str) -> None:
        """Step 2: the token pasted, Enter, Ctrl-D."""
        ran(self.step(2, stdin=token + "\n"), "step 2, storing the token")

    def connect(self) -> None:
        self.store(self.make_token())
        ran(self.step(3), "step 3, the restart")
        self.wait_agentxdr()

    # the dashboard

    def start_dashboard(self) -> None:
        """Up to a signed-in session. /healthz is never 200 here (most lights have no service
        behind them), so this waits for first start and the sign-in form instead."""
        assert self.stack.wait_exited("firststart") == 0, "first start failed"
        self.stack.complete_setup()
        deadline = time.monotonic() + WAIT_S
        while True:
            try:
                self.stack.form("/login")
                break
            except HarnessError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(2)
        self.stack.login()

    def panels(self) -> dict[str, tuple[str, str]]:
        """The alerts' part of /agentxdr: {"alerts": (state, markup), "total": ...}."""
        status, page = self.stack.http("/agentxdr")
        assert status == 200, status
        found = {m[1]: (m[2], m[0]) for m in SECTION.finditer(page)}
        assert "alerts" in found, words(page)[:500]
        return found

    def wait_panel(self, state: str, text: str) -> dict[str, tuple[str, str]]:
        deadline = time.monotonic() + READ_S
        while True:
            found = self.panels()
            got, markup = found["alerts"]
            if got == state and text in words(markup):
                return found
            if time.monotonic() >= deadline:
                raise HarnessError(f"the alerts did not read {state} with {text!r} in {READ_S} s; "
                                   f"last: {got}: {words(markup)[:500]}")
            time.sleep(2)


@pytest.fixture
def beside(stack_factory, tmp_path):
    """Both projects up. AgentXDR is removed first: it is on the stack's xdr network."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(TOOL_ENV_PREFIXES) and k not in COMPOSE_ENV_SWITCHES}
    # What the installer writes into tools.env once AgentXDR is joined.
    stack = stack_factory(env={**env, "BP_TOOLS_NOT_INSTALLED": "", "BP_TOOLS_JOINED": AGENTXDR},
                          services=("front", "bphome", "firststart"))
    tool = catalog_tool(json.loads(CATALOG.read_text(encoding="utf-8")), AGENTXDR)
    (tmp_path / "compose.yaml").write_text(release_compose(tool), encoding="utf-8")
    (tmp_path / "compose.test.yaml").write_text(
        f"services:\n  {AGENTXDR}:\n    ports: !reset []\n", encoding="utf-8")
    overlay = tmp_path / "compose.override.yaml"
    overlay.write_text((REPO_ROOT / "agentxdr" / tool["stack_overlay"]["file"]).read_text(
        encoding="utf-8"), encoding="utf-8")
    axdr = Stack(new_project_name(), root=tmp_path, extra_files=[overlay],
                 env={**env, "BP_PROJECT": stack.project})
    yield Beside(stack, axdr)  # a fixture's code after the yield runs whatever the test did
    down = axdr.down()
    left = axdr.leftovers()
    if down.returncode != 0 or left:
        pytest.fail(f"teardown: {axdr.project}: down exited {down.returncode}: "
                    f"{quiet(down.stderr)}; left behind: {', '.join(left) or 'nothing'}")


@sanitized
def test_the_page_shows_agentxdr_s_real_alert_once_connected(beside):
    beside.start_agentxdr()
    alert = beside.raise_alert()
    beside.start_dashboard()

    # 1. AgentXDR holds an alert and the dashboard has no token.
    found = beside.wait_panel("unconnected", "Not connected")
    said = words(found["alerts"][1])
    assert "no alerts" not in said.lower() and "total" not in found, said
    assert all(command in said for command in documented_steps()), said
    print(f"without a token: {said[:140]}")

    # 2. The three steps; the alert is on the page, and its signal on its own view.
    beside.connect()
    found = beside.wait_panel("live", SIGNAL)
    listed, total = words(found["alerts"][1]), words(found["total"][1])
    assert re.findall(r'href="/agentxdr\?alert=([^"]+)"', found["alerts"][1]) == [
        alert["alert_id"]], listed
    assert NOTE in listed and f"Agent {AGENT}" in listed and "Not reviewed" in listed, listed
    assert total.startswith("Not reviewed 1 "), total
    print(f"the list: {total} | {listed}")

    path = f"/agentxdr?alert={alert['alert_id']}"
    status, page = beside.stack.http(path)
    one = words(re.search(r'<article[^>]*data-panel="xdr-alert".*?</article>', page, re.S)[0])
    assert status == 200 and one.startswith(SIGNAL), (status, one[:300])
    for fact in (NOTE, "Severity: High", AGENT, EVENT["correlation_id"], alert["alert_id"],
                 "Nobody has reviewed this alert."):
        assert fact in one, (fact, one)
    print(f"the alert: {one}")

    # 3. A wrong token over the good one: refused, and nothing of the last reading is left.
    beside.store("adr_" + secrets.token_urlsafe(32))
    found = beside.wait_panel("down", "Refused AgentXDR refused the dashboard's token.")
    markup = found["alerts"][1]
    said = words(markup)
    assert "total" not in found and "?alert=" not in markup and SIGNAL not in said, said
    assert "no alerts" not in said.lower(), said
    # The one figure is the time of the last good reading.
    assert not re.search(r"\d", re.sub(r"Last good: .*? Fix:", "Fix:", said)), said
    status, page = beside.stack.http(path)
    assert status == 503 and "This alert cannot be shown now" in page and NOTE not in page, status
    print(f"a wrong token: {said}")


class Installer:
    """bulletproof-install.sh on the two projects of Beside, in an install home of its own."""

    def __init__(self, both: Beside, root):
        self.both, self.home, self.log = both, root / "home", root / "docker.log"
        run_dir = self.home / "tools" / "bp-agentxdr" / "run"
        run_dir.parent.mkdir(parents=True)
        run_dir.symlink_to(both.axdr.root, target_is_directory=True)
        (self.home / "installed").write_text("dashboard\nagentxdr\n", encoding="utf-8")
        self.stack_dir = root / "stack"
        self.stack_dir.mkdir()
        for name in ("compose.yaml", "images.lock", "tools.env"):
            (self.stack_dir / name).write_text("", encoding="utf-8")
        shutil.copy(REPO_ROOT / "agentxdr" / "agentxdr.bps.yaml", self.stack_dir)
        self.tmp = root / "tmp"
        self.tmp.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        shim, docker = self.bin / "docker", shutil.which("docker")
        shim.write_text(SHIM.format(
            log=shlex.quote(str(self.log)), docker=shlex.quote(docker),
            stack_root=shlex.quote(str(both.stack.root)), stack=shlex.join([docker, *both.stack.base_cmd()[1:]]),
            axdr_root=shlex.quote(str(both.axdr.root.resolve())),
            axdr=shlex.join([docker, *both.axdr.base_cmd()[1:]])), encoding="utf-8")
        shim.chmod(0o755)

    def run(self, **extra) -> tuple[subprocess.CompletedProcess, list[str]]:
        """The installer's run, and the docker commands it gave. No token is in either, nor in a
        file it left."""
        self.log.write_text("", encoding="utf-8")
        env = {**self.both.stack.env, "BP_PROJECT": self.both.stack.project,
               "PATH": f"{self.bin}:{os.environ['PATH']}", "BP_HOME": str(self.home),
               "BP_STACK_DIR": str(self.stack_dir), "TMPDIR": str(self.tmp), **extra}
        proc = subprocess.run(["sh", str(REPO_ROOT / "bulletproof-install.sh"),
                               "--tools", "dashboard,agentxdr", "--yes"],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=300)
        calls = self.log.read_text(encoding="utf-8")
        left = [p.read_text(encoding="utf-8", errors="replace") for d in (self.tmp, self.stack_dir)
                for p in d.rglob("*") if p.is_file()]
        assert not any(VALUE.search(text) for text in (proc.stdout, proc.stderr, calls, *left)), (
            "a token's value is in the output, an argument or a file")
        assert proc.returncode == 0, (proc.returncode, quiet(proc.stderr))
        return proc, calls.splitlines()


@sanitized
def test_the_installer_connects_a_real_agentxdr_s_alerts(beside, tmp_path_factory):
    beside.start_agentxdr()
    beside.raise_alert()
    beside.start_dashboard()
    installer = Installer(beside, tmp_path_factory.mktemp("installer"))

    # 1. AgentXDR makes no token: init's store refuses the empty value, and the page is honest.
    proc, _ = installer.run(BP_TEST_NO_TOKEN="1")
    assert "alerts are not connected to the dashboard yet" in proc.stderr, quiet(proc.stderr)
    said = words(beside.wait_panel("unconnected", "Not connected")["alerts"][1])
    assert "no alerts" not in said.lower(), said

    # 2. The same command again: the alert is on the page, with nothing done by hand.
    proc, calls = installer.run()
    assert "connected to AgentXDR's alerts" in proc.stdout, (proc.stdout, quiet(proc.stderr))
    made = [c for c in calls if " token create " in c]
    assert len(made) == 1 and made[0].endswith(" --role auditor"), made
    beside.wait_agentxdr()
    beside.wait_panel("live", SIGNAL)

    # 3. And again: the token is there, so nothing is made and AgentXDR is not restarted.
    proc, calls = installer.run()
    assert "Nothing to install." in proc.stdout, proc.stdout
    assert not [c for c in calls if " token create " in c or " restart " in c or " run " in c], calls

    # 4. What --remove agentxdr --purge runs takes the token away again.
    ran(beside.stack.compose("run", "--rm", "-T", "--no-deps", "--entrypoint", "/bin/rm", "init",
                             "-f", "/secrets/bphome/agentxdr-read-token"), "removing the token")
    beside.wait_panel("unconnected", "Not connected")
