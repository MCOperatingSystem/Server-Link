# SPDX-License-Identifier: GPL-3.0-or-later
"""MCOS Messenger: a preset of Server Link, not an app of its own.

The admin turns it on for the network: every two machines then get a two-way text channel
"Messenger" and a two-way files channel "Messenger files" (marked "messenger" in the plan).
On each machine (unless its person turned it off there) the service keeps a Messenger box
in the inside setup, wired to all of them; the Messenger window shows contacts and chats.
A machine whose Messenger box has "Answer with AI" on is an AI contact: what it's sent goes
to the AI and the answer goes back to whoever asked.

Contact names are each machine's network name; anyone can rename a contact for
themselves (~/.config/server-link/contacts.json), which nobody else sees."""

import json
import os
import time

from .. import paths, store
from . import setup as setups
from . import state

NODE = "messenger"
TEXT, FILES = "Messenger", "Messenger files"


def on_for_network(plan=None):
    plan = plan if plan is not None else ((state.network() or {}).get("plan") or {})
    return plan.get("network", {}).get("messenger", True) is not False  # (on unless the admin turned it off)


def here_on():
    return True  # (everyone is on Messenger; an older version's "off here" isn't kept)


def set_here(on):
    s = state.settings()
    s["messenger"] = bool(on)
    state.save_settings(s)


# ---------------------------------------------------------------------- the admin's side

def wanted_changes(plan):
    """(channels to add [(kind, a, b)], channel ids to remove) for Messenger as it should be."""
    members = sorted(plan.get("members", {}))
    have = {}
    remove = []
    for cid, ch in plan.get("channels", {}).items():
        if not ch.get("messenger"):
            continue
        pair = tuple(sorted((ch["a"], ch["b"])))
        if not on_for_network(plan) or ch["a"] not in members or ch["b"] not in members or (pair, ch["type"]) in have:
            remove.append(cid)
        else:
            have[(pair, ch["type"])] = cid
    add = []
    if on_for_network(plan):
        spare = {d for d, m in plan.get("members", {}).items() if m.get("spare")}
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if a in spare and b in spare:
                    continue  # (two free places: nobody to talk to)
                for kind in ("text", "files"):
                    if ((a, b), kind) not in have:
                        add.append((kind, a, b))
    return add, remove


def admin_sync():
    """In the admin's service: keeps Messenger's channels matching the network."""
    net = state.network()
    if not net or not state.is_admin(net):
        return False
    from . import admin
    if "messenger" not in net["plan"].get("network", {}):
        # (older versions read a plan without it as "off": written once, so every version agrees)
        admin._change(lambda plan: plan.setdefault("network", {}).setdefault("messenger", True), catch=False)
        net = state.network()
    add, remove = wanted_changes(net["plan"])
    if not add and not remove:
        return False
    admin._change(apply)
    return True


def apply(plan):
    """Messenger's channels as they should be, in a plan being changed."""
    import secrets
    add, remove = wanted_changes(plan)
    for cid in remove:
        plan.get("channels", {}).pop(cid, None)
    for kind, a, b in add:
        plan.setdefault("channels", {})[secrets.token_hex(5)] = {
            "type": kind, "a": a, "b": b, "both": True, "name": TEXT if kind == "text" else FILES,
            "messenger": True}


def set_ai_contact(device, on):
    """(admin) Makes a machine answer Messenger with its AI (a server always takes it)."""
    from . import admin

    def fn(plan):
        m = plan["members"].get(device)
        if not m:
            raise admin.AdminError("That machine isn't in the network.")
        m["ai_contact"] = bool(on)
    admin._change(fn)


def set_for_network(on):
    from . import admin
    admin._change(lambda plan: plan.setdefault("network", {}).update(messenger=bool(on)))
    admin_sync()


# ---------------------------------------------------------------------- this machine

def contacts(net=None):
    """{device: {"name", "text", "files"}}: everyone this machine can message."""
    net = net or state.network()
    if not net:
        return {}
    out = {}
    from . import spares
    members = spares.shown(net["plan"])  # (free places nobody took aren't contacts)
    renames = store.load(os.path.join(paths.config(), "contacts.json"), {})
    for cid, ch in state.my_channels(net).items():
        if not ch.get("messenger") or ch["other"] not in members:
            continue
        c = out.setdefault(ch["other"], {"name": renames.get(ch["other"]) or
                                         members.get(ch["other"], {}).get("name", "?"),
                                         "network_name": members.get(ch["other"], {}).get("name", "?")})
        c["text" if ch["type"] == "text" else "files"] = cid
    return out


def rename(device, name):
    path = os.path.join(paths.config(), "contacts.json")
    renames = store.load(path, {})
    if (name or "").strip():
        renames[device] = name.strip()[:60]
    else:
        renames.pop(device, None)
    store.save(path, renames)


def keep_setup():
    """Keeps this machine's Messenger box wired to every Messenger channel (or takes it away
    when Messenger is off). A person who deletes the box turns Messenger off here."""
    net = state.network()
    st = state.setup_state()
    setup = setups.clean(st["setup"])
    nodes = setup["nodes"]
    want = bool(net) and on_for_network(net["plan"]) and here_on()
    if want and st.get("messenger_added") and NODE not in nodes:
        set_here(False)  # (they removed it themselves)
        want = False
    mine = {cid: ch for cid, ch in state.my_channels(net).items() if ch.get("messenger")} if want else {}
    new = {"nodes": {nid: n for nid, n in nodes.items() if not nid.startswith("m-")},
           "links": [lk for lk in setup["links"] if not (lk[0].startswith("m-") or lk[1].startswith("m-"))]}
    if want:
        box = json.loads(json.dumps(nodes.get(NODE) or {"type": NODE, "x": 420, "y": 40, "props": {}}))
        # the admin can make a machine an AI contact: a server takes it, auto-accept takes it once
        me = net["plan"].get("members", {}).get(state.identity()["device"], {})
        flag = bool(me.get("ai_contact"))
        if flag != st.get("ai_contact_seen") and (state.kind() == "server" or state.settings()["auto_accept"]):
            box["props"]["ai"] = "1" if flag else "0"
            st["ai_contact_seen"] = flag
        new["nodes"][NODE] = box
        for i, (cid, ch) in enumerate(sorted(mine.items(), key=lambda kv: (kv[1]["other"], kv[1]["type"]))):
            port = 0 if ch["type"] == "text" else 1
            old_in, old_out = nodes.get(f"m-in-{cid}"), nodes.get(f"m-out-{cid}")
            new["nodes"][f"m-in-{cid}"] = old_in or {"type": setups.CHANNEL_IN, "x": 80, "y": 40 + i * 90,
                                                     "props": {"channel": cid}}
            new["nodes"][f"m-out-{cid}"] = old_out or {"type": setups.CHANNEL_OUT, "x": 760, "y": 40 + i * 90,
                                                       "props": {"channel": cid}}
            new["links"] += [[f"m-in-{cid}", NODE, 0, port], [NODE, f"m-out-{cid}", port, 0]]
    else:
        new["nodes"].pop(NODE, None)
        new["links"] = [lk for lk in new["links"] if NODE not in (lk[0], lk[1])]
    new = setups.clean(new)
    if new != setup or bool(st.get("messenger_added")) != want or st.get("ai_contact_seen") != \
            state.setup_state().get("ai_contact_seen"):
        st["setup"] = new
        st["messenger_added"] = want
        state.save_setup_state(st)
        return True
    return False


def ai_settings():
    n = state.setup_state()["setup"]["nodes"].get(NODE)
    return dict((n or {}).get("props") or {})


def set_ai(on, model=None, instructions=None):
    st = state.setup_state()
    n = st["setup"]["nodes"].get(NODE)
    if not n:
        raise RuntimeError("Messenger isn't on here.")
    n["props"]["ai"] = "1" if on else "0"
    if model is not None:
        n["props"]["model"] = model
    if instructions is not None:
        n["props"]["instructions"] = instructions
    state.save_setup(st["setup"])


def last_read():
    return store.load(os.path.join(paths.state(), "messenger-read.json"), {})


def mark_read(device):
    path = os.path.join(paths.state(), "messenger-read.json")
    data = store.load(path, {})
    data[device] = time.time()
    store.save(path, data)


# ---------------------------------------------------------------------- waiting to be sent
# A message to a machine that's switched off (or away from home) waits here and goes as
# soon as that machine is back, like a phone messenger. Only reachability waits: a channel
# that isn't wired, or was taken away, still says so at once.

def outbox_path():
    return os.path.join(paths.state(), "outbox.json")


def outbox():
    return store.load(outbox_path(), [])


def _save_outbox(items):
    store.save(outbox_path(), items)


def _can_wait(cid, error):
    from . import channels, peers
    return isinstance(error, (peers.PeerError, OSError)) and channels.why_not(cid, "send") is None


def send_text(cid, text):
    """Sends now, or keeps it for when the other machine is back. "sent" or "waiting"."""
    from . import channels
    text = (text or "").strip()[:20000]
    if not text:
        return "sent"
    try:
        channels.send_text(cid, text)
        return "sent"
    except Exception as e:  # noqa: BLE001 - sorted out below
        if not _can_wait(cid, e):
            raise
        why = str(e)
    mid = channels.state_add_message(cid, None, text, sent=True, waiting=True)
    channels.note_waiting([mid], why)
    _save_outbox(outbox() + [{"id": mid, "channel": cid, "text": text}])
    return "waiting"


def send_files(cid, files):
    from . import channels
    try:
        channels.send_files(cid, files)
        for f in files:
            channels.state_add_message(cid, None, os.path.basename(f), True, file=f)
        return "sent"
    except Exception as e:  # noqa: BLE001
        if not _can_wait(cid, e):
            raise
        why = str(e)
    box = outbox()
    ids = []
    for f in files:
        mid = channels.state_add_message(cid, None, os.path.basename(f), True, file=f, waiting=True)
        ids.append(mid)
        box.append({"id": mid, "channel": cid, "file": f})
    channels.note_waiting(ids, why)
    _save_outbox(box)
    return "waiting"


def flush_outbox():
    """(the service, now and then) Sends what waits, oldest first, per channel."""
    from . import channels
    box = outbox()
    if not box:
        return
    left, stuck, done = [], set(), []
    for item in box:
        cid = item.get("channel")
        if cid in stuck:
            left.append(item)
            continue
        if not state.my_channels().get(cid):
            done.append((item.get("id"), "gone"))  # (the channel was taken away)
            continue
        try:
            if item.get("file"):
                if os.path.isfile(item["file"]):
                    channels.send_files(cid, [item["file"]])
            else:
                channels.send_text(cid, item["text"], record=False)
            done.append((item.get("id"), "sent"))
        except Exception as e:  # noqa: BLE001 - still away: try again later
            stuck.add(cid)
            left.append(item)
            channels.note_waiting([i.get("id") for i in box if i.get("channel") == cid], str(e))
    if len(left) != len(box):
        _save_outbox(left)
        channels.mark_messages(dict(done))
