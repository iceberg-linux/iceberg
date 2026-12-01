# syntax=docker/dockerfile:1.7
#
# Iceberg Linux — an atomic, Fedora-based operating system built with bootc.
#
# One Containerfile, one shared base, and one image per desktop.  Desktop
# environments are never installed into the same image, which is what keeps
# their packages, display managers and configuration from conflicting.
#
# Build the default (GNOME) image:
#     podman build -t localhost/iceberg:45 .
# Build a specific variant:
#     podman build --target kde     -t localhost/iceberg-kde:45 .
#     podman build --target lxqt    -t localhost/iceberg-lxqt:45 .
#     podman build --target console -t localhost/iceberg-console:45 .
#
# The live installer image is intentionally a separate target:
#     podman build --target live -t localhost/iceberg-live:45 .

ARG FEDORA=45
ARG BASE_IMAGE=quay.io/fedora/fedora-bootc:${FEDORA}

# ---------------------------------------------------------------------------
# base — shared by every installed variant
# ---------------------------------------------------------------------------
FROM ${BASE_IMAGE} AS base

ARG FEDORA
ARG VERSION=45
ARG BUILD_ID=rolling
ARG REVISION=unknown

LABEL org.opencontainers.image.title="Iceberg Linux" \
      org.opencontainers.image.description="Atomic, Fedora-based Iceberg Linux" \
      org.opencontainers.image.vendor="Iceberg Linux" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/iceberg-linux/iceberg" \
      org.opencontainers.image.base.name="${BASE_IMAGE}" \
      io.iceberg.version="${VERSION}" \
      io.iceberg.build-id="${BUILD_ID}" \
      io.iceberg.fedora-release="${FEDORA}" \
      containers.bootc=1

ENV container=oci

COPY build_files/base-packages.txt /tmp/iceberg-packages.txt
RUN grep -vE '^[[:space:]]*(#|$)' /tmp/iceberg-packages.txt \
      | xargs -r dnf install -y --setopt=install_weak_deps=True \
    && dnf clean all \
    && rm -f /tmp/iceberg-packages.txt

# Branding and static configuration.  /etc/os-release is generated from the
# versioned file in rootfs/ so the installed system, the boot menu and the
# container metadata agree.
COPY rootfs/ /
COPY build_files/common.sh /usr/libexec/iceberg/build-common.sh
RUN VERSION="${VERSION}" BUILD_ID="${BUILD_ID}" REVISION="${REVISION}" \
      /usr/libexec/iceberg/build-common.sh \
    && rm -f /usr/libexec/iceberg/build-common.sh

# Remove build-time state and verify the bootc contracts.  Every variant
# repeats this final step after installing its own packages.
COPY build_files/finalize.sh /usr/libexec/iceberg/finalize.sh
RUN /usr/libexec/iceberg/finalize.sh \
    && rm -f /usr/libexec/iceberg/finalize.sh \
    && bootc container lint

# ---------------------------------------------------------------------------
# console — text-mode system for servers and very old hardware
# ---------------------------------------------------------------------------
FROM base AS console
RUN dnf install -y openssh-server \
    && dnf clean all \
    && systemctl disable sshd.service \
    && systemctl set-default multi-user.target
COPY build_files/finalize.sh /usr/libexec/iceberg/finalize.sh
RUN /usr/libexec/iceberg/finalize.sh \
    && rm -f /usr/libexec/iceberg/finalize.sh \
    && bootc container lint

# ---------------------------------------------------------------------------
# gnome — default desktop, full GNOME experience
# ---------------------------------------------------------------------------
FROM base AS gnome
COPY build_files/gnome-packages.txt /tmp/iceberg-packages.txt
RUN grep -vE '^[[:space:]]*(#|$)' /tmp/iceberg-packages.txt \
      | xargs -r dnf install -y --setopt=install_weak_deps=True \
    && dnf clean all \
    && rm -f /tmp/iceberg-packages.txt
COPY build_files/desktop/gnome.sh /usr/libexec/iceberg/desktop.sh
COPY rootfs-gnome/ /
RUN /usr/libexec/iceberg/desktop.sh gnome \
    && rm -f /usr/libexec/iceberg/desktop.sh
COPY build_files/finalize.sh /usr/libexec/iceberg/finalize.sh
RUN /usr/libexec/iceberg/finalize.sh \
    && rm -f /usr/libexec/iceberg/finalize.sh \
    && bootc container lint

# ---------------------------------------------------------------------------
# kde — KDE Plasma
# ---------------------------------------------------------------------------
FROM base AS kde
COPY build_files/kde-packages.txt /tmp/iceberg-packages.txt
RUN grep -vE '^[[:space:]]*(#|$)' /tmp/iceberg-packages.txt \
      | xargs -r dnf install -y --setopt=install_weak_deps=True \
    && dnf clean all \
    && rm -f /tmp/iceberg-packages.txt
COPY build_files/desktop/kde.sh /usr/libexec/iceberg/desktop.sh
COPY rootfs-kde/ /
RUN /usr/libexec/iceberg/desktop.sh kde \
    && rm -f /usr/libexec/iceberg/desktop.sh
COPY build_files/finalize.sh /usr/libexec/iceberg/finalize.sh
RUN /usr/libexec/iceberg/finalize.sh \
    && rm -f /usr/libexec/iceberg/finalize.sh \
    && bootc container lint

# ---------------------------------------------------------------------------
# lxqt — lightweight Qt desktop for low-resource machines
# ---------------------------------------------------------------------------
FROM base AS lxqt
COPY build_files/lxqt-packages.txt /tmp/iceberg-packages.txt
RUN grep -vE '^[[:space:]]*(#|$)' /tmp/iceberg-packages.txt \
      | xargs -r dnf install -y --setopt=install_weak_deps=True \
    && dnf clean all \
    && rm -f /tmp/iceberg-packages.txt
COPY build_files/desktop/lxqt.sh /usr/libexec/iceberg/desktop.sh
COPY rootfs-lxqt/ /
RUN /usr/libexec/iceberg/desktop.sh lxqt \
    && rm -f /usr/libexec/iceberg/desktop.sh
COPY build_files/finalize.sh /usr/libexec/iceberg/finalize.sh
RUN /usr/libexec/iceberg/finalize.sh \
    && rm -f /usr/libexec/iceberg/finalize.sh \
    && bootc container lint

# ---------------------------------------------------------------------------
# live — the Iceberg installer environment (not installed on target systems)
#
# This stage is consumed by scripts/build-live-iso.sh.  It deliberately uses a
# lightweight desktop (LXQt) so the installer boots on low-memory machines.
# ---------------------------------------------------------------------------
FROM base AS live
COPY build_files/live-packages.txt /tmp/iceberg-packages.txt
RUN grep -vE '^[[:space:]]*(#|$)' /tmp/iceberg-packages.txt \
      | xargs -r dnf install -y --setopt=install_weak_deps=True \
    && dnf clean all \
    && rm -f /tmp/iceberg-packages.txt
COPY installer/calamares/ /etc/calamares/
COPY installer/iceberg_install.py /etc/calamares/modules/iceberg-install/iceberg_install.py
COPY installer/iceberg_install.py /usr/libexec/iceberg/iceberg_install.py
# Calamares only loads Python job modules from its module search path, not from
# /etc/calamares/modules (that directory holds the *config* files).  Without
# this the GUI dies at startup with 'Module "iceberg-install" not found'.
COPY installer/calamares/modules/iceberg-install/ /usr/lib64/calamares/modules/iceberg-install/
COPY installer/iceberg_install.py /usr/lib64/calamares/modules/iceberg-install/iceberg_install.py
COPY installer/iceberg-install /usr/bin/iceberg-install
COPY build_files/live/ /
COPY rootfs-live/ /
RUN chmod 0755 /usr/bin/iceberg-install /usr/libexec/iceberg/iceberg_install.py \
    && /usr/libexec/iceberg/build-live.sh
COPY build_files/finalize.sh /usr/libexec/iceberg/finalize.sh
RUN /usr/libexec/iceberg/finalize.sh \
    && rm -f /usr/libexec/iceberg/finalize.sh \
    && bootc container lint

# ---------------------------------------------------------------------------
# Default target: GNOME.  `podman build .` produces the default desktop.
# ---------------------------------------------------------------------------
FROM gnome
