# SPDX-License-Identifier: GPL-3.0-or-later
"""Screen sharing on Wayland (KDE, GNOME…): the desktop itself asks the person which
screen or window to share (xdg-desktop-portal), PipeWire gives the picture, GStreamer
writes it to stdout as Matroska for ffmpeg. `server-link --screencast FPS CURSOR`.
The portal remembers the choice (persist mode), so it asks once."""

import asyncio
import os
import secrets
import subprocess
import sys

from .. import paths, store

PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SC = "org.freedesktop.portal.ScreenCast"


async def _share(fps, cursor):
    from dbus_next import Message, Variant
    from dbus_next.aio import MessageBus
    bus = await MessageBus().connect()
    intro = await bus.introspect(PORTAL, PATH)
    portal = bus.get_proxy_object(PORTAL, PATH, intro).get_interface(SC)
    sender = bus.unique_name[1:].replace(".", "_")

    async def request(call, *args):
        token = "sl" + secrets.token_hex(6)
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        done = asyncio.get_running_loop().create_future()

        def on_response(msg):
            if msg.path == path and msg.member == "Response" and not done.done():
                done.set_result(msg.body)
        bus.add_message_handler(on_response)
        await bus.call(Message(
            destination="org.freedesktop.DBus", path="/org/freedesktop/DBus", interface="org.freedesktop.DBus",
            member="AddMatch", signature="s", body=[f"type='signal',path='{path}',member='Response'"]))
        opts = dict(args[-1]) if args else {}
        opts["handle_token"] = Variant("s", token)
        await call(*args[:-1], opts)
        code, results = await done
        if code != 0:
            raise RuntimeError("Screen sharing was cancelled.")
        return results
    res = await request(portal.call_create_session, {"session_handle_token": Variant("s", "sl" + secrets.token_hex(4))})
    session = res["session_handle"].value
    saved = os.path.join(paths.state(), "screencast-token.json")
    opts = {"types": Variant("u", 1 | 2), "multiple": Variant("b", False),
            "cursor_mode": Variant("u", 2 if cursor else 1), "persist_mode": Variant("u", 2)}
    token = store.load(saved, {}).get("token")
    if token:
        opts["restore_token"] = Variant("s", token)
    await request(portal.call_select_sources, session, opts)
    res = await request(portal.call_start, session, "", {})
    if "restore_token" in res:
        store.save(saved, {"token": res["restore_token"].value})
    node = res["streams"].value[0][0]
    fd = await portal.call_open_pipe_wire_remote(session, {})
    return fd, node


def main(argv):
    fps = argv[0] if argv else "30"
    cursor = (argv[1] if len(argv) > 1 else "1") == "1"
    try:
        fd, node = asyncio.run(_share(fps, cursor))
    except Exception as e:  # noqa: BLE001 - shown in the node's settings
        print(f"Screen sharing didn't start: {e}", file=sys.stderr)
        return 1
    pipeline = ["gst-launch-1.0", "-q", "pipewiresrc", f"fd={fd}", f"path={node}", "do-timestamp=true",
                "keepalive-time=1000", "!", "videorate", "!", f"video/x-raw,framerate={int(fps)}/1", "!",
                "videoconvert", "!", "video/x-raw,format=I420", "!", "matroskamux", "streamable=true", "!", "fdsink", "fd=1"]
    return subprocess.call(pipeline, pass_fds=(fd,))
