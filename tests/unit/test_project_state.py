"""bp-project-state, the project-state exporter of the -workspace image (Task 1.8; plan
Revision 6, calls 2, 15, 16 and 19; docs/dashboard.md, "The project-state exporter"), and
since Milestone 4's slice S8 its service directory under stack-gateway
(/opt/bp/services/project-state: run, data/check, data/probe), in the compose service
project-state.

Offline: the script is loaded from images/workspace's rootfs and run against folders
in tmp_path; the last test runs it as the child of the real stack-gateway. The fixture conductor-state.json is a scrubbed copy of a real state file
(tests/unit/fixtures/project-state/scrub_state.py made it: every key and shape kept,
every free text replaced). kernel-schema-fields.json holds the kernel schema's
definitions of the fields the exporter reads, verbatim, at the components.lock commit.
"""

from __future__ import annotations

import asyncio
import importlib.machinery
import importlib.util
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import tomllib
import unicodedata
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTFS = REPO_ROOT / "images" / "workspace" / "rootfs"
EXPORTER = ROOTFS / "opt" / "bp" / "libexec" / "bp-project-state"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "project-state"
STATE = "conductor-state.json"
MARKUP = "<script>alert(1)</script><img src=x onerror=alert(2)> javascript:alert(3) &amp;"
CONTROLS = "\x00\x07\x1b[31m\x7f\x85\u200b\u202e\u2066\u2028\u2029\ufeff\r\n\t"
# A fresh value per run, so no test token is ever written down.
TOKEN = secrets.token_urlsafe(32)


def load():
    loader = importlib.machinery.SourceFileLoader("bp_project_state", str(EXPORTER))
    spec = importlib.util.spec_from_loader("bp_project_state", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bp_project_state"] = mod
    loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ps():
    return load()


def put(root: Path, folder: str, doc, mtime: float | None = None) -> Path:
    path = root / folder
    path.mkdir(parents=True, exist_ok=True)
    target = path / STATE
    data = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    target.write_bytes(data)
    if mtime is not None:
        os.utime(target, (mtime, mtime))
    return target


def strings(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)
    elif isinstance(value, str):
        yield value


def bounded(fn, *args, seconds: float = 20):
    """fn(*args) in a thread: a FIFO opened without O_NONBLOCK would block the exporter for
    good, so a call that does not return in time fails the test instead of hanging it."""
    box = {}

    def run():
        try:
            box["value"] = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - handed back to the test
            box["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        pytest.fail(f"{fn.__name__} did not return within {seconds:g} s (a blocking open?)")
    if "error" in box:
        raise box["error"]
    return box["value"]


def fixture_doc() -> dict:
    return json.loads((FIXTURES / STATE).read_text(encoding="utf-8"))


# --- the kernel schema (call 2) ----------------------------------------------------------


def schema_types(definition: dict) -> set[str]:
    """The JSON types one schema definition admits (type, oneOf or anyOf)."""
    out: set[str] = set()
    for alt in definition.get("oneOf") or definition.get("anyOf") or [definition]:
        kind = alt["type"]
        out |= set(kind) if isinstance(kind, list) else {kind}
    return out


def test_the_schema_extract_is_from_the_locked_kernel_commit():
    extract = json.loads((FIXTURES / "kernel-schema-fields.json").read_text(encoding="utf-8"))
    lock = tomllib.loads((REPO_ROOT / "components.lock").read_text(encoding="utf-8"))
    kernel = lock["components"]["conductor-kernel"]
    assert extract["source"] == kernel["repo"]
    assert (extract["tag"], extract["commit"]) == (kernel["tag"], kernel["commit"])
    assert extract["path"] == "schemas/workflow-state.schema.json"


def test_field_types_follow_the_kernel_schema(ps):
    """Every field the summary reads admits exactly the kernel schema's types, plus the
    shapes real files write that the schema does not list (ALSO_ACCEPTED, each named)."""
    props = json.loads((FIXTURES / "kernel-schema-fields.json").read_text())["properties"]
    assert set(ps.KERNEL_TYPES) == set(props) - {"open_decisions"}
    for field, types in ps.KERNEL_TYPES.items():
        assert types == schema_types(props[field]), field
    for field, types in ps.ITEM_TYPES.items():
        assert types == schema_types(props[field]["items"]), field
    assert set(ps.ITEM_TYPES) == {"completed_tasks", "blocked_tasks", "failed_tasks"}
    # The extras are the documented real-file shapes, nothing else.
    assert ps.ALSO_ACCEPTED == {"phases_planned": {"array"}, "blocked_tasks": {"string"},
                                "failed_tasks": {"string"}}
    step = props["current_step"]["oneOf"][1]["properties"]
    assert ps.STEP_FIELDS == {k: step[k]["type"] for k in ("number", "name", "status")}
    assert step["number"]["minimum"] == 0
    phase = props["current_phase"]["oneOf"]
    assert ps.PHASE_NUMBER_TYPES == set(phase[0]["properties"]["number"]["type"])
    assert phase[2]["type"] == "integer" and phase[2]["minimum"] == 0
    assert props["project_name"]["minLength"] == 1


def test_the_scrubbed_real_state_file_is_summarized(ps, tmp_path):
    doc = fixture_doc()
    put(tmp_path, "sample", doc)
    out = ps.scan(tmp_path)
    assert out["schema"] == "bp-project-state/1"
    cur = out["current"]
    assert cur["folder"] == "sample" and cur["name"] == "sample-project"
    assert cur["problems"] == []
    states = [m["state"] for m in cur["milestones"]]
    assert states == ["done", "current"] + ["upcoming"] * 9
    assert [m["label"] for m in cur["milestones"]] == [str(n) for n in range(11)]
    assert cur["milestones"][1]["name"] == "Milestone 1"
    assert cur["step"] == {"number": 10, "name": "Step name", "status": "in_progress"}
    assert cur["tasks"]["completed"] == {"count": len(doc["completed_tasks"]), "more": False}
    assert cur["tasks"]["blocked"] == {"count": 0, "more": False}
    assert cur["tasks"]["failed"] == {"count": 0, "more": False}
    gates = {g["name"]: g["value"] for g in cur["gates"]}
    assert gates["spec_alignment"] == "pass" and gates["post_qa"] == "pending"
    # workflow_initiator holds free text (who started the run), not a status: not a gate.
    assert "workflow_initiator" in doc["verification_status"] and "workflow_initiator" not in gates
    assert len(gates) == cur["gates_total"] == len(doc["verification_status"]) - 1
    # The real file's decisions are objects, not the schema's strings: still accepted, and
    # carried (W12): every one of them has text to show.
    assert all(isinstance(d, dict) for d in doc["open_decisions"])
    assert cur["decisions_total"] == len(doc["open_decisions"]) == len(cur["decisions"])
    # Nothing outside call 15's fields, W12's decisions and what holds the run up
    # (test_project_state_run_guards.py) reaches the summary.
    assert set(cur) == {"folder", "updated_at", "name", "milestones", "milestones_total", "step",
                        "tasks", "gates", "gates_total", "decisions", "decisions_total",
                        "problems", "must_fix", "usage", "pause", "progress"}


@pytest.mark.parametrize("decisions", [["a decision"], [{"id": "d1", "detail": "x"}], []])
@pytest.mark.parametrize("tasks", [["done"], [{"id": "t1"}], ["done", {"step": 1}]])
def test_both_shapes_of_decisions_and_tasks_are_accepted(ps, decisions, tasks):
    doc = {"project_name": "p", "open_decisions": decisions, "completed_tasks": tasks,
           "blocked_tasks": tasks, "failed_tasks": tasks}
    out = ps.summarize(doc)
    assert out["problems"] == []
    for key in ("completed", "blocked", "failed"):
        assert out["tasks"][key] == {"count": len(tasks), "more": False}


def test_both_shapes_of_the_milestone_track_are_accepted(ps):
    as_object = ps.summarize({"phases_planned": {"1": "Plan", "2": {"name": "Build"}, "3": 7},
                              "current_phase": 2})
    assert [(m["label"], m["name"], m["state"]) for m in as_object["milestones"]] == [
        ("1", "Plan", "done"), ("2", "Build", "current"), ("3", "3", "upcoming")]
    as_list = ps.summarize({"phases_planned": [{"number": 0, "name": "Zero"}, "Second",
                                               {"number": "2.5", "name": "Half"}],
                            "current_phase": {"number": "2.5"}})
    assert [(m["label"], m["name"], m["state"]) for m in as_list["milestones"]] == [
        ("0", "Zero", "done"), ("", "Second", "done"), ("2.5", "Half", "current")]
    by_name = ps.summarize({"phases_planned": ["One", "Two", "Three"], "current_phase": "Two"})
    assert [m["state"] for m in by_name["milestones"]] == ["done", "current", "upcoming"]
    unplaced = ps.summarize({"phases_planned": ["One", "Two"]})
    assert [m["state"] for m in unplaced["milestones"]] == ["unknown", "unknown"]
    assert unplaced["problems"] == []
    lost = ps.summarize({"phases_planned": ["One", "Two"], "current_phase": "Nine"})
    assert [m["state"] for m in lost["milestones"]] == ["unknown", "unknown"]
    assert lost["problems"] == ["current_phase names no milestone in phases_planned"]
    many = ps.summarize({"phases_planned": [f"m{i}" for i in range(40)], "current_phase": "m30"})
    assert len(many["milestones"]) == ps.MAX_MILESTONES == 24 and many["milestones_total"] == 40
    # The window keeps the current milestone in view.
    assert [m["name"] for m in many["milestones"] if m["state"] == "current"] == ["m30"]


@pytest.mark.parametrize("field,value", [
    ("project_name", 5), ("project_name", ""), ("project_name", None),
    ("phases_planned", "a string"), ("phases_planned", 3),
    ("current_step", 5), ("current_step", {"number": -1}), ("current_step", {"number": True}),
    ("current_step", {"name": 3}), ("current_step", {"status": ["x"]}), ("current_step", [1]),
    ("current_phase", 1.5), ("current_phase", -1), ("current_phase", {"number": True}),
    ("current_phase", {"name": 4}), ("current_phase", [2]),
    ("completed_tasks", {}), ("completed_tasks", [1]), ("completed_tasks", [None]),
    ("blocked_tasks", [3]), ("failed_tasks", [[]]), ("failed_tasks", "x"),
    ("verification_status", []), ("verification_status", "pass"),
])
def test_a_field_out_of_schema_form_is_dropped_with_a_reason(ps, field, value):
    good = {"project_name": "kept", "phases_planned": ["A", "B"], "current_phase": "A",
            "current_step": {"number": 2, "name": "s"}, "completed_tasks": ["x"],
            "blocked_tasks": [], "failed_tasks": [], "verification_status": {"g": "pass"}}
    out = ps.summarize({**good, field: value})
    assert len(out["problems"]) == 1 and out["problems"][0].startswith(f"{field}: "), out
    assert "kernel schema" in out["problems"][0]
    shown = {"project_name": out["name"], "phases_planned": out["milestones"],
             "current_step": out["step"], "verification_status": out["gates"],
             "completed_tasks": out["tasks"]["completed"],
             "blocked_tasks": out["tasks"]["blocked"], "failed_tasks": out["tasks"]["failed"]}
    if field in shown:
        assert shown[field] is None
    else:  # current_phase: the track is kept, unplaced
        assert [m["state"] for m in out["milestones"]] == ["unknown", "unknown"]
    others = {k: v for k, v in shown.items() if k != field}
    assert all(v is not None for v in others.values()), others


def test_absent_fields_are_absent_not_invented(ps):
    out = ps.summarize({})
    assert out == {"name": None, "milestones": None, "milestones_total": 0, "step": None,
                   "tasks": {"completed": None, "blocked": None, "failed": None},
                   "gates": None, "gates_total": 0, "decisions": None, "decisions_total": 0,
                   "must_fix": None, "usage": None, "problems": []}


def test_task_counts_stop_at_200(ps):
    assert ps.MAX_TASKS == 200
    out = ps.summarize({"completed_tasks": ["t"] * 250, "blocked_tasks": [{}] * 200})
    assert out["tasks"]["completed"] == {"count": 200, "more": True}
    assert out["tasks"]["blocked"] == {"count": 200, "more": False}
    # An item past the 200th is never looked at, so it cannot make the field invalid.
    assert ps.summarize({"completed_tasks": ["t"] * 200 + [5]})["problems"] == []


def test_only_statuses_are_gates(ps):
    """verification_status may hold any JSON value (kernel schema). Only a status, or an
    object whose status field is one, is a gate: one word of the status shape, known or
    not (a recorded verdict is never hidden), or a known status word followed by text
    (shown as the word). Free text, dates, numbers, booleans, null, lists and other
    objects are left out, never shown as a placeholder."""
    out = ps.summarize({"verification_status": {
        "a": "pass", "b": "PENDING", "c": {"status": "fail", "by": "someone"},
        "d": "pass-353-tests-mypy-clean", "e": "not_applicable", "f": " skip ",
        "edge": "pass-" + "x" * 59, "long": "pass-" + "x" * 60,
        "free": "Started by the owner from the terminal", "date": "2026-11-01",
        "initiator": "conductor", "passed": "passed", "glued": "pass-", "spaced": "pass now",
        "null": None, "yes": True, "n": 3, "x": 2.5, "obj": {"x": 1}, "list": ["pass"],
        "free_status": {"status": "looks fine to me"}, "number_status": {"status": 1},
        "ciso": "needs-changes-block", "qa": "PASS \u2014 294 pytest green",
        "delta": {"status": "APPROVED-WITH-CONDITIONS (0C/3H)"}, "paren": "pass(4/4)",
        "who": "conductor-dev:conduct", "path": "docs/report-2026-04-27.md",
        "dashed": "pass\u2014all green", "rel": "BLOCKED on 3 design decisions",
        "hard": "PASSED (score 1000/1000)", "note": "Critic blocking: round 1 FAIL",
        "run": "NOT RUN \u2014 the scan was skipped", "colon": "FAIL: 2 regressions",
        "hyphen": "NEEDS-REWORK (0C/3H)", "noted": "needs-changes-block (2 high)",
        "accent": "pass\u00e9 composer"}})
    assert [(g["name"], g["value"]) for g in out["gates"]] == [
        ("a", "pass"), ("b", "PENDING"), ("c", "fail"), ("d", "pass-353-tests-mypy-clean"),
        ("e", "not_applicable"), ("f", "skip"), ("edge", "pass-" + "x" * 59),
        ("initiator", "conductor"), ("passed", "passed"), ("glued", "pass"), ("spaced", "pass"),
        ("ciso", "needs-changes-block"), ("qa", "PASS"),
        ("delta", "APPROVED-WITH-CONDITIONS"), ("paren", "pass"), ("dashed", "pass"),
        ("rel", "BLOCKED"), ("hard", "PASSED"), ("colon", "FAIL"), ("hyphen", "NEEDS-REWORK"),
        ("noted", "needs-changes-block")]
    assert out["gates_total"] == 21 and out["problems"] == []
    assert "details in the state file" not in json.dumps(out)
    # The limit counts gates, not keys: free text before them takes no place in the list.
    many = ps.summarize({"verification_status": {
        **{f"t{i}": "free text" for i in range(30)}, **{f"g{i}": "pass" for i in range(40)}}})
    assert [g["name"] for g in many["gates"]] == [f"g{i}" for i in range(ps.MAX_GATES)]
    assert ps.MAX_GATES == 24 and many["gates_total"] == 40
    # Nothing but free text: an empty list, not an absent one (the band says "No gates
    # recorded").
    none = ps.summarize({"verification_status": {"workflow_initiator": "Text 325"}})
    assert none["gates"] == [] and none["gates_total"] == 0


def test_control_and_format_characters_are_no_part_of_a_status(ps):
    """The page drops control and format characters before it reads a status; the exporter
    reads the same text, so a byte-order mark or a zero-width space hides no verdict."""
    out = ps.summarize({"verification_status": {
        "a": "\ufeffpass", "b": "\x00fail", "c": "needs-changes-block\u200b"}})
    assert [(g["name"], g["value"]) for g in out["gates"]] == [
        ("a", "pass"), ("b", "fail"), ("c", "needs-changes-block")]


def test_a_gate_without_a_name_is_still_shown(ps):
    out = ps.summarize({"verification_status": {"": "fail", "\x00\t ": "pass"}})
    assert out["gates"] == [{"name": "unnamed", "value": "fail"},
                            {"name": "unnamed", "value": "pass"}]


def test_a_current_phase_with_number_and_name_is_found_by_either(ps):
    """Real files write current_phase as an object with a number and a name, and may list
    phases_planned by name only: the track still shows where the run is."""
    out = ps.summarize({"current_phase": {"number": 2, "name": "Phase Two"},
                        "phases_planned": ["Phase One", "Phase Two", "Phase Three"]})
    assert [m["state"] for m in out["milestones"]] == ["done", "current", "upcoming"]
    assert out["problems"] == []
    by_number = ps.summarize({"current_phase": {"number": 2, "name": "Another name"},
                              "phases_planned": [{"number": 1, "name": "A"},
                                                 {"number": 2, "name": "B"}]})
    assert [m["state"] for m in by_number["milestones"]] == ["done", "current"]
    neither = ps.summarize({"current_phase": {"number": 9, "name": "Nowhere"},
                            "phases_planned": ["Phase One"]})
    assert neither["milestones"][0]["state"] == "unknown"
    assert neither["problems"] == ["current_phase names no milestone in phases_planned"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
def test_a_folder_whose_state_file_cannot_be_looked_at_is_listed(ps, tmp_path):
    """A run folder that can be opened but not searched (no execute bit) is listed under
    "Not read", never passed over as if it held no run."""
    put(tmp_path, "open", {"project_name": "open"})
    put(tmp_path, "shut", {"project_name": "shut"})
    (tmp_path / "empty").mkdir()
    os.chmod(tmp_path / "shut", 0o600)
    try:
        doc = ps.scan(tmp_path)
    finally:
        os.chmod(tmp_path / "shut", 0o700)
    assert doc["current"]["name"] == "open"
    assert doc["skipped"] == [{"folder": "shut", "reason": "not readable"}]


def test_gate_statuses_are_the_kernel_schema_words(ps):
    """The status words are the canonical values the kernel schema's description lists and
    the long-tail words it names; its third long-tail example is a status word followed by
    more of it."""
    desc = json.loads((FIXTURES / "kernel-schema-fields.json").read_text(encoding="utf-8"))[
        "properties"]["verification_status"]["description"]
    canonical = set(re.search(r"Canonical values remain ([a-z_/]+);", desc).group(1).split("/"))
    named = set(re.findall(r"'([a-z_]+)'", desc))
    assert len(canonical) == 15 and named == {"skip", "not_applicable"}
    assert ps.GATE_STATUSES == canonical | named
    assert "'pass-353-tests-mypy-clean'" in desc
    assert ps.status_word("pass-353-tests-mypy-clean") == "pass-353-tests-mypy-clean"
    # A word outside the list is still a status, an advisory one, as the schema asks.
    assert "consumers should treat unrecognized strings as advisory" in desc
    assert ps.status_word("needs-changes-block") == "needs-changes-block"


# --- untrusted text (call 16; docs/dashboard.md check 4) ---------------------------------


def hostile_doc(text: str) -> dict:
    return {"project_name": text, "phases_planned": [{"number": text, "name": text}, text],
            "current_phase": text, "current_step": {"number": 1, "name": text, "status": text},
            "completed_tasks": [text], "blocked_tasks": [{"name": text}],
            "failed_tasks": [text],
            "verification_status": {text: "pass", "free": text, "b": {"status": text}},
            "open_decisions": [text, {"detail": text}]}


def test_project_state_is_untrusted_text_is_cleaned(ps, tmp_path):
    text = MARKUP + CONTROLS + MARKUP
    put(tmp_path, "run\x07\x1bx", hostile_doc(text))
    out = ps.scan(tmp_path)
    seen = list(strings(out))
    assert len(seen) > 10, out
    for value in seen:
        assert len(value) <= ps.MAX_TEXT
        bad = [c for c in value if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp")]
        assert not bad, (value, bad)
    cur = out["current"]
    assert cur["folder"] == "run x"
    # The text is kept as text: escaping is the page's job (Jinja2 autoescape).
    assert cur["name"].startswith("<script>alert(1)</script><img src=x onerror=alert(2)>")
    assert "[31m" in cur["name"] and "\x1b" not in cur["name"]
    assert cur["milestones"][0]["state"] == "current"
    # A hostile gate name is cleaned like any text; hostile values are not statuses.
    assert [g["value"] for g in cur["gates"]] == ["pass"] and cur["gates_total"] == 1
    assert cur["gates"][0]["name"].startswith("<script>alert(1)</script>")


def test_long_strings_are_cut_to_300_characters(ps, tmp_path):
    assert ps.MAX_TEXT == 300
    put(tmp_path, "big", {"project_name": "x" * (1024 * 1024), "phases_planned": ["y" * 5000]})
    cur = ps.scan(tmp_path)["current"]
    assert len(cur["name"]) == 300 and cur["name"].endswith("…")
    assert len(cur["milestones"][0]["name"]) == 300


def test_unsafe_files_are_skipped_with_a_reason(ps, tmp_path):
    put(tmp_path, "good", {"project_name": "good"}, mtime=1_000_000)
    put(tmp_path, "oversized", b'{"project_name": "' + b"x" * (2 * 1024 * 1024) + b'"}',
        mtime=2_000_000)
    target = put(tmp_path, "real", {"project_name": "linked"}, mtime=1_500)
    (tmp_path / "linkfile").mkdir()
    (tmp_path / "linkfile" / STATE).symlink_to(target)
    (tmp_path / "linkdir").symlink_to(tmp_path / "real", target_is_directory=True)
    (tmp_path / "fifo").mkdir()
    os.mkfifo(tmp_path / "fifo" / STATE)
    (tmp_path / "hardlink").mkdir()
    os.link(target, tmp_path / "hardlink" / STATE)
    (tmp_path / "isdir" / STATE).mkdir(parents=True)
    put(tmp_path, "notjson", b"{not json", mtime=3_000_000)
    put(tmp_path, "array", b"[1, 2]", mtime=3_000_000)
    # A million levels: past the parser's limit on every build, inside 2 MB.
    put(tmp_path, "deep", b"[" * 1_000_000 + b"]" * 1_000_000, mtime=3_000_000)
    put(tmp_path, "latin1", '{"project_name": "caf\xe9"}'.encode("latin-1"), mtime=3_000_000)
    put(tmp_path, "unreadable", {"project_name": "hidden"}, mtime=3_000_000).chmod(0o000)
    (tmp_path / "loose-file").write_text("not a folder")

    out = bounded(ps.scan, tmp_path)
    reasons = {s["folder"]: s["reason"] for s in out["skipped"]}
    expected = {
        "oversized": "larger than 2 MB",
        "linkfile": "a symbolic link",
        "linkdir": "a symbolic link",
        "fifo": "not a regular file",
        "hardlink": "more than one hard link",
        "real": "more than one hard link",  # the other name of the same file
        "isdir": "not a regular file",
        "notjson": "not valid JSON",
        "array": "not a JSON object",
        "deep": "nested too deeply",
        "latin1": "not UTF-8",
    }
    if os.geteuid() != 0:  # root reads a 000 file; the container never runs as root
        expected["unreadable"] = "not readable"
    # Twelve reasons, more than the ten the summary carries: check every one directly.
    direct = {}
    for folder in expected:
        try:
            bounded(ps.read_run, str(tmp_path), folder)
        except ps.Skip as exc:
            direct[folder] = str(exc)
    assert direct == expected
    assert out["skipped_total"] == len(expected), out
    assert set(reasons) <= set(expected) and len(reasons) == ps.MAX_SKIPPED
    assert all(reasons[f] == expected[f] for f in reasons)
    assert out["current"]["name"] == "good"
    assert "loose-file" not in reasons


def test_the_size_is_checked_before_reading(ps, tmp_path, monkeypatch):
    put(tmp_path, "oversized", b"{" + b" " * (2 * 1024 * 1024) + b"}")
    reads = []
    real_read = os.read

    def spy(fd, n):
        reads.append(n)
        return real_read(fd, n)

    monkeypatch.setattr(ps.os, "read", spy)
    out = ps.scan(tmp_path)
    assert out["skipped"] == [{"folder": "oversized", "reason": "larger than 2 MB"}]
    assert reads == []


def test_every_open_uses_nofollow_and_nonblock(ps, tmp_path, monkeypatch):
    put(tmp_path, "a", {"project_name": "a"})
    flags = []
    real_open = os.open

    def spy(path, flag, *args, **kwargs):
        flags.append((Path(path).name, flag))
        return real_open(path, flag, *args, **kwargs)

    monkeypatch.setattr(ps.os, "open", spy)
    ps.scan(tmp_path)
    # /work, the folder to order the runs, the folder again to read, the file; then the
    # current run's folder with the folders of the pause's copy and of its note, and again with
    # its plan file; none of the three need exist.
    assert [name for name, _ in flags] == [tmp_path.name, "a", "a", STATE, "a", ".conductor",
                                           ".conductor-cache", "a", "project-plan.json"]
    for name, flag in flags:
        assert flag & os.O_NOFOLLOW and flag & os.O_NONBLOCK, (name, flag)


def test_current_is_the_newest_file_ties_by_folder_name(ps, tmp_path):
    put(tmp_path, "older", {"project_name": "older"}, mtime=1_000)
    put(tmp_path, "b-tie", {"project_name": "b"}, mtime=5_000)
    put(tmp_path, "a-tie", {"project_name": "a"}, mtime=5_000)
    out = ps.scan(tmp_path)
    assert out["current"]["name"] == "a" and out["current"]["updated_at"] == 5_000
    assert out["other_runs"] == 2


def test_at_most_20_runs_and_10_skipped_are_read(ps, tmp_path):
    for i in range(25):
        put(tmp_path, f"run{i:02d}", {"project_name": f"r{i}"}, mtime=10_000 + i)
    for i in range(15):
        put(tmp_path, f"bad{i:02d}", b"nope", mtime=20_000 + i)  # read first
    out = ps.scan(tmp_path)
    assert out["current"]["name"] == "r24"
    assert out["other_runs"] == 19 and out["more_runs"] is True
    assert len(out["skipped"]) == 10 and out["skipped_total"] == 15


def test_an_empty_work_has_no_current_run(ps, tmp_path):
    out = ps.scan(tmp_path)
    assert out == {"schema": "bp-project-state/1", "current": None, "other_runs": 0,
                   "more_runs": False, "skipped": [], "skipped_total": 0}


def test_a_missing_or_linked_work_is_an_error(ps, tmp_path):
    with pytest.raises(ps.WorkError, match="cannot open /work"):
        ps.scan(tmp_path / "absent")
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(ps.WorkError, match="a symbolic link"):
        ps.scan(tmp_path / "link")


def test_the_summary_stays_under_its_size_limit(ps, tmp_path):
    wide = "\U0001F600" * 400
    doc = {"project_name": wide, "phases_planned": [{"number": wide, "name": wide}] * 60,
           "current_step": {"name": wide, "status": wide},
           "verification_status": {f"{i}{wide}": wide for i in range(60)}}
    put(tmp_path, "w" * 200, doc, mtime=5)
    for i in range(30):
        put(tmp_path, f"{i:02d}" + "\xe9" * 100, b"bad", mtime=1)
    body = ps.encode(ps.scan(tmp_path))
    assert len(body) <= ps.MAX_BODY == 512 * 1024


def test_a_changed_file_is_read_again(ps, tmp_path):
    put(tmp_path, "p", {"project_name": "first"}, mtime=1_000)
    assert ps.scan(tmp_path)["current"]["name"] == "first"
    put(tmp_path, "p", {"project_name": "second"}, mtime=2_000)
    assert ps.scan(tmp_path)["current"]["name"] == "second"


# --- the HTTP side: the token (call 8); the peers are the gateway's (M4 slice S8) ---------


class Served:
    """The exporter on 127.0.0.1:<random> in a thread of its own."""

    def __init__(self, ps, root: Path, token_file: Path):
        self.exporter = ps.Exporter(str(root), str(token_file))
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def start():
            self.server = await asyncio.start_server(self.exporter.handle, "127.0.0.1", 0)
            self.port = self.server.sockets[0].getsockname()[1]
            self.ready.set()

        self.loop.run_until_complete(start())
        self.loop.run_forever()

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(10)
        return self

    def __exit__(self, *exc):
        self.loop.call_soon_threadsafe(self.server.close)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)


def raw(port: int, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(request)
        data = b""
        try:
            while chunk := sock.recv(65536):
                data += chunk
        except ConnectionResetError:  # a closed connection with the request unread
            pass
    return data


def get(port: int, path: str = "/v1/summary", token: str | None = TOKEN,
        method: str = "GET", scheme: str = "Bearer") -> tuple[int, bytes]:
    head = f"{method} {path} HTTP/1.1\r\nHost: project-state\r\n"
    if token is not None:
        head += f"Authorization: {scheme} {token}\r\n"
    data = raw(port, (head + "\r\n").encode())
    status = int(data.split(b" ", 2)[1])
    return status, data.partition(b"\r\n\r\n")[2]


@pytest.fixture
def served(ps, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o640)  # the reader's rule (review 4)
    put(work, "p", {"project_name": "served"})
    with Served(ps, work, token) as s:
        yield s, work, token


# What the exporter answers a request without the right token: the one answer to a GET that
# only the exporter gives, so the gateway's relay probe declares it (data/probe).
REFUSAL = b"bp-project-state: token refused\n"


def test_the_summary_needs_the_token(served):
    s, _, token = served
    status, body = get(s.port)
    assert status == 200 and json.loads(body)["current"]["name"] == "served"
    for wrong in (None, "", TOKEN + "x", TOKEN[:-1], TOKEN.swapcase()):
        status, body = get(s.port, token=wrong)
        assert (status, body) == (401, REFUSAL), wrong
    assert get(s.port, scheme="Basic") == (401, REFUSAL)
    assert get(s.port, method="HEAD") == (200, b"")
    assert get(s.port, method="POST")[0] == 405
    assert get(s.port, path="/v1/summary/x")[0] == 404
    assert get(s.port, path="/")[0] == 404
    token.unlink()
    status, body = get(s.port)
    assert status == 503 and b"cannot read its token" in body


def test_an_unusable_work_answers_503_with_the_reason(served):
    s, work, _ = served
    s.exporter.root = str(work / "absent")
    status, body = get(s.port)
    assert status == 503 and json.loads(body)["error"].startswith("cannot open /work")


def test_a_malformed_request_is_refused(served):
    s, _, _ = served
    assert raw(s.port, b"\r\n\r\n").startswith(b"HTTP/1.1 400 ")
    assert raw(s.port, b"GET /v1/summary\r\n\r\n").startswith(b"HTTP/1.1 400 ")
    huge = raw(s.port, b"GET /v1/summary HTTP/1.1\r\nX: " + b"x" * 9000 + b"\r\n\r\n")
    assert huge == b"" or huge.startswith(b"HTTP/1.1 400 "), huge[:80]


def test_the_exporter_keeps_no_allow_list_of_its_own(ps):
    """M4 slice S8: who may call the exporter is decided in one place, the gateway that
    starts it (its BP_GATEWAY_ALLOW; tests/unit/test_python_services_runtime.py tests that
    list, tests/unit/test_compose_config.py pins it to bphome). The exporter binds its own
    loopback only, so nothing but that gateway and the container's own check can connect, and
    it has no peer check, no list and no name lookup left: two lists could disagree."""
    assert ps.LISTEN == ("127.0.0.1", 8300)
    assert not hasattr(ps.Exporter, "allowed")
    exporter = ps.Exporter("/work", "/secrets/project-state/token")
    assert not hasattr(exporter, "allow")
    with pytest.raises(TypeError):
        ps.Exporter("/work", "/secrets/project-state/token", ["front"])
    text = EXPORTER.read_text()
    for gone in ("getaddrinfo", "ipaddress", "is_loopback", "peername", "_ALLOW", "0.0.0.0"):
        assert gone not in text, gone


def test_no_token_reaches_a_log_line(served, capfd):
    s, _, _ = served
    get(s.port, token="guess-" + TOKEN)
    get(s.port)
    out, err = capfd.readouterr()
    assert TOKEN not in out + err


def test_a_wrong_token_is_logged_and_a_request_without_one_is_not(served, capfd):
    """A wrong token is worth a line. A request that carries no Authorization header at all
    is the gateway's relay probe, every few seconds for the life of the container (S8): it
    is refused with the same 401 and not logged, so the log is not one line per probe."""
    s, _, _ = served
    capfd.readouterr()
    assert get(s.port, token=None) == (401, REFUSAL)
    assert capfd.readouterr().err == ""
    assert get(s.port, token="not-the-token") == (401, REFUSAL)
    assert get(s.port, scheme="Basic") == (401, REFUSAL)
    err = capfd.readouterr().err
    assert err.count("bp-project-state: refused a request: wrong token\n") == 2, err
    assert "not-the-token" not in err and TOKEN not in err


# --- the service under stack-gateway (M4 slice S8) ---------------------------------------

SERVICE = ROOTFS / "opt" / "bp" / "services" / "project-state"
CHECK = SERVICE / "data" / "check"
PROBE = SERVICE / "data" / "probe"
RUN = SERVICE / "run"


def run_check(env: dict[str, str], script: Path = CHECK) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script)], env={**os.environ, **env},
                          capture_output=True, text=True, timeout=30)


# The shipped check sends the token only to the exporter's fixed port on loopback (step A
# review 5): nothing in the environment can point it elsewhere. The tests reach a test
# exporter through a copy of the image's tree (the check, the exporter and the reader both
# import from /opt/bp/lib) whose ENDPOINT and LISTEN lines name a free port. The image never
# ships such a copy.
SHIPPED_CHECK_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8300)\n'
SHIPPED_LISTEN = 'LISTEN = ("127.0.0.1", 8300)\n'
SHEBANG = "#!/usr/bin/python3 -I\n"


def tree_at(tmp_path: Path, port: int) -> Path:
    """A copy of the image's /opt/bp with the exporter and its check on ``port``, each
    started by this test run's Python: <copy>/services/project-state is what the gateway
    runs."""
    base = tmp_path / f"bp-{port}"
    for sub in ("lib", "libexec", "services/project-state/data"):
        (base / sub).mkdir(parents=True)
    (base / "lib" / "secretfile.py").write_bytes(
        (ROOTFS / "opt" / "bp" / "lib" / "secretfile.py").read_bytes())
    here = f"#!{sys.executable} -I\n"
    for src, dest, line in ((EXPORTER, base / "libexec" / "bp-project-state", SHIPPED_LISTEN),
                            (CHECK, base / "services" / "project-state" / "data" / "check",
                             SHIPPED_CHECK_ENDPOINT)):
        text = src.read_text()
        assert text.count(line) == 1, f"{src.name}: the fixed address line moved"
        assert text.startswith(SHEBANG), src
        text = here + text[len(SHEBANG):]
        dest.write_text(text.replace(line, line.replace("8300", str(port))))
        dest.chmod(0o755)
    run = base / "services" / "project-state" / "run"
    run.write_text(f"#!/bin/sh\nexec 2>&1\nexec {base / 'libexec' / 'bp-project-state'}\n")
    run.chmod(0o755)
    (base / "services" / "project-state" / "data" / "probe").write_bytes(PROBE.read_bytes())
    return base


def check_at(tmp_path: Path, port: int) -> Path:
    return tree_at(tmp_path, port) / "services" / "project-state" / "data" / "check"


def test_the_service_directory_is_in_the_gateway_s_form():
    """The form the -python-services image's services have (tests/unit/
    test_python_services_runtime.py): exactly run, data/check and data/probe; run is a shell
    script that sets nothing and execs the exporter; the check runs with the image's Python."""
    files = sorted(str(p.relative_to(SERVICE)) for p in SERVICE.rglob("*") if p.is_file())
    assert files == ["data/check", "data/probe", "run"], files
    for script, shebang in ((RUN, "#!/bin/sh\n"), (CHECK, SHEBANG), (EXPORTER, SHEBANG)):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script
    assert not os.access(PROBE, os.X_OK)
    code = [line for line in RUN.read_text().splitlines()[1:] if not line.startswith("#")]
    assert code == ["exec 2>&1", "cd /", "exec /opt/bp/libexec/bp-project-state"], code
    # The exporter's old check, the image's Docker check, is gone: /opt/bp/bin/healthcheck is
    # the gateway's own now (tests/unit/test_workspace_image.py).
    assert not (ROOTFS / "opt" / "bp" / "bin").exists()


def test_the_probe_declares_the_answer_only_the_exporter_gives(served):
    """data/probe, read with the gateway's own parser: GET /v1/summary without a token must
    answer 401 with the exporter's own words. The real exporter answers exactly that; the
    gateway's own listeners (404 "not found") and any other service do not."""
    from test_python_services_runtime import load_gateway
    gateway = load_gateway()
    probe = gateway.read_probe(PROBE)
    assert probe == gateway.Probe("/v1/summary", (401,), "bp-project-state: token refused")
    s, _, _ = served
    status, body = gateway.http_get(s.port, probe.path, 5)
    assert status in probe.statuses and probe.contains.encode() in body
    assert probe.contains.encode() in REFUSAL


def test_the_check_asks_for_the_summary_with_the_token(served, tmp_path):
    s, work, token = served
    check = check_at(tmp_path, s.port)
    ok = run_check({"BP_STATE_TOKEN": str(token)}, check)
    assert (ok.returncode, ok.stdout) == (
        0, "project-state: ok: the exporter read /work (a current run, 0 skipped)\n"), ok
    wrong = tmp_path / "wrong"
    wrong.write_text("not-the-token")
    wrong.chmod(0o640)  # the reader's rule (review 4)
    bad = run_check({"BP_STATE_TOKEN": str(wrong)}, check)
    assert bad.returncode == 1 and "answered 401" in bad.stdout, bad
    missing = run_check({"BP_STATE_TOKEN": str(tmp_path / "no")}, check)
    assert missing.returncode == 1 and "cannot read the token" in missing.stdout, missing
    s.exporter.root = str(work / "absent")
    down = run_check({"BP_STATE_TOKEN": str(token)}, check)
    assert down.returncode == 1 and "answered 503" in down.stdout, down
    for proc in (ok, bad, missing, down):
        assert TOKEN not in proc.stdout + proc.stderr
        assert proc.stdout.startswith("project-state: ") and proc.stdout.count("\n") == 1, proc


@pytest.mark.parametrize("body", [b'{"schema": "bp-service-health/1"}', b"ok", b"[]"])
def test_the_check_needs_a_summary_not_just_a_200(tmp_path, body):
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o640)  # the reader's rule (review 4)
    try:
        proc = run_check({"BP_STATE_TOKEN": str(token)},
                         check_at(tmp_path, server.server_address[1]))
    finally:
        server.shutdown()
    assert proc.returncode == 1
    assert proc.stdout == ("project-state: GET /v1/summary did not answer a bp-project-state/1 "
                           "document\n")


def test_the_check_fails_when_nothing_answers(tmp_path):
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o640)  # the reader's rule (review 4)
    proc = run_check({"BP_STATE_TOKEN": str(token)}, check_at(tmp_path, 1))
    assert proc.returncode == 1 and proc.stdout.startswith("project-state: GET /v1/summary "
                                                           "failed: "), proc


@pytest.mark.parametrize("variable", ["BP_STATE_PORT", "BP_STATE_URL", "BP_STATE_HOST",
                                      "BP_GATEWAY_FORWARD"])
def test_the_check_sends_the_token_only_to_the_exporter_s_fixed_port(tmp_path, variable):
    """Step A review 5, finding 1's pattern: the SHIPPED check, with a variable pointing at
    another loopback listener that answers like the exporter, sends that listener nothing,
    so not the token."""
    import http.server

    seen: list[str] = []
    body = json.dumps({"schema": "bp-project-state/1", "current": None}).encode()

    class Mimic(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization") or "")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mimic)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o640)
    port = server.server_address[1]
    value = {"BP_STATE_PORT": str(port), "BP_STATE_URL": f"http://127.0.0.1:{port}",
             "BP_STATE_HOST": f"127.0.0.1:{port}", "BP_GATEWAY_FORWARD": f"8180:{port}"}[variable]
    try:
        proc = run_check({variable: value, "BP_STATE_TOKEN": str(token)})
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [], f"the check sent another listener {len(seen)} requests"
    assert TOKEN not in proc.stdout + proc.stderr


def env_names(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text)))


def test_the_check_and_the_exporter_share_one_fixed_port():
    """By construction: the check's destination is one constant line on loopback, the
    exporter listens on the same address as a constant, and neither reads a variable that
    could move it. The check reads only where the token file is and its request timeout;
    the exporter only the folder and the token file (S8: no longer the peers it allows)."""
    check = CHECK.read_text()
    exporter = EXPORTER.read_text()
    assert check.count(SHIPPED_CHECK_ENDPOINT) == 1
    assert env_names(check) == ["BP_CHECK_REQUEST_TIMEOUT", "BP_STATE_TOKEN"], env_names(check)
    assert exporter.count(SHIPPED_LISTEN) == 1
    assert env_names(exporter) == ["BP_STATE_ROOT", "BP_STATE_TOKEN"], env_names(exporter)
    for text in (check, exporter):
        assert "BP_STATE_PORT" not in text and "BP_STATE_LISTEN" not in text
        assert "getenv" not in text and "argv" not in text
    # The run script sets nothing and passes nothing: the two defaults are the compose paths.
    assert "BP_" not in "".join(line for line in RUN.read_text().splitlines()
                                if not line.startswith("#"))
    assert 'os.environ.get("BP_STATE_ROOT", "/work")' in exporter
    for text in (check, exporter):
        assert text.count('os.environ.get("BP_STATE_TOKEN", "/secrets/project-state/token")') == 1


def test_the_scripts_import_the_standard_library_only():
    src = EXPORTER.read_text(encoding="utf-8") + CHECK.read_text(encoding="utf-8")
    mods = set(re.findall(r"^\s*(?:import|from)\s+([a-z_][a-z0-9_]*)", src, re.M))
    # secretfile: the stack's one secret reader, shipped beside them (step A review 4).
    assert mods and mods <= set(sys.stdlib_module_names) | {"__future__", "secretfile"}, mods
    reader = (ROOTFS / "opt" / "bp" / "lib" / "secretfile.py").read_text(encoding="utf-8")
    used = set(re.findall(r"^\s*(?:import|from)\s+([a-z_][a-z0-9_]*)", reader, re.M))
    assert used <= set(sys.stdlib_module_names) | {"__future__"}, used


# --- the real gateway with the real exporter as its child --------------------------------

from test_python_services_runtime import free_port, start_gateway, wait_until  # noqa: E402,F401
from test_python_services_runtime import get as gateway_get  # noqa: E402


def test_the_gateway_carries_the_exporter(start_gateway, tmp_path):
    """S8, end to end without a container: the -python-services image's stack-gateway (the
    file the -workspace image copies) starts the exporter as its one child, and its one
    verdict is green only when the child runs, data/check read a summary with the token and
    the relay probe got the exporter's own 401. Through the relay the summary needs the
    token, exactly as on the exporter's own port; when the token file goes, every surface
    turns red with the check's reason; no token reaches an answer or the gateway's log."""
    work = tmp_path / "work"
    work.mkdir()
    put(work, "p", {"project_name": "through the relay"})
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o640)  # the reader's rule (review 4)
    port = free_port()
    tree = tree_at(tmp_path, port)
    gw = start_gateway("project-state", tree / "services", target=port,
                       BP_STATE_ROOT=str(work), BP_STATE_TOKEN=str(token))
    wait_until(lambda: gateway_get(gw.health, "/healthz")[0] == 200)
    assert gateway_get(gw.health, "/healthz") == (
        200, f"stack-gateway: ok: project-state: project-state: ok: the exporter read /work "
             f"(a current run, 0 skipped); relay :{gw.relay} reaches project-state (GET "
             f"/v1/summary: HTTP 401, bp-project-state: token refused)\n")
    status, report = gateway_get(gw.health, "/healthz/services")
    entry = json.loads(report)["services"]
    assert status == 200 and [(e["name"], e["state"]) for e in entry] == [
        ("project-state", "green")], report
    # The relay is what bphome asks (project-state:8180 in the stack).
    status, body = get(gw.relay)
    assert status == 200 and json.loads(body)["current"]["name"] == "through the relay"
    assert get(gw.relay, token=None) == (401, REFUSAL)
    assert get(gw.relay, token="not-the-token") == (401, REFUSAL)
    token.unlink()
    status, line = gateway_get(gw.health, "/healthz")
    assert status == 503 and line.startswith("project-state: cannot read the token at "), line
    status, report = gateway_get(gw.health, "/healthz/services")
    assert status == 503 and json.loads(report)["services"][0]["state"] == "red", report
    assert get(gw.relay)[0] == 503
    assert TOKEN not in gw.stderr() + line + report


def test_open_decisions_reach_the_summary_as_text(ps):
    """The owner's ruling W12 (2026-11-23): the Project view lists the open decisions. Both
    shapes are read: a string is its text; an object gives the first non-empty question,
    decision or detail (else its id), with id, status and owner as text and blocking only as
    a boolean. Nothing else of the object is carried."""
    doc = {"project_name": "p", "open_decisions": [
        "Pick a\x00 database",
        {"id": "D1", "question": "Which region?", "status": "open", "owner": "Marc",
         "blocking": True, "options": ["a", "b"], "raised_at": "2026-11-23"},
        {"id": "D2", "detail": "Name the product", "blocking": "yes"},
        {"id": "D3"},
        {"status": "open"},
        "",
    ]}
    out = ps.summarize(doc)
    assert out["problems"] == []
    assert out["decisions_total"] == 4
    assert out["decisions"] == [
        {"text": "Pick a database", "id": None, "status": None, "owner": None, "blocking": None},
        {"text": "Which region?", "id": "D1", "status": "open", "owner": "Marc", "blocking": True},
        {"text": "Name the product", "id": "D2", "status": None, "owner": None, "blocking": None},
        {"text": "D3", "id": "D3", "status": None, "owner": None, "blocking": None},
    ]


def test_open_decisions_out_of_form_are_a_problem_not_a_crash(ps):
    for value, why in (({"a": 1}, "a list"), ([1], "every item is a string or an object")):
        out = ps.summarize({"open_decisions": value})
        assert out["decisions"] is None and out["decisions_total"] == 0
        assert out["problems"] == [f"open_decisions: not in the kernel schema's form ({why})"]
    assert ps.summarize({})["decisions"] is None


def test_open_decisions_are_capped_and_counted(ps):
    out = ps.summarize({"open_decisions": [f"decision {i}" for i in range(30)]})
    assert len(out["decisions"]) == ps.MAX_DECISIONS == 24
    assert out["decisions_total"] == 30
    long = ps.summarize({"open_decisions": ["x" * 1000]})["decisions"][0]["text"]
    assert len(long) == ps.MAX_TEXT and long.endswith("…")
