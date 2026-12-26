# SPDX-License-Identifier: GPL-3.0-or-later
"""The inside nodes the background service runs itself: text, files and on/off.

AI, speech to text, text to speech, notification, clipboard, text log, text filter,
keyword trigger, watch folder, run command, snapshot, motion and voice detectors, plus the
text/files ends of channels, folders and live subtitles. Items going along the wires:
    {"text": str, "from": device or None}     {"file": path, "from": device or None}
Sound and video come from ffmpeg (media.compile makes a "tap" for them); text to speech
gives its sound to ffmpeg the same way."""

import array
import base64
import json
import math
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.request

from .. import osdep, paths, store
from ..media import catalog
from . import channels, peers, speech, state
from . import setup as setups

TEXTISH = ("text", "files")


def _say(problems):
    try:
        store.save(os.path.join(paths.state(), "flow-status.json"), problems)
    except OSError:
        pass


# ---------------------------------------------------------------------- Local AI

def ai_hosts():
    env = os.environ.get("MCOS_OLLAMA_HOST")
    return [env] if env else ["127.0.0.1:11435", "127.0.0.1:11434"]


def _ollama(host, path, data=None, timeout=10):
    req = urllib.request.Request(f"http://{host}{path}", data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def ai_host(start=False):
    for h in ai_hosts():
        try:
            _ollama(h, "/api/tags", timeout=2)
            return h
        except (OSError, ValueError):
            continue
    if start and os.path.isdir("/usr/lib/mcos-local-ai"):
        # Local AI's own runner (it installs and starts it like the app does)
        subprocess.run(["python3", "-c", "import sys; sys.path.insert(0, '/usr/lib/mcos-local-ai'); "
                        "from mcos_local_ai import ollama; ollama.start()"],
                       capture_output=True, timeout=900)
        return ai_host(False)
    return None


def ai_models():
    h = ai_host()
    if not h:
        return []
    return sorted(m["name"] for m in _ollama(h, "/api/tags", timeout=3).get("models", []))


def local_ai_model():
    """The model of Local AI's open profile (never a private one)."""
    data = store.load(os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                                   "mcos-local-ai", "settings.json"), {})
    ps = [p for p in data.get("profiles") or [] if p.get("use") != "support"]
    act = next((p for p in ps if p.get("id") == data.get("active")), ps[0] if ps else None)
    return (act or {}).get("ollama_name") or data.get("ollama_name")


# ---------------------------------------------------------------------- nodes

class Node:
    """One inside node. Items arrive with put(); work happens on its own thread."""

    def __init__(self, flow, nid, props):
        self.flow, self.nid, self.props = flow, nid, dict(props)
        self.q = queue.Queue(maxsize=500)
        self.stopped = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def put(self, port, item):
        try:
            self.q.put_nowait((port, item))
        except queue.Full:
            self.problem("Too much is arriving; some was dropped.")

    def _run(self):
        while not self.stopped:
            got = self.q.get()
            if got is None or self.stopped:
                return
            try:
                self.handle(*got)
                self.problem(None)
            except Exception as e:  # noqa: BLE001 - shown on the node
                self.problem(str(e) or type(e).__name__)

    def handle(self, port, item):
        pass

    def emit(self, port, item):
        self.flow.route(self.nid, port, item)

    def problem(self, text):
        self.flow.set_problem(self.nid, text)

    def stop(self):
        self.stopped = True
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass

    def tap(self, sock, alive):
        sock.close()

    def source(self, sock, alive):
        sock.close()

    def set_onoff(self, on):
        if bool(catalog.FLOW_ONOFF.get(self.nid)) != bool(on):
            catalog.FLOW_ONOFF[self.nid] = bool(on)


def text_of(item):
    if "text" in item:
        return str(item["text"])
    return ""


def words(s):
    return [w.strip().lower() for w in str(s or "").split(",") if w.strip()]


def ask_ai(props, history, msg):
    """The answer of Local AI's runner to msg ({"role": "user", "content", maybe "images"})."""
    host = ai_host(start=True)
    if not host:
        raise RuntimeError("No AI here yet: install Local AI (MCOS Store) and pick a model in it once.")
    model = props.get("model") or local_ai_model()
    if not model:
        models = ai_models()
        if not models:
            raise RuntimeError("Local AI has no model yet: open Local AI and pick one.")
        model = models[0]
    msgs = [{"role": "system", "content": props["instructions"]}] if props.get("instructions") else []
    msgs += list(history) + [msg]
    return _ollama(host, "/api/chat", {"model": model, "messages": msgs, "stream": False},
                   timeout=900).get("message", {}).get("content", "").strip()


class AiNode(Node):
    def __init__(self, *a):
        super().__init__(*a)
        self.history, self.files = [], []

    def handle(self, port, item):
        if port == 1:
            if item.get("file"):
                self.files.append(item["file"])
                self.files = self.files[-10:]
            return
        question = text_of(item).strip()
        if not question:
            return
        images, extra = [], []
        for path in self.files:
            ext = os.path.splitext(path)[1].lower()
            try:
                if ext in (".png", ".jpg", ".jpeg", ".webp"):
                    with open(path, "rb") as f:
                        images.append(base64.b64encode(f.read(20 * 1024 * 1024)).decode())
                else:
                    with open(path, "rb") as f:
                        data = f.read(200_000)
                    if b"\0" not in data[:4096]:
                        extra.append(f"File {os.path.basename(path)}:\n{data.decode(errors='replace')}")
            except OSError:
                continue
        self.files = []
        msg = {"role": "user", "content": "\n\n".join(extra + [question])}
        if images:
            msg["images"] = images
        memory = catalog.on(self.props, "memory", True)
        answer = ask_ai(self.props, self.history if memory else [], msg)
        if memory:
            self.history = (self.history + [{"role": "user", "content": msg["content"]},
                                            {"role": "assistant", "content": answer}])[-20:]
        if answer:
            self.emit(0, {"text": answer, "from": None})


def pcm_level(block):
    a = array.array("h", block[:len(block) - len(block) % 2])
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a) / len(a))


SENSE = {"low": (4.0, 600), "medium": (2.5, 300), "high": (1.6, 150)}


class Loudness:
    """Speech or not, from a noise floor that follows the room."""

    def __init__(self, sense):
        self.mult, self.least = SENSE.get(sense, SENSE["medium"])
        self.floor = None

    def loud(self, level):
        if self.floor is None:
            self.floor = level
        speaking = level > max(self.least, self.floor * self.mult)
        if not speaking:
            self.floor = self.floor * 0.98 + level * 0.02
        return speaking


class SttNode(Node):
    FRAME = speech.STT_RATE * 2 * 30 // 1000  # 30 ms

    def tap(self, sock, alive):
        heard = Loudness("medium")
        listen = speech.Transcriber(self.props.get("language") or "auto")
        buf, said, quiet = b"", bytearray(), 0
        try:
            while alive() and not self.stopped:
                block = sock.recv(65536)
                if not block:
                    break
                buf += block
                while len(buf) >= self.FRAME:
                    frame, buf = buf[:self.FRAME], buf[self.FRAME:]
                    if heard.loud(pcm_level(frame)):
                        said += frame
                        quiet = 0
                    elif said:
                        said += frame
                        quiet += 1
                    if said and (quiet > 27 or len(said) > speech.STT_RATE * 2 * 20):
                        pcm, said, quiet = bytes(said), bytearray(), 0
                        if len(pcm) > speech.STT_RATE * 2 // 3:
                            threading.Thread(target=self.write, args=(listen, pcm), daemon=True).start()
        except OSError:
            pass
        finally:
            sock.close()

    def write(self, listen, pcm):
        try:
            if speech.Transcriber.status:
                self.problem(speech.Transcriber.status)
            text = listen(pcm).strip()
            self.problem(None)
            if text:
                self.emit(0, {"text": text, "from": None})
        except Exception as e:  # noqa: BLE001
            self.problem(str(e))


class VoiceNode(Node):
    def tap(self, sock, alive):
        heard = Loudness(self.props.get("sense") or "medium")
        hold = catalog.num(self.props, "hold", 2, 0.5, 600)
        frame = speech.STT_RATE * 2 * 30 // 1000
        buf, last = b"", 0
        try:
            while alive() and not self.stopped:
                block = sock.recv(65536)
                if not block:
                    break
                buf += block
                while len(buf) >= frame:
                    f, buf = buf[:frame], buf[frame:]
                    if heard.loud(pcm_level(f)):
                        last = time.time()
                    self.set_onoff(time.time() - last < hold)
        except OSError:
            pass
        finally:
            sock.close()


class MotionNode(Node):
    W, H = 64, 36
    SHARE = {"low": 0.08, "medium": 0.03, "high": 0.01}

    def tap(self, sock, alive):
        size = self.W * self.H
        share = self.SHARE.get(self.props.get("sense"), 0.03)
        hold = catalog.num(self.props, "hold", 10, 1, 3600)
        buf, prev, last, seen = b"", None, 0, 0
        try:
            while alive() and not self.stopped:
                block = sock.recv(65536)
                if not block:
                    break
                buf += block
                while len(buf) >= size:
                    frame, buf = buf[:size], buf[size:]
                    seen += 1
                    if prev is not None and seen > 10:  # (the camera settles first)
                        moved = sum(1 for a, b in zip(frame, prev) if abs(a - b) > 25)
                        if moved > size * share:
                            last = time.time()
                    prev = frame
                    self.set_onoff(time.time() - last < hold)
        except OSError:
            pass
        finally:
            sock.close()


class SnapshotNode(Node):
    def tap(self, sock, alive):
        own = os.path.join(paths.state(), "snapshots", self.nid)
        keep = os.path.expanduser(self.props.get("folder") or "")
        buf = b""
        try:
            while alive() and not self.stopped:
                block = sock.recv(1 << 20)
                if not block:
                    break
                buf += block
                while True:
                    start = buf.find(b"\xff\xd8")
                    end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                    if end < 0:
                        buf = buf[start:] if start > 0 else buf
                        break
                    jpg, buf = buf[start:end + 2], buf[end + 2:]
                    self.save(jpg, own, keep)
        except OSError:
            pass
        finally:
            sock.close()

    def save(self, jpg, own, keep):
        name = time.strftime("%Y-%m-%d %H.%M.%S") + ".jpg"
        folder = keep if keep else own
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "wb") as f:
            f.write(jpg)
        if not keep:
            old = sorted(os.listdir(own))
            for n in old[:-100]:  # (only the last 100 stay in Server Link's own folder)
                try:
                    os.remove(os.path.join(own, n))
                except OSError:
                    pass
        self.emit(0, {"file": path, "from": None})


class TtsNode(Node):
    CHUNK = speech.TTS_RATE * 2 // 20  # 50 ms

    def __init__(self, *a):
        super().__init__(*a)
        self.pending = bytearray()
        self.plock = threading.Lock()

    def handle(self, port, item):
        text = text_of(item).strip()
        if text:
            pcm = speech.synthesize(text, self.props.get("voice") or "", catalog.num(self.props, "speed", 170, 80, 400))
            with self.plock:
                self.pending += pcm[:speech.TTS_RATE * 2 * 300]

    def source(self, sock, alive):
        silence = bytes(self.CHUNK)
        start, sent = time.time(), 0
        try:
            while alive() and not self.stopped:
                with self.plock:
                    chunk = bytes(self.pending[:self.CHUNK])
                    del self.pending[:self.CHUNK]
                sock.sendall(chunk + silence[len(chunk):])
                sent += 1
                ahead = start + sent * 0.05 - time.time()
                if ahead > 0.1:
                    time.sleep(ahead - 0.1)
        except OSError:
            pass
        finally:
            sock.close()


class NotifyNode(Node):
    def handle(self, port, item):
        text = text_of(item).strip() or (os.path.basename(item.get("file", "")) if item.get("file") else "")
        if not text:
            return
        if not osdep.can_notify():
            raise RuntimeError("Notifications need notify-send (libnotify).")
        who = peers.name_of(item["from"]) if item.get("from") else None
        title = self.props.get("#title") or "Server Link"
        osdep.notify(f"{title} ({who})" if who else title, text[:1000], wait=True)


class ClipboardNode(Node):
    def __init__(self, *a):
        super().__init__(*a)
        self.last = None

    def start(self):
        super().start()
        if self.flow.has_out(self.nid, 0):
            threading.Thread(target=self.watch, daemon=True).start()

    def handle(self, port, item):
        text = text_of(item)
        if not text:
            return
        self.last = text
        try:
            osdep.clipboard_set(text)
        except (OSError, subprocess.SubprocessError) as e:
            raise RuntimeError(f"Couldn't put it on the clipboard: {e}") from None

    def watch(self):
        if not osdep.clipboard_tools():
            self.problem("The clipboard needs wl-clipboard (Wayland) or xclip (X11).")
            return
        first = True
        while not self.stopped:
            try:
                text = osdep.clipboard_get()
            except (OSError, subprocess.SubprocessError, RuntimeError):
                text = None
            if text and text != self.last:
                self.last = text
                if not first:
                    self.emit(0, {"text": text[:20000], "from": None})
            first = False
            time.sleep(1)


class TextLogNode(Node):
    def handle(self, port, item):
        text = text_of(item)
        if not text:
            return
        folder = os.path.expanduser(self.props.get("folder") or os.path.join("~", "Server Link"))
        os.makedirs(folder, exist_ok=True)
        name = os.path.basename(self.props.get("#name") or "Server Link log.txt") or "Server Link log.txt"
        who = peers.name_of(item["from"]) if item.get("from") else "here"
        with open(os.path.join(folder, name), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {who}: {text}\n")


class TextFilterNode(Node):
    def handle(self, port, item):
        text = text_of(item)
        if not text:
            return
        low = text.lower()
        want, skip = words(self.props.get("contains")), words(self.props.get("skip"))
        if want and not any(w in low for w in want):
            return
        if any(w in low for w in skip):
            return
        who = peers.name_of(item["from"]) if item.get("from") else "this computer"
        out = (self.props.get("template") or "{text}").replace("{text}", text).replace("{from}", who)
        self.emit(0, {"text": out, "from": item.get("from")})


class KeywordNode(Node):
    def __init__(self, *a):
        super().__init__(*a)
        self.timer = None

    def handle(self, port, item):
        low = text_of(item).lower()
        on_w, off_w = words(self.props.get("on_words")), words(self.props.get("off_words"))
        if any(w in low.split() or w == low.strip() for w in off_w):
            self.set_onoff(False)
        elif any(w in low.split() or w == low.strip() for w in on_w):
            self.set_onoff(True)
            secs = catalog.num(self.props, "seconds", 0, 0, 86400)
            if secs:
                if self.timer:
                    self.timer.cancel()
                self.timer = threading.Timer(secs, lambda: self.set_onoff(False))
                self.timer.daemon = True
                self.timer.start()

    def stop(self):
        if self.timer:
            self.timer.cancel()
        super().stop()


class WatchFolderNode(Node):
    def start(self):
        super().start()
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        folder = os.path.expanduser(self.props.get("folder") or "")
        if not folder:
            self.problem("Pick the folder it watches.")
            return
        seen, sizes = None, {}
        while not self.stopped:
            try:
                now = {n: os.path.getsize(os.path.join(folder, n)) for n in os.listdir(folder)
                       if os.path.isfile(os.path.join(folder, n)) and not n.endswith((".part", ".crdownload", "~"))}
                self.problem(None)
            except OSError:
                self.problem("That folder isn't there.")
                time.sleep(5)
                continue
            if seen is None:
                seen = set(now)
            for n, size in now.items():
                if n in seen:
                    continue
                if sizes.get(n) == size:  # (stopped growing: done)
                    seen.add(n)
                    self.emit(0, {"file": os.path.join(folder, n), "from": None})
                sizes[n] = size
            seen &= set(now) | seen
            time.sleep(2)


MANIFEST = ".server-link-mirror.json"


class MirrorNode(Node):
    """RAID 1 over the network: keeps a folder the same on every machine whose Mirror box is
    wired to it (through a two-way files channel). New and changed files go to the others at
    once; every minute each side also says what it has, and the other sends what's missing or
    newer there, so a machine that was off catches up. The newest copy of a file wins.
    Deleting a file deletes it on the others too, but there it goes to the folder's
    ".server-link-deleted" folder for 30 days, so a mistake can be undone.
    With a space limit, files that would take it over the limit aren't taken here (the box
    says it's full), and the others hear how much room is left so they don't keep sending."""

    def start(self):
        super().start()
        self.index = os.path.join(paths.state(), f"mirror-{self.nid}", "known.json")
        # relpath -> (size, mtime) already sent or taken (kept, so a restart doesn't send it all again)
        self.known = {r: tuple(i) for r, i in (store.load(self.index, {}) or {}).items()}
        self.saved_known = dict(self.known)
        self.gone_path = os.path.join(paths.state(), f"mirror-{self.nid}", "deleted.json")
        self.gone = store.load(self.gone_path, {}) or {}  # relpath -> [mtime of the copy deleted, when]
        self.last_manifest = 0
        self.last_trash = 0
        self.refused = 0  # (when a file last didn't fit)
        self.used = None  # (bytes in the folder, deleted folder included; None until counted)
        threading.Thread(target=self.watch, daemon=True).start()

    def limit(self):
        """The most bytes the folder may hold here, or 0 for no limit."""
        own = int(catalog.num(self.props, "limit_gb", 0, 0, 1000000) * 1024 ** 3)
        if self.nid == "nas":  # (the NAS: with a total for all this computer's networks, its share of it)
            from . import share
            return share.nas_limit_bytes(own)
        return own

    def room(self):
        return max(0, self.limit() - (self.used or 0)) if self.limit() else None

    def count(self, folder, now):
        used = sum(i[0] for i in now.values())
        for root, _, files in os.walk(os.path.join(folder, ".server-link-deleted")):
            for n in files:
                try:
                    used += os.path.getsize(os.path.join(root, n))
                except OSError:
                    pass
        self.used = used
        usage = {"used": used, "limit": self.limit()}
        path = os.path.join(paths.state(), f"mirror-{self.nid}", "usage.json")
        if store.load(path, {}) != usage:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            store.save(path, usage)

    def full_text(self):
        return f"Full: it may use {self.limit() / 1024 ** 3:.3g} GB here. New files from the others wait until there's room."

    def folder(self):
        f = os.path.expanduser(self.props.get("folder") or "")
        if not f:
            raise RuntimeError("Pick the folder it keeps the same everywhere.")
        os.makedirs(f, exist_ok=True)
        return f

    def scan(self, folder):
        out = {}
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".server-link")]
            for n in files:
                if n == MANIFEST or n.endswith((".part", ".crdownload", "~")) or n.startswith(".~lock"):
                    continue
                p = os.path.join(root, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out[os.path.relpath(p, folder).replace(os.sep, "/")] = (st.st_size, int(st.st_mtime))
        return out

    def send(self, folder, rel, info):
        self.known[rel] = info
        self.emit(0, {"file": os.path.join(folder, *rel.split("/")), "path": rel, "mtime": info[1], "from": None})

    def watch(self):
        sizes = {}
        while not self.stopped:
            try:
                folder = self.folder()
                now = self.scan(folder)
                missing = [r for r in self.known if r not in now]
                if missing:  # (deleted here: the others hear it with the next list, now)
                    for r in missing:
                        self.gone[r] = [self.known.pop(r)[1], time.time()]
                    self.last_manifest = 0
                for r in [r for r in self.gone if r in now or time.time() - self.gone[r][1] > 30 * 86400]:
                    del self.gone[r]
                if self.gone != store.load(self.gone_path, {}):
                    store.save(self.gone_path, self.gone)
                if time.time() - self.last_trash > 3600:
                    self.last_trash = time.time()
                    self.empty_trash(folder)
                for rel, info in now.items():
                    if self.known.get(rel) == info:
                        continue
                    if sizes.get(rel) == info:  # (stopped changing: send it)
                        self.send(folder, rel, info)
                    sizes[rel] = info
                if self.known != self.saved_known:
                    snap = dict(self.known)
                    store.save(self.index, {r: list(i) for r, i in snap.items()})
                    self.saved_known = snap
                self.count(folder, now)
                if time.time() - self.last_manifest > float(self.props.get("every") or 60):
                    self.last_manifest = time.time()
                    tmp = os.path.join(paths.state(), f"mirror-{self.nid}", MANIFEST)
                    os.makedirs(os.path.dirname(tmp), exist_ok=True)
                    manifest = {"files": {r: list(i) for r, i in now.items()}, "deleted": self.gone}
                    if self.limit():
                        manifest["room"] = self.room()
                    store.save(tmp, manifest)
                    self.emit(0, {"file": tmp, "path": MANIFEST, "from": None})
                full = self.limit() and (self.room() < 1024 ** 2 or time.time() - self.refused < 120)
                self.problem(self.full_text() if full else None)
            except Exception as e:  # noqa: BLE001 - shown on the box
                self.problem(str(e))
            for _ in range(10):
                if self.stopped:
                    return
                time.sleep(0.3)

    def handle(self, port, item):
        src = item.get("file")
        rel = str(item.get("path") or (os.path.basename(src) if src else ""))
        if not src:
            return
        folder = self.folder()
        if rel == MANIFEST:  # what another machine has: send it what it lacks or has older
            try:
                data = store.load(src, {}) or {}
            finally:
                _remove(src)
            theirs, deleted = data.get("files") or {}, data.get("deleted") or {}
            room = data.get("room")  # (missing: no limit there)
            room = int(room) if isinstance(room, (int, float)) and not isinstance(room, bool) else None
            mine = self.scan(folder)
            for r, d in deleted.items():  # (deleted there: here it goes to the deleted folder)
                if r in mine and mine[r][1] <= int(d[0]):
                    self.trash(folder, r)
                    self.known.pop(r, None)
                    mine.pop(r)
            for r, info in sorted(mine.items(), key=lambda kv: kv[1][0]):
                t = theirs.get(r)
                if not t or int(t[1]) < info[1]:
                    if room is not None:  # (only what fits there: smallest first)
                        grow = info[0] - (int(t[0]) if t else 0)
                        if grow > room:
                            continue
                        room -= max(0, grow)
                    self.send(folder, r, info)
            return
        parts = [osdep.safe_name(p) for p in rel.replace("\\", "/").split("/") if p not in ("", ".", "..")]
        if not parts:
            return _remove(src)
        dest = os.path.join(folder, *parts)
        mtime = int(item.get("mtime") or time.time())
        try:
            if os.path.exists(dest) and int(os.path.getmtime(dest)) >= mtime:
                return _remove(src)  # (this one is as new or newer: it goes the other way)
            if self.limit():
                if self.used is None:  # (it came before watch() looked the first time)
                    self.count(folder, self.scan(folder))
                grow = os.path.getsize(src) - (os.path.getsize(dest) if os.path.exists(dest) else 0)
                if grow > 0 and self.used + grow > self.limit():
                    _remove(src)
                    self.refused = time.time()
                    self.problem(self.full_text())
                    return
                self.used += grow
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(src, dest + ".part")
            os.utime(dest + ".part", (mtime, mtime))
            os.replace(dest + ".part", dest)
            self.known["/".join(parts)] = (os.path.getsize(dest), mtime)
        except OSError as e:
            _remove(src)
            raise RuntimeError(f"Couldn't keep {'/'.join(parts)}: {e.strerror or e}")


    def trash(self, folder, rel):
        src = os.path.join(folder, *rel.split("/"))
        dest = os.path.join(folder, ".server-link-deleted", *rel.split("/"))
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if os.path.exists(dest):
                os.remove(dest)
            os.replace(src, dest)
            os.utime(dest)  # (when it was deleted: it stays 30 days from now)
        except OSError:
            pass

    def empty_trash(self, folder):
        top = os.path.join(folder, ".server-link-deleted")
        for root, _, files in os.walk(top):
            for n in files:
                p = os.path.join(root, n)
                try:
                    if time.time() - os.path.getmtime(p) > 30 * 86400:
                        os.remove(p)
                except OSError:
                    pass


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


class RunCommandNode(Node):
    def handle(self, port, item):
        text = text_of(item)
        cmd = (self.props.get("command") or "").strip()
        if not cmd:
            raise RuntimeError("Type the command it runs.")
        if not state.command_allowed(cmd):
            raise RuntimeError("This command came in a suggestion: allow it on This computer first.")
        if self.props.get("mode") == "arg":
            argv, stdin = osdep.shell(cmd, text), None
        else:
            argv, stdin = osdep.shell(cmd), text
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=300)
        out = (r.stdout or "").strip() or (r.stderr or "").strip()
        if out:
            self.emit(0, {"text": out[:20000], "from": None})


class ChannelOutNode(Node):
    """Text or files into a channel."""

    def __init__(self, *a):
        super().__init__(*a)
        self.sock = None

    def handle(self, port, item):
        cid = self.props.get("channel")
        if item.get("file"):
            channels.send_files(cid, [{k: item.get(k) for k in ("file", "path", "mtime")}])
            return
        text = text_of(item).strip()
        if not text:
            return
        line = json.dumps({"text": text[:20000]}).encode() + b"\n"
        for attempt in (0, 1):
            try:
                if self.sock is None:
                    self.sock = channels.open_local(cid, "send")
                self.sock.sendall(line)
                channels.state_add_message(cid, None, text[:20000], sent=True)
                return
            except (OSError, peers.PeerError):
                if self.sock:
                    self.sock.close()
                self.sock = None
                if attempt:
                    raise

    def stop(self):
        super().stop()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass


class FolderSink(Node):
    def handle(self, port, item):
        if not item.get("file"):
            return
        folder = os.path.expanduser(self.props.get("path") or paths.received())
        os.makedirs(folder, exist_ok=True)
        dest = channels._free_name(os.path.join(folder, os.path.basename(item["file"])))
        shutil.copyfile(item["file"], dest)


class SubtitlesSink(Node):
    def handle(self, port, item):
        from ..media.compile import subtitles_file
        path = subtitles_file(paths.state(), self.nid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        store.save_text(path, text_of(item)[-300:])


class MessengerNode(Node):
    """What arrives on Messenger's channels: kept for the Messenger window, shown as a
    notification, and (as an AI contact) answered by the AI."""

    def __init__(self, *a):
        super().__init__(*a)
        self.histories = {}

    def handle(self, port, item):
        from . import messenger
        cid, who = item.get("channel"), item.get("from")
        name = messenger.contacts().get(who, {}).get("name") or peers.name_of(who)
        if item.get("file"):
            folder = os.path.join(paths.received(), osdep.safe_name(name, "machine"))
            os.makedirs(folder, exist_ok=True)
            dest = channels._free_name(os.path.join(folder, os.path.basename(item["file"])))
            shutil.move(item["file"], dest)
            channels.state_add_message(cid, who, os.path.basename(dest), False, file=dest)
            _notify(name, "sent you " + os.path.basename(dest))
            return
        text = text_of(item).strip()
        if not text:
            return
        channels.state_add_message(cid, who, text[:20000], False)
        if not catalog.on(self.props, "ai", False):
            _notify(name, text)
            return
        history = self.histories.setdefault(who, [])
        msg = {"role": "user", "content": text}
        try:
            answer = ask_ai(self.props, history, msg)
        except Exception as e:  # noqa: BLE001 - the one asking hears why, instead of nothing
            why = str(e) if isinstance(e, RuntimeError) else "its AI program didn't answer. Is Local AI working there?"
            channels.send_text(cid, f"(This AI can't answer right now: {why})")
            return
        history += [msg, {"role": "assistant", "content": answer}]
        del history[:-20]
        if answer:
            channels.send_text(cid, answer)


def _notify(title, text):
    osdep.notify(title, text[:300], app="MCOS Messenger", icon="internet-chat", wait=True)


KINDS = {"ai": AiNode, "stt": SttNode, "tts": TtsNode, "notify": NotifyNode, "clipboard": ClipboardNode,
         "textlog": TextLogNode, "textfilter": TextFilterNode, "keyword": KeywordNode, "watchfolder": WatchFolderNode,
         "runcmd": RunCommandNode, "mirror": MirrorNode, "snapshot": SnapshotNode, "motion": MotionNode, "voice": VoiceNode}
SINKS = {setups.CHANNEL_OUT: ChannelOutNode, "folder": FolderSink, "subtitles": SubtitlesSink,
         "messenger": MessengerNode}


# ---------------------------------------------------------------------- arriving from channels

class TextIn:
    def __init__(self, flow, nid, cid):
        self.flow, self.nid, self.cid, self.lines = flow, nid, cid, channels.Lines()

    def feed(self, block, who):
        for line in self.lines.take(block, who):
            try:
                text = str(json.loads(line).get("text") or "")
            except (ValueError, AttributeError):
                continue
            if text:
                self.flow.route(self.nid, 0, {"text": text, "from": who, "channel": self.cid})

    def done(self, who):
        self.lines.buf.pop(who, None)


class FilesIn(channels.FolderNode):
    def __init__(self, flow, nid, cid):
        super().__init__(cid, os.path.join(paths.state(), "inbox", nid), None)
        self.flow, self.nid = flow, nid

    def finish(self, who):
        _, _, _, final, meta = self.cur[who]
        super().finish(who)
        if final:
            self.flow.route(self.nid, 0, dict(meta, file=final, **{"from": who, "channel": self.cid}))


# ---------------------------------------------------------------------- the whole thing

class Flow:
    def __init__(self):
        self.nodes = {}
        self.out = {}
        self.receivers = []
        self.sig = None
        self.problems = {}
        self.plock = threading.Lock()

    def sync(self):
        from ..media.compile import kind_of_port
        net = state.network()
        mine = state.my_channels(net) if net else {}
        setup = setups.clean(state.setup_state()["setup"])
        nodes = setup["nodes"]
        links = []
        for a, b, pa, pb in setup["links"]:
            ka = kind_of_port(nodes[a], "o", pa, mine)
            kb = kind_of_port(nodes[b], "i", pb, mine)
            if ka != kb or ka not in TEXTISH:
                continue
            ta, tb = nodes[a]["type"], nodes[b]["type"]
            if ta == setups.CHANNEL_IN and tb not in KINDS and tb not in SINKS:
                continue  # (chat, folder: the built-in receivers take those)
            if ta == setups.CHANNEL_IN and tb == "folder":
                continue
            if ta not in KINDS and ta != setups.CHANNEL_IN:
                continue
            if tb not in KINDS and tb not in SINKS:
                continue
            if tb == setups.CHANNEL_OUT and not (mine.get(nodes[b]["props"].get("channel")) or {}).get("send"):
                continue
            if ta == setups.CHANNEL_IN and not (mine.get(nodes[a]["props"].get("channel")) or {}).get("receive"):
                continue
            links.append((a, b, pa, pb, ka))
        used = {x for link in links for x in link[:2]}
        used |= {nid for nid, n in nodes.items() if n["type"] in KINDS and
                 any(nid in (lk[0], lk[1]) for lk in setup["links"])}
        sig = json.dumps([sorted(links), {nid: nodes[nid] for nid in sorted(used)}, sorted(mine)], sort_keys=True)
        if sig == self.sig:
            return
        self.stop()
        self.sig = sig
        self.out = {}
        for a, b, pa, pb, _ in links:
            self.out.setdefault((a, pa), []).append((b, pb))
        for nid in used:
            n = nodes[nid]
            make = KINDS.get(n["type"]) or SINKS.get(n["type"])
            if make:
                self.nodes[nid] = make(self, nid, n["props"])
        for node in self.nodes.values():
            node.start()
        for a, b, pa, pb, k in links:
            if nodes[a]["type"] == setups.CHANNEL_IN and (a, k) not in {(r[1], r[3]) for r in self.receivers}:
                cid = nodes[a]["props"].get("channel")
                r = TextIn(self, a, cid) if k == "text" else FilesIn(self, a, cid)
                channels.HUB.add(cid, r)
                self.receivers.append((cid, a, r, k))

    def has_out(self, nid, port):
        return bool(self.out.get((nid, port)))

    def route(self, nid, port, item):
        for b, pb in self.out.get((nid, port), []):
            node = self.nodes.get(b)
            if node:
                node.put(pb, item)

    def tap(self, nid, sock, alive):
        node = self.nodes.get(nid) or KINDS.get(self._type(nid), Node)(self, nid, self._props(nid))
        if nid not in self.nodes:
            self.nodes[nid] = node
        node.tap(sock, alive)

    def source(self, nid, sock, alive):
        node = self.nodes.get(nid)
        if node is None:
            node = self.nodes[nid] = KINDS.get(self._type(nid), Node)(self, nid, self._props(nid))
            node.start()
        node.source(sock, alive)

    def _type(self, nid):
        return state.setup_state()["setup"]["nodes"].get(nid, {}).get("type")

    def _props(self, nid):
        return state.setup_state()["setup"]["nodes"].get(nid, {}).get("props", {})

    def set_problem(self, nid, text):
        with self.plock:
            if self.problems.get(nid) == text or (text is None and nid not in self.problems):
                return
            if text is None:
                self.problems.pop(nid, None)
            else:
                self.problems[nid] = text[:300]
            _say(dict(self.problems))

    def stop(self):
        for cid, _, r, _ in self.receivers:
            channels.HUB.remove(cid, r)
        self.receivers = []
        for nid, node in self.nodes.items():
            node.stop()
            catalog.FLOW_ONOFF.pop(nid, None)
        self.nodes = {}
        with self.plock:
            self.problems = {}
            _say({})
        self.sig = None


FLOW = Flow()

