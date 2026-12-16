# SPDX-License-Identifier: GPL-3.0-or-later
"""`server-link --vm-screen FPS`: a VM's screen (QEMU's VNC) as a Matroska stream on
stdout, for the "VM screen" node. Stops when the VM's screen changes size, so the node
starts again at the new size."""

import os
import subprocess
import sys
import threading
import time

from .rfb import RFBError, Screen


def main(argv):
    fps = max(1, min(60, int(argv[0]) if argv and argv[0].isdigit() else 30))
    port = int(os.environ.get("SERVER_LINK_VM_VNC") or 0)
    if not port:
        print("This isn't a virtual machine's Server Link.", file=sys.stderr)
        return 2
    for _ in range(100):  # (QEMU may still be starting)
        try:
            screen = Screen("127.0.0.1", port)
            break
        except (OSError, RFBError):
            time.sleep(0.2)
    else:
        print("Can't see the virtual machine's screen.", file=sys.stderr)
        return 1
    changed = threading.Event()

    def read():
        try:
            while True:
                if screen.update():
                    changed.set()
                    return
        except (OSError, RFBError):
            changed.set()
    threading.Thread(target=read, daemon=True).start()
    while screen.w * screen.h == 0 and not changed.wait(0.1):
        pass
    w, h, _ = screen.frame()
    enc = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr0",
                            "-video_size", f"{w}x{h}", "-framerate", str(fps), "-i", "-", "-c:v", "rawvideo",
                            "-f", "nut", "-"], stdin=subprocess.PIPE)
    step = 1 / fps
    nxt = time.time()
    try:
        while not changed.is_set():
            _, _, data = screen.frame()
            enc.stdin.write(data)
            nxt += step
            time.sleep(max(0, nxt - time.time()))
    except (BrokenPipeError, OSError):
        pass
    finally:
        screen.close()
        try:
            enc.stdin.close()
        except OSError:
            pass
        enc.wait()
    return 0
