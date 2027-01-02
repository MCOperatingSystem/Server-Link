#!/usr/bin/bash
# Puts one of Server Link's two packages under DESTDIR (shared by the .rpm, .deb and Arch builds).
#   install.sh DESTDIR VERSION app|server
#   app     server-link         the app and its background service, for every machine
#   server  server-link-server  marks the machine as a server: the network's admin decides
#                               its setup (install it next to server-link on the server)
set -euo pipefail
dest=$1 version=$2 which=$3
src=$(cd "$(dirname "$0")/.." && pwd)
case $which in
    app)
        lib=$dest/usr/lib/server-link
        for d in "" node media ui vm work; do
            install -dm755 "$lib/server_link/$d"
            install -m644 "$src"/src/server_link/$d/*.py "$lib/server_link/$d/"
        done
        install -Dm755 "$src/src/server-link" "$dest/usr/bin/server-link"
        install -Dm644 "$src/data/server-link.service" "$dest/usr/lib/systemd/user/server-link.service"
        # on for everyone at login (it does nothing until the machine is in a network)
        install -dm755 "$dest/usr/lib/systemd/user/default.target.wants"
        ln -sf ../server-link.service "$dest/usr/lib/systemd/user/default.target.wants/server-link.service"
        install -m755 "$src/data/open-firewall" "$lib/open-firewall"
        # (plain nftables/iptables forget added rules: put them back at boot and on reload)
        install -Dm644 "$src/data/server-link-firewall.service" "$dest/usr/lib/systemd/system/server-link-firewall.service"
        for t in multi-user.target nftables.service iptables.service ip6tables.service; do
            install -dm755 "$dest/usr/lib/systemd/system/$t.wants"
            ln -sf ../server-link-firewall.service "$dest/usr/lib/systemd/system/$t.wants/server-link-firewall.service"
        done
        # a USB cable between two computers sets itself up (NetworkManager only takes files of mode 600)
        for f in server-link-usb4 server-link-usb-link; do
            install -Dm600 "$src/data/$f.nmconnection" "$dest/usr/lib/NetworkManager/system-connections/$f.nmconnection"
        done
        install -Dm644 "$src/data/server-link.firewalld.xml" "$dest/usr/lib/firewalld/services/server-link.xml"
        install -Dm644 "$src/data/org.mcos.server-link.policy" "$dest/usr/share/polkit-1/actions/org.mcos.server-link.policy"
        install -Dm644 "$src/data/server-link.desktop" "$dest/usr/share/applications/server-link.desktop"
        install -Dm644 "$src/data/mcos-messenger.desktop" "$dest/usr/share/applications/mcos-messenger.desktop"
        install -dm755 "$dest/usr/share/server-link"
        echo "$version" > "$dest/usr/share/server-link/version"
        ;;
    server)
        install -dm755 "$dest/usr/share/server-link"
        echo "This machine is a server: its network's admin decides its setup." > "$dest/usr/share/server-link/server"
        install -Dm644 "$src/data/server-link-server.svg" "$dest/usr/share/icons/hicolor/scalable/apps/server-link-server.svg"
        ;;
    *) echo "app or server, not '$which'" >&2; exit 2 ;;
esac
