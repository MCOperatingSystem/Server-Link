# SPDX-License-Identifier: GPL-3.0-or-later
"""The command line (for servers without a screen, and for scripts)."""

import sys
import time

from .. import protocol
from . import admin, peers, state


def _admin_address(timeout=8):
    """Where an admin of a network on this local network answers (from the service's list)."""
    end = time.time() + timeout
    while True:
        admins = [f for f in peers.found(max_age=300).values() if f.get("admin") == "1" and f.get("addresses")]
        if admins or time.time() > end:
            break
        time.sleep(1)
    if not admins:
        return None
    if len(admins) > 1:
        names = ", ".join(f.get("netname") or "?" for f in admins)
        print(f"Several networks here ({names}); joining the first. Use --host to pick.", file=sys.stderr)
    f = admins[0]
    return f["addresses"][0], int(f.get("port") or protocol.PORT)


def _opts(args):
    out = {}
    for a in args:
        k, _, v = a.partition("=")
        if v.lower() in ("yes", "true", "on", "1"):
            out[k] = True
        elif v.lower() in ("no", "false", "off", "0"):
            out[k] = False
        else:
            out[k] = v
    return out


def main(args):
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "create":
            net = state.create(" ".join(rest) or f"{state.nice_hostname()}'s network")
            print(f"Network \"{net['plan']['network']['name']}\" made. Its code: {protocol.format_code(net['code'])}")
            return 0
        if cmd == "join":
            if not rest:
                print("Usage: server-link join CODE [--host ADDRESS[:PORT]]", file=sys.stderr)
                return 2
            host = None
            if "--host" in rest:
                i = rest.index("--host")
                h, _, p = rest[i + 1].partition(":")
                host = (h, int(p or protocol.PORT))
                rest = rest[:i] + rest[i + 2:]
            host = host or _admin_address()
            if not host:
                print("No network's admin computer found on this local network. Is it switched on?", file=sys.stderr)
                return 1
            name = peers.join(host[0], host[1], rest[0])
            print(f"Joined \"{name}\".")
            if state.kind() == "server":
                from ..ui import system
                system.set_linger(True)
            return 0
        if cmd == "code":
            if "--new" in rest:
                print(protocol.format_code(admin.new_code()))
            else:
                net = state.network()
                if not state.is_admin(net):
                    print("Only the network's admin has the code.", file=sys.stderr)
                    return 1
                print(protocol.format_code(net["code"]))
            return 0
        if cmd == "status":
            net = state.network()
            if not net:
                print("Not in a network.")
                return 0
            plan = net["plan"]
            me = state.identity()["device"]
            print(f"Network: {plan['network']['name']} (version {plan['version']})")
            for did, m in plan["members"].items():
                tags = [protocol.KINDS.get(m.get("kind"), "?")] + (["admin"] if did == plan["admin"] else []) + \
                       (["this computer"] if did == me else [])
                print(f"  {m['name']}  [{', '.join(tags)}]  {did}")
            states = state.my_states()
            for lid, link in plan["links"].items():
                extra = f"  ({states[lid]})" if lid in states else ""
                print(f"  wire {lid}: {plan['members'][link['from']]['name']} -> {plan['members'][link['to']]['name']}"
                      f"  {admin.link_label(link)}{extra}")
            return 0
        if cmd == "wire":
            src, dst, svc = admin.find_member(rest[0]), admin.find_member(rest[1]), rest[2]
            print(admin.add_link(src, dst, svc, _opts(rest[3:])))
            return 0
        if cmd == "rule":   # rule WIRE TYPE [key=value...]
            opts = _opts(rest[2:])
            if "days" in opts:
                opts["days"] = [int(d) for d in str(opts["days"]).split(",") if d.strip()]
            if "gb" in opts:
                opts["gb"] = float(opts["gb"])
            print(admin.add_rule(rest[0], rest[1], opts))
            return 0
        if cmd == "unrule":
            admin.remove_rule(rest[0])
            return 0
        if cmd == "unwire":
            admin.remove_link(rest[0])
            return 0
        if cmd in ("approve", "refuse"):
            targets = list(state.my_states()) if rest and rest[0] == "all" else rest
            for lid in targets:
                state.answer(lid, cmd == "approve")
            return 0
        if cmd == "leave":
            net = state.network()
            if net and not state.is_admin(net):
                try:
                    peers.call(net["plan"]["admin"], "POST", "/net/leave", timeout=8)
                except peers.PeerError:
                    pass
            elif net:
                admin.delete_network()
                print("The network is deleted; the others leave it when they hear about it.")
                return 0
            state.leave()
            return 0
    except (admin.AdminError, peers.PeerError, IndexError, KeyError) as e:
        print(str(e) or "Missing something: see server-link --help", file=sys.stderr)
        return 1
    print(f"Unknown command {cmd}. See server-link --help", file=sys.stderr)
    return 2
