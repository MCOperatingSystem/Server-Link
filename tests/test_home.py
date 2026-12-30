# SPDX-License-Identifier: GPL-3.0-or-later
"""The Network tab: no node editor, just what this computer is, one click each. The window
opens on it; NAS and Connected AI switch on and off with one click; another computer that's
the network's AI shows up as "connected AI" and this one says it uses it."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HOME = tempfile.mkdtemp(prefix="server-link-home-")
for k, sub in (("XDG_CONFIG_HOME", ".config"), ("XDG_STATE_HOME", ".local/state"), ("XDG_DATA_HOME", ".local/share")):
    os.environ[k] = os.path.join(HOME, sub)
os.environ["HOME"] = HOME
os.environ["SERVER_LINK_NAME"] = "Desk"
os.environ["SERVER_LINK_AI_RUNNER"] = "127.0.0.1:9"  # (nothing answers there)

from PyQt6.QtWidgets import QApplication, QTabWidget  # noqa: E402

APP = QApplication.instance() or QApplication([])


class HomeTest(unittest.TestCase):
    def test_roles(self):
        from server_link.node import ai, nas, state
        from server_link.ui import app
        net = state.create("Home")
        other = "f" * 16
        plan = dict(net["plan"])
        plan["members"] = dict(plan["members"], **{other: {"name": "Gaming PC", "kind": "pc"}})
        state.sign_plan(net, plan)
        from server_link.qt import STYLE
        APP.setStyleSheet(STYLE)
        w = app.Window()
        w.resize(900, 700)
        w.show()
        APP.processEvents()
        page = w.page
        self.assertIsInstance(page, app.NetworkPage)
        self.assertIs(page.tabs.currentWidget(), page.home)
        self.assertEqual([page.tabs.tabText(i) for i in range(page.tabs.count())],
                         ["Network", "Messenger", "My devices", "Heavy work", "NAS", "Settings"])
        self.assertFalse(page.findChildren(QTabWidget)[1:])  # (no tabs inside the tabs any more)
        home = page.home
        home.refresh(force=True)
        self.assertFalse(home.nas.button.isChecked())
        home.nas.button.click()
        self.assertTrue(nas.here_on())
        self.assertTrue(home.nas.button.isChecked())
        home.ai.button.click()
        self.assertTrue(ai.here_on())
        home.nas.button.click()
        self.assertFalse(nas.here_on())
        home.ai.button.click()
        self.assertFalse(ai.here_on())
        # the other computer says it's the network's AI
        ai.seen(other, {"on": True, "ready": True, "specs": {"gpus": []}})
        page.timer.stop()
        page.asking = True  # (no asking the others: this test says what they answered)
        page.info = {other: {"online": True, "ai": {"on": True, "ready": True}}}
        # and it's on this computer's Wi-Fi and on a USB cable
        from server_link.node import ways
        os.environ["SERVER_LINK_ADAPTERS"] = '[["wlan0", "192.168.1.20", 24, "wifi"], ["thunderbolt0", "169.254.3.4", 16, "cable"]]'
        self.addCleanup(os.environ.pop, "SERVER_LINK_ADAPTERS")
        ways.seen(other, {"bond": 1, "addrs": [["192.168.1.21", "wifi"], ["169.254.8.9", "cable"]], "near": {}})
        home.refresh(force=True)
        APP.processEvents()
        self.assertIn("Gaming PC", home.ai.status.text())
        texts = " ".join(lab.text() for lab in home.findChildren(app.QLabel))
        self.assertIn("connected AI", texts)
        self.assertIn("online", texts)
        self.assertIn("Files go over USB cable + Wi-Fi at the same time", texts)
        page.status.setText("")
        for _ in range(3):
            APP.processEvents()
        if os.environ.get("SERVER_LINK_SHOTS"):
            w.grab().save(os.path.join(os.environ["SERVER_LINK_SHOTS"], "network-tab.png"))
        # Add a device: the QR code says how to join (the phone reads it)
        from server_link.ui import qr
        dlg = qr.AddDevice(page)
        link = qr.join_link(state.network()["code"], "Home", ["192.168.1.20"], 47820)
        self.assertTrue(link.startswith("serverlink://join?c="))
        self.assertIn("a=192.168.1.20", link)
        rows = qr.matrix(link)
        if rows is not None:  # (the qrcode module is there)
            self.assertTrue(dlg.findChildren(qr.QrWidget))
            if os.environ.get("SERVER_LINK_SHOTS"):
                dlg.show()
                APP.processEvents()
                dlg.grab().save(os.path.join(os.environ["SERVER_LINK_SHOTS"], "add-device.png"))
        dlg.close()
        w.close()


if __name__ == "__main__":
    unittest.main()
