# bulletproofsoftware-init: the one-shot first-start container.
#
# Build: docker compose build init (compose passes the repo's build/ folder as
# the named context "bpbuild"). By hand:
#   docker buildx build --build-context bpbuild=build images/init
#
# Base: the stack's one Python base, Debian python:3.14-slim, pinned by
# version and digest (docs/base-images.md records why Wolfi was not accepted).
# init itself needs only POSIX sh and coreutils; sharing the base keeps one
# patch cycle for every role image.
FROM docker.io/library/python:3.14.9-slim-trixie@sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8

# The architecture guard runs first: the build stops on anything but amd64 or
# arm64, before any later step can fetch a binary for the wrong platform.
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

# init's own user; the secret groups (7001-7004) come from compose group_add.
RUN groupadd --system --gid 7000 bpinit \
 && useradd --system --uid 7000 --gid 7000 --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin bpinit

COPY rootfs/ /

# Pre-create every volume's mount point with the owner and mode in
# volume-owners: init is the first container to mount each empty volume, so
# Docker copies this ownership into it. The build fails if the table and
# volume-mounts disagree, or if a row is malformed.
RUN set -eu; \
    owners=/opt/bp/etc/volume-owners; mounts=/opt/bp/etc/volume-mounts; made=; \
    while read -r vol uid gid mode extra; do \
      case $vol in ''|'#'*) continue ;; esac; \
      for field in "${uid:-}" "${gid:-}" "${mode:-}"; do \
        case $field in ''|*[!0-9]*) echo "volume-owners: malformed row for $vol" >&2; exit 1 ;; esac; \
      done; \
      if [ -n "${extra:-}" ]; then echo "volume-owners: extra field in row for $vol" >&2; exit 1; fi; \
      if [ "$vol" = secrets ]; then dir=/secrets; else dir=/mnt/volumes/$vol; fi; \
      mkdir -p "$dir"; chown "$uid:$gid" "$dir"; chmod "$mode" "$dir"; \
      made="$made $dir"; \
    done < "$owners"; \
    want=$(grep -v '^[[:space:]]*#' "$mounts" | grep -v '^[[:space:]]*$' | sort | tr '\n' ' '); \
    have=$(printf '%s\n' $made | grep . | sort | tr '\n' ' '); \
    if [ "$want" != "$have" ]; then \
      echo "volume-owners creates [$have] but volume-mounts lists [$want]" >&2; exit 1; \
    fi

USER 7000:7000
ENTRYPOINT ["/opt/bp/bin/init"]
CMD []
