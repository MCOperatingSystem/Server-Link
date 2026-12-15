Name:           server-link
Version:        %{?app_version}%{!?app_version:0.1.0}
Release:        1%{?dist}
Summary:        Use a home server on your network
License:        GPL-3.0-or-later
URL:            https://github.com/MCOperatingSystem/Server-Link
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  desktop-file-utils
BuildRequires:  systemd-rpm-macros
Requires:       python3
Requires:       python3-pyqt6
Requires:       python3-zeroconf
Requires:       systemd

%description
Finds the home servers on your network (Server Link Server), pairs with them
using a code, and uses what they share: AI models for Local AI, Minecraft
servers (start, stop, address to join) and shared folders as a network drive.

%package server
Summary:        Share this computer with your other computers
Requires:       python3
Requires:       python3-pyqt6
Requires:       python3-zeroconf
Requires:       openssl
Requires:       systemd
Requires:       polkit

%description server
Makes this computer a home server for Server Link: paired computers on the
same network use its AI models (Local AI), its Minecraft servers (MC OS
Server) and its shared folders.

%prep
%autosetup

%build

%install
packaging/install.sh %{buildroot} %{version} client
packaging/install.sh %{buildroot} %{version} server

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/server-link.desktop
desktop-file-validate %{buildroot}%{_datadir}/applications/server-link-server.desktop

%post server
/usr/lib/server-link-server/open-firewall || :

%files
%license LICENSE
%doc README.md
%{_bindir}/server-link
%{_bindir}/server-link-agent
%{_prefix}/lib/server-link/
%{_userunitdir}/server-link-agent.service
%{_userunitdir}/default.target.wants/server-link-agent.service
%{_datadir}/applications/server-link.desktop
%{_datadir}/server-link/

%files server
%license LICENSE
%doc README.md
%{_bindir}/server-link-server
%{_prefix}/lib/server-link-server/
%{_userunitdir}/server-link-server.service
%{_prefix}/lib/firewalld/services/server-link.xml
%{_datadir}/polkit-1/actions/org.mcos.server-link.policy
%{_datadir}/applications/server-link-server.desktop
%{_datadir}/server-link-server/
