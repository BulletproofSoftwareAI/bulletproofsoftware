"""Task 1.7 S1 against the running stack: the home app's probe-only store credentials.

Plan Revision 6, calls 1 and 8. The home app's container (bphome since Milestone 3,
slice S1; front, Caddy alone, mounts no secret) mounts /secrets/bphome only: copies of the
Postgres bp_health and Valkey health passwords, and the read-only Qdrant token
init derives from Qdrant's key. Each credential must do exactly what a light's
function-level probe needs and nothing more, and its value must never reach an
argv, an environment, a log line or an image layer.

The Valkey and Qdrant probes run from bphome's container, with the files it
mounts, over the internal network: the position the home app probes from. The
Postgres probe runs from a throwaway container of the postgres service on the
same network, because that container had no Postgres client yet (pg8000 arrives with the
home app); it reads the password from postgres's own directory, and
test_shared_secret_copies_match pins that -front's copy is the same value.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from compose_harness import REPO_ROOT

pytestmark = pytest.mark.container


def secrets_in_place() -> str:
    """The init healthcheck's line when every secret is in place. It counts one file per
    row of init's three tables: secrets (generated), shared-secrets (copies) and
    derived-secrets. Read from the tables, so a milestone that adds a row (Milestone 3:
    "bphome session-key", the 17th) does not leave a stale number here; the rows
    themselves are pinned by tests/unit/test_compose_config.py."""
    etc = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
    rows = [line for table in ("secrets", "shared-secrets", "derived-secrets")
            for line in (etc / table).read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")]
    assert len(rows) >= 17, len(rows)
    return f"healthcheck: ok: {len(rows)} secrets in place\n"

SECRET = "/opt/bp/lib/secret"
ETC = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"


# Runs in bphome's container with `python3 -I -c`: only code in the argv. It reads the probe
# credentials from /secrets/bphome and the test-only inputs (Qdrant's API key for
# the admin set-up calls, and a token the test signed with an expiry in the past)
# from stdin as JSON. It prints one JSON object of results, never a credential.
FRONT_PROBES = r'''
import http.client, json, socket, sys

inp = json.loads(sys.stdin.read())
def secret(name):
    with open("/secrets/bphome/" + name) as f:
        return f.read().strip()

out = {}

def resp(*parts):
    return b"*%d\r\n" % len(parts) + b"".join(
        b"$%d\r\n%s\r\n" % (len(p), p) for p in (x.encode() for x in parts))

def valkey(commands, user, password):
    s = socket.create_connection(("valkey", 6379), timeout=5)
    f = s.makefile("rb")
    replies = []
    try:
        for cmd in [["AUTH", user, password]] + commands:
            s.sendall(resp(*cmd))
            replies.append(f.readline().decode().strip())
    finally:
        s.close()
    return replies

pw = secret("valkey-health")
out["valkey"] = valkey([["PING"], ["GET", "x"], ["CONFIG", "GET", "requirepass"],
                        ["ACL", "WHOAMI"], ["INFO", "server"]], "health", pw)
out["valkey_wrong"] = valkey([], "health", "not-the-password")
out["valkey_default_user"] = valkey([["PING"]], "default", pw)
pw = None

def qdrant(method, path, token=None, body=None, limit=400):
    c = http.client.HTTPConnection("qdrant", 6333, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["api-key"] = token
    c.request(method, path, body=json.dumps(body) if body is not None else None,
              headers=headers)
    r = c.getresponse()
    text = r.read().decode("utf-8", "replace")
    c.close()
    return [r.status, text[:limit]]

tok = secret("qdrant-token")
key = inp["api_key"]
head, claims, sig = tok.split(".")
wrong = ".".join([head, claims, ("A" if sig[0] != "A" else "B") + sig[1:]])
q = out["qdrant"] = {}
q["no_auth"] = qdrant("GET", "/collections")
# First start has created bp_health (Task 2.1); it is never deleted or recreated here.
q["token_list_before"] = qdrant("GET", "/collections", tok)
# The whole collection info: the test parses it (it is longer than 400 characters).
q["token_read_bp_health"] = qdrant("GET", "/collections/bp_health", tok, limit=65536)
own = {"vectors": {"size": 1, "distance": "Dot"}}
q["token_create"] = qdrant("PUT", "/collections/bp_health", tok, own)
q["key_create_bp_health"] = qdrant("PUT", "/collections/bp_health", key, own)
q["key_create_other"] = qdrant("PUT", "/collections/secretdata", key,
                               {"vectors": {"size": 4, "distance": "Cosine"}})
q["token_list_after"] = qdrant("GET", "/collections", tok)
q["token_read_other"] = qdrant("GET", "/collections/secretdata", tok)
q["token_scroll"] = qdrant("POST", "/collections/bp_health/points/scroll", tok, {"limit": 1})
q["token_write_points"] = qdrant("PUT", "/collections/bp_health/points", tok,
                                 {"points": [{"id": 1, "vector": [1.0]}]})
q["token_delete"] = qdrant("DELETE", "/collections/bp_health", tok)
q["token_cluster"] = qdrant("GET", "/cluster", tok)
q["token_telemetry"] = qdrant("GET", "/telemetry", tok)
q["wrong_signature"] = qdrant("GET", "/collections", wrong)
q["expired"] = qdrant("GET", "/collections", inp["expired"])
q["key_list"] = qdrant("GET", "/collections", key)
q["key_cleanup"] = [qdrant("DELETE", "/collections/secretdata", key)[0]]
q["token_read_bp_health_after"] = qdrant("GET", "/collections/bp_health", tok, limit=65536)
tok = key = None
print(json.dumps(out))
'''

# Runs in a throwaway container of the postgres service (entrypoint /bin/sh), on
# the internal network. PGPASSWORD is the psql client's variable, set from the
# file inside this shell only, as compose.yaml's own health check does.
POSTGRES_PROBES = r'''
q() { PGPASSWORD="$(cat "$1")" psql -h postgres -U "$2" -d postgres -tAc "$3" 2>&1; echo "rc=$?"; }
echo "--select1"; q /secrets/postgres/bp-health bp_health 'SELECT 1'
echo "--create"; q /secrets/postgres/bp-health bp_health 'CREATE TABLE t (i int)'
echo "--authid"; q /secrets/postgres/bp-health bp_health 'SELECT count(*) FROM pg_authid'
echo "--wrong"; PGPASSWORD=not-the-password psql -h postgres -U bp_health -d postgres -tAc 'SELECT 1' 2>&1; echo "rc=$?"
echo "--attrs"; q /secrets/postgres/superuser postgres "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = 'bp_health'"
echo "--members"; q /secrets/postgres/superuser postgres "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = 'bp_health'"
'''


def read_secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret {service} {name}: {proc.stderr}"
    value = proc.stdout.strip()
    assert len(value) >= 43
    return value


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def expired_token(key: str) -> str:
    """The probe's claims plus an expiry in the past, signed with Qdrant's key."""
    head = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64url(json.dumps({"exp": 1000000000,
                              "access": [{"collection": "bp_health", "access": "r"}]}).encode())
    sig = hmac.new(key.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64url(sig)}"


def sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    name = None
    for line in text.splitlines():
        if line.startswith("--"):
            name = line[2:]
            out[name] = ""
        elif name is not None:
            out[name] += line + "\n"
    return out


def proc_data(stack, service: str) -> str:
    proc = stack.exec(service, ["sh", "-c", "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                            "2>/dev/null; echo; done"])
    assert proc.returncode == 0 and proc.stdout.strip(), proc.stderr
    return proc.stdout


def test_probe_credentials_are_least_privilege(stack):
    stack.wait_healthy()
    values = {
        "postgres bp-health": read_secret(stack, "postgres", "bp-health"),
        "valkey health": read_secret(stack, "valkey", "health"),
        "bphome qdrant-token": read_secret(stack, "bphome", "qdrant-token"),
    }
    api_key = read_secret(stack, "qdrant", "api-key")

    # Postgres: bp_health logs in and answers SELECT 1, and can do nothing else.
    pg = stack.run("postgres", ["-c", POSTGRES_PROBES], entrypoint="/bin/sh")
    assert pg.returncode == 0, pg.stderr
    res = sections(pg.stdout)
    assert res["select1"] == "1\nrc=0\n", res
    assert "permission denied for schema public" in res["create"] and "rc=1" in res["create"], res
    assert "permission denied for table pg_authid" in res["authid"], res
    assert 'password authentication failed for user "bp_health"' in res["wrong"], res
    assert res["attrs"] == "f|f|f|f|f|f|t\nrc=0\n", res
    assert res["members"] == "0\nrc=0\n", res
    # The initdb step ran from a tmpfs, so the password is in no image layer.
    mounts = stack.exec("postgres", ["sh", "-c", "awk '$2 == \"/docker-entrypoint-initdb.d\" "
                                                 "{print $3}' /proc/mounts"])
    assert mounts.stdout.strip() == "tmpfs", mounts

    # Valkey and Qdrant, from bphome's container with the files it mounts.
    front = stack.exec("bphome", ["python3", "-I", "-c", FRONT_PROBES],
                       stdin=json.dumps({"api_key": api_key, "expired": expired_token(api_key)}))
    assert front.returncode == 0, front.stderr
    out = json.loads(front.stdout)
    for value in (*values.values(), api_key):
        assert value not in front.stdout + front.stderr

    assert out["valkey"][0] == "+OK"
    assert out["valkey"][1] == "+PONG"
    for reply, command in zip(out["valkey"][2:], ("get", "config|get", "acl|whoami", "info")):
        assert reply == f"-NOPERM User health has no permissions to run the '{command}' command", reply
    assert out["valkey_wrong"][0].startswith("-WRONGPASS"), out
    # The health password is not the default user's (requirepass) password.
    assert out["valkey_default_user"][0].startswith("-WRONGPASS"), out

    q = out["qdrant"]
    assert q["no_auth"][0] == 401, q
    # First start created bp_health (Task 2.1, spec call 9), with the shape the step
    # gives it; the light's probe reads it with the read-only token.
    assert q["token_list_before"][0] == 200, q
    assert json.loads(q["token_list_before"][1])["result"]["collections"] == [{"name": "bp_health"}]
    assert q["token_read_bp_health"][0] == 200, q
    params = json.loads(q["token_read_bp_health"][1])["result"]["config"]["params"]
    assert params["vectors"] == {"size": 1, "distance": "Dot"}, params
    # The token cannot create it; the key is answered 409 (spec call 16: it already exists).
    assert q["token_create"][0] == 403 and "Global access is required" in q["token_create"][1], q
    assert q["key_create_bp_health"][0] == 409 and "already exists" in q["key_create_bp_health"][1], q
    assert q["key_create_other"][0] == 200, q
    # The token still sees only its own collection.
    assert q["token_list_after"][0] == 200, q
    assert json.loads(q["token_list_after"][1])["result"]["collections"] == [{"name": "bp_health"}]
    assert q["token_read_other"][0] == 403 and "secretdata" in q["token_read_other"][1], q
    assert q["token_scroll"][0] == 200, q
    assert q["token_write_points"][0] == 403 and "Write access" in q["token_write_points"][1], q
    assert q["token_delete"][0] == 403 and "Global access is required" in q["token_delete"][1], q
    assert q["token_cluster"][0] == 403, q
    assert q["token_telemetry"][0] == 200 and "secretdata" not in q["token_telemetry"][1], q
    assert q["wrong_signature"][0] == 403 and "InvalidSignature" in q["wrong_signature"][1], q
    assert q["expired"][0] == 403 and "ExpiredSignature" in q["expired"][1], q
    # The store's own key still works (compose.yaml's health check uses it).
    # Only the test's own collection is deleted; bp_health stays (the stack's light uses it).
    assert q["key_list"][0] == 200 and q["key_cleanup"] == [200], q
    assert q["token_read_bp_health_after"][0] == 200, q

    # No credential value in any log, process argv or environment.
    logs = stack.logs()
    for label, value in values.items():
        assert value not in logs, f"{label} appears in the stack's logs"
    for service in ("postgres", "valkey", "qdrant", "bphome", "front"):
        data = proc_data(stack, service)
        for label, value in values.items():
            assert value not in data, f"{label} is in a process argv or environment of {service}"


def test_shared_secret_copies_match(stack):
    """Plan Revision 6, call 8: each copy equals its source, the init healthcheck says
    so, bphome's container sees only its own directory and the step-up share it writes
    (W12c; front sees none), and a rotated
    source is followed."""
    stack.wait_healthy()
    script = ('S=/opt/bp/lib/secret; while read -r from name to; do '
              'case $from in ""|"#"*) continue ;; esac; '
              'if [ "$($S "$from" "$name")" = "$($S "$to" "$from-$name")" ]; then r=same; '
              'else r=differs; fi; echo "$from/$name $to/$from-$name $r"; '
              'done < /opt/bp/etc/shared-secrets')
    proc = stack.run("init", ["-c", script], entrypoint="/bin/sh")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "postgres/bp-health bphome/postgres-bp-health same",
        "valkey/health bphome/valkey-health same",
        "project-state/token bphome/project-state-token same",
        # Task 2.1, spec call 3: the store steps' copies.
        "postgres/superuser firststart/postgres-superuser same",
        "postgres/bp-health firststart/postgres-bp-health same",
        "qdrant/api-key firststart/qdrant-api-key same",
        # Task 2.7, plan Revision 8 call 5: a2a-gateway's copy for its audit sink.
        "event-router/token a2a-gateway/event-router-token same",
        # The AAB release (2026-12-09): a2a-gateway's copy of authz-broker's pep token, which
        # it sends to POST /v1/decide.
        "authz-broker/pep-token a2a-gateway/authz-broker-pep-token same",
        # Task 2.5, plan Revision 8 call 5: the pull from event-router, and the panel's copy.
        "event-router/token metrics-engine/event-router-token same",
        "metrics-engine/api-token bphome/metrics-engine-api-token same",
        # Task 2.2, M5: memory's Postgres password for step 30-memory-postgres.
        "memory/pg-password firststart/memory-pg-password same",
        # Task 2.2, M4 and M6: memory's copy of Qdrant's key; the setup's two copies.
        "qdrant/api-key memory/qdrant-api-key same",
        # Task G5: memory's copy of a2a-gateway's key, mounted only by compose.delegation.yaml.
        "a2a-gateway/api-key memory-delegation/a2a-gateway-api-key same",
        "memory/pg-password memory-setup/memory-pg-password same",
        "qdrant/api-key memory-setup/qdrant-api-key same",
        # Task 2.2, M8 and M11: the dashboard's copy of memory's Postgres password; bphome's
        # copy of the dashboard's read token.
        "memory/pg-password memory-dashboard/memory-pg-password same",
        # memory v3.3.0: the audit key, for the dashboard (and memory-mcp below).
        "memory/audit-key memory-dashboard/memory-audit-key same",
        "memory-dashboard/read-token bphome/memory-dashboard-read-token same",
        # Task 3.4: bphome's copy of docs-portal's token, for the front door's question.
        "docs-portal/token bphome/docs-portal-token same",
        # W12 (2026-11-23): bphome's copy of compliance's identity key, which signs
        # /auth/compliance's assertion (docs/trust.md).
        "compliance/identity-key bphome/compliance-identity-key same",
        "compliance/summary-token bphome/compliance-summary-token same",
        # F3: memory-mcp's two store copies, and the terminal's copy of memory-mcp's token.
        "memory/pg-password memory-mcp/memory-pg-password same",
        "qdrant/api-key memory-mcp/qdrant-api-key same",
        "memory/audit-key memory-mcp/memory-audit-key same",
        "memory-mcp/token workspace/memory-mcp-token same",
        # v1.0.8: agent-economics' two database passwords for step 40, its Valkey password, its
        # copy of event-router's token, and the terminal's copy of its ingest token.
        "agent-economics/pg-password firststart/agent-economics-pg-password same",
        "economics-setup/pg-password firststart/economics-setup-pg-password same",
        "valkey/economics agent-economics/valkey-economics same",
        "event-router/token agent-economics/event-router-token same",
        "agent-economics/ingest-token workspace/agent-economics-ingest-token same"]
    # secrets_in_place() counts the rows of etc/secrets, etc/shared-secrets and the derived
    # tokens (main had 8 + 7 + 1; Task 2.5, 2.8 and 2.10 added 4 secrets and 2
    # copies; Task 2.2 slices A and B 4 secrets, 6 copies and memory-dashboard's Qdrant
    # token; Task 2.3 compliance's 4 secrets and its 2 prefixed tokens; Task 3.2 bphome's
    # session key; Task 3.4 bphome's copy of docs-portal's token; W12 compliance's identity
    # key and bphome's copy of it, beside a row merged since).
    health = stack.run("init", [], entrypoint="/opt/bp/bin/healthcheck")
    assert (health.returncode, health.stdout) == (0, secrets_in_place()), health
    # firststart sees only its own directory, with its own group (it is a one-shot, so a
    # throwaway container of the service is listed).
    listing = stack.run("firststart", ["-c", "ls /secrets; echo --; ls /secrets/firststart; "
                                             "echo --; id -G"], entrypoint="/bin/sh")
    assert listing.returncode == 0, listing.stderr
    assert [part.split() for part in listing.stdout.split("--\n")] == [
        ["firststart"], ["agent-economics-pg-password", "economics-setup-pg-password",
                         "memory-pg-password", "postgres-bp-health", "postgres-superuser",
                         "qdrant-api-key"],
        ["7000", "7007"]], listing.stdout

    listing = stack.exec("bphome", ["sh", "-c", "ls /secrets; echo --; ls /secrets/bphome; "
                                                "echo --; id -G"])
    assert listing.returncode == 0, listing.stderr
    dirs, files, groups = (part.split() for part in listing.stdout.split("--\n"))
    # W12c (2026-11-23): beside its own folder, the step-up share it writes for compliance.
    assert dirs == ["bphome", "step-up"], listing.stdout
    # Task 2.5: the copy of metrics-engine's API token, for the System view's outcomes panel;
    # Task 2.2, M11: the copy of memory-dashboard's read token, for the Memory panel; Task
    # 3.2: the home app's own session key; W12: the copies of compliance's identity key and
    # read-only summary token.
    assert files == ["compliance-identity-key", "compliance-summary-token", "docs-portal-token",
                     "memory-dashboard-read-token",
                     "metrics-engine-api-token", "postgres-bp-health", "project-state-token",
                     "qdrant-token", "session-key", "valkey-health"], listing.stdout
    # Task 4.5: and bp's 7400, to read the governance hook's 0640 requests (no secret group).
    # W12c and W12: 7018 and 7019, the groups of the step-up and settings shares it writes
    # (id -G lists the added groups in numeric order).
    assert groups == ["7108", "7005", "7018", "7019", "7400"], listing.stdout
    # front, Caddy alone, has no secrets directory at all and only its own group.
    listing = stack.exec("front", ["sh", "-c", "ls -d /secrets 2>/dev/null; echo --; id -G"])
    assert listing.stdout.split("--\n") == ["", "7200\n"], listing.stdout

    # Rotate a source; the next init run follows it and the copies match again.
    rotate = stack.run("init", ["-c", "f=/secrets/valkey/health; chmod 0640 $f && "
                                      "head -c 32 /dev/urandom | base64 | tr '+/' '-_' | "
                                      "tr -d '=\\n' > $f && chmod 0440 $f"], entrypoint="/bin/sh")
    assert rotate.returncode == 0, rotate.stderr
    stale = stack.run("init", [], entrypoint="/opt/bp/bin/healthcheck")
    assert (stale.returncode, stale.stdout) == (
        1, "healthcheck: bphome/valkey-health does not equal valkey/health\n"), stale
    rerun = stack.run("init", [])
    assert rerun.returncode == 0, rerun.stderr
    assert "secret: replaced bphome/valkey-health" in rerun.stderr
    assert "secret: kept bphome/postgres-bp-health" in rerun.stderr
    assert "secret: kept bphome/qdrant-token" in rerun.stderr
    assert "secret: kept bphome/project-state-token" in rerun.stderr
    assert "secret: kept bphome/memory-dashboard-read-token" in rerun.stderr
    # The exporter's container sees only its own directory, with its own group.
    listing = stack.exec("project-state", ["sh", "-c", "ls /secrets; echo --; ls "
                                                       "/secrets/project-state; echo --; id -G"])
    assert listing.returncode == 0, listing.stderr
    assert [part.split() for part in listing.stdout.split("--\n")] == [
        ["project-state"], ["token"], ["7300", "7006"]], listing.stdout
    health = stack.run("init", [], entrypoint="/opt/bp/bin/healthcheck")
    assert (health.returncode, health.stdout) == (0, secrets_in_place()), health
