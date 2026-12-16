# SPDX-License-Identifier: GPL-3.0-or-later
"""Asking to join without the code between phones (android/core, Kotlin) and computers: a
phone asks a computer admin, which allows it; a computer asks a phone admin, which allows it.
Both sides show the same number."""

import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402
from test_phone import JAR, Phone  # noqa: E402


@unittest.skipUnless(os.path.exists(JAR) and shutil.which("java"), "the phone's core isn't built")
class PhoneAskTest(unittest.TestCase):
    def test_phone_asks_computer(self):
        me = Machine("qa-me")
        phone = Phone("Asking-phone")
        try:
            me.cli("create", "Home")
            p = subprocess.Popen(["java", "-jar", JAR, phone.dir, "ask", f"127.0.0.1:{me.port}", "Kid's phone"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            asked = json.loads(p.stdout.readline())
            self.assertEqual(asked.get("asked"), "Home", asked)
            wait(lambda: "Kid's phone" in me.cli("asks").stdout, 20)
            self.assertIn(asked["check"], me.cli("asks").stdout)
            me.cli("allow", "Kid's phone")
            out, _ = p.communicate(timeout=60)
            self.assertEqual(json.loads(out.strip().splitlines()[-1]).get("joined"), "Home", out)
            self.assertIn("Kid's phone", me.cli("status").stdout)
        finally:
            me.stop()

    def test_computer_asks_phone(self):
        me = Machine("qb-me")
        phone = Phone("Admin-ask-phone")
        try:
            r = subprocess.run(["java", "-jar", JAR, phone.dir, "create", "Phone home", "Mum's phone"],
                               capture_output=True, text=True, timeout=60)
            self.assertIn("created", r.stdout)
            phone.run()
            p = subprocess.Popen([sys.executable, os.path.join(me.src, "server-link"), "ask", "--host",
                                  f"127.0.0.1:{phone.port}"], env=me.env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            number = p.stdout.readline().split("number ")[1].strip(" .\n")
            wait(lambda: any(a["name"] == "Qb-Me" for a in phone.do("asks", want="asks")["asks"].values()), 20)
            self.assertIn(number, [a["check"] for a in phone.do("asks", want="asks")["asks"].values()])
            self.assertTrue(phone.do("allow Qb-Me").get("ok"))
            out, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
            self.assertIn("Phone home", me.cli("status").stdout)
        finally:
            phone.stop()
            me.stop()


if __name__ == "__main__":
    unittest.main()
