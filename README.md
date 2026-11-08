# bulletproofsoftware

> **Under construction.** Nothing here installs yet.

`bulletproofsoftware` installs the whole Bulletproof Software toolset from one `compose.yaml`. That covers the memory, compliance, governance, event-router, metrics, agent-economics, a2a-gateway, runtime-security, markdown-for-agents, process-knowledge and docs services, plus Claude Code with the Bulletproof plugins. The services run as a private Docker Compose stack whose containers are named `bulletproofsoftware-*`, and only the front door is published, on `127.0.0.1:8080`. A three-input setup page takes a user from `docker compose up -d` to using everything. codehardener ships as its own `codehardener-*` stack, which works alone and joins this one when both run. The design is in [docs/design.md](docs/design.md) and the build plan in [docs/plan.md](docs/plan.md). `components.lock` pins the exact release and commit of every component that goes into the images.
