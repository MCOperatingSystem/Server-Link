# SPDX-License-Identifier: GPL-3.0-or-later
"""Finding the other machines on the local network with mDNS (zeroconf, the same thing
printers use), so nobody has to know an address. Every machine announces its device id,
name, kind, port and the network it's in (and whether it's that network's admin)."""

import collections
import json
import os
import socket
import sys
import threading
import time

from . import osdep, protocol

try:
    import ifaddr
    from zeroconf import IPVersion, ServiceBrowser, ServiceInfo, ServiceStateChange, Zeroconf
    AVAILABLE = True
except ImportError:  # the app still works with an address typed in
    AVAILABLE = False


VIRTUAL = ("lo", "docker", "veth", "virbr", "br-", "podman", "tun", "tap", "wg", "tailscale", "zt", "vmnet",
           "vboxnet", "virtualbox", "waydroid", "lxc", "lxd", "incus", "cni", "flannel", "kube", "vethernet",
           "hyper-v", "vmware", "nordlynx", "proton", "utun", "ham", "awdl", "llw", "bridge1", "feth")


def default_address():
    """The address this computer reaches the home network with (where the default route goes)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # (nothing is sent)
            return s.getsockname()[0]
    except OSError:
        return None


Adapter = collections.namedtuple("Adapter", "name ip prefix kind")
# drivers of what is a cable between two devices: Thunderbolt/USB4, USB link cables, a phone's USB tethering
CABLES = ("thunderbolt", "plusb", "cdc_subset", "rndis_host", "cdc_ncm", "cdc_ether", "cdc_eem")
_adapters = (0.0, [])


def _kind(name, title=""):
    """wifi, wired or cable (a USB or Thunderbolt cable between two devices)."""
    base = os.path.join("/sys/class/net", name)
    if sys.platform.startswith("linux"):
        if os.path.exists(os.path.join(base, "wireless")) or os.path.exists(os.path.join(base, "phy80211")):
            return "wifi"
        driver = os.path.basename(os.path.realpath(os.path.join(base, "device", "driver")))
        return "cable" if driver.startswith(CABLES) or name.startswith(("thunderbolt", "usb")) else "wired"
    title = (osdep.mac_ports().get(name, title) if osdep.MAC else title).lower()
    if any(w in title for w in ("wi-fi", "wifi", "wireless", "802.11", "wlan")):
        return "wifi"
    return "cable" if any(w in title for w in ("usb4", "thunderbolt", "ndis", "ncm host", "tether")) else "wired"


def adapters():
    """This computer's connections to networks: [Adapter]. Not loopback, containers, VMs or VPNs."""
    global _adapters
    if os.environ.get("SERVER_LINK_ADAPTERS"):  # (for the tests)
        return [Adapter(*a) for a in json.loads(os.environ["SERVER_LINK_ADAPTERS"])]
    when, out = _adapters
    if time.monotonic() - when < 1 and when:
        return out
    out = []
    for adapter in ifaddr.get_adapters() if AVAILABLE else ():
        title = adapter.nice_name or ""
        if title.lower().startswith(VIRTUAL):
            continue
        name = adapter.name.decode(errors="replace") if isinstance(adapter.name, bytes) else str(adapter.name)
        ips = [ip for ip in adapter.ips if isinstance(ip.ip, str) and not ip.ip.startswith("127.")
               and ip.network_prefix < 32]
        kind = _kind(name, title) if ips else ""
        # (an address a connection gave itself only counts when it has no other: two machines on a cable)
        good = [ip for ip in ips if not ip.ip.startswith("169.254.")] or (ips if kind != "wifi" else [])
        out += [Adapter(name, ip.ip, ip.network_prefix, kind) for ip in good]
    _adapters = (time.monotonic(), out)
    return out


def lan_addresses():
    """This computer's IPv4 addresses on its networks (not loopback, containers, VMs or VPNs),
    the one its default route uses first: a phone that resolves only one tries that one. Cables
    to a single device come last."""
    all_ = adapters()
    cables = [a.ip for a in all_ if a.kind == "cable" or a.ip.startswith("169.254.")]
    out = [a.ip for a in all_ if a.ip not in cables] + cables
    first = default_address()
    if first and not first.startswith("127.") and (first not in cables or first == out[0]):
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
        if addresses != self.addresses:  # (a cable was plugged in, another Wi-Fi: be heard there too)
            try:
                self.stop()
                self.start()
            except Exception:
                pass
            return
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
        self.addresses = []

    def update(self):
        """Listens on connections that came since (a cable, another Wi-Fi) too."""
        if self.zc and lan_addresses() != self.addresses:
            try:
                self.stop()
                self.start()
            except Exception:
                pass

    def start(self):
        if not AVAILABLE:
            return False
        self.addresses = lan_addresses()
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
