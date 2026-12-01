#!/usr/bin/env bash
# Convenience wrapper used by `just test` and CI.  Kept separate from
# validate.py so the Python entry point can be called directly.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 tests/validate.py
python3 -m unittest discover -s tests -v
