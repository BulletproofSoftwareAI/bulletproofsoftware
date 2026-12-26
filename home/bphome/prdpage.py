"""What the PRD page draws (docs/design/prd-tool.md): the list, a document, its editor, its exact
text and a comparison. prd.py keeps the documents; the routes, with the sign-in, the form checks
and the audit lines, are in app.py.

The text of a PRD is untrusted: it reaches a template only as text (autoescape), as the renderer's
own markup (markdown.py) or as a line of a comparison (markdown.text).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

import markupsafe

from . import markdown, prdsections
from .prd import (MAX_BYTES, MAX_LINES, MAX_NOTE, MAX_TITLE, Prd, PrdRefused, Prds, _folder,
                  _title, changes, clean)

# The editor's form. A text of MAX_BYTES grows when a browser sends it: each byte beyond ASCII
# becomes three and each line end six (CR LF, percent-encoded). The front door lets 1 MB through on
# this one path (the Caddyfile), every other form keeps 8 KB.
MAX_FORM = 900 * 1024
SAVE_FIELDS = frozenset({"csrf", "step", "id", "base", "title", "folder", "note", "text"})
APPROVE_FIELDS = frozenset({"csrf", "id", "version", "sha", "decision"})
STEPS = ("preview", "save")
# What can change without a new version, with its label.
NAMES = {"title": "Title", "folder": "Project folder"}
DECISIONS = ("approve", "withdraw", "delete", "archive", "restore")
# The most lines of a comparison that one page shows.
SHOWN_ROWS = 2000
NO_PAGE = "There is no such page of a PRD."
# The answer's status for each PrdRefused.kind.
STATUS = {"absent": 404, "damaged": 503, "conflict": 409, "changed": 409, "archived": 409}

_ID = re.compile(r"[0-9a-f]{32}")
_NUMBER = re.compile(r"[1-9][0-9]{0,2}")
_VIEWS = {None: "prd_document.html", "edit": "prd_editor.html", "source": "prd_source.html",
          "compare": "prd_compare.html", "remove": "prd_remove.html"}


@dataclass(frozen=True)
class Asked:
    """What an address asks for. ``template`` is the page's."""
    template: str
    id: str | None = None
    v: int | None = None
    new: str | None = None


def asked(pairs: Iterable[tuple[str, str]]) -> Asked:
    """The page that a query names; PrdRefused for any query that this app does not link to."""
    pairs = list(pairs)
    query = dict(pairs)
    if len(query) != len(pairs) or not set(query) <= {"new", "id", "view", "v"}:
        raise PrdRefused(NO_PAGE, "absent")
    if not query:
        return Asked("prd.html")
    if set(query) == {"new"} and query["new"] in ("template", "import"):
        return Asked("prd_editor.html", new=query["new"])
    if not _ID.fullmatch(query.get("id", "")) or "new" in query \
            or query.get("view") not in _VIEWS or not _NUMBER.fullmatch(query.get("v", "1")):
        raise PrdRefused(NO_PAGE, "absent")
    return Asked(_VIEWS[query.get("view")], query["id"], int(query["v"]) if "v" in query else None)


def address(doc: Prd) -> str:
    """Where a form of this page leads: a constant and the id of a stored document."""
    return f"/prd?id={doc.id}"


def view(prds: Prds, want: Asked, by: str) -> dict:
    """The fields of ``want``'s template, for the admin ``by``."""
    if want.template == "prd.html":
        docs, damaged = prds.list()
        return {"docs": docs, "damaged": damaged, "archived": prds.list(archived=True)[0]}
    if want.new is not None:
        return editor(title="", folder="", note="", base=0, kind=want.new,
                      text=prdsections.TEMPLATE if want.new == "template" else "")
    doc = prds.get(want.id)
    if doc.archived is not None and want.template in ("prd_editor.html", "prd_remove.html"):
        raise PrdRefused("This PRD is archived. Restore it first.", "archived")
    if want.template == "prd_remove.html":
        return {"doc": doc}
    try:
        return _document(prds, doc, want, by)
    except PrdRefused as refused:
        if refused.kind == "damaged":
            whole = _whole(prds, doc)
            refused.fields = {"doc": doc, "line": refused.line, "whole": whole, "unfit":
                              _stands(doc) and doc.approved.version not in whole}
        raise


def _stands(doc: Prd) -> bool:
    return doc.approved is not None and doc.archived is None


def _unfit(prds: Prds, doc: Prd) -> bool:
    """Whether the approved version is damaged, a design's images included. The workspace may still
    have the copy that was handed over, which bp-prd and bp-design accept."""
    try:
        if _stands(doc):
            prds._whole(doc, doc.approved.version)
    except PrdRefused:
        return True
    return False


def _whole(prds: Prds, doc: Prd) -> list[int]:
    """The versions of ``doc`` that can be read, the newest first."""
    found = []
    for version in reversed(doc.versions):
        try:
            prds.text(doc, version.n)
        except PrdRefused:
            continue
        found.append(version.n)
    return found


def _document(prds: Prds, doc: Prd, want: Asked, by: str) -> dict:
    n = want.v if want.v is not None else doc.latest.n
    if want.template == "prd_compare.html":
        return _comparison(prds, doc, n)
    text = prds.text(doc, n)
    if want.template == "prd_editor.html":
        return editor(title=doc.title, folder=doc.folder, note="", base=doc.latest.n, text=text,
                      rid=doc.id, doc=doc, source=n, was=(doc.title, doc.folder))
    version = doc.versions[n - 1]
    if want.template == "prd_source.html":
        return {"doc": doc, "version": version, "text": markupsafe.Markup(markdown.text(text))}
    return {"doc": doc, "version": version, "by": by, "handed": prds.handed(doc),
            "unfit": _unfit(prds, doc),
            "commands": commands(doc), **reading(text)}


def refused_for(found: Iterable) -> list:
    """The sections of prdsections.check() without which the Conductor refuses a PRD. It asks for
    the intent, or derives it."""
    return [s for s in found if s.blank and not s.intent]


def reading(text: str) -> dict:
    """``text`` rendered, and what someone should know before relying on it."""
    shown = markdown.render(text)
    places = {h.text: h.id for h in reversed(shown.headings)}
    found = prdsections.check(text)
    # A section whose words are all in its parts is not done before they are.
    unfilled = tuple(s.number for s in found if s.state == "open")
    sections = [{"label": s.label, "open": s.open,
                 "state": "open" if s.state == "written" and any(
                     n.startswith(f"{s.number}.") for n in unfilled) else s.state,
                 "at": places.get(s.label) or places.get(s.title)} for s in found]
    return {"html": shown.html, "sections": sections, "hidden": markdown.hidden(text),
            "written": sum(s["state"] == "written" for s in sections),
            "lacking": refused_for(found),
            "no_intent": any(s.blank and s.intent for s in found),
            "to_fill": [s for s in sections if s["open"]]}


def commands(doc: Prd) -> dict | None:
    """What to paste to build from the approved version. Only an id, a hash and two names of
    fixed shapes are in it (prd.py checks them), never a PRD's own words."""
    if doc.approved is None or doc.archived is not None:
        return None
    path, folder = f"docs/prd/{doc.name}.md", f"/work/{doc.folder}"
    return {"path": path, "folder": folder,
            "place": f"mkdir -p {folder} && cd {folder} && bp-prd place {doc.id} "
                     f"{doc.approved.sha256}",
            "start": f"/conductor-dev:conduct new --prd {path} --expect-sha256 "
                     f"{doc.approved.sha256}",
            "check": f"cd {folder} && bp-prd check {doc.id} {doc.approved.sha256} {path}"}


def _rows(old: str, new: str) -> dict:
    groups, total, room = [], 0, SHOWN_ROWS
    for group in changes(old, new):
        total += len(group)
        if room > 0:
            groups.append([{"kind": row.kind, "old": row.old, "new": row.new,
                            "text": markupsafe.Markup(markdown.text(row.text))}
                           for row in group[:room]])
            room -= len(group)
    return {"groups": groups, "rows": total, "shown": min(total, SHOWN_ROWS)}


def _comparison(prds: Prds, doc: Prd, n: int) -> dict:
    """Version ``n`` beside the approved one, or beside the version before it."""
    if not 1 <= n <= len(doc.versions):
        raise PrdRefused("There is no such version.", "absent")
    other = doc.approved.version if doc.approved and doc.approved.version != n else n - 1
    if other < 1:
        raise PrdRefused("Version 1 is the first one, so there is nothing to compare it with.",
                         "absent")
    old, new = sorted((other, n))
    return {"doc": doc, "old": doc.versions[old - 1], "new": doc.versions[new - 1],
            **_rows(prds.text(doc, old), prds.text(doc, new))}


# --- the editor ----------------------------------------------------------------------------


def editor(*, title: str, folder: str, note: str, base: int, text: str, rid: str = "",
           doc: Prd | None = None, source: int | None = None, kind: str = "",
           message: str = "", difference: dict | None = None,
           was: tuple[str, str] | None = None, moved: tuple = ()) -> dict:
    """The editor with these values in its fields and ``text`` in the preview. ``base`` is the
    newest version that the writer has seen, ``was`` the title and the folder that belonged to
    the document then. The form carries the three in one field, ``began``."""
    return {"doc": doc, "rid": rid, "title_field": title, "folder": folder, "note": note, "base": base,
            "began": f"{base} {was[1]} {was[0]}" if was else str(base), "moved": moved,
            "text": text, "source": source, "kind": kind, "message": message,
            "difference": difference, "limits": {
                "title": MAX_TITLE, "note": MAX_NOTE, "bytes": MAX_BYTES,
                "kib": MAX_BYTES // 1024, "lines": MAX_LINES},
            **reading(text.replace("\r\n", "\n"))}


def began(form: dict[str, str]) -> tuple[int, tuple[str, str] | None]:
    """(the version, (the title, the folder)) that a form of this page was opened with; (0, None)
    for a new PRD. Its field reads "<version> <folder> <title>"; a folder has no space."""
    base, _, rest = form["base"].partition(" ")
    folder, _, title = rest.partition(" ")
    return int(base), (title, folder) if rest else None


def known(form: dict[str, str]) -> bool:
    """Whether the hidden fields are ones that a form of this page sends."""
    if form["step"] not in STEPS:
        return False
    if form["id"] == "":
        return form["base"] == "0"
    base, _, rest = form["base"].partition(" ")
    folder, _, title = rest.partition(" ")
    try:
        return bool(_ID.fullmatch(form["id"]) and _NUMBER.fullmatch(base)
                    and _folder(folder) == folder and _title(title) == title)
    except PrdRefused:
        return False


def save(prds: Prds, form: dict[str, str], by: str, names: dict[str, str] = NAMES, draw=editor,
         start=began, check=lambda doc: None) -> tuple[Prd | None, dict, str]:
    """Act on the editor's form: (the saved document, {}, "") or, for a preview or a refusal,
    (None, the editor's fields, the refusal's kind or ""). StoreError when it cannot be saved.
    The Design page passes its own fields, editor and check (designpage.save)."""
    typed = {name: form[name] for name in (*names, "note", "text")}
    rid, (base, was) = form["id"], start(form)
    fields = {**typed, "base": base, "rid": rid, "was": was}
    doc = None
    try:
        doc = prds.get(rid) if rid else None
        if form["step"] == "preview":
            return None, draw(**fields, doc=doc), ""
        check(doc)
        if doc is None:
            return prds.create(**typed, by=by), {}, ""
        return prds.save(rid, base, **typed, by=by, was=was), {}, ""
    except PrdRefused as refused:
        fields.update(message=refused.line)
        if refused.kind == "absent":
            fields.update(rid="", base=0, was=None, message=f"{refused.line} Your text is still "
                          f"here: save it as a new {prds.word}.")
            doc = None
        if refused.kind == "conflict":
            try:
                doc = prds.get(rid)
                now = tuple(getattr(doc, name) for name in names)
                # The next save is meant, whether the newest text can be shown or not. A field
                # that the writer left alone follows the document.
                fields.update(base=doc.latest.n, was=now, moved=tuple(
                    (label, new, old) for label, new, old
                    in zip(names.values(), now, was) if new != old))
                fields.update({name: new for name, new, old in zip(names, now, was)
                               if typed[name] == old})
                fields.update(difference={
                    "old": doc.latest, **_rows(prds.text(doc, doc.latest.n), clean(form["text"]))})
            except PrdRefused as also:
                fields.update(message=f"{refused.line} {also.line}")
        return None, draw(**fields, doc=doc), refused.kind


def decide(prds: Prds, form: dict[str, str], by: str, record) -> Prd:
    """Do what a form of prd_document.html or prd_remove.html asks: one of DECISIONS. The
    question before a deletion or an archiving names the version as "<version> <folder> <title>"."""
    number, _, rest = form["version"].partition(" ")
    folder, _, title = rest.partition(" ")
    asked_first = form["decision"] in ("delete", "archive")
    if form["decision"] not in DECISIONS or not _NUMBER.fullmatch(number) \
            or (not title if asked_first else number != form["version"]):
        raise PrdRefused(f"That is not a decision about a {prds.word}.")
    rid, n, sha = form["id"], int(number), form["sha"]
    if form["decision"] == "approve":
        return prds.approve(rid, n, sha, by, record)
    if asked_first:
        remove = prds.delete if form["decision"] == "delete" else prds.archive
        return remove(rid, n, sha, record, was=(title, folder))
    return (prds.withdraw if form["decision"] == "withdraw" else prds.restore)(rid, n, sha, record)
