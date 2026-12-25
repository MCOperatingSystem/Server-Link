# SPDX-License-Identifier: GPL-3.0-or-later
"""`server-link --vm-window ID`: a virtual machine's own window, like sitting at it:
its screen, and your mouse and keyboard go straight to it. Closing the window doesn't
switch the VM off (Stop does)."""

import sys
import time

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from ..dark_mode import apply_color_scheme
from ..vm import machines
from ..vm.rfb import RFBError, Screen
from .control import Window


class VmWindow(Window):
    def __init__(self, vid):
        self.vid, self.screen = vid, None
        super().__init__(0, 1280, 800, None, f"{machines.config(vid).get('name') or 'Virtual machine'} (VM)")
        from PyQt6.QtCore import QTimer
        self.ticker = QTimer(self, interval=1000, timeout=self.update)
        self.ticker.start()

    def read(self, _port):
        while True:
            run = machines.running(self.vid)
            if not run:
                if not machines.config(self.vid).get("on"):
                    QApplication.instance().quit()
                    return
                time.sleep(0.5)
                continue
            try:
                self.screen = Screen("127.0.0.1", int(run["vnc"]))
                last = 0
                while True:
                    self.screen.update()
                    if time.time() - last > 1 / 60:
                        last = time.time()
                        w, h, data = self.screen.frame()
                        self.w, self.h = w, h
                        self.frames.got.emit(QImage(data, w, h, w * 4, QImage.Format.Format_RGB32).copy())
            except (OSError, RFBError):
                if self.screen:
                    self.screen.close()
                self.screen = None
                time.sleep(1)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.image is not None and self.screen is not None:
            return
        if not machines.running(self.vid):
            text = "Waiting for the VM to start…"
        else:
            text = "The VM is on. Its picture shows here as soon as it draws something."
        p = QPainter(self)
        p.setPen(QColor(200, 200, 200))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)

    def send(self, data):
        s = self.screen
        if s is None:
            return
        try:
            if data["t"] == "move":
                s.pointer(data["x"] * (s.w - 1), data["y"] * (s.h - 1), data["b"])
            else:
                s.key(data["k"], bool(data["d"]))
        except OSError:
            pass


def main(argv):
    if not argv or not machines.config(argv[0]):
        print("No such virtual machine.", file=sys.stderr)
        return 1
    app = QApplication(sys.argv[:1])
    apply_color_scheme(app)
    win = VmWindow(argv[0])
    win.show()
    return app.exec()
