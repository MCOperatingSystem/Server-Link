# SPDX-License-Identifier: GPL-3.0-or-later
"""Sharing a computer between its networks: the shares are what each is sure to get, and
what one leaves unused goes to the others (network speed and NAS space here; compute is
the kernel's cgroup weights)."""

import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="server-link-share-")

from server_link import paths, store  # noqa: E402
from server_link.node import share  # noqa: E402

GB = 1024 ** 3


class ShareTest(unittest.TestCase):
    def setUp(self):
        paths.set_slot("")
        self.two = share.new_slot()
        share.set_weight("", "net", 60)
        share.set_weight(self.two, "net", 40)
        share.set_weight("", "nas", 60)
        share.set_weight(self.two, "nas", 40)

    def tearDown(self):
        paths.set_slot("")
        share.remove_slot(self.two)
        import shutil
        shutil.rmtree(paths.slot_folder(self.two), ignore_errors=True)

    def test_fractions(self):
        f = share.fractions("net")
        self.assertAlmostEqual(f[""], 0.6)
        self.assertAlmostEqual(f[self.two], 0.4)
        self.assertEqual(share.find_slot("first"), "")
        self.assertEqual(share.find_slot(self.two), self.two)

    def busy(self, slot, rate):
        d = os.path.join(paths.state_root(), "sending")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{slot or 'first'}.json"), "w") as f:
            json.dump({"t": time.time(), "rate": rate}, f)

    def test_speed(self):
        t = share.Throttle()
        paths.set_slot(self.two)
        self.assertIsNone(t.allowed(time.time()))  # (alone: as fast as it can)
        self.busy("", 80e6)  # (the other one sends 80 MB/s, more than its 60%)
        t.window = [(time.time(), 2 * 40e6)]  # (this one 40 MB/s)
        t.others = ({}, 0)
        allowed = t.allowed(time.time())
        self.assertAlmostEqual(allowed / 120e6, 0.4 * 1.1, places=2)  # (its 40% while both are busy)
        self.busy("", 10e6)  # (the other one needs little now: this one gets the rest)
        t.others = ({}, 0)
        t.window = [(time.time(), 2 * 60e6)]
        self.assertGreater(t.allowed(time.time()), 60e6)

    def test_nas(self):
        share.set_nas_total_gb(100)
        for s in ("", self.two):
            store.save(os.path.join(paths.slot_folder(s), "settings.json"), {"nas": True})
        usage = os.path.join(paths.slot_folder(""), "mirror-nas", "usage.json")
        store.save(usage, {"used": 10 * GB})
        paths.set_slot(self.two)
        self.assertEqual(share.nas_limit_bytes(0), 40 * GB)  # (the first network's share is kept for it)
        store.save(usage, {"used": 80 * GB})  # (the first one uses more than its share)
        self.assertEqual(share.nas_limit_bytes(0), 40 * GB)  # (this one still gets its own share)
        self.assertEqual(share.nas_limit_bytes(5 * GB), 5 * GB)  # (and its own limit holds)
        paths.set_slot("")
        store.save(os.path.join(paths.slot_folder(self.two), "mirror-nas", "usage.json"), {"used": 1 * GB})
        self.assertEqual(share.nas_limit_bytes(0), 60 * GB)  # (the other's share stays kept for it)
        store.save(os.path.join(paths.slot_folder(self.two), "settings.json"), {"nas": False})
        self.assertEqual(share.nas_limit_bytes(0), 100 * GB)  # (no NAS there: all of it)


if __name__ == "__main__":
    unittest.main()
