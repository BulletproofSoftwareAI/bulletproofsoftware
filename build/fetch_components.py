#!/usr/bin/env python3
"""Verify or fetch the components pinned in components.lock.

Usage:
  fetch_components.py --verify-only [--lock FILE]
      Check that every lock entry still resolves on its remote:
      - a ``tag`` entry: the remote's peeled ``refs/tags/<tag>^{}`` (or the tag
        itself when it is lightweight) must equal ``commit``;
      - a ``branch`` entry: ``commit`` must be in the remote branch's history.
      Prints "all N commits resolve" and exits 0, or lists each failure and exits 1.

  fetch_components.py NAME --dest DIR [--lock FILE]
      Fetch one component into DIR (absent or empty) and check out exactly the
      locked commit. Refuses, and removes DIR, if the remote does not match the lock.

Both read the whole lock first: a [tools.*] table (Claude Code, Task 4.1) is checked by
build/check_tools_lock.py, and a lock it refuses is a lock error.

Environment:
  BP_COMPONENT_BASE  remote base, default https://github.com. The remote for
                     repo "Org/name" is "<base>/Org/name.git". Tests point this
                     at a directory of local bare repos.
  BP_GIT_TOKEN       optional read-only GitHub token. It is passed to git through
                     GIT_CONFIG_* environment variables, never on the command line.
  BP_FETCH_RETRIES   attempts per git network call (default 3; the network may be slow).

Exit codes: 0 ok, 1 a commit does not resolve or a fetch was refused, 2 bad lock or usage.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_tools_lock  # noqa: E402

ORG = "BulletproofSoftwareAI"
DEFAULT_BASE = "https://github.com"
CONTAINERS = frozenset(
    {"front", "workspace", "python-services", "node-services", "browser", "init"}
)
ALLOWED_KEYS = frozenset({"repo", "tag", "branch", "commit", "containers", "build"})

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
REPO_RE = re.compile(rf"^{ORG}/[A-Za-z0-9][A-Za-z0-9._-]*$")
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+/-]*$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
BUILD_RE = re.compile(r"^build/components/[a-z0-9][a-z0-9._-]*\.sh$")
GIT_TIMEOUT_S = 180


class LockError(Exception):
    """The lock file or the command line is invalid (exit 2)."""


class ResolveError(Exception):
    """A remote does not match the lock (exit 1)."""


@dataclass(frozen=True)
class Component:
    name: str
    repo: str
    commit: str
    containers: tuple[str, ...]
    tag: str | None = None
    branch: str | None = None
    build: str | None = None

    @property
    def ref(self) -> str:
        return f"refs/tags/{self.tag}" if self.tag else f"refs/heads/{self.branch}"

    @property
    def label(self) -> str:
        return f"tag {self.tag}" if self.tag else f"branch {self.branch}"


# --- lock parsing ----------------------------------------------------------


def _check_ref(name: str, key: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise LockError(f"{name}: {key} must be a non-empty string")
    if not REF_RE.match(value) or ".." in value or value.endswith((".lock", "/")):
        raise LockError(f"{name}: {key} has unsafe characters: {value!r}")
    return value


def _parse_component(name: str, raw: object, root: Path) -> Component:
    if not NAME_RE.match(name):
        raise LockError(f"invalid component name {name!r}")
    if not isinstance(raw, dict):
        raise LockError(f"{name}: must be a table")
    for key in raw:
        if key not in ALLOWED_KEYS:
            raise LockError(f"{name}: unknown key {key!r}")
    for key in ("repo", "commit", "containers"):
        if key not in raw:
            raise LockError(f"{name}: missing key {key!r}")

    repo = raw["repo"]
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        raise LockError(f"{name}: repo must be '{ORG}/<repo>', got {repo!r}")

    commit = raw["commit"]
    if not isinstance(commit, str) or not COMMIT_RE.match(commit):
        raise LockError(f"{name}: commit must be 40 lowercase hex characters")

    if ("tag" in raw) == ("branch" in raw):
        raise LockError(f"{name}: exactly one of 'tag' or 'branch' is required")
    tag = _check_ref(name, "tag", raw["tag"]) if "tag" in raw else None
    branch = _check_ref(name, "branch", raw["branch"]) if "branch" in raw else None

    containers = raw["containers"]
    if not isinstance(containers, list) or not containers:
        raise LockError(f"{name}: containers must be a non-empty list")
    for c in containers:
        if c not in CONTAINERS:
            raise LockError(f"{name}: unknown container {c!r} (allowed: {sorted(CONTAINERS)})")
    if len(set(containers)) != len(containers):
        raise LockError(f"{name}: containers has duplicates")

    build = raw.get("build")
    if build is not None:
        if not isinstance(build, str) or not BUILD_RE.match(build):
            raise LockError(f"{name}: build must be a path under build/components/ ending in .sh")
        if not (root / build).is_file():
            raise LockError(f"{name}: build script {build} does not exist")

    return Component(
        name=name, repo=repo, commit=commit, containers=tuple(containers),
        tag=tag, branch=branch, build=build,
    )


def load_lock(path: Path, root: Path | None = None) -> dict[str, Component]:
    """Parse and validate the lock. ``root`` is where ``build`` paths are resolved."""
    root = root if root is not None else path.parent
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LockError(f"cannot read {path}: file not found") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise LockError(f"cannot parse {path}: {exc}") from None
    unknown_top = set(data) - {"components", "tools"}
    if unknown_top:
        raise LockError(f"unknown top-level table(s): {sorted(unknown_top)}")
    comps = data.get("components")
    if not isinstance(comps, dict) or not comps:
        raise LockError(f"{path}: no [components.*] tables")
    parsed = {name: _parse_component(name, raw, root) for name, raw in comps.items()}
    if "tools" in data:
        # Third-party tools (Task 4.1): pinned version, checksums, cooldown and the release
        # manifest committed beside the lock, by build/check_tools_lock.py.
        try:
            check_tools_lock.check_tools(data["tools"], root,
                                         dt.datetime.now(dt.timezone.utc).date())
        except check_tools_lock.LockError as exc:
            raise LockError(str(exc)) from None
    return parsed


# --- git plumbing ----------------------------------------------------------


def git_env(base_env: dict[str, str], token: str | None) -> dict[str, str]:
    """Environment for git: no prompts, https/file only, token via GIT_CONFIG_*."""
    env = dict(base_env)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ALLOW_PROTOCOL"] = "https:file"
    if token:
        n = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env[f"GIT_CONFIG_KEY_{n}"] = "http.https://github.com/.extraheader"
        env[f"GIT_CONFIG_VALUE_{n}"] = f"Authorization: Basic {basic}"
        env["GIT_CONFIG_COUNT"] = str(n + 1)
    return env


def ls_remote_argv(url: str, refs: list[str]) -> list[str]:
    return ["git", "ls-remote", url, *refs]


def remote_url(base: str, repo: str) -> str:
    return f"{base.rstrip('/')}/{repo}.git"


def _retries() -> int:
    try:
        return max(1, int(os.environ.get("BP_FETCH_RETRIES", "3")))
    except ValueError:
        raise LockError("BP_FETCH_RETRIES must be an integer") from None


def _run_git(argv: list[str], env: dict[str, str], cwd: Path | None = None,
             network: bool = False) -> subprocess.CompletedProcess[str]:
    attempts = _retries() if network else 1
    last: subprocess.CompletedProcess[str] | None = None
    for attempt in range(attempts):
        try:
            last = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True,
                                  timeout=GIT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            last = subprocess.CompletedProcess(argv, 124, "", f"timed out after {GIT_TIMEOUT_S}s")
        if last.returncode == 0:
            return last
        if attempt + 1 < attempts:
            time.sleep(2 * (attempt + 1))
    assert last is not None
    return last


def _git_err(proc: subprocess.CompletedProcess[str]) -> str:
    lines = [ln for ln in (proc.stderr or "").strip().splitlines() if ln.strip()]
    return lines[-1] if lines else f"git exited {proc.returncode}"


def resolve_tag(url: str, tag: str, env: dict[str, str]) -> str:
    """Return the commit a remote tag points to (peeled for annotated tags)."""
    ref = f"refs/tags/{tag}"
    proc = _run_git(ls_remote_argv(url, [ref, f"{ref}^{{}}"]), env, network=True)
    if proc.returncode != 0:
        raise ResolveError(f"cannot reach remote: {_git_err(proc)}")
    found: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        sha, _, name = line.partition("\t")
        found[name.strip()] = sha.strip()
    if f"{ref}^{{}}" in found:
        return found[f"{ref}^{{}}"]
    if ref in found:
        return found[ref]
    raise ResolveError(f"tag {tag} not found on the remote")


def _fetch_branch_history(url: str, branch: str, gitdir: Path, env: dict[str, str]) -> None:
    proc = _run_git(["git", "init", "-q", "--bare", "--template=", str(gitdir)], env)
    if proc.returncode != 0:
        raise ResolveError(f"git init failed: {_git_err(proc)}")
    proc = _run_git(
        ["git", "--git-dir", str(gitdir), "fetch", "-q", "--no-tags", "--filter=blob:none",
         url, f"+refs/heads/{branch}:refs/remotes/origin/{branch}"],
        env, network=True,
    )
    if proc.returncode != 0:
        raise ResolveError(f"cannot fetch branch {branch}: {_git_err(proc)}")


def check_branch_contains(url: str, branch: str, commit: str, env: dict[str, str]) -> None:
    """Raise ResolveError unless ``commit`` is in the remote branch's history."""
    with tempfile.TemporaryDirectory(prefix="bp-lock-") as tmp:
        gitdir = Path(tmp) / "repo.git"
        _fetch_branch_history(url, branch, gitdir, env)
        proc = _run_git(
            ["git", "--git-dir", str(gitdir), "merge-base", "--is-ancestor", commit,
             f"refs/remotes/origin/{branch}"],
            env,
        )
        if proc.returncode != 0:
            raise ResolveError(f"commit {commit[:12]} is not in the history of branch {branch}")


def verify_component(comp: Component, base: str, env: dict[str, str]) -> None:
    url = remote_url(base, comp.repo)
    if comp.tag:
        actual = resolve_tag(url, comp.tag, env)
        if actual != comp.commit:
            raise ResolveError(
                f"tag {comp.tag} points to {actual[:12]}, lock says {comp.commit[:12]}"
            )
    else:
        assert comp.branch is not None
        check_branch_contains(url, comp.branch, comp.commit, env)


def fetch_component(comp: Component, base: str, dest: Path, env: dict[str, str]) -> None:
    """Check out exactly ``comp.commit`` into ``dest``; remove ``dest`` on refusal."""
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise LockError(f"destination {dest} is not empty")
    created = not dest.exists()
    url = remote_url(base, comp.repo)
    try:
        verify_component(comp, base, env)
        dest.mkdir(parents=True, exist_ok=True)
        steps = [
            ["git", "init", "-q", "--template=", str(dest)],
            ["git", "-C", str(dest), "fetch", "-q", "--no-tags", "--depth", "1", url,
             f"+{comp.ref}:refs/bp/locked" if comp.tag else comp.commit],
        ]
        for argv in steps:
            proc = _run_git(argv, env, network="fetch" in argv)
            if proc.returncode != 0:
                raise ResolveError(f"{' '.join(argv[3:5])} failed: {_git_err(proc)}")
        target = "refs/bp/locked^{commit}" if comp.tag else "FETCH_HEAD^{commit}"
        proc = _run_git(["git", "-C", str(dest), "rev-parse", target], env)
        got = proc.stdout.strip()
        if proc.returncode != 0 or got != comp.commit:
            raise ResolveError(f"fetched {got[:12] or 'nothing'}, lock says {comp.commit[:12]}")
        proc = _run_git(["git", "-C", str(dest), "-c", "advice.detachedHead=false",
                         "checkout", "-q", "--detach", comp.commit], env)
        if proc.returncode != 0:
            raise ResolveError(f"checkout failed: {_git_err(proc)}")
        head = _run_git(["git", "-C", str(dest), "rev-parse", "HEAD"], env).stdout.strip()
        if head != comp.commit:
            raise ResolveError(f"HEAD is {head[:12]}, lock says {comp.commit[:12]}")
    except BaseException:
        if created:
            shutil.rmtree(dest, ignore_errors=True)
        else:
            for child in dest.iterdir():
                shutil.rmtree(child) if child.is_dir() else child.unlink()
        raise


# --- CLI -------------------------------------------------------------------


def _base_from_env() -> str:
    base = os.environ.get("BP_COMPONENT_BASE", DEFAULT_BASE)
    if not base or base.startswith("-"):
        raise LockError(f"BP_COMPONENT_BASE must be a URL or directory, got {base!r}")
    return base


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("name", nargs="?", help="component to fetch")
    parser.add_argument("--verify-only", action="store_true",
                        help="check every lock entry against its remote")
    parser.add_argument("--dest", type=Path, help="fetch destination (absent or empty)")
    parser.add_argument("--lock", type=Path, default=None,
                        help="lock file (default: ./components.lock)")
    args = parser.parse_args(argv)

    try:
        if args.verify_only == bool(args.name):
            raise LockError("give either --verify-only or a component NAME with --dest")
        if args.name and args.dest is None:
            raise LockError("fetch needs --dest DIR")
        lock_path = args.lock or Path.cwd() / "components.lock"
        root = Path.cwd() if args.lock is None else lock_path.resolve().parent
        comps = load_lock(lock_path, root)
        base = _base_from_env()
        env = git_env(dict(os.environ), os.environ.get("BP_GIT_TOKEN") or None)

        if args.verify_only:
            failures = 0
            for comp in comps.values():
                try:
                    verify_component(comp, base, env)
                    print(f"ok   {comp.name}: {comp.label} -> {comp.commit[:12]}")
                except ResolveError as exc:
                    failures += 1
                    print(f"FAIL {comp.name}: {comp.label}: {exc}")
            total = len(comps)
            if failures:
                print(f"{failures} of {total} commits do not resolve")
                return 1
            print(f"all {total} commits resolve")
            return 0

        if args.name not in comps:
            raise LockError(f"unknown component {args.name!r}")
        comp = comps[args.name]
        try:
            fetch_component(comp, base, args.dest, env)
        except ResolveError as exc:
            print(f"refused {comp.name}: {exc}; the remote does not match the lock",
                  file=sys.stderr)
            return 1
        print(f"fetched {comp.name} at {comp.commit} into {args.dest}")
        return 0
    except LockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
