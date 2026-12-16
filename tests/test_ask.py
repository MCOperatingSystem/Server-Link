# SPDX-License-Identifier: GPL-3.0-or-later
"""Asking to join without the network code: the admin sees who asks and the same number as
the machine asking, then allows it (it's in) or says no (it isn't)."""

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402


class AskTest(unittest.TestCase):
    def test_ask(self):
        a, b, c = Machine("aa"), Machine("ab"), Machine("ac")
        procs = []
        try:
            a.cli("create", "Home")

            def ask(m):
                p = subprocess.Popen([sys.executable, os.path.join(m.src, "server-link"), "ask", "--host",
                                      f"127.0.0.1:{a.port}"], env=m.env, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
                procs.append(p)
                return p
            pb = ask(b)
            first = pb.stdout.readline()
            self.assertIn("Home", first)
            number = first.split("number ")[1].strip(" .\n")
            wait(lambda: "Ab" in a.cli("asks").stdout, 20)
            listed = a.cli("asks").stdout
            self.assertIn(number, listed)  # (the same number on both screens)
            a.cli("allow", "Ab")
            out, err = pb.communicate(timeout=30)
            self.assertEqual(pb.returncode, 0, err)
            self.assertIn("Joined", out)
            self.assertIn("Ab", a.cli("status").stdout)
            self.assertIn("Home", b.cli("status").stdout)
            # no
            pc = ask(c)
            pc.stdout.readline()
            wait(lambda: "Ac" in a.cli("asks").stdout, 20)
            a.cli("deny", "Ac")
            out, err = pc.communicate(timeout=30)
            self.assertNotEqual(pc.returncode, 0)
            self.assertIn("said no", err)
            self.assertNotIn("Ac", a.cli("status").stdout)
            # only an admin can be asked
            r = c.cli("ask", "--host", f"127.0.0.1:{b.port}", ok=False)
            self.assertIn("isn't a network's admin", r.stderr)
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
            for m in (a, b, c):
                m.stop()


if __name__ == "__main__":
    unittest.main()
