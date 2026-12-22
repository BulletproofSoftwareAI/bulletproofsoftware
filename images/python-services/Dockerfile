# bulletproofsoftware-python-services: the role image of every Python 3.14 service
# container (event-router first, Task 1.5; a2a-gateway, Task 2.7;
# runtime-security, Task 2.8; the rest in Milestone 2; bphome, the home app, since
# Milestone 3's slice S1, when it left the front container). Since plan Revision 8
# each service runs in its own container, all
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
#   python3 build/stage_component.py runtime-security
#   python3 build/stage_component.py authz-broker
#   python3 build/stage_component.py metrics-engine
#   python3 build/stage_component.py docs-portal
#   python3 build/stage_component.py memory
#   python3 build/stage_component.py compliance
#   docker compose --env-file dev.env build event-router
# By hand:
#   docker buildx build --build-context bpbuild=build \
#     --build-context bpinit=images/init/rootfs \
#     --build-context bpcomponents=.build/components \
#     --build-context bphome=home images/python-services
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md) and, in this role only, WeasyPrint's Pango and fonts from
# build/wolfi-weasyprint.lock (docs-portal's PDF export, Task 2.10, and compliance's
# sealed documents, Task 2.3). Python packages are pinned by version and wheel SHA-256
# in build/components/*.requirements.txt and, for the home app, home/requirements.txt
# (the same pins and hashes where the two share a package; plan Revision 6, call 10).

# --- builder: the venvs; pip lives only here -----------------------------------
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS builder

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    --mount=type=bind,from=bpbuild,source=wolfi-weasyprint.lock,target=/tmp/bp-build/wolfi-weasyprint.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock /tmp/bp-build/wolfi-weasyprint.lock

# event-router at the components.lock commit (tests/build/test_event_router_build.py
# ties this pin to the lock; event-router.sh refuses any other staged commit).
ARG EVENT_ROUTER_COMMIT=c093f7a2ba5783d8af69ea6a672dfad4a0bd0e4d
RUN --mount=type=bind,from=bpcomponents,source=event-router,target=/tmp/bp-src/event-router \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/event-router.sh /tmp/bp-src/event-router /opt/bp/event-router \
      "$EVENT_ROUTER_COMMIT" /tmp/bp-build

# a2a-gateway at the components.lock commit (tests/build/test_a2a_gateway_build.py ties
# this pin to the lock; a2a-gateway.sh refuses any other staged commit). Since v1.4.0 (G6)
# it imports the authz broker's web adapter: a2a-gateway.sh copies the aab package from the
# staged authz-broker source, and refuses unless that staging is the commit the gateway pins.
ARG A2A_GATEWAY_COMMIT=58fa32d2333ae75027e5acd10fe280e4863b378b
RUN --mount=type=bind,from=bpcomponents,source=a2a-gateway,target=/tmp/bp-src/a2a-gateway \
    --mount=type=bind,from=bpcomponents,source=authz-broker,target=/tmp/bp-src/authz-broker \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/a2a-gateway.sh /tmp/bp-src/a2a-gateway /opt/bp/a2a-gateway \
      "$A2A_GATEWAY_COMMIT" /tmp/bp-build /tmp/bp-src/authz-broker

# runtime-security at the components.lock commit (tests/build/test_runtime_security_build.py
# ties this pin to the lock; runtime-security.sh refuses any other staged commit).
ARG RUNTIME_SECURITY_COMMIT=d8cd7af6611e3898905f890f9e9f0bcaa826d150
RUN --mount=type=bind,from=bpcomponents,source=runtime-security,target=/tmp/bp-src/runtime-security \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/runtime-security.sh /tmp/bp-src/runtime-security /opt/bp/runtime-security \
      "$RUNTIME_SECURITY_COMMIT" /tmp/bp-build

# authz-broker at the components.lock commit (tests/build/test_authz_broker_build.py ties
# this pin to the lock; authz-broker.sh refuses any other staged commit).
ARG AUTHZ_BROKER_COMMIT=5ef4282d9b118ed2c399ed0c71e6ff716aa9910b
RUN --mount=type=bind,from=bpcomponents,source=authz-broker,target=/tmp/bp-src/authz-broker \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/authz-broker.sh /tmp/bp-src/authz-broker /opt/bp/authz-broker \
      "$AUTHZ_BROKER_COMMIT" /tmp/bp-build

# metrics-engine at the components.lock commit (tests/build/test_metrics_engine_build.py
# ties this pin to the lock; metrics-engine.sh refuses any other staged commit).
ARG METRICS_ENGINE_COMMIT=a91adeda3a105ee33f15d68281a3727917f777f2
RUN --mount=type=bind,from=bpcomponents,source=metrics-engine,target=/tmp/bp-src/metrics-engine \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/metrics-engine.sh /tmp/bp-src/metrics-engine /opt/bp/metrics-engine \
      "$METRICS_ENGINE_COMMIT" /tmp/bp-build

# docs-portal at the components.lock commit (tests/build/test_docs_portal_build.py ties
# this pin to the lock; docs-portal.sh refuses any other staged commit, and renders a
# PDF with the libraries installed above before the stage ends).
ARG DOCS_PORTAL_COMMIT=93858ba5c27344b68b823e56e65a3549fbdcc0f2
RUN --mount=type=bind,from=bpcomponents,source=docs-portal,target=/tmp/bp-src/docs-portal \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/docs-portal.sh /tmp/bp-src/docs-portal /opt/bp/docs-portal \
      "$DOCS_PORTAL_COMMIT" /tmp/bp-build
# memory's dashboard (Task 2.2, M8), from memory's staging at the components.lock commit
# (tests/build/test_memory_dashboard_build.py ties this pin to the lock; memory-dashboard.sh
# refuses any other staged commit). Its venv is hash-pinned in
# build/components/memory-dashboard.requirements.txt.
ARG MEMORY_COMMIT=5fe4471c534942b7f84460e6550ea12f08253eeb
RUN --mount=type=bind,from=bpcomponents,source=memory,target=/tmp/bp-src/memory \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/memory-dashboard.sh /tmp/bp-src/memory /opt/bp/memory-dashboard \
      "$MEMORY_COMMIT" /tmp/bp-build

# compliance's bpcd at the components.lock commit (tests/build/test_compliance_build.py
# ties this pin to the lock; compliance.sh refuses any other staged commit). The component
# declares version ranges, so compliance.sh checks the venv lock against them first.
ARG COMPLIANCE_COMMIT=3f0af924345a06d4e4b67f2c8dd2485c41af6969
RUN --mount=type=bind,from=bpcomponents,source=compliance,target=/tmp/bp-src/compliance \
    --mount=type=bind,from=bpbuild,target=/tmp/bp-build \
    sh /tmp/bp-build/components/compliance.sh /tmp/bp-src/compliance /opt/bp/compliance \
      "$COMPLIANCE_COMMIT" /tmp/bp-build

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
# The Terminal page's screen since the owner's ruling W2 (Task 4.4): ghostty-web 0.4.0, MIT,
# Ghostty's terminal engine as WebAssembly, from its npm registry tarball, checked against its
# SHA-256 in build/third-party.lock before anything is extracted. Only dist/ghostty-web.js (an
# ES module), dist/ghostty-vt.wasm and the 41-byte module the first imports by its relative
# name, dist/__vite-browser-external-2447137e.js (an empty object; without it the page would
# log a 404), unmodified, go to static/ghostty/ (served as /static/ghostty/<name>), and the
# licence to /usr/share/licenses/ghostty-web/. The page loads the WebAssembly from
# /static/ghostty/ghostty-vt.wasm, never the copy inlined in ghostty-web.js. The xterm.js files
# above stay in the image, unused, as the recorded fallback (docs/base-images.md).
RUN --mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py \
    --mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock \
    set -eu; S=/opt/bp/bphome/app/bphome/static/ghostty; D=/tmp/ghostty/ghostty-web/package; \
    python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock ghostty-web "$TARGETARCH" /tmp/ghostty/ghostty-web \
      --member package/LICENSE --member package/dist/ghostty-web.js --member package/dist/ghostty-vt.wasm \
      --member package/dist/__vite-browser-external-2447137e.js; \
    mkdir "$S"; \
    cp "$D/dist/ghostty-web.js" "$S/ghostty-web.js"; \
    cp "$D/dist/ghostty-vt.wasm" "$S/ghostty-vt.wasm"; \
    cp "$D/dist/__vite-browser-external-2447137e.js" "$S/__vite-browser-external-2447137e.js"; \
    chmod 0644 "$S"/*; chmod 0755 "$S"; \
    grep -q '^Permission is hereby granted, free of charge, to any person obtaining a copy$' "$D/LICENSE" \
      || { echo "ghostty-web: the licence is not the MIT text" >&2; exit 1; }; \
    mkdir -p /fonts/licenses/ghostty-web; \
    cp "$D/LICENSE" /fonts/licenses/ghostty-web/LICENSE; \
    [ "$(ls -A "$S" | wc -l)" -eq 3 ] \
      || { echo "static/ghostty does not hold exactly the three files" >&2; exit 1; }; \
    python3 -I -c 'import sys; sys.exit(0 if open(sys.argv[1], "rb").read(4) == b"\0asm" else "not a WebAssembly file: " + sys.argv[1])' "$S/ghostty-vt.wasm"; \
    for f in ghostty-web.js ghostty-vt.wasm __vite-browser-external-2447137e.js; do \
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

# Python 3.14 and WeasyPrint's libraries at exactly the locked package versions;
# the build fails if the installed package set differs from the two locks' union.
RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    --mount=type=bind,from=bpbuild,source=wolfi-weasyprint.lock,target=/tmp/bp-build/wolfi-weasyprint.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock /tmp/bp-build/wolfi-weasyprint.lock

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

# fontconfig's cache, built here as root, so WeasyPrint finds the fonts on the
# read-only root without writing one (no service user has a home). fontconfig trusts a
# font directory's cache only while the directory's mtime, to the nanosecond, is the
# one it recorded, and an image layer keeps whole seconds only (measured 2026-11-16:
# otherwise every service process printed "Fontconfig error: No writable cache
# directories" and rescanned the fonts). So each font directory first gets its own
# whole second; then no font directory may keep a fraction, and fc-list, run as an
# unprivileged uid that can write no cache, must list Liberation Sans and print nothing
# on stderr.
RUN set -eu; python3 -I -c 'import os; [os.utime(d, ns=(os.stat(d).st_mtime_ns // 10**9 * 10**9,) * 2) for d, _, _ in os.walk("/usr/share/fonts")]'; \
    fc-cache -s -f >/dev/null; \
    python3 -I -c 'import os, sys; bad = [d for d, _, _ in os.walk("/usr/share/fonts") if os.stat(d).st_mtime_ns % 10**9]; sys.exit("font directories with a fractional mtime: %s" % bad if bad else 0)'; \
    python3 -I -c 'import os, subprocess, sys; os.setgroups([]); os.setgid(65534); os.setuid(65534); r = subprocess.run(["fc-list"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}); ok = r.returncode == 0 and not r.stderr and "Liberation Sans" in r.stdout; sys.exit(0 if ok else "fontconfig as an unprivileged user: exit %d, stderr %r" % (r.returncode, r.stderr[:300]))'

# event-router, a2a-gateway, runtime-security, authz-broker, metrics-engine, docs-portal,
# memory-dashboard,
# compliance and bphome (each its own venv, without pip; bphome's app with its fonts and
# the Terminal page's ghostty-web files and the fallback xterm.js files, and the licences of
# all), and the shared secret helper with its
# reader (secretfile.py, which the helper runs for every read; step A review 4) and its
# placeholder list (the one copy lives in the init image's rootfs).
COPY --from=builder /opt/bp/event-router /opt/bp/event-router
COPY --from=builder /opt/bp/a2a-gateway /opt/bp/a2a-gateway
COPY --from=builder /opt/bp/runtime-security /opt/bp/runtime-security
COPY --from=builder /opt/bp/authz-broker /opt/bp/authz-broker
COPY --from=builder /opt/bp/metrics-engine /opt/bp/metrics-engine
COPY --from=builder /opt/bp/docs-portal /opt/bp/docs-portal
COPY --from=builder /opt/bp/memory-dashboard /opt/bp/memory-dashboard
COPY --from=builder /opt/bp/compliance /opt/bp/compliance
COPY --from=builder /opt/bp/bphome /opt/bp/bphome
COPY --from=builder /fonts/licenses/ /usr/share/licenses/
COPY --from=bpinit opt/bp/lib/secret /opt/bp/lib/secret
COPY --from=bpinit opt/bp/lib/secretfile.py /opt/bp/lib/secretfile.py
COPY --from=bpinit opt/bp/etc/placeholders.txt /opt/bp/etc/placeholders.txt

# bpcd refuses to start without a PDF renderer and seals every document it issues. Here,
# in the stage it runs in, with the locked Pango and fonts and the font cache above: bpcd's
# own code renders a page (bpc.docs.pdf, with its deny-all fetcher, so nothing is fetched),
# and pyHanko seals it with a fresh seal (bpc.docs.seal) and validates the seal. HOME and
# the caches point at the throwaway directory, so nothing is left in the layer. (No
# continuation line starts with "from": build/measure.py would read it as FROM.)
RUN set -eu; d=$(mktemp -d); \
    HOME="$d" XDG_CACHE_HOME="$d" /opt/bp/compliance/venv/bin/python3 -I -c "import sys, pathlib; \
import bpc.docs.pdf as P, bpc.docs.seal as S; \
p = P.renderer_problem(); \
sys.exit('PDF renderer: ' + p) if p else None; \
pdf = P.render_pdf('<html><body><h1>bpcd</h1><p>Render check.</p></body></html>'); \
assert pdf.startswith(b'%PDF-'), 'no PDF'; \
k, c = pathlib.Path(sys.argv[1], 'seal-key'), pathlib.Path(sys.argv[1], 'seal.crt'); \
S.create_seal(k, c, org_name='build check'); \
s = P.validate_seal(P.seal_pdf(pdf, key_path=k, cert_path=c, reason='build check', signer_name='build check'), cert_path=c); \
assert s.ok, s; \
print('render check: WeasyPrint rendered', len(pdf), 'bytes; pyHanko seal', s.coverage)" "$d"; \
    rm -rf "$d"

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
# anywhere (the venvs are checked by the same names). tests/container/test_images.py
# checks that no s6 path is left in the image. setuptools is matched by its own names
# (the package, its dist-info, pkg_resources, _distutils_hack), not by prefix: cffi,
# which cryptography needs in runtime-security's, a2a-gateway's and authz-broker's venvs,
# ships its own module
# cffi/setuptools_ext.py, which is not setuptools.
RUN set -eu; \
    for f in /opt/bp/libexec/stack-gateway /opt/bp/libexec/stack-gateway-check \
             /opt/bp/libexec/run-bounded /opt/bp/bin/healthcheck \
             /opt/bp/libexec/egress-proxy /opt/bp/services/egress/data/check \
             /opt/bp/lib/secret /opt/bp/lib/secretfile.py \
             /opt/bp/event-router/venv/bin/python3 /opt/bp/a2a-gateway/venv/bin/python3 \
             /opt/bp/runtime-security/venv/bin/python3 \
             /opt/bp/authz-broker/venv/bin/python3 /opt/bp/libexec/authz-broker-serve \
             /opt/bp/libexec/authz-broker-admin \
             /opt/bp/metrics-engine/venv/bin/python3 /opt/bp/docs-portal/venv/bin/python3 \
             /opt/bp/memory-dashboard/venv/bin/python3 \
             /opt/bp/compliance/venv/bin/python3 /opt/bp/compliance/venv/bin/bpcd \
             /opt/bp/libexec/ollama-relay \
             /opt/bp/bphome/venv/bin/python3 /opt/bp/libexec/bphome-serve \
             /opt/bp/libexec/bp /opt/bp/libexec/bphome-admin; do \
      [ -x "$f" ] || { echo "missing or not executable: $f" >&2; exit 1; }; \
    done; \
    left=$(find / -xdev \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name setuptools \
      -o -name 'setuptools-*' -o -name pkg_resources -o -name _distutils_hack \
      -o -name '*.whl' \) -not -path '/proc/*' -not -path '/sys/*') \
      || { echo "the pip search failed" >&2; exit 1; }; \
    if [ -n "$left" ]; then echo "left behind: $left" >&2; exit 1; fi; \
    cd / && /opt/bp/bphome/venv/bin/python3 -I -B -c "import sys; \
sys.path.insert(0, '/opt/bp/bphome/app'); import argon2, cffi, segno, bphome.app, bphome.admin, bphome.setupform, bphome.status; \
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
# memory's dashboard signs a request in from the header this file names (W12, 2026-11-23;
# memory-dashboard-serve's TRUSTED_HEADER_FILE). The dashboard refuses to start unless the file
# and every directory of its path are root-owned and not writable by group or others, so the
# build sets the modes and fails on anything else: whoever could change the file could choose
# the header the dashboard believes.
RUN set -eu; f=/opt/bp/etc/memory-dashboard/trusted-header; \
    chmod 0755 /opt/bp/etc/memory-dashboard; chmod 0644 "$f"; \
    [ -f "$f" ] && [ ! -L "$f" ] || { echo "$f is not a regular file" >&2; exit 1; }; \
    [ "$(stat -c '%u:%g:%a:%h' "$f")" = "0:0:644:1" ] || { echo "$f is not root 0644 with one link" >&2; exit 1; }; \
    for d in / /opt /opt/bp /opt/bp/etc /opt/bp/etc/memory-dashboard; do \
      [ "$(stat -c '%u' "$d")" = 0 ] || { echo "$d is not root's" >&2; exit 1; }; \
      [ $(( 0$(stat -c '%a' "$d") & 022 )) -eq 0 ] || { echo "$d is open to writes by group or others" >&2; exit 1; }; \
    done; \
    [ "$(cat "$f")" = "X-Bp-User" ] || { echo "$f does not name X-Bp-User" >&2; exit 1; }
# The home app's data directory (Task 3.1; Milestone 3 spec 2.3), the mount point of the
# bphome-data volume: its uid alone, 0700, the row in the init image's volume-owners. init
# mounts the volume first and gives it this owner; the mount point carries it too, so the
# app never finds a root-owned /data/bphome whichever container meets an empty volume.
RUN mkdir -p /data/bphome && chown 7108:7108 /data/bphome && chmod 0700 /data/bphome
# The mount point of the approval-decisions volume (Task 5.2), the same way: the home
# app's uid, 0750, its row in volume-owners.
RUN mkdir -p /data/approvals/decisions && chown 7108:7108 /data/approvals/decisions \
 && chmod 0750 /data/approvals/decisions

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

# The image's default user is the first service's; compose gives every container its own
# (user:, from the same table). The gateway is the entrypoint and needs BP_SERVICE.
ENV PYTHONDONTWRITEBYTECODE=1
USER 7100:7100
ENTRYPOINT ["/opt/bp/libexec/stack-gateway"]
CMD []
