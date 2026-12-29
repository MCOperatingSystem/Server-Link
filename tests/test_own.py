# SPDX-License-Identifier: GPL-3.0-or-later
"""One person's devices: a PC, a laptop and a mini PC become a group (each says yes to each other one,
with a number to compare), reach each other's files, and somebody else's PC in the same network, even
as its admin with all its keys, stays out. Then calls between machines."""

import json
import math
import os
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402

RATE = 48000


def pitch(path, seconds=0.5):
    """How loud 600 Hz and 1000 Hz are at the end of a recording."""
    with open(path, "rb") as f:
        raw = f.read()
    n = int(RATE * seconds)
    x = struct.unpack(f"<{n}h", raw[-2 * n:]) if len(raw) >= 2 * n else ()
    out = {}
    for hz in (600, 1000):
        a = sum(v * math.cos(2 * math.pi * hz * i / RATE) for i, v in enumerate(x))
        b = sum(v * math.sin(2 * math.pi * hz * i / RATE) for i, v in enumerate(x))
        out[hz] = math.hypot(a, b) / max(len(x), 1)
    return out


def sound(name, hz):
    """A made-up microphone (a tone) and speakers (a file)."""
    return {"SERVER_LINK_CALL_MIC": f"ffmpeg -loglevel error -re -f lavfi -i sine=frequency={hz}:sample_rate={RATE} -f s16le -ac 1 -",
            "SERVER_LINK_CALL_SPEAKER": f"sh -c 'cat >> \"$HOME/heard-{name}\"'",
            "SERVER_LINK_CALL_QUIET": "1", "SERVER_LINK_CALL_NO_WINDOW": "1"}


class OwnTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dad = Machine("dadspc", env=sound("x", 1000))  # (the network's admin, someone else)
        cls.pc = Machine("mypc", env=sound("x", 600))
        cls.laptop = Machine("mylaptop", env=sound("x", 1000))
        cls.mini = Machine("mymini", env=sound("x", 600))
        cls.all = [cls.dad, cls.pc, cls.laptop, cls.mini]
        for m in cls.all:
            m.see(*[o for o in cls.all if o is not m])
        for m in cls.all:
            m.ready()
        code = cls.dad.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        for m in cls.all[1:]:
            m.cli("join", code, "--host", f"127.0.0.1:{cls.dad.port}")
        for m in cls.all:
            wait(lambda m=m: all(o.device in m.state("state.network()['plan']['members']") for o in cls.all))

    @classmethod
    def tearDownClass(cls):
        for m in cls.all:
            m.stop()

    def own(self, m, expr):
        return json.loads(m.py(f"import json\nfrom server_link.node import own, ownfiles, peers\nprint(json.dumps({expr}))"))

    def pair(self, a, b):
        """A asks B, both compare the number and say yes."""
        asked = self.own(a, f"own.ask({b.device!r}, 'Alex')")
        self.assertEqual(self.own(b, "own.asks()")[a.device]["number"], asked["number"])
        a.py(f"from server_link.node import own; own.confirm({asked!r})")
        # one yes isn't enough
        self.assertFalse(self.own(a, f"own.mutual({b.device!r})"))
        self.assertIn("first", self.refused(a, b, "own.call(D, 'GET', '/own/files/list?path=Home')"))
        b.cli("own", "yes", a.name.title())
        wait(lambda: self.own(a, f"own.mutual({b.device!r})") and self.own(b, f"own.mutual({a.device!r})"))

    def refused(self, a, b, code):
        return a.py(f"from server_link.node import own, ownfiles, peers, nasfiles\nD = {b.device!r}\ntry:\n    {code}\n    print('allowed')\n"
                    "except (peers.PeerError, nasfiles.NasError) as e:\n    print(e)")

    def test_1_group_and_files(self):
        pc, laptop, mini, dad = self.pc, self.laptop, self.mini, self.dad
        self.assertIn("isn't one of your devices", self.refused(pc, laptop, "own.call(D, 'GET', '/own/files/list?path=Home')"))
        self.pair(pc, laptop)
        self.assertEqual(self.own(laptop, "own.owner()"), "Alex")
        # a third one: the laptop hears about it from the PC, and still asks its own person (and so does the mini PC)
        self.pair(pc, mini)
        wait(lambda: mini.device in self.own(laptop, "own.asks()") and laptop.device in self.own(mini, "own.asks()"), 40)
        self.assertNotIn(mini.device, self.own(laptop, "own.devices()"))
        laptop.cli("own", "yes", "Mymini")
        self.assertIn("first", self.refused(laptop, mini, "own.call(D, 'GET', '/own/files/list?path=Home')"))
        mini.cli("own", "yes", "Mylaptop")
        wait(lambda: len(self.own(laptop, "own.devices()")) == 2 and len(self.own(mini, "own.devices()")) == 2, 40)
        self.assertEqual(self.own(pc, "own.asks()"), {})

        # files, both ways, a big one too
        os.makedirs(os.path.join(mini.home, "Documents"))
        with open(os.path.join(mini.home, "Documents", "tax ä&?.txt"), "w") as f:
            f.write("2026")
        got = self.own(laptop, f"ownfiles.Device({mini.device!r}).listing('Home/Documents')")
        self.assertEqual([e["name"] for e in got["entries"]], ["tax ä&?.txt"])
        self.assertIn("Home", [e["name"] for e in self.own(laptop, f"ownfiles.Device({mini.device!r}).listing()")["entries"]])
        dest = os.path.join(laptop.home, "tax.txt")
        laptop.py(f"from server_link.node import ownfiles; ownfiles.Device({mini.device!r}).download('Home/Documents/tax ä&?.txt', {dest!r})")
        with open(dest) as f:
            self.assertEqual(f.read(), "2026")
        big = os.path.join(laptop.home, "big.bin")
        with open(big, "wb") as f:
            f.write(os.urandom(30 << 20))
        laptop.py(f"from server_link.node import ownfiles; ownfiles.Device({mini.device!r}).upload({big!r}, 'Home/new/big.bin')")
        with open(big, "rb") as a, open(os.path.join(mini.home, "new", "big.bin"), "rb") as b:
            self.assertEqual(a.read(), b.read())
        laptop.py(f"from server_link.node import ownfiles; ownfiles.Device({mini.device!r}).delete('Home/new/big.bin')")
        self.assertFalse(os.path.exists(os.path.join(mini.home, "new", "big.bin")))
        self.assertTrue(os.path.exists(os.path.join(mini.home, ".local/share/Trash/files/big.bin")))
        for path in ("Home/.local/state/server-link", "Whole computer" + mini.home + "/.local/state/server-link/own.json", "Home/../.."):
            self.assertNotIn("allowed", self.refused(laptop, mini, f"ownfiles.Device(D).listing({path!r})"))
        self.assertIn("Server Link", self.refused(laptop, mini, "ownfiles.Device(D).delete('Home/.local')"))

        # the admin: not his devices, and his keys don't help him to pass for one
        self.assertIn("isn't one of your", self.refused(dad, mini, "ownfiles.Device(D).listing('Home')"))
        forged = dad.py(f"""
import http.client, json, ssl, tempfile
from server_link import crypto
from server_link.node import state
import cryptography.x509 as x509
from cryptography.hazmat.primitives import hashes
net, key = state.network(), crypto.new_key()
ca = x509.load_pem_x509_certificate(net['ca'].encode())
old = x509.load_pem_x509_certificate(net['cert'].encode())
b = x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, {laptop.device!r})])).issuer_name(ca.subject)
b = b.public_key(key.public_key()).serial_number(7).not_valid_before(old.not_valid_before_utc).not_valid_after(old.not_valid_after_utc)
for e in old.extensions:
    b = b.add_extension(e.value, e.critical)
cert = b.sign(crypto.load_key(net['ca_key']), hashes.SHA256())
d = tempfile.mkdtemp()
c = ssl.create_default_context(cadata=net['ca']); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE
open(d+'/c','w').write(crypto.cert_pem(cert)); open(d+'/k','w').write(crypto.key_pem(key)); c.load_cert_chain(d+'/c', d+'/k')
for path in ('/net/state', '/own/state'):
    h = http.client.HTTPSConnection('127.0.0.1', {mini.port}, context=c)
    h.request('GET', path); print(h.getresponse().status)
""").split()
        self.assertEqual(forged, ["401", "401"])

        # taken out on the PC: out everywhere, at once
        pc.cli("own", "remove", "Mylaptop")
        wait(lambda: self.own(mini, "own.devices()") == [pc.device] and self.own(laptop, "own.devices()") == [], 30)
        self.assertNotIn("allowed", self.refused(laptop, mini, "ownfiles.Device(D).listing('Home')"))
        # adding it again works
        self.pair(pc, laptop)

    def call_state(self, m):
        return json.loads(m.py("import json; from server_link.node import calls; print(json.dumps(calls.status()))"))

    def test_2_calls(self):
        pc, laptop, dad = self.pc, self.laptop, self.dad
        for m in (pc, laptop):
            open(os.path.join(m.home, "heard-x"), "w").close()
        pc.cli("call", "Mylaptop")
        wait(lambda: self.call_state(laptop).get("state") == "ringing" and self.call_state(pc)["state"] == "ringing")
        self.assertEqual(self.call_state(laptop)["name"], "Mypc")
        self.assertIn("in another call", self.call_end(dad, "Mylaptop"))
        laptop.cli("answer")
        wait(lambda: self.call_state(pc)["state"] == "active")
        time.sleep(3)
        there, here = pitch(os.path.join(laptop.home, "heard-x")), pitch(os.path.join(pc.home, "heard-x"))
        self.assertGreater(there[600], 100)
        self.assertGreater(there[600], 20 * there[1000])
        self.assertGreater(here[1000], 20 * here[600])
        size = os.path.getsize(os.path.join(laptop.home, "heard-x"))
        time.sleep(2)
        got = (os.path.getsize(os.path.join(laptop.home, "heard-x")) - size) / 2 / RATE
        self.assertTrue(1.4 < got < 3.5, got)  # (all of the sound, nothing twice)
        laptop.cli("hangup")
        wait(lambda: self.call_state(pc)["state"] == "ended")

        # says no; calls each other at the same time; the one called can't be reached but reaches the caller
        dad.cli("call", "Mypc")
        wait(lambda: self.call_state(pc)["state"] == "ringing")
        pc.cli("hangup")
        wait(lambda: "can't talk" in self.call_state(dad)["reason"])
        pc.see(dad)
        pc.cli("call", "Mylaptop")
        wait(lambda: self.call_state(laptop)["state"] == "ringing", 30)
        laptop.cli("answer")
        wait(lambda: self.call_state(pc)["state"] == "active")
        # one side is gone without a word
        laptop.proc.kill()
        wait(lambda: self.call_state(pc)["state"] == "ended", 30)
        laptop.proc.wait()
        laptop.start()
        laptop.ready()
        pc.see(dad, laptop, self.mini)
        laptop.cli("own")
        import threading
        t = [threading.Thread(target=a.cli, args=("call", b)) for a, b in ((pc, "Dadspc"), (dad, "Mypc"))]
        [x.start() for x in t]
        [x.join() for x in t]
        wait(lambda: self.call_state(pc)["state"] == "active" and self.call_state(dad)["state"] == "active")
        dad.cli("hangup")
        wait(lambda: self.call_state(pc)["state"] == "ended")
        pc.py("from server_link.node import state; state.save_settings({'calls': False})")
        self.assertIn("doesn't take calls", self.call_end(dad, "Mypc"))

    def call_end(self, m, name):
        m.cli("call", name)
        wait(lambda: self.call_state(m).get("state") == "ended")
        return self.call_state(m)["reason"]


if __name__ == "__main__":
    unittest.main()
