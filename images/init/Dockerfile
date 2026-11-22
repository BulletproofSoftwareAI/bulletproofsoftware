# bulletproofsoftware-init: the one-shot first-start container.
#
# Build: docker compose --env-file dev.env build init (compose passes the repo's build/ folder as
# the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/init
#
# Base: the stack's one base, Wolfi (cgr.dev/chainguard/wolfi-base), pinned by
# digest, with the one Python runtime installed from build/wolfi-python.lock
# (docs/base-images.md: the accept test and every package's cooldown rule).
# init itself needs only POSIX sh and the BusyBox tools; sharing the base and
# the Python runtime keeps one patch cycle for every role image. The store steps
# (`init stores`, the firststart service; Task 2.1) run in Python here: the
# Qdrant step with the standard library, the Postgres step with pg8000 from the
# stores-builder stage's venv.

# --- stores-builder: the store steps' pg8000 venv; pip lives only here ----------
# It runs on the target platform, from the same base digest. The venv holds
# exactly images/init/requirements.txt: pg8000 and its closure, each wheel
# checked against its SHA-256, no dependency pip would pick by itself; then pip
# check, then pip itself is removed, and the venv must import pg8000.
FROM cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6 AS stores-builder

ARG TARGETARCH
RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \
    sh /tmp/bp-build/check_arch.sh

RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,target=/tmp/bp-build/install_wolfi_python.sh \
    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,target=/tmp/bp-build/wolfi-python.lock \
    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock

RUN --mount=type=bind,source=requirements.txt,target=/tmp/bp-init/requirements.txt \
    set -eu; \
    python3 -I -m venv /opt/bp/venv; \
    py=/opt/bp/venv/bin/python3; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 "$py" -I -m pip install --no-cache-dir \
      --require-hashes --only-binary=:all: --no-deps -r /tmp/bp-init/requirements.txt; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$py" -I -m pip check; \
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$py" -I -m pip uninstall --yes pip; \
    left=$(find /opt/bp/venv \( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' \
      -o -name 'setuptools*' -o -name '*.whl' \) -print); \
    [ -z "$left" ] || { echo "pip is still in the venv: $left" >&2; exit 1; }; \
    "$py" -I -m compileall -q /opt/bp/venv/lib >/dev/null; \
    cd / && "$py" -I -c "import pg8000, pg8000.native, scramp; \
print('stores-builder: pg8000', pg8000.__version__)"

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

# init's own user; the secret groups (7001-7007, secret-groups) come from compose group_add.
RUN addgroup -S -g 7000 bpinit \
 && adduser -S -D -H -u 7000 -G bpinit -h /nonexistent -s /sbin/nologin bpinit

COPY rootfs/ /

# The store steps' venv (pg8000 and its closure, no pip), from stores-builder;
# lib/pg-health-role runs with its interpreter.
COPY --from=stores-builder /opt/bp/venv /opt/bp/venv

# Pre-create every volume's mount point with the owner and mode in
# volume-owners: init is the first container to mount each empty volume, so
# Docker copies this ownership into it. The build fails if the table and
# volume-mounts disagree, or if a row is malformed. The backups volume (Task 8.2) is
# the exception: init does not mount it (it would read every archive), so its mount
# point is the tools' /backups, which an empty volume takes its owner from in the same
# way, and it is not in volume-mounts, init's list.
RUN set -eu; \
    owners=/opt/bp/etc/volume-owners; mounts=/opt/bp/etc/volume-mounts; made=; \
    while read -r vol uid gid mode extra; do \
      case $vol in ''|'#'*) continue ;; esac; \
      for field in "${uid:-}" "${gid:-}" "${mode:-}"; do \
        case $field in ''|*[!0-9]*) echo "volume-owners: malformed row for $vol" >&2; exit 1 ;; esac; \
      done; \
      if [ -n "${extra:-}" ]; then echo "volume-owners: extra field in row for $vol" >&2; exit 1; fi; \
      if [ "$vol" = secrets ]; then dir=/secrets; elif [ "$vol" = backups ]; then dir=/backups; \
      else dir=/mnt/volumes/$vol; fi; \
      mkdir -p "$dir"; chown "$uid:$gid" "$dir"; chmod "$mode" "$dir"; \
      if [ "$vol" != backups ]; then made="$made $dir"; fi; \
    done < "$owners"; \
    want=$(grep -v '^[[:space:]]*#' "$mounts" | grep -v '^[[:space:]]*$' | sort | tr '\n' ' '); \
    have=$(printf '%s\n' $made | grep . | sort | tr '\n' ' '); \
    if [ "$want" != "$have" ]; then \
      echo "volume-owners creates [$have] but volume-mounts lists [$want]" >&2; exit 1; \
    fi

# firststart mounts the state volume at /state (Task 2.1). A mount point the image
# lacks is root 0755, and an empty volume takes its owner from the mount point of
# the first container that mounts it, so /state gets volume-owners' row too
# (measured 2026-11-15).
RUN mkdir -p /state && chown 7000:7000 /state && chmod 0700 /state

# The home app's container mounts the state volume's marker directory by subpath and,
# since Task 3.1, starts before firststart has made it. Docker refuses a subpath that
# does not exist, so the directory is made here, at init's own mount point of the
# volume, with the owner and mode the runner gives it (7000:7000, 0755): when init,
# the first container of every start, mounts the empty volume (read-only), Docker
# copies the mount point's content into it (verified 2026-11-17, docs/base-images.md
# "The gate"). A volume that already has content is left as it is.
RUN mkdir /mnt/volumes/state/firststart && chown 7000:7000 /mnt/volumes/state/firststart \
 && chmod 0755 /mnt/volumes/state/firststart

# The terminal (workspace) mounts bphome-data's judge directory by subpath, read-only, for the
# user's choice of validation-gate's judge model, which the home app writes there (Marc's ruling,
# 2026-11-20; home/bphome/setupform.py). Docker refuses a subpath that does not exist and the
# terminal does not wait for the home app, so the directory is made here, as the state marker
# directory above is: the home app's owner, 0750, so bp reads it through group 7108 and cannot
# write it. Docker copies it into the empty volume at its first mount by a container of this
# image at this path (pre-init or init at a start; judge-dir, which waits for init, never
# first; restore-bphome in a restore, which accepts exactly this empty folder as fresh:
# lib/bpbackup/restore.py PREMADE); a volume that already has content is left as it is, so on
# a volume made before it existed judge-dir (compose.yaml, /opt/bp/bin/judge-dir; Marc's
# ruling (6), 2026-11-20) makes it as the volume's owner.
RUN mkdir /mnt/volumes/bphome-data/judge && chown 7108:7108 /mnt/volumes/bphome-data/judge \
 && chmod 0750 /mnt/volumes/bphome-data/judge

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

USER 7000:7000
ENTRYPOINT ["/opt/bp/bin/init"]
CMD []
