#!/usr/bin/env python3
"""Stage one component's source for an image build, at its locked commit.

Usage:
  stage_component.py NAME [--lock FILE] [--out DIR]

Fetches NAME with fetch_components.py (which refuses unless the checkout is
exactly the components.lock commit), then exports only the paths listed in
build/components/NAME.files into DIR/NAME (default .build/components/NAME,
which is git-ignored), plus a file COMMIT holding the fetched commit. The image
build mounts DIR as the named context "bpcomponents" and its
build/components/NAME.sh refuses a COMMIT that differs from the commit pinned in
the Dockerfile (tests/build/test_event_router_build.py ties that pin to the lock).

A file list may also name what it leaves out on purpose, one path per line after a "!".
Once it has such a line, every file of the checkout must be listed or left out by name:
a new file that is neither stops the build (the plugins' lists do this). A new file in a
directory left out as a whole still passes. A path cannot be both, and a "!" line that names
nothing in the checkout stops the build too.

The export replaces DIR/NAME only after the fetch and copy succeed, so a failed
or refused fetch never leaves a half-staged tree.

Environment: as fetch_components.py (BP_COMPONENT_BASE, BP_GIT_TOKEN,
BP_FETCH_RETRIES). Exit codes: 0 staged; 1 the fetch was refused or failed;
2 usage, lock or file-list error.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fetch_components as fc  # noqa: E402


def _read_lines(path: Path, left_out: bool) -> list[str]:
    if not path.is_file():
        raise fc.LockError(f"file list {path} is missing")
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("!") != left_out:
            continue
        line = line.removeprefix("!")
        parts = Path(line).parts
        if not parts or line.startswith("/") or ".." in parts or line == ".git" or parts[0] == ".git":
            raise fc.LockError(f"{path}: unsafe path {line!r}")
        out.append(line)
    return out


def read_file_list(path: Path) -> list[str]:
    out = _read_lines(path, left_out=False)
    if not out:
        raise fc.LockError(f"{path} lists no paths")
    return out


def read_left_out(path: Path) -> list[str]:
    """The paths the list leaves out on purpose ("!path"); empty when it names none."""
    return _read_lines(path, left_out=True)


def refuse_unaccounted(src: Path, paths: list[str], left_out: list[str]) -> None:
    """Refuses a checkout with a file that is neither exported nor left out by name, a path
    that is both, and a left-out path that is not there."""
    listed = [Path(p).parts for p in paths]
    out = [Path(p).parts for p in left_out]
    both = ["/".join(o) for o in out if any(o[:len(k)] == k or k[:len(o)] == o for k in listed)]
    if both:
        raise fc.LockError("the file list both exports and leaves out: " + ", ".join(sorted(both)))
    gone = [p for p in left_out if not os.path.lexists(src / p)]
    if gone:
        raise fc.LockError("the file list leaves out what the checkout does not have: " + ", ".join(sorted(gone)))
    known = listed + out
    new = []
    for root, dirs, files in os.walk(src, followlinks=False):
        here = Path(root).relative_to(src)
        if here == Path("."):
            dirs[:] = [d for d in dirs if d != ".git"]
        links = [d for d in dirs if (Path(root) / d).is_symlink()]
        for name in files + links:
            parts = (here / name).parts
            if not any(parts[:len(k)] == k for k in known):
                new.append("/".join(parts))
    if new:
        raise fc.ResolveError("the file list neither exports nor leaves out: " + ", ".join(sorted(new)))


def export(src: Path, dest: Path, paths: list[str], commit: str) -> None:
    for rel in paths:
        s = src / rel
        # Every link is refused BEFORE anything is copied: copytree(symlinks=False)
        # follows links, so a link in the checkout would otherwise put the file it
        # points at (possibly one of the build host's own) into the staged tree.
        parents = [src.joinpath(*Path(rel).parts[:i]) for i in range(1, len(Path(rel).parts))]
        if any(p.is_symlink() for p in parents) or s.is_symlink() or not s.exists():
            raise fc.ResolveError(f"{rel} is missing from the checkout or is a symbolic link")
        d = dest / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        if s.is_dir():
            for root, dirs, files in os.walk(s, followlinks=False):
                for name in dirs + files:
                    p = Path(root) / name
                    if p.is_symlink():
                        raise fc.ResolveError(f"{rel} contains a symbolic link: {p.relative_to(src)}")
            shutil.copytree(s, d, symlinks=False)
        else:
            shutil.copy2(s, d)
    (dest / "COMMIT").write_text(commit + "\n", encoding="utf-8")


def stage(name: str, lock: Path, out: Path, base: str, env: dict[str, str]) -> Path:
    comps = fc.load_lock(lock, lock.resolve().parent)
    if name not in comps:
        raise fc.LockError(f"unknown component {name!r}")
    comp = comps[name]
    listing = HERE / "components" / f"{name}.files"
    paths, left_out = read_file_list(listing), read_left_out(listing)
    out.mkdir(parents=True, exist_ok=True)
    final = out / name
    with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=out) as tmp:
        checkout = Path(tmp) / "checkout"
        fc.fetch_component(comp, base, checkout, env)
        if left_out:
            refuse_unaccounted(checkout, paths, left_out)
        staged = Path(tmp) / "staged"
        staged.mkdir()
        export(checkout, staged, paths, comp.commit)
        old = Path(tmp) / "old"
        if final.exists():
            final.rename(old)
        staged.rename(final)
    return final


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("name")
    ap.add_argument("--lock", type=Path, default=HERE.parent / "components.lock")
    ap.add_argument("--out", type=Path, default=HERE.parent / ".build" / "components")
    args = ap.parse_args(argv)
    try:
        base = fc._base_from_env()
        env = fc.git_env(dict(os.environ), os.environ.get("BP_GIT_TOKEN") or None)
        final = stage(args.name, args.lock, args.out, base, env)
    except fc.LockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except fc.ResolveError as exc:
        print(f"refused {args.name}: {exc}", file=sys.stderr)
        return 1
    print(f"staged {args.name} at {(final / 'COMMIT').read_text().strip()} into {final}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
