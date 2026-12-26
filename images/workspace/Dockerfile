# bulletproofsoftware-workspace: the image of the project-state exporter's container (Task 1.8),
# of the Claude Code installer one-shot (Task 4.1, Milestone 4 slice S3) and, from slice S9 on,
# of the terminal.
#
# Build: docker compose --env-file dev.env build project-state (the service that carries this
# image's build: key since slice S8; compose passes the repo's build/ folder as the named
# context "bpbuild", images/python-services/rootfs as "bpgateway" and .build/components as
# "bpcomponents"). By hand:
#   docker buildx build --build-context bpbuild=build \
#     --build-context bpgateway=images/python-services/rootfs \
#     --build-context bpcomponents=.build/components images/workspace
#
# Three containers run this image:
# - project-state (Milestone 4, slice S8; spec M4, open call N1, option a) runs stack-gateway,
#   the image's entrypoint, which starts /opt/bp/services/project-state/run as its one child:
#   bp-project-state, the project-state exporter (plan Revision 6, calls 2, 15, 16 and 19). It
#   reads /work (the "work" volume, mounted read-only) as its own user, uid 7300, and serves a
#   small summary of the newest conductor run on its own loopback; the gateway relays :8180 to
#   it for the home app's container, bphome, only, and answers the container's health on :8099.
# - workspace (slice S9, Task 4.4), the browser terminal, as bp (uid 7400): the gateway starts
#   /opt/bp/services/workspace/run, which checks Claude Code against the image's lock, runs
#   bp-claude-seed and bp-claude-plugins, then execs ttyd on 127.0.0.1:7681 (a login bash in /work);
#   the gateway relays :8180 to it for front and bphome only.
# - claude-install (compose's one-shot, uid 7401; spec M4, open call N2) runs
#   /opt/bp/libexec/bp-claude-install, which downloads the Claude Code release pinned in
#   /opt/bp/etc/claude-code.lock (the image's copy of components.lock [tools.claude-code])
#   through egress and installs it into the claude-code volume at /opt/claude-code. The image
#   itself carries no Claude Code: the build fails if any regular file named claude is in it
#   (tests/container/test_workspace_claude_install.py checks every layer).
#
# Base and Python: the same steps as images/init (one Wolfi base digest and one Python runtime
# for every role image; docs/base-images.md), from the workspace's own apk lock,
# build/wolfi-workspace.lock, which pins that runtime and, since Task 4.4, the terminal's
# tools (bash, git, jq, and since 2026-11-30 curl and openssl; tmux went with the owner's ruling
# W2). The exporter, its health check and the installer use the standard library only.

# --- Task 4.2 (M4 slice S5): the plugin seed and governance's venv, built here --------------
# Stage the components first (git-ignored .build/components, the named context "bpcomponents"):
#   for c in marketplace conductor-kernel conductor-dev context-guard governance orchestrator \
#     validation-gate compliance; do python3 build/stage_component.py "$c"; done
# build/seed_marketplace.py refuses a staged commit, a plugin manifest or a marketplace
# catalogue that disagrees with components.lock (through build/components/claude-seed.json,
# its plan, which tests/unit/test_seed_marketplace.py keeps equal to the lock) and writes
# /opt/bp/claude-seed; governance.sh and compliance.sh build the venvs (pip lives only in this
# stage).
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS plugins

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-workspace.lock,target=/tmp/bp-build/wolfi-workspace.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-workspace.lock

# compliance's bpc command at the components.lock commit, the same pin as -python-services'
# (tests/build/test_compliance_build.py ties both to the lock; compliance.sh refuses any other
# staged commit): the base package in a venv of its own, without bpcd's packages.
ARG COMPLIANCE_COMMIT=e400f9019592de32b4b42bf680eb10419d819fd6
RUN --mount=type=bind,from=bpcomponents,source=compliance,target=/tmp/bp-src/compliance \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    umask 022 \
 && sh /tmp/bp-build/components/compliance.sh /tmp/bp-src/compliance /opt/bp/compliance \
      "$COMPLIANCE_COMMIT" /tmp/bp-build client

# governance at the components.lock commit (tests/build/test_claude_seed_build.py ties this pin
# to the lock and to the seed plan; governance.sh refuses any other staged commit).
ARG GOVERNANCE_COMMIT=3bd79a47643ffe56e4e3412efb0665e8fe7537a5
RUN --mount=type=bind,from=bpcomponents,target=/tmp/bp-src \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    umask 022 \
 && mkdir -p /opt/bp \
 && python3 -I -B /tmp/bp-build/seed_marketplace.py build /tmp/bp-src /opt/bp/claude-seed \
      /tmp/bp-build/components/claude-seed.json \
 && sh /tmp/bp-build/components/governance.sh /tmp/bp-src/governance /opt/bp/governance \
      "$GOVERNANCE_COMMIT" /tmp/bp-build
# --- end of Task 4.2's builder stage ----------------------------------------------------------

# --- Task 4.4 ("Terminal tools pinned"): ttyd, the browser terminal's server ------------------
# Wolfi packages no ttyd, so the image takes the project's own static release binary (spec M4,
# open call N12, option b): build/fetch_verified.py downloads the file build/third-party.lock
# pins for TARGETARCH, refuses it unless its SHA-256 is the lock's, and only then writes it as
# /opt/bp/libexec/ttyd, mode 0755. Nothing is unpacked, piped to a shell or run in this stage.
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS ttyd

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-workspace.lock,target=/tmp/bp-build/wolfi-workspace.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-workspace.lock

RUN --mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py \
    --mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock ttyd "$TARGETARCH" /opt/bp/libexec
# --- end of Task 4.4's builder stage ----------------------------------------------------------

FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6

# The architecture guard runs first: the build stops on anything but amd64 or
# arm64, before any later step can fetch a binary for the wrong platform.
ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

# Python 3.14 and every other package at exactly the locked versions; the build fails if the
# installed package set differs from the lock in any way.
RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-workspace.lock,target=/tmp/bp-build/wolfi-workspace.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-workspace.lock

# No package installer at runtime. Wolfi's Python carries ensurepip and its
# bundled pip wheel (/usr/share/python-wheels, from py3-pip-wheel); they are
# build tools, so they are removed. A role that installs Python packages
# (python-services: event-router's venv) does it in a separate builder stage
# FROM this same base digest, then copies only the finished venv. The build
# fails if pip survives (by name: pip, pip3*, pip-*.dist-info, setuptools, any
# wheel; not a prefix match, which would hit BusyBox's pipe_progress, execline's
# pipeline or uvloop's pipe.pxd).
RUN set -eu; py=/usr/lib/python3.14; \
    rm -rf "$py/site-packages/pip" "$py"/site-packages/pip-*.dist-info "$py/ensurepip" \
      /usr/share/python-wheels /usr/bin/pip /usr/bin/pip3 /usr/bin/pip3.14; \
    if python3 -c 'import pip' 2>/dev/null || python3 -c 'import ensurepip' 2>/dev/null; then \
      echo "pip or ensurepip is still importable" >&2; exit 1; \
    fi; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*' 2>/dev/null); \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi

# The image's users, each uid = gid:
# - bpstate 7300, the exporter's. Its secret group (7006, project-state) comes from compose
#   group_add; /work is read through the volume's group (volume-owners: work 7400 7300).
# - bp 7400, the terminal's (Milestone 4; it owns /work). Its home is the workspace-home volume
#   of the terminal's slice (S9), so it is not created here.
# - claude-install 7401, the installer's: it owns the claude-code volume (volume-owners:
#   claude-code 7401 7401 0750), which the terminal will read through group 7401 only.
RUN addgroup -S -g 7300 bpstate \
 && adduser -S -D -H -u 7300 -G bpstate -h /nonexistent -s /sbin/nologin bpstate \
 && addgroup -S -g 7400 bp \
 && adduser -S -D -H -u 7400 -G bp -h /home/bp -s /sbin/nologin bp \
 && addgroup -S -g 7401 claude-install \
 && adduser -S -D -H -u 7401 -G claude-install -h /nonexistent -s /sbin/nologin claude-install

# stack-gateway, its self-check, run-bounded and (since slice S8) the healthcheck that runs the
# self-check, from the -python-services image's rootfs through the named context bpgateway, so
# there is one source (spec M4, section 1.2; the Node image does the same). The gateway is
# this image's entrypoint and /opt/bp/bin/healthcheck its containers' Docker check: the
# exporter's old check is its service's data/check, which the gateway runs for its verdict.
COPY --from=bpgateway opt/bp/libexec/stack-gateway /opt/bp/libexec/stack-gateway
COPY --from=bpgateway opt/bp/libexec/stack-gateway-check /opt/bp/libexec/stack-gateway-check
COPY --from=bpgateway opt/bp/libexec/run-bounded /opt/bp/libexec/run-bounded
COPY --from=bpgateway opt/bp/bin/healthcheck /opt/bp/bin/healthcheck

# --- Task 4.2 (M4 slice S5): the plugin seed and governance's venv ---------------------------
# /opt/bp/claude-seed: the Bulletproof marketplace (marketplace/, catalogue name "bulletproof")
# with its seven plugins (the six release-one plugins and compliance's, from its plugin/
# directory) at their locked tags under marketplace/plugins/<name>/, each
# listed by the relative source ./plugins/<name>, which Claude Code loads in place from a
# marketplace added from a local directory; and manifest.json, every file's SHA-256 and mode.
# The check below proves it is exactly that, root's, with nothing writable by group or others
# and no link (the ownership check further down covers the terminal's uid 7400 too).
# /opt/bp/libexec/bp-claude-plugins (rootfs) adds the marketplace and installs the seven as bp,
# offline; the terminal's start (slice S9) runs it. /opt/bp/governance/venv: governance's
# Python packages, hash-pinned; /usr/local/governance-venv, the path governance's hooks try
# without any variable, is a link to it. /opt/bp/compliance/venv: bpc, compliance's command, and
# its three packages; /usr/local/bin/bpc is a link to it. The seeded plugin's own launcher
# (bin/bpc) uses it too, through the link /opt/bp/libexec/bp-bpc-link makes in bp's home at the
# terminal's start, so neither downloads anything.
COPY --from=plugins /opt/bp/claude-seed /opt/bp/claude-seed
COPY --from=plugins /opt/bp/governance /opt/bp/governance
COPY --from=plugins /opt/bp/compliance /opt/bp/compliance
RUN --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    set -eu; \
    python3 -I -B /tmp/bp-build/seed_marketplace.py verify /opt/bp/claude-seed \
      /tmp/bp-build/components/claude-seed.json; \
    mkdir -p /usr/local/bin; \
    ln -s /opt/bp/governance/venv /usr/local/governance-venv; \
    ln -s /opt/bp/compliance/venv/bin/bpc /usr/local/bin/bpc; \
    /usr/local/bin/bpc dossier --help >/dev/null; \
    /usr/local/governance-venv/bin/python3 -I -B -c 'import httpx, numpy, qdrant_client, yaml; \
print("governance venv: yaml", yaml.__version__, "httpx", httpx.__version__, "numpy", numpy.__version__)'; \
    left=$(find /opt/bp/governance /opt/bp/claude-seed \( -name pip -o -name 'pip[0-9]*' \
      -o -name 'pip-*' -o -name 'setuptools*' -o -name '*.whl' \) -print); \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi
# --- end of Task 4.2's block ------------------------------------------------------------------

COPY rootfs/ /

# The version (plan Task 8.2, decision 10): one file in every own image, from the one build
# argument BP_VERSION. Its development value is in dev.env; a release build passes the
# release's. bp names an archive after it and refuses to restore one written by a newer
# version; Task 8.1 compares it with /state/version. The build fails without a version.
ARG BP_VERSION
RUN set -eu; \
    printf '%s\n' "${BP_VERSION:-}" | grep -Eqx \
      '(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-(0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(\.(0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?' \
      || { echo "BP_VERSION must be x.y.z or x.y.z-tag (dev.env has the development value)" >&2; exit 1; }; \
    mkdir -p /opt/bp/etc; printf '%s\n' "$BP_VERSION" > /opt/bp/etc/version; \
    chmod 0644 /opt/bp/etc/version

# The services stack-gateway can start (Milestone 4, slice S8: project-state, the exporter;
# slice S9: workspace, the terminal): /opt/bp/services/<name>/{run,data/check,data/probe},
# the form the -python-services image uses. The build fails when the gateway, its self-check,
# run-bounded, the healthcheck, the exporter or either service's run is not a regular
# executable file, when a service directory lacks an executable run or data/check or its
# relay probe, or when the gateway's own reader refuses a probe: an image whose service the
# gateway would not start, or could never count healthy, cannot be built. Which uid runs which
# service is compose's (project-state: 7300, the image's default; workspace: 7400).
RUN set -eu; \
    for f in /opt/bp/libexec/stack-gateway /opt/bp/libexec/stack-gateway-check \
             /opt/bp/libexec/run-bounded /opt/bp/bin/healthcheck \
             /opt/bp/libexec/bp-project-state /opt/bp/services/project-state/run \
             /opt/bp/libexec/bp-bpc-link \
             /opt/bp/services/workspace/run /opt/bp/services/workspace/data/check; do \
      [ -f "$f" ] && [ ! -L "$f" ] && [ -x "$f" ] \
        || { echo "missing, a link or not executable: $f" >&2; exit 1; }; \
    done; \
    n=0; \
    for d in /opt/bp/services/*; do \
      [ -d "$d" ] && [ ! -L "$d" ] || { echo "$d is not a service directory" >&2; exit 1; }; \
      case ${d##*/} in *[!a-z0-9-]* | -*) echo "bad service name: $d" >&2; exit 1 ;; esac; \
      for f in run data/check; do \
        [ -x "$d/$f" ] || { echo "$d/$f is missing or not executable" >&2; exit 1; }; \
      done; \
      [ -f "$d/data/probe" ] || { echo "$d: no relay probe (data/probe)" >&2; exit 1; }; \
      n=$((n + 1)); \
    done; \
    [ "$n" -gt 0 ] || { echo "/opt/bp/services holds no service" >&2; exit 1; }; \
    python3 -I -B -c 'import importlib.machinery as m, importlib.util as u, pathlib, sys; \
l = m.SourceFileLoader("stack_gateway", "/opt/bp/libexec/stack-gateway"); \
g = u.module_from_spec(u.spec_from_loader("stack_gateway", l)); \
sys.modules["stack_gateway"] = g; l.exec_module(g); \
[print("service", d.name + ":", "relay probe", g.read_probe(d / "data" / "probe")) \
 for d in sorted(pathlib.Path("/opt/bp/services").iterdir())]' \
      || { echo "stack-gateway refuses a relay probe" >&2; exit 1; }

# The claude-code volume's mount point, with the volume's owner and mode (volume-owners): a
# fresh volume takes them from the first container that mounts it, init or claude-install.
# /usr/local/bin/claude is the terminal's way to the installed binary; it dangles until
# claude-install has run.
RUN install -d -o 7401 -g 7401 -m 0750 /opt/claude-code \
 && mkdir -p /usr/local/bin \
 && ln -s /opt/claude-code/current/claude /usr/local/bin/claude

# The terminal's two volumes (slice S9): claude-config at /data/claude (CLAUDE_CONFIG_DIR) and
# workspace-home at /home/bp, each with its owner and mode in volume-owners (7400:7400 0700).
# init mounts both first (the terminal waits for it) and its image pre-creates their mount
# points with that owner and mode, so a fresh volume takes them from init. /home/bp is made
# here, empty, as bp's home. /data/claude is not in this image (container suite m38-s44): a
# layer entry named claude is what the "no Claude Code in an image layer" test refuses, and a
# fresh volume mounted there first took the image's 7400-owned directory, which a root
# container with CAP_CHOWN alone may not chmod. Docker makes the mount point when it mounts
# the volume. (The settings search below covers /home and /data.)
RUN install -d -o 0 -g 0 -m 0755 /data \
 && install -d -o 7400 -g 7400 -m 0700 /home/bp

# The approvals (Task 4.5, lane 5's interface): /data/approvals is root's 0755, so bp can add
# nothing beside requests/ and decisions/; the approval-requests volume's mount point carries
# its volume-owners row, 7400:7400 0750, so a fresh volume takes it whichever container mounts
# it first. The decisions are the home app's volume (its image makes that mount point; here it
# is mounted read-only).
RUN install -d -o 0 -g 0 -m 0755 /data/approvals \
 && install -d -o 7400 -g 7400 -m 0750 /data/approvals/requests

# Governance's approver config (Task 4.5; lane 5's interface, CORRECTION section):
# /usr/local/governance-lib/governance-approver.env, placed by COPY rootfs/ above. governance
# 0.3.12's approval hook (guards/web_approval.py, unchanged since 0.3.7) reads this root-owned
# file, and nothing else, whenever it exists (so does 0.3.12's install gate, Task 4.9, which
# sends every command it does not pass on its own to this approver), so the backend is chosen
# by the image and never by a variable: the web approver, the approvals directory, the one
# accepted decision owner (the home app, 7108) and the group a request file must carry to be
# written 0640 (bp's, 7400). The hook refuses a file or directory that is not root's or is
# group- or world-writable, and then fails closed; the build fails earlier: every directory up
# to / must be root's 0755 and no link, the directory must hold this one file, root 0644, and
# its bytes must be exactly the four lines.
RUN set -eu; d=/usr/local/governance-lib; f=$d/governance-approver.env; \
    chown 0:0 /usr/local/governance-lib "$f"; chmod 0755 /usr/local/governance-lib; chmod 0644 "$f"; \
    for p in / /usr /usr/local /usr/local/governance-lib; do \
      [ -d "$p" ] && [ ! -L "$p" ] && [ "$(stat -c '%u:%g:%a' "$p")" = "0:0:755" ] \
        || { echo "$p is not a root 0755 directory" >&2; exit 1; }; \
    done; \
    [ -f "$f" ] && [ ! -L "$f" ] && [ "$(stat -c '%u:%g:%a' "$f")" = "0:0:644" ] \
      || { echo "$f is not a regular root 0644 file" >&2; exit 1; }; \
    [ "$(ls -A /usr/local/governance-lib)" = governance-approver.env ] \
      || { echo "$d holds more than the approver config" >&2; exit 1; }; \
    printf 'GOVERNANCE_APPROVER=web\nGOVERNANCE_WEB_APPROVAL_DIR=/data/approvals\nGOVERNANCE_WEB_APPROVER_UIDS=7108\nGOVERNANCE_WEB_APPROVER_GID=7400\n' \
      | cmp -s - "$f" || { echo "$f is not the four lines of the web approver" >&2; exit 1; }

# The pin is the image's and nobody else's: root 0644, a regular file, not a link, and the
# installer's own reader accepts it for this architecture, so an image with a lock the
# installer would refuse cannot be built.
RUN set -eu; lock=/opt/bp/etc/claude-code.lock; \
    [ -f "$lock" ] && [ ! -L "$lock" ] || { echo "$lock is not a regular file" >&2; exit 1; }; \
    [ "$(stat -c '%u:%g:%a' "$lock")" = "0:0:644" ] || { echo "$lock is not root 0644" >&2; exit 1; }; \
    [ "$(stat -c '%u:%g:%a' /opt/bp/libexec/bp-claude-install)" = "0:0:755" ] \
      || { echo "bp-claude-install is not root 0755" >&2; exit 1; }; \
    python3 -I -B -c 'import importlib.machinery as m, importlib.util as u, os, sys; \
l = m.SourceFileLoader("bp_claude_install", "/opt/bp/libexec/bp-claude-install"); \
c = u.module_from_spec(u.spec_from_loader("bp_claude_install", l)); \
sys.modules["bp_claude_install"] = c; l.exec_module(c); \
machine = {"amd64": "x86_64", "arm64": "aarch64"}[sys.argv[1]]; \
assert os.uname().machine == machine, ("TARGETARCH", sys.argv[1], "runs on", os.uname().machine); \
p = c.read_lock("/opt/bp/etc/claude-code.lock", machine, 0); \
assert p.arch == sys.argv[1], p; \
print("claude-code lock:", p.version, p.platform, p.size, "bytes, sha256", p.sha256)' "$TARGETARCH"

# Claude Code's managed settings (Task 4.7, M4 slice S4): /etc/claude-code/managed-settings.json,
# the Linux system path (S0 facts, claim 1), placed by COPY rootfs/ above. Managed settings rank
# above every user, project, local and --settings value, so the terminal's user bp (7400) cannot
# override the policy that limits it: one marketplace, no MCP server it adds itself, no bypass
# mode, the subscription sign-in, and the managed env (tests/unit/test_managed_settings.py pins
# the content). Slice S6 adds the managed hooks to this same file. The file and every directory
# up to / are root's and nobody else can write them. The build fails if any of them is a link,
# if a second managed source (managed-settings.d/, managed-mcp.json) or a user or project
# settings file is in the image, or if the file is not one JSON object.
# Four files in the plugin seed (S5) carry a searched name and are not settings sources; each is
# named exactly and must exist, so the list cannot hide a fifth or outlive a governance bump:
# context-guard's .mcp.json is that plugin's own MCP declaration (a plugin component, governed by
# the managed MCP allow-list above, not a user or project file), and the three
# managed-settings*.json are test fixtures of governance's change_impact and scripts suites,
# inert data in the root-owned seed (S5's governance.files ships those suites whole).
RUN set -eu; f=/etc/claude-code/managed-settings.json; \
    seedp=/opt/bp/claude-seed/marketplace/plugins; \
    known="$seedp/context-guard/.mcp.json \
      $seedp/governance/change_impact/tests/fixtures/managed-settings.sample.json \
      $seedp/governance/change_impact/tests/fixtures/managed-settings.workstation-2.sample.json \
      $seedp/governance/scripts/tests/fixtures/managed-settings.pre-hardening.json"; \
    for k in $known; do [ -f "$k" ] && [ ! -L "$k" ] \
      || { echo "$k, a known seed file, is not a regular file" >&2; exit 1; }; done; \
    chown 0:0 /etc/claude-code /etc/claude-code/managed-settings.json; \
    chmod 0755 /etc/claude-code; chmod 0644 /etc/claude-code/managed-settings.json; \
    for p in / /etc /etc/claude-code; do \
      [ -d "$p" ] && [ ! -L "$p" ] && [ "$(stat -c '%u:%g:%a' "$p")" = "0:0:755" ] \
        || { echo "$p is not a root 0755 directory" >&2; exit 1; }; \
    done; \
    [ -f "$f" ] && [ ! -L "$f" ] && [ "$(stat -c '%u:%g:%a' "$f")" = "0:0:644" ] \
      || { echo "$f is not a regular root 0644 file" >&2; exit 1; }; \
    [ "$(ls -A /etc/claude-code)" = managed-settings.json ] \
      || { echo "/etc/claude-code holds more than the managed file" >&2; exit 1; }; \
    python3 -I -B -c 'import json, sys; d = json.load(open(sys.argv[1], encoding="utf-8")); \
assert isinstance(d, dict) and d, "the managed file is not a JSON object"' "$f"; \
    other=$(find / -xdev \( -name .claude -o -name .claude.json -o -name .mcp.json \
        -o -name managed-mcp.json -o -name 'managed-settings*' \) \
        -not -path '/proc/*' -not -path '/sys/*' ! -path "$f") \
      || { echo "the settings search failed" >&2; exit 1; }; \
    for k in $known; do other=$(printf '%s\n' "$other" | grep -vxF "$k" || true); done; \
    [ -z "$other" ] || { echo "another Claude Code settings source: $other" >&2; exit 1; }; \
    for top in /home /root /data /work; do \
      [ -e "$top" ] || continue; \
      s=$(find "$top" -xdev \( -name settings.json -o -name settings.local.json \)) \
        || { echo "the settings search failed" >&2; exit 1; }; \
      [ -z "$s" ] || { echo "a user or project settings file: $s" >&2; exit 1; }; \
    done; \
    for uid in 7300 7400 7401; do \
      w=$(find /etc/claude-code \( -user "$uid" -o -perm -0002 -o \( -group "$uid" -perm -0020 \) \)) \
        || { echo "the owner search failed" >&2; exit 1; }; \
      [ -z "$w" ] || { echo "uid $uid can change $w" >&2; exit 1; }; \
    done

# --- Task 4.8 (M4 slice S6): governance's guards, armed from the managed settings -------------
# /opt/bp/guards: root-owned copies of governance's four PreToolUse guards
# (destructive_action_guard.py, credential_write_guard.py, secret_output_guard.py and, since
# Task 4.9, install_gate_guard.py) and the three files they load beside them (redact-secrets.py,
# text_masking.py, and the install gate's web approver web_approval.py), taken here from the staged
# component at its components.lock commit (never a copy kept in this repo), outside the plugin
# tree. The managed file above starts each through /opt/bp/libexec/bp-guard-run (rootfs) with one
# constant command and "onFailure": "block"; the launcher clears the environment, uses a constant
# interpreter and turns any failure of a guard into a refusal (spec open call N4, option a).
# build/managed_guards.py install refuses a staged commit that is not the lock's; verify refuses
# a copy whose SHA-256 differs from the staged file or the seed's, an extra or missing file, a
# guard, launcher or directory up to / that is not root's with the exact mode (0644, 0755, 0755)
# or is a link, a launcher whose constants name another interpreter, directory or guard, and a
# managed hook list that does not start exactly the launcher's guards with the matcher
# governance's guards/README.md documents for each, and a managed env that does not pin the
# hooks' shell variables (PATH, SHELL, CLAUDE_CODE_SHELL, CLAUDE_CODE_SHELL_PREFIX, the loader's).
# /opt/bp/claude-policy: the recheck mod, which runs the same guards again on a tool call that a
# person's own hook changed (gap G7). Claude Code treats it as the organisation's only from a
# folder nobody but root can change; verify checks that, and that it runs the managed guards.
RUN --mount=type=bind,from=bpcomponents,source=governance,target=/tmp/bp-governance \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    set -eu; \
    chown 0:0 /opt/bp/libexec/bp-guard-run; chmod 0755 /opt/bp/libexec/bp-guard-run; \
    chown 0:0 /opt/bp/libexec/bp-hook-list; chmod 0755 /opt/bp/libexec/bp-hook-list; \
    chown -R 0:0 /opt/bp/claude-policy; \
    find /opt/bp/claude-policy -type d -exec chmod 0755 {} +; \
    find /opt/bp/claude-policy -type f -exec chmod 0644 {} +; \
    python3 -I -B /tmp/bp-build/managed_guards.py install /tmp/bp-governance / \
      /tmp/bp-build/components/claude-seed.json; \
    python3 -I -B /tmp/bp-build/managed_guards.py verify /tmp/bp-governance / \
      /tmp/bp-build/components/claude-seed.json
# --- end of Task 4.8's block ------------------------------------------------------------------

# --- Task 4.9: the install gate's shipped policy ----------------------------------------------
# /opt/bp/etc/install-gate/{allow,lock,config}, placed by COPY rootfs/ above. governance's
# install gate (/opt/bp/guards/install_gate_guard.py, armed by the managed file above through
# bp-guard-run) reads the first of /usr/local/governance-lib/install-gate and
# /opt/bp/etc/install-gate that exists, and refuses a directory or file that is a link, not
# root's, or group- or world-writable. The build makes the directory root 0755 and the three
# files root 0644 (allow and lock are required, empty is valid), checks each with stat, refuses
# a link on the way from /, anything else in the directory, and the first directory
# /usr/local/governance-lib/install-gate, which would replace this policy outright (Task 4.5's
# approver config keeps /usr/local/governance-lib: root 0755, holding only that file, checked
# above). Then the gate's own reader, from the root-owned copy, must accept the policy as the
# one it reads, with the egress proxy (egress:8180, as the managed env), its default registries,
# no CA of its own and the 14-day cooldown, so an image whose policy the gate would refuse (every install refused) or read from
# elsewhere cannot be built.
RUN set -eu; d=/opt/bp/etc/install-gate; \
    chown 0:0 "$d" "$d/allow" "$d/lock" "$d/config"; chmod 0755 "$d"; \
    chmod 0644 "$d/allow" "$d/lock" "$d/config"; \
    for p in / /opt /opt/bp /opt/bp/etc; do \
      [ -d "$p" ] && [ ! -L "$p" ] && [ "$(stat -c '%u' "$p")" = 0 ] \
        && [ -z "$(find "$p" -maxdepth 0 \( -perm -0020 -o -perm -0002 \))" ] \
        || { echo "$p is not a root directory that only root can write" >&2; exit 1; }; \
    done; \
    [ -d "$d" ] && [ ! -L "$d" ] && [ "$(stat -c '%u:%g:%a' "$d")" = "0:0:755" ] \
      || { echo "$d is not a root 0755 directory" >&2; exit 1; }; \
    for f in allow lock config; do \
      [ -f "$d/$f" ] && [ ! -L "$d/$f" ] && [ "$(stat -c '%u:%g:%a:%h' "$d/$f")" = "0:0:644:1" ] \
        || { echo "$d/$f is not a regular root 0644 file with one link" >&2; exit 1; }; \
    done; \
    [ "$(ls -A "$d" | tr '\n' ' ')" = "allow config lock " ] \
      || { echo "$d holds more than allow, config and lock" >&2; exit 1; }; \
    if [ -e /usr/local/governance-lib/install-gate ] || [ -L /usr/local/governance-lib/install-gate ]; then \
      echo "/usr/local/governance-lib/install-gate exists: it would replace the shipped policy" >&2; \
      exit 1; \
    fi; \
    python3 -I -B -c 'import importlib.util, sys, urllib.parse; \
spec = importlib.util.spec_from_file_location("bp_install_gate", "/opt/bp/guards/install_gate_guard.py"); \
g = importlib.util.module_from_spec(spec); spec.loader.exec_module(g); \
p = g.load_policy(); \
u = urllib.parse.urlsplit(p.proxy); \
assert (u.scheme, u.netloc, u.path) == ("http", "egress:8180", ""), p.proxy; \
assert p.directory == "/opt/bp/etc/install-gate", p.directory; \
assert (p.pypi, p.npm, p.ca_file) == (g.DEFAULT_PYPI, g.DEFAULT_NPM, ""), (p.pypi, p.npm, p.ca_file); \
assert p.cooldown_days == g.MIN_COOLDOWN_DAYS == 14 and p.log.startswith("/data/claude/"), (p.cooldown_days, p.log); \
print("install gate policy:", p.directory, len(p.allow), "allowed,", len(p.lock), "locked; proxy", p.proxy, "; log", p.log)' \
      || { echo "the install gate refuses the shipped policy" >&2; exit 1; }
# --- end of Task 4.9's block ------------------------------------------------------------------

# --- Governance's policy files, root-owned (Marc, 2026-11-23: "Fix both for release one") -----
# governance reads its four policy files (classification-patterns, host-allowlist,
# security-config, tool-tiers) and the unknown-agent manifest from its data directory,
# /data/claude/governance, which bp owns, so the agent could loosen its own guard. With
# GOVERNANCE_POLICY_DIR set (managed settings `env`, root's; never the seed settings bp owns)
# it reads them from /opt/bp/etc/governance/policy instead, and refuses (strict defaults) a
# directory or file that is a link, not root's, or writable by group, others or the running
# uid (the interface: _handoff/2026-11-17/governance/policy-files-interface.md, section 2).
# The files are the governance plugin's own templates at the locked tag, copied from the seed
# above, so a governance bump moves them with it: the four policy files and every manifest in
# its state/manifests/ (unknown.yaml only at release one, and required: every hook resolves
# CLAUDE_AGENT_ID, default "unknown"; in policy mode an agent with no manifest in the policy
# directory gets the restrictive default). The build makes every directory root 0755
# and every file root 0644, checks each with stat, refuses a link on the way from /, and
# refuses anything else in the directory.
RUN set -eu; s=/opt/bp/claude-seed/marketplace/plugins/governance/state; \
    d=/opt/bp/etc/governance/policy; \
    mkdir -p "$d/manifests"; \
    manifests=$(cd "$s/manifests" && ls -A | tr '\n' ' '); \
    case " $manifests " in *" unknown.yaml "*) ;; *) echo "$s/manifests has no unknown.yaml" >&2; exit 1 ;; esac; \
    files="classification-patterns.yaml host-allowlist.yaml security-config.yaml tool-tiers.yaml"; \
    for m in $manifests; do \
      case "$m" in *.yaml) ;; *) echo "$s/manifests/$m is not a .yaml manifest" >&2; exit 1 ;; esac; \
      files="$files manifests/$m"; \
    done; \
    for f in $files; do \
      [ -f "$s/$f" ] && [ ! -L "$s/$f" ] || { echo "$s/$f is not a regular file" >&2; exit 1; }; \
      cp "$s/$f" "$d/$f"; \
    done; \
    chown -R 0:0 /opt/bp/etc/governance; \
    chmod 0755 /opt/bp/etc/governance "$d" "$d/manifests"; \
    find "$d" -type f -exec chmod 0644 {} +; \
    for p in / /opt /opt/bp /opt/bp/etc /opt/bp/etc/governance "$d" "$d/manifests"; do \
      [ -d "$p" ] && [ ! -L "$p" ] && [ "$(stat -c '%u' "$p")" = 0 ] \
        && [ -z "$(find "$p" -maxdepth 0 \( -perm -0020 -o -perm -0002 \))" ] \
        || { echo "$p is not a root directory that only root can write" >&2; exit 1; }; \
    done; \
    for f in $files; do \
      [ -f "$d/$f" ] && [ ! -L "$d/$f" ] && [ "$(stat -c '%u:%g:%a:%h' "$d/$f")" = "0:0:644:1" ] \
        || { echo "$d/$f is not a regular root 0644 file with one link" >&2; exit 1; }; \
      cmp -s "$s/$f" "$d/$f" || { echo "$d/$f is not governance's template" >&2; exit 1; }; \
    done; \
    [ "$(ls -A /opt/bp/etc/governance)" = policy ] \
      || { echo "/opt/bp/etc/governance holds more than policy" >&2; exit 1; }; \
    [ "$(ls -A "$d" | tr '\n' ' ')" = "classification-patterns.yaml host-allowlist.yaml manifests security-config.yaml tool-tiers.yaml " ] \
      || { echo "$d holds more than the four policy files and manifests" >&2; exit 1; }; \
    [ "$(ls -A "$d/manifests" | tr '\n' ' ')" = "$manifests" ] \
      || { echo "$d/manifests is not exactly governance's manifests ($manifests)" >&2; exit 1; }; \
    echo "governance policy: $d, $(find "$d" -type f | wc -l) files, root 0644"
# --- end of the policy files' block -----------------------------------------------------------

# --- Task 4.3 (M4 slice S7): the seed settings ------------------------------------------------
# /opt/bp/claude-seed/settings.json (rootfs) is what /opt/bp/libexec/bp-claude-seed (rootfs)
# merges into bp's Claude Code user settings, /data/claude/settings.json, at every start of the
# terminal: bp runs it before bp-claude-plugins and ttyd (services/workspace/run, slice S9).
# A key bp's file lacks is added; a key bp's file has is never changed. The seed is not a file
# Claude Code reads (it reads CLAUDE_CONFIG_DIR's settings.json and the project's, S0 facts,
# claim 11); it holds context-guard's statusLine and the governance and context-guard data
# directories, no secret and nothing the managed file owns (tests/unit/test_claude_seed.py).
# Since Task 4.3's judge (2026-11-20; spec M4, open call N15 a) the same program also merges
# /opt/bp/claude-seed/validation-gate-config.json (rootfs) into
# /data/claude/validation-gate/config.json, validation-gate's per-user config: its judge on the
# user's Ollama through the stack's relay (http://ollama-relay:8180/api/generate) and `claude -p`
# as the fallback; the model is the one the user chose on the setup page (Marc's ruling,
# 2026-11-20), read from /data/setup/judge/model.json at each start, and with no choice the judge
# is `claude -p`. The judge's seed names no model. The seeds are root 0644 and the
# program root 0755, and the program's own readers accept the image's seeds, so an image whose
# seeds the program would refuse cannot be built.
RUN set -eu; seed=/opt/bp/claude-seed/settings.json; prog=/opt/bp/libexec/bp-claude-seed; \
    judge=/opt/bp/claude-seed/validation-gate-config.json; \
    chown 0:0 "$seed" "$judge" "$prog"; chmod 0644 "$seed" "$judge"; chmod 0755 "$prog"; \
    [ -f "$seed" ] && [ ! -L "$seed" ] && [ "$(stat -c '%u:%g:%a' "$seed")" = "0:0:644" ] \
      || { echo "$seed is not a regular root 0644 file" >&2; exit 1; }; \
    [ -f "$judge" ] && [ ! -L "$judge" ] && [ "$(stat -c '%u:%g:%a' "$judge")" = "0:0:644" ] \
      || { echo "$judge is not a regular root 0644 file" >&2; exit 1; }; \
    [ -f "$prog" ] && [ ! -L "$prog" ] && [ "$(stat -c '%u:%g:%a' "$prog")" = "0:0:755" ] \
      || { echo "$prog is not a regular root 0755 file" >&2; exit 1; }; \
    python3 -I -B -c 'import importlib.machinery as m, importlib.util as u, sys; \
l = m.SourceFileLoader("bp_claude_seed", "/opt/bp/libexec/bp-claude-seed"); \
c = u.module_from_spec(u.spec_from_loader("bp_claude_seed", l)); \
sys.modules["bp_claude_seed"] = c; l.exec_module(c); \
s = c.read_seed(c.Settings()); \
print("claude seed settings:", ", ".join(sorted(s))); \
j = c.read_judge_seed(c.Settings()); \
print("claude seed judge:", ", ".join(sorted(j)))' \
      || { echo "bp-claude-seed refuses the image's seed" >&2; exit 1; }
# --- end of Task 4.3's block ------------------------------------------------------------------

# --- Task 4.4 ("Terminal tools pinned"): ttyd ---------------------------------------------------
# The verified binary from the stage "ttyd" above, as /opt/bp/libexec/ttyd: root's, 0755, a
# regular file (the check below; the ownership check at the end of this file covers it too, so
# neither the exporter, the terminal's bp nor the installer can change it). It must run on this
# image and report the locked version (tests/unit/test_workspace_image.py ties the version here
# to build/third-party.lock). Slice S9 runs it under stack-gateway, as bp (services/workspace/run),
# on 127.0.0.1:7681 (the measured options and protocol: docs/base-images.md, "ttyd (Task 4.4)").
# Its command, /opt/bp/libexec/bp-login-shell (rootfs, checked root 0755 below), sets SIGPIPE
# back to its default, which ttyd ignores, and execs bp-terminal-session (beside it, checked the
# same way), which keeps the one login bash when a connection ends (the owner's ruling 46).
# bash, git, jq, curl and openssl come from the apk lock (curl and openssl since 2026-11-30, for
# the conductor's hardening step: codehardener-curl.sh and the `openssl rand -hex 16` nonce).
COPY --from=ttyd /opt/bp/libexec/ttyd /opt/bp/libexec/ttyd
RUN set -eu; t=/opt/bp/libexec/ttyd; \
    [ -f "$t" ] && [ ! -L "$t" ] && [ "$(stat -c '%u:%g:%a' "$t")" = "0:0:755" ] \
      || { echo "$t is not a regular root 0755 file" >&2; exit 1; }; \
    l=/opt/bp/libexec/bp-login-shell; chown 0:0 "$l"; chmod 0755 "$l"; \
    [ -f "$l" ] && [ ! -L "$l" ] && [ "$(stat -c '%u:%g:%a' "$l")" = "0:0:755" ] \
      || { echo "$l is not a regular root 0755 file" >&2; exit 1; }; \
    s=/opt/bp/libexec/bp-terminal-session; chown 0:0 "$s"; chmod 0755 "$s"; \
    [ -f "$s" ] && [ ! -L "$s" ] && [ "$(stat -c '%u:%g:%a' "$s")" = "0:0:755" ] \
      || { echo "$s is not a regular root 0755 file" >&2; exit 1; }; \
    v=$("$t" --version) || { echo "$t does not run on this image" >&2; exit 1; }; \
    case $v in \
      "ttyd version 1.7.7-"*) ;; \
      *) echo "unexpected ttyd: $v" >&2; exit 1 ;; \
    esac; \
    for tool in bash git jq curl openssl; do \
      command -v "$tool" >/dev/null || { echo "$tool is not in the image" >&2; exit 1; }; \
    done; \
    echo "terminal tools: $v; $(bash --version | head -n 1); $(git --version); $(jq --version);" \
      "$(curl --version | head -n 1); $(openssl version)"
# --- end of Task 4.4's block ------------------------------------------------------------------

# No Claude Code in the image: no regular file named claude anywhere, and the one entry of
# that name is the link above. /data/claude, the claude-config volume's mount point, is not in
# the image at all (no exception for it: Docker makes it at mount time). Nothing under /opt/bp
# or /usr is writable by the image's users (not by owner, group or world), so neither the
# exporter, the terminal nor the installer can change a program the others run. Since Task 4.5
# bp also holds 7108 (the home app's group, for the decisions) and 7014 (its secret group):
# nothing under /opt/bp, /usr (governance's approver config included) or /etc/claude-code is
# writable through either.
RUN set -eu; \
    if [ -e /data/claude ] || [ -L /data/claude ]; then \
      echo "/data/claude is in the image: the claude-config volume's mount point must not be" >&2; \
      exit 1; \
    fi; \
    found=$(find / -xdev -name claude -not -path '/proc/*' -not -path '/sys/*') \
      || { echo "the claude search failed" >&2; exit 1; }; \
    [ "$found" = /usr/local/bin/claude ] && [ -L /usr/local/bin/claude ] \
      && [ "$(readlink /usr/local/bin/claude)" = /opt/claude-code/current/claude ] \
      || { echo "unexpected entries named claude: $found" >&2; exit 1; }; \
    files=$(find / -xdev -type f -name claude -not -path '/proc/*' -not -path '/sys/*'); \
    [ -z "$files" ] || { echo "a file named claude is in the image: $files" >&2; exit 1; }; \
    [ -z "$(ls -A /opt/claude-code)" ] || { echo "/opt/claude-code is not empty" >&2; exit 1; }; \
    for uid in 7300 7400 7401; do \
      writable=$(find /opt/bp /usr -xdev \( -user "$uid" -o -perm -0002 \
        -o \( -group "$uid" -perm -0020 \) \) ! -type l) \
        || { echo "the ownership search failed" >&2; exit 1; }; \
      if [ -n "$writable" ]; then echo "writable by $uid: $writable" >&2; exit 1; fi; \
    done; \
    for gid in 7108 7014; do \
      writable=$(find /opt/bp /usr /etc/claude-code -xdev -group "$gid" -perm -0020 ! -type l) \
        || { echo "the group search failed" >&2; exit 1; }; \
      if [ -n "$writable" ]; then echo "writable by group $gid: $writable" >&2; exit 1; fi; \
    done

# The entrypoint is the gateway (plan Revision 8; slice S8), which needs BP_SERVICE: compose
# names the service of each container and gives it its own user (project-state: this default,
# the exporter's). The image names no service itself, so a container started without one stops.
USER 7300:7300
ENTRYPOINT ["/opt/bp/libexec/stack-gateway"]
CMD []
