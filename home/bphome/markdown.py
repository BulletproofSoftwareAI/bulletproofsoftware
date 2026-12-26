"""A small Markdown renderer for text that nobody here wrote (docs/design/prd-tool.md).

It draws what a requirements document uses: headings, paragraphs, lists (task lists too),
tables, quotes, code, rules, bold, italic, code spans and links. Three rules hold for any text:

- Nothing in the text becomes markup. Every character is escaped as it is written, and the only
  tags and attributes in the result are the ones named in this file. HTML in the text shows as
  text. An image is named, never loaded. A link works only for http and https, opens apart from
  the dashboard and shows its address beside its words.
- Nothing is left out. An agent reads the file itself, so what a browser would not show is drawn
  where it stands: an HTML comment, and each character that takes no room or turns the reading
  direction (as its number, U+202E). It can still be overlooked: a wide table or line of code
  scrolls sideways. hidden() lists the comments, the characters and the code beyond WIDE columns.
- The time is bounded. Each line is looked at a fixed number of times, the patterns never look
  past the next character of their own kind, and nesting ends at MAX_DEPTH.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

import markupsafe

MAX_DEPTH = 6
MAX_COLUMNS = 40
WIDE = 120

_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?$")
# The whole run of marks or nothing: a shorter one never fits, and trying each takes too long.
_FENCE = re.compile(r" {0,3}(`{3,}(?!`)|~{3,}(?!~))([^`]*)$")
_RULE = re.compile(r" {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
_ITEM = re.compile(r"([ \t]*)([-*+]|[0-9]{1,9}[.)])(?:[ \t]+(.*))?$")
_DIVIDER = re.compile(r":?-+:?")
_TASK = re.compile(r"\[([ xX])\][ \t]+")
_URL = re.compile(r"https?://[A-Za-z0-9.\-]+(?::[0-9]{1,5})?(?:[/?#][^\s\"'<>\\]*)?", re.I)
# One pass over a line. Every alternative stops at the next character of its own kind, so a
# failed attempt costs no more than the distance to it.
_INLINE = re.compile(
    r"(?P<comment><!--)"
    r"|(?P<code>`[^`]+`)"
    r"|(?P<strong>\*\*[^*]+\*\*)"
    r"|(?P<em>\*[^*\s][^*]*\*|(?<![A-Za-z0-9_])_[^_\s][^_]*_(?![A-Za-z0-9_]))"
    r"|(?P<link>!?\[[^\[\]]*\]\([^()\[\]\s]*\))")


@dataclass(frozen=True)
class Heading:
    level: int
    text: str
    id: str


@dataclass
class Document:
    html: markupsafe.Markup = markupsafe.Markup("")
    headings: list[Heading] = field(default_factory=list)


def invisible(c: str, before: str = "") -> bool:
    """Whether ``c`` takes no room or changes the reading direction: format and control
    characters, private and unassigned ones, line and paragraph separators, variation
    selectors and the fillers that draw nothing. One emoji selector right after a symbol
    (``before``) is part of how that symbol is typed, and is not counted."""
    if " " <= c <= "~" or c in "\t\n":
        return False
    if c == "\ufe0f" and before and unicodedata.category(before) == "So":
        return False
    return (unicodedata.category(c) in ("Cf", "Cc", "Co", "Cn", "Cs", "Zl", "Zp")
            or "\ufe00" <= c <= "\ufe0f" or "\U000e0100" <= c <= "\U000e01ef"
            or c in "\u115f\u1160\u2800\u3164\uffa0\u034f\u17b4\u17b5")


def name_of(c: str) -> str:
    return f"U+{ord(c):04X}"


def text(value: str) -> str:
    """``value`` escaped, with each invisible character drawn as its number."""
    if value.isascii() and value.isprintable():
        return str(markupsafe.escape(value))
    out, plain, before = [], [], ""
    for c in value:
        unseen, before = invisible(c, before), c
        if unseen:
            out.append(str(markupsafe.escape("".join(plain))))
            plain = []
            out.append(f'<span class="unseen">{name_of(c)}</span>')
        else:
            plain.append(c)
    out.append(str(markupsafe.escape("".join(plain))))
    return "".join(out)


def _comment(value: str) -> str:
    return f'<span class="unseen">Hidden comment: {text(" ".join(value.split()))}</span>'


def _link(source: str) -> str:
    image = source.startswith("!")
    label, _, address = source[2 if image else 1:-1].partition("](")
    if image:
        return f'<span class="unseen">Image not loaded: {text(label)} ({text(address)})</span>'
    if not _URL.fullmatch(address) or any(invisible(c) for c in address):
        return text(source)
    return (f'<a href="{markupsafe.escape(address)}" rel="noopener noreferrer nofollow" '
            f'target="_blank">{text(label) or text(address)}</a> '
            f'<span class="address">({text(address)})</span>')


def inline(value: str, depth: int = 0) -> str:
    out, at, size = [], 0, len(value)
    closing = None   # where the last "-->" is: without one, no search for it is repeated
    while at < size:
        m = _INLINE.search(value, at)
        if m is None:
            break
        out.append(text(value[at:m.start()]))
        kind, found, at = m.lastgroup, m.group(), m.end()
        if kind == "comment":
            if closing is None:
                closing = value.rfind("-->")
            end = value.find("-->", at) if closing >= at else -1
            if end < 0:
                out.append(text(found))
            else:
                out.append(_comment(value[at:end]))
                at = end + 3
        elif kind == "code":
            out.append(f"<code>{text(found[1:-1])}</code>")
        elif kind == "strong":
            inner = found[2:-2]
            out.append(f"<strong>{inline(inner, depth + 1) if depth < 2 else text(inner)}</strong>")
        elif kind == "em":
            inner = found[1:-1]
            out.append(f"<em>{inline(inner, depth + 1) if depth < 2 else text(inner)}</em>")
        else:
            out.append(_link(found))
    out.append(text(value[at:]))
    return "".join(out)


def cells(line: str) -> list[str]:
    """A table row's cells: split at each "|" that no backslash escapes."""
    row = line.strip()
    row = row[1:] if row.startswith("|") else row
    parts = re.split(r"(?<!\\)\|", row)
    if len(parts) > 1 and not parts[-1].strip():
        parts.pop()
    return [part.strip().replace("\\|", "|") for part in parts]


def _is_table(lines: list[str], i: int) -> bool:
    if "|" not in lines[i] or i + 1 >= len(lines) or "-" not in lines[i + 1] \
            or lines[i + 1].strip("|:- \t"):
        return False
    head, rule = cells(lines[i]), cells(lines[i + 1])
    return (len(head) == len(rule) <= MAX_COLUMNS
            and all(_DIVIDER.fullmatch(cell) for cell in rule))


def _indent(space: str) -> int:
    return len(space.expandtabs(4))


def _bare(line: str) -> str:
    """``line`` without what a quote puts before it, to find a line of code in the source."""
    return line.lstrip("> \t").rstrip()


class _Writer:
    def __init__(self):
        self.out: list[str] = []
        self.headings: list[Heading] = []
        self.wide: set[str] = set()   # the lines of code that go beyond WIDE, as _bare gives them

    def blocks(self, lines: list[str], depth: int = 0) -> None:
        i, size, para = 0, len(lines), []
        closes = max((j for j, line in enumerate(lines) if "-->" in line), default=-1)

        def flush() -> None:
            if para:
                self.out.append("<p>" + "\n".join(inline(p.strip()) for p in para) + "</p>\n")
                para.clear()

        while i < size:
            line = lines[i]
            if not line.strip():
                flush()
                i += 1
                continue
            m = _FENCE.match(line)
            if m:
                flush()
                # The word after the fence is drawn too: no browser shows it, an agent reads it.
                mark, i, body = m[1], i + 1, []
                if m[2].strip():
                    self.out.append(f'<p class="lang">{text(m[2].strip())}</p>')
                while i < size:
                    end = lines[i].strip()
                    if end and not end.strip(mark[0]) and len(end) >= len(mark):
                        break
                    body.append(lines[i])
                    i += 1
                i += 1
                self.wide.update(_bare(b) for b in body if len(b.rstrip().expandtabs()) > WIDE)
                self.out.append('<pre tabindex="0"><code>' + "\n".join(map(text, body))
                                + "</code></pre>\n")
                continue
            if line.lstrip().startswith("<!--") and "-->" not in line and closes > i:
                flush()
                last = next(j for j in range(i + 1, size) if "-->" in lines[j])
                whole = " ".join(lines[i:last + 1]).strip()
                inside, _, rest = whole[4:].partition("-->")
                self.out.append(f"<p>{_comment(inside)}{inline(rest)}</p>\n")
                i = last + 1
                continue
            m = _HEADING.match(line)
            if m:
                flush()
                level, title = len(m[1]), (m[2] or "").strip()
                closed = title.rstrip("#")
                title = closed.rstrip() if closed != title and (not closed or closed[-1] in " \t") \
                    else title
                ident = f"s{len(self.headings) + 1}"
                self.headings.append(Heading(level, title, ident))
                self.out.append(f'<h{level} id="{ident}">{inline(title)}</h{level}>\n')
                i += 1
                continue
            if _RULE.match(line):
                flush()
                self.out.append("<hr>\n")
                i += 1
                continue
            if line.lstrip().startswith(">") and depth < MAX_DEPTH:
                flush()
                body = []
                while i < size and lines[i].lstrip().startswith(">"):
                    body.append(lines[i].lstrip()[1:].removeprefix(" "))
                    i += 1
                self.out.append("<blockquote>")
                self.blocks(body, depth + 1)
                self.out.append("</blockquote>\n")
                continue
            if _is_table(lines, i):
                flush()
                i = self.table(lines, i)
                continue
            if _ITEM.match(line):
                flush()
                i = self.items(lines, i)
                continue
            para.append(line)
            i += 1
        flush()

    def table(self, lines: list[str], i: int) -> int:
        head = cells(lines[i])
        self.out.append('<div class="scroll" tabindex="0"><table><thead><tr>'
                        + "".join(f'<th scope="col">{inline(c)}</th>' for c in head)
                        + "</tr></thead><tbody>\n")
        i += 2
        while i < len(lines) and "|" in lines[i] and lines[i].strip():
            row = cells(lines[i])
            # A row with more cells than the head keeps them all in its last one: none is lost.
            if len(row) > len(head):
                row = row[:len(head) - 1] + [" | ".join(row[len(head) - 1:])]
            row += [""] * (len(head) - len(row))
            self.out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>\n")
            i += 1
        self.out.append("</tbody></table></div>\n")
        return i

    def items(self, lines: list[str], i: int) -> int:
        """One run of list lines. A stack of (indent, tag) says which lists are open; a line
        that is no item continues the one before it when it is indented."""
        stack: list[tuple[int, str]] = []
        while i < len(lines):
            m = _ITEM.match(lines[i])
            if m is None or _RULE.match(lines[i]):
                if lines[i].strip() and stack and lines[i][:1] in " \t" \
                        and not _FENCE.match(lines[i]):
                    self.out.append("<br>" + inline(lines[i].strip()))
                    i += 1
                    continue
                if not lines[i].strip() and i + 1 < len(lines) and _ITEM.match(lines[i + 1]) \
                        and not _RULE.match(lines[i + 1]):
                    i += 1
                    continue
                break
            indent, tag = _indent(m[1]), "ul" if m[2] in "-*+" else "ol"
            while len(stack) > 1 and indent < stack[-1][0]:
                self.out.append(f"</li></{stack.pop()[1]}>")
            if stack and stack[-1][1] != tag and indent <= stack[-1][0]:
                self.out.append(f"</li></{stack.pop()[1]}>")
                self.open(stack, indent, tag, m[2])
            elif not stack or (indent >= stack[-1][0] + 2 and len(stack) < MAX_DEPTH):
                self.open(stack, indent, tag, m[2])
            else:
                self.out.append("</li>\n")
            body = m[3] or ""
            task = _TASK.match(body)
            mark = ""
            if task:
                mark, body = ("☐ " if task[1] == " " else "☑ "), body[task.end():]
            self.out.append(f"<li>{mark}{inline(body.strip())}")
            i += 1
        while stack:
            self.out.append(f"</li></{stack.pop()[1]}>")
        self.out.append("\n")
        return i

    def open(self, stack: list[tuple[int, str]], indent: int, tag: str, mark: str) -> None:
        first = mark[:-1]
        start = f' start="{int(first)}"' if tag == "ol" and int(first) != 1 else ""
        self.out.append(f"<{tag}{start}>\n")
        stack.append((indent, tag))


def render(source: str) -> Document:
    writer = _Writer()
    writer.blocks(source.split("\n"))
    return Document(markupsafe.Markup("".join(writer.out)), writer.headings)


def hidden(source: str, limit: int = 20) -> list[tuple[int, str]]:
    """The first ``limit`` places (line, what) that a reader of the plain file could miss."""
    found: list[tuple[int, str]] = []
    for number, line in enumerate(source.split("\n"), 1):
        if "<!--" in line:
            found.append((number, "a hidden comment"))
        if not line.isascii() or not line.replace("\t", " ").isprintable():
            seen = dict.fromkeys(name_of(c) for before, c in zip(" " + line, line)
                                 if invisible(c, before))
            found += [(number, name) for name in seen]
        if len(found) >= limit:
            break
    del found[limit:]
    if len(found) < limit:  # after the others, which matter more, and in the order of the lines
        writer = _Writer()
        writer.blocks(source.split("\n"))
        wide = [(number, f"code beyond column {WIDE}")
                for number, line in enumerate(source.split("\n"), 1)
                if len(line) > WIDE // 8 and _bare(line) in writer.wide]
        found = sorted(found + wide[:limit - len(found)], key=lambda place: place[0])
    return found
