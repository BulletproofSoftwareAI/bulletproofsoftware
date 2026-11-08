#!/usr/bin/env python3
"""Regenerate the compose runtime goldens, only after a human has reviewed the diff.

Usage:
  python3 tests/unit/golden/regen.py                       print the diff, write nothing
  python3 tests/unit/golden/regen.py --i-reviewed-the-diff print the diff and write it

The goldens pin, per service, exactly what each container runs and how it is
confined, as `docker compose config --format json` resolves it (sorted keys, "$"
re-escaped as "$$" the way compose emits it):
  compose-commands.json       compose.yaml
  compose-commands.test.json  compose.yaml + compose.test.yaml

A golden change belongs in the same commit as the compose change that causes it,
and is reviewed with it (see tests/unit/test_compose_golden.py).

Exit codes: 0 goldens up to date or written; 1 a diff exists and the flag was not
given; 2 compose could not be read.
"""

from __future__ import annotations

import argparse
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
PINNED = ("entrypoint", "command", "user", "group_add", "cap_drop", "security_opt",
          "read_only", "networks", "ports", "volumes", "tmpfs", "environment", "image",
          "depends_on", "restart", "network_mode", "pull_policy", "container_name")
HEALTH_PINNED = ("test", "interval", "timeout", "retries", "start_period", "disable")


class ComposeError(Exception):
    """docker compose could not render the model (exit 2)."""


def compose_model(files: tuple[str, ...] | list[str], root: Path = REPO_ROOT) -> dict:
    """The resolved model, with BP_* and COMPOSE_* removed so defaults apply."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BP_", "COMPOSE_"))}
    args = ["docker", "compose"]
    for f in files:
        args += ["-f", str(f)]
    proc = subprocess.run([*args, "config", "--format", "json"], cwd=root, env=env,
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise ComposeError(proc.stderr.strip())
    return json.loads(proc.stdout)


def project(model: dict) -> dict:
    """The pinned runtime of every service.

    Besides the pinned fields, ``keys`` lists every key the service sets, so a new
    key (privileged, cap_add, pid, ...) changes the golden too. Build contexts are
    left out: they are absolute host paths.
    """
    out = {}
    for name, spec in sorted(model.get("services", {}).items()):
        entry = {key: spec.get(key) for key in PINNED}
        hc = spec.get("healthcheck")
        entry["healthcheck"] = None if hc is None else {k: hc.get(k) for k in HEALTH_PINNED}
        entry["keys"] = sorted(spec)
        out[name] = entry
    return {"name": model.get("name"), "services": out,
            "volumes": sorted(model.get("volumes") or {}),
            "networks": {k: {"internal": bool((v or {}).get("internal"))}
                         for k, v in sorted((model.get("networks") or {}).items())}}


def render(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


def expected(files: tuple[str, ...], root: Path = REPO_ROOT) -> str:
    text = render(project(compose_model(files, root)))
    if str(root) in text or str(Path.home()) in text:
        raise ComposeError("the projection contains a host path; refusing to pin it")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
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
