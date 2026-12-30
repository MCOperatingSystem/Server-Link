# SPDX-License-Identifier: GPL-3.0-or-later
"""The My devices tab: this person's own PC, laptop, phone… Each of them has to say yes to each other
one. Then they reach each other's files, and calls to the phone ring on the computers too."""

import threading

from PyQt6.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QInputDialog, QLineEdit, QMenu, QMessageBox, QPushButton, QToolButton,
                             QVBoxLayout, QWidget)

from .. import osdep
from ..node import calls, own, ownfiles, peers, phoneline
from .home import EMOJI, _html


class _Done(QObject):
    done = pyqtSignal(object, object, object)


class OwnPage(QWidget):
    def __init__(self, page):
        super().__init__()
        from .app import card, label, scroll_page
        self.page = page
        self.key = None
        self.windows = {}
        self.sig = _Done()
        self.sig.done.connect(lambda cb, r, e: cb(r, e))
        outer_lay = QVBoxLayout(self)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer, lay = scroll_page()
        outer_lay.addWidget(outer)
        top = QHBoxLayout()
        self.title = label("", "title")
        top.addWidget(self.title, 1)
        self.add = QPushButton("Add a device of mine…")
        self.add.setObjectName("big")
        self.add.clicked.connect(self.pick)
        top.addWidget(self.add)
        lay.addLayout(top)
        lay.addWidget(label("Your own PC, laptop and phone. They reach all of each other's files, and calls to your phone ring here "
                            "too. Every device has to say yes to every other one.", "muted"))
        self.note = label("")
        self.note.hide()
        lay.addWidget(self.note)
        self.list = QVBoxLayout()
        self.list.setSpacing(6)
        lay.addLayout(self.list)
        self.dial_frame, c = card("Phone calls")
        self.line = label("")
        c.addWidget(self.line)
        row = QHBoxLayout()
        self.number = QLineEdit()
        self.number.setPlaceholderText("Phone number")
        self.number.setMaximumWidth(260)
        self.number.returnPressed.connect(self.dial)
        row.addWidget(self.number)
        b = QPushButton("📞 Call with my phone")
        b.clicked.connect(self.dial)
        row.addWidget(b)
        self.bluetooth = QPushButton("Bluetooth settings")
        self.bluetooth.clicked.connect(bluetooth_settings)
        row.addWidget(self.bluetooth)
        row.addStretch()
        c.addLayout(row)
        lay.addWidget(self.dial_frame)
        lay.addStretch()
        self.phones, self.looking, self.beat = None, False, 0

    def run(self, work, done):
        def go():
            try:
                r, e = work(), None
            except (peers.PeerError, OSError) as ex:
                r, e = None, str(ex)
            try:
                self.sig.done.emit(done, r, e)
            except RuntimeError:
                pass  # (the window was closed meanwhile)
        threading.Thread(target=go, daemon=True).start()

    def say(self, text, bad=False):
        from .app import red
        self.note.setText(red(text) if bad else _html(text))
        self.note.setVisible(bool(text))

    # ------------------------------------------------------------------ showing it
    def refresh(self):
        members = self.page.plan.get("members", {})
        questions = own.asks()
        i = self.page.tabs.indexOf(self)
        self.page.tabs.setTabText(i, f"My devices ({len(questions)})" if questions else "My devices")
        if self.page.tabs.currentWidget() is not self:
            return
        self.beat += 1
        if self.beat % 4 == 1 and phoneline.possible() and not self.looking:
            self.looking = True

            def done(got, _):
                self.looking, self.phones = False, got
            self.run(phoneline.gateways, done)
        mine, waiting, info = own.devices(), own.waiting(), self.page.info
        key = repr((sorted(members.items()), questions, mine, waiting, own.owner(), [(d, (info.get(d) or {}).get("online")) for d in mine],
                    self.phones))
        if key == self.key:
            return
        self.key = key
        name = own.owner()
        self.title.setText(f"{_html(name)}'s devices" if name else "My devices")
        self.fill(members, questions, mine, waiting, info)
        phone = any(members[d].get("kind") == "phone" for d in mine)
        self.dial_frame.setVisible(phone or bool(self.phones))
        self.line.setText(
            "Your phone is connected over Bluetooth: its calls can be talked on here." if self.phones else
            "To talk on this computer, connect your phone with it over Bluetooth and allow phone calls for it. Or connect it with "
            "another Linux computer of yours: Server Link brings the call here." if phoneline.possible() else
            "Phone calls can be talked on here when your phone is connected over Bluetooth with a Linux computer of yours: Server "
            "Link brings the call here.")
        self.bluetooth.setVisible(phoneline.possible() and not self.phones)

    def row(self, device, m, text, *buttons, menu=None):
        from .app import label
        row = QFrame()
        row.setObjectName("card")
        h = QHBoxLayout(row)
        h.setContentsMargins(12, 8, 12, 8)
        h.addWidget(label(f"<span style='font-size:18pt'>{EMOJI.get(m.get('kind'), '🖥')}</span>"))
        h.addWidget(label(f"<b>{_html(m.get('name'))}</b><br><span style='color:#888'>{text}</span>"), 1)
        for title, big, fn in buttons:
            b = QPushButton(title)
            if big:
                b.setObjectName("big")
            b.clicked.connect(lambda _, f=fn: f(device))
            h.addWidget(b)
        if menu:
            b = QToolButton()
            b.setText("⋯")
            b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            pop = QMenu(b)
            for title, fn in menu:
                pop.addAction(title, lambda f=fn: f(device))
            b.setMenu(pop)
            h.addWidget(b)
        self.list.addWidget(row)

    def fill(self, members, questions, mine, waiting, info):
        from .app import clear, label
        clear(self.list)
        for d, a in questions.items():
            text = (f"wants to be one of your devices. Say yes only if it shows the number <b style='font-size:13pt'>{a['number']}"
                    "</b> right now." if a.get("number") else
                    f"was added to your devices on {_html(peers.name_of(a.get('via')))}. Is it yours?")
            self.row(d, members[d], text, ("Yes, it's mine", True, lambda x: self.answer(x, True)), ("No", False, lambda x: self.answer(x, False)))
        for d in mine:
            on = (info.get(d) or {}).get("online")
            dot = "<span style='color:#3fb950'>●</span> online" if on else "<span style='color:#888'>●</span> off or out of reach"
            buttons = [("Files", True, self.files)]
            if members[d].get("kind") != "server":
                buttons.append(("📞 Call", False, self.call))
            self.row(d, members[d], dot, *buttons, menu=[("Not my device any more…", self.remove)])
        for d in waiting:
            self.row(d, members[d], "Say yes to this computer there too (Server Link, My devices).", menu=[("Take it back", self.remove)])
        if not mine and not waiting and not questions:
            self.list.addWidget(label("No other devices yet. The device has to be in this network: then click "
                                      "<b>Add a device of mine</b> here.", "muted"))

    # ------------------------------------------------------------------ adding one
    def pick(self):
        members, mine = self.page.plan.get("members", {}), set(own.devices())
        left = sorted((m.get("name", "?"), d) for d, m in members.items() if d not in mine and d != self.page.me and not m.get("spare"))
        if not left:
            return self.say("Every machine of the network is in your group already. Other devices have to join the network first.")
        name, ok = QInputDialog.getItem(self, "Server Link", "Which one is yours, too?", [n for n, _ in left], 0, False)
        if not ok:
            return
        who = own.owner()
        if not who:
            who, ok = QInputDialog.getText(self, "Server Link", "Your name (your devices show it):")
            if not ok:
                return
        device = next(d for n, d in left if n == name)
        self.say(f"Asking {name}…")

        def done(asked, error):
            if error:
                return self.say(error, True)
            self.say("")
            if QMessageBox.question(self, "Server Link", f"<p>{_html(name)} shows a number now. Is it this one?</p>"
                                    f"<p style='font-size:22pt'><b>{asked['number']}</b></p>") == QMessageBox.StandardButton.Yes:
                self.run(lambda: own.confirm(asked), lambda r, e: self.say(e or f"Now say yes on {name}, too.", bool(e)))
        self.run(lambda: own.ask(device, who), done)

    def answer(self, device, yes):
        self.run(lambda: own.answer(device, yes), lambda r, e: self.say(e or "", bool(e)))

    def remove(self, device):
        name = peers.name_of(device)
        if QMessageBox.question(self, "Server Link", f"Take {name} out of your devices? None of them reaches its files any more, and "
                                "it doesn't reach theirs.") == QMessageBox.StandardButton.Yes:
            self.run(lambda: own.remove(device), lambda r, e: self.say(e or "", bool(e)))

    # ------------------------------------------------------------------ using them
    def files(self, device):
        from .nasfiles import NasFiles
        if device in self.windows:
            w = self.windows[device]
            w.show()
            w.raise_()
            return
        name = peers.name_of(device)
        w = self.windows[device] = QDialog(self, Qt.WindowType.Window)
        w.setWindowTitle(f"Files on {name}")
        w.resize(860, 560)
        f = NasFiles(self.page, ownfiles.Device(device), name)
        QVBoxLayout(w).addWidget(f)
        w.show()
        f.load("")

    def call(self, device):
        from .home import call
        call(self.page, device)

    def dial(self):
        number = self.number.text().strip()
        self.run(lambda: calls.tell(do="dial", number=number), lambda r, e: self.say(e or "", bool(e)))


def bluetooth_settings():
    import shutil
    import subprocess
    for argv in (["systemsettings", "kcm_bluetooth"], ["gnome-control-center", "bluetooth"], ["blueman-manager"]):
        if osdep.LINUX and shutil.which(argv[0]):
            subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    QDesktopServices.openUrl(QUrl("ms-settings:bluetooth"))
