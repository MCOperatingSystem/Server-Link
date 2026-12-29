# SPDX-License-Identifier: GPL-3.0-or-later
"""Real phone calls on this person's computers.

The phone tells the other devices of its group (own.py) that it rings, and who calls. Each computer shows
it. Taking the call: Android lets no app hear a phone call, so the sound comes over Bluetooth, from a
Linux computer the phone is paired with (phoneline.py). That can be this one, or any other computer of
the group that's near the phone: it passes the call on.

  POST /own/line        {"state": "ringing" | "active" | "idle", "id", "name", "number"}   from the phone
  POST /own/line/do     {"do": "decline" | "hangup"}   to the phone
  POST /own/line/where  {"number", "dial"} -> {"here"}   does a phone connected to you ring with that number?
                        (dial: is a phone connected at all?)
  POST /own/line/sound  (Upgrade: server-link-call, X-Line: answer | dial, X-Number) take that call, or call
                        that number, and pass it on; pieces as in calls.py, and {"tones": "1"}"""

import re
import threading
import time
import urllib.parse

from .. import osdep
from . import calls, callsound, own, peers, phoneline, state
from .phoneline import LineError

HELP = ("Your phone isn't connected to a computer of yours over Bluetooth. Pair it with this computer (or another Linux "
        "computer of yours near the phone) and allow phone calls for it, then try again.")


class LineCall(calls.Call):
    kind = "line"

    def __init__(self, device, out, ref="", number="", name=""):
        super().__init__(device, out)
        self.ref, self.number, self.caller, self.problem = ref, number, name, ""
        self.here = None  # (the call as phoneline.py gives it, when the phone is connected to this computer)
        self.echo = None

    def describe(self):
        return dict(super().describe(), number=self.number, caller=self.caller, problem=self.problem)

    def nobody(self):
        pass  # (the phone network decides how long it rings)

    # ------------------------------------------------------------------ taking it, or calling someone
    def answer(self):
        if not self.out and self.state == "ringing":
            self.problem = ""
            self.set("connecting")
            threading.Thread(target=self._go, daemon=True).start()

    def _go(self):
        try:
            if self.out:
                got = phoneline.gateways()
                here = _dial(got[0], self.number) if got else None
            else:
                here = phoneline.find(self.number)
                if here:
                    phoneline.answer(here)
            if here:
                return self._here(here)
            helper = _helper(self.number, self.out)
            if not helper:
                raise LineError(HELP)
            headers = own.headers(helper, "POST", "/own/line/sound")
            headers.update({"X-Line": "dial" if self.out else "answer", "X-Number": urllib.parse.quote(self.number)})
            self.run(calls.open_wire(helper, "/own/line/sound", headers, timeout=20))
        except (LineError, peers.PeerError) as e:
            if self.out:
                return self.end(str(e))
            self.problem = str(e)
            with calls._lock:
                if self.state != "ended":
                    self.state = "ringing"  # (it still rings: the phone itself can be picked up)
            self.save()

    def _here(self, here):
        self.here = here
        if not self.out:
            self.set("active")
        self.echo = callsound.Echo(self.id)
        if self.echo.sink:
            threading.Thread(target=phoneline.keep_routed, daemon=True,
                             args=(here["address"], self.echo.sink, self.echo.source, lambda: not self.over.is_set())).start()
        try:
            _follow(here, self.over, lambda s: self.set("active" if s in ("active", "held") else "ringing"))
        finally:
            self.end("The call ended.")

    def on_json(self, got):
        if got.get("state") == "ringing" and self.out:
            self.set("ringing")
        elif got.get("state") == "answered":
            self.begin()
        elif got.get("state") == "ended":
            self.end(str(got.get("reason") or "The call ended."))

    # ------------------------------------------------------------------ the person's clicks
    def hangup(self):
        ringing, here = self.state == "ringing" and not self.out, self.here
        self.end("You declined this call." if ringing else "The call ended.", "ended")
        threading.Thread(target=self._stop, args=(ringing, here), daemon=True).start()

    def _stop(self, ringing, here):
        try:
            here = here or (phoneline.find(self.number) if ringing else None)
            if here:
                return phoneline.hangup(here)
            if ringing and self.device in own.devices():
                own.call(self.device, "POST", "/own/line/do", {"do": "decline"}, timeout=8)
        except (LineError, peers.PeerError) as e:
            osdep.notify("Server Link: the phone still rings", str(e))

    def mute(self, on):
        super().mute(on)
        if self.echo and self.echo.source:
            phoneline._pactl("set-source-mute", self.echo.source, "1" if on else "0")

    def tones(self, text):
        if self.here:
            try:
                phoneline.tones(self.here, text)
            except LineError:
                pass
        elif self.wire:
            self.wire.say(tones=text)

    def end(self, reason="", tell=None):
        super().end(reason, tell)
        echo, self.echo = self.echo, None
        if echo:
            echo.close()


def _dial(gateway, number):
    before = {c["path"] for c in phoneline.calls()}
    phoneline.dial(gateway, number)
    for _ in range(20):
        new = [c for c in phoneline.calls() if c["path"] not in before and c["gateway"] == gateway["path"]]
        if new:
            return new[0]
        time.sleep(0.5)
    raise LineError("The phone didn't start the call.")


def _follow(here, over, on_state):
    """Until the call is gone (or OVER)."""
    missing = 0
    while not over.wait(0.7):
        now = next((c for c in phoneline.calls() if c["path"] == here["path"] and c["state"] != "disconnected"), None)
        missing = 0 if now else missing + 1
        if missing > 2:
            return
        if now:
            on_state(now["state"])


def _helper(number, dialing):
    """Another computer of this person that's connected to the ringing phone."""
    members = ((state.network() or {}).get("plan") or {}).get("members", {})
    near = peers.found(max_age=600)
    found, asks = [], []

    def ask(d):
        try:
            if own.call(d, "POST", "/own/line/where", {"number": number, "dial": dialing}, timeout=6).get("here"):
                found.append(d)
        except peers.PeerError:
            pass
    for d in own.devices():
        if d in near and members.get(d, {}).get("kind") != "phone":
            asks.append(threading.Thread(target=ask, args=(d,), daemon=True))
            asks[-1].start()
    end = time.monotonic() + 7
    while time.monotonic() < end and not found and any(t.is_alive() for t in asks):
        time.sleep(0.05)
    return found[0] if found else None


def dial(number):
    """Calls a real phone number through this person's phone."""
    number = re.sub(r"[^0-9+*#]", "", number)
    if len(number) < 2:
        raise calls.CallError("Type a phone number first.")
    c = LineCall(state.identity()["device"], True, number=number)
    c.state = "connecting"
    if not calls.take(c):
        raise calls.CallError("You're in a call already. Hang up first.")
    calls.show_window()
    threading.Thread(target=c._go, daemon=True).start()
    return c


# ---------------------------------------------------------------------- what the group's devices ask

def serve(h, method, path, who):
    from .daemon import _drain, _send_json
    if method != "POST":
        _drain(h)
        return h.error(404, "Not here.")
    if path == "/own/line":
        rings(who, h.read_json(65536))
        return _send_json(h, 200, {"ok": True})
    if path == "/own/line/where":
        data = h.read_json(65536)
        here = phoneline.gateways() if data.get("dial") else phoneline.find(str(data.get("number") or ""))
        return _send_json(h, 200, {"here": bool(here)})
    if path == "/own/line/sound":
        return _pass_on(h)
    _drain(h)
    return h.error(404, "Not here.")


def rings(phone, data):
    """The phone says what its line does."""
    what, ref = data.get("state"), str(data.get("id") or "")[:64]
    c = calls.current()
    mine = c if c and c.kind == "line" and c.device == phone and not c.out else None
    if what == "ringing":
        number, name = str(data.get("number") or "")[:40], str(data.get("name") or "")[:80]
        if mine and mine.ref == ref:
            if (number and not mine.number) or (name and not mine.caller):  # (Android says who it is a moment later)
                mine.number, mine.caller = number or mine.number, name or mine.caller
                mine.save()
            return
        if mine and mine.state == "ringing":  # (it never said that the call before stopped)
            mine.end("You missed this call.")
        if not calls.can_ring():
            return
        c = LineCall(phone, False, ref, number, name)
        if not calls.take(c):
            return
        c.start_ring()
        threading.Thread(target=_forget, args=(c,), daemon=True).start()
        osdep.notify(f"{name or number or 'Someone'} is calling {peers.name_of(phone)}", "Answer in the Server Link call window.",
                     icon="call-start")
        calls.show_window()
    elif mine and mine.state == "ringing":
        mine.end("Taken on the phone." if what == "active" else "You missed this call.")
    elif mine and what == "idle" and mine.state == "active":
        mine.end("The call ended.")


def _forget(c):
    """A phone that went away while ringing never says that it stopped."""
    if not c.over.wait(90) and c.state == "ringing":
        c.end("You missed this call.")


_passing = threading.Lock()


def _pass_on(h):
    """This computer has the phone; the call is talked on another one."""
    if not calls.is_call(h):
        return
    number = urllib.parse.unquote(str(h.headers.get("X-Number") or ""))[:40]
    out = h.headers.get("X-Line") == "dial"
    if not _passing.acquire(blocking=False):
        return h.error(409, "That computer passes on another call already.")
    try:
        silent = here = None
        try:
            if out:
                got = phoneline.gateways()
                here = _dial(got[0], re.sub(r"[^0-9+*#]", "", number)) if got else None
            else:
                here = phoneline.find(number)
            if not here:
                return h.error(409, "The phone doesn't ring any more.")
            silent = phoneline.Silent(h.connection.fileno())
            if not out:
                phoneline.answer(here)
        except LineError as e:
            if silent:
                silent.close()
            return h.error(409, str(e))
        c = calls.current()  # (it rings on this computer too)
        if c and c.kind == "line" and c.state == "ringing":
            c.end("Taken on another computer.")
        _carry(calls.accept_wire(h), here, silent, out)
    finally:
        _passing.release()


def _carry(wire, here, silent, out):
    over, rec, play = threading.Event(), None, None
    said = {"answered": False}

    def follow(s):
        if s in ("active", "held") and not said["answered"]:
            said["answered"] = True
            wire.say(state="answered")
        elif out and not said["answered"]:
            wire.say(state="ringing")

    def told(got):
        if got.get("state") == "ended":
            over.set()
            wire.close()
        elif isinstance(got.get("tones"), str):
            try:
                phoneline.tones(here, got["tones"])
            except LineError:
                pass

    def watch():
        _follow(here, over, follow)
        if not over.is_set():
            wire.say(state="ended")
            over.set()
        wire.close()
    try:
        play = callsound.Player(callsound._pa("pacat", silent.mic) + ["--playback"])
        rec = callsound.Recorder(callsound._pa("parec", silent.voice + ".monitor"), wire.sound)
        for fn, args in ((phoneline.keep_routed, (here["address"], silent.voice, silent.mic + ".monitor", lambda: not over.is_set())),
                         (watch, ())):
            threading.Thread(target=fn, args=args, daemon=True).start()
        wire.read(play.feed, told)
    finally:
        over.set()
        for x in (rec, play, silent):
            if x:
                x.close()
        if any(c["path"] == here["path"] and c["state"] != "disconnected" for c in phoneline.calls()):
            try:
                phoneline.hangup(here)
            except LineError:
                pass
