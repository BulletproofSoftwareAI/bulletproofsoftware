"""build/measure.py: the pure parts, and the whole run against a faked docker.

Offline: ``subprocess.run`` is replaced by ``FakeDocker``, which answers the
docker, git and sysctl calls the script makes and records every argv, so the
tests can check what was created and what was removed. The readiness rule is
the harness's own ``Stack.wait_healthy`` (pinned by identity below and tested in
tests/unit/test_compose_harness.py); here it is replaced, since it speaks HTTP.
"""

from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "build"))
import measure as mz  # noqa: E402

ch = mz.ch
HEX = "0123456789ab"
PROJECT, TAG = f"bp-measure-{HEX}", f"measure-{HEX}"
MiB = 1024 ** 2


# --- ids, environment, the stack object --------------------------------------


def test_ids_shape_and_uniqueness():
    pairs = {mz.new_ids() for _ in range(200)}
    assert len(pairs) == 200
    for project, tag in pairs:
        assert mz.PROJECT_RE.match(project) and mz.TAG_RE.match(tag)
        assert project.removeprefix("bp-measure-") == tag.removeprefix("measure-")
    assert mz.new_ids(HEX) == (PROJECT, TAG)


@pytest.mark.parametrize("bad", ["", "0123456789AB", "0123456789a", "../x/../y12", "dev"])
def test_ids_reject_bad_hex(bad):
    with pytest.raises(ValueError):
        mz.new_ids(bad)


def test_the_own_image_variables_are_the_harness_s():
    assert sorted(mz.OWN_IMAGE_VAR.values()) == sorted(ch.OWN_IMAGE_VARS)
    assert tuple(mz.OWN_IMAGE_VAR) == mz.OWN_ROLES
    # Task 2.2: -node-services, built by memory.
    assert mz.OWN_ROLES == ("init", "python-services", "node-services", "workspace", "front")
    assert mz.TARGET_BYTES == 8 * 10 ** 9


ROLE_BUILDERS = {"init": "init", "python-services": "event-router", "node-services": "memory",
                 "workspace": "workspace", "front": "front"}


def _services(extra: dict | None = None) -> tuple[dict, dict]:
    refs = {role: f"r/{role}:measure-x" for role in mz.OWN_ROLES}
    services = {svc: {"image": refs[role], "build": {"context": f"images/{role}"}}
                for role, svc in ROLE_BUILDERS.items()}
    services["firststart"] = {"image": refs["init"]}
    services["postgres"] = {"image": "pg/pg@sha256:" + "1" * 64}
    services.update(extra or {})
    return services, refs


def test_role_builders_find_the_one_container_that_builds_each_role():
    """Plan Revision 8: a role image is built by its first container; the others share its
    image and have no build: key."""
    services, refs = _services({"a2a-gateway": {"image": "r/python-services:measure-x"}})
    assert mz.role_builders(services, refs) == ROLE_BUILDERS
    assert mz.container_images(services, refs) == {
        "init": "init", "firststart": "init", "event-router": "python-services",
        "a2a-gateway": "python-services", "memory": "node-services", "workspace": "workspace",
        "front": "front", "postgres": "postgres"}


@pytest.mark.parametrize("extra, problem", [
    ({"a2a-gateway": {"image": "r/python-services:measure-x", "build": {"context": "x"}}},
     "python-services is built by 2 services"),
    ({"event-router": {"image": "r/python-services:measure-x"}},
     "python-services is built by no service"),
    ({"other": {"image": "r/other:1", "build": {"context": "images/other"}}},
     "compose builds other, which is not an own image"),
])
def test_role_builders_refuse_anything_else(extra, problem):
    services, refs = _services(extra)
    with pytest.raises(mz.PreflightError, match=problem):
        mz.role_builders(services, refs)


def test_measure_env_tags_every_own_image_with_the_run_tag_never_dev():
    base = {"PATH": "/bin", "COMPOSE_FILE": "x.yaml", "COMPOSE_PROJECT_NAME": "other",
            "COMPOSE_PROFILES": "all", "BP_INIT_IMAGE": "someone/else:dev",
            "BP_NAME_PREFIX": "bulletproofsoftware"}
    env = mz.measure_env(base, TAG, PROJECT)
    dev = ch.dev_images()
    # BP_VERSION (Task 8.2, decision 10): the build argument of every own image, from
    # dev.env, because these compose calls name no env file and a build without it fails.
    assert env == {"PATH": "/bin", "BP_NAME_PREFIX": PROJECT, "BP_VERSION": ch.dev_version(),
                   **{var: ref.rpartition(":")[0] + ":" + TAG for var, ref in dev.items()}}
    assert not any(v.endswith(":dev") for v in env.values())


@pytest.mark.parametrize("tag, project", [
    ("dev", PROJECT), (f"measure-{HEX}x", PROJECT), (TAG, f"bp-test-{HEX}"),
    (TAG, "bulletproofsoftware"), (TAG, f"bp-measure-{HEX[:-1]}"),
])
def test_measure_env_refuses_other_tags_and_projects(tag, project):
    with pytest.raises(ValueError):
        mz.measure_env({}, tag, project)


def test_measure_stack_sets_every_attribute_the_harness_stack_sets():
    harness = ch.Stack(f"bp-test-{HEX}", env={})
    stack = mz.MeasureStack(PROJECT, TAG, env={})
    assert set(vars(harness)) <= set(vars(stack))
    assert stack.files == harness.files
    assert stack.base_cmd()[:4] == ["docker", "compose", "-p", PROJECT]


def test_measure_stack_uses_the_harness_readiness_rule_and_cleanup_unchanged():
    for name in ("wait_healthy", "down", "leftovers", "up", "compose", "ps", "config"):
        assert getattr(mz.MeasureStack, name) is getattr(ch.Stack, name), name


# --- native or emulated ------------------------------------------------------


@pytest.mark.parametrize("image, host, server, mode", [
    ("arm64", "arm64", "arm64", "native"),
    ("arm64", "aarch64", "aarch64", "native"),
    ("amd64", "x86_64", "amd64", "native"),
    ("amd64", "arm64", "arm64", "emulated"),      # an amd64 image on Apple Silicon
    ("arm64", "x86_64", "amd64", "emulated"),     # an arm64 image on an amd64 runner
    ("amd64", "arm64", "amd64", "emulated"),      # Docker's VM itself is amd64 on arm64
    ("arm64", "arm64", "amd64", "emulated"),
])
def test_execution_mode(image, host, server, mode):
    got, reason = mz.execution_mode(image, host, server)
    assert got == mode
    assert reason


def test_execution_mode_names_the_mismatch():
    assert mz.execution_mode("amd64", "arm64", "arm64") == (
        "emulated", "the image is amd64 on a arm64 host")
    assert mz.execution_mode("amd64", "arm64", "amd64")[1] == "the Docker server is amd64 on a arm64 host"


@pytest.mark.parametrize("arch", ["", "riscv64", "386", "arm", "unknown"])
def test_an_unknown_architecture_is_refused_not_labelled(arch):
    with pytest.raises(mz.MeasureError, match="unknown architecture"):
        mz.execution_mode(arch, "arm64", "arm64")


def test_overall_mode():
    assert mz.overall_mode(["native", "native"]) == "native"
    assert mz.overall_mode(["native", "emulated"]) == "emulated"
    assert mz.overall_mode([]) == "emulated"


# --- parsing docker output ---------------------------------------------------


@pytest.mark.parametrize("text, size", [("179301301\n", 179301301), ("0", 0), (" 42 ", 42)])
def test_parse_size(text, size):
    assert mz.parse_size(text) == size


@pytest.mark.parametrize("text", ["", "179MB", "-1", "1.5", "１２", "<no value>"])
def test_parse_size_refuses_anything_but_digits(text):
    with pytest.raises(mz.MeasureError):
        mz.parse_size(text)


def test_parse_inspect():
    assert mz.parse_inspect("102635772\tarm64\tlinux\tsha256:abc\n") == {
        "size_bytes": 102635772, "architecture": "arm64", "os": "linux", "id": "sha256:abc"}
    for bad in ("102635772\tarm64\tlinux", "x\tarm64\tlinux\tsha256:abc", "\t\t\t"):
        with pytest.raises(mz.MeasureError):
            mz.parse_inspect(bad)


@pytest.mark.parametrize("text, value", [
    ("0B", 0), ("512B", 512), ("1KiB", 1024), ("45.3MiB", round(45.3 * MiB)),
    ("9.996MiB", round(9.996 * MiB)), ("1.5GiB", round(1.5 * 1024 ** 3)), ("2TiB", 2 * 1024 ** 4),
    ("100kB", 100_000), ("1.2MB", 1_200_000), ("3GB", 3_000_000_000), ("12 MiB", 12 * MiB),
])
def test_parse_mem(text, value):
    assert mz.parse_mem(text) == value


@pytest.mark.parametrize("text", ["", "--", "12", "12XiB", "MiB", "-3MiB", "1,5MiB", "12mib"])
def test_parse_mem_refuses_unknown_figures(text):
    with pytest.raises(mz.MeasureError):
        mz.parse_mem(text)


STATS = "\n".join(json.dumps(row) for row in [
    {"BlockIO": "0B / 0B", "CPUPerc": "0.05%", "Container": "a1", "ID": "a1",
     "MemPerc": "0.07%", "MemUsage": "45.3MiB / 62.68GiB", "Name": f"{PROJECT}-postgres",
     "NetIO": "1kB / 0B", "PIDs": "7"},
    {"MemUsage": "9.996MiB / 62.68GiB", "Name": f"{PROJECT}-valkey"},
]) + "\n"


def test_parse_stats():
    assert mz.parse_stats(STATS) == {f"{PROJECT}-postgres": round(45.3 * MiB),
                                     f"{PROJECT}-valkey": round(9.996 * MiB)}
    assert mz.parse_stats("\n \n") == {}


@pytest.mark.parametrize("text, problem", [
    ("not json", "not JSON"),
    ('["a"]', "no Name or MemUsage"),
    ('{"Name": "x"}', "no Name or MemUsage"),
    ('{"Name": "", "MemUsage": "1MiB / 2GiB"}', "no Name or MemUsage"),
    ('{"Name": "x", "MemUsage": "1MiB"}', "unexpected MemUsage"),
    ('{"Name": "x", "MemUsage": "1MiB / 2GiB"}\n{"Name": "x", "MemUsage": "1MiB / 2GiB"}', "twice"),
])
def test_parse_stats_refuses_malformed_output(text, problem):
    with pytest.raises(mz.MeasureError, match=problem):
        mz.parse_stats(text)


def test_summarize_ram_median_max_and_total():
    samples = [{"a": 10, "b": 100}, {"a": 30, "b": 100}, {"a": 20, "b": 130}]
    got = mz.summarize_ram(samples, ["b", "a"])
    assert got["containers"] == {"a": {"median_bytes": 20, "max_bytes": 30},
                                 "b": {"median_bytes": 100, "max_bytes": 130}}
    # totals per sample: 110, 130, 150
    assert got["total"] == {"median_bytes": 130, "max_bytes": 150}
    assert got["samples_bytes"] == samples


def test_summarize_ram_even_count_median():
    got = mz.summarize_ram([{"a": 1}, {"a": 4}], ["a"])
    assert got["containers"]["a"] == {"median_bytes": 2, "max_bytes": 4}  # round(2.5) is 2


@pytest.mark.parametrize("samples, expected", [
    ([], ["a"]),
    ([{"a": 1}, {"a": 1, "b": 2}], ["a"]),
    ([{"a": 1}, {}], ["a"]),
    ([{"a": 1, "b": 1}, {"b": 1}], ["a", "b"]),
    ([{"a": 1}], ["a", "b"]),
])
def test_summarize_ram_refuses_a_container_that_came_or_went(samples, expected):
    with pytest.raises(mz.MeasureError):
        mz.summarize_ram(samples, expected)


def test_dockerfile_facts():
    text = ("# syntax=docker/dockerfile:1\n"
            "FROM --platform=$BUILDPLATFORM base/one@sha256:1 AS builder\n"
            "RUN --mount=type=cache,target=/root/.cache/go true\n"
            "RUN --mount=type=bind,from=bpbuild,source=x,target=/x true\n"
            "FROM builder AS second\n"
            "from base/two:1\n"
            "FROM base/one@sha256:1\n"
            "RUN --mount=target=/c,type=cache true\n")
    assert mz.dockerfile_facts(text) == {"bases": ["base/one@sha256:1", "base/two:1"],
                                         "cache_mounts": 2}


def test_the_role_dockerfiles_parse():
    for svc in mz.OWN_ROLES:
        facts = mz.dockerfile_facts((REPO_ROOT / "images" / svc / "Dockerfile").read_text())
        assert facts["bases"], svc
        assert all("@sha256:" in base for base in facts["bases"]), facts


# --- staged components -------------------------------------------------------


# Every component with a build/components/NAME.files listing (Task 2.7 added a2a-gateway,
# Task 2.5 metrics-engine, Task 2.10 docs-portal, Task 2.8 runtime-security, Task 2.2
# memory, Task 2.3 compliance; Task 4.2, M4 slice S5, the marketplace and the six plugins of
# the workspace's seed; v1.0.8, agent-economics). Each is staged at its lock commit; the one
# under test gets ``commit`` and ``skip``.
STAGED_NAMES = ["a2a-gateway", "agent-economics", "authz-broker", "compliance",
                "conductor-dev", "conductor-kernel", "context-guard", "docs-portal",
                "event-router", "governance", "marketplace", "memory", "metrics-engine",
                "orchestrator", "runtime-security", "validation-gate"]
STAGED = tuple(STAGED_NAMES)
# The one listed component locked to a branch: the marketplace has no release tag yet
# (components.lock).
BRANCH_LOCKED = {"marketplace": "branch main"}


def _built() -> list[str]:
    """Every component with a build/components/NAME.files (staged for the image build)."""
    return sorted(p.name.removesuffix(".files")
                  for p in (REPO_ROOT / "build" / "components").glob("*.files"))


def _stage(tmp_path: Path, commit: str, skip: str | None = None,
           name: str = "event-router") -> Path:
    """Stage every listed component at its lock commit, except ``name``, which gets
    ``commit`` and lacks ``skip``."""
    for comp in STAGED_NAMES:
        root = tmp_path / comp
        root.mkdir(parents=True)
        (root / "COMMIT").write_text((commit if comp == name else _locked_commit(comp)) + "\n")
        listing = REPO_ROOT / "build" / "components" / f"{comp}.files"
        for rel in mz.sc.read_file_list(listing):
            if comp == name and rel == skip:
                continue
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x")
    return tmp_path


def _locked_commit(name: str = "event-router") -> str:
    return mz.fc.load_lock(mz.LOCK_FILE, REPO_ROOT)[name].commit


def test_every_listed_component_is_staged():
    listed = sorted(p.name.removesuffix(".files")
                    for p in (REPO_ROOT / "build" / "components").glob("*.files"))
    assert listed == STAGED_NAMES


def test_check_staged_accepts_the_locked_commit(tmp_path):
    got = mz.check_staged(staged=_stage(tmp_path, _locked_commit()))
    assert [g["name"] for g in got] == _built() and "metrics-engine" in _built()
    assert [(g["name"], g["commit"]) for g in got] == [(n, _locked_commit(n)) for n in STAGED]
    assert got == [{"name": n, "ref": g["ref"], "commit": _locked_commit(n)}
                   for n, g in zip(STAGED_NAMES, got)]
    assert len(got) == len(STAGED_NAMES)
    for g in got:
        if g["name"] in BRANCH_LOCKED:
            assert g["ref"] == BRANCH_LOCKED[g["name"]], g
        else:
            assert g["ref"].startswith("tag "), g


@pytest.mark.parametrize("name", STAGED_NAMES)
def test_check_staged_refuses_each_component_at_another_commit(tmp_path, name):
    with pytest.raises(mz.PreflightError, match=f"{name}: staged commit f+ is not the "
                                                "components.lock commit"):
        mz.check_staged(staged=_stage(tmp_path, "f" * 40, name=name))


def test_check_staged_refuses_another_commit(tmp_path):
    with pytest.raises(mz.PreflightError, match="is not the components.lock commit"):
        mz.check_staged(staged=_stage(tmp_path, "f" * 40))


def test_check_staged_refuses_a_missing_path_or_no_staging(tmp_path):
    with pytest.raises(mz.PreflightError, match="lacks LICENSE"):
        mz.check_staged(staged=_stage(tmp_path / "a", _locked_commit(), skip="LICENSE"))
    with pytest.raises(mz.PreflightError, match="is not staged"):
        mz.check_staged(staged=tmp_path / "empty")


# --- Markdown ----------------------------------------------------------------


def _result(own_arch: str = "arm64", host: str = "arm64") -> dict:
    mode_of = {a: mz.execution_mode(a, host, host) for a in ("arm64", "amd64")}
    images = []
    for svc, size, secs in (("init", 102_635_772, 41.25), ("python-services", 179_301_301, 95.0),
                            ("front", 175_000_000, 300.04)):
        mode, why = mode_of[own_arch]
        images.append({"service": svc, "kind": "own", "architecture": own_arch, "mode": mode,
                       "mode_reason": why, "size_bytes": size, "cold_build_seconds": secs})
    mode, why = mode_of[host]
    images.append({"service": "postgres", "kind": "vendor", "architecture": host, "mode": mode,
                   "mode_reason": why, "size_bytes": 500_000_000, "cold_build_seconds": None})
    overall = mz.overall_mode([i["mode"] for i in images])
    return {
        "measured_at": "2026-11-14T10:00:00Z", "command": "python3 build/measure.py --samples 5",
        "repo": {"commit": "a" * 40, "dirty": False, "changed_paths": 0},
        "machine": {"host": {"architecture": host, "system": "Darwin 27.2.0",
                             "cpu_model": "Apple M4 Max", "cpus": 16, "memory_bytes": 128 * 1024 ** 3},
                    "docker": {"server_arch": host, "server_version": "29.9.3",
                               "compose_version": "5.7.0", "buildx_version": "v0.38.1",
                               "operating_system": "Docker Desktop",
                               "storage_driver": "overlayfs (io.containerd.snapshotter.v1)",
                               "cpus": 12, "memory_bytes": 8 * 1024 ** 3}},
        "mode": overall, "images": images,
        "start_to_ready": {"seconds": 38.44, "mode": overall},
        "idle_ram": {"mode": overall, "samples": 5, "interval_seconds": 3.0,
                     "not_running": ["init"],
                     "containers": {"postgres": {"median_bytes": 40 * MiB, "max_bytes": 41 * MiB},
                                    "front": {"median_bytes": 20 * MiB, "max_bytes": 22 * MiB}},
                     "images": {"postgres": "postgres", "front": "front"},
                     "target_bytes": 8 * 10 ** 9,
                     "total": {"median_bytes": 60 * MiB, "max_bytes": 63 * MiB}},
    }


def test_render_markdown_native():
    md = mz.render_markdown(_result())
    assert md.startswith("### arm64, native\n")
    assert "EMULATED" not in md and "emulated" not in md
    assert "at commit `" + "a" * 40 + "` (clean tree)" in md
    assert "| init | own | arm64 | native | 102635772 | 102.6 | 41.2 |" in md
    assert "| postgres | vendor | arm64 | native | 500000000 | 500.0 | not built (vendor image) |" in md
    assert "| own images, total | own | | native | 456937073 | 456.9 | 436.3 |" in md
    assert "| Start to ready (s) | native | 38.4 |" in md
    # Plan Revision 8, call 8: the per-service containers table names each container's image,
    # and the idle total is set against the 8 GB target (8 * 10^9 bytes, 7629.4 MiB).
    assert "| Container | Image | Mode | Median (MiB) | Max (MiB) |" in md
    assert "| postgres | postgres | native | 40.0 | 41.0 |" in md
    assert "| **total** | | native | **60.0** | **63.0** |" in md
    assert ("Against the 8 GB target (8 x 10^9 bytes, 7629.4 MiB): the idle median total is "
            "60.0 MiB, 0.8 % of it.") in md
    assert "| Given to Docker | 12 CPUs, 8.0 GiB memory |" in md
    assert "one-shot, exited 0): init." in md


def test_render_markdown_labels_every_emulated_number():
    md = mz.render_markdown(_result(own_arch="amd64"))
    assert md.startswith("### arm64, emulated\n")
    assert "> [!warning] EMULATED: the image is amd64 on a arm64 host." in md
    for line in md.splitlines():
        if line.startswith(("| init ", "| python-services ", "| front ", "| Start to ready",
                            "| **total**", "| own images")):
            assert "| emulated |" in line, line
    # the vendor image itself ran natively and says so
    assert "| postgres | vendor | arm64 | native |" in md


def test_render_markdown_flags_a_dirty_tree():
    result = _result()
    result["repo"]["dirty"] = True
    assert "UNCOMMITTED CHANGES PRESENT" in mz.render_markdown(result)


# --- the whole run against a faked docker ------------------------------------


class FakeDocker:
    """Answers the commands measure.py runs; records every argv.

    ``clock`` is the monotonic clock measure.py reads (the ``fake`` fixture wires
    it in). A build of SERVICE advances it by ``build_seconds[SERVICE]``, ``up``
    by ``up_seconds`` and the readiness wait by ``ready_seconds``, so the timed
    numbers in the record have exact expected values.
    """

    def __init__(self, *, own_arch="arm64", server_arch="arm64", vendor_present=True,
                 existing=(), fail_build=None, up_error=None, leftovers=(), dirty=False,
                 build_seconds=None, up_seconds=0.0, ready_seconds=0.0, timeout_build=None,
                 unready_after_stats=False):
        self.calls: list[list[str]] = []
        self.own_arch, self.server_arch = own_arch, server_arch
        self.fail_build, self.up_error = fail_build, up_error
        self.leftover_names, self.dirty = list(leftovers), dirty
        self.images: dict[str, str] = {ref: "arm64" for ref in existing}
        self.images[BASE] = server_arch
        if vendor_present:
            self.images.update({ref: server_arch for ref in VENDOR.values()})
        self.up = False
        self.clock = 1000.0
        self.build_seconds = dict(build_seconds or {})
        self.up_seconds, self.ready_seconds = up_seconds, ready_seconds
        self.timeout_build = timeout_build
        self.build_timeouts: dict[str, float | None] = {}
        self.unready_after_stats, self.unready = unready_after_stats, False
        self.stats_calls = 0

    @staticmethod
    def done(cmd, out="", rc=0, err=""):
        return subprocess.CompletedProcess(cmd, rc, out, err)

    def __call__(self, cmd, **kwargs):
        cmd = list(cmd)
        self.calls.append(cmd)
        if cmd[0] == "sysctl":
            return self.done(cmd, {"machdep.cpu.brand_string": "Apple M-test\n",
                                   "hw.memsize": str(16 * 1024 ** 3)}[cmd[2]])
        if cmd[0] == "git":
            if "rev-parse" in cmd:
                return self.done(cmd, "c" * 40 + "\n")
            return self.done(cmd, " M build/measure.py\n" if self.dirty else "")
        assert cmd[0] == "docker", cmd
        if cmd[1] == "compose" and "-p" in cmd:
            return self.compose(cmd, cmd[cmd.index("-p") + 1], kwargs.get("env") or {},
                                kwargs.get("timeout"))
        if cmd[1:3] == ["version", "--format"]:
            return self.done(cmd, json.dumps({"Client": {"Version": "29.0.1"},
                                              "Server": {"Version": "29.0.1",
                                                         "Arch": self.server_arch, "Os": "linux"}}))
        if cmd[1:3] == ["info", "--format"]:
            return self.done(cmd, json.dumps({
                "NCPU": 8, "MemTotal": 8 * 1024 ** 3, "OperatingSystem": "Test OS",
                "Driver": "overlay2", "DriverStatus": [["Backing Filesystem", "extfs"]],
                "Name": "private-daemon-host", "Architecture": "aarch64"}))
        if cmd[1:] == ["compose", "version", "--short"]:
            return self.done(cmd, "5.0.0\n")
        if cmd[1:] == ["buildx", "version"]:
            return self.done(cmd, "github.com/docker/buildx v0.30.0 0123abc\n")
        if cmd[1:3] == ["image", "inspect"]:
            ref = cmd[-1]
            if ref not in self.images:
                return self.done(cmd, rc=1, err=f"Error response from daemon: No such image: {ref}")
            return self.done(cmd, f"{1000 + len(ref)}\t{self.images[ref]}\tlinux\tsha256:{len(ref)}\n")
        if cmd[1:3] == ["image", "rm"]:
            assert cmd[3] in self.images, cmd
            del self.images[cmd[3]]
            return self.done(cmd, f"Untagged: {cmd[3]}\n")
        if cmd[1] == "stats":
            self.stats_calls += 1
            if self.unready_after_stats:
                self.unready = True  # qdrant turns unhealthy while RAM is being sampled
            names = cmd[cmd.index("{{json .}}") + 1:]
            return self.done(cmd, "".join(json.dumps({"Name": n, "MemUsage": f"{10 + i}MiB / 8GiB"})
                                          + "\n" for i, n in enumerate(names)))
        if cmd[1] in ("ps", "volume", "network"):
            return self.done(cmd, "".join(f"{n}\n" for n in self.leftover_names))
        raise AssertionError(f"unexpected command {cmd}")

    def compose(self, cmd, project, env, timeout=None):
        assert project.startswith("bp-measure-"), cmd
        sub = cmd[cmd.index("-f", cmd.index("-f") + 1) + 2:]
        if sub[:3] == ["config", "--format", "json"]:
            return self.done(cmd, json.dumps(config_for(env)))
        if "build" in sub:
            svc = sub[-1]
            assert sub[sub.index("build"):] == ["build", "--no-cache", svc], sub
            self.build_timeouts[svc] = timeout
            if svc == self.timeout_build:
                raise subprocess.TimeoutExpired(cmd, timeout)
            if svc == self.fail_build:
                return self.done(cmd, "#5 ERROR: boom\n", rc=17)
            self.clock += self.build_seconds.get(svc, 0.0)
            role = {b: r for r, b in ROLE_BUILDERS.items()}[svc]
            self.images[env[mz.OWN_IMAGE_VAR[role]]] = self.own_arch
            return self.done(cmd, "built\n")
        if sub[:1] == ["up"]:
            assert sub == ["up", "-d", "--no-build", "--pull", "never"], sub
            if self.up_error:
                return self.done(cmd, rc=1, err=self.up_error)
            self.clock += self.up_seconds
            self.up = True
            return self.done(cmd)
        if sub[:4] == ["ps", "-a", "--format", "json"]:
            def health(svc):
                if svc == "init":
                    return ""
                return "unhealthy" if self.unready and svc == "qdrant" else "healthy"

            rows = [{"Service": svc, "Name": f"{project}-{svc}",
                     "State": "exited" if svc == "init" else "running",
                     "Health": health(svc), "ExitCode": 0}
                    for svc in SERVICES] if self.up else []
            return self.done(cmd, json.dumps(rows))
        if sub == ["down", "-v", "--remove-orphans"]:
            self.up = False
            return self.done(cmd)
        raise AssertionError(f"unexpected compose command {sub}")


BASE = "cgr.dev/chainguard/wolfi-base:latest@sha256:" \
       "d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6"
VENDOR = {"postgres": "pg/pg:16@sha256:" + "1" * 64, "qdrant": "q/q:1@sha256:" + "2" * 64,
          "valkey": "v/v:8@sha256:" + "3" * 64}
# Plan Revision 8: event-router builds the python-services image; a2a-gateway stands for a
# second container of the same image (no build: key), measured on its own row.
SERVICES = ("a2a-gateway", "event-router", "front", "init", "memory", "postgres", "qdrant",
            "valkey", "workspace")


def config_for(env: dict) -> dict:
    services = {svc: {"image": ref} for svc, ref in VENDOR.items()}
    for role, var in mz.OWN_IMAGE_VAR.items():
        svc = ROLE_BUILDERS[role]
        services[svc] = {"image": env[var], "build": {"context": str(REPO_ROOT / "images" / role),
                                                      "dockerfile": "Dockerfile"}}
        if svc != "init":
            services[svc]["depends_on"] = {"init": {"condition": "service_completed_successfully"}}
    services["a2a-gateway"] = {"image": env["BP_PYTHON_SERVICES_IMAGE"], "depends_on": {
        "init": {"condition": "service_completed_successfully"}}}
    return {"services": services}


@pytest.fixture
def fake(monkeypatch):
    holder: dict = {}

    def install(**kwargs) -> FakeDocker:
        docker = FakeDocker(**kwargs)
        monkeypatch.setattr(subprocess, "run", docker)
        holder["docker"] = docker
        return docker

    monkeypatch.setattr(mz.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(mz.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(mz.os, "getloadavg", lambda: (1.5, 1.0, 1.0))
    monkeypatch.setattr(mz, "check_staged", lambda: [{"name": "event-router", "ref": "tag v0",
                                                      "commit": "e" * 40}])
    # measure.py's own clock is the fake docker's; the real time module is untouched.
    monkeypatch.setattr(mz, "time", types.SimpleNamespace(
        monotonic=lambda: holder["docker"].clock, sleep=lambda _s: None))
    monkeypatch.setattr(mz.uuid, "uuid4", lambda: type("U", (), {"hex": HEX + "0" * 20})())

    def ready(self, **kwargs):
        holder["docker"].clock += holder["docker"].ready_seconds

    monkeypatch.setattr(mz.MeasureStack, "wait_healthy", ready)
    for var in (*ch.COMPOSE_ENV_OVERRIDES, "DOCKER_DEFAULT_PLATFORM"):
        monkeypatch.delenv(var, raising=False)
    return install


def own_refs() -> dict[str, str]:
    return mz.MeasureStack(PROJECT, TAG, env={}).own_refs()


def removed(docker: FakeDocker) -> list[str]:
    return [c[3] for c in docker.calls if c[:3] == ["docker", "image", "rm"]]


def downs(docker: FakeDocker) -> list[list[str]]:
    return [c for c in docker.calls if c[-3:] == ["down", "-v", "--remove-orphans"]]


def assert_touched_only_its_own(docker: FakeDocker) -> None:
    """No :dev image, no prune, no forced or by-name removal, one project throughout."""
    for call in docker.calls:
        assert not any(arg.endswith(":dev") for arg in call), call
        assert not {"prune", "rmi", "--rmi", "--force"} & set(call), call
        if call[1:3] in (["network", "rm"], ["volume", "rm"], ["container", "rm"], ["rm", "-f"]):
            raise AssertionError(f"removed by name instead of through compose: {call}")
        if call[:3] == ["docker", "image", "rm"]:
            assert call[3:] == [call[3]] and call[3].endswith(":" + TAG), call
        if call[:2] == ["docker", "compose"] and "-p" in call:
            assert call[call.index("-p") + 1] == PROJECT, call


BUILD_SECONDS = {"init": 61.5, "event-router": 80.0, "memory": 120.0, "workspace": 50.0,
                 "front": 186.5}


def test_a_full_run_records_every_number_and_removes_what_it_built(fake, tmp_path):
    # Each build takes its BUILD_SECONDS; up takes 2.5 s and the readiness wait 15.5 s.
    docker = fake(build_seconds=BUILD_SECONDS, up_seconds=2.5, ready_seconds=15.5)
    out_json, out_md = tmp_path / "m.json", tmp_path / "m.md"
    assert mz.main(["--json", str(out_json), "--markdown", str(out_md), "--samples", "3"]) == 0
    result = json.loads(out_json.read_text())
    assert result["mode"] == "native"
    assert result["repo"] == {"commit": "c" * 40, "dirty": False, "changed_paths": 0}
    assert [i["service"] for i in result["images"]] == [*mz.OWN_ROLES, "postgres", "qdrant",
                                                        "valkey"]
    for img in result["images"]:
        assert img["mode"] == "native" and img["architecture"] == "arm64"
        assert img["size_bytes"] == 1000 + len(img["reference"])
        if img["kind"] == "own":
            assert img["reference"].endswith(":" + TAG)
            assert img["base_images_present_before_build"] == {BASE: True}
            assert img["cache_mounts"] == 0
            assert img["dockerfile"] == f"images/{img['service']}/Dockerfile"
            assert img["built_by"] == ROLE_BUILDERS[img["service"]]
            assert img["cold_build_seconds"] == BUILD_SECONDS[img["built_by"]]
        else:
            assert img["cold_build_seconds"] is None and img["built_by"] is None
    assert result["start_to_ready"]["mode"] == "native"
    # From `up -d` until ready: up (2.5 s) plus the readiness wait (15.5 s), no build time.
    assert result["start_to_ready"]["seconds"] == 18.0
    ram = result["idle_ram"]
    assert ram["not_running"] == ["init"]
    # One row per running container (plan Revision 8), each with its image.
    assert sorted(ram["containers"]) == ["a2a-gateway", "event-router", "front", "memory",
                                         "postgres", "qdrant", "valkey", "workspace"]
    assert ram["images"] == {"a2a-gateway": "python-services", "event-router": "python-services",
                             "front": "front", "memory": "node-services", "postgres": "postgres",
                             "qdrant": "qdrant", "valkey": "valkey", "workspace": "workspace"}
    assert ram["target_bytes"] == 8 * 10 ** 9
    assert len(ram["samples_bytes"]) == 3
    assert ram["total"]["median_bytes"] == sum((10 + i) * MiB for i in range(8))
    assert result["machine"]["docker"]["cpus"] == 8
    assert result["machine"]["host"]["cpu_model"] == "Apple M-test"
    # Builds ran one at a time, in order, without cache.
    builds = [c[-1] for c in docker.calls if "--no-cache" in c]
    assert builds == [ROLE_BUILDERS[role] for role in mz.OWN_ROLES]
    # Cleanup: compose down for this project, then exactly the four images it built.
    assert len(downs(docker)) == 1
    assert sorted(removed(docker)) == sorted(own_refs().values())
    assert_touched_only_its_own(docker)
    md = out_md.read_text()
    assert md == mz.render_markdown(result)
    assert "| a2a-gateway | python-services | native |" in md
    assert "| event-router | python-services | native |" in md
    assert "| memory | node-services | native |" in md
    assert "| Start to ready (s) | native | 18.0 |" in md
    # The cold build seconds: 61.5 + 80.0 + 120.0 + 50.0 + 186.5 = 498.0 (memory added 120.0).
    assert "| own images, total | own | | native |" in md and "| 498.0 |" in md
    # Neither output names the daemon's host, a home directory or a user.
    for text in (out_json.read_text(), md):
        assert "private-daemon-host" not in text
        assert str(Path.home()) not in text and str(REPO_ROOT) not in text


def test_an_emulated_build_is_labelled_emulated_everywhere(fake, tmp_path):
    fake(own_arch="amd64")
    out_json, out_md = tmp_path / "m.json", tmp_path / "m.md"
    assert mz.main(["--json", str(out_json), "--markdown", str(out_md), "--samples", "1"]) == 0
    result = json.loads(out_json.read_text())
    assert result["mode"] == "emulated"
    assert result["start_to_ready"]["mode"] == "emulated"
    assert result["idle_ram"]["mode"] == "emulated"
    for img in result["images"]:
        want = "emulated" if img["kind"] == "own" else "native"
        assert img["mode"] == want, img
    assert "EMULATED" in out_md.read_text()


def test_a_docker_server_of_another_architecture_makes_everything_emulated(fake, tmp_path):
    fake(own_arch="amd64", server_arch="amd64")
    out_json = tmp_path / "m.json"
    assert mz.main(["--json", str(out_json), "--samples", "1"]) == 0
    result = json.loads(out_json.read_text())
    assert {img["mode"] for img in result["images"]} == {"emulated"}
    assert result["images"][0]["mode_reason"] == "the Docker server is amd64 on a arm64 host"


def test_a_failed_build_still_cleans_up_what_was_built(fake, tmp_path, capsys):
    docker = fake(fail_build="event-router")
    out_json = tmp_path / "m.json"
    assert mz.main(["--json", str(out_json)]) == 1
    err = capsys.readouterr().err
    assert "python-services: `docker compose build --no-cache event-router` exited 17" in err
    assert "#5 ERROR: boom" in err
    assert not out_json.exists()
    assert len(downs(docker)) == 1
    assert removed(docker) == [own_refs()["init"]]
    assert not any(r.endswith(":" + TAG) for r in docker.images)
    assert_touched_only_its_own(docker)


def test_a_stack_that_never_gets_ready_is_torn_down(fake, monkeypatch, capsys):
    docker = fake()

    def never(self, **kwargs):
        raise ch.HarnessError("/healthz did not return 200 within 300s")

    monkeypatch.setattr(mz.MeasureStack, "wait_healthy", never)
    assert mz.main([]) == 1
    assert "the stack did not become ready" in capsys.readouterr().err
    assert len(downs(docker)) == 1 and not docker.up
    assert sorted(removed(docker)) == sorted(own_refs().values())
    assert_touched_only_its_own(docker)


def test_a_stack_that_stops_being_ready_while_ram_is_sampled_fails_and_is_torn_down(
        fake, tmp_path, capsys):
    docker = fake(unready_after_stats=True)
    out_json = tmp_path / "m.json"
    assert mz.main(["--json", str(out_json), "--samples", "2"]) == 1
    err = capsys.readouterr().err
    assert ("measurement failed: the stack stopped being ready while RAM was sampled: "
            f"{PROJECT}-qdrant: health unhealthy, expected healthy") in err
    assert docker.stats_calls == 2  # the check came after the last reading, not before
    assert not out_json.exists()
    assert len(downs(docker)) == 1 and not docker.up
    assert sorted(removed(docker)) == sorted(own_refs().values())
    assert not any(r.endswith(":" + TAG) for r in docker.images)
    assert_touched_only_its_own(docker)


def test_a_build_that_times_out_fails_and_still_cleans_up(fake, tmp_path, capsys):
    docker = fake(timeout_build="front")
    out_json = tmp_path / "m.json"
    assert mz.main(["--json", str(out_json), "--build-timeout", "5"]) == 1
    err = capsys.readouterr().err
    assert "measurement failed: front: the build did not finish within 5s" in err
    # --build-timeout is the timeout every build was given.
    assert docker.build_timeouts == {svc: 5.0 for svc in ROLE_BUILDERS.values()}
    assert not [c for c in docker.calls if "up" in c]
    assert not out_json.exists()
    assert len(downs(docker)) == 1
    assert removed(docker) == [own_refs()["init"], own_refs()["python-services"],
                               own_refs()["node-services"], own_refs()["workspace"]]
    assert not any(r.endswith(":" + TAG) for r in docker.images)
    assert_touched_only_its_own(docker)


def test_no_free_address_range_stops_and_removes_no_foreign_network(fake, capsys):
    docker = fake(up_error="Error response from daemon: all predefined address pools have "
                           "been fully subnetted")
    assert mz.main([]) == 1
    err = capsys.readouterr().err
    assert "no free network address range" in err and "do not remove networks" in err
    assert len(downs(docker)) == 1
    assert_touched_only_its_own(docker)


@pytest.mark.parametrize("exc", [KeyboardInterrupt, mz.Interrupted])
def test_an_interrupt_still_cleans_up(fake, monkeypatch, exc):
    docker = fake()

    def interrupted(self, **kwargs):
        raise exc()

    monkeypatch.setattr(mz.MeasureStack, "wait_healthy", interrupted)
    assert mz.main([]) == 130
    assert len(downs(docker)) == 1
    assert sorted(removed(docker)) == sorted(own_refs().values())


def test_leftovers_after_down_fail_the_run_and_are_listed(fake, tmp_path, capsys):
    fake(leftovers=[f"{PROJECT}_internal"])
    out_json = tmp_path / "m.json"
    assert mz.main(["--json", str(out_json)]) == 3
    err = capsys.readouterr().err
    assert f"cleanup: left behind: container {PROJECT}_internal" in err
    assert f"network {PROJECT}_internal" in err
    assert json.loads(out_json.read_text())["mode"] == "native"  # the numbers are still written


def test_a_missing_vendor_image_is_refused_before_anything_is_created(fake, capsys):
    docker = fake(vendor_present=False)
    assert mz.main([]) == 2
    assert "never pulls" in capsys.readouterr().err
    assert not [c for c in docker.calls if {"build", "up", "down", "rm"} & set(c)]


def test_an_image_already_carrying_the_run_tag_is_neither_built_over_nor_removed(fake, capsys):
    docker = fake(existing=[own_refs()["front"]])
    assert mz.main([]) == 2
    assert "refusing to build over or remove" in capsys.readouterr().err
    assert removed(docker) == []
    assert own_refs()["front"] in docker.images
    assert not [c for c in docker.calls if {"build", "up", "down"} & set(c)]


def test_a_dirty_tree_is_refused_unless_allowed_and_then_recorded(fake, tmp_path, capsys):
    fake(dirty=True)
    assert mz.main([]) == 2
    assert "uncommitted change" in capsys.readouterr().err
    out_json = tmp_path / "m.json"
    assert mz.main(["--json", str(out_json), "--allow-dirty", "--samples", "1"]) == 0
    result = json.loads(out_json.read_text())
    assert result["repo"]["dirty"] is True and "--allow-dirty" in result["command"]


def test_a_cold_build_is_refused_on_a_loaded_machine(fake, monkeypatch, capsys):
    docker = fake()
    monkeypatch.setattr(mz.os, "getloadavg", lambda: (40.0, 1.0, 1.0))
    assert mz.main([]) == 1
    assert "1-minute load is 40.0" in capsys.readouterr().err
    assert not [c for c in docker.calls if "--no-cache" in c]
    assert len(downs(docker)) == 1


def test_command_line_records_every_option_that_changes_a_number():
    base = "python3 build/measure.py --samples 5 --interval 3 --ready-timeout 300"
    # A default run reads as the arm64 record's command does.
    assert mz.command_line(mz.parse_args([])) == base
    assert mz.command_line(mz.parse_args(["--json", "x.json", "--markdown", "x.md"])) == base
    assert mz.command_line(mz.parse_args(["--build-timeout", "600"])) == (
        base + " --build-timeout 600")
    assert mz.command_line(mz.parse_args(["--max-load", "80.5"])) == base + " --max-load 80.5"
    assert mz.command_line(mz.parse_args([
        "--samples", "9", "--interval", "1.5", "--ready-timeout", "60", "--build-timeout",
        "7200", "--max-load", "8", "--allow-dirty"])) == (
        "python3 build/measure.py --samples 9 --interval 1.5 --ready-timeout 60 "
        "--build-timeout 7200 --max-load 8 --allow-dirty")


def test_the_arm64_record_s_command_is_what_its_options_give_today():
    record = json.loads((REPO_ROOT / "docs" / "measurements" / "2026-11-14-arm64.json").read_text())
    assert record["command"] == mz.command_line(mz.parse_args([]))


@pytest.mark.parametrize("argv", [["--samples", "0"], ["--interval", "0"],
                                  ["--ready-timeout", "-1"], ["--max-load", "0"], ["--bogus"]])
def test_bad_options_are_usage_errors(argv):
    with pytest.raises(SystemExit) as exc:
        mz.parse_args(argv)
    assert exc.value.code == 2
