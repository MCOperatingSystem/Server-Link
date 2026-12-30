# SPDX-License-Identifier: GPL-3.0-or-later
"""The command line (for servers without a screen, and for scripts)."""

import os
import sys
import time

from .. import osdep, paths, protocol, store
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


def _read_setup(path):
    import json
    from . import setup
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if path.endswith(".atm"):
        return setup.from_atm(text)
    return setup.clean(json.loads(text))


def _own(rest):
    """own [add|yes|no|remove MACHINE]"""
    from . import own
    if not rest:
        for title, names in (("My devices", own.devices()), ("Say yes there too", own.waiting())):
            for x in names:
                print(f"{title}: {peers.name_of(x)}")
        for x, a in own.asks().items():
            print(f"Is this yours? {peers.name_of(x)} " + (f"(number {a['number']})" if a.get("number") else
                                                           f"(added on {peers.name_of(a['via'])})"))
        return 0
    device = admin.find_member(" ".join(rest[1:]))
    if rest[0] == "add":
        a = own.ask(device)
        print(f"{peers.name_of(device)} asks now whether this computer is yours. It has to show the number {a['number']}.")
        if input("Is it the same number? (yes/no) ").strip().lower() not in ("y", "yes"):
            print("Nothing was added.")
            return 1
        own.confirm(a)
        print(f"Say yes on {peers.name_of(device)} too, then it's done.")
    elif rest[0] in ("yes", "no"):
        own.answer(device, rest[0] == "yes")
    elif rest[0] == "remove":
        own.remove(device)
    else:
        raise ValueError("own add|yes|no|remove MACHINE")
    return 0


def _work(cmd, rest):
    """render FILE.blend [frame=N | animation [first=N last=N]] | build FOLDER [COMMAND] [packages=…]
    [for=linux|windows|android|web|linux-arm64|device|mac|ios] |
    jobs [stop|again|delete ID]"""
    import time

    from . import compute
    c = compute.Client()
    if cmd == "jobs":
        if len(rest) == 2 and rest[0] in ("stop", "again", "delete"):
            c.call("POST", f"/work/{rest[1]}/{rest[0]}", {})
            return 0
        for j in c.call("GET", "/work")["jobs"]:
            print(f"{j['id']}  {j['name']}: {j['state']} {round((j['progress'] or 0) * 100)}%  {j['error'] or j['note'] or j['result'] or ''}")
        return 0
    if not rest:
        print("Which file?", file=sys.stderr)
        return 1
    job = {"path": os.path.abspath(rest[0])}
    words = [w for w in rest[1:] if "=" not in w or cmd == "build" and not w.startswith(("packages=", "for="))]
    job.update(w.split("=", 1) for w in rest[1:] if w not in words)
    if "for" in job:
        job["target"] = job.pop("for")
    if cmd == "render":
        job["what"] = "animation" if "animation" in words else "picture"
    elif words:
        job["command"] = " ".join(words)
    j, said = c.call("POST", "/work", job), None
    while j["state"] in ("waiting", "working"):
        time.sleep(1)
        j = next((x for x in c.call("GET", "/work")["jobs"] if x["id"] == j["id"]), None)
        if not j:
            return 1
        line = f"{round((j['progress'] or 0) * 100):3d}%  " + (j["note"] or "") + "  ".join(
            f"[{h['name']}: {h['note']}" + (f", {h['count']} done" if h["count"] else "") + "]" for h in j["helpers"])
        if line != said:
            print(line, flush=True)
            said = line
    for w in j["warnings"] or []:
        print("Note: " + w)
    print(j["result"] if j["state"] == "done" else j["error"] or j["state"])
    return 0 if j["state"] == "done" else 1


def _vm(rest):
    from ..vm import machines
    sub, rest = (rest[0], rest[1:]) if rest else ("list", [])
    try:
        if sub == "list":
            vms = machines.all_vms()
            if not vms:
                print("No virtual machines. Make one: server-link vm create NAME ISO")
            for vid, cfg in vms.items():
                d = machines.describe(vid)
                print(f"{vid}  {cfg['name']}  {'on' if d['running'] else 'off'}  "
                      f"{cfg.get('ram_gb')} GB RAM, {cfg.get('cpus')} CPUs, {cfg.get('disk_gb')} GB disk  "
                      f"{'network: ' + d['network'] if d.get('network') else 'not in a network'}")
            return 0
        if sub == "create":    # create NAME ISO [disk=GB] [ram=GB] [cpus=N]
            o = _opts(rest[2:])
            vid = machines.create(rest[0], rest[1] if len(rest) > 1 and rest[1] != "-" else "",
                                  o.get("disk", 40), o.get("ram", 4), o.get("cpus", 2))
            print(f"Made it: {vid}. Switch it on: server-link vm start {vid}")
            return 0
        if sub == "extra":    # extra NAME: another machine on this computer, no VM
            vid = machines.create_extra(" ".join(rest))
            print(f"Made it: {vid}. Put it in the network: server-link vm join {vid}")
            return 0
        vid = _find_vm(machines, rest[0])
        if sub in ("start", "stop"):
            machines.set_on(vid, sub == "start")
            print("The service switches it " + ("on." if sub == "start" else "off."))
            return 0
        if sub == "delete":
            machines.delete(vid)
            return 0
        if sub == "join":       # join VM [CODE]
            print(machines.join(vid, rest[1] if len(rest) > 1 else None))
            return 0
        if sub == "window":
            import os
            import subprocess
            subprocess.Popen(osdep.command("--vm-window", vid), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=dict(os.environ))
            return 0
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1
    print("Usage: server-link vm list | create NAME ISO [disk=GB ram=GB cpus=N] | extra NAME | "
          "start|stop|delete|window VM | join VM [CODE]",
          file=sys.stderr)
    return 2


def _find_vm(machines, name):
    vms = machines.all_vms()
    if name in vms:
        return name
    hits = [v for v, c in vms.items() if c["name"].lower() == name.lower()]
    if len(hits) != 1:
        raise RuntimeError("No such virtual machine (see server-link vm list).")
    return hits[0]


def main(args):
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "networks":
            from . import share
            for s in paths.slots():
                there = bool(store.load(os.path.join(paths.slot_folder(s), "network.json"), {}).get("plan"))
                print(f"{s or 'first'}\t{share.name_of(s) if there else '(not in a network yet)'}\t"
                      + "  ".join(f"{k} {round(100 * share.fractions(k).get(s, 0))}%" for k in share.KINDS))
            return 0
        if cmd == "another":
            from . import share
            print(share.new_slot())
            return 0
        if cmd == "share":     # share NAME|ID cpu|net|nas PERCENT  /  share nas-total GB
            from . import share
            if rest[:1] == ["nas-total"]:
                share.set_nas_total_gb(float(rest[1]))
                return 0
            slot = share.find_slot(rest[0])
            if slot is None or rest[1] not in share.KINDS:
                print("Usage: server-link share NETWORK cpu|net|nas PERCENT", file=sys.stderr)
                return 2
            share.set_weight(slot, rest[1], float(rest[2]))
            return 0
        if cmd == "create":
            if state.network():
                print("This computer is already in a network. Leave it (or delete it) first.", file=sys.stderr)
                return 1
            net = state.create(" ".join(rest) or f"{state.nice_hostname()}'s network")
            print(f"Network \"{net['plan']['network']['name']}\" made. Its code: {protocol.format_code(net['code'])}")
            return 0
        if cmd == "join-member":  # join-member CODE HOST:PORT: through a member (a free place), no admin
            h, _, p = rest[1].partition(":")
            from . import spares
            print(f"Joined \"{spares.take(h, int(p or protocol.PORT), rest[0])}\".")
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
            if host:
                name = peers.join(host[0], host[1], rest[0])
            else:
                admin_host = _admin_address()
                nets = {f.get("net") for f in peers.found(max_age=300).values() if f.get("net")}
                targets = [t for n in nets for t in peers.network_targets(n)]
                if admin_host:
                    targets.insert(0, (admin_host[0], admin_host[1], True))
                if not targets:
                    print("No network found on this local network. Is one of its computers switched on?", file=sys.stderr)
                    return 1
                name = peers.join_any(targets, rest[0])
            print(f"Joined \"{name}\".")
            if state.kind() == "server":
                from ..ui import system
                system.set_linger(True)
            return 0
        if cmd == "ask":       # ask [--host ADDRESS[:PORT]]: ask the admin to let this computer in (no code)
            host = None
            if "--host" in rest:
                h, _, p = rest[rest.index("--host") + 1].partition(":")
                host = (h, int(p or protocol.PORT))
            host = host or _admin_address()
            if not host:
                print("No network admin found on this local network.", file=sys.stderr)
                return 1
            a = peers.ask(host[0], host[1])
            print(f"Asked {a['admin'] or 'the admin'} to let this computer into \"{a['netname']}\". "
                  f"Their screen should show the number {a['check']}.", flush=True)
            end = time.time() + 15 * 60
            while time.time() < end:
                name = peers.ask_result(a)
                if name:
                    print(f"Joined \"{name}\".")
                    return 0
                time.sleep(2)
            print("Nobody answered in 15 minutes. Ask again.", file=sys.stderr)
            return 1
        if cmd == "asks":      # (admin) who is asking to join
            from . import asks
            for rid, a in asks.waiting().items():
                print(f"{rid}\t{a['name']}\t{protocol.KINDS.get(a['kind'], '?')}\tnumber {a['check']}\t{a['address']}")
            return 0
        if cmd in ("allow", "deny"):  # allow|deny ASK-ID or NAME
            from . import asks
            hits = [r for r, a in asks.waiting().items() if rest and (r == rest[0] or a["name"].lower() == rest[0].lower())]
            if len(hits) != 1:
                print("No single machine asking by that name (see: server-link asks).", file=sys.stderr)
                return 1
            asks.answer(hits[0], cmd == "allow")
            return 0
        if cmd == "code":
            if "--new" in rest:
                print(protocol.format_code(admin.new_code()))
            else:
                net = state.network()
                if not state.is_admin(net):
                    print("Only the network's admins have the code.", file=sys.stderr)
                    return 1
                if not net.get("code"):
                    print("This computer doesn't have the newest code yet. Try again in a minute.", file=sys.stderr)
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
            from . import spares
            plan = spares.shown_plan(plan)
            for did, m in plan["members"].items():
                tags = [protocol.KINDS.get(m.get("kind"), "?")] + \
                       (["made the network"] if did == plan["admin"] else ["admin"] if did in state.admins(plan) else []) + \
                       (["this computer"] if did == me else [])
                print(f"  {m['name']}  [{', '.join(tags)}]  {did}")
            for cid, ch in plan.get("channels", {}).items():
                arrow = "<->" if ch.get("both") else "->"
                ends = [plan["members"].get(ch[e], {}).get("name", "(not connected yet)") for e in ("a", "b")]
                print(f"  channel {cid}: {ends[0]} {arrow} {ends[1]}"
                      f"  {protocol.CHANNEL_TYPES[ch['type']]['label']}" + (f" \"{ch['name']}\"" if ch.get("name") else ""))
            print(f"  admin's suggestion for this computer: {state.suggestion_state(net)}")
            return 0
        if cmd == "admin":     # admin add|remove MACHINE (only the network's creator)
            if len(rest) != 2 or rest[0] not in ("add", "remove"):
                print("Usage: server-link admin add|remove MACHINE", file=sys.stderr)
                return 2
            admin.set_admin(admin.find_member(rest[1]), rest[0] == "add")
            return 0
        if cmd == "channel":   # channel KIND FROM TO [both] [name=...]  (FROM/TO "-": not connected yet)
            opts = _opts(rest[3:])

            def end(text):
                return "" if text.strip() in ("", "-", "none") else admin.find_member(text)
            print(admin.add_channel(rest[0], end(rest[1]), end(rest[2]),
                                    both=bool(opts.get("both")), name=opts.get("name") or ""))
            return 0
        if cmd == "unchannel":
            admin.remove_channel(admin.find_channel(rest[0]))
            return 0
        if cmd == "suggest":   # suggest MACHINE FILE (.json setup or Audio Nodes .atm)
            print(admin.suggest(admin.find_member(rest[0]), _read_setup(rest[1])))
            return 0
        if cmd == "setup":     # setup FILE: this machine's own setup
            state.save_setup(_read_setup(rest[0]))
            return 0
        if cmd == "lock":      # lock NODE-ID or KIND like send:video
            st = state.setup_state()
            state.save_setup(locks=st["locks"] + rest)
            return 0
        if cmd == "unlock":
            st = state.setup_state()
            state.save_setup(locks=[x for x in st["locks"] if x not in rest])
            return 0
        if cmd in ("accept", "decline"):
            if not state.answer_suggestion(cmd == "accept"):
                print("The admin hasn't suggested anything for this computer.", file=sys.stderr)
                return 1
            return 0
        if cmd == "send":      # send CHANNEL TEXT...
            from . import channels
            channels.send_text(admin.find_channel(rest[0]), " ".join(rest[1:]))
            return 0
        if cmd == "send-files":
            from . import channels
            channels.send_files(admin.find_channel(rest[0]), rest[1:])
            return 0
        if cmd == "own":
            return _own(rest)
        if cmd in ("call", "answer", "hangup", "dial"):
            from . import calls
            if cmd == "call" and rest:
                calls.tell(do="start", device=admin.find_member(" ".join(rest)))
            elif cmd == "dial":
                calls.tell(do="dial", number=" ".join(rest))
            elif cmd != "call":
                calls.tell(do=cmd)
            s = calls.status()
            print(f"{s['name']}: {s['state']} {s.get('problem') or s['reason']}".strip() if s else "No call.")
            return 0
        if cmd == "vm":
            return _vm(rest)
        if cmd == "compute":   # compute [CORES|no]: chip in with compute
            from . import compute
            if rest:
                if rest[0].isdigit() and int(rest[0]) and compute.cannot():
                    print(compute.cannot(), file=sys.stderr)
                    return 1
                compute.decide(int(rest[0]) if rest[0].isdigit() else 0)
            n = compute.cores()
            print(f"The network may use {n} of {compute.total_cores()} cores here." if n else
                  "This computer doesn't chip in with compute.")
            return 0
        if cmd in ("render", "build", "jobs"):
            return _work(cmd, rest)
        if cmd == "machines":
            from . import compute
            for m in compute.Client().call("GET", "/machines")["machines"]:
                print(f"{m['id']}  {m['name']} ({m['system_name']}, on {m['place_name']}, {m['cores']} cores): "
                      f"{m['state']} {m['note'] or ''}")
            return 0
        if cmd == "leave":
            net = state.network()
            if net and state.is_creator(net):
                admin.delete_network()
                print("The network is deleted; the others leave it when they hear about it.")
                return 0
            admin.leave_network()
            return 0
    except (admin.AdminError, peers.PeerError, RuntimeError, IndexError, KeyError, OSError, ValueError, LookupError,
            PermissionError) as e:
        print(str(e) or "Missing something: see server-link --help", file=sys.stderr)
        return 1
    print(f"Unknown command {cmd}. See server-link --help", file=sys.stderr)
    return 2
