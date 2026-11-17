# bulletproofsoftware-front: the front door (Caddy, Task 1.5) and the home app
# bphome (Python 3.14, Task 1.7), both supervised by s6-overlay as uid 7200 (plan
# Revision 6, call 3). The only container with a published port, 127.0.0.1:8080.
#
# Build: docker compose --env-file dev.env build front (compose passes the repo's build/ folder
# as the named context "bpbuild" and home/ as "bphome"). By hand:
#   docker buildx build --build-context bpbuild=build --build-context bphome=home images/front
#
# Caddy is built from source in a builder stage (docs/base-images.md, "Caddy built
# from source"): Caddy's release binaries carry Go modules with fixable HIGH
# findings, so the cooled Caddy 2.11.7 is compiled with a cooled Go toolchain
# (build/third-party.lock, SHA-256 per arch) and cooled, fixed modules
# (build/caddy/go.mod and go.sum). Only the binary and the licences reach the
# runtime image; the Go toolchain does not.
#
# bphome's venv is built in its own builder stage from home/requirements.txt
# (version and wheel SHA-256 per package, the same pins and hashes as
# -python-services; plan Revision 6, call 10); only the venv, without pip, the
# app's source and its self-hosted fonts (IBM Plex, from build/third-party.lock,
# call 14) reach the runtime image.
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md). s6-overlay is pinned by version and SHA-256 per
# architecture in build/third-party.lock.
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
# build) dates each module exactly as recorded and at least 14 days ago.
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
    go version | grep -q '^go version go1\.26\.10 ' || { echo "unexpected $(go version)" >&2; exit 1; }; \
    go mod download; \
    go mod verify; \
    mkdir -p /caddy; \
    go build -mod=readonly -trimpath -buildvcs=false -ldflags='-s -w -buildid=' -o /caddy/caddy .; \
    go version -m /caddy/caddy > /caddy/buildinfo.txt; \
    for want in '^/caddy/caddy: go1\.26\.10$' \
        '^	dep	github\.com/caddyserver/caddy/v2	v2\.11\.7	' \
        '^	dep	golang\.org/x/net	v0\.62\.0	' \
        '^	dep	github\.com/go-jose/go-jose/v4	v4\.1\.6	' \
        '^	build	-trimpath=true$' '^	build	CGO_ENABLED=0$' "^	build	GOARCH=$TARGETARCH\$"; do \
      grep -q "$want" /caddy/buildinfo.txt || { echo "the built caddy lacks $want" >&2; \
        cat /caddy/buildinfo.txt >&2; exit 1; }; \
    done; \
    python3 -I /tmp/bp-build/check_go_published.py \
      /tmp/bp-build/caddy/modules.published /caddy/buildinfo.txt "$GOPATH/pkg/mod/cache/download"; \
    cp "$GOPATH/pkg/mod/github.com/caddyserver/caddy/v2@v2.11.7/LICENSE" /caddy/LICENSE; \
    cp /usr/local/go/LICENSE /caddy/LICENSE.go

# --- builder: s6-overlay and bphome's venv; pip lives only here --------------
# It runs on the target platform: the venv holds native wheels (pydantic-core,
# markupsafe) for TARGETARCH.
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS home-builder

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

# The venv: wheels only, every one checked against its SHA-256, no dependency
# pip would pick by itself; then pip check, then pip itself is removed. The app
# is byte-compiled and must import with the venv's Python.
RUN --mount=type=bind,from=bphome,source=requirements.txt,target=/tmp/bp-home/requirements.txt \
    set -eu; \
    python3 -I -m venv /opt/bp/home/venv; \
    py=/opt/bp/home/venv/bin/python3; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$py" -I -m pip install --no-cache-dir \
      --require-hashes --only-binary=:all: --no-deps -r /tmp/bp-home/requirements.txt; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$py" -I -m pip check; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$py" -I -m pip uninstall --yes pip; \
    left=$(find /opt/bp/home/venv \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' \
      -o -name 'setuptools*' \) -print); \
    [ -z "$left" ] || { echo "pip is still in the venv: $left" >&2; exit 1; }
COPY --from=bphome bphome /opt/bp/home/app/bphome

# The home app's fonts (plan Revision 6, call 14): IBM Plex Sans and IBM Plex Sans
# Condensed 1.1.0, from their npm registry tarballs, each checked against its SHA-256
# in build/third-party.lock before anything is extracted. Only the WOFF2 files the
# stylesheet names, unmodified, go to the app's static folder, and the SIL OFL 1.1
# licence of each package to /usr/share/licenses.
RUN --mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py \
    --mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock \
    set -eu; W=package/fonts/complete/woff2; \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock plex-sans "$TARGETARCH" /tmp/fonts/plex-sans \
      --member package/LICENSE.txt --member $W/IBMPlexSans-Regular.woff2 --member $W/IBMPlexSans-Medium.woff2 \
      --member $W/IBMPlexSans-SemiBold.woff2 --member $W/IBMPlexSans-Bold.woff2; \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock plex-sans-condensed "$TARGETARCH" /tmp/fonts/plex-sans-condensed \
      --member package/LICENSE.txt --member $W/IBMPlexSansCondensed-SemiBold.woff2; \
    mkdir /opt/bp/home/app/bphome/static/fonts; \
    for pkg in plex-sans plex-sans-condensed; do \
      grep -q '^SIL OPEN FONT LICENSE Version 1.1 ' "/tmp/fonts/$pkg/package/LICENSE.txt" \
        || { echo "$pkg: the licence is not the SIL OFL 1.1" >&2; exit 1; }; \
      mkdir -p "/fonts/licenses/ibm-$pkg"; \
      cp "/tmp/fonts/$pkg/package/LICENSE.txt" "/fonts/licenses/ibm-$pkg/LICENSE.txt"; \
      cp "/tmp/fonts/$pkg/$W/"*.woff2 /opt/bp/home/app/bphome/static/fonts/; \
    done; \
    for f in /opt/bp/home/app/bphome/static/fonts/*.woff2; do \
      [ "$(head -c 4 "$f")" = wOF2 ] || { echo "not a WOFF2 file: $f" >&2; exit 1; }; \
    done; \
    [ "$(ls /opt/bp/home/app/bphome/static/fonts | wc -l)" -eq 5 ] || { echo "expected 5 fonts" >&2; exit 1; }
RUN set -eu; py=/opt/bp/home/venv/bin/python3; \
    "$py" -I -m compileall -q /opt/bp/home/app /opt/bp/home/venv/lib >/dev/null; \
    cd / && "$py" -I -c "import sys; sys.path.insert(0, '/opt/bp/home/app'); \
import bphome.app, fastapi, jinja2, pg8000, uvicorn; \
print('home-builder: bphome imports; fastapi', fastapi.__version__, '; pg8000', pg8000.__version__)"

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

# s6-overlay; Caddy (with its licence and Go's, whose standard library it
# contains); bphome's venv (no pip) and app; then the Caddyfile, the s6-rc
# services (caddy, bphome, and since Task 2.2 ollama-relay, the stack's one way
# out to the user's Ollama; standard library only), bphome's launcher and the
# health check, which asks GET /healthz/front on 127.0.0.1:8080 (Caddy, then
# bphome). The relay is not part of that check: it is off by default.
COPY --from=home-builder /s6root/ /
COPY --from=builder /caddy/caddy /usr/bin/caddy
COPY --from=builder /caddy/LICENSE /usr/share/licenses/caddy/LICENSE
COPY --from=builder /caddy/LICENSE.go /usr/share/licenses/go/LICENSE
COPY --from=home-builder /opt/bp/home /opt/bp/home
COPY --from=home-builder /fonts/licenses/ /usr/share/licenses/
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

# Nothing the services run is writable by their user, and still no pip anywhere
# (the venv and s6-overlay are checked by the same name pattern).
RUN set -eu; \
    for f in /init /command/s6-svscan /opt/bp/home/venv/bin/python3 /opt/bp/libexec/bphome-serve \
             /opt/bp/libexec/ollama-relay /etc/s6-overlay/s6-rc.d/ollama-relay/run; do \
      [ -x "$f" ] || { echo "missing or not executable: $f" >&2; exit 1; }; \
    done; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*') \
      || { echo "the pip search failed" >&2; exit 1; }; \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi; \
    writable=$(find /opt/bp /etc/s6-overlay /etc/caddy /command /package /usr/bin/caddy -xdev \
      \( -user 7200 -o -perm -0002 -o \( -group 7200 -perm -0020 \) \) ! -type l) \
      || { echo "the ownership search failed" >&2; exit 1; }; \
    if [ -n "$writable" ]; then echo "writable by the service user: $writable" >&2; exit 1; fi

# s6-overlay runs as this non-root user and supervises Caddy, bphome and the
# Ollama relay, which share it (plan Revision 6, call 3); compose gives /run as a tmpfs owned by it.
# A service that cannot start stops the container (stage 2 failure: exit).
# Caddy keeps nothing on disk here: no admin API, no autosave, no certificates;
# whatever it still creates goes to the /tmp tmpfs (its run script sets HOME and
# XDG_* itself, so it does not depend on what s6 passes on).
ENV S6_BEHAVIOUR_IF_STAGE2_FAILS=2 \
    S6_VERBOSITY=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp XDG_CONFIG_HOME=/tmp/caddy/config XDG_DATA_HOME=/tmp/caddy/data
USER 7200:7200
ENTRYPOINT ["/init"]
CMD []
