# SPDX-License-Identifier: GPL-3.0-or-later
"""`server-link --call-window`: the call that rings or is talked on (node/calls.py says how it's going).
The background service opens it; it closes by itself after the call."""

import sys
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..dark_mode import apply_color_scheme
from ..node import calls, peers, phoneline
from ..qt import STYLE

GREEN = "QPushButton { background: #2e9e5b; color: white; font-size: 13pt; padding: 10px 22px; border-radius: 8px; }"
RED = "QPushButton { background: #c9403a; color: white; font-size: 13pt; padding: 10px 22px; border-radius: 8px; }"


def headline(s):
    """(who, what's going on) of a call as calls.py describes it."""
    who = s.get("caller") or s.get("number") or "Someone" if s["kind"] == "line" else s["name"]
    st, line = s["state"], s["kind"] == "line"
    if st == "ringing" and not s["out"]:
        return who, f"calls your phone ({s['name']})" if line else "is calling you"
    if st == "active":
        n = max(0, int(time.time() - s["since"]))
        return who, f"{n // 3600}:{n // 60 % 60:02d}:{n % 60:02d}" if n >= 3600 else f"{n // 60}:{n % 60:02d}"
    return who, {"calling": "Calling…", "ringing": "Ringing there…", "connecting": "Connecting…"}.get(st) or s.get("reason") or "The call ended."


class CallWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Server Link call")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setFixedWidth(400)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(10)
        self.who, self.what, self.number, self.problem = QLabel(), QLabel(), QLabel(), QLabel()
        self.who.setStyleSheet("font-size: 19pt; font-weight: bold;")
        self.what.setStyleSheet("font-size: 12pt;")
        self.number.setStyleSheet("color: #888;")
        self.problem.setStyleSheet("color: #d9534f;")
        for x in (self.who, self.number, self.what, self.problem):
            x.setTextFormat(Qt.TextFormat.PlainText)  # (names come from other machines)
            x.setAlignment(Qt.AlignmentFlag.AlignCenter)
            x.setWordWrap(True)
            lay.addWidget(x)
        self.blue = QPushButton("Bluetooth settings")
        self.blue.clicked.connect(self.bluetooth)
        lay.addWidget(self.blue, 0, Qt.AlignmentFlag.AlignCenter)
        self.keys = QWidget()
        grid = QGridLayout(self.keys)
        for i, k in enumerate("123456789*0#"):
            b = QPushButton(k)
            b.clicked.connect(lambda _, k=k: self.tell(do="tones", text=k))
            grid.addWidget(b, i // 3, i % 3)
        self.keys.hide()
        lay.addWidget(self.keys)
        row = QHBoxLayout()
        self.answer, self.end = QPushButton("Answer"), QPushButton("Decline")
        self.mute, self.pad = QPushButton("Mute"), QPushButton("Keypad")
        self.answer.setStyleSheet(GREEN)
        self.end.setStyleSheet(RED)
        self.mute.setCheckable(True)
        self.pad.setCheckable(True)
        self.answer.clicked.connect(lambda: self.tell(do="answer"))
        self.end.clicked.connect(self.finish)
        self.mute.clicked.connect(lambda on: self.tell(do="mute", on=on))
        self.pad.clicked.connect(lambda on: (self.keys.setVisible(on), self.adjustSize()))
        for b in (self.mute, self.pad, self.answer, self.end):
            row.addWidget(b)
        lay.addLayout(row)
        self.gone, self.s = 0, {}
        self.timer = QTimer(self, interval=250, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    def tell(self, **what):
        try:
            calls.tell(**what)
        except peers.PeerError as e:
            self.problem.setText(str(e))
            self.problem.show()
        self.refresh()

    def finish(self):
        if self.s.get("state", "ended") == "ended":
            return self.close()
        self.tell(do="hangup")

    def bluetooth(self):
        from .own import bluetooth_settings
        bluetooth_settings()

    def refresh(self):
        s = calls.status()
        if not s:
            self.gone += 1
            if self.gone > 8:
                self.close()
            return
        new, self.s = s != self.s, s
        ended, incoming, active = s["state"] == "ended", s["state"] == "ringing" and not s["out"], s["state"] == "active"
        self.gone = self.gone + 1 if ended else 0
        if self.gone > (24 if s["reason"] not in ("", "The call ended.") else 8):
            return self.close()
        who, what = headline(s)
        self.who.setText(who)
        self.what.setText(what)
        if not new:
            return
        self.number.setText(s.get("number") or "")
        self.number.setVisible(bool(s.get("number")) and s.get("number") != who)
        self.problem.setText(s.get("problem") or "")
        self.problem.setVisible(bool(s.get("problem")))
        self.blue.setVisible(bool(s.get("problem")) and phoneline.possible())
        self.answer.setVisible(incoming)
        self.mute.setVisible(active)
        self.mute.setChecked(s["muted"])
        self.pad.setVisible(active and s["kind"] == "line")
        if not active:
            self.keys.hide()
        self.end.setText("Decline" if incoming else "Close" if ended else "Hang up")
        self.adjustSize()

    def closeEvent(self, event):
        if self.s.get("state", "ended") != "ended" and self.isVisible():
            try:
                calls.tell(do="hangup")
            except peers.PeerError:
                pass
        super().closeEvent(event)
        QApplication.quit()


def main(argv=None):
    app = QApplication(sys.argv[:1])
    apply_color_scheme(app)
    app.setApplicationName("Server Link")
    app.setDesktopFileName("server-link")
    app.setStyleSheet(STYLE)
    w = CallWindow()
    w.show()
    w.raise_()
    w.activateWindow()
    return app.exec()
