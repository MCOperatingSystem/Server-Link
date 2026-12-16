# SPDX-License-Identifier: GPL-3.0-or-later
"""The background service on every machine (server-link.service, a systemd user service,
so it shares what its user has: Minecraft servers, AI models, folders).

It answers the other machines of the network on one port (47820, HTTPS where both sides
show the network's certificate):
  GET  /net/hello                    who this is (anyone on the local network may ask)
  POST /net/join                     a machine joins with the network code (admin only)
  -- members only --
  GET  /net/plan, POST /net/plan     the plan signed by the admin (passed on by everyone)
  GET  /net/state                    this machine's answers, limits and what it can share
  POST /net/leave                    a member leaves (admin only)
  GET  /api/minecraft, POST /api/minecraft/ID/start|stop
  *    /ai/...                       Local AI's Ollama
  *    /files/...                    its folders and its inbox (WebDAV)
Everything a member asks for needs an approved wire from that member to this machine.

It also makes the other machines look local to this one's apps:
  127.0.0.1:11436       the AI of the machine chosen in Server Link (Local AI uses it)
  127.0.0.1:47840, 41…  each machine's folders this one may open (in the file manager)
and keeps the plan the same everywhere."""

import http.server
import json
import os
import shutil
import signal
import socketserver
import ssl
import subprocess
import threading
import time
import urllib.error

from .. import crypto, discovery, paths, protocol, store
from . import ai, minecraft, peers, state, webdav

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "authorization", "content-length"}


class Node:
    """What the running service holds: the TLS setup for the current network."""

    def __init__(self):
        self.lock = threading.Lock()
        self.port = None
        self.context = None
        self.stamps = None
        self.join_fails = []
        self.notified = set()
        self.reload()

    def reload(self):
        ident = state.identity()
        net = state.network()
        cert = net["cert"] if net else ident["cert"]
        if net:
            context = crypto.server_context(state.tls_folder(), cert, ident["key"], net["ca"])
        else:
            context = crypto.server_context(os.path.join(state.tls_folder(), "alone"), cert, ident["key"])
        # (the fingerprint of the certificate this context shows: joining proofs cover it)
        self.context = (context, crypto.fingerprint_der(ssl.PEM_cert_to_DER_cert(cert)))
        self.stamps = state.stamps()
        return net

    def props(self):
        net = state.network()
        ident = state.identity()
        plan = (net or {}).get("plan") or {}
        me = plan.get("members", {}).get(ident["device"], {})
        return {"name": me.get("name") or state.nice_hostname(), "kind": state.kind(),
                "net": plan.get("network", {}).get("id", ""), "netname": plan.get("network", {}).get("name", ""),
                "admin": "1" if state.is_admin(net) else "", "v": paths.version()}


def _send_json(h, code, data):
    body = json.dumps(data).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ServerLink"
    sys_version = ""
    node: Node = None

    def log_message(self, fmt, *args):
        pass

    def __getattr__(self, name):
        if name.startswith("do_"):
            return lambda: self.route(name[3:])
        raise AttributeError(name)

    def refuse(self, who, service, message):
        return self.error(403, state.why_not(who, service) or message)

    def error(self, code, message):
        webdav._drain(self)
        _send_json(self, code, {"error": message})

    def read_json(self, limit=262144):
        n = int(self.headers.get("Content-Length") or 0)
        self._drained = True
        if n > limit:
            raise ValueError("too big")
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {}

    def route(self, method):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/net/hello" and method == "GET":
                return _send_json(self, 200, dict(self.node.props(), app=protocol.APP,
                                                  device=state.identity()["device"]))
            if path == "/net/join" and method == "POST":
                return self.join()
            net = state.network()
            who = crypto.peer_device(self.connection)
            if not net or not who or who not in net["plan"].get("members", {}):
                return self.error(401, "This machine isn't (or isn't anymore) in this network.")
            if path == "/net/plan" and method == "GET":
                return _send_json(self, 200, {"plan": net["plan"], "signature": net["signature"]})
            if path == "/net/plan" and method == "POST":
                data = self.read_json(4 << 20)
                taken = state.adopt(data.get("plan") or {}, data.get("signature") or "")
                return _send_json(self, 200, {"taken": taken})
            if path == "/net/state" and method == "GET":
                return _send_json(self, 200, describe(net))
            if path == "/net/leave" and method == "POST":
                webdav._drain(self)
                if not state.is_admin(net):
                    return self.error(403, "Only the network's admin can take a machine out.")
                remove_member(net, who)
                return _send_json(self, 200, {"ok": True})
            if path == "/api/text" and method == "POST":
                if not state.allowed(who, "text"):
                    return self.refuse(who, "text", "You may not send messages to this machine.")
                text = str(self.read_json().get("text") or "").strip()[:4000]
                if not text:
                    return self.error(400, "An empty message.")
                state.add_message(who, text, sent=False)
                notify(peers.name_of(who), text)
                return _send_json(self, 200, {"ok": True})
            if path == "/api/minecraft" and method == "GET":
                if not state.allowed(who, "minecraft"):
                    return self.refuse(who, "minecraft", "You may not see this machine's Minecraft servers.")
                return _send_json(self, 200, minecraft.listing())
            if path.startswith("/api/minecraft/") and method == "POST":
                webdav._drain(self)
                return self.minecraft_action(who, path)
            if path == "/ai" or path.startswith("/ai/"):
                return self.ai_proxy(who, method, path[3:] or "/")
            if path == "/files" or path.startswith("/files/"):
                link = state.allowed(who, "files")
                if not link:
                    return self.refuse(who, "files", "You may not use this machine's files.")
                prefix = "/" if self.headers.get("X-Server-Link-Prefix") == "/" else "/files/"
                return webdav.Drive(drive_for(net, who, link)).handle(self, method, path[len("/files"):], prefix)
            return self.error(404, "Not here.")
        except (ConnectionError, ssl.SSLError, BrokenPipeError):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001 - one bad request mustn't stop the service
            try:
                self.error(500, f"Something went wrong on that machine: {e}")
            except OSError:
                self.close_connection = True

    # ------------------------------------------------------------------ joining
    def join(self):
        data = self.read_json()
        net = state.network()
        if not state.is_admin(net):
            return self.error(409, "This machine isn't a network's admin.")
        now = time.time()
        fails = [t for t in self.node.join_fails if now - t < protocol.LOCK_MINUTES * 60]
        self.node.join_fails = fails
        if len(fails) >= protocol.CODE_TRIES:
            return self.error(429, f"The code was typed wrong too often. Wait {protocol.LOCK_MINUTES} "
                                   "minutes, then try again.")
        pub = str(data.get("public_key") or "")
        nonce = str(data.get("nonce") or "")
        fp = self.connection.shown_fingerprint  # (the certificate the joiner saw)
        if len(nonce) < 16 or not pub or not protocol.same(
                str(data.get("proof") or ""), protocol.join_proof(net["code"], fp, nonce, pub)):
            self.node.join_fails.append(now)
            return self.error(403, "That network code isn't right. Check it with the network's admin.")
        try:
            did, cert = crypto.issue(crypto.load_key(net["ca_key"]), crypto.load_cert(net["ca"]), pub)
        except ValueError:
            return self.error(400, "That machine's key can't be used.")
        plan = json.loads(json.dumps(net["plan"]))
        kind = data.get("kind") if data.get("kind") in protocol.KINDS else "pc"
        old = plan["members"].get(did, {})
        n = len(plan["members"])
        plan["members"][did] = {"name": str(data.get("name") or "A computer")[:60], "kind": kind,
                                "x": old.get("x", 260 * (n % 4)), "y": old.get("y", 200 * (n // 4))}
        net = state.sign_plan(net, plan)
        cert_text = crypto.cert_pem(cert)
        return _send_json(self, 200, {"ca": net["ca"], "cert": cert_text, "plan": net["plan"],
                                      "signature": net["signature"],
                                      "proof": protocol.admin_proof(net["code"], fp, nonce, cert_text)})

    # ------------------------------------------------------------------ services
    def minecraft_action(self, who, path):
        link = state.allowed(who, "minecraft")
        if not link:
            return self.refuse(who, "minecraft", "You may not see this machine's Minecraft servers.")
        if not state.effective_options(link).get("control", True):
            return self.error(403, "You may see these Minecraft servers, but not start or stop them.")
        parts = path.split("/")
        if len(parts) != 5 or parts[4] not in ("start", "stop"):
            return self.error(404, "Not here.")
        try:
            (minecraft.start if parts[4] == "start" else minecraft.stop)(parts[3])
        except (LookupError, RuntimeError) as e:
            return self.error(409, str(e))
        return _send_json(self, 200, {"ok": True})

    def ai_proxy(self, who, method, rest):
        if not state.allowed(who, "ai"):
            return self.refuse(who, "ai", "You may not use this machine's AI.")
        body = b"".join(webdav.body_reader(self)) if method in ("POST", "PUT", "DELETE", "PATCH") else None
        self._drained = True
        if not ai.installed():
            return self.error(503, ai.status()["message"])
        if not ai.running() and not ai.ensure(block=True):
            return self.error(503, ai.status()["message"] or "The AI on that machine isn't ready.")
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        query = "?" + self.path.split("?", 1)[1] if "?" in self.path else ""
        try:
            upstream = ai.open_upstream(method, rest + query, body, headers)
        except urllib.error.HTTPError as e:
            upstream = e
        except OSError as e:
            return self.error(502, f"The AI on that machine didn't answer: {e}")
        with upstream:
            self.send_response(getattr(upstream, "status", None) or upstream.code)
            for k, v in upstream.headers.items():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            read = upstream.read1 if hasattr(upstream, "read1") else upstream.read
            while block := read(65536):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(block), block))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")


def drive_for(net, who, link):
    """What the member sees of this machine's files, by the wire's options."""
    opts = state.effective_options(link)
    s = state.settings()
    shares = {}
    if opts.get("send"):
        name = peers.name_of(who) if who in net["plan"]["members"] else "Someone"
        inbox = os.path.join(paths.received(), name.replace("/", "-"))
        os.makedirs(inbox, exist_ok=True)
        quota = (paths.received(), int(float(s.get("inbox_limit_gb") or 0) * 1024 ** 3))
        mine = state.size_limit(link)
        if mine is not None:  # (this sender's own limit, inside the machine's)
            used_by_others = state.inbox_used() - webdav._size(inbox)
            if mine < quota[1] - used_by_others:
                quota = (inbox, mine)
        shares[f"Send to {net['plan']['members'].get(state.identity()['device'], {}).get('name', 'this computer')}"] = {
            "path": inbox, "writable": True, "quota": quota}
    browse = opts.get("browse") or "none"
    if browse in ("read", "write"):
        for n, p in state.folders(s).items():
            shares[n] = {"path": p, "writable": browse == "write"}
    return shares


def describe(net):
    """This machine as the others see it: answers to wires, limits, what it has."""
    s = state.settings()
    return {"device": state.identity()["device"], "version": net["plan"].get("version", 0),
            "app_version": paths.version(), "kind": state.kind(),
            "approvals": state.my_states(),
            "settings": {"auto_accept": s["auto_accept"], "allow": s["allow"],
                         "inbox_limit_gb": s["inbox_limit_gb"], "inbox_used": state.inbox_used(),
                         "folders": sorted(state.folders(s))},
            "has": {"ai": ai.installed(), "minecraft": minecraft.installed(), "vm": state.kind() == "server"},
            "ai": ai.status() if ai.installed() else None, "specs": ai.specs() if ai.installed() else None}


def remove_member(net, device):
    plan = json.loads(json.dumps(net["plan"]))
    plan["members"].pop(device, None)
    plan["managed"].pop(device, None)
    plan["links"] = {k: v for k, v in plan["links"].items() if device not in (v.get("from"), v.get("to"))}
    return state.sign_plan(net, plan)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, node):
        self.node = node
        super().__init__(address, handler)

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(30)
        return sock, addr

    def finish_request(self, request, client_address):
        try:
            if state.stamps() != self.node.stamps:
                self.node.reload()  # (a network made or joined a moment ago)
            context, fp = self.node.context
            wrapped = context.wrap_socket(request, server_side=True)
            wrapped.shown_fingerprint = fp
        except (ssl.SSLError, OSError):
            return
        try:
            wrapped.settimeout(600)
            super().finish_request(wrapped, client_address)
        finally:
            wrapped.close()

    def handle_error(self, request, client_address):
        pass


# ---------------------------------------------------------------------- making others look local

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
        device, prefix = self.server.target
        chunked = self.headers.get("Transfer-Encoding", "").lower() == "chunked"
        length = int(self.headers.get("Content-Length") or 0)
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in HOP - {"content-length"} and k.lower() != "transfer-encoding"}
        if prefix == "/files":
            headers["X-Server-Link-Prefix"] = "/"
        body = webdav.body_reader(self) if (chunked or length) else None
        try:
            conn, r = peers.open_request(device, method, prefix + self.path, body=body, headers=headers,
                                         timeout=900, chunked=chunked)
        except peers.PeerError as e:
            for _ in (body or []):
                pass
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
                if length is not None:
                    self.send_header("Content-Length", length)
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
        super().__init__(("127.0.0.1", port), Forwarder)


class Forwards:
    def __init__(self):
        self.listeners = {}

    def wanted(self):
        out = {}
        if not state.network():
            return out
        for did, port in state.ports().items():
            out[port] = (did, "/files")
        s = state.settings()
        if s.get("ai_from") and s["ai_from"] in state.usable("ai"):
            out[protocol.AI_PORT] = (s["ai_from"], "/ai")
        return out

    def sync(self):
        want = self.wanted()
        for port in list(self.listeners):
            if want.get(port) != self.listeners[port].target:
                self.close(port)
        for port, target in want.items():
            if port in self.listeners:
                continue
            try:
                lst = Listener(port, target)
            except OSError as e:
                print(f"Port {port} is taken ({e})", flush=True)
                continue
            self.listeners[port] = lst
            threading.Thread(target=lst.serve_forever, daemon=True).start()

    def close(self, port):
        lst = self.listeners.pop(port)
        lst.shutdown()
        lst.server_close()

    def stop(self):
        for port in list(self.listeners):
            self.close(port)


# ---------------------------------------------------------------------- keeping the plan the same everywhere

def sync_plans():
    """Asks every member it can find for its plan version; takes a newer one, passes its own
    newer one on. The admin's changes reach everyone this way, even via other members."""
    net = state.network()
    if not net:
        return
    me = state.identity()["device"]
    for did in list(net["plan"]["members"]):
        if did == me or did not in peers.found(max_age=600):
            continue
        try:
            theirs = peers.call(did, "GET", "/net/state", timeout=8).get("version", 0)
            mine = state.network()["plan"]["version"] if state.network() else 0
            if theirs > mine:
                data = peers.call(did, "GET", "/net/plan", timeout=8)
                state.adopt(data.get("plan") or {}, data.get("signature") or "")
            elif theirs < mine:
                cur = state.network()
                peers.call(did, "POST", "/net/plan", {"plan": cur["plan"], "signature": cur["signature"]}, timeout=8)
        except peers.PeerError:
            continue
        if not state.network():
            return  # (removed from the network)


def notify(title, text):
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(["notify-send", "--app-name=Server Link", "--icon=mail-message-new", title, text[:300]],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


def notify_waiting(node):
    """Tells the person at this machine about wires waiting for their yes."""
    net = state.network()
    if not net:
        return
    waiting = [lid for lid, st in state.my_states().items() if st == "waiting"]
    new = [lid for lid in waiting if lid not in node.notified]
    node.notified = set(waiting)
    if not new or not shutil.which("notify-send"):
        return
    names = []
    for lid in new:
        link = net["plan"]["links"][lid]
        names.append(f"{peers.name_of(link['from'])}: {protocol.SERVICES[link['service']]['label']}")
    try:
        subprocess.Popen(["notify-send", "--app-name=Server Link", "--icon=network-server",
                          "Server Link: waiting for your yes", "\n".join(names) +
                          "\nOpen Server Link → This computer to approve or refuse."],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def bind(node, host="0.0.0.0", port=protocol.PORT):
    handler = type("BoundHandler", (Handler,), {"node": node})
    last = None
    for p in range(port, port + 20):
        try:
            srv = Server((host, p), handler, node)
            node.port = p
            return srv
        except OSError as e:
            last = e
    raise OSError(f"No free port for Server Link: {last}")


def step(node, announcer, forwards):
    """One round of the service's upkeep."""
    net = state.network()
    if net and net["plan"].get("deleted"):  # the admin deleted the network: tell everyone, then go
        for did in net["plan"]["members"]:
            if did != state.identity()["device"]:
                try:
                    peers.call(did, "POST", "/net/plan", {"plan": net["plan"], "signature": net["signature"]}, timeout=5)
                except peers.PeerError:
                    pass
        state.leave()
    if state.stamps() != node.stamps:
        node.reload()
        if announcer:
            announcer.update(node.props())
        if any(link.get("service") == "ai" and st == "approved"
               for lid, st in state.my_states().items()
               for link in [state.network()["plan"]["links"][lid]]):
            ai.prepare_in_background()
    state.record_auto()
    forwards.sync()
    notify_waiting(node)


def main(host="0.0.0.0", announce=None):
    if announce is None:
        announce = not os.environ.get("SERVER_LINK_NO_DISCOVERY")
    tick = float(os.environ.get("SERVER_LINK_TICK") or 2)
    node = Node()
    srv = bind(node, host)
    announcer = browser = None
    if announce:
        announcer = discovery.Announcer(state.identity()["device"], node.props(), node.port)
        browser = discovery.Browser(peers.remember_found)
        try:
            announcer.start()
            browser.start()
        except Exception as e:  # noqa: BLE001 - addresses typed in still work
            print(f"Can't use the local network's discovery: {e}", flush=True)
    store.save(os.path.join(paths.state(), "service.json"), {"port": node.port, "pid": os.getpid(), "time": time.time()})
    print(f"Server Link: listening on port {node.port}", flush=True)
    forwards = Forwards()
    stop = threading.Event()

    def bye(*_):
        stop.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)

    def upkeep():
        n = 0
        while not stop.wait(tick):
            try:
                step(node, announcer, forwards)
                if n % 5 == 0:
                    sync_plans()
                    if announcer:
                        announcer.update(node.props())
            except Exception as e:  # noqa: BLE001
                print(f"Server Link: {e}", flush=True)
            n += 1
    threading.Thread(target=upkeep, daemon=True).start()
    try:
        srv.serve_forever()
    finally:
        forwards.stop()
        for z in (announcer, browser):
            if z:
                z.stop()
    return 0
