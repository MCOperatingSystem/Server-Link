# SPDX-License-Identifier: GPL-3.0-or-later
"""Talking to the other machines of the network: over TLS where both sides show the
certificate the network's admin signed, and the other side must be the machine meant."""

import http.client
import json
import os
import secrets
import time

from .. import crypto, paths, protocol, store
from . import state


class PeerError(Exception):
    """Shown to the person as it is."""


def found_path():
    return os.path.join(paths.state(), "found.json")


def remember_found(found):
    """found: {device: {"name", "addresses", "port", "net", ...}} from the network."""
    old = store.load(found_path(), {})
    now = time.time()
    for did, f in found.items():
        old[did] = dict(f, seen=now)
    try:
        store.save(found_path(), old)
    except OSError:
        pass


def remember_address(device, address, port):
    """A member that told us where it answers (a phone, whose mDNS may not reach us)."""
    old = store.load(found_path(), {})
    f = dict(old.get(device) or {})
    addrs = [address] + [a for a in f.get("addresses") or [] if a != address]
    if address in (f.get("addresses") or []):  # (known already: its other addresses may be the better ones)
        addrs = f["addresses"]
    if address in f.get("addresses", []) and f.get("port") == port and time.time() - f.get("seen", 0) < 60:
        return
    f.update(addresses=addrs[:8], port=int(port), seen=time.time())
    old[device] = f
    try:
        store.save(found_path(), old)
    except OSError:
        pass


def found(max_age=None):
    data = store.load(found_path(), {})
    if max_age:
        data = {k: v for k, v in data.items() if time.time() - v.get("seen", 0) < max_age}
    return data


class Connection(http.client.HTTPSConnection):
    def __init__(self, host, port, context, expect=None, timeout=15, connect_timeout=3, raw=None):
        super().__init__(host, port, timeout=timeout, context=context)
        self.raw = raw  # (a connection made already, see ways.py)
        self.expect = expect
        self.connect_timeout = connect_timeout
        self.fingerprint = None

    def connect(self):
        wait, self.timeout = self.timeout, min(self.timeout, self.connect_timeout)
        try:
            if self.raw:
                self.raw.settimeout(wait)
                self.sock = self._context.wrap_socket(self.raw)
            else:
                super().connect()
        finally:
            self.timeout = wait
        self.sock.settimeout(wait)
        if not crypto.is_aes256(self.sock):
            self.sock.close()
            raise PeerError("That machine's connection isn't AES-256 encrypted, so nothing was sent. Update "
                            "Server Link there.")
        self.fingerprint = crypto.fingerprint_der(self.sock.getpeercert(binary_form=True))
        if self.expect and crypto.peer_device(self.sock) != self.expect:
            self.sock.close()
            raise PeerError("Another machine of the network answered at that address.")


_good = {}  # device -> (host, port) that answered last


def _context():
    net = state.network()
    if not net:
        raise PeerError("This computer isn't in a network.")
    return crypto.member_context(state.tls_folder(), net["cert"], state.identity()["key"], net["ca"])


def name_of(device):
    net = state.network() or {}
    return ((net.get("plan") or {}).get("members", {}).get(device) or {}).get("name") or "That machine"


def targets(device):
    out = []
    f = found().get(device)
    if f:
        out += [(a, int(f.get("port") or protocol.PORT)) for a in f.get("addresses") or []]
    from . import ways
    out = ways.nearest_first(out + ways.also_at(device, int((f or {}).get("port") or protocol.PORT)))
    good = _good.get(device)
    if good in out:
        out.remove(good)
    if good:
        out.insert(0, good)
    return list(dict.fromkeys(out))


def my_port():
    """The port this machine's service answers on (told to the others with every request, so
    a machine that can't find this one on the network by itself still knows where it is)."""
    info = store.load(os.path.join(paths.state(), "service.json"), {})
    return info.get("port") if isinstance(info.get("port"), int) else None


def _with_port(headers):
    p = my_port()
    return dict(headers or {}, **({"X-Server-Link-Port": str(p)} if p else {}))


def _bonded(device):
    """A stream to DEVICE's service over every way at once, or None (then one way has to do)."""
    from . import bond
    try:
        return bond.connect(device)
    except (bond.Unsupported, OSError, PeerError):
        return None


def _connections(device, ctx, timeout):
    """Connections to DEVICE to try one after another: its addresses, then through a machine
    that has a cable to it."""
    for host, port in targets(device):
        yield Connection(host, port, ctx, expect=device, timeout=timeout)
    from . import ways
    for way in ways.through(device):
        try:
            sock = ways.dial(device, way, timeout)
        except (OSError, PeerError, http.client.HTTPException):
            ways.failed(way)
            continue
        conn = Connection(way.host, 0, ctx, expect=device, timeout=timeout, raw=sock)
        conn.sock = sock
        yield conn


def open_request(device, method, path, body=None, headers=None, timeout=15, chunked=False, bulk=False):
    """(connection, response) of a request to another member: the caller reads and closes both.
    bulk: a lot of bytes will pass, so every way there is used at once (bond.py)."""
    ctx = _context()
    last = None
    if bulk:
        sock = _bonded(device)
        if sock:
            conn = http.client.HTTPConnection("server-link", timeout=timeout, blocksize=1 << 18)
            conn.sock = sock
            sock.settimeout(timeout)
            try:
                conn.request(method, path, body=body, headers=dict(headers or {}, Connection="close"), encode_chunked=chunked)
                return conn, conn.getresponse()
            except (OSError, http.client.HTTPException) as e:
                conn.close()
                raise PeerError(f"The connection to {name_of(device)} was lost. Try again.") from e
    for conn in _connections(device, ctx, timeout):
        host, port = conn.host, conn.port
        try:
            conn.request(method, path, body=body, headers=headers or {} if conn.raw else _with_port(headers),
                         encode_chunked=chunked)
            r = conn.getresponse()
            if not conn.raw:
                _good[device] = (host, port)
            return conn, r
        except (OSError, PeerError, http.client.HTTPException) as e:
            last = e
            conn.close()
    name = name_of(device)
    if isinstance(last, PeerError):
        raise PeerError(str(last))
    raise PeerError(f"{name} can't be reached right now. Check that it's switched on and on this network.")


def _error_text(raw, fallback):
    try:
        return json.loads(raw).get("error") or fallback
    except (ValueError, AttributeError):
        return fallback


def call(device, method, path, data=None, timeout=15):
    body = json.dumps(data).encode() if data is not None else None
    conn, r = open_request(device, method, path, body,
                           {"Content-Type": "application/json"} if body else None, timeout)
    try:
        raw = r.read()
    finally:
        conn.close()
    if r.status >= 400:
        raise PeerError(_error_text(raw, f"{name_of(device)} answered with an error ({r.status})."))
    try:
        return json.loads(raw) if raw else {}
    except ValueError as e:
        raise PeerError("The answer was garbled. Try again.") from e


# ------------------------------------------------------------------ joining

def join(host, port, code, name=None):
    """Joins the network whose admin is at host:port with its network code."""
    code = protocol.normalize_code(code)
    if not protocol.code_ok(code):
        raise PeerError(f"The network code is {protocol.CODE_LENGTH} letters and numbers, like "
                        f"{protocol.format_code('K7QM2XPA9D')}. The admin finds it in Server Link.")
    if state.network():
        raise PeerError("This computer is already in a network. Leave it first.")
    ident = state.identity()
    pub = crypto.public_pem(crypto.load_key(ident["key"]))
    nonce = secrets.token_hex(16)
    conn = Connection(host, port, crypto.open_context())
    try:
        conn.connect()
        fp = conn.fingerprint
        body = json.dumps({"name": name or state.nice_hostname(), "kind": state.kind(), "public_key": pub,
                           "nonce": nonce, "proof": protocol.join_proof(code, fp, nonce, pub)})
        conn.request("POST", "/net/join", body=body, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        raw = r.read()
    except OSError as e:
        raise PeerError("The network's admin didn't answer. Its computer has to be switched on (or, on a "
                        "phone, Server Link open) for someone to join.") from e
    finally:
        conn.close()
    if r.status != 200:
        raise PeerError(_error_text(raw, "The admin's computer said no. Try again."))
    try:
        answer = json.loads(raw)
    except ValueError as e:
        raise PeerError("The answer was garbled. Try again.") from e
    cert = answer.get("cert") or ""
    if not cert or not protocol.same(answer.get("proof", ""), protocol.admin_proof(code, fp, nonce, cert)):
        raise PeerError("The computer that answered isn't the network's admin. Nothing was joined.")
    return _joined(answer, cert)


def _joined(answer, cert):
    net = {"ca": answer["ca"], "cert": cert, "plan": answer["plan"], "signature": answer["signature"]}
    if not state.plan_ok(net, net["plan"], net["signature"]):
        raise PeerError("The network's plan wasn't signed right. Nothing was joined.")
    if crypto.cert_device(cert) != state.identity()["device"]:
        raise PeerError("The admin's computer signed the wrong key. Nothing was joined.")
    state.save_network(net)
    if net["plan"]["network"].get("id") in state.other_networks():
        from . import admin
        try:
            admin.leave_network()
        except Exception:  # noqa: BLE001 - it's taken off here anyway
            state.leave()
        raise PeerError(f"This computer is already in \"{net['plan']['network']['name']}\".")
    return net["plan"]["network"]["name"]


class Refused(PeerError):
    """The other machine answered, and said no (not "can't be reached")."""


def _into_channel(sock, device, cid, pull, extra):
    sock.sendall(f"POST /{'pull' if pull else 'chan'}/{cid} HTTP/1.1\r\nHost: server-link\r\n"
                 f"Upgrade: server-link-channel\r\nConnection: Upgrade\r\n{extra}"
                 f"Content-Length: 0\r\n\r\n".encode())
    r = http.client.HTTPResponse(sock)
    r.begin()
    if r.status != 101:
        raw = r.read()
        sock.close()
        raise Refused(_error_text(raw, f"{name_of(device)} said no ({r.status})."))
    sock.settimeout(None)
    if pull:  # (what the other machine wrote may already be in the response's buffer)
        fp, r.fp = r.fp, None  # (else the response closes it when it's thrown away)
        return sock, fp
    return sock


def open_stream(device, cid, timeout=10, pull=False, bulk=False):
    """A raw encrypted stream into channel CID on DEVICE (what's written arrives there).
    pull: the other way round, a stream out of channel CID on DEVICE (what it writes arrives
    here): for when DEVICE can't reach this machine but this one can reach it.
    bulk: files, which use every way there at once (bond.py)."""
    if bulk:
        sock = _bonded(device)
        if sock:
            sock.settimeout(timeout)
            try:
                return _into_channel(sock, device, cid, pull, "")
            except (OSError, http.client.HTTPException):
                sock.close()  # (then the usual way)
    ctx = _context()
    last = None
    extra = "".join(f"{k}: {v}\r\n" for k, v in _with_port({}).items())
    for conn in _connections(device, ctx, timeout):
        try:
            if not conn.sock:
                conn.connect()
            got = _into_channel(conn.sock, device, cid, pull, "" if conn.raw else extra)
            if not conn.raw:
                _good[device] = (conn.host, conn.port)
            conn.sock = None  # (the caller owns the socket now)
            return got
        except PeerError:
            raise
        except (OSError, http.client.HTTPException) as e:
            last = e
            conn.close()
    raise PeerError(f"{name_of(device)} can't be reached right now. Check that it's switched on and on "
                    f"this network.") from last


# ------------------------------------------------------------------ asking to join (no code)

def _post_open(host, port, path, data):
    """(status, answer, the admin's certificate fingerprint) over a not-yet-member connection."""
    conn = Connection(host, port, crypto.open_context())
    try:
        conn.connect()
        fp = conn.fingerprint
        conn.request("POST", path, body=json.dumps(data), headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        raw = r.read()
    except OSError as e:
        raise PeerError("The network's admin didn't answer. Its computer has to be switched on (or, on a "
                        "phone, Server Link open).") from e
    finally:
        conn.close()
    try:
        answer = json.loads(raw) if raw else {}
    except ValueError:
        answer = {}
    return r.status, answer if isinstance(answer, dict) else {}, fp


def ask(host, port, name=None):
    """Asks the admin at host:port to let this machine in, without the code. Returns the ask:
    {"host", "port", "rid", "nonce", "check" (the number both screens show), "netname", "admin"}."""
    if state.network():
        raise PeerError("This computer is already in a network. Leave it first.")
    ident = state.identity()
    pub = crypto.public_pem(crypto.load_key(ident["key"]))
    nonce = secrets.token_hex(16)
    status, answer, fp = _post_open(host, port, "/net/ask", {"name": name or state.nice_hostname(),
                                                              "kind": state.kind(), "public_key": pub, "nonce": nonce})
    if status in (401, 404, 405):
        raise PeerError("The admin's Server Link is older and can't be asked. Join with the network code, "
                        "or update Server Link on the admin's computer.")
    if status != 202:
        raise PeerError(answer.get("error") or "The admin's computer said no. Try again.")
    check = protocol.ask_check(fp, nonce, pub)
    if not protocol.same(answer.get("check", ""), check):
        raise PeerError("Something between this computer and the admin's changed the connection. Nothing was "
                        "joined. Try again, or join with the network code.")
    return {"host": host, "port": port, "rid": answer.get("rid", ""), "nonce": nonce, "check": check,
            "netname": answer.get("netname", ""), "admin": answer.get("admin", "")}


def ask_result(a):
    """None while the admin hasn't answered; the network's name once allowed. PeerError if not."""
    status, answer, fp = _post_open(a["host"], a["port"], "/net/ask/answer", {"rid": a["rid"], "nonce": a["nonce"]})
    if status == 202:
        return None
    if status != 200:
        raise PeerError(answer.get("error") or "The admin's computer said no.")
    if state.network():
        raise PeerError("This computer is already in a network.")
    cert = answer.get("cert") or ""
    if not cert:
        raise PeerError("The answer was garbled. Ask again.")
    return _joined(answer, cert)


def join_any(targets, code, name=None):
    """Joins with the code: through an admin when one answers, otherwise through any member
    of the network (a free place the admin left, see spares.py). targets: [(host, port, admin?)]."""
    from . import spares
    tried = []
    for host, port, is_admin in sorted(targets, key=lambda t: not t[2]):
        try:
            if is_admin:
                return join(host, port, code, name)
            return spares.take(host, port, code, name)
        except PeerError as e:
            if "didn't answer" not in str(e) and "older" not in str(e):
                raise
            tried.append(f"{host}:{port}")
    raise PeerError("Nobody in the network answered (" + (", ".join(tried) or "no machine found") + "). One of its "
                    "machines has to be on and on this network. If it is, its firewall may block Server Link: "
                    "open Server Link there, ☰ → Let Server Link through the firewall.")


def network_targets(net_id):
    """[(host, port, admin?)] of the machines found here that are in that network."""
    out = []
    for f in found(max_age=300).values():
        if f.get("net") == net_id and f.get("addresses"):
            for a in f["addresses"]:
                out.append((a, int(f.get("port") or protocol.PORT), f.get("admin") == "1"))
    return out
