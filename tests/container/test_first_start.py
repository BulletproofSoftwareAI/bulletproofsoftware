"""Task 2.1: the first-start runner's store steps against the running stack.

The firststart one-shot runs `init stores`: 10-postgres-health-role and
20-qdrant-health-collection, each once, marked in the state volume
(/state/firststart/<name>.done), with one log line per event in
/state/firststart/log ("<UTC time> <name> start|done|failed <code>|skipped|stale|...").
These tests read that log through a throwaway container of the firststart
service, ask Postgres and Qdrant themselves whether the role and the collection
exist, and drive compose as a user does: `docker compose up -d` reruns an exited
one-shot after exit 0 and after exit 137 (spec, "Measured 2026-11-15").

Secrets stay out of every argv: the Postgres queries run in a throwaway
container of the postgres service with PGPASSWORD set from the file inside one
shell (as compose.yaml's own health check does), and the Qdrant query runs in a
throwaway firststart container that reads its own key file.
"""

from __future__ import annotations

import json
import re
import subprocess
import time

import pytest

from compose_harness import REPO_ROOT, HarnessError, up_args

pytestmark = pytest.mark.container

STORE_STEPS = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "lib" / "firststart-stores"
STEPS = sorted(re.sub(r"^\d\d-|\.sh$", "", p.name) for p in STORE_STEPS.glob("[0-9][0-9]-*.sh"))
LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ (\S+) (.+)$")
BLOCKING = "bp-test: the real qdrant step is done; blocking"

# The kill test's steps (spec calls 12 and 17): the image's real steps, copied into the
# state volume, with the Qdrant step wrapped: run the real step, then, once only (a flag
# in /state), print a line and block, so the kill lands inside a step, after its work
# and before its marker, and the next `up` with the same override completes.
SEED_STEPS = f"""set -eu
d=/state/test-steps
mkdir -p "$d"
cp /opt/bp/lib/firststart-stores/* "$d"/
mv "$d/20-qdrant-health-collection.sh" "$d/real-qdrant-health-collection"
cat > "$d/20-qdrant-health-collection.sh" <<'EOF'
/bin/sh /state/test-steps/real-qdrant-health-collection || exit $?
if [ ! -e /state/test-blocked-once ]; then
  : > /state/test-blocked-once
  echo "{BLOCKING}" >&2
  while :; do sleep 1; done
fi
EOF
"""

# Runs in a throwaway postgres container (entrypoint /bin/sh) as `sh -c SCRIPT sh SQL`.
PSQL = ('PGPASSWORD="$(cat /secrets/postgres/superuser)" psql -h postgres -U postgres '
        '-d postgres -v ON_ERROR_STOP=1 -tAc "$1"')

# Runs in a throwaway firststart container with `python3 -I -c`: lists Qdrant's
# collections with the key firststart mounts; prints the names only.
LIST_COLLECTIONS = r'''
import http.client, json
with open("/secrets/firststart/qdrant-api-key") as f:
    key = f.read().strip()
c = http.client.HTTPConnection("qdrant", 6333, timeout=10)
c.request("GET", "/collections", headers={"api-key": key})
r = c.getresponse()
body = r.read()
key = None
if r.status != 200:
    raise SystemExit(f"GET /collections answered {r.status}")
print(json.dumps([x["name"] for x in json.loads(body)["result"]["collections"]]))
'''


def events(stack) -> list[tuple[str, str]]:
    proc = stack.run("firststart", ["-c", "cat /state/firststart/log"], entrypoint="/bin/sh")
    assert proc.returncode == 0, proc.stderr
    out = []
    for line in proc.stdout.splitlines():
        m = LOG_LINE.match(line)
        assert m, f"malformed first-start log line {line!r}"
        out.append((m.group(1), m.group(2)))
    return out


def count(evs: list[tuple[str, str]], name: str, event: str) -> int:
    return sum(1 for e in evs if e == (name, event))


def psql(stack, sql: str) -> str:
    proc = stack.run("postgres", ["-c", PSQL, "sh", sql], entrypoint="/bin/sh")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip()


def role_count(stack) -> int:
    return int(psql(stack, "SELECT count(*) FROM pg_roles WHERE rolname = 'bp_health'"))


def collections(stack) -> list[str]:
    proc = stack.run("firststart", ["-I", "-c", LIST_COLLECTIONS], entrypoint="/usr/bin/python3")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def container(stack, service: str) -> str:
    """compose.yaml's container_name: ${BP_NAME_PREFIX}-<service>; the harness sets
    BP_NAME_PREFIX to the project name."""
    return f"{stack.project}-{service}"


def inspect(stack, service: str, fmt: str) -> str:
    proc = subprocess.run(["docker", "inspect", "-f", fmt, container(stack, service)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def wait_for(predicate, timeout_s: float, what: str, interval_s: float = 2):
    deadline = time.monotonic() + timeout_s
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise HarnessError(f"{what} within {timeout_s}s")
        time.sleep(interval_s)


def assert_healthz_ok(stack) -> None:
    """/healthz answers 200 only when every light is green (home/bphome/app.py), so this
    is the Postgres and Qdrant lights' green, from the probes' own credentials."""
    status, body = stack.http("/healthz")
    assert status == 200 and body.startswith("healthz: ok:"), (status, body)


def test_first_start_runs_each_step_once(stack):
    """Spec call 12: after the first `up` each store step is done exactly once; the
    second plain `up` really reruns firststart (a new start time and new log lines) and
    every step is skipped after its check; one role, one collection."""
    stack.wait_healthy()
    first = events(stack)
    for name in STEPS:
        assert count(first, name, "start") == 1, (name, first)
        assert count(first, name, "done") == 1, (name, first)
        assert count(first, name, "skipped") == 0, (name, first)
    started = inspect(stack, "firststart", "{{.State.StartedAt}}")

    stack.up()
    assert stack.wait_exited("firststart") == 0, stack.logs("firststart")
    stack.wait_healthy()
    assert inspect(stack, "firststart", "{{.State.StartedAt}}") != started, \
        "`docker compose up -d` did not rerun firststart"
    second = events(stack)
    assert second[:len(first)] == first
    new = second[len(first):]
    assert sorted(n for n, e in new if e == "skipped") == STEPS, new
    assert not [e for e in new if e[1] != "skipped"], new
    assert role_count(stack) == 1
    assert collections(stack).count("bp_health") == 1
    assert_healthz_ok(stack)


def test_first_start_resumes_after_kill(stack_factory, tmp_path):
    """Review Focus 1, spec calls 12, 15 and 17: firststart is killed inside a real step
    (after the Qdrant step's work, before its marker). `up` exits 1 and compose leaves
    bphome and front Created (event-router, which waits for init only, runs); a hand
    `docker start` of both gives a /healthz that is not 200: since plan Revision 8 step A, by the first-start
    light, which reads the store steps' markers and names the step that is not done (a hand
    start can still open 8080, a known limit until Task 3.1). The next `up` with the same
    override files completes: every step done exactly once, one role, one collection,
    healthy."""
    override = tmp_path / "steps-override.json"
    override.write_text(json.dumps({"services": {"firststart": {
        "environment": {"BP_FIRSTSTART_DIR": "/state/test-steps"}}}}))
    stack = stack_factory(extra_files=[override], start=False)
    stack.up(["init"])
    assert stack.wait_exited("init") == 0, stack.logs("init")
    stack.seed("state", SEED_STEPS)

    up = subprocess.Popen([*stack.base_cmd(), *up_args()], cwd=stack.root, env=stack.env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        def blocked() -> bool:
            proc = subprocess.run(["docker", "logs", container(stack, "firststart")],
                                  capture_output=True, text=True, timeout=60)
            return BLOCKING in proc.stdout + proc.stderr
        wait_for(blocked, 300, "the wrapped Qdrant step did not block")
        kill = subprocess.run(["docker", "kill", container(stack, "firststart")],
                              capture_output=True, text=True, timeout=60)
        assert kill.returncode == 0, kill.stderr
        out, _ = up.communicate(timeout=300)
    finally:
        if up.poll() is None:
            up.kill()
            up.wait()
    assert up.returncode == 1, out
    assert inspect(stack, "firststart", "{{.State.ExitCode}}") == "137"

    # Plan Revision 8, call 4 (Milestone 3, slice S1): bphome waits for firststart and front
    # for bphome, so compose leaves both Created; event-router waits for init only, so it was
    # started before firststart was killed.
    assert inspect(stack, "bphome", "{{.State.Status}}") == "created", out
    assert inspect(stack, "front", "{{.State.Status}}") == "created", out
    assert inspect(stack, "event-router", "{{.State.Status}}") == "running", out
    evs = events(stack)
    assert count(evs, "postgres-health-role", "done") == 1, evs
    assert count(evs, "qdrant-health-collection", "start") == 1, evs
    assert count(evs, "qdrant-health-collection", "done") == 0, evs

    # Call 15: a hand start of the front door (the home app, then Caddy) skips compose's
    # wait. It may answer, but /healthz is never 200 on a half-initialised stack.
    for service in ("bphome", "front"):
        start = subprocess.run(["docker", "start", container(stack, service)],
                               capture_output=True, text=True, timeout=60)
        assert start.returncode == 0, (service, start.stderr)
    statuses: list[int] = []
    bodies: list[str] = []
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            status, body = stack.http("/healthz")
            statuses.append(status)
            bodies.append(body)
        except HarnessError:
            stack._front = None
        time.sleep(2)
    assert 200 not in statuses, statuses
    # The reason is the gate, not an accident of some other light.
    assert any("first-start: down: first-start: not complete: 1 of 2 store steps done; "
               "not done: qdrant-health-collection" in b for b in bodies), bodies[-1:]
    for service in ("front", "bphome"):
        stop = subprocess.run(["docker", "stop", container(stack, service)], capture_output=True,
                              text=True, timeout=120)
        assert stop.returncode == 0, (service, stop.stderr)
    stack._front = None

    # The next `up`, with the same override files: the flag is set, so the wrapped step
    # runs the real one again (Qdrant answers 409, which is success) and returns.
    stack.up()
    assert stack.wait_exited("firststart") == 0, stack.logs("firststart")
    stack.wait_healthy()
    evs = events(stack)
    for name in STEPS:
        assert count(evs, name, "done") == 1, (name, evs)
    assert count(evs, "qdrant-health-collection", "start") == 2, evs
    assert count(evs, "postgres-health-role", "start") == 1, evs
    assert count(evs, "postgres-health-role", "skipped") == 1, evs
    assert role_count(stack) == 1
    assert collections(stack).count("bp_health") == 1
    assert_healthz_ok(stack)


def test_bphome_cannot_start_before_first_start_has_run(stack_factory):
    """Plan Revision 8, step A: the home app's container mounts the state volume's marker
    directory, which only firststart creates. Milestone 3, slice S1: that container is
    bphome. Before first start has ever run, a hand `docker start` of a created bphome fails
    (Docker cannot mount a subpath that does not exist), so the home app answers nothing and
    /healthz cannot be 200. front, Caddy alone, has no such mount: started by hand it opens
    8080 and answers 502 for the home routes (and its own /healthz/front)."""
    stack = stack_factory(start=False)
    stack.up(["init"])
    assert stack.wait_exited("init") == 0, stack.logs("init")
    stack.compose("create", "--no-build", "--pull", "never", "front", check=True,
                  timeout_s=300)
    assert inspect(stack, "firststart", "{{.State.Status}}") == "created"
    start = subprocess.run(["docker", "start", container(stack, "bphome")], capture_output=True,
                           text=True, timeout=60)
    assert start.returncode != 0, start.stdout
    assert "firststart" in start.stderr and "no such file or directory" in start.stderr, \
        start.stderr
    assert inspect(stack, "bphome", "{{.State.Running}}") == "false"
    start = subprocess.run(["docker", "start", container(stack, "front")], capture_output=True,
                           text=True, timeout=60)
    assert start.returncode == 0, start.stderr
    statuses: list[int] = []
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            statuses.append(stack.http("/healthz")[0])
        except HarnessError:
            stack._front = None
        time.sleep(2)
    assert statuses and set(statuses) == {502}, statuses
    assert stack.http("/")[0] == 502
    assert stack.http("/healthz/front") == (200, "front: ok: caddy answers")


def test_postgres_health_role_reconciled(stack_factory):
    """Spec call 12: with init and Postgres only, drop bp_health (as on a database
    volume made before Task 1.7); the full `up` creates it again and the Postgres light
    is green. Postgres's own health check logs in as the superuser, so it stays healthy
    and firststart (which waits for it) runs."""
    stack = stack_factory(services=("postgres",))

    def healthy() -> bool:
        return any(r.get("Service") == "postgres" and r.get("Health") == "healthy"
                   for r in stack.ps())
    wait_for(healthy, 180, "postgres did not become healthy")
    assert role_count(stack) == 1
    psql(stack, "DROP ROLE bp_health")
    assert role_count(stack) == 0

    stack.up()
    assert stack.wait_exited("firststart") == 0, stack.logs("firststart")
    stack.wait_healthy()
    assert role_count(stack) == 1
    evs = events(stack)
    assert count(evs, "postgres-health-role", "done") == 1, evs
    assert_healthz_ok(stack)


# Every server-side statement logger on (review of S3, finding 3): the initdb step and
# firststart's role step must still leave no password text in the server log.
LOUD_POSTGRES = ("-c log_statement=all -c log_min_duration_statement=0 "
                 "-c log_min_duration_sample=0 -c log_statement_sample_rate=1 "
                 "-c log_transaction_sample_rate=1 -c log_duration=on "
                 "-c log_min_error_statement=debug5")


def loud_postgres_override(stack_factory, tmp_path):
    """A test-only override: compose.yaml's own postgres entrypoint with LOUD_POSTGRES
    appended to its final `exec docker-entrypoint.sh postgres` (the entrypoint passes
    these options to the server it starts for initdb too)."""
    probe = stack_factory(start=False)
    entrypoint = probe.config()["services"]["postgres"]["entrypoint"]
    tail = "exec docker-entrypoint.sh postgres"
    assert entrypoint[-1].endswith(tail), entrypoint[-1]
    loud = [*entrypoint[:-1], f"{entrypoint[-1]} {LOUD_POSTGRES}"]
    # `docker compose config` keeps compose.yaml's $$ escapes (checked on compose v5.7.0),
    # so the entrypoint goes into the override file as it is.
    assert "$$(cat /secrets/postgres/bp-health)" in loud[-1], "the $$ escape was resolved"
    override = tmp_path / "loud-postgres.json"
    override.write_text(json.dumps({"services": {"postgres": {"entrypoint": loud}}}))
    return override


def read_secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint="/opt/bp/lib/secret")
    assert proc.returncode == 0, f"secret {service} {name}: {proc.stderr}"
    return proc.stdout.strip()


def test_postgres_role_step_logs_no_password(stack_factory, tmp_path):
    """Review of S3, finding 3: with every statement logger turned on at the server, the
    server log holds statements (positive control: the role step's own first SET was
    logged before it took effect) but never a password, the SCRAM verifier or a role
    statement. bp_health logs in with the real password (the light is green), so the
    verifier the step sent is the right one."""
    override = loud_postgres_override(stack_factory, tmp_path)
    stack = stack_factory(extra_files=[override])
    stack.wait_healthy()
    assert_healthz_ok(stack)
    proc = subprocess.run(["docker", "logs", container(stack, "postgres")],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    # docker logs mixes the server log with the entrypoint's own output, among it psql's
    # command tags for the initdb script (a bare "CREATE ROLE" line after the guard's
    # "(1 row)"), which are not logged statements. Every check below is a plain bool, so
    # a failure never prints the log.
    log = proc.stdout + proc.stderr
    logged = "duration:" in log and "statement: SET log_statement = 'none'" in log
    assert logged, "the server did not log statements, so this test proves nothing"
    secrets = [read_secret(stack, "postgres", "bp-health"),
               read_secret(stack, "postgres", "superuser")]
    leaked = [i for i, s in enumerate(secrets) if len(s) >= 43 and s in log]
    assert not leaked, f"secret #{leaked} reached the server log"
    verifier = "SCRAM-SHA-256$" in log
    assert not verifier, "the verifier reached the server log"
    role_statements = sum(1 for line in log.splitlines()
                          if re.search(r"\b(CREATE|ALTER) ROLE\s+\S", line)
                          or ("ROLE" in line and "PASSWORD" in line))
    assert role_statements == 0, f"{role_statements} role statement lines reached the log"
    evs = events(stack)
    assert count(evs, "postgres-health-role", "done") == 1, evs


def test_postgres_health_role_drift_reconciled(stack):
    """Review of S3, finding 4: a bp_health that gained attributes, lost its connection
    limit and joined a role still logs in, but on the next `up` its check finds the drift:
    the marker goes stale, the step runs again and the role is back to its clause."""
    stack.wait_healthy()
    before = events(stack)
    psql(stack, "ALTER ROLE bp_health CREATEDB INHERIT CONNECTION LIMIT -1")
    psql(stack, "GRANT pg_read_all_data TO bp_health")

    stack.up()
    assert stack.wait_exited("firststart") == 0, stack.logs("firststart")
    stack.wait_healthy()
    new = events(stack)[len(before):]
    stale = new.index(("postgres-health-role", "stale"))
    assert new[stale + 1:stale + 3] == [("postgres-health-role", "start"),
                                        ("postgres-health-role", "done")], new
    assert psql(stack, "SELECT rolcreatedb, rolinherit, rolconnlimit FROM pg_roles "
                       "WHERE rolname = 'bp_health'") == "f|f|4"
    assert psql(stack, "SELECT count(*) FROM pg_auth_members m JOIN pg_roles u "
                       "ON u.oid = m.member WHERE u.rolname = 'bp_health'") == "0"
    assert_healthz_ok(stack)


def test_qdrant_collection_restored_after_volume_replaced(stack):
    """Spec calls 6 and 12: replace the Qdrant volume while state keeps its marker. On
    the next `up` the check finds no collection: the log shows "stale", the step runs
    again, the Postgres step is skipped, and the Qdrant light is green."""
    stack.wait_healthy()
    before = events(stack)
    # init mounts qdrant-data too (read-only, for volume-owners), so both go.
    rm = stack.compose("rm", "--stop", "--force", "qdrant", "init")
    assert rm.returncode == 0, rm.stderr
    vol = subprocess.run(["docker", "volume", "rm", f"{stack.project}_qdrant-data"],
                         capture_output=True, text=True, timeout=120)
    assert vol.returncode == 0, vol.stderr

    stack.up()
    assert stack.wait_exited("firststart") == 0, stack.logs("firststart")
    stack.wait_healthy()
    new = events(stack)[len(before):]
    stale = new.index(("qdrant-health-collection", "stale"))
    assert new[stale + 1:stale + 3] == [("qdrant-health-collection", "start"),
                                        ("qdrant-health-collection", "done")], new
    assert ("postgres-health-role", "skipped") in new, new
    assert collections(stack).count("bp_health") == 1
    assert_healthz_ok(stack)
