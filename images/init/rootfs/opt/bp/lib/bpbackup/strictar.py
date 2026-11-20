"""strictar: the one tar writer and the one tar reader of bp backup and bp restore.

The archive and the file parts inside it are tar, written here and read back here, and the
reader accepts only what the writer makes: a regular file or a folder, with a relative name,
and in a files part (``links=True``) a symbolic link too. Everything else is refused before
a byte of it is used (plan Task 8.2, decision 7): an absolute name, a ".." or "." component,
a hard link, a device, a FIFO, a sparse file, a pax or any other extension header, a header
whose checksum is wrong, and a symbolic link where links are not read. The standard
library's tarfile is not used to read: it honours pax headers of any size and builds every
member type.

A symbolic link (review 1, finding 9, which reverses decision 4) is a name and a target and
nothing else: the target is bytes, stored as it is, absolute or leaving the volume
included, because it is never followed here or by the code that writes it back
(files.restore_into); only its name is checked as every name is.

Format: ustar headers with three GNU extensions, each written only when needed: a size,
uid, gid or time too large for its octal field is base-256, a name longer than 100 bytes
comes in an "L" record before its header, and a link target longer than 100 bytes in a "K"
record. Names and targets are bytes, so one that is not UTF-8 goes in and comes out
unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Iterator

from .layout import Refused

BLOCK = 512
MAX_NAME = 4096
MAX_COMPONENT = 255
FILE, DIR, LINK = "file", "dir", "link"
_LONG_NAME = b"././@LongLink"
# The member types no reader here accepts.
_REFUSED_TYPES = {
    b"1": "a hard link", b"3": "a character device",
    b"4": "a block device", b"6": "a FIFO", b"7": "a contiguous file", b"x": "a pax header",
    b"g": "a pax global header", b"X": "a pax header", b"S": "a sparse file",
    b"D": "a GNU directory dump", b"M": "a multi-volume part",
    b"V": "a volume label", b"N": "an old long name",
}
# The two a reader accepts only when it reads links (a files part).
_LINK_TYPES = {b"2": "a symbolic link", b"K": "a long link target"}


@dataclass(frozen=True)
class Member:
    name: bytes  # relative, "/"-separated, no trailing slash
    kind: str    # FILE or DIR
    mode: int
    uid: int
    gid: int
    size: int    # 0 for a folder and a link
    mtime: int
    target: bytes = b""  # a link's target, stored as it is; empty for anything else

    @property
    def parts(self) -> list[bytes]:
        return self.name.split(b"/")

    @property
    def shown(self) -> str:
        return self.name.decode("utf-8", "backslashreplace")


def check_name(name: bytes) -> bytes:
    """``name`` when it is a relative path made of plain components; Refused otherwise."""
    shown = name[:200].decode("utf-8", "backslashreplace")
    if not name or len(name) > MAX_NAME:
        raise Refused("the archive has a member with an empty or over-long name")
    if b"\0" in name:
        raise Refused("the archive has a member whose name holds a NUL byte")
    if name.startswith(b"/"):
        raise Refused(f"the archive has a member with an absolute name: {shown}")
    for part in name.split(b"/"):
        if part in (b"", b".", b".."):
            raise Refused(f"the archive has a member whose name has an empty, '.' or '..' "
                          f"component: {shown}")
        if len(part) > MAX_COMPONENT:
            raise Refused("the archive has a member with an over-long name component")
    return name


def check_target(target: bytes) -> bytes:
    """``target`` when a link can hold it: not empty, no NUL byte, not over-long. It is
    otherwise stored as it is: it is never followed."""
    if not target or b"\0" in target or len(target) > MAX_NAME:
        raise Refused("the archive has a symbolic link with an empty or malformed target")
    return target


# --- writing -------------------------------------------------------------------------


def _number(value: int, width: int) -> bytes:
    if value < 0:
        raise ValueError("negative number in a tar header")
    text = b"%0*o" % (width - 1, value)
    if len(text) < width:
        return text + b"\0"
    return b"\x80" + value.to_bytes(width - 1, "big")


def _header(name: bytes, typeflag: bytes, mode: int, uid: int, gid: int, size: int,
            mtime: int, linkname: bytes = b"") -> bytes:
    if len(name) > 100 or len(linkname) > 100:
        raise ValueError("header name or link name longer than 100 bytes")
    head = (name.ljust(100, b"\0") + _number(mode, 8) + _number(uid, 8) + _number(gid, 8)
            + _number(size, 12) + _number(mtime, 12) + b" " * 8 + typeflag
            + linkname.ljust(100, b"\0") + b"ustar  \0")
    head = head.ljust(BLOCK, b"\0")
    total = b"%06o\0 " % sum(head)
    return head[:148] + total + head[156:]


class Writer:
    """Writes members to ``out`` in order; ``close`` writes the end mark (not ``out``'s)."""

    def __init__(self, out: BinaryIO):
        self.out = out
        self.written = 0

    def _put(self, data: bytes) -> None:
        self.out.write(data)
        self.written += len(data)

    def _long_record(self, typeflag: bytes, value: bytes) -> None:
        record = value + b"\0"
        self._put(_header(_LONG_NAME, typeflag, 0, 0, 0, len(record), 0))
        self._put(record + b"\0" * (-len(record) % BLOCK))

    def _head(self, member: Member, typeflag: bytes, linkname: bytes = b"") -> None:
        check_name(member.name)
        name = member.name + (b"/" if member.kind == DIR else b"")
        if len(linkname) > 100:
            self._long_record(b"K", linkname)
            linkname = linkname[:100]
        if len(name) > 100:
            self._long_record(b"L", name)
            name = name[:100]
        self._put(_header(name, typeflag, member.mode & 0o7777, member.uid, member.gid,
                          member.size, max(0, member.mtime), linkname))

    def add_dir(self, member: Member) -> None:
        self._head(member, b"5")

    def add_link(self, member: Member) -> None:
        """A symbolic link: its name and its target, no data."""
        if member.kind != LINK or member.size:
            raise ValueError("a link member has the kind link and no size")
        try:
            target = check_target(member.target)
        except Refused as exc:
            raise ValueError(str(exc)) from None
        self._head(member, b"2", target)

    def add_file(self, member: Member, source: BinaryIO, chunk: int = 1024 * 1024) -> None:
        """The header, then exactly ``member.size`` bytes of ``source``. EOFError when
        ``source`` ends early: the file changed while it was read."""
        self._head(member, b"0")
        left = member.size
        while left:
            data = source.read(min(chunk, left))
            if not data:
                raise EOFError(member.shown)
            self._put(data)
            left -= len(data)
        self._put(b"\0" * (-member.size % BLOCK))

    def close(self) -> None:
        self._put(b"\0" * (2 * BLOCK))


# --- reading -------------------------------------------------------------------------


class Data:
    """The bytes of the member being read; whatever is left is skipped by the reader."""

    def __init__(self, stream: BinaryIO, size: int):
        self._stream = stream
        self.left = size

    def read(self, n: int = -1) -> bytes:
        if self.left == 0:
            return b""
        want = self.left if n is None or n < 0 else min(n, self.left)
        data = self._stream.read(want)
        if not data:
            raise Refused("the archive ends in the middle of a member")
        self.left -= len(data)
        return data

    def skip(self, chunk: int = 1024 * 1024) -> None:
        while self.left:
            self.read(min(chunk, self.left))


def _exactly(stream: BinaryIO, n: int) -> bytes:
    out = b""
    while len(out) < n:
        data = stream.read(n - len(out))
        if not data:
            break
        out += data
    return out


def _parse_number(field: bytes) -> int:
    if field[:1] == b"\x80":
        return int.from_bytes(field[1:], "big")
    if field[:1] == b"\xff":
        raise Refused("the archive has a header with a negative number")
    text = field.strip(b" \0")
    if not text:
        return 0
    try:
        return int(text, 8)
    except ValueError:
        raise Refused("the archive has a header with a malformed number") from None


def _long_value(stream: BinaryIO, head: bytes, size: int, what: str) -> bytes:
    if head[:100].rstrip(b"\0") != _LONG_NAME:
        raise Refused(f"the archive has a malformed {what} record")
    if not 1 <= size <= MAX_NAME + 2:
        raise Refused("the archive has a member with an empty or over-long name or target")
    record = _exactly(stream, size + (-size % BLOCK))
    if len(record) != size + (-size % BLOCK):
        raise Refused(f"the archive ends in the middle of a {what} record")
    return record[:size].rstrip(b"\0")


def read(stream: BinaryIO, max_members: int,
         links: bool = False) -> Iterator[tuple[Member, Data]]:
    """Each member of the tar ``stream`` with its data, in order. Refused for anything
    the writer above does not make, for more than ``max_members`` members, and for a
    stream that ends without the end mark. A symbolic link is read only when ``links``
    (a files part); the archive around the parts holds none."""
    accepted = "regular files, folders and symbolic links" if links \
        else "regular files and folders"
    count = 0
    long_name: bytes | None = None
    long_link: bytes | None = None
    while True:
        head = _exactly(stream, BLOCK)
        if len(head) != BLOCK:
            raise Refused("the archive ends without its end mark (it is cut short)")
        if head == b"\0" * BLOCK:
            if long_name is not None or long_link is not None:
                raise Refused("the archive ends after a long-name or long-link record")
            return
        stored = _parse_number(head[148:156])
        if stored != sum(head[:148]) + 8 * 32 + sum(head[156:]):
            raise Refused("the archive has a header whose checksum is wrong")
        typeflag = head[156:157]
        size = _parse_number(head[124:136])
        if typeflag in _REFUSED_TYPES or (typeflag in _LINK_TYPES and not links):
            what = _REFUSED_TYPES.get(typeflag) or _LINK_TYPES[typeflag]
            raise Refused(f"the archive holds {what}; only {accepted} are accepted")
        if typeflag == b"L":
            if long_name is not None:
                raise Refused("the archive has a malformed long-name record")
            long_name = _long_value(stream, head, size, "long-name")
            continue
        if typeflag == b"K":
            if long_link is not None:
                raise Refused("the archive has a malformed long-link record")
            long_link = _long_value(stream, head, size, "long-link")
            continue
        if typeflag not in (b"0", b"\0", b"5", b"2"):
            raise Refused(f"the archive holds a member of an unknown type; only {accepted} "
                          f"are accepted")
        if head[345:500].rstrip(b"\0"):
            raise Refused("the archive has a header with a name prefix; refused")
        if long_link is not None and typeflag != b"2":
            raise Refused("the archive has a malformed long-link record (no link follows it)")
        name = long_name if long_name is not None else head[:100].rstrip(b"\0")
        long_name = None
        kind = {b"5": DIR, b"2": LINK}.get(typeflag, FILE)
        target = b""
        if kind == DIR:
            if size:
                raise Refused("the archive has a folder with a size")
            if name.endswith(b"/"):
                name = name[:-1]
        elif name.endswith(b"/"):
            raise Refused("the archive has a file or a link whose name ends in a slash")
        if kind == LINK:
            if size:
                raise Refused("the archive has a symbolic link with a size")
            target = check_target(long_link if long_link is not None
                                  else head[157:257].rstrip(b"\0"))
        long_link = None
        count += 1
        if count > max_members:
            raise Refused(f"the archive has more than {max_members} members")
        member = Member(check_name(name), kind, _parse_number(head[100:108]) & 0o7777,
                        _parse_number(head[108:116]), _parse_number(head[116:124]), size,
                        _parse_number(head[136:148]), target)
        data = Data(stream, size)
        yield member, data
        data.skip()
        pad = -size % BLOCK
        if len(_exactly(stream, pad)) != pad:
            raise Refused("the archive ends in the middle of a member")
