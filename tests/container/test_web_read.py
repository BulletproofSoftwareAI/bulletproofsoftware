"""G6: page reads through a2a-gateway's route, the authz broker's web adapter and
markdown-for-agents.

a2a-gateway v1.4.1's POST /api/v1/web/read hands a URL to the broker's web adapter
(aab.pep.web, bulletproof-authz-broker v0.5.0): the broker decides web.read:get for the
calling agent with reach web:<host>; the adapter refuses a non-public address, fetches the
page through markdown-for-agents (GET /md), refuses a page the converter blocked and any
answer that is not inside one intact, nonced <untrusted-web-content> envelope, and only then
hands the page back: the envelope alone (since 1.4.1 the converter's frontmatter, the page's
own title and description, is dropped). Since 1.4.1 the route also refuses a URL with
credentials before the broker is asked, and tells the broker the URL with its query as
?[redacted]. markdown-for-agents v1.2.1 runs from its own release
image, pinned by digest, on the internal network web, which only it and a2a-gateway join;
a2a-gateway-serve sets AAB_WEB_CONVERTER_URL to it (the starter policy's web.converter_url).

The done check (Marc's, binding): an unframed page is refused; a framed page from a granted
host is read; and a page from a host the agent is not granted is refused. The page host is a
fixture on a public-unicast network (compose.web-fixtures.yaml), so the converter's SSRF
guard and the adapter's address check stay as shipped. Each test enrolls its own agent class
in the live policy (never the shipped starter policy), bound to a did:key made for the test,
whose seed goes over stdin, never an argv, and is never printed. The API key is read into
this process's memory only and handed to the calling container over stdin.

The route is called from front, which a2a-gateway's relay admits (BP_GATEWAY_ALLOW), with
the stack's API key and the agent's X-AAB-Principal; Caddy routes nothing to it. The unframed
case needs a converter that does not frame (the real one always does with the envelope on),
so it runs the gateway's own route code in a process of its own in a2a-gateway's container,
pointed at a stub converter, and the same process pointed at the real converter is its
positive control: the converter is the only difference.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import subprocess
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT

pytestmark = pytest.mark.container

FIXTURES = REPO_ROOT / "compose.web-fixtures.yaml"
SECRET = "/opt/bp/lib/secret"
ADMIN = "/opt/bp/libexec/authz-broker-admin"
GATEWAY_PY = "/opt/bp/a2a-gateway/venv/bin/python3"
BROKER_PY = "/opt/bp/authz-broker/venv/bin/python3"
MFA_PY = "/opt/venv/bin/python"
GRANTED = "pages.web-fixture.test"
UNGRANTED = "other.web-fixture.test"
PAGE = f"http://{GRANTED}/article"
OTHER_PAGE = f"http://{UNGRANTED}/article"
STUB_CONVERTER = "http://stub-converter.web-fixture.test:8090"
REAL_CONVERTER = "http://markdown-for-agents:8090"
TITLE = "Field notes on reading a page"
# The fixture page's own <title> and meta description (compose.web-fixtures.yaml): the
# converter puts them in its frontmatter, outside the envelope; a2a-gateway 1.4.1 drops that
# frontmatter, so neither reaches the agent.
PAGE_TITLE = "Fixture page title, as the page itself claims it"
PAGE_DESCRIPTION = ("A plain description of the fixture article, written long on purpose so that "
                    "the converter has to cut it short before it reaches the agent that reads it.")
OPEN = re.compile(r'<untrusted-web-content id="([0-9a-f]{16})">\n')
# The converter cuts page-claimed frontmatter values to this many characters and an ellipsis.
FRONTMATTER_LIMIT = 120
HEALTHY = "markdown-for-agents: ok: envelope on, no trusted host"

# In a2a-gateway's container, with the broker's own code (aab, in the gateway's venv since
# v1.4.0): the principal of a test agent, its proof signed with a key made from the seed on
# stdin (proof-of-possession claims as aab/identity.py checks them: iss = sub = the did:key,
# aud the starter policy's identity.audience, integer iat and exp at most 300 s apart, the
# principal's agent_instance). Prints the did:key and the header value, never the seed.
PRINCIPAL = r"""
import base64, hashlib, json, sys, time
from cryptography.hazmat.primitives.asymmetric import ed25519
from aab.crypto import SigningKey, jws_sign_eddsa
spec = json.loads(sys.stdin.read())
key = SigningKey(ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(spec.pop("seed"))))
now = int(time.time())
proof = jws_sign_eddsa(key, {"iss": key.did, "sub": key.did, "aud": "aab", "iat": now,
                             "exp": now + 240, "agent_instance": spec["instance"]})
principal = {"agent_class": spec["agent_class"],
             "agent_version": "sha256:" + hashlib.sha256(b"bp-test-web-reader").hexdigest(),
             "agent_instance": spec["instance"],
             "identity": {"scheme": "did", "subject": key.did, "proof": proof}}
header = base64.urlsafe_b64encode(json.dumps(principal).encode()).decode()
print(json.dumps({"did": key.did, "header": header}))
"""

# In the broker's container, as its own user (the owner of the live policy): enroll the test
# class, enforcing, bound to its did:key, granted web.read:get on the granted host only. The
# owner's way is `aab enroll` and `aab propose --apply`; a test writes the same shape directly.
GRANT = r"""
import json, sys, yaml
spec = json.loads(sys.stdin.read())
path = "/data/authz-broker/policy.yaml"
with open(path, encoding="utf-8") as fh:
    doc = yaml.safe_load(fh)
doc.setdefault("agents", {})
doc["agents"] = doc["agents"] or {}
doc["agents"][spec["agent_class"]] = {
    "mode": "enforce", "identities": [spec["did"]],
    "description": "bp-test page reader (tests/container/test_web_read.py)",
    "grant": {"capabilities": {"web.read": ["get"]}, "ceiling": "public",
              "reach": ["web:" + spec["host"]]}}
with open(path, "w", encoding="utf-8") as fh:
    yaml.safe_dump(doc, fh, sort_keys=False)
print(json.dumps({"web": doc.get("web"), "classes": sorted(doc["agents"])}))
"""

# In front's container (a2a-gateway's relay admits it): POST the route through the relay,
# with the key and the principal from stdin. Prints the status and the gateway's JSON.
FRONT_READ = r"""
import http.client, json, sys
spec = json.loads(sys.stdin.read())
c = http.client.HTTPConnection("a2a-gateway", 8180, timeout=90)
c.request("POST", "/api/v1/web/read", body=json.dumps({"url": spec["url"], "caller_id": "bp-test"}),
          headers={"Content-Type": "application/json", "X-API-Key": spec.pop("key"),
                   "X-AAB-Principal": spec.pop("principal")})
r = c.getresponse()
print(json.dumps({"status": r.status, "body": json.loads(r.read() or b"null")}))
"""

# In a2a-gateway's container: the gateway's own route (src/web_read.py through src.main.app),
# in a process of its own, with the settings a2a-gateway-serve sets (broker, node id, pep
# token, the API key) and the converter named on stdin. Secrets go through the secret helper
# into this process only. Prints the status and the route's JSON.
IN_PROCESS_READ = r"""
import json, os, subprocess, sys
spec = json.loads(sys.stdin.read())
def secret(name):
    return subprocess.run(["/opt/bp/lib/secret", "a2a-gateway", name], capture_output=True,
                          text=True, check=True).stdout.strip()
os.environ.update(AAB_URL="http://authz-broker:8180", AAB_REQUIRED="1",
                  AAB_PEP_TOKEN=secret("authz-broker-pep-token"),
                  AAB_NODE_ID=open("/aab/node-id").read().strip(), API_KEYS=secret("api-key"),
                  AAB_WEB_CONVERTER_URL=spec["converter"],
                  A2A_REGISTRY_PATH="/opt/bp/a2a-gateway/registry/capabilities.yaml")
sys.path.insert(0, "/opt/bp/a2a-gateway")
from starlette.testclient import TestClient
from src.main import app
client = TestClient(app)
r = client.post("/api/v1/web/read", json={"url": spec["url"], "caller_id": "bp-test"},
                headers={"X-API-Key": os.environ["API_KEYS"], "X-AAB-Principal": spec["principal"]})
print(json.dumps({"status": r.status_code, "body": r.json()}))
"""

# In the broker's container, as its user: how many files under the broker's data directory
# (policy, ledger, keys) hold any of the strings on stdin. Prints only the count.
FIND_IN_BROKER_DATA = r"""
import os, sys
needles = [n.encode() for n in sys.stdin.read().split()]
hits = files_read = 0
def fail(err):
    raise err
for root, _, files in os.walk("/data/authz-broker", onerror=fail):
    for name in files:
        with open(os.path.join(root, name), "rb") as fh:
            data = fh.read()
        files_read += 1
        hits += any(n in data for n in needles)
assert files_read, "no file under /data/authz-broker"
print(hits)
"""

# In the broker's container: the ledger, read only. Prints how many decisions it holds for
# the agent class and the observations that name the decision id (their bodies).
LEDGER = r"""
import json, sqlite3, sys
q = json.loads(sys.stdin.read())
db = sqlite3.connect("file:/data/authz-broker/ledger.db?mode=ro", uri=True)
decisions = db.execute("SELECT count(*) FROM records WHERE kind = 'decision' AND agent_class = ?",
                       (q["agent_class"],)).fetchone()[0]
observations = [json.loads(b) for (b,) in db.execute("SELECT body FROM records WHERE kind = 'observation'")]
observations = [o for o in observations if (o.get("target") or {}).get("decision_id") == q["decision_id"]]
print(json.dumps({"decisions": decisions, "observations": observations}))
"""

# In the broker's container: one ledger record by its id (GET /v1/records/<id>, the auditor
# and operator read), with the operator token from the secret helper into this process only.
# Prints the status and the record.
RECORD = r"""
import http.client, json, subprocess, sys
token = subprocess.run(["/opt/bp/lib/secret", "authz-broker", "operator-token"],
                       capture_output=True, text=True, check=True).stdout.strip()
c = http.client.HTTPConnection("127.0.0.1", 8440, timeout=10)
c.request("GET", "/v1/records/" + sys.stdin.read().strip(),
          headers={"Authorization": "Bearer " + token})
r = c.getresponse()
print(json.dumps({"status": r.status, "body": json.loads(r.read() or b"null")}))
"""

HEALTH_PROBE = r"""
import http.client, json
c = http.client.HTTPConnection("127.0.0.1", 8090, timeout=10)
c.request("GET", "/health")
r = c.getresponse()
print(json.dumps({"status": r.status, "body": json.loads(r.read())}))
"""

# Who reaches the converter, and what the converter reaches: run with a python in the
# container named; prints the outcome of each connection, never data.
CONNECT = r"""
import json, socket, sys
out = {}
for target in sys.argv[1:]:
    host, port = target.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=5).close()
        out[target] = "connected"
    except OSError as exc:
        out[target] = exc.__class__.__name__
print(json.dumps(out))
"""


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def api_key(stack) -> str:
    proc = stack.run("init", ["a2a-gateway", "api-key"], entrypoint=SECRET)
    assert proc.returncode == 0, "secret a2a-gateway api-key failed (stderr withheld)"
    value = proc.stdout.strip()
    assert len(value) >= 43, "the a2a-gateway api-key secret is shorter than 43 characters"
    return value


def last_json(proc: subprocess.CompletedProcess) -> dict:
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


class Agent:
    """One test agent: a did:key made from a seed of this test, its class and instance. The
    seed stays in this object and goes to the gateway's container over stdin only."""

    def __init__(self, name: str):
        self._seed = secrets.token_bytes(32).hex()
        self.agent_class = f"bp-test-{name}-{secrets.token_hex(4)}"
        self.instance = f"{self.agent_class}-1"
        self.did = ""

    def __repr__(self) -> str:
        return f"Agent({self.agent_class}, {self.did})"

    def principal(self, stack) -> str:
        """A fresh X-AAB-Principal (its proof lives 240 s)."""
        out = last_json(stack.exec("a2a-gateway", [GATEWAY_PY, "-I", "-c", PRINCIPAL], stdin=json.dumps(
            {"seed": self._seed, "agent_class": self.agent_class, "instance": self.instance})))
        assert out["did"].startswith("did:key:z") and (not self.did or out["did"] == self.did), out
        self.did = out["did"]
        assert self._seed not in out["header"]
        return out["header"]


def grant(stack, agent: Agent, host: str) -> None:
    """Enroll ``agent`` in the live policy with web.read:get on ``host`` alone, then have the
    running broker reload it (aab reload, as the owner does)."""
    agent.principal(stack)  # learns the did:key
    out = last_json(stack.exec("authz-broker", [BROKER_PY, "-I", "-c", GRANT], stdin=json.dumps(
        {"agent_class": agent.agent_class, "did": agent.did, "host": host})))
    # The starter policy's web section came with the volume's first start.
    assert out["web"] == {"converter_url": REAL_CONVERTER}, out
    assert agent.agent_class in out["classes"], out
    reload = stack.exec("authz-broker", [ADMIN, "reload"])
    assert reload.returncode == 0, (reload.stdout[-1000:], reload.stderr[-1000:])


def assert_recorded(stack, agent: Agent, decision_id: str, decision: str, url: str,
                    resource: str | None = None) -> None:
    """The broker's ledger holds ``decision_id`` as the decision the route acted on: ``decision``
    on web.read:get of ``url`` (recorded as ``resource``, the URL itself when it has no query),
    reach web:<its host>, for this agent's class and verified did:key, under the class's
    enforce mode."""
    got = last_json(stack.exec("authz-broker", [BROKER_PY, "-I", "-c", RECORD], stdin=decision_id))
    assert got["status"] == 200, got
    rec = got["body"]
    host = url.split("/")[2]
    assert (rec["kind"], rec["decision_id"], rec["decision"], rec["mode"]) == \
        ("decision", decision_id, decision, "enforce"), rec
    assert rec["action"] == {"capability": "web.read", "verb": "get"}, rec
    assert rec["resource"] == {"id": resource or url, "classification": "public"}, rec
    assert rec["context"]["reach"] == f"web:{host}" and rec["surface"] == "web", rec
    assert rec["principal"]["agent_class"] == agent.agent_class, rec
    assert rec["principal"]["identity"]["subject"] == agent.did, rec
    assert rec["principal"]["identity"]["verified"] is True, rec


def page_log(stack) -> list[str]:
    return [line for line in stack.logs("web-page").splitlines() if line.startswith("web-page: ")]


def stub_log(stack) -> list[str]:
    return [line for line in stack.logs("web-stub-converter").splitlines()
            if line.startswith("web-stub-converter: ")]


def read_through_gateway(stack, agent: Agent, url: str) -> dict:
    return last_json(stack.exec("front", ["python3", "-I", "-c", FRONT_READ], stdin=json.dumps(
        {"key": api_key(stack), "principal": agent.principal(stack), "url": url})))


def read_in_process(stack, agent: Agent, url: str, converter: str) -> dict:
    return last_json(stack.exec("a2a-gateway", [GATEWAY_PY, "-I", "-c", IN_PROCESS_READ],
                                stdin=json.dumps({"principal": agent.principal(stack), "url": url,
                                                  "converter": converter})))


def converter_answers(content: str, flagged: bool):
    """The converter's whole answer for the fixture page, rebuilt from the returned envelope:
    its frontmatter block (``untrusted: true`` exactly when the route says ``flagged``, then
    the labelled page-claimed title and description as YAML double-quoted scalars, the
    description cut), a blank line, then the envelope. Yields both spellings of the cut's
    ellipsis (raw or escaped)."""
    description = PAGE_DESCRIPTION[:FRONTMATTER_LIMIT].rstrip() + "\u2026"
    for untrusted in ("untrusted: true\n" if flagged else "",):
        for ascii_only in (True, False):
            quoted = [json.dumps(v, ensure_ascii=ascii_only) for v in (PAGE_TITLE, description)]
            yield ("---\n" + untrusted + 'frontmatter_source: "page-claimed"\n'
                   + f"title: {quoted[0]}\ndescription: {quoted[1]}\n---\n\n" + content)


def assert_framed(body: dict, url: str) -> None:
    """The page as the route returns it (a2a-gateway 1.4.1), exactly: one intact, nonced
    envelope holding the article, with nothing before or after it. The page-claimed title and
    description, which the converter puts in frontmatter before the envelope, appear nowhere
    in the answer. content_sha256 is the converter's whole answer (frontmatter included), the
    value the broker's web.read observation records, so it is not the hash of content: the
    converter did send frontmatter, and the route dropped it."""
    content = body["content"]
    m = OPEN.match(content)
    assert m, content[:400]
    assert m.group(1) == body["nonce"], (m.group(1), body["nonce"])
    close = f'</untrusted-web-content id="{body["nonce"]}">\n'
    assert content.endswith(close) and content.count("</untrusted-web-content") == 1, content[-200:]
    assert content.count("<untrusted-web-content") == 1, content[:400]
    assert TITLE in content, content[:600]
    answer = json.dumps(body)
    for page_claimed in (PAGE_TITLE, PAGE_DESCRIPTION[:40], "frontmatter_source", "page-claimed"):
        assert page_claimed not in answer, (page_claimed, content[:400])
    assert body["url"] == url and body["decision_id"], body
    assert re.fullmatch(r"[0-9a-f]{64}", body["content_sha256"]), body
    assert body["content_sha256"] != hashlib.sha256(content.encode()).hexdigest(), body
    # Exactly: the hash of the converter's whole answer, frontmatter and this envelope.
    matches = [a for a in converter_answers(content, body["flagged"])
               if hashlib.sha256(a.encode()).hexdigest() == body["content_sha256"]]
    assert len(matches) == 1, (body["content_sha256"], content[:200])
    assert body["content_id"] == "web_" + body["content_sha256"][:24], body


def fixture_stack(stack_factory):
    stack = stack_factory(extra_files=[FIXTURES])
    stack.wait_healthy()
    return stack


# --- the converter in the stack ------------------------------------------------------------


def test_markdown_for_agents_runs_hardened_with_the_envelope_on(stack):
    """compose.yaml's verified note: the release image runs as its own user, 1002:1002, on a
    read-only root with no capability, under Docker's init, and its health check passes only
    because /health reports the envelope on and no trusted host (documents, the browser and
    the classifier off). It is on web, where a2a-gateway reaches it, and on web-health, where
    bphome reads its health for the Page converter light; front cannot even resolve its name,
    and it has no route out and reaches no other service. Its light reads Healthy."""
    stack.wait_healthy()
    service = "markdown-for-agents"
    assert inspect(stack, service, "{{.State.Health.Status}}") == "healthy"
    last = json.loads(inspect(stack, service, "{{json .State.Health.Log}}"))[-1]
    assert (last["ExitCode"], last["Output"].strip()) == (0, HEALTHY), last
    host = json.loads(inspect(stack, service, "{{json .HostConfig}}"))
    assert (host["ReadonlyRootfs"], host["CapDrop"], host["SecurityOpt"], host["Init"]) == (
        True, ["ALL"], ["no-new-privileges:true"], True), host
    assert inspect(stack, service, "{{.Config.Image}}").endswith(
        "@sha256:eb7e83bf16a784daa7d59bffec19b47caaa7774bdc3330cf649d537bfb8ee363")
    ids = stack.exec(service, [MFA_PY, "-I", "-c", "import os; print(os.getuid(), os.getgid())"])
    assert (ids.returncode, ids.stdout.split()) == (0, ["1002", "1002"]), ids
    write = stack.exec(service, ["sh", "-c", ": > /app/bp-test-write"])
    assert write.returncode != 0, "the converter could write to its root filesystem"
    health = last_json(stack.exec(service, [MFA_PY, "-I", "-c", HEALTH_PROBE]))
    body = health["body"]
    assert health["status"] == 200 and body["status"] == "ok", health
    assert (body["injection"], body["envelope"], body["trusted_hosts"], body["documents"],
            body["playwright"], body["classifier"]) == ("on", "on", [], "off", "disabled",
                                                       "off"), body
    assert body["version"] == "1.2.1", body
    networks = json.loads(inspect(stack, service, "{{json .NetworkSettings.Networks}}"))
    assert sorted(networks) == [f"{stack.project}_web", f"{stack.project}_web-health"], \
        sorted(networks)

    target = "markdown-for-agents:8090"
    assert last_json(stack.exec("a2a-gateway", [GATEWAY_PY, "-I", "-c", CONNECT, target])) == {
        target: "connected"}
    assert last_json(stack.exec("bphome", ["python3", "-I", "-c", CONNECT, target])) == {
        target: "connected"}
    got = last_json(stack.exec("front", ["python3", "-I", "-c", CONNECT, target]))
    assert got == {target: "gaierror"}, got
    # bphome is on web-health, never web: a2a-gateway's page-read side is not its way in.
    nets = json.loads(inspect(stack, "bphome", "{{json .NetworkSettings.Networks}}"))
    assert f"{stack.project}_web" not in nets and f"{stack.project}_web-health" in nets, nets
    page = stack.http("/system")[1]
    light = re.search(r'<li class="light" data-light="markdown-for-agents" data-state="([a-z]+)">'
                      r'(.*?)</li>', page, re.S)
    assert light and light.group(1) == "green", page[:400] if not light else light.group(0)
    assert HEALTHY in light.group(2), light.group(2)
    assert "Page converter" in light.group(2), light.group(2)
    # Nothing outside (web is internal) and no other service of the stack.
    got = last_json(stack.exec(service, [MFA_PY, "-I", "-c", CONNECT, "1.1.1.1:443",
                                         "authz-broker:8180", "event-router:8180"]))
    assert got["authz-broker:8180"] == got["event-router:8180"] == "gaierror", got
    assert got["1.1.1.1:443"] != "connected", got


# --- the done check --------------------------------------------------------------------------


def test_web_read_a_framed_page_from_a_granted_host_is_read(stack_factory):
    """Through the running gateway (its relay, from front, with the stack's key and the agent's
    principal): the broker allows web.read:get on the granted host, the converter fetches the
    page once and frames it, and the route hands it back inside its envelope, with the
    broker's decision id; that id is the broker's recorded allow for this agent, this page and
    the granted host, and the ledger still verifies."""
    stack = fixture_stack(stack_factory)
    agent = Agent("web-reader")
    grant(stack, agent, GRANTED)
    before = page_log(stack)
    got = read_through_gateway(stack, agent, PAGE)
    assert got["status"] == 200, got
    assert_framed(got["body"], PAGE)
    fetched = page_log(stack)[len(before):]
    assert fetched == [f"web-page: GET /article host={GRANTED}"], fetched
    assert_recorded(stack, agent, got["body"]["decision_id"], "allow", PAGE)
    assert_read_observed(stack, agent, got["body"])
    verify = stack.exec("authz-broker", [ADMIN, "verify-ledger"])
    assert verify.returncode == 0 and json.loads(verify.stdout)["ok"] is True, verify.stdout[-500:]


def test_web_read_an_unframed_page_is_refused(stack_factory):
    """The gateway's own route, in a process of its own in a2a-gateway's container, with the
    launcher's settings: pointed at a converter that answers without the envelope, the read
    the broker allowed is refused (502, refused: content, naming the envelope) and the agent
    gets no content; the stub was asked once and the page host was never fetched. Pointed at
    the real converter, the same process reads the same page (200, framed): the converter is
    the only difference."""
    stack = fixture_stack(stack_factory)
    agent = Agent("web-reader")
    grant(stack, agent, GRANTED)

    before_page, before_stub = page_log(stack), stub_log(stack)
    got = read_in_process(stack, agent, PAGE, STUB_CONVERTER)
    assert got["status"] == 502, got
    detail = got["body"]["detail"]
    assert detail == {"refused": "content",
                      "reason": "content is not inside the untrusted-web-content envelope"}, got
    assert "content" not in got["body"] and TITLE not in json.dumps(got), got
    assert stub_log(stack)[len(before_stub):] == ["web-stub-converter: GET /md"]
    assert page_log(stack)[len(before_page):] == []

    # Positive control: the same process and principal, the real converter.
    got = read_in_process(stack, agent, PAGE, REAL_CONVERTER)
    assert got["status"] == 200, got
    assert_framed(got["body"], PAGE)
    assert page_log(stack)[len(before_page):] == [f"web-page: GET /article host={GRANTED}"]
    assert stub_log(stack)[len(before_stub):] == ["web-stub-converter: GET /md"]


def test_web_read_a_page_from_an_ungranted_host_is_refused(stack_factory):
    """Through the running gateway: the agent is granted the page host's other name only, so
    the broker denies web.read:get on other.web-fixture.test, the route answers 403 refused:
    policy with the broker's decision id, which the broker recorded as that deny, and nothing
    is fetched (the page host logs no request, for either name). The granted name, read next
    by the same agent, is the positive control (a recorded allow)."""
    stack = fixture_stack(stack_factory)
    agent = Agent("web-reader")
    grant(stack, agent, GRANTED)
    before = page_log(stack)
    got = read_through_gateway(stack, agent, OTHER_PAGE)
    assert got["status"] == 403, got
    detail = got["body"]["detail"]
    assert detail["refused"] == "policy" and detail["decision_id"], got
    assert "content" not in got["body"], got
    assert page_log(stack)[len(before):] == [], page_log(stack)[len(before):]
    assert_recorded(stack, agent, detail["decision_id"], "deny", OTHER_PAGE)

    got = read_through_gateway(stack, agent, PAGE)
    assert got["status"] == 200, got
    assert_framed(got["body"], PAGE)
    fetched = page_log(stack)[len(before):]
    assert fetched == [f"web-page: GET /article host={GRANTED}"], fetched
    assert_recorded(stack, agent, got["body"]["decision_id"], "allow", PAGE)
    assert_read_observed(stack, agent, got["body"])
    assert not [line for line in page_log(stack) if f"host={UNGRANTED}" in line]


def test_the_fixture_override_is_test_only_and_names_no_shipped_change():
    """compose.web-fixtures.yaml only adds fixtures and joins the two services to the fixture
    network: it changes no setting of markdown-for-agents or a2a-gateway (their environment,
    image, user and the shipped networks come from compose.yaml)."""
    text = FIXTURES.read_text()
    blocks = re.split(r"^  (?=[a-z])", text.split("\nservices:\n", 1)[1].split("\nnetworks:\n")[0],
                      flags=re.M)
    shipped = {b.split(":", 1)[0]: b for b in blocks if b.startswith(("markdown-for-agents:",
                                                                      "a2a-gateway:"))}
    assert set(shipped) == {"markdown-for-agents", "a2a-gateway"}
    for name, block in shipped.items():
        lines = [ln.strip() for ln in block.splitlines()[1:] if ln.strip()]
        assert lines[:2] == ["networks:", "web-fixture:"] and lines[2].startswith("ipv4_address: 11.0.1."), (name, lines)
        assert len(lines) == 3, (name, lines)
    assert Path(REPO_ROOT / "compose.yaml").read_text().count("web-fixture") == 0


def broker_calls(stack) -> int:
    """The gateway's own request log lines for POST /v1/decide (httpx, INFO): one per call to
    the broker's decision endpoint, whatever the broker then answers."""
    return sum(1 for line in stack.logs("a2a-gateway").splitlines()
               if "HTTP Request: POST " in line and "/v1/decide " in line)


def ledger(stack, agent: Agent, decision_id: str = "") -> dict:
    return last_json(stack.exec("authz-broker", [BROKER_PY, "-I", "-c", LEDGER], stdin=json.dumps(
        {"agent_class": agent.agent_class, "decision_id": decision_id})))


def assert_read_observed(stack, agent: Agent, body: dict) -> None:
    """The broker's web.read observation of this read carries the route's content_id and
    content_sha256, and counts more bytes than the returned content: the converter's whole
    answer, frontmatter included, is what was hashed and recorded; the route returned the
    envelope alone."""
    obs = [o for o in ledger(stack, agent, body["decision_id"])["observations"]
           if o["action"]["verb"] == "web.read"]
    assert len(obs) == 1, obs
    detail = obs[0]["detail"]
    assert detail["content_sha256"] == body["content_sha256"], (detail, body["content_sha256"])
    assert detail["content_id"] == body["content_id"], detail
    assert detail["flagged"] == body["flagged"], (detail, body["flagged"])
    assert detail["bytes"] > len(body["content"].encode()), (detail, len(body["content"].encode()))


def broker_files_holding(stack, *needles: str) -> int:
    proc = stack.exec("authz-broker", [BROKER_PY, "-I", "-c", FIND_IN_BROKER_DATA],
                      stdin=" ".join(needles))
    assert proc.returncode == 0, proc.stderr[-1000:]
    return int(proc.stdout.strip().splitlines()[-1])


def test_web_read_url_secrets_reach_neither_the_ledger_nor_the_logs(stack_factory):
    """a2a-gateway 1.4.1, through the running gateway. A URL with credentials (and a query
    token) is refused 403 refused: address before the broker is asked: no decision id, nothing
    fetched. A granted page with a query token is read, and the broker's ledger records it as
    the page URL with ?[redacted]. Neither the password nor either token is in the gateway's,
    the broker's or the converter's container log, or in any file of the broker's data
    directory; the page host did get the readable URL's token (it was fetched, through the
    converter), so the search is not vacuous, and the decision id is found in the broker's
    data (so is the search). Of the three, only the readable URL's token reaches the converter
    (the gateway refuses the other URL), so that is the converter-log check that counts."""
    stack = fixture_stack(stack_factory)
    agent = Agent("web-reader")
    grant(stack, agent, GRANTED)
    password, refused_token, read_token = (secrets.token_hex(12) for _ in range(3))
    before = page_log(stack)
    decisions = ledger(stack, agent)["decisions"]
    calls = broker_calls(stack)

    got = read_through_gateway(stack, agent, f"http://bp-user:{password}@{GRANTED}/article?token={refused_token}")
    assert got["status"] == 403, got
    assert got["body"]["detail"] == {"refused": "address", "reason": "URLs with credentials are refused"}, got
    assert page_log(stack)[len(before):] == []
    assert ledger(stack, agent)["decisions"] == decisions, "the broker recorded a refused URL"
    assert broker_calls(stack) == calls, "the gateway asked the broker about a refused URL"

    url = f"{PAGE}?token={read_token}"
    got = read_through_gateway(stack, agent, url)
    assert got["status"] == 200, got
    assert_framed(got["body"], url)
    assert page_log(stack)[len(before):] == [f"web-page: GET /article?token={read_token} host={GRANTED}"]
    assert ledger(stack, agent)["decisions"] == decisions + 1
    assert broker_calls(stack) == calls + 1
    decision_id = got["body"]["decision_id"]
    assert_recorded(stack, agent, decision_id, "allow", url, resource=f"{PAGE}?[redacted]")
    assert_read_observed(stack, agent, got["body"])

    # The gateway logged its converter request for this read, with the query redacted.
    assert f'HTTP Request: GET {REAL_CONVERTER}/md?[redacted] "HTTP/1.1 200"' in stack.logs("a2a-gateway")
    # markdown-for-agents 1.2.1 logged the converter request too, with the query redacted.
    assert '"GET /md?[redacted] HTTP/1.1" 200' in stack.logs("markdown-for-agents")
    for service in ("a2a-gateway", "authz-broker", "markdown-for-agents"):
        log = stack.logs(service)
        assert log.strip(), service
        for secret in (password, refused_token, read_token):
            assert secret not in log, f"{service} logged a URL secret"
    assert broker_files_holding(stack, decision_id) >= 1
    assert broker_files_holding(stack, password, refused_token, read_token) == 0
