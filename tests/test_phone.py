# SPDX-License-Identifier: GPL-3.0-or-later
"""The phone's Server Link (android/core, Kotlin) in a real network with two computers
running the Python service: it joins with the code, checks and passes on the signed plan
(also with a second admin), is in MCOS Messenger, takes and sends text and files both
ways, sends and takes live video and sound (MPEG-TS with H.264 / Opus, as ffmpeg makes it),
and leaves when the admin takes it out. Needs the core built:
gradle -p android -PcoreOnly :core:fatJar (skipped otherwise)."""

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import TMP, Machine, free_port, wait  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
JAR = os.environ.get("SERVER_LINK_PHONE_JAR") or os.path.join(ROOT, "android", "core", "build", "libs", "core-all.jar")


class Phone:
    def __init__(self, name="Phone", jar=None):
        self.jar = jar or JAR
        self.dir = os.path.join(TMP, "phone-" + name.lower())
        os.makedirs(self.dir, exist_ok=True)
        self.name, self.port, self.proc = name, free_port(), None
        self.events = queue.Queue()
        self.seen = []

    def join(self, code, admin):
        r = subprocess.run(["java", "-jar", self.jar, self.dir, "join", code, f"127.0.0.1:{admin.port}", self.name],
                           capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def run(self):
        self.proc = subprocess.Popen(["java", "-jar", self.jar, self.dir, "run", str(self.port)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()
        ev = self.next(lambda e: e.get("event") == "listening", 30)
        self.device, self.port = ev["device"], ev["port"]

    def _read(self):
        for line in self.proc.stdout:
            try:
                self.events.put(json.loads(line))
            except ValueError:
                pass

    def next(self, check, timeout=20):
        end = time.time() + timeout
        for e in self.seen:
            if check(e):
                self.seen.remove(e)
                return e
        while time.time() < end:
            try:
                e = self.events.get(timeout=max(0.1, end - time.time()))
            except queue.Empty:
                break
            if check(e):
                return e
            self.seen.append(e)
        raise AssertionError(f"waited too long; saw {self.seen[-5:]}")

    def do(self, line, timeout=30, want=None):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        return self.next(lambda e: (want in e) if want else ("ok" in e or "error" in e or "plan" in e), timeout)

    def stop(self):
        if self.proc:
            try:
                self.proc.stdin.write("quit\n")
                self.proc.stdin.flush()
                self.proc.wait(10)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()


@unittest.skipUnless(os.path.exists(JAR) and shutil.which("java"), "the phone's core isn't built")
class PhoneTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.me = Machine("p-me")
        cls.sister = Machine("p-sister")
        cls.phone = Phone()
        cls.all = [cls.me, cls.sister]
        for m in cls.all:
            m.see(*[o for o in cls.all if o is not m])
        time.sleep(1.5)

    @classmethod
    def tearDownClass(cls):
        cls.phone.stop()
        for m in cls.all:
            m.stop()

    def status(self):
        return self.phone.do("status")

    def test_phone(self):
        me, sister, phone = self.me, self.sister, self.phone
        code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        sister.cli("join", code, "--host", f"127.0.0.1:{me.port}")
        bad = phone.join("ABCDE-FGHJK", me)
        self.assertIn("isn't right", bad.get("error", ""))
        got = phone.join(code, me)
        self.assertEqual(got.get("joined"), "Home", got)
        phone.run()
        for m in (me, sister):  # (the computers learn where the phone is from the phone itself)
            phone.do(f"found {m.device} 127.0.0.1 {m.port}")
        members = me.state("state.network()['plan']['members']")
        self.assertEqual(members[phone.device]["kind"], "phone")

        # Messenger on: the phone gets its channels (the plan reaches it signed)
        me.py("from server_link.node import messenger; messenger.set_for_network(True)")
        wait(lambda: len(self.status()["contacts"]) == 2, timeout=40)
        contacts = self.status()["contacts"]
        mine = contacts[me.device]
        self.assertEqual(mine["name"], "P-Me")

        # computer -> phone: text
        theirs = json.loads(me.py("import json\nfrom server_link.node import messenger\n"
                                  "print(json.dumps(messenger.contacts()))"))
        cid_text = theirs[phone.device]["text"]
        wait(lambda: me.py(f"from server_link.node import channels; channels.send_text({cid_text!r}, 'hi phone')") == "",
             timeout=40)
        ev = phone.next(lambda e: e.get("event") == "message" and not e["message"]["sent"], 20)
        self.assertEqual(ev["message"]["text"], "hi phone")
        self.assertEqual(ev["message"]["from"], me.device)

        # phone -> computer: text
        self.assertTrue(phone.do(f"send {mine['text']} hi from the phone").get("ok"))
        wait(lambda: any(m["text"] == "hi from the phone" for m in json.loads(me.py(
            "import json\nfrom server_link.node import channels\nprint(json.dumps(channels.messages()))"))))

        # phone -> computer: a file
        path = os.path.join(TMP, "photo.txt")
        with open(path, "w") as f:
            f.write("not really a photo")
        self.assertTrue(phone.do(f"sendfile {mine['files']} {path}").get("ok"))
        got = os.path.join(me.home, "Server Link", "Received", "Phone", "photo.txt")
        wait(lambda: os.path.exists(got))
        with open(got) as f:
            self.assertEqual(f.read(), "not really a photo")

        # computer -> phone: a file
        doc = os.path.join(me.home, "doc.txt")
        with open(doc, "w") as f:
            f.write("x" * 200000)
        me.py(f"from server_link.node import channels; channels.send_files({theirs[phone.device]['files']!r}, [{doc!r}])")
        ev = phone.next(lambda e: e.get("event") == "message" and e["message"].get("file"), 30)
        self.assertEqual(os.path.getsize(ev["message"]["file"]), 200000)

        # live video from the computer to the phone, live sound from the phone to the computer
        vid = me.cli("channel", "video", "P-Me", "Phone", "name=Cam").stdout.strip()
        aud = me.cli("channel", "audio", "Phone", "P-Me", "name=Mic").stdout.strip()
        wait(lambda: vid in self.status()["channels"] and aud in self.status()["channels"], timeout=40)
        got_video = os.path.join(TMP, "phone-got.ts")
        self.assertTrue(phone.do(f"live-recv {vid} {got_video}").get("ok"))
        heard = os.path.join(me.home, "Heard")
        me.write("live.json", {"nodes": {
            "pic": {"type": "picture", "x": 0, "y": 0, "props": {"size": "720"}},
            "o": {"type": "channel-out", "x": 0, "y": 0, "props": {"channel": vid}},
            "i": {"type": "channel-in", "x": 0, "y": 0, "props": {"channel": aud}},
            "s": {"type": "save", "x": 0, "y": 0, "props": {"folder": heard, "format": "wav"}}},
            "links": [["pic", "o", 0, 0], ["i", "s", 0, 0]]})
        me.cli("setup", os.path.join(me.home, "live.json"))
        phone.next(lambda e: e.get("event") == "live" and e.get("video", 0) > 30, 60)
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=codec_name,height", "-of", "csv=p=0", got_video], capture_output=True, text=True)
        self.assertEqual(probe.stdout.strip().split("\n")[0], "h264,720")
        tone = os.path.join(TMP, "tone.ts")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "6",
                        "-c:a", "libopus", "-b:a", "64k", "-ac", "1", "-f", "mpegts", tone], check=True)

        def sent():
            return phone.do(f"live-send {aud} {tone}").get("ok")
        wait(sent, timeout=40)

        def saved():
            files = [os.path.join(heard, f) for f in os.listdir(heard)] if os.path.isdir(heard) else []
            return files and os.path.getsize(files[0]) > 50000 and files[0]
        wait(saved, timeout=60)
        wav = saved()
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", wav],
                               capture_output=True, text=True)
        self.assertEqual(probe.stdout.strip(), "audio")
        me.write("none.json", {"nodes": {}, "links": []})
        me.cli("setup", os.path.join(me.home, "none.json"))

        # her computer is off: the phone's message waits, and goes once it's back
        to_sis = self.status()["contacts"][sister.device]["text"]
        sister.stop()
        self.assertEqual(phone.do(f"send {to_sis} see you later", want="how").get("how"), "waiting")
        sister.start()

        def arrived():
            phone.do("sync")
            return any(m["text"] == "see you later" for m in json.loads(sister.py(
                "import json\nfrom server_link.node import channels\nprint(json.dumps(channels.messages()))")))
        wait(arrived, timeout=40)

        # a second admin's change reaches the phone too (signed with her own key)
        me.cli("admin", "add", "P-Sister")
        wait(lambda: sister.state("state.has_code()"), timeout=40)
        sister.cli("channel", "text", "P-Sister", "Phone", "name=Chores")
        wait(lambda: any(c.get("name") == "Chores" for c in self.status()["channels"].values()), timeout=40)
        # a plan signed with a key that isn't an admin's isn't taken
        before = self.status()["plan"]["version"]
        r = sister.py("import json\nfrom server_link import crypto\nfrom server_link.node import state, peers\n"
                      "net = state.network(); p = json.loads(json.dumps(net['plan']))\n"
                      "p['version'] += 3; p['network']['name'] = 'Hacked'\n"
                      "p['signer'] = {'device': 'nobody', 'sig': 'x'}\n"
                      "sig = crypto.sign(crypto.load_key(net['ca_key']), p)\n"
                      f"print(peers.call({phone.device!r}, 'POST', '/net/plan', {{'plan': p, 'signature': sig}}))")
        self.assertIn("False", r)
        self.assertEqual(self.status()["plan"]["network"]["name"], "Home")
        self.assertGreaterEqual(self.status()["plan"]["version"], before)

        # the admin takes the phone out: it leaves
        wait(lambda: any(c.get("name") == "Chores" for c in me.state("state.network()['plan']['channels']").values()),
             timeout=40)
        me.py(f"from server_link.node import admin; admin.remove({phone.device!r})")
        phone.next(lambda e: e.get("event") == "left", 40)


if __name__ == "__main__":
    unittest.main()
