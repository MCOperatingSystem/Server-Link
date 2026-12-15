# SPDX-License-Identifier: GPL-3.0-or-later
"""The home servers this computer is paired with, and talking to them.

~/.config/server-link/servers.json (only readable by its owner):
  {"servers": {ID: {"name", "fingerprint", "token", "host", "port", "files_port"}},
   "ai_server": ID or null}
~/.local/state/server-link/found.json: where each server was last seen on the network
(written by whoever finds it: the window or the background agent)."""

import json
import os
import platform
import secrets
import socket
import time

from .. import paths, protocol, store, tls


class LinkError(Exception):
    """Shown to the player as it is."""


def config_path():
    return os.path.join(paths.config(), "servers.json")


def found_path():
    return os.path.join(paths.state(), "found.json")


def local_ai_path():
    """Read by Local AI: run its models on this home server (through the agent)."""
    return os.path.join(paths.config(), "local-ai.json")


def load():
    data = store.load(config_path(), {})
    data.setdefault("servers", {})
    data.setdefault("ai_server", None)
    return data


def save(data):
    store.save(config_path(), data, private=True)


def remember_found(found):
    """found: {id: {"name", "addresses", "port"}} from the network."""
    old = store.load(found_path(), {})
    now = time.time()
    for sid, f in found.items():
        old[sid] = dict(f, seen=now)
    try:
        store.save(found_path(), old)
    except OSError:
        pass


def found():
    return store.load(found_path(), {})


def addresses(sid, record):
    """(host, port) to try for a paired server, most likely first."""
    out = []
    f = found().get(sid)
    if f:
        out += [(a, f.get("port") or protocol.PORT) for a in f.get("addresses") or []]
    if record.get("host"):
        out.append((record["host"], record.get("port") or protocol.PORT))
    return list(dict.fromkeys(out))


def device_name():
    host = socket.gethostname().split(".")[0] or platform.node() or "A computer"
    user = os.environ.get("USER") or ""
    return f"{host} ({user})" if user else host


def _error_text(resp_body, fallback):
    try:
        return json.loads(resp_body).get("error") or fallback
    except (ValueError, AttributeError):
        return fallback


def hello(host, port, timeout=4):
    """What's at host:port, if it's a home server: (answer, certificate fingerprint)."""
    conn = tls.PinnedConnection(host, port, pin=None, timeout=timeout)
    try:
        conn.request("GET", "/api/hello")
        r = conn.getresponse()
        body = r.read()
        data = json.loads(body)
        if data.get("app") != protocol.APP:
            raise LinkError("That isn't a Server Link home server.")
        return data, conn.fingerprint
    except (OSError, ValueError) as e:
        raise LinkError("Nothing answered there. Check that the server is on and "
                        "Server Link Server is sharing.") from e
    finally:
        conn.close()


def pair(host, port, code):
    """Pairs with the server at host:port using the code it shows. Returns its id."""
    code = protocol.normalize_code(code)
    if not protocol.code_ok(code):
        raise LinkError(f"The code is {protocol.CODE_LENGTH} letters and numbers, like "
                        f"{protocol.format_code('K7QM2XPA9D')}. Check it on the server's screen.")
    info, fingerprint = hello(host, port)
    nonce = secrets.token_hex(16)
    conn = tls.PinnedConnection(host, port, pin=fingerprint)
    try:
        body = json.dumps({"name": device_name(), "nonce": nonce,
                           "proof": protocol.client_proof(code, fingerprint, nonce)})
        conn.request("POST", "/api/pair", body=body, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        raw = r.read()
    except OSError as e:
        raise LinkError("The server stopped answering. Try again.") from e
    finally:
        conn.close()
    if r.status != 200:
        raise LinkError(_error_text(raw, "The server said no. Try again."))
    try:
        answer = json.loads(raw)
    except ValueError as e:
        raise LinkError("The server's answer was garbled. Try again.") from e
    token = answer.get("token") or ""
    if not token or not protocol.same(answer.get("proof", ""),
                                      protocol.server_proof(code, fingerprint, nonce, token)):
        raise LinkError("The computer that answered isn't the server showing that code. "
                        "Nothing was paired.")
    data = load()
    sid = answer.get("id") or info.get("id")
    taken = {s.get("files_port") for k, s in data["servers"].items() if k != sid}
    old = data["servers"].get(sid, {})
    files_port = old.get("files_port")
    if not files_port:
        files_port = protocol.FILES_FIRST_PORT
        while files_port in taken:
            files_port += 1
    data["servers"][sid] = {"name": answer.get("name") or info.get("name") or "Home server",
                            "fingerprint": fingerprint, "token": token, "host": host, "port": port,
                            "files_port": files_port, "paired": time.time()}
    save(data)
    return sid


def forget(sid, tell_server=True):
    data = load()
    record = data["servers"].get(sid)
    if not record:
        return
    if tell_server:
        try:
            Link(sid, record).call("POST", "/api/forget", timeout=4)
        except LinkError:
            pass  # (the server can remove it from its own list too)
    data["servers"].pop(sid, None)
    if data.get("ai_server") == sid:
        data["ai_server"] = None
    save(data)
    if data.get("ai_server") is None:
        set_local_ai(None)


def set_ai_server(sid, specs=None):
    data = load()
    data["ai_server"] = sid
    save(data)
    set_local_ai(sid, data["servers"].get(sid, {}).get("name") if sid else None, specs)


def set_local_ai(sid, name=None, specs=None):
    if not sid:
        try:
            os.remove(local_ai_path())
        except OSError:
            pass
        return
    store.save(local_ai_path(), {"server": sid, "name": name or "Home server",
                                 "host": f"127.0.0.1:{protocol.AI_PORT}", "specs": specs,
                                 "time": time.time()})


class Link:
    """Talking to one paired server (only to the certificate it paired with)."""

    def __init__(self, sid, record):
        self.sid, self.record = sid, record
        self.good = None  # the address that answered last

    def _targets(self):
        targets = addresses(self.sid, self.record)
        if self.good in targets:
            targets.remove(self.good)
            targets.insert(0, self.good)
        return targets

    def open(self, method, path, body=None, headers=None, timeout=15, chunked=False):
        """(connection, response) for a request: the caller reads and closes both."""
        headers = dict(headers or {})
        headers["Authorization"] = "Bearer " + self.record["token"]
        last = None
        for host, port in self._targets():
            conn = tls.PinnedConnection(host, port, pin=self.record["fingerprint"], timeout=timeout)
            try:
                conn.request(method, path, body=body, headers=headers, encode_chunked=chunked)
                r = conn.getresponse()
                self.good = (host, port)
                return conn, r
            except tls.WrongServer as e:
                last = e
                conn.close()
            except OSError as e:
                last = e
                conn.close()
        if isinstance(last, tls.WrongServer):
            raise LinkError(f"Another computer answered at {self.record['name']}'s address. "
                            "If the server was reinstalled, forget it here and pair it again.")
        raise LinkError(f"{self.record['name']} can't be reached. Check that it's switched on "
                        "and on the same network as this computer.")

    def call(self, method, path, data=None, timeout=15):
        body = json.dumps(data).encode() if data is not None else None
        conn, r = self.open(method, path, body, {"Content-Type": "application/json"} if body else None, timeout)
        try:
            raw = r.read()
        finally:
            conn.close()
        if r.status == 401:
            raise LinkError(f"{self.record['name']} doesn't know this computer anymore. "
                            "Forget it here and pair it again.")
        if r.status >= 400:
            raise LinkError(_error_text(raw, f"{self.record['name']} answered with an error ({r.status})."))
        try:
            return json.loads(raw)
        except ValueError as e:
            raise LinkError("The server's answer was garbled. Try again.") from e
