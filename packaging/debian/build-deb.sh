#!/usr/bin/bash
# Builds Server Link's two .debs (Debian, Ubuntu) into out/.  Usage: build-deb.sh VERSION
set -euo pipefail
version=$1
mkdir -p out
for which in app server; do
    root=$(mktemp -d)
    chmod 755 "$root"
    packaging/install.sh "$root" "$version" "$which"
    mkdir -p "$root/DEBIAN"
    if [ "$which" = app ]; then
        pkg=server-link
        install -Dm644 LICENSE "$root/usr/share/doc/$pkg/copyright"
        cat > "$root/DEBIAN/control" <<CONTROL
Package: server-link
Version: $version-1
Architecture: all
Maintainer: MC OS <noreply@github.com>
Depends: python3, python3-pyqt6, python3-zeroconf, python3-cryptography, python3-qrcode, ffmpeg, systemd, pkexec | policykit-1, qemu-system-x86, qemu-utils, espeak-ng, passt, iproute2, openssh-client, xorriso, zstd, curl
Recommends: qemu-system-arm, qemu-efi-aarch64, libnotify-bin, wl-clipboard, python3-venv, pulseaudio-utils, pipewire-bin, python3-dbus-next, gstreamer1.0-pipewire, gstreamer1.0-tools
Suggests: xdotool
Section: net
Priority: optional
Homepage: https://github.com/MCOperatingSystem/Server-Link
Description: Connect the computers at home
 The network's admin makes channels between the machines (text, files, live
 video, live audio; one way or both ways); on each machine the person at it
 decides what the channels are plugged into: a chat, a folder, the camera,
 the microphone, the speakers, effects. End-to-end encrypted.
CONTROL
        printf '#!/bin/sh\nset -e\n/usr/lib/server-link/open-firewall || true\nnmcli connection reload >/dev/null 2>&1 || true\n' > "$root/DEBIAN/postinst"
        chmod 755 "$root/DEBIAN/postinst"
    else
        pkg=server-link-server
        install -Dm644 LICENSE "$root/usr/share/doc/$pkg/copyright"
        cat > "$root/DEBIAN/control" <<CONTROL
Package: server-link-server
Version: $version-1
Architecture: all
Maintainer: MC OS <noreply@github.com>
Depends: server-link (= $version-1), bubblewrap, util-linux
Recommends: libx11-6, libxi6, libxxf86vm1, libxfixes3, libxrender1, libxkbcommon0, libsm6, libice6, libgl1, libegl1
Section: net
Priority: optional
Homepage: https://github.com/MCOperatingSystem/Server-Link
Description: Makes this machine a Server Link server
 Marks this machine as a server: its Server Link network's admin decides its
 setup, not whoever is at its screen.
CONTROL
    fi
    dpkg-deb --root-owner-group --build "$root" "out/${pkg}_${version}-1_all.deb"
    rm -rf "$root"
done
