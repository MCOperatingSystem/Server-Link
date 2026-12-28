# SPDX-License-Identifier: GPL-3.0-or-later
"""The Heavy work tab: drop a .blend or a folder with code, and every computer that chips in with
compute works on it (node/work.py)."""

import os

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLineEdit, QMenu, QMessageBox,
                             QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QSpinBox, QToolButton, QVBoxLayout, QWidget)

from ..node import compute
from ..qt import background


def ask(method, path, data=None):
    return compute.Client().call(method, path, data, timeout=60)


def minutes(seconds):
    m = round(seconds / 60)
    return "less than a minute" if m < 1 else f"{m} min" if m < 90 else f"{m // 60} h {m % 60} min"


class DropArea(QFrame):
    def __init__(self, dropped):
        super().__init__()
        from .app import label
        self.dropped = dropped
        self.setObjectName("card")
        self.setAcceptDrops(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 24, 20, 24)
        text = label("<b style='font-size:14pt'>Drop a .blend file or a folder with code here</b>")
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(text)
        self.who = label("", "muted")
        self.who.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.who)
        row = QHBoxLayout()
        row.addStretch()
        for text, fn in (("Choose a .blend file…", self.pick_file), ("Choose a code folder…", self.pick_folder)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

    def pick_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "What to render", os.path.expanduser("~"), "Blender files (*.blend)")
        if path:
            self.dropped(path)

    def pick_folder(self):
        path = QFileDialog.getExistingDirectory(self, "What to build", os.path.expanduser("~"))
        if path:
            self.dropped(path)

    def dragEnterEvent(self, e):
        if any(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        e.acceptProposedAction()
        # (not inside the drop itself: the file manager would wait for the answer)
        background(lambda: None, lambda *_: [self.dropped(p) for p in paths])


class RenderDialog(QDialog):
    def __init__(self, parent, info):
        super().__init__(parent)
        from .app import html, label
        self.setWindowTitle("Render")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.addWidget(label(f"Render {html(info['name'])}", "title"))
        self.picture, self.film = QRadioButton("One picture"), QRadioButton("The whole animation")
        self.picture.setChecked(True)
        self.frame, self.first, self.last = QSpinBox(), QSpinBox(), QSpinBox()
        for box, text in ((self.frame, "the one it was saved at"), (self.first, "its first"), (self.last, "its last")):
            box.setRange(-1, 1048574)
            box.setValue(-1)
            box.setSpecialValueText(text)
            box.setMinimumWidth(170)
        lay.addWidget(self.picture)
        self.one = self.row(("Frame:", self.frame))
        lay.addWidget(self.one)
        lay.addWidget(self.film)
        self.many = self.row(("From frame:", self.first), ("to:", self.last))
        lay.addWidget(self.many)
        self.film.toggled.connect(self.show_rows)
        lay.addWidget(label("Size, quality and file format are the ones saved in the file.", "muted"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        go = buttons.addButton("Render", QDialogButtonBox.ButtonRole.AcceptRole)
        go.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.show_rows()

    @staticmethod
    def row(*fields):
        from .app import label
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(26, 0, 0, 0)
        for text, box in fields:
            lab = label(text)
            lab.setWordWrap(False)
            h.addWidget(lab)
            h.addWidget(box)
        h.addStretch()
        return w

    def show_rows(self, *_):
        self.one.setEnabled(self.picture.isChecked())
        self.many.setEnabled(self.film.isChecked())

    def answer(self):
        def n(box):
            return None if box.value() < 0 else box.value()
        if self.picture.isChecked():
            return {"what": "picture", "frame": n(self.frame)}
        return {"what": "animation", "first": n(self.first), "last": n(self.last)}


class BuildDialog(QDialog):
    def __init__(self, parent, info):
        super().__init__(parent)
        from .app import html, label
        self.setWindowTitle("Build")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.addWidget(label(f"Build {html(info['name'])}", "title"))
        self.info, self.targets = info, info.get("targets") or {}
        self.about = label("")
        lay.addWidget(self.about)
        self.target = QComboBox()
        for name in self.targets:
            self.target.addItem(info["names"][name], name)
        row = QHBoxLayout()
        what = label("Build it for:")
        what.setWordWrap(False)
        row.addWidget(what)
        row.addWidget(self.target)
        row.addStretch()
        if len(self.targets) > 1:
            lay.addLayout(row)
        self.suggested = info["command"]
        lay.addWidget(label("Command:"))
        self.command = QPlainTextEdit(info["command"])
        self.command.setMaximumHeight(90)
        lay.addWidget(self.command)
        self.each = QCheckBox("Every line is a build of its own: give each to a different computer")
        self.each.setVisible(False)
        self.command.textChanged.connect(lambda: self.each.setVisible(
            self.command.toPlainText() != self.suggested and len(self.command.toPlainText().strip().splitlines()) > 1))
        lay.addWidget(self.each)
        lay.addWidget(label("Debian packages it needs (leave it as it is if you don't know):"))
        self.packages = QLineEdit(info["packages"])
        self.packages.setPlaceholderText("libsdl2-dev libpng-dev")
        lay.addWidget(self.packages)
        self.where = label("", "muted")
        lay.addWidget(self.where)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = buttons.addButton("Build", QDialogButtonBox.ButtonRole.AcceptRole)
        self.go.setDefault(True)
        self.go.setEnabled(bool(info["command"]))
        self.command.textChanged.connect(lambda: self.go.setEnabled(bool(self.command.toPlainText().strip())))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.show_target()
        self.target.currentIndexChanged.connect(self.show_target)

    def show_target(self, *_):
        """How it's built for the system that's picked."""
        info = dict(self.info, **self.targets.get(self.target.currentData(), {}))
        from .app import html
        apple = self.target.currentData() in ("mac", "ios")
        if info["what"] and not info.get("cannot"):
            how = "Apple only lets a Mac build this, so a Mac that chips in does it." if apple else \
                "Its C and C++ files are compiled on all computers at once." if info["spread"] else \
                "If it's for many versions of Minecraft, the computers share them." if info.get("versions") else \
                "This kind of code can't be split over computers, so one with many free cores builds it."
            text = f"This is a {html(info['what'])} project. " + html(info.get("note") or "") + " " + how
        else:
            text = html(info.get("cannot") or "No build file that Server Link knows is in there. Type the command that builds it.")
        self.about.setText(text)
        self.suggested = info["command"]
        self.command.setPlainText(info["command"])
        self.packages.setText(info["packages"])
        self.packages.setEnabled(not apple)
        self.where.setText("It's built in a macOS virtual machine. Nobody has tested this on a real Mac yet. Your folder isn't changed." if apple else
                           "It's built on Debian 13 in virtual machines, and what it needs is installed there. Your folder isn't changed.")

    def answer(self):
        return {"command": self.command.toPlainText(), "packages": self.packages.text(), "target": self.target.currentData(),
                "each": not self.each.isHidden() and self.each.isChecked()}


class JobCard(QFrame):
    """One job. It's updated in place, so a menu that's open stays open."""

    def __init__(self, page, jid):
        super().__init__()
        from .app import label
        self.page, self.jid, self.key = page, jid, None
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        top = QHBoxLayout()
        self.title = label("")
        top.addWidget(self.title, 1)
        self.button = QPushButton()
        self.button.clicked.connect(self.main)
        top.addWidget(self.button)
        self.more = QToolButton()
        self.more.setText("⋯")
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        top.addWidget(self.more)
        lay.addLayout(top)
        self.bar = QProgressBar()
        lay.addWidget(self.bar)
        self.text = label("")
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.text)
        self.job = {}

    def show_job(self, j):
        if repr(j) == self.key:
            return
        from .app import html, red
        self.key, self.job = repr(j), j
        state, active = j["state"], j["state"] in ("waiting", "working")
        kind = {"picture": "Picture", "animation": "Animation"}.get(j["what"]) if j["kind"] == "render" else f"{html(j['what'])} build".strip()
        system = {"windows": "Windows", "android": "Android", "web": "the web", "linux-arm64": "Linux on ARM", "mac": "Mac", "ios": "iPhone and iPad"}.get(j.get("target"))
        kind += (f" for {system}" if system and j["kind"] == "build" else "") + (f" · asked by {html(j['by'])}" if j.get("by") else "")
        time_ = (j.get("ended") or 0) - (j.get("started") or 0)
        after = {"done": f"done in {minutes(time_)}", "failed": "didn't work", "stopped": "stopped"}.get(state) or (
            f"about {minutes(j['left'])} left" if j.get("left") else "waiting" if state == "waiting" else "working")
        count = f" · {j['pieces'][0]} of {j['pieces'][1]} " + ("frames" if j["what"] == "animation" else "parts") \
            if active and j.get("pieces") and j["pieces"][1] > 1 else ""
        self.title.setText(f"<b style='font-size:12pt'>{html(j['name'])}</b><br><span style='color:#888'>{kind}{count} · {after}</span>")
        self.bar.setVisible(active)
        p = j.get("progress") or 0
        # (a build that doesn't say how far it is: the bar just moves)
        self.bar.setRange(0, 0 if state == "working" and not p else 1000)
        self.bar.setValue(int(p * 1000))
        lines = [html(j["note"])] if j.get("note") else []
        if j.get("error"):
            lines.append(red(j["error"]))
        lines += [f"<span style='color:#d29922'>{html(w)}</span>" for w in j.get("warnings") or []]
        unit = "files" if j["kind"] == "build" else "frames" if j["what"] == "animation" else "parts"
        for h in j.get("helpers") or []:
            dot = "#888" if h["gone"] else "#3fb950" if h["ready"] else "#d29922"
            facts = [f"{h['cores']} cores"] if h["cores"] and not h["card"] else []
            facts += [html(h["card"])] if h["card"] else []
            facts += [f"{h['count']} {unit}"] if h["count"] else []
            facts += [html(h["note"])] if active and h["note"] else []
            lines.append(f"<span style='color:{dot}'>●</span> <b>{html(h['name'])}</b> <span style='color:#888'>{' · '.join(facts)}</span>")
        self.text.setText("<br>".join(lines))
        self.text.setVisible(bool(lines))
        self.button.setText("Stop" if active else "Open" if state == "done" else "Try again")
        self.button.setObjectName("big" if state == "done" else "")
        self.button.setStyle(self.button.style())
        menu = QMenu(self.more)
        if j.get("out"):
            menu.addAction("Open its folder", lambda: self.open(j["out"]))
        if j.get("log"):
            menu.addAction("Show what it said (log)", lambda: self.open(j["log"]))
        if state == "done":
            menu.addAction("Do it again", lambda: self.do("again"))
        if not active:
            menu.addAction("Remove from this list", lambda: self.do("delete"))
        self.more.setMenu(menu)
        self.more.setVisible(not menu.isEmpty())

    def main(self):
        state = self.job["state"]
        if state == "done":
            self.open(self.job.get("result") or self.job["out"])
        elif state in ("waiting", "working"):
            if QMessageBox.question(self, "Server Link", f"Stop {self.job['name']}?") == QMessageBox.StandardButton.Yes:
                self.do("stop")
        else:
            self.do("again")

    @staticmethod
    def open(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def do(self, what):
        self.page.send("POST", f"/work/{self.jid}/{what}", {})


class WorkPage(QWidget):
    def __init__(self, window):
        super().__init__()
        from .app import label, scroll_page
        self.window_, self.asking, self.cards = window, False, {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        page, lay = scroll_page()
        outer.addWidget(page)
        lay.addWidget(label("Heavy work", "title"))
        lay.addWidget(label("Renders and compiling go to every computer that chips in with compute, all at once.", "muted"))
        self.drop = DropArea(self.dropped)
        lay.addWidget(self.drop)
        self.problem = label("")
        self.problem.hide()
        lay.addWidget(self.problem)
        self.list = QVBoxLayout()
        self.list.setSpacing(8)
        lay.addLayout(self.list)
        lay.addStretch()

    # ------------------------------------------------------------------ showing it
    def refresh(self):
        """Called every second while the tab shows."""
        if self.asking:
            return
        self.asking = True

        def done(data, error):
            self.asking = False
            if data is not None:
                self.show_data(data)
        background(lambda: ask("GET", "/work"), done)

    def show_data(self, data):
        from .app import html
        able = [p for p in data["places"] if p.get("work")]
        if able:
            self.drop.who.setText(f"{len(able)} computer{'s' * (len(able) != 1)} will work on it: " + ", ".join(
                f"{html(p['name'])} ({max(p['cores'], p.get('admin_cores') or 0 if self.window_.admin else 0)} cores{', graphics card' if p.get('gpu') else ''})" for p in able))
        else:
            self.drop.who.setText("No computer chips in yet. In the Network tab, turn on <b>Chip in with compute</b>, on this computer "
                                  "and on the others.")
        jobs = {j["id"]: j for j in data["jobs"]}
        for jid in [i for i in self.cards if i not in jobs]:
            card = self.cards.pop(jid)
            self.list.removeWidget(card)
            card.hide()
            card.deleteLater()
        for i, j in enumerate(data["jobs"]):
            if j["id"] not in self.cards:
                self.cards[j["id"]] = JobCard(self, j["id"])
                self.list.insertWidget(i, self.cards[j["id"]])
            self.cards[j["id"]].show_job(j)

    # ------------------------------------------------------------------ doing it
    def say(self, error):
        from .app import red
        self.problem.setText(red(str(error)) if error else "")
        self.problem.setVisible(bool(error))

    def send(self, method, path, data):
        def done(_, error):
            self.say(error)
            self.refresh()
        background(lambda: ask(method, path, data), done)

    def dropped(self, path):
        def looked(info, error):
            self.say(error)
            if error:
                return
            d = (RenderDialog if info["kind"] == "render" else BuildDialog)(self, info)
            if d.exec():
                self.send("POST", "/work", dict(d.answer(), path=path))
        background(lambda: ask("POST", "/work/look", {"path": path}), looked)
