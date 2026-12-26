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
  - the self-hosted fonts load; keyboard focus is visible;
  - a paste on the Terminal page reaches the shell bracketed, its own markers stripped;
  - the PRD and design editors save once however often Save is pressed, and keep the typed
    text.

Every probe (check, shots, setup, prd) runs Chromium judging the front door's origin as a browser
judges http://localhost:<port>, the one supported address (README.md:27;
browser_probe.launch), and check proves it took (window.isSecureContext).
"""

from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT, HarnessError, healthz_problem

pytestmark = pytest.mark.container

# mcr.microsoft.com/playwright/python:v1.64.1-noble, pushed 2026-10-22 (the cooldown: 14 days
# before 2026-11-14 is 2026-10-31), pinned by its manifest-list digest.
PLAYWRIGHT_IMAGE = "mcr.microsoft.com/playwright/python:v1.64.1-noble@sha256:330d401ae23c905896a0c26c66c36fc971b621519e7b11b435a8328d7bf6e031"
BASE = "http://front:8080"
CSP = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
# M4 slice S9: the Terminal page's own policy; since the owner's ruling W2, CSP plus script-src
# 'self' 'wasm-unsafe-eval' for ghostty-web's WebAssembly (docs/base-images.md, "The Terminal
# page's policy"). This test is what measures that ghostty-web needs no inline style.
TERMINAL_CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; frame-ancestors 'self'; "
                "base-uri 'none'; form-action 'self'")
WORDS = {"green": "Healthy", "amber": "Degraded", "red": "Down", "checking": "Checking",
         "stale": "Stale", "absent": "Not installed"}
LIGHT_PAPER = "rgb(248, 250, 252)"
DARK_PAPER = "rgb(10, 18, 32)"
PROBE = Path(__file__).with_name("browser_probe.py")
REQUIREMENTS = REPO_ROOT / "tests" / "requirements-browser.txt"


def light_names() -> list[str]:
    """The lights home/bphome/lights.py defines, in page order (tests/unit/test_bphome.py
    ties them to compose.yaml)."""
    sys.path.insert(0, str(REPO_ROOT / "home"))
    try:
        from bphome.lights import LIGHTS
    finally:
        sys.path.remove(str(REPO_ROOT / "home"))
    return [spec.name for spec in LIGHTS]


LIGHT_NAMES = light_names()


def page_paths() -> list[str]:
    text = (REPO_ROOT / "images" / "front" / "rootfs" / "etc" / "caddy" / "Caddyfile").read_text()
    paths = re.search(r"^\s*@home path (.+)$", text, re.M).group(1).split()
    return [p for p in paths if not p.endswith("*") and not p.startswith("/healthz")]


def inputs(session: str | None = None, setup_password: str | None = None) -> bytes:
    """The files streamed into the browser container. Task 3.2: the stack's session cookie
    goes in as a file beside the probe (session.json), never as an argument: an argv is
    readable by every process of the host. Task 3.3: so does the password the probe types
    into the setup form."""
    files = [(name, path.read_bytes()) for path, name in (
        (PROBE, "browser_probe.py"), (REQUIREMENTS, "requirements-browser.txt"))]
    files.append(("session.json", json.dumps({"bp_session": session,
                                              "setup_password": setup_password}).encode()))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def run_browser(stack, mode: str, arg, timeout_s: float = 900,
                setup_password: str | None = None) -> dict:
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
    proc = subprocess.run(cmd, input=inputs(stack.session, setup_password),
                          capture_output=True, timeout=timeout_s)
    if proc.returncode != 0:
        raise HarnessError(f"the browser container exited {proc.returncode}:\n"
                           f"{proc.stderr.decode('utf-8', 'replace')[-3000:]}")
    return json.loads(proc.stdout)


def wait_lights_settled(stack, timeout_s: float = 90) -> None:
    """Until /healthz is a whole test stack's answer (M4 slice S9: every light green but the
    terminal's, amber by design without Claude Code; compose_harness.healthz_problem)."""
    deadline = time.monotonic() + timeout_s
    config = stack.config()
    while True:
        status, body = stack.http("/healthz")
        if healthz_problem(config, status, body) is None:
            return
        if time.monotonic() >= deadline:
            raise HarnessError(f"/healthz not settled within {timeout_s}s: {body[:300]}")
        time.sleep(1)


LONG_NAME = "a-project-name-with-no-space-to-break-at-" * 7


def seed_long_run(stack) -> None:
    """A run whose name, milestones and gates are as long as the exporter lets them be
    (300 characters, 24 milestones, 24 gates with the longest status word, 64 characters),
    for the 400 px check (Task 1.8). Free-text values are left out of the gates."""
    status = "pass-" + "x" * 59
    doc = {"project_name": LONG_NAME, "current_phase": 12,
           "phases_planned": [{"number": i, "name": LONG_NAME} for i in range(30)],
           "current_step": {"number": 3, "name": LONG_NAME, "status": "in_progress"},
           "completed_tasks": ["t"] * 250, "blocked_tasks": [], "failed_tasks": [],
           "verification_status": {**{f"t{i}": LONG_NAME for i in range(5)},
                                   **{f"{i}-{LONG_NAME}": status for i in range(30)}}}
    code = ("import json, os, sys; os.makedirs('/work/long', exist_ok=True); "
            "open('/work/long/conductor-state.json', 'w').write(sys.stdin.read())")
    stack.seed_work(f"exec python3 -I -c \"{code}\"", json.dumps(doc).encode())


def wait_band_run(stack, timeout_s: float = 60) -> None:
    deadline = time.monotonic() + timeout_s
    while 'data-panel="project" data-state="run"' not in stack.http("/")[1]:
        if time.monotonic() >= deadline:
            raise HarnessError(f"the band shows no run within {timeout_s}s")
        time.sleep(2)


def test_the_page_in_a_browser(stack):
    stack.wait_healthy()
    seed_long_run(stack)
    wait_lights_settled(stack)
    wait_band_run(stack)
    paths = page_paths()
    assert {"/", "/system", "/memory", "/terminal"} <= set(paths)
    out = run_browser(stack, "check", paths)
    # The probe's browser judges the front door's origin as http://localhost:<port> is judged
    # (browser_probe.launch; README.md:27): a secure context, or the flag did not take.
    assert out["secure"] is True, out["secure"]

    # test_no_outside_requests: all of them to the front door, and there were some.
    assert out["requests"], "the browser recorded no request"
    outside = sorted({u for u in out["requests"] if not u.startswith(BASE + "/")})
    assert not outside, f"requests outside the front door: {outside}"
    assert {f"{BASE}/static/bphome.css", f"{BASE}/static/theme.js"} <= set(out["requests"])

    for path in paths:
        assert out["status"][path] == 200, (path, out["status"][path])
        want = TERMINAL_CSP if path == "/terminal" else CSP
        assert out["csp"][path] == want, (path, out["csp"][path])
    assert out["violations"] == [], out["violations"]
    problems = [m for m in out["console"] if m[0] in ("error", "warning", "pageerror")]
    assert problems == [], problems
    # The Terminal page's screen started (the owner's ruling W2): the browser fetched
    # ghostty-web's module and its WebAssembly from this origin, ghostty-web drew a canvas with
    # a box inside #terminal-screen, and the closed line is not the engine's failure line.
    assert {f"{BASE}/static/ghostty/ghostty-web.js",
            f"{BASE}/static/ghostty/ghostty-vt.wasm"} <= set(out["requests"]), out["requests"]
    screen = out["terminal"]
    assert screen and any(w > 0 and h > 0 for w, h in screen["canvases"]), screen
    assert "could not start" not in screen["closed"][1], screen
    # The closed line is hidden: the socket did not close at once (no shell, or a refused one).
    assert screen["closed"][0] is True, screen
    check_paste(stack, out["paste"])
    check_use(out["use"])

    for key, lights in out["words"].items():
        if not (key.startswith("/system") or key.startswith("/ ") or key == "/"):
            assert lights == [], key
            continue
        # Every light the home app defines, in its order (plan Revision 8: one per
        # long-running container, plus first-start), so a new light needs no edit here.
        assert [light[0] for light in lights] == LIGHT_NAMES, (key, lights)
        for name, state, word, visible in lights:
            assert word == WORDS[state] and visible, (key, name, state, word, visible)

    for path, (doc_width, body_width, inner) in out["scroll"].items():
        assert inner == 400 and doc_width <= 400 and body_width <= 400, (path, doc_width, body_width)
    # The band with a 300-character unbroken name, 24 milestones and 24 gates (Task 1.8).
    band = out["band"]
    assert band["state"] == "run", band
    for part in ("band", "main", "title"):
        scroll, client = band[part]
        assert scroll <= client, (part, band)
    assert band["right"] <= band["inner"] == 400, band
    assert band["stamps"] == 24, band

    check_nav_cue(out["nav"])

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
    # The theme is never a cookie: the only ones are the session the test brought (Task 3.2)
    # and, since W12, bpcd's own session, set when the framed portal loads (path /compliance/,
    # SameSite Strict); no script of the page can read either.
    cookies = {c["name"]: c for c in out["cookies"]}
    assert sorted((n, c["httpOnly"]) for n, c in cookies.items()) == [
        ("bp_session", True), ("bpc_session", True)], sorted(cookies)
    got = (cookies["bpc_session"]["path"], cookies["bpc_session"]["sameSite"])
    assert got == ("/compliance/", "Strict"), got  # never the value


# What each of browser_probe.py's PASTES must reach the shell as: bracketed by term.paste
# (ghostty-web 0.4.0's own paste listener would send the text raw, ghostty-web.js:963), lines
# ending in CR, and the second text's ESC [201~ stripped, the one split around it included.
PASTED = [("/tmp/bp-paste0.bin", "one\ntwo\nthree", "first", "DIV",
           b"\x1b[200~one\rtwo\rthree\x1b[201~"),
          ("/tmp/bp-paste.bin", "one\ntwo\nthree", "click", "DIV",
           b"\x1b[200~one\rtwo\rthree\x1b[201~"),
          ("/tmp/bp-paste2.bin", "x\x1b[20\x1b[201~1~y", "textarea", "TEXTAREA",
           b"\x1b[200~xy\x1b[201~")]
READ_HEX = "import sys; print(open(sys.argv[1], 'rb').read().hex())"


def check_use(use) -> None:
    """The Terminal page's selection and size: a drag marks the text and typing ends the mark;
    the screen is as tall after narrow and wide again as before, and after a quick change of
    width it has the size a page loaded at that width has."""
    assert use is not None, "the probe did not use the screen (it did not draw)"
    before, dragged, typed = use["marked"]
    assert dragged > before + 100 and typed <= before + 10, use
    first, again, stepped, fresh = use["boxes"]
    assert again == first and stepped == fresh, use


def check_paste(stack, paste) -> None:
    """The Terminal page's paste, through the real page, Caddy and ttyd to the shell: the probe
    pasted on the screen element before any click, again after a click on the canvas (which
    leaves the focus there), and once on the hidden textarea, each into a raw python3 read with a deadline at the prompt with mode 2004 on; the file it wrote in the workspace container holds every byte that arrived, so a
    second, raw copy or a byte after the closing bracket fails the comparison. Read as
    hex: exec hands back text, which would turn a CR into a newline."""
    assert paste is not None, "the probe did not paste (the screen did not draw)"
    assert [p[:3] for p in paste] == [[file, text, where] for file, text, where, _, _
                                      in PASTED], paste
    # The first two went to the screen element (term.focus(), then a click: ghostty-web's raw
    # path before the shim, where a desktop paste lands), the last to the hidden textarea.
    assert [p[3] for p in paste] == [tag for _, _, _, tag, _ in PASTED], paste
    for file, _, _, _, want in PASTED:
        proc = stack.exec("workspace", ["python3", "-I", "-c", READ_HEX, file], user="7400")
        assert proc.returncode == 0, (file, proc.stderr)
        assert bytes.fromhex(proc.stdout.strip()) == want, (file, proc.stdout)


def inside(box, bar, start: float, end: float) -> bool:
    """box (left, right, top, bottom) lies in bar, clear of a fade of width start on the
    left and end on the right."""
    return (box[0] >= bar[0] + start - 0.5 and box[1] <= bar[1] - end + 0.5
            and box[2] >= bar[2] - 0.5 and box[3] <= bar[3] + 0.5)


def check_nav_cue(nav: dict) -> None:
    """The navigation's cue (owner's ruling 2026-11-15, with Task 1.8). At 1440 px nothing
    is hidden and nothing is marked. At 400 px, in both themes: the edge where entries are
    hidden fades; Tab reaches every entry in order, each fully visible with its outline,
    clear of any fade; the last one (System) ends the scroll, so only the start fades; the
    page itself never scrolls sideways; and a page whose own entry is hidden at first
    (/system) loads with it in view."""
    desktop = nav["desktop"]
    assert not desktop["hidden"] and desktop["more"] == "" and desktop["mask"] == "none", desktop
    for scheme in ("light", "dark"):
        walk = nav[scheme]
        before = walk["before"]
        assert before["hidden"] and before["more"] == "end", (scheme, before)
        assert before["mask"].startswith("linear-gradient(to right") and before["fade"] >= 16, \
            (scheme, before)
        steps = walk["steps"]
        assert [s["text"] for s in steps] == before["labels"], (scheme, steps)
        assert before["labels"][-1] == "System", before["labels"]
        for step in steps:
            bar = step["nav"]
            start = bar["fade"] if "start" in bar["more"].split() else 0
            end = bar["fade"] if "end" in bar["more"].split() else 0
            assert step["outline"] == ["solid", "2px"], (scheme, step)
            assert inside(step["box"], bar["box"], start, end), (scheme, step)
        last = steps[-1]["nav"]
        assert last["more"] == "start" and last["mask"].startswith("linear-gradient(to left"), \
            (scheme, last)
        here = walk["current"]
        bar = here["nav"]
        assert here["text"] == "System" and bar["more"] == "start", (scheme, here)
        assert inside(here["box"], bar["box"], bar["fade"], 0), (scheme, here)
        doc_width, body_width, inner, scroll_x = walk["sideways"]
        assert inner == 400 and doc_width <= 400 and body_width <= 400 and scroll_x == 0, \
            (scheme, walk["sideways"])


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


def check_prd(out: dict, home: str = "/prd") -> None:
    """Each save made one document and led to it, and no way of saving lost the typed text."""
    for name in ("double", "slow", "up"):
        assert out[name]["path"].startswith(f"{home}?id=") and out[name]["documents"] == 1, \
            (name, out)
    assert out["down"] == {"path": f"{home}?new=import", "text": "# Shop\n\nLONG WORK\n",
                           "documents": 0}, out
    # After Back the editor is asked for again, or is the old one: then the save is refused as one
    # over a newer version, and the text is there.
    if out["back"]["path"] == f"{home}/save":
        assert out["back"]["text"] == "# Shop\n\nLONG WORK\nMORE\nAFTER BACK\n", out
    else:
        assert out["back"]["path"] == out["up"]["path"], out
    prd = ["prd"] if home == "/design" else []
    assert out["locked"] == ["title", "folder", *prd, "note", "text"], out
    for name, said in (("large", "256 KiB"), ("lines", "10,000 lines")):
        assert out[name]["path"] == f"{home}?new=import" and out[name]["kept"], out
        assert said in out[name]["said"], out
    assert out["warned"] == ["title", "folder", "note", "text"], out


def test_a_prd_or_design_is_saved_once_and_its_text_is_never_lost(stack):
    stack.wait_healthy()
    check_prd(run_browser(stack, "prd", f"Browser {time.time_ns()}"))
    check_prd(run_browser(stack, "design", f"Browser {time.time_ns()}"), "/design")


def test_qr_rendered_locally(stack_factory):
    """Milestone 3 spec 2.5 and S4: step 2 of the setup form in a real browser. The QR code
    is an inline <svg> with a real box, the page loads nothing from anywhere but the front
    door's origin (no request leaves the stack to draw the code), the content security
    policy is not violated, and at 400 px nothing scrolls sideways."""
    import secrets

    from compose_harness import OLLAMA_STUB_FILE, OLLAMA_STUB_URL

    stack = stack_factory(extra_files=[OLLAMA_STUB_FILE])
    stack.wait_healthy(setup=False)
    out = run_browser(stack, "setup", {"ollama": OLLAMA_STUB_URL},
                      setup_password=secrets.token_urlsafe(18))
    assert out["status"] == 200, out
    qr = out["qr"]
    assert qr["step"] == "code" and qr["h1"] == "Scan this code with your authenticator app"
    assert len(qr["codes"]) == 1 and qr["paths"] == [2] and qr["key"] == 32, qr
    width, height = qr["codes"][0]
    assert width == height and width >= 150, qr["codes"]
    assert qr["loaded"] == 0
    assert out["requests"] and [u for u in out["requests"] if not u.startswith(BASE + "/")] == []
    assert out["violations"] == [], out["violations"]
    assert [m for m in out["console"] if m[0] in ("error", "pageerror")] == [], out["console"]
    document, body, inner, scroll_x = out["scroll"]
    assert document <= inner and body <= inner and scroll_x == 0, out["scroll"]
    narrow = out["qr_narrow"][0]
    assert narrow[0] == narrow[1] and 150 <= narrow[0] <= 400, narrow
    # Nothing was set up by looking: the stack still has no admin.
    assert stack.fetch("GET", "/", session=False)[0] == 302

