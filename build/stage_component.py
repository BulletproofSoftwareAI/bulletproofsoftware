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


def read_file_list(path: Path) -> list[str]:
    if not path.is_file():
        raise fc.LockError(f"file list {path} is missing")
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = Path(line).parts
        if line.startswith("/") or ".." in parts or line in (".", ".git") or parts[0] == ".git":
            raise fc.LockError(f"{path}: unsafe path {line!r}")
        out.append(line)
    if not out:
        raise fc.LockError(f"{path} lists no paths")
    return out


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
    paths = read_file_list(HERE / "components" / f"{name}.files")
    out.mkdir(parents=True, exist_ok=True)
    final = out / name
    with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=out) as tmp:
        checkout = Path(tmp) / "checkout"
        fc.fetch_component(comp, base, checkout, env)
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
