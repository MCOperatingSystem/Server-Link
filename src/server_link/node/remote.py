# SPDX-License-Identifier: GPL-3.0-or-later
"""Remote desktop to a server (on the home network, like TeamViewer but local).

The admin presses Remote desktop on a server: the plan gets a live video channel from
the server to the admin's computer and a mouse & keyboard channel back (both marked
"remote"), and the server's member entry {"remote": {"viewer", "video", "input"}}.
The server (the admin decides for servers) then keeps boxes in its setup: its screen into
the video channel, the mouse & keyboard channel into "Mouse & keyboard here". The admin's
own computer keeps a Control window showing the server's screen. Stop takes it all away."""

import secrets

from . import admin, setup as setups, state

PREFIX = "rd-"


def start(server):
    me = state.identity()["device"]

    def fn(plan):
        m = plan["members"].get(server)
        if not m:
            raise admin.AdminError("That machine isn't in the network.")
        r = m.get("remote")
        if r and r.get("viewer") == me:
            return
        if r:  # (someone else had it, or their computer left: it moves over to this one)
            for cid in (r.get("video"), r.get("input")):
                ch = plan.get("channels", {}).get(cid)
                if ch:
                    ch["b" if ch["a"] == server else "a"] = me
            r["viewer"] = me
            return
        video, control = secrets.token_hex(5), secrets.token_hex(5)
        plan.setdefault("channels", {})[video] = {"type": "video", "a": server, "b": me, "both": False,
                                                  "name": "Remote desktop", "remote": server}
        plan["channels"][control] = {"type": "input", "a": me, "b": server, "both": False,
                                     "name": "Remote desktop control", "remote": server}
        m["remote"] = {"viewer": me, "video": video, "input": control}
    admin._change(fn)


def stop(server):
    def fn(plan):
        m = plan["members"].get(server) or {}
        m.pop("remote", None)
        plan["channels"] = {c: ch for c, ch in plan.get("channels", {}).items() if ch.get("remote") != server}
    admin._change(fn)


def active(plan, server):
    return bool((plan.get("members", {}).get(server) or {}).get("remote"))


def viewer(plan, server):
    """Whose computer shows the server's remote desktop (or None)."""
    return ((plan.get("members", {}).get(server) or {}).get("remote") or {}).get("viewer")


def open_again(server):
    """Opens the Control window again (after it was closed)."""
    st = state.setup_state()
    n = st["setup"]["nodes"].get(f"{PREFIX}v-{server}-ctl")
    if n:
        n["props"]["#again"] = str(int(n["props"].get("#again") or 0) + 1)
        state.save_setup_state(st)


def keep_setup():
    net = state.network()
    st = state.setup_state()
    setup = setups.clean(st["setup"])
    me = state.identity()["device"]
    want = {"nodes": {}, "links": []}
    if net:
        plan = net["plan"]
        members = plan.get("members", {})
        mine = (members.get(me) or {}).get("remote")
        if mine and state.kind() == "server":
            want["nodes"].update({
                "rd-screen": {"type": "screen", "x": 60, "y": 600, "props": {"fps": "30", "cursor": "1"}},
                "rd-out": {"type": setups.CHANNEL_OUT, "x": 400, "y": 600, "props": {"channel": mine["video"]}},
                "rd-in": {"type": setups.CHANNEL_IN, "x": 60, "y": 720, "props": {"channel": mine["input"]}},
                "rd-input": {"type": "input-here", "x": 400, "y": 720, "props": {}}})
            want["links"] += [["rd-screen", "rd-out", 0, 0], ["rd-in", "rd-input", 0, 0]]
        for i, (did, m) in enumerate(sorted(members.items())):
            r = m.get("remote")
            if not r or r.get("viewer") != me:
                continue
            y = 600 + i * 140
            base = f"{PREFIX}v-{did}"
            old = setup["nodes"].get(f"{base}-ctl", {}).get("props", {})
            want["nodes"].update({
                f"{base}-in": {"type": setups.CHANNEL_IN, "x": 700, "y": y, "props": {"channel": r["video"]}},
                f"{base}-ctl": {"type": "control", "x": 1000, "y": y,
                                "props": {"size": "1080", "#title": f"{m.get('name', '?')} (remote desktop)",
                                          "#again": old.get("#again", "0")}},
                f"{base}-out": {"type": setups.CHANNEL_OUT, "x": 1300, "y": y, "props": {"channel": r["input"]}}})
            want["links"] += [[f"{base}-in", f"{base}-ctl", 0, 0], [f"{base}-ctl", f"{base}-out", 0, 0]]
    new = {"nodes": {nid: n for nid, n in setup["nodes"].items() if not nid.startswith(PREFIX)},
           "links": [lk for lk in setup["links"] if not (lk[0].startswith(PREFIX) or lk[1].startswith(PREFIX))]}
    for nid, n in want["nodes"].items():
        cur = setup["nodes"].get(nid)
        if cur and cur["type"] == n["type"]:
            n = dict(n, x=cur["x"], y=cur["y"])
        new["nodes"][nid] = n
    new["links"] += want["links"]
    new = setups.clean(new)
    if new != setup:
        st["setup"] = new
        state.save_setup_state(st)
        return True
    return False
