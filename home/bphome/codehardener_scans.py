"""The Code hardener view's working half: start a scan, follow it, read its findings.

codehardener.py fills the light and the summary from the collector's rounds. This module asks
Code Hardener while a page is made, because what it shows is one scan or one finding the user
chose: each request goes to the constant address (codehardener.HOST, PORT) on a plain socket,
is cut off after CALL_S seconds and carries the key as "Authorization: ApiKey <key>"; the key is
read from this app's secrets for every request and never leaves this process otherwise. The
routes are Code Hardener v0.2.2's (backend/src/routes, controllers/scans.controller.ts,
findings.controller.ts, projects.controller.ts):

  GET  /api/v1/projects             the projects a scan can be started for;
  GET  /api/v1/scans                the scans, newest first;
  GET  /api/v1/scans/<id>           one scan: status, times, score, tools, errorMessage;
  GET  /api/v1/scans/<id>/findings  its findings, by severity and status;
  GET  /api/v1/findings/<id>        one finding;
  POST /api/v1/scans                {"projectId", "profile"}: the one request that changes
                                    something. It needs the permission scans:write, which the
                                    pairing gives this app's key (codehardener-pair). That
                                    permission also covers cancel and retry,
                                    which this app never asks for.

A scan has a status and times and no percentage, so the page shows the step it is in and for
how long, never a made-up progress.

Everything Code Hardener answers is untrusted: a finding quotes the scanned code. Ids are sent
on only when they are UUIDs, filters only when they are in the lists here. Every string is
cleaned of control and direction characters, redacted of every current credential value, cut to
a length and then escaped by Jinja2's autoescape; an address in a finding is text, not a link.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from collections import deque
from urllib.parse import urlencode

from . import probes
from .codehardener import (CALL_S, DOWN_FIX, HOST, INSTALL_COMMAND, KEY_FILE, LEVELS, LIGHT,
                           NOT_MEASURED, PORT, REPAIR_FIX, SCORE_MAX, Shape, moment, order, plural)
from .collector import ProbeError, describe
from .lights import BY_NAME, absent_view
from .project import Redactions
from .project import text as clean_text
from .sanitize import REDACTED
from .secrets import Absent

PAGE = "/codehardener"
PROJECTS = "/api/v1/projects"
SCANS = "/api/v1/scans"
FINDINGS = "/api/v1/findings"
# Code Hardener sends each tool's evidence with every scan, in the list too, and has no way to
# leave it out: about 240 KB a scan for a project of 1,000 packages that two tools list.
ANSWER_LIMIT = 8 * 1024 * 1024
START_S = 10.0       # the limit of the request that starts a scan
STARTS = 6           # scans started from this page ...
STARTS_WINDOW_S = 600  # ... in this time; Code Hardener's own limit is 10 a minute
MAX_PROJECTS = 100   # Code Hardener's own largest page
SCANS_A_PAGE = 10    # with ANSWER_LIMIT, room for 800 KB a scan
SCANS_A_PART = 2     # a page too large to read is asked for in parts; it divides SCANS_A_PAGE
LIST_S = 10.0        # the limit of a page of the list, all its parts together
FINDINGS_A_PAGE = 25
MAX_PAGE = 99_999
MAX_BLOCK = 6000     # a description, a piece of code, a fix
MAX_LINKS = 20
MAX_TOOLS = 150
WAITS_LONG_S = 600   # a scan still waiting after this gets a hint
RUNS_LONG_S = 7200   # and so does one still running after this

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The scan kinds POST /api/v1/scans takes (createScanSchema's profile) and what each runs
# (PROFILE_SCANNERS, backend/src/services/scanners/pipeline.ts). (key, label, what it checks)
KINDS = (
    ("standard", "Standard", "Secrets, vulnerable packages, risky code, infrastructure files and "
                             "code quality. For regular work."),
    ("quick", "Quick", "Only secrets and known vulnerabilities. The fastest."),
    ("auto", "Automatic", "Code hardener picks the tools from the languages it finds."),
    ("comprehensive", "Comprehensive", "Adds more code analysis, containers, licences and test "
                                       "tools to the standard checks. For a release."),
    ("security", "Security", "Security tools only: code, packages, secrets, containers, build "
                             "pipelines, and a running site when the project names one."),
    ("supply-chain", "Supply chain", "Packages, licences, container files and the bill of "
                                     "materials."),
    ("ai-security", "AI-written code", "Risks common in generated code: invented packages, copied "
                                       "code, secrets, injection."),
    ("frontend", "Front end", "Accessibility, browser tests and broken links. Most need the "
                              "project's web address."),
    ("api", "API", "API tests. Most need the address of a running service or its OpenAPI file."),
    ("performance", "Performance", "Load tests. They need the address of a running service."),
    ("deep", "Deep", "Comprehensive, and a review by a language model when the project allows it."),
    ("full", "Everything", "Every tool Code hardener has. The slowest."),
)
KIND_KEYS = tuple(key for key, _, _ in KINDS)
KIND_LABELS = {key: label for key, label, _ in KINDS}
DEFAULT_KIND = "standard"
# (key, label, the stylesheet's kind)
SEVERITIES = (("critical", "Critical", "crit"), ("high", "High", "high"),
              ("medium", "Medium", "medium"), ("low", "Low", "low"), ("info", "Info", "info"))
SEVERITY = {key: (label, kind) for key, label, kind in SEVERITIES}
# A scan's status: (label, the look of its tag). The first three are not over.
STATUS = {"pending": ("Waiting", "wait"), "queued": ("Waiting", "wait"),
          "running": ("Running", "run"), "completed": ("Completed", "ok"),
          "failed": ("Failed", "fail"), "cancelled": ("Cancelled", "off")}
ACTIVE = ("pending", "queued", "running")
FINDING_STATUS = {"open": "Open", "fixed": "Fixed", "ignored": "Ignored",
                  "false_positive": "False positive", "deferred": "Deferred"}
TOOL_STATUS = {"success": "Ran", "skipped": "Skipped", "error": "Failed"}
# Code Hardener's reason for a failed scan stands first in errorMessage, "[clone_failed] ...":
# (what happened, what to do). {folder} is the project's folder as the Terminal names it.
_FOLDER = ("Check in the Terminal that {folder} is still there and is a git repository with at "
           "least one commit. Code hardener has no way out to the internet: it scans folders "
           "under /work, not remote repositories")
_BRANCH = "Check in the Terminal that the branch exists in {folder} and has at least one commit"
FAILURES = {
    "clone_failed": ("Code hardener could not read the project's folder.", _FOLDER),
    "fetch_failed": ("Code hardener could not read the newest commits of the project's folder.",
                     _FOLDER),
    "verify_failed": ("Code hardener copied the project's folder and the copy was not complete.",
                      _FOLDER),
    "clean_failed": ("Code hardener could not clear its own copy from the last scan.",
                     f"Scan again. If it fails again, run {INSTALL_COMMAND}, which restarts Code "
                     "hardener and keeps its data"),
    "checkout_failed": ("Code hardener could not switch to the branch.", _BRANCH),
    "invalid_branch": ("The branch name is not one Code hardener accepts.", _BRANCH),
    "commit_checkout_failed": ("Code hardener could not switch to the commit.", _BRANCH),
    "invalid_commit": ("The commit is not one Code hardener accepts.", _BRANCH),
    "invalid_repo_url": ("The project's address is not one Code hardener accepts.",
                         "A project in this stack is a folder under /work. Ask the conductor in "
                         "the Terminal to register the folder again"),
}
OTHER_FAILURE = ("The scan stopped before it finished.",
                 "Scan again. If it stops again, read the log of Code hardener's scanner "
                 "container (docker ps lists it)")
WAITING_FIX = ("Scans run in turn, so another scan may be ahead. If none is running, check that "
               "Code hardener's scanner container is up (docker ps lists it)")
RUNNING_FIX = ("The deep kinds of scan can take hours on a large project. If it does not end, "
               "check that Code hardener's scanner container is up (docker ps lists it) and read "
               "its log. If the log shows no work on this scan, start another")
NOT_LOGGED = ("The scan was not started: its line in the audit log could not be written. Check the "
              "free space of the disk, then start it again.")
UNKNOWN_CHOICE = ("The project or the kind of scan is not one this page offers. Open the page again "
                  "and choose from its lists.")
VIEW_ONLY = ("Code hardener did not start the scan: the dashboard's key may only read. Run "
             f"{INSTALL_COMMAND} in the folder where you installed the stack: it replaces the key "
             "with one that may start scans and keeps everything else.")
UNCONFIRMED = ("Code hardener did not confirm the scan ({why}). It may have started: look at the "
               "list of scans before you start it again.")


TOO_LARGE_FIX = ("Code hardener works, and only this page cannot take an answer of this size. Ask "
                 "for the findings in the Terminal: the conductor there reads them too")


class Trouble(Exception):
    """Code Hardener gave no usable answer. ``state`` is what the page shows in place of it,
    ``why`` the same in one short sentence, for a page that is open and could not refresh.
    ``passing``: it may be over by itself, so asking again helps."""

    def __init__(self, line: str, word: str = "Not reachable", fix: str = DOWN_FIX,
                 absent: bool = False, gone: bool = False, large: bool = False,
                 busy: bool = False, passing: bool = False,
                 why: str = "Code hardener does not answer."):
        super().__init__(line)
        self.line, self.word, self.fix, self.why = line, word, fix, why
        self.absent, self.gone, self.large, self.busy = absent, gone, large, busy
        self.passing = passing or busy

    def state(self, last_good: str) -> dict:
        if self.absent:
            return absent_view(BY_NAME[LIGHT].tool)
        return {"state": "down", "word": self.word, "dot": "red", "line": self.line,
                "last_good": last_good, "fix": self.fix}


def out_of_time(path: str, limit: float) -> Trouble:
    return Trouble(f"{LIGHT}: GET {path} had no answer within {limit:g} s", passing=True)


class NotStarted(Exception):
    """A scan that was not started, or (``unconfirmed``) one nobody can say about."""

    def __init__(self, line: str, unconfirmed: bool = False):
        super().__init__(line)
        self.line, self.unconfirmed = line, unconfirmed


class Starts:
    """At most STARTS scans in STARTS_WINDOW_S, in this process's memory: each one costs
    minutes of work, and Code Hardener counts them against its month."""

    def __init__(self):
        self.times: deque[float] = deque()

    def wait(self, now: float) -> float:
        """0 when another scan may start (and it is counted), else the seconds to wait."""
        while self.times and now - self.times[0] >= STARTS_WINDOW_S:
            self.times.popleft()
        if len(self.times) >= STARTS:
            return max(1.0, STARTS_WINDOW_S - (now - self.times[0]))
        self.times.append(now)
        return 0.0


# --- asking ---------------------------------------------------------------------------------


class Client:
    """Code Hardener's API with this app's key."""

    def __init__(self, store, host: str = HOST, port: int = PORT):
        self.store, self.host, self.port = store, host, port
        self.starts = Starts()

    def secrets(self) -> Redactions:
        return Redactions(self.store.values())

    def _auth(self) -> tuple[tuple[str, str], ...]:
        try:
            return (("Authorization", f"ApiKey {self.store.read(KEY_FILE)}"),)
        except Absent:
            raise Trouble("not installed", absent=True,
                          why="Code hardener is not installed.") from None
        except ProbeError as exc:
            raise Trouble(f"{LIGHT}: the home app's key for Code hardener cannot be used: {exc}",
                          "Key unusable", REPAIR_FIX,
                          why="the dashboard's key for Code hardener cannot be used.") from None

    async def get(self, path: str, **query) -> dict:
        """The envelope of a GET, {"success": true, "data": ...}; Trouble for anything else.
        ``path`` is made here from constants and checked ids; the reason names it alone."""
        target = path + (f"?{urlencode(query)}" if query else "")
        auth = self._auth()
        try:
            status, body = await asyncio.wait_for(
                probes.http_get(self.host, self.port, target, auth, limit=ANSWER_LIMIT), CALL_S)
        except TimeoutError:
            raise out_of_time(path, CALL_S) from None
        except probes.TooLarge:
            raise Trouble(f"{LIGHT}: the answer to GET {path} is too large to show here: more than "
                          f"{ANSWER_LIMIT // (1024 * 1024)} MiB", "Answer too large", TOO_LARGE_FIX,
                          large=True, why="the answer is too large to show.") from None
        except ProbeError as exc:
            raise Trouble(f"{LIGHT}: {exc}", passing=True) from None
        except OSError as exc:
            raise Trouble(f"{LIGHT}: not reachable: {describe(exc)}", passing=True) from None
        finally:
            auth = ()
        if status in (401, 403):
            raise Trouble(f"{LIGHT}: GET {path} answered HTTP {status}: Code hardener refused the "
                          "home app's key", "Refused", REPAIR_FIX,
                          why="Code hardener refused the dashboard's key.")
        if status == 404:
            raise Trouble(f"{LIGHT}: GET {path} answered HTTP 404", gone=True)
        if status == 429:
            raise Trouble(f"{LIGHT}: GET {path} answered HTTP 429: too many requests", "Busy",
                          "Wait a minute, then open this page again", busy=True,
                          why="Code hardener is busy.")
        if status != 200:
            raise Trouble(f"{LIGHT}: GET {path} answered HTTP {status}", passing=status >= 500,
                          why=f"Code hardener answered with an error (HTTP {status}).")
        doc = _parsed(body)
        if doc.get("success") is not True:
            raise unexpected(path)
        return doc

    async def start(self, project: str, kind: str) -> str:
        """Start a scan and return its id. NotStarted says why not, or that it is not known."""
        try:
            auth = self._auth()
        except Trouble as exc:
            raise NotStarted(f"The scan was not started: {exc.line}. {exc.fix}.") from None
        body = json.dumps({"projectId": project, "profile": kind}).encode()
        try:
            status, answer = await asyncio.wait_for(
                probes.http_post(self.host, self.port, SCANS, body, auth, limit=ANSWER_LIMIT,
                                 timeout=START_S), START_S)
        except probes.NotSent as exc:
            raise NotStarted(f"The scan was not started: Code hardener is not reachable ({exc}). "
                             f"{DOWN_FIX}.") from None
        except TimeoutError:
            raise NotStarted(UNCONFIRMED.format(why=f"no answer within {START_S:g} s"),
                             unconfirmed=True) from None
        except (ProbeError, OSError) as exc:
            raise NotStarted(UNCONFIRMED.format(why=describe(exc)), unconfirmed=True) from None
        finally:
            auth = ()
        doc = _parsed(answer)
        if status == 201:
            data = doc.get("data")
            made = data.get("id") if isinstance(data, dict) else None
            if isinstance(made, str) and UUID.fullmatch(made):
                return made
            raise NotStarted(UNCONFIRMED.format(why="its answer named no scan"), unconfirmed=True)
        if status >= 500 or status < 400:
            raise NotStarted(UNCONFIRMED.format(why=f"HTTP {status}"), unconfirmed=True)
        raise NotStarted(_refusal(status, doc))


def _refusal(status: int, doc: dict) -> str:
    """Why POST /api/v1/scans refused, in this page's words. A 403 is the key's permission
    (the envelope's message names it) or the plan's monthly limit (no envelope)."""
    error = doc.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    if status == 403 and isinstance(message, str) and "scans:write" in message:
        return VIEW_ONLY
    limit = doc.get("limit")
    if status == 403 and isinstance(limit, int) and not isinstance(limit, bool):
        return (f"Code hardener did not start the scan: this month's limit of {limit} scans is "
                "used up. It starts again next month.")
    if status in (401, 403):
        return ("Code hardener did not start the scan: it refused the home app's key. "
                f"{REPAIR_FIX}.")
    if status == 404:
        return ("Code hardener did not start the scan: it no longer has this project. Open the "
                "page again to see the projects it has.")
    if status == 429:
        return ("Code hardener did not start the scan: it got too many requests. Wait a minute, "
                "then start it again.")
    return f"Code hardener did not start the scan: it answered HTTP {status}."


def _parsed(body: bytes) -> dict:
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


def unexpected(path: str) -> Trouble:
    return Trouble(f"{LIGHT}: GET {path} did not answer the expected document",
                   why="Code hardener gave an answer this page cannot read.")


# --- checking -------------------------------------------------------------------------------


def uuid(value) -> str:
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise Shape
    return value


def line(value, secrets) -> str:
    """A string of one line; "" for one that is not there."""
    return clean_text(value, secrets) if isinstance(value, str) else ""


def block(value, secrets, limit: int = MAX_BLOCK) -> dict | None:
    """A text of several lines, its line breaks and tabs kept: {"text", "cut"}; None when there
    is none. It is redacted whole before it is cut, so a cut leaves no part of a credential."""
    if not isinstance(value, str) or not value.strip():
        return None
    for form in secrets.forms:
        value = value.replace(form, REDACTED)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = "".join(c if c in "\n\t" or unicodedata.category(c) not in
                    ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") else " " for c in value[:limit * 2])
    for form in secrets.forms:
        value = value.replace(form, REDACTED)
    value = value.strip("\n").rstrip()
    return {"text": value[:limit], "cut": len(value) > limit} if value.strip() else None


def number(value) -> int:
    """A count or a line number; 0 for one that is not there."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def count(value) -> int | None:
    """A count, 0 included; None for one that is not there, which is never shown as 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def seconds(value) -> float | None:
    """A time of Code Hardener's as seconds since 1970; None when it has none."""
    return order(value) if isinstance(value, str) and value else None


def span(length: float) -> str:
    """45 s, 1 min 30 s, 2 h 5 min."""
    n = max(0, int(length))
    if n < 60:
        return f"{n} s"
    if n < 3600:
        return f"{n // 60} min {n % 60} s" if n % 60 else f"{n // 60} min"
    return f"{n // 3600} h {n % 3600 // 60} min"


def folder(address) -> str | None:
    """A project's folder as the Terminal names it: Code Hardener's file:///host-code/<x> is
    this stack's /work/<x>. None for any other address."""
    m = re.match(r"file:///host-code/([A-Za-z0-9._/-]{1,200})", address) \
        if isinstance(address, str) else None
    return f"/work/{m.group(1)}" if m else None


def paged(meta, page: int, here) -> dict | None:
    """The page links of a list; None when it has one page. ``here`` makes a page's address."""
    pages = number(meta.get("totalPages")) if isinstance(meta, dict) else 0
    if pages < 2 and page == 1:
        return None
    return {"page": page, "pages": max(pages, 1), "back": here(min(page, pages + 1) - 1)
            if page > 1 else None, "next": here(page + 1) if page < pages else None}


def page_of(query) -> int:
    asked = query.get("page", "1")
    return max(1, int(asked)) if re.fullmatch(r"[0-9]{1,5}", asked) else 1


def rows_of(doc: dict) -> list:
    if not isinstance(doc.get("data"), list) or not all(isinstance(r, dict) for r in doc["data"]):
        raise Shape
    return doc["data"]


def address(scan: str, severity: str = "", status: str = "open", page: int = 1) -> str:
    query = {"scan": scan}
    if severity:
        query["severity"] = severity
    if status != "open":
        query["status"] = status
    if page > 1:
        query["page"] = str(page)
    return f"{PAGE}?{urlencode(query)}"


# --- the views ------------------------------------------------------------------------------


def looked(item: dict) -> bool:
    """Whether a tool of the scan ran to its end: without one, "0 findings" measures nothing.
    Code Hardener itself sends 0 for a count it does not have."""
    tools = item.get("scannerResults")
    if isinstance(tools, list):
        return any(isinstance(tool, dict) and tool.get("status") == "success" for tool in tools)
    return number(item.get("toolsExecuted")) > 0


def scan_row(item: dict, secrets) -> dict:
    """What a list and a scan's own view both show of a scan."""
    ident, status, kind = uuid(item.get("id")), item.get("status"), item.get("scanType")
    label, look = STATUS.get(status, (line(status, secrets) or "Unknown", "off"))
    counts = item.get("findingsCount")
    counts = {key: count(counts.get(key)) if isinstance(counts, dict) else None
              for key, _, _ in SEVERITIES}
    if status != "completed":
        # What it kept so far is a number; what it did not reach is not 0.
        counts = {key: n or None for key, n in counts.items()}
    elif not any(counts.values()) and not looked(item):
        counts = dict.fromkeys(counts)
    measured = None not in counts.values()
    return {"id": ident, "href": address(ident), "project": line(item.get("projectName"), secrets)
            or "(no name)", "status": label, "look": look, "active": status in ACTIVE,
            "kind": KIND_LABELS.get(kind) or line(kind, secrets), "counts": counts,
            "when": moment(item.get("createdAt")), "over": status == "completed",
            "measured": measured, "found": plural(sum(counts.values()), "open finding",
                                                  "open findings") if measured else NOT_MEASURED,
            "worst": [(SEVERITY[key][0].lower(), SEVERITY[key][1], counts[key])
                      for key in ("critical", "high") if counts[key]]}


async def scans_in_parts(client: Client, page: int, whole: Trouble, until: float) -> dict:
    """A page of the list whose answer was too large (``whole``): the same scans in parts of
    SCANS_A_PART, and those of a part too large again one by one. One after the other, so one
    answer at a time is in memory. A part that fails for now is left out and the next one is
    asked for, but after a 429 no more are; any other trouble, a refused key say, is the whole
    list's. It stops at ``until`` (the event loop's time). {"data", "meta", "left_out",
    "missing", "cause"}: how many were too large, how many were not read for another reason (0
    when not known), and that reason, "" when there is none. Trouble when no scan was read."""
    first, rows, total, left_out = (page - 1) * SCANS_A_PAGE, {}, None, 0
    late, failed = False, None

    async def part(at: int, size: int) -> bool:
        """False for a part too large to read."""
        nonlocal total, failed
        try:
            doc = await client.get(SCANS, page=at // size + 1, limit=size)
        except Trouble as exc:
            if exc.passing:
                failed = failed or exc
                if exc.busy:
                    raise
            elif not exc.large:
                raise
            return not exc.large
        meta = doc.get("meta")
        total = number(meta.get("total")) if isinstance(meta, dict) else total
        # By id: a scan that starts meanwhile moves the others down by one.
        rows.update((uuid(item.get("id")), item) for item in rows_of(doc))
        return True

    try:
        async with asyncio.timeout_at(until):
            for at in range(first, first + SCANS_A_PAGE, SCANS_A_PART):
                if total is not None and at >= total:
                    break
                if not await part(at, SCANS_A_PART):
                    for one in range(at, at + SCANS_A_PART):
                        if total is None or one < total:
                            left_out += not await part(one, 1)
    except TimeoutError:
        late = True
    except Trouble as exc:
        if not exc.busy:
            raise
    causes = [f"not all of it arrived within {LIST_S:g} s"] if late else []
    if failed:
        causes.append(failed.line.removeprefix(f"{LIGHT}: "))
    if not rows:
        if not causes:
            raise whole
        if left_out:
            causes.insert(0, f"{plural(left_out, 'scan is', 'scans are')} too large to show")
        raise Trouble(f"{LIGHT}: the list is too large to read at once, and no scan could be read "
                      f"in parts: {'; '.join(causes)}", passing=True)
    here = min(SCANS_A_PAGE, max(0, (total or 0) - first))
    return {"data": list(rows.values()), "left_out": left_out, "cause": "; ".join(causes),
            "missing": max(0, here - len(rows) - left_out),
            "meta": {"totalPages": -(-(total or 0) // SCANS_A_PAGE)}}


async def index_view(client: Client, query, project: str, kind: str) -> dict:
    """The page's two lists, asked at once: the projects for the form and the scans. A list
    that cannot be read is said in its place; the other still shows. All of it takes at most
    LIST_S: the time of the first answer, which was too large, counts too."""
    page = page_of(query)
    until = asyncio.get_running_loop().time() + LIST_S

    async def attempt(path: str, build, **asked):
        try:
            try:
                doc = await client.get(path, **asked)
            except Trouble as exc:
                if path != SCANS or not exc.large:
                    raise
                doc = await scans_in_parts(client, page, exc, until)
            return build(doc)
        except Trouble as exc:
            return exc
        except (Shape, TypeError, ValueError):
            return unexpected(path)

    secrets = client.secrets()

    def projects(doc: dict) -> dict:
        rows = []
        for item in rows_of(doc):
            name, where = line(item.get("name"), secrets) or "(no name)", None
            if folder(item.get("repositoryUrl")):
                where = line(folder(item["repositoryUrl"]), secrets)
            rows.append({"id": uuid(item.get("id")), "label": f"{name} ({where})" if where
                         else name})
        rows.sort(key=lambda row: row["label"].lower())
        meta = doc.get("meta")
        total = number(meta.get("total")) if isinstance(meta, dict) else len(rows)
        return {"rows": rows, "more": max(0, total - len(rows))}

    def scans(doc: dict) -> dict:
        left_out, missing = number(doc.get("left_out")), number(doc.get("missing"))
        return {"rows": [scan_row(item, secrets) for item in rows_of(doc)],
                "unlisted": f"{plural(left_out, 'scan', 'scans')} on this page "
                            f"{'is' if left_out == 1 else 'are'} too large to list. "
                            f"{TOO_LARGE_FIX}." if left_out else "",
                "late": f"This list is not complete: "
                        f"{plural(missing, 'scan', 'scans') if missing else 'some scans'} on this "
                        f"page could not be read ({doc['cause']}). Open the page again in a "
                        "minute to ask for them." if doc.get("cause") else "",
                "pages": paged(doc.get("meta"), page, lambda n: f"{PAGE}?page={n}")}

    choices, listed = await asyncio.gather(
        attempt(PROJECTS, projects, page=1, limit=MAX_PROJECTS),
        attempt(SCANS, scans, page=page, limit=SCANS_A_PAGE))
    return {"projects": None if isinstance(choices, Trouble) else choices,
            "projects_trouble": choices if isinstance(choices, Trouble) else None,
            "scans": None if isinstance(listed, Trouble) else listed,
            "scans_trouble": listed if isinstance(listed, Trouble) else None,
            "kinds": KINDS, "project": project, "kind": kind or DEFAULT_KIND}


def steps_of(item: dict, now: float) -> list[dict]:
    """Waiting, Running, Result: which one the scan is in, and how long each took. Code Hardener
    gives a status and three times; nothing here is estimated."""
    status = item.get("status")
    made, began, ended = (seconds(item.get(key)) for key in ("createdAt", "startedAt",
                                                              "completedAt"))
    if made is None:
        raise Shape
    waited = {"name": "Waiting", "state": "done",
              "note": f"for {span(began - made)}" if began is not None else ""}
    ran = {"name": "Running", "state": "done",
           "note": f"for {span(ended - began)}" if None not in (began, ended) else ""}
    result = {"name": "Result", "state": "todo", "note": ""}
    if status in ("pending", "queued"):
        waited.update(state="current", note=f"for {span(now - made)}")
        ran.update(state="todo", note="")
    elif status == "running":
        ran.update(state="current",
                   note=f"for {span(now - began)}" if began is not None else "")
    elif status == "completed":
        result.update(state="done", note=moment(item["completedAt"]) if ended is not None else "")
    else:
        stopped = ran if began is not None else waited
        if began is None:
            ran.update(state="todo", note="")
        stopped["state"] = "stopped"
        result.update(name=STATUS.get(status, ("Stopped", ""))[0], state="stopped",
                      note=moment(item["completedAt"]) if ended is not None else "")
    return [waited, ran, result]


def failure_of(item: dict, secrets) -> dict:
    """Why a scan failed: in plain words, what to do, and Code Hardener's own message."""
    message = item.get("errorMessage")
    said = block(message, secrets, 1000)
    if said is None:
        return {"line": "The scan failed and Code hardener gave no reason.",
                "fix": OTHER_FAILURE[1], "said": None}
    reason = re.match(r"\[([a-z_]{1,40})\]", said["text"])
    text, fix = FAILURES.get(reason.group(1) if reason else "", OTHER_FAILURE)
    named = re.search(r"file:///host-code/[A-Za-z0-9._/-]+", said["text"])
    where = folder(named.group(0)) if named else None
    return {"line": text, "fix": fix.format(folder=where or "the project's folder"), "said": said}


def tools_of(item: dict, secrets) -> dict | None:
    """The tools of a scan by how they ended: a skipped or failed tool looked at nothing."""
    tools = item.get("scannerResults")
    if not isinstance(tools, list):
        return None
    rows = []
    for tool in tools[:MAX_TOOLS]:
        if not isinstance(tool, dict):
            raise Shape
        status = tool.get("status")
        why = tool.get("error") if status == "error" else tool.get("skipReason")
        found = count(tool.get("findingsCount"))
        rows.append({"name": line(tool.get("scanner"), secrets), "status": status,
                     "word": TOOL_STATUS.get(status, "Unknown"),
                     "note": line(why, secrets) if status != "success" else
                     NOT_MEASURED if found is None else
                     plural(found, "open finding", "open findings")})
    rank = {"error": 0, "skipped": 1, "success": 2}
    rows.sort(key=lambda row: (rank.get(row["status"], 0), row["name"]))
    totals = [f"{n} {word}" for key, word in (("success", "ran"), ("skipped", "skipped"),
                                               ("error", "failed"))
              if (n := sum(row["status"] == key for row in rows))]
    return {"rows": rows, "line": ", ".join(totals),
            "failed": any(row["status"] == "error" for row in rows)} if rows else None


def place(item: dict, secrets) -> str:
    """file:line, file, or ""."""
    path, at = line(item.get("filePath"), secrets), number(item.get("lineNumber"))
    return f"{path}:{at}" if path and at else path


def late_of(item: dict, now: float) -> dict | None:
    """The hint for a scan that waits or runs longer than usual."""
    if item.get("status") in ("pending", "queued") \
            and now - order(item["createdAt"]) > WAITS_LONG_S:
        return {"line": "This scan has waited longer than usual.", "fix": f"{WAITING_FIX}."}
    if item.get("status") == "running" \
            and now - order(item.get("startedAt") or item["createdAt"]) > RUNS_LONG_S:
        return {"line": "This scan has run longer than usual.", "fix": f"{RUNNING_FIX}."}
    return None


def scan_result(item: dict, secrets, now: float) -> dict:
    """What only a scan's own view shows of it."""
    score, coverage = item.get("score"), item.get("coverage")
    level = LEVELS.get(item.get("qualityLevel"))
    rated = isinstance(score, (int, float)) and not isinstance(score, bool) \
        and 0 <= score <= SCORE_MAX and level is not None and looked(item)
    capped = isinstance(coverage, dict) and coverage.get("ceilingApplied") is True
    tools = tools_of(item, secrets)
    return {
        "project_id": uuid(item.get("projectId")), "steps": steps_of(item, now),
        "kind_key": item.get("scanType") if item.get("scanType") in KIND_KEYS else DEFAULT_KIND,
        "branch": line(item.get("branch"), secrets),
        "commit": line(item.get("commit"), secrets)[:12],
        "score": f"{round(score)} of {SCORE_MAX}" if rated else "not scored",
        "level": level if rated else None,
        "capped": line(coverage.get("explanation"), secrets) if capped and rated else "",
        "partial": rated and tools is not None and tools["failed"],
        "tools": tools,
        "failure": failure_of(item, secrets) if item.get("status") == "failed" else None,
        "late": late_of(item, now)}


async def scan_view(client: Client, ident: str, query, now: float) -> dict:
    """One scan: its step, its result or why it failed, and its findings under the filters.
    A scan whose own answer is too large to read (``unread``) still has its findings listed:
    they come in pages. Nobody can say then whether it is over, so it counts as ``active``.
    ``busy`` makes the script ask on, and less often; ``why`` is what it says meanwhile."""
    path, item, unread = f"{SCANS}/{ident}", None, None
    try:
        item = (await client.get(path)).get("data")
    except Trouble as exc:
        if not exc.large:
            raise
        unread = exc
    secrets = client.secrets()
    severity = query.get("severity", "")
    severity = severity if severity in SEVERITY else ""
    status = "all" if query.get("status") == "all" else "open"
    page = page_of(query)
    try:
        if unread is not None:
            view = {"project": "This scan", "status": "not read", "active": True, "over": True,
                    "measured": False, "counts": dict.fromkeys(SEVERITY)}
        elif not isinstance(item, dict):
            raise Shape
        else:
            view = scan_row(item, secrets) | scan_result(item, secrets, now)
    except (Shape, TypeError, ValueError):
        raise unexpected(path) from None
    view.update(unread=unread, busy=unread is not None, why="",
                uncounted="not read" if unread else NOT_MEASURED)
    view["here"] = address(ident, severity, status, page)
    view["filters"] = [{"label": label, "kind": kind, "count": view["counts"][key],
                        "current": key == severity,
                        "href": address(ident, "" if key == severity else key, status)}
                       for key, label, kind in SEVERITIES]
    view.update(severity=severity, status_filter=status, findings=None, findings_trouble=None,
                open_href=address(ident, severity), all_href=address(ident, severity, "all"),
                every_href=address(ident, "", status))
    # A scan that is not over has no findings yet, and a failed one only what it kept.
    if not view["over"] and not any(view["counts"].values()):
        return view
    asked = {"status": status, "page": page, "limit": FINDINGS_A_PAGE}
    if severity:
        asked["severity"] = severity
    try:
        found = await client.get(f"{path}/findings", **asked)
        rows = []
        for one in rows_of(found):
            label, kind = SEVERITY.get(one.get("severity"), ("Unknown", "info"))
            state = one.get("status")
            rows.append({"href": f"{PAGE}?finding={uuid(one.get('id'))}", "severity": label,
                         "kind": kind, "title": line(one.get("title"), secrets) or "(no title)",
                         "place": place(one, secrets), "tool": line(one.get("scanner"), secrets),
                         "status": FINDING_STATUS.get(state, line(state, secrets))
                         if state != "open" else ""})
        meta = found.get("meta")
        view["findings"] = {
            "rows": rows, "total": number(meta.get("total")) if isinstance(meta, dict) else
            len(rows), "pages": paged(meta, page,
                                      lambda n: address(ident, severity, status, n))}
    except Trouble as exc:
        view["findings_trouble"] = exc
        if exc.passing:
            view.update(busy=True, why=exc.why)
    except (Shape, TypeError, ValueError):
        view["findings_trouble"] = unexpected(f"{path}/findings")
    return view


async def finding_view(client: Client, ident: str) -> dict:
    """One finding, with everything Code Hardener says that helps to judge and to fix it."""
    path = f"{FINDINGS}/{ident}"
    doc = await client.get(path)
    secrets = client.secrets()
    item = doc.get("data")
    try:
        if not isinstance(item, dict):
            raise Shape
        scan = uuid(item.get("scanId"))
        label, kind = SEVERITY.get(item.get("severity"), ("Unknown", "info"))
        state, score = item.get("status"), item.get("cvssScore")
        try:
            rating = float(score) if isinstance(score, (int, float, str)) \
                and not isinstance(score, bool) else 0.0
        except ValueError:
            rating = 0.0
        package = " ".join(filter(None, (line(item.get("packageName"), secrets),
                                         line(item.get("packageVersion"), secrets))))
        facts = [("Found by", line(item.get("scanner"), secrets)),
                 ("Rule", line(item.get("ruleId"), secrets)),
                 ("Weakness", line(item.get("cwe"), secrets)),
                 ("OWASP", line(item.get("owaspCategory"), secrets)),
                 ("CVSS", f"{rating:.1f}" if 0 < rating <= 10 else ""),
                 ("Package", package),
                 ("Found", moment(item["createdAt"]) if item.get("createdAt") else "")]
        links = item.get("references")
        links = links if isinstance(links, list) else []
        return {
            "title": line(item.get("title"), secrets) or "(no title)", "severity": label,
            "kind": kind, "status": FINDING_STATUS.get(state, line(state, secrets) or "Unknown"),
            "open": state == "open", "scan_href": address(scan),
            "project": line(item.get("projectName"), secrets),
            "file": line(item.get("filePath"), secrets), "line": number(item.get("lineNumber")),
            "facts": [fact for fact in facts if fact[1]],
            "description": block(item.get("description"), secrets),
            "simple": block(item.get("descriptionSimple"), secrets),
            "risk": block(item.get("riskExplanation"), secrets),
            "code": block(item.get("codeSnippet"), secrets),
            "fix": block(item.get("fixDescription"), secrets),
            "fix_code": block(item.get("fixCode"), secrets),
            "action": block(item.get("actionRequired"), secrets),
            "links": [text for link in links[:MAX_LINKS] if (text := line(link, secrets))],
            "dismissed": block(item.get("dismissedComment"), secrets, 1000)
            or block(item.get("dismissedReason"), secrets, 1000)}
    except (Shape, TypeError, ValueError):
        raise unexpected(path) from None


async def chosen_view(client: Client, query, last_good: str,
                      now: float | None = None) -> tuple[str, dict, int]:
    """The view of ?scan=<id> or ?finding=<id>: (template, its values, HTTP status)."""
    now = time.time() if now is None else now
    what = "finding" if "finding" in query else "scan"
    ident = query.get(what, "")
    if not UUID.fullmatch(ident):
        return "codehardener_gone.html", {"what": what, "trouble": None}, 404
    try:
        if what == "finding":
            return "codehardener_finding.html", {"f": await finding_view(client, ident)}, 200
        return "codehardener_scan.html", {"s": await scan_view(client, ident, query, now)}, 200
    except Trouble as exc:
        if exc.gone:
            return "codehardener_gone.html", {"what": what, "trouble": None}, 404
        return ("codehardener_gone.html", {"what": what, "trouble": exc.state(last_good),
                                          "why": exc.why},
                429 if exc.busy else 503)
