# SPDX-License-Identifier: GPL-3.0-or-later
"""The Network tab: what this computer is, in one click each, and the machines in the network.

Everyone can message everyone (MCOS Messenger is always on). On top of that each computer can
be a NAS (shared space, the NAS computers keep copies of each other's files) and/or the
network's connected AI (the other computers' MCOS assistant uses it by itself). Servers have
nobody at their screen: an admin flips their switches."""

import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QInputDialog, QMenu, QMessageBox, QPushButton,
                             QToolButton, QVBoxLayout, QWidget)

from .. import protocol
from ..node import admin, ai, messenger, nas, state

EMOJI = {"pc": "🖥", "server": "🗄", "phone": "📱"}


def _html(text):
    return (str(text or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Role(QFrame):
    """A big card with an on/off button: one thing this computer does for the network."""

    def __init__(self, emoji, title, text, toggle=None):
        super().__init__()
        from .app import label
        self.setObjectName("card")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        icon = label(f"<span style='font-size:26pt'>{emoji}</span>")
        icon.setFixedWidth(52)
        lay.addWidget(icon)
        col = QVBoxLayout()
        col.addWidget(label(f"<b style='font-size:12pt'>{title}</b>"))
        self.text = label(text, "muted")
        col.addWidget(self.text)
        self.status = label("")
        self.status.hide()
        col.addWidget(self.status)
        lay.addLayout(col, 1)
        self.button = None
        if toggle:
            self.button = QPushButton()
            self.button.setCheckable(True)
            self.button.setMinimumWidth(130)
            self.button.clicked.connect(lambda on: toggle(on))
            lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_on(self, on, on_text="On", off_text="Turn on"):
        if self.button:
            self.button.blockSignals(True)
            self.button.setChecked(on)
            self.button.setText(f"✔ {on_text}" if on else off_text)
            self.button.setObjectName("" if on else "big")
            self.button.setStyle(self.button.style())
            self.button.blockSignals(False)

    def say(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))


class HomePage(QWidget):
    def __init__(self, page):
        super().__init__()
        from .app import label, scroll_page
        self.page = page
        self.key = None
        outer_lay = QVBoxLayout(self)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer, lay = scroll_page()
        outer_lay.addWidget(outer)
        self.mine = label("", "title")
        lay.addWidget(self.mine)
        lay.addWidget(label("Click what this computer should be. Everything else sets itself up.", "muted"))
        self.msg = Role("💬", "Messenger", "Every computer and phone in the network can message each other "
                        "and send files. Always on.")
        lay.addWidget(self.msg)
        self.nas = Role("💾", "NAS: shared space and backup",
                        "This computer keeps the shared folder. Every NAS in the network has a copy of it, so "
                        "if one breaks nothing is lost. Folder and space: NAS tab.", self.toggle_nas)
        lay.addWidget(self.nas)
        self.ai = Role("🤖", "Connected AI",
                       "The other computers' MCOS assistant uses this computer's AI by itself, with no setup. "
                       "Good for the computer with the best graphics card.", self.toggle_ai)
        lay.addWidget(self.ai)
        self.vms = None
        if not os.environ.get("SERVER_LINK_VM"):
            self.vms = Role("🧪", "Virtual machines", "Start any ISO in a virtual machine. Each one shows up "
                            "in the network as its own computer.")
            b = QPushButton("Open…")
            b.clicked.connect(self.open_vms)
            self.vms.layout().addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(self.vms)
        lay.addWidget(label("<b style='font-size:12pt'>In the network</b>"))
        self.list = QVBoxLayout()
        self.list.setSpacing(6)
        lay.addLayout(self.list)
        lay.addStretch()

    # ------------------------------------------------------------------ this computer
    def toggle_nas(self, on):
        if not nas.on_for_network(self.page.plan):
            self.page.status.setText("An admin turned the NAS off for this network (Settings tab).")
            self.refresh(force=True)
            return
        nas.set_here(on)
        self.page.status.setText("This computer is a NAS now. The other NAS computers copy their files here."
                                 if on else "This computer isn't a NAS any more. Its folder stays as it is.")
        self.refresh(force=True)

    def toggle_ai(self, on):
        ai.set_here(on)
        self.page.status.setText("This computer is the network's AI now. The others use it by themselves."
                                 if on else "This computer isn't the network's AI any more.")
        self.refresh(force=True)

    def open_vms(self):
        from .vms import VmsPage
        from PyQt6.QtCore import QTimer
        d = QDialog(self)
        d.setWindowTitle("Virtual machines")
        d.resize(820, 560)
        lay = QVBoxLayout(d)
        v = VmsPage(self.page)
        lay.addWidget(v)
        t = QTimer(d, interval=1000, timeout=v.refresh)
        t.start()
        v.refresh()
        d.exec()

    # ------------------------------------------------------------------ showing it
    def refresh(self, force=False):
        plan, info, me, is_admin = self.page.plan, self.page.info, self.page.me, self.page.admin
        members = plan.get("members", {})
        if me not in members:
            return
        here_ai, here_nas = ai.here_on(), nas.here_on()
        net_nas = nas.on_for_network(plan)
        uses = None if here_ai else ai.best()
        key = (repr(sorted(members.items())), repr(sorted((d, _brief(v)) for d, v in info.items())),
               here_ai, here_nas, net_nas, uses, ai.problem(), is_admin, messenger.on_for_network(plan))
        if key == self.key and not force:
            return
        self.key = key
        self.mine.setText(f"This computer: {_html(members[me].get('name'))}")
        self.msg.say("" if messenger.on_for_network(plan) else
                     "<span style='color:#d9534f'>An admin turned Messenger off for this network.</span>")
        self.nas.set_on(here_nas and net_nas)
        self.nas.button.setEnabled(net_nas)
        self.nas.say("" if net_nas else "An admin turned the NAS off for this network.")
        self.ai.set_on(here_ai)
        if here_ai:
            mine = info.get(me, {}).get("ai") or {}
            self.ai.say(f"<span style='color:#d9534f'>{_html(ai.problem())}</span>" if ai.problem() else
                        "Ready: the other computers use it." if mine.get("ready") else "Starting the AI…")
        elif uses:
            self.ai.say(f"This computer uses the AI on <b>{_html(ai.name_of(uses))}</b>.")
        else:
            self.ai.say("")
        self.fill(plan, info, me, is_admin)

    def fill(self, plan, info, me, is_admin):
        from .app import clear, label
        clear(self.list)
        members = plan.get("members", {})
        order = sorted(members, key=lambda d: (d != me, members[d].get("kind") == "phone",
                                               members[d].get("name", "").lower()))
        for did in order:
            m = members[did]
            i = info.get(did) or {}
            row = QFrame()
            row.setObjectName("card")
            h = QHBoxLayout(row)
            h.setContentsMargins(12, 8, 12, 8)
            h.addWidget(label(f"<span style='font-size:18pt'>{EMOJI.get(m.get('kind'), '🖥')}</span>"))
            tags = []
            if did == plan.get("admin"):
                tags.append("admin (made the network)")
            elif did in state.admins(plan):
                tags.append("admin")
            if (i.get("nas") or (m.get("roles") or {}).get("nas")) and nas.on_for_network(plan) \
                    and m.get("kind") != "phone":
                tags.append("💾 NAS")
            if (i.get("ai") or {}).get("on"):
                tags.append("🤖 connected AI")
            online = i.get("online") or did == me
            dot = "<span style='color:#3fb950'>●</span> online" if online else \
                "<span style='color:#888'>●</span> off or out of reach"
            name = _html(m.get("name")) + (" (this computer)" if did == me else "")
            h.addWidget(label(f"<b>{name}</b><br><span style='color:#888'>"
                              f"{protocol.KINDS.get(m.get('kind'), 'Machine')} · {dot}"
                              + (" · " + " · ".join(tags) if tags else "") + "</span>"), 1)
            acts = self.actions(did, m, plan, me, is_admin)
            if acts:
                b = QToolButton()
                b.setText("⋯")
                b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                menu = QMenu(b)
                for text, fn in acts:
                    menu.addAction(text, fn)
                b.setMenu(menu)
                h.addWidget(b)
            self.list.addWidget(row)
        if len(members) == 1:
            self.list.addWidget(label("Nobody else yet. Install Server Link on the other computers and phones, open "
                                      "it there and pick <b>Join</b>." + (" Click <b>Add a device</b> at the top: "
                                                                          "phones scan its QR code." if is_admin else ""),
                                      "muted"))

    def actions(self, did, m, plan, me, is_admin):
        acts = []
        if not is_admin:
            return acts
        acts.append(("Rename…", lambda: self.rename(did)))
        if m.get("kind") == "server":
            roles = m.get("roles") or {}
            acts.append(("Stop being the network's AI" if roles.get("ai") else "Make it the network's AI",
                         lambda: self.page.change(ai.set_for, did, not roles.get("ai"))))
            if did != me:
                from ..node import remote
                acts.append(("Remote desktop (use its screen)",
                             lambda: self.page.change(remote.start, did, done="Its screen opens in a few seconds.")))
        if state.is_creator() and did != plan.get("admin"):
            is_adm = did in state.admins(plan)
            acts.append(("Not an admin any more" if is_adm else "Make it an admin too",
                         lambda: self.page.change(admin.set_admin, did, not is_adm)))
        if did != me and (state.is_creator() or did not in state.admins(plan)):
            acts.append(("Take it out of the network", lambda: self.remove(did, m.get("name", ""))))
        return acts

    def rename(self, did):
        name, ok = QInputDialog.getText(self, "Server Link", "Its name in the network:",
                                        text=self.page.plan["members"][did]["name"])
        if ok:
            self.page.change(admin.rename, did, name)

    def remove(self, did, name):
        if QMessageBox.question(self, "Server Link", f"Take {name} out of the network? It needs the code to come "
                                "back.") == QMessageBox.StandardButton.Yes:
            self.page.change(admin.remove, did)


def _brief(v):
    return (v.get("online"), v.get("nas"), bool((v.get("ai") or {}).get("on")), (v.get("ai") or {}).get("ready"))
