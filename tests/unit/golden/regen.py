#!/usr/bin/env python3
"""Regenerate the compose runtime goldens, only after a human has reviewed the diff.

Usage:
  python3 tests/unit/golden/regen.py                       print the diff, write nothing
  python3 tests/unit/golden/regen.py --i-reviewed-the-diff print the diff and write it

The goldens pin the whole resolved model, as `docker compose config --format json
--profile '*'` emits it (every profile, so a profiled service is pinned too; sorted
keys, "$" re-escaped as "$$" the way compose emits it):
  compose-commands.json       compose.yaml
  compose-commands.test.json  compose.yaml + compose.test.yaml
Per service: the full value of every key (build, healthcheck, ... included), plus
``keys``, the sorted key names. Stack level: name, networks, volumes, secrets and
configs, in full (absent ones as {}). The one rewrite: each build.context and
each build.additional_contexts value, absolute host paths in the model, are
pinned as their path relative to the repo root (for example "images/front",
"build"); a context outside the repo root is refused. Any
other host path left in the projection (repo root or $HOME, as given or resolved)
is refused too, so nothing machine-specific is ever pinned.

A golden change belongs in the same commit as the compose change that causes it,
and is reviewed with it (see tests/unit/test_compose_golden.py).

Exit codes: 0 goldens up to date or written; 1 a diff exists and the flag was not
given; 2 compose could not be read, the projection was refused, or the arguments
were invalid (flags are never abbreviated: --i is an error, not the review flag).
"""

from __future__ import annotations

import argparse
import copy
import difflib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
GOLDENS = {
    "compose-commands.json": ("compose.yaml",),
    "compose-commands.test.json": ("compose.yaml", "compose.test.yaml"),
}
STACK_PINNED = ("networks", "volumes", "secrets", "configs")
DEV_ENV = REPO_ROOT / "dev.env"


class ComposeError(Exception):
    """docker compose could not render the model, or it cannot be pinned (exit 2)."""


def compose_model(files: tuple[str, ...] | list[str], root: Path = REPO_ROOT) -> dict:
    """The resolved model, with BP_* and COMPOSE_* removed so defaults apply.

    compose.yaml has no default reference for own images; the goldens pin the
    development checkout, so the repo's dev.env is named here, explicitly.

    ``--profile '*'`` enables every profile: without it compose config leaves out
    any service that has ``profiles:``, and such a service would go unpinned.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BP_", "COMPOSE_"))}
    args = ["docker", "compose", "--env-file", str(DEV_ENV)]
    for f in files:
        args += ["-f", str(f)]
    args += ["--profile", "*"]
    proc = subprocess.run([*args, "config", "--format", "json"], cwd=root, env=env,
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise ComposeError(proc.stderr.strip())
    return json.loads(proc.stdout)


def relative_context(name: str, context: str, root: Path) -> str:
    """A build context as its posix path relative to the repo root.

    compose config emits the context as an absolute host path; pinning it as is
    would tie the golden to one checkout. A context outside the root (a remote URL,
    a sibling folder, a ".." escape) is refused, so it is never pinned.
    """
    base = root.resolve()
    path = Path(context)
    if not path.is_absolute():
        raise ComposeError(f"service {name!r}: build context {context!r} is not a path "
                           f"inside the repo root; refusing to pin it")
    try:
        return path.resolve().relative_to(base).as_posix()
    except ValueError:
        raise ComposeError(f"service {name!r}: build context {context!r} is outside the "
                           f"repo root {base}; refusing to pin it") from None


def project(model: dict, root: Path = REPO_ROOT) -> dict:
    """The pinned runtime of every service and the stack-level resources.

    Every service key is pinned with its full value as compose config emits it
    (build and healthcheck in full too: nothing is allow-listed, so a new key or a
    new sub-key changes the golden). ``keys`` lists the key names as well. The only
    rewrites are build.context and each build.additional_contexts path, made
    relative to ``root`` (a value outside it is refused). At stack level the name
    and the full networks, volumes, secrets and configs are pinned ({} if absent).
    """
    services = {}
    for name, spec in sorted((model.get("services") or {}).items()):
        entry = copy.deepcopy(spec)
        build = entry.get("build")
        if isinstance(build, dict) and "context" in build:
            build["context"] = relative_context(name, build["context"], root)
        if isinstance(build, dict) and isinstance(build.get("additional_contexts"), dict):
            build["additional_contexts"] = {
                key: relative_context(f"{name} (additional context {key})", value, root)
                for key, value in build["additional_contexts"].items()}
        entry["keys"] = sorted(spec)
        services[name] = entry
    stack = {key: copy.deepcopy(model.get(key) or {}) for key in STACK_PINNED}
    return {"name": model.get("name"), "services": services, **stack}


def host_paths(root: Path = REPO_ROOT) -> list[str]:
    """The machine-specific prefixes a golden must never contain."""
    paths = {str(root), str(root.resolve()), str(Path.home()), str(Path.home().resolve())}
    return sorted(p for p in paths if p not in ("", "/"))


def render(data: object) -> str:
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


def expected(files: tuple[str, ...], root: Path = REPO_ROOT) -> str:
    text = render(project(compose_model(files, root), root))
    found = [p for p in host_paths(root) if p in text]
    if found:
        raise ComposeError(f"the projection contains a host path ({', '.join(found)}); "
                           f"refusing to pin it")
    return text


def main(argv: list[str] | None = None) -> int:
    # allow_abbrev=False: argparse would otherwise accept --i (or any other prefix)
    # as --i-reviewed-the-diff and write the goldens.
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    parser.add_argument("--i-reviewed-the-diff", action="store_true",
                        help="write the goldens after printing the diff")
    args = parser.parse_args(argv)
    try:
        wanted = {name: expected(files) for name, files in GOLDENS.items()}
    except ComposeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    changed = False
    for name, text in wanted.items():
        path = HERE / name
        old = path.read_text() if path.exists() else ""
        if old == text:
            print(f"{name}: up to date")
            continue
        changed = True
        sys.stdout.writelines(difflib.unified_diff(
            old.splitlines(keepends=True), text.splitlines(keepends=True),
            fromfile=f"a/tests/unit/golden/{name}", tofile=f"b/tests/unit/golden/{name}"))
    if not changed:
        return 0
    if not args.i_reviewed_the_diff:
        print("refusing to write: review the diff above, then rerun with --i-reviewed-the-diff",
              file=sys.stderr)
        return 1
    for name, text in wanted.items():
        (HERE / name).write_text(text)
        print(f"wrote tests/unit/golden/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
