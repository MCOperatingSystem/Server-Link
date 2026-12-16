# SPDX-License-Identifier: GPL-3.0-or-later
"""The admin's changes to the network plan (the node editor and the command line use
these). Each change is a new version of the plan, signed; the service passes it on."""

import json
import secrets

from .. import protocol
from . import state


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


def add_link(src, dst, service, options=None):
    """src may use service on dst (one way). Returns the wire's id."""
    if service not in protocol.SERVICES:
        raise AdminError(f"Unknown service {service}.")
    if src == dst:
        raise AdminError("A machine doesn't need a wire to itself.")

    def fn(plan):
        for d in (src, dst):
            if d not in plan["members"]:
                raise AdminError("That machine isn't in the network.")
        if protocol.SERVICES[service].get("servers_only") and plan["members"][dst].get("kind") != "server":
            raise AdminError("Virtual computers run on servers only.")
        opts = dict(protocol.SERVICES[service]["options"], **(options or {}))
        for lid, link in plan["links"].items():
            if (link["from"], link["to"], link["service"]) == (src, dst, service):
                link["options"] = opts
                return lid
        lid = secrets.token_hex(6)
        plan["links"][lid] = {"from": src, "to": dst, "service": service, "options": opts}
        return lid
    return _change(fn)


def set_options(link_id, options):
    def fn(plan):
        link = plan["links"].get(link_id)
        if not link:
            raise AdminError("That wire is gone.")
        link["options"] = dict(protocol.SERVICES[link["service"]]["options"], **options)
    _change(fn)


def remove_link(link_id):
    _change(lambda plan: plan["links"].pop(link_id, None))


def add_rule(link_id, rule_type, options=None, at=None, x=None, y=None):
    """Puts a rule node on a wire (at: its place in the chain, from the sender's side)."""
    if rule_type not in protocol.RULES:
        raise AdminError(f"Unknown rule {rule_type}.")
    spec = protocol.RULES[rule_type]

    def fn(plan):
        link = plan["links"].get(link_id)
        if not link:
            raise AdminError("That wire is gone.")
        if spec.get("for") and link["service"] not in spec["for"]:
            raise AdminError(f"{spec['label']} doesn't apply to {protocol.SERVICES[link['service']]['label']} wires.")
        rid = secrets.token_hex(4)
        rule = {"id": rid, "type": rule_type, "options": dict(spec["options"], **(options or {})),
                "x": x, "y": y}
        rules = link.setdefault("rules", [])
        rules.insert(len(rules) if at is None else at, rule)
        return rid
    return _change(fn)


def _rule(plan, rule_id):
    for lid, link in plan["links"].items():
        for r in link.get("rules") or []:
            if r["id"] == rule_id:
                return link, r
    raise AdminError("That rule is gone.")


def set_rule(rule_id, options=None, x=None, y=None):
    def fn(plan):
        _link, r = _rule(plan, rule_id)
        if options is not None:
            r["options"] = dict(protocol.RULES[r["type"]]["options"], **options)
        if x is not None:
            r["x"], r["y"] = int(x), int(y)
    _change(fn)


def remove_rule(rule_id):
    def fn(plan):
        link, r = _rule(plan, rule_id)
        link["rules"].remove(r)
    _change(fn)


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


def set_managed(device, settings):
    """A server's limits and choices (the admin decides for servers)."""
    def fn(plan):
        if plan["members"].get(device, {}).get("kind") != "server":
            raise AdminError("Only servers are run by the admin. Other computers decide for themselves.")
        cur = dict(plan["managed"].get(device) or {})
        cur.update({k: v for k, v in settings.items() if k in state.DEFAULT_SETTINGS and k != "ai_from"})
        plan["managed"][device] = cur
    _change(fn)


def new_code():
    net = _net()
    net["code"] = protocol.new_code()
    state.save_network(net)
    return net["code"]


def delete_network():
    """Everyone leaves (the signed "deleted" plan reaches the others)."""
    _change(lambda plan: plan.update(deleted=True, links={}))


def rule_summary(rule):
    o = rule.get("options") or {}
    t = rule["type"]
    if t == "time":
        days = o.get("days") or list(range(7))
        names = "MTWTFSS"
        d = "every day" if len(days) == 7 else "".join(names[i] if i in days else "·" for i in range(7))
        return f"{d} {o.get('start', '00:00')}–{o.get('end', '24:00')}"
    if t == "size":
        return f"at most {float(o.get('gb') or 0):g} GB"
    if t == "expires":
        return f"until {o.get('date') or '(pick a day)'}"
    if t == "ask":
        return "needs a yes each change"
    if t == "readonly":
        return "no changes, no sending"
    return ""


def link_label(link):
    svc = protocol.SERVICES[link["service"]]
    o = state.effective_options(link)
    if link["service"] == "files":
        parts = []
        if o.get("send"):
            parts.append("send")
        if o.get("browse") in ("read", "write"):
            parts.append("open folders" + (" (and change)" if o["browse"] == "write" else ""))
        text = f"{svc['label']}: " + (", ".join(parts) or "nothing")
    elif link["service"] == "minecraft":
        text = svc["label"] + ("" if o.get("control", True) else " (only look)")
    else:
        text = svc["label"]
    rules = [f'{protocol.RULES[r["type"]]["label"]} {rule_summary(r)}'.strip() for r in link.get("rules") or []]
    return text + (f"  [{', '.join(rules)}]" if rules else "")
