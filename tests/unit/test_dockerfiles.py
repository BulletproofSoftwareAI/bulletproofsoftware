"""Offline rules for images/<role>/Dockerfile (plan Task 1.2, Revision 2/3).

- every FROM is pinned by digest, and every role except -browser uses the one
  base, Wolfi, with the one Python runtime from build/wolfi-python.lock (one
  Python version across the stack);
- no `# syntax=` line: it would fetch an unpinned BuildKit frontend image;
- in every stage the first RUN is build/check_arch.sh, after `ARG TARGETARCH`;
- no ADD (it fetches URLs and unpacks archives unchecked);
- the final USER is the service's compose user, numeric and not root;
- every role ships an executable /opt/bp/bin/healthcheck: its own rootfs file, or (a role
  whose containers run under stack-gateway without being -python-services: -workspace, since
  Milestone 4's slice S8) that image's one file, copied through the named context bpgateway.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGES = REPO_ROOT / "images"
ROLES = sorted(p.name for p in IMAGES.iterdir() if (p / "Dockerfile").is_file())
EXEMPT_BASE = {"browser"}
DIGEST_FROM = re.compile(r"^[a-z0-9.-]+(?:/[a-z0-9._-]+)+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")


def instructions(role: str) -> list[tuple[str, str]]:
    """(INSTRUCTION, arguments) with line continuations joined and comments dropped."""
    text = (IMAGES / role / "Dockerfile").read_text()
    joined = re.sub(r"\\\n", " ", text)
    out = []
    for line in joined.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        out.append((word.upper(), rest.strip()))
    return out


def stages(role: str) -> list[list[tuple[str, str]]]:
    result: list[list[tuple[str, str]]] = []
    for ins in instructions(role):
        if ins[0] == "FROM":
            result.append([])
        assert result, f"{role}: an instruction comes before the first FROM"
        result[-1].append(ins)
    return result


def compose_users() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BP_", "COMPOSE_"))}
    # compose.yaml has no default image reference; the image name is not read here.
    proc = subprocess.run(["docker", "compose", "--env-file", "dev.env", "config", "--format",
                           "json"], cwd=REPO_ROOT, env=env, capture_output=True, text=True,
                          timeout=120)
    assert proc.returncode == 0, proc.stderr
    # Keyed by role, the build context's directory: since plan Revision 8 the container that
    # builds a role image is named after its service (event-router builds python-services).
    return {Path(s["build"]["context"]).name: s["user"]
            for s in json.loads(proc.stdout)["services"].values() if "build" in s}


def test_every_own_role_has_a_dockerfile():
    assert set(compose_users()) == set(ROLES)


@pytest.mark.parametrize("role", ROLES)
def test_no_syntax_directive(role):
    first = (IMAGES / role / "Dockerfile").read_text().lstrip().splitlines()[0]
    assert not re.match(r"#\s*syntax\s*=", first, re.I), role


# The one FROM flag allowed: a builder stage may run on the build machine's
# platform to cross-compile (front's Caddy build). The final stage never does.
BUILD_PLATFORM = "--platform=$BUILDPLATFORM"


def from_image(arg: str, final: bool) -> str:
    """The image reference of a FROM, refusing any flag but BUILD_PLATFORM on a
    non-final stage."""
    words = arg.split()
    if words and words[0].startswith("--"):
        assert words[0] == BUILD_PLATFORM and not final, f"FROM flag not allowed here: {arg}"
        words = words[1:]
    return words[0]


@pytest.mark.parametrize("role", ROLES)
def test_from_is_digest_pinned(role):
    all_stages = stages(role)
    for i, stage in enumerate(all_stages):
        ref = from_image(stage[0][1], final=i == len(all_stages) - 1)
        assert DIGEST_FROM.match(ref), (role, ref)


@pytest.mark.parametrize("arg, final, ok", [
    (f"{BUILD_PLATFORM} cgr.dev/x/y:latest@sha256:{'0' * 64} AS builder", False, True),
    (f"{BUILD_PLATFORM} cgr.dev/x/y:latest@sha256:{'0' * 64}", True, False),
    (f"--platform=linux/amd64 cgr.dev/x/y:latest@sha256:{'0' * 64} AS builder", False, False),
])
def test_only_a_builder_stage_may_use_the_build_platform(arg, final, ok):
    if ok:
        assert from_image(arg, final).startswith("cgr.dev/")
    else:
        with pytest.raises(AssertionError):
            from_image(arg, final)


WOLFI = re.compile(r"^cgr\.dev/chainguard/wolfi-base:latest@sha256:[0-9a-f]{64}$")
# Each role's apk lock: the one Python runtime (wolfi-python.lock), or a role lock that pins that
# same runtime plus the role's own packages (Task 4.1, M4 slice S3: wolfi-workspace.lock, whose
# superset rule is tests/build/test_wolfi_workspace_lock.py).
ROLE_LOCKS = {"workspace": "wolfi-workspace.lock"}


def py_install(role: str) -> tuple[str, ...]:
    lock = ROLE_LOCKS.get(role, "wolfi-python.lock")
    return (f"sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/{lock}",
            "source=install_wolfi_python.sh", f"source={lock}")


def test_one_python_base_across_the_roles():
    """One base digest for every stage of every role, and every stage installs the
    one locked Python (docs/base-images.md, plan Revision 3 "Bases")."""
    bases = {from_image(stage[0][1], final=False) for role in ROLES if role not in EXEMPT_BASE
             for stage in stages(role)}
    assert len(bases) == 1, bases
    assert WOLFI.match(next(iter(bases))), bases
    lock = (REPO_ROOT / "build" / "wolfi-python.lock").read_text()
    assert re.search(r"^python-3\.14=3\.14\.", lock, re.M), "the lock pins no Python 3.14"
    for role in ROLES:
        if role in EXEMPT_BASE:
            continue
        for stage in stages(role):
            runs = [rest for word, rest in stage if word == "RUN"]
            assert len(runs) >= 2, f"{role}: a stage without the Python install"
            assert all(n in runs[1] for n in py_install(role)), \
                f"{role}: the second RUN of every stage must install the locked Python"


@pytest.mark.parametrize("role", ROLES)
def test_check_arch_is_the_first_run_of_every_stage(role):
    for stage in stages(role):
        runs = [i for i, (word, _) in enumerate(stage) if word == "RUN"]
        assert runs, f"{role}: a stage without RUN"
        first = stage[runs[0]][1]
        assert "check_arch.sh" in first and "from=bpbuild" in first, (role, first)
        args = [i for i, (word, rest) in enumerate(stage) if word == "ARG" and rest == "TARGETARCH"]
        assert args and args[0] < runs[0], f"{role}: ARG TARGETARCH must come before check_arch"


@pytest.mark.parametrize("role", ROLES)
def test_no_add_instruction(role):
    assert "ADD" not in [word for word, _ in instructions(role)], role


@pytest.mark.parametrize("role", ROLES)
def test_final_user_is_the_compose_user(role):
    users = [rest for word, rest in stages(role)[-1] if word == "USER"]
    assert users, f"{role}: the final stage sets no USER"
    assert users[-1] == compose_users()[role], (role, users[-1])
    assert re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", users[-1]), (role, users[-1])


# Roles whose /opt/bp/bin/healthcheck is the gateway's: the -python-services image's own file,
# taken through the named build context bpgateway, never a second copy in the role's rootfs
# (M4 slice S8: the exporter runs under stack-gateway, so its container's Docker check asks
# the gateway's one verdict, as every -python-services container's does). -node-services
# (Task 2.6) ships the same file the same way (tests/unit/test_node_services_image.py).
GATEWAY_HEALTHCHECK = {"workspace", "node-services"}
GATEWAY_ROOTFS = IMAGES / "python-services" / "rootfs"


@pytest.mark.parametrize("role", ROLES)
def test_role_ships_an_executable_healthcheck(role):
    own = IMAGES / role / "rootfs" / "opt" / "bp" / "bin" / "healthcheck"
    copies = [rest for word, rest in stages(role)[-1]
              if word == "COPY" and rest.split()[-1] == "/opt/bp/bin/healthcheck"]
    if role in GATEWAY_HEALTHCHECK:
        assert not own.exists(), f"{role}: a second copy of the gateway's healthcheck"
        assert copies == ["--from=bpgateway opt/bp/bin/healthcheck /opt/bp/bin/healthcheck"], \
            (role, copies)
        check = GATEWAY_ROOTFS / "opt" / "bp" / "bin" / "healthcheck"
    else:
        assert copies == [], (role, copies)
        check = own
    assert check.is_file(), role
    assert os.access(check, os.X_OK), role


@pytest.mark.parametrize("role", ROLES)
def test_final_stage_removes_pip_and_checks_it(role):
    """pip, its vendored libraries and ensurepip's wheel are build tools (5 of the
    base's fixable HIGH findings); the runtime stage removes them and fails the
    build if any survives. A builder stage may keep pip (Task 1.5's venv build)."""
    runs = [rest for word, rest in stages(role)[-1] if word == "RUN"]
    removal = [r for r in runs if "site-packages/pip" in r and "ensurepip" in r]
    assert len(removal) == 1, f"{role}: no single pip-removal RUN in the final stage"
    step = removal[0]
    assert "py=/usr/lib/python3.14;" in step, role
    for needle in ('"$py/site-packages/pip"', '"$py/ensurepip"', "pip-*.dist-info",
                   "/usr/share/python-wheels", "/usr/bin/pip3", "import pip", "import ensurepip",
                   "-name pip -o", "-name 'pip[0-9]*'", "-name 'pip-*'", "setuptools*", "*.whl",
                   "exit 1"):
        assert needle in step, (role, needle)
    # The leftover search excludes nothing by name.
    assert not re.findall(r"!\s+-name", step), role
    assert "check_arch.sh" in runs[0], f"{role}: the arch guard must stay the first RUN"


def test_every_verified_fetch_names_a_lock_entry_and_the_builds_architecture():
    """Every build/fetch_verified.py call, in any role: run with `python3 -I` from the bind-mounted
    build context, on build/third-party.lock, for an entry that lock has, for the build's own
    architecture variable, never in the final stage's last word (the fetcher is a build tool:
    it is bind-mounted, not copied), and nothing is piped into a shell."""
    import tomllib
    entries = set(tomllib.loads((REPO_ROOT / "build" / "third-party.lock").read_text()))
    call = re.compile(r"(\S+) (\S+) /tmp/bp-build/fetch_verified\.py (\S+) (\S+) (\S+) (\S+)")
    used = set()
    for role in ROLES:
        for stage in stages(role):
            for word, rest in stage:
                if "fetch_verified" not in rest:
                    continue
                assert word == "RUN", (role, word)
                assert "source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py" in rest, role
                assert "source=third-party.lock,target=/tmp/bp-build/third-party.lock" in rest, role
                calls = call.findall(rest)
                assert len(calls) == rest.count("fetch_verified.py /"), (role, rest)
                for python, flag, lock, name, arch, dest in calls:
                    assert (python, flag, lock) == ("python3", "-I", "/tmp/bp-build/third-party.lock"), role
                    assert name in entries, (role, name)
                    assert arch in ('"$TARGETARCH"', '"$BUILDARCH"'), (role, arch)
                    assert dest.startswith("/") and "$" not in dest, (role, dest)
                    used.add(name)
                assert not re.search(r"\|\s*(?:sh|bash|python3?)\b", rest), role
            assert not [rest for word, rest in stage if word == "COPY" and "fetch_verified" in rest]
    # Every entry of the lock is fetched by some image, except s6-overlay (no image carries it
    # since Milestone 3, slice S1; the lock still lists it) and better-sqlite3, which
    # -node-services' builder fetches inside memory's build script (Task 2.2; the merge of #38's
    # candidate), checked here on that script instead.
    assert used == entries - {"s6-overlay", "better-sqlite3"}, (used, entries)
    script = (REPO_ROOT / "build" / "components" / "memory.sh").read_text()
    assert script.count('python3 -I "$B/fetch_verified.py" "$B/third-party.lock" better-sqlite3 '
                        '"$ARCH"') == 1
