# SPDX-License-Identifier: GPL-3.0-or-later
"""Finding the other machines on the local network with mDNS (zeroconf, the same thing
printers use), so nobody has to know an address. Every machine announces its device id,
name, kind, port and the network it's in (and whether it's that network's admin)."""

import socket
import threading

from . import protocol

try:
    import ifaddr
    from zeroconf import IPVersion, ServiceBrowser, ServiceInfo, ServiceStateChange, Zeroconf
    AVAILABLE = True
except ImportError:  # the app still works with an address typed in
    AVAILABLE = False


VIRTUAL = ("lo", "docker", "veth", "virbr", "br-", "podman", "tun", "tap", "wg", "tailscale", "zt", "vmnet",
           "vboxnet", "virtualbox", "waydroid", "lxc", "lxd", "incus", "cni", "flannel", "kube", "vethernet",
           "hyper-v", "vmware", "nordlynx", "proton", "utun", "ham")


def default_address():
    """The address this computer reaches the home network with (where the default route goes)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # (nothing is sent)
            return s.getsockname()[0]
    except OSError:
        return None


def lan_addresses():
    """This computer's IPv4 addresses on its networks (not loopback, containers, VMs or VPNs),
    the one its default route uses first: a phone that resolves only one tries that one."""
    out = []
    if AVAILABLE:
        for adapter in ifaddr.get_adapters():
            name = (adapter.nice_name or "").lower()
            if name.startswith(VIRTUAL):
                continue
            for ip in adapter.ips:
                if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254.")):
                    out.append(ip.ip)
    first = default_address()
    if first and not first.startswith("127."):
        out = [first] + [a for a in out if a != first]
    return list(dict.fromkeys(out))


def _instance(server_id):
    return f"{server_id}.{protocol.SERVICE_TYPE}"


class Announcer:
    """Tells the network that this computer is a home server."""

    def __init__(self, device, props, port):
        self.server_id, self.props, self.port = device, dict(props), port
        self.zc = None
        self.info = None
        self.addresses = []

    def _info(self):
        return ServiceInfo(protocol.SERVICE_TYPE, _instance(self.server_id),
                           addresses=[socket.inet_aton(a) for a in self.addresses], port=self.port,
                           properties={k: str(v)[:200] for k, v in dict(
                               self.props, id=self.server_id, addrs=",".join(self.addresses[:6])).items()},
                           server=f"server-link-{self.server_id[:12]}.local.")

    def start(self):
        if not AVAILABLE:
            return False
        self.addresses = lan_addresses()
        self.zc = Zeroconf(ip_version=IPVersion.V4Only)
        self.info = self._info()
        self.zc.register_service(self.info, allow_name_change=True)
        return True

    def update(self, props=None):
        """New name or network, or the network changed (new address): announce again."""
        if not self.zc:
            return
        addresses = lan_addresses()
        props = dict(props) if props is not None else self.props
        if props == self.props and addresses == self.addresses:
            return
        self.props = props
        self.addresses = addresses
        old, self.info = self.info, self._info()
        try:
            self.zc.unregister_service(old)
            self.zc.register_service(self.info, allow_name_change=True)
        except Exception:
            pass

    def stop(self):
        if self.zc:
            try:
                self.zc.unregister_all_services()
            finally:
                self.zc.close()
            self.zc = None


class Browser:
    """Keeps a list of the machines on the network. on_change(machines) is called (from
    another thread) with {device: {"name", "addresses", "port", "net", "kind", ...}}."""

    def __init__(self, on_change=lambda servers: None):
        self.on_change = on_change
        self.servers = {}
        self.names = {}
        self.lock = threading.Lock()
        self.zc = None

    def start(self):
        if not AVAILABLE:
            return False
        self.zc = Zeroconf(ip_version=IPVersion.V4Only)
        ServiceBrowser(self.zc, protocol.SERVICE_TYPE, handlers=[self._changed])
        return True

    def _changed(self, zeroconf, service_type, name, state_change):
        if state_change is ServiceStateChange.Removed:
            with self.lock:
                sid = self.names.pop(name, None)
                if sid:
                    self.servers.pop(sid, None)
            self.on_change(self.snapshot())
            return
        threading.Thread(target=self._resolve, args=(zeroconf, service_type, name), daemon=True).start()

    def _resolve(self, zeroconf, service_type, name):
        info = ServiceInfo(service_type, name)
        if not info.request(zeroconf, 3000):
            return
        props = {k.decode(errors="replace"): (v or b"").decode(errors="replace")
                 for k, v in (info.properties or {}).items()}
        sid = props.get("id")
        if not sid:
            return
        entry = dict(props, name=props.get("name") or sid, addresses=info.parsed_addresses(IPVersion.V4Only),
                     port=info.port)
        with self.lock:
            self.names[name] = sid
            self.servers[sid] = entry
        self.on_change(self.snapshot())

    def snapshot(self):
        with self.lock:
            return {k: dict(v) for k, v in self.servers.items()}

    def stop(self):
        if self.zc:
            self.zc.close()
            self.zc = None
