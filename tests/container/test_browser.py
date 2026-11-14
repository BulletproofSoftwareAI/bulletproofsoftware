"""Task 1.7 S3 (plan Revision 6, calls 12, 13, 21, 22): the real page in a real browser.

Chromium from the pinned Playwright image runs in a throwaway container on the stack's edge
network and opens http://front:8080 (a container cannot reach the host's loopback port). The
container is a test tool, not part of the stack: read-only root, no capabilities, its own
non-root user, removed afterwards, and named after the stack so the leftover check sees it.
The locked wheels (tests/requirements-browser.txt) are installed into its /tmp with
--require-hashes.

Checked on every page of the home app:
  - test_no_outside_requests: every request the browser makes goes to the front door;
  - the strict content security policy is on every page, and no violation is reported;
  - every light shows its word next to its colour, at 1440 px and at 400 px;
  - nothing scrolls sideways at 400 px;
  - the theme switch keeps the choice across a reload (localStorage, no cookie) and the
    page follows the system setting until a choice is made;
  - the self-hosted fonts load; keyboard focus is visible.
"""

from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT, HarnessError

pytestmark = pytest.mark.container

# mcr.microsoft.com/playwright/python:v1.64.1-noble, pushed 2026-10-22 (the cooldown: 14 days
# before 2026-11-14 is 2026-10-31), pinned by its manifest-list digest.
PLAYWRIGHT_IMAGE = "mcr.microsoft.com/playwright/python:v1.64.1-noble@sha256:330d401ae23c905896a0c26c66c36fc971b621519e7b11b435a8328d7bf6e031"
BASE = "http://front:8080"
CSP = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
WORDS = {"green": "Healthy", "amber": "Degraded", "red": "Down", "checking": "Checking",
         "stale": "Stale"}
LIGHT_PAPER = "rgb(248, 250, 252)"
DARK_PAPER = "rgb(10, 18, 32)"
PROBE = Path(__file__).with_name("browser_probe.py")
REQUIREMENTS = REPO_ROOT / "tests" / "requirements-browser.txt"


def page_paths() -> list[str]:
    text = (REPO_ROOT / "images" / "front" / "rootfs" / "etc" / "caddy" / "Caddyfile").read_text()
    paths = re.search(r"^\s*@home path (.+)$", text, re.M).group(1).split()
    return [p for p in paths if not p.endswith("*") and not p.startswith("/healthz")]


def inputs() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path, name in ((PROBE, "browser_probe.py"), (REQUIREMENTS, "requirements-browser.txt")):
            data = path.read_bytes()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def run_browser(stack, mode: str, arg, timeout_s: float = 900) -> dict:
    """Run browser_probe.py MODE in a Playwright container on the stack's edge network."""
    network = f"{stack.project}_edge"
    script = ("set -eu; mkdir /tmp/in; tar -x -C /tmp/in; "
              "python3 -I -m pip install --quiet --no-cache-dir --disable-pip-version-check "
              "--require-hashes --only-binary=:all: --no-deps --target /tmp/pw "
              "-r /tmp/in/requirements-browser.txt >&2; "
              'exec python3 -I /tmp/in/browser_probe.py "$0" "$1" "$2"')
    cmd = ["docker", "run", "--rm", "-i", "--pull", "never", "--name", f"{stack.project}-browser",
           "--network", network, "--read-only", "--tmpfs", "/tmp:exec,size=1g",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", "pwuser",
           "-e", "HOME=/tmp", PLAYWRIGHT_IMAGE, "sh", "-c", script, mode, BASE, json.dumps(arg)]
    proc = subprocess.run(cmd, input=inputs(), capture_output=True, timeout=timeout_s)
    if proc.returncode != 0:
        raise HarnessError(f"the browser container exited {proc.returncode}:\n"
                           f"{proc.stderr.decode('utf-8', 'replace')[-3000:]}")
    return json.loads(proc.stdout)


def wait_lights_settled(stack, timeout_s: float = 90) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        status, body = stack.http("/healthz")
        if status == 200:
            return
        if time.monotonic() >= deadline:
            raise HarnessError(f"/healthz not 200 within {timeout_s}s: {body[:300]}")
        time.sleep(1)


def test_the_page_in_a_browser(stack):
    stack.wait_healthy()
    wait_lights_settled(stack)
    paths = page_paths()
    assert {"/", "/system", "/memory", "/terminal"} <= set(paths)
    out = run_browser(stack, "check", paths)

    # test_no_outside_requests: all of them to the front door, and there were some.
    assert out["requests"], "the browser recorded no request"
    outside = sorted({u for u in out["requests"] if not u.startswith(BASE + "/")})
    assert not outside, f"requests outside the front door: {outside}"
    assert {f"{BASE}/static/bphome.css", f"{BASE}/static/theme.js"} <= set(out["requests"])

    for path in paths:
        assert out["status"][path] == 200, (path, out["status"][path])
        assert out["csp"][path] == CSP, (path, out["csp"][path])
    assert out["violations"] == [], out["violations"]
    problems = [m for m in out["console"] if m[0] in ("error", "warning", "pageerror")]
    assert problems == [], problems

    for key, lights in out["words"].items():
        if not (key.startswith("/system") or key.startswith("/ ") or key == "/"):
            assert lights == [], key
            continue
        assert len(lights) == 6, (key, lights)
        for name, state, word, visible in lights:
            assert word == WORDS[state] and visible, (key, name, state, word, visible)

    for path, (doc_width, body_width, inner) in out["scroll"].items():
        assert inner == 400 and doc_width <= 400 and body_width <= 400, (path, doc_width, body_width)

    assert {"IBM Plex Sans 400", "IBM Plex Sans 600", "IBM Plex Sans Condensed 600"} <= \
        set(out["fonts"]), out["fonts"]

    assert out["focus"]["first"] == "skip", out["focus"]
    tag, href, style, width = out["focus"]["nav"]
    assert tag == "A" and href.startswith("/") and style == "solid" and width == "2px", out["focus"]

    theme = out["theme"]
    assert theme["light_system"] == LIGHT_PAPER and theme["button_before"] == "Dark theme", theme
    assert theme["after_click"] == ["dark", "dark", DARK_PAPER, "Light theme"], theme
    assert theme["after_reload"] == ["dark", DARK_PAPER, "Light theme"], theme
    assert theme["back_to_light"] == ["light", LIGHT_PAPER], theme
    assert theme["dark_system"] == [DARK_PAPER, "Light theme"], theme
    assert out["cookies"] == [], out["cookies"]


def test_no_outside_requests(stack):
    """Plan Revision 6, call 12, on its own: load every page (and the theme switch) and
    record each request the browser makes; every one goes to the front door's origin."""
    stack.wait_healthy()
    out = run_browser(stack, "shots", [[f"p{i}", p, 1440, "light"] for i, p in
                                       enumerate(page_paths())])
    assert len(out["shots"]) == len(page_paths())
    for png in out["shots"].values():
        assert base64.b64decode(png)[:8] == b"\x89PNG\r\n\x1a\n"
    assert out["requests"]
    assert [u for u in out["requests"] if not u.startswith(BASE + "/")] == []
