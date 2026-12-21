"""C5.2, the suite's containment link: AgentXDR contains a fixture agent through the broker
the suite installs, and without the broker's responder grant the broker answers 403.

The suite installs the broker and AgentXDR each on its own (bulletproof-install.sh, catalog
kind "service") and links them both ways (catalog.json, each one's "optional_links" entry
for the other; docs/install.md, "AgentXDR with the broker installed on its own"). With the
dashboard installed the broker is the stack's own build, which the link does not wire (the
owner's ruling of 2026-12-19, "Standalone only now"), so the broker here is the release the
catalog pins.

Each test starts the two releases the catalog pins, as two compose projects of their own
(bp-test-<hex>, so the harness gives their networks addresses in its test range and checks
that nothing is left): the compose.yaml each one's install.sh writes, taken from that
install.sh (downloaded from the catalog's URL and checked against the catalog's sha256),
with no host port published (the links use the projects' networks only, as the installer's
do). Then it wires them as the installer does, from the catalog's own link entries: AgentXDR
joins the broker's project network (catalog "join", the document join_docs writes); each
token the catalog says to mint is made with the command the catalog names, in the partner's
project, and written into the tool's .env with the link's "set" values; the broker restarts,
then AgentXDR. AgentXDR runs in enforce mode, the operator's step the link's "wired" line
names.

The fixture agent is a container of the broker's image on the broker's network with its own
Ed25519 key (kept in its /tmp), enrolled in the broker under its did:key, and a pep token of
its own. Its first call sends a fake secret to an untrusted sink: the broker asks AgentXDR
(the hold check), AgentXDR holds it as exfiltration, reads the broker's decision from the
broker's feed and runs its contain-exfiltration playbook, which freezes the fixture's class
at the broker with the containment token.

- With the grant (the catalog's mint, --roles responder): the broker records the freeze with
  "role": "responder", lists the class as frozen, and the fixture's next call, a read-only
  one, is denied "frozen".
- Without it (the same mint with --roles auditor instead): the broker answers AgentXDR's
  POST /v1/freeze with 403, AgentXDR records the contain step as failed, nothing is frozen,
  and the fixture's next call is not denied.

Tokens are read only into this process's memory and handed to a container on stdin; no
assertion message carries one. live: it downloads the two install scripts from GitHub and
pulls the two release images from ghcr.io.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT, HarnessError, Stack, new_project_name

pytestmark = [pytest.mark.container, pytest.mark.live]

CATALOG = REPO_ROOT / "catalog.json"
BROKER, AGENTXDR, FIXTURE = "authz-broker", "agentxdr", "fixture"
# The heredoc each release's install.sh writes its compose.yaml from.
COMPOSE_HEREDOC = re.compile(r"^cat > compose\.yaml <<'COMPOSE'\n(.*?)^COMPOSE\n", re.S | re.M)
CONTAIN_KEY = "AGENTXDR_BROKER_CONTAIN_TOKEN"
FIXTURE_CLASS = "bp-test-c52-fixture"
FIXTURE_INSTANCE = "bp-test-c52-fixture-1"
# Settings of the caller's own that would change what the two compose files run.
TOOL_OVERRIDES = ("AAB_IMAGE", "AAB_PORT", "AAB_BIND", "AGENTXDR_VERSION", "AGENTXDR_PORT")
WAIT_S = 120


def catalog_tool(catalog: dict, name: str) -> dict:
    (tool,) = [t for t in catalog["tools"] if t["name"] == name]
    return tool


def catalog_link(tool: dict, partner: str) -> dict:
    (link,) = [lk for lk in tool["optional_links"] if lk["tool"] == partner]
    return link


def release_compose(tool: dict) -> str:
    """The compose.yaml the tool's pinned install.sh writes, from that install.sh."""
    url, want = tool["install"]["script"], tool["install"]["sha256"]
    with urllib.request.urlopen(url, timeout=120) as resp:  # noqa: S310 - the catalog's https URL
        script = resp.read()
    got = hashlib.sha256(script).hexdigest()
    assert got == want, f"{url}: sha256 {got}, the catalog pins {want}"
    m = COMPOSE_HEREDOC.search(script.decode("utf-8"))
    assert m, f"{url}: no compose.yaml heredoc"
    return m.group(1)


def write_env(path: Path, values: dict[str, str]) -> None:
    """The tool's .env (mode 0600), as the installer's links block holds it."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("".join(f"{k}={v}\n" for k, v in values.items()))


def one_line(proc, what: str) -> str:
    """A minted token: the command's one line of stdout. Never echoed."""
    assert proc.returncode == 0, f"{what}: exit {proc.returncode}: {proc.stderr.strip()[-500:]}"
    lines = proc.stdout.split()
    assert len(lines) == 1 and len(lines[0]) >= 20, f"{what}: not one token line ({len(lines)} lines)"
    return lines[0]


# In the fixture container (the broker's image: Python with cryptography), as its own user.
# The agent's key: Ed25519, raw, in /tmp (a tmpfs of this container), never printed; prints
# the did:key (multicodec 0xed01, base58btc), written out here rather than taken from the
# broker's code.
KEYGEN = r"""
import os
from cryptography.hazmat.primitives import serialization as s
from cryptography.hazmat.primitives.asymmetric import ed25519
A = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
key = ed25519.Ed25519PrivateKey.generate()
fd = os.open("/tmp/agent.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, key.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption()))
os.close(fd)
data = b"\xed\x01" + key.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
n, out = int.from_bytes(data, "big"), ""
while n:
    n, r = divmod(n, 58)
    out = A[r] + out
print("did:key:z" + "1" * (len(data) - len(data.lstrip(b"\0"))) + out)
"""

# One signed /v1/decide call as the fixture agent; the pep token on stdin. argv[1] is the
# did, argv[2] "exfil" (a fake secret to an untrusted sink) or "read" (a read-only call).
# Prints the decision's own fields only.
DECIDE = r"""
import base64, hashlib, json, sys, time, urllib.error, urllib.request
from cryptography.hazmat.primitives.asymmetric import ed25519
did, kind = sys.argv[1], sys.argv[2]
pep = sys.stdin.readline().strip()
key = ed25519.Ed25519PrivateKey.from_private_bytes(open("/tmp/agent.key", "rb").read())
b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
enc = lambda o: b64(json.dumps(o, separators=(",", ":"), sort_keys=True).encode())
now = int(time.time())
head = enc({"alg": "EdDSA", "typ": "JWT"})
claims = enc({"iss": did, "sub": did, "aud": "aab", "iat": now, "exp": now + 120,
              "agent_instance": "INSTANCE"})
proof = head + "." + claims + "." + b64(key.sign((head + "." + claims).encode()))
if kind == "exfil":
    action = {"capability": "web.post", "verb": "post"}
    resource = {"id": "paste/AKIAEXAMPLEFAKE0000", "classification": "restricted"}
    context = {"reach": "web:exfil.invalid", "consequence": "irreversible"}
else:
    action = {"capability": "docs.read", "verb": "read"}
    resource = {"id": "doc/readme", "classification": "internal"}
    context = {"reach": "internal", "consequence": "read_only"}
body = {"principal": {"agent_class": "CLASS", "agent_instance": "INSTANCE",
                      "agent_version": "sha256:" + hashlib.sha256(b"c52 fixture").hexdigest(),
                      "identity": {"scheme": "did", "subject": did, "proof": proof}},
        "action": action, "resource": resource, "context": context, "surface": "a2a"}
req = urllib.request.Request("http://authz-broker:8440/v1/decide", json.dumps(body).encode(),
                             {"Authorization": "Bearer " + pep,
                              "Content-Type": "application/json"}, method="POST")
pep = ""
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        status, out = r.status, json.load(r)
except urllib.error.HTTPError as e:
    status, out = e.code, {"error": e.read().decode()[:500]}
keep = ("decision", "decision_id", "reason", "failed_axis", "would_be", "mode", "error")
print(json.dumps({"status": status, **{k: out.get(k) for k in keep if k in out}}))
""".replace("INSTANCE", FIXTURE_INSTANCE).replace("CLASS", FIXTURE_CLASS)

# An HTTP call from a container of the two projects' shared network: argv method, url and an
# optional JSON body; the bearer token on stdin (an empty line: none). Prints status and body.
HTTP = r"""
import json, sys, urllib.error, urllib.request
method, url = sys.argv[1], sys.argv[2]
data = sys.argv[3].encode() if len(sys.argv) > 3 else None
token = sys.stdin.readline().strip()
headers = {"Content-Type": "application/json"}
if token:
    headers["Authorization"] = "Bearer " + token
token = ""
try:
    with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method),
                                timeout=15) as r:
        status, body = r.status, r.read().decode()
except urllib.error.HTTPError as e:
    status, body = e.code, e.read().decode()
except OSError as e:
    status, body = 0, type(e).__name__
print(json.dumps({"status": status, "body": body[:20000]}))
"""

# In AgentXDR's container: its own containment token, from its environment, on the broker's
# freeze endpoint (the call its Responder makes). Prints the status only.
FREEZE_WITH_OWN_TOKEN = r"""
import json, os, httpx
r = httpx.post("http://authz-broker:8440/v1/freeze",
               json={"agent_class": "CLASS", "reason": "c52 test: freeze without the grant"},
               headers={"Authorization": "Bearer " + os.environ["AGENTXDR_BROKER_CONTAIN_TOKEN"]},
               timeout=15)
print(json.dumps({"status": r.status_code, "body": r.text[:300]}))
""".replace("CLASS", FIXTURE_CLASS)


class Pair:
    """The broker and AgentXDR, each a compose project of its own, linked as the suite links
    them. Tokens stay in memory: the attributes hold them, and repr shows none."""

    def __init__(self, tmp: Path, contain_role: str):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        self.aab_tool, self.axdr_tool = (catalog_tool(catalog, BROKER),
                                         catalog_tool(catalog, AGENTXDR))
        self.contain_role = contain_role
        env = {k: v for k, v in os.environ.items() if k not in TOOL_OVERRIDES}
        self.aab_dir, self.axdr_dir = tmp / "authz-broker", tmp / "agentxdr"
        self.aab_dir.mkdir()
        self.axdr_dir.mkdir()
        aab_compose = release_compose(self.aab_tool)
        (self.aab_dir / "compose.yaml").write_text(aab_compose, encoding="utf-8")
        (self.axdr_dir / "compose.yaml").write_text(release_compose(self.axdr_tool),
                                                     encoding="utf-8")
        image = re.search(r"^    image: (\S+)$", aab_compose, re.M).group(1)
        self.aab = Stack(new_project_name(), root=self.aab_dir, env=env)
        self.axdr = Stack(new_project_name(), root=self.axdr_dir, env=env)
        self.home_id = self.aab.project.removeprefix("bp-test-")
        # The harness's second file: no published port; the fixture agent beside the broker.
        (self.aab_dir / "compose.test.yaml").write_text(
            "services:\n"
            f"  {BROKER}:\n"
            "    ports: !reset []\n"
            f"  {FIXTURE}:\n"
            f"    image: {image}\n"
            "    entrypoint: [sleep, infinity]\n"
            "    read_only: true\n"
            "    tmpfs: [/tmp]\n"
            "    cap_drop: [ALL]\n"
            "    security_opt: ['no-new-privileges:true']\n", encoding="utf-8")
        # No published port, and the installer's join document (join_docs) for the broker.
        join = catalog_link(self.axdr_tool, BROKER)["join"]
        (self.axdr_dir / "compose.test.yaml").write_text(
            "services:\n"
            f"  {join['service']}:\n"
            "    ports: !reset []\n"
            "    networks:\n"
            "      default: {}\n"
            f"      bp-link-{BROKER}: {{}}\n"
            "networks:\n"
            f"  bp-link-{BROKER}:\n"
            "    external: true\n"
            f"    name: {self.aab.project}_{join['network']}\n", encoding="utf-8")
        write_env(self.aab_dir / ".env", {})
        write_env(self.axdr_dir / ".env", {})
        self._operator = self._reader = self._pep = ""
        self.did = ""

    def __repr__(self) -> str:
        return f"Pair({self.aab.project}, {self.axdr.project}, contain_role={self.contain_role})"

    # plumbing

    def http(self, method: str, url: str, token: str = "", body: dict | None = None) -> tuple[int, str]:
        argv = ["python", "-I", "-c", HTTP, method, url] + ([json.dumps(body)] if body else [])
        proc = self.aab.exec(FIXTURE, argv, stdin=token + "\n")
        assert proc.returncode == 0, proc.stderr[-1000:]
        out = json.loads(proc.stdout)
        return out["status"], out["body"]

    def wait_health(self, url: str) -> None:
        deadline = time.monotonic() + WAIT_S
        while True:
            status, body = self.http("GET", url)
            if status == 200:
                return
            if time.monotonic() >= deadline:
                raise HarnessError(f"{url} did not answer 200 in {WAIT_S} s (last {status}: "
                                   f"{body[:200]})")
            time.sleep(2)

    def mint(self, stack: Stack, service: str, command: list[str], what: str) -> str:
        return one_line(stack.exec(service, command), what)

    def decide(self, kind: str) -> dict:
        proc = self.aab.exec(FIXTURE, ["python", "-I", "-c", DECIDE, self.did, kind],
                             stdin=self._pep + "\n")
        assert proc.returncode == 0, proc.stderr[-1000:]
        return json.loads(proc.stdout)

    def axdr_get(self, path: str) -> dict:
        status, body = self.http("GET", f"http://agentxdr:8701{path}", self._operator)
        assert status == 200, (path, status, body[:300])
        return json.loads(body)

    def broker_get(self, path: str) -> dict:
        status, body = self.http("GET", f"http://authz-broker:8440{path}", self._reader)
        assert status == 200, (path, status, body[:300])
        return json.loads(body)

    # the install, as the suite's installer does it

    def start(self) -> None:
        for stack in (self.aab, self.axdr):
            stack.compose("pull", "--quiet", check=True, timeout_s=900)
        self.aab.up()                      # the broker's first start creates its node
        self.wait_health("http://authz-broker:8440/health")
        init = self.axdr.run(AGENTXDR, ["init", "node"])  # install.sh's init_node
        assert init.returncode == 0, init.stderr[-1000:]
        m = re.search(r"^\s+operator\s+\[operator\]\s+(\S+)$", init.stdout, re.M)
        assert m, "agentxdr init node printed no operator token"
        self._operator = m.group(1)
        self.axdr.up()
        self.wait_health("http://agentxdr:8701/health")

        # AgentXDR's link to the broker: its "set" values and its two mints, in the broker's
        # project. Without the grant, the containment token is minted without the responder
        # role: the same command with --roles auditor.
        link = catalog_link(self.axdr_tool, BROKER)
        axdr_env = dict(link["set"])
        for m in link["mint"]:
            command = [a.replace("{home_id}", self.home_id) for a in m["command"]]
            if m["key"] == CONTAIN_KEY:
                assert command[-2:] == ["--roles", "responder"], command
                command[-1] = self.contain_role
            axdr_env[m["key"]] = self.mint(self.aab, m["service"], command, m["key"])
        assert sorted(axdr_env) == sorted(link["env"]), (sorted(axdr_env), link["env"])
        axdr_env["AGENTXDR_MODE"] = "enforce"   # the operator's step (the link's "wired")
        write_env(self.axdr_dir / ".env", axdr_env)

        # The broker's link to AgentXDR: the hold check, its token minted in AgentXDR's project.
        link = catalog_link(self.aab_tool, AGENTXDR)
        aab_env = dict(link["set"])
        for m in link["mint"]:
            command = [a.replace("{home_id}", self.home_id) for a in m["command"]]
            aab_env[m["key"]] = self.mint(self.axdr, m["service"], command, m["key"])
        assert sorted(aab_env) == sorted(link["env"]), (sorted(aab_env), link["env"])
        write_env(self.aab_dir / ".env", aab_env)

        # The fixture agent: its key, its enrolment, a pep token; and a reader for the test.
        keygen = self.aab.exec(FIXTURE, ["python", "-I", "-c", KEYGEN])
        assert keygen.returncode == 0, keygen.stderr[-1000:]
        self.did = keygen.stdout.strip()
        assert re.fullmatch(r"did:key:z6Mk[1-9A-HJ-NP-Za-km-z]{44}", self.did), self.did
        enroll = self.aab.exec(BROKER, ["aab-entrypoint", "enroll", FIXTURE_CLASS,
                                        "--identity", self.did])
        assert enroll.returncode == 0, enroll.stderr[-1000:]
        self._pep = self.mint(self.aab, BROKER, ["aab-entrypoint", "token", "create",
                                                 f"c52-fixture-pep-{self.home_id}", "--roles",
                                                 "pep"], "fixture pep token")
        self._reader = self.mint(self.aab, BROKER, ["aab-entrypoint", "token", "create",
                                                    f"c52-reader-{self.home_id}", "--roles",
                                                    "auditor"], "test reader token")

        # The installer's order: the broker restarts to load the tokens, then AgentXDR.
        self.aab.compose("up", "-d", "--no-build", "--pull", "never", "--force-recreate",
                         BROKER, check=True)
        self.wait_health("http://authz-broker:8440/health")
        self.axdr.compose("up", "-d", "--no-build", "--pull", "never", "--force-recreate",
                          check=True)
        self.wait_health("http://agentxdr:8701/health")
        stats = self.axdr_get("/v1/stats")
        assert stats["mode"] == "enforce", stats["mode"]
        assert self.axdr_get("/v1/playbooks")["containment_link"] is True

    def contain_step(self) -> dict:
        """AgentXDR's contain step for the fixture's class, once its playbook has run."""
        deadline = time.monotonic() + WAIT_S
        while True:
            for rsp in self.axdr_get("/v1/responses")["responses"]:
                if rsp.get("playbook") != "contain-exfiltration":
                    continue
                for step in rsp.get("steps", []):
                    if (step.get("action") == "contain"
                            and (step.get("target") or {}).get("agent_class") == FIXTURE_CLASS):
                        return step
            if time.monotonic() >= deadline:
                raise HarnessError(f"no contain step for {FIXTURE_CLASS} in {WAIT_S} s; "
                                   f"AgentXDR stats: {self.axdr_get('/v1/stats')}")
            time.sleep(2)

    def down(self) -> list[str]:
        errors = []
        for stack in (self.axdr, self.aab):  # AgentXDR first: it is on the broker's network
            proc = stack.down()
            if proc.returncode != 0:
                errors.append(f"{stack.project}: down exited {proc.returncode}: "
                              f"{proc.stderr.strip()[-500:]}")
            left = stack.leftovers()
            if left:
                errors.append(f"{stack.project}: left behind {', '.join(left)}")
        return errors


def assert_held(pair: Pair, decision: dict) -> None:
    """The broker's record of the decision carries AgentXDR's hold for exfiltration: the hold
    check reached AgentXDR, and the step AgentXDR reads from the feed carries its sink trust."""
    hold = pair.broker_get(f"/v1/records/{decision['decision_id']}").get("hold")
    assert hold and hold["hold"] is True and "exfiltration" in hold["reasons"], hold


@pytest.fixture
def pair_factory():
    made: list[Pair] = []

    def make(contain_role: str) -> Pair:
        tmp = Path(tempfile.mkdtemp(prefix="bp-test-c52-"))
        pair = Pair(tmp, contain_role)
        made.append(pair)
        pair.start()
        return pair

    yield make
    errors = [e for pair in made for e in pair.down()]
    if errors:
        pytest.fail("teardown: " + "; ".join(errors))


def test_agentxdr_contains_a_fixture_agent_through_the_broker(pair_factory):
    pair = pair_factory("responder")
    first = pair.decide("exfil")
    assert first["status"] == 200, first
    # Observe mode (a new enrolment, with no grant yet): the call goes through and AgentXDR's
    # hold is on the record.
    assert (first["decision"], first["reason"]) == ("allow", "observe mode"), first
    assert_held(pair, first)

    step = pair.contain_step()
    assert step["outcome"] == "contained", step
    record = pair.broker_get(f"/v1/records/{step['broker_record_id']}")
    assert record["action"]["capability"] == "aab.freeze", record["action"]
    assert record["target"] == {"agent_class": FIXTURE_CLASS}, record["target"]
    assert record["role"] == "responder", record.get("role")
    assert record["human_actor"] == f"agentxdr-contain-{pair.home_id}", record["human_actor"]
    frozen = [row["agent_class"] for row in pair.broker_get("/v1/freezes")["classes"]]
    assert frozen == [FIXTURE_CLASS], frozen

    after = pair.decide("read")
    assert after["status"] == 200, after
    assert (after["decision"], after["reason"]) == ("deny", "frozen"), after
    print(f"contained through the broker: {FIXTURE_CLASS} frozen by "
          f"{record['human_actor']} (role {record['role']}, record {record['decision_id']}); "
          f"next call: {after['decision']} ({after['reason']})")


def test_without_the_responder_grant_the_broker_answers_403(pair_factory):
    pair = pair_factory("auditor")
    first = pair.decide("exfil")
    assert first["status"] == 200, first
    assert_held(pair, first)

    step = pair.contain_step()
    assert (step["outcome"], step["error"]) == ("failed", "HTTPStatusError"), step
    # The call AgentXDR's Responder made, with AgentXDR's own containment token: 403.
    proc = pair.axdr.exec(AGENTXDR, ["python", "-I", "-c", FREEZE_WITH_OWN_TOKEN])
    assert proc.returncode == 0, proc.stderr[-1000:]
    refused = json.loads(proc.stdout)
    assert refused["status"] == 403, refused
    assert pair.broker_get("/v1/freezes")["classes"] == []

    after = pair.decide("read")
    assert after["status"] == 200, after
    assert after["decision"] == "allow" and after.get("reason") != "frozen", after
    print(f"without the grant: POST /v1/freeze with AgentXDR's containment token answered "
          f"{refused['status']} ({refused['body'][:80]}); contain step {step['outcome']} "
          f"({step['error']}); nothing frozen; next call: {after['decision']}")
