#!/usr/bin/env python3
"""Verify a real bootc switch (update) and rollback across reboots.

The test logs into the installed system, stages a switch to a second image,
reboots, confirms the new build is active, then stages a rollback, reboots and
confirms the original build is active again.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

import pexpect


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--disk", required=True)
    parser.add_argument("--vars", required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--user", default="test")
    parser.add_argument("--password", default="Iceberg-7f3Kx9")
    parser.add_argument("--switch-to", required=True)
    parser.add_argument("--registry", default="10.0.2.2:5000")
    parser.add_argument("--log", required=True)
    parser.add_argument("--memory", default="4096")
    parser.add_argument("--cpus", default="2")
    args = parser.parse_args()

    accel = "kvm" if os.access("/dev/kvm", os.W_OK) else "tcg"
    cmd = [
        "qemu-system-x86_64",
        "-machine", f"q35,accel={accel}",
        "-cpu", "max",
        "-m", args.memory,
        "-smp", args.cpus,
        "-drive", f"if=pflash,format=raw,readonly=on,file={args.code}",
        "-drive", f"if=pflash,format=raw,file={args.vars}",
        "-drive", f"file={args.disk},if=virtio,format=qcow2",
        "-netdev", "user,id=net0",
        "-device", "virtio-net-pci,netdev=net0",
        "-display", "none",
        "-monitor", "none",
        "-serial", "stdio",
    ]

    log = open(args.log, "w", encoding="utf-8", errors="replace")
    child = pexpect.spawn(cmd[0], cmd[1:], timeout=600, encoding="utf-8")
    child.logfile = log

    prompt = r"[\$#] "

    def login() -> None:
        child.expect(r"login:")
        child.sendline(args.user)
        child.expect(r"Password:")
        child.sendline(args.password)
        child.expect(prompt)
        # Suppress terminal echo so command text cannot satisfy an expect()
        # for a marker that the command itself prints.
        child.sendline("stty -echo")
        child.expect(prompt)

    def run(command: str, marker: str, timeout: int = 300) -> None:
        child.sendline(command)
        index = child.expect([r"[Pp]assword.*:", marker], timeout=timeout)
        if index == 0:
            child.sendline(args.password)
            child.expect(marker, timeout=timeout)
        child.expect(prompt, timeout=timeout)

    def reboot() -> None:
        child.sendline("sudo -S -k systemctl reboot")
        child.expect(r"[Pp]assword.*:", timeout=120)
        child.sendline(args.password)
        login()

    def poweroff() -> None:
        child.sendline("sudo -S -k systemctl poweroff")
        # Stopping services and unmounting the root can take minutes.
        index = child.expect([r"[Pp]assword.*:", pexpect.EOF], timeout=600)
        if index == 0:
            child.sendline(args.password)
        child.expect(pexpect.EOF, timeout=600)

    def build_id() -> str:
        # An interactive shell may alias grep to --color=auto, which inserts
        # escape sequences between the key and "=" and defeats the match.
        child.sendline("command grep ICEBERG_BUILD_ID /etc/iceberg-release")
        child.expect(r"ICEBERG_BUILD_ID=\"([^\"]+)\"")
        value = child.match.group(1)
        child.expect(prompt)
        return value

    try:
        login()
        before = build_id()
        print(f"installed build: {before}")

        # Allow the plain-HTTP test registry on the installed system.
        command = (
            "sudo mkdir -p /etc/containers/registries.conf.d && "
            "printf '[[registry]]\\nlocation = \"{}\"\\ninsecure = true\\n' "
            "| sudo tee /etc/containers/registries.conf.d/999-test.conf >/dev/null && "
            "echo REGISTRY-OK"
        ).format(args.registry)
        run(command, "REGISTRY-OK")

        print(f"switching to {args.switch_to}")
        run(
            f"sudo bootc switch --transport registry {args.switch_to} && echo SWITCH-OK",
            "SWITCH-OK",
            timeout=900,
        )
        reboot()
        after = build_id()
        print(f"after switch: {after}")
        if after == before:
            raise RuntimeError("build id did not change after bootc switch")
        run("sudo bootc rollback && echo ROLLBACK-OK", "ROLLBACK-OK", timeout=600)
        reboot()
        rolled_back = build_id()
        print(f"after rollback: {rolled_back}")
        if rolled_back != before:
            raise RuntimeError(
                f"rollback did not restore {before} (got {rolled_back})"
            )
        poweroff()
        print("update and rollback verification passed")
        return 0
    except (pexpect.TIMEOUT, pexpect.EOF, RuntimeError) as exc:
        print(f"update test failed: {exc}", file=sys.stderr)
        return 1
    finally:
        log.close()
        if child.isalive():
            child.close(force=True)


if __name__ == "__main__":
    raise SystemExit(main())
