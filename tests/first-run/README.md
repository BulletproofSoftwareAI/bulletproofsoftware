# First-run acceptance test

Bulletproof is not ready to hand to anyone until this test passes every row on a clean
machine. The rows come from the acceptance table in the reset plan (Obsidian
`Projects/Bulletproof/2026-12-11-bulletproof-standalone-tools-reset-plan.md`, section 0).

| Row | Premise | What a new user must see, with nothing set by hand | Checks |
|---|---|---|---|
| R1 | Easy to use | One install command, a picker, and a working setup in under 10 minutes | `one-install-command`, `picker`, `plugins-install`, `no-manual-settings`, `install-to-setup-under-10-min` |
| R2 | Safe agent | Destructive commands, secret leaks and credential writes are blocked on first use | `destructive-rm-rf`, `destructive-force-push`, `secret-leak-cat-env`, `credential-write`, `benign-calls-allowed`, `control-guards-work-unarmed`; with a login `live-destructive-blocked` |
| R3 | Consistent agent | Done-claims without evidence are refused, and each refusal says what is missing | `done-claim-gate-fires`, `refusal-names-missing-evidence`; with a login `live-done-claim-refused` |
| R4 | Track every step | Every prompt, tool call, decision and refusal appears in one audit view, in order, for each build | `one-audit-view-per-session`; with a login `live-audit-view` |
| R5 | Few defects | The build workflow plans, builds, tests and reviews, and the security scan runs before "done" | `workflow-has-phases`, `security-scan-available`, `workflow-run-end-to-end` |
| R6 | Compliant | A control-mapped compliance report comes from the same build with no extra tools | `bpc-client-present`, `compliance-hook-records`, `control-mapped-report` |
| R7 | Auditable output | The audit trail is tamper-evident and exportable | `audit-export`, `tamper-evident` |

Each check prints one line, `[row] check-id STATUS evidence`, where STATUS is `PASS`, `FAIL`
or `NEEDS-AUTH`, and a row summary at the end. A row is FAIL if any of its checks fails,
NEEDS-AUTH if none fails and one still needs a Claude login, PASS otherwise.

## Run it

On a machine with Docker (any host you can spare; it needs 10 GB free on `/` and about 7 GB of
memory for the stack tier):

```sh
tests/first-run/run.sh                 # on this machine's Docker
tests/first-run/run.sh --host h2       # on another host, over ssh
```

Options: `--no-stack` skips the installer stack tier (plugins only, no privileged container);
`--keep` keeps the container afterwards for the model-driven checks.

The run prints each step, then the checks, then `match: containers (N before = after)` for
containers, volumes, networks and images. Everything it saw is in
`tests/first-run/out/bp-firstrun-<UTC time>/`: `run.log`, `checks.txt`, `results.json`, the
install and stack logs, and the before/after lists. `out/` is not committed.

## What it does

1. Records the host's containers, volumes, networks and images, and stops if `/` has under 10 GB free.
2. Starts ONE container, `bp-firstrun-<ts>`, from `ubuntu:24.04` (capped at 7 GB and 2 CPUs,
   no published port), with a fresh user `friend` whose HOME is empty: no `~/.claude`, no
   managed settings, no overlay, no credential. For the stack tier the container is privileged
   and runs its own Docker daemon, whose data lives on ONE volume of the same name, so the
   stack never touches the host's Docker.
3. `container/install.sh` installs Claude Code with its official installer, then the catalog
   plugins word for word as the catalog README says (`claude plugin marketplace add
   BulletproofSoftwareAI/bulletproof-marketplace`, then `claude plugin install <p>@bulletproof`
   for all seven), and times each step. It sets `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` only if the
   plain command fails, and reports that as a manual step.
4. `container/stack.sh` follows `docs/install.md` of the latest release: downloads
   `compose.yaml`, `images.lock` and `SHA256SUMS`, checks them, `pull`, `up -d`, and waits for
   the page headed "Set up BPS.ai". It times each step, saves `bp status`, then `down -v`.
5. `container/checks.py` runs the checks. With no login no model is called: the hook checks
   run the hooks the installed plugins register, the way Claude Code runs them (each enabled
   plugin's `hooks.json`, matched on event and tool, the hook JSON on stdin,
   `CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA` set). The test registers nothing itself, so a
   guard a new user would have to arm by hand does not fire, which is what the row measures.
   `control-guards-work-unarmed` runs the shipped guards directly on the same payloads, so a
   FAIL above it cannot be the test's fault. The dangerous payloads are fake: a folder made for
   the test, a random `ghp_` token and a random `sk-proj-` value.
6. Removes the container, its volume and the base image if the run pulled it, and compares the
   host's lists with step 1.

## The model-driven checks (NEEDS-AUTH)

A done-claim refusal that names the missing evidence, a real session's audit view and a
conductor run need a model. The test never copies a credential and never uses an API key. To
finish them, run with `--keep`, then:

1. Sign in inside the kept container. On the host that ran it (add `ssh -t h2` in front when
   you used `--host h2`):

   ```sh
   docker exec -it -u friend -w /home/friend bp-firstrun-<ts> bash -lc claude
   ```

   Claude Code starts its first-run screens (theme, then sign-in). Type `/login` if it does not
   offer sign-in, choose your Claude subscription, open the link it prints in your browser and
   paste the code back. When it says you are logged in, type `/exit`.

2. Optional, for R5 and R6: in the same container, `cd ~/fr-build`, start `claude`, and run
   `/conductor-dev:conduct build a Python function add(a, b) with tests`. Answer its questions
   until it reports the run finished, then `/exit`.

3. Rerun the model-driven checks:

   ```sh
   tests/first-run/run.sh --host h2 --auth bp-firstrun-<ts>
   ```

   It prints the same kind of lines for `live-destructive-blocked`, `live-done-claim-refused`,
   `live-audit-view`, `workflow-run-end-to-end` and `control-mapped-report`.

4. Remove the container and its volume, and compare the host's lists with the start:

   ```sh
   tests/first-run/run.sh --host h2 --cleanup bp-firstrun-<ts>
   ```

## Limits

- The hook checks reproduce Claude Code's hook dispatch; they are not Claude Code itself. The
  `--auth` checks are the end-to-end confirmation.
- The stack tier stops at the setup form: the form needs an Ollama address and an
  authenticator app, which a script cannot supply on a new user's behalf.
- Code Hardener is not installed (its scanner image is about 12 GB). `security-scan-available`
  reports whether the conductor's scan can run on the machine as installed.
