# SPDX-License-Identifier: GPL-3.0-or-later
"""The background part on each computer (server-link-agent.service, a systemd user
service started at login). It makes the paired home servers look local:

  127.0.0.1:11436        the chosen server's AI (Local AI talks to it like to its own runner)
  127.0.0.1:47830, 31…   each server's shared folders (WebDAV, in the file manager's sidebar)

and keeps track of where the servers are on the network (their addresses can change).
Only this computer can use these ports (they listen on 127.0.0.1)."""

import http.server
import signal
import socketserver
import threading

from .. import discovery, protocol, store
from ..server.webdav import body_reader
from . import servers

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "authorization"}


class Forwarder(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ServerLink"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def __getattr__(self, name):
        if name.startswith("do_"):
            return lambda: self.forward(name[3:])
        raise AttributeError(name)

    def forward(self, method):
        target = self.server.target  # (sid, prefix)
        data = servers.load()
        record = data["servers"].get(target[0]) if target[0] else None
        chunked = self.headers.get("Transfer-Encoding", "").lower() == "chunked"
        length = int(self.headers.get("Content-Length") or 0)
        if record is None:
            for _ in body_reader(self):
                pass
            return self.plain(503, "No home server is set up for this.")
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        if target[1] == "/files":
            headers["X-Server-Link-Prefix"] = "/"
        body = body_reader(self) if (chunked or length) else None
        link = self.server.links.get(target[0])
        if link is None or link.record != record:
            link = self.server.links[target[0]] = servers.Link(target[0], record)
        try:
            conn, r = link.open(method, target[1] + self.path, body=body, headers=headers,
                                timeout=900, chunked=chunked)
        except servers.LinkError as e:
            return self.plain(502, str(e))
        try:
            self.send_response(r.status, r.reason)
            length = r.getheader("Content-Length")
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            if length is None and method != "HEAD" and r.status not in (204, 304):
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                while block := r.read1(65536):
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(block), block))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            else:
                self.end_headers()
                while block := r.read1(1 << 20):
                    self.wfile.write(block)
        except OSError:
            self.close_connection = True
        finally:
            conn.close()

    def plain(self, code, text):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Listener(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, target):
        self.target = target
        self.links = {}
        super().__init__(("127.0.0.1", port), Forwarder)


class Agent:
    def __init__(self):
        self.listeners = {}  # port -> Listener
        self.stamp = None
        self.browser = None

    def wanted(self):
        data = servers.load()
        out = {}
        for sid, rec in data["servers"].items():
            if rec.get("files_port"):
                out[rec["files_port"]] = (sid, "/files")
        if data.get("ai_server") in data["servers"]:
            out[protocol.AI_PORT] = (data["ai_server"], "/ai")
        return out

    def sync(self):
        stamp = store.mtime(servers.config_path())
        if stamp == self.stamp:
            return
        self.stamp = stamp
        want = self.wanted()
        for port in list(self.listeners):
            if want.get(port) != self.listeners[port].target:
                self._close(port)
        for port, target in want.items():
            if port in self.listeners:
                continue
            try:
                lst = Listener(port, target)
            except OSError as e:
                print(f"Port {port} is taken ({e}); trying again in a moment", flush=True)
                self.stamp = None  # try again next round
                continue
            self.listeners[port] = lst
            threading.Thread(target=lst.serve_forever, daemon=True).start()

    def _close(self, port):
        lst = self.listeners.pop(port)
        lst.shutdown()
        lst.server_close()

    def run(self):
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        self.browser = discovery.Browser(servers.remember_found)
        try:
            self.browser.start()
        except Exception as e:  # noqa: BLE001 - the saved addresses still work
            print(f"Can't look for servers on the network: {e}", flush=True)
        while not stop.is_set():
            try:
                self.sync()
            except Exception as e:  # noqa: BLE001
                print(f"Server Link agent: {e}", flush=True)
            stop.wait(2)
        for port in list(self.listeners):
            self._close(port)
        if self.browser:
            self.browser.stop()


def main():
    Agent().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
