# SPDX-License-Identifier: GPL-3.0-or-later
"""Calls between the machines of a network: computer to phone, phone to phone, any way round.

The caller opens POST /call on the other machine (Upgrade: server-link-call). When it can't reach that
machine, it says so in its GET /net/state ("call": the call's id) and the other one opens
POST /callback/ID here instead. After the 101 both write pieces at the same time:
  1 byte what, 2 bytes length, then that many bytes
  "A" sound: 48000 Hz, one channel, 16 bit (little end first), 20 ms a piece
  "J" JSON: {"state": "hello" | "ringing" | "answered" | "declined" | "ended" | "missed"}, others are ignored
  "P" nothing, every 2 seconds: a side that's silent for 12 seconds is gone
The side that opened the connection says "hello" first; the other one writes nothing before that.

A computer has one call at a time. state/call.json says how it's going (the call window reads it), and
the local port takes the person's clicks: {"token", "call": {"do": "start", "device"} …}."""

import json
import os
import queue
import secrets
import struct
import subprocess
import threading
import time

from .. import osdep, paths, store
from . import bond, callsound, peers, state

UPGRADE = "server-link-call"
RING_SECONDS = 60
LOST = 12
HEAD = struct.Struct(">cH")
_lock = threading.RLock()
_now = {"call": None}
_wants = {}  # device -> Call it should fetch, because this machine can't reach it


class CallError(peers.PeerError):
    """Shown to the person as it is."""


class Wire:
    """The two-way connection of a call."""

    def __init__(self, sock, keep=None):
        self.conn, self.keep = bond.Duplex(sock), keep
        self.out, self.over = queue.Queue(maxsize=200), threading.Event()
        self.heard = time.monotonic()
        threading.Thread(target=self._write, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()

    def _put(self, kind, data=b""):
        try:
            self.out.put_nowait(HEAD.pack(kind, len(data)) + data)
        except queue.Full:
            pass

    def sound(self, pcm):
        if self.out.qsize() < 12:  # (a slow moment: skip a bit rather than be late for the rest of the call)
            self._put(b"A", pcm)

    def say(self, **data):
        self._put(b"J", json.dumps(data).encode())

    def _write(self):
        while True:
            data = self.out.get()
            if data is None:
                return self.conn.close()
            try:
                self.conn.send(data)
            except (OSError, ValueError):
                self.over.set()
                return self.conn.close()

    def _watch(self):
        while not self.over.wait(2):
            if time.monotonic() - self.heard > LOST:
                self.over.set()
                self.conn.kill()
            self._put(b"P")

    def read(self, on_sound, on_json):
        """Until the connection ends."""
        try:
            while head := self.conn.exact(HEAD.size):
                kind, n = HEAD.unpack(bytes(head))
                data = self.conn.exact(n) if n else b""
                if data is None:
                    break
                self.heard = time.monotonic()
                if kind == b"A":
                    on_sound(bytes(data[:len(data) // 2 * 2]))
                elif kind == b"J":
                    try:
                        got = json.loads(bytes(data))
                    except ValueError:
                        continue
                    if isinstance(got, dict):
                        on_json(got)
        except (OSError, ValueError):
            pass
        finally:
            self.close()

    def close(self):
        """What was said before still goes out."""
        if not self.over.is_set():
            self.over.set()
            self.out.put(None)


def open_wire(device, path, headers=None, timeout=10):
    """A Wire to DEVICE's PATH. CallError: it answered and said no; PeerError: it can't be reached."""
    h = dict(headers or {}, Upgrade=UPGRADE, Connection="Upgrade")
    h["Content-Length"] = "0"
    conn, r = peers.open_request(device, "POST", path, None, h, timeout)
    if r.status != 101:
        raw = r.read()
        conn.close()
        if r.status == 404:
            raise CallError(f"The Server Link on {peers.name_of(device)} is too old for calls. Update it there, then try again.")
        raise CallError(peers._error_text(raw, f"{peers.name_of(device)} said no ({r.status})."))
    w = Wire(conn.sock, (conn, r))
    w.say(state="hello")
    return w


def accept_wire(h):
    """The Wire of a request to this machine (daemon.Handler h)."""
    from .daemon import _drain
    _drain(h)
    h.send_response(101)
    h.send_header("Upgrade", UPGRADE)
    h.send_header("Connection", "Upgrade")
    h.end_headers()
    h.wfile.flush()
    h.close_connection = True
    return Wire(h.connection)


def is_call(h):
    if h.headers.get("Upgrade", "").lower() == UPGRADE:
        return True
    h.error(400, f"This needs \"Upgrade: {UPGRADE}\".")
    return False


# ---------------------------------------------------------------------- a call

class Call:
    """state: calling (looking for the other machine), ringing, connecting, active, ended."""
    kind = "call"

    def __init__(self, device, out, cid=None):
        self.id = cid or secrets.token_hex(8)
        self.device, self.out = device, out
        self.state, self.reason, self.since, self.muted = "calling" if out else "ringing", "", 0, False
        self.wire = self.talk = self.ring = None
        self.said_yes = False
        self.over = threading.Event()

    def describe(self):
        return {"id": self.id, "kind": self.kind, "device": self.device, "name": peers.name_of(self.device), "out": self.out,
                "state": self.state, "reason": self.reason, "since": self.since, "muted": self.muted, "at": time.time()}

    def save(self):
        with _lock:
            if _now["call"] in (self, None):
                store.save(status_path(), self.describe(), private=True)

    def set(self, new):
        with _lock:
            if self.state == "ended" or self.state == new:
                return
            self.state = new
            if new == "active":
                self.since = time.time()
        if self.ring and new != "ringing":
            self.ring.close()
            self.ring = None
        self.save()

    def start_ring(self, tone=False):
        if not self.ring and not os.environ.get("SERVER_LINK_CALL_QUIET"):
            self.ring = callsound.Ring(tone)

    def end(self, reason="", tell=None):
        with _lock:
            if self.state == "ended":
                return
            self.state, self.reason = "ended", reason
            if _wants.get(self.device) is self:
                _wants.pop(self.device)
        self.over.set()
        if self.ring:
            self.ring.close()
        if self.wire:
            if tell:
                self.wire.say(state=tell)
            self.wire.close()
        self.save()
        with _lock:
            if _now["call"] is self:
                _now["call"] = None
            talk, self.talk = self.talk, None
        if talk:
            talk.close()

    # ------------------------------------------------------------------ this side calls
    def dial(self):
        try:
            wire = open_wire(self.device, "/call", {"X-Call": self.id})
        except CallError as e:
            return self.end(str(e))
        except peers.PeerError as e:
            with _lock:
                if self.state == "ended":
                    return
                _wants[self.device] = self  # (it may reach this machine all the same: see fetch())
            if not self.over.wait(RING_SECONDS / 2) and self.state == "calling":
                self.end(str(e))
            return
        self.run(wire)

    def run(self, wire):
        with _lock:
            if self.state == "ended" or self.wire:
                wire.close()
                return
            self.wire = wire
        threading.Timer(RING_SECONDS, self.nobody).start()
        if not self.out:
            wire.say(state="ringing")
        wire.read(self.on_sound, self.on_json)
        self.end("The connection was lost." if self.state == "active" else "The call ended.")

    def nobody(self):
        if self.state in ("calling", "ringing"):
            self.end("Nobody answered." if self.out else "You missed this call.", "missed")

    def on_sound(self, pcm):
        talk = self.talk
        if talk:
            talk.feed(pcm)

    def on_json(self, got):
        s, name = got.get("state"), peers.name_of(self.device)
        if s == "ringing" and self.out and self.state == "calling":
            self.set("ringing")
            self.start_ring(tone=True)
        elif s == "answered" and self.out:
            self.begin()
        elif s == "declined":
            self.end(f"{name} can't talk right now.")
        elif s in ("ended", "missed"):
            missed = not self.out and self.state == "ringing"
            if missed:
                osdep.notify("Server Link: missed call", f"{name} called.", icon="call-missed")
            self.end("You missed this call." if missed else "The call ended.")

    def begin(self):
        """Both talk now."""
        with _lock:
            if self.state in ("active", "ended") or self.talk:
                return
            self.set("active")
        try:
            talk = callsound.Talk(self.id, self.mic)
        except (OSError, RuntimeError) as e:
            return self.end(f"The microphone or speakers didn't start: {e}", "ended")
        with _lock:
            if self.state != "ended":
                self.talk = talk
                return
        talk.close()

    def mic(self, pcm):
        self.wire.sound(bytes(len(pcm)) if self.muted else pcm)

    # ------------------------------------------------------------------ the person's clicks
    def answer(self):
        if self.out or self.state != "ringing":
            return
        self.said_yes = True
        if self.wire:
            self.wire.say(state="answered")
            self.begin()

    def hangup(self):
        if self.state == "ringing" and not self.out:
            return self.end("You didn't take this call.", "declined")
        self.end("The call ended.", "ended")

    def mute(self, on):
        self.muted = bool(on)
        self.save()

    def tones(self, text):
        pass


def status_path():
    return os.path.join(paths.state(), "call.json")


def status():
    """How this computer's call is going ({} when there's none), for the window and the command line."""
    s = store.load(status_path(), {}) or {}
    return s if s.get("state") else {}


def current():
    return _now["call"]


def take(call):
    """CALL is this computer's call now, unless there's one already."""
    with _lock:
        if _now["call"]:
            return False
        _now["call"] = call
    call.save()
    return True


def can_ring():
    return state.kind() != "server" and state.settings()["calls"] and not os.environ.get("SERVER_LINK_VM") \
        and not os.environ.get("SERVER_LINK_EXTRA")


def start(device):
    members = ((state.network() or {}).get("plan") or {}).get("members", {})
    if device == state.identity()["device"] or device not in members or members[device].get("spare"):
        raise CallError("That machine isn't in the network.")
    if members[device].get("kind") == "server":
        raise CallError("Nobody sits at a server, so it can't be called.")
    now = _now["call"]
    if now and now.kind == "call" and not now.out and now.device == device and now.state == "ringing":
        now.answer()  # (calling somebody who's calling here right now: that's the answer)
        return now
    c = Call(device, True)
    if not take(c):
        raise CallError("You're in a call already. Hang up first.")
    show_window()
    threading.Thread(target=c.dial, daemon=True).start()
    return c


def serve(h, who):
    """POST /call: WHO calls this machine."""
    if not is_call(h):
        return
    name = peers.name_of(state.identity()["device"])
    if not can_ring():
        return h.error(409, f"{name} doesn't take calls.")
    cid = str(h.headers.get("X-Call") or "")[:32]
    c = Call(who, False, cid)
    if not _meet(c, who):
        # (both called at once and this computer's call is the one that stays: it has to get there before this no does)
        mine, until = _now["call"], time.monotonic() + 5
        while mine and mine.out and mine.device == who and mine.state == "calling" and time.monotonic() < until:
            time.sleep(0.05)
        return h.error(409, f"{name} is in another call.")
    wire = accept_wire(h)
    _ring(c)
    c.run(wire)


def _meet(c, who):
    """Room for the call C from WHO? Two who call each other at the same moment are simply connected:
    the call of the one with the smaller id stays."""
    with _lock:
        mine = _now["call"]
        crossed = mine and mine.kind == "call" and mine.out and mine.device == who and mine.state in ("calling", "ringing")
        if crossed and who < state.identity()["device"]:
            _now["call"] = None
            mine.end()
            c.said_yes = True
        return take(c)


def _ring(c):
    if c.said_yes:
        c.state = "ringing"

        def yes():
            for _ in range(50):
                if c.wire:
                    return c.answer()
                time.sleep(0.05)
        threading.Thread(target=yes, daemon=True).start()
    else:
        c.start_ring()
        osdep.notify(f"{peers.name_of(c.device)} is calling", "Answer in the Server Link call window.", icon="call-start")
    show_window()


def wants(who):
    """The id of a call WHO should fetch from here, or None (GET /net/state's "call")."""
    c = _wants.get(who)
    return c.id if c and c.state == "calling" else None


_fetching = set()


def fetch(device, cid):
    """DEVICE has a call for this machine but can't reach it."""
    if not isinstance(cid, str) or not 0 < len(cid) <= 32 or not cid.isalnum() or cid in _fetching or not can_ring():
        return
    c = Call(device, False, cid)
    if not _meet(c, device):
        return
    _fetching.add(cid)

    def run():
        try:
            wire = open_wire(device, "/callback/" + cid)
        except peers.PeerError:
            return c.end("The call ended.")
        _ring(c)
        c.run(wire)
    threading.Thread(target=run, daemon=True).start()


def serve_back(h, who, cid):
    """POST /callback/ID: WHO fetches the call this machine has for it."""
    if not is_call(h):
        return
    c = _wants.get(who)
    if not c or c.id != cid:
        return h.error(409, "That call is over.")
    _wants.pop(who, None)
    c.run(accept_wire(h))


# ---------------------------------------------------------------------- the person here

def command(data):
    """What the call window (or the command line) asks this service. The answer as a dict."""
    do, c = data.get("do"), current()
    try:
        if do == "start":
            return {"ok": True, "id": start(str(data.get("device") or "")).id}
        if do == "dial":
            from . import line
            return {"ok": True, "id": line.dial(str(data.get("number") or "")).id}
        if not c:
            return {"error": "There's no call right now."}
        if do == "answer":
            c.answer()
        elif do == "hangup":
            c.hangup()
        elif do == "mute":
            c.mute(data.get("on"))
        elif do == "tones":
            c.tones(str(data.get("text") or ""))
        else:
            return {"error": "Unknown."}
        return {"ok": True}
    except peers.PeerError as e:
        return {"error": str(e)}


def tell(**data):
    """command() of this computer's service, from the window or the command line."""
    import socket

    from . import channels
    try:
        with socket.create_connection(("127.0.0.1", channels.local_port()), timeout=30) as s:
            s.sendall(json.dumps({"token": state.local_token(), "call": data}).encode() + b"\n")
            got = json.loads(s.makefile("rb").readline(65536) or b"{}")
    except (OSError, ValueError) as e:
        raise CallError("Server Link's service isn't running on this computer.") from e
    if not got.get("ok"):
        raise CallError(got.get("error") or "That didn't work.")
    return got


_window = {"proc": None}


def show_window():
    """The call window. The service may have started before the desktop, so it asks for its screen first."""
    if os.environ.get("SERVER_LINK_CALL_NO_WINDOW"):
        return
    p = _window["proc"]
    if p and p.poll() is None:
        return
    env = dict(os.environ)
    if osdep.LINUX:
        env.update(_desktop())
        if not env.get("WAYLAND_DISPLAY") and not env.get("DISPLAY"):
            return
    try:
        _window["proc"] = subprocess.Popen(osdep.command("--call-window"), env=env, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        print(f"Server Link: the call window didn't open ({e})", flush=True)


def _desktop():
    wanted = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "KDE_FULL_SESSION",
              "KDE_SESSION_VERSION", "QT_QPA_PLATFORMTHEME", "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_WAYLAND_RECONNECT")
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return {k: v for k, _, v in (x.partition("=") for x in out.splitlines()) if k in wanted and v}
