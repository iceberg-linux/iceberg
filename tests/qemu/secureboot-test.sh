#!/usr/bin/env bash
# Secure Boot installation and boot test.
#
# Uses OVMF's Secure Boot firmware for both the live ISO and the installed
# system, then asserts that /sys/firmware/efi/efivars reports SecureBoot=1.
#
# Environment: IMAGE / REGISTRY as for install-test.sh.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
export SECURE_BOOT=1
export DESKTOP="${DESKTOP:-console}"

exec "$here/install-test.sh"
