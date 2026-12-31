# bulletproofsoftware: system overview

This briefing describes suite release **1.1.0**. It is the source text for the infographic and the slide deck beside it. The [README](../README.md) and [docs/install.md](../docs/install.md) have the full detail; where they differ from this page, they are right.

## In short

`bulletproofsoftware` installs the Bulletproof Software toolset from one `compose.yaml`: memory, compliance, governance, agent authorization, runtime security, documents, metrics, token economics, and a browser terminal with Claude Code and the Bulletproof plugins.

- One address: `http://localhost:8080`. By default only the front door is published, on `127.0.0.1`. `BP_FRONT_PORT` moves it.
- One admin, who signs in with a password of at least 12 characters and a code from an authenticator app.
- Five images of its own on ghcr.io, public and signed with cosign. No registry sign-in is needed.
- `components.lock` pins the exact release and commit of every component inside the images.

## What you need

- A 64-bit machine, amd64 or arm64.
- Docker with Compose, given 8 GB of memory, and eight free Docker networks.
- Ollama, at an address the containers can reach. It can run on the same machine or another one.
- An authenticator app on your phone.
- Your own Claude subscription, to sign in to Claude Code in the terminal.

Disk and memory use of the full stack have not been measured yet.

## The dashboard

The menu has eleven entries.

| Entry | What it is for |
|---|---|
| Overview | One row for each tool: what it is for, its light and one figure. |
| Conductor | Runs each project phase by phase, with gates between the phases. Some gates only advise. Tabs: Project, PRD, Design. |
| Memory | What your agents remember, by tier and by project. |
| Documentation | Every project's documents in one place, readable and exportable as PDF. |
| Approvals | The actions an agent may not take alone, waiting for your answer. |
| Compliance | Controls, the evidence behind them, and the gates waiting on people. |
| Agent authorization | Every decision an agent asks for, who has to approve it, and the signed ledger behind it. |
| AgentXDR | Watches what agent sessions do, for risky behavior. |
| Code hardener | Findings across every project, with a quality score. |
| Economics | The tokens used, and what they would have cost. |
| Stack | Tabs: Services, Terminal, Activity. |

AgentXDR and Code Hardener run as stacks of their own beside this one. Until you add them, their pages say "Not installed" and give the command that adds them.

### What the lights mean

On the Overview, a tool's light says whether it needs you: running and nothing needs you, waiting on you, needs a fix, or not installed or nothing to show yet.

On the Services page, every service has a light with a word next to it, so color is never the only signal:

- **Healthy**: the service answers its check.
- **Degraded**: it answers, and something it needs is missing. One line says what to do. Your own Ollama also shows Degraded, never Down, when it does not answer.
- **Down**: it is installed and does not answer.
- **Not installed**: you left this tool out. It does not count as a fault.

## From an idea to a build

1. **Write.** The PRD page holds what a project must do. Start from the template or import a Markdown file. Every save is a new version.
2. **Design.** The Design page holds how the project will do it: text and reference images. It shows which of the PRD's requirements the design does not name yet.
3. **Approve.** You approve one version. A later edit needs a new approval.
4. **Build.** The Conductor starts from the approved version, in the terminal.
5. **Follow.** The Project page shows the milestone, the step, task counts, gates and open decisions. It also shows a run that paused at its token cap.
6. **Read.** Documents the run writes into the project's `docs/` folder appear under Documentation.

## Who decides

- When the governance plugin asks for approval before an outward-facing action, such as an email or a published page, the request appears on the Approvals page. You approve or deny it. A request nobody answers is denied when it expires.
- Every agent invocation and page read through a2a-gateway needs a signed decision from authz-broker. No agent is registered in this release. The broker's console in the dashboard is read-only; changes are made with a command in its container.
- validation-gate checks Claude's claims that work is done. Its judge is a model from your own Ollama, or Claude Code on your own login.

## Token use

While Claude Code works in the dashboard's Terminal, its token counts reach the Economics page every five minutes. Only numbers, the model's name and hashed ids are sent: no text, no file name, no project name. Dollar figures are an estimate of what the tokens would have cost through the API. They are not a bill. Claude Code used outside this terminal is not counted.

## How it is built

- **Front door.** Caddy, in its own container, is the only service that publishes a port by default. The home app behind it handles setup, sign-in and the dashboard's pages.
- **Terminal.** Claude Code runs in the `workspace` container as an ordinary user. It reaches the internet only through an outbound proxy, which allows Claude Code's and Anthropic's hosts and `pypi.org`, and no git host.
- **Services.** Each runs in its own container: memory, memory-mcp, memory's dashboard, compliance, docs-portal, event-router, metrics-engine, a2a-gateway, authz-broker, runtime-security, agent-economics, markdown-for-agents and the Ollama relay.
- **Stores.** Postgres, Qdrant and Valkey sit on an internal network. An optional profile, off by default, publishes Postgres and Qdrant on `127.0.0.1`; both still ask for their credentials.
- **Networks.** Eight: edge, internal, work, install, agent, xdr, web and web-health.

## Install

[docs/install.md](../docs/install.md) has every step, with the checks of the files and the images. There are two ways.

The whole stack, from the folder with the release files:

```sh
docker compose --env-file images.lock up -d
```

Only the tools you want, from a checklist:

```sh
sh bulletproof-install.sh
```

Scripts can use `--tools a,b,c` or `--profile recommended|all`. `--add` and `--remove` change an install later. The checklist starts with the recommended set ticked. `--profile all` also leaves out four entries: the guard rules of bulletproof-core for Codex, LangGraph and the OpenAI Agents SDK, which you add by name, and Process knowledge, which cannot be installed yet.

Then open `http://localhost:8080`. Setup is one form in two steps:

1. An admin password, twice, and the address of your Ollama.
2. A QR code for your authenticator app, a choice of judge model, and the six-digit code.

The key is shown once. After 10 minutes or 5 wrong codes, setup starts again. After setup, open the Terminal, run `claude`, then `/login`.

## Day to day

| Task | Command |
|---|---|
| Print every light | `docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status` |
| Check volumes and memory | `docker compose --env-file images.lock --profile tools run --rm doctor` |
| Back up | `docker compose --env-file images.lock --profile tools run --rm backup` |

To put a project into `/work`, stream it in from the folder that holds it:

```sh
tar -c myproject | docker compose --env-file images.lock exec -T -u 7400 workspace tar -x -C /work
```

A backup holds every secret of the install and is not encrypted: keep it somewhere safe. A restore goes only into empty volumes. A session lasts 12 hours. Five failed sign-ins within 15 minutes lock sign-in for the whole install until the oldest of them is 15 minutes old.

## Limits in this release

- There is no scheduler yet, so memory's scheduled maintenance does not run. It comes with release two.
- `git clone` does not work in the terminal. Stream projects in with `tar`.
- The page-read route of a2a-gateway has no way out to the internet, so reading an outside page fails.
- Open the stack only as `http://localhost:<port>`.
- On Linux, an Ollama that listens only on `127.0.0.1` cannot be reached from the containers.
