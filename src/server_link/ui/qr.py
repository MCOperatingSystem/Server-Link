# SPDX-License-Identifier: GPL-3.0-or-later
"""Add a device: a QR code the phone scans to join (serverlink://join?c=CODE&n=NAME&a=ADDRS&p=PORT),
and the code to type. The code is what lets it in; the address only says where to ask first."""

import socket
import urllib.parse

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import protocol
from ..node import peers, state


def join_link(code, network, addresses, port):
    q = urllib.parse.urlencode({"c": protocol.format_code(code), "n": network, "a": ",".join(addresses),
                                "p": str(port or protocol.PORT)})
    return f"serverlink://join?{q}"


def matrix(text):
    """The QR code's squares (rows of True/False), or None when the qrcode module is missing."""
    try:
        import qrcode
    except ImportError:
        return None
    q = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
    q.add_data(text)
    q.make(fit=True)
    return q.get_matrix()


def addresses():
    """This computer's addresses on the home network, the one used to go out first."""
    out = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.255.255", 9))  # (sends nothing: only picks the way out)
            out.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in out:
                out.append(ip)
    except OSError:
        pass
    return [ip for ip in out if not ip.startswith("127.")][:4]


class QrWidget(QWidget):
    """A QR code, black on white with a quiet border, as big as the widget allows."""

    def __init__(self, rows):
        super().__init__()
        self.rows = rows
        self.setMinimumSize(260, 260)

    def sizeHint(self):
        return QSize(300, 300)

    def paintEvent(self, _):
        p = QPainter(self)
        side = min(self.width(), self.height())
        p.fillRect(self.rect(), QColor("white"))
        n = len(self.rows)
        cell = max(1, int(side / (n + 4)))  # (whole pixels: no hairlines between the squares)
        x0 = (self.width() - cell * n) // 2
        y0 = (self.height() - cell * n) // 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("black"))
        for y, row in enumerate(self.rows):
            for x, on in enumerate(row):
                if on:
                    p.drawRect(QRectF(x0 + x * cell, y0 + y * cell, cell, cell))
        p.end()


class AddDevice(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        from .app import label
        self.setWindowTitle("Add a device")
        net = state.network() or {}
        code = net.get("code")
        name = (net.get("plan") or {}).get("network", {}).get("name", "")
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addWidget(label("<b style='font-size:15pt'>Add a device</b>"))
        if not code:
            lay.addWidget(label("Getting the network code from the other admins… Try again in a minute."))
            return
        link = join_link(code, name, addresses(), peers.my_port())
        rows = matrix(link)
        if rows:
            lay.addWidget(label("On the phone, open Server Link and tap <b>Scan QR code</b> "
                                "(or point the phone's camera at it).", "muted"))
            box = QHBoxLayout()
            box.addStretch()
            box.addWidget(QrWidget(rows))
            box.addStretch()
            lay.addLayout(box, 1)
        lay.addWidget(label("On a computer, or without the camera: pick <b>Join</b> and type"))
        big = QLabel(protocol.format_code(code))
        big.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        big.setStyleSheet("font-family: monospace; font-size: 22pt; font-weight: bold;")
        lay.addWidget(big)
        row = QHBoxLayout()
        copy = QPushButton("Copy the code")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(protocol.format_code(code)))
        row.addWidget(copy)
        row.addStretch()
        close = QPushButton("Done")
        close.setObjectName("big")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self.resize(420, 560)
