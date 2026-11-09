# bulletproofsoftware-python-services: the Python 3.14 services under one
# supervisor (event-router first, Task 1.5; the rest in Milestone 2).
#
# Build: docker compose build python-services (compose passes the repo's
# build/ folder as the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/python-services
#
# Base: the stack's one Python base, Debian python:3.14-slim, pinned by
# version and digest (docs/base-images.md).
FROM docker.io/library/python:3.14.9-slim-trixie@sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8

# The architecture guard runs first: Task 1.5 downloads s6-overlay per
# architecture after it, and the build must stop on anything but amd64/arm64.
ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

# No package installer at runtime. pip (with its vendored msgpack, urllib3 and
# setuptools) and ensurepip's bundled pip wheel come with the base image; they
# are build tools and carry 5 of its fixable HIGH findings, so they are removed.
# A role that installs Python packages (Task 1.5 on: event-router's venv) does
# it in a separate builder stage FROM this same base digest, which keeps pip,
# then copies only the finished venv into this stage (its python links to
# /usr/local/bin/python3, present in both). The build fails if pip survives.
RUN set -eu; py=/usr/local/lib/python3.14; \
    rm -rf "$py/site-packages/pip" "$py"/site-packages/pip-*.dist-info "$py/ensurepip" \
      /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.14; \
    if python3 -c 'import pip' 2>/dev/null || python3 -c 'import ensurepip' 2>/dev/null; then \
      echo "pip or ensurepip is still importable" >&2; exit 1; \
    fi; \
    left=$(find / -xdev \( -name 'pip*' -o -name 'setuptools*' -o -name '*.whl' \) \
      -not -path '/proc/*' -not -path '/sys/*' 2>/dev/null); \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi

RUN groupadd --system --gid 7100 bpsvc \
 && useradd --system --uid 7100 --gid 7100 --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin bpsvc

# /opt/bp/bin/healthcheck runs every supervised service's data/check; with no
# service installed it fails closed. /opt/bp/bin/start refuses to run until
# Task 1.5 installs the supervisor.
COPY rootfs/ /

USER 7100:7100
ENTRYPOINT ["/opt/bp/bin/start"]
CMD []
