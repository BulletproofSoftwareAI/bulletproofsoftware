"""The docs-portal build inputs (Task 2.10), offline.

- the Dockerfile's DOCS_PORTAL_COMMIT equals the components.lock commit, and the
  lock names the build script;
- the venv lock pins every package by version and SHA-256, and the component's own
  pins need no override;
- WeasyPrint's system libraries come from build/wolfi-weasyprint.lock, a second
  Wolfi lock under the same rules as the runtime's, installed only into
  -python-services, in both of its stages;
- the shipped file list, and the install script is POSIX sh;
- the measurement workflow stages docs-portal with event-router.
The image build itself proves the rest: the pin check against the component's own
requirements.txt, the hash-checked install, and a PDF rendered with a real font
(build/components/docs-portal.sh).
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.path.insert(0, str(BUILD))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_component_pins as ccp  # noqa: E402
import fetch_components as fc  # noqa: E402
import stage_component as sc  # noqa: E402
from test_wolfi_python_lock import LINE, lock_cutoff, lock_rows, rule_problems  # noqa: E402

REQS = BUILD / "components" / "docs-portal.requirements.txt"
OVERRIDES = BUILD / "components" / "docs-portal.overrides"
SCRIPT = BUILD / "components" / "docs-portal.sh"
DOCKERFILE = REPO_ROOT / "images" / "python-services" / "Dockerfile"
WEASY_LOCK = BUILD / "wolfi-weasyprint.lock"
PY_LOCK = BUILD / "wolfi-python.lock"
# docs-portal's own pins at the components.lock commit (requirements.txt of v0.2.10, which is
# v0.2.6's unchanged).
COMPONENT_PINS = {"fastapi": "0.140.7", "starlette": "1.3.1", "uvicorn": "0.32.0",
                  "markdown": "3.8.1", "pygments": "2.20.0", "weasyprint": "70.0"}


def test_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)["docs-portal"]
    text = DOCKERFILE.read_text()
    pins = re.findall(r"^ARG DOCS_PORTAL_COMMIT=([0-9a-f]{40})$", text, re.M)
    assert pins == [comp.commit] == ["93858ba5c27344b68b823e56e65a3549fbdcc0f2"]
    assert comp.build == "build/components/docs-portal.sh"
    assert comp.containers == ("python-services",)
    assert "sh /tmp/bp-build/components/docs-portal.sh /tmp/bp-src/docs-portal /opt/bp/docs-portal" \
        in text
    assert "COPY --from=builder /opt/bp/docs-portal /opt/bp/docs-portal" in text


def test_every_locked_package_is_pinned_by_version_and_sha256():
    text = REQS.read_text()
    blocks = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                        text, re.M)
    pins = ccp.locked_pins(REQS)
    assert len(blocks) == len(pins) == 34
    assert {name: ver for name, ver, _ in blocks} == pins
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", text, re.M), name
    # The cooldown the file records: 14 days before it was locked on 2026-11-15.
    assert "python3 build/lock_pypi.py resolved.txt --cutoff 2026-11-01" in text


def test_the_component_pins_need_no_override(tmp_path):
    """Every docs-portal pin installs unchanged on Python 3.14 (Task 2.0 measured it), so
    the overrides file lists nothing; the build-time pin check holds against these pins."""
    assert ccp.overrides(OVERRIDES) == {}
    locked = ccp.locked_pins(REQS)
    for name, version in COMPONENT_PINS.items():
        assert locked[name] == version, name
    req = tmp_path / "requirements.txt"
    req.write_text("".join(f"{n}{'[standard]' if n == 'uvicorn' else ''}=={v}\n"
                           for n, v in COMPONENT_PINS.items()))
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"), str(req),
                           str(REQS), str(OVERRIDES)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "6 component pins match the lock (0 reviewed overrides, 34 locked packages)" in proc.stdout


def test_the_shipped_file_list():
    assert sc.read_file_list(BUILD / "components" / "docs-portal.files") == [
        "app.py", "requirements.txt", "LICENSE", "NOTICE"]


def test_install_script_is_posix_sh_and_clean_under_shellcheck():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_install_script_refuses_a_foreign_staging(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "COMMIT").write_text("0" * 40 + "\n")
    proc = subprocess.run(["sh", str(SCRIPT), str(src), str(tmp_path / "dest"), "1" * 40,
                           str(BUILD)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1
    assert f"staged commit {'0' * 40} is not the pinned {'1' * 40}" in proc.stderr
    assert not (tmp_path / "dest").exists()


def test_install_script_proves_pdf_rendering_with_a_real_font():
    """The builder renders a page through the portal's own no-fetch path and refuses a
    PDF that embeds no font from the locked font package."""
    text = SCRIPT.read_text()
    assert "url_fetcher=m._NO_FETCH" in text
    assert "b'%PDF-'" in text and "b'Liberation'" in text


# --- WeasyPrint's system libraries ------------------------------------------------------


def test_weasyprint_lock_follows_the_cooldown_rules():
    text = WEASY_LOCK.read_text()
    assert lock_cutoff(text) == dt.date(2026, 11, 1)
    rows = lock_rows(text)
    assert rule_problems(rows, lock_cutoff(text)) == []
    # No exception: every pin is cooled.
    assert {m["rule"] for m in rows} == {"cooled"}
    for line in text.splitlines():
        if line and not line.startswith("#") and not line.startswith("cutoff="):
            assert LINE.match(line), line


def test_weasyprint_lock_holds_pango_and_its_fonts_and_nothing_of_the_runtime():
    names = {m["name"] for m in lock_rows(WEASY_LOCK.read_text())}
    runtime = {m["name"] for m in lock_rows(PY_LOCK.read_text())}
    assert not names & runtime, names & runtime
    # WeasyPrint 70 loads these by name (weasyprint/text/ffi.py); the font is what it lays
    # text out with (no font leaves no glyphs), and fontconfig is how it finds it.
    assert {"pango", "harfbuzz", "fontconfig", "fontconfig-config", "libfontconfig1", "freetype",
            "fribidi", "glib", "font-liberation"} <= names
    assert not [n for n in names if n.startswith(("python", "py3", "nodejs"))]
    assert len(names) == 25


def test_only_python_services_installs_the_weasyprint_lock_in_both_stages():
    call = ("sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock "
            "/tmp/bp-build/wolfi-weasyprint.lock")
    text = DOCKERFILE.read_text()
    # The builder renders a PDF to prove the libraries; the runtime carries them.
    assert text.count(call) == 2, text.count(call)
    assert text.count("source=wolfi-weasyprint.lock,target=/tmp/bp-build/wolfi-weasyprint.lock") == 2
    for role in ("init", "front", "workspace"):
        other = (REPO_ROOT / "images" / role / "Dockerfile").read_text()
        assert "wolfi-weasyprint.lock" not in other, role
    # fontconfig's cache is built into the image, so a read-only root never needs one.
    assert "fc-cache" in text


def test_the_fontconfig_cache_stays_valid_in_the_image_for_a_service_user():
    """fontconfig trusts a font directory's cache only while the directory's mtime, to the
    nanosecond, is the one the cache recorded; an image layer keeps whole seconds only. Built
    as before, the cache was stale in the image (measured 2026-11-16 on :dev-t210: the font
    directories' mtimes end in 000000000, and fc-list as uid 7105 printed "Fontconfig error:
    No writable cache directories" and rescanned every font). So the step sets each font
    directory to its own whole second before fc-cache, checks that no font directory keeps a
    fraction, and then requires fc-list, run as an unprivileged uid that can write no cache,
    to list Liberation Sans with nothing on stderr."""
    text = DOCKERFILE.read_text()
    start = text.index("RUN set -eu; python3 -I -c 'import os; [os.utime(")
    step = text[start:text.index("\n\n", start)]
    utime, cache = step.index("os.utime("), step.index("fc-cache -s -f")
    assert "// 10**9 * 10**9" in step[utime:cache]
    assert '"/usr/share/fonts"' in step[utime:cache]
    after = step[cache:]
    assert "st_mtime_ns % 10**9" in after, "no check that the font directories keep no fraction"
    check = after[after.index("os.setuid(65534)"):]
    assert "os.setgroups([])" in after and "os.setgid(65534)" in after
    assert '["fc-list"]' in check and "not r.stderr" in check and '"Liberation Sans"' in check
    # The old check, which ran fc-list as root (who can always write a cache), is gone.
    assert "fc-list | grep -q 'Liberation Sans'" not in text


def test_the_measurement_stages_docs_portal_too():
    text = (REPO_ROOT / ".github" / "workflows" / "measure.yml").read_text()
    # With Task 2.7's a2a-gateway and Task 2.5's metrics-engine the step stages every
    # component in name order (test_measure_workflow.py), so docs-portal comes after
    # a2a-gateway and before event-router, and all of them before the build.
    assert text.index("stage_component.py a2a-gateway") < text.index(
        "stage_component.py docs-portal") < text.index("stage_component.py event-router") \
        < text.index("docker compose --env-file dev.env build")


@pytest.mark.parametrize("path", ["images/python-services/Dockerfile", "compose.yaml"])
def test_the_staging_hint_names_docs_portal(path):
    assert "build/stage_component.py docs-portal" in (REPO_ROOT / path).read_text()
