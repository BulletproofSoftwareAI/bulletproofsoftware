"""Offline tests for the pure parts of tests/container/compose_harness.py."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "container"))
import compose_harness as ch  # noqa: E402


# --- project names -----------------------------------------------------------


def test_project_name_shape_and_uniqueness():
    names = {ch.new_project_name() for _ in range(200)}
    assert len(names) == 200
    assert all(re.fullmatch(r"bp-test-[0-9a-f]{12}", n) for n in names)


def test_project_name_from_given_id():
    assert ch.new_project_name("0123456789ab") == "bp-test-0123456789ab"


@pytest.mark.parametrize("bad", ["", "0123456789AB", "0123456789a", "0123456789abc", "../x/../y12"])
def test_project_name_rejects_bad_ids(bad):
    with pytest.raises(ValueError):
        ch.new_project_name(bad)


def test_stack_rejects_foreign_project_names():
    with pytest.raises(ValueError):
        ch.Stack("bulletproofsoftware")


# --- docker compose port -----------------------------------------------------


@pytest.mark.parametrize("text, expected", [
    ("127.0.0.1:49153\n", ("127.0.0.1", 49153)),
    ("[::1]:8080", ("::1", 8080)),
    ("[::1]:5000\n127.0.0.1:5001\n", ("127.0.0.1", 5001)),
])
def test_parse_port_output(text, expected):
    assert ch.parse_port_output(text) == expected


@pytest.mark.parametrize("text, message", [
    ("", "not published"),
    ("\n  \n", "not published"),
    ("0.0.0.0:49153", "non-loopback"),
    ("[::]:49153", "non-loopback"),
    ("127.0.0.1:49153\n0.0.0.0:49153", "non-loopback"),
    ("192.168.1.4:8080", "non-loopback"),
    ("127.0.0.1:0", "out of range"),
    ("127.0.0.1:70000", "out of range"),
    ("localhost:8080", "cannot parse"),
    ("no such service", "cannot parse"),
])
def test_parse_port_output_refuses(text, message):
    with pytest.raises(ch.HarnessError, match=message):
        ch.parse_port_output(text)


def test_front_url():
    assert ch.front_url("127.0.0.1", 5000, "/healthz") == "http://127.0.0.1:5000/healthz"
    assert ch.front_url("::1", 5000, "/a?b=1") == "http://[::1]:5000/a?b=1"


@pytest.mark.parametrize("path", ["healthz", "//evil.example/x", "http://x/", "/a\r\nHost: x", ""])
def test_front_url_rejects_paths_off_the_front_door(path):
    with pytest.raises(ValueError):
        ch.front_url("127.0.0.1", 5000, path)


# --- docker compose ps -------------------------------------------------------


def test_parse_ps_json_ndjson_and_array():
    rows = [{"Service": "front", "State": "running"}, {"Service": "init", "State": "exited"}]
    ndjson = "\n".join(json.dumps(r) for r in rows) + "\n"
    assert ch.parse_ps_json(ndjson) == rows
    assert ch.parse_ps_json(json.dumps(rows)) == rows
    assert ch.parse_ps_json("  \n") == []


def test_parse_ps_json_rejects_non_objects():
    with pytest.raises(ch.HarnessError):
        ch.parse_ps_json("[1, 2]")


CONFIG = {
    "services": {
        "init": {"volumes": [{"type": "volume", "source": "secrets", "target": "/secrets"},
                             {"type": "volume", "source": "pgdata", "target": "/mnt/pg",
                              "read_only": True}]},
        "postgres": {"depends_on": {"init": {"condition": "service_completed_successfully",
                                             "required": True}},
                     "volumes": [{"type": "volume", "source": "pgdata",
                                  "target": "/var/lib/postgresql/data"},
                                 {"type": "volume", "source": "secrets", "target": "/run/s",
                                  "read_only": True, "volume": {"subpath": "postgres"}}]},
        "front": {"depends_on": {"postgres": {"condition": "service_healthy"}},
                  "volumes": [{"type": "bind", "source": "/etc/x", "target": "/etc/x"},
                              {"type": "tmpfs", "target": "/tmp"}]},
    },
    "volumes": {"secrets": {}, "pgdata": {}},
}


def _row(service, state, health="", exit_code=0, name=None):
    return {"Service": service, "State": state, "Health": health, "ExitCode": exit_code,
            "Name": name or f"p-{service}-1"}


def test_one_shot_services():
    assert ch.one_shot_services(CONFIG) == {"init"}
    # Task 3.1: nothing waits for firststart any more; it is a one-shot by restart: "no".
    config = {"services": {**CONFIG["services"],
                           "firststart": {"restart": "no", "depends_on": {
                               "init": {"condition": "service_completed_successfully"}}},
                           "valkey": {"restart": "unless-stopped"}}}
    assert ch.one_shot_services(config) == {"init", "firststart"}
    rows = [_row("init", "exited"), _row("postgres", "running", "healthy"),
            _row("front", "running"), _row("valkey", "running"), _row("firststart", "exited")]
    assert ch.stack_problems(config, rows) == []
    rows[-1] = _row("firststart", "running")
    assert ch.stack_problems(config, rows) == ["p-firststart-1: one-shot is running with exit code 0"]


def test_stack_problems_clean():
    rows = [_row("init", "exited"), _row("postgres", "running", "healthy"),
            _row("front", "running")]
    assert ch.stack_problems(CONFIG, rows) == []


def test_stack_problems_reports_every_failure():
    rows = [_row("init", "exited", exit_code=1), _row("postgres", "running", "unhealthy"),
            _row("stray", "running")]
    problems = ch.stack_problems(CONFIG, rows)
    assert any("init-1: one-shot is exited with exit code 1" in p for p in problems)
    assert any("postgres-1: health unhealthy" in p for p in problems)
    assert "front: no container" in problems
    assert "stray: container not in the compose config" in problems


def test_stack_problems_running_one_shot_and_restarting_service():
    rows = [_row("init", "running"), _row("postgres", "restarting"), _row("front", "running",
                                                                          "starting")]
    problems = ch.stack_problems(CONFIG, rows)
    assert len(problems) == 3


def test_a_service_scaled_to_zero_must_have_no_container():
    """compose.test.yaml scales claude-install to 0 (Task 4.1): the stack is up without it, and
    a container of it left running is a problem, not ignored."""
    config = {"services": {**CONFIG["services"], "installer": {"scale": 0, "restart": "no"}},
              "volumes": CONFIG["volumes"]}
    rows = [_row("init", "exited"), _row("postgres", "running", "healthy"),
            _row("front", "running")]
    assert ch.stack_problems(config, rows) == []
    problems = ch.stack_problems(config, rows + [_row("installer", "running")])
    assert problems == ["p-installer-1: the config scales installer to 0, but it has a container"]
    assert ch.stack_problems({"services": {**CONFIG["services"], "installer": {"scale": 1}},
                              "volumes": CONFIG["volumes"]}, rows) == ["installer: no container"]


def terminal_config(installer_scale, waits=True):
    """WAITS: the terminal waits for claude-install to complete, as compose.yaml has it."""
    after = {"init": {"condition": "service_completed_successfully"}}
    if waits:
        after["claude-install"] = {"condition": "service_completed_successfully"}
    return {"services": {**CONFIG["services"],
                         "claude-install": {"scale": installer_scale, "restart": "no"},
                         "workspace": {"healthcheck": {"test": ["CMD", "x"]},
                                       "depends_on": after}},
            "volumes": CONFIG["volumes"]}


def test_the_terminal_without_claude_code_is_the_one_light_amber_by_design():
    """M4 slice S9: with claude-install scaled to 0, the terminal starts without Claude Code,
    so its container must be running and not healthy (starting or unhealthy), /healthz must
    name it alone, and nothing else is excused. With claude-install running, it is a service
    like any other."""
    rows = [_row("init", "exited"), _row("postgres", "running", "healthy"),
            _row("front", "running")]
    scaled = terminal_config(0)
    assert ch.expected_amber(scaled) == {"workspace": "workspace: Claude Code is not installed ("}
    assert ch.expected_amber(terminal_config(1)) == {}
    # Container suite m38-s44: the egress fixtures' paused claude-install never completes, so
    # the terminal waits for init only and starts without Claude Code: amber by design too.
    assert ch.expected_amber(terminal_config(1, waits=False)) == ch.EXPECTED_AMBER
    assert ch.expected_amber(terminal_config(0, waits=False)) == ch.EXPECTED_AMBER
    # A model without claude-install (build/measure.py's tests) expects nothing amber, as before.
    no_installer = terminal_config(1, waits=False)
    del no_installer["services"]["claude-install"]
    assert ch.expected_amber(no_installer) == {}
    for health in ("starting", "unhealthy"):
        assert ch.stack_problems(scaled, rows + [_row("workspace", "running", health)]) == []
    problems = ch.stack_problems(scaled, rows + [_row("workspace", "running", "healthy")])
    assert len(problems) == 1 and "expected starting or unhealthy" in problems[0], problems
    assert ch.stack_problems(scaled, rows + [_row("workspace", "exited", "")]) == [
        "p-workspace-1: state exited, expected running"]
    # Another unhealthy container is still a problem in the same stack.
    bad = [_row("init", "exited"), _row("postgres", "running", "unhealthy"),
           _row("front", "running"), _row("workspace", "running", "unhealthy")]
    assert ch.stack_problems(scaled, bad) == ["p-postgres-1: health unhealthy, expected healthy"]
    unscaled = ch.stack_problems(terminal_config(1), rows + [
        _row("claude-install", "exited"), _row("workspace", "running", "unhealthy")])
    assert unscaled == ["p-workspace-1: health unhealthy, expected healthy"]


def test_healthz_of_a_test_stack_names_the_terminal_alone():
    scaled = terminal_config(0)
    ok = "healthz: 10 of 11 services healthy; not healthy: workspace\n"
    assert ch.healthz_problem(scaled, 503, ok) is None
    for status, body in ((200, "healthz: ok: 11 of 11 services healthy\n"),
                         (503, "healthz: 9 of 11 services healthy; not healthy: workspace\n"),
                         (503, "healthz: 9 of 11 services healthy; not healthy: valkey, workspace\n"),
                         (503, "healthz: 10 of 11 services healthy; not healthy: valkey\n"),
                         (503, ok + "x")):
        assert ch.healthz_problem(scaled, status, body), (status, body)
    assert ch.healthz_problem(terminal_config(1), 200, "anything") is None
    assert ch.healthz_problem(terminal_config(1), 503, ok)


def test_the_test_override_makes_the_terminal_amber_by_design():
    """The real merged model: compose.test.yaml scales claude-install to 0 and keeps workspace,
    so the harness expects exactly the terminal amber."""
    cfg = json.loads(subprocess.run(
        ["docker", "compose", "--env-file", "dev.env", "-f", "compose.yaml", "-f",
         "compose.test.yaml", "config", "--format", "json"], cwd=REPO_ROOT, capture_output=True,
        text=True, timeout=120, check=True).stdout)
    assert ch.expected_amber(cfg) == ch.EXPECTED_AMBER
    assert ch.SERVICE_COMMANDS["workspace"].startswith("/opt/bp/libexec/ttyd -i 127.0.0.1 ")


def render(*files: str) -> dict:
    args = ["docker", "compose", "--env-file", "dev.env"]
    for name in files:
        args += ["-f", name]
    return json.loads(subprocess.run([*args, "config", "--format", "json"], cwd=REPO_ROOT,
                                     capture_output=True, text=True, timeout=120,
                                     check=True).stdout)


def test_the_egress_fixtures_terminal_waits_for_init_and_judge_dir_only():
    """Container suite m38-s44: compose.yaml has the terminal wait for claude-install to
    complete; the egress fixtures scale claude-install back to 1 as a paused caller that never
    completes, so their file overrides the terminal's depends_on to init and judge-dir (the
    one-shot of Marc's ruling 6, which completes) alone (else `up -d` waits until the harness's
    limit), and the harness then expects the terminal amber. The
    shipped model alone keeps the wait and expects no light amber."""
    shipped = render("compose.yaml")
    assert shipped["services"]["workspace"]["depends_on"]["claude-install"]["condition"] == \
        "service_completed_successfully"
    assert ch.expected_amber(shipped) == {}
    fixtures = render("compose.yaml", "compose.test.yaml", "compose.egress-fixtures.yaml")
    assert sorted(fixtures["services"]["workspace"]["depends_on"]) == ["init", "judge-dir"]
    for name in ("init", "judge-dir"):
        assert fixtures["services"]["workspace"]["depends_on"][name]["condition"] == \
            "service_completed_successfully", name
    assert fixtures["services"]["claude-install"]["scale"] == 1
    assert ch.expected_amber(fixtures) == ch.EXPECTED_AMBER


def test_stack_problems_empty_config():
    assert ch.stack_problems({"services": {}}, []) == ["the compose config defines no services"]


# --- bind-mount override -----------------------------------------------------


def test_bind_override_replaces_every_named_volume_mount(tmp_path):
    override, sources = ch.bind_override(CONFIG, tmp_path)
    assert set(override["services"]) == {"init", "postgres"}
    assert set(sources) == {"init:/secrets", "init:/mnt/pg", "postgres:/var/lib/postgresql/data",
                            "postgres:/run/s"}
    init = {m["target"]: m for m in override["services"]["init"]["volumes"]}
    assert init["/mnt/pg"] == {"type": "bind", "source": str(sources["init:/mnt/pg"]),
                               "target": "/mnt/pg", "read_only": True}
    assert init["/secrets"]["read_only"] is False
    assert all(p.parent == tmp_path for p in sources.values())
    assert len(set(sources.values())) == len(sources)
    json.dumps(override)


def test_volume_targets():
    assert ch.volume_targets(CONFIG, "init") == ["/secrets", "/mnt/pg"]
    assert ch.volume_targets(CONFIG, "front") == []
    with pytest.raises(ch.HarnessError):
        ch.volume_targets(CONFIG, "nope")


# --- command and environment -------------------------------------------------

REGISTRY = "ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-"
DEV_IMAGES = {"BP_INIT_IMAGE": REGISTRY + "init:dev",
              "BP_PYTHON_SERVICES_IMAGE": REGISTRY + "python-services:dev",
              "BP_NODE_SERVICES_IMAGE": REGISTRY + "node-services:dev",
              "BP_WORKSPACE_IMAGE": REGISTRY + "workspace:dev",
              "BP_FRONT_IMAGE": REGISTRY + "front:dev"}
DEV_ENV_TEXT = "# comment\n\n" + "".join(f"{k}={v}\n" for k, v in DEV_IMAGES.items())
DEV_VERSION = "0.0.0-dev"


def test_dev_images_are_read_from_the_repo_dev_env():
    assert ch.dev_images() == DEV_IMAGES
    assert ch.parse_dev_env(DEV_ENV_TEXT) == DEV_IMAGES


def test_dev_version_is_read_from_the_repo_dev_env():
    """Task 8.2 (decision 10): dev.env holds one line that is not an image, the version a
    development build carries. It is the only extra variable the file may set, once, and
    it must be a version."""
    assert ch.dev_version() == DEV_VERSION
    with_version = DEV_ENV_TEXT + "BP_VERSION=1.2.3-rc.1\n"
    assert ch.parse_dev_version(with_version) == "1.2.3-rc.1"
    assert ch.parse_dev_env(with_version) == DEV_IMAGES
    for text, problem in ((DEV_ENV_TEXT, "must set BP_VERSION once"),
                          (with_version + "BP_VERSION=1.2.4\n", "is set twice"),
                          (DEV_ENV_TEXT + "BP_VERSION=latest\n", "is not a version"),
                          (DEV_ENV_TEXT + "BP_VERSION=1.2\n", "is not a version"),
                          ("BP_VERSION=1.2.3\n", "must set exactly")):
        with pytest.raises(ch.HarnessError, match=problem):
            ch.parse_dev_version(text)


@pytest.mark.parametrize("text, problem", [
    ("", "must set exactly"),
    (DEV_ENV_TEXT.replace("BP_FRONT_IMAGE=", "BP_OTHER_IMAGE="), "must set exactly"),
    (DEV_ENV_TEXT + "BP_EXTRA_IMAGE=" + REGISTRY + "front:dev\n", "must set exactly"),
    (DEV_ENV_TEXT + "BP_FRONT_PORT=9000\n", "is not a name:tag reference"),
    (DEV_ENV_TEXT + "BP_INIT_IMAGE=" + REGISTRY + "init:rc1\n", "is set twice"),
    (DEV_ENV_TEXT.replace("init:dev", "init@sha256:" + "0" * 64), "is not a name:tag reference"),
    (DEV_ENV_TEXT.replace("init:dev", "init"), "is not a name:tag reference"),
    (DEV_ENV_TEXT + "export BP_X=1\n", "not a KEY=value line"),
    (DEV_ENV_TEXT.replace("BP_INIT_IMAGE=", "BP_INIT_IMAGE = "), "not a KEY=value line"),
])
def test_a_dev_env_that_is_not_three_tagged_images_is_refused(text, problem):
    with pytest.raises(ch.HarnessError, match=problem):
        ch.parse_dev_env(text)



def test_compose_env_sets_tag_and_drops_overrides():
    base = {"PATH": "/bin", "COMPOSE_FILE": "x.yaml", "COMPOSE_PROJECT_NAME": "other",
            "COMPOSE_PROFILES": "all"}
    p = "bp-test-0123456789ab"
    env = ch.compose_env(base, None, p)
    # Task 8.2 (decision 10): BP_VERSION, the build argument of every own image, is always
    # set too, from dev.env unless the caller has its own: these calls name no env file.
    version = {"BP_VERSION": DEV_VERSION}
    assert env == {"PATH": "/bin", **DEV_IMAGES, **version, "BP_NAME_PREFIX": p}
    # The caller's own reference is kept; an explicit tag replaces every reference's tag.
    own = {"BP_INIT_IMAGE": DEV_IMAGES["BP_INIT_IMAGE"].replace(":dev", ":rc1")}
    assert ch.compose_env(own, None, p) == {**DEV_IMAGES, **own, **version,
                                            "BP_NAME_PREFIX": p}
    assert ch.compose_env({"BP_INIT_IMAGE": ""}, None, p) == {**DEV_IMAGES, **version,
                                                              "BP_NAME_PREFIX": p}
    assert ch.compose_env(own, "rc2", p) == {
        **{var: ref.replace(":dev", ":rc2") for var, ref in DEV_IMAGES.items()},
        **version, "BP_NAME_PREFIX": p}
    assert ch.compose_env({"BP_VERSION": "1.2.3"}, None, p)["BP_VERSION"] == "1.2.3"
    for bad in ("", "a/b", "x@sha256:" + "0" * 64, "-x", "a b"):
        with pytest.raises(ValueError):
            ch.compose_env({}, bad, p)
    assert ch.compose_env({"BP_NAME_PREFIX": "bulletproofsoftware"}, None, p)["BP_NAME_PREFIX"] == p
    with pytest.raises(ValueError):
        ch.compose_env({}, None, "bulletproofsoftware")


def test_stack_names_containers_after_the_project():
    st = ch.Stack("bp-test-0123456789ab", env={"BP_NAME_PREFIX": "bulletproofsoftware"})
    assert st.env["BP_NAME_PREFIX"] == "bp-test-0123456789ab"


def test_base_cmd_uses_project_and_both_files_in_order(tmp_path):
    extra = tmp_path / "override.json"
    st = ch.Stack("bp-test-0123456789ab", extra_files=[extra], env={"PATH": "/bin"})
    assert st.base_cmd() == [
        "docker", "compose", "-p", "bp-test-0123456789ab",
        "-f", str(ch.REPO_ROOT / "compose.yaml"),
        "-f", str(ch.REPO_ROOT / "compose.test.yaml"),
        "-f", str(extra),
    ]
    assert {var: st.env[var] for var in ch.OWN_IMAGE_VARS} == DEV_IMAGES


def test_up_args_never_build_or_pull():
    assert ch.up_args() == ["up", "-d", "--no-build", "--pull", "never"]
    assert ch.up_args(("postgres", "qdrant")) == ["up", "-d", "--no-build", "--pull", "never",
                                                  "postgres", "qdrant"]


@pytest.mark.parametrize("services", [("",), ("--build",), ("a b",), ("x;y",), ("init", "init")])
def test_up_args_rejects_bad_or_duplicate_services(services):
    with pytest.raises(ValueError):
        ch.up_args(services)


def test_run_holds_the_service_name_only_when_asked(monkeypatch):
    """`docker compose run` gives its container no service alias unless --use-aliases is
    passed. A peer that a gateway admits by its compose name (claude-install through egress's
    BP_GATEWAY_ALLOW) must therefore be run with aliases, as `up` starts it in a user's stack;
    every other one-off keeps no alias, so it never answers for the running service."""
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(ch.Stack, "compose", lambda self, *args, **kw: calls.append(args))
    st = ch.Stack("bp-test-0123456789ab", env={})
    st.run("claude-install", [], aliases=True)
    st.run("init", ["true"])
    st.run("init", ["true"], user="0", entrypoint="/bin/sh", aliases=True)
    assert calls == [
        ("run", "--rm", "--no-deps", "-T", "--use-aliases", "claude-install"),
        ("run", "--rm", "--no-deps", "-T", "init", "true"),
        ("run", "--rm", "--no-deps", "-T", "-u", "0", "--entrypoint", "/bin/sh", "--use-aliases",
         "init", "true"),
    ]


def test_tool_args_run_a_tools_service_as_the_owner_does():
    """Task 8.2: a tool is run with `--profile tools run --rm -T`, never builds or pulls,
    and its arguments follow the service's name."""
    assert ch.tool_args("backup") == ["--profile", "tools", "run", "--rm", "-T", "--pull",
                                      "never", "backup"]
    assert ch.tool_args("archive", ["get", "bp-1.0.0-20261118T000000Z.tar.zst"])[-3:] == [
        "archive", "get", "bp-1.0.0-20261118T000000Z.tar.zst"]
    for bad in ("", "-x", "a b", "../x"):
        with pytest.raises(ValueError):
            ch.tool_args(bad)
    assert ch.down_args() == ["down", "-v", "--remove-orphans"]
    assert ch.down_args(tools=True) == ["--profile", "tools", "down", "-v", "--remove-orphans"]


def test_a_stack_that_ran_a_tool_is_torn_down_with_the_tools_profile(monkeypatch):
    stack = ch.Stack("bp-test-0123456789ab")
    calls: list = []
    monkeypatch.setattr(stack, "compose", lambda *args, **kw: calls.append(args))
    # m4net: a tool's run is addressed before it starts (test_compose_harness_addressing.py
    # has the override itself).
    monkeypatch.setattr(stack, "address", lambda refused=(): calls.append("address"))
    stack.down()
    assert calls == [("down", "-v", "--remove-orphans")]
    def run(cmd, **kw):
        calls.append((cmd[cmd.index("--profile"):], sorted(kw), kw["env"].get("BP_RESTORE_FILE")))
        return ch.subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(ch.subprocess, "run", run)
    stack.tool("restore", env={"BP_RESTORE_FILE": "x.tar.zst"})
    assert calls[-2] == "address"
    assert calls[-1] == (["--profile", "tools", "run", "--rm", "-T", "--pull", "never", "restore"],
                         ["capture_output", "cwd", "env", "stdin", "timeout"], "x.tar.zst")
    stack.tool("archive", "put", "x.tar.zst", stdin=b"bytes")
    assert calls[-1][1] == ["capture_output", "cwd", "env", "input", "timeout"]
    stack.down()
    assert calls[-1] == ("--profile", "tools", "down", "-v", "--remove-orphans")


def test_the_upgrade_command_names_its_profile_and_so_does_the_teardown(monkeypatch):
    """Task 8.1: the upgrade is `--profile upgrade up -d`, never built or pulled; a stack
    that ran it is torn down with that profile, so its exited one-shots go too."""
    assert ch.upgrade_args() == ["--profile", "upgrade", "up", "-d", "--no-build", "--pull",
                                 "never"]
    assert ch.down_args(upgrade=True) == ["--profile", "upgrade", "down", "-v",
                                          "--remove-orphans"]
    assert ch.down_args(tools=True, upgrade=True) == [
        "--profile", "tools", "--profile", "upgrade", "down", "-v", "--remove-orphans"]
    stack = ch.Stack("bp-test-0123456789ab")
    calls: list = []
    monkeypatch.setattr(stack, "compose", lambda *args, **kw: calls.append(args))
    stack.upgrade()
    assert calls[-1] == tuple(ch.upgrade_args())
    stack.down()
    assert calls[-1] == ("--profile", "upgrade", "down", "-v", "--remove-orphans")


def test_stack_problems_leaves_exited_tool_containers_alone():
    """Task 8.2: a run of a tool leaves its exited dependencies; they are no problem of the
    stack when the caller names the tools, whatever their exit code, unless one still runs.
    Without the names every such container is still reported."""
    rows = [_row("init", "exited"), _row("postgres", "running", "healthy"),
            _row("front", "running"), _row("backup-begin", "exited"),
            {**_row("restore-bphome", "exited"), "ExitCode": 3}]
    tools = {"backup-begin", "restore-bphome", "backup"}
    assert ch.stack_problems(CONFIG, rows, tools) == []
    assert ch.stack_problems(CONFIG, rows) == [
        "backup-begin: container not in the compose config",
        "restore-bphome: container not in the compose config"]
    rows.append(_row("backup", "running"))
    assert ch.stack_problems(CONFIG, rows, tools) == ["p-backup-1: the tool is still running"]


def test_volume_read_command_mounts_the_volume_read_only_with_nothing_else():
    cmd = ch.volume_read_command("bp-test-0123456789ab", "img:dev", "bphome-data", "7108:7108",
                                 "print(1)", suffix="0123abcd")
    assert cmd == ["docker", "run", "--rm", "-i", "--pull", "never", "--name",
                   "bp-test-0123456789ab-read-0123abcd", "--network", "none", "--read-only",
                   "--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt",
                   "no-new-privileges:true", "--user", "7108:7108", "--mount",
                   "type=volume,source=bp-test-0123456789ab_bphome-data,target=/mnt/volume,"
                   "readonly", "--entrypoint", "/usr/bin/python3", "img:dev", "-I", "-c",
                   "print(1)"]
    for kwargs in ({"project": "other"}, {"image": "a b"}, {"volume": "../x"}, {"user": "0:0"},
                   {"user": "root"}, {"suffix": "zz"}):
        args = {"project": "bp-test-0123456789ab", "image": "img:dev", "volume": "work",
                "user": "7400:7300", "script": "pass", **kwargs}
        with pytest.raises(ValueError):
            ch.volume_read_command(**args)


@pytest.mark.parametrize("service", ["", "-u", "a b", "x;y", "../front"])
def test_exec_rejects_bad_service_names(service):
    st = ch.Stack("bp-test-0123456789ab", env={})
    with pytest.raises(ValueError):
        st.exec(service, ["true"])


# --- every container test carries the marker ---------------------------------


def test_offline_selection_excludes_every_container_test():
    def collect(*args: str) -> str:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q",
             *args, "tests/container"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
        return proc.stdout + proc.stderr

    everything = collect()
    total = len([line for line in everything.splitlines() if "::" in line])
    assert total > 0, everything
    offline = collect("-m", "not container")
    assert not [line for line in offline.splitlines() if "::" in line], offline
    assert f"{total} deselected" in offline, offline
    only = collect("-m", "container")
    assert len([line for line in only.splitlines() if "::" in line]) == total, only


def test_offline_suite_collects_every_offline_test_dir():
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q",
         "-m", "not container"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
    dirs = {line.split("/")[1] for line in proc.stdout.splitlines()
            if line.startswith("tests/") and "::" in line}
    expected = {p.name for p in (REPO_ROOT / "tests").iterdir()
                if p.is_dir() and p.name != "container" and any(p.glob("test_*.py"))}
    assert expected <= dirs, proc.stdout + proc.stderr


# --- seeding /work (Task 1.8; plan Revision 6, call 20) ---------------------------------


def test_seed_command_writes_work_through_a_throwaway_init_container():
    image = REGISTRY + "init:dev"
    cmd = ch.seed_command("bp-test-0123456789ab", image, "echo hi", "abcd1234")
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert cmd[cmd.index("--name") + 1] == "bp-test-0123456789ab-seed-abcd1234"
    assert cmd[cmd.index("--network") + 1] == "none"
    assert cmd[cmd.index("--user") + 1] == "7400:7300"
    assert cmd[cmd.index("--mount") + 1] == \
        "type=volume,source=bp-test-0123456789ab_work,target=/work"
    for flag in ("--read-only", "-i"):
        assert flag in cmd
    assert cmd[cmd.index("--cap-drop") + 1] == "ALL"
    assert cmd[cmd.index("--security-opt") + 1] == "no-new-privileges:true"
    assert cmd[cmd.index("--pull") + 1] == "never"
    assert cmd[-5:] == ["--entrypoint", "/bin/sh", image, "-c", "echo hi"]


@pytest.mark.parametrize("project, image, suffix", [
    ("other-0123456789ab", REGISTRY + "init:dev", "abcd1234"),
    ("bp-test-0123456789ab", "", "abcd1234"),
    ("bp-test-0123456789ab", "two words", "abcd1234"),
    ("bp-test-0123456789ab", REGISTRY + "init:dev", "../x"),
])
def test_seed_command_refuses_bad_input(project, image, suffix):
    with pytest.raises(ValueError):
        ch.seed_command(project, image, "true", suffix)


def test_seed_command_writes_state_as_its_owner():
    """Task 2.1, spec call 12: the kill test seeds the state volume (its steps directory)
    the same way, as /state's owner, at /state."""
    image = REGISTRY + "init:dev"
    cmd = ch.seed_command("bp-test-0123456789ab", image, "echo hi", "abcd1234", volume="state")
    assert cmd[cmd.index("--user") + 1] == "7000:7000"
    assert cmd[cmd.index("--mount") + 1] == \
        "type=volume,source=bp-test-0123456789ab_state,target=/state"
    assert cmd[cmd.index("--network") + 1] == "none"
    assert cmd[-5:] == ["--entrypoint", "/bin/sh", image, "-c", "echo hi"]
    with pytest.raises(ValueError):
        ch.seed_command("bp-test-0123456789ab", image, "true", "abcd1234", volume="secrets")


def test_every_seedable_volume_is_seeded_as_its_owner():
    """Each volume a test may seed is written as its owner and group in volume-owners, at the
    target its one compose user mounts it on."""
    rows = {r[0]: f"{r[1]}:{r[2]}" for r in (
        line.split() for line in (REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
                                  / "volume-owners").read_text().splitlines()
        if line.strip() and not line.startswith("#"))}
    assert set(ch.SEED_VOLUMES) == {"work", "state", "bphome-data"}
    for volume, (target, user) in ch.SEED_VOLUMES.items():
        assert rows[volume] == user, volume
    assert ch.SEED_VOLUMES["state"][0] == "/state" and ch.SEED_VOLUMES["work"][0] == "/work"
    assert ch.SEED_VOLUMES["bphome-data"] == ("/data/bphome", "7108:7108")


def test_the_test_admin_record_is_the_home_app_s_own_format(tmp_path):
    """Task 3.1: complete_setup seeds the admin record the home app's own serialiser writes
    and its own parser accepts, as the app's uid, mode 0400, from stdin (never an argv), and
    leaves a record that is already there alone. Task 3.2: the admin is a real one, made
    per stack: a random password hashed by the app's own code at a small, explicit cost,
    which the app's production hasher verifies, and a TOTP key whose codes, computed by the
    harness's own RFC 6238 lines, are the app's."""
    from argon2 import PasswordHasher

    from bphome import auth, store, totp

    admin, other = ch.new_admin(), ch.new_admin()
    data = admin.record.to_json()
    assert store.parse_admin(data) == admin.record
    assert admin.record.password_hash.startswith("$argon2id$v=19$m=8,t=1,p=1$")
    assert ch.TEST_HASH_COST == {"time_cost": 1, "memory_cost": 8, "parallelism": 1,
                                 "hash_len": 32, "salt_len": 16}
    assert (admin.password, admin.record.admin_id, admin.record.totp_secret) != (
        other.password, other.record.admin_id, other.record.totp_secret)
    assert len(admin.password) >= 24
    assert admin.password not in repr(admin) and admin.record.totp_secret not in repr(admin)
    assert "argon2id" not in repr(admin)
    # The running app, with its production hasher, signs this admin in.
    data_dir = tmp_path / "data"
    data_dir.mkdir(mode=0o700)
    app_store = store.Store(data_dir)
    app_store.publish_admin(admin.record)
    app_auth = auth.Auth(app_store)
    now = 1_800_000_000.0
    step = int(now // 30)
    assert ch.totp_code(admin.record.totp_secret, step) == totp.code(admin.record.totp_secret, step)
    assert app_auth.verify(admin.password, ch.totp_code(admin.record.totp_secret, step), now)
    assert not app_auth.verify(other.password, ch.totp_code(admin.record.totp_secret, step + 1),
                               now + 30)
    assert PasswordHasher().verify(admin.record.password_hash, admin.password)
    # RFC 6238, appendix B (SHA-1, the 20-byte ASCII seed, truncated to 6 digits).
    seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert [ch.totp_code(seed, t // 30) for t in (59, 1111111109, 1234567890, 20000000000)] == [
        "287082", "081804", "005924", "353130"]
    assert ch.cookie_from([("Content-Type", "text/html"),
                           ("Set-Cookie", "bp_csrf=abc; HttpOnly; Path=/"),
                           ("set-cookie", "bp_session=x.y; HttpOnly")], "bp_session") == "x.y"
    assert ch.cookie_from([("Set-Cookie", "bp_csrf=abc; HttpOnly")], "bp_session") is None
    assert (store.ADMIN_FILE, store.ADMIN_MODE) == ("admin.json", 0o400)
    assert ch.SEED_ADMIN == ("set -eu; cd /data/bphome; [ ! -e admin.json ] || exit 0; umask 0377; "
                             "cat > .seed-admin; chmod 0400 .seed-admin; mv .seed-admin admin.json")
    cmd = ch.seed_command("bp-test-0123456789ab", REGISTRY + "init:dev", ch.SEED_ADMIN,
                          "abcd1234", volume="bphome-data")
    assert cmd[cmd.index("--user") + 1] == "7108:7108"
    assert cmd[cmd.index("--mount") + 1] == \
        "type=volume,source=bp-test-0123456789ab_bphome-data,target=/data/bphome"
    assert "argon2id" not in " ".join(cmd) and "-i" in cmd


def test_complete_setup_and_wait_healthy(monkeypatch):
    """wait_healthy keeps its meaning (/healthz 200 and every container as it should be) and
    then, by default, completes setup and waits for GET / to answer 200; setup=False stops
    before that, for the tests about the gate."""
    stack = ch.Stack("bp-test-0123456789ab")
    calls: list = []
    answers = {"/healthz": [(503, "healthz: 8 of 9"), (200, "healthz: ok")],
               "/": [(302, ""), (200, "<html>")]}
    monkeypatch.setattr(stack, "config", lambda: CONFIG)
    monkeypatch.setattr(stack, "ps", lambda: [_row("init", "exited"),
                                              _row("postgres", "running", "healthy"),
                                              _row("front", "running")])
    monkeypatch.setattr(stack, "http", lambda path: (calls.append(path), answers[path].pop(0))[1])
    monkeypatch.setattr(stack, "seed", lambda volume, script, data=None: calls.append(
        ("seed", volume, script, data)))
    monkeypatch.setattr(stack, "login", lambda: calls.append("login"))
    stack.wait_healthy(interval_s=0, setup=False)
    assert calls == ["/healthz", "/healthz"]
    assert stack.admin is None
    answers["/healthz"] = [(200, "healthz: ok")]
    calls.clear()
    stack.wait_healthy(interval_s=0)
    assert calls == ["/healthz", ("seed", "bphome-data", ch.SEED_ADMIN,
                                  stack.admin.record.to_json()), "login", "/", "/"]
    # The same admin is seeded again, never a second one.
    first = stack.admin
    stack.complete_setup()
    assert stack.admin is first and calls[-1][3] == first.record.to_json()
    answers["/healthz"], answers["/"] = [(200, "healthz: ok")], [(302, "")] * 3
    with pytest.raises(ch.HarnessError, match="GET / did not return 200"):
        stack.wait_healthy(timeout_s=0, interval_s=0)


def test_fetch_and_raw_do_not_follow_a_redirect():
    """The gate answers 302 /setup; a test must see that answer, not the page behind it. raw
    also sends the target and the Host exactly as the test wrote them."""
    import http.server
    import threading

    seen: list[tuple[str, str | None]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            # The request line as sent: http.server itself tidies a doubled leading slash
            # in self.path.
            seen.append((self.requestline.split()[1], self.headers.get("Host")))
            if self.path == "/setup":
                self.send_response(200)
                self.send_header("Content-Length", "5")
                self.end_headers()
                self.wfile.write(b"setup")
                return
            self.send_response(302)
            self.send_header("Location", "/setup")
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        stack = ch.Stack("bp-test-0123456789ab")
        stack._front = ("127.0.0.1", server.server_address[1])
        status, headers, body = stack.fetch("GET", "/system")
        assert (status, dict(headers).get("Location"), body) == (302, "/setup", "")
        assert stack.origin() == f"http://127.0.0.1:{server.server_address[1]}"
        assert stack.http("/setup") == (200, "setup")
        for target in ("//system", "/%2Fsystem", "/static/../system", "/SYSTEM"):
            status, headers, body = stack.raw("GET", target, {"Host": "rebind.example"})
            assert (status, headers.get("location"), body) == (302, "/setup", ""), target
            assert seen[-1] == (target, "rebind.example")
        with pytest.raises(ValueError):
            stack.raw("GET", "system")
    finally:
        server.shutdown()
        server.server_close()


def test_the_seed_user_owns_work_in_the_init_image():
    """The seeding user is /work's owner and group (volume-owners), so a seeded file
    looks like one the terminal's user writes."""
    rows = [line.split() for line in (REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp"
                                      / "etc" / "volume-owners").read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    work = [r for r in rows if r[0] == "work"]
    assert work and f"{work[0][1]}:{work[0][2]}" == ch.WORK_SEED_USER


# --- signalling a service's process (plan Revision 8: no s6 in service containers) --------


def test_signal_command_passes_the_command_line_and_signal_as_arguments():
    """The service's command line and the signal reach the script as arguments, never pasted
    into it; only the signals the container tests use are accepted, for known services."""
    argv = ch.signal_command("event-router", "STOP")
    assert argv[:2] == ["sh", "-c"] and argv[3:] == [
        "signal", ch.SERVICE_COMMANDS["event-router"], "STOP"]
    assert ch.SERVICE_COMMANDS["event-router"] not in argv[2]
    assert '"$1 "*' in argv[2] and 'kill -"$2"' in argv[2]
    for sig in ("STOP", "CONT", "KILL", "TERM"):
        assert ch.signal_command("event-router", sig)[-1] == sig
    with pytest.raises(ValueError, match="no command line is known"):
        ch.signal_command("python-services", "STOP")
    for bad in ("9", "SIGKILL", "STOP; echo injected", ""):
        with pytest.raises(ValueError, match="signal must be one of"):
            ch.signal_command("event-router", bad)


def test_signal_command_matches_only_the_service_process(tmp_path):
    """Run against a fake /proc layout: the script picks the process whose command line
    starts with the service's, not the gateway, not a check, not a longer name."""
    script = ch.signal_command("event-router", "STOP")[2]
    fake = script.replace("/proc/", f"{tmp_path}/proc/").replace(
        'kill -"$2" "$p" && echo "$p"', 'echo "$p"')
    cmdlines = {"8": "/usr/bin/python3\0-I\0/opt/bp/libexec/stack-gateway\0",
                "22": ch.SERVICE_COMMANDS["event-router"].replace(" ", "\0") + "\0",
                "30": "/usr/bin/python3\0-I\0/opt/bp/services/event-router/data/check\0",
                "31": "/opt/bp/event-router/venv/bin/python3\0-I\0/opt/bp/libexec/"
                      "event-router-serve-other\0"}
    for pid, text in cmdlines.items():
        (tmp_path / "proc" / pid).mkdir(parents=True)
        (tmp_path / "proc" / pid / "cmdline").write_text(text)
    proc = subprocess.run(["sh", "-c", fake, "signal", ch.SERVICE_COMMANDS["event-router"], "STOP"],
                          capture_output=True, text=True, timeout=30)
    assert (proc.returncode, proc.stdout.split()) == (0, ["22"]), proc.stderr


def test_signal_command_knows_the_dashboard_process_its_launcher_execs(tmp_path):
    """Task 2.2 (M14): memory-dashboard's row is the start of what its launcher execs (the
    venv's python running uvicorn on the dashboard's app directory), so a container test
    can freeze the dashboard and not its gateway or launcher."""
    import importlib.machinery
    import importlib.util
    path = REPO_ROOT / "images/python-services/rootfs/opt/bp/libexec/memory-dashboard-serve"
    loader = importlib.machinery.SourceFileLoader("memory_dashboard_serve_harness", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    launcher = importlib.util.module_from_spec(spec)
    loader.exec_module(launcher)
    execed = [launcher.PYTHON, *launcher.ARGV]
    row = ch.SERVICE_COMMANDS["memory-dashboard"]
    assert execed[:len(row.split(" "))] == row.split(" "), (row, execed)
    assert row.endswith("--app-dir /opt/bp/memory-dashboard/app"), row
    script = ch.signal_command("memory-dashboard", "STOP")[2]
    fake = script.replace("/proc/", f"{tmp_path}/proc/").replace(
        'kill -"$2" "$p" && echo "$p"', 'echo "$p"')
    cmdlines = {"8": "/usr/bin/python3\0-I\0/opt/bp/libexec/stack-gateway\0",
                "22": "\0".join(execed) + "\0",
                "30": "/usr/bin/python3\0-I\0/opt/bp/services/memory-dashboard/data/check\0"}
    for pid, text in cmdlines.items():
        (tmp_path / "proc" / pid).mkdir(parents=True)
        (tmp_path / "proc" / pid / "cmdline").write_text(text)
    proc = subprocess.run(["sh", "-c", fake, "signal", row, "STOP"],
                          capture_output=True, text=True, timeout=30)
    assert (proc.returncode, proc.stdout.split()) == (0, ["22"]), proc.stderr


# --- the setup form's fields (train 4: a field the app added broke a test after 2.5 h) ----


def test_setup_step_fields_are_the_apps_sets():
    """Each step's field helper gives exactly the set the home app requires of that step, so
    a field the app adds or drops fails here, offline, not in the container suite."""
    from bphome.app import SETUP_STEPS  # the harness put home/ on the path

    assert set(ch.step_1_fields("t", "p")) == SETUP_STEPS["password"]
    assert set(ch.step_2_fields("t", "123456")) == SETUP_STEPS["code"]


def test_setup_step_fields_values():
    assert ch.step_1_fields("t", "p") == {"csrf": "t", "step": "password", "password": "p",
                                          "password2": "p", "ollama": ch.OLLAMA_STUB_URL}
    assert ch.step_1_fields("t", "p", "http://o:1", again="q")["password2"] == "q"
    assert ch.step_1_fields("t", "p", "http://o:1")["ollama"] == "http://o:1"
    assert ch.step_2_fields("t", "123456", "m") == {"csrf": "t", "step": "code",
                                                     "code": "123456", "judge": "m"}


# --- a stopped container's light (train 7: it read "no answer within 4 s") ----------------


def test_stopped_reason_ok_takes_exactly_the_collectors_two_reasons():
    """The reasons the real collector gives a source that times out, is refused, or whose
    name does not resolve are each accepted, so a change of wording in the collector fails
    here, offline; near misses are refused."""
    import asyncio
    import socket

    from bphome.collector import Collector, Source  # the harness put home/ on the path

    async def timed_out():  # http_get's own 3.5 s limit, as a probe raises it
        await asyncio.wait_for(asyncio.sleep(10), 0.01)

    async def refused():
        raise ConnectionRefusedError(111, "Connection refused")

    async def unresolved():
        raise socket.gaierror(-2, "Name or service not known")

    collector = Collector([], store=None)
    got = {fn.__name__: asyncio.run(collector.run_source(Source("x", ("compliance",), fn)))
           ["compliance"] for fn in (timed_out, refused, unresolved)}
    assert {k: (r.state, r.reason) for k, r in got.items()} == {
        "timed_out": ("red", "compliance: no answer within 4 s"),
        "refused": ("red", "compliance: not reachable: connection refused"),
        "unresolved": ("red", "compliance: not reachable: the name does not resolve")}
    assert all(ch.stopped_reason_ok("compliance", r.reason) for r in got.values())

    async def hangs():  # the collector's own cap cuts it off; the 4 in the reason is CAP_S
        await asyncio.sleep(10)

    short = Collector([], store=None, cap=0.05)
    assert asyncio.run(short.run_source(Source("x", ("compliance",), hangs)))[
        "compliance"].reason == "compliance: no answer within 0.05 s"
    for near_miss in ("compliance: no answer within 5 s", "compliance: no answer within 4 s.",
                      "compliance: no answer within 4 s after 2 tries",
                      "qdrant: no answer within 4 s", "xcompliance: no answer within 4 s",
                      "compliance: not reachable", "compliance: not reachable: ",
                      "qdrant: not reachable: connection refused",
                      "compliance: GET /healthz/services did not answer HTTP",
                      "compliance: the gateway reported no entry for it", ""):
        assert not ch.stopped_reason_ok("compliance", near_miss), near_miss


# --- images_under_test / version_under_test (the 1.0.0 dry run of 2026-11-26) ----------------

def test_the_images_and_version_under_test_follow_the_environment(monkeypatch):
    """build/release.sh's tests step sets BP_VERSION and the image variables to the release's;
    the upgrade tests compare with these, not with dev.env."""
    dev = ch.dev_images()
    for var in dev:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv(ch.VERSION_VAR, raising=False)
    assert ch.images_under_test() == dev
    assert ch.version_under_test() == ch.dev_version()
    release = {var: f"{ref.rpartition(':')[0]}:1.0.0" for var, ref in dev.items()}
    for var, ref in release.items():
        monkeypatch.setenv(var, ref)
    monkeypatch.setenv(ch.VERSION_VAR, "1.0.0")
    assert ch.images_under_test() == release
    assert ch.version_under_test() == "1.0.0"
    # compose_env starts the same images and version from the same environment.
    import os
    env = ch.compose_env(dict(os.environ), None, "bp-test-0123456789ab")
    assert {var: env[var] for var in release} == release and env[ch.VERSION_VAR] == "1.0.0"


def test_an_empty_value_falls_back_to_dev_env(monkeypatch):
    for var in ch.dev_images():
        monkeypatch.setenv(var, "")
    monkeypatch.setenv(ch.VERSION_VAR, "")
    assert ch.images_under_test() == ch.dev_images()
    assert ch.version_under_test() == ch.dev_version()
