# SPDX-License-Identifier: GPL-3.0-or-later
"""The text/files/on-off nodes the background service runs: text filter, text log, run
command (and its approval), keyword trigger, AI (against a stand-in for Local AI's runner),
watch folder sending files, text to speech into a saved sound, snapshots, and the motion
and voice detectors."""

import array
import http.server
import json
import math
import os
import shutil
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import SRC, TMP, Machine, wait  # noqa: E402

sys.path.insert(0, SRC)


class FakeOllama(http.server.BaseHTTPRequestHandler):
    asked = []

    def do_GET(self):
        self.reply({"models": [{"name": "fake:1b"}]})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOllama.asked.append(data)
        last = data["messages"][-1]["content"]
        self.reply({"message": {"role": "assistant", "content": f"AI says: {last.splitlines()[-1]}"}})

    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def setup(nodes, links):
    return {"nodes": {nid: {"type": t, "x": 0, "y": 0, "props": p} for nid, (t, p) in nodes.items()},
            "links": [list(x) for x in links]}


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


class FlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ollama = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=cls.ollama.serve_forever, daemon=True).start()
        os.environ["MCOS_OLLAMA_HOST"] = f"127.0.0.1:{cls.ollama.server_address[1]}"
        cls.me = Machine("flowme")
        cls.pc = Machine("flowpc")
        cls.me.see(cls.pc)
        cls.pc.see(cls.me)
        time.sleep(1)

    @classmethod
    def tearDownClass(cls):
        cls.me.stop()
        cls.pc.stop()
        cls.ollama.shutdown()
        shutil.rmtree(TMP, ignore_errors=True)

    def test_flow(self):
        me, pc = self.me, self.pc
        code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        pc.cli("join", code, "--host", f"127.0.0.1:{me.port}")
        text = me.cli("channel", "text", "Flowme", "Flowpc").stdout.strip()
        back = me.cli("channel", "files", "Flowpc", "Flowme").stdout.strip()
        wait(lambda: text in pc.state("state.my_channels()") and back in pc.state("state.my_channels()"))
        logs = os.path.join(pc.home, "logs")
        watched = os.path.join(pc.home, "watched")
        os.makedirs(watched)
        sounds = os.path.join(pc.home, "sounds")
        # the PC: text in -> filter -> log; -> run command -> log; -> keyword; -> AI -> log; -> speech -> saved
        # sound; a watched folder -> files back to the admin
        mine = setup({
            "in": ("channel-in", {"channel": text}),
            "flt": ("textfilter", {"contains": "hello", "template": "Got: {text}"}),
            "log": ("textlog", {"folder": logs, "#name": "log.txt"}),
            "cmd": ("runcmd", {"command": "tr a-z A-Z"}),
            "ai": ("ai", {"instructions": "Be short."}),
            "kw": ("keyword", {"on_words": "lights"}),
            "tts": ("tts", {}),
            "save": ("save", {"folder": sounds, "format": "wav"}),
            "watch": ("watchfolder", {"folder": watched}),
            "out": ("channel-out", {"channel": back}),
        }, [("in", "flt", 0, 0), ("flt", "log", 0, 0), ("in", "cmd", 0, 0), ("cmd", "log", 0, 0),
            ("in", "ai", 0, 0), ("ai", "log", 0, 0), ("in", "kw", 0, 0), ("in", "tts", 0, 0),
            ("tts", "save", 0, 0), ("watch", "out", 0, 0)])
        pc.cli("setup", pc.write("pc.json", mine))
        got = os.path.join(me.home, "got")
        me.cli("setup", me.write("me.json", setup({
            "chat": ("chat", {}), "out": ("channel-out", {"channel": text}),
            "in": ("channel-in", {"channel": back}), "folder": ("folder", {"path": got})},
            [("chat", "out", 0, 0), ("in", "folder", 0, 0)])))
        time.sleep(2)
        said = []

        def sent():
            r = me.cli("send", text, "hello lights", ok=False)
            said.append(r.stderr)
            return r.returncode == 0
        try:
            wait(sent, 30)
        except AssertionError as e:
            raise AssertionError(f"couldn't send: {said[-1]}") from e
        log = os.path.join(logs, "log.txt")
        wait(lambda: "Got: hello lights" in read(log), 30)
        wait(lambda: "HELLO LIGHTS" in read(log), 30)
        wait(lambda: "AI says: hello lights" in read(log), 30)
        self.assertEqual(FakeOllama.asked[-1]["messages"][0], {"role": "system", "content": "Be short."})
        self.assertEqual(FakeOllama.asked[-1]["model"], "fake:1b")
        # memory: the second question carries the first
        me.cli("send", text, "and again")
        wait(lambda: "AI says: and again" in read(log), 30)
        self.assertEqual(len(FakeOllama.asked[-1]["messages"]), 4)
        # files dropped in the watched folder reach the admin
        with open(os.path.join(watched, "note.txt"), "w") as f:
            f.write("from the watched folder")
        wait(lambda: "from the watched folder" in read(os.path.join(got, "Flowpc", "note.txt")), 40)
        # text to speech made sound that was saved
        if shutil.which("espeak-ng"):
            def loud():
                wavs = [os.path.join(sounds, n) for n in os.listdir(sounds)]
                return wavs and os.path.getsize(wavs[0]) > 100_000
            wait(loud, 40)
        # a command from a suggestion doesn't run until the person allows it
        sug = setup({"in": ("channel-in", {"channel": text}), "cmd": ("runcmd", {"command": "echo sneaky"}),
                     "log": ("textlog", {"folder": logs, "#name": "sneaky.txt"})},
                    [("in", "cmd", 0, 0), ("cmd", "log", 0, 0)])
        me.cli("suggest", "Flowpc", me.write("sug.json", sug))
        wait(lambda: "sneaky" in json.dumps(pc.state("state.setup_state()['setup']")), 30)
        time.sleep(1.5)
        me.cli("send", text, "x")
        status = os.path.join(pc.env["XDG_STATE_HOME"], "server-link", "flow-status.json")
        wait(lambda: "allow it" in read(status), 30)
        self.assertEqual(read(os.path.join(logs, "sneaky.txt")), "")
        pc.py("from server_link.node import state; state.allow_command('echo sneaky')")
        me.cli("send", text, "y")
        wait(lambda: "sneaky" in read(os.path.join(logs, "sneaky.txt")), 30)

    def test_snapshot(self):
        pc = Machine("snapper")
        try:
            shots = os.path.join(pc.home, "shots")
            pc.cli("setup", pc.write("s.json", setup({
                "pic": ("picture", {"size": "360"}), "snap": ("snapshot", {"every": "1", "folder": shots})},
                [("pic", "snap", 0, 0)])))
            wait(lambda: len([n for n in os.listdir(shots) if n.endswith(".jpg")]) >= 2, 40)
            first = sorted(os.listdir(shots))[0]
            with open(os.path.join(shots, first), "rb") as f:
                data = f.read()
            self.assertTrue(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"))
        finally:
            pc.stop()


class DetectorTest(unittest.TestCase):
    def feed(self, node, chunks):
        a, b = socket.socketpair()
        t = threading.Thread(target=node.tap, args=(b, lambda: True), daemon=True)
        t.start()
        for c in chunks:
            a.sendall(c)
            time.sleep(0.002)
        a.close()
        t.join(10)

    def test_voice_and_motion(self):
        from server_link.media import catalog
        from server_link.node import flow
        f = flow.Flow()
        v = flow.VoiceNode(f, "v1", {"sense": "medium", "hold": "1"})
        quiet = array.array("h", [0] * 480).tobytes()
        speech = array.array("h", [int(8000 * math.sin(i / 3)) for i in range(480)]).tobytes()
        self.feed(v, [quiet] * 40)
        self.assertFalse(catalog.FLOW_ONOFF.get("v1"))
        self.feed(v, [quiet] * 20 + [speech] * 20)
        self.assertTrue(catalog.FLOW_ONOFF.get("v1"))
        m = flow.MotionNode(f, "m1", {"sense": "medium", "hold": "5"})
        still = bytes(64 * 36)
        self.feed(m, [still] * 20)
        self.assertFalse(catalog.FLOW_ONOFF.get("m1"))
        self.feed(m, [still] * 12 + [bytes([200]) * (64 * 36)])
        self.assertTrue(catalog.FLOW_ONOFF.get("m1"))


if __name__ == "__main__":
    unittest.main()


class MessengerTest(unittest.TestCase):
    """MCOS Messenger: the admin turns it on, everyone can message everyone, files arrive,
    a server answers as an AI contact, renames stay on the machine that made them."""

    def test_messenger(self):
        ollama = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=ollama.serve_forever, daemon=True).start()
        os.environ["MCOS_OLLAMA_HOST"] = f"127.0.0.1:{ollama.server_address[1]}"
        me, sis, ai = Machine("mme"), Machine("msis"), Machine("mai", server=True)
        everyone = [me, sis, ai]
        try:
            for m in everyone:
                m.see(*[o for o in everyone if o is not m])
            time.sleep(1)
            code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            for m in (sis, ai):
                m.cli("join", code, "--host", f"127.0.0.1:{me.port}")
            me.py("from server_link.node import messenger; messenger.set_for_network(True)")
            people = "messenger.contacts()"
            q = "import json\nfrom server_link.node import messenger, state\nprint(json.dumps({}))"
            look = lambda m, expr: json.loads(m.py(q.format(expr)))  # noqa: E731
            for m in everyone:
                wait(lambda m=m: len(look(m, people)) == 2 and
                     all("text" in c and "files" in c for c in look(m, people).values()), 40)
                wait(lambda m=m: "messenger" in look(m, "state.setup_state()['setup']['nodes']"), 20)
            mine = look(me, people)
            to_sis = mine[sis.device]
            time.sleep(1.5)
            me.py(f"from server_link.node import channels; channels.send_text({to_sis['text']!r}, 'hi sis')")
            inbox = "[m['text'] for m in __import__('server_link.node.channels', fromlist=['x']).messages()]"
            wait(lambda: "hi sis" in look(sis, inbox), 30)
            # files
            path = me.write("photo.txt", {"pretend": "photo"})
            me.py(f"from server_link.node import channels; channels.send_files({to_sis['files']!r}, [{path!r}])")
            got = os.path.join(sis.home, "Server Link", "Received", "Mme", "photo.txt")
            wait(lambda: os.path.exists(got), 30)
            self.assertIn("photo.txt", look(sis, inbox))
            # sis's computer is off: the message waits, and goes when it's back
            sis.stop()
            how = me.py(f"from server_link.node import messenger; print(messenger.send_text({to_sis['text']!r}, 'while you were away'))")
            self.assertEqual(how.strip(), "waiting")
            self.assertEqual(len(look(me, "messenger.outbox()")), 1)
            sis.start()
            wait(lambda: "while you were away" in look(sis, inbox), 40)
            wait(lambda: not look(me, "messenger.outbox()"), 20)
            waiting = "[m for m in __import__('server_link.node.channels', fromlist=['x']).messages() if m.get('waiting')]"
            self.assertEqual(look(me, waiting), [])
            # the server becomes an AI contact
            me.py(f"from server_link.node import messenger; messenger.set_ai_contact({ai.device!r}, True)")
            wait(lambda: look(ai, "messenger.ai_settings()").get("ai") == "1", 30)
            me.py(f"from server_link.node import channels; channels.send_text({mine[ai.device]['text']!r}, 'who are you')")
            wait(lambda: "AI says: who are you" in look(me, inbox), 40)
            # renames are only for the one who renames
            me.py(f"from server_link.node import messenger; messenger.rename({sis.device!r}, 'Sis')")
            self.assertEqual(look(me, people)[sis.device]["name"], "Sis")
            self.assertEqual(look(ai, people)[sis.device]["name"], "Msis")
        finally:
            for m in everyone:
                m.stop()
            ollama.shutdown()


class ExtraMachineTest(unittest.TestCase):
    """A server showing up as more machines without VMs, one of them an AI contact; and a
    channel with an end that isn't connected yet, connected later."""

    def test_extra(self):
        ollama = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=ollama.serve_forever, daemon=True).start()
        os.environ["MCOS_OLLAMA_HOST"] = f"127.0.0.1:{ollama.server_address[1]}"
        me = Machine("xme")
        try:
            me.cli("create", "Home")
            vid = me.cli("vm", "extra", "AI terminator").stdout.split("Made it: ")[1].split(".")[0]
            self.assertIn("Joined", me.cli("vm", "join", vid).stdout)
            q = "import json\nfrom server_link.node import messenger, state\nprint(json.dumps({}))"
            look = lambda expr: json.loads(me.py(q.format(expr)))  # noqa: E731
            members = look("state.network()['plan']['members']")
            ai = next(d for d, m in members.items() if m["name"] == "AI terminator")
            self.assertEqual(members[ai]["kind"], "server")
            # a channel from me to nobody yet, then connected to it
            cid = me.py("from server_link.node import admin, state\n"
                        "print(admin.add_channel('text', state.identity()['device'], ''))").strip()
            self.assertEqual(look(f"state.network()['plan']['channels'][{cid!r}]['b']"), "")
            me.py(f"from server_link.node import admin; admin.set_channel({cid!r}, b={ai!r})")
            self.assertEqual(look(f"state.network()['plan']['channels'][{cid!r}]['b']"), ai)
            # remote desktop to it (it's a server): its screen out, mouse & keyboard in; a control window here
            me.py(f"from server_link.node import remote; remote.start({ai!r})")
            vm_setup = os.path.join(me.env["XDG_DATA_HOME"], "server-link", "vms", vid, "state", "server-link",
                                    "setup.json")
            wait(lambda: "rd-screen" in read(vm_setup) and "input-here" in read(vm_setup), 30)
            wait(lambda: f"rd-v-{ai}-ctl" in look("state.setup_state()['setup']['nodes']"), 30)
            # the computer that had it left the network: pressing Remote desktop again takes it over
            me.py("from server_link.node import admin\n"
                  f"def fn(plan):\n    r = plan['members'][{ai!r}]['remote']; r['viewer'] = ''\n"
                  "    for c in (r['video'], r['input']):\n        ch = plan['channels'][c]\n"
                  f"        ch['b' if ch['a'] == {ai!r} else 'a'] = ''\n"
                  "admin._change(fn)")
            wait(lambda: not any(n.startswith("rd-v") for n in look("state.setup_state()['setup']['nodes']")), 30)
            me.py(f"from server_link.node import remote; remote.start({ai!r})")
            r = look(f"state.network()['plan']['members'][{ai!r}]['remote']")
            self.assertEqual(r["viewer"], me.device)
            self.assertEqual(look(f"state.network()['plan']['channels'][{r['video']!r}]['b']"), me.device)
            wait(lambda: f"rd-v-{ai}-ctl" in look("state.setup_state()['setup']['nodes']"), 30)
            me.py(f"from server_link.node import remote; remote.stop({ai!r})")
            wait(lambda: "rd-screen" not in read(vm_setup), 30)
            wait(lambda: not any(n.startswith("rd-") for n in look("state.setup_state()['setup']['nodes']")), 30)
            # Messenger with the extra machine as an AI contact
            me.py("from server_link.node import messenger; messenger.set_for_network(True)")
            me.py(f"from server_link.node import messenger; messenger.set_ai_contact({ai!r}, True)")
            wait(lambda: ai in look("messenger.contacts()") and "text" in look("messenger.contacts()")[ai], 40)
            to_ai = look("messenger.contacts()")[ai]["text"]
            time.sleep(3)
            inbox = "[m['text'] for m in __import__('server_link.node.channels', fromlist=['x']).messages()]"

            def asked():
                me.py(f"from server_link.node import channels; channels.send_text({to_ai!r}, 'ping')")
                return True
            wait(asked, 30)
            wait(lambda: "AI says: ping" in look(inbox), 40)
        finally:
            me.stop()
            ollama.shutdown()
