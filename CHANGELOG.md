# Changelog

Changes in the Bulletproof suite, newest first. The [release pages](https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases) have the
install and upgrade steps of each release, and what changed in 1.0.0 to 1.0.6.

## 1.3.0 - 2027-01-01

### Added

- **The Compliance page starts with its own figures**: controls with current evidence, gates that wait for you, evidence records, and one row per project. The Overview shows the gates that wait.
- **The AgentXDR page shows AgentXDR's alerts**, and each one opens with what happened and what AgentXDR suggests. The alerts are read once a minute.
- **The installer connects the AgentXDR page itself**: it has AgentXDR make a read-only token and stores it, without showing it. After an upgrade, run `sh bulletproof-install.sh --add agentxdr` once. If a step fails, the install still succeeds and the page says what is missing and shows the steps.
- **A Context Guard page** shows how far each session in the Terminal is from its next compaction, the warnings it got, whether its state was saved, and when it was compacted.
- **Gate records**, a tab of Approvals, lists which gate allowed or refused which tool, when and why, with the counts of the last 24 hours ("at least" when something could not be counted). Compactions and refusals also appear in Activity.
- **A setting for what the Terminal may do with your memories**: `BP_MEMORY_ACCESS`, `agent` (read and store, the default) or `admin` (deleting too). See "Your own settings" in [docs/install.md](docs/install.md).

### Changed

- **Deleting memories from the Terminal now needs `BP_MEMORY_ACCESS=admin`.** Before, Claude Code in the Terminal could always delete them. To keep that, set it in your shell's profile before you upgrade. Without it, Claude Code can still recall and store memories, but not store into the project `global` or recall across all projects at once; the refusal names the setting. Your stored memories are not changed. Without `admin`, these no longer work either:
  - Searching or listing past Claude Code sessions in all projects at once, if you turned on `compose.sessions.yaml`. `sessions_search` and `sessions_list` need the project named; all projects at once needs `BP_MEMORY_ACCESS=admin`, which also allows deleting memories.
  - Replacing an older memory that was stored without a project. Those went into `global`.
  - "Deny" in `/governance-review`, which deletes the memory, and storing a procedure into `global`.
- **memory 4.0.0.** Its own default is now the same as the suite's: read and store only. A memory that the Terminal stores without naming a project goes into `no-project`; with `admin` it goes into `global`, as before. Memory's page, backups and the suite's own checks work as before. The libraries of its server and its page are newer. Your memories are kept as they are.
- The tool picker takes memory's files from release 4.0.0. The compose file in them still names the 3.6.0 images, so a memory installed on its own runs 3.6.0; the suite's own memory is 4.0.0.

### Fixed

- **The authorization broker's console says why a sign-in behind a TLS proxy is refused**, and what to open instead. Before, it said that the token was a machine token.

## 1.2.0 - 2026-12-31

### Changed

- **agent-economics 1.2.1.** A call that costs less than one cent now counts in its ledger and budgets; before, it counted as zero. The update adds to the database and keeps every recorded figure. The suite's Economics page still shows whole cents and rounds each record down, so many calls under one cent do not change what it shows. Its light now turns red when its database does not answer; before, an open port was enough. Its `ws` library is 8.23.4, which corrects CVE-2026-162250 and CVE-2026-162251.
- **event-router 1.3.0.** It publishes the format of its events, and answers malformed input with a clear refusal instead of an error. Its light stays green, with the number, while deliveries wait to be sent again.
- **metrics-engine 1.4.0.** Its light turns red when it cannot use its own database; before, it could stay green.
- **docs-portal 0.2.12.** Its pages have a dark theme and follow the system's light or dark setting. Print and PDF stay light. The libraries it is built on are newer.
- **memory 3.6.0.** Memories that are held back, retired or deleted no longer turn up in answers, and a delete says so when it could not read everything. Its dashboard has a dark theme. Your memories are kept as they are.
- **compliance 0.5.0.** `bpc controls --framework` prints the whole text of each requirement that is not met, and `bpc laws --check` reads only regular files of the project. Its pages accept a light or dark choice.
- The tool picker takes memory's files from release 3.6.0. The compose file in them still names the 3.5.1 images, so a memory installed on its own runs 3.5.1; the suite's own memory is 3.6.0. It takes agent-economics' files from release 1.2.1 in the same way: installed on its own, it runs the 1.2.0 images, still with the older `ws`; the suite's own is 1.2.1. The Terminal's Claude Code has the Compliance plugin 0.5.0.
- **The front door is built with fixed versions of its OpenTelemetry libraries.** The suite does not use the parts that had the reported weaknesses.
- The README shows the dashboard of 1.1.0 in three screenshots. The overview picture, the slide deck and the briefing are new and describe 1.1.0; the deck's text can be searched now.

### Fixed

- **The Terminal is healthy again after an upgrade that brings newer plugins.** Claude Code kept the old plugin versions on record, so the Terminal's light reported that the plugins were not installed. The start now updates that record, without a network.
- **The Overview's lights for Memory and Economics tell the truth when a service behind them has a problem.** Memory's light stayed green while its dashboard still answered. Economics' light stayed green, or grey, while new token use was not being recorded.
- **The Docs page follows the dashboard's light and dark switch.** The documents stayed white in the dark theme. This needs Docs Portal 0.2.12.
- **Memory's and Compliance's own pages follow the switch too.** Memory's pages were always light, and Compliance's followed only the system's setting. Without a choice in the dashboard, both follow the system. This needs memory 3.6.0 and compliance 0.5.0.

## 1.1.0 - 2026-12-29

### Added

- **The installer lists Bulletproof's checks for Codex, LangGraph and the OpenAI Agents SDK**, one entry each, off by default. They use the public release 0.1.0 of `bulletproof-core`. For Codex the installer adds hooks to `hooks.json`, keeps yours and backs the file up; you still have to trust them in Codex. For the two libraries it installs the package into the Python you name and prints the lines to add to your program. `docs/install.md` has the steps and the limits.
- **Memory can be allowed to hand tasks to other agents**, through a2a-gateway and with a decision by authz-broker each time. Off by default; `docs/install.md` has the steps. No agent can be registered in this release yet, so there is nothing to hand a task to. An update makes two new key files. While it is off no running service has them; a backup holds them, as it does every other secret.

### Changed

- **The Conductor writes down more of what the Project page shows** (conductor-kernel 0.7.1, conductor-dev 1.13.0): the names of a run's phases, each task's area, estimated hours and start, answered decisions and releases. A run that began with an older version has only what was written then.
- **The Project page shows that a run is paused at its token cap**, since when, and the tokens used. It needs conductor-kernel 0.7.1 or later, which this version has. When the page cannot tell, a line on it says so.
- **governance 0.8.0 and compliance 0.4.2.** The guards that the managed settings start decide as before. The build now stops when one of them needs a part of governance that the image's guard folder does not have. In Compliance, evidence that arrives late counts from the time its sender gave, so a control can turn stale after the update.
- The tool picker installs memory 3.5.1, agentxdr 0.5.2 and agent-economics 1.2.0. The versions inside the suite's own images stay.
- **The dashboard is calmer.** The Overview is one row for each tool: what it is for, a light and one figure, with a link to its page. The menu is grouped and has one entry for each tool; PRD and Design are tabs of Conductor, and Services, Terminal and Activity are tabs of Stack. Every earlier address still works. On a phone the Overview is the menu.
- Healthy services take one line. A service with a problem stands open above it with what to do.
- An approval begins with a plain sentence, such as "An agent wants to send an email with Gmail". The request's own words stand below it, and "The complete request" shows the request file as it was written, which until now was not shown.
- Memory shows the dashboard's own summary first; the full memory browser, which has its own menu, opens beneath it.
- AgentXDR, Agent authorization and Activity have a page of their own.
- Approvals lists what was decided last and what expired without an answer. On the Project page the gates stand beside the build steps, with their status in plain words. Memory shows the store by tier beside the newest decisions and memories.
- The pages themselves are calmer. The Project page's timeline has its dates on one line, and long lists of what waits or is blocked open on request. A PRD or a design has its own title as the page's heading. Economics keeps how its figures are counted folded under one line. The Terminal has no second heading, and sign-in and setup are one card, with plain names for the steps of the first start.

### Fixed

- The Project page no longer says that a run is finished between two phases, while a gate still waits, while later phases are planned, or before a run that lists its phases has recorded its end. It reads the first 24 gates of a run.
- Economics no longer says "Connected" while the metrics engine answers but cannot get new events from event-router. It says so, with the fix, also beside figures that were recorded before. An engine that answers but cannot store events, for example because its volume is full, still shows as connected.
- A Code Hardener scan whose tools all failed shows the findings it has and "not measured" for the rest, not 0.
- The Project page no longer says that a run lists no tasks when its tasks could not be read.
- When you save a PRD or a design with a form from before your last sign-in and the data directory cannot be read, the page shows your text again. It was a plain error page without the text.
- The Project page no longer marks a run as stopped by an open finding when the `stopped` field in `conductor-state.json` is `false` or empty.
- A decision that is open in one list of `conductor-state.json` and decided in the other no longer keeps the open entry's status and date.
- The start step for agent-economics' database takes back rights to create, delete, truncate or reset a counter that its service must not have, and gives it exactly its own rights on tables that later versions add. Until now its check refused them at every start and nothing removed them.
- `codehardener-setup.sh` no longer says that the dashboard's key still works when Code Hardener could not tell whether it may start scans. It keeps the key and asks you to run the setup again.
- **Code Hardener's setup works on Linux whatever your umask is.** With a umask such as 077, its database could not read its files and stayed empty, and every migration failed. The setup now makes the release's own folders readable for its containers. Folders you added yourself keep their permissions.
- The setup recognizes a database that such a failed first start left without Code Hardener's basic tables. It stops, deletes nothing, and says which volume it is, what else is in it, and where `docs/install.md` tells what to do.
- `bp-design place` makes no folder in the project when it refuses to place a design. When another placement makes the folder in between, it looks at the contents again before it writes.
- `bp-design place` and `bp-prd place` print the project folder's name with its control characters escaped.
- Deleting a design removes the images that no other design uses, also when one of them is already gone. The rest stayed in the data directory.
- A JPEG with fill bytes before a restart marker is accepted as a design's image. It was refused as damaged.
- The Design page counts all requirement ids that a design names and the PRD does not have. In a design that names more than 500, some were left out without a word. The page now lists the first 500 and says how many more there are.
- The build stops when agent-economics' compiled tests are in it, and the release notes check sees a version's heading that has up to three spaces before it.

## 1.0.8 - 2026-12-28

### Added

- **agent-economics is part of the suite.** It records token use and prices it. It runs in its own container on the internal networks with no published port, shares the suite's PostgreSQL with a database and roles of its own, and is in the backup with it. Its own dashboard is not included. An upgrade creates its database, roles and keys at the first start.
- **The Terminal's token use is recorded.** Every five minutes the workspace sends the token counts Claude Code wrote to its session records: numbers, the model's name and hashed ids, never text, file names or project names. Use from before the first start of this version is not added. Claude Code outside the Terminal is not counted. Values are estimates and low, because writes to the prompt cache are counted at the plain input price and each record is rounded down to a cent. Use recorded while event-router is down never reaches the Economics page.
- **Economics, Activity and System show real data only.** Economics adds up the recorded tokens and their API-equivalent value, which is not a bill. A new install says "Connected" and "Nothing recorded yet" until Claude Code has worked in the Terminal, and says what to do when the service that records, the reporter in the terminal's container or event-router has stopped. Records of less than a cent are named with their number and tokens, not shown as $0.00. Only Claude Code in the dashboard's Terminal is counted, and the values are low (the item above says why). Activity lists sign-ins, approvals, what was done on the PRD and Design pages, project changes, new memories and scans, each with its time. System shows the version of each service that reports one.
- The dashboard's PRD page is a tool now, no longer a preview. You write a product requirements document from a template or import a Markdown file, see it rendered while you write, and every save is a version that never changes. You approve one version; the approval holds for exactly those bytes (SHA-256), and a later edit is a new version that is not approved. The page can compare any version with the approved one, and points out hidden comments and invisible characters. A PRD that was never approved can be deleted; one that was approved is archived with its history and can be restored.
- A new command in the Terminal, `bp-prd`, writes the approved version into the project as `docs/prd/<name>.md`, and `bp-prd check` compares the approval, the project's file and what the Conductor's state file says it read. That is a comparison, not a proof: an agent can write the state file, and a program in the Terminal can fake what the Terminal shows. The dashboard's page is the place to trust for what is approved. The page gives the commands to paste. The command that starts the Conductor has the approved SHA-256, and the Conductor (conductor-dev 1.10.0) does not start from a file that differs. The dashboard still cannot read or write your projects, and the Conductor does not know whether an approval was withdrawn since. `docs/design/prd-tool.md` has the details.
- The dashboard's Design page is a tool now, no longer a preview. You write a design in Markdown, link it to a PRD, and add reference images (PNG, JPEG or WebP). A table shows which of the PRD's requirements the design names and which it does not. Versions, comparison, approval, archiving and deleting work as on the PRD page, and one SHA-256 covers the text and the images. What an image file holds besides its picture, such as where a photo was taken, is kept and goes into the project.
- A new command in the Terminal, `bp-design`, writes the approved design into the project as `docs/design/<name>.md` with its images, and `bp-design check` compares the approval, the project's files and what the Conductor recorded. The page gives a command with the approved SHA-256, together with the PRD's when that is approved too, and the Conductor (conductor-dev 1.10.0) does not start when the text or an image differs. Nothing records whether the architect read the design.
- The Project page lists each open finding that blocks the release.
- The dashboard's Project page shows the status of the current project: how much is complete (by estimated hours, or by tasks where there are no estimates), the likely finish, what waits for whom, blockers, progress over time, completion by area, a timeline, decisions, recent events and releases. The page only shows; decisions are still answered in the terminal.
- New optional fields in `conductor-state.json` for tasks (estimate, start and finish times, what blocks them, whom they wait for), decisions and releases, and an optional `project-plan.json` beside it for tasks and estimates kept outside the conductor. The format is in `docs/project-status-data.md`. Older state files work unchanged.
- The dashboard keeps one total per day and the recent events of up to eight projects on its own volume, for the progress chart and the forecast. The history starts when the new version first sees a project.
- The dashboard's Code hardener page is now a tool. Choose a project and a kind of scan and start it, follow it to its result, filter its findings by severity, and open one to read its description, file and line, evidence and suggested fix. A failed scan says why and what to do. If you installed Code Hardener with an earlier version, run `sh codehardener-setup.sh` again in the install folder: the dashboard's old key may only read, and this replaces it with one that can also start scans. A scan that no tool finished reads "not measured", not 0 findings, and a result too large to show says so and still lists its findings. An open scan page keeps asking until the scan is over and its findings are read, and says why when a refresh fails. It does not ask again for findings that are refused or too large to read. A scan without a finished tool has no score.
- **`bpc`, the compliance command, works in the terminal without a download.** `bpc report` and `bpc dossier` run there, also for the conductor. The compliance plugin still records no events by itself: the terminal has no connection to the suite's compliance server.
- **`bpc laws` lists the law entries a requirement can cite** (compliance 0.4.0). `bpc report` and the dossier now say when an agent proposed such a reference and no person has confirmed it. A dossier with such a reference can only be checked with compliance 0.4.0 or later, and one in which requirements share an id only with 0.4.1 or later.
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
- **The conductor's release gate refuses four more cases** (conductor-dev 1.11.0). An independent validation ended without a verdict and no later one let the run proceed. No Code Hardener scan took place and no person gave a name and a reason for this version. Semgrep or Trivy has an open medium finding in a category that Code Hardener did not cover. The record of the run is missing and its exception names no person. The first two do not apply to TRIVIAL and MINOR runs, but do apply to a run whose tier is not recorded. The refusal says what to do. These rules guard against forgetting: whoever can edit the project's files can get around them.
- **Only the reviewer that raised a blocking finding can close it, and a run's state that lost review rounds is refused** with a message that says what to do (conductor-kernel 0.6.0). What you see and what to do is in the release notes of [conductor-kernel 0.6.0](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel/releases/tag/conductor-kernel--v0.6.0) and [conductor-dev 1.10.0](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev/releases/tag/conductor-dev--v1.10.0).
- **Memory's audit log no longer holds memory text** (since memory 3.3.0). New entries hold a keyed fingerprint instead of a text, a preview or a query; the reason a person types for a decision stays readable. The suite makes the key by itself, for a new install and at the first start after an update, and gives it to memory's three containers, not to the terminal: the memory server and the terminal's memory connection write the log, the dashboard only reads. Without a usable key they do not start. The key is in the `secrets` volume and so in every backup. Entries from before the update keep their text: memory has a command that cleans them (`audit:clean`), but the suite does not run it.
- **Deleting or retiring a memory now covers every copy of it** (since memory 3.1.1), also while memories are being merged (3.3.1). A copy that an earlier version already brought back stays visible after the update; the [release notes](https://github.com/BulletproofSoftwareAI/bulletproof-memory/releases/tag/v3.1.1) say how to find it.

### Fixed

- **The backup works with Code Hardener connected.** Until 1.0.7 it stopped with "is owned by uid 0, not 7000", because connecting Code Hardener stored its two keys as root's files. New keys get the right owner, and an update repairs the keys of an existing install before it makes its backup.
- **A harmless command is no longer refused because its output was masked twice.** The suite and the governance plugin both hide secrets in a command's output. For a command of several parts, the second check could not read the two masks and asked for an approval.
- The Project page no longer says "Finished" and "100%" while the run is still in one of its phases. It says which phase, or how many gates are ahead, and that later phases can add tasks. A run that failed or was stopped has no percentage and no likely finish, and the page says that it stopped.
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
- **The conductor's hooks and scripts no longer load Python files from your project** (conductor-kernel 0.6.1, conductor-dev 1.11.1). A file such as `json.py` in the project's folder was imported and run. A `PYTHONPATH` you set yourself is still used by some of these calls.
- A Code Hardener scan without a usable result no longer replaces the conductor's recorded verdict, and a secret of low severity stays open until a person excepts it (conductor-dev 1.11.1).
- **A refusal by governance holds even when its record cannot be written** (governance 0.6.2). A delegation is refused when the ones before it cannot be counted.
- `bpc dossier` no longer counts requirements that share an id as proven, and refuses scan files it cannot read instead of copying them (compliance 0.4.1). `bpc dossier verify --require-complete` now fails when tracker entries have no id or share one, also for a dossier you made earlier.
- Memory: a memory whose copy is held for review stays where it is until the copy is released (3.4.1). No automatic step gives a memory an earlier expiry date (3.4.2). If you lower the sensitivity of a memory that has an expiry date in the dashboard, it gets the date of the new level: none for `internal` and `public`, 90 days for `sensitive`.
- Context guard's notices to the model are no longer shown on your screen (3.10.1). The status line shows the level as before.
- **The published parts lists name the npm packages.** Until 1.0.7 the SBOM of the node-services image and the licence list left out every installed npm package. The vulnerability scan did cover them. The release now stops when an installed npm package is missing from the SBOM.

### Good to know

- Updating needs no extra step: `memory-setup` adds two empty columns and indexes to memory's stores, and init makes the new key. Do not delete the key or replace it: fingerprints from before would no longer match.
- Memory's team mode (new in memory 3.2.0) is off, and the suite has no setting for it. The suite does not run memory's scheduled workflows.
- Memory (since 3.4.0) can send tasks to other agents over its HTTP bridge when it runs on its own. In the suite this is off, and the suite has no setting for it.
- **The Project page does not show yet that a run is paused at its token cap.** The Conductor keeps its note about the pause in a folder that the dashboard cannot read, and the page lists that as a problem. The session in the Terminal shows the pause and the command that goes on.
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
