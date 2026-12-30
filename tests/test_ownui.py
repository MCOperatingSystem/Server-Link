# SPDX-License-Identifier: GPL-3.0-or-later
"""The My devices tab and the call window (SERVER_LINK_SHOTS=folder keeps pictures of them)."""

import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = tempfile.mkdtemp(prefix="server-link-ownui-")
for k, sub in (("XDG_CONFIG_HOME", ".config"), ("XDG_STATE_HOME", ".local/state"), ("XDG_DATA_HOME", ".local/share")):
    os.environ[k] = os.path.join(HOME, sub)
os.environ["HOME"] = HOME
os.environ["SERVER_LINK_NAME"] = "Desk"

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

APP = QApplication.instance() or QApplication([])
PHONE, LAPTOP, TV = "a" * 16, "b" * 16, "c" * 16


def shot(w, name):
    APP.processEvents()
    if os.environ.get("SERVER_LINK_SHOTS"):
        w.grab().save(os.path.join(os.environ["SERVER_LINK_SHOTS"], name + ".png"))


def words(w):
    APP.processEvents()
    return " ".join(x.text() for x in w.findChildren(QLabel) if x.isVisibleTo(w))


def buttons(w):
    APP.processEvents()
    return [x.text() for x in w.findChildren(QPushButton) if x.isVisibleTo(w)]


class OwnUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from server_link.node import state
        from server_link.qt import STYLE
        APP.setStyleSheet(STYLE)
        # (together with the other tests, those have made a network in the same folder)
        before = os.environ["XDG_STATE_HOME"]
        os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="server-link-ownui-")
        cls.addClassCleanup(os.environ.__setitem__, "XDG_STATE_HOME", before)
        net = state.create("Home")
        plan = dict(net["plan"])
        plan["members"] = dict(plan["members"], **{PHONE: {"name": "Phone", "kind": "phone"}, LAPTOP: {"name": "Laptop", "kind": "pc"},
                                                   TV: {"name": "TV computer", "kind": "pc"}})
        state.sign_plan(net, plan)

    def test_my_devices(self):
        from server_link.node import own
        from server_link.ui import app
        w = app.Window()
        w.resize(900, 640)
        w.show()
        page = w.page
        page.timer.stop()
        page.asking = True
        page.tabs.setCurrentWidget(page.own)
        page.own.refresh()
        self.assertIn("No other devices yet", words(page.own))
        with own._change() as d:
            d["owner"] = "Alex"
            d["peers"][PHONE] = {"yes": True, "theirs": True, "secrets": {"direct": "x"}, "t": 1}
            d["peers"][TV] = {"yes": True, "theirs": False, "secrets": {"direct": "x"}, "t": 1}
            d["asks"][LAPTOP] = {"number": "123 456", "secrets": {"direct": "y"}, "t": time.time()}
        page.info = {PHONE: {"online": True}}
        page.own.refresh()
        self.assertIn("Alex's devices", words(page.own))
        self.assertIn("123 456", words(page.own))
        self.assertEqual(page.tabs.tabText(page.tabs.indexOf(page.own)), "My devices (1)")
        for b in ("Yes, it's mine", "Files", "📞 Call", "📞 Call with my phone"):
            self.assertIn(b, buttons(page.own))
        shot(w, "my-devices")
        next(b for b in page.own.findChildren(QPushButton) if b.text() == "Yes, it's mine" and b.isVisibleTo(page.own)).click()
        end = time.time() + 20
        while LAPTOP not in own.waiting() and time.time() < end:
            APP.processEvents()
        self.assertIn(LAPTOP, own.waiting())
        w.close()

    def test_call_window(self):
        from server_link import store
        from server_link.node import calls
        from server_link.ui import callwindow
        base = {"id": "1", "kind": "call", "device": LAPTOP, "name": "Laptop", "out": False, "state": "ringing", "reason": "",
                "since": 0, "muted": False}

        def show(**new):
            store.save(calls.status_path(), dict(base, **new))
            w.refresh()
            APP.processEvents()
        store.save(calls.status_path(), base)
        w = callwindow.CallWindow()
        w.timer.stop()
        w.show()
        self.assertIn("is calling you", words(w))
        self.assertEqual(buttons(w), ["Answer", "Decline"])
        shot(w, "call-rings")
        show(state="active", since=time.time() - 65)
        self.assertIn("1:05", words(w))
        self.assertEqual(sorted(buttons(w)), ["Hang up", "Mute"])
        shot(w, "call-active")
        show(kind="line", caller="Mom", number="+43 660 1234567", name="Phone")
        self.assertIn("calls your phone (Phone)", words(w))
        self.assertIn("+43 660 1234567", words(w))
        shot(w, "phone-rings")
        show(kind="line", caller="", number="+43 660 1234567", name="Phone", state="active", since=time.time())
        w.pad.click()
        self.assertIn("#", buttons(w))
        shot(w, "phone-keypad")
        show(state="ended", reason="Nobody answered.", out=True)
        self.assertIn("Nobody answered.", words(w))
        self.assertEqual(buttons(w), ["Close"])
        w.close()


if __name__ == "__main__":
    unittest.main()
