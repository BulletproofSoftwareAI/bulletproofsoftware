"""The Compliance light, panel and view (Task 2.3; plan Revisions 4 and 8; docs/dashboard.md).

bpcd runs in its own container, so the System panel has its light, filled from the
compliance container's gateway (compliance:8099, /healthz/services), whose one entry is the
gateway's verdict: bpcd's own check (the ledger readable and its newest checkpoint's
signature valid, the summary gate on, timestamping off) and the relay probe.

The overview's Compliance panel is live the way the Documentation panel is: it shows that
light, in full (its reason carries the project and record counts), and says where controls
with current evidence and open gates will appear. The figures behind them come from
bpcd's read-only GET /v1/summary, and the home app holds no summary token in this build (no
shared-secrets row gives it one), so it shows no figure of its own and no sample data. The
view at /compliance stays the home app's page: bpcd's portal refuses to be framed
(frame-ancestors 'none', X-Frame-Options: DENY at v0.1.0.dev11), so it says so, not
"not installed".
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

OK = ("compliance: ok: ledger readable, checkpoint size 0, 1 project(s), 0 record(s), "
      "summary gate on, timestamping off")
DOWN = "compliance: not running: exited with code 2; restarted 3 times; next start in 8 s"
FIX = "Run docker compose logs compliance to see why, then docker compose up -d compliance"


def panels(html: str) -> dict[str, str]:
    return dict(re.findall(r'<section class="panel(?: [a-z0-9 -]+)?" data-panel="([a-z-]+)"'
                           r'[^>]*>(.*?)</section>', html, re.S))


def answer(result: Result) -> dict:
    return {"compliance": result}


def test_home_shows_compliance(home):
    """Plan Revision 4 (Milestone 2) and Revision 8, call 6: the System panel and the
    overview's System card show the Compliance light, from compliance's own container's
    gateway, with bpcd's check reason (timestamping off is part of it) and the word beside
    the colour, in its uid order (7103 metrics-engine, 7104 compliance, 7105 docs-portal).
    tests/container/test_compliance.py checks the same on the running stack."""
    client, collector, _, fakes = home
    fakes["compliance"].answer = answer(Result("green", OK))
    run_round(collector)
    for path in ("/", "/system"):
        page = client.get(path).text
        light = lights_of(page)["compliance"]
        assert (light["state"], light["word"], light["reason"]) == ("green", "Healthy", OK), path
        assert '<span class="name">Compliance</span>' in light["body"], path
        assert "timestamping off" in light["reason"], path
        assert "Fix: " not in light["body"], path
        order = re.findall(r'data-light="([a-z0-9-]+)"', page)
        assert order.index("compliance") == order.index("metrics-engine") + 1, path
        assert order.index("docs-portal") == order.index("compliance") + 1, path
    spec = BY_NAME["compliance"]
    assert (spec.label, spec.source, spec.fix) == ("Compliance", "compliance", FIX)
    assert probes.gateway_target("compliance") == ("compliance", 8099)
    assert "compliance" in NAMES


def test_compliance_light_red_with_the_gateway_s_reason_and_its_fix(home):
    client, collector, _, fakes = home
    run_round(collector)
    before = lights_of(client.get("/").text)
    fakes["compliance"].answer = answer(Result("red", DOWN))
    run_round(collector)
    lights = lights_of(client.get("/system").text)
    light = lights["compliance"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", DOWN)
    assert f'<span class="fix">Fix: {FIX}</span>' in light["body"]
    for name in set(NAMES) - {"compliance"}:
        assert lights[name]["word"] == before[name]["word"] == "Healthy", name
    # /healthz is one line, names only (Milestone 3, open call 10); the reason is on
    # System, asserted above.
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.text == "healthz: 19 of 20 services healthy; not healthy: compliance\n"


def test_compliance_panel_shows_bpcd_live_and_no_figure_of_its_own(home):
    client, collector, clock, fakes = home
    fakes["compliance"].answer = answer(Result("green", OK))
    run_round(collector)
    panel = panels(client.get("/").text)["compliance"]
    assert '<span class="dot" data-state="green" aria-hidden="true"></span>' in panel
    assert '<span class="word" data-state="green">Healthy</span>' in panel
    assert f'<span class="reason">{OK}</span>' in panel
    assert f"Checked: {home_app.when(clock.t)}" in panel
    assert home_app.COMPLIANCE_GAP in htmllib.unescape(panel)
    assert 'href="/compliance"' in panel
    assert "Not installed" not in panel and "Not connected" not in panel
    # The only figures are the light's own (its reason and its time).
    gap = htmllib.unescape(re.sub(r"<[^>]+>", " ", panel.split('<p class="gap">')[1]))
    assert not re.search(r"\d", gap), gap
    word = [p for p in home_app.PANELS if p[0] == "compliance"][0][2]
    assert word is None and home_app.LIVE_PANELS["compliance"] == "compliance"


def test_compliance_panel_isolated_when_source_down(home):
    """test_panel_isolated_when_source_down for this panel: bpcd down turns the panel red
    with its reason, the last good time and a fix line; the other panels stay as they were."""
    client, collector, clock, fakes = home
    fakes["compliance"].answer = answer(Result("green", OK))
    run_round(collector)
    good_at = clock.t
    before = panels(client.get("/").text)
    clock.t += 10
    fakes["compliance"].answer = answer(Result("red", DOWN))
    run_round(collector)
    after = panels(client.get("/").text)
    panel = after["compliance"]
    assert '<span class="word" data-state="red">Down</span>' in panel
    assert f'<span class="reason">{DOWN}</span>' in panel
    assert f"Last good: {home_app.when(good_at)}" in panel
    assert f"Fix: {FIX}" in panel
    # Another live panel (Documentation) shows its own light's check time, which every
    # round moves on; the rest of it must not change.
    checked = re.compile(r"Checked: [^<]*")
    for key in set(before) - {"compliance", "system"}:
        assert checked.sub("", after[key]) == checked.sub("", before[key]), key


def test_compliance_panel_never_shows_stale_as_live(home):
    client, collector, clock, fakes = home
    fakes["compliance"].answer = answer(Result("green", OK))
    run_round(collector)
    clock.t += 31
    panel = panels(client.get("/").text)["compliance"]
    assert '<span class="word" data-state="stale">Stale</span>' in panel
    assert "Healthy" not in panel and OK not in panel


def test_compliance_view_frames_bpcd_s_portal(home):
    """W12 (2026-11-23): /compliance frames bpcd's portal from the front door's
    /compliance/ (signed in by the home app's X-Bp-Identity), with a link to open it in its
    own tab; no sandbox attribute (it could not contain a same-origin page: docs/trust.md,
    "W12: one origin"); no "not in this frame" word is left."""
    client, collector, _, _ = home
    run_round(collector)
    response = client.get("/compliance")
    assert response.status_code == 200
    view = response.text
    assert "<h1>Compliance</h1>" in view
    assert ('<iframe class="component" src="/compliance/" title="Compliance" '
            'referrerpolicy="same-origin"></iframe>') in view
    assert "sandbox=" not in view
    assert '<a class="open" href="/compliance/" target="_blank" rel="noopener">' in view
    assert "Not in this frame yet" not in view and "Not installed in this build" not in view


def test_no_compliance_value_reaches_the_home_app_or_a_page(home, secrets_dir):
    """The home app's directory holds no compliance value (compose rules pin that), and with
    bpcd live no value under /secrets/bphome appears on the panel or the view."""
    assert not [p for p in secrets_dir.iterdir() if "compliance" in p.name]
    client, collector, _, fakes = home
    fakes["compliance"].answer = answer(Result("green", OK))
    run_round(collector)
    page = client.get("/").text + client.get("/compliance").text
    for value in secret_values(secrets_dir):
        assert value not in page
