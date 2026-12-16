# SPDX-License-Identifier: GPL-3.0-or-later
"""Asking to join without the network code (on the same local network).

The machine asking sends its name and key to an admin (POST /net/ask, over the same
AES-256 connection as joining with the code) and gets a number. The admin's screen asks
"NAME wants to join: allow?" and shows the number too: when the numbers match, the
connection is the real one. Allowed, the admin signs the machine in like with the code;
the machine asking picks it up (POST /net/ask/answer). Asks are forgotten after 15 minutes."""

import json
import os
import secrets
import time

from .. import crypto, paths, protocol, store
from . import state

KEEP = 15 * 60
MOST = 12  # (waiting at once: more and new ones are turned away)


def _path():
    return os.path.join(paths.state(), "join-asks.json")


def _load():
    data = store.load(_path(), {}) or {}
    now = time.time()
    return {r: a for r, a in data.items() if isinstance(a, dict) and now - float(a.get("t", 0)) < KEEP}


def _save(data):
    store.save(_path(), data, private=True)


def new(name, kind, pub, nonce, fingerprint, address=""):
    """An ask arrived: {"rid", "check"}."""
    if len(nonce) < 16 or not pub.startswith("-----BEGIN PUBLIC KEY-----") or len(pub) > 4000:
        raise ValueError("That ask isn't complete.")
    data = _load()
    for rid, a in list(data.items()):
        if a.get("public_key") == pub and a.get("state") == "waiting":
            del data[rid]  # (asking again: the new one counts)
    if sum(1 for a in data.values() if a.get("state") == "waiting") >= MOST:
        raise OverflowError("Too many machines are asking to join right now. Try again in a few minutes.")
    rid = secrets.token_hex(16)
    check = protocol.ask_check(fingerprint, nonce, pub)
    data[rid] = {"name": str(name or "A machine")[:60], "kind": kind if kind in protocol.KINDS else "pc",
                 "public_key": pub, "nonce": nonce, "check": check, "address": address, "t": time.time(),
                 "state": "waiting"}
    _save(data)
    return {"rid": rid, "check": check}


def waiting():
    """{rid: ask} still waiting for an admin's answer here, oldest first."""
    return dict(sorted(((r, a) for r, a in _load().items() if a.get("state") == "waiting"), key=lambda kv: kv[1]["t"]))


def answer(rid, yes):
    """The admin's answer. Allowed: the machine is signed into the network now."""
    data = _load()
    a = data.get(rid)
    if not a or a.get("state") != "waiting":
        raise LookupError("That machine stopped asking (asks end after 15 minutes).")
    if yes:
        cert, net = admit(a["public_key"], a["name"], a["kind"])
        a["answer"] = {"ca": net["ca"], "cert": cert, "plan": net["plan"], "signature": net["signature"]}
    a["state"] = "allowed" if yes else "denied"
    a["t"] = time.time()  # (kept a while for the machine to pick up)
    _save(data)


def result(rid, nonce):
    """(status, answer) for the machine asking: 202 waiting, 403 no, 200 its network, 410 gone."""
    a = _load().get(str(rid or ""))
    if not a or not protocol.same(a.get("nonce", ""), str(nonce or "")):
        return 410, {"error": "The admin's computer forgot this ask (after 15 minutes, or it restarted). Ask again."}
    if a["state"] == "waiting":
        return 202, {"waiting": True, "check": a["check"]}
    if a["state"] == "denied":
        return 403, {"error": "The network's admin said no."}
    return 200, a["answer"]


def admit(pub, name, kind):
    """Signs a machine with this key into the network (with the code, or allowed by an admin):
    (its certificate, the network)."""
    with state.plan_lock():
        return _admit(pub, name, kind)


def _admit(pub, name, kind):
    net = state.network()
    if not state.is_admin(net):
        raise PermissionError("This machine isn't a network's admin.")
    did, cert = crypto.issue(crypto.load_key(net["ca_key"]), crypto.load_cert(net["ca"]), pub)
    plan = json.loads(json.dumps(net["plan"]))
    kind = kind if kind in protocol.KINDS else "pc"
    old = plan["members"].get(did, {})
    n = len(plan["members"])
    name = old.get("name") or state.unique_name(plan, str(name or ""), did)
    plan["members"][did] = {"name": name, "kind": kind,
                            "x": old.get("x", 420 * (n % 3)), "y": old.get("y", 280 * (n // 3)), "key": pub}
    net = state.sign_plan(net, plan)
    return crypto.cert_pem(cert), net
