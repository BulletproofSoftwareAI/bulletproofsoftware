# The data behind the project status page

The conductor writes a project's state to `/work/<project>/conductor-state.json`. An optional second file beside it, `project-plan.json`, adds tasks and estimates that are kept outside the conductor. The project-state exporter (`docs/dashboard.md`, "The project-state exporter") reads both and sends them to the home app as one more field of its summary, `current.progress`.

Every field here is optional. A state file without them gives the summary it always gave, plus empty new fields. Both files are untrusted text.

## Fields of the state file

Names already in the kernel's `workflow-state.schema.json` are reused.

| Where | Field | Form | In the kernel schema |
|---|---|---|---|
| a task | `area` | text | new |
| a task | `estimate_hours` | number, 0 to 10000 | new |
| a task | `started_at`, `completed_at` | time | `completed_at` in a description only |
| a blocked task | `blocked_reason` | text | yes |
| a blocked task | `blocked_since` | time | yes |
| an unfinished task | `waiting_for` | a decision's id, `owner`, or the name of someone outside | new |
| a decision | `date` | time (an open decision may have `raised_at`) | new |
| a decision | `choice`, `decided_by` | text | new |
| the file | `releases` | list of `{version, released_at, summary}`; without `released_at` it is planned | new |

A task is an entry of `task_queue`, `completed_tasks`, `failed_tasks` or `blocked_tasks`: an object, or a plain string that is its id or name. Its id is `id`, else `task_id`; its name is `name`, else `description`, else `title`, else `task` when that is text. A `task` without an id may also be the id of another entry. A decision is an entry of `open_decisions`, or of `decisions` (a list, or an object from id to record); its text is the first of `question`, `decision`, `detail`, `topic`, `text` and `ruling` that has any, and its id only when none has. Phases come from `phase_history`: `phase`, `name`, `started_at`, `completed_at`.

A time is an ISO 8601 date (`2026-12-01`, its first second) or date and time (`2026-12-01T10:00:00Z`), in the years 2000 to 2099. Without an offset it is UTC.

```json
{
  "task_queue": [
    {"step": 4, "name": "Pay by card", "agent": "builder", "status": "blocked",
     "area": "Payments", "estimate_hours": 6}],
  "completed_tasks": [
    {"name": "Sign in", "area": "Accounts", "estimate_hours": 3,
     "started_at": "2026-12-01T08:00:00Z", "completed_at": "2026-12-01T11:30:00Z"}],
  "blocked_tasks": [
    {"step": 4, "name": "Pay by card", "blocked_reason": "No provider chosen",
     "blocked_since": "2026-12-02T09:00:00Z", "waiting_for": "D-7"}],
  "decisions": {
    "D-5": {"question": "Send text messages?", "date": "2026-12-01", "choice": "Not in version 1",
            "decided_by": "owner"}},
  "releases": [
    {"version": "0.1", "released_at": "2026-12-01T16:00:00Z", "summary": "Sign in"},
    {"version": "1.0"}]
}
```

### One task, one entry

The same id is the same task. So is the same name, unless both entries have an id, or a `step` and not the same one: "Code review" of step 2 and "Code review" of step 5 are two tasks. Upper and lower case are alike. A task named in several lists is sent once, in the furthest of these states that a list gives it: `todo`, `in_progress`, `blocked`, `failed`, `skipped`, `done`. The status words `partial` and `completed_unvalidated` count as `in_progress`; a word the exporter does not know counts as `todo`.

Sometimes only a name says that two entries are one task, with no id and no step on both sides to confirm it. The exporter joins them, but the counts can then be wrong, so it says so in `progress.problems` and sets `partial` when:

- they stand in one list, or
- they stand in different lists with different states, or
- several tasks have the name.

One name several times among the finished tasks has a line in `problems` but is not partial: at worst, finished work is counted too low.

A failed and a finished entry that only share a name count as one task that was tried again when the files show it: neither has an id or a step, the `area` is the same, and `completed_at` of the finished one is later than every time of the failed one (`failed_at` or its `completed_at`, one of which it needs, and `started_at`). That is not partial either.

With the same `id`, or the same name and `step`, they are one task in the state that came last. An id or a step given several times counts with its last failure and its last finish.

When nothing shows which came last, both entries stay, the failed one is visible, and the summary is partial: a time is missing, both are equal, or one is a date alone and the other falls on that day. A date alone, and also exactly 00:00 UTC, can be any moment of that day in UTC.

An `id` or a `step` on every entry prevents all of this.

### Open or decided

An entry of `open_decisions` is open, and a record in `decisions` is decided, unless it says something else itself. It is decided with a `choice`, or when its `status` is one of these words: `resolved`, `decided`, `closed`, `answered`, `done`, `completed`, `accepted`, `approved`, `rejected`, `superseded`, `withdrawn` or `cancelled`. A date (`2026-11-14`, also with a time) or an id (`D-006`) may follow the word, both also after `by` or `on`, and then an explanation after a colon or in brackets (`closed 2026-11-14: delivered`). The explanation takes it back when it begins with a doubt, such as `not yet`, `to be confirmed`, `pending`, `awaiting`, `waiting for`, `subject to`, `partly`, `until`, `temporarily`, `ask Ann` or `TBD`, or when the status says `reopen` anywhere; `resolved: Ann chose open source` is decided. The list of doubts is in the exporter (`DOUBT_FIRST`) and cannot be complete.

Any other status, such as `closed for now`, `resolved by Ann` or `largely resolved`, leaves the entry what its list makes it: open in `open_decisions`, decided in `decisions`. A record in `decisions` is open when its status begins with `open`, `reopened`, `pending` or one of those doubts, or when it begins with a finished word and has a doubt before the explanation (`approved pending legal`) or at its beginning. Every status is sent and shown.

`resolution`, else a `ruling` that is not already the text, is read as the choice, and `resolved` as the date, of a decided entry; without a status, either of them also decides it. `resolved: false` keeps an entry without a `choice` open. So does a choice or a resolution that is only a placeholder (`TBD`, `none`, `n/a`, `unknown`) or begins with one of the doubts above (`to be decided`, `pending legal`); `None of the two` is a choice. `raised_at` is the date of an open one only. When a decision is open in `open_decisions` and decided in `decisions`, the decided record counts: the status and the date of the open entry are not shown for it, also when the record has none of its own.

## The plan file

`/work/<project>/project-plan.json`:

```json
{
  "schema": "bp-project-plan/1",
  "tasks": [
    {"id": "T-12", "name": "Pay by card", "estimate_hours": 6, "area": "Payments"},
    {"name": "Write the manual", "estimate_hours": 8, "area": "Manual", "status": "pending"},
    {"name": "Order the sign", "status": "blocked", "waiting_for": "The sign maker"}
  ]
}
```

`schema` and `tasks` are required. A task takes the fields of a state file's task and the same status words. It is read for the current project only.

**When both files name the same task, the state file wins** for every field it has, and the plan fills in only what is missing. The plan's `status` is used only for a task that the state file does not have, so a plan can never mark the conductor's task as finished. A name alone is enough to find the task when only one has it.

A plan file that cannot be used (not JSON, half written, another `schema`, a link, larger than 2 MB) is left out whole. The summary then says why in `progress.problems` and sets `partial`.

## What the exporter sends

`current.progress`:

```json
{"tasks": [{"id": "T-12", "name": "Pay by card", "state": "blocked", "area": "Payments",
            "estimate_hours": 6, "blocked_reason": "No provider chosen",
            "blocked_since": 1796202000, "waiting_for": "D-7"}],
 "tasks_total": 1, "partial": false,
 "decisions": [{"id": "D-7", "text": "Which provider?", "open": true, "date": 1796115600}],
 "decisions_total": 1,
 "releases": [{"version": "1.0"}], "releases_total": 1,
 "phases": [{"label": "1", "name": "Plan", "started_at": 1796115600}],
 "ended": null,
 "plan": {"updated_at": 1796202000.0},
 "unread": [],
 "problems": []}
```

- Times are Unix seconds. A field without a value is left out, except the ones above that are always there; `plan` is `null` without a usable plan file.
- Decisions: the open ones first, then the newest. Releases: the planned ones first, then the newest. Phases: the last ones, in the file's order.
- `blocked_reason` and `blocked_since` are sent only for a blocked task, `completed_at` only for a finished one, `waiting_for` only for one that is neither finished nor skipped.
- `unread` names `decisions` or `releases` when some of them could not be read: an entry that is missing is then not a gone one.
- A reader must not call a run finished while `ended` is null and the last entry of `phases` has a `started_at` and no `completed_at`, or, for a run with phases, a gate is waiting (`pending`, `in_progress` or `ambiguous`), also when `ended` is `finished`, or the state file has `phases_planned`: while `milestones` names later phases, for a run with phases also when `ended` is `finished`, or `ended` is not recorded, the end is not known. A state file without `phases_planned` is read as before. It must never call a run finished whose `ended` is `stopped`: the conductor says that the run failed, was cancelled or was stopped. `ended` is `finished` when the conductor says `workflow_complete`, a `workflow_status` or `status` of `completed`, `complete` or `released`, or a completed step in phase 7; that is its own rule, and the first completed step of phase 7 already counts. Accepted limit: a complete run with a gate left pending is not shown as Finished. The reason: the conductor lists the tasks of a phase only when it begins, so all listed tasks can be done with most of the work still ahead. The page then shows no percentage and no finish.
- `partial` is true when tasks are missing from the list or cannot be told apart: more than the limits allow, a task list out of form, a plan file that could not be used, or a match by name alone (above). A reader must not take a missing task for a removed one.
- A value out of form (a wrong type, NaN, a number or time out of range) is left out alone, with one counted line per field in `problems`.

| Limit | Value |
|---|---|
| Each file | 2 MB, a regular file with one link, never reached through a link |
| Tasks read per list, and sent | 1000 |
| Decisions, releases, phases sent | 50, 24, 24 |
| Names, reasons, choices, texts | 300 characters |
| Ids, areas, `waiting_for`, `decided_by`, owners, versions, phase names | 120 characters |
| `progress` | 240 KiB; decisions, releases and phases take at most half, and tasks are left out from the end |
| The whole answer | 512 KiB, as before |

### What holds a run up

Three more fields of `current`, outside `progress`:

```json
{"pause": {"since": 1796202000, "text": "The run used 121.4M of its 120M tokens.",
           "resume": "/conductor-dev:conduct resume --token-cap 180M"},
 "must_fix": {"stopped": false, "total": 1,
              "items": [{"id": "SEC-4", "title": "Sessions never expire", "severity": "HIGH",
                         "phase": "2", "gate": "post_ciso"}]},
 "usage": {"input_tokens": 1240000, "output_tokens": 86000, "cost_usd": 9.4}}
```

- The exporter is another user than the conductor, which says that a run is paused in two files of the run's folder and not in the state file. The first one below alone decides when it can be read and is in its form; the second counts only without it.
- `.conductor/runs/token-cap-status.out` (JSON, since conductor-kernel 0.7.1) can be read by others. It is `{"paused": false}` while the run is not paused, and then `pause` is `null` without a line in `problems`. While it is paused: `{"paused": true, "since": "2026-12-29T12:00:00Z", "used": 121400000, "cap": 120000000}`. `since` and `text` come from it; a figure the Conductor does not know is null there, and the pause still counts. A file that cannot be read, is a link or is not in this form counts as not there; without the second one `pause` is then `null` and `problems` says that it is not known. Known limit: `.conductor` or `.conductor/runs` without read permission for the exporter, for example with mode 0711, gives the same answer, although the file itself could be read.
- `.conductor-cache/TOKEN-CAP-PAUSED.txt` is the conductor's note for its own user. The Conductor creates that folder closed (0700), so without the first file, as with an older Conductor, the exporter cannot tell whether a run is paused: `pause` is `null` and `problems` says that it is not known, also for a run that goes on. In a folder that lets others pass through (0711) the note's being there is enough. The note belongs to the user who runs the conductor and others cannot read it, so `text` and `resume` are usually `null`: the page then shows the command with a place for the new cap. At most 8 KB of the note are read, and `resume` is sent only when it is the conductor's own resume command.
- `must_fix` holds the entries of `review_budget.open_items` with the status `blocks_run`, the worst first and those without a known severity before them, at most 24, with `total` for all. It is `null` when the file has no `review_budget` or one that cannot be read; an empty list means that none is open. `stopped` is true when the review budget stopped the run.
- `usage` holds the figures of `token_budget`, else of `cost_tracking`: what the run's agents wrote, not a count.
- An older exporter sends none of the three, and an older home app ignores them.

### Different versions

The summary keeps its schema name, `bp-project-state/1`, and every field it had. An older home app ignores `progress`; an older exporter does not send it, so a reader must treat it as optional. A reader must also ignore fields it does not know and take an unknown task state as `todo`.

## What the dashboard keeps and computes

`home/bphome/projectstatus.py`. The collector compares each summary with the last one and writes what changed to `project-history-0.json` to `-7.json` in the volume `bphome-data`, one file per project (`bp-project-history/1`, 0600).

- **Kept:** per UTC day the tasks and hours done and planned (400 days), the last 200 events, and the tasks, decisions, gates and releases of the last summary. A file is at most 2 MiB. A ninth project takes the file of the one that changed longest ago.
- **Written** only when something changed or a new day began, atomically: a crash leaves the old file. A failed write is one line in the log, and the next summary is compared with the same last one. A file with other content is named in the log and kept while another is free. One that cannot be read is tried again each time, and for a day no new project begins, because its history may be in that file. Of two files of one project the newest counts.
- **A wrong clock:** a time before the last recorded change is not believed for a day, so a moment with an early clock costs no recorded day. After that the history goes on from the earlier time, without the days after it.
- **Not recorded:** a partial summary, because a task missing from it is not a removed one. Decisions or releases in `unread` stay as they were.
- **Backup and versions:** a backup saves the files with the volume. A way back to an older version restores the archive made before the upgrade, so the history made since then is gone; an older home app ignores the files. A file of a newer schema is never read or replaced.
- **When a task was finished:** `completed_at`; without it, the time the dashboard saw a task it knew as unfinished become done. It is unknown for a task that was already done when the dashboard first saw it, such as old work that a plan file adds. Such a task counts in the percentage, but in no day, no recent work and no forecast, and makes no "Finished" event. So does a task that was added and finished between two summaries. `recent.undated` counts them all.

`status_page(band, history, approvals, audit_log, now)` gives the page everything. Rules that show on the page:

- **Completion** counts hours when every task has an estimate, else tasks. Skipped tasks are not counted. It is 100% only when every task is done.
- **A partial summary** has `live.partial` with a sentence for the page, `complete.partial` true, no percentage, no forecast and no timeline. The other numbers are marked as those of the listed tasks. The chart is then the recorded one.
- **Forecast:** the hours left at the pace of the last 14 days, today included, or of the days since the first dated work of a younger project (all 14 when a finished task has no date). The earliest and latest dates take the best and the worst 7 days in a row of those, or the whole time when that was faster or slower than each of its weeks, so the likely date is never outside them; a project younger than a week has neither. There is no forecast with fewer than 5 tasks finished on known days of the 14, without estimates, without hours left on the unfinished tasks, without work in the 14 days, or beyond ten years. After a week without work there is no latest date. How long a decision will take is not predicted.
- **Areas** are taken one after the other, in the order the tasks name them, for their likely dates.
- **Waits:** you, for approvals, tasks whose `waiting_for` is a word for the project's owner, and open decisions whose `owner` is one or missing; the agent, for tasks in progress; `other`, for any other `waiting_for` or `owner`. The words, in upper or lower case, are `you`, `owner`, `user`, `operator` and `admin`, the last four also with `the`. The home app does not know who reads the page, so a name can be the reader's (`TBD`, `none`, `nobody`, `unknown` and `agent` are no names, and count as no owner): the page shows it ("Waits for Ann", under "Named"), and `waits.named` counts these decisions beside your own. A task that waits for an open decision is counted with the decision.
- **Old data:** `live` is null unless the summary is current. `chart` then holds the recorded days, with `recorded_until`.

## Where the fields come from

- conductor-kernel 0.7.0 has the fields in `schemas/workflow-state.schema.json`: `area`, `estimate_hours`, `started_at`, `completed_at` and `waiting_for` of a task, an open decision as an object with `id` and `question`, `question`, `date`, `choice` and `decided_by` of a decision, and `releases`. An entry of `task_queue` must keep to one form: with both `step`, `name`, `agent`, `status` and `id`, `description`, `status` it matches two and is refused.
- conductor-dev 1.13.0 tells the conductor to write them (`agents/conductor.md`, "Progress in the state file"). A run that began with an older version has only what was written then.
- The schema also has `skipped_gates`, the gates that did not run and why. The exporter does not read it.

A pause at the token cap comes from `.conductor/runs/token-cap-status.out`, which conductor-kernel writes since 0.7.1 (above, "What holds a run up"). With an older one the exporter can usually not tell whether a run is paused.
