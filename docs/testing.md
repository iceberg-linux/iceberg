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
- the ISO build uses the signed shim/GRUB chain and verifies PE signatures,
- automatic updates and usage reporting stay masked, `/usr/local/sbin` is
  pre-created, irqbalance skips virtual machines and the pktcdvd udev override
  is present.

## Installer unit tests

```sh
python3 -m unittest discover -s tests -v
```

Covers desktop normalization, hostname/username/locale/timezone validation,
Btrfs subvolume parsing, fstab generation (including the deliberate absence of a
`/` entry), the generated `bootc install` arguments, disk partitioning and LUKS
command sequences, TUI disk parsing, summary generation, passphrase rules, the
account password policy applied at entry, Return/back step navigation, the
gauge progress protocol, ignoring terminal interrupts and failure logging.
These tests do not require root, podman or a network.

## Image builds and lint

```sh
just build
just lint
```

Each variant must pass `bootc container lint`. The live image is linted too,
even though it is not installable, because it must still be a valid bootc
container.

## Service audit

The enabled units of all four variants were inventoried, and every enabled
unit's `ExecStart` executable was checked inside the image. An installed
console system was then booted under UEFI and queried: `systemctl
is-system-running` reported `running`, `systemctl --failed` listed no units,
and DNS through the `systemd-resolved` stub worked. The desktop boot logs from
the QEMU matrix were reviewed for the same failure patterns; the GNOME libvirt
and iSCSI units, KDE ABRT units and LXQt multipathd unit all started or stayed
idle without failing.

The audit found and fixed these image-level problems:

- `bootc-fetch-apply-updates.timer` was enabled by the Fedora base and runs
  `bootc upgrade --apply`, which can install an update and reboot without the
  user asking. `finalize.sh` now disables and masks the timer and its service
  in every variant and fails the build unless `systemctl is-enabled` reports
  `masked`.
- `rpm-ostree-countme.timer` was enabled and runs `rpm-ostree countme`, which
  reports usage to Fedora. The timer and service are now masked for the same
  privacy reason.
- `systemd-tmpfiles` tried to create `/usr/local/sbin` on the read-only image
  root and logged a failure on every boot. The directory is now created at
  build time.
- irqbalance is a bare-metal daemon, but Fedora starts it in virtual machines
  too. It then logged failed thermal initialization and denied IRQ affinity
  changes. A drop-in sets `ConditionVirtualization=!vm`, so physical machines
  keep irqbalance and guests skip it.
- udftools' udev rule runs `pktsetup -d` for every non-rewritable optical disc.
  No packet-writing mapping exists for an ISO or data disc, so udev logged a
  failed helper on every boot with a CD-ROM (including an empty QEMU CD-ROM).
  `udev` replaces a packaged rule only when the file name matches, so
  `/etc/udev/rules.d/80-pktsetup.rules` overrides udftools'
  `/usr/lib/udev/rules.d/80-pktsetup.rules`; it skips `pktsetup` for a drive
  added without media and for media that cannot have a mapping, while keeping
  cleanup for writable media and removals.

The fixed console image was installed from a local registry in a 4 GiB UEFI
QEMU guest and booted. `tests/qemu/boot-installed.py` asserted the masked
units, inactive timers and irqbalance, `/usr/local/sbin`, the udev override
path, no `pktsetup` failure in the boot journal and zero failed systemd units,
then printed `ICEBERG-SERVICES-OK`; the standard status, wheel, sudo and boot
label checks passed too.

Two warnings were left alone because they come from the Fedora base and are
harmless: `systemd-tmpfiles` cannot `fchmod()` the already read-only `/`, and
the first boot after installation logs one journald flush denial while the
persistent journal directory is created. The journal flush succeeds on later
boots; the audit's second boot had a persistent `system.journal` and no denial.

## Live ISO

```sh
just iso
```

`scripts/build-live-iso.sh` is rootless. It exports the live image, creates a
squashfs, extracts the Microsoft-signed shim and Fedora-signed GRUB from the
image, verifies that they (and the kernel) carry Authenticode signatures, builds
the El Torito EFI image, and writes a hybrid UEFI ISO with xorriso. It verifies
the ISO volume label and the EFI boot image contents before reporting success.

An offline ISO bundles one installable image as a containers/image `dir:` tree
under `/usr/share/iceberg/offline-image`, with metadata in
`/usr/share/iceberg/offline-image.json`. The layers are recompressed to zstd
while exporting, and the build checks that every blob exists with the size the
manifest declares. Build one edition at a time:

```sh
just iso-offline-console
just iso-offline-lxqt
just iso-offline-gnome
just iso-offline-kde
```

The ISO build itself needs no network once the local desktop image exists. The
offline payload roughly doubles the ISO size.

## QEMU tests

The QEMU harness needs `/dev/kvm`, OVMF firmware and the live ISO.

```sh
# Interactive smoke test of the live session
tests/qemu/run-live.sh

# Automated install + boot verification for one desktop
DESKTOP=lxqt REGISTRY=localhost:5000 tests/qemu/install-test.sh

# Low-memory staged install (2 GiB guest)
DESKTOP=console REGISTRY=localhost:5000 MEMORY=2048 tests/qemu/install-test.sh

# Direct mode (no staging disk)
DESKTOP=console REGISTRY=localhost:5000 MEMORY=2048 STAGING=0 tests/qemu/install-test.sh

# Offline ISO with networking disabled for the install
ISO=output/iceberg-1.0-console-offline.iso tests/qemu/offline-test.sh

# Real switch/update and rollback across two image builds
DESKTOP=lxqt tests/qemu/update-test.sh
```

The harness runs the boot checks with `python3`, which must have `pexpect`
installed. If a development shell puts a virtualenv first on `PATH`, set
`PYTHON=/usr/bin/python3` (or another interpreter with `pexpect`) for the test.

`install-test.sh` boots the live ISO **through real UEFI firmware** and runs the
non-interactive installer against a scratch virtio disk. It then boots the
installed disk and logs in over the serial console. The test configuration is
passed on a small FAT volume labelled `ICBAUTOTEST` rather than on the
kernel command line, because a firmware boot has no custom `-append` line.

By default the harness attaches a second virtio disk (`STAGING=1`) that the
installer formats and uses for the downloaded image. The image is verified
before the target is partitioned. Set `STAGING=0` to test direct mode, where the
installer streams the image into the target after partitioning. Both modes use
constant memory; the harness records `AnonPages`, `MemAvailable` and the
installer's own peak RSS in the serial log. The installer also binds a directory
on the freshly formatted target over the live `/var/tmp` while bootc imports
the image, because containers/image stages large blobs there regardless of
`TMPDIR`.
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

`offline-test.sh` runs `install-test.sh` with `NET=none`, which removes the
guest's network device entirely, and installs the console edition from an
offline ISO. It proves that the install did not reach a registry: the bundled
image is verified in place and passed to `bootc install to-filesystem` as a
`dir:` source. The post-install boot still uses the harness's normal network
setup to log in and run the boot checks. The console offline ISO is the tested
offline path; the larger GNOME, KDE and LXQt offline ISOs use the same build and
install mechanism but are not part of the recorded QEMU results.

The update test requires a local registry reachable from the guest at
`10.0.2.2:5000`. It is not run automatically on hosts without KVM.

Negative-path tests use `tests/qemu/failure-test.sh`. They attach an empty raw
target disk, record the first and last MiB, and check that the disk is unchanged
after the installer fails:

```sh
MODE=insufficient-staging tests/qemu/failure-test.sh
MODE=missing-image        tests/qemu/failure-test.sh
MODE=interrupt REGISTRY=localhost:5000 tests/qemu/failure-test.sh
```

`insufficient-staging` attaches a 2 GiB scratch disk; `missing-image` omits
staging entirely and fails before the partition step; `interrupt` kills QEMU
while `skopeo` is downloading. Memory use is measured by the live harness, which
samples `AnonPages` and `MemAvailable` and prints an `ICEBERG-MEM:` line from
the installer's own peak RSS.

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
| 2026-12-15 | Static validation | `python3 tests/validate.py` | pass (16 checks; adds masked-service, `/usr/local/sbin`, irqbalance and pktcdvd assertions) |
| 2026-12-15 | Installer unit tests | `python3 -m unittest discover -s tests` | pass (115 tests; adds the gauge-on-the-terminal regression) |
| 2026-12-15 | Service inventory | `systemctl list-unit-files`, unit `ExecStart` inspection in all four images | pass; every enabled unit's executable exists; found the bootc auto-update timer, countme timer and tmpfiles warning |
| 2026-12-15 | Installed console service audit | UEFI boot of `tests/qemu/work/install-console.qcow2`, `systemctl is-system-running`, `systemctl --failed`, `resolvectl query` | pass; `running`, 0 failed units, DNS through the resolved stub; warnings recorded in the service-audit section |
| 2026-12-15 | Gauge on the published ISO | UEFI QEMU boot of the downloaded `v1.0` asset, real TUI screens driven to confirmation | pass; `Downloading and installing the system image - elapsed 0:05` at 55% and `elapsed 0:15` ten seconds later |
| 2026-12-16 | Service-fix image build | `podman build --target base ... -t localhost/iceberg-base:service-fix3 .` and `podman build --target console ... -t localhost/iceberg-console:45 .` | pass; `bootc container lint` 13 checks passed (1 pre-existing `/var` tmpfiles warning); container checks show the four timers/services `masked`, `/usr/local/sbin` present, the irqbalance VM drop-in, `/etc/udev/rules.d/80-pktsetup.rules` present (`udevadm verify` success) and no old `60-pktcdvd.rules` |
| 2026-12-16 | QEMU console staged, 4 GB (rebuilt service-fix image) | `DESKTOP=console REGISTRY=localhost:5000 ISO=output/iceberg-1.0.iso tests/qemu/install-test.sh` (ISO sha256 `236cc849...f2154eb7`, a local pre-service-fix live ISO; the guest installed the rebuilt console image `bfbbd87...945b287c` from the local registry) | pass; boot verification printed `ICEBERG-SERVICES-OK` (masked units, inactive timers and irqbalance, `/usr/local/sbin`, udev override path, no `pktsetup` failure in the boot journal, zero failed units), `ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`; installer peak RSS 26.7 MiB, largest child 223.2 MiB, peak `AnonPages` 275 MiB, min `MemAvailable` 3127 MiB |
| 2026-12-10 | Static validation | `/usr/bin/python3 tests/validate.py` | pass (15 checks) |
| 2026-12-11 | Installer unit tests | `python3 -m unittest discover -s tests` | pass (87 tests) |
| 2026-12-13 | Installer unit tests | `python3 -m unittest discover -s tests` | pass (103 tests; adds gauge-protocol, progress wiring, step-return and confirm-back tests) |
| 2026-12-14 | Installer unit tests (offline) | `python3 -m unittest discover -s tests` | pass (114 tests; adds bundled-image detection, edition/cosign rejection and offline TUI skips with an explicit exit) |
| 2026-12-13 | Gauge protocol and EOF | `dialog --gauge` in a pty with commands on stdin | pass; stage message and percentage drawn, gauge exited 0 when stdin closed |
| 2026-12-13 | Return button label | `dialog --cancel-label Return --menu ...` in a pty | pass; "Return" drawn instead of "Cancel" |
| 2026-12-13 | Password policy at entry | scripted `choose_user` driving the real wrapper and `pwscore` | pass; `iceberg-1234` rejected with "contains the user name", strong password accepted on retry |
| 2026-12-13 | Ctrl+C is ignored | `dialog` in a pty with SIGINT set to `SIG_IGN` before `exec` | pass; dialog survived Ctrl+C and closed with Enter (status 0) |
| 2026-12-10 | Shell/Python syntax | `bash -n tests/qemu/*.sh`, `py_compile` | pass |
| 2026-12-10 | Live ISO build | `just iso` | pass (1.6 G, label `ICEBERG-LIVE`, sha256 `bb77fbc0929671a3459cd214e05d0fdd33f73e8a04b5bf78346b4a13f84cfaa7`) |
| 2026-12-11 | Live ISO rebuild (TUI fix) | `podman build --target live --build-arg BUILD_ID=da0e09d --build-arg REVISION=da0e09d ... && scripts/build-live-iso.sh` | pass (1.6 G, label `ICEBERG-LIVE`, sha256 `352ae21d0d97270b47b92e807492b52dfe367f5e4495eae83edf815ed5b0fb5d`) |
| 2026-12-13 | Live ISO rebuild (progress/Return) | `podman build --target live --build-arg BUILD_ID=f41dd1d --build-arg REVISION=f41dd1d ... && scripts/build-live-iso.sh` | pass (1.6 G, label `ICEBERG-LIVE`, sha256 `236cc849dce42022c4aa6777dd8f50224036ae13939bd04671137a57f2154eb7`); embedded installer files match the repository |
| 2026-12-13 | QEMU TUI auto-start | `ISO=output/iceberg-1.0.iso TIMEOUT=600 tests/qemu/tui-test.sh` | pass; TUI installer started on tty1 |
| 2026-12-13 | QEMU console staged, 2 GB (progress/Return ISO) | `PYTHON=/usr/bin/python3 DESKTOP=console REGISTRY=localhost:5000 MEMORY=2048 tests/qemu/install-test.sh` | pass; progress messages from 2% to 100% with download bytes; `ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`; peak `AnonPages` 252 MiB, min `MemAvailable` 1295 MiB |
| 2026-12-14 | Offline console ISO build | `podman build --target live --build-arg BUILD_ID=offline-dev --build-arg REVISION=34c4244 ... && IMAGE=localhost/iceberg-live:45 OFFLINE_DESKTOP=console OUT=output/iceberg-1.0-console-offline.iso scripts/build-live-iso.sh` | pass (3038820352 bytes, label `ICEBERG-LIVE`, sha256 `d90f6c81840ea3d3ac4e781a2a5694c73b39ec29126d4d8d97a8c065965e493f`); embedded installer files match the repository |
| 2026-12-14 | QEMU offline console, no network | `ISO=output/iceberg-1.0-console-offline.iso PYTHON=/usr/bin/python3 MEMORY=2048 tests/qemu/offline-test.sh` | pass on ISO sha256 `d90f6c...e493f`; guest had no network device (`-net none`); bundled image verified 8%→40% and install progressed 2%→100%; `ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`; peak `AnonPages` 293 MiB, min `MemAvailable` 1234 MiB |
| 2026-12-14 | QEMU TUI auto-start (offline ISO) | `ISO=output/iceberg-1.0-console-offline.iso TIMEOUT=600 tests/qemu/tui-test.sh` | pass; TUI installer started automatically on tty1 |
| 2026-12-14 | Live ISO build and release upload (CI) | GitHub Actions `Live ISO` run `49274910030` on commit `3dc5ac6` | pass; built the ISO, verified its label and EFI boot image, and attached `iceberg-1.0.iso` (1649514496 bytes, label `ICEBERG-LIVE`, sha256 `e1e6e930ce142ff7080402a07a76cf362bc7d7dc7f5881fe0ca2665eb24beea8`) plus its checksum to release `v1.0` |
| 2026-12-14 | QEMU console staged, 2 GB (published ISO) | `ISO=output/ci-release/iceberg-1.0.iso DESKTOP=console REGISTRY=localhost:5000 MEMORY=2048 PYTHON=/usr/bin/python3 tests/qemu/install-test.sh` | pass; the downloaded release asset matched its checksum and its embedded installer, TUI and autotest files matched commit `3dc5ac6`; progress 2%→100% with download bytes; `ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK`; peak `AnonPages` 276 MiB, min `MemAvailable` 1240 MiB |
| 2026-12-14 | QEMU TUI auto-start (published ISO) | `ISO=output/ci-release/iceberg-1.0.iso TIMEOUT=600 tests/qemu/tui-test.sh` | pass; TUI installer started automatically on tty1 |
| 2026-12-10 | QEMU console staged, 2 GB | `PYTHON=/usr/bin/python3 DESKTOP=console REGISTRY=localhost:5000 MEMORY=2048 tests/qemu/install-test.sh` | pass; installer peak RSS 27.2 MiB, largest child 223.6 MiB, peak `AnonPages` 278 MiB, min `MemAvailable` 1293 MiB; `ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK`, `ICEBERG-BOOT-LABEL-OK` |
| 2026-12-10 | QEMU console direct, 2 GB | `... MEMORY=2048 STAGING=0 tests/qemu/install-test.sh` | pass; installer peak RSS 27.1 MiB, largest child 187.3 MiB, peak `AnonPages` 247 MiB, min `MemAvailable` 1336 MiB; same boot markers |
| 2026-12-10 | QEMU LXQt staged, 2 GB | `... DESKTOP=lxqt MEMORY=2048 tests/qemu/install-test.sh` | pass; installer peak RSS 27.2 MiB, largest child 349.8 MiB, peak `AnonPages` 404 MiB, min `MemAvailable` 1152 MiB; `ICEBERG-WALLPAPER-OK` plus the same markers |
| 2026-12-11 | QEMU KDE staged, 2 GB | `... DESKTOP=kde MEMORY=2048 tests/qemu/install-test.sh` | pass; installer peak RSS 27.3 MiB, largest child 441.1 MiB, peak `AnonPages` 495 MiB, min `MemAvailable` 1034 MiB; `ICEBERG-WALLPAPER-OK` plus the same markers |
| 2026-12-11 | QEMU GNOME staged, 2 GB | `... DESKTOP=gnome MEMORY=2048 tests/qemu/install-test.sh` | pass; installer peak RSS 27.2 MiB, largest child 362.0 MiB, peak `AnonPages` 416 MiB, min `MemAvailable` 1120 MiB; `ICEBERG-WALLPAPER-OK` plus the same markers |
| 2026-12-10 | QEMU GNOME staged, 4 GB | `... DESKTOP=gnome MEMORY=4096 tests/qemu/install-test.sh` | pass; installer peak RSS 27.2 MiB, largest child 363.6 MiB, peak `AnonPages` 418 MiB, min `MemAvailable` 2955 MiB; `ICEBERG-WALLPAPER-OK` plus the same markers |
| 2026-12-10 | QEMU KDE staged, 4 GB | `... DESKTOP=kde MEMORY=4096 tests/qemu/install-test.sh` | pass; installer peak RSS 27.2 MiB, largest child 448.0 MiB, peak `AnonPages` 502 MiB, min `MemAvailable` 2827 MiB; `ICEBERG-WALLPAPER-OK` plus the same markers |
| 2026-12-10 | QEMU console staged, 8 GB | `... MEMORY=8192 tests/qemu/install-test.sh` | pass; installer peak RSS 27.3 MiB, largest child 225.8 MiB, peak `AnonPages` 279 MiB, min `MemAvailable` 7102 MiB |
| 2026-12-10 | QEMU LUKS2 + boot, 4 GB | `PYTHON=/usr/bin/python3 REGISTRY=localhost:5000 MEMORY=4096 tests/qemu/luks-test.sh` | pass; encrypted install, one passphrase prompt, all boot assertions |
| 2026-12-10 | QEMU Secure Boot + boot, 4 GB | `PYTHON=/usr/bin/python3 REGISTRY=localhost:5000 MEMORY=4096 tests/qemu/secureboot-test.sh` | pass (`ICEBERG-SECUREBOOT-ON` and the standard boot markers); installer peak RSS 26.9 MiB, largest child 198.0 MiB, peak `AnonPages` 251 MiB, min `MemAvailable` 3083 MiB |
| 2026-12-10 | QEMU TUI auto-start | `tests/qemu/tui-test.sh` | pass (`ICEBERG-TUI-CHECK: OK: TUI installer started on tty1`) |
| 2026-12-11 | Staging screen in the live image | `podman run --entrypoint python3 localhost/iceberg-live:45` calling `choose_staging` | pass; no `TypeError` after the `da0e09d` fix |
| 2026-12-11 | QEMU TUI auto-start, fixed ISO | `ISO=.../iceberg-1.0-fixed.iso tests/qemu/tui-test.sh` | pass |
| 2026-12-11 | QEMU console staged, 2 GB, fixed ISO | `ISO=.../iceberg-1.0-fixed.iso PYTHON=/usr/bin/python3 DESKTOP=console REGISTRY=localhost:5000 MEMORY=2048 tests/qemu/install-test.sh` | pass; installer peak RSS 27.3 MiB, largest child 223.0 MiB, peak `AnonPages` 277 MiB, min `MemAvailable` 1282 MiB |
| 2026-12-10 | Anonymous GHCR pulls | `skopeo inspect --no-creds docker://ghcr.io/iceberg-linux/<image>:45` | pass for `iceberg`, `iceberg-kde`, `iceberg-lxqt` and `iceberg-console` |
| 2026-12-10 | Failure: insufficient staging | `MODE=insufficient-staging tests/qemu/failure-test.sh` | pass; target first/last MiB unchanged |
| 2026-12-10 | Failure: missing image | `MODE=missing-image tests/qemu/failure-test.sh` | pass; target first/last MiB unchanged |
| 2026-12-10 | Failure: interrupted download | `MODE=interrupt REGISTRY=localhost:5000 tests/qemu/failure-test.sh` | pass; QEMU killed during the download, target first/last MiB unchanged |
| 2026-12-11 | QEMU update + rollback | `PYTHON=/usr/bin/python3 DESKTOP=lxqt tests/qemu/update-test.sh` | pass; installed `v1`, switched to `v2`, rolled back to `v1`; install peak `AnonPages` 424 MiB, min `MemAvailable` 2960 MiB |

All QEMU rows up to the update/rollback run used ISO sha256
`bb77fbc0929671a3459cd214e05d0fdd33f73e8a04b5bf78346b4a13f84cfaa7`. That ISO
crashed on the "Temporary storage" screen: `choose_staging` passed `height=20`
to `Dialog.menu`, which does not accept it. Commit `da0e09d` removes the
argument and adds regression tests that call the real wrapper, and the ISO was
rebuilt as `352ae21d0d97270b47b92e807492b52dfe367f5e4495eae83edf815ed5b0fb5d`.
The fix changes only that menu call; the rebuilt ISO passed the staging-screen
check, the TUI auto-start test and a console staged 2 GiB install with boot
verification. Results from the 2026-12-06 build-18 ISO used the previous
installer, which pulled the whole image into the RAM-backed live layer, and are
superseded by this run.

The progress/Return installer was then rebuilt from commit `f41dd1d` as ISO
sha256 `236cc849dce42022c4aa6777dd8f50224036ae13939bd04671137a57f2154eb7`.
Its embedded installer files match the repository, it passed the TUI auto-start
test, and a staged console 2 GiB QEMU install produced progress messages from
2% through 100% (including byte counts during the download) and booted with
`ICEBERG-STATUS-OK`, `ICEBERG-WHEEL-OK`, `ICEBERG-SUDO-OK` and
`ICEBERG-BOOT-LABEL-OK`. That install peaked at 252 MiB `AnonPages` and left at
least 1295 MiB `MemAvailable`.

The current ISO attached to release `v1.0` was built by `Live ISO` run
`49370735023` from commit `144aac2` as sha256
`55eafec4a6fb8ebe7ef31fb2545f79489c29389e00cae215f996018664190331` (size
1,649,510,400 bytes). The downloaded asset matched that digest, and its
embedded installer, TUI and autotest files match the repository at `144aac2`.
It fixes the progress gauge: `dialog` draws its interface on stdout unless
`--stdout` is used, and the installer previously sent stdout to `/dev/null`.
The published asset was booted under UEFI and the real TUI screens were driven
through the online direct-install path to the confirmation; the gauge then
showed `Downloading and installing the system image - elapsed 0:05` at 55% and
`elapsed 0:15` ten seconds later. That interactive run was stopped when the
test host restarted, so the full automated install test was not repeated on
this asset. The earlier end-to-end staged console install and TUI auto-start
results in the table were recorded on the previous asset
`e1e6e930...beea8`; they still describe the installer code, not the fixed
gauge.

Observed live-installer memory in these runs: the Python installer peaked at
about 27 MiB RSS; the largest child process (skopeo or bootc) peaked between
187 and 448 MiB depending on the image; peak guest `AnonPages` ranged from 247
to 502 MiB. In the 2 GiB guests, minimum `MemAvailable` stayed above 1.0 GiB
for every image (lowest 1034 MiB while installing KDE). These figures describe
this ISO and these images only; they are not a guarantee for other hardware or
future image sizes.

A 16 GiB guest was not practical on the 11 GiB test host. The 8 GiB console run
exercises the high-memory end without changing the memory bound.

## Known test gaps

- Physical hardware, NVIDIA proprietary drivers, Wi-Fi firmware and printers are
  not covered by automated tests.
- The update test stages real deployments and reboots, but it uses a local
  plain-HTTP registry; registry authentication and rate limiting are not
  exercised.
- The interactive TUI is not automatically driven through every screen. One
  manual QEMU pass on the fixed published ISO covered the online direct-install
  path from welcome to confirmation and the progress gauge; the staged and
  offline paths are exercised by the automated installer tests, and the dialog
  calls have unit tests against the real wrapper. A bad call on an unvisited
  screen would still only appear at runtime.
- Secure Boot is validated with OVMF, not with physical firmware. Vendor key
  databases and MOK enrollment are not exercised.
