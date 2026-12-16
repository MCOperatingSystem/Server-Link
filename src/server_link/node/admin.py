# SPDX-License-Identifier: GPL-3.0-or-later
"""The admin's changes to the network plan (the node editor and the command line use
these). Each change is a new version of the plan, signed; the service passes it on."""

import json
import secrets
import time

from .. import protocol
from . import setup, state


class AdminError(Exception):
    pass


def _net():
    net = state.network()
    if not net:
        raise AdminError("This computer isn't in a network.")
    if not state.is_admin(net):
        raise AdminError("Only the network's admins can change that.")
    return net


def catch_up(net=None):
    """With more than one admin: first takes a newer plan another admin may have made a
    moment ago, so this change is made on top of theirs instead of one of them being lost."""
    import threading
    from . import peers
    net = net or state.network()
    me = state.identity()["device"]
    others = [d for d in state.admins(net["plan"]) if d != me and d in peers.found(max_age=600)]
    if not others:
        return net
    got = {}

    def ask(did):
        try:
            got[did] = peers.call(did, "GET", "/net/state", timeout=1.5)
        except peers.PeerError:
            pass
    threads = [threading.Thread(target=ask, args=(d,), daemon=True) for d in others]
    for t in threads:
        t.start()
    for t in threads:
        t.join(2)
    mine = state.plan_order(net["plan"], net.get("signature", ""))
    for did, st in sorted(got.items(), key=lambda kv: state.order_of(kv[1]), reverse=True):
        if state.order_of(st) > mine:
            try:
                data = peers.call(did, "GET", "/net/plan", timeout=3)
            except peers.PeerError:
                continue
            if state.adopt(data.get("plan") or {}, data.get("signature") or ""):
                break
    return state.network() or net


_caught = [0.0]


def _change(fn, catch=True):
    net = _net()
    if catch and net["plan"].get("admins_grant") and time.time() - _caught[0] > 3:
        net = catch_up(net)
        _caught[0] = time.time()
        if not state.is_admin(net):
            raise AdminError("Only the network's admins can change that.")
    plan = json.loads(json.dumps(net["plan"]))
    result = fn(plan)
    state.sign_plan(net, plan)
    return result


def find_member(text):
    """A member by device id or (case-insensitive) name."""
    net = state.network() or {"plan": {"members": {}}}
    members = net["plan"]["members"]
    if text in members:
        return text
    hits = [d for d, m in members.items() if m.get("name", "").lower() == (text or "").lower()]
    if len(hits) == 1:
        return hits[0]
    raise AdminError(f"No single machine called \"{text}\" in the network.")


def add_channel(kind, a, b, both=False, name=""):
    """A new channel from machine a to machine b (both ways when "both"). Its id. Either end
    may be "" (not connected yet: a machine is picked for it later)."""
    if kind not in protocol.CHANNEL_TYPES:
        raise AdminError(f"There's no channel kind called {kind!r}.")
    a, b = a or "", b or ""
    if a and a == b:
        raise AdminError("A channel goes between two different machines.")

    def fn(plan):
        for d in (a, b):
            if d and d not in plan["members"]:
                raise AdminError("That machine isn't in the network.")
        cid = secrets.token_hex(5)
        plan.setdefault("channels", {})[cid] = {"type": kind, "a": a, "b": b, "both": bool(both),
                                                "name": (name or "").strip()[:60]}
        return cid
    return _change(fn)


def set_channel(cid, **changes):
    def fn(plan):
        ch = plan.get("channels", {}).get(cid)
        if not ch:
            raise AdminError("That channel isn't there any more.")
        if "both" in changes:
            ch["both"] = bool(changes["both"])
        if "name" in changes:
            ch["name"] = (changes["name"] or "").strip()[:60]
        if changes.get("flip"):
            ch["a"], ch["b"] = ch["b"], ch["a"]
        for end in ("a", "b"):
            if end in changes:
                d = changes[end] or ""
                if d and d not in plan["members"]:
                    raise AdminError("That machine isn't in the network.")
                ch[end] = d
        if ch["a"] and ch["a"] == ch["b"]:
            raise AdminError("A channel goes between two different machines.")
    _change(fn)


def remove_channel(cid):
    def fn(plan):
        if plan.get("channels", {}).pop(cid, None) is None:
            raise AdminError("That channel isn't there any more.")
    _change(fn)


def find_channel(text):
    net = state.network() or {"plan": {}}
    chans = net["plan"].get("channels", {})
    if text in chans:
        return text
    hits = [c for c, ch in chans.items() if (ch.get("name") or "").lower() == (text or "").lower()]
    if len(hits) == 1:
        return hits[0]
    raise AdminError(f"There's no channel called {text!r}.")


def suggest(device, setup_):
    """The admin's suggestion for a machine's inside setup (the machine decides)."""
    def fn(plan):
        if device not in plan["members"]:
            raise AdminError("That machine isn't in the network.")
        sid = secrets.token_hex(6)
        plan.setdefault("suggestions", {})[device] = {"id": sid, "setup": setup.clean(setup_)}
        return sid
    return _change(fn)


def withdraw(device):
    _change(lambda plan: plan.setdefault("suggestions", {}).pop(device, None))


def move(device, x, y):
    def fn(plan):
        if device in plan["members"]:
            plan["members"][device]["x"], plan["members"][device]["y"] = int(x), int(y)
    _change(fn, catch=False)


def move_many(moves):
    """[(device, x, y)]: boxes moved in the network view, in one change."""
    def fn(plan):
        for device, x, y in moves:
            if device in plan["members"]:
                plan["members"][device]["x"], plan["members"][device]["y"] = int(x), int(y)
    _change(fn, catch=False)  # (where boxes sit: not worth waiting for)


def rename(device, name):
    name = (name or "").strip()[:60]
    if not name:
        raise AdminError("A name can't be empty.")

    def fn(plan):
        if device in plan["members"]:
            plan["members"][device]["name"] = state.unique_name(plan, name, device)
    _change(fn)


def rename_network(name):
    name = (name or "").strip()[:60]
    if name:
        _change(lambda plan: plan["network"].__setitem__("name", name))


def remove(device):
    net = _net()
    if device == state.identity()["device"]:
        if state.is_creator(net):
            raise AdminError("The computer that made the network can't remove itself. Delete the network instead.")
        raise AdminError("To take this computer out, choose \"Leave the network\".")
    if device in state.admins(net["plan"]) and not state.is_creator(net):
        raise AdminError("Only the computer that made the network can take an admin out.")
    if device in state.admins(net["plan"]):
        set_admin(device, False)  # (so they aren't an admin again if they come back)
        net = state.network()
    from .daemon import remove_member
    remove_member(net, device)


def new_code():
    """A new network code (the other admins pick it up by themselves)."""
    net = _net()
    code = protocol.new_code()
    n = int(net["plan"].get("code_n", 0)) + 1
    net = state.sign_plan(net, dict(net["plan"], code_n=n))
    net["code"], net["code_n"] = code, n
    state.save_network(net)
    return code


def set_admin(device, on):
    """(only the network's creator) Makes a machine an admin too, or not any more."""
    net = _net()
    if not state.is_creator(net):
        raise AdminError("Only the computer that made the network can choose its admins.")
    plan = net["plan"]
    if device == plan["admin"]:
        raise AdminError("The computer that made the network is always its admin.")
    m = plan["members"].get(device)
    if not m:
        raise AdminError("That machine isn't in the network.")
    if on and m.get("kind") == "phone":
        raise AdminError("A phone can't be an admin (it can't change the network). Pick a computer.")
    if on and not m.get("key"):
        raise AdminError(f"{m.get('name', 'That machine')} needs to be switched on once with a newer "
                         "Server Link first. Try again in a minute.")
    cur = set(state.admins(plan)) - {plan["admin"]}
    want = cur | {device} if on else cur - {device}
    if want == cur:
        return
    grant = state.make_grant(net, want)
    me = state.identity()

    def fn(p):
        p.update(admins_grant=grant)
        from .. import crypto
        p["members"][p["admin"]].setdefault("key", crypto.public_pem(crypto.load_key(me["key"])))
    _change(fn)
    if not on:
        new_code()  # (the old code goes with the admin who knew it)


def delete_network():
    """Everyone leaves (the signed "deleted" plan reaches the others). Only its creator."""
    if not state.is_creator(_net()):
        raise AdminError("Only the computer that made the network can delete it.")
    _change(lambda plan: plan.update(deleted=True, channels={}, suggestions={}))


def leave_network():
    """This computer leaves (not the network's creator: theirs is "delete"). An admin hears about
    it; if no admin answers and this computer is an admin itself, it signs its own leaving."""
    net = state.network()
    if not net:
        return
    if state.is_creator(net):
        raise AdminError("The computer that made the network can't leave it. Delete the network instead.")
    from . import peers
    me = state.identity()["device"]
    told = False
    for did in state.admins(net["plan"]):
        if did == me:
            continue
        try:
            peers.call(did, "POST", "/net/leave", timeout=6)
            told = True
            break
        except peers.PeerError:
            continue
    if not told and state.is_admin(net):
        from .daemon import remove_member
        net = remove_member(net, me) or state.network()
        for did in net["plan"]["members"]:
            try:
                peers.call(did, "POST", "/net/plan", {"plan": net["plan"], "signature": net["signature"]}, timeout=5)
            except peers.PeerError:
                continue
    state.leave()
