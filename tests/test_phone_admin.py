# SPDX-License-Identifier: GPL-3.0-or-later
"""A phone as the network's admin (android/core, Kotlin) with two computers running the
Python service: the phone makes the network, a computer joins with the phone's code, Messenger
channels appear, the phone makes the computer an admin too (it gets the keys and code), a
second computer joins through that computer and the phone takes the change, the phone adds a
channel and takes a machine out, then takes the computer's admin away (new code)."""

import json
import os
import shutil
import subprocess
import unittest

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402
from test_phone import JAR, Phone  # noqa: E402


@unittest.skipUnless(os.path.exists(JAR) and shutil.which("java"), "the phone's core isn't built")
class PhoneAdminTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.me = Machine("pa-me")
        cls.sister = Machine("pa-sister")
        cls.phone = Phone("Admin-phone")
        cls.all = [cls.me, cls.sister]

    @classmethod
    def tearDownClass(cls):
        cls.phone.stop()
        for m in cls.all:
            m.stop()

    def plan(self):
        return self.phone.do("status")["plan"]

    def test_phone_admin(self):
        me, sister, phone = self.me, self.sister, self.phone
        r = subprocess.run(["java", "-jar", JAR, phone.dir, "create", "Phone home", "Dad's phone"],
                           capture_output=True, text=True, timeout=60)
        made = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(made.get("created"), "Phone home", made)
        code = made["code"]
        phone.run()

        # a computer joins with the phone's code, at the phone
        bad = me.cli("join", "ABCDE-FGHJK", "--host", f"127.0.0.1:{phone.port}", ok=False)
        self.assertIn("isn't right", bad.stdout + bad.stderr)
        me.cli("join", code, "--host", f"127.0.0.1:{phone.port}")
        me.see(phone, sister)
        phone.do(f"found {me.device} 127.0.0.1 {me.port}")
        self.assertIn(me.device, self.plan()["members"])
        self.assertEqual(me.state("state.network()['plan']['admin']"), phone.device)

        # Messenger is on from the start: the phone adds the pair's channels by itself
        wait(lambda: me.device in phone.do("status")["contacts"], timeout=40)
        wait(lambda: len([c for c in me.state("state.network()['plan']['channels']").values()
                          if c.get("messenger")]) == 2, timeout=40)
        cid = phone.do("status")["contacts"][me.device]["text"]
        wait(lambda: phone.do(f"send {cid} hi from the admin phone", want="how").get("how") == "sent", timeout=40)

        # the phone makes the computer an admin too: it gets the network's keys and code
        self.assertTrue(phone.do(f"admin {me.device} on").get("ok"))
        wait(lambda: me.state("state.has_code()"), timeout=40)

        # the second computer joins through that computer; the phone takes its signed change
        sister.see(me, phone)
        sister.cli("join", code, "--host", f"127.0.0.1:{me.port}")
        wait(lambda: sister.device in self.plan()["members"], timeout=40)

        # the phone adds a channel between the two computers; both get it
        ch = phone.do(f"channel files {me.device} {sister.device} both")["channel"]
        wait(lambda: ch in sister.state("(state.network() or {}).get('plan', {}).get('channels', {})"), timeout=40)

        # the computer (an admin now) renames the network; the phone takes it
        me.py("from server_link.node import admin; admin.rename_network('Our home')")
        wait(lambda: self.plan()["network"]["name"] == "Our home", timeout=40)

        # the phone takes the second computer out
        self.assertTrue(phone.do(f"remove {sister.device}").get("ok"))
        wait(lambda: sister.state("state.network() is None"), timeout=40)

        # and the computer's admin away: a new code, and its keys go
        old = phone.do("code")["code"]
        self.assertTrue(phone.do(f"admin {me.device} off").get("ok"))
        self.assertNotEqual(phone.do("code")["code"], old)
        wait(lambda: not me.state("state.is_admin()"), timeout=40)
        self.assertFalse(me.state("bool(state.network().get('ca_key'))"))


if __name__ == "__main__":
    unittest.main()
