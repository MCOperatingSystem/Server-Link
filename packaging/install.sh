#!/usr/bin/bash
# Puts one of Server Link's two packages under DESTDIR (shared by the .rpm, .deb and Arch builds).
#   install.sh DESTDIR VERSION client|server
#   client  server-link         the app for every computer + its background agent
#   server  server-link-server  sharing this computer (the home server)
set -euo pipefail
dest=$1 version=$2 which=$3
src=$(cd "$(dirname "$0")/.." && pwd)
case $which in
    client) pkg=server-link ;;
    server) pkg=server-link-server ;;
    *) echo "client or server, not '$which'" >&2; exit 2 ;;
esac
lib=$dest/usr/lib/$pkg
# the whole Python package in each (so both can be on one computer without clashing)
for d in "" server client; do
    install -dm755 "$lib/server_link/$d"
    install -m644 "$src"/src/server_link/$d/*.py "$lib/server_link/$d/"
done
install -dm755 "$dest/usr/lib/systemd/user" "$dest/usr/share/$pkg"
echo "$version" > "$dest/usr/share/$pkg/version"
if [ "$which" = client ]; then
    install -Dm755 "$src/src/server-link" "$dest/usr/bin/server-link"
    install -Dm755 "$src/src/server-link-agent" "$dest/usr/bin/server-link-agent"
    install -m644 "$src/data/server-link-agent.service" "$dest/usr/lib/systemd/user/"
    # on for everyone at login (it does nothing until a server is paired)
    install -dm755 "$dest/usr/lib/systemd/user/default.target.wants"
    ln -sf ../server-link-agent.service "$dest/usr/lib/systemd/user/default.target.wants/server-link-agent.service"
    install -Dm644 "$src/data/server-link.desktop" "$dest/usr/share/applications/server-link.desktop"
else
    install -Dm755 "$src/src/server-link-server" "$dest/usr/bin/server-link-server"
    install -m644 "$src/data/server-link-server.service" "$dest/usr/lib/systemd/user/"
    install -m755 "$src/data/open-firewall" "$lib/open-firewall"
    install -Dm644 "$src/data/server-link.firewalld.xml" "$dest/usr/lib/firewalld/services/server-link.xml"
    install -Dm644 "$src/data/org.mcos.server-link.policy" "$dest/usr/share/polkit-1/actions/org.mcos.server-link.policy"
    install -Dm644 "$src/data/server-link-server.desktop" "$dest/usr/share/applications/server-link-server.desktop"
fi
