#!/usr/bin/bash
# Builds Server Link's two .debs (Debian, Ubuntu) into out/.  Usage: build-deb.sh VERSION
set -euo pipefail
version=$1
mkdir -p out
for which in client server; do
    root=$(mktemp -d)
    chmod 755 "$root"
    packaging/install.sh "$root" "$version" "$which"
    mkdir -p "$root/DEBIAN"
    if [ "$which" = client ]; then
        pkg=server-link
        install -Dm644 LICENSE "$root/usr/share/doc/$pkg/copyright"
        cat > "$root/DEBIAN/control" <<CONTROL
Package: server-link
Version: $version-1
Architecture: all
Maintainer: MC OS <noreply@github.com>
Depends: python3, python3-pyqt6, python3-zeroconf, systemd
Section: net
Priority: optional
Homepage: https://github.com/MCOperatingSystem/Server-Link
Description: Use a home server on your network
 Finds the home servers on your network (Server Link Server), pairs with them
 using a code, and uses what they share: AI models for Local AI, Minecraft
 servers (start, stop, address to join) and shared folders as a network drive.
CONTROL
    else
        pkg=server-link-server
        install -Dm644 LICENSE "$root/usr/share/doc/$pkg/copyright"
        cat > "$root/DEBIAN/control" <<CONTROL
Package: server-link-server
Version: $version-1
Architecture: all
Maintainer: MC OS <noreply@github.com>
Depends: python3, python3-pyqt6, python3-zeroconf, openssl, systemd, pkexec | policykit-1
Section: net
Priority: optional
Homepage: https://github.com/MCOperatingSystem/Server-Link
Description: Share this computer with your other computers
 Makes this computer a home server for Server Link: paired computers on the
 same network use its AI models (Local AI), its Minecraft servers (MC OS
 Server) and its shared folders.
CONTROL
        printf '#!/bin/sh\nset -e\n/usr/lib/server-link-server/open-firewall || true\n' > "$root/DEBIAN/postinst"
        chmod 755 "$root/DEBIAN/postinst"
    fi
    dpkg-deb --root-owner-group --build "$root" "out/${pkg}_${version}-1_all.deb"
    rm -rf "$root"
done
