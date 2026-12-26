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

import contextlib
import json
import re
import subprocess
import time
from pathlib import Path

import pytest

from compose_harness import (REPO_ROOT, HarnessError, healthz_answer, healthz_problem,
                             one_shot_services, up_args)

pytestmark = pytest.mark.container

STORE_STEPS = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "lib" / "firststart-stores"
STEPS = sorted(re.sub(r"^\d\d-|\.sh$", "", p.name) for p in STORE_STEPS.glob("[0-9][0-9]-*.sh"))
# The same names in the order first start runs them (by their two-digit prefix).
STEPS_IN_ORDER = [re.sub(r"^\d\d-|\.sh$", "", p.name)
                  for p in sorted(STORE_STEPS.glob("[0-9][0-9]-*.sh"))]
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
    is the Postgres and Qdrant lights' green, from the probes' own credentials. M4 slice S9:
    in a test stack the terminal is amber by design, so "ok" is healthz_problem's: every light
    green but that one."""
    status, body = stack.http("/healthz")
    assert healthz_problem(stack.config(), status, body) is None, (status, body)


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


class BackgroundUp:
    """A `docker compose up -d` of the whole stack, run in the background through the
    harness's own compose command (project, files and environment), its output in a file."""

    def __init__(self, stack, log: Path):
        self.log = log
        with open(log, "w", encoding="utf-8") as out:
            self.proc = subprocess.Popen([*stack.base_cmd(), *up_args()], cwd=stack.root,
                                         env=stack.env, stdin=subprocess.DEVNULL, stdout=out,
                                         stderr=subprocess.STDOUT, text=True)

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def returned(self) -> bool:
        return self.proc.poll() is not None

    def wait(self, timeout_s: float) -> int:
        """Its exit code, once it returns; HarnessError (with its output) if it does not."""
        try:
            return self.proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            raise HarnessError(f"the background `up` did not return within {timeout_s}s:\n"
                               f"{self.output()[-2000:]}") from None

    def end(self) -> None:
        """Stop it if it still runs, and reap it."""
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=30)


def started_beside_firststart(config: dict) -> list[str]:
    """The long-running services `up` starts while first start runs: every service but the
    one-shots and those that wait for firststart, directly or through another service."""
    services = config.get("services", {})

    def waits(name: str, seen: frozenset[str] = frozenset()) -> bool:
        deps = services.get(name, {}).get("depends_on") or {}
        return any(dep == "firststart" or (dep not in seen and waits(dep, seen | {name}))
                   for dep in deps)
    one_shot = one_shot_services(config)
    return sorted(n for n in services if n not in one_shot and not waits(n))


@contextlib.contextmanager
def blocked_first_start(stack_factory, tmp_path):
    """A stack whose first start is stopped inside the Qdrant step (after its work, before
    its marker), by the kill test's override; yields ``(stack, up)``. Task 3.1: the home app
    and the front door start beside firststart. Owner ruling 2026-11-18 ("Amend D16 for
    memory"): with memory installed, `up` waits for first start, because memory,
    memory-setup and memory-dashboard depend on firststart completing; so the full `up`
    runs in the background (``up``, a BackgroundUp, its output in tmp_path/up-blocked.log),
    and this yields once the wrapped step has printed its line and every service `up` starts
    beside first start (started_beside_firststart: bphome, front, event-router among them)
    is running: a kill fails that `up`, and compose then starts nothing it had not started
    yet. The background `up` is ended and reaped on the way out, whatever happened."""
    override = tmp_path / "steps-override.json"
    override.write_text(json.dumps({"services": {"firststart": {
        "environment": {"BP_FIRSTSTART_DIR": "/state/test-steps"}}}}))
    stack = stack_factory(extra_files=[override], start=False)
    stack.up(["init"])
    assert stack.wait_exited("init") == 0, stack.logs("init")
    stack.seed("state", SEED_STEPS)
    beside = started_beside_firststart(stack.config())
    assert {"bphome", "front", "event-router"} <= set(beside), beside
    up = BackgroundUp(stack, tmp_path / "up-blocked.log")
    try:
        def blocked() -> bool:
            proc = subprocess.run(["docker", "logs", container(stack, "firststart")],
                                  capture_output=True, text=True, timeout=60)
            return BLOCKING in proc.stdout + proc.stderr
        wait_for(blocked, 300, "the wrapped Qdrant step did not block")

        def running() -> bool:
            states = {r.get("Service"): r.get("State") for r in stack.ps()}
            return all(states.get(service) == "running" for service in beside)
        wait_for(running, 180, f"{', '.join(beside)} were not all running")
        yield stack, up
    finally:
        up.end()


def wait_setup_page(stack, contains: str, timeout_s: float = 90) -> str:
    """/setup once it answers 200 with ``contains`` (the home app needs a moment to start,
    and the page reads the markers when asked)."""
    last = ""

    def page():
        nonlocal last
        try:
            status, last = stack.http("/setup")
        except HarnessError as exc:
            stack._front = None
            last = str(exc)
            return None
        return last if status == 200 and contains in last else None
    try:
        return wait_for(page, timeout_s, f"/setup did not show {contains!r}")
    except HarnessError as exc:
        raise HarnessError(f"{exc}; last answer: {last[-1500:]}") from None


def step_words(page: str) -> dict[str, str]:
    return dict(re.findall(r'<li class="light step" data-step="([a-z0-9-]+)" data-state="[a-z]+">'
                           r'.*?<span class="word">([^<]+)</span></li>', page))


def assert_closed(stack, why: str) -> None:
    """The setup-only gate through the front door: no page but /setup, and no service API."""
    for path in ("/", "/system", "/project", "/no-such-page"):
        status, headers, body = stack.fetch("GET", path)
        assert (status, dict(headers).get("Location"), body) == (302, "/setup", ""), (why, path)
    status, body = stack.http("/api/event-router/health")
    assert (status, body) == (503, "setup is not complete\n"), (why, status, body)


def test_first_start_resumes_after_kill(stack_factory, tmp_path):
    """Review Focus 1, spec calls 12, 15 and 17: firststart is killed inside a real step
    (after the Qdrant step's work, before its marker). Task 3.1 (Milestone 3 spec 2.2): the
    home app and the front door run during first start, by design, so the half-initialised
    stack is closed by the home app's gate and not by the start order: /healthz is never
    200, every path answers 302 /setup, the service API answers 503, and /setup shows the
    step that is not done, while firststart is blocked and after it was killed. Owner ruling
    2026-11-18 ("Amend D16 for memory"): with memory installed, `up` waits for first start
    (memory, memory-setup and memory-dashboard depend on firststart), so the `up` that
    starts the stack has not returned while the step blocks, and returns, failed, once
    firststart is killed; D16's protection, the front door up and only /setup served, is
    unchanged. The next `up` with the same override files completes: every step done
    exactly once, one role, one collection, healthy."""
    with blocked_first_start(stack_factory, tmp_path) as (stack, up):
        assert not up.returned(), f"`up` returned while first start is blocked:\n{up.output()}"
        assert inspect(stack, "bphome", "{{.State.Status}}") == "running"
        assert inspect(stack, "front", "{{.State.Status}}") == "running"
        assert inspect(stack, "event-router", "{{.State.Status}}") == "running"
        # The page lists every shipped step (Task 2.2 added step 30, Task 2.10 step 90).
        page = wait_setup_page(stack, f"1 of {len(STEPS_IN_ORDER)} steps done")
        assert step_words(page) == {s: "Done" if s == "postgres-health-role" else "Waiting"
                                    for s in STEPS_IN_ORDER}, page[-1500:]
        assert "<h1>Setting up BPS.ai</h1>" in page
        assert_closed(stack, "first start is blocked")
        assert not up.returned(), f"`up` returned while first start is blocked:\n{up.output()}"

        kill = subprocess.run(["docker", "kill", container(stack, "firststart")],
                              capture_output=True, text=True, timeout=60)
        assert kill.returncode == 0, kill.stderr
        assert stack.wait_exited("firststart") == 137
        # The `up` that waited for first start returns once firststart has failed.
        returned = up.wait(120)
        assert returned != 0 and "firststart" in up.output(), (returned, up.output()[-2000:])
        evs = events(stack)
        assert count(evs, "postgres-health-role", "done") == 1, evs
        assert count(evs, "qdrant-health-collection", "start") == 1, evs
        assert count(evs, "qdrant-health-collection", "done") == 0, evs

        # Call 15: the front door answers on the half-initialised stack, and stays closed. The
        # home app's own first collector round takes about 10 s, so /healthz is watched for a
        # minute: never 200, and by the end it names first-start, not an accident of some
        # other light. memory, memory-mcp (F3) and memory-dashboard wait for firststart (owner
        # ruling 2026-11-18), as agent-economics does through economics-setup (v1.0.8), so after the kill they were never started and their lights are not
        # healthy either; every other light is (egress, Task 4.10, waits for nothing).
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
        assert statuses and 200 not in statuses, statuses
        assert bodies[-1] == healthz_answer(22, ("first-start", "agent-economics", "memory",
                                                 "memory-mcp", "memory-dashboard"))[1], \
            bodies[-3:]
        assert_closed(stack, "firststart was killed")
        # The reason is the gate, not an accident of some other light. The kill lands inside step
        # 20, so every shipped step from 20 on is not done (Task 2.2 added step 30, memory's; Task
        # 2.10 step 90), in the runner's order; since Milestone 3 the setup page lists them.
        not_done = STEPS_IN_ORDER[STEPS_IN_ORDER.index("qdrant-health-collection"):]
        assert not_done == [s for s in STEPS_IN_ORDER if s != "postgres-health-role"], STEPS_IN_ORDER
        words = step_words(wait_setup_page(stack, f"1 of {len(STEPS_IN_ORDER)} steps done"))
        assert words == {s: "Waiting" if s in not_done else "Done" for s in STEPS_IN_ORDER}, words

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


def test_home_starts_before_first_start_completes(stack_factory):
    """Milestone 3 spec 2.2, "Early start" (open call 6): bphome mounts the state volume's
    marker directory by subpath, which Docker refuses when the directory is missing. The init
    image carries it at init's mount point, so init's first (read-only) mount of the empty
    volume copies it in, and bphome starts before firststart has ever run: by hand here,
    with firststart not even created. The front door then answers the progress page with
    every step waiting, and nothing else: /healthz is not 200, every page is 302 /setup and
    the service API is 503 (a hand-started front door relays nothing before setup)."""
    stack = stack_factory(start=False)
    stack.up(["init"])
    assert stack.wait_exited("init") == 0, stack.logs("init")
    stack.compose("create", "--no-build", "--pull", "never", "front", "event-router",
                  check=True, timeout_s=300)
    assert not [r for r in stack.ps() if r.get("Service") == "firststart"], \
        "firststart was created as a dependency of the front door"
    for service in ("bphome", "event-router", "front"):
        start = subprocess.run(["docker", "start", container(stack, service)],
                               capture_output=True, text=True, timeout=60)
        assert start.returncode == 0, (service, start.stderr)
    page = wait_setup_page(stack, f"0 of {len(STEPS)} steps done")
    assert step_words(page) == {name: "Waiting" for name in STEPS}, page[-1500:]
    assert '<meta http-equiv="refresh" content="5">' in page
    made = stack.exec("bphome", ["stat", "-c", "%u %g %a", "/state/firststart"])
    assert made.stdout.split() == ["7000", "7000", "755"], made
    listed = stack.exec("bphome", ["ls", "-A", "/state/firststart"])
    assert (listed.returncode, listed.stdout.split()) == (0, []), listed
    statuses: list[int] = []
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            statuses.append(stack.http("/healthz")[0])
        except HarnessError:
            stack._front = None
        time.sleep(2)
    assert statuses and set(statuses) == {503}, statuses
    assert_closed(stack, "first start has not run")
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
    # init and its twin pre-init (Task 8.1) mount qdrant-data too (read-only, for
    # volume-owners), so all three go.
    rm = stack.compose("rm", "--stop", "--force", "qdrant", "init", "pre-init")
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
