"""Task 1.3 against the running stack: vendor stores, users, auth and isolation.

These tests verify the vendor-image facts compose.yaml marks "verified:" (they
were checked against the pulled images on 2026-11-08 and stay pinned here) and
the plan's Revision 3 isolation tests. Each test gets a fresh stack, so every
volume starts empty.

The store tests start only the stores and their dependency, -init
(``stores_stack``): what they assert concerns those containers alone, and a
smaller stack starts faster. test_only_front_published needs the front door and
starts the whole stack.
"""

from __future__ import annotations

import json
import subprocess
import time

import pytest

from compose_harness import HarnessError, host_port_bindings

pytestmark = pytest.mark.container

STORES = ("postgres", "qdrant", "valkey")
# compose.yaml user: and group_add (the secret group) per store.
STORE_IDS = {"postgres": ("999", "999", "7001"), "qdrant": ("1000", "1000", "7002"),
             "valkey": ("999", "1000", "7003")}


def wait_service_healthy(stack, service: str, timeout_s: float = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        rows = [r for r in stack.ps() if r.get("Service") == service]
        if rows and all(r.get("Health") == "healthy" for r in rows):
            return
        if time.monotonic() >= deadline:
            raise HarnessError(f"{service} not healthy within {timeout_s}s\n"
                               f"--- docker compose ps -a\n{stack.ps_text()}\n"
                               f"--- logs\n{stack.logs(service)[-3000:]}")
        time.sleep(2)


def sh(stack, service: str, script: str):
    return stack.exec(service, ["sh", "-c", script])


@pytest.fixture
def stores_stack(stack_factory):
    """A fresh stack running -init (a dependency) and the three stores only."""
    return stack_factory(services=STORES)


def test_postgres_initdb_on_fresh_volume(stores_stack):
    stack = stores_stack
    wait_service_healthy(stack, "postgres")
    meta = sh(stack, "postgres", 'stat -c "%u %g %a" "$PGDATA" && cat "$PGDATA/PG_VERSION"')
    assert meta.returncode == 0, meta.stderr
    assert meta.stdout.split() == ["999", "999", "700", "16"]

    ok = sh(stack, "postgres", 'PGPASSWORD="$(cat /secrets/postgres/superuser)" '
                               "psql -h 127.0.0.1 -U postgres -d postgres -tAc 'SELECT current_user'")
    assert (ok.returncode, ok.stdout.strip()) == (0, "postgres"), ok.stderr
    bad = sh(stack, "postgres", "PGPASSWORD=wrong-password "
                                "psql -h 127.0.0.1 -U postgres -d postgres -tAc 'SELECT 1'")
    assert bad.returncode != 0
    assert "password authentication failed" in bad.stderr

    # No pg_hba.conf rule trusts anyone: initdb's default is trust (2026-11-08 finding).
    hba = sh(stack, "postgres", 'grep -v "^[[:space:]]*#" "$PGDATA/pg_hba.conf" | grep -v "^[[:space:]]*$"')
    assert hba.returncode == 0 and hba.stdout.strip(), hba.stderr
    rules = [line.split() for line in hba.stdout.splitlines()]
    assert not [r for r in rules if "trust" in r], f"pg_hba.conf trusts: {hba.stdout}"
    assert any(r[0] == "local" for r in rules) and any(r[0] == "host" for r in rules), rules

    # The local Unix socket (no -h) asks for the password too, and refuses a wrong one.
    sock_ok = sh(stack, "postgres", 'PGPASSWORD="$(cat /secrets/postgres/superuser)" '
                                    "psql -U postgres -d postgres -tAc 'SELECT current_user'")
    assert (sock_ok.returncode, sock_ok.stdout.strip()) == (0, "postgres"), sock_ok.stderr
    sock_bad = sh(stack, "postgres", "PGPASSWORD=wrong-password "
                                     "psql -U postgres -d postgres -tAc 'SELECT 1'")
    assert sock_bad.returncode != 0
    assert "password authentication failed" in sock_bad.stderr, sock_bad.stderr


def test_vendor_store_users(stores_stack):
    stack = stores_stack
    for store in STORES:
        wait_service_healthy(stack, store)
    for store, (uid, gid, secret_gid) in STORE_IDS.items():
        proc = sh(stack, store, "id -u; id -g; id -G; awk '/^Uid:/ {print $2}' /proc/1/status")
        assert proc.returncode == 0, (store, proc.stderr)
        got_uid, got_gid, groups, pid1_uid = proc.stdout.strip().splitlines()
        assert (got_uid, got_gid, pid1_uid) == (uid, gid, uid), store
        assert secret_gid in groups.split(), (store, groups)


def test_qdrant_requires_key(stores_stack):
    stack = stores_stack
    wait_service_healthy(stack, "qdrant")
    request = ('exec 3<>/dev/tcp/127.0.0.1/6333 && printf "GET /collections HTTP/1.0\\r\\n%s\\r\\n" '
               '"$1" >&3 && head -n 1 <&3')
    anon = stack.exec("qdrant", ["bash", "-c", request, "probe", ""])
    assert anon.returncode == 0, anon.stderr
    assert anon.stdout.split()[1] in ("401", "403"), anon.stdout
    authed = stack.exec("qdrant", ["bash", "-c",
                                   'exec 3<>/dev/tcp/127.0.0.1/6333 && printf "GET /collections '
                                   'HTTP/1.0\\r\\napi-key: %s\\r\\n\\r\\n" '
                                   '"$(cat /secrets/qdrant/api-key)" >&3 && head -n 1 <&3'])
    assert authed.returncode == 0, authed.stderr
    assert authed.stdout.split()[1] == "200", authed.stdout
    conf = sh(stack, "qdrant", "stat -c '%a %u' /run/qdrant/config.yaml")
    assert conf.stdout.split() == ["600", "1000"]


def test_valkey_requires_auth(stores_stack):
    stack = stores_stack
    wait_service_healthy(stack, "valkey")
    anon = stack.exec("valkey", ["valkey-cli", "-h", "127.0.0.1", "ping"])
    assert "NOAUTH" in anon.stdout + anon.stderr
    authed = sh(stack, "valkey", 'REDISCLI_AUTH="$(cat /secrets/valkey/password)" '
                                 "valkey-cli -h 127.0.0.1 ping")
    assert authed.stdout.strip() == "PONG", authed.stdout + authed.stderr
    conf = sh(stack, "valkey", "stat -c '%a %u' /run/valkey/valkey.conf")
    assert conf.stdout.split() == ["600", "999"]


def test_stores_read_only_rootfs(stores_stack):
    stack = stores_stack
    for store in STORES:
        wait_service_healthy(stack, store)
        proc = sh(stack, store, "touch /bp-read-only-probe")
        assert proc.returncode != 0, f"{store}: the root filesystem is writable"
        assert "Read-only file system" in proc.stderr, (store, proc.stderr)


def published(row: dict) -> list[tuple[str, int]]:
    return [(p.get("URL", ""), int(p.get("PublishedPort") or 0))
            for p in row.get("Publishers") or [] if int(p.get("PublishedPort") or 0)]


def test_only_front_published(stack):
    stack.wait_healthy()
    rows = stack.ps()
    assert {r["Service"] for r in rows} >= {"front", *STORES, "event-router"}
    for row in rows:
        pubs = published(row)
        if row["Service"] == "front":
            assert len(pubs) == 1 and pubs[0][0] in ("127.0.0.1", "::1"), pubs
        else:
            assert pubs == [], (row["Service"], pubs)


def test_stores_not_reachable_from_host(stores_stack):
    stack = stores_stack
    for store in STORES:
        wait_service_healthy(stack, store)
    rows = {r["Service"]: r for r in stack.ps()}
    internal = f"{stack.project}_internal"
    for store in STORES:
        assert published(rows[store]) == [], store
        assert rows[store].get("Networks", "").split(",") == [internal], rows[store].get("Networks")
        # No host binding, read from Docker itself rather than from `docker compose port`,
        # whose text for an unpublished port differs between Compose releases.
        cid = stack.compose("ps", "-q", store, check=True).stdout.strip()
        assert cid, store
        proc = subprocess.run(["docker", "inspect", cid], capture_output=True, text=True,
                              check=True)
        assert host_port_bindings(json.loads(proc.stdout)[0]) == [], store


def test_stores_survive_restart(stores_stack):
    """Each store comes back healthy after `docker restart`, with no crash loop.

    Pins the 2026-11-08 finding: a plain tmpfs takes its owner from the mount
    point, so qdrant could write /run/qdrant/config.yaml on the first start but
    not after a restart, and restart-looped.
    """
    stack = stores_stack
    for store in STORES:
        wait_service_healthy(stack, store)
    for store in STORES:
        cid = stack.compose("ps", "-q", store, check=True).stdout.strip()
        assert cid, store
        proc = subprocess.run(["docker", "restart", cid], capture_output=True, text=True,
                              timeout=180)
        assert proc.returncode == 0, (store, proc.stderr)
        deadline = time.monotonic() + 120
        while True:
            insp = subprocess.run(["docker", "inspect", "-f",
                                   "{{.State.Health.Status}} {{.RestartCount}}", cid],
                                  capture_output=True, text=True, timeout=60)
            health, restarts = insp.stdout.split()
            assert restarts == "0", f"{store} restart-looped after docker restart:\n" \
                                    f"{stack.logs(store)[-2000:]}"
            if health == "healthy":
                break
            if time.monotonic() >= deadline:
                raise HarnessError(f"{store} not healthy after restart: {health}\n"
                                   f"{stack.logs(store)[-2000:]}")
            time.sleep(2)
