# SPDX-License-Identifier: GPL-3.0-or-later
"""The NAS preset: three computers. On the network's side every computer is a NAS (the
admin's service makes a NAS channel between every two), but on each computer it's off until
its person turns it on. Two take part: a file put in one's NAS folder reaches the other; the
third, not taking part, gets nothing until it turns it on, then catches up."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_mirror import put, read  # noqa: E402
from test_network import Machine, wait  # noqa: E402


class NasTest(unittest.TestCase):
    def test_nas(self):
        a, b, c = Machine("na"), Machine("nb"), Machine("nc")
        try:
            for m in (a, b, c):
                m.see(*[o for o in (a, b, c) if o is not m])
            code = a.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            for m in (b, c):
                m.cli("join", code, "--host", f"127.0.0.1:{a.port}")

            def nas_channels(m):
                return [ch for ch in m.state("state.network()['plan']['channels']").values() if ch.get("nas")]
            wait(lambda: len(nas_channels(c)) == 3, 40)
            # nobody takes part yet: no NAS box anywhere
            for m in (a, b, c):
                self.assertNotIn("nas", m.state("state.setup_state()['setup']['nodes']"))
            fa, fb, fc = (os.path.join(m.home, "Server Link NAS") for m in (a, b, c))
            for m in (a, b):
                m.py("from server_link.node import nas; nas.set_here(True)")
            wait(lambda: "nas" in a.state("state.setup_state()['setup']['nodes']"), 30)
            # each sees that the other takes part, and wires only that one
            wait(lambda: len([n for n in a.state("state.setup_state()['setup']['nodes']") if n.startswith("nas-in-")]) == 1, 40)
            put(os.path.join(fa, "photos", "beach.txt"), "sand")
            wait(lambda: read(os.path.join(fb, "photos", "beach.txt")) == "sand", 60)
            self.assertFalse(os.path.exists(fc))
            # the third turns it on: it catches up
            c.py("from server_link.node import nas; nas.set_here(True)")
            wait(lambda: read(os.path.join(fc, "photos", "beach.txt")) == "sand", 120)
        finally:
            for m in (a, b, c):
                m.stop()


if __name__ == "__main__":
    unittest.main()
