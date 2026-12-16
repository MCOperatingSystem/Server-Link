# SPDX-License-Identifier: GPL-3.0-or-later
"""The "Virtual machines" tab: VMs from any ISO. Each one is its own machine in the
network, with its own channels and its own inside setup (its screen, sound, microphone
and mouse & keyboard are nodes there). Its window is like sitting at it."""

import os
import subprocess
import time

from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
                             QInputDialog, QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from .. import osdep
from ..node import state
from ..qt import background
from ..vm import machines

APP_NAME = "Server Link"


def _start(args, env=None):
    subprocess.Popen(osdep.command(*args), env=env or dict(os.environ),
                     start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class NewVm(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("New virtual machine")
        form = QFormLayout(self)
        self.name = QLineEdit("Test machine")
        form.addRow("Name", self.name)
        row = QHBoxLayout()
        self.iso = QLineEdit()
        self.iso.setPlaceholderText("The .iso to start it from")
        pick = QPushButton("Choose…")
        pick.clicked.connect(self.pick)
        row.addWidget(self.iso, 1)
        row.addWidget(pick)
        form.addRow("ISO", row)
        self.disk = QSpinBox(minimum=4, maximum=4000, value=40, suffix=" GB")
        total = osdep.total_ram_gb()
        most = max(0.5, round(total - 1.5, 1)) if total else 512  # (the computer itself keeps some)
        self.ram = QDoubleSpinBox(minimum=0.5, maximum=most, value=min(4, max(0.5, round(total / 2, 1)) if total else 4),
                                  singleStep=1, decimals=1, suffix=" GB")
        if total:
            self.ram.setToolTip(f"This computer has {total:.0f} GB; it keeps some for itself.")
        self.cpus = QSpinBox(minimum=1, maximum=max(1, os.cpu_count() or 1), value=min(2, os.cpu_count() or 1))
        form.addRow("Hard disk", self.disk)
        form.addRow("Memory", self.ram)
        form.addRow("Processors", self.cpus)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Make it")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def pick(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose an ISO", os.path.expanduser("~/Downloads"),
                                              "Disc images (*.iso *.img);;All files (*)")
        if path:
            self.iso.setText(path)
            if self.name.text() == "Test machine":
                self.name.setText(os.path.splitext(os.path.basename(path))[0][:40])


class VmsPage(QWidget):
    def __init__(self, page):
        super().__init__()
        from .app import card, clear, html, label, red, scroll_page
        self.card, self.clear, self.html, self.label, self.red = card, clear, html, label, red
        self.page = page
        self.key = None
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(label("Virtual machines from any ISO. Each one is its own machine in the network, with its "
                            "own channels and inside setup.", "muted"), 1)
        extra = QPushButton("Another machine on this computer (no VM)…")
        extra.setToolTip("Shows up in the network as its own machine, with its own channels and inside setup, "
                         "without a virtual machine. Good for AI contacts and services on a server.")
        extra.clicked.connect(self.make_extra)
        top.addWidget(extra)
        self.new = QPushButton("New virtual machine…")
        self.new.clicked.connect(self.make)
        top.addWidget(self.new)
        lay.addLayout(top)
        self.note = label("")
        lay.addWidget(self.note)
        outer, self.list = scroll_page()
        lay.addWidget(outer, 1)

    def refresh(self):
        problem = machines.can_run()
        self.new.setEnabled(not problem)
        note = self.red(problem) if problem else (
            "" if machines.kvm() else "This computer can't speed VMs up (no KVM), so they run slowly.")
        if self.note.text() != note:
            self.note.setText(note)
        vms = {vid: machines.describe(vid) for vid in machines.all_vms()}
        key = repr(sorted((v, sorted((k, str(x)) for k, x in d.items())) for v, d in vms.items()))
        if key == self.key:
            return
        self.key = key
        self.clear(self.list)
        if not vms:
            self.list.addWidget(self.label("No virtual machines yet.", "muted"))
        for vid, d in vms.items():
            self.list.addWidget(self.vm_card(vid, d))
        self.list.addStretch(1)

    def vm_card(self, vid, d):
        if d.get("kind") == "extra":
            return self.extra_card(vid, d)
        frame, lay = self.card(self.html(d["name"]))
        on = d.get("on")
        bits = [f"{d.get('ram_gb')} GB memory, {d.get('cpus')} processors, {d.get('disk_gb')} GB disk",
                "ISO: " + self.html(os.path.basename(d.get("iso") or "") or "none")]
        stuck = False
        if d["running"]:
            bits.insert(0, "<b style='color:#5cb85c'>On</b>")
        elif on:
            stuck = time.time() - float(d.get("on_since") or 0) > 20
            bits.insert(0, "Starting…")
        else:
            bits.insert(0, "Off")
        bits.append("In the network as its own machine" if d.get("network") else "Not in the network yet")
        lay.addWidget(self.label(" · ".join(bits)))
        last = d.get("last") or {}
        if d["running"]:
            lay.addWidget(self.label("Its screen is in its window. It shows up in the network while it's on." +
                                     ("" if d.get("iso") else " It has no ISO, so it has nothing to start from: "
                                      "switch it off and pick one with Change ISO…"), "muted"))
        elif stuck:
            lay.addWidget(self.label(self.red("It hasn't started. Server Link's background service starts it, "
                                              "and it doesn't seem to be doing that.")))
        elif on:
            lay.addWidget(self.label("Server Link's background service is starting it.", "muted"))
        elif last.get("problem"):
            lay.addWidget(self.label(self.red("It stopped: " + last["problem"])))
        row = QHBoxLayout()

        def button(text, fn, enabled=True):
            b = QPushButton(text)
            b.clicked.connect(fn)
            b.setEnabled(enabled)
            row.addWidget(b)
        button("Switch off" if on else "Switch on", lambda: self.switch(vid, not on))
        button("Open its window", lambda: _start(["--vm-window", vid]), bool(on))
        button("Its Server Link", lambda: _start([], machines.env_for(vid)), bool(d["running"] and d.get("network")))
        if not d.get("network"):
            button("Put it in the network", lambda: self.join(vid), bool(state.network()))
        button("Change ISO…", lambda: self.change_iso(vid), not on)
        if stuck:
            button("Restart the background service", self.restart_service)
        row.addStretch(1)
        button("Delete", lambda: self.delete(vid, d["name"]))
        lay.addLayout(row)
        return frame

    def extra_card(self, vid, d):
        frame, lay = self.card(self.html(d["name"]))
        bits = ["Another machine on this computer (no VM)", "counts as a server: the admin decides its setup",
                "in the network" if d.get("network") else "not in the network yet"]
        if not d["running"]:
            bits.insert(0, "starting…")
        lay.addWidget(self.label(" · ".join(bits), "muted"))
        row = QHBoxLayout()
        b = QPushButton("Its Server Link")
        b.clicked.connect(lambda: _start([], machines.env_for(vid)))
        b.setEnabled(bool(d["running"] and d.get("network")))
        row.addWidget(b)
        if not d.get("network"):
            j = QPushButton("Put it in the network")
            j.clicked.connect(lambda: self.join(vid))
            j.setEnabled(bool(state.network()))
            row.addWidget(j)
        row.addStretch(1)
        x = QPushButton("Delete")
        x.clicked.connect(lambda: self.delete(vid, d["name"]))
        row.addWidget(x)
        lay.addLayout(row)
        return frame

    def make_extra(self):
        name, ok = QInputDialog.getText(self, APP_NAME, "Its name in the network (like AI terminator):")
        if not ok or not name.strip():
            return
        vid = machines.create_extra(name)
        self.key = None
        self.refresh()
        if state.network() and state.is_admin():
            def go():
                for _ in range(40):  # (its service starts first)
                    if machines.running(vid):
                        break
                    time.sleep(0.5)
                return machines.join(vid)
            self.say("Putting it in the network…")
            background(go, lambda _, e: (self.say(self.red(str(e)) if e else
                                                  f"{self.html(name)} is in the network as its own machine."),
                                         setattr(self, "key", None), self.refresh()))

    def restart_service(self):
        from . import system
        self.say("Restarting Server Link's background service…")
        background(system.restart, lambda *_: self.say("Restarted. The VM should start in a few seconds."))

    def say(self, text):
        self.page.status.setText(text)

    def switch(self, vid, on):
        machines.set_on(vid, on)
        self.say("Switching it on: its screen shows in its window." if on else "Switching it off.")
        self.key = None
        self.refresh()

    def make(self):
        d = NewVm(self)
        if not d.exec():
            return
        args = (d.name.text(), d.iso.text().strip(), d.disk.value(), d.ram.value(), d.cpus.value())

        def done(vid, error):
            if error:
                self.say(self.red(str(error)))
                return
            self.say("Made it. Switch it on, then put it in the network to give it channels.")
            self.key = None
            self.refresh()
        background(lambda: machines.create(*args), done)

    def join(self, vid):
        code = None
        if not state.is_admin():
            code, ok = QInputDialog.getText(self, APP_NAME, "The network's code (the admin has it):")
            if not ok or not code.strip():
                return
        self.say("Putting it in the network…")

        def done(out, error):
            self.say(self.red(str(error)) if error else "It's in the network as its own machine.")
            self.key = None
            self.refresh()
        background(lambda: machines.join(vid, code), done)

    def change_iso(self, vid):
        path, _ = QFileDialog.getOpenFileName(self, "Choose an ISO", os.path.expanduser("~/Downloads"),
                                              "Disc images (*.iso *.img);;All files (*)")
        if path:
            cfg = machines.config(vid)
            cfg["iso"] = path
            machines.save_config(vid, cfg)
            self.key = None
            self.refresh()

    def delete(self, vid, name):
        if QMessageBox.question(self, APP_NAME, f"Delete {name}? Its hard disk is deleted too and can't come back.",
                                ) != QMessageBox.StandardButton.Yes:
            return
        self.say("Deleting it…")

        def done(_, error):
            self.say(self.red(str(error)) if error else "Deleted.")
            self.key = None
            self.refresh()
        background(lambda: machines.delete(vid), done)
