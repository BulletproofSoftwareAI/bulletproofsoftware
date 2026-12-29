"""The current-project band, offline (Task 1.8; plan Revision 6, calls 15, 17 and 19;
docs/dashboard.md checks 3, 4 and 6).

The band renders the project-state exporter's summary from the collector's cache. Here
the summary comes from the real exporter script (images/workspace) run over folders in
tmp_path, through the fake band source of tests/unit/test_bphome.py's fixture, so
the exporter and the page are checked together; tests/container/test_project_band.py
runs the same rules against the stack.

Milestone 4, slice S8: the exporter runs under stack-gateway in the container
project-state. The band asks its relay, project-state:8180, with the token, and keeps the
answer under an entry of its own (BAND_ENTRY, "project-band"), which is not a light: the
light "Project state" is that container's gateway verdict, like every service light.
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bphome import (EMPTY_RUN, home, home_app, lights_of, run_round,  # noqa: E402,F401
                         secret_values, secrets_dir)
from test_project_state import FIXTURES, load, put  # noqa: E402

from bphome import project as project_module  # noqa: E402
from bphome import probes  # noqa: E402
from bphome.collector import Collector, ProbeError, Result  # noqa: E402
from bphome.project import text as project_text  # noqa: E402
from bphome.project import (BAND_ENTRY, GATE_KINDS, GATE_STATUSES, STALE_FIX,  # noqa: E402
                            STATUS_FORMS, TOKEN_FIX,
                            ProjectCache, age, band_source, gate_kind, normalize)
from bphome.secrets import SecretStore  # noqa: E402

EXPORTER = load()
STATE = "conductor-state.json"
HOSTILE = "<script>alert(1)</script><img src=x onerror=alert(2)><a href=\"javascript:alert(3)\">x</a>"
CONTROL = "\x00\x1b[31m\u202e\u2028\x85"


def band_of(page: str) -> str:
    m = re.search(r'<section class="panel band" data-panel="project" data-state="([a-z]+)"'
                  r'[^>]*>(.*?)</section>', page, re.S)
    assert m, page[:2000]
    return m.group(1), m.group(2)


def seed(home, summary: dict) -> None:
    _, collector, _, _ = home
    collector.project.next = summary


def scan(tmp_path: Path) -> dict:
    return EXPORTER.scan(tmp_path)


# --- the run -----------------------------------------------------------------------------


def test_band_shows_latest_run(home, tmp_path):
    client, collector, clock, _ = home
    doc = json.loads((FIXTURES / STATE).read_text())
    put(tmp_path, "older", {"project_name": "an older run"}, mtime=clock.t - 86400)
    put(tmp_path, "sample", doc, mtime=clock.t - 3 * 3600)
    seed(home, scan(tmp_path))
    run_round(collector)
    state, band = band_of(client.get("/project").text)
    assert state == "run"
    assert '<h2 id="band-title">sample-project</h2>' in band
    assert '<span class="word" data-state="run">Live</span>' in band
    assert "an older run" not in band and "1 other run in the workspace." in band
    assert "Now: step 10, Step name (in progress). Last update 3 h ago." in band
    track = re.findall(r'<li data-state="([a-z]+)"( aria-current="step")?><span class="node" '
                       r'aria-hidden="true">([^<]*)</span><span class="ms">([^<]*)</span>', band)
    assert [t[0] for t in track] == ["done", "current"] + ["upcoming"] * 9
    assert [bool(t[1]) for t in track] == [False, True] + [False] * 9
    # A done milestone's check is drawn by the stylesheet; current and later show their label.
    assert track[0][2] == "" and track[1][2] == "1" and track[1][3] == "Milestone 1"
    # Every milestone's position is said in words, not by colour alone.
    assert band.count('<span class="vh"> (done)</span>') == 1
    assert band.count('<span class="vh"> (current)</span>') == 1
    assert band.count('<span class="vh"> (to come)</span>') == 9
    # 23 in completed_tasks and 7 finished ones that only task_queue has.
    assert "Tasks: 30 done, 0 blocked, 0 failed" in band
    gates = re.findall(r'<li><span class="gname"[^>]*>([^<]*)</span> <span class="stamp" '
                       r'data-kind="([a-z]+)"[^>]*>([^<]*)</span>', band)
    assert ("Spec alignment", "ok", "Passed") in gates and ("Post qa", "wait", "Not started") in gates
    # workflow_initiator holds free text, not a status: it is not a gate, and no chip stands
    # in for its text.
    assert "workflow_initiator" not in band and "Text 325" not in band
    assert len(gates) == len(doc["verification_status"]) - 1
    # Nothing outside call 15's fields: no decisions, no tier, no "steps in this milestone".
    assert "decision" not in band.lower() and "tier" not in band.lower()
    assert "in this milestone" not in band


def test_band_counts_the_tasks_of_the_queue_as_the_status_page_does(home, tmp_path):
    """The lists alone say 1 done and 0 blocked here; the queue has the rest."""
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "p", "completed_tasks": ["one"], "blocked_tasks": [],
                        "task_queue": [{"id": "2", "name": "two", "status": "completed"},
                                       {"id": "3", "name": "three", "status": "blocked"},
                                       {"id": "4", "name": "four", "status": "pending"}]},
        mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    assert "Tasks: 2 done, 1 blocked, 0 failed" in band_of(client.get("/project").text)[1]


def test_band_counts_of_an_older_exporter_say_when_a_list_is_longer_than_200(home, tmp_path):
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "p", "completed_tasks": ["t"] * 250,
                        "failed_tasks": [{"x": 1}]}, mtime=clock.t)
    doc = scan(tmp_path)
    del doc["current"]["progress"]
    seed(home, doc)
    run_round(collector)
    _, band = band_of(client.get("/project").text)
    assert "Tasks: 200+ done, 1 failed" in band
    assert "blocked" not in band  # absent from the state file, so not shown


@pytest.mark.parametrize("gates", [
    {"workflow_initiator": "Started by the owner from the terminal", "when": "2026-11-01"},
    {}, None])
def test_band_says_when_no_gates_are_recorded(home, tmp_path, gates):
    """Free text only, an empty object or no verification_status at all: the Gates column
    says so plainly and shows no chip."""
    client, collector, clock, _ = home
    doc = {"project_name": "p"} if gates is None else {"project_name": "p",
                                                         "verification_status": gates}
    put(tmp_path, "p", doc, mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    state, band = band_of(client.get("/project").text)
    assert state == "run"
    gates_column = band[band.index('<div class="gates">'):]
    assert '<p class="cap">No gates recorded.</p>' in gates_column
    assert 'class="stamp"' not in band and "<li>" not in gates_column
    assert "Started by the owner" not in band and "2026-11-01" not in band


def test_the_page_and_the_exporter_know_the_same_gate_statuses():
    """The page checks the exporter's gates again with the same words, and gives each one
    exactly one colour; a longer form takes the colour of the word it starts with."""
    assert GATE_STATUSES == EXPORTER.GATE_STATUSES
    kinds = list(GATE_KINDS.values())
    assert set().union(*kinds) == GATE_STATUSES and sum(map(len, kinds)) == len(GATE_STATUSES)
    assert [gate_kind(w) for w in ("pass", "pass-353-tests-mypy-clean", "approved_with_conditions",
                                   "needs_rework", "block_on_review", "pending", "in_progress",
                                   "skip", "not_applicable", "needs-changes-block",
                                   "passed", "FAILED", "blocked", "needs-rework",
                                   "in-progress")] == [
        "ok", "ok", "ok", "fail", "fail", "wait", "wait", "idle", "idle", "idle", "ok",
        "fail", "fail", "fail", "wait"]
    assert set(STATUS_FORMS) == EXPORTER.STATUS_FORMS
    assert set(STATUS_FORMS.values()) <= GATE_STATUSES


def test_band_empty_state_without_run(home, tmp_path):
    client, collector, _, _ = home
    seed(home, scan(tmp_path))
    run_round(collector)
    state, band = band_of(client.get("/project").text)
    assert state == "empty"
    assert '<span class="word" data-state="empty">No run yet</span>' in band
    assert home_app.BAND_EMPTY in band
    assert not re.search(r"\d", re.sub(r"<[^>]+>", " ", band)), band


def test_band_lists_what_it_could_not_read(home, tmp_path):
    client, collector, _, _ = home
    put(tmp_path, "broken", b"{not json")
    seed(home, scan(tmp_path))
    run_round(collector)
    state, band = band_of(client.get("/project").text)
    assert state == "empty"
    assert "Not read (1):" in band and "<li>broken: not valid JSON</li>" in band


@pytest.mark.parametrize("ago, word", [(86400, "Live"), (86401, "Last update 1 day ago"),
                                       (38 * 86400, "Last update 38 days ago")])
def test_a_run_is_live_for_a_day_after_its_last_update(home, tmp_path, ago, word):
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "p"}, mtime=clock.t - ago)
    seed(home, scan(tmp_path))
    run_round(collector)
    band = band_of(client.get("/project").text)[1]
    assert f'data-state="run">{word}</span>' in band and band.count("Last update") == 1


@pytest.mark.parametrize("name, short", [
    ("Plan", None),
    ("Plan (BRD, design; two reviews)", "Plan"),
    ("Build; then test", "Build"),
    ("Gate [owner]", "Gate"),
    ("Release and hand over the finished product", "Release and hand over…"),
    ("(all) of it", None),
    ("x" * 40, "x" * 23 + "…"),
    ("Exactly twenty-four chars", "Exactly twenty-four…"),
    ("Exactly twenty-four char", None),
    ("Milestone 0: decisions and repo (three rulings)", "decisions and repo"),
    ("Phase 12b: image", "image"), ("STEP 3 : Ship it", "Ship it"),
    ("Phase 2:", None), ("Milestone reached: ship", None), ("Phase two", None)])
def test_a_long_milestone_shows_its_short_name_and_keeps_the_full_one(home, tmp_path, name, short):
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "p", "milestones": [
        {"id": 1, "name": name, "status": "in_progress"}]}, mtime=clock.t)
    doc = scan(tmp_path)
    doc["current"].update(milestones=[{"label": "1", "name": name, "state": "current"}],
                          milestones_total=1)
    seed(home, doc)
    run_round(collector)
    band = band_of(client.get("/project").text)[1]
    if short is None:
        assert f'<span class="ms">{name}</span>' in band and 'class="full"' not in band
    else:  # the short one is only drawn; the full one is read, and shown on hover and focus
        assert f'<span class="ms" aria-hidden="true">{short}</span>' in band
        assert f'<span class="full">{name}</span>' in band
        assert re.search(r'<li [^>]*tabindex="0"', band)


def test_gates_read_in_plain_words_and_keep_what_is_recorded(home, tmp_path):
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "p", "verification_status": {
        "post_ciso": "advisory_pass_with_findings", "tests": "pass",
        "a_\"b": "pass"}}, mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    band = band_of(client.get("/project").text)[1]
    assert ('<li><span class="gname" title="post_ciso">Post ciso</span> '
            '<span class="stamp" data-kind="ok" title="advisory_pass_with_findings">'
            'Advisory pass with findings</span><span class="vh"> (recorded as post_ciso: '
            'advisory_pass_with_findings)</span></li>') in band
    assert ('<li><span class="gname">Tests</span> <span class="stamp" data-kind="ok" title="pass">'
            'Passed</span><span class="vh"> (recorded as tests: pass)</span></li>') in band
    assert 'title="a_&#34;b"' in band


def test_a_long_word_of_a_milestone_wraps_and_is_not_cut():
    css = (Path(home_app.STATIC_DIR) / "bphome.css").read_text()
    rule = re.search(r"\.track \.ms\{([^}]*)\}", css)[1]
    assert "overflow-wrap:anywhere" in rule
    assert not re.search(r"ellipsis|overflow:hidden|line-clamp|height:\d+px", rule)


def test_the_hidden_words_of_the_track_have_a_fixed_left_edge():
    """The track's box, not the track that scrolls, holds its absolutely placed words. Without
    a left edge each stays beside its own step, and the band is as wide as the whole track
    (2087 px in 368: tests/container/test_browser.py, 2026-12-24)."""
    css = re.sub(r"/\*.*?\*/", "", (Path(home_app.STATIC_DIR) / "bphome.css").read_text(),
                 flags=re.S)
    for name in ("full", "vh"):
        rules = [body for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                 if f".track .{name}" in [one.strip() for one in selectors.split(",")]]
        assert any(re.search(r"(?:^|;)left:0(?:;|$)", body) for body in rules), (name, rules)


def test_the_gates_are_below_the_milestones_in_columns_where_there_is_no_room_beside_them():
    css = (Path(home_app.STATIC_DIR) / "bphome.css").read_text()
    band = re.search(r"\.panel\.band\{([^}]*)\}", css)[1]
    assert "grid-template-columns:minmax(0,1fr);" in band
    assert re.search(r"\.band \.gates ul\{[^}]*grid-template-columns:repeat\(auto-fill,", css)


def test_band_checking_before_the_first_answer(home):
    client, _, _, _ = home
    state, band = band_of(client.get("/project").text)
    assert state == "checking"
    assert '<span class="word" data-state="checking">Checking</span>' in band


# --- freshness (call 17) -------------------------------------------------------------------


def test_no_stale_as_live(home, tmp_path):
    """A summary older than 30 s is never shown as live; the run's own age is never
    called stale."""
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "a week-old run", "current_step": "s"},
        mtime=clock.t - 7 * 86400)
    seed(home, scan(tmp_path))
    run_round(collector)
    good_at = clock.t
    state, band = band_of(client.get("/project").text)
    assert (state, "a week-old run" in band) == ("run", True)
    assert '<span class="word" data-state="run">Last update 7 days ago</span>' in band
    assert "Stale" not in band and "Live" not in band
    assert band.count("Last update") == 1
    clock.t += 30
    assert band_of(client.get("/project").text)[0] == "run"
    clock.t += 1
    state, band = band_of(client.get("/project").text)
    assert state == "stale"
    assert '<span class="word" data-state="stale">Stale</span>' in band
    assert "No answer from the project-state exporter for 31 s." in band
    assert "a week-old run" not in band and "Live" not in band
    assert f"Last good: {home_app.when(good_at)}" in band
    assert f"Fix: {STALE_FIX}" in band
    assert lights_of(client.get("/system").text)["project-state"]["word"] == "Stale"


def test_a_summary_older_than_30_s_is_stale_even_while_the_light_is_fresh(home, tmp_path):
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "kept back"}, mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    collector.project.fetched_at -= 31
    state, band = band_of(client.get("/project").text)
    assert state == "stale" and "kept back" not in band


# --- the exporter down or refusing (docs/dashboard.md check 2) ----------------------------


def test_band_says_when_the_exporter_is_down_and_the_page_is_unaffected(home, tmp_path):
    client, collector, clock, fakes = home
    put(tmp_path, "p", {"project_name": "visible before"}, mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    good_at = clock.t
    before = client.get("/memory").text
    clock.t += 10
    saved = fakes[BAND_ENTRY].answer
    refused = ConnectionRefusedError(111, "Connection refused")
    fakes[BAND_ENTRY].answer = fakes["project-state"].answer = refused
    run_round(collector)
    page = client.get("/project").text
    state, band = band_of(page)
    assert state == "down"
    assert '<span class="word" data-state="down">Not reachable</span>' in band
    assert "project-band: not reachable: connection refused" in band
    assert f"Last good: {home_app.when(good_at)}" in band and "Fix: Run docker compose logs " \
        "project-state to see why, then docker compose up -d project-state" in band
    assert "visible before" not in band
    lights = lights_of(client.get("/system").text)
    assert lights["project-state"]["word"] == "Down"
    assert lights["project-state"]["reason"] == ("project-state: not reachable: connection "
                                                 "refused")
    assert all(lights[n]["word"] == "Healthy" for n in lights if n != "project-state")
    # The band's entry is the band's: no light of that name, on either page.
    assert BAND_ENTRY not in lights and BAND_ENTRY not in lights_of(client.get("/system").text)
    # Every other tool's page is exactly as it was, but for the count of healthy services.
    health = re.compile(r'<p class="health".*?</p>', re.S)
    assert health.sub("", client.get("/memory").text) == health.sub("", before)

    # The container is healthy by its own check (its own copy of the token) while the home
    # app's copy is refused: the light is green, the band says refused, and /healthz, which
    # counts lights, is the stack's 200.
    fakes["project-state"].answer = {"project-state": Result("green", "project-state: ok: fake")}
    fakes[BAND_ENTRY].answer = {BAND_ENTRY: Result(
        "red", f"{BAND_ENTRY}: the project-state exporter refused the home app's token",
        TOKEN_FIX)}
    run_round(collector)
    page = client.get("/project").text
    state, band = band_of(page)
    assert state == "down" and '<span class="word" data-state="down">Refused</span>' in band
    assert f"Fix: {TOKEN_FIX}" in band
    assert "restart project-state bphome" in TOKEN_FIX and "workspace" not in TOKEN_FIX
    assert lights_of(client.get("/system").text)["project-state"]["word"] == "Healthy"
    assert client.get("/healthz").status_code == 200
    fakes[BAND_ENTRY].answer = saved
    run_round(collector)
    assert band_of(client.get("/project").text)[0] == "run"


# --- untrusted text (call 16; docs/dashboard.md check 4) -----------------------------------


def hostile(text: str) -> dict:
    return {"project_name": text, "phases_planned": [{"number": text, "name": text}, text],
            "current_phase": text, "current_step": {"number": 3, "name": text, "status": text},
            "completed_tasks": [text], "blocked_tasks": [text], "failed_tasks": [{"t": text}],
            "verification_status": {text: "pass", "free": text, "b": {"status": text},
                                    "c": [text]},
            "open_decisions": [{"detail": text}]}


def test_project_state_is_untrusted(home, tmp_path, secrets_dir):
    """Markup, a javascript: link, control characters, a secret value and long strings in
    every field render as inert text; the oversized file is skipped."""
    client, collector, clock, _ = home
    secret = secret_values(secrets_dir)[0]
    text = HOSTILE + CONTROL + secret + "y" * 400
    put(tmp_path, HOSTILE[:40].replace("/", "_"), hostile(text), mtime=clock.t)
    put(tmp_path, "huge", b'{"project_name": "' + b"z" * (5 * 1024 * 1024) + b'"}', mtime=clock.t)
    summary = scan(tmp_path)
    assert {"folder": "huge", "reason": "larger than 2 MB"} in summary["skipped"]
    seed(home, summary)
    run_round(collector)
    page = client.get("/project").text
    state, band = band_of(page)
    assert state == "run"
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in band
    lower = band.lower()
    assert "<script" not in lower and "<img" not in lower and "<a " not in lower
    # The page's own two scripts: none from the band.
    assert re.findall(r"<script\b[^>]*>", page, re.I) == ['<script src="/static/theme.js">',
                                                    '<script src="/static/project.js" defer>']
    hrefs = re.findall(r'href="([^"]*)"', page)
    # Only the page's own links: the stylesheet, the skip link and the navigation.
    assert hrefs and not [h for h in hrefs if not h.startswith(("/", "#main"))], hrefs
    assert secret not in page and "[redacted]" in band
    visible = html.unescape(re.sub(r"<[^>]+>", "\n", band))
    # Each field is cut at 300 characters: the 400 filler characters never all arrive.
    assert "y" * 100 in visible and "y" * 300 not in visible
    for chunk in visible.split("\n"):
        assert not [c for c in chunk if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp")], \
            chunk[:80]
    assert "zzzz" not in page


def test_summary_text_from_a_misbehaving_exporter_is_checked_again(home):
    """The page does not trust the exporter's own cleaning: lengths, control characters and
    secrets are checked again."""
    client, collector, clock, _ = home
    secret = secret_values_store(collector)[0]
    long = "<b>bold</b>" + "\x1b" + secret + "w" * 2000
    seed(home, {"schema": "bp-project-state/1", "other_runs": 0, "more_runs": False,
                "skipped": [{"folder": long, "reason": long}], "skipped_total": 1,
                "current": {"folder": long, "updated_at": clock.t, "name": long,
                            "milestones": [{"label": long, "name": long, "state": "current"}],
                            "milestones_total": 1, "step": {"number": 1, "name": long,
                                                            "status": long},
                            "tasks": {"completed": {"count": 5, "more": False},
                                      "blocked": None, "failed": None},
                            "gates": [{"name": long, "value": "pass"},
                                      {"name": "free", "value": long},
                                      {"name": "too-long", "value": "pass-" + "x" * 60},
                                      {"name": "ciso", "value": "Needs-Changes-Block"},
                                      {"name": "", "value": "fail"}],
                            "gates_total": 5,
                            "problems": [long]}})
    run_round(collector)
    page = client.get("/project").text
    _, band = band_of(page)
    assert "<b>" not in band and "&lt;b&gt;bold&lt;/b&gt;" in band
    assert secret not in page and "\x1b" not in page
    assert "w" * 300 not in band
    # A gate whose value is not a status is left out here too, and not counted as hidden.
    # A status word the page does not know is shown, in the neutral colour, never hidden.
    assert re.findall(r'<span class="stamp" data-kind="([a-z]+)"[^>]*>([^<]*)</span>', band) == [
        ("ok", "Passed"), ("idle", "needs-changes-block"), ("fail", "Failed")]
    assert '<span class="gname">Unnamed</span>' in band
    assert '<span class="gname">free</span>' not in band and "more gates" not in band
    assert "too-long" not in band


def test_a_secret_cut_short_by_a_length_limit_is_redacted_too():
    """The exporter holds no secret and cuts every string at 300 characters; the page cuts
    at 1200 before it redacts. The beginning of a secret value left at such a cut is
    redacted as well; text that only ends with "…" is left alone."""
    secret = "EXAMPLE-" + "Ab3x" * 9
    from_exporter = EXPORTER.clean("a" * 280 + secret)
    assert from_exporter.endswith("…") and secret[:19] in from_exporter
    shown = project_text(from_exporter, [secret])
    assert shown == "a" * 280 + "[redacted]…"
    long = (secret + " ") * 40
    assert len(long) > 1200 and not long[:1200].endswith((" ", secret))  # cut inside one
    shown = project_text(long, [secret])
    assert "EXAMPLE" not in shown and "Ab3x" not in shown
    assert project_text("plain words…", [secret]) == "plain words…"
    assert project_text("ends with EXA…", [secret]) == "ends with EXA…"  # under 4 characters
    assert project_text("ends with EXAM…", [secret]) == "ends with [redacted]…"
    assert project_text("EXAM in the middle", [secret]) == "EXAM in the middle"
    # A cut that leaves no "…": 1190 spaces before the secret collapse away in the exporter.
    short = EXPORTER.clean(" " * 1190 + secret)
    assert short == secret[:10] and project_text(short, [secret]) == "[redacted]"


def test_a_secret_with_white_space_in_it_is_redacted():
    """Spaces are collapsed for display; a secret value holding a tab or a line break is
    redacted before that."""
    for secret in ("ABCD\tEFGH", "line one\nline two", "two  spaces"):
        shown = project_text("before " + secret + " after", [secret])
        assert shown == "before [redacted] after", (secret, shown)
        # The exporter has collapsed the text before the page sees it.
        sent = EXPORTER.clean("before " + secret + " after")
        assert project_text(sent, [secret]) == "before [redacted] after", (secret, sent)
        cut = EXPORTER.clean("a" * 292 + secret)
        shown = project_text(cut, [secret])
        assert cut.endswith("…") and secret[:4] in cut and secret[:4] not in shown, (cut, shown)
        assert shown.startswith("a" * 292 + "[redact")


def test_a_status_word_is_a_gate_even_when_a_secret_begins_with_it():
    """The beginning of a secret at the end of a text is redacted, but a word of the fixed
    status vocabulary stays a gate; any other beginning of the secret is no gate."""
    secret = "passphrase123-" + "x" * 20
    doc = {"schema": "bp-project-state/1", "other_runs": 0, "more_runs": False,
           "skipped": [], "skipped_total": 0,
           "current": {"folder": "p", "updated_at": 1.0, "name": "p", "milestones": None,
                       "milestones_total": 0, "step": None,
                       "tasks": {"completed": None, "blocked": None, "failed": None},
                       "gates": [{"name": "qa", "value": "pass"},
                                 {"name": "leak", "value": "passphrase1"},
                                 {"name": "ciso", "value": "FAIL"}],
                       "gates_total": 3, "problems": []}}
    cur = normalize(doc, [secret])["current"]
    assert cur["gates"] == [{"name": "qa", "value": "pass"}, {"name": "ciso", "value": "fail"}]
    assert cur["gates_total"] == 2


def test_a_gate_value_never_carries_the_beginning_of_a_secret(home, tmp_path, secrets_dir):
    """The exporter cuts a gate value to its status word, which can end inside a secret
    value (one with "--" or "(" in it): the page shows no such gate."""
    client, collector, clock, _ = home
    secret = "EXAMPLE-token--" + os.urandom(6).hex()
    (secrets_dir / "project-state-token").write_text(secret)
    (secrets_dir / "project-state-token").chmod(0o640)  # the reader's rule (review 4)
    put(tmp_path, "p", {"project_name": "p", "verification_status": {
        "g": "pass-" + secret, "h": secret, "ok": "pass"}}, mtime=clock.t)
    summary = scan(tmp_path)
    assert {g["name"]: g["value"] for g in summary["current"]["gates"]}["g"] == "pass-EXAMPLE-token"
    seed(home, summary)
    run_round(collector)
    page = client.get("/project").text
    assert "example-token" not in page.lower()
    assert re.findall(r'<span class="stamp" data-kind="([a-z]+)"[^>]*>([^<]*)</span>',
                      band_of(page)[1]) == [("ok", "Passed")]


def secret_values_store(collector: Collector) -> list[str]:
    return collector.store.values()


@pytest.mark.parametrize("doc, why", [
    ({"schema": "other/1"}, "not a bp-project-state/1 document"),
    ([], "not a bp-project-state/1 document"),
    ({**EMPTY_RUN, "other_runs": -1}, "count"),
    ({**EMPTY_RUN, "other_runs": True}, "count"),
    ({**EMPTY_RUN, "skipped": "x"}, "list"),
    ({**EMPTY_RUN, "current": []}, "current is not an object"),
    ({**EMPTY_RUN, "current": {"updated_at": "yesterday", "tasks": {}}}, "updated_at"),
    ({**EMPTY_RUN, "current": {"folder": "f", "updated_at": 1, "tasks": {},
                               "milestones": [{"label": "1", "name": "n", "state": "red"}]}},
     "milestone"),
    ({**EMPTY_RUN, "current": {"folder": "f", "updated_at": 1, "tasks": []}}, "tasks"),
    ({**EMPTY_RUN, "current": {"folder": 5, "updated_at": 1, "tasks": {}}}, "not a string"),
])
def test_a_malformed_summary_is_refused(doc, why):
    with pytest.raises(ValueError, match=why):
        normalize(doc, [])


# --- the band's source (its own entry, not a light) ---------------------------------------


@pytest.fixture
def answers(monkeypatch):
    calls = []
    queue = []

    async def fake_get(host, port, path, headers=(), limit=65536):
        calls.append((host, port, path, dict(headers), limit))
        status, body = queue.pop(0)
        return status, body

    monkeypatch.setattr(probes, "http_get", fake_get)
    return calls, queue


def test_the_band_source_reads_the_summary_with_the_token(answers, secrets_dir, tmp_path):
    calls, queue = answers
    (secrets_dir / "project-state-token").write_text("EXAMPLE-project-state-token-value")
    (secrets_dir / "project-state-token").chmod(0o640)  # the reader's rule (review 4)
    cache = ProjectCache()
    ticks = iter(range(123, 10_000))
    source = band_source(SecretStore(secrets_dir), cache, clock=lambda: float(next(ticks)))
    assert (source.key, source.lights) == (BAND_ENTRY, (BAND_ENTRY,))
    put(tmp_path, "p", {"project_name": "from the exporter"})
    queue.append((200, json.dumps(scan(tmp_path)).encode()))
    got = asyncio.run(source.fn())
    assert set(got) == {BAND_ENTRY}
    assert got[BAND_ENTRY].state == "green"
    assert got[BAND_ENTRY].reason == ("project-band: ok: the project-state exporter read /work "
                                      "(a current run)")
    assert cache.fetched_at == 123.0 and cache.summary["current"]["name"] == "from the exporter"
    host, port, path, headers, limit = calls[0]
    # M4 slice S8: the relay of the exporter's own container's gateway, by its compose name.
    assert (host, port, path, limit) == ("project-state", 8180, "/v1/summary", 512 * 1024)
    assert headers == {"Authorization": "Bearer EXAMPLE-project-state-token-value"}

    queue.append((401, b"bp-project-state: token refused\n"))
    got = asyncio.run(source.fn())[BAND_ENTRY]
    assert (got.state, got.fix) == ("red", TOKEN_FIX) and "refused the home app's token" in \
        got.reason
    queue.append((503, json.dumps({"schema": "bp-project-state/1",
                                   "error": "cannot open /work: No such file or directory"}).encode()))
    got = asyncio.run(source.fn())[BAND_ENTRY]
    assert got.state == "red" and got.reason.endswith("cannot open /work: No such file or "
                                                      "directory")
    queue.append((500, b"oops"))
    assert asyncio.run(source.fn())[BAND_ENTRY].reason == ("project-band: GET /v1/summary "
                                                           "answered 500")
    queue.append((200, b'{"schema": "something-else/1"}'))
    with pytest.raises(ProbeError, match="refused"):
        asyncio.run(source.fn())
    # A refused answer leaves the last good summary and its time as they were.
    assert cache.fetched_at == 123.0 and cache.summary["current"]["name"] == "from the exporter"


def test_the_band_source_needs_its_token_file(answers, secrets_dir):
    cache = ProjectCache()
    source = band_source(SecretStore(secrets_dir), cache)
    with pytest.raises(ProbeError, match="project-state-token"):
        asyncio.run(source.fn())
    assert answers[0] == []


def test_ages_read_in_words():
    assert [age(s) for s in (-5, 0, 4, 5, 59, 60, 3599, 3600, 86399, 86400, 172800)] == [
        "just now", "just now", "just now", "5 s ago", "59 s ago", "1 min ago", "59 min ago",
        "1 h ago", "23 h ago", "1 day ago", "2 days ago"]
    assert all("stale" not in age(s) for s in range(0, 10 ** 7, 997))


def test_the_band_carries_no_token(home, secrets_dir, tmp_path):
    """docs/dashboard.md check 6 for the exporter's token: it is in bphome's directory and
    in no response."""
    client, collector, clock, _ = home
    token = "EXAMPLE-exporter-token-" + os.urandom(8).hex()
    (secrets_dir / "project-state-token").write_text(token)
    (secrets_dir / "project-state-token").chmod(0o640)  # the reader's rule (review 4)
    put(tmp_path, "p", {"project_name": token, "verification_status": {token: token}},
        mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    for path in ("/", "/system", "/healthz", "/healthz/home", "/project"):
        r = client.get(path)
        assert token not in r.text and token not in json.dumps(dict(r.headers)), path
        # The token has the shape of a status word: no lowered copy of it is shown either.
        assert token.lower() not in r.text.lower(), path


@pytest.mark.parametrize("value, words", [
    ("pass", "Passed"), ("passed", "Passed"), ("PASS", "Passed"), ("in_progress", "Running"),
    ("in-progress", "Running"), ("pending", "Not started"), ("fail", "Failed"),
    ("failed", "Failed"), ("block", "Blocked"), ("approved_with_conditions", "Approved with conditions"),
    ("skip", "Skipped"), ("not_applicable", "Not applicable"),
    ("pass-353-tests-mypy-clean", "pass-353-tests-mypy-clean"), ("on_hold", "on hold")])
def test_a_gate_s_status_is_in_plain_words_and_an_unknown_one_as_it_is(value, words):
    assert project_module.gate_words(value) == words


def test_every_status_the_page_knows_has_plain_words():
    assert set(project_module.GATE_WORDS) == GATE_STATUSES


@pytest.mark.parametrize("n, many", [(1, False), (12, False), (13, True)])
def test_more_gates_than_the_right_column_holds_stay_below(home, tmp_path, n, many):
    client, collector, clock, _ = home
    put(tmp_path, "p", {"project_name": "p", "verification_status": {
        f"g{i}": "pass" for i in range(n)}}, mtime=clock.t)
    seed(home, scan(tmp_path))
    run_round(collector)
    page = client.get("/project").text
    assert ('data-gates="many"' in page) == many
