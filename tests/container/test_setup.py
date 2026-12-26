"""Task 3.3: the setup form and the admin command against the running stack (Milestone 3
spec 2.5 and slice S6).

Through Caddy on the published port, with the stub Ollama of compose.ollama-stub.yaml on
the edge network (tests/container/ollama_stub.py, run from the init image): the real form
in its two steps, the Ollama check from the home app's container, what a killed or raced
setup leaves, and bphome-admin's two commands through `docker compose exec`.
tests/unit/test_bphome_setup.py pins the same rules offline, straight on the app;
tests/container/test_browser.py::test_qr_rendered_locally looks at step 2 in a browser.

Not run in the lane that wrote them (no stack may be started there): they were written
against the offline behaviour and parse; the first run on a stack is their real test.
"""

from __future__ import annotations

import html
import json
import re
import secrets
import subprocess
import threading
import time
import urllib.parse

import pytest

from compose_harness import (CSRF_COOKIE, OLLAMA_STUB_FILE, OLLAMA_STUB_MODELS, OLLAMA_STUB_URL,
                             REPO_ROOT, SESSION_COOKIE, cookie_from, step_1_fields,
                             step_2_fields, totp_code)
from test_first_start import container, wait_setup_page
from test_login import AUDIT_LINE, PROC, audit_lines

from bphome import models  # the harness put home/ on the path

pytestmark = pytest.mark.container

ADMIN = "/opt/bp/libexec/bphome-admin"
REQUIRED = [model for _component, model, _source in models.REQUIRED_MODELS]
TOO_SHORT = "The password needs at least 12 characters."
KNOWN_DEFAULT = "That password is a known default. Choose another."
DIFFER = "The two passwords differ."
TIMED_OUT = "Setup timed out. Start again."
WRONG_CODE = "That code is not right. Check the time on your phone and try again."
FOUND = (f"Ollama at {OLLAMA_STUB_URL}: {len(OLLAMA_STUB_MODELS)} "
         f"{'model' if len(OLLAMA_STUB_MODELS) == 1 else 'models'} found.")
PULL = "Run this on the machine that runs Ollama:"
EXPIRED = "This form expired. Reload the page and try again."
CSRF_FIELD = re.compile(r'<input type="hidden" name="csrf" value="([A-Za-z0-9_-]{43})">')
# What Chrome sends with an address typed in, and with an image on a page of this origin.
NAVIGATE = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1"}
IMAGE = {"Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image",
         "Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def stub_stack(stack_factory):
    """A started stack with the stub Ollama on edge; first start done, nobody set up."""
    stack = stack_factory(extra_files=[OLLAMA_STUB_FILE])
    stack.wait_healthy(setup=False)
    return stack


def said(page: str) -> str | None:
    found = re.search(r'<p class="alert" role="alert">([^<]*)</p>', page)
    return html.unescape(found.group(1)) if found else None


def data_files(stack) -> list[str]:
    """What the home app wrote at the top of its data directory: every name but judge/, the
    directory the init image makes there for the user's choice of judge model (Task 4.3, Marc's
    ruling of 2026-11-20), which is there from the start and asserted to be a directory and
    empty: no test here chooses a judge model, so nothing may be written in it. The app makes
    prd/ and design/ when it first looks for documents; no test here has one, so they are left
    out too, and must be empty."""
    proc = stack.exec("bphome", ["ls", "-Ap", "/data/bphome"])
    assert proc.returncode == 0, proc.stderr
    names = sorted(proc.stdout.split())
    assert "judge/" in names, names
    known = [name for name in names if name in ("judge/", "prd/", "design/")]
    for name in known:
        inside = stack.exec("bphome", ["ls", "-A", f"/data/bphome/{name}"])
        assert (inside.returncode, inside.stdout) == (0, ""), (
            name, inside.returncode, inside.stdout, inside.stderr)
    return [name.rstrip("/") for name in names if name not in known]


def admin_record(stack) -> str:
    proc = stack.exec("bphome", ["sha256sum", "/data/bphome/admin.json"])
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.split()[0]


def placeholder() -> str:
    """A line of the placeholder list the image carries that is long enough to be a
    password otherwise."""
    listed = (REPO_ROOT / "images/init/rootfs/opt/bp/etc/placeholders.txt").read_text()
    return next(line for line in listed.splitlines()
                if len(line) >= 12 and not line.startswith("#"))


def test_setup_rejects_short_or_placeholder_password(stub_stack):
    """Step 1 through Caddy: a short password, a line of the image's placeholder list in
    another case with spaces around it, and two entries that differ are each refused with
    the fixed sentence; the page never shows what was typed and nothing is written."""
    stack = stub_stack
    good = secrets.token_urlsafe(18)
    for password, again, sentence in (
            ("EXAMPLE-11c", None, TOO_SHORT), ("ChangeMe", None, TOO_SHORT),
            (f"  {placeholder().upper()} ", None, KNOWN_DEFAULT),
            (good, secrets.token_urlsafe(18), DIFFER)):
        status, page, _cookie, _token = stack.setup_step1(password, again=again)
        assert (status, said(page)) == (400, sentence), (status, said(page))
        assert stack.key_on(page) is None and 'class="qr-code"' not in page
        assert password.strip() not in html.unescape(page), sentence
        assert f'value="{OLLAMA_STUB_URL}"' in page
    assert [name for name in data_files(stack) if name != "audit.log"] == []
    assert stack.fetch("GET", "/", session=False)[0] == 302
    logs = stack.logs()
    assert good not in logs and "EXAMPLE-11c" not in logs


def test_sub_resources_do_not_void_the_setup_form(stub_stack):
    """Release-one blocker 0, as lane 1 captured it, through the front door: the browser
    loads /setup, then asks /favicon.ico and an icon the gate redirects, as images, with the
    form's cookie. Caddy answers the favicon itself (204, no cookie; 405 to a POST), and the
    redirect chain of the other ends at a 204 from the home app that sets no bp_csrf. Step 1
    posted with the first page's cookie and token is then not refused as expired."""
    stack = stub_stack
    status, headers, page = stack.fetch("GET", "/setup", NAVIGATE, session=False)
    cookie, token = cookie_from(headers, CSRF_COOKIE), CSRF_FIELD.search(page)
    assert status == 200 and cookie and token, (status, page[:300])
    jar = {"Cookie": f"{CSRF_COOKIE}={cookie}"}
    for method in ("GET", "HEAD"):
        status, headers, body = stack.fetch(method, "/favicon.ico", {**IMAGE, **jar},
                                            session=False)
        assert (status, body) == (204, ""), (method, status, body[:200])
        assert not any(name.lower() == "set-cookie" for name, _ in headers), (method, headers)
    status, headers, _body = stack.fetch("POST", "/favicon.ico", {**jar}, b"", session=False)
    assert status == 405 and dict(headers).get("Allow") == "GET, HEAD", (status, headers)
    path, chain = "/apple-touch-icon.png", []
    for _ in range(5):
        status, headers, _body = stack.fetch("GET", path, {**IMAGE, **jar}, session=False)
        chain.append((path, status))
        assert cookie_from(headers, CSRF_COOKIE) is None, chain
        location = dict(headers).get("Location")
        if status not in (301, 302, 303, 307, 308) or not location:
            break
        path = urllib.parse.urlsplit(location).path or "/"
    assert chain == [("/apple-touch-icon.png", 302), ("/setup", 204)], chain
    status, _headers, page = stack.post_form(
        "/setup", step_1_fields(token.group(1), secrets.token_urlsafe(18)),
        f"{CSRF_COOKIE}={cookie}", {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document",
                                    "Sec-Fetch-Site": "same-origin"}, timeout_s=60)
    assert status != 403 and EXPIRED not in html.unescape(page), (status, said(page))
    assert status == 200 and stack.key_on(page), (status, said(page))


def test_only_the_exact_favicon_path_is_caddy_s_own(stub_stack):
    """Security review of blocker 0, Low 2: Caddy's own 204 is for /favicon.ico only. A
    longer path under it or a name that merely starts with it is not matched, falls through
    to the last question and gets the gate's 302 /setup, with no cookie."""
    stack = stub_stack
    for path in ("/favicon.ico/x", "/favicon.icox"):
        status, headers, body = stack.fetch("GET", path, IMAGE, session=False)
        assert (status, dict(headers).get("Location")) == (302, "/setup"), (path, status, body)
        assert cookie_from(headers, CSRF_COOKIE) is None, (path, headers)


def test_a_stale_csrf_cookie_does_not_block_setup(stub_stack):
    """Lane 1's dup-cookie probe through the front door: a post that carries a stale bp_csrf
    beside the form's own is accepted, and step 2 with the same two cookies makes the admin;
    two values neither of which is the token's are refused as expired."""
    stack = stub_stack
    cookie, token = stack.form("/setup")
    stale, _stale_token = stack.form("/setup")
    other, _other_token = stack.form("/setup")
    password = secrets.token_urlsafe(18)
    status, _headers, page = stack.post_form(
        "/setup", step_1_fields(token, password),
        f"{CSRF_COOKIE}={stale}; {CSRF_COOKIE}={other}", timeout_s=60)
    assert status == 403 and EXPIRED in html.unescape(page), (status, said(page))
    both = f"{CSRF_COOKIE}={stale}; {CSRF_COOKIE}={cookie}"
    status, _headers, page = stack.post_form("/setup", step_1_fields(token, password), both,
                                             timeout_s=60)
    key = stack.key_on(page)
    assert status == 200 and key, (status, said(page))
    status, headers, body = stack.post_form(
        "/setup", step_2_fields(token, stack.next_code(key)), both)
    assert (status, dict(headers).get("Location")) == (303, "/"), (status, said(body))
    assert cookie_from(headers, SESSION_COOKIE)
    events = [line.split(" bphome ")[1].split(" ip=")[0] for line in audit_lines(stack)]
    assert events == ["setup-refused reason=csrf", "setup-complete"], events


def test_setup_ollama_unreachable_message(stub_stack):
    """The Ollama check runs from the home app's container, out through edge: an address
    that does not answer as Ollama blocks setup with the check's fixed sentence, an address
    of the stack itself is not asked at all, and the stub's own address goes on to step 2."""
    stack = stub_stack
    password = secrets.token_urlsafe(18)
    for address, sentence in (
            ("http://ollama-stub:9", "http://ollama-stub:9 refused the connection."),
            (f"{OLLAMA_STUB_URL}/elsewhere",
             f"{OLLAMA_STUB_URL}/elsewhere answered HTTP 404, not Ollama's model list."),
            ("http://no-such-host.invalid:11434",
             "Ollama did not answer at http://no-such-host.invalid:11434 within 5 seconds.")):
        started = time.monotonic()
        status, page, _cookie, _token = stack.setup_step1(password, address)
        assert (status, said(page)) == (400, sentence), (address, status, said(page))
        assert time.monotonic() - started < 15, address
        assert stack.key_on(page) is None
    for address in ("http://front:8080", "http://bphome:8180", "http://qdrant:6333",
                    "http://127.0.0.1:8001", "http://169.254.169.254"):
        status, page, _cookie, _token = stack.setup_step1(password, address)
        sentence = said(page) or ""
        assert status == 400 and sentence.startswith(
            f"{address} is not an address setup may use. Reason: "), (address, sentence)
    assert [name for name in data_files(stack) if name != "audit.log"] == []
    assert stack.fetch("GET", "/", session=False)[0] == 302
    status, page, _cookie, _token = stack.setup_step1(password)
    assert status == 200 and stack.key_on(page), (status, said(page))
    assert password not in stack.logs()


def test_setup_lists_missing_models_with_pull_command(stub_stack):
    """The real form, both steps, against the stub: step 2 names the stub's one model and
    the pull line of each required model (the stub has neither), a missing model does not
    block, and a right code makes the admin, signs in and opens the pages."""
    stack = stub_stack
    page = html.unescape(stack.setup_through_form())
    assert "<h1>Scan this code with your authenticator app</h1>" in page
    assert f"<p>{FOUND}</p>" in page
    assert re.findall(r"<li><code>([^<]*)</code></li>", page) == list(OLLAMA_STUB_MODELS)
    assert page.count(PULL) == 1 and len(REQUIRED) == 1
    assert re.findall(r'<p class="cmd"><code>([^<]*)</code></p>', page) == [
        f"ollama pull {model}" for model in REQUIRED]
    assert stack.http("/")[0] == 200 and stack.http("/system")[0] == 200
    assert stack.fetch("GET", "/", session=False)[0] == 302
    assert data_files(stack) == ["admin.json", "audit.log", "ollama.json", "totp-last-step"]
    document = json.loads(stack.exec("bphome", ["cat", "/data/bphome/ollama.json"]).stdout)
    assert document["schema"] == "bp-ollama/1" and document["url"] == OLLAMA_STUB_URL
    assert document["models"] == list(OLLAMA_STUB_MODELS)
    modes = stack.exec("bphome", ["stat", "-c", "%a %u:%g %n", "/data/bphome/admin.json",
                                  "/data/bphome/ollama.json"]).stdout.split("\n")
    assert modes[:2] == ["400 7108:7108 /data/bphome/admin.json",
                         "600 7108:7108 /data/bphome/ollama.json"], modes
    lines = audit_lines(stack)
    assert all(AUDIT_LINE.fullmatch(line) for line in lines), lines
    assert [line.split(" bphome ")[1].split(" ip=")[0] for line in lines] == ["setup-complete"]
    # The password the form took signs in again, with the next code.
    stack.session = None
    stack.login()
    assert stack.http("/system")[0] == 200


def test_setup_twice_keeps_first_admin(stub_stack):
    """A browser that was between the steps when another finished, and any later run of
    the form: /login, and the admin record is the first one, byte for byte."""
    stack = stub_stack
    other = secrets.token_urlsafe(18)
    status, early, cookie, token = stack.setup_step1(other)
    early_key = stack.key_on(early)
    assert status == 200 and early_key
    stack.setup_through_form()
    before = admin_record(stack)
    status, headers, body = stack.setup_step2(cookie, token, stack.next_code(early_key))
    assert (status, dict(headers).get("Location"), body) == (303, "/login", "")
    assert cookie_from(headers, SESSION_COOKIE) is None
    for session, location in ((True, "/"), (False, "/login")):
        status, headers, body = stack.fetch("GET", "/setup", session=session)
        assert (status, dict(headers).get("Location"), body) == (303, location, "")
    status, headers, body = stack.post_form(
        "/setup", step_1_fields(token, other), f"bp_csrf={cookie}")
    assert (status, dict(headers).get("Location")) == (303, "/login")
    assert admin_record(stack) == before
    events = [line.split(" bphome ")[1].split(" ip=")[0] for line in audit_lines(stack)]
    assert events == ["setup-complete"] + ["setup-refused reason=already-done"] * 2
    assert other not in stack.logs() and stack.admin.password not in stack.logs()


def test_two_browsers_race_one_admin(stub_stack):
    """Two browsers with a password and a key each post their right codes at once: one
    admin record, one session, and the other is sent to /login."""
    stack = stub_stack
    browsers = []
    for _ in range(2):
        status, page, cookie, token = stack.setup_step1(secrets.token_urlsafe(18))
        key = stack.key_on(page)
        assert status == 200 and key
        browsers.append((cookie, token, key))
    assert browsers[0][2] != browsers[1][2]
    step = int(time.time() // 30)
    answers: list = [None, None]
    gate = threading.Barrier(2)

    def finish(index: int) -> None:
        cookie, token, key = browsers[index]
        gate.wait(30)
        answers[index] = stack.setup_step2(cookie, token, totp_code(key, step))

    threads = [threading.Thread(target=finish, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert all(answers), answers
    assert [a[0] for a in answers] == [303, 303]
    assert sorted(dict(a[1]).get("Location") for a in answers) == ["/", "/login"]
    winner = next(i for i, a in enumerate(answers) if dict(a[1]).get("Location") == "/")
    session = cookie_from(answers[winner][1], SESSION_COOKIE)
    assert session and cookie_from(answers[1 - winner][1], SESSION_COOKIE) is None
    assert stack.fetch("GET", "/", {"Cookie": f"bp_session={session}"}, session=False)[0] == 200
    assert [name for name in data_files(stack) if "admin" in name] == ["admin.json"]
    record = stack.exec("bphome", ["cat", "/data/bphome/admin.json"]).stdout
    assert browsers[winner][2] in record and browsers[1 - winner][2] not in record
    events = sorted(line.split(" bphome ")[1].split(" ip=")[0] for line in audit_lines(stack))
    assert events == ["setup-complete", "setup-refused reason=already-done"]


def test_killed_setup_restarts_cleanly(stub_stack):
    """The home app is killed between the form's two steps: nothing on its volume names an
    admin, the old step 2 is gone, and setup starts again from step 1 and makes one admin."""
    stack = stub_stack
    status, page, cookie, token = stack.setup_step1(secrets.token_urlsafe(18))
    key = stack.key_on(page)
    assert status == 200 and key
    assert [name for name in data_files(stack) if name != "audit.log"] == []
    kill = subprocess.run(["docker", "kill", container(stack, "bphome")],
                          capture_output=True, text=True, timeout=60)
    assert kill.returncode == 0, kill.stderr
    stack.up()
    wait_setup_page(stack, 'data-setup="password"', timeout_s=180)
    assert [name for name in data_files(stack) if name != "audit.log"] == []
    status, headers, body = stack.setup_step2(cookie, token, stack.next_code(key))
    assert (status, said(body)) == (400, TIMED_OUT)
    assert stack.fetch("GET", "/", session=False)[0] == 302
    stack.setup_through_form()
    assert stack.admin.record.totp_secret != key
    assert stack.http("/")[0] == 200
    listing = data_files(stack)
    assert listing == ["admin.json", "audit.log", "ollama.json", "totp-last-step"], listing


def test_totp_secret_shown_once(stub_stack):
    """The key is on the one answer to step 1: a reload says the setup was interrupted and
    drops it, a wrong code's page does not hold it, and after setup no page, no log and no
    process's command line or environment does. Only a browser's own navigation drops the
    setup (the review's finding 5): the same GET without the Sec-Fetch headers of one shows
    no key, sets no cookie, leaves the setup as it is and says so ("Setup is still open.",
    not "Setup was interrupted.")."""
    stack = stub_stack
    status, page, cookie, token = stack.setup_step1(secrets.token_urlsafe(18))
    dropped = stack.key_on(page)
    assert status == 200 and dropped and 'class="qr-code"' in page
    jar = {"Cookie": f"bp_csrf={cookie}"}
    status, headers, kept = stack.fetch("GET", "/setup", jar, session=False)
    assert status == 200 and "Setup is still open." in kept and "Start again" in kept
    assert "Start again only if that page is lost." in kept and "interrupted." not in kept
    assert stack.key_on(kept) is None and 'class="qr-code"' not in kept
    assert not any(name.lower() == "set-cookie" for name, _ in headers), \
        "a GET that is no navigation set a cookie"
    status, headers, reload = stack.fetch(
        "GET", "/setup", {**jar, "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document",
                          "Sec-Fetch-Site": "same-origin"}, session=False)
    assert status == 200 and "Setup was interrupted." in reload and "Start again" in reload
    assert "Start again to get a new one." in reload and "still open" not in reload
    assert stack.key_on(reload) is None and 'class="qr-code"' not in reload
    status, headers, body = stack.setup_step2(cookie, token, stack.next_code(dropped))
    assert (status, said(body)) == (400, TIMED_OUT)

    status, page, cookie, token = stack.setup_step1(secrets.token_urlsafe(18))
    key = stack.key_on(page)
    assert status == 200 and key and key != dropped
    wrong = "000000" if "000000" not in {
        totp_code(key, int(time.time() // 30) + d) for d in (-1, 0, 1, 2)} else "111111"
    status, headers, body = stack.setup_step2(cookie, token, wrong)
    assert (status, said(body)) == (400, WRONG_CODE)
    assert stack.key_on(body) is None and 'class="qr-code"' not in body
    status, headers, body = stack.setup_step2(cookie, token, stack.next_code(key))
    assert status == 303 and dict(headers).get("Location") == "/"
    stack.session = cookie_from(headers, SESSION_COOKIE)
    grouped = " ".join(key[i:i + 4] for i in range(0, len(key), 4))
    for path in ("/", "/system", "/setup", "/login"):
        for session in (True, False):
            status, headers, body = stack.fetch("GET", path, session=session)
            for text in (body, repr(headers)):
                assert key not in text and grouped not in text and dropped not in text, path
    seen = {"the stack's logs": stack.logs()}
    for service in ("bphome", "front"):
        proc = stack.exec(service, ["sh", "-c", PROC])
        assert proc.returncode == 0 and proc.stdout, (service, proc.stderr)
        seen[f"{service}'s processes"] = proc.stdout
    for where, text in seen.items():
        assert key not in text and dropped not in text and grouped not in text, where


def run_admin(stack, command: list[str], typed: str | None):
    proc = stack.exec("bphome", [ADMIN, *command], stdin=typed if typed is not None else "")
    return proc.returncode, proc.stdout, proc.stderr


def test_admin_ollama_url_runs_the_same_check(stub_stack):
    """`docker compose exec -T bphome bphome-admin ollama-url` with the address on standard
    input: the form's check and the form's lines, ollama.json rewritten as the app's user
    and one audit line; an address the form refuses changes nothing."""
    stack = stub_stack
    page = html.unescape(stack.setup_through_form())
    before = stack.exec("bphome", ["cat", "/data/bphome/ollama.json"]).stdout
    time.sleep(1.1)  # the document's time is to the second
    code, out, err = run_admin(stack, ["ollama-url"], OLLAMA_STUB_URL + "\n")
    assert (code, err) == (0, ""), err
    lines = out.splitlines()
    expected = [FOUND, *OLLAMA_STUB_MODELS, PULL, *(f"ollama pull {model}" for model in REQUIRED)]
    assert lines[:-1] == expected and all(line in page for line in expected)
    assert AUDIT_LINE.fullmatch(lines[-1]) and lines[-1].endswith(" ollama-url-set ip=127.0.0.1")
    assert audit_lines(stack)[-1] == lines[-1]
    after = stack.exec("bphome", ["cat", "/data/bphome/ollama.json"]).stdout
    assert after != before and json.loads(after)["url"] == OLLAMA_STUB_URL
    owner = stack.exec("bphome", ["stat", "-c", "%a %u:%g", "/data/bphome/ollama.json"])
    assert owner.stdout.strip() == "600 7108:7108"
    for address, sentence in (
            ("http://ollama-stub:9", "http://ollama-stub:9 refused the connection."),
            ("http://front:8080", "http://front:8080 is not an address setup may use.")):
        code, out, err = run_admin(stack, ["ollama-url"], address + "\n")
        assert code == 1 and out == "" and err.splitlines()[0].startswith(sentence), err
        assert err.splitlines()[-1] == "bphome-admin: nothing was changed"
    assert stack.exec("bphome", ["cat", "/data/bphome/ollama.json"]).stdout == after
    assert stack.http("/system")[0] == 200  # the session and the admin are untouched
    # As another user the command refuses: its files would be unreadable to the app.
    proc = stack.exec("bphome", [ADMIN, "ollama-url"], user="0:0", stdin=OLLAMA_STUB_URL + "\n")
    assert proc.returncode == 1 and "as the home app's own user" in proc.stderr


def test_admin_reset_reopens_setup_and_ends_sessions(stub_stack):
    """`bphome-admin reset` with the word reset on standard input, while the app runs: the
    admin record, the last used code and the failed sign-in counter are gone, every page
    answers 302 /setup with the old session, and setup works again; ollama.json and the
    audit log stay. Any other input removes nothing."""
    stack = stub_stack
    stack.setup_through_form()
    old_session, old_key = stack.session, stack.admin.record.totp_secret
    assert stack.http("/system")[0] == 200
    for typed in ("", "RESET\n", "yes\n", "reset now\n"):
        code, out, err = run_admin(stack, ["reset"], typed)
        assert (code, out) == (2, "") and "nothing was removed" in err, (typed, err)
    assert "admin.json" in data_files(stack) and stack.http("/system")[0] == 200

    code, out, err = run_admin(stack, ["reset"], "reset\n")
    assert (code, err) == (0, ""), err
    assert out.splitlines()[0].endswith(" bphome admin-reset ip=127.0.0.1")
    assert "Every session has ended. Open /setup to set up again." in out
    assert data_files(stack) == ["audit.log", "ollama.json"]
    assert audit_lines(stack)[-1] == out.splitlines()[0]
    for path in ("/", "/system", "/login"):
        status, headers, body = stack.fetch("GET", path)
        assert (status, dict(headers).get("Location"), body) == (302, "/setup", ""), path
    status, page = stack.http("/setup")
    assert status == 200 and 'data-setup="password"' in page

    stack.session = None
    stack.setup_through_form()
    assert stack.admin.record.totp_secret != old_key and stack.http("/system")[0] == 200
    status, headers, _ = stack.fetch("GET", "/system", {"Cookie": f"bp_session={old_session}"},
                                     session=False)
    assert (status, dict(headers).get("Location")) == (302, "/login")


def test_admin_command_reads_values_only_on_stdin(stub_stack):
    """An address or the word reset given as an argument is refused, not used and not
    repeated; nothing the command reads or prints reaches a command line or a log."""
    stack = stub_stack
    stack.setup_through_form()
    before = (data_files(stack), admin_record(stack),
              stack.exec("bphome", ["cat", "/data/bphome/ollama.json"]).stdout)
    marked = "http://argv-mark.example:11434"
    for command in ([], ["ollama-url", marked], ["reset", "reset"], ["--help"], [marked]):
        code, out, err = run_admin(stack, command, "reset\n")
        assert (code, out) == (2, "") and err.startswith("usage: bphome-admin "), (command, err)
        assert "argv-mark" not in err
    code, out, err = run_admin(stack, ["ollama-url"], "")
    assert (code, out) == (2, "") and "on standard input" in err
    assert before == (data_files(stack), admin_record(stack),
                      stack.exec("bphome", ["cat", "/data/bphome/ollama.json"]).stdout)
    assert stack.http("/system")[0] == 200
