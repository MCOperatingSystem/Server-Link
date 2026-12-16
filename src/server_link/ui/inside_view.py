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
from .addmenu import AddMenu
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
        self.moved_many.connect(self.boxes_moved)
        self.menu.connect(self.context)
        self.rewired.connect(self.rewire)
        self.dropped.connect(self.dropped_wire)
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
        picked = getattr(self, "after_load", None) or [p for p in self.picked_all() if p[0] == "box"]
        self.after_load = None
        names = dict(names)
        names.setdefault("", "nobody yet")
        self.setup, self.channels, self.names = setup, channels, names
        self.editable, self.locks, self.can_lock = editable, list(locks), can_lock
        self.clear()
        self.empty_text = self.empty_hint()
        for nid, n in setup["nodes"].items():
            self.add_box(self.box_for(nid, n), n["x"], n["y"])
        for i, (a, b, pa, pb) in enumerate(setup["links"]):
            color = self.port_color(a, "o", pa)
            self.add_wire(Wire(self, i, (a, f"o{pa}"), (b, f"i{pb}"), color))
        self.done(picked)

    def empty_hint(self):
        if not self.editable:
            return "Nothing set up inside yet."
        lines = []
        for cid, ch in self.channels.items():
            kind = protocol.CHANNEL_TYPES.get(ch.get("type"), {}).get("label", ch.get("type"))
            name = f"{ch['name']} ({kind})" if ch.get("name") else kind
            other = self.names.get(ch.get("other") or "", "nobody yet")
            how = "both ways with" if ch.get("send") and ch.get("receive") else ("to" if ch.get("send") else "from")
            lines.append(f"{name} {how} {other}")
        head = "Nothing is set up here yet: nothing arrives or leaves."
        if lines:
            return (head + "\n\nChannels of this machine:\n" + "\n".join(lines[:8]) + ("\n…" if len(lines) > 8 else "")
                    + "\n\nRight-click (or Shift+A) and pick Network input / Network output to use one.")
        return head + "\n\nRight-click (or Shift+A) to add a box. The admin makes channels to other machines."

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
            return Box(self, nid, n["props"].get("#label") or n["props"].get("#title") or spec["title"], sub, ports, width=230,
                       movable=self.editable, locked=locked)
        spec = catalog.NODES.get(t)
        if spec:
            ports = [Port(f"i{i}", lab, KIND_COLORS.get(k, "#9a9a9a"), left=True) for i, (lab, k) in enumerate(spec["ins"])]
            ports += [Port(f"o{i}", lab, KIND_COLORS.get(k, "#9a9a9a"), right=True) for i, (lab, k) in enumerate(spec["outs"])]
            problem = self.problems.get(nid)
            sub = self.summary(spec, n["props"])
            title = n["props"].get("Note")[:40] if t == "note" and n["props"].get("Note") else spec["title"]
            title = n["props"].get("#label") or title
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

    def ports_of(self, nid, side):
        """[(index, kind)] of a box's inputs ("i") or outputs ("o")."""
        n = self.setup["nodes"].get(nid)
        if not n:
            return []
        if n["type"] in (setups.CHANNEL_IN, setups.CHANNEL_OUT):
            has = (n["type"] == setups.CHANNEL_IN) == (side == "o")
            return [(0, self.kind_of(nid, side, 0))] if has else []
        spec = BUILTIN.get(n["type"])
        if spec:
            return [(i, k) for i, (_, k) in enumerate(spec["in" if side == "i" else "out"])]
        spec = catalog.NODES.get(n["type"])
        if spec:
            return [(i, k) for i, (_, k) in enumerate(spec["ins" if side == "i" else "outs"])]
        return []

    def fitting(self, nid, side, kind):
        """The port of that box a wire of that kind goes into: a free one first."""
        ok = [i for i, k in self.ports_of(nid, side) if not kind or not k or k == kind]
        if not ok:
            return None
        used = {lk[3] if side == "i" else lk[2] for lk in self.setup["links"]
                if lk[1 if side == "i" else 0] == nid}
        return next((i for i in ok if i not in used), ok[0])

    def link_for(self, src, dst):
        """[a, b, pa, pb] for a wire from src to dst ((box, "oN"/None), (box, "iN"/None)), or a reason."""
        a, b = src[0], dst[0]
        if a == b:
            return "A box can't be wired into itself."
        if src[1] is None and dst[1] is None:
            return None
        if src[1] is None:
            pb = int(dst[1][1:])
            pa = self.fitting(a, "o", self.kind_of(b, "i", pb))
        else:
            pa = int(src[1][1:])
        if dst[1] is None:
            pb = self.fitting(b, "i", self.kind_of(a, "o", pa))
        elif src[1] is not None:
            pb = int(dst[1][1:])
        if pa is None or pb is None:
            kind = self.kind_of(a, "o", pa) if pa is not None else self.kind_of(b, "i", pb)
            label = protocol.CHANNEL_TYPES.get(kind, {}).get("label", "That")
            return f"{label} can't go into that box."
        ka, kb = self.kind_of(a, "o", pa), self.kind_of(b, "i", pb)
        if ka and kb and ka != kb:
            return (f"{protocol.CHANNEL_TYPES[ka]['label']} can't go into "
                    f"{protocol.CHANNEL_TYPES[kb]['label'].lower()}.")
        if a in self.locks or b in self.locks:
            return "That box is locked. Unlock it first (right-click it)."
        return [a, b, pa, pb]

    def say(self, text):
        if self.failed and text:
            self.failed(text)

    def made(self, src, dst):
        if not self.editable:
            return
        link = self.link_for(src, dst)
        if not isinstance(link, list):
            return self.say(link)
        if link not in self.setup["links"]:
            self.setup["links"].append(link)
            self.emit()

    def rewire(self, index, dst, scene_pos, global_pos):
        """A wire's input end was taken somewhere else (or dropped on empty space)."""
        if not self.editable or not (0 <= index < len(self.setup["links"])):
            return
        old = self.setup["links"][index]
        if old[1] in self.locks:
            return self.say("That box is locked. Unlock it first (right-click it).")
        src = (old[0], f"o{old[2]}")
        if dst is None:
            self.setup["links"].pop(index)
            self.emit()
            self.dropped_wire((old[0], f"o{old[2]}", True), scene_pos, global_pos)
            return
        link = self.link_for(src, dst)
        if not isinstance(link, list):
            return self.say(link)
        self.setup["links"].pop(index)
        if link not in self.setup["links"]:
            self.setup["links"].append(link)
        self.emit()

    def boxes_moved(self, moves):
        changed = False
        for nid, x, y in moves:
            n = self.setup["nodes"].get(nid)
            if self.editable and n and (round(x), round(y)) != (round(n["x"]), round(n["y"])):
                n["x"], n["y"] = float(x), float(y)
                changed = True
        if changed:
            self.emit()

    def add_node(self, kind, props, pos, wire=None):
        """A new box; wire=(box, port, output): the wire being dragged goes into (or out of) it."""
        nid = secrets.token_hex(3)
        self.setup["nodes"][nid] = {"type": kind, "x": float(pos.x()), "y": float(pos.y()), "props": props}
        if wire:
            box, port, output = wire
            link = self.link_for((box, port), (nid, None)) if output else self.link_for((nid, None), (box, port))
            if isinstance(link, list):
                self.setup["links"].append(link)
        self.emit()
        return nid

    def add_entries(self, pos, wire=None):
        """What the add menu offers: [(group, title, callback)], only what fits the dragged wire."""
        kind = None
        if wire:
            box, port, output = wire
            kind = self.kind_of(box, "o" if output else "i", int(port[1:]))
            if self.setup["nodes"].get(box, {}).get("type") in (setups.CHANNEL_IN, setups.CHANNEL_OUT) and not kind:
                kind = None

        def fits(ins, outs):
            if not wire:
                return True
            rows = ins if wire[2] else outs
            return any(not kind or not k or k == kind for k in rows)

        out = []
        have = {(n["type"], n["props"].get("channel")) for n in self.setup["nodes"].values()}
        for cid, ch in self.channels.items():
            label = f"{self.names.get(ch['other'], '?')}: {protocol.CHANNEL_TYPES[ch['type']]['label']}" + (
                f" \"{ch['name']}\"" if ch.get("name") else "")
            if ch.get("receive") and (setups.CHANNEL_IN, cid) not in have and fits([], [ch["type"]]):
                out.append(("Network input (what arrives)", label,
                            lambda c=cid: self.add_node(setups.CHANNEL_IN, {"channel": c}, pos, wire)))
            if ch.get("send") and (setups.CHANNEL_OUT, cid) not in have and fits([ch["type"]], []):
                out.append(("Network output (what goes out)", label,
                            lambda c=cid: self.add_node(setups.CHANNEL_OUT, {"channel": c}, pos, wire)))
        if not wire:
            out.append(("Network input (what arrives)", "Blank: pick its channel later",
                        lambda: self.add_node(setups.CHANNEL_IN, {"channel": ""}, pos)))
            out.append(("Network output (what goes out)", "Blank: pick its channel later",
                        lambda: self.add_node(setups.CHANNEL_OUT, {"channel": ""}, pos)))
        for t, spec in BUILTIN.items():
            if fits([k for _, k in spec["in"]], [k for _, k in spec["out"]]):
                props = {"path": paths.received(), "limit_gb": "20"} if t == "folder" else {}
                out.append(("", spec["title"], lambda t=t, props=props: self.add_node(t, dict(props), pos, wire)))
        for group in catalog.GROUPS:
            for t, spec in catalog.NODES.items():
                if spec["group"] == group and not spec.get("hidden") and \
                        fits([k for _, k in spec["ins"]], [k for _, k in spec["outs"]]):
                    out.append((group, spec["title"], lambda t=t, spec=spec: self.add_node(
                        t, {o.key: o.default for o in spec["opts"] if o.default != ""}, pos, wire)))
        return out

    def dropped_wire(self, wire, scene_pos, global_pos):
        """A wire dropped on empty space: offer what can take it, and wire the new box up."""
        if not self.editable or global_pos is None:
            return
        AddMenu(self, self.add_entries(scene_pos, wire), "Add and connect:").popup_at(global_pos)

    def context(self, kind, key, scene_pos, global_pos):
        if kind == "delete:many":
            return self.delete_many(key)
        if global_pos is None or kind == "port":
            return
        if kind == "disconnect":
            if self.editable:
                m = QMenu(self)
                m.addAction("Disconnect inputs", lambda: self.disconnect_port(*key))
                m.exec(global_pos)
            return
        m = QMenu(self)
        if kind == "box":
            picked = [k for t, k in self.picked_all() if t == "box"] or [key]
            if self.can_lock:
                locked = key in self.locks
                m.addAction("Unlock" if locked else "Lock (suggestions never touch it)", lambda: self.toggle_lock(key))
            if self.editable:
                n = self.setup["nodes"].get(key, {})
                if n.get("type") == "folder":
                    m.addAction("Pick the folder…", lambda: self.pick_folder(key))
                    m.addAction("Size limit…", lambda: self.folder_limit(key))
                m.addAction("Rename…", lambda: self.rename(key))
                m.addAction("Disconnect", lambda: self.disconnect(picked))
                m.addAction("Duplicate", lambda: self.duplicate(picked))
                m.addSeparator()
                m.addAction(f"Tidy {len(picked)} boxes (Ctrl+L)" if len(picked) > 1 else "Tidy layout (Ctrl+L)",
                            self.tidy)
                if self.last_tidy:
                    m.addAction("Undo tidy (Ctrl+Z)", self.undo_tidy)
                m.addSeparator()
                m.addAction(f"Delete {len(picked)} boxes" if len(picked) > 1 else "Delete",
                            lambda: self.delete_boxes(picked))
        elif kind == "wire":
            if self.editable:
                m.addAction("Remove connection", lambda: self.delete_wire(key))
        elif self.editable:
            AddMenu(self, self.add_entries(scene_pos)).popup_at(global_pos)
            return
        if not m.isEmpty():
            m.exec(global_pos)

    def rename(self, nid):
        n = self.setup["nodes"].get(nid)
        if not n or nid in self.locks:
            return
        name, ok = QInputDialog.getText(self, "Rename", "Name (empty: its usual name):",
                                        text=n["props"].get("#label", ""))
        if ok:
            if name.strip():
                n["props"]["#label"] = name.strip()[:40]
            else:
                n["props"].pop("#label", None)
            self.emit()

    def disconnect(self, nids):
        keep = [lk for lk in self.setup["links"] if not ({lk[0], lk[1]} & set(nids)) or
                lk[0] in self.locks or lk[1] in self.locks]
        if keep != self.setup["links"]:
            self.setup["links"] = keep
            self.emit()

    def disconnect_port(self, nid, port):
        if nid in self.locks:
            return
        pb = int(port[1:])
        self.setup["links"] = [lk for lk in self.setup["links"] if not (lk[1] == nid and lk[3] == pb)]
        self.emit()

    def duplicate(self, nids):
        """Copies of the boxes (and the wires between them), a little down and right."""
        new = {}
        for nid in nids:
            n = self.setup["nodes"].get(nid)
            if not n or n["type"] in (setups.CHANNEL_IN, setups.CHANNEL_OUT) and n["props"].get("channel"):
                continue  # (one box per channel)
            c = copy.deepcopy(n)
            c["x"], c["y"] = n["x"] + 30, n["y"] + 30
            new[nid] = secrets.token_hex(3)
            self.setup["nodes"][new[nid]] = c
        for a, b, pa, pb in list(self.setup["links"]):
            if a in new and b in new:
                self.setup["links"].append([new[a], new[b], pa, pb])
        if new:
            self.emit()
            self.after_load = [("box", k) for k in new.values()]

    def delete_many(self, picked):
        if not self.editable:
            return
        wires = {k for t, k in picked if t == "wire"}
        boxes = {k for t, k in picked if t == "box" and k not in self.locks}
        links = [lk for i, lk in enumerate(self.setup["links"])
                 if not (i in wires and lk[0] not in self.locks and lk[1] not in self.locks)]
        links = [lk for lk in links if lk[0] not in boxes and lk[1] not in boxes]
        for nid in boxes:
            self.setup["nodes"].pop(nid, None)
        if boxes or links != self.setup["links"]:
            self.setup["links"] = links
            self.emit()

    def delete_boxes(self, nids):
        gone = [n for n in nids if n not in self.locks]
        for nid in gone:
            self.setup["nodes"].pop(nid, None)
        self.setup["links"] = [lk for lk in self.setup["links"] if lk[0] not in gone and lk[1] not in gone]
        if gone:
            self.emit()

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
            self.note("Right-click the empty space (or press Shift+A) to add a box: what arrives from a channel, what "
                      "to send into one, a chat, a folder, a camera, the microphone, effects… Type in the menu to find "
                      "one. Drag from a dot on the right to a dot on the left to wire them, or let go on empty space "
                      "to add something that fits. Click a box for its settings.", True)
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
