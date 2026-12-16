# SPDX-License-Identifier: GPL-3.0-or-later
"""The NAS: a preset of Server Link, like MCOS Messenger.

On the network's side every computer is a NAS: the admin's service keeps a two-way files
channel "NAS" between every two computers (marked "nas" in the plan; phones aren't part of
it). On each computer's own side it's off until its person turns it on in the NAS tab: then
the service keeps a Mirror folder (RAID backup) box in the inside setup, wired to the NAS
channels of the other computers that take part, so the shared folder is the same on all of
them (deleted files go to its .server-link-deleted folder for 30 days)."""

import json
import os
import secrets
import time

from .. import paths, store
from . import setup as setups
from . import state

NODE = "nas"
NAME = "NAS"


def on_for_network(plan=None):
    """On unless the admin turned it off (every computer is a NAS on the network's side)."""
    plan = plan if plan is not None else ((state.network() or {}).get("plan") or {})
    return plan.get("network", {}).get("nas", True) is not False


def here_on():
    return bool(state.settings().get("nas"))


def folder():
    return os.path.expanduser(state.settings().get("nas_folder") or os.path.join(os.path.expanduser("~"), "Server Link NAS"))


def limit_gb():
    """The most space the NAS may use on this computer, in GB (0 = no limit)."""
    try:
        return max(0.0, float(state.settings().get("nas_limit_gb") or 0))
    except (TypeError, ValueError):
        return 0.0


def usage():
    """{"used": bytes, "limit": bytes} as this computer's NAS box last counted, or {}."""
    return store.load(os.path.join(paths.state(), f"mirror-{NODE}", "usage.json"), {}) or {}


def set_here(on, path=None, limit=None):
    new = {"nas": bool(on)}
    if path:
        new["nas_folder"] = os.path.abspath(os.path.expanduser(path))
    if limit is not None:
        new["nas_limit_gb"] = max(0.0, float(limit))
    state.save_settings(new)
    if on:
        os.makedirs(folder(), exist_ok=True)


# ---------------------------------------------------------------------- the admin's side

def _computers(plan, spares=False):
    return sorted(d for d, m in plan.get("members", {}).items()
                  if m.get("kind") != "phone" and (spares or not m.get("spare")))


def wanted_changes(plan):
    """(pairs of computers that need a NAS channel, channel ids to remove)."""
    pcs = _computers(plan)
    kept = _computers(plan, spares=True)  # (free places get none, but one an older admin made stays)
    have, remove = set(), []
    for cid, ch in plan.get("channels", {}).items():
        if not ch.get("nas"):
            continue
        pair = tuple(sorted((ch.get("a", ""), ch.get("b", ""))))
        if not on_for_network(plan) or pair[0] not in kept or pair[1] not in kept or pair in have:
            remove.append(cid)
        else:
            have.add(pair)
    add = []
    if on_for_network(plan):
        for i, a in enumerate(pcs):
            for b in pcs[i + 1:]:
                if (a, b) not in have:
                    add.append((a, b))
    return add, remove


def admin_sync():
    """In an admin's service: keeps the NAS channels matching the network."""
    net = state.network()
    if not net or not state.is_admin(net):
        return False
    add, remove = wanted_changes(net["plan"])
    if not add and not remove:
        return False
    from . import admin

    def fn(plan):
        add2, remove2 = wanted_changes(plan)
        for cid in remove2:
            plan.get("channels", {}).pop(cid, None)
        for a, b in add2:
            plan.setdefault("channels", {})[secrets.token_hex(5)] = {
                "type": "files", "a": a, "b": b, "both": True, "name": NAME, "nas": True}
    admin._change(fn)
    return True


def set_for_network(on):
    from . import admin
    admin._change(lambda plan: plan.setdefault("network", {}).update(nas=bool(on)))
    admin_sync()


# ---------------------------------------------------------------------- who takes part
# Each computer tells whether it takes part (in /net/state); the others remember it here.

def _seen_path():
    return os.path.join(paths.state(), "nas-peers.json")


def seen(device, on, used=None, limit=None):
    data = store.load(_seen_path(), {})
    old = data.get(device, {})
    new = {"on": bool(on), "used": used, "limit": limit}
    if any(old.get(k) != v for k, v in new.items()) or time.time() - old.get("t", 0) > 600:
        data[device] = dict(new, t=time.time())
        store.save(_seen_path(), data)


def space_of(device):
    """(bytes used, bytes limit or 0) another computer last said, or None."""
    v = store.load(_seen_path(), {}).get(device, {})
    if not isinstance(v.get("used"), (int, float)):
        return None
    return int(v["used"]), int(v.get("limit") or 0)


def taking_part():
    """{device: True/False} of the other computers, as they last said."""
    return {d: bool(v.get("on")) for d, v in store.load(_seen_path(), {}).items()}


# ---------------------------------------------------------------------- this computer

def my_nas_channels(net=None):
    net = net or state.network()
    if not net:
        return {}
    return {cid: ch for cid, ch in state.my_channels(net).items() if ch.get("nas") and ch.get("other")}


def keep_setup():
    """Keeps this computer's NAS box (a mirror folder) wired to the NAS channels of the
    computers that take part, or takes it away when the NAS is off here."""
    net = state.network()
    st = state.setup_state()
    setup = setups.clean(st["setup"])
    nodes = setup["nodes"]
    want = bool(net) and on_for_network(net["plan"]) and here_on() and state.kind() != "phone"
    if want and st.get("nas_added") and NODE not in nodes:
        set_here(False)  # (they removed the box themselves)
        want = False
    parts = taking_part()
    mine = {cid: ch for cid, ch in my_nas_channels(net).items() if parts.get(ch["other"])} if want else {}
    new = {"nodes": {nid: n for nid, n in nodes.items() if not nid.startswith("nas-")},
           "links": [lk for lk in setup["links"] if not (lk[0].startswith("nas-") or lk[1].startswith("nas-"))]}
    if want:
        box = json.loads(json.dumps(nodes.get(NODE) or {"type": "mirror", "x": 420, "y": 520, "props": {}}))
        box["type"] = "mirror"
        box.setdefault("props", {})["folder"] = folder()
        box["props"]["limit_gb"] = f"{limit_gb():g}"
        new["nodes"][NODE] = box
        for i, (cid, ch) in enumerate(sorted(mine.items(), key=lambda kv: kv[1]["other"])):
            new["nodes"][f"nas-in-{cid}"] = nodes.get(f"nas-in-{cid}") or {
                "type": setups.CHANNEL_IN, "x": 80, "y": 520 + i * 90, "props": {"channel": cid}}
            new["nodes"][f"nas-out-{cid}"] = nodes.get(f"nas-out-{cid}") or {
                "type": setups.CHANNEL_OUT, "x": 760, "y": 520 + i * 90, "props": {"channel": cid}}
            new["links"] += [[f"nas-in-{cid}", NODE, 0, 0], [NODE, f"nas-out-{cid}", 0, 0]]
    else:
        new["nodes"].pop(NODE, None)
        new["links"] = [lk for lk in new["links"] if NODE not in (lk[0], lk[1])]
    new = setups.clean(new)
    if new != setup or bool(st.get("nas_added")) != want:
        st["setup"] = new
        st["nas_added"] = want
        state.save_setup_state(st)
        return True
    return False
