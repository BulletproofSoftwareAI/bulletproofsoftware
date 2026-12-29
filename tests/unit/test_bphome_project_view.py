"""The Project view, /project (the owner's ruling W12, 2026-11-23): the current run in full,
from the same exporter summary as the overview's band, with the run's open decisions. Every
value is untrusted text (Task 1.8, call 15): escaped, redacted, never a link."""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import (home, home_app, run_round, secret_values,  # noqa: E402,F401
                         secrets_dir)
from test_bphome_band import CONTROL, HOSTILE, scan, seed  # noqa: E402
from test_project_state import put  # noqa: E402

from bphome.project import normalize  # noqa: E402


def decisions_of(page: str) -> str:
    m = re.search(r'<section class="panel view" data-view="/project" data-panel="decisions"'
                  r'[^>]*>(.*?)</section>', page, re.S)
    assert m, page[:2000]
    return m.group(1)


def run_with(tmp_path, clock, **fields) -> None:
    put(tmp_path, "proj", {"project_name": "Demo", "current_step": "Build", **fields},
        mtime=clock.t)


def test_the_project_view_is_the_band_plus_the_open_decisions(home, tmp_path):
    client, collector, clock, _ = home
    run_with(tmp_path, clock, verification_status={f"g{i}": "pass" for i in range(10)},
             open_decisions=["Pick a database",
                             {"id": "D1", "question": "Which region?", "status": "open",
                              "owner": "Marc", "blocking": True}])
    seed(home, scan(tmp_path))
    run_round(collector)
    page = client.get(home_app.PROJECT_PATH)
    assert page.status_code == 200
    text = page.text
    assert "<h1>Demo</h1>" in text and 'aria-current="page"' in text
    assert "Not installed in this build" not in text and "does not include it yet" not in text
    # The band in full: every gate the run records (ten), not a placeholder.
    assert 'data-panel="project" data-state="run"' in text
    assert all(f'<span class="gname">G{i}</span>' in text for i in range(10))
    panel = html.unescape(decisions_of(text))
    assert "Pick a database" in panel and "Which region?" in panel and "D1 · Status: open." in panel
    assert "Status: open." in panel and "Owner: Marc." in panel and "Blocks the run." in panel
    assert 'data-blocking="true"' in decisions_of(text)


@pytest.mark.parametrize("decisions, word", [(None, "None recorded"), ([], "Nothing open")])
def test_a_run_without_decisions_says_so(home, tmp_path, decisions, word):
    client, collector, clock, _ = home
    run_with(tmp_path, clock, **({} if decisions is None else {"open_decisions": decisions}))
    seed(home, scan(tmp_path))
    run_round(collector)
    assert f">{word}</span>" in decisions_of(client.get("/project").text)


def test_without_a_run_the_view_says_where_decisions_come_from(home):
    client, collector, _, _ = home
    run_round(collector)
    panel = decisions_of(client.get("/project").text)
    assert ">No run</span>" in panel and "Start a project in the Terminal" in panel


def test_more_decisions_than_shown_are_counted(home, tmp_path):
    """50 are shown: since the page became the project status page (1.0.8) it takes them from
    the summary's progress, and from the band's 24 only with an older exporter."""
    client, collector, clock, _ = home
    run_with(tmp_path, clock, open_decisions=[f"decision {i}" for i in range(56)])
    seed(home, scan(tmp_path))
    run_round(collector)
    panel = decisions_of(client.get("/project").text)
    assert panel.count("<li") == 50
    assert "records 6 more decisions than shown" in panel


def test_decisions_are_untrusted_text(home, tmp_path, secrets_dir):
    client, collector, clock, _ = home
    secret = secret_values(secrets_dir)[0]
    text = HOSTILE + CONTROL + secret + "y" * 400
    run_with(tmp_path, clock, open_decisions=[text, {"id": text, "question": text,
                                                       "status": text, "owner": text}])
    seed(home, scan(tmp_path))
    run_round(collector)
    page = client.get("/project").text
    panel = decisions_of(page)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in panel
    lower = panel.lower()
    assert "<script" not in lower and "<img" not in lower and "<a " not in lower
    assert secret not in page and "[redacted]" in panel
    assert "y" * 300 not in html.unescape(panel)
    hrefs = re.findall(r'href="([^"]*)"', page)
    assert hrefs and not [h for h in hrefs if not h.startswith(("/", "#main"))], hrefs


@pytest.mark.parametrize("decision", [["a string"], [{"text": "x", "blocking": "yes"}],
                                      [{"text": 3}]])
def test_a_malformed_decision_from_the_exporter_is_refused(decision):
    doc = {"schema": "bp-project-state/1", "other_runs": 0, "more_runs": False, "skipped": [],
           "skipped_total": 0,
           "current": {"folder": "p", "updated_at": 1.0, "tasks": {}, "decisions": decision}}
    with pytest.raises(ValueError):
        normalize(doc, [])


def test_an_exporter_without_decisions_is_still_read():
    """The fields are additive within bp-project-state/1: an older exporter's summary is read,
    and the view then says no decisions are recorded."""
    doc = {"schema": "bp-project-state/1", "other_runs": 0, "more_runs": False, "skipped": [],
           "skipped_total": 0, "current": {"folder": "p", "updated_at": 1.0, "tasks": {}}}
    cur = normalize(doc, [])["current"]
    assert cur["decisions"] is None and cur["decisions_total"] == 0


@pytest.mark.parametrize("decisions", [{"not": "a list"}, [1, 2]])
def test_decisions_out_of_form_are_not_said_to_be_none(home, tmp_path, decisions):
    """Review w12a r1, LOW 3: a state file whose open_decisions the exporter cannot read says
    so, with the exporter's problem line in the band, never "no open decisions"."""
    client, collector, clock, _ = home
    run_with(tmp_path, clock, open_decisions=decisions)
    seed(home, scan(tmp_path))
    run_round(collector)
    page = client.get("/project").text
    panel = decisions_of(page)
    assert ">Not readable</span>" in panel and "None recorded" not in panel
    assert "open_decisions: not in the kernel schema" in html.unescape(page)


def test_the_page_is_named_project_when_no_run_is_shown(home, tmp_path):
    client, collector, _, _ = home
    assert "<h1>Project</h1>" in client.get("/project").text  # before the first answer
    seed(home, scan(tmp_path))
    run_round(collector)
    assert "<h1>Project</h1>" in client.get("/project").text  # no run


def test_the_page_s_name_is_the_run_s_text_never_markup(home, tmp_path):
    client, collector, clock, _ = home
    run_with(tmp_path, clock)
    put(tmp_path, "proj", {"project_name": "<b>shop</b>"}, mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    assert "<h1>&lt;b&gt;shop&lt;/b&gt;</h1>" in client.get("/project").text
