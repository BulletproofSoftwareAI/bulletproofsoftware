"""Tests for build/fetch_components.py.

Every test runs offline against local bare git repos laid out like
``<base>/BulletproofSoftwareAI/<repo>.git`` and selected with BP_COMPONENT_BASE.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "build" / "fetch_components.py"
ORG = "BulletproofSoftwareAI"

sys.path.insert(0, str(REPO_ROOT / "build"))
import fetch_components as fc  # noqa: E402


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="test",
        GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_NAME="test",
        GIT_COMMITTER_EMAIL="test@example.invalid",
    )
    return env


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_git_env(), check=True, capture_output=True, text=True
    ).stdout.strip()


class Remote:
    """A local bare repo plus a work tree used to create commits and tags."""

    def __init__(self, base: Path, name: str, work_root: Path):
        self.bare = base / ORG / f"{name}.git"
        self.bare.parent.mkdir(parents=True, exist_ok=True)
        git("init", "-q", "--bare", "-b", "main", str(self.bare))
        self.work = work_root / name
        git("init", "-q", "-b", "main", str(self.work))
        git("remote", "add", "origin", str(self.bare), cwd=self.work)

    def commit(self, msg: str) -> str:
        (self.work / "f.txt").write_text(msg)
        git("add", "f.txt", cwd=self.work)
        git("commit", "-q", "-m", msg, cwd=self.work)
        git("push", "-q", "origin", "main", cwd=self.work)
        return git("rev-parse", "HEAD", cwd=self.work)

    def tag(self, name: str, annotated: bool = True) -> None:
        if annotated:
            git("tag", "-a", name, "-m", name, cwd=self.work)
        else:
            git("tag", name, cwd=self.work)
        git("push", "-q", "origin", f"refs/tags/{name}", cwd=self.work)

    def tag_object(self, name: str) -> str:
        return git("rev-parse", f"refs/tags/{name}", cwd=self.work)


@pytest.fixture
def remotes(tmp_path: Path):
    base = tmp_path / "remotes"
    work = tmp_path / "work"
    base.mkdir()
    work.mkdir()

    def make(name: str) -> Remote:
        return Remote(base, name, work)

    make.base = base  # type: ignore[attr-defined]
    return make


def write_lock(path: Path, body: str) -> Path:
    path.write_text(textwrap.dedent(body))
    return path


def run(args: list[str], base: Path, cwd: Path, extra_env: dict[str, str] | None = None):
    env = _git_env()
    env["BP_COMPONENT_BASE"] = str(base)
    env["BP_FETCH_RETRIES"] = "1"
    env.pop("BP_GIT_TOKEN", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=cwd, env=env, capture_output=True, text=True
    )


def two_component_setup(remotes, tmp_path: Path):
    a = remotes("bulletproof-alpha")
    a_tag_commit = a.commit("a1")
    a.tag("v1.0.0", annotated=True)
    a.commit("a2 after release")  # main is ahead of the tag
    b = remotes("bulletproof-beta")
    b_tag_commit = b.commit("b1")
    b.tag("beta--v0.1.0", annotated=False)
    lock = write_lock(
        tmp_path / "components.lock",
        f"""
        [components.alpha]
        repo = "{ORG}/bulletproof-alpha"
        tag = "v1.0.0"
        commit = "{a_tag_commit}"
        containers = ["python-services"]

        [components.beta]
        repo = "{ORG}/bulletproof-beta"
        tag = "beta--v0.1.0"
        commit = "{b_tag_commit}"
        containers = ["workspace"]
        """,
    )
    return a, b, a_tag_commit, b_tag_commit, lock


# --- verify-only -----------------------------------------------------------


def test_verify_only_all_commits_resolve(remotes, tmp_path):
    *_, lock = two_component_setup(remotes, tmp_path)
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all 2 commits resolve" in r.stdout


def test_verify_only_uses_repo_lock_by_default(remotes, tmp_path):
    *_, lock = two_component_setup(remotes, tmp_path)
    # Run from a directory whose components.lock is the default.
    r = run(["--verify-only"], remotes.base, lock.parent)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all 2 commits resolve" in r.stdout


def test_verify_only_detects_tampered_commit(remotes, tmp_path):
    _, _, a_commit, _, lock = two_component_setup(remotes, tmp_path)
    tampered = ("0" if a_commit[0] != "0" else "1") + a_commit[1:]
    lock.write_text(lock.read_text().replace(a_commit, tampered))
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 1
    assert "FAIL alpha" in r.stdout
    assert "1 of 2 commits do not resolve" in r.stdout


def test_verify_only_rejects_annotated_tag_object_sha(remotes, tmp_path):
    a, _, _, _, lock = two_component_setup(remotes, tmp_path)
    obj = a.tag_object("v1.0.0")
    text = lock.read_text()
    a_commit = git("rev-parse", "v1.0.0^{commit}", cwd=a.work)
    lock.write_text(text.replace(a_commit, obj))
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 1
    assert "FAIL alpha" in r.stdout


def test_verify_only_detects_missing_tag(remotes, tmp_path):
    *_, lock = two_component_setup(remotes, tmp_path)
    lock.write_text(lock.read_text().replace('tag = "v1.0.0"', 'tag = "v9.9.9"'))
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 1
    assert "FAIL alpha" in r.stdout and "v9.9.9" in r.stdout


def test_verify_only_detects_missing_repo(remotes, tmp_path):
    *_, lock = two_component_setup(remotes, tmp_path)
    lock.write_text(lock.read_text().replace("bulletproof-beta", "bulletproof-gone"))
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 1
    assert "FAIL beta" in r.stdout


def test_branch_entry_reachable_commit_resolves(remotes, tmp_path):
    m = remotes("bulletproof-market")
    old = m.commit("m1")
    m.commit("m2")  # main moved on; the locked commit is still in its history
    lock = write_lock(
        tmp_path / "components.lock",
        f"""
        [components.market]
        repo = "{ORG}/bulletproof-market"
        branch = "main"
        commit = "{old}"
        containers = ["workspace"]
        """,
    )
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all 1 commits resolve" in r.stdout


def test_branch_entry_unreachable_commit_fails(remotes, tmp_path):
    m = remotes("bulletproof-market")
    m.commit("m1")
    other = remotes("bulletproof-other")
    foreign = other.commit("not in market")
    lock = write_lock(
        tmp_path / "components.lock",
        f"""
        [components.market]
        repo = "{ORG}/bulletproof-market"
        branch = "main"
        commit = "{foreign}"
        containers = ["workspace"]
        """,
    )
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 1
    assert "FAIL market" in r.stdout


# --- lock validation (exit 2) ---------------------------------------------

GOOD = "a" * 40


@pytest.mark.parametrize(
    "body, message",
    [
        ("", "no [components.*] tables"),
        (
            f'[components.x]\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\n',
            "x: missing key 'repo'",
        ),
        (
            f'[components.x]\nrepo = "someone-else/x"\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\n',
            "x: repo must be",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ntag = "v1"\ncommit = "abc"\ncontainers = ["workspace"]\n',
            "x: commit must be 40 lowercase hex",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\n',
            "x: exactly one of 'tag' or 'branch'",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ntag = "v1"\nbranch = "main"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\n',
            "x: exactly one of 'tag' or 'branch'",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ntag = "--upload-pack=evil"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\n',
            "x: tag has unsafe characters",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = ["kitchen-sink"]\n',
            "x: unknown container 'kitchen-sink'",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = []\n',
            "x: containers must be a non-empty list",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\nflavour = "y"\n',
            "x: unknown key 'flavour'",
        ),
        (
            f'[components.x]\nrepo = "{ORG}/x"\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\nbuild = "../evil.sh"\n',
            "x: build must be a path under build/components/",
        ),
        (
            f'[components.Bad_Name]\nrepo = "{ORG}/x"\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\n',
            "invalid component name 'Bad_Name'",
        ),
        ("not toml = = =", "cannot parse"),
    ],
)
def test_lock_validation_errors(tmp_path, body, message):
    lock = write_lock(tmp_path / "components.lock", body)
    r = run(["--verify-only", "--lock", str(lock)], tmp_path, tmp_path)
    assert r.returncode == 2, r.stdout + r.stderr
    assert message in r.stderr


def test_build_path_must_exist_when_set(remotes, tmp_path):
    _, _, a_commit, _, lock = two_component_setup(remotes, tmp_path)
    lock.write_text(
        lock.read_text().replace(
            'containers = ["python-services"]',
            'containers = ["python-services"]\nbuild = "build/components/alpha.sh"',
        )
    )
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 2
    assert "alpha: build script build/components/alpha.sh does not exist" in r.stderr

    script = tmp_path / "build" / "components" / "alpha.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n")
    r = run(["--verify-only", "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr


def test_rejects_base_that_looks_like_an_option(tmp_path):
    lock = write_lock(
        tmp_path / "components.lock",
        f'[components.x]\nrepo = "{ORG}/x"\ntag = "v1"\ncommit = "{GOOD}"\ncontainers = ["workspace"]\n',
    )
    r = run(["--verify-only", "--lock", str(lock)], Path("--upload-pack=evil"), tmp_path)
    assert r.returncode == 2
    assert "BP_COMPONENT_BASE" in r.stderr


# --- fetch -----------------------------------------------------------------


def test_fetch_checks_out_lock_commit(remotes, tmp_path):
    _, _, a_commit, _, lock = two_component_setup(remotes, tmp_path)
    dest = tmp_path / "out" / "alpha"
    r = run(["alpha", "--dest", str(dest), "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert git("rev-parse", "HEAD", cwd=dest) == a_commit
    assert (dest / "f.txt").read_text() == "a1"


def test_fetch_lightweight_tag(remotes, tmp_path):
    *_, b_commit, lock = two_component_setup(remotes, tmp_path)
    dest = tmp_path / "out" / "beta"
    r = run(["beta", "--dest", str(dest), "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert git("rev-parse", "HEAD", cwd=dest) == b_commit


def test_fetch_refuses_wrong_commit(remotes, tmp_path):
    _, _, a_commit, _, lock = two_component_setup(remotes, tmp_path)
    tampered = ("0" if a_commit[0] != "0" else "1") + a_commit[1:]
    lock.write_text(lock.read_text().replace(a_commit, tampered))
    dest = tmp_path / "out" / "alpha"
    r = run(["alpha", "--dest", str(dest), "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 1
    assert "does not match the lock" in r.stderr
    assert not dest.exists(), "a refused fetch must not leave a checkout behind"


def test_fetch_branch_entry(remotes, tmp_path):
    m = remotes("bulletproof-market")
    old = m.commit("m1")
    m.commit("m2")
    lock = write_lock(
        tmp_path / "components.lock",
        f"""
        [components.market]
        repo = "{ORG}/bulletproof-market"
        branch = "main"
        commit = "{old}"
        containers = ["workspace"]
        """,
    )
    dest = tmp_path / "out" / "market"
    r = run(["market", "--dest", str(dest), "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert git("rev-parse", "HEAD", cwd=dest) == old


def test_fetch_refuses_nonempty_dest(remotes, tmp_path):
    *_, lock = two_component_setup(remotes, tmp_path)
    dest = tmp_path / "out" / "alpha"
    dest.mkdir(parents=True)
    (dest / "keep.txt").write_text("mine")
    r = run(["alpha", "--dest", str(dest), "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 2
    assert "is not empty" in r.stderr
    assert (dest / "keep.txt").read_text() == "mine"


def test_fetch_unknown_component(remotes, tmp_path):
    *_, lock = two_component_setup(remotes, tmp_path)
    r = run(["nope", "--dest", str(tmp_path / "x"), "--lock", str(lock)], remotes.base, tmp_path)
    assert r.returncode == 2
    assert "unknown component 'nope'" in r.stderr


# --- credential handling ---------------------------------------------------


def test_token_goes_through_env_config_not_argv():
    env = fc.git_env({"PATH": "/usr/bin"}, token="sekrit-value")
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ALLOW_PROTOCOL"] == "https:file"
    n = int(env["GIT_CONFIG_COUNT"])
    keys = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(n)}
    header = keys["http.https://github.com/.extraheader"]
    assert header.startswith("Authorization: Basic ")
    assert "sekrit-value" not in header  # base64-encoded, never raw
    for argv in (fc.ls_remote_argv("https://github.com/x/y.git", ["refs/tags/v1"]),):
        assert not any("sekrit" in a for a in argv)


def test_token_appends_after_existing_env_config():
    base = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.x", "GIT_CONFIG_VALUE_0": "y"}
    env = fc.git_env(base, token="t")
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == "core.x"
    assert env["GIT_CONFIG_KEY_1"] == "http.https://github.com/.extraheader"


def test_no_token_sets_no_header():
    env = fc.git_env({"PATH": "/usr/bin"}, token=None)
    assert "GIT_CONFIG_COUNT" not in env


# --- the real lock ---------------------------------------------------------


def test_repo_lock_is_valid_and_complete():
    comps = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)
    expected = {
        "a2a-gateway", "agent-economics", "authz-broker", "compliance", "conductor-dev",
        "conductor-kernel",
        "context-guard", "docs-portal", "event-router", "governance", "markdown-for-agents",
        "marketplace", "memory", "metrics-engine", "orchestrator", "process-knowledge-mcp",
        "runtime-security", "validation-gate",
    }
    assert set(comps) == expected
    assert "codehardener" not in comps and "github" not in comps
    assert all(c.repo.startswith(f"{ORG}/") for c in comps.values())
