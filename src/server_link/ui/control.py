# SPDX-License-Identifier: GPL-3.0-or-later
"""`server-link --control-window PORT WIDTH HEIGHT CHANNEL TITLE`: the "Control window"
node. Shows a picture that arrives (another machine's or a VM's screen) and sends the
mouse and keyboard used on it into a Mouse & keyboard channel as JSON lines:
    {"t": "move", "x": 0..1, "y": 0..1, "b": buttons}   (1 left, 2 middle, 4 right, 8/16 wheel)
    {"t": "key", "k": X11 keysym, "d": 1|0}"""

import json
import socket
import sys
import threading
import time

from PyQt6.QtCore import QObject, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from ..dark_mode import apply_color_scheme
from ..node import channels, peers

SPECIAL = {
    Qt.Key.Key_Backspace: 0xFF08, Qt.Key.Key_Tab: 0xFF09, Qt.Key.Key_Return: 0xFF0D, Qt.Key.Key_Enter: 0xFF8D,
    Qt.Key.Key_Escape: 0xFF1B, Qt.Key.Key_Delete: 0xFFFF, Qt.Key.Key_Home: 0xFF50, Qt.Key.Key_Left: 0xFF51,
    Qt.Key.Key_Up: 0xFF52, Qt.Key.Key_Right: 0xFF53, Qt.Key.Key_Down: 0xFF54, Qt.Key.Key_PageUp: 0xFF55,
    Qt.Key.Key_PageDown: 0xFF56, Qt.Key.Key_End: 0xFF57, Qt.Key.Key_Insert: 0xFF63, Qt.Key.Key_Shift: 0xFFE1,
    Qt.Key.Key_Control: 0xFFE3, Qt.Key.Key_Meta: 0xFFEB, Qt.Key.Key_Alt: 0xFFE9, Qt.Key.Key_AltGr: 0xFE03,
    Qt.Key.Key_CapsLock: 0xFFE5, Qt.Key.Key_Space: 0x20, Qt.Key.Key_Menu: 0xFF67, Qt.Key.Key_Print: 0xFF61,
}
SPECIAL.update({getattr(Qt.Key, f"Key_F{i}"): 0xFFBD + i for i in range(1, 13)})


def keysym(event):
    k = SPECIAL.get(Qt.Key(event.key()))
    if k:
        return k
    text = event.text()
    if text and text.isprintable():
        c = ord(text[0])
        return c if c < 0x100 else 0x01000000 | c
    key = event.key()
    return key if 0x20 <= key < 0x7F else None


class Frames(QObject):
    got = pyqtSignal(QImage)


class Window(QWidget):
    def __init__(self, port, w, h, cid, title):
        super().__init__()
        self.setWindowTitle(title)
        self.resize(min(w, 1600), min(h, 900))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.w, self.h, self.cid = w, h, cid
        self.image = None
        self.buttons = 0
        self.out = None
        self.last_try = 0
        self.frames = Frames()
        self.frames.got.connect(self.show_frame)
        threading.Thread(target=self.read, args=(port,), daemon=True).start()

    def read(self, port):
        size = self.w * self.h * 3
        sock = None
        for _ in range(200):
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except OSError:
                time.sleep(0.1)
        if not sock:
            QApplication.instance().quit()
            return
        sock.settimeout(None)
        buf = bytearray()
        while True:
            chunk = sock.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
            while len(buf) >= size:
                frame = bytes(buf[:size])
                del buf[:size]
                if len(buf) < size:  # (only the newest picture is shown)
                    img = QImage(frame, self.w, self.h, self.w * 3, QImage.Format.Format_RGB888).copy()
                    self.frames.got.emit(img)
        QApplication.instance().quit()

    def show_frame(self, img):
        self.image = img
        self.update()

    def target(self):
        if self.width() * self.h > self.height() * self.w:
            h = self.height()
            w = h * self.w / self.h
        else:
            w = self.width()
            h = w * self.h / self.w
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0))
        if self.image is not None:
            p.drawImage(self.target(), self.image)

    # ------------------------------------------------------------------ sending
    def send(self, data):
        if not self.cid:
            return
        if self.out is None:
            if time.time() - self.last_try < 2:
                return
            self.last_try = time.time()
            try:
                self.out = channels.open_local(self.cid, "send")
            except (peers.PeerError, OSError):
                return
        try:
            self.out.sendall(json.dumps(data).encode() + b"\n")
        except OSError:
            self.out = None

    def move(self, pos, extra=0):
        r = self.target()
        x = min(1, max(0, (pos.x() - r.x()) / max(r.width(), 1)))
        y = min(1, max(0, (pos.y() - r.y()) / max(r.height(), 1)))
        self.send({"t": "move", "x": round(x, 5), "y": round(y, 5), "b": self.buttons | extra})

    @staticmethod
    def mask(event):
        b = event.buttons()
        return ((1 if b & Qt.MouseButton.LeftButton else 0) | (2 if b & Qt.MouseButton.MiddleButton else 0) |
                (4 if b & Qt.MouseButton.RightButton else 0))

    def mouseMoveEvent(self, event):
        self.buttons = self.mask(event)
        self.move(event.position())

    def mousePressEvent(self, event):
        self.buttons = self.mask(event)
        self.move(event.position())

    def mouseReleaseEvent(self, event):
        self.buttons = self.mask(event)
        self.move(event.position())

    def wheelEvent(self, event):
        wheel = 8 if event.angleDelta().y() > 0 else 16
        self.move(event.position(), wheel)
        self.move(event.position())

    def keyPressEvent(self, event):
        k = keysym(event)
        if k:
            self.send({"t": "key", "k": k, "d": 1})

    def keyReleaseEvent(self, event):
        k = keysym(event)
        if k and not event.isAutoRepeat():
            self.send({"t": "key", "k": k, "d": 0})

    def focusNextPrevChild(self, nxt):
        return False  # (Tab goes to the other machine)


def main(argv):
    port, w, h = int(argv[0]), int(argv[1]), int(argv[2])
    cid = argv[3] if len(argv) > 3 and argv[3] not in ("", "-") else None
    title = argv[4] if len(argv) > 4 else "Server Link"
    app = QApplication(sys.argv[:1])
    apply_color_scheme(app)
    win = Window(port, w, h, cid, title)
    win.show()
    return app.exec()
