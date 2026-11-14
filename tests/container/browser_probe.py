"""browser_probe.py: drives Chromium inside the pinned Playwright container (plan Revision 6, call 12).

tests/container/test_browser.py streams this file and tests/requirements-browser.txt into a
container of the Playwright image on the stack's edge network, installs the locked wheels into
/tmp/pw and runs:
  python3 -I browser_probe.py check BASE PATHS_JSON
  python3 -I browser_probe.py shots BASE SHOTS_JSON
It prints one JSON object on stdout (screenshots as base64 PNG) and asserts nothing itself:
the test decides. Every request the browser makes is recorded, so the test can check that all
of them go to the front door.
"""

from __future__ import annotations

import base64
import json
import sys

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
BACKGROUND = "getComputedStyle(document.body).backgroundColor"
# The band's state and, for the band, its heading and its main column: [scrollWidth,
# clientWidth] each, and the band's right edge against the viewport.
BAND = ("(() => { const b = document.querySelector('[data-panel=project]');"
        " const m = b.querySelector('.band-main'); const h = b.querySelector('h2');"
        " return {state: b.dataset.state, band: [b.scrollWidth, b.clientWidth],"
        " main: [m.scrollWidth, m.clientWidth], title: [h.scrollWidth, h.clientWidth],"
        " right: b.getBoundingClientRect().right, inner: innerWidth}; })()")


def watch(page, out: dict) -> None:
    page.on("request", lambda r: out["requests"].append(r.url))
    page.on("console", lambda m: out["console"].append([m.type, m.text]))
    page.on("pageerror", lambda e: out["console"].append(["pageerror", str(e)]))


def check(base: str, paths: list[str]) -> dict:
    out = {"requests": [], "console": [], "violations": [], "csp": {}, "status": {},
           "words": {}, "fonts": [], "scroll": {}, "theme": {}, "focus": {}, "cookies": None,
           "band": None}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="light")
        ctx.add_init_script(VIOLATIONS)
        page = ctx.new_page()
        watch(page, out)
        for path in paths:
            resp = page.goto(base + path, wait_until="networkidle")
            out["status"][path] = resp.status
            out["csp"][path] = resp.headers.get("content-security-policy")
            page.evaluate("document.fonts.ready.then(() => true)")
            out["violations"] += page.evaluate("window.__bpViolations")
            out["words"][path] = page.eval_on_selector_all("li.light", WORDS)
        page.goto(base + "/", wait_until="networkidle")
        page.evaluate("document.fonts.ready.then(() => true)")
        out["fonts"] = page.evaluate(
            "[...document.fonts].filter(f => f.status === 'loaded')"
            ".map(f => f.family.replace(/\"/g, '') + ' ' + f.weight).sort()")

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

        dark = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page = dark.new_page()
        watch(page, out)
        page.goto(base + "/", wait_until="networkidle")
        theme["dark_system"] = [page.evaluate(BACKGROUND), page.text_content("#theme")]
        dark.close()

        narrow = browser.new_context(viewport={"width": 400, "height": 860}, color_scheme="light")
        page = narrow.new_page()
        watch(page, out)
        for path in paths:
            page.goto(base + path, wait_until="networkidle")
            page.evaluate("document.fonts.ready.then(() => true)")
            out["scroll"][path] = page.evaluate(
                "[document.documentElement.scrollWidth, document.body.scrollWidth, innerWidth]")
            words = page.eval_on_selector_all("li.light", WORDS)
            out["words"][f"{path} at 400"] = words
            if path == "/":
                # The band itself (Task 1.8): its box, its heading and its main column never
                # overflow sideways; only the milestone track may scroll inside itself.
                out["band"] = page.evaluate(BAND)
        narrow.close()
        browser.close()
    return out


def shots(base: str, plan: list[list]) -> dict:
    """plan: [name, path, width, scheme]; full-page PNGs, base64."""
    out = {"shots": {}, "requests": []}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, path, width, scheme in plan:
            ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme,
                                      device_scale_factor=1)
            page = ctx.new_page()
            page.on("request", lambda r: out["requests"].append(r.url))
            page.goto(base + path, wait_until="networkidle")
            page.evaluate("document.fonts.ready.then(() => true)")
            out["shots"][name] = base64.b64encode(page.screenshot(full_page=True)).decode()
            ctx.close()
        browser.close()
    return out


def main() -> int:
    mode, base, arg = sys.argv[1:4]
    result = check(base, json.loads(arg)) if mode == "check" else shots(base, json.loads(arg))
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
