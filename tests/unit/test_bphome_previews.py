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
PREVIEW_TEMPLATES = ("prd.html", "design.html", "codehardener.html", "economics.html",
                     "preview_activity.html", "preview_codehardener.html",
                     "preview_economics.html", "preview_services.html")
# The System view's service cards (one template, included by system.html), each under its
# service's own anchor, the name of its light.
SERVICE_CARDS = ("runtime-security", "metrics-engine", "event-router", "a2a-gateway")
# The parts the previews share (the score, on the view and the overview's panel).
PREVIEW_PARTS = ("preview_score.html", "preview_value.html", "preview_feed.html")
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
    "/codehardener": ("Security score", "Quality score", "All 4 projects · up 5 since the last scan",
                      "Critical", "Open findings", "High and medium · 6 of 11 shown",
                      "Webhook handler accepts requests without checking the signature header",
                      "harbor-checkout", "Recent scans", "Scan now"),
    "/economics": ("Value delivered this month", "$212", "notional API cost avoided this month",
                   "Local model", "By project", "Share of this month's value delivered",
                   "Notional API cost avoided, by agent", "4 agents · $212 avoided in all",
                   "Tasks this month", "Anomalies"),
}
# (view, panel): the count its header states, which is the number of rows its first list has.
COUNTS = {("/prd", "prd-documents"): 3, ("/prd", "prd-receipts"): 8,
          ("/design", "design-review"): 3, ("/design", "design-components"): 4,
          ("/codehardener", "ch-findings"): 6, ("/codehardener", "ch-projects"): 4,
          ("/codehardener", "ch-scans"): 4, ("/economics", "econ-agents"): 4,
          ("/system", "svc-runtime-security"): 5, ("/system", "svc-a2a-gateway"): 4}


def panel_of(page: str, key: str) -> str:
    m = re.search(rf'<section class="panel preview [a-z0-9 ]+"(?: id="[a-z0-9-]+")? '
                  rf'data-panel="{key}"[^>]*>(.*?)</section>', page, re.S)
    assert m, key
    return m.group(1)


def test_the_label_is_the_exact_text_with_a_middle_dot():
    assert home_app.PREVIEW == LABEL and "·" in home_app.PREVIEW
    assert set(SAMPLES) == set(home_app.PREVIEWS)
    assert set(home_app.PREVIEWS.values()) | set(home_app.PANEL_PREVIEWS.values()) | {
        "preview_services.html"} == set(PREVIEW_TEMPLATES)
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
    assert re.findall(r"<script\b[^>]*>", page) == ['<script src="/static/theme.js">']
    assert not re.search(r"\sstyle\s*=|\son[a-z]+\s*=|https?:", main, re.I), path
    assert r.headers["content-security-policy"] == home_app.CSP


@pytest.mark.parametrize("name", PREVIEW_TEMPLATES + PREVIEW_PARTS)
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
    assert "{{ sample }}" in text or name in PREVIEW_PARTS, name


@pytest.mark.parametrize("name", PREVIEW_TEMPLATES + PREVIEW_PARTS)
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
    for path in ("/", "/system", *home_app.PREVIEWS):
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


def test_the_code_hardener_figures_agree(home):
    """The severities add up to the projects' open findings; high and medium are the findings
    the list draws from; the score is the projects' mean."""
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/codehardener").text
    sev = dict((k, int(n)) for n, k in re.findall(r"<b>(\d+)</b><span>([A-Za-z]+)</span>", page))
    assert sev == {"Critical": 0, "High": 2, "Medium": 9, "Low": 23}
    projects = panel_of(page, "ch-projects")
    opened = [int(n) for n in re.findall(r'<span class="meta">(\d+) open</span>', projects)]
    scores = [int(n) for n in re.findall(r">Score (\d+)</span>", projects)]
    assert sum(opened) == sum(sev.values()) and f"{sum(opened)} open findings" in projects
    assert f"of {sev['High'] + sev['Medium']} shown" in panel_of(page, "ch-findings")
    assert sum(scores) / len(scores) == 88 and '<div class="ring" data-score="88"' in page


def test_every_grid_span_a_preview_uses_is_defined():
    """A panel's span (c4 ... c12) is a rule of the grid, wide and narrow; an undefined one
    would squeeze the panel into one column."""
    narrow = re.search(r"@media \(max-width:1100px\)\{(.*?)\n\}", CSS, re.S).group(1)
    for name in PREVIEW_TEMPLATES + PREVIEW_PARTS:
        for span in set(re.findall(r'class="panel preview (c\d+)"', (TEMPLATES / name).read_text())):
            assert f".{span}{{grid-column:span {span[1:]}}}" in CSS, (name, span)
            assert span == "c12" or re.search(rf"\.{span}\b[^{{]*\{{grid-column:span 12\}}",
                                              narrow), (name, span)


def test_the_economics_figures_agree(home):
    """The agents' values add up to the month's figure and their tasks to the month's tasks;
    the local and subscription shares are those tasks' shares; every meter is drawn to the
    share it states, by a rule of the stylesheet (no style attribute)."""
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/economics").text
    value = int(re.search(r'<span class="big">\$(\d+)</span>', page).group(1))
    agents = panel_of(page, "econ-agents")
    assert sum(int(n) for n in re.findall(r'<span class="when">\$(\d+)</span>', agents)) == value
    tasks = sum(int(n) for n in re.findall(r'<span class="meta">(\d+) tasks</span>', agents))
    figures = dict(re.findall(r"<dt>([^<]+)</dt><dd><b>(\d+)</b>", page))
    assert int(figures["Tasks"]) == tasks == 250
    local, sub = int(figures["On the local model"]), int(figures["On the subscription"])
    assert local + sub == tasks and f"<b>{local}</b>{round(100 * local / tasks)}%" in page
    meters = re.findall(r'<div class="meter"><i data-kind="[a-z]+" data-w="(\d+)"></i></div>'
                        r'<span class="num">(\d+)%</span>', page)
    assert len(meters) == page.count('<div class="meter">') == 6
    for drawn, said in meters:
        assert drawn == said and f'.meter i[data-w="{drawn}"]{{width:{drawn}%}}' in CSS, drawn
    assert ("68", "68") in meters and ("32", "32") in meters


# The overview's mocked-up panels: a few lines of each, and what they said before W24.
PANEL_SAMPLES = {
    "activity": ("Will list what every part of BPS.ai did, latest first.",
                 "Scan of harbor-checkout: no new critical findings", "Payments, rev. 3 approved",
                 "Routed 22 tasks to the local model"),
    "codehardener": ("Quality score", "All 4 projects · up 5 since the last scan", "Critical"),
    "economics": ("$212", "notional API cost avoided this month",
                  "68% of tasks ran on the local model · no anomalies"),
}


@pytest.mark.parametrize("key", sorted(PANEL_SAMPLES))
def test_an_overview_panel_shows_sample_data_under_the_label(home, key):
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/").text
    assert set(PANEL_SAMPLES) == set(home_app.PANEL_PREVIEWS)
    body = panel_of(page, key)
    assert body.count(f'<span class="sample">{LABEL}</span>') == 1, key
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", body))
    for line in PANEL_SAMPLES[key]:
        assert line in text, (key, line)
    for word in OLD_WORDS:
        assert word not in text, (key, word)
    for tag in ("<form", "<button", "<input", "<iframe", "<img", "<script", "<style"):
        assert tag not in body.lower(), (key, tag)
    # Its full view is the mocked view, with the same figures.
    if key in home_app.OPENS:
        assert f'<a class="open" href="{home_app.OPENS[key]}"' in body
        view = client.get(home_app.OPENS[key]).text
        for line in PANEL_SAMPLES[key][:2]:
            assert line in htmllib.unescape(view), (key, line)
    # Nothing else on the overview is labelled a preview.
    assert page.count(f'<span class="sample">{LABEL}</span>') == len(home_app.PANEL_PREVIEWS)


def test_each_service_card_on_system_has_its_anchor_and_the_label(home):
    """The owner's ruling W24, on the System view: runtime-security, metrics-engine,
    event-router and a2a-gateway each have a mocked-up card under its light's own name as an
    anchor, labelled; the overview's Activity panel opens onto the event-router card."""
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/system").text
    for name in SERVICE_CARDS:
        assert page.count(f'id="{name}"') == 1, name
        body = panel_of(page, f"svc-{name}")
        assert re.search(rf'<section class="panel preview c6" id="{name}" data-panel="svc-{name}"',
                         page), name
        assert body.count(f'<span class="sample">{LABEL}</span>') == 1, name
        # The card is for a real service: its light is on this page.
        assert f'<li class="light" data-light="{name}" ' in page, name
    # One label on the section that holds the cards, one on each card.
    assert page.count(f'<span class="sample">{LABEL}</span>') == len(SERVICE_CARDS) + 1
    for name in SERVICE_CARDS:
        heading = re.search(rf'<h2 id="svc-{name}-title">([^<]+)</h2>', page).group(1)
        assert heading.endswith(", preview"), heading
    feed = panel_of(page, "svc-event-router")
    overview = client.get("/").text
    activity = panel_of(overview, "activity")
    assert '<a class="open" href="/system#event-router" aria-label="Open Activity">Open</a>' \
        in activity
    rows = re.search(r'<ul class="rows">.*?</ul>', activity, re.S).group(0)
    assert rows in feed and rows.count("<li>") == 7


def test_the_real_lights_on_system_are_unchanged_by_the_cards(home):
    """The System panel is the lights alone, every one from the collector, as the overview
    shows them; the cards come after it and after the outcomes row, and draw no light."""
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
        < page.index('id="runtime-security"')
    cards = page[page.index('id="runtime-security"'):]
    for word in ("<form", " action=", "formaction", "onclick", "<button", "<input", "<script",
                 'class="light"', 'class="reason"'):
        assert word not in cards.lower(), word


def test_the_metrics_engine_card_figures_agree(home):
    """Each agent's bar is its tasks against the busiest agent's; the tasks and the values add
    up to the card's own totals."""
    client, collector, _, _ = home
    run_round(collector)
    body = panel_of(client.get("/system").text, "svc-metrics-engine")
    bars = re.findall(r'<span>([A-Za-z ]+)</span><div class="meter"><i data-kind="blue" '
                      r'data-w="(\d+)"></i></div><span class="num">(\d+) · \$(\d+)</span>', body)
    assert len(bars) == 4
    busiest = max(int(tasks) for _, _, tasks, _ in bars)
    for agent, drawn, tasks, _ in bars:
        assert int(drawn) == round(100 * int(tasks) / busiest), agent
        assert f'.meter i[data-w="{drawn}"]{{width:{drawn}%}}' in CSS, drawn
    total = sum(int(t) for _, _, t, _ in bars)
    value = sum(int(v) for _, _, _, v in bars)
    assert f"Sample: last 7 days · {total} tasks · ${value} avoided" in body


def test_the_service_previews_are_a_section_of_their_own_after_the_real_lights(home):
    """The four cards stand in one section after the lights and the task outcomes, headed as
    what the services will show and saying the figures are fictional; no line asks the owner
    for anything, since the real Needs-you panel and approvals say what waits."""
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/system").text
    m = re.search(r'<section class="preview-group" aria-labelledby="svc-previews-title">(.*)'
                  r"</section>\s*</main>", page, re.S)
    assert m, page[-3000:]
    group = m.group(1)
    assert '<h2 id="svc-previews-title">What these services will show</h2>' \
        f'<span class="sample">{LABEL}</span>' in group
    assert "The figures below are fictional sample data. The lights above are this stack's " \
        "real state." in htmllib.unescape(group)
    assert page.index('data-panel="outcomes"') < page.index('class="preview-group"')
    for name in SERVICE_CARDS:
        assert f'id="{name}"' in group, name
    for path in ("/system", "/"):
        text = htmllib.unescape(re.sub(r"<[^>]+>", " ", client.get(path).text))
        for line in ("asked you", "your approval"):
            assert line not in text, (path, line)


@pytest.mark.parametrize("name", PREVIEW_TEMPLATES + PREVIEW_PARTS)
def test_a_dollar_figure_is_a_value_never_a_spend(name):
    """The owner's rule: a dollar figure is a value, the notional API cost avoided; never a
    spend, a bill or a budget."""
    text = (TEMPLATES / name).read_text().lower()
    for word in ("budget", "cap used", "spend", "bill"):
        assert word not in text, (name, word)
    if "$" in text:
        assert "avoided" in text, name


def test_the_projects_shares_of_value_add_up(home):
    client, collector, _, _ = home
    run_round(collector)
    body = panel_of(client.get("/economics").text, "econ-projects")
    shares = [int(n) for n in re.findall(r'<span class="num">(\d+)%</span>', body)]
    assert sum(shares) == 100 and len(shares) == 4
