"""PRDs in the home app (bphome/prd.py, bphome/prdsections.py): the template and its sections,
versions, the approval and the file handed to the workspace, the comparison, and damaged files.
The page is in test_bphome_prd_page.py, the workspace's command in test_bp_prd.py."""
from __future__ import annotations

import hashlib
import json
import os
import random
import stat
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "home"))

from bphome import prd, prdsections  # noqa: E402
from bphome.store import Store, StoreError  # noqa: E402

ADMIN = "EXAMPLE-admin-id-22chr"
NOW = 1_800_000_000.0


@pytest.fixture
def box(tmp_path):
    data, handover = tmp_path.resolve() / "data", tmp_path.resolve() / "decisions"
    data.mkdir(mode=0o700)
    handover.mkdir(mode=0o750)
    return prd.Prds(Store(data), handover, clock=lambda: NOW), data, handover


def make(prds, text="# A\n\nOne\n", title="Receipt mail", folder="shop"):
    return prds.create(title, folder, text, "", ADMIN)


def save(prds, doc, text, base=None, **changed):
    return prds.save(doc.id, base or doc.latest.n, changed.get("title", doc.title),
                     changed.get("folder", doc.folder), text, "", ADMIN)


def approve(prds, doc, record=lambda: None):
    return prds.approve(doc.id, doc.latest.n, doc.latest.sha256, ADMIN, record)


def refused(kind, call, *args, **kw):
    with pytest.raises(prd.PrdRefused) as caught:
        call(*args, **kw)
    assert caught.value.kind == kind, caught.value.line
    return caught.value.line


# --- the template and the sections --------------------------------------------------------


def test_the_template_has_the_conductor_s_sections_with_intent_engineering():
    wanted = prdsections.REQUIRED
    assert len(wanted) == 66
    assert [s for s in wanted if s[0].startswith("3.6")] == [
        ("3.6", "Intent Engineering"), ("3.6.1", "Objectives (Ranked by Priority)"),
        ("3.6.2", "Trade-Off Rules"), ("3.6.3", "Delegation Boundaries"),
        ("3.6.4", "Hard Limits (Inviolable)")]
    assert wanted[0] == ("", "Document Control") and wanted[-1] == ("12", "Approvals")
    found = prdsections.check(prdsections.TEMPLATE)
    assert not [s for s in found if s.state == "missing"]
    # Bracketed text alone says nothing: the Conductor's own check refuses the untouched template
    # for these 22 sections, and warns about two parts of the intent.
    lacking = [s for s in found if s.blank]
    assert [len([s for s in lacking if s.intent is intent]) for intent in (False, True)] == [22, 2]
    assert "2.1 Business Problem Statement" in [s.label for s in lacking]
    # A new document says how much of it is still the template's own words.
    assert sum(s.open for s in found) > 60
    assert prd.clean(prdsections.TEMPLATE) == prdsections.TEMPLATE


def test_missing_empty_and_unfinished_sections_are_told_apart():
    text = prdsections.TEMPLATE
    for old, new in (("[What this document covers, in two or three sentences]",
                      "<!-- [later] -->\nTBD"),
                     ("### 1.2 Project Overview\n", "### 1.2 Something else\n"),
                     ("[Why it is worth building now]", "It saves an hour a day. [x] [a](b)"),
                     ("## 1. Executive Summary", "## 1. **EXECUTIVE** summary (short) ##")):
        assert text.count(old) == 1
        text = text.replace(old, new)
    by = {s.label: s for s in prdsections.check(text)}
    assert by["1.1 Purpose"].state == "empty"
    assert by["1.2 Project Overview"].state == "missing"
    assert by["1.3 Business Case Summary"].state == "written"
    assert by["1.1 Purpose"].blank and by["1.2 Project Overview"].blank
    assert not by["1.3 Business Case Summary"].blank and by["2.3 Strategic Alignment"].blank
    assert (by["2.3 Strategic Alignment"].state, by["2.3 Strategic Alignment"].open) == ("open", 1)
    assert by["1 Executive Summary"].state == "open", "1.2's bracket is under a heading of its own"
    # A bracket under a feature's own heading belongs to the section around it.
    assert by["4.2 Functional Requirements"].open == 6
    assert by["3.6.4 Hard Limits (Inviolable)"].intent and not by["3.5 Dependencies"].intent


@pytest.mark.parametrize("around", ["```\n%s\n```", "<!--\n%s\n-->", "~~~\n%s"])
def test_a_heading_inside_code_or_a_comment_is_no_section(around):
    assert all(s.state == "missing" for s in prdsections.check(around % prdsections.TEMPLATE))


@pytest.mark.parametrize("text", ["#" * 200_000, "[" * 200_000, "<!--" * 50_000, "# " + "(" * 200_000,
                                  "# a\n## 1 b\n" * 5000, "`" * 200_000, "- " * 100_000,
                                  "# " + "1." * 100_000, "[a" * 100_000, "> " * 100_000 + "x"])
def test_the_section_check_of_any_text_ends_soon(text):
    start = time.process_time()
    prdsections.check(text)
    assert time.process_time() - start < 2


# --- text that is taken --------------------------------------------------------------------


def test_text_is_stored_with_plain_line_ends():
    assert prd.clean("\ufeffa\r\nb\rc") == "a\nb\nc\n"
    assert prd.clean("a\tb\n\n\n") == "a\tb\n"


@pytest.mark.parametrize("bad,line", [
    ("", "empty"), (" \n\t\n", "empty"), ("a\nb\x00", "Line 2"), ("a\x1b[1m", "U+001B"),
    ("x" * (prd.MAX_BYTES + 1), "256 KiB"), ("\u00e9" * (prd.MAX_BYTES // 2 + 1), "256 KiB"),
    ("a\n" * (prd.MAX_LINES + 1), "10,000 lines"), ("\ud800", "UTF-8")],
    ids=["none", "blank", "nul", "escape", "large", "large-utf8", "long", "surrogate"])
def test_a_text_is_refused_with_its_reason(bad, line):
    assert line in refused("malformed", prd.clean, bad)


@pytest.mark.parametrize("title,folder", [
    ("", "shop"), ("  ", "shop"), ("a" * 121, "shop"), ("a\nb", "shop"), ("a\u202eb", "shop"),
    ("ok", ""), ("ok", "../x"), ("ok", "a/b"), ("ok", ".git"), ("ok", "-rf"), ("ok", "a b"),
    ("ok", "a;id"), ("ok", "$(id)"), ("ok", "x" * 65)])
def test_a_title_or_folder_that_is_not_plain_is_refused(box, title, folder):
    refused("malformed", make, box[0], title=title, folder=folder)
    assert box[0].list() == ([], 0)


# --- versions ------------------------------------------------------------------------------


def test_versions_are_kept_as_saved(box):
    prds, data, _ = box
    doc = make(prds)
    assert len(doc.id) == 32 and doc.name == "receipt-mail" and doc.state == "draft"
    doc = prds.save(doc.id, 1, "Receipt mail", "shop", "# A\n\nTwo\n", "second", ADMIN)
    assert [v.n for v in doc.versions] == [1, 2] and doc.latest.note == "second"
    assert prds.text(doc, 1) == "# A\n\nOne\n" and prds.text(doc, 2) == "# A\n\nTwo\n"
    assert doc.versions[0].sha256 == hashlib.sha256(b"# A\n\nOne\n").hexdigest()
    assert prds.get(doc.id) == doc and prds.list() == ([doc], 0)
    refused("absent", prds.text, doc, 3)
    # Private files in a private directory.
    assert stat.S_IMODE((data / "prd").stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in (data / "prd").iterdir()} == {0o600}


def test_a_save_from_an_older_version_changes_nothing(box):
    prds = box[0]
    doc = save(prds, make(prds), "two")
    assert "Version 2" in refused("conflict", save, prds, doc, "mine", base=1)
    assert prds.get(doc.id) == doc


def test_an_unchanged_text_makes_no_version_but_details_can_change(box):
    prds = box[0]
    doc = make(prds, "same")
    refused("unchanged", save, prds, doc, "same\r\n")
    renamed = save(prds, doc, "same", title="Another title", folder="store")
    assert (renamed.title, renamed.folder, len(renamed.versions)) == ("Another title", "store", 1)
    # The file's name in the project never changes, so a placed copy stays the same file.
    assert renamed.name == doc.name


def test_a_title_or_folder_changed_meanwhile_is_not_put_back(box):
    prds = box[0]
    doc = make(prds, "same")
    now = save(prds, doc, "same", title="New title", folder="store")   # one tab: no new version
    line = refused("conflict", prds.save, doc.id, 1, doc.title, doc.folder, "mine", "", ADMIN,
                   was=(doc.title, doc.folder))                         # the other, opened before
    assert "title or the project folder was changed" in line and prds.get(doc.id) == now
    mine = prds.save(doc.id, 1, now.title, now.folder, "mine", "", ADMIN, was=(now.title, now.folder))
    assert (mine.title, mine.folder, mine.latest.n) == ("New title", "store", 2)


def test_two_documents_of_one_folder_never_share_a_file_name(box):
    prds = box[0]
    names = [make(prds, title=t).name for t in ("Receipt mail", "Receipt: mail!", "\u6f22", "?")]
    assert names == ["receipt-mail", "receipt-mail-2", "prd", "prd-2"]
    a, b = make(prds, title="Same", folder="a"), make(prds, title="Same", folder="b")
    assert a.name == b.name == "same"
    refused("malformed", save, prds, b, "x", folder="a")


def test_the_numbers_of_documents_and_versions_are_limited(box, monkeypatch):
    prds = box[0]
    monkeypatch.setattr(prd, "MAX_VERSIONS", 2)
    monkeypatch.setattr(prd, "MAX_DOCUMENTS", 2)
    doc = save(prds, make(prds), "two")
    refused("full", save, prds, doc, "three")
    second = make(prds)
    assert "Delete or archive" in refused("full", make, prds)
    delete(prds, second)
    archived = archive(prds, approve(prds, make(prds, title="Third")))
    assert make(prds).archived is None, "an archived one leaves room"
    refused("full", prds.restore, archived.id, 1, archived.latest.sha256, lambda: None)


# --- delete, archive and restore ----------------------------------------------------------


def newest(prds, how, doc, record=lambda: None):
    return getattr(prds, how)(doc.id, doc.latest.n, doc.latest.sha256, record)


def delete(prds, doc):
    return newest(prds, "delete", doc)


def archive(prds, doc):
    return newest(prds, "archive", doc)


def test_a_document_that_was_never_approved_can_be_deleted(box):
    prds, data, _ = box
    kept, doc = make(prds, title="Kept"), save(prds, make(prds), "two")
    refused("changed", prds.delete, doc.id, 1, doc.versions[0].sha256, lambda: pytest.fail("logged"))
    refused("malformed", archive, prds, doc)
    # A damaged text does not keep the document there.
    (data / "prd" / f"{doc.id}.v0002.md").unlink()

    def fail():
        raise StoreError("full")

    with pytest.raises(StoreError):
        newest(prds, "delete", doc, fail)
    assert prds.get(doc.id) == doc, "what cannot be logged is not done"
    delete(prds, doc)
    refused("absent", prds.get, doc.id)
    assert {p.name for p in (data / "prd").iterdir()} == {f"{kept.id}.json", f"{kept.id}.v0001.md"}


def test_a_rename_after_the_question_is_asked_about_again(box):
    prds = box[0]
    doc = make(prds, "same")
    now = save(prds, doc, "same", title="New title")
    for how in ("delete", "archive"):
        d = approve(prds, now) if how == "archive" else now
        call = getattr(prds, how)
        refused("changed", call, doc.id, 1, doc.latest.sha256, lambda: pytest.fail("logged"),
                was=(doc.title, doc.folder))
        assert prds.get(doc.id) == d
    call(doc.id, 1, doc.latest.sha256, lambda: None, was=(now.title, now.folder))


def test_a_document_that_was_approved_is_archived_and_can_come_back(box):
    prds, data, handover = box
    doc = approve(prds, make(prds))
    refused("malformed", delete, prds, doc)
    withdrawn = prds.withdraw(doc.id, 1, doc.latest.sha256, lambda: None)
    refused("malformed", delete, prds, withdrawn)
    doc = approve(prds, doc)
    away = archive(prds, doc)
    assert away.archived and away.approved == doc.approved, "the approval stays in the record"
    assert not list(handover.iterdir()) and prds.handed(away), "and no longer reaches the Terminal"
    prd.Prds(Store(data), handover).sync()
    assert not list(handover.iterdir()), "not at the next start either"
    assert prds.list() == ([], 0) and prds.list(archived=True) == ([away], 0)
    assert make(prds).name != doc.name, "its file name stays taken"
    for call in (lambda: save(prds, away, "x"), lambda: approve(prds, away),
                 lambda: prds.withdraw(doc.id, 1, doc.latest.sha256, lambda: None),
                 lambda: archive(prds, away)):
        refused("archived", call)
    back = newest(prds, "restore", away)
    assert back == doc and prds.handed(back) and list(handover.iterdir())
    refused("changed", newest, prds, "restore", back)


def test_an_unreadable_data_directory_is_not_called_a_damaged_document(box):
    prds, data, _ = box
    doc = make(prds)
    (data / "prd").chmod(0)
    try:
        with pytest.raises(StoreError):
            prds.get(doc.id)
    finally:
        (data / "prd").chmod(0o700)


# --- the approval --------------------------------------------------------------------------


def test_an_approval_hands_exactly_the_approved_bytes_to_the_workspace(box):
    prds, _, handover = box
    doc, seen = make(prds), []
    doc = approve(prds, doc, record=lambda: seen.append(list(handover.iterdir())))
    assert seen == [[]], "the audit line comes before anything takes effect"
    file = handover / f"prd-{doc.id}.json"
    assert stat.S_IMODE(file.stat().st_mode) == 0o640
    out = json.loads(file.read_text())
    assert out == {"schema": "bp-prd-approved/1", "id": doc.id, "title": "Receipt mail",
                   "name": "receipt-mail", "folder": doc.folder, "version": 1,
                   "sha256": doc.latest.sha256,
                   "approved_at": "2027-01-15T08:00:00Z", "by": ADMIN, "text": "# A\n\nOne\n"}
    assert hashlib.sha256(out["text"].encode()).hexdigest() == out["sha256"]
    assert prds.handed(doc) and doc.state == "approved"


def test_an_edit_after_the_approval_leaves_the_approval_on_the_old_bytes(box):
    prds, _, handover = box
    doc = approve(prds, make(prds))
    file = handover / f"prd-{doc.id}.json"
    before = file.read_bytes()
    doc = save(prds, doc, "changed")
    assert (doc.approved.version, doc.state) == (1, "changed") and file.read_bytes() == before
    doc = approve(prds, doc)
    assert json.loads(file.read_text())["text"] == "changed\n" and doc.state == "approved"


@pytest.mark.parametrize("version,sha", [(1, "0" * 64), (2, None), (0, None)])
def test_only_the_bytes_that_were_shown_can_be_approved(box, version, sha):
    prds, _, handover = box
    doc = make(prds)
    refused("changed", prds.approve, doc.id, version, sha or doc.latest.sha256, ADMIN,
            lambda: pytest.fail("logged"))
    assert not list(handover.iterdir()) and prds.get(doc.id).approved is None


def test_an_approval_that_cannot_be_logged_is_not_made(box):
    prds, _, handover = box
    doc = make(prds)

    def fail():
        raise StoreError("full")

    with pytest.raises(StoreError):
        approve(prds, doc, record=fail)
    assert not list(handover.iterdir()) and prds.get(doc.id).approved is None


def test_a_record_that_took_effect_is_never_called_not_saved(box, monkeypatch):
    """The last sync can fail after the new record is in place. The approval then stands, so
    it must not be reported as not made; a write that changed nothing still is."""
    prds = box[0]
    doc = make(prds)
    real = Store.write

    def late(self, name, data, *rest):
        real(self, name, data, *rest)
        raise StoreError("the last sync failed")

    monkeypatch.setattr(Store, "write", late)
    assert prds.approve(doc.id, 1, doc.latest.sha256, ADMIN, lambda: None).approved.version == 1
    assert prds.get(doc.id).approved.version == 1

    def never(self, name, data, *rest):
        raise StoreError("full")

    monkeypatch.setattr(Store, "write", never)
    with pytest.raises(StoreError):
        prds.withdraw(doc.id, 1, doc.latest.sha256, lambda: None)
    assert prds.get(doc.id).approved.version == 1


def test_withdrawing_takes_the_file_away(box):
    prds, _, handover = box
    doc = approve(prds, make(prds))
    refused("changed", prds.withdraw, doc.id, 1, "0" * 64, lambda: None)
    refused("changed", prds.withdraw, doc.id, 2, doc.approved.sha256, lambda: None)
    doc = prds.withdraw(doc.id, 1, doc.approved.sha256, lambda: None)
    assert doc.approved is None and not list(handover.iterdir()) and prds.handed(doc)
    refused("changed", prds.withdraw, doc.id, 1, doc.latest.sha256, lambda: None)


def test_a_handover_that_failed_is_said_and_made_good_at_the_next_start(box):
    prds, data, handover = box
    doc = make(prds)
    handover.chmod(0o500)
    try:
        doc = approve(prds, doc)
        assert doc.approved is not None and not prds.handed(doc)
    finally:
        handover.chmod(0o750)
    stray, decision = handover / f"prd-{'0' * 32}.json", handover / f"{'1' * 32}.json"
    stray.write_text("{}")
    decision.write_text("a decision of governance's")
    prd.Prds(Store(data), handover).sync()
    assert prds.handed(doc) and not stray.exists() and decision.exists()


# --- damaged files -------------------------------------------------------------------------


def test_a_damaged_version_is_named_and_never_used(box):
    prds, data, handover = box
    doc = save(prds, make(prds), "two")
    (data / "prd" / f"{doc.id}.v0002.md").write_text("tampered\n")
    assert prds.text(doc, 1) == "# A\n\nOne\n"
    assert "Version 2" in refused("damaged", prds.text, doc, 2)
    refused("damaged", approve, prds, doc)
    assert not list(handover.iterdir())


@pytest.mark.parametrize("damage", [b"", b"{", b"[]", b"\xff", b"[" * 5000, b"null", b"3",
                                    b'{"schema":"bp-prd/1"}', b"x" * (prd.MAX_RECORD + 1)],
                         ids=range(9))
def test_a_damaged_record_hurts_that_document_only(box, damage):
    prds, data, _ = box
    good, bad = make(prds, title="Good"), make(prds, title="Bad")
    (data / "prd" / f"{bad.id}.json").write_bytes(damage)
    assert prds.list() == ([good], 1)
    refused("damaged", prds.get, bad.id)
    prds.sync()


def test_a_record_with_a_wrong_field_is_damaged(box):
    prds, data, _ = box
    doc = approve(prds, make(prds))
    path = data / "prd" / f"{doc.id}.json"
    whole = json.loads(path.read_text())
    version, approval = whole["versions"][0], whole["approved"]
    for change in ({"folder": "../x"}, {"name": "a/b"}, {"id": "0" * 32}, {"title": 3},
                   {"versions": []}, {"versions": None}, {"versions": [{**version, "n": 2}]},
                   {"versions": [{**version, "n": True}]}, {"versions": [{**version, "note": 1}]},
                   {"versions": [{**version, "sha256": "x"}]}, {"approved": 1},
                   {"approved": {**approval, "version": 9}},
                   {"approved": {**approval, "sha256": "0" * 64}}, {"more": 1},
                   {"was_approved": False}, {"was_approved": 1}, {"archived": "today"},
                   {"approved": None, "was_approved": False, "archived": whole["created"]}):
        path.write_text(json.dumps({**whole, **change}))
        refused("damaged", prds.get, doc.id)
    path.write_text(json.dumps(whole))
    assert prds.get(doc.id) == doc


def test_a_link_in_the_directory_is_not_followed(box, tmp_path):
    prds, data, _ = box
    doc = make(prds)
    target = tmp_path / "elsewhere"
    target.write_text("# A\n\nOne\n")
    target.chmod(0o600)
    body = data / "prd" / f"{doc.id}.v0001.md"
    body.unlink()
    os.symlink(target, body)
    refused("damaged", prds.text, doc, 1)


@pytest.mark.parametrize("bad", ["", "x", "0" * 31, "../" + "0" * 29, "A" * 32, None, "0" * 32])
def test_an_unknown_id_is_absent(box, bad):
    refused("absent", box[0].get, bad)


# --- the comparison ------------------------------------------------------------------------


def both(rows):
    return ([t for kind, t in rows if kind != "new"], [t for kind, t in rows if kind != "gone"])


def test_a_comparison_holds_both_texts_line_for_line():
    assert prd.compare("a\nb\nc\nd", "a\nc\nx\nd") == [
        ("same", "a"), ("gone", "b"), ("same", "c"), ("new", "x"), ("same", "d")]
    rng = random.Random(7)
    for _ in range(500):
        a = [rng.choice("abcd") for _ in range(rng.randrange(1, 12))]
        b = [rng.choice("abcd") for _ in range(rng.randrange(1, 12))]
        rows = prd.compare("\n".join(a), "\n".join(b))
        assert both(rows) == (a, b)
        # And it is the shortest one: as many unchanged lines as the longest common run of lines.
        best = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
        for i, x in enumerate(a):
            for j, y in enumerate(b):
                best[i + 1][j + 1] = best[i][j] + 1 if x == y else max(best[i][j + 1],
                                                                       best[i + 1][j])
        assert sum(kind == "same" for kind, _ in rows) == best[-1][-1]


@pytest.mark.parametrize("a,b", [
    ("a\n" * 9000, "b\n" * 9000), ("a\nb\n" * 4500, "b\na\na\n" * 3000),
    ("\n".join(map(str, range(9999))), "\n".join(map(str, range(9999, 0, -1))))],
    ids=["other", "mixed", "reversed"])
def test_a_comparison_of_any_two_texts_ends_soon(a, b):
    start = time.process_time()
    rows = prd.compare(a, b)
    assert time.process_time() - start < 5
    assert both(rows) == (a.split("\n"), b.split("\n"))


def test_only_the_changed_places_are_shown_with_their_line_numbers():
    old = "\n".join(f"l{i}" for i in range(1, 41)) + "\n"
    hunks = prd.changes(old, old.replace("l20\n", "twenty\n"))
    assert [[(r.kind, r.old, r.new, r.text) for r in hunk] for hunk in hunks] == [[
        ("same", 17, 17, "l17"), ("same", 18, 18, "l18"), ("same", 19, 19, "l19"),
        ("gone", 20, None, "l20"), ("new", None, 20, "twenty"),
        ("same", 21, 21, "l21"), ("same", 22, 22, "l22"), ("same", 23, 23, "l23")]]
    assert prd.changes(old, old) == []
    two = prd.changes(old, old.replace("l1\n", "").replace("l30\n", ""))
    assert [(h[0].old, h[-1].old) for h in two] == [(1, 4), (27, 33)]
    assert [r.old for r in prd.changes(old, old.replace("l5\n", "").replace("l9\n", ""))[0]] == [
        *range(2, 13)]
