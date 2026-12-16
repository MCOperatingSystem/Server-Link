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
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QInputDialog, QLabel, QLineEdit,
                             QMenu, QPushButton, QVBoxLayout, QWidget)

from .. import paths, protocol
from ..media import catalog
from ..media.compile import CHANNEL_OPTS
from ..node import setup as setups
from .graph import Box, Canvas, Port, Wire

KIND_COLORS = {k: v["color"] for k, v in protocol.CHANNEL_TYPES.items()}
KIND_COLORS["onoff"] = "#c9a227"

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
        self.problems = {}
        self.connect.connect(self.made)
        self.moved.connect(self.box_moved)
        self.menu.connect(self.context)
        self.failed = None

    def load(self, setup, channels, names, editable, locks=(), can_lock=False, problems=None):
        """channels: this machine's channels {id: {..., "other", "send", "receive"}}.
        problems: {node id: what's wrong} from the service."""
        setup = setups.clean(setup)
        self.problems = dict(problems or {})
        key = (setup, dict(channels), dict(names), editable, list(locks), can_lock, self.problems)
        if getattr(self, "_key", None) == key:
            return
        self._key = copy.deepcopy(key)
        picked = self.picked_now()
        names = dict(names)
        names.setdefault("", "nobody yet")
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
        spec = catalog.NODES.get(n["type"])
        if spec:
            rows = spec["ins" if side == "i" else "outs"]
            return rows[index][1] if index < len(rows) else None
        return None

    def port_color(self, nid, side, index):
        return KIND_COLORS.get(self.kind_of(nid, side, index), "#9a9a9a")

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
                    title, sub, ports = "Network input", f"from {other} · {kind['label']}{name}", [
                        Port("o0", "arrives", kind["color"], right=True)]
                else:
                    title, sub, ports = "Network output", f"to {other} · {kind['label']}{name}", [
                        Port("i0", "goes out", kind["color"], left=True)]
                return Box(self, nid, title, sub, ports, width=210, color=kind["color"], movable=self.editable,
                           locked=locked)
            if not cid:
                return Box(self, nid, "Network input" if t == setups.CHANNEL_IN else "Network output",
                           "click it, then pick the channel", [], width=210, movable=self.editable, locked=locked)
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
        spec = catalog.NODES.get(t)
        if spec:
            ports = [Port(f"i{i}", lab, KIND_COLORS.get(k, "#9a9a9a"), left=True) for i, (lab, k) in enumerate(spec["ins"])]
            ports += [Port(f"o{i}", lab, KIND_COLORS.get(k, "#9a9a9a"), right=True) for i, (lab, k) in enumerate(spec["outs"])]
            problem = self.problems.get(nid)
            sub = self.summary(spec, n["props"])
            title = n["props"].get("Note")[:40] if t == "note" and n["props"].get("Note") else spec["title"]
            return Box(self, nid, title, sub, ports, width=220, movable=self.editable, locked=locked,
                       footer=("⚠ " + problem[:60]) if problem else "")
        # something this version doesn't know
        ins, outs = ports_used(self.setup, nid)
        ports = [Port(f"i{i}", f"in {i + 1}", "#9a9a9a", left=True) for i in range(max(ins | {0}) + 1)]
        ports += [Port(f"o{i}", f"out {i + 1}", "#9a9a9a", right=True) for i in range(max(outs | {0}) + 1)]
        return Box(self, nid, t.replace("-", " ").capitalize(), "needs a newer Server Link", ports,
                   width=200, movable=self.editable, locked=locked)

    @staticmethod
    def summary(spec, props):
        """One line of its settings, for under the title."""
        bits = []
        for o in spec["opts"][:2]:
            v = props.get(o.key, o.default)
            if o.kind == "choice":
                try:
                    v = dict(o.choices()).get(v, v)
                except Exception:  # noqa: BLE001 - a device list that can't be read here
                    pass
            elif o.kind == "toggle":
                v = o.label if catalog.on(props, o.key, o.default == "1") else ""
            elif o.kind in ("file", "folder"):
                v = os.path.basename(v) if v else ""
            elif v not in ("", None):
                v = f"{v}{o.unit and ' ' + o.unit}"
            if v:
                bits.append(str(v))
        return " · ".join(bits)[:48]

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
        if global_pos is None or kind == "port":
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
            got = m.addMenu("Network input (what arrives)")
            send = m.addMenu("Network output (what goes out)")
            for cid, ch in self.channels.items():
                label = f"{self.names.get(ch['other'], '?')}: {protocol.CHANNEL_TYPES[ch['type']]['label']}" + (
                    f" \"{ch['name']}\"" if ch.get("name") else "")
                if ch.get("receive") and (setups.CHANNEL_IN, cid) not in have:
                    got.addAction(label, lambda c=cid: self.add_node(setups.CHANNEL_IN, {"channel": c}, scene_pos))
                if ch.get("send") and (setups.CHANNEL_OUT, cid) not in have:
                    send.addAction(label, lambda c=cid: self.add_node(setups.CHANNEL_OUT, {"channel": c}, scene_pos))
            for menu, t in ((got, setups.CHANNEL_IN), (send, setups.CHANNEL_OUT)):
                if menu.isEmpty():
                    menu.addAction("No channel for it yet: pick one later" if not self.channels else
                                   "Every channel already has one: add a blank one",
                                   lambda t=t: self.add_node(t, {"channel": ""}, scene_pos))
            m.addSeparator()
            m.addAction("Chat", lambda: self.add_node("chat", {}, scene_pos))
            m.addAction("Folder", lambda: self.add_node("folder", {"path": paths.received(), "limit_gb": "20"},
                                                        scene_pos))
            m.addSeparator()
            for group in catalog.GROUPS:
                sub = m.addMenu(group)
                for t, spec in catalog.NODES.items():
                    if spec["group"] == group and not spec.get("hidden"):
                        sub.addAction(spec["title"], lambda t=t, spec=spec: self.add_node(
                            t, {o.key: o.default for o in spec["opts"] if o.default != ""}, scene_pos))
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


class Settings(QWidget):
    """The picked box's settings, next to the inside view."""

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.setMinimumWidth(260)
        self.lay = QVBoxLayout(self)
        self.nid = None
        view.picked.connect(self.pick)
        self.pick("", None)

    def clear(self):
        while self.lay.count():
            item = self.lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def note(self, text, muted=False):
        lab = QLabel(text)
        lab.setWordWrap(True)
        if muted:
            lab.setObjectName("muted")
        self.lay.addWidget(lab)
        return lab

    def pick(self, kind, key):
        self.clear()
        self.nid = key if kind == "box" else None
        n = self.view.setup["nodes"].get(self.nid) if self.nid else None
        if not n:
            self.note("<b>Inside this computer</b>")
            self.note("Right-click the empty space to add a box: what arrives from a channel, what to send into one, "
                      "a chat, a folder, a camera, the microphone, effects… Drag from a dot on the right to a dot on "
                      "the left to wire them. Click a box for its settings.", True)
            self.lay.addStretch()
            return
        t = n["type"]
        spec = catalog.NODES.get(t)
        title = spec["title"] if spec else BUILTIN.get(t, {}).get("title") or {
            setups.CHANNEL_IN: "Network input", setups.CHANNEL_OUT: "Network output"}.get(t, t)
        self.note(f"<b style='font-size:12pt'>{title}</b>")
        if self.nid in self.view.locks:
            self.note("🔒 Locked: the admin's suggestions don't touch it.", True)
        problem = self.view.problems.get(self.nid)
        if problem:
            self.note(f"<span style='color:#d9534f'>{problem}</span>")
        opts = []
        if spec:
            opts = spec["opts"]
        elif t == "folder":
            opts = [catalog.Opt("path", "Folder", "folder", paths.received()),
                    catalog.Opt("limit_gb", "Keep at most (GB, 0 = no limit)", "number", "20", lo=0, hi=100000)]
        if t in (setups.CHANNEL_IN, setups.CHANNEL_OUT):
            way = "receive" if t == setups.CHANNEL_IN else "send"
            names = self.view.names
            pick = [(cid, f"{'from' if way == 'receive' else 'to'} {names.get(ch['other'], '?')}: "
                          f"{protocol.CHANNEL_TYPES[ch['type']]['label']}" + (f" \"{ch['name']}\"" if ch.get("name") else ""))
                    for cid, ch in self.view.channels.items() if ch.get(way)]
            if not n["props"].get("channel"):
                pick = [("", "Pick a channel…")] + pick
            opts = [catalog.Opt("channel", "Channel", "choice", "", choices=lambda p=pick: p)]
        if t == setups.CHANNEL_OUT:
            ch = self.view.channels.get(n["props"].get("channel")) or {}
            opts = opts + CHANNEL_OPTS.get(ch.get("type"), [])
            if ch.get("type") == "video":
                self.note("Sent at up to 4K. The graphics card does the work when it can.", True)
        if not opts:
            self.note("Nothing to set.", True)
        editable = self.view.editable and self.nid not in self.view.locks
        for o in opts:
            self.add_opt(n, o, editable)
        cmd = (n["props"].get("command") or "").strip()
        if t == "runcmd" and cmd and self.view.can_lock:
            from ..node import state
            if not state.command_allowed(cmd):
                self.note("This command came in the admin's suggestion. It only runs once you allow it.")
                allow = QPushButton("Allow this command")
                allow.clicked.connect(lambda: (state.allow_command(cmd), self.pick("box", self.nid)))
                self.lay.addWidget(allow)
            else:
                self.note("Allowed: it runs when text arrives.", True)
        self.lay.addStretch()

    def add_opt(self, n, o, editable):
        props = n["props"]
        val = props.get(o.key, o.default)
        self.note(o.label + (f" ({o.unit})" if o.unit else ""))
        if o.kind == "choice":
            w = QComboBox()
            try:
                choices = list(o.choices())
            except Exception:  # noqa: BLE001
                choices = []
            if val and val not in dict(choices):
                choices.append((val, val))
            for k, label in choices:
                w.addItem(label, k)
            w.setCurrentIndex(max(0, w.findData(val)))
            w.currentIndexChanged.connect(lambda _: self.set(o.key, w.currentData()))
        elif o.kind == "toggle":
            w = QCheckBox("On")
            w.setChecked(catalog.on(props, o.key, o.default == "1"))
            w.toggled.connect(lambda v: self.set(o.key, "1" if v else "0"))
        elif o.kind == "number":
            w = QDoubleSpinBox()
            w.setRange(o.lo if o.lo is not None else -1e9, o.hi if o.hi is not None else 1e9)
            w.setDecimals(2 if (o.step or 1) < 1 else 0)
            w.setSingleStep(o.step or 1)
            w.setValue(catalog.num(props, o.key, float(o.default or 0)))
            w.editingFinished.connect(lambda: self.set(o.key, f"{w.value():g}"))
        elif o.kind in ("file", "folder"):
            w = QPushButton(os.path.basename(val) or "Pick…")
            w.clicked.connect(lambda: self.pick_path(o))
        else:
            w = QLineEdit(val)
            w.editingFinished.connect(lambda: self.set(o.key, w.text()))
        w.setEnabled(editable)
        self.lay.addWidget(w)

    def pick_path(self, o):
        n = self.view.setup["nodes"].get(self.nid)
        if not n:
            return
        cur = n["props"].get(o.key) or os.path.expanduser("~")
        if o.kind == "folder":
            path = QFileDialog.getExistingDirectory(self, o.label, cur)
        else:
            path, _ = QFileDialog.getOpenFileName(self, o.label, cur)
        if path:
            self.set(o.key, path)
            self.pick("box", self.nid)

    def set(self, key, value):
        n = self.view.setup["nodes"].get(self.nid)
        if n and self.view.editable and n["props"].get(key) != value:
            n["props"][key] = value
            self.view.emit()
