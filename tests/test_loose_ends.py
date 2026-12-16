# SPDX-License-Identifier: GPL-3.0-or-later
"""A channel end that isn't connected yet is a loose wire end sticking out of its machine's dot
(no "Not connected yet" box). Pulling the loose ring onto another machine connects it."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="server-link-loose-")

from PyQt6.QtCore import QPoint  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402
from PyQt6.QtCore import Qt  # noqa: E402

APP = QApplication.instance() or QApplication([])


def plan():
    return {"members": {"A": {"name": "Matej-PC", "kind": "pc", "x": 0, "y": 0},
                        "B": {"name": "Server", "kind": "server", "x": 600, "y": 0}},
            "channels": {"c1": {"type": "text", "a": "A", "b": ""},
                         "c2": {"type": "files", "a": "", "b": "B"},
                         "c3": {"type": "video", "a": "", "b": ""}}}


class LooseEndsTest(unittest.TestCase):
    def setUp(self):
        from server_link.ui import network_view
        self.nv = network_view
        self.calls = []
        self.saved = network_view.admin.set_channel
        network_view.admin.set_channel = lambda cid, **kw: self.calls.append((cid, kw))
        self.v = network_view.NetworkView()
        self.v.resize(1200, 700)
        self.v.show()
        self.v.load(plan(), {"A": {"online": True}, "B": {"online": True}}, "A", True)
        APP.processEvents()

    def tearDown(self):
        self.nv.admin.set_channel = self.saved
        self.v.close()

    def test_no_extra_box(self):
        self.assertEqual(set(self.v.boxes), {"A", "B"})
        self.assertEqual(set(self.v.wires), {"c1", "c2"})
        self.assertEqual(self.v.wires["c1"].loose(), "dst")
        self.assertEqual(self.v.wires["c2"].loose(), "src")
        rows = [p.label for p in self.v.boxes["A"].ports]
        self.assertTrue(any("not connected yet" in r for r in rows), rows)

    def drag(self, start, box):
        s = self.v.mapFromScene(start)
        e = self.v.mapFromScene(self.v.boxes[box].sceneBoundingRect().center())
        vp = self.v.viewport()
        QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, s)
        QTest.mouseMove(vp, QPoint((s.x() + e.x()) // 2, (s.y() + e.y()) // 2))
        QTest.mouseMove(vp, e)
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, e)

    def test_pull_loose_ring(self):
        a, b = self.v.wires["c1"].ends()
        self.drag(b, "B")
        self.assertEqual(self.calls, [("c1", {"b": "B"})])

    def test_pull_loose_ring_back(self):
        a, b = self.v.wires["c2"].ends()
        self.drag(a, "A")
        self.assertEqual(self.calls, [("c2", {"a": "A"})])

    def test_drag_from_dot(self):
        a, b = self.v.wires["c1"].ends()
        self.drag(a, "B")
        self.assertEqual(self.calls, [("c1", {"b": "B"})])


if __name__ == "__main__":
    unittest.main()
