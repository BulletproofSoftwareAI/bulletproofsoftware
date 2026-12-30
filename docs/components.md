# The components of the stack

This page lists what `components.lock` pins on `main` for release 1.1.0, and where each component goes in the stack's images, so that each component's own README can
point here. `components.lock` stays the source: when it changes, this page is
out of date until it is changed too.

Check the pins themselves with:

```sh
python3 build/fetch_components.py --verify-only
```

It reads every pinned commit from its remote with `git ls-remote` and prints
`all 18 commits resolve`.

## Pins

"Role images" is the lock's `containers` list. "Default branch" says whether the
component's default branch (`main` for all of them) was at the pinned commit on 2026-11-28,
or on the date in the row when that pin moved later, from git ls-remote and the GitHub compare of the pinned commit with the
default branch. A component whose default branch is ahead still goes into the images at its
pin.

| Component | Repository | Pinned release | Commit | Role images | Default branch on 2026-11-28 |
|---|---|---|---|---|---|
| a2a-gateway | bulletproof-a2a-gateway | `v1.4.1` | `58fa32d` | python-services | at the pin (2026-12-21) |
| agent-economics | bulletproof-agent-economics | `v1.2.0` | `95a1157` | node-services | 2 commits ahead (2026-12-30) |
| authz-broker | bulletproof-authz-broker | `v0.5.0` | `5ef4282` | python-services | at the pin (2026-12-20) |
| compliance | bulletproof-compliance | `v0.4.2` | `4ef38fb` | python-services, workspace | 2 commits ahead (2026-12-29) |
| conductor-dev | bulletproof-conductor-dev | `conductor-dev--v1.13.0` | `45104c2` | workspace | at the pin (2026-12-29) |
| conductor-kernel | bulletproof-conductor-kernel | `conductor-kernel--v0.7.1` | `0373c29` | workspace | at the pin (2026-12-29) |
| context-guard | bulletproof-context-guard | `context-guard--v3.10.1` | `c736935` | workspace | at the pin (2026-12-27) |
| docs-portal | bulletproof-docs-portal | `v0.2.11` | `58ccd7d` | python-services | 12 commits ahead (2026-12-30) |
| event-router | bulletproof-event-router | `v1.3.0` | `48202d3` | python-services | 4 commits ahead (2026-12-30) |
| governance | bulletproof-governance-plugin | `governance--v0.8.0` | `2b7c623` | workspace | at the pin (2026-12-29) |
| markdown-for-agents | bulletproof-markdown-for-agents | `v1.2.1` | `384e4ab` | browser (its own release image) | at the pin (2026-12-21) |
| marketplace | bulletproof-marketplace | no tag; `main` | `ccd383f` | workspace | at the pin (2026-12-29) |
| memory | bulletproof-memory | `v3.5.1` | `9c9705f` | workspace, node-services, python-services | 2 commits ahead (2026-12-30) |
| metrics-engine | bulletproof-metrics-engine | `v1.4.0` | `d3d963a` | python-services | 4 commits ahead (2026-12-30) |
| orchestrator | bulletproof-orchestrator | `bulletproof-orchestrator--v0.3.0` | `b5556ed` | workspace | at the pin |
| process-knowledge-mcp | bulletproof-process-knowledge-mcp | `v1.0.7` | `0baeea1` | workspace | 2 commits ahead |
| runtime-security | bulletproof-runtime-security | `v2.1.0` | `ae6be88` | python-services | at the pin (2026-12-22) |
| validation-gate | bulletproof-validation-gate | `validation-gate--v0.5.0` | `934dec1` | workspace | 4 commits ahead (2026-12-22) |

All repositories are under the `BulletproofSoftwareAI` organisation. codehardener is not in
this table: it ships as its own `codehardener-*` stack ([README](../README.md)).

## How each one runs at `main`

- **Services with a container of their own.** `compose.yaml` has a service, named after the
  component, for a2a-gateway, authz-broker, event-router, runtime-security, metrics-engine,
  compliance and docs-portal (all from the `python-services` image) and for memory (from `node-services`,
  with `memory-setup` from the same image and `memory-dashboard` from `python-services`) and for
  agent-economics (from `node-services`, with `economics-setup` from the same image).
  Each has a build script `build/components/<name>.sh` (memory's dashboard has
  `build/components/memory-dashboard.sh`) and a service directory under
  `images/<image>/rootfs/opt/bp/services/`. The front door
  (`images/front/rootfs/etc/caddy/Caddyfile`) routes paths under `/api/<component>/` for
  a2a-gateway (its keyed routes only), event-router,
  runtime-security, metrics-engine and
  compliance (`readyz` and `v1/summary` only), and, since the owner's ruling W12, three full
  views inside the frame: the memory dashboard at `/memory/*`, compliance's portal at
  `/compliance/*` and docs-portal at `/docs/*` (`/docs/`, `/docs/healthz` and `/docs/p/*`).
  Since the owner's decision DEC-17 (2026-12-17), authz-broker's operator console, read-only:
  its page and its API under `/authz/` (the console sends every call under the prefix with the
  suite's cookie and the broker's read-only console token; docs/trust.md). That uses the
  broker's `AAB_CONSOLE_BASE_PATH` and `AAB_CONSOLE_CREDENTIALS`, which the pinned v0.5.0 has.
  Which of those routes need the admin's session is in [docs/trust.md](trust.md).
- **markdown-for-agents (G6).** A compose service of its own, `markdown-for-agents`, that is
  not built here: the lock's `browser` role is the component's own released image,
  `ghcr.io/bulletproofsoftwareai/bulletproof-markdown-for-agents:1.2.1`, pinned by digest in
  `compose.yaml`; there is no `images/browser/` directory and no build script. It runs as the
  image's user (1002:1002) with the injection envelope on, no trusted host, and document
  conversion, the browser (Playwright) and the classifier off. It is the converter of
  a2a-gateway's page-read route (since v1.4.0, `POST /api/v1/web/read`; pinned at v1.4.1): a2a-gateway hands each read
  to the authz broker's web adapter (aab.pep.web, from authz-broker at the pinned commit,
  copied into a2a-gateway's environment by `build/components/a2a-gateway.sh`), which asks the
  broker for `web.read:get` on the page's host and fetches the page through the converter.
  It is on the internal network `web` with a2a-gateway, and on the internal network
  `web-health` with the home app, which reads its `/health` for the System light "Page
  converter" (green only while the envelope is on and no host is trusted): it has no route out
  in this release, so a read of an outside page fails (502) until it is given one, and nothing
  routes to it from the front door.
- **Claude Code plugins in the workspace image.** conductor-kernel, conductor-dev,
  context-guard, governance, orchestrator, validation-gate and bulletproof-compliance are the
  seven plugins of the `bulletproof` marketplace (the marketplace component). The marketplace
  lists bulletproof-compliance as a `git-subdir` source: the `plugin/` directory of the
  compliance component, at compliance's own release tag (`v0.4.2`; plugin.json spells
  the version `0.4.2`). `build/stage_component.py` exports
  the paths listed in `build/components/<name>.files`, and `build/seed_marketplace.py`
  writes `/opt/bp/claude-seed` from them; it refuses a staged commit, plugin manifest or
  catalogue that disagrees with `components.lock`, through `build/components/claude-seed.json`,
  which `tests/unit/test_seed_marketplace.py` keeps equal to the lock
  (`images/workspace/Dockerfile`). governance also gets a Python environment built by
  `build/components/governance.sh`.
- **process-knowledge-mcp.** No container or build script of its own at `main`, and it is not
  in the workspace image either. First start prepares its store:
  `images/init/rootfs/opt/bp/lib/firststart-stores/90-process-knowledge-collection.sh`.
- **Workspace roles.** The lock gives compliance (its `bpc` command and MCP server) and
  memory (its MCP server) the `workspace` role as well. memory's is built (F3, 2026-11-30), but
  not inside the workspace image: memory's server runs in its own `memory-mcp` container
  (-node-services), and the workspace image carries only `/opt/bp/libexec/bp-memory-mcp`, the
  stdio command that connects to it through memory-mcp's gateway with bp's token. It is the
  one entry of the managed `allowedMcpServers` ([docs/trust.md](trust.md), "F3"). compliance's
  `bpc` command is in the workspace image, in an environment of its own (`/opt/bp/compliance/venv`,
  built by `build/components/compliance.sh` with `client`: the same commit and package versions as
  bpcd, without the server's packages). `/usr/local/bin/bpc` is a link to it, so `bpc report` and
  `bpc dossier` work in the terminal and for the conductor without a download. The plugin brings a
  launcher of its own, which would fetch `bpc` from github.com, and the terminal's egress refuses
  that: at every start of the terminal `/opt/bp/libexec/bp-bpc-link` links the launcher's directory
  to the image's `bpc`. What the image does not have: the optional `tsa` package, so `bpc verify`
  reports RFC 3161 timestamps as not checked. A dossier made in the terminal is only as trustworthy
  as the user who runs it: `bpc` is found through `BPC_BIN` or `PATH`, which that user (and Claude in
  the same terminal) can change, so verify the dossier on another machine with the public key.
  The plugin's hooks still record nothing: the compliance server's gateway admits only `front` and
  `bphome`, and the terminal holds no token for it. `/usr/local/bin/bpc-hook` keeps them quiet, and
  passes events on once a user has connected `bpc` to a server (`bpc connect`) or installed a `bpc`
  of their own.
  Its MCP server (`bpc mcp`) is not in `allowedMcpServers`, so it is blocked, as
  context-guard's is.
- **agent-economics.** Its API runs in its own container (-node-services) since 1.0.8, behind
  `economics-serve`, which takes one request, `POST /usage`. Its own dashboard is not in the
  image: the Economics page takes its place.

The plan for each component is in [docs/plan.md](plan.md); the design in
[docs/design.md](design.md).
