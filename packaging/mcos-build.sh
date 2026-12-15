#!/usr/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Builds Server Link's two packages for this system from this code (the MCOS Store's
# "Build from source", see mcos-build.json). Same steps as .github/workflows/build.yml.
# Needs MCOS_SYSTEM (rpm, deb or pacman), MCOS_VERSION and MCOS_OUT.
set -euo pipefail
root=$(cd "$(dirname -- "$0")/.." && pwd)
version=${MCOS_VERSION:?} out=${MCOS_OUT:?}
mkdir -p "$out"
out=$(cd "$out" && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$root"
case ${MCOS_SYSTEM:?} in
    pacman)
        cp packaging/arch/PKGBUILD packaging/arch/*.install "$work/"
        sed -i "s/^pkgver=.*/pkgver=$version/" "$work/PKGBUILD"
        (cd "$work" && SERVER_LINK_SRC="$root" makepkg --nodeps --noconfirm -f)
        cp "$work"/*.pkg.tar.zst "$out/" ;;
    rpm)
        mkdir -p "$work"/{SOURCES,SPECS,BUILD,RPMS,SRPMS}
        tar --exclude=./.git --exclude=./out --transform "s|^\.|server-link-$version|" \
            -czf "$work/SOURCES/server-link-$version.tar.gz" .
        rpmbuild -bb --define "_topdir $work" --define "app_version $version" packaging/server-link.spec
        cp "$work"/RPMS/noarch/*.rpm "$out/" ;;
    deb)
        packaging/debian/build-deb.sh "$version"
        cp out/server-link*_"$version"-1_all.deb "$out/" ;;
    *) echo "unknown system: $MCOS_SYSTEM" >&2; exit 2 ;;
esac
ls -l "$out"
