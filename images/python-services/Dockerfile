# bulletproofsoftware-python-services: the role image of every Python 3.14 service
# container (event-router first, Task 1.5; a2a-gateway, Task 2.7; the rest in
# Milestone 2). Since plan Revision 8 each service runs in its own container, all
# started from this one image:
# compose names the service (BP_SERVICE) and its uid, and stack-gateway, the
# entrypoint, runs that one service as its child. There is no supervisor in the image;
# compose gives every container `init: true`, Docker's own init, as PID 1.
#
# Build: stage the component sources, then build (compose passes the named
# contexts "bpbuild" = build/, "bpinit" = images/init/rootfs for the shared
# secret helper, "bpcomponents" = .build/components):
#   python3 build/stage_component.py event-router
#   python3 build/stage_component.py a2a-gateway
#   docker compose --env-file dev.env build event-router
# By hand:
#   docker buildx build --build-context bpbuild=build \
#     --build-context bpinit=images/init/rootfs \
#     --build-context bpcomponents=.build/components images/python-services
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md). Python packages are pinned by version and wheel SHA-256
# in build/components/*.requirements.txt.

# --- builder: the venvs; pip lives only here -----------------------------------
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS builder

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock

# event-router at the components.lock commit (tests/build/test_event_router_build.py
# ties this pin to the lock; event-router.sh refuses any other staged commit).
ARG EVENT_ROUTER_COMMIT=e6a6e87f35a46d4a0592426b479f49194d8e709a
RUN --mount=type=bind,from=bpcomponents,source=event-router,target=/tmp/bp-src/event-router \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/event-router.sh /tmp/bp-src/event-router /opt/bp/event-router \
      "$EVENT_ROUTER_COMMIT" /tmp/bp-build

# a2a-gateway at the components.lock commit (tests/build/test_a2a_gateway_build.py ties
# this pin to the lock; a2a-gateway.sh refuses any other staged commit).
ARG A2A_GATEWAY_COMMIT=d61014a6d4f68fe5256da330be51f950ff72dd60
RUN --mount=type=bind,from=bpcomponents,source=a2a-gateway,target=/tmp/bp-src/a2a-gateway \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/a2a-gateway.sh /tmp/bp-src/a2a-gateway /opt/bp/a2a-gateway \
      "$A2A_GATEWAY_COMMIT" /tmp/bp-build

# --- runtime -------------------------------------------------------------------
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6

# The architecture guard runs first: the build stops on anything but amd64 or
# arm64, before any later step can fetch a binary for the wrong platform.
ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

# Python 3.14 at exactly the locked package versions; the build fails if the
# installed package set differs from the lock in any way.
RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock

# No package installer at runtime. Wolfi's Python carries ensurepip and its
# bundled pip wheel (/usr/share/python-wheels, from py3-pip-wheel); they are
# build tools, so they are removed. A role that installs Python packages
# (python-services: event-router's venv) does it in a separate builder stage
# FROM this same base digest, then copies only the finished venv. The build
# fails if pip survives (by name: pip, pip3*, pip-*.dist-info, setuptools, any
# wheel; not a prefix match, which would hit BusyBox's pipe_progress or uvloop's
# pipe.pxd).
RUN set -eu; py=/usr/lib/python3.14; \
    rm -rf "$py/site-packages/pip" "$py"/site-packages/pip-*.dist-info "$py/ensurepip" \
      /usr/share/python-wheels /usr/bin/pip /usr/bin/pip3 /usr/bin/pip3.14; \
    if python3 -c 'import pip' 2>/dev/null || python3 -c 'import ensurepip' 2>/dev/null; then \
      echo "pip or ensurepip is still importable" >&2; exit 1; \
    fi; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*' 2>/dev/null); \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi

# event-router and a2a-gateway (venvs without pip), and the shared secret helper with its
# reader (secretfile.py, which the helper runs for every read; step A review 4) and its
# placeholder list (the one copy lives in the init image's rootfs).
COPY --from=builder /opt/bp/event-router /opt/bp/event-router
COPY --from=builder /opt/bp/a2a-gateway /opt/bp/a2a-gateway
COPY --from=bpinit opt/bp/lib/secret /opt/bp/lib/secret
COPY --from=bpinit opt/bp/lib/secretfile.py /opt/bp/lib/secretfile.py
COPY --from=bpinit opt/bp/etc/placeholders.txt /opt/bp/etc/placeholders.txt

# The services (/opt/bp/services/<svc>/{run,data/check,data/probe}), their uid table
# (/opt/bp/etc/services), the launcher, the gateway and its self-check;
# /opt/bp/bin/healthcheck, Docker's check, runs only the self-check (under run-bounded),
# which asks the gateway's one verdict on GET /healthz: the current child, BP_SERVICE's
# data/check and the relay probe. It never runs data/check itself.
COPY rootfs/ /

# One user per service, from the table (plan Revision 8, call 2): uid = gid, named after
# the service. The build fails on a malformed row, a uid outside the 7100 range, a row
# without its service directory (run, data/check and the relay probe data/probe) or a
# service directory without a row.
RUN set -eu; table=/opt/bp/etc/services; n=0; \
    while read -r svc uid rest; do \
      case $svc in '' | '#'*) continue ;; esac; \
      case $svc in *[!a-z0-9-]* | -*) echo "bad service name in $table: $svc" >&2; exit 1 ;; esac; \
      case $uid in 71[0-9][0-9]) ;; *) echo "$svc: uid $uid is outside 7100-7199" >&2; exit 1 ;; esac; \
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

# Nothing any service runs is writable by any service's user, and still no pip
# anywhere (the venv is checked by the same name pattern). tests/container/test_images.py
# checks that no s6 path is left in the image.
RUN set -eu; \
    for f in /opt/bp/libexec/stack-gateway /opt/bp/libexec/stack-gateway-check \
             /opt/bp/libexec/run-bounded /opt/bp/bin/healthcheck \
             /opt/bp/libexec/egress-proxy /opt/bp/services/egress/data/check \
             /opt/bp/lib/secret /opt/bp/lib/secretfile.py \
             /opt/bp/event-router/venv/bin/python3 /opt/bp/a2a-gateway/venv/bin/python3; do \
      [ -x "$f" ] || { echo "missing or not executable: $f" >&2; exit 1; }; \
    done; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*') \
      || { echo "the pip search failed" >&2; exit 1; }; \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi; \
    while read -r svc uid rest; do \
      case $svc in '' | '#'*) continue ;; esac; \
      writable=$(find /opt/bp -xdev \( -user "$uid" -o -perm -0002 \
        -o \( -group "$uid" -perm -0020 \) \) ! -type l) \
        || { echo "the ownership search failed" >&2; exit 1; }; \
      if [ -n "$writable" ]; then echo "writable by $svc ($uid): $writable" >&2; exit 1; fi; \
    done < /opt/bp/etc/services

# egress's allow-list (Task 4.10) is the image's and nobody else's: root 0644 in a root 0755
# directory, a regular file, not a link, and it parses with the proxy's own reader, so an image
# with a malformed list cannot be built (the proxy would refuse to start on it). compose mounts
# nothing over it (tests/unit/test_compose_config.py, test_shipped_stack_has_no_enforcement_off_switch).
RUN set -eu; \
    [ -f /opt/bp/etc/egress/allow ] && [ ! -L /opt/bp/etc/egress/allow ] \
      || { echo "/opt/bp/etc/egress/allow is not a regular file" >&2; exit 1; }; \
    [ "$(stat -c '%u:%g:%a' /opt/bp/etc/egress/allow)" = "0:0:644" ] \
      || { echo "/opt/bp/etc/egress/allow is not root 0644" >&2; exit 1; }; \
    [ "$(stat -c '%u:%g:%a' /opt/bp/etc/egress)" = "0:0:755" ] \
      || { echo "/opt/bp/etc/egress is not root 0755" >&2; exit 1; }; \
    python3 -I -B -c 'import importlib.machinery as m, importlib.util as u; \
l = m.SourceFileLoader("egress_proxy", "/opt/bp/libexec/egress-proxy"); \
p = u.module_from_spec(u.spec_from_loader("egress_proxy", l)); l.exec_module(p); \
print("egress allow-list:", ", ".join(sorted(p.read_allow_list(p.ALLOW_LIST))))'

# The image's default user is the first service's; compose gives every container its own
# (user:, from the same table). The gateway is the entrypoint and needs BP_SERVICE.
ENV PYTHONDONTWRITEBYTECODE=1
USER 7100:7100
ENTRYPOINT ["/opt/bp/libexec/stack-gateway"]
CMD []
