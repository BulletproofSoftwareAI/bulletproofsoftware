"""build/release.sh: the release pipeline of docs/plan.md Tasks 9.1 and 9.2, run by a person.

The owner's ruling of 2026-11-18: release images are built and published from his Mac, behind
the same checks as the plan's pipeline. This file proves, offline and with no Docker daemon:

- the default run publishes nothing: no push, no signature, no login, no upload;
- the publish step is unreachable without both `--publish` and `--confirm-publish v<version>`,
  and without every check having passed for the very images being published;
- every blocking check of Task 9.2 (and Task 9.1's test and release guards) ends the run
  non-zero on a planted fault, before anything could be published;
- no credential reaches an argv, a log line, or the environment of a tool that does not need it.

Nothing here builds an image, starts a container or reaches a registry. `docker`, `trivy`,
`gitleaks`, `syft`, `cosign` and `gh` are recording stand-ins on a private PATH, and the
pipeline runs against a throwaway copy of the repo's release files in a temporary git
repository. What the stand-ins cannot show is listed in docs/release.md, "Not yet proven".
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "build" / "release.sh"
LIB = ROOT / "build" / "release_lib.py"
PLACEHOLDERS = ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" / "placeholders.txt"

VERSION = "1.2.3"
NAME = "ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-"
# Each role image and the compose service (the bake target) that builds it, in the order of
# build/check_images_lock.py's ROLES, which the script reads them from.
ROLES = {"init": "init", "python-services": "event-router", "node-services": "memory",
         "workspace": "project-state", "front": "front"}
ARCHES = ("amd64", "arm64")
DIGEST = {role: "sha256:" + hashlib.sha256(role.encode()).hexdigest() for role in ROLES}
GUARDS = ("test_login_requires_totp", "test_all_paths_redirect_to_setup_before_complete")
CHECKS = ("risk", "gitleaks", "placeholders", "personal", "sbom", "licences", "tests", "guard",
          "manifest")
REAL_TOOLS = ("sh", "find", "grep", "tar", "rm", "mkdir", "cat", "awk", "sed", "cmp", "chmod",
              "head", "wc", "tr", "cp", "mv", "uname", "dirname", "basename", "sort", "env",
              "mktemp", "ls", "id", "xargs")

# Words that must never follow these tools in a default run.
PUBLISHING = [("docker", "push"), ("docker", "login"), ("cosign", "sign"), ("cosign", "verify"),
              ("cosign", "login"), ("cosign", "generate-key-pair"),
              ("docker", "buildx imagetools")]
# gh may only report its version and its login, and look the releases up, each with exactly
# these arguments; any other gh call (a release made, changed or uploaded to, a login, or one
# of these with anything added, such as a method or a field) counts as publishing.
RELEASES_API = "api --paginate repos/BulletproofSoftwareAI/bulletproofsoftware/releases"
RELEASES_LOOKUP = ("api --hostname github.com --paginate "
                   "repos/BulletproofSoftwareAI/bulletproofsoftware/releases --jq .[].tag_name")
GH_READ_ONLY = frozenset({"--version", "auth status --hostname github.com", RELEASES_LOOKUP})


def stub(path: Path, body: str, name: str | None = None) -> None:
    record = ""
    if name:
        record = (f'printf "%s\\t%s\\n" "{name}" "$*" >> "$STUB/calls.log"\n'
                  f'env > "$STUB/env-{name}-$$.log"\n'
                  f'printf "%s %s\\n" "${{1-}}" "$(pwd -P)" > "$STUB/cwd-{name}-$$.log"\n'
                  # What the folder it runs in holds, while it runs.
                  f'ls -A . > "$STUB/ls-{name}-$$.log"\n')
    path.write_text("#!/bin/sh\n" + record + body, encoding="utf-8")
    path.chmod(0o755)


# The local image store, as files: $STUB/images/<digest> is an image the store holds, and
# $STUB/tags/<role> holds the digest that the tag <name>-<role>:<version> names. A bake adds
# its images and points the tags at them; `docker tag` re-points a tag only from an image the
# store holds by digest; `docker create` finds an image by digest or fails; `docker push`
# records which digest the pushed tag named, in $STUB/pushed.log.
DOCKER = r'''
role_of() { printf '%s\n' "$1" | sed 's/.*bulletproofsoftware-\([a-z-]*\)[:@].*/\1/'; }
digest_in() { case $1 in *@sha256:*) printf '%s\n' "${1#*@}";; *) exit 65;; esac; }
case "$1" in
  --version) cat "$STUB/docker-version";;
  info) cat "$STUB/docker-info";;
  buildx)
    case "$2" in
      version) echo "github.com/docker/buildx v0.38.1 0dbe87f";;
      bake) f=; prev=
        env > "$STUB/env-bake-$$.log"
        for a in "$@"; do [ "$prev" = --metadata-file ] && f=$a; prev=$a; done
        cp "$STUB/metadata.json" "$f"
        python3 -c 'import json, sys
for t, v in json.load(open(sys.argv[1])).items():
    print(t, v.get("containerimage.digest", "-"))' "$STUB/metadata.json" |
        while read -r t d; do
          [ "$d" = - ] && continue
          case $t in event-router) r=python-services;; memory) r=node-services;; *) r=$t;; esac
          : > "$STUB/images/$d"; printf '%s\n' "$d" > "$STUB/tags/$r"
        done;;
      imagetools) for a in "$@"; do ref=$a; done
        cat "$STUB/registry-$(role_of "$ref").json";;
      *) exit 64;;
    esac;;
  image) [ "$2" = inspect ] || exit 64
    for a in "$@"; do ref=$a; done
    case $ref in *@*) exit 65;; esac
    [ -f "$STUB/tags/$(role_of "$ref")" ] || exit 1
    cat "$STUB/tags/$(role_of "$ref")";;
  tag) d=$(digest_in "$2") || exit 65
    [ -f "$STUB/images/$d" ] || { echo "No such image: $2" >&2; exit 1; }
    [ -f "$STUB/tag-is-broken" ] && exit 0
    printf '%s\n' "$d" > "$STUB/tags/$(role_of "$3")";;
  create) ref=; arch=
    for a in "$@"; do
      case $a in *bulletproofsoftware-*) ref=$a;; linux/*) arch=${a#linux/};; esac
    done
    d=$(digest_in "$ref") || exit 65
    [ -f "$STUB/images/$d" ] || { echo "No such image: $ref" >&2; exit 1; }
    echo "cid-$(role_of "$ref")-$arch";;
  export) name=${4#cid-}
    if [ -f "$STUB/rootfs-$name.tar" ]; then cp "$STUB/rootfs-$name.tar" "$3"
    else cp "$STUB/rootfs-${name%-*}.tar" "$3"; fi;;
  push) case $2 in *@*) exit 65;; esac
    printf '%s %s\n' "$(role_of "$2")" "$(cat "$STUB/tags/$(role_of "$2")")" >> "$STUB/pushed.log"
    # Another build of the same version, finishing while this push runs: it moves a tag.
    if [ -f "$STUB/push-moves-a-tag" ]; then
      read -r r d < "$STUB/push-moves-a-tag"; printf '%s\n' "$d" > "$STUB/tags/$r"
      rm "$STUB/push-moves-a-tag"
    fi;;
  # A vendor image fetched by digest; $STUB/pull-fails-on names a text whose pull fails.
  pull) if [ -s "$STUB/pull-fails-on" ]; then
      case "$*" in *"$(cat "$STUB/pull-fails-on")"*) echo "pull refused" >&2; exit 1;; esac
    fi;;
  rm|login) :;;
  *) exit 64;;
esac
'''

TRIVY = r'''
case "$1" in
  --version) echo "Version: 0.69.1";;
  rootfs) f=; prev=
    for a in "$@"; do [ "$prev" = --output ] && f=$a; prev=$a; done
    cp "$STUB/trivy.json" "$f"; exit "$(cat "$STUB/trivy-exit")";;
  *) exit 64;;
esac
'''

GITLEAKS = r'''
case "$1" in
  version) echo "8.30.1";;
  dir)
    report=; prev=; scanned=
    for a in "$@"; do [ "$prev" = --report-path ] && report=$a; prev=$a; scanned=$a; done
    # The report a scan writes: gitleaks-report (with @ROOT@ for the scanned folder) or none.
    if [ -f "$STUB/gitleaks-report" ]; then
      sed "s#@ROOT@#$scanned#g" "$STUB/gitleaks-report" > "$report"
    else
      echo '[]' > "$report"
    fi
    exit "$(cat "$STUB/gitleaks-exit")";;
  *) exit 64;;
esac
'''

SYFT = r'''
case "$1" in
  --version) echo "syft 1.20.0";;
  scan) d=
    for a in "$@"; do case $a in dir:*) d=${a#dir:};; esac; done
    for a in "$@"; do case $a in spdx-json=*)
      if [ -f "$STUB/syft-names-the-path" ]; then
        # What syft does without a source name: it names the document after the scanned path.
        sed "s|\"spdxVersion\"|\"name\": \"$d\", \"spdxVersion\"|" "$STUB/sbom.json" > "${a#spdx-json=}"
      else cp "$STUB/sbom.json" "${a#spdx-json=}"; fi;;
    esac; done;;
  *) exit 64;;
esac
'''

COSIGN = r'''
case "$1" in
  version) echo "GitVersion:    v2.4.1";;
  sign|verify)
    # $STUB/cosign-fails-on names a role whose signing fails while the others succeed.
    if [ "$1" = sign ] && [ -s "$STUB/cosign-fails-on" ]; then
      case "$*" in *"bulletproofsoftware-$(cat "$STUB/cosign-fails-on")@"*) exit 1;; esac
    fi
    exit "$(cat "$STUB/cosign-exit")";;
  *) exit 64;;
esac
'''

GH = r'''
case "$1" in
  --version) echo "gh version 2.103.3 (2026-10-26)";;
  auth) [ "$2" = status ] && exit "$(cat "$STUB/gh-auth-exit")"; exit 64;;
  api) [ "$(cat "$STUB/gh-api-exit")" = 0 ] || { echo "HTTP 502" >&2; exit "$(cat "$STUB/gh-api-exit")"; }
    cat "$STUB/releases";;
  release) [ "$2" = create ] && exit "$(cat "$STUB/gh-create-exit")"; :;;
  *) exit 64;;
esac
'''

PYTHON = r'''
if [ "${1-}" = -m ] && [ "${2-}" = pytest ]; then
  printf "%s\t%s\n" "pytest" "$*" >> "$STUB/calls.log"
  env > "$STUB/env-pytest-$$.log"
  # What the tags named while the tests ran; and, when asked, another build moving one.
  for r in init python-services node-services workspace front; do
    printf '%s %s\n' "$r" "$(cat "$STUB/tags/$r")" >> "$STUB/tested.log"
  done
  if [ -f "$STUB/pytest-moves-a-tag" ]; then cat "$STUB/pytest-moves-a-tag" > "$STUB/tags/front"; fi
  src=junit.xml
  for a in "$@"; do case $a in *test_lights*) src=junit-smoke.xml;; esac; done
  for a in "$@"; do case $a in --junitxml=*) cp "$STUB/$src" "${a#--junitxml=}";; esac; done
  exit "$(cat "$STUB/pytest-exit")"
fi
'''

STAGE = '''import os, sys
stub = os.environ["STUB"]
with open(os.path.join(stub, "calls.log"), "a") as fh:
    fh.write("stage\\t" + " ".join(sys.argv[1:]) + "\\n")
with open(os.path.join(stub, f"env-stage-{os.getpid()}.log"), "w") as fh:
    fh.write("\\n".join(f"{k}={v}" for k, v in os.environ.items()))
# Like the real one: a folder per component in .build/components, made under the caller's umask
# (recorded), and a file the test may close to its owner (stage-mode).
mask = os.umask(0); os.umask(mask)
with open(os.path.join(stub, "stage-umask.log"), "a") as fh:
    fh.write(oct(mask) + "\\n")
staged = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".build", "components",
                      sys.argv[1], "src")
os.makedirs(staged, exist_ok=True)
with open(os.path.join(staged, "package.json"), "w") as fh:
    fh.write("{}\\n")
mode_file = os.path.join(stub, "stage-mode")
if os.path.exists(mode_file):
    os.chmod(os.path.join(staged, "package.json"), int(open(mode_file).read(), 8))
'''


DEVICE_NODES = {"dev/null": (1, 3), "dev/random": (1, 8), "dev/urandom": (1, 9), "dev/zero": (1, 5)}


def rootfs_tar(path: Path, role: str, extra: dict[str, bytes] | None = None,
               files: int = 12, devices: dict | None = None,
               device_links: dict[str, str] | None = None) -> None:
    members = {"etc/os-release": b"ID=wolfi\n"}
    members.update({f"usr/lib/f{i}": f"file {i}\n".encode() for i in range(files)})
    if role in ("init", "python-services"):
        members["opt/bp/etc/placeholders.txt"] = PLACEHOLDERS.read_bytes()
    # A sentence that uses the generic words, as real files do; it must not trip the scan.
    members["usr/share/doc/notes"] = b"The admin sets a password; memory is cheap. changeme later.\n"
    members.update(extra or {})
    with tarfile.open(path, "w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
        # What docker export adds to every image's filesystem: the runtime's character devices,
        # which only root may create on unpacking (the 1.0.0 dry run, 2026-11-25).
        for name, (major, minor) in {**DEVICE_NODES, **(devices or {})}.items():
            info = tarfile.TarInfo(name)
            info.type, info.mode, info.devmajor, info.devminor = tarfile.CHRTYPE, 0o666, major, minor
            tar.addfile(info)
        for name, target in (device_links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.LNKTYPE, target
            tar.addfile(info)


def junit(cases: dict[str, str]) -> str:
    """cases: test name -> "pass", "fail", "error" or "skip"."""
    child = {"pass": "", "fail": "<failure message='x'/>", "error": "<error message='x'/>",
             "skip": "<skipped message='x'/>"}
    body = "".join(f'<testcase classname="tests.container.t" name="{n}" time="1">{child[r]}'
                   f"</testcase>" for n, r in cases.items())
    return f'<?xml version="1.0"?><testsuites><testsuite name="pytest">{body}</testsuite></testsuites>'


def trivy_report(vulns: int = 0, os_found: bool = True) -> str:
    result: dict = {"Target": "rootfs (wolfi)", "Class": "os-pkgs", "Type": "wolfi"}
    if vulns:
        result["Vulnerabilities"] = [
            {"VulnerabilityID": f"CVE-2026-{i}", "PkgName": "libexpat1", "InstalledVersion": "1",
             "FixedVersion": "2", "Severity": "HIGH"} for i in range(vulns)]
    meta = {"OS": {"Family": "wolfi", "Name": "20230201"}} if os_found else {}
    return json.dumps({"SchemaVersion": 2, "Metadata": meta, "Results": [result]})


def sbom(packages: int = 2) -> str:
    pkgs = [{"SPDXID": "SPDXRef-DocumentRoot-Directory-x", "name": "x", "versionInfo": ""}]
    sample = [("busybox", "1.37.0", "GPL-2.0-only"), ("requests", "2.34.0", "Apache-2.0")]
    for name, version, licence in sample[:packages]:
        pkgs.append({"SPDXID": f"SPDXRef-Package-{name}", "name": name, "versionInfo": version,
                     "licenseConcluded": "NOASSERTION", "licenseDeclared": licence})
    return json.dumps({"spdxVersion": "SPDX-2.3", "packages": pkgs})


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t",
                           "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                           *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


CODEHARDENER_ASSETS = ("codehardener/codehardener-setup.sh", "codehardener/codehardener.bps.yaml")
# C5.3: the overlay the picker writes beside AgentXDR when the dashboard is installed.
AGENTXDR_ASSETS = ("agentxdr/agentxdr.bps.yaml",)
PICKER_ASSETS = ("bulletproof-install.sh", "catalog.json")


CHANGES = f"""# Changelog

## Unreleased

- Not in this release.

## {VERSION} - 2026-12-25

### Fixed

- A fault that people saw.

## 1.2.2 - 2026-12-01

- An older change.
"""


def make_world(tmp_path):
    repo, stubdir, bindir, home = (tmp_path / n for n in ("repo", "stub", "bin", "home"))
    for d in (repo / "build" / "components", repo / "tests" / "container", stubdir, bindir,
              home / ".docker", PLACEHOLDERS_IN(repo).parent, stubdir / "images",
              stubdir / "tags", repo / "codehardener", repo / "agentxdr"):
        d.mkdir(parents=True)
    for rel in ("build/release.sh", "build/release_lib.py", "build/check_images_lock.py",
                "compose.yaml", ".gitignore", *CODEHARDENER_ASSETS, *AGENTXDR_ASSETS,
                *PICKER_ASSETS):
        shutil.copy(ROOT / rel, repo / rel)
    shutil.copy(PLACEHOLDERS, PLACEHOLDERS_IN(repo))
    (repo / "build" / "stage_component.py").write_text(STAGE, encoding="utf-8")
    (repo / "build" / "gitleaks-allow.lock").write_text("# no finding is accepted here\n")
    (repo / "CHANGELOG.md").write_text(CHANGES)
    # The real list and the real script, so the real lock's two hash lines; no entry.
    (repo / "build" / "placeholder-allow.lock").write_text(
        "# no hit is accepted here\n" + "".join(
            ln + "\n" for ln in (ROOT / "build" / "placeholder-allow.lock").read_text().splitlines()
            if ln.startswith(("list sha256=", "patterns sha256="))))
    for name in ("a2a-gateway", "event-router"):
        (repo / "build" / "components" / f"{name}.files").write_text("# paths\n")
    (repo / "tests" / "container" / "test_login.py").write_text(
        "def test_login_requires_totp(stack):\n    pass\n")
    (repo / "tests" / "container" / "test_gate.py").write_text(
        "def test_all_paths_redirect_to_setup_before_complete(stack):\n    pass\n")
    (repo / "tests" / "container" / "test_lights.py").write_text(
        "def test_lights_all_green_after_setup(set_up_stack):\n    pass\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "--all")
    git(repo, "commit", "-q", "-m", "release fixture")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    for name, body in (("docker", DOCKER), ("trivy", TRIVY), ("gitleaks", GITLEAKS),
                       ("syft", SYFT), ("cosign", COSIGN), ("gh", GH)):
        stub(bindir / name, body, name)
    stub(bindir / "python3", PYTHON + f'exec "{sys.executable}" "$@"\n')
    stub(bindir / "git", f'exec "{shutil.which("git")}" "$@"\n')
    for tool in REAL_TOOLS:
        (bindir / tool).symlink_to(shutil.which(tool))

    (stubdir / "docker-version").write_text("Docker version 29.9.3, build 5457199\n")
    (stubdir / "docker-info").write_text("[[driver-type io.containerd.snapshotter.v1]]\n")
    (stubdir / "metadata.json").write_text(json.dumps(
        {target: {"containerimage.digest": DIGEST[role]} for role, target in ROLES.items()}))
    for role in ROLES:
        (stubdir / f"registry-{role}.json").write_text(json.dumps(
            {"mediaType": "application/vnd.oci.image.index.v1+json", "digest": DIGEST[role]}))
        rootfs_tar(stubdir / f"rootfs-{role}.tar", role)
    (stubdir / "trivy.json").write_text(trivy_report())
    (stubdir / "sbom.json").write_text(sbom())
    passing = {name: "pass" for name in GUARDS}
    (stubdir / "junit.xml").write_text(junit(passing))
    (stubdir / "junit-smoke.xml").write_text(junit({"test_lights_all_green_after_setup": "pass"}))
    for name in ("trivy-exit", "gitleaks-exit", "cosign-exit", "gh-auth-exit", "pytest-exit",
                 "gh-create-exit"):
        (stubdir / name).write_text("0\n")
    (stubdir / "gh-api-exit").write_text("0\n")
    (stubdir / "releases").write_text("v0.9.0\n")  # the tag names of the releases, drafts included
    (stubdir / "calls.log").touch()
    (home / ".docker" / "config.json").write_text(json.dumps(
        {"auths": {"ghcr.io": {}}, "credsStore": "osxkeychain"}))

    patterns = tmp_path / "outside" / "scrub-patterns"
    patterns.parent.mkdir()
    patterns.write_text("# the owner's patterns live outside the repo\nprivate-host-[0-9]+\n")
    keys = tmp_path / "outside" / "keys"
    keys.mkdir()
    (keys / "release.key").write_text("not a key: a stand-in file\n")
    (keys / "release.pub").write_text("not a key: a stand-in file\n")
    for private in (patterns, keys / "release.key", keys / "release.pub"):
        private.chmod(0o600)
    return paths(tmp_path)


def paths(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(tmp=tmp_path, repo=tmp_path / "repo", stub=tmp_path / "stub",
                           bin=tmp_path / "bin", home=tmp_path / "home",
                           patterns=tmp_path / "outside" / "scrub-patterns",
                           keys=tmp_path / "outside" / "keys",
                           work=tmp_path / "repo" / ".build" / "release" / VERSION)


@pytest.fixture(scope="module", autouse=True)
def owner_umask():
    """Every file and folder these tests make is the owner's alone to change, whatever the
    umask of the machine that runs them. release.sh refuses a work folder that others can
    change, so under a runner's umask of 002 the tests that write into it would meet that
    refusal before the one they check."""
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


@pytest.fixture
def world(tmp_path):
    return make_world(tmp_path)


@pytest.fixture(scope="module")
def checked_template(tmp_path_factory):
    """A world in which the default run has passed every check, and published nothing."""
    template = make_world(tmp_path_factory.mktemp("checked"))
    proc = run(template, "all")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert published(template) == []
    for log in template.stub.glob("env-*.log"):
        log.unlink()
    (template.stub / "calls.log").write_text("")
    (template.stub / "tested.log").unlink()
    return template


@pytest.fixture
def checked(checked_template, tmp_path):
    """A private copy of that world, for the tests of the publish step alone."""
    shutil.copytree(checked_template.tmp, tmp_path / "w", symlinks=True)
    return paths(tmp_path / "w")


def PLACEHOLDERS_IN(repo: Path) -> Path:
    return repo / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" / "placeholders.txt"


def signing(world) -> dict[str, str]:
    """The owner's signing choice, key-pair form: file paths only, never key material."""
    return {"BP_COSIGN_MODE": "key", "BP_COSIGN_KEY": str(world.keys / "release.key"),
            "BP_COSIGN_PUBLIC_KEY": str(world.keys / "release.pub")}


def run(world, *args, env=None, shell="/bin/sh", version=VERSION, patterns=True):
    base = {"PATH": str(world.bin), "HOME": str(world.home), "STUB": str(world.stub)}
    cmd = [shell, str(world.repo / "build" / "release.sh")]
    if version is not None:
        cmd += ["--version", version]
    if patterns:
        cmd += ["--patterns", str(world.patterns)]
    return subprocess.run(cmd + list(args), env={**base, **(env or {})}, cwd=world.tmp,
                          capture_output=True, text=True, timeout=300)


def publish_run(world, *steps, env=None):
    """A run that is allowed to publish: both the flag and the confirmation, signing set up."""
    return run(world, "--publish", "--confirm-publish", f"v{VERSION}", *(steps or ("all",)),
               env={**signing(world), **(env or {})})


def pushed(world) -> list[str]:
    """`role digest` for every push: the digest the pushed tag named at that moment."""
    log = world.stub / "pushed.log"
    return log.read_text().splitlines() if log.exists() else []


def another_image(world, role: str, digest: str = "sha256:" + "c" * 64) -> str:
    """What another bake of the same version does: a new image, and the tag moved to it."""
    (world.stub / "images" / digest).touch()
    (world.stub / "tags" / role).write_text(digest + "\n")
    return digest


def calls(world) -> list[tuple[str, str]]:
    return [tuple(line.split("\t", 1)) for line in
            (world.stub / "calls.log").read_text().splitlines()]


def published(world) -> list[tuple[str, str]]:
    """Every recorded call that pushes, signs, logs in, uploads or reads back from a registry."""
    return [(tool, args) for tool, args in calls(world)
            if any(tool == t and args.startswith(word) for t, word in PUBLISHING)
            or (tool == "gh" and args not in GH_READ_ONLY)]


def assert_blocked(world, proc, sentence: str) -> None:
    assert proc.returncode not in (0, 2), proc.stdout + proc.stderr
    assert sentence in proc.stderr, proc.stderr
    assert published(world) == [], published(world)
    assert "Dry run" not in proc.stdout and "would push" not in proc.stdout


def replant(world, role: str, extra: dict[str, bytes], arch: str | None = None, **kw) -> None:
    name = f"rootfs-{role}-{arch}.tar" if arch else f"rootfs-{role}.tar"
    rootfs_tar(world.stub / name, role, extra, **kw)


# --- the script as text -----------------------------------------------------------------------

def code() -> str:
    return "\n".join(ln for ln in SCRIPT.read_text(encoding="utf-8").splitlines()
                     if not ln.lstrip().startswith("#"))


def test_shellcheck_passes():
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SCRIPT)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_script_never_logs_in_never_makes_a_key_and_never_traces():
    text = code()
    for banned in ("docker login", "gh auth login", "cosign login", "generate-key-pair",
                   "set -x", "set -o xtrace", "--password", ":latest", "curl", "eval "):
        assert banned not in text, banned
    # The only pushes, signatures and uploads are in the functions the publish step calls.
    assert text.count("docker push") == 1 and text.count("release create") == 1
    assert len(re.findall(r"run_cosign sign\b", text)) == 2  # key pair or keyless
    assert "--draft" in text


def test_each_step_is_a_function_and_all_runs_them_in_this_order():
    text = SCRIPT.read_text(encoding="utf-8")
    order = ["preflight", "components", "build", "export", "risk", "gitleaks", "placeholders",
             "personal", "sbom", "licences", "tests", "guard", "manifest", "publish"]
    assert re.search(r'^ALL_STEPS="([a-z ]+)"$', text, re.M).group(1).split() == order
    for step in order:
        assert re.search(rf"^step_{step}\(\) \{{$", text, re.M), step


# The headers a run of `all` prints, one per step, in the order the steps must run.
STEP_HEADERS = ["==> Preflight for", "==> Staging the component sources", "==> Building the role",
                "==> Exporting each image", "==> image-risk:", "==> gitleaks over",
                "==> Placeholder scan", "==> Personal-data scan", "==> SBOM per image",
                "==> Licence inventory", "==> Container suite", "==> Release guard",
                "==> Release files", "==> Publish plan"]


def step_headers(stdout: str) -> list[str]:
    return [h for line in stdout.splitlines() for h in STEP_HEADERS if line.startswith(h)]


# --- the default run --------------------------------------------------------------------------

@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/dash"])
def test_the_default_run_publishes_nothing(world, shell):
    proc = run(world, "all", shell=shell)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert published(world) == [], published(world)
    tools = {tool for tool, _ in calls(world)}
    assert {"docker", "trivy", "gitleaks", "syft", "pytest", "stage"} <= tools
    # cosign and gh are asked for their version by preflight and for nothing else.
    assert [a for t, a in calls(world) if t == "cosign"] == ["version"]
    assert [a for t, a in calls(world) if t == "gh"] == ["--version"]
    # It says exactly what it would push and where, per image, by tag and by index digest.
    for role in ROLES:
        assert f"would push {NAME}{role}:{VERSION}  {DIGEST[role]}" in proc.stdout
        assert f"would sign {NAME}{role}@{DIGEST[role]}" in proc.stdout
    assert f"would create the DRAFT release v{VERSION}" in proc.stdout
    assert "Dry run: nothing was pushed, signed or uploaded." in proc.stdout
    # Every step ran once, in order, and publish (the dry run) last.
    assert step_headers(proc.stdout) == STEP_HEADERS
    assert proc.stdout.splitlines()[-2].startswith("==> Dry run:")
    assert "latest" not in proc.stdout
    # The outputs the plan names exist and the lock passes the repo's own check.
    release = world.work / "release"
    lock = release / "images.lock"
    check = subprocess.run([sys.executable, "-I", str(ROOT / "build" / "check_images_lock.py"),
                            str(lock)], capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
    for role in ROLES:
        assert f"={NAME}{role}@{DIGEST[role]}\n" in lock.read_text()
        for arch in ARCHES:
            assert (release / f"sbom-{role}-{arch}.spdx.json").is_file()
    digest = hashlib.sha256((world.repo / "compose.yaml").read_bytes()).hexdigest()
    assert (release / "compose.yaml.sha256").read_text() == f"{digest}  compose.yaml\n"
    # F2: Code Hardener's setup script and override ship as they are at the commit.
    # The picker, its catalog and AgentXDR's overlay (C5.3) ship as they are at the commit, too.
    for rel in (*CODEHARDENER_ASSETS, *AGENTXDR_ASSETS, *PICKER_ASSETS):
        name = rel.split("/")[-1]
        assert (release / name).read_bytes() == (world.repo / rel).read_bytes(), name
        assert f"  {name}\n" in (release / "SHA256SUMS").read_text(), name
    assert "busybox" in (release / "licences.md").read_text()
    assert "GPL-2.0-only" in (release / "licences.md").read_text()
    # Nothing was written into the tracked tree.
    assert git(world.repo, "status", "--porcelain") == ""


def test_the_build_is_one_bake_of_every_role_image_for_both_platforms(world):
    assert run(world, "preflight", "components", "build").returncode == 0
    bakes = [a for t, a in calls(world) if t == "docker" and a.startswith("buildx bake")]
    assert len(bakes) == 1
    for word in ("--file compose.yaml", "--load", "--set *.platform=linux/amd64",
                 "--set *.platform+=linux/arm64",
                 f"--set *.labels.org.opencontainers.image.version={VERSION}",
                 # Review round 2, finding 9: no attestation manifest goes into the image index,
                 # since no scan reads one.
                 "--provenance=false", "--sbom=false"):
        assert word in bakes[0], word
    assert bakes[0].endswith(" " + " ".join(ROLES.values()))
    assert "--push" not in bakes[0] and "registry" not in bakes[0]
    env = "\n".join(p.read_text() for p in world.stub.glob("env-docker-*.log"))
    for role, var in (("init", "BP_INIT_IMAGE"), ("python-services", "BP_PYTHON_SERVICES_IMAGE"),
                      ("node-services", "BP_NODE_SERVICES_IMAGE"),
                      ("workspace", "BP_WORKSPACE_IMAGE"), ("front", "BP_FRONT_IMAGE")):
        assert f"{var}={NAME}{role}:{VERSION}\n" in env
    assert [a for t, a in calls(world) if t == "stage"] == ["a2a-gateway", "event-router"]


def test_the_bake_builds_every_own_image_with_the_release_version(world):
    # compose.yaml passes BP_VERSION to every own image's build as its version argument, and
    # every own Dockerfile refuses an empty one: the bake must get the --version given, and
    # not a BP_VERSION the caller's shell happens to hold.
    assert run(world, "preflight", "components", "build",
               env={"BP_VERSION": "9.9.9"}).returncode == 0
    bakes = sorted(world.stub.glob("env-bake-*.log"))
    assert bakes, "the bake stub recorded no environment"
    for env_log in bakes:
        assert re.findall(r"^BP_VERSION=(.*)$", env_log.read_text(), re.M) == [VERSION]


def test_the_tests_step_runs_the_suite_natively_and_the_smoke_test_emulated(world):
    # A BP_VERSION in the caller's shell must not reach the suite either (review relver r1).
    assert run(world, "all", env={"BP_VERSION": "9.9.9"}).returncode == 0
    runs = [a for t, a in calls(world) if t == "pytest"]
    assert len(runs) == 2
    # Not `signin` (the 1.0.0 dry run of 2026-11-26): those fail by design without a sign-in.
    assert "-m container and not signin tests/container" in runs[0] and "test_lights" not in runs[0]
    assert "tests/container/test_lights.py::test_lights_all_green_after_setup" in runs[1]
    envs = sorted(world.stub.glob("env-pytest-*.log"), key=lambda p: p.stat().st_mtime_ns)
    platforms = [re.findall(r"^DOCKER_DEFAULT_PLATFORM=(.*)$", p.read_text(), re.M) for p in envs]
    native = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}[
        subprocess.run(["uname", "-m"], capture_output=True, text=True).stdout.strip()]
    other = "amd64" if native == "arm64" else "arm64"
    assert sorted(platforms, key=len) == [[], [f"linux/{other}"]]
    assert f"={NAME}init:{VERSION}\n" in envs[0].read_text()
    # Review of the follow-up, finding 2: the busybox scripts test runs the release's init
    # image, not the :dev one (tests/container/test_scripts_busybox.py reads this variable).
    for env_log in envs:
        assert f"BP_BUSYBOX_IMAGE={NAME}init:{VERSION}\n" in env_log.read_text()
    # The container harness reads BP_VERSION, else dev.env's development version, as the
    # version the images under test carry (tests/container/compose_harness.py, compose_env):
    # the suite must be told the release's.
    for env_log in envs:
        assert re.findall(r"^BP_VERSION=(.*)$", env_log.read_text(), re.M) == [VERSION]
    notes = (world.work / "release" / "notes.md").read_text()
    assert f"linux/{native} (native)" in notes and f"linux/{other} (emulated)" in notes
    # The release page says what changed: the version's own section of CHANGELOG.md, before the
    # install steps, and nothing of the sections around it.
    changed = notes.split("## What changed\n", 1)[1].split("\n## Install\n", 1)[0]
    assert changed.strip() == ("Released 2026-12-25.\n\n### Fixed\n\n- A fault that people saw.")


def native_and_other() -> tuple[str, str]:
    native = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}[
        subprocess.run(["uname", "-m"], capture_output=True, text=True).stdout.strip()]
    return native, "amd64" if native == "arm64" else "arm64"


def vendor_refs() -> list[str]:
    proc = lib("vendor-images", str(ROOT / "compose.yaml"))
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.split()


def test_the_tests_step_fetches_the_vendor_images_for_both_platforms_first(world):
    # The 1.0.0 dry run of 2026-11-27: the amd64 smoke test found qdrant's digest in the local
    # store, for arm64 only, and the harness never pulls. Each vendor image is fetched by digest
    # for each platform the step tests, before either pytest run starts.
    assert run(world, "all").returncode == 0
    world_calls = calls(world)
    native, other = native_and_other()
    pulls = [a for t, a in world_calls if t == "docker" and a.startswith("pull ")]
    refs = vendor_refs()
    assert pulls == [f"pull --quiet --platform linux/{arch} {ref}"
                     for arch in (native, other) for ref in refs]
    order = [t if t == "pytest" else a.split()[0] for t, a in world_calls
             if t == "pytest" or (t == "docker" and a.startswith("pull "))]
    assert order == ["pull"] * (2 * len(refs)) + ["pytest", "pytest"]


@pytest.mark.parametrize("which", ["native", "other"])
def test_a_vendor_image_that_cannot_be_fetched_stops_the_tests(world, which):
    native, other = native_and_other()
    arch = native if which == "native" else other
    (world.stub / "pull-fails-on").write_text(f"linux/{arch} qdrant/")
    proc = run(world, "all")
    assert proc.returncode == 1
    assert re.search(rf"The vendor image qdrant/\S+ could not be fetched for linux/{arch}; "
                     r"nothing was published\.", proc.stderr)
    assert [a for t, a in calls(world) if t == "pytest"] == []
    assert not (world.work / "passed" / "tests").exists() and published(world) == []


def test_the_vendor_images_are_compose_yamls_stores_and_converter_each_by_digest():
    """The three stores, and (G6) markdown-for-agents' own release image, the converter of
    a2a-gateway's page-read route."""
    refs = vendor_refs()
    assert [r.split(":", 1)[0] for r in refs] == [
        "pgvector/pgvector", "qdrant/qdrant", "valkey/valkey",
        "ghcr.io/bulletproofsoftwareai/bulletproof-markdown-for-agents"]
    assert all(re.fullmatch(r"[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}", r) for r in refs)


@pytest.mark.parametrize("line, why", [
    ("    image: qdrant/qdrant:v1.20.0", "is not pinned"),
    ("    image: qdrant/qdrant@sha256:" + "a" * 64, "is not pinned"),
    ("    image: qdrant/qdrant:v1.20.0@sha256:" + "a" * 63, "is not pinned"),
    ("    image: ${BP_OTHER_IMAGE:?set it}", "BP_OTHER_IMAGE is not an own-image variable"),
    ("    image: ${BP_INIT_IMAGE:-busybox}", "is not pinned"),
    ("    image: \"qdrant/qdrant:v1.20.0@sha256:" + "a" * 64 + "\"", "is not pinned"),
    ("    image: qdrant/qdrant:v1.20.0@sha256:" + "a" * 64 + " # a comment", "is not pinned"),
])
def test_vendor_images_refuses_an_unpinned_or_unknown_image(tmp_path, line, why):
    # Refused, never skipped: a skipped image would go untested on the emulated platform.
    compose = tmp_path / "compose.yaml"
    text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    compose.write_text(text + f"  extra:\n{line}\n", encoding="utf-8")
    proc = lib("vendor-images", str(compose))
    assert proc.returncode == 1 and why in proc.stderr and proc.stdout == ""


def test_vendor_images_reads_x_blocks_too_and_lists_each_once(tmp_path):
    compose = tmp_path / "compose.yaml"
    merged = "busybox/busybox:1.37@sha256:" + "b" * 64
    twice = "valkey/valkey:8@sha256:" + "c" * 64
    compose.write_text(f"x-base: &base\n  image: {merged}\nservices:\n  a:\n    <<: *base\n"
                       f"  b:\n    image: {twice}\n  d:\n    image: {twice}\n"
                       f"  c:\n    image: ${{BP_INIT_IMAGE:?x}}\n", encoding="utf-8")
    proc = lib("vendor-images", str(compose))
    assert proc.returncode == 0 and proc.stdout.split() == [merged, twice]


def test_an_unpinned_vendor_image_stops_the_tests_before_any_pull(world):
    compose = world.repo / "compose.yaml"
    compose.write_text(compose.read_text(encoding="utf-8") + "  extra:\n    image: qdrant/qdrant:v1\n",
                       encoding="utf-8")
    git(world.repo, "commit", "-q", "-am", "an unpinned vendor image")
    git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    proc = run(world, "all")
    assert proc.returncode == 1
    assert "The vendor images could not be read from compose.yaml; nothing was published." in proc.stderr
    assert "is not pinned" in proc.stderr
    assert [a for t, a in calls(world) if t == "pytest" or a.startswith("pull ")] == []
    assert not (world.work / "passed" / "tests").exists() and published(world) == []


def test_vendor_images_refuses_a_file_with_none(tmp_path):
    compose = tmp_path / "compose.yaml"
    compose.write_text("services:\n  c:\n    image: ${BP_INIT_IMAGE:?x}\n", encoding="utf-8")
    proc = lib("vendor-images", str(compose))
    assert proc.returncode == 1 and "names no vendor image" in proc.stderr


# --- preflight --------------------------------------------------------------------------------

@pytest.mark.parametrize("version", ["", "1.2", "v1.2.3", "1.2.3-rc1", "01.2.3", "1.2.3.4",
                                     "1.2.x", "1.2.3\n4.5.6", " 1.2.3", "latest"])
def test_a_missing_or_malformed_version_is_refused_before_anything_runs(world, version):
    proc = run(world, "all", version=version)
    assert proc.returncode == 2 and "X.Y.Z" in proc.stderr
    assert calls(world) == []


def test_no_version_at_all_is_a_usage_error(world):
    proc = run(world, "all", version=None)
    assert proc.returncode == 2 and calls(world) == []


def test_an_unknown_step_or_option_is_a_usage_error(world):
    for args in (["everything"], ["--skip-tests", "all"], ["--skip", "risk", "all"], []):
        proc = run(world, *args)
        assert proc.returncode == 2, args
    assert calls(world) == []


def test_a_dirty_tree_is_refused(world):
    (world.repo / "untracked.txt").write_text("x\n")
    proc = run(world, "all")
    assert proc.returncode == 1 and "uncommitted or untracked" in proc.stderr
    assert not any(a.startswith("buildx bake") for _, a in calls(world))


@pytest.mark.parametrize("changelog", [
    None,                                                          # no file
    "# Changelog\n\n## Unreleased\n\n- x\n",                     # the version has no section
    f"# Changelog\n\n## {VERSION}\n\n- x\n",                      # no date
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n## 1.2.2 - 2026-12-01\n\n- x\n",  # empty
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n### Fixed\n",   # only a heading
    f"# Changelog\n\n## {VERSION}0 - 2026-12-25\n\n- x\n",        # another version
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n- x\n\n## {VERSION} - 2026-12-26\n\n- y\n",  # twice
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n- x\n\n## {VERSION}\n\n- y\n",  # dated and undated
    f"# Changelog\n\n## [{VERSION}]\n\n- y\n\n## {VERSION} - 2026-12-25\n\n- x\n",  # the same, in brackets
    f"# Changelog\n\n## {VERSION} - 2026-99-99\n\n- x\n",     # no such day
    f"# Changelog\n\n## {VERSION} - 2026-02-29\n\n- x\n",     # not a leap year
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n<!-- to be\nwritten -->\n",  # only a comment
    f"# Changelog\n\n```\n## {VERSION} - 2026-12-25\n\n- x\n```\n",  # only an example in a code block
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n- x\n\n```\ny\n",  # a code block that never ends
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n- x\n\n  ```\n  y\n",  # the same, in a list
    f"# Changelog\n\n## {VERSION} - 2026-12-25\n\n- x\n\n<!-- y\n\n## 1.2.2 - 2026-12-01\n\n- z\n",  # a comment that never ends
    f"# Changelog\n\n<!--\n## {VERSION} - 2026-12-25\n\n- x\n-->\n",  # only in a comment
    f"# Changelog\n\n## {VERSION} upgrade notes\n\n- x\n",  # only another heading that names it
])
def test_a_version_without_its_changelog_section_is_refused_before_the_build(world, changelog):
    path = world.repo / "CHANGELOG.md"
    path.unlink() if changelog is None else path.write_text(changelog)
    git(world.repo, "add", "--all")
    git(world.repo, "commit", "-q", "-m", "changelog")
    git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    proc = run(world, "all")
    assert proc.returncode == 1 and "CHANGELOG.md" in proc.stderr
    assert not any(a.startswith("buildx bake") for _, a in calls(world))


@pytest.mark.parametrize("fence, inner", [("```", ""), ("~~~", "```\n"), ("````md", "```\n")])
def test_a_heading_in_a_code_block_does_not_end_the_changelog_section(tmp_path, fence, inner):
    path = tmp_path / "CHANGELOG.md"
    block = f"{fence}\n{inner}## not a heading\n## {VERSION}\n{fence.removesuffix('md')}\n"
    path.write_text(f"## {VERSION} - 2026-12-25\n\n- x\n\n{block}\n- last\n\n## 1.2.2 - 2026-12-01\n\n- old\n")
    proc = lib("changelog", str(path), VERSION)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"Released 2026-12-25.\n\n- x\n\n{block}\n- last\n"


@pytest.mark.parametrize("second", [
    f"{VERSION} - 2026-12-26", VERSION, f"[{VERSION}]", f"v{VERSION}", f"{VERSION} (2026-12-26)",
    f"{VERSION} 2026-12-26", f"{VERSION}: 2026-12-26", f"[{VERSION}](https://example.invalid) - 2026-12-26",
    f"{VERSION} released 2026-12-26", f"{VERSION} Unreleased", f"{VERSION} - Unreleased", f"{VERSION} ##",
])
def test_a_second_section_of_the_version_is_refused_in_every_form(tmp_path, second):
    path = tmp_path / "CHANGELOG.md"
    path.write_text(f"## {VERSION} - 2026-12-25\n\n- x\n\n## {second}\n\n- y\n")
    proc = lib("changelog", str(path), VERSION)
    assert proc.returncode == 1 and f"2 section(s) of {VERSION}" in proc.stderr, proc.stdout


@pytest.mark.parametrize("spaces", [1, 3])
def test_a_heading_with_spaces_before_it_counts(tmp_path, spaces):
    path, indent = tmp_path / "CHANGELOG.md", " " * spaces
    path.write_text(f"## {VERSION} - 2026-12-25\n\n- x\n\n{indent}## {VERSION}\n\n- y\n")
    proc = lib("changelog", str(path), VERSION)
    assert proc.returncode == 1 and f"2 section(s) of {VERSION}" in proc.stderr, proc.stdout
    path.write_text(f"## {VERSION} - 2026-12-25\n\n- x\n\n{indent}## 1.2.2 - 2026-12-01\n\n- old\n")
    proc = lib("changelog", str(path), VERSION)
    assert (proc.returncode, proc.stdout) == (0, "Released 2026-12-25.\n\n- x\n"), proc.stderr
    path.write_text(f"{indent}## {VERSION} - 2026-12-25\n\n- x\n\n##\t1.2.2 - 2026-12-01\n\n- old\n")
    proc = lib("changelog", str(path), VERSION)   # the only one has the spaces; a tab after ##
    assert (proc.returncode, proc.stdout) == (0, "Released 2026-12-25.\n\n- x\n"), proc.stderr
    path.write_text(f"## {VERSION} - 2026-12-25\n\n- x\n\n    ## {VERSION}\n")   # four: code
    assert lib("changelog", str(path), VERSION).returncode == 0


@pytest.mark.parametrize("inner", [
    f"<!--\n## {VERSION} - 2026-12-24\n\n## 1.2.2\n-->",         # a commented-out draft
    f"<!-- a draft\n```\n## {VERSION}\n-->",                     # a fence in a comment is text
    "- how to write it:\n\n      ```\n      a literal line",      # indented code in a list item
    "Text.\n\n    ```\n    a literal line",                       # indented code
    "```\n    ```\n<!--\n## not a heading\n```",                 # neither ends or opens in a block
    f"- a\n  - b\n\n    ```\n    ## {VERSION}\n    ```",         # a real block, two lists deep
    f"- ```\n  ## {VERSION}\n  ```",                             # a block on the item's own line
], ids=["comment", "fence-in-comment", "indented-in-list", "indented", "in-a-block", "nested-list",
        "on-the-marker-line"])
def test_what_github_does_not_show_as_a_heading_or_a_block_is_not_one(tmp_path, inner):
    path = tmp_path / "CHANGELOG.md"
    path.write_text(f"## {VERSION} - 2026-12-25\n\n- x\n\n{inner}\n\n- last\n\n"
                    "## 1.2.2 - 2026-12-01\n\n- old\n")
    proc = lib("changelog", str(path), VERSION)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"Released 2026-12-25.\n\n- x\n\n{inner}\n\n- last\n"


def test_another_heading_that_names_the_version_is_no_second_section(tmp_path):
    path = tmp_path / "CHANGELOG.md"
    path.write_text(f"## {VERSION} - 2026-12-25\n\n- x\n\n## {VERSION} upgrade notes\n\n- y\n")
    proc = lib("changelog", str(path), VERSION)
    assert (proc.returncode, proc.stdout) == (0, "Released 2026-12-25.\n\n- x\n"), proc.stderr


def test_a_commit_that_is_not_on_main_is_refused(world):
    (world.repo / "more.txt").write_text("x\n")
    git(world.repo, "add", "more.txt")
    git(world.repo, "commit", "-q", "-m", "ahead of main")
    proc = run(world, "all")
    assert proc.returncode == 1 and "not a commit of origin/main" in proc.stderr
    assert not any(a.startswith("buildx bake") for _, a in calls(world))


def test_a_version_whose_tag_points_elsewhere_is_refused(world):
    first = git(world.repo, "rev-parse", "HEAD")
    (world.repo / "more.txt").write_text("x\n")
    git(world.repo, "add", "more.txt")
    git(world.repo, "commit", "-q", "-m", "next")
    git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(world.repo, "update-ref", f"refs/tags/v{VERSION}", first)
    proc = run(world, "all")
    assert proc.returncode == 1 and f"v{VERSION} already exists" in proc.stderr


@pytest.mark.parametrize("tool", ["docker", "trivy", "gitleaks", "syft", "cosign", "gh"])
def test_a_missing_tool_is_refused(world, tool):
    (world.bin / tool).unlink()
    proc = run(world, "all")
    assert proc.returncode == 1 and f"{tool} is not installed" in proc.stderr
    assert not any(a.startswith("buildx bake") for _, a in calls(world))


def test_a_tool_older_than_its_pinned_minimum_is_refused(world):
    (world.stub / "docker-version").write_text("Docker version 28.5.1, build 1\n")
    proc = run(world, "all")
    assert proc.returncode == 1 and "docker 28.5.1 is older than the minimum 29.0.0" in proc.stderr


def test_the_pinned_minimums_are_exact(world):
    found = dict(re.findall(r"^MIN_([A-Z0-9]+)=([0-9.]+)$", SCRIPT.read_text(), re.M))
    assert found == {"DOCKER": "29.0.0", "BUILDX": "0.38.1", "TRIVY": "0.69.1",
                     "GITLEAKS": "8.30.1", "SYFT": "1.0.0", "COSIGN": "2.0.0", "GH": "2.103.3",
                     "PYTHON": "3.11.0"}


def test_an_image_store_without_manifest_lists_is_refused(world):
    (world.stub / "docker-info").write_text("[[Backing Filesystem extfs]]\n")
    proc = run(world, "all")
    assert proc.returncode == 1 and "containerd image store" in proc.stderr


# --- Task 9.2: every check blocks on a planted fault ------------------------------------------

@pytest.mark.parametrize("planted", [
    b"token: changeme-governance-key\n",                       # a long value, anywhere in a line
    b"x" * 40 + b"dev-secret-change-in-production" + b"y" * 9,  # inside a binary blob
    b"admin_password = admin\n",                               # a generic word as a secret's value
    b'secret: "changeme"\n',
    b"password\n",                                             # a generic word as a whole line
])
@pytest.mark.parametrize("arch", [None, "amd64"])
def test_pipeline_blocks_on_planted_placeholder(world, planted, arch):
    replant(world, "python-services", {"srv/app/config": planted}, arch=arch)
    proc = publish_run(world)
    assert_blocked(world, proc, "placeholder")
    assert "python-services" in proc.stderr and "srv/app/config" in proc.stderr
    assert not (world.work / "passed" / "placeholders").exists()


def plant_in_export(world, text: str) -> None:
    """A file in one exported filesystem of the checked world, as if the image held it."""
    target = world.work / "rootfs" / "front" / "amd64" / "srv" / "app" / "settings"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


@pytest.mark.parametrize("blob", [
    # libc.so.6's own bytes around the string that GNU grep matched in the hosted re-check of
    # v1.0.0 (run 46154177310): a NUL-separated "password", which GNU grep reads as a whole
    # line and so as the E:9 pattern. The Mac's grep reads it as one binary line and does not.
    b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 24 + b"\x00password\x00getpwnam\x00",
    b"\x00memory\x00",
    b"\x00\x00changeme\x00\x00",
    b"\x00" + b"changeme-governance-key" + b"\x00",
])
def test_the_placeholder_scan_skips_binary_files(checked, blob):
    """The owner's ruling of 2026-11-28 ("Make the scan skip binary files"): a file with a NUL
    byte is not scanned for placeholders, with any grep. Before grep -I this failed under GNU
    grep (Linux) and passed under the Mac's grep."""
    target = checked.work / "rootfs" / "front" / "amd64" / "srv" / "app" / "settings.bin"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(blob)
    proc = run(checked, "placeholders")
    assert proc.returncode == 0, proc.stderr
    assert "settings.bin" not in proc.stderr


# Review round 1, finding 5: a short placeholder set as a value, where the value does not end
# the line. Each of these is a configuration that ships the placeholder as a secret.
@pytest.mark.parametrize("line", [
    '{"password": "changeme",\n',                   # a trailing comma
    '{"pw":"admin","u":1}\n',                       # minified JSON
    "pass: changeme  # default\n",                  # a trailing comment
    "<password>changeme</password>\n",              # an XML element
    "exec app --password=admin --x\n",              # a --flag=value
    "DB_PASSWORD='memory'; export DB_PASSWORD\n",
    "conn = connect(user='bp', password='password')\n",
    "<secretKey>admin</secretKey>\n",
    # Review round 2, finding 1: the six forms that passed the round-1 rules.
    "DATABASE_URL=postgresql://bp:changeme@db:5432/bp\n",   # a password in a URL
    "db:5432:*:bp:changeme\n",                              # a .pgpass line
    "requirepass changeme\n",                               # valkey/redis configuration
    "exec app --password changeme --x\n",                   # --flag VALUE
    "Authorization: Bearer memory\n",                       # an HTTP header
    "  changeme\n",                                         # an indented YAML value
    # and a few neighbours of those forms
    "SECRET_KEY admin\n",
    "Authorization: Basic changeme\n",
    "redis://:admin@valkey:6379/0\n",
    "\tpassword\n",
    # Review of the follow-up, finding 1: a secret-like key, a space, then the value.
    "ALTER ROLE bp LOGIN PASSWORD 'changeme';\n",          # SQL
    "machine db.example login bp password changeme\n",     # .netrc
    "masterauth changeme\n",                               # valkey replication
])
def test_a_short_placeholder_set_as_a_secret_mid_line_blocks(checked, line):
    plant_in_export(checked, line)
    proc = run(checked, "placeholders")
    assert proc.returncode == 1 and "placeholder value in front (amd64): 'srv/app/settings'" \
        in proc.stderr


# Look-alikes that are not a placeholder secret, several of them from this repo's own home app,
# which ships in an image: they must pass, or no release could ever be cut.
@pytest.mark.parametrize("line", [
    '<input id="password" name="password" type="password" autocomplete="current-password">\n',
    '<label for="password">Admin password</label>\n',
    'ACCOUNT = "admin"\n',
    'ADMIN_FILE = "admin.json"\n',
    'conn = Connection(user="bp_health", password=password, host=host, port=port,\n',
    'if form["step"] == "password":\n',
    "mode=administrator\n",
    "mode = admin\n",                               # a role, not a secret
    "key: changemeplease\n",
    'token = "memory-cache"\n',
    "The admin sets a password; memory is cheap.\n",
    "https://admin.example.org:8443/path\n",                 # a host, not a password in a URL
    "postgresql://bp:changemeplease@db/bp\n",
    "a:b:c:d:administrator\n",
    "--password-file /run/secrets/pw\n",
    "Bearer memorystore\n",
    "  - admin_tools\n",
    "valkey password\n",                      # init's secrets table: a service and a name
    # Review of the follow-up, finding 6: Bearer and Basic count only in an Authorization header.
    "A basic memory cache for small sites.\n",
    "Send it as Bearer memory, then retry.\n",
    "BASIC ADMIN GUIDE\n",
    'return f"ALTER ROLE {ROLE} {CLAUSE} PASSWORD {literal(verifier)}"\n',  # pg-health-role
])
def test_a_short_placeholder_word_that_is_not_a_secret_value_passes(checked, line):
    plant_in_export(checked, line)
    proc = run(checked, "placeholders")
    assert proc.returncode == 0, proc.stderr


def test_the_placeholder_scan_passes_on_this_repos_own_image_sources(checked):
    # Everything the repo puts into its images, planted as one export: no false positive.
    root = checked.work / "rootfs" / "front" / "amd64" / "srv" / "repo"
    for tree in ("home", "images"):
        shutil.copytree(ROOT / tree, root / tree, ignore=shutil.ignore_patterns(
            "placeholders.txt", "__pycache__"))
    proc = run(checked, "placeholders")
    assert proc.returncode == 0, proc.stderr


def test_a_changed_copy_of_the_placeholder_list_is_not_excused(world):
    replant(world, "init", {"opt/bp/etc/placeholders.txt": b"changeme-governance-key\n"})
    assert_blocked(world, publish_run(world), "placeholder")


def test_the_placeholder_scan_refuses_an_empty_or_unsafe_list(world):
    assert run(world, "preflight", "components", "build", "export").returncode == 0
    PLACEHOLDERS_IN(world.repo).write_text("# nothing\n")
    proc = run(world, "placeholders")
    assert proc.returncode == 1 and "no values" in proc.stderr
    PLACEHOLDERS_IN(world.repo).write_text("a.*b\n")
    proc = run(world, "placeholders")
    assert proc.returncode == 1 and "cannot be scanned for safely" in proc.stderr


def test_pipeline_blocks_on_a_fixable_high_or_critical_finding(world):
    (world.stub / "trivy.json").write_text(trivy_report(vulns=2))
    proc = publish_run(world)
    assert_blocked(world, proc, "image-risk")
    assert "CVE-2026-0" in proc.stdout + proc.stderr


def test_pipeline_blocks_when_the_risk_scan_saw_no_operating_system(world):
    (world.stub / "trivy.json").write_text(trivy_report(os_found=False))
    assert_blocked(world, publish_run(world), "image-risk")


def test_pipeline_blocks_when_the_risk_scanner_fails(world):
    (world.stub / "trivy-exit").write_text("3\n")
    assert_blocked(world, publish_run(world), "image-risk")


def test_pipeline_blocks_on_a_gitleaks_finding(world):
    (world.stub / "gitleaks-exit").write_text("1\n")
    assert_blocked(world, publish_run(world), "gitleaks")


def test_a_gitleaks_error_is_a_failed_scan_not_a_finding(world):
    """gitleaks exits 1 on its own errors (no report is written): the step says so, and the
    allow list is never consulted."""
    (world.stub / "gitleaks-exit").write_text("1\n")
    assert_blocked(world, publish_run(world), "gitleaks could not scan init (amd64) (exit 1)")


def gitleaks_finding(path: str, rule: str = "generic-api-key", line: int = 1) -> str:
    return json.dumps([{"RuleID": rule, "File": f"@ROOT@/{path}", "StartLine": line,
                        "Secret": "REDACTED", "Match": "key=REDACTED"}])


def test_a_finding_the_allow_list_does_not_name_stops_the_release(world):
    (world.stub / "gitleaks-report").write_text(gitleaks_finding("opt/bp/front/app.js"))
    (world.stub / "gitleaks-exit").write_text("3\n")
    proc = publish_run(world)
    assert_blocked(world, proc, "that build/gitleaks-allow.lock does not accept")
    assert "finding: 'generic-api-key' 'opt/bp/front/app.js':1 (no entry in the allow list)" in proc.stderr
    assert "REDACTED" not in proc.stderr and "key=" not in proc.stderr


def test_the_staging_runs_under_umask_022(world):
    """The script's own umask 077 never reaches a staged component (the 2026-11-25 dry run
    shipped memory's package.json as root's alone, and memory-setup could not start)."""
    proc = run(world, "preflight", "components")
    assert proc.returncode == 0, proc.stderr
    assert (world.stub / "stage-umask.log").read_text().split() == ["0o22", "0o22"]


def test_a_staged_file_others_cannot_read_stops_the_release(world):
    (world.stub / "stage-mode").write_text("600\n")
    proc = run(world, "preflight", "components")
    assert proc.returncode == 1, proc.stderr
    assert ("The staged component a2a-gateway holds .build/components/a2a-gateway/src/package.json, "
            "which the image's service users could not read." in proc.stderr), proc.stderr


@pytest.mark.parametrize("where", ["content", "file name"])
def test_pipeline_blocks_on_a_personal_data_match_and_prints_no_match(world, where):
    hit = "private-host-" + "4711"
    extra = ({"srv/app/notes": f"see {hit} for details\n".encode()} if where == "content"
             else {f"srv/{hit}/notes": b"nothing\n"})
    replant(world, "front", extra)
    proc = publish_run(world)
    assert_blocked(world, proc, "personal-data")
    # Neither the pattern nor the matched text reaches the log; a file name that matches is
    # itself a match, so only a count is printed for those.
    assert hit not in proc.stdout + proc.stderr
    assert "private-host-[0-9]+" not in proc.stdout + proc.stderr


def test_the_personal_data_scan_refuses_to_run_without_its_patterns(world):
    proc = run(world, "all", patterns=False)
    assert proc.returncode == 1 and "personal-data" in proc.stderr and "outside" in proc.stderr
    assert published(world) == [] and "Dry run" not in proc.stdout
    world.patterns.write_text("# only a comment\n\n")
    proc = run(world, "all")
    assert proc.returncode == 1 and "holds no pattern" in proc.stderr
    proc = run(world, "all", "--patterns", str(world.tmp / "outside" / "missing"), patterns=False)
    assert proc.returncode == 1 and "cannot be read" in proc.stderr


def test_the_personal_data_patterns_may_come_from_the_environment(world):
    proc = run(world, "all", patterns=False, env={"BP_SCRUB_PATTERNS": str(world.patterns)})
    assert proc.returncode == 0, proc.stderr


def test_personal_data_patterns_inside_the_repo_are_refused(world):
    inside = world.repo / ".build" / "patterns"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_text("private-host-[0-9]+\n")
    inside.chmod(0o600)
    proc = run(world, "all", "--patterns", str(inside), patterns=False)
    assert proc.returncode == 1 and "inside this repository" in proc.stderr
    assert "scrub" not in code().replace("BP_SCRUB_PATTERNS", "").lower()  # no default path


def test_a_path_name_listing_that_fails_part_way_stops_the_personal_data_scan(checked):
    # Review round 1, finding 9: find lists some names, then fails (an unreadable folder).
    (checked.bin / "find").unlink()
    stub(checked.bin / "find", f'"{shutil.which("find")}" "$@"\n'
                               '[ "${1-}" = . ] && exit 3\nexit 0\n')
    proc = run(checked, "personal")
    assert proc.returncode == 1 and "could not read the path names" in proc.stderr
    assert not (checked.work / "passed" / "personal").exists()


def test_pipeline_blocks_on_an_sbom_without_packages(world):
    (world.stub / "sbom.json").write_text(sbom(packages=0))
    proc = publish_run(world)
    assert_blocked(world, proc, "The SBOM of init (amd64) lists no package")
    assert not (world.work / "passed" / "sbom").exists()


def test_a_pattern_that_is_not_a_regular_expression_stops_the_scan(world):
    world.patterns.write_text("private-host-[0-9\n")
    proc = publish_run(world)
    assert_blocked(world, proc, "not a valid extended regular expression")
    assert "private-host" not in proc.stdout + proc.stderr


def test_the_runtime_s_device_nodes_are_skipped_and_a_file_under_dev_is_still_scanned(world):
    """Every planted filesystem holds docker export's four character devices: the pipeline
    unpacks it as a user who may not create them, and the device entries are not there. A
    regular file under dev/ is unpacked and scanned like any other."""
    assert run(world, "preflight", "components", "build", "export").returncode == 0
    dev = world.work / "rootfs" / "init" / "amd64" / "dev"
    assert not any((dev / name.split("/", 1)[1]).exists() for name in DEVICE_NODES)
    replant(world, "front", {"dev/notes": b"see private-host-4711 for details\n"})
    proc = publish_run(world)
    assert_blocked(world, proc, "personal-data")
    assert (world.work / "rootfs" / "front" / "amd64" / "dev" / "notes").is_file()


HIT = "see private-host-4711 for details\n".encode()


@pytest.mark.parametrize("device", ["usr*", "x *usr*", "usr", "*"])
def test_a_device_whose_name_is_a_pattern_cannot_hide_other_files(world, device):
    """Review pr113 r1 (High): devices are dropped by entry type, never by a pattern made from
    a name, so a device the image names "usr*" (or "*") does not take usr/ out of the scans."""
    replant(world, "front", {"usr/share/planted": HIT}, devices={device: (1, 3)})
    proc = publish_run(world)
    assert_blocked(world, proc, "personal-data")
    assert (world.work / "rootfs" / "front" / "amd64" / "usr" / "share" / "planted").is_file()


def test_a_regular_file_whose_path_ends_like_a_device_is_still_scanned(world):
    """Review pr113 r1 (Medium): opt/dev/null, a regular file, is not dev/null the device."""
    replant(world, "front", {"opt/dev/null": HIT})
    proc = publish_run(world)
    assert_blocked(world, proc, "personal-data")
    assert (world.work / "rootfs" / "front" / "amd64" / "opt" / "dev" / "null").is_file()


def test_a_hard_link_to_a_device_is_dropped_with_it(world):
    """Review pr113 r1 (Low): a hard link to a dropped device would fail the unpack."""
    replant(world, "front", {}, device_links={"usr/lib/null-link": "dev/null"})
    assert run(world, "preflight", "components", "build", "export").returncode == 0
    assert not (world.work / "rootfs" / "front" / "amd64" / "usr" / "lib" / "null-link").exists()


@pytest.mark.parametrize("damage", ["junk-header", "truncated"])
def test_a_damaged_export_fails_the_step_and_is_never_scanned_in_part(world, damage):
    """Review pr113 r2 (Medium): tarfile stops quietly at a damaged header after the first
    member; the step must fail closed, as tar -xf of the raw export did."""
    path = world.stub / "rootfs-front.tar"
    data = path.read_bytes()
    with tarfile.open(path) as tar:
        # Near the end, so enough files are left for check_rootfs: only the damage can stop it.
        cut = [m.offset for m in tar.getmembers()][-2]
    data = data[:cut] + (b"X" * 512 + data[cut:] if damage == "junk-header" else b"")
    path.write_bytes(data)
    proc = run(world, "preflight", "components", "build", "export")
    assert proc.returncode == 1 and "front (" in proc.stderr, proc.stderr


def test_strip_devices_refuses_data_after_the_last_member(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("release_lib", ROOT / "build" / "release_lib.py")
    lib = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lib)
    src = tmp_path / "in.tar"
    rootfs_tar(src, "front")
    data = src.read_bytes()
    with tarfile.open(src) as tar:
        cut = [m.offset for m in tar.getmembers()][2]
    src.write_bytes(data[:cut] + b"X" * 512 + data[cut:])
    assert lib.main(["strip-devices", str(src), str(tmp_path / "out.tar")]) == 2


def test_a_fifo_is_kept(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("release_lib", ROOT / "build" / "release_lib.py")
    lib = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lib)
    src, dst = tmp_path / "in.tar", tmp_path / "out.tar"
    with tarfile.open(src, "w") as tar:
        info = tarfile.TarInfo("run/fifo")
        info.type = tarfile.FIFOTYPE
        tar.addfile(info)
    assert lib.main(["strip-devices", str(src), str(dst)]) == 0
    with tarfile.open(dst) as tar:
        assert [m.name for m in tar] == ["run/fifo"]


def test_strip_devices_copies_every_other_member_and_counts_the_dropped(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("release_lib", ROOT / "build" / "release_lib.py")
    lib = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lib)
    src, dst = tmp_path / "in.tar", tmp_path / "out.tar"
    rootfs_tar(src, "front", {"dev/notes": b"x\n", "opt/dev/null": b"y\n"},
               devices={"usr*": (1, 3)}, device_links={"usr/lib/l": "dev/zero"})
    assert lib.main(["strip-devices", str(src), str(dst)]) == 0
    with tarfile.open(src) as a, tarfile.open(dst) as b:
        kept = {m.name for m in a if not m.isdev() and m.name != "usr/lib/l"}
        assert {m.name for m in b} == kept
        assert not any(m.isdev() for m in b)
        assert b.extractfile("opt/dev/null").read() == b"y\n"


def test_pipeline_blocks_on_an_export_with_no_files(world):
    replant(world, "workspace", {}, arch="arm64", files=0)
    proc = publish_run(world)
    assert_blocked(world, proc, "workspace (arm64)")
    assert "too few files" in proc.stderr


def test_a_check_refuses_a_filesystem_that_is_not_of_the_images_just_built(world):
    assert run(world, "all").returncode == 0
    (world.work / "rootfs" / "front" / "amd64.digest").write_text("sha256:" + "0" * 64 + "\n")
    for step in ("risk", "gitleaks", "placeholders", "personal", "sbom"):
        proc = run(world, step)
        assert proc.returncode == 1 and "front (amd64)" in proc.stderr, step
    shutil.rmtree(world.work / "rootfs" / "init" / "arm64")
    proc = run(world, "placeholders")
    assert proc.returncode == 1 and "init (arm64)" in proc.stderr


def test_pipeline_blocks_when_the_container_suite_fails(world):
    (world.stub / "pytest-exit").write_text("1\n")
    assert_blocked(world, publish_run(world), "container suite failed")


@pytest.mark.parametrize("report", [
    {GUARDS[0]: "pass"},                                    # the other guard test never ran
    {GUARDS[0]: "pass", GUARDS[1]: "fail"},
    {GUARDS[0]: "error", GUARDS[1]: "pass"},
    {GUARDS[0]: "pass", GUARDS[1]: "skip"},
    {},
])
def test_pipeline_blocks_while_a_release_guard_test_is_missing_or_failing(world, report):
    (world.stub / "junit.xml").write_text(junit(report))
    assert_blocked(world, publish_run(world), "release guard")


def test_pipeline_blocks_when_a_release_guard_test_is_gone_from_the_tree(world):
    (world.repo / "tests" / "container" / "test_gate.py").write_text("def test_other():\n    pass\n")
    git(world.repo, "commit", "-q", "-am", "guard removed")
    git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert_blocked(world, publish_run(world), "release guard")


def test_pipeline_blocks_when_the_smoke_test_did_not_pass(world):
    (world.stub / "junit-smoke.xml").write_text(junit({"test_lights_all_green_after_setup": "skip"}))
    assert_blocked(world, publish_run(world), "smoke test")


def test_a_build_without_a_digest_for_every_role_stops_the_run(world):
    (world.stub / "metadata.json").write_text(json.dumps(
        {"init": {"containerimage.digest": DIGEST["init"]}}))
    assert_blocked(world, publish_run(world), "digest")


# --- the publish step -------------------------------------------------------------------------

@pytest.mark.parametrize("args", [[], ["--publish"], ["--confirm-publish", f"v{VERSION}"]])
def test_without_both_the_flag_and_the_confirmation_nothing_is_published(checked, args):
    proc = run(checked, *args, "publish", env=signing(checked))
    assert proc.returncode == 0, proc.stderr
    assert published(checked) == []
    assert "Dry run: nothing was pushed, signed or uploaded." in proc.stdout


@pytest.mark.parametrize("confirm", ["1.2.3", "v1.2.4", "V1.2.3", "yes", "", "v1.2.3 "])
def test_a_confirmation_that_does_not_name_the_version_stops_before_anything_runs(world, confirm):
    proc = run(world, "--publish", "--confirm-publish", confirm, "all", env=signing(world))
    assert proc.returncode == 2 and f"v{VERSION}" in proc.stderr
    assert calls(world) == []


def test_publish_with_both_pushes_signs_by_digest_and_drafts_the_release(world):
    proc = publish_run(world)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    done = published(world)
    expected = [("docker", f"push {NAME}{role}:{VERSION}") for role in ROLES]
    expected += [("docker", "buildx imagetools inspect --format {{json .Manifest}} "
                            f"{NAME}{role}:{VERSION}") for role in ROLES]
    expected += [("cosign", f"sign --yes --key {world.keys / 'release.key'} {NAME}{role}@{DIGEST[role]}")
                 for role in ROLES]
    expected += [("cosign", f"verify --key {world.keys / 'release.pub'} {NAME}{role}@{DIGEST[role]}")
                 for role in ROLES]
    assert done[:-1] == expected
    tool, args = done[-1]
    assert tool == "gh" and args.startswith(
        f"release create v{VERSION} --repo BulletproofSoftwareAI/bulletproofsoftware --draft "
        f"--target {git(world.repo, 'rev-parse', 'HEAD')} --title v{VERSION} --notes-file ")
    for asset in ("compose.yaml", "compose.yaml.sha256", "images.lock", "licences.md",
                  "SHA256SUMS", "sbom-front-amd64.spdx.json", "codehardener-setup.sh",
                  "codehardener.bps.yaml", "agentxdr.bps.yaml", "bulletproof-install.sh",
                  "catalog.json"):
        assert f"/release/{asset}" in args, asset
    assert args.endswith("/signing/cosign.pub")
    sums = (world.work / "release" / "SHA256SUMS").read_text()
    # compose.yaml, its checksum, images.lock, licences.md, notes.md, Code Hardener's setup script
    # and override (F2), AgentXDR's overlay (C5.3), the picker and its catalog, and one SBOM per
    # image and platform.
    assert len(sums.splitlines()) == 10 + len(ROLES) * len(ARCHES) and "  images.lock\n" in sums
    assert "latest" not in (world.stub / "calls.log").read_text()
    assert "Dry run" not in proc.stdout and "DRAFT release" in proc.stdout
    # No tag was made here: the tag appears when the owner publishes the draft.
    assert git(world.repo, "tag", "--list") == ""


def test_keyless_signing_names_the_identity_it_verifies(checked):
    env = {"BP_COSIGN_MODE": "keyless", "BP_COSIGN_IDENTITY": "owner@example.invalid",
           "BP_COSIGN_ISSUER": "https://issuer.example.invalid"}
    proc = run(checked, "--publish", "--confirm-publish", f"v{VERSION}", "publish", env=env)
    assert proc.returncode == 0, proc.stderr
    signs = [a for t, a in calls(checked) if t == "cosign" and a.startswith(("sign", "verify"))]
    assert signs[0] == f"sign --yes {NAME}init@{DIGEST['init']}"
    assert signs[len(ROLES)] == ("verify --certificate-identity owner@example.invalid "
                        f"--certificate-oidc-issuer https://issuer.example.invalid "
                        f"{NAME}init@{DIGEST['init']}")


@pytest.mark.parametrize("env, sentence", [
    ({}, "Signing is not configured"),
    ({"BP_COSIGN_MODE": "gpg"}, "Signing is not configured"),
    ({"BP_COSIGN_MODE": "key"}, "BP_COSIGN_KEY"),
    ({"BP_COSIGN_MODE": "key", "BP_COSIGN_KEY": "/nonexistent/release.key"}, "BP_COSIGN_KEY"),
    ({"BP_COSIGN_MODE": "keyless"}, "BP_COSIGN_IDENTITY"),
])
def test_signing_fails_with_one_sentence_until_the_owner_has_chosen(checked, env, sentence):
    proc = run(checked, "--publish", "--confirm-publish", f"v{VERSION}", "publish", env=env)
    assert proc.returncode == 1 and sentence in proc.stderr
    assert len([ln for ln in proc.stderr.splitlines() if ln.startswith("release.sh:")]) == 1
    assert published(checked) == []  # checked before the first push, not after it


def test_publish_stops_with_one_sentence_when_docker_has_no_stored_login(checked):
    (checked.home / ".docker" / "config.json").write_text(json.dumps({"auths": {}}))
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "no stored login for ghcr.io" in proc.stderr
    assert published(checked) == []
    (checked.home / ".docker" / "config.json").unlink()
    assert publish_run(checked, "publish").returncode == 1 and published(checked) == []


def test_publish_stops_with_one_sentence_when_gh_has_no_login(checked):
    (checked.stub / "gh-auth-exit").write_text("1\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "gh has no login" in proc.stderr
    assert [c for c in published(checked) if c[0] != "gh"] == []
    assert not any(a.startswith("release") for t, a in calls(checked) if t == "gh")


def test_a_registry_digest_that_differs_from_the_lock_stops_before_signing(checked):
    (checked.stub / "registry-front.json").write_text(json.dumps({"digest": "sha256:" + "f" * 64}))
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "front" in proc.stderr and "registry" in proc.stderr
    assert not any(t in ("cosign", "gh") and a.startswith(("sign", "release create"))
                   for t, a in calls(checked))


ALL_TAGS = " ".join(f"{NAME}{r}:{VERSION}" for r in ROLES)


BEFORE_WORKSPACE = list(ROLES)[:list(ROLES).index("workspace")]


def signed(roles) -> str:
    return " ".join(f"{NAME}{r}@{DIGEST[r]}" for r in roles)


def test_a_signing_failure_names_the_pushed_tags_and_the_signatures_made(checked):
    # Review of the follow-up, finding 5: the roles before workspace are signed, workspace fails.
    (checked.stub / "cosign-fails-on").write_text("workspace")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "cosign could not sign workspace" in proc.stderr
    assert f"already pushed: {ALL_TAGS}." in proc.stderr
    assert f"Already signed: {signed(BEFORE_WORKSPACE)}" in proc.stderr
    assert "No release was drafted" in proc.stderr and "Delete those tags and their" in proc.stderr


def test_a_signature_that_fails_to_verify_names_the_pushed_tags_and_every_signature(checked):
    (checked.stub / "cosign-exit").write_text("0\n")
    stub_verify_fails = checked.stub / "cosign-fails-on"
    stub_verify_fails.unlink(missing_ok=True)
    # Signing succeeds; then every verify fails.
    (checked.bin / "cosign").unlink()
    stub(checked.bin / "cosign", 'case "$1" in version) echo "v2.4.1";; sign) exit 0;; '
                                 'verify) exit 1;; *) exit 64;; esac\n', "cosign")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "does not verify" in proc.stderr
    assert f"already pushed: {ALL_TAGS}." in proc.stderr
    assert f"Already signed: {signed(ROLES)}" in proc.stderr


def test_a_draft_that_fails_says_it_may_exist_half_made(checked):
    (checked.stub / "gh-create-exit").write_text("1\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "draft release could not be created" in proc.stderr
    assert f"already pushed: {ALL_TAGS}." in proc.stderr
    assert f"Already signed: {signed(ROLES)}" in proc.stderr
    assert f"draft release v{VERSION} may have been made part of the way" in proc.stderr


def test_a_signature_that_does_not_verify_stops_before_the_release(checked):
    (checked.stub / "cosign-exit").write_text("1\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1
    assert not any(t == "gh" and a.startswith("release create") for t, a in calls(checked))


def test_the_publish_step_alone_is_refused_until_every_check_has_passed(world):
    proc = publish_run(world, "publish")
    assert proc.returncode == 1 and published(world) == []
    assert run(world, "preflight", "components", "build", "export").returncode == 0
    proc = publish_run(world, "publish")
    assert proc.returncode == 1 and "has not passed" in proc.stderr and published(world) == []


def test_publish_needs_the_pass_of_every_single_check(checked):
    passed = checked.work / "passed"
    assert sorted(p.name for p in passed.iterdir()) == sorted(CHECKS)
    for missing in CHECKS:
        kept = (passed / missing).read_text()
        for void in (None, "0" * 64 + "\n"):
            (passed / missing).unlink(missing_ok=True)
            if void:
                (passed / missing).write_text(void)
            proc = publish_run(checked, "publish")
            assert proc.returncode == 1 and f"'{missing}' has not passed" in proc.stderr
            assert published(checked) == []
        (passed / missing).write_text(kept)
    # With every pass back, the publish step alone goes through, and a second attempt after
    # a failure half-way finds the release files as they were checked.
    assert publish_run(checked, "publish").returncode == 0
    assert publish_run(checked, "publish").returncode == 0


def test_passes_do_not_carry_over_to_another_build(checked):
    # A rebuild, here one that yields other images: every earlier pass is void.
    other = {t: {"containerimage.digest": "sha256:" + "a" * 64} for t in ROLES.values()}
    (checked.stub / "metadata.json").write_text(json.dumps(other))
    assert run(checked, "build").returncode == 0
    assert not (checked.work / "passed").exists() and not (checked.work / "rootfs").exists()
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "has not passed" in proc.stderr and published(checked) == []


def test_passes_do_not_carry_over_to_another_commit(checked):
    (checked.repo / "more.txt").write_text("x\n")
    git(checked.repo, "add", "more.txt")
    git(checked.repo, "commit", "-q", "-m", "next")
    git(checked.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "has not passed" in proc.stderr and published(checked) == []


def test_publish_checks_the_tree_again(checked):
    (checked.repo / "untracked.txt").write_text("x\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "uncommitted or untracked" in proc.stderr
    assert published(checked) == []


def test_a_release_file_that_was_edited_after_the_checks_is_refused(checked):
    sbom_file = checked.work / "release" / "sbom-init-amd64.spdx.json"
    sbom_file.write_text(sbom_file.read_text() + "\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "changed after the checks" in proc.stderr
    assert published(checked) == []


def test_a_lock_that_was_edited_after_the_checks_is_refused(checked):
    lock = checked.work / "release" / "images.lock"
    lock.write_text(lock.read_text().replace(DIGEST["front"], "sha256:" + "b" * 64))
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "images.lock" in proc.stderr and published(checked) == []


# --- the release files carry no local path and no personal data (finding 2) -----------------

NPM_FILES = {
    "opt/bp/tool/node_modules/zod/package.json": b'{"name": "zod", "version": "4.6.7"}',
    "opt/bp/tool/node_modules/@scope/kit/package.json": b'{"name": "@scope/kit", "version": "1.2.3"}',
    "opt/bp/tool/node_modules/zod/node_modules/deep/package.json": b'{"name": "deep", "version": "0.1.0"}',
    # Not packages of their own: a folder inside a package, and one without a version.
    "opt/bp/tool/node_modules/zod/lib/package.json": b'{"name": "inner", "version": "9.9.9"}',
    "opt/bp/tool/node_modules/plain/package.json": b'{"type": "module"}',
}


def npm_sbom(*packages: tuple[str, str]) -> str:
    doc = json.loads(sbom())
    doc["packages"] += [{"SPDXID": f"SPDXRef-Package-npm-{i}", "name": n, "versionInfo": v,
                         "licenseDeclared": "MIT"} for i, (n, v) in enumerate(packages)]
    return json.dumps(doc)


def test_pipeline_blocks_on_an_sbom_that_leaves_out_npm_packages(world):
    """Up to v1.0.7 the SBOM of node-services listed none of its npm packages."""
    replant(world, "node-services", NPM_FILES)
    (world.stub / "sbom.json").write_text(npm_sbom(("zod", "4.6.6"), ("deep", "0.1.0")))
    proc = publish_run(world)
    assert_blocked(world, proc, "The SBOM of node-services (amd64) leaves out packages of the image")
    assert "not in the SBOM: zod 4.6.7" in proc.stderr       # another version does not count
    assert "not in the SBOM: @scope/kit 1.2.3" in proc.stderr
    assert "2 npm package(s) in the image are not in its SBOM" in proc.stderr
    assert "deep" not in proc.stderr and "inner" not in proc.stderr and "plain" not in proc.stderr
    assert not (world.work / "passed" / "sbom").exists()


def test_an_sbom_with_every_npm_package_passes(world):
    replant(world, "node-services", NPM_FILES)
    (world.stub / "sbom.json").write_text(
        npm_sbom(("zod", "4.6.7"), ("@scope/kit", "1.2.3"), ("deep", "0.1.0")))
    proc = run(world, "all")
    assert proc.returncode == 0, proc.stderr
    assert (world.work / "passed" / "sbom").exists()


def test_the_npm_check_stops_on_what_it_cannot_read(tmp_path):
    listed = tmp_path / "sbom.json"
    listed.write_text(npm_sbom(("zod", "4.6.7")))
    broken = tmp_path / "image" / "node_modules" / "zod" / "package.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{not json")
    proc = lib("sbom-check", str(listed), str(tmp_path / "image"))
    assert proc.returncode not in (0, 1, 3)
    assert "node_modules/zod/package.json cannot be read" in proc.stderr
    proc = lib("sbom-check", str(listed), str(tmp_path / "missing"))
    assert proc.returncode not in (0, 1, 3)
    assert "a folder of the image cannot be read" in proc.stderr


def test_the_sbom_is_named_after_the_image_not_the_path_it_was_scanned_at(world):
    assert run(world, "all").returncode == 0
    scans = [a for t, a in calls(world) if t == "syft" and a.startswith("scan")]
    assert len(scans) == len(ROLES) * len(ARCHES)
    for role in ROLES:
        for arch in ARCHES:
            rootfs = world.work / "rootfs" / role / arch
            out = world.work / "sbom" / f"sbom-{role}-{arch}.spdx.json"
            assert (f"scan dir:{rootfs} --base-path {rootfs} "
                    "--select-catalogers +javascript-package-cataloger "
                    f"--source-name bulletproofsoftware-{role} "
                    f"--source-version {VERSION} --output spdx-json={out}") in scans, scans


def test_a_local_path_in_a_release_file_blocks_the_release(world):
    (world.stub / "syft-names-the-path").touch()
    proc = publish_run(world)
    assert_blocked(world, proc, "local path")
    assert "sbom-init-amd64.spdx.json" in proc.stderr
    assert not (world.work / "passed" / "manifest").exists()


def test_personal_data_in_a_release_file_blocks_the_release(world):
    # The images are clean, but a package name the SBOM reports matches a pattern.
    doc = json.loads(sbom())
    doc["packages"][1]["name"] = "private-host-" + "77"
    (world.stub / "sbom.json").write_text(json.dumps(doc))
    proc = publish_run(world)
    assert_blocked(world, proc, "personal-data")
    assert "private-host-77" not in proc.stdout + proc.stderr
    assert not (world.work / "passed" / "manifest").exists()


def test_the_manifest_step_needs_the_personal_data_patterns(checked):
    proc = run(checked, "manifest", patterns=False)
    assert proc.returncode == 1 and "personal-data scan needs its patterns" in proc.stderr


# --- the scanners read no configuration chosen by the environment or the image (finding 7) ----

SCANNER_SETTINGS = {"TRIVY_IGNOREFILE": "/x/ignore-all", "TRIVY_SEVERITY": "LOW",
                    "GITLEAKS_CONFIG": "/x/allow-all.toml", "GITLEAKS_CONFIG_TOML": "[allowlist]",
                    "SYFT_EXCLUDE": "./usr/**", "SYFT_CHECK_FOR_APP_UPDATE": "true"}


def test_the_scanners_get_no_setting_from_the_environment_and_no_cwd_config(world):
    proc = run(world, "all", env=SCANNER_SETTINGS)
    assert proc.returncode == 0, proc.stderr
    for tool in ("trivy", "gitleaks", "syft"):
        envs = [p.read_text() for p in world.stub.glob(f"env-{tool}-*.log")]
        scan_logs = [p for p in world.stub.glob(f"cwd-{tool}-*.log")
                     if p.read_text().split(" ", 1)[0] in ("rootfs", "dir", "scan")]
        cwds = {p.read_text().split(" ", 1)[1].strip() for p in scan_logs}
        listings = [(world.stub / p.name.replace("cwd-", "ls-")).read_text() for p in scan_logs]
        assert envs and cwds and len(listings) == len(ROLES) * len(ARCHES), tool
        for text in envs:
            for name, value in SCANNER_SETTINGS.items():
                if name != "SYFT_CHECK_FOR_APP_UPDATE":
                    assert f"{name}=" not in text, (tool, name)
        # An empty folder of its own, never the checkout or an exported image.
        for cwd in cwds:
            assert not cwd.startswith(str(world.repo)) and Path(cwd).name == "empty", (tool, cwd)
        # It was empty while each scan ran (the folder is gone once the script exits).
        assert listings == [""] * len(listings), (tool, listings)
    for path in world.stub.glob("env-syft-*.log"):
        if (world.stub / path.name.replace("env-", "cwd-")).read_text().split()[0] != "scan":
            continue
        text = path.read_text()
        assert "SYFT_CHECK_FOR_APP_UPDATE=false\n" in text
        assert f"HOME={world.home}\n" not in text
    scans = [a for t, a in calls(world) if t == "trivy" and a.startswith("rootfs")]
    assert scans and all("--ignorefile " in a and "--skip-version-check" in a for a in scans)
    leaks = [a for t, a in calls(world) if t == "gitleaks" and a.startswith("dir")]
    assert leaks and all("--ignore-gitleaks-allow" in a and "--gitleaks-ignore-path " in a
                         for a in leaks)


def test_a_gitleaks_config_inside_an_image_stops_the_scan(world):
    replant(world, "front", {".gitleaks.toml": b"[allowlist]\npaths = ['.*']\n"})
    proc = publish_run(world)
    assert_blocked(world, proc, "gitleaks configuration")


def test_a_gitleaks_ignore_file_inside_an_image_stops_the_scan(world):
    # Review round 2, finding 4: gitleaks also reads <scan root>/.gitleaksignore.
    replant(world, "init", {".gitleaksignore": b"0123abcd:etc/app.conf:generic-api-key:3\n"})
    proc = publish_run(world)
    assert_blocked(world, proc, "gitleaks configuration")


@pytest.mark.parametrize("name", [".gitleaksignore", ".gitleaks.toml"])
def test_a_gitleaks_file_that_is_a_dangling_link_stops_the_scan(checked, name):
    (checked.work / "rootfs" / "workspace" / "arm64" / name).symlink_to("/nonexistent/x")
    proc = run(checked, "gitleaks")
    assert proc.returncode == 1 and "gitleaks configuration" in proc.stderr
    assert "workspace (arm64)" in proc.stderr


# --- private files: no access for others, no group write, no link (finding 4) -----------------

@pytest.mark.parametrize("mode", [0o644, 0o604, 0o602, 0o601, 0o620, 0o660, 0o666])
def test_a_patterns_file_others_can_read_or_change_is_refused(world, mode):
    world.patterns.chmod(mode)
    proc = run(world, "all")
    assert proc.returncode == 1 and "can be read or changed by other users" in proc.stderr
    assert not any(a.startswith("buildx bake") for _, a in calls(world))


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o400])
def test_a_patterns_file_only_its_owner_can_change_is_accepted(world, mode):
    world.patterns.chmod(mode)
    proc = run(world, "all")
    assert proc.returncode == 0, proc.stderr


def test_a_patterns_file_reached_through_a_link_is_refused(world):
    link = world.tmp / "outside" / "link-to-patterns"
    link.symlink_to(world.patterns)
    proc = run(world, "all", "--patterns", str(link), patterns=False)
    assert proc.returncode == 1 and "link" in proc.stderr
    linked_dir = world.tmp / "linked-dir"
    linked_dir.symlink_to(world.patterns.parent, target_is_directory=True)
    proc = run(world, "all", "--patterns", str(linked_dir / world.patterns.name),
               patterns=False)
    assert proc.returncode == 1 and "through a link" in proc.stderr
    assert not any(a.startswith("buildx bake") for _, a in calls(world))


@pytest.mark.parametrize("which", ["release.key", "release.pub"])
@pytest.mark.parametrize("mode", [0o644, 0o620])
def test_a_signing_key_file_others_can_read_or_change_is_refused(checked, which, mode):
    (checked.keys / which).chmod(mode)
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "can be read or changed by other users" in proc.stderr
    assert published(checked) == []


def test_a_patterns_path_through_a_link_and_dot_dot_is_refused(world):
    # Review round 2, finding 2: /outside/lnk/../pat, with lnk -> <repo>/.build, reads
    # <repo>/pat, while resolving the path as text says /outside/pat.
    inside = world.repo / ".build"
    inside.mkdir(exist_ok=True)
    (world.repo / world.patterns.name).write_text("nothing-matches-this\n")
    (world.repo / world.patterns.name).chmod(0o600)
    git(world.repo, "add", world.patterns.name)   # the tree must be clean for a release
    git(world.repo, "commit", "-q", "-m", "a file that would disable the scan")
    git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    lnk = world.patterns.parent / "lnk"
    lnk.symlink_to(inside, target_is_directory=True)
    sneaky = f"{lnk}/../{world.patterns.name}"
    proc = run(world, "all", "--patterns", sneaky, patterns=False)
    assert proc.returncode == 1 and "'.' or '..'" in proc.stderr
    assert not any(a.startswith("buildx bake") for _, a in calls(world))


@pytest.mark.parametrize("form", ["{dir}/./{name}", "{dir}/../keys/{name}"])
def test_a_signing_key_path_with_dot_components_is_refused(checked, form):
    path = form.format(dir=checked.keys, name="release.key")
    proc = publish_run(checked, "publish", env={"BP_COSIGN_KEY": path})
    assert proc.returncode == 1 and "'.' or '..'" in proc.stderr and published(checked) == []


def test_a_signing_key_file_reached_through_a_link_is_refused(checked):
    link = checked.keys / "linked.key"
    link.symlink_to(checked.keys / "release.key")
    proc = publish_run(checked, "publish", env={"BP_COSIGN_KEY": str(link)})
    assert proc.returncode == 1 and "link" in proc.stderr and published(checked) == []


# --- relative paths: read from the folder the script was started in (PR 48, finding 8) --------

def from_start(world, path: Path, prefix: str) -> str:
    """PATH relative to the folder run() starts the script in, behind PREFIX."""
    return prefix + os.path.relpath(path, world.tmp)


@pytest.mark.parametrize("prefix", ["", "./", "././", ".//"])
def test_a_relative_patterns_path_is_read_from_the_starting_folder(world, prefix):
    proc = run(world, "all", "--patterns", from_start(world, world.patterns, prefix),
               patterns=False)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("prefix", ["", "./", "././"])
def test_a_relative_work_folder_is_made_in_the_starting_folder(world, prefix):
    proc = run(world, "all", "--work", prefix + "my-work/")
    assert proc.returncode == 0, proc.stderr
    assert (world.tmp / "my-work" / "passed").is_dir()
    # The second run finds the folder there and checks its real path against the path given.
    proc = run(world, "manifest", "--work", prefix + "my-work")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("which", ["BP_COSIGN_KEY", "BP_COSIGN_PUBLIC_KEY"])
@pytest.mark.parametrize("prefix", ["", "./"])
def test_a_relative_signing_key_path_is_read_from_the_starting_folder(checked, which, prefix):
    name = "release.key" if which == "BP_COSIGN_KEY" else "release.pub"
    proc = publish_run(checked, "publish",
                       env={which: from_start(checked, checked.keys / name, prefix)})
    assert proc.returncode == 0, proc.stderr
    assert published(checked) != []


# --- the work folder: only its owner may change it (review round 2, finding 6) -----------------

@pytest.mark.parametrize("where", ["", "passed", "build", "release"])
@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777])
def test_a_work_folder_others_can_change_is_refused(checked, where, mode):
    (checked.work / where).chmod(mode)
    try:
        proc = publish_run(checked, "publish")
    finally:
        (checked.work / where).chmod(0o700)
    assert proc.returncode == 1 and "work folder" in proc.stderr and "other users" in proc.stderr
    assert published(checked) == []


def test_a_record_file_others_can_change_is_refused(checked):
    (checked.work / "passed" / "manifest").chmod(0o666)
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "work folder" in proc.stderr and published(checked) == []


def test_a_work_folder_owned_by_another_user_is_refused(checked):
    # As the script sees it when another user owns the folder: id -u names someone else.
    (checked.bin / "id").unlink()  # a link to the real id: never write through it
    stub(checked.bin / "id", 'case "$1" in -u) echo 4242;; *) exit 64;; esac\n')
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "work folder" in proc.stderr and published(checked) == []


def test_a_work_folder_that_is_a_link_is_refused(checked):
    real = checked.tmp / "elsewhere"
    checked.work.rename(real)
    checked.work.symlink_to(real, target_is_directory=True)
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "work folder" in proc.stderr and published(checked) == []


def test_a_work_folder_reached_through_a_linked_parent_is_refused(checked):
    # Review of the follow-up, finding 7: only the leaf was checked.
    real = checked.tmp / "real-parent"
    checked.work.parent.rename(real)
    checked.work.parent.symlink_to(real, target_is_directory=True)
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "reached through a link" in proc.stderr
    assert published(checked) == []


@pytest.mark.parametrize("mode, refused", [(0o777, True), (0o1777, False), (0o755, False)])
def test_a_parent_others_can_write_without_the_sticky_bit_is_refused(world, mode, refused):
    parent = world.tmp / "shared"
    parent.mkdir()
    parent.chmod(mode)
    try:
        proc = run(world, "--work", str(parent / "work"), "preflight")
    finally:
        parent.chmod(0o755)
    if refused:
        assert proc.returncode == 1 and "above the work folder" in proc.stderr
    else:
        assert proc.returncode == 0, proc.stderr


needs_macos_acl = pytest.mark.skipif(sys.platform != "darwin",
                                     reason="ACLs are set here with macOS chmod +a")


def add_acl(path: Path, entry: str) -> None:
    subprocess.run(["/bin/chmod", "+a", entry, str(path)], check=True)


@needs_macos_acl
def test_a_work_folder_with_an_acl_is_refused(checked):
    add_acl(checked.work / "passed", "everyone allow write,add_file")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "access control list" in proc.stderr
    assert published(checked) == []


@needs_macos_acl
def test_a_patterns_file_with_an_acl_is_refused(world):
    add_acl(world.patterns, "everyone allow write")
    proc = run(world, "all")
    assert proc.returncode == 1 and "access control list" in proc.stderr


def test_a_new_work_folder_is_made_private(world):
    work = world.tmp / "fresh-work"
    assert run(world, "--work", str(work), "preflight", "components", "build").returncode == 0
    assert (work.stat().st_mode & 0o077) == 0 and ((work / "build").stat().st_mode & 0o077) == 0


# --- the files published are the files checked (finding 3) -------------------------------------

def rewrite_sums(world) -> str:
    """What someone who edits a release file also does: write SHA256SUMS to match."""
    out = world.work / "release"
    lines = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}"
             for f in sorted(out.iterdir()) if f.is_file() and f.name != "SHA256SUMS"]
    (out / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    return hashlib.sha256((out / "SHA256SUMS").read_bytes()).hexdigest()


def test_an_edited_release_file_with_rewritten_sums_is_refused(checked):
    notes = checked.work / "release" / "notes.md"
    notes.write_text(notes.read_text() + "edited\n")
    rewrite_sums(checked)
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "changed after the checks" in proc.stderr
    assert published(checked) == []


def test_an_added_release_file_with_rewritten_sums_is_refused(checked):
    extra = checked.work / "release" / "sbom-extra-amd64.spdx.json"
    extra.write_text(sbom())
    rewrite_sums(checked)
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "changed after the checks" in proc.stderr
    assert published(checked) == []


def test_a_compose_file_that_is_not_the_commits_is_refused_even_with_a_forged_record(checked):
    compose = checked.work / "release" / "compose.yaml"
    compose.write_text(compose.read_text() + "# edited\n")
    record = checked.work / "passed" / "manifest"
    record.write_text(record.read_text().split()[0] + " " + rewrite_sums(checked) + "\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "is not the commit's compose.yaml" in proc.stderr
    assert published(checked) == []


def test_exactly_the_checked_files_are_uploaded(checked):
    assert publish_run(checked, "publish").returncode == 0
    args = [a for t, a in calls(checked) if t == "gh" and a.startswith("release create")][0]
    out = checked.work / "release"
    listed = [ln.split("  ", 1)[1] for ln in (out / "SHA256SUMS").read_text().splitlines()]
    assets = args.split(f"--notes-file {out}/notes.md ", 1)[1].split()
    assert assets == [str(out / n) for n in listed] + [str(out / "SHA256SUMS"),
                                                       str(checked.work / "signing" / "cosign.pub")]


def test_a_release_that_already_exists_stops_before_any_push(checked):
    # Review round 1, finding 10: a second draft for the same version after a failure part-way.
    # Review round 2, finding 5: the releases are listed, drafts included (a draft has no tag
    # until it is published, so it is found by the name it will get).
    (checked.stub / "releases").write_text(f"v0.9.0\nv{VERSION}\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and f"release v{VERSION} already exists" in proc.stderr
    assert pushed(checked) == [] and published(checked) == []
    lookups = [a for t, a in calls(checked) if t == "gh" and a.startswith("api")]
    assert lookups == [RELEASES_LOOKUP]


def test_a_gh_call_that_only_starts_like_a_read_counts_as_publishing(tmp_path):
    # PR 48, finding 9: the read-only calls are matched whole, so a method, a field or an
    # upload added after a read-only start is seen.
    world = SimpleNamespace(stub=tmp_path)
    longer = [f"{RELEASES_LOOKUP} --method POST", f"{RELEASES_API} -f tag_name=v{VERSION}",
              "auth status --hostname github.com --show-token", "--version --help"]
    (tmp_path / "calls.log").write_text(
        "".join(f"gh\t{a}\n" for a in sorted(GH_READ_ONLY) + longer))
    assert published(world) == [("gh", a) for a in longer]


@pytest.mark.parametrize("status", [1, 4])
def test_a_release_list_that_fails_stops_before_any_push(checked, status):
    # Review round 2, finding 5: an error is never read as "no release yet".
    (checked.stub / "gh-api-exit").write_text(f"{status}\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "could not list the releases" in proc.stderr
    assert pushed(checked) == [] and published(checked) == []


def test_a_release_list_without_this_version_lets_the_publish_go_on(checked):
    (checked.stub / "releases").write_text(f"v0.9.0\nv{VERSION}.1\nv1.2.30\n")
    assert publish_run(checked, "publish").returncode == 0


# --- only the checked images are tested and pushed (review round 1, finding 1) ----------------

CHECKED_PUSHES = [f"{role} {DIGEST[role]}" for role in ROLES]


def test_publish_pushes_the_checked_digests(checked):
    assert publish_run(checked, "publish").returncode == 0
    assert pushed(checked) == CHECKED_PUSHES


def test_a_tag_moved_after_the_checks_is_pointed_back_before_the_push(checked):
    # Another bake of the same version after the checks: the tag now names other images.
    other = another_image(checked, "front")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 0, proc.stderr
    assert pushed(checked) == CHECKED_PUSHES and other not in "".join(pushed(checked))


def test_a_tag_that_cannot_be_pointed_back_stops_before_any_push(checked):
    another_image(checked, "front")
    (checked.stub / "tag-is-broken").touch()
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "does not name the checked image" in proc.stderr
    assert pushed(checked) == [] and published(checked) == []


def test_a_tag_moved_during_the_pushes_names_what_was_pushed_and_what_to_delete(checked):
    # Review round 2, finding 3: after init is pushed, another build moves the workspace tag.
    (checked.stub / "push-moves-a-tag").write_text("workspace sha256:" + "e" * 64 + "\n")
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1
    assert pushed(checked) == [f"{r} {DIGEST[r]}" for r in BEFORE_WORKSPACE]
    assert "nothing was pushed" not in proc.stderr
    assert f"already pushed: {' '.join(f'{NAME}{r}:{VERSION}' for r in BEFORE_WORKSPACE)}" in proc.stderr
    assert "Delete those tags on ghcr.io" in proc.stderr
    assert not any(t in ("cosign", "gh") and a.startswith(("sign", "release create"))
                   for t, a in calls(checked))


def test_a_registry_mismatch_after_the_pushes_says_the_tags_must_be_deleted(checked):
    (checked.stub / "registry-front.json").write_text(json.dumps({"digest": "sha256:" + "f" * 64}))
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "nothing was pushed" not in proc.stderr
    assert "Delete those tags on ghcr.io" in proc.stderr
    assert f"already pushed: {' '.join(f'{NAME}{r}:{VERSION}' for r in ROLES)}." in proc.stderr


def test_a_checked_image_gone_from_the_store_stops_before_any_push(checked):
    (checked.stub / "images" / DIGEST["workspace"]).unlink()
    proc = publish_run(checked, "publish")
    assert proc.returncode == 1 and "no longer in the local image store" in proc.stderr
    assert pushed(checked) == [] and published(checked) == []


def test_the_tests_run_on_the_checked_images_even_after_a_tag_moved(checked):
    another_image(checked, "front")
    proc = run(checked, "tests")
    assert proc.returncode == 0, proc.stderr
    seen = (checked.stub / "tested.log").read_text().splitlines()
    assert seen == CHECKED_PUSHES * 2  # two pytest runs: the suite and the smoke test


def test_a_tag_moved_while_the_tests_ran_voids_the_tests(checked):
    (checked.stub / "pytest-moves-a-tag").write_text("sha256:" + "d" * 64 + "\n")
    proc = run(checked, "tests")
    assert proc.returncode == 1 and "moved while the tests ran" in proc.stderr
    assert not (checked.work / "passed" / "tests").exists()


def test_the_pass_records_are_bound_to_the_version(checked):
    # The same work directory, the same commit and images, another version: nothing passed.
    other = "1.2.4"
    proc = run(checked, "--work", str(checked.work), "--publish", "--confirm-publish",
               f"v{other}", "publish", version=other, env=signing(checked))
    assert proc.returncode == 1 and "has not passed" in proc.stderr
    assert published(checked) == []


# --- credentials ------------------------------------------------------------------------------

NEEDED_BY = {"BP_GIT_TOKEN": {"stage"}, "GH_TOKEN": {"gh"}, "COSIGN_PASSWORD": {"cosign"}}
NEVER = ("GITHUB_TOKEN", "MY_API_TOKEN", "REGISTRY_PASSWORD", "AWS_SECRET_ACCESS_KEY",
         "npm_config_auth_token", "DOCKER_AUTH_CONFIG", "COSIGN_PRIVATE_KEY")


def test_no_credential_reaches_an_argv_a_log_or_a_tool_that_does_not_need_it(world):
    canary = {name: f"canary-{secrets.token_hex(12)}" for name in (*NEEDED_BY, *NEVER)}
    proc = publish_run(world, env=canary)
    assert proc.returncode == 0, proc.stderr
    argv = (world.stub / "calls.log").read_text()
    seen: dict[str, set[str]] = {name: set() for name in canary}
    for path in world.stub.glob("env-*.log"):
        tool = path.name.split("-")[1]
        text = path.read_text()
        for name, value in canary.items():
            if value in text:
                seen[name].add(tool)
    written = "".join(p.read_text(errors="replace") for p in world.work.rglob("*") if p.is_file()
                      and "rootfs" not in p.parts)
    for name, value in canary.items():
        assert value not in argv, name
        assert value not in proc.stdout + proc.stderr, name
        assert value not in written, name
        assert seen[name] == NEEDED_BY.get(name, set()), (name, seen[name])


def test_gh_talks_to_github_com_whatever_gh_host_says(checked):
    # PR 48, finding 10: GH_HOST would send the release lookup, the login check and the
    # draft to another server, with the token gh holds for it.
    proc = publish_run(checked, "publish", env={"GH_HOST": "gh.elsewhere.example"})
    assert proc.returncode == 0, proc.stderr
    for path in checked.stub.glob("env-gh-*.log"):
        assert "GH_HOST=" not in path.read_text(), path.name
    gh_calls = [a for t, a in calls(checked) if t == "gh"]
    assert RELEASES_LOOKUP in gh_calls
    assert all("--hostname github.com" in a for a in gh_calls if a.startswith(("api", "auth")))


def test_the_default_run_hands_the_registry_tools_no_credential_at_all(world):
    canary = {name: f"canary-{secrets.token_hex(12)}" for name in (*NEEDED_BY, *NEVER)}
    assert run(world, "all", env=canary).returncode == 0
    for path in world.stub.glob("env-*.log"):
        if path.name.startswith("env-stage-"):
            continue
        for name, value in canary.items():
            assert value not in path.read_text(), (path.name, name)


def test_the_key_setting_must_be_a_file_or_a_key_service_never_key_material(checked):
    env = {**signing(checked), "BP_COSIGN_KEY": "-----BEGIN ENCRYPTED SIGSTORE PRIVATE KEY-----"}
    proc = run(checked, "--publish", "--confirm-publish", f"v{VERSION}", "publish", env=env)
    assert proc.returncode == 1 and "BP_COSIGN_KEY" in proc.stderr
    assert "BEGIN" not in proc.stdout + proc.stderr and published(checked) == []


# --- the helper -------------------------------------------------------------------------------

def lib(*args, stdin: str | None = None):
    return subprocess.run([sys.executable, "-I", str(LIB), *args], input=stdin,
                          capture_output=True, text=True)


# --- the role images come from one list (the fifth image, node-services) -----------------------

def release_roles(compose: Path = ROOT / "compose.yaml") -> list[list[str]]:
    proc = lib("roles", str(compose))
    assert proc.returncode == 0, proc.stderr
    return [line.split() for line in proc.stdout.splitlines()]


def test_every_own_image_of_the_repo_is_a_release_role():
    # A sixth image cannot be left out of the release again: every images/<role>/ folder and
    # every BP_*_IMAGE key of dev.env must be a role the script builds, checks and publishes.
    table = release_roles()
    roles, variables = {r for r, _, _ in table}, {v for _, v, _ in table}
    folders = {p.name for p in (ROOT / "images").iterdir() if p.is_dir()}
    keys = set(re.findall(r"^(BP_[A-Z0-9_]*_IMAGE)=", (ROOT / "dev.env").read_text(), re.M))
    assert folders - roles == set(), "images/ folders that are not release roles"
    assert keys - variables == set(), "dev.env image keys that are not release roles"
    # The fixture's roles and bake targets are the script's, in its order.
    assert [(r, t) for r, _, t in table] == list(ROLES.items())


def test_an_image_compose_builds_that_is_not_a_role_is_refused(tmp_path):
    compose = tmp_path / "compose.yaml"
    compose.write_text((ROOT / "compose.yaml").read_text().replace(
        "\nservices:\n", "\nservices:\n  sixth:\n    build:\n      context: images/sixth\n", 1))
    proc = lib("roles", str(compose))
    assert proc.returncode == 1
    assert "images/sixth is built by compose (sixth) but is not a role" in proc.stderr


def test_a_role_no_compose_service_builds_is_refused(tmp_path):
    compose = tmp_path / "compose.yaml"
    compose.write_text((ROOT / "compose.yaml").read_text().replace(
        "context: images/node-services", "context: images/elsewhere"))
    proc = lib("roles", str(compose))
    assert proc.returncode == 1
    assert "the node-services image must be built by exactly one compose service" in proc.stderr


@pytest.mark.parametrize("expression, permissive", [
    ("MIT", True), ("Apache-2.0 AND BSD-3-Clause", True), ("(MIT OR Apache-2.0)", True),
    ("GPL-2.0-only", False), ("MIT AND GPL-3.0-or-later", False), ("NOASSERTION", False),
    ("", False), ("LGPL-2.1-or-later WITH GCC-exception-3.1", False), ("MPL-2.0", False),
    ("LicenseRef-custom", False),
])
def test_the_licence_inventory_lists_everything_not_known_permissive(tmp_path, expression, permissive):
    doc = {"packages": [{"SPDXID": "SPDXRef-Package-p", "name": "pkg", "versionInfo": "1.0",
                         "licenseConcluded": "NOASSERTION", "licenseDeclared": expression}]}
    (tmp_path / "s.json").write_text(json.dumps(doc))
    proc = lib("licences", str(tmp_path / "out.md"), str(tmp_path / "s.json"))
    assert proc.returncode == 0, proc.stderr
    listed = (tmp_path / "out.md").read_text().split("## Every package")[0]
    assert ("| pkg |" in listed) is (not permissive)


def test_the_helper_refuses_what_it_cannot_read(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    for args in (["digests", str(bad), "init=init"], ["trivy-verdict", str(bad)],
                 ["sbom-check", str(bad), str(bad.parent)], ["junit-passed", str(bad), "t"],
                 ["licences", str(tmp_path / "o.md"), str(bad)], ["nonsense"], []):
        assert lib(*args).returncode != 0, args
    assert lib("manifest-digest", stdin="{}").returncode != 0
    assert lib("manifest-digest", stdin='{"digest": "sha256:xyz"}').returncode != 0


# --- docs/release.md tells the owner what to run after the script (review round 2, finding 8) ---

DOC = ROOT / "docs" / "release.md"


def test_the_guide_gives_the_full_amd64_run_on_the_released_digests():
    text = DOC.read_text(encoding="utf-8")
    after = text.split("## After the script", 1)[1].split("\n## ", 1)[0]
    for line in ("set -a; . ./images.lock; set +a",
                 'export BP_BUSYBOX_IMAGE="$BP_INIT_IMAGE"',
                 "export BP_VERSION=<version>",
                 "docker compose --env-file images.lock pull",
                 'python -m pytest -q -m "container and not signin" tests/container '
                 "-p no:cacheprovider"):
        assert line in after, line
    # PR 48, finding 11: pytest's last line changes with what ran (skipped, deselected, xfailed,
    # no warnings), so the guide asks for what must be absent from it, not for a fixed shape.
    assert "no `failed` and no `error`" in after
    assert "shape" not in after and "<N> passed" not in after


def test_the_push_race_limit_says_it_is_detected_and_how_it_could_be_closed():
    # PR 48, finding 4: the race is not beyond this script; it is detected before signing and
    # could be closed with a run-only tag and imagetools create, not done in the first release.
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    limit = text.split("**A second build of the same version", 1)[1].split("\n- ", 1)[0]
    assert "cannot be removed" not in limit
    for words in ("before anything is signed", "a tag only this run uses",
                  "`docker buildx imagetools create`", "not done in the first release"):
        assert words in limit, words


def test_the_guide_says_what_to_remove_after_a_failure_once_the_draft_exists():
    text = DOC.read_text(encoding="utf-8")
    section = text.split("## If a run fails after it pushed", 1)[1].split("\n## ", 1)[0]
    for word in ("draft", "signature", ".sig", "Rekor", "tag"):
        assert word in section, word


def test_the_guides_package_commands_name_the_registry_the_script_pushes_to():
    # Review of the follow-up, finding 3: ghcr.io/<owner>/ is the owner's own login, here a
    # user account; the deletion commands must address that same owner's packages.
    registry = re.search(r"^REGISTRY=(\S+)$", SCRIPT.read_text(), re.M).group(1)
    host, owner, prefix = registry.split("/")
    assert host == "ghcr.io" and prefix == "bulletproofsoftware-"
    text = DOC.read_text(encoding="utf-8")
    paths = re.findall(r"/(users/[^/\s`]+|user|orgs/[^/\s`]+)/packages/container/([^/\s`]+)", text)
    assert paths, "the guide names no package path"
    for account, package in paths:
        assert account in (f"users/{owner}", "user"), account
        assert package.startswith(prefix), package
    assert f"github.com/{owner}?tab=packages" in text


# --- build/gitleaks-allow.lock and release_lib.py gitleaks-allow (owner, 2026-11-25) ---------

def release_lib():
    import importlib.util
    spec = importlib.util.spec_from_file_location("release_lib", ROOT / "build" / "release_lib.py")
    lib = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lib)
    return lib


def allow_case(tmp_path, entries: list[str], findings: list[tuple[str, str, int]],
               content: bytes = b"t.FourKeyMap=1\n"):
    root = tmp_path / "rootfs"
    (root / "opt" / "app").mkdir(parents=True)
    (root / "opt" / "app" / "x.js").write_bytes(content)
    sha = hashlib.sha256(b"t.FourKeyMap=1\n").hexdigest()
    lock = tmp_path / "allow.lock"
    lock.write_text("# test\n" + "".join(e.format(sha=sha) + "\n" for e in entries))
    report = tmp_path / "report.json"
    report.write_text(json.dumps([{"RuleID": r, "File": str(root / p), "StartLine": n,
                                   "Secret": "REDACTED"} for r, p, n in findings]))
    return [str(report), str(root), "front", str(lock)]


ENTRY = "front generic-api-key opt/app/x.js:1 sha256={sha}"


def test_gitleaks_allow_accepts_a_pinned_finding(tmp_path, capsys):
    args = allow_case(tmp_path, [ENTRY], [("generic-api-key", "opt/app/x.js", 1)] * 2)
    assert release_lib().main(["gitleaks-allow", *args]) == 0
    assert "2 finding(s), 2 accepted" in capsys.readouterr().out


@pytest.mark.parametrize("finding", [("generic-api-key", "opt/app/x.js", 2),
                                     ("curl-auth-user", "opt/app/x.js", 1),
                                     ("generic-api-key", "opt/app/y.js", 1)])
def test_gitleaks_allow_refuses_another_line_rule_or_file(tmp_path, capsys, finding):
    args = allow_case(tmp_path, [ENTRY], [("generic-api-key", "opt/app/x.js", 1), finding])
    assert release_lib().main(["gitleaks-allow", *args]) == 1
    assert "(no entry in the allow list)" in capsys.readouterr().out


def test_gitleaks_allow_refuses_a_changed_file(tmp_path, capsys):
    args = allow_case(tmp_path, [ENTRY], [("generic-api-key", "opt/app/x.js", 1)],
                      content=b"t.FourKeyMap=2\n")
    assert release_lib().main(["gitleaks-allow", *args]) == 1
    out = capsys.readouterr().out
    assert "its file's SHA-256 is not the pinned one" in out
    assert "allow-list entry matched nothing: 'generic-api-key' 'opt/app/x.js':1" in out


def test_gitleaks_allow_refuses_an_entry_that_matched_nothing(tmp_path, capsys):
    args = allow_case(tmp_path, [ENTRY], [])
    assert release_lib().main(["gitleaks-allow", *args]) == 1
    assert "allow-list entry matched nothing" in capsys.readouterr().out


def test_gitleaks_allow_ignores_another_roles_entries(tmp_path):
    args = allow_case(tmp_path, [ENTRY.replace("front ", "workspace ")], [])
    assert release_lib().main(["gitleaks-allow", *args]) == 0


def test_gitleaks_allow_does_not_accept_an_entry_through_a_link(tmp_path, capsys):
    """An entry naming a path through a link inside the image never matches: the finding is
    judged at its real path, which no entry names."""
    args = allow_case(tmp_path, [ENTRY.replace("opt/app/x.js", "opt/link/x.js")],
                      [("generic-api-key", "opt/link/x.js", 1)])
    (tmp_path / "rootfs" / "opt" / "link").symlink_to("app")
    assert release_lib().main(["gitleaks-allow", *args]) == 1
    out = capsys.readouterr().out
    assert "finding: 'generic-api-key' 'opt/app/x.js':1 (no entry in the allow list)" in out
    assert "allow-list entry matched nothing: 'generic-api-key' 'opt/link/x.js':1" in out


def test_gitleaks_allow_refuses_a_finding_outside_the_root(tmp_path, capsys):
    args = allow_case(tmp_path, [], [])
    Path(args[0]).write_text(json.dumps(
        [{"RuleID": "generic-api-key", "File": str(tmp_path / "allow.lock"), "StartLine": 1}]))
    assert release_lib().main(["gitleaks-allow", *args]) == 1
    assert "'(a file outside the scanned filesystem)'" in capsys.readouterr().out


@pytest.mark.parametrize("line", ["front generic-api-key /opt/app/x.js:1 sha256={sha}",
                                  "front generic-api-key opt/../x.js:1 sha256={sha}",
                                  "front generic-api-key opt/app/x.js sha256={sha}",
                                  "front generic-api-key opt/app/x.js:1 sha256=abc"])
def test_gitleaks_allow_refuses_a_malformed_lock_line(tmp_path, line):
    args = allow_case(tmp_path, [line], [])
    assert release_lib().main(["gitleaks-allow", *args]) == 2


def test_the_real_allow_list_is_well_formed_and_names_real_roles():
    entries = release_lib().read_allow_lock(str(ROOT / "build" / "gitleaks-allow.lock"))
    assert entries, "the lock is empty"
    assert {e["role"] for e in entries} <= set(ROLES)
    assert len({(e["role"], e["rule"], e["path"], e["line"]) for e in entries}) == len(entries)


# --- build/placeholder-allow.lock and release_lib.py placeholder-allow (owner, 2026-11-26) ----

PH_LIST = b"changeme\n"
PH_PATTERNS = b"# fixed\n# value\n^password$\n# keyed\n"


def ph_case(tmp_path, entries: list[str], hits: list[tuple[str, int, str]],
            content: bytes = b"password\n", list_text: bytes = PH_LIST, arch: str = "amd64",
            patterns_text: bytes | None = None):
    patterns_text = PH_PATTERNS if patterns_text is None else patterns_text
    root = tmp_path / "rootfs"
    (root / "opt" / "app").mkdir(parents=True, exist_ok=True)
    (root / "opt" / "app" / "x.txt").write_bytes(content)
    sha = hashlib.sha256(b"password\n").hexdigest()
    placeholder_list = tmp_path / "placeholders.txt"
    placeholder_list.write_bytes(list_text)
    patterns = tmp_path / "placeholders.all"
    patterns.write_bytes(patterns_text)
    lock = tmp_path / "ph.lock"
    lock.write_text(f"# test\nlist sha256={hashlib.sha256(PH_LIST).hexdigest()}\n"
                    f"patterns sha256={hashlib.sha256(PH_PATTERNS).hexdigest()}\n"
                    + "".join(e.format(sha=sha) + "\n" for e in entries))
    hits_file = tmp_path / "hits"
    hits_file.write_text("".join(f"{m}\t{n}\t{root / p}\n" for m, n, p in hits))
    return [str(hits_file), str(root), "front", arch, str(lock), str(placeholder_list),
            str(patterns)]


PH_ENTRY = "front any E:9 opt/app/x.txt sha256={sha}"
PH_HIT = ("E", 9, "opt/app/x.txt")


def ph_main(args):
    return release_lib().main(["placeholder-allow", *args])


def test_placeholder_allow_accepts_a_pinned_hit(tmp_path, capsys):
    assert ph_main(ph_case(tmp_path, [PH_ENTRY], [PH_HIT])) == 0
    assert "front (amd64): 1 hit(s), 1 accepted" in capsys.readouterr().out


def test_placeholder_allow_needs_the_same_patterns(tmp_path, capsys):
    """A pinned file that now matches one more pattern is a new reading, not the old one."""
    assert ph_main(ph_case(tmp_path, [PH_ENTRY], [PH_HIT, ("E", 10, "opt/app/x.txt")])) == 1
    out = capsys.readouterr().out
    assert "'opt/app/x.txt' E:9,10 (the allow list names other patterns for it)" in out
    assert ph_main(ph_case(tmp_path, ["front any E:9,10 opt/app/x.txt sha256={sha}"],
                           [PH_HIT, ("E", 10, "opt/app/x.txt")])) == 0


@pytest.mark.parametrize("hit", [("iE", 9, "opt/app/x.txt"), ("E", 9, "opt/app/y.txt")])
def test_placeholder_allow_refuses_another_mode_or_file(tmp_path, capsys, hit):
    (tmp_path / "rootfs" / "opt" / "app").mkdir(parents=True)
    (tmp_path / "rootfs" / "opt" / "app" / "y.txt").write_bytes(b"password\n")
    assert ph_main(ph_case(tmp_path, [PH_ENTRY], [PH_HIT, hit])) == 1
    assert "(no entry in the allow list)" in capsys.readouterr().out


def test_placeholder_allow_refuses_a_changed_file(tmp_path, capsys):
    assert ph_main(ph_case(tmp_path, [PH_ENTRY], [PH_HIT], content=b"password\n\n")) == 1
    out = capsys.readouterr().out
    assert "its file's SHA-256 is not the pinned one" in out
    assert "allow-list entry matched nothing in front (amd64): E:9 'opt/app/x.txt'" in out


def test_placeholder_allow_refuses_an_entry_that_matched_nothing(tmp_path, capsys):
    assert ph_main(ph_case(tmp_path, [PH_ENTRY], [])) == 1
    assert "allow-list entry matched nothing" in capsys.readouterr().out


def test_placeholder_allow_refuses_a_changed_list(tmp_path, capsys):
    assert ph_main(ph_case(tmp_path, [PH_ENTRY], [PH_HIT], list_text=b"changeme\nadmin\n")) == 1
    assert "every hit must be read again" in capsys.readouterr().out


def test_placeholder_allow_keeps_a_platform_entry_to_its_platform(tmp_path):
    amd64 = PH_ENTRY.replace(" any ", " amd64 ")
    assert ph_main(ph_case(tmp_path, [amd64], [PH_HIT])) == 0
    # On arm64 the amd64 line is neither used nor missed; the hit there has no entry.
    assert ph_main(ph_case(tmp_path, [amd64], [PH_HIT], arch="arm64")) == 1
    assert ph_main(ph_case(tmp_path, [amd64], [], arch="arm64")) == 0
    # A line for any platform must match on each one.
    assert ph_main(ph_case(tmp_path, [PH_ENTRY], [], arch="arm64")) == 1


def test_placeholder_allow_ignores_another_roles_entries(tmp_path):
    assert ph_main(ph_case(tmp_path, [PH_ENTRY.replace("front ", "workspace ")], [])) == 0


def test_placeholder_allow_refuses_a_hit_outside_the_root(tmp_path, capsys):
    args = ph_case(tmp_path, [], [])
    Path(args[0]).write_text(f"E\t9\t{tmp_path / 'ph.lock'}\n")
    assert ph_main(args) == 1
    assert "(a file outside the scanned filesystem)" in capsys.readouterr().out


def test_placeholder_allow_does_not_accept_an_entry_through_a_link(tmp_path, capsys):
    args = ph_case(tmp_path, [PH_ENTRY.replace("opt/app/", "opt/link/")],
                   [("E", 9, "opt/link/x.txt")])
    (tmp_path / "rootfs" / "opt" / "link").symlink_to("app")
    assert ph_main(args) == 1
    out = capsys.readouterr().out
    assert "'opt/app/x.txt' E:9 (no entry in the allow list)" in out


@pytest.mark.parametrize("line", ["front any E:9 /opt/app/x.txt sha256={sha}",
                                  "front any E:9 opt/../x.txt sha256={sha}",
                                  "front any X:9 opt/app/x.txt sha256={sha}",
                                  "front any E:0 opt/app/x.txt sha256={sha}",
                                  "front any E opt/app/x.txt sha256={sha}",
                                  "front any E:9 opt/app/x.txt sha256=abc",
                                  PH_ENTRY + "\n" + PH_ENTRY,
                                  "list sha256=" + "0" * 64])
def test_placeholder_allow_refuses_a_malformed_lock_line(tmp_path, line):
    assert ph_main(ph_case(tmp_path, [line], [])) == 2


def test_placeholder_allow_needs_the_list_line(tmp_path):
    args = ph_case(tmp_path, [PH_ENTRY], [PH_HIT])
    Path(args[4]).write_text(PH_ENTRY.format(sha="0" * 64) + "\n")
    assert ph_main(args) == 2


def test_placeholder_allow_refuses_a_malformed_hit_line(tmp_path):
    args = ph_case(tmp_path, [PH_ENTRY], [])
    Path(args[0]).write_text("E 9 opt/app/x.txt\n")
    assert ph_main(args) == 2


def pyc(mtime: int, body: bytes = b"\xe3code", flags: int = 0) -> bytes:
    return (b"\x2b\x0e\r\n" + flags.to_bytes(4, "little") + mtime.to_bytes(4, "little")
            + (len(body)).to_bytes(4, "little") + body)


def test_a_pyc_is_pinned_apart_from_its_source_mtime(tmp_path):
    lib = release_lib()
    (tmp_path / "a.pyc").write_bytes(pyc(1_794_000_000))
    (tmp_path / "b.pyc").write_bytes(pyc(1_794_000_007))
    (tmp_path / "c.pyc").write_bytes(pyc(1_794_000_000, body=b"\xe3other"))
    (tmp_path / "d.pyc").write_bytes(pyc(1_794_000_000, flags=1))
    (tmp_path / "e.pyc").write_bytes(pyc(1_794_000_007, flags=1))
    (tmp_path / "a.py").write_bytes(pyc(1_794_000_000))
    (tmp_path / "b.py").write_bytes(pyc(1_794_000_007))
    sha = {n: lib.placeholder_sha256(tmp_path, n) for n in
           ("a.pyc", "b.pyc", "c.pyc", "d.pyc", "e.pyc", "a.py", "b.py")}
    assert sha["a.pyc"] == sha["b.pyc"] != sha["c.pyc"]
    # A hash-checked .pyc (flags not 0) and any other file are hashed whole.
    assert sha["d.pyc"] != sha["e.pyc"] and sha["a.py"] != sha["b.py"]
    assert sha["d.pyc"] == lib.file_sha256(tmp_path, "d.pyc")


def test_the_real_placeholder_allow_list_is_well_formed():
    heads, entries = release_lib().read_placeholder_lock(
        str(ROOT / "build" / "placeholder-allow.lock"))
    assert heads["list"] == hashlib.sha256(PLACEHOLDERS.read_bytes()).hexdigest(), \
        "placeholders.txt changed: read every placeholder hit again and re-pin the lock"
    assert entries, "the lock is empty"
    assert {e["role"] for e in entries} <= set(ROLES)
    assert {e["arch"] for e in entries} <= {"any", "amd64", "arm64"}
    keys = [(e["role"], e["mode"], e["path"]) for e in entries]
    # A file is either one line for any platform or one line per platform.
    for e in entries:
        if e["arch"] == "any":
            assert keys.count((e["role"], e["mode"], e["path"])) == 1, e["path"]


def plant_files(world, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = world.work / "rootfs" / "front" / "amd64" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def test_every_hit_of_a_scan_in_many_batches_is_named(checked):
    """The greps run several at once over batches of files: no hit is lost or garbled."""
    files = {f"srv/many/f{i:03d}": "nothing here\n" for i in range(400)}
    for i in (0, 63, 64, 211, 399):
        files[f"srv/many/f{i:03d}"] = "password\n"
    plant_files(checked, files)
    proc = run(checked, "placeholders")
    assert proc.returncode == 1, proc.stderr
    named = re.findall(r"placeholder value in front \(amd64\): 'srv/many/(f\d+)'", proc.stderr)
    assert sorted(named) == ["f000", "f063", "f064", "f211", "f399"]
    assert "front (amd64): 5 hit(s), 0 accepted by the allow list, 5 refused" in proc.stderr


def pin_planted(world, proc, arch: str, rel: str = "srv/app/settings") -> None:
    """Pin, from the refusal, the planted file's hit, as a reviewer would after reading it."""
    found = re.search(r"placeholder value in front \(amd64\): '" + re.escape(rel) + r"' (\S+) ",
                      proc.stderr)
    assert found, proc.stderr
    sha = hashlib.sha256((world.work / "rootfs" / "front" / "amd64" / rel).read_bytes()).hexdigest()
    lock = world.repo / "build" / "placeholder-allow.lock"
    lock.write_text(lock.read_text() + f"front {arch} {found[1]} {rel} sha256={sha}\n")


def pin_planted_at(world, rel: str) -> None:
    pin_planted(world, run(world, "placeholders"), "amd64", rel)


def test_a_pinned_hit_passes_the_placeholder_step(checked):
    plant_in_export(checked, "password\n")
    proc = run(checked, "placeholders")
    assert proc.returncode == 1 and "(no entry in the allow list)" in proc.stderr
    pin_planted(checked, proc, "amd64")
    proc = run(checked, "placeholders")
    assert proc.returncode == 0, proc.stderr
    assert "front (amd64): 1 hit(s), 1 accepted by the allow list, 0 refused" in proc.stderr


def test_a_pinned_hit_for_any_platform_must_be_on_each(checked):
    plant_in_export(checked, "password\n")
    pin_planted(checked, run(checked, "placeholders"), "any")
    proc = run(checked, "placeholders")
    assert proc.returncode == 1
    assert "allow-list entry matched nothing in front (arm64)" in proc.stderr
    assert "that build/placeholder-allow.lock does not accept" in proc.stderr


def test_a_changed_placeholder_list_needs_a_new_reading(checked):
    with PLACEHOLDERS_IN(checked.repo).open("a") as fh:
        fh.write("another-long-placeholder\n")
    proc = run(checked, "placeholders")
    assert proc.returncode == 1 and "every hit must be read again" in proc.stderr


def fake_grep(world, body: str) -> None:
    real = shutil.which("grep")
    grep = world.bin / "grep"
    grep.unlink()
    grep.write_text(f"#!/bin/sh\n{body}\nexec \"{real}\" \"$@\"\n")
    grep.chmod(0o755)


def test_a_grep_stopped_by_a_signal_is_named(checked):
    fake_grep(checked, 'if [ "$1" = -IiE ]; then kill -9 $$; fi')
    proc = run(checked, "placeholders")
    assert proc.returncode == 1
    assert "grep was stopped by signal 9 while scanning" in proc.stderr
    # The batch's first file is named inside the image, never by a path of this machine.
    assert str(checked.work) not in proc.stderr
    assert "The placeholder scan could not read" in proc.stderr
    assert not (checked.work / "passed" / "placeholders").exists()


def test_a_grep_that_fails_stops_the_scan(checked):
    fake_grep(checked, 'if [ "$1" = -IE ]; then echo "grep: broken" >&2; exit 2; fi')
    proc = run(checked, "placeholders")
    assert proc.returncode == 1 and "The placeholder scan could not read" in proc.stderr
    assert "signal" not in proc.stderr


def test_a_grep_stopped_while_naming_patterns_is_named(checked):
    """The second pass, which names the patterns of each hit, fails closed the same way."""
    plant_in_export(checked, "password\n")
    fake_grep(checked, 'if [ "$2" = -q ]; then kill -9 $$; fi')
    proc = run(checked, "placeholders")
    assert proc.returncode == 1
    assert "grep was stopped by signal 9 while reading" in proc.stderr
    assert "The placeholder scan could not read front (amd64)" in proc.stderr


def test_the_scans_survive_an_inherited_errexit(checked):
    """Where /bin/sh is bash and SHELLOPTS is in the environment (as on the owner's Mac on
    2026-11-26), bash hands release.sh's `set -e` to every `sh -c` it starts. A grep batch that
    matched nothing must not end its script: that stopped the 1.0.0 dry run."""
    bash = shutil.which("bash")
    assert bash, "these tests need bash"
    (checked.bin / "sh").unlink()
    (checked.bin / "sh").symlink_to(bash)
    files = {f"srv/many/f{i:03d}": "nothing here\n" for i in range(200)}
    files["srv/many/f150"] = "password\n"
    plant_files(checked, files)
    proc = run(checked, "placeholders", shell=bash, env={"SHELLOPTS": ""})
    assert "could not read" not in proc.stderr, proc.stderr
    assert proc.returncode == 1
    assert "placeholder value in front (amd64): 'srv/many/f150'" in proc.stderr
    pin_planted_at(checked, "srv/many/f150")
    proc = run(checked, "placeholders", shell=bash, env={"SHELLOPTS": ""})
    assert proc.returncode == 0, proc.stderr


def test_a_hit_that_no_single_pattern_names_stops_the_scan(checked):
    """The second pass must name at least one pattern for each hit, or the hit is not
    silently dropped: here the single-pattern greps (-q) never match."""
    plant_in_export(checked, "password\n")
    fake_grep(checked, 'if [ "$2" = -q ]; then exit 1; fi')
    proc = run(checked, "placeholders")
    assert proc.returncode == 1
    assert "matched the placeholder patterns but no single one" in proc.stderr
    assert "The placeholder scan could not read front (amd64)" in proc.stderr


def test_placeholder_allow_refuses_other_patterns(tmp_path, capsys):
    """The numbers in the lock are lines of the pattern files release.sh builds: a changed rule
    with the same list is a new reading (review ph-r1, LOW 1)."""
    args = ph_case(tmp_path, [PH_ENTRY], [PH_HIT], patterns_text=PH_PATTERNS + b"x\n")
    assert ph_main(args) == 1
    assert "the placeholder patterns is not the one" in capsys.readouterr().out
    assert release_lib().main(["placeholder-lock", *args[4:]]) == 1
    assert release_lib().main(["placeholder-lock", *ph_case(tmp_path / "ok", [], [])[4:]]) == 0


def test_a_changed_rule_in_the_script_is_refused_before_any_scan(checked):
    script = checked.repo / "build" / "release.sh"
    text = script.read_text()
    script.write_text(text.replace("printf '://[^/@:[:space:]]*:%s@\\n'",
                                   "printf '://[^/@:[:space:]]*:%s@ \\n'", 1))
    assert script.read_text() != text
    proc = run(checked, "placeholders")
    assert proc.returncode == 1
    assert "read against another placeholder list or other patterns" in proc.stderr
    assert "scanned" not in proc.stdout


def test_a_hit_whose_name_holds_a_carriage_return_is_named_and_refused(tmp_path, capsys):
    """Hit lines end at \\n only (review ph-r1, LOW 2): such a name is read whole and refused by
    name (a lock path is one word, so it can never be pinned), not misread as a broken line."""
    args = ph_case(tmp_path, [], [("E", 9, "opt/app/a\rb")])
    (tmp_path / "rootfs" / "opt" / "app" / "a\rb").write_bytes(b"password\n")
    assert ph_main(args) == 1
    assert "'opt/app/a\\rb' E:9 (no entry in the allow list)" in capsys.readouterr().out


def test_a_pyc_without_the_magic_tail_is_hashed_whole(tmp_path):
    """Only a real .pyc header (magic ending \\r\\n, flags 0) loses its mtime (ph-r1, LOW 3)."""
    lib = release_lib()
    for name, mtime in (("a.pyc", 1), ("b.pyc", 2)):
        data = bytearray(pyc(mtime))
        data[2:4] = b"xx"
        (tmp_path / name).write_bytes(bytes(data))
    assert lib.placeholder_sha256(tmp_path, "a.pyc") != lib.placeholder_sha256(tmp_path, "b.pyc")


def test_a_stopped_grep_names_no_path_of_this_machine(checked):
    """The signal messages print the path inside the image, not the work folder (ph-r1, LOW 4)."""
    plant_in_export(checked, "password\n")
    fake_grep(checked, 'if [ "$2" = -q ]; then kill -9 $$; fi')
    proc = run(checked, "placeholders")
    assert "while reading srv/app/settings" in proc.stderr
    assert str(checked.work) not in proc.stderr.replace(
        "The placeholder scan could not read", "")


def test_an_unreadable_or_undecodable_lock_is_a_read_error(tmp_path, capsys):
    """Review ph-r2, LOW 2: exit 2 ("cannot be read"), never a traceback read as exit 1."""
    args = ph_case(tmp_path, [PH_ENTRY], [PH_HIT])
    Path(args[4]).write_bytes(b"\xff\xfe not utf-8\n")
    assert release_lib().main(["placeholder-lock", *args[4:]]) == 2
    args = ph_case(tmp_path / "b", [PH_ENTRY], [PH_HIT])
    Path(args[5]).chmod(0)
    try:
        assert release_lib().main(["placeholder-lock", *args[4:]]) == 2
    finally:
        Path(args[5]).chmod(0o600)


# --- no file git does not track under images/ or home/ (dry run of 2026-11-26) ------------------

@pytest.mark.parametrize("rel", [
    "images/workspace/rootfs/opt/bp/libexec/__pycache__/bp-login-shellcpython-314.pyc",
    "images/init/rootfs/opt/bp/x.pyc",
    "home/bphome/__pycache__/app.cpython-314.pyc",
])
def test_an_ignored_file_in_an_image_context_stops_preflight(world, rel):
    """git ignores __pycache__ and *.pyc, so the clean-tree check passed while the workspace
    image copied a host-compiled .pyc holding this machine's path."""
    target = world.repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\x2b\x0e\r\n compiled at /Users/someone/checkout\n")
    assert git(world.repo, "status", "--porcelain") == ""   # the old check saw nothing
    proc = run(world, "preflight")
    assert proc.returncode == 1
    assert f"not in git: {rel}" in proc.stderr
    assert "images/ or home/ holds files that are not the commit's" in proc.stderr
    target.unlink()
    assert run(world, "preflight").returncode == 0


def test_a_changed_tracked_file_stops_the_build_step_by_that_name(world):
    """build alone (no check_tree first): an edited tracked file is "changed from the commit",
    not "not in git" (review nostray-r2, LOW 2)."""
    assert run(world, "preflight", "components").returncode == 0
    tracked = git(world.repo, "ls-files", "--", "images").splitlines()[0]
    with (world.repo / tracked).open("a") as fh:
        fh.write("# edited\n")
    proc = run(world, "build")
    assert proc.returncode == 1
    assert f"changed from the commit: {tracked}" in proc.stderr
    assert "not in git" not in proc.stderr


def test_an_ignored_file_elsewhere_does_not_stop_preflight(world):
    """Only the folders copied into the images whole are checked: build/ is bind-mounted file
    by file, and release.sh's own Python may leave build/__pycache__."""
    target = world.repo / "build" / "__pycache__" / "check_images_lock.cpython-314.pyc"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"x")
    assert run(world, "preflight").returncode == 0


def conftest_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("bp_root_conftest", ROOT / "tests" / "conftest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_session_fails_when_a_test_leaves_a_file_in_an_image_folder(tmp_path, capsys):
    """tests/conftest.py (review nostray-r1, finding 3): a file a test (or its child) leaves
    under images/ or home/ fails the session, by name; one that was there before does not."""
    repo = tmp_path / "repo"
    (repo / "images" / "x").mkdir(parents=True)
    (repo / "images" / "x" / "kept").write_text("tracked\n")
    (repo / ".gitignore").write_text("__pycache__/\n")
    git(repo, "init", "-q")
    git(repo, "add", "--all")
    git(repo, "commit", "-q", "-m", "fixture")
    (repo / "home").mkdir()
    (repo / "home" / "old.txt").write_text("there before the session\n")
    mod = conftest_module()
    mod.ROOT = repo
    session = SimpleNamespace(config=SimpleNamespace(), exitstatus=0)
    mod.pytest_sessionstart(session)
    mod.pytest_sessionfinish(session, 0)
    assert session.exitstatus == 0
    cache = repo / "images" / "x" / "__pycache__"
    cache.mkdir()
    (cache / "kept.cpython-314.pyc").write_bytes(b"x")
    mod.pytest_sessionfinish(session, 0)
    assert session.exitstatus == 1
    err = capsys.readouterr().err
    assert "!! images/x/__pycache__/" in err and "old.txt" not in err


def test_the_terminal_driver_writes_no_bytecode_beside_the_login_shell():
    """The driver that wrote the dry run's .pyc runs with -B (review nostray-r1, finding 2)."""
    text = (ROOT / "tests" / "unit" / "test_workspace_terminal.py").read_text(encoding="utf-8")
    assert '[sys.executable, "-I", "-B", str(drive)]' in text


def test_release_py_writes_no_bytecode():
    """py() runs with -B: -I alone ignores PYTHONDONTWRITEBYTECODE (review nostray-r1, LOW 4)."""
    assert 'py() { python3 -I -B "$root/build/release_lib.py" "$@"; }' in SCRIPT.read_text(
        encoding="utf-8")


def test_a_skip_worktree_file_in_an_image_context_stops_preflight(world):
    """git status hides the edits of a file marked skip-worktree; they would ship unseen."""
    tracked = git(world.repo, "ls-files", "--", "images").splitlines()[0]
    git(world.repo, "update-index", "--skip-worktree", tracked)
    proc = run(world, "preflight")
    assert proc.returncode == 1
    assert f"hidden from git status: {tracked}" in proc.stderr
    git(world.repo, "update-index", "--no-skip-worktree", tracked)
    assert run(world, "preflight").returncode == 0


def test_a_file_the_images_users_could_not_read_stops_preflight(world):
    """git keeps only the owner's execute bit, so git status is silent about a checkout made under
    umask 077. The images copy those modes: on 2026-12-24 the workspace could not start its service."""
    tracked = world.repo / git(world.repo, "ls-files", "--", "images").splitlines()[0]
    mode = tracked.stat().st_mode & 0o777
    folder = tracked.parent
    folder_mode = folder.stat().st_mode & 0o777
    assert run(world, "preflight").returncode == 0
    for path, tight, right in ((tracked, 0o700 & mode, mode), (folder, 0o700, folder_mode)):
        path.chmod(tight)
        proc = run(world, "preflight")
        path.chmod(right)
        assert proc.returncode == 1
        assert f"closed to other users: {path.relative_to(world.repo)}" in proc.stderr
        assert "chmod -R go+rX images home" in proc.stderr
    assert run(world, "preflight").returncode == 0


def test_a_program_the_images_users_could_not_run_stops_preflight(world):
    """Readable is not enough for a program: 0744 is 100755 to git, and only its owner can run it."""
    name = "images/program-of-this-test"
    program = world.repo / name
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    git(world.repo, "add", "--", name)
    git(world.repo, "commit", "-q", "-m", "a program")
    git(world.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert "closed to other users" not in run(world, "preflight").stderr
    program.chmod(0o744)
    proc = run(world, "preflight")
    assert proc.returncode == 1
    assert f"closed to other users: {name}" in proc.stderr
    # The repair that the message names is enough.
    subprocess.run(["chmod", "-R", "go+rX", "images"], cwd=world.repo, check=True)
    assert "closed to other users" not in run(world, "preflight").stderr


def test_an_ignored_file_stops_the_build_step_alone(world):
    """build can run without preflight; it checks the folders itself, before the build."""
    assert run(world, "preflight", "components").returncode == 0
    stray = world.repo / "home" / "__pycache__" / "x.pyc"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(b"x")
    proc = run(world, "build")
    assert proc.returncode == 1 and "not in git: home/__pycache__/x.pyc" in proc.stderr
    # Refused by the check before the build, so no image was built from that tree.
    assert "remove them, then build again" in proc.stderr
    assert "the images just built" not in proc.stderr
    assert "buildx bake" not in (world.stub / "calls.log").read_text()
    assert not (world.work / "build" / "digests").exists()


def test_a_file_that_appears_during_the_build_voids_it(world):
    """A file written while bake reads the folders may be in an image: the build step stops
    before it records any digest, so no later step can use those images (finding 1)."""
    assert run(world, "preflight", "components").returncode == 0
    docker = world.bin / "docker"
    real = world.bin / "docker.real"
    docker.rename(real)
    stray = world.repo / "images" / "init" / "rootfs" / "late.pyc"
    docker.write_text(f'#!/bin/sh\ncase "$*" in *"buildx bake"*) : >"{stray}" ;; esac\n'
                      f'exec "{real}" "$@"\n')
    docker.chmod(0o755)
    proc = run(world, "build")
    assert proc.returncode == 1
    assert "not in git: images/init/rootfs/late.pyc" in proc.stderr
    assert "the images just built may hold them" in proc.stderr
    assert not (world.work / "build" / "digests").exists()


def test_the_container_suite_runs_without_writing_bytecode():
    assert 'PYTHONDONTWRITEBYTECODE=1 "$@"' in SCRIPT.read_text(encoding="utf-8")
