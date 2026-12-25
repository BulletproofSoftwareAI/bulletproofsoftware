"""What the Design page draws (docs/design/design-tool.md): the list, a design with its images and
the requirements it answers, its editor, its exact text and a comparison. design.py keeps the
designs; the routes, with the sign-in, the form checks and the audit lines, are in app.py.

As on the PRD page (prdpage.py), a text is untrusted and reaches a template only as text, as the
renderer's own markup or as a line of a comparison.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

import markupsafe

from . import markdown, pictures, prdsections
from .design import MAX_IMAGES, MAX_TOTAL, Design, Designs
from .prd import MAX_BYTES, MAX_LINES, MAX_NOTE, MAX_TITLE, PrdRefused, Prds, clean
from .prdpage import (_BASE, _ID, _NUMBER, MAX_FORM, STATUS, STEPS, Asked,  # noqa: F401
                      _rows)
from .store import StoreError

SAVE_FIELDS = frozenset({"csrf", "step", "id", "base", "title", "folder", "prd", "note", "text"})
UPLOAD_FIELDS = frozenset({"csrf", "id", "base"})
DECIDE_FIELDS = frozenset({"csrf", "id", "version", "sha", "decision"})
# The upload form: the images of one version and the form around them. The front door lets 9 MB
# through on this one path (the Caddyfile).
MAX_UPLOAD = MAX_TOTAL + 64 * 1024
NO_PAGE = "There is no such page of a design."
TEMPLATE = (Path(__file__).parent / "design-template.md").read_text("utf-8")
REQUIRED = prdsections.required(TEMPLATE)

_SHA = re.compile(r"[0-9a-f]{64}")
_VIEWS = {None: "design_document.html", "edit": "design_editor.html",
          "source": "design_source.html", "compare": "design_compare.html"}

# A requirement's id as the PRD template writes it (FR-001, NFR-S001) or the Conductor's tracker
# does (REQ-001). Each id is counted as it is written: a range such as "FR-001 to FR-004" names
# two.
_REQUIREMENT = re.compile(r"(?<![\w-])(?:BR|FR|NFR|REQ|SEC|UR|US)-[A-Z]{0,3}[0-9]{1,4}(?![\w-])")
_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.+?)[ \t#]*$")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
MAX_REQUIREMENTS = 500
MAX_SAID = 160


# --- the addresses -------------------------------------------------------------------------


def asked(pairs: Iterable[tuple[str, str]]) -> tuple[Asked, str]:
    """The page that a query names, and the PRD that a new design is for (or ""); PrdRefused for
    any query that this app does not link to."""
    pairs = list(pairs)
    query = dict(pairs)
    if len(query) != len(pairs):
        raise PrdRefused(NO_PAGE, "absent")
    if not query:
        return Asked("design.html"), ""
    if "new" in query:
        if not set(query) <= {"new", "prd"} or query["new"] not in ("template", "import") \
                or not _ID.fullmatch(query.get("prd", "0" * 32)):
            raise PrdRefused(NO_PAGE, "absent")
        return Asked("design_editor.html", new=query["new"]), query.get("prd", "")
    if not set(query) <= {"id", "view", "v"} or not _ID.fullmatch(query.get("id", "")) \
            or query.get("view") not in _VIEWS or not _NUMBER.fullmatch(query.get("v", "1")):
        raise PrdRefused(NO_PAGE, "absent")
    return Asked(_VIEWS[query.get("view")], query["id"],
                 int(query["v"]) if "v" in query else None), ""


def address(doc: Design) -> str:
    """Where a form of this page leads: a constant and the id of a stored design."""
    return f"/design?id={doc.id}"


def image(designs: Designs, pairs: Iterable[tuple[str, str]]):
    """The image that an address of /design/image names: (Image, its bytes)."""
    pairs = list(pairs)
    query = dict(pairs)
    if len(pairs) != 2 or set(query) != {"id", "sha"} or not _ID.fullmatch(query["id"]) \
            or not _SHA.fullmatch(query["sha"]):
        raise PrdRefused("There is no such image.", "absent")
    return designs.image(designs.get(query["id"]), query["sha"])


# --- the pages -----------------------------------------------------------------------------


def view(designs: Designs, prds: Prds, want: Asked, prd: str, by: str) -> dict:
    """The fields of ``want``'s template, for the admin ``by``."""
    if want.template == "design.html":
        docs, damaged = designs.list()
        titles = {p.id: p.title for p in prds.list()[0]}
        return {"docs": docs, "damaged": damaged, "titles": titles}
    if want.new is not None:
        linked = prds.get(prd) if prd else None
        return editor(prds, title=linked.title if linked else "",
                      folder=linked.folder if linked else "", note="", base=0, kind=want.new,
                      prd=prd, text=TEMPLATE if want.new == "template" else "")
    doc = designs.get(want.id)
    n = want.v if want.v is not None else doc.latest.n
    if want.template == "design_compare.html":
        return _comparison(designs, doc, n)
    text = designs.text(doc, n)
    if want.template == "design_editor.html":
        return editor(prds, title=doc.title, folder=doc.folder, note="", base=doc.latest.n,
                      text=text, rid=doc.id, doc=doc, source=n, prd=doc.prd)
    version = doc.versions[n - 1]
    if want.template == "design_source.html":
        return {"doc": doc, "version": version, "text": markupsafe.Markup(markdown.text(text))}
    read = reading(text)
    linked = link(prds, doc.prd)
    return {"doc": doc, "version": version, "by": by, "handed": designs.handed(doc),
            "newest": version.n == doc.latest.n, "linked": linked,
            "commands": commands(doc, linked), "requirements": requirements(
                prds, linked, text, read["headings"]),
            "limits": {"images": MAX_IMAGES, "mib": pictures.MAX_BYTES // 1024 ** 2,
                       "total": MAX_TOTAL // 1024 ** 2}, **read}


def reading(text: str) -> dict:
    """``text`` rendered, and what someone should know before relying on it."""
    shown = markdown.render(text)
    places = {h.text: h.id for h in reversed(shown.headings)}
    sections = [{"label": s.title, "state": s.state, "open": s.open, "at": places.get(s.title)}
                for s in prdsections.check(text, REQUIRED)]
    return {"html": shown.html, "headings": shown.headings, "sections": sections,
            "hidden": markdown.hidden(text),
            "written": sum(s["state"] == "written" for s in sections),
            "to_fill": [s for s in sections if s["open"]]}


def link(prds: Prds, rid: str) -> dict | None:
    """The PRD a design is linked to, or None. ``doc`` is None when it cannot be read, and
    ``line`` then says why."""
    if not rid:
        return None
    try:
        return {"id": rid, "doc": prds.get(rid), "line": ""}
    except PrdRefused as refused:
        return {"id": rid, "doc": None, "line": refused.line}


def linked_to(designs: Designs, rid: str) -> list[Design]:
    """The designs made for the PRD ``rid``, for its page."""
    return [d for d in designs.list()[0] if d.prd == rid]


def commands(doc: Design, linked: dict | None) -> dict | None:
    """What to paste to build with the approved design. Ids, a hash and names of fixed shapes
    only (design.py checks them), never a design's own words."""
    if doc.approved is None:
        return None
    path, folder = f"docs/design/{doc.name}.md", f"/work/{doc.folder}"
    prd = linked["doc"] if linked else None
    ready = prd is not None and prd.approved is not None and prd.folder == doc.folder
    images = doc.versions[doc.approved.version - 1].images
    said = f"The approved design is {path}" + (
        f", with its images in docs/design/{doc.name}/" if images else "")
    start = (f"--prd docs/prd/{prd.name}.md " if ready else "<what to build>. ") + (
        f"{said}. Have the architect read it before writing .conductor/design.json.")
    return {"path": path, "folder": folder, "prd": prd.name if ready else "",
            "images": f"docs/design/{doc.name}/" if images else "",
            "place": f"mkdir -p {folder} && cd {folder} && bp-design place {doc.id} "
                     f"{doc.approved.sha256}",
            "place_prd": f"cd {folder} && bp-prd place {prd.id} {prd.approved.sha256}"
                         if ready else "",
            "start": f"/conductor-dev:conduct new {start}",
            "check": f"cd {folder} && bp-design check {path}"}


def _comparison(designs: Designs, doc: Design, n: int) -> dict:
    """Version ``n`` beside the approved one, or beside the version before it."""
    if not 1 <= n <= len(doc.versions):
        raise PrdRefused("There is no such version.", "absent")
    other = doc.approved.version if doc.approved and doc.approved.version != n else n - 1
    if other < 1:
        raise PrdRefused("Version 1 is the first one, so there is nothing to compare it with.",
                         "absent")
    old, new = (doc.versions[i - 1] for i in sorted((other, n)))
    before, after = {i.name: i for i in old.images}, {i.name: i for i in new.images}
    images = [{"name": name, "old": before.get(name), "new": after.get(name)}
              for name in sorted(before | after)
              if before.get(name) != after.get(name)]
    return {"doc": doc, "old": old, "new": new, "images": images,
            **_rows(designs.text(doc, old.n), designs.text(doc, new.n))}


# --- the requirements ----------------------------------------------------------------------


def _mentions(text: str) -> tuple[dict[str, str], dict[str, str]]:
    """(each requirement id of ``text`` with the line that names it, each with the heading it
    stands under). A line that starts with an id says what the requirement is, so it is taken
    before an earlier line that only refers to it. Comments are left out: no reader sees them."""
    said: dict[str, str] = {}
    where: dict[str, str] = {}
    first: dict[str, bool] = {}
    heading, fence = "", ""
    # A comment's line ends stay, so that no two lines become one.
    for line in _COMMENT.sub(lambda m: "\n" * m[0].count("\n"), text).split("\n"):
        mark = _FENCE.match(line)
        if mark and not fence:
            fence = mark[1][0] * 3
        elif mark and mark[1].startswith(fence):
            fence = ""
        elif not fence and (title := _HEADING.match(line)):
            heading = title[1]
        plain = re.sub(r"[*_`]{1,3}", "", line).strip().strip("|").strip()
        plain = re.sub(r"^(?:[-+]|\d+[.)]|#{1,6})\s+(?:\[[ xX]\]\s+)?", "", plain)
        for found in _REQUIREMENT.finditer(plain):
            rid, opens = found[0], found.start() == 0
            where.setdefault(rid, heading)
            if rid not in said or (opens and not first[rid]):
                rest = plain[found.end():].lstrip(" :.|-\u2013\u2014") if opens else plain
                said[rid] = rest if len(rest) <= MAX_SAID else rest[:MAX_SAID - 1] + "\u2026"
                first[rid] = opens
    return said, where


def requirements(prds: Prds, linked: dict | None, text: str, headings) -> dict:
    """Which requirements of the linked PRD the design names, which not, and which it names that
    the PRD does not have. The PRD's approved version counts, or its newest when none is."""
    _, where = _mentions(text)
    places = {h.text: h.id for h in reversed(headings)}
    named = [{"id": rid, "section": where[rid], "at": places.get(where[rid])}
             for rid in sorted(where)][:MAX_REQUIREMENTS]
    out = {"state": "none", "named": named, "rows": [], "extra": [], "met": 0}
    if linked is None:
        return out
    if linked["doc"] is None:
        return {**out, "state": "gone", "line": linked["line"]}
    prd = linked["doc"]
    n = prd.approved.version if prd.approved else prd.latest.n
    try:
        said, _ = _mentions(prds.text(prd, n))
    except PrdRefused as refused:
        return {**out, "state": "gone", "line": refused.line}
    rows = [{"id": rid, "said": said[rid], "met": rid in where, "section": where.get(rid, ""),
             "at": places.get(where.get(rid, ""))} for rid in sorted(said)]
    return {**out, "state": "read" if rows else "empty", "version": n,
            "approved": prd.approved is not None, "total": len(rows),
            "met": sum(r["met"] for r in rows), "rows": rows[:MAX_REQUIREMENTS],
            "extra": [m for m in named if m["id"] not in said]}


# --- the running project -------------------------------------------------------------------


def running(band: dict) -> dict:
    """What the exported project state says of the running project's design gate. The exporter
    sends the gates by name and result; it does not send the design's rules or their tests
    (.conductor/design.json), and the page says so."""
    if band.get("state") != "run":
        return {"state": "empty" if band.get("state") == "empty" else "unknown",
                "word": band.get("word", ""), "line": band.get("line", "")}
    return {"state": "run", "folder": band["run"]["folder"], "title": band["title"],
            "word": band["word"], "gates": [g for g in band["gates"]
                                            if "design" in g["name"].lower()]}


# --- the editor ----------------------------------------------------------------------------


def editor(prds: Prds, *, title: str, folder: str, note: str, base: int, text: str, prd: str,
           rid: str = "", doc: Design | None = None, source: int | None = None, kind: str = "",
           message: str = "", difference: dict | None = None) -> dict:
    """The editor with these values in its fields and ``text`` in the preview. ``base`` is the
    newest version that the writer has seen."""
    try:
        choices = [{"id": p.id, "title": p.title, "folder": p.folder} for p in prds.list()[0]]
    except StoreError:  # what was typed is shown again whatever the state of the PRDs
        choices = []
    if prd and prd not in {c["id"] for c in choices}:
        choices.append({"id": prd, "title": "A PRD that cannot be read", "folder": ""})
    return {"doc": doc, "rid": rid, "title_field": title, "folder": folder, "note": note,
            "base": base, "text": text, "source": source, "kind": kind, "message": message,
            "prd": prd, "choices": choices, "difference": difference, "limits": {
                "title": MAX_TITLE, "note": MAX_NOTE, "bytes": MAX_BYTES,
                "kib": MAX_BYTES // 1024, "lines": MAX_LINES},
            **reading(text.replace("\r\n", "\n"))}


def known(form: dict[str, str]) -> bool:
    """Whether the hidden fields and the choice are ones that a form of this page sends."""
    return (form["step"] in STEPS and bool(_BASE.fullmatch(form["base"]))
            and (form["prd"] == "" or bool(_ID.fullmatch(form["prd"])))
            and (form["base"] == "0" if form["id"] == "" else bool(_ID.fullmatch(form["id"]))))


def save(designs: Designs, prds: Prds, form: dict[str, str],
         by: str) -> tuple[Design | None, dict, str]:
    """Act on the editor's form: (the saved design, {}, "") or, for a preview or a refusal,
    (None, the editor's fields, the refusal's kind or ""). StoreError when it cannot be saved."""
    title, folder, prd, note, text = (form[k] for k in ("title", "folder", "prd", "note", "text"))
    rid, base = form["id"], int(form["base"])
    fields = {"title": title, "folder": folder, "note": note, "base": base, "text": text,
              "rid": rid, "prd": prd}
    doc = None
    try:
        doc = designs.get(rid) if rid else None
        if form["step"] == "preview":
            return None, editor(prds, **fields, doc=doc), ""
        # A link that is new must lead somewhere; one that broke later may stay.
        if prd and (doc is None or doc.prd != prd):
            try:
                prds.get(prd)
            except PrdRefused:
                raise PrdRefused("The chosen PRD cannot be read. Choose another one, or "
                                 "none.") from None
        if doc is None:
            return designs.create(title, folder, text, note, by, prd), {}, ""
        return designs.save(rid, base, title, folder, text, note, by, prd), {}, ""
    except PrdRefused as refused:
        fields.update(message=refused.line)
        if refused.kind == "absent":
            fields.update(rid="", base=0, message=f"{refused.line} Your text is still here: save "
                                                  "it as a new design.")
        if refused.kind == "conflict":
            try:
                doc = designs.get(rid)
                newest = doc.latest.n
                fields.update(base=newest, message=(
                    f"Version {newest} was saved while you were writing. Nothing of yours was "
                    f"saved, and your text is still here. Compare it with version {newest}, then "
                    "save it as the next version."), difference={
                        "old": doc.latest, **_rows(designs.text(doc, newest), clean(text))})
            except PrdRefused as also:
                fields.update(message=f"{refused.line} {also.line}")
        return None, editor(prds, **fields, doc=doc), refused.kind


def attach(designs: Designs, content_type: str, body: bytes, by: str, check) -> Design:
    """Act on the upload form. ``check`` gets its fields first and raises for a wrong token."""
    try:
        fields, files = pictures.upload(content_type, body)
    except ValueError:
        raise PrdRefused("The upload was not read. Choose at most "
                         f"{pictures.MAX_FILES} images and send them again.") from None
    if set(fields) != UPLOAD_FIELDS:
        raise PrdRefused("The upload was not read. Open the design again.")
    check(fields["csrf"])
    if not _ID.fullmatch(fields["id"]) or not _NUMBER.fullmatch(fields["base"]):
        raise PrdRefused("The upload was not read. Open the design again.")
    return designs.attach(fields["id"], int(fields["base"]), files, by)


def decide(designs: Designs, form: dict[str, str], by: str, record) -> Design:
    """Approve, withdraw or remove an image, as the forms of design_document.html ask."""
    if form["decision"] == "withdraw":
        return designs.withdraw(form["id"], form["sha"], record)
    if form["decision"] not in ("approve", "remove") or not _NUMBER.fullmatch(form["version"]):
        raise PrdRefused("That is not an approval, a withdrawal or a removal.")
    if form["decision"] == "remove":
        return designs.remove(form["id"], int(form["version"]), form["sha"], by)
    return designs.approve(form["id"], int(form["version"]), form["sha"], by, record)
