# SPDX-License-Identifier: GPL-3.0-or-later
"""Connected AI: one click makes a computer the network's AI, and the others use it by themselves.

On the AI computer: the service keeps its AI runner going (MCOS AI's own Ollama,
started with `mcos-local-ai --start-runner`, or an Ollama that's already there) and lets the
network's machines talk to it over Server Link's encrypted connections (POST /ai, only the
runner calls the assistant needs).

On every other computer: the service answers on 127.0.0.1:11436 like an Ollama would and passes
each call on to the network's AI, and it writes ~/.config/server-link/local-ai.json, which the
MCOS AI reads: it then runs its models on that computer, with no pairing (a private chat
still never leaves the computer it's typed on: the assistant keeps those on its own).

A network can have several AI computers. Each has an address of its own here too, listed in
~/.config/server-link/ai-computers.json, so that MCOS AI can spread a team of AIs over them."""

import json
import os
import re
import select
import shutil
import socket
import subprocess
import threading
import time
import urllib.request

from .. import osdep, paths, store
from . import peers, state

PROXY_PORT = 11436
RUNNERS = tuple(filter(None, [os.environ.get("SERVER_LINK_AI_RUNNER")])) or (
    "127.0.0.1:11435", "127.0.0.1:11434")   # MCOS AI's own, then a plain Ollama
# what the other machines may ask the runner for (the same as the assistant's own home PC mode)
ALLOWED = [("GET", r"/api/(version|tags|ps)"), ("POST", r"/api/(chat|generate|embed|pull|show)"),
           ("DELETE", r"/api/delete"), ("HEAD", r"/api/blobs/sha256:[0-9a-f]{64}"),
           ("POST", r"/api/blobs/sha256:[0-9a-f]{64}")]
FRESH = 120  # seconds an AI computer's "I'm on" counts
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def allowed(method, path):
    path = path.split("?", 1)[0]
    return any(m == method and re.fullmatch(p, path) for m, p in ALLOWED)


# ---------------------------------------------------------------------- this computer's switch

def here_on(net=None):
    """Whether this machine is a connected AI: its person's switch, or (on a server) the admin's."""
    if state.settings().get("ai"):
        return True
    net = net or state.network()
    me = ((net or {}).get("plan", {}).get("members", {}) or {}).get(state.identity()["device"], {})
    return state.kind() == "server" and bool((me.get("roles") or {}).get("ai"))


def set_here(on):
    state.save_settings({"ai": bool(on)})
    if on:
        threading.Thread(target=keep_runner, daemon=True).start()


def set_for(device, on):
    """An admin makes a server (it has nobody at its screen) the network's AI, or not."""
    from . import admin

    def fn(plan):
        m = plan["members"][device]
        m["roles"] = dict(m.get("roles") or {}, ai=bool(on))
    admin._change(fn)


# ---------------------------------------------------------------------- the runner

def _up(host):
    try:
        with _direct.open(f"http://{host}/api/version", timeout=2):
            return True
    except OSError:
        return False


def runner():
    """The address of the AI runner on this computer that answers, or None."""
    for host in RUNNERS:
        if _up(host):
            return host
    return None


def assistant():
    """MCOS AI's program, if it's installed here."""
    return shutil.which("mcos-local-ai") or (
        "/usr/bin/mcos-local-ai" if os.access("/usr/bin/mcos-local-ai", os.X_OK) else None)


_starting = threading.Lock()
_problem = {"text": ""}


def problem():
    """Why this computer's AI doesn't run, in a sentence, or ""."""
    return _problem["text"]


_ready = {"v": False}


def keep_runner():
    """While this computer is a connected AI: its runner is started if it isn't running."""
    if not _starting.acquire(blocking=False):
        return
    try:
        specs()
        _ready["v"] = bool(runner())
        if not _ready["v"]:
            _start_runner()
            _ready["v"] = bool(runner())
    finally:
        _starting.release()


def _start_runner():
    try:
        exe = assistant()
        if exe:
            # (the first time, this downloads the runner: that can take a while)
            r = subprocess.run([exe, "--start-runner"], capture_output=True, text=True, timeout=3600)
            _problem["text"] = "" if r.returncode == 0 else (
                "The AI didn't start: " + (r.stderr.strip().splitlines() or ["no reason given"])[-1])
            return
        ollama = shutil.which("ollama")
        if ollama:
            env = dict(os.environ, OLLAMA_HOST=RUNNERS[1])
            subprocess.Popen([ollama, "serve"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **_detached())
            for _ in range(30):
                if _up(RUNNERS[1]):
                    _problem["text"] = ""
                    return
                time.sleep(1)
            _problem["text"] = "The AI runner (Ollama) didn't start on this computer."
            return
        _problem["text"] = ("This computer has no AI yet. Install MCOS AI (it's in the MCOS Store), "
                            "and it starts by itself.")
    except (OSError, subprocess.SubprocessError) as e:
        _problem["text"] = f"The AI didn't start: {e}"


_specs = {}


def specs():
    """This computer's hardware, so the others pick models that fit it."""
    if "v" not in _specs:
        v = None
        exe = assistant()
        if exe:
            try:
                v = json.loads(subprocess.run([exe, "--specs"], capture_output=True, text=True, timeout=60).stdout)
            except (OSError, ValueError, subprocess.SubprocessError):
                v = None
        _specs["v"] = v if isinstance(v, dict) else _basic_specs()
    return _specs["v"]


def _basic_specs():
    out = {"cpu_threads": os.cpu_count() or 1, "gpus": []}
    if osdep.MAC:
        total, free = osdep.mac_memory()
        out.update(ram_total=total, ram_available=free)
    try:
        with open("/proc/meminfo") as f:
            mem = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":", 1) for line in f)}
        out.update(ram_total=mem.get("MemTotal", 0), ram_available=mem.get("MemAvailable", 0))
    except (OSError, ValueError):
        pass
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10)
        for line in r.stdout.splitlines():
            name, mib = [x.strip() for x in line.rsplit(",", 1)]
            out["gpus"].append({"name": name, "vram": int(mib) << 20, "vendor": "nvidia", "dedicated": True})
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return out


def describe():
    """What this machine tells the others (in /net/state)."""
    if not here_on():
        return {"on": False}
    return {"on": True, "ready": _ready["v"], "specs": _specs.get("v") or {}, "problem": problem()}


# ---------------------------------------------------------------------- the network's AIs

def _seen_path():
    return os.path.join(paths.state(), "ai-peers.json")


def seen(device, info):
    data = store.load(_seen_path(), {})
    on = isinstance(info, dict) and bool(info.get("on"))
    if not on and device not in data:
        return
    old = data.get(device, {})
    new = {"on": on, "ready": on and bool(info.get("ready")),
           "specs": info.get("specs") if on and isinstance(info.get("specs"), dict) else None}
    if any(old.get(k) != v for k, v in new.items()) or time.time() - old.get("t", 0) > 30:
        data[device] = dict(new, t=time.time())
        store.save(_seen_path(), data)


def network_ais():
    """{device: info} of the other machines that are connected AIs and were heard from lately."""
    net = state.network()
    members = (net or {}).get("plan", {}).get("members", {})
    now = time.time()
    return {d: v for d, v in store.load(_seen_path(), {}).items()
            if v.get("on") and d in members and now - v.get("t", 0) < FRESH}


def _vram(info):
    return max([int(g.get("vram") or 0) for g in (info.get("specs") or {}).get("gpus") or []] or [0])


def best():
    """The device of the network's AI this computer uses (the one with the most graphics memory), or None."""
    ais = network_ais()
    if not ais:
        return None
    return max(ais, key=lambda d: (bool(ais[d].get("ready")), _vram(ais[d]), d))


def name_of(device):
    net = state.network()
    return ((net or {}).get("plan", {}).get("members", {}).get(device) or {}).get("name") or "the network's AI"


# ---------------------------------------------------------------------- the AI computer's side

def serve(handler, who):
    """POST /ai on the AI computer: after the switch to a raw stream, WHO sends one runner call;
    it's checked and passed to the runner, and the answer goes back as it's written."""
    if not here_on():
        return handler.error(409, "That computer isn't a connected AI (anymore).")
    host = runner()
    if not host:
        threading.Thread(target=keep_runner, daemon=True).start()
        return handler.error(503, problem() or "The AI on that computer is starting. Try again in a minute.")
    handler.send_response(101)
    handler.send_header("Upgrade", "server-link-ai")
    handler.send_header("Connection", "Upgrade")
    handler.end_headers()
    handler.wfile.flush()
    handler.close_connection = True
    rfile, sock = handler.rfile, handler.connection
    sock.settimeout(60)
    try:
        head = _read_head(rfile)
    except OSError:
        return  # (a connection kept ready that wasn't needed)
    if head is None:
        return
    first = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
    if len(first) != 3 or not allowed(first[0], first[1]):
        sock.sendall(_forbidden())
        return
    h, p = host.rsplit(":", 1)
    try:
        out = socket.create_connection((h, int(p)), timeout=10)
    except OSError:
        return
    _no_waiting(out)
    sock.settimeout(None)
    out.settimeout(None)
    out.sendall(_close_head(head))
    _pipe(rfile, sock, out)


def _forbidden():
    body = b'{"error":"That isn\'t shared."}'
    return (b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\nConnection: close\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)


def _read_head(f, limit=65536):
    """A request's line and headers (up to the empty line), or None."""
    data = b""
    while not data.endswith(b"\r\n\r\n"):
        line = f.readline(limit)
        if not line:
            return None
        data += line
        if len(data) > limit:
            return None
    return data


def _close_head(head):
    """The same head, saying the connection ends after this one call, and for this computer: Ollama
    answers a name it doesn't know with an empty 403 (the first MCOS AI for phones sent one)."""
    lines = [ln for ln in head.split(b"\r\n")[:-2]
             if not ln.lower().startswith((b"connection:", b"keep-alive:", b"host:"))]
    return b"\r\n".join(lines + [b"Host: localhost", b"Connection: close", b"", b""])


def _no_waiting(sock):
    """Small pieces (a word of an answer) go out at once, not up to 40 ms later with the next ones."""
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


def _pipe(rfile, a, b, together=False):
    """Copies what comes from A (read through RFILE, which may hold some already) to B and back,
    until both are done, or with TOGETHER until A is."""
    def there():
        try:
            while True:
                block = rfile.read1(65536) if hasattr(rfile, "read1") else rfile.read(65536)
                if not block:
                    break
                b.sendall(block)
        except OSError:
            pass
        if together or not hasattr(b, "unwrap"):  # (an encrypted one would forget its keys: it's closed at the end anyway)
            try:
                b.shutdown(socket.SHUT_RDWR if together else socket.SHUT_WR)
            except OSError:
                pass
    t = threading.Thread(target=there, daemon=True)
    t.start()
    try:
        while True:
            block = b.recv(65536)
            if not block:
                break
            a.sendall(block)
    except OSError:
        pass
    for s in (a, b):  # (shut down first: a file made from the socket would keep it open)
        for end in (lambda: s.shutdown(socket.SHUT_RDWR), s.close):
            try:
                end()
            except OSError:
                pass


# ---------------------------------------------------------------------- the other computers' side

class Ready:
    """One connection to the AI computer kept open for the next call: making a new one takes four
    trips there and back, which over Wi-Fi can be felt before each answer. After a call the next
    one is made, and it's thrown away when it isn't used soon."""
    KEEP = 40  # seconds; the AI computer hangs up after 60

    def __init__(self):
        self.lock, self.device, self.sock, self.since = threading.Lock(), None, None, 0

    def take(self, device):
        """A connection to DEVICE's runner: the one kept, if it's still good, else a new one."""
        with self.lock:
            sock, self.sock = self.sock, None
            good = sock and self.device == device and time.monotonic() - self.since < self.KEEP
        if sock:
            # (nothing may have come through it yet: if there's something to read, it was closed)
            if good and not select.select([sock], [], [], 0)[0]:
                return sock
            sock.close()
        return open_ai(device)

    def refill(self, device):
        with self.lock:
            if self.sock and self.device == device and time.monotonic() - self.since < self.KEEP / 2:
                return
        try:
            new = open_ai(device)
        except (peers.PeerError, OSError):
            return
        with self.lock:
            old, self.sock, self.device, self.since = self.sock, new, device, time.monotonic()
        if old:
            old.close()
        t = threading.Timer(self.KEEP, self._drop, (new,))
        t.daemon = True
        t.start()

    def _drop(self, sock):
        with self.lock:
            if self.sock is not sock:
                return
            self.sock = None
        sock.close()


class Proxy:
    """127.0.0.1:11436 on this computer, answering like an Ollama: every call goes to the network's AI,
    or to one particular computer's (then on any free port)."""

    def __init__(self, device=None):
        self.device, self.sock, self.port = device, None, None
        self.ready = Ready()

    def start(self):
        if self.sock:
            return
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if not osdep.WINDOWS:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        first = [] if self.device else [int(os.environ.get("SERVER_LINK_AI_PORT") or PROXY_PORT)]
        for port in (*first, 0):
            try:
                s.bind(("127.0.0.1", port))
                break
            except OSError:
                continue
        s.listen(128)
        self.sock, self.port = s, s.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def _accept(self):
        while self.sock:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        f = c.makefile("rb")
        try:
            _no_waiting(c)
            c.settimeout(60)
            head = _read_head(f)
            if head is None:
                return
            device = self.device if self.device in network_ais() else None if self.device else best()
            if not device:
                return _answer(c, 503, f"{name_of(self.device)}'s AI isn't on right now." if self.device else
                               "No computer in the network is a connected AI right now.")
            try:
                remote = self.ready.take(device)
            except peers.PeerError as e:
                return _answer(c, 502, str(e))
            threading.Thread(target=self.ready.refill, args=(device,), daemon=True).start()
            c.settimeout(None)
            remote.sendall(_close_head(head))
            _pipe(f, c, remote)
        except OSError:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass


def _answer(c, status, text):
    body = json.dumps({"error": text}).encode()
    c.sendall(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nConnection: close\r\n"
              f"Content-Length: {len(body)}\r\n\r\n".encode() + body)


def open_ai(device, timeout=10):
    """A raw encrypted stream to DEVICE's AI runner (one call goes through it)."""
    import http.client
    ctx = peers._context()
    last = None
    extra = "".join(f"{k}: {v}\r\n" for k, v in peers._with_port({}).items())
    for host, port in peers.targets(device):
        conn = peers.Connection(host, port, ctx, expect=device, timeout=timeout)
        try:
            conn.connect()
            sock = conn.sock
            _no_waiting(sock)
            sock.sendall(f"POST /ai HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-ai\r\n"
                         f"Connection: Upgrade\r\n{extra}Content-Length: 0\r\n\r\n".encode())
            r = http.client.HTTPResponse(sock)
            r.begin()
            if r.status != 101:
                raw = r.read()
                conn.close()
                raise peers.PeerError(peers._error_text(raw, f"{peers.name_of(device)}'s AI said no ({r.status})."))
            peers._good[device] = (host, port)
            sock.settimeout(None)
            conn.sock = None
            return sock
        except peers.PeerError:
            raise
        except (OSError, http.client.HTTPException) as e:
            last = e
            conn.close()
    raise peers.PeerError(f"{peers.name_of(device)} can't be reached right now. Check that it's switched on.") from last


# ---------------------------------------------------------------------- telling MCOS AI

def link_path():
    return os.path.join(paths.config(), "local-ai.json")


def keep_link(proxy):
    """Writes (or removes) the file MCOS AI reads to use the network's AI."""
    path = link_path()
    old = store.load(path, None)
    ours = isinstance(old, dict) and old.get("by") == "server-link"
    device = None if here_on() else best()
    if device and proxy.port and network_ais()[device].get("ready"):
        info = network_ais()[device]
        new = {"by": "server-link", "server": device, "name": name_of(device),
               "host": f"127.0.0.1:{proxy.port}", "specs": info.get("specs") or {}}
        if old != new and (ours or old is None):
            store.save(path, new)
    elif ours and old.get("host") == f"127.0.0.1:{proxy.port}":
        try:
            os.remove(path)
        except OSError:
            pass


class Computers:
    """Every AI computer of the network on an address of its own, for a team of AIs. This is also there on
    a computer that is an AI itself. MCOS AI reads the list from ai-computers.json."""

    def __init__(self):
        self.proxies = {}

    @staticmethod
    def path():
        return os.path.join(paths.config(), "ai-computers.json")

    def keep(self):
        ais = {d: v for d, v in network_ais().items() if v.get("ready")}
        for d in [d for d in self.proxies if d not in ais]:
            self.proxies.pop(d).stop()
        rows = []
        for d, info in sorted(ais.items()):
            p = self.proxies.get(d)
            if p is None:
                p = Proxy(d)
                try:
                    p.start()
                except OSError:
                    continue
                self.proxies[d] = p
            rows.append({"server": d, "name": name_of(d), "host": f"127.0.0.1:{p.port}",
                         "specs": info.get("specs") or {}})
        new = {"by": "server-link", "computers": rows}
        if store.load(self.path(), {"by": "server-link", "computers": []}) != new:
            store.save(self.path(), new)


def _detached():
    """Popen options so the runner keeps going on its own."""
    if osdep.WINDOWS:
        return {"creationflags": getattr(subprocess, "DETACHED_PROCESS", 0x8) | 0x08000000}
    return {"start_new_session": True}
