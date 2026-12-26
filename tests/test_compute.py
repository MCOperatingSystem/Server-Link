# SPDX-License-Identifier: GPL-3.0-or-later
"""Chipping in with compute: how much a computer gives, who gets at a machine, how a person's hands
are noticed, and the way through the network to a computer's machines. (tests/e2e_machines.py makes
a real one.)"""

import io
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402

from server_link.node import compute  # noqa: E402
from server_link.vm import rfb, worker  # noqa: E402


class ShareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name, "XDG_DATA_HOME": tmp.name, "XDG_CONFIG_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.computer(16, 32)

    def computer(self, threads, ram, free=None):
        for what, value in (("total_cores", threads), ("memory", (ram, free or ram)), ("cannot", None), ("disk_free", 500)):
            p = mock.patch.object(compute, what, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def machine(self, mid, **cfg):
        os.makedirs(worker.folder(mid))
        with open(os.path.join(worker.folder(mid), "machine.json"), "w") as f:
            json.dump({"name": mid, "slot": "", "state": "on", "cores": 4, "ram_gb": 4, "owner": "me", **cfg}, f)

    def test_from_two_cores_to_half(self):
        self.assertTrue(compute.undecided())
        self.assertEqual(compute.cores(), 0)
        for said, given in ((1, 2), (2, 2), (5, 5), (8, 8), (16, 8)):
            compute.decide(said)
            self.assertEqual(compute.cores(), given)
        self.assertEqual(compute.percent(2), 12)
        compute.decide(0)
        self.assertEqual(compute.cores(), 0)
        self.assertFalse(compute.undecided())     # a no isn't asked about again
        compute.decide(2)
        self.computer(4, 16)
        self.assertEqual((compute.LEAST, compute.most()), (2, 2))

    def test_never_more_than_it_gives(self):
        compute.decide(6)
        self.assertIsNone(compute.full(6))
        self.machine("aa")
        self.assertEqual(compute.free(), 2)
        self.assertIn("in use", compute.full(4))
        self.machine("bb", state="off")           # one that's off holds nothing
        self.machine("cc", slot="other", cores=2)  # one of another network of this computer does
        self.assertEqual(compute.free(), 0)

    def test_half_the_memory(self):
        self.computer(16, 8)
        compute.decide(8)
        self.assertEqual(compute.ram_each(), 3)
        self.assertIsNone(compute.full())
        self.machine("aa", ram_gb=3)
        self.assertIn("memory", compute.full())
        self.computer(16, 32, free=3)
        self.assertIn("memory", compute.full())

    def test_who_gets_at_a_machine(self):
        with mock.patch.object(compute.state, "network", return_value={"plan": {"admin": "boss", "members": {"boss": {}}}}):
            me = compute.state.identity()["device"]
            self.assertEqual([compute.may(w, {"owner": "maker"}) for w in ("maker", me, "boss", "sister")],
                             [True, True, True, False])


class HandsTest(unittest.TestCase):
    def test_hands(self):
        """Watching isn't using: only clicks and keys make the agent wait."""
        hello = b"RFB 003.008\n\x01\x01"
        setup = struct.pack(">BxxxBBBBHHHBBBxxx", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0) + struct.pack(">BxHii", 2, 2, 0, -223)
        ask = struct.pack(">BBHHHH", 3, 1, 0, 0, 1280, 800)
        move, click = struct.pack(">BBHH", 5, 0, 9, 9), struct.pack(">BBHH", 5, 1, 9, 9)
        key = struct.pack(">BBxxI", 4, 1, 65)
        for data, person in ((hello + setup + ask + move + ask, False), (hello + setup + ask + click, True),
                             (hello + setup + move + key, True)):
            for step in (1, 7, 4096):
                compute._hands.clear()
                h = compute.Hands(io.BufferedReader(io.BytesIO(data)), "m")
                got = b""
                while block := h.read1(step):
                    got += block
                self.assertEqual(got, data)
                self.assertEqual("m" in compute._hands, person)


class KeysTest(unittest.TestCase):
    def test_keys(self):
        self.assertEqual([worker.char_key(c) for c in "aZ?~\n1é😀"],
                         [("a", False), ("z", True), ("slash", True), ("grave_accent", True), ("ret", False), ("1", False),
                          None, None])
        self.assertEqual([worker.key_code(k) for k in ("Ctrl", "S", "F5", "PageDown")], ["ctrl", "s", "f5", "pgdn"])
        self.assertRaises(worker.WorkerError, worker.key_code, "banana")
        self.assertRaises(worker.WorkerError, worker._at, 1280, 5, (1280, 800))

    def test_paths(self):
        self.assertEqual([worker._path(p) for p in ("", "a b", "~/Desktop", "/etc")],
                         ["/home/ai/work", "'/home/ai/work/a b'", "/home/ai/Desktop", "/etc"])


# A computer that chips in, whose machines are made of nothing (no KVM needed): commands, files and
# pictures are answered by the test itself.
FAKE = """
import os, sys, tarfile
sys.path.insert(0, {src!r})
from server_link.node import compute, daemon
from server_link.vm import worker
compute.cannot = lambda: None
worker.missing = lambda: None
compute.total_cores = lambda: 8
compute.memory = lambda: (32.0, 32.0)
compute.disk_free = lambda: 500.0
worker.limit = lambda n: None
worker.ready_system = lambda *a, **k: None
worker.new_disk = lambda system, m: open(m.p("disk.qcow2"), "w").close()
class Vm(worker.Vm):
    def running(self): return os.path.exists(self.p("running"))
    def start(self, *a, **k): open(self.p("running"), "w").close()
    def wait_ssh(self, *a, **k): pass
    def ssh(self, *a, **k): return 0, ""
    def kill(self): os.path.exists(self.p("running")) and os.remove(self.p("running"))
    stop = kill
    def job_start(self, command): self.command = command; return "ab12"
    def job(self, jid, wait=0): return {{"job": jid, "running": False, "code": 0, "out": "ran " + self.command}}
    def picture(self): return b"PNG" * 1000
    def use(self, a): self.used = a
    def put(self, tar, dest): os.replace(tar, self.p("got.tar")); open(tar, "w").close()
    def get(self, path, tar): open(tar, "wb").write(open(self.p("got.tar"), "rb").read())
worker.Vm = Vm
sys.exit(daemon.main())
"""


class FakeMachine(Machine):
    def start(self):
        import subprocess
        self.proc = subprocess.Popen([sys.executable, "-c", FAKE.format(src=self.src)], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class ComputeNetworkTest(unittest.TestCase):
    def test_through_the_network(self):
        big, laptop, sister = FakeMachine("bigone"), Machine("smallone"), Machine("sis")
        everyone = (laptop, big, sister)
        try:
            for m in everyone:
                m.see(*[o for o in everyone if o is not m])
                m.ready()
            code = laptop.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            for m in (big, sister):
                m.cli("join", code, "--host", f"127.0.0.1:{laptop.port}")

            def client(m, code):
                return json.loads(m.py("import json\nfrom server_link.node import compute\nc = compute.Client()\n"
                                       f"print(json.dumps({code}))"))

            wait(lambda: os.path.exists(os.path.join(sister.home, ".config/server-link/compute.json")))
            self.assertEqual(client(sister, "c.call('GET', '/places')"), {"places": []})
            self.assertEqual(client(sister, "c.call('GET', '/machines')"), {"places": [], "machines": []})
            with self.assertRaisesRegex(AssertionError, "No computer in the network chips in"):
                client(sister, "c.call('POST', '/machines', {})")
            # the person at the big one says yes: 3 of its 8 cores
            big.py("from server_link.node import state; state.save_settings({'compute': 3})")
            wait(lambda: [p["cores"] for p in client(sister, "c.call('GET', '/machines')['places']")] == [3], 60)
            m = client(sister, "c.call('POST', '/machines', {'name': 'Try it', 'cores': 9})")
            self.assertEqual((m["name"], m["cores"], m["place"]), ("Try it", 3, big.device))
            mine = lambda who: client(who, "c.call('GET', '/machines')['machines']")  # noqa: E731
            wait(lambda: mine(sister)[0]["state"] == "on")
            on = f"/on/{big.device}/compute/{m['id']}"
            self.assertEqual(client(sister, f"c.call('POST', '{on}/run', {{'command': 'make', 'wait': 5}})")["out"], "ran make")
            self.assertEqual(client(sister, f"len(c.request('GET', '{on}/picture')[1].read())"), 3000)
            client(sister, f"c.call('POST', '{on}/use', {{'do': 'click', 'x': 1, 'y': 1}})")
            # a folder there and back again
            src = os.path.join(sister.home, "things")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w") as f:
                f.write("hello" * 100000)
            client(sister, f"c.put('{big.device}', '{m['id']}', [{src!r}], '~/Desktop')")
            back = client(sister, f"c.get('{big.device}', '{m['id']}', '~/Desktop/things', {sister.home!r})")
            self.assertEqual(os.path.basename(back), "things (2)")
            with open(os.path.join(back, "a.txt")) as f:
                self.assertEqual(len(f.read()), 500000)
            # the admin and the computer it runs on see it too; nothing is left for a second one
            self.assertEqual([len(mine(laptop)), len(mine(big))], [1, 1])
            with self.assertRaisesRegex(AssertionError, "cores this computer gives are in use"):
                client(laptop, "c.call('POST', '/machines', {})")
            # one made by the admin isn't the sister's
            client(sister, f"c.call('POST', '{on}/off', {{}})")
            wait(lambda: mine(sister)[0]["state"] == "off")
            other = client(laptop, "c.call('POST', '/machines', {'cores': 2})")
            self.assertEqual([x["id"] for x in mine(sister)], [m["id"]])
            with self.assertRaisesRegex(AssertionError, "isn't there"):
                client(sister, f"c.call('GET', '/on/{big.device}/compute/{other['id']}')")
            # a no takes effect at once: what runs is switched off, and stays there
            wait(lambda: len([x for x in mine(big) if x["state"] == "on"]) == 1)
            big.py("from server_link.node import state; state.save_settings({'compute': 0})")
            wait(lambda: all(x["state"] == "off" for x in mine(big)))
            client(sister, f"c.call('POST', '{on}/delete', {{}})")
            wait(lambda: not mine(sister))
            # nobody without the token
            with self.assertRaisesRegex(AssertionError, "token"):
                client(sister, "[setattr(c, 'token', 'x'), c.call('GET', '/machines')]")
        finally:
            for m in everyone:
                m.stop()


class ZlibTest(unittest.TestCase):
    def test_packed_pictures(self):
        import socket
        import threading
        import zlib
        ours, theirs = socket.socketpair()
        pixels = bytes(range(256)) * 16           # 32 x 32

        def server():
            f = theirs.makefile("rwb")
            f.write(b"RFB 003.008\n\x01\x01" + bytes(4) + struct.pack(">HH", 32, 32) + bytes(16) + struct.pack(">I", 1) + b"m")
            f.flush()
            f.read(12 + 1 + 1 + 20)
            _, n = struct.unpack(">BxH", f.read(4))
            self.assertIn(6, struct.unpack(f">{n}i", f.read(4 * n)))
            z = zlib.compressobj()
            for _ in range(2):                    # one stream over all pictures, as QEMU does it
                f.read(10)
                data = z.compress(pixels) + z.flush(zlib.Z_SYNC_FLUSH)
                f.write(b"\0\0\0\x01" + struct.pack(">HHHHi", 0, 0, 32, 32, 6) + struct.pack(">I", len(data)) + data)
                f.flush()
        threading.Thread(target=server, daemon=True).start()
        s = rfb.Screen(sock=ours, small=True)
        for _ in range(2):
            s.update()
            self.assertEqual(s.frame(), (32, 32, pixels))


if __name__ == "__main__":
    unittest.main()
