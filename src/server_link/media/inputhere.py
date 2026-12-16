# SPDX-License-Identifier: GPL-3.0-or-later
"""`server-link --input-here`: the "Mouse & keyboard here" node. Reads the JSON lines of
a Mouse & keyboard channel on stdin and moves this computer's mouse and presses its keys.

Wayland (KDE, GNOME…): through the desktop's Remote Desktop portal, so the desktop asks
the person at this computer before anything is controlled (once; it remembers).
X11: through xdotool."""

import asyncio
import json
import secrets
import shutil
import subprocess
import sys
import os

from .. import paths, store

PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
BUTTONS = {1: 0x110, 2: 0x112, 4: 0x111}  # (left, middle, right as evdev codes)


async def _wayland(lines):
    from dbus_next import Message, Variant
    from dbus_next.aio import MessageBus
    bus = await MessageBus().connect()
    intro = await bus.introspect(PORTAL, PATH)
    obj = bus.get_proxy_object(PORTAL, PATH, intro)
    rd = obj.get_interface("org.freedesktop.portal.RemoteDesktop")
    sc = obj.get_interface("org.freedesktop.portal.ScreenCast")
    sender = bus.unique_name[1:].replace(".", "_")

    async def request(call, *args):
        token = "sl" + secrets.token_hex(6)
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        done = asyncio.get_running_loop().create_future()

        def on_response(msg):
            if msg.path == path and msg.member == "Response" and not done.done():
                done.set_result(msg.body)
        bus.add_message_handler(on_response)
        await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                               interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                               body=[f"type='signal',path='{path}',member='Response'"]))
        opts = dict(args[-1])
        opts["handle_token"] = Variant("s", token)
        await call(*args[:-1], opts)
        code, results = await done
        if code != 0:
            raise RuntimeError("The person at this computer said no (or closed the question).")
        return results
    res = await request(rd.call_create_session, {"session_handle_token": Variant("s", "sl" + secrets.token_hex(4))})
    session = res["session_handle"].value
    saved = os.path.join(paths.state(), "remote-desktop-token.json")
    opts = {"types": Variant("u", 1 | 2), "persist_mode": Variant("u", 2)}
    token = store.load(saved, {}).get("token")
    if token:
        opts["restore_token"] = Variant("s", token)
    await request(rd.call_select_devices, session, opts)
    await request(sc.call_select_sources, session, {"types": Variant("u", 1), "multiple": Variant("b", False)})
    res = await request(rd.call_start, session, "", {})
    if "restore_token" in res:
        store.save(saved, {"token": res["restore_token"].value})
    stream, props = res["streams"].value[0]
    w, h = props.get("size", Variant("(ii)", [1920, 1080])).value
    held = 0
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, lines.readline)
        if not line:
            return 0
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("t") == "move":
            await rd.call_notify_pointer_motion_absolute(session, {}, stream, float(ev["x"]) * w, float(ev["y"]) * h)
            b = int(ev.get("b", 0))
            for bit, code in BUTTONS.items():
                if (b ^ held) & bit:
                    await rd.call_notify_pointer_button(session, {}, code, 1 if b & bit else 0)
            if b & 8:
                await rd.call_notify_pointer_axis_discrete(session, {}, 0, -1)
            if b & 16:
                await rd.call_notify_pointer_axis_discrete(session, {}, 0, 1)
            held = b & 7
        elif ev.get("t") == "key":
            await rd.call_notify_keyboard_keysym(session, {}, int(ev["k"]), 1 if ev.get("d") else 0)


def _x11(lines):
    geo = subprocess.run(["xdotool", "getdisplaygeometry"], capture_output=True, text=True).stdout.split()
    w, h = (int(geo[0]), int(geo[1])) if len(geo) == 2 else (1920, 1080)
    held = 0
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        cmd = []
        if ev.get("t") == "move":
            cmd = ["mousemove", str(int(float(ev["x"]) * w)), str(int(float(ev["y"]) * h))]
            b = int(ev.get("b", 0))
            for bit, n in ((1, "1"), (2, "2"), (4, "3")):
                if (b ^ held) & bit:
                    cmd += ["mousedown" if b & bit else "mouseup", n]
            if b & 8:
                cmd += ["click", "4"]
            if b & 16:
                cmd += ["click", "5"]
            held = b & 7
        elif ev.get("t") == "key":
            cmd = ["keydown" if ev.get("d") else "keyup", hex(int(ev["k"]))]
        if cmd:
            subprocess.run(["xdotool", *cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0


def main(argv):
    try:
        if os.environ.get("WAYLAND_DISPLAY"):
            return asyncio.run(_wayland(sys.stdin))
        if shutil.which("xdotool"):
            return _x11(sys.stdin)
        print("Can't control this computer: install xdotool.", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - shown on the node
        print(f"Can't control this computer: {e}", file=sys.stderr)
        return 1
