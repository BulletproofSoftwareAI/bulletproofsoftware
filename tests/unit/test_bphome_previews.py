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
from test_bphome import home, home_app, run_round, secrets_dir  # noqa: E402,F401

REPO_ROOT = Path(__file__).resolve().parents[2]
CSS = (REPO_ROOT / "home" / "bphome" / "static" / "bphome.css").read_text()
TEMPLATES = REPO_ROOT / "home" / "bphome" / "templates"
LABEL = "Preview · sample data"
# Every template that draws a preview, named here so none is missed.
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
    m = re.search(rf'<section class="panel preview [a-z0-9 ]+" data-panel="{key}"[^>]*>(.*?)'
                  r"</section>", page, re.S)
    assert m, key
    return m.group(1)


def test_the_label_is_the_exact_text_with_a_middle_dot():
    assert home_app.PREVIEW == LABEL and "·" in home_app.PREVIEW
    assert set(SAMPLES) == set(home_app.PREVIEWS)
    assert set(home_app.PREVIEWS.values()) <= set(PREVIEW_TEMPLATES)
    for path in home_app.PREVIEWS:
        assert path in dict(home_app.NAV), path
        assert path not in home_app.VIEW_WORDS and path not in home_app.ABSENT, path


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
    assert re.findall(r"<script\b[^>]*>", page) == ['<script src="/static/theme.js">']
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
                     ".btn{", '.btn[data-kind="go"]{', ".preview .rows li{", ".frames{", ".mock{"):
        assert selector in rules, selector
    assert "background:var(--hold-wash);color:var(--hold)" in rules
    assert "background:var(--blue-deep);border-color:var(--blue-deep);color:var(--paper)" in rules
