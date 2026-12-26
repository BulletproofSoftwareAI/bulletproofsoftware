"""PRDs, product requirements documents (docs/design/prd-tool.md): the versions this app keeps,
the approval, and the approved text handed to the workspace.

    /data/bphome/prd/<id>.json      one document's record: its title, the project's folder, every
                                    version with its SHA-256, and the approval
    /data/bphome/prd/<id>.v0001.md  a version's text, never changed afterwards
    /data/approvals/decisions/prd-<id>.json
                                    the approved version for the workspace, which mounts that
                                    directory read-only: bp-prd (images/workspace) checks it and
                                    places it in the project

A document that was never approved can be deleted. One that was is archived instead: its record
and its texts stay, it leaves the list and the workspace, and it can be restored.

The record is the truth here. The workspace's file is made from it after an approval, after a
withdrawal and at every start (sync), so a lost or stray one is put right. A version is used only
while it has the SHA-256 that its record names. The page is prdpage.py.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .markdown import invisible, name_of
from .store import Store, StoreError

DIRECTORY = "prd"
SCHEMA = "bp-prd/1"
HANDED_SCHEMA = "bp-prd-approved/1"
# 0640: the workspace reads it through this app's group, as it reads a decision
# (approvals.DECISION_MODE).
HANDED_MODE = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
MAX_BYTES = 256 * 1024
MAX_LINES = 10_000
MAX_VERSIONS = 200
MAX_DOCUMENTS = 100     # the archived ones not counted
MAX_RECORD = 256 * 1024
MAX_TITLE = 120
MAX_NOTE = 200
# The most changed lines that a comparison follows one by one. Beyond it the changed middle is
# shown whole, the old lines and then the new ones.
MAX_CHANGED = 1000
CONTEXT = 3

_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_BY = re.compile(r"[A-Za-z0-9_-]{22}")
_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class PrdRefused(Exception):
    """Nothing was changed. ``line`` says why, for the page; ``kind`` is "malformed", "absent",
    "damaged", "conflict" (a newer version, title or folder exists), "unchanged", "full",
    "archived" or "changed" (not the version that was shown). ``fields`` are those of the page
    that names the versions left, for a damaged version (prdpage.view). ``id`` is the document's,
    where only the refusing function knows it (designpage.attach)."""

    fields: dict | None = None
    id: str = ""

    def __init__(self, line: str, kind: str = "malformed"):
        super().__init__(line)
        self.line, self.kind = line, kind


@dataclass(frozen=True)
class Version:
    n: int
    sha256: str
    size: int
    saved: str
    by: str
    note: str


@dataclass(frozen=True)
class Approval:
    version: int
    sha256: str
    at: str
    by: str


@dataclass(frozen=True)
class Prd:
    id: str
    title: str
    folder: str
    name: str      # the file's name in the project, without .md; it never changes
    created: str
    versions: tuple[Version, ...]
    approved: Approval | None
    was_approved: bool = field(default=False, kw_only=True)   # once, even if withdrawn since
    archived: str | None = field(default=None, kw_only=True)  # when

    @property
    def latest(self) -> Version:
        return self.versions[-1]

    @property
    def state(self) -> str:
        """ "draft", "approved" (the newest version is) or "changed" (an older one is)."""
        if self.approved is None:
            return "draft"
        return "approved" if self.approved.version == self.latest.n else "changed"


# --- what is taken -------------------------------------------------------------------------


def clean(text: str) -> str:
    """``text`` as it is stored: LF line ends, no byte-order mark, one line end at the end."""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise PrdRefused("The document is empty. Write something first.")
    text = text.rstrip("\n") + "\n"
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise PrdRefused("The document is not valid UTF-8 text.") from None
    if size > MAX_BYTES:
        raise PrdRefused(f"The document is larger than {MAX_BYTES // 1024} KiB. Move large parts "
                         "into files of the project and name them here.")
    if text.count("\n") > MAX_LINES:
        raise PrdRefused(f"The document has more than {MAX_LINES:,} lines.")
    found = _CONTROL.search(text)
    if found:
        line = text.count("\n", 0, found.start()) + 1
        raise PrdRefused(f"Line {line} has a control character ({name_of(found[0])}). Remove it "
                         "and save again.")
    return text


def _line(value: str, what: str, limit: int, empty: bool = False) -> str:
    value = value.strip()
    if not value and not empty:
        raise PrdRefused(f"Enter {what}.")
    if len(value) > limit:
        raise PrdRefused(f"Shorten {what} to {limit} characters.")
    if any(invisible(c) or c in "\n\t" for c in value):
        raise PrdRefused(f"Use plain characters only for {what}.")
    return value


def _title(value: str) -> str:
    return _line(value, "a title", MAX_TITLE)


def _note(value: str) -> str:
    return _line(value, "the note", MAX_NOTE, empty=True)


def _folder(value: str) -> str:
    if not _FOLDER.fullmatch(value.strip()):
        raise PrdRefused("Enter the project's folder: its name in /work, with letters, digits, "
                         "dots, dashes and underscores only.")
    return value.strip()


def _slug(title: str, or_else: str = "prd") -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:56].strip("-") or or_else


# --- the documents -------------------------------------------------------------------------


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a field twice")
    return out


def _history(doc: dict, versions: tuple, approved: Approval | None) -> dict:
    """The approval's part of the record ``doc``, checked: was_approved and archived."""
    if approved is not None and (
            type(approved.version) is not int or not 1 <= approved.version <= len(versions)
            or versions[approved.version - 1].sha256 != approved.sha256
            or not _AT.fullmatch(approved.at) or not _BY.fullmatch(approved.by)):
        raise ValueError("the approval")
    once, archived = doc["was_approved"], doc["archived"]
    if type(once) is not bool or (approved is not None and not once) \
            or (archived is not None and not (once and _AT.fullmatch(archived))):
        raise ValueError("the approval's history")
    return {"was_approved": once, "archived": archived}


def _parse(rid: str, data: bytes) -> Prd:
    """The record in ``data``; an exception unless every field has its fixed shape."""
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    if set(doc) != {"schema", "id", "title", "folder", "name", "created", "versions", "approved",
                    "was_approved", "archived"} \
            or doc["schema"] != SCHEMA or doc["id"] != rid:
        raise ValueError("not a record of this document")
    versions = tuple(Version(**v) for v in doc["versions"])
    approved = None if doc["approved"] is None else Approval(**doc["approved"])
    if not versions or not _AT.fullmatch(doc["created"]) or not _NAME.fullmatch(doc["name"]) \
            or _title(doc["title"]) != doc["title"] or _folder(doc["folder"]) != doc["folder"]:
        raise ValueError("a field")
    for i, v in enumerate(versions, 1):
        if type(v.n) is not int or v.n != i or not _SHA.fullmatch(v.sha256) \
                or type(v.size) is not int or not 0 < v.size <= MAX_BYTES \
                or not _AT.fullmatch(v.saved) or not _BY.fullmatch(v.by) \
                or _note(v.note) != v.note:
            raise ValueError("a version")
    return Prd(rid, doc["title"], doc["folder"], doc["name"], doc["created"], versions, approved,
               **_history(doc, versions, approved))


class Prds:
    """``store`` is the app's data directory, ``handover`` the directory the workspace reads.
    Reading raises PrdRefused; writing raises PrdRefused or StoreError. design.Designs keeps a
    second kind of document the same way: what follows here is what differs."""

    directory = DIRECTORY
    kind = "prd"        # the start of a handed file's name
    word = "PRD"        # what the lines for the page call one
    details = "The title or the project folder"
    schema = SCHEMA
    max_record = MAX_RECORD
    made = Prd
    _parse = staticmethod(_parse)

    def _details(self, doc: Prd) -> tuple[str, ...]:
        """What can change without a new version, as save()'s ``was`` names it."""
        return doc.title, doc.folder

    def _text_sha(self, version: Version) -> str:
        return version.sha256

    def _next(self, doc: Prd, text: str, note: str, by: str) -> Version:
        return self._version(doc.id, doc.latest.n + 1, text, note, by)

    def __init__(self, store: Store, handover: str | os.PathLike,
                 clock: Callable[[], float] = time.time):
        self._data, self.handover, self.clock = store, str(handover), clock
        self._lock = threading.Lock()

    def _store(self) -> Store:
        return self._data.directory(self.directory, 0o700)

    def _now(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))

    # -- reading ---------------------------------------------------------------------------

    def _ids(self) -> list[str]:
        try:
            names = os.listdir(self._store().root)
        except OSError as exc:
            raise StoreError(f"cannot list the documents: {exc.strerror}") from None
        return sorted(n[:-5] for n in names if n.endswith(".json") and _ID.fullmatch(n[:-5]))

    def list(self, archived: bool = False) -> tuple[list[Prd], int]:
        """The readable documents, or the archived ones, the last saved first, and how many
        records are damaged (counted with the documents)."""
        docs, damaged = self._all()
        return [d for d in docs if bool(d.archived) is archived], 0 if archived else damaged

    def _all(self) -> tuple[list[Prd], int]:
        docs, damaged = [], 0
        for rid in self._ids():
            try:
                docs.append(self.get(rid))
            except PrdRefused:
                damaged += 1
        docs.sort(key=lambda d: (d.latest.saved, d.id), reverse=True)
        return docs, damaged

    def get(self, rid: object) -> Prd:
        store = self._store()  # its StoreError is not this document's damage
        try:
            data = store.read(f"{rid}.json", self.max_record) \
                if isinstance(rid, str) and _ID.fullmatch(rid) else None
            doc = None if data is None else self._parse(rid, data)
        except (StoreError, PrdRefused, ValueError, TypeError, KeyError, AttributeError,
                RecursionError):
            raise PrdRefused("This document's record is damaged and cannot be read. Restore it "
                             "from a backup.", "damaged") from None
        if doc is None:
            raise PrdRefused("There is no such document.", "absent")
        return doc

    def text(self, doc: Prd, n: int) -> str:
        """Version ``n`` exactly as it was saved."""
        if type(n) is not int or not 1 <= n <= len(doc.versions):
            raise PrdRefused("There is no such version.", "absent")
        store = self._store()
        try:
            data = store.read(f"{doc.id}.v{n:04d}.md", MAX_BYTES)
        except StoreError:
            data = None
        if data is None or hashlib.sha256(data).hexdigest() != self._text_sha(doc.versions[n - 1]):
            raise PrdRefused(f"Version {n} is damaged: its text is missing or is not what was "
                             "saved. Restore it from a backup, or use another version.",
                             "damaged")
        return data.decode("utf-8")

    def _whole(self, doc: Prd, n: int) -> None:
        """PrdRefused unless version ``n`` is there as it was saved."""
        self.text(doc, n)

    # -- writing ---------------------------------------------------------------------------

    def _write(self, doc: Prd) -> Prd:
        out = json.dumps({"schema": self.schema, **dataclasses.asdict(doc)}, ensure_ascii=False,
                         indent=1)
        try:
            self._store().write(f"{doc.id}.json", out.encode("utf-8") + b"\n")
        except StoreError:
            # Only the last sync may have failed. A record that is in place took effect, and
            # must not be reported as not saved.
            try:
                if self.get(doc.id) == doc:
                    return doc
            except PrdRefused:
                pass
            raise
        return doc

    def _version(self, rid: str, n: int, text: str, note: str, by: str) -> Version:
        data = text.encode("utf-8")
        self._store().write(f"{rid}.v{n:04d}.md", data)
        return Version(n, hashlib.sha256(data).hexdigest(), len(data), self._now(), by, note)

    def _names(self, folder: str, but: str = "") -> set[str]:
        return {d.name for d in self._all()[0] if d.folder == folder and d.id != but}

    def _room(self) -> None:
        docs, damaged = self.list()
        if len(docs) + damaged >= MAX_DOCUMENTS:
            raise PrdRefused(f"There are {MAX_DOCUMENTS} {self.word}s, the most this page keeps. "
                             "Delete or archive one first, on its own page.", "full")

    def _current(self, rid: str) -> Prd:
        doc = self.get(rid)
        if doc.archived is not None:
            raise PrdRefused(f"This {self.word} is archived. Restore it first.", "archived")
        return doc

    def create(self, title: str, folder: str, text: str, note: str, by: str, **more) -> Prd:
        """The first version of a new document. ``more`` is what its kind has besides (Designs)."""
        title, folder, note, text = _title(title), _folder(folder), _note(note), clean(text)
        with self._lock:
            self._room()
            stem = _slug(title, self.kind)
            taken, name, i = self._names(folder), stem, 1
            while name in taken:
                i += 1
                name = f"{stem}-{i}"
            rid = secrets.token_hex(16)
            version = self._version(rid, 1, text, note, by)
            return self._write(self.made(rid, title, folder, name, version.saved, (version,), None,
                                         **more))

    def save(self, rid: str, base: int, title: str, folder: str, text: str, note: str,
             by: str, was: tuple[str, ...] | None = None, **more) -> Prd:
        """A new version made from version ``base``, which must still be the newest. ``was`` is
        the title and the folder that the writer began from, which must still be the document's:
        they can change without a new version (_details)."""
        title, folder, note, text = _title(title), _folder(folder), _note(note), clean(text)
        with self._lock:
            doc = self._current(rid)
            newest = doc.latest.n
            if base != newest:
                raise PrdRefused(f"Version {newest} was saved while you were writing. Nothing of "
                                 "yours was saved, and your text is still here. Compare it with "
                                 f"version {newest}, then save it as the next version.",
                                 "conflict")
            if was is not None and was != self._details(doc):
                raise PrdRefused(f"{self.details} was changed while you were writing. Nothing of "
                                 "yours was saved, and your text is still here. Check these "
                                 "fields, then save again.", "conflict")
            if folder != doc.folder and doc.name in self._names(folder, doc.id):
                raise PrdRefused(f"Another {self.word} of the folder {folder} already uses the "
                                 f"file name {doc.name}.md.")
            new, versions = dataclasses.replace(doc, title=title, folder=folder, **more), ()
            if hashlib.sha256(text.encode("utf-8")).hexdigest() != self._text_sha(doc.latest):
                self._space(doc)
                versions = (self._next(doc, text, note, by),)
            elif new == doc:
                raise PrdRefused("Nothing changed, so no version was saved.", "unchanged")
            doc = self._write(dataclasses.replace(new, versions=doc.versions + versions))
            self._hand(doc)  # it names the title
            return doc

    def _space(self, doc: Prd) -> None:
        if doc.latest.n >= MAX_VERSIONS:
            raise PrdRefused(f"This {self.word} has {MAX_VERSIONS} versions, the most this page "
                             f"keeps. Start a new {self.word} from its text.", "full")

    def approve(self, rid: str, n: int, sha256: str, by: str, record: Callable[[], None]) -> Prd:
        """Approve version ``n`` with the SHA-256 that the page showed. ``record`` (the audit
        line) runs first; when it raises, nothing is approved."""
        with self._lock:
            doc = self._current(rid)
            if type(n) is not int or not 1 <= n <= len(doc.versions) \
                    or doc.versions[n - 1].sha256 != sha256:
                raise PrdRefused("This is not the version that was shown. Nothing was approved. "
                                 "Open it and read it again.", "changed")
            self._whole(doc, n)
            record()
            doc = self._write(dataclasses.replace(
                doc, approved=Approval(n, sha256, self._now(), by), was_approved=True))
            self._hand(doc)
            return doc

    def withdraw(self, rid: str, n: int, sha256: str, record: Callable[[], None]) -> Prd:
        with self._lock:
            doc = self._current(rid)
            if doc.approved is None or (doc.approved.version, doc.approved.sha256) != (n, sha256):
                raise PrdRefused("That approval is no longer there. Nothing was changed.",
                                 "changed")
            record()
            doc = self._write(dataclasses.replace(doc, approved=None))
            self._hand(doc)
            return doc

    # Each of these names the newest version, as its page showed it, and like an approval it is
    # recorded in the audit log before it takes effect. ``was`` is the title and the folder that
    # the question showed: they can change without a new version.

    def _shown(self, doc: Prd, n: int, sha256: str, was: tuple[str, str] | None = None) -> None:
        if (doc.latest.n, doc.latest.sha256) != (n, sha256) \
                or (was is not None and was != (doc.title, doc.folder)):
            raise PrdRefused(f"This {self.word} was changed after the page was opened. Nothing "
                             "was done. Open it and look at it again.", "changed")

    def delete(self, rid: str, n: int, sha256: str, record: Callable[[], None],
               was: tuple[str, str] | None = None) -> Prd:
        """Remove a document that was never approved, with all its versions."""
        with self._lock:
            doc = self._current(rid)
            if doc.was_approved:
                raise PrdRefused(f"This {self.word} was approved, so it cannot be deleted. "
                                 "Archive it.")
            self._shown(doc, n, sha256, was)
            record()
            self._remove(doc)
            return doc

    def _remove(self, doc: Prd) -> None:
        """Remove the record, and then its texts. StoreError when the record is still there."""
        try:
            dfd = os.open(self._store().root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.unlink(f"{doc.id}.json", dir_fd=dfd)  # from here on the document is gone
                for version in doc.versions:
                    with contextlib.suppress(OSError):
                        os.unlink(f"{doc.id}.v{version.n:04d}.md", dir_fd=dfd)
                with contextlib.suppress(OSError):
                    os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError as exc:
            raise StoreError(f"cannot remove a {self.word}: {exc.strerror}") from None

    def archive(self, rid: str, n: int, sha256: str, record: Callable[[], None],
                was: tuple[str, str] | None = None) -> Prd:
        """Put away a document that was approved. Its record keeps the approval, and the
        workspace does not get it any more."""
        with self._lock:
            doc = self._current(rid)
            if not doc.was_approved:
                raise PrdRefused(f"This {self.word} was never approved. Delete it instead.")
            self._shown(doc, n, sha256, was)
            record()
            doc = self._write(dataclasses.replace(doc, archived=self._now()))
            self._hand(doc)
            return doc

    def restore(self, rid: str, n: int, sha256: str, record: Callable[[], None]) -> Prd:
        """Bring an archived document back, and its approval with it."""
        with self._lock:
            doc = self.get(rid)
            if doc.archived is None:
                raise PrdRefused(f"This {self.word} is not archived. Nothing was changed.",
                                 "changed")
            self._shown(doc, n, sha256)
            self._room()
            record()
            doc = self._write(dataclasses.replace(doc, archived=None))
            self._hand(doc)
            return doc

    # -- the file for the workspace --------------------------------------------------------

    def _expected(self, doc: Prd) -> bytes | None:
        if doc.approved is None or doc.archived is not None:
            return None
        a = doc.approved
        out = {"schema": HANDED_SCHEMA, "id": doc.id, "title": doc.title, "name": doc.name,
               "folder": doc.folder, "version": a.version, "sha256": a.sha256, "approved_at": a.at, "by": a.by,
               "text": self.text(doc, a.version)}
        return (json.dumps(out, sort_keys=True) + "\n").encode("ascii")

    def handed(self, doc: Prd) -> bool:
        """Whether the workspace sees exactly what the record says: the approved version, or
        nothing."""
        want = None
        try:
            want = self._expected(doc)
            fd = os.open(os.path.join(self.handover, f"{self.kind}-{doc.id}.json"),
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return want is None
        except (OSError, PrdRefused, StoreError):
            return False
        try:
            info = os.fstat(fd)
            if want is None or not stat.S_ISREG(info.st_mode) \
                    or stat.S_IMODE(info.st_mode) != HANDED_MODE:
                return False
            with os.fdopen(fd, "rb", closefd=False) as file:
                return file.read(len(want) + 1) == want
        except OSError:
            return False
        finally:
            os.close(fd)

    def _hand(self, doc: Prd) -> None:
        """Make the workspace's file follow the record. A failure is not raised: the approval
        stands, handed() tells the page, and the next start tries again."""
        if self.handed(doc):
            return
        final = os.path.join(self.handover, f"{self.kind}-{doc.id}.json")
        try:
            data = self._expected(doc)
            if data is None:
                os.unlink(final)
            else:
                # Approvals.sweep() removes a temporary file that a killed write leaves here.
                temp = os.path.join(self.handover, f".{self.kind}-{doc.id}.{secrets.token_hex(8)}.tmp")
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             HANDED_MODE)
                try:
                    with os.fdopen(fd, "wb") as file:
                        os.fchmod(fd, HANDED_MODE)  # whatever the umask
                        file.write(data)
                        file.flush()
                        os.fsync(fd)
                    os.rename(temp, final)
                except OSError:
                    os.unlink(temp)
                    raise
            dfd = os.open(self.handover, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except (OSError, PrdRefused, StoreError):
            pass

    def sync(self) -> None:
        """At start: each approved document's file is there, and no other. StoreError when the
        records cannot be listed; then no file is touched."""
        with self._lock:
            self._store().sweep()
            approved = {doc.id: doc for doc in self.list()[0] if doc.approved is not None}
            for doc in approved.values():
                self._hand(doc)
            try:
                for name in os.listdir(self.handover):
                    found = re.fullmatch(rf"{self.kind}-([0-9a-f]{{32}})\.json", name)
                    if found and found[1] not in approved:
                        os.unlink(os.path.join(self.handover, name))
            except OSError:
                pass


# --- the comparison ------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    kind: str            # "same", "gone" or "new"
    old: int | None      # line numbers
    new: int | None
    text: str


def _middle(a: list[str], b: list[str]) -> list[tuple[str, str]]:
    """The shortest edit from ``a`` to ``b`` (Myers), when it has at most MAX_CHANGED lines;
    otherwise every old line and then every new one. difflib has no such bound."""
    n, m = len(a), len(b)
    zero = min(n + m, MAX_CHANGED) + 1     # the place of diagonal 0 in ``far``
    far = [0] * (2 * zero + 1)             # the furthest line of ``a`` on each diagonal
    steps = []
    for d in range(zero):
        steps.append(far[zero - d - 1:zero + d + 2])
        for k in range(-d, d + 1, 2):
            at = zero + k
            down = k == -d or (k != d and far[at - 1] < far[at + 1])
            x = far[at + 1] if down else far[at - 1] + 1
            while x < n and x - k < m and a[x] == b[x - k]:
                x += 1
            far[at] = x
            if k == n - m and x >= n:
                return _path(a, b, steps)
    return [("gone", line) for line in a] + [("new", line) for line in b]


def _path(a: list[str], b: list[str], steps: list[list[int]]) -> list[tuple[str, str]]:
    x, y, out = len(a), len(b), []
    for d in range(len(steps) - 1, 0, -1):
        far, k = steps[d], x - y
        at = d + 1 + k                     # steps[d] starts at diagonal -d - 1
        down = k == -d or (k != d and far[at - 1] < far[at + 1])
        from_x = far[at + 1] if down else far[at - 1]
        from_y = from_x - (k + 1 if down else k - 1)
        while x > from_x + (not down):
            x -= 1
            out.append(("same", a[x]))
        out.append(("new", b[from_y]) if down else ("gone", a[from_x]))
        x, y = from_x, from_y
    out += [("same", line) for line in reversed(a[:x])]
    return out[::-1]


def compare(old: str, new: str) -> list[tuple[str, str]]:
    """Both texts line by line, each line once: ("same" | "gone" | "new", line)."""
    a, b = old.split("\n"), new.split("\n")
    size, head, tail = min(len(a), len(b)), 0, 0
    while head < size and a[head] == b[head]:
        head += 1
    while tail < size - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    return ([("same", line) for line in a[:head]]
            + _middle(a[head:len(a) - tail], b[head:len(b) - tail])
            + [("same", line) for line in a[len(a) - tail:]])


def changes(old: str, new: str) -> list[list[Row]]:
    """The changed places, each with CONTEXT lines before and after it."""
    rows, i, j = [], 0, 0
    for kind, line in compare(old.removesuffix("\n"), new.removesuffix("\n")):
        i, j = i + (kind != "new"), j + (kind != "gone")
        rows.append(Row(kind, None if kind == "new" else i, None if kind == "gone" else j, line))
    out, end = [], 0
    for at, row in enumerate(rows):
        if row.kind == "same":
            continue
        start = max(at - CONTEXT, 0)
        if out and start <= end:
            start = end
        else:
            out.append([])
        end = at + CONTEXT + 1
        out[-1] += rows[start:end]
    return out
