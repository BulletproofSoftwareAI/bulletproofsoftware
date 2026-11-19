# bulletproofsoftware-workspace: the workspace container (Task 1.8).
#
# Build: docker compose --env-file dev.env build workspace (compose passes the repo's
# build/ folder as the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/workspace
#
# In this build it runs one process, bp-project-state, the project-state exporter
# (plan Revision 6, calls 2, 15, 16 and 19): it reads /work (the "work" volume,
# mounted read-only) as its own user, uid 7300, and serves a small summary of the
# newest conductor run to -front only. Milestone 4 fills this container with Claude
# Code, the plugins and the terminal (docs/design.md, docs/dashboard.md).
#
# Base and Python: the same steps as images/init (one Wolfi base digest and one
# Python runtime for every role image; docs/base-images.md). The exporter and its
# health check use the standard library only.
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

# The exporter's own user. Its secret group (7006, project-state) comes from compose
# group_add; /work is read through the volume's group (volume-owners: work 7400 7300).
RUN addgroup -S -g 7300 bpstate \
 && adduser -S -D -H -u 7300 -G bpstate -h /nonexistent -s /sbin/nologin bpstate

COPY rootfs/ /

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

USER 7300:7300
ENTRYPOINT ["/opt/bp/libexec/bp-project-state"]
CMD []
