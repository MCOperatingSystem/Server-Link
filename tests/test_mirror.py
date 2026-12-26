# SPDX-License-Identifier: GPL-3.0-or-later
"""The Mirror folder box (RAID 1 over the network): two computers keep one folder the same
through a two-way files channel. Files on each side reach the other (in subfolders too),
the newest copy wins, a computer that was off catches up when it's back, and a deleted
file is deleted on the other side too (kept in its deleted folder)."""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402

from server_link.node import flow  # noqa: E402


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

    def test_space_limit_from_the_start(self):
        """A file that arrives before the folder was looked at for the first time has to fit too."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp + "/s"}):
            n = flow.MirrorNode.__new__(flow.MirrorNode)
            n.nid, n.props, n.used, n.known = "m", {"folder": tmp + "/f", "limit_gb": "0.000002"}, None, {}
            n.problem = lambda text: None
            for name, size in (("big.bin", 5000), ("small.txt", 100)):
                put(f"{tmp}/{name}", "x" * size)
                n.handle(0, {"file": f"{tmp}/{name}", "path": name})
            self.assertEqual(os.listdir(tmp + "/f"), ["small.txt"])

    def test_space_limit(self):
        """A computer with a space limit takes what fits and leaves the rest with the others."""
        a, b = Machine("la"), Machine("lb")
        try:
            a.see(b)
            b.see(a)
            time.sleep(1)
            code = a.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            b.cli("join", code, "--host", f"127.0.0.1:{a.port}")
            cid = a.cli("channel", "files", "La", "Lb", "both=yes", "name=Backup").stdout.strip()
            fa, fb = os.path.join(a.home, "Share"), os.path.join(b.home, "Share")
            put(os.path.join(fa, "small.txt"), "s" * 100)
            put(os.path.join(fa, "big.bin"), "b" * 5000)
            for m, folder, limit in ((a, fa, "0"), (b, fb, "0.000002")):  # (b: about 2 KB)
                wait(lambda m=m: cid in m.state("state.my_channels()"), 30)
                m.write("mirror.json", {"nodes": {
                    "m": {"type": "mirror", "x": 0, "y": 0, "props": {"folder": folder, "every": "3",
                                                                          "limit_gb": limit}},
                    "o": {"type": "channel-out", "x": 0, "y": 0, "props": {"channel": cid}},
                    "i": {"type": "channel-in", "x": 0, "y": 0, "props": {"channel": cid}}},
                    "links": [["m", "o", 0, 0], ["i", "m", 0, 0]]})
                m.cli("setup", os.path.join(m.home, "mirror.json"))
            wait(lambda: read(os.path.join(fb, "small.txt")) == "s" * 100, 60)
            time.sleep(8)
            self.assertIsNone(read(os.path.join(fb, "big.bin")))
            self.assertEqual(read(os.path.join(fa, "big.bin")), "b" * 5000)
            usage = json.loads(b.py("import json, os\nfrom server_link import paths, store\n"
                                   "print(json.dumps(store.load(os.path.join(paths.state(), 'mirror-m', 'usage.json'), {})))"))
            self.assertEqual(usage.get("used"), 100, usage)
        finally:
            a.stop()
            b.stop()


if __name__ == "__main__":
    unittest.main()
