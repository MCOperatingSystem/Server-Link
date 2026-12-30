# SPDX-License-Identifier: GPL-3.0-or-later
"""A phone's real calls on this computer: the phone is paired with it over Bluetooth, and this computer
is its hands-free set, like a car. (Android lets no app hear a phone call, so the sound can only come
this way.) PipeWire does the Bluetooth part since version 1.4 and says what's going on over D-Bus:

  org.pipewire.Telephony  /org/pipewire/Telephony          the phones connected (AudioGateway1)
                          /org/pipewire/Telephony/agN      its calls (Call1: State, LineIdentification)

The call's sound is two PipeWire streams of the phone. For a call that's talked on in this computer
they're put on the echo-cancelling microphone and speakers of calls.py; for a call passed on to another
computer they're put on two silent devices whose other ends go to Server Link."""

import json
import re
import shutil
import subprocess
import time

from .. import osdep

SERVICE, ROOT = "org.pipewire.Telephony", "/org/pipewire/Telephony"
AG, CALL, TRANSPORT = f"{SERVICE}.AudioGateway1", f"{SERVICE}.Call1", f"{SERVICE}.AudioGatewayTransport1"


class LineError(Exception):
    """Shown to the person as it is."""


def _busctl(*args, timeout=8):
    try:
        r = subprocess.run(["busctl", "--user", "--json=short", "--timeout=5", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise LineError(str(e)) from e
    if r.returncode:
        raise LineError(r.stderr.strip() or "The phone didn't do that.")
    try:
        return json.loads(r.stdout)["data"] if r.stdout.strip() else []
    except (ValueError, KeyError, TypeError) as e:
        raise LineError("PipeWire's answer was garbled.") from e


def _objects(path):
    got = _busctl("call", SERVICE, path, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
    out = {}
    for obj, ifaces in (got[0] if got else {}).items():
        out[obj] = {i: {k: v.get("data") for k, v in props.items()} for i, props in ifaces.items()}
    return out


def possible():
    return osdep.LINUX and bool(shutil.which("busctl")) and bool(shutil.which("pactl"))


def gateways():
    """[{"path", "address"}] phones connected to this computer as their hands-free set now."""
    if not possible():
        return []
    try:
        # (asking for a service that isn't there mustn't start anything)
        names = _busctl("call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", "s", SERVICE)
        if not names or names[0] is not True:
            return []
        return [{"path": p, "address": str(i[AG].get("Address") or "").upper()} for p, i in _objects(ROOT).items() if AG in i]
    except LineError:
        return []


def calls():
    """[{"gateway", "address", "path", "state", "number"}] of every phone connected here."""
    out = []
    for g in gateways():
        try:
            for p, i in _objects(g["path"]).items():
                if CALL in i:
                    c = i[CALL]
                    out.append({"gateway": g["path"], "address": g["address"], "path": p, "state": c.get("State") or "",
                                "number": c.get("LineIdentification") or c.get("IncomingLine") or ""})
        except LineError:
            continue
    return out


def same_number(a, b):
    """+43 660 1234567 and 0660 1234567 are the same phone."""
    a, b = (re.sub(r"\D", "", x or "") for x in (a, b))
    if not a or not b:
        return True  # (a hidden number, or the phone app may not see it)
    n = min(len(a), len(b), 7)
    return a[-n:] == b[-n:]


def find(number, states=("incoming", "waiting")):
    """The call from NUMBER that rings on a phone connected here, or None."""
    return next((c for c in calls() if c["state"] in states and same_number(c["number"], number)), None)


def exists(path):
    return any(c["path"] == path for c in calls())


def answer(call):
    _busctl("call", SERVICE, call["path"], CALL, "Answer")


def hangup(call):
    _busctl("call", SERVICE, call["path"], CALL, "Hangup")


def dial(gateway, number):
    _busctl("call", SERVICE, gateway["path"], AG, "Dial", "s", number, timeout=12)


def tones(call, text):
    text = re.sub(r"[^0-9*#]", "", text)[:32]
    if text:
        _busctl("call", SERVICE, call["gateway"], AG, "SendTones", "s", text)


def pull_sound(gateway_path):
    """Has the phone send the call's sound here, when it plays it itself."""
    try:
        t = _busctl("get-property", SERVICE, gateway_path, TRANSPORT, "State")
        if t != "active":
            _busctl("call", SERVICE, gateway_path, TRANSPORT, "Activate")
    except LineError:
        pass


# ---------------------------------------------------------------------- the call's sound

def _pactl(*args):
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=8)
    return r.stdout if r.returncode == 0 else ""


def _list(what):
    try:
        return json.loads(_pactl("-f", "json", "list", what) or "[]")
    except ValueError:
        return []


def _of(items, address):
    want = address.replace("_", ":").upper()
    out = []
    for i in items:
        p = i.get("properties") or {}
        here = str(p.get("api.bluez5.address") or "").upper()
        if not here:  # (some versions only have it in the name: bluez_input.AA_BB_CC_DD_EE_FF.2)
            m = re.search(r"([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})", str(p.get("node.name") or i.get("name") or ""))
            here = m.group(1).replace("_", ":").upper() if m else ""
        if here == want and "a2dp" not in str(p.get("api.bluez5.profile") or ""):
            out.append(i)
    return out


def route(address, sink, source):
    """Puts the phone's voice on SINK and gives the phone SOURCE as its microphone. How many of the two
    were there to be moved."""
    n = 0
    for i in _of(_list("sink-inputs"), address):
        subprocess.run(["pactl", "move-sink-input", str(i["index"]), sink], capture_output=True, timeout=8)
        n += 1
    for i in _of(_list("source-outputs"), address):
        subprocess.run(["pactl", "move-source-output", str(i["index"]), source], capture_output=True, timeout=8)
        n += 1
    return n


class Silent:
    """Two silent sound devices: what's played into one can be recorded at its other end."""

    def __init__(self, tag):
        self.modules, self.voice, self.mic = [], f"server_link_line_{tag}", f"server_link_talk_{tag}"
        for name in (self.voice, self.mic):
            got = _pactl("load-module", "module-null-sink", f"sink_name={name}", "rate=48000", "channels=1", "channel_map=mono",
                         "sink_properties=device.description=ServerLinkCall").strip()
            if not got:
                self.close()
                raise LineError("This computer's sound system doesn't let the call through (PipeWire is needed).")
            self.modules.append(got)

    def close(self):
        for m in self.modules:
            _pactl("unload-module", m)
        self.modules = []


def keep_routed(address, sink, source, alive):
    """The phone's streams appear when its sound does (after answering), and again after a Bluetooth hiccup."""
    while alive():
        try:
            route(address, sink, source)
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(0.7)
