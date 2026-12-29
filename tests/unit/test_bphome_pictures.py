"""The images a design may hold (home/bphome/pictures.py): PNG, JPEG and WebP, told by their
bytes and never by their name or by what the browser says they are. Every hostile file here is
refused with a line that says why."""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import pictures  # noqa: E402


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width: int = 4, height: int = 3, extra: bytes = b"", colour: int = 90) -> bytes:
    rows = b"".join(b"\0" + bytes([colour, 120, 200]) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + extra + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def jpeg(width: int = 5, height: int = 6, extra: bytes = b"") -> bytes:
    frame = struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"
    scan = b"\x01\x01\x00\x00\x3f\x00"
    return (b"\xff\xd8" + extra
            + b"\xff\xc0" + struct.pack(">H", len(frame) + 2) + frame
            + b"\xff\xda" + struct.pack(">H", len(scan) + 2) + scan
            + b"\x12\x34\xff\x00\x56\xff\xd9")


def webp(width: int = 7, height: int = 8, extra: bytes = b"") -> bytes:
    bits = (width - 1) | (height - 1) << 14
    data = b"\x2f" + struct.pack("<I", bits) + b"\x00"
    body = b"WEBP" + b"VP8L" + struct.pack("<I", len(data)) + data + b"\0" * (len(data) % 2) + extra
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.mark.parametrize("data, want", [
    (png(), ("png", 4, 3)), (jpeg(), ("jpg", 5, 6)), (webp(), ("webp", 7, 8))])
def test_the_three_kinds_are_told_by_their_bytes(data, want):
    found = pictures.look(data)
    assert (found.kind, found.width, found.height) == want
    assert pictures.TYPES[found.kind] in ("image/png", "image/jpeg", "image/webp")


@pytest.mark.parametrize("marker", [b"\xff\xd0", b"\xff\xff\xd0", b"\xff\xff\xff\xd7"])
def test_a_restart_marker_may_have_fill_bytes(marker):
    data = jpeg().replace(b"\x12\x34", b"\x12" + marker + b"\x34")
    assert (pictures.look(data).width, pictures.look(data).height) == (5, 6)
    for broken in (data[:-2], data[:-1], data + b"x", data.replace(marker, marker[:-1] + b"\x01"),
                   data.replace(marker, marker[:-1] + b"\xd8")):
        with pytest.raises(pictures.NotAPicture):
            pictures.look(broken)


SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
HTML = b"<!doctype html><script>alert(1)</script>"


@pytest.mark.parametrize("name, data", [
    ("empty", b""), ("svg", SVG), ("svg with a declaration", b"<?xml version='1.0'?>" + SVG),
    ("html", HTML), ("gif", b"GIF89a" + b"\0" * 40), ("pdf", b"%PDF-1.7\n" + b"\0" * 40),
    ("zip", b"PK\x03\x04" + b"\0" * 40), ("a signature only", b"\x89PNG\r\n\x1a\n"),
    ("html after a png", png() + HTML), ("html after a jpeg", jpeg() + HTML),
    ("a zip after a webp", webp() + b"PK\x03\x04"), ("html before a png", HTML + png()),
    ("a cut png", png()[:-6]), ("a cut jpeg", jpeg()[:-2]), ("a cut webp", webp()[:-3]),
    ("a png with a wrong checksum", png()[:-1] + b"\0"),
    ("a png without pixels", b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(
        ">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")),
    ("a second header", png(extra=chunk(b"IHDR", b"\0" * 13))),
    ("no width", png(width=0)), ("a jpeg with no height", jpeg(height=0)),
    ("a jpeg with no picture", b"\xff\xd8\xff\xd9"),
    ("a riff file of another kind", webp().replace(b"WEBP", b"WAVE")),
])
def test_anything_else_is_refused_with_a_reason(name, data):
    with pytest.raises(pictures.NotAPicture) as refused:
        pictures.look(data)
    assert refused.value.line.endswith("."), name


def test_a_picture_with_too_many_pixels_is_refused_before_a_browser_unpacks_it():
    side = pictures.MAX_SIDE + 1
    big = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, 2, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"\0")) + chunk(b"IEND", b""))
    for data in (big, jpeg(width=side), webp(width=side)):
        with pytest.raises(pictures.NotAPicture, match="pixels"):
            pictures.look(data)


def test_a_file_that_is_too_large_is_refused():
    with pytest.raises(pictures.NotAPicture, match="MiB"):
        pictures.look(png(extra=chunk(b"tEXt", b"a" * pictures.MAX_BYTES)))


@pytest.mark.parametrize("given, want", [
    ("Login Screen.PNG", "login-screen.png"), ("../../etc/passwd", "passwd.png"),
    ("C:\\pics\\Home.jpeg", "home.png"), ("a.svg", "a.png"), ("\u202egnp.exe", "gnp.png"),
    ("", "image.png"), ("....", "image.png"), ("x" * 300 + ".png", "x" * 48 + ".png"),
    ("-rf.png", "rf.png"), ("<img src=x>.png", "img-src-x.png")])
def test_a_file_name_becomes_a_plain_one_with_the_ending_of_its_content(given, want):
    assert pictures.name(given, "png", set()) == want


def test_a_second_image_of_one_name_gets_a_number():
    assert pictures.name("home.png", "png", {"home.png", "home-2.png"}) == "home-3.png"


# --- the upload form ----------------------------------------------------------------------


def form(*parts, boundary: str = "XyZ") -> tuple[str, bytes]:
    out = b""
    for name, filename, data in parts:
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'.encode()
        if filename is not None:
            out += b'; filename="' + filename.encode() + b'"\r\nContent-Type: image/png'
        out += b"\r\n\r\n" + data + b"\r\n"
    return f"multipart/form-data; boundary={boundary}", out + f"--{boundary}--\r\n".encode()


def test_the_upload_form_gives_its_fields_and_files():
    body = png()
    fields, files = pictures.upload(*form(("csrf", None, b"t"), ("id", None, b"a"),
                                          ("image", "One.png", body), ("image", "Two.png", b"\r\n--Xy")))
    assert fields == {"csrf": "t", "id": "a"}
    assert files == [("One.png", body), ("Two.png", b"\r\n--Xy")]


def test_a_file_field_without_a_chosen_file_is_no_file():
    assert pictures.upload(*form(("id", None, b"a"), ("image", "", b"")))[1] == []


GOOD = form(("id", None, b"a"))


@pytest.mark.parametrize("name, kind, body", [
    ("another type", "application/x-www-form-urlencoded", GOOD[1]),
    ("no boundary", "multipart/form-data", GOOD[1]),
    ("an empty boundary", "multipart/form-data; boundary=", GOOD[1]),
    ("a boundary too long", "multipart/form-data; boundary=" + "a" * 71, GOOD[1]),
    ("no end", GOOD[0], GOOD[1][:-6]),
    ("text after the end", GOOD[0], GOOD[1] + b"more"),
    ("text before the start", GOOD[0], b"more\r\n" + GOOD[1]),
    ("a field twice", *form(("id", None, b"a"), ("id", None, b"b"))),
    ("a field that is a file", *form(("id", "x.png", b"a"))),
    ("a file that is a field", *form(("image", None, b"a"))),
    ("a field too long", *form(("id", None, b"a" * 9000))),
    ("not utf-8", *form(("id", None, b"\xff"))),
    ("too many files", *form(*[("image", "a.png", b"a")] * (pictures.MAX_FILES + 1))),
    ("no name", GOOD[0], b"--XyZ\r\nContent-Disposition: form-data\r\n\r\na\r\n--XyZ--\r\n"),
    ("a second header of one name", GOOD[0], b'--XyZ\r\nContent-Disposition: form-data; name="id"'
     b'\r\nContent-Disposition: form-data; name="csrf"\r\n\r\na\r\n--XyZ--\r\n'),
    ("a transfer encoding", GOOD[0], b'--XyZ\r\nContent-Disposition: form-data; name="id"'
     b"\r\nContent-Transfer-Encoding: base64\r\n\r\na\r\n--XyZ--\r\n"),
])
def test_a_form_of_another_shape_is_refused(name, kind, body):
    with pytest.raises(ValueError):
        pictures.upload(kind, body)
