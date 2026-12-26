# The Design tool

The dashboard's Design page writes, imports, revises and approves a design: how a product should
be built and look. It works as the PRD page does and shares its code, so
[prd-tool.md](prd-tool.md) also holds here for versions, two tabs, deleting and archiving,
damaged files and the audit log. This page says what is different.

## What a design is

- **A text in Markdown.** The template has the sections context, architecture, data, interfaces,
  security, visual language and tokens, decisions, and open questions.
- **Reference images**, up to 12 for each version, 2 MiB each and 8 MiB together.
- **A project folder**, and **a PRD or none**. The link is a detail like the title. It can change
  without a new version and is no part of what is approved.

The drafts, versions and approvals are in `design/` of the dashboard's own data directory
(`bphome-data`, which the backup saves). An image is stored once, under its SHA-256, for all
versions and designs that show it. The approved copy is in the project's repository:
`docs/design/<name>.md`, its images in `docs/design/<name>/`, and
`docs/design/<name>.approval.json`.

## Requirements

The page reads the requirement ids of the linked PRD (such as `FR-001` or `NFR-S001`), from its
approved version if there is one and else from its newest one. For each it shows the section of the
design that names it, or "Not named". It also lists ids in the design that the PRD does not have.

An id is one of `AC`, `BR`, `FR`, `INT`, `NFR`, `REQ`, `SEC`, `UR` and `US`, a hyphen, up to three
capital letters and a number, which can have parts or end in a letter: `FR-001`, `NFR-S001`,
`FR-1.1`, `AC-1a`. The Conductor's PRD check has no rule for ids, so this one is the page's own. An
escaped hyphen (`FR\-001`), or a dash or minus sign in its place, counts as the hyphen. A word that
only looks like an id (`REQ-AUTH-001`, `STORY-7`, `SEC001`, `FR 001`, `FR:001`, but also `SHA-256` or
the "US 3" of a sentence) is listed as not counted. So is an id with a character inside that nobody
sees, such as a soft hyphen, which the list shows as `FR-(U+00AD)001`. A range counts only the ids
that are written in full: `FR-001–004` counts `FR-001`, and the list names the range. Ids in a hidden
comment do not count, in a quote either. Hidden is what the page itself hides, so a `<!--` in code
hides nothing. One exception: a comment that opens inside bold text and closes after it is shown, but
the ids in it do not count.

What cannot be read is never shown as "none": the PRD's page says how many design records cannot be
read, and names archived designs as archived.

This compares ids. Whether the design answers a requirement is for the reader to judge.

## Images

- Only PNG, JPEG and WebP are taken. The file's bytes decide, not its name or the type that the
  browser sends. The file must be one whole image from its first byte to its last. SVG, HTML and
  files with something behind the image are refused. The pixels are not decoded.
- One bad file refuses the whole upload. Adding or removing images makes a new version.
- Names are made from the uploaded ones with `a-z`, `0-9` and `-` only.
- **What a file holds besides its picture is kept.** A photo can name the place, the time and the
  camera. The dashboard removes none of it, and it goes into the project with the image. Remove it
  before the upload if the project is shared.
- A stored image that is missing or changed is named on every version that shows it. Uploading the
  same file again repairs it, without a new version, while the newest version has it. This also
  works for a design that has all the versions it can have.
- An image is served only to a signed-in session, only when the named version has it, with a
  fixed content type, `nosniff` and a policy that runs nothing.
- The front door takes a larger body on `/design/images` only (9 MB) and `/design/save` (1 MB).
  A body has 20 seconds to arrive, and one more for each 64 KiB. One that stalls holds up no other
  request, and the page then says that the connection was too slow or stopped. This holds for every
  form of the dashboard.

## Approval

One SHA-256 covers the text and the names and bytes of all images, so an approval holds for exactly
that version. It is refused when an image is damaged. When the approved version is damaged later,
its text or an image, the page says so and offers to withdraw the approval, which takes the
handed-over copy back. On approval the dashboard writes
`design-<id>.json`, with the text and the images, into the volume in which it already hands
approved PRDs to the workspace.

In the Terminal, in the project's folder. Both commands refuse any other folder than the design's
own, `/work/<folder>`, unless `--here` is added:

- `bp-design place <id> <sha256>` checks the hash and writes the files. It follows no link, keeps a
  copy that was edited in the project, or an `approval.json` that it did not write, unless told
  `--replace`, and takes away an image that it placed and the approved version no longer has. Such
  an image that was edited in the project stays, and the command names it.
- `bp-design check <id> <sha256> docs/design/<name>.md` ends with status 0 only when the project has
  exactly the approved files and the Conductor's record (`approved_sources.design` in
  `conductor-state.json`) has the approved SHA-256 and names this file. An agent can write
  the record, so this is a comparison, not a proof. The id and the SHA-256 come from the page's
  command, never from the project, where an agent can write every file.

A program that runs as the Terminal's user can fake what the Terminal shows. The dashboard's page is
the place to trust for what is approved.

## What the Conductor does with it

The page gives a command with the design's path and its approved SHA-256 (`--design` and
`--expect-design-sha256`, since conductor-dev 1.10.0), and with those of the linked PRD when that is
approved for the same folder. The Conductor makes the SHA-256 in the same way as the dashboard, from
the text and all images (contract `bp-design/1`). When it differs, or when the images' folder holds
another file, the run does not start. The Conductor writes the path and the SHA-256 to
`conductor-state.json` (`approved_sources`) and compares again when the run is resumed and before a
release. For the release the text and the images must be committed.

It names the design and its images to the architect, but nothing records whether an agent read them,
and nothing checks that the build meets the design. It does not know who approved the SHA-256 or
whether the approval was withdrawn since. An agent can write its record. Look at the architect's
plan before you accept it.

`.conductor/design.json` holds the design gate's rules and tests. The state that the workspace
exports to the dashboard names the run's gates and their results but not those rules. So the page
shows the result of the design gate when the export has one, says that the rules are not connected,
and gives the command that shows them in the Terminal.
