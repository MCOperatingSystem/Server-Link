# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs inside work machines while they compile together. The machines can't reach each other (nor
anything else at home), so the compile jobs go through Server Link: this end speaks over its own
input and output, node/work.py passes everything on to the other machine.

  tunnel.py head COUNT PORT   where the build runs: 127.0.0.1:PORT, PORT+1, … are the helpers
  tunnel.py helper PORT       a helper: its compile service listens on 127.0.0.1:PORT

A message: which helper (2 bytes), which connection (4), how long (4), then the bytes. Length 0: that
connection is over."""

import os
import socket
import struct
import sys
import threading

HEAD = struct.Struct(">HII")
write_lock = threading.Lock()
conns = {}          # (helper, connection) -> socket
lock = threading.Lock()


def send(helper, conn, data):
    with write_lock:
        view = memoryview(HEAD.pack(helper, conn, len(data)) + data)
        while view:
            view = view[os.write(1, view):]


def read(n):
    out = b""
    while len(out) < n:
        block = os.read(0, n - len(out))
        if not block:
            os._exit(0)
        out += block
    return out


def pump(key, s):
    """What comes out of a local connection goes into the tunnel."""
    try:
        while block := s.recv(65536):
            send(*key, block)
    except OSError:
        pass
    send(*key, b"")


def end(key, s):
    try:
        s.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def listen(helper, port):
    srv = socket.create_server(("127.0.0.1", port), backlog=256)
    n = 0
    while True:
        s, _ = srv.accept()
        n += 1
        with lock:
            conns[helper, n] = s
        threading.Thread(target=pump, args=((helper, n), s), daemon=True).start()


def main():
    helping = sys.argv[1] == "helper"
    if helping:
        port = int(sys.argv[2])
    else:
        for i in range(int(sys.argv[2])):
            threading.Thread(target=listen, args=(i, int(sys.argv[3]) + i), daemon=True).start()
    while True:
        helper, conn, size = HEAD.unpack(read(HEAD.size))
        data = read(size)
        key = helper, conn
        with lock:
            s = conns.get(key)
        if s is None and helping and data:
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=10)
                s.settimeout(None)
            except OSError:
                send(helper, conn, b"")
                continue
            with lock:
                conns[key] = s
            threading.Thread(target=pump, args=(key, s), daemon=True).start()
        if s is None:
            continue
        if not data:
            end(key, s)
            with lock:
                conns.pop(key, None)
            continue
        try:
            s.sendall(data)
        except OSError:
            pass


main()
