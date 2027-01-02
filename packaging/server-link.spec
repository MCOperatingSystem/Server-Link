Name:           server-link
Version:        %{?app_version}%{!?app_version:0.1.0}
Release:        1%{?dist}
Summary:        Connect the computers at home
License:        GPL-3.0-or-later
URL:            https://github.com/MCOperatingSystem/Server-Link
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  desktop-file-utils
BuildRequires:  systemd-rpm-macros
Requires:       python3
Requires:       python3-pyqt6
Requires:       python3-zeroconf
Requires:       python3-cryptography
Requires:       python3-qrcode
Requires:       /usr/bin/ffmpeg
Requires:       systemd
Requires:       polkit
Requires:       qemu-system-x86-core
# (ARM computers run ARM machines, and Intel/AMD ones slowly)
Requires:       (qemu-system-aarch64-core if glibc(aarch-64))
Requires:       (edk2-aarch64 if glibc(aarch-64))
Requires:       qemu-img
Requires:       qemu-audio-pa
Requires:       espeak-ng
# (machines for AI agents)
Requires:       passt
Requires:       iproute
Requires:       openssh-clients
Requires:       xorriso
Requires:       zstd
Requires:       /usr/bin/curl
Recommends:     libnotify
Recommends:     wl-clipboard
Recommends:     pulseaudio-utils
Recommends:     pipewire-utils
Recommends:     python3-dbus-next
Recommends:     pipewire-gstreamer
Suggests:       xdotool

%description
Connects the computers, servers and phones at home. The network's admin makes
channels between them (text, files, live video, live audio; one way or both
ways); on each machine the person at it decides what the channels are plugged
into: a chat, a folder, the camera, the microphone, the speakers, effects.
Everything between machines is end-to-end encrypted.

%package server
Summary:        Makes this machine a Server Link server
Requires:       server-link = %{version}-%{release}
# (renders run on a server itself, in a sandbox; Blender brings everything but these)
Requires:       bubblewrap
Requires:       util-linux
Recommends:     libX11
Recommends:     libXi
Recommends:     libXxf86vm
Recommends:     libXfixes
Recommends:     libXrender
Recommends:     libxkbcommon
Recommends:     libSM
Recommends:     libICE
Recommends:     libglvnd-glx
Recommends:     libglvnd-egl

%description server
Marks this machine as a server: its Server Link network's admin decides its
setup, not whoever is at its screen.

%prep
%autosetup

%build

%install
packaging/install.sh %{buildroot} %{version} app
packaging/install.sh %{buildroot} %{version} server

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/server-link.desktop
desktop-file-validate %{buildroot}%{_datadir}/applications/mcos-messenger.desktop

%post
/usr/lib/server-link/open-firewall || :
nmcli connection reload >/dev/null 2>&1 || :

%files
%license LICENSE
%doc README.md
%{_bindir}/server-link
%{_prefix}/lib/server-link/
%{_userunitdir}/server-link.service
%{_userunitdir}/default.target.wants/server-link.service
%{_unitdir}/server-link-firewall.service
%{_unitdir}/*.wants/server-link-firewall.service
%{_prefix}/lib/firewalld/services/server-link.xml
%attr(600,root,root) %{_prefix}/lib/NetworkManager/system-connections/server-link-*.nmconnection
%{_datadir}/polkit-1/actions/org.mcos.server-link.policy
%{_datadir}/applications/server-link.desktop
%{_datadir}/applications/mcos-messenger.desktop
%dir %{_datadir}/server-link/
%{_datadir}/server-link/version

%files server
%{_datadir}/server-link/server
%{_datadir}/icons/hicolor/scalable/apps/server-link-server.svg
