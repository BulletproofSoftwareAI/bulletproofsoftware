"""The mocked views of the tools still to come (the owner's ruling W24: "Future developed tools
should also be mocked up. That is what a Demo is"): each shows the tool with fictional sample
data, the landing page's own (governance's landing/welcome.html), under the visible label
"Preview · sample data", and none says it is not built. Static: no form, no link or action on a
control (each is a disabled button), no script of its own, nothing loaded from outside, and its
colours are the stylesheet's tokens, so both themes hold. A count a panel states is the count
it lists."""
from __future__ import annotations

import html as htmllib
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import (NAMES, home, home_app, lights_of, run_round,  # noqa: E402,F401
                         secrets_dir)

REPO_ROOT = Path(__file__).resolve().parents[2]
CSS = (REPO_ROOT / "home" / "bphome" / "static" / "bphome.css").read_text()
TEMPLATES = REPO_ROOT / "home" / "bphome" / "templates"
LABEL = "Preview · sample data"
# Every template that draws a preview, named here so none is missed.
# Code hardener is no preview since the owner's ruling of 2026-11-30: its view and panel show
# Code Hardener's own summary (tests/unit/test_bphome_codehardener.py).
# Economics, the activity feed and the System view show what is recorded, or say what is not
# connected (test_bphome_economics.py, test_bphome_activity.py).
PREVIEW_TEMPLATES = ("prd.html", "design.html")
BUTTON = re.compile(r'<button type="button" class="btn"(?: data-kind="go")? disabled '
                    r'title="Preview">[^<]+</button>')
# What the views said before W24; none of it may remain on a mocked view.
OLD_WORDS = ("Not built yet", "Release two", "Not connected in this build",
             "Not installed in this build", "planned next", "release two",
             "This tool is planned next", "This is part of release two")
# A few lines of each view's sample data, as the landing page has them.
SAMPLES = {
    "/prd": ("Requirements documents", "Payments, rev. 3", "Receipts, rev. 1", "Accounts, rev. 2",
             "Draft · 8 requirements", "Every paid order gets a receipt e-mail within a minute",
             "Refunds send an updated receipt", "Send for review", "Approval trail",
             "Linked design screens"),
    "/design": ("Card details", "3-D Secure", "Card declined", "Order paid",
                "Review of “Card declined”", "Critic",
                "The retry message should say the card was not charged", "Components"),
}
# (view, panel): the count its header states, which is the number of rows its first list has.
COUNTS = {("/prd", "prd-documents"): 3, ("/prd", "prd-receipts"): 8,
          ("/design", "design-review"): 3, ("/design", "design-components"): 4}


def panel_of(page: str, key: str) -> str:
    m = re.search(rf'<section class="panel preview [a-z0-9 ]+"(?: id="[a-z0-9-]+")? '
                  rf'data-panel="{key}"[^>]*>(.*?)</section>', page, re.S)
    assert m, key
    return m.group(1)


def test_the_label_is_the_exact_text_with_a_middle_dot():
    assert home_app.PREVIEW == LABEL and "·" in home_app.PREVIEW
    assert set(SAMPLES) == set(home_app.PREVIEWS)
    assert set(home_app.PREVIEWS.values()) == set(PREVIEW_TEMPLATES)
    for path in home_app.PREVIEWS:
        assert path in dict(home_app.NAV), path
        assert path not in home_app.FRAMES, path


@pytest.mark.parametrize("path", sorted(SAMPLES))
def test_a_mocked_view_shows_sample_data_under_the_label(home, path):
    client, collector, _, _ = home
    run_round(collector)
    r = client.get(path)
    assert r.status_code == 200, path
    page = r.text
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", page))
    label = dict(home_app.NAV)[path]
    assert f"<h1>{label}</h1>" in page
    assert f'<a href="{path}" aria-current="page">{label}</a>' in page
    assert page.count(f'<span class="sample">{LABEL}</span>') == 1, path
    for line in SAMPLES[path]:
        assert line in text, (path, line)
    for word in OLD_WORDS:
        assert word not in text, (path, word)
    main = page[page.index('<main id="main"'):page.index("</main>")]
    assert 'class="panel preview' in main and 'data-view="' + path + '"' in main
    # Static: nothing acts and nothing is loaded; theme.js is the page's one script.
    for tag in ("<form", "<input", "<iframe", "<img", "<script", "<style", "<a "):
        assert tag not in main.lower(), (path, tag)
    assert all(BUTTON.fullmatch(b) for b in re.findall(r"<button\b.*?</button>", main)), path
    assert re.findall(r"<script\b[^>]*>", page, re.I) == ['<script src="/static/theme.js">']
    assert not re.search(r"\sstyle\s*=|\son[a-z]+\s*=|https?:", main, re.I), path
    assert r.headers["content-security-policy"] == home_app.CSP


@pytest.mark.parametrize("name", PREVIEW_TEMPLATES)
def test_no_preview_template_can_act(name):
    """A preview's controls are disabled buttons: no form, no action, no link, no handler."""
    text = (TEMPLATES / name).read_text()
    lower = text.lower()
    for word in ("<form", " action=", "formaction", "onclick", "<script", "fetch("):
        assert word not in lower, (name, word)
    for tag in re.findall(r"<button\b[^>]*>", text):
        assert "href=" not in tag and " name=" not in tag and 'type="submit"' not in tag, tag
    assert not re.search(r"<a\b[^>]*>(?:(?!</a>).)*<button", text, re.S), name
    assert all(BUTTON.fullmatch(b) for b in re.findall(r"<button\b.*?</button>", text, re.S))
    assert "{{ sample }}" in text, name


@pytest.mark.parametrize("name", PREVIEW_TEMPLATES)
def test_no_preview_draws_a_health_state(name):
    """A preview's dot is its own dashed grey state, never a light's green, amber or red."""
    text = (TEMPLATES / name).read_text()
    for state in ("green", "amber", "red", "none", "checking", "stale"):
        assert f'data-state="{state}"' not in text, (name, state)
    assert set(re.findall(r'data-state="([a-z]+)"', text)) <= {"preview"}, name
    assert '.dot[data-state="preview"]{background:transparent;border:1.5px dashed var(--idle)}' \
        in CSS


def test_every_rendered_preview_panel_has_the_preview_dot(home):
    client, collector, _, _ = home
    run_round(collector)
    for path in home_app.PREVIEWS:
        page = client.get(path).text
        bodies = re.findall(r'<section class="panel preview[^"]*"[^>]*>(.*?)</section>', page, re.S)
        assert bodies, path
        for body in bodies:
            assert set(re.findall(r'data-state="([a-z]+)"', body)) == {"preview"}, (path, body)


@pytest.mark.parametrize("view, key", sorted(COUNTS))
def test_a_stated_count_is_the_count_listed(home, view, key):
    client, collector, _, _ = home
    run_round(collector)
    body = panel_of(client.get(view).text, key)
    n = COUNTS[(view, key)]
    rows = re.search(r'<ul class="rows">(.*?)</ul>', body, re.S).group(1)
    assert rows.count("<li>") == n, (view, key)
    sub = re.search(r'<span class="sub push">([^<]*)</span>', body).group(1)
    assert re.search(rf"\b{n}\b", sub), (view, key, sub)


def test_the_preview_styles_use_only_the_theme_tokens():
    """The W24 rules colour nothing directly: every colour is a token that both themes set
    (tests/unit/test_bphome_look.py checks the pairs), so light and dark both hold."""
    start = CSS.index("/* W24: the mocked views")
    rules = CSS[start:]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|(?<![-\w])(?:white|black)(?![-\w])",
                         rules), rules
    assert "  .preview .rows .src{width:84px}" in re.search(
        r"@media \(max-width:820px\)\{(.*?)\n\}", CSS, re.S).group(1)
    for selector in (".sample{", ".chip{", '.chip[data-kind="hold"]{', '.chip[data-kind="blue"]{',
                     ".btn{", '.btn[data-kind="go"]{', ".preview .rows li{", ".frames{", ".mock{",
                     ".btn:disabled{", '.btn[data-kind="go"]:disabled{'):
        assert selector in rules, selector
    assert "background:var(--hold-wash);color:var(--hold)" in rules
    assert "background:var(--blue-deep);border-color:var(--blue-deep);color:var(--paper)" in rules


def test_every_grid_span_a_preview_uses_is_defined():
    """A panel's span (c4 ... c12) is a rule of the grid, wide and narrow; an undefined one
    would squeeze the panel into one column."""
    narrow = re.search(r"@media \(max-width:1100px\)\{(.*?)\n\}", CSS, re.S).group(1)
    for name in PREVIEW_TEMPLATES:
        for span in set(re.findall(r'class="panel preview (c\d+)"', (TEMPLATES / name).read_text())):
            assert f".{span}{{grid-column:span {span[1:]}}}" in CSS, (name, span)
            assert span == "c12" or re.search(rf"\.{span}\b[^{{]*\{{grid-column:span 12\}}",
                                              narrow), (name, span)


def test_no_sample_data_is_left_outside_the_two_previews(home):
    """Only PRD and Design are mocked up. Every other page shows records, or says what is not
    connected: no preview label, no preview panel."""
    client, collector, _, _ = home
    run_round(collector)
    for path, _ in home_app.NAV:
        if path in home_app.PREVIEWS or path in home_app.FRAMES:
            continue
        page = client.get(path).text
        assert LABEL not in page and 'class="sample"' not in page, path
        assert 'data-state="preview"' not in page and "panel preview" not in page, path
    assert not list(TEMPLATES.glob("preview_*.html"))


def test_the_real_lights_on_system_stand_before_the_rest(home):
    """The System panel is the lights alone, every one from the collector, as the overview
    shows them; the task outcomes and the activity feed come after it and draw no light."""
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/system").text
    lights = lights_of(page)
    assert set(lights) == set(NAMES) and page.count('<li class="light" ') == len(NAMES)
    compact = lights_of(client.get("/").text)
    for name in NAMES:
        for field in ("state", "word", "reason"):
            assert lights[name][field] == compact[name][field], (name, field)
    system = re.search(r'<section class="panel" data-panel="system">(.*?)</section>', page,
                       re.S).group(1)
    assert "preview" not in system and LABEL not in system and "sample" not in system
    assert page.index('data-panel="system"') < page.index('data-panel="outcomes"') \
        < page.index('id="activity"')
    rest = page[page.index('id="activity"'):]
    for word in ("<form", " action=", "formaction", "onclick", "<button", "<input", "<script",
                 'class="light"', 'class="reason"'):
        assert word not in rest.lower(), word


@pytest.mark.parametrize("name", PREVIEW_TEMPLATES)
def test_a_dollar_figure_is_a_value_never_a_spend(name):
    """The owner's rule: a dollar figure is a value, the notional API cost avoided; never a
    spend, a bill or a budget."""
    text = (TEMPLATES / name).read_text().lower()
    for word in ("budget", "cap used", "spend", "bill"):
        assert word not in text, (name, word)
    if "$" in text:
        assert "avoided" in text, name
