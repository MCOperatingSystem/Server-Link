# SPDX-License-Identifier: GPL-3.0-or-later
"""Server Link's window.

Not in a network: make one (you're its admin) or join one found on this local network
with its code. In a network, six tabs:
  Network    (opens first) what this computer is, one click each (NAS, connected AI), and
             the machines in the network
  Messenger  MCOS Messenger's chats
  My devices this person's own devices: their files, calls, and the phone's real calls
  Heavy work renders and compiling over all computers that chip in
  NAS        the shared folder (every computer can take part; each person decides)
  Settings   this computer and the network"""

import os
import sys
import threading
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QComboBox, QDialog, QFrame, QHBoxLayout, QInputDialog,
                             QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
                             QScrollArea, QStackedWidget, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from .. import discovery, paths, protocol, store
from ..dark_mode import apply_color_scheme
from ..node import admin, peers, share, state
from ..qt import STYLE, background
from . import system

APP_NAME = "Server Link"
GB = 1024 ** 3


def label(text, name=None):
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setTextFormat(Qt.TextFormat.RichText)
    if name:
        lab.setObjectName(name)
    return lab


def html(text):
    return (str(text or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def red(text):
    return f"<span style='color:#d9534f'>{html(text)}</span>"


def card(title=None):
    frame = QFrame()
    frame.setObjectName("card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(14, 12, 14, 12)
    if title:
        lay.addWidget(label(f"<b style='font-size:12pt'>{title}</b>"))
    return frame, lay


def scroll_page():
    outer = QScrollArea()
    outer.setWidgetResizable(True)
    outer.setFrameShape(QFrame.Shape.NoFrame)
    body = QWidget()
    outer.setWidget(body)
    lay = QVBoxLayout(body)
    lay.setSpacing(12)
    return outer, lay


def clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()  # (it'd still show until it's really gone)
            item.widget().deleteLater()
        elif item.layout():
            clear(item.layout())


# ---------------------------------------------------------------------------- what every machine says

def gather_info():
    """{device: {"online", "approvals", "settings", "has", ...}} for every member, asked in parallel."""
    net = state.network()
    if not net:
        return {}
    me = state.identity()["device"]
    out = {}

    def ask(did):
        try:
            if did == me:
                from ..node.daemon import describe
                out[did] = dict(describe(net), online=True)
            else:
                out[did] = dict(peers.call(did, "GET", "/net/state", timeout=4), online=True)
        except Exception:  # noqa: BLE001 - shown as "can't be reached"
            out[did] = {"online": False}
    threads = [threading.Thread(target=ask, args=(d,)) for d in net["plan"]["members"]]
    for t in threads:
        t.start()
    for t in threads:
        t.join(8)
    return out


# ---------------------------------------------------------------------------- not in a network

class JoinDialog(QDialog):
    def __init__(self, parent, netname, host, port, found=None):
        super().__init__(parent)
        self.host, self.port, self.joined = host, port, None
        self.found = found or {"admin": "1"}  # (typed address: taken for the admin's)
        self.setWindowTitle(f"Join {netname}")
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        lay.addWidget(label(f"Type <b>{html(netname)}</b>'s network code. The network's admin finds it in "
                            "Server Link, at the top right of its window. No code? Ask the admin below: they "
                            "get a question to let this computer in."))
        self.code = QLineEdit()
        self.code.setPlaceholderText("XXXXX-XXXXX")
        self.code.setStyleSheet("font-size: 18pt; font-family: monospace;")
        self.code.returnPressed.connect(self.go)
        lay.addWidget(self.code)
        self.name = QLineEdit(state.nice_hostname())
        lay.addWidget(label("This computer's name in the network:"))
        lay.addWidget(self.name)
        self.note = label("", "muted")
        lay.addWidget(self.note)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.ask_button = QPushButton("No code? Ask the admin to let you in")
        self.ask_button.clicked.connect(self.ask)
        self.ok = QPushButton("Join")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.go)
        row.addWidget(self.ask_button)
        row.addStretch()
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)
        if self.found.get("admin") != "1":
            self.ask_button.setEnabled(False)
            self.ask_button.setToolTip("Asking needs an admin's computer to be on: join with the code instead.")
        self.asked = None
        self.poll = QTimer(self, interval=2000, timeout=self.check_answer)
        self.polling = False

    def ask(self):
        """No code: the admin's screen asks them, with a number to compare."""
        self.ask_button.setEnabled(False)
        self.ok.setEnabled(False)
        self.note.setText("Asking…")
        name = self.name.text().strip() or None

        def done(result, error):
            if error:
                self.ask_button.setEnabled(True)
                self.ok.setEnabled(True)
                self.note.setText(red(str(error)))
                return
            self.asked = result
            self.note.setText(f"Asked {html(result['admin'] or 'the admin')}. Their screen shows a number: check it's "
                              f"<b style='font-size:14pt'>{result['check']}</b>.<br>Waiting for their answer… "
                              "(you can keep this open for up to 15 minutes)")
            self.poll.start()
        background(lambda: peers.ask(self.host, self.port, name), done)

    def check_answer(self):
        if self.polling or not self.asked:
            return
        self.polling = True

        def done(result, error):
            self.polling = False
            if error:
                self.poll.stop()
                self.asked = None
                self.ask_button.setEnabled(True)
                self.ok.setEnabled(True)
                self.note.setText(red(str(error)))
            elif result:
                self.poll.stop()
                self.joined = result
                if state.kind() == "server":
                    system.set_linger(True)
                self.accept()
        background(lambda: peers.ask_result(self.asked), done)

    def reject(self):
        self.poll.stop()
        super().reject()

    def go(self):
        self.ok.setEnabled(False)
        self.note.setText("Joining…")
        code, name = self.code.text(), self.name.text().strip() or None

        def done(result, error):
            self.ok.setEnabled(True)
            if error:
                self.note.setText(red(str(error)))
                return
            self.joined = result
            if state.kind() == "server":
                system.set_linger(True)
            self.accept()
        targets = peers.network_targets(self.found["net"]) if self.found.get("net") else []
        targets = targets or [(self.host, self.port, self.found.get("admin") == "1")]
        background(lambda: peers.join_any(targets, code, name), done)


class Welcome(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        page, lay = scroll_page()
        QVBoxLayout(self).addWidget(page)
        lay.addWidget(label("Server Link", "title") if not paths.slot() else
                      label("Another network for this computer", "title"))
        if paths.slot():
            back = QPushButton("← Back (don't add another network)")
            back.setFlat(True)
            back.clicked.connect(window.cancel_new_network)
            lay.addWidget(back, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(label("Connect your computers, servers and phones on this local network. One person "
                            "makes the network and decides who may use what; everyone else joins with a code.",
                            "muted"))
        frame, c = card("Join a network")
        self.found = QVBoxLayout()
        c.addLayout(self.found)
        by_address = QPushButton("Join by the admin's address…")
        by_address.setFlat(True)
        by_address.clicked.connect(self.join_by_address)
        c.addWidget(by_address, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(frame)
        frame, c = card("Make a new network")
        c.addWidget(label("Only one person at home does this. If someone already made a network, join theirs "
                          "above instead. You'll be its admin: you decide which machine may use what.", "muted"))
        row = QHBoxLayout()
        self.netname = QLineEdit(f"{state.nice_hostname()}'s network")
        create = QPushButton("Make the network")
        create.setObjectName("big")
        create.clicked.connect(self.create)
        row.addWidget(self.netname, 1)
        row.addWidget(create)
        c.addLayout(row)
        lay.addWidget(frame)
        if state.kind() == "server":
            lay.addWidget(label("This is a <b>server</b>: once it joins, the network's admin decides what it "
                                "shares, not whoever is at its screen.", "muted"))
        lay.addStretch()
        self.started = time.time()
        self.refresh()

    def networks(self):
        """{network id: how to reach it}: its admin when one is on, else any of its machines."""
        mine = state.other_networks()  # (this computer is in those already)
        nets = {}
        for did, f in {**peers.found(max_age=300), **self.window.found}.items():
            if not f.get("net") or not f.get("addresses") or f["net"] in mine:
                continue
            cur = nets.get(f["net"])
            if cur is None or (f.get("admin") == "1" and cur.get("admin") != "1"):
                nets[f["net"]] = f
        return nets

    def refresh(self):
        clear(self.found)
        nets = self.networks()
        for f in nets.values():
            row = QHBoxLayout()
            who = (f"admin: {html(f.get('name'))}" if f.get("admin") == "1" else
                   f"the admin's computer is off; {html(f.get('name'))} can let you in with the code")
            row.addWidget(label(f"<b>{html(f.get('netname') or 'A network')}</b><br>"
                                f"<span style='color:gray'>{who}</span>"), 1)
            join = QPushButton("Join")
            join.setObjectName("big")
            join.clicked.connect(lambda _=False, f=f: self.join(f.get("netname"), f["addresses"][0],
                                                                 int(f.get("port") or protocol.PORT), f))
            row.addWidget(join)
            self.found.addLayout(row)
        if not nets:
            wait = time.time() - self.started < 8
            self.found.addWidget(label("Looking for networks on this local network…" if wait else
                                       "No network found here yet. One of its computers has to be on, on the "
                                       "same Wi-Fi or cable network. If it still doesn't show up, join by the "
                                       "admin's address: the admin sees it under the network code.", "muted"))

    def join(self, netname, host, port, found=None):
        d = JoinDialog(self, netname or "the network", host, port, found)
        if d.exec() and d.joined:
            self.window.show_network()

    def join_by_address(self):
        text, ok = QInputDialog.getText(self, APP_NAME, "The admin's address on this network "
                                        "(like 192.168.1.20):")
        if ok and text.strip():
            host, _, port = text.strip().partition(":")
            self.join("the network", host, int(port) if port.isdigit() else protocol.PORT)

    def create(self):
        name = self.netname.text().strip()
        if not name:
            return
        state.create(name)
        self.window.show_network()


REMOTE_NOTE = ("Its screen opens here in a window in a few seconds; click in it to use the server. If the server's "
               "desktop is Wayland, someone at it has to allow screen sharing there once.")


def lan_address():
    """This computer's address on the home network (what "Join by the admin computer's
    address" asks for), or ""."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.255.255", 9))  # (sends nothing: only picks the way out)
            ip = s.getsockname()[0]
        if ip.startswith("127."):
            return ""
        port = store.load(os.path.join(paths.state(), "service.json"), {}).get("port")
        return f"{ip}:{port}" if port and port != protocol.PORT else ip  # (another network: its own port)
    except OSError:
        return ""


# ---------------------------------------------------------------------------- the network tab

class NetworkPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.me = state.identity()["device"]
        self.plan, self.info, self.admin = {}, {}, False
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.title = label("", "title")
        top.addWidget(self.title, 1)
        self.code = label("")
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setWordWrap(False)
        top.addWidget(self.code)
        self.add_button = QPushButton("Add a device…")
        self.add_button.setObjectName("big")
        self.add_button.setToolTip("A QR code the phone scans, and the code to type")
        self.add_button.clicked.connect(self.add_device)
        self.add_button.hide()
        top.addWidget(self.add_button)
        menu_button = QToolButton()
        menu_button.setText("☰")
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(menu_button)
        menu_button.setMenu(self.menu)
        top.addWidget(menu_button)
        lay.addLayout(top)
        self.status = label("", "muted")
        lay.addWidget(self.status)
        # machines asking to join without the code: the admin allows them or not
        self.asks_frame = QFrame()
        self.asks_frame.setStyleSheet("QFrame#asks { background: #3a3320; border: 1px solid #b08d2b; border-radius: 6px; }")
        self.asks_frame.setObjectName("asks")
        self.asks_lay = QVBoxLayout(self.asks_frame)
        self.asks_frame.hide()
        self.asks_shown = None
        lay.addWidget(self.asks_frame)
        # this computer's firewall keeps the others (phones too) out: say so and fix it
        self.fw_frame = QFrame()
        self.fw_frame.setObjectName("asks")
        self.fw_frame.setStyleSheet(self.asks_frame.styleSheet())
        fw = QHBoxLayout(self.fw_frame)
        fw.addWidget(label("<b>This computer's firewall keeps the others out</b>: phones and other computers "
                           "can find it but can't connect."), 1)
        b = QPushButton("Let Server Link through")
        b.setObjectName("big")
        b.clicked.connect(self.open_firewall)
        fw.addWidget(b)
        self.fw_frame.hide()
        lay.addWidget(self.fw_frame)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        # Network (opens first): what this computer is (one click each) and who's in the network;
        # then Messenger, NAS and Settings.
        from .home import HomePage
        self.home = HomePage(self)
        self.tabs.addTab(self.home, "Network")
        from .messenger import Messenger
        from .pages import NasPage, SettingsPage
        self.messenger = Messenger()
        self.tabs.addTab(self.messenger, "Messenger")
        from .own import OwnPage
        self.own = OwnPage(self)
        self.tabs.addTab(self.own, "My devices")
        from .work import WorkPage
        self.work = WorkPage(self)
        self.tabs.addTab(self.work, "Heavy work")
        self.nas = NasPage(self)
        self.tabs.addTab(self.nas, "NAS")
        self.settings_page = SettingsPage(self)
        self.tabs.addTab(self.settings_page, "Settings")
        self.tabs.currentChanged.connect(lambda _: self.tick())
        self.stamp = None
        self.timer = QTimer(self, interval=1000, timeout=self.tick)
        self.timer.start()
        self.slow = 0
        self.asking = False
        self.tick()
        self.ask()

    def change(self, fn, *args, done=None, **kw):
        try:
            fn(*args, **kw)
        except admin.AdminError as e:
            self.status.setText(red(str(e)))
            return
        self.status.setText(done or "Saved. It reaches the other machines in a few seconds.")
        self.tick()

    def tick(self):
        net = state.network()
        if not net:
            self.window.show_welcome()
            return
        stamp = state.stamps()
        if stamp != self.stamp:
            self.stamp = stamp
            from ..node import spares  # (free places nobody took aren't shown)
            self.plan = spares.shown_plan(net["plan"])
            self.admin = state.is_admin(net)
            self.title.setText(html(self.plan["network"]["name"]))
            self.code.setText((f"Network code: <b style='font-family:monospace;font-size:13pt'>"
                               f"{protocol.format_code(net['code'])}</b>" if net.get("code") else
                               "Network code: <i>getting it from the other admins…</i>") if self.admin else "")
            addr = lan_address()
            if self.admin and addr:
                self.code.setText(self.code.text() + f"<br><span style='color:#888;font-size:9pt'>this computer's "
                                                     f"address: {addr}</span>")
                self.code.setToolTip("A machine that can't find the network by itself can join with this address.")
            self.build_menu()
            self.add_button.setVisible(self.admin)
        self.show_asks()
        if self.tabs.currentWidget() is self.home:
            self.home.refresh()
        self.own.refresh()
        if self.tabs.currentWidget() is self.nas:
            self.nas.refresh()
        if self.tabs.currentWidget() is self.work:
            self.work.refresh()
        if self.tabs.currentWidget() is self.settings_page:
            self.settings_page.refresh()
        self.slow += 1
        if self.slow % 4 == 0:
            self.ask()
        if self.slow % 30 == 1:
            threading.Thread(target=system.firewall_blocks, daemon=True).start()  # (slow: asks the system)
        self.fw_frame.setVisible(system.firewall_blocks_known())

    def add_device(self):
        from .qr import AddDevice
        AddDevice(self).exec()

    def open_firewall(self):
        self.status.setText("Letting Server Link through the firewall… (the system asks for your password)")
        QApplication.processEvents()
        ok = system.open_firewall()
        threading.Thread(target=system.firewall_blocks, daemon=True).start()
        self.status.setText("Done: the others can connect to this computer now." if ok else
                            red("The firewall wasn't changed (no password given?). Try again."))
        self.fw_frame.setVisible(not ok)

    def show_asks(self):
        from ..node import asks
        waiting = asks.waiting() if self.admin else {}
        key = list(waiting)
        if key == self.asks_shown:
            return
        self.asks_shown = key
        clear(self.asks_lay)
        self.asks_frame.setVisible(bool(waiting))
        for rid, a in waiting.items():
            row = QHBoxLayout()
            row.addWidget(label(f"<b>{html(a['name'])}</b> ({html(protocol.KINDS.get(a['kind'], 'machine').lower())}"
                                + (f", {html(a['address'])}" if a.get("address") else "") + ") asks to join the network. "
                                f"Allow it only if its screen shows the number <b style='font-size:13pt'>{a['check']}</b>."), 1)
            for text, yes in (("Allow", True), ("Say no", False)):
                b = QPushButton(text)
                if yes:
                    b.setObjectName("big")
                b.clicked.connect(lambda _=False, rid=rid, yes=yes: self.answer_ask(rid, yes))
                row.addWidget(b)
            self.asks_lay.addLayout(row)

    def answer_ask(self, rid, yes):
        from ..node import asks
        try:
            asks.answer(rid, yes)
            self.status.setText("Let in: it shows up in a few seconds." if yes else "Said no.")
        except (LookupError, PermissionError, ValueError, OSError) as e:
            self.status.setText(red(str(e)))
        self.asks_shown = None
        self.tick()

    def ask(self):
        if self.asking:
            return
        self.asking = True

        def done(info, error):
            self.asking = False
            if info is not None:
                self.info = info
                self.home.refresh()
        background(gather_info, done)

    def build_menu(self):
        self.menu.clear()
        if self.admin:
            self.menu.addAction("New network code", self.new_code)
            self.menu.addAction("Rename the network…", self.rename)
            self.menu.addSeparator()
        self.menu.addAction("Join or make another network…", self.window.add_network)
        self.menu.addSeparator()
        if state.is_creator():
            self.menu.addAction("Delete the network", self.leave)
        else:
            self.menu.addAction("Leave the network", self.leave)
        if system.firewall_blocks_known():
            self.menu.addAction("Let Server Link through the firewall", self.open_firewall)
        self.menu.addAction(f"About (version {paths.version()})", lambda: QMessageBox.about(
            self, APP_NAME, "Server Link connects the computers and phones at home: messages and files, a shared NAS "
            "with backup, and one AI for every computer. End-to-end encrypted (AES-256)."))

    def new_code(self):
        if QMessageBox.question(self, APP_NAME, "Make a new code? The old one stops working (machines already "
                                "in the network stay in).") == QMessageBox.StandardButton.Yes:
            self.change(admin.new_code)

    def rename(self):
        name, ok = QInputDialog.getText(self, APP_NAME, "The network's name:", text=self.plan["network"]["name"])
        if ok:
            self.change(admin.rename_network, name)

    def leave(self):
        creator = state.is_creator()
        if creator:
            q = "Delete the network? Every machine leaves it."
        else:
            q = "Leave the network? To come back you need its code again."
        if QMessageBox.question(self, APP_NAME, q) != QMessageBox.StandardButton.Yes:
            return
        if creator:
            self.change(admin.delete_network)
            return

        def work():
            try:
                admin.leave_network()
            except (admin.AdminError, OSError):
                state.leave()
        background(work, lambda *_: self.window.show_welcome())


class Window(QWidget):
    def __init__(self, start="network"):
        super().__init__()
        self.start = start
        self.setWindowTitle(APP_NAME)
        # (servers show the server icon the MC OS maintainer drew; computers keep the stand-in for now)
        self.setWindowIcon(QIcon.fromTheme("server-link-server" if paths.is_server() else "network-server",
                                           QIcon.fromTheme("network-server")))
        self.resize(1180, 760)
        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        # (a computer can be in several networks: this picks which one the window shows)
        self.bar = QWidget()
        bar = QHBoxLayout(self.bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addWidget(QLabel("Network:"))
        self.picker = QComboBox()
        self.picker.setMinimumWidth(260)
        self.picker.activated.connect(self.picked_network)
        bar.addWidget(self.picker)
        bar.addStretch()
        outer.addWidget(self.bar)
        outer.addWidget(self.stack)
        self.picker_items = None
        self.found = {}
        self.page = None
        self.browser = discovery.Browser(self.got_found)
        try:
            self.browser.start()
        except Exception:  # noqa: BLE001 - the service's list still works
            pass
        system.start()
        if paths.slot() not in paths.slots():
            paths.set_slot("")
        self.fill_picker()
        if state.network():
            self.show_network()
        else:
            self.show_welcome()
        QTimer(self, interval=3000, timeout=self.welcome_refresh).start()

    # ------------------------------------------------------------------ this computer's networks
    def fill_picker(self):
        slots = paths.slots()
        items = [(s, share.name_of(s) if store.load(os.path.join(paths.slot_folder(s), "network.json"), {}).get("plan")
                  else "Joining or making a network…") for s in slots]
        if items == self.picker_items:
            return
        self.picker_items = items
        self.picker.blockSignals(True)
        self.picker.clear()
        for s, name in items:
            self.picker.addItem(name, s)
        self.picker.addItem("+ Join or make another network…", None)
        self.picker.setCurrentIndex(max(0, self.picker.findData(paths.slot())))
        self.picker.blockSignals(False)
        self.bar.setVisible(len(slots) > 1)

    def picked_network(self, i):
        slot = self.picker.itemData(i)
        if slot is None:
            self.add_network()
        elif slot != paths.slot():
            self.switch(slot)

    def add_network(self):
        """One more network on this computer: Join or make one, like the first time."""
        self.switch(share.new_slot())

    def switch(self, slot):
        paths.set_slot(slot)
        self.picker_items = None
        self.fill_picker()
        if state.network():
            self.show_network()
        else:
            self.set_page(Welcome(self))

    def cancel_new_network(self):
        if paths.slot() and not state.network():
            share.remove_slot(paths.slot())
        self.switch("")

    def got_found(self, found):
        self.found = found
        peers.remember_found(found)

    def welcome_refresh(self):
        if paths.slot() not in paths.slots():  # (that network was taken off this computer)
            self.switch("")
            return
        self.fill_picker()
        if isinstance(self.page, Welcome):
            self.page.refresh()
            if state.network():
                self.show_network()

    def set_page(self, page):
        if self.page:
            if isinstance(self.page, NetworkPage):
                self.page.timer.stop()
            self.stack.removeWidget(self.page)
            self.page.deleteLater()
        self.page = page
        self.stack.addWidget(page)
        self.stack.setCurrentWidget(page)

    def show_welcome(self):
        if not isinstance(self.page, Welcome):
            self.set_page(Welcome(self))

    def show_network(self):
        page = NetworkPage(self)
        self.set_page(page)
        page.tabs.setCurrentWidget(page.messenger if self.start == "messenger" else page.home)
        self.start = "network"

    def closeEvent(self, event):
        self.browser.stop()
        super().closeEvent(event)


def main(argv=None, start="network"):
    """The window, always on the Network tab (MCOS Messenger's launcher:
    the same window on its Messenger tab)."""
    app = QApplication(argv or sys.argv)
    apply_color_scheme(app)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("server-link")
    app.setStyleSheet(STYLE)
    w = Window(start)
    w.show()
    return app.exec()
