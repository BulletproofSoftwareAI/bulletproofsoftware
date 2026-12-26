"""Which sections of the PRD template a text has, and which places are still to fill in.

The Conductor decides when a build starts, with its own check (bulletproof-conductor-dev,
scripts/prd-intake.py, section list "prd/v1"). check() follows the same rules, so the page can
say beforehand what the Conductor will miss; it never says that the Conductor accepts a text.
Two things are added here: the bracketed places of the template that still stand in the text,
and the line of each section.

The rules: headings are `#` headings outside code blocks and HTML comments. A section matches by
its title (case, punctuation and parentheses do not count) and by its number, when both have one.
It is written when it, or a part of it, has a line that says something: not blank, not a rule, a
comment, a bare list mark, or a placeholder ([...], TBD, TODO, TBA, "...").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

TEMPLATE = Path(__file__).with_name("prd-template.md").read_text(encoding="utf-8")
MAX_TITLE = 512

_HEADING = re.compile(r" {0,3}(#{1,6})(?=[ \t]|$)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")
_NUMBERED = re.compile(r"(\d+(?:\.\d+)*)\.?[ \t]+(\S.*)$")
_RULE = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_PLACEHOLDER = re.compile(r"(?:\[[^\]]*\]|tbd|todo|tba|\.\.\.|…)[.!?:;]*$", re.I)
_COMMENT = re.compile(r" {0,3}<!--")
_LIST_NUMBER = re.compile(r"\d{1,9}[.)](?=[ \t]|$)")
_LINK = re.compile(r"!?\[([^\[\]]*)\]\([^()]*\)")
# A bracketed place to fill in: text of two characters or more that starts with a letter. A link,
# a reference and a task box are none.
_OPEN = re.compile(r"\[(?=[^\W\d_])[^\[\]]{2,}\](?![(\[:]\S)")


@dataclass(frozen=True)
class Section:
    number: str
    title: str
    state: str   # "written", "open" (brackets left to fill in), "empty" or "missing"
    open: int    # how many brackets
    line: int    # of its heading; 0 when it is missing
    blank: bool  # it says nothing (brackets alone do not count): the Conductor refuses it

    @property
    def label(self) -> str:
        return f"{self.number} {self.title}".strip()

    @property
    def intent(self) -> bool:
        return self.number == "3.6" or self.number.startswith("3.6.")


def _plain(title: str) -> str:
    return re.sub(r"[*_`]", "", _LINK.sub(r"\1", title[:MAX_TITLE])).strip()


def _key(title: str) -> str:
    title = re.sub(r"\([^()]*\)", " ", _plain(title).lower()).replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", title).split())


def _uncomment(line: str) -> str:
    """``line`` without the comments that open and close on it."""
    out, at = [], 0
    while True:
        start = line.find("<!--", at)
        end = line.find("-->", start + 2) if start >= 0 else -1
        if end < 0:
            return "".join(out) + line[at:]
        out.append(line[at:start])
        at = end + 3


def _placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER.match(re.sub(r"[*_`]", "", text).strip()))


def _says(line: str) -> bool:
    if not line.strip() or _RULE.match(line):
        return False
    bare = line.strip().lstrip("> \t")
    if bare[:1] in ("-", "*", "+") and (len(bare) == 1 or bare[1] in " \t"):
        bare = bare[1:].strip()
    else:
        number = _LIST_NUMBER.match(bare)
        bare = bare[number.end():].strip() if number else bare
    if "|" in bare:
        cells = [c.strip() for c in bare.strip("|").split("|")]
        return any(c.strip(":- ") and not _placeholder(c) for c in cells)
    return bool(bare) and not _placeholder(bare)


def _scan(text: str) -> list[dict]:
    """The headings in order; each with the lines of its own that say something (``says``) and
    the brackets among them (``open``). What stands before the first heading counts nowhere."""
    headings: list[dict] = []
    own = {"says": 0, "open": 0}
    fence, comment = "", False
    for number, line in enumerate(text.split("\n"), 1):
        mark = _FENCE.match(line)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
            else:
                own["says"] += bool(line.strip())
            continue
        if comment or _COMMENT.match(line):
            end = line.find("-->", 0 if comment else line.find("<!--") + 2)
            comment = end < 0
            rest = "" if comment else _uncomment(line[end + 3:])
        elif mark and not (mark[1][0] == "`" and "`" in mark[2]):
            fence = mark[1]
            continue
        else:
            rest = _uncomment(line)
            heading = _HEADING.match(rest)
            if heading:
                title = rest[heading.end():].strip(" \t")
                closed = title.rstrip("#")
                if closed != title and (not closed or closed[-1] in " \t"):
                    title = closed.rstrip(" \t")
                title = _plain(title)
                numbered = _NUMBERED.match(title)
                own = {"level": len(heading[1]), "number": numbered[1] if numbered else "",
                       "title": numbered[2].strip() if numbered else title, "line": number,
                       "says": 0, "open": 0}
                headings.append(own)
                continue
        own["says"] += _says(rest)
        own["open"] += len(_OPEN.findall(rest))
    return headings


def _parents(headings: list[dict]) -> list[int]:
    """Each heading's parent, or -1. A numbered heading belongs only to one whose number it
    extends: "#### 3.6" after "### 3.5" is no part of 3.5."""
    parents, stack = [], []
    for i, h in enumerate(headings):
        while stack:
            above = headings[stack[-1]]
            if above["level"] < h["level"] and not (
                    above["number"] and h["number"]
                    and not h["number"].startswith(above["number"] + ".")):
                break
            stack.pop()
        parents.append(stack[-1] if stack else -1)
        stack.append(i)
    return parents


def required(template: str) -> tuple[tuple[str, str], ...]:
    """The sections of ``template``: (number or "", title) of each heading below the title."""
    return tuple((h["number"], h["title"]) for h in _scan(template)
                 if h["level"] > 1 and not h["title"].startswith("["))


REQUIRED = required(TEMPLATE)


def check(text: str, required: tuple[tuple[str, str], ...] = REQUIRED) -> list[Section]:
    """Each section of the template, in its order, and what ``text`` has of it. The Design page
    gives its own template's (designpage.py)."""
    headings = _scan(text)
    parents = _parents(headings)
    says = [h["says"] for h in headings]
    by_title: dict[str, list[int]] = {}
    for i, h in enumerate(headings):
        by_title.setdefault(_key(h["title"]), []).append(i)
    matches = [[i for i in by_title.get(_key(title), [])
                if not number or headings[i]["number"] in ("", number)]
               for number, title in required]
    # From the last heading to the first, each adds its count to its parent. Brackets stop at the
    # first section of the template; what is under a heading of the text's own goes further up.
    known = {i for found in matches for i in found}
    brackets = [h["open"] for h in headings]
    for i in range(len(headings) - 1, -1, -1):
        if parents[i] >= 0:
            says[parents[i]] += says[i]
            if i not in known:
                brackets[parents[i]] += brackets[i]
    out = []
    for (number, title), found in zip(required, matches):
        count = sum(brackets[i] for i in found)
        blank = not any(says[i] for i in found)
        state = ("missing" if not found else "open" if count else "empty" if blank else "written")
        out.append(Section(number, title, state, count,
                           headings[found[0]]["line"] if found else 0, blank))
    return out
