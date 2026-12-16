# SPDX-License-Identifier: GPL-3.0-or-later
"""Joining with the code while no admin is on.

An admin keeps a few free places in the network: members already signed in by the admin
(marked "spare" in the plan, shown nowhere), each with its key and certificate locked with
the network code (scrypt + AES-256-GCM) and kept in the plan, so every member has them. A
machine with the code that finds no admin asks any member for them, unlocks one and is in
the network as that place. It says its name and kind (in /net/state "claim"); the next admin
that's on gives the place that name and makes a new free place. Without the code the boxes
are useless; with it, a machine could join anyway. A new code locks new places."""

import base64
import json
import os
import secrets
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .. import crypto, paths, protocol, store
from . import state

KEEP = 3  # (free places at once)
NAME = "Free place"


def _key(code, salt):
    return Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(protocol.normalize_code(code).encode())


def lock(code, data):
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    box = AESGCM(_key(code, salt)).encrypt(nonce, json.dumps(data).encode(), b"server-link-spare")
    return {"salt": base64.b64encode(salt).decode(), "box": base64.b64encode(nonce + box).decode()}


def unlock(code, spare):
    """The place's {"key", "public", "cert"}, or None when the code doesn't open it."""
    try:
        salt = base64.b64decode(spare["salt"])
        raw = base64.b64decode(spare["box"])
        data = AESGCM(_key(code, salt)).decrypt(raw[:12], raw[12:], b"server-link-spare")
        out = json.loads(data)
        return out if isinstance(out, dict) else None
    except Exception:  # noqa: BLE001 - wrong code, or garbled
        return None


def spares_of(plan):
    s = plan.get("network", {}).get("spares")
    return s if isinstance(s, list) else []


def is_spare(member):
    return bool(member.get("spare"))


# ---------------------------------------------------------------------- the admin's service

def keep():
    """In an admin's service: places taken get their machine's name; there are always a few
    free places, locked with the current code. True when the plan changed."""
    net = state.network()
    if not net or not state.is_admin(net) or not state.has_code(net) or net["plan"].get("deleted"):
        return False
    plan = net["plan"]
    claims = _claims()
    code = net["code"]
    taken = {d: c for d, c in claims.items() if is_spare(plan["members"].get(d, {}))}
    spares = spares_of(plan)
    good = [s for s in spares if s.get("device") in plan["members"] and s.get("device") not in taken]
    good = [s for s in good if _opens(code, s)]
    if not taken and len(good) == KEEP and len(good) == len(spares):
        return False
    from . import admin
    fresh = [_new_place(net, code) for _ in range(max(0, KEEP - len(good)))]  # (slow: before the change)

    def fn(p):
        for d, c in taken.items():
            m = p["members"].get(d)
            if m and is_spare(m):
                m.pop("spare", None)
                m["name"] = state.unique_name(p, str(c.get("name") or "New machine")[:60], d)
                m["kind"] = c.get("kind") if c.get("kind") in protocol.KINDS else "pc"
        ids = {s["device"] for s in good}
        for d, m in list(p["members"].items()):  # (places locked with an old code)
            if is_spare(m) and d not in ids and d not in taken:
                del p["members"][d]
                for cid in [c for c, ch in p.get("channels", {}).items() if d in (ch.get("a"), ch.get("b"))]:
                    del p["channels"][cid]
        new = [dict(s) for s in good]
        for box, member in fresh:
            n = len(p["members"])
            p["members"][box["device"]] = dict(member, x=420 * (n % 3), y=280 * (n // 3))
            new.append(box)
        p.setdefault("network", {})["spares"] = new
        from . import messenger
        if messenger.on_for_network(p):
            messenger.apply(p)  # (a machine taking a place can message everyone at once)
    admin._change(fn, catch=False)
    return True


_opened = {}


def _opens(code, spare):
    k = (code, spare.get("box"))
    if k not in _opened:
        _opened[k] = unlock(code, spare) is not None
    return _opened[k]


def _new_place(net, code):
    """(the locked box, the member) of a new free place."""
    key = crypto.new_key()
    pub = crypto.public_pem(key)
    did, cert = crypto.issue(crypto.load_key(net["ca_key"]), crypto.load_cert(net["ca"]), pub)
    box = lock(code, {"key": crypto.key_pem(key), "public": pub, "cert": crypto.cert_pem(cert)})
    _opened[(code, box["box"])] = True
    return dict(box, device=did), {"name": NAME, "kind": "pc", "spare": True, "key": pub}


# ---------------------------------------------------------------------- what places were taken
# Each machine that took a place says so in /net/state; the others remember it here.

def _claims_path():
    return os.path.join(paths.state(), "spare-claims.json")


def _claims():
    return store.load(_claims_path(), {}) or {}


def seen(device, claim):
    if not isinstance(claim, dict) or not claim.get("name"):
        return
    data = _claims()
    new = {"name": str(claim["name"])[:60], "kind": str(claim.get("kind") or "pc")}
    if {k: data.get(device, {}).get(k) for k in new} != new:
        data[device] = dict(new, t=time.time())
        store.save(_claims_path(), data)


def claimed_name(device):
    return (_claims().get(device) or {}).get("name")


def my_claim():
    """What this machine says about itself while it's still a free place: {"name", "kind"}."""
    net = state.network()
    if not net:
        return None
    me = net["plan"]["members"].get(state.identity()["device"], {})
    if not is_spare(me):
        return None
    c = store.load(os.path.join(paths.state(), "my-claim.json"), {}) or {}
    return {"name": c.get("name") or state.nice_hostname(), "kind": state.kind()}


def shown_plan(plan):
    """The plan as the screens show it: no free places nobody took, nor their channels."""
    members = shown(plan)
    hidden = set(plan.get("members", {})) - set(members)
    chans = {c: ch for c, ch in plan.get("channels", {}).items() if not ({ch.get("a"), ch.get("b")} & hidden)}
    return dict(plan, members=members, channels=chans)


def shown(plan):
    """The members to show: free places only when a machine took one (with its name)."""
    me = state.identity()["device"]
    out = {}
    for d, m in plan.get("members", {}).items():
        if is_spare(m):
            if d == me:
                m = dict(m, name=(my_claim() or {}).get("name") or m.get("name"))
            elif claimed_name(d):
                m = dict(m, name=claimed_name(d))
            else:
                continue
        out[d] = m
    return out


# ---------------------------------------------------------------------- the machine joining

def take(host, port, code, name=None):
    """Joins by taking a free place from the member at host:port (no admin needed). The
    network's name."""
    from . import peers
    if state.network():
        raise peers.PeerError("This computer is already in a network. Leave it first.")
    status, answer, _fp = peers._post_open(host, port, "/net/spare", {})
    if status in (401, 404, 405):
        raise peers.PeerError("That machine's Server Link is older and can't let others in. Its admin's computer "
                              "has to be on, or update Server Link there.")
    if status != 200:
        raise peers.PeerError(answer.get("error") or "That machine can't let others in right now.")
    ca = answer.get("ca") or ""
    spares = answer.get("spares") or []
    if not spares:
        raise peers.PeerError("The network has no free places right now (its admin's computer makes them when "
                              "it's on). Ask again when the admin's computer is on.")
    got = None
    for s in spares:
        got = unlock(code, s)
        if got:
            break
    if not got:
        raise peers.PeerError("That network code isn't right. Check it with the network's admin.")
    try:
        if crypto.cert_device(got["cert"]) != crypto.device_id(crypto.load_key(got["key"]).public_key()):
            raise ValueError
        crypto.load_cert(ca).public_key().verify(*_sig_parts(got["cert"]))
    except Exception as e:  # noqa: BLE001
        raise peers.PeerError("That free place wasn't signed by the network. Nothing was joined.") from e
    did = crypto.cert_device(got["cert"])
    old = state.identity()
    ident = {"key": got["key"], "cert": crypto.cert_pem(crypto.self_signed(crypto.load_key(got["key"]))),
             "device": did}
    store.save(os.path.join(paths.state(), "identity.json"), ident, private=True)
    store.save(os.path.join(paths.state(), "my-claim.json"), {"name": name or state.nice_hostname()}, private=True)
    net = {"ca": ca, "cert": got["cert"], "plan": {}, "signature": ""}
    try:
        conn = peers.Connection(host, port, crypto.member_context(state.tls_folder(), got["cert"], got["key"], ca))
        conn.connect()
        conn.request("GET", "/net/plan")
        r = conn.getresponse()
        data = json.loads(r.read() or b"{}")
        conn.close()
        if r.status != 200 or not state.plan_ok(net, data.get("plan") or {}, data.get("signature") or ""):
            raise ValueError("plan")
    except Exception as e:  # noqa: BLE001
        store.save(os.path.join(paths.state(), "identity.json"), old, private=True)
        raise peers.PeerError("Couldn't get the network's plan from that machine. Nothing was joined.") from e
    net.update(plan=data["plan"], signature=data["signature"])
    return peers._joined(net, got["cert"])


def _sig_parts(cert_pem):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    c = crypto.load_cert(cert_pem)
    return c.signature, c.tbs_certificate_bytes, ec.ECDSA(hashes.SHA256())
