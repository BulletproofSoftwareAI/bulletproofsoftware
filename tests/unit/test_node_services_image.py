"""The -node-services role image (plan Revision 8, owner's answer 3; Task 2.6 builds it first).

Every container of this image runs one Node service behind the SAME gateway as -python-services:
the stack's one Python (build/wolfi-python.lock) runs stack-gateway, stack-gateway-check,
run-bounded and the health check, and the secret helper reads through the one reader. The
image copies those files from the python-services and init rootfs (named build contexts), so
there is one file of each, not a fork. Node comes from build/wolfi-node.lock; npm exists only in
the builder stage (build/wolfi-npm.lock). Users come from the image's own services table, the
7500 range (call 2).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
NODE = REPO / "images" / "node-services"
DOCKERFILE = NODE / "Dockerfile"
PY_ROOT = REPO / "images" / "python-services" / "rootfs"
INIT_ROOT = REPO / "images" / "init" / "rootfs"
TABLE = NODE / "rootfs" / "opt" / "bp" / "etc" / "services"
PY_TABLE = PY_ROOT / "opt" / "bp" / "etc" / "services"
SECRET_GROUPS = INIT_ROOT / "opt" / "bp" / "etc" / "secret-groups"

# The gateway's files, taken from the python-services rootfs (context bpgateway), and the
# secret helper's, from the init rootfs (context bpinit), each to the same path.
GATEWAY_FILES = ("opt/bp/libexec/stack-gateway", "opt/bp/libexec/stack-gateway-check",
                 "opt/bp/libexec/run-bounded", "opt/bp/bin/healthcheck")
INIT_FILES = ("opt/bp/lib/secret", "opt/bp/lib/secretfile.py", "opt/bp/etc/placeholders.txt")
BOTH = "sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock /tmp/bp-build/wolfi-node.lock"


def instructions(stage_text: str) -> list[tuple[str, str]]:
    joined = re.sub(r"\\\n", " ", stage_text)
    out = []
    for line in joined.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        out.append((word.upper(), rest.strip()))
    return out


def stages() -> list[list[tuple[str, str]]]:
    result: list[list[tuple[str, str]]] = []
    for ins in instructions(DOCKERFILE.read_text()):
        if ins[0] == "FROM":
            result.append([])
        result[-1].append(ins)
    return result


def table_rows(path: Path = TABLE) -> list[tuple[str, ...]]:
    return [tuple(line.split()) for line in path.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def test_the_image_has_a_builder_and_a_runtime_stage():
    s = stages()
    assert len(s) == 2, [st[0] for st in s]
    assert s[0][0][1].endswith(" AS builder"), s[0][0]
    assert " AS " not in s[1][0][1], s[1][0]


def test_both_stages_install_the_stack_python_and_the_node_lock():
    for stage in stages():
        runs = [rest for word, rest in stage if word == "RUN"]
        assert BOTH in runs[1], runs[1]
        assert "source=wolfi-node.lock" in runs[1], runs[1]


def test_npm_is_installed_in_the_builder_stage_only():
    builder, runtime = stages()
    install = [rest for word, rest in builder if word == "RUN"][1]
    assert install.endswith("/tmp/bp-build/wolfi-npm.lock"), install
    assert "source=wolfi-npm.lock" in install, install
    assert not [rest for _, rest in runtime if "wolfi-npm.lock" in rest or "npm ci" in rest]


def test_the_runtime_stage_fails_the_build_if_a_package_manager_survives():
    runtime = stages()[1]
    checks = [rest for word, rest in runtime if word == "RUN" and "command -v npm" in rest]
    assert len(checks) == 1, "one RUN in the runtime stage refuses npm, npx, corepack, yarn and pnpm"
    step = checks[0]
    for needle in ("command -v npm", "command -v npx", "command -v corepack", "command -v yarn",
                   "command -v pnpm", "-name npm", "-name npx", "-name corepack", "exit 1"):
        assert needle in step, needle


def test_the_gateway_and_the_secret_reader_are_the_same_files_as_python_services():
    """One file of each (step A's review 4 and 5 rules apply unchanged): the Node image copies
    them from the rootfs they live in and keeps no copy of its own, so they cannot drift."""
    runtime = stages()[1]
    copies = [rest for word, rest in runtime if word == "COPY"]
    for f in GATEWAY_FILES:
        assert f"--from=bpgateway {f} /{f}" in copies, f
        assert (PY_ROOT / f).is_file(), f
        assert not (NODE / "rootfs" / f).exists(), f"{f} is forked into images/node-services"
    for f in INIT_FILES:
        assert f"--from=bpinit {f} /{f}" in copies, f
        assert not (NODE / "rootfs" / f).exists(), f"{f} is forked into images/node-services"
    py = (REPO / "images" / "python-services" / "Dockerfile").read_text()
    for f in INIT_FILES:
        assert f"COPY --from=bpinit {f} /{f}" in py, f
    # python-services ships the gateway files from its own rootfs, which is this context.
    for f in GATEWAY_FILES:
        assert (PY_ROOT / f).is_file()


def test_the_entrypoint_is_the_gateway_and_no_supervisor_ships():
    runtime = stages()[1]
    assert ("ENTRYPOINT", '["/opt/bp/libexec/stack-gateway"]') in runtime
    text = DOCKERFILE.read_text()
    assert "s6-overlay" not in text.replace("no s6-overlay", "")
    assert not (NODE / "rootfs" / "etc" / "s6-overlay").exists()


def test_the_services_table_is_the_7500_range_and_matches_the_service_directories():
    rows = table_rows()
    names = [r[0] for r in rows]
    assert all(len(r) == 2 for r in rows), rows
    assert all(re.fullmatch(r"75[0-9]{2}", r[1]) for r in rows), rows
    assert len(set(r[1] for r in rows)) == len(rows), rows
    services = NODE / "rootfs" / "opt" / "bp" / "services"
    present = sorted(p.name for p in services.iterdir()) if services.is_dir() else []
    assert present == sorted(names), (present, names)
    for name in names:
        for f in ("run", "data/check", "data/probe"):
            assert (services / name / f).is_file(), (name, f)
    # No uid of this image is another image's or a secret group's.
    py_uids = {r[1] for r in table_rows(PY_TABLE)}
    gids = {r[1] for r in table_rows(SECRET_GROUPS)}
    assert not {r[1] for r in rows} & (py_uids | gids), rows


def test_the_build_creates_a_user_per_row_and_refuses_a_uid_outside_the_range():
    runtime = stages()[1]
    users = [rest for word, rest in runtime if word == "RUN" and "/opt/bp/etc/services" in rest
             and "adduser" in rest]
    assert len(users) == 1, users
    step = users[0]
    for needle in ("75[0-9][0-9])", "outside 7500-7599", "data/probe", "has no row in",
                   "lists no service", 'addgroup -S -g "$uid" "$svc"',
                   'adduser -S -D -H -u "$uid" -G "$svc"'):
        assert needle in step, needle


def test_nothing_under_opt_bp_is_writable_by_any_service_user():
    runtime = stages()[1]
    step = [rest for word, rest in runtime if word == "RUN" and "writable by" in rest]
    assert len(step) == 1, step
    assert "-user \"$uid\"" in step[0] and "-perm -0002" in step[0], step[0]


@pytest.mark.parametrize("arg", ["PYTHONDONTWRITEBYTECODE=1"])
def test_the_runtime_writes_no_bytecode_on_the_read_only_root(arg):
    assert ("ENV", arg) in stages()[1]


# --- Task 2.2, M2: the image as memory's role (plan Revision 8, owner's answer 3) ------------
#
# memory's governance HTTP (uid 7500) is the first and, in release one, the only service of
# this image: compose's `memory` block builds it (ROLE_BUILDER), and the image's default user is
# that container's. agent-economics is out of release one (scope cut of 2026-11-17), so nothing
# here names it.
BUILDER = ("memory", "7500")


def test_the_dockerfile_copies_exactly_the_gateway_files_from_python_services():
    """M2: the gateway, its self-check, run-bounded and bin/healthcheck come from
    images/python-services/rootfs through the one named context, and nothing else does."""
    copies = [rest.split()[1:] for word, rest in stages()[1]
              if word == "COPY" and rest.startswith("--from=bpgateway ")]
    assert copies == [[f, f"/{f}"] for f in GATEWAY_FILES], copies
    assert not [rest for word, rest in stages()[0] if "bpgateway" in rest]


def test_the_default_user_is_the_builder_container_s():
    runtime = stages()[1]
    users = [rest for word, rest in runtime if word == "USER"]
    assert users == [f"{BUILDER[1]}:{BUILDER[1]}"], users


def test_agent_economics_runs_as_its_own_user_and_its_setup_as_another():
    """v1.0.8. Its own web dashboard is not in the image: the home app shows the figures."""
    rows = dict(line.split() for f in ("services", "oneshots")
                for line in (TABLE.parent / f).read_text().splitlines()
                if line and not line.startswith("#"))
    assert (rows["agent-economics"], rows["economics-setup"]) == ("7503", "7504")
    assert not (TABLE.parents[1] / "services" / "economics-setup").exists()


# --- Task 2.2, M4 and M6: memory's two containers -----------------------------------------
#
# memory (the governance HTTP, M4) is the table's first service; memory-mcp (F3, uid 7501),
# memory's MCP server for the terminal, its second. memory-setup (M6), the store
# setup, is a one-shot: no gateway child, no relay probe and no light, so it has no service
# directory; it gets its own user (least privilege: it never holds the governance key) from a
# second table, the one-shots, in the same 7500 range, and its entrypoint is its launcher.
ONESHOTS = NODE / "rootfs" / "opt" / "bp" / "etc" / "oneshots"
LIBEXEC = NODE / "rootfs" / "opt" / "bp" / "libexec"


def test_the_services_table_holds_memory_and_agent_economics():
    assert table_rows() == [BUILDER, ("memory-mcp", "7501"), ("agent-economics", "7503")]


def test_the_one_shots_table_holds_the_two_setups_with_their_own_uids():
    rows = table_rows(ONESHOTS)
    assert rows == [("memory-setup", "7502"), ("economics-setup", "7504")]
    assert not {r[1] for r in rows} & {r[1] for r in table_rows()}
    py_uids = {r[1] for r in table_rows(PY_TABLE)}
    gids = {r[1] for r in table_rows(SECRET_GROUPS)}
    assert not {r[1] for r in rows} & (py_uids | gids), rows
    for name, _ in rows:
        launcher = LIBEXEC / name
        assert launcher.is_file(), launcher
        assert not (NODE / "rootfs" / "opt" / "bp" / "services" / name).exists(), name


def test_the_build_creates_the_one_shot_users_and_checks_their_launchers():
    runtime = stages()[1]
    steps = [rest for word, rest in runtime if word == "RUN" and "/opt/bp/etc/oneshots" in rest
             and "adduser" in rest]
    assert len(steps) == 1, steps
    for needle in ("75[0-9][0-9])", "outside 7500-7599", '[ -x "/opt/bp/libexec/$svc" ]',
                   '[ ! -e "/opt/bp/services/$svc" ]', "is also a service uid",
                   'addgroup -S -g "$uid" "$svc"', 'adduser -S -D -H -u "$uid" -G "$svc"'):
        assert needle in steps[0], needle
    writable = [rest for word, rest in runtime if word == "RUN" and "writable by" in rest]
    assert len(writable) == 1 and "/opt/bp/etc/oneshots" in writable[0], writable
