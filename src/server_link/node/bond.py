# SPDX-License-Identifier: GPL-3.0-or-later
"""One stream over several connections at once ("dual channel"): two computers joined by Wi-Fi
and by a USB cable send a file over both, and the speeds add up.

Every way to the other machine (ways.py) gets its own encrypted connection, a "leg":
    POST /bond/SID   Upgrade: server-link-bond   X-Bond: new|join
Then both ends send frames on it: type (1 byte), number (8), length (4), content.
    DATA   piece NUMBER of the stream; an empty one is its end
    ACK    NUMBER pieces were used up at this end; the content (8 bytes) is how many arrived
    RESET  this end gave up
Whichever leg is free takes the next piece, so each one carries as much as it can. A piece on a
leg that broke, or that keeps everything waiting, is sent again on another one: a cable can be
pulled out (or plugged in) in the middle of a file. What's inside is one ordinary request to
the other machine's service, in both directions, so files, the NAS and everything else that
moves a lot of bytes use it the same way. android/core's Bond.kt is the same for phones."""

import collections
import http.client
import os
import re
import secrets
import select
import socket
import ssl
import struct
import threading
import time

DATA, ACK, RESET = 0, 1, 2
HEAD = struct.Struct("!BQI")
PIECE = 256 * 1024
WINDOW = 32 * 1024 * 1024  # (pieces not used up at the other end yet: at most this much)
MAX_PIECE = 1 << 20
GIVE_UP = 20               # seconds without any way to the other machine
EXTRA_AFTER = 1 << 20      # bytes before the other ways are opened (a small file doesn't need them)
MAX_LEGS = 6
# what may be asked inside a bond (joining and the like need the real connection)
INSIDE = ("/chan/", "/pull/", "/nas/", "/own/files/", "/compute")

_WANT = (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError, InterruptedError)


class Duplex:
    """A connection one thread reads while another writes (Python's encrypted sockets can't do
    that by themselves in every version)."""

    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        sock.settimeout(0)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass  # (not a network connection)
        # little waits in the system's own buffers, so a slow way doesn't hoard pieces
        if hasattr(socket, "TCP_NOTSENT_LOWAT"):
            _set(sock, socket.TCP_NOTSENT_LOWAT, 2 * PIECE)
        if hasattr(socket, "TCP_USER_TIMEOUT"):
            _set(sock, socket.TCP_USER_TIMEOUT, 15000)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass

    def _wait(self, write):
        fd = self.sock.fileno()
        if fd < 0:
            raise OSError("closed")
        if hasattr(select, "poll"):
            p = select.poll()
            p.register(fd, select.POLLOUT if write else select.POLLIN)
            p.poll()
        else:
            select.select([] if write else [fd], [fd] if write else [], [fd])

    def recv(self, n):
        """Some bytes (b"" at the end)."""
        while True:
            try:
                with self.lock:
                    return self.sock.recv(n)
            except ssl.SSLWantWriteError:
                self._wait(True)
            except _WANT:
                self._wait(False)
            except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                return b""

    def exact(self, n):
        """Exactly N bytes, or None when it ended."""
        buf = bytearray(n)
        view, got = memoryview(buf), 0
        while got < n:
            try:
                with self.lock:
                    r = self.sock.recv_into(view[got:])
            except ssl.SSLWantWriteError:
                self._wait(True)
                continue
            except _WANT:
                self._wait(False)
                continue
            except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                return None
            if not r:
                return None
            got += r
        return buf

    def send(self, data):
        view = memoryview(data)
        while view:
            try:
                with self.lock:
                    n = self.sock.send(view)
                view = view[n:]
            except ssl.SSLWantReadError:
                self._wait(False)
            except _WANT:
                self._wait(True)

    def end(self):
        """Nothing more comes from here (what was sent still arrives)."""
        try:
            socket.socket.shutdown(self.sock, socket.SHUT_WR)  # (SSLSocket's own would forget the keys)
        except OSError:
            pass

    def kill(self):
        try:
            socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self):
        self.kill()
        try:
            self.sock.close()
        except OSError:
            pass


def _set(sock, option, value):
    try:
        sock.setsockopt(socket.IPPROTO_TCP, option, value)
    except OSError:
        pass


def pump(a, b):
    """Copies between two connections, both ways, until both directions ended."""
    a, b = Duplex(a), Duplex(b)

    def one(src, dst):
        try:
            while block := src.recv(PIECE):
                dst.send(block)
            dst.end()
        except (OSError, ValueError):
            a.kill()
            b.kill()
    t = threading.Thread(target=one, args=(b, a), daemon=True)
    t.start()
    one(a, b)
    t.join()
    a.close()
    b.close()


class Leg:
    def __init__(self, conn, way):
        self.conn, self.way = conn, way
        self.told = (0, 0)      # the last ACK sent on it
        self.again = False      # a piece came twice: the other end missed an ACK
        self.pace = 0.05        # seconds a piece takes on it, lately
        self.dead = False


class Session:
    """One end of a bond. The program's end of the stream is an ordinary socket (self.app)."""

    def __init__(self):
        self.app, self.mine = socket.socketpair()
        for s in (self.app, self.mine):
            for o in (socket.SO_SNDBUF, socket.SO_RCVBUF):
                try:
                    s.setsockopt(socket.SOL_SOCKET, o, 1 << 20)
                except OSError:
                    pass
        self.cv = threading.Condition()
        self.legs = []
        self.no_legs = time.monotonic()
        self.over = self.failed = False
        self.moved = 0
        self.ways = {}             # name of a way -> bytes it carried (both directions)
        # sending
        self.queue = collections.deque()   # (number, content) not sent yet
        self.flight = collections.OrderedDict()  # number -> [content, {legs}, when]
        self.lost = collections.deque()    # numbers whose leg broke
        self.sizes = collections.deque()   # sizes of the pieces not used up yet
        self.waiting = 0                   # their sum
        self.next_out = self.used_there = 0
        self.end_out = False
        # receiving
        self.early = {}
        self.early_bytes = 0
        self.ready = collections.deque()
        self.next_in = self.used = 0
        self.end_in = self.end_used = False
        for f in (self._from_app, self._to_app):
            threading.Thread(target=f, daemon=True).start()

    # ------------------------------------------------------------------ the program's side
    def _from_app(self):
        while True:
            try:
                block = self.mine.recv(PIECE)
            except OSError:
                block = b""
            with self.cv:
                while self.waiting > WINDOW and not self.over:
                    self.cv.wait(1)
                if self.over:
                    return
                self.queue.append((self.next_out, block))
                self.sizes.append(len(block))
                self.waiting += len(block)
                self.next_out += 1
                self.end_out = not block
                self.cv.notify_all()
            if not block:
                return

    def _to_app(self):
        while True:
            with self.cv:
                while not self.ready and not self.over:
                    self.cv.wait()
                if self.over:
                    return
                block = self.ready.popleft()
            try:
                if block:
                    self.mine.sendall(block)
                else:
                    self.mine.shutdown(socket.SHUT_WR)
            except OSError:
                if block:  # (the program here closed it before everything was in)
                    self.fail()
                    return
            with self.cv:
                self.used += 1
                self.moved += len(block)
                self.end_used = not block
                self.cv.notify_all()
            if not block:
                return

    # ------------------------------------------------------------------ the legs
    def add(self, sock, way):
        """A new leg; run() it in a thread. None when the bond is over."""
        leg = Leg(Duplex(sock), way)
        with self.cv:
            if self.over or len(self.legs) >= MAX_LEGS * 2:
                return None
            self.legs.append(leg)
            self.cv.notify_all()
        return leg

    def run(self, leg):
        """Reads a leg until it ends."""
        t = threading.Thread(target=self._write, args=(leg,), daemon=True)
        t.start()
        try:
            while head := leg.conn.exact(HEAD.size):
                kind, n, size = HEAD.unpack(head)
                if size > MAX_PIECE:
                    raise ValueError("too big")
                body = leg.conn.exact(size) if size else b""
                if body is None:
                    break
                self._got(leg, kind, n, body)
        except (OSError, ValueError, struct.error):
            pass
        self.drop(leg)
        t.join(20)
        leg.conn.close()

    def drop(self, leg):
        """A leg broke (or its way is gone): what it still carried goes over the others."""
        with self.cv:
            if leg.dead:
                return
            leg.dead = True
            if leg in self.legs:
                self.legs.remove(leg)
            if not self.legs:
                self.no_legs = time.monotonic()
            for n, item in self.flight.items():
                item[1].discard(leg)
                if not item[1]:
                    self.lost.append(n)
            self.cv.notify_all()
        leg.conn.kill()

    def _got(self, leg, kind, n, body):
        with self.cv:
            if kind == DATA:
                self.ways[leg.way] = self.ways.get(leg.way, 0) + len(body)
                if n < self.next_in or n in self.early:
                    leg.again = True
                else:
                    self.early[n] = body
                    self.early_bytes += len(body)
                    if self.early_bytes > 2 * WINDOW:
                        raise ValueError("too much")
                    while self.next_in in self.early:
                        block = self.early.pop(self.next_in)
                        self.early_bytes -= len(block)
                        self.ready.append(block)
                        self.next_in += 1
            elif kind == ACK:
                there = struct.unpack("!Q", body)[0]
                if n > self.next_out or there > self.next_out:
                    raise ValueError("never sent")
                while self.used_there < n:
                    self.waiting -= self.sizes.popleft()
                    self.used_there += 1
                now = time.monotonic()
                while self.flight and next(iter(self.flight)) < there:
                    _, (_, on, when) = self.flight.popitem(last=False)
                    if len(on) == 1:
                        by = next(iter(on))
                        by.pace = 0.8 * by.pace + 0.2 * (now - when)
            elif kind == RESET:
                self.cv.release()
                try:
                    self.fail(tell=False)
                finally:
                    self.cv.acquire()
            self.cv.notify_all()

    def _finished(self):
        return self.end_used and self.end_out and self.used_there == self.next_out

    def _job(self, leg):
        """What this leg sends now: (header, content), None to wait, False when it's done."""
        if leg.dead:
            return False
        if self.failed:
            return HEAD.pack(RESET, 0, 0), b""
        state = (self.used, self.next_in)
        if state != leg.told and (leg.again or self.used == self.next_in or self.used - leg.told[0] >= 4) or leg.again:
            leg.told, leg.again = state, False
            return HEAD.pack(ACK, self.used, 8), struct.pack("!Q", self.next_in)
        if self._finished():
            return False
        now = time.monotonic()
        while self.lost:
            n = self.lost.popleft()
            item = self.flight.get(n)
            if item and not item[1]:
                item[1].add(leg)
                item[2] = now
                return HEAD.pack(DATA, n, len(item[0])), item[0]
        if not self.queue and self.flight:
            # nothing new to send: help with what everyone waits for, when it's late
            n, item = next(iter(self.flight.items()))
            if leg not in item[1] and now - item[2] > 2 * leg.pace + 0.03:
                item[1].add(leg)
                return HEAD.pack(DATA, n, len(item[0])), item[0]
        if self.queue:
            n, block = self.queue.popleft()
            self.flight[n] = [block, {leg}, now]
            self.moved += len(block)
            return HEAD.pack(DATA, n, len(block)), block
        return None

    def _write(self, leg):
        try:
            while True:
                with self.cv:
                    while (job := self._job(leg)) is None:
                        self.cv.wait(0.05 if self.flight and len(self.legs) > 1 else 5)
                if not job:
                    break
                head, block = job
                if len(block) <= 4096:
                    leg.conn.send(head + block)
                else:
                    leg.conn.send(head)
                    leg.conn.send(block)
                if head[0] == DATA:
                    with self.cv:
                        self.ways[leg.way] = self.ways.get(leg.way, 0) + len(block)
                elif head[0] == RESET:
                    break
        except (OSError, ValueError):
            self.drop(leg)
            return
        leg.conn.end()
        if not leg.dead:
            self._stop()
            time.sleep(2)  # (the other end reads the rest and hangs up)
            leg.conn.kill()

    # ------------------------------------------------------------------ the end
    def _stop(self):
        with self.cv:
            if self.over:
                return
            self.over = True
            self.cv.notify_all()
        try:
            self.mine.close()
        except OSError:
            pass

    def fail(self, tell=True):
        """Breaks the stream off at both ends."""
        with self.cv:
            if self.over:
                return
            self.failed = tell
            legs = list(self.legs)
            self.over = True
            self.cv.notify_all()
        try:
            self.mine.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.mine.close()
        if not tell:
            for leg in legs:
                self.drop(leg)

    def stranded(self):
        """Seconds without a single leg."""
        with self.cv:
            return 0 if self.legs or self.over else time.monotonic() - self.no_legs


# ---------------------------------------------------------------------- the side that answers

_sessions = {}  # (who, sid) -> Session
_lock = threading.Lock()


def serve(h, who, sid):
    """POST /bond/SID on this machine (daemon.Handler h): one leg, until it ends."""
    from .daemon import _drain
    if h.headers.get("Upgrade", "").lower() != "server-link-bond" or not re.fullmatch(r"[0-9a-f]{32}", sid):
        return h.error(400, "This needs \"Upgrade: server-link-bond\".")
    _drain(h)
    new = None
    with _lock:
        s = _sessions.get((who, sid))
        if not s and h.headers.get("X-Bond") == "new":
            if sum(k[0] == who for k in _sessions) >= 64:
                return h.error(429, "Too many transfers at once.")
            s = new = _sessions[(who, sid)] = Session()
    if not s:
        return h.error(409, "That transfer is over.")
    if new:
        threading.Thread(target=_inside, args=(new, who, h.client_address, h.server, type(h)), daemon=True).start()
        threading.Thread(target=_watch, args=(new, (who, sid)), daemon=True).start()
    h.close_connection = True
    # (said before the leg is added: nothing else may go out first)
    h.connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: server-link-bond\r\nConnection: Upgrade\r\n\r\n")
    leg = s.add(h.connection, h.client_address[0])
    if leg:
        s.run(leg)


class Inside(socket.socket):
    """The stream inside a bond, as the service's connection: every leg showed WHO's certificate."""
    bond_device = None

    def setsockopt(self, *args):
        try:
            super().setsockopt(*args)
        except OSError:
            pass  # (a network connection's options: this isn't one)


def _inside(session, who, address, server, handler):
    sock = Inside(fileno=session.app.detach())
    sock.bond_device = who
    sock.settimeout(600)
    try:
        handler(sock, address, server)
    except OSError:
        pass
    finally:
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        sock.close()


def _watch(session, key):
    while not session.over:
        time.sleep(1)
        if session.stranded() > GIVE_UP + 5:
            session.fail(tell=False)
    with _lock:
        _sessions.pop(key, None)


# ---------------------------------------------------------------------- the side that asks

class Unsupported(Exception):
    """The other machine's Server Link is older."""


def read_head(sock):
    """(status, headers) of an answer, and not a byte more (what follows belongs to the stream)."""
    raw = b""
    while not raw.endswith(b"\r\n\r\n"):
        c = sock.recv(1)
        if not c or len(raw) > 16384:
            raise OSError("no answer")
        raw += c
    lines = raw.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    headers = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:] if x)}
    return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0, headers


def _dial(device, way, sid, how):
    from . import peers, ways
    sock = ways.dial(device, way)
    try:
        extra = "" if way.via else "".join(f"{k}: {v}\r\n" for k, v in peers._with_port({}).items())
        sock.sendall(f"POST /bond/{sid} HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-bond\r\n"
                     f"Connection: Upgrade\r\nX-Bond: {how}\r\n{extra}Content-Length: 0\r\n\r\n".encode())
        status, _ = read_head(sock)
    except BaseException:
        sock.close()
        raise
    if status != 101:
        sock.close()
        if status in (400, 404, 405):
            raise Unsupported()
        raise OSError(f"said no ({status})")
    return sock


def connect(device):
    """A socket to DEVICE's service that uses every way there is. Unsupported when that machine
    can't, OSError when it can't be reached."""
    from . import ways
    if not ways.can_bond(device):
        raise Unsupported()
    sid = secrets.token_hex(16)
    last = OSError("no way there")
    for way in ways.all_ways(device):
        try:
            sock = _dial(device, way, sid, "new")
            break
        except (OSError, http.client.HTTPException, ways.peers_error()) as e:
            last = e
            ways.failed(way)
    else:
        raise OSError(str(last)) from last
    s = Session()
    leg = s.add(sock, way)
    threading.Thread(target=s.run, args=(leg,), daemon=True).start()
    threading.Thread(target=_keep, args=(s, device, sid), daemon=True).start()
    return s.app


def _keep(s, device, sid):
    """Opens a leg on every other way once there's enough to send, and on ways that appear later
    (a cable plugged in, Wi-Fi back); drops the legs whose way is gone."""
    from . import ways
    begin = time.monotonic()
    dialing = set()

    def open_leg(way):
        try:
            sock = _dial(device, way, sid, "join")
            leg = s.add(sock, way)
            if not leg:
                sock.close()
                return
            dialing.discard(way)
            s.run(leg)
        except Exception:  # noqa: BLE001 - this way doesn't work now: tried again later
            ways.failed(way)
        finally:
            dialing.discard(way)
    while not s.over:
        if s.moved > EXTRA_AFTER or not s.legs or time.monotonic() - begin > 2:
            there = ways.all_ways(device)
            with s.cv:
                legs = list(s.legs)
            for leg in legs:
                if ways.gone(leg.way):
                    s.drop(leg)
            busy = {leg.way for leg in legs if not leg.dead} | dialing
            for way in there:
                if way not in busy and len(busy) < MAX_LEGS:
                    busy.add(way)
                    dialing.add(way)
                    threading.Thread(target=open_leg, args=(way,), daemon=True).start()
            if s.stranded() > GIVE_UP:
                s.fail(tell=False)
            time.sleep(1)
        else:
            time.sleep(0.02)
    if os.environ.get("SERVER_LINK_BOND_LOG"):  # (for the tests: what went where)
        with open(os.environ["SERVER_LINK_BOND_LOG"], "a", encoding="utf-8") as f:
            for way, n in s.ways.items():
                f.write(f"{way.label()}\t{n}\n")


# ---------------------------------------------------------------------- the machine in the middle

def serve_relay(h, device):
    """POST /relay/DEVICE: another member reaches DEVICE through a cable of this machine. What
    passes is encrypted between those two: this machine can't read it."""
    from . import ways
    from .daemon import _drain
    _drain(h)
    if h.headers.get("Upgrade", "").lower() != "server-link-relay":
        return h.error(400, "This needs \"Upgrade: server-link-relay\".")
    net = h.headers.get("X-Net", "")
    sock = None
    for way in ways.direct(device):
        if way.net == net:
            try:
                sock = ways.connect_tcp(way, 5)
                break
            except OSError:
                ways.failed(way)
    if not sock:
        return h.error(502, "That machine isn't next to this one (any more).")
    h.close_connection = True
    h.connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: server-link-relay\r\nConnection: Upgrade\r\n\r\n")
    pump(h.connection, sock)
    return None
