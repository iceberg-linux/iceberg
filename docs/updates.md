# Updates and rollback

Iceberg uses bootc's image-based update model. An update downloads a new OCI
image and stages it as a separate deployment; the running system is never
modified in place.

## Checking the current state

```sh
iceberg-status
```

This is a wrapper around `bootc status` and shows the booted deployment, the
staged deployment (if any) and the image reference being followed.

## Applying an update

```sh
iceberg-update
```

`iceberg-update`:

1. Verifies that `bootc` is present and that `/sysroot` has at least 2 GiB free.
2. Runs `bootc upgrade --apply`, which pulls the image, creates a new deployment
   and reboots into it.
3. If the pull or staging fails, exits non-zero and leaves the current
   deployment unchanged.

Because `--apply` reboots automatically, save your work first. If you prefer to
stage without rebooting, run bootc directly:

```sh
sudo bootc upgrade
sudo systemctl reboot
```

### What happens if an update is interrupted

- **During download:** no deployment is created. The current system is
  untouched. Re-run `iceberg-update`.
- **During deployment creation:** bootc discards the incomplete deployment. The
  current system is untouched.
- **After the new deployment is staged but before reboot:** the old deployment
  remains the default until the reboot succeeds.
- **During boot of the new deployment:** the bootloader still lists the previous
  deployment. If the new one fails, select the previous entry, or boot the old
  deployment and run `iceberg-rollback`.

## Rolling back

```sh
iceberg-rollback
sudo systemctl reboot
```

This stages a switch to the previous deployment. The boot menu also lists
older deployments; selecting one there has the same effect.

Rollback is available for the deployment that was active before the most recent
update. It is not a general snapshot mechanism: `/var` and user data are not
rolled back, only the OS image.

## Pinning and switching images

Follow a different stream or desktop:

```sh
sudo bootc switch ghcr.io/iceberg-linux/iceberg-lxqt:45
sudo systemctl reboot
```

`bootc switch` changes the image reference that future updates follow. The
current deployment is replaced by the new image on reboot; the previous
deployment remains available for rollback.

## Automatic updates

Iceberg does not enable automatic updates by default. The Fedora bootc timer
(`bootc-fetch-apply-updates.timer`) is masked in every image because it runs
`bootc upgrade --apply`, which can reboot the machine unattended. To check for
updates daily and stage them without rebooting, create a systemd timer that
runs `bootc upgrade` (without `--apply`):

```ini
# /etc/systemd/system/iceberg-update-check.service
[Unit]
Description=Stage Iceberg updates
[Service]
Type=oneshot
ExecStart=/usr/bin/bootc upgrade
```

Enable a matching `.timer` with `OnCalendar=daily`. Review staged deployments
before rebooting.

## Space requirements

Each deployment contains a full OS image. Keep at least 2 GiB free on
`/sysroot`; 5 GiB or more is comfortable. Remove old deployments with
`bootc rollback`/reboot cycles, and clean unused images with `podman image prune`
if you use containers.

## Versioning

Images are tagged by Fedora release stream (`:45`). The build embeds a build ID
and revision in `/etc/iceberg-release` and in the image labels:

```sh
cat /etc/iceberg-release
podman inspect ghcr.io/iceberg-linux/iceberg:45 | grep -i iceberg
```

Reproducible builds should pass explicit `VERSION`, `BUILD_ID` and `REVISION`
build arguments.
