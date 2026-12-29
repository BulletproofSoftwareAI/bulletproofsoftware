"""bp-project-state: what holds a run up (docs/project-status-data.md, "What holds a run up").

The exporter carries three small parts of the current run beside its progress: the pause at the
token cap (the note .conductor-cache/TOKEN-CAP-PAUSED.txt beside the state file), the open
must-fix findings (review_budget in the state file) and the token use a state file reports
(token_budget or cost_tracking). Every record here is made up; the note's words are the
conductor kernel's own (0.5.0). Offline: the script runs against folders in tmp_path.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_state import CONTROLS, MARKUP, bounded, load, put, strings  # noqa: E402

COMMAND = "/conductor-dev:conduct resume --token-cap 180M"
FACTS = "The run used 121.4M of its 120M tokens"
NOTE = (f"PAUSED at the token cap, not finished and not failed.\n{FACTS}. The count can end above "
        "the cap: 0.5M on one measured run, more with agents still at work.\n"
        "The work so far is on disk; the state file says where the run stands.\n"
        f"type `{COMMAND}` (or more). Only the user can raise the cap; no agent can do it for "
        "them.\n")
OPEN = {"id": "SEC-4", "severity": "HIGH", "phase": "2", "gate": "post_ciso",
        "status": "blocks_run", "was_must_fix": True, "title": "Sessions never expire"}
SINCE = 1_790_000_000


@pytest.fixture(scope="module")
def ps():
    return load()


def note(root: Path, folder: str, text: str | bytes = NOTE, mode: int = 0o600) -> Path:
    path = root / folder / ".conductor-cache"
    path.mkdir(parents=True, exist_ok=True)
    target = path / "TOKEN-CAP-PAUSED.txt"
    target.write_bytes(text.encode() if isinstance(text, str) else text)
    os.chmod(target, mode)
    os.utime(target, (SINCE, SINCE))
    return target


def current(ps, root: Path, doc=None) -> dict:
    put(root, "shop", {"project_name": "Shop"} if doc is None else doc)
    return bounded(ps.scan, root)["current"]


# --- the pause ---------------------------------------------------------------------------


def test_a_run_without_the_note_is_not_paused(ps, tmp_path):
    assert current(ps, tmp_path)["pause"] is None
    (tmp_path / "shop" / ".conductor-cache").mkdir()
    assert bounded(ps.scan, tmp_path)["current"]["pause"] is None


def test_a_readable_note_gives_the_time_the_facts_and_the_command(ps, tmp_path):
    note(tmp_path, "shop")
    pause = current(ps, tmp_path)["pause"]
    assert pause["since"] == SINCE and pause["resume"] == COMMAND
    assert pause["text"].startswith(FACTS)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_the_kernels_own_note_cannot_be_read_and_still_says_paused(ps, tmp_path):
    """The kernel writes the note 0600 as the run's user; the exporter is another user."""
    note(tmp_path, "shop", mode=0)
    run = current(ps, tmp_path)
    assert run["pause"] == {"since": SINCE, "text": None, "resume": None}
    assert run["problems"] == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.skipif(not hasattr(os, "O_PATH"), reason="only Linux opens a folder it cannot read")
def test_a_cache_folder_that_can_only_be_passed_through_is_enough(ps, tmp_path):
    """The kernel's folder is 0711 to the exporter: no list, but a known name can be asked for."""
    cache = note(tmp_path, "shop", mode=0).parent
    os.chmod(cache, 0o100)
    run = current(ps, tmp_path)
    os.chmod(cache, 0o700)
    assert run["pause"] == {"since": SINCE, "text": None, "resume": None}
    assert run["problems"] == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_closed_cache_folder_leaves_the_pause_unknown(ps, tmp_path):
    cache = note(tmp_path, "shop").parent
    os.chmod(cache, 0)
    run = current(ps, tmp_path)
    os.chmod(cache, 0o700)
    assert run["pause"] is None
    assert run["problems"] == [
        ".conductor-cache: not readable; whether the run is paused is not known"]


@pytest.mark.parametrize("command", [
    "some other command", COMMAND + "; another", COMMAND + "\nanother",
    "/conductor-dev:conduct resume --token-cap $(another)",
    "/conductor-dev:conduct resume --token-cap 99999999999999M"])
def test_only_the_resume_command_itself_is_ever_sent(ps, tmp_path, command):
    """The page offers it to be copied: the note is a file an agent can write."""
    note(tmp_path, "shop", f"PAUSED at the token cap.\nFacts.\ntype `{command}` (or more).\n")
    assert current(ps, tmp_path)["pause"]["resume"] is None


@pytest.mark.parametrize("cap", ["60M", "800k", "1.5M", "none", "180000000"])
def test_every_written_form_of_the_cap_is_a_command(ps, tmp_path, cap):
    note(tmp_path, "shop", f"PAUSED\nFacts.\ntype `/conductor-dev:conduct resume --token-cap {cap}`")
    assert current(ps, tmp_path)["pause"]["resume"].endswith(f" {cap}")


@pytest.mark.parametrize("body", [b"", b"\xff\xfe\x00", b"x" * 300_000,
                                  (MARKUP + CONTROLS).encode()])
def test_a_damaged_note_still_says_paused_and_nothing_unsafe(ps, tmp_path, body):
    note(tmp_path, "shop", body)
    pause = current(ps, tmp_path)["pause"]
    assert pause["since"] == SINCE and pause["resume"] is None
    assert pause["text"] is None or (len(pause["text"]) <= 300 and pause["text"].isprintable())


def test_a_link_a_folder_or_a_pipe_is_not_a_note(ps, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text(NOTE)
    root = tmp_path / "work"
    cache = root / "shop" / ".conductor-cache"
    cache.mkdir(parents=True)
    name = cache / "TOKEN-CAP-PAUSED.txt"
    name.symlink_to(outside)
    assert current(ps, root)["pause"] is None
    name.unlink()
    name.mkdir()
    assert current(ps, root)["pause"] is None
    name.rmdir()
    os.mkfifo(name)
    assert current(ps, root)["pause"] is None


def test_a_linked_cache_folder_is_not_followed(ps, tmp_path):
    root = tmp_path / "work"
    note(tmp_path, "elsewhere")
    put(root, "shop", {})
    (root / "shop" / ".conductor-cache").symlink_to(tmp_path / "elsewhere" / ".conductor-cache")
    run = bounded(ps.scan, root)["current"]
    assert run["pause"] is None
    assert any(p.startswith(".conductor-cache: a symbolic link") for p in run["problems"])


def test_the_pause_follows_the_note_and_not_the_cache(ps, tmp_path):
    """The state file does not change when a run pauses or resumes; the cache is keyed by it."""
    put(tmp_path, "shop", {})
    cache: dict = {}
    assert ps.scan(tmp_path, cache)["current"]["pause"] is None
    written = note(tmp_path, "shop")
    assert ps.scan(tmp_path, cache)["current"]["pause"] is not None
    written.unlink()
    again = ps.scan(tmp_path, cache)["current"]
    assert again["pause"] is None and again["problems"] == []


def test_another_runs_pause_is_not_this_runs(ps, tmp_path):
    put(tmp_path, "old", {}, mtime=1_700_000_000)
    note(tmp_path, "old")
    assert current(ps, tmp_path)["pause"] is None


# --- the readable copy (conductor-kernel 0.7.1) ------------------------------------------

COPY = {"paused": True, "since": "2026-09-21T14:13:20Z", "used": 121_400_000, "cap": 120_000_000}
COPIED = {"since": SINCE, "text": "The run used 121,400,000 tokens, and its cap is 120,000,000.",
          "resume": None}
UNSURE = "whether the run is paused is not known"


def copy(root: Path, body=COPY) -> Path:
    folder = root / "shop" / ".conductor" / "runs"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "token-cap-status.out"
    target.write_bytes(body if isinstance(body, bytes) else json.dumps(body).encode())
    return target


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_the_copy_says_paused_while_the_cache_folder_is_closed(ps, tmp_path):
    cache = note(tmp_path, "shop").parent
    written = copy(tmp_path)
    os.chmod(cache, 0)
    run = current(ps, tmp_path)
    written.unlink()
    after = current(ps, tmp_path)
    os.chmod(cache, 0o700)
    assert run["pause"] == COPIED and run["problems"] == []
    assert after["pause"] is None and after["problems"] == [f".conductor-cache: not readable; {UNSURE}"]


def test_the_copy_alone_decides_when_both_are_there(ps, tmp_path):
    private = note(tmp_path, "shop")
    os.utime(private, (SINCE + 5000, SINCE + 5000))
    copy(tmp_path)
    run = current(ps, tmp_path)
    assert run["pause"] == COPIED and run["problems"] == []
    copy(tmp_path, {**COPY, "since": None})  # not filled in from the other one
    assert current(ps, tmp_path)["pause"] == {**COPIED, "since": None}
    # The private note was left behind by a pause that is over.
    written = copy(tmp_path, {"paused": False})
    run = current(ps, tmp_path)
    assert run["pause"] is None and run["problems"] == []
    # Without the copy, as with an older Conductor, the note decides.
    written.unlink()
    run = current(ps, tmp_path)
    assert run["pause"]["since"] == SINCE + 5000 and run["pause"]["resume"] == COMMAND


@pytest.mark.parametrize("body", [
    b"", b"\xff\xfe", b"[]", b"{", b"x" * 3_000_000, {}, {"paused": True},
    {"paused": None}, {"paused": 0},
    {**COPY, "paused": 1}, {**COPY, "since": "yesterday"}, {**COPY, "since": 5},
    {**COPY, "used": "5"}, {**COPY, "used": -1}, {**COPY, "cap": True}, {**COPY, "cap": 10**16},
    {**COPY, "used": MARKUP}], ids=lambda b: repr(b)[:40])
def test_a_copy_out_of_form_leaves_the_pause_unknown(ps, tmp_path, body):
    copy(tmp_path, body)
    run = current(ps, tmp_path)
    assert run["pause"] is None and len(run["problems"]) == 1
    assert run["problems"][0].startswith(".conductor/runs/token-cap-status.out: ")
    assert run["problems"][0].endswith(UNSURE)
    # Without a valid copy the private note counts.
    note(tmp_path, "shop")
    assert current(ps, tmp_path)["pause"]["since"] == SINCE


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
@pytest.mark.parametrize("closed", ["file", "folder"])
def test_a_copy_that_cannot_be_read_leaves_the_pause_unknown(ps, tmp_path, closed):
    target = copy(tmp_path)
    target = target if closed == "file" else target.parent
    os.chmod(target, 0)
    run = current(ps, tmp_path)
    os.chmod(target, 0o700)
    assert run["pause"] is None
    assert run["problems"] == [f".conductor/runs/token-cap-status.out: not readable; {UNSURE}"]


@pytest.mark.parametrize("linked", ["file", "folder", "runs", "hard"])
def test_a_linked_copy_is_not_followed(ps, tmp_path, linked):
    root = tmp_path / "work"
    outside = copy(tmp_path / "outside")
    put(root, "shop", {})
    if linked == "folder":
        (root / "shop" / ".conductor").symlink_to(outside.parent.parent)
    elif linked == "runs":
        (root / "shop" / ".conductor").mkdir()
        (root / "shop" / ".conductor" / "runs").symlink_to(outside.parent)
    else:
        (root / "shop" / ".conductor" / "runs").mkdir(parents=True)
        name = root / "shop" / ".conductor" / "runs" / outside.name
        name.symlink_to(outside) if linked == "file" else os.link(outside, name)
    run = bounded(ps.scan, root)["current"]
    assert run["pause"] is None and len(run["problems"]) == 1
    assert "link" in run["problems"][0] and run["problems"][0].endswith(UNSURE)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_copy_that_says_not_paused_settles_it(ps, tmp_path):
    copy(tmp_path, {"paused": False})
    cache = tmp_path / "shop" / ".conductor-cache"
    cache.mkdir()
    os.chmod(cache, 0)
    run = current(ps, tmp_path)
    os.chmod(cache, 0o700)
    assert run["pause"] is None and run["problems"] == []


@pytest.mark.parametrize("gone", ["since", "used", "cap"])
def test_a_figure_the_conductor_does_not_know_leaves_the_pause(ps, tmp_path, gone):
    copy(tmp_path, {**COPY, gone: None})
    run = current(ps, tmp_path)
    assert run["pause"] == {**COPIED, "since" if gone == "since" else "text": None}
    assert run["problems"] == []


@pytest.mark.parametrize("folder", [".conductor", ".conductor/runs"])
def test_a_conductor_folder_without_a_copy_is_no_pause(ps, tmp_path, folder):
    (tmp_path / "shop" / folder).mkdir(parents=True)
    run = current(ps, tmp_path)
    assert run["pause"] is None and run["problems"] == []


# --- the must-fix findings ---------------------------------------------------------------


def test_a_state_file_without_a_review_budget_says_nothing(ps):
    assert ps.summarize({})["must_fix"] is None


def test_an_open_must_fix_is_listed_with_what_the_reader_needs(ps):
    doc = {"review_budget": {"stopped": None, "open_items": [
        OPEN, {**OPEN, "id": "Q-1", "status": "resolved"}, {**OPEN, "id": "Q-2", "status": "open"},
        {**OPEN, "id": "Q-3", "status": "reopened"}]}}
    assert ps.summarize(doc)["must_fix"] == {
        "stopped": False, "total": 1,
        "items": [{"id": "SEC-4", "title": "Sessions never expire", "severity": "HIGH",
                   "phase": "2", "gate": "post_ciso"}]}


def test_the_worst_come_first_and_the_list_is_bounded(ps):
    items = [{**OPEN, "id": f"F-{n}", "severity": "HIGH"} for n in range(40)]
    items.append({**OPEN, "id": "C-1", "severity": "CRITICAL"})
    out = ps.summarize({"review_budget": {"open_items": items}})["must_fix"]
    assert out["total"] == 41 and len(out["items"]) == 24 and out["items"][0]["id"] == "C-1"


def test_findings_that_stopped_the_run_are_marked_so(ps):
    stopped = {"reason": "CRITICAL open at the cap"}
    out = ps.summarize({"review_budget": {"stopped": stopped, "open_items": [OPEN]}})["must_fix"]
    assert out["stopped"] is True and out["total"] == 1


@pytest.mark.parametrize("value", [None, False, "", {}])
def test_an_empty_stopped_field_is_not_a_stopped_run(ps, value):
    out = ps.summarize({"review_budget": {"stopped": value, "open_items": [OPEN]}})["must_fix"]
    assert out["stopped"] is False


def test_none_open_is_not_the_same_as_not_recorded(ps):
    assert ps.summarize({"review_budget": {"open_items": []}})["must_fix"] == \
        {"stopped": False, "total": 0, "items": []}
    assert ps.summarize({"review_budget": {}})["must_fix"]["total"] == 0


@pytest.mark.parametrize("budget", ["text", 3, [], None, {"open_items": "text"},
                                    {"open_items": {"a": 1}}])
def test_a_damaged_review_budget_is_a_problem_and_never_an_all_clear(ps, budget):
    out = ps.summarize({"review_budget": budget})
    assert out["must_fix"] is None
    assert any(p.startswith("review_budget") for p in out["problems"])


def test_damaged_items_are_counted_and_made_safe(ps):
    items = [None, "text", {}, {"status": "blocks_run"},
             {"status": "blocks_run", "id": MARKUP + CONTROLS + "x" * 5000, "severity": ["HIGH"],
              "phase": 3, "gate": {"a": 1}, "title": 7}]
    out = ps.summarize({"review_budget": {"open_items": items}})
    found = out["must_fix"]
    assert found["total"] == 2 and len(found["items"]) == 2
    for item in found["items"]:
        assert item["severity"] is None and item["gate"] is None and item["title"] is None
    assert found["items"][1]["phase"] == "3"
    assert all(len(s) <= 300 and s.isprintable() for s in strings(found))
    assert any("review_budget" in p for p in out["problems"])


# --- the token use a state file reports --------------------------------------------------


def test_the_token_budget_is_read_as_the_kernel_writes_it(ps):
    doc = {"token_budget": {"total_input_tokens": 41_200_000, "total_output_tokens": 310_000,
                            "total_cost_usd": 62.5}}
    assert ps.summarize(doc)["usage"] == {"input_tokens": 41_200_000, "output_tokens": 310_000,
                                          "cost_usd": 62.5}


def test_cost_tracking_is_its_other_name(ps):
    assert ps.summarize({"cost_tracking": {"total_input_tokens": 5}})["usage"] == \
        {"input_tokens": 5, "output_tokens": None, "cost_usd": None}


@pytest.mark.parametrize("budget", [
    {}, {"total_input_tokens": "many"}, {"total_input_tokens": -1}, {"total_input_tokens": True},
    {"total_cost_usd": float("nan")}, {"total_cost_usd": float("inf")}, {"total_cost_usd": -2},
    {"total_input_tokens": 10**30}, [], "text", None, 5])
def test_a_figure_that_is_none_is_left_out(ps, budget):
    assert ps.summarize({"token_budget": budget})["usage"] is None


def test_a_large_document_stays_within_its_size(ps, tmp_path):
    wide = "\U0001F9F1" * 400
    items = [{**OPEN, "id": wide, "title": wide, "phase": wide, "gate": wide} for _ in range(30)]
    note(tmp_path, "shop", wide)
    put(tmp_path, "shop", {"review_budget": {"open_items": items}})
    doc = ps.scan(tmp_path)
    added = {k: doc["current"][k] for k in ("pause", "must_fix", "usage")}
    assert len(json.dumps(added, ensure_ascii=False).encode()) < 40 * 1024
    assert "error" not in json.loads(ps.encode(doc))
