# The PRD tool

The dashboard's PRD page writes, imports, revises and approves a PRD (product requirements
document). The Conductor then builds from the approved version. This page says how that works
and which limits it has.

## Where a PRD lives

- **The dashboard keeps the drafts**, every saved version and the approval, in `prd/` of its own
  data directory (`bphome-data`, which the backup saves). Each PRD has an id of 32 hex digits
  that never changes; a design can link to it ([design-tool.md](design-tool.md)).
- **The project's repository holds the approved copy**, `docs/prd/<name>.md`, beside
  `docs/prd/<name>.approval.json` (id, version, SHA-256, date, approver id). That copy is the
  source of truth for the project: the Conductor and every other tool read it there, and it is
  committed with the code.
- An edit made in the repository comes back by importing the file as a new version.

## Who may write, and through which boundary

The dashboard cannot read or write `/work`, and this tool does not change that.

1. On approval the dashboard writes one file, `prd-<id>.json`, with the approved text and its
   SHA-256, into the volume in which it already hands its decisions to the workspace. The
   workspace mounts that volume read-only. No new volume or mount is needed.
2. The user runs `bp-prd place <id> <sha256>` in the Terminal, inside the project's folder. It
   runs as the workspace's own user and writes the two files above.

`bp-prd` accepts a handed-over file only when the dashboard's account owns it, it is one regular
file, its id and SHA-256 are the ones asked for, and the text has that SHA-256. It never follows
a link. It does not overwrite a copy that was edited in the project, or an `approval.json` that it
did not write, unless told to (`--replace`), and it never replaces the copy of another PRD. The
handed-over file names the PRD's folder: in any other folder than `/work/<folder>`, `place` and
`check` refuse unless told to (`--here`). A file handed over by an earlier version of the dashboard
has no folder and is refused until the dashboard's next start, which writes it again.

## Versions and approval

- A save makes a new version. A version never changes afterwards.
- **Approved** means: the signed-in admin approved one version, named by its number and the
  SHA-256 of its exact bytes, both carried in the form that showed it. Each approval and
  withdrawal has a line in the audit log with that number and SHA-256, written before it takes
  effect.
- **An edit after approval** makes a newer version that is not approved. The approval stays on
  the old bytes, and the page says that the newest version differs and shows the difference.
- **Withdrawing** removes the handed-over file. A copy already placed in a project stays there;
  `bp-prd check` then fails and says that it is not approved.
- When the dashboard starts it writes the handed-over files again from its own record.

## Deleting and archiving

Both start from the PRD's own page and ask first. Like an approval they are written to the audit log
before they take effect, with the newest version's number and SHA-256, and a PRD that changed after
the question was shown, its title and folder included, is asked about again.

- A PRD that was **never approved** can be deleted, with all its versions. There is no way back.
- A PRD that was approved once, even if the approval was withdrawn since, can only be **archived**.
  It leaves the list and the handed-over file is removed, so `bp-prd` refuses it. Its versions and
  its approval stay in its record. It can be read and restored, and nothing else; restoring brings
  a standing approval back, and the file with it. Its file name in the project stays taken.

## How the build is tied to the approved bytes

`bp-prd place` checks the SHA-256 before it writes. The command that starts the Conductor has the
same SHA-256 (`--expect-sha256`, since conductor-dev 1.10.0): when the file differs, the run does
not start. The Conductor compares again when the run is resumed and before a release, and for the
release the file must be committed. It also records the path and the SHA-256 of the PRD that it read
(`prd_intake` in `conductor-state.json`). `bp-prd check <id> <sha256> <file>` compares the three:
the approval, the file in the project, and the Conductor's record, and ends with status 0 only when
all three have the same SHA-256 and the record names this file.

The id and the SHA-256 come from the PRD page's command, never from the project, where an agent
can write every file. They and the file's name must all be those of an approval that is still
valid; a withdrawn or replaced one fails.

This is a comparison, not a proof. The Conductor's record is a file that an agent can write, so a
match says what the record names and not what was built. The Conductor compares the file with the
SHA-256 it was given. It does not know who approved that, or whether the approval was withdrawn
since, and without the option a person can still start it from any file.

A program that runs as the Terminal's user can also fake what the Terminal shows, for example with
a function named `bp-prd` in the shell's profile. No code in the workspace can fully prevent that.
The page in the dashboard is the place to trust for what is approved: the workspace can neither
write its record nor the handed-over files.

## Concurrent edits, limits and damaged files

- A save names the version, the title and the project folder it started from (the form's field
  `base`: `<version> <folder> <title>`, or `0` for a new PRD). When a newer version exists, or the
  title or the folder was changed without one, nothing is saved, the typed text is shown again, and
  the page shows what changed. A title or folder that the user left alone takes its new value.
- The editor asks before it is left with a change in any of its fields.
- One save runs at a time, however often the button is pressed. A form that was opened before a new
  sign-in saves nothing, and the typed text is shown again with a form that is good.
- 256 KiB and 10,000 lines for each version, 200 versions for each PRD, 100 PRDs. Archived
  ones do not count, and their number has no limit. The front door
  takes a larger form on `/prd/save` only. Every other form keeps its 8 KB limit.
- Text must be UTF-8 without control characters; the refusal names the line. Line ends are
  stored as LF.
- Every read checks a version against its recorded SHA-256. A damaged version is named as
  damaged and cannot be shown, approved or used as a base; its page leads to the versions that
  can still be read. A damaged record affects that PRD only.
- When the approved version is the damaged one, `bp-prd` can still accept the copy that was handed
  over before. The page says so and offers to withdraw the approval, which removes that copy.
- The editor measures a pasted text before it sends it, as it does a chosen file. One that is too
  large stays in the field.
- The editor's fields are locked while a save waits. Just before it sends a save it asks whether the
  dashboard answers. When the connection fails in the short moment after that, the browser shows
  its own error page; the Back button leads to the editor, and it depends on the browser whether
  the typed text is still in it.

## Hostile text

A PRD may come from anywhere, and both a browser and agents read it.

- The preview is a small renderer of the app's own. It escapes everything, passes no HTML
  through, loads no image, links only `http` and `https`, and shows each link's address.
- What an agent would read and a person would miss is made visible: HTML comments, invisible
  characters and characters that reverse the reading direction. A wide line of code scrolls
  sideways in the preview, so code beyond column 120 is listed with them. The list has at most 20
  places; the exact text wraps and shows every line whole.
- The renderer and the comparison take bounded time on any input.
- The command to paste holds only an id, a SHA-256 and a checked folder name, never PRD text.
- None of this makes the text safe to obey. An approver must read it: the agents treat an
  approved PRD as the request to build.

## Section 3.6, Intent Engineering

The template has all sections of the Conductor's `prd/v1` list, 3.6 included. The page lists the
sections that are missing or empty and the bracketed places still to fill in. A missing 3.6 is a
warning and never blocks an approval; the Conductor asks for the intent or derives it.
