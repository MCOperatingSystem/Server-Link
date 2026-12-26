# SPDX-License-Identifier: GPL-3.0-or-later
"""The ways from this machine to another one: Wi-Fi, Ethernet, a USB (or Thunderbolt) cable
between the two, and through a machine in the middle that has a cable to it (PC - laptop -
phone). bond.py sends one transfer over all of them at once.

Every machine tells the others in /net/state:
  "bond": 1                        it takes one stream over several connections
  "addrs": [[ADDRESS, KIND], ...]  where it answers; KIND is wifi, wired or cable
  "near": {DEVICE: [NETWORK, ...]} the machines it reaches directly, for passing things on"""

import collections
import ipaddress
import os
import socket
import threading
import time

from .. import discovery, paths, protocol, store
from . import state

RANK = {"cable": 0, "wired": 1, "wifi": 2}
NAMES = {"cable": "USB cable", "wired": "Ethernet", "wifi": "Wi-Fi", "": "network"}
FRESH = 60  # seconds what a machine said about its neighbours counts


class Way(collections.namedtuple("Way", "iface address host port kind net via")):
    """iface/address: this machine's end; host/port: the other's; via: (device, Way to it) when
    it goes through a machine in the middle."""
    __slots__ = ()

    def label(self):
        if self.via:
            from . import peers
            return f"{NAMES[self.via[1].kind]} through {peers.name_of(self.via[0])}"
        return NAMES[self.kind]


def peers_error():
    from . import peers
    return peers.PeerError


# ---------------------------------------------------------------------- what the others said

def _path():
    return os.path.join(paths.state(), "links.json")


_seen_lock = threading.Lock()


def seen(device, got):
    """Keeps what DEVICE's /net/state said about its connections."""
    with _seen_lock:
        data = store.load(_path(), {})
        addrs = [[str(a[0]), str(a[1])] for a in got.get("addrs") or []
                 if isinstance(a, list) and len(a) == 2 and _ip(a[0])][:12]
        near = {str(d): [str(n) for n in nets][:6] for d, nets in (got.get("near") or {}).items()
                if isinstance(nets, list)} if isinstance(got.get("near"), dict) else {}
        data[device] = {"bond": 1 if got.get("bond") else 0, "addrs": addrs, "near": near, "t": time.time()}
        store.save(_path(), data)


def links():
    return store.load(_path(), {})


def can_bond(device):
    return bool((links().get(device) or {}).get("bond"))


def _ip(text):
    try:
        return ipaddress.IPv4Address(str(text))
    except ValueError:
        return None


# ---------------------------------------------------------------------- this machine's own

def describe():
    """This machine's part of /net/state."""
    near = {}
    members = ((state.network() or {}).get("plan") or {}).get("members", {})
    me = state.identity()["device"]
    for d in members:
        if d != me:
            nets = list(dict.fromkeys(w.net for w in direct(d) if w.net))
            if nets:
                near[d] = nets
    return {"bond": 1, "addrs": [[a.ip, a.kind] for a in discovery.adapters()], "near": near}


_bad = {}  # way -> when it didn't work


def failed(way):
    _bad[way] = time.monotonic()


def _works(way):
    return time.monotonic() - _bad.get(way, -60) > 8


def _pairs(theirs, kinds, port, adapters):
    """Every end here that's on the same network as one of its addresses, best kind first."""
    out = []
    for ad in adapters:
        net = ipaddress.ip_network(f"{ad.ip}/{ad.prefix}", strict=False)
        for a in theirs:
            ip = _ip(a)
            if ip and ip in net and a != ad.ip:
                kind = "cable" if "cable" in (ad.kind, kinds.get(a)) else \
                    "wifi" if "wifi" in (ad.kind, kinds.get(a)) else ad.kind
                out.append(Way(ad.name, ad.ip, a, port, kind, str(net), None))
    return sorted(out, key=lambda w: RANK.get(w.kind, 3))


def direct(device):
    """The ways to DEVICE with nothing in between, best first. Each connection of this machine and
    each of the other's is used once: a second one over the same Wi-Fi brings nothing."""
    from . import peers
    said = links().get(device) or {}
    f = peers.found().get(device) or {}
    port = int(f.get("port") or protocol.PORT)
    kinds = {a: k for a, k in said.get("addrs") or []}
    # (an address it has now, by its own word, before old ones it was once found at)
    theirs = list(dict.fromkeys(list(kinds) + ([] if kinds and time.time() - said.get("t", 0) < FRESH
                                               else list(f.get("addresses") or []))))
    pairs = _pairs(theirs, kinds, port, discovery.adapters())
    out, used = [], set()
    for way in pairs:
        if not _works(way) or ("mine", way.iface) in used or ("theirs", way.host) in used:
            continue
        used |= {("mine", way.iface), ("theirs", way.host)}
        out.append(way)
    if not pairs:  # (behind a router, or this machine's connections can't be read)
        out = [Way("", "", h, p, "", "", None) for h, p in peers.targets(device)][:1]
    return out


def nearest_first(targets):
    """[(host, port)] with the ones on a network of this machine first; a cable's address of a
    cable that doesn't end here is left out (it would only cost time)."""
    nets = [ipaddress.ip_network(f"{a.ip}/{a.prefix}", strict=False) for a in discovery.adapters()]
    near, far = [], []
    for host, port in targets:
        ip = _ip(host)
        if ip and any(ip in n for n in nets):
            near.append((host, port))
        elif not (ip and ip.is_link_local):
            far.append((host, port))
    return near + far


def also_at(device, port):
    """Its addresses on networks of this machine that it told itself (a cable's, that discovery
    didn't notice)."""
    adapters = discovery.adapters()
    return [(w.host, port) for w in _pairs([a for a, _ in (links().get(device) or {}).get("addrs") or []], {},
                                           port, adapters)]


def through(device):
    """The ways to DEVICE through another member that has a connection to it this machine isn't on."""
    out = []
    now, me = time.time(), state.identity()["device"]
    members = ((state.network() or {}).get("plan") or {}).get("members", {})
    mine = {str(ipaddress.ip_network(f"{a.ip}/{a.prefix}", strict=False)) for a in discovery.adapters()}
    for r, said in links().items():
        if r in (me, device) or r not in members or now - said.get("t", 0) > FRESH:
            continue
        for net in (said.get("near") or {}).get(device) or []:
            if net in mine and not net.startswith("169.254."):  # (that's a cable's: each has its own)
                continue
            out += [w._replace(net=net, via=(r, w), port=0, host=device) for w in direct(r)]
    return [w for w in out if _works(w)]


def all_ways(device):
    return direct(device) + through(device)


def gone(way):
    """Is this machine's end of that way unplugged (or on another network now)?"""
    first = way.via[1] if way.via else way
    return bool(first.iface) and not any(a.name == first.iface and a.ip == first.address
                                         for a in discovery.adapters())


def text(device):
    """"USB cable + Wi-Fi" when files to DEVICE use more than one way or a cable, else ""."""
    if not can_bond(device):
        return ""
    ways = all_ways(device)
    if len(ways) < 2 and not any(w.kind == "cable" for w in ways):
        return ""
    return " + ".join(dict.fromkeys(w.label() for w in ways))


# ---------------------------------------------------------------------- connecting

def connect_tcp(way, timeout):
    """A connection out of exactly that way's end (two may lead to the same network)."""
    if not way.iface:
        return socket.create_connection((way.host, way.port), timeout)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        bound = False
        if hasattr(socket, "SO_BINDTODEVICE"):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, way.iface.encode())
                bound = True
            except OSError:
                pass  # (an old kernel wants root for it)
        if not bound:
            s.bind((way.address, 0))
        s.connect((way.host, way.port))
        return s
    except BaseException:
        s.close()
        raise


def dial(device, way, timeout=15):
    """An encrypted connection to DEVICE's service over WAY (its certificate is checked, also
    when it goes through another machine)."""
    from . import bond, peers
    if not way.via:
        raw = connect_tcp(way, 3)
    else:
        middle, first = way.via
        outer = dial(middle, first)
        try:
            outer.sendall(f"POST /relay/{device} HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-relay\r\n"
                          f"Connection: Upgrade\r\nX-Net: {way.net}\r\nContent-Length: 0\r\n\r\n".encode())
            status, _ = bond.read_head(outer)
        except BaseException:
            outer.close()
            raise
        if status != 101:
            outer.close()
            raise OSError(f"{peers.name_of(middle)} can't pass it on ({status})")
        raw, end = socket.socketpair()
        threading.Thread(target=bond.pump, args=(outer, end), daemon=True).start()
    raw.settimeout(timeout)
    conn = peers.Connection(way.host, way.port, peers._context(), expect=device, timeout=timeout, raw=raw)
    try:
        conn.connect()
    except BaseException:
        raw.close()
        raise
    sock, conn.sock = conn.sock, None
    return sock
