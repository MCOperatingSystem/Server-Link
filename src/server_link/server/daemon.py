# SPDX-License-Identifier: GPL-3.0-or-later
"""The home server's background service (server-link-server.service, a systemd user
service, so it runs as the person whose Minecraft servers and AI models it shares).

Everything goes over HTTPS with the server's own certificate on one port (47820):
  GET  /api/hello                     who this is (anyone on the network may ask)
  POST /api/pair                      a device pairs with the code shown on the server
  -- paired devices only (Authorization: Bearer TOKEN) --
  GET  /api/info                      name, what's shared, the server's hardware
  GET  /api/minecraft                 the Minecraft servers
  POST /api/minecraft/ID/start|stop
  POST /api/forget                    the device unpairs itself
  *    /ai/...                        Local AI's Ollama (its own API, passed through)
  *    /files/...                     the shared folders (WebDAV)
"""

import http.server
import json
import os
import signal
import socket
import socketserver
import ssl
import threading
import time
import urllib.error

from .. import discovery, paths, protocol, store, tls
from . import ai, config, minecraft, webdav

HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
               "trailers", "transfer-encoding", "upgrade", "host", "authorization", "content-length"}


class State:
    """What the running service knows: settings (read again when the file changes)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.settings = config.load()
        self.stamp = store.mtime(config.settings_path())
        cert, key = tls.ensure_cert(config.cert_folder())
        self.cert, self.key = cert, key
        self.fingerprint = tls.fingerprint_file(cert)
        self.announcer = None
        self.port = None

    def current(self):
        stamp = store.mtime(config.settings_path())
        if stamp != self.stamp:
            with self.lock:
                old_name = self.settings.get("name")
                self.settings = config.load()
                self.stamp = stamp
                if self.announcer and self.settings.get("name") != old_name:
                    self.announcer.update(self.settings.get("name"))
                if self.settings.get("ai"):
                    ai.prepare_in_background()
        return self.settings

    def services(self):
        s = self.current()
        return [k for k in ("ai", "minecraft", "files") if s.get(k)]


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ServerLink"
    sys_version = ""
    state: State = None

    def log_message(self, fmt, *args):  # (the journal doesn't need every request)
        pass

    # ------------------------------------------------------------------ helpers
    def json_reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error(self, code, message):
        self.json_reply(code, {"error": message})

    def read_json(self, limit=65536):
        n = int(self.headers.get("Content-Length") or 0)
        self._drained = True
        if n > limit:
            raise ValueError("too big")
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {}

    def device(self):
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token and auth.lower().startswith("basic "):  # (file managers ask with a password)
            import base64
            try:
                token = base64.b64decode(auth[6:]).decode().partition(":")[2]
            except ValueError:
                token = ""
        did, dev = config.device_for(token)
        if did:
            config.touch_device(did)
        return did

    # ------------------------------------------------------------------ routing
    def route(self, method):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/hello" and method == "GET":
                s = self.state.current()
                return self.json_reply(200, {"app": protocol.APP, "id": s["id"], "name": s["name"],
                                             "version": paths.version(), "services": self.state.services()})
            if path == "/api/pair" and method == "POST":
                return self.pair()
            did = self.device()
            if not did:
                webdav._drain(self)
                if path.startswith("/files"):
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="Server Link"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self.error(401, "This computer isn't paired with the server anymore. Pair it again.")
            if path == "/api/info" and method == "GET":
                return self.info()
            if path == "/api/forget" and method == "POST":
                webdav._drain(self)
                config.remove_device(did)
                return self.json_reply(200, {"ok": True})
            if path == "/api/minecraft" and method == "GET":
                if not self.state.current().get("minecraft"):
                    return self.error(403, "The server doesn't share its Minecraft servers.")
                return self.json_reply(200, minecraft.listing())
            if path.startswith("/api/minecraft/") and method == "POST":
                webdav._drain(self)
                return self.minecraft_action(path)
            if path == "/ai" or path.startswith("/ai/"):
                return self.ai_proxy(method, path[3:] or "/")
            if path == "/files" or path.startswith("/files/"):
                s = self.state.current()
                if not s.get("files"):
                    webdav._drain(self)
                    return self.error(403, "The server doesn't share files.")
                # (through the computer's own forwarder the folders are at "/")
                prefix = "/" if self.headers.get("X-Server-Link-Prefix") == "/" else "/files/"
                return webdav.Drive(config.folders(s)).handle(self, method, path[len("/files"):], prefix)
            webdav._drain(self)
            return self.error(404, "Not here.")
        except (ConnectionError, ssl.SSLError, BrokenPipeError):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001 - one bad request mustn't stop the service
            try:
                self.error(500, f"Something went wrong on the server: {e}")
            except OSError:
                self.close_connection = True

    def pair(self):
        data = self.read_json()
        p = config.pairing()
        if not p:
            return self.error(409, "The server isn't waiting for a device. On the server, press "
                                   "\"Pair a device\" in Server Link Server first.")
        nonce = str(data.get("nonce") or "")
        if len(nonce) < 16 or not protocol.same(
                str(data.get("proof") or ""), protocol.client_proof(p["code"], self.state.fingerprint, nonce)):
            config.pairing_failed()
            left = protocol.CODE_TRIES - p.get("tries", 0) - 1
            if left <= 0:
                return self.error(403, "That code was wrong too often. On the server, press \"Pair a device\" again for a new code.")
            return self.error(403, "That code isn't right. Check it on the server's screen and try again.")
        name = str(data.get("name") or "A computer")[:80]
        token = config.add_device(name)
        config.pairing_done(name)
        s = self.state.current()
        return self.json_reply(200, {"token": token, "id": s["id"], "name": s["name"],
                                     "proof": protocol.server_proof(p["code"], self.state.fingerprint, nonce, token)})

    def info(self):
        s = self.state.current()
        out = {"id": s["id"], "name": s["name"], "version": paths.version(), "services": {}}
        if s.get("ai"):
            st = ai.status()
            out["services"]["ai"] = {"ready": st.get("ready", False), "message": st.get("message", ""),
                                     "installed": ai.installed(), "specs": ai.specs()}
        if s.get("minecraft"):
            out["services"]["minecraft"] = {"installed": minecraft.installed()}
        if s.get("files"):
            out["services"]["files"] = {"folders": sorted(config.folders(s))}
        out["addresses"] = discovery.lan_addresses()
        return self.json_reply(200, out)

    def minecraft_action(self, path):
        if not self.state.current().get("minecraft"):
            return self.error(403, "The server doesn't share its Minecraft servers.")
        parts = path.split("/")
        if len(parts) != 5 or parts[4] not in ("start", "stop"):
            return self.error(404, "Not here.")
        try:
            (minecraft.start if parts[4] == "start" else minecraft.stop)(parts[3])
        except (LookupError, RuntimeError) as e:
            return self.error(409, str(e))
        return self.json_reply(200, {"ok": True})

    def ai_proxy(self, method, rest):
        if not self.state.current().get("ai"):
            webdav._drain(self)
            return self.error(403, "The server doesn't share its AI.")
        body = b"".join(webdav.body_reader(self)) if method in ("POST", "PUT", "DELETE", "PATCH") else None
        self._drained = True
        if not ai.installed():
            return self.error(503, ai.status()["message"])
        if not ai.running() and not ai.ensure(block=True):
            return self.error(503, ai.status()["message"] or "The AI on the server isn't ready.")
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        query = "?" + self.path.split("?", 1)[1] if "?" in self.path else ""
        try:
            upstream = ai.open_upstream(method, rest + query, body, headers)
        except urllib.error.HTTPError as e:
            upstream = e
        except OSError as e:
            return self.error(502, f"The AI on the server didn't answer: {e}")
        with upstream:
            self.send_response(upstream.status if hasattr(upstream, "status") else upstream.code)
            for k, v in upstream.headers.items():
                if k.lower() not in HOP_HEADERS:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            # line by line: Ollama streams its answers as JSON lines
            while True:
                block = upstream.read1(65536) if hasattr(upstream, "read1") else upstream.read(65536)
                if not block:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(block), block))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")

    def __getattr__(self, name):
        if name.startswith("do_"):
            return lambda: self.route(name[3:])
        raise AttributeError(name)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, context):
        self.context = context
        super().__init__(address, handler)

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(30)
        return sock, addr

    def finish_request(self, request, client_address):
        # TLS handshake in the request's own thread (a slow client mustn't hold the others up)
        try:
            wrapped = self.context.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            wrapped.settimeout(600)
            super().finish_request(wrapped, client_address)
        finally:
            wrapped.close()

    def handle_error(self, request, client_address):
        pass  # (a dropped connection or a stray scan: nothing to report)


def bind(state, host="0.0.0.0"):
    port = int(state.settings.get("port") or protocol.PORT)
    handler = type("BoundHandler", (Handler,), {"state": state})
    ctx = tls.server_context(state.cert, state.key)
    last = None
    for p in range(port, port + 20):
        try:
            srv = Server((host, p), handler, ctx)
            state.port = p
            return srv
        except OSError as e:
            last = e
    raise OSError(f"No free port for Server Link: {last}")


def write_status(state, running=True, message=""):
    store.save(config.status_path(), {"running": running, "port": state.port, "pid": os.getpid(),
                                      "time": time.time(), "message": message})


def main(host="0.0.0.0", announce=True):
    state = State()
    srv = bind(state, host)
    if announce:
        state.announcer = discovery.Announcer(state.settings["id"], state.settings["name"], state.port,
                                              paths.version())
        try:
            state.announcer.start()
        except Exception as e:  # noqa: BLE001 - still reachable by address
            print(f"Can't announce on the network: {e}", flush=True)
            state.announcer = None
    if state.settings.get("ai"):
        ai.prepare_in_background()
    write_status(state)
    print(f"Server Link: sharing on port {state.port} as \"{state.settings['name']}\"", flush=True)

    stop = threading.Event()

    def bye(*_):
        stop.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)

    def watch():  # the network can change (new address from the router, Wi-Fi back)
        while not stop.wait(30):
            state.current()
            if state.announcer:
                state.announcer.update()
    threading.Thread(target=watch, daemon=True).start()
    try:
        srv.serve_forever()
    finally:
        if state.announcer:
            state.announcer.stop()
        write_status(state, running=False)
    return 0


if __name__ == "__main__":
    socket.setdefaulttimeout(None)
    raise SystemExit(main())
