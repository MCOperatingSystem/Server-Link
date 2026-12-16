# SPDX-License-Identifier: GPL-3.0-or-later
"""The "add" menu of the node editors, like Audio Nodes': a search box on top, the choices
grouped below; typing lists the matching ones from every group, Enter takes the first."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLineEdit, QMenu, QWidgetAction


def _esc(text):
    return text.replace("&", "&&")  # (a lone & would underline the next letter instead)


class AddMenu(QMenu):
    """entries: [(group or "", title, callback)]; a group of "" puts it at the top level."""

    def __init__(self, parent, entries, title=""):
        super().__init__(parent)
        self.entries = list(entries)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(240)
        self.search.textChanged.connect(self.fill)
        self.search.returnPressed.connect(self.first)
        box = QWidgetAction(self)
        box.setDefaultWidget(self.search)
        self.box = box
        self.title = title
        self.fill("")

    def matches(self, text):
        words = text.lower().split()
        return [e for e in self.entries if all(w in f"{e[0]} {e[1]}".lower() for w in words)]

    def fill(self, text):
        for a in self.actions():
            if a is not self.box:
                self.removeAction(a)
        if self.box not in self.actions():
            self.addAction(self.box)
        if self.title:
            t = self.addAction(self.title)
            t.setEnabled(False)
        if text.strip():
            found = self.matches(text)
            for group, title, fn in found[:40]:
                self.addAction(_esc(f"{title}" + (f"   ({group})" if group else "")), fn)
            if not found:
                self.addAction("Nothing called that").setEnabled(False)
            return
        groups = {}
        for group, title, fn in self.entries:
            if not group:
                self.addAction(_esc(title), fn)
            else:
                if group not in groups:
                    groups[group] = self.addMenu(_esc(group))
                groups[group].addAction(_esc(title), fn)
        if not self.entries:
            self.addAction("Nothing fits here").setEnabled(False)

    def first(self):
        found = self.matches(self.search.text()) if self.search.text().strip() else []
        if found:
            self.close()
            found[0][2]()

    def popup_at(self, global_pos):
        self.search.setFocus(Qt.FocusReason.PopupFocusReason)
        self.exec(global_pos)

    def showEvent(self, event):
        super().showEvent(event)
        self.search.setFocus(Qt.FocusReason.PopupFocusReason)
