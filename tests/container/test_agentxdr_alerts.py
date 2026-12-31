"""AgentXDR's alerts on the dashboard, from a real AgentXDR (docs/dashboard.md, "AgentXDR's
alerts"; home/bphome/agentxdr_alerts.py).

The smallest part of the stack that serves the dashboard (front, the home app, first start and
the two stores it needs) with the AgentXDR release the catalog pins beside it, joined as the
installer does it: AgentXDR's own compose.yaml with agentxdr/agentxdr.bps.yaml as
compose.override.yaml, and BP_TOOLS_JOINED naming it. No host port of AgentXDR is published.

One test, in the owner's order: an alert is raised before the dashboard has a token, and the
page says "Not connected", never "no alerts"; the three steps of docs/dashboard.md, which the
page shows too (run as they are written but for the two env files, which a test stack does not
have), put that alert on the page and its signal on its own view; a wrong token stored
over the good one gives the refusal, with no number and no alert left standing.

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
