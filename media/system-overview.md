# bulletproofsoftware: System Overview Briefing

## Executive Summary

The **bulletproofsoftware** stack (Release one, `v1.0.0`, published on `2026-11-28`) provides a single Docker Compose execution model for the complete Bulletproof Software toolset. Delivered via public images on `ghcr.io` signed with `cosign` (incorporating `cosign.pub`), the platform installs and orchestrates memory, compliance, governance, event router, metrics, agent-to-agent gateway (`a2a-gateway`), authorization broker (`authz-broker`), runtime security, documentation services, and an embedded browser terminal running Claude Code with Bulletproof plugins.

The deployment exposes a single external entrance published strictly on `127.0.0.1:8080` (customizable via `BP_FRONT_PORT`). Access is secured by a single-admin authentication flow combining a minimum 12-character password with time-based one-time password (TOTP) multi-factor authentication. Internal components run in isolated containers named `bulletproofsoftware-*`. The system features native memory integration via Model Context Protocol (MCP), structured approval workflows for governance, embedded documentation management, and automated platform state and health monitoring.

---

## Detailed Analysis of Key Themes

### System Purpose and Architecture

The platform aggregates all core Bulletproof Software tools into a unified microservice stack defined by `compose.yaml`. The exact commit and version of every component compiled into the container images are pinned in `components.lock`. Architectural design and implementation details are documented in `docs/design.md` and `docs/plan.md`.

```
+-----------------------------------------------------------------------------------+
|                            Host Machine (127.0.0.1:8080)                          |
|                                                                                   |
|  +-----------------------------------------------------------------------------+  |
|  |                       bulletproofsoftware-front (Caddy)                     |  |
|  +-----------------------------------------------------------------------------+  |
|                                         |                                         |
|  +-----------------------------------------------------------------------------+  |
|  |                    bulletproofsoftware-bphome (Home App)                    |  |
|  +-----------------------------------------------------------------------------+  |
|         |                     |                     |                     |       |
|  +--------------+   +-------------------+   +---------------+   +--------------+  |
|  |   Memory     |   |    Compliance     |   | Documentation |   |   Terminal   |  |
|  |  Subsystem   |   |   (bpcd Portal)   |   |  (docs-portal)|   | (Workspace)  |  |
|  +--------------+   +-------------------+   +---------------+   +--------------+  |
|         |                     |                     |                     |       |
|  +-----------------------------------------------------------------------------+  |
|  |  Data & Support Services: Postgres, Qdrant, Valkey, event-router, metrics,  |  |
|  |  a2a-gateway, authz-broker, runtime-security, bulletproofsoftware-egress    |  |
|  +-----------------------------------------------------------------------------+  |
+-----------------------------------------------------------------------------------+
```

#### Container Layout and Infrastructure Services
The stack deploys each service into its own container within five designated Docker network address pools (`edge`, `internal`, `work`, `install`, and `agent`):

* **Front Door and Application Server**: The ingress is managed by two dedicated containers—`bulletproofsoftware-front` (running Caddy) and `bulletproofsoftware-bphome` (running the home application from the `python-services` image).
* **Execution Workspace**: `bulletproofsoftware-workspace` hosts the in-browser terminal using the `ghostty-web` engine. It runs bash as non-root user `bp` (UID `7400`) within the `/work` working directory. Outbound network traffic from the workspace container is restricted via `bulletproofsoftware-egress`, which whitelist-filters traffic to Anthropic hosts, Claude Code endpoints, and `pypi.org`. Git host network access is blocked in this release.
* **State Exporter**: `bulletproofsoftware-project-state` handles project state exporting from the workspace image environment.
* **Core Microservices**: Dedicated containers include `bulletproofsoftware-event-router` (running python-services), `bulletproofsoftware-metrics-engine`, `bulletproofsoftware-a2a-gateway`, `bulletproofsoftware-authz-broker`, and `bulletproofsoftware-runtime-security`.
* **Data Stores**: Data persistence is driven by containerized Postgres, Qdrant (which initializes the `process-knowledge` collection upon first start), and Valkey. Host-accessible ports for Postgres and Qdrant are disabled by default; when enabled via optional host-stores profiles, they bind to `127.0.0.1` while continuing to enforce authentication.
* **Initialization Containers**: One-shot execution containers `bulletproofsoftware-init` and `bulletproofsoftware-firststart` execute startup verification, database provisioning, and secret verification before exiting.

---

### Key Capabilities and Functional Modules

```
+-----------------------------------------------------------------------------------+
|                              Home Application UI                                  |
+--------------+---------------+---------------+------------------+-----------------+
|   Overview   |    Project    |    System     |     Terminal     |    Approvals    |
| (Memory panel| (Milestones,  | (Service status|  (Claude Code in |   (Governance   |
| read token)  | task counts)  |    lights)    |     browser)     |   decisions)    |
+--------------+---------------+---------------+------------------+-----------------+
|                       Framed Component Portals & Tools                            |
+------------------------------+----------------------------------+-----------------+
|      Memory Subsystem        |        Compliance Portal         |   Docs Portal   |
|  (/memory/ & MCP server)     |     (/compliance/ via bpcd)      |    (/docs/)     |
+------------------------------+----------------------------------+-----------------+
```

#### Home Interface and Integrated Views
The home application acts as an administrative dashboard behind single sign-in, delivering the following core views:

* **Overview**: Provides high-level operational status, including an embedded Memory panel that accesses the memory dashboard using an internal read-only token.
* **Project**: Tracks conductor execution details, including milestones, active steps, total task counts, system gates, and open decisions.
* **System**: Displays real-time operational status lights for every system container, installed component, and external dependency.
* **Terminal**: Embedded web browser shell executing Claude Code with pre-configured Bulletproof plugins.
* **Approvals**: Centralized governance decision interface displaying pending human-in-the-loop review items.

#### Component Integrations
* **Memory System**: Framed at `/memory/`. Claude Code connects natively to the memory engine through an integrated MCP server (`bulletproof-memory`) executing at path `/opt/bp/libexec/bp-memory-mcp`. The terminal container communicates exclusively via the `memory-mcp` gateway container using a stack-generated security token, constrained by system-managed setting `GOVERNANCE_POLICY_DIR`.
* **Compliance Portal**: Framed at `/compliance/` (powered by `bpcd`). It exposes API endpoints `/api/compliance/readyz` and `/api/compliance/v1/summary`. Step-up authentication requests within compliance share the administrator's primary TOTP authenticator entry.
* **Documentation Portal**: Framed at `/docs/`. The portal reads directly from `/work/docs/` to display artifacts produced during conductor runs, including compliance overviews, adversarial reviews, hardening reports, and retrospective documents.
* **Code Hardener**: Deploys as an independent container stack alongside the primary stack. Provisioned via `sh codehardener-setup.sh` (or `sh bulletproof-install.sh --add codehardener`), it bridges directly to both the terminal conductor and the home dashboard.

---

### Installation, Initialization, and Authentication Workflows

#### Deployment Commands
Deploying the release stack from source or container artifacts requires specific Compose commands using pinned environment configuration files:

```sh
# Development stack build and deployment
docker compose --env-file dev.env build
docker compose --env-file dev.env up -d --remove-orphans

# Standard release stack execution
docker compose --env-file images.lock up -d
```

#### Initial Setup Procedure
When accessing `http://localhost:8080` prior to setup completion, all requests route automatically to `/setup`. Startup monitoring presents a page titled **"Setting up BPS.ai"** that refreshes every 5 seconds until `bulletproofsoftware-firststart` completes. Once complete, the setup form titled **"Set up BPS.ai"** executes a two-step initialization process:

```
+-----------------------------------------------------------------------------------+
|                           Initial Setup Workflow (/setup)                         |
+-----------------------------------------------------------------------------------+
| Step 1: Admin Password & Ollama Endpoint Entry                                    |
|   - Provide admin password twice (minimum 12 characters; defaults rejected).       |
|   - Enter reachable Ollama URL (e.g., http://host.docker.internal:11434).         |
|   - System verifies connection and retrieves available models within 5 seconds.   |
+-----------------------------------------------------------------------------------+
                                         |
                                         v
+-----------------------------------------------------------------------------------+
| Step 2: MFA Provisioning, Model Selection & Finalization                          |
|   - Scan displayed QR code or copy text secret into authenticator app.            |
|   - Review missing required models (provides ollama pull <model> instructions).   |
|   - Select Judge model (or choose "None: the judge uses claude -p").             |
|   - Enter 6-digit TOTP code and submit via "Finish setup".                        |
+-----------------------------------------------------------------------------------+
```

The initial secret key and QR code are displayed exactly once. If the setup session encounters 5 incorrect codes or exceeds 10 minutes without completion, the setup session expires with the message `"Setup timed out. Start again."` or `"Setup was interrupted."`, requiring a total restart of the setup flow.

#### Authentication and Security Controls
* **Session Lifecycle**: Authenticated sessions persist for 12 hours. Session termination occurs immediately upon selecting **"Sign out"**.
* **Rate Limiting**: Entering incorrect credentials triggers the error `"That password or code is not right."` Experiencing 5 failed sign-in attempts within a 15-minute window locks authentication globally across the installation, yielding: `"Too many failed sign-ins. Try again in N minutes."`
* **Audit Logging**: Sign-ins, failed attempts, logouts, and governance approvals write immutable entries containing timestamp, event type, and client address to `audit.log` on the `bphome-data` volume and to `docker compose logs bphome`. Passwords and TOTP credentials are strictly excluded from logs.

---

### Configuration and Status Monitoring

#### Status Light Classifications
The System interface evaluates components and renders standard status states:
* **Healthy (Green)**: Component operational and fully functional.
* **Degraded (Amber)**: Component reachable but experiencing partial functionality issues (e.g., missing specific Ollama models, unauthenticated Claude Code session).
* **Down (Red)**: Installed component or service container failing health checks or failing to answer.
* **Not Installed (Grey)**: Optional component deliberately omitted during installation. Displays message: `"Not installed — add it with bulletproofproof-install.sh --add <tool>"`.

#### Ollama Integration Light Management
The System panel includes a dedicated status indicator for external Ollama instances. The home app polls the configured endpoint every 10 seconds.
* **Degraded Reasons**:
  * Unreachable endpoint within 5 seconds, connection refusal, or HTTP 404 response.
  * Absence of required models (explicitly listing required `ollama pull <model>` shell commands).
  * Address missing or specified as an invalid/prohibited address (such as loopback, link-local, or internal stack container addresses).

#### System Administrative CLI Operations

##### Updating the Ollama Endpoint
```sh
echo http://host.docker.internal:11434 | docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bphome-admin ollama-url
```

##### Performing Administrative Credential Reset
```sh
echo reset | docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bphome-admin reset
```
Executing the reset command removes `admin.json`, `totp-last-step`, and `login-failures.json` from the system data volume, immediately terminating all active sessions and redirecting incoming browser requests to `/setup`.

##### Disabling Optional Tools via Environment Settings
Optional microservices can be deactivated by populating `BP_TOOLS_NOT_INSTALLED` within a custom `tools.env` configuration file:
```env
BP_TOOLS_NOT_INSTALLED=memory,event-router
```
```sh
docker compose --env-file images.lock --env-file tools.env up -d
```

##### File Ingestion into Workspace
Projects are imported into the workspace container over standard input using tar:
```sh
tar -c myproject | docker compose --env-file images.lock exec -T -u 7400 workspace tar -x -C /work
```

---

### Administrative Maintenance Tasks

The platform provides standardized administrative utilities exposed via dedicated Compose runner profiles documented in `docs/backup.md`:

```
+-----------------------------------------------------------------------------------+
|                        Administrative Operations Matrix                           |
+-----------+-----------------------------------------------------------------------+
| Task      | Execution Command                                                     |
+-----------+-----------------------------------------------------------------------+
| Backup    | docker compose --env-file images.lock --profile tools run --rm backup |
| Export    | docker compose --env-file images.lock --profile tools run --rm -T \   |
|           |   archive get <filename> > <filename>                                 |
| Import    | docker compose --env-file images.lock --profile tools run --rm -T \   |
|           |   archive put <filename> < <filename>                                 |
| Restore   | BP_RESTORE_FILE=<filename> docker compose --env-file images.lock \    |
|           |   --profile tools run --rm restore                                    |
| Store-Sync| docker compose --env-file images.lock --profile tools run --rm \      |
|           |   restore-stores                                                      |
| Status    | docker compose --env-file images.lock exec -T bphome \                |
|           |   /opt/bp/libexec/bp status                                           |
| Doctor    | docker compose --env-file images.lock --profile tools run --rm doctor |
+-----------+-----------------------------------------------------------------------+
```

* **Backups**: The `backup` command packages all system configuration and internal store secrets into an unencrypted compressed archive matching the naming syntax `bp-<version>-<UTC time>.tar.zst` (e.g., `bp-1.4.0-20261118T110640Z.tar.zst`) stored directly inside the `backups` volume.
* **Restores**: Archives can only be restored into environments with entirely empty data volumes. The system explicitly halts and refuses restoration if existing target volumes contain data.
* **Health Validation**: The `bp status` command outputs single-line status descriptions per service (e.g., `postgres: green (ok: bp_health logged in and ran SELECT 1)`). The `doctor` container assesses host system memory allocations, volume mount integrity, and container resource limits.

---

### Known Limitations and Developmental Roadmap

#### Release Limits
* **Absence of Scheduler**: Release one does not ship with an active scheduling engine. Automated background maintenance workflows native to standalone memory deployments (e.g., consolidation, memory decay, and automated database backups typically managed via n8n) are omitted from this stack release.
* **Host Binding Restrictions for Ollama**: On Linux hosts, utilizing `host.docker.internal` requires binding host Ollama instances to accessible interfaces (`OLLAMA_HOST=0.0.0.0`) rather than loopback (`127.0.0.1`).
* **Strict Ingress Host Validation**: Internal UI frame security enforces strict host validation. Browsers must access the platform exclusively via `http://localhost:<port>`.

#### Developmental Roadmap
* **Immediate Next Features**: Integration of dedicated **PRD** and **Design** tools. Current menu items function as functional placeholders displaying fictional data tagged explicitly as `"Preview · sample data"`.
* **Release Two Capabilities**: Full release of the **Economics** suite, `markdown-for-agents` toolset, and the background system **scheduler** to re-enable automated memory maintenance tasks.

---

## Important Quotes with Context

### 1. Release Identification and Integrity
> "Release one, v1.0.0, was published on 2026-11-28."
> — *README, Header Section*

**Context**: Defines the exact version baseline and release timestamp of the software. Establishes that all container images hosted on `ghcr.io` are publicly accessible and cryptographically verified using `cosign` key `cosign.pub`.

### 2. Model Context Protocol (MCP) Integration
> "bulletproof-memory: /opt/bp/libexec/bp-memory-mcp - ✔ Connected"
> — *README, "What works today" Section*

**Context**: Direct terminal output generated by executing `claude mcp list` within the browser terminal environment. Confirms that Claude Code is connected to the internal memory subsystem via the designated binary path.

### 3. Authentication Enforcement
> "That password or code is not right."
> — *README, "Signing in" Section*

**Context**: The standardized, non-specific error message returned by the `/login` handler whenever an administrator enters an invalid password, incorrect TOTP code, or both, preventing user-enumeration attacks.

### 4. Authentication Rate Limiting
> "Too many failed sign-ins. Try again in N minutes."
> — *README, "Signing in" Section*

**Context**: The rate-limiting response returned by the home application after 5 consecutive failed authentication attempts within a 15-minute window. Applies globally across the single-host installation address.

### 5. Modular Tool Indicator
> "Not installed — add it with bulletproof-install.sh --add <tool>"
> — *README, "A tool that is not installed" Section*

**Context**: The explanatory text displayed on system lights and dashboard panels when an optional Bulletproof tool has been excluded from the current installation stack.

### 6. Administrative Reset Execution
> "bphome-admin: removed admin.json, totp-last-step, login-failures.json. Every session has ended. Open /setup to set up again."
> — *README, "Changing the Ollama address, and a lost authenticator" Section*

**Context**: Output message produced after piping `reset` into the `bphome-admin` administrative utility, confirming the total removal of existing administrator credentials and returning the stack to its initial `/setup` state.

---

## Actionable Insights

### Operational Deployment Checklist
* Verify that five distinct IP subnet pools are free within Docker's default address pool manager prior to launching setup (`edge`, `internal`, `work`, `install`, `agent`).
* When running on a Linux host, ensure local Ollama instances are started with `OLLAMA_HOST=0.0.0.0` before setting the endpoint address during configuration.
* Utilize `docker compose --env-file dev.env up -d --remove-orphans` when upgrading or reconfiguring development stacks to prune deprecated orphan containers (such as legacy `bulletproofsoftware-python-services` or pre-slice workspace containers).

### System Administration Protocols
* Perform administrative resetting of TOTP and password credentials by piping the text string `reset` directly to `/opt/bp/libexec/bphome-admin reset` inside the `bphome` container without introducing custom user flags (`-u`).
* Avoid modifying `images.lock` manually when managing system settings; declare optional component exclusions in a separate `tools.env` file using `BP_TOOLS_NOT_INSTALLED` and pass both files during Compose execution.
* Stream external code repositories into the working directory (`/work`) using piped `tar` commands under UID `7400` (`bp`), adhering to outbound egress network filters that restrict standard `git clone` connections.

### Backup and Disaster Recovery Rules
* Execute backups prior to system maintenance using the `--profile tools run --rm backup` runner. Ensure backup files (`bp-<version>-<UTC time>.tar.zst`) are securely extracted and encrypted off-host, as raw archives contain unencrypted internal secrets.
* Confirm target volume infrastructure is completely unpopulated prior to triggering `restore` and `restore-stores` operations, as recovery tools automatically refuse execution if existing data volumes contain pre-existing files.