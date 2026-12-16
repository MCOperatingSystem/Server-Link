# SPDX-License-Identifier: GPL-3.0-or-later
"""Joining with the code while the admin's computer is off: the admin's service keeps free
places (locked with the code) in the plan; a machine with the code takes one through any
member; nobody shows the free places; the admin, back on, names the place after the machine
and makes a new free place. A wrong code opens nothing."""

import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402


def found(m, *others):
    path = os.path.join(m.env["XDG_STATE_HOME"], "server-link", "found.json")
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    for o in others:
        data[o.device] = {"addresses": ["127.0.0.1"], "port": o.port, "seen": time.time() + 3600}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f)


class SparesTest(unittest.TestCase):
    def test_join_while_admin_off(self):
        a, b, c = Machine("sa"), Machine("sb"), Machine("sc")
        try:
            code = a.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            b.cli("join", code, "--host", f"127.0.0.1:{a.port}")
            found(a, b)
            found(b, a)
            spares = lambda m: m.state("state.network()['plan']['network'].get('spares', [])")  # noqa: E731
            wait(lambda: len(spares(a)) == 3, 60)
            wait(lambda: len(spares(b)) == 3, 40)
            self.assertNotIn("Free place", a.cli("status").stdout)  # (shown nowhere)
            a.stop()  # the admin's computer is off
            r = c.cli("join-member", "ABCDE-FGHJK", f"127.0.0.1:{b.port}", ok=False)
            self.assertIn("isn't right", r.stderr)
            c.cli("join-member", code, f"127.0.0.1:{b.port}")
            c.device = c.py("from server_link.node import state; print(state.identity()['device'])").strip()
            self.assertIn(c.device, [s["device"] for s in spares(b)])
            self.assertIn("Home", c.cli("status").stdout)
            found(c, b)
            found(b, c)
            # b sees it by the name it gave (it says so in /net/state)
            wait(lambda: "Sc" in b.cli("status").stdout, 40)
            # the admin is back: the place gets the machine's name, and a new free place is made
            a.start()
            found(a, b, c)
            found(c, a, b)
            wait(lambda: not a.state(f"state.network()['plan']['members']['{c.device}'].get('spare', False)"), 60)
            self.assertEqual(a.state(f"state.network()['plan']['members']['{c.device}']['name']"), "Sc")
            wait(lambda: len(spares(a)) == 3 and c.device not in [s["device"] for s in spares(a)], 40)
        finally:
            for m in (a, b, c):
                try:
                    m.stop()
                except Exception:  # noqa: BLE001
                    pass

    def test_phone_takes_a_place(self):
        from test_phone import JAR, Phone
        import shutil
        import subprocess
        if not (os.path.exists(JAR) and shutil.which("java")):
            self.skipTest("the phone's core isn't built")
        a, b = Machine("ta"), Machine("tb")
        phone = Phone("Place-phone")
        try:
            code = a.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            b.cli("join", code, "--host", f"127.0.0.1:{a.port}")
            found(a, b)
            found(b, a)
            wait(lambda: len(b.state("state.network()['plan']['network'].get('spares', [])")) == 3, 60)
            a.stop()
            r = subprocess.run(["java", "-jar", JAR, phone.dir, "join-member", code, f"127.0.0.1:{b.port}", "Kid's phone"],
                               capture_output=True, text=True, timeout=120)
            got = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertEqual(got.get("joined"), "Home", got)
            phone.run()
            phone.do(f"found {b.device} 127.0.0.1 {b.port}")
            b.see_phone = None
            path = os.path.join(b.env["XDG_STATE_HOME"], "server-link", "found.json")
            with open(path) as f:
                data = json.load(f)
            data[phone.device] = {"addresses": ["127.0.0.1"], "port": phone.port, "seen": time.time() + 3600}
            with open(path, "w") as f:
                json.dump(data, f)
            wait(lambda: "Kid's phone" in b.cli("status").stdout, 40)
            # the phone and the computer chat at once (Messenger channels were made with the place)
            wait(lambda: b.device in phone.do("status")["contacts"], 40)
        finally:
            phone.stop()
            for m in (a, b):
                try:
                    m.stop()
                except Exception:  # noqa: BLE001
                    pass


if __name__ == "__main__":
    unittest.main()
