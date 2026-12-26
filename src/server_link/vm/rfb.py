# SPDX-License-Identifier: GPL-3.0-or-later
"""A small VNC (RFB 3.8) client for the virtual machines' screens: QEMU shows a VM's
screen on a local VNC port; this reads it as raw frames (for ffmpeg) and sends mouse and
keyboard to it. Only what QEMU speaks: no password, raw pixels, desktop size changes."""

import socket
import struct
import threading
import zlib


class RFBError(Exception):
    pass


def _read(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise RFBError("The virtual machine's screen closed.")
        buf += chunk
    return bytes(buf)


class Screen:
    """Connects to QEMU's VNC; frame() gives the newest full picture as BGRX bytes."""

    RAW, ZLIB, DESKTOP_SIZE = 0, 6, -223

    def __init__(self, host=None, port=None, timeout=10, sock=None, small=False):
        """sock: a connection that leads to a screen already. small: packed pictures (over the network)."""
        self.sock = sock or socket.create_connection((host, port), timeout=timeout)
        self.unpack = zlib.decompressobj()
        self.lock = threading.Lock()
        version = _read(self.sock, 12)
        if not version.startswith(b"RFB "):
            raise RFBError("That isn't a VNC screen.")
        self.sock.sendall(b"RFB 003.008\n")
        count = _read(self.sock, 1)[0]
        types = _read(self.sock, count) if count else b""
        if 1 not in types:
            raise RFBError("The virtual machine's screen wants a password.")
        self.sock.sendall(b"\x01")
        if struct.unpack(">I", _read(self.sock, 4))[0] != 0:
            raise RFBError("The virtual machine's screen said no.")
        self.sock.sendall(b"\x01")  # (shared: the VM's own window stays open too)
        w, h = struct.unpack(">HH", _read(self.sock, 4))
        _read(self.sock, 16)
        name_len = struct.unpack(">I", _read(self.sock, 4))[0]
        self.name = _read(self.sock, name_len).decode(errors="replace")
        self.sock.settimeout(None)
        self.resize(w, h)
        # 32 bits per pixel, little endian, B G R X in memory
        self.sock.sendall(struct.pack(">BxxxBBBBHHHBBBxxx", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        kinds = [self.ZLIB] * small + [self.RAW, self.DESKTOP_SIZE]
        self.sock.sendall(struct.pack(f">BxH{len(kinds)}i", 2, len(kinds), *kinds))
        self.ask(full=True)

    def resize(self, w, h):
        self.w, self.h = w, h
        self.buf = bytearray(w * h * 4)

    def ask(self, full=False):
        self.sock.sendall(struct.pack(">BBHHHH", 3, 0 if full else 1, 0, 0, self.w, self.h))

    def update(self):
        """Reads one screen update. True when the size changed."""
        kind = _read(self.sock, 1)[0]
        if kind == 0:
            _read(self.sock, 1)
            count = struct.unpack(">H", _read(self.sock, 2))[0]
            resized = False
            for _ in range(count):
                x, y, w, h, enc = struct.unpack(">HHHHi", _read(self.sock, 12))
                if enc == self.DESKTOP_SIZE:
                    with self.lock:
                        self.resize(w, h)
                    resized = True
                    continue
                if enc == self.ZLIB:
                    data = self.unpack.decompress(_read(self.sock, struct.unpack(">I", _read(self.sock, 4))[0]))
                    if len(data) != w * h * 4:
                        raise RFBError("A garbled picture.")
                elif enc == self.RAW:
                    data = _read(self.sock, w * h * 4)
                else:
                    raise RFBError(f"Unexpected picture kind {enc}.")
                with self.lock:
                    row = w * 4
                    for r in range(h):
                        start = ((y + r) * self.w + x) * 4
                        self.buf[start:start + row] = data[r * row:(r + 1) * row]
            self.ask(full=resized)
            return resized
        if kind == 1:  # colour map: not used with true colour
            _read(self.sock, 3)
            n = struct.unpack(">H", _read(self.sock, 2))[0]
            _read(self.sock, n * 6)
        elif kind == 2:  # bell
            pass
        elif kind == 3:
            n = struct.unpack(">xxxI", _read(self.sock, 7))[0]
            _read(self.sock, n)
        return False

    def frame(self):
        with self.lock:
            return self.w, self.h, bytes(self.buf)

    # ------------------------------------------------------------------ input
    def key(self, keysym, down):
        self.sock.sendall(struct.pack(">BBxxI", 4, 1 if down else 0, keysym))

    def pointer(self, x, y, buttons):
        x = max(0, min(self.w - 1, int(x)))
        y = max(0, min(self.h - 1, int(y)))
        self.sock.sendall(struct.pack(">BBHH", 5, buttons & 0xFF, x, y))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
