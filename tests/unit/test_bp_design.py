"""bp-design, the Terminal's command for an approved design (docs/design/design-tool.md): it places
the approved text and images in the project and compares them later. The handed-over files here are
made by the home app's own design.py, so the two sides agree on the format and on the SHA-256."""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO_ROOT / "home"), str(REPO_ROOT / "tests" / "unit")]

from test_bphome_pictures import jpeg, png  # noqa: E402

from bphome import design  # noqa: E402
from bphome.store import Store  # noqa: E402

PROGRAM = REPO_ROOT / "images/workspace/rootfs/usr/local/bin/bp-design"
BY = "EXAMPLE-admin-id-22chr"
TEXT = "# Shop\n\n## Architecture\n\nFR-001 is the basket.\n"
PLACED, RECORD = "docs/design/tea-shop.md", "docs/design/tea-shop.approval.json"
IMAGE = "docs/design/tea-shop/login.png"


class Desk:
    """A dashboard's store, the volume it hands files over in, and a project folder."""

    def __init__(self, tmp_path, monkeypatch):
        data = tmp_path / "data"
        data.mkdir(mode=0o700)
        self.handover, self.work = tmp_path / "handover", tmp_path / "work"
        self.handover.mkdir()
        self.project = self.work / "shop"
        self.project.mkdir(parents=True)
        self.designs = design.Designs(Store(data), self.handover, lambda: 1_800_000_000.0)
        monkeypatch.setattr(sys, "dont_write_bytecode", True)
        loader = importlib.machinery.SourceFileLoader("bp_design", str(PROGRAM))
        spec = importlib.util.spec_from_loader("bp_design", loader)
        self.program = importlib.util.module_from_spec(spec)
        loader.exec_module(self.program)
        shared = self.program.prd
        self.real = (shared.HANDOVER, shared.WORK, shared.OWNER)
        shared.HANDOVER, shared.WORK, shared.OWNER = (
            str(self.handover), str(self.work), os.getuid())
        monkeypatch.chdir(self.project)

    def approve(self, doc):
        return self.designs.approve(doc.id, doc.latest.n, doc.latest.sha256, BY, lambda: None)

    def approved(self, *files):
        doc = self.designs.create("Tea shop", "shop", TEXT, "", BY)
        if files:
            doc = self.designs.attach(doc.id, 1, list(files), BY)
        return self.approve(doc)

    def place(self, doc, *more) -> int:
        return self.run("place", doc.id, doc.approved.sha256, *more)

    def check(self, doc, file=None) -> int:
        return self.run("check", doc.id, doc.approved.sha256, file or PLACED)

    def recorded(self, digest, path=PLACED):
        """What the Conductor writes at the start of a run (its docs/APPROVED-SOURCES.md)."""
        (self.project / "conductor-state.json").write_text(json.dumps(
            {"approved_sources": {"design": {"path": path, "sha256": digest}}}))

    def file(self, doc) -> Path:
        return self.handover / f"design-{doc.id}.json"

    def run(self, *argv) -> int:
        return self.program.main([str(a) for a in argv])


@pytest.fixture
def desk(tmp_path, monkeypatch):
    return Desk(tmp_path, monkeypatch)


LOGIN = ("login.png", png())


def test_it_starts_by_itself_with_the_suite_s_paths(desk):
    assert PROGRAM.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert stat.S_IMODE(PROGRAM.stat().st_mode) == 0o755
    assert desk.real == ("/data/approvals/decisions", "/work", 7108)
    got = subprocess.run([sys.executable, "-I", PROGRAM], capture_output=True, text=True)
    assert got.returncode == 2 and "bp-design place" in got.stderr


def test_place_writes_the_text_the_images_and_their_record(desk, capsys):
    doc = desk.approved(LOGIN, ("Card.JPG", jpeg()))
    assert desk.place(doc) == 0
    assert Path(PLACED).read_text() == TEXT and Path(IMAGE).read_bytes() == png()
    assert Path("docs/design/tea-shop/card.jpg").read_bytes() == jpeg()
    record = json.loads(Path(RECORD).read_text())
    assert (record["schema"], record["id"], record["version"], record["sha256"]) == (
        "bp-design-approval/1", doc.id, 2, doc.approved.sha256)
    assert sorted(record["images"]) == ["card.jpg", "login.png"]
    out = capsys.readouterr().out
    assert "2 images" in out and "design\nwith the PRD" in out
    assert (f"\n/conductor-dev:conduct new --design {PLACED} --expect-design-sha256 "
            f"{doc.approved.sha256} <what to build>. The design's images are in "
            "docs/design/tea-shop/\n") in out
    assert desk.place(doc) == 0, "twice is the same as once"


def test_check_compares_the_approval_the_files_and_the_conductor_s_record(desk, capsys):
    doc = desk.approved(LOGIN)
    desk.place(doc)
    capsys.readouterr()
    assert desk.check(doc) == 1
    out = capsys.readouterr().out
    assert "Conductor  nothing recorded" in out and "the same text and images" in out
    desk.recorded(doc.approved.sha256)
    assert desk.check(doc) == 0
    out = capsys.readouterr().out
    assert f"Conductor  {doc.approved.sha256}" in out and "not a proof" in out
    # The hash of the text alone is not the design's.
    desk.recorded(doc.versions[-1].text)
    assert desk.check(doc) == 1
    assert "started from another version" in capsys.readouterr().out
    desk.recorded(doc.approved.sha256)
    Path(IMAGE).write_text("x")
    assert desk.check(doc) == 1
    assert "login.png has other bytes" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["", "[]", "{", '{"approved_sources": 5}',
                                   '{"approved_sources": {"design": []}}',
                                   '{"approved_sources": {"design": {"sha256": "\\u001b[31m"}}}',
                                   '{"approved_sources": {"prd": {"sha256": "x"}}}'])
def test_a_state_file_without_a_design_s_hash_is_nothing_recorded(desk, capsys, state):
    doc = desk.approved()
    desk.place(doc)
    Path("conductor-state.json").write_text(state)
    capsys.readouterr()
    assert desk.check(doc) == 1
    out = capsys.readouterr().out
    assert "Conductor  nothing recorded" in out and "\x1b" not in out


def test_a_design_without_images_makes_no_folder(desk, capsys):
    doc = desk.approved()
    assert desk.place(doc) == 0
    assert sorted(os.listdir("docs/design")) == ["tea-shop.approval.json", "tea-shop.md"]
    out = capsys.readouterr().out
    assert f"--expect-design-sha256 {doc.approved.sha256} <what to build>\n" in out
    assert doc.approved.sha256 != doc.versions[-1].text and "images are in" not in out
    desk.recorded(doc.approved.sha256)
    assert desk.check(doc) == 0


@pytest.mark.parametrize("before", [(), ("docs",), ("docs", "docs/design")])
def test_a_refused_place_makes_no_folder(desk, capsys, before):
    doc = desk.approved(LOGIN)
    for folder in before:
        Path(folder).mkdir()
    if len(before) == 2:
        Path(PLACED).write_text("mine\n")
    else:
        desk.program.prd.foreign = lambda *_: True   # the one refusal that needs no file there
    assert desk.place(doc) == 1 and "nothing was placed" in capsys.readouterr().err
    assert [p.as_posix() for p in sorted(Path().rglob("*")) if p.is_dir()] == list(before)


@pytest.mark.parametrize("depth, line", [(2, "belongs to another design"), (3, "changed in this")])
def test_a_folder_that_appears_after_the_look_is_looked_at(desk, monkeypatch, capsys, depth, line):
    doc, real, theirs = desk.approved(LOGIN), desk.program.folder, {}

    def folder(*steps, make):
        if make and len(steps) == depth and not theirs:   # another placement is faster
            theirs.update({PLACED: b"theirs", RECORD: json.dumps({"id": "b" * 32}).encode()}
                          if depth == 2 else {IMAGE: b"theirs"})
            for name, data in theirs.items():
                Path(name).parent.mkdir(parents=True, exist_ok=True)
                Path(name).write_bytes(data)
        return real(*steps, make=make)

    monkeypatch.setattr(desk.program, "folder", folder)
    assert desk.place(doc) == 1 and line in " ".join(capsys.readouterr().err.split())
    assert {name: Path(name).read_bytes() for name in theirs} == theirs


def test_a_folder_s_name_is_printed_without_its_control_characters(desk, monkeypatch, capsys):
    folder = desk.work / "a\x1b]0;title\x07b"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert desk.place(desk.approved(), "--here") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "a\\x1b]0;title\\x07b/docs/design/" in out


def test_a_newer_approval_replaces_and_removes_what_it_placed(desk, capsys):
    doc = desk.approved(LOGIN)
    desk.place(doc)
    newer = desk.designs.attach(doc.id, 2, [("b.jpg", jpeg())], BY)
    newer = desk.approve(desk.designs.remove(doc.id, 3, newer.latest.images[0].sha256, BY))
    assert desk.place(doc) == 1, "the old command no longer names the approval"
    assert desk.check(doc) == 1 and desk.check(newer) == 1
    assert "b.jpg is missing" in capsys.readouterr().out
    assert desk.place(newer) == 0
    assert os.listdir("docs/design/tea-shop") == ["b.jpg"]
    desk.recorded(newer.approved.sha256)
    assert desk.check(newer) == 0


@pytest.mark.parametrize("edited", [PLACED, IMAGE])
@pytest.mark.parametrize("record", ["kept", "gone", "damaged"])
def test_an_edited_file_is_kept_unless_told(desk, capsys, edited, record):
    doc = desk.approved(LOGIN)
    desk.place(doc)
    Path(edited).write_text("mine\n")
    if record != "kept":
        Path(RECORD).unlink()
    if record == "damaged":
        Path(RECORD).write_text('{"images": [1], "text": 5}')
    other = IMAGE if edited == PLACED else PLACED
    Path(other).unlink()
    assert desk.place(doc) == 1
    assert Path(edited).read_text() == "mine\n" and "--replace" in capsys.readouterr().err
    assert not Path(other).exists(), "refused means nothing was written"
    assert desk.place(doc, "--replace") == 0
    assert Path(PLACED).read_text() == TEXT and Path(IMAGE).read_bytes() == png()


def test_an_image_edited_here_is_not_removed(desk, capsys):
    doc = desk.approved(LOGIN)
    desk.place(doc)
    Path(IMAGE).write_text("mine\n")
    doc = desk.approve(desk.designs.remove(doc.id, 2, doc.latest.images[0].sha256, BY))
    capsys.readouterr()
    for _ in range(2):  # and again when the record no longer knows it
        assert desk.place(doc) == 0
        out = capsys.readouterr().out
        assert "docs/design/tea-shop/login.png" in out and "not part of the approved version" in out
        assert "bp-design check" in out and "the Conductor refuses the design" in out
    assert Path(IMAGE).read_text() == "mine\n"
    assert desk.check(doc) == 1
    assert "also has 'login.png', which is not approved" in capsys.readouterr().out


def test_a_record_cannot_name_a_file_outside_the_images(desk):
    doc = desk.approved(LOGIN)
    desk.place(doc)
    record = json.loads(Path(RECORD).read_text())
    Path("docs/design/own.md").write_text("mine\n")
    sha = desk.program.digest(b"mine\n")
    Path(RECORD).write_text(json.dumps({**record, "images": {"../own.md": sha}}))
    assert desk.place(doc) == 0 and Path("docs/design/own.md").exists()


def test_another_design_s_copy_is_never_replaced(desk, capsys):
    doc = desk.approved()
    desk.place(doc)
    record = json.loads(Path(RECORD).read_text())
    Path(RECORD).write_text(json.dumps({**record, "id": "f" * 32}))
    assert desk.place(doc, "--replace") == 1
    assert "another design" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [(), ("place",), ("place", "../a", "0" * 64), ("check",),
                                  ("place", "0" * 32, "0" * 63), ("rm", "x"),
                                  ("place", "0" * 32, "0" * 64, "--force"),
                                  ("check", PLACED),
                                  ("check", "0" * 32, "0" * 64, "/etc/passwd"),
                                  ("check", "0" * 32, "0" * 64, "docs/design/../x.md")])
def test_other_words_are_refused(desk, capsys, argv):
    assert desk.run(*argv) == 2
    assert "bp-design place" in capsys.readouterr().err and os.listdir(".") == []


def test_an_unapproved_or_withdrawn_design_is_not_placed(desk, capsys):
    doc = desk.approved()
    assert desk.run("place", "0" * 32, doc.approved.sha256) == 1
    assert desk.run("place", doc.id, "0" * 64) == 1
    desk.designs.withdraw(doc.id, doc.approved.version, doc.approved.sha256, lambda: None)
    assert desk.place(doc) == 1
    assert "not approved" in capsys.readouterr().err and os.listdir(".") == []


def test_only_the_dashboard_s_own_whole_file_is_believed(desk, tmp_path):
    doc = desk.approved(LOGIN)
    file = desk.file(doc)
    fields = json.loads(file.read_text())
    image, other = fields["images"][0], base64.b64encode(jpeg()).decode()
    for change in ({"text": "x"}, {"id": "f" * 32}, {"schema": "bp-prd-approved/1"},
                   {"name": "../x"}, {"images": []}, {"images": 5}, {"images": [5]},
                   {"images": [{**image, "data": other}]}, {"images": [{**image, "data": "%"}]},
                   {"images": [{**image, "name": "../../x.png"}]}, {"images": [image, image]},
                   {"images": [{**image, "name": "x.svg"}]}, {"images": [image] * 13}):
        file.write_text(json.dumps({**fields, **change}))
        assert desk.place(doc) == 1, change
    file.write_text(json.dumps(fields))
    desk.program.prd.OWNER = os.getuid() + 1
    assert desk.place(doc) == 1, "another account's file"
    desk.program.prd.OWNER = os.getuid()
    file.rename(tmp_path / "real")
    file.symlink_to(tmp_path / "real")
    assert desk.place(doc) == 1, "a link"
    assert os.listdir(".") == []


@pytest.mark.parametrize("link", ["docs", "docs/design", "docs/design/tea-shop", PLACED, RECORD,
                                  IMAGE])
def test_no_link_in_the_project_is_followed(desk, tmp_path, link):
    doc = desk.approved(LOGIN)
    outside = tmp_path / "outside"
    is_file = "." in link
    if is_file:
        outside.write_text("theirs\n")
    else:
        outside.mkdir()
    Path(link).parent.mkdir(parents=True, exist_ok=True)
    Path(link).symlink_to(outside)
    assert desk.place(doc, "--replace") == 1
    assert outside.read_text() == "theirs\n" if is_file else os.listdir(outside) == []


def test_check_names_every_difference(desk, capsys):
    doc = desk.approved(LOGIN, ("b.jpg", jpeg()))
    desk.place(doc)
    Path(PLACED).write_text("x")
    Path(IMAGE).write_text("x")
    Path("docs/design/tea-shop/b.jpg").unlink()
    Path("docs/design/tea-shop/\x1b[31m").write_text("x")
    capsys.readouterr()
    assert desk.check(doc) == 1
    out = capsys.readouterr().out
    for line in ("tea-shop.md has other bytes", "login.png has other bytes", "b.jpg is missing",
                 "also has '\\x1b[31m'"):
        assert line in out, out
    assert "\x1b" not in out
    desk.designs.withdraw(doc.id, doc.approved.version, doc.approved.sha256, lambda: None)
    assert desk.check(doc) == 1
    assert desk.check(doc, "docs/design/none.md") == 1


def test_it_works_in_a_project_folder_only(desk, tmp_path, monkeypatch):
    doc = desk.approved()
    for place in (desk.work, tmp_path):
        monkeypatch.chdir(place)
        assert desk.place(doc) == 1 and not (place / "docs").exists()


def test_check_believes_the_command_and_never_the_project_s_record(desk, capsys):
    """An agent can write every file of the project, the approval record too."""
    doc = desk.approved()
    other = desk.approve(desk.designs.create("Cups", "shop", "# Cups\n", "", BY))
    desk.place(doc)
    desk.place(other)
    record = json.loads(Path(RECORD).read_text())
    Path(PLACED).write_text("# Cups\n")
    Path(RECORD).write_text(json.dumps({**record, "id": other.id,
                                        "sha256": other.approved.sha256}))
    assert desk.check(doc) == 1
    assert "tea-shop.md has other bytes" in capsys.readouterr().out
    assert desk.check(other) == 1, "that approval is for another file"
    assert "docs/design/cups.md" in capsys.readouterr().err
    desk.recorded(other.approved.sha256, "docs/design/cups.md")
    assert desk.check(other, "docs/design/cups.md") == 0
    assert desk.run("check", doc.id, "0" * 64, PLACED) == 1


@pytest.mark.parametrize("where", ["other", "shop/sub"])
def test_another_project_s_folder_needs_a_word(desk, monkeypatch, capsys, where):
    doc = desk.approved()
    elsewhere = desk.work / where
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    assert desk.place(doc) == 1
    err = capsys.readouterr().err
    assert "/shop" in err and "--here" in err and not (elsewhere / "docs").exists()
    assert desk.place(doc, "--here") == 0 and (elsewhere / PLACED).exists()
    assert desk.run("check", doc.id, doc.approved.sha256, PLACED) == 1 and "--here" in capsys.readouterr().err
    desk.run("check", doc.id, doc.approved.sha256, PLACED, "--here")
    assert "Approved " in capsys.readouterr().out
    assert desk.place(doc, "--replace", "--here") == 0


def test_a_file_handed_over_without_its_folder_is_not_used(desk, capsys):
    """One that an earlier dashboard wrote: the next start writes it again."""
    doc = desk.approved()
    fields = json.loads(desk.file(doc).read_text())
    del fields["folder"]
    desk.file(doc).chmod(0o600)
    desk.file(doc).write_text(json.dumps(fields))
    assert desk.place(doc) == 1
    err = capsys.readouterr().err
    # A restart alone keeps the container of the earlier version, and "up" alone keeps one that
    # is current: the two together write the file again in both cases.
    assert "docker compose up -d bphome, then docker compose restart bphome" in err


def test_a_user_s_own_approval_json_is_kept_unless_told(desk, capsys):
    doc = desk.approved()
    Path(RECORD).parent.mkdir(parents=True)
    Path(RECORD).write_text('{"mine": true}')
    assert desk.place(doc) == 1
    err = capsys.readouterr().err
    assert "approval.json" in err and "--replace" in err
    assert Path(RECORD).read_text() == '{"mine": true}' and not Path(PLACED).exists()
    assert desk.place(doc, "--replace") == 0
    assert json.loads(Path(RECORD).read_text())["id"] == doc.id


@pytest.mark.skipif(os.getuid() == 0, reason="root reads every file")
def test_a_state_file_that_cannot_be_read_gets_its_own_hint(desk, capsys, tmp_path):
    doc = desk.approved()
    desk.place(doc)
    state, hint = Path("conductor-state.json"), "must be a file of its own, not a link"
    (tmp_path / "elsewhere").write_text("{}")
    state.symlink_to(tmp_path / "elsewhere")
    capsys.readouterr()
    assert desk.check(doc) == 1
    err = capsys.readouterr().err
    assert "conductor-state.json" in err and hint in err and "docs/design" not in err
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
    assert "A link in docs/design is not followed" in capsys.readouterr().err


@pytest.mark.parametrize("path, said", [("docs/design/else.md", "'docs/design/else.md'"),
                                        ("\x1b[31m", "'\\x1b[31m'"), (None, "no file"),
                                        (5, "no file")])
def test_a_record_of_another_file_is_not_the_same(desk, capsys, path, said):
    """The right SHA-256 is not enough: the run may have been started from a copy."""
    doc = desk.approved()
    desk.place(doc)
    desk.recorded(doc.approved.sha256, path)
    capsys.readouterr()
    assert desk.check(doc) == 1
    out = capsys.readouterr().out
    assert f"The Conductor's record names {said}, not {PLACED}." in out
    assert "All three are the same" not in out and "\x1b" not in out
