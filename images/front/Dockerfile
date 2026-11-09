# bulletproofsoftware-front: the front door (Caddy, Task 1.5) and the home and
# setup app (Python 3.14, Milestone 3). The only container with a published
# port, 127.0.0.1:8080.
#
# Build: docker compose build front (compose passes the repo's build/ folder
# as the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/front
#
# Caddy is downloaded in a builder stage, pinned by version and SHA-256 per
# architecture in build/third-party.lock.
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md).
# --- builder: the Caddy download --------------------------------------------
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS builder

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock

# Caddy's release binary for this architecture, checked against its SHA-256
# (build/third-party.lock) before it is extracted; then the shipped Caddyfile
# must parse and provision.
RUN --mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py \
    --mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock caddy "$TARGETARCH" \
      /caddy --member caddy --member LICENSE
RUN --mount=type=bind,source=rootfs/etc/caddy/Caddyfile,target=/tmp/Caddyfile \
    HOME=/tmp XDG_CONFIG_HOME=/tmp/c XDG_DATA_HOME=/tmp/d \
    /caddy/caddy validate --config /tmp/Caddyfile --adapter caddyfile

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

RUN addgroup -S -g 7200 bpfront \
 && adduser -S -D -H -u 7200 -G bpfront -h /nonexistent -s /sbin/nologin bpfront

# Caddy (with its licence) and the Caddyfile; /opt/bp/bin/healthcheck asks
# GET /healthz on 127.0.0.1:8080, which passes only when python-services' own
# check passes.
COPY --from=builder /caddy/caddy /usr/bin/caddy
COPY --from=builder /caddy/LICENSE /usr/share/licenses/caddy/LICENSE
COPY rootfs/ /

RUN set -eu; [ -x /usr/bin/caddy ] || { echo "caddy is missing" >&2; exit 1; }; \
    caddy version | grep -q '^v2\.11\.7 ' || { echo "unexpected caddy: $(caddy version)" >&2; exit 1; }

# Caddy keeps nothing on disk here: no admin API, no autosave, no certificates;
# whatever it still creates goes to the /tmp tmpfs.
ENV HOME=/tmp XDG_CONFIG_HOME=/tmp/caddy/config XDG_DATA_HOME=/tmp/caddy/data
USER 7200:7200
ENTRYPOINT ["/usr/bin/caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
CMD []
