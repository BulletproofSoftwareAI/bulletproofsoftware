"""The Terminal page's third-party screen, pinned and built into the home app's image (Task 4.4,
"Terminal tools pinned" in docs/m4-test-rules.md), offline.

The browser never gets a page from the workspace container (the lane's design: bp controls every
byte that container sends). So the Terminal page's screen is the home app's own static files:
xterm.js and its fit addon, taken unmodified from their npm registry tarballs the way the IBM
Plex fonts are (build/third-party.lock, build/fetch_verified.py), into
/opt/bp/bphome/app/bphome/static/xterm/, which the app serves as
  /static/xterm/xterm.js   /static/xterm/xterm.css   /static/xterm/addon-fit.js
This slice ships the files only: the page, its script and the route are slice S9's.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PY = REPO_ROOT / "images" / "python-services"
STATIC = REPO_ROOT / "home" / "bphome" / "static"
LOCK = REPO_ROOT / "build" / "third-party.lock"
sys.path.insert(0, str(REPO_ROOT / "home"))

# package entry -> (the members the build takes, where each lands under static/xterm/)
WANTED = {
    "xterm": {"package/LICENSE": None, "package/lib/xterm.js": "xterm.js",
              "package/css/xterm.css": "xterm.css"},
    "xterm-addon-fit": {"package/LICENSE": None, "package/lib/addon-fit.js": "addon-fit.js"},
}
SERVED = ("/static/xterm/xterm.js", "/static/xterm/xterm.css", "/static/xterm/addon-fit.js")


def stages() -> tuple[str, str]:
    text = re.sub(r"\\\n", " ", (PY / "Dockerfile").read_text())
    builder, runtime = text.split("\n# --- runtime ", 1)
    return builder, runtime


def step() -> str:
    """The one RUN of the builder stage that fetches the xterm packages."""
    builder, _ = stages()
    runs = [line for line in builder.splitlines() if line.startswith("RUN ") and "xterm" in line]
    assert len(runs) == 1, runs
    return runs[0]


def test_both_packages_are_fetched_verified_with_exactly_their_members():
    run = step()
    assert "--mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py" in run
    assert "--mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock" in run
    assert run.split("target=/tmp/bp-build/third-party.lock", 1)[1].lstrip().startswith("set -eu;")
    lock = tomllib.loads(LOCK.read_text())
    calls = re.findall(r"python3 -I /tmp/bp-build/fetch_verified\.py /tmp/bp-build/third-party\.lock "
                       r"(\S+) \"\$TARGETARCH\" (\S+)((?: +--member \S+)*);", run)
    assert [c[0] for c in calls] == list(WANTED), calls
    for name, dest, members in calls:
        assert name in lock and set(lock[name]["files"]) == {"noarch"}, name
        assert dest == f"/tmp/xterm/{name}", dest
        assert re.findall(r"--member (\S+)", members) == list(WANTED[name]), name
    # No whole-archive extraction, no source map, no ES module build, no second copy of the page's
    # script from anywhere else.
    assert ".map" not in run and ".mjs" not in run and "package/src" not in run
    assert not re.search(r"\b(?:curl|wget|npm|npx|node)\b|https?://", run)


def test_the_files_land_in_the_static_folder_under_fixed_names_and_nothing_else():
    run = step()
    assert "S=/opt/bp/bphome/app/bphome/static/xterm;" in run
    assert 'mkdir "$S";' in run  # fails if the folder exists: the repo ships none (below)
    for name, members in WANTED.items():
        for member, target in members.items():
            if target:
                assert f'cp /tmp/xterm/{name}/{member} "$S/{target}";' in run, (name, member)
    assert run.count('"$S/') == 3 + run.count('[ -s "$S/'), "a fourth file is copied"
    # The folder holds exactly the three files, each non-empty, none writable by group or others,
    # and the build stops otherwise.
    assert '[ "$(ls -A "$S" | tr \'\\n\' \' \')" = "addon-fit.js xterm.css xterm.js " ]' in run
    assert 'chmod 0644 "$S"/*; chmod 0755 "$S";' in run
    assert run.count("exit 1") >= 3
    # The whole app folder, static files included, is what the runtime stage copies, as root's.
    _, runtime = stages()
    assert "COPY --from=builder /opt/bp/bphome /opt/bp/bphome" in runtime
    assert "fetch_verified" not in runtime


def test_each_package_ships_its_mit_licence():
    """The licence of each package goes where the fonts' licences go, /usr/share/licenses/<name>/,
    after the build has read that it is the MIT text."""
    run = step()
    assert 'for pkg in xterm xterm-addon-fit; do' in run
    assert "grep -q '^Permission is hereby granted, free of charge, to any person obtaining a copy$' " \
           '"/tmp/xterm/$pkg/package/LICENSE"' in run
    assert 'cp "/tmp/xterm/$pkg/package/LICENSE" "/fonts/licenses/$pkg/LICENSE";' in run
    _, runtime = stages()
    assert "COPY --from=builder /fonts/licenses/ /usr/share/licenses/" in runtime
    lock = tomllib.loads(LOCK.read_text())
    assert {lock[name]["license"] for name in WANTED} == {"MIT"}


def test_the_repository_holds_no_copy_of_the_third_party_files():
    """They come from the pinned tarballs at build time and from nowhere else: no xterm file is
    committed under home/ (a committed copy would be an unpinned second source, and the build's
    mkdir would fail on it)."""
    assert not (STATIC / "xterm").exists()
    found = [p for p in (REPO_ROOT / "home").rglob("*") if re.search(r"xterm|addon-fit", p.name, re.I)]
    assert found == [], found


def test_the_home_app_serves_them_at_the_reported_paths(tmp_path):
    """The gate lets a regular file under static/xterm/ through and the static mount serves the
    folder: the same rules as /static/fonts/ (no listing, no link, no dot segment)."""
    from bphome import gate
    folder = tmp_path / "static"
    (folder / "xterm").mkdir(parents=True)
    for path in SERVED:
        (folder / path.removeprefix("/static/")).write_text("x")
    for path in SERVED:
        assert gate.static_file(folder, path), path
    for path in ("/static/xterm", "/static/xterm/", "/static/xterm/xterm.js.map",
                 "/static/xterm/../xterm/xterm.js", "/static/xterm/xterm.mjs"):
        assert not gate.static_file(folder, path), path
    (folder / "xterm" / "link.js").symlink_to(folder / "xterm" / "xterm.js")
    assert not gate.static_file(folder, "/static/xterm/link.js")
    import mimetypes
    assert mimetypes.guess_type("xterm.js")[0] in ("text/javascript", "application/javascript")
    assert mimetypes.guess_type("xterm.css")[0] == "text/css"
