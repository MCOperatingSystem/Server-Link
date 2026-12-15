# SPDX-License-Identifier: GPL-3.0-or-later
"""Server Link's window: find the home servers on the network, pair with them and use
what they share (AI for Local AI, Minecraft servers, shared folders)."""

import os
import shutil
import subprocess
import sys
import time

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QInputDialog,
                             QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea,
                             QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from .. import discovery, paths, protocol
from ..qt import STYLE, background
from . import places, servers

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
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Signals(QObject):
    found = pyqtSignal(object)


class PairDialog(QDialog):
    def __init__(self, parent, name, host, port):
        super().__init__(parent)
        self.host, self.port, self.sid = host, port, None
        self.setWindowTitle(f"Connect to {name}")
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        lay.addWidget(label(f"On <b>{html(name)}</b>, open <b>Server Link Server</b> and press "
                            "<b>Pair a device</b>. Type the code it shows here:"))
        self.code = QLineEdit()
        self.code.setPlaceholderText("XXXXX-XXXXX")
        self.code.setStyleSheet("font-size: 18pt; font-family: monospace;")
        self.code.returnPressed.connect(self.go)
        lay.addWidget(self.code)
        self.note = label("", "muted")
        lay.addWidget(self.note)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Connect")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.go)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)

    def go(self):
        code = self.code.text()
        self.ok.setEnabled(False)
        self.note.setText("Connecting…")

        def done(sid, error):
            self.ok.setEnabled(True)
            if error:
                self.note.setText(f"<span style='color:#c0392b'>{html(str(error))}</span>")
                return
            self.sid = sid
            self.accept()
        background(lambda: servers.pair(self.host, self.port, code), done)


class ServerCard(QFrame):
    def __init__(self, window, sid, name, paired, online):
        super().__init__()
        self.setObjectName("card")
        lay = QHBoxLayout(self)
        icon = QLabel()
        icon.setPixmap(QIcon.fromTheme("network-server").pixmap(40, 40))
        lay.addWidget(icon)
        text = QVBoxLayout()
        text.addWidget(label(f"<b style='font-size:13pt'>{html(name)}</b>"))
        if not paired:
            state = "Found on your network"
        elif online:
            state = "Paired · on your network"
        else:
            state = "Paired · not seen on the network right now (switched off?)"
        text.addWidget(label(state, "muted"))
        lay.addLayout(text, 1)
        button = QPushButton("Open" if paired else "Connect")
        button.setObjectName("big")
        button.clicked.connect(lambda: window.open_server(sid) if paired else window.connect_server(sid))
        lay.addWidget(button)


class ServerPage(QWidget):
    """One paired server: AI, Minecraft, files."""

    def __init__(self, window, sid):
        super().__init__()
        self.window, self.sid = window, sid
        self.record = servers.load()["servers"][sid]
        self.link = servers.Link(sid, self.record)
        self.info = None
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        back = QPushButton(QIcon.fromTheme("go-previous"), "All servers")
        back.clicked.connect(window.show_list)
        top.addWidget(back)
        top.addStretch()
        lay.addLayout(top)
        lay.addWidget(label(html(self.record["name"]), "title"))
        self.status = label("Connecting…", "muted")
        lay.addWidget(self.status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        lay.addWidget(scroll, 1)
        body = QWidget()
        scroll.setWidget(body)
        self.body = QVBoxLayout(body)
        self.body.setSpacing(12)

        # AI
        self.ai_frame, ai = self.section("AI models")
        self.ai_note = label("", "muted")
        self.ai_use = QCheckBox("Run Local AI on this server")
        self.ai_use.toggled.connect(self.use_ai)
        self.ai_hint = label("", "muted")
        ai.addWidget(self.ai_note)
        ai.addWidget(self.ai_use)
        ai.addWidget(self.ai_hint)

        # Minecraft
        self.mc_frame, self.mc = self.section("Minecraft servers")
        self.mc_rows = QVBoxLayout()
        self.mc.addLayout(self.mc_rows)

        # Files
        self.files_frame, files = self.section("Shared folders")
        self.files_note = label("", "muted")
        open_files = QPushButton(QIcon.fromTheme("folder-remote"), "Open the shared folders")
        open_files.setObjectName("big")
        open_files.clicked.connect(self.open_files)
        files.addWidget(self.files_note)
        files.addWidget(open_files, 0, Qt.AlignmentFlag.AlignLeft)

        for f in (self.ai_frame, self.mc_frame, self.files_frame):
            f.hide()
        self.body.addStretch()
        forget = QPushButton(QIcon.fromTheme("edit-delete"), "Forget this server")
        forget.clicked.connect(self.forget)
        self.body.addWidget(forget, 0, Qt.AlignmentFlag.AlignLeft)

        self.timer = QTimer(self, interval=5000, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    def section(self, title):
        frame = QFrame()
        frame.setObjectName("card")
        lay = QVBoxLayout(frame)
        lay.addWidget(label(f"<b style='font-size:12pt'>{title}</b>"))
        self.body.addWidget(frame)
        return frame, lay

    def refresh(self):
        def work():
            info = self.link.call("GET", "/api/info")
            mc = self.link.call("GET", "/api/minecraft") if "minecraft" in info["services"] else None
            return info, mc
        background(work, self.show)

    def show(self, result, error):
        if error:
            self.status.setText(f"<span style='color:#c0392b'>{html(str(error))}</span>")
            return
        info, mc = result
        self.info = info
        host = (self.link.good or (self.record.get("host"), 0))[0]
        self.status.setText(f"Connected · {html(host)}")
        if info.get("name") and info["name"] != self.record["name"]:
            data = servers.load()
            if self.sid in data["servers"]:
                data["servers"][self.sid]["name"] = info["name"]
                servers.save(data)
        sv = info.get("services") or {}
        self.ai_frame.setVisible("ai" in sv)
        self.mc_frame.setVisible("minecraft" in sv)
        self.files_frame.setVisible("files" in sv)
        if "ai" in sv:
            a = sv["ai"]
            self.ai_note.setText(html(self.specs_text(a.get("specs")) if a.get("installed") else a.get("message", "")))
            chosen = servers.load().get("ai_server") == self.sid
            self.ai_use.blockSignals(True)
            self.ai_use.setChecked(chosen)
            self.ai_use.blockSignals(False)
            self.ai_use.setEnabled(bool(a.get("installed")))
            if chosen and not shutil.which("mcos-local-ai"):
                self.ai_hint.setText("Install <b>Local AI</b> from the MCOS Store on this computer to chat with it.")
            elif chosen:
                self.ai_hint.setText("Local AI on this computer now runs its models on "
                                     f"{html(info['name'])}. Its model choice fits that computer.")
            else:
                self.ai_hint.setText("Local AI then uses this server's graphics card and memory instead of this computer's.")
            if chosen:  # keep the server's hardware fresh for Local AI's model choice
                servers.set_local_ai(self.sid, info["name"], a.get("specs"))
        if "files" in sv:
            names = ", ".join(sv["files"].get("folders") or []) or "none yet"
            self.files_note.setText(f"Shared: {html(names)}. They're also in your file manager's sidebar "
                                    f"as <b>{html(info['name'])}</b>.")
        if mc is not None:
            self.fill_minecraft(mc, host)

    @staticmethod
    def specs_text(specs):
        if not specs:
            return "The server shares its AI."
        gpus = [g for g in specs.get("gpus") or [] if g.get("dedicated")]
        parts = []
        if gpus:
            g = max(gpus, key=lambda g: g.get("vram", 0))
            parts.append(f"{g.get('name')} with {g.get('vram', 0) / GB:.0f} GB of graphics memory")
        parts.append(f"{specs.get('ram_total', 0) / GB:.0f} GB of memory")
        return "The server has " + " and ".join(parts) + "."

    def fill_minecraft(self, mc, host):
        while self.mc_rows.count():
            item = self.mc_rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if mc.get("message"):
            self.mc_rows.addWidget(label(html(mc["message"]), "muted"))
        for s in mc.get("servers") or []:
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 4, 0, 4)
            state = {"running": "On", "starting": "Starting…", "stopping": "Stopping…",
                     "stopped": "Off", "crashed": "Crashed (start it again)"}.get(s["state"], s["state"])
            if s["state"] == "running" and s.get("players") is not None:
                state += f" · {s['players']}/{s.get('max_players') or '?'} playing"
            address = f"{host}:{s['port']}" if s["port"] != 25565 else host
            lay.addWidget(label(f"<b>{html(s['name'])}</b> <span style='color:gray'>{html(s['kind'].title())} "
                                f"{html(s['version'])}</span><br>{state}"), 1)
            copy = QToolButton()
            copy.setText(f"Copy address ({address})")
            copy.setIcon(QIcon.fromTheme("edit-copy"))
            copy.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            copy.setToolTip("Paste it in Minecraft: Multiplayer → Add Server")
            copy.clicked.connect(lambda _=False, a=address: self.copy(a))
            lay.addWidget(copy)
            on = s["state"] in ("running", "starting")
            button = QPushButton("Stop" if on else "Start")
            button.setEnabled(s["state"] != "stopping")
            button.clicked.connect(lambda _=False, sid=s["id"], on=on, b=button: self.switch(sid, on, b))
            lay.addWidget(button)
            self.mc_rows.addWidget(row)

    def copy(self, address):
        QGuiApplication.clipboard().setText(address)
        self.status.setText(f"Copied {html(address)}. In Minecraft: Multiplayer → Add Server → paste it.")

    def switch(self, mc_id, on, button):
        button.setEnabled(False)
        button.setText("Stopping…" if on else "Starting…")

        def done(_, error):
            if error:
                QMessageBox.warning(self, APP_NAME, str(error))
            self.refresh()
        background(lambda: self.link.call("POST", f"/api/minecraft/{mc_id}/{'stop' if on else 'start'}"), done)

    def use_ai(self, on):
        specs = ((self.info or {}).get("services", {}).get("ai") or {}).get("specs")
        servers.set_ai_server(self.sid if on else None, specs)
        self.window.ensure_agent()
        self.refresh()

    def open_files(self):
        self.window.ensure_agent()
        port = self.record.get("files_port")
        if not port or not places.open_files(port):
            QMessageBox.information(self, APP_NAME, "No file manager was found. Open this address in one: "
                                    + places.url(port))

    def forget(self):
        if QMessageBox.question(self, APP_NAME, f"Forget {self.record['name']}? To use it again, "
                                "pair it again with a new code.") != QMessageBox.StandardButton.Yes:
            return
        self.timer.stop()
        places.remove(self.sid, self.record.get("files_port"))
        background(lambda: servers.forget(self.sid), lambda *_: self.window.show_list())


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon.fromTheme("network-server"))
        self.resize(680, 720)
        self.found = {}
        self.sig = Signals()
        self.sig.found.connect(self.got_found)
        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.addWidget(self.stack)

        page = QWidget()
        lay = QVBoxLayout(page)
        top = QHBoxLayout()
        top.addWidget(label("Your home servers", "title"), 1)
        menu_button = QToolButton()
        menu_button.setIcon(QIcon.fromTheme("application-menu", QIcon.fromTheme("open-menu")))
        menu_button.setText("☰")
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(menu_button)
        menu.addAction("Add a server by its address…", self.add_by_address)
        menu.addAction(f"About (version {paths.version()})", lambda: QMessageBox.about(
            self, APP_NAME, "Server Link lets this computer use a home server on the same network."))
        menu_button.setMenu(menu)
        top.addWidget(menu_button)
        lay.addLayout(top)
        lay.addWidget(label("Use another computer on your network for AI models, Minecraft servers "
                            "and files.", "muted"))
        self.cards = QVBoxLayout()
        self.cards.setSpacing(10)
        lay.addLayout(self.cards)
        self.empty = label("", "muted")
        lay.addWidget(self.empty)
        lay.addStretch()
        self.stack.addWidget(page)
        self.list_page = page
        self.server_page = None

        self.browser = discovery.Browser(self.sig.found.emit)
        try:
            if not self.browser.start():
                self.empty.setText("Looking for servers on the network isn't possible here "
                                   "(python zeroconf is missing). Use ☰ → Add a server by its address.")
        except Exception as e:  # noqa: BLE001
            self.empty.setText(f"Can't look for servers on the network ({html(str(e))}). "
                               "Use ☰ → Add a server by its address.")
        self.started = time.time()
        self.ensure_agent()
        self.fill()
        QTimer(self, interval=3000, timeout=self.fill).start()

    def ensure_agent(self):
        """The background part (forwarders) runs at login; start it now if it isn't yet."""
        if shutil.which("systemctl"):
            subprocess.Popen(["systemctl", "--user", "start", "server-link-agent.service"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def got_found(self, found):
        self.found = found
        servers.remember_found(found)
        self.fill()

    def fill(self):
        if self.stack.currentWidget() is not self.list_page:
            return
        while self.cards.count():
            item = self.cards.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        paired = servers.load()["servers"]
        for sid, rec in sorted(paired.items(), key=lambda kv: kv[1].get("name", "").lower()):
            self.cards.addWidget(ServerCard(self, sid, self.found.get(sid, {}).get("name") or rec["name"],
                                            True, sid in self.found))
        for sid, f in sorted(self.found.items(), key=lambda kv: kv[1].get("name", "").lower()):
            if sid not in paired:
                self.cards.addWidget(ServerCard(self, sid, f["name"], False, True))
        if paired or self.found:
            self.empty.hide()
        else:
            self.empty.show()
            if not self.empty.text() or self.empty.text().startswith("Looking"):
                wait = time.time() - self.started < 8
                self.empty.setText("Looking for home servers on your network…" if wait else
                                   "No home server found yet. On the computer that should be the server, "
                                   "install <b>Server Link Server</b> from the MCOS Store and tick "
                                   "<b>Share this computer</b>. It shows up here by itself.")

    def connect_server(self, sid):
        f = self.found.get(sid)
        if not f:
            return
        host = (f.get("addresses") or [""])[0]
        self.pair_with(f["name"], host, f.get("port") or protocol.PORT)

    def pair_with(self, name, host, port):
        d = PairDialog(self, name, host, port)
        if d.exec() and d.sid:
            rec = servers.load()["servers"][d.sid]
            places.add(d.sid, rec["name"], rec["files_port"])
            self.ensure_agent()
            self.open_server(d.sid)

    def add_by_address(self):
        text, ok = QInputDialog.getText(self, APP_NAME, "The server's address on your network "
                                        "(like 192.168.1.20):")
        if not ok or not text.strip():
            return
        host, _, port = text.strip().partition(":")
        port = int(port) if port.isdigit() else protocol.PORT

        def done(result, error):
            if error:
                QMessageBox.warning(self, APP_NAME, str(error))
                return
            self.pair_with(result[0].get("name") or host, host, port)
        background(lambda: servers.hello(host, port), done)

    def open_server(self, sid):
        if sid not in servers.load()["servers"]:
            return
        if self.server_page:
            self.server_page.timer.stop()
            self.stack.removeWidget(self.server_page)
            self.server_page.deleteLater()
        self.server_page = ServerPage(self, sid)
        self.stack.addWidget(self.server_page)
        self.stack.setCurrentWidget(self.server_page)

    def show_list(self):
        if self.server_page:
            self.server_page.timer.stop()
        self.stack.setCurrentWidget(self.list_page)
        self.fill()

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
