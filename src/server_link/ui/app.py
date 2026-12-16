# SPDX-License-Identifier: GPL-3.0-or-later
"""Server Link's window.

Not in a network: make one (you're its admin) or join one found on this local network
with its code. In a network:
  Network        the node editor (the admin changes it; everyone sees it)
  Use            what this computer may use on the others: messages, files, AI, Minecraft
  This computer  what the person here allows: their yes or no, limits, shared folders"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse

from PyQt6.QtCore import QDate, Qt, QTime, QTimer
from PyQt6.QtGui import QGuiApplication, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDateEdit, QDialog, QDoubleSpinBox, QFileDialog,
                             QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                             QMenu, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QSplitter,
                             QStackedWidget, QTabWidget, QTimeEdit, QToolButton, QVBoxLayout, QWidget)

from .. import discovery, paths, protocol, store
from ..node import admin, peers, state
from ..qt import STYLE, background
from . import places, system
from .editor import Editor, rule_summary, shown_services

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
    def __init__(self, parent, netname, host, port):
        super().__init__(parent)
        self.host, self.port, self.joined = host, port, None
        self.setWindowTitle(f"Join {netname}")
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        lay.addWidget(label(f"Type <b>{html(netname)}</b>'s network code. The network's admin finds it in "
                            "Server Link, at the top of the Network tab."))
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
        self.ok = QPushButton("Join")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.go)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)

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
        background(lambda: peers.join(self.host, self.port, code, name), done)


class Welcome(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        page, lay = scroll_page()
        QVBoxLayout(self).addWidget(page)
        lay.addWidget(label("Server Link", "title"))
        lay.addWidget(label("Connect your computers, servers and phones on this local network. One person "
                            "makes the network and decides who may use what; everyone else joins with a code.",
                            "muted"))
        frame, c = card("Join a network")
        self.found = QVBoxLayout()
        c.addLayout(self.found)
        by_address = QPushButton("Join by the admin computer's address…")
        by_address.setFlat(True)
        by_address.clicked.connect(self.join_by_address)
        c.addWidget(by_address, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(frame)
        frame, c = card("Make a new network")
        c.addWidget(label("You'll be its admin: you decide which machine may use what on which.", "muted"))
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
        nets = {}
        for did, f in {**peers.found(max_age=300), **self.window.found}.items():
            if f.get("admin") == "1" and f.get("net") and f.get("addresses"):
                nets[f["net"]] = f
        return nets

    def refresh(self):
        clear(self.found)
        nets = self.networks()
        for f in nets.values():
            row = QHBoxLayout()
            row.addWidget(label(f"<b>{html(f.get('netname') or 'A network')}</b><br>"
                                f"<span style='color:gray'>admin: {html(f.get('name'))}</span>"), 1)
            join = QPushButton("Join")
            join.setObjectName("big")
            join.clicked.connect(lambda _=False, f=f: self.join(f.get("netname"), f["addresses"][0],
                                                                 int(f.get("port") or protocol.PORT)))
            row.addWidget(join)
            self.found.addLayout(row)
        if not nets:
            wait = time.time() - self.started < 8
            self.found.addWidget(label("Looking for networks on this local network…" if wait else
                                       "No network found here yet. The admin's computer has to be on, with "
                                       "Server Link installed.", "muted"))

    def join(self, netname, host, port):
        d = JoinDialog(self, netname or "the network", host, port)
        if d.exec() and d.joined:
            self.window.show_network()

    def join_by_address(self):
        text, ok = QInputDialog.getText(self, APP_NAME, "The admin computer's address on this network "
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


# ---------------------------------------------------------------------------- the node editor tab

class Side(QWidget):
    """What's picked in the editor: a machine, a wire or a rule."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setMinimumWidth(290)
        self.lay = QVBoxLayout(self)
        self.show_none()

    def plan(self):
        return self.page.plan

    def show_pick(self, kind, ident):
        clear(self.lay)
        try:
            {"machine": self.show_machine, "wire": self.show_wire, "rule": self.show_rule}.get(
                kind, lambda _i: self.show_none())(ident)
        except KeyError:
            self.show_none()
        self.lay.addStretch()

    def show_none(self):
        clear(self.lay)
        if self.page.admin:
            self.lay.addWidget(label("<b>How to wire</b>"))
            self.lay.addWidget(label("Drag from a machine's <b>shares</b> dot (right) to another machine's "
                                     "<b>uses</b> dot (left) of the same kind. That machine may then use it, one "
                                     "way only.<br><br>Right-click a wire to put a rule on it (time window, size "
                                     "limit, expires, always ask first, look only). Click a wire, rule or machine "
                                     "for its settings. Delete removes what's picked.", "muted"))
        else:
            self.lay.addWidget(label("Only the network's admin changes wires. Click anything to see it.", "muted"))
        self.lay.addStretch()

    def show_machine(self, did):
        m = self.plan()["members"][did]
        info = self.page.info.get(did) or {}
        adm = self.page.admin
        self.lay.addWidget(label(f"<b style='font-size:13pt'>{html(m['name'])}</b>"))
        self.lay.addWidget(label(f"{protocol.KINDS.get(m.get('kind'), '?')} · "
                                 + ("online" if info.get("online") else "can't be reached right now"), "muted"))
        if adm:
            rename = QPushButton("Rename…")
            rename.clicked.connect(lambda: self.rename(did))
            self.lay.addWidget(rename, 0, Qt.AlignmentFlag.AlignLeft)
        s = info.get("settings") or {}
        if m.get("kind") == "server":
            self.lay.addWidget(label("<b>Run by the admin</b> (the person at its screen can't change this)"))
            managed = dict(state.DEFAULT_SETTINGS, **(self.plan().get("managed", {}).get(did) or {}))
            allow = dict(state.DEFAULT_SETTINGS["allow"], **managed.get("allow", {}))
            for svc in shown_services("server"):
                box = QCheckBox(f"Shares {protocol.SERVICES[svc]['label']}")
                box.setChecked(bool(allow.get(svc, True)))
                box.setEnabled(adm)
                box.toggled.connect(lambda on, svc=svc: self.manage(did, allow={**allow, svc: on}))
                self.lay.addWidget(box)
            spin = QDoubleSpinBox()
            spin.setRange(0, 100000)
            spin.setSuffix(" GB for received files")
            spin.setValue(float(managed.get("inbox_limit_gb") or 0))
            spin.setEnabled(adm)
            spin.editingFinished.connect(lambda: self.manage(did, inbox_limit_gb=spin.value()))
            self.lay.addWidget(spin)
        elif s:
            self.lay.addWidget(label("<b>What its person allows</b>"))
            lines = ["Takes changes by itself" if s.get("auto_accept") else "Asks before every change",
                     f"Takes up to {s.get('inbox_limit_gb', 0):g} GB of files "
                     f"({(s.get('inbox_used') or 0) / GB:.1f} GB used)"]
            off = [protocol.SERVICES[k]["label"] for k, v in (s.get("allow") or {}).items() if not v]
            if off:
                lines.append("Never shares: " + ", ".join(off))
            if s.get("folders"):
                lines.append("Shared folders: " + ", ".join(s["folders"]))
            self.lay.addWidget(label("<br>".join(html(x) for x in lines), "muted"))
        if adm and did != self.page.me:
            remove = QPushButton(QIcon.fromTheme("list-remove"), "Remove from the network")
            remove.clicked.connect(lambda: self.remove(did, m["name"]))
            self.lay.addWidget(remove, 0, Qt.AlignmentFlag.AlignLeft)

    def show_wire(self, lid):
        link = self.plan()["links"][lid]
        members = self.plan()["members"]
        adm = self.page.admin
        spec = protocol.SERVICES[link["service"]]
        self.lay.addWidget(label(f"<b style='font-size:13pt'>{spec['label']}</b>"))
        self.lay.addWidget(label(f"<b>{html(members[link['from']]['name'])}</b> may use this on "
                                 f"<b>{html(members[link['to']]['name'])}</b>: {html(spec['help'].lower())}. "
                                 "Not the other way round.", "muted"))
        o = dict(spec["options"], **(link.get("options") or {}))
        if link["service"] == "files":
            send = QCheckBox("May send files to it")
            send.setChecked(bool(o.get("send")))
            send.setEnabled(adm)
            send.toggled.connect(lambda on: self.page.change(admin.set_options, lid, dict(o, send=on)))
            self.lay.addWidget(send)
            browse = QComboBox()
            browse.addItems(["Can't open its shared folders", "Opens its shared folders (look only)",
                             "Opens and changes its shared folders"])
            browse.setCurrentIndex(["none", "read", "write"].index(o.get("browse") or "none"))
            browse.setEnabled(adm)
            browse.currentIndexChanged.connect(lambda i: self.page.change(
                admin.set_options, lid, dict(o, browse=["none", "read", "write"][i])))
            self.lay.addWidget(browse)
        if link["service"] == "minecraft":
            control = QCheckBox("May start and stop them")
            control.setChecked(bool(o.get("control", True)))
            control.setEnabled(adm)
            control.toggled.connect(lambda on: self.page.change(admin.set_options, lid, dict(o, control=on)))
            self.lay.addWidget(control)
        st = ((self.page.info.get(link["to"]) or {}).get("approvals") or {}).get(lid)
        words = {"approved": "Approved by its person.", "waiting": "Waiting for its person's yes.",
                 "refused": "Its person said no.", "blocked": "That machine doesn't share this at all.",
                 None: "Can't ask that machine right now."}.get(st, st)
        ok, why = state.rules_ok(link)
        self.lay.addWidget(label(html(words) + ("" if ok else "<br>" + red(why))))
        if link.get("rules"):
            self.lay.addWidget(label("Rules on it: " + ", ".join(
                html(protocol.RULES[r["type"]]["label"]) for r in link["rules"]), "muted"))
        if adm:
            add = QPushButton("Add a rule ▾")
            menu = QMenu(add)
            for key, rs in protocol.RULES.items():
                if not rs.get("for") or link["service"] in rs["for"]:
                    menu.addAction(rs["label"], lambda k=key: self.page.change(admin.add_rule, lid, k))
            add.setMenu(menu)
            self.lay.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)
            delete = QPushButton(QIcon.fromTheme("edit-delete"), "Delete this wire")
            delete.clicked.connect(lambda: self.page.change(admin.remove_link, lid))
            self.lay.addWidget(delete, 0, Qt.AlignmentFlag.AlignLeft)

    def show_rule(self, rid):
        rule = None
        for link in self.plan()["links"].values():
            for r in link.get("rules") or []:
                if r["id"] == rid:
                    rule = r
        if rule is None:
            raise KeyError(rid)
        spec = protocol.RULES[rule["type"]]
        adm = self.page.admin
        o = dict(spec["options"], **(rule.get("options") or {}))
        self.lay.addWidget(label(f"<b style='font-size:13pt'>{spec['label']}</b>"))
        self.lay.addWidget(label(html(spec["help"]) + ".", "muted"))

        def save(**kw):
            self.page.change(admin.set_rule, rid, dict(o, **kw))
        if rule["type"] == "time":
            days = QHBoxLayout()
            for i, n in enumerate(["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]):
                b = QCheckBox(n)
                b.setChecked(i in (o.get("days") or []))
                b.setEnabled(adm)
                b.toggled.connect(lambda on, i=i: save(days=sorted(set(o.get("days") or []) ^ {i})))
                days.addWidget(b)
            self.lay.addLayout(days)
            row = QHBoxLayout()
            start, end = QTimeEdit(QTime.fromString(o.get("start", "08:00"), "HH:mm")), \
                QTimeEdit(QTime.fromString(o.get("end", "22:00"), "HH:mm"))
            for w in (start, end):
                w.setDisplayFormat("HH:mm")
                w.setEnabled(adm)
            start.editingFinished.connect(lambda: save(start=start.time().toString("HH:mm")))
            end.editingFinished.connect(lambda: save(end=end.time().toString("HH:mm")))
            row.addWidget(QLabel("from"))
            row.addWidget(start)
            row.addWidget(QLabel("to"))
            row.addWidget(end)
            self.lay.addLayout(row)
        if rule["type"] == "size":
            spin = QDoubleSpinBox()
            spin.setRange(0.01, 100000)
            spin.setSuffix(" GB")
            spin.setValue(float(o.get("gb") or 5))
            spin.setEnabled(adm)
            spin.editingFinished.connect(lambda: save(gb=spin.value()))
            self.lay.addWidget(spin)
        if rule["type"] == "expires":
            date = QDateEdit(QDate.fromString(o.get("date"), "yyyy-MM-dd") if o.get("date")
                             else QDate.currentDate().addDays(7))
            date.setCalendarPopup(True)
            date.setEnabled(adm)
            date.editingFinished.connect(lambda: save(date=date.date().toString("yyyy-MM-dd")))
            self.lay.addWidget(date)
            if not o.get("date"):
                save(date=date.date().toString("yyyy-MM-dd"))
        self.lay.addWidget(label(html(rule_summary(dict(rule, options=o))), "muted"))
        if adm:
            delete = QPushButton(QIcon.fromTheme("edit-delete"), "Delete this rule")
            delete.clicked.connect(lambda: self.page.change(admin.remove_rule, rid))
            self.lay.addWidget(delete, 0, Qt.AlignmentFlag.AlignLeft)

    def rename(self, did):
        name, ok = QInputDialog.getText(self, APP_NAME, "New name:", text=self.plan()["members"][did]["name"])
        if ok:
            self.page.change(admin.rename, did, name)

    def manage(self, did, **settings):
        self.page.change(admin.set_managed, did, settings)

    def remove(self, did, name):
        if QMessageBox.question(self, APP_NAME, f"Take {name} out of the network? It can join again with the "
                                "code.") == QMessageBox.StandardButton.Yes:
            self.page.change(admin.remove, did)


# ---------------------------------------------------------------------------- what this computer may use

class ChatDialog(QDialog):
    def __init__(self, parent, did, can_send):
        super().__init__(parent)
        self.did = did
        self.setWindowTitle(f"Messages with {peers.name_of(did)}")
        self.resize(480, 520)
        lay = QVBoxLayout(self)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        lay.addWidget(self.view)
        row = QHBoxLayout()
        self.entry = QLineEdit()
        self.entry.setPlaceholderText("Write a message…" if can_send else
                                      "You may only read here (the admin hasn't wired Text from you to them).")
        self.entry.setEnabled(can_send)
        self.entry.returnPressed.connect(self.send)
        row.addWidget(self.entry, 1)
        send = QPushButton("Send")
        send.setEnabled(can_send)
        send.clicked.connect(self.send)
        row.addWidget(send)
        lay.addLayout(row)
        self.note = label("", "muted")
        lay.addWidget(self.note)
        self.timer = QTimer(self, interval=1500, timeout=self.fill)
        self.timer.start()
        self.fill()

    def fill(self):
        lines = []
        for m in state.messages():
            if m.get("with") == self.did:
                who = "You" if m.get("sent") else peers.name_of(self.did)
                lines.append(f"{time.strftime('%H:%M', time.localtime(m['time']))}  {who}: {m['text']}")
        text = "\n".join(lines)
        if text != self.view.toPlainText():
            self.view.setPlainText(text)
            self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())

    def send(self):
        text = self.entry.text().strip()
        if not text:
            return
        self.entry.clear()

        def done(_, error):
            self.note.setText(red(str(error)) if error else "")
            self.fill()
        background(lambda: peers.send_text(self.did, text), done)


class UsePage(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        outer, self.lay = scroll_page()
        QVBoxLayout(self).addWidget(outer)
        self.signature = None
        self.mc = {}

    def refresh(self):
        net = state.network()
        if not net:
            return
        plan, me = net["plan"], self.page.me
        mine = {}
        for lid, link in plan["links"].items():
            if link["from"] == me:
                mine.setdefault(link["to"], {})[link["service"]] = (lid, link)
        talkers = {m["with"] for m in state.messages()}
        sig = json.dumps([mine, sorted(talkers), {d: (self.page.info.get(d) or {}).get("online") for d in mine},
                          {d: ((self.page.info.get(d) or {}).get("approvals") or {}) for d in mine},
                          state.settings().get("ai_from"), self.mc], sort_keys=True, default=str)
        if sig == self.signature:
            return
        self.signature = sig
        clear(self.lay)
        if not mine and not talkers:
            self.lay.addWidget(label("This computer may't use anything on the others yet. The network's admin "
                                     "adds that with wires in the Network tab.".replace("may't", "can't"), "muted"))
        for did in sorted(set(mine) | (talkers & set(plan["members"])), key=lambda d: plan["members"][d]["name"].lower()):
            self.lay.addWidget(self.machine_card(did, mine.get(did, {})))
        self.lay.addStretch()

    def machine_card(self, did, wires):
        info = self.page.info.get(did) or {}
        m = self.page.plan["members"][did]
        frame, c = card(html(m["name"]))
        c.addWidget(label("online" if info.get("online") else "can't be reached right now", "muted"))
        approvals = info.get("approvals") or {}

        def note_for(lid):
            st = approvals.get(lid)
            if st and st != "approved":
                return {"waiting": "waiting for their yes", "refused": "they said no",
                        "blocked": "they don't share this"}.get(st, st)
            return ""
        row = QHBoxLayout()
        chat = QPushButton(QIcon.fromTheme("mail-message-new"), "Messages")
        chat.clicked.connect(lambda: ChatDialog(self, did, "text" in wires).exec())
        row.addWidget(chat)
        if "files" in wires:
            lid, link = wires["files"]
            opts = state.effective_options(link)
            port = state.ports().get(did)
            if opts.get("browse") in ("read", "write") or opts.get("send"):
                open_b = QPushButton(QIcon.fromTheme("folder-remote"), "Open its files")
                open_b.clicked.connect(lambda: self.open_files(port))
                row.addWidget(open_b)
            if opts.get("send"):
                send = QPushButton(QIcon.fromTheme("document-send"), "Send files…")
                send.clicked.connect(lambda: self.send_files(did, port))
                row.addWidget(send)
        row.addStretch()
        c.addLayout(row)
        for svc in ("text", "files"):
            if svc in wires and note_for(wires[svc][0]):
                c.addWidget(label(f"{protocol.SERVICES[svc]['label']}: {note_for(wires[svc][0])}", "muted"))
        if "ai" in wires:
            lid, _ = wires["ai"]
            use = QCheckBox("Run Local AI on this machine (instead of here)")
            use.setChecked(state.settings().get("ai_from") == did)
            use.toggled.connect(lambda on: self.use_ai(did if on else None, info.get("specs")))
            c.addWidget(use)
            if note_for(lid):
                c.addWidget(label("AI: " + note_for(lid), "muted"))
        if "minecraft" in wires:
            lid, link = wires["minecraft"]
            c.addWidget(label("<b>Minecraft servers</b>"))
            for s in (self.mc.get(did) or {}).get("servers") or []:
                c.addWidget(self.mc_row(did, s, state.effective_options(link).get("control", True)))
            if (self.mc.get(did) or {}).get("message"):
                c.addWidget(label(html(self.mc[did]["message"]), "muted"))
            if note_for(lid):
                c.addWidget(label(note_for(lid), "muted"))
        return frame

    def mc_row(self, did, s, control):
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        state_text = {"running": "On", "starting": "Starting…", "stopping": "Stopping…", "stopped": "Off",
                      "crashed": "Crashed (start it again)"}.get(s["state"], s["state"])
        lay.addWidget(label(f"{html(s['name'])} <span style='color:gray'>{html(s['kind'].title())} "
                            f"{html(s['version'])}</span> · {state_text}"), 1)
        host = (peers.targets(did) or [("?", 0)])[0][0]
        address = host if s["port"] == 25565 else f"{host}:{s['port']}"
        copy = QPushButton(QIcon.fromTheme("edit-copy"), "Copy address")
        copy.setToolTip(f"{address} (Minecraft: Multiplayer → Add Server → paste)")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(address))
        lay.addWidget(copy)
        if control:
            on = s["state"] in ("running", "starting")
            b = QPushButton("Stop" if on else "Start")
            b.clicked.connect(lambda: self.switch(did, s["id"], on))
            lay.addWidget(b)
        return row

    def fetch_minecraft(self):
        """The Minecraft lists (asked in the background)."""
        wired = [l["to"] for l in self.page.plan.get("links", {}).values()
                 if l["from"] == self.page.me and l["service"] == "minecraft"]

        def work():
            out = {}
            for did in wired:
                try:
                    out[did] = peers.call(did, "GET", "/api/minecraft", timeout=6)
                except peers.PeerError as e:
                    out[did] = {"servers": [], "message": str(e)}
            return out

        def done(result, error):
            if result is not None:
                self.mc = result
                self.refresh()
        if wired:
            background(work, done)

    def switch(self, did, sid, on):
        def done(_, error):
            if error:
                QMessageBox.warning(self, APP_NAME, str(error))
            self.fetch_minecraft()
        background(lambda: peers.call(did, "POST", f"/api/minecraft/{sid}/{'stop' if on else 'start'}"), done)

    def use_ai(self, did, specs):
        state.save_settings({"ai_from": did})
        path = os.path.join(paths.config(), "local-ai.json")
        if did:
            store.save(path, {"server": did, "name": peers.name_of(did), "host": f"127.0.0.1:{protocol.AI_PORT}",
                              "specs": specs, "time": time.time()})
        else:
            try:
                os.remove(path)
            except OSError:
                pass
        self.signature = None
        self.refresh()

    def open_files(self, port):
        if not port or not places.open_files(port):
            QMessageBox.information(self, APP_NAME, "Open this address in a file manager: " + places.url(port or 0))

    def send_files(self, did, port):
        files, _ = QFileDialog.getOpenFileNames(self, f"Send files to {peers.name_of(did)}")
        if not files:
            return
        folder = f"Send to {peers.name_of(did)}"

        def work():
            import http.client
            for f in files:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=900)
                with open(f, "rb") as fh:
                    c.request("PUT", "/" + urllib.parse.quote(folder) + "/" + urllib.parse.quote(os.path.basename(f)),
                              body=fh, headers={"Content-Length": str(os.path.getsize(f))})
                r = c.getresponse()
                body = r.read()
                c.close()
                if r.status >= 400:
                    raise RuntimeError(body.decode(errors="replace") or f"Refused ({r.status}).")
            return len(files)

        def done(n, error):
            if error:
                QMessageBox.warning(self, APP_NAME, f"Not everything was sent: {error}")
            else:
                QMessageBox.information(self, APP_NAME, f"Sent {n} file(s) to {peers.name_of(did)}.")
        background(work, done)


# ---------------------------------------------------------------------------- what this computer allows

class HerePage(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        outer, self.lay = scroll_page()
        QVBoxLayout(self).addWidget(outer)
        self.signature = None

    def refresh(self):
        net = state.network()
        if not net:
            return
        s = state.settings()
        states = state.my_states()
        sig = json.dumps([s, states, net["plan"]["links"], system.linger()], sort_keys=True, default=str)
        if sig == self.signature:
            return
        self.signature = sig
        clear(self.lay)
        plan = net["plan"]
        server = state.kind() == "server"
        names = {d: m["name"] for d, m in plan["members"].items()}

        def line(link):
            return f"<b>{html(names.get(link['from'], '?'))}</b>: {html(admin.link_label(link))}"
        waiting = [(lid, plan["links"][lid]) for lid, st in states.items() if st == "waiting"]
        if waiting:
            frame, c = card("Waiting for your yes")
            for lid, link in waiting:
                row = QHBoxLayout()
                row.addWidget(label(line(link)), 1)
                yes = QPushButton("Allow")
                yes.clicked.connect(lambda _=False, lid=lid: self.answer(lid, True))
                no = QPushButton("Refuse")
                no.clicked.connect(lambda _=False, lid=lid: self.answer(lid, False))
                row.addWidget(yes)
                row.addWidget(no)
                c.addLayout(row)
            self.lay.addWidget(frame)
        frame, c = card("Who may use this computer")
        allowed = [(lid, plan["links"][lid], st) for lid, st in states.items() if st != "waiting"]
        if not allowed:
            c.addWidget(label("Nobody yet.", "muted"))
        for lid, link, st in allowed:
            row = QHBoxLayout()
            words = {"approved": "", "refused": " · you said no", "blocked": " · you don't share this"}.get(st, "")
            row.addWidget(label(line(link) + html(words)), 1)
            if not server and st == "approved":
                stop = QPushButton("Stop it")
                stop.clicked.connect(lambda _=False, lid=lid: self.answer(lid, False))
                row.addWidget(stop)
            if not server and st == "refused":
                allow = QPushButton("Allow")
                allow.clicked.connect(lambda _=False, lid=lid: self.answer(lid, True))
                row.addWidget(allow)
            c.addLayout(row)
        self.lay.addWidget(frame)

        frame, c = card("Your rules for this computer")
        if server:
            c.addWidget(label("This is a <b>server</b>: the network's admin decides what it shares and its "
                              "limits (in the Network tab).", "muted"))
        auto = QCheckBox("Accept the admin's changes to this computer by itself")
        auto.setChecked(s["auto_accept"])
        auto.setEnabled(not server)
        auto.toggled.connect(lambda on: state.save_settings({"auto_accept": on}))
        c.addWidget(auto)
        c.addWidget(label("When this is off, every new or changed wire to this computer waits for your Allow. "
                          "Either way you can stop anything here at any time.", "muted"))
        for svc in shown_services(state.kind()):
            box = QCheckBox(f"Share {protocol.SERVICES[svc]['label']} at all")
            box.setChecked(s["allow"].get(svc, True))
            box.setEnabled(not server)
            box.toggled.connect(lambda on, svc=svc: state.save_settings({"allow": {**state.settings()["allow"], svc: on}}))
            c.addWidget(box)
        row = QHBoxLayout()
        row.addWidget(QLabel("Take at most"))
        spin = QDoubleSpinBox()
        spin.setRange(0, 100000)
        spin.setSuffix(" GB")
        spin.setValue(float(s["inbox_limit_gb"] or 0))
        spin.setEnabled(not server)
        spin.editingFinished.connect(lambda: state.save_settings({"inbox_limit_gb": spin.value()}))
        row.addWidget(spin)
        row.addWidget(QLabel(f"of received files ({state.inbox_used() / GB:.1f} GB now)"))
        row.addStretch()
        c.addLayout(row)
        received = QPushButton(QIcon.fromTheme("folder-download"), "Open received files")
        received.clicked.connect(self.open_received)
        c.addWidget(received, 0, Qt.AlignmentFlag.AlignLeft)
        self.lay.addWidget(frame)

        frame, c = card("Shared folders")
        c.addWidget(label("What others with a Files wire that may open folders see.", "muted"))
        for name, path in state.folders(s).items():
            row = QHBoxLayout()
            row.addWidget(label(f"{html(name)} <span style='color:gray'>({html(path)})</span>"), 1)
            rm = QPushButton("Stop sharing")
            rm.clicked.connect(lambda _=False, p=path: self.remove_folder(p))
            row.addWidget(rm)
            c.addLayout(row)
        add = QPushButton(QIcon.fromTheme("folder-new"), "Share a folder…")
        add.clicked.connect(self.add_folder)
        c.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)
        self.lay.addWidget(frame)

        keep = QCheckBox("Keep Server Link running after a restart, before anyone logs in")
        keep.setChecked(system.linger())
        keep.toggled.connect(system.set_linger)
        self.lay.addWidget(keep)
        self.lay.addStretch()

    def answer(self, lid, yes):
        state.answer(lid, yes)
        self.signature = None
        self.refresh()

    def open_received(self):
        os.makedirs(paths.received(), exist_ok=True)
        opener = shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, paths.received()], start_new_session=True)

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Share a folder", os.path.expanduser("~"))
        if not path:
            return
        s = state.settings()
        folders = list(s.get("folders") or [])
        if any(os.path.realpath(f.get("path", "")) == os.path.realpath(path) for f in folders):
            return
        base = os.path.basename(os.path.normpath(path)) or "Folder"
        name, n = base, 2
        while name in {f.get("name") for f in folders}:
            name, n = f"{base} {n}", n + 1
        folders.append({"name": name, "path": path})
        state.save_settings({"folders": folders})
        self.refresh()

    def remove_folder(self, path):
        s = state.settings()
        state.save_settings({"folders": [f for f in s.get("folders") or [] if f.get("path") != path]})
        self.refresh()


# ---------------------------------------------------------------------------- in a network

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
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        split = QSplitter()
        self.editor = Editor()
        self.side = Side(self)
        self.editor.picked.connect(self.side.show_pick)
        self.editor.failed.connect(lambda t: self.status.setText(red(t)))
        split.addWidget(self.editor)
        split.addWidget(self.side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        self.tabs.addTab(split, "Network")
        self.use = UsePage(self)
        self.tabs.addTab(self.use, "Use")
        self.here = HerePage(self)
        self.tabs.addTab(self.here, "This computer")
        self.stamp = None
        self.timer = QTimer(self, interval=1000, timeout=self.tick)
        self.timer.start()
        self.slow = 0
        self.asking = False
        self.tick()
        self.ask()

    def change(self, fn, *args):
        try:
            fn(*args)
        except admin.AdminError as e:
            self.status.setText(red(str(e)))
            return
        self.status.setText("Saved. It reaches the other machines in a few seconds.")
        self.tick()

    def tick(self):
        net = state.network()
        if not net:
            self.window.show_welcome()
            return
        stamp = state.stamps()
        if stamp != self.stamp:
            self.stamp = stamp
            self.plan, self.admin = net["plan"], state.is_admin(net)
            self.title.setText(html(self.plan["network"]["name"]))
            self.code.setText(f"Network code: <b style='font-family:monospace;font-size:13pt'>"
                              f"{protocol.format_code(net['code'])}</b>" if self.admin else "")
            self.build_menu()
            self.editor.load(self.plan, self.info, self.me, self.admin)
            sel = self.editor.selected()
            self.side.show_pick(*(sel or ("", "")))
            self.use.signature = None
        waiting = sum(1 for st in state.my_states().values() if st == "waiting")
        self.tabs.setTabText(2, f"This computer ({waiting} waiting)" if waiting else "This computer")
        self.here.refresh()
        self.use.refresh()
        self.slow += 1
        if self.slow % 4 == 0:
            self.ask()
        if self.slow % 10 == 1:
            self.use.fetch_minecraft()

    def ask(self):
        if self.asking:
            return
        self.asking = True

        def done(info, error):
            self.asking = False
            if info is not None:
                self.info = info
                self.editor.load(self.plan, self.info, self.me, self.admin)
                self.use.refresh()
        background(gather_info, done)

    def build_menu(self):
        self.menu.clear()
        if self.admin:
            self.menu.addAction("New network code", self.new_code)
            self.menu.addAction("Rename the network…", self.rename)
            self.menu.addSeparator()
            self.menu.addAction("Delete the network", self.leave)
        else:
            self.menu.addAction("Leave the network", self.leave)
        if system.firewall_blocks():
            self.menu.addAction("Let Server Link through the firewall", system.open_firewall)
        self.menu.addAction(f"About (version {paths.version()})", lambda: QMessageBox.about(
            self, APP_NAME, "Server Link connects your machines on the local network."))

    def new_code(self):
        if QMessageBox.question(self, APP_NAME, "Make a new code? The old one stops working (machines already "
                                "in the network stay in).") == QMessageBox.StandardButton.Yes:
            self.change(admin.new_code)

    def rename(self):
        name, ok = QInputDialog.getText(self, APP_NAME, "The network's name:", text=self.plan["network"]["name"])
        if ok:
            self.change(admin.rename_network, name)

    def leave(self):
        if self.admin:
            q = "Delete the network? Every machine leaves it, and all wires are gone."
        else:
            q = "Leave the network? To come back you need its code again."
        if QMessageBox.question(self, APP_NAME, q) != QMessageBox.StandardButton.Yes:
            return
        if self.admin:
            self.change(admin.delete_network)
            return

        def work():
            net = state.network()
            try:
                peers.call(net["plan"]["admin"], "POST", "/net/leave", timeout=6)
            except peers.PeerError:
                pass
            state.leave()
        background(work, lambda *_: self.window.show_welcome())


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon.fromTheme("network-server"))
        self.resize(1180, 760)
        self.stack = QStackedWidget()
        QVBoxLayout(self).addWidget(self.stack)
        self.found = {}
        self.page = None
        self.browser = discovery.Browser(self.got_found)
        try:
            self.browser.start()
        except Exception:  # noqa: BLE001 - the service's list still works
            pass
        system.start()
        if state.network():
            self.show_network()
        else:
            self.show_welcome()
        QTimer(self, interval=3000, timeout=self.welcome_refresh).start()

    def got_found(self, found):
        self.found = found
        peers.remember_found(found)

    def welcome_refresh(self):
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
        self.set_page(NetworkPage(self))

    def closeEvent(self, event):
        self.browser.stop()
        super().closeEvent(event)


def main(argv=None):
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("server-link")
    app.setStyleSheet(STYLE)
    w = Window()
    w.show()
    return app.exec()
