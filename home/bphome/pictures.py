"""The images of a design (docs/design/design-tool.md): what an uploaded file is, by its bytes, and
the form that brings it.

Only PNG, JPEG and WebP are taken. The name and the type that a browser sends decide nothing. A
file must be one whole picture from its first byte to its last, so nothing can ride behind it. The
pixels are not decoded: the image has no decoder for them, and the browser that shows a picture
gets it with a fixed content type, nosniff and a policy that runs nothing (app.PAGE_CSP).
"""

from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass

TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
MAX_BYTES = 2 * 1024 * 1024
MAX_SIDE = 8192
MAX_FILES = 12
MAX_FIELD = 200
_BOUNDARY = re.compile(r'multipart/form-data;\s*boundary=(?:"([!-~]{1,70})"|([!#-~]{1,70}))', re.I)
_PART = re.compile(r'form-data; name="([a-z]{1,16})"(?:; filename="([^"\r\n]*)")?')


class NotAPicture(Exception):
    """The file is not taken. ``line`` says why, for the page."""

    def __init__(self, line: str):
        super().__init__(line)
        self.line = line


@dataclass(frozen=True)
class Picture:
    kind: str    # a key of TYPES, and the ending of its file name
    width: int
    height: int


def _whole(ok: object) -> None:
    if not ok:
        raise ValueError


def _png(data: bytes) -> tuple[int, int]:
    at, size, pixels = 8, None, False
    while True:
        length, kind = struct.unpack_from(">I4s", data, at)
        end = at + 12 + length
        _whole(end <= len(data) and kind.isalpha())
        _whole(zlib.crc32(data[at + 4:end - 4]) == struct.unpack_from(">I", data, end - 4)[0])
        _whole((kind == b"IHDR") == (at == 8))
        if kind == b"IHDR":
            _whole(length == 13)
            size = struct.unpack_from(">II", data, at + 8)
        pixels = pixels or kind == b"IDAT"
        at = end
        if kind == b"IEND":
            _whole(length == 0 and pixels and at == len(data))
            return size


def _jpeg(data: bytes) -> tuple[int, int]:
    at, size, scanned = 2, None, False
    while True:
        _whole(data[at] == 0xFF)
        while data[at] == 0xFF:
            at += 1
        marker, at = data[at], at + 1
        if marker == 0xD9:
            _whole(size and scanned and at == len(data))
            return size
        _whole(marker >= 0xC0 and not 0xD0 <= marker <= 0xD8)
        length = struct.unpack_from(">H", data, at)[0]
        _whole(length >= 2 and at + length <= len(data))
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            _whole(size is None and length >= 8)
            height, width = struct.unpack_from(">HH", data, at + 3)
            size = width, height
        at += length
        if marker == 0xDA:
            scanned = True
            # The picture's own data goes on until a marker that is no stuffing and no restart.
            while True:
                at = data.index(b"\xff", at)
                if data[at + 1] == 0 or 0xD0 <= data[at + 1] <= 0xD7:
                    at += 2
                elif data[at + 1] == 0xFF:   # a fill byte before a marker
                    at += 1
                else:
                    break


def _webp(data: bytes) -> tuple[int, int]:
    _whole(struct.unpack_from("<I", data, 4)[0] == len(data) - 8 and len(data) % 2 == 0)
    at, size, pixels = 12, None, False
    while at < len(data):
        kind, length = struct.unpack_from("<4sI", data, at)
        body = at + 8
        _whole(body + length <= len(data))
        if kind == b"VP8X":
            _whole(at == 12 and length == 10)
            size = tuple(1 + int.from_bytes(data[body + i:body + i + 3], "little")
                         for i in (4, 7))
        elif kind == b"VP8L":
            _whole(length >= 5 and data[body] == 0x2F)
            bits = struct.unpack_from("<I", data, body + 1)[0]
            size = size or (1 + (bits & 0x3FFF), 1 + (bits >> 14 & 0x3FFF))
            pixels = True
        elif kind == b"VP8 ":
            _whole(length >= 10 and data[body + 3:body + 6] == b"\x9d\x01\x2a")
            size = size or tuple(n & 0x3FFF for n in struct.unpack_from("<HH", data, body + 6))
            pixels = True
        elif kind == b"ANMF":
            pixels = True
        at = body + length + length % 2
    _whole(at == len(data) and size and pixels)
    return size


def look(data: bytes) -> Picture:
    """What ``data`` is; NotAPicture unless it is one whole PNG, JPEG or WebP within the limits."""
    if len(data) > MAX_BYTES:
        raise NotAPicture(f"It is larger than {MAX_BYTES // 1024 ** 2} MiB.")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        kind, read = "png", _png
    elif data.startswith(b"\xff\xd8\xff"):
        kind, read = "jpg", _jpeg
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        kind, read = "webp", _webp
    else:
        raise NotAPicture("It is not a PNG, JPEG or WebP image.")
    try:
        width, height = read(data)
        _whole(width and height)
    except (ValueError, IndexError, struct.error):
        raise NotAPicture("It is damaged, cut off, or has something else in it besides the "
                          "image. Export it again.") from None
    if max(width, height) > MAX_SIDE:
        raise NotAPicture(f"It has more than {MAX_SIDE} pixels on one side.")
    return Picture(kind, width, height)


def name(given: str, kind: str, taken: set[str]) -> str:
    """The file name an image gets: from the one it came with, in plain letters, with the ending
    of what it is."""
    stem = re.split(r"[/\\]", given)[-1].lower()
    stem = re.sub(r"\.[a-z0-9]{1,5}$", "", stem)
    stem = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:48].strip("-") or "image"
    out, i = f"{stem}.{kind}", 1
    while out in taken:
        i += 1
        out = f"{stem}-{i}.{kind}"
    return out


def upload(content_type: str, body: bytes) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """The fields and the files of the upload form, as a browser sends it; ValueError for any
    other shape. A file is a part of the name ``image``, and nothing else is."""
    found = _BOUNDARY.fullmatch(content_type.strip())
    if not found:
        raise ValueError("not a multipart form")
    line = b"--" + (found[1] or found[2]).encode("ascii")
    if not body.startswith(line + b"\r\n"):
        raise ValueError("the start")
    parts = (b"\r\n" + body).split(b"\r\n" + line)[1:]
    if parts.pop() not in (b"--", b"--\r\n") or len(parts) > MAX_FILES + 8:
        raise ValueError("the end")
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    for part in parts:
        head, gap, data = part.partition(b"\r\n\r\n")
        if not gap or not head.startswith(b"\r\n") or len(head) > 2048:
            raise ValueError("a part")
        headers = {}
        for text in head[2:].decode("utf-8").split("\r\n"):
            key, colon, value = text.partition(":")
            key = key.lower()
            if not colon or key in headers or key not in ("content-disposition", "content-type"):
                raise ValueError("a part's header")
            headers[key] = value.strip()
        said = _PART.fullmatch(headers.get("content-disposition", ""))
        if not said or (said[1] == "image") != (said[2] is not None):
            raise ValueError("a part's name")
        if said[2] is not None:
            if said[2] or data:
                files.append((said[2], data))
        elif said[1] in fields or len(data) > MAX_FIELD:
            raise ValueError("a field")
        else:
            fields[said[1]] = data.decode("utf-8")
    if len(files) > MAX_FILES:
        raise ValueError("too many files")
    return fields, files
