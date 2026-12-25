"""Designs (docs/design/design-tool.md): the written design, its reference images, their versions,
the approval, and the approved design handed to the workspace. Kept as a PRD is (prd.py), in

    /data/bphome/design/<id>.json      one design's record
    /data/bphome/design/<id>.v0001.md  a version's text, never changed afterwards
    /data/bphome/design/<sha256>       an image by its SHA-256, shared by the versions that show
                                       it, never changed afterwards
    /data/approvals/decisions/design-<id>.json
                                       the approved version with its images for the workspace:
                                       bp-design (images/workspace) checks it and places it

A version is a text and a set of images. Its SHA-256 is that of manifest(): one value for both, so
an approval holds for exactly this text with exactly these images. The PRD that a design is linked
to is a detail like the title: it is not part of what is approved.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import re
import secrets
from dataclasses import dataclass

from . import pictures
from .prd import (_AT, _BY, _ID, _NAME, _SHA, MAX_BYTES, MAX_NOTE, MAX_VERSIONS, Approval, Prd,
                  PrdRefused, Prds, _folder, _note, _slug, _title, _unique, clean)
from .store import StoreError

DIRECTORY = "design"
SCHEMA = "bp-design/1"
HANDED_SCHEMA = "bp-design-approved/1"
MAX_DOCUMENTS = 100
MAX_RECORD = 1024 * 1024
MAX_IMAGES = pictures.MAX_FILES
# All images of one version together, and all that are stored.
MAX_TOTAL = 8 * 1024 * 1024
MAX_STORED = 400

_IMAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,55}\.(png|jpg|webp)")


@dataclass(frozen=True)
class Image:
    name: str
    sha256: str
    size: int
    width: int
    height: int

    @property
    def type(self) -> str:
        return pictures.TYPES[self.name.rpartition(".")[2]]


@dataclass(frozen=True)
class Version:
    n: int
    sha256: str      # of manifest(): the text and the images together
    text: str        # the SHA-256 of the text alone
    size: int
    saved: str
    by: str
    note: str
    images: tuple[Image, ...]


@dataclass(frozen=True)
class Design(Prd):
    prd: str = ""    # the id of the PRD it is made for, or none


def manifest(text_sha256: str, images: tuple[Image, ...]) -> str:
    """The SHA-256 that is approved. bp-design makes the same one from the files in a project."""
    lines = ["bp-design/1", f"text {text_sha256}",
             *(f"image {i.sha256} {i.name}" for i in sorted(images, key=lambda i: i.name))]
    return hashlib.sha256(("\n".join(lines) + "\n").encode("ascii")).hexdigest()


def _prd(value: str) -> str:
    if value and not _ID.fullmatch(value):
        raise PrdRefused("Choose a PRD of the list, or none.")
    return value


def _parse(rid: str, data: bytes) -> Design:
    """The record in ``data``; an exception unless every field has its fixed shape."""
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    if set(doc) != {"schema", "id", "title", "folder", "name", "created", "versions", "approved",
                    "prd"} or doc["schema"] != SCHEMA or doc["id"] != rid:
        raise ValueError("not a record of this design")
    versions = tuple(Version(**{**v, "images": tuple(Image(**i) for i in v["images"])})
                     for v in doc["versions"])
    approved = None if doc["approved"] is None else Approval(**doc["approved"])
    if not versions or not _AT.fullmatch(doc["created"]) or not _NAME.fullmatch(doc["name"]) \
            or _title(doc["title"]) != doc["title"] or _folder(doc["folder"]) != doc["folder"] \
            or _prd(doc["prd"]) != doc["prd"]:
        raise ValueError("a field")
    for at, v in enumerate(versions, 1):
        if type(v.n) is not int or v.n != at or not _SHA.fullmatch(v.text) \
                or type(v.size) is not int or not 0 < v.size <= MAX_BYTES \
                or not _AT.fullmatch(v.saved) or not _BY.fullmatch(v.by) \
                or _note(v.note) != v.note or len(v.images) > MAX_IMAGES \
                or len({i.name for i in v.images}) != len(v.images):
            raise ValueError("a version")
        for i in v.images:
            if not _IMAGE.fullmatch(i.name) or not _SHA.fullmatch(i.sha256) \
                    or any(type(x) is not int or x < 1 for x in (i.size, i.width, i.height)) \
                    or i.size > pictures.MAX_BYTES:
                raise ValueError("an image")
        if v.sha256 != manifest(v.text, v.images):
            raise ValueError("a version's SHA-256")
    if approved is not None and (
            type(approved.version) is not int or not 1 <= approved.version <= len(versions)
            or versions[approved.version - 1].sha256 != approved.sha256
            or not _AT.fullmatch(approved.at) or not _BY.fullmatch(approved.by)):
        raise ValueError("the approval")
    return Design(rid, doc["title"], doc["folder"], doc["name"], doc["created"], versions,
                  approved, doc["prd"])


class Designs(Prds):
    """Every method that changes the text or the images makes a new version from version ``base``,
    which must still be the newest: the second of two open tabs is told so and loses nothing."""

    directory = DIRECTORY
    kind = "design"
    schema = SCHEMA
    max_record = MAX_RECORD
    _parse = staticmethod(_parse)

    # -- reading ---------------------------------------------------------------------------

    def text(self, doc: Design, n: int) -> str:
        """The text of version ``n`` exactly as it was saved."""
        if type(n) is not int or not 1 <= n <= len(doc.versions):
            raise PrdRefused("There is no such version.", "absent")
        try:
            data = self._store().read(f"{doc.id}.v{n:04d}.md", MAX_BYTES)
        except StoreError:
            data = None
        if data is None or hashlib.sha256(data).hexdigest() != doc.versions[n - 1].text:
            raise PrdRefused(f"Version {n} is damaged: its text is missing or is not what was "
                             "saved. Restore it from a backup, or use another version.",
                             "damaged")
        return data.decode("utf-8")

    def image(self, doc: Design, sha256: str) -> tuple[Image, bytes]:
        """An image that some version of ``doc`` shows, with its bytes as they were saved."""
        image = next((i for v in reversed(doc.versions) for i in v.images
                      if i.sha256 == sha256), None)
        if image is None:
            raise PrdRefused("This design has no such image.", "absent")
        try:
            data = self._store().read(sha256, pictures.MAX_BYTES)
        except StoreError:
            data = None
        if data is None or hashlib.sha256(data).hexdigest() != sha256:
            raise PrdRefused(f"The image {image.name} is damaged: it is missing or is not what "
                             "was saved. Restore it from a backup, or remove it.", "damaged")
        return image, data

    def _whole(self, doc: Design, n: int) -> None:
        self.text(doc, n)
        for image in doc.versions[n - 1].images:
            self.image(doc, image.sha256)

    # -- writing ---------------------------------------------------------------------------

    def _version(self, rid: str, n: int, text: str, note: str, by: str,
                 images: tuple[Image, ...] = ()) -> Version:
        data = text.encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        self._store().write(f"{rid}.v{n:04d}.md", data)
        return Version(n, manifest(sha, images), sha, len(data), self._now(), by, note, images)

    def _base(self, rid: str, base: int) -> Design:
        doc = self.get(rid)
        newest = doc.latest.n
        if base != newest:
            raise PrdRefused(f"Version {newest} was saved in the meantime. Nothing of yours was "
                             f"saved. Look at version {newest} first.", "conflict")
        return doc

    def _room(self, doc: Design) -> None:
        if doc.latest.n >= MAX_VERSIONS:
            raise PrdRefused(f"This design has {MAX_VERSIONS} versions, the most this page keeps. "
                             "Start a new design from its text.", "full")

    def _next(self, doc: Design, text: str, note: str, by: str,
              images: tuple[Image, ...]) -> tuple[Version, ...]:
        self._room(doc)
        return (*doc.versions, self._version(doc.id, doc.latest.n + 1, text, note, by, images))

    def create(self, title: str, folder: str, text: str, note: str, by: str,
               prd: str = "") -> Design:
        title, folder, note, text = _title(title), _folder(folder), _note(note), clean(text)
        prd = _prd(prd)
        with self._lock:
            if len(self._ids()) >= MAX_DOCUMENTS:
                raise PrdRefused(f"There are {MAX_DOCUMENTS} designs, the most this page keeps.",
                                 "full")
            stem = _slug(title) if re.search(r"[a-z0-9]", title.lower()) else "design"
            taken, name, i = self._names(folder), stem, 1
            while name in taken:
                i += 1
                name = f"{stem}-{i}"
            rid = secrets.token_hex(16)
            version = self._version(rid, 1, text, note, by)
            return self._write(Design(rid, title, folder, name, version.saved, (version,), None,
                                      prd))

    def save(self, rid: str, base: int, title: str, folder: str, text: str, note: str, by: str,
             prd: str = "") -> Design:
        """A new version with this text and the images of the newest one."""
        title, folder, note, text = _title(title), _folder(folder), _note(note), clean(text)
        prd = _prd(prd)
        with self._lock:
            doc = self._base(rid, base)
            if folder != doc.folder and doc.name in self._names(folder, doc.id):
                raise PrdRefused(f"Another design of the folder {folder} already uses the file "
                                 f"name {doc.name}.md.")
            versions = doc.versions
            if hashlib.sha256(text.encode("utf-8")).hexdigest() != doc.latest.text:
                versions = self._next(doc, text, note, by, doc.latest.images)
            elif (title, folder, prd) == (doc.title, doc.folder, doc.prd):
                raise PrdRefused("Nothing changed, so no version was saved.", "unchanged")
            doc = self._write(dataclasses.replace(doc, title=title, folder=folder, prd=prd,
                                                  versions=versions))
            self._hand(doc)  # it names the title
            return doc

    def attach(self, rid: str, base: int, files: list[tuple[str, bytes]], by: str) -> Design:
        """A new version with ``files``, (the name it came with, its bytes), added. All of them
        or none."""
        if not files:
            raise PrdRefused("Choose at least one image.")
        looked = []
        for given, data in files:
            try:
                looked.append((given, data, pictures.look(data)))
            except pictures.NotAPicture as refused:
                shown = pictures.name(given, "x", set()).removesuffix(".x")
                raise PrdRefused(f"The file \u201c{shown}\u201d was not taken, so no image was "
                                 f"added. {refused.line}") from None
        with self._lock:
            doc = self._base(rid, base)
            self._room(doc)
            images, new = list(doc.latest.images), {}
            for given, data, found in looked:
                sha = hashlib.sha256(data).hexdigest()
                if sha in {i.sha256 for i in images}:
                    continue
                name = pictures.name(given, found.kind, {i.name for i in images})
                images.append(Image(name, sha, len(data), found.width, found.height))
                new[sha] = name, data
            if not new:
                raise PrdRefused("The design already has this image, so no version was saved.",
                                 "unchanged")
            if len(images) > MAX_IMAGES:
                raise PrdRefused(f"A design holds at most {MAX_IMAGES} images. Remove one first.",
                                 "full")
            if sum(i.size for i in images) > MAX_TOTAL:
                raise PrdRefused(f"The images of a design hold at most {MAX_TOTAL // 1024 ** 2} "
                                 "MiB together. Add smaller ones, or remove one first.", "full")
            store = self._store()
            try:
                stored = {n for n in os.listdir(store.root) if _SHA.fullmatch(n)}
            except OSError as exc:
                raise StoreError(f"cannot list the images: {exc.strerror}") from None
            if len(stored | set(new)) > MAX_STORED:
                raise PrdRefused(f"This page keeps at most {MAX_STORED} images, those of earlier "
                                 "versions included, and that many are stored.", "full")
            text = self.text(doc, doc.latest.n)
            for sha, (_, data) in new.items():
                store.write(sha, data)
            note = "Added " + ", ".join(name for name, _ in new.values())
            note = note if len(note) <= MAX_NOTE else f"Added {len(new)} images"
            return self._write(dataclasses.replace(doc, versions=self._next(
                doc, text, note, by, tuple(images))))

    def remove(self, rid: str, base: int, sha256: str, by: str) -> Design:
        """A new version without one image. Earlier versions keep it."""
        with self._lock:
            doc = self._base(rid, base)
            gone = next((i for i in doc.latest.images if i.sha256 == sha256), None)
            if gone is None:
                raise PrdRefused("The newest version has no such image. Nothing was changed.",
                                 "changed")
            left = tuple(i for i in doc.latest.images if i != gone)
            return self._write(dataclasses.replace(doc, versions=self._next(
                doc, self.text(doc, doc.latest.n), f"Removed {gone.name}", by, left)))

    # -- the file for the workspace --------------------------------------------------------

    def _expected(self, doc: Design) -> bytes | None:
        if doc.approved is None:
            return None
        a = doc.approved
        images = [{"name": i.name, "sha256": i.sha256, "data": base64.b64encode(
            self.image(doc, i.sha256)[1]).decode("ascii")}
            for i in doc.versions[a.version - 1].images]
        out = {"schema": HANDED_SCHEMA, "id": doc.id, "title": doc.title, "name": doc.name,
               "version": a.version, "sha256": a.sha256, "approved_at": a.at, "by": a.by,
               "text": self.text(doc, a.version), "images": images}
        return (json.dumps(out, sort_keys=True) + "\n").encode("ascii")
