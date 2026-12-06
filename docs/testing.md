# Testing

Iceberg separates cheap, deterministic checks from tests that need hardware
virtualization and a registry. Results are recorded with the date and the exact
command so they can be reproduced.

## Static validation

```sh
python3 tests/validate.py
```

Checks:

- no stale placeholder tokens (the user-name marker, `TODO`, `FIXME`, example domains),
- every `COPY` source in the `Containerfile` exists,
- all YAML files parse,
- installer image references and TUI edition ids agree,
- os-release declares `ID=iceberg` and `ID_LIKE="fedora"` without Fedora branding,
- shell scripts pass `bash -n` / `sh -n`,
- Python files compile,
- branding assets exist and every desktop points at the wallpaper,
- desktop package lists do not install another desktop's comps group,
- the Flathub remote descriptor is complete,
- no references to the obsolete graphical installer remain,
- the live image is console-first and installs the TUI service on tty1,
- the ISO build uses the signed shim/GRUB chain and verifies PE signatures.

## Installer unit tests

```sh
python3 -m unittest discover -s tests -v
```

Covers desktop normalization, hostname/username/locale/timezone validation,
Btrfs subvolume parsing, fstab generation (including the deliberate absence of a
`/` entry), the generated `bootc install` arguments, disk partitioning and LUKS
command sequences, TUI disk parsing, summary generation and passphrase rules.
These tests do not require root, podman or a network.

## Image builds and lint

```sh
just build
just lint
```

Each variant must pass `bootc container lint`. The live image is linted too,
even though it is not installable, because it must still be a valid bootc
container.

## Live ISO

```sh
just iso
```

`scripts/build-live-iso.sh` is rootless. It exports the live image, creates a
squashfs, extracts the Microsoft-signed shim and Fedora-signed GRUB from the
image, verifies that they (and the kernel) carry Authenticode signatures, builds
the El Torito EFI image, and writes a hybrid UEFI ISO with xorriso. It verifies
the ISO volume label and the EFI boot image contents before reporting success.

## QEMU tests

The QEMU harness needs `/dev/kvm`, OVMF firmware and the live ISO.

```sh
# Interactive smoke test of the live session
tests/qemu/run-live.sh

# Automated install + boot verification for one desktop
DESKTOP=lxqt REGISTRY=localhost:5000 tests/qemu/install-test.sh

# Real switch/update and rollback across two image builds
DESKTOP=lxqt tests/qemu/update-test.sh
```

`install-test.sh` boots the live ISO **through real UEFI firmware** and runs the
non-interactive installer against a scratch virtio disk. It then boots the
installed disk and logs in over the serial console. The test configuration is
passed on a small FAT volume labelled `ICBAUTOTEST` rather than on the
kernel command line, because a firmware boot has no custom `-append` line. A
third virtio disk is attached for the live session's container storage, so the
multi-gigabyte image pull does not have to fit in the RAM-backed live overlay.
The installer also binds a directory on the freshly formatted target over the
live `/var/tmp` while bootc imports the image, because containers/image stages
large blobs there regardless of `TMPDIR` and bootc mirrors the host's
`/var/tmp` into its install namespace. Without that bind, importing a desktop
image exhausts the live RAM overlay even when the target has free space.
It verifies:

- the installer reports `OK: installation finished`,
- the installed system reaches a login prompt,
- `iceberg-status` runs,
- the test user is in the `wheel` group and can use `sudo` with the account
  password,
- the firmware boot entry is named `Iceberg Linux` and no `Fedora` entry
  remains.

The harness copies the pristine OVMF variables file before every install so a
boot entry left by an earlier run cannot make the boot-label check pass or fail
for the wrong reason. `efibootmgr` cannot relabel an existing entry (`-L` is
only applied with `-c` or `-B`), so the installer creates the Iceberg entry
first and deletes the Fedora one only after the new entry is visible.

`update-test.sh` additionally builds two image revisions, pushes them to a local
registry, installs the first, switches to the second with `bootc switch`,
reboots, checks the build id, rolls back, reboots again, and checks that the
original build is active.

The update test requires a local registry reachable from the guest at
`10.0.2.2:5000`. It is not run automatically on hosts without KVM.

## CI

| Workflow | What it runs | Runner |
| --- | --- | --- |
| `validate.yml` | static validation, unit tests, syntax checks | GitHub-hosted |
| `build.yml` | builds and lints all four variants, pushes to GHCR | GitHub-hosted |
| `iso.yml` | builds and lints the live image, builds the ISO, uploads it | GitHub-hosted |
| `qemu.yml` | install/boot for every desktop, update/rollback | self-hosted `kvm` |

`qemu.yml` is restricted to a self-hosted runner because GitHub-hosted runners
do not reliably expose `/dev/kvm`. A green hosted run does not prove that the
installed system boots; only the QEMU jobs do.

## Result log

Replace the entries below when running the suite. Do not record a check as
passing unless the command actually completed successfully.

| Date | Check | Command | Result |
| --- | --- | --- | --- |
| 2026-12-06 | Static validation | `python3 tests/validate.py` | pass (15 checks) |
| 2026-12-06 | Installer unit tests | `python3 -m unittest discover -s tests -v` | pass (56 tests) |
| 2026-12-06 | Shell/Python syntax | `bash -n`, `py_compile` | pass |
| 2026-12-06 | Live ISO build | `just iso` | pass (1.6 G, label `ICEBERG-LIVE`, sha256 `6251c43c1e9ddad6bb814e3260a45bffbd34508ffda2fa24f4a15a6e7aecbe35`) |
| 2026-12-06 | QEMU LXQt install + boot (build 18) | `DESKTOP=lxqt REGISTRY=localhost:5000 tests/qemu/install-test.sh` | pass (`ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`, `ICEBERG-WALLPAPER-OK`) |
| 2026-12-06 | QEMU GNOME install + boot (build 18) | `DESKTOP=gnome REGISTRY=localhost:5000 tests/qemu/install-test.sh` | pass (`ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`, `ICEBERG-WALLPAPER-OK`) |
| 2026-12-06 | QEMU console install + boot (build 18) | `DESKTOP=console REGISTRY=localhost:5000 tests/qemu/install-test.sh` | pass (`ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`) |
| 2026-12-06 | QEMU KDE install + boot (build 18) | `DESKTOP=kde REGISTRY=localhost:5000 tests/qemu/install-test.sh` | install pass; boot assertions pass in a boot-only rerun after the harness shutdown timeout was raised (`ICEBERG-WALLPAPER-OK` and the same markers) |
| 2026-12-06 | QEMU LUKS2 install + boot (build 18) | `REGISTRY=localhost:5000 tests/qemu/luks-test.sh` | pass (`LUKS2 enabled`; one passphrase prompt; `ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`) |
| 2026-12-06 | QEMU Secure Boot install + boot (build 18) | `REGISTRY=localhost:5000 tests/qemu/secureboot-test.sh` | pass (`ICEBERG-SECUREBOOT-ON`, `ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`) |
| 2026-12-06 | QEMU TUI auto-start (build 18) | `tests/qemu/tui-test.sh` | pass (`ICEBERG-TUI-CHECK: OK: TUI installer started on tty1`) |
| 2026-12-06 | Anonymous GHCR pulls | `skopeo inspect --no-creds docker://ghcr.io/iceberg-linux/<image>:45` | pass for `iceberg`, `iceberg-kde`, `iceberg-lxqt` and `iceberg-console` (revision `318dc91ae55b`) |
| 2026-12-06 | QEMU update + rollback | `DESKTOP=lxqt tests/qemu/update-test.sh` | not run in this release cycle |

The QEMU rows above all used the build-18 ISO
(`6251c43c1e9ddad6bb814e3260a45bffbd34508ffda2fa24f4a15a6e7aecbe35`). Earlier
build-15 results were superseded by this run.

## Known test gaps

- Physical hardware, NVIDIA proprietary drivers, Wi-Fi firmware and printers are
  not covered by automated tests.
- The update test stages real deployments and reboots, but it uses a local
  plain-HTTP registry; registry authentication and rate limiting are not
  exercised.
- The interactive TUI is smoke-tested under QEMU and via its pure-logic unit
  tests; every dialog permutation is not scripted.
- Secure Boot is validated with OVMF, not with physical firmware. Vendor key
  databases and MOK enrollment are not exercised.
