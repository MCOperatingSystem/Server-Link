# SPDX-License-Identifier: GPL-3.0-or-later
"""Pretends to be PipeWire's telephony service (org.pipewire.Telephony) with one phone connected over
Bluetooth, for test_line.py. The phone's own sound streams are made with pacat and parec: it says 1000 Hz,
and what it's told goes into the file HEARD. Commands come over D-Bus, interface test.Phone."""

import os
import subprocess
import sys

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

ADDRESS, HEARD = "AA:BB:CC:DD:EE:FF", sys.argv[1]
ROOT = "/org/pipewire/Telephony"
AG, CALL, TRANSPORT = (f"org.pipewire.Telephony.{x}" for x in ("AudioGateway1", "Call1", "AudioGatewayTransport1"))
OM, PROPS = "org.freedesktop.DBus.ObjectManager", "org.freedesktop.DBus.Properties"
FORMAT = ["--raw", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=30", f"--property=api.bluez5.address={ADDRESS}",
          "--property=api.bluez5.profile=headset-audio-gateway"]


class Root(dbus.service.Object):
    @dbus.service.method(OM, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {dbus.ObjectPath(ROOT + "/ag0"): {AG: {"Address": ADDRESS}, TRANSPORT: {"State": "idle"}}}


class Gateway(dbus.service.Object):
    def __init__(self, bus):
        super().__init__(bus, ROOT + "/ag0")
        self.bus, self.call, self.n, self.sound, self.log = bus, None, 0, [], []

    @dbus.service.method(OM, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        c = self.call
        return dbus.Dictionary({dbus.ObjectPath(c.path): {CALL: c.props()}} if c else {}, signature="oa{sa{sv}}")

    @dbus.service.method(PROPS, in_signature="ss", out_signature="v")
    def Get(self, iface, name):
        return "idle"

    @dbus.service.method(TRANSPORT)
    def Activate(self):
        pass

    @dbus.service.method(AG, in_signature="s")
    def Dial(self, number):
        self.log.append(f"dial {number}")
        self.new(number, "dialing")
        GLib.timeout_add(1500, self.call.set, "active")

    @dbus.service.method(AG, in_signature="s")
    def SendTones(self, tones):
        self.log.append(f"tones {tones}")

    @dbus.service.method("test.Phone", in_signature="s")
    def Ring(self, number):
        self.new(number, "incoming")

    @dbus.service.method("test.Phone", out_signature="s")
    def Say(self):
        return ",".join([*self.log, self.call.state if self.call else "none"])

    @dbus.service.method("test.Phone")
    def OtherHangsUp(self):
        self.gone()

    def new(self, number, state):
        self.n += 1
        self.call = Call(self, f"{ROOT}/ag0/call{self.n}", number, state)

    def gone(self):
        self.call.remove_from_connection()
        self.call = None
        for p in self.sound:
            p.kill()
        self.sound = []

    def talk(self):
        said = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=16000", "-f",
                                 "s16le", "-ac", "1", "-"], stdout=subprocess.PIPE)
        self.sound = [said, subprocess.Popen(["pacat", "--playback", *FORMAT], stdin=said.stdout),
                      subprocess.Popen(["parec", *FORMAT], stdout=open(HEARD, "wb"))]


class Call(dbus.service.Object):
    def __init__(self, ag, path, number, state):
        super().__init__(ag.bus, path)
        self.ag, self.path, self.number, self.state = ag, path, number, state

    def props(self):
        return dbus.Dictionary({"LineIdentification": self.number, "Name": "", "State": self.state}, signature="sv")

    def set(self, state):
        self.state = state
        if state == "active":
            self.ag.talk()

    @dbus.service.method(CALL)
    def Answer(self):
        self.set("active")

    @dbus.service.method(CALL)
    def Hangup(self):
        self.ag.log.append("hangup")
        self.ag.gone()


dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
session = dbus.SessionBus()
name = dbus.service.BusName("org.pipewire.Telephony", session)
root, gateway = Root(session, ROOT), Gateway(session)
print("ready", os.getpid(), flush=True)
GLib.MainLoop().run()
