# SPDX-License-Identifier: GPL-3.0-or-later
"""Channels in action on one machine.

This machine's own apps (Audio Nodes, Server Link's window, anything) plug into channels
on 127.0.0.1:47850. They send one line of JSON first:
    {"token": <~/.local/state/server-link/local-token>, "channel": ID, "dir": "send"|"receive"}
and get one line back: {"ok": true} or {"error": "..."}. After that the connection is the
channel: what a sender writes arrives at the other machine's receivers, as it is.

What may flow is decided by this machine's inside setup: a channel only sends when its
"channel-out" node is wired to something, and only receives when its "channel-in" node is.
So whatever the admin builds, the person here (and their locks) decide.

Text and files have a shape so any app can read them:
    text   one JSON object per line: {"text": "..."}
    files  a JSON line {"file": NAME, "size": BYTES}, then exactly that many bytes
Live video and audio are a stream of whatever the sender encodes (Audio Nodes sends
MPEG-TS from ffmpeg).

Two of the inside nodes are run by this service itself:
    chat     text that arrives is kept as messages (the window shows them, and a notice pops up)
    folder   files that arrive are saved in a folder, up to a size limit
"""

import json
import os
import socket
import socketserver
import threading
import time

from .. import osdep, paths, protocol, store
from . import peers, setup as setups, state

BLOCK = 1 << 16


class Hub:
    """Who on this machine listens to which channel."""

    def __init__(self):
        self.lock = threading.Lock()
        self.receivers = {}  # cid -> set of objects with .feed(bytes) and .done()

    def add(self, cid, r):
        with self.lock:
            self.receivers.setdefault(cid, set()).add(r)

    def remove(self, cid, r):
        with self.lock:
            self.receivers.get(cid, set()).discard(r)

    def listeners(self, cid):
        with self.lock:
            return list(self.receivers.get(cid, ()))


HUB = Hub()


class Pulls:
    """Streams the other machine opened to fetch what this one sends, for when this machine
    can't reach it (its firewall, its router, its discovery) but it can reach this one."""

    WANT_FOR = 600  # (seconds a failed send keeps asking the other machine to come and get it)

    def __init__(self):
        self.lock = threading.Lock()
        self.parked = {}  # cid -> [(who, sock, done event)]
        self.wanted = {}  # cid -> time

    def want(self, cid):
        with self.lock:
            self.wanted[cid] = time.time()

    def wants(self):
        now = time.time()
        with self.lock:
            self.wanted = {c: t for c, t in self.wanted.items() if now - t < self.WANT_FOR}
            return sorted(self.wanted)

    def park(self, cid, who, sock, wait=90):
        """(the other machine's request) Waits until a sender here uses the stream."""
        done = threading.Event()
        with self.lock:
            self.parked.setdefault(cid, []).append((who, sock, done))
        if not done.wait(wait):
            with self.lock:
                left = [p for p in self.parked.get(cid, []) if p[2] is not done]
                taken = len(left) == len(self.parked.get(cid, []))
                self.parked[cid] = left
            if taken:  # (picked up just now)
                done.wait()

    def take(self, cid, who):
        """A parked stream from WHO for channel CID: (sock, done event), or None."""
        with self.lock:
            for p in self.parked.get(cid, []):
                if p[0] == who:
                    self.parked[cid].remove(p)
                    self.wanted.pop(cid, None)
                    return p[1], p[2]
        return None


PULLS = Pulls()


def plugged(cid, direction):
    """True when this machine's setup has that end of the channel wired to something."""
    ends = setups.channel_ends(state.setup_state()["setup"]).get(cid) or {}
    return bool(ends.get("in" if direction == "receive" else "out"))


def why_not(cid, direction, who=None):
    """None when it may flow, else a plain sentence."""
    net = state.network()
    if not net:
        return "This computer isn't in a network."
    ch = state.my_channels(net).get(cid)
    if not ch:
        return "That channel isn't there (any more)."
    if direction == "send" and not ch["send"]:
        return "That channel only goes the other way."
    if direction == "receive" and not ch["receive"]:
        return "That channel only goes the other way."
    if not ch["other"]:
        return "This channel isn't connected to another machine yet (the admin connects it)."
    if who and who != ch["other"]:
        return "That machine isn't on this channel."
    if not plugged(cid, direction):
        me = net["plan"]["members"].get(state.identity()["device"], {}).get("name", "this computer")
        return (f"{state.channel_label(ch)} isn't plugged into anything on {me}, so nothing "
                f"{'leaves' if direction == 'send' else 'arrives'} there.")
    return None


# ---------------------------------------------------------------------- arriving from the network

def incoming(cid, who, rfile):
    """Feeds a stream from another machine to the receivers here. Ends when it ends."""
    targets = HUB.listeners(cid)
    try:
        while True:
            block = rfile.read1(BLOCK) if hasattr(rfile, "read1") else rfile.read(BLOCK)
            if not block:
                break
            for r in list(targets):
                try:
                    r.feed(block, who)
                except Exception:  # noqa: BLE001 - one broken receiver doesn't stop the others
                    targets.remove(r)
                    HUB.remove(cid, r)
            new = [r for r in HUB.listeners(cid) if r not in targets]
            targets += new
            if not plugged(cid, "receive"):
                break  # (unplugged here a moment ago: stop taking it)
    finally:
        for r in targets:
            try:
                r.done(who)
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------- this machine's apps

class SocketReceiver:
    def __init__(self, sock):
        self.sock = sock

    def feed(self, block, who):
        self.sock.sendall(block)

    def done(self, who):
        pass


class LocalHandler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            head = json.loads(self.rfile.readline(4096) or b"{}")
        except ValueError:
            head = {}
        if not isinstance(head, dict) or not _token_ok(head.get("token")):
            return self.say({"error": "Wrong or missing token (it's in ~/.local/state/server-link/local-token)."})
        if isinstance(head.get("call"), dict):  # (the call window's buttons)
            from . import calls
            return self.say(calls.command(head["call"]))
        cid, direction = str(head.get("channel") or ""), head.get("dir")
        if direction not in ("send", "receive"):
            return self.say({"error": "\"dir\" is \"send\" or \"receive\"."})
        problem = why_not(cid, direction)
        if problem:
            return self.say({"error": problem})
        if direction == "receive":
            r = SocketReceiver(self.connection)
            HUB.add(cid, r)
            self.say({"ok": True})
            try:
                while self.rfile.read(BLOCK):  # (until the app goes)
                    pass
            except OSError:
                pass
            finally:
                HUB.remove(cid, r)
            return
        ch = state.my_channels()[cid]
        done = None
        got = PULLS.take(cid, ch["other"])
        if got:
            remote, done = got
        else:
            try:
                remote = peers.open_stream(ch["other"], cid, bulk=ch.get("type") == "files")
            except peers.Refused as e:
                return self.say({"error": str(e), "refused": True})
            except peers.PeerError as e:
                PULLS.want(cid)  # (the other machine fetches it when it can reach this one)
                got = PULLS.take(cid, ch["other"])
                if not got:
                    return self.say({"error": str(e)})
                remote, done = got
        self.say({"ok": True})
        from .share import THROTTLE
        files = ch.get("type") == "files"
        try:
            while block := self.rfile.read1(BLOCK):
                if files:
                    THROTTLE(len(block))  # (its share of the speed while other networks send too)
                remote.sendall(block)
        except OSError:
            pass
        finally:
            try:
                remote.close()
            except OSError:
                pass
            if done:
                done.set()

    def say(self, data):
        try:
            self.wfile.write(json.dumps(data).encode() + b"\n")
            self.wfile.flush()
        except OSError:
            pass


def _token_ok(tok):
    import hmac
    return isinstance(tok, str) and hmac.compare_digest(tok, state.local_token())


class LocalServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = not osdep.WINDOWS


def serve_local(port=None):
    """Apps on this computer plug in here. Each of the computer's networks has its own port
    (the first free one from 47850; service.json says which)."""
    first = port or (protocol.CHANNEL_PORT + (1 if paths.slot() else 0))  # (the first network keeps 47850)
    last = None
    for p in range(first, first + (1 if paths.slot() == "" or port else 40)):
        try:
            srv = LocalServer(("127.0.0.1", p), LocalHandler)
        except OSError as e:
            last = e
            continue
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv
    raise last


def local_port():
    """The channel port of this network's service on this computer."""
    if paths.slot() == "":
        return protocol.CHANNEL_PORT
    return int(store.load(os.path.join(paths.state(), "service.json"), {}).get("channel_port") or protocol.CHANNEL_PORT)


# ---------------------------------------------------------------------- sending from code

def open_local(cid, direction, port=None, timeout=10):
    """A socket plugged into a channel on this machine (for apps written in Python)."""
    sock = socket.create_connection(("127.0.0.1", port or local_port()), timeout=timeout)
    sock.sendall(json.dumps({"token": state.local_token(), "channel": cid, "dir": direction}).encode() + b"\n")
    line = b""
    while not line.endswith(b"\n"):
        c = sock.recv(1)
        if not c:
            break
        line += c
    try:
        answer = json.loads(line or b"{}")
    except ValueError:
        answer = {}
    if not answer.get("ok"):
        sock.close()
        error = peers.Refused if answer.get("refused") else peers.PeerError
        raise error(answer.get("error") or "Server Link isn't running on this computer.")
    sock.settimeout(None)
    return sock


def send_text(cid, text, port=None, record=True):
    text = (text or "").strip()[:20000]
    if not text:
        return
    sock = open_local(cid, "send", port)
    try:
        sock.sendall(json.dumps({"text": text}).encode() + b"\n")
    finally:
        sock.close()
    if record:
        state_add_message(cid, None, text, sent=True)


def send_files(cid, files, port=None, progress=None):
    """files: paths, or {"file": path, "path": where it goes under a mirrored folder, "mtime": …}."""
    sock = open_local(cid, "send", port)
    try:
        for item in files:
            meta = item if isinstance(item, dict) else {"file": item}
            path = meta["file"]
            with open(path, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                head = {"file": os.path.basename(path), "size": size}
                for k in ("path", "mtime"):
                    if meta.get(k) is not None:
                        head[k] = meta[k]
                sock.sendall(json.dumps(head).encode() + b"\n")
                left = size
                while left > 0:  # (exactly as many bytes as it said, even if the file changes meanwhile)
                    block = f.read(min(BLOCK, left)) or b"\0" * min(BLOCK, left)
                    sock.sendall(block)
                    left -= len(block)
            if progress:
                progress(path)
    finally:
        sock.close()


# ---------------------------------------------------------------------- the nodes this service runs

def messages_path():
    return os.path.join(paths.state(), "messages.json")


def messages():
    return store.load(messages_path(), [])


_msg_lock = threading.Lock()


def note_waiting(ids, why):
    """Why messages still wait (shown under them)."""
    ids = set(ids)
    with _msg_lock:
        msgs = messages()
        changed = False
        for m in msgs:
            if m.get("id") in ids and m.get("waiting") and m.get("why") != why:
                m["why"] = why
                changed = True
        if changed:
            store.save(messages_path(), msgs)


def state_add_message(cid, who, text, sent, file=None, waiting=False):
    """Keeps a message for the chats. Its id."""
    import secrets
    item = {"id": secrets.token_hex(6), "channel": cid, "from": who, "text": text, "sent": sent, "time": time.time()}
    if file:
        item["file"] = file
    if waiting:
        item["waiting"] = True
    with _msg_lock:
        msgs = messages()
        msgs.append(item)
        store.save(messages_path(), msgs[-5000:])
    return item["id"]


def mark_messages(outcome):
    """{message id: "sent" | "gone"} for messages that were waiting."""
    with _msg_lock:
        msgs = messages()
        for m in msgs:
            how = outcome.get(m.get("id"))
            if how:
                m.pop("waiting", None)
                m.pop("why", None)
                if how == "gone":
                    m["failed"] = True
        store.save(messages_path(), msgs)


class Lines:
    """Splits a byte stream per sender into lines."""

    def __init__(self):
        self.buf = {}

    def take(self, block, who):
        data = self.buf.get(who, b"") + block
        *lines, rest = data.split(b"\n")
        self.buf[who] = rest[-1 << 20:]
        return lines


class ChatNode:
    def __init__(self, cid, notify):
        self.cid, self.notify, self.lines = cid, notify, Lines()

    def feed(self, block, who):
        for line in self.lines.take(block, who):
            try:
                text = str(json.loads(line).get("text") or "").strip()
            except (ValueError, AttributeError):
                continue
            if text:
                state_add_message(self.cid, who, text[:20000], sent=False)
                self.notify(peers.name_of(who), text)

    def done(self, who):
        self.lines.buf.pop(who, None)


def folder_used(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class FolderNode:
    """Saves arriving files in a folder (a subfolder per sender), up to a limit."""

    def __init__(self, cid, path, limit_gb):
        self.cid, self.path = cid, os.path.expanduser(path or paths.received())
        try:
            self.limit = int(float(limit_gb) * 1024 ** 3) if limit_gb not in (None, "") else None
        except ValueError:
            self.limit = None
        self.cur = {}   # who -> [file, left, tmp path, final path] or None
        self.head = {}  # who -> partial header bytes

    def feed(self, block, who):
        while block:
            cur = self.cur.get(who)
            if not cur:
                data = self.head.get(who, b"") + block
                if b"\n" not in data:
                    self.head[who] = data[-65536:]
                    return
                line, block = data.split(b"\n", 1)
                self.head[who] = b""
                self.start(who, line)
                continue
            f, left, tmp, final = cur[:4]
            part, block = block[:left], block[left:]
            if f:
                try:
                    f.write(part)
                except OSError as e:  # (the disk is full, say: the rest of this file is skipped)
                    f.close()
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    cur[0] = None
                    cur[3] = None
                    state_add_message(self.cid, who, f"{os.path.basename(final)} wasn't saved: {_why(e)}", sent=False)
            left -= len(part)
            cur[1] = left
            if left == 0:
                self.finish(who)

    def start(self, who, line):
        try:
            head = json.loads(line)
            name = osdep.safe_name(os.path.basename(str(head.get("file") or "").replace("\\", "/")))
            size = int(head.get("size") or 0)
        except (ValueError, TypeError, AttributeError):
            self.cur[who] = [None, 0, None, None, {}]
            return
        folder = os.path.join(self.path, osdep.safe_name(peers.name_of(who), "machine"))
        f = tmp = final = None
        if self.limit is None or folder_used(self.path) + size <= self.limit:
            try:
                os.makedirs(folder, exist_ok=True)
                final = _free_name(os.path.join(folder, name))
                tmp = final + ".part"
                f = open(tmp, "wb")
            except OSError as e:
                f = tmp = final = None
                state_add_message(self.cid, who, f"{name} wasn't saved: {_why(e)}", sent=False)
        else:
            state_add_message(self.cid, who, f"{name} wasn't saved: this computer takes at most "
                                             f"{self.limit / 1024 ** 3:g} GB of received files.", sent=False)
        meta = {k: head[k] for k in ("path", "mtime") if head.get(k) is not None}
        self.cur[who] = [f, size, tmp, final, meta]
        if size == 0:
            self.finish(who)

    def finish(self, who):
        f, _, tmp, final, _ = self.cur.pop(who)
        if f:
            f.close()
            os.replace(tmp, final)

    def done(self, who):
        cur = self.cur.pop(who, None)
        if cur and cur[0]:
            cur[0].close()
            try:
                os.remove(cur[2])  # (cut off half way)
            except OSError:
                pass


def _why(e):
    import errno
    if getattr(e, "errno", None) == errno.ENOSPC:
        return "this computer's disk is full."
    if getattr(e, "errno", None) in (errno.EACCES, errno.EPERM, errno.EROFS):
        return "Server Link may not write in that folder."
    return "it couldn't be written here."


def _free_name(path):
    base, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(path) or os.path.exists(path + ".part"):
        n += 1
        path = f"{base} ({n}){ext}"
    return path


class VmInput:
    """Mouse and keyboard that arrive, given to this VM (through its VNC screen)."""

    def __init__(self, port):
        self.port, self.screen, self.lines = port, None, Lines()

    def feed(self, block, who):
        from ..vm.rfb import RFBError, Screen
        for line in self.lines.take(block, who):
            try:
                ev = json.loads(line)
                if self.screen is None:
                    self.screen = Screen("127.0.0.1", self.port)
                if ev.get("t") == "move":
                    x, y = float(ev.get("x", 0)), float(ev.get("y", 0))
                    self.screen.pointer(x * (self.screen.w - 1), y * (self.screen.h - 1), int(ev.get("b", 0)))
                elif ev.get("t") == "key":
                    self.screen.key(int(ev["k"]), bool(ev.get("d")))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            except (OSError, RFBError):
                if self.screen:
                    self.screen.close()
                self.screen = None

    def done(self, who):
        self.lines.buf.pop(who, None)


class InputHere:
    """Mouse and keyboard that arrive, given to this computer (`server-link --input-here`)."""

    def __init__(self):
        self.lines, self.proc = Lines(), None

    def feed(self, block, who):
        import subprocess
        from .. import osdep
        for line in self.lines.take(block, who):
            if self.proc is None or self.proc.poll() is not None:
                self.proc = subprocess.Popen(osdep.command("--input-here"),
                                             stdin=subprocess.PIPE, start_new_session=True)
            try:
                self.proc.stdin.write(line.strip() + b"\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                self.proc = None

    def done(self, who):
        self.lines.buf.pop(who, None)

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class Builtins:
    """Keeps the chat and folder nodes of this machine's setup listening."""

    def __init__(self, notify):
        self.notify = notify
        self.running = {}  # (cid, node id, signature) -> receiver

    def sync(self):
        want = {}
        st = state.setup_state()
        setup = setups.clean(st["setup"])
        mine = state.my_channels() if state.network() else {}
        for a, b, _, _ in setup["links"]:
            src, dst = setup["nodes"][a], setup["nodes"][b]
            if src["type"] != setups.CHANNEL_IN:
                continue
            cid = src["props"].get("channel")
            if cid not in mine or not mine[cid]["receive"]:
                continue
            if dst["type"] == "chat":
                want[(cid, b, "chat")] = lambda c=cid: ChatNode(c, self.notify)
            elif dst["type"] == "vm-input" and os.environ.get("SERVER_LINK_VM_VNC"):
                want[(cid, b, "vm-input")] = lambda: VmInput(int(os.environ["SERVER_LINK_VM_VNC"]))
            elif dst["type"] == "input-here" and not os.environ.get("SERVER_LINK_VM"):
                want[(cid, b, "input-here")] = InputHere
            elif dst["type"] == "folder":
                sig = (dst["props"].get("path", ""), dst["props"].get("limit_gb", ""))
                want[(cid, b, sig)] = lambda c=cid, s=sig: FolderNode(c, *s)
        for key in list(self.running):
            if key not in want:
                gone = self.running.pop(key)
                HUB.remove(key[0], gone)
                if hasattr(gone, "close"):
                    gone.close()
        for key, make in want.items():
            if key not in self.running:
                self.running[key] = make()
                HUB.add(key[0], self.running[key])
