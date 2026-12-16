# SPDX-License-Identifier: GPL-3.0-or-later
"""The network: every machine is a box, every channel a wire between two of them.

A machine's box has a row per channel it's on: a dot on the right when it sends into the
channel, on the left when it receives (both for a two-way channel). The admin drags from
a machine's "New channel" dot onto another machine to make one, then picks its kind and
way. What a channel is plugged into inside a machine is that machine's own setup."""

from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QMenu

from .. import protocol
from ..node import admin
from .graph import Box, Canvas, Port, Wire

NEW = "+new"


def channel_text(ch):
    t = protocol.CHANNEL_TYPES[ch["type"]]["label"]
    return f"{ch['name']} ({t})" if ch.get("name") else t


class NetworkView(Canvas):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.plan, self.info, self.me = {}, {}, None
        self.connect.connect(self.made)
        self.moved.connect(self.box_moved)
        self.menu.connect(self.context)
        self.failed = None  # (set by the page: shows an error)

    def load(self, plan, info, me, is_admin):
        if (plan, info, is_admin) == (self.plan, self.info, self.editable):
            return
        picked = self.picked_now()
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
                other = members.get(ch["b"] if did == ch["a"] else ch["a"], {}).get("name", "?")
                way = "↔" if ch.get("both") else ("→" if did == ch["a"] else "←")
                ports.append(Port(cid, f"{channel_text(ch)} {way} {other}",
                                  protocol.CHANNEL_TYPES[ch["type"]]["color"], left=gets, right=sends))
            if is_admin:
                ports.append(Port(NEW, "New channel: drag to a machine", "#8c8c8c", right=True))
            info = self.info.get(did) or {}
            tags = [protocol.KINDS.get(m.get("kind"), "?")]
            if did == plan.get("admin"):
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
        for cid, ch in chans.items():
            self.add_wire(Wire(self, cid, (ch["a"], cid), (ch["b"], cid), protocol.CHANNEL_TYPES[ch["type"]]["color"],
                               label=channel_text(ch), both=bool(ch.get("both"))))
        self.done(picked)

    def made(self, src, dst):
        if not self.editable or src[1] != NEW:
            return
        a, b = src[0], dst[0]
        m = QMenu(self)
        names = self.plan["members"]
        for kind, spec in protocol.CHANNEL_TYPES.items():
            sub = m.addMenu(spec["label"])
            sub.addAction(f"{names[a]['name']} → {names[b]['name']}", lambda k=kind: self.add(k, a, b, False))
            sub.addAction(f"{names[a]['name']} ↔ {names[b]['name']} (both ways)", lambda k=kind: self.add(k, a, b, True))
        m.exec(QCursor.pos())

    def add(self, kind, a, b, both):
        self.run(admin.add_channel, kind, a, b, both)

    def box_moved(self, did, x, y):
        m = self.plan.get("members", {}).get(did)
        if self.editable and m and (int(x), int(y)) != (m.get("x"), m.get("y")):
            self.run(admin.move, did, x, y)

    def context(self, kind, key, scene_pos, global_pos):
        if not self.editable:
            return
        if kind in ("delete:wire",):
            self.run(admin.remove_channel, key)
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
