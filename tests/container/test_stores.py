"""Task 1.3 against the running stack: vendor stores, users, auth and isolation.

These tests verify the vendor-image facts compose.yaml marks "assumed:" (they
cannot be checked before the images are pulled) and the plan's Revision 3
isolation tests. Each test gets a fresh stack, so every volume starts empty.

The store tests start only the stores and their dependency, -init
(``stores_stack``): what they assert concerns those containers alone, and
-python-services and -front fail closed until Task 1.5 installs a service, so a
whole-stack start cannot succeed before then. test_only_front_published needs
the front door and starts the whole stack.
"""

from __future__ import annotations

import time

import pytest

from compose_harness import HarnessError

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
    assert {r["Service"] for r in rows} >= {"front", *STORES, "python-services"}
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
        port = stack.compose("port", store, {"postgres": "5432", "qdrant": "6333",
                                             "valkey": "6379"}[store])
        assert port.returncode != 0 or not port.stdout.strip(), (store, port.stdout)
