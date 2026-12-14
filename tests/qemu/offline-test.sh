#!/usr/bin/env bash
# Install from an offline ISO with networking disabled, then boot the result.
#
# The ISO must contain the console image (just iso-offline-console).  This
# proves that neither the installer nor bootc reached a registry.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
export ISO="${ISO:-$here/../../output/iceberg-1.0-console-offline.iso}"
export DESKTOP=console
export IMAGE="${IMAGE:-ghcr.io/iceberg-linux/iceberg-console:45}"
export STAGING=0
export NET=none
# A stale REGISTRY from the caller must not start a registry or repoint IMAGE.
unset REGISTRY

exec "$here/install-test.sh" "$@"
