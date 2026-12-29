"""What the Design page draws (docs/design/design-tool.md): the list, a design with its images and
the requirements it answers, its editor, its exact text and a comparison. design.py keeps the
designs; the routes, with the sign-in, the form checks and the audit lines, are in app.py.

As on the PRD page (prdpage.py), a text is untrusted and reaches a template only as text, as the
renderer's own markup or as a line of a comparison.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import partial
from pathlib import Path

import markupsafe

from . import markdown, pictures, prdpage, prdsections
from .design import MAX_IMAGES, MAX_TOTAL, Design, Designs, Version
from .prd import MAX_BYTES, MAX_LINES, MAX_NOTE, MAX_TITLE, PrdRefused, Prds, _folder, _title
from .prdpage import (_ID, _NUMBER, MAX_FORM, STATUS, STEPS, Asked, _rows,  # noqa: F401
                      _unfit, _whole)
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

NAMES = {**prdpage.NAMES, "prd": "PRD"}
_SHA = re.compile(r"[0-9a-f]{64}")
_VIEWS = {None: "design_document.html", "edit": "design_editor.html",
          "source": "design_source.html", "compare": "design_compare.html",
          "remove": "design_remove.html"}

# A requirement's id as the PRD template writes it (FR-001, NFR-S001) or the Conductor's agents do
# (REQ-001, INT-001, AC-1), also with parts or a letter (FR-1.1, FR-001a). The Conductor's PRD
# check has no rule for ids, so this one is the page's own. Each id is counted as it is written: a
# range such as "FR-001 to FR-004" names two. A word that is only like an id is never cut to one
# that counts; the page lists it as not counted, and so it does "FR-001\u2013004", which names one.
_KINDS = "AC|BR|FR|INT|NFR|REQ|SEC|UR|US"
_REQUIREMENT = re.compile(rf"(?:{_KINDS})-[A-Z]{{0,3}}[0-9]{{1,4}}(?:\.[0-9]{{1,4}}){{0,4}}[A-Za-z]?")
# Characters that nobody sees, such as a soft hyphen or a zero-width space. An id with one inside
# is not the id that it looks like.
_UNSEEN = "\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff"
_HIDDEN = re.compile(f"[{_UNSEEN}]")
# A word, or a kind and a number without a plain hyphen between them ("FR 001", "FR:001").
_GAP = rf"(?:[^\S\n]|[{_UNSEEN}])"
_WORD = re.compile(rf"(?<![\w.-])(?P<apart>[{_UNSEEN}]*+(?:{_KINDS}){_GAP}{{0,2}}"
                   rf"(?:[:#\u2012-\u2015\u2212]|-(?={_GAP})|{_GAP}-?){_GAP}{{0,2}}"
                   rf"[A-Z]{{0,3}}[0-9][\w.{_UNSEEN}-]*)|[\w.{_UNSEEN}-]+")
_TRIMMED = ".-_" + "".join(c for c in map(chr, range(0x10000)) if _HIDDEN.match(c))
# The rest of a range or a list whose ids are not written out: "FR-001\u2013004", "FR-001, 002".
_REST = re.compile(r" ?(?:[\u2012-\u2015\u2212\u2026~/,&+-]|\.{2,3}|(?<= )(?:to|and|or)(?= ))"
                   r" ?(?P<to>[0-9]{1,4})(?!\w|[.,-][0-9])")
_ALIKE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z][A-Z0-9]*[-_][\w.-]*[0-9]"
                    rf"|(?i:{_KINDS})[-_][\w.-]*[0-9]|(?:{_KINDS})S?\.?[0-9])")
_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.+)$")
_CODE_OR_COMMENT = re.compile(r"`[^`]+`|<!--")
_MARKS = re.compile(r"[*`]{1,3}|(?<![A-Za-z0-9])_{1,3}|_{1,3}(?![A-Za-z0-9])")
_HYPHENS = str.maketrans("\u2010\u2011", "--")
# What an editor or a converter makes of an id's hyphen: a backslash before it, or a dash or a
# minus sign in its place. "FR-001\u2013FR-004" stays two ids.
_ESCAPE = re.compile(r"\\(?=[-_.])")
_DASH = re.compile(rf"(?<![A-Za-z0-9])((?i:{_KINDS})(?=[\u2012-\u2015\u2212])|[A-Z]+(?=[\u2012\u2013\u2212]))"
                   rf".(?=[{_UNSEEN}]{{0,2}}[A-Z]{{0,3}}[0-9])")
MAX_REQUIREMENTS = 500
MAX_WORD = 80            # what is looked at of one word, and shown of one that is not counted
MAX_UNCOUNTED = 20       # so many of those are named, the rest as a number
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
        titles = {p.id: p.title for kind in (False, True) for p in prds.list(kind)[0]}
        return {"docs": docs, "damaged": damaged, "titles": titles,
                "archived": designs.list(archived=True)[0]}
    if want.new is not None:
        linked = prds.get(prd) if prd else None
        return editor(prds, title=linked.title if linked else "",
                      folder=linked.folder if linked else "", note="", base=0, kind=want.new,
                      prd=prd, text=TEMPLATE if want.new == "template" else "")
    doc = designs.get(want.id)
    if doc.archived is not None and want.template in ("design_editor.html", "design_remove.html"):
        raise PrdRefused("This design is archived. Restore it first.", "archived")
    if want.template == "design_remove.html":
        return {"doc": doc}
    try:
        return _document(designs, prds, doc, want, by)
    except PrdRefused as refused:
        if refused.kind == "damaged":
            refused.fields = {"doc": doc, "line": refused.line, "whole": _whole(designs, doc),
                              "unfit": _unfit(designs, doc)}
        raise


def _document(designs: Designs, prds: Prds, doc: Design, want: Asked, by: str) -> dict:
    n = want.v if want.v is not None else doc.latest.n
    if want.template == "design_compare.html":
        return _comparison(designs, doc, n)
    text = designs.text(doc, n)
    if want.template == "design_editor.html":
        return editor(prds, title=doc.title, folder=doc.folder, note="", base=doc.latest.n,
                      text=text, rid=doc.id, doc=doc, source=n, prd=doc.prd,
                      was=(doc.title, doc.folder, doc.prd))
    version = doc.versions[n - 1]
    if want.template == "design_source.html":
        return {"doc": doc, "version": version, "text": markupsafe.Markup(markdown.text(text))}
    read = reading(text)
    linked = link(prds, doc.prd)
    return {"doc": doc, "version": version, "by": by, "handed": designs.handed(doc),
            "unfit": _unfit(designs, doc), "damaged": _damaged(designs, doc, version),
            "newest": version.n == doc.latest.n and doc.archived is None, "linked": linked,
            "commands": commands(doc, linked), "prd_lacking": _prd_lacking(prds, linked),
            "requirements": requirements(
                prds, linked, text, read["headings"]),
            "limits": {"images": MAX_IMAGES, "mib": pictures.MAX_BYTES // 1024 ** 2,
                       "total": MAX_TOTAL // 1024 ** 2}, **read}


def _damaged(designs: Designs, doc: Design, version: Version) -> set[str]:
    """The SHA-256 of each image of ``version`` that is not stored as it was saved."""
    found = set()
    for image in version.images:
        try:
            designs.image(doc, image.sha256)
        except PrdRefused:
            found.add(image.sha256)
    return found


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


def linked_to(designs: Designs, rid: str) -> dict:
    """The designs made for the PRD ``rid``, for its page, the archived ones last, and how many
    records cannot be read: any of those may be for this PRD too."""
    docs, damaged = designs.list()
    return {"docs": [d for d in docs + designs.list(archived=True)[0] if d.prd == rid],
            "damaged": damaged, "unread": False}


def _prd_lacking(prds: Prds, linked: dict | None) -> int:
    """How many sections the approved version of the linked PRD lacks for the Conductor, as the
    PRD page counts them. 0 also when there is no such version or it cannot be read."""
    prd = linked["doc"] if linked else None
    if prd is None or prd.approved is None:
        return 0
    try:
        text = prds.text(prd, prd.approved.version)
    except PrdRefused:
        return 0
    return len(prdpage.refused_for(prdsections.check(text)))


def commands(doc: Design, linked: dict | None) -> dict | None:
    """What to paste to build with the approved design. Ids, a hash and names of fixed shapes
    only (design.py checks them), never a design's own words."""
    if doc.approved is None or doc.archived is not None:
        return None
    path, folder = f"docs/design/{doc.name}.md", f"/work/{doc.folder}"
    prd = linked["doc"] if linked else None
    ready = prd is not None and prd.approved is not None and prd.archived is None \
        and prd.folder == doc.folder
    images = doc.versions[doc.approved.version - 1].images
    # The Conductor reads its options only before the description, all on one line. Its hash of a
    # design is manifest()'s, the approved one: the SHA-256 of the text alone would be refused.
    start = f"--prd docs/prd/{prd.name}.md --expect-sha256 {prd.approved.sha256} " if ready else ""
    start += f"--design {path} --expect-design-sha256 {doc.approved.sha256}"
    start += "" if ready else " <what to build>"
    if images:
        start += f"{'' if ready else '.'} The design's images are in docs/design/{doc.name}/"
    return {"path": path, "folder": folder, "prd": prd.name if ready else "",
            "images": f"docs/design/{doc.name}/" if images else "",
            "place": f"mkdir -p {folder} && cd {folder} && bp-design place {doc.id} "
                     f"{doc.approved.sha256}",
            "place_prd": f"cd {folder} && bp-prd place {prd.id} {prd.approved.sha256}"
                         if ready else "",
            "start": f"/conductor-dev:conduct new {start}",
            "check": f"cd {folder} && bp-design check {doc.id} "
                     f"{doc.approved.sha256} {path}"}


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


def _uncommented(line: str) -> str:
    """``line`` without the comments that open and close on it. In code, or never closed, a
    "<!--" is text (markdown.inline)."""
    out, at, last = [], 0, line.rfind("-->")
    while (found := _CODE_OR_COMMENT.search(line, at)) and last >= 0:
        end = found.end()
        if found[0] == "<!--":
            close = line.find("-->", end) if last >= end else -1
            if close < 0:
                break
            out.append(line[at:found.start()])
            end = close + 3
        else:
            out.append(line[at:end])
        at = end
    return "".join(out) + line[at:]


def _visible(lines: list[str], depth: int = 0) -> Iterable[tuple[str, bool]]:
    """Each of ``lines`` that the page shows as the document's own, as markdown.py reads it, and
    whether it is code. What it shows as a hidden comment is left out, and so are the marks of a
    quote: what stands in one is read like the rest."""
    i, size, item = 0, len(lines), False
    closes = max((j for j, line in enumerate(lines) if "-->" in line), default=-1)
    while i < size:
        line = lines[i]
        fence = markdown._FENCE.match(line)
        i += 1
        if item and line.strip() and line[0] in " \t" and not fence:
            yield _uncommented(line), False     # it goes on with the list, whatever it starts with
            continue
        item = False
        if fence:
            yield line, True
            while i < size:
                line, end = lines[i], lines[i].strip()
                i += 1
                yield line, True
                if end and not end.strip(fence[1][0]) and len(end) >= len(fence[1]):
                    break
        elif line.lstrip().startswith("<!--") and "-->" not in line and closes >= i:
            while "-->" not in lines[i]:
                i += 1
            yield _uncommented(lines[i].partition("-->")[2]), False
            i += 1
        elif line.lstrip().startswith(">") and depth < markdown.MAX_DEPTH:
            body, i = [], i - 1
            while i < size and lines[i].lstrip().startswith(">"):
                body.append(lines[i].lstrip()[1:].removeprefix(" "))
                i += 1
            yield from _visible(body, depth + 1)
        else:
            item = bool(markdown._ITEM.match(line)) and not markdown._RULE.match(line)
            yield _uncommented(line), False


def _mentions(text: str) -> tuple[dict[str, str], dict[str, str], dict[str, None]]:
    """(each requirement id of ``text`` with the line that names it, each with the heading it
    stands under, the words that are like an id and do not count). A line that starts with an id
    says what the requirement is, so it is taken before an earlier line that only refers to it."""
    said: dict[str, str] = {}
    where: dict[str, str] = {}
    first: dict[str, bool] = {}
    other: dict[str, None] = {}
    heading = ""
    for line, code in _visible(text.split("\n")):
        if not code and (title := _HEADING.match(line)):
            # Cut after the match: a pattern for the end tries again at each space of a long line.
            heading = title[1].rstrip(" \t#") or title[1][:1]
        plain = _MARKS.sub("", _ESCAPE.sub("", line)).translate(_HYPHENS)
        plain = _DASH.sub(r"\1-", plain).strip().strip("|").strip()
        plain = re.sub(r"^(?:[-+]|\d+[.)]|#{1,6})\s+(?:\[[ xX]\]\s+)?", "", plain)
        for found in _WORD.finditer(plain):
            word = found[0].lstrip(_TRIMMED)
            start = found.end() - len(word)
            word = word.rstrip(_TRIMMED)
            if len(word) > MAX_WORD or not _REQUIREMENT.fullmatch(word):
                seen = word[:MAX_WORD]
                if found["apart"] or _ALIKE.search(seen) or _ALIKE.search(_HIDDEN.sub("", seen)):
                    word = _HIDDEN.sub(lambda c: f"(U+{ord(c[0]):04X})", word[:MAX_WORD + 1])
                    other[word if len(word) <= MAX_WORD else word[:MAX_WORD - 1] + "\u2026"] = None
                continue
            rest = _REST.match(plain, start + len(word))
            # Beside a space it may be prose ("FR-001 \u2013 3 retries"), unless it is as long.
            if rest and (" " not in rest[0] or word[-len(rest["to"]):].isdigit()
                         and not word[-len(rest["to"]) - 1].isdigit()):
                other[plain[start:rest.end()]] = None
            rid, opens = word, start == 0
            where.setdefault(rid, heading)
            if rid not in said or (opens and not first[rid]):
                rest = plain[start + len(rid):].lstrip(" :.|-\u2013\u2014") if opens else plain
                said[rid] = rest if len(rest) <= MAX_SAID else rest[:MAX_SAID - 1] + "\u2026"
                first[rid] = opens
    return said, where, other


def _uncounted(other: dict[str, None]) -> dict:
    return {"words": list(other)[:MAX_UNCOUNTED], "more": max(len(other) - MAX_UNCOUNTED, 0)}


def requirements(prds: Prds, linked: dict | None, text: str, headings) -> dict:
    """Which requirements of the linked PRD the design names, which not, and which it names that
    the PRD does not have. The PRD's approved version counts, or its newest when none is."""
    _, where, other = _mentions(text)
    places = {h.text: h.id for h in reversed(headings)}
    named = [{"id": rid, "section": where[rid], "at": places.get(where[rid])}
             for rid in sorted(where)]
    out = {"state": "none", "named": named[:MAX_REQUIREMENTS], "rows": [], "extra": [], "met": 0,
           "named_total": len(named), "extra_total": 0,
           "uncounted": {"this design": _uncounted(other)}}
    if linked is None:
        return out
    if linked["doc"] is None:
        return {**out, "state": "gone", "line": linked["line"]}
    prd = linked["doc"]
    n = prd.approved.version if prd.approved else prd.latest.n
    try:
        said, _, others = _mentions(prds.text(prd, n))
    except PrdRefused as refused:
        return {**out, "state": "gone", "line": refused.line}
    rows = [{"id": rid, "said": said[rid], "met": rid in where, "section": where.get(rid, ""),
             "at": places.get(where.get(rid, ""))} for rid in sorted(said)]
    extra = [m for m in named if m["id"] not in said]
    return {**out, "state": "read" if rows else "empty", "version": n,
            "approved": prd.approved is not None, "total": len(rows),
            "uncounted": {"the PRD": _uncounted(others), **out["uncounted"]},
            "met": sum(r["met"] for r in rows), "rows": rows[:MAX_REQUIREMENTS],
            "extra": extra[:MAX_REQUIREMENTS], "extra_total": len(extra)}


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
           message: str = "", difference: dict | None = None,
           was: tuple[str, ...] | None = None, moved: tuple = ()) -> dict:
    """prdpage.editor for a design, with the PRDs it can be linked to."""
    try:
        docs, damaged = prds.list()
        choices = [{"id": p.id, "title": p.title, "folder": p.folder} for p in docs]
        # An archived PRD is offered only where a design has it already.
        choices += [{"id": p.id, "title": f"{p.title}, archived", "folder": p.folder}
                    for p in prds.list(archived=True)[0]
                    if p.id == prd or (doc is not None and p.id == doc.prd)]
    except StoreError:  # what was typed is shown again whatever the state of the PRDs
        choices, damaged = [], None
    if prd and prd not in {c["id"] for c in choices}:
        choices.append({"id": prd, "title": "A PRD that cannot be read", "folder": ""})
    titles = {"": "none", **{c["id"]: c["title"] for c in choices}}
    moved = tuple((label, *(titles.get(value, "a PRD that is not in the list")
                            if label == NAMES["prd"] else value for value in values))
                  for label, *values in moved)
    return {"doc": doc, "rid": rid, "title_field": title, "folder": folder, "note": note,
            "base": base, "moved": moved,
            "began": f"{base} {was[1]} {was[2] or '-'} {was[0]}" if was else str(base),
            "text": text, "source": source, "kind": kind, "message": message,
            "prd": prd, "choices": choices, "unlisted": damaged, "difference": difference, "limits": {
                "title": MAX_TITLE, "note": MAX_NOTE, "bytes": MAX_BYTES,
                "kib": MAX_BYTES // 1024, "lines": MAX_LINES},
            **reading(text.replace("\r\n", "\n"))}


def began(form: dict[str, str]) -> tuple[int, tuple[str, ...] | None]:
    """prdpage.began for a design: "<version> <folder> <the PRD's id, or -> <title>"."""
    base, _, rest = form["base"].partition(" ")
    folder, _, rest = rest.partition(" ")
    prd, _, title = rest.partition(" ")
    return int(base), (title, folder, "" if prd == "-" else prd) if rest else None


def known(form: dict[str, str]) -> bool:
    """Whether the hidden fields and the choice are ones that a form of this page sends."""
    if form["step"] not in STEPS or not (form["prd"] == "" or _ID.fullmatch(form["prd"])):
        return False
    if form["id"] == "":
        return form["base"] == "0"
    base, _, rest = form["base"].partition(" ")
    folder, _, rest = rest.partition(" ")
    prd, _, title = rest.partition(" ")
    try:
        return bool(_ID.fullmatch(form["id"]) and _NUMBER.fullmatch(base)
                    and _folder(folder) == folder and (prd == "-" or _ID.fullmatch(prd))
                    and _title(title) == title)
    except PrdRefused:
        return False


def save(designs: Designs, prds: Prds, form: dict[str, str],
         by: str) -> tuple[Design | None, dict, str]:
    """prdpage.save for a design."""
    prd = form["prd"]

    def check(doc: Design | None) -> None:
        # A link that is new must lead somewhere; one that broke later may stay.
        if prd and (doc is None or doc.prd != prd):
            try:
                prds.get(prd)
            except PrdRefused:
                raise PrdRefused("The chosen PRD cannot be read. Choose another one, or "
                                 "none.") from None

    return prdpage.save(designs, form, by, NAMES, partial(editor, prds), began, check)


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
    try:
        return designs.attach(fields["id"], int(fields["base"]), files, by)
    except PrdRefused as refused:
        refused.id = fields["id"]  # the message links back to this design
        raise


def decide(designs: Designs, form: dict[str, str], by: str, record) -> Design:
    """Do what a form of design_document.html or design_remove.html asks: remove an image, or one
    of prdpage.DECISIONS."""
    if form["decision"] == "remove" and _NUMBER.fullmatch(form["version"]):
        return designs.remove(form["id"], int(form["version"]), form["sha"], by)
    return prdpage.decide(designs, form, by, record)
