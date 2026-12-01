#!/usr/bin/env python3
"""Boot an installed Iceberg disk and verify that it reaches a login prompt.

Used by tests/qemu/install-test.sh.  The QEMU NVRAM file must be the same one
used for the installation, because bootc writes the UEFI boot entry there.
"""

from __future__ import annotations

import argparse
import os
import sys

import pexpect


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--disk", required=True)
    parser.add_argument("--vars", required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--memory", default="4096")
    parser.add_argument("--cpus", default="2")
    parser.add_argument("--user", default="test")
    parser.add_argument("--password", default="test")
    parser.add_argument("--log", required=True)
    parser.add_argument("--timeout", type=int, default=300)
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
        "-no-reboot",
        "-serial", "stdio",
    ]

    log = open(args.log, "w", encoding="utf-8", errors="replace")
    child = pexpect.spawn(cmd[0], cmd[1:], timeout=args.timeout, encoding="utf-8")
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

    def sudo(command: str, marker: str | None = None, timeout: int = 300) -> None:
        child.sendline(f"sudo -S -k {command}")
        expected = marker or prompt
        index = child.expect([r"[Pp]assword.*:", expected], timeout=timeout)
        if index == 0:
            child.sendline(args.password)
            child.expect(expected, timeout=timeout)
        if marker:
            child.expect(prompt, timeout=timeout)

    try:
        login()
        child.sendline("systemctl is-system-running --wait || true")
        child.expect(prompt, timeout=120)

        sudo(
            "iceberg-status >/dev/null 2>&1 && echo ICEBERG-STATUS-OK",
            "ICEBERG-STATUS-OK",
        )
        sudo("true && echo ICEBERG-SUDO-OK", "ICEBERG-SUDO-OK")

        child.sendline("sudo -S -k systemctl poweroff")
        index = child.expect([r"[Pp]assword.*:", pexpect.EOF], timeout=120)
        if index == 0:
            child.sendline(args.password)
        child.expect(pexpect.EOF, timeout=120)
        print("boot verification passed")
        return 0
    except (pexpect.TIMEOUT, pexpect.EOF) as exc:
        print(f"boot verification failed: {exc}", file=sys.stderr)
        return 1
    finally:
        log.close()
        if child.isalive():
            child.close(force=True)


if __name__ == "__main__":
    raise SystemExit(main())
