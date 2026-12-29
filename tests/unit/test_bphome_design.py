"""The store of the designs (home/bphome/design.py): versions of a text with its images, one
SHA-256 over both, the approval bound to it, and the file handed to the workspace."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO_ROOT / "home"), str(Path(__file__).resolve().parent)]

from bphome import design, prd  # noqa: E402
from bphome.store import Store, StoreError  # noqa: E402
from test_bphome_pictures import jpeg, png, webp  # noqa: E402

NOW = 1_800_000_000.0
BY = "A" * 22
TEXT = "# Shop\n\n## Context\n\nFR-001 is met by the basket.\n"


@pytest.fixture()
def place(tmp_path):
    data, handover = tmp_path / "data", tmp_path / "decisions"
    data.mkdir(mode=0o700)
    handover.mkdir()
    return design.Designs(Store(data), handover, clock=lambda: NOW), data / "design", handover


def refused(kind: str, call, *args):
    with pytest.raises(prd.PrdRefused) as caught:
        call(*args)
    assert caught.value.kind == kind, caught.value.line
    return caught.value.line


def made(designs):
    doc = designs.create("Shop", "shop", TEXT, "", BY)
    return designs.attach(doc.id, 1, [("Home.png", png()), ("Phone.jpeg", jpeg())], BY)


def approve(designs, doc, n=None):
    v = doc.versions[(n or doc.latest.n) - 1]
    return designs.approve(doc.id, v.n, v.sha256, BY, lambda: None)


def test_images_make_a_new_version_and_the_text_goes_on(place):
    designs, root, _ = place
    doc = made(designs)
    assert [v.n for v in doc.versions] == [1, 2]
    assert [(i.name, i.width, i.height, i.type) for i in doc.latest.images] == [
        ("home.png", 4, 3, "image/png"), ("phone.jpg", 5, 6, "image/jpeg")]
    assert doc.latest.note == "Added home.png, phone.jpg"
    assert designs.text(doc, 1) == designs.text(doc, 2) == TEXT
    doc = designs.save(doc.id, 2, "Shop", "shop", TEXT + "More.\n", "", BY)
    assert doc.latest.images == doc.versions[1].images
    assert designs.get(doc.id) == doc
    for path in root.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path


def test_the_sha256_is_over_the_text_and_every_image_with_its_name(place):
    designs, _, _ = place
    doc = made(designs)
    first, second = doc.versions
    assert first.text == second.text == hashlib.sha256(TEXT.encode()).hexdigest()
    assert first.sha256 != second.sha256
    text = f"bp-design/1\ntext {first.text}\n" + "".join(
        f"image {hashlib.sha256(d).hexdigest()} {n}\n"
        for n, d in (("home.png", png()), ("phone.jpg", jpeg())))
    assert second.sha256 == hashlib.sha256(text.encode()).hexdigest()


def test_removing_an_image_keeps_it_in_the_earlier_version(place):
    designs, _, _ = place
    doc = made(designs)
    gone = doc.latest.images[0]
    doc = designs.remove(doc.id, 2, gone.sha256, BY)
    assert [i.name for i in doc.latest.images] == ["phone.jpg"]
    assert designs.image(doc, gone.sha256) == (gone, png())
    refused("changed", designs.remove, doc.id, 3, gone.sha256, BY)


def test_an_image_of_another_design_is_not_this_designs(place):
    designs, _, _ = place
    doc = made(designs)
    other = designs.create("Other", "shop", TEXT, "", BY)
    refused("absent", designs.image, other, doc.latest.images[0].sha256)


@pytest.mark.parametrize("files", [
    [("a.png", png()), ("b.png", b"<svg xmlns='http://www.w3.org/2000/svg'/>")],
    [("a.png", b"<!doctype html>")], []])
def test_one_bad_file_adds_none(place, files):
    designs, root, _ = place
    doc = designs.create("Shop", "shop", TEXT, "", BY)
    before = sorted(os.listdir(root))
    line = refused("malformed", designs.attach, doc.id, 1, files, BY)
    assert "image" in line and sorted(os.listdir(root)) == before
    assert designs.get(doc.id) == doc


def test_the_limits_of_a_design(place, monkeypatch):
    designs, _, _ = place
    doc = made(designs)
    refused("unchanged", designs.attach, doc.id, 2, [("again.png", png())], BY)
    monkeypatch.setattr(design, "MAX_IMAGES", 2)
    refused("full", designs.attach, doc.id, 2, [("c.webp", webp())], BY)
    monkeypatch.setattr(design, "MAX_IMAGES", 3)
    monkeypatch.setattr(design, "MAX_TOTAL", 100)
    refused("full", designs.attach, doc.id, 2, [("c.webp", webp())], BY)
    monkeypatch.setattr(design, "MAX_TOTAL", 10_000)
    monkeypatch.setattr(design, "MAX_STORED", 2)
    refused("full", designs.attach, doc.id, 2, [("c.webp", webp())], BY)
    monkeypatch.setattr(design, "MAX_STORED", 3)
    assert designs.attach(doc.id, 2, [("c.webp", webp())], BY).latest.n == 3


def test_a_stale_tab_changes_nothing(place):
    designs, _, _ = place
    doc = made(designs)
    refused("conflict", designs.save, doc.id, 1, "Shop", "shop", "Mine\n", "", BY)
    refused("conflict", designs.attach, doc.id, 1, [("c.webp", webp())], BY)
    refused("conflict", designs.remove, doc.id, 1, doc.latest.images[0].sha256, BY)
    assert designs.get(doc.id) == doc


def test_the_link_to_a_prd_is_a_detail_and_no_part_of_the_approval(place):
    designs, _, _ = place
    doc = approve(designs, made(designs))
    linked = designs.save(doc.id, 2, "Shop", "shop", TEXT, "", BY, prd="b" * 32)
    assert linked.prd == "b" * 32 and linked.latest.n == 2 and linked.approved == doc.approved
    refused("malformed", designs.save, doc.id, 2, "Shop", "shop", TEXT, "", BY, None, "../x")


def test_the_approved_design_is_handed_over_with_its_images(place):
    designs, _, handover = place
    doc = approve(designs, made(designs))
    path = handover / f"design-{doc.id}.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640 and designs.handed(doc)
    out = json.loads(path.read_text())
    assert out["schema"] == "bp-design-approved/1" and out["text"] == TEXT
    assert out["sha256"] == doc.latest.sha256 and out["version"] == 2
    assert [(i["name"], base64.b64decode(i["data"])) for i in out["images"]] == [
        ("home.png", png()), ("phone.jpg", jpeg())]
    # A new version leaves the approved one in place; a withdrawal takes it away.
    doc = designs.save(doc.id, 2, "Shop", "shop", "Other\n", "", BY)
    assert doc.state == "changed" and json.loads(path.read_text()) == out
    doc = designs.withdraw(doc.id, 2, out["sha256"], lambda: None)
    assert not path.exists() and designs.handed(doc)


def test_an_approval_needs_the_shown_sha256_and_every_image_intact(place):
    designs, root, handover = place
    doc = made(designs)
    refused("changed", designs.approve, doc.id, 2, doc.versions[0].sha256, BY, lambda: None)
    path = root / doc.latest.images[0].sha256
    path.write_bytes(png(colour=1))
    line = refused("damaged", designs.approve, doc.id, 2, doc.latest.sha256, BY,
                   lambda: pytest.fail("recorded"))
    assert "home.png" in line and not list(handover.iterdir())


def test_what_cannot_be_recorded_is_not_approved(place):
    designs, _, handover = place
    doc = made(designs)

    def full():
        raise StoreError("disk full")
    with pytest.raises(StoreError):
        designs.approve(doc.id, 2, doc.latest.sha256, BY, full)
    assert designs.get(doc.id).approved is None and not list(handover.iterdir())


def test_the_start_puts_the_handed_files_right_and_leaves_the_prds_alone(place):
    designs, _, handover = place
    doc = approve(designs, made(designs))
    path = handover / f"design-{doc.id}.json"
    path.write_text("{}")
    stray = handover / f"design-{'c' * 32}.json"
    others = [handover / f"prd-{'d' * 32}.json", handover / f"{'e' * 32}.json"]
    for p in (stray, *others):
        p.write_text("{}")
    assert not designs.handed(doc)
    designs.sync()
    assert designs.handed(doc) and not stray.exists() and all(p.exists() for p in others)
    prds = prd.Prds(designs._data, handover)
    prds.sync()
    assert path.exists() and not others[0].exists() and others[1].exists()


@pytest.mark.parametrize("change", [
    lambda d: d.update(extra=1), lambda d: d.update(prd="x"),
    lambda d: d["versions"][1]["images"][0].update(name="../a.png"),
    lambda d: d["versions"][1]["images"][0].update(name="a.svg"),
    lambda d: d["versions"][1]["images"][0].update(sha256="0" * 64),
    lambda d: d["versions"][1]["images"].pop(), lambda d: d["versions"].reverse()])
def test_a_record_that_was_changed_by_hand_is_not_used(place, change):
    designs, root, _ = place
    doc = made(designs)
    path = root / f"{doc.id}.json"
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))
    refused("damaged", designs.get, doc.id)
    assert designs.list() == ([], 1)


def test_two_designs_of_one_folder_get_two_file_names(place):
    designs, _, _ = place
    names = [designs.create(t, f, TEXT, "", BY).name
             for t, f in (("Shop", "shop"), ("shop!", "shop"), ("Shop", "other"), ("\u8a2d", "shop"))]
    assert names == ["shop", "shop-2", "shop", "design"]


def test_a_deleted_design_takes_only_the_images_no_other_one_uses(place):
    designs, root, _ = place
    doc, other = made(designs), designs.create("Other", "shop", TEXT, "", BY)
    designs.attach(other.id, 1, [("same.png", png())], BY)
    shared, own = (i.sha256 for i in doc.latest.images)
    designs.delete(doc.id, 2, doc.latest.sha256, lambda: None)
    assert (root / shared).exists() and not (root / own).exists()
    assert [d.id for d in designs.list()[0]] == [other.id]


def test_an_image_that_is_gone_keeps_no_other_one(place):
    designs, root, _ = place
    for gone in range(4):   # each in turn, because the order they are removed in is not fixed
        doc = designs.create("Shop", "shop", TEXT, "", BY)
        doc = designs.attach(doc.id, 1, [(f"{n}.png", png(width=n)) for n in range(1, 5)], BY)
        images = [i.sha256 for i in doc.latest.images]
        (root / images[gone]).unlink()
        designs.delete(doc.id, 2, doc.latest.sha256, lambda: None)
        assert len(images) == 4 and not [sha for sha in images if (root / sha).exists()]


def test_what_was_approved_once_is_never_deleted(place):
    designs, root, handover = place
    doc = approve(designs, made(designs))
    designs.withdraw(doc.id, 2, doc.latest.sha256, lambda: None)
    with pytest.raises(prd.PrdRefused):
        designs.delete(doc.id, 2, doc.latest.sha256, lambda: pytest.fail("recorded"))
    designs.archive(doc.id, 2, doc.latest.sha256, lambda: None)
    refused("archived", designs.save, doc.id, 2, "Shop", "shop", "x\n", "", BY)
    refused("archived", designs.attach, doc.id, 2, [("c.webp", webp())], BY)
    refused("archived", designs.remove, doc.id, 2, doc.latest.images[0].sha256, BY)
    refused("archived", designs.approve, doc.id, 2, doc.latest.sha256, BY, lambda: None)


def test_the_number_of_designs_and_versions_has_a_limit(place, monkeypatch):
    designs, _, _ = place
    doc = made(designs)
    monkeypatch.setattr(prd, "MAX_VERSIONS", 2)
    monkeypatch.setattr(prd, "MAX_DOCUMENTS", 1)
    refused("full", designs.create, "Two", "shop", TEXT, "", BY)
    refused("full", designs.save, doc.id, 2, "Shop", "shop", "x\n", "", BY)
    refused("full", designs.attach, doc.id, 2, [("c.webp", webp())], BY)
    refused("full", designs.remove, doc.id, 2, doc.latest.images[0].sha256, BY)


def test_a_damaged_image_is_repaired_at_the_limit_of_versions(place, monkeypatch):
    designs, root, _ = place
    doc = made(designs)
    image = doc.latest.images[0]
    file = root / image.sha256
    data = file.read_bytes()
    file.write_bytes(b"x")
    monkeypatch.setattr(prd, "MAX_VERSIONS", doc.latest.n)
    assert designs.attach(doc.id, doc.latest.n, [("again.png", data)], BY).latest == doc.latest
    assert file.read_bytes() == data
    refused("full", designs.attach, doc.id, doc.latest.n, [("c.webp", webp())], BY)


def test_a_failed_record_leaves_no_new_image_behind(place, monkeypatch):
    designs, root, _ = place
    doc = made(designs)
    before = {p.name for p in root.iterdir() if len(p.name) == 64}
    assert len(before) == 2
    write = Store.write

    def failing(self, name, data, *more):
        if name == f"{doc.id}.json":
            raise StoreError("full")
        return write(self, name, data, *more)
    monkeypatch.setattr(Store, "write", failing)
    with pytest.raises(StoreError):
        designs.attach(doc.id, 2, [("new.webp", webp())], BY)
    monkeypatch.undo()
    assert {p.name for p in root.iterdir() if len(p.name) == 64} == before
    assert designs.get(doc.id) == doc
    assert len(designs.attach(doc.id, 2, [("new.webp", webp())], BY).latest.images) == 3


def test_an_image_stays_when_its_record_was_written_after_all(place, monkeypatch):
    """The rename took effect and only what follows it failed."""
    designs, _, _ = place
    doc = made(designs)
    write = Store.write

    def late(self, name, data, *more):
        write(self, name, data, *more)
        if name == f"{doc.id}.json":
            raise StoreError("not flushed")
    monkeypatch.setattr(Store, "write", late)
    designs.attach(doc.id, 2, [("new.webp", webp())], BY)
    monkeypatch.undo()
    doc = designs.get(doc.id)
    assert doc.latest.n == 3 and [designs.image(doc, i.sha256) for i in doc.latest.images]


def test_a_record_that_took_effect_is_never_called_not_saved(place, monkeypatch):
    """The last sync can fail after the new record is in place. The approval then stands, so it
    must not be reported as not made; a write that changed nothing still is."""
    designs = place[0]
    doc = made(designs)
    real = Store.write

    def late(self, name, data, *rest):
        real(self, name, data, *rest)
        if name.endswith(".json"):
            raise StoreError("the last sync failed")

    monkeypatch.setattr(Store, "write", late)
    assert approve(designs, doc).approved.version == 2
    kept = designs.attach(doc.id, 2, [("new.webp", webp())], BY)
    assert kept.latest.n == 3 and designs.get(doc.id) == kept

    def never(self, name, data, *rest):
        raise StoreError("full")

    monkeypatch.setattr(Store, "write", never)
    with pytest.raises(StoreError):
        designs.withdraw(doc.id, 2, doc.latest.sha256, lambda: None)
    assert designs.get(doc.id).approved.version == 2
