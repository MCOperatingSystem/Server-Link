# SPDX-License-Identifier: GPL-3.0-or-later
"""The node editor is controlled like Audio Nodes: wires dragged between dots (and onto a
box's body: the input that fits), a selection box, moving every picked box together,
Ctrl+click, Delete, Ctrl+A, grabbing a wire's end to move it, tidy and undo."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="server-link-editor-")

from PyQt6.QtCore import QPointF, Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])
L, NONE, CTRL = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier


class EditorTest(unittest.TestCase):
    def setUp(self):
        from server_link.ui.inside_view import InsideView
        self.v = InsideView()
        self.v.resize(1000, 700)
        self.v.show()
        self.got, self.failed = [], []
        self.v.changed.connect(self.changed)
        self.v.failed = self.failed.append

    def tearDown(self):
        self.v.close()

    def changed(self, s):
        self.got.append(s)
        self.v._key = None
        self.v.load(s, {}, {}, True)

    def load(self, nodes, links=()):
        self.v._key = None
        self.v.load({"nodes": {k: {"type": t, "x": x, "y": y, "props": {}} for k, (t, x, y) in nodes.items()},
                     "links": [list(lk) for lk in links]}, {}, {}, True)
        APP.processEvents()

    def drag(self, a, b, mods=NONE):
        vp = self.v.viewport()
        QTest.mousePress(vp, L, mods, self.v.mapFromScene(a))
        QTest.mouseMove(vp, self.v.mapFromScene(b))
        QTest.mouseRelease(vp, L, mods, self.v.mapFromScene(b))

    def test_controls(self):
        self.load({"a": ("chat", 0, 0), "b": ("folder", 400, 0), "c": ("chat", 400, 300)})
        box = self.v.boxes
        self.drag(box["a"].port_pos("o0", True), box["c"].port_pos("i0", False))
        self.assertEqual(self.got[-1]["links"], [["a", "c", 0, 0]])
        # text dropped on a folder's body: nothing fits, said plainly
        self.drag(self.v.boxes["a"].port_pos("o0", True), self.v.boxes["b"].mapToScene(QPointF(100, 30)))
        self.assertIn("can't go into", self.failed[-1])
        # a selection box picks all three; dragging one moves them all
        self.drag(QPointF(-100, -100), QPointF(900, 600))
        self.assertEqual(len(self.v.picked_all()), 3)
        p = self.v.boxes["a"].mapToScene(QPointF(50, 10))
        self.drag(p, p + QPointF(50, 40))
        self.assertEqual({k: (n["x"], n["y"]) for k, n in self.got[-1]["nodes"].items()},
                         {"a": (50, 40), "b": (450, 40), "c": (450, 340)})
        # Ctrl+click takes one out of the selection; Delete removes the rest (and their wires)
        QTest.mouseClick(self.v.viewport(), L, CTRL, self.v.mapFromScene(self.v.boxes["b"].mapToScene(QPointF(50, 10))))
        QTest.keyClick(self.v.viewport(), Qt.Key.Key_Delete)
        self.assertEqual(sorted(self.got[-1]["nodes"]), ["b"])
        self.assertEqual(self.got[-1]["links"], [])
        QTest.keyClick(self.v.viewport(), Qt.Key.Key_A, CTRL)
        self.assertEqual(self.v.picked_all(), [("box", "b")])

    def test_rewire_and_tidy(self):
        self.load({"a": ("chat", 0, 0), "c": ("chat", 400, 0), "d": ("chat", 400, 300)}, [("a", "c", 0, 0)])
        self.drag(self.v.boxes["c"].port_pos("i0", False), self.v.boxes["d"].port_pos("i0", False))
        self.assertEqual(self.got[-1]["links"], [["a", "d", 0, 0]])
        before = {k: (n["x"], n["y"]) for k, n in self.got[-1]["nodes"].items()}
        self.v.tidy()
        self.assertNotEqual({k: (n["x"], n["y"]) for k, n in self.got[-1]["nodes"].items()}, before)
        self.v.undo_tidy()
        self.assertEqual({k: (n["x"], n["y"]) for k, n in self.got[-1]["nodes"].items()}, before)
        # what a dragged text wire can go into: text things only
        titles = [e[1] for e in self.v.add_entries(QPointF(), ("a", "o0", True))]
        self.assertIn("AI", titles)
        self.assertNotIn("Folder", titles)


if __name__ == "__main__":
    unittest.main()
