# SPDX-License-Identifier: GPL-3.0-or-later
"""The NAS and Settings tabs of the network window."""

import os

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                             QSlider, QWidget)

from .. import paths, protocol
from ..node import messenger, nas, share, state
from . import system


def _gb(n):
    gb = n / 1024 ** 3
    return f"{gb:.1f} GB" if gb >= 0.1 or not n else f"{n / 1024 ** 2:.0f} MB"


def _set(box, on):
    if box.isChecked() != bool(on):
        box.blockSignals(True)
        box.setChecked(bool(on))
        box.blockSignals(False)


class NasPage(QWidget):
    """One shared folder, the same on every computer that takes part (RAID 1 style)."""

    def __init__(self, page):
        super().__init__()
        from .app import card, label, scroll_page
        self.page = page
        from PyQt6.QtWidgets import QVBoxLayout
        from .nasfiles import NasFiles
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        # the files first: everyone in the network can look, drop files in and download
        self.files = NasFiles(page)
        main.addWidget(self.files, 3)
        self.more = QPushButton("NAS settings ▸")
        self.more.setFlat(True)
        self.more.clicked.connect(self.toggle_more)
        row = QHBoxLayout()
        row.addWidget(self.more)
        row.addStretch()
        main.addLayout(row)
        outer, lay = scroll_page()
        self.outer = outer
        outer.hide()
        main.addWidget(outer, 2)
        lay.addWidget(label("Every NAS computer keeps a full copy of these files, so if one breaks nothing is lost. "
                            "Files deleted on one go to the <i>.server-link-deleted</i> folder on the others for "
                            "30 days.", "muted"))
        self.net_state = label("")
        lay.addWidget(self.net_state)
        self.net_button = QPushButton("")
        self.net_button.clicked.connect(self.toggle_network)
        row = QHBoxLayout()
        row.addWidget(self.net_button)
        row.addStretch()
        lay.addLayout(row)
        frame, c = card("This computer")
        self.here = QCheckBox("This computer is a NAS: it keeps a copy of all the files")
        self.here.toggled.connect(self.toggle_here)
        c.addWidget(self.here)
        self.where = label("", "muted")
        c.addWidget(self.where)
        row = QHBoxLayout()
        self.change_button = QPushButton("Change folder…")
        self.change_button.clicked.connect(self.change_folder)
        row.addWidget(self.change_button)
        self.open_button = QPushButton("Open the folder")
        self.open_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(nas.folder())))
        row.addWidget(self.open_button)
        row.addStretch()
        c.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Most space the NAS may use on this computer:"))
        self.limit = QDoubleSpinBox()
        self.limit.setRange(0, 1000000)
        self.limit.setDecimals(0)
        self.limit.setSuffix(" GB")
        self.limit.setSpecialValueText("No limit")
        self.limit.setKeyboardTracking(False)
        self.limit.valueChanged.connect(self.set_limit)
        row.addWidget(self.limit)
        row.addStretch()
        c.addLayout(row)
        self.space = label("", "muted")
        c.addWidget(self.space)
        lay.addWidget(frame)
        frame, c = card("Computers in the NAS")
        self.who = label("")
        c.addWidget(self.who)
        lay.addWidget(frame)
        lay.addStretch()

    def refresh(self):
        net = state.network()
        if not net:
            return
        if not self.files.loaded:
            self.files.load()
        plan, is_admin = net["plan"], state.is_admin(net)
        on = nas.on_for_network(plan)
        self.net_state.setText("The NAS is on in this network: every computer can take part." if on else
                               "The NAS is off in this network." + ("" if is_admin else " The network's admin turns it on."))
        self.net_button.setVisible(is_admin)
        self.net_button.setText("Turn the NAS off for everyone" if on else "Turn the NAS on for everyone")
        _set(self.here, nas.here_on())
        self.here.setEnabled(on)
        self.where.setText(f"Folder: {nas.folder()}")
        self.open_button.setEnabled(nas.here_on() and os.path.isdir(nas.folder()))
        if not self.limit.hasFocus() and self.limit.value() != nas.limit_gb():
            self.limit.blockSignals(True)
            self.limit.setValue(nas.limit_gb())
            self.limit.blockSignals(False)
        u = nas.usage()
        used = u.get("used") if nas.here_on() else None
        text = f"Uses {_gb(used)}" if isinstance(used, int) else ""
        if text and nas.limit_gb():
            text += f" of {nas.limit_gb():g} GB."
            if used >= nas.limit_gb() * 1024 ** 3 - 1024 ** 2:
                text += " It's full: new files from the others aren't taken here until there's room."
        self.space.setText(text or "When it's full, new files from the others aren't taken here (the others keep them).")
        me = state.identity()["device"]
        parts = nas.taking_part()
        lines = []
        for d, m in sorted(plan.get("members", {}).items(), key=lambda kv: kv[1].get("name", "").lower()):
            if m.get("kind") == "phone" or m.get("spare"):
                continue
            yes = nas.here_on() if d == me else parts.get(d)
            from .app import html
            name = html(m.get("name", "?")) + (" (this computer)" if d == me else "")
            space = (nas.usage().get("used"), int(nas.limit_gb() * 1024 ** 3)) if d == me else nas.space_of(d)
            room = ""
            if yes and space and isinstance(space[0], int):
                room = f", uses {_gb(space[0])}" + (f" of {_gb(space[1])}" if space[1] else "")
            lines.append(f"{'✔' if yes else '—'} {name}: " + ("takes part" + room if yes else
                                                               "not taking part" if yes is False else "not heard from yet"))
        self.who.setText("<br>".join(lines) + "<br><span style='color:#888'>Each computer's person decides on that "
                         "computer, in this tab. Phones aren't part of the NAS.</span>")

    def toggle_more(self):
        self.outer.setVisible(not self.outer.isVisible())
        self.more.setText("NAS settings ▾" if self.outer.isVisible() else "NAS settings ▸")

    def toggle_network(self):
        self.page.change(nas.set_for_network, not nas.on_for_network())

    def toggle_here(self, on):
        try:
            nas.set_here(on)
        except OSError as e:
            self.page.status.setText(f"The NAS folder can't be made there: {e}")
        self.refresh()

    def set_limit(self, gb):
        nas.set_here(nas.here_on(), limit=gb)
        self.refresh()

    def change_folder(self):
        path = QFileDialog.getExistingDirectory(self, "The NAS folder on this computer", nas.folder())
        if path:
            nas.set_here(nas.here_on(), path)
            self.refresh()


class SettingsPage(QWidget):
    def __init__(self, page):
        super().__init__()
        from .app import card, label, scroll_page
        self.page = page
        outer, lay = scroll_page()
        top = QHBoxLayout(self)
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(outer)
        lay.addWidget(label("<b style='font-size:14pt'>Settings</b>"))
        frame, c = card("This computer")
        self.name = label("")
        c.addWidget(self.name)
        self.ai = QCheckBox("Answer Messenger messages here with AI (this computer becomes an AI contact)")
        self.ai.toggled.connect(lambda on: self.safe(messenger.set_ai, on))
        c.addWidget(self.ai)
        self.calls = QCheckBox("Ring this computer when someone calls (and when your own phone gets a call)")
        self.calls.toggled.connect(lambda on: self.safe(state.save_settings, {"calls": on}))
        c.addWidget(self.calls)
        self.firewall = QPushButton("Let Server Link through the firewall")
        self.firewall.clicked.connect(system.open_firewall)
        c.addWidget(self.firewall)
        lay.addWidget(frame)
        frame, c = card("The network")
        self.net = label("")
        c.addWidget(self.net)
        self.admin_box = QWidget()
        a = QHBoxLayout(self.admin_box)
        a.setContentsMargins(0, 0, 0, 0)
        for text, fn in (("Rename the network…", page.rename), ("New network code", page.new_code)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            a.addWidget(b)
        a.addStretch()
        c.addWidget(self.admin_box)
        self.messenger_all = QCheckBox("MCOS Messenger for everyone (chats between all machines)")
        self.messenger_all.toggled.connect(lambda on: page.change(messenger.set_for_network, on))
        c.addWidget(self.messenger_all)
        self.nas_all = QCheckBox("NAS for everyone (each computer then chooses to take part in the NAS tab)")
        self.nas_all.toggled.connect(lambda on: page.change(nas.set_for_network, on))
        c.addWidget(self.nas_all)
        self.leave = QPushButton("")
        self.leave.clicked.connect(page.leave)
        row = QHBoxLayout()
        row.addWidget(self.leave)
        row.addStretch()
        c.addLayout(row)
        lay.addWidget(frame)
        self.share_frame, c = card("Sharing this computer between its networks")
        c.addWidget(label("When the networks all want more than this computer has, each gets its share. What one "
                          "network doesn't use goes to the others: a network alone at work gets everything, and is "
                          "dialled back to its share as soon as another one needs its part.", "muted"))
        self.share_grid = QGridLayout()
        c.addLayout(self.share_grid)
        row = QHBoxLayout()
        row.addWidget(QLabel("NAS space for all networks together:"))
        self.nas_total = QDoubleSpinBox()
        self.nas_total.setRange(0, 1000000)
        self.nas_total.setDecimals(0)
        self.nas_total.setSuffix(" GB")
        self.nas_total.setSpecialValueText("No total")
        self.nas_total.setKeyboardTracking(False)
        self.nas_total.valueChanged.connect(lambda gb: (share.set_nas_total_gb(gb), self.refresh_shares()))
        row.addWidget(self.nas_total)
        row.addStretch()
        c.addLayout(row)
        self.sliders = {}
        self.share_slots = None
        lay.addWidget(self.share_frame)
        self.version = label(f"Server Link {paths.version()}: messages, files, a NAS with backup and one AI "
                             "for the computers at home, end-to-end encrypted (AES-256).", "muted")
        lay.addWidget(self.version)
        lay.addStretch()

    def safe(self, fn, *args):
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - shown
            self.page.status.setText(str(e))
        self.refresh()

    def refresh(self):
        net = state.network()
        if not net:
            return
        plan, is_admin = net["plan"], state.is_admin(net)
        me = plan.get("members", {}).get(state.identity()["device"], {})
        from .app import html
        self.name.setText(f"In the network this computer is called <b>{html(me.get('name', '?'))}</b>"
                          + ("." if is_admin else " (the admin can rename it)."))
        _set(self.ai, messenger.ai_settings().get("ai") == "1")
        self.ai.setVisible(messenger.on_for_network(plan) and messenger.here_on())
        _set(self.calls, state.settings()["calls"])
        self.calls.setVisible(state.kind() == "pc")
        self.firewall.setVisible(system.firewall_blocks_known())
        code = protocol.format_code(net["code"]) if is_admin and net.get("code") else ""
        self.net.setText(f"<b>{html(plan['network']['name'])}</b>" + (f": code <b>{code}</b>" if code else "")
                         + ("" if is_admin else "<br>The network's admin changes these."))
        self.admin_box.setVisible(is_admin)
        for box, on in ((self.messenger_all, messenger.on_for_network(plan)), (self.nas_all, nas.on_for_network(plan))):
            _set(box, on)
            box.setEnabled(is_admin)
        self.leave.setText("Delete the network…" if state.is_creator(net) else "Leave the network…")
        self.refresh_shares()

    def refresh_shares(self):
        """A slider for each network and each kind (compute, network speed, NAS space)."""
        slots = paths.slots()
        self.share_frame.setVisible(len(slots) > 1)
        if len(slots) < 2:
            return
        if slots != self.share_slots:
            self.share_slots = slots
            while self.share_grid.count():
                w = self.share_grid.takeAt(0).widget()
                if w:
                    w.deleteLater()
            self.sliders = {}
            for col, s in enumerate(slots):
                head = QLabel(f"<b>{share.name_of(s)}</b>" + (" (shown now)" if s == paths.slot() else ""))
                self.share_grid.addWidget(head, 0, col + 1)
            for r, (kind, text) in enumerate(share.KINDS.items()):
                self.share_grid.addWidget(QLabel(text), r + 1, 0)
                for col, s in enumerate(slots):
                    box = QWidget()
                    h = QHBoxLayout(box)
                    h.setContentsMargins(0, 0, 0, 0)
                    slider = QSlider(Qt.Orientation.Horizontal)
                    slider.setRange(0, 100)
                    slider.setMinimumWidth(120)
                    pct = QLabel("")
                    pct.setMinimumWidth(40)
                    slider.valueChanged.connect(lambda v, s=s, k=kind: (share.set_weight(s, k, v), self.show_pcts()))
                    h.addWidget(slider)
                    h.addWidget(pct)
                    self.share_grid.addWidget(box, r + 1, col + 1)
                    self.sliders[(s, kind)] = (slider, pct)
        for (s, kind), (slider, _) in self.sliders.items():
            if not slider.isSliderDown() and slider.value() != int(share.weight(s, kind)):
                slider.blockSignals(True)
                slider.setValue(int(share.weight(s, kind)))
                slider.blockSignals(False)
        if not self.nas_total.hasFocus() and self.nas_total.value() != share.nas_total_gb():
            self.nas_total.blockSignals(True)
            self.nas_total.setValue(share.nas_total_gb())
            self.nas_total.blockSignals(False)
        self.show_pcts()

    def show_pcts(self):
        for kind in share.KINDS:
            f = share.fractions(kind, self.share_slots)
            for s in self.share_slots:
                self.sliders[(s, kind)][1].setText(f"{round(100 * f.get(s, 0))}%")
