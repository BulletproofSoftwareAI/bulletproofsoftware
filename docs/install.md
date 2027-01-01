# Install

This page takes you from nothing to the setup page of a release (plan Task 10.1). Each step shows the command, then what you see. A line in angle brackets, such as `<version>`, is yours to fill in. The examples use version `1.0.0`; use the version you download.

> [!warning] Not yet run end to end
> Release one, v1.0.0, was published on 2026-11-28, but this page has not yet been followed on a clean machine. Plan Task 10.2 does that on a clean Apple Silicon Mac and a clean Linux amd64 machine, word for word, and records what each step really prints. Until then, a "What you see" line that was not recorded from a real run says so. One more thing is not shown yet: `compose.yaml` names folders of the source tree for its own builds (`build:` and `additional_contexts`), and no `pull` or `up` has been run from a folder that holds only the three release files. Pulling and starting should not need those folders, but that is expected, not shown.

Release one installs as a Docker Compose stack, not one container (design Revision 2, [design.md](design.md)). The plan's single `docker run` line was written for one container that also held codehardener's scanner. The scanner is not in release one (Milestone 7 is release two). So there is no `docker run` line, and nothing for you to set: `docker compose` creates the named volumes, publishes the one port, `127.0.0.1:8080`, and applies the process limits that `compose.yaml` sets. `workspace`, where the agent runs, can have at most 2048 tasks (processes and their threads together), and `claude-install` at most 512 (`pids_limit`). The other services have none.

## Pick your tools

The release also carries `bulletproof-install.sh` and `catalog.json` (reset plan section 3). With them you install any one Bulletproof tool, any few of them, or all of them; the dashboard stack on the rest of this page is one of the tools. Download both into the same folder as `compose.yaml` and `images.lock`, check them as in step 1 (`grep -E '  (bulletproof-install\.sh|catalog\.json)$' SHA256SUMS | shasum -a 256 -c` prints `bulletproof-install.sh: OK` and `catalog.json: OK`), then:

```sh
sh bulletproof-install.sh
```

You see a numbered checklist, one line per tool, with the recommended set ticked: Conductor (kernel and dev), Governance, Validation gate, Context guard, Memory, Dashboard, Code Hardener and Compliance. Type numbers to tick or untick, then press Enter. Tools marked `coming soon` cannot be installed yet. Compliance installs as a Claude Code plugin; the plugin installs its `bpc` client the first time a session starts. The authorization broker (`authz-broker`) installs on its own only without the dashboard, which runs its own broker. On its own it needs [cosign](https://docs.sigstore.dev/cosign/system_config/installation/), which its install script uses to check the release image's signature; the script stops before any change without it. It runs in a compose project of its own, `bp-authz-broker-<id>` (the id is random, made by the first install that needs it and kept in `BP_HOME/home-id`, mode 0600), so it never takes over a broker you installed directly or another install home's broker. The install stops before any change when it cannot write that file, and `--remove authz-broker` changes nothing while the file is missing or the broker's `run/.env` records another `COMPOSE_PROJECT_NAME`. When the file is missing but a broker removed with its data kept still records its project in `run/.env`, the install stops instead of making a new id, and says how to write the old one back; `--dry-run` shows the same stop. When installing or removing another tool changes the broker's links while the file is missing, or names another id, the script still updates the broker's links block but does not restart it, and warns with how to put the id right and start it. AgentXDR's `compose.override.yaml`, which joins the broker's project network, is likewise left as it is, and AgentXDR is not restarted, while the id cannot be checked. Its link to the agent gateway is set up by hand for now; the install lists it under "Soft links to check", since it cannot see whether you did it, and says how: set `AAB_URL`, `AAB_NODE_ID` (the node id the broker's install prints on its `Node id:` line, also at the broker's `/.well-known/aab-node.json`) and `AAB_PEP_TOKEN` (the pep token in its `run/first-run-tokens`) in the gateway's `.env`, then recreate the gateway (`docker compose up -d` in its folder); with `AAB_URL` set and either of the others missing, the gateway refuses every invoke. When the broker is removed while the gateway's `.env` still sets `AAB_URL`, the script says the gateway keeps asking the broker that is gone and refuses invokes it cannot get a decision for, and how to restore service (add the broker back, or delete the three settings and recreate the gateway). A gateway and broker that the dashboard stack runs together are linked by the stack, so no missing link is reported for them. Its own link to AgentXDR, the hold check (`AAB_AGENTXDR_URL`), is wired by the script when AgentXDR is installed beside it; it holds riskier calls while AgentXDR cannot answer (see AgentXDR with the broker below). AgentXDR's link to it is wired by the script (below). Its install writes the broker's first-run tokens to `run/first-run-tokens` in its directory (mode 0600) instead of printing them; store them in your vault, then delete the file. AgentXDR does the same from 0.4.9: its install writes a new node's first-run tokens (collector and operator) to `run/first-run-tokens` in its own directory (mode 0600), so an install whose output goes to a log never carries them. `--remove authz-broker --purge` backs that file up with the broker's settings while it is still there. Without a terminal (a script, CI), name the tools instead:

```sh
sh bulletproof-install.sh --tools memory,governance --yes
sh bulletproof-install.sh --profile all --yes
sh bulletproof-install.sh --list
```

`--profile recommended --yes` installs that same ticked set. If the recommended set ever holds a tool marked `coming soon`, it stops with a message naming that tool and prints the `--tools` command that installs the rest of the set. With no options and no terminal, it stops at once and tells you to use `--tools` or `--profile` with `--yes`. `--dry-run` prints every command it would run and changes nothing.

How each tool installs:

- **Plugins** (Conductor, Governance, Validation gate, Context guard, Orchestrator, Compliance) are installed with `claude plugin install <plugin>@bulletproof`, from the Bulletproof marketplace (`claude plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace`, unless it is already configured). Picking conductor-dev also installs conductor-kernel, which it needs. Compliance's plugin (`bulletproof-compliance`) installs its `bpc` client the first time a Claude Code session starts, in the background; that needs Python 3.12 or newer, git, and network access to GitHub and the Python package index, and until it finishes the session start says the session is not recorded.
- **Services** are cloned from their own repository at the release the catalog names. Those releases come from the Bulletproof marketplace's service list (`catalog/services.json` in bulletproof-marketplace), the one place that says which release of each service is current; `catalog.json` carries a copy of its versions. The script then checks that the clone is the commit the catalog names, and runs the service's own install command or `docker compose` in `~/.bulletproof/tools/bp-<tool>` (`BP_HOME` moves `~/.bulletproof`). Any secret a service needs is written as a random value into that folder's `.env`, mode 0600. It is never printed.
- **The dashboard** is this stack, started with the two commands of step 2. While it is installed, it already runs memory, event-router, metrics-engine, a2a-gateway, runtime-security, docs-portal and agent-economics, so those are not installed a second time.
- **What you left out shows as Not installed.** The script writes `tools.env` beside `images.lock`, with `BP_TOOLS_NOT_INSTALLED` naming every tool you did not pick, and names it on each compose command it runs (`docker compose --env-file images.lock --env-file tools.env ...`). The dashboard shows those tools grey, Not installed, instead of asking them. That includes a tool the stack runs that you did not tick: its container still runs. `--add TOOL` and `--remove TOOL` keep the file current and restart the dashboard to read it; for a tool the stack runs, they change only whether it counts as installed. When the dashboard has no token for AgentXDR's alerts yet, such an `--add` also makes one and restarts AgentXDR (below); the question it asks says so. Code Hardener is never named, since the dashboard sees it by the key its pairing writes, and neither is a tool that is coming soon: nobody could pick it, and the stack may run it. The broker is named when you leave it out, but its light never turns grey: the stack's agent gateway needs it, so a broker that is down stays red. Name `tools.env` on your own compose commands too, or the dashboard counts every tool as installed.
- **Code Hardener** installs with `codehardener-setup.sh` (step 4). That script needs the stack, so picking Code Hardener also picks the dashboard. Download `codehardener-setup.sh` and `codehardener.bps.yaml` into the same folder first; the script checks for both before it changes anything.
- **The core for Codex, LangGraph and the OpenAI Agents SDK** (`core-codex`, `core-langgraph`, `core-openai-agents`) is off by default. Add an entry with `--add` or `--tools`, or tick it by its number in the checklist; `a` and `--profile all` leave it out. See [below](#the-core-in-codex-langgraph-and-the-openai-agents-sdk).
- **AgentXDR** installs on its own, with its release's `install.sh`, into `~/.bulletproof/tools/bp-agentxdr/run`. When the dashboard is installed too (or picked in the same run), the script first writes `compose.override.yaml` there from `agentxdr.bps.yaml`, which joins AgentXDR to the stack's internal `xdr` network so the dashboard's AgentXDR light can read its health; the dashboard starts first, so that network exists. Once both run, the script also gives the dashboard a read-only token for AgentXDR's alerts, unless it holds one, and restarts AgentXDR; if that fails, the install still succeeds and says so in one line ([dashboard.md](dashboard.md), "AgentXDR's alerts", has the steps by hand). The network is the one of the stack's Compose project as the dashboard's own commands resolve it (`docker compose --env-file <your images.lock or BP_STACK_ENV_FILE> --env-file tools.env config`): the script takes the `xdr` network's name from that config, so a `COMPOSE_PROJECT_NAME` in that env file or in your shell counts. It also reads that env file when it looks for a stack you started by hand. If AgentXDR's own install fails after the file was written, the script puts the file back as it was and, if the install had started a container, recreates it without the file, so nothing is left on the stack's network. Download `agentxdr.bps.yaml` into the same folder as `images.lock` first; the script checks for it before it changes anything. A later `--add dashboard` writes the file and restarts AgentXDR (`docker compose up -d` in its folder); `--remove dashboard` removes it and restarts AgentXDR before the stack goes. Without the dashboard the file is not there, and AgentXDR runs alone. While AgentXDR is joined, `tools.env` also holds `BP_TOOLS_JOINED=agentxdr`: the dashboard asks AgentXDR only then, so a `tools.env` of your own without that line shows it Not installed. A `compose.override.yaml` you wrote yourself in that folder is left as it is, and so is an override of yours under another name Compose loads (`compose.override.yml`, `docker-compose.override.yml` or `.yaml`): beside it none is written, and on `--remove dashboard` only the one the script wrote is removed. If you add an override under another name after the script wrote its own, the next run removes the script's file (Compose merges only one), says so, and restarts AgentXDR with yours. With an override of yours in place, `BP_TOOLS_JOINED` names AgentXDR only when the folder's effective `docker compose config` puts it on the stack's `xdr` network, which your file can do itself.
- **AgentXDR with the broker installed on its own** (without the dashboard) are wired together, in either order or in one run. The broker installs first. Once both are running, the script asks the broker for two tokens with its own command line, in the broker's compose project: `docker compose -f .../compose.yaml -p bp-authz-broker-<id> exec -T authz-broker aab-entrypoint token create agentxdr-feed-<id> --roles auditor` for the decision feed, and `agentxdr-contain-<id> --roles responder` for containment (freeze and unfreeze). It writes them as `AGENTXDR_BROKER_TOKEN` and `AGENTXDR_BROKER_CONTAIN_TOKEN` into the links block of AgentXDR's `run/.env` (mode 0600), with `AGENTXDR_BROKER_URL=http://authz-broker:8440`. It prints the names and never the tokens. Then it restarts the broker, so the broker loads the tokens, and then AgentXDR. AgentXDR reaches the broker by name because the script's `compose.override.yaml` in AgentXDR's `run` folder joins it to the broker's project network, `bp-authz-broker-<id>_default`, as an external network; nothing new is published. AgentXDR stays in shadow mode, so containment records `not_acted` until you set `AGENTXDR_MODE=enforce` in its `run/.env` (outside the links block) and recreate it (`docker compose up -d` in that folder); the install says so. Name the mode in that one place only: since 0.5.0 AgentXDR does not start when two places (`run/.env`, `compose.override.yaml`, your shell) name different modes. The script itself never passes on a mode from your shell. The link goes both ways: the script also asks AgentXDR, in its own compose project, for an `ingest` token for the broker's hold check (`docker compose exec -T agentxdr agentxdr token create --name authz-broker-hold-<id> --role ingest`, through a `sh -c` wrapper that keeps only the token line) and writes it as `AAB_AGENTXDR_TOKEN`, with `AAB_AGENTXDR_URL=http://agentxdr:8701`, into the links block of the broker's `run/.env` (mode 0600); AgentXDR restarts to load it and the broker is recreated to read it. The broker then asks AgentXDR to check each call before it answers (`POST /v1/check`): in `enforce` mode AgentXDR holds unlabeled, irreversible and financial calls and exfiltration for a verdict, which is what lets its `contain-exfiltration` playbook act. Whenever AgentXDR cannot answer (stopped, restarting or being upgraded), in either mode, the broker holds unlabeled, irreversible and financial calls and lets `read_only` and `reversible` calls through (the broker's docs/OPERATIONS.md, "AgentXDR hold check"). Before it changes anything, the script checks that the one of the two installed before the run is running whenever the run has work for the link (installing the other, a token not made yet, or AgentXDR's `compose.override.yaml` not up to date): the broker, which makes AgentXDR's tokens and whose network AgentXDR joins, and AgentXDR, which makes the hold token. One that is stopped, or taken down with `docker compose down` (which also removes the network AgentXDR joins), stops the run there, with the command that starts it (`docker compose -p <project> up -d <service>` in its `run` folder); so does `--remove dashboard`, which links the two again, when the broker is not running. The script never starts a tool you stopped: when a tool installed before the run is not running and its settings, its `compose.override.yaml` or the stack's `tools.env` change, it writes them, leaves the tool stopped, and says how to start it. A dry run stops the same way. When AgentXDR does not start again joined to the broker's network, the script puts its `compose.override.yaml` back as it was and stops; running the same `--add` again, even with every token already made, writes the file and starts AgentXDR again. `--remove agentxdr` takes both settings out of the broker's block and recreates the broker, keeping the token's value in `BP_HOME/minted/authz-broker/agentxdr/` for the way back like the others; `--remove agentxdr --purge` deletes AgentXDR's tokens with its data, so none is kept and the next install asks the new AgentXDR for a new one. A broker removed with its data kept loses that token from the links block of its kept `run/.env` too (the purge names the setting, never the value), so adding it back beside the new AgentXDR asks for a new one instead of keeping one AgentXDR no longer accepts. A token the block already holds is kept, so running the script again asks for none. The script never revokes a broker token (since 0.5.0 the broker has `aab token revoke`, an operator action that needs a step-up: the operator's own token re-entered and a typed reason) and the broker refuses a name it already has. So when the block loses a token, the next run stops, before it changes anything else, and names the token. Remove that token from the broker's tokens file, or put the value back in the block, then run the same command again. `--remove` of either one names the two tokens the broker keeps. `--remove authz-broker` restarts AgentXDR off the broker's network first, and AgentXDR loses the tokens from its block. A token is never just dropped, though: when one leaves the block while the broker keeps it, the script first moves its value to `BP_HOME/minted/agentxdr/authz-broker/<setting>` (folders mode 0700, each file mode 0600; the value is never printed). Adding the broker back puts the kept values back in the block, restarts the broker and then AgentXDR, and asks the broker for no token, so it never stops at a name the broker already has. `--remove authz-broker --purge` deletes the broker's data, so the tokens it made no longer work: it keeps none and deletes the ones kept before, and says so; the next install asks the new broker for two new tokens. That includes the two still in the links block of an AgentXDR removed with its data kept: the purge takes them out of its kept `run/.env`, naming the settings and never the values, so adding AgentXDR back beside a new broker asks it for two new tokens instead of keeping ones it refuses. `--remove agentxdr --purge` keeps them while the broker is still installed, because the broker still holds them: it first moves there the ones AgentXDR's block still holds, and says so. Installing AgentXDR beside that broker again then puts them back and asks for none, and `--remove authz-broker --purge` discards them. A broker removed with its data kept still holds them too, so `--remove agentxdr --purge` keeps them then as well and says so; delete AgentXDR's folder under `BP_HOME/minted` only once that broker's data is gone. With the dashboard installed, the broker is the stack's own, and the script does not wire AgentXDR to it: the install says so (`agentxdr is not wired to authz-broker, which runs inside the dashboard stack`). Adding the dashboard beside a broker installed on its own keeps AgentXDR's two tokens the same way, and removing the dashboard puts them back and rewrites AgentXDR's `compose.override.yaml` to join that broker's project network again, restarting AgentXDR once the broker has loaded the tokens. Should that restart fail, the file is put back and the message says to run `--add agentxdr`, which retries it.

Tools that work together are wired only when both are installed. For example, metrics-engine, AgentXDR, a2a-gateway and agent-economics get event-router's address and token in their own `.env`, inside a block the script owns. If one of the two is missing, a feature is turned off and the install still succeeds. The script prints each missing link, for example `metrics-engine without event-router: metrics-engine takes pushed events only (pull ingest off)`. On Linux, a tool reaches the other through `host.docker.internal` only if that tool's compose file maps that name.

Add or remove a tool later:

```sh
sh bulletproof-install.sh --add agentxdr
sh bulletproof-install.sh --remove agentxdr
```

`--add` installs the tool, re-wires its links, and restarts any neighbour whose links changed. `--add` of a tool that is already installed sets it up again, so the line the dashboard shows for a tool it does not see always does something: with the dashboard installed, it brings `tools.env` up to date and starts the stack with it (`docker compose ... up -d`, which recreates only what changed), and for Code Hardener it runs `codehardener-setup.sh` again, which keeps what works. Without the dashboard, any other tool that is already installed is left as it is. On a stack you started by hand as in step 2, the script finds it running (by its compose project, `bulletproofsoftware`) and counts it as installed, with every tool it runs, instead of pulling and starting it a second way. `--remove` takes a backup first, and a failed backup removes nothing. The backup depends on the kind of tool:

- for the dashboard, the stack's own `--profile tools run --rm backup` (below). With `--purge`, which deletes the backups volume too, the archive is first copied out into `~/.bulletproof/backups/dashboard-<time>/` with `archive get`;
- for a service, a copy of each of its own volumes and of each `.env` in its folder (the secrets its data needs; mode 0600) into `~/.bulletproof/backups/<tool>-<time>/`;
- for a plugin, its data folder.

It then removes the tool and keeps its data and its `.env` (add `--purge` to delete them after the backup), then un-wires its neighbours. It refuses to remove a tool that another installed tool needs.

A service's install records the Docker Compose project it runs in in `~/.bulletproof/projects/<tool>`, mode 0600: the one Compose itself resolves from the service's own files (the `name:` that `docker compose config` prints in its folder, with `COMPOSE_PROJECT_NAME` unset), so a `compose.override.yaml` of yours that names another project counts. `--add`, `--remove` and every restart the script does name that project, whatever `COMPOSE_PROJECT_NAME` is set to then, so a name meant for the stack never moves a service. When `docker compose config` fails, `--remove` changes nothing and says so. `--remove` without `--purge` keeps the record with the service's data, and a later `--add` starts the service again in that project, with its kept volumes; `--remove --purge` deletes the record with the volumes. A service installed before that record existed may run in a project named by the `COMPOSE_PROJECT_NAME` of its install, so the script asks Docker which project that service's containers are in (by the folder Compose started them from), uses it, and records it. When it finds no container, or containers of more than one project, `--remove` changes nothing and says so: write the right project's name into that file and run it again. A restart in that case runs with the service's own project only when no container of its folder exists. An `--add` of a service whose folder an older install left (removed with its data kept, before the record existed) asks Docker the same way, and, with no container left, which project holds the volumes its compose file names; it starts the service in that project, with its kept data, and records it. When those volumes are in more than one project, or Docker cannot say, the install is not started: write the right project's name into that file and run it again.

## The core in Codex, LangGraph and the OpenAI Agents SDK

The Claude Code plugins check what an agent is about to do. `bulletproof-core` makes the same checks in three other tools, one entry each. All three are off by default: they are in neither the recommended set nor `all`, and you add each by name or tick it in the checklist.

The script downloads one wheel from the [core's release](https://github.com/BulletproofSoftwareAI/bulletproof-core/releases) that this suite version names, and uses it only if its SHA-256 is the one in `catalog.json`.

### Codex

```sh
sh bulletproof-install.sh --add core-codex
```

It needs Python 3.9 or newer as `python3`, and a Codex folder (`~/.codex`, or the one `CODEX_HOME` names). It unpacks the wheel into `~/.bulletproof/tools/bp-core-codex` and adds three hooks at the end of Codex's `hooks.json`: `destructive_action_guard`, `self_kill_guard` and `credential_write_guard`. Your own hooks stay, in their order, and the file is first copied to `~/.bulletproof/backups/core-codex-<time>/`. If the file is not valid JSON, the script stops and changes nothing. If another program saves the file while the script edits it, the script stops and leaves that version; a save in the last instant before the script writes can still be lost, so close Codex first. If that folder already holds files the script did not put there, it stops too. It does not edit `config.toml`.

**The hooks do nothing until you do three things:**

1. In `config.toml`, under `[features]`, set `unified_exec_tty = false`. With it on, commands typed into an open terminal reach no hook.
2. Start `codex`, open `/hooks` and trust the Bulletproof hooks. Codex skips a hook you have not trusted, without a warning.
3. In each project, run the check the script prints. Count on the hooks only where it says `codex: protected`. The check runs on macOS only for now.

Limits:

- The hooks see shell commands and `apply_patch`. `credential_write_guard` reads patches only, not a file written with a shell command.
- When a hook fails or takes longer than 60 seconds, Codex runs the command. That includes the case where the `python3` it was installed with is gone.
- Codex cannot ask you to confirm from a hook, so what would be a question in Claude Code is a refusal here.
- Someone who starts Codex with other settings (`-c`, `--profile`, another `CODEX_HOME`) can switch the hooks off.
- The hooks file belongs to one Codex folder. A second one needs its own hooks, which this script does not add.

### LangGraph and the OpenAI Agents SDK

Your program is your own code, so the script does not change it. It installs the package into the Python that runs your program and prints the lines to add. Name that Python by its full path; without it the script stops and changes nothing.

```sh
BP_CORE_PYTHON=/path/to/venv/bin/python sh bulletproof-install.sh --add core-langgraph
BP_CORE_PYTHON=/path/to/venv/bin/python sh bulletproof-install.sh --add core-openai-agents
```

For LangGraph, with your own tools' names:

```python
from bulletproof_core.adapters.langgraph import BulletproofMiddleware
guard = BulletproofMiddleware(["destructive_action_guard"], {"your_shell_tool": "shell"})
agent = create_agent(model, tools, middleware=[guard])  # after any other middleware
```

For the Agents SDK:

```python
from bulletproof_core.adapters.openai_agents import protect
agent = protect(agent, ["destructive_action_guard"], category_map={"your_shell_tool": "shell"})
```

Limits:

- **Nothing is checked until those lines are in your program.** The script cannot tell whether they are.
- A tool you do not list is not checked by the shell and file policies.
- The policies read the arguments `command`, `file_path` and `content`. If yours has another name, say so with `input_map`, for example `input_map={"your_shell_tool": {"command": "cmd"}}`; otherwise the call passes.
- Call `protect` on the finished agent, and again after each change to it.
- Each entry covers one Python. If that Python already finds another version of `bulletproof-core`, also one from `pip install --user`, the script stops and changes nothing. It does not see a copy that only your program's own settings add, such as a `PYTHONPATH` set where the program starts.

### Remove it

`--remove core-codex` backs up `hooks.json` again and takes out the group of hooks the script added, if it is still exactly as the script wrote it. A group you wrote or changed stays in the file, but the script it runs is removed, so take that one out yourself; the script names this when it sees it. The file itself stays, with `{}` in it when nothing else is left. If you added hooks after them, trust those again in `/hooks`: Codex ties trust to a hook's place in the file. Your `config.toml` stays as it is, with the setting from step 1. `--remove core-langgraph` and `--remove core-openai-agents` uninstall the package, unless it was there before or the other entry uses it. Take the lines out of your program first, because the import fails afterwards. Files of your own in the tool's folder under `~/.bulletproof/tools` stay, and so does that folder then.

## What you need

- **A 64-bit machine**, linux/amd64 or linux/arm64 (an Apple Silicon Mac runs the arm64 images). The images exist for those two platforms only.
- **Docker with Compose**, given **8 GB of memory** (design Decision 3). On a Mac that is Docker Desktop's Settings, Resources, Memory. `bp doctor` (below) warns when Docker offers less than 7.2 GiB, because a Docker set to 8 GB reports a little under 8 GiB. The measurements ran on Docker Desktop with Engine 29.9.3 and Compose 5.7.0 (arm64), and on Ubuntu with Engine 29.4.2 and Compose 5.1.3 (amd64). No minimum version has been established.
- **Disk:** the images of the last stack measured took 1.6 GB unpacked. The full stack needs more, plus your data. The full figure is not measured yet ("Measured minimums", below).
- **Eight free Docker networks.** The stack makes eight networks (edge, internal, work, install, agent, xdr, web and web-health) from Docker's default address pools. If Docker has none left, `up` stops with `all predefined address pools have been fully subnetted`. `bulletproof-install.sh` checks this before it installs anything. It counts the networks the run's new compose projects create (catalog `compose.networks`: each project's default network plus the ones its compose files declare, an upper bound; nine for the dashboard, one for most services). It then makes that many throwaway networks, `bp-preflight-<run>-<n>` (labelled `com.bulletproofsoftware.preflight=<run>`, where `<run>` is its process id and 4 random bytes), and removes them all again, also when it stops or gets a hangup, Ctrl-C, quit or terminate signal. Only `kill -9` leaves them, and `docker network rm $(docker network ls -q --filter label=com.bulletproofsoftware.preflight)` removes them then. `docker info` cannot tell it, since Docker Desktop reports no default address pools. When Docker runs out, the script stops before any change, says how many networks the run needs, and points to `docker network ls` and `docker network prune` (which removes the networks no container uses). A dry run only says what it would check.
- **No GitHub account and no registry login.** The release files and the five images on ghcr.io are public, so nothing on this page signs in to GitHub or to the registry.
- **cosign**, only if you check the images' signatures (step 1). The check below was run with cosign 3.1.4.
- **An authenticator app on your phone**, for the second step of setup.
- **Ollama**, reachable from this computer, with the model below, and any model you want validation-gate's judge to use. It can run on this machine or another.

## 1. Get the release files

Make an empty folder for the install and go into it. The folder name does not matter: the stack's name is `bulletproofsoftware`, set in `compose.yaml`.

```sh
mkdir bulletproofsoftware && cd bulletproofsoftware
```

This prints nothing. Then open the release on GitHub, under https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases. Under "Assets", download three files into the folder: `compose.yaml`, `images.lock` and `SHA256SUMS`. No sign-in is needed. Then check the two you will run:

```sh
grep -E '  (compose\.yaml|images\.lock)$' SHA256SUMS | shasum -a 256 -c
```

You see:

```
compose.yaml: OK
images.lock: OK
```

On Linux without `shasum`, use `sha256sum -c` in its place. The output is the same. A line that ends in `FAILED` means the file is not the release's. Download it again and do not go on until both say `OK`.

`images.lock` names each of the stack's own images by its digest (`ghcr.io/...@sha256:...`), so what runs is exactly what was released. A tag cannot be moved under you.

To check that those images are the ones the release signed, download `cosign.pub` from the same release into the folder too, and run:

```sh
for i in $(grep -o 'ghcr\.io/[^[:space:]]*' images.lock); do cosign verify --key cosign.pub "$i" > /dev/null 2>&1 && echo "${i%%@*}: verified" || echo "${i%%@*}: FAILED"; done
```

You see one line per image, for example:

```
ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-init: verified
```

and the same for `python-services`, `node-services`, `workspace` and `front`. A line that ends in `FAILED` means that image's signature does not match the release's key (or cosign could not reach the registry); do not go on.

## 2. Start the stack

```sh
docker compose --env-file images.lock pull
```

Compose shows each image as it downloads. When it returns, each image's line says `Pulled`. The images are public, so `pull` needs no login. A line that says `denied` means Docker sent a stored login for ghcr.io that the registry refused (an expired or revoked token, for example): run `docker logout ghcr.io` and pull again.

```sh
docker compose --env-file images.lock up -d
```

Compose prints a line for each network, volume and container it creates, for example `Container bulletproofsoftware-front Started`, and returns once the front door is up. First start may still be running then. The exact lines of a first install have not been recorded yet (Task 10.2 records them). The [README](../README.md#development) shows the lines of a stack that is already running.

Always pass `--env-file images.lock`. Without it, compose stops with an error that ends `use --env-file images.lock for a release or --env-file dev.env for a local build`, and pulls nothing by a tag.

## 3. Open the page

Open http://localhost:8080 in a browser on this computer. Until setup is complete, every address there leads to `/setup`. While first start runs, the page is headed "Setting up BPS.ai" and reloads itself every 5 seconds. When first start is done, the page is headed "Set up BPS.ai" and shows the form. The README's [What you see at first start](../README.md#what-you-see-at-first-start), [Setting up](../README.md#setting-up) and [Signing in](../README.md#signing-in) describe every page and message.

Only this computer can open it: the stack publishes its one port on `127.0.0.1` and nowhere else. To use another port, set `BP_FRONT_PORT` ("Your own settings", next).

## 4. Code Hardener (optional)

Code Hardener scans code for security and quality problems. It runs beside the stack, as its own Docker Compose project. The conductor's hardening step and the dashboard's Code Hardener page use it once it is connected. Without it, the conductor's hardening step stops with a message that Code Hardener is not reachable, and the Code Hardener page says "Not installed", with the command that adds it.

From the same release, download two more files into the install folder: `codehardener-setup.sh` and `codehardener.bps.yaml`. Check them as in step 1:

```sh
grep -E '  (codehardener-setup\.sh|codehardener\.bps\.yaml)$' SHA256SUMS | shasum -a 256 -c
```

You see `codehardener-setup.sh: OK` and `codehardener.bps.yaml: OK`. Then, with the stack running:

```sh
sh codehardener-setup.sh
```

`sh bulletproof-install.sh --add codehardener`, the line the Code Hardener page shows, does the same. It asks before it changes anything (`--yes` answers for you, and is needed without a terminal), checks that both files are in the folder, then runs `codehardener-setup.sh`. On a stack you started by hand as in step 2, it first counts that stack as installed, with every tool it runs, and does not pull its images again. Its last step, `docker compose --env-file images.lock --env-file tools.env up -d`, recreates only the dashboard's home app, so that it reads the new `tools.env`.

Either way, the setup downloads Code Hardener 0.2.2's source release from GitHub and checks it against the digest written in the script. It writes Code Hardener's own settings file, `codehardener-0.2.2/.env`, with random passwords (mode 0600, never printed). It starts Code Hardener, applies its database migrations, and connects it to the stack. The first run pulls Code Hardener's scanner image, about 12 GB. Each step prints one `codehardener-setup:` line, and the last ones read:

```
codehardener-pair: made workspace/codehardener-api-key (projects:read, projects:write, scans:read, scans:write, findings:read, reports:read, reports:write)
codehardener-pair: made bphome/codehardener-read-key (projects:read, scans:read, scans:write, findings:read, reports:read, dashboard:read)
codehardener-pair: paired: the terminal and the BPS Code Hardener page can reach http://codehardener:4000
codehardener-setup: done: in the Terminal, type exit and press Reconnect; the conductor's hardening step and the Code Hardener page use it
```

On a later run, the two `made` lines read `kept ... (it still works)`. If the dashboard's line says instead that the right to start scans could not be checked, Code Hardener gave no clear answer, for example because it was busy: run the setup again later. What it sets up:

- **Nothing listens on your machine.** Code Hardener publishes no port. The stack reaches it inside Docker as `http://codehardener:4000`.
- **It reads your projects, read-only.** Code Hardener sees the Terminal's `/work` folder, so a project at `/work/<name>` is scanned as `file:///host-code/<name>`.
- **Two keys.** The Terminal gets a key that can create projects and scans and read findings and reports. The dashboard gets a key that reads projects, scans, findings and reports and can start scans. Code Hardener has one permission for every change to a scan, so the same key could also cancel a scan or run one again; the dashboard itself only starts scans. It cannot change projects, findings or reports. If you installed Code Hardener before the dashboard could start scans, run `sh codehardener-setup.sh` again: it replaces the dashboard's old key and keeps the rest. Neither key can create other keys.
- **Your code is not sent to an AI model.** The conductor creates its projects with Code Hardener's LLM consent set to `denied`. Code Hardener's own scanners still run.
- **It has no way out.** Code Hardener's own network has no route to the internet, so nothing in the Terminal can use it to reach a site the stack's egress list does not allow. It scans the projects in `/work` only: not a remote repository or an outside web address. Its scanners use the vulnerability data in its images, which is as new as the images you pulled.

**If the setup says the database has none of its basic tables:** an earlier run failed while Code Hardener's database started for the first time, for example because it could not read its files. The database makes these tables on its first start only, so running the setup again does not help. The setup deletes nothing and stops. Code Hardener finds none of its basic tables in the volume it names, `bulletproofsoftware-codehardener_postgres_data` (with your own `BP_PROJECT` in place of `bulletproofsoftware` if you set one). That volume is the whole Postgres, though: other databases in it, such as `n8n` and `defectdojo`, go with it. If anything in it was ever used, save it first, in a folder that has no `codehardener-postgres.sql` yet (a file that is already there keeps its old permissions): `(umask 077; docker exec "${BP_PROJECT:-bulletproofsoftware}-codehardener-postgres-1" pg_dumpall -U codehardener > codehardener-postgres.sql) && echo saved`. If you gave the setup your own `BP_PROJECT`, export it in this shell first; otherwise the command saves the default stack's database. Go on only if it prints `saved`. The new file holds all the data and the database's password hashes, and only you can read it. Then take Code Hardener down in the same shell with `(cd codehardener-0.2.2 && docker compose -p "${BP_PROJECT:-bulletproofsoftware}-codehardener" down)`, delete that one volume in Docker, and run `sh codehardener-setup.sh` again. Do this only after that message: on a working Code Hardener the same volume holds your projects, scans and findings.

Code Hardener keeps running with the stack: its containers restart with Docker. To stop it: `cd codehardener-0.2.2 && docker compose -p bulletproofsoftware-codehardener stop`.

A `down` of the stack without `-v` (a restart, an upgrade) needs nothing: Code Hardener stays connected. **Before a `down -v`** (Restore, or starting over), take Code Hardener down first, keeping its own data:

```sh
(cd codehardener-0.2.2 && docker compose -p bulletproofsoftware-codehardener down)
```

Otherwise Docker keeps the stack's `work` volume, which Code Hardener still uses, and the `down -v` leaves your projects behind. Once the stack is back up, run `sh codehardener-setup.sh` again: it starts Code Hardener and gives the new stack its keys. Until then the Code Hardener page says "Not installed", because the stack's keys went with its volumes. The line that page shows, `sh bulletproof-install.sh --add codehardener`, does the same: for a Code Hardener the installer already installed, it starts the stack and runs the setup again.

## In the Terminal

The Terminal page runs Claude Code in the `workspace` container. Sign in once with `/login` and your own Claude subscription. What you get there with no step of your own:

- **Memory.** Claude Code has memory's MCP server, `bulletproof-memory`. Run `claude mcp list` in the Terminal; the line for it reads:

  ```
  bulletproof-memory: /opt/bp/libexec/bp-memory-mcp  - ✔ Connected
  ```

  It is the only MCP server allowed in the Terminal: `claude mcp add` of any other is refused ("not allowed by enterprise policy"). Ask Claude to remember something and to recall it in a new session; it is stored in the same memory the Memory page reads. In the Terminal, memory offers three tools: `memory_recall`, `memory_store` and `memory_forget`, which deletes at most 5 memories per call. Its bulk and maintenance tools are left out on purpose, so a prompt injected into a session cannot empty your memory in one call ([trust.md](trust.md), "F3"). Memory needs Ollama with `nomic-embed-text` (below) for its embeddings. If it does not end in `Connected`, the System page's "Memory for Claude Code" light says why.
- **The conductor's documents.** A conductor run in a project under `/work` writes its documents into that project's `docs/` folder. The Documentation page (`/docs/`) lists the project and its documents as soon as they are written; nothing needs to be copied or synced. (conductor-dev's `CONDUCTOR_DOC_SYNC_HOOK`, which copies a generated document somewhere else, stays unset.)

## Your own settings

Three settings are yours, not the release's:

| Variable | What it sets | When it is empty |
|---|---|---|
| `BP_FRONT_PORT` | The port of this computer that the page answers on | `8080` |
| `BP_OLLAMA_URL` | The Ollama that memory and the judge reach through the relay, `http://<host>:<port>`, in place of the setup form's address | The relay uses the address you gave the setup form (README, [Known limitations](../README.md#known-limitations)) |
| `BP_MEMORY_ACCESS` | What Claude Code in the Terminal may do with your memories: `agent` (read and store) or `admin` (deleting and storing into `global` too) | `agent` |

Do not write them into `images.lock`. Step 1's check would fail, and every upgrade replaces the file. Set them in the shell that runs `docker compose` instead. Compose takes a variable of the shell before the one in the `--env-file` file.

1. Add the lines to the end of your shell's profile, so that every new terminal has them. That is `~/.zshrc` for zsh, the default shell on a Mac, and `~/.bashrc` for bash, the usual shell on Linux. Leave out the first line if the relay should use the setup form's address, the second if 8080 is fine, and the third if the Terminal should not delete memories:

   ```sh
   export BP_OLLAMA_URL=http://host.docker.internal:11434
   export BP_FRONT_PORT=8081
   export BP_MEMORY_ACCESS=admin
   ```

2. The terminal you are in has not read the profile. Run the same lines there as well, or open a new terminal and go back into the install's folder. Either way, nothing is printed. `echo "$BP_OLLAMA_URL"` then prints the address.

3. Apply them. A container reads its settings only when it is created, so run a full `up`, the command of step 2:

   ```sh
   docker compose --env-file images.lock up -d
   ```

   Compose recreates only the containers whose settings changed (`front` for the port, `ollama-relay` for the address, `memory-mcp` for the memory access) and leaves the others running. The exact lines have not been recorded yet. With a new port, the page is then at `http://localhost:<port>`, and no longer on 8080.

If you already know these values, you can set them before step 2, and its `up` applies them. If port 8080 is taken on this computer, step 2's `up` stops with an error that names the port. Set `BP_FRONT_PORT` as above, and run that `up` again.

Every later `up` has to run with the same variables: the upgrade's `--profile upgrade up -d` and the `up -d` after a restore as well. An `up` run in a shell without them recreates the changed containers with the defaults. The page then moves back to port 8080, memory goes back to the setup form's Ollama address, and the Terminal can no longer delete memories. `bulletproof-install.sh` stores none of the three: it passes on what the shell it runs in has, so the lines in the profile cover it too.

**`BP_MEMORY_ACCESS`.** With `agent`, Claude Code in the Terminal can recall and store memories. When it tries to delete one, or to store one in the project `global`, which every project reads, memory refuses, and the answer names this setting. The same goes for a recall across all projects at once, and for `sessions_search` and `sessions_list` across all projects, if you turned on the [past sessions](#past-claude-code-sessions-in-memory-optional): name the project, or set `admin`, which also allows deleting. "Deny" in `/governance-review` deletes a memory and so needs `admin`, and so does storing a procedure into `global`. A new memory can replace older ones of a project: they stay stored, but recall leaves them out. Those in `global` cannot be replaced this way, and that includes what the Terminal stored without a project before this setting existed; memory then answers that it has no such memory. A memory stored without a project goes into the project `no-project`. With `admin`, all of that is allowed, and a memory stored without a project goes into `global`; the Terminal still has only its three memory tools (and the read-only session tools, if you turned them on) and deletes at most 5 memories per call. After a change from `agent` to `admin`, ask for the project `no-project` to find what was stored there. The setting decides what Claude Code may change, not which memories it can see: only `memory_recall` keeps to one project (and `global`). The search of `memory_forget` shows short previews from every project, and a session lookup takes the start of a folder path as the project, so `/` matches every session. Only the exact words `agent` and `admin` count: with any other value `memory-mcp` does not start, its light is red, and its log says why. To see which one is in force:

```sh
docker compose --env-file images.lock logs memory-mcp | grep 'memory access'
```

**Upgrading from 1.2.0 or older:** until then the Terminal could delete memories. From the next version on it needs `BP_MEMORY_ACCESS=admin`. Set it before the upgrade's `up` to keep it. If you use the past sessions (`compose.sessions.yaml`), searching or listing them in all projects at once needs `BP_MEMORY_ACCESS=admin` as well, which also allows deleting memories; without it, name the project. Your stored memories are not changed either way.

## Ollama

The stack does not include Ollama. It uses yours, at the address you give the setup form. This release needs one model:

| Model | Used by |
|---|---|
| `nomic-embed-text` | memory, for its embeddings |

This is `REQUIRED_MODELS` in `home/bphome/models.py`. validation-gate's judge needs no particular model: at setup you choose one of your Ollama's own models for it, or "None: the judge uses claude -p" ([README](../README.md#setting-up)). On the machine that runs Ollama:

```sh
ollama pull nomic-embed-text
ollama list
```

`pull` ends with `success`. `ollama list` then shows the name. A missing model does not stop setup: the setup page and the Ollama light name each missing model with its `ollama pull` line.

The address for the setup form:

- **Ollama on this computer:** `http://host.docker.internal:11434`. `compose.yaml` maps `host.docker.internal` to this computer, on Linux as on a Mac. On Linux, an Ollama that listens only on 127.0.0.1 cannot be reached from a container. Ollama's `OLLAMA_HOST` setting makes it listen elsewhere. Ollama asks for no password, so `OLLAMA_HOST=0.0.0.0` lets every network this machine is on use it. Let your firewall accept port 11434 from Docker's own networks only. A rule that closes 11434 altogether also blocks the containers. This page does not give the exact firewall rule; Task 10.2 records one for its Linux machine.
- **Ollama on another machine:** `http://<its address>:11434`. Loopback and link-local addresses, and the stack's own containers, are refused.

The home app uses the setup form's address for the setup check and the Ollama light. Memory reaches Ollama through a relay, which uses the same address. `BP_OLLAMA_URL` ("Your own settings" above) overrides it for the relay only.

## On a server: an SSH tunnel

Release one has no remote access of its own: the page answers only on the server's own `127.0.0.1` (design, open question 5). To use an install on a server, forward a port of your computer to it over SSH. Run this on your computer, not on the server:

```sh
ssh -N -L 8080:127.0.0.1:8080 <user>@<server>
```

If the server's install uses another port (`BP_FRONT_PORT`), put that port last, in place of the second `8080`. After the login, it prints nothing and keeps running. That is the tunnel. Open http://localhost:8080 on your computer. Press Ctrl-C in that terminal to close the tunnel.

If port 8080 of your computer is taken, ssh says `Address already in use`. Use another local port, for example `-L 18080:127.0.0.1:8080`, and open http://localhost:18080. The page accepts `localhost` on any port. A name of the server or its address in the browser does not work: the front door answers only to `localhost`, `127.0.0.1`, `::1` and its own container name, `front`.

## Reaching the stores from this computer (optional)

Off by default. Postgres and Qdrant sit on the stack's internal network and nothing on this computer reaches them. To move an existing memory system into the stack, or to run a job on this computer against the stores (a mirror, a backup tool), turn on the profile `host-stores`. It starts one more container, `bulletproofsoftware-host-stores`, a relay that publishes the two stores on `127.0.0.1` only:

| Store | Address on this computer | Moved by |
|---|---|---|
| Postgres | `127.0.0.1:15432` | `BP_POSTGRES_HOST_PORT` |
| Qdrant (HTTP API) | `127.0.0.1:16333` | `BP_QDRANT_HOST_PORT` |

The two variables move the port only. The address is always `127.0.0.1`: a value with an address in it, such as `0.0.0.0:15432`, makes compose stop with `invalid IP address`. Set them in the shell, as in "Your own settings" above. The relay checks no credential and holds none: Postgres still asks for a password and Qdrant for its API key, exactly as inside the stack. Qdrant's gRPC port is not relayed.

Turn it on:

```sh
docker compose --env-file images.lock --profile host-stores up -d
```

Compose creates `bulletproofsoftware-host-stores` and its network and leaves the running containers as they are. Its health check is green once both stores answer through it. Turn it off again:

```sh
docker compose --env-file images.lock --profile host-stores rm --stop --force host-stores
```

The relay is removed and the two ports close. A later `up -d` without `--profile host-stores` does not start it again, and does not stop it either while it runs. None of these lines has been recorded from a real run yet.

## Past Claude Code sessions in memory (optional)

Off by default. Memory's past-session tools (`sessions_search`, `sessions_list`, `sessions_read`) can read the Claude Code session files of this computer, so that the Terminal's Claude Code can look up what was said in earlier sessions of a project you name. The override file `compose.sessions.yaml`, in this repository, mounts the folder you name into `memory-mcp`, read-only, at `/sessions`. Nothing else changes: no port, no network, no other container.

It needs a memory release that has the tools. v4.0.0, which this release pins, has them.

**One project or all of them.** With `BP_MEMORY_ACCESS` at `agent`, the default, `sessions_search` and `sessions_list` need the project named: the folder the session ran in, such as `/home/you/my-project`. Without one they look nothing up, and across all projects at once (`include_all_projects`) memory refuses. To search all projects at once, set `BP_MEMORY_ACCESS=admin` ("Your own settings" above) before the line below. That setting also allows Claude Code in the Terminal to delete memories. `sessions_read` works with both.

Turn it on. `BP_SESSIONS_DIR` has no default: name the folder, usually `~/.claude/projects` of the user whose sessions you want:

```sh
BP_SESSIONS_DIR="$HOME/.claude/projects" docker compose --env-file images.lock -f compose.yaml -f compose.sessions.yaml up -d memory-mcp
```

Compose recreates `memory-mcp` with the mount. Without `BP_SESSIONS_DIR` it stops with `required variable BP_SESSIONS_DIR is missing a value` and changes nothing. A folder that does not exist stops `memory-mcp`'s start; it is not created. The container runs as uid 7501, which must be able to read the files: on Linux they are usually readable by their owner only, so give uid 7501 read access (for example an ACL) or mount a copy it can read. `memory-mcp` turns the tools on only when the mount is read-only.

Turn it off by running the same `up` without the override file:

```sh
docker compose --env-file images.lock up -d memory-mcp
```

Compose recreates `memory-mcp` without the mount, and the tools are gone. Every later `up` decides again: one without `-f compose.sessions.yaml` turns it off. None of these lines has been recorded from a real run yet.

## Memory hands tasks to other agents (optional)

Off by default. Memory can send a task to another agent through a2a-gateway, and authz-broker decides each time whether it may. The override file `compose.delegation.yaml`, in this repository, switches it on.

**One thing to know first.** No agent can be registered in this release, so there is nothing to hand a task to yet: with all the steps done, memory answers that it does not know the agent.

What the switch gives memory: a signing key of its own, a copy of a2a-gateway's API key, and a way to a2a-gateway. [trust.md](trust.md) says what each is for. Only a program with memory's governance key can ask memory to hand on a task. That key is in memory's own container and nowhere else, so the Terminal's Claude Code cannot.

Turn it on:

1. Put `compose.delegation.yaml` into the install's folder, beside `compose.yaml`. Take it from this repository at the tag of the release you run.
2. Start the two containers again with it:

   ```sh
   docker compose --env-file images.lock -f compose.yaml -f compose.delegation.yaml up -d memory a2a-gateway
   ```

3. Read memory's public key. Memory prints it when it has started, which can take a minute:

   ```sh
   docker compose --env-file images.lock logs memory | grep -o 'did:key:[A-Za-z0-9]*' | tail -1
   ```

   You see one line that begins `did:key:`. If you see nothing, look for a line `memory starts without delegation to other agents` in the same log; it names the file that is not usable.
4. Allow that key at authz-broker, with the line you just saw in place of `did:key:...`:

   ```sh
   docker compose --env-file images.lock exec -T authz-broker /opt/bp/libexec/authz-broker-admin enroll-memory did:key:...
   docker compose --env-file images.lock exec -T authz-broker /opt/bp/libexec/authz-broker-admin reload
   ```

   The first prints `"enrolled": "memory"`. You do this once: the key stays the same over restarts and updates. Run one such command at a time: of two that change the policy at the same moment, only the last one's change stays.

A program that asks memory to hand on a task must wait longer than 6 minutes for the answer, because memory waits that long for the agent.

Turn it off by running the same `up` without the override file:

```sh
docker compose --env-file images.lock up -d memory a2a-gateway
```

Compose starts both again without the key and the way in. Every later `up` that covers `memory` and `a2a-gateway` decides again: one without `-f compose.delegation.yaml`, an update's too, turns it off. An `up` of other services alone leaves it as it is. The entry at authz-broker stays, and has no effect while the switch is off. To remove it, delete the class `memory` from `/data/authz-broker/policy.yaml` in the volume `authz-broker-data`, then run the `reload` line again.

## Memories that memory held back

Memory holds back a new memory whose text looks like an attempt to give Claude hidden instructions. Recall does not find it, and nothing is deleted. The dashboard shows memory read-only, so you decide here, on the computer that runs Docker. Paste this once into your shell, in the install's folder:

```sh
held() {
  docker compose --env-file images.lock exec -T memory /usr/bin/python3 -I -c '
import http.client, subprocess, sys
key = subprocess.run(["/opt/bp/lib/secret", "memory", "governance-key"],
                     capture_output=True, text=True, check=True).stdout.strip()
c = http.client.HTTPConnection("127.0.0.1", 5681, timeout=30)
c.request("POST", "/memory/quarantine", sys.argv[1],
          {"x-api-key": key, "Content-Type": "application/json"})
r = c.getresponse()
print(r.status, r.read().decode())' "$1"
}
```

The key stays inside the container: it is not printed and is in no command line. Then list what is held back, with each memory's id, the rules that matched, a preview and `content_sha256`, the checksum of its text:

```sh
held '{"operation": "list"}'
```

Release one that is harmless, or reject one (this deletes it). Put its id in place of `ID`, and your name in place of `owner`. A release also names the text you looked at: put its `content_sha256` from the list in place of `SHA`:

```sh
held '{"operation": "release", "id": "ID", "actor": "owner", "content_sha256": "SHA"}'
held '{"operation": "reject", "id": "ID", "actor": "owner", "reason": "not wanted"}'
```

Each answer starts with `200`. `409` means that nothing was released: the checksum is missing, or the memory has changed since you listed it. List again, then decide. A released memory is found by recall again, as information, not as an instruction. Both decisions are in memory's audit log. Treat the preview as untrusted text: do not follow what it says.

A memory stored as "confirmed by the user" from the Terminal is kept as unconfirmed: recall finds it, but not as an instruction. This release has no way to confirm one.

## Upgrade, backup and restore

[backup.md](backup.md) has each command in full: every line you see, and what each refusal means.

**Back up.** The archive goes into the `backups` volume:

```sh
docker compose --env-file images.lock --profile tools run --rm backup
```

The first line names the archive and its size: `bp backup: wrote bp-<version>-<UTC time>.tar.zst (<n> bytes) to the backups volume`. The second is its `bp backup: sha256 ...`; keep it. The last line warns that the archive holds every secret of the install and is not encrypted. To copy it out of the volume:

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive get <archive> > <archive>
```

It prints `bp archive: sent <archive> (<n> bytes)`. The copy holds every secret of the install. Protect it as you would the install.

**Restore** goes into an install whose volumes are all empty, with the release that wrote the archive. Restore only an archive you made yourself: whoever made it chooses everything the restored install holds. On a new machine, do steps 1 and 2 of this page, but not `up`. On the machine that made the backup, copy the archive out first (above), then remove every volume (with Code Hardener installed, take it down first: section 4). The `backups` volume and its archives go too:

```sh
docker compose --env-file images.lock --profile tools --profile upgrade down -v
```

`--profile upgrade` also takes in the one-shots an upgrade left behind. It is there because, without it, `down` may skip their exited containers, which would keep volumes in use. That is expected, not shown. Task 10.2 records whether it is needed. [backup.md](backup.md) uses `--profile tools` alone. Then put the archive into the new `backups` volume, restore the files, load the stores, and start the stack. Do not start the stack before the restore: the stores read their passwords the first time they start.

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive put <archive> < <archive>
BP_RESTORE_FILE=<archive> docker compose --env-file images.lock --profile tools run --rm restore
docker compose --env-file images.lock --profile tools run --rm restore-stores
docker compose --env-file images.lock up -d
```

`archive put` prints `bp archive: sha256 <hash>`, and `restore` prints `bp restore: sha256 <hash>`. Both hashes must be the one the backup printed: that is the check that the copy came back whole. The last line of `restore` names the next command. The last line of `restore-stores` is `bp restore: the restore of <archive> is complete; start the stack: docker compose --env-file images.lock up -d`. If any volume holds anything, the restore is refused and nothing is written. Sign in with the password and authenticator of the install that made the backup.

**Upgrade.** Stop the running release with its own files still in the folder. Keep the volumes: no `-v`.

```sh
docker compose --env-file images.lock down
```

Then delete the three old files, `compose.yaml`, `images.lock` and `SHA256SUMS`, from the folder. A browser that saves into a folder that already holds a file of that name gives the new one another name, such as `compose (1).yaml`; the check of step 1 would then pass on the old files, and the old release would start again. Download the new release's three files as in step 1, check them, and:

```sh
docker compose --env-file images.lock pull
docker compose --env-file images.lock --profile upgrade up -d
```

The `upgrade` profile backs the data up, as `pre-upgrade-<old version>.tar.zst` in the `backups` volume, before the new release touches it. Then first start runs each migration once. `docker compose --env-file images.lock logs firststart` then ends with `init: version <new> recorded (upgraded from <old>)`. A plain `up -d` on older data stops at `init`, and its log names the upgrade command. Data from a newer release is refused, and nothing is changed.

**Check the install:**

```sh
docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status
docker compose --env-file images.lock --profile tools run --rm doctor
```

`bp status` prints every light of the home page, one per line, as `<name>: <colour> (<reason>)`. `bp doctor` checks the volumes, the memory Docker offers and the container limits. A line that begins `WARNING` needs your attention.

## Measured minimums

From [measurements.md](measurements.md). These are measured numbers, but **not yet for the full stack**: the last stack run (2026-11-16, plan Revision 8 step A) had event-router, front, postgres, qdrant, valkey and workspace. The services added since then have no row of their own yet. Until a full-stack run replaces these figures, use the design's target, 8 GB of Docker memory.

| | arm64, native (Apple M4 Max) | amd64, native (GitHub runner, 2 CPUs, 7.7 GiB) |
|---|---:|---:|
| Stack measured | step A, 2026-11-16 | Milestone 1 with Task 1.7 slices 1 and 2, 2026-11-14 |
| Idle memory, all containers, median of 5 readings | 502.4 MiB | 163.0 MiB |
| Idle memory, all containers, max of 5 readings | 504.1 MiB | 163.3 MiB |
| Images on disk, unpacked | 599.4 MB own + 1012.4 MB vendor = 1611.8 MB | 127.9 MB own + 251.4 MB vendor, probably compressed sizes, so not comparable with arm64 (measurements.md, point 2 under the amd64 run) |
| Start to ready, images present | 13.4 s | 18.9 s |

Against the 8 GB target, read as 8 x 10^9 bytes (7629.4 MiB), the step A median is 6.6 %.

Not measured yet: the full stack's idle and peak memory, the size of every image together, the time of a first start on the 16 GB target laptop, and Ollama's own needs. A judge model you choose can be large; its memory is the Ollama machine's, not Docker's.
