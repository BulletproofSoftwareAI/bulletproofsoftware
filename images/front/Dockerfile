# bulletproofsoftware-front: the front door, Caddy alone (Task 1.5), as uid 7200. The
# only container with a published port, 127.0.0.1:8080. Since Milestone 3 (slice S1;
# owner ruling 2026-11-15) the home app, bphome, is not in this image: it runs in its
# own container, from the -python-services image, and Caddy sends it the home routes.
# So there is no supervisor here: Caddy is the entrypoint, and compose gives the
# container `init: true`, Docker's own init, as PID 1.
#
# Build: docker compose --env-file dev.env build front (compose passes the repo's build/ folder
# as the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/front
#
# Caddy is built from source in a builder stage (docs/base-images.md, "Caddy built
# from source"): Caddy's release binaries carry Go modules with fixable HIGH
# findings, so the cooled Caddy 2.11.7 is compiled with a cooled Go toolchain
# (build/third-party.lock, SHA-256 per arch) and cooled, fixed modules
# (build/caddy/go.mod and go.sum). Only the binary and the licences reach the
# runtime image; the Go toolchain does not.
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md). The runtime image keeps Python for one thing, its health
# check (/opt/bp/bin/healthcheck); no Python package is installed.
# --- builder: Caddy from source ---------------------------------------------
# It runs on the build machine's platform and cross-compiles for TARGETARCH
# (CGO_ENABLED=0), so an amd64 image is not compiled under emulation.
FROM --platform=$BUILDPLATFORM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS builder

ARG TARGETARCH
ARG BUILDARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock

# The Go toolchain for the build machine, checked against its SHA-256 before it
# is extracted (into /usr/local/go).
RUN --mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py \
    --mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock go "$BUILDARCH" /usr/local

# Modules come from proxy.golang.org and are checked against go.sum (go mod
# verify, -mod=readonly: nothing outside go.sum is accepted, and go.mod cannot
# change); the checksum database stays on and no module is exempt from it
# (GONOSUMDB, GOPRIVATE, GONOPROXY and GOINSECURE are cleared). GOTOOLCHAIN=local
# keeps the pinned toolchain from switching to another, and GOWORK=off keeps a
# go.work file anywhere above the module from changing what is built.
# Reproducible flags: -trimpath, no VCS stamp, no build id, CGO_ENABLED=0. The
# binary must then report exactly the pinned toolchain, Caddy and fixed modules,
# and build/check_go_published.py must pass: every module compiled into it is in
# build/caddy/modules.published, none is replaced, the record's cutoff is at least
# 14 days before this build, and the module proxy's own .info (downloaded by this
# build) dates each module exactly as recorded and at least 14 days ago (a module under
# the owner's exception, named in the record and in check_go_published.py, skips the
# 14 days but not the date check).
RUN --mount=type=bind,from=bpbuild,source=caddy,target=/tmp/bp-build/caddy \
    --mount=type=bind,from=bpbuild,source=check_go_published.py,target=/tmp/bp-build/check_go_published.py \
    set -eu; \
    unset GONOSUMDB GOPRIVATE GONOPROXY GOINSECURE GOFLAGS GOSUMDB GOPROXY GOWORK; \
    export PATH=/usr/local/go/bin:$PATH GOTOOLCHAIN=local GOWORK=off GOFLAGS=-mod=readonly \
      GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org GOPATH=/tmp/gopath \
      GOCACHE=/tmp/gocache CGO_ENABLED=0 GOOS=linux GOARCH="$TARGETARCH"; \
    exempt=$(go env GONOSUMDB GOPRIVATE GONOPROXY GOINSECURE | tr -d '\n'); \
    [ -z "$exempt" ] || { echo "modules exempt from the checksum database: $exempt" >&2; exit 1; }; \
    [ "$(go env GOSUMDB)" = sum.golang.org ] || { echo "the checksum database is off" >&2; exit 1; }; \
    [ "$(go env GOWORK)" = off ] || { echo "a go.work file is in use: $(go env GOWORK)" >&2; exit 1; }; \
    cd /tmp/bp-build/caddy; \
    go version | grep -q '^go version go1\.26\.12 ' || { echo "unexpected $(go version)" >&2; exit 1; }; \
    go mod download; \
    go mod verify; \
    mkdir -p /caddy; \
    go build -mod=readonly -trimpath -buildvcs=false -ldflags='-s -w -buildid=' -o /caddy/caddy .; \
    go version -m /caddy/caddy > /caddy/buildinfo.txt; \
    for want in '^/caddy/caddy: go1\.26\.12$' \
        '^	dep	github\.com/caddyserver/caddy/v2	v2\.11\.7	' \
        '^	dep	golang\.org/x/net	v0\.64\.0	' \
        '^	dep	github\.com/go-jose/go-jose/v4	v4\.1\.6	' \
        '^	build	-trimpath=true$' '^	build	CGO_ENABLED=0$' "^	build	GOARCH=$TARGETARCH\$"; do \
      grep -q "$want" /caddy/buildinfo.txt || { echo "the built caddy lacks $want" >&2; \
        cat /caddy/buildinfo.txt >&2; exit 1; }; \
    done; \
    python3 -I /tmp/bp-build/check_go_published.py \
      /tmp/bp-build/caddy/modules.published /caddy/buildinfo.txt "$GOPATH/pkg/mod/cache/download"; \
    cp "$GOPATH/pkg/mod/github.com/caddyserver/caddy/v2@v2.11.7/LICENSE" /caddy/LICENSE; \
    cp /usr/local/go/LICENSE /caddy/LICENSE.go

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

RUN addgroup -S -g 7200 bpfront \
 && adduser -S -D -H -u 7200 -G bpfront -h /nonexistent -s /sbin/nologin bpfront

# Caddy (with its licence and Go's, whose standard library it contains); then the
# Caddyfile and the health check, which asks GET /healthz/front on 127.0.0.1:8080,
# the route Caddy answers itself.
COPY --from=builder /caddy/caddy /usr/bin/caddy
COPY --from=builder /caddy/LICENSE /usr/share/licenses/caddy/LICENSE
COPY --from=builder /caddy/LICENSE.go /usr/share/licenses/go/LICENSE
COPY rootfs/ /

# The binary runs on this architecture and is the pinned Caddy, the shipped
# Caddyfile parses and provisions (anything validate writes goes to a tmpfs that
# is not part of the layer), and no Go toolchain came along.
RUN --mount=type=tmpfs,target=/tmp/v \
    set -eu; [ -x /usr/bin/caddy ] || { echo "caddy is missing" >&2; exit 1; }; \
    caddy version | grep -q '^v2\.11\.7 ' || { echo "unexpected caddy: $(caddy version)" >&2; exit 1; }; \
    HOME=/tmp/v XDG_CONFIG_HOME=/tmp/v/c XDG_DATA_HOME=/tmp/v/d \
      caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile; \
    if command -v go >/dev/null || [ -e /usr/local/go ] || [ -e /tmp/gopath ]; then \
      echo "the Go toolchain reached the runtime image" >&2; exit 1; \
    fi

# Nothing Caddy runs or reads is writable by its user, and still no pip anywhere.
RUN set -eu; \
    for f in /usr/bin/caddy /opt/bp/bin/healthcheck; do \
      [ -x "$f" ] || { echo "missing or not executable: $f" >&2; exit 1; }; \
    done; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*') \
      || { echo "the pip search failed" >&2; exit 1; }; \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi; \
    writable=$(find /opt/bp /etc/caddy /usr/bin/caddy -xdev \
      \( -user 7200 -o -perm -0002 -o \( -group 7200 -perm -0020 \) \) ! -type l) \
      || { echo "the ownership search failed" >&2; exit 1; }; \
    if [ -n "$writable" ]; then echo "writable by the service user: $writable" >&2; exit 1; fi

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

# Caddy runs as this non-root user and is the container's one process (under Docker's
# init). If it cannot start, the container stops and Docker's restart policy starts it
# again. It keeps nothing on disk here: no admin API, no autosave, no certificates;
# whatever it still creates goes to the /tmp tmpfs (HOME and XDG_*), compose's only
# tmpfs for this container.
ENV PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp XDG_CONFIG_HOME=/tmp/caddy/config XDG_DATA_HOME=/tmp/caddy/data
USER 7200:7200
ENTRYPOINT ["/usr/bin/caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
CMD []
