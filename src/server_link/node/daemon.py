# SPDX-License-Identifier: GPL-3.0-or-later
"""The background service on every machine (server-link.service, a systemd user service).

It answers the other machines of the network on one port (47820, TLS 1.3 where both
sides show a certificate the network's admin signed):
  GET  /net/hello                    who this is (anyone on the local network may ask)
  POST /net/join                     a machine joins with the network code (admin only)
  POST /net/ask, /net/ask/answer     a machine asks to join without the code; an admin allows it
  POST /net/spare                    the network's free places, locked with the code (any member)
  -- members only --
  GET  /net/plan, POST /net/plan     the plan signed by the admin (passed on by everyone)
  GET  /net/state                    this machine's version and what it did with suggestions
  GET  /net/setup                    this machine's inside setup (the admin may look)
  POST /net/leave                    a member leaves (admin only)
  POST /chan/ID                      a stream into a channel (Upgrade: server-link-channel)
  /own/…                             between one person's devices: groups, files, phone calls (see own.py)
  POST /call, /callback/ID           a call between two machines (see calls.py)
  /compute, /compute/ID/…            machines for AI agents on this computer (see compute.py)
  POST /bond/SID                     one more connection for a stream over several (see bond.py)
  POST /relay/DEVICE                 on to another member next to this machine (see bond.py)
  POST /pull/ID                      a stream out of a channel, fetched by its other end when
                                     this machine can't reach it (GET /net/state's "pull" says when)
It lets this machine's own apps plug into channels on 127.0.0.1:47850 (see channels.py),
runs the chat and folder nodes of the inside setup, takes the admin's suggestions where
this machine says so, and keeps the plan the same everywhere."""

import http.server
import json
import os
import signal
import socketserver
import ssl
import subprocess
import sys
import threading
import time

from .. import crypto, discovery, osdep, paths, protocol, store
from . import channels, peers, state


class Node:
    """What the running service holds: the TLS setup for the current network."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reloading = threading.RLock()
        self.port = None
        self.context = None
        self.stamps = None
        self.join_fails = []
        self.notified = None
        self.reload()

    def reload(self):
        with self.reloading:  # (two at once would write and read the same certificate files)
            return self._reload()

    def reload_if_changed(self):
        with self.reloading:
            if state.stamps() != self.stamps:
                self._reload()

    def _reload(self):
        stamps = state.stamps()  # (first: a change during the rest is noticed next time)
        ident = state.identity()
        net = state.network()
        cert = net["cert"] if net else ident["cert"]
        if net:
            context = crypto.server_context(state.tls_folder(), cert, ident["key"], net["ca"])
        else:
            context = crypto.server_context(os.path.join(state.tls_folder(), "alone"), cert, ident["key"])
        # (the fingerprint of the certificate this context shows: joining proofs cover it)
        self.context = (context, crypto.fingerprint_der(ssl.PEM_cert_to_DER_cert(cert)))
        self.stamps = stamps
        return net

    def props(self):
        net = state.network()
        ident = state.identity()
        plan = (net or {}).get("plan") or {}
        me = plan.get("members", {}).get(ident["device"], {})
        return {"name": me.get("name") or state.nice_hostname(), "kind": state.kind(),
                "net": plan.get("network", {}).get("id", ""), "netname": plan.get("network", {}).get("name", ""),
                "admin": "1" if state.has_code(net) else "", "v": paths.version()}


def _send_json(h, code, data):
    body = json.dumps(data).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # (small pieces, like an AI's words, go out at once)
    server_version = "ServerLink"
    sys_version = ""
    node: Node = None

    def log_message(self, fmt, *args):
        pass

    def __getattr__(self, name):
        if name.startswith("do_"):
            return lambda: self.route(name[3:])
        raise AttributeError(name)

    def error(self, code, message):
        _drain(self)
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
            if path == "/net/ask" and method == "POST":
                return self.ask()
            if path == "/net/spare" and method == "POST":
                _drain(self)
                from . import spares
                cur = state.network()
                if not cur:
                    return self.error(409, "This machine isn't in a network.")
                recent = peers.found(max_age=600)
                free = [sp for sp in spares.spares_of(cur["plan"]) if sp.get("device") not in recent
                        and not spares.claimed_name(sp.get("device"))]
                return _send_json(self, 200, {"ca": cur["ca"], "spares": free})
            if path == "/net/ask/answer" and method == "POST":
                from . import asks
                data = self.read_json()
                status, answer = asks.result(data.get("rid"), data.get("nonce"))
                return _send_json(self, status, answer)
            net = state.network()
            who = crypto.peer_device(self.connection)
            from . import bond
            if isinstance(self.connection, bond.Inside) and not path.startswith(bond.INSIDE):
                return self.error(404, "Not here.")
            if net and who and path == "/net/plan" and method == "GET":
                # (also to a machine taken out while it was off: the plan tells it so, and it leaves)
                return _send_json(self, 200, {"plan": net["plan"], "signature": net["signature"]})
            if not net or not who or who not in net["plan"].get("members", {}):
                return self.error(401, "This machine isn't (or isn't anymore) in this network.")
            port = self.headers.get("X-Server-Link-Port")
            if port and port.isdigit():  # (it answers there: a phone, which discovery may miss)
                peers.remember_address(who, self.client_address[0], int(port))
            if path == "/net/plan" and method == "GET":
                return _send_json(self, 200, {"plan": net["plan"], "signature": net["signature"]})
            if path == "/net/plan" and method == "POST":
                data = self.read_json(4 << 20)
                taken = state.adopt(data.get("plan") or {}, data.get("signature") or "")
                return _send_json(self, 200, {"taken": taken})
            if path == "/net/state" and method == "GET":
                return _send_json(self, 200, describe(net, who))
            if path == "/net/leave" and method == "POST":
                _drain(self)
                if not state.is_admin(net):
                    return self.error(403, "Only the network's admins can take a machine out.")
                remove_member(net, who)
                return _send_json(self, 200, {"ok": True})
            if path == "/net/keys" and method == "POST":
                _drain(self)
                if who not in state.admins(net["plan"]) or not state.is_admin(net):
                    return self.error(403, "Only the network's admins get its keys.")
                return _send_json(self, 200, {"ca_key": net["ca_key"], "code": net.get("code"),
                                              "code_n": net.get("code_n", 0)})
            if path == "/net/key" and method == "POST":
                data = self.read_json()
                if not state.is_admin(net):
                    return self.error(403, "Only the network's admins add keys.")
                try:
                    pub = crypto.load_public(str(data.get("key") or ""))
                except ValueError:
                    return self.error(400, "That isn't a key.")
                if crypto.device_id(pub) != who:
                    return self.error(403, "That key isn't this machine's.")
                if not net["plan"]["members"][who].get("key"):
                    plan = json.loads(json.dumps(net["plan"]))
                    plan["members"][who]["key"] = str(data["key"])
                    state.sign_plan(net, plan)
                return _send_json(self, 200, {"ok": True})
            if path == "/net/setup" and method == "GET":
                if not state.is_admin(net) and who not in state.admins(net["plan"]):
                    return self.error(403, "Only the network's admin may look at this machine's setup.")
                return _send_json(self, 200, state.describe_setup())
            if path.startswith("/chan/") and method == "POST":
                return self.channel(who, path[len("/chan/"):])
            if path.startswith("/pull/") and method == "POST":
                return self.pull(who, path[len("/pull/"):])
            if path.startswith("/bond/") and method == "POST":
                return bond.serve(self, who, path[len("/bond/"):])
            if path.startswith("/relay/") and method == "POST":
                if path[len("/relay/"):] not in net["plan"]["members"]:
                    return self.error(404, "That machine isn't in the network.")
                return bond.serve_relay(self, path[len("/relay/"):])
            if path.startswith("/nas/"):
                from . import nasfiles
                return nasfiles.serve(self, method, path)
            if path.startswith("/own/"):
                from . import own
                return own.serve(self, method, path, who)
            if path == "/call" and method == "POST":
                from . import calls
                return calls.serve(self, who)
            if path.startswith("/callback/") and method == "POST":
                from . import calls
                return calls.serve_back(self, who, path[len("/callback/"):])
            if path == "/compute" or path.startswith("/compute/"):
                from . import compute
                return compute.serve(self, method, path, who)
            if path == "/ai" and method == "POST":
                if self.headers.get("Upgrade", "").lower() != "server-link-ai":
                    return self.error(400, "This needs \"Upgrade: server-link-ai\".")
                _drain(self)
                from . import ai
                return ai.serve(self, who)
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
        if not state.has_code(net):
            return self.error(409, "This admin doesn't have the newest network code yet. Try again in a minute.")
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
        from . import asks
        try:
            cert_text, net = asks.admit(pub, data.get("name"), data.get("kind"))
        except ValueError:
            return self.error(400, "That machine's key can't be used.")
        return _send_json(self, 200, {"ca": net["ca"], "cert": cert_text, "plan": net["plan"],
                                      "signature": net["signature"],
                                      "proof": protocol.admin_proof(net["code"], fp, nonce, cert_text)})

    def ask(self):
        """A machine on the local network asks to join without the code: the admins here decide."""
        from . import asks
        data = self.read_json()
        net = state.network()
        if not state.is_admin(net):
            return self.error(409, "This machine isn't a network's admin.")
        try:
            got = asks.new(data.get("name"), data.get("kind"), str(data.get("public_key") or ""),
                           str(data.get("nonce") or ""), self.connection.shown_fingerprint, self.client_address[0])
        except ValueError as e:
            return self.error(400, str(e))
        except OverflowError as e:
            return self.error(429, str(e))
        name = str(data.get("name") or "A machine")[:60]
        notify("Server Link: someone wants to join", f"{name} asks to join \"{net['plan']['network']['name']}\". "
               f"Open Server Link to allow it or say no (number {got['check']}).")
        me = net["plan"]["members"].get(state.identity()["device"], {}).get("name", "")
        return _send_json(self, 202, dict(got, netname=net["plan"]["network"]["name"], admin=me))

    # ------------------------------------------------------------------ channels
    def channel(self, who, cid):
        if self.headers.get("Upgrade", "").lower() != "server-link-channel":
            return self.error(400, "A channel needs \"Upgrade: server-link-channel\".")
        problem = channels.why_not(cid, "receive", who)
        if not problem and not channels.HUB.listeners(cid):
            problem = "Nothing on that machine is listening to this channel right now."
        if problem:
            return self.error(409, problem)
        self.send_response(101)
        self.send_header("Upgrade", "server-link-channel")
        self.send_header("Connection", "Upgrade")
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        self.connection.settimeout(None)
        channels.incoming(cid, who, self.rfile)


    def pull(self, who, cid):
        """The other end of channel CID fetches what this machine sends into it (it can reach
        this machine, this machine can't reach it)."""
        if self.headers.get("Upgrade", "").lower() != "server-link-channel":
            return self.error(400, "A channel needs \"Upgrade: server-link-channel\".")
        ch = state.my_channels().get(cid)
        if not ch or ch["other"] != who or not ch["send"]:
            return self.error(409, "That channel doesn't send to that machine from here.")
        _drain(self)
        self.send_response(101)
        self.send_header("Upgrade", "server-link-channel")
        self.send_header("Connection", "Upgrade")
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        self.connection.settimeout(None)
        channels.PULLS.park(cid, who, self.connection)


def _drain(h):
    if getattr(h, "_drained", False):
        return
    h._drained = True
    n = int(h.headers.get("Content-Length") or 0) if h.headers else 0
    while n > 0:
        block = h.rfile.read(min(n, 65536))
        if not block:
            break
        n -= len(block)


def describe(net, who=None):
    """This machine as the others see it."""
    from . import calls
    pull = {"pull": _pulls_for(who)} if who else {}
    if who and calls.wants(who):
        pull["call"] = calls.wants(who)
    return {**pull, "device": state.identity()["device"], "version": net["plan"].get("version", 0),
            "order": list(state.plan_order(net["plan"], net.get("signature", ""))),
            "app_version": paths.version(), "kind": state.kind(), "suggestion": state.suggestion_state(net),
            "auto_accept": state.settings()["auto_accept"], "nas": state.settings()["nas"], **_nas_space(), **_claim(), **_ai(), **_compute(), **_ways()}


def _pulls_for(who):
    """Channels with something to send to WHO that this machine couldn't deliver itself."""
    mine = state.my_channels()
    return [c for c in channels.PULLS.wants() if (mine.get(c) or {}).get("other") == who]


_pulling = set()


def start_pulls(did, cids):
    """Fetches what DID has for this machine but can't send (it can't reach this one)."""
    for cid in cids or []:
        ch = state.my_channels().get(cid) if isinstance(cid, str) else None
        if not ch or ch["other"] != did or (did, cid) in _pulling:
            continue
        if channels.why_not(cid, "receive", did) or not channels.HUB.listeners(cid):
            continue
        _pulling.add((did, cid))

        def run(cid=cid):
            try:
                bulk = (state.my_channels().get(cid) or {}).get("type") == "files"
                sock, rfile = peers.open_stream(did, cid, pull=True, bulk=bulk)
                try:
                    channels.incoming(cid, did, rfile)
                finally:
                    sock.close()
            except (peers.PeerError, OSError, ValueError):
                pass
            finally:
                _pulling.discard((did, cid))
        threading.Thread(target=run, daemon=True).start()


def _claim():
    from . import spares
    c = spares.my_claim()
    return {"claim": c} if c else {}


def _ways():
    from . import ways
    return ways.describe()


def _ai():
    from . import ai
    return {"ai": ai.describe()}


def _compute():
    from . import compute
    return {"compute": compute.describe()}


def _nas_space():
    from . import nas
    u = nas.usage() if state.settings()["nas"] else {}
    return {"nas_used": u["used"], "nas_limit": u.get("limit") or 0} if isinstance(u.get("used"), int) else {}


def remove_member(net, device):
    plan = json.loads(json.dumps(net["plan"]))
    plan["members"].pop(device, None)
    plan.setdefault("suggestions", {}).pop(device, None)
    for v in plan.get("channels", {}).values():  # (its ends stay, not connected, for another machine)
        for end in ("a", "b"):
            if v[end] == device:
                v[end] = ""
    plan["channels"] = {k: v for k, v in plan.get("channels", {}).items() if v["a"] or v["b"]}
    return state.sign_plan(net, plan)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = not osdep.WINDOWS  # (there it would let two programs share a port)

    def server_bind(self):
        # (HTTPServer asks the network for this computer's full name here: on a Mac that can take a minute)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "", self.server_address[1]

    def __init__(self, address, handler, node):
        self.node = node
        super().__init__(address, handler)

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(30)
        return sock, addr

    def finish_request(self, request, client_address):
        try:
            self.node.reload_if_changed()  # (a network made or joined a moment ago)
            context, fp = self.node.context
            wrapped = context.wrap_socket(request, server_side=True)
            wrapped.shown_fingerprint = fp
            if not crypto.is_aes256(wrapped):  # (only AES-256, even on the home network)
                wrapped.close()
                return
        except (ssl.SSLError, OSError):
            return
        try:
            wrapped.settimeout(600)
            super().finish_request(wrapped, client_address)
        finally:
            wrapped.close()

    def handle_error(self, request, client_address):
        pass


# ---------------------------------------------------------------------- keeping the plan the same everywhere

def keep_keys():
    """Admins have the network's keys and the newest code; every member's key is in the plan."""
    net = state.network()
    if not net:
        return
    plan, me = net["plan"], state.identity()["device"]
    ident = state.identity()
    if not (plan["members"].get(me) or {}).get("key"):
        pub = crypto.public_pem(crypto.load_key(ident["key"]))
        if state.is_admin(net):
            p = json.loads(json.dumps(plan))
            p["members"][me]["key"] = pub
            state.sign_plan(net, p)
            return
        for did in state.admins(plan):
            try:
                peers.call(did, "POST", "/net/key", {"key": pub}, timeout=6)
                break
            except peers.PeerError:
                continue
    want_keys = me in state.admins(plan) and (not net.get("ca_key") or
                                               int(net.get("code_n", 0)) < int(plan.get("code_n", 0)))
    if want_keys:
        for did in state.admins(plan):
            if did == me:
                continue
            try:
                got = peers.call(did, "POST", "/net/keys", {}, timeout=6)
            except peers.PeerError:
                continue
            if int(got.get("code_n", 0)) >= int(plan.get("code_n", 0)) and got.get("ca_key"):
                cur = state.network()
                cur.update(ca_key=got["ca_key"], code=got.get("code"), code_n=int(got.get("code_n", 0)))
                state.save_network(cur)
                return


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
            try:
                got = peers.call(did, "GET", "/net/state", timeout=8)
            except peers.PeerError as e:
                if "anymore" not in str(e):
                    raise
                # (it says this machine isn't in the network: was it taken out while it was off?)
                data = peers.call(did, "GET", "/net/plan", timeout=8)
                state.adopt(data.get("plan") or {}, data.get("signature") or "")
                if not state.network():
                    return
                continue
            from . import nas
            nas.seen(did, got.get("nas"), got.get("nas_used"), got.get("nas_limit"))
            from . import ai, compute, spares, ways
            spares.seen(did, got.get("claim"))
            ai.seen(did, got.get("ai"))
            compute.seen(did, got.get("compute"))
            ways.seen(did, got)
            start_pulls(did, got.get("pull"))
            if got.get("call"):
                from . import calls
                calls.fetch(did, got["call"])
            theirs = state.order_of(got)
            cur = state.network()
            mine = state.plan_order(cur["plan"], cur.get("signature", "")) if cur else (0, 0, "")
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
    osdep.notify(title, text[:300], icon="mail-message-new")


def notify_waiting(node):
    """Tells the person at this machine about a suggestion waiting for their answer."""
    net = state.network()
    sug = state.suggestion(net) if net else None
    waiting = sug["id"] if sug and state.suggestion_state(net) == "waiting" else None
    if waiting == node.notified:
        return
    node.notified = waiting
    if waiting:
        osdep.notify("Server Link: the admin suggests a setup",
                     "Open Server Link → This computer to look at it, then take it or say no.")


def _service_running_on(port):
    """Is the program holding that port this machine's own Server Link, about to go? (Its lock is
    ours now, so a Server Link there is the old service of a restart.)"""
    info = store.load(os.path.join(paths.state(), "service.json"), {})
    return info.get("port") == port and info.get("pid") != os.getpid()


def bind(node, host="0.0.0.0", port=protocol.PORT):
    handler = type("BoundHandler", (Handler,), {"node": node})
    last = None
    end = time.time() + 10
    while time.time() < end:  # (its own port first: the old service may still be letting go of it after a restart)
        try:
            srv = Server((host, port), handler, node)
            node.port = port
            return srv
        except OSError as e:
            last = e
            if not _service_running_on(port):
                break
            time.sleep(0.5)
    for p in range(port + 1, port + 20):
        try:
            srv = Server((host, p), handler, node)
            node.port = p
            return srv
        except OSError as e:
            last = e
    raise OSError(f"No free port for Server Link: {last}")


def step(node, announcer, builtins, media=None):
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
    if state.network():
        state.auto_apply()
        from . import messenger, nas
        messenger.admin_sync()
        nas.admin_sync()
        from . import spares
        spares.keep()
    from . import messenger, nas, remote
    messenger.keep_setup()
    nas.keep_setup()
    _flush_outbox()
    remote.keep_setup()
    builtins.sync()
    if media:
        from . import flow
        flow.FLOW.sync()
        media.sync()
    notify_waiting(node)


_outbox_busy = threading.Lock()


def _flush_outbox():
    """Messenger messages waiting for a machine to be back: tried in the background."""
    from . import messenger
    if not os.path.exists(messenger.outbox_path()) or not _outbox_busy.acquire(blocking=False):
        return

    def run():
        try:
            messenger.flush_outbox()
        finally:
            _outbox_busy.release()
    threading.Thread(target=run, daemon=True).start()


def main(host="0.0.0.0", announce=None):
    if announce is None:
        announce = not os.environ.get("SERVER_LINK_NO_DISCOVERY")
    tick = float(os.environ.get("SERVER_LINK_TICK") or 2)
    lock = osdep.hold_lock(os.path.join(paths.state(), "service.lock"))
    if lock is None:
        print("Server Link's service is already running for this machine.", flush=True)
        return 0
    node = Node()
    srv = bind(node, host, protocol.PORT + (1 if paths.slot() else 0))  # (the first network keeps 47820)
    announcer = browser = None
    if announce:
        announcer = discovery.Announcer(state.identity()["device"], node.props(), node.port)
        browser = discovery.Browser(peers.remember_found)
        try:
            announcer.start()
            browser.start()
        except Exception as e:  # noqa: BLE001 - addresses typed in still work
            print(f"Can't use the local network's discovery: {e}", flush=True)
    try:
        local = channels.serve_local()
    except OSError as e:
        local = None
        print(f"Server Link: apps on this computer can't plug into channels ({e})", flush=True)
    store.save(os.path.join(paths.state(), "service.json"), {
        "port": node.port, "pid": os.getpid(), "time": time.time(), "version": paths.version(),
        "channel_port": local.server_address[1] if local else None})
    print(f"Server Link: listening on port {node.port}", flush=True)
    from . import share
    supervisor = share.Supervisor() if not paths.slot() and not os.environ.get("SERVER_LINK_VM") else None
    state.local_token()  # (made now, so apps can read it)
    builtins = channels.Builtins(notify)
    from ..media.runner import Runner
    media = Runner()
    from ..vm.machines import Keeper
    vms = Keeper()
    from . import ai
    ai_proxy, ai_computers = ai.Proxy(), ai.Computers()
    try:
        ai_proxy.start()
    except OSError as e:
        print(f"Server Link: the network's AI can't be offered to this computer's apps ({e})", flush=True)
    from . import calls, compute, own
    store.save(calls.status_path(), {})  # (a call doesn't outlive the service)
    agents = None
    if not os.environ.get("SERVER_LINK_VM") and not os.environ.get("SERVER_LINK_EXTRA"):
        agents = compute.Keeper()
    stop = threading.Event()

    def bye(*_):
        stop.set()
        if supervisor:
            supervisor.stop()
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)

    started_version = paths.version()

    def upkeep():
        n = gone = 0
        while not stop.wait(tick):
            if n % 10 == 9 and paths.version() not in (started_version, "dev"):
                # Server Link was updated: carry on as the new version
                print("Server Link: updated, restarting", flush=True)
                media.stop()
                vms.stop()
                argv = osdep.command("--daemon")
                if osdep.WINDOWS:  # (no exec there: start the new one, then go)
                    srv.socket.close()
                    lock.close()
                    subprocess.Popen(argv)
                    os._exit(0)
                os.execv(argv[0], argv)
            if osdep.MAC and osdep.FROZEN and n % 30 == 29:
                gone = 0 if os.path.exists(sys.executable) else gone + 1
                if gone > 3 and not paths.slot():  # (longer than putting a new version in its place takes)
                    from ..ui import system
                    system.mac_forget()
                    os._exit(0)
            try:
                if share.left_behind():  # (this network was taken off this computer)
                    bye()
                    return
                step(node, announcer, builtins, media)
                vms.sync()
                if agents and n % 3 == 0:
                    agents.sync()
                if supervisor and n % 3 == 0:
                    supervisor.step()
                if n % 5 == 0:
                    sync_plans()
                    threading.Thread(target=own.sync, daemon=True).start()
                    ai.keep_link(ai_proxy)
                    ai_computers.keep()
                    if ai.here_on():
                        threading.Thread(target=ai.keep_runner, daemon=True).start()
                    keep_keys()
                    if announcer:
                        announcer.update(node.props())
                        browser.update()
            except Exception as e:  # noqa: BLE001
                print(f"Server Link: {e}", flush=True)
            n += 1
    threading.Thread(target=upkeep, daemon=True).start()
    try:
        srv.serve_forever()
    finally:
        from . import flow
        flow.FLOW.stop()
        if calls.current():
            calls.current().hangup()
        media.stop()
        vms.stop()
        if agents:
            agents.stop()
        if local:
            local.shutdown()
        for z in (announcer, browser):
            if z:
                z.stop()
    return 0
