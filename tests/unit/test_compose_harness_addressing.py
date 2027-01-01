"""Offline tests for the container harness's own addressing of test stacks (m4net).

Every network of a ``bp-test-`` stack gets an explicit subnet from TEST_SUBNET_RANGE through a
generated compose override, so a test stack never draws from Docker's default address pools
(the first Milestone 4 container run failed with "all predefined address pools have been fully
subnetted": the machine's other projects hold most of them). docs/m4-test-rules.md, "Test
stacks address their own networks", has the why. The Stack tests drive a fake ``docker``
(subprocess.run replaced); the render tests run ``docker compose config`` only, as the golden
tests do.
"""

from __future__ import annotations

import ipaddress
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "container"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "unit" / "golden"))
import compose_harness as ch  # noqa: E402
import regen  # noqa: E402

FIXTURES = REPO_ROOT / "compose.egress-fixtures.yaml"
# G6: the page-read fixtures (tests/container/test_web_read.py), on a public-unicast network of
# their own, beside the egress fixtures' and never overlapping it.
WEB_FIXTURES = REPO_ROOT / "compose.web-fixtures.yaml"
TEN = ipaddress.ip_network("10.0.0.0/8")
OVERLAP = ("failed to create network bp-test-x_edge: Error response from daemon: invalid pool "
           "request: Pool overlaps with other one on this address space")
EXHAUSTED = ("failed to create network bp-test-x_internal: Error response from daemon: all "
             "predefined address pools have been fully subnetted")


def net(text: str) -> ipaddress.IPv4Network:
    return ipaddress.ip_network(text)


def project(i: int) -> str:
    return ch.new_project_name(f"{i:012x}")


@pytest.fixture(autouse=True)
def no_claims():
    """Every test starts and ends with no stack of this process holding a block."""
    ch._ADDRESSING.clear()
    yield
    for state in list(ch._ADDRESSING.values()):
        ch.shutil.rmtree(state.directory, ignore_errors=True)
    ch._ADDRESSING.clear()


# --- the reserved range -------------------------------------------------------------------


def fixture_subnets(path: Path = FIXTURES) -> list[ipaddress.IPv4Network]:
    return [net(s) for s in re.findall(r"subnet:\s*([0-9./]+)", path.read_text())]


def fixture_private_addresses() -> list[ipaddress.IPv4Address]:
    """The addresses compose.egress-fixtures.yaml maps listed names to for the "private"
    refusal: they must stay outside every test stack, or the refusal's meaning changes."""
    found = re.findall(r'"[a-z0-9.-]+:([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)"', FIXTURES.read_text())
    return [ipaddress.ip_address(a) for a in found if ipaddress.ip_address(a).is_private
            and not ipaddress.ip_address(a).is_loopback
            and not ipaddress.ip_address(a).is_link_local]


def test_reserved_range_is_a_slice_of_ten_slash_eight():
    assert ch.TEST_SUBNET_RANGE.subnet_of(TEN)
    assert ch.TEST_SUBNET_RANGE.prefixlen in (12, 16)
    assert ch.STACK_BLOCK_PREFIX > ch.TEST_SUBNET_RANGE.prefixlen
    assert ch.NETWORK_PREFIX in (27, 28) and ch.NETWORK_PREFIX > ch.STACK_BLOCK_PREFIX


def test_docker_default_pools_are_the_engines_defaults():
    want = [net(f"172.{n}.0.0/16") for n in range(17, 32)] + [net("192.168.0.0/16")]
    assert list(ch.DOCKER_DEFAULT_POOLS) == want


def test_reserved_range_overlaps_no_default_pool_and_no_fixture_address():
    assert fixture_subnets() == [net("11.0.0.0/24")]
    assert fixture_subnets(WEB_FIXTURES) == [net("11.0.1.0/24")]
    assert not net("11.0.0.0/24").overlaps(net("11.0.1.0/24"))
    assert [str(a) for a in fixture_private_addresses()] == ["10.0.0.1"]
    for pool in ch.DOCKER_DEFAULT_POOLS:
        assert not ch.TEST_SUBNET_RANGE.overlaps(pool), pool
    for subnet in fixture_subnets() + fixture_subnets(WEB_FIXTURES):
        assert not ch.TEST_SUBNET_RANGE.overlaps(subnet), subnet
        assert any(subnet.subnet_of(f) for f in ch.FORBIDDEN_RANGES), subnet
    for address in fixture_private_addresses():
        assert address not in ch.TEST_SUBNET_RANGE, address
        assert any(address in f for f in ch.FORBIDDEN_RANGES), address
    for pool in ch.DOCKER_DEFAULT_POOLS:
        assert pool in ch.FORBIDDEN_RANGES


def test_every_block_of_many_projects_lies_in_the_range_and_outside_the_forbidden_ones():
    for i in range(2000):
        block = ch.stack_block(project(i))
        assert block.prefixlen == ch.STACK_BLOCK_PREFIX and block.subnet_of(ch.TEST_SUBNET_RANGE)
        assert not any(block.overlaps(f) for f in ch.FORBIDDEN_RANGES), block


@pytest.mark.parametrize("fixtures, own", [(FIXTURES, "egress-fixture"),
                                           (WEB_FIXTURES, "web-fixture")])
def test_a_block_holds_every_network_the_test_stacks_declare(fixtures, own):
    """compose.yaml, compose.test.yaml and each fixture file, rendered: every network a
    stack must address fits in one block. A fixture network that sets its own subnet is not
    addressed (addressable_networks) and takes no slot of the block (assign_subnets skips
    only slots that overlap it, and FORBIDDEN_RANGES keeps every block clear of it)."""
    config = regen.compose_model(("compose.yaml", "compose.test.yaml", fixtures.name))
    names = ch.addressable_networks(config)
    # host-stores: the opt-in profile's network (gap 7a), rendered with every profile.
    # xdr: the bphome-only network over which the dashboard reads AgentXDR (C5.3).
    # web: a2a-gateway's network to markdown-for-agents, its page-read converter (G6);
    # web-health: the home app's network to it, for its light (G6).
    assert names == ["agent", "edge", "host-stores", "install", "internal", "web", "web-health",
                     "work", "xdr"]
    assert set(config["networks"]) == {*names, own}
    assert ch.own_subnets(config) == fixture_subnets(fixtures)
    slots = 2 ** (ch.NETWORK_PREFIX - ch.STACK_BLOCK_PREFIX)
    assert len(names) <= slots


# --- the allocator --------------------------------------------------------------------------


def test_block_is_deterministic_per_project():
    assert ch.stack_block(project(7)) == ch.stack_block(project(7))
    assert ch.stack_block(project(7), [net("192.0.2.0/24")]) == ch.stack_block(project(7))


def test_blocks_spread_over_the_range():
    blocks = {ch.stack_block(project(i)) for i in range(200)}
    assert len(blocks) > 100


def test_block_walks_past_unavailable_ones_in_order():
    first = ch.stack_block(project(1))
    blocks = list(ch.TEST_SUBNET_RANGE.subnets(new_prefix=ch.STACK_BLOCK_PREFIX))
    nxt = blocks[(blocks.index(first) + 1) % len(blocks)]
    # A /28 inside the block (an existing network) makes the whole block unavailable.
    inside = list(first.subnets(new_prefix=28))[5]
    assert ch.stack_block(project(1), [inside]) == nxt
    assert ch.stack_block(project(1), [first, nxt]) == blocks[(blocks.index(first) + 2) % len(blocks)]


def test_no_two_live_stacks_share_a_block_until_the_range_is_full():
    taken: list[ipaddress.IPv4Network] = []
    count = len(list(ch.TEST_SUBNET_RANGE.subnets(new_prefix=ch.STACK_BLOCK_PREFIX)))
    for i in range(count):
        block = ch.stack_block(project(i), taken)
        assert not any(block.overlaps(t) for t in taken), block
        taken.append(block)
    with pytest.raises(ch.HarnessError, match="no free"):
        ch.stack_block(project(count), taken)


def test_a_range_wide_unavailable_network_exhausts_the_allocator_with_a_clear_error():
    with pytest.raises(ch.HarnessError, match=re.escape(str(ch.TEST_SUBNET_RANGE))):
        ch.stack_block(project(3), [net("10.0.0.0/8")])


def config_with(networks: dict) -> dict:
    return {"name": "x", "services": {}, "networks": networks}


def test_addressable_networks_skip_external_and_own_subnets():
    config = config_with({
        "edge": {"name": "x_edge", "ipam": {}},
        "internal": {"name": "x_internal", "ipam": {}, "internal": True},
        "plain": {"name": "x_plain"},
        "driver-only": {"name": "x_d", "ipam": {"driver": "default"}},
        "outside": {"name": "shared", "external": True},
        "own": {"name": "x_own", "internal": True, "ipam": {"config": [{"subnet": "11.0.0.0/24"}]}},
    })
    assert ch.addressable_networks(config) == ["driver-only", "edge", "internal", "plain"]
    assert ch.own_subnets(config) == [net("11.0.0.0/24")]


def test_assign_subnets_gives_each_network_its_own_slot_of_the_block():
    block = net("10.231.4.0/24")
    got = ch.assign_subnets(block, ["work", "edge", "internal"])
    assert got == {"edge": net("10.231.4.0/27"), "internal": net("10.231.4.32/27"),
                   "work": net("10.231.4.64/27")}


def test_assign_subnets_keeps_existing_networks_and_skips_occupied_slots():
    block = net("10.231.4.0/24")
    got = ch.assign_subnets(block, ["agent", "edge", "internal"],
                            keep={"internal": net("10.231.4.0/27")},
                            occupied=[net("10.231.4.40/29")])
    assert got == {"internal": net("10.231.4.0/27"), "agent": net("10.231.4.64/27"),
                   "edge": net("10.231.4.96/27")}


def test_assign_subnets_refuses_more_networks_than_slots():
    names = [f"n{i}" for i in range(2 ** (ch.NETWORK_PREFIX - ch.STACK_BLOCK_PREFIX) + 1)]
    with pytest.raises(ch.HarnessError, match="slots"):
        ch.assign_subnets(net("10.231.4.0/24"), names)


def test_override_adds_only_ipam():
    doc = ch.addressing_override({"edge": net("10.231.4.0/27"), "internal": net("10.231.4.32/27")})
    assert doc == {"networks": {
        "edge": {"ipam": {"config": [{"subnet": "10.231.4.0/27"}]}},
        "internal": {"ipam": {"config": [{"subnet": "10.231.4.32/27"}]}}}}


def test_override_keeps_every_shipped_network_attribute_when_rendered(tmp_path):
    """Rendered by compose itself: with the override, each network is the one without it plus
    the subnet; internal: true stays, and the fixture's own 11.0.0.0/24 wins."""
    files = ["compose.yaml", "compose.test.yaml", FIXTURES.name]
    base = regen.compose_model(files)
    names = ch.addressable_networks(base)
    subnets = ch.assign_subnets(ch.stack_blocks()[4], names)
    override = tmp_path / "addressing.json"
    override.write_text(json.dumps(ch.addressing_override(subnets)))
    got = regen.compose_model([*files, str(override)])
    assert set(got["networks"]) == set(base["networks"])
    for name, spec in base["networks"].items():
        want = dict(spec)
        if name in subnets:
            want["ipam"] = {**spec.get("ipam", {}), "config": [{"subnet": str(subnets[name])}]}
        assert got["networks"][name] == want, name
    assert got["networks"]["egress-fixture"]["ipam"] == {"config": [{"subnet": "11.0.0.0/24"}]}
    assert all(got["networks"][n].get("internal") is True
               for n in ("internal", "work", "install", "agent", "egress-fixture"))
    assert "internal" not in got["networks"]["edge"]
    assert got["services"] == base["services"]


def test_parse_network_inspect_splits_this_projects_networks_from_the_rest():
    rows = [
        {"Name": "bridge", "Labels": {}, "IPAM": {"Config": [{"Subnet": "172.17.0.0/16"}]}},
        {"Name": "v6", "Labels": None,
         "IPAM": {"Config": [{"Subnet": "fd00::/64"}, {"Subnet": "10.213.44.0/24"}]}},
        {"Name": "none", "Labels": {}, "IPAM": {"Config": []}},
        {"Name": "host", "Labels": {}, "IPAM": {"Config": None}},
        {"Name": "bp-test-000000000001_edge", "IPAM": {"Config": [{"Subnet": "10.231.1.0/27"}]},
         "Labels": {"com.docker.compose.project": "bp-test-000000000001",
                    "com.docker.compose.network": "edge"}},
        {"Name": "bp-test-000000000002_edge", "IPAM": {"Config": [{"Subnet": "10.231.2.0/27"}]},
         "Labels": {"com.docker.compose.project": "bp-test-000000000002",
                    "com.docker.compose.network": "edge"}},
    ]
    taken, mine = ch.parse_network_inspect(json.dumps(rows), "bp-test-000000000001")
    assert taken == [net("172.17.0.0/16"), net("10.213.44.0/24"), net("10.231.2.0/27")]
    assert mine == {"edge": net("10.231.1.0/27")}


def test_pool_overlap_is_told_from_pool_exhaustion():
    assert ch.is_pool_overlap(OVERLAP)
    assert not ch.is_pool_overlap(EXHAUSTED)
    assert not ch.is_pool_overlap("")


# --- the stack, with a fake docker ----------------------------------------------------------


NETWORKS = {
    "edge": {"name": "P_edge", "ipam": {}},
    "internal": {"name": "P_internal", "ipam": {}, "internal": True},
    "work": {"name": "P_work", "ipam": {}, "internal": True},
    "install": {"name": "P_install", "ipam": {}, "internal": True},
    "agent": {"name": "P_agent", "ipam": {}, "internal": True},
}


def _verb(cmd: list[str], files: int) -> str:
    """The compose verb of a ``docker compose -p P -f ...`` argv, past a ``--profile X``
    (Stack.tool, Task 8.2)."""
    i = cmd.index("-p") + 2 + 2 * files
    while cmd[i] == "--profile":
        i += 2
    return cmd[i]


class FakeDocker:
    """subprocess.run for docker: compose config answers ``networks``; network ls/inspect
    answer ``existing``; ``creates`` scripts the answers of up/run/create in order (then 0)."""

    def __init__(self, networks: dict | None = None, existing: list[dict] | None = None,
                 creates: list[tuple[int, str]] | None = None, containers: str = ""):
        self.networks = NETWORKS if networks is None else networks
        self.existing = existing or []
        self.creates = list(creates or [])
        self.containers = containers
        self.calls: list[list[str]] = []
        self.overrides: list[dict] = []

    def __call__(self, cmd, *args, **kwargs):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        out, code, err = "", 0, ""
        if cmd[:2] == ["docker", "compose"]:
            files = [cmd[i + 1] for i, c in enumerate(cmd) if c == "-f"]
            verb = _verb(cmd, len(files))
            if verb == "config":
                out = json.dumps(config_with(self.networks))
            elif verb in ("up", "run", "create"):
                addressing = [f for f in files if f.endswith(".json") and "addressing" in f]
                self.overrides.append(json.loads(Path(addressing[-1]).read_text())
                                      if addressing else {})
                if self.creates:
                    code, err = self.creates.pop(0)
        elif cmd[:3] == ["docker", "network", "ls"]:
            out = "\n".join(f"id{i}" for i in range(len(self.existing)))
        elif cmd[:3] == ["docker", "network", "inspect"]:
            out = json.dumps(self.existing)
        elif cmd[:3] == ["docker", "ps", "-aq"]:
            out = self.containers
        return subprocess.CompletedProcess(cmd, code, out, err)

    def verbs(self) -> list[str]:
        result = []
        for cmd in self.calls:
            if cmd[:2] == ["docker", "compose"]:
                files = [c for i, c in enumerate(cmd) if i and cmd[i - 1] == "-f"]
                result.append(_verb(cmd, len(files)))
            else:
                result.append(" ".join(cmd[1:3]))
        return result


@pytest.fixture
def fake(monkeypatch):
    def install(**kwargs) -> FakeDocker:
        docker = FakeDocker(**kwargs)
        monkeypatch.setattr(subprocess, "run", docker)
        return docker
    return install


def subnets_of(override: dict) -> dict[str, ipaddress.IPv4Network]:
    return {name: net(spec["ipam"]["config"][0]["subnet"])
            for name, spec in override.get("networks", {}).items()}


def test_up_addresses_every_declared_network_from_the_projects_block(fake):
    docker = fake()
    st = ch.Stack(project(1), env={})
    st.up()
    got = subnets_of(docker.overrides[-1])
    assert sorted(got) == sorted(NETWORKS)
    block = ch.stack_block(project(1))
    assert all(s.subnet_of(block) and s.prefixlen == ch.NETWORK_PREFIX for s in got.values())
    assert len({str(s) for s in got.values()}) == len(got)
    assert st.base_cmd()[-2] == "-f" and "addressing" in st.base_cmd()[-1]
    assert st.base_cmd()[:-2] == ch.Stack(project(1), env={}).base_cmd()[:-2]


def test_config_alone_addresses_nothing(fake):
    docker = fake()
    st = ch.Stack(project(2), env={})
    st.config()
    assert docker.verbs() == ["config"]
    assert not any("addressing" in c for c in st.base_cmd())


def test_run_and_a_bare_compose_up_are_addressed_too(fake):
    docker = fake()
    ch.Stack(project(3), env={}).run("init", ["true"])
    st = ch.Stack(project(4), env={})
    st.compose(*ch.up_args())
    assert len(docker.overrides) == 2 and all(sorted(subnets_of(o)) == sorted(NETWORKS)
                                              for o in docker.overrides)


def test_a_tool_run_on_a_stack_that_was_never_up_is_addressed_too(fake):
    """Task 8.2: `--profile tools run` (bp restore into a fresh install) can be a stack's
    first network-creating command; it carries the override compose's run does, and a stack
    that was up keeps its subnets for every later tool."""
    docker = fake()
    st = ch.Stack(project(16), env={})
    st.tool("archive", "list")
    assert docker.verbs() == ["config", "network ls", "run"]
    got = subnets_of(docker.overrides[-1])
    assert sorted(got) == sorted(NETWORKS)
    assert all(s.subnet_of(ch.stack_block(project(16))) for s in got.values())
    st.tool("restore", env={"BP_RESTORE_FILE": "x.tar.zst"})
    assert subnets_of(docker.overrides[-1]) == got
    st.down()
    assert docker.verbs()[-1] == "down" and project(16) not in ch._ADDRESSING


def test_a_tool_run_retries_a_pool_overlap_as_compose_does(fake):
    docker = fake(creates=[(1, OVERLAP)])
    st = ch.Stack(project(17), env={})
    proc = st.tool("archive", "put", "x.tar.zst", stdin=b"bytes")
    assert proc.returncode == 0
    first, second = (set(subnets_of(o).values()) for o in docker.overrides)
    assert not any(x.overlaps(y) for x in first for y in second)
    assert docker.verbs().count("down") == 1 and docker.verbs()[-1] == "run"


def test_the_verb_is_read_past_every_profile():
    assert ch.compose_verb(ch.upgrade_args()) == "up"
    assert ch.compose_verb(ch.tool_args("archive", ["list"])) == "run"
    assert ch.compose_verb(ch.down_args(tools=True, upgrade=True)) == "down"
    assert ch.compose_verb(["--profile", "upgrade"]) == ""
    assert ch.compose_verb([]) == ""


def test_the_upgrade_command_is_addressed_as_up_is(fake):
    """Task 8.1: `--profile upgrade up -d` can create networks (a stack whose file list changed
    since its last up, as the failed-migration test's does), so it carries the override and
    keeps the subnets of the stack's earlier up."""
    docker = fake()
    st = ch.Stack(project(18), env={})
    st.up()
    got = subnets_of(docker.overrides[-1])
    st.upgrade()
    assert docker.verbs()[-1] == "up"
    assert subnets_of(docker.overrides[-1]) == got
    fresh = ch.Stack(project(19), env={})
    fresh.upgrade()
    assert sorted(subnets_of(docker.overrides[-1])) == sorted(NETWORKS)
    assert all(s.subnet_of(ch.stack_block(project(19)))
               for s in subnets_of(docker.overrides[-1]).values())


def test_concurrent_stacks_get_disjoint_subnets(fake):
    docker = fake()
    stacks = [ch.Stack(project(i), env={}) for i in range(40)]
    for st in stacks:
        st.up()
    seen: list[ipaddress.IPv4Network] = []
    for override in docker.overrides:
        for subnet in subnets_of(override).values():
            assert not any(subnet.overlaps(s) for s in seen), subnet
            seen.append(subnet)
    assert len(seen) == 40 * len(NETWORKS)


def test_two_stacks_whose_projects_hash_to_one_block_do_not_share_it(fake, monkeypatch):
    monkeypatch.setattr(ch, "block_start", lambda name: 17)
    docker = fake()
    ch.Stack(project(5), env={}).up()
    ch.Stack(project(6), env={}).up()
    a, b = (set(subnets_of(o).values()) for o in docker.overrides)
    assert not any(x.overlaps(y) for x in a for y in b)


def test_existing_docker_networks_are_walked_past(fake):
    block = ch.stack_block(project(7))
    docker = fake(existing=[{"Name": "someone-elses", "Labels": {},
                             "IPAM": {"Config": [{"Subnet": str(block)}]}}])
    ch.Stack(project(7), env={}).up()
    assert not any(s.overlaps(block) for s in subnets_of(docker.overrides[-1]).values())


def test_a_tests_own_subnet_wins(fake):
    networks = {**NETWORKS, "egress-fixture": {"name": "P_f", "internal": True,
                                               "ipam": {"config": [{"subnet": "11.0.0.0/24"}]}}}
    docker = fake(networks=networks)
    ch.Stack(project(8), env={}).up()
    assert sorted(subnets_of(docker.overrides[-1])) == sorted(NETWORKS)


def test_a_tests_own_subnet_inside_the_range_is_kept_clear_of(fake):
    own = ch.stack_block(project(9))
    networks = {**NETWORKS, "mine": {"name": "P_m", "ipam": {"config": [{"subnet": str(own)}]}}}
    docker = fake(networks=networks)
    ch.Stack(project(9), env={}).up()
    assert not any(s.overlaps(own) for s in subnets_of(docker.overrides[-1]).values())


def test_a_second_stack_object_of_the_project_reuses_its_networks_subnets(fake):
    first = ch.Stack(project(10), env={})
    docker = fake()
    first.up()
    made = subnets_of(docker.overrides[-1])
    docker.existing = [{"Name": f"{project(10)}_{name}", "IPAM": {"Config": [{"Subnet": str(s)}]},
                        "Labels": {"com.docker.compose.project": project(10),
                                   "com.docker.compose.network": name}}
                       for name, s in made.items()]
    first.forget_address()  # as if another process had made them: only Docker knows
    assert project(10) not in ch._ADDRESSING
    ch.Stack(project(10), env={}).up()
    assert subnets_of(docker.overrides[-1]) == made


def test_pool_overlap_retries_with_the_next_block_after_removing_the_attempts_networks(fake):
    docker = fake(creates=[(1, OVERLAP)])
    st = ch.Stack(project(11), env={})
    st.up()
    first, second = (set(subnets_of(o).values()) for o in docker.overrides)
    assert not any(x.overlaps(y) for x in first for y in second)
    blocks = list(ch.TEST_SUBNET_RANGE.subnets(new_prefix=ch.STACK_BLOCK_PREFIX))
    one = ch.stack_block(project(11))
    nxt = blocks[(blocks.index(one) + 1) % len(blocks)]
    assert all(s.subnet_of(one) for s in first) and all(s.subnet_of(nxt) for s in second)
    downs = [c for c in docker.calls if "down" in c]
    assert len(downs) == 1 and downs[0][-2:] == ["down", "--remove-orphans"]
    assert docker.verbs().index("down") < len(docker.verbs()) - 1


def test_pool_overlap_retry_is_bounded_and_says_what_it_tried(fake):
    docker = fake(creates=[(1, OVERLAP)] * (ch.ADDRESS_ATTEMPTS + 3))
    st = ch.Stack(project(12), env={})
    with pytest.raises(ch.HarnessError) as err:
        st.up()
    assert docker.verbs().count("up") == ch.ADDRESS_ATTEMPTS
    message = str(err.value)
    assert f"{ch.ADDRESS_ATTEMPTS} attempts" in message and "Pool overlaps" in message
    assert str(ch.stack_block(project(12))) in message


def test_no_retry_once_the_project_has_containers(fake):
    docker = fake(creates=[(1, OVERLAP)], containers="abc123\n")
    with pytest.raises(ch.HarnessError, match="containers"):
        ch.Stack(project(13), env={}).up()
    assert "down" not in docker.verbs() and docker.verbs().count("up") == 1


def test_pool_exhaustion_is_not_retried(fake):
    docker = fake(creates=[(1, EXHAUSTED)])
    with pytest.raises(ch.HarnessError, match="fully subnetted"):
        ch.Stack(project(14), env={}).up()
    assert docker.verbs().count("up") == 1 and "down" not in docker.verbs()


def test_down_releases_the_block_and_removes_the_override(fake):
    fake()
    st = ch.Stack(project(15), env={})
    st.up()
    path = Path(st.base_cmd()[-1])
    assert path.is_file() and project(15) in ch._ADDRESSING
    st.down()
    assert not path.exists() and project(15) not in ch._ADDRESSING
    assert not any("addressing" in c for c in st.base_cmd())


def test_a_measurement_stack_keeps_dockers_own_addressing(fake):
    """build/measure.py's MeasureStack shares up and compose: a bp-measure- project measures
    a stack as a user runs it, so the harness adds no subnet to it."""
    sys.path.insert(0, str(REPO_ROOT / "build"))
    import measure as mz
    docker = fake()
    st = mz.MeasureStack("bp-measure-0123456789ab", "measure-0123456789ab", env={})
    st.up()
    assert docker.verbs() == ["up"] and docker.overrides == [{}]
    assert not any("addressing" in c for c in st.base_cmd())


# --- a stack that runs emulated (release.sh's smoke test on the other architecture) ---------


def test_an_emulated_stack_gets_longer_health_limits_and_keeps_every_check():
    config = {"services": {"a": {"healthcheck": {"test": ["CMD", "true"], "timeout": "5s"}},
                           "off": {"healthcheck": {"disable": True}},
                           "none": {}}}
    assert ch.emulation_override(config) == {
        "services": {"a": {"healthcheck": {"timeout": "30s", "start_period": "300s"}}}}


@pytest.mark.parametrize("platform", [None, "linux/arm64"])
def test_only_an_emulated_stack_gets_them(monkeypatch, platform):
    env = {"PATH": "/usr/bin"} | ({"DOCKER_DEFAULT_PLATFORM": platform} if platform else {})
    stack = ch.Stack(project(7), env=env)
    config = {"networks": {"edge": {}},
              "services": {"a": {"healthcheck": {"test": ["CMD", "true"]}}}}
    monkeypatch.setattr(stack, "_declared_config", lambda: config)
    monkeypatch.setattr(stack, "_docker_networks", lambda: ([], {}))
    written = json.loads(stack.address().read_text())
    assert ("services" in written) is bool(platform)
    assert "edge" in written["networks"]
    assert stack.patience(90) == (360 if platform else 90)
