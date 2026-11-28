"""Task 1.4 against the running stack: secrets, placeholder refusal, bind mounts.

Revision 3: bulletproofsoftware-init runs non-root with group_add of every
service group and writes /secrets/<service>/<name> with mode 0440, group
<service>. Every other container mounts only its own secrets directories,
read-only. -init mounts every stack volume, so its log carries the bind-mount
warning for each of them.
"""

from __future__ import annotations

import json
import re

import pytest

from compose_harness import bind_override, one_shot_services, volume_targets

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
GROUPS = "/opt/bp/etc/secret-groups"
B64URL = re.compile(r"[A-Za-z0-9_-]{43,}")


def init_sh(stack, script: str, user: str | None = None):
    """Run a shell snippet in a fresh -init container (it mounts the whole secrets volume)."""
    return stack.run("init", ["-c", script], entrypoint="/bin/sh", user=user)


def read_secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret {service} {name}: {proc.stderr}"
    value = proc.stdout.strip()
    assert B64URL.fullmatch(value), "the secret is not 43+ characters of base64url"
    return value


def test_secret_generated_once(stack):
    stack.wait_healthy()
    value = read_secret(stack, "postgres", "superuser")

    again = stack.run("init", ["--generate", "postgres", "superuser"], entrypoint=SECRET)
    assert again.returncode == 0, again.stderr
    assert "secret: kept postgres/superuser" in again.stderr
    assert value not in again.stdout + again.stderr
    assert read_secret(stack, "postgres", "superuser") == value

    meta = init_sh(stack, "stat -c '%a %g' /secrets/postgres/superuser && "
                          f"awk '$1 == \"postgres\" {{ print $2 }}' {GROUPS}")
    assert meta.returncode == 0, meta.stderr
    mode_gid, mapped_gid = meta.stdout.strip().splitlines()
    assert mode_gid == f"440 {mapped_gid}"

    assert value not in stack.logs(), "a secret value appears in the stack's logs"


def test_placeholder_refused(stack_factory):
    # Only -init: the refusal is the helper's own, so no other role is needed.
    stack = stack_factory(services=("init",))
    assert stack.wait_exited("init") == 0
    prep = init_sh(stack, "mkdir -p /secrets/memory && rm -f /secrets/memory/governance-key && "
                          "printf 'changeme-governance-key\\n' > /secrets/memory/governance-key && "
                          # 0440: the reader's mode rule would refuse a 0644 file before the placeholder rule
                          "chmod 0440 /secrets/memory/governance-key")
    assert prep.returncode == 0, prep.stderr

    proc = stack.run("init", ["memory", "governance-key"], entrypoint=SECRET)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "placeholder secret refused" in proc.stderr
    assert "changeme-governance-key" not in proc.stdout


def test_secret_unreadable_by_other_users(stack):
    stack.wait_healthy()
    value = read_secret(stack, "postgres", "superuser")
    config = stack.config()
    others = sorted(set(config["services"]) - one_shot_services(config) - {"postgres"})
    assert others, "no other long-running service to test from"

    attempts = [(svc, None) for svc in others]
    # The terminal user runs the agent, which the design treats as untrusted. Every
    # container of the -workspace image carries that user: the exporter's (project-state,
    # Milestone 4 slice S8) and, from slice S9 on, the terminal's (workspace).
    as_bp = [svc for svc in ("workspace", "project-state") if svc in config["services"]]
    assert as_bp, "no long-running container of the -workspace image to try as bp"
    attempts += [(svc, "bp") for svc in as_bp]
    for svc, user in attempts:
        proc = stack.exec(svc, ["cat", "/secrets/postgres/superuser"], user=user)
        who = f"{svc} as {user or 'its default user'}"
        assert proc.returncode != 0, f"{who} read the postgres superuser secret"
        assert value not in proc.stdout + proc.stderr, f"{who} saw the postgres superuser secret"


def test_service_secret_mounts_are_read_only_subpaths(stack_factory):
    # Reads the resolved model only; nothing needs to run.
    config = stack_factory(start=False).config()
    init_mounts = [v for v in config["services"]["init"].get("volumes") or []
                   if v.get("type") == "volume" and v.get("target") == "/secrets"]
    assert len(init_mounts) == 1, "-init must mount the secrets volume at /secrets"
    secrets_volume = init_mounts[0]["source"]

    # pre-init (`init early`, Task 8.1) is init's twin and WRITES secrets as init does: on
    # a new install it runs the same every-start steps first, 10-secrets.sh and the others
    # (images/init/rootfs/opt/bp/bin/init:18-26, compose.yaml's pre-init comment), because
    # Postgres and Qdrant wait for it and need their secrets. Its exemption is exact: it
    # must mount the secrets volume just as init does, and no other way.
    pre_init_mounts = [v for v in config["services"]["pre-init"].get("volumes") or []
                       if v.get("type") == "volume" and v.get("source") == secrets_volume]
    assert pre_init_mounts == init_mounts, "-pre-init must mount the secrets volume as -init does"

    for svc, spec in sorted(config["services"].items()):
        if svc in ("init", "pre-init"):
            continue
        for vol in spec.get("volumes") or []:
            if vol.get("type") != "volume" or vol.get("source") != secrets_volume:
                continue
            assert vol.get("read_only") is True, f"{svc} mounts {vol['target']} writable"
            subpath = (vol.get("volume") or {}).get("subpath")
            assert subpath, f"{svc} mounts the whole secrets volume at {vol['target']}"
            assert "/" not in subpath.strip("/"), f"{svc} subpath {subpath!r} is not one directory"


def test_bind_mount_warns(stack_factory, tmp_path):
    probe = stack_factory(start=False)
    config = probe.config()
    init_volumes = {v["source"] for v in config["services"]["init"].get("volumes") or []
                    if v.get("type") == "volume"}
    assert set(config.get("volumes", {})) <= init_volumes, \
        f"-init does not mount {sorted(set(config.get('volumes', {})) - init_volumes)}"
    targets = volume_targets(config, "init")
    assert targets, "-init mounts no volumes"

    override, sources = bind_override(config, tmp_path / "binds")
    for source in sources.values():
        source.mkdir(parents=True)
        # pre-init and init run as 7000:7000. On Linux a bind mount keeps the host folder's
        # owner and mode (here this user's, 0755), so they could not write it: pre-init
        # stopped with exit 5 in the hosted amd64 run 46154179492. Docker Desktop's file
        # sharing on a Mac lets any container user write, so this changes nothing there.
        source.chmod(0o777)
    override_file = tmp_path / "bind-override.json"
    override_file.write_text(json.dumps(override, indent=2))

    # Only -init: it is the container that mounts every volume and warns. With
    # bind mounts the stores may not start at all (the hazard being warned about).
    stack = stack_factory(extra_files=[override_file], services=("init",))
    assert stack.wait_exited("init") == 0, stack.logs("init")
    logs = stack.logs("init")
    missing = [t for t in targets if f"WARNING: {t} is a bind mount" not in logs]
    assert not missing, f"no bind-mount warning for {missing}\n--- init logs\n{logs}"
