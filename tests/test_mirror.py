# SPDX-License-Identifier: GPL-3.0-or-later
"""The Mirror folder box (RAID 1 over the network): two computers keep one folder the same
through a two-way files channel. Files on each side reach the other (in subfolders too),
the newest copy wins, a computer that was off catches up when it's back, and a deleted
file is deleted on the other side too (kept in its deleted folder)."""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402


def put(path, text, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if mtime:
        os.utime(path, (mtime, mtime))


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


class MirrorTest(unittest.TestCase):
    def test_mirror(self):
        a, b = Machine("ra"), Machine("rb")
        try:
            a.see(b)
            b.see(a)
            time.sleep(1)
            code = a.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            b.cli("join", code, "--host", f"127.0.0.1:{a.port}")
            cid = a.cli("channel", "files", "Ra", "Rb", "both=yes", "name=Backup").stdout.strip()
            fa, fb = os.path.join(a.home, "Photos"), os.path.join(b.home, "Photos")
            put(os.path.join(fa, "x.txt"), "x from a", time.time() - 100)
            put(os.path.join(fa, "trip", "y.txt"), "y from a")
            put(os.path.join(fb, "b.txt"), "b from b")
            for m, folder in ((a, fa), (b, fb)):
                wait(lambda m=m: cid in m.state("state.my_channels()"), 30)
                m.write("mirror.json", {"nodes": {
                    "m": {"type": "mirror", "x": 0, "y": 0, "props": {"folder": folder, "every": "3"}},
                    "o": {"type": "channel-out", "x": 0, "y": 0, "props": {"channel": cid}},
                    "i": {"type": "channel-in", "x": 0, "y": 0, "props": {"channel": cid}}},
                    "links": [["m", "o", 0, 0], ["i", "m", 0, 0]]})
                m.cli("setup", os.path.join(m.home, "mirror.json"))
            # both sides end up with everything
            wait(lambda: read(os.path.join(fb, "x.txt")) == "x from a" and
                 read(os.path.join(fb, "trip", "y.txt")) == "y from a" and
                 read(os.path.join(fa, "b.txt")) == "b from b", 60)
            # a change on b (newer) reaches a
            put(os.path.join(fb, "x.txt"), "x changed on b")
            wait(lambda: read(os.path.join(fa, "x.txt")) == "x changed on b", 40)
            time.sleep(3)
            self.assertEqual(read(os.path.join(fb, "x.txt")), "x changed on b")  # (no echo back)
            # b is off while a gets a new file; b catches up when it's back
            b.stop()
            put(os.path.join(fa, "while-off.txt"), "new while b was off")
            time.sleep(4)
            b.start()
            wait(lambda: read(os.path.join(fb, "while-off.txt")) == "new while b was off", 60)
            # deleting on one side deletes it on the other too, into its deleted folder
            os.remove(os.path.join(fa, "b.txt"))
            wait(lambda: read(os.path.join(fb, "b.txt")) is None, 40)
            self.assertEqual(read(os.path.join(fb, ".server-link-deleted", "b.txt")), "b from b")
            time.sleep(5)
            self.assertIsNone(read(os.path.join(fa, "b.txt")))  # (and it doesn't come back)
        finally:
            a.stop()
            b.stop()


if __name__ == "__main__":
    unittest.main()
