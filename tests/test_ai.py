# SPDX-License-Identifier: GPL-3.0-or-later
"""Connected AI: one computer is switched to be the network's AI; on the other one, the MCOS
assistant's file appears by itself and 127.0.0.1:<port> answers like an Ollama, passing every call
(a streamed chat too) to the AI computer's runner. Calls the assistant doesn't need are refused.
Switching it off takes the file away again."""

import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, free_port, wait  # noqa: E402
from test_phone import JAR, Phone  # noqa: E402

from server_link.node import ai  # noqa: E402

direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class FakeOllama(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    asked = []

    def log_message(self, *a):
        pass

    def parse_request(self):
        """Like the real Ollama: a call for a name it doesn't know gets an empty 403."""
        if not super().parse_request():
            return False
        if self.headers.get("Host", "").rsplit(":", 1)[0] in ("localhost", "127.0.0.1"):
            return True
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def do_GET(self):
        body = json.dumps({"version": "9.9.9"} if self.path == "/api/version" else {"models": [{"name": "quick"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        got = json.loads(self.rfile.read(n))
        FakeOllama.asked.append((self.path, got))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        for word in ("Hello", " from", " the", " big", " PC"):
            self.wfile.write(json.dumps({"message": {"content": word}, "done": False}).encode() + b"\n")
            self.wfile.flush()
        self.wfile.write(json.dumps({"done": True}).encode() + b"\n")
        self.close_connection = True

    def do_DELETE(self):
        self.do_POST()


class AiTest(unittest.TestCase):
    def test_connected_ai(self):
        runner = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=runner.serve_forever, daemon=True).start()
        os.environ["SERVER_LINK_AI_RUNNER"] = f"127.0.0.1:{runner.server_port}"
        big_port, laptop_port = free_port(), free_port()
        os.environ["SERVER_LINK_AI_PORT"] = str(big_port)
        big = Machine("bigpc")
        os.environ["SERVER_LINK_AI_PORT"] = str(laptop_port)
        os.environ.pop("SERVER_LINK_AI_RUNNER")
        laptop = Machine("laptop")
        try:
            big.see(laptop)
            laptop.see(big)
            big.ready()
            laptop.ready()
            code = big.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            laptop.cli("join", code, "--host", f"127.0.0.1:{big.port}")
            link = os.path.join(laptop.home, ".config", "server-link", "local-ai.json")
            # nobody is an AI yet: nothing for the assistant, and the proxy says so
            try:
                direct.open(f"http://127.0.0.1:{laptop_port}/api/version", timeout=10)
                self.fail("answered with no AI in the network")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 503)
            self.assertFalse(os.path.exists(link))
            # one click on the big PC
            big.py("from server_link.node import ai; ai.set_here(True)")
            wait(lambda: os.path.exists(link), 60)
            with open(link) as f:
                data = json.load(f)
            self.assertEqual(data["name"], "Bigpc")
            self.assertEqual(data["host"], f"127.0.0.1:{laptop_port}")
            self.assertIn("cpu_threads", data["specs"])
            base = f"http://{data['host']}"
            with direct.open(base + "/api/version", timeout=20) as r:
                self.assertEqual(json.load(r)["version"], "9.9.9")
            req = urllib.request.Request(base + "/api/chat", data=json.dumps(
                {"model": "quick", "messages": [{"role": "user", "content": "hi"}]}).encode(),
                headers={"Content-Type": "application/json"})
            with direct.open(req, timeout=20) as r:
                lines = [json.loads(x) for x in r.read().splitlines() if x.strip()]
            self.assertEqual("".join(x.get("message", {}).get("content", "") for x in lines), "Hello from the big PC")
            self.assertEqual(FakeOllama.asked[-1][0], "/api/chat")
            # and on an address of its own, for teams of AIs that use several computers
            with open(os.path.join(os.path.dirname(link), "ai-computers.json")) as f:
                rows = json.load(f)["computers"]
            self.assertEqual([(r["name"], r["server"]) for r in rows], [("Bigpc", big.device)])
            self.assertNotEqual(rows[0]["host"], data["host"])
            with direct.open(f"http://{rows[0]['host']}/api/version", timeout=20) as r:
                self.assertEqual(json.load(r)["version"], "9.9.9")
            self.kept_ready()
            # what the assistant doesn't need isn't passed on
            try:
                direct.open(urllib.request.Request(base + "/api/create", data=b"{}"), timeout=20)
                self.fail("a refused call went through")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 403)
            if os.path.exists(JAR):
                self.phone(big, code)
            # off again: the file goes
            big.py("from server_link.node import ai; ai.set_here(False)")
            wait(lambda: not os.path.exists(link), 200)
        finally:
            for m in (big, laptop):
                m.stop()
            runner.shutdown()

    def test_several_ai_computers(self):
        """Each gets its own address and is called there; one that goes away leaves the list."""
        home = tempfile.mkdtemp()
        on = {"b": {"ready": True, "specs": {"cpu_threads": 8}}, "a": {"ready": True, "specs": {}},
              "slow": {"ready": False}}
        called = []

        def no(self, device):
            called.append(device)
            raise ai.peers.PeerError("off")
        with mock.patch.object(ai, "network_ais", lambda: on), mock.patch.object(ai, "name_of", str.upper), \
                mock.patch.object(ai.paths, "config", lambda: home), mock.patch.object(ai.Ready, "take", no):
            c = ai.Computers()

            def rows():
                c.keep()
                with open(c.path()) as f:
                    return json.load(f)["computers"]
            first = rows()
            self.assertEqual([(r["name"], r["specs"]) for r in first], [("A", {}), ("B", {"cpu_threads": 8})])
            self.assertEqual(rows(), first, "the addresses stay")
            for r in first:
                with self.assertRaises(urllib.error.HTTPError):
                    direct.open(f"http://{r['host']}/api/version", timeout=10)
            self.assertEqual(called, ["a", "b"])
            del on["a"]
            self.assertEqual(rows(), first[1:])
            on.clear()
            self.assertEqual(rows(), [])

    def kept_ready(self):
        """A connection kept for the next call is used, and one that died meanwhile isn't."""
        ready = ai.Ready()
        made = []

        def new(device):
            ours, theirs = socket.socketpair()
            made.append((ours, theirs))
            return ours
        with mock.patch.object(ai, "open_ai", new):
            ready.refill("pc")
            self.assertIs(ready.take("pc"), made[0][0])   # the kept one
            self.assertIs(ready.take("pc"), made[1][0])   # none kept: a new one
            ready.refill("pc")
            made[2][1].close()                            # the AI computer hung up
            self.assertIs(ready.take("pc"), made[3][0])
            ready.refill("pc")
            self.assertIs(ready.take("other"), made[5][0])  # another computer is the AI now
            ready.refill("pc")
            ready.since -= ai.Ready.KEEP
            self.assertIs(ready.take("pc"), made[7][0])   # too old
        for pair in made:
            for s in pair:
                s.close()

    def phone(self, big, code):
        """A phone finds the AI and reaches it too (MCOS AI's phone app goes through it)."""
        phone = Phone("Pocket")
        phone.join(code, big)
        phone.run()
        try:
            phone.do(f"found {big.device} 127.0.0.1 {big.port}")
            ais = phone.do("ais", want="ais")["ais"]
            self.assertEqual([(a["name"], a["ready"]) for a in ais], [("Bigpc", True)])
            got = phone.do(f"ai {big.device} /api/version", want="status")
            self.assertEqual((got["status"], json.loads(got["body"])["version"]), (200, "9.9.9"))
            self.assertEqual(phone.do(f"ai {big.device} /api/create", want="status")["status"], 403)
        finally:
            phone.stop()


if __name__ == "__main__":
    unittest.main()
