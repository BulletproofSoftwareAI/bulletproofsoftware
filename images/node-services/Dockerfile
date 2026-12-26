# bulletproofsoftware-node-services: the role image of every Node service container
# (memory's governance HTTP and its store setup, Task 2.2; agent-economics). As in
# -python-services (plan Revision 8), each service runs in its own container, all started from
# this one image: compose names the service (BP_SERVICE) and its uid, and stack-gateway, the
# entrypoint, runs that one service as its child. No supervisor; compose gives every container
# `init: true`, Docker's own init, as PID 1.
#
# The gateway is Python (owner's answer 3 in plan Revision 8): this image carries the stack's
# one Python from build/wolfi-python.lock beside Node 26 from build/wolfi-node.lock, and runs
# the SAME stack-gateway, stack-gateway-check, run-bounded and health check as -python-services,
# copied from that image's rootfs (context bpgateway), and the same secret helper and reader,
# from the init image's rootfs (context bpinit). There is one file of each, never a copy here
# (tests/unit/test_node_services_image.py).
#
# Build: stage the component sources, then build (compose passes the named contexts
# "bpbuild" = build/, "bpinit" = images/init/rootfs, "bpgateway" =
# images/python-services/rootfs, "bpcomponents" = .build/components):
#   python3 build/stage_component.py memory
#   python3 build/stage_component.py agent-economics
#   docker compose --env-file dev.env build memory
#
# Base: the stack's one base, Wolfi, pinned by digest. npm is a build tool: it is installed in
# the builder stage only (build/wolfi-npm.lock), where each component's own package-lock.json is
# installed with `npm ci --ignore-scripts` after build/check_npm_cooldown.py has checked it
# offline; the runtime stage copies only the finished trees and fails if any package manager
# survives. Nothing is fetched at run time.

# --- builder: components; npm lives only here -----------------------------------
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS builder

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    --mount=type=bind,from=bpbuild,source=wolfi-node.lock,target=/tmp/bp-build/wolfi-node.lock \
    --mount=type=bind,from=bpbuild,source=wolfi-npm.lock,target=/tmp/bp-build/wolfi-npm.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock /tmp/bp-build/wolfi-node.lock /tmp/bp-build/wolfi-npm.lock

# memory's server package at the components.lock commit (Task 2.2, M3;
# tests/build/test_memory_build.py ties this pin to the lock; memory.sh refuses any other staged
# commit and checks the npm cooldown record offline before npm ci --ignore-scripts).
ARG MEMORY_COMMIT=c5590ff904e8c20651044464a1801ca21b2867df
RUN --mount=type=bind,from=bpcomponents,source=memory,target=/tmp/bp-src/memory \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/memory.sh /tmp/bp-src/memory /opt/bp/memory \
      "$MEMORY_COMMIT" /tmp/bp-build

# agent-economics' API and migrations at the components.lock commit
# (tests/build/test_agent_economics_build.py ties this pin to the lock).
ARG AGENT_ECONOMICS_COMMIT=2d5baff0e1653c5e3cef4c899932ba9a529b05ea
RUN --mount=type=bind,from=bpcomponents,source=agent-economics,target=/tmp/bp-src/agent-economics \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/agent-economics.sh /tmp/bp-src/agent-economics \
      /opt/bp/agent-economics "$AGENT_ECONOMICS_COMMIT" /tmp/bp-build

# --- runtime -------------------------------------------------------------------
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6

# The architecture guard runs first, as in every role image.
ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

# Python 3.14 and Node 26 at exactly the locked package versions; the build fails if the
# installed package set differs from the two locks' union in any way.
RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    --mount=type=bind,from=bpbuild,source=wolfi-node.lock,target=/tmp/bp-build/wolfi-node.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock /tmp/bp-build/wolfi-node.lock

# No package installer at runtime: Python's pip and ensurepip go, as in -python-services.
RUN set -eu; py=/usr/lib/python3.14; \
    rm -rf "$py/site-packages/pip" "$py"/site-packages/pip-*.dist-info "$py/ensurepip" \
      /usr/share/python-wheels /usr/bin/pip /usr/bin/pip3 /usr/bin/pip3.14; \
    if python3 -c 'import pip' 2>/dev/null || python3 -c 'import ensurepip' 2>/dev/null; then \
      echo "pip or ensurepip is still importable" >&2; exit 1; \
    fi; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*' 2>/dev/null); \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi

# Nor any Node package manager (Wolfi's nodejs-26 ships none; this fails the build if one
# arrives with a future pin).
RUN set -eu; \
    if command -v npm || command -v npx || command -v corepack || command -v yarn \
       || command -v pnpm; then echo "a package manager ships" >&2; exit 1; fi; \
    left=$(find / -xdev \( -name npm -o -name npx -o -name corepack -o -name 'yarn*' -o -name 'pnpm*' \) \
      -not -path '/proc/*' -not -path '/sys/*' 2>/dev/null); \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi

# memory's finished tree (dist/, db/, the production node_modules), built above.
COPY --from=builder /opt/bp/memory /opt/bp/memory
# better-sqlite3's prebuilt binding (build/third-party.lock), checked in the
# builder: the one prebuild left must be this architecture's, with no compiled build/ beside
# it, a regular file owned by root, and not writable by group or others (so by no service
# user; the loop below checks every service uid as well).
RUN set -eu; d=/opt/bp/memory/node_modules/better-sqlite3; \
    case "$TARGETARCH" in amd64) m=linux-x64 ;; arm64) m=linux-arm64 ;; \
      *) echo "unsupported TARGETARCH $TARGETARCH" >&2; exit 1 ;; esac; \
    [ -d "$d/prebuilds" ] && [ ! -L "$d/prebuilds" ] || { echo "$d/prebuilds is not a real directory" >&2; exit 1; }; \
    f=$d/prebuilds/$m.node; \
    [ -f "$f" ] && [ ! -L "$f" ] || { echo "no better-sqlite3 binding at $f" >&2; exit 1; }; \
    [ "$(ls -A "$d/prebuilds")" = "$m.node" ] || { echo "$d/prebuilds holds more than $m.node" >&2; exit 1; }; \
    { [ ! -e "$d/build" ] && [ ! -L "$d/build" ]; } || { echo "$d/build exists; the binding must be the prebuild" >&2; exit 1; }; \
    [ -n "$(find "$f" -user 0 -group 0 ! -perm -0020 ! -perm -0002)" ] \
      || { echo "$f is not owned by root or is not writable only by root" >&2; exit 1; }

# agent-economics' finished tree (dist/, migrations/, the production node_modules).
COPY --from=builder /opt/bp/agent-economics /opt/bp/agent-economics

# The gateway, its self-check, the bounded runner and Docker's health check: the
# -python-services image's own files (one file of each; Revision 8 step A, reviews 1-5).
COPY --from=bpgateway opt/bp/libexec/stack-gateway /opt/bp/libexec/stack-gateway
COPY --from=bpgateway opt/bp/libexec/stack-gateway-check /opt/bp/libexec/stack-gateway-check
COPY --from=bpgateway opt/bp/libexec/run-bounded /opt/bp/libexec/run-bounded
COPY --from=bpgateway opt/bp/bin/healthcheck /opt/bp/bin/healthcheck
# The shared secret helper with its reader (secretfile.py, which the helper runs for every
# read) and its placeholder list: the init image's.
COPY --from=bpinit opt/bp/lib/secret /opt/bp/lib/secret
COPY --from=bpinit opt/bp/lib/secretfile.py /opt/bp/lib/secretfile.py
COPY --from=bpinit opt/bp/etc/placeholders.txt /opt/bp/etc/placeholders.txt

# The services (/opt/bp/services/<svc>/{run,data/check,data/probe}), their uid table
# (/opt/bp/etc/services) and the launchers.
COPY rootfs/ /

# One user per service, from the table (plan Revision 8, call 2): uid = gid, named after the
# service. The build fails on a malformed row, a uid outside the 7500 range, a row without its
# service directory (run, data/check and the relay probe data/probe) or a service directory
# without a row.
RUN set -eu; table=/opt/bp/etc/services; n=0; \
    while read -r svc uid rest; do \
      case $svc in '' | '#'*) continue ;; esac; \
      case $svc in *[!a-z0-9-]* | -*) echo "bad service name in $table: $svc" >&2; exit 1 ;; esac; \
      case $uid in 75[0-9][0-9]) ;; *) echo "$svc: uid $uid is outside 7500-7599" >&2; exit 1 ;; esac; \
      [ -z "$rest" ] || { echo "$svc: extra field in $table" >&2; exit 1; }; \
      for f in run data/check; do \
        [ -x "/opt/bp/services/$svc/$f" ] || { echo "$svc: /opt/bp/services/$svc/$f is missing" >&2; exit 1; }; \
      done; \
      [ -f "/opt/bp/services/$svc/data/probe" ] || { echo "$svc: no relay probe (data/probe)" >&2; exit 1; }; \
      addgroup -S -g "$uid" "$svc"; \
      adduser -S -D -H -u "$uid" -G "$svc" -h /nonexistent -s /sbin/nologin "$svc"; \
      n=$((n + 1)); \
    done < "$table"; \
    [ "$n" -gt 0 ] || { echo "$table lists no service" >&2; exit 1; }; \
    for d in /opt/bp/services/*; do \
      grep -q "^${d##*/} " "$table" || { echo "$d has no row in $table" >&2; exit 1; }; \
    done

# One user per one-shot, from its own table (Task 2.2, M6: memory-setup): uid = gid, in the
# 7500 range but never a service's uid, an executable launcher /opt/bp/libexec/<name> (the
# container's entrypoint) and no service directory (no gateway child, no relay probe).
RUN set -eu; table=/opt/bp/etc/oneshots; \
    while read -r svc uid rest; do \
      case $svc in '' | '#'*) continue ;; esac; \
      case $svc in *[!a-z0-9-]* | -*) echo "bad one-shot name in $table: $svc" >&2; exit 1 ;; esac; \
      case $uid in 75[0-9][0-9]) ;; *) echo "$svc: uid $uid is outside 7500-7599" >&2; exit 1 ;; esac; \
      [ -z "$rest" ] || { echo "$svc: extra field in $table" >&2; exit 1; }; \
      if grep -q "^[^:]*:[^:]*:$uid:" /etc/passwd; then \
        echo "$svc: uid $uid is also a service uid or another user's" >&2; exit 1; \
      fi; \
      [ -x "/opt/bp/libexec/$svc" ] || { echo "$svc: /opt/bp/libexec/$svc is missing" >&2; exit 1; }; \
      [ ! -e "/opt/bp/services/$svc" ] || { echo "$svc: a one-shot has no service directory" >&2; exit 1; }; \
      addgroup -S -g "$uid" "$svc"; \
      adduser -S -D -H -u "$uid" -G "$svc" -h /nonexistent -s /sbin/nologin "$svc"; \
    done < "$table"

# Nothing any service or one-shot runs is writable by any of their users.
RUN set -eu; \
    for f in /opt/bp/libexec/stack-gateway /opt/bp/libexec/stack-gateway-check \
             /opt/bp/libexec/run-bounded /opt/bp/bin/healthcheck \
             /opt/bp/lib/secret /opt/bp/lib/secretfile.py /usr/bin/node /usr/bin/python3; do \
      [ -x "$f" ] || { echo "missing or not executable: $f" >&2; exit 1; }; \
    done; \
    users=$(cat /opt/bp/etc/services /opt/bp/etc/oneshots); \
    printf '%s\n' "$users" | while read -r svc uid rest; do \
      case $svc in '' | '#'*) continue ;; esac; \
      writable=$(find /opt/bp -xdev \( -user "$uid" -o -perm -0002 \
        -o \( -group "$uid" -perm -0020 \) \) ! -type l) \
        || { echo "the ownership search failed" >&2; exit 1; }; \
      if [ -n "$writable" ]; then echo "writable by $svc ($uid): $writable" >&2; exit 1; fi; \
    done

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

# The image's default user is its builder container's (memory, Task 2.2); compose gives every
# container its own (user:, from the same table). The gateway needs BP_SERVICE.
ENV PYTHONDONTWRITEBYTECODE=1
USER 7500:7500
ENTRYPOINT ["/opt/bp/libexec/stack-gateway"]
CMD []
