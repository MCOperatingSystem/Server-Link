# SPDX-License-Identifier: GPL-3.0-or-later
"""A whole network on this computer: three machines (each its own home folder and its own
background service): the admin's PC, a sister's PC and a server. Creating, joining with
the code, channels one way and both ways, each machine's own inside setup deciding what
flows, the admin's suggestions (server takes them, auto-accept takes them, otherwise the
person answers), locks, text into a chat, files into a folder with a limit, a live stream
through the local port, removing a machine."""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SRC = os.path.join(ROOT, "src")
TMP = tempfile.mkdtemp(prefix="server-link-net-")
RUNNING = []  # the machines whose service runs now
# the service, but SIGUSR1 makes it say where each of its threads is
STACKS = ("import faulthandler, runpy, signal, sys; faulthandler.register(signal.SIGUSR1); del sys.argv[0]; "
          "runpy.run_path(sys.argv[0], run_name='__main__')")
sys.path.insert(0, SRC)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Machine:
    def __init__(self, name, server=False, src=SRC, prefix=(), env=None):
        self.name, self.src = name, src
        self.prefix = list(prefix)  # (what runs its programs: "ip netns exec …" in test_cables)
        self.home = os.path.join(TMP, name)
        os.makedirs(self.home)
        self.port = free_port()
        self.chan_port = free_port()
        self.env = dict(os.environ, HOME=self.home, USER=name, XDG_CONFIG_HOME=os.path.join(self.home, ".config"),
                        XDG_STATE_HOME=os.path.join(self.home, ".local/state"),
                        XDG_DATA_HOME=os.path.join(self.home, ".local/share"),
                        SERVER_LINK_PORT=str(self.port), SERVER_LINK_NAME=name.title(),
                        SERVER_LINK_CHANNEL_PORT=str(self.chan_port), SERVER_LINK_NO_DISCOVERY="1",
                        SERVER_LINK_TICK="0.3", SERVER_LINK_SOFTWARE_VIDEO="1",
                        SERVER_LINK_SERVER_MARK=os.path.join(self.home, "server-mark" if server else "no-mark"),
                        PYTHONPATH=src, **(env or {}))
        if server:
            open(os.path.join(self.home, "server-mark"), "w").close()
        self.device = self.py("from server_link.node import state; print(state.identity()['device'])").strip()
        self.start()

    def start(self):
        main = os.path.join(self.src, "server-link")
        argv = [main, "--daemon"] if os.name == "nt" else ["-c", STACKS, main, "--daemon"]
        with open(os.path.join(self.home, "daemon.log"), "ab") as log:
            self.proc = subprocess.Popen([*self.prefix, sys.executable, *argv], env=self.env, stdout=log, stderr=log)
        RUNNING.append(self)

    def tell(self):
        """What its service said and is doing, for a test that failed."""
        if os.name != "nt" and self.proc.poll() is None and not self.prefix:
            self.proc.send_signal(signal.SIGUSR1)
            time.sleep(0.5)
        with open(os.path.join(self.home, "daemon.log"), errors="replace") as f:
            print(f"--- {self.name} (ended: {self.proc.poll()})\n{f.read()[-6000:]}", file=sys.stderr)

    def ready(self):
        """Wait until it answers others: starting takes a few seconds on a slow computer."""
        def answers():
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
            return True
        wait(answers, timeout=60)

    def cli(self, *args, ok=True):
        r = subprocess.run([*self.prefix, sys.executable, os.path.join(self.src, "server-link"), *args], env=self.env,
                           capture_output=True, text=True, timeout=60)
        if ok and r.returncode != 0:
            raise AssertionError(f"{self.name} {args}: {r.stderr}")
        return r

    def py(self, code):
        r = subprocess.run([*self.prefix, sys.executable, "-c", code], env=self.env, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise AssertionError(r.stderr)
        return r.stdout

    def see(self, *others):
        found = {o.device: {"addresses": ["127.0.0.1"], "port": o.port, "seen": time.time() + 3600} for o in others}
        path = os.path.join(self.env["XDG_STATE_HOME"], "server-link", "found.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(found, f)

    def state(self, expr):
        return json.loads(self.py(f"import json\nfrom server_link.node import state, setup\nprint(json.dumps({expr}))"))

    def write(self, name, data):
        path = os.path.join(self.home, name)
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def token(self):
        with open(os.path.join(self.env["XDG_STATE_HOME"], "server-link", "local-token")) as f:
            return f.read().strip()

    def plug(self, cid, direction):
        """(socket, answer) of plugging into a channel like an app on this machine would."""
        s = socket.create_connection(("127.0.0.1", self.chan_port), timeout=10)
        s.sendall(json.dumps({"token": self.token(), "channel": cid, "dir": direction}).encode() + b"\n")
        line = b""
        while not line.endswith(b"\n"):
            c = s.recv(1)
            if not c:
                break
            line += c
        return s, json.loads(line or b"{}")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(10)
        if self in RUNNING:
            RUNNING.remove(self)


def wait(check, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if check():
                return True
        except (AssertionError, KeyError, OSError, ValueError, TypeError):
            pass
        time.sleep(0.3)
    for m in list(RUNNING):
        m.tell()
    raise AssertionError("waited too long")


def wired(*pairs, nodes=None):
    """A setup: nodes {id: (type, props)} and links [(a, b)]."""
    return {"nodes": {nid: {"type": t, "x": 0, "y": 0, "props": p} for nid, (t, p) in (nodes or {}).items()},
            "links": [[a, b, 0, 0] for a, b in pairs]}


class NetworkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.me = Machine("me")
        cls.sister = Machine("sister")
        cls.server = Machine("server", server=True)
        cls.all = [cls.me, cls.sister, cls.server]
        for m in cls.all:
            m.see(*[o for o in cls.all if o is not m])
        for m in cls.all:
            m.ready()

    @classmethod
    def tearDownClass(cls):
        for m in cls.all:
            m.stop()
        shutil.rmtree(TMP, ignore_errors=True)

    def test_network(self):
        me, sister, server = self.me, self.sister, self.server
        code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        r = sister.cli("join", "ABCDE-FGHJK", "--host", f"127.0.0.1:{me.port}", ok=False)
        self.assertIn("isn't right", r.stderr)
        sister.cli("join", code.lower(), "--host", f"127.0.0.1:{me.port}")
        server.cli("join", code, "--host", f"127.0.0.1:{me.port}")
        members = me.state("state.network()['plan']['members']")
        self.assertEqual(sorted(m["name"] for m in members.values() if not m.get("spare")), ["Me", "Server", "Sister"])
        self.assertEqual(members[server.device]["kind"], "server")
        r = sister.cli("channel", "text", "Sister", "Me", ok=False)
        self.assertIn("Only the network's admin", r.stderr)

        # channels: me -> sister text (one way), me -> sister files, sister <-> server audio, two video ones
        text = me.cli("channel", "text", "Me", "Sister", "name=Notes").stdout.strip()
        files = me.cli("channel", "files", "Me", "Sister").stdout.strip()
        cam = me.cli("channel", "video", "Sister", "Me", "name=Sister's camera").stdout.strip()
        call = me.cli("channel", "audio", "Sister", "Server", "both=yes").stdout.strip()
        wait(lambda: text in sister.state("state.my_channels()") and call in server.state("state.my_channels()"))

        # nothing is plugged in on her side yet: nothing arrives
        s, ans = me.plug(text, "send")
        s.close()
        self.assertIn("isn't plugged into anything on Me", ans.get("error", ""))
        me.write("s.json", wired(("t", "x"), nodes={"t": ("channel-out", {"channel": text}), "x": ("chat", {})}))
        me.cli("setup", os.path.join(me.home, "s.json"))
        r = me.cli("send", "Notes", "hi sis", ok=False)
        self.assertIn("isn't plugged into anything on Sister", r.stderr)

        # the admin suggests her setup; she has auto-accept on, so it's applied (and she may change it)
        sug = wired(("in", "chat"), ("fin", "folder"),
                    nodes={"in": ("channel-in", {"channel": text}), "chat": ("chat", {}),
                           "fin": ("channel-in", {"channel": files}),
                           "folder": ("folder", {"path": os.path.join(sister.home, "Got"), "limit_gb": "0.00001"})})
        me.cli("suggest", "Sister", me.write("sug.json", sug))
        wait(lambda: sister.state("state.suggestion_state()") == "applied")
        self.assertIn("chat", sister.state("state.setup_state()['setup']['nodes']"))
        # the admin can look at it
        seen = me.py("from server_link.node import peers; import json; "
                     f"print(json.dumps(peers.call({sister.device!r}, 'GET', '/net/setup')))")
        self.assertIn('"chat"', seen)
        # and nobody else can
        r = server.py("from server_link.node import peers\ntry:\n"
                      f"    peers.call({sister.device!r}, 'GET', '/net/setup')\nexcept peers.PeerError as e:\n    print(e)")
        self.assertIn("Only the network's admin", r)

        # text into her chat
        wait(lambda: me.cli("send", "Notes", "hi sis", ok=False).returncode == 0)
        wait(lambda: any(m["text"] == "hi sis" for m in json.loads(sister.py(
            "import json\nfrom server_link.node import channels\nprint(json.dumps(channels.messages()))"))))
        # one way: she can't send back on it
        s, ans = sister.plug(text, "send")
        s.close()
        self.assertIn("only goes the other way", ans.get("error", ""))

        # files into her folder, with her limit
        me.write("s.json", wired(("t", "x"), ("f", "x"), nodes={"t": ("channel-out", {"channel": text}),
                                                                "f": ("channel-out", {"channel": files}),
                                                                "x": ("chat", {})}))
        me.cli("setup", os.path.join(me.home, "s.json"))
        small = os.path.join(me.home, "small.txt")
        with open(small, "w") as f:
            f.write("hello")
        big = os.path.join(me.home, "big.bin")
        with open(big, "wb") as f:
            f.write(os.urandom(50000))
        wait(lambda: me.cli("send-files", files, small, big, ok=False).returncode == 0)
        got = os.path.join(sister.home, "Got", "Me")
        wait(lambda: os.path.exists(os.path.join(got, "small.txt")) and os.path.getsize(os.path.join(got, "small.txt")) == 5)
        time.sleep(1)
        self.assertFalse(os.path.exists(os.path.join(got, "big.bin")))

        # her lock: no sending video, ever, whatever the admin suggests
        sister.cli("lock", "send:video")
        sister.py("from server_link.node import state; state.save_settings({'auto_accept': False})")
        spy = wired(("camnode", "out"), ("in", "chat"),
                    nodes={"camnode": ("camera", {}), "out": ("channel-out", {"channel": cam}),
                           "in": ("channel-in", {"channel": text}), "chat": ("chat", {})})
        me.cli("suggest", "Sister", me.write("spy.json", spy))
        wait(lambda: sister.state("state.suggestion_state()") == "waiting")
        self.assertEqual(me.state("state.suggestion_state()"), "none")
        sister.cli("accept")
        nodes = sister.state("state.setup_state()['setup']['nodes']")
        self.assertNotIn("out", nodes)       # (her lock kept the video out away)
        self.assertIn("camnode", nodes)      # (the rest of the suggestion was taken)
        # declining another one leaves her setup as it is
        me.cli("suggest", "Sister", me.write("sug2.json", wired()))
        wait(lambda: sister.state("state.suggestion_state()") == "waiting")
        sister.cli("decline")
        self.assertIn("camnode", sister.state("state.setup_state()['setup']['nodes']"))

        # the server takes the admin's setup by itself, even with auto-accept off
        server.py("from server_link.node import state; state.save_settings({'auto_accept': False})")
        srv = wired(("in", "out"), nodes={"in": ("channel-in", {"channel": call}),
                                          "out": ("channel-out", {"channel": call})})
        me.cli("suggest", "Server", me.write("srv.json", srv))
        wait(lambda: server.state("state.suggestion_state()") == "applied")

        # a live stream both ways on the audio channel: sister -> server
        sister.write("s.json", wired(("o", "spk"), nodes={"o": ("channel-out", {"channel": call}), "spk": ("mic", {})}))
        sister.cli("setup", os.path.join(sister.home, "s.json"))
        ear, ans = server.plug(call, "receive")
        self.assertTrue(ans.get("ok"), ans)
        mouth, ans = sister.plug(call, "send")
        self.assertTrue(ans.get("ok"), ans)
        sound = os.urandom(300000)
        threading.Thread(target=lambda: (mouth.sendall(sound), mouth.close()), daemon=True).start()
        heard = b""
        ear.settimeout(10)
        while len(heard) < len(sound):
            block = ear.recv(65536)
            if not block:
                break
            heard += block
        self.assertEqual(heard, sound)
        ear.close()

        # real sound and 4K video through channels (ffmpeg): her test picture to me, a tone to the server
        sister.write("s.json", {"nodes": {
            "pic": {"type": "picture", "x": 0, "y": 0, "props": {"size": "2160"}},
            "o": {"type": "channel-out", "x": 0, "y": 0, "props": {"channel": cam}},
            "tone": {"type": "tone", "x": 0, "y": 0, "props": {"freq": "440"}},
            "co": {"type": "channel-out", "x": 0, "y": 0, "props": {"channel": call}}},
            "links": [["pic", "o", 0, 0], ["tone", "co", 0, 0]]})
        sister.cli("unlock", "send:video")
        sister.cli("setup", os.path.join(sister.home, "s.json"))
        rec = os.path.join(me.home, "Recordings")
        me.write("m.json", {"nodes": {
            "i": {"type": "channel-in", "x": 0, "y": 0, "props": {"channel": cam}},
            "r": {"type": "recorder", "x": 0, "y": 0, "props": {"folder": rec}}}, "links": [["i", "r", 0, 0]]})
        me.cli("setup", os.path.join(me.home, "m.json"))
        heard = os.path.join(server.home, "Heard")
        server.write("v.json", {"nodes": {
            "i": {"type": "channel-in", "x": 0, "y": 0, "props": {"channel": call}},
            "s": {"type": "save", "x": 0, "y": 0, "props": {"folder": heard, "format": "wav"}}}, "links": [["i", "s", 0, 0]]})
        server.cli("setup", os.path.join(server.home, "v.json"))

        def grown(folder, size):
            files = [os.path.join(folder, f) for f in os.listdir(folder)] if os.path.isdir(folder) else []
            return files and os.path.getsize(files[0]) > size and files[0]
        video = wait(lambda: grown(rec, 300000), timeout=60) and grown(rec, 0)
        try:
            sound = wait(lambda: grown(heard, 100000), timeout=60) and grown(heard, 0)
        except AssertionError:
            for m in (sister, server):
                print(m.name, m.py("from server_link.media import runner; print(runner.status())"),
                      os.listdir(heard) if os.path.isdir(heard) else None)
            raise
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                                "-of", "csv=p=0", video], capture_output=True, text=True).stdout.strip()
        self.assertEqual(probe, "3840,2160")
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", sound],
                               capture_output=True, text=True).stdout.strip()
        self.assertEqual(probe, "audio")

        # removing her takes her out of the network
        me.py("from server_link.node import admin; admin.remove(%r)" % sister.device)
        wait(lambda: sister.state("state.network() is None"))
        # her channel ends stay, not connected yet, for another machine
        self.assertEqual(me.state("state.network()['plan']['channels']")[cam]["a"], "")


class SetupTest(unittest.TestCase):
    def test_merge_and_atm(self):
        from server_link.node import setup
        cur = wired(("a", "b"), ("b", "c"), nodes={"a": ("mic", {}), "b": ("gain", {"x": "1"}), "c": ("out", {})})
        sug = wired(("a", "z"), nodes={"a": ("tone", {}), "b": ("gain", {"x": "9"}), "z": ("out", {})})
        m = setup.merge(cur, sug, ["b"])
        self.assertEqual(m["nodes"]["b"]["props"]["x"], "1")         # locked: kept
        self.assertEqual(m["nodes"]["a"]["type"], "tone")            # not locked: suggested
        self.assertNotIn("c", m["nodes"])                             # the suggestion drops it
        self.assertIn(["a", "z", 0, 0], m["links"])
        atm = "node\t1\tscreen\t0\t340\tMax size=1080\x1e1080p\nnode\t2\tvcam\t300\t340\nlink\t1\t2\t0\t0\n"
        s = setup.from_atm(atm)
        self.assertEqual(s["nodes"]["1"]["props"]["Max size"], "1080\x1e1080p")
        self.assertEqual(setup.from_atm(setup.to_atm(s)), s)

    def test_code(self):
        from server_link import protocol
        c = protocol.new_code()
        self.assertTrue(protocol.code_ok(c))
        self.assertEqual(protocol.normalize_code(" " + protocol.format_code(c).lower() + " "), c)


if __name__ == "__main__":
    unittest.main()
