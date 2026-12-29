"""browser_probe.py: drives Chromium inside the pinned Playwright container (plan Revision 6, call 12).

tests/container/test_browser.py streams this file and tests/requirements-browser.txt into a
container of the Playwright image on the stack's edge network, installs the locked wheels into
/tmp/pw and runs:
  python3 -I browser_probe.py check BASE PATHS_JSON
  python3 -I browser_probe.py shots BASE SHOTS_JSON
  python3 -I browser_probe.py setup BASE SETUP_JSON
  python3 -I browser_probe.py prd|design BASE TITLE_JSON
Task 3.2: every page needs a session, so the test also streams session.json, the stack's
session cookie; it is read from that file, never from an argument.
It prints one JSON object on stdout (screenshots as base64 PNG) and asserts nothing itself:
the test decides. Every request the browser makes is recorded, so the test can check that all
of them go to the front door.
"""

from __future__ import annotations

import base64
import json
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, "/tmp/pw")

from playwright.sync_api import sync_playwright  # noqa: E402

# Recorded in the page's own world before any of its scripts run (an init script is added by
# the browser, not by the page, so the page's content security policy does not apply to it).
VIOLATIONS = ("window.__bpViolations = [];"
              "document.addEventListener('securitypolicyviolation', function (e) {"
              "  window.__bpViolations.push(e.violatedDirective + ' ' + e.blockedURI); });")
WORDS = ("els => els.map(e => { const w = e.querySelector('.word');"
         " const r = w.getBoundingClientRect(); const cs = getComputedStyle(w);"
         " return [e.dataset.light, e.dataset.state, w.textContent,"
         " r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'"
         " && parseFloat(cs.opacity) > 0]; })")
# The Services page folds what is healthy and what is not installed.
UNFOLD = "document.querySelectorAll('details.fold').forEach(d => { d.open = true; })"
BACKGROUND = "getComputedStyle(document.body).backgroundColor"
# The band's state and, for the band, its heading and its main column: [scrollWidth,
# clientWidth] each, and the band's right edge against the viewport.
BAND = ("(() => { const b = document.querySelector('[data-panel=project]');"
        " const m = b.querySelector('.band-main'); const h = b.querySelector('h2');"
        " return {state: b.dataset.state, band: [b.scrollWidth, b.clientWidth],"
        " main: [m.scrollWidth, m.clientWidth], title: [h.scrollWidth, h.clientWidth],"
        " right: b.getBoundingClientRect().right, inner: innerWidth,"
        " stamps: b.querySelectorAll('.stamp').length}; })()")
# The menu, and a tool's tabs: whether it is drawn, which side is marked as hiding entries,
# whether entries overflow, its box and its entries.
NAV = ("(() => { const n = document.querySelector('nav.nav'); const cs = getComputedStyle(n);"
       " const r = n.getBoundingClientRect();"
       " return {more: n.dataset.more || '', shown: cs.display !== 'none',"
       " hidden: n.scrollWidth > n.clientWidth + 1, box: [r.left, r.right, r.top, r.bottom],"
       " labels: [...n.querySelectorAll('a')].map(a => a.textContent.trim())}; })()")
TABS = NAV.replace("nav.nav", "nav.tabs")
# The focused element, its box (the outline included) and its outline.
FOCUSED = ("(() => { const e = document.activeElement; const cs = getComputedStyle(e);"
           " const r = e.getBoundingClientRect();"
           " const ring = parseFloat(cs.outlineWidth) + parseFloat(cs.outlineOffset);"
           " return {text: e.textContent.trim(), in_nav: !!e.closest('nav.tabs'),"
           " box: [r.left - ring, r.right + ring, r.top - ring, r.bottom + ring],"
           " outline: [cs.outlineStyle, cs.outlineWidth]}; })()")
# The current page's tab and its box.
CURRENT = ("(() => { const e = document.querySelector('nav.tabs [aria-current=page]');"
           " const r = e.getBoundingClientRect();"
           " return {text: e.textContent.trim(), box: [r.left, r.right, r.top, r.bottom]}; })()")
SIDEWAYS = "[document.documentElement.scrollWidth, document.body.scrollWidth, innerWidth, scrollX]"
# The Terminal page's screen (the owner's ruling W2): ghostty-web draws on a canvas it adds to
# #terminal-screen. TERMINAL_DRAWN waits for one with a box; TERMINAL_SCREEN records every
# canvas's box there and the closed line, whose text says when the engine did not start.
TERMINAL_DRAWN = ("() => [...document.querySelectorAll('#terminal-screen canvas')]"
                  ".some(c => { const r = c.getBoundingClientRect();"
                  " return r.width > 0 && r.height > 0; })")
TERMINAL_SCREEN = ("(() => { const c = document.getElementById('terminal-closed');"
                   " return {canvases: [...document.querySelectorAll('#terminal-screen canvas')]"
                   ".map(e => { const r = e.getBoundingClientRect();"
                   " return [Math.round(r.width), Math.round(r.height)]; }),"
                   " closed: c ? [c.hidden, c.textContent.trim()] : null}; })()")
# The Terminal page's paste: ghostty-web 0.4.0's own paste listeners send the text raw (on the
# screen element) or bracket it without removing markers (on its hidden textarea), and
# terminal.js's shim sends it through term.paste, which brackets it when mode 2004 is on. Each
# entry: [file, text, where]. At the shell's prompt the probe types PASTE_COMMAND, which reads
# the tty raw for PASTE_READ_S seconds with python3 (select and os.read: bash's read -N would
# turn ICRNL back on for the read and hand back LF for CR) and writes every byte that arrived
# to the file, then pastes the text; the test reads the file from the workspace container and
# compares it whole, so a second, raw copy or anything after the closing bracket fails it. The
# command turns DEC mode 2004 on itself, before the read: bash turns it off when it runs a
# command. Where each paste lands: "first", before any click, on the screen element that
# term.focus() focused (the path that sent pastes raw before the shim); "click", after a click
# on the canvas, which leaves the focus on the screen element too (ghostty-web.js 2335 focuses
# the textarea, then the selection manager's mousedown, 1915, focuses the canvas's parent;
# measured in the W2 trial run, 2026-11-21); "textarea", on ghostty-web's hidden textarea,
# focused just before the paste as its canvas touchend does (2337), the path where its own
# listener (2368) would bracket without removing markers. The last text holds ESC [201~ split
# around another, so one pass of removal would leave one: it must arrive stripped.
PASTE_READ_S = 4
PASTES = [["/tmp/bp-paste0.bin", "one\ntwo\nthree", "first"],
          ["/tmp/bp-paste.bin", "one\ntwo\nthree", "click"],
          ["/tmp/bp-paste2.bin", "x\x1b[20\x1b[201~1~y", "textarea"]]
FOCUS_TEXTAREA = "document.querySelector('#terminal-screen textarea').focus()"
PASTE_READER = ("import os,select,sys,time;e=time.monotonic()+" + str(PASTE_READ_S) + ";b=b\"\";"
                "exec(\"while select.select([0],[],[],max(0,e-time.monotonic()))[0]:"
                "\\n d=os.read(0,4096)\\n if not d:break\\n b+=d\");"
                "open(sys.argv[1],\"wb\").write(b)")
PASTE_COMMAND = ("printf '\\033[?2004h'; stty raw -echo; python3 -I -c '" + PASTE_READER
                 + "' {file}; stty sane; printf '\\033[?2004l'")
# A synthetic paste on the focused element, else the screen; returns the tag it went to. Chromium takes clipboardData in the
# ClipboardEvent constructor, and the probe runs Chromium only: whether Firefox and WebKit take
# it there too is not measured, so this step is Chromium's.
PASTE = ("text => { const dt = new DataTransfer(); dt.setData('text/plain', text);"
         " const a = document.activeElement;"
         " const e = a && a !== document.body ? a : document.getElementById('terminal-screen');"
         " e.dispatchEvent(new ClipboardEvent('paste',"
         " {clipboardData: dt, bubbles: true, cancelable: true}));"
         " return e.tagName; }")


def launch(p, base: str):
    """Chromium, judging the front door's origin (the probe's BASE, http://front:8080 inside
    the stack) as a browser judges http://localhost:<port>, the one address the stack
    supports (README.md:27, "Open the stack at http://localhost:<port> only"): a trustworthy
    origin, so a secure context. Scoped to exactly that origin. Without it, Chrome logs that
    bpcd's Cross-Origin-Opener-Policy "has been ignored, because the URL's origin was
    untrustworthy", which a user on localhost never sees (coordinator ruling (c), 2026-11-23;
    check() records window.isSecureContext so the test shows the flag took effect). The full
    Chromium build (channel "chromium", in the image) is needed: Playwright's default
    headless shell ignores the flag (tried 2026-11-23 on this image: isSecureContext stays
    false with it, plain or with a persistent profile; true with the full build)."""
    parts = urllib.parse.urlsplit(base)
    origin = f"{parts.scheme}://{parts.netloc}"
    return p.chromium.launch(channel="chromium",
                             args=[f"--unsafely-treat-insecure-origin-as-secure={origin}"])


def context(browser, base: str, **how):
    """A browser context that carries the stack's session cookie (session.json beside this
    file), as a browser that signed in would: HttpOnly, SameSite=Strict, for the front
    door's origin only."""
    ctx = browser.new_context(**how)
    session = json.loads(Path(__file__).with_name("session.json").read_text())["bp_session"]
    if session:
        ctx.add_cookies([{"name": "bp_session", "value": session, "url": base,
                          "httpOnly": True, "sameSite": "Strict"}])
    return ctx


def nav_walk(browser, base: str, scheme: str, out: dict) -> dict:
    """At 400 px on /system: the menu, the way back and the tabs before any key, then Tab to
    the tabs and through them, recording each focused one."""
    ctx = context(browser, base, viewport={"width": 400, "height": 860}, color_scheme=scheme)
    page = ctx.new_page()
    watch(page, out)
    page.goto(base + "/system", wait_until="networkidle")
    page.evaluate("document.fonts.ready.then(() => true)")
    walk = {"menu": page.evaluate(NAV), "before": page.evaluate(TABS), "steps": [],
            "current": page.evaluate(CURRENT),
            "back": page.get_attribute("a.back", "href")}
    for _ in range(12):  # the skip link, the brand, sign out, the theme, the way back, the tabs
        page.keyboard.press("Tab")
        step = page.evaluate(FOCUSED)
        if step["in_nav"]:
            walk["steps"].append(step)
        elif walk["steps"]:
            break
    walk["sideways"] = page.evaluate(SIDEWAYS)
    ctx.close()
    return walk


def terminal_paste(page, received: list) -> list:
    """On /terminal once the screen drew: wait for the socket's first frame (ttyd answered the
    first message, so typed keys reach the shell), then for each of PASTES (clicking the canvas
    as a user does before the "click" entry) type its command and Enter, wait 1.5 s, focus the
    textarea for the "textarea" entry, and paste its text. Returns [file, text, where, the tag
    the paste went to] for each."""
    for _ in range(150):
        if received:
            break
        page.wait_for_timeout(100)
    done = []
    for file, text, where in PASTES:
        if where == "click":
            page.click("#terminal-screen canvas")
        page.keyboard.type(PASTE_COMMAND.format(file=file))
        page.keyboard.press("Enter")
        page.wait_for_timeout(1500)
        if where == "textarea":
            page.evaluate(FOCUS_TEXTAREA)
        done.append([file, text, where, page.evaluate(PASTE, text)])
        # The rest of the read's deadline, then the file write and the prompt.
        page.wait_for_timeout(PASTE_READ_S * 1000 + 1000)
    return done


# How many pixels of the first row have ghostty-web 0.4.0's selection colour, #d4d4d4 (its
# default theme's selectionBackground, ghostty-web.js:1316). Text at rest has none or a few.
# Read from a copy: Chromium warns in the console when the page's own canvas is read repeatedly.
SELECTED = ("() => { const c = document.querySelector('#terminal-screen canvas');"
            " const r = devicePixelRatio;"
            " const w = Math.round(200 * r), h = Math.round(12 * r);"
            " const k = document.createElement('canvas'); k.width = w; k.height = h;"
            " const x = k.getContext('2d', {willReadFrequently: true});"
            " x.drawImage(c, 0, 0, w, h, 0, 0, w, h);"
            " const d = x.getImageData(0, 0, w, h).data; let n = 0;"
            " for (let i = 0; i < d.length; i += 4)"
            " if (d[i] === 212 && d[i + 1] === 212 && d[i + 2] === 212) n++; return n; }")
TERMINAL_BOX = ("() => { const h = e => Math.round(document.querySelector(e)"
                ".getBoundingClientRect().height); const c = document.querySelector("
                "'#terminal-screen canvas').getBoundingClientRect();"
                " return [h('#terminal-screen'), Math.round(c.width), Math.round(c.height)]; }")


def terminal_use(page) -> dict:
    """On /terminal once the screen drew: mark the first row with the mouse, then type one
    character and take it back; and make the window narrow and tall, wide again, and narrower
    in many quick steps. Returns the marked pixels before the drag, after it and after typing,
    and the boxes: the first, the one after wide again, the one after the steps, and the one a
    page loaded at that last size has."""
    size = page.viewport_size
    box = page.locator("#terminal-screen canvas").bounding_box()
    marked = [page.evaluate(SELECTED)]
    page.mouse.move(box["x"] + 5, box["y"] + 6)
    page.mouse.down()
    page.mouse.move(box["x"] + 60, box["y"] + 6, steps=4)
    page.mouse.move(box["x"] + 110, box["y"] + 6, steps=4)
    page.mouse.up()
    page.wait_for_timeout(300)
    marked.append(page.evaluate(SELECTED))
    page.keyboard.type("x")
    page.wait_for_timeout(300)
    marked.append(page.evaluate(SELECTED))
    page.keyboard.press("Backspace")
    boxes = [page.evaluate(TERMINAL_BOX)]
    page.set_viewport_size({"width": 500, "height": size["height"] + 400})
    page.wait_for_timeout(500)
    page.set_viewport_size(size)
    page.wait_for_timeout(500)
    boxes.append(page.evaluate(TERMINAL_BOX))
    for less in range(0, 500, 25):
        page.set_viewport_size({"width": size["width"] - less, "height": size["height"]})
    page.wait_for_timeout(600)
    boxes.append(page.evaluate(TERMINAL_BOX))
    page.reload(wait_until="networkidle")
    page.wait_for_function(TERMINAL_DRAWN, timeout=15000)
    page.wait_for_timeout(600)
    boxes.append(page.evaluate(TERMINAL_BOX))
    page.set_viewport_size(size)
    page.wait_for_timeout(500)
    return {"marked": marked, "boxes": boxes}


def watch(page, out: dict) -> None:
    page.on("request", lambda r: out["requests"].append(r.url))
    page.on("console", lambda m: out["console"].append([m.type, m.text]))
    page.on("pageerror", lambda e: out["console"].append(["pageerror", str(e)]))


def check(base: str, paths: list[str]) -> dict:
    out = {"requests": [], "console": [], "violations": [], "csp": {}, "status": {},
           "words": {}, "fonts": [], "scroll": {}, "theme": {}, "focus": {}, "cookies": None,
           "band": None, "nav": {}, "terminal": None, "paste": None, "use": None, "secure": None}
    with sync_playwright() as p:
        browser = launch(p, base)
        ctx = context(browser, base, viewport={"width": 1440, "height": 900},
                      color_scheme="light")
        ctx.add_init_script(VIOLATIONS)
        page = ctx.new_page()
        watch(page, out)
        received = []
        page.on("websocket", lambda ws: ws.on("framereceived", lambda f: received.append(len(f))))
        # The fonts of all the pages: a browser fetches one only where a page has text in it, and
        # the condensed one is for figures, which the overview does not set in it.
        fonts = set()
        for path in paths:
            resp = page.goto(base + path, wait_until="networkidle")
            out["status"][path] = resp.status
            out["csp"][path] = resp.headers.get("content-security-policy")
            page.evaluate("document.fonts.ready.then(() => true)")
            fonts.update(page.evaluate(
                "[...document.fonts].filter(f => f.status === 'loaded')"
                ".map(f => f.family.replace(/\"/g, '') + ' ' + f.weight)"))
            if path == "/terminal":
                # Recorded whether or not the screen drew: the test decides.
                try:
                    page.wait_for_function(TERMINAL_DRAWN, timeout=15000)
                except Exception:  # noqa: BLE001  (Playwright's timeout; the record says why)
                    pass
                out["terminal"] = page.evaluate(TERMINAL_SCREEN)
                if page.evaluate(TERMINAL_DRAWN):
                    out["paste"] = terminal_paste(page, received)
                    out["use"] = terminal_use(page)
            out["violations"] += page.evaluate("window.__bpViolations")
            page.evaluate(UNFOLD)
            out["words"][path] = page.eval_on_selector_all("li.light", WORDS)
        page.goto(base + "/", wait_until="networkidle")
        page.evaluate("document.fonts.ready.then(() => true)")
        out["fonts"] = sorted(fonts)
        # At 1440 px the navigation is a column with nothing hidden: no cue.
        out["nav"]["desktop"] = page.evaluate(NAV)
        # The flag of launch() took: the front door's origin is a secure context.
        out["secure"] = page.evaluate("window.isSecureContext")

        # Keyboard focus is visible: the first Tab lands on the skip link, the next ones on
        # the navigation, each with an outline.
        page.keyboard.press("Tab")
        out["focus"]["first"] = page.evaluate("document.activeElement.className")
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        out["focus"]["nav"] = page.evaluate(
            "(() => { const e = document.activeElement; const cs = getComputedStyle(e);"
            " return [e.tagName, e.getAttribute('href'), cs.outlineStyle, cs.outlineWidth]; })()")

        # The theme switch: follows the system until chosen, then keeps the choice in
        # localStorage across a reload; never a cookie.
        theme = out["theme"]
        theme["light_system"] = page.evaluate(BACKGROUND)
        theme["button_before"] = page.text_content("#theme")
        page.click("#theme")
        theme["after_click"] = [page.evaluate("document.documentElement.dataset.theme || ''"),
                                page.evaluate("localStorage.getItem('bp-theme')"),
                                page.evaluate(BACKGROUND), page.text_content("#theme")]
        page.reload(wait_until="networkidle")
        theme["after_reload"] = [page.evaluate("document.documentElement.dataset.theme || ''"),
                                 page.evaluate(BACKGROUND), page.text_content("#theme")]
        page.click("#theme")
        page.reload(wait_until="networkidle")
        theme["back_to_light"] = [page.evaluate("localStorage.getItem('bp-theme')"),
                                  page.evaluate(BACKGROUND)]
        out["cookies"] = ctx.cookies()
        out["violations"] += page.evaluate("window.__bpViolations")
        ctx.close()

        dark = context(browser, base, viewport={"width": 1440, "height": 900},
                       color_scheme="dark")
        page = dark.new_page()
        watch(page, out)
        page.goto(base + "/", wait_until="networkidle")
        theme["dark_system"] = [page.evaluate(BACKGROUND), page.text_content("#theme")]
        dark.close()

        narrow = context(browser, base, viewport={"width": 400, "height": 860},
                         color_scheme="light")
        page = narrow.new_page()
        watch(page, out)
        for path in paths:
            page.goto(base + path, wait_until="networkidle")
            page.evaluate("document.fonts.ready.then(() => true)")
            out["scroll"][path] = page.evaluate(
                "[document.documentElement.scrollWidth, document.body.scrollWidth, innerWidth]")
            page.evaluate(UNFOLD)
            words = page.eval_on_selector_all("li.light", WORDS)
            out["words"][f"{path} at 400"] = words
            if path == "/project":
                # The band itself (Task 1.8): its box, its heading and its main column never
                # overflow sideways; only the milestone track may scroll inside itself.
                out["band"] = page.evaluate(BAND)
        narrow.close()
        for scheme in ("light", "dark"):
            out["nav"][scheme] = nav_walk(browser, base, scheme, out)
        browser.close()
    return out


def shots(base: str, plan: list[list]) -> dict:
    """plan: [name, path, width, scheme]; full-page PNGs, base64."""
    out = {"shots": {}, "requests": []}
    with sync_playwright() as p:
        browser = launch(p, base)
        for name, path, width, scheme in plan:
            ctx = context(browser, base, viewport={"width": width, "height": 900},
                          color_scheme=scheme, device_scale_factor=1)
            page = ctx.new_page()
            page.on("request", lambda r: out["requests"].append(r.url))
            page.goto(base + path, wait_until="networkidle")
            page.evaluate("document.fonts.ready.then(() => true)")
            out["shots"][name] = base64.b64encode(page.screenshot(full_page=True)).decode()
            ctx.close()
        browser.close()
    return out


# What the setup page's step 2 shows of its QR code: how many there are, their boxes, and
# whether anything in the document is loaded from an address (an inline <svg> is not).
QR = ("(() => { const codes = [...document.querySelectorAll('div.qr > svg.qr-code')];"
      " return {codes: codes.map(e => { const r = e.getBoundingClientRect();"
      "   return [Math.round(r.width), Math.round(r.height)]; }),"
      " paths: codes.map(e => e.querySelectorAll('path').length),"
      " loaded: [...document.querySelectorAll('img, iframe, object, embed, image, use')].length,"
      " key: (document.querySelector('p.key code') || {textContent: ''}).textContent"
      "   .replace(/ /g, '').length,"
      " h1: document.querySelector('h1').textContent.trim(),"
      " step: document.querySelector('section.entry').dataset.setup}; })()")


def setup(base: str, plan: dict) -> dict:
    """Step 1 of the setup form in a real browser, as a person would: type the password
    (session.json's setup_password, never an argument) twice and the Ollama address, press
    Continue. Records every request, what step 2 shows of the QR code, and whether the page
    scrolls sideways at 400 px. The setup is left unfinished."""
    out = {"requests": [], "console": [], "violations": [], "status": None, "qr": None,
           "scroll": None}
    secret = json.loads(Path(__file__).with_name("session.json").read_text())["setup_password"]
    with sync_playwright() as p:
        browser = launch(p, base)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        ctx.add_init_script(VIOLATIONS)
        page = ctx.new_page()
        watch(page, out)
        page.goto(base + "/setup", wait_until="networkidle")
        page.get_by_label("Admin password", exact=True).fill(secret)
        page.get_by_label("Admin password again", exact=True).fill(secret)
        page.get_by_label("Ollama address", exact=True).fill(plan["ollama"])
        with page.expect_navigation(wait_until="networkidle") as nav:
            page.get_by_role("button", name="Continue").click()
        out["status"] = nav.value.status
        page.evaluate("document.fonts.ready.then(() => true)")
        out["violations"] += page.evaluate("window.__bpViolations")
        out["qr"] = page.evaluate(QR)
        page.set_viewport_size({"width": 400, "height": 800})
        out["scroll"] = page.evaluate(SIDEWAYS)
        out["qr_narrow"] = page.evaluate(QR)["codes"]
        browser.close()
    return out


PRD_TITLES = "els => els.map(e => e.textContent)"
PRD_SAVE = "#prd-form button[value=save]"


def prd(base: str, title: str, home: str = "/prd") -> dict:
    """The Save of the editor at ``home``: a double click, a second click and the Enter key while the first
    save waits for a slow dashboard, a dashboard that does not answer, and a save again after
    the Back button. For each: the address, the text in the editor (None when the page has
    none), and how many documents of that title there are. ``warned``: the fields whose change
    makes the browser ask before the page is left ("" for no change). ``locked``: the fields
    that cannot be changed while a save waits. ``large`` and ``lines``: a text over each limit,
    pasted and saved."""
    out = {}
    text = "# Shop\n\nLONG WORK\n"
    with sync_playwright() as p:
        browser = launch(p, base)
        ctx = context(browser, base)
        page = ctx.new_page()
        page.set_default_timeout(15000)

        def write(name: str) -> None:
            page.goto(base + home + "?new=import", wait_until="networkidle")
            page.fill("#prd-title", f"{title} {name}")
            page.fill("#prd-folder", "shop")
            page.fill("#prd-text", text)

        def seen(name: str) -> dict:
            page.wait_for_timeout(1500)
            editor = page.query_selector("#prd-text")
            found = {"path": page.url[len(base):], "text": editor and editor.input_value()}
            other = ctx.new_page()
            other.goto(base + home)
            titles = other.eval_on_selector_all(".prd-list li > a", PRD_TITLES)
            other.close()
            return {**found, "documents": titles.count(f"{title} {name}")}

        write("double")
        page.dblclick(PRD_SAVE)
        out["double"] = seen("double")

        # Held by the page itself, so that the clicks go on while the first save waits.
        write("slow")
        page.evaluate("(() => { const real = window.fetch; window.fetch = (...a) =>"
                      " new Promise(r => setTimeout(r, 800)).then(() => real(...a)); })()")
        page.click(PRD_SAVE, no_wait_after=True)
        page.wait_for_timeout(250)
        out["locked"] = page.eval_on_selector_all(
            "#prd-form [name]", "els => els.filter(e => e.readOnly || (e.options"
            " && [...e.options].every(o => o.disabled !== o.selected))).map(e => e.name)")
        page.click(PRD_SAVE, no_wait_after=True)
        page.press("#prd-title", "Enter", no_wait_after=True)
        out["slow"] = seen("slow")

        write("down")
        page.route(f"**{home}?new=import", lambda route: route.abort())
        page.click(PRD_SAVE)
        out["down"] = seen("down")
        page.unroute(f"**{home}?new=import")
        page.click(PRD_SAVE)
        out["up"] = seen("down")

        for name, long in (("large", "\u20ac" * 400_000), ("lines", "\n" * 200_000 + "x")):
            write(name)
            page.eval_on_selector("#prd-text", "(e, long) => { e.value = long; }", long)
            page.click(PRD_SAVE)
            found = seen(name)
            out[name] = {"path": found["path"], "kept": found["text"] == long,
                         "said": found["path"] != f"{home}/save" and page.inner_text("#prd-status")}

        # From the saved document into its editor, save, Back to that editor and save again.
        page.goto(base + home, wait_until="networkidle")
        page.click(f"text={title} down")
        page.click("text=Edit")
        page.fill("#prd-text", text + "MORE\n")
        page.click(PRD_SAVE)
        page.wait_for_selector(".prd-versions")
        page.go_back(wait_until="networkidle")
        page.fill("#prd-text", text + "MORE\nAFTER BACK\n")
        page.click(PRD_SAVE)
        out["back"] = seen("down")

        editor = base + out["up"]["path"] + "&view=edit"
        out["warned"] = []
        for field in ("", "title", "folder", "note", "text"):
            leaving = ctx.new_page()
            leaving.on("dialog", lambda dialog, field=field: (out["warned"].append(field),
                                                              dialog.accept()))
            leaving.goto(editor, wait_until="networkidle")
            leaving.click(f"#prd-{field or 'title'}")
            if field:
                leaving.keyboard.type("x")
            leaving.close(run_before_unload=True)
            page.wait_for_timeout(500)
        browser.close()
    return out


def design(base: str, title: str) -> dict:
    """The same for the editor of a design."""
    return prd(base, title, "/design")


def main() -> int:
    mode, base, arg = sys.argv[1:4]
    modes = {"check": check, "shots": shots, "setup": setup, "prd": prd, "design": design}
    result = modes[mode](base, json.loads(arg))
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
