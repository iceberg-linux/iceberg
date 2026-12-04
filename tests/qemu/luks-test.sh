#!/usr/bin/env bash
# LUKS2 encrypted installation and boot test.
#
# Installs a console Iceberg system with an encrypted root, boots it, enters the
# passphrase at the dracut prompt, logs in and checks the deployment.
#
# Environment: IMAGE / REGISTRY as for install-test.sh.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
export SECURE_BOOT="${SECURE_BOOT:-0}"
export ENCRYPT=1
export DESKTOP="${DESKTOP:-console}"
export LUKS_PASSPHRASE="${LUKS_PASSPHRASE:-iceberg-test-passphrase}"

exec "$here/install-test.sh"
