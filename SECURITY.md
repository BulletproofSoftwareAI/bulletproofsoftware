# Security

`bulletproofsoftware` is under construction and has no release yet. This file records what the stack's sign-in and setup do not protect against, so that nobody has to find it by reading the code. The design is in [docs/design.md](docs/design.md); the test rules of Milestone 3 are in [docs/m3-test-rules.md](docs/m3-test-rules.md).

## Known limitations (Milestone 3)

Each entry says what the limit is, where it lives, why release one accepts it and what would close it. Release one serves plain HTTP on `127.0.0.1:8080` only, for one admin on one machine; several entries follow from that.

### From the early review of Milestone 3

**The Host `front` is accepted on the published listener.** (Review finding 2, not confirmed.)

- File: `images/front/rootfs/etc/caddy/Caddyfile`, the `@badhost` line.
- The limit: Caddy's list of accepted Host names is the stack's defence against DNS rebinding, because the home app's origin check only asks that `Origin` names the same host as `Host` (`home/bphome/csrf.py`). The list holds `localhost`, `127.0.0.1`, `::1` and `front`. `front` is a single-label name. If something on the local network, or a DNS search suffix, answers that name for the browser and points it at `127.0.0.1`, a page served as `http://front:8080` could read `/setup` and post it as its own origin, and so complete setup before the owner does.
- Why accepted: the browser tests and the home app's own front light reach Caddy by the name `front` on the stack's networks, and Caddy has one listener. The attack needs a name service on the user's network that answers `front`, and it only matters until setup is complete.
- What would close it: a second listener that is not published, for Host `front`, with the published listener accepting `localhost`, `127.0.0.1` and `::1` only.

**The Ollama check's refusal of stack addresses depends on a name lookup that may not answer in time.** (Review finding 5, not confirmed.)

- File: `home/bphome/ollama.py`, the stack lookups in `check`.
- The limit: the check refuses an address that belongs to a container of this stack. It learns those addresses by resolving the stack's service names, and waits at most 1 second for each. A name that has not resolved by then adds nothing to the refused set, so a literal address of a stack container can pass while Docker's resolver is slow.
- Why accepted: the check returns only a status and the names of models, and it follows no redirect. The address it asks is chosen only in the setup form, before an admin exists, or through `bphome-admin`, which needs a shell in the container; the Ollama light then asks the stored address again on every collector round.
- What would close it: refusing every address inside the container's own subnets, read from its network interfaces. The Python standard library cannot list them, so this needs a locked package or a helper.

**After a kill between the admin record and the used step, the setup code is accepted once more.** (The remainder of review finding 3.)

- File: `home/bphome/auth.py`, `Auth.finish_enrollment`.
- The limit: setup publishes the admin record and then writes the step of the code that confirmed it. If the home app is killed between the two writes, or the second write fails and the app then restarts, nothing on disk says the code was used. The next process accepts that one code at sign-in, together with the admin's password, until the code's window ends (within 60 seconds of its own 30) or a sign-in records a step. When the write fails and the app keeps running, the app itself refuses the code.
- Why accepted: it needs the admin's password and the code inside about a minute, on the machine the admin is setting up.
- What would close it: the used step inside the admin record, so that one write publishes both. That is a new record format.

### Accepted for release one

**Cookies carry no `Secure` attribute.**

- File: `home/bphome/sessions.py` (`COOKIE_SECURE`), `home/bphome/csrf.py`.
- The limit: `bp_session` and `bp_csrf` are `HttpOnly; SameSite=Strict; Path=/` without `Secure`.
- Why accepted: release one serves plain HTTP on `127.0.0.1` only, and `Secure` is for cookies that travel over HTTPS. Remote access over TLS is out of the release.
- What would close it: HTTPS at the front door. `COOKIE_SECURE` is a constant in code, never a setting, and whoever adds TLS changes it and its test together.

**Every client on the host shares one failed sign-in limit.**

- File: `home/bphome/ratelimit.py`.
- The limit: five failed sign-ins in 15 minutes lock the client's address. Docker presents every client of the published port from one address, so the limit is one per install: any local process can lock the admin out for up to 15 minutes by failing five times.
- Why accepted: the count cannot be told apart by client behind the published port, and a shared limit still bounds guessing. The lock ends by itself when the oldest of the five failures is 15 minutes old.
- What would close it: a front door that sees the real peer address (host networking, or a listener outside Docker).

**Sessions end when the home app restarts.**

- File: `home/bphome/sessions.py`.
- The limit: the session table is in memory only. A restart of the `bphome` container, or of the app inside it, signs everyone out.
- Why accepted: it is chosen: there is no file of live sessions to steal, and a signed cookie alone opens nothing.
- What would close it: nothing is planned; a stored table would trade this for a file of live credentials.

**Setup is first come, first served for a process on the same machine.** (Owner to confirm.)

- File: `home/bphome/app.py`, the `/setup` routes.
- The limit: until an admin exists, whoever reaches `127.0.0.1:8080` first and completes the form becomes the admin. Any process or user on the same machine can do that before the owner does. The owner would notice (their own setup is sent to `/login`, and the password they chose does not sign in), and `bphome-admin reset` reopens setup.
- Why accepted: release one is for one user on their own machine, and the port is published on loopback only.
- What would close it: a setup token that `init` generates and the owner reads from the container, asked for by the form.

**The home app makes one kind of outbound request: to the configured Ollama address.** (Owner to confirm.)

- File: `home/bphome/ollama.py`; `home/bphome/health.py`, `ollama_source`; `home/bphome/collector.py`, `INTERVAL_S`; `compose.yaml`, `bphome` on the `edge` network.
- The limit: to check the Ollama address, the `bphome` container is on `edge`, the stack's only network with a way out, and sends one `GET <address>/api/tags` on three occasions: when step 1 of setup is posted, for the address typed there; when `bphome-admin ollama-url` runs, for the address it is given; and, since the Ollama light (Task 3.5), on every collector round for the address that is stored, about every 10 seconds (`INTERVAL_S`) for as long as the container runs. The stored address is written only by step 2 of setup, with a right code, and by `bphome-admin ollama-url`; without one the light sends nothing. Each time it is the same check: it refuses reserved and stack addresses, follows no redirect and reads at most 1 MiB in 5 seconds. Nothing else in the home app opens an outbound connection, but the network would allow it.
- Why accepted: setup must refuse an Ollama that does not answer, the light must say when the Ollama the stack depends on stops answering, and the check has to run from inside the stack to see what the stack will see.
- What would close it: an egress rule that lets `bphome` reach only the configured address, or a separate checker container that alone is on `edge`.
