# Changelog

Changes in the Bulletproof suite, newest first. The [release pages](https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases) have the
install and upgrade steps of each release, and what changed in 1.0.0 to 1.0.6.

## Unreleased

### Added

- The dashboard's PRD page is a tool now, no longer a preview. You write a product requirements document from a template or import a Markdown file, see it rendered while you write, and every save is a version that never changes. You approve one version; the approval holds for exactly those bytes (SHA-256), and a later edit is a new version that is not approved. The page can compare any version with the approved one, and points out hidden comments and invisible characters. A PRD that was never approved can be deleted; one that was approved is archived with its history and can be restored.
- A new command in the Terminal, `bp-prd`, writes the approved version into the project as `docs/prd/<name>.md`, and `bp-prd check` compares the approval, the project's file and what the Conductor's state file says it read. That is a comparison, not a proof: an agent can write the state file, and a program in the Terminal can fake what the Terminal shows. The dashboard's page is the place to trust for what is approved. The page gives the commands to paste. The dashboard still cannot read or write your projects, and the Conductor itself does not check the approval yet. `docs/design/prd-tool.md` has the details.
- **Economics, Activity and System show real data only.** Economics adds up the recorded tokens and their API-equivalent value, which is not a bill. Nothing in this release sends those records yet, so a new install says "Not connected" and how to see a run's tokens. Activity lists sign-ins, approvals, what was done on the PRD page, project changes, new memories and scans, each with its time. System shows the version of each service that reports one.
- The Project page says when a run is paused at its token cap, with the command that goes on, and lists each open finding that blocks the release.
- The dashboard's Project page shows the status of the current project: how much is complete (by estimated hours, or by tasks where there are no estimates), the likely finish, what waits for whom, blockers, progress over time, completion by area, a timeline, decisions, recent events and releases. The page only shows; decisions are still answered in the terminal.
- New optional fields in `conductor-state.json` for tasks (estimate, start and finish times, what blocks them, whom they wait for), decisions and releases, and an optional `project-plan.json` beside it for tasks and estimates kept outside the conductor. The format is in `docs/project-status-data.md`. Older state files work unchanged.
- The dashboard keeps one total per day and the recent events of up to eight projects on its own volume, for the progress chart and the forecast. The history starts when the new version first sees a project.
- The dashboard's Code hardener page is now a tool. Choose a project and a kind of scan and start it, follow it to its result, filter its findings by severity, and open one to read its description, file and line, evidence and suggested fix. A failed scan says why and what to do. If you installed Code Hardener with an earlier version, run `sh codehardener-setup.sh` again in the install folder: the dashboard's old key may only read, and this replaces it with one that can also start scans. A scan that no tool finished reads "not measured", not 0 findings, and a result too large to show says so and still lists its findings. An open scan page keeps asking until the scan is over and its findings are read, and says why when a refresh fails. It does not ask again for findings that are refused or too large to read. A scan without a finished tool has no score.
- **`bpc`, the compliance command, works in the terminal without a download.** `bpc report` and `bpc dossier` run there, also for the conductor. The compliance plugin still records no events by itself: the terminal has no connection to the suite's compliance server.
- **`bpc laws` lists the law entries a requirement can cite** (compliance 0.4.0). `bpc report` and the dossier now say when an agent proposed such a reference and no person has confirmed it. A dossier with such a reference can only be checked with compliance 0.4.0 or later.
- **A conductor run can be tied to the PRD and design you approved** (conductor-dev 1.10.0): `/conduct new --prd <path> --expect-sha256 <hash>`. A file with another hash is refused at the start, on resume and before the release.

### Changed

- **A command that one of your own hooks changes is now checked again.** Claude Code lets a hook replace a command after the workspace's guards have passed the original. Until 1.0.7 the replacement ran unchecked. Now the same guards are meant to check the changed command before it runs, and to refuse it if they would have refused it from Claude. The message names the hooks that may have changed it. Your own hooks and plugins keep working, and harmless changes still go through.

  When a session starts, Claude Code lists any hooks of yours that may be able to change a command. The list can be incomplete.

  What this does not cover:
  - A hook is a program: it can still do damage itself, or start other programs.
  - A hook that runs when a session starts or the folder changes can write shell code to the file named in `CLAUDE_ENV_FILE`. Claude Code runs that code before each command, and the guards do not see it.
  - A program that starts Claude Code and answers its permission questions can still change a command unchecked.
  - `claude --safe-mode` switches the second check off, together with your own hooks and plugins. The guards themselves stay on.

  SECURITY.md has the details.
- The Current project band counts tasks the same way as the page below it, including those that only `task_queue` marks as finished or blocked. Its numbers can differ from 1.0.7.
- The band says "Live" only when the run's last update is at most a day old; otherwise it says how long ago that was.
- Milestones have short names, with the full name on hover and focus. Gates are below the milestones, in plain words.
- **The workspace's conductor asks for failing tests before the code.** This came with conductor-kernel 0.3.0 and conductor-dev 1.7.0. Runs that passed before can be refused: on STANDARD, MAJOR and CRITICAL runs the security, privacy and acceptance rules need one test each that fails before the code is written. Only one run per folder is accepted, and the first state write of a run that is under way during the update is judged from phase 1, once. What you see and what to do is in the release notes of [conductor-kernel 0.3.0](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel/releases/tag/conductor-kernel--v0.3.0) and [conductor-dev 1.7.0](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev/releases/tag/conductor-dev--v1.7.0).
- **A conductor run now has a token cap by default** (since conductor-kernel 0.4.0 and conductor-dev 1.8.0; a STANDARD run 120M tokens). Recorded STANDARD runs with older versions used 107M to 278M, so an ordinary run can reach it. It shows an estimate first where one exists, and warns at 80%. At the cap it saves its state and pauses: it is not failed, no gate is skipped, and the release gate refuses it until it is resumed. `/conduct resume --token-cap <n>` goes on, `--token-cap none` turns the cap off. `cost_tracking.budget_limit_usd` no longer stops a run.
- **An unattended conductor run no longer has to end at a HIGH security finding before the code** (since conductor-kernel 0.5.0 and conductor-dev 1.9.0). A review gate that reaches its cap gets one repair round. If the finding is still open and a failing test shows it, the run builds the app, and the release stays refused until a closing review confirms the fix. A CRITICAL still stops the run, and so does the gate `spec_alignment`. Attended runs do not change.
- **The conductor's independent validation in the workspace is now done by a separate Claude process** (conductor-kernel 0.6.0). Before, it always ended as ERROR there, because Google's `agy` is not installed. The new reviewer has no tools and uses the Claude subscription you signed in with; other sign-ins are refused. The material of the validation goes to Anthropic, and its tokens count toward the run's cap. The report calls it "same model family as the builder". No usable answer is still an ERROR, never a pass. To keep the old behaviour, start Claude Code with `CONDUCTOR_VALIDATOR=agy`.
- **The conductor's release gate is stricter** (conductor-dev 1.10.0). It refuses open medium findings of Code Hardener, findings about the whole repository, and written reasons that no person confirmed. The hardening loop passes when no real finding is open, no longer at a score of 1000. An exception in `.conductor/rc-gate.json` for a critical, high or medium finding or a secret now needs `confirmed_by`, the name of the person who decided it; entries without it waive nothing until you add the name.
- **Only the reviewer that raised a blocking finding can close it, and a run's state that lost review rounds is refused** with a message that says what to do (conductor-kernel 0.6.0). What you see and what to do is in the release notes of [conductor-kernel 0.6.0](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel/releases/tag/conductor-kernel--v0.6.0) and [conductor-dev 1.10.0](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev/releases/tag/conductor-dev--v1.10.0).
- **Memory's audit log no longer holds memory text** (since memory 3.3.0). New entries hold a keyed fingerprint instead of a text, a preview or a query; the reason a person types for a decision stays readable. The suite makes the key by itself, for a new install and at the first start after an update, and gives it to memory's three containers, not to the terminal: the memory server and the terminal's memory connection write the log, the dashboard only reads. Without a usable key they do not start. The key is in the `secrets` volume and so in every backup. Entries from before the update keep their text: memory has a command that cleans them (`audit:clean`), but the suite does not run it.
- **Deleting or retiring a memory now covers every copy of it** (since memory 3.1.1), also while memories are being merged (3.3.1). A copy that an earlier version already brought back stays visible after the update; the [release notes](https://github.com/BulletproofSoftwareAI/bulletproof-memory/releases/tag/v3.1.1) say how to find it.

### Fixed

- Terminal page: marked text no longer stays marked when you type or paste.
- Terminal page: the screen gets shorter again after the window was tall, and it follows the last size when you drag the window.
- Release page: a release is refused when its changelog section is there twice, has an impossible date or holds only a comment, and a code block no longer cuts the section short.
- Agent authorization console: a refused sign-in now says why, for example behind a proxy that ends TLS. The overview names the command that prints the console token.
- Agent authorization console: the front door refuses a read that asks for more than 1000 records, or whose query is longer than 2048 bytes.
- Dashboard: a very long error text from a service no longer holds up every page while user names and passwords in addresses are taken out of it.
- Dashboard: a long record of approvals that could not be saved no longer makes the Project and Activity pages slow.
- Terminal page: a paste with many paste markers inside each other no longer freezes the page. No marker reaches the terminal, as before.
- Workspace: a very long hook command, or hook matchers that take very long or cannot be read, no longer keep back the text that names the hooks that may have changed a refused call. A hook whose matcher cannot be tried in time is named too; one with a command over 65,536 characters is listed as "a command".
- The conductor's change log (`.conductor/change-log.jsonl`) no longer misses an entry when its hook inherits the shell option `errexit` in a folder without git or before the first commit (conductor-dev 1.10.1). Entries missing from before are not added.

### Good to know

- Updating needs no extra step: `memory-setup` adds two empty columns and indexes to memory's stores, and init makes the new key. Do not delete the key or replace it: fingerprints from before would no longer match.
- Memory's team mode (new in memory 3.2.0) is off, and the suite has no setting for it. The suite does not run memory's scheduled workflows.
- Not tested in running containers yet: the update from 1.0.7 with these versions, the new key in the three memory containers, and the Claude reviewer in the workspace.
- The forecast needs hour estimates and finished work of the last 14 days, and does not predict time spent waiting for decisions.
- When tasks cannot be told apart or not all can be read, the page says so and leaves out the percentage and the forecast.

## 1.0.7 - 2026-12-25

Upgrade steps: [release page](https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases/tag/v1.0.7).

- **Memory moves from 1.1.31 to 3.1.0.** Your existing memories stay as they are.
- **A new memory that looks like an attempt to give Claude hidden instructions is held back.** Recall does not find it. Nothing is deleted. Whoever runs Docker can list, release or reject held-back memories with one command ("Memories that memory held back" in docs/install.md). A release must name the text you looked at, with the `content_sha256` that the list shows. Releasing one makes it findable; it does not make it an instruction.
- **"Confirmed by the user" can no longer be set by a tool call.** Such a memory is stored and found, but is not treated as an instruction. The suite has no way to confirm one yet; it is planned for a later release.
- **The Terminal keeps running when the page loses its connection.** A reload, a closed tab or a network drop no longer ends what runs there, a Claude Code session included: open the page again and you are back in it, with its last output. Type `exit` to end it. Restarting the container still ends it, and signing out does not.
- **You may see more permission prompts in the terminal.** The guards for credentials and secrets no longer approve a harmless call for you; your own permission rules decide.
- **Governance keeps an audit trail in the terminal's volume:** your prompts, tool inputs and tool results, with secrets masked by pattern. Nothing removes old entries, and backups do not include it.
- **The validation gate is stricter.** When Claude says "Done." or "all tests pass", it needs evidence from the same turn.
- **Postgres, Qdrant and Valkey move to newer patch versions** that close known security findings. SECURITY.md lists what is left.
- **If you set a tight memory limit on a container yourself,** Linux may stop the whole container when the memory runs out, not only one service in it. Docker then starts it again.
- **Memory 3.1.1 is not in this release.** It came out after these images were signed. Its fixes, for example that a full delete also removes the copy in a Postgres cold tier, are planned for 1.0.8.
- **Leave the optional `host-stores` profile off unless you need it.** It opens Qdrant to every program on your computer, and this version of Qdrant (1.20.2) does not have the ten security fixes of 1.20.3. We stay on 1.20.2 because going back to 1.0.6 does not work from 1.20.3.
