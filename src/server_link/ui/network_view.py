# SPDX-License-Identifier: GPL-3.0-or-later
"""The network: every machine is a box, every channel a wire between two of them.

A machine's box has a row per channel it's on: a dot on the right when it sends into the
channel, on the left when it receives (both for a two-way channel). The admin drags from
a machine's "New channel" dot onto another machine to make one, then picks its kind and
way; or clicks the dot, double-clicks the empty space or right-clicks anywhere for the
"New channel" window. What a channel is plugged into inside a machine is that machine's own setup."""

from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMenu,
                             QPushButton, QVBoxLayout)

from .. import protocol
from ..node import admin, state
from .graph import Box, Canvas, Port, Wire

NEW = "+new"
OPEN = "+open"  # (the box of channel ends that aren't connected to a machine yet)


def channel_text(ch):
    t = protocol.CHANNEL_TYPES[ch["type"]]["label"]
    return f"{ch['name']} ({t})" if ch.get("name") else t


class NewChannel(QDialog):
    """Pick the kind, from where, to where and which way. With only one machine in the
    network it says how to get a second one."""

    def __init__(self, parent, plan, a=None, b=None, kind=None):
        super().__init__(parent)
        self.setWindowTitle("New channel")
        self.setMinimumWidth(380)
        self.wants_vm = False
        members = plan.get("members", {})
        lay = QVBoxLayout(self)
        if len(members) < 2:
            msg = QLabel("Only this computer is in the network so far. You can still make channels now and "
                         "connect their other end later, when another computer joins with the network code "
                         "(or make a virtual machine).")
            msg.setWordWrap(True)
            lay.addWidget(msg)
            vm = QPushButton("Make a virtual machine…")
            vm.clicked.connect(self.go_vm)
            lay.addWidget(vm)
        form = QFormLayout()
        lay.addLayout(form)
        self.kind = QComboBox()
        for k, spec in protocol.CHANNEL_TYPES.items():
            self.kind.addItem(spec["label"], k)
        if kind:
            self.kind.setCurrentIndex(max(0, self.kind.findData(kind)))
        self.a, self.b = QComboBox(), QComboBox()
        for did, m in members.items():
            self.a.addItem(m.get("name", "?"), did)
            self.b.addItem(m.get("name", "?"), did)
        self.a.addItem("Not connected yet", "")
        self.b.addItem("Not connected yet", "")
        self.a.setCurrentIndex(max(0, self.a.findData(a)) if a else 0)
        if b is not None and self.b.findData(b) >= 0 and b != a:
            self.b.setCurrentIndex(self.b.findData(b))
        else:
            other = next((i for i in range(self.b.count()) if self.b.itemData(i) != self.a.currentData()), 0)
            self.b.setCurrentIndex(other)
        self.way = QComboBox()
        self.way.addItem("One way (from → to)", False)
        self.way.addItem("Both ways", True)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Optional, like \"Sister's webcam\"")
        form.addRow("Kind", self.kind)
        form.addRow("From", self.a)
        form.addRow("To", self.b)
        form.addRow("Way", self.way)
        form.addRow("Name", self.name)
        self.error = QLabel("")
        self.error.setStyleSheet("color:#d9534f")
        lay.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Make it")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        for c in (self.a, self.b):
            c.currentIndexChanged.connect(self.check)
        self.check()

    def check(self):
        same = bool(self.a.currentData()) and self.a.currentData() == self.b.currentData()
        self.error.setText("Pick two different machines (or leave an end not connected yet)." if same else "")
        self.ok.setEnabled(not same)

    def go_vm(self):
        self.wants_vm = True
        self.reject()

    def values(self):
        return (self.kind.currentData(), self.a.currentData(), self.b.currentData(), self.way.currentData(),
                self.name.text())


class NetworkView(Canvas):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.plan, self.info, self.me = {}, {}, None
        self.connect.connect(self.made)
        self.moved_many.connect(self.boxes_moved)
        self.rewired.connect(self.rewire)
        self.dropped.connect(self.dropped_wire)
        self.menu.connect(self.context)
        self.failed = None  # (set by the page: shows an error)
        self.show_vms = None  # (set by the page: goes to the Virtual machines tab)

    def load(self, plan, info, me, is_admin):
        if (plan, info, is_admin) == (self.plan, self.info, self.editable):
            return
        picked = self.picked_all()
        self.plan, self.info, self.me, self.editable = plan, info, me, is_admin
        self.clear()
        members = plan.get("members", {})
        chans = plan.get("channels", {})
        for did, m in members.items():
            ports = []
            for cid, ch in chans.items():
                if did not in (ch["a"], ch["b"]):
                    continue
                sends = did == ch["a"] or ch.get("both")
                gets = did == ch["b"] or ch.get("both")
                other_id = ch["b"] if did == ch["a"] else ch["a"]
                other = members.get(other_id, {}).get("name", "?") if other_id else "not connected yet"
                way = "↔" if ch.get("both") else ("→" if did == ch["a"] else "←")
                ports.append(Port(cid, f"{channel_text(ch)} {way} {other}",
                                  protocol.CHANNEL_TYPES[ch["type"]]["color"], left=gets, right=sends))
            if is_admin:
                ports.append(Port(NEW, "New channel: click, or drag to a machine", "#8c8c8c", right=True))
            info = self.info.get(did) or {}
            tags = [protocol.KINDS.get(m.get("kind"), "?")]
            if did == plan.get("admin"):
                tags.append("admin (made it)")
            elif did in state.admins(plan):
                tags.append("admin")
            if did == me:
                tags.append("this one")
            foot = []
            if info.get("online"):
                if m.get("kind") == "server":
                    foot.append("takes the admin's setup by itself")
                else:
                    foot.append("auto-accept on" if info.get("auto_accept") else "answers suggestions itself")
                sug = info.get("suggestion")
                if sug and sug != "none":
                    foot.append({"waiting": "suggestion waiting", "applied": "suggestion taken",
                                 "declined": "suggestion declined"}.get(sug, sug))
            else:
                foot.append("can't be reached")
            box = Box(self, did, m.get("name", "?"), " · ".join(tags), ports, width=300,
                      movable=is_admin, footer=" · ".join(foot), online=bool(info.get("online")))
            self.add_box(box, m.get("x", 0), m.get("y", 0))
        open_ports = []
        for cid, ch in chans.items():
            if ch["a"] and ch["b"]:
                continue
            ends = [members.get(ch[e], {}).get("name") for e in ("a", "b") if ch[e]]
            open_ports.append(Port(cid, f"{channel_text(ch)}" + (f" · {ends[0]}" if ends else ""),
                                   protocol.CHANNEL_TYPES[ch["type"]]["color"],
                                   left=not ch["b"] or bool(ch.get("both")), right=not ch["a"] or bool(ch.get("both"))))
        if open_ports:
            box = Box(self, OPEN, "Not connected yet", "drag a dot onto a machine to connect it", open_ports,
                      width=300, movable=False, footer="")
            self.add_box(box, plan.get("network", {}).get("open_x", -420), plan.get("network", {}).get("open_y", 0))
        for cid, ch in chans.items():
            if not ch["a"] and not ch["b"]:
                continue  # (only its dots on the "not connected yet" box)
            self.add_wire(Wire(self, cid, (ch["a"] or OPEN, cid), (ch["b"] or OPEN, cid),
                               protocol.CHANNEL_TYPES[ch["type"]]["color"],
                               label=channel_text(ch), both=bool(ch.get("both"))))
        self.done(picked)

    def made(self, src, dst):
        if not self.editable:
            return
        if src[0] == OPEN and dst[0] in self.plan.get("members", {}):
            self.run(admin.set_channel, src[1], a=dst[0])
            return
        if dst[0] == OPEN and src[0] in self.plan.get("members", {}) and dst[1]:
            self.run(admin.set_channel, dst[1], b=src[0])
            return
        if src[1] != NEW:
            return
        if dst[0] == OPEN:
            self.new_channel(src[0], "")
            return
        a, b = src[0], dst[0]
        m = QMenu(self)
        names = self.plan["members"]
        for kind, spec in protocol.CHANNEL_TYPES.items():
            sub = m.addMenu(spec["label"].replace("&", "&&"))
            sub.addAction(f"{names[a]['name']} → {names[b]['name']}".replace("&", "&&"), lambda k=kind: self.add(k, a, b, False))
            sub.addAction(f"{names[a]['name']} ↔ {names[b]['name']} (both ways)".replace("&", "&&"), lambda k=kind: self.add(k, a, b, True))
        m.exec(QCursor.pos())

    def add(self, kind, a, b, both):
        self.run(admin.add_channel, kind, a, b, both)

    def new_channel(self, a=None, b=None):
        if not self.editable:
            if self.failed:
                self.failed("Only the network's admin makes channels.")
            return
        d = NewChannel(self, self.plan, a or self.me, b)
        if d.exec():
            kind, a, b, both, name = d.values()
            self.run(admin.add_channel, kind, a, b, both, name)
        elif d.wants_vm and self.show_vms:
            self.show_vms()

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        while item is not None and not isinstance(item, Box):
            item = item.parentItem()
        if item is None:
            self.new_channel()
            return
        super().mouseDoubleClickEvent(event)

    def boxes_moved(self, moves):
        moves = [(d, x, y) for d, x, y in moves if d in self.plan.get("members", {})]
        if self.editable and moves:
            self.run(admin.move_many, moves)

    def rewire(self, cid, dst, scene_pos, global_pos):
        """A channel's arriving end was taken to another machine (or let go: not connected yet)."""
        if not self.editable or cid not in self.plan.get("channels", {}):
            return
        target = dst[0] if dst and dst[0] in self.plan["members"] else ""
        ch = self.plan["channels"][cid]
        if target and target == ch["a"]:
            if self.failed:
                self.failed("A channel goes between two different machines.")
            return
        self.run(admin.set_channel, cid, b=target)

    def dropped_wire(self, wire, scene_pos, global_pos):
        box, port, output = wire
        if not self.editable:
            return
        if port == NEW and box in self.plan.get("members", {}):
            self.new_channel(box, "")

    def context(self, kind, key, scene_pos, global_pos):
        if kind == "port":
            if key[1] == NEW:
                self.new_channel(key[0])
            return
        if kind in ("", "box") and global_pos is not None:
            m = QMenu(self)
            m.addAction("New channel…", lambda: self.new_channel(key if kind == "box" else None))
            m.exec(global_pos)
            return
        if not self.editable:
            return
        if kind == "delete:many":
            for t, k in key:
                if t == "wire" and k in self.plan.get("channels", {}):
                    self.run(admin.remove_channel, k)
            return
        if kind == "wire" and global_pos is not None:
            m = QMenu(self)
            ch = self.plan["channels"][key]
            m.addAction("One way only" if ch.get("both") else "Both ways",
                        lambda: self.run(admin.set_channel, key, both=not ch.get("both")))
            if not ch.get("both"):
                m.addAction("Turn it around", lambda: self.run(admin.set_channel, key, flip=True))
            m.addSeparator()
            m.addAction("Delete this channel", lambda: self.run(admin.remove_channel, key))
            m.exec(global_pos)

    def run(self, fn, *args, **kw):
        try:
            fn(*args, **kw)
        except admin.AdminError as e:
            if self.failed:
                self.failed(str(e))
