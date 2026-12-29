"""The look of the home app, offline (Task 1.7 S3, plan Revision 6, calls 13, 14, 21, 22).

- Both themes are complete: every colour token of the light theme is set again by the dark
  theme, the same in the system-setting block and in the chosen-theme block.
- Text contrast is at least 4.5:1 for every text and background pair the stylesheet uses,
  in both themes.
- The stylesheet loads nothing but the self-hosted fonts, and the fonts it names are the
  files the home app's image fetches (build/third-party.lock,
  images/python-services/Dockerfile: bphome is a service of that image since Milestone 3).
- Focus is visible; reduced motion is respected; the font stacks fall back to system fonts.
- The theme script keeps the choice in localStorage, never a cookie, and requests nothing.
- The templates carry exactly one script element, the theme file, and exactly the forms and
  buttons named in test_templates_carry_one_script_file_and_only_the_named_forms.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC = REPO_ROOT / "home" / "bphome" / "static"
CSS = (STATIC / "bphome.css").read_text()
JS = (STATIC / "theme.js").read_text()
TEMPLATES = REPO_ROOT / "home" / "bphome" / "templates"
DOCKERFILE = (REPO_ROOT / "images" / "python-services" / "Dockerfile").read_text()

# Text colour on background colour, per theme: every pair the stylesheet sets for text.
TEXT_PAIRS = [
    ("ink", "paper"), ("ink", "surface"), ("ink-2", "paper"), ("ink-2", "surface"),
    ("ink-2", "line-2"), ("ink-2", "idle-wash"), ("ink-3", "paper"), ("ink-3", "surface"),
    ("blue-deep", "surface"), ("blue-deep", "paper"), ("blue-deep", "blue-wash"),
    ("pass", "pass-wash"), ("hold", "hold-wash"), ("fail", "fail-wash"),
    ("band-ink", "band"), ("band-ink", "band-2"), ("band-ink-2", "band"), ("band-ink-2", "band-2"),
    # Task 1.8: the milestone track's numbers on its filled nodes, and the gate stamps.
    ("band-ink", "band-fill"), ("band-pass", "band"), ("band-pass", "band-2"),
    ("band-hold", "band"), ("band-hold", "band-2"), ("band-fail", "band"), ("band-fail", "band-2"),
    # The Project page: the numbers on the parts of its bar of tasks by state.
    ("on-done", "c-done"), ("on-prog", "c-prog"), ("on-block", "c-block"), ("on-fail", "c-fail"),
    ("on-todo", "c-todo"),
]


def block(selector_regex: str) -> str:
    m = re.search(selector_regex + r"\s*\{(.*?)\}", CSS, re.S)
    assert m, selector_regex
    return m.group(1)


def tokens(body: str) -> dict[str, str]:
    return dict(re.findall(r"--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\b", body))


def themes() -> dict[str, dict[str, str]]:
    light = tokens(block(r"(?m)^:root"))
    system_dark = tokens(block(r":root:not\(\[data-theme=\"light\"\]\)"))
    chosen_dark = tokens(block(r":root\[data-theme=\"dark\"\]"))
    return {"light": light, "system-dark": system_dark, "dark": chosen_dark}


def luminance(hex_colour: str) -> float:
    r, g, b = (int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_both_themes_are_complete():
    t = themes()
    assert len(t["light"]) >= 20, t["light"]
    assert set(t["dark"]) == set(t["light"]), set(t["light"]) ^ set(t["dark"])
    assert t["system-dark"] == t["dark"], "the system dark theme and the chosen one differ"
    assert re.search(r":root\[data-theme=\"dark\"\]\s*\{[^}]*color-scheme:dark", CSS)
    assert "@media (prefers-color-scheme:dark)" in CSS


def test_text_contrast_is_at_least_4_5_in_both_themes():
    for name, palette in themes().items():
        for text, ground in TEXT_PAIRS:
            ratio = contrast(palette[text], palette[ground])
            assert ratio >= 4.5, f"{name}: --{text} on --{ground} is {ratio:.2f}:1"
    # Solid fills carry the page ground as text colour, never white on the light blue.
    for name, palette in themes().items():
        assert contrast(palette["paper"], palette["blue-deep"]) >= 4.5, name


def test_the_code_hardener_s_tags_leave_the_band_s_chip_alone():
    """The band is dark in both themes and its chip's text is light: a ground of the page's
    theme behind it makes the project's run state unreadable. Every tag of the Code hardener
    view names its kind, the band's chip has none."""
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    for selector, rules in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        for one in selector.split(","):
            if re.search(r"\.tag$", one.strip()) and not one.strip().startswith(".band "):
                assert "background" not in rules and "color" not in rules, one.strip()
    for name, palette in themes().items():
        for ground in ("band", "band-2"):
            assert contrast(palette["band-ink"], palette[ground]) >= 4.5, (name, ground)
    for path in sorted(TEMPLATES.glob("*.html")):
        tags = re.findall(r'<span class="tag"[^>]*>', path.read_text())
        assert all(("data-kind" in tag) == (path.name != "band.html") for tag in tags), path.name


def test_contrast_helper_matches_known_values():
    assert round(contrast("#000000", "#ffffff"), 2) == 21.0
    assert round(contrast("#767676", "#ffffff"), 2) == 4.54
    assert contrast("#777777", "#ffffff") < 4.5


def test_the_stylesheet_loads_only_the_self_hosted_fonts():
    urls = re.findall(r"url\(([^)]*)\)", CSS)
    assert urls, "no @font-face"
    for url in urls:
        assert re.fullmatch(r'"/static/fonts/IBMPlexSans(?:Condensed)?-[A-Za-z]+\.woff2"', url), url
    assert "@import" not in CSS
    assert not re.search(r"https?:", CSS)
    # Every font file the stylesheet names is fetched into the image, from its own package.
    fetched = set(re.findall(r"--member \$W/(IBMPlexSans[A-Za-z-]*\.woff2)", DOCKERFILE))
    named = {u.strip('"').rsplit("/", 1)[1] for u in urls}
    assert named and named <= fetched, named - fetched
    for name in named:
        package = "plex-sans-condensed" if "Condensed" in name else "plex-sans"
        assert re.search(rf"fetch_verified\.py [^\n]* {package} \"\$TARGETARCH\"", DOCKERFILE), name


def test_font_stacks_fall_back_to_system_fonts():
    ui = re.search(r"--ui:([^;]+);", CSS).group(1)
    fig = re.search(r"--fig:([^;]+);", CSS).group(1)
    assert ui.startswith('"IBM Plex Sans",') and ui.rstrip().endswith("sans-serif"), ui
    assert fig.startswith('"IBM Plex Sans Condensed",') and fig.rstrip().endswith("sans-serif"), fig
    assert "system-ui" in ui and "system-ui" in fig
    assert CSS.count("font-display:swap") == CSS.count("@font-face")


def test_focus_is_visible_and_reduced_motion_is_respected():
    assert re.search(r":focus-visible\{outline:2px solid var\(--blue\)", CSS)
    assert "outline:none" not in CSS.replace(" ", "") and "outline:0" not in CSS.replace(" ", "")
    m = re.search(r"@media \(prefers-reduced-motion:reduce\)\{(.*?)\n\}", CSS, re.S)
    assert m and "animation:none" in m.group(1) and "transition:none" in m.group(1)
    # Any animation or transition is declared only outside that block, and is turned off by it.
    assert not re.search(r"@keyframes", CSS) or "animation:none" in m.group(1)


def test_a_tool_s_tabs_mark_what_is_hidden():
    """A tool's tabs scroll sideways inside their bar where they have no room (owner's ruling,
    2026-11-15). theme.js names the side or sides where tabs are hidden in data-more;
    the stylesheet fades that edge with a mask, which follows either theme. A focused
    entry is scrolled clear of the fade with its outline (scroll-padding), instantly, and
    the bar leaves room for the outline above and below. tests/container/test_browser.py
    checks the same in Chromium at 400 px."""
    fade = int(re.search(r"--nav-fade:(\d+)px", CSS).group(1))
    masks = {}
    for side in ("end", "start", "both"):
        selector = {"end": '.tabs[data-more~="end"]', "start": '.tabs[data-more~="start"]',
                    "both": '.tabs[data-more~="start"][data-more~="end"]'}[side]
        rule = re.search(re.escape(selector) + r"\{([^}]*)\}", CSS)
        assert rule, selector
        masks[side] = rule.group(1)
        assert "-webkit-mask-image:linear-gradient(" in rule.group(1), selector
        assert ";mask-image:linear-gradient(" in rule.group(1), selector
        assert "var(--nav-fade)" in rule.group(1), selector
    assert "to right,#000 calc(100% - var(--nav-fade)),transparent" in masks["end"]
    assert "to left,#000 calc(100% - var(--nav-fade)),transparent" in masks["start"]
    # The rule for both sides comes last, so it wins over the two single-side rules.
    assert CSS.index('[data-more~="start"][data-more~="end"]') > CSS.index(
        '.tabs[data-more~="start"]{')
    nav = re.search(r"(?m)^\.tabs\{([^}]*)\}", CSS).group(1)
    pad = int(re.search(r"scroll-padding-inline:(\d+)px", nav).group(1))
    # The outline is 2px wide and 2px off the entry (:focus-visible above).
    assert pad >= fade + 4 and "overflow-x:auto" in nav
    # The room for the outline is the list's own padding, and the list is as wide as its
    # entries, so the scroll reaches past the last entry's outline.
    row = re.search(r"(?m)^\.tabs ul\{([^}]*)\}", CSS).group(1)
    assert "width:max-content" in row and int(re.search(r"padding:(\d+)px", row).group(1)) >= 4
    # With entries hidden on both sides, both edges fade.
    assert ("to right,transparent,#000 var(--nav-fade),#000 calc(100% - var(--nav-fade)),"
            "transparent") in masks["both"]
    assert "aria-current" in JS
    # At 360 px and less nothing fades while the keyboard is in the bar.
    assert ("@media (max-width:360px){nav.tabs[data-more]:focus-within{-webkit-mask-image:none;"
            "mask-image:none}}") in CSS
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", JS, flags=re.S)
    assert 'nav.setAttribute("data-more", hidden.join(" "))' in code
    assert 'nav.removeAttribute("data-more")' in code
    assert 'addEventListener("scroll"' in code and 'addEventListener("focusin"' in code
    assert 'scrollIntoView({block: "nearest", inline: "nearest"})' in code
    # The current entry is placed by moving the bar only; scrollIntoView, which can move the
    # page as well, is used for a focused entry alone.
    assert code.count("scrollIntoView") == 2 and "nav.scrollLeft +=" in code
    # No smooth scrolling: reduced motion needs nothing more than the stylesheet's block.
    assert "smooth" not in code and "scroll-behavior:smooth" not in CSS.replace(" ", "")


def test_the_header_is_compact_below_820_px_with_or_without_the_navigation():
    """Below 820 px the rail is one row across the top with the brand, the theme and sign-out:
    the overview is the menu there, and every page has its way back to it. The shell is as tall
    as the window at least, and its two rows (the rail, the page) are a grid, so a short page
    (sign-in, setup) does not stretch the rail into an empty block. The brand's name may
    shorten with an ellipsis, never widen the page."""
    def split(css: str) -> tuple[str, str]:
        """(the rules inside the 820 px block, the stylesheet without that block)."""
        found = re.search(r"@media \(max-width:820px\)\{(.*?)\n\}", css, re.S)
        return found.group(1), css[:found.start()] + css[found.end():]

    narrow, wide = split(CSS)
    # "wide" is the stylesheet without the whole 820 px block, its first line and its
    # closing brace included. The block is found a second time here, by plain search and
    # not by split's pattern, so a cut at the wrong place does not agree with it.
    opening = "@media (max-width:820px){"
    assert CSS.count(opening) == 1
    start = CSS.index(opening)
    end = CSS.index("\n}", start) + len("\n}")
    assert narrow == CSS[start + len(opening):end - len("\n}")]
    assert wide == CSS[:start] + CSS[end:]
    assert "max-width:820px" not in wide and narrow not in wide
    assert "grid-template-rows" not in wide
    # The reader can fail: either rule at the top level, before or after the block, is seen.
    for rule in (".nav{display:none}\n", ".shell{grid-template-rows:auto 1fr}\n"):
        for spoiled in (rule + CSS, CSS + rule):
            assert split(spoiled)[0] == narrow and rule in split(spoiled)[1], rule
    assert "min-height:100vh" in block(r"(?m)^\.shell")
    shell = re.search(r"  \.shell\{([^}]*)\}", narrow).group(1)
    assert "grid-template-columns:1fr" in shell and "grid-template-rows:auto 1fr" in shell
    assert "  .nav,.bar,.brand span{display:none}" in narrow
    assert "  .brand{flex:1;min-width:0;padding:0}" in narrow
    name = block(r"(?m)^\.brand b")
    assert "overflow:hidden" in name and "text-overflow:ellipsis" in name
    assert "min-width:0" in block(r"(?m)^\.brand div")
    # The name's colours are tokens that both themes set (the contrast test has the pairs).
    assert "color" not in name and "var(--ink-3)" in block(r"(?m)^\.brand span")
    base = (TEMPLATES / "base.html").read_text()
    assert base.count("<aside") == 1
    assert '<aside class="rail{% if not nav %} bare{% endif %}">' in base
    assert "<div><b>BulletproofSoftware.ai</b><span>Dashboard</span></div>" in base


def test_the_theme_script_uses_local_storage_and_requests_nothing():
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", JS, flags=re.S)
    assert 'var KEY = "bp-theme";' in code
    assert "localStorage.getItem(KEY)" in code and "localStorage.setItem(KEY, next)" in code
    # A list of names the script must not use (no call is made here).
    for banned in ("cookie", "fetch(", "XMLHttpRequest", "eval(", "new Function", "innerHTML",
                   "document.write", "import(", "http:", "https:", "sendBeacon", "WebSocket"):
        assert banned not in code, banned
    assert 'root.setAttribute("data-theme", choice)' in JS
    assert "button.hidden = false" in JS


# Every form in the templates, by file, with its buttons (Task 3.2: before it there was no
# form and one button, the theme switch). A form or a button added anywhere fails here.
FORMS = {
    "base.html": [('<form method="post" action="/logout" class="signout">',
                   ['<button type="submit" class="theme">'])],
    "login.html": [('<form method="post" action="/login" class="form">',
                    ['<button type="submit" class="action">'])],
    # Task 3.3, the setup form: "Start again" after an interruption, then step 1
    # ("Continue"); step 2 ("Finish setup") with its own small "Start again".
    "setup_form.html": [('<form method="post" action="/setup" class="form">',
                         ['<button type="submit" class="action">']),
                        ('<form method="post" action="/setup" class="form">',
                         ['<button type="submit" class="action">'])],
    "setup_totp.html": [('<form method="post" action="/setup" class="form">',
                         ['<button type="submit" class="action">']),
                        ('<form method="post" action="/setup" class="again">',
                         ['<button type="submit" class="theme">'])],
    # Task 5.2: Approve and Deny on each waiting governance request (the approvals view).
    "approvals_list.html": [('<form method="post" action="/approvals/decide" class="decide">',
                             ['<button type="submit" name="decision" value="approve" class="action">',
                              '<button type="submit" name="decision" value="deny" class="theme">'])],
    # The PRD page: the editor, and the approval of a version or its withdrawal.
    "prd_editor.html": [('<form method="post" action="/prd/save" class="editor" id="prd-form" '
                         'data-bytes="{{ limits.bytes }}">',
                         ['<button type="submit" name="step" value="preview" class="prd-quiet" '
                          'formnovalidate>',
                          '<button type="submit" name="step" value="save" class="action">'])],
    "prd_document.html": [('<form method="post" action="/prd/approve" class="signoff">',
                           ['<button type="submit" name="decision" value="restore" class="action">']),
                          ('<form method="post" action="/prd/approve" class="signoff">',
                           ['<button type="submit" name="decision" value="withdraw" class="prd-quiet">',
                            '<button type="submit" name="decision" value="approve" class="action">'])],
    "design_editor.html": [('<form method="post" action="/design/save" class="editor" id="prd-form" '
                            'data-bytes="{{ limits.bytes }}">',
                            ['<button type="submit" name="step" value="preview" class="prd-quiet" '
                             'formnovalidate>',
                             '<button type="submit" name="step" value="save" class="action">'])],
    "design_document.html": [
        ('<form method="post" action="/design/decide" class="signoff">',
         ['<button type="submit" name="decision" value="remove" class="design-remove" '
          'aria-label="Remove {{ i.name }}">']),
        ('<form method="post" action="/design/images" enctype="multipart/form-data" '
         'class="design-upload">', ['<button type="submit" class="prd-quiet">']),
        ('<form method="post" action="/design/decide" class="signoff">',
         ['<button type="submit" name="decision" value="restore" class="action">']),
        ('<form method="post" action="/design/decide" class="signoff">',
         ['<button type="submit" name="decision" value="withdraw" class="prd-quiet">',
          '<button type="submit" name="decision" value="approve" class="action">'])],
    "design_unfit.html": [('<form method="post" action="/design/decide" class="signoff">',
                           ['<button type="submit" name="decision" value="withdraw" class="prd-quiet">'])],
    # A damaged approved version: on the document's page and on the damaged version's.
    "prd_unfit.html": [('<form method="post" action="/prd/approve" class="signoff">',
                        ['<button type="submit" name="decision" value="withdraw" class="prd-quiet">'])],
    # The question before a PRD or a design is deleted or archived.
    "design_remove.html": [('<form method="post" action="/design/decide" class="signoff">',
                            ['<button type="submit" name="decision" value="archive" class="action">',
                             '<button type="submit" name="decision" value="delete" class="action">'])],
    "prd_remove.html": [('<form method="post" action="/prd/approve" class="signoff">',
                         ['<button type="submit" name="decision" value="archive" class="action">',
                          '<button type="submit" name="decision" value="delete" class="action">'])],
    # The Code hardener view: Start scan, and Scan again on a scan that is over.
    "codehardener.html": [('<form method="post" action="/codehardener/scan" class="form">',
                           ['<button type="submit" class="action">'])],
    "codehardener_scan.html": [('<form method="post" action="/codehardener/scan" class="again">',
                                ['<button type="submit" class="action">'])],
}
THEME_BUTTON = '<button type="button" id="theme" class="theme" hidden>'
RECONNECT_BUTTON = '<button type="button" class="action" id="terminal-reconnect">'


def test_templates_carry_one_script_file_and_only_the_named_forms():
    base = (TEMPLATES / "base.html").read_text()
    allt = "".join(p.read_text() for p in TEMPLATES.glob("*.html"))
    # The theme script in base.html; Task 5.2: approvals.js, the live approvals list, on the
    # two pages that show it (overview.html, approvals.html); the Terminal page (M4 slice S9)
    # adds its own script, an ES module that imports ghostty-web (the owner's ruling W2); the
    # Project page adds project.js, the keyboard for its progress chart; one scan's page adds
    # codehardener.js, which follows a scan that is not over; and the editors of a PRD and of a
    # design prd.js. Every
    # one a file of /static, the added ones deferred (a module is deferred by itself); no other
    # script file, no inline one.
    assert re.findall(r"<script\b[^>]*>", base, re.I) == ['<script src="/static/theme.js">']
    assert sorted(re.findall(r"<script\b[^>]*>", allt, re.I)) == sorted(
        ['<script src="/static/theme.js">'] + ['<script src="/static/approvals.js" defer>'] * 2
        + ['<script src="/static/prd.js" defer>'] * 2 + ['<script src="/static/project.js" defer>']
        + ['<script src="/static/codehardener.js" defer>']
        + ['<script type="module" src="/static/terminal.js">'])
    assert (len(re.findall(r"<script\b", allt, re.I))
            == len(re.findall(r"</script>", allt, re.I)) == 8)
    assert not re.search(r"<script\b[^>]*>[^<]", allt, re.I), "an inline script"
    found = {}
    buttons_in_forms = 0
    for path in sorted(TEMPLATES.glob("*.html")):
        text = path.read_text()
        forms = re.findall(r"(<form\b[^>]*>)(.*?)</form>", text, re.S)
        if forms:
            found[path.name] = [(tag, re.findall(r"<button\b[^>]*>", body)) for tag, body in forms]
            buttons_in_forms += sum(len(buttons) for _, buttons in found[path.name])
        assert text.count("<form") == len(forms), path.name
        for tag, body in forms:
            # Each form posts to this origin, carries its token, and labels what it asks.
            assert re.fullmatch(r'<form method="post" action="/(setup|login|logout|approvals/decide|'
                                r'codehardener/scan|prd/save|prd/approve|design/save|design/decide)" class="[a-z]+"'
                                r'( id="prd-form" data-bytes="{{ limits.bytes }}")?>', tag) or (
                # The one form that carries files: the images of a design.
                tag == '<form method="post" action="/design/images" '
                       'enctype="multipart/form-data" class="design-upload">'), tag
            assert body.count('<input type="hidden" name="csrf" value="{{') == 1, (path.name, tag)
            for field in re.findall(r"<input\b[^>]*>", body):
                if 'type="hidden"' in field:
                    continue
                ident = re.search(r' id="([a-z0-9-]+)"', field)
                assert ident and f'<label for="{ident.group(1)}">' in body, (path.name, field)
                assert " autocomplete=" in field or 'type="file"' in field, (path.name, field)
    assert found == FORMS
    # The only buttons outside a form are the theme switch, and on the Terminal page (M4
    # slice S9) Reconnect, which opens the page's one socket again and posts nothing.
    assert sorted(re.findall(r"<button\b[^>]*>", allt)) == sorted(
        [THEME_BUTTON, RECONNECT_BUTTON]
        + [b for forms in FORMS.values() for _, buttons in forms for b in buttons])
    assert len(re.findall(r"<button\b", allt)) == buttons_in_forms + 2
    assert RECONNECT_BUTTON in (TEMPLATES / "terminal.html").read_text()
    assert '<link rel="stylesheet" href="/static/bphome.css">' in base
    head = base[:base.index("</head>")]
    assert '<script src="/static/theme.js"></script>' in head
    assert not re.search(r"<style\b|\sstyle\s*=|\son[a-z]+\s*=", allt, re.I)


# The Memory panel (Task 2.2) is styled like the other live panels: its state word is a pill
# in the state's colour, its counts and tiers are figures, its lists and notes are set apart.
# Found unstyled in the v1.0.5 dashboard (2026-12-19): browser bullets and a plain "Live".
MEMORY_PANEL_CLASSES = ("mem-state", "total", "tier-bar", "tiers", "facts", "recents",
                        "decisions", "kind", "txt", "age", "notes", "note")


def test_every_class_of_the_memory_panel_is_styled_inside_that_panel():
    used = set(re.findall(r'class="([a-z-]+)"', (TEMPLATES / "memory.html").read_text()))
    assert set(MEMORY_PANEL_CLASSES) <= used, set(MEMORY_PANEL_CLASSES) - used
    for name in MEMORY_PANEL_CLASSES:
        assert re.search(r'\[data-panel="memory"\]\s+\.' + re.escape(name) + r'\b', CSS), name
    assert re.search(r'\[data-panel="memory"\]\s+h3\b', CSS)


def test_the_memory_panel_word_has_a_colour_for_each_of_its_states():
    pill = block(r'\[data-panel="memory"\] \.mem-state \.word')
    assert "border-radius" in pill and "padding" in pill
    live = block(r'\[data-panel="memory"\] \.mem-state \.word\[data-state="live"\]')
    assert "var(--pass-wash)" in live and "var(--pass)" in live
    down = block(r'\[data-panel="memory"\] \.mem-state \.word\[data-state="down"\]')
    assert "var(--fail-wash)" in down and "var(--fail)" in down


def test_the_pages_before_sign_in_carry_no_health_count_and_no_menu():
    base = (TEMPLATES / "base.html").read_text()
    bar = base.index('<header class="bar">')
    assert base.rindex("{% if nav %}", 0, bar) > base.rindex("</aside>", 0, bar)
    assert ".page.door" in CSS and ".shell:has(> .rail.bare)" in CSS


def test_every_step_of_first_start_has_a_plain_name():
    from bphome import app, probes
    assert set(app.SETUP_STEP_LABELS) == set(probes.FIRSTSTART_STEPS)


def test_each_tier_has_its_colour_in_the_bar_and_the_legend():
    from bphome.memory import TIERS
    for key, _ in TIERS:
        rule = block(rf'\[data-panel="memory"\] \[data-tier="{key}"\]')
        assert "fill:" in rule and "background:" in rule, key


def test_the_gates_leave_the_right_column_at_900_px():
    wide = CSS[CSS.index("@media (min-width:901px)"):]
    wide = wide[:wide.index("\n}")]
    assert re.search(r"\.panel\.band:not\(\[data-gates=\"many\"\]\)\{grid-template-columns:", wide)
    assert "border-left:1px solid var(--band-line)" in wide


def test_a_long_word_wraps_inside_its_card():
    """A tool's, an account's or a step's name can be one long word (approvals_list.html,
    approvals.html, band.html)."""
    for part in (".approvals li > b", ".approvals li > .sub", ".decided li p", ".band .now"):
        rules = [body for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)
                 if part in [n.strip() for n in names.split(",")]]
        assert any("overflow-wrap:anywhere" in body for body in rules), part


def test_the_spaces_of_a_decided_request_are_drawn():
    assert re.search(r"(?m)^\.decided \.asked\{[^}]*white-space:pre-wrap", CSS)
