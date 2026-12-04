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
It verifies:

- the installer reports `OK: installation finished`,
- the installed system reaches a login prompt,
- `iceberg-status` runs,
- the test user is in the `wheel` group and can use `sudo` with the account
  password.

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
| 2026-11-30 | Static validation | `python3 tests/validate.py` | pass (10 checks) |
| 2026-11-30 | Installer unit tests | `python3 -m unittest discover -s tests -v` | pass (24 tests) |
| 2026-11-30 | Shell/Python syntax | `bash -n`, `py_compile` | pass |
| 2026-11-30 | Image build (`console`) | `podman build --target console ...` | see build log |
| 2026-11-30 | `bootc container lint` | `just lint` | pending |
| 2026-12-01 | Live ISO build | `scripts/build-live-iso.sh` | pass (2.3 G, label `ICEBERG-LIVE`) |
| 2026-11-30 | QEMU live boot | `tests/qemu/run-live.sh` | pending |
| 2026-11-30 | QEMU install + boot | `tests/qemu/install-test.sh` | pending |
| 2026-11-30 | QEMU update + rollback | `tests/qemu/update-test.sh` | pending |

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
