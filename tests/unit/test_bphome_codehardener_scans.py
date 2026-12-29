"""The Code hardener view as a tool: start a scan, follow it, list its findings, open one.

A local HTTP server stands in for Code Hardener v0.2.2's API: its routes, envelopes, error
bodies, status codes and the order of its checks (permission, rate limit, monthly limit, body,
project) are those of backend/src/routes/scans.routes.ts and the scans, findings and projects
controllers. No Code Hardener is contacted.

Pinned here: what the page asks and shows; that starting a scan is a form post with this
session's token, limited and logged; that the key is in no page, header or log line; that all
text from a scan is escaped; and what the page says when Code Hardener is not there, does not
answer, refuses the key, or could not read the project's folder.
"""

from __future__ import annotations

import asyncio
import copy
import html as htmllib
import http.server
import io
import json
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bphome import app as home_app  # noqa: E402
from bphome import codehardener, projectstatus  # noqa: E402
from bphome.collector import Collector  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from bphome.store import StoreError  # noqa: E402
from test_bphome import cheap_hasher, example_admin, open_gate  # noqa: E402

KEY = "ah_0a1b2c3d_" + "K" * 40 + "EXAMPLE"
ORIGIN = "http://bphome:8180"
ADMIN = example_admin().admin_id
P1 = "11111111-1111-4111-8111-111111111111"
P2 = "22222222-2222-4222-8222-222222222222"
S_DONE = "aaaaaaaa-0000-4000-8000-000000000001"
S_FAILED = "aaaaaaaa-0000-4000-8000-000000000002"
S_RUN = "aaaaaaaa-0000-4000-8000-000000000003"
S_NEW = "aaaaaaaa-0000-4000-8000-000000000009"
F1 = "bbbbbbbb-0000-4000-8000-000000000001"
F2 = "bbbbbbbb-0000-4000-8000-000000000002"
CSRF = re.compile(r'<input type="hidden" name="csrf" value="([A-Za-z0-9_-]{43})">')
NONE = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
CLONE_FAILED = ("[clone_failed] Failed to clone file:///host-code/ledger-sync (branch main): "
                "fatal: could not read from remote repository")
KINDS = ("auto", "quick", "standard", "comprehensive", "security", "api", "performance",
         "frontend", "supply-chain", "ai-security", "full", "deep")


def project(pid: str, name: str, **extra) -> dict:
    return {"id": pid, "name": name, "description": None,
            "repositoryUrl": f"file:///host-code/{name}", "repositoryProvider": "local",
            "defaultBranch": "main", "lastScanId": None, "lastScanAt": None, "lastScore": None,
            "lastQualityLevel": None, "lastScoreCoverage": None, "lastScoreNotice": None,
            "targetUrl": None, "containerImage": None, "openapiSpecPath": None, "scanCount": 1,
            "openFindings": 0, "createdAt": "2026-11-20T10:00:00.000Z",
            "updatedAt": "2026-11-20T10:00:00.000Z", "recentScans": [], **extra}


def scan(sid: str, pid: str, name: str, status: str, **extra) -> dict:
    return {"id": sid, "projectId": pid, "projectName": name, "status": status,
            "scanType": "standard", "score": None, "scoreRaw": None, "qualityLevel": None,
            "riskLevel": None, "coverage": None, "findingsCount": dict(NONE),
            "openActionable": 0, "openInformational": 0, "toolsExecuted": 0, "duration": None,
            "branch": "main", "commit": None, "errorMessage": None, "triggeredBy": "manual",
            "startedAt": None, "completedAt": None, "createdAt": "2026-11-30T08:50:00.000Z",
            "findingsSummary": None, **extra}


def finding(fid: str, severity: str, title: str, **extra) -> dict:
    return {"id": fid, "scanId": S_DONE, "severity": severity, "title": title,
            "description": "SQL is built from request text.", "descriptionSimple": None,
            "filePath": "src/db.py", "lineNumber": 42, "columnNumber": 7, "endLine": 42,
            "endColumn": 60, "codeSnippet": "rows = db.execute(q)", "scanner": "opengrep",
            "ruleId": "python.sql.injection", "status": "open", "cwe": "CWE-89",
            "owaspCategory": "A03:2021", "fixAvailable": True, "fixDescription": "Bind it.",
            "actionRequired": None, "riskExplanation": None, "metadata": {},
            "dismissedReason": None, "dismissedAt": None,
            "createdAt": "2026-11-30T08:55:00.000Z", "updatedAt": "2026-11-30T08:55:00.000Z",
            **extra}


FINDINGS = [
    finding(F1, "critical", "SQL <script>alert(1)</script> injection"),
    finding(F2, "low", "Long line", status="false_positive", filePath="", lineNumber=0,
            dismissedReason="style only"),
]
DETAIL = finding(
    F1, "critical", "SQL <script>alert(1)</script> injection",
    description="First line.\n\nSecond <img src=x onerror=alert(1)> line.",
    codeSnippet="def find(name):\n    q = \"SELECT '\" + name + \"'\"\n    rows = db.execute(q)",
    fixDescription="Use a bound parameter.", fixCode="db.execute(q, (name,))",
    cvssScore=9.8, cvssVector="CVSS:3.1/AV:N", packageName=None, packageVersion=None,
    packageType=None, references=["https://example.org/cwe-89", "javascript:alert(1)"],
    exploitability=None, reachable=None, dataflowMatch=None, llmVerified=None,
    projectId=P1, projectName="atlas-api", scanTrigger="manual", dismissedBy=None,
    dismissedComment=None, modelAnchors=None)


def error(code: str, message: str) -> dict:
    return {"success": False, "error": {"code": code, "message": message}}


class Api:
    """What the stand-in holds, and what it was asked."""

    def __init__(self):
        self.permissions = {"projects:read", "scans:read", "scans:write", "findings:read",
                            "dashboard:read"}
        self.projects = [project(P1, "atlas-api"), project(P2, "ledger-sync")]
        self.scans = {
            S_DONE: scan(S_DONE, P1, "atlas-api", "completed", score=612, scoreRaw=612,
                         qualityLevel="moderate", findingsCount={**NONE, "critical": 1},
                         openActionable=1, toolsExecuted=3, duration=95,
                         startedAt="2026-11-30T08:50:05.000Z",
                         completedAt="2026-11-30T08:51:40.000Z",
                         coverage={"evaluated": True, "totalScanners": 12, "executedCount": 10,
                                   "notApplicableCount": 0, "gapCount": 1, "gaps": [],
                                   "ceiling": 900, "ceilingApplied": True,
                                   "scoreBeforeCeiling": 950,
                                   "explanation": "Capped: one analyzer did not run."},
                         scannerResults=[
                             {"scanner": "opengrep", "status": "success", "findingsCount": 1,
                              "duration": 4000},
                             {"scanner": "ruff", "status": "skipped", "findingsCount": 0,
                              "duration": 0, "skipReason": "no Python files"},
                             {"scanner": "trivy", "status": "error", "findingsCount": 0,
                              "duration": 10, "error": "database <b>download</b> failed"}]),
            S_FAILED: scan(S_FAILED, P2, "ledger-sync", "failed", errorMessage=CLONE_FAILED,
                           createdAt="2026-11-29T08:00:00.000Z",
                           startedAt="2026-11-29T08:00:02.000Z",
                           completedAt="2026-11-29T08:00:04.000Z"),
            S_RUN: scan(S_RUN, P1, "atlas-api", "running", scanType="security",
                        createdAt="2026-11-30T08:58:00.000Z",
                        startedAt="2026-11-30T08:58:30.000Z")}
        self.findings = copy.deepcopy(FINDINGS)
        self.detail = {F1: copy.deepcopy(DETAIL)}
        self.seen: list[tuple[str, str, str | None, dict | None]] = []
        self.override: dict[str, tuple[int, object]] = {}   # GET path -> answer
        self.create: tuple[int, dict] | None = None
        self.delay_post = 0.0
        self.recent = [{"id": S_DONE, "projectName": "cached-name", "status": "completed",
                        "qualityLevel": "good", "findingsCount": NONE,
                        "createdAt": "2026-11-30T08:50:00.000Z"}]

    def posts(self) -> list:
        return [entry for entry in self.seen if entry[0] == "POST"]

    def handle(self, method: str, target: str, auth: str | None, body: dict | None):
        self.seen.append((method, target, auth, body))
        url = urlsplit(target)
        path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        if path == "/health":
            return 200, {"success": True, "data": {"status": "healthy"}}
        if auth != f"ApiKey {KEY}":
            return 401, error("UNAUTHORIZED", "Invalid API key")
        if method == "GET" and path in self.override:
            return self.override[path]
        need = ("scans:write" if method == "POST" else
                "dashboard:read" if path.startswith("/api/v1/dashboard") else
                "projects:read" if path.startswith("/api/v1/projects") else
                "findings:read" if path.startswith("/api/v1/findings") else "scans:read")
        if need not in self.permissions:
            return 403, error("FORBIDDEN", f"API key lacks the required permission: {need}")
        if method == "POST" and path == "/api/v1/scans":
            time.sleep(self.delay_post)
            if self.create is not None:
                return self.create
            if body.get("profile") not in KINDS:
                return 422, error("VALIDATION_ERROR", "Validation failed")
            if body["projectId"] not in {p["id"] for p in self.projects}:
                return 404, error("NOT_FOUND", "Project not found")
            made = scan(S_NEW, body["projectId"], "atlas-api", "pending",
                        scanType=body["profile"], createdAt="2026-11-30T09:00:00.000Z")
            self.scans[S_NEW] = made
            return 201, {"success": True, "data": made}
        if path == "/api/v1/dashboard/summary":
            return 200, {"success": True, "data": {
                "qualityScore": 612, "qualityScoreLevel": "moderate", "projectCount": 2,
                "openFindings": {**NONE, "critical": 1, "total": 1}, "scansThisMonth": 3,
                "recentScans": self.recent}}
        if path == "/api/v1/projects":
            return self.listed(self.projects, query)
        if path == "/api/v1/scans":
            return self.listed(sorted(self.scans.values(), key=lambda s: s["createdAt"],
                                      reverse=True), query)
        m = re.fullmatch(r"/api/v1/scans/([0-9a-f-]{36})(/findings)?", path)
        if m:
            if m.group(1) not in self.scans:
                return 404, error("NOT_FOUND", "Scan not found")
            if not m.group(2):
                return 200, {"success": True, "data": self.scans[m.group(1)]}
            return self.listed([f for f in self.findings
                                if query.get("status", "open") in ("all", f["status"])
                                and query.get("severity", f["severity"]) == f["severity"]], query)
        m = re.fullmatch(r"/api/v1/findings/([0-9a-f-]{36})", path)
        if m and m.group(1) in self.detail:
            return 200, {"success": True, "data": self.detail[m.group(1)]}
        return 404, error("NOT_FOUND", "Finding not found")

    @staticmethod
    def listed(rows: list, query: dict):
        page, limit = int(query.get("page", 1)), int(query.get("limit", 20))
        return 200, {"success": True, "data": rows[(page - 1) * limit:page * limit],
                     "meta": {"page": page, "limit": limit, "total": len(rows),
                              "totalPages": -(-len(rows) // limit)}}


@pytest.fixture
def api():
    stand_in = Api()

    class Handler(http.server.BaseHTTPRequestHandler):
        def go(self):
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length) if length else b""
            if raw:
                assert self.headers.get("content-type") == "application/json"
            status, doc = stand_in.handle(self.command, self.path,
                                          self.headers.get("authorization"),
                                          json.loads(raw) if raw else None)
            body = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:   # the time-out test hangs up first
                pass

        do_GET = do_POST = go

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stand_in.port = server.server_address[1]
    yield stand_in
    server.shutdown()
    server.server_close()


def dead_port() -> int:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    server.server_close()
    return server.server_address[1]


class Site:
    """The app, signed in, with Code hardener's source and its client against ``port``."""

    def __init__(self, tmp_path: Path, port: int, key: str | None = KEY):
        from bphome import codehardener_scans
        self.module = codehardener_scans
        self.t = 1_796_029_200.0   # 2026-11-30T09:00:00Z
        self.data = Path(tempfile.mkdtemp(dir=tmp_path))
        secrets = self.data / "secrets"
        secrets.mkdir()
        if key is not None:
            (secrets / codehardener.KEY_FILE).write_text(key + "\n")
            (secrets / codehardener.KEY_FILE).chmod(0o640)
        store = SecretStore(secrets)
        cache = codehardener.CodeHardenerCache()
        source = codehardener.codehardener_source(store, cache, clock=self.now,
                                                  host="127.0.0.1", port=port)
        self.collector = Collector([source], store, clock=self.now)
        self.scans = codehardener_scans.Client(store, "127.0.0.1", port)
        self.stream = io.StringIO()
        self.app = home_app.create_app(
            self.collector, clock=self.now, start_collector=False, project=ProjectCache(),
            codehardener=cache, scans=self.scans, gate=open_gate(self.data),
            hasher=cheap_hasher(), audit_stream=self.stream)
        self.client = TestClient(self.app, base_url=ORIGIN)
        self.client.cookies.set("bp_session", self.app.state.sessions.issue(ADMIN, self.now()))
        self.round()

    def now(self) -> float:
        return self.t

    def round(self) -> None:
        asyncio.run(self.collector.run_round())

    def get(self, query: str = "", status: int = 200) -> str:
        r = self.client.get("/codehardener" + query, follow_redirects=False)
        assert r.status_code == status, r.text
        assert KEY not in r.text and KEY not in json.dumps(dict(r.headers))
        return r.text[r.text.index('<main id="main"'):r.text.index("</main>")]

    def token(self) -> str:
        page = self.get()
        return CSRF.search(page).group(1)

    def start(self, project: str = P1, kind: str = "standard", token: str | None = None,
              origin: str = ORIGIN, **extra):
        token = token if token is not None else self.token()
        r = self.client.post("/codehardener/scan", follow_redirects=False,
                             headers={"origin": origin},
                             data={"csrf": token, "project": project, "kind": kind, **extra})
        assert KEY not in r.text and KEY not in json.dumps(dict(r.headers))
        return r

    def events(self) -> list[str]:
        assert KEY not in self.stream.getvalue()
        return [re.sub(r"^\S+ bphome (.*) ip=\S+$", r"\1", line)
                for line in self.stream.getvalue().splitlines()]


@pytest.fixture
def site(tmp_path, api):
    return Site(tmp_path, api.port)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


# --- the page -----------------------------------------------------------------------------


def test_the_page_offers_the_projects_and_the_kinds_code_hardener_has(site):
    page = site.get()
    form = re.search(r'<form method="post" action="/codehardener/scan" class="form">(.*?)</form>',
                     page, re.S).group(1)
    assert CSRF.search(form)
    projects = re.search(r'<select id="scan-project" name="project".*?</select>', form,
                         re.S).group(0)
    assert re.findall(r'<option value="([^"]+)"', projects) == [P1, P2]
    # The folder is shown as the Terminal names it, not as the scanner mounts it.
    assert "atlas-api (/work/atlas-api)" in projects
    kinds = re.search(r'<select id="scan-kind" name="kind".*?</select>', form, re.S).group(0)
    assert set(re.findall(r'<option value="([^"]+)"', kinds)) == set(KINDS)
    assert '<option value="standard" selected>' in kinds
    assert ">Start scan</button>" in form


def test_the_page_lists_the_scans_newest_first_each_opening_its_own_view(site):
    page = site.get()
    rows = re.findall(r'<li class="scan"[^>]*>(.*?)</li>', page, re.S)
    assert [re.search(r'href="([^"]+)"', r).group(1) for r in rows] == [
        f"/codehardener?scan={sid}" for sid in (S_RUN, S_DONE, S_FAILED)]
    assert "Running" in words(rows[0]) and "Security" in words(rows[0])
    assert "Completed" in words(rows[1]) and "1 open finding" in words(rows[1])
    assert "Failed" in words(rows[2]) and "ledger-sync" in words(rows[2])
    assert "cached-name" not in page


def test_a_list_of_scans_longer_than_a_page_is_paged(site, api):
    for n in range(60):
        sid = f"cccccccc-0000-4000-8000-{n:012x}"
        api.scans[sid] = scan(sid, P1, f"many-{n:02d}", "completed",
                              createdAt=f"2026-10-01T00:{n:02d}:00.000Z")
    first = site.get()
    assert 'href="/codehardener?page=2"' in first and "Page 1 of 7" in words(first)
    last = site.get("?page=7")
    assert "many-00" in last and "page=8" not in last and "page=6" in last
    assert "Page 1 of 7" in words(site.get("?page=x"))


def test_no_project_yet_says_how_one_gets_there_and_offers_no_form(site, api):
    api.projects = []
    page = site.get()
    assert "/codehardener/scan" not in page
    assert "no project yet" in words(page) and "Terminal" in words(page)


def test_a_list_that_cannot_be_read_is_said_and_the_rest_still_shows(site, api):
    api.override["/api/v1/projects"] = (500, error("INTERNAL_ERROR", "at Object.<anonymous>"))
    api.override["/api/v1/scans"] = (200, b"<html>not json</html>")
    page = site.get()
    assert "/codehardener/scan" not in page and "anonymous" not in page
    assert "answered HTTP 500" in words(page)
    # The scans fall back to the summary's own newest ones.
    assert "cached-name" in page and "did not answer the expected" in words(page)


def test_the_summary_s_scans_have_a_count_only_when_completed(site, api):
    api.override["/api/v1/scans"] = (429, error("RATE_LIMITED", "Too many requests"))
    api.recent = [{**api.recent[0], "status": status, "projectName": f"was-{status}"}
                  for status in ("running", "failed", "completed")]
    site.round()
    rows = {words(r).split()[0]: words(r) for r in
            re.findall(r'<li class="scan"[^>]*>(.*?)</li>', site.get(), re.S)}
    assert "0 open findings" in rows["was-completed"]
    assert "finding" not in rows["was-running"] and "finding" not in rows["was-failed"]


# --- starting a scan ------------------------------------------------------------------------


def test_starting_a_scan_asks_code_hardener_once_and_opens_the_scan(site, api):
    r = site.start(P1, "security")
    assert (r.status_code, r.headers["location"]) == (303, f"/codehardener?scan={S_NEW}")
    assert api.posts() == [("POST", "/api/v1/scans", f"ApiKey {KEY}",
                            {"projectId": P1, "profile": "security"})]
    assert site.events() == [f"codehardener-scan-start id={P1.replace('-', '')} by={ADMIN}"]
    page = site.get(f"?scan={S_NEW}")
    assert "Waiting" in words(page) and 'data-active="true"' in page


@pytest.mark.parametrize("case, kwargs, reason", [
    ("token", {"token": "x" * 43}, "csrf"),
    ("origin", {"origin": "http://evil.example"}, "csrf"),
    ("project", {"project": "../../projects"}, "malformed"),
    ("kind", {"kind": "everything"}, "malformed"),
    ("a field more", {"branch": "x"}, "malformed"),
])
def test_a_post_that_is_not_this_session_s_form_starts_nothing(site, api, case, kwargs, reason):
    r = site.start(**kwargs)
    assert r.status_code in (400, 403), (case, r.status_code)
    assert api.posts() == []
    assert site.events() == [f"codehardener-scan-refused reason={reason}"]


def test_without_a_session_nothing_is_started(site, api):
    token = site.token()
    site.client.cookies.clear()
    r = site.start(token=token)
    assert (r.status_code, r.headers["location"]) == (302, "/login")
    assert api.posts() == [] and site.events() == []


def test_starts_are_limited_and_the_limit_passes(site, api):
    limit = site.module.STARTS
    for _ in range(limit):
        assert site.start().status_code == 303
    r = site.start()
    assert r.status_code == 429 and "Try again in" in words(r.text)
    assert len(api.posts()) == limit
    assert site.events()[-1] == "codehardener-scan-refused reason=rate-limited"
    site.t += site.module.STARTS_WINDOW_S + 1
    site.round()
    assert site.start().status_code == 303


def test_a_start_that_cannot_be_logged_is_not_made(site, api, monkeypatch):
    token = site.token()

    def full(*args, **kwargs):
        raise StoreError("audit.log: no space left on device")
    monkeypatch.setattr("bphome.store.Store.append", full)
    r = site.start(token=token)
    assert r.status_code == 503 and "not started" in words(r.text)
    assert api.posts() == []


def test_a_view_only_key_says_which_command_grants_it(site, api):
    api.permissions.discard("scans:write")
    r = site.start()
    text = words(r.text)
    assert r.status_code == 502 and "may only read" in text
    assert "sh codehardener-setup.sh" in text
    assert site.events()[-1].startswith("codehardener-scan-not-started id=")


@pytest.mark.parametrize("answer, line", [
    ((403, {"error": "Monthly scan limit reached", "message": "m", "currentUsage": 200,
            "limit": 200, "upgradeUrl": "https://example.org"}), "200 scans"),
    ((429, error("RATE_LIMIT_EXCEEDED", "Too many scan requests")), "too many"),
    ((404, error("NOT_FOUND", "Project not found")), "no longer has this project"),
    ((422, error("VALIDATION_ERROR", "Validation failed")), "HTTP 422"),
])
def test_a_refused_start_says_why(site, api, answer, line):
    api.create = answer
    r = site.start()
    assert r.status_code == 502 and line in words(r.text), words(r.text)
    assert "example.org" not in r.text
    assert site.events()[-1].startswith("codehardener-scan-not-started id=")
    # What was chosen is still chosen.
    assert f'<option value="{P1}" selected>' in r.text


def test_a_start_with_no_answer_says_it_may_have_started(site, api, monkeypatch):
    monkeypatch.setattr(site.module, "START_S", 0.2)
    api.delay_post = 0.6
    r = site.start()
    assert r.status_code == 502 and "may have started" in words(r.text)
    assert site.events()[-1].startswith("codehardener-scan-not-confirmed id=")
    monkeypatch.setattr(site.module, "START_S", 5.0)
    api.delay_post, api.create = 0.0, (500, error("INTERNAL_ERROR", "x"))
    assert "may have started" in words(site.start().text)


@pytest.mark.parametrize("made", ["//evil.example", "../login", S_NEW + "\r\nX: 1", None, 7])
def test_an_id_that_is_no_uuid_is_never_a_redirect(site, api, made):
    api.create = (201, {"success": True, "data": {"id": made}})
    r = site.start()
    assert r.status_code == 502 and "location" not in r.headers
    assert "may have started" in words(r.text)
    assert site.events()[-1].startswith("codehardener-scan-not-confirmed id=")


def test_a_start_code_hardener_never_got_is_not_started(site, api):
    token = site.token()
    site.scans.port = dead_port()
    r = site.start(token=token)
    assert r.status_code == 502 and "not started" in words(r.text)
    assert api.posts() == []
    assert site.events()[-1].startswith("codehardener-scan-not-started id=")


def test_the_audit_lines_of_a_scan_are_no_approval_s(site):
    site.start()
    line = site.stream.getvalue().strip()
    assert "codehardener-scan-start" in line and not projectstatus._DECISION.search(line)


# --- one scan -------------------------------------------------------------------------------


def test_a_running_scan_shows_its_step_and_no_made_up_percentage(site):
    page = site.get(f"?scan={S_RUN}")
    text = words(page)
    assert 'data-active="true"' in page and "%" not in text
    current = re.search(r'<li data-step="current"[^>]*>(.*?)</li>', page, re.S).group(1)
    assert "Running" in words(current) and "1 min 30 s" in words(current)
    assert f'href="/codehardener?scan={S_RUN}"' in page  # refresh without the script
    assert "/codehardener/scan" not in page              # nothing to start again yet


def test_a_scan_that_waits_too_long_says_what_to_check(site, api):
    api.scans[S_RUN].update(status="queued", startedAt=None)
    assert "docker ps" not in site.get(f"?scan={S_RUN}")
    api.scans[S_RUN]["createdAt"] = "2026-11-30T08:30:00.000Z"
    assert "docker ps" in site.get(f"?scan={S_RUN}")


def test_a_scan_that_runs_too_long_says_what_to_check(site, api):
    assert "docker ps" not in site.get(f"?scan={S_RUN}")
    api.scans[S_RUN].update(createdAt="2026-11-28T08:58:00.000Z",
                            startedAt="2026-11-28T08:58:30.000Z")
    text = words(site.get(f"?scan={S_RUN}"))
    assert "has run longer than usual" in text and "docker ps" in text
    assert "has waited longer" not in text


@pytest.mark.parametrize("status", ["running", "failed", "cancelled"])
def test_an_unfinished_scan_s_severities_are_never_zero(site, api, status):
    """It may have kept some findings; what it did not reach was not measured."""
    api.scans[S_RUN].update(status=status, findingsCount={**NONE, "critical": 1})
    html = site.get(f"?scan={S_RUN}")
    assert re.search(r"<b[^>]*>1</b><span>Critical", html)
    assert re.search(r"<b[^>]*>0</b>", html) is None and "SQL" in html
    api.findings = []
    assert "No open finding" not in words(site.get(f"?scan={S_RUN}"))


def test_a_finished_scan_shows_its_result_its_tools_and_its_findings(site):
    page = site.get(f"?scan={S_DONE}")
    text = words(page)
    for line in ("atlas-api", "Completed", "612 of 1000", "moderate", "1 min 35 s",
                 "Capped: one analyzer did not run.", "no Python files",
                 "database <b>download</b> failed"):
        assert line in text, line
    assert "<b>download</b>" not in page and 'data-active="false"' in page
    items = re.findall(r'<li class="finding"[^>]*>(.*?)</li>', page, re.S)
    assert len(items) == 1 and "src/db.py:42" in words(items[0])
    assert f'href="/codehardener?finding={F1}"' in items[0]
    assert "<script" not in page
    assert "SQL <script>alert(1)</script> injection" in htmllib.unescape(page)


def test_a_scan_that_was_never_scored_says_so(site, api):
    api.scans[S_DONE].update(score=None, qualityLevel=None, coverage=None)
    assert "not scored" in words(site.get(f"?scan={S_DONE}"))


def test_findings_are_filtered_by_severity_and_status(site, api):
    page = site.get(f"?scan={S_DONE}&severity=low")
    assert "No open finding of this severity" in words(page)
    chosen = re.findall(r'<a [^>]*aria-current="true"[^>]*>(.*?)</a>', page, re.S)
    assert any("Low" in words(c) for c in chosen), chosen
    page = site.get(f"?scan={S_DONE}&severity=low&status=all")
    assert "Long line" in page and "False positive" in words(page) and "SQL" not in page
    asked = [t for _, t, _, _ in api.seen if "/findings" in t][-1]
    assert parse_qs(urlsplit(asked).query) == {"status": ["all"], "severity": ["low"],
                                               "page": ["1"], "limit": ["25"]}
    # A filter that is none of the known ones is no filter, and never reaches the API.
    site.get(f"?scan={S_DONE}&severity=low%26status%3Dx&status=nope")
    asked = [t for _, t, _, _ in api.seen if "/findings" in t][-1]
    assert parse_qs(urlsplit(asked).query) == {"status": ["open"], "page": ["1"],
                                               "limit": ["25"]}


def test_findings_are_paged_and_the_filter_stays(site, api):
    api.findings = [finding(f"bbbbbbbb-0000-4000-8000-{n:012x}", "high", f"Issue {n}.")
                    for n in range(60)]
    page = site.get(f"?scan={S_DONE}&severity=high&page=2")
    assert "Issue 25." in page and "Issue 24." not in page and "Page 2 of 3" in words(page)
    assert f"/codehardener?scan={S_DONE}&amp;severity=high&amp;page=3" in page


def test_a_folder_the_scanner_cannot_read_is_explained(site):
    page = site.get(f"?scan={S_FAILED}")
    text = words(page)
    assert "could not read the project's folder" in text and "/work/ledger-sync" in text
    assert CLONE_FAILED in text       # Code Hardener's own words stay
    assert "at least one commit" in text
    form = re.search(r'<form method="post" action="/codehardener/scan" class="again">(.*?)</form>',
                     page, re.S).group(1)
    assert f'name="project" value="{P2}"' in form and 'name="kind" value="standard"' in form


@pytest.mark.parametrize("message, line", [
    ("[checkout_failed] pathspec 'x'", "could not switch to the branch"),
    ("The worker stopped.", "stopped before it finished"),
    (None, "gave no reason"),
])
def test_other_failures_have_a_reason_too(site, api, message, line):
    api.scans[S_FAILED]["errorMessage"] = message
    assert line in words(site.get(f"?scan={S_FAILED}"))


def test_a_scan_that_is_not_there_is_404(site, api):
    before = len(api.seen)
    for query in ("?scan=nope", "?scan=../projects", "?finding=1"):
        assert "All scans" in words(site.get(query, 404))
    assert len(api.seen) == before, "an id of the wrong shape was asked for"
    assert "no longer has" in words(site.get(f"?scan={P1}", 404))
    assert "no longer has" in words(site.get(f"?finding={P1}", 404))


# --- one finding ----------------------------------------------------------------------------


def test_a_finding_opens_with_everything_the_api_gives(site):
    page = site.get(f"?finding={F1}")
    text = htmllib.unescape(page)
    for line in ("SQL <script>alert(1)</script> injection", "Critical", "Open", "src/db.py",
                 "line 42", "opengrep", "python.sql.injection", "CWE-89", "A03:2021", "9.8",
                 "First line.", "Second <img src=x onerror=alert(1)> line.",
                 "Use a bound parameter.", "db.execute(q, (name,))",
                 "https://example.org/cwe-89", "def find(name):\n    q = "):
        assert line in text, line
    # Untrusted: no tag of it is a tag and no link of it is a link.
    assert "<script" not in page and "<img" not in page
    links = "".join(re.findall(r'href="([^"]*)"', page))
    assert "javascript:" not in links and "example.org" not in links
    assert f"/codehardener?scan={S_DONE}" in links


def test_a_finding_with_little_says_what_the_scanner_did_not_give(site, api):
    api.detail[F1].update(filePath="", lineNumber=0, codeSnippet=None, fixDescription=None,
                          fixCode=None, cwe=None, owaspCategory=None, cvssScore=None,
                          references=None, status="false_positive", dismissedReason="a test")
    text = words(site.get(f"?finding={F1}"))
    assert "names no file" in text and "gave no code" in text and "gave no fix" in text
    assert "False positive" in text and "a test" in text and "None" not in text


def test_text_is_cleaned_cut_and_redacted(site, api):
    api.detail[F1].update(description=f"key {KEY} \x1b[31m\u202e" + "y" * 20_000,
                          title="t" * 900)
    page = site.get(f"?finding={F1}")
    assert "[redacted]" in page and "\x1b" not in page and "\u202e" not in page
    assert "cut here" in words(page) and len(page) < 30_000


# --- not there, not answering, refused --------------------------------------------------------


def test_not_installed_shows_the_command_and_asks_nothing(tmp_path, api):
    site = Site(tmp_path, api.port, key=None)
    for page in (site.get(), site.get(f"?scan={S_DONE}", 503), site.get(f"?finding={F1}", 503)):
        assert "bulletproof-install.sh --add codehardener" in page
        assert "/codehardener/scan" not in page
    assert api.seen == []


def test_unreachable_says_so_and_how_to_start_it(tmp_path):
    site = Site(tmp_path, dead_port())
    page = site.get()
    assert "Not reachable" in words(page) and "sh codehardener-setup.sh" in page
    assert "/codehardener/scan" not in page
    for query in (f"?scan={S_DONE}", f"?finding={F1}"):
        text = words(site.get(query, 503))
        assert "connection refused" in text and "sh codehardener-setup.sh" in text


def test_a_refused_key_names_the_repair(site, api):
    api.permissions.clear()
    text = words(site.get(f"?scan={S_DONE}", 503))
    assert "refused" in text and "sh codehardener-setup.sh" in text


def test_the_script_only_reads_this_page(site):
    js = (REPO_ROOT / "home/bphome/static/codehardener.js").read_text()
    assert "/static/codehardener.js" in site.client.get(f"/codehardener?scan={S_RUN}").text
    for word in ("innerHTML", "eval(", "localStorage", "document.cookie", "POST", "http:"):
        assert word not in js, word


# --- answers that are too large, counts that are missing --------------------------------------


def packages(n: int) -> list[dict]:
    """A tool's list of ``n`` packages, as Code Hardener keeps it with every scan."""
    return [{"name": f"@scope/package-name-{i}", "version": "12.34.56", "type": "npm",
             "language": "javascript", "license": "MIT"} for i in range(n)]


def with_evidence(sid: str, n: int, **extra) -> dict:
    return scan(sid, P1, "atlas-api", "completed", score=900, qualityLevel="excellent",
                toolsExecuted=2, scannerResults=[
                    {"scanner": name, "status": "success", "findingsCount": 0, "duration": 1,
                     "evidence": {"sbomPackages": packages(n)}} for name in ("syft", "cdxgen")],
                **extra)


def test_scans_of_ordinary_projects_fit_the_limit(site, api):
    api.scans = {sid: with_evidence(sid, 1500) for sid in
                 (f"cccccccc-0000-4000-8000-{n:012x}" for n in range(20))}
    page = site.get()
    assert page.count('<li class="scan"') == 10 and "cannot be read" not in words(page)


def test_a_list_too_large_to_read_is_never_not_reachable(site, api, monkeypatch):
    monkeypatch.setattr(site.module, "ANSWER_LIMIT", 20_000)
    api.scans = {S_DONE: with_evidence(S_DONE, 500)}
    page = words(site.get())
    assert "too large" in page and "Code hardener works" in page
    assert "Not reachable" not in page and "docker ps" not in page
    assert "Start scan" in page


def large_list(api, n: int = 13) -> list[str]:
    """``n`` completed scans, newest first; two of them are about 12 KB of evidence each."""
    ids = [f"cccccccc-0000-4000-8000-{i:012d}" for i in range(n)]
    api.scans = {sid: with_evidence(sid, 100, createdAt=f"2026-11-29T08:{50 - i:02d}:00.000Z")
                 for i, sid in enumerate(ids)}
    return ids


def test_a_list_too_large_to_read_at_once_is_read_in_parts(site, api, monkeypatch):
    ids = large_list(api)
    one = len(json.dumps(api.scans[ids[0]]))
    monkeypatch.setattr(site.module, "ANSWER_LIMIT", 3 * one)   # ten scans do not fit, two do
    shown = []
    for page in (1, 2):
        html = site.get(f"?page={page}")
        assert f"Page {page} of 2" in words(html) and "too large" not in words(html)
        shown.append(re.findall(r'<li class="scan"[^>]*>.*?href="/codehardener\?scan=([0-9a-f-]+)"',
                                html, re.S))
    assert shown == [ids[:10], ids[10:]]


def test_one_scan_too_large_to_read_does_not_hide_the_others(site, api, monkeypatch):
    ids = large_list(api)
    one = len(json.dumps(api.scans[ids[0]]))
    api.scans[ids[2]] = with_evidence(ids[2], 500, createdAt=api.scans[ids[2]]["createdAt"])
    monkeypatch.setattr(site.module, "ANSWER_LIMIT", 3 * one)
    html = site.get()
    assert [sid for sid in ids[:10] if f"?scan={sid}" in html] == ids[:2] + ids[3:10]
    assert "1 scan on this page is too large to list" in words(html)
    assert "Page 1 of 2" in words(html)


def test_reading_in_parts_stops_when_code_hardener_is_busy(site, api, monkeypatch):
    ids = large_list(api)
    monkeypatch.setattr(site.module, "ANSWER_LIMIT", 3 * len(json.dumps(api.scans[ids[0]])))
    real, asked = api.handle, []

    def handle(method, target, auth, body):
        if target.startswith("/api/v1/scans?"):
            asked.append(target)
            if len(asked) > 2:
                return 429, error("RATE_LIMITED", "Too many requests")
        return real(method, target, auth, body)

    monkeypatch.setattr(api, "handle", handle)
    html = site.get()
    assert "too many requests" in words(html) and len(asked) == 3
    assert [sid for sid in ids[:10] if f"?scan={sid}" in html] == ids[:2]
    assert "This list is not complete: 8 scans on this page" in words(html)


def test_a_scan_too_large_to_read_still_lists_its_findings(site, api, monkeypatch):
    monkeypatch.setattr(site.module, "ANSWER_LIMIT", 20_000)
    api.scans[S_DONE] = with_evidence(S_DONE, 500)
    html = site.get(f"?scan={S_DONE}&severity=critical")
    page = words(html)
    assert "too large" in page and "Not reachable" not in page
    assert "SQL" in page and f"/codehardener?finding={F1}" in html
    assert f"scan={S_DONE}&amp;severity=high" in html
    # What stood in the answer is not known: no count, no status, no "Scan again".
    assert re.search(r"<b[^>]*>0</b>", html) is None and "Completed" not in page
    assert "Scan again" not in page
    # Nor whether it is over: the page goes on asking, seldom, and says why.
    assert 'data-active="true" data-busy="true" data-why=""' in html
    assert "cannot tell whether the scan is over" in page


def test_findings_too_large_to_read_say_so(site, api, monkeypatch):
    monkeypatch.setattr(site.module, "ANSWER_LIMIT", 20_000)
    api.findings = [finding(F1, "critical", "SQL", codeSnippet="x" * 30_000)]
    page = words(site.get(f"?scan={S_DONE}"))
    assert "too large" in page and "docker ps" not in page and "Completed" in page


FAILED_TOOL = [{"scanner": "trivy", "status": "error", "findingsCount": 0, "duration": 1,
                "error": "boom"}]


@pytest.mark.parametrize("change", [
    {"findingsCount": None}, {"findingsCount": {"critical": 0, "high": 0}},
    {"findingsCount": dict(NONE), "scannerResults": FAILED_TOOL},
    {"findingsCount": dict(NONE), "scannerResults": None, "toolsExecuted": 0}],
    ids=["no counts", "some counts", "every tool failed", "no tool"])
def test_what_was_not_counted_is_not_measured_and_never_zero(site, api, change):
    api.scans = {S_DONE: {**api.scans[S_DONE], **change}}
    api.findings = []
    html = site.get()
    row = words(html[html.index('<li class="scan"'):])
    assert "not measured" in row and "0 open" not in row
    page = words(site.get(f"?scan={S_DONE}"))
    assert "Findings not measured" in page and "0 open findings" not in page
    assert "found nothing" not in page


def test_a_scan_whose_only_tool_failed_shows_what_it_found_and_no_zero_beside_it():
    from bphome.codehardener_scans import scan_row
    item = scan(S_DONE, "p", "sample", "completed", findingsCount={**NONE, "critical": 1},
                toolsExecuted=1, scannerResults=FAILED_TOOL)
    row = scan_row(item, [])
    assert row["counts"].pop("critical") == 1
    assert set(row["counts"].values()) == {None}
    assert row["found"] == "not measured" and row["worst"][0][2] == 1
    item["scannerResults"] = [{**FAILED_TOOL[0], "status": "success"}]
    assert scan_row(item, [])["counts"] == {**NONE, "critical": 1}


def test_a_scan_that_measured_and_found_nothing_says_zero(site, api):
    api.scans[S_DONE]["findingsCount"] = dict(NONE)
    api.findings = []
    page = words(site.get(f"?scan={S_DONE}"))
    assert "Findings 0 open findings" in page and "The tools that ran found nothing" in page
    assert "not measured" not in page


def test_a_tool_without_a_count_is_not_measured(site, api):
    del api.scans[S_DONE]["scannerResults"][0]["findingsCount"]
    assert "opengrep not measured" in words(site.get(f"?scan={S_DONE}"))


def test_open_and_closed_says_that_the_numbers_count_open_findings(site):
    said = "The numbers count open findings only"
    assert said in words(site.get(f"?scan={S_DONE}&status=all"))
    assert said not in words(site.get(f"?scan={S_DONE}"))


def test_the_address_of_the_form_opens_the_page_again(site, api):
    """After a refused start the browser shows /codehardener/scan: a reload by address is a GET."""
    for method in ("GET", "HEAD"):
        r = site.client.request(method, "/codehardener/scan", follow_redirects=False)
        assert (r.status_code, r.headers.get("location")) == (303, "/codehardener"), method
    assert api.posts() == []
    site.client.cookies.clear()
    r = site.client.get("/codehardener/scan", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) != (303, "/codehardener")


# --- following a scan without using up Code Hardener's request limit --------------------------


def test_too_many_requests_reaches_the_script(site, api):
    busy = (429, error("RATE_LIMITED", "Too many requests"))
    api.override[f"/api/v1/scans/{S_RUN}"] = busy
    assert "too many requests" in words(site.get(f"?scan={S_RUN}", 429))
    del api.override[f"/api/v1/scans/{S_RUN}"]
    assert 'data-busy="false"' in site.get(f"?scan={S_RUN}")
    api.scans[S_RUN]["findingsCount"] = {**NONE, "high": 1}
    api.override[f"/api/v1/scans/{S_RUN}/findings"] = busy
    assert 'data-busy="true"' in site.get(f"?scan={S_RUN}")


def test_findings_that_answer_busy_as_the_scan_ends_are_asked_for_again(site, api):
    """The script goes on while data-active or data-busy is true."""
    api.override[f"/api/v1/scans/{S_DONE}/findings"] = (
        429, error("RATE_LIMITED", "Too many requests"))
    html = site.get(f"?scan={S_DONE}")
    assert 'data-active="false" data-busy="true"' in html
    assert "This page asks again by itself" in words(html)
    js = (REPO_ROOT / "home/bphome/static/codehardener.js").read_text()
    follows = js[js.index("function follows()"):]
    follows = follows[:follows.index("\n  }")]
    assert "data-active" in follows and "data-busy" in follows


def test_a_page_that_cannot_refresh_has_a_line_to_say_so(site):
    """codehardener.js fills it after a refresh that failed; each good one brings it hidden."""
    for sid in (S_RUN, S_DONE):
        html = site.get(f"?scan={sid}")
        live = html[html.index('id="scan-live"'):]
        assert re.search(r'<div [^>]*id="scan-stale"[^>]* hidden>', live)
    js = (REPO_ROOT / "home/bphome/static/codehardener.js").read_text()
    assert "Not refreshed since " in js and "scan-stale" in js
    assert 'getElementById("scan-said").textContent = ""' not in js


def test_the_script_asks_seldom_and_backs_off():
    js = (REPO_ROOT / "home/bphome/static/codehardener.js").read_text()
    every, longest = (int(re.search(rf"var {name} = (\d+);", js).group(1))
                      for name in ("EVERY", "LONGEST"))
    # Two requests a refresh, of the 100 a minute that Code Hardener allows this app.
    assert every >= 10_000 and longest >= 60_000
    assert "429" in js and "data-busy" in js and "Math.min(wait * 2, LONGEST)" in js


@pytest.mark.parametrize("status, why", [
    (500, "Code hardener answered with an error (HTTP 500)."),
    (503, "Code hardener answered with an error (HTTP 503)."),
    (429, "Code hardener is busy.")])
def test_findings_that_fail_for_now_as_the_scan_ends_are_asked_for_again(site, api, status, why):
    api.override[f"/api/v1/scans/{S_DONE}/findings"] = (status, error("X", "no"))
    html = site.get(f"?scan={S_DONE}")
    assert f'data-active="false" data-busy="true" data-why="{why}"' in html
    assert "This page asks again by itself" in words(html)


def test_findings_that_time_out_as_the_scan_ends_are_asked_for_again(site, api, monkeypatch):
    real = api.handle

    def handle(method, target, auth, body):
        if "/findings" in target:
            time.sleep(0.6)
        return real(method, target, auth, body)

    monkeypatch.setattr(api, "handle", handle)
    monkeypatch.setattr(site.module, "CALL_S", 0.3)
    html = site.get(f"?scan={S_DONE}")
    assert 'data-busy="true" data-why="Code hardener does not answer."' in html


@pytest.mark.parametrize("answer", [(403, error("FORBIDDEN", "no")), (200, {"success": True})],
                         ids=["refused", "wrong shape"])
def test_findings_that_asking_again_does_not_bring_are_not_asked_for_again(site, api, answer):
    api.override[f"/api/v1/scans/{S_DONE}/findings"] = answer
    html = site.get(f"?scan={S_DONE}")
    assert 'data-active="false" data-busy="false"' in html
    assert "This page asks again by itself" not in words(html)


def test_a_failed_refresh_tells_the_script_why(site, api):
    """Every failure is a 503 for the script; the page in it says which one it is."""
    path = f"/api/v1/scans/{S_RUN}"
    for answer, status, why in (
            ((401, error("UNAUTHORIZED", "no")), 503, "Code hardener refused the dashboard's key."),
            ((500, error("X", "no")), 503, "Code hardener answered with an error (HTTP 500)."),
            ((429, error("X", "no")), 429, "Code hardener is busy.")):
        api.override[path] = answer
        html = htmllib.unescape(site.get(f"?scan={S_RUN}", status))
        assert f'id="scan-why" data-why="{why}"' in html


def test_an_outage_and_a_missing_key_tell_the_script_why(tmp_path, api):
    html = Site(tmp_path, dead_port()).get(f"?scan={S_RUN}", 503)
    assert 'data-why="Code hardener does not answer."' in html
    html = Site(tmp_path, api.port, key=None).get(f"?scan={S_RUN}", 503)
    assert 'data-why="Code hardener is not installed."' in html


def test_the_script_says_what_the_answer_says():
    js = (REPO_ROOT / "home/bphome/static/codehardener.js").read_text()
    assert "scan-why" in js and "data-why" in js
    assert "Code hardener does not answer" not in js   # the server knows, the script does not


@pytest.mark.parametrize("tools", [
    {"scannerResults": FAILED_TOOL}, {"scannerResults": []},
    {"scannerResults": None, "toolsExecuted": 0}], ids=["failed", "none", "no count of tools"])
def test_a_score_without_a_finished_tool_is_not_shown(site, api, tools):
    api.scans[S_DONE].update(score=1000, qualityLevel="excellent", coverage=None,
                             findingsCount=dict(NONE), **tools)
    page = words(site.get(f"?scan={S_DONE}"))
    assert "Quality score not scored" in page
    assert "1000" not in page and "excellent" not in page


def test_a_score_with_failed_tools_says_what_it_covers(site, api):
    said = "The score covers only the tools that finished"
    assert said in words(site.get(f"?scan={S_DONE}"))
    api.scans[S_DONE]["scannerResults"][2]["status"] = "success"
    assert said not in words(site.get(f"?scan={S_DONE}"))
    api.scans[S_DONE]["scannerResults"] = FAILED_TOOL
    assert said not in words(site.get(f"?scan={S_DONE}"))


def slow_list(site, api, monkeypatch, pause: float, whole_large: bool = True) -> list[str]:
    ids = large_list(api)
    if whole_large:
        monkeypatch.setattr(site.module, "ANSWER_LIMIT", 3 * len(json.dumps(api.scans[ids[0]])))
    real = api.handle

    def handle(method, target, auth, body):
        if target.startswith("/api/v1/scans?") and "limit=10" not in target:
            time.sleep(pause)
        return real(method, target, auth, body)

    monkeypatch.setattr(api, "handle", handle)
    return ids


def test_a_list_read_in_parts_has_a_time_limit_and_says_what_is_missing(site, api, monkeypatch):
    ids = slow_list(site, api, monkeypatch, 0.5)
    monkeypatch.setattr(site.module, "LIST_S", 1.3, raising=False)
    began = time.monotonic()
    html = site.get()
    assert time.monotonic() - began < 2.3   # all five parts take 2.5 s
    shown = [sid for sid in ids[:10] if f"?scan={sid}" in html]
    assert shown == ids[:len(shown)] and 0 < len(shown) < 10
    assert f"This list is not complete: {10 - len(shown)} scans on this page" in words(html)
    assert "Page 1 of 2" in words(html)


def test_a_list_of_which_nothing_came_in_time_says_so(site, api, monkeypatch):
    slow_list(site, api, monkeypatch, 1.0)
    monkeypatch.setattr(site.module, "LIST_S", 0.4, raising=False)
    page = words(site.get())
    assert "The list of scans cannot be read" in page and "within 0.4 s" in page
    assert "too large to read at once" in page


def test_the_limits_of_a_page_stay_below_the_script_s():
    from bphome import codehardener_scans as module
    js = (REPO_ROOT / "home/bphome/static/codehardener.js").read_text()
    assert module.LIST_S <= 10
    assert 2 * module.CALL_S * 1000 < int(re.search(r"var ANSWER = (\d+);", js).group(1))


def parts_answer(site, api, monkeypatch, answers: dict) -> list[str]:
    """A list too large as a whole, whose parts of two (by page, 1 to 5; 0 for every one)
    answer as given: (status, body), or a number of seconds to wait first."""
    ids = slow_list(site, api, monkeypatch, 0)
    real = api.handle

    def handle(method, target, auth, body):
        m = re.fullmatch(r"/api/v1/scans\?page=(\d+)&limit=2", target)
        answer = answers.get(int(m.group(1)), answers.get(0)) if m else None
        if isinstance(answer, tuple):
            return answer
        time.sleep(answer or 0)
        return real(method, target, auth, body)

    monkeypatch.setattr(api, "handle", handle)
    return ids


@pytest.mark.parametrize("answer, why", [
    ((503, error("X", "no")), "HTTP 503"), ((429, error("X", "no")), "too many requests"),
    (1.0, "no answer within 0.4 s")], ids=["503", "429", "slow"])
def test_a_part_that_fails_does_not_hide_the_scans_already_read(site, api, monkeypatch, answer,
                                                                why):
    ids = parts_answer(site, api, monkeypatch, {5: answer})
    monkeypatch.setattr(site.module, "CALL_S", 0.4)
    html = site.get()
    assert [sid for sid in ids[:10] if f"?scan={sid}" in html] == ids[:8]
    page = words(html)
    assert "This list is not complete: 2 scans on this page" in page and why in page
    assert "cannot be read" not in page and "Page 1 of 2" in page


def test_the_parts_after_one_that_failed_are_still_asked_for(site, api, monkeypatch):
    ids = parts_answer(site, api, monkeypatch, {1: (500, error("X", "no"))})
    html = site.get()
    assert [sid for sid in ids[:10] if f"?scan={sid}" in html] == ids[2:10]
    assert "2 scans on this page" in words(html) and "HTTP 500" in words(html)


def test_a_key_refused_between_two_parts_reads_as_a_refused_key(site, api, monkeypatch):
    ids = parts_answer(site, api, monkeypatch, {3: (401, error("UNAUTHORIZED", "no"))})
    html = site.get()
    assert "The list of scans cannot be read" in words(html)
    assert "refused the home app's key" in words(html) and f"?scan={ids[0]}" not in html


def test_when_every_part_fails_the_list_cannot_be_read(site, api, monkeypatch):
    parts_answer(site, api, monkeypatch, {0: (503, error("X", "no"))})
    page = words(site.get())
    assert "The list of scans cannot be read" in page and "HTTP 503" in page
    assert "too large to read at once" in page and "not complete" not in page


def test_many_slow_parts_stay_within_the_limit_of_the_list(site, api, monkeypatch):
    parts_answer(site, api, monkeypatch, {0: 0.8})
    monkeypatch.setattr(site.module, "CALL_S", 0.4)
    monkeypatch.setattr(site.module, "LIST_S", 1.0)
    began = time.monotonic()
    page = words(site.get())
    assert time.monotonic() - began < 1.7   # five parts of 0.4 s are 2 s
    assert "The list of scans cannot be read" in page
    assert "within 1 s" in page and "within 0.4 s" in page


def test_time_that_runs_out_among_scans_too_large_says_both(site, api, monkeypatch):
    ids = slow_list(site, api, monkeypatch, 0.4)
    monkeypatch.setattr(site.module, "ANSWER_LIMIT", len(json.dumps(api.scans[ids[0]])) // 2)
    monkeypatch.setattr(site.module, "LIST_S", 1.6)
    page = words(site.get())
    assert "The list of scans cannot be read" in page and "within 1.6 s" in page
    assert "2 scans are too large to show" in page
