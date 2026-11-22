"""The Terminal page's third-party screen, pinned and built into the home app's image (Task 4.4,
"Terminal tools pinned" in docs/m4-test-rules.md), offline.

The browser never gets a page from the workspace container (the lane's design: bp controls every
byte that container sends). So the Terminal page's screen is the home app's own static files,
taken unmodified from npm registry tarballs the way the IBM Plex fonts are
(build/third-party.lock, build/fetch_verified.py):
- since the owner's ruling W2, ghostty-web 0.4.0, into /opt/bp/bphome/app/bphome/static/ghostty/,
  served as /static/ghostty/ghostty-web.js, /static/ghostty/ghostty-vt.wasm and
  /static/ghostty/__vite-browser-external-2447137e.js (the module the first imports);
- xterm.js 6.0.0 and its fit addon, the recorded fallback, still built into
  /opt/bp/bphome/app/bphome/static/xterm/ and served, unused by the page, as
  /static/xterm/xterm.js   /static/xterm/xterm.css   /static/xterm/addon-fit.js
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
# ghostty-web's members the build takes -> where each lands under static/ghostty/
GHOSTTY_WANTED = {"package/LICENSE": None, "package/dist/ghostty-web.js": "ghostty-web.js",
                  "package/dist/ghostty-vt.wasm": "ghostty-vt.wasm",
                  "package/dist/__vite-browser-external-2447137e.js":
                      "__vite-browser-external-2447137e.js"}
GHOSTTY_SERVED = ("/static/ghostty/ghostty-web.js", "/static/ghostty/ghostty-vt.wasm",
                  "/static/ghostty/__vite-browser-external-2447137e.js")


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


# --- ghostty-web, the screen since the owner's ruling W2 ------------------------------------


def ghostty_step() -> str:
    """The one RUN of the builder stage that fetches ghostty-web."""
    builder, _ = stages()
    runs = [line for line in builder.splitlines() if line.startswith("RUN ") and "ghostty" in line]
    assert len(runs) == 1, runs
    return runs[0]


def test_ghostty_web_is_pinned_cooled_from_the_registry():
    """0.4.0 exactly, coder's MIT build, published 2025-12-09 (the registry's time,
    03:11:18.721Z), one noarch tarball checked by its SHA-256."""
    import datetime as dt
    entry = tomllib.loads(LOCK.read_text())["ghostty-web"]
    assert (entry["version"], entry["license"], entry["rule"]) == ("0.4.0", "MIT", "cooled")
    assert entry["files"] == {"noarch": {
        "url": "https://registry.npmjs.org/ghostty-web/-/ghostty-web-0.4.0.tgz",
        "sha256": "90bf473b6c7f43ab5e52ee98d8295e04fb1c6b07b928e9795489df1e8cb8802e"}}
    assert entry["source"] == "https://www.npmjs.com/package/ghostty-web/v/0.4.0"
    published, pinned = (dt.date.fromisoformat(entry[k]) for k in ("published", "pinned"))
    assert published == dt.date(2025, 12, 9) and pinned - published >= dt.timedelta(days=15)


def test_ghostty_web_is_fetched_verified_with_exactly_its_members():
    run = ghostty_step()
    assert "--mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py" in run
    assert "--mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock" in run
    assert run.split("target=/tmp/bp-build/third-party.lock", 1)[1].lstrip().startswith("set -eu;")
    calls = re.findall(r"python3 -I /tmp/bp-build/fetch_verified\.py /tmp/bp-build/third-party\.lock "
                       r"(\S+) \"\$TARGETARCH\" (\S+)((?: +--member \S+)*);", run)
    assert [(c[0], c[1]) for c in calls] == [("ghostty-web", "/tmp/ghostty/ghostty-web")], calls
    assert re.findall(r"--member (\S+)", calls[0][2]) == list(GHOSTTY_WANTED)
    # Not the CommonJS build, the type declarations or the second copy of the WebAssembly at the
    # package's root; no source map, and nothing fetched any other way.
    assert ".cjs" not in run and ".d.ts" not in run and "package/ghostty-vt.wasm" not in run
    assert ".map" not in run and "xterm" not in run
    assert not re.search(r"\b(?:curl|wget|npm|npx|node|bun)\b|https?://", run)


def test_ghostty_web_lands_in_the_static_folder_under_fixed_names_and_nothing_else():
    run = ghostty_step()
    assert "S=/opt/bp/bphome/app/bphome/static/ghostty; D=/tmp/ghostty/ghostty-web/package;" in run
    assert 'mkdir "$S";' in run  # fails if the folder exists: the repo ships none (below)
    for member, target in GHOSTTY_WANTED.items():
        if target:
            source = member.removeprefix("package/")
            assert f'cp "$D/{source}" "$S/{target}";' in run, member
    assert run.count('cp "$D/dist/') == 3, "a fourth file is copied"
    assert '[ "$(ls -A "$S" | wc -l)" -eq 3 ]' in run
    assert 'chmod 0644 "$S"/*; chmod 0755 "$S";' in run
    # The WebAssembly is one: its magic number is read, and the build stops otherwise.
    assert 'read(4) == b"\\0asm"' in run and '"$S/ghostty-vt.wasm"' in run
    assert "for f in ghostty-web.js ghostty-vt.wasm __vite-browser-external-2447137e.js; do" in run
    assert run.count("exit 1") >= 3


def test_ghostty_web_ships_its_mit_licence():
    run = ghostty_step()
    assert "grep -q '^Permission is hereby granted, free of charge, to any person obtaining a copy$' " \
           '"$D/LICENSE"' in run
    assert 'cp "$D/LICENSE" /fonts/licenses/ghostty-web/LICENSE;' in run
    _, runtime = stages()
    assert "COPY --from=builder /fonts/licenses/ /usr/share/licenses/" in runtime


def test_the_repository_holds_no_copy_of_ghostty_web():
    assert not (STATIC / "ghostty").exists()
    found = [p for p in (REPO_ROOT / "home").rglob("*")
             if re.search(r"ghostty-(?:web|vt)|\.wasm$|__vite-browser-external", p.name, re.I)]
    assert found == [], found


def test_the_home_app_serves_ghostty_web_at_the_reported_paths(tmp_path):
    """The paths the page uses are the paths the build fills: terminal.js imports MODULE_PATH
    and loads WASM_PATH, ghostty-web.js imports the third file by its relative name, and the
    python-services step copies exactly those three names into static/ghostty/. The gate and
    static mount then serve them like /static/xterm/ (no listing, no dot segment, no link)."""
    from bphome import gate
    js = (STATIC / "terminal.js").read_text()
    module = re.search(r'^var MODULE_PATH = "([^"]+)";$', js, re.M)
    wasm = re.search(r'^var WASM_PATH = "([^"]+)";$', js, re.M)
    assert module and wasm, "terminal.js names no ghostty-web module or WebAssembly path"
    run = ghostty_step()
    folder = re.search(r"S=/opt/bp/bphome/app/bphome/static/([a-z]+);", run).group(1)
    copied = re.findall(r'cp "\$D/dist/[^"]+" "\$S/([^"]+)";', run)
    built = sorted(f"/static/{folder}/{name}" for name in copied)
    assert built == sorted(GHOSTTY_SERVED), built
    assert {module.group(1), wasm.group(1)} <= set(built), (module.group(1), wasm.group(1))
    # The module ghostty-web.js imports by its relative name lands beside it.
    stub = "/static/ghostty/__vite-browser-external-2447137e.js"
    assert stub in built and stub.rsplit("/", 1)[0] == module.group(1).rsplit("/", 1)[0]
    static = tmp_path / "static"
    (static / folder).mkdir(parents=True)
    for path in built:
        (static / path.removeprefix("/static/")).write_text("x")
    for path in built:
        assert gate.static_file(static, path), path
    for path in ("/static/ghostty", "/static/ghostty/", "/static/ghostty/../ghostty/ghostty-web.js",
                 "/static/ghostty/ghostty-web.umd.cjs", "/static/ghostty/index.d.ts"):
        assert not gate.static_file(static, path), path
    # Content types are the image's Python's (Starlette's StaticFiles uses mimetypes); this
    # host's are not checked here. A module needs a JavaScript type under nosniff, which
    # tests/container/test_browser.py exercises (the page must draw its screen).
