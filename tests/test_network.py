# SPDX-License-Identifier: GPL-3.0-or-later
"""A whole network on this computer: three machines (each its own home folder and its own
background service): an admin PC, a sister's PC and a server. Creating, joining with the
code, wires one way only, the person's veto and limits, the admin running the server,
files, AI and Minecraft through the wires, removing a machine."""

import http.client
import http.server
import json
import os
import shutil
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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeOllama(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({"version": "0.99", "who": self.server.who}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.end_headers()
        for word in ("Done", " by ", self.server.who):
            self.wfile.write(json.dumps({"message": {"content": word}, "model": data["model"]}).encode() + b"\n")
        self.wfile.write(b'{"done": true}\n')


def fake_local_ai(home, who):
    port = free_port()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), FakeOllama)
    srv.who = who
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    pkg = os.path.join(home, "lib", "local-ai", "mcos_local_ai")
    os.makedirs(pkg)
    open(os.path.join(pkg, "__init__.py"), "w").close()
    with open(os.path.join(pkg, "ollama.py"), "w") as f:
        f.write(f"HOST = '127.0.0.1:{port}'\ndef running():\n    return '0.99'\n"
                "def start(progress=None, amd=False):\n    pass\n")
    with open(os.path.join(pkg, "hardware.py"), "w") as f:
        f.write("from dataclasses import dataclass, field\n@dataclass\nclass Specs:\n    ram_total: int = 32\n"
                "    cpu_flags: set = field(default_factory=set)\n    gpus: list = field(default_factory=list)\n"
                "def detect(disk_path=None):\n    return Specs()\n")
    return os.path.dirname(pkg)


def fake_mcos_server(home):
    pkg = os.path.join(home, "lib", "mcos-server", "mcos_server")
    os.makedirs(pkg)
    open(os.path.join(pkg, "__init__.py"), "w").close()
    with open(os.path.join(pkg, "players.py"), "w") as f:
        f.write("def online(s):\n    return []\n")
    with open(os.path.join(pkg, "servers.py"), "w") as f:
        f.write("import os\nFLAG = os.path.expanduser('~/mc-on')\n"
                "class S:\n    id = 'survival'\n    name = 'Survival'\n    kind = 'paper'\n    mc = '1.21.11'\n"
                "    port = 25565\n    cfg = {'eula': True}\n"
                "    def state(self):\n        return 'running' if os.path.exists(FLAG) else 'stopped'\n"
                "    def properties(self):\n        return {}\n"
                "    def start(self):\n        open(FLAG, 'w').close()\n"
                "    def stop(self):\n        os.remove(FLAG)\n"
                "def all_servers():\n    return [S()]\n")
    return os.path.dirname(pkg)


class Machine:
    def __init__(self, name, server=False):
        self.name = name
        self.home = os.path.join(TMP, name)
        os.makedirs(self.home)
        self.port = free_port()
        self.env = dict(os.environ, HOME=self.home, USER=name, XDG_CONFIG_HOME=os.path.join(self.home, ".config"),
                        XDG_STATE_HOME=os.path.join(self.home, ".local/state"),
                        XDG_DATA_HOME=os.path.join(self.home, ".local/share"),
                        SERVER_LINK_PORT=str(self.port), SERVER_LINK_NAME=name.title(), SERVER_LINK_AI_PORT=str(free_port()),
                        SERVER_LINK_FILES_PORT=str(free_port()), SERVER_LINK_NO_DISCOVERY="1",
                        SERVER_LINK_TICK="0.3", MCOS_BLOCK_DIR=os.path.join(self.home, "blocked"),
                        SERVER_LINK_SERVER_MARK=os.path.join(self.home, "server-mark" if server else "no-mark"),
                        SERVER_LINK_LOCAL_AI_LIB=fake_local_ai(self.home, name),
                        SERVER_LINK_MCOS_SERVER_LIB=fake_mcos_server(self.home), PYTHONPATH=SRC)
        if server:
            open(os.path.join(self.home, "server-mark"), "w").close()
        self.device = self.py("from server_link.node import state; print(state.identity()['device'])").strip()
        self.proc = subprocess.Popen([sys.executable, os.path.join(SRC, "server-link"), "--daemon"], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def cli(self, *args, ok=True):
        r = subprocess.run([sys.executable, os.path.join(SRC, "server-link"), *args], env=self.env,
                           capture_output=True, text=True, timeout=60)
        if ok and r.returncode != 0:
            raise AssertionError(f"{self.name} {args}: {r.stderr}")
        return r

    def py(self, code):
        r = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True, timeout=60)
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
        return json.loads(self.py(f"import json\nfrom server_link.node import state\nprint(json.dumps({expr}))"))

    def local(self, method, path, port, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def files_port(self, other):
        return self.state("state.ports()")[other.device]

    def stop(self):
        self.proc.terminate()
        self.proc.wait(10)


def wait(check, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if check():
                return True
        except (AssertionError, KeyError, OSError, ValueError):
            pass
        time.sleep(0.3)
    raise AssertionError("waited too long")


class NetworkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.me = Machine("me")
        cls.sister = Machine("sister")
        cls.server = Machine("server", server=True)
        cls.all = [cls.me, cls.sister, cls.server]
        for m in cls.all:
            m.see(*[o for o in cls.all if o is not m])
        time.sleep(1.5)

    @classmethod
    def tearDownClass(cls):
        for m in cls.all:
            m.stop()
        shutil.rmtree(TMP, ignore_errors=True)

    def test_network(self):
        me, sister, server = self.me, self.sister, self.server
        out = me.cli("create", "Home").stdout
        code = out.rsplit(" ", 1)[1].strip()
        # wrong code, then the right one
        r = sister.cli("join", "ABCDE-FGHJK", "--host", f"127.0.0.1:{me.port}", ok=False)
        self.assertIn("isn't right", r.stderr)
        sister.cli("join", code.lower(), "--host", f"127.0.0.1:{me.port}")
        server.cli("join", code, "--host", f"127.0.0.1:{me.port}")
        members = me.state("state.network()['plan']['members']")
        self.assertEqual(sorted(m["name"] for m in members.values()), ["Me", "Server", "Sister"])
        self.assertEqual(members[server.device]["kind"], "server")
        # only the admin changes the plan
        r = sister.cli("wire", "Sister", "Me", "files", ok=False)
        self.assertIn("Only the network's admin", r.stderr)

        # me -> sister: send files only (no wire back)
        wire = me.cli("wire", "Me", "Sister", "files", "send=yes", "browse=none").stdout.strip()
        wait(lambda: sister.state("state.my_states()").get(wire) == "approved")
        wait(lambda: me.files_port(sister))
        port = me.files_port(sister)
        st, body = me.local("PROPFIND", "/", port, headers={"Depth": "1"})
        self.assertEqual(st, 207)
        self.assertIn(b"Send%20to%20Sister", body)
        self.assertNotIn(b"<D:href>/Shared/", body)  # (no browsing on this wire)
        self.assertEqual(me.local("PUT", "/Send%20to%20Sister/hello.txt", port, b"hi sis")[0], 201)
        with open(os.path.join(sister.home, "Server Link", "Received", "Me", "hello.txt")) as f:
            self.assertEqual(f.read(), "hi sis")
        # she can't send back: no wire, no port, and asking directly is refused
        self.assertEqual(sister.state("state.ports()"), {})
        r = sister.py("from server_link.node import peers\ntry:\n    peers.call(%r, 'GET', '/files/')\n"
                      "except peers.PeerError as e:\n    print(e)" % me.device)
        self.assertIn("may not use this machine's files", r)

        # her veto: limit, then "ask me" and a widened wire waits for her yes
        sister.py("from server_link.node import state; state.save_settings({'inbox_limit_gb': 0.00001})")
        st, body = me.local("PUT", "/Send%20to%20Sister/big.bin", port, os.urandom(50000))
        self.assertEqual(st, 507)
        self.assertIn(b"doesn't take more than", body)
        sister.py("from server_link.node import state; state.save_settings({'inbox_limit_gb': 20, 'auto_accept': False})")
        time.sleep(1)
        self.assertEqual(sister.state("state.my_states()").get(wire), "approved")  # (what she had stays)
        me.cli("wire", "Me", "Sister", "files", "send=yes", "browse=read")
        wait(lambda: sister.state("state.my_states()").get(wire) == "waiting")
        self.assertEqual(me.local("PUT", "/Send%20to%20Sister/x.txt", port, b"x")[0], 403)
        sister.cli("approve", wire)
        os.makedirs(os.path.join(sister.home, "Shared"), exist_ok=True)
        with open(os.path.join(sister.home, "Shared", "photo.txt"), "w") as f:
            f.write("p")
        try:
            wait(lambda: me.local("GET", "/Shared/photo.txt", port) == (200, b"p"))
        except AssertionError:
            print(sister.state("state.my_states()"), me.local("GET", "/Shared/photo.txt", port))
            raise
        self.assertEqual(me.local("PUT", "/Shared/new.txt", port, b"n")[0], 403)  # read only
        def say_yes():
            wait(lambda: sister.state("state.my_states()").get(wire) == "waiting")
            sister.cli("approve", wire)

        # rule nodes on the wire: look only, a size limit, a time window that's closed now, ask first
        ro = me.cli("rule", wire, "readonly").stdout.strip()
        say_yes()
        wait(lambda: me.local("PROPFIND", "/", port, headers={"Depth": "1"})[1].count(b"Send%20to") == 0)
        me.cli("unrule", ro)
        say_yes()
        size = me.cli("rule", wire, "size", "gb=0.00001").stdout.strip()
        say_yes()
        wait(lambda: me.local("PUT", "/Send%20to%20Sister/big.bin", port, os.urandom(50000))[0] == 507)
        me.cli("unrule", size)
        closed = time.strftime("%H:%M", time.localtime(time.time() + 7200))
        tw = me.cli("rule", wire, "time", f"start={closed}", f"end={closed[:2]}:59").stdout.strip()
        say_yes()
        wait(lambda: b"only works" in me.local("GET", "/Shared/photo.txt", port)[1])
        me.cli("unrule", tw)
        sister.py("from server_link.node import state; state.save_settings({'auto_accept': True})")
        me.cli("rule", wire, "ask")
        say_yes()  # (it waits for her yes even with auto-accept)
        wait(lambda: me.local("GET", "/Shared/photo.txt", port) == (200, b"p"))

        # she can say no to everything of a kind
        sister.py("from server_link.node import state; s = state.settings(); s['allow']['files'] = False; "
                  "state.save_settings({'allow': s['allow']})")
        wait(lambda: sister.state("state.my_states()").get(wire) == "blocked")
        self.assertEqual(me.local("GET", "/Shared/photo.txt", port)[0], 403)

        # the server: the admin decides, not the person at its screen
        server.py("from server_link.node import state; state.save_settings({'auto_accept': False})")
        ai_wire = me.cli("wire", "Server", "Me", "ai").stdout.strip()   # the server's big agent uses my PC's AI
        mc_wire = me.cli("wire", "Me", "Server", "minecraft", "control=yes").stdout.strip()
        wait(lambda: server.state("state.my_states()").get(mc_wire) == "approved")
        me.py("from server_link.node import admin; admin.set_managed(%r, {'allow': {'minecraft': True, 'ai': True, "
              "'files': True, 'vm': True}, 'inbox_limit_gb': 5})" % server.device)
        wait(lambda: server.state("state.settings()['inbox_limit_gb']") == 5)
        r = me.py("from server_link.node import peers\nprint(peers.call(%r, 'GET', '/api/minecraft'))" % server.device)
        self.assertIn("'state': 'stopped'", r)
        me.py("from server_link.node import peers\npeers.call(%r, 'POST', '/api/minecraft/survival/start')" % server.device)
        self.assertTrue(os.path.exists(os.path.join(server.home, "mc-on")))
        # the AI: the server sends work to my PC and gets the answer back on the same wire
        wait(lambda: me.state("state.my_states()").get(ai_wire) == "approved")
        server.py("from server_link.node import state; state.save_settings({'ai_from': %r})" % me.device)
        ai_port = int(server.env["SERVER_LINK_AI_PORT"])
        wait(lambda: server.local("GET", "/api/version", ai_port)[0] == 200)
        st, body = server.local("POST", "/api/chat", ai_port, json.dumps({"model": "small"}).encode(),
                                {"Content-Type": "application/json"})
        text = "".join(json.loads(x).get("message", {}).get("content", "") for x in body.splitlines())
        self.assertEqual(text, "Done by me")
        # and not the other way: my PC has no wire to the server's AI
        r = me.py("from server_link.node import peers\ntry:\n    peers.call(%r, 'GET', '/ai/api/version')\n"
                  "except peers.PeerError as e:\n    print(e)" % server.device)
        self.assertIn("may not use this machine's AI", r)

        # text: one way only
        me.cli("wire", "Me", "Server", "text")
        wait(lambda: me.py("from server_link.node import peers\npeers.send_text(%r, 'dinner is ready')" % server.device) == "")
        self.assertEqual(server.state("[m['text'] for m in state.messages()]"), ["dinner is ready"])
        r = server.py("from server_link.node import peers\ntry:\n    peers.send_text(%r, 'no')\n"
                      "except peers.PeerError as e:\n    print(e)" % me.device)
        self.assertIn("may not send messages", r)

        # removing a machine: it leaves by itself when it hears about it
        me.py("from server_link.node import admin; admin.remove(%r)" % sister.device)
        wait(lambda: sister.state("state.network() is None"))
        self.assertNotIn(sister.device, me.state("state.network()['plan']['members']"))


class CodeTest(unittest.TestCase):
    def test_code(self):
        sys.path.insert(0, SRC)
        from server_link import protocol
        c = protocol.new_code()
        self.assertTrue(protocol.code_ok(c))
        self.assertEqual(protocol.normalize_code(" " + protocol.format_code(c).lower() + " "), c)


if __name__ == "__main__":
    unittest.main()
