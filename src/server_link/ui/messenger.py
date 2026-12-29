# SPDX-License-Identifier: GPL-3.0-or-later
"""MCOS Messenger's window: contacts on the left, the chat on the right. Message or send
files to anyone in the network (`server-link --messenger`, or the Messenger tab)."""

import os
import time

from PyQt6.QtCore import QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (QApplication, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMenu, QPushButton, QScrollArea, QToolButton,
                             QVBoxLayout, QWidget)

from .. import osdep
from ..dark_mode import apply_color_scheme
from ..node import channels as chans
from ..node import messenger, state
from ..qt import STYLE, background

BUBBLE = ("QLabel#mine {background:#2b6cb0;color:white;border-radius:12px;padding:8px 12px;}"
          "QLabel#theirs {background:#3a3d44;color:#eee;border-radius:12px;padding:8px 12px;}"
          "QListWidget#contacts::item {padding:9px 6px;border-bottom:1px solid rgba(128,128,128,40);}")


def esc(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")


class Messenger(QWidget):
    def __init__(self, open_server_link=None):
        super().__init__()
        self.open_server_link = open_server_link
        self.setAcceptDrops(True)
        self.setStyleSheet(BUBBLE)
        self.current = None
        self.key = None
        self.contacts_key = None
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        top = QHBoxLayout()
        title = QLabel("<b style='font-size:14pt'>Messenger</b>")
        top.addWidget(title, 1)
        self.menu_button = QToolButton()
        self.menu_button.setText("☰")
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.menu_button)
        self.menu.aboutToShow.connect(self.build_menu)
        self.menu_button.setMenu(self.menu)
        top.addWidget(self.menu_button)
        left.addLayout(top)
        self.list = QListWidget()
        self.list.setIconSize(QSize(28, 28))
        self.list.setMinimumWidth(240)
        self.list.setObjectName("contacts")
        self.list.currentItemChanged.connect(self.picked)
        left.addWidget(self.list, 1)
        self.empty = QLabel("")
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet("color: #8a8f98; padding: 8px;")
        left.addWidget(self.empty)
        if open_server_link:  # (the separate Messenger window: the network itself is in Server Link)
            back = QPushButton("Open Server Link (the network)")
            back.setToolTip("Machines, channels, the network code and each computer's setup are in Server Link.")
            back.clicked.connect(open_server_link)
            left.addWidget(back)
        lay.addLayout(left)
        right = QVBoxLayout()
        head = QHBoxLayout()
        self.head = QLabel("")
        self.head.setTextFormat(Qt.TextFormat.RichText)
        head.addWidget(self.head, 1)
        self.rename_button = QPushButton("Rename…")
        self.rename_button.clicked.connect(self.rename)
        self.call_button = QPushButton("📞 Call")
        self.call_button.clicked.connect(self.call)
        head.addWidget(self.call_button)
        head.addWidget(self.rename_button)
        right.addLayout(head)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.TextFormat.RichText)
        self.info.setOpenExternalLinks(False)
        self.info.linkActivated.connect(self.info_link)
        self.info.setStyleSheet("QLabel { background: #fff4d6; color: #3a2f10; border: 1px solid #e8d49a;"
                                " border-radius: 6px; padding: 12px; font-size: 11pt; }")
        right.addWidget(self.info)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.bubbles = QVBoxLayout(self.body)
        self.bubbles.setSpacing(6)
        self.scroll.setWidget(self.body)
        right.addWidget(self.scroll, 1)
        row = QHBoxLayout()
        self.attach = QPushButton("📎")
        self.attach.setToolTip("Send files")
        self.attach.clicked.connect(self.pick_files)
        row.addWidget(self.attach)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Write a message")
        self.input.returnPressed.connect(self.send)
        row.addWidget(self.input, 1)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self.send)
        row.addWidget(self.send_button)
        right.addLayout(row)
        lay.addLayout(right, 1)
        self.timer = QTimer(self, interval=1000, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    # ------------------------------------------------------------------ what's shown
    def refresh(self):
        net = state.network()
        people = messenger.contacts(net) if net else {}
        msgs = chans.messages()
        read = messenger.last_read()
        key = (sorted((d, c["name"]) for d, c in people.items()), len(msgs), msgs[-1]["time"] if msgs else 0,
               self.current, sum(1 for m in msgs if m.get("waiting")))
        if self.contacts_key != key[:3]:
            self.contacts_key = key[:3]
            self.fill_contacts(people, msgs, read)
        self.show_state(net, people)
        if self.current in people and self.isVisible() and self.window().isActiveWindow():
            mine = [m for m in msgs if m.get("channel") in (people[self.current].get("text"), people[self.current].get("files"))]
            if mine and not mine[-1].get("sent") and read.get(self.current, 0) < mine[-1]["time"]:
                messenger.mark_read(self.current)
                self.contacts_key = None
        if key != self.key:
            self.key = key
            self.fill_chat(people, msgs)

    def fill_contacts(self, people, msgs, read):
        last = {}
        unread = {}
        by_channel = {}
        for d, c in people.items():
            for cid in (c.get("text"), c.get("files")):
                if cid:
                    by_channel[cid] = d
        for m in msgs:
            d = by_channel.get(m.get("channel"))
            if d:
                last[d] = m
                if not m.get("sent") and m["time"] > read.get(d, 0):
                    unread[d] = unread.get(d, 0) + 1
        self.list.blockSignals(True)
        self.list.clear()
        order = sorted(people, key=lambda d: -(last.get(d) or {}).get("time", 0))
        plan = ((state.network() or {}).get("plan") or {})
        for d in order:
            c = people[d]
            m = last.get(d)
            preview = ("You: " if m and m.get("sent") else "") + (("📎 " if m.get("file") else "") + m["text"]
                                                                   if m else "")
            badge = f"  ({unread[d]})" if unread.get(d) else ""
            item = QListWidgetItem(f"{c['name']}{badge}\n{preview[:40]}")
            ai = plan.get("members", {}).get(d, {}).get("ai_contact")
            item.setIcon(QIcon.fromTheme("applications-science" if ai else "user-identity"))
            item.setData(Qt.ItemDataRole.UserRole, d)
            if unread.get(d):
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            self.list.addItem(item)
            if d == self.current:
                self.list.setCurrentItem(item)
        if self.current not in people and order:
            self.current = order[0]
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self.empty.setText("" if order else "No contacts yet. Everyone in your Server Link network shows up here once "
                           "Messenger is on and they've joined.")
        self.empty.setVisible(not order)

    def show_state(self, net, people):
        can_send = bool(self.current in people)
        if not net:
            text = ("Messenger works inside a Server Link network. <a href='open'>Open Server Link</a> "
                    "to make one or join one.")
        elif not messenger.on_for_network(net["plan"]):
            text = ("Messenger is off in this network. <a href='network-on'>Turn it on for everyone</a>"
                    if state.is_admin(net)
                    else "Messenger is off in this network: the network's admin turns it on.")
        elif not messenger.here_on():
            text = "Messenger is off on this computer. <a href='here-on'>Turn it on</a>"
        elif not people:
            text = ("Nobody else is in the network yet (or Messenger is still setting up). "
                    "Others join with the network code in Server Link.")
        else:
            text = ""
        note, until = getattr(self, "warning", ("", 0))
        if note and time.time() < until:
            text = note if not text else text + "<br>" + note
        if self.info.text() != text:
            self.info.setText(text)
        self.info.setVisible(bool(text))
        for w in (self.input, self.send_button, self.attach, self.rename_button):
            w.setEnabled(can_send)
        members = net["plan"].get("members", {}) if net else {}
        self.call_button.setVisible(can_send and (members.get(self.current) or {}).get("kind") != "server")

    def fill_chat(self, people, msgs):
        while self.bubbles.count():
            it = self.bubbles.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        c = people.get(self.current)
        if not c:
            self.head.setText("")
            self.bubbles.addStretch(1)
            return
        plan = ((state.network() or {}).get("plan") or {})
        sub = []
        if c["name"] != c["network_name"]:
            sub.append(f"network name: {esc(c['network_name'])}")
        if plan.get("members", {}).get(self.current, {}).get("ai_contact"):
            sub.append("answers with AI")
        self.head.setText(f"<b style='font-size:13pt'>{esc(c['name'])}</b>" +
                          (f"<br><span style='color:#888'>{' · '.join(sub)}</span>" if sub else ""))
        self.bubbles.addStretch(1)
        chans_of = {c.get("text"), c.get("files")} - {None}
        for m in [m for m in msgs if m.get("channel") in chans_of][-300:]:
            self.bubbles.addWidget(self.bubble(m))
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(
            self.scroll.verticalScrollBar().maximum()))

    def bubble(self, m):
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        if m.get("file"):
            text = f"📎 <a href='{QUrl.fromLocalFile(m['file']).toString()}' style='color:inherit'>{esc(m['text'])}</a>"
        else:
            text = esc(m["text"])
        status = ((f" · 🕓 not sent yet: {esc(m['why'])}" if m.get("why") else " · 🕓 waiting for them to be on")
                  if m.get("waiting") else
                  " · not sent: the chat was taken away" if m.get("failed") else "")
        lab = QLabel(f"{text}<br><span style='font-size:8pt;color:#cbd5e1'>"
                     f"{time.strftime('%H:%M', time.localtime(m['time']))}{status}</span>")
        lab.setTextFormat(Qt.TextFormat.RichText)
        lab.setWordWrap(True)
        lab.setMaximumWidth(520)
        lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                    Qt.TextInteractionFlag.LinksAccessibleByMouse)
        lab.linkActivated.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        lab.setObjectName("mine" if m.get("sent") else "theirs")
        if m.get("sent"):
            lay.addStretch(1)
            lay.addWidget(lab)
        else:
            lay.addWidget(lab)
            lay.addStretch(1)
        return row

    # ------------------------------------------------------------------ doing things
    def picked(self, item, _=None):
        if item:
            self.current = item.data(Qt.ItemDataRole.UserRole)
            self.key = None
            self.refresh()
            self.input.setFocus()

    def contact(self):
        return messenger.contacts().get(self.current)

    def send(self):
        text = self.input.text().strip()
        c = self.contact()
        if not text or not c or not c.get("text"):
            return
        self.input.clear()

        def done(how, error):
            if error:
                self.warn(f"Couldn't send to {c['name']}: {error}")
            elif how == "waiting":
                self.warn(f"{c['name']} isn't on right now: it goes as soon as they're back.", muted=True)
            self.refresh()
        background(lambda: messenger.send_text(c["text"], text), done)

    def send_paths(self, files):
        c = self.contact()
        files = [f for f in files if os.path.isfile(f)]
        if not files or not c or not c.get("files"):
            return

        def work():
            return messenger.send_files(c["files"], files)

        def done(how, error):
            if error:
                self.warn(f"Couldn't send the files to {c['name']}: {error}")
            elif how == "waiting":
                self.warn(f"{c['name']} isn't on right now: the files go as soon as they're back.", muted=True)
            else:
                self.warn("", muted=True)
            self.refresh()
        self.warn(f"Sending {len(files)} file{'s' if len(files) > 1 else ''}…", muted=True)
        background(work, done)

    def warn(self, text, muted=False):
        """A note for a few seconds (under any lasting one)."""
        self.warning = (f"<span style='color:{'#6b5a1e' if muted else '#c9302c'}'>{esc(text)}</span>" if text else "",
                        time.time() + 8)
        self.show_state(state.network(), messenger.contacts() if state.network() else {})

    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Send files", os.path.expanduser("~"))
        self.send_paths(files)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.send_paths([u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()])

    def call(self):
        from ..node import calls
        try:
            calls.tell(do="start", device=self.current)
        except calls.CallError as e:
            self.warn(str(e))

    def rename(self):
        c = self.contact()
        if not c:
            return
        name, ok = QInputDialog.getText(self, "Rename", f"What you call {c['network_name']} (only you see it; "
                                        "empty = its network name):", text=c["name"])
        if ok:
            messenger.rename(self.current, name)
            self.contacts_key = self.key = None
            self.refresh()

    def info_link(self, link):
        try:
            if link == "open" and self.open_server_link:
                self.open_server_link()
            elif link == "network-on":
                messenger.set_for_network(True)
            elif link == "here-on":
                messenger.set_here(True)
        except Exception as e:  # noqa: BLE001 - shown
            self.warn(str(e))
        self.refresh()

    def build_menu(self):
        self.menu.clear()
        net = state.network()
        if self.open_server_link:
            self.menu.addAction("Open Server Link (the network)", self.open_server_link)
        if self.contact():
            self.menu.addAction("Rename this contact…", self.rename)
        if net and messenger.on_for_network(net["plan"]) and messenger.here_on():
            ai = messenger.ai_settings().get("ai") == "1"
            self.menu.addAction("Stop answering with AI" if ai else "Answer messages here with AI (an AI contact)",
                                lambda: self.safe(messenger.set_ai, not ai))
            self.menu.addAction("Turn Messenger off on this computer", lambda: self.safe(messenger.set_here, False))
        if net and state.is_admin(net):
            on = messenger.on_for_network(net["plan"])
            self.menu.addAction("Turn Messenger off for everyone" if on else "Turn Messenger on for everyone",
                                lambda: self.safe(messenger.set_for_network, not on))
            if on:
                sub = self.menu.addMenu("AI contacts (machines that answer with AI)")
                me = state.identity()["device"]
                for d, m in net["plan"]["members"].items():
                    if d == me:
                        continue
                    a = sub.addAction(m.get("name", "?"))
                    a.setCheckable(True)
                    a.setChecked(bool(m.get("ai_contact")))
                    a.toggled.connect(lambda v, d=d: self.safe(messenger.set_ai_contact, d, v))

    def safe(self, fn, *args):
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001
            self.warn(str(e))
        self.contacts_key = self.key = None
        self.refresh()


def main(argv):
    app = QApplication(argv[:1])
    apply_color_scheme(app)
    app.setApplicationName("MCOS Messenger")
    app.setDesktopFileName("mcos-messenger")
    app.setStyleSheet(STYLE)
    from . import system
    system.start()

    def open_server_link():
        import subprocess
        subprocess.Popen(osdep.command(), start_new_session=True)
    w = Messenger(open_server_link)
    w.setWindowTitle("MCOS Messenger")
    w.setWindowIcon(QIcon.fromTheme("internet-chat"))
    w.resize(980, 680)
    w.show()
    return app.exec()

