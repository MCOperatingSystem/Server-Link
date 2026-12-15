# SPDX-License-Identifier: GPL-3.0-or-later
"""Server Link end to end on this computer: a home server, pairing, the agent's
forwarders, files over WebDAV, the AI passthrough and the Minecraft list."""

import http.client
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

TMP = tempfile.mkdtemp(prefix="server-link-test-")
os.environ["HOME"] = TMP
for var, sub in (("XDG_CONFIG_HOME", ".config"), ("XDG_STATE_HOME", ".local/state"),
                 ("XDG_DATA_HOME", ".local/share"), ("XDG_CACHE_HOME", ".cache")):
    os.environ[var] = os.path.join(TMP, sub)
os.environ["SERVER_LINK_LOCAL_AI_LIB"] = os.path.join(TMP, "no-local-ai")
os.environ["SERVER_LINK_MCOS_SERVER_LIB"] = os.path.join(TMP, "fake-mcos-server")
os.environ["MCOS_BLOCK_DIR"] = os.path.join(TMP, "blocked")

from server_link import protocol  # noqa: E402
from server_link.client import agent as agentmod  # noqa: E402
from server_link.client import servers  # noqa: E402
from server_link.server import ai, config, daemon  # noqa: E402


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeOllama(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({"version": "0.99", "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.end_headers()
        for word in ("Hello", " there"):
            self.wfile.write(json.dumps({"message": {"content": word}, "model": data["model"]}).encode() + b"\n")
            self.wfile.flush()
        self.wfile.write(json.dumps({"done": True}).encode() + b"\n")


def fake_libs():
    """A fake Local AI (Ollama on a free port) and a fake MC OS Server."""
    ollama_port = free_port()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", ollama_port), FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    lib = os.environ["SERVER_LINK_LOCAL_AI_LIB"] = os.path.join(TMP, "local-ai")
    pkg = os.path.join(lib, "mcos_local_ai")
    os.makedirs(pkg)
    open(os.path.join(pkg, "__init__.py"), "w").close()
    with open(os.path.join(pkg, "ollama.py"), "w") as f:
        f.write(f"HOST = '127.0.0.1:{ollama_port}'\n"
                "def running():\n    return '0.99'\n"
                "def start(progress=None, amd=False):\n    pass\n")
    with open(os.path.join(pkg, "hardware.py"), "w") as f:
        f.write("from dataclasses import dataclass, field\n"
                "@dataclass\nclass Specs:\n    ram_total: int = 32\n    cpu_flags: set = field(default_factory=set)\n"
                "    gpus: list = field(default_factory=list)\n"
                "def detect(disk_path=None):\n    return Specs(cpu_flags={'avx2'})\n")
    ai.LIB = lib
    mc = os.path.join(os.environ["SERVER_LINK_MCOS_SERVER_LIB"], "mcos_server")
    os.makedirs(mc)
    open(os.path.join(mc, "__init__.py"), "w").close()
    with open(os.path.join(mc, "players.py"), "w") as f:
        f.write("def online(s):\n    return ['Alex']\n")
    with open(os.path.join(mc, "servers.py"), "w") as f:
        f.write("STARTED = []\n"
                "class S:\n    id = 'survival'\n    name = 'Survival'\n    kind = 'paper'\n    mc = '1.21.11'\n"
                "    port = 25565\n    cfg = {'eula': True}\n"
                "    def state(self):\n        return 'running' if STARTED else 'stopped'\n"
                "    def properties(self):\n        return {'max-players': '10'}\n"
                "    def start(self):\n        STARTED.append(1)\n"
                "    def stop(self):\n        STARTED.clear()\n"
                "def all_servers():\n    return [S()]\n")


class LinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fake_libs()
        cls.state = daemon.State()
        cls.state.settings["port"] = free_port()
        cls.srv = daemon.bind(cls.state, "127.0.0.1")
        cls.port = cls.state.port
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        protocol.FILES_FIRST_PORT = free_port()
        protocol.AI_PORT = free_port()
        agentmod.protocol.AI_PORT = protocol.AI_PORT

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        shutil.rmtree(TMP, ignore_errors=True)

    def pair(self):
        code = config.start_pairing()
        return servers.pair("127.0.0.1", self.port, protocol.format_code(code).lower())

    def test_1_hello_and_refusals(self):
        info, fp = servers.hello("127.0.0.1", self.port)
        self.assertEqual(info["app"], "server-link")
        self.assertEqual(fp, self.state.fingerprint)
        # no code waiting
        config.stop_pairing()
        with self.assertRaises(servers.LinkError) as e:
            servers.pair("127.0.0.1", self.port, "ABCDEFGHJK")
        self.assertIn("isn't waiting", str(e.exception))
        # wrong codes: the 5th kills the code
        code = config.start_pairing()
        wrong = "".join("2" if c != "2" else "3" for c in code)
        for i in range(protocol.CODE_TRIES):
            with self.assertRaises(servers.LinkError):
                servers.pair("127.0.0.1", self.port, wrong)
        with self.assertRaises(servers.LinkError) as e:
            servers.pair("127.0.0.1", self.port, code)
        self.assertIn("isn't waiting", str(e.exception))
        # badly typed
        with self.assertRaises(servers.LinkError) as e:
            servers.pair("127.0.0.1", self.port, "123")
        self.assertIn("10 letters", str(e.exception))
        # not paired: no info
        link = servers.Link("x", {"name": "S", "token": "nope", "fingerprint": fp, "host": "127.0.0.1",
                                  "port": self.port})
        with self.assertRaises(servers.LinkError) as e:
            link.call("GET", "/api/info")
        self.assertIn("pair it again", str(e.exception))
        # a different certificate at the address
        link.record = dict(link.record, fingerprint="00" * 32)
        with self.assertRaises(servers.LinkError) as e:
            link.call("GET", "/api/info")
        self.assertIn("Another computer", str(e.exception))

    def test_2_pair_and_use(self):
        sid = self.pair()
        data = servers.load()
        self.assertIn(sid, data["servers"])
        self.assertEqual(oct(os.stat(servers.config_path()).st_mode & 0o777), "0o600")
        self.assertIsNone(config.pairing())  # the code is used up
        link = servers.Link(sid, data["servers"][sid])
        info = link.call("GET", "/api/info")
        self.assertEqual(set(info["services"]), {"ai", "minecraft", "files"})
        self.assertEqual(info["services"]["ai"]["specs"]["cpu_flags"], ["avx2"])
        mc = link.call("GET", "/api/minecraft")
        self.assertEqual(mc["servers"][0]["state"], "stopped")
        link.call("POST", "/api/minecraft/survival/start")
        mc = link.call("GET", "/api/minecraft")
        self.assertEqual((mc["servers"][0]["state"], mc["servers"][0]["players"]), ("running", 1))
        with self.assertRaises(servers.LinkError):
            link.call("POST", "/api/minecraft/gone/start")

        # the agent: files and AI through 127.0.0.1
        servers.set_ai_server(sid, info["services"]["ai"]["specs"])
        with open(servers.local_ai_path()) as f:
            self.assertEqual(json.load(f)["host"], f"127.0.0.1:{protocol.AI_PORT}")
        agent = agentmod.Agent()
        agent.sync()
        try:
            self._files(data["servers"][sid]["files_port"])
            self._ai(protocol.AI_PORT)
        finally:
            for port in list(agent.listeners):
                agent._close(port)

        # turning a service off on the server
        s = config.load()
        s["minecraft"] = False
        config.save(s)
        time.sleep(0.01)
        os.utime(config.settings_path())
        with self.assertRaises(servers.LinkError) as e:
            link.call("GET", "/api/minecraft")
        self.assertIn("doesn't share", str(e.exception))

        # forgetting
        servers.forget(sid)
        self.assertNotIn(sid, servers.load()["servers"])
        self.assertEqual(config.devices(), {})
        self.assertFalse(os.path.exists(servers.local_ai_path()))

    def _req(self, port, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r

    def _files(self, port):
        shared = os.path.join(TMP, "Shared")
        self.assertTrue(os.path.isdir(shared))
        st, body, _ = self._req(port, "PROPFIND", "/", headers={"Depth": "1"})
        self.assertEqual(st, 207)
        self.assertIn(b"<D:href>/Shared/</D:href>", body)
        self.assertEqual(self._req(port, "MKCOL", "/Shared/Worlds")[0], 201)
        payload = os.urandom(3 * 1024 * 1024)
        self.assertEqual(self._req(port, "PUT", "/Shared/Worlds/my%20world.zip", payload)[0], 201)
        with open(os.path.join(shared, "Worlds", "my world.zip"), "rb") as f:
            self.assertEqual(f.read(), payload)
        st, body, _ = self._req(port, "GET", "/Shared/Worlds/my%20world.zip")
        self.assertEqual((st, body), (200, payload))
        st, body, r = self._req(port, "GET", "/Shared/Worlds/my%20world.zip", headers={"Range": "bytes=10-19"})
        self.assertEqual((st, body), (206, payload[10:20]))
        # chunked upload (some file managers)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("PUT", "/Shared/notes.txt", body=iter([b"hello ", b"world"]), encode_chunked=True)
        self.assertEqual(c.getresponse().status, 201)
        c.close()
        with open(os.path.join(shared, "notes.txt")) as f:
            self.assertEqual(f.read(), "hello world")
        st, body, _ = self._req(port, "PROPFIND", "/Shared/Worlds/", headers={"Depth": "1"})
        self.assertIn(b"<D:href>/Shared/Worlds/my%20world.zip</D:href>", body)
        st, *_ = self._req(port, "MOVE", "/Shared/notes.txt",
                           headers={"Destination": f"http://127.0.0.1:{port}/Shared/Worlds/notes.txt"})
        self.assertEqual(st, 201)
        self.assertTrue(os.path.exists(os.path.join(shared, "Worlds", "notes.txt")))
        # nothing outside the shared folders
        os.symlink("/etc", os.path.join(shared, "escape"))
        self.assertEqual(self._req(port, "GET", "/Shared/escape/hostname")[0], 403)
        self.assertEqual(self._req(port, "GET", "/Shared/../../etc/hostname")[0], 403)
        st, body, _ = self._req(port, "PROPFIND", "/Shared/", headers={"Depth": "1"})
        self.assertNotIn(b"escape", body)
        self.assertEqual(self._req(port, "DELETE", "/Shared")[0], 403)
        self.assertEqual(self._req(port, "DELETE", "/Shared/Worlds")[0], 204)
        self.assertFalse(os.path.exists(os.path.join(shared, "Worlds")))

    def _ai(self, port):
        st, body, _ = self._req(port, "GET", "/api/version")
        self.assertEqual(json.loads(body), {"version": "0.99", "path": "/api/version"})
        st, body, _ = self._req(port, "POST", "/api/chat", json.dumps({"model": "m"}).encode(),
                                {"Content-Type": "application/json"})
        lines = [json.loads(x) for x in body.splitlines()]
        self.assertEqual("".join(x.get("message", {}).get("content", "") for x in lines), "Hello there")


class CodeTest(unittest.TestCase):
    def test_code(self):
        c = protocol.new_code()
        self.assertTrue(protocol.code_ok(c))
        self.assertEqual(protocol.normalize_code(" " + protocol.format_code(c).lower() + " "), c)
        self.assertFalse(protocol.code_ok("O" * 10))

    def test_proofs_bind_certificate(self):
        a = protocol.client_proof("ABCDEFGHJK", "f1", "n" * 16)
        self.assertNotEqual(a, protocol.client_proof("ABCDEFGHJK", "f2", "n" * 16))


if __name__ == "__main__":
    unittest.main()
