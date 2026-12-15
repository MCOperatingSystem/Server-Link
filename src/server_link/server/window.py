# SPDX-License-Identifier: GPL-3.0-or-later
"""Server Link Server's window: switch sharing on, pair devices, choose what to share."""

import os
import sys
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                             QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .. import paths, protocol, store
from ..qt import STYLE, background
from . import ai, config, minecraft, system

APP_NAME = "Server Link Server"


def label(text, name=None, wrap=True):
    lab = QLabel(text)
    lab.setWordWrap(wrap)
    if name:
        lab.setObjectName(name)
    return lab


def card(*widgets):
    frame = QFrame()
    frame.setObjectName("card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(14, 12, 14, 12)
    for w in widgets:
        (lay.addLayout if not isinstance(w, QWidget) else lay.addWidget)(w)
    return frame, lay


class PairDialog(QDialog):
    """Shows the one-time code until a device uses it (or it runs out)."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Pair a device")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.addWidget(label("On the other computer, open <b>Server Link</b>, press <b>Connect</b> "
                            f"next to <b>{config.load()['name']}</b> and type this code:"))
        self.code = label("", "code", wrap=False)
        self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.code)
        self.note = label("", "muted")
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.note)
        row = QHBoxLayout()
        self.again = QPushButton("New code")
        self.again.clicked.connect(self.new_code)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        row.addWidget(self.again)
        row.addStretch()
        row.addWidget(close)
        lay.addLayout(row)
        self.timer = QTimer(self, interval=1000, timeout=self.tick)
        self.new_code()
        self.timer.start()

    def new_code(self):
        self.started = config.start_pairing()
        self.code.setText(protocol.format_code(self.started))
        self.code.setEnabled(True)
        self.tick()

    def tick(self):
        p = config.pairing_record()
        if p.get("paired"):
            self.timer.stop()
            self.code.setText("✓")
            self.note.setText(f"<b>{p['paired']}</b> is paired. It can use this server now.")
            QTimer.singleShot(2500, self.accept)
            return
        left = int(p.get("expires", 0) - time.time())
        if p.get("tries", 0) >= protocol.CODE_TRIES:
            self.code.setEnabled(False)
            self.note.setText("The code was typed wrong too often, so it stopped working. Press New code.")
        elif left <= 0 or not p.get("code"):
            self.code.setEnabled(False)
            self.note.setText("This code ran out. Press New code.")
        else:
            self.note.setText(f"Works once, for the next {left // 60}:{left % 60:02d} minutes.")

    def reject(self):
        if not config.pairing_record().get("paired"):
            config.stop_pairing()
        super().reject()


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon.fromTheme("network-server"))
        self.resize(620, 760)
        self.s = config.load()
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setSpacing(12)
        lay.addWidget(label("Home server", "title"))
        lay.addWidget(label("Let your other computers on this network use this one: its AI "
                            "models, its Minecraft servers and its shared folders.", "muted"))

        # --- on / off
        self.share = QCheckBox("Share this computer with my other computers")
        self.share.setStyleSheet("font-size: 12pt; font-weight: 600;")
        self.share.toggled.connect(self.toggle_share)
        self.share_note = label("", "muted")
        self.firewall = QPushButton(QIcon.fromTheme("security-medium"), "The firewall blocks Server Link: let it through")
        self.firewall.clicked.connect(self.fix_firewall)
        self.firewall.hide()
        frame, _ = card(self.share, self.share_note, self.firewall)
        lay.addWidget(frame)

        # --- name + pairing
        self.name = QLineEdit(self.s["name"])
        self.name.setMaxLength(60)
        self.name.editingFinished.connect(self.rename)
        pair = QPushButton(QIcon.fromTheme("list-add"), "Pair a device")
        pair.setObjectName("big")
        pair.clicked.connect(self.pair)
        self.devices = QListWidget()
        self.devices.setMaximumHeight(150)
        remove = QPushButton(QIcon.fromTheme("list-remove"), "Remove")
        remove.clicked.connect(self.remove_device)
        row = QHBoxLayout()
        row.addWidget(pair)
        row.addStretch()
        row.addWidget(remove)
        frame, _ = card(label("<b>Name on the network</b>"), self.name,
                        label("<b>Paired computers</b> (only these can use this server)"),
                        self.devices, row)
        lay.addWidget(frame)

        # --- what to share
        self.ai = QCheckBox("AI models (Local AI)")
        self.ai_note = label("", "muted")
        self.mc = QCheckBox("Minecraft servers (MC OS Server)")
        self.mc_note = label("", "muted")
        self.files = QCheckBox("Files (a network drive)")
        self.folders = QListWidget()
        self.folders.setMaximumHeight(120)
        add = QPushButton(QIcon.fromTheme("folder-new"), "Share a folder…")
        add.clicked.connect(self.add_folder)
        unshare = QPushButton(QIcon.fromTheme("list-remove"), "Stop sharing it")
        unshare.clicked.connect(self.remove_folder)
        frow = QHBoxLayout()
        frow.addWidget(add)
        frow.addWidget(unshare)
        frow.addStretch()
        for box, key in ((self.ai, "ai"), (self.mc, "minecraft"), (self.files, "files")):
            box.setChecked(bool(self.s.get(key)))
            box.toggled.connect(lambda on, k=key: self.set_option(k, on))
        frame, _ = card(label("<b>What to share</b>"), self.ai, self.ai_note, self.mc, self.mc_note,
                        self.files, self.folders, frow)
        lay.addWidget(frame)

        self.keep = QCheckBox("Keep sharing after a restart, before anyone logs in")
        self.keep.setToolTip("Also keeps the Minecraft servers running when you log out.")
        self.keep.toggled.connect(lambda on: system.set_linger(on))
        lay.addWidget(self.keep)
        lay.addStretch()
        lay.addWidget(label(f"Version {paths.version()}", "muted"))

        self.stamp = None
        self.timer = QTimer(self, interval=3000, timeout=self.refresh)
        self.timer.start()
        self.refresh(first=True)

    # ------------------------------------------------------------------ state
    def refresh(self, first=False):
        def work():
            return {"sharing": system.sharing(), "linger": system.linger(),
                    "firewall": system.firewall_blocks() if first or self.firewall.isVisible() else False,
                    "ai": ai.status() if self.s.get("ai") else None, "ai_installed": ai.installed(),
                    "mc": minecraft.installed(),
                    "status": store.load(config.status_path(), {})}
        background(work, self.show_state)
        stamp = (store.mtime(config.devices_path()), store.mtime(config.settings_path()))
        if stamp != self.stamp:
            self.stamp = stamp
            self.s = config.load()
            self.fill_lists()

    def show_state(self, st, error):
        if error or not st:
            return
        self.share.blockSignals(True)
        self.share.setChecked(st["sharing"])
        self.share.blockSignals(False)
        self.keep.blockSignals(True)
        self.keep.setChecked(st["linger"])
        self.keep.blockSignals(False)
        if st["sharing"]:
            port = (st["status"] or {}).get("port") or protocol.PORT
            self.share_note.setText(f"Sharing as <b>{self.s['name']}</b>. Your other computers find it "
                                    f"in Server Link (port {port}).")
        else:
            self.share_note.setText("Not sharing. Nothing on the network can use this computer.")
        self.firewall.setVisible(bool(st["firewall"]))
        if not st["ai_installed"]:
            self.ai_note.setText("Install <b>Local AI</b> from the MCOS Store on this computer to share AI models.")
        elif st["ai"]:
            self.ai_note.setText(st["ai"].get("message") or "Shared. Paired computers run their Local AI models here.")
        else:
            self.ai_note.setText("Not shared.")
        self.mc_note.setText("Paired computers can see, start and stop your servers and get their address."
                             if st["mc"] else
                             "Install <b>MC OS Server</b> from the MCOS Store on this computer to share Minecraft servers.")

    def fill_lists(self):
        self.devices.clear()
        devs = config.devices()
        if not devs:
            item = QListWidgetItem("None yet. Press Pair a device.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.devices.addItem(item)
        for did, d in sorted(devs.items(), key=lambda kv: kv[1].get("paired", 0)):
            seen = time.strftime("%d %b %H:%M", time.localtime(d.get("seen") or d.get("paired") or 0))
            item = QListWidgetItem(QIcon.fromTheme("computer"), f"{d.get('name')}   ·   last used {seen}")
            item.setData(Qt.ItemDataRole.UserRole, did)
            self.devices.addItem(item)
        self.folders.clear()
        for f in self.s.get("folders") or []:
            item = QListWidgetItem(QIcon.fromTheme("folder"), f"{f.get('name')}   ({f.get('path')})")
            item.setData(Qt.ItemDataRole.UserRole, f.get("path"))
            self.folders.addItem(item)

    # ------------------------------------------------------------------ actions
    def toggle_share(self, on):
        self.share.setEnabled(False)

        def work():
            system.set_sharing(on)

        def done(_, error):
            self.share.setEnabled(True)
            if error:
                QMessageBox.warning(self, APP_NAME, str(error))
            self.refresh(first=True)
        background(work, done)

    def fix_firewall(self):
        def done(ok, error):
            if not ok:
                QMessageBox.warning(self, APP_NAME, "The firewall wasn't changed (the password wasn't entered?).")
            self.refresh(first=True)
        background(system.open_firewall, done)

    def rename(self):
        name = self.name.text().strip()
        if not name:
            self.name.setText(self.s["name"])
            return
        if name != self.s["name"]:
            self.s = config.load()
            self.s["name"] = name
            config.save(self.s)

    def set_option(self, key, on):
        self.s = config.load()
        self.s[key] = on
        config.save(self.s)
        self.refresh()

    def pair(self):
        if not system.sharing():
            try:
                system.set_sharing(True)
            except RuntimeError as e:
                QMessageBox.warning(self, APP_NAME, str(e))
                return
        PairDialog(self).exec()
        self.refresh()

    def remove_device(self):
        item = self.devices.currentItem()
        did = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not did:
            QMessageBox.information(self, APP_NAME, "Click a computer in the list first.")
            return
        if QMessageBox.question(self, APP_NAME, f"Remove {config.devices().get(did, {}).get('name')}? "
                                "It can't use this server until it's paired again.") \
                == QMessageBox.StandardButton.Yes:
            config.remove_device(did)
            self.refresh()

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Share a folder", os.path.expanduser("~"))
        if not path:
            return
        self.s = config.load()
        if any(os.path.realpath(f.get("path", "")) == os.path.realpath(path) for f in self.s["folders"]):
            return
        self.s["folders"].append({"name": config.unique_folder_name(self.s, path), "path": path})
        config.save(self.s)
        self.refresh()

    def remove_folder(self):
        item = self.folders.currentItem()
        if not item:
            QMessageBox.information(self, APP_NAME, "Click a folder in the list first. (Its files stay where they are.)")
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        self.s = config.load()
        self.s["folders"] = [f for f in self.s["folders"] if f.get("path") != path]
        config.save(self.s)
        self.refresh()


def main(argv=None):
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("server-link-server")
    app.setStyleSheet(STYLE)
    w = Window()
    w.show()
    return app.exec()
