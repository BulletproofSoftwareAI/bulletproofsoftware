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
