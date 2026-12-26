# SPDX-License-Identifier: GPL-3.0-or-later
"""One transfer over a USB cable and Wi-Fi at the same time (bond.py), on made-up hardware: every
machine is a network namespace of Linux with its own Wi-Fi and cables, each as slow as set here.

    pc ══ thunderbolt0 (USB cable) ══ laptop ══ usb0 (USB cable) ══ phone
     └────────────── Wi-Fi ──────────────┴──────────── Wi-Fi ─────────┘

Needs root (sudo) and iproute2; skipped otherwise."""

import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import TMP, Machine, wait  # noqa: E402
from test_phone import JAR, Phone  # noqa: E402

ID = f"sl{os.getpid() % 10000}"
WIFI = {"pc": "10.77.0.1", "laptop": "10.77.0.2", "phone": "10.77.0.3"}
MB = 1000 * 1000


def ip(*args, ns=None, ok=True):
    r = subprocess.run(["ip", *(["-n", f"{ID}{ns}"] if ns else []), *args], capture_output=True, text=True)
    if ok and r.returncode:
        raise AssertionError(f"ip {args}: {r.stderr}")


def can():
    if not sys.platform.startswith("linux") or os.geteuid() != 0 or not shutil.which("ip") or not shutil.which("tc"):
        return False
    try:
        ip("netns", "add", f"{ID}try")
        ip("link", "add", f"{ID}a", "type", "veth", "peer", "name", f"{ID}b")
        ip("link", "del", f"{ID}a")
        return True
    except AssertionError:
        return False
    finally:
        ip("netns", "del", f"{ID}try", ok=False)


def slow(ns, dev, mbyte):
    subprocess.run(["tc", "-n", f"{ID}{ns}", "qdisc", "replace", "dev", dev, "root", "tbf", "rate", f"{mbyte * 8}mbit",
                    "burst", "256k", "latency", "30ms"], check=True)


def speed(ns_a, dev_a, ns_b, dev_b, mbyte):
    slow(ns_a, dev_a, mbyte)
    slow(ns_b, dev_b, mbyte)


def plug(a, dev_a, addr_a, b, dev_b, addr_b, mbyte):
    ip("link", "add", dev_a, "netns", f"{ID}{a}", "type", "veth", "peer", "name", dev_b, "netns", f"{ID}{b}")
    for ns, dev, addr in ((a, dev_a, addr_a), (b, dev_b, addr_b)):
        ip("addr", "add", addr, "dev", dev, ns=ns)
        ip("link", "set", dev, "up", ns=ns)
    speed(a, dev_a, b, dev_b, mbyte)


def cable_pc_laptop(mbyte=20):
    plug("pc", "thunderbolt0", "169.254.7.1/16", "laptop", "thunderbolt0", "169.254.7.2/16", mbyte)


def cable_laptop_phone(mbyte=20):
    plug("laptop", "usb0", "192.168.42.10/24", "phone", "usb0", "192.168.42.129/24", mbyte)


def unplug(ns, dev):
    ip("link", "del", dev, ns=ns, ok=False)


def wifi(name, mbyte):
    slow(name, "wlan0", mbyte)
    subprocess.run(["tc", "-n", f"{ID}router", "qdisc", "replace", "dev", f"to-{name}", "root", "tbf", "rate",
                    f"{mbyte * 8}mbit", "burst", "256k", "latency", "30ms"], check=True)


def make_file(path, mbyte):
    with open(path, "wb") as f:
        for _ in range(mbyte):
            f.write(os.urandom(MB))
    return digest(path)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


class NetPhone(Phone):
    """The phone's Kotlin core, in the phone's network namespace."""
    prefix = ["ip", "netns", "exec", f"{ID}phone"]

    def join(self, code, admin):
        r = subprocess.run([*self.prefix, "java", "-jar", self.jar, self.dir, "join", code,
                            f"{WIFI['laptop']}:{admin.port}", self.name], capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout.strip().splitlines()[-1])


@unittest.skipUnless(can(), "needs root and network namespaces")
class CableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ip("netns", "add", f"{ID}router")
        ip("link", "add", "br0", "type", "bridge", ns="router")
        ip("link", "set", "br0", "up", ns="router")
        for n, addr in WIFI.items():
            ip("netns", "add", f"{ID}{n}")
            ip("link", "set", "lo", "up", ns=n)
            ip("link", "add", "wlan0", "netns", f"{ID}{n}", "type", "veth", "peer", "name", f"to-{n}", "netns", f"{ID}router")
            ip("link", "set", f"to-{n}", "master", "br0", "up", ns="router")
            ip("addr", "add", f"{addr}/24", "dev", "wlan0", ns=n)
            ip("link", "set", "wlan0", "up", ns=n)
            wifi(n, 10)
        cls.log = os.path.join(TMP, "ways.log")
        cls.pc, cls.laptop = (Machine(n, prefix=["ip", "netns", "exec", f"{ID}{n}"], env={"SERVER_LINK_BOND_LOG": cls.log})
                              for n in ("pc", "laptop"))
        cls.phone = None
        cls.see(cls.pc, "laptop", cls.laptop.device, cls.laptop.port)
        cls.see(cls.laptop, "pc", cls.pc.device, cls.pc.port)
        time.sleep(3)
        cls.code = cls.laptop.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        cls.pc.cli("join", cls.code, "--host", f"{WIFI['laptop']}:{cls.laptop.port}")
        if os.path.exists(JAR) and shutil.which("java"):
            cls.phone = NetPhone()
            cls.joined = cls.phone.join(cls.code, cls.laptop)
            cls.start_phone()
            for m, n in ((cls.pc, "pc"), (cls.laptop, "laptop")):
                cls.see(m, "phone", cls.phone.device, cls.phone.port)
                cls.phone.do(f"found {m.device} {WIFI[n]} {m.port}")
        cls.laptop.py("from server_link.node import nas; nas.set_here(True)")
        wait(lambda: cls.knows(cls.pc, cls.laptop.device) and cls.knows(cls.laptop, cls.pc.device), 60)
        # (the pc hears that the laptop is a NAS at its next round)
        wait(lambda: "there" in cls.pc.py("from server_link.node import nasfiles; nasfiles.listing(''); print('there')"), 60)

    @classmethod
    def start_phone(cls):
        real = subprocess.Popen

        def inside(argv, *a, **kw):
            return real([*NetPhone.prefix, *argv], *a, **kw)
        subprocess.Popen = inside
        try:
            cls.phone.run()
        finally:
            subprocess.Popen = real

    @classmethod
    def tearDownClass(cls):
        if cls.phone:
            cls.phone.stop()
        for m in (cls.pc, cls.laptop):
            m.stop()
        for n in (*WIFI, "router"):
            ip("netns", "del", f"{ID}{n}", ok=False)

    @staticmethod
    def see(m, name, device, port):
        """M found that machine on the Wi-Fi (its cables it hears about by itself)."""
        path = os.path.join(m.env["XDG_STATE_HOME"], "server-link", "found.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = {}
        if os.path.exists(path):
            with open(path) as f:
                data = json.load(f)
        data[device] = {"addresses": [WIFI[name]], "port": port, "seen": time.time() + 36000}
        with open(path + ".new", "w") as f:
            json.dump(data, f)
        os.replace(path + ".new", path)

    @staticmethod
    def knows(m, device):
        return m.py(f"from server_link.node import ways; print(ways.can_bond({device!r}))").strip() == "True"

    def labels(self, m, device):
        return json.loads(m.py(f"import json\nfrom server_link.node import ways; print(json.dumps([w.label() for w in ways.all_ways({device!r})]))"))

    def setUp(self):
        for n in WIFI:
            wifi(n, 10)
        if os.path.exists(self.log):
            os.remove(self.log)

    def tearDown(self):
        unplug("pc", "thunderbolt0")
        unplug("laptop", "usb0")

    def carried(self):
        """{way: MB} of the transfers since the test began."""
        out = {}
        if os.path.exists(self.log):
            with open(self.log) as f:
                for line in f:
                    way, n = line.rsplit("\t", 1)
                    out[way] = round(out.get(way, 0) + int(n) / MB, 1)
        return out

    def nas(self, what, *args):
        """Runs nasfiles.WHAT on the pc; its seconds."""
        out = self.pc.py("import time\nfrom server_link.node import nasfiles\nt = time.time()\n"
                         f"nasfiles.{what}(*{args!r})\nprint(time.time() - t)\ntime.sleep(1.2)")
        return float(out.split()[-1])

    def test_1_both_ways_add_up(self):
        src = os.path.join(TMP, "film")
        want = make_file(src, 60)
        there = os.path.join(self.laptop.home, "Server Link NAS", "film")
        alone = self.nas("upload", src, "film")
        self.assertEqual(digest(there), want)
        cable_pc_laptop(20)
        wait(lambda: len(self.labels(self.pc, self.laptop.device)) == 2, 40)
        both = self.nas("upload", src, "film2")
        self.assertEqual(digest(there + "2"), want)
        back = os.path.join(TMP, "back")
        down = self.nas("download", "film", back)
        self.assertEqual(digest(back), want)
        print(f"\n60 MB: Wi-Fi alone {alone:.1f} s, with the cable up {both:.1f} s, down {down:.1f} s; {self.carried()}")
        # Wi-Fi 10 MB/s, cable 20 MB/s: 6 s alone, 3 s over the cable alone, 2 s over both
        self.assertGreater(alone, 5)
        self.assertLess(both, 2.8)
        self.assertLess(down, 2.8)

    def test_2_cable_pulled_and_plugged_in(self):
        cable_pc_laptop(20)
        wait(lambda: len(self.labels(self.pc, self.laptop.device)) == 2, 40)
        src = os.path.join(TMP, "long")
        want = make_file(src, 100)
        done = []
        t = threading.Thread(target=lambda: done.append(self.nas("upload", src, "long")))
        t.start()
        time.sleep(2)
        unplug("pc", "thunderbolt0")
        time.sleep(2)
        cable_pc_laptop(20)
        t.join(60)
        self.assertTrue(done, "the upload didn't survive the cable being pulled")
        self.assertEqual(digest(os.path.join(self.laptop.home, "Server Link NAS", "long")), want)
        print(f"\n100 MB with the cable out for 2 s: {done[0]:.1f} s; {self.carried()}")
        self.assertLess(done[0], 9)

    def channel(self, a, b):
        """The files channel (MCOS Messenger's) between two machines."""
        plan = self.pc.state("state.network()['plan']")
        return next(c for c, v in plan["channels"].items() if v["type"] == "files" and not v.get("nas") and {v["a"], v["b"]} == {a, b})

    def received(self, folder, name, size):
        found = []

        def there():
            found[:] = [p for p in glob.glob(os.path.join(folder, "**", name), recursive=True) if os.path.getsize(p) == size]
            return found
        end = time.time() + 60
        while not there() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(found, f"{name} didn't arrive")
        return found[0]

    def test_3_through_the_laptop_to_the_phone(self):
        if not self.phone:
            self.skipTest("the phone's core isn't built")
        self.assertIn("joined", self.joined)
        wifi("phone", 4)
        wait(lambda: self.channel(self.pc.device, self.phone.device), 60)
        wait(lambda: self.knows(self.pc, self.phone.device), 60)
        cid = self.channel(self.pc.device, self.phone.device)
        src = os.path.join(TMP, "clip.bin")
        want = make_file(src, 40)

        def send(m, name):
            shutil.copy(src, os.path.join(TMP, name))
            t = time.time()
            m.cli("send-files", cid, os.path.join(TMP, name))
            got = self.received(self.phone.dir, name, 40 * MB)
            took = time.time() - t
            self.assertEqual(digest(got), want)
            return took
        alone = send(self.pc, "alone.bin")
        cable_pc_laptop(20)
        cable_laptop_phone(15)
        wait(lambda: any("through" in w for w in self.labels(self.pc, self.phone.device)), 60)
        chain = send(self.pc, "chain.bin")
        time.sleep(1.5)
        print(f"\n40 MB to the phone: its Wi-Fi alone {alone:.1f} s, also through the laptop {chain:.1f} s; {self.carried()}")
        self.assertGreater(alone, 9)
        self.assertLess(chain, 4.5)
        # and back from the phone
        wait(lambda: "through" in json.dumps(self.phone.do(f"ways {self.pc.device}", want="ways")["ways"]), 40)
        shutil.copy(src, os.path.join(TMP, "up.bin"))
        t = time.time()
        self.assertIn("ok", self.phone.do(f"sendfile {cid} {os.path.join(TMP, 'up.bin')}", 60))
        got = self.received(self.pc.home, "up.bin", 40 * MB)
        up = time.time() - t
        self.assertEqual(digest(got), want)
        print(f"40 MB from the phone: {up:.1f} s")
        self.assertLess(up, 5.5)

    def test_4_phone_with_no_wifi(self):
        """Only the cable chain is left: the phone still gets messages and files."""
        if not self.phone:
            self.skipTest("the phone's core isn't built")
        cable_pc_laptop(20)
        cable_laptop_phone(15)
        wait(lambda: any("through" in w for w in self.labels(self.pc, self.phone.device)), 60)
        ip("link", "set", "wlan0", "down", ns="phone")
        try:
            cid = self.channel(self.pc.device, self.phone.device)
            src = os.path.join(TMP, "nowifi.bin")
            want = make_file(src, 10)
            self.pc.cli("send-files", cid, src)
            self.assertEqual(digest(self.received(self.phone.dir, "nowifi.bin", 10 * MB)), want)
        finally:
            ip("link", "set", "wlan0", "up", ns="phone")


if __name__ == "__main__":
    unittest.main()
