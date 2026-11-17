# bulletproofsoftware

> **Under construction.** Nothing here installs yet.

`bulletproofsoftware` installs the whole Bulletproof Software toolset from one `compose.yaml`. That covers the memory, compliance, governance, event-router, metrics, agent-economics, a2a-gateway, runtime-security, markdown-for-agents, process-knowledge and docs services, plus Claude Code with the Bulletproof plugins. The services run as a private Docker Compose stack whose containers are named `bulletproofsoftware-*`, and only the front door is published, on `127.0.0.1:8080`. A three-input setup page takes a user from `docker compose up -d` to using everything. codehardener ships as its own `codehardener-*` stack, which works alone and joins this one when both run. The design is in [docs/design.md](docs/design.md) and the build plan in [docs/plan.md](docs/plan.md). `components.lock` pins the exact release and commit of every component that goes into the images.

## Development

Build the own images from this checkout under their local `:dev` names, then start the stack:

```sh
docker compose --env-file dev.env build
docker compose --env-file dev.env up -d --remove-orphans
```

Each service runs in its own container, named after it (plan Revision 8). event-router, which used to run inside `bulletproofsoftware-python-services`, now runs in `bulletproofsoftware-event-router`, from the same `python-services` image. A development stack started before that change still has the old `python-services` container, which compose no longer knows. `--remove-orphans` removes it; it is needed once. No release exists yet, so no installed stack is affected. Since Milestone 3, slice S1 (2026-11-17) the front door is two containers: `bulletproofsoftware-front` runs Caddy alone and `bulletproofsoftware-bphome` runs the home app, from the `python-services` image; the output below was recorded before that and has no `bphome` lines. Until the old container is removed, every `up -d` warns (after a `time=` field):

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

### What you see at first start

`http://localhost:8080` answers as soon as the home app is up, before the databases are ready. Until setup is complete every address there sends the browser to `/setup`. While first start runs, that page is headed "Setting up BPS.ai", lists each first-start step with "Done" or "Waiting" and the Postgres and Qdrant lights, and reloads itself every 5 seconds. If nothing changes for 5 minutes, run `docker compose logs firststart`. When every step is done the page is headed "Set up BPS.ai". The setup form (admin password, authenticator, Ollama address) is not in this build yet, so the page says "Not installed in this build" and the dashboard stays closed. `/healthz` answers throughout, with one line: how many services are healthy and the names of those that are not. The service API routes under `/api/` answer 503 "setup is not complete" until then.

### Signing in

Once setup is complete, every page asks for a session: without one the browser is sent to `/login`. The form asks for the admin password and the 6-digit code from your authenticator app. A wrong password, a wrong code or both give the same sentence, "That password or code is not right." After 5 failed sign-ins inside 15 minutes the page answers "Too many failed sign-ins. Try again in N minutes." for every attempt, right or wrong, until the oldest of the five is 15 minutes old. Every program on this computer reaches the front door from the same address, so this is one limit for the whole install. A session lasts 12 hours. "Sign out", at the foot of the navigation, ends it at once.

Each sign-in, failed sign-in and sign-out leaves one line in `docker compose logs bphome` and in `audit.log` on the `bphome-data` volume: the time, what happened and the client address. No line holds a password or a code.

What a restart does: `docker compose restart bphome` (or `down` and `up` without `-v`) signs everyone out; the admin, the failed sign-in count and the audit log stay. `docker compose down -v` removes everything, and setup starts again.

`docker compose up -d` no longer waits for `firststart`: it returns once the front door is up, while first start may still be running. `docker compose ps -a` shows `firststart` as exited with code 0 when it is done. The sample output above was recorded on 2026-11-16, before this change: its two last lines (`firststart Waiting`, `Exited`) come from that wait and have not been recorded again.

The offline tests run with `python -m pytest -m "not container"`. The container tests (`-m container`) start their own `bp-test-*` stacks from the `:dev` images.
