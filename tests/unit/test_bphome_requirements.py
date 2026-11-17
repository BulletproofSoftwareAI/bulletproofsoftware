"""home/requirements.txt, the home app's lock (plan Revision 6, call 10).

- Every package is pinned by version and by at least one wheel SHA-256, and the
  file records the cooldown cutoff it was checked with.
- Every package it shares with -python-services (event-router's lock) has the same
  version and the same hashes: "the same pins and hashes as -python-services".
- requirements-dev.txt pins exactly the same versions, so the offline check runs
  the code the image runs, plus only the test client and its closure, each at
  event-router's pin.
- The modules bphome imports are all in the lock.
"""

from __future__ import annotations

import ast
import datetime as dt
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HOME_LOCK = REPO_ROOT / "home" / "requirements.txt"
SERVICES_LOCK = REPO_ROOT / "build" / "components" / "event-router.requirements.txt"
DEV = REPO_ROOT / "requirements-dev.txt"
PACKAGE = REPO_ROOT / "home" / "bphome"
TEST_CLIENT = {"httpx", "httpcore", "certifi"}
PYTEST = {"pytest", "iniconfig", "packaging", "pluggy", "pygments"}
# Import names that differ from their distribution names.
IMPORT_NAMES = {"jinja2": "jinja2", "fastapi": "fastapi", "starlette": "starlette",
                "uvicorn": "uvicorn", "pg8000": "pg8000", "argon2": "argon2-cffi",
                # Task 3.3: the setup page's QR code (setupform.py), and Markup for that
                # one trusted <svg> in app.py. Both were locked already.
                "segno": "segno", "markupsafe": "markupsafe"}


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked(path: Path) -> dict[str, tuple[str, frozenset[str]]]:
    """name -> (version, hashes) from a pip --require-hashes file."""
    text = path.read_text().replace("\\\n", " ")
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)((?:\s+--hash=sha256:[0-9a-f]{64})*)\s*$",
                     line)
        assert m, f"{path.name}: not a hashed pin: {line}"
        hashes = frozenset(re.findall(r"sha256:([0-9a-f]{64})", m.group(3)))
        out[norm(m.group(1))] = (m.group(2), hashes)
    return out


def dev_pins() -> dict[str, str]:
    out = {}
    for line in DEV.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)$", line)
        assert m, f"requirements-dev.txt: not an exact pin: {line}"
        assert norm(m.group(1)) not in out, f"pinned twice: {line}"
        out[norm(m.group(1))] = m.group(2)
    return out


def test_every_home_pin_has_a_hash_and_the_cutoff_is_cooled():
    pins = locked(HOME_LOCK)
    assert len(pins) >= 5
    for name, (version, hashes) in pins.items():
        assert hashes, f"{name}=={version} has no hash"
    m = re.search(r"^# cutoff=(\d{4}-\d{2}-\d{2})$", HOME_LOCK.read_text(), re.M)
    assert m, "home/requirements.txt records no cutoff"
    generated = re.search(r"Generated (\d{4}-\d{2}-\d{2})", HOME_LOCK.read_text())
    assert generated, "home/requirements.txt records no generation date"
    cutoff = dt.date.fromisoformat(m.group(1))
    assert dt.date.fromisoformat(generated.group(1)) - cutoff >= dt.timedelta(days=14)


def test_shared_packages_have_python_services_pins_and_hashes():
    home, services = locked(HOME_LOCK), locked(SERVICES_LOCK)
    shared = set(home) & set(services)
    assert {"fastapi", "starlette", "jinja2", "uvicorn", "pydantic"} <= shared
    for name in sorted(shared):
        assert home[name] == services[name], (name, home[name][0], services[name][0])


def test_dev_requirements_pin_the_home_lock_exactly():
    home, dev, services = locked(HOME_LOCK), dev_pins(), locked(SERVICES_LOCK)
    for name, (version, _) in home.items():
        assert dev.get(name) == version, f"requirements-dev.txt: {name} is {dev.get(name)}, " \
                                         f"home/requirements.txt has {version}"
    extra = set(dev) - set(home) - PYTEST
    assert extra == TEST_CLIENT, extra
    for name in TEST_CLIENT:
        assert dev[name] == services[name][0], name


def test_bphome_imports_only_locked_packages():
    home = locked(HOME_LOCK)
    imported = set()
    for path in PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    import sys
    third_party = {m for m in imported if m not in sys.stdlib_module_names}
    assert third_party == set(IMPORT_NAMES), third_party
    for module in third_party:
        assert norm(IMPORT_NAMES[module]) in home, module
