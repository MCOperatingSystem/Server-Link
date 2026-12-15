# SPDX-License-Identifier: GPL-3.0-or-later
"""Small Qt helpers both windows use."""

import threading

from PyQt6.QtCore import QObject, pyqtSignal


class _Bridge(QObject):
    call = pyqtSignal(object)


_bridge = None


def background(work, done=None):
    """Runs work() in a thread, then done(result, error) in the window's thread."""
    global _bridge
    if _bridge is None:
        _bridge = _Bridge()
        _bridge.call.connect(lambda f: f())

    def run():
        try:
            result, error = work(), None
        except Exception as e:  # noqa: BLE001 - shown to the player
            result, error = None, e
        if done:
            _bridge.call.emit(lambda: done(result, error))
    threading.Thread(target=run, daemon=True).start()


STYLE = """
QLabel#title { font-size: 20pt; font-weight: 600; }
QLabel#code { font-size: 34pt; font-weight: 700; letter-spacing: 4px; font-family: monospace; }
QLabel#muted { color: palette(placeholder-text); }
QFrame#card { border: 1px solid palette(mid); border-radius: 8px; }
QPushButton#big { padding: 10px 18px; font-size: 12pt; }
"""
