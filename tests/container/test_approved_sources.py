"""From an approval on the dashboard to the start of a build, in the built suite.

One stack and one way through it, as a person goes it:
  1. The PRD and Design pages are empty, then hold one PRD and one design with an image, both
     written, linked and approved through the front door.
  2. The commands are read from the Design page. Its bp-design and bp-prd lines run in the
     workspace as the Terminal's user and place exactly the approved bytes.
  3. The start command goes to conductor-dev's own check, as its hooks.json runs it on a typed
     prompt. The approved files are accepted. A changed PRD, a changed design text and a changed
     image are each refused, at the start and on resume, and by the check that commands/conduct.md
     has the Conductor run on its record.

What stands in for something here, and what is not shown:
  - Claude Code is not installed in a test stack, so the plugin runs from the image's own copy
    (the seed that the workspace installs it from), and the test gives the prompt to the hook
    itself, and writes the hook's two objects into conductor-state.json, which
    commands/conduct.md tells the Conductor to do (step 3b).
  - That the brief of an agent names the approved file is an instruction in that command, and no
    program checks a brief. What programs check is the record: its path and its hashes.
  - For a changed design conductor-dev names the design "with its images" and both hashes, not
    which of the files differs. bp-design check names the file.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import shlex
import struct
import subprocess
import zlib

import pytest

from compose_harness import SESSION_COOKIE

pytestmark = pytest.mark.container

SERVICE, TERMINAL_USER = "workspace", "7400"
PLUGIN = "/opt/bp/claude-seed/marketplace/plugins/conductor-dev"
PROJECT = "/work/shop"
PRD_FILE, DESIGN_FILE = "docs/prd/tea-shop.md", "docs/design/shop-screen.md"
IMAGE_FILE = "docs/design/shop-screen/basket.png"
REQUIREMENT = "FR-701"
DESIGN = ("# Shop screen\n\n## Architecture\n\n"
          f"{REQUIREMENT}: the basket is one page, see the image \u201cbasket\u201d.\n")


def png() -> bytes:
    """A real picture of 4 by 3 grey points."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + b"\x80" * 4) * 3)) + chunk(b"IEND", b""))


def words(page: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def get(stack, path: str) -> str:
    status, page = stack.http(path)
    assert status == 200, (path, status, words(page)[:300])
    return page


def token(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def sent(answer) -> str:
    """The address that a saved form leads to."""
    status, headers, page = answer
    assert status == 303, (status, words(page)[:400])
    return {k.lower(): v for k, v in headers}["location"]


def post(stack, form_page: str, action: str, **fields: str) -> str:
    return sent(stack.post_form(action, {"csrf": token(get(stack, form_page)), **fields},
                                f"{SESSION_COOKIE}={stack.session}"))


def written(stack, kind: str, text: str, **fields: str) -> str:
    """The id of a new document, sent as a browser sends a text: with CR LF."""
    to = post(stack, f"/{kind}?new=template", f"/{kind}/save", step="save", id="", base="0",
              folder="shop", note="", text=text.replace("\n", "\r\n"), **fields)
    return re.fullmatch(rf"/{kind}\?id=([0-9a-f]{{32}})", to).group(1)


def upload(stack, rid: str, name: str, data: bytes) -> None:
    mark = "bp-test-form"
    fields = {"csrf": token(get(stack, f"/design?id={rid}")), "id": rid, "base": "1"}
    body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                    .encode() for k, v in fields.items())
    body += (f'--{mark}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
             "Content-Type: image/png\r\n\r\n").encode() + data + f"\r\n--{mark}--\r\n".encode()
    sent(stack.fetch("POST", "/design/images", {
        "Content-Type": f"multipart/form-data; boundary={mark}", "Origin": stack.origin()}, body))


def decide(stack, kind: str, rid: str, decision: str) -> None:
    """Press the page's own button: the version and the SHA-256 are those of its form."""
    page = get(stack, f"/{kind}?id={rid}")
    form = next(f for f in re.findall(r"<form .*?</form>", page, re.S)
                if f'name="decision" value="{decision}"' in f)
    action = re.search(r'action="([^"]+)"', form).group(1)
    fields = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form))
    sent(stack.post_form(action, {**fields, "decision": decision},
                         f"{SESSION_COOKIE}={stack.session}"))


def terminal(stack, line: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    """One line in a login shell of the workspace, as the Terminal's user."""
    return stack.exec(SERVICE, ["bash", "-lc", line], user=TERMINAL_USER, stdin=stdin)


def ran(proc: subprocess.CompletedProcess) -> str:
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout


def content(stack, path: str) -> bytes:
    return base64.b64decode(ran(terminal(stack, f"base64 {PROJECT}/{path}")))


def prompt(stack, text: str) -> subprocess.CompletedProcess:
    """What conductor-dev's hook answers to a typed prompt, run with the command of its own
    hooks.json. Exit 2 blocks the prompt (Claude Code's contract for this hook)."""
    hooks = json.loads(ran(terminal(stack, f"cat {PLUGIN}/hooks/hooks.json")))["hooks"]
    command, = [h["command"] for group in hooks["UserPromptSubmit"] for h in group["hooks"]
                if "prd-intake.py" in h["command"]]
    return terminal(stack, f"export CLAUDE_PLUGIN_ROOT={PLUGIN}; cd {PROJECT} && {{ {command}; }}",
                    stdin=json.dumps({"prompt": text, "cwd": PROJECT}))


def recorded_check(stack) -> subprocess.CompletedProcess:
    """commands/conduct.md, "Approved versions", step 2."""
    return terminal(stack, f"cd {PROJECT} && python3 {PLUGIN}/scripts/prd-intake.py "
                           "sources --project-root .")


def accepted(proc: subprocess.CompletedProcess, prd_sha: str, design_sha: str) -> dict:
    """The start went through for exactly these versions. Returns the objects to record."""
    out = ran(proc)
    assert f"APPROVED-SOURCE prd {PRD_FILE} sha256={prd_sha}" in out, out
    assert f"APPROVED-SOURCE design {DESIGN_FILE} sha256={design_sha}" in out, out
    return {k: json.loads(v) for k, v in
            re.findall(r"^(approved_sources|prd_intake)=(.+)$", out, re.M)}


def refused(proc: subprocess.CompletedProcess, code: int, *named: str) -> None:
    said = proc.stdout + proc.stderr
    assert proc.returncode == code, (proc.returncode, said)
    assert [n for n in named if n not in said] == [], said


def test_a_build_starts_only_from_what_was_approved_on_the_dashboard(stack):
    stack.wait_healthy()

    # 1. Nothing is there before a person writes something.
    for kind, empty in (("prd", "No PRD yet"), ("design", "No design yet")):
        page = get(stack, f"/{kind}")
        assert empty in words(page) and f"/{kind}?id=" not in page
        assert not re.search(r"\b(sample|preview|example)\b", words(page), re.I), words(page)

    # The PRD: the page's own template with every section written.
    start = html.unescape(re.search(r'<textarea id="prd-text"[^>]*>\n(.*?)</textarea>',
                                    get(stack, "/prd?new=template"), re.S).group(1))
    text = re.sub(r"(?m)^(#+ .*)$", r"\1\n\nWritten.\n", start.replace("\r\n", "\n")).rstrip()
    text += f"\n\n- {REQUIREMENT}: As a guest, I want a basket, as {DESIGN_FILE} shows it\n"
    prd = written(stack, "prd", text, title="Tea shop")
    design = written(stack, "design", DESIGN, title="Shop screen", prd=prd)
    upload(stack, design, "basket.png", png())
    page = get(stack, f"/design?id={design}")
    row = re.search(rf'<tr data-met="(\w+)"><th scope="row">{REQUIREMENT}</th>', page)
    assert row and row.group(1) == "yes", words(page)
    assert "/conductor-dev:conduct" not in page, "a command before the approval"
    decide(stack, "prd", prd, "approve")
    decide(stack, "design", design, "approve")
    assert "Shop screen version 2 approved" in words(get(stack, f"/prd?id={prd}"))
    for kind in ("prd", "design"):
        assert set(re.findall(rf'<li><a href="/{kind}\?id=([0-9a-f]+)"',
                              get(stack, f"/{kind}"))) == {prd if kind == "prd" else design}

    # 2. The four lines to copy, in the page's order.
    page = get(stack, f"/design?id={design}")
    assert "The Conductor will refuse this command" not in words(page)
    place_design, place_prd, conduct, check = (html.unescape(c) for c in re.findall(
        r'<pre class="prd-cmd"[^>]*><code>(.*?)</code></pre>', page, re.S))
    ran(terminal(stack, f"mkdir {PROJECT} && cd {PROJECT} && git init -q"))
    ran(terminal(stack, place_design))
    ran(terminal(stack, place_prd))
    files = {PRD_FILE: text.encode(), DESIGN_FILE: DESIGN.encode(), IMAGE_FILE: png()}
    assert {path: content(stack, path) for path in files} == files
    assert sorted(ran(terminal(stack, f"cd {PROJECT} && find docs -type f")).split()) \
        == sorted([*files, *(f[:-3] + ".approval.json" for f in (PRD_FILE, DESIGN_FILE))])

    # 3. The start, from the paths and hashes that the page printed.
    options = dict(re.findall(r"--([a-z0-9-]+) (\S+)", conduct))
    assert (options["prd"], options["design"]) == (PRD_FILE, DESIGN_FILE), conduct
    prd_sha, design_sha = options["expect-sha256"], options["expect-design-sha256"]
    sha = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
    assert prd_sha == sha[PRD_FILE]
    refused(terminal(stack, check), 1, "nothing recorded")
    record = accepted(prompt(stack, conduct), prd_sha, design_sha)
    assert record["prd_intake"]["path"] == PRD_FILE
    assert record["prd_intake"]["sha256"] == prd_sha
    assert record["approved_sources"] == {
        "prd": {"path": PRD_FILE, "sha256": prd_sha},
        "design": {"path": DESIGN_FILE, "sha256": design_sha, "text_sha256": sha[DESIGN_FILE],
                   "images": {"basket.png": sha[IMAGE_FILE]}}}
    ran(terminal(stack, f"cat > {PROJECT}/conductor-state.json", stdin=json.dumps(
        {"workflow_id": "approved-sources-test", "initiated_at": "2026-01-01T00:00:00Z",
         **record})))
    resume = "/conductor-dev:conduct resume"
    for unchanged in (recorded_check(stack), prompt(stack, resume)):
        accepted(unchanged, prd_sha, design_sha)
    assert "All three are the same" in ran(terminal(stack, check))
    # Controls: the checks of this test fail when they should.
    unchanged = prompt(stack, conduct)
    assert unchanged.returncode == 0, unchanged.stderr
    with pytest.raises(AssertionError):
        refused(unchanged, 2)
    other = "0" * 64
    for right in (prd_sha, design_sha):
        wrong = prompt(stack, conduct.replace(right, other))
        refused(wrong, 2, other, right, "Put the approved version back")
        with pytest.raises(AssertionError):
            accepted(wrong, prd_sha, design_sha)

    # One changed file at a time. The plugin refuses each of them, at the
    # start, on resume and in the check of its record. Its release gate is not run here.
    for path, says, approved in ((PRD_FILE, PRD_FILE, prd_sha),
                                 (DESIGN_FILE, f"{DESIGN_FILE} with its images", design_sha),
                                 (IMAGE_FILE, f"{DESIGN_FILE} with its images", design_sha)):
        file = shlex.quote(f"{PROJECT}/{path}")
        ran(terminal(stack, f"cp {file} /tmp/approved-copy && printf x >> {file}"))
        assert [p for p in files if content(stack, p) != files[p]] == [path]
        named = (f"{says} is not the approved version", f"approved is SHA-256 {approved}")
        code = "PRD" if path == PRD_FILE else "DESIGN"
        refused(prompt(stack, conduct), 2, f"{code}-SHA256-MISMATCH", *named, "nothing was started")
        refused(prompt(stack, resume), 2, "APPROVED-SOURCE-CHANGED", *named, "Nothing was resumed")
        refused(recorded_check(stack), 1, "APPROVED-SOURCE-CHANGED", *named)
        if path != PRD_FILE:    # the Design page's check is of the design only
            refused(terminal(stack, check), 1, f"{path} has other bytes")
        ran(terminal(stack, f"cat /tmp/approved-copy > {file} && rm /tmp/approved-copy"))
        accepted(prompt(stack, conduct), prd_sha, design_sha)

    # A withdrawn approval. The plugin compares files with a hash and cannot know of it, as the
    # page says; bp-design does.
    decide(stack, "design", design, "withdraw")
    accepted(prompt(stack, conduct), prd_sha, design_sha)
    refused(terminal(stack, check), 1, "its approval was withdrawn")
