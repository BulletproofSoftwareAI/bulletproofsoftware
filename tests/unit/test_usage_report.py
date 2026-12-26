"""bp-usage-report: the terminal's measured token use, sent to agent-economics (v1.0.8).

Session records here are made up, in the shape Claude Code writes. The door is a stand-in that
remembers each request; tests/unit/test_economics_serve.py tests the real one, and the last
test here sends this program's records through its check.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import tracemalloc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BP = REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp"
PROGRAM = BP / "libexec" / "bp-usage-report"
SERVE = REPO_ROOT / "images/node-services/rootfs/opt/bp/libexec/economics-serve"
BEARER = "u" * 43
SECRET_TEXT = "PROMPT-TEXT-THAT-MUST-STAY"
PROJECT = "-work-customer-project-name"


def load(name: str, path: Path):
    sys.path.insert(0, str(BP / "lib"))
    try:
        loader = importlib.machinery.SourceFileLoader(name, str(path))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
        loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(BP / "lib"))


@pytest.fixture
def report():
    return load("bp_usage_report", PROGRAM)


class Door(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.got: list[tuple[str, str, dict]] = []
        self.statuses: list[int] = []
        super().__init__(("127.0.0.1", 0), DoorRequest)

    @property
    def records(self) -> list[dict]:
        return [record for _, _, record in self.got]


class DoorRequest(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.got.append((self.path, self.headers["Authorization"], body))
        self.send_response(self.server.statuses.pop(0) if self.server.statuses else 200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


@pytest.fixture
def door():
    server = Door()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def place(tmp_path, report, door, monkeypatch):
    """A reporter over an empty projects folder that has made its baseline."""
    monkeypatch.setattr(report, "STATUS", str(tmp_path / "usage"), raising=False)

    class Place:
        root = tmp_path / "projects"
        state = tmp_path / "state"
        token = tmp_path.resolve() / "token"

        def status(self) -> dict:
            return json.loads((tmp_path / "usage").read_text())

        def start(self):
            self.reporter = report.Reporter(str(self.root), str(self.state),
                                            door.server_address, str(self.token))
            return self.reporter

        def write(self, *lines: dict, name: str = "one.jsonl", mode: str = "a") -> Path:
            path = self.root / PROJECT / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open(mode) as f:
                f.writelines(json.dumps(line) + "\n" for line in lines)
            return path

    p = Place()
    p.root.mkdir()
    p.state.mkdir()
    p.token.write_text(BEARER + "\n")
    p.token.chmod(0o440)
    p.start().round()
    return p


def said(message="m1", put=100, out=20, read=0, made=0, model="claude-opus-4-8",
         session="11111111-2222-3333-4444-555555555555", **more) -> dict:
    """One assistant line as Claude Code writes it, with text around the numbers."""
    return {"type": "assistant", "sessionId": session, "cwd": "/work/customer-project-name",
            "gitBranch": SECRET_TEXT, "isSidechain": False, "uuid": "u-1",
            "message": {"id": message, "role": "assistant", "model": model,
                        "content": [{"type": "text", "text": SECRET_TEXT}],
                        "usage": {"input_tokens": put, "output_tokens": out,
                                  "cache_read_input_tokens": read,
                                  "cache_creation_input_tokens": made}}, **more}


def counts(record: dict) -> tuple[int, int, int]:
    return record["input_tokens"], record["output_tokens"], record["cache_read_tokens"]


# --- what is counted ---------------------------------------------------------------------


def test_a_session_s_messages_become_one_record_of_numbers(place, door):
    place.write({"type": "user", "message": {"content": SECRET_TEXT}},
                said("m1", 100, 20, read=9000, made=50), said("m2", 10, 5, read=1000))
    place.reporter.round()
    (path, auth, record), = door.got
    assert (path, auth) == ("/usage", f"Bearer {BEARER}")
    assert set(record) == {"id", "session", "kind", "model", "input_tokens", "output_tokens",
                           "cache_read_tokens"}
    assert counts(record) == (160, 25, 10000)
    assert (record["kind"], record["model"]) == ("main", "claude-opus-4-8")
    place.reporter.round()
    assert len(door.got) == 1, "nothing new: nothing sent"


def test_no_text_and_no_name_leaves_or_is_logged_or_kept(place, door, capfd):
    session = "11111111-2222-3333-4444-555555555555"
    place.write(said(), said("m2", model="gpt-secret-name"))
    door.statuses = [500]
    place.reporter.round()
    place.reporter.round()
    log = capfd.readouterr().err
    kept = (place.state / "state.json").read_text()
    for text in (json.dumps(door.got), log, kept):
        for word in (SECRET_TEXT, "customer-project-name", "one.jsonl", session, "gpt-secret-name"):
            assert word not in text, word
    assert BEARER not in log + kept
    assert re.fullmatch(r"[0-9a-f]{32}", door.records[0]["session"])


def test_a_message_on_several_lines_counts_once_with_its_largest_figures(place, door):
    place.write(said("m1", 100, 1), said("m1", 100, 1))
    place.reporter.round()
    place.write(said("m1", 100, 340))
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(100, 1, 0), (0, 339, 0)]


def test_a_resumed_session_s_copied_messages_are_not_counted_again(place, door):
    place.write(said("m1"), said("m2"))
    place.reporter.round()
    place.write(said("m1"), said("m2"), said("m3", 7, 3), name="resumed.jsonl")
    place.reporter.round()
    assert counts(door.records[-1]) == (7, 3, 0) and len(door.got) == 2


def test_subagents_models_and_sessions_stand_apart(place, door):
    place.write(said("m1"), said("m2", model="claude-haiku-4-5[1m]"), said("m3", session="other"))
    place.write(said("m4", 1, 1), name="abc/subagents/agent-1.jsonl")
    place.write(said("m5", 2, 2, isSidechain=True))
    place.reporter.round()
    assert sorted((r["model"], r["kind"], counts(r)) for r in door.records) == [
        ("claude-haiku-4-5", "main", (100, 20, 0)), ("claude-opus-4-8", "main", (100, 20, 0)),
        ("claude-opus-4-8", "main", (100, 20, 0)), ("claude-opus-4-8", "subagent", (3, 3, 0))]
    assert len({r["session"] for r in door.records}) == 2


def test_use_from_before_the_first_run_is_not_added(tmp_path, place, door, report):
    place.write(said("old", 5000, 5000))
    (place.state / "state.json").unlink()
    place.start().round()
    assert door.got == []
    # An old message that a resumed session copies is known too.
    place.write(said("old", 5000, 5000), said("new", 1, 2), name="two.jsonl")
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(1, 2, 0)]


@pytest.mark.parametrize("line", [
    "not json\n", '{"usage"\n', "[1]\n", json.dumps({"type": "assistant", "message": 5}) + "\n",
    json.dumps(said(put=-5, out=True)) + "\n", json.dumps(said(put="9", out=1.5)) + "\n",
    json.dumps(said(put=10**15, out=0)) + "\n", json.dumps(said(put=0, out=0)) + "\n",
    json.dumps(said(message=None)) + "\n", '{"usage":' + "[" * 100000 + "\n"])
def test_a_damaged_line_counts_nothing_and_stops_nothing(place, door, line):
    path = place.write()
    with path.open("a") as f:
        f.write(line)
    place.write(said("good", 3, 4))
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(3, 4, 0)]


def test_a_line_still_being_written_waits(place, door):
    text = json.dumps(said()) + "\n"
    path = place.write()
    with path.open("a") as f:
        f.write(text[:80])
    place.reporter.round()
    assert door.got == []
    with path.open("a") as f:
        f.write(text[80:])
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(100, 20, 0)]


def test_a_very_long_line_is_skipped_whole(place, door, report, monkeypatch):
    monkeypatch.setattr(report, "MAX_LINE", 2000)
    place.write(said("long", padding="x" * 5000), said("m2", 3, 4))
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(3, 4, 0)]


def test_a_link_and_a_pipe_are_not_read(place, door, tmp_path):
    outside = tmp_path / "outside.jsonl"
    outside.write_text(json.dumps(said()) + "\n")
    folder = place.write().parent
    (folder / "link.jsonl").symlink_to(outside)
    os.mkfifo(folder / "pipe.jsonl")
    place.reporter.round()
    assert door.got == []


def test_a_figure_over_the_limit_is_split_and_adds_up(place, door):
    place.write(said("m1", 1, 1, read=5 * 10**9))
    place.reporter.round()
    reads = [r["cache_read_tokens"] for r in door.records]
    assert len(reads) == 3 and max(reads) == 2147483647 and sum(reads) == 5 * 10**9
    assert sum(r["input_tokens"] for r in door.records) == 1


def test_remembered_messages_are_bounded_and_the_newest_are_kept(place, report, monkeypatch):
    monkeypatch.setattr(report, "MAX_SEEN", 3)
    place.write(*(said(f"m{i}") for i in range(6)))
    place.reporter.round()
    assert list(place.reporter.state["seen"]) == [report.digest("message", f"m{i}")
                                                  for i in (3, 4, 5)]


def test_a_message_that_is_no_longer_remembered_is_not_counted_again(place, door, report,
                                                                     monkeypatch):
    """More messages than MAX_SEEN from before the first run, then a resumed session's copy of
    them, also after a restart."""
    monkeypatch.setattr(report, "MAX_SEEN", 3)
    place.write(*(said(f"old{i}") for i in range(12)))
    (place.state / "state.json").unlink()
    place.start().round()
    place.write(*(said(f"old{i}") for i in range(12)), name="copy.jsonl")
    place.reporter.round()
    assert door.got == []
    place.start()
    place.write(*(said(f"old{i}") for i in range(12)), said("new", 1, 2), name="again.jsonl")
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(1, 2, 0)]
    # The same for messages that were counted.
    place.write(*(said(f"n{i}", 1, 0) for i in range(9)))
    place.reporter.round()
    place.write(*(said(f"n{i}", 1, 0) for i in range(9)), name="third.jsonl")
    place.reporter.round()
    assert sum(r["input_tokens"] for r in door.records) == 10


def test_without_the_file_of_older_messages_counting_starts_again_from_a_baseline(
        place, door, report, monkeypatch, capfd):
    monkeypatch.setattr(report, "MAX_SEEN", 3)
    place.write(*(said(f"m{i}") for i in range(9)))
    place.reporter.round()
    sent = len(door.got)
    (place.state / "older").write_bytes(b"short")
    place.write(*(said(f"m{i}") for i in range(9)), name="copy.jsonl")
    place.start().round()
    assert "counting starts again" in capfd.readouterr().err and len(door.got) == sent
    place.write(said("new", 1, 2))
    place.reporter.round()
    assert counts(door.records[-1]) == (1, 2, 0) and len(door.got) == sent + 1


def test_a_large_file_is_read_in_bounded_memory(tmp_path, report):
    root = tmp_path / "projects"
    root.mkdir()
    with (root / "big.jsonl").open("w") as f:
        for i in range(1500):
            f.write(json.dumps(said(f"m{i}", padding="x" * 20_000)) + "\n")
    assert (root / "big.jsonl").stat().st_size > 30_000_000
    tracemalloc.start()
    try:
        report.scan(None, str(root))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8_000_000, peak


# --- a record that can never be taken --------------------------------------------------------


def test_a_model_name_the_table_cannot_hold_is_skipped_counted_and_blocks_nothing(place, door):
    place.write(said("m1", model="claude-opus-" + "x" * 39), said("m2", 1, 2))
    place.reporter.round()
    place.write(said("m3", 3, 4))
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(1, 2, 0), (3, 4, 0)]
    assert place.status()["skipped"] == 1


def test_a_refused_record_is_counted_as_skipped_also_after_a_restart(place, door):
    place.write(said("m1"))
    door.statuses = [422]
    place.reporter.round()
    assert place.status()["skipped"] == 1
    place.start().round()
    assert place.status()["skipped"] == 1 and len(door.got) == 1


# --- a sign of life --------------------------------------------------------------------------


def test_every_round_leaves_a_sign_of_life_with_what_is_wrong(place, door):
    at = place.status()
    assert abs(at["time"] - time.time()) < 60
    # The clock that stands still while the computer sleeps, as the reporter's own pause does.
    assert abs(at["up"] - time.monotonic()) < 60 and at["since_up"] is None
    assert (at["trouble"], at["since"], at["skipped"]) == (None, None, 0)
    place.write(said())
    door.statuses = [503]
    place.reporter.round()
    bad = place.status()
    assert bad["trouble"] == "agent-economics answered 503" and bad["since"] is not None
    assert abs(bad["since_up"] - time.monotonic()) < 60
    place.reporter.round()
    assert place.status()["trouble"] is None


def test_a_trouble_that_is_over_is_not_kept_when_there_is_nothing_to_send(
        place, report, monkeypatch):
    real = report.save_state
    place.write(said("other", model="other-model"))
    monkeypatch.setattr(report, "save_state", lambda *a: (_ for _ in ()).throw(OSError(28, "full")))
    place.reporter.round()
    assert "cannot save the state" in place.status()["trouble"]
    monkeypatch.setattr(report, "save_state", real)
    place.reporter.round()
    assert place.status()["trouble"] is None


def test_a_worker_that_dies_is_started_again(tmp_path):
    """The program's own supervision: a killed worker, then one that fails, then one that says
    another reporter is running, which ends it."""
    runs = tmp_path / "runs"
    script = tmp_path / "drive.py"
    script.write_text(f"""
import importlib.machinery, importlib.util, os, signal, sys
sys.dont_write_bytecode = True
sys.path.insert(0, {str(BP / "lib")!r})
loader = importlib.machinery.SourceFileLoader("r", {str(PROGRAM)!r})
r = importlib.util.module_from_spec(importlib.util.spec_from_loader("r", loader))
loader.exec_module(r)
def work():
    with open({str(runs)!r}, "a") as f:
        f.write("x")
    n = os.path.getsize({str(runs)!r})
    if n == 1:
        os.kill(os.getpid(), signal.SIGKILL)
    return 1 if n == 2 else r.RUNNING
sys.exit(r.supervise(work, 0.01))
""")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and runs.read_text() == "xxx", done
    assert done.stderr.count("starting it again") == 2


# --- sending -----------------------------------------------------------------------------


def test_an_unconfirmed_record_is_sent_again_with_the_same_id_also_after_a_restart(place, door):
    place.write(said())
    door.statuses = [503]
    place.reporter.round()
    place.write(said("m2", 1, 1))
    place.start().round()
    first, again = door.records
    assert first == again, "the same record, the same id"
    place.reporter.round()
    assert counts(door.records[2]) == (1, 1, 0) and door.records[2]["id"] != first["id"]
    assert len(door.got) == 3


def test_a_record_is_on_the_disk_before_it_is_sent(place, door, report, monkeypatch):
    place.write(said())
    kept = []
    monkeypatch.setattr(report, "post", lambda a, b, r: kept.append(
        json.loads((place.state / "state.json").read_text())["pending"]) or 200)
    place.reporter.round()
    assert len(kept) == 1 and counts(kept[0][0]) == (100, 20, 0)
    assert json.loads((place.state / "state.json").read_text())["pending"] == []


def test_a_state_that_cannot_be_saved_sends_nothing(place, door, report, monkeypatch, capfd):
    place.write(said())
    real = report.save_state
    monkeypatch.setattr(report, "save_state", lambda *a: (_ for _ in ()).throw(OSError(28, "full")))
    place.reporter.round()
    place.reporter.round()
    assert door.got == [] and capfd.readouterr().err.count("cannot save the state") == 1
    monkeypatch.setattr(report, "save_state", real)
    place.reporter.round()
    assert [counts(r) for r in door.records] == [(100, 20, 0)]


@pytest.mark.parametrize("status", [400, 422])
def test_a_refused_record_is_dropped_with_a_line_and_the_next_is_sent(place, door, capfd, status):
    place.write(said("m1"), said("m2", 1, 2, session="other"))
    door.statuses = [status]
    place.reporter.round()
    assert len(door.got) == 2 and "refused a record" in capfd.readouterr().err
    place.reporter.round()
    assert len(door.got) == 2


@pytest.mark.parametrize("status", [401, 404, 429, 500, 503])
def test_any_other_answer_keeps_the_record_and_logs_once(place, door, capfd, status):
    place.write(said())
    door.statuses = [status, status]
    place.reporter.round()
    place.reporter.round()
    assert capfd.readouterr().err.count(f"answered {status}") == 1
    place.reporter.round()
    assert len(door.got) == 3 and "being recorded again" in capfd.readouterr().err
    assert place.reporter.state["pending"] == []


def test_an_unreachable_service_and_a_bad_token_file_keep_the_records(place, door, capfd):
    place.write(said())
    place.reporter.address = ("127.0.0.1", 1)
    place.reporter.round()
    assert "cannot be reached" in capfd.readouterr().err
    place.reporter.address = door.server_address
    place.token.chmod(0o644)
    place.reporter.round()
    assert "cannot read the ingest token" in capfd.readouterr().err and door.got == []
    place.token.chmod(0o440)
    place.reporter.round()
    assert len(door.got) == 1


# --- the state file ----------------------------------------------------------------------


def test_the_state_file_is_private(place):
    assert stat.S_IMODE((place.state / "state.json").stat().st_mode) == 0o600


@pytest.mark.parametrize("text", ["", "{", "[]", '{"version":1}', '{"version":9,"files":{},'
                                  '"seen":{},"pending":[]}',
                                  '{"version":1,"files":{"a":-1},"seen":{},"pending":[]}',
                                  '{"version":1,"files":{},"seen":{"a":[1]},"pending":[]}',
                                  '{"version":1,"files":{},"seen":{},"pending":[5]}'])
def test_a_damaged_state_starts_from_a_baseline_and_never_counts_twice(place, door, capfd, text):
    place.write(said())
    place.reporter.round()
    (place.state / "state.json").write_text(text)
    place.start().round()
    assert "counting starts again" in capfd.readouterr().err and len(door.got) == 1
    place.write(said("m9", 1, 1))
    place.reporter.round()
    assert counts(door.records[-1]) == (1, 1, 0)


# --- the program -------------------------------------------------------------------------


def test_it_takes_no_argument_and_is_constant(report):
    assert report.main(["x"]) == 2
    text = PROGRAM.read_text()
    assert os.access(PROGRAM, os.X_OK) and text.startswith("#!/usr/bin/python3 -I\n")
    assert "environ.get" not in text and "getenv" not in text and "urllib" not in text
    assert report.ADDRESS == ("agent-economics", 8180)
    assert report.TOKEN == "/secrets/workspace/agent-economics-ingest-token"


def test_the_records_are_what_the_cost_service_takes(place, door, report):
    """Both ends of the contract: the model rule and the limit are the door's own."""
    text = SERVE.read_text()
    assert report.MODEL.pattern.removesuffix("{0,42}") + "*" in text and "MAX_MODEL = 50" in text
    assert str(report.MAX_COUNT) in text.replace("_", "")
    # The table's column takes 50 characters.
    assert report.MODEL.fullmatch("claude-" + "x" * 43)
    assert not report.MODEL.fullmatch("claude-" + "x" * 44)
    for name in ("id", "session", "kind", "model", *report.FIGURES):
        assert f'"{name}"' in text, name
