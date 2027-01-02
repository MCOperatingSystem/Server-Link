# SPDX-License-Identifier: GPL-3.0-or-later
"""Everything one machine knows, in files the window and the background service share
(same user, so neither needs the other running):

  identity.json   this machine's key (and its certificate while not in a network)
  network.json    the network: its certificate, this machine's certificate, the plan signed
                  by the admin (and, on the admin's machine only, the network's key and code)
  settings.json   the person's choices (auto-accept)
  setup.json      this machine's inside setup: what its channels are plugged into, which
                  parts are locked, and what it did with the admin's suggestions
  local-token     the secret this machine's own apps show to plug into channels

The plan (signed by the admin):
  {"network": {"id", "name"}, "version", "admin": DEVICE, "deleted": false,
   "members": {DEVICE: {"name", "kind", "x", "y"}},
   "channels": {ID: {"type", "a": DEVICE, "b": DEVICE, "both": bool, "name"}},
   "suggestions": {DEVICE: {"id", "setup"}}}
A channel goes from a to b, or both ways when "both". The admin makes channels and may
suggest any machine's inside setup; the machine decides: a server takes suggestions by
itself, a computer with auto-accept on takes them at once (and can change them after),
otherwise the person accepts, declines or just looks. Locked parts are never touched."""

import hashlib
import os
import secrets
import socket
import threading

from .. import crypto, paths, protocol, store
from . import setup as setups

DEFAULT_SETTINGS = {"auto_accept": True, "messenger": True, "nas": False, "nas_folder": "", "nas_limit_gb": 0, "ai": False,
                    "calls": True, "compute": None}  # (compute: None = not asked yet, 0 = no, else the most cores others may use)


def _p(name):
    return os.path.join(paths.state(), name)


def tls_folder():
    return _p("tls")


def nice_hostname():
    name = os.environ.get("SERVER_LINK_NAME") or socket.gethostname().split(".")[0] or "Computer"
    return name[:1].upper() + name[1:]


# ------------------------------------------------------------------ this machine

def identity():
    """{"key", "cert", "device"} of this machine, made the first time."""
    path = _p("identity.json")

    def read():
        ident = store.load(path, {})
        return ident if ident.get("key") else None

    def write(new):
        key = crypto.new_key()
        store.save(new, {"key": crypto.key_pem(key), "cert": crypto.cert_pem(crypto.self_signed(key)),
                         "device": crypto.device_id(key.public_key())}, private=True)

    return read() or store.first(path, read, write)


def kind():
    return "server" if paths.is_server() else "pc"


def settings():
    s = dict(DEFAULT_SETTINGS)
    s.update({k: v for k, v in store.load(_p("settings.json"), {}).items() if k in s})
    if kind() == "server":
        s["auto_accept"] = True  # (the admin decides for a server)
    return s


def save_settings(new):
    mine = store.load(_p("settings.json"), {})
    mine.update({k: v for k, v in new.items() if k in DEFAULT_SETTINGS})
    store.save(_p("settings.json"), mine)


def local_token():
    """What this machine's own apps show to plug into channels (only this user can read it)."""
    path = _p("local-token")

    def read():
        try:
            with open(path) as f:
                return f.read().strip()
        except OSError:
            return ""

    return read() or store.first(path, read, lambda new: store.save_text(new, secrets.token_hex(24), private=True))


# ------------------------------------------------------------------ the network

def network():
    """{"ca", "cert", "plan", "signature", ["ca_key", "code"]} or None when not in one."""
    net = store.load(_p("network.json"), {})
    return net if net.get("plan") and net.get("ca") and net.get("cert") else None


_PLAN_RLOCK = threading.RLock()
_plan_depth = threading.local()


class plan_lock:
    """Held while changing the plan (the service's threads and the window all change it): no
    change is lost to another one made at the same moment."""

    def __enter__(self):
        _PLAN_RLOCK.acquire()
        depth = getattr(_plan_depth, "n", 0)
        if depth == 0:
            from .. import osdep
            _plan_depth.held = osdep.hold_lock(_p("plan.lock"), wait=15)
        _plan_depth.n = depth + 1
        return self

    def __exit__(self, *exc):
        _plan_depth.n -= 1
        if _plan_depth.n == 0 and getattr(_plan_depth, "held", None):
            _plan_depth.held.close()
            _plan_depth.held = None
        _PLAN_RLOCK.release()


def other_networks():
    """{network id: slot} of this computer's other networks."""
    out = {}
    for s in paths.slots():
        if s == paths.slot():
            continue
        plan = (store.load(os.path.join(paths.slot_folder(s), "network.json"), {}) or {}).get("plan") or {}
        if plan.get("network", {}).get("id"):
            out[plan["network"]["id"]] = s
    return out


def save_network(net):
    store.save(_p("network.json"), net, private=True)


def leave():
    for name in ("network.json",):
        try:
            os.remove(_p(name))
        except OSError:
            pass
    if paths.slot():  # (one of this computer's other networks: its folder goes too)
        from . import share
        share.remove_slot(paths.slot())


def network_stamp():
    return store.mtime(_p("network.json"))


def stamps():
    return tuple(store.mtime(_p(n)) for n in ("network.json", "settings.json", "setup.json"))


def admins(plan):
    """The machines that may change the network: its creator and whoever the creator made admin."""
    grant = (plan.get("admins_grant") or {})
    members = plan.get("members", {})
    return [plan.get("admin")] + [d for d in grant.get("admins", []) if d != plan.get("admin") and d in members]


def is_admin(net=None):
    net = net or network()
    return bool(net and net.get("ca_key") and identity()["device"] in admins(net["plan"]))


def has_code(net=None):
    """An admin that knows the network's newest code (and can let new machines in)."""
    net = net or network()
    return bool(is_admin(net) and net.get("code") and
                int(net.get("code_n", 0)) >= int(net["plan"].get("code_n", 0)))


def is_creator(net=None):
    net = net or network()
    return bool(net and net["plan"].get("admin") == identity()["device"])


def _grant_body(plan, grant):
    return {"network": plan["network"]["id"], "admins": list(grant.get("admins", [])), "n": int(grant.get("n", 0))}


def make_grant(net, admin_list):
    """(creator) The list of admins, signed with the creator's own key."""
    old = net["plan"].get("admins_grant") or {}
    grant = {"admins": sorted(set(admin_list) - {net["plan"]["admin"]}), "n": int(old.get("n", 0)) + 1}
    grant["sig"] = crypto.sign(crypto.load_key(identity()["key"]), _grant_body(net["plan"], grant))
    return grant


def _member_key(plans, device):
    for plan in plans:
        pem = (plan.get("members", {}).get(device) or {}).get("key")
        if pem:
            try:
                pub = crypto.load_public(pem)
            except ValueError:
                continue
            if crypto.device_id(pub) == device:
                return pub
    return None


def _grant_ok(cur, new):
    """The new plan's admin list is the old one, or a newer one the creator signed."""
    g_old, g_new = cur.get("admins_grant") or {}, new.get("admins_grant") or {}
    if _grant_body(cur, g_old) == _grant_body(new, g_new) and g_old.get("sig") == g_new.get("sig"):
        return True
    if not g_new or int(g_new.get("n", 0)) <= int(g_old.get("n", 0)):
        return False
    root = _member_key([cur, new], cur.get("admin"))
    return bool(root) and crypto.verify_key(root, _grant_body(new, g_new), g_new.get("sig", ""))


def _signer_ok(cur, new):
    """In a network with more than one admin every plan names who made it, signed with their key."""
    if not (cur.get("admins_grant") or new.get("admins_grant")):
        return True  # (only the creator can sign: the network key is only theirs)
    if new.get("admin") != cur.get("admin") or not _grant_ok(cur, new):
        return False
    signer = (new.get("signer") or {})
    who = signer.get("device")
    leaving = who in admins(cur) and who not in new.get("members", {})  # (an admin's own leaving)
    if who not in admins(new) and not leaving:
        return False
    key = _member_key([cur, new], who)
    body = dict(new, signer={"device": who})
    return bool(key) and crypto.verify_key(key, body, signer.get("sig", ""))


def create(name):
    """A new network with this machine as its admin."""
    if network():
        raise RuntimeError("This computer is already in a network. Leave it (or delete it) first.")
    ident = identity()
    ca_key, ca_cert = crypto.new_ca(name)
    did, cert = crypto.issue(ca_key, ca_cert, crypto.public_pem(crypto.load_key(ident["key"])))
    # (MCOS Messenger is on from the start: chats between everyone who joins)
    plan = {"network": {"id": secrets.token_hex(8), "name": name[:60], "messenger": True}, "version": 1, "admin": did,
            "deleted": False, "members": {did: {"name": nice_hostname(), "kind": kind(), "x": 0, "y": 0,
                                                "key": crypto.public_pem(crypto.load_key(ident["key"]))}},
            "channels": {}, "suggestions": {}}
    net = {"ca": crypto.cert_pem(ca_cert), "cert": crypto.cert_pem(cert), "ca_key": crypto.key_pem(ca_key),
           "code": protocol.new_code(), "plan": plan}
    net["signature"] = crypto.sign(ca_key, plan)
    save_network(net)
    return net


def sign_plan(net, plan):
    """The admin's change: a new version of the plan, signed (the service passes it on)."""
    plan = dict(plan)
    plan["version"] = int(net["plan"].get("version", 0)) + 1
    if plan.get("admins_grant") or net["plan"].get("admins_grant"):
        me = identity()["device"]
        plan["signer"] = {"device": me}
        plan["signer"]["sig"] = crypto.sign(crypto.load_key(identity()["key"]), dict(plan, signer={"device": me}))
    net = dict(net, plan=plan, signature=crypto.sign(crypto.load_key(net["ca_key"]), plan))
    save_network(net)
    return net


def plan_ok(net, plan, signature):
    return crypto.verify(crypto.load_cert(net["ca"]), plan, signature)


def unique_name(plan, name, device=None):
    """NAME, or "NAME 2", "NAME 3"… when another machine of the plan is already called that
    (two laptops called "archlinux" would be hard to tell apart)."""
    name = (name or "").strip()[:56] or "A computer"
    taken = {(m.get("name") or "").lower() for d, m in plan.get("members", {}).items() if d != device}
    out, n = name, 2
    while out.lower() in taken:
        out, n = f"{name} {n}", n + 1
    return out


def plan_order(plan, signature):
    """Which of two plans wins: the one with the creator's newest admin list (so an admin who
    was taken out can't win with changes made after that, while away), then the higher
    version; two admins' changes made at the same moment are settled the same way on every
    machine, by their signatures."""
    return (int((plan.get("admins_grant") or {}).get("n", 0)), int(plan.get("version", 0)),
            hashlib.sha256(str(signature).encode()).hexdigest()[:16])


def order_of(got):
    """A plan order another machine told (older versions sent [version, hash])."""
    o = list(got.get("order") or [got.get("version", 0), ""])
    if len(o) == 2:
        o = [0] + o
    return (int(o[0]), int(o[1]), str(o[2]))


def adopt(plan, signature):
    """A newer plan from another member (signed by an admin). True when taken."""
    with plan_lock():
        return _adopt(plan, signature)


def _adopt(plan, signature):
    net = network()
    if not net or plan.get("network", {}).get("id") != net["plan"]["network"]["id"]:
        return False
    if plan_order(plan, signature) <= plan_order(net["plan"], net.get("signature", "")):
        return False
    if not plan_ok(net, plan, signature) or not _signer_ok(net["plan"], plan):
        return False
    if plan.get("deleted") or identity()["device"] not in plan.get("members", {}):
        leave()  # (the network was deleted, or this machine was removed from it)
        return True
    net["plan"], net["signature"] = plan, signature
    if net.get("ca_key") and identity()["device"] not in admins(plan):
        net.pop("ca_key", None)  # (no longer an admin: the network's keys go)
        net.pop("code", None)
    save_network(net)
    return True


# ------------------------------------------------------------------ channels

def channel(cid, net=None):
    net = net or network()
    return ((net or {}).get("plan") or {}).get("channels", {}).get(cid)


def may_send(device, cid, net=None):
    """True when DEVICE may send into channel CID (and to whom)."""
    ch = channel(cid, net)
    if not ch:
        return None
    if device == ch["a"]:
        return ch["b"]
    if device == ch["b"] and ch.get("both"):
        return ch["a"]
    return None


def my_channels(net=None):
    """{ID: channel + "other", "send", "receive"} of the channels that touch this machine."""
    net = net or network()
    return channels_for(((net or {}).get("plan") or {}), identity()["device"])


def channels_for(plan, me):
    """The same for any machine of the plan."""
    out = {}
    for cid, ch in plan.get("channels", {}).items():
        if not me or me not in (ch["a"], ch["b"]):
            continue
        mine_a = me == ch["a"]
        out[cid] = dict(ch, other=ch["b"] if mine_a else ch["a"],
                        send=mine_a or bool(ch.get("both")), receive=(not mine_a) or bool(ch.get("both")))
    return out


def channel_label(ch, plan=None):
    t = protocol.CHANNEL_TYPES.get(ch.get("type"), {}).get("label", ch.get("type"))
    return (ch.get("name") or t)


# ------------------------------------------------------------------ the inside setup

def setup_state():
    """{"setup", "locks": [node ids], "answered": {suggestion id: "applied"|"declined"},
    "applied": suggestion id or None}"""
    st = store.load(_p("setup.json"), {})
    st.setdefault("setup", setups.empty())
    st.setdefault("locks", [])
    st.setdefault("answered", {})
    st.setdefault("applied", None)
    return st


def save_setup_state(st):
    store.save(_p("setup.json"), st)


def allowed_commands():
    """Commands the person at this machine typed into Run command nodes themselves."""
    return store.load(_p("allowed-commands.json"), [])


def command_allowed(cmd):
    return kind() == "server" or cmd in allowed_commands()


def allow_command(cmd):
    cmds = allowed_commands()
    if cmd and cmd not in cmds:
        store.save(_p("allowed-commands.json"), (cmds + [cmd])[-200:])


def save_setup(setup=None, locks=None):
    """The person changed their own setup (or locks). Commands they typed into Run command
    nodes count as allowed; ones that came in a suggestion wait for them."""
    st = setup_state()
    if setup is not None:
        old = {nid: n["props"].get("command") for nid, n in st["setup"]["nodes"].items() if n["type"] == "runcmd"}
        st["setup"] = setups.clean(setup)
        for nid, n in st["setup"]["nodes"].items():
            cmd = (n["props"].get("command") or "").strip()
            if n["type"] == "runcmd" and cmd and old.get(nid) != n["props"].get("command"):
                allow_command(cmd)
    if locks is not None:
        st["locks"] = sorted(set(locks))
    save_setup_state(st)


def suggestion(net=None):
    """The admin's suggestion for this machine, or None."""
    net = net or network()
    return ((net or {}).get("plan") or {}).get("suggestions", {}).get(identity()["device"])


def suggestion_state(net=None):
    """"none", "applied", "declined" or "waiting" (for the person's answer)."""
    sug = suggestion(net)
    if not sug:
        return "none"
    return setup_state()["answered"].get(sug["id"], "waiting")


def answer_suggestion(yes, net=None):
    sug = suggestion(net)
    if not sug:
        return False
    st = setup_state()
    if yes:
        types = {c: ch["type"] for c, ch in ((net or network() or {}).get("plan") or {}).get("channels", {}).items()}
        st["setup"] = setups.merge(st["setup"], sug["setup"], st["locks"], types)
        st["applied"] = sug["id"]
    st["answered"][sug["id"]] = "applied" if yes else "declined"
    save_setup_state(st)
    return True


def auto_apply(net=None):
    """Servers and machines with auto-accept on take a new suggestion by themselves."""
    if suggestion_state(net) == "waiting" and settings()["auto_accept"]:
        return answer_suggestion(True, net)
    return False


def describe_setup():
    """What the admin may see of this machine's inside."""
    st = setup_state()
    return {"setup": st["setup"], "locks": st["locks"], "suggestion": suggestion_state(),
            "auto_accept": settings()["auto_accept"], "kind": kind()}
