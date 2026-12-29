# SPDX-License-Identifier: GPL-3.0-or-later
"""A real phone call taken on a computer. The phone's Bluetooth side is pretended (fake_phone_line.py);
the sound goes through a real PipeWire. The living room PC is the one the phone is paired with, the
laptop isn't: it takes the call through the living room PC."""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_network import Machine, wait  # noqa: E402
from test_own import pitch, sound  # noqa: E402

TOOLS = ("pipewire", "pipewire-pulse", "wireplumber", "pactl", "pacat", "busctl", "dbus-daemon")
try:
    import dbus  # noqa: F401
    HAVE = all(map(shutil.which, TOOLS))
except ImportError:
    HAVE = False
NUMBER = "+43 660 1234567"


def loudness(path):
    with open(path, "rb") as f:
        raw = f.read()[-32000:]
    x = struct.unpack(f"<{len(raw) // 2}h", raw[:len(raw) // 2 * 2])
    return (sum(v * v for v in x) / max(len(x), 1)) ** 0.5


@unittest.skipUnless(HAVE, "needs PipeWire, busctl and python3-dbus")
class LineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_dir = tempfile.mkdtemp(prefix="sl-line-")
        os.chmod(cls.run_dir, 0o700)
        cls.desk = {"XDG_RUNTIME_DIR": cls.run_dir, "PULSE_SERVER": f"unix:{cls.run_dir}/pulse/native",
                    "DBUS_SESSION_BUS_ADDRESS": f"unix:path={cls.run_dir}/bus", "PIPEWIRE_RUNTIME_DIR": cls.run_dir}
        env = dict(os.environ, HOME=cls.run_dir, **cls.desk)
        old = "/usr/share/wireplumber/"
        if os.path.isdir(old + "main.lua.d"):  # (0.4: without the parts that look for real sound cards and Bluetooth, which stop in a container)
            conf = os.path.join(cls.run_dir, "wireplumber")
            shutil.copytree(old, conf)
            with open(conf + "/wireplumber.conf") as f:
                text = "".join(x for x in f if "bluetooth.lua" not in x)
            with open(conf + "/wireplumber.conf", "w") as f:
                f.write(text)
            with open(conf + "/main.lua.d/60-quiet.lua", "w") as f:
                f.write("alsa_monitor.enabled = false\nv4l2_monitor.enabled = false\nlibcamera_monitor.enabled = false\n")
            env["WIREPLUMBER_CONFIG_DIR"] = env["WIREPLUMBER_DATA_DIR"] = conf
        cls.heard = os.path.join(cls.run_dir, "phone-heard")
        cls.procs = [subprocess.Popen(["dbus-daemon", "--session", "--nofork", f"--address={cls.desk['DBUS_SESSION_BUS_ADDRESS']}"], env=env)]
        wait(lambda: os.path.exists(cls.run_dir + "/bus"))
        for argv in (["pipewire"], ["wireplumber"], ["pipewire-pulse"], [sys.executable, os.path.join(HERE, "fake_phone_line.py"), cls.heard]):
            cls.procs.append(subprocess.Popen(argv, env=env, stderr=subprocess.DEVNULL if argv[0] != sys.executable else None,
                                              stdout=subprocess.DEVNULL))
            time.sleep(0.7)
        wait(lambda: subprocess.run(["pactl", "info"], env=env, capture_output=True).returncode == 0)
        quiet = {k: v for k, v in sound("x", 600).items() if k.startswith("SERVER_LINK_CALL_") and ("QUIET" in k or "WINDOW" in k)}
        cls.living = Machine("living", env=dict(cls.desk, **quiet))
        cls.lap = Machine("lap", env=dict(sound("x", 600), DBUS_SESSION_BUS_ADDRESS="unix:path=/nowhere"))
        cls.phone = Machine("alexphone", env=dict(quiet, DBUS_SESSION_BUS_ADDRESS="unix:path=/nowhere"))
        cls.all = [cls.living, cls.lap, cls.phone]
        for m in cls.all:
            m.see(*[o for o in cls.all if o is not m])
        for m in cls.all:
            m.ready()
        code = cls.living.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        for m in cls.all[1:]:
            m.cli("join", code, "--host", f"127.0.0.1:{cls.living.port}")
        for m in cls.all:
            wait(lambda m=m: all(o.device in m.state("state.network()['plan']['members']") for o in cls.all))
        for a, b in ((cls.living, cls.lap), (cls.living, cls.phone)):
            a.py(f"from server_link.node import own; own.confirm(own.ask({b.device!r}, 'Alex'))")
            b.cli("own", "yes", "Living")
        wait(lambda: "Alexphone" in cls.lap.cli("own").stdout and "Lap" in cls.phone.cli("own").stdout, 40)
        cls.lap.cli("own", "yes", "Alexphone")
        cls.phone.cli("own", "yes", "Lap")
        wait(lambda: all(m.cli("own").stdout.count("My devices") == 2 for m in cls.all), 40)

    @classmethod
    def tearDownClass(cls):
        for m in cls.all:
            m.stop()
        for p in reversed(cls.procs):
            p.kill()
            p.wait()
        shutil.rmtree(cls.run_dir, ignore_errors=True)

    def bus(self, method, *args):
        r = subprocess.run(["busctl", "--user", "--json=short", "call", "org.pipewire.Telephony", "/org/pipewire/Telephony/ag0",
                            "test.Phone", method, *args], env=dict(os.environ, **self.desk), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["data"][0] if r.stdout.strip() and method == "Say" else ""

    def state(self, m):
        return json.loads(m.py("import json; from server_link.node import calls; print(json.dumps(calls.status()))"))

    def rings(self, ref, what="ringing", number=NUMBER):
        """What the phone's Server Link tells the group."""
        data = {"state": what, "id": ref, "name": "Mom", "number": number}
        for m in (self.living, self.lap):
            self.phone.py(f"from server_link.node import own; own.call({m.device!r}, 'POST', '/own/line', {data!r})")

    def modules(self):
        return subprocess.run(["pactl", "list", "short", "modules"], env=dict(os.environ, **self.desk), capture_output=True, text=True).stdout

    def test_through_the_other_computer(self):
        before = self.modules()
        self.bus("Ring", "s", "06601234567")
        self.rings("1")
        wait(lambda: self.state(self.lap)["state"] == "ringing" and self.state(self.living)["state"] == "ringing")
        self.assertEqual((self.state(self.lap)["caller"], self.state(self.lap)["number"], self.state(self.lap)["name"]),
                         ("Mom", NUMBER, "Alexphone"))
        self.lap.cli("answer")
        wait(lambda: self.state(self.lap)["state"] == "active")
        self.rings("1", "active")  # (the phone says someone took it: the one who did carries on)
        self.assertIn("another computer", self.state(self.living)["reason"])
        time.sleep(5)
        said = pitch(os.path.join(self.lap.home, "heard-x"))
        self.assertGreater(said[1000], 100)
        self.assertGreater(said[1000], 20 * said[600])
        self.assertGreater(loudness(self.heard), 500)  # (the phone hears the laptop's microphone)
        self.lap.py("from server_link.node import calls; calls.tell(do='mute', on=True)")
        time.sleep(2.5)
        self.assertLess(loudness(self.heard), 20)
        self.lap.py("from server_link.node import calls; calls.tell(do='tones', text='1#')")
        wait(lambda: "tones 1#" in self.bus("Say"))
        self.bus("OtherHangsUp")
        wait(lambda: self.state(self.lap)["state"] == "ended")
        wait(lambda: self.modules() == before)

        # and calling someone through it
        self.lap.cli("dial", "0660", "7654321")
        wait(lambda: self.state(self.lap)["state"] == "active", 30)
        self.assertIn("dial 06607654321", self.bus("Say"))
        self.lap.cli("hangup")
        wait(lambda: self.bus("Say").endswith("hangup,none"))

    def test_here(self):
        before = self.modules()
        self.bus("Ring", "s", NUMBER)
        self.rings("2")
        wait(lambda: self.state(self.living)["state"] == "ringing")
        self.living.cli("answer")
        wait(lambda: self.state(self.living)["state"] == "active")
        self.rings("2", "active")
        wait(lambda: "on the phone" in self.state(self.lap)["reason"])
        time.sleep(2)
        streams = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], env=dict(os.environ, **self.desk), capture_output=True, text=True).stdout
        sinks = json.loads(subprocess.run(["pactl", "-f", "json", "list", "sinks"], env=dict(os.environ, **self.desk), capture_output=True, text=True).stdout)
        echo = next(s["index"] for s in sinks if s["name"].startswith("server_link_out_"))
        self.assertIn(echo, [s["sink"] for s in json.loads(streams) if s["properties"].get("api.bluez5.address")])
        self.living.cli("hangup")
        wait(lambda: self.bus("Say").endswith("hangup,none") and self.modules() == before)

        # saying no; and a phone that isn't connected to any computer
        self.bus("Ring", "s", NUMBER)
        self.rings("3")
        wait(lambda: self.state(self.lap)["state"] == "ringing")
        self.lap.cli("answer")
        wait(lambda: self.state(self.lap)["state"] == "active")
        self.lap.cli("hangup")
        wait(lambda: self.bus("Say").endswith("hangup,none"))
        self.rings("4", number="0699 5555")
        wait(lambda: self.state(self.lap)["state"] == "ringing")
        self.lap.cli("answer")
        wait(lambda: "Bluetooth" in self.state(self.lap)["problem"] and self.state(self.lap)["state"] == "ringing")
        self.rings("4", "idle", "0699 5555")
        wait(lambda: "missed" in self.state(self.lap)["reason"])


if __name__ == "__main__":
    unittest.main()
