# SPDX-License-Identifier: GPL-3.0-or-later
"""The admin's changes to the network plan (the node editor and the command line use
these). Each change is a new version of the plan, signed; the service passes it on."""

import json
import secrets

from .. import protocol
from . import setup, state


class AdminError(Exception):
    pass


def _net():
    net = state.network()
    if not net:
        raise AdminError("This computer isn't in a network.")
    if not state.is_admin(net):
        raise AdminError("Only the network's admin can change that.")
    return net


def _change(fn):
    net = _net()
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
    _change(fn)


def rename(device, name):
    name = (name or "").strip()[:60]
    if not name:
        raise AdminError("A name can't be empty.")

    def fn(plan):
        if device in plan["members"]:
            plan["members"][device]["name"] = name
    _change(fn)


def rename_network(name):
    name = (name or "").strip()[:60]
    if name:
        _change(lambda plan: plan["network"].__setitem__("name", name))


def remove(device):
    if device == state.identity()["device"]:
        raise AdminError("The admin can't remove their own computer. Delete the network instead.")
    from .daemon import remove_member
    remove_member(_net(), device)


def new_code():
    net = _net()
    net["code"] = protocol.new_code()
    state.save_network(net)
    return net["code"]


def delete_network():
    """Everyone leaves (the signed "deleted" plan reaches the others)."""
    _change(lambda plan: plan.update(deleted=True, channels={}, suggestions={}))
