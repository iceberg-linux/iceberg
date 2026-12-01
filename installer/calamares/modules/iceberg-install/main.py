#!/usr/bin/env python3
"""Calamares job: install an Iceberg bootc image onto the mounted target.

The real work lives in ``iceberg_install.py`` next to this file so the same
code can be exercised by unit tests and by the non-interactive
``iceberg-install`` command.
"""

import os
import sys

import libcalamares

# Calamares loads this file by path; make the sibling module importable.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from iceberg_install import InstallConfig, InstallError, install  # noqa: E402


def pretty_name():
    return "Installing Iceberg"


def run():
    gs = libcalamares.globalstorage
    configuration = libcalamares.job.configuration or {}

    try:
        config = InstallConfig.from_calamares(gs, configuration)
        install(config, progress=libcalamares.job.setprogress)
    except InstallError as error:
        libcalamares.utils.error(str(error))
        return ("Iceberg installation failed", str(error))
    except Exception as error:  # noqa: BLE001 - never leave Calamares without a message
        libcalamares.utils.error(f"Unexpected installer error: {error}")
        return (
            "Iceberg installation failed",
            "An unexpected error occurred. See the installer log for details:\n"
            f"{error}",
        )
    return None
