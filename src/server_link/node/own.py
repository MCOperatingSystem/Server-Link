# SPDX-License-Identifier: GPL-3.0-or-later
"""My devices: the machines of one person (a PC, a laptop, a phone), put together by that person.

Devices of one group reach each other's files (ownfiles.py) and each other's phone calls (line.py),
so a group isn't the network admin's to make: every device has to say yes to every other one, on its
own screen. Two devices only trust each other when BOTH said yes.

Adding a device: both screens show the same 6-digit number (like pairing Bluetooth). It's made from
two fresh keys, and the asking side commits to its key before it sees the other one, so nobody in
between can make the numbers match. The keys also give the two a secret of their own; everything
devices of a group ask each other is signed with it (X-Own), so a stolen or copied network
certificate isn't enough. A third device that's in the group already hears about the new one from the
device that added it, and asks its own person too (there's no number then: the device that says so
is trusted and names the exact key).

  POST /own/ask {"commit", "owner"} -> {"public"}      the first half of asking
  POST /own/open {"public"} -> {"ok"}                  the second half: the question appears there
  -- signed --
  POST /own/yes {"owner"}      this device's person said yes
  POST /own/bye                this device's person took the other one out (or said no)
  GET  /own/state              {"yes", "owner", "with": {device: secret}, "removed": {device: time}}
  /own/files/…                 the files, see ownfiles.py
  /own/line…                   the phone's calls, see line.py

own.json: {"owner", "master", "peers": {device: {"yes", "theirs", "secrets": {from whom: secret}, "t"}},
"asks": {device: {"number" or "via", "secrets", "theirs", "owner", "t"}}, "removed": {device: time}}"""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from cryptography.hazmat.primitives.asymmetric import ec

from .. import crypto, osdep, paths, store
from . import peers, state

ASK_MINUTES = 15
_lock = threading.RLock()
_asked = {}  # device -> (its commit, our fresh key, time, owner): between /own/ask and /own/open
_nonces = {}  # device -> nonces it used lately


class OwnError(peers.PeerError):
    """Shown to the person as it is."""


def _path():
    return os.path.join(paths.state(), "own.json")


def load():
    d = store.load(_path(), {}) or {}
    for k in ("peers", "asks", "removed"):
        if not isinstance(d.get(k), dict):
            d[k] = {}
    return d


class _change:
    """with _change() as d: … changes own.json (the window and the service both do)."""

    def __enter__(self):
        _lock.acquire()
        self.held = osdep.hold_lock(os.path.join(paths.state(), "own.lock"), wait=10)
        self.d = load()
        self.d.setdefault("master", secrets.token_hex(32))
        self.before = json.dumps(self.d, sort_keys=True)
        return self.d

    def __exit__(self, kind, *exc):
        try:
            if kind is None and json.dumps(self.d, sort_keys=True) != self.before:
                store.save(_path(), self.d, private=True)
        finally:
            if self.held:
                self.held.close()
            _lock.release()


def me():
    return state.identity()["device"]


def _members():
    return ((state.network() or {}).get("plan") or {}).get("members", {})


def owner():
    return load().get("owner") or ""


def mutual(device, d=None):
    p = (d or load())["peers"].get(device) or {}
    return bool(p.get("yes") and p.get("theirs") and p.get("secrets") and device in _members())


def devices():
    """This person's other devices, both sides said yes."""
    d = load()
    return [x for x in d["peers"] if mutual(x, d)]


def waiting():
    """Devices this one said yes to whose own yes is still missing."""
    d, m = load(), _members()
    return [x for x, p in d["peers"].items() if p.get("yes") and not p.get("theirs") and x in m]


def asks():
    """{device: ask} questions waiting for the person here."""
    m, now = _members(), time.time()
    return {x: a for x, a in load()["asks"].items()
            if x in m and (a.get("via") or now - a.get("t", 0) < ASK_MINUTES * 60)}


# ---------------------------------------------------------------------- the number and the secret

def commit_of(public):
    return hashlib.sha256(public.encode()).hexdigest()


def number(asker, asked, pub_asker, pub_asked):
    raw = f"server-link-own-check|{asker}|{asked}|{commit_of(pub_asker)}|{commit_of(pub_asked)}"
    n = int(hashlib.sha256(raw.encode()).hexdigest()[:8], 16) % 1000000
    return f"{n // 1000:03d} {n % 1000:03d}"


def shared_secret(key_pem, other_public, a, b):
    pub = crypto.load_public(other_public)
    if not isinstance(pub, ec.EllipticCurvePublicKey) or not isinstance(pub.curve, ec.SECP256R1):
        raise ValueError("unsupported key")
    raw = crypto.load_key(key_pem).exchange(ec.ECDH(), pub)
    return hashlib.sha256(("server-link-own|" + raw.hex() + "|" + "|".join(sorted((a, b)))).encode()).hexdigest()


def _between(master, a, b):
    """The secret this device gives two others of its group for each other."""
    return hmac.new(master.encode(), "|".join(sorted((a, b))).encode(), hashlib.sha256).hexdigest()


def _mac(secret, sender, receiver, method, path, nonce):
    return hmac.new(secret.encode(), "|".join((sender, receiver, method, path, nonce)).encode(), hashlib.sha256).hexdigest()


def sign(secrets_, receiver, method, path):
    """The X-Own header: a nonce, and a proof for each secret shared with RECEIVER."""
    nonce = secrets.token_hex(12)
    return ",".join([nonce] + [_mac(s, me(), receiver, method, path, nonce) for s in list(secrets_.values())[:16]])


def _proved(who, method, path, header, d):
    """Which secret WHO signed this request with: "peers" (the person here said yes to it), "asks" (a
    question that's still open: good for next to nothing) or None."""
    nonce, *macs = str(header or "").split(",")
    if len(nonce) != 24 or not macs:
        return None
    for kind in ("peers", "asks"):
        for s in ((d[kind].get(who) or {}).get("secrets") or {}).values():
            if any(hmac.compare_digest(_mac(s, who, me(), method, path, nonce), m) for m in macs[:16]):
                with _lock:
                    used = _nonces.setdefault(who, {})
                    if nonce in used:
                        return None
                    used[nonce] = True
                    while len(used) > 20000:
                        used.pop(next(iter(used)))
                return kind
    return None


# ---------------------------------------------------------------------- asking the others

def _secrets_for(device):
    d = load()
    both = [(d[k].get(device) or {}).get("secrets") or {} for k in ("peers", "asks")]
    return dict(enumerate(dict.fromkeys(s for x in both for s in x.values())))


def headers(device, method, path):
    """A signed request's headers (PATH as it's sent, with what's after the ?)."""
    return {"X-Own": sign(_secrets_for(device), device, method, path)}


def request(device, method, path, data=None, timeout=10):
    """(status, answer) of a signed JSON request to another own device."""
    body = json.dumps(data).encode() if data is not None else None
    h = headers(device, method, path)
    if body:
        h["Content-Type"] = "application/json"
    conn, r = peers.open_request(device, method, path, body, h, timeout)
    try:
        raw = r.read()
    finally:
        conn.close()
    try:
        answer = json.loads(raw) if raw else {}
    except ValueError:
        answer = {}
    return r.status, answer if isinstance(answer, dict) else {}


def call(device, method, path, data=None, timeout=10):
    status, answer = request(device, method, path, data, timeout)
    if status >= 400:
        raise OwnError(answer.get("error") or f"{peers.name_of(device)} answered with an error ({status}).")
    return answer


# ---------------------------------------------------------------------- adding a device (this side asks)

def ask(device, owner_name=None):
    """Asks DEVICE to be one of this person's devices. {"number", "secret"}: both screens show the number;
    then confirm() or cancel()."""
    if device == me() or device not in _members():
        raise OwnError("That machine isn't in the network.")
    if mutual(device):
        raise OwnError(f"{peers.name_of(device)} is one of your devices already.")
    if owner_name is not None:
        set_owner(owner_name)
    key = crypto.new_key()
    pub = crypto.public_pem(key)
    status, a = _plain(device, "/own/ask", {"commit": commit_of(pub), "owner": owner()})
    theirs = str(a.get("public") or "")
    try:
        secret = shared_secret(crypto.key_pem(key), theirs, me(), device)
    except ValueError as e:
        raise OwnError("The answer was garbled. Try again.") from e
    _plain(device, "/own/open", {"public": pub})
    return {"device": device, "number": number(me(), device, pub, theirs), "secret": secret}


def _plain(device, path, data):
    conn, r = peers.open_request(device, "POST", path, json.dumps(data).encode(), {"Content-Type": "application/json"}, 10)
    try:
        raw = r.read()
    finally:
        conn.close()
    if r.status == 404:
        raise OwnError(f"The Server Link on {peers.name_of(device)} is too old for this. Update it there, then try again.")
    if r.status >= 400:
        raise OwnError(peers._error_text(raw, f"{peers.name_of(device)} said no."))
    try:
        return r.status, json.loads(raw)
    except ValueError as e:
        raise OwnError("The answer was garbled. Try again.") from e


def confirm(asked):
    """The person here saw the same number on the other screen."""
    _say_yes(asked["device"], {"direct": asked["secret"]})


def set_owner(name):
    with _change() as d:
        d["owner"] = (name or "").strip()[:40]


def _say_yes(device, new_secrets, theirs=False):
    with _change() as d:
        old = d["peers"].get(device) or {}
        ask_ = d["asks"].pop(device, None) or {}
        d["removed"].pop(device, None)
        # (a number compared just now replaces every older secret)
        keep = {} if "direct" in new_secrets else dict(old.get("secrets") or {}, **(ask_.get("secrets") or {}))
        same = keep or old.get("secrets") == new_secrets
        d["peers"][device] = {"yes": True, "theirs": bool(theirs or ask_.get("theirs") or (old.get("theirs") and same)),
                              "secrets": dict(keep, **new_secrets), "t": time.time()}
        if not d.get("owner") and ask_.get("owner"):
            d["owner"] = ask_["owner"]
    try:
        request(device, "POST", "/own/yes", {"owner": owner()}, timeout=6)
    except peers.PeerError:
        pass  # (it's off: it hears about it when it's back, see sync())


def answer(device, yes):
    """The person's answer to a question on this device."""
    a = asks().get(device)
    if not a:
        raise OwnError("That question is gone. Add the device again.")
    if yes:
        _say_yes(device, a.get("secrets") or {}, theirs=a.get("theirs"))
        return
    try:
        request(device, "POST", "/own/bye", timeout=6)
    except peers.PeerError:
        pass
    with _change() as d:
        d["asks"].pop(device, None)
        d["removed"][device] = time.time()


def remove(device):
    """Takes a device out of this person's group: the other devices drop it too."""
    try:
        request(device, "POST", "/own/bye", timeout=4)
    except peers.PeerError:
        pass
    _drop(device)
    for other in devices():
        threading.Thread(target=_poke, args=(other,), daemon=True).start()


def _poke(device):
    """Has DEVICE look at this one's list now (a stolen phone must be out everywhere at once)."""
    try:
        request(device, "POST", "/own/yes", {"owner": owner()}, timeout=4)
    except peers.PeerError:
        pass


def _drop(device, when=None):
    with _change() as d:
        d["peers"].pop(device, None)
        d["asks"].pop(device, None)
        d["removed"][device] = when or time.time()


# ---------------------------------------------------------------------- the service: keeping up with the group

def _sync_one(device):
    try:
        status, got = request(device, "GET", "/own/state", timeout=6)
    except peers.PeerError:
        return
    if status == 410:  # (it took this one out, or forgot it)
        d = load()
        if (d["peers"].get(device) or {}).get("theirs"):
            with _change() as d:
                d["peers"].pop(device, None)
        return
    if status != 200:
        return
    learn(device, got)


def learn(device, got):
    """What another own device says: its yes, who else is in the group, who was taken out."""
    members, new = _members(), []
    with _change() as d:
        p = d["peers"].get(device)
        if not p:
            return
        p["theirs"] = got.get("yes") is True
        if not mutual(device, d):
            return
        gone = got.get("removed") if isinstance(got.get("removed"), dict) else {}
        for x, t in gone.items():
            q = d["peers"].get(x) or d["asks"].get(x)
            if x != me() and isinstance(t, (int, float)) and q and t > q.get("t", 0):
                d["peers"].pop(x, None)
                d["asks"].pop(x, None)
                d["removed"][x] = t
        with_ = got.get("with") if isinstance(got.get("with"), dict) else {}
        for x, v in with_.items():
            if x == me() or x not in members or not isinstance(v, dict) or len(str(v.get("secret") or "")) != 64:
                continue
            q = d["peers"].get(x) or d["asks"].get(x)
            if q:
                q.setdefault("secrets", {})[device] = str(v["secret"])
            elif float(v.get("t") or 0) > d["removed"].get(x, 0):
                d["asks"][x] = {"via": device, "secrets": {device: str(v["secret"])}, "t": time.time()}
                new.append(x)
    for x in new:
        osdep.notify("Server Link: is this yours too?", f"{peers.name_of(x)} was added to your devices on "
                     f"{peers.name_of(device)}. Open Server Link, My devices, to say yes here too.")


_busy = threading.Lock()


def sync():
    """(the service, now and then) Asks every device this one said yes to."""
    d = load()
    if not d["peers"] or not _busy.acquire(blocking=False):
        return
    try:
        members = _members()
        if members:
            gone = [x for x in list(d["peers"]) + list(d["asks"]) if x not in members]
            if gone:  # (taken out of the network)
                with _change() as c:
                    for x in gone:
                        c["peers"].pop(x, None)
                        c["asks"].pop(x, None)
        near = peers.found(max_age=600)
        for x, p in d["peers"].items():
            if x in members and x in near and p.get("yes"):
                _sync_one(x)
    finally:
        _busy.release()


# ---------------------------------------------------------------------- answering the others

def serve(h, method, path, who):
    """/own/… on this device (daemon.Handler h). WHO: the verified member asking."""
    from .daemon import _drain, _send_json
    if path == "/own/ask" and method == "POST":
        data = h.read_json(65536)
        commit = str(data.get("commit") or "")
        if len(commit) != 64:
            return h.error(400, "That ask isn't complete.")
        key = crypto.new_key()
        with _lock:
            for x in [x for x, v in _asked.items() if time.time() - v[2] > 60]:
                _asked.pop(x)
            _asked[who] = (commit, key, time.time(), str(data.get("owner") or "")[:40])
        return _send_json(h, 200, {"public": crypto.public_pem(key)})
    if path == "/own/open" and method == "POST":
        pub = str(h.read_json(65536).get("public") or "")
        with _lock:
            got = _asked.pop(who, None)
        if not got or time.time() - got[2] > 60 or not hmac.compare_digest(commit_of(pub), got[0]):
            return h.error(409, "Something changed the question on the way. Try again.")
        try:
            secret = shared_secret(crypto.key_pem(got[1]), pub, me(), who)
        except ValueError:
            return h.error(400, "That isn't a key.")
        n = number(who, me(), pub, crypto.public_pem(got[1]))
        with _change() as d:
            d["asks"][who] = {"number": n, "secrets": {"direct": secret}, "owner": got[3], "t": time.time()}
        osdep.notify("Server Link: is this your device?", f"{peers.name_of(who)} wants to be one of your devices. "
                     f"Open Server Link, My devices, and compare the number {n}.")
        return _send_json(h, 200, {"ok": True})
    d = load()
    if who not in d["peers"] and who not in d["asks"]:
        _drain(h)
        return h.error(410, f"{peers.name_of(me())} isn't one of your devices (any more).")
    kind = _proved(who, method, h.path, h.headers.get("X-Own"), d)
    if not kind:
        _drain(h)
        return h.error(403, "That request isn't signed by one of this device's group.")
    if path == "/own/yes" and method == "POST":
        name = str(h.read_json(65536).get("owner") or "")[:40]
        with _change() as d:
            if who in d[kind]:
                d[kind][who]["theirs"] = True
            if not d.get("owner"):
                d["owner"] = name
        threading.Thread(target=_sync_one, args=(who,), daemon=True).start()
        return _send_json(h, 200, {"ok": True})
    if path == "/own/bye" and method == "POST":
        _drain(h)
        with _change() as d:
            d[kind].pop(who, None)
        return _send_json(h, 200, {"ok": True})
    if path == "/own/state" and method == "GET":
        return _send_json(h, 200, describe(who, d) if kind == "peers" else {"yes": False})
    if kind != "peers" or not mutual(who, d):
        _drain(h)
        return h.error(403, f"Say yes to this on {peers.name_of(me())} first (Server Link, My devices).")
    if path.startswith("/own/files/"):
        from . import ownfiles
        return ownfiles.serve(h, method, path)
    if path == "/own/line" or path.startswith("/own/line/"):
        from . import line
        return line.serve(h, method, path, who)
    _drain(h)
    return h.error(404, "Not here.")


def describe(who, d):
    out = {"yes": bool((d["peers"].get(who) or {}).get("yes")), "owner": d.get("owner") or ""}
    if mutual(who, d):
        out["with"] = {x: {"secret": _between(d["master"], x, who), "t": d["peers"][x]["t"]}
                       for x in d["peers"] if x != who and mutual(x, d)}
        out["removed"] = d["removed"]
    return out
