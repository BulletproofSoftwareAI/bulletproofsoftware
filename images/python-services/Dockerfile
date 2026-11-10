# bulletproofsoftware-python-services: the Python 3.14 services under s6-overlay,
# non-root (event-router first, Task 1.5; the rest in Milestone 2).
#
# Build: stage the component sources, then build (compose passes the named
# contexts "bpbuild" = build/, "bpinit" = images/init/rootfs for the shared
# secret helper, "bpcomponents" = .build/components):
#   python3 build/stage_component.py event-router
#   docker compose --env-file dev.env build python-services
# By hand:
#   docker buildx build --build-context bpbuild=build \
#     --build-context bpinit=images/init/rootfs \
#     --build-context bpcomponents=.build/components images/python-services
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md). Third-party downloads (s6-overlay) are pinned by
# version and SHA-256 per architecture in build/third-party.lock; Python
# packages by version and wheel SHA-256 in build/components/*.requirements.txt.

# --- builder: downloads and the venv; pip lives only here ----------------------
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS builder

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock

# s6-overlay for this architecture plus its noarch part, each checked against
# its SHA-256 before anything is extracted.
RUN --mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py \
    --mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock s6-overlay "$TARGETARCH" /s6root

# event-router at the components.lock commit (tests/build/test_event_router_build.py
# ties this pin to the lock; event-router.sh refuses any other staged commit).
ARG EVENT_ROUTER_COMMIT=cde22489bbe70ec0f39c7068902a6b4434dae097
RUN --mount=type=bind,from=bpcomponents,source=event-router,target=/tmp/bp-src/event-router \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/event-router.sh /tmp/bp-src/event-router /opt/bp/event-router \
      "$EVENT_ROUTER_COMMIT" /tmp/bp-build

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

RUN addgroup -S -g 7100 bpsvc \
 && adduser -S -D -H -u 7100 -G bpsvc -h /nonexistent -s /sbin/nologin bpsvc

# s6-overlay, event-router (venv without pip), and the shared secret helper with
# its placeholder list (the one copy lives in the init image's rootfs).
COPY --from=builder /s6root/ /
COPY --from=builder /opt/bp/event-router /opt/bp/event-router
COPY --from=bpinit opt/bp/lib/secret /opt/bp/lib/secret
COPY --from=bpinit opt/bp/etc/placeholders.txt /opt/bp/etc/placeholders.txt

# The s6-rc services (event-router, stack-gateway), their data/check health
# checks, the launcher and the gateway; /opt/bp/bin/healthcheck runs every
# service's data/check and is what Docker and the front door's /healthz call.
COPY rootfs/ /

# Nothing the services run is writable by their user, and still no pip anywhere
# (the venv and s6-overlay are checked by the same name pattern).
RUN set -eu; \
    for f in /init /command/s6-svscan /opt/bp/event-router/venv/bin/python3; do \
      [ -x "$f" ] || { echo "missing or not executable: $f" >&2; exit 1; }; \
    done; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*') \
      || { echo "the pip search failed" >&2; exit 1; }; \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi; \
    writable=$(find /opt/bp /etc/s6-overlay /command /package -xdev \( -user 7100 -o -perm -0002 \
      -o \( -group 7100 -perm -0020 \) \) \
      ! -type l) || { echo "the ownership search failed" >&2; exit 1; }; \
    if [ -n "$writable" ]; then echo "writable by the service user: $writable" >&2; exit 1; fi

# s6-overlay runs as this non-root user; compose gives /run as a tmpfs owned by it.
# A service that cannot start stops the container (stage 2 failure: exit).
ENV S6_BEHAVIOUR_IF_STAGE2_FAILS=2 \
    S6_VERBOSITY=1 \
    PYTHONDONTWRITEBYTECODE=1
USER 7100:7100
ENTRYPOINT ["/init"]
CMD []
