"""The Design page (docs/design/design-tool.md; bphome/designpage.py and its routes in app.py): the
list, the editor, the images, the requirements a design names, versions, approval, and what is
said about the Conductor. The store is in test_bphome_design.py, what an image is in
test_bphome_pictures.py, the Terminal's command in test_bp_design.py."""

from __future__ import annotations

import asyncio
import hashlib
import html as htmllib
import json
import re
import signal
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bphome import secrets_dir  # noqa: E402,F401
from test_bphome_pictures import form as multipart  # noqa: E402
from test_bphome_pictures import jpeg, png, webp  # noqa: E402
from test_bphome_prd_page import ADMIN, NOW, ORIGIN, Site  # noqa: E402

from bphome import csrf, designpage  # noqa: E402
from bphome.design import Designs  # noqa: E402
from bphome.prd import clean as prd_clean  # noqa: E402
from bphome.prdsections import TEMPLATE as PRD_TEMPLATE  # noqa: E402

PRD = ("# Shop\n\n## 3. Requirements\n\nSee FR-002 below.\n\n- FR-001: As a guest, I want a basket\n"
       "- **FR-002**: Pay by card\n- [ ] NFR-S001: No card number is stored\n<!-- FR-009: old -->\n")
TEXT = ("# Shop design\n\n## Architecture\n\nFR-001 is the basket service.\n\n## Security\n\n"
        "NFR-S001 and FR-077, with SHA-256 and UTF-8.\n")


class Desk(Site):
    def page(self, query="", status=200):
        got = self.client.get("/design" + query)
        assert got.status_code == status, got.text
        return got.text

    def write(self, text=TEXT, step="save", rid="", base="0", title="Shop design", folder="shop",
              prd="", note="", was=None, **extra):
        # A form that was opened on version ``base``, by default with the details it now sends.
        if base.isdigit() and rid:
            was_title, was_folder, was_prd = was or (title, folder, prd)
            base = f"{base} {was_folder} {was_prd or '-'} {was_title}"
        return self.post("/design/save", {"step": step, "id": rid, "base": base, "title": title,
                                          "folder": folder, "prd": prd, "note": note,
                                          "text": text, **extra})

    def design(self, text=TEXT, **fields):
        got = self.write(text, **fields)
        assert got.status_code == 303, got.text
        return re.fullmatch(r"/design\?id=([0-9a-f]{32})", got.headers["location"]).group(1)

    def send(self, rid, *files, base=1, token=None, headers=None, more=()):
        kind, body = multipart(("csrf", None, (token or self.token()).encode()),
                               ("id", None, rid.encode()), ("base", None, str(base).encode()),
                               *more, *(("image", n, d) for n, d in files))
        return self.client.post("/design/images", content=body, headers={
            "content-type": kind, "origin": ORIGIN, **(headers or {})})

    def act(self, rid, version, sha, decision="approve", **headers):
        if decision in ("delete", "archive") and " " not in str(version):
            version = f"{version} shop Shop design"
        return self.post("/design/decide", {"id": rid, "version": str(version), "sha": sha,
                                            "decision": decision}, **headers)

    def sha(self, rid, query=""):
        return re.search(r"<code>([0-9a-f]{64})</code>", self.page(f"?id={rid}{query}"))[1]


@pytest.fixture
def desk(tmp_path, secrets_dir):  # noqa: F811
    return Desk(tmp_path, secrets_dir)


def words(html):
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", html)).split())


# --- the list ------------------------------------------------------------------------------


def test_the_page_is_a_tool_and_no_preview(desk):
    page = desk.page()
    assert "<h1>Design</h1>" in page and "No design yet" in page
    assert "preview" not in words(page).lower() and "sample" not in words(page).lower()
    assert '<a href="/design" aria-current="page"' in page


def test_the_list_shows_state_prd_and_images(desk):
    prd = desk.made(PRD, title="Shop <b>PRD</b>")
    rid = desk.design(prd=prd)
    desk.design(title="Other", folder="other")
    assert desk.send(rid, ("a.png", png())).status_code == 303
    text = words(desk.page())
    assert "Shop design Draft For the PRD Shop <b>PRD</b> /work/shop, version 2, 1 image," in text
    assert "Other Draft No PRD linked /work/other, version 1, no images," in text
    assert "<b>PRD</b>" not in desk.page()


# --- the editor ----------------------------------------------------------------------------


def test_a_design_starts_from_the_template_and_from_a_prd(desk):
    prd = desk.made(PRD, title="Tea shop", folder="tea")
    page = desk.page("?new=template")
    for name in ("Context", "Architecture", "Data", "Interfaces", "Security",
                 "Visual language and tokens", "Decisions", "Open questions"):
        assert f"## {name}\n" in htmllib.unescape(page), name
    page = desk.page(f"?new=template&prd={prd}")
    assert f'<option value="{prd}" selected>Tea shop (/work/tea)</option>' in page
    assert 'name="title" type="text" value="Tea shop"' in page
    assert 'name="folder" type="text" value="tea"' in page
    assert f'href="/design?new=template&amp;prd={prd}"' in desk.get(f"?id={prd}")
    rid = desk.design(prd=prd)
    assert f'href="/design?id={rid}"' in desk.get(f"?id={prd}")


def test_a_preview_stores_nothing_and_keeps_every_field(desk):
    prd = desk.made(PRD)
    got = desk.write("# A *b*\n", step="preview", title="T", prd=prd, note="why")
    assert got.status_code == 200 and "<em>b</em>" in got.text
    assert f'<option value="{prd}" selected>' in got.text and 'value="why"' in got.text
    assert "No design yet" in desk.page()


def test_the_second_of_two_tabs_loses_nothing(desk):
    rid = desk.design()
    assert desk.write(TEXT + "First.\n", rid=rid, base="1").status_code == 303
    got = desk.write(TEXT + "Second.\n", rid=rid, base="1")
    assert got.status_code == 409 and "Second." in got.text
    assert "<del>First.</del>" in got.text and "<ins>Second.</ins>" in got.text
    assert "Save version 3" in got.text
    assert "First." in desk.page(f"?id={rid}") and "Second." not in desk.page(f"?id={rid}")
    # The other two forms of a page left open: an upload and a removal.
    assert desk.send(rid, ("a.png", png()), base=1).status_code == 409
    assert desk.act(rid, 1, "0" * 64, "remove").status_code == 409
    assert "Version 3" not in desk.page(f"?id={rid}")


@pytest.mark.parametrize("change", [
    {"title": ""}, {"folder": "../x"}, {"text": " "}, {"prd": "f" * 32}])
def test_a_refused_save_shows_the_typed_text_again(desk, change):
    got = desk.write(**{"text": "Typed words\n", "title": "Kept", **change})
    assert got.status_code == 400 and 'role="alert"' in got.text
    assert "text" in change or "Typed words" in got.text
    assert "No design yet" in desk.page()


def test_what_a_design_says_is_shown_as_text(desk):
    rid = desk.design("# <script>alert(1)</script>\n\n![x](https://example.com/a.png)\n",
                      title="<img src=x onerror=alert(1)>", note="<i>n</i>")
    for query in ("", f"?id={rid}", f"?id={rid}&view=edit", f"?id={rid}&view=source"):
        page = desk.page(query)
        assert "<script>alert" not in page and "<img src=x" not in page and "<i>n" not in page
        assert 'src="https:' not in page


# --- the images ----------------------------------------------------------------------------


def test_images_are_added_shown_and_removed(desk):
    rid = desk.design()
    got = desk.send(rid, ("Login screen.PNG", png()), ("b.jpg", jpeg()), ("c.webp", webp()))
    assert (got.status_code, got.headers["location"]) == (303, f"/design?id={rid}#images")
    page = desk.page(f"?id={rid}")
    shown = re.findall(r'<img src="(/design/image\?id=[0-9a-f]{32}&amp;sha=[0-9a-f]{64})" '
                       r'alt="([^"]+)"', page)
    assert [n for _, n in shown] == ["login-screen.png", "b.jpg", "c.webp"]
    for (src, name), data, kind in zip(shown, (png(), jpeg(), webp()),
                                       ("image/png", "image/jpeg", "image/webp")):
        image = desk.client.get(htmllib.unescape(src))
        assert image.status_code == 200 and image.content == data
        assert image.headers["content-type"] == kind
        assert image.headers["x-content-type-options"] == "nosniff"
        assert image.headers["content-security-policy"] == (
            "default-src 'none'; frame-ancestors 'none'; sandbox")
        assert image.headers["content-disposition"] == f'inline; filename="{name}"'
        assert image.headers["cache-control"] == "no-store"
    first = shown[0][0][-64:]
    assert desk.act(rid, 2, first, "remove").status_code == 303
    assert "login-screen.png" not in re.findall(r'alt="([^"]+)"', desk.page(f"?id={rid}"))
    assert "login-screen.png" in re.findall(r'alt="([^"]+)"', desk.page(f"?id={rid}&v=2"))
    # An older version offers neither a removal nor an upload.
    assert "/design/images" not in desk.page(f"?id={rid}&v=2")
    assert 'value="remove"' not in desk.page(f"?id={rid}&v=2")


@pytest.mark.parametrize("name, data", [
    ("a.png", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"),
    ("a.png", b"<!doctype html><script>alert(1)</script>"), ("a.png", png() + b"<script>"),
    ("a.png", b""), ("a.svg", b"<svg/>"), ("a.gif", b"GIF89a" + b"\0" * 30),
    ("<script>alert(1)</script>.png", b"x")])
def test_a_hostile_file_changes_nothing(desk, name, data):
    rid = desk.design()
    got = desk.send(rid, ("good.png", png()), (name, data))
    assert got.status_code == 400 and "no image was added" in got.text
    assert "<script>alert" not in got.text
    assert "Version 2" not in desk.page(f"?id={rid}")
    assert "design-refused reason=malformed" in desk.lines()[-1]


def test_an_upload_needs_the_session_the_origin_and_the_token(desk):
    rid, good = desk.design(), ("a.png", png())
    assert desk.send(rid, good, headers={"origin": "http://evil.example"}).status_code == 403
    assert desk.send(rid, good, token="A" * 43).status_code == 403
    assert desk.lines()[-1].startswith("design-refused reason=csrf")
    assert desk.send(rid, good, more=[("step", None, b"x")]).status_code == 400
    assert desk.send("f" * 32, good).status_code == 404
    assert desk.send(rid, good, base="x").status_code == 400
    assert desk.send(rid).status_code == 400
    desk.client.cookies.clear()
    out = desk.client.post("/design/images", content=b"", headers={"origin": ORIGIN})
    assert out.status_code in (302, 303) and "/login" in out.headers["location"]


def test_an_upload_that_is_too_large_is_refused_before_it_is_read(desk):
    rid = desk.design()
    got = desk.client.post("/design/images", content=b"x", headers={
        "origin": ORIGIN, "content-type": "multipart/form-data; boundary=x",
        "content-length": str(designpage.MAX_UPLOAD + 1)})
    assert got.status_code == 413 and "8 MiB" in got.text
    assert "Version 2" not in desk.page(f"?id={rid}")


@pytest.mark.parametrize("query", ["", "?id=x&sha=y", "?id={rid}", "?id={rid}&sha=" + "0" * 64,
                                   "?id={rid}&sha=../../gate", "?id={other}&sha={sha}",
                                   "?id={rid}&sha={sha}&type=text/html"])
def test_an_image_has_one_address_only(desk, query):
    rid, other = desk.design(), desk.design(title="Other")
    desk.send(rid, ("a.png", png()))
    sha = re.search(r"sha=([0-9a-f]{64})", desk.page(f"?id={rid}"))[1]
    got = desk.client.get("/design/image" + query.format(rid=rid, other=other, sha=sha))
    assert got.status_code == 404 and got.headers["content-type"].startswith("text/html")


def test_nobody_sees_an_image_without_a_session(desk):
    rid = desk.design()
    desk.send(rid, ("a.png", png()))
    src = htmllib.unescape(re.search(r'<img src="([^"]+)"', desk.page(f"?id={rid}"))[1])
    desk.client.cookies.clear()
    assert desk.client.get(src).status_code in (302, 303, 401)


# --- the requirements ----------------------------------------------------------------------


def table(page):
    return [tuple(words(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S))
            for row in re.findall(r"<tr data-met.*?</tr>", page, re.S)]


def test_the_requirements_of_the_prd_are_compared_with_the_text(desk):
    prd = desk.made(PRD, title="Shop PRD")
    rid = desk.design(prd=prd)
    page = desk.page(f"?id={rid}")
    assert table(page) == [("FR-001", "As a guest, I want a basket", "Architecture"),
                           ("FR-002", "Pay by card", "Not named"),
                           ("NFR-S001", "No card number is stored", "Security")]
    text = words(page)
    assert "2 of 3 named in this design" in text and "Shop PRD , version 1, not approved" in text
    assert "The design names 1 that the PRD does not have: FR-077 ( Security )" in text
    assert "1 of the PRD's 3 requirements is not named in this version." in text
    assert "SHA-256" not in " ".join(c for row in table(page) for c in row)
    assert re.search(r'<a href="#(s\d+)">Security</a>', page)


def test_more_ids_than_the_page_lists_are_counted(desk):
    known = "".join(f"FR-{n}: a\n\n" for n in range(1000, 1500))
    more = "".join(f"FR-{n}: b\n\n" for n in range(2000, 2503))
    page = desk.page(f"?id={desk.design('# D' + chr(10) * 2 + known + more, prd=desk.made('# P' + chr(10) * 2 + known))}")
    assert len(table(page)) == 500
    text = words(page)
    assert "The design names 503 that the PRD does not have: FR-2000" in text
    assert "FR-2499 ( D ) and 3 more." in text and "FR-2500" not in text.split("The design names 503")[1].split(" more.")[0]
    text = words(desk.page(f"?id={desk.design('# D' + chr(10) * 2 + known + more)}"))
    assert "This design names FR-1000 ( D )" in text and "FR-1499 ( D ) and 503 more." in text
    text = words(desk.page(f"?id={desk.design('# D' + chr(10) * 2 + more, prd=desk.made('# P'))}"))
    assert "The PRD has no requirement ids" in text and "FR-2499 ( D ) and 3 more." in text


def test_the_approved_version_of_the_prd_counts(desk):
    prd = desk.made(PRD)
    sha = re.search(r'name="sha" value="([0-9a-f]{64})"', desk.get(f"?id={prd}"))[1]
    assert desk.decide(prd, 1, sha).status_code == 303
    assert desk.save(PRD + "- FR-003: Later\n", rid=prd, base="1").status_code == 303
    page = desk.page(f"?id={desk.design(prd=prd)}")
    assert "version 1, approved" in words(page) and "FR-003" not in page


@pytest.mark.parametrize("text, said", [
    (None, "No PRD is linked"), ("# Shop\n\nNo ids here.\n", "no requirement ids such as")])
def test_without_ids_or_a_prd_the_page_says_so(desk, text, said):
    prd = desk.made(text) if text else ""
    page = desk.page(f"?id={desk.design(prd=prd)}")
    assert said in words(page) and not table(page)


def test_a_linked_prd_that_is_gone_is_said_and_the_design_stays(desk):
    prd = desk.made(PRD)
    rid = desk.design(prd=prd)
    (desk.data / "prd" / f"{prd}.json").write_text("{}")
    page = words(desk.page(f"?id={rid}"))
    assert "The linked PRD cannot be compared." in page and "FR-001 ( Architecture )" in page
    assert "For a PRD that cannot be read" in words(desk.page())
    # The broken link does not stop an edit.
    assert desk.write(TEXT + "x\n", rid=rid, base="1", prd=prd).status_code == 303


def counted(text):
    return sorted(designpage._mentions(text)[0])


@pytest.mark.parametrize("text, ids", [
    ("FR-1.1: cart\nFR-1.2: pay", ["FR-1.1", "FR-1.2"]), ("FR-001a: x, FR-001b.", ["FR-001a", "FR-001b"]),
    ("AC-1, INT-004 and REQ-12.", ["AC-1", "INT-004", "REQ-12"]), ("See FR-1.", ["FR-1"]),
    ("**FR-1.1**: a, _FR-2_, `FR-3`, FR\u2011004", ["FR-004", "FR-1.1", "FR-2", "FR-3"]),
    # What the page shows as text or code hides nothing.
    ("The mark `<!--` opens one.\n\nFR-001: a\n", ["FR-001"]),
    ("```\n<!--\n```\nFR-001: a\n", ["FR-001"]), ("Then <!-- is text\nFR-001 -->\n", ["FR-001"]),
    ("<!-- never closed\nFR-001: a\n", ["FR-001"]),
    # What it shows as a hidden comment does.
    ("<!-- FR-9 -->FR-1\n<!--\nFR-8\n--> FR-2\n", ["FR-1", "FR-2"]),
    ("a <!-- FR-9 --> `<!-- FR-3 -->`\n", ["FR-3"]),
    # In a quote too, whose own code and comments end with it.
    ("> <!--\n> FR-009\n> -->\n> FR-1\n", ["FR-1"]), ("> > <!--\n> > FR-9\n> > --> FR-2\n", ["FR-2"]),
    ("> ```\n> <!--\nFR-1\n> -->\n", ["FR-1"]), ("> <!--\nFR-1\n> -->\n", ["FR-1"]),
    ("- a\n  <!--\n  FR-1\n  -->\n", ["FR-1"]), ("- a\n\n  <!--\n  FR-9\n  -->\n", []),
    # An escaped hyphen, and the dash or minus sign that an editor puts in its place.
    ("FR\\-001, NFR\\-S001 and FR\\-1\\.2", ["FR-001", "FR-1.2", "NFR-S001"]),
    ("FR\u2013001, SEC\u2212002, AC\u20143 and **BR**\u20134", ["AC-3", "BR-4", "FR-001", "SEC-002"]),
    ("FR-001\u2013FR-004, FR\u20135\u2013FR\u20136, PRD\u2013FR-7",
     ["FR-001", "FR-004", "FR-5", "FR-6", "FR-7"])])
def test_requirement_ids_are_read_whole(text, ids):
    assert counted(text) == ids


@pytest.mark.parametrize("token", ["FR-001a-2", "FR-12345", "REQ-AUTH-001", "STORY-7", "fr-001",
                                   "FR001", "FR_001", "FR-001-FR-004", "FR-1.1.1.1.1.1", "FR 001",
                                   "SEC001", "BR001", "AC1", "NFRS001", "FR.001", "SEC 001",
                                   "BR 001", "AC 1", "US 3", "INT 4", "UR 1", "FR:001", "FR: 001",
                                   "FR#1", "FR - 001", "FR- 001", "FR\u00a0001", "NFR  S001", "\u00adFR 001"])
def test_what_only_looks_like_an_id_is_listed_and_never_cut(token):
    said, _, other = designpage._mentions(f"- {token}: x\n")
    assert not said and list(other) == [token.lstrip("\u00ad")]


@pytest.mark.parametrize("token, shown", [
    ("FR-\u00ad001", "FR-(U+00AD)001"), ("FR\u200b-001", "FR(U+200B)-001"),
    ("FR-0\u200b01", "FR-0(U+200B)01"), ("FR-001\u200d2", "FR-001(U+200D)2"),
    ("FR\u2060001", "FR(U+2060)001"), ("FR\\-\ufeff001", "FR-(U+FEFF)001"),
    ("FR\u2013\u00ad001", "FR-(U+00AD)001"), ("SEC\u200b 001", "SEC(U+200B) 001"),
    ("see\u200bFR-001", "see(U+200B)FR-001")])
def test_an_id_with_a_character_that_nobody_sees_is_listed_with_it(token, shown):
    said, _, other = designpage._mentions(f"- {token}: x\n")
    assert not said and list(other) == [shown]


def test_a_character_that_nobody_sees_beside_an_id_changes_nothing():
    said, _, other = designpage._mentions("\ufeffFR-001\u200b, \u00adsoft\u00adware 3\u200b000 FR-2\n")
    assert sorted(said) == ["FR-001", "FR-2"] and not other


@pytest.mark.parametrize("text, ids, listed", [
    ("FR-001\u2013004", ["FR-001"], ["FR-001\u2013004"]),
    ("**FR-001** \u2013 004: x", ["FR-001"], ["FR-001 \u2013 004"]),
    ("FR-001 to 004", ["FR-001"], ["FR-001 to 004"]), ("FR-1\u201412", ["FR-1"], ["FR-1\u201412"]),
    ("FR-001 - 004", ["FR-001"], ["FR-001 - 004"]), ("FR-001/002", ["FR-001"], ["FR-001/002"]),
    ("FR-001, 002 x", ["FR-001"], ["FR-001, 002"]), ("FR-001..004", [], ["FR-001..004"]),
    ("FR-001-004", [], ["FR-001-004"]), ("FR-001\u2026004", ["FR-001"], ["FR-001\u2026004"]),
    # Two ids, and what follows an id in a sentence.
    ("FR-001\u2013FR-004", ["FR-001", "FR-004"], []), ("FR-001 \u2013 3 retries", ["FR-001"], []),
    ("FR-001: 200 users", ["FR-001"], []), ("FR-001 \u2013 2026-12-25", ["FR-001"], []),
    ("FR-001 \u2013 300ms", ["FR-001"], []), ("FR-1.1, 2.5 s", ["FR-1.1"], [])])
def test_the_rest_of_a_range_is_listed_as_not_counted(text, ids, listed):
    said, _, other = designpage._mentions(f"- {text}\n")
    assert sorted(said) == ids and list(other) == listed


def test_prose_that_looks_like_an_id_is_listed_and_the_list_stays_short():
    text = "The AC 1 kW unit, US 3 million.\n" + "".join(f"US {n} sold\n" for n in range(100, 150))
    said, _, other = designpage._mentions(text)
    assert not said and list(other)[:2] == ["AC 1", "US 3"]
    listed = designpage._uncounted(other)
    assert len(listed["words"]) == designpage.MAX_UNCOUNTED and listed["more"] == 32


def test_ordinary_words_are_no_ids():
    said, where, other = designpage._mentions("x86-64, utf-8, v1.2, 2026-12-25, well-known, h2.\n")
    assert not said and not where and not other


@pytest.mark.parametrize("line, heading", [
    ("# A", "A"), ("## A b ##", "A b"), ("   ###\tA\t#\t# ", "A"), ("# A # B", "A # B"), ("# #", "#")])
def test_an_id_stands_under_its_heading_without_the_closing_marks(line, heading):
    assert designpage._mentions(f"{line}\n\nFR-1\n")[1] == {"FR-1": heading}


@pytest.mark.parametrize("text", [
    "# x" + " " * 262_000 + "y", "# x" + "#" * 262_000 + "y", "# \t" * 87_000 + "y", "~" * 262_000 + "`",
    "<!--" * 65_000, "`" * 262_000, "A-" * 131_000, "<!--\n" * 9_990, "FR-" * 87_000, "\\-" * 131_000,
    "FR\u2013" * 52_000, "FR " * 87_000, "US 3 " * 52_000, "FR:" * 87_000, "FR-1 " * 52_000,
    "FR-1\u2013" * 43_000, "FR-1 to " * 32_000, "\u200b" * 87_000, "F\u00ad" * 87_000,
    "FR\u200b-" * 43_000, "FR" + " " * 262_000 + "1", "FR-1" + " " * 262_000 + "2", "> <!--\n" * 9_990, "- a\n  <!--\n" * 4_990, "> " * 131_000],
    ids=lambda text: ascii(text[:8]))
def test_a_text_of_hostile_lines_is_read_quickly(text):
    """At the largest size that the page takes. Some took minutes; now each takes well under a
    second, so 20 are enough for a busy computer. Signals reach a search that runs."""
    def late(*_):
        raise AssertionError("too slow for this text")
    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(20)
    try:
        designpage._mentions(text)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def test_ids_that_are_not_counted_are_named_on_the_page(desk):
    prd = desk.made("# Shop\n\nFR-1.1: cart\n\nFR-1.2: pay\n\nREQ-<b>AUTH-001: in\n\nSTORY-7: x\n")
    rid = desk.design("# D\n\n## Architecture\n\nFR-1.1 here, and TASK-9.\n", prd=prd)
    page = desk.page(f"?id={rid}")
    assert [(r[0], r[2]) for r in table(page)] == [("FR-1.1", "Architecture"), ("FR-1.2", "Not named")]
    text = words(page)
    assert "1 of 2 named in this design" in text
    assert "Not counted in the PRD: AUTH-001 , STORY-7 ." in text
    assert "Not counted in this design: TASK-9 ." in text
    # Without one id that counts, those that do not are still named.
    page = words(desk.page(f"?id={desk.design(prd=desk.made('# A' + chr(10) * 2 + 'STORY-7: x' + chr(10)))}"))
    assert "no requirement ids such as" in page and "Not counted in the PRD: STORY-7 ." in page


# --- what cannot be read is said ------------------------------------------------------------


def test_the_prd_page_never_says_none_for_designs_it_cannot_read(desk):
    prd = desk.made(PRD)
    assert "No design is linked to this PRD." in desk.get(f"?id={prd}")
    first, second = desk.design(prd=prd), desk.design(prd=prd, title="Second")
    records = desk.data / "design"
    (records / f"{second}.json").write_text("{}")
    page = desk.get(f"?id={prd}")
    assert f'href="/design?id={first}"' in page and "1 design record cannot be read" in words(page)
    (records / f"{first}.json").write_text("{}")
    page = words(desk.get(f"?id={prd}"))
    assert "No design is linked" not in page and "2 design records cannot be read" in page
    records.rename(desk.data / "away")
    records.write_text("no directory")
    page = words(desk.get(f"?id={prd}"))
    assert "No design is linked" not in page and "The designs cannot be read" in page


def test_the_prd_page_names_archived_designs(desk):
    prd = desk.made(PRD)
    rid = desk.design(prd=prd)
    sha = desk.sha(rid)
    assert desk.act(rid, 1, sha).status_code == 303
    assert desk.act(rid, 1, sha, "archive").status_code == 303
    page = desk.get(f"?id={prd}")
    assert f'href="/design?id={rid}"' in page and "No design is linked" not in page
    assert "Shop design archived" in words(page)


def test_the_editor_says_when_prds_cannot_be_read(desk):
    prd = desk.made(PRD)
    assert "cannot be read" not in words(desk.page("?new=template"))
    (desk.data / "prd" / f"{prd}.json").write_text("{}")
    assert "1 PRD cannot be read, so it is not in the list." in words(desk.page("?new=template"))
    token = desk.client.get("/design?new=template").text
    token = re.search(r'name="csrf" value="([^"]+)"', token)[1]
    (desk.data / "prd").rename(desk.data / "away")
    (desk.data / "prd").write_text("no directory")
    got = desk.client.post("/design/save", headers={"origin": ORIGIN}, data={
        "csrf": token, "step": "preview", "id": "", "base": "0", "title": "T", "folder": "shop",
        "prd": "", "note": "", "text": "Typed\n"})
    assert "Typed" in got.text and "The PRDs cannot be read, so none can be chosen." in words(got.text)


# --- a body that does not arrive ------------------------------------------------------------


@pytest.mark.parametrize("path, view", [("/design/images", "/design"), ("/design/save", "/design"),
                                        ("/design/decide", "/design"), ("/prd/save", "/prd"),
                                        ("/prd/approve", "/prd"), ("/login", "/login")])
def test_a_stalled_body_blocks_nobody_and_ends(desk, monkeypatch, path, view):
    monkeypatch.setattr(csrf, "BODY_SECONDS", .6, raising=False)
    cookie = "; ".join(f"{c.name}={c.value}" for c in desk.client.cookies.jar)

    async def call(method, where, receive, *extra):
        out = []

        async def send(message):
            out.append(message)
        await desk.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                        "method": method, "scheme": "http", "path": where,
                        "raw_path": where.encode(), "query_string": b"", "root_path": "",
                        "client": ("127.0.0.1", 1), "server": ("x", 80),
                        "headers": [(b"host", ORIGIN.partition("//")[2].encode()),
                                    (b"cookie", cookie.encode()), *extra]}, receive, send)
        return out[0]["status"], b"".join(m.get("body", b"") for m in out[1:])

    async def main():
        async def stalled():
            await asyncio.Event().wait()

        async def empty():
            return {"type": "http.request", "body": b"", "more_body": False}
        upload = asyncio.create_task(call(
            "POST", path, stalled, (b"origin", ORIGIN.encode()), (b"content-length", b"1000"),
            (b"content-type", b"multipart/form-data; boundary=x" if path == "/design/images"
             else b"application/x-www-form-urlencoded")))
        await asyncio.sleep(.1)
        assert not upload.done()
        status, _ = await asyncio.wait_for(call("GET", view, empty), 5)
        assert status in (200, 303) and not upload.done(), "the page waited for the upload"
        return await asyncio.wait_for(upload, 5)

    status, body = asyncio.run(main())
    assert status == 408 and b"did not arrive in time" in body
    assert b"connection was too slow" in body
    assert (b"smaller ones" if path == "/design/images" else b"go back and try again") in body
    assert "reason=malformed" in desk.lines()[-1]


def test_a_large_body_has_more_time_than_a_small_one():
    assert csrf.body_seconds(0) == csrf.BODY_SECONDS <= 30
    assert 60 < csrf.body_seconds(designpage.MAX_UPLOAD) < 300


# --- damaged images -------------------------------------------------------------------------


def test_a_damaged_image_is_said_and_the_same_file_repairs_it(desk):
    rid = desk.design()
    desk.send(rid, ("a.png", png()), ("b.jpg", jpeg()))
    assert "damaged" not in words(desk.page(f"?id={rid}"))
    file = desk.data / "design" / hashlib.sha256(png()).hexdigest()
    file.write_bytes(b"x")
    page = desk.page(f"?id={rid}")
    assert "The image a.png is damaged" in words(page) and "upload the same file again" in words(page)
    assert re.findall(r'<img [^>]*alt="([^"]+)"', page) == ["b.jpg"]
    assert "b.jpg is damaged" not in words(page)
    assert desk.act(rid, 2, desk.sha(rid)).status_code != 303
    assert desk.send(rid, ("again.png", png()), base=2).status_code == 303
    page = desk.page(f"?id={rid}")
    assert file.read_bytes() == png() and "damaged" not in words(page) and "Version 3" not in page
    assert desk.send(rid, ("again.png", png()), base=2).status_code == 400
    assert desk.act(rid, 2, desk.sha(rid)).status_code == 303
    # The approved version too, and the Terminal's copy stays right.
    file.unlink()
    assert "a.png is damaged" in words(desk.page(f"?id={rid}"))
    assert desk.send(rid, ("again.png", png()), base=2).status_code == 303
    assert "damaged" not in words(desk.page(f"?id={rid}"))


def test_the_page_says_that_an_image_s_hidden_data_is_kept(desk):
    text = words(desk.page(f"?id={desk.design()}"))
    assert "where and when" in text and "is kept and goes into the project" in text


# --- approval ------------------------------------------------------------------------------


def test_an_approval_covers_the_images(desk):
    rid = desk.design()
    alone = desk.sha(rid)
    desk.send(rid, ("a.png", png()))
    both = desk.sha(rid)
    assert alone != both
    assert desk.act(rid, 2, alone).status_code == 409
    assert desk.act(rid, 2, both).status_code == 303
    handed = json.loads((desk.handover / f"design-{rid}.json").read_text())
    assert handed["sha256"] == both and [i["name"] for i in handed["images"]] == ["a.png"]
    assert [line.split(" ip=")[0] for line in desk.lines() if line.startswith("design-approve")]
    desk.send(rid, ("b.webp", webp()), base=2)
    assert "Version 2 is approved, not this one." in words(desk.page(f"?id={rid}"))
    assert json.loads((desk.handover / f"design-{rid}.json").read_text()) == handed
    assert desk.act(rid, 2, both, "withdraw").status_code == 303
    assert not (desk.handover / f"design-{rid}.json").exists()


def test_a_decision_needs_the_origin_and_a_known_word(desk):
    rid = desk.design()
    sha = desk.sha(rid)
    assert desk.act(rid, 1, sha, origin="http://evil.example").status_code == 403
    for version, word in (("1", "destroy"), ("0", "approve"), ("x", "remove"), ("1", "")):
        assert desk.act(rid, version, sha, word).status_code == 400
    assert not list(desk.handover.iterdir())


def test_the_command_ties_the_run_to_the_approved_design_and_prd(desk):
    prd = desk.made(PRD, title="Shop PRD")
    rid = desk.design(prd=prd)
    assert "/conductor-dev:conduct" not in desk.page(f"?id={rid}")
    desk.act(rid, 1, desk.sha(rid))
    page = htmllib.unescape(desk.page(f"?id={rid}"))
    assert desk.sha(rid) != hashlib.sha256(TEXT.encode()).hexdigest(), "not the text's alone"
    # The PRD is not approved: it is not in the command.
    assert ("<code>/conductor-dev:conduct new --design docs/design/shop-design.md "
            f"--expect-design-sha256 {desk.sha(rid)} <what to build></code>") in page
    sha = hashlib.sha256(PRD.encode()).hexdigest()
    desk.decide(prd, 1, sha)
    page = htmllib.unescape(desk.page(f"?id={rid}"))
    assert (f"<code>/conductor-dev:conduct new --prd docs/prd/shop-prd.md --expect-sha256 {sha} "
            "--design docs/design/shop-design.md --expect-design-sha256 "
            f"{desk.sha(rid)}</code>") in page


def test_the_design_s_hash_in_the_command_is_the_one_that_covers_its_images(desk):
    """The Conductor makes the hash as design.manifest() does, from the text and every image. The
    SHA-256 of the text alone would be refused."""
    rid = desk.design()
    desk.send(rid, ("a.png", png()))
    desk.act(rid, 2, desk.sha(rid))
    page = htmllib.unescape(desk.page(f"?id={rid}"))
    start = re.search(r"<code>(/conductor-dev:conduct new [^\n]*)</code>", page)[1]
    alone = hashlib.sha256(TEXT.encode()).hexdigest()
    manifest = f"bp-design/1\ntext {alone}\nimage {hashlib.sha256(png()).hexdigest()} a.png\n"
    both = hashlib.sha256(manifest.encode()).hexdigest()
    assert both == desk.sha(rid) != alone
    assert start == ("/conductor-dev:conduct new --design docs/design/shop-design.md "
                     f"--expect-design-sha256 {both} <what to build>. The design's images are in "
                     "docs/design/shop-design/")


def test_the_page_warns_when_the_conductor_will_refuse_the_approved_prd(desk):
    prd = desk.made(PRD_TEMPLATE, title="Shop PRD")
    rid = desk.design(prd=prd)
    desk.act(rid, 1, desk.sha(rid))
    warning = "The Conductor will refuse this command"
    assert warning not in words(desk.page(f"?id={rid}")), "the PRD is not in the command yet"
    desk.decide(prd, 1, hashlib.sha256(PRD_TEMPLATE.encode()).hexdigest())
    page = desk.page(f"?id={rid}")
    assert (f"{warning}: 22 of the required sections of the PRD\u2019s approved version 1 are "
            "missing or empty.") in words(page)
    assert f'<a href="/prd?id={prd}&amp;v=1">' in page
    assert "Place this version of the PRD beside it, unless it is there already" in words(page)
    # Every section written, in the approved version: the newest one does not count.
    full = re.sub(r"(?m)^(#+ .*)$", r"\1\n\nWritten.\n", PRD_TEMPLATE)
    desk.save(full, rid=prd, base="1", title="Shop PRD")
    assert warning in words(desk.page(f"?id={rid}"))
    desk.decide(prd, 2, hashlib.sha256(prd_clean(full).encode()).hexdigest())
    page = words(desk.page(f"?id={rid}"))
    assert "--prd docs/prd/shop-prd.md" in page and warning not in page


def test_the_page_says_what_the_conductor_checks_and_what_it_does_not(desk):
    rid = desk.design()
    desk.act(rid, 1, desk.sha(rid))
    page = words(desk.page(f"?id={rid}"))
    assert "does not start when the text or an image differs" in page
    assert "that is not part of the design stops it too" in page
    assert "It does not know whether the approval still stands" in page
    assert "nothing records whether an agent read the design" in page
    assert "no option for a design" not in page and "does not check or record" not in page


def test_a_comparison_shows_text_and_images(desk):
    rid = desk.design()
    desk.send(rid, ("a.png", png()))
    desk.write(TEXT + "More.\n", rid=rid, base="2")
    page = desk.page(f"?id={rid}&view=compare&v=2")
    assert "a.png added" in words(page) and "The two texts are the same." in page
    page = desk.page(f"?id={rid}&view=compare&v=3")
    assert "Both versions have the same images." in page and "<ins>More.</ins>" in page
    desk.page(f"?id={rid}&view=compare&v=1", 404)


@pytest.mark.parametrize("query", ["?id=x", "?x=1", "?id=" + "f" * 32, "?new=other",
                                   "?new=template&prd=x", "?new=template&prd=" + "f" * 32,
                                   "?new=template&id=" + "f" * 32, "?id={rid}&view=x",
                                   "?id={rid}&v=9", "?id={rid}&id={rid}"])
def test_an_address_of_no_page_is_404(desk, query):
    desk.page(query.format(rid=desk.design()), 404)


# --- the running project -------------------------------------------------------------------


def band(*gates):
    return {"state": "run", "word": "Live", "title": "Shop", "run": {"folder": "shop"},
            "gates": [{"name": n, "says": n.replace("_", " "), "result": r, "kind": k}
                      for n, r, k in gates]}


def test_only_exported_design_gates_are_shown():
    got = designpage.running(band(("security_design", "passed", "pass"), ("tests", "failed", "fail")))
    assert got["folder"] == "shop" and [g["says"] for g in got["gates"]] == ["security design"]
    assert designpage.running({"state": "down", "word": "Not reachable", "line": "No answer"}) == {
        "state": "unknown", "word": "Not reachable", "line": "No answer"}
    assert designpage.running({"state": "empty", "word": "No run yet"})["state"] == "empty"


def test_the_page_says_that_the_design_rules_are_not_connected(desk):
    text = words(desk.page())
    assert "The gate's rules and their tests are not connected to this page." in text
    assert "cat .conductor/design.json" in text


# --- what must not get lost ----------------------------------------------------------------


def field(html, name):
    return htmllib.unescape(re.search(rf'name="{name}"[^>]* value="([^"]*)"', html)[1])


def test_details_changed_in_another_tab_are_shown_and_never_put_back(desk):
    prd = desk.made(PRD, title="Shop PRD")
    rid = desk.design()
    older = field(desk.page(f"?id={rid}&view=edit"), "base")
    assert older == "1 shop - Shop design"
    # The other tab changes the title and the link and keeps the text: no new version.
    desk.design(rid=rid, base=older, title="Shop & more", prd=prd)
    got = desk.write(TEXT + "Mine.\n", rid=rid, base=older)
    assert got.status_code == 409 and "Mine." in got.text
    shown = words(got.text)
    assert "Title: now Shop & more, before Shop design" in shown
    assert "PRD: now Shop PRD, before none" in shown
    assert field(got.text, "title") == "Shop & more" and f'value="{prd}" selected' in got.text
    assert field(got.text, "base") == f"1 shop {prd} Shop & more"
    assert desk.lines()[-1].startswith("design-refused reason=changed")
    page = desk.page(f"?id={rid}")
    assert "Shop &amp; more" in page and "Mine." not in page


def test_a_form_of_an_earlier_sign_in_keeps_the_typed_text(desk):
    old = {"csrf": desk.token(), "step": "save", "id": "", "base": "0", "title": "Shop design",
           "folder": "shop", "prd": "", "note": "Mine", "text": TEXT}
    desk.client.cookies.set("bp_session", desk.app.state.sessions.issue(ADMIN, NOW))
    got = desk.client.post("/design/save", data=old, headers={"origin": ORIGIN})
    assert got.status_code == 403 and "your text is still here" in words(got.text)
    assert field(got.text, "note") == "Mine" and "basket service" in got.text
    assert "No design yet" in desk.page(), "nothing was saved"
    again = {**old, "csrf": field(got.text, "csrf")}
    for data, sent in ((old, "http://evil"), ({**old, "base": "x"}, ORIGIN),
                       ({**old, "more": "1"}, ORIGIN)):
        bad = desk.client.post("/design/save", data=data, headers={"origin": sent})
        assert bad.status_code == 403 and "<textarea" not in bad.text
    assert desk.client.post("/design/save", data=again,
                            headers={"origin": ORIGIN}).status_code == 303


def test_an_old_form_keeps_the_typed_text_when_the_data_cannot_be_read(desk, monkeypatch):
    from bphome.store import StoreError
    rid = desk.design()
    mine = TEXT + "Mine.\n"
    old = {"csrf": desk.token(), "step": "save", "id": rid, "base": "1 shop - Shop design",
           "title": "Shop design", "folder": "shop", "prd": "", "note": "Mine", "text": mine}
    desk.client.cookies.set("bp_session", desk.app.state.sessions.issue(ADMIN, NOW))

    def fail(*_args, **_kwargs):
        raise StoreError("unreadable")
    monkeypatch.setattr(Designs, "get", fail)
    got = desk.client.post("/design/save", data=old, headers={"origin": ORIGIN})
    assert got.status_code == 503 and "Nothing was changed" in words(got.text)
    assert field(got.text, "note") == "Mine" and "Mine.\n</textarea>" in got.text
    monkeypatch.undo()
    again = {**old, "csrf": field(got.text, "csrf")}
    assert desk.client.post("/design/save", data=again,
                            headers={"origin": ORIGIN}).status_code == 303


def test_a_damaged_version_leaves_the_way_to_the_others(desk):
    rid = desk.design()
    desk.design(TEXT + "Second.\n", rid=rid, base="1")
    (desk.data / "design" / f"{rid}.v0002.md").write_text("tampered\n")
    for query in (f"?id={rid}", f"?id={rid}&view=edit", f"?id={rid}&view=compare&v=2"):
        page = desk.page(query, 503)
        assert "Version 2 is damaged" in words(page), query
        assert f'href="/design?id={rid}&amp;v=1"' in page and "Shop design" in page
        assert f'href="/design?id={rid}&amp;view=remove"' in page
    assert "basket service" in desk.page(f"?id={rid}&v=1")
    assert "Shop design" in desk.page(), "the list still has it"


def test_a_draft_is_deleted_after_a_question(desk):
    rid = desk.design()
    sha = desk.sha(rid)
    asked = desk.page(f"?id={rid}&view=remove")
    assert "Delete this design?" in asked and "cannot be undone" in words(asked)
    assert 'value="delete"' in asked and 'value="archive"' not in asked
    assert desk.act(rid, 1, "0" * 64, "delete").status_code == 409
    got = desk.act(rid, 1, sha, "delete")
    assert (got.status_code, got.headers["location"]) == (303, "/design")
    assert desk.lines()[-1] == f"design-delete id={rid} version=1 sha256={sha} by={ADMIN} ip=invalid"
    assert "No design yet" in desk.page()
    desk.page(f"?id={rid}", 404)


def test_what_was_approved_once_is_archived_and_can_come_back(desk):
    rid = desk.design()
    sha = desk.sha(rid)
    handed = desk.handover / f"design-{rid}.json"
    desk.act(rid, 1, sha)
    assert desk.lines()[-1] == f"design-approve id={rid} version=1 sha256={sha} by={ADMIN} ip=invalid"
    desk.act(rid, 1, sha, "withdraw")
    assert desk.lines()[-1].startswith(f"design-withdraw id={rid} version=1 sha256={sha} by=")
    assert desk.act(rid, 1, sha, "delete").status_code == 400, "it was approved once"
    desk.act(rid, 1, sha)
    asked = desk.page(f"?id={rid}&view=remove")
    assert "Archive this design?" in asked and 'value="delete"' not in asked
    assert desk.act(rid, 1, sha, "archive").status_code == 303 and not handed.exists()
    assert desk.lines()[-1].startswith(f"design-archive id={rid} version=1 sha256={sha} by=")
    page = desk.page(f"?id={rid}")
    assert "This design is archived" in words(page) and 'value="restore"' in page
    for gone in ("bp-design place", "view=edit", 'value="approve"', 'action="/design/images"',
                 'value="remove"'):
        assert gone not in page, gone
    assert "Archived (1)" in words(desk.page())
    # An old tab changes nothing, and a typed text stays on the screen.
    got = desk.write(TEXT + "Mine.\n", rid=rid, base="1")
    assert got.status_code == 409 and "Mine." in got.text
    assert desk.send(rid, ("a.png", png())).status_code == 409
    assert desk.act(rid, 1, sha).status_code == 409
    assert "Restore it first" in desk.page(f"?id={rid}&view=edit", 409)
    assert desk.act(rid, 1, sha, "restore").status_code == 303 and handed.exists()
    assert f"bp-design check {rid} {sha} docs/design/shop-design.md" in desk.page(f"?id={rid}")


def test_a_design_keeps_the_name_of_an_archived_prd(desk):
    prd = desk.made(PRD, title="Shop PRD")
    rid = desk.design(prd=prd)
    sha = re.search(r'name="sha" value="([0-9a-f]{64})"', desk.get(f"?id={prd}"))[1]
    desk.decide(prd, 1, sha)
    assert desk.decide(prd, "1 shop Shop PRD", sha, "archive").status_code == 303
    assert "For the PRD Shop PRD" in words(desk.page())
    page = desk.page(f"?id={rid}")
    assert "cannot be compared" not in words(page) and "--prd" not in page
    edit = desk.page(f"?id={rid}&view=edit")
    assert f'<option value="{prd}" selected>' in edit and "Shop PRD" in edit
    assert "Shop PRD" not in desk.page("?new=template"), "a new design is not offered it"


def test_a_design_renamed_after_the_question_is_asked_about_again(desk):
    rid = desk.design()
    sha = desk.sha(rid)
    asked = htmllib.unescape(re.search(r'name="version" value="([^"]*)"',
                                       desk.page(f"?id={rid}&view=remove"))[1])
    assert asked == "1 shop Shop design"
    assert desk.write(rid=rid, base="1 shop - Shop design", title="Other").status_code == 303
    assert desk.act(rid, asked, sha, "delete").status_code == 409
    assert desk.act(rid, "1 ", sha, "delete").status_code == 400
    assert desk.act(rid, "1 shop Other", sha).status_code == 400
    assert desk.act(rid, 1, sha).status_code == 303
    assert desk.act(rid, asked, sha, "archive").status_code == 409
    assert desk.act(rid, "1 shop Other", sha, "archive").status_code == 303


@pytest.mark.parametrize("part", ["text", "image"])
def test_a_damaged_approved_version_can_be_withdrawn(desk, part):
    rid = desk.design()
    desk.send(rid, ("a.png", png()))
    sha = desk.sha(rid)
    assert desk.act(rid, 2, sha).status_code == 303
    name = f"{rid}.v0002.md" if part == "text" else hashlib.sha256(png()).hexdigest()
    (desk.data / "design" / name).write_text("tampered\n")
    page = desk.page(f"?id={rid}", 503 if part == "text" else 200)
    said = words(page)
    assert "bp-design can still accept" in said
    assert "Restart the dashboard" not in said and "bp-design place" not in said
    form = re.search(r'<div class="alert".*?</form>', page, re.S)[0]
    assert f'name="sha" value="{sha}"' in form and 'name="version" value="2"' in form
    assert re.search(r'name="csrf" value="[^"]+"', form)
    handed = desk.handover / f"design-{rid}.json"
    assert handed.exists()
    assert desk.act(rid, 2, sha, "withdraw").status_code == 303
    assert not handed.exists()
    assert "still accept" not in desk.page(f"?id={rid}", 503 if part == "text" else 200)


def test_the_page_says_that_the_terminal_can_be_made_to_lie(desk):
    rid = desk.design()
    assert 'data-lines="10000"' in desk.page(f"?id={rid}&view=edit"), "prd.js measures a paste"
    desk.act(rid, 1, desk.sha(rid))
    assert "can fake what the Terminal shows" in words(desk.page(f"?id={rid}"))


def test_a_refused_upload_leads_back_to_its_design(desk):
    rid = desk.design()
    assert desk.send(rid, ("a.png", png())).status_code == 303
    again = desk.send(rid, ("a.png", png()), base=2)
    assert again.status_code >= 400 and "already has this image" in again.text
    assert f'href="/design?id={rid}"' in again.text
    absent = desk.send("0" * 32, ("a.png", png()))
    assert absent.status_code == 404 and "?id=" not in absent.text


def test_a_design_s_own_title_is_the_page_s_heading(desk):
    rid = desk.design()
    for query in ("", "&view=source", "&view=remove"):
        got = desk.page(f"?id={rid}{query}")
        assert re.findall(r"<h1>(.*?)</h1>", got) == ["Shop design"], query
        assert '<a href="/design">All designs</a>' in got, query
