# Install

This page takes you from nothing to the setup page of a release (plan Task 10.1). Each step shows the command, then what you see. A line in angle brackets, such as `<version>`, is yours to fill in. The examples use version `1.0.0`; use the version you download.

> [!warning] Not yet run end to end
> No release has been published yet, and this page has not yet been followed on a clean machine. Plan Task 10.2 does that on a clean Apple Silicon Mac and a clean Linux amd64 machine, word for word, and records what each step really prints. Until then, a "What you see" line that was not recorded from a real run says so.

Release one installs as a Docker Compose stack, not one container (design Revision 2, [design.md](design.md)). The plan's single `docker run` line, with its `--pids-limit`, was written for one container that also held codehardener's scanner. The scanner is not in release one (Milestone 7 is release two), and `compose.yaml` sets no process limit on any service. So there is no `docker run` line and no `--pids-limit` to set: `docker compose` creates the named volumes and publishes the one port, `127.0.0.1:8080`.

## What you need

- **A 64-bit machine**, linux/amd64 or linux/arm64 (an Apple Silicon Mac runs the arm64 images). The images exist for those two platforms only.
- **Docker with Compose**, given **8 GB of memory** (design Decision 3). On a Mac that is Docker Desktop's Settings, Resources, Memory. `bp doctor` (below) warns when Docker offers less than 7.2 GiB, because a Docker set to 8 GB reports a little under 8 GiB. The stack was built and tested with Docker Engine 29.9.3 and Compose 5.7.0. Older versions have not been tried.
- **Disk:** the images of the last stack measured took 1.6 GB unpacked. The full stack needs more, plus your data. The full figure is not measured yet ("Measured minimums", below).
- **Five free Docker networks.** The stack makes five networks (edge, internal, work, install and agent) from Docker's default address pools. If Docker has none left, `up` stops with `all predefined address pools have been fully subnetted`.
- **A GitHub account invited to the Bulletproof Software packages**, and a personal access token of that account that can read packages: a classic token with the `read:packages` scope. Whether a fine-grained token works for ghcr.io has not been checked ([release.md](release.md), "Not yet proven", once that page is on main).
- **An authenticator app on your phone**, for the second step of setup.
- **Ollama**, reachable from this computer, with the two models below. It can run on this machine or another.

## 1. Sign in to the registry

```sh
docker login ghcr.io
```

Docker asks `Username:`. Type your GitHub user name and press Enter. Then it asks `Password:`. Paste the token and press Enter. What you type there does not show. The last line is:

```
Login Succeeded
```

Docker may print a warning first about where it stores the credential. That does not stop anything. A wrong token ends with an error, not `Login Succeeded`, and stores nothing. The exact error text from ghcr.io has not been recorded yet. You do this once per machine.

## 2. Get the release files

Make an empty folder for the install and go into it. The folder name does not matter: the stack's name is `bulletproofsoftware`, set in `compose.yaml`.

```sh
mkdir bulletproofsoftware && cd bulletproofsoftware
```

This prints nothing. Then open the release on GitHub, under https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases. Under "Assets", download three files into the folder: `compose.yaml`, `images.lock` and `SHA256SUMS`. Then check the two you will run:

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

## 3. Start the stack

```sh
docker compose --env-file images.lock pull
```

Compose shows each image as it downloads. When it returns, each image's line says `Pulled`. A line that says `denied` or `unauthorized` means the login of step 1 cannot read the packages. Check the token's scope and the invitation.

```sh
docker compose --env-file images.lock up -d
```

Compose prints a line for each network, volume and container it creates, for example `Container bulletproofsoftware-front Started`, and returns once the front door is up. First start may still be running then. The exact lines of a first install have not been recorded yet (Task 10.2 records them). The [README](../README.md#development) shows the lines of a stack that is already running.

Always pass `--env-file images.lock`. Without it, compose stops with an error that ends `use --env-file images.lock for a release or --env-file dev.env for a local build`, and pulls nothing by a tag.

## 4. Open the page

Open http://localhost:8080 in a browser on this computer. Until setup is complete, every address there leads to `/setup`. While first start runs, the page is headed "Setting up BPS.ai" and reloads itself every 5 seconds. When first start is done, the page is headed "Set up BPS.ai" and shows the form. The README's [What you see at first start](../README.md#what-you-see-at-first-start), [Setting up](../README.md#setting-up) and [Signing in](../README.md#signing-in) describe every page and message.

Only this computer can open it: the stack publishes its one port on `127.0.0.1` and nowhere else. To use another port, start it with `BP_FRONT_PORT`, for example `BP_FRONT_PORT=8081 docker compose --env-file images.lock up -d`, and open http://localhost:8081. Pass the same value on every later `up`.

## Ollama

The stack does not include Ollama. It uses yours, at the address you give the setup form. This release needs two models:

| Model | Used by |
|---|---|
| `nomic-embed-text` | memory, for its embeddings |
| `gemma4:26b` | validation-gate, as its judge |

These are `REQUIRED_MODELS` in `home/bphome/models.py`. On the machine that runs Ollama:

```sh
ollama pull nomic-embed-text
ollama pull gemma4:26b
ollama list
```

Each `pull` ends with `success`. `ollama list` then shows both names. A missing model does not stop setup: the setup page and the Ollama light name each missing model with its `ollama pull` line.

The address for the setup form:

- **Ollama on this computer:** `http://host.docker.internal:11434`. `compose.yaml` maps `host.docker.internal` to this computer, on Linux as on a Mac. On Linux, an Ollama that listens only on 127.0.0.1 cannot be reached from a container. Make it listen on all interfaces with Ollama's `OLLAMA_HOST` setting, and keep port 11434 closed to other machines with your firewall.
- **Ollama on another machine:** `http://<its address>:11434`. Loopback and link-local addresses, and the stack's own containers, are refused.

The setup form's address is the home app's, for the setup check and the Ollama light. Memory reaches Ollama through a relay with a setting of its own, `BP_OLLAMA_URL`. Left empty, the default, memory has no embeddings. See the README's [Known limitations](../README.md#known-limitations).

## On a server: an SSH tunnel

Release one has no remote access of its own: the page answers only on the server's own `127.0.0.1` (design, open question 5). To use an install on a server, forward a port of your computer to it over SSH. Run this on your computer, not on the server:

```sh
ssh -N -L 8080:127.0.0.1:8080 <user>@<server>
```

After the login, it prints nothing and keeps running. That is the tunnel. Open http://localhost:8080 on your computer. Press Ctrl-C in that terminal to close the tunnel.

If port 8080 of your computer is taken, ssh says `Address already in use`. Use another local port, for example `-L 18080:127.0.0.1:8080`, and open http://localhost:18080. The page accepts `localhost` on any port. A name of the server or its address in the browser does not work: the front door answers only to `localhost`, `127.0.0.1` and `::1`.

## Upgrade, backup and restore

These commands come with pull requests that are not on main yet: backup, restore, `bp status` and `bp doctor` with Task 8.2, upgrades with Task 8.1. [backup.md](backup.md) has each command in full once those are merged: every line you see, and what each refusal means.

**Back up.** The archive goes into the `backups` volume:

```sh
docker compose --env-file images.lock --profile tools run --rm backup
```

The last line names the archive, `bp-<version>-<UTC time>.tar.zst`, and its size. The archive holds every secret of the install and is not encrypted. To copy it out of the volume:

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive get <archive> > <archive>
```

**Restore** goes into an install whose volumes are all empty, with the release that wrote the archive. Restore only an archive you made yourself: whoever made it chooses everything the restored install holds. On a new machine, do steps 1 to 3 of this page, but not `up`. On the machine that made the backup, copy the archive out first (above), then remove every volume. The `backups` volume and its archives go too:

```sh
docker compose --env-file images.lock --profile tools down -v
```

Then put the archive into the new `backups` volume, restore the files, load the stores, and start the stack. Do not start the stack before the restore: the stores read their passwords the first time they start.

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive put <archive> < <archive>
BP_RESTORE_FILE=<archive> docker compose --env-file images.lock --profile tools run --rm restore
docker compose --env-file images.lock --profile tools run --rm restore-stores
docker compose --env-file images.lock up -d
```

The last line of `restore` names the next command. The last line of `restore-stores` is `bp restore: the restore of <archive> is complete; start the stack: docker compose --env-file images.lock up -d`. If any volume holds anything, the restore is refused and nothing is written. Sign in with the password and authenticator of the install that made the backup.

**Upgrade.** Stop the running release with its own files still in the folder. Keep the volumes: no `-v`.

```sh
docker compose --env-file images.lock down
```

Then replace `compose.yaml`, `images.lock` and `SHA256SUMS` with the new release's, check them as in step 2, and:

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
| Images on disk, unpacked | 599.4 MB own + 1012.4 MB vendor = 1611.8 MB | 127.9 MB own + 251.4 MB vendor, on another image store, so not comparable with arm64 (measurements.md, "Size") |
| Start to ready, images present | 13.4 s | 18.9 s |

Against the 8 GB target, read as 8 x 10^9 bytes (7629.4 MiB), the step A median is 6.6 %.

Not measured yet: the full stack's idle and peak memory, the size of every image together, the time of a first start on the 16 GB target laptop, and Ollama's own needs. `gemma4:26b` is a large model, and its memory is the Ollama machine's, not Docker's.
