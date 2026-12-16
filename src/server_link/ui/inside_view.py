# SPDX-License-Identifier: GPL-3.0-or-later
"""Inside one machine: what its channels are plugged into.

Each channel that reaches this machine is a "From …" box (its dot on the right gives what
arrives); each channel it may send into is a "To …" box (plug something into its left
dot to send). Between them go the things on the machine: a chat, a folder, and (from
Audio Nodes) cameras, microphones, speakers, effects… Nothing is sent or taken that isn't
wired here. Right-click a box to lock it: the admin's suggestions never touch it."""

import copy
import os
import secrets

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMenu

from .. import paths, protocol
from ..node import setup as setups
from .graph import Box, Canvas, Port, Wire

# the inside nodes Server Link runs itself: (inputs, outputs) as [(label, channel kind)]
BUILTIN = {
    "chat": {"title": "Chat", "in": [("Messages in", "text")], "out": [("What you type", "text")],
             "help": "Messages that arrive show up in Server Link's Messages; what you type there goes out"},
    "folder": {"title": "Folder", "in": [("Files in", "files")], "out": [("Files you send", "files")],
               "help": "Files that arrive are saved here (up to a limit); Send files… sends from here"},
}


def ports_used(setup, nid):
    ins = {link[3] for link in setup["links"] if link[1] == nid}
    outs = {link[2] for link in setup["links"] if link[0] == nid}
    return ins, outs


class InsideView(Canvas):
    """changed(setup): the person (or the admin drafting a suggestion) changed it.
    locks_changed(locks)."""
    changed = pyqtSignal(object)
    locks_changed = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup, self.locks, self.channels, self.names = setups.empty(), [], {}, {}
        self.can_lock = False
        self.connect.connect(self.made)
        self.moved.connect(self.box_moved)
        self.menu.connect(self.context)
        self.failed = None

    def load(self, setup, channels, names, editable, locks=(), can_lock=False):
        """channels: this machine's channels {id: {..., "other", "send", "receive"}}."""
        setup = setups.clean(setup)
        key = (setup, dict(channels), dict(names), editable, list(locks), can_lock)
        if getattr(self, "_key", None) == key:
            return
        self._key = copy.deepcopy(key)
        picked = self.picked_now()
        self.setup, self.channels, self.names = setup, channels, names
        self.editable, self.locks, self.can_lock = editable, list(locks), can_lock
        self.clear()
        for nid, n in setup["nodes"].items():
            self.add_box(self.box_for(nid, n), n["x"], n["y"])
        for i, (a, b, pa, pb) in enumerate(setup["links"]):
            color = self.port_color(a, "o", pa)
            self.add_wire(Wire(self, i, (a, f"o{pa}"), (b, f"i{pb}"), color))
        self.done(picked)

    # ------------------------------------------------------------------ boxes
    def kind_of(self, nid, side, index):
        n = self.setup["nodes"].get(nid)
        if not n:
            return None
        if n["type"] in (setups.CHANNEL_IN, setups.CHANNEL_OUT):
            return (self.channels.get(n["props"].get("channel")) or {}).get("type")
        spec = BUILTIN.get(n["type"])
        if spec:
            rows = spec["in" if side == "i" else "out"]
            return rows[index][1] if index < len(rows) else None
        return None  # (an Audio Nodes node: whatever it is)

    def port_color(self, nid, side, index):
        kind = self.kind_of(nid, side, index)
        return protocol.CHANNEL_TYPES.get(kind, {}).get("color", "#9a9a9a")

    def box_for(self, nid, n):
        locked = nid in self.locks
        t = n["type"]
        if t in (setups.CHANNEL_IN, setups.CHANNEL_OUT):
            cid = n["props"].get("channel")
            ch = self.channels.get(cid)
            if ch:
                kind = protocol.CHANNEL_TYPES[ch["type"]]
                other = self.names.get(ch["other"], "?")
                name = f" \"{ch['name']}\"" if ch.get("name") else ""
                if t == setups.CHANNEL_IN:
                    title, sub, ports = f"From {other}", f"{kind['label']}{name}", [Port("o0", "arrives", kind["color"], right=True)]
                else:
                    title, sub, ports = f"To {other}", f"{kind['label']}{name}", [Port("i0", "goes out", kind["color"], left=True)]
                return Box(self, nid, title, sub, ports, width=210, color=kind["color"], movable=self.editable,
                           locked=locked)
            return Box(self, nid, "A channel that's gone", "the admin removed it", [], width=210,
                       movable=self.editable, locked=locked)
        spec = BUILTIN.get(t)
        if spec:
            ports = [Port(f"i{i}", lab, protocol.CHANNEL_TYPES[k]["color"], left=True) for i, (lab, k) in enumerate(spec["in"])]
            ports += [Port(f"o{i}", lab, protocol.CHANNEL_TYPES[k]["color"], right=True) for i, (lab, k) in enumerate(spec["out"])]
            sub = ""
            if t == "folder":
                path = n["props"].get("path") or paths.received()
                limit = n["props"].get("limit_gb")
                sub = path.replace(os.path.expanduser("~"), "~") + (f" · up to {limit} GB" if limit else "")
            return Box(self, nid, n["props"].get("#title") or spec["title"], sub, ports, width=230,
                       movable=self.editable, locked=locked)
        # an Audio Nodes node
        ins, outs = ports_used(self.setup, nid)
        ports = [Port(f"i{i}", f"in {i + 1}", "#9a9a9a", left=True) for i in range(max(ins | {0}) + 1)]
        ports += [Port(f"o{i}", f"out {i + 1}", "#9a9a9a", right=True) for i in range(max(outs | {0}) + 1)]
        return Box(self, nid, n["props"].get("#title") or t.replace("-", " ").capitalize(), "Audio Nodes", ports,
                   width=200, movable=self.editable, locked=locked)

    # ------------------------------------------------------------------ changes
    def emit(self):
        self._key = None
        self.changed.emit(copy.deepcopy(self.setup))

    def made(self, src, dst):
        if not self.editable or not src[1] or not dst[1]:
            return
        a, pa = src[0], int(src[1][1:])
        b, pb = dst[0], int(dst[1][1:])
        ka, kb = self.kind_of(a, "o", pa), self.kind_of(b, "i", pb)
        if ka and kb and ka != kb:
            if self.failed:
                self.failed(f"{protocol.CHANNEL_TYPES[ka]['label']} can't go into "
                            f"{protocol.CHANNEL_TYPES[kb]['label'].lower()}.")
            return
        if a in self.locks or b in self.locks:
            if self.failed:
                self.failed("That box is locked. Unlock it first (right-click it).")
            return
        link = [a, b, pa, pb]
        if link not in self.setup["links"]:
            self.setup["links"].append(link)
            self.emit()

    def box_moved(self, nid, x, y):
        n = self.setup["nodes"].get(nid)
        if self.editable and n and (round(x), round(y)) != (round(n["x"]), round(n["y"])):
            n["x"], n["y"] = float(x), float(y)
            self.emit()

    def add_node(self, kind, props, pos):
        nid = secrets.token_hex(3)
        self.setup["nodes"][nid] = {"type": kind, "x": float(pos.x()), "y": float(pos.y()), "props": props}
        self.emit()

    def context(self, kind, key, scene_pos, global_pos):
        if kind == "delete:box":
            return self.delete_box(key)
        if kind == "delete:wire":
            return self.delete_wire(key)
        if global_pos is None:
            return
        m = QMenu(self)
        if kind == "box":
            if self.can_lock:
                locked = key in self.locks
                m.addAction("Unlock" if locked else "Lock (suggestions never touch it)", lambda: self.toggle_lock(key))
            if self.editable:
                n = self.setup["nodes"].get(key, {})
                if n.get("type") == "folder":
                    m.addAction("Pick the folder…", lambda: self.pick_folder(key))
                    m.addAction("Size limit…", lambda: self.folder_limit(key))
                m.addAction("Remove", lambda: self.delete_box(key))
        elif kind == "wire":
            if self.editable:
                m.addAction("Remove this wire", lambda: self.delete_wire(key))
        elif self.editable:
            have = {(n["type"], n["props"].get("channel")) for n in self.setup["nodes"].values()}
            got = m.addMenu("What arrives from a channel")
            send = m.addMenu("Send into a channel")
            for cid, ch in self.channels.items():
                label = f"{self.names.get(ch['other'], '?')}: {protocol.CHANNEL_TYPES[ch['type']]['label']}" + (
                    f" \"{ch['name']}\"" if ch.get("name") else "")
                if ch.get("receive") and (setups.CHANNEL_IN, cid) not in have:
                    got.addAction(label, lambda c=cid: self.add_node(setups.CHANNEL_IN, {"channel": c}, scene_pos))
                if ch.get("send") and (setups.CHANNEL_OUT, cid) not in have:
                    send.addAction(label, lambda c=cid: self.add_node(setups.CHANNEL_OUT, {"channel": c}, scene_pos))
            got.setEnabled(not got.isEmpty())
            send.setEnabled(not send.isEmpty())
            m.addSeparator()
            m.addAction("Chat", lambda: self.add_node("chat", {}, scene_pos))
            m.addAction("Folder", lambda: self.add_node("folder", {"path": paths.received(), "limit_gb": "20"},
                                                        scene_pos))
        if not m.isEmpty():
            m.exec(global_pos)

    def delete_box(self, nid):
        if not self.editable or nid in self.locks:
            return
        self.setup["nodes"].pop(nid, None)
        self.setup["links"] = [lk for lk in self.setup["links"] if nid not in (lk[0], lk[1])]
        self.emit()

    def delete_wire(self, index):
        if not self.editable or not (0 <= index < len(self.setup["links"])):
            return
        lk = self.setup["links"][index]
        if lk[0] in self.locks or lk[1] in self.locks:
            return
        self.setup["links"].pop(index)
        self.emit()

    def toggle_lock(self, nid):
        locks = set(self.locks)
        locks ^= {nid}
        self._key = None
        self.locks_changed.emit(sorted(locks))

    def pick_folder(self, nid):
        path = QFileDialog.getExistingDirectory(self, "Where arriving files go",
                                                self.setup["nodes"][nid]["props"].get("path") or paths.received())
        if path:
            self.setup["nodes"][nid]["props"]["path"] = path
            self.emit()

    def folder_limit(self, nid):
        props = self.setup["nodes"][nid]["props"]
        gb, ok = QInputDialog.getDouble(self, "Size limit", "Keep at most this many GB of arriving files "
                                        "(0 = no limit):", float(props.get("limit_gb") or 0), 0, 1e6, 1)
        if ok:
            props["limit_gb"] = f"{gb:g}" if gb else ""
            self.emit()
