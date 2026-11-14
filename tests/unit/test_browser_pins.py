"""The browser tests' pins (Task 1.7 S3, plan Revision 6, call 12), offline.

The Playwright image is the v1.64.1-noble tag pinned by digest, and its Python wheel is
playwright 1.64.1, the same release, locked by version and SHA-256 with its closure in
tests/requirements-browser.txt under a cutoff at least 14 days before the lock was made.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST = (REPO_ROOT / "tests" / "container" / "test_browser.py").read_text()
LOCK = (REPO_ROOT / "tests" / "requirements-browser.txt").read_text()


def test_the_playwright_image_is_pinned_by_digest():
    m = re.search(r'^PLAYWRIGHT_IMAGE = "([^"]+)"$', TEST, re.M)
    assert m, "no PLAYWRIGHT_IMAGE"
    assert re.fullmatch(r"mcr\.microsoft\.com/playwright/python:v1\.64\.1-noble@sha256:[0-9a-f]{64}",
                        m.group(1)), m.group(1)
    run = TEST[TEST.index("def run_browser"):TEST.index("def wait_lights_settled")]
    assert '"--pull", "never"' in run and "PLAYWRIGHT_IMAGE" in run
    for flag in ('"--read-only"', '"--cap-drop", "ALL"', '"no-new-privileges:true"',
                 '"--user", "pwuser"', '"--rm"'):
        assert flag in run, flag
    assert "--require-hashes --only-binary=:all: --no-deps" in run


def test_the_browser_wheels_are_locked_and_cooled():
    text = LOCK.replace("\\\n", " ")
    pins = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([a-z0-9-]+)==(\S+)((?:\s+--hash=sha256:[0-9a-f]{64})+)", line)
        assert m, line
        pins[m.group(1)] = m.group(2)
    assert pins == {"greenlet": "3.5.6", "playwright": "1.64.1", "pyee": "14.0.0",
                    "typing-extensions": "4.16.0"}
    # The wheel is the image's own release.
    image_version = re.search(r"python:v([0-9.]+)-noble@", TEST).group(1)
    assert pins["playwright"] == image_version
    cutoff = dt.date.fromisoformat(re.search(r"^# cutoff=(\S+)$", LOCK, re.M).group(1))
    made = dt.date.fromisoformat(re.search(r"^# Generated (\S+):$", LOCK, re.M).group(1))
    assert made - cutoff >= dt.timedelta(days=14)
