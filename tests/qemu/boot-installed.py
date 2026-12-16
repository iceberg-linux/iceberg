#!/usr/bin/env python3
"""Boot an installed Iceberg disk and verify that it reaches a login prompt.

Used by tests/qemu/install-test.sh.  The QEMU NVRAM file must be the same one
used for the installation, because bootc writes the UEFI boot entry there.
"""

from __future__ import annotations

import argparse
import os
import shlex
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
    parser.add_argument("--password", default="Iceberg-7f3Kx9")
    parser.add_argument("--log", required=True)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--passphrase", default="", help="LUKS passphrase to enter at boot")
    parser.add_argument("--secure-boot", action="store_true", help="assert Secure Boot is enabled")
    parser.add_argument("--desktop", default="", help="desktop whose wallpaper configuration to verify")
    args = parser.parse_args()

    accel = "kvm" if os.access("/dev/kvm", os.W_OK) else "tcg"
    machine = f"q35,accel={accel}"
    if args.secure_boot:
        # The secboot firmware enforces Secure Boot only with SMM and a
        # protected pflash device (matching tests/qemu/lib.sh).
        machine += ",smm=on"
    cmd = [
        "qemu-system-x86_64",
        "-machine", machine,
        "-cpu", "max",
        "-m", args.memory,
        "-smp", args.cpus,
    ]
    if args.secure_boot:
        cmd += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
    cmd += [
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
    child = pexpect.spawn(
        cmd[0], cmd[1:], timeout=args.timeout, encoding="utf-8",
        codec_errors="replace",
    )
    child.logfile = log
    prompt = r"[\$#] "

    def login(seen: bool = False) -> None:
        if not seen:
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
        # Run the whole command under root; shell control operators (`if`,
        # `&&`) must not be parsed by the outer test shell before sudo.
        child.sendline(f"sudo -S -k bash -c {shlex.quote(command)}")
        expected = marker or prompt
        index = child.expect([r"[Pp]assword.*:", expected], timeout=timeout)
        if index == 0:
            child.sendline(args.password)
            child.expect(expected, timeout=timeout)
        if marker:
            child.expect(prompt, timeout=timeout)

    try:
        seen_login = False
        if args.passphrase:
            # dracut asks before the root filesystem is mounted.  Some builds
            # print "Please enter passphrase for disk ..." and some just
            # "Enter passphrase for /dev/...".
            index = child.expect(
                [r"[Pp]assphrase.*:", r"login:"], timeout=args.timeout
            )
            if index == 0:
                child.sendline(args.passphrase)
                child.expect(r"login:", timeout=args.timeout)
                seen_login = True
            else:
                seen_login = True
        login(seen=seen_login)
        child.sendline("systemctl is-system-running --wait || true")
        child.expect(prompt, timeout=120)

        if args.secure_boot:
            sudo(
                "test \"$(od -An -t u1 "
                "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c "
                "| awk '{print $NF}')\" = 1 && echo ICEBERG-SECUREBOOT-ON",
                "ICEBERG-SECUREBOOT-ON",
            )

        sudo(
            "iceberg-status >/dev/null && echo ICEBERG-STATUS-OK",
            "ICEBERG-STATUS-OK",
        )
        sudo(
            "for u in bootc-fetch-apply-updates.timer "
            "bootc-fetch-apply-updates.service "
            "rpm-ostree-countme.timer rpm-ostree-countme.service; do "
            'state=$(systemctl is-enabled "$u" 2>/dev/null || true); '
            '[ "$state" = masked ] || { echo "$u is $state"; exit 1; }; '
            "done; "
            "systemctl is-active --quiet bootc-fetch-apply-updates.timer && exit 1; "
            "systemctl is-active --quiet rpm-ostree-countme.timer && exit 1; "
            "systemctl is-active --quiet irqbalance && exit 1; "
            "test -d /usr/local/sbin && "
            "test -f /etc/udev/rules.d/80-pktsetup.rules && "
            "test ! -e /etc/udev/rules.d/60-pktcdvd.rules && "
            # The sudo audit record echoes this command line, so exclude it
            # before matching or the pattern would match itself.
            "! journalctl -b --no-pager 2>/dev/null | grep -v 'sudo\\[' | "
            "grep -q 'pktsetup .*failed' && "
            'test -z "$(systemctl list-units --state=failed --no-legend)" && '
            "echo ICEBERG-SERVICES-OK",
            "ICEBERG-SERVICES-OK",
        )
        sudo(
            "id -nG test | grep -qw wheel && echo ICEBERG-WHEEL-OK",
            "ICEBERG-WHEEL-OK",
        )
        sudo("true && echo ICEBERG-SUDO-OK", "ICEBERG-SUDO-OK")
        sudo(
            "if efibootmgr | grep -Eq '^Boot[0-9A-Fa-f]{4}\\*? Fedora'; "
            "then echo ICEBERG-BOOT-LABEL-FEDORA; "
            "elif ! efibootmgr | grep -q 'Iceberg Linux'; "
            "then echo ICEBERG-BOOT-LABEL-MISSING; "
            "else echo ICEBERG-BOOT-LABEL-OK; fi",
            "ICEBERG-BOOT-LABEL-OK",
        )

        if args.desktop:
            checks = {
                "gnome": (
                    "grep -rqs \"picture-uri='file:///usr/share/backgrounds/"
                    "iceberg/iceberg.png'\" /etc/dconf/db/local.d/"
                ),
                "kde": (
                    "grep -qs 'iceberg.png' "
                    "/usr/share/plasma/look-and-feel/*/contents/defaults "
                    "/usr/libexec/iceberg/iceberg-wallpaper-kde"
                ),
                "lxqt": (
                    "grep -qs 'Wallpaper=file:///usr/share/backgrounds/iceberg/"
                    "iceberg.png' /etc/xdg/pcmanfm-qt/lxqt/settings.conf"
                ),
            }
            desktop_check = checks.get(args.desktop)
            if desktop_check:
                sudo(
                    "test -f /usr/share/backgrounds/iceberg/iceberg.png && "
                    f"{desktop_check} && echo ICEBERG-WALLPAPER-OK",
                    "ICEBERG-WALLPAPER-OK",
                )

        child.sendline("sudo -S -k systemctl poweroff")
        # A full desktop system can take several minutes to stop services,
        # unmount the (possibly encrypted) root and freeze the filesystem
        # before QEMU exits.  Do not fail a green boot test on shutdown.
        index = child.expect([r"[Pp]assword.*:", pexpect.EOF], timeout=args.timeout)
        if index == 0:
            child.sendline(args.password)
        child.expect(pexpect.EOF, timeout=max(args.timeout, 600))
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
