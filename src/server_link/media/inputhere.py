# SPDX-License-Identifier: GPL-3.0-or-later
"""`server-link --input-here`: the "Mouse & keyboard here" node. Reads the JSON lines of
a Mouse & keyboard channel on stdin and moves this computer's mouse and presses its keys.

Wayland (KDE, GNOME…): through the desktop's Remote Desktop portal, so the desktop asks
the person at this computer before anything is controlled (once; it remembers).
X11: through xdotool. Windows: SendInput."""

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


# X11 keysyms -> Windows virtual keys (letters and digits are handled by their character)
VK = {0xFF08: 0x08, 0xFF09: 0x09, 0xFF0D: 0x0D, 0xFF8D: 0x0D, 0xFF1B: 0x1B, 0xFFFF: 0x2E, 0xFF50: 0x24, 0xFF57: 0x23,
      0xFF55: 0x21, 0xFF56: 0x22, 0xFF51: 0x25, 0xFF52: 0x26, 0xFF53: 0x27, 0xFF54: 0x28, 0xFF63: 0x2D,
      0xFFE1: 0xA0, 0xFFE2: 0xA1, 0xFFE3: 0xA2, 0xFFE4: 0xA3, 0xFFE9: 0xA4, 0xFFEA: 0xA5, 0xFE03: 0xA5,
      0xFFEB: 0x5B, 0xFFEC: 0x5C, 0xFFE5: 0x14, 0x20: 0x20, 0xFF67: 0x5D, 0xFF61: 0x2C}
VK.update({0xFFBD + i: 0x6F + i for i in range(1, 13)})  # (F1…F12)
EXTENDED = {0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x2D, 0xA3, 0xA5, 0x5B, 0x5C, 0x5D}


def _windows(lines):
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    def send(*inputs):
        arr = (INPUT * len(inputs))(*inputs)
        user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))

    def mouse(flags, x=0, y=0, data=0):
        i = INPUT(type=0)
        i.u.mi = MOUSEINPUT(x, y, ctypes.c_ulong(data & 0xFFFFFFFF).value, flags, 0, 0)
        return i

    def key(vk=0, scan=0, flags=0):
        i = INPUT(type=1)
        i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
        return i
    MOVE, ABS, VIRTUAL, WHEEL = 0x0001, 0x8000, 0x4000, 0x0800
    DOWN = {1: 0x0002, 2: 0x0020, 4: 0x0008}
    UP = {1: 0x0004, 2: 0x0040, 4: 0x0010}
    held = 0
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("t") == "move":
            x = int(max(0.0, min(1.0, float(ev["x"]))) * 65535)
            y = int(max(0.0, min(1.0, float(ev["y"]))) * 65535)
            out = [mouse(MOVE | ABS | VIRTUAL, x, y)]
            b = int(ev.get("b", 0))
            for bit in (1, 2, 4):
                if (b ^ held) & bit:
                    out.append(mouse((DOWN if b & bit else UP)[bit]))
            if b & 8:
                out.append(mouse(WHEEL, data=120))
            if b & 16:
                out.append(mouse(WHEEL, data=-120))
            held = b & 7
            send(*out)
        elif ev.get("t") == "key":
            k, down = int(ev["k"]), bool(ev.get("d"))
            vk = VK.get(k)
            if vk:
                send(key(vk, 0, (0 if down else 0x0002) | (0x0001 if vk in EXTENDED else 0)))
                continue
            ch = chr(k & 0xFFFFFF if k >= 0x01000000 else k)
            scan = user32.VkKeyScanW(ord(ch)) if len(ch) == 1 else -1
            if scan != -1 and scan & 0xFF and not (scan >> 8) & 0x6:  # (a plain key on this keyboard)
                send(key(scan & 0xFF, 0, 0 if down else 0x0002))
            elif down:  # (anything else: typed as that character)
                send(key(0, ord(ch), 0x0004), key(0, ord(ch), 0x0004 | 0x0002))
    return 0


def main(argv):
    try:
        if sys.platform == "win32":
            return _windows(sys.stdin)
        if os.environ.get("WAYLAND_DISPLAY"):
            return asyncio.run(_wayland(sys.stdin))
        if shutil.which("xdotool"):
            return _x11(sys.stdin)
        print("Can't control this computer: install xdotool.", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - shown on the node
        print(f"Can't control this computer: {e}", file=sys.stderr)
        return 1
