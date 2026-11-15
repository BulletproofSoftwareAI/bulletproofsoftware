"""images/init/requirements.txt, the store steps' lock (Task 2.1, spec call 9).

- It holds exactly pg8000's dependency closure, read from the installed packages'
  metadata, so nothing extra and nothing missing.
- Every pin is the version and the hashes home/requirements.txt already locks (one
  review of each package, the same cooldown cutoff).
- images/init/Dockerfile installs it in a builder stage only, wheels only, every
  hash checked, no dependency pip would pick by itself; the runtime gets the venv
  without pip.
"""

from __future__ import annotations

import importlib.metadata
import re
from pathlib import Path

from test_bphome_requirements import HOME_LOCK, locked, norm

REPO_ROOT = Path(__file__).resolve().parents[2]
INIT_LOCK = REPO_ROOT / "images" / "init" / "requirements.txt"
DOCKERFILE = REPO_ROOT / "images" / "init" / "Dockerfile"


def closure(root: str) -> set[str]:
    """``root`` and every distribution it requires, recursively (no extras, no markers
    that exclude this platform)."""
    seen: set[str] = set()
    todo = [root]
    while todo:
        name = norm(todo.pop())
        if name in seen:
            continue
        seen.add(name)
        for req in importlib.metadata.requires(name) or []:
            if ";" in req and "extra ==" in req:
                continue
            todo.append(re.split(r"[ <>=!~;\[(]", req, maxsplit=1)[0])
    return seen


def test_the_lock_is_exactly_pg8000s_closure():
    assert set(locked(INIT_LOCK)) == closure("pg8000")
    assert set(locked(INIT_LOCK)) == {"pg8000", "scramp", "asn1crypto", "python-dateutil", "six",
                                      "tzdata"}


def test_every_pin_is_the_home_locks_pin_and_hashes():
    home = locked(HOME_LOCK)
    for name, (version, hashes) in locked(INIT_LOCK).items():
        assert name in home, name
        assert (version, hashes) == home[name], name
        assert hashes, name


def test_the_lock_records_the_homes_cooldown_cutoff():
    cutoff = re.compile(r"^# cutoff=(\d{4}-\d\d-\d\d)$", re.M)
    assert cutoff.findall(INIT_LOCK.read_text()) == cutoff.findall(HOME_LOCK.read_text())


def test_the_dockerfile_installs_it_in_a_builder_stage_without_pip_at_runtime():
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text())
    stages = re.split(r"^FROM ", text, flags=re.M)[1:]
    assert len(stages) == 2, "expected a builder stage and the runtime stage"
    builder, runtime = stages
    assert re.match(r"\S+@sha256:[0-9a-f]{64} AS stores-builder\b", builder), builder[:120]
    install = re.search(r"pip install [^;]*", builder).group(0)
    for flag in ("--require-hashes", "--only-binary=:all:", "--no-deps", "--no-cache-dir",
                 "-r /tmp/bp-init/requirements.txt"):
        assert flag in install, flag
    assert "source=requirements.txt,target=/tmp/bp-init/requirements.txt" in builder
    assert "pip check" in builder and "pip uninstall --yes pip" in builder
    assert "import pg8000" in builder
    assert "COPY --from=stores-builder /opt/bp/venv /opt/bp/venv" in runtime
    assert "pip install" not in runtime
