# SPDX-License-Identifier: GPL-3.0-or-later
"""Commands in a sandbox (vm/worker.py's Box).

  box.py serve SOCKET           runs in the sandbox and waits
  box.py run SOCKET COMMAND     runs outside: COMMAND runs in there, with this program's own input and
                                output, and this program ends the way it did"""

import os
import signal
import socket
import subprocess
import sys
import threading


def answer(c):
    with c:
        data, fds, _, _ = socket.recv_fds(c, 8, 3)
        size = int.from_bytes(data, "big")
        text = b""
        while len(text) < size:
            block = c.recv(size - len(text))
            if not block:
                return
            text += block
        try:
            p = subprocess.Popen(["bash", "-c", "cd; " + text.decode()], stdin=fds[0], stdout=fds[1], stderr=fds[2], start_new_session=True)
        finally:
            for f in fds:
                os.close(f)

        over = threading.Event()

        def gone():   # (whoever asked was stopped: so is the command)
            try:
                if not c.recv(1) and not over.is_set():
                    os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        threading.Thread(target=gone, daemon=True).start()
        code = p.wait()
        over.set()
        try:
            c.sendall(bytes([code if code >= 0 else 128 - code]))
        except OSError:
            pass


def main():
    what, path = sys.argv[1:3]
    folder, name = os.path.split(path)
    os.chdir(folder)   # (a socket's path can't be long)
    if what == "serve":
        if os.path.exists(name):
            os.remove(name)
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(name)
        srv.listen(64)
        while True:
            threading.Thread(target=answer, args=(srv.accept()[0],), daemon=True).start()
    text = sys.argv[3].encode()
    with socket.socket(socket.AF_UNIX) as c:
        c.connect(name)
        socket.send_fds(c, [len(text).to_bytes(8, "big")], [0, 1, 2])
        c.sendall(text)
        code = c.recv(1)
    return code[0] if code else 255


sys.exit(main())
