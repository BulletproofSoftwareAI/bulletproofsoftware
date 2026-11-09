# bulletproofsoftware-python-services: the Python 3.14 services under one
# supervisor (event-router first, Task 1.5; the rest in Milestone 2).
#
# Build: docker compose build python-services (compose passes the repo's
# build/ folder as the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/python-services
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md).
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
# fails if pip survives. BusyBox's pipe_progress applet is not pip.
RUN set -eu; py=/usr/lib/python3.14; \
    rm -rf "$py/site-packages/pip" "$py"/site-packages/pip-*.dist-info "$py/ensurepip" \
      /usr/share/python-wheels /usr/bin/pip /usr/bin/pip3 /usr/bin/pip3.14; \
    if python3 -c 'import pip' 2>/dev/null || python3 -c 'import ensurepip' 2>/dev/null; then \
      echo "pip or ensurepip is still importable" >&2; exit 1; \
    fi; \
    left=$(find / -xdev \( -name 'pip*' -o -name 'setuptools*' -o -name '*.whl' \) \
      ! -name pipe_progress -not -path '/proc/*' -not -path '/sys/*' 2>/dev/null); \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi

RUN addgroup -S -g 7100 bpsvc \
 && adduser -S -D -H -u 7100 -G bpsvc -h /nonexistent -s /sbin/nologin bpsvc

# /opt/bp/bin/healthcheck runs every supervised service's data/check; with no
# service installed it fails closed. /opt/bp/bin/start refuses to run until
# Task 1.5 installs the supervisor.
COPY rootfs/ /

USER 7100:7100
ENTRYPOINT ["/opt/bp/bin/start"]
CMD []
