"""bp-prd, the Terminal's command for an approved PRD (docs/design/prd-tool.md): it places the
approved bytes in the project and compares them with what the Conductor read. The handed-over
files here are made by the home app's own prd.py, so the two sides agree on the format."""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO_ROOT / "home"), str(REPO_ROOT / "tests" / "unit")]

from bphome import prd  # noqa: E402
from bphome.store import Store  # noqa: E402

PROGRAM = REPO_ROOT / "images/workspace/rootfs/usr/local/bin/bp-prd"
BY = "EXAMPLE-admin-id-22chr"
TEXT = "# Shop\n\n## 1. Executive Summary\n\nSell *tea*.\n"
NEWER = TEXT.replace("tea", "coffee")
PLACED, RECORD = "docs/prd/tea-shop.md", "docs/prd/tea-shop.approval.json"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Desk:
    """A dashboard's store, the volume it hands files over in, and a project folder."""

    def __init__(self, tmp_path, monkeypatch):
        data = tmp_path / "data"
        data.mkdir(mode=0o700)
        self.handover, self.work = tmp_path / "handover", tmp_path / "work"
        self.handover.mkdir()
        self.project = self.work / "shop"
        self.project.mkdir(parents=True)
        self.prds = prd.Prds(Store(data), self.handover, lambda: 1_800_000_000.0)
        loader = importlib.machinery.SourceFileLoader("bp_prd", str(PROGRAM))
        spec = importlib.util.spec_from_loader("bp_prd", loader)
        self.program = importlib.util.module_from_spec(spec)
        monkeypatch.setattr(sys, "dont_write_bytecode", True)
        loader.exec_module(self.program)
        self.real = (self.program.HANDOVER, self.program.WORK, self.program.OWNER)
        self.program.HANDOVER = str(self.handover)
        self.program.WORK = str(self.work)
        self.program.OWNER = os.getuid()
        monkeypatch.chdir(self.project)

    def approved(self, text=TEXT, title="Tea shop"):
        doc = self.prds.create(title, "shop", text, "", BY)
        return self.prds.approve(doc.id, 1, sha(text), BY, lambda: None)

    def newer(self, doc, text=NEWER):
        doc = self.prds.save(doc.id, doc.latest.n, doc.title, doc.folder, text, "", BY)
        return self.prds.approve(doc.id, doc.latest.n, sha(text), BY, lambda: None)

    def file(self, doc) -> Path:
        return self.handover / f"prd-{doc.id}.json"

    def run(self, *argv) -> int:
        return self.program.main([str(a) for a in argv])

    def check(self, doc, text=TEXT, path=PLACED) -> int:
        return self.run("check", doc.id, sha(text), path)

    def read_by_conductor(self, digest, path=PLACED):
        (self.project / "conductor-state.json").write_text(
            json.dumps({"prd_intake": {"path": path, "sha256": digest}}))


@pytest.fixture
def desk(tmp_path, monkeypatch):
    return Desk(tmp_path, monkeypatch)


def test_the_program_reads_the_dashboard_s_files_only():
    text = PROGRAM.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n"), "no user site, no PYTHON* variable"
    assert stat.S_IMODE(PROGRAM.stat().st_mode) == 0o755
    compose = (REPO_ROOT / "compose.yaml").read_text()
    assert "source: approval-decisions, target: /data/approvals/decisions, read_only: true" in compose


def test_its_paths_and_owner_are_the_suite_s(desk):
    assert desk.real == ("/data/approvals/decisions", "/work", 7108)


def test_place_writes_the_approved_bytes_and_their_record(desk, capsys):
    doc = desk.approved()
    assert desk.run("place", doc.id, sha(TEXT)) == 0
    assert Path(PLACED).read_bytes() == TEXT.encode()
    assert json.loads(Path(RECORD).read_text()) == {
        "schema": "bp-prd-approval/1", "id": doc.id, "version": 1, "sha256": sha(TEXT),
        "approved_at": doc.approved.at, "by": BY}
    assert ("\n/conductor-dev:conduct new --prd docs/prd/tea-shop.md "
            f"--expect-sha256 {sha(TEXT)}\n") in capsys.readouterr().out
    assert sorted(os.listdir("docs/prd")) == ["tea-shop.approval.json", "tea-shop.md"]
    assert desk.run("place", doc.id, sha(TEXT)) == 0, "twice is the same as once"


def test_a_folder_s_name_is_printed_without_its_control_characters(desk, monkeypatch, capsys):
    folder = desk.work / "a\x1b]0;title\x07b"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert desk.run("place", desk.approved().id, sha(TEXT), "--here") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "a\\x1b]0;title\\x07b/docs/prd/" in out


def test_a_newer_approval_replaces_an_unedited_copy(desk):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    doc = desk.newer(doc)
    assert desk.run("place", doc.id, sha(TEXT)) == 1, "the old command no longer names the approval"
    assert Path(PLACED).read_text() == TEXT
    assert desk.run("place", doc.id, sha(NEWER)) == 0
    assert Path(PLACED).read_text() == NEWER
    assert json.loads(Path(RECORD).read_text())["version"] == 2


@pytest.mark.parametrize("record", ["kept", "gone", "damaged"])
def test_an_edited_copy_is_kept_unless_told(desk, capsys, record):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    Path(PLACED).write_text("mine\n")
    if record == "gone":
        Path(RECORD).unlink()
    elif record == "damaged":
        Path(RECORD).write_text("{")
    assert desk.run("place", doc.id, sha(TEXT)) == 1
    assert Path(PLACED).read_text() == "mine\n" and "--replace" in capsys.readouterr().err
    assert desk.run("place", doc.id, sha(TEXT), "--replace") == 0
    assert Path(PLACED).read_text() == TEXT


def test_another_prd_s_copy_is_never_replaced(desk, capsys):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    record = json.loads(Path(RECORD).read_text())
    Path(RECORD).write_text(json.dumps({**record, "id": "f" * 32}))
    assert desk.run("place", doc.id, sha(TEXT), "--replace") == 1
    assert "another PRD" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [(), ("place",), ("place", "x", "y"), ("place", "../a", "0" * 64),
                                  ("place", "0" * 32, "0" * 63), ("check",), ("rm", "x"),
                                  ("place", "0" * 32, "0" * 64, "--force")])
def test_other_words_are_refused(desk, capsys, argv):
    assert desk.run(*argv) == 2
    assert "bp-prd place" in capsys.readouterr().err
    assert os.listdir(".") == []


def test_an_unapproved_or_withdrawn_prd_is_not_placed(desk, capsys):
    doc = desk.approved()
    assert desk.run("place", "0" * 32, sha(TEXT)) == 1
    assert desk.run("place", doc.id, "0" * 64) == 1
    desk.prds.withdraw(doc.id, 1, sha(TEXT), lambda: None)
    assert desk.run("place", doc.id, sha(TEXT)) == 1
    assert "not approved" in capsys.readouterr().err and os.listdir(".") == []


def test_only_the_dashboard_s_own_whole_file_is_believed(desk, tmp_path):
    doc = desk.approved()
    good, file = desk.file(doc).read_text(), desk.file(doc)
    fields = json.loads(good)
    for change in ({"text": NEWER}, {"id": "f" * 32}, {"schema": "x"}, {"name": "../../x"},
                   {"version": "1"}, {"by": "a b"}, {"text": 5}):
        file.write_text(json.dumps({**fields, **change}))
        assert desk.run("place", doc.id, sha(TEXT)) == 1, change
    for text in ("", "[]", "{", "[" * 100_000):
        file.write_text(text)
        assert desk.run("place", doc.id, sha(TEXT)) == 1, text[:3]
    file.write_text(good)
    desk.program.OWNER = os.getuid() + 1
    assert desk.run("place", doc.id, sha(TEXT)) == 1, "another account's file"
    desk.program.OWNER = os.getuid()
    os.link(file, tmp_path / "second")
    assert desk.run("place", doc.id, sha(TEXT)) == 1, "a file with a second name"
    file.unlink()
    file.symlink_to(tmp_path / "second")
    assert desk.run("place", doc.id, sha(TEXT)) == 1, "a link"
    file.unlink()
    os.mkfifo(file)
    assert desk.run("place", doc.id, sha(TEXT)) == 1, "a pipe"
    assert os.listdir(".") == []


@pytest.mark.parametrize("link", ["docs", "docs/prd", PLACED, RECORD])
def test_no_link_in_the_project_is_followed(desk, tmp_path, link):
    doc = desk.approved()
    outside = tmp_path / "outside"
    is_file = link in (PLACED, RECORD)
    if is_file:
        outside.write_text("theirs\n")
    else:
        outside.mkdir()
    Path(link).parent.mkdir(parents=True, exist_ok=True)
    Path(link).symlink_to(outside)
    assert desk.run("place", doc.id, sha(TEXT), "--replace") == 1
    assert outside.read_text() == "theirs\n" if is_file else os.listdir(outside) == []


def test_it_works_in_a_project_folder_only(desk, tmp_path, monkeypatch, capsys):
    doc = desk.approved()
    for place in (desk.work, tmp_path):
        monkeypatch.chdir(place)
        assert desk.run("place", doc.id, sha(TEXT)) == 1
        assert "project's folder" in capsys.readouterr().err and not (place / "docs").exists()


def test_check_compares_the_approval_the_file_and_the_conductor(desk, capsys):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    capsys.readouterr()
    assert desk.check(doc) == 1
    assert "has not recorded a PRD" in capsys.readouterr().out
    desk.read_by_conductor(sha(TEXT))
    assert desk.check(doc) == 0
    out = capsys.readouterr().out
    assert "version 1" in out and out.count(sha(TEXT)) == 3
    assert "names the approved version" in out and "an agent can write" in out
    desk.read_by_conductor(sha(NEWER))
    assert desk.check(doc) == 1
    assert "The Conductor read other bytes" in capsys.readouterr().out
    desk.read_by_conductor(sha(TEXT))
    Path(PLACED).write_text(NEWER)
    assert desk.check(doc) == 1
    assert "The project's file has other bytes" in capsys.readouterr().out


def test_check_says_that_an_approval_is_gone_or_newer(desk, capsys):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    desk.read_by_conductor(sha(TEXT))
    desk.newer(doc)
    assert desk.check(doc) == 1
    assert "version 2" in capsys.readouterr().err
    assert desk.check(doc, NEWER) == 1, "the project has the older bytes"
    assert "The project's file has other bytes" in capsys.readouterr().out
    desk.prds.withdraw(doc.id, 2, sha(NEWER), lambda: None)
    assert desk.check(doc, NEWER) == 1
    assert "not approved" in capsys.readouterr().err


@pytest.mark.parametrize("state", ["{", "[]", '{"prd_intake": 1}', '{"prd_intake": {"sha256": 1}}',
                                   "[" * 100_000])
def test_check_never_passes_on_a_state_it_cannot_read(desk, state):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    Path("conductor-state.json").write_text(state)
    assert desk.check(doc) == 1


@pytest.mark.parametrize("path", ["docs/prd/none.md", "tea-shop.txt", "docs/prd/TEA.md",
                                  "../shop/docs/prd/tea-shop.md", "/etc/passwd"])
def test_check_takes_a_placed_prd_only(desk, path, capsys):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    desk.read_by_conductor(sha(TEXT))
    capsys.readouterr()
    assert desk.check(doc, path=path) in (1, 2)
    assert "names the approved version" not in capsys.readouterr().out


def test_check_believes_the_command_and_never_the_project_s_own_record(desk, capsys):
    """An agent can write everything in the project: the text, approval.json and the Conductor's
    state. Another PRD's approval, still valid, must not make the check pass."""
    doc, other = desk.approved(), desk.approved(NEWER, "Other thing")
    desk.run("place", doc.id, sha(TEXT))
    Path(PLACED).write_text(NEWER)
    Path(RECORD).write_text(json.dumps({**json.loads(Path(RECORD).read_text()), "id": other.id,
                                        "sha256": sha(NEWER)}))
    desk.read_by_conductor(sha(NEWER))
    assert desk.check(doc) == 1
    assert "The project's file has other bytes" in capsys.readouterr().out
    assert desk.check(other, NEWER) == 1, "the id and the hash are the other PRD's, not the name"
    assert "is for docs/prd/other-thing.md" in capsys.readouterr().err
    assert desk.run("check", PLACED) == 2, "without the id and the hash it compares nothing"
    desk.prds.withdraw(doc.id, 1, sha(TEXT), lambda: None)
    capsys.readouterr()
    assert desk.check(doc) == 1
    assert "not approved" in capsys.readouterr().err


def test_check_needs_no_record_in_the_project(desk):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    desk.read_by_conductor(sha(TEXT))
    Path(RECORD).unlink()
    assert desk.check(doc) == 0


@pytest.mark.parametrize("where", ["other", "shop/sub"])
def test_another_project_s_folder_needs_a_word(desk, monkeypatch, capsys, where):
    doc = desk.approved()
    elsewhere = desk.work / where
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    assert desk.run("place", doc.id, sha(TEXT)) == 1
    err = capsys.readouterr().err
    assert "/shop" in err and "--here" in err and not (elsewhere / "docs").exists()
    assert desk.run("place", doc.id, sha(TEXT), "--here") == 0 and (elsewhere / PLACED).exists()
    assert desk.run("check", doc.id, sha(TEXT), PLACED) == 1 and "--here" in capsys.readouterr().err
    desk.run("check", doc.id, sha(TEXT), PLACED, "--here")
    assert "Approved " in capsys.readouterr().out
    assert desk.run("place", doc.id, sha(TEXT), "--replace", "--here") == 0


def test_a_file_handed_over_without_its_folder_is_not_used(desk, capsys):
    """One that an earlier dashboard wrote: the next start writes it again."""
    doc = desk.approved()
    fields = json.loads(desk.file(doc).read_text())
    del fields["folder"]
    desk.file(doc).chmod(0o600)
    desk.file(doc).write_text(json.dumps(fields))
    assert desk.run("place", doc.id, sha(TEXT)) == 1
    err = capsys.readouterr().err
    # A restart alone keeps the container of the earlier version, and "up" alone keeps one that
    # is current: the two together write the file again in both cases.
    assert "docker compose up -d bphome, then docker compose restart bphome" in err


def test_a_user_s_own_approval_json_is_kept_unless_told(desk, capsys):
    doc = desk.approved()
    Path(RECORD).parent.mkdir(parents=True)
    Path(RECORD).write_text('{"mine": true}')
    assert desk.run("place", doc.id, sha(TEXT)) == 1
    err = capsys.readouterr().err
    assert "approval.json" in err and "--replace" in err
    assert Path(RECORD).read_text() == '{"mine": true}' and not Path(PLACED).exists()
    assert desk.run("place", doc.id, sha(TEXT), "--replace") == 0
    assert json.loads(Path(RECORD).read_text())["id"] == doc.id


@pytest.mark.skipif(os.getuid() == 0, reason="root reads every file")
def test_a_state_file_that_cannot_be_read_gets_its_own_hint(desk, capsys, tmp_path):
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    state, hint = Path("conductor-state.json"), "must be a file of its own, not a link"
    (tmp_path / "elsewhere").write_text("{}")
    state.symlink_to(tmp_path / "elsewhere")
    capsys.readouterr()
    assert desk.check(doc) == 1
    err = capsys.readouterr().err
    assert "conductor-state.json" in err and hint in err and "docs/prd" not in err
    state.unlink()
    state.write_text("{}")
    state.chmod(0)
    assert desk.check(doc) == 1
    err = capsys.readouterr().err
    assert "conductor-state.json: Permission denied" in err and "link" not in err
    state.unlink()
    Path(PLACED).unlink()
    Path(PLACED).symlink_to(tmp_path / "elsewhere")
    assert desk.check(doc) == 1
    assert "A link in docs/prd is not followed" in capsys.readouterr().err


@pytest.mark.parametrize("path, said", [("docs/prd/else.md", "'docs/prd/else.md'"),
                                        ("\x1b[31m", "'\\x1b[31m'"), (None, "no file"),
                                        (5, "no file")])
def test_a_record_of_another_file_is_not_the_same(desk, capsys, path, said):
    """The right SHA-256 is not enough: the run may have been started from a copy."""
    doc = desk.approved()
    desk.run("place", doc.id, sha(TEXT))
    desk.read_by_conductor(sha(TEXT), path)
    capsys.readouterr()
    assert desk.check(doc) == 1
    out = capsys.readouterr().out
    assert f"The Conductor's record names {said}, not {PLACED}." in out
    assert "All three are the same" not in out and "\x1b" not in out
