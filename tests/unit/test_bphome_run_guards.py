"""What holds a run up, on the Project page (home/bphome/project.py, projectpage.py,
templates/project.html): a pause at the token cap with the command that goes on, and the open
must-fix findings that block the release.

The records are made up. The exporter that sends them: test_project_state_run_guards.py.
"""

from __future__ import annotations

import copy
import html
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import home, home_app, run_round, secrets_dir  # noqa: E402,F401
from test_bphome_band import HOSTILE  # noqa: E402
from test_bphome_project_page import drawn, mock, panel, panels, plain  # noqa: E402
from test_bphome_project_status import BASE, NOW, SECRET  # noqa: E402

from bphome.project import normalize  # noqa: E402

COMMAND = "/conductor-dev:conduct resume --token-cap 180M"
PAUSE = {"since": NOW - 3600, "text": "The run used 121.4M of its 120M tokens.", "resume": COMMAND}
FINDING = {"id": "SEC-4", "title": "Sessions never expire", "severity": "HIGH", "phase": "2",
           "gate": "post_ciso"}
MUST_FIX = {"stopped": False, "total": 1, "items": [FINDING]}


def sent(**parts) -> dict:
    """The exporter's answer with these parts of the current run, as it is sent."""
    return {**BASE, "current": {"folder": "shop", "updated_at": NOW - 60, "name": "Shop",
                                "tasks": {}, **parts}}


def run(secrets=(), **parts) -> dict:
    return normalize(sent(**parts), list(secrets))["current"]


def shown(**parts) -> str:
    doc = copy.deepcopy(mock())
    doc["current"].update(run(**parts) and {k: run(**parts)[k] for k in ("pause", "must_fix")})
    return drawn(doc)


# --- checking what the exporter sends ----------------------------------------------------


def test_an_older_exporter_sends_none_of_it():
    assert {k: run()[k] for k in ("pause", "must_fix", "usage")} == \
        {"pause": None, "must_fix": None, "usage": None}


def test_a_good_answer_is_kept_as_it_is():
    use = {"input_tokens": 5, "output_tokens": None, "cost_usd": 1.5}
    out = run(pause=PAUSE, must_fix=MUST_FIX, usage=use)
    assert (out["pause"], out["must_fix"], out["usage"]) == (PAUSE, MUST_FIX, use)


@pytest.mark.parametrize("command", ["another command", COMMAND + " && another", 7,
                                     COMMAND.upper(), COMMAND + "\n"])
def test_a_command_that_is_not_the_resume_command_is_dropped_and_the_pause_stays(command):
    out = run(pause={**PAUSE, "resume": command})
    assert out["pause"] == {**PAUSE, "resume": None}


@pytest.mark.parametrize("pause", ["text", 1, [], {"since": "x"}, {"since": -1}])
def test_a_damaged_pause_is_still_a_pause(pause):
    """The exporter sends one only for a paused run: a broken detail must not hide it."""
    assert run(pause=pause)["pause"] == {"since": None, "text": None, "resume": None}


@pytest.mark.parametrize("found", ["text", 1, [], {"items": 5}, {"items": [5], "total": 1},
                                   {"items": [], "total": -1}])
def test_damaged_findings_leave_the_rest_of_the_run(found):
    out = run(must_fix=found)
    assert out["must_fix"] is None and out["name"] == "Shop"


@pytest.mark.parametrize("use", ["text", [], {}, {"input_tokens": "5"}, {"cost_usd": float("nan")},
                                 {"input_tokens": True}, {"output_tokens": -4}])
def test_a_damaged_use_is_no_use(use):
    assert run(usage=use)["usage"] is None


def test_secrets_are_redacted():
    out = run([SECRET], pause={**PAUSE, "text": f"x {SECRET}"},
              must_fix={**MUST_FIX, "items": [{**FINDING, "title": f"has {SECRET}"}]})
    assert SECRET not in str(out)
    assert out["pause"]["text"].startswith("x ")
    assert out["must_fix"]["items"][0]["title"].startswith("has ")


# --- the page ----------------------------------------------------------------------------


def test_a_run_that_is_not_held_up_has_neither_part():
    text = shown(must_fix={"stopped": False, "total": 0, "items": []})
    assert not {"paused", "must-fix"} & panels(text)


def test_a_paused_run_says_so_first_and_gives_the_command():
    text = shown(pause=PAUSE)
    part = plain(panel(text, "paused"))
    assert "Paused at its token cap" in part and "not finished and has not failed" in part
    assert COMMAND in part and "121.4M of its 120M" in part and "13:12" in part
    assert text.index('data-panel="paused"') < text.index('data-panel="glance"')
    assert '<span class="word" data-state="hold">Paused</span>' in panel(text, "project")
    assert 'href="/terminal"' in panel(text, "paused")


def test_without_the_notes_text_the_page_gives_the_commands_form():
    part = plain(panel(shown(pause={**PAUSE, "text": None, "resume": None}), "paused"))
    assert "/conductor-dev:conduct resume --token-cap <new cap>" in part
    assert "60M" in part and ".conductor-cache/TOKEN-CAP-PAUSED.txt" in part


def test_each_must_fix_is_listed_with_its_gate():
    more = {"id": "Q-9", "title": None, "severity": None, "phase": None, "gate": None}
    text = shown(must_fix={"stopped": False, "total": 5, "items": [FINDING, more]})
    part = plain(panel(text, "must-fix"))
    assert "5 must-fix findings block the release" in part
    assert "Sessions never expire" in part and "SEC-4" in part and "High" in part
    assert "post ciso, phase 2" in part and "Q-9" in part and "Severity not recorded" in part
    assert "3 more" in part and "closing review" in part


def test_one_finding_reads_as_one():
    assert "1 must-fix finding blocks the release" in plain(panel(shown(must_fix=MUST_FIX),
                                                                 "must-fix"))


def test_findings_that_stopped_the_run_say_stopped():
    part = plain(panel(shown(must_fix={**MUST_FIX, "stopped": True}), "must-fix"))
    assert "1 finding stopped the run" in part and "goes on" not in part


def test_hostile_text_stays_text():
    text = shown(pause={**PAUSE, "text": HOSTILE},
                 must_fix={"stopped": False, "total": 1,
                           "items": [{**FINDING, "id": HOSTILE, "title": HOSTILE, "gate": HOSTILE,
                                      "phase": HOSTILE}]})
    for name in ("paused", "must-fix"):
        part = panel(text, name)
        assert "<script" not in part and "<img" not in part
        assert "<script" in html.unescape(part)


def test_a_stale_answer_shows_neither():
    doc = copy.deepcopy(mock())
    doc["current"].update({k: run(pause=PAUSE, must_fix=MUST_FIX)[k]
                           for k in ("pause", "must_fix")})
    text = drawn(doc, checked=NOW - 200, fetched=NOW - 200)
    assert not {"paused", "must-fix"} & panels(text) and "Paused" not in plain(text)
