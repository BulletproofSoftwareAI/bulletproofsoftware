"""Governance approvals in the home app (Task 5.2).

The governance plugin's `web` approver (bulletproof-governance-plugin 0.3.12,
guards/web_approval.py) runs in the workspace as uid bp. Before an outward-facing tool call
it writes a request, then waits for a decision:

    /data/approvals/requests/<id>.json     the workspace writes (volume approval-requests);
                                           this app mounts it read-only
    /data/approvals/decisions/<id>.json    this app writes (volume approval-decisions, 0750,
                                           7108:7108); the workspace mounts it read-only and
                                           reads it through group 7108

The hook accepts a decision only from a file another account owns (uid 7108, this app), in
a directory the requester cannot write, with no permission bit for other, one link, and
bound to the request's id and to the SHA-256 of the request file's bytes. This module writes
exactly that file and nothing else onto a volume the workspace mounts. (prd.py writes an approved
PRD into the same directory as prd-<id>.json and design.py an approved design as
design-<id>.json, names that are no request's.)

Everything under requests/ is written by the account the agent runs as, so it is untrusted
here: a name that is not a request id is skipped, a file is read only when it is a regular
file (a FIFO would otherwise hold this app), at most MAX_REQUEST_BYTES of it, at most
MAX_LISTED requests are shown, and every field is shown as text, never markup. A request
the agent forged, or rewrote after it was shown, cannot be approved into effect: the hook
compares the decision's request_sha256 with the hash of the bytes IT wrote, and the form
carries the hash of the bytes that were shown, which decide() checks again before it
writes.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from typing import Callable

REQUESTS_DIR = "/data/approvals/requests"
DECISIONS_DIR = "/data/approvals/decisions"
# 0640: the workspace's governance hook reads each decision through the decisions
# volume's group, read-only; nobody else can (tests/unit/test_shared_file_modes.py pins it).
DECISION_MODE = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
MAX_REQUEST_BYTES = 64 * 1024
MAX_LISTED = 50
# The directory entries looked at in one listing: a directory the agent filled with names
# cannot make a listing take long.
MAX_SCANNED = 2000
# The request bytes read in one listing: a directory full of large valid requests cannot
# make each listing (every page load, every STREAM_POLL_S per open stream) read much.
MAX_LISTING_BYTES = 4 * 1024 * 1024
SUMMARY_CHARS = 2000
# The Decided list: the newest decisions made here, and beside them the newest requests that
# ended without one. Each has its own limit: the workspace writes the second kind and could
# otherwise push the decisions off the list.
MAX_DECIDED = 10
MAX_LAPSED = 5
MAX_DECISION_BYTES = 4096
DECIDED_CHARS = 200
TEXT_GONE = "The request's text is no longer there or has changed since the decision"
_MCP = re.compile(r"mcp__(.+?)__(.+)")
_SENDS = re.compile(r"(?:^|_)send(?:_|$)")
_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_BY = re.compile(r"[A-Za-z0-9_-]{22}")  # an admin id (store.py)
_ISO = "%Y-%m-%dT%H:%M:%SZ"


class DecisionRefused(Exception):
    """decide() did not publish a decision. ``line`` says why, in words for the page;
    ``kind`` says why for the audit line: "malformed" (not a request id, approver or hash),
    "not-waiting" (expired, answered, or the hook stopped waiting), "changed" (the request
    is not the one shown), "not-saved" (the decisions directory could not be written).
    ``recorded`` is True when the audit line of the decision had been written before the
    decision failed to be published: the caller writes a line that says so."""

    def __init__(self, line: str, kind: str = "not-waiting", recorded: bool = False):
        super().__init__(line)
        self.line, self.kind, self.recorded = line, kind, recorded


NOT_SAVED = ("The decision could not be saved: the home app cannot write the approvals "
             "directory. Nothing was decided. Run docker compose logs bphome.")


@dataclass(frozen=True)
class Request:
    id: str
    created: str
    expires: str
    tool: str
    summary: str
    requester: str
    request_sha256: str   # of the request file's bytes as read, what a decision binds to
    raw: str = ""         # the request file's whole text (as_shown), what is decided
    altered: bool = False  # the summary above is not, character for character, the file's
    marked: str = ""      # the summary with its line breaks as a visible mark (Decided)

    @property
    def plain(self) -> str:
        return in_words(self.tool)

    @property
    def until(self) -> str:
        """When it lapses, as the page writes times (pending reads only _ISO)."""
        return f"{self.expires[:10]} {self.expires[11:19]} UTC"


@dataclass(frozen=True)
class Outcome:
    """One line of the Decided list. "approve" and "deny" are decisions this app wrote;
    "expired" is a request past its time without one; "elsewhere" is a request the hook
    finished without a decision from here (another approver can answer it too)."""
    id: str
    outcome: str
    at: float | None
    plain: str
    summary: str = ""

    @property
    def word(self) -> str:
        return {"approve": "Approved", "deny": "Denied", "expired": "Expired",
                "elsewhere": "Not decided here"}[self.outcome]

    @property
    def when(self) -> str:
        return "" if self.at is None else \
            time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(self.at))


def shortened(text: str) -> str:
    return text if len(text) <= DECIDED_CHARS else text[:DECIDED_CHARS - 1].rstrip() + "\u2026"


def valid_id(text: object) -> bool:
    return isinstance(text, str) and _ID.fullmatch(text) is not None


def _when(text: object) -> float | None:
    if not isinstance(text, str):
        return None
    try:
        return float(calendar.timegm(time.strptime(text, _ISO)))
    except (ValueError, OverflowError):
        return None


def _text(value: object, limit: int) -> str:
    """A field as one line of plain text (control characters become spaces)."""
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:limit]


def _marked(value: object) -> str:
    """The text as it is, with a mark for each line break in it: the Decided list has no
    complete request beside the words, so two commands must not read as one, nor two spaces
    in a file's name as one space."""
    if not isinstance(value, str):
        return ""
    return as_shown(value.strip(" \t\n")).replace("\n", " \u21b5 ")


def _read_regular(dir_fd: int, name: str, limit: int) -> bytes | None:
    """The bytes of ``name`` in the open directory, when it is a regular file of at most
    ``limit`` bytes; None otherwise. Never blocks and never follows a link."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        data = os.read(fd, limit + 1)
        return None if len(data) > limit else data
    except OSError:
        return None
    finally:
        os.close(fd)


def _open_dir(path: str) -> int | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    return fd


def _absent(path: str) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


# Drawn as nothing or as a blank, though isprintable() accepts them. Names in Japanese, emoji,
# Mongolian and Braille text need some of them, so one variation selector may follow a character
# that takes it, and an empty Braille cell may stand beside a Braille letter.
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u3164\uffa0]"
    "|(?<![\u1820-\u18aa])[\u180b-\u180f]"
    "|(?<![\xa9\xae\u203c\u2049\u2122\u2139\u2190-\u27ff\u2900-\u2bff\u3030\u303d\u3297\u3299"
    "\u3400-\u9fff\uf900-\ufaff\U0001f000-\U0001faff\U00020000-\U0003ffff])[\ufe00-\ufe0f](?!\u20e3)"
    "|(?<![\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff])[\U000e0100-\U000e01ef]"
    "|(?<![\u2801-\u28ff])\u2800(?![\u2801-\u28ff])")


def as_shown(data: str) -> str:
    """The file's text, complete. A character that draws nothing or turns the reading
    direction is written as its JSON escape, so nothing in a request can hide or reorder what
    the page shows."""
    data = _BLANK.sub(lambda m: json.dumps(m[0])[1:-1], data)
    return "".join(c if c.isprintable() or c in "\n\t" else
                   json.dumps(c)[1:-1] if ord(c) != 0x7f else "\\u007f" for c in data)


def in_words(tool: str) -> str:
    """What the agent wants to do, as one sentence made from the tool's name alone. It never
    names a recipient or quotes the content: the summary is flat text in which a message's body
    can hold a false "to=", so those are read in the request itself, shown beside it."""
    if tool == "Bash":
        return "An agent wants to run a command"
    found = _MCP.fullmatch(tool)
    if not found:
        return f"An agent wants to use {tool}" if tool else "An agent asks for an approval"
    service = found[1].removeprefix("claude_ai_").replace("_", " ").strip()
    action = found[2].casefold()
    if _SENDS.search(action) and ("mail" in action or "mail" in service.casefold()):
        return f"An agent wants to send an email with {service}"
    return f"An agent wants to use {service}: {found[2].replace('_', ' ').strip()}"


def _json(data: bytes | None) -> dict:
    """A small file's JSON object; empty for anything else."""
    try:
        doc = json.loads(data.decode("utf-8")) if data is not None else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        doc = None
    return doc if isinstance(doc, dict) else {}


def _newest(dir_fd: int) -> tuple[list[str], bool]:
    """The names of the open directory, last written first, and whether all were looked at."""
    found, whole = [], True
    with os.scandir(dir_fd) as entries:
        for n, entry in enumerate(entries):
            if n >= MAX_SCANNED:
                whole = False
                break
            try:
                found.append((entry.stat(follow_symlinks=False).st_mtime_ns, entry.name))
            except OSError:
                continue
    return [name for _, name in sorted(found, reverse=True)], whole


def _parse(rid: str, data: bytes, now: float | None) -> Request | None:
    """The request in ``data``, when it still waits at ``now`` (None: whenever it lapses)."""
    try:
        text = data.decode("utf-8")
        doc = json.loads(text)
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: 64 KiB of "[" is deeper than the parser goes. The file is the
        # workspace's, so nothing it holds may escape as an error (every page lists it).
        return None
    if not isinstance(doc, dict) or doc.get("id") != rid:
        return None
    expires = _when(doc.get("expires"))
    if expires is None or (now is not None and expires <= now):
        return None
    summary = _text(doc.get("summary"), SUMMARY_CHARS)
    return Request(id=rid, created=_text(doc.get("created"), 40),
                   expires=_text(doc.get("expires"), 40), tool=_text(doc.get("tool"), 200),
                   summary=summary, altered=summary != doc.get("summary"), raw=as_shown(text),
                   marked=_marked(doc.get("summary")),
                   requester=_text(doc.get("requester"), 80),
                   request_sha256=hashlib.sha256(data).hexdigest())


class Approvals:
    """The two directories. Tests pass their own; the app uses the stack's."""

    def __init__(self, requests_dir: str | os.PathLike | None = None,
                 decisions_dir: str | os.PathLike | None = None,
                 clock: Callable[[], float] = time.time):
        # The module's constants, read now (tests/unit/conftest.py points them at a test
        # directory, so no test reads or sweeps a host's /data/approvals).
        self.requests_dir = str(requests_dir if requests_dir is not None else REQUESTS_DIR)
        self.decisions_dir = str(decisions_dir if decisions_dir is not None else DECISIONS_DIR)
        self.clock = clock
        self._lock = threading.Lock()

    # -- reading ---------------------------------------------------------------------------

    def _decided(self, rid: str) -> bool:
        try:
            os.lstat(os.path.join(self.decisions_dir, f"{rid}.json"))
        except OSError:
            return False
        return True

    @staticmethod
    def _finished(dfd: int, rid: str) -> bool:
        """The hook writes requests/<id>.result.json when it stops waiting."""
        try:
            os.lstat(f"{rid}.result.json", dir_fd=dfd)
        except OSError:
            return False
        return True

    def pending(self) -> list[Request]:
        """The requests that wait on a decision, oldest first: not expired, not decided here,
        not finished by the hook (it writes <id>.result.json when it stops waiting). No
        requests directory (the workspace has not written one yet) means nothing waits."""
        dfd = _open_dir(self.requests_dir)
        if dfd is None:
            return []
        now = self.clock()
        try:
            names = []
            with os.scandir(dfd) as entries:
                for n, entry in enumerate(entries):
                    if n >= MAX_SCANNED:
                        break
                    names.append(entry.name)
            out, budget = [], MAX_LISTING_BYTES
            for name in sorted(names):
                rid = name[:-5] if name.endswith(".json") else ""
                if not valid_id(rid) or self._finished(dfd, rid) or self._decided(rid):
                    continue
                data = _read_regular(dfd, name, min(MAX_REQUEST_BYTES, budget))
                if data is None:
                    continue
                budget -= len(data)
                request = _parse(rid, data, now)
                if request is not None:
                    out.append(request)
                if budget <= 0:
                    break
        finally:
            os.close(dfd)
        out.sort(key=lambda r: (r.created, r.id))
        return out[:MAX_LISTED]

    def request(self, rid: str) -> Request | None:
        """The waiting request ``rid``, read now; None when it is not one."""
        if not valid_id(rid):
            return None
        dfd = _open_dir(self.requests_dir)
        if dfd is None:
            return None
        try:
            if self._finished(dfd, rid):
                return None
            data = _read_regular(dfd, f"{rid}.json", MAX_REQUEST_BYTES)
        finally:
            os.close(dfd)
        return _parse(rid, data, self.clock()) if data is not None else None

    def decided(self) -> tuple[list[Outcome], bool]:
        """The newest requests that no longer wait, newest first, and whether the limits on
        entries and bytes left room to look at every stored file (a full list needs no more).
        A directory that is there but cannot be opened was not looked at.
        Read from the same two directories as pending(), within its limits. A decision names
        the bytes it was made for: only a request file that still has them lends its words to
        the line. The rest of what is said comes from the workspace's own files, so it is a
        record, not evidence."""
        rfd, dfd = _open_dir(self.requests_dir), _open_dir(self.decisions_dir)
        try:
            made, whole = self._made(dfd, rfd) if dfd is not None \
                else ([], _absent(self.decisions_dir))
            ended, all_seen = self._ended(rfd) if rfd is not None \
                else ([], _absent(self.requests_dir))
        finally:
            for fd in (rfd, dfd):
                if fd is not None:
                    os.close(fd)
        rows = sorted(made + ended, key=lambda o: (o.at or 0, o.id), reverse=True)
        return rows, whole and all_seen

    @staticmethod
    def _made(dfd: int, rfd: int | None) -> tuple[list[Outcome], bool]:
        names, whole = _newest(dfd)
        out: list[Outcome] = []
        for name in names:
            rid = name[:-5] if name.endswith(".json") else ""
            if len(out) >= MAX_DECIDED:
                break
            if not valid_id(rid):
                continue
            doc = _json(_read_regular(dfd, name, MAX_DECISION_BYTES))
            at = _when(doc.get("decided"))
            if doc.get("id") != rid or doc.get("decision") not in ("approve", "deny") or at is None:
                continue
            data = _read_regular(rfd, name, MAX_REQUEST_BYTES) if rfd is not None else None
            request = _parse(rid, data, None) if data is not None else None
            if request is None or request.request_sha256 != doc.get("request_sha256"):
                out.append(Outcome(rid, doc["decision"], at, TEXT_GONE))
            else:
                out.append(Outcome(rid, doc["decision"], at, request.plain,
                                   shortened(request.marked)))
        return out, whole

    def _ended(self, rfd: int) -> tuple[list[Outcome], bool]:
        names, whole = _newest(rfd)
        out: list[Outcome] = []
        now, budget = self.clock(), MAX_LISTING_BYTES
        for name in names:
            rid = name[:-5] if name.endswith(".json") else ""
            if len(out) >= MAX_LAPSED:
                break
            if not valid_id(rid) or self._decided(rid):
                continue
            if budget < MAX_REQUEST_BYTES:   # the next file may not fit: not looked at
                whole = False
                break
            data = _read_regular(rfd, name, MAX_REQUEST_BYTES)
            if data is None:
                continue
            budget -= len(data)
            request = _parse(rid, data, None)
            if request is None:
                continue
            at, outcome = _when(request.expires), "expired"
            if self._finished(rfd, rid):
                result = _json(_read_regular(rfd, f"{rid}.result.json", MAX_REQUEST_BYTES))
                if result.get("outcome") != "expired":
                    at, outcome = _when(result.get("finished")), "elsewhere"
            elif at > now:
                continue  # it waits
            out.append(Outcome(rid, outcome, min(at, now) if at is not None else None,
                               request.plain, shortened(request.marked)))
        return out, whole

    # -- deciding --------------------------------------------------------------------------

    def decide(self, id: str, approve: bool, by: str, shown_sha256: str | None = None,
               record: Callable[[], None] | None = None) -> bool:
        """Write decisions/<id>.json: {id, decision, by, decided, request_sha256}, mode 0640,
        owned by this app's uid, group-readable by the workspace (group 7108), written to a
        temporary name and renamed. ``by`` is the signed-in admin's id. ``shown_sha256`` is
        the hash of the request the page showed: when the file has changed since, nothing is
        written. ``record`` (the audit line) runs after the decision is on disk under its
        temporary name and before it is published; when it raises, the decision is removed
        and the exception goes on, so no decision takes effect without its audit line.
        DecisionRefused when there is nothing to decide. Returns True when the decision is
        published and the directory synced; False when it is published (the hook can act on
        it) but the directory could not be synced, so a power loss can still lose it."""
        if not valid_id(id):
            raise DecisionRefused("That is not a request.", "malformed")
        if not isinstance(by, str) or not _BY.fullmatch(by):
            raise DecisionRefused("The approver is not known.", "malformed")
        if shown_sha256 is not None and (not isinstance(shown_sha256, str)
                                         or not _SHA.fullmatch(shown_sha256)):
            raise DecisionRefused("That is not a request.", "malformed")
        with self._lock:
            request = self.request(id)
            if request is None:
                raise DecisionRefused("This request is no longer waiting: it expired or "
                                      "was answered.")
            if shown_sha256 is not None and request.request_sha256 != shown_sha256:
                raise DecisionRefused("This request changed after it was shown. Reload the "
                                      "page and read it again.", "changed")
            final = os.path.join(self.decisions_dir, f"{id}.json")
            if self._decided(id):
                raise DecisionRefused("This request has been answered already.")
            doc = {"id": id, "decision": "approve" if approve else "deny", "by": by,
                   "decided": time.strftime(_ISO, time.gmtime(self.clock())),
                   "request_sha256": request.request_sha256}
            data = (json.dumps(doc, sort_keys=True) + "\n").encode("ascii")
            tmp = os.path.join(self.decisions_dir, f".{id}.{os.urandom(8).hex()}.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             DECISION_MODE)
            except OSError as exc:
                raise DecisionRefused(NOT_SAVED, "not-saved") from exc
            recorded = False
            try:
                try:
                    os.fchmod(fd, DECISION_MODE)   # whatever the umask took away
                    if os.write(fd, data) != len(data):
                        raise OSError("short write")
                    os.fsync(fd)
                finally:
                    os.close(fd)
                if record is not None:
                    record()
                    recorded = True
                os.rename(tmp, final)
            except BaseException as exc:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                if isinstance(exc, OSError):
                    raise DecisionRefused(NOT_SAVED, "not-saved", recorded) from exc
                raise
            try:
                dfd = os.open(self.decisions_dir, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                return False
            return True

    def sweep(self) -> None:
        """Remove temporary files a killed decide() left (this app is their only writer)."""
        try:
            names = os.listdir(self.decisions_dir)
        except OSError:
            return
        for name in names:
            if name.startswith(".") and name.endswith(".tmp"):
                try:
                    os.unlink(os.path.join(self.decisions_dir, name))
                except OSError:
                    pass


def as_event(requests: list[Request]) -> str:
    """The list as one server-sent event: what the page's script renders, as text only."""
    rows = [{"id": r.id, "created": r.created, "until": r.until, "tool": r.tool,
             "plain": r.plain, "summary": r.summary, "raw": r.raw, "altered": r.altered,
             "requester": r.requester, "sha": r.request_sha256}
            for r in requests]
    return "event: pending\ndata: " + json.dumps(rows, separators=(",", ":")) + "\n\n"
