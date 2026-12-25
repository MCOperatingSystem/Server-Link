# SPDX-License-Identifier: GPL-3.0-or-later
"""Server Link's window.

Not in a network: make one (you're its admin) or join one found on this local network
with its code. In a network, four tabs:
  Network    (opens first) the machines and the channels between them (the admin makes
             channels); this computer's own setup (the person here decides; the admin's
             suggestions wait there); sending text and files by hand; more machines (VMs)
  Messenger  MCOS Messenger's chats
  NAS        the shared folder (every computer can take part; each person decides)
  Settings   this computer and the network"""

import json
import os
import sys
import threading
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton,
                             QScrollArea, QSplitter, QStackedWidget, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from .. import discovery, paths, protocol, store
from ..dark_mode import apply_color_scheme
from ..node import admin, peers, share, state
from ..qt import STYLE, background
from ..node import channels as chans, setup as setups
from . import system
from ..media import runner
from .inside_view import InsideView, Settings
from .network_view import NetworkView, channel_text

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

class Side(QWidget):
    """What's picked in the network: a machine or a channel."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setMinimumWidth(280)
        self.lay = QVBoxLayout(self)
        self.show_none()

    def plan(self):
        return self.page.plan

    def show_pick(self, kind, key):
        clear(self.lay)
        if kind == "box" and key in self.plan().get("members", {}):
            self.show_machine(key)
        elif kind == "wire" and key in self.plan().get("channels", {}):
            self.show_channel(key)
        else:
            self.show_none()
        self.lay.addStretch()

    def show_none(self):
        clear(self.lay)
        if self.page.admin:
            self.lay.addWidget(label("<b>Channels</b>"))
            self.lay.addWidget(label(
                "Click a machine's <b>New channel</b> dot (or right-click / double-click anywhere), or drag it "
                "onto another machine. Pick what the channel carries and if it goes one way or both ways. An end "
                "can stay <b>not connected yet</b>: drag it onto a machine later. Make as many as you like.<br><br>Click a machine to look at what's inside it and suggest a setup. "
                "Right-click a channel to turn it around or delete it.", "muted"))
        else:
            self.lay.addWidget(label("<b>The network</b>"))
            self.lay.addWidget(label(
                "The admin makes the channels between the machines. What they're plugged into on this "
                "computer is up to you, in <b>This computer's setup</b>.", "muted"))
        self.lay.addStretch()

    def show_machine(self, did):
        plan = self.plan()
        m = plan["members"][did]
        info = self.page.info.get(did) or {}
        self.lay.addWidget(label(f"<b style='font-size:13pt'>{html(m['name'])}</b>"))
        kind = protocol.KINDS.get(m.get("kind"), "?")
        role = " · admin (made the network)" if did == plan["admin"] else " · admin" if did in state.admins(plan) else ""
        self.lay.addWidget(label(f"{kind}{role} · "
                                 f"{'online' if info.get('online') else 'can’t be reached'}", "muted"))
        mine = state.channels_for(plan, did)
        self.lay.addWidget(label(f"On {len(mine)} channel{'s' if len(mine) != 1 else ''}."))
        if m.get("kind") == "server":
            self.lay.addWidget(label("A server takes the admin's setup by itself.", "muted"))
        elif info.get("online") and m.get("kind") != "phone":
            self.lay.addWidget(label("Takes suggestions at once (and may change them after)."
                                     if info.get("auto_accept") else "Looks at suggestions and answers them.",
                                     "muted"))
        if m.get("kind") == "phone":
            self.lay.addWidget(label("A phone has no inside setup: text and files go to its chats, and its person "
                                     "opens a live channel to watch, listen, or send the camera or microphone.", "muted"))
        if self.page.admin:
            if m.get("kind") != "phone":
                look = QPushButton("Look inside / suggest a setup…" if did != self.page.me else "Open this computer's setup")
                look.clicked.connect(lambda: self.page.look_inside(did))
                self.lay.addWidget(look)
            rename = QPushButton("Rename…")
            rename.clicked.connect(lambda: self.rename(did))
            self.lay.addWidget(rename)
            if m.get("kind") == "server" and did != self.page.me:
                from ..node import remote
                who = remote.viewer(plan, did)
                if who and who != self.page.me:
                    name = plan["members"].get(who, {}).get("name") or "another computer"
                    self.lay.addWidget(label(f"Remote desktop is open on {html(name)}.", "muted"))
                    rd = QPushButton("Remote desktop here instead")
                    rd.clicked.connect(lambda: self.page.change(remote.start, did, done=REMOTE_NOTE))
                    self.lay.addWidget(rd)
                    end = QPushButton("Stop remote desktop")
                    end.clicked.connect(lambda: self.page.change(remote.stop, did))
                    self.lay.addWidget(end)
                elif who:
                    again = QPushButton("Remote desktop: show its window again")
                    again.clicked.connect(lambda: (remote.open_again(did), self.page.status.setText(
                        "Its window opens in a few seconds.")))
                    self.lay.addWidget(again)
                    end = QPushButton("Stop remote desktop")
                    end.clicked.connect(lambda: self.page.change(remote.stop, did))
                    self.lay.addWidget(end)
                else:
                    rd = QPushButton("Remote desktop")
                    rd.setToolTip("See its screen and use it with your mouse and keyboard (on the home network).")
                    rd.clicked.connect(lambda: self.page.change(remote.start, did, done=REMOTE_NOTE))
                    self.lay.addWidget(rd)
            if state.is_creator() and did != plan["admin"]:
                is_adm = did in state.admins(plan)
                adm = QPushButton("Not an admin any more" if is_adm else "Make it an admin too")
                adm.setToolTip("Admins can change the network: channels, suggestions, names, the code. "
                               "Only this computer (it made the network) chooses who is an admin. A phone admin "
                               "lets machines join only while its Server Link app is open.")
                adm.clicked.connect(lambda: self.page.change(admin.set_admin, did, not is_adm))
                self.lay.addWidget(adm)
            if did != self.page.me and (state.is_creator() or did not in state.admins(plan)):
                remove = QPushButton("Take it out of the network")
                remove.clicked.connect(lambda: self.remove(did, m["name"]))
                self.lay.addWidget(remove)

    def show_channel(self, cid):
        plan = self.plan()
        ch = plan["channels"][cid]
        def who(d):
            return plan["members"].get(d, {}).get("name", "?") if d else "not connected yet"
        self.lay.addWidget(label(f"<b style='font-size:13pt'>{html(channel_text(ch))}</b>"))
        self.lay.addWidget(label(f"{html(who(ch['a']))} {'↔' if ch.get('both') else '→'} {html(who(ch['b']))}"))
        self.lay.addWidget(label("It only carries something when both ends are connected to machines that have "
                                 "it plugged into something inside.", "muted"))
        if not self.page.admin:
            return
        for end, text in (("a", "From"), ("b", "To")):
            pick = QComboBox()
            for d, m in plan["members"].items():
                pick.addItem(m.get("name", "?"), d)
            pick.addItem("Not connected yet", "")
            pick.setCurrentIndex(max(0, pick.findData(ch[end])))
            pick.currentIndexChanged.connect(lambda _, e=end, p=pick: self.page.change(
                admin.set_channel, cid, **{e: p.currentData()}))
            self.lay.addWidget(label(text))
            self.lay.addWidget(pick)
        name = QLineEdit(ch.get("name") or "")
        name.setPlaceholderText("Name (like Sister's camera)")
        name.editingFinished.connect(lambda: self.page.change(admin.set_channel, cid, name=name.text()))
        self.lay.addWidget(name)
        both = QCheckBox("Both ways")
        both.setChecked(bool(ch.get("both")))
        both.toggled.connect(lambda on: self.page.change(admin.set_channel, cid, both=on))
        self.lay.addWidget(both)
        if not ch.get("both"):
            flip = QPushButton("Turn it around")
            flip.clicked.connect(lambda: self.page.change(admin.set_channel, cid, flip=True))
            self.lay.addWidget(flip)
        delete = QPushButton("Delete this channel")
        delete.clicked.connect(lambda: self.page.change(admin.remove_channel, cid))
        self.lay.addWidget(delete)

    def rename(self, did):
        name, ok = QInputDialog.getText(self, APP_NAME, "Its name in the network:",
                                        text=self.plan()["members"][did]["name"])
        if ok:
            self.page.change(admin.rename, did, name)

    def remove(self, did, name):
        if QMessageBox.question(self, APP_NAME, f"Take {name} out of the network? It needs the code to come "
                                "back.") == QMessageBox.StandardButton.Yes:
            self.page.change(admin.remove, did)


# ---------------------------------------------------------------------------- inside a machine

class SuggestDialog(QDialog):
    """The admin looks inside another machine and drafts a suggestion for it."""

    def __init__(self, page, did):
        super().__init__(page)
        self.page, self.did = page, did
        plan = page.plan
        name = plan["members"][did]["name"]
        self.setWindowTitle(f"Inside {name}")
        self.resize(1000, 660)
        lay = QVBoxLayout(self)
        self.note = label(f"Asking {html(name)}…", "muted")
        lay.addWidget(self.note)
        self.view = InsideView()
        self.view.failed = lambda t: self.note.setText(red(t))
        self.view.changed.connect(self.redraw)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(Settings(self.view))
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)
        row = QHBoxLayout()
        self.start_over = QPushButton("Start from what it has now")
        self.start_over.clicked.connect(self.from_current)
        row.addWidget(self.start_over)
        row.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        self.suggest = QPushButton(f"Suggest this to {name}")
        self.suggest.setObjectName("big")
        self.suggest.clicked.connect(self.send)
        row.addWidget(close)
        row.addWidget(self.suggest)
        lay.addLayout(row)
        self.current = None
        self.locks = []
        sug = plan.get("suggestions", {}).get(did)
        self.draft = copy_setup(sug["setup"]) if sug else None

        def done(result, error):
            if error:
                self.note.setText(red(f"{error} You can still draft a suggestion; it waits for {name} in the network."))
                result = {}
            self.current = result.get("setup") or setups.empty()
            self.locks = result.get("locks") or []
            if self.draft is None:
                self.draft = copy_setup(self.current)
            if not error:
                st = {"none": "", "waiting": " Your last suggestion is waiting for an answer.",
                      "applied": " It took your last suggestion.", "declined": " It said no to your last suggestion."}
                self.note.setText(f"What's plugged in on {html(name)} right now, as your draft. Right-click the "
                                  f"empty space to add, drag between dots to wire. Locked boxes (🔒) are its own: "
                                  f"a suggestion can't touch them.{st.get(result.get('suggestion'), '')}")
            self.redraw()
        if did == page.me:
            background(state.describe_setup, done)
        else:
            background(lambda: peers.call(did, "GET", "/net/setup", timeout=8), done)

    def redraw(self, setup=None):
        if setup is not None:
            self.draft = setup
        names = {d: m["name"] for d, m in self.page.plan["members"].items()}
        self.view.load(self.draft, state.channels_for(self.page.plan, self.did), names, True, self.locks)

    def from_current(self):
        self.draft = copy_setup(self.current or setups.empty())
        self.redraw()

    def send(self):
        try:
            admin.suggest(self.did, self.draft)
        except admin.AdminError as e:
            self.note.setText(red(str(e)))
            return
        self.accept()


def copy_setup(s):
    return json.loads(json.dumps(setups.clean(s)))


class HerePage(QWidget):
    """This computer's own setup, the admin's suggestion, locks and auto-accept."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.looking = False
        lay = QVBoxLayout(self)
        self.banner = QFrame()
        self.banner.setObjectName("card")
        b = QHBoxLayout(self.banner)
        self.banner_text = label("")
        b.addWidget(self.banner_text, 1)
        self.look = QPushButton("Look at it")
        self.look.clicked.connect(self.toggle_look)
        self.take = QPushButton("Take it")
        self.take.setObjectName("big")
        self.take.clicked.connect(lambda: self.answer(True))
        self.no = QPushButton("No thanks")
        self.no.clicked.connect(lambda: self.answer(False))
        for w in (self.look, self.take, self.no):
            b.addWidget(w)
        lay.addWidget(self.banner)
        top = QHBoxLayout()
        self.auto = QCheckBox("Take the admin's suggestions by themselves (you can still change everything after)")
        self.auto.toggled.connect(lambda on: state.save_settings({"auto_accept": on}))
        top.addWidget(self.auto, 1)
        lay.addLayout(top)
        locks = QHBoxLayout()
        never = QLabel("Suggestions may never change what sends:")
        locks.addWidget(never)
        self.kind_locks = {}
        for kind, spec in protocol.CHANNEL_TYPES.items():
            box = QCheckBox(spec["label"].lower().replace("&", "&&"))
            box.toggled.connect(lambda on, k=kind: self.lock_kind(k, on))
            locks.addWidget(box)
            self.kind_locks[kind] = box
        locks.addStretch()
        lay.addLayout(locks)
        self.help = label("", "muted")
        lay.addWidget(self.help)
        self.view = InsideView()
        self.view.failed = lambda t: self.page.status.setText(red(t))
        self.view.changed.connect(lambda s: (state.save_setup(s), self.refresh(force=True)))
        self.view.locks_changed.connect(lambda locks: (state.save_setup(locks=locks), self.refresh(force=True)))
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(Settings(self.view))
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)

    def refresh(self, force=False):
        net = state.network()
        if not net:
            return
        st = state.setup_state()
        sug = state.suggestion(net)
        waiting = state.suggestion_state(net) == "waiting"
        self.banner.setVisible(waiting)
        if not waiting:
            self.looking = False
        self.banner_text.setText("<b>The admin suggests a setup for this computer.</b> Look at it first if you "
                                 "like. Your locked parts stay as they are either way.")
        self.look.setText("Back to mine" if self.looking else "Look at it")
        server = state.kind() == "server"
        self.auto.blockSignals(True)
        self.auto.setChecked(state.settings()["auto_accept"])
        self.auto.setEnabled(not server)
        self.auto.blockSignals(False)
        for kind, box in self.kind_locks.items():
            box.blockSignals(True)
            box.setChecked(f"send:{kind}" in st["locks"])
            box.blockSignals(False)
        names = {d: m["name"] for d, m in net["plan"]["members"].items()}
        mine = state.my_channels(net)
        if self.looking and sug:
            types = {c: ch["type"] for c, ch in net["plan"].get("channels", {}).items()}
            preview = setups.merge(st["setup"], sug["setup"], st["locks"], types)
            self.help.setText("This is what this computer would look like with the suggestion (nothing changes "
                              "until you press Take it).")
            self.view.load(preview, mine, names, False, st["locks"])
            return
        self.help.setText(("This is a server: the admin's setup is taken by itself. " if server else "") +
                          "Right-click the empty space (or Shift+A) to add a box, drag from a dot to wire it (let go "
                          "on empty space to add what fits), right-click a box to lock, rename or remove it. "
                          "Drag on empty space to pick several; middle-drag moves around, the wheel zooms. "
                          "Nothing leaves or arrives that isn't wired here.")
        self.view.load(st["setup"], mine, names, True, st["locks"], can_lock=True, problems=runner.status())

    def toggle_look(self):
        self.looking = not self.looking
        self.refresh(force=True)

    def answer(self, yes):
        state.answer_suggestion(yes)
        self.looking = False
        self.refresh(force=True)

    def lock_kind(self, kind, on):
        locks = set(state.setup_state()["locks"])
        (locks.add if on else locks.discard)(f"send:{kind}")
        state.save_setup(locks=sorted(locks))


# ---------------------------------------------------------------------------- messages

class MessagesPage(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        lay = QVBoxLayout(self)
        self.log = QListWidget()
        self.log.setWordWrap(True)
        lay.addWidget(self.log, 1)
        self.where = label("", "muted")
        lay.addWidget(self.where)
        row = QHBoxLayout()
        self.text = QLineEdit()
        self.text.setPlaceholderText("Write a message…")
        self.text.returnPressed.connect(self.send)
        row.addWidget(self.text, 1)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self.send)
        row.addWidget(self.send_button)
        self.files_button = QPushButton("Send files…")
        self.files_button.clicked.connect(self.send_files)
        row.addWidget(self.files_button)
        lay.addLayout(row)
        self.count = None

    def targets(self, node_type, kind):
        """The channels wired from this computer's chat (or folder) node."""
        st = setups.clean(state.setup_state()["setup"])
        mine = state.my_channels()
        out = []
        for a, b, _, _ in st["links"]:
            src, dst = st["nodes"][a], st["nodes"][b]
            if src["type"] == node_type and dst["type"] == setups.CHANNEL_OUT:
                cid = dst["props"].get("channel")
                if cid in mine and mine[cid]["send"] and mine[cid]["type"] == kind:
                    out.append(cid)
        return out

    def refresh(self):
        msgs = chans.messages()
        if len(msgs) != self.count:
            self.count = len(msgs)
            self.log.clear()
            for m in msgs[-500:]:
                who = "You" if m.get("sent") else peers.name_of(m.get("from"))
                when = time.strftime("%H:%M", time.localtime(m.get("time", 0)))
                self.log.addItem(QListWidgetItem(f"{when}  {who}: {m.get('text')}"))
            self.log.scrollToBottom()
        net = state.network()
        texts, files = self.targets("chat", "text"), self.targets("folder", "files")
        names = lambda cids: ", ".join(peers.name_of(state.my_channels(net)[c]["other"]) for c in cids)  # noqa: E731
        self.send_button.setEnabled(bool(texts))
        self.files_button.setEnabled(bool(files))
        self.where.setText((f"Messages go to: {names(texts)}. " if texts else
                            "To send messages, wire a Chat's \"What you type\" to a text channel in This computer's setup. ")
                           + (f"Files go to: {names(files)}." if files else ""))

    def send(self):
        text = self.text.text().strip()
        if not text:
            return
        targets = self.targets("chat", "text")
        self.text.clear()

        def work():
            problems = []
            for cid in targets:
                try:
                    chans.send_text(cid, text)
                except (peers.PeerError, OSError) as e:
                    problems.append(str(e))
            if problems:
                raise peers.PeerError(" ".join(problems))
        background(work, lambda _, e: self.page.status.setText(red(str(e)) if e else "Sent."))

    def send_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Send files")
        if not files:
            return
        targets = self.targets("folder", "files")
        self.page.status.setText("Sending…")

        def work():
            for cid in targets:
                chans.send_files(cid, files)
            return len(files)
        background(work, lambda n, e: self.page.status.setText(red(str(e)) if e else f"Sent {n} file(s)."))


# ---------------------------------------------------------------------------- the network page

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
        split = QSplitter()
        self.view = NetworkView()
        self.view.failed = lambda t: self.status.setText(red(t))
        self.side = Side(self)
        self.view.picked.connect(self.side.show_pick)
        split.addWidget(self.view)
        split.addWidget(self.side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        # Network (opens first): the map of machines and channels, this computer's own setup,
        # sending by hand, more machines; then Messenger, NAS and Settings.
        self.net_tabs = QTabWidget()
        self.net_tabs.setDocumentMode(True)
        self.tabs.addTab(self.net_tabs, "Network")
        self.net_tabs.addTab(split, "Machines and channels")
        self.here = HerePage(self)
        self.net_tabs.addTab(self.here, "This computer's setup")
        self.messages = MessagesPage(self)
        self.net_tabs.addTab(self.messages, "Send text and files")
        self.vms = None
        if not os.environ.get("SERVER_LINK_VM"):  # (a VM's own window doesn't make VMs)
            from .vms import VmsPage
            self.vms = VmsPage(self)
            self.net_tabs.addTab(self.vms, "More machines")
            self.view.show_vms = lambda: (self.show_tab(self.vms), self.vms.make())
        from .messenger import Messenger
        from .pages import NasPage, SettingsPage
        self.messenger = Messenger()
        self.tabs.addTab(self.messenger, "Messenger")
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

    def show_tab(self, widget):
        if self.net_tabs.indexOf(widget) >= 0:
            self.tabs.setCurrentWidget(self.net_tabs)
            self.net_tabs.setCurrentWidget(widget)
        else:
            self.tabs.setCurrentWidget(widget)

    def look_inside(self, did):
        if did == self.me:
            self.show_tab(self.here)
            return
        d = SuggestDialog(self, did)
        if d.exec():
            self.status.setText(f"Suggested. {html(self.plan['members'][did]['name'])} decides what to do with it.")

    def next_step(self):
        """A line on what to do next, while the network is new."""
        from ..node import messenger
        members = self.plan.get("members", {})
        mine = state.channels_for(self.plan, self.me)
        if self.admin and len(members) == 1:
            hint = ("<b>Next:</b> install Server Link on the other computers and phones, open it there and pick "
                    "<b>Join</b>, then type the network code shown at the top right.")
        elif self.admin and not self.plan.get("channels") and not messenger.on_for_network(self.plan):
            hint = ("<b>Next:</b> to chat, turn on Messenger in the Settings tab. To send video, sound, files or text "
                    "between two machines, click a machine's <b>New channel</b> dot.")
        elif not self.admin and not mine:
            hint = ("You're in the network. The admin decides what this computer is connected to; "
                    "nothing is shared until they do.")
        else:
            hint = ""
        cur = self.status.text()
        if hint and (not cur or cur == getattr(self, "hint", None)):
            self.status.setText(hint)
        elif not hint and cur and cur == getattr(self, "hint", None):
            self.status.setText("")
        self.hint = hint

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
            self.view.load(self.plan, self.info, self.me, self.admin)
            self.side.show_pick(*(self.view.picked_now() or ("", None)))
            self.next_step()
        self.show_asks()
        waiting = state.suggestion_state(net) == "waiting"
        self.net_tabs.setTabText(1, "This computer's setup (suggestion waiting)" if waiting else "This computer's setup")
        self.tabs.setTabText(0, "Network (suggestion waiting)" if waiting else "Network")
        self.here.refresh()
        self.messages.refresh()
        if self.vms and self.tabs.currentWidget() is self.net_tabs and self.net_tabs.currentWidget() is self.vms:
            self.vms.refresh()
        if self.tabs.currentWidget() is self.nas:
            self.nas.refresh()
        if self.tabs.currentWidget() is self.settings_page:
            self.settings_page.refresh()
        self.slow += 1
        if self.slow % 4 == 0:
            self.ask()
        if self.slow % 30 == 1:
            threading.Thread(target=system.firewall_blocks, daemon=True).start()  # (slow: asks the system)
        self.fw_frame.setVisible(system.firewall_blocks_known())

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
                self.view.load(self.plan, self.info, self.me, self.admin)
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
            self, APP_NAME, "Server Link connects the computers at home: text, files, live video and live audio, "
            "end-to-end encrypted."))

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
            q = "Delete the network? Every machine leaves it, and all channels are gone."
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
        self.setWindowIcon(QIcon.fromTheme("network-server"))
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
        page.tabs.setCurrentWidget(page.messenger if self.start == "messenger" else page.net_tabs)
        page.net_tabs.setCurrentIndex(0)
        self.start = "network"

    def closeEvent(self, event):
        self.browser.stop()
        super().closeEvent(event)


def main(argv=None, start="network"):
    """The window, always on Network > Machines and channels (MCOS Messenger's launcher:
    the same window on its Messenger tab)."""
    app = QApplication(argv or sys.argv)
    apply_color_scheme(app)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("server-link")
    app.setStyleSheet(STYLE)
    w = Window(start)
    w.show()
    return app.exec()
