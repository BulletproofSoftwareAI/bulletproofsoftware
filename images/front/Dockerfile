# bulletproofsoftware-front: the front door (Caddy, Task 1.5) and the home and
# setup app (Python 3.14, Milestone 3). The only container with a published
# port, 127.0.0.1:8080.
#
# Build: docker compose build front (compose passes the repo's build/ folder
# as the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/front
#
# Base: the stack's one Python base, Debian python:3.14-slim, pinned by
# version and digest (docs/base-images.md).
FROM docker.io/library/python:3.14.9-slim-trixie@sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8

# The architecture guard runs first: Task 1.5 adds Caddy per architecture
# after it, and the build must stop on anything but amd64/arm64.
ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN groupadd --system --gid 7200 bpfront \
 && useradd --system --uid 7200 --gid 7200 --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin bpfront

# /opt/bp/bin/healthcheck asks GET /healthz on 127.0.0.1:8080; with no front
# door listening it fails closed. /opt/bp/bin/start refuses to run until
# Task 1.5 installs Caddy.
COPY rootfs/ /

USER 7200:7200
ENTRYPOINT ["/opt/bp/bin/start"]
CMD []
