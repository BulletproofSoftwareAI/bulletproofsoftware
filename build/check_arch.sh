#!/bin/sh
# check_arch.sh: refuse to build for any architecture the stack does not ship.
#
# Run as the first RUN of every Dockerfile stage that downloads binaries:
#   ARG TARGETARCH
#   RUN /build/check_arch.sh
# Docker exposes the ARG to RUN as the TARGETARCH environment variable.
#
# Exit codes: 0 for amd64 or arm64; 1 otherwise, printing
# "unsupported TARGETARCH <value>" on stderr. Empty or unset is unsupported, so
# a build never silently falls back to amd64.
LC_ALL=C
export LC_ALL

case ${TARGETARCH-} in
  amd64 | arm64)
    exit 0
    ;;
  '')
    printf 'unsupported TARGETARCH <empty>\n' >&2
    exit 1
    ;;
  *)
    printf 'unsupported TARGETARCH %s\n' "$TARGETARCH" >&2
    exit 1
    ;;
esac
