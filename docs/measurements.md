---
title: bulletproofsoftware, Milestone 1 measurements and the first estimate (Task 1.6)
project: Bulletproof
type: measurements
status: arm64 measured natively 2026-11-14 (before Task 1.7); amd64 measured natively 2026-11-14 on a GitHub-hosted runner (with Task 1.7 slices 1 and 2); the two runs are at different commits; estimate re-done 2026-11-15 after Tasks 1.7 and 1.8 (no new image measurement since Task 1.8); per-service containers table started 2026-11-16 (plan Revision 8 step A, one provisional row, stack run pending)
date: 2026-11-14
tags: [bulletproof, docker, measurements, estimate, task-1.6]
repo_path: ~/Code/bulletproof/bulletproofsoftware/docs/measurements.md (github.com/BulletproofSoftwareAI/bulletproofsoftware)
---

> [!info] Canonical copy
> This file, `docs/measurements.md`, is the canonical copy. It carries plan Task 1.6 ([docs/plan.md](plan.md), as Revisions 2 to 5 change it). The tables come from `build/measure.py`; the raw record of each run sits beside this file in `docs/measurements/`. Task 7.1 adds its arm64 tool gaps here, and Task 10.1 takes its minimums from here.

# Scope

These are numbers for **Milestone 1 without Tasks 1.7 and 1.8** (Revisions 4 and 5): the six containers `compose.yaml` defines today. They are the one-shot `init`, the vendor stores `postgres`, `qdrant` and `valkey`, `python-services` (event-router v1.1.3 under s6) and `front` (Caddy). They say nothing yet about the full stack. Milestones 2 to 7 add the Node services, the browser, the workspace with Claude Code, and the code hardener stack.

Each architecture is measured on its own hardware (Revision 3). Every number carries "native" or "emulated". There is no emulated number in this file.

# How it is measured

```
python3 build/stage_component.py event-router        # staged at the components.lock commit
docker compose --env-file dev.env pull postgres qdrant valkey markdown-for-agents
python3 -I build/measure.py --json FILE --markdown FILE
```

`build/measure.py` creates nothing until its preflight passes. The preflight checks a clean tree, the staged commit (e6a6e87, tag v1.1.3), the vendor images being present (the script never pulls), and no image already carrying its tag. It runs under its own compose project, `bp-measure-<12 hex>`, and tags its own images `measure-<12 hex>`, so the developer's `:dev` images are never replaced. The front door gets a random loopback port from `compose.test.yaml`. On success, failure or interrupt it removes the project's containers, volumes and networks (`docker compose down -v --remove-orphans`, then the harness's leftover check by name and label) and the images it built. Nothing else is removed.

- **Size:** `docker image inspect --format '{{.Size}}'`. On this Docker (the containerd image store) that figure is the unpacked size on disk, the "DISK USAGE" column of `docker image ls --tree`. It is not the compressed download ("CONTENT SIZE"): for the `:dev` images, init is 103 MB against 25.7 MB, python-services 179 MB against 42.3 MB and front 175 MB against 44 MB. Another image store can report `.Size` differently, so the record names the store. Compare amd64 sizes to these only when the store matches.
- **Cold build:** `docker compose build --no-cache SERVICE`, one image at a time, timed with a monotonic clock.
  - *Cold:* every Dockerfile step runs again. No earlier layer is reused, and no Dockerfile has a BuildKit cache mount (the script counts `--mount=type=cache`: 0). Every download a step makes happens inside the timed build: the Wolfi packages (`apk add`, every image), event-router's Python packages (`pip install`, python-services), and Caddy's Go modules plus its compile (`go mod download`, `go build`, front).
  - *Not cold:* the base image `cgr.dev/chainguard/wolfi-base` (pinned by digest) was already in the local image store before each build (recorded per image as `base_images_present_before_build: true`), so its download is not in these times. The Go toolchain and the third-party archives in `build/third-party.lock` are fetched by the build and are in them. BuildKit's own build cache from earlier builds is not removed; `--no-cache` only stops it from being used.
- **Start to ready:** from `docker compose up -d` (no build, no pull) until the container harness's own rule passes (`tests/container/compose_harness.py`, `Stack.wait_healthy`). That means `GET /healthz` answers 200 and every long-running service is running, healthy where it has a check, and the one-shot `init` has exited 0. An open port never counts as ready. Polled every 0.5 s.
- **Idle RAM:** 5 readings of `docker stats --no-stream` 3 s apart, after ready, per container (median and max) and in total (the median and max of the per-reading sums). The readiness rule is checked again after the last reading.
- **Native or emulated:** native only when the image's architecture, the Docker server's and the host's (`uname -m`) are the same.

# arm64 (Apple Silicon), native

Machine: an Apple M4 Max Mac, 16 CPUs, 128 GiB memory. Docker Desktop is given 12 CPUs and 62.7 GiB. This is a far bigger machine than Decision 3's target laptop (16 GB, Docker given 8 GB), so build and start times there will be longer. The memory figures are what the containers use, not what the machine has. The 1-minute load at each build's start was 3.7, 5.4 and 11.7.

Command, as run:

```
python3 -I build/measure.py --json <scratch>/measure-arm64.json --markdown <scratch>/measure-arm64.md
```

The record is [docs/measurements/2026-11-14-arm64.json](measurements/2026-11-14-arm64.json). The whole run took 382 s of wall time (`/usr/bin/time -p`: real 382.31). Afterwards, no container, volume, network or image of project `bp-measure-36c59b653f08` was left, and the three `:dev` image IDs were unchanged.

### arm64, native

Measured 2026-11-14T07:48:42Z at commit `8aa365b88a4224bc4e9403451eddba1084e7f2c4` (clean tree) with `python3 build/measure.py --samples 5 --interval 3 --ready-timeout 300`.

| Machine | |
|---|---|
| Host architecture (`uname -m`) | arm64 |
| Docker server architecture | arm64 |
| Host | Darwin 27.2.0, Apple M4 Max, 16 CPUs, 128.0 GiB memory |
| Given to Docker | 12 CPUs, 62.7 GiB memory |
| Docker | Engine 29.9.3, Compose 5.7.0, buildx v0.38.1, Docker Desktop, image store overlayfs (io.containerd.snapshotter.v1) |

| Image | Kind | Architecture | Mode | Size (bytes) | Size (MB) | Cold build (s) |
|---|---|---|---|---:|---:|---:|
| init | own | arm64 | native | 102635728 | 102.6 | 68.4 |
| python-services | own | arm64 | native | 179300890 | 179.3 | 80.5 |
| front | own | arm64 | native | 174751494 | 174.8 | 186.5 |
| postgres | vendor | arm64 | native | 662104858 | 662.1 | not built (vendor image) |
| qdrant | vendor | arm64 | native | 288196777 | 288.2 | not built (vendor image) |
| valkey | vendor | arm64 | native | 62138802 | 62.1 | not built (vendor image) |
| own images, total | own | | native | 456688112 | 456.7 | 335.4 |

| Stack | Mode | Value |
|---|---|---:|
| Start to ready (s) | native | 18.0 |

Idle RAM, 5 samples of `docker stats --no-stream` 3 s apart, after ready:

| Container | Mode | Median (MiB) | Max (MiB) |
|---|---|---:|---:|
| front | native | 13.1 | 13.1 |
| postgres | native | 21.1 | 22.8 |
| python-services | native | 65.8 | 65.9 |
| qdrant | native | 80.3 | 82.0 |
| valkey | native | 3.7 | 4.2 |
| **total** | native | **185.7** | **186.0** |

Not running after ready (one-shot, exited 0): init.

# amd64 (GitHub-hosted runner), native

Machine: a GitHub-hosted `ubuntu-latest` runner, 2 CPUs, 7.7 GiB memory, all of it given to Docker. It is close to Decision 3's target for memory (Docker given 8 GB) and far smaller than the arm64 machine above. The 1-minute load at each build's start was 4.0, 3.4 and 3.0.

Run by hand as workflow `Measure` (`.github/workflows/measure.yml`), Actions run 43601555074, with the repository secret `BP_COMPONENT_READ_TOKEN` (a read-only key for the private component repo). The record is [docs/measurements/2026-11-14-amd64.json](measurements/2026-11-14-amd64.json), copied from the run's log between `BEGIN measure.json` and `END measure.json`.

**Read these next to the arm64 numbers with care. Three things differ besides the architecture:**

1. **The commit.** arm64 was measured at `8aa365b`, before Task 1.7. amd64 was measured at `1c05f62`, which holds Task 1.7 slices 1 and 2: `front` now runs s6, Caddy and the home app (a Python process), and `/healthz` passes only when every light is green. So `front`'s idle RAM (53.4 MiB here against 13.1 MiB) and the start-to-ready time are not like for like. arm64 has not been measured again at this commit.
2. **The size figure.** The amd64 sizes are about a quarter of the arm64 ones for the same images (init 27.3 MB against 102.6 MB). They are close to the compressed sizes noted under "How it is measured" (25.7, 42.3 and 44 MB for the arm64 `:dev` images), so this Docker very likely reports the compressed size in `.Size` where Docker Desktop reports the unpacked size. That is an inference from the numbers, not something checked on the runner. Do not compare sizes across the two tables.
3. **The base image.** On the runner the Wolfi base image was not in the local store before any build (`base_images_present_before_build: false`), so its download is inside the amd64 build times. On arm64 it was already present.

### amd64, native

Measured 2026-11-14T13:55:50Z at commit `1c05f6293cff76ca2282ce59944fccccdf27517f` (clean tree) with `python3 build/measure.py --samples 5 --interval 3 --ready-timeout 300`.

| Machine | |
|---|---|
| Host architecture (`uname -m`) | x86_64 |
| Docker server architecture | amd64 |
| Host | Linux 7.0.0-1019-azure, AMD EPYC 7763 64-Core Processor, 2 CPUs, 7.7 GiB memory |
| Given to Docker | 2 CPUs, 7.7 GiB memory |
| Docker | Engine 29.4.2, Compose 5.1.3, buildx v0.38.2, Ubuntu 26.04.1 LTS, image store overlayfs (io.containerd.snapshotter.v1) |

| Image | Kind | Architecture | Mode | Size (bytes) | Size (MB) | Cold build (s) |
|---|---|---|---|---:|---:|---:|
| init | own | amd64 | native | 27270253 | 27.3 | 14.8 |
| python-services | own | amd64 | native | 43619299 | 43.6 | 25.9 |
| front | own | amd64 | native | 57022139 | 57.0 | 183.4 |
| postgres | vendor | amd64 | native | 161305421 | 161.3 | not built (vendor image) |
| qdrant | vendor | amd64 | native | 72598739 | 72.6 | not built (vendor image) |
| valkey | vendor | amd64 | native | 17496748 | 17.5 | not built (vendor image) |
| own images, total | own | | native | 127911691 | 127.9 | 224.1 |

| Stack | Mode | Value |
|---|---|---:|
| Start to ready (s) | native | 18.9 |

Idle RAM, 5 samples of `docker stats --no-stream` 3 s apart, after ready:

| Container | Mode | Median (MiB) | Max (MiB) |
|---|---|---:|---:|
| front | native | 53.4 | 53.5 |
| postgres | native | 23.8 | 24.4 |
| python-services | native | 59.2 | 59.5 |
| qdrant | native | 17.9 | 19.4 |
| valkey | native | 8.1 | 8.4 |
| **total** | native | **163.0** | **163.3** |

Not running after ready (one-shot, exited 0): init.

# Against the 8 GB target (Decision 3)

| | Value |
|---|---:|
| Target: memory given to Docker (Decision 3) | 8 GB (8192 MiB read as GiB; 7629 MiB read as 10^9 bytes) |
| Measured idle RAM, Milestone 1 stack, arm64, max of 5 readings | 186.0 MiB |
| Share of the target | 2.3% (2.4% of 7629 MiB) |
| Measured idle RAM, amd64, with Task 1.7 slices 1 and 2, max of 5 readings | 163.3 MiB |
| Share of the target | 2.0% (2.1% of 7629 MiB) |

Milestone 1 idles at about 2% of the target. That does not show the full stack fits, because most of its memory arrives later: Node services, Chromium for markdown-for-agents, Claude Code in the workspace, and the code hardener stack (now in release one, Revision 5). The numbers are idle numbers, taken with no first-start work, no requests and no data. Task 2.12 stays conditional: this measurement does not trigger it, and a re-measurement once everything is in decides.

# Per-service containers (plan Revision 8)

Plan Revision 8 gives each service its own container, all Python services running the one `python-services` role image without s6: the service's gateway is the entrypoint and `docker-init` is PID 1. Step A moves event-router into `-event-router`. `build/measure.py` follows (call 8):

- Each role image is built once, through the one service that carries its `build:` key (`python-services` through `event-router`). The image rows record that service as `built_by`.
- The idle RAM table has one row per running container, with the image it runs, so two containers of one image are two rows.
- The idle median total is set against the 8 GB target, read as 8 x 10^9 bytes (7629.4 MiB); the record keeps it as `target_bytes`.
- Vendor images are the services whose image is not an own role image. Before this, a service without `build:` counted as vendor, so `firststart` (Task 2.1, on the init image) would have stopped the preflight as "not present locally".

Each component task adds its container's row here (call 8): the idle median and max from `build/measure.py`, five readings 3 s apart after `wait_healthy`.

| Container | Image | arm64 idle median (MiB) | arm64 idle max (MiB) | Measured by | Status |
|---|---|---:|---:|---|---|
| event-router | python-services | 64.4 | 64.7 | `build/measure.py`, the stack run of step A below | measured 2026-11-16 at 682096a |
| a2a-gateway | python-services | to measure | to measure | `build/measure.py` stack run (conductor) | to measure: added by Task 2.7 (step B). Idle, with no agent registered (none until Milestone 4) and no invocation. |
| runtime-security | python-services | to measure | to measure | `build/measure.py`, a stack run of Task 2.8 (not run by its builder: one container suite at a time) | to measure; budget about 65 MiB until then |
| authz-broker | python-services | to measure | to measure | `build/measure.py` stack run | to measure: added by the AAB release (2026-12-09). Idle, with no agent enrolled and no decision asked for. |
| metrics-engine | python-services | to measure | to measure | `build/measure.py` stack run (conductor) | to measure: added by Task 2.5 (step B). Idle, with no task events, its pull ingest running against event-router. |
| docs-portal | python-services | to measure | to measure | `build/measure.py` stack run (conductor) | to measure: added by Task 2.10 (step B). Idle, with an empty /work and no page or PDF rendered. |
| memory | node-services | to measure | to measure | `build/measure.py` stack run (conductor) | built, not yet measured (docs/plan.md, Task 2.2, M4; memory v1.1.22). The first Node container; no Node figure exists yet. Idle: the governance HTTP only, no MCP client. |
| memory-mcp | node-services | to measure | to measure | `build/measure.py` stack run (conductor) | built, not yet measured (F3, 2026-11-30). Idle: its launcher only; each Claude Code session in the terminal adds one memory MCP server (at most 8) while it runs. |
| memory-setup | node-services | one-shot | one-shot | `build/measure.py` stack run (conductor) | built, not yet measured (Task 2.2, M6). It exits after setup, so it adds nothing idle; its peak during first start is to record. |
| memory-dashboard | python-services | to measure | to measure | `build/measure.py` stack run (conductor) | built, not yet measured (Task 2.2, M8; memory v1.1.22's dashboard). Idle: its two Postgres pools of one connection each, no request but the light and the panel's. Budget about 65 MiB, as for each Python service, until measured. |
| compliance | python-services | to measure | to measure | `build/measure.py` stack run (conductor) | to measure: added by Task 2.3 (step B). Idle after its setup, one empty default project, no document issued. |
| agent-economics | node-services | to measure | to measure | `build/measure.py` stack run | to measure: added in v1.0.8 (agent-economics v1.1.8). Idle, with no usage reported. |
| economics-setup | node-services | one-shot | one-shot | `build/measure.py` stack run | to measure: added in v1.0.8. It exits after the database migrations, so it adds nothing idle. |

The first figure for this row, 69.7 MiB median and 70.9 max, came from one throwaway container with `/data/event-router` on a tmpfs and no network (`docs/base-images.md`, R8-8). The stack run replaces it.

For metrics-engine, a first indication only, not the table's figure: one throwaway `docker run --rm --init` of `python-services:rev8-t25` as 7103, with test secrets and `/data/metrics-engine` on tmpfs and no network (so its pull ingest could not reach event-router and backed off), read 64.98 MiB in each of five `docker stats --no-stream` readings 3 s apart, 30 s after start, with its health check passing (2026-11-16, arm64). The stack run fills the row.

For comparison, Task 1.6's shared `-python-services` container, with s6, event-router and the gateway inside, idled at 65.8 MiB on arm64 and 59.2 MiB on amd64 (the tables above). The plan's estimate for one Python service container was about 50 to 65 MiB, and event-router alone with its gateway measures 64.4 MiB, at the top of it. Dropping s6 saved about 1.4 MiB, so each further Python service should be budgeted at about 65 MiB until its own row says otherwise.

## Step A stack run

### arm64, native

Measured 2026-11-16T07:02:53Z at commit `682096a468f2c6fcc8481f592c7beb1b63a94d7d` (clean tree) with `python3 build/measure.py --samples 5 --interval 3 --ready-timeout 300`.

| Machine | |
|---|---|
| Host architecture (`uname -m`) | arm64 |
| Docker server architecture | arm64 |
| Host | Darwin 27.2.0, Apple M4 Max, 16 CPUs, 128.0 GiB memory |
| Given to Docker | 12 CPUs, 62.7 GiB memory |
| Docker | Engine 29.9.3, Compose 5.7.0, buildx v0.38.1, Docker Desktop, image store overlayfs (io.containerd.snapshotter.v1) |

| Image | Kind | Architecture | Mode | Size (bytes) | Size (MB) | Cold build (s) |
|---|---|---|---|---:|---:|---:|
| init | own | arm64 | native | 109549613 | 109.5 | 51.8 |
| python-services | own | arm64 | native | 164322826 | 164.3 | 67.5 |
| workspace | own | arm64 | native | 102578670 | 102.6 | 42.6 |
| front | own | arm64 | native | 222990531 | 223.0 | 161.7 |
| postgres | vendor | arm64 | native | 662104858 | 662.1 | not built (vendor image) |
| qdrant | vendor | arm64 | native | 288196777 | 288.2 | not built (vendor image) |
| valkey | vendor | arm64 | native | 62138802 | 62.1 | not built (vendor image) |
| own images, total | own | | native | 599441640 | 599.4 | 323.6 |

| Stack | Mode | Value |
|---|---|---:|
| Start to ready (s) | native | 13.4 |

Idle RAM, 5 samples of `docker stats --no-stream` 3 s apart, after ready, one row per container:

| Container | Image | Mode | Median (MiB) | Max (MiB) |
|---|---|---|---:|---:|
| event-router | python-services | native | 64.4 | 64.7 |
| front | front | native | 64.5 | 65.0 |
| postgres | postgres | native | 21.7 | 23.3 |
| qdrant | qdrant | native | 322.2 | 322.3 |
| valkey | valkey | native | 11.3 | 11.3 |
| workspace | workspace | native | 18.3 | 18.3 |
| **total** | | native | **502.4** | **504.1** |

Against the 8 GB target (8 x 10^9 bytes, 7629.4 MiB): the idle median total is 502.4 MiB, 6.6 % of it.

Not running after ready (one-shot, exited 0): firststart, init.

Two things in this run differ from Task 1.6's arm64 run and are not caused by Revision 8's container split:

- qdrant idles at 322.2 MiB, against 80.3 MiB in Task 1.6. The stack now runs first start (Task 2.1), which creates the health collection; whether that accounts for the whole difference was not investigated. It is the largest single row and should be looked at before the 8 GB sum is trusted.
- front idles at 64.5 MiB with the dashboard app inside (Tasks 1.7 and 1.8), against 13.1 MiB before it.

The amd64 run (the `Measure` workflow) has not been repeated for step A.

# Step 2: the rate and the estimate

## Inputs

| Input | Value | Source |
|---|---|---|
| Tasks done, Milestones 0 and 1 | 7: Task 0.1, Tasks 1.1 to 1.6 | docs/plan.md; Tasks 1.7 and 1.8 are left out (Revision 4) |
| Start | 2026-11-08 (first commit `bafb5b8`, 13:18 UTC); the plan is dated 2026-11-07, which gives the early bound | `git log --reverse` |
| End | 2026-11-14 (this measurement, commit `8aa365b`) | `git log` |
| Calendar days, inclusive | 7 (from 2026-11-08); 8 (from 2026-11-07) | |
| Days with at least one commit (UTC) | 6 of 7: 2026-11-08 (21 commits), 11-09 (27), 11-10 (2), 11-11 (0), 11-12 (1), 11-13 (1), 11-14 (4 before Task 1.6) | `TZ=UTC git log --date=format-local:'%Y-%m-%d' --format='%ad' 621d352 \| sort \| uniq -c` |
| Rate | **1.00 task per calendar day** (7 / 7); 0.875 from 2026-11-07 (7 / 8); 1.17 per day with commits (7 / 6) | |
| Image build time, arm64, cold, own images in sequence | 335.4 s (init 68.4, python-services 80.5, front 186.5) | the table above |

Task 1.6 counts as done here for its arm64 half. Its amd64 run followed later the same day (the amd64 section above); the rate and the estimate below were not re-done from it.

## Remaining task count (Milestones 2 to 10, as revised through Revision 5)

```
grep -cE '^### Task (2|3|4|5|6|7|8|9|10)\.[0-9]+:' docs/plan.md   # 43
```

| Milestone | Headings | Change from the revisions | Counted |
|---|---:|---|---:|
| 2 | 12 (2.1 to 2.12) | +1 Task 2.0, align runtimes (Revision 2, no heading); Task 2.12 left out: it is built only if the 8 GB target is exceeded (Decision 3) | 12 |
| 3 | 7 (3.1 to 3.7) | -1 Task 3.7: remote access was not chosen (Decision 5, "Task 3.7 not built") | 6 |
| 4 | 6 | none (Task 4.4 begins with the Ghostty trial, `docs/dashboard.md`) | 6 |
| 5 | 2 | none (approvals land in "Needs you") | 2 |
| 6 | 3 | none | 3 |
| 7 | 5 (7.0 to 7.4) | stays in: code hardener is in release one (Revision 5) | 5 |
| 8 | 3 | none | 3 |
| 9 | 2 | none; does not start until Task 7.0's gate has passed and the Code hardener panel is live (Revision 5) | 2 |
| 10 | 3 | none (adds `docs/dashboard.md` checks 12 to 14 to the acceptance checks) | 3 |
| **2 to 10** | **43** | | **42** (43 with Task 2.12) |

`docs/dashboard.md` adds no numbered task in Milestones 2 to 10. It makes tasks bigger: each Milestone 2 component task adds its panel, its panel tests and the gap listed for it, released in that component's repo. Milestone 3 adds the in-frame full views and search. Its two new tasks sit in Milestone 1: Task 1.7 (dashboard shell) and Task 1.8 (project-state exporter). They are still to do before Milestone 2, so the work left before release one is **44 tasks** (45 with Task 2.12).

## Estimate

| | Tasks | At 1.00 per calendar day | At 0.875 per calendar day |
|---|---:|---|---|
| Tasks 1.7, 1.8, then Milestones 2 to 10 | 44 | 44 days, about 2026-12-28 | 50.3, rounded up to 51 days, about 2027-01-04 |
| The same plus Task 2.12 | 45 | 45 days, about 2026-12-29 | 51.4, rounded up to 52 days, about 2027-01-05 |

Days are tasks divided by the rate, rounded up to whole days. Each date is 2026-11-14 plus that many days.

**Estimate: about 44 to 52 calendar days from 2026-11-14, so release one around the turn of the year (2026-12-28 to 2027-01-05), if Milestone 1's rate holds.** That "if" is the weak part. Read the next section before planning on the date.

## How weak this estimate is

1. **Few data points.** Seven tasks from one six-day stretch. There is no second milestone to compare against, so no spread can be given. The range above only reflects the uncertain start date, not how much the rate varies.
2. **Milestone 1 tasks are not like Milestone 2 tasks.** Milestone 1 happened in this repo alone. From Milestone 2 on, most tasks first change a component repo (memory, compliance, agent-economics, docs-portal, codehardener and others). Each change goes through that repo's own pull request, and the owner merges and releases it (Revision 3) before `components.lock` moves. Revision 5 adds a dashboard panel and its gap to each one. Milestone 1 had none of that waiting, so the per-task time will probably grow.
3. **The days are calendar days, idle days included.** 2026-11-11 had no commit, and 2026-11-10, 11-12 and 11-13 had one or two each. Most of Tasks 1.1 to 1.5 landed within about 13.5 hours on the first day (13:18 UTC on 2026-11-08 to 02:47 UTC on 2026-11-09). From then until 2026-11-13 the commits are review and hardening rounds on those tasks (pinned sources, lock dates, Caddy built from source, the security review merged on 2026-11-10), not new tasks. A rate per working hour would give a much shorter estimate, and it would rest on even less.
4. **Gates the rate does not model.** Milestone 7 waits on code hardener's own fixes and an independent verifier pass (Task 7.0), and Milestones 9 and 10 wait on Milestone 7 (Revision 5). Task 4.6 is a manual sign-in, and Task 10.2 needs two clean machines. Any of these can add calendar time that has nothing to do with task speed.
5. **Tasks are counted, not weighed.** Task 2.5 (one health test) counts the same as Task 8.2 (backup and restore of every volume).
6. **The machine is not the target.** Build and start times come from a 16-CPU workstation, not the 16 GB target laptop, and the amd64 numbers come from a 2-CPU hosted runner at a later commit.

The estimate is re-done from measured inputs after Tasks 1.7 and 1.8 and again after the first Milestone 2 component task, which is the first task of the new kind.

# Tasks 1.7 and 1.8

Recorded separately, so they do not skew the rate above (Revision 4).

| Task | Time | Status |
|---|---|---|
| Task 1.7, dashboard shell (Revision 5) | within 2026-11-14 (UTC): three slices, pull requests #13 (merged 11:10), #14 and #16 (merged 16:14) | done, `70ae0b2` |
| Task 1.8, project-state exporter (Revision 5) | 2026-11-14 to 2026-11-15 (UTC): pull request #17, merged 04:55 | done, `8ce149a` |

Task 1.8 took longer than its build: two independent reviewers failed it five times in all before it passed, and each round was fixed and re-run (the record is in pull request #17).

# The estimate, re-done after Tasks 1.7 and 1.8 (2026-11-15)

Inputs: the two tasks above are done, so the remaining count is the Milestones 2 to 10 count alone, 42 tasks (43 with Task 2.12). The start date is 2026-11-15. No image was measured again; this re-does the date only.

| Rate | Where it comes from | 42 tasks | 43 tasks (with Task 2.12) |
|---|---|---|---|
| 1.00 per day | Milestone 1's Tasks 1.1 to 1.6 from 2026-11-08 (the rate above) | 42 days, about 2026-12-27 | 43 days, about 2026-12-28 |
| 0.875 per day | the same from 2026-11-07 | 48 days, about 2027-01-02 | 49.1, rounded up to 50 days, about 2027-01-04 |
| 1.125 per day | with Tasks 1.7 and 1.8 counted: 9 tasks in the 8 days 2026-11-08 to 2026-11-15 | 37.3, rounded up to 38 days, about 2026-12-23 | 38.2, rounded up to 39 days, about 2026-12-24 |

**Estimate: release one about 2026-12-27 to 2027-01-04 at Milestone 1's rate, a day earlier than the first estimate at each end.** The third row is shown for completeness and is not used: Revision 4 keeps Tasks 1.7 and 1.8 out of the rate, and both were dashboard tasks built on one long day and night, not the component tasks that make up most of what remains.

Every weakness listed under "How weak this estimate is" still holds. Nothing here is a second milestone of data. The next re-do is after the first Milestone 2 component task.
