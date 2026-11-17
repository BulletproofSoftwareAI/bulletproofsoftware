# bulletproofsoftware

> **Under construction.** Nothing here installs yet.

`bulletproofsoftware` installs the whole Bulletproof Software toolset from one `compose.yaml`. That covers the memory, compliance, governance, event-router, metrics, agent-economics, a2a-gateway, runtime-security, markdown-for-agents, process-knowledge and docs services, plus Claude Code with the Bulletproof plugins. The services run as a private Docker Compose stack whose containers are named `bulletproofsoftware-*`, and only the front door is published, on `127.0.0.1:8080`. A three-input setup page takes a user from `docker compose up -d` to using everything. codehardener ships as its own `codehardener-*` stack, which works alone and joins this one when both run. The design is in [docs/design.md](docs/design.md) and the build plan in [docs/plan.md](docs/plan.md). `components.lock` pins the exact release and commit of every component that goes into the images.

## Known limitations

- Release one has no scheduler, so memory ships with no scheduled maintenance: none of memory's own scheduled workflows (consolidation, decay, backups and the rest, which its standalone stack runs in n8n) runs in this stack.
- There is no settings page yet, so memory's Ollama address is set as `BP_OLLAMA_URL=http://HOST:PORT` in the environment file you pass with `--env-file`, then `docker compose up -d front`; left empty, the default, the front door relays nothing and memory has no embeddings.

## Development

Build the own images from this checkout under their local `:dev` names, then start the stack:

```sh
docker compose --env-file dev.env build
docker compose --env-file dev.env up -d --remove-orphans
```

Each service runs in its own container, named after it (plan Revision 8). event-router, which used to run inside `bulletproofsoftware-python-services`, now runs in `bulletproofsoftware-event-router`, from the same `python-services` image. A development stack started before that change still has the old `python-services` container, which compose no longer knows. `--remove-orphans` removes it; it is needed once. No release exists yet, so no installed stack is affected. Until the old container is removed, every `up -d` warns (after a `time=` field):

```
level=warning msg="Found orphan containers (bulletproofsoftware-python-services) for this project. If you removed or renamed this service in your compose file, you can run this command with the --remove-orphans flag to clean it up."
```

On a running stack, `docker compose --env-file dev.env up -d` prints a line or more per container. The long-running ones are already running. The one-shots `init` and `firststart` run again: they check the secrets and the first-start steps, and skip steps that are already done.

```
 Container bulletproofsoftware-workspace Running
 Container bulletproofsoftware-qdrant Running
 Container bulletproofsoftware-valkey Running
 Container bulletproofsoftware-event-router Running
 Container bulletproofsoftware-front Running
 Container bulletproofsoftware-postgres Running
 Container bulletproofsoftware-init Starting
 Container bulletproofsoftware-init Started
 Container bulletproofsoftware-init Waiting
 Container bulletproofsoftware-init Exited
 Container bulletproofsoftware-postgres Waiting
 Container bulletproofsoftware-qdrant Waiting
 Container bulletproofsoftware-postgres Healthy
 Container bulletproofsoftware-qdrant Healthy
 Container bulletproofsoftware-firststart Starting
 Container bulletproofsoftware-firststart Started
 Container bulletproofsoftware-firststart Waiting
 Container bulletproofsoftware-firststart Exited
```

This output comes from `tests/container/test_event_router.py::test_up_prints_one_line_per_container_and_names_the_orphan` (Docker Compose 5.7.0, Engine 29.9.3, 2026-11-16), with the test's project name replaced by `bulletproofsoftware`. Compose's order differs from run to run.

The offline tests run with `python -m pytest -m "not container"`. The container tests (`-m container`) start their own `bp-test-*` stacks from the `:dev` images.
