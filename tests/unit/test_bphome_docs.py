"""The Documentation panel and view (Task 2.10; docs/dashboard.md, "The panels").

docs-portal v0.2.7 serves HTML only: its one JSON route is /healthz. The panel's
source today is the portal's own function check (data/check: the token gate and the
/work listing), which reaches the home app through docs-portal's own container's
gateway (/healthz/services, plan Revision 8), the same cache the System light reads. So the panel shows what is true now:
the portal's state in a word, its reason line, when it was checked, the last good
time and a fix line when it is not green, and "stale" after 30 s. Recently changed
documents, counts per project and search need the JSON list and search routes in
bulletproof-docs-portal (the gap; a change for that repository), so the panel says
where they will appear and shows no sample data. Since Task 3.4 the home app holds a
copy of docs-portal's token, which it gives only to Caddy, on /auth/docs-portal, for the
request Caddy relays to the portal (docs/trust.md); no page carries it.

The view at /docs stays the home app's page: the portal's pages use root-absolute
links and refuse to be framed (frame-ancestors 'none'), so they cannot open inside
this frame yet; the view says that, not "not installed".
"""

from __future__ import annotations

import html as htmllib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import (NAMES, Result, home, home_app, lights_of, run_round,  # noqa: E402,F401
                         secret_values, secrets_dir)

from bphome import probes  # noqa: E402
from bphome.lights import BY_NAME  # noqa: E402

OK = "docs-portal: ok: token enforced; 2 projects with documentation in /work"
DOWN = "docs-portal: GET / answered 500: the portal cannot list /work"
FIX = ("Run docker compose logs docs-portal to see why, then docker compose up -d "
       "docs-portal")


def panels(html: str) -> dict[str, str]:
    return dict(re.findall(r'<section class="panel(?: [a-z0-9 -]+)?" data-panel="([a-z-]+)"'
                           r'[^>]*>(.*?)</section>', html, re.S))


def answer(docs: Result) -> dict:
    """docs-portal's own source (one light per container) answers for its one light."""
    return {"docs-portal": docs}


def test_home_shows_docs_portal(home):
    """Plan Revision 4 (Milestone 2) and Revision 8, call 6: the System panel and the
    overview's System card show the Documentation portal light, filled from docs-portal's
    own container's gateway (docs-portal:8099), with the check's reason and the word beside
    the colour, in its place after event-router. tests/container/test_docs_portal.py
    (test_home_shows_docs_portal) checks the same against the running stack."""
    client, collector, _, fakes = home
    fakes["docs-portal"].answer = answer(Result("green", OK))
    run_round(collector)
    for path in ("/", "/system"):
        page = client.get(path).text
        light = lights_of(page)["docs-portal"]
        assert (light["state"], light["word"], light["reason"]) == ("green", "Healthy", OK), path
        assert '<span class="name">Documentation portal</span>' in light["body"], path
        assert "Fix: " not in light["body"], path
        order = re.findall(r'data-light="([a-z0-9-]+)"', page)
        # The service lights follow their uid order (7100 event-router, 7101 a2a-gateway,
        # 7103 metrics-engine, 7104 compliance, 7105 docs-portal), so docs-portal's comes
        # right after compliance's (Task 2.3).
        assert order.index("docs-portal") == order.index("compliance") + 1, path
    spec = BY_NAME["docs-portal"]
    # Its own source, its own container's gateway (no light covers another).
    assert (spec.label, spec.source, spec.fix) == ("Documentation portal", "docs-portal", FIX)
    assert probes.gateway_target("docs-portal") == ("docs-portal", 8099)
    assert "docs-portal" in NAMES


def test_docs_portal_light_red_with_its_reason_and_fix_and_the_rest_unchanged(home):
    client, collector, _, fakes = home
    run_round(collector)
    before = lights_of(client.get("/").text)
    fakes["docs-portal"].answer = answer(Result("red", DOWN))
    run_round(collector)
    lights = lights_of(client.get("/system").text)
    light = lights["docs-portal"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", DOWN)
    assert f'<span class="fix">Fix: {FIX}</span>' in light["body"]
    for name in set(NAMES) - {"docs-portal"}:
        assert lights[name]["word"] == before[name]["word"] == "Healthy", name
    # /healthz is one line, names only (Milestone 3, open call 10); the reason is on
    # System, asserted above.
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.text == "healthz: 17 of 18 services healthy; not healthy: docs-portal\n"


def test_docs_panel_shows_the_portal_live(home):
    client, collector, clock, fakes = home
    fakes["docs-portal"].answer = answer(Result("green", OK))
    run_round(collector)
    panel = panels(client.get("/").text)["docs"]
    assert '<span class="dot" data-state="green" aria-hidden="true"></span>' in panel
    assert '<span class="word" data-state="green">Healthy</span>' in panel
    assert f'<span class="reason">{OK}</span>' in panel
    assert f"Checked: {home_app.when(clock.t)}" in panel
    assert home_app.DOCS_GAP in panel
    assert 'href="/docs"' in panel
    assert "Not installed in this build" not in panel
    assert "Last good" not in panel and "Fix:" not in panel


def test_docs_panel_isolated_when_source_down(home):
    """test_panel_isolated_when_source_down for this panel: the portal down turns the
    panel red with its reason, the last good time and a fix line; the other panels and
    lights stay as they were."""
    client, collector, clock, fakes = home
    fakes["docs-portal"].answer = answer(Result("green", OK))
    run_round(collector)
    good_at = clock.t
    before = panels(client.get("/").text)
    clock.t += 10
    fakes["docs-portal"].answer = answer(Result("red", DOWN))
    run_round(collector)
    after = panels(client.get("/").text)
    panel = after["docs"]
    assert '<span class="word" data-state="red">Down</span>' in panel
    assert f'<span class="reason">{DOWN}</span>' in panel
    assert f"Last good: {home_app.when(good_at)}" in panel
    assert re.search(r'<p class="fix">Fix: \S', panel)
    assert home_app.DOCS_GAP in panel
    # Another live panel (Compliance, Task 2.3) shows its own light's check time, which
    # every round moves on; the rest of it must not change.
    checked = re.compile(r"Checked: [^<]*")
    for key in set(before) - {"docs", "system"}:
        assert checked.sub("", after[key]) == checked.sub("", before[key]), key


def test_docs_panel_never_shows_stale_as_live(home):
    client, collector, clock, fakes = home
    fakes["docs-portal"].answer = answer(Result("green", OK))
    run_round(collector)
    good_at = clock.t
    clock.t += 31
    panel = panels(client.get("/").text)["docs"]
    assert '<span class="word" data-state="stale">Stale</span>' in panel
    assert "Healthy" not in panel and OK not in panel
    assert f"Last good: {home_app.when(good_at)}" in panel


def test_docs_panel_reads_checking_before_the_first_result(home):
    client, _, _, _ = home
    panel = panels(client.get("/").text)["docs"]
    assert '<span class="word" data-state="checking">Checking</span>' in panel
    assert home_app.DOCS_GAP in panel


def test_docs_panel_escapes_the_reason(home):
    client, collector, _, fakes = home
    fakes["docs-portal"].answer = answer(
        Result("red", 'docs-portal: <img src=x onerror="y"> & co'))
    run_round(collector)
    panel = panels(client.get("/").text)["docs"]
    assert "<img" not in panel
    assert "docs-portal: &lt;img src=x onerror=&#34;y&#34;&gt; &amp; co" in panel


def test_docs_view_frames_the_portal(home):
    """W12 (2026-11-23): /docs frames the portal from the front door's /docs/; the sandbox
    allows its PDF and ZIP downloads, and nothing navigates this page."""
    client, collector, _, _ = home
    run_round(collector)
    response = client.get("/docs")
    assert response.status_code == 200
    view = response.text
    assert "<h1>Documentation</h1>" in view
    assert ('<iframe class="component" src="/docs/" title="Documentation" '
            'sandbox="allow-same-origin allow-scripts allow-forms allow-downloads" referrerpolicy="same-origin"></iframe>') in view
    assert "allow-top-navigation" not in view and "allow-popups" not in view
    assert "Not in this frame yet" not in view and "Not installed in this build" not in view


def test_no_docs_portal_token_reaches_a_page(home, secrets_dir):
    """Task 3.4: the home app's directory holds init's copy of docs-portal's token (one
    shared-secrets row, pinned by tests/unit/test_front_door_trust.py), which only the
    /auth/docs-portal answer gives to Caddy. With the portal live, no value under
    /secrets/bphome, that copy included, appears on the panel or the view."""
    copy = secrets_dir / "docs-portal-token"
    copy.write_text("C" * 20 + "-docs-portal-EXAMPLE-val")
    copy.chmod(0o440)
    client, collector, _, fakes = home
    fakes["docs-portal"].answer = answer(Result("green", OK))
    run_round(collector)
    page = client.get("/").text + client.get("/docs").text
    for value in secret_values(secrets_dir):
        assert value not in page
