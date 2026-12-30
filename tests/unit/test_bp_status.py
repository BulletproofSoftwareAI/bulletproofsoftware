"""bp status and bp doctor, offline (plan Task 8.2).

bp status prints the home page's lights and has none of its own: these tests change the
page's table, its sources and its view under it and see bp status follow, so a bp status
that kept a list or a check of its own would fail them.
tests/container/test_backup.py::test_status_matches_home_lights compares the two on the
running stack. bp doctor says only what it can check from one container.
"""

from __future__ import annotations

import html as htmllib
import io
import re
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import backup_env  # noqa: E402,F401  (puts the init image's lib on the path)
from bpbackup import doctor  # noqa: E402
from test_bphome import Fake, home, lights_of, run_round, secrets_dir  # noqa: E402,F401

from bphome import app as home_app  # noqa: E402
from bphome import health, probes, status  # noqa: E402
from bphome import lights as lights_module  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec" / "bp"
LINE = re.compile(r"([a-z0-9-]+): ([a-z]+) \((.*)\)")


def bp_status(collector, clock, argv=("bp", "status"), **kw) -> tuple[int, list[str], str]:
    out, err = io.StringIO(), io.StringIO()
    code = status.main(list(argv), out, err, collector=collector, clock=clock, **kw)
    return code, out.getvalue().splitlines(), err.getvalue()


def page(client) -> list[tuple[str, str, str]]:
    return [(name, light["state"], htmllib.unescape(light["reason"]))
            for name, light in lights_of(client.get("/system").text).items()]


def as_on_the_page(lights):
    """Lights in the table's order, put as the System page puts them: what needs a look, then
    the healthy, then what is not installed, each group in the table's order."""
    return sorted(lights, key=lambda light: {"green": 1, "absent": 2}.get(light[1], 0))


def test_status_prints_every_light_of_the_page_in_the_table_s_order(home):
    client, collector, clock, fakes = home
    fakes["qdrant"].answer = {"qdrant": Result("red", "qdrant: GET /collections answered 500")}
    fakes["ollama"].answer = {"ollama": Result("amber", "ollama: not set yet: no Ollama address "
                                                        "is stored", health.FIX_ADDRESS)}
    code, lines, err = bp_status(collector, clock)
    assert code == 1 and err == ""
    # One round was run: every source was asked once, as the page's collector asks them.
    assert {key: fake.calls for key, fake in fakes.items()} == {key: 1 for key in fakes}
    printed = [LINE.fullmatch(line).groups() for line in lines]
    assert [name for name, _s, _r in printed] == [spec.name for spec in lights_module.LIGHTS]
    assert [(name, state, reason[len(name) + 2:]) for name, state, reason in page(client)] == \
        as_on_the_page(printed)
    assert "qdrant: red (GET /collections answered 500)" in lines
    assert "ollama: amber (not set yet: no Ollama address is stored)" in lines
    assert "postgres: green (ok: fake)" in lines
    assert all(LINE.fullmatch(line) for line in lines)
    # It is health.collect, the page's own view, line for line.
    assert lines == [status.line(light) for light in health.collect(collector, clock())]
    viewed = [(v["name"], v["state"], v["reason"]) for v in home_app.view(collector, clock())]
    assert page(client) == as_on_the_page(viewed)


def test_status_exit_code_is_zero_only_when_every_light_is_green(home):
    _client, collector, clock, fakes = home
    code, lines, _err = bp_status(collector, clock)
    assert code == 0 and all(" green (" in line for line in lines)
    assert len(lines) == len(lights_module.LIGHTS)
    for state in ("amber", "red"):
        fakes["valkey"].answer = {"valkey": Result(state, "valkey: not well")}
        code, lines, _err = bp_status(collector, clock)
        assert code == 1 and f"valkey: {state} (not well)" in lines
    # Without a round the cache is empty, and a light that is not green is not a success.
    _client, collector, clock, _fakes = home
    collector.entries.clear()
    code, lines, _err = bp_status(collector, clock, run_round=False)
    assert code == 1 and lines[0] == "first-start: checking (no result yet)"


def test_status_follows_the_page_s_table_without_a_change_of_its_own(home, monkeypatch):
    """A light added to the page's table, with its source, is printed; one that depends on
    an amber light (lights.NEEDS) is amber here as on the page. bp status holds no name."""
    client, collector, clock, fakes = home
    extra = lights_module.LightSpec("metrics-engine", "Metrics engine", "metrics-engine",
                                    "Run docker compose logs metrics-engine")
    fake = Fake(("metrics-engine",))
    collector.sources.append(Source("metrics-engine", fake.lights, fake))
    for module in (lights_module, home_app, health, probes):
        if hasattr(module, "LIGHTS"):
            monkeypatch.setattr(module, "LIGHTS", (*lights_module.LIGHTS, extra))
    monkeypatch.setattr(lights_module, "NEEDS", {"valkey": ("ollama",)})
    fakes["ollama"].answer = {"ollama": Result("amber", "ollama: degraded: no answer",
                                               health.FIX_NOT_ANSWERING)}
    code, lines, _err = bp_status(collector, clock)
    assert lines[-1] == "metrics-engine: green (ok: fake)"
    viewed = home_app.view(collector, clock())
    assert [line.split(":")[0] for line in lines] == [v["name"] for v in viewed]
    by_name = {line.split(":")[0]: line for line in lines}
    assert by_name["valkey"].startswith("valkey: amber ("), by_name["valkey"]
    assert {v["name"]: v["state"] for v in viewed}["valkey"] == "amber"
    assert {n: s for n, s, _r in page(client)}["valkey"] == "amber"
    assert code == 1
    for name in ("status.py",):
        text = (REPO_ROOT / "home" / "bphome" / name).read_text()
        for spec in lights_module.LIGHTS:
            assert f'"{spec.name}"' not in text, f"bp status names the light {spec.name}"


def test_status_prints_what_health_collect_returns_and_nothing_else(home, monkeypatch):
    _client, collector, clock, _fakes = home
    seen = []

    def collect(got_collector, now=None):
        seen.append((got_collector, now))
        return [health.Light("one", "green", "one: ok: as the page says"),
                health.Light("two", "stale", "two: no result for 40 s", "a fix line"),
                health.Light("three", "amber", "a reason without its name")]

    monkeypatch.setattr(health, "collect", collect)
    code, lines, err = bp_status(collector, clock)
    assert seen == [(collector, clock())]
    assert lines == ["one: green (ok: as the page says)", "two: stale (no result for 40 s)",
                     "three: amber (a reason without its name)"]
    assert code == 1 and err == ""


def test_the_live_collector_is_the_one_the_app_serves_with(secrets_dir, monkeypatch):
    """serve() builds Collector(default_sources(store, project, ...), store); so does bp
    status, from the same secrets directory, without the Memory panel's cache."""
    monkeypatch.setenv("BP_HOME_SECRETS", str(secrets_dir))
    made = []
    real = probes.default_sources

    def spy(store, project):
        made.append((store, project))
        return real(store, project)

    monkeypatch.setattr(probes, "default_sources", spy)
    collector = status.live_collector()
    assert isinstance(collector, Collector) and len(made) == 1
    assert isinstance(made[0][0], SecretStore)
    assert [s.key for s in collector.sources] == [s.key for s in real(*made[0])]
    # Every light of the page is filled; the outcomes and cost sources fill
    # panels, not a light, and the band's summary (M4 slice S8) an entry of its
    # own (probes.py: "Four sources fill no light"; the Memory panel's is not passed here).
    filled = [light for s in collector.sources for light in s.lights]
    names = {spec.name for spec in lights_module.LIGHTS}
    assert sorted(light for light in filled if light in names) == sorted(names)
    from bphome import economics, outcomes, project
    assert sorted(light for light in filled if light not in names) == sorted(
        [project.BAND_ENTRY, economics.KEY, outcomes.KEY])
    source = (REPO_ROOT / "home" / "bphome" / "app.py").read_text()
    # Since pull request 39 the app also hands default_sources its panels' caches (and Code
    # hardener's and, since C5.3, AgentXDR's view their caches); the lights' sources are the same with or without them
    # (probes.default_sources).
    assert ("collector = Collector(default_sources(store, project, outcomes=outcomes, "
            "memory=memory_cache,\n                                          "
            "codehardener=codehardener, agentxdr=agentxdr,\n"
            "                                          history=history, costs=costs, figures=figures,\n"
            "                                          alerts=alerts),") in source
    assert "return Collector(default_sources(store, ProjectCache()), store)" in (
        REPO_ROOT / "home" / "bphome" / "status.py").read_text()
    assert 'SecretStore(os.environ.get("BP_HOME_SECRETS", "/secrets/bphome"))' in source
    assert 'SecretStore(os.environ.get("BP_HOME_SECRETS", "/secrets/bphome"))' in (
        REPO_ROOT / "home" / "bphome" / "status.py").read_text()


@pytest.mark.parametrize("argv", [["bp"], ["bp", "backup"], ["bp", "status", "x"],
                                  ["bp", "--help"], ["bp", "doctor"]])
def test_anything_but_status_is_the_usage(home, argv):
    _client, collector, clock, fakes = home
    code, lines, err = bp_status(collector, clock, argv=argv)
    assert code == 2 and lines == [] and err.startswith("usage: bp status\n")
    assert ("docker compose --env-file images.lock --profile tools run --rm backup | restore "
            "| doctor") in err
    assert sum(fake.calls for fake in fakes.values()) == 0


def test_a_round_that_cannot_be_run_is_one_line_and_exit_2(home, monkeypatch):
    _client, collector, clock, _fakes = home

    async def broken():
        raise RuntimeError("a value that must not be printed")

    monkeypatch.setattr(collector, "run_round", broken)
    code, lines, err = bp_status(collector, clock)
    assert code == 2 and lines == []
    assert err == "bp status: the lights could not be read: RuntimeError\n"


def test_the_launcher_is_in_the_image_and_runs_status_only():
    text = LAUNCHER.read_text()
    assert text.startswith("#!/opt/bp/bphome/venv/bin/python3 -I\n")
    assert stat.S_IMODE(LAUNCHER.stat().st_mode) == 0o755
    assert "from bphome.status import main" in text
    assert text.rstrip().endswith("sys.exit(main(sys.argv, sys.stdout, sys.stderr))")
    dockerfile = (REPO_ROOT / "images" / "python-services" / "Dockerfile").read_text()
    assert "/opt/bp/libexec/bp /opt/bp/libexec/bphome-admin; do" in dockerfile
    assert "bphome.status" in dockerfile


# --- bp doctor ---------------------------------------------------------------------------


GIB = 1024 ** 3


# Init's list of volumes, as etc/volume-mounts gives it (doctor adds /backups).
LISTED = "# a comment\n/secrets\n/mnt/volumes/postgres-data\n"


def reader(mem_kb: int | None = 16 * 1024 * 1024, **files: str):
    table = {doctor.VOLUME_LIST: LISTED, **files}
    if mem_kb is not None:
        table[doctor.MEMINFO] = f"MemFree: 1 kB\nMemTotal:       {mem_kb} kB\nSwapTotal: 0 kB\n"
    return lambda path: table.get(path)


def volume_check(tmp_path, lines: list[str], code: int = 0) -> str:
    """A stand-in for the volume check: prints ``lines`` and keeps its arguments in
    <tmp_path>/args, one per line."""
    script = tmp_path / "volume-check.sh"
    body = "".join(f"printf '%s\\n' {line!r}\n" for line in lines)
    script.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {tmp_path / 'args'}\n"
                      f"{body}exit {code}\n")
    return str(script)


def test_doctor_checks_init_s_volumes_and_the_backups_volume(tmp_path):
    """Review finding 3: init does not mount the backups volume, so doctor checks it at the
    tools' /backups, after the volumes of init's list."""
    code, _out = run_doctor(tmp_path, NAMED, reader())
    assert code == 0
    assert (tmp_path / "args").read_text().split() == [
        "/secrets", "/mnt/volumes/postgres-data", "/backups"]
    assert doctor.VOLUME_LIST == "/opt/bp/etc/volume-mounts"
    shipped = (backup_env.BP_ROOT / "etc" / "volume-mounts").read_text()
    assert "/backups" not in shipped.split() and "/mnt/volumes/backups" not in shipped.split()
    code, out = run_doctor(tmp_path, NAMED, reader(**{doctor.VOLUME_LIST: "# nothing\n"}))
    assert code == 2
    assert "  not checked: the list of volumes /opt/bp/etc/volume-mounts cannot be read\n" in out


def run_doctor(tmp_path, lines, read, code: int = 0) -> tuple[int, str]:
    out: list[str] = []
    got = doctor.run(out.append, "1.4.0", volume_check(tmp_path, lines, code), read)
    return got, "\n".join(out) + "\n"


NAMED = ["volume-check: /secrets is a named volume",
         "volume-check: /mnt/volumes/postgres-data is a named volume"]


def test_doctor_prints_each_check_and_what_it_cannot_check(tmp_path):
    read = reader(**{"/sys/fs/cgroup/memory.max": "max\n", "/sys/fs/cgroup/pids.max": "max\n"})
    code, out = run_doctor(tmp_path, NAMED, read)
    assert code == 0
    assert out == (
        "bp doctor (version 1.4.0)\n"
        "\n"
        "Volumes (a host folder instead of a named volume corrupts SQLite databases):\n"
        "  volume-check: /secrets is a named volume\n"
        "  volume-check: /mnt/volumes/postgres-data is a named volume\n"
        "\n"
        "Memory:\n"
        "  Docker offers 16.0 GiB of memory; the design needs 8 GB of Docker memory\n"
        "  this container's memory limit: none set\n"
        "  not checked: the other containers' memory limits (a container reads only its own; "
        "compose.yaml sets none on any service)\n"
        "\n"
        "Process limit:\n"
        "  this container's pids limit: none set\n"
        "  not checked: the other containers' pids limits (a container reads only its own; "
        "compose.yaml sets pids_limit only on workspace, 2048, and claude-install, 512)\n"
        "\n"
        "Ollama:\n"
        "  not checked: doctor has no network. The Ollama check is the ollama line of:\n"
        "    docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status\n")


def test_doctor_warns_about_a_bind_mount_and_too_little_memory(tmp_path):
    warning = "WARNING: /mnt/volumes/work is a bind mount of a host folder (virtiofs); move it"
    code, out = run_doctor(tmp_path, [NAMED[0], warning], reader())
    assert code == 1 and f"  {warning}\n" in out
    code, out = run_doctor(tmp_path, NAMED, reader(mem_kb=4 * 1024 * 1024))
    assert code == 1
    assert ("  WARNING: Docker offers 4.0 GiB of memory; the design needs 8 GB of Docker memory. "
            "Give Docker more memory in its settings\n") in out
    # A Docker set to 8 GB reports a little less than 8 GiB: that is not a warning.
    code, out = run_doctor(tmp_path, NAMED, reader(mem_kb=int(7.75 * 1024 * 1024)))
    assert code == 0 and "WARNING" not in out and "Docker offers 7.8 GiB" in out
    code, out = run_doctor(tmp_path, NAMED, reader(mem_kb=int(7.1 * 1024 * 1024)))
    assert code == 1


def test_doctor_reports_its_own_limits_as_the_cgroup_states_them(tmp_path):
    code, out = run_doctor(tmp_path, NAMED, reader(**{
        "/sys/fs/cgroup/memory.max": "2147483648\n", "/sys/fs/cgroup/pids.max": "512\n"}))
    assert code == 0
    assert "  this container's memory limit: 2147483648\n" in out
    assert "  this container's pids limit: 512\n" in out
    # cgroup v1: its files, and its way of writing "no limit".
    code, out = run_doctor(tmp_path, NAMED, reader(**{
        "/sys/fs/cgroup/memory/memory.limit_in_bytes": "9223372036854771712\n",
        "/sys/fs/cgroup/pids/pids.max": "max\n"}))
    assert "  this container's memory limit: none set\n" in out
    assert "  this container's pids limit: none set\n" in out
    # Nothing readable, or something unexpected: said, never guessed.
    code, out = run_doctor(tmp_path, NAMED, reader(**{"/sys/fs/cgroup/pids.max": "many\n"}))
    assert code == 0
    assert ("  this container's memory limit: not checked: this container's cgroup files are "
            "not readable (/sys/fs/cgroup/memory.max, "
            "/sys/fs/cgroup/memory/memory.limit_in_bytes)\n") in out
    assert ("  this container's pids limit: not checked: /sys/fs/cgroup/pids.max holds an "
            "unexpected value\n") in out


PIDS_SENTENCE = re.compile(r"compose\.yaml sets pids_limit only on (.+)\)\n")
PIDS_ITEM = re.compile(r"([a-z0-9-]+), ([0-9]+)")
MEMORY_KEYS = ("mem_limit", "memswap_limit", "mem_reservation")


def test_doctor_s_sentences_on_the_other_containers_limits_are_compose_s(tmp_path):
    """What doctor says compose.yaml sets is what the compose model has (review m56-2c-r2,
    Low 1). The model is test_compose_config's with both profiles enabled (profiled), so the
    tools' and the upgrade's one-shots count too; its pids_limit rule reads the default
    profile only. Each service's pids_limit is exactly the list in doctor's pids sentence,
    which holds nothing but "<service>, <limit>" items; and no service sets a memory limit
    or reservation, as its memory sentence says."""
    from test_compose_config import profiled, services

    every = services(profiled())
    pids = {name: spec["pids_limit"] for name, spec in every.items()
            if spec.get("pids_limit") is not None}

    def memory_of(spec: dict) -> bool:
        resources = (spec.get("deploy") or {}).get("resources") or {}
        return (any(spec.get(key) for key in MEMORY_KEYS)
                or any("memory" in (resources.get(part) or {})
                       for part in ("limits", "reservations")))

    memory = sorted(name for name, spec in every.items() if memory_of(spec))
    _code, out = run_doctor(tmp_path, NAMED, reader())
    said = PIDS_SENTENCE.search(out)
    assert said, out
    listed = said.group(1)
    assert re.fullmatch(r"#(, (and )?#)*", PIDS_ITEM.sub("#", listed)), listed
    named = {name: int(limit) for name, limit in PIDS_ITEM.findall(listed)}
    assert named == pids, (named, pids)
    assert memory == [] and "compose.yaml sets none on any service)\n" in out, memory


def test_doctor_says_when_a_check_could_not_be_run(tmp_path):
    code, out = run_doctor(tmp_path, ["volume-check: the mount table is empty"], reader(), code=2)
    assert code == 2 and "  not checked: the volume check ended with exit code 2\n" in out
    code, out = run_doctor(tmp_path, NAMED, reader(mem_kb=None))
    assert code == 2 and "  not checked: MemTotal is not in /proc/meminfo\n" in out
    out_lines: list[str] = []
    code = doctor.run(out_lines.append, "1.4.0", str(tmp_path / "absent.sh"), reader())
    assert code == 2 and any("not checked: the volume check ended with exit code" in line
                             for line in out_lines)


def test_doctor_names_the_design_s_figure_and_the_real_volume_check():
    design = (REPO_ROOT / "docs" / "design.md").read_text()
    assert f"{doctor.DESIGN_GB} GB of Docker memory" in design
    assert doctor.VOLUME_CHECK == "/opt/bp/lib/firststart/00-volume-check.sh"
    assert (backup_env.BP_ROOT / "lib" / "firststart" / "00-volume-check.sh").is_file()
    assert doctor.mem_total("MemTotal: 1024 kB\n") == 1024 * 1024
    assert doctor.mem_total("MemFree: 1 kB\n") is None and doctor.mem_total(None) is None
    # The status line doctor points to is the one the docs give.
    assert doctor.STATUS_LINE in (REPO_ROOT / "docs" / "backup.md").read_text()
