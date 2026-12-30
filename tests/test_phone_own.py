# SPDX-License-Identifier: GPL-3.0-or-later
"""A phone (android/core) in its owner's group with a PC and a second phone: the number both screens show,
every device saying yes, files both ways, calls PC to phone, phone to PC and phone to phone, and the
phone telling the PC that it rings."""

import json
import os
import shutil
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402
from test_own import RATE, pitch, sound  # noqa: E402
from test_phone import JAR, Phone  # noqa: E402


@unittest.skipUnless(os.path.exists(JAR) and shutil.which("java"), "needs the phone's core (gradle -p android -PcoreOnly :core:fatJar)")
class PhoneOwnTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import math
        import struct
        cls.pc = Machine("ownpc", env=sound("x", 600))
        cls.pc.ready()
        code = cls.pc.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        cls.phone, cls.second = Phone("Ownphone"), Phone("Ownsecond")
        tone = b"".join(struct.pack("<h", int(4000 * math.sin(2 * math.pi * 1000 * i / RATE))) for i in range(RATE))
        for p in (cls.phone, cls.second):
            p.join(code, cls.pc)
            with open(os.path.join(p.dir, "mic"), "wb") as f:
                f.write(tone)
            p.run()
        cls.pc.see(cls.phone, cls.second)
        for a, b in ((cls.phone, cls.second), (cls.second, cls.phone)):
            a.do(f"found {cls.pc.device} 127.0.0.1 {cls.pc.port}")
            a.do(f"found {b.device} 127.0.0.1 {b.port}")
        time.sleep(2)

    @classmethod
    def tearDownClass(cls):
        for p in (cls.phone, cls.second):
            p.stop()
        cls.pc.stop()

    def ask(self, p, line, key, timeout=20):
        p.proc.stdin.write(line + "\n")
        p.proc.stdin.flush()
        return p.next(lambda e: key in e or "error" in e, timeout)

    def own(self, p):
        return self.ask(p, "own", "devices")

    def pc_state(self):
        return json.loads(self.pc.py("import json; from server_link.node import calls; print(json.dumps(calls.status()))"))

    def test_1_group_and_files(self):
        pc, phone, second = self.pc, self.phone, self.second
        asked = json.loads(pc.py("import json; from server_link.node import own; "
                                 f"print(json.dumps(own.ask({phone.device!r}, 'Alex')))"))
        e = phone.next(lambda e: e.get("event") == "own-asked")
        self.assertEqual((e["number"], e["name"]), (asked["number"], "Ownpc"))
        pc.py(f"from server_link.node import own; own.confirm({asked!r})")
        self.assertIn("error", self.ask(phone, f"own-list {pc.device} Home", "list"))
        self.assertEqual(self.own(phone)["devices"], [])
        self.ask(phone, f"own-yes {pc.device}", "ok")
        wait(lambda: self.own(phone)["devices"] == ["Ownpc"] and "My devices: Ownphone" in pc.cli("own").stdout)
        self.assertEqual(self.own(phone)["owner"], "Alex")

        # the second phone, added on the first one: the PC asks its own person
        n = self.ask(phone, f"own-add {second.device}", "number")["number"]
        self.assertEqual(second.next(lambda e: e.get("event") == "own-asked")["number"], n)
        self.ask(second, f"own-yes {phone.device}", "ok")
        wait(lambda: "Is this yours? Ownsecond (added on Ownphone)" in pc.cli("own").stdout, 40)
        pc.cli("own", "yes", "Ownsecond")
        wait(lambda: self.own(second)["asks"].get("Ownpc") == "", 40)
        self.ask(second, f"own-yes {pc.device}", "ok")
        wait(lambda: len(self.own(second)["devices"]) == 2 and pc.cli("own").stdout.count("My devices") == 2, 40)

        # the phone's files on the PC, and the PC's on the phone
        store = os.path.join(phone.dir, "storage")
        os.makedirs(store + "/DCIM", exist_ok=True)
        blob = os.urandom(12 << 20)
        with open(store + "/DCIM/süß&1.jpg", "wb") as f:
            f.write(blob)
        dev = f"from server_link.node import ownfiles; d = ownfiles.Device({phone.device!r}); "
        self.assertIn("Phone storage", pc.py(dev + "print(d.listing())"))
        self.assertIn("süß&1.jpg", pc.py(dev + "print(d.listing('Phone storage/DCIM'))"))
        pc.py(dev + f"d.download('Phone storage/DCIM/süß&1.jpg', {pc.home + '/pic.jpg'!r}); d.upload({pc.home + '/pic.jpg'!r}, 'Phone storage/New/pic.jpg')")
        for path in (pc.home + "/pic.jpg", store + "/New/pic.jpg"):
            with open(path, "rb") as f:
                self.assertEqual(f.read(), blob)
        pc.py(dev + "d.delete('Phone storage/New/pic.jpg'); d.mkdir('Phone storage/Music')")
        self.assertFalse(os.path.exists(store + "/New/pic.jpg"))
        self.assertTrue(os.path.isdir(store + "/Music"))
        self.assertIn("can't be used", pc.py(dev + "\ntry:\n    d.listing('Phone storage/../..')\nexcept Exception as e:\n    print(e)"))
        self.assertIn("pic.jpg", self.ask(phone, f"own-list {pc.device} Home", "list")["list"])
        self.ask(phone, f"own-get {pc.device} Home/pic.jpg", "ok")
        with open(phone.dir + "/got", "rb") as f:
            self.assertEqual(f.read(), blob)
        shutil.copy(phone.dir + "/got", phone.dir + "/put")
        self.ask(phone, f"own-put {second.device} Phone storage/x/y z.bin", "ok")
        with open(second.dir + "/storage/x/y z.bin", "rb") as f:
            self.assertEqual(f.read(), blob)

    def call(self, p, state):
        return p.next(lambda e: e.get("event") == "call" and e["state"] == state, 40)

    def check_sound(self, *files):
        time.sleep(2.5)
        for path, hz in files:
            got = pitch(path)
            self.assertGreater(got[hz], 100, path)
            self.assertGreater(got[hz], 20 * got[1600 - hz], path)

    def test_2_calls(self):
        pc, phone, second = self.pc, self.phone, self.second
        heard = os.path.join(pc.home, "heard-x")
        pc.cli("call", "Ownphone")
        self.assertEqual(self.call(phone, "ringing")["name"], "Ownpc")
        wait(lambda: self.pc_state()["state"] == "ringing")
        self.ask(phone, "answer", "ok")
        self.call(phone, "active")
        wait(lambda: self.pc_state()["state"] == "active")
        self.check_sound((heard, 1000), (phone.dir + "/heard", 600))
        self.ask(phone, "hangup", "ok")
        wait(lambda: self.pc_state()["state"] == "ended")
        self.call(phone, "ended")

        self.ask(phone, f"call {pc.device}", "ok")
        wait(lambda: self.pc_state()["state"] == "ringing")
        self.call(phone, "ringing")
        pc.cli("answer")
        self.call(phone, "active")
        self.check_sound((heard, 1000), (phone.dir + "/heard", 600))
        pc.cli("hangup")
        self.call(phone, "ended")

        self.ask(phone, f"call {second.device}", "ok")
        self.call(second, "ringing")
        self.ask(second, "answer", "ok")
        self.call(phone, "active")
        self.check_sound((second.dir + "/heard", 1000), (phone.dir + "/heard", 1000))
        # one of them is gone without a word
        second.proc.kill()
        self.assertEqual(self.call(phone, "ended")["reason"], "The connection was lost.")

        # the PC can't reach the phone, but the phone reaches the PC
        pc.see()
        path = os.path.join(pc.env["XDG_STATE_HOME"], "server-link", "found.json")
        with open(path, "w") as f:
            json.dump({phone.device: {"addresses": ["127.0.0.1"], "port": 9, "seen": time.time() + 3600}}, f)
        pc.cli("call", "Ownphone")
        phone.next(lambda e: e.get("event") == "call" and e["state"] == "ringing" and not e["out"] and e["name"] == "Ownpc", 30)
        self.ask(phone, "answer", "ok")
        self.call(phone, "active")
        pc.cli("hangup")
        self.call(phone, "ended")

    def test_3_line(self):
        pc, phone = self.pc, self.phone
        pc.see(phone)
        self.ask(phone, "line ringing 0660 123", "ok")
        wait(lambda: self.pc_state().get("caller") == "Mom" and self.pc_state()["state"] == "ringing")
        self.assertEqual(self.pc_state()["number"], "0660 123")
        pc.cli("hangup")
        self.assertEqual(phone.next(lambda e: e.get("event") == "line-do")["do"], "decline")
        self.ask(phone, "line idle 0660 123", "ok")
        self.ask(phone, "line ringing 0660 124", "ok")
        wait(lambda: self.pc_state()["state"] == "ringing")
        self.ask(phone, "line active 0660 124", "ok")
        wait(lambda: self.pc_state()["reason"] == "Taken on the phone.")


if __name__ == "__main__":
    unittest.main()
