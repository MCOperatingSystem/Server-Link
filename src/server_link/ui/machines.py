# SPDX-License-Identifier: GPL-3.0-or-later
"""Chip in with compute (the question, and its card on the Network tab) and the list of the machines
that run in it, AI agents' and work.py's: open one to watch it live or take over, move files, switch it off."""

import os
import subprocess
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QMenu, QMessageBox, QPushButton,
                             QSlider, QToolButton, QVBoxLayout, QWidget)

from .. import osdep
from ..node import compute
from ..qt import background


class Cores(QWidget):
    """The slider: from 2 cores up to half of this computer's."""

    def __init__(self, value=None, changed=None):
        super().__init__()
        from .app import label
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(compute.LEAST, max(compute.LEAST, compute.most()))
        self.slider.setPageStep(1)
        self.slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.slider.setValue(value or compute.most())
        # (with 4 cores there's nothing to pick: 2 is both the least and half)
        self.slider.setVisible(self.slider.maximum() > self.slider.minimum())
        self.text = label("")
        lay.addWidget(self.slider)
        lay.addWidget(self.text)
        self.slider.valueChanged.connect(self.show_value)
        if changed:
            wait = QTimer(self, interval=400, singleShot=True, timeout=lambda: changed(self.value()))
            self.slider.valueChanged.connect(lambda _: wait.start())
        self.show_value()

    def value(self):
        return self.slider.value()

    def show_value(self, *_):
        n = self.value()
        self.text.setText(f"At most <b>{n} of {compute.total_cores()} cores ({compute.percent(n)}%)</b>")


class AskDialog(QDialog):
    """Asked once at every computer in the network."""

    def __init__(self, parent=None):
        super().__init__(parent)
        from .app import label
        self.setWindowTitle("Chip in with compute?")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.addWidget(label("Chip in with compute?", "title"))
        lay.addWidget(label("Renders, compiling and AI agents in your network can then use a part of this computer, in virtual "
                            "machines that can't touch your files. Your own programs always go first."))
        self.cores = Cores()
        lay.addWidget(self.cores)
        lay.addWidget(label("Memory: at most half. You can change this "
                            "at any time in the Network tab.", "muted"))
        row = QHBoxLayout()
        row.addStretch()
        no, yes = QPushButton("No"), QPushButton("Yes, chip in")
        yes.setObjectName("big")
        yes.setDefault(True)
        no.clicked.connect(lambda: self.answer(0))
        yes.clicked.connect(lambda: self.answer(self.cores.value()))
        row.addWidget(no)
        row.addWidget(yes)
        lay.addLayout(row)

    def answer(self, n):
        compute.decide(n)
        self.accept()


def open_window(m):
    subprocess.Popen(osdep.command("--machine-window", m["place"], m["id"], m.get("name") or "Machine"),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


STATES = {"on": "<span style='color:#3fb950'>●</span> on", "off": "<span style='color:#888'>●</span> off",
          "making": "<span style='color:#d29922'>●</span> starting", "stopping": "<span style='color:#d29922'>●</span>"}


class Machines(QWidget):
    """The machines the network works in, wherever they run."""

    def __init__(self, page):
        super().__init__()
        from .app import label
        self.page, self.key, self.asking, self.last = page, None, False, 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(label("<b style='font-size:12pt'>Machines in the network</b>"), 1)
        self.new_button = QPushButton("New machine")
        self.new_button.setToolTip("Agents make their own. This makes one for yourself to try.")
        menu = QMenu(self.new_button)
        for system, name in (("debian", "Debian"), ("fedora", "Fedora"), ("cachyos", "CachyOS")):
            menu.addAction(name, lambda system=system: self.new(system))
        self.new_button.setMenu(menu)
        top.addWidget(self.new_button)
        lay.addLayout(top)
        self.list = QVBoxLayout()
        self.list.setSpacing(6)
        lay.addLayout(self.list)
        self.hide()

    def refresh(self):
        """Called every second while the Network tab shows."""
        if self.asking or time.monotonic() - self.last < 3 and self.key:
            return
        self.asking, self.last = True, time.monotonic()

        def done(data, _error):
            self.asking = False
            if data is not None:
                self.show_data(data)
        background(lambda: compute.Client().call("GET", "/machines", timeout=30), done)

    def show_data(self, data):
        if repr(data) == self.key:
            return
        self.key = repr(data)
        from .app import clear, label
        clear(self.list)
        self.setVisible(bool(data["places"] or data["machines"]))
        self.new_button.setVisible(bool(data["places"]))
        if not data["machines"]:
            self.list.addWidget(label("None right now. MCOS AI makes them by itself when it needs one.", "muted"))
        for m in data["machines"]:
            self.list.addWidget(self.row(m))

    def row(self, m):
        from .app import html, label
        row = QFrame()
        row.setObjectName("card")
        h = QHBoxLayout(row)
        h.setContentsMargins(12, 8, 12, 8)
        note = html(m.get("note"))
        members = self.page.plan.get("members", {})
        by = (members.get(m.get("owner")) or {}).get("name")
        h.addWidget(label(f"<b>{html(m['name'])}</b><br><span style='color:#888'>{html(m['system_name'])} · on "
                          f"{html(m['place_name'])} · {m['cores']} cores" + (f" · made from {html(by)}" if by else "") +
                          f" · {STATES.get(m['state'], '')}</span>" + (f"<br>{note}" if note else "")), 1)
        on = m["state"] == "on"
        if on and m.get("work"):
            pass  # (it has no desktop to see)
        elif on:
            b = QPushButton("Open")
            b.setObjectName("big")
            b.setToolTip("See what's going on in it, live. Click or type in it to take over.")
            b.clicked.connect(lambda: open_window(m))
            h.addWidget(b)
        elif m["state"] == "off" and not m.get("work"):
            b = QPushButton("Switch on")
            b.clicked.connect(lambda: self.do(m, "on"))
            h.addWidget(b)
        more = QToolButton()
        more.setText("⋯")
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(more)
        if on and not m.get("work"):
            menu.addAction("Put files in…", lambda: self.put(m))
            menu.addAction("Get its work folder", lambda: self.get(m, "~/work"))
            menu.addAction("Get another file or folder…", lambda: self.get(m))
            menu.addSeparator()
        if m["state"] in ("on", "making"):
            menu.addAction("Switch off", lambda: self.do(m, "off"))
        menu.addAction("Delete…", lambda: self.delete(m))
        more.setMenu(menu)
        h.addWidget(more)
        return row

    # ------------------------------------------------------------------ what the buttons do
    def work(self, fn, done="", doing=""):
        self.page.status.setText(doing)

        def after(result, error):
            from .app import red
            self.page.status.setText(red(str(error)) if error else done.format(result))
            self.key = None
            self.refresh()
        background(fn, after)

    def new(self, system):
        self.work(lambda: compute.Client().call("POST", "/machines", {"system": system}, timeout=60),
                  "It's being made. The first one of each system takes about 10 minutes, the next ones less than a minute.")

    def do(self, m, what):
        self.work(lambda: compute.Client().call("POST", f"/on/{m['place']}/compute/{m['id']}/{what}", {}, timeout=60))

    def delete(self, m):
        if QMessageBox.question(self, "Server Link", f"Delete {m['name']} with everything in it?") == \
                QMessageBox.StandardButton.Yes:
            self.do(m, "delete")

    def put(self, m):
        files, _ = QFileDialog.getOpenFileNames(self, f"Files for {m['name']}", os.path.expanduser("~"))
        if files:
            self.work(lambda: compute.Client().put(m["place"], m["id"], files, "~/Desktop"),
                      "They're on its desktop now.", "Copying…")

    def get(self, m, path=None):
        if not path:
            path, ok = QInputDialog.getText(self, "Server Link", f"Which file or folder in {m['name']}?", text="~/Desktop")
            if not ok or not path.strip():
                return
        folder = os.path.join(os.path.expanduser("~"), "Server Link", "From machines")
        self.work(lambda: compute.Client().get(m["place"], m["id"], path, folder), "Copied to {}", "Copying…")
