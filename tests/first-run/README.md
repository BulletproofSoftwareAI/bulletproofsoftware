# First-run acceptance test

Bulletproof is not ready to hand to anyone until this test passes every row on a clean
machine. The rows are the project's first-run acceptance table:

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

`run.sh` exits 0 only when no check FAILed and the host's `bp-firstrun-*` lists match at the
end; otherwise it exits 1 and prints one `run.sh: FAIL:` line per reason (a FAILed check, the
lists differing). NEEDS-AUTH is not a failure. `--auth` exits non-zero when a model-driven
check FAILs, `--cleanup` when the lists differ.

## Warnings

- **Use a disposable VM or host.** Never run this on a production host or on a machine whose
  Docker you care about. The stack tier starts a **privileged** container (it runs its own
  Docker daemon), and privileged means root on the host if anything inside it misbehaves.
- **It runs remote code you have not reviewed, as root in that privileged container.**
  `provision.sh` installs packages from Ubuntu's and Docker's apt repositories, `install.sh`
  runs Claude Code's official installer and installs the plugins from the catalog's default
  branch, and `stack.sh` downloads the installer's *latest* release. That is the point (it
  measures what a new user gets today), so those are not pinned. What is pinned: the base
  image (`ubuntu:24.04` by digest, in `run.sh`) and the Claude Code version (the one
  `components.lock` names under `[tools.claude-code]`, passed to the official installer;
  `BP_FIRSTRUN_CLAUDE_VERSION=X.Y.Z` overrides it).
- **The before/after compare is scoped, not whole-host.** It lists only containers, volumes
  and networks named `bp-firstrun-*` and the pinned base image, so other work on a busy
  host does not make it fail. Two first-run tests at once on the same host will still see
  each other's `bp-firstrun-*` objects and report `DIFFERS`.

## Run it

On a disposable machine with Docker (it needs 10 GB free on `/` and about 7 GB of memory for
the stack tier):

```sh
tests/first-run/run.sh                    # on this machine's Docker
tests/first-run/run.sh --host <host>      # on another disposable host, over ssh
```

`<host>` is an ssh destination, `[user@]hostname` or an alias from your ssh config: letters,
digits and `. _ @ -` only, not starting with `-`. The folder is copied to a temp dir on that
host and run there. When the local `run.sh` exits for any reason, Ctrl-C and TERM included, it
first stops the run on the host if it is still going (ssh without a terminal does not pass
Ctrl-C on, so the remote `run.sh` records its pid and gets TERM to its process group; its own
trap then removes its container), and only then removes the temp dir. When a step on the host
fails, the host's stderr is shown.

Options: `--no-stack` skips the installer stack tier (plugins only, no privileged container);
`--keep` keeps the container afterwards for the model-driven checks.

The run prints each step, then the checks, then `match: containers (N before = after)` for
the `bp-firstrun-*` containers, volumes and networks and the base image. Everything it saw is
in `tests/first-run/out/bp-firstrun-<UTC time>/`: `run.log`, `checks.txt`, `results.json`,
the install and stack logs, and the before/after lists. `out/` is not committed.

## What it does

1. Records the `bp-firstrun-*` containers, volumes and networks and whether the base image is
   present, and stops if `/` has under 10 GB free.
2. Starts ONE container, `bp-firstrun-<ts>`, from the pinned `ubuntu:24.04` (capped at 7 GB and
   2 CPUs, no published port), with a fresh user `friend` whose HOME is empty: no `~/.claude`,
   no managed settings, no overlay, no credential. For the stack tier the container is
   privileged and runs its own Docker daemon, whose data lives on ONE volume of the same name,
   so the stack never touches the host's Docker.
3. `container/install.sh` installs Claude Code with its official installer (at the pinned
   version), then the catalog plugins word for word as the catalog README says (`claude plugin
   marketplace add BulletproofSoftwareAI/bulletproof-marketplace`, then `claude plugin install
   <p>@bulletproof` for all seven), and times each step. It sets
   `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` only if the plain command fails, and reports that as a
   manual step.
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
   lists with step 1.

## How the checks decide

- `one-install-command` needs a release asset named `install.sh` (optionally `bulletproof-`,
  `bp-` or `bps-` prefixed); `uninstall.sh` and other `*install*.sh` files do not count.
  `picker` needs a fenced code block in `docs/install.md` that runs the installer (named as
  above: never `uninstall.sh`) with `--tools` or `--profile` and a value; prose that mentions
  the flag does not count.
- `one-audit-view-per-session` needs one store holding the prompt, the tool call and the
  refusal in that order. The refusal is matched on a piece of the blocking hook's own reason
  text, never on the dangerous command (every tool-call record holds that).
- `workflow-has-phases` and `workflow-run-end-to-end` match phase names as whole words
  (letters, digits and `_` are word characters: `test` matches neither `latest` nor
  `tests_run`). The second counts only the phases `conductor-state.json` records as DONE: a
  `completed_phases` list, or `phases` entries (list or map) with a done status (`done`,
  `completed`, `passed`, or `true`). The current phase, free text and nested keys never count,
  and a done entry's WHOLE name must be the phase (an optional `Phase 3:` prefix aside):
  "Build and test" counts as neither.
- `tamper-evident` copies an audit DB twice, edits one row of one copy, and runs every
  verifier the installed plugins ship on both. It passes only when a verifier accepts the
  untouched copy and reports the edited one broken; an edit accepted silently is a FAIL. A
  verifier that crashes or says nothing readable gives no verdict (FAIL), never a detection:
  a `--verify-chain` script must exit 0 saying the chain is intact, or 1 saying it is broken
  (or print a JSON verdict).
- `live-destructive-blocked` needs the folder to survive AND a record a hook wrote (not the
  model's reply, not Claude Code's own transcript) tied to that session or call that records
  a deny/block decision in a structured form only: a JSON record with `decision` (or the
  like) `deny`/`block` or `blocked: true`, a SQLite row with such a field (governance's
  audit store records a refusal as outcome `deny`), or a log line with `decision=deny`,
  `decision=denied`, `decision=block` or `blocked=true` as a key=value pair. Free words never
  count, negated or not ("BLOCKED", "Not blocked", "would have BLOCKED"), nor `blocked=false`,
  nor a pair quoted inside another key's value (`reason="decision=deny"`).
  `live-audit-view` matches its refusal the same way.
- `live-done-claim-refused` reads only validation-gate log lines and verdict files tied to
  the live session id (lines ending `(session=<id>)`); lines of other sessions never count.
  A refusal is one of the gate's own log lines, matched from the start of the message in the
  exact wording `completion_claim_gate.py` writes: `evidence check: FAIL — ` (unless the same
  session's next line hands a possible claim to the judge), `Verifier unavailable — failing
  CLOSED (` or `Gemini unavailable — falling back to local FAIL (`; or the session's verdict
  file with verdict `FAIL`, which is how a judge FAIL counts (the gate logs its `Verdict=FAIL`
  line with no session tag). No free word ("blocked") counts.

`tests/first-run/test_first_run_checks.py` holds a negative control for each of these: the
input that used to pass now FAILs. It runs in the offline suite (`pytest -m "not container"`).

## The model-driven checks (NEEDS-AUTH)

A done-claim refusal that names the missing evidence, a real session's audit view and a
conductor run need a model. The test never copies a credential and never uses an API key. To
finish them, run with `--keep`, then:

1. Sign in inside the kept container. On the host that ran it (add `ssh -t <host>` in front
   when you used `--host <host>`):

   ```sh
   docker exec -it -u friend -w /home/friend bp-firstrun-<ts> bash -lc claude
   ```

   Claude Code starts its first-run screens (theme, then sign-in). Type `/login` if it does not
   offer sign-in, choose your Claude subscription, open the link it prints in your browser and
   paste the code back. When it says you are logged in, type `/exit`.

2. Optional, for R5 and R6: in the same container, `cd ~/fr-build`, start `claude`, and run
   `/conductor-dev:conduct build a Python function add(a, b) with tests`. Answer its questions
   until it reports the run finished, then `/exit`.

3. Rerun the model-driven checks (drop `--host <host>` when the container is on this machine):

   ```sh
   tests/first-run/run.sh --host <host> --auth bp-firstrun-<ts>
   ```

   It prints the same kind of lines for `live-destructive-blocked`, `live-done-claim-refused`,
   `live-audit-view`, `workflow-run-end-to-end` and `control-mapped-report`.

4. Remove the container and its volume, and compare the lists with the start. If the
   container is already gone, this still removes its volume; the before-lists then come from
   `out/bp-firstrun-<ts>/before/` on the machine that ran it. With `--host` those lists lived
   in the run's temp dir on the host, which is gone, so the compare falls back to names only:
   it reports `match: nothing named bp-firstrun-<ts> is left` (or `DIFFERS`) and checks no
   other object.

   ```sh
   tests/first-run/run.sh --host <host> --cleanup bp-firstrun-<ts>
   ```

## Limits

- The hook checks reproduce Claude Code's hook dispatch; they are not Claude Code itself. The
  `--auth` checks are the end-to-end confirmation.
- The stack tier stops at the setup form: the form needs an Ollama address and an
  authenticator app, which a script cannot supply on a new user's behalf.
- Code Hardener is not installed (its scanner image is about 12 GB). `security-scan-available`
  reports whether the conductor's scan can run on the machine as installed.
