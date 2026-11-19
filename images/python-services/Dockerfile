# bulletproofsoftware-python-services: the role image of every Python 3.14 service
# container (event-router first, Task 1.5; a2a-gateway, Task 2.7; the rest in
# Milestone 2; bphome, the home app, since Milestone 3's slice S1, when it left the
# front container). Since plan Revision 8 each service runs in its own container, all
# started from this one image:
# compose names the service (BP_SERVICE) and its uid, and stack-gateway, the
# entrypoint, runs that one service as its child. There is no supervisor in the image;
# compose gives every container `init: true`, Docker's own init, as PID 1.
#
# Build: stage the component sources, then build (compose passes the named
# contexts "bpbuild" = build/, "bpinit" = images/init/rootfs for the shared
# secret helper, "bpcomponents" = .build/components, "bphome" = home/ for the home
# app's package and its lock):
#   python3 build/stage_component.py event-router
#   python3 build/stage_component.py a2a-gateway
#   docker compose --env-file dev.env build event-router
# By hand:
#   docker buildx build --build-context bpbuild=build \
#     --build-context bpinit=images/init/rootfs \
#     --build-context bpcomponents=.build/components \
#     --build-context bphome=home images/python-services
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md). Python packages are pinned by version and wheel SHA-256
# in build/components/*.requirements.txt and, for the home app, home/requirements.txt
# (the same pins and hashes where the two share a package; plan Revision 6, call 10).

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

# bphome, the home app (Task 1.7; Milestone 3, slice S1: built here, not in the front
# image, which is Caddy alone). It is this repo's own code (home/), not a component, so
# there is no commit to pin: the named context "bphome" is the tree being built.
# The venv: wheels only, every one checked against its SHA-256, no dependency pip would
# pick by itself; then pip check, then pip itself is removed. The venv holds native
# wheels (pydantic-core, markupsafe) for TARGETARCH, which this stage runs on.
# cffi (argon2-cffi needs it) ships cffi/setuptools_ext.py, a hook for building C extensions
# with setuptools: nothing at run time imports it and there is no setuptools here, so the
# file is removed and the leftover check below stays as it was (no name is excused). The
# import check further down makes one hash, so a cffi that needed the file would fail there.
RUN --mount=type=bind,from=bphome,source=requirements.txt,target=/tmp/bp-home/requirements.txt \
    set -eu; \
    python3 -I -m venv /opt/bp/bphome/venv; \
    py=/opt/bp/bphome/venv/bin/python3; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$py" -I -m pip install --no-cache-dir \
      --require-hashes --only-binary=:all: --no-deps -r /tmp/bp-home/requirements.txt; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$py" -I -m pip check; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$py" -I -m pip uninstall --yes pip; \
    [ -f /opt/bp/bphome/venv/lib/python3.14/site-packages/cffi/setuptools_ext.py ] \
      || { echo "cffi/setuptools_ext.py is not where it was: read cffi again" >&2; exit 1; }; \
    rm -f /opt/bp/bphome/venv/lib/python3.14/site-packages/cffi/setuptools_ext.py \
      /opt/bp/bphome/venv/lib/python3.14/site-packages/cffi/__pycache__/setuptools_ext.*.pyc; \
    left=$(find /opt/bp/bphome/venv \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' \
      -o -name 'setuptools*' \) -print); \
    [ -z "$left" ] || { echo "pip is still in the venv: $left" >&2; exit 1; }
COPY --from=bphome bphome /opt/bp/bphome/app/bphome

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
    mkdir /opt/bp/bphome/app/bphome/static/fonts; \
    for pkg in plex-sans plex-sans-condensed; do \
      grep -q '^SIL OPEN FONT LICENSE Version 1.1 ' "/tmp/fonts/$pkg/package/LICENSE.txt" \
        || { echo "$pkg: the licence is not the SIL OFL 1.1" >&2; exit 1; }; \
      mkdir -p "/fonts/licenses/ibm-$pkg"; \
      cp "/tmp/fonts/$pkg/package/LICENSE.txt" "/fonts/licenses/ibm-$pkg/LICENSE.txt"; \
      cp "/tmp/fonts/$pkg/$W/"*.woff2 /opt/bp/bphome/app/bphome/static/fonts/; \
    done; \
    for f in /opt/bp/bphome/app/bphome/static/fonts/*.woff2; do \
      [ "$(head -c 4 "$f")" = wOF2 ] || { echo "not a WOFF2 file: $f" >&2; exit 1; }; \
    done; \
    [ "$(ls /opt/bp/bphome/app/bphome/static/fonts | wc -l)" -eq 5 ] || { echo "expected 5 fonts" >&2; exit 1; }

# The Terminal page's screen (Task 4.4, "Terminal tools pinned"): xterm.js 6.0.0 and its fit
# addon 0.11.0, MIT, from their npm registry tarballs, each checked against its SHA-256 in
# build/third-party.lock before anything is extracted. The browser never gets a page from the
# workspace container, so the screen is the home app's own static files: only lib/xterm.js,
# css/xterm.css and lib/addon-fit.js, unmodified, go to static/xterm/ (served as
# /static/xterm/xterm.js, /static/xterm/xterm.css and /static/xterm/addon-fit.js), and each
# package's licence to /usr/share/licenses/<entry>/ (through /fonts/licenses, the folder the
# runtime stage copies there). No source map, ES module build or other member is taken. The
# page that loads them is slice S9's.
RUN --mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py \
    --mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock \
    set -eu; S=/opt/bp/bphome/app/bphome/static/xterm; \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock xterm "$TARGETARCH" /tmp/xterm/xterm \
      --member package/LICENSE --member package/lib/xterm.js --member package/css/xterm.css; \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock xterm-addon-fit "$TARGETARCH" /tmp/xterm/xterm-addon-fit \
      --member package/LICENSE --member package/lib/addon-fit.js; \
    mkdir "$S"; \
    cp /tmp/xterm/xterm/package/lib/xterm.js "$S/xterm.js"; \
    cp /tmp/xterm/xterm/package/css/xterm.css "$S/xterm.css"; \
    cp /tmp/xterm/xterm-addon-fit/package/lib/addon-fit.js "$S/addon-fit.js"; \
    chmod 0644 "$S"/*; chmod 0755 "$S"; \
    for pkg in xterm xterm-addon-fit; do \
      grep -q '^Permission is hereby granted, free of charge, to any person obtaining a copy$' "/tmp/xterm/$pkg/package/LICENSE" \
        || { echo "$pkg: the licence is not the MIT text" >&2; exit 1; }; \
      mkdir -p "/fonts/licenses/$pkg"; \
      cp "/tmp/xterm/$pkg/package/LICENSE" "/fonts/licenses/$pkg/LICENSE"; \
    done; \
    [ "$(ls -A "$S" | tr '\n' ' ')" = "addon-fit.js xterm.css xterm.js " ] \
      || { echo "static/xterm does not hold exactly the three files" >&2; exit 1; }; \
    for f in xterm.js xterm.css addon-fit.js; do \
      [ -s "$S/$f" ] || { echo "empty: $S/$f" >&2; exit 1; }; \
    done
# The app is byte-compiled and must import with the venv's Python. Sign-in (Task 3.2)
# needs argon2-cffi, whose bindings are a native wheel over cffi: both are imported and one
# small hash is made and verified, so a wheel that installs but cannot load fails here.
# The setup form (Task 3.3) draws its QR code with segno: imported, and one code is drawn.
RUN set -eu; py=/opt/bp/bphome/venv/bin/python3; \
    "$py" -I -m compileall -q /opt/bp/bphome/app /opt/bp/bphome/venv/lib >/dev/null; \
    cd / && "$py" -I -c "import sys; sys.path.insert(0, '/opt/bp/bphome/app'); \
import argon2, cffi, segno, bphome.app, bphome.admin, bphome.setupform, fastapi, jinja2, pg8000, uvicorn; \
h = argon2.PasswordHasher(time_cost=1, memory_cost=8, parallelism=1); \
assert h.verify(h.hash('import check'), 'import check'); \
assert bphome.setupform.qr_svg('otpauth://totp/import:check').startswith('<svg '); \
print('builder: bphome imports; fastapi', fastapi.__version__, '; pg8000', pg8000.__version__, \
'; cffi', cffi.__version__, '; argon2 hashes; segno', segno.__version__, 'draws')"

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

# event-router, a2a-gateway and bphome (venvs without pip; bphome's app with its fonts and
# the Terminal page's xterm.js files, and the licences of both), and the shared secret helper with its
# reader (secretfile.py, which the helper runs for every read; step A review 4) and its
# placeholder list (the one copy lives in the init image's rootfs).
COPY --from=builder /opt/bp/event-router /opt/bp/event-router
COPY --from=builder /opt/bp/a2a-gateway /opt/bp/a2a-gateway
COPY --from=builder /opt/bp/bphome /opt/bp/bphome
COPY --from=builder /fonts/licenses/ /usr/share/licenses/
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
             /opt/bp/event-router/venv/bin/python3 /opt/bp/a2a-gateway/venv/bin/python3 \
             /opt/bp/bphome/venv/bin/python3 /opt/bp/libexec/bphome-serve \
             /opt/bp/libexec/bphome-admin; do \
      [ -x "$f" ] || { echo "missing or not executable: $f" >&2; exit 1; }; \
    done; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name 'setuptools*' \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*') \
      || { echo "the pip search failed" >&2; exit 1; }; \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi; \
    cd / && /opt/bp/bphome/venv/bin/python3 -I -B -c "import sys; \
sys.path.insert(0, '/opt/bp/bphome/app'); import argon2, cffi, segno, bphome.app, bphome.admin, bphome.setupform; \
h = argon2.PasswordHasher(time_cost=1, memory_cost=8, parallelism=1); \
assert h.verify(h.hash('import check'), 'import check'); \
assert bphome.setupform.qr_svg('otpauth://totp/import:check').startswith('<svg '); \
assert bphome.setupform.read_placeholders(); \
print('runtime: bphome imports; argon2 hashes; segno draws; the placeholder list reads')"; \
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
# The home app's data directory (Task 3.1; Milestone 3 spec 2.3), the mount point of the
# bphome-data volume: its uid alone, 0700, the row in the init image's volume-owners. init
# mounts the volume first and gives it this owner; the mount point carries it too, so the
# app never finds a root-owned /data/bphome whichever container meets an empty volume.
RUN mkdir -p /data/bphome && chown 7108:7108 /data/bphome && chmod 0700 /data/bphome
# The mount point of the approval-decisions volume (Task 5.2), the same way: the home
# app's uid, 0750, its row in volume-owners.
RUN mkdir -p /data/approvals/decisions && chown 7108:7108 /data/approvals/decisions \
 && chmod 0750 /data/approvals/decisions

# The image's default user is the first service's; compose gives every container its own
# (user:, from the same table). The gateway is the entrypoint and needs BP_SERVICE.
ENV PYTHONDONTWRITEBYTECODE=1
USER 7100:7100
ENTRYPOINT ["/opt/bp/libexec/stack-gateway"]
CMD []
