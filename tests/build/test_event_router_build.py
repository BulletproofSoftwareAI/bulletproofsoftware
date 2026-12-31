"""The event-router build inputs (Task 1.5), offline.

- the Dockerfile's EVENT_ROUTER_COMMIT equals the components.lock commit, and
  the lock names the build script;
- the venv lock pins every package by version and SHA-256, and the overrides
  stay consistent with it;
- build/check_component_pins.py refuses a moved component pin, a stale
  override and an unlisted difference;
- build/stage_component.py stages only the listed files at the locked commit,
  and stages nothing when the remote does not match the lock.
"""

from __future__ import annotations

import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.path.insert(0, str(BUILD))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_component_pins as ccp  # noqa: E402
import fetch_components as fc  # noqa: E402
import stage_component as sc  # noqa: E402
from test_fetch_components import Remote  # noqa: E402

REQS = BUILD / "components" / "event-router.requirements.txt"
OVERRIDES = BUILD / "components" / "event-router.overrides"
DOCKERFILE = REPO_ROOT / "images" / "python-services" / "Dockerfile"


def test_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script():
    comp = fc.load_lock(REPO_ROOT / "components.lock", REPO_ROOT)["event-router"]
    pins = re.findall(r"^ARG EVENT_ROUTER_COMMIT=([0-9a-f]{40})$", DOCKERFILE.read_text(), re.M)
    assert pins == [comp.commit]
    assert comp.build == "build/components/event-router.sh"
    assert "sh /tmp/bp-build/components/event-router.sh" in DOCKERFILE.read_text()


def test_every_locked_package_is_pinned_by_version_and_sha256():
    text = REQS.read_text()
    blocks = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)",
                        text, re.M)
    pins = ccp.locked_pins(REQS)
    assert len(blocks) == len(pins) == 24
    assert {name: ver for name, ver, _ in blocks} == pins
    # Each package names the wheel each architecture gets.
    for name in pins:
        assert re.search(rf"^# {name}: aarch64 \S+\.whl; x86_64 \S+\.whl$", text, re.M), name


def test_overrides_match_the_lock():
    over = ccp.overrides(OVERRIDES)
    locked = ccp.locked_pins(REQS)
    assert over == {"pydantic": ("2.10.4", "2.14.1"), "pyyaml": ("6.0.2", "6.0.3")}
    for name, (_, stack) in over.items():
        assert locked[name] == stack, name


COMPONENT = "fastapi==0.140.7\nuvicorn[standard]==0.34.0\npydantic==2.10.4\n"
LOCKED = ("fastapi==0.140.7 \\\n    --hash=sha256:" + "a" * 64 + "\n"
          "uvicorn==0.34.0 \\\n    --hash=sha256:" + "b" * 64 + "\n"
          "pydantic==2.14.1 \\\n    --hash=sha256:" + "c" * 64 + "\n")
OVER = "pydantic 2.10.4 2.14.1 no 3.14 wheels\n"


def run_check(tmp_path: Path, component: str, locked: str, over: str) -> subprocess.CompletedProcess:
    files = []
    for name, text in (("req.txt", component), ("lock.txt", locked), ("over.txt", over)):
        (tmp_path / name).write_text(text)
        files.append(str(tmp_path / name))
    return subprocess.run([sys.executable, "-I", str(BUILD / "check_component_pins.py"), *files],
                          capture_output=True, text=True, timeout=60)


def test_pin_check_accepts_reviewed_overrides(tmp_path):
    proc = run_check(tmp_path, COMPONENT, LOCKED, OVER)
    assert proc.returncode == 0, proc.stderr
    assert "3 component pins match the lock (1 reviewed overrides, 3 locked packages)" in proc.stdout


@pytest.mark.parametrize("component, locked, over, needle", [
    (COMPONENT.replace("fastapi==0.140.7", "fastapi==0.141.0"), LOCKED, OVER,
     "fastapi: the component pins 0.141.0, the lock has 0.140.7"),
    (COMPONENT.replace("pydantic==2.10.4", "pydantic==2.11.0"), LOCKED, OVER,
     "pydantic: the component now pins 2.11.0, the override was written for 2.10.4"),
    (COMPONENT, LOCKED.replace("pydantic==2.14.1", "pydantic==2.14.2"), OVER,
     "pydantic: the override says 2.14.1, the lock has 2.14.2"),
    (COMPONENT, LOCKED, OVER + "pyyaml 6.0.2 6.0.3 gone\n", "pyyaml: the override names no pin"),
    (COMPONENT, LOCKED, "", "pydantic: the component pins 2.10.4, the lock has 2.14.1"),
])
def test_pin_check_refuses_differences(tmp_path, component, locked, over, needle):
    proc = run_check(tmp_path, component, locked, over)
    assert proc.returncode == 1, proc.stdout
    assert needle in proc.stderr, proc.stderr


FLOORED = COMPONENT + "anyio>=4.14.2\n"


@pytest.mark.parametrize("anyio, ok", [("4.14.2", True), ("4.16.0", True), ("5.0", True),
                                       ("4.14.1", False), ("4.9.9", False)])
def test_pin_check_holds_a_floor_against_the_lock(tmp_path, anyio, ok):
    """A ">=" floor (runtime-security's anyio, Task 2.8): the locked version must meet it."""
    locked = LOCKED + f"anyio=={anyio} \\\n    --hash=sha256:" + "d" * 64 + "\n"
    proc = run_check(tmp_path, FLOORED, locked, OVER)
    if ok:
        assert proc.returncode == 0, proc.stderr
        assert "4 component pins match the lock (1 reviewed overrides, 4 locked packages)" \
            in proc.stdout
    else:
        assert proc.returncode == 1, proc.stdout
        assert f"anyio: the component needs >=4.14.2, the lock has {anyio}" in proc.stderr


@pytest.mark.parametrize("locked_line, needle", [
    ("", "anyio: the component needs >=4.14.2, the lock has None"),
    ("anyio==4.15.0rc1 \\\n    --hash=sha256:" + "d" * 64 + "\n",
     "anyio: the lock's 4.15.0rc1 is not a plain release; compare it with >=4.14.2 by hand"),
])
def test_pin_check_refuses_a_floor_it_cannot_prove(tmp_path, locked_line, needle):
    proc = run_check(tmp_path, FLOORED, LOCKED + locked_line, OVER)
    assert proc.returncode == 1, proc.stdout
    assert needle in proc.stderr, proc.stderr


DROP = "qdrant-client 1.12.1 - the app never imports it\n"


def test_pin_check_accepts_a_package_left_out(tmp_path):
    """A stack version "-" (runtime-security's qdrant-client, Task 2.8): the package is
    reviewed as not installed, so the lock must not carry it."""
    proc = run_check(tmp_path, COMPONENT + "qdrant-client==1.12.1\n", LOCKED, OVER + DROP)
    assert proc.returncode == 0, proc.stderr
    assert "4 component pins match the lock (2 reviewed overrides, 3 locked packages)" \
        in proc.stdout


@pytest.mark.parametrize("component, locked, needle", [
    (COMPONENT + "qdrant-client==1.12.1\n",
     LOCKED + "qdrant-client==1.12.1 \\\n    --hash=sha256:" + "e" * 64 + "\n",
     "qdrant-client: the override leaves it out, the lock has 1.12.1"),
    (COMPONENT + "qdrant-client==1.13.0\n", LOCKED,
     "qdrant-client: the component now pins 1.13.0, the override was written for 1.12.1"),
])
def test_pin_check_refuses_a_left_out_package_that_drifted(tmp_path, component, locked, needle):
    proc = run_check(tmp_path, component, locked, OVER + DROP)
    assert proc.returncode == 1, proc.stdout
    assert needle in proc.stderr, proc.stderr


@pytest.mark.parametrize("component, locked, over", [
    ("fastapi~=0.140\n", LOCKED, OVER),
    ("fastapi<1\n", LOCKED, OVER),
    ("fastapi>0.140\n", LOCKED, OVER),
    ("fastapi>=0.140,<1\n", LOCKED, OVER),
    ("fastapi>=0.140rc1\n", LOCKED, OVER),
    ("-r other.txt\n", LOCKED, OVER),
    (COMPONENT, LOCKED + LOCKED, OVER),
    (COMPONENT, LOCKED, "pydantic 2.10.4\n"),
])
def test_pin_check_refuses_malformed_files(tmp_path, component, locked, over):
    assert run_check(tmp_path, component, locked, over).returncode == 2


# --- staging --------------------------------------------------------------------


@pytest.fixture
def staged_remote(tmp_path):
    base = tmp_path / "remotes"
    remote = Remote(base, "bulletproof-event-router", tmp_path / "work")
    w = remote.work
    (w / "app").mkdir()
    (w / "app" / "main.py").write_text("print('app')\n")
    (w / "config.example").mkdir()
    (w / "config.example" / "taxonomy.yaml").write_text("categories: {}\n")
    (w / "config.example" / "routing-rules.yaml").write_text("routes: []\n")
    (w / "contracts").mkdir()
    (w / "contracts" / "events-v1.schema.json").write_text("{}\n")
    (w / "contracts" / "README.md").write_text("contracts\n")
    (w / "media").mkdir()
    (w / "media" / "big.mp4").write_bytes(b"\0" * 1024)
    for name in ("requirements.txt", "LICENSE", "NOTICE"):
        (w / name).write_text(name + "\n")
    subprocess.run(["git", "add", "."], cwd=w, check=True, capture_output=True)
    commit = remote.commit("release")
    remote.tag("v1.1.2")
    lock = tmp_path / "components.lock"
    lock.write_text(textwrap.dedent(f"""\
        [components.event-router]
        repo = "BulletproofSoftwareAI/bulletproof-event-router"
        tag = "v1.1.2"
        commit = "{commit}"
        containers = ["python-services"]
        """))
    return base, lock, commit


def test_stage_exports_only_the_listed_files_at_the_commit(staged_remote, tmp_path):
    base, lock, commit = staged_remote
    env = fc.git_env({"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}, None)
    out = tmp_path / "out"
    final = sc.stage("event-router", lock, out, str(base), env)
    files = sorted(str(p.relative_to(final)) for p in final.rglob("*") if p.is_file())
    assert files == ["COMMIT", "LICENSE", "NOTICE", "app/main.py", "config.example/taxonomy.yaml",
                     "contracts/events-v1.schema.json", "requirements.txt"]
    assert (final / "COMMIT").read_text() == commit + "\n"
    assert [p.name for p in out.iterdir()] == ["event-router"], "a temporary directory was left"
    # Staging again replaces the tree in place.
    assert sc.stage("event-router", lock, out, str(base), env) == final


def _env_without_git_credentials(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in sc.os.environ.items()
           if k != "BP_GIT_TOKEN" and not k.startswith("GIT_CONFIG_")}
    env.update(extra)
    return env


@pytest.mark.parametrize("token", ["", None])
def test_stage_without_a_token_clones_anonymously(staged_remote, tmp_path, token):
    """The component repos are public: amd64-suite.yml stages with an empty BP_GIT_TOKEN when
    its optional secret is absent, and the stage must still succeed."""
    base, lock, commit = staged_remote
    env = _env_without_git_credentials(BP_COMPONENT_BASE=str(base), BP_FETCH_RETRIES="1")
    if token is not None:
        env["BP_GIT_TOKEN"] = token
    out = tmp_path / "out"
    proc = subprocess.run([sys.executable, "-I", str(BUILD / "stage_component.py"),
                           "event-router", "--lock", str(lock), "--out", str(out)],
                          env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (out / "event-router" / "COMMIT").read_text() == commit + "\n"


@pytest.mark.parametrize("token, header", [("", False), ("t0ken", True)])
def test_stage_sends_an_authorization_header_only_with_a_token(monkeypatch, tmp_path, token,
                                                               header):
    """An empty BP_GIT_TOKEN is no token: git gets no Authorization header, so a public repo is
    cloned anonymously instead of with an empty credential GitHub would refuse."""
    seen: dict[str, str] = {}

    def fake_stage(name, lock, out, base, env):
        seen.update(env)
        (out / name).mkdir(parents=True)
        (out / name / "COMMIT").write_text("0" * 40 + "\n")
        return out / name

    monkeypatch.setattr(sc.os, "environ", _env_without_git_credentials(BP_GIT_TOKEN=token))
    monkeypatch.setattr(sc, "stage", fake_stage)
    assert sc.main(["event-router", "--out", str(tmp_path / "out")]) == 0
    headers = [v for k, v in seen.items() if k.startswith("GIT_CONFIG_VALUE_")]
    assert bool(headers) is header, headers
    assert all(v.startswith("Authorization: Basic ") for v in headers)


def test_stage_refuses_a_wrong_commit_and_keeps_the_old_tree(staged_remote, tmp_path):
    base, lock, commit = staged_remote
    env = fc.git_env({"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}, None)
    out = tmp_path / "out"
    sc.stage("event-router", lock, out, str(base), env)
    lock.write_text(lock.read_text().replace(commit, "0" * 40))
    with pytest.raises(fc.ResolveError):
        sc.stage("event-router", lock, out, str(base), env)
    assert (out / "event-router" / "COMMIT").read_text() == commit + "\n"
    assert [p.name for p in out.iterdir()] == ["event-router"]


def _host_dir(tmp_path: Path) -> Path:
    """A directory outside the checkout, standing in for the build host's own files."""
    host = tmp_path / "host"
    host.mkdir()
    (host / "host-only.txt").write_text("HOST-ONLY-CONTENT\n")
    return host


def _link_to_a_file_in_a_directory(src: Path, host: Path) -> None:
    (src / "app" / "pkg").mkdir()
    (src / "app" / "pkg" / "data.py").symlink_to(host / "host-only.txt")


def _link_to_a_directory_in_a_directory(src: Path, host: Path) -> None:
    (src / "app" / "vendored").symlink_to(host, target_is_directory=True)


def _dangling_link_in_a_directory(src: Path, host: Path) -> None:
    (src / "app" / "gone").symlink_to(host / "absent")


def _listed_file_below_a_linked_directory(src: Path, host: Path) -> None:
    (host / "taxonomy.yaml").write_text("HOST-ONLY-CONTENT\n")
    (src / "config.example").symlink_to(host, target_is_directory=True)


@pytest.mark.parametrize("plant", [
    _link_to_a_file_in_a_directory,
    _link_to_a_directory_in_a_directory,
    _dangling_link_in_a_directory,
    _listed_file_below_a_linked_directory,
])
def test_export_refuses_a_symbolic_link_and_copies_no_host_file(tmp_path, plant):
    host = _host_dir(tmp_path)
    src = tmp_path / "checkout"
    (src / "app").mkdir(parents=True)
    (src / "app" / "main.py").write_text("print('app')\n")
    plant(src, host)
    dest = tmp_path / "staged"
    dest.mkdir()
    with pytest.raises(fc.ResolveError, match="symbolic link"):
        sc.export(src, dest, ["app", "config.example/taxonomy.yaml"], "0" * 40)
    leaked = [str(p.relative_to(dest)) for p in dest.rglob("*")
              if p.is_file() and "HOST-ONLY-CONTENT" in p.read_text()]
    assert leaked == [], "a file from outside the checkout was copied into the staged tree"
    assert not (dest / "COMMIT").exists()


def test_stage_refuses_a_committed_symbolic_link(tmp_path):
    host = _host_dir(tmp_path)
    base = tmp_path / "remotes"
    remote = Remote(base, "bulletproof-event-router", tmp_path / "work")
    w = remote.work
    (w / "app").mkdir()
    (w / "app" / "main.py").write_text("print('app')\n")
    (w / "app" / "data.py").symlink_to(host / "host-only.txt")
    (w / "config.example").mkdir()
    (w / "config.example" / "taxonomy.yaml").write_text("categories: {}\n")
    for name in ("requirements.txt", "LICENSE", "NOTICE"):
        (w / name).write_text(name + "\n")
    subprocess.run(["git", "add", "."], cwd=w, check=True, capture_output=True)
    commit = remote.commit("release")
    remote.tag("v1.1.2")
    lock = tmp_path / "components.lock"
    lock.write_text(textwrap.dedent(f"""\
        [components.event-router]
        repo = "BulletproofSoftwareAI/bulletproof-event-router"
        tag = "v1.1.2"
        commit = "{commit}"
        containers = ["python-services"]
        """))
    env = fc.git_env({"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}, None)
    out = tmp_path / "out"
    with pytest.raises(fc.ResolveError, match="app contains a symbolic link: app/data.py"):
        sc.stage("event-router", lock, out, str(base), env)
    assert list(out.iterdir()) == [], "a refused component was staged"


@pytest.mark.parametrize("line", ["/etc/passwd", "../x", "app/../../x", ".git", ".git/config", "."])
def test_file_list_refuses_unsafe_paths(tmp_path, line):
    path = tmp_path / "x.files"
    path.write_text(f"app\n{line}\n")
    with pytest.raises(fc.LockError, match="unsafe path"):
        sc.read_file_list(path)


def test_the_shipped_file_list():
    assert sc.read_file_list(BUILD / "components" / "event-router.files") == [
        "app", "requirements.txt", "config.example/taxonomy.yaml",
        "contracts/events-v1.schema.json", "LICENSE", "NOTICE"]


def test_the_events_contract_is_installed_where_the_app_reads_it():
    """v1.3.0 serves GET /contracts/events/v1 from contracts/ beside app/; without the file the
    route answers 503."""
    script = (BUILD / "components" / "event-router.sh").read_text()
    assert 'cp "$SRC/contracts/events-v1.schema.json" "$DEST/contracts/"\n' in script


def test_install_script_is_posix_sh_and_clean_under_shellcheck():
    script = BUILD / "components" / "event-router.sh"
    assert script.read_text().startswith("#!/bin/sh\n")
    proc = subprocess.run(["shellcheck", "-s", "sh", str(script)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
