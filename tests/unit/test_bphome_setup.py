"""Offline tests for the setup form and the admin command (Milestone 3 spec 2.5 and slice
S6, Task 3.3): GET and POST /setup in its two steps, the Ollama check through the form,
what a killed or raced setup leaves, and bphome-admin's two commands.

Every request goes straight to the ASGI app (test_bphome_login.py's helpers). The Ollama
the form asks is the fake server of test_bphome_ollama.py: the address under test is a
documentation name, a fake resolver answers it and the injected connect function dials a
loopback listener, so the real check runs and nothing needs a network or a stack.
tests/container/test_setup.py drives the same form through Caddy against the stub Ollama.
"""

from __future__ import annotations

import ast
import asyncio
import html
import io
import json
import os
import re
import secrets
import socket
import stat
import sys
from pathlib import Path

import argon2
import markupsafe
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_bphome_ollama as ol  # noqa: E402
from bphome import admin, csrf, models, ollama, setupform, totp  # noqa: E402
from bphome import app as home_app  # noqa: E402
from bphome import gate as gates  # noqa: E402
from bphome.gate import Gate  # noqa: E402
from bphome.store import AdminRecord, Store, StoreError, parse_admin  # noqa: E402
from test_bphome import secrets_dir  # noqa: E402,F401
from test_bphome_gate import STEPS  # noqa: E402
from test_bphome_login import (AUDIT_LINE, CSRF_COOKIE, CSRF_FIELD, IP,  # noqa: E402
                               OTHER_PASSPHRASE, PASSPHRASE, SESSION_COOKIE, SITE_KEY, Answer,
                               Site, ask, assert_no_session)

URL = ol.URL
# The one required model, read from the table (memory's: no required name is written in this
# file); a model of the user's that no table names, which they may pick as validation-gate's
# judge (Marc's ruling, 2026-11-20: the judge is the user's choice, not a requirement); and a
# model that is nobody's requirement.
(EMBED,) = (model for _component, model, _source in models.REQUIRED_MODELS)
JUDGE = "users-own-judge:7b"
OTHER_MODEL = "example-model:1b"
PLACEHOLDER = "EXAMPLE-placeholder-line"
KEY_ON_PAGE = re.compile(r'<p class="key"><code>((?:[A-Z2-7]{4} ?)+)</code></p>')
TOO_SHORT = "The password needs at least 12 characters."
KNOWN_DEFAULT = "That password is a known default. Choose another."
DIFFER = "The two passwords differ."
TIMED_OUT = "Setup timed out. Start again."
WRONG_CODE = "That code is not right. Check the time on your phone and try again."
INTERRUPTED = "Setup was interrupted."
INTERRUPTED_NEXT = ("The page with the authenticator code is shown once. Start again to get "
                    "a new one.")
# A setup that a GET of /setup met and kept: it is not over, and the page must not say so.
STILL_OPEN = "Setup is still open."
STILL_OPEN_NEXT = ("Finish it on the page where you started it. Start again only if that "
                   "page is lost.")
STEP_1 = 'data-setup="password"'
STEP_2 = 'data-setup="code"'
# What a browser sends with a reload, the back button or an address typed in: a top-level
# navigation that no other site started.
NAVIGATION = [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document"),
              ("Sec-Fetch-Site", "same-origin")]


class Stub:
    """The Ollama the form asks: the real check, a fake resolver, a loopback listener that
    answers ``payload``. ``connect`` can be replaced by a test."""

    def __init__(self):
        self.payload = ol.http(200, ol.tags(JUDGE, OTHER_MODEL))
        self.server = ol.FakeServer(lambda conn, _request: conn.sendall(self.payload))
        self.resolver = ol.FakeResolver()
        self.connect = self.server.connect
        self.asked: list[str] = []

    def check(self, text: str) -> ollama.OllamaAnswer:
        self.asked.append(text)
        return ollama.check(text, resolver=self.resolver, connect=self.connect)


@pytest.fixture
def stub():
    made = Stub()
    try:
        yield made
    finally:
        made.server.close()


class Fresh(Site):
    """The app after first start and before setup, with the stub Ollama."""

    def __init__(self, tmp_path: Path, secrets: Path, stub: Stub, set_up: bool = False):
        self.stub = stub
        self.app_args = {"ollama_check": stub.check, "placeholders": [PLACEHOLDER]}
        super().__init__(tmp_path, secrets, set_up=set_up, **self.app_args)
        self.steps(*STEPS)

    def restart(self) -> None:
        """The process again on the same data: a new app, nothing kept in memory."""
        self.gate = Gate(Store(self.data), str(self.marks), STEPS)
        self.app = home_app.create_app(
            self.collector, clock=self.clock, start_collector=False, gate=self.gate,
            hasher=self.hasher, audit_stream=self.out, session_key=SITE_KEY, **self.app_args)

    def step1(self, password: str = PASSPHRASE, again: str | None = None,
              address: str = URL) -> tuple[Answer, str, str]:
        """Post step 1 from a new form: (the answer, the bp_csrf cookie, the token)."""
        cookie, token = self.form("/setup")
        answer = self.post("/setup", {
            "csrf": token, "step": "password", "password": password,
            "password2": password if again is None else again, "ollama": address},
            f"bp_csrf={cookie}")
        return answer, cookie, token

    def code_fields(self, token: str, code: str, judge: str = "") -> dict[str, str]:
        return {"csrf": token, "step": "code", "code": code, "judge": judge}

    def step2(self, cookie: str, token: str, code: str, judge: str = "") -> Answer:
        return self.post("/setup", self.code_fields(token, code, judge), f"bp_csrf={cookie}")

    def code_of(self, key: str, offset: int = 0) -> str:
        return totp.code(key, totp.step_at(self.clock()) + offset)

    def wrong_code_of(self, key: str) -> str:
        near = {self.code_of(key, offset) for offset in (-1, 0, 1)}
        return next(c for c in (f"{n:06d}" for n in range(10)) if c not in near)

    def set_up(self, password: str = PASSPHRASE) -> tuple[Answer, str]:
        """The whole form, both steps: (the last answer, the new key)."""
        shown, cookie, token = self.step1(password)
        key = key_of(shown)
        return self.step2(cookie, token, self.code_of(key)), key

    def files(self) -> list[str]:
        return sorted(os.listdir(self.data))

    def pending(self) -> int:
        return len(self.app.state.pending)


@pytest.fixture
def fresh(tmp_path, secrets_dir, stub) -> Fresh:  # noqa: F811
    return Fresh(tmp_path, secrets_dir, stub)


def key_of(answer: Answer) -> str:
    found = KEY_ON_PAGE.findall(answer.body)
    assert answer.status == 200 and len(found) == 1, (answer.status, answer.body[-600:])
    return found[0].replace(" ", "")


def text_of(answer: Answer) -> str:
    return html.unescape(answer.body)


def assert_step_1(answer: Answer, message: str, status: int = 400) -> None:
    """Step 1 again with one message: no key, no QR code, no session."""
    assert answer.status == status, (answer.status, answer.body[:300])
    assert STEP_1 in answer.body and STEP_2 not in answer.body
    assert f'<p class="alert" role="alert">{markupsafe.escape(message)}</p>' in answer.body, (
        message, answer.body[-900:])
    assert 'class="qr-code"' not in answer.body and not KEY_ON_PAGE.search(answer.body)
    assert answer.cookie(CSRF_COOKIE), "the form came without a new cookie"
    assert_no_session(answer)


def audit_events(site: Site) -> list[str]:
    lines = site.log_lines()
    assert all(AUDIT_LINE.fullmatch(line) for line in lines), lines
    return [line.split(" bphome ", 1)[1].rsplit(" ip=", 1)[0] for line in lines]


# ------------------------------------------------------------------ step 1


def test_setup_form_is_step_one(fresh):
    """Spec 2.5, step 1, word for word: the page a browser gets once first start is done."""
    answer = fresh.get("/setup")
    page = answer.body
    assert answer.status == 200 and answer.headers["cache-control"] == "no-store"
    assert "<h1>Set up BPS.ai</h1>" in page and STEP_1 in page
    assert page.count("<form ") == 1 and '<form method="post" action="/setup" class="form">' in page
    for field, label, autocomplete in (("password", "Admin password", "new-password"),
                                       ("password2", "Admin password again", "new-password"),
                                       ("ollama", "Ollama address", "url")):
        assert f'<label for="{field}">{label}</label>' in page, field
        tag = re.search(rf'<input id="{field}" name="{field}" [^>]*>', page)
        assert tag and f'autocomplete="{autocomplete}"' in tag.group(0), field
        assert " required" in tag.group(0), field
    assert re.search(r'<input id="password" [^>]*type="password"', page)
    assert re.search(r'<input id="password2" [^>]*type="password"', page)
    assert "At least 12 characters." in page
    assert ("The address your Ollama answers on, for example "
            "http://host.docker.internal:11434") in page
    # No default value for the address, and no value at all in a password field.
    assert re.search(r'<input id="ollama" [^>]*value=""', page)
    assert not re.search(r'<input id="password2?" [^>]*value=', page)
    assert '<button type="submit" class="action">Continue</button>' in page
    assert page.lower().count("<script") == 1 and '<script src="/static/theme.js"></script>' in page
    assert "<style" not in page and "style=" not in page and 'class="qr-code"' not in page
    assert '<aside class="rail bare">' in page and "<nav" not in page
    # Nothing was asked of any Ollama, nothing is kept, and no model is named.
    assert fresh.stub.asked == [] and fresh.pending() == 0
    assert EMBED not in page and JUDGE not in page and "ollama pull" not in page
    assert fresh.files() == []


def test_setup_rejects_short_or_placeholder_password(fresh):
    """Shorter than 12, or a line of the placeholder list whatever its case and the spaces
    around it, or two entries that differ: step 1 again with the fixed sentence, the
    password never on the page, and nothing hashed, asked or kept."""
    cases = [
        ("EXAMPLE-11c", None, TOO_SHORT),
        ("ChangeMe", None, TOO_SHORT),
        (" password ", None, TOO_SHORT),
        (PLACEHOLDER, None, KNOWN_DEFAULT),
        (f"  {PLACEHOLDER.lower()} ", None, KNOWN_DEFAULT),
        (PLACEHOLDER.upper(), None, KNOWN_DEFAULT),
        (PASSPHRASE, OTHER_PASSPHRASE, DIFFER),
        (PASSPHRASE, PASSPHRASE + " ", DIFFER),
        (PASSPHRASE, "", DIFFER),
    ]
    assert len("EXAMPLE-11c") == 11
    for password, again, message in cases:
        answer, _, _ = fresh.step1(password, again)
        assert_step_1(answer, message)
        page = text_of(answer)
        for typed in {password, again or password} - {"", " password "}:
            assert typed not in page and typed.strip() not in page, (typed, message)
        # No password field comes back filled (the word "password" is in the labels).
        assert not re.search(r'<input id="password2?" [^>]*value=', answer.body), message
        assert re.findall(r'<input type="hidden" name="step" value="([^"]*)">',
                          answer.body) == ["password"]
        # The address is kept (as the check would show it); it is not a secret.
        assert f'value="{URL}"' in answer.body, message
    assert fresh.hasher.hashed == 0 and fresh.stub.asked == [] and fresh.pending() == 0
    assert fresh.files() == []
    # A password of exactly 12 characters is long enough.
    answer, _, _ = fresh.step1("EXAMPLE-12ch")
    assert answer.status == 200 and STEP_2 in answer.body


def test_setup_ollama_unreachable_message(fresh):
    """Through the form: an address that does not answer as Ollama blocks setup with the
    check's fixed sentence, never a byte of what the address sent, and nothing is hashed,
    kept or written. Then the same browser enters an address that answers and goes on."""
    stub = fresh.stub

    def closed_port(address, port, timeout):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            free = probe.getsockname()[1]
        return socket.create_connection(("127.0.0.1", free), timeout)

    def timing_out(address, port, timeout):
        raise TimeoutError(ol.EXC_MARK)

    marked = f"<html><script>{ol.BODY_MARK}</script></html>".encode()
    cases = [
        (closed_port, None, ol.REFUSED),
        (timing_out, None, ol.NO_ANSWER),
        (None, ol.http(200, marked), ol.not_the_list(200)),
        (None, ol.http(302, ol.BODY_MARK.encode(),
                       (("Location", f"http://127.0.0.1:9/{ol.BODY_MARK}"),)), ol.REDIRECT),
        (None, ol.http(500, ol.tags("a") + ol.BODY_MARK.encode(), reason=ol.BODY_MARK),
         ol.not_the_list(500)),
        (None, ol.http(200, json.dumps({"models": [ol.BODY_MARK]}).encode()),
         ol.not_the_list(200)),
    ]
    for connect, payload, message in cases:
        stub.connect = connect or stub.server.connect
        stub.payload = payload or b""
        answer, _, _ = fresh.step1()
        assert_step_1(answer, message)
        page = text_of(answer)
        assert ol.BODY_MARK not in page and ol.EXC_MARK not in page, message
        assert PASSPHRASE not in page and f'value="{URL}"' in answer.body, message
    # An address setup may not use: the sentence and its reason, and no connection.
    stub.connect = ol.NoConnect()
    for address in ("http://127.0.0.1:11434", "http://169.254.169.254", "http://bphome:8001"):
        answer, _, _ = fresh.step1(address=address)
        shown = ollama.parse_url(address).display
        reason = stub.check(address).category
        assert reason and re.fullmatch(r"[a-z0-9-]+", reason), reason
        assert_step_1(answer, f"{ol.NOT_ALLOWED.format(shown)} Reason: {reason}.")
    assert stub.connect.calls == []
    # Text that is not an address is not shown again: it may hold a credential.
    answer, _, _ = fresh.step1(address="http://someone:EXAMPLE-cred@ollama.example:11434")
    assert answer.status == 400 and STEP_1 in answer.body
    assert ol.UNSHOWN in text_of(answer) and "EXAMPLE-cred" not in answer.body
    assert re.search(r'<input id="ollama" [^>]*value=""', answer.body)
    assert stub.connect.calls == []

    assert fresh.hasher.hashed == 0 and fresh.pending() == 0 and fresh.files() == []
    assert audit_events(fresh) == []
    # Setup is blocked, not closed: an address that answers goes on to step 2.
    stub.connect, stub.payload = stub.server.connect, ol.http(200, ol.tags(EMBED, JUDGE))
    answer, _, _ = fresh.step1()
    assert answer.status == 200 and STEP_2 in answer.body and fresh.hasher.hashed == 1


def test_setup_lists_missing_models_with_pull_command(fresh):
    """Through the form: step 2 names the models the Ollama has and, for each required
    model it lacks, exactly its pull line. A missing model does not block setup."""
    stub = fresh.stub

    def lines(*names: str) -> tuple[Answer, str]:
        stub.payload = ol.http(200, ol.tags(*names))
        answer, _, _ = fresh.step1()
        assert answer.status == 200 and STEP_2 in answer.body, answer.body[:300]
        return answer, text_of(answer)

    def pull(model: str) -> str:
        return f'<p class="cmd"><code>ollama pull {model}</code></p>'

    answer, page = lines(JUDGE, OTHER_MODEL)
    assert f"<p>Ollama at {URL}: 2 models found.</p>" in page
    assert page.count('<ul class="models">') == 1
    assert [m for m in re.findall(r"<li><code>([^<]*)</code></li>", page)] == [JUDGE, OTHER_MODEL]
    assert page.count("Run this on the machine that runs Ollama:") == 1
    assert page.count(pull(EMBED)) == 1 and "ollama pull " + JUDGE not in page
    assert page.count("ollama pull ") == 1
    assert ol.BODY_MARK not in page  # the digest the stub sent is not shown

    # A required name without a tag means :latest, as Ollama lists it.
    assert ":" not in EMBED
    answer, page = lines(f"{EMBED}:latest", JUDGE)
    assert "ollama pull" not in page and "Run this on the machine" not in page
    assert f"<p>Ollama at {URL}: 2 models found.</p>" in page

    # The count reads as a person says it: one model is "1 model", not "1 models".
    answer, page = lines(JUDGE)
    assert f"<p>Ollama at {URL}: 1 model found.</p>" in page and "1 models" not in page
    for count, said in ((0, "0 models found."), (1, "1 model found."), (2, "2 models found."),
                        (11, "11 models found.")):
        told = setupform.OllamaReport(URL, tuple(f"m{i}:1b" for i in range(count)), ())
        assert told.found_line == f"Ollama at {URL}: {said}", count

    # An Ollama with no model at all: memory's line alone (the judge is the user's choice and
    # never a pull line, Marc's ruling, 2026-11-20), and no list.
    answer, page = lines()
    assert f"<p>Ollama at {URL}: 0 models found.</p>" in page
    assert '<ul class="models">' not in page
    # The sentence is said once, and each missing model has its own line under it.
    assert page.count("Run this on the machine that runs Ollama:") == 1
    assert ("<p>Run this on the machine that runs Ollama:</p>\n"
            f"{pull(EMBED)}\n") in page
    assert re.findall(r'<p class="cmd"><code>([^<]*)</code></p>', page) == [
        f"ollama pull {EMBED}"]
    # The admin command prints the same lines: the sentence once, then a line per model,
    # and no sentence when nothing is missing.
    both = (("one", "x", "ollama pull x"), ("two", "y:1b", "ollama pull y:1b"))
    assert setupform.OllamaReport(URL, ("m:1b",), both).lines() == [
        f"Ollama at {URL}: 1 model found.", "m:1b", setupform.PULL_LINE,
        "ollama pull x", "ollama pull y:1b"]
    assert setupform.OllamaReport(URL, ("m:1b",), ()).lines() == [
        f"Ollama at {URL}: 1 model found.", "m:1b"]

    # The path prefix of the address is kept in the sentence.
    stub.payload = ol.http(200, ol.tags(EMBED, JUDGE))
    answer, _, _ = fresh.step1(address=f"{URL}/ollama/")
    shown = ollama.parse_url(f"{URL}/ollama/").display
    assert f"<p>Ollama at {shown}: 2 models found.</p>" in text_of(answer)
    # Missing models did not block: the code finishes setup.
    answer, key = fresh.set_up()
    assert answer.status == 303 and answer.headers["location"] == "/"


def test_step_two_page_is_the_spec(fresh):
    answer, cookie, token = fresh.step1()
    page = answer.body
    assert answer.status == 200 and answer.headers["cache-control"] == "no-store"
    assert "<h1>Scan this code with your authenticator app</h1>" in page and STEP_2 in page
    assert "<p>Or enter this key:</p>" in page
    key = key_of(answer)
    assert re.fullmatch(r"[A-Z2-7]{32}", key)
    assert f"<code>{' '.join(key[i:i + 4] for i in range(0, 32, 4))}</code>" in page
    assert '<label for="code">6-digit code</label>' in page
    tag = re.search(r'<input id="code" name="code" [^>]*>', page).group(0)
    assert 'autocomplete="one-time-code"' in tag and 'inputmode="numeric"' in tag
    assert '<button type="submit" class="action">Finish setup</button>' in page
    # Bound to the cookie step 1 came with: no new cookie, the same token.
    assert answer.cookies() == [] and CSRF_FIELD.findall(page) == [token, token]
    assert PASSPHRASE not in page and "$argon2" not in page
    assert fresh.pending() == 1 and fresh.hasher.hashed == 1
    # Nothing is on disk yet.
    assert fresh.files() == []


def test_qr_rendered_locally(fresh):
    """The QR code is one inline <svg> made in the app from the otpauth address of the key
    on the page: nothing on the page is fetched from anywhere to draw it."""
    answer, _, _ = fresh.step1()
    page = answer.body
    key = key_of(answer)
    drawn = setupform.qr_svg(totp.uri(key))
    assert drawn.startswith('<svg ') and drawn.endswith("</svg>")
    # Two <svg> elements: the brand mark every page has, and the code.
    assert page.count("<svg") == 2 and f'<div class="qr">{drawn}</div>' in page
    assert 'class="qr-code"' in drawn and "viewBox=" in drawn
    assert f"<title>{setupform.QR_TITLE}</title>" in drawn
    for needle in ("http", "href", "style", "<script", "<image", "<use", "url(", "width=",
                   "data:", "xmlns"):
        assert needle not in drawn, needle
    # The page itself loads its stylesheet, theme script and icon from /static and no more.
    loaded = re.findall(r'(?:src|href)="([^"]*)"', page)
    assert sorted(loaded) == ["#main", "/static/bphome.css", "/static/theme.js"], loaded
    assert "<img" not in page and "<iframe" not in page and "<object" not in page
    # Another key draws another code (the picture is this key's).
    other, _, _ = fresh.step1()
    assert key_of(other) != key and setupform.qr_svg(totp.uri(key_of(other))) != drawn


# ------------------------------------------------------------------ step 2


def test_setup_through_the_form_makes_the_admin_and_signs_in(fresh):
    """A right code: ollama.json, then the admin record, the code's step recorded, one audit
    line, a session, 303 to /. After that /setup only points at /login."""
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    code = fresh.code_of(key)
    assert fresh.files() == [] and audit_events(fresh) == []
    answer = fresh.step2(cookie, token, code)
    assert (answer.status, answer.headers["location"], answer.body) == (303, "/", "")
    assert answer.headers["cache-control"] == "no-store"
    session = answer.cookie(SESSION_COOKIE)
    assert session and len(answer.cookies()) == 1
    assert fresh.files() == ["admin.json", "audit.log", "ollama.json", "totp-last-step"]
    assert fresh.pending() == 0

    record = parse_admin((fresh.data / "admin.json").read_bytes())
    assert record.totp_secret == key and record.password_hash.startswith("$argon2id$")
    assert stat.S_IMODE((fresh.data / "admin.json").stat().st_mode) == 0o400
    assert stat.S_IMODE((fresh.data / "ollama.json").stat().st_mode) == 0o600
    assert json.loads((fresh.data / "ollama.json").read_text()) == {
        "schema": "bp-ollama/1", "url": URL, "checked": "2027-01-15T08:00:00Z",
        "models": [JUDGE, OTHER_MODEL]}
    assert (fresh.data / "totp-last-step").read_text() == f"{totp.step_at(fresh.clock())}\n"
    assert audit_events(fresh) == ["setup-complete"]
    assert fresh.log_lines()[0].endswith(f" ip={IP}\n")

    # The session opens every page; without it the answer is the sign-in page's address.
    for path in ("/", "/system"):
        assert fresh.get(path, f"bp_session={session}").status == 200, path
        without = fresh.get(path)
        assert (without.status, without.headers["location"]) == (302, "/login"), path
    # /setup is over, for GET and for any POST: the overview for the admin who is signed in,
    # the sign-in page for anyone else.
    again = fresh.get("/setup", f"bp_session={session}")
    assert (again.status, again.headers["location"], again.body) == (303, "/", "")
    again = fresh.get("/setup")
    assert (again.status, again.headers["location"], again.body) == (303, "/login", "")
    posted = fresh.step2(cookie, token, code)
    assert (posted.status, posted.headers["location"]) == (303, "/login")
    assert_no_session(posted)
    assert audit_events(fresh) == ["setup-complete", "setup-refused reason=already-done"]

    # The code that finished setup is used up; the next one signs in with the password.
    fresh.secret = key
    refused = fresh.sign_in(code=code)
    assert refused.status == 401
    fresh.clock.t += 30
    assert fresh.sign_in().status == 303


def test_wrong_code_has_five_tries(fresh):
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    wrong = fresh.wrong_code_of(key)
    for attempt in range(1, 5):
        answer = fresh.step2(cookie, token, wrong)
        assert answer.status == 400 and STEP_2 in answer.body, attempt
        assert f'<p class="alert" role="alert">{WRONG_CODE}</p>' in answer.body
        # The key was shown once: the page that asks again does not hold it.
        assert 'class="qr-code"' not in answer.body and not KEY_ON_PAGE.search(answer.body)
        assert key not in answer.body.replace(" ", "") and answer.cookies() == []
        assert CSRF_FIELD.findall(answer.body) == [token, token]
        assert fresh.pending() == 1
    # A code from two steps away is as wrong as any, and it is the fifth try.
    answer = fresh.step2(cookie, token, fresh.code_of(key, 2))
    assert_step_1(answer, TIMED_OUT)
    assert fresh.pending() == 0
    # The right code no longer finishes that setup.
    assert_step_1(fresh.step2(cookie, token, fresh.code_of(key)), TIMED_OUT)
    assert fresh.files() == ["audit.log"]
    assert audit_events(fresh) == ["setup-refused reason=code"] * 5

    # Four wrong codes and then the right one: setup finishes.
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    for _ in range(4):
        assert fresh.step2(cookie, token, fresh.wrong_code_of(key)).status == 400
    for bad in ("", "12345", "1234567", "abcdef", "１２３４５６"):
        assert fresh.pending() == 1
        fresh.app.state.pending.get(cookie, fresh.clock()).tries = 0
        assert fresh.step2(cookie, token, bad).status == 400, bad
    fresh.app.state.pending.get(cookie, fresh.clock()).tries = 4
    answer = fresh.step2(cookie, token, fresh.code_of(key))
    assert answer.status == 303 and answer.cookie(SESSION_COOKIE)


def test_setup_in_progress_lasts_ten_minutes(fresh):
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    fresh.clock.t += 600
    assert_step_1(fresh.step2(cookie, token, fresh.code_of(key)), TIMED_OUT)
    assert fresh.pending() == 0 and fresh.files() == []
    # A post for a setup this app never kept (another cookie's token, or none kept at all).
    other_cookie, other_token = fresh.form("/setup")
    assert_step_1(fresh.step2(other_cookie, other_token, "000000"), TIMED_OUT)

    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    fresh.clock.t += 599
    answer = fresh.step2(cookie, token, fresh.code_of(key))
    assert answer.status == 303 and answer.headers["location"] == "/"


def test_pending_table_limits():
    """At most 16 setups in progress (the one that ends first makes room), each 10 minutes
    from its start, each with 5 tries; kept under the hash of the cookie, never the cookie."""
    from bphome.auth import Enrollment

    table = setupform.PendingTable()
    found = ollama.OllamaAnswer(ok=True, kind="ok", url=URL, models=("a",), category=None,
                                status=200, message="")
    enrollment = Enrollment(password_hash="EXAMPLE-hash", totp_secret="A" * 32)
    assert (setupform.PENDING_S, setupform.MAX_PENDING, setupform.MAX_TRIES) == (600, 16, 5)
    for n in range(16):
        table.put(f"cookie-{n}", enrollment, found, 1000.0 + n)
    assert len(table) == 16 and all(table.get(f"cookie-{n}", 1015.0) for n in range(16))
    assert "cookie-0" not in repr(table._table) and "EXAMPLE-hash" not in repr(table._table)
    table.put("cookie-16", enrollment, found, 1016.0)
    assert len(table) == 16 and table.get("cookie-0", 1016.0) is None
    assert table.get("cookie-1", 1016.0) and table.get("cookie-16", 1016.0)
    # The same cookie again replaces its own setup and takes nobody's place.
    table.put("cookie-16", enrollment, found, 1017.0)
    assert len(table) == 16 and table.get("cookie-16", 1017.0).expires == 1617.0
    assert table.get("cookie-1", 1600.9) is not None
    assert table.get("cookie-1", 1601.0) is None
    for value in (None, "", 7, b"cookie-2", ["cookie-2"]):
        assert table.get(value, 1017.0) is None
        assert table.wrong_code(value) is True
        table.discard(value)
        with pytest.raises(ValueError):
            table.put(value, enrollment, found, 1017.0)
    assert [table.wrong_code("cookie-5") for _ in range(5)] == [False] * 4 + [True]
    assert table.get("cookie-5", 1017.0) is None
    table.discard("cookie-6")
    assert table.get("cookie-6", 1017.0) is None
    table.clear()
    assert len(table) == 0


def test_totp_secret_shown_once(fresh):
    """The key and its QR code are in the one answer to step 1 and nowhere after: not in a
    later GET /setup (which drops the setup and says so), not in the page that asks for the
    code again, not on /login or any page after setup, not in the logs."""
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    assert shown.headers["cache-control"] == "no-store"
    grouped = setupform.grouped(key)
    secret_hash = fresh.app.state.pending.get(cookie, fresh.clock()).enrollment.password_hash

    def assert_absent(answer: Answer, where: str, path: str | None = None) -> None:
        for text in (answer.body, repr(answer.pairs)):
            assert key not in text and grouped not in text, where
            assert key not in text.replace(" ", ""), where
            assert secret_hash not in text and "otpauth" not in text, where
        # The brand mark, and the arrows of the overview's rows and of a page's way back.
        arrows = answer.body.count('<svg class="chev"') + answer.body.count('<a class="back"')
        assert path != "/setup" or arrows == 0, where
        drawn = answer.body.count("<svg") - arrows
        assert 'class="qr-code"' not in answer.body and drawn <= 1, where

    # Another browser's GET does not touch this setup.
    assert_absent(fresh.get("/setup"), "another browser")
    assert fresh.pending() == 1
    # A reload of this browser: the setup is dropped, and the page says so.
    reload = ask(fresh.app, "GET", "/setup", [("Cookie", f"bp_csrf={cookie}"), *NAVIGATION])
    assert reload.status == 200 and 'data-setup="interrupted"' in reload.body
    assert f"<h2>{INTERRUPTED}</h2>" in reload.body
    assert f"<p>{INTERRUPTED_NEXT}</p>" in reload.body
    assert STILL_OPEN not in reload.body and STILL_OPEN_NEXT not in reload.body
    assert '<button type="submit" class="action">Start again</button>' in reload.body
    assert reload.body.count("<form ") == 1 and "<input id=" not in reload.body
    assert_absent(reload, "the reload")
    assert fresh.pending() == 0
    assert_step_1(fresh.step2(cookie, token, fresh.code_of(key)), TIMED_OUT)
    # Its "Start again" button leads to the plain form.
    again_cookie, again_token = reload.cookie(CSRF_COOKIE), CSRF_FIELD.search(reload.body).group(1)
    restart = fresh.post("/setup", {"csrf": again_token, "step": "restart"},
                         f"bp_csrf={again_cookie}")
    assert (restart.status, restart.headers["location"], restart.body) == (303, "/setup", "")
    plain = fresh.get("/setup", f"bp_csrf={again_cookie}")
    assert STEP_1 in plain.body and INTERRUPTED not in plain.body

    # A new setup, with a new key; "Start again" on step 2 drops it too.
    shown, cookie, token = fresh.step1()
    assert key_of(shown) != key
    restart = fresh.post("/setup", {"csrf": token, "step": "restart"}, f"bp_csrf={cookie}")
    assert restart.status == 303 and fresh.pending() == 0

    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    grouped = setupform.grouped(key)
    secret_hash = fresh.app.state.pending.get(cookie, fresh.clock()).enrollment.password_hash
    assert_absent(fresh.step2(cookie, token, fresh.wrong_code_of(key)), "a wrong code")
    done = fresh.step2(cookie, token, fresh.code_of(key))
    assert done.status == 303
    assert_absent(done, "the answer that finishes setup")
    session = f"bp_session={done.cookie(SESSION_COOKIE)}"
    for path in ("/setup", "/login", "/", "/system", "/healthz", "/project"):
        for cookies in (None, session, f"{session}; bp_csrf={cookie}"):
            assert_absent(fresh.get(path, cookies), (path, cookies is not None), path)
    for text in ("".join(fresh.log_lines()), fresh.out.getvalue()):
        assert key not in text and secret_hash not in text and PASSPHRASE not in text


def test_only_a_deliberate_restart_drops_a_setup_in_progress(fresh):
    """Review finding 5. A setup between its steps is dropped by "Start again" (a post with
    the form's token) and by a GET of /setup that the browser marks as a top-level
    navigation nobody else started (Sec-Fetch-Mode: navigate, Sec-Fetch-Dest: document,
    Sec-Fetch-Site: same-origin or none), and by nothing else. Any other GET or HEAD with
    its bp_csrf cookie (an image, a frame, a fetch or a window opened by a page on another
    local port, which the cookie reaches; a client that sends no Sec-Fetch header) leaves
    it as it is: the answer sets no cookie, so the token of the page with the code stays
    good, and carries "Start again" for that same cookie. It says what is true of a setup
    that was kept (review Low 2): it is still open on the page where it was started, and
    "Start again" is for a page that was lost. The sentences of a setup that ended
    ("Setup was interrupted.", "... Start again to get a new one.") are not on it."""
    kept = [
        [],
        [("Sec-Fetch-Mode", "no-cors"), ("Sec-Fetch-Dest", "image"),
         ("Sec-Fetch-Site", "same-site")],
        [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "iframe"),
         ("Sec-Fetch-Site", "same-site")],
        [("Sec-Fetch-Mode", "cors"), ("Sec-Fetch-Dest", "empty"),
         ("Sec-Fetch-Site", "same-origin")],
        # A window another local port opens, or a link on its page.
        [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document"),
         ("Sec-Fetch-Site", "same-site")],
        [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document"),
         ("Sec-Fetch-Site", "cross-site")],
        [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document")],
        [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Site", "same-origin")],
        [("Sec-Fetch-Dest", "document"), ("Sec-Fetch-Site", "none")],
        [("Sec-Fetch-Mode", "Navigate"), ("Sec-Fetch-Dest", "document"),
         ("Sec-Fetch-Site", "same-origin")],
        [("Sec-Fetch-Mode", "navigate, no-cors"), ("Sec-Fetch-Dest", "document"),
         ("Sec-Fetch-Site", "same-origin")],
        # A header that arrives twice is not believed.
        [*NAVIGATION, ("Sec-Fetch-Dest", "image")],
        [*NAVIGATION, ("Sec-Fetch-Site", "same-origin")],
    ]
    for headers in kept:
        assert csrf.is_navigation(headers) is False, headers
        assert csrf.is_navigation([(name.upper(), value) for name, value in headers]) is False
    for site in ("same-origin", "none"):
        assert csrf.is_navigation([*NAVIGATION[:2], ("sec-fetch-site", site)]) is True
        assert csrf.is_navigation({"SEC-FETCH-MODE": "navigate", "Sec-Fetch-Dest": "document",
                                   "sec-fetch-site": site, "Cookie": "a=b"}) is True

    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    jar = ("Cookie", f"bp_csrf={cookie}")
    entry = fresh.app.state.pending.get(cookie, fresh.clock())
    assert entry is not None
    for method in ("GET", "HEAD"):
        for headers in kept + ([NAVIGATION] if method == "HEAD" else []):
            answer = ask(fresh.app, method, "/setup", [jar, *headers])
            assert answer.status == 200 and answer.cookies() == [], (method, headers)
            assert fresh.app.state.pending.get(cookie, fresh.clock()) is entry, (method, headers)
            assert key not in answer.body.replace(" ", ""), (method, headers)
            assert 'class="qr-code"' not in answer.body, (method, headers)
            if method == "GET":
                assert 'data-setup="interrupted"' in answer.body, headers
                assert f"<h2>{STILL_OPEN}</h2>" in answer.body, headers
                assert f"<p>{STILL_OPEN_NEXT}</p>" in answer.body, headers
                assert INTERRUPTED not in answer.body, headers
                assert "interrupted." not in answer.body, headers
                assert INTERRUPTED_NEXT not in answer.body, headers
                assert answer.body.count("<form ") == 1 and "<input id=" not in answer.body
                # The one form is "Start again" for the cookie the request brought.
                assert CSRF_FIELD.search(answer.body).group(1) == token, headers
                assert '<input type="hidden" name="step" value="restart">' in answer.body
    # Another browser's cookie, or none, never meets this setup.
    assert STEP_1 in fresh.get("/setup").body and fresh.pending() == 1
    # After all of that the page with the code still finishes the setup.
    done = fresh.step2(cookie, token, fresh.code_of(key))
    assert (done.status, done.headers["location"]) == (303, "/")


def test_start_again_and_a_reload_drop_a_setup_in_progress(fresh):
    """The other half of review finding 5: the deliberate ways still work. A client without
    Sec-Fetch headers starts again with the button of the page it is shown; a browser's
    own navigation to /setup drops the setup as before and gets a new cookie; and a setup
    nobody finishes ends by itself after 10 minutes."""
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    shown_again = fresh.get("/setup", f"bp_csrf={cookie}")  # no Sec-Fetch header at all
    assert 'data-setup="interrupted"' in shown_again.body and fresh.pending() == 1
    assert STILL_OPEN in shown_again.body and INTERRUPTED not in shown_again.body
    restart = fresh.post("/setup", {"csrf": CSRF_FIELD.search(shown_again.body).group(1),
                                    "step": "restart"}, f"bp_csrf={cookie}")
    assert (restart.status, restart.headers["location"], restart.body) == (303, "/setup", "")
    assert fresh.pending() == 0
    plain = fresh.get("/setup", f"bp_csrf={cookie}")
    assert STEP_1 in plain.body and INTERRUPTED not in plain.body
    assert plain.cookie(CSRF_COOKIE) not in (None, cookie)
    assert_step_1(fresh.step2(cookie, token, fresh.code_of(key)), TIMED_OUT)

    for site in ("same-origin", "none"):
        shown, cookie, token = fresh.step1()
        key = key_of(shown)
        reload = ask(fresh.app, "GET", "/setup", [
            ("Cookie", f"bp_csrf={cookie}"), *NAVIGATION[:2], ("Sec-Fetch-Site", site)])
        assert reload.status == 200 and 'data-setup="interrupted"' in reload.body, site
        assert f"<h2>{INTERRUPTED}</h2>" in reload.body and STILL_OPEN not in reload.body, site
        assert fresh.pending() == 0, site
        assert reload.cookie(CSRF_COOKIE) not in (None, cookie), site
        assert_step_1(fresh.step2(cookie, token, fresh.code_of(key)), TIMED_OUT)

    shown, cookie, token = fresh.step1()
    assert fresh.get("/setup", f"bp_csrf={cookie}").cookies() == []
    fresh.clock.t += setupform.PENDING_S
    late = fresh.get("/setup", f"bp_csrf={cookie}")
    assert STEP_1 in late.body and INTERRUPTED not in late.body and fresh.pending() == 0


def test_setup_form_checks_origin_token_and_fields(fresh):
    """A post to /setup is acted on only from this origin, with the token of the cookie it
    carries, and with exactly the fields of the step it names."""
    cookie, token = fresh.form("/setup")
    good = {"csrf": token, "step": "password", "password": PASSPHRASE,
            "password2": PASSPHRASE, "ollama": URL}
    jar = f"bp_csrf={cookie}"
    other_cookie, other_token = fresh.form("/setup")
    refusals = [
        (good, jar, {"origin": "http://rebind.example:8180"}),
        (good, jar, {"origin": None}),
        (good, jar, {"origin": "null"}),
        (good, None, {}),
        (good, f"bp_csrf={other_cookie}", {}),
        ({**good, "csrf": other_token}, jar, {}),
        ({**good, "csrf": ""}, jar, {}),
        ({k: v for k, v in good.items() if k != "csrf"}, jar, {}),
        # Two values, neither the token's (one of them the token's is accepted: blocker 0,
        # test_a_stale_csrf_cookie_does_not_block_setup).
        (good, f"bp_csrf={other_cookie}; bp_csrf={csrf.new_cookie()}", {}),
    ]
    for fields, cookies, how in refusals:
        answer = fresh.post("/setup", fields, cookies, **how)
        assert answer.status == 403, (answer.status, how, answer.body[:200])
        assert home_app.FORM_EXPIRED in answer.body and STEP_2 not in answer.body
        assert_no_session(answer)
    malformed = [
        {**good, "step": "code"},
        {**good, "step": "restart"},
        {**good, "step": "finish"},
        {k: v for k, v in good.items() if k != "step"},
        {k: v for k, v in good.items() if k != "password2"},
        {**good, "next": "/system"},
        {"csrf": token, "step": "code", "code": "000000", "password": PASSPHRASE},
        {"csrf": token, "step": "restart", "code": "000000"},
    ]
    for fields in malformed:
        answer = fresh.post("/setup", fields, jar)
        assert answer.status == 403, (answer.status, sorted(fields), answer.body[:200])
        assert home_app.FORM_EXPIRED in answer.body
        assert STEP_2 not in answer.body and PASSPHRASE not in answer.body
    answer = fresh.post("/setup", good, jar, content_type="multipart/form-data; boundary=x")
    assert answer.status == 403
    big = {**good, "password": "x" * 8200}
    assert fresh.post("/setup", big, jar).status == 413
    assert fresh.stub.asked == [] and fresh.hasher.hashed == 0 and fresh.pending() == 0
    assert audit_events(fresh) == ["setup-refused reason=csrf"] * (len(refusals) + len(malformed) + 2)
    assert fresh.files() == ["audit.log"]
    # The token is this cookie's, and it still works.
    assert fresh.post("/setup", good, jar).status == 200


# ------------------------------------------------------------------ blocker 0: the bp_csrf cookie

# Release-one blocker 0 (lane 1's packet capture and dup-cookie probe): Chrome asked for
# /favicon.ico after GET /setup, the gate sent it 302 /setup, Chrome followed that as an image
# and the form page's new bp_csrf cookie voided the form on screen; and a request with two
# bp_csrf cookies was refused whatever it carried. What a browser sends for a sub-resource:
IMAGE = [("Sec-Fetch-Mode", "no-cors"), ("Sec-Fetch-Dest", "image"),
         ("Sec-Fetch-Site", "same-origin")]
NOT_DOCUMENTS = [
    IMAGE,
    [("Sec-Fetch-Mode", "no-cors"), ("Sec-Fetch-Dest", "script"), ("Sec-Fetch-Site", "same-site")],
    [("Sec-Fetch-Mode", "cors"), ("Sec-Fetch-Dest", "empty"), ("Sec-Fetch-Site", "same-origin")],
    [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "iframe"),
     ("Sec-Fetch-Site", "same-origin")],
    [("Sec-Fetch-Dest", "style")],
    # A header that arrives twice is not believed (is_navigation's rule), even as document.
    [*NAVIGATION, ("Sec-Fetch-Dest", "document")],
    [("Sec-Fetch-Dest", "document"), ("Sec-Fetch-Dest", "image")],
]
# A navigation from anywhere, and a client that sends no Sec-Fetch-Dest at all (curl, these
# tests), keep the form and its new cookie.
DOCUMENTS = [
    NAVIGATION,
    [],
    [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document"),
     ("Sec-Fetch-Site", "cross-site")],
    [("Sec-Fetch-Site", "same-origin")],
]


@pytest.fixture
def signed_up(tmp_path, secrets_dir) -> Site:  # noqa: F811
    """The app with an admin, beside ``fresh``: for /login."""
    where = tmp_path / "signed-up"
    where.mkdir()
    return Site(where, secrets_dir)


def assert_expired(answer: Answer, what: object) -> None:
    assert answer.status == 403, (what, answer.status, answer.body[:200])
    assert home_app.FORM_EXPIRED in answer.body and STEP_2 not in answer.body, what
    assert_no_session(answer)


def test_a_form_page_sets_its_cookie_only_for_a_document(fresh, signed_up):
    """GET and HEAD of /setup and /login fetched as anything but a document (an image, a
    script, a fetch, a frame; Sec-Fetch-Dest sent twice) answer 204 with no body and no
    Set-Cookie, so the cookie of the form on screen stays the browser's. A navigation, from
    anywhere, and a request without Sec-Fetch-Dest get the form and one new bp_csrf cookie,
    as before."""
    for app, path in ((fresh.app, "/setup"), (signed_up.app, "/login")):
        for headers in NOT_DOCUMENTS:
            for method in ("GET", "HEAD"):
                answer = ask(app, method, path, headers)
                assert (answer.status, answer.body) == (204, ""), (path, method, headers,
                                                                   answer.cookies())
                assert answer.cookies() == [], (path, method, headers)
                assert answer.headers["cache-control"] == "no-store", (path, headers)
        for headers in DOCUMENTS:
            answer = ask(app, "GET", path, headers)
            assert answer.status == 200 and CSRF_FIELD.search(answer.body), (path, headers)
            assert len(answer.cookies()) == 1 and answer.cookie(CSRF_COOKIE), (path, headers)
    for headers in NOT_DOCUMENTS:
        assert csrf.is_document(headers) is False, headers
        assert csrf.is_document([(name.upper(), value) for name, value in headers]) is False
    for headers in DOCUMENTS:
        assert csrf.is_document(headers) is True, headers
    assert csrf.is_document({"SEC-FETCH-DEST": "document", "Cookie": "a=b"}) is True
    assert csrf.is_document({"sec-fetch-dest": "image"}) is False


# A script's fetch() from this origin: not a document.
EMPTY_DEST = [("Sec-Fetch-Mode", "cors"), ("Sec-Fetch-Dest", "empty"),
              ("Sec-Fetch-Site", "same-origin")]


def assert_told_nothing(answer: Answer, what: object) -> None:
    """The answer form_page gives a non-document fetch: 204, no body, no cookie, no-store."""
    assert (answer.status, answer.body, answer.cookies()) == (204, "", []), (
        what, answer.status, answer.cookies(), answer.body[:200])
    assert answer.headers["cache-control"] == "no-store", what


def test_a_non_document_setup_post_gets_no_form_page(fresh, monkeypatch):
    """Security review of blocker 0, Low 1: every setup answer that form_page serves gives
    a non-document fetch (Sec-Fetch-Dest: empty) 204, no body and no Set-Cookie: the
    password refused, the two passwords differ, the Ollama check's 400, the hash that
    failed (503), and the two timed-out pages (no setup in progress; the fifth wrong
    code). Each check behind the answer still runs."""
    cookie, token = fresh.form("/setup")

    def post(fields: dict[str, str], jar: str) -> Answer:
        return fresh.post("/setup", fields, f"bp_csrf={jar}", extra=EMPTY_DEST)

    short = {**password_fields(token), "password": "EXAMPLE-11c", "password2": "EXAMPLE-11c"}
    assert_told_nothing(post(short, cookie), "too short")
    assert_told_nothing(post({**password_fields(token), "password2": OTHER_PASSPHRASE}, cookie),
                        "the passwords differ")
    assert fresh.stub.asked == []

    def timing_out(address, port, timeout):
        raise TimeoutError("EXAMPLE no answer")

    fresh.stub.connect = timing_out
    assert_told_nothing(post(password_fields(token), cookie), "the Ollama check")
    assert fresh.stub.asked == [URL] and fresh.hasher.hashed == 0
    fresh.stub.connect = fresh.stub.server.connect

    def failing(password):
        raise argon2.exceptions.HashingError("EXAMPLE cannot hash")

    with monkeypatch.context() as patched:
        patched.setattr(fresh.hasher, "hash", failing)
        assert_told_nothing(post(password_fields(token), cookie), "the hash failed")
    assert len(fresh.stub.asked) == 2 and fresh.pending() == 0

    assert_told_nothing(post(fresh.code_fields(token, "000000"), cookie), "no setup in progress")

    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    for attempt in range(4):
        assert fresh.step2(cookie, token, fresh.wrong_code_of(key)).status == 400, attempt
    assert_told_nothing(post(fresh.code_fields(token, fresh.wrong_code_of(key)), cookie),
                        "the fifth wrong code")
    assert fresh.pending() == 0
    assert audit_events(fresh) == ["setup-refused reason=code"] * 5


def test_a_missing_setup_in_step_1_times_out(fresh, monkeypatch):
    """Review b0on58v2, Low 1: step 1's own timed-out answer, setup_password's defensive
    `entry is None` branch.
    - PendingTable cannot reach that branch today: a full table makes way before put stores
      the new setup, and put and get run back to back with the same `now` (app.py says
      why). So put is wrapped here to lose the entry it stores, which stands in for a setup
      that is missing.
    - The answer is the step 1 form, "Setup timed out", with a new bp_csrf cookie; fetched
      as a non-document, it is a 204 with nothing. Each post is counted at the wrapped put,
      so the second one, too, passed every earlier check of step 1 (each of which also
      answers a non-document with nothing) and reached that branch.
    - Its call took `request` only after #73 met #58, in a hunk git merged without a
      conflict (app.py, setup_password); without it, the answer was a 500."""
    table = fresh.app.state.pending
    put = table.put
    puts: list[str] = []

    def put_then_lose(cookie, enrollment, ollama, now):
        puts.append(cookie)
        put(cookie, enrollment, ollama, now)
        table.discard(cookie)

    monkeypatch.setattr(table, "put", put_then_lose)
    answer, first, _token = fresh.step1()
    assert_step_1(answer, TIMED_OUT)
    assert puts == [first]
    assert fresh.pending() == 0 and fresh.files() == []
    cookie, token = fresh.form("/setup")
    assert_told_nothing(fresh.post("/setup", password_fields(token), f"bp_csrf={cookie}",
                                   extra=EMPTY_DEST), "a missing setup in step 1")
    assert puts == [first, cookie]
    assert fresh.pending() == 0 and fresh.files() == []


def test_a_non_document_sign_in_gets_no_form_page(signed_up):
    """The same on /login: a wrong sign-in (401) and a locked-out one (429) fetched as a
    non-document are 204 with no body and no cookie; each failure is still counted and
    logged, and the locked-out answer still carries Retry-After."""
    site = signed_up

    def attempt(password: str) -> Answer:
        cookie, token = site.form()
        return site.post("/login", {"csrf": token, "password": password, "code": site.code()},
                         f"bp_csrf={cookie}", extra=EMPTY_DEST)

    start = site.clock.t
    for n in range(5):
        site.clock.t = start + 10 * n
        wrong = attempt(OTHER_PASSPHRASE)
        assert_told_nothing(wrong, ("a wrong sign-in", n))
        assert "retry-after" not in wrong.headers
    assert site.hasher.verified == 5 and site.failures() != ""
    site.clock.t = start + 60
    locked = attempt(PASSPHRASE)
    assert_told_nothing(locked, "locked out")
    assert locked.headers["retry-after"] == "840" and site.hasher.verified == 5
    events = [line.split(" bphome ", 1)[1].rsplit(" ip=", 1)[0] for line in site.log_lines()]
    assert events == ["login-failed reason=credentials"] * 5 + [
        "login-failed reason=rate-limited"], events


def test_an_image_fetch_does_not_void_the_form_on_screen(fresh, signed_up):
    """Lane 1's capture, offline: the browser loads the form, then follows the favicon's
    redirect to the same path as an image with the cookie it holds, keeping any cookie that
    answer sets, as a browser does. The form on screen is then posted with that jar and is
    not refused as expired."""
    jars = {}
    for site, path in ((fresh, "/setup"), (signed_up, "/login")):
        page = ask(site.app, "GET", path, NAVIGATION)
        cookie, token = page.cookie(CSRF_COOKIE), CSRF_FIELD.search(page.body).group(1)
        image = ask(site.app, "GET", path, [("Cookie", f"bp_csrf={cookie}"), *IMAGE])
        jars[path] = (image.cookie(CSRF_COOKIE) or cookie, token)
    jar, token = jars["/setup"]
    answer = fresh.post("/setup", {"csrf": token, "step": "password", "password": PASSPHRASE,
                                   "password2": PASSPHRASE, "ollama": URL}, f"bp_csrf={jar}")
    assert answer.status != 403 and home_app.FORM_EXPIRED not in answer.body, answer.status
    assert key_of(answer) and STEP_2 in answer.body
    jar, token = jars["/login"]
    answer = signed_up.post("/login", {"csrf": token, "password": PASSPHRASE,
                                       "code": signed_up.code()}, f"bp_csrf={jar}")
    assert answer.status != 403 and home_app.FORM_EXPIRED not in answer.body, answer.status
    assert answer.status == 303 and answer.cookie(SESSION_COOKIE)


def test_a_stale_csrf_cookie_does_not_block_setup(fresh):
    """Lane 1's dup-cookie probe: a browser can hold a stale bp_csrf beside the new one (under
    another Path or host attribute) and send both. The post is accepted when exactly one of
    the distinct values carries the submitted token, and that value is the one the setup is
    kept under for step 2. Two values neither of which is the token's are refused; a value
    repeated counts once; a right value from another origin is still refused."""
    cookie, token = fresh.form("/setup")
    stale, _stale_token = fresh.form("/setup")
    never_issued = csrf.new_cookie()

    def step_1(token_: str) -> dict[str, str]:
        return {"csrf": token_, "step": "password", "password": PASSPHRASE,
                "password2": PASSPHRASE, "ollama": URL}

    for jar in (f"bp_csrf={stale}; bp_csrf={never_issued}", f"bp_csrf={stale}; bp_csrf={stale}"):
        assert_expired(fresh.post("/setup", step_1(token), jar), jar)
    for how in ({"origin": "http://rebind.example:8180"}, {"origin": None}, {"origin": "null"},
                {"extra": [("Origin", "http://bphome:8180")]}):
        assert_expired(fresh.post("/setup", step_1(token), f"bp_csrf={stale}; bp_csrf={cookie}",
                                  **how), how)
    assert fresh.stub.asked == [] and fresh.pending() == 0

    # One right value, sent twice, is one value.
    repeated = fresh.post("/setup", step_1(token), f"bp_csrf={cookie}; bp_csrf={cookie}")
    assert repeated.status == 200 and key_of(repeated) and STEP_2 in repeated.body
    assert fresh.app.state.pending.get(cookie, fresh.clock()) is not None

    # A GET /setup navigation with two cookies, one of which holds the setup, drops that
    # setup as it would for one cookie, and the page says so (review 1, Medium).
    nav = ask(fresh.app, "GET", "/setup", [("Cookie", f"bp_csrf={stale}; bp_csrf={cookie}"),
                                           *NAVIGATION])
    assert nav.status == 200 and f"<h2>{INTERRUPTED}</h2>" in nav.body
    assert nav.cookie(CSRF_COOKIE) not in (None, cookie, stale) and fresh.pending() == 0

    # A stale value beside the right one: step 1 is accepted and kept under the right value,
    # and step 2 finds it there, the two values in the other order, in two Cookie headers.
    valid, valid_token = fresh.form("/setup")
    shown = fresh.post("/setup", step_1(valid_token), f"bp_csrf={stale}; bp_csrf={valid}")
    assert shown.status == 200 and STEP_2 in shown.body, (shown.status, shown.body[:200])
    key = key_of(shown)
    assert fresh.app.state.pending.get(valid, fresh.clock()) is not None
    assert fresh.app.state.pending.get(stale, fresh.clock()) is None
    done = fresh.post("/setup", fresh.code_fields(valid_token, fresh.code_of(key)), None,
                      extra=[("Cookie", f"bp_csrf={valid}"), ("Cookie", f"bp_csrf={stale}")])
    assert (done.status, done.headers["location"]) == (303, "/"), (done.status, done.body[:200])
    assert done.cookie(SESSION_COOKIE)
    events = audit_events(fresh)
    assert events == ["setup-refused reason=csrf"] * 6 + ["setup-complete"], events


# The expiring Set-Cookie headers a document GET of a form page sends when the request
# carries bp_csrf more than once (Marc's wording of the fix, 2026-11-20: "GET /setup expires
# stale bp_csrf cookies"): the two paths of the form routes, never Path=/.
EXPIRING = [f"bp_csrf=; Max-Age=0; HttpOnly; SameSite=Strict; Path={path}"
            for path in ("/setup", "/login")]
CROSS_SITE_NAVIGATION = [("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document"),
                         ("Sec-Fetch-Site", "cross-site")]


def password_fields(token: str) -> dict[str, str]:
    return {"csrf": token, "step": "password", "password": PASSPHRASE, "password2": PASSPHRASE,
            "ollama": URL}


def test_a_stale_cookie_does_not_void_a_setup_between_its_steps(fresh):
    """Review 1, Medium: with a stale bp_csrf beside O, step 1 is kept under O; a navigation
    that another site started (a window a page on another local port opens) then gets the
    "still open" page bound to O, with no cookie, exactly as with O alone; and step 2 with
    O's token still finishes the setup."""
    stale = csrf.new_cookie()
    cookie, token = fresh.form("/setup")
    jar = f"bp_csrf={stale}; bp_csrf={cookie}"
    key = key_of(fresh.post("/setup", password_fields(token), jar))
    away = ask(fresh.app, "GET", "/setup", [("Cookie", jar), *CROSS_SITE_NAVIGATION])
    assert away.status == 200 and away.cookies() == [], (away.status, away.cookies())
    assert f"<h2>{STILL_OPEN}</h2>" in away.body and INTERRUPTED not in away.body
    assert CSRF_FIELD.search(away.body).group(1) == token
    assert fresh.app.state.pending.get(cookie, fresh.clock()) is not None
    done = fresh.post("/setup", fresh.code_fields(token, fresh.code_of(key)), jar)
    assert (done.status, done.headers["location"]) == (303, "/"), (done.status, done.body[:200])


def test_a_reload_with_a_stale_cookie_drops_the_setup(fresh):
    """The same two cookies, then the browser's own reload: the setup is dropped and the page
    says it was interrupted, with a new cookie after the expiring ones; step 2 with O's token
    has nothing left to finish."""
    stale = csrf.new_cookie()
    cookie, token = fresh.form("/setup")
    jar = f"bp_csrf={stale}; bp_csrf={cookie}"
    key = key_of(fresh.post("/setup", password_fields(token), jar))
    reload = ask(fresh.app, "GET", "/setup", [("Cookie", jar), *NAVIGATION])
    assert reload.status == 200 and f"<h2>{INTERRUPTED}</h2>" in reload.body
    assert STILL_OPEN not in reload.body and fresh.pending() == 0
    assert reload.cookies()[:2] == EXPIRING and len(reload.cookies()) == 3, reload.cookies()
    assert reload.cookie(CSRF_COOKIE) not in (None, stale, cookie)
    assert_step_1(fresh.post("/setup", fresh.code_fields(token, fresh.code_of(key)), jar),
                  TIMED_OUT)


def test_two_setups_in_progress_in_one_request(fresh):
    """Two values that each hold a setup (it should never happen): a navigation drops both and
    says the setup was interrupted; anything else gets 204, no-store, no cookie, and both are
    left as they are."""
    first, first_token = fresh.form("/setup")
    second, second_token = fresh.form("/setup")
    key_of(fresh.post("/setup", password_fields(first_token), f"bp_csrf={first}"))
    key_of(fresh.post("/setup", password_fields(second_token), f"bp_csrf={second}"))
    jar = ("Cookie", f"bp_csrf={first}; bp_csrf={second}")
    for method, headers in (("GET", []), ("GET", IMAGE), ("GET", CROSS_SITE_NAVIGATION),
                            ("HEAD", NAVIGATION)):
        answer = ask(fresh.app, method, "/setup", [jar, *headers])
        assert (answer.status, answer.body, answer.cookies()) == (204, "", []), headers
        assert answer.headers["cache-control"] == "no-store" and fresh.pending() == 2
    nav = ask(fresh.app, "GET", "/setup", [jar, *NAVIGATION])
    assert nav.status == 200 and f"<h2>{INTERRUPTED}</h2>" in nav.body and fresh.pending() == 0
    assert nav.cookies()[:2] == EXPIRING and nav.cookie(CSRF_COOKIE) not in (None, first, second)


def test_a_document_get_with_two_cookies_expires_the_stale_paths(fresh, signed_up):
    """A document GET of /setup or /login that carries bp_csrf more than once also expires
    bp_csrf at Path=/setup and Path=/login, before the new Path=/ cookie; Path=/ itself is
    never expired (the new cookie replaces it). One cookie, or a non-document fetch, sends no
    expiry."""
    a, b = csrf.new_cookie(), csrf.new_cookie()
    for app, path in ((fresh.app, "/setup"), (signed_up.app, "/login")):
        for jar in (f"bp_csrf={a}; bp_csrf={b}", f"bp_csrf={a}; bp_csrf={a}"):
            for headers in (NAVIGATION, []):
                answer = ask(app, "GET", path, [("Cookie", jar), *headers])
                cookies = answer.cookies()
                assert answer.status == 200 and cookies[:2] == EXPIRING, (path, jar, cookies)
                assert len(cookies) == 3 and answer.cookie(CSRF_COOKIE) not in (None, a, b)
                assert cookies[2].endswith("Path=/") and "Max-Age" not in cookies[2]
        one = ask(app, "GET", path, [("Cookie", f"bp_csrf={a}"), *NAVIGATION])
        assert len(one.cookies()) == 1 and one.cookie(CSRF_COOKIE), one.cookies()
        image = ask(app, "GET", path, [("Cookie", f"bp_csrf={a}; bp_csrf={b}"), *IMAGE])
        assert (image.status, image.cookies()) == (204, [])
    assert csrf.expire_cookie("/setup") == EXPIRING[0]
    with pytest.raises(ValueError):
        csrf.expire_cookie("/")


def test_more_than_eight_csrf_values_are_refused(fresh):
    """Review 1, Low 3: a post that carries more than 8 distinct bp_csrf values is refused as
    any CSRF failure, before a token is checked; a GET treats it as no matching value."""
    cookie, token = fresh.form("/setup")
    others = [csrf.new_cookie() for _ in range(8)]
    nine = "; ".join(f"bp_csrf={value}" for value in [*others, cookie])
    eight = "; ".join(f"bp_csrf={value}" for value in [*others[:7], cookie, cookie])
    assert_expired(fresh.post("/setup", password_fields(token), nine), "nine values")
    assert fresh.pending() == 0 and fresh.stub.asked == []
    key_of(fresh.post("/setup", password_fields(token), eight))
    # Nine values, one of them holding the setup: no match, so a navigation gets a new form
    # and the setup is left alone; eight values find it.
    nav = ask(fresh.app, "GET", "/setup", [("Cookie", nine), *NAVIGATION])
    assert nav.status == 200 and STEP_1 in nav.body and INTERRUPTED not in nav.body
    assert fresh.app.state.pending.get(cookie, fresh.clock()) is not None
    kept = ask(fresh.app, "GET", "/setup", [("Cookie", eight)])
    assert f"<h2>{STILL_OPEN}</h2>" in kept.body and kept.cookies() == []
    assert csrf.MAX_COOKIES == 8
    assert csrf.match_cookie(SITE_KEY, [*others, cookie], token) is None
    assert csrf.match_cookie(SITE_KEY, [*others[:7], cookie, cookie], token) == cookie
    assert csrf.candidates([*others, cookie]) == []
    assert csrf.candidates([cookie, cookie, others[0]]) == [cookie, others[0]]
    assert audit_events(fresh) == ["setup-refused reason=csrf"]


def test_a_stale_csrf_cookie_does_not_block_sign_in(signed_up):
    """The same rule on /login: a stale bp_csrf beside the form's own signs in; two values
    neither of which is the token's, or the right one from another origin, do not."""
    site = signed_up
    cookie, token = site.form()
    stale, _stale_token = site.form()
    good = {"csrf": token, "password": PASSPHRASE, "code": site.code()}
    for jar, how in ((f"bp_csrf={stale}; bp_csrf={csrf.new_cookie()}", {}),
                     (f"bp_csrf={stale}; bp_csrf={cookie}", {"origin": "http://example.invalid"})):
        answer = site.post("/login", good, jar, **how)
        assert answer.status == 403 and home_app.FORM_EXPIRED in answer.body, (jar, how)
        assert_no_session(answer)
    assert site.hasher.verified == 0
    answer = site.post("/login", good, f"bp_csrf={cookie}; bp_csrf={stale}")
    assert answer.status == 303 and answer.cookie(SESSION_COOKIE), (answer.status,
                                                                    answer.body[:200])


def test_the_duplicate_cookie_rule(monkeypatch):
    """csrf.cookie_values gives every bp_csrf value of the request, in order, from every
    Cookie header; csrf.match_cookie gives the one distinct value whose token was submitted,
    or None when none is or more than one is."""
    first, second = csrf.new_cookie(), csrf.new_cookie()
    scope = {"headers": [(b"cookie", f"a=1; bp_csrf={first}; bp_csrfx=2".encode()),
                         (b"host", b"bphome:8180"),
                         (b"Cookie", f" bp_csrf={second} ; bp_csrf={first}".encode())]}
    assert csrf.cookie_values(scope) == [first, second, first]
    assert csrf.cookie_values({"headers": []}) == []
    # One parser (review 1, Low 5): gate.cookie_values reads every cookie for both modules,
    # and gate.cookie is built on it (a name sent twice is still no value).
    assert csrf.cookie_values(scope) == gates.cookie_values(scope, csrf.COOKIE_NAME)
    assert gates.cookie_values(scope, "a") == ["1"] and gates.cookie(scope, "a") == "1"
    assert gates.cookie(scope, csrf.COOKIE_NAME) is None and gates.cookie(scope, "b") is None
    assert '.split(";")' not in Path(csrf.__file__).read_text()
    token = csrf.token(SITE_KEY, second)
    assert csrf.match_cookie(SITE_KEY, [first, second, first], token) == second
    assert csrf.match_cookie(SITE_KEY, [second, second], token) == second
    assert csrf.match_cookie(SITE_KEY, [first], token) is None
    assert csrf.match_cookie(SITE_KEY, [], token) is None
    assert csrf.match_cookie(SITE_KEY, [second, "not-a-cookie"], token) == second
    assert csrf.match_cookie(SITE_KEY, [second], None) is None
    assert csrf.match_cookie(SITE_KEY, [second], second) is None
    # More than one distinct value that validates is refused (it cannot happen with HMAC-SHA256;
    # a token function that validates every value stands in for it).
    monkeypatch.setattr(csrf, "token", lambda _key, _bound: token)
    assert csrf.match_cookie(SITE_KEY, [first, second], token) is None
    assert csrf.match_cookie(SITE_KEY, [first, first], token) == first


def test_setup_twice_keeps_first_admin(fresh):
    """A second complete run of the form, by a browser that was between the steps when the
    first one finished or that starts afterwards: /login, and the record's bytes and file
    are the first admin's."""
    early, early_cookie, early_token = fresh.step1(OTHER_PASSPHRASE)
    early_key = key_of(early)
    answer, key = fresh.set_up()
    assert answer.status == 303 and answer.headers["location"] == "/"
    record = fresh.data / "admin.json"
    before = (record.read_bytes(), record.stat().st_ino, record.stat().st_mtime_ns)
    ollama_before = (fresh.data / "ollama.json").read_bytes()
    fresh.stub.payload = ol.http(200, ol.tags(EMBED))

    fresh.clock.t += 30
    late = fresh.step2(early_cookie, early_token, fresh.code_of(early_key))
    assert (late.status, late.headers["location"], late.body) == (303, "/login", "")
    assert_no_session(late)
    get = fresh.get("/setup")
    assert (get.status, get.headers["location"]) == (303, "/login")
    assert get.cookies() == []
    cookie, token = early_cookie, early_token
    step1 = fresh.post("/setup", {"csrf": token, "step": "password", "password": OTHER_PASSPHRASE,
                                  "password2": OTHER_PASSPHRASE, "ollama": URL},
                       f"bp_csrf={cookie}")
    assert (step1.status, step1.headers["location"]) == (303, "/login")
    assert_no_session(step1)

    assert (record.read_bytes(), record.stat().st_ino, record.stat().st_mtime_ns) == before
    assert (fresh.data / "ollama.json").read_bytes() == ollama_before
    assert parse_admin(before[0]).totp_secret == key != early_key
    assert fresh.pending() == 0 and fresh.hasher.hashed == 2
    assert audit_events(fresh) == ["setup-complete"] + ["setup-refused reason=already-done"] * 2
    # The first admin's password signs in; the second browser's does not.
    fresh.secret = key
    assert fresh.sign_in(OTHER_PASSPHRASE).status == 401
    fresh.clock.t += 30
    assert fresh.sign_in().status == 303


def test_two_browsers_race_one_admin(fresh):
    """Two browsers, each with its own password and key, post their right codes together:
    one admin record, one session, and the other is sent to /login."""
    first, first_cookie, first_token = fresh.step1(PASSPHRASE)
    second, second_cookie, second_token = fresh.step1(OTHER_PASSPHRASE)
    keys = [key_of(first), key_of(second)]
    assert keys[0] != keys[1] and fresh.pending() == 2

    async def together():
        return await asyncio.gather(
            fresh.posting("/setup", fresh.code_fields(first_token, fresh.code_of(keys[0])),
                          f"bp_csrf={first_cookie}"),
            fresh.posting("/setup", fresh.code_fields(second_token, fresh.code_of(keys[1])),
                          f"bp_csrf={second_cookie}"))

    answers = asyncio.run(together())
    assert [a.status for a in answers] == [303, 303]
    assert sorted(a.headers["location"] for a in answers) == ["/", "/login"]
    winner = next(i for i, a in enumerate(answers) if a.headers["location"] == "/")
    assert answers[winner].cookie(SESSION_COOKIE)
    assert_no_session(answers[1 - winner])
    assert [name for name in fresh.files() if "admin" in name] == ["admin.json"]
    assert parse_admin((fresh.data / "admin.json").read_bytes()).totp_secret == keys[winner]
    assert sorted(audit_events(fresh)) == ["setup-complete", "setup-refused reason=already-done"]
    assert fresh.pending() == 0
    # The loser's session never existed; the winner's opens the pages.
    assert fresh.get("/", f"bp_session={answers[winner].cookie(SESSION_COOKIE)}").status == 200


def test_the_browser_that_loses_the_race_leaves_the_winner_s_ollama_address(fresh, monkeypatch):
    """Two browsers, each with an Ollama address of its own, post their right codes
    together, in either order. ollama.json is written before the admin record (spec 2.5:
    the record's link is the commit), so a browser that loses must not get as far as
    writing it. In one process it never does: from step 2's look at the state under its
    lock to the link nothing is awaited, and the winner drops every setup in progress
    before it gives way. So ollama.json is written once, with the winner's address. (A
    record that another process publishes between that look and the link is the case
    SECURITY.md records: the app is one process.)

    Both posts are past the route's first look at the state before either finishes: each
    gives way once while its body is read, as a real request does."""
    read_body, waiting = csrf.read_body, []

    async def giving_way(headers, receive, *limit):
        body = await read_body(headers, receive, *limit)
        waiting.append(1)
        await asyncio.sleep(0)
        return body

    monkeypatch.setattr(csrf, "read_body", giving_way)
    seen: list[tuple[int, str]] = []
    write_ollama = setupform.write_ollama
    monkeypatch.setattr(setupform, "write_ollama", lambda store, answer, now: (
        seen.append((len(waiting), answer.url)), write_ollama(store, answer, now))[1])
    addresses = [URL, "http://ollama.example:11435"]
    for won in (0, 1):  # the browser whose post is handled first
        browsers = []
        for password, address in zip((PASSPHRASE, OTHER_PASSPHRASE), addresses):
            shown, cookie, token = fresh.step1(password, address=address)
            browsers.append((key_of(shown), cookie, token))
        assert fresh.pending() == 2 and "ollama.json" not in fresh.files()

        async def together(order=(won, 1 - won), browsers=browsers):
            return await asyncio.gather(*(
                fresh.posting("/setup", fresh.code_fields(browsers[i][2],
                                                          fresh.code_of(browsers[i][0])),
                              f"bp_csrf={browsers[i][1]}") for i in order))

        waiting.clear()
        seen.clear()
        first, second = asyncio.run(together())
        # One write of ollama.json, the winner's, made when both posts had been read.
        assert seen == [(2, addresses[won])], seen
        assert (first.status, first.headers["location"]) == (303, "/")
        assert first.cookie(SESSION_COOKIE)
        assert second.headers.get("location") != "/" and browsers[1 - won][0] not in second.body
        assert_no_session(second)
        assert parse_admin((fresh.data / "admin.json").read_bytes()).totp_secret == browsers[won][0]
        assert json.loads((fresh.data / "ollama.json").read_text())["url"] == addresses[won]
        assert fresh.pending() == 0
        for name in fresh.files():
            (fresh.data / name).unlink()
        fresh.restart()


def test_a_setup_that_loses_at_the_record_gets_the_one_answer_of_a_finished_setup(fresh):
    """Review of the page fixes, finding 1: "setup is over" has one answer, whichever look
    at the state finds it. Here the admin record appears after step 2's own look at the
    state and before its link (another process made it), so the link is what refuses
    (store.AlreadySetUp): 303 /login, and 303 / for a request that carries a live session
    of that admin, exactly as GET /setup answers the same request. No session is issued
    and nothing of the winner's is replaced."""
    auth = fresh.app.state.auth
    link = auth.finish_enrollment
    for signed_in in (False, True):
        shown, cookie, token = fresh.step1()
        other = auth.begin_enrollment(OTHER_PASSPHRASE)
        winner = AdminRecord(admin_id=secrets.token_urlsafe(16), created="2026-11-18T00:00:00Z",
                             password_hash=other.password_hash, totp_secret=other.totp_secret)
        jar = f"bp_csrf={cookie}"
        if signed_in:
            jar += f"; bp_session={fresh.app.state.sessions.issue(winner.admin_id, fresh.clock())}"

        def losing(enrollment, code, now, winner=winner):
            auth.store.publish_admin(winner)
            return link(enrollment, code, now)

        auth.finish_enrollment = losing
        try:
            answer = fresh.post("/setup", fresh.code_fields(token, fresh.code_of(key_of(shown))),
                                jar)
        finally:
            auth.finish_enrollment = link
        expected = "/" if signed_in else "/login"
        assert (answer.status, answer.headers["location"], answer.body) == (303, expected, "")
        assert_no_session(answer)
        again = fresh.get("/setup", jar)
        assert (again.status, again.headers["location"]) == (303, expected)
        assert parse_admin((fresh.data / "admin.json").read_bytes()) == winner
        assert audit_events(fresh)[-1] == "setup-refused reason=already-done"
        assert fresh.pending() == 0
        (fresh.data / "admin.json").unlink()
        fresh.restart()
        auth = fresh.app.state.auth
        link = auth.finish_enrollment


def test_killed_setup_restarts_cleanly(fresh):
    """The process dies after step 1, and again between ollama.json and the admin record:
    nothing on disk names an admin, setup starts again from step 1 and makes one record."""
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    assert fresh.files() == []  # a setup in progress is in memory only
    fresh.restart()
    assert fresh.pending() == 0
    assert_step_1(fresh.step2(cookie, token, fresh.code_of(key)), TIMED_OUT)
    plain = fresh.get("/setup", f"bp_csrf={cookie}")
    assert plain.status == 200 and STEP_1 in plain.body and INTERRUPTED not in plain.body
    assert fresh.get("/").headers["location"] == "/setup"
    assert fresh.files() == []

    # Killed after ollama.json was written and before the record's link: what such a death
    # leaves is the old ollama.json and the record's temp file.
    store = Store(fresh.data)
    stale = b'{"schema":"bp-ollama/1","url":"http://stale.example:11434","checked":' \
            b'"2027-01-01T00:00:00Z","models":[]}\n'
    store.write("ollama.json", stale)
    dfd = store._open_dir()
    try:
        temp = Store._temp(dfd, "admin.json", b'{"schema":"bp-admin/1"', 0o400)
    finally:
        os.close(dfd)
    assert fresh.files() == sorted([temp, "ollama.json"])
    fresh.restart()
    assert fresh.files() == ["ollama.json"], "the temp file a killed write left was not swept"
    assert fresh.get("/").headers["location"] == "/setup"
    assert STEP_1 in fresh.get("/setup").body

    answer, key = fresh.set_up()
    assert answer.status == 303 and answer.headers["location"] == "/"
    assert fresh.files() == ["admin.json", "audit.log", "ollama.json", "totp-last-step"]
    assert json.loads((fresh.data / "ollama.json").read_text())["url"] == URL
    assert parse_admin((fresh.data / "admin.json").read_bytes()).totp_secret == key
    assert audit_events(fresh) == ["setup-complete"]
    # A restart after setup: the admin stays, the session is gone, the password signs in.
    session = f"bp_session={answer.cookie(SESSION_COOKIE)}"
    assert fresh.get("/", session).status == 200
    fresh.restart()
    assert fresh.get("/", session).headers["location"] == "/login"
    fresh.secret = key
    fresh.clock.t += 30
    assert fresh.sign_in().status == 303


def test_setup_that_cannot_be_saved_makes_no_admin(fresh):
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    os.chmod(fresh.data, 0o500)
    try:
        answer = fresh.step2(cookie, token, fresh.code_of(key))
    finally:
        os.chmod(fresh.data, 0o700)
    assert answer.status == 503 and home_app.SETUP_NOT_SAVED in text_of(answer)
    assert_no_session(answer)
    assert fresh.files() == [] and fresh.get("/").headers["location"] == "/setup"


def step_cannot_be_recorded(monkeypatch) -> None:
    """From here on the data directory takes every write but the used step's: what a
    failure between the admin record's link and the step's file looks like."""
    write = Store.write

    def failing(self, name, data, mode=0o600):
        if name == totp.LAST_STEP_FILE:
            raise StoreError(f"cannot write {name}: the test refused it")
        return write(self, name, data, mode)

    monkeypatch.setattr(Store, "write", failing)


def test_setup_whose_step_cannot_be_recorded_is_still_complete(fresh, monkeypatch):
    """The admin record is published and the used code's step then cannot be written: the
    admin exists, so the answer is not "Setup could not be saved". It is 303 /login with no
    session, the audit line of a completed setup, and the setup code is refused at /login
    (the app remembers its step) until a later code records a step of its own."""
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    code, before = fresh.code_of(key), fresh.code_of(key, -1)
    with monkeypatch.context() as patch:
        step_cannot_be_recorded(patch)
        answer = fresh.step2(cookie, token, code)
    assert (answer.status, answer.headers["location"], answer.body) == (303, "/login", "")
    assert_no_session(answer)
    assert fresh.files() == ["admin.json", "audit.log", "ollama.json"]
    assert parse_admin((fresh.data / "admin.json").read_bytes()).totp_secret == key
    assert audit_events(fresh) == ["setup-complete"]
    assert fresh.pending() == 0
    get = fresh.get("/setup")
    assert (get.status, get.headers["location"]) == (303, "/login")
    assert fresh.get("/").headers["location"] == "/login"

    # The data directory works again. Nothing on disk says the code was used; the app does.
    fresh.secret = key
    assert not (fresh.data / "totp-last-step").exists()
    for used in (code, before):
        refused = fresh.sign_in(code=used)
        assert refused.status == 401, used
        assert_no_session(refused)
    assert not (fresh.data / "totp-last-step").exists()
    fresh.clock.t += 30
    assert fresh.sign_in().status == 303
    assert (fresh.data / "totp-last-step").read_text() == f"{totp.step_at(fresh.clock())}\n"
    assert audit_events(fresh) == ["setup-complete", "login-failed reason=credentials",
                                   "login-failed reason=credentials", "login-ok"]


def test_killed_between_the_admin_record_and_the_step(fresh, monkeypatch):
    """The process dies after the admin record's link and before the used step is written:
    the next start finds an admin and no step. Setup is over (303 /login, one admin, the
    first one's key), and the password with a code signs in. What auth.finish_enrollment
    says remains possible is pinned too: the new process cannot know the setup code was
    used, so that one code is accepted once more, inside its window, with the password,
    and never twice."""
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    code = fresh.code_of(key)
    with monkeypatch.context() as patch:
        step_cannot_be_recorded(patch)
        fresh.step2(cookie, token, code)
    record = (fresh.data / "admin.json").read_bytes()
    fresh.restart()  # nothing in memory survives; the disk is as the kill left it
    assert fresh.files() == ["admin.json", "audit.log", "ollama.json"]
    assert fresh.pending() == 0
    for path in ("/setup", "/"):
        answer = fresh.get(path)
        assert answer.headers["location"] == "/login", path
    late = fresh.step2(cookie, token, code)
    assert (late.status, late.headers["location"]) == (303, "/login")
    assert_no_session(late)
    assert (fresh.data / "admin.json").read_bytes() == record

    fresh.secret = key
    assert fresh.sign_in(OTHER_PASSPHRASE, code=code).status == 401  # the password still counts
    assert fresh.sign_in(code=code).status == 303  # the documented remainder, once
    assert (fresh.data / "totp-last-step").read_text() == f"{totp.step_at(fresh.clock())}\n"
    assert fresh.sign_in(code=code).status == 401
    fresh.clock.t += 30
    assert fresh.sign_in().status == 303


def test_step_two_gives_the_state_s_own_answer(fresh):
    """Step 2 with a right code, when the state changes while the post is being handled
    (after the route's first look at it): an admin record that cannot be read answers the
    503 sentence, unfinished first start the 409, each exactly as a post of step 1 gets
    it, and the audit line names that reason. Neither is "setup is already done", and
    nothing is written."""
    step_1 = {"step": "password", "password": PASSPHRASE, "password2": PASSPHRASE,
              "ollama": URL}
    pending = fresh.app.state.pending
    lookup = pending.get

    def changing(damage):
        """The state changes when step 2 looks its setup up: after the route has read the
        state once and before it reads it again to make the admin."""
        def get(bound, now):
            pending.get = lookup
            damage()
            return lookup(bound, now)
        pending.get = get

    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    record = fresh.data / "admin.json"

    def corrupt():
        record.write_bytes(b'{"schema":"bp-admin/1"')
        record.chmod(0o400)

    changing(corrupt)
    answer = fresh.step2(cookie, token, fresh.code_of(key))
    assert pending.get == lookup, "step 2 did not look its setup up"
    assert answer.status == 503 and home_app.CORRUPT_ADMIN in text_of(answer), answer.body[-600:]
    assert "location" not in answer.headers
    assert_no_session(answer)
    first = fresh.post("/setup", {"csrf": token, **step_1}, f"bp_csrf={cookie}")
    assert (first.status, first.body) == (answer.status, answer.body)
    assert fresh.files() == ["admin.json"] and audit_events(fresh) == []
    record.unlink()

    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    marks = sorted(fresh.marks.iterdir())
    assert len(marks) == len(STEPS)
    changing(marks[-1].unlink)
    answer = fresh.step2(cookie, token, fresh.code_of(key))
    assert pending.get == lookup, "step 2 did not look its setup up"
    assert (answer.status, answer.body) == (409, f"{home_app.SETUP_FIRST_START}\n")
    assert "location" not in answer.headers
    assert_no_session(answer)
    first = fresh.post("/setup", {"csrf": token, **step_1}, f"bp_csrf={cookie}")
    assert (first.status, first.body) == (answer.status, answer.body)
    assert audit_events(fresh) == ["setup-refused reason=first-start"] * 2
    assert fresh.files() == ["audit.log"]
    assert "setup-refused reason=already-done" not in "".join(fresh.log_lines())


def test_no_secret_in_argv_environment_or_logs(fresh, capfd):
    """Offline half (the container half reads the processes and the container's log): after
    a setup with every kind of refusal and a sign-in, no log holds the password, the key,
    the hash or a code; and the home app starts no process and sets no environment."""
    fresh.step1("EXAMPLE-11c")
    fresh.step1(PLACEHOLDER)
    shown, cookie, token = fresh.step1()
    key = key_of(shown)
    secret_hash = fresh.app.state.pending.get(cookie, fresh.clock()).enrollment.password_hash
    wrong, code = fresh.wrong_code_of(key), fresh.code_of(key)
    fresh.step2(cookie, token, wrong)
    assert fresh.step2(cookie, token, code).status == 303
    fresh.secret = key
    fresh.sign_in(OTHER_PASSPHRASE)
    fresh.clock.t += 30
    later = fresh.code()
    assert fresh.sign_in(code=later).status == 303
    out = io.StringIO()
    assert admin.main([admin.NAME, "ollama-url"], io.StringIO(URL + "\n"), out, out,
                      store=Store(fresh.data), check=fresh.stub.check, clock=fresh.clock) == 0
    printed = capfd.readouterr()
    logs = {"audit.log": "".join(fresh.log_lines()), "the app's output": fresh.out.getvalue(),
            "the command's output": out.getvalue(), "stdout": printed.out, "stderr": printed.err,
            "ollama.json": (fresh.data / "ollama.json").read_text()}
    assert audit_events(fresh) == ["setup-refused reason=code", "setup-complete",
                                   "login-failed reason=credentials", "login-ok",
                                   "ollama-url-set"]
    for where, text in logs.items():
        for secret in (PASSPHRASE, OTHER_PASSPHRASE, PLACEHOLDER, "EXAMPLE-11c", key,
                       setupform.grouped(key), secret_hash, "$argon2", wrong, code, later,
                       SITE_KEY.decode()):
            assert secret not in text, (where, secret[:4])
    # No module of the home app starts a process, sets an environment variable or reads a
    # value from one beyond the two folders serve() and the probes are told about, and the
    # tools the install left out (probes.not_installed, BP_TOOLS_NOT_INSTALLED).
    for path in sorted((REPO_ROOT / "home" / "bphome").glob("*.py")):
        tree = ast.parse(path.read_text())
        imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                    if isinstance(node, (ast.Import, ast.ImportFrom))
                    for alias in node.names} | {
            node.module.split(".")[0] for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module}
        assert not imported & {"subprocess", "multiprocessing", "pty"}, path.name
        calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        assert not calls & {"os.system", "os.popen", "os.putenv", "os.execv", "os.execve",
                            "os.spawnv", "os.fork", "os.posix_spawn"}, path.name
        assigned = [ast.unparse(t) for node in ast.walk(tree) if isinstance(node, ast.Assign)
                    for t in node.targets]
        assert not [t for t in assigned if "environ" in t], path.name
    for name in ("admin.py", "setupform.py", "auth.py", "totp.py", "sessions.py", "csrf.py",
                 "store.py", "audit.py", "ratelimit.py", "ollama.py"):
        source = (REPO_ROOT / "home" / "bphome" / name).read_text()
        tree = ast.parse(source)
        names = {ast.unparse(node) for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        assert not [n for n in names if "environ" in n or "getenv" in n], name


# ------------------------------------------------------------------ bphome-admin


def run_admin(site: Site, command: list[str], typed: str, check=None):
    out, err = io.StringIO(), io.StringIO()
    code = admin.main([admin.NAME, *command], io.StringIO(typed), out, err,
                      store=Store(site.data), check=check or site.stub.check, clock=site.clock)
    return code, out.getvalue(), err.getvalue()


def test_admin_ollama_url_runs_the_same_check(fresh):
    """bphome-admin ollama-url: the form's own check on the address read from standard
    input, the lines the form shows, ollama.json and one audit line. An address the form
    would refuse changes nothing and says the form's sentence."""
    stub = fresh.stub
    page, _, _ = fresh.step1()
    shown = text_of(page)
    code, out, err = run_admin(fresh, ["ollama-url"], URL + "\n")
    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[:5] == [f"Ollama at {URL}: 2 models found.", JUDGE, OTHER_MODEL,
                         "Run this on the machine that runs Ollama:", f"ollama pull {EMBED}"]
    for line in lines[:5]:
        assert line in shown, line
    # The audit line it wrote, with the container's own address, is the last thing printed.
    assert len(lines) == 6 and AUDIT_LINE.fullmatch(lines[5] + "\n")
    assert lines[5].endswith(" bphome ollama-url-set ip=127.0.0.1")
    assert fresh.log_lines() == [lines[5] + "\n"]
    document = fresh.data / "ollama.json"
    assert json.loads(document.read_text()) == {
        "schema": "bp-ollama/1", "url": URL, "checked": "2027-01-15T08:00:00Z",
        "models": [JUDGE, OTHER_MODEL]}
    assert stat.S_IMODE(document.stat().st_mode) == 0o600
    assert stub.asked[-1] == URL

    # The same refusals, in the same words, and nothing changes.
    before = document.read_bytes()
    stub.payload = ol.http(302, b"", (("Location", "http://127.0.0.1:9/"),))
    form, _, _ = fresh.step1()
    assert_step_1(form, ol.REDIRECT)
    code, out, err = run_admin(fresh, ["ollama-url"], URL + "\n")
    assert (code, out) == (1, "") and err == f"{ol.REDIRECT}\nbphome-admin: nothing was changed\n"
    stub.connect = ol.NoConnect()
    form, _, _ = fresh.step1(address="http://127.0.0.1:11434")
    sentence = re.search(r'<p class="alert" role="alert">([^<]*)</p>', form.body).group(1)
    code, out, err = run_admin(fresh, ["ollama-url"], "http://127.0.0.1:11434\n")
    assert (code, out) == (1, "") and err.splitlines()[0] == html.unescape(sentence)
    assert "Reason: " in sentence and stub.connect.calls == []
    code, out, err = run_admin(fresh, ["ollama-url"], "http://someone:EXAMPLE-cred@h.example\n")
    assert code == 1 and "EXAMPLE-cred" not in out + err and ol.UNSHOWN in err
    assert document.read_bytes() == before and len(fresh.log_lines()) == 1

    # It works after setup too, and changes neither the admin nor a session.
    stub.connect, stub.payload = stub.server.connect, ol.http(200, ol.tags(EMBED, JUDGE))
    done, key = fresh.set_up()
    session = f"bp_session={done.cookie(SESSION_COOKIE)}"
    record = (fresh.data / "admin.json").read_bytes()
    fresh.clock.t += 3600
    stub.payload = ol.http(200, ol.tags(EMBED))
    code, out, err = run_admin(fresh, ["ollama-url"], f"{URL}/\r\n")
    assert (code, err) == (0, "") and out.splitlines()[:2] == [
        f"Ollama at {URL}: 1 model found.", EMBED]
    assert "ollama pull" not in out and len(out.splitlines()) == 3
    assert json.loads(document.read_text())["checked"] == "2027-01-15T09:00:00Z"
    assert json.loads(document.read_text())["models"] == [EMBED]
    assert (fresh.data / "admin.json").read_bytes() == record
    assert fresh.get("/", session).status == 200
    assert audit_events(fresh) == ["ollama-url-set", "setup-complete", "ollama-url-set"]


def test_admin_reset_reopens_setup_and_ends_sessions(tmp_path, secrets_dir, stub):  # noqa: F811
    """bphome-admin reset, while the app runs: after the word reset on standard input the
    admin record, the last used code and the failed sign-in counter are gone, the app
    answers setup-only at once and a session from before opens nothing, even after a new
    admin exists. ollama.json and the audit log stay."""
    site = Fresh(tmp_path, secrets_dir, stub, set_up=True)
    session = site.session()
    assert site.sign_in(OTHER_PASSPHRASE).status == 401  # one counted failure
    code, out, err = run_admin(site, ["ollama-url"], URL + "\n")
    assert code == 0
    kept = (site.data / "ollama.json").read_bytes()
    assert site.files() == ["admin.json", "audit.log", "login-failures.json", "ollama.json",
                            "totp-last-step"]
    assert site.get("/", session).status == 200
    lines_before = len(site.log_lines())

    # Anything but the one word removes nothing.
    for typed in ("", "\n", "RESET\n", "reset now\n", "yes\n", "reset\nreset\n", " reset\n",
                  "x" * 5000):
        code, out, err = run_admin(site, ["reset"], typed)
        assert (code, out) == (2, ""), typed[:12]
        assert err == ("bphome-admin: nothing was removed. To reset the admin, send the word "
                       "reset on standard input\n")
    assert len(site.files()) == 5 and len(site.log_lines()) == lines_before
    assert site.get("/", session).status == 200

    code, out, err = run_admin(site, ["reset"], "reset\n")
    assert (code, err) == (0, ""), err
    printed = out.splitlines()
    assert printed[0].endswith(" bphome admin-reset ip=127.0.0.1")
    assert printed[1] == ("bphome-admin: removed admin.json, totp-last-step, login-failures.json."
                          " Every session has ended. Open /setup to set up again.")
    assert site.files() == ["audit.log", "ollama.json"]
    assert (site.data / "ollama.json").read_bytes() == kept
    assert audit_events(site)[-1] == "admin-reset" and len(site.log_lines()) == lines_before + 1

    # The running app, with no restart: setup-only, for the old session too.
    for path in ("/", "/system", "/login"):
        answer = site.get(path, session)
        assert (answer.status, answer.headers["location"]) == (302, "/setup"), path
    check = site.get("/auth/check", session)
    assert (check.status, check.headers["location"]) == (302, "/setup")
    assert site.get("/auth/ready").status == 503
    assert STEP_1 in site.get("/setup", session).body
    # The old password and a right code of the old key sign nobody in.
    site.clock.t += 30
    cookie, token = site.form("/setup")
    refused = site.post("/login", {"csrf": token, "password": PASSPHRASE, "code": site.code()},
                        f"bp_csrf={cookie}")
    assert refused.status == 401
    assert_no_session(refused)

    # A new admin through the form; the session from before still opens nothing.
    done, key = site.set_up(OTHER_PASSPHRASE)
    assert done.status == 303 and done.headers["location"] == "/"
    old = site.get("/", session)
    assert (old.status, old.headers["location"]) == (302, "/login")
    assert site.get("/", f"bp_session={done.cookie(SESSION_COOKIE)}").status == 200

    # A second reset with nothing to remove, and reset as the repair of a damaged record.
    assert run_admin(site, ["reset"], "reset")[0] == 0
    code, out, err = run_admin(site, ["reset"], "reset\n")
    assert code == 0 and out.splitlines()[1].startswith(
        "bphome-admin: removed nothing (there was no admin).")
    damaged = site.data / "admin.json"
    damaged.write_bytes(b"{")
    damaged.chmod(0o400)
    assert site.get("/setup").status == 503
    assert home_app.CORRUPT_ADMIN in site.get("/setup").body
    assert run_admin(site, ["reset"], "reset\n")[0] == 0
    assert site.get("/setup").status == 200 and not damaged.exists()


def test_admin_reset_that_cannot_be_recorded_removes_nothing(tmp_path, secrets_dir, stub,  # noqa: F811
                                                             monkeypatch):
    site = Fresh(tmp_path, secrets_dir, stub, set_up=True)
    os.chmod(site.data, 0o500)
    try:
        code, out, err = run_admin(site, ["reset"], "reset\n")
    finally:
        os.chmod(site.data, 0o700)
    assert code == 1 and err.startswith("bphome-admin: ") and "admin.json" in site.files()
    # Run as another user than the data directory's owner (docker compose exec -u root):
    # refused before anything is read or written, since the app could not read the result.
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(site.data).st_uid + 1)
    for command, typed in ((["reset"], "reset\n"), (["ollama-url"], URL + "\n")):
        code, out, err = run_admin(site, command, typed)
        assert (code, out) == (1, "") and "as the home app's own user" in err
    assert "admin.json" in site.files() and "ollama.json" not in site.files()
    assert stub.asked == []


def test_admin_command_reads_values_only_on_stdin(fresh):
    """The command line holds the command's name and nothing else: an address or the word
    reset given as an argument is refused, not used and not repeated. No value comes from
    the environment."""
    done, key = fresh.set_up()
    files = fresh.files()
    asked = len(fresh.stub.asked)
    marked = "http://argv-mark.example:11434"
    for command in ([], ["ollama-url", marked], ["ollama-url", "--url", marked],
                    ["reset", "reset"], ["reset", "--yes"], ["--help"], ["-h"], [marked],
                    ["ollama-url=" + marked], ["RESET"], ["reset", ""]):
        code, out, err = run_admin(fresh, command, "reset\n")
        assert (code, out, err) == (2, "", admin.USAGE + "\n"), command
        assert "argv-mark" not in err
    assert fresh.files() == files and len(fresh.stub.asked) == asked
    assert admin.USAGE == (
        "usage: bphome-admin ollama-url   (the address is read from standard input)\n"
        "       bphome-admin reset        (the word reset is read from standard input)")
    # Nothing on standard input is not an address.
    for typed in ("", "\n", f"{URL}\n{URL}\n", "x" * 2000):
        code, out, err = run_admin(fresh, ["ollama-url"], typed)
        assert (code, out) == (2, "") and "on standard input" in err
    assert len(fresh.stub.asked) == asked

    # In the code: argv is looked at in main() only, and only its length and its second
    # item; no environment, no argument parser, no prompt.
    source = (REPO_ROOT / "home" / "bphome" / "admin.py").read_text()
    tree = ast.parse(source)
    uses = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "argv"]
    main = next(node for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == "main")
    inside = {id(node) for node in ast.walk(main)}
    assert uses and all(id(node) in inside for node in uses)
    subscripts = {ast.unparse(node) for node in ast.walk(main)
                  if isinstance(node, ast.Subscript) and ast.unparse(node.value) == "argv"}
    assert subscripts == {"argv[1]"}
    for banned in ("os.environ", "getenv", "argparse", "getpass", "input(", "sys.argv"):
        assert banned not in source, banned

    # The file the README names: the venv's Python in isolated mode, the app's folder, and
    # main() with the process's own argv and streams.
    script = REPO_ROOT / "images/python-services/rootfs/opt/bp/libexec/bphome-admin"
    text = script.read_text()
    assert text.splitlines()[0] == "#!/opt/bp/bphome/venv/bin/python3 -I"
    assert os.access(script, os.X_OK)
    compile(text, str(script), "exec")
    assert "sys.exit(main(sys.argv, sys.stdin, sys.stdout, sys.stderr))" in text
    for banned in ("environ", "getenv", "argparse", "input("):
        assert banned not in text, banned


# ------------------------------------------------------------------ the judge model
# Marc's ruling (2026-11-20): "Any given user might have different models in Ollama and should
# be able to select from what they have, not what I have currently". Step 2 offers the names of
# this setup's own Ollama check and nothing else; judge/model.json holds the pick.

JUDGE_SELECT = re.compile(r'<select id="judge" name="judge" [^>]*>(.*?)</select>', re.S)
JUDGE_OPTION = re.compile(r'<option value="([^"]*)"( selected)?>([^<]*)</option>')


def judge_options(answer: Answer) -> list[tuple[str, bool]]:
    """The judge select's options as (value, selected), the values unescaped."""
    found = JUDGE_SELECT.findall(answer.body)
    assert len(found) == 1, answer.body[-900:]
    options = JUDGE_OPTION.findall(found[0])
    assert all(html.unescape(v) == html.unescape(text) or v == "" for v, _s, text in options)
    return [(html.unescape(value), bool(chosen)) for value, chosen, _text in options]


def judge_file(site: Fresh) -> Path:
    return site.data / setupform.JUDGE_DIR / setupform.JUDGE_FILE


def test_the_judge_select_offers_the_ollama_s_own_models_and_nothing_else(fresh):
    """The select's options are "none" and then exactly the names the stub Ollama's /api/tags
    sent, in its order, through the real check: another list gives other options, and no
    name of any table (memory's model, a judge of anyone's) is added. Nothing is
    pre-selected. A name with HTML in it is escaped, not markup."""
    stub = fresh.stub
    stub.payload = ol.http(200, ol.tags(JUDGE, OTHER_MODEL))
    answer, _, _ = fresh.step1()
    assert judge_options(answer) == [("", True), (JUDGE, False), (OTHER_MODEL, False)]
    page = text_of(answer)
    assert f'<label for="judge">{setupform.JUDGE_LABEL}</label>' in page
    assert setupform.JUDGE_NONE in page and setupform.JUDGE_HINT in page
    assert setupform.JUDGE_NO_MODELS not in page
    odd = 'x"><b>y:1b'
    stub.payload = ol.http(200, ol.tags("tiny:1b", odd, f"{EMBED}:latest"))
    answer, _, _ = fresh.step1()
    assert judge_options(answer) == [("", True), ("tiny:1b", False), (odd, False),
                                     (f"{EMBED}:latest", False)]
    assert "<b>y" not in answer.body and "gemma4" not in answer.body
    assert JUDGE not in answer.body and OTHER_MODEL not in answer.body
    # The page asked the Ollama once per step 1, and the select is the answer's: models.py's
    # table holds no judge (memory's row only).
    assert len(stub.asked) == 2
    assert [component for component, _m, _s in models.REQUIRED_MODELS] == ["memory"]


def test_a_chosen_judge_is_stored_with_its_list(fresh):
    """The pick is judge/model.json, bp-judge/1: the name and the list of this setup's check,
    0640 in judge/ 0750 (the terminal reads them through the home app's group), written
    after ollama.json and before the admin record."""
    fresh.stub.payload = ol.http(200, ol.tags(JUDGE, OTHER_MODEL))
    shown, cookie, token = fresh.step1()
    order = []
    real_write = Store.write

    def watched(self, name, data, mode=0o600):
        order.append(f"{self.root.name}/{name}")
        return real_write(self, name, data, mode)

    real_publish = Store.publish_admin

    def publish(self, record):
        order.append("admin.json")
        return real_publish(self, record)

    Store.write, Store.publish_admin = watched, publish
    try:
        answer = fresh.step2(cookie, token, fresh.code_of(key_of(shown)), judge=OTHER_MODEL)
    finally:
        Store.write, Store.publish_admin = real_write, real_publish
    assert answer.status == 303, answer.body[-600:]
    data = fresh.data.name
    assert order[:3] == [f"{data}/ollama.json", "judge/model.json", "admin.json"], order
    stored = judge_file(fresh)
    assert json.loads(stored.read_text()) == {
        "schema": "bp-judge/1", "model": OTHER_MODEL, "models": [JUDGE, OTHER_MODEL]}
    assert stored.read_bytes().endswith(b"]}\n")
    assert stat.S_IMODE(stored.stat().st_mode) == 0o640
    assert stat.S_IMODE(stored.parent.stat().st_mode) == 0o750
    assert sorted(os.listdir(stored.parent)) == ["model.json"]
    assert "judge" in fresh.files()


def test_a_judge_not_in_this_setup_s_list_is_refused_without_repeating_it(fresh):
    """The post is checked against the check made for this setup, not any list: a name of
    another browser's check, a name of no check, or one of the right list in another case is
    refused with one fixed sentence that never repeats it. Nothing is written, no try at the
    code is used, and the same setup then finishes with a listed name."""
    stub = fresh.stub
    stub.payload = ol.http(200, ol.tags(JUDGE))
    mine, cookie, token = fresh.step1()
    stub.payload = ol.http(200, ol.tags(OTHER_MODEL))
    fresh.step1()  # another browser, whose Ollama lists OTHER_MODEL
    key = key_of(mine)
    for name in (OTHER_MODEL, "gemma4:26b", JUDGE.upper(), JUDGE + " ", "é", "<b>x"):
        answer = fresh.step2(cookie, token, fresh.code_of(key), judge=name)
        assert answer.status == 400, (name, answer.status)
        assert setupform.JUDGE_NOT_LISTED in text_of(answer)
        assert STEP_2 in answer.body and not KEY_ON_PAGE.search(answer.body)
        assert judge_options(answer) == [("", True), (JUDGE, False)]
        assert html.escape(name) not in answer.body.replace(f">{JUDGE}<", "")
        assert_no_session(answer)
    assert fresh.files() == [] and fresh.pending() == 2
    assert fresh.app.state.pending.get(cookie, fresh.clock()).tries == 0
    answer = fresh.step2(cookie, token, fresh.code_of(key), judge=JUDGE)
    assert answer.status == 303
    assert json.loads(judge_file(fresh).read_text())["model"] == JUDGE


def test_an_ollama_without_models_says_claude_p_and_stores_nothing(fresh):
    """No model listed: no select, a plain sentence that the judge uses claude -p, and setup
    finishes with no judge file; an earlier file (a reset keeps judge/) is removed, and so is
    one when the user picks none."""
    stub = fresh.stub
    stub.payload = ol.http(200, ol.tags())
    answer, cookie, token = fresh.step1()
    assert JUDGE_SELECT.search(answer.body) is None
    assert f"<p>{setupform.JUDGE_NO_MODELS}</p>" in text_of(answer)
    assert '<input type="hidden" name="judge" value="">' in answer.body
    done = fresh.step2(cookie, token, fresh.code_of(key_of(answer)))
    assert done.status == 303 and "judge" not in fresh.files()
    # A list with no model cannot be stored either.
    with pytest.raises(ValueError):
        setupform.judge_document(JUDGE, ())


@pytest.mark.parametrize("listed", [(), (JUDGE, OTHER_MODEL)])
def test_no_choice_removes_an_earlier_judge_file(tmp_path, secrets_dir, stub, listed):  # noqa: F811
    site = Fresh(tmp_path, secrets_dir, stub)
    setupform.write_judge(Store(site.data), JUDGE, (JUDGE,))
    assert judge_file(site).is_file()
    stub.payload = ol.http(200, ol.tags(*listed))
    shown, cookie, token = site.step1()
    if listed:
        # The stored choice is in this list, so it is pre-selected; the user picks none.
        assert judge_options(shown) == [("", False), (JUDGE, True), (OTHER_MODEL, False)]
    answer = site.step2(cookie, token, site.code_of(key_of(shown)), judge="")
    assert answer.status == 303
    assert not judge_file(site).exists() and judge_file(site).parent.is_dir()


def test_a_stored_judge_is_pre_selected_only_while_the_list_has_it(fresh):
    """A choice stored before (setup reopened by a reset) is selected when this check lists
    it, and not otherwise; a file that is not bp-judge/1 selects nothing. A wrong code keeps
    the user's own pick on the page again."""
    stub = fresh.stub
    setupform.write_judge(Store(fresh.data), OTHER_MODEL, (OTHER_MODEL,))
    stub.payload = ol.http(200, ol.tags(JUDGE, OTHER_MODEL))
    answer, _, _ = fresh.step1()
    assert judge_options(answer) == [("", False), (JUDGE, False), (OTHER_MODEL, True)]
    stub.payload = ol.http(200, ol.tags(JUDGE))
    answer, cookie, token = fresh.step1()
    assert judge_options(answer) == [("", True), (JUDGE, False)]
    key = key_of(answer)
    wrong = fresh.step2(cookie, token, fresh.wrong_code_of(key), judge=JUDGE)
    assert wrong.status == 400 and WRONG_CODE in text_of(wrong)
    assert judge_options(wrong) == [("", False), (JUDGE, True)]
    judge_file(fresh).write_text('{"schema": "bp-other/1", "model": "%s"}' % JUDGE)
    stub.payload = ol.http(200, ol.tags(JUDGE))
    answer, _, _ = fresh.step1()
    assert judge_options(answer) == [("", True), (JUDGE, False)]
    assert setupform.read_judge(Store(fresh.data)) is None
