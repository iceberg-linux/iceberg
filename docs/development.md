# Development

## Prerequisites

- podman 5 or newer (rootless is sufficient for image builds and the ISO).
- Python 3.10 or newer.
- For the live ISO: `mksquashfs` (`squashfs-tools`), `xorriso`, `mtools`,
  `genisoimage`/`isoinfo` and `dosfstools`.
- For QEMU tests: `qemu-system-x86_64`, KVM access, and OVMF firmware
  (`edk2-ovmf`).

## Building images

```sh
just build-gnome
just build-kde
just build-lxqt
just build-console
just build-live
```

Each variant is an independent stage in the `Containerfile` that derives from
the shared `base` stage. Do not install desktop packages in `base`; keep the
desktop stages isolated so the images cannot conflict.

Build arguments:

| Argument | Default | Purpose |
| --- | --- | --- |
| `FEDORA` | `45` | Fedora bootc base release |
| `VERSION` | `45` | Iceberg version written to os-release |
| `BUILD_ID` | `rolling` | Build identifier |
| `REVISION` | `unknown` | Source revision |

## Publishing images

`build.yml` publishes the four variants to GHCR on every push to `master` (and
on `v*` tags). It logs in with `GITHUB_TOKEN`, which has `packages: write`,
pushes the image, and then verifies that it can be pulled anonymously. If the
job token is refused, it re-logs in with the optional `GHCR_TOKEN` secret and
retries before failing.

GHCR packages are scoped to the organization, not to the repository. If a
package with the target name already exists but is not linked to this
repository, the workflow token receives HTTP 403 while checking whether a blob
already exists, even though the build and lint steps succeeded. Fix that in
the package settings:

1. Open `https://github.com/orgs/iceberg-linux/packages/container/<name>/settings`.
2. Under **Manage Actions access**, add `iceberg-linux/iceberg` with the
   **Write** role (repeat for all four image names).
3. Re-run the failed workflow.

Alternatively, delete the stale package and let the workflow recreate it. As a
fallback, create a classic personal access token with `write:packages` and add
it as the `GHCR_TOKEN` repository secret; the workflow falls back to it if the
job token is refused. `GHCR_USER` defaults to the workflow actor.

A 403 is not transient: retrying the same push without fixing the package
access fails the same way.

New packages default to private. GitHub does not expose an API for changing an
organization package's visibility, so open the same package settings page and
use **Change visibility → Public** (repeat for all four images). The workflow's
anonymous check then verifies the result and fails with a clear message if a
package is still private. Verify without any registry login:

```sh
skopeo inspect --no-creds docker://ghcr.io/iceberg-linux/iceberg:45
```

## Repository conventions

- `build_files/*-packages.txt` contains one package or comps group per line.
  Comments start with `#`.
- `rootfs/` is copied into every installed variant.
- `rootfs-gnome/`, `rootfs-kde/`, `rootfs-lxqt/` are per-desktop overlays.
- `rootfs-live/` and `build_files/live/` are live-only.
- Image-time scripts must be idempotent and must clean package caches.
- Every image stage ends with `bootc container lint`.

## Installer architecture

`installer/iceberg_install.py` is the single source of truth. It is imported by:

- the interactive `iceberg-tui` installer (`installer/iceberg_tui.py`),
- the `iceberg-install` CLI on the live image,
- the unit tests.

The installer:

1. Validates firmware, the selected disk, optional staging storage, free space
   and that the target is empty. The image is never pulled into podman's
   RAM-backed live store.
2. Reads the manifest digest and compressed layer sizes, with an
   anonymous-access preflight for ghcr.io, and rejects an image that cannot fit
   in the available staging space. When the live medium contains an offline
   image, it verifies that local payload instead and no registry is contacted.
3. In staged or offline mode, verifies the manifest and every blob before the
   target is touched. Staged mode first downloads the image with
   `skopeo copy ... dir:` to disk-backed staging. Without staging storage it
   records direct mode and warns that verification cannot happen first.
4. Partitions the disk (GPT ESP + /boot + root), optionally creates and opens a
   LUKS2 container, formats the filesystems and mounts them.
5. Prepares the Btrfs subvolumes and fstab, then binds a directory on the
   target (or the staging disk) over `/var/tmp` while bootc imports the image,
   because containers/image stages large blobs there.
6. Runs `bootc install to-filesystem --source-imgref` directly on the live
   host, pointing at the staged or bundled `dir:` copy or at the registry in
   direct mode.
7. Mounts the new deployment through `bootc install mount`, writes hostname,
   timezone, locale, keyboard, user and password, writes crypttab and adds
   `rd.luks.name` when LUKS is enabled, then calls `bootc install finalize`.
   The image's generic initramfs already contains `crypt`, so no initramfs
   rebuild is needed.

Keep the `bootc install mount` and `bootc install finalize` steps together. If
the install is interrupted after `to-filesystem`, reformat the target before
retrying.

## Static validation

```sh
python3 tests/validate.py
```

The validator checks for stale placeholders, missing `COPY` sources, YAML
syntax, registry/image drift, os-release identity, shell/Python syntax, branding
assets, desktop isolation and the Flathub descriptor.

## Unit tests

```sh
python3 -m unittest discover -s tests -v
```

The tests cover desktop normalization, validation rules, fstab generation,
subvolume checks and generated bootc arguments. They do not require root,
podman or a network.

## Adding a package

1. Add it to the correct `build_files/*-packages.txt`.
2. Rebuild the affected variant.
3. Run `bootc container lint` and `just test`.
4. Note the change in the commit message and, for user-visible changes, in the
   relevant documentation.

## Adding a desktop

1. Create `build_files/<name>-packages.txt` and
   `build_files/desktop/<name>.sh`.
2. Add a `FROM base AS <name>` stage to the `Containerfile`.
3. Add the image reference to `DEFAULT_IMAGES` in `installer/iceberg_install.py`
   and to `EDITIONS` in `installer/iceberg_tui.py`.
4. Extend `tests/validate.py` expectations and rebuild.

## Commit style

Use imperative, scoped messages, for example:

```
installer: reject targets smaller than 20 GiB
kde: ship Breeze Dark defaults
docs: document rollback recovery
```
