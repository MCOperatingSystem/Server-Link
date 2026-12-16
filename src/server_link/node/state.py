# SPDX-License-Identifier: GPL-3.0-or-later
"""Everything one machine knows, in files the window and the background service share
(same user, so neither needs the other running):

  identity.json   this machine's key (and its certificate while not in a network)
  network.json    the network: its certificate, this machine's certificate, the plan signed
                  by the admin (and, on the admin's machine only, the network's key and code)
  settings.json   what the person at this machine allows (their veto and limits)
  approvals.json  this machine's answer to each wire that ends at it
  ports.json      which local port shows which machine's folders

The plan (signed by the admin):
  {"network": {"id", "name"}, "version", "admin": DEVICE, "deleted": false,
   "members": {DEVICE: {"name", "kind", "x", "y"}},
   "links": {ID: {"from": DEVICE, "to": DEVICE, "service", "options"}},
   "managed": {DEVICE: SETTINGS}}          (servers: their settings, set by the admin)
A wire goes one way: "from" may use that service on "to". Only the admin adds or widens
wires; the person at "to" can only refuse them or limit them on their own machine."""

import hashlib
import os
import secrets
import socket
import time

from .. import crypto, paths, protocol, store

DEFAULT_SETTINGS = {"auto_accept": True,
                    "allow": {s: True for s in protocol.SERVICES},
                    "inbox_limit_gb": 20,
                    "folders": [],
                    "ai_from": None}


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
    ident = store.load(_p("identity.json"), {})
    if not ident.get("key"):
        key = crypto.new_key()
        ident = {"key": crypto.key_pem(key), "cert": crypto.cert_pem(crypto.self_signed(key)),
                 "device": crypto.device_id(key.public_key())}
        store.save(_p("identity.json"), ident, private=True)
    return ident


def kind():
    return "server" if paths.is_server() else "pc"


def settings():
    """What this machine allows. A server's come from the network admin."""
    s = dict(DEFAULT_SETTINGS)
    s["allow"] = dict(DEFAULT_SETTINGS["allow"])
    s["folders"] = [{"name": "Shared", "path": os.path.join(os.path.expanduser("~"), "Shared")}]
    mine = store.load(_p("settings.json"), {})
    s.update({k: v for k, v in mine.items() if k in s})
    if kind() == "server":
        net = network()
        managed = ((net or {}).get("plan") or {}).get("managed", {}).get(identity()["device"]) or {}
        local_only = {k: s[k] for k in ("ai_from",)}
        s.update({k: v for k, v in managed.items() if k in s})
        s.update(local_only)
        s["auto_accept"] = True  # (the admin decides for a server)
    s["allow"] = {k: bool(s.get("allow", {}).get(k, True)) for k in protocol.SERVICES}
    return s


def save_settings(new):
    mine = store.load(_p("settings.json"), {})
    mine.update({k: v for k, v in new.items() if k in DEFAULT_SETTINGS})
    store.save(_p("settings.json"), mine)


def folders(s=None):
    """{name: folder} this machine shares (the default one is made when missing)."""
    s = s or settings()
    out = {}
    default = os.path.join(os.path.expanduser("~"), "Shared")
    for f in s.get("folders") or []:
        name, path = (f.get("name") or "").strip(), os.path.expanduser(f.get("path") or "")
        if not name or not path or "/" in name:
            continue
        if path == default:
            os.makedirs(path, exist_ok=True)
        out[name] = path
    return out


# ------------------------------------------------------------------ the network

def network():
    """{"ca", "cert", "plan", "signature", ["ca_key", "code"]} or None when not in one."""
    net = store.load(_p("network.json"), {})
    return net if net.get("plan") and net.get("ca") and net.get("cert") else None


def save_network(net):
    store.save(_p("network.json"), net, private=True)


def leave():
    for name in ("network.json", "approvals.json", "ports.json"):
        try:
            os.remove(_p(name))
        except OSError:
            pass


def network_stamp():
    return store.mtime(_p("network.json"))


def stamps():
    return tuple(store.mtime(_p(n)) for n in ("network.json", "settings.json", "approvals.json"))


def is_admin(net=None):
    net = net or network()
    return bool(net and net.get("ca_key") and net["plan"].get("admin") == identity()["device"])


def create(name):
    """A new network with this machine as its admin."""
    ident = identity()
    ca_key, ca_cert = crypto.new_ca(name)
    did, cert = crypto.issue(ca_key, ca_cert, crypto.public_pem(crypto.load_key(ident["key"])))
    plan = {"network": {"id": secrets.token_hex(8), "name": name[:60]}, "version": 1, "admin": did,
            "deleted": False, "members": {did: {"name": nice_hostname(), "kind": kind(), "x": 0, "y": 0}},
            "links": {}, "managed": {}}
    net = {"ca": crypto.cert_pem(ca_cert), "cert": crypto.cert_pem(cert), "ca_key": crypto.key_pem(ca_key),
           "code": protocol.new_code(), "plan": plan}
    net["signature"] = crypto.sign(ca_key, plan)
    save_network(net)
    return net


def sign_plan(net, plan):
    """The admin's change: a new version of the plan, signed (the service passes it on)."""
    plan = dict(plan)
    plan["version"] = int(net["plan"].get("version", 0)) + 1
    net = dict(net, plan=plan, signature=crypto.sign(crypto.load_key(net["ca_key"]), plan))
    save_network(net)
    return net


def plan_ok(net, plan, signature):
    return crypto.verify(crypto.load_cert(net["ca"]), plan, signature)


def adopt(plan, signature):
    """A newer plan from another member (signed by the admin). True when taken."""
    net = network()
    if not net or plan.get("network", {}).get("id") != net["plan"]["network"]["id"]:
        return False
    if int(plan.get("version", 0)) <= int(net["plan"].get("version", 0)):
        return False
    if not plan_ok(net, plan, signature):
        return False
    if plan.get("deleted") or identity()["device"] not in plan.get("members", {}):
        leave()  # (the network was deleted, or this machine was removed from it)
        return True
    net["plan"], net["signature"] = plan, signature
    save_network(net)
    return True


# ------------------------------------------------------------------ wires and approvals

def link_hash(link):
    rules = [{k: r.get(k) for k in ("type", "options")} for r in link.get("rules") or []]
    data = {k: link.get(k) for k in ("from", "to", "service", "options")}
    data["rules"] = rules
    return hashlib.sha256(crypto.canonical(data)).hexdigest()[:16]


def rules_of(link, kind_=None):
    return [r for r in link.get("rules") or [] if not kind_ or r.get("type") == kind_]


def effective_options(link):
    """The wire's options after its rules (rules only narrow)."""
    opts = dict(protocol.SERVICES[link["service"]]["options"], **(link.get("options") or {}))
    if rules_of(link, "readonly"):
        if link["service"] == "files":
            opts["send"] = False
            if opts.get("browse") == "write":
                opts["browse"] = "read"
        if link["service"] == "minecraft":
            opts["control"] = False
    return opts


def size_limit(link):
    """Bytes this sender may have here (its Size limit rules), or None."""
    gbs = [float((r.get("options") or {}).get("gb") or 0) for r in rules_of(link, "size")]
    return int(min(gbs) * 1024 ** 3) if gbs else None


def rules_ok(link, now=None):
    """(True, "") when the wire's time rules let it work right now, else (False, why)."""
    now = time.localtime(now)
    for r in link.get("rules") or []:
        o = r.get("options") or {}
        if r.get("type") == "expires" and o.get("date"):
            if time.strftime("%Y-%m-%d", now) > str(o["date"]):
                return False, f"This permission ended on {o['date']}."
        if r.get("type") == "time":
            days = o.get("days") or list(range(7))
            hm = time.strftime("%H:%M", now)
            start, end = str(o.get("start") or "00:00"), str(o.get("end") or "24:00")
            inside = start <= hm < end if start <= end else (hm >= start or hm < end)
            if now.tm_wday not in days or not inside:
                return False, f"This only works {_days(days)} between {start} and {end}."
    return True, ""


def _days(days):
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    return "every day" if len(days) == 7 else "on " + ", ".join(names[d] for d in sorted(days))


def approvals():
    return store.load(_p("approvals.json"), {})


def answer(link_id, approved):
    """The person at this machine approves or refuses a wire that ends here."""
    net = network()
    link = (net or {}).get("plan", {}).get("links", {}).get(link_id)
    if not link:
        return
    a = approvals()
    a[link_id] = {"hash": link_hash(link), "state": "approved" if approved else "refused", "time": time.time()}
    store.save(_p("approvals.json"), a)


def link_state(link_id, link, s=None, a=None, me=None):
    """At the machine the wire ends at: "approved", "waiting", "refused" or "blocked"
    (this machine doesn't share that at all)."""
    s = s or settings()
    me = me or identity()["device"]
    if link.get("to") != me:
        return None
    if not s["allow"].get(link["service"], True):
        return "blocked"
    if link["service"] == "vm" and kind() != "server":
        return "blocked"
    a = approvals() if a is None else a
    mine = a.get(link_id)
    ask = bool(rules_of(link, "ask")) and kind() != "server"
    if mine and mine.get("hash") == link_hash(link) and not (ask and mine.get("auto")):
        return mine["state"]
    return "approved" if s["auto_accept"] and not ask else "waiting"


def record_auto():
    """Wires this machine took by itself (auto-accept) are written down as approved, so
    turning auto-accept off later doesn't take back what was already allowed."""
    net = network()
    if not net:
        return
    s = settings()
    if not s["auto_accept"]:
        return
    a, me, changed = approvals(), identity()["device"], False
    for lid, link in net["plan"]["links"].items():
        if link.get("to") == me and link_state(lid, link, s, a, me) == "approved":
            if (a.get(lid) or {}).get("hash") != link_hash(link):
                a[lid] = {"hash": link_hash(link), "state": "approved", "time": time.time(), "auto": True}
                changed = True
    for lid in [k for k in a if k not in net["plan"]["links"]]:
        a.pop(lid)
        changed = True
    if changed:
        store.save(_p("approvals.json"), a)


def my_states():
    net = network()
    if not net:
        return {}
    s, a, me = settings(), approvals(), identity()["device"]
    return {lid: link_state(lid, link, s, a, me) for lid, link in net["plan"]["links"].items()
            if link.get("to") == me}


def allowed(from_device, service, now=None):
    """The approved wire that lets from_device use service on this machine right now
    (its rules allowing), or None."""
    net = network()
    if not net:
        return None
    s, a, me = settings(), approvals(), identity()["device"]
    for lid, link in net["plan"]["links"].items():
        if link.get("from") == from_device and link.get("to") == me and link.get("service") == service:
            if link_state(lid, link, s, a, me) == "approved" and rules_ok(link, now)[0]:
                return link
    return None


def why_not(from_device, service):
    """Plain words for why from_device can't use service here right now."""
    net = network()
    me = identity()["device"]
    for lid, link in (net or {}).get("plan", {}).get("links", {}).items():
        if link.get("from") == from_device and link.get("to") == me and link.get("service") == service:
            st = link_state(lid, link)
            if st == "waiting":
                return "This machine's person hasn't said yes to that yet."
            if st == "refused":
                return "This machine's person said no to that."
            if st == "blocked":
                return "This machine doesn't share that."
            ok, why = rules_ok(link)
            if not ok:
                return why
    return None


def usable(service):
    """{device: link} of the machines this one may use service on (wires from here)."""
    net = network()
    if not net:
        return {}
    me = identity()["device"]
    return {link["to"]: link for link in net["plan"]["links"].values()
            if link.get("from") == me and link.get("service") == service}


# ------------------------------------------------------------------ local ports for other machines' folders

def ports():
    """{device: port} for every machine whose folders this one may open (stable)."""
    saved = store.load(_p("ports.json"), {})
    want = usable("files")
    changed = False
    for did in list(saved):
        if did not in want:
            saved.pop(did)
            changed = True
    for did in want:
        if did not in saved:
            port = protocol.FILES_FIRST_PORT
            while port in saved.values():
                port += 1
            saved[did] = port
            changed = True
    if changed:
        store.save(_p("ports.json"), saved)
    return saved


def inbox_used():
    total = 0
    for root, _dirs, files in os.walk(paths.received()):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


# ------------------------------------------------------------------ text messages

def messages():
    return store.load(_p("messages.json"), [])


def add_message(other, text, sent):
    """Keeps the last 2000 messages ({"with", "text", "sent", "time"})."""
    m = messages()
    m.append({"with": other, "text": text, "sent": bool(sent), "time": time.time()})
    store.save(_p("messages.json"), m[-2000:])
