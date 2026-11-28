# The components of release one

Release one, [v1.0.0](https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases/tag/v1.0.0),
was published on 2026-11-28. This page lists what `components.lock` pins at its tag `v1.0.0`
(`b3fc93e`) and where each component goes in the stack's images, so that each component's
own README can point here. `components.lock` stays the source: when it changes, this page is
out of date until it is changed too.

Check the pins themselves with:

```sh
python3 build/fetch_components.py --verify-only
```

It reads every pinned commit from its remote with `git ls-remote` and prints
`all 17 commits resolve`.

## Pins

"Role images" is the lock's `containers` list. "Default branch" says whether the
component's default branch (`main` for all of them) was at the pinned commit when this page
was written (2026-11-22), from the GitHub compare of the pinned commit with the default
branch. A component whose default branch is ahead still goes into the images at its pin.
The compliance, memory, process-knowledge-mcp and docs-portal rows were read again on 2026-11-23 with
git ls-remote, when each default branch was at its new pin. The compliance, docs-portal and
memory rows were read once more on 2026-11-28, from `components.lock` at `v1.0.0` and each
repository's default branch; for those three the last column is that day's.

| Component | Repository | Pinned release | Commit | Role images | Default branch on 2026-11-22 |
|---|---|---|---|---|---|
| a2a-gateway | bulletproof-a2a-gateway | `v1.2.15` | `d61014a` | python-services | 1 commit ahead |
| agent-economics | bulletproof-agent-economics | `v1.1.6` | `cc5bf48` | node-services | 2 commits ahead |
| compliance | bulletproof-compliance | `v0.1.0.dev14` | `74d6417` | python-services, workspace | 1 commit ahead |
| conductor-dev | bulletproof-conductor-dev | `conductor-dev--v1.2.10` | `df1b2fa` | workspace | at the pin |
| conductor-kernel | bulletproof-conductor-kernel | `conductor-kernel--v0.2.10` | `17dcc0b` | workspace | at the pin |
| context-guard | bulletproof-context-guard | `context-guard--v3.8.3` | `fa35b39` | workspace | at the pin |
| docs-portal | bulletproof-docs-portal | `v0.2.9` | `29f55ce` | python-services | 1 commit ahead |
| event-router | bulletproof-event-router | `v1.1.3` | `e6a6e87` | python-services | at the pin |
| governance | bulletproof-governance-plugin | `governance--v0.3.14` | `4b54cf8` | workspace | at the pin |
| markdown-for-agents | bulletproof-markdown-for-agents | `v1.1.5` | `9cd4c73` | browser | 2 commits ahead |
| marketplace | bulletproof-marketplace | no tag; `main` | `021c5fc` | workspace | at the pin |
| memory | bulletproof-memory | `v1.1.27` | `b091451` | workspace, node-services, python-services | at the pin |
| metrics-engine | bulletproof-metrics-engine | `v1.3.0` | `a29de4d` | python-services | 1 commit ahead |
| orchestrator | bulletproof-orchestrator | `bulletproof-orchestrator--v0.2.13` | `f78d64e` | workspace | at the pin |
| process-knowledge-mcp | bulletproof-process-knowledge-mcp | `v1.0.6` | `c840744` | workspace | at the pin |
| runtime-security | bulletproof-runtime-security | `v2.0.9` | `afe8078` | python-services | at the pin |
| validation-gate | bulletproof-validation-gate | `validation-gate--v0.3.12` | `b2a0d39` | workspace | at the pin |

All repositories are under the `BulletproofSoftwareAI` organisation. codehardener is not in
this table: it ships as its own `codehardener-*` stack ([README](../README.md)).

## How each one runs at `main`

- **Services with a container of their own.** `compose.yaml` has a service, named after the
  component, for a2a-gateway, event-router, runtime-security, metrics-engine, compliance and
  docs-portal (all from the `python-services` image) and for memory (from `node-services`,
  with `memory-setup` from the same image and `memory-dashboard` from `python-services`).
  Each has a build script `build/components/<name>.sh` (memory's dashboard has
  `build/components/memory-dashboard.sh`) and a service directory under
  `images/<image>/rootfs/opt/bp/services/`. The front door
  (`images/front/rootfs/etc/caddy/Caddyfile`) routes paths under `/api/<component>/` for
  a2a-gateway (its keyed routes only), event-router, runtime-security, metrics-engine and
  compliance (`readyz` and `v1/summary` only), and, since the owner's ruling W12, three full
  views inside the frame: the memory dashboard at `/memory/*`, compliance's portal at
  `/compliance/*` and docs-portal at `/docs/*` (`/docs/`, `/docs/healthz` and `/docs/p/*`).
  Which of those routes need the admin's session is in [docs/trust.md](trust.md).
- **Claude Code plugins in the workspace image.** conductor-kernel, conductor-dev,
  context-guard, governance, orchestrator and validation-gate are plugins of the
  `bulletproof` marketplace (the marketplace component). `build/stage_component.py` exports
  the paths listed in `build/components/<name>.files`, and `build/seed_marketplace.py`
  writes `/opt/bp/claude-seed` from them; it refuses a staged commit, plugin manifest or
  catalogue that disagrees with `components.lock`, through `build/components/claude-seed.json`,
  which `tests/unit/test_seed_marketplace.py` keeps equal to the lock
  (`images/workspace/Dockerfile`). governance also gets a Python environment built by
  `build/components/governance.sh`.
- **process-knowledge-mcp.** No container or build script of its own at `main`, and it is not
  in the workspace image either. First start prepares its store:
  `images/init/rootfs/opt/bp/lib/firststart-stores/90-process-knowledge-collection.sh`.
- **Workspace roles not built yet.** The lock gives compliance (its `bpc` command and MCP
  server) and memory (its MCP server) the `workspace` role as well. At `main` the workspace
  image stages only the marketplace and the six plugins above (`images/workspace/Dockerfile`),
  so neither part is in it yet.
- **agent-economics and markdown-for-agents.** Locked, with no compose service, build script
  or service directory at `main`. The lock's `browser` role image (markdown-for-agents) has
  no `images/browser/` directory at `main`.

The plan for each component is in [docs/plan.md](plan.md); the design in
[docs/design.md](design.md).
