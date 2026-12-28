# SPDX-License-Identifier: GPL-3.0-or-later
"""Heavy work over several computers: renders a .blend or builds a project on every computer that
chips in with compute (compute.py), all at once. No AI needed: a file is dropped in the window.

The computer the file is on leads. On each of the others (and on itself, if it chips in) it asks for
a work machine, sends what the work needs, hands out pieces until there are none left, and puts the
result in ~/Server Link/Finished. Computers may come and go: a piece whose computer went away goes
to another one, and at the end the quick ones also try what a slow one still has.

  animation     each piece is a few frames; a film is put together here with ffmpeg
  one picture   (Cycles) each piece is a strip of it, without noise removal. One computer then puts them
                together and does noise removal and compositing (work/blend.py)
  C and C++     the build runs in one machine, which sends the compiling to the others with distcc. The
                machines can't reach each other: everything goes through here (work/tunnel.py)
  other code    one computer builds it (the one with the most cores), or each of several commands has its own

  a mod for     each version is a piece
  many versions
How each kind of project is built, and for which systems, is in recipes.py; the tools come from work/tools.py.

Work for all computers is done one after another, small builds next to it. Jobs outlive the window
and a restart of the service. For this
computer's own programs (compute.LocalServer):
  GET  /work                      {"jobs": […], "places": […]}
  GET  /work/ID                   one of them
  POST /work/look {"path"}        what this would be: {"kind", "command", "packages", "note", …}
  POST /work {"path", …}          a new job (see new())
  POST /work/ID/stop | delete | again"""

import glob
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import tarfile
import threading
import time

from .. import paths, store
from ..vm import worker
from ..vm.worker import WorkerError
from . import compute, recipes, state

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "work")
IN = "/home/ai/work"               # in a machine; every job has a folder there
CHUNK = 60                         # seconds of rendering in one piece of an animation
LOST = float(os.environ.get("SERVER_LINK_WORK_LOST") or 90)   # seconds a computer may be out of reach
PORT = 4200                        # in the machines: the first helper
HELPERS = 32
ACTIVE = ("waiting", "working")

# what a .blend may point to outside its own folder and still get sent along
MEDIA = set("""png jpg jpeg jp2 j2c tga bmp tif tiff exr hdr dds webp avif psd sgi rgb rgba cin dpx mp4 mov mkv avi webm mpg mpeg m4v
ogv wav mp3 flac ogg opus aac m4a aiff blend abc usd usda usdc usdz vdb ttf otf woff woff2 ies osl oso cube mdd pc2 obj stl ply fbx glb gltf
bphys uni ptcache""".split())


class Stopped(Exception):
    """The person stopped it (or it's finished): not an error."""


class PieceFailed(Exception):
    """This piece didn't work on this computer."""


class Lost(Exception):
    """The computer (or its machine) isn't there any more."""


def root():
    return os.path.join(paths.data(), "work", paths.slot() or "first")


def finished_folder():
    return os.path.join(os.path.expanduser("~"), "Server Link", "Finished")


def _free_name(path):
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists(path):
        path, n = f"{base} ({n}){ext}", n + 1
    return path


# ---------------------------------------------------------------------- what was dropped

def blend_version(path):
    """The Blender series a .blend was saved with ("5.3"), None if it can't be told, or an error."""
    with open(path, "rb") as f:
        head = f.read(32)
        if head[:2] == b"\x1f\x8b":
            import gzip
            f.seek(0)
            with gzip.open(f) as g:
                head = g.read(32)
        elif head[:4] == b"\x28\xb5\x2f\xfd":
            head = _unzstd(path)
            if not head:
                return None
    m = re.match(rb"BLENDER(?:\d\d)?[-_](?:\d\d)?[vV](\d{3,4})", head)
    if not m:
        raise WorkerError("That isn't a Blender file.")
    v = max(306, int(m[1]))  # (older than what work/blend.py can use: opens fine in 3.6)
    return f"{v // 100}.{v % 100}"


def _unzstd(path):
    """The first bytes of a zstd file, or nothing when it can't be read here."""
    try:
        from compression import zstd
        with zstd.open(path) as z:
            return z.read(32)
    except ImportError:      # (before Python 3.14)
        pass
    except (zstd.ZstdError, EOFError):
        return None
    if not shutil.which("zstd"):
        return None
    with subprocess.Popen(["zstd", "-dc", "--", path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as p:
        head = p.stdout.read(32)
        p.kill()
    return head


def look(path, target=None):
    """What a dropped file or folder would be: {"kind": "render" | "build", "name", "path", …}. For code "targets"
    says what it can be built for, and "command", "packages", "tools" and "spread" are the ones for TARGET."""
    path = os.path.abspath(os.path.expanduser(str(path or "")))
    if not os.path.exists(path):
        raise WorkerError("That file isn't there.")
    name = os.path.basename(path)
    if os.path.isfile(path) and re.search(r"\.blend\d*$", name):
        return {"kind": "render", "path": path, "name": os.path.splitext(name)[0], "blender": blend_version(path)}
    if os.path.isfile(path) and (name in recipes.FILES or name.endswith((".sln", ".slnx", ".csproj", ".ino", ".uproject"))):
        path = os.path.dirname(path)  # (the CMakeLists.txt itself: its folder is meant)
        name = os.path.basename(path)
    out = {"kind": "build", "path": path, "name": name, "command": "", "packages": "", "tools": [], "spread": False, "what": "", "target": ""}
    if os.path.isfile(path):
        if name.endswith(tuple(recipes.SOURCES)):
            out["name"] = os.path.splitext(name)[0]
        elif name.endswith(recipes.ARCHIVES):
            out["name"] = re.sub(r"(\.tar)?\.\w+$", "", name)
        else:
            raise WorkerError("Drop a .blend file to render, or a folder with code to build.")
    what, targets = recipes.look(path)
    out.update(what=what, targets=targets, names={x: recipes.NAMES[x] for x in targets}, cannot=recipes.CLOSED.get(what, ""))
    target = str(target or "") or next(iter(targets), "")
    if target in targets:
        out.update(targets[target], target=target)
    elif target:
        out.update(target=target, cannot=recipes.unknown_target(what, targets, target))
    return out  # (without a command the person types it)


# ---------------------------------------------------------------------- the files of a .blend

def inside(path):
    """Where a file of this computer is in the machines' copy ("fs/…")."""
    path = os.path.abspath(path)
    drive, rest = os.path.splitdrive(path)
    return "fs" + (f"/{drive[0].upper()}" if drive else "") + rest.replace(os.sep, "/")


def _numbered(path):
    """Every file of a picture series that PATH is one of."""
    folder, name = os.path.split(path)
    runs = list(re.finditer(r"\d+", name))
    if not runs or not os.path.isdir(folder):
        return [path]
    m = runs[-1]
    pattern = re.compile(re.escape(name[:m.start()]) + r"\d+" + re.escape(name[m.end():]))
    return [os.path.join(folder, n) for n in sorted(os.listdir(folder)) if pattern.fullmatch(n)]


def resolve(needs, blend):
    """(files to send, absolute paths the .blend uses, names that aren't there) of what a .blend said it needs.
    A .blend from the internet could name any file of this computer: outside its own folder only
    pictures, sounds, models and the like are sent."""
    here = os.path.dirname(os.path.abspath(blend))
    send, absolute, missing = set(), set(), []
    for n in needs:
        p = str(n.get("path") or "")
        if not p or "/datafiles/" in p.replace("\\", "/"):   # (Blender's own)
            continue
        full = p
        if p.startswith("//"):
            full = os.path.join(here, p[2:].replace("\\", "/"))
        full = os.path.normpath(full)
        if n.get("folder"):
            found = [os.path.join(t, f) for t, _, names in os.walk(full) for f in names] if os.path.isdir(full) else []
        elif "<UDIM>" in full or "<UVTILE>" in full:
            found = glob.glob("*".join(glob.escape(x) for x in re.split("<UDIM>|<UVTILE>", full)))
        elif n.get("many"):
            found = _numbered(full)
        else:
            found = [full]
        ok = []
        for f in found:
            real = os.path.realpath(f)
            near = os.path.commonpath([real, os.path.realpath(here)]) == os.path.realpath(here) if \
                os.path.splitdrive(real)[0] == os.path.splitdrive(os.path.realpath(here))[0] else False
            if os.path.isfile(f) and (near or os.path.splitext(real)[1][1:].lower() in MEDIA):
                ok.append(f)
        if not ok and not n.get("folder"):
            missing.append(re.split(r"[\\/]", p)[-1])
        send.update(ok)
        if not p.startswith("//") and p.startswith("/"):
            absolute.update(ok)
    return sorted(send), sorted(absolute), sorted(set(missing))


# ---------------------------------------------------------------------- sharing out

class Share:
    """The pieces of a job: who has which, and which are done."""

    def __init__(self, tasks, again=True):
        self.cond = threading.Condition()
        self.todo = list(tasks)
        self.all = len(self.todo)
        self.has = {}          # piece -> computers working on it
        self.done = set()
        self.failed = {}       # piece -> [(computer, why)]
        self.again = again     # at the end, may a piece be done twice at the same time?
        self.closed = False

    def take(self, who, n=1):
        """The next N pieces for WHO, [] for none right now, None when everything is done."""
        with self.cond:
            if self.closed or len(self.done) == self.all:
                return None
            # (one that failed here goes to another computer first, if there is one)
            fresh = [t for t in self.todo if who not in {w for w, _ in self.failed.get(t, ())}] or self.todo
            got = fresh[:max(1, n)]
            if not got and self.again:
                got = [t for t, w in self.has.items() if t not in self.done and len(w) == 1 and who not in w][-1:]
            for t in got:
                if t in self.todo:
                    self.todo.remove(t)
                self.has.setdefault(t, set()).add(who)
            if not got:
                self.cond.wait(1)
            return got

    def finish(self, who, t):
        """True if WHO was the first with it."""
        with self.cond:
            self.has.get(t, set()).discard(who)
            first = t not in self.done
            self.done.add(t)
            if t in self.todo:
                self.todo.remove(t)
            self.cond.notify_all()
            return first

    def give_back(self, who, tasks, why=None):
        with self.cond:
            for t in tasks:
                self.has.get(t, set()).discard(who)
                if t in self.done:
                    continue
                if why:
                    self.failed.setdefault(t, []).append((who, why))
                if not self.has.get(t) and t not in self.todo:
                    self.todo.insert(0, t)
            self.cond.notify_all()

    def needless(self, tasks):
        with self.cond:
            return self.closed or all(t in self.done for t in tasks)

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()


# ---------------------------------------------------------------------- one computer that helps

class Hand(threading.Thread):
    """One computer's part in a job: gets its machine ready, then does pieces until there are none."""

    def __init__(self, job, place):
        super().__init__(daemon=True)
        self.job, self.device, self.name_ = job, place["device"], place["name"]
        self.place = place
        self.mid = None
        self.cores, self.ram, self.native = 0, 0, False
        self.note, self.count, self.card = "Starting…", 0, ""
        self.ready = False       # its machine is on and has the job's files
        self.gone = None         # why it doesn't help any more
        self.ended = 0
        self.speed = None        # seconds a frame
        self.c = compute.Client()

    def shown(self):
        return {"name": self.name_, "note": self.gone or self.note, "cores": self.cores, "count": self.count, "card": self.card,
                "native": self.native, "ready": self.ready and not self.gone, "gone": bool(self.gone)}

    # -------------------------------------------------------------- talking to its machine
    def on(self, rest=""):
        return f"/on/{self.device}/compute/{self.mid}{rest}"

    def call(self, method, path, data=None, timeout=120):
        """A call that puts up with a computer that's out of reach for a moment."""
        end = time.time() + LOST
        while True:
            try:
                return self.c.call(method, path, data, timeout=timeout)
            except WorkerError as e:
                text = str(e)
                if "isn't there (any more)" in text or "isn't on." in text or "isn't ready yet" in text:
                    raise Lost(text) from e
                if not re.search(r"can't be reached|was lost|doesn't answer|didn't answer", text):
                    raise
                if time.time() > end:
                    raise Lost(text) from e
            self.job.check()
            time.sleep(3)

    def acquire(self):
        m = self.c.call("POST", f"/on/{self.device}/compute/new", {"for": self.job.app}, timeout=60)
        self.mid, self.native = m["id"], bool(m.get("native"))
        while True:
            m = self.call("GET", self.on())
            self.cores, self.ram = m.get("cores") or 0, m.get("ram_gb") or 0
            self.note = m.get("note") or "Starting…"
            if m["state"] == "on":
                break
            if m["state"] not in ("making",):
                raise WorkerError(m.get("note") or "Its machine was switched off.")
            self.job.check()
            time.sleep(1)
        # (what jobs that were cut off left behind. Others may be at work in there.)
        others = " ".join(f"! -name {j}" for j in {*_running, self.job.id})
        self.sh(f"find {IN} -mindepth 1 -maxdepth 1 {others} -exec rm -rf {{}} +; mkdir -p {self.job.inside}")

    def run_(self, command, heard=None, cancel=None):
        """Runs a command in the machine to its end. HEARD gets what it says ({…} of its SL: lines)
        and its whole output so far. (code, output)."""
        j = self.call("POST", self.on("/run"), {"command": f"cd {self.job.inside} 2>/dev/null\n{command}", "wait": 1})
        seen = set()
        while True:
            for line in re.findall(r"^SL:(\{.*\})$", j["out"], re.M):
                if line not in seen:
                    seen.add(line)
                    if heard:
                        heard(json.loads(line), j["out"])
            if heard:
                heard({}, j["out"])
            if not j["running"]:
                return j["code"], j["out"]
            if self.job.stopping or cancel and cancel():
                self.call("POST", self.on("/job"), {"job": j["job"], "stop": True})
                self.job.check()
                return None, j["out"]
            j = self.call("POST", self.on("/job"), {"job": j["job"], "wait": 3})

    def sh(self, command):
        code, out = self.run_(command)
        if code:
            raise WorkerError((out.strip().splitlines() or [f"It ended with {code}."])[-1][:300])
        return out.strip()

    def send(self, tar, dest=""):
        """Unpacks a .tar of this computer in the job's folder."""
        with open(tar, "rb") as f:
            conn, r = self.c.request("PUT", self.on("/files?path=" + self.job.inside + dest), f,
                                     {"Content-Length": str(os.path.getsize(tar))}, timeout=7200)
            r.read()
            conn.close()

    def fetch(self, path):
        """Copies a folder of the job's folder to this computer: where it is (delete it after)."""
        return self.c.get(self.device, self.mid, f"{self.job.inside}/{path}", os.path.join(self.job.base, "coming"))

    # -------------------------------------------------------------- its life
    def run(self):
        try:
            self.acquire()
            self.job.prepare(self)
            self.ready = True
            self.job.help(self)
            self.note = "Done"
        except Stopped:
            self.note = "Stopped"
        except Lost:
            self.gone = "Out of reach now. Its part goes to the others."
        except Exception as e:  # noqa: BLE001 - shown next to its name; the others go on
            self.gone = str(e) or type(e).__name__
        finally:
            self.ended = time.time()

    def finish(self, off=True):
        """The job is over: nothing of it stays on the other computer."""
        if self.mid is None or not self.ready and not self.gone:
            return   # (its machine is still being made, which takes minutes the first time: it's there for the
                     # next job then. Nobody using it, it goes off by itself.)
        try:
            self.c.call("POST", self.on("/run"), {"command": f"rm -rf {self.job.inside}", "wait": 5}, timeout=30)
        except WorkerError:
            pass
        if off:
            try:
                self.c.call("POST", self.on("/rest"), {}, timeout=30)
            except WorkerError:
                pass


# ---------------------------------------------------------------------- a job

class Job:
    app = ""
    wide = True               # it uses every computer: only one of those at a time

    def __init__(self, jid):
        self.id = jid
        self.base = os.path.join(root(), jid)
        self.cfg = store.load(os.path.join(self.base, "job.json"), {})
        self.inside = f"{IN}/{jid}"
        self.hands = {}
        self.stopping = False
        self.share = None
        self.lock = threading.RLock()
        self.began = None
        self.last = False         # (no other job waits: the machines can go off soon after this one)

    # -------------------------------------------------------------- what's kept
    def save(self, **new):
        with self.lock:
            self.cfg.update(new)
            store.save(os.path.join(self.base, "job.json"), self.cfg)

    def say(self, note):
        if self.cfg.get("note") != note:
            self.save(note=note)

    def shown(self):
        with self.lock:
            out = {k: self.cfg.get(k) for k in ("id", "kind", "name", "path", "what", "state", "note", "error", "out", "made",
                                                "started", "ended", "warnings", "progress", "result", "log", "target", "by")}
        hands = [h.shown() for h in self.hands.values()] if self.cfg.get("state") in ACTIVE else self.cfg.get("helpers") or []
        left = None
        p = self.cfg.get("progress") or 0
        if self.began and self.cfg["state"] == "working":
            t0, p0 = self.began
            if p > p0 + 0.02:
                left = (time.time() - t0) * (1 - p) / (p - p0)
        pieces = [len(self.share.done), self.share.all] if self.share else None
        return dict(out, helpers=hands, left=left, pieces=pieces)

    def warn(self, text):
        have = self.cfg.get("warnings") or []
        if text not in have:
            self.save(warnings=have + [text])

    def check(self):
        if self.stopping:
            raise Stopped()

    def step(self, done, of):
        p = done / max(1, of)
        if self.began is None:
            self.began = (time.time(), p)
        self.save(progress=max(p, self.cfg.get("progress") or 0))

    # -------------------------------------------------------------- the whole job
    def go(self):
        self.save(state="waiting", started=self.cfg.get("started") or time.time(), error="", note="Looking for computers…")
        try:
            self.begin()
            self.gather()
            self.check()
            self.end()
            self.save(state="done", progress=1, note="", ended=time.time())
        except Stopped:
            self.save(state="stopped", note="", ended=time.time())
        except Exception as e:  # noqa: BLE001 - shown on the job
            self.save(state="failed", error=str(e) or type(e).__name__, note="", ended=time.time())
        finally:
            self.save(helpers=[h.shown() for h in self.hands.values() if h.count or not h.gone])
            self.stopping = True
            if self.share:
                self.share.close()
            threads = [threading.Thread(target=h.finish, args=(self.last_one(),), daemon=True) for h in self.hands.values()]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
            for name in ("coming", *(["strips"] if self.cfg["state"] == "done" else []), "files.tar", "first.tar", "more.tar", "strips.tar", "film", "update.tar"):
                p = os.path.join(self.base, name)
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.path.exists(p) and os.remove(p)

    def last_one(self):
        return not any(j.cfg.get("state") in ACTIVE and j is not self for j in list(_jobs.values()))

    def fits(self, place):
        return self.app in (place.get("work") or [])

    def alone(self):
        """All computers are taken: it makes do with one, if it can."""

    def gather(self):
        """Puts every computer that chips in to work, also ones that turn up later, until it's done."""
        nobody = time.time()
        while not self.over():
            self.check()
            for p in compute.places():
                with _picking:     # (two jobs that start at once don't pick the same computer)
                    h = self.hands.get(p["device"])
                    if h and (not h.ended or not h.gone or time.time() - h.ended < 20 or h.tries >= 3):
                        continue
                    if not self.fits(p):
                        continue
                    new = Hand(self, p)
                    # (a computer that only had no room is asked again and again)
                    new.tries = h.tries + (not re.search(r"in use|too full", h.gone or "")) if h else 1
                    new.count = h.count if h else 0
                    self.hands[p["device"]] = new
                    new.start()
            hands = list(self.hands.values())
            alive = [h for h in hands if not h.gone]
            if alive:
                nobody = time.time()
                self.save(state="working") if self.cfg["state"] == "waiting" and any(h.ready for h in alive) else None
            elif hands and all(h.tries >= 3 for h in hands):
                raise WorkerError("None of the computers could do it. " + hands[0].name_ + ": " + (hands[0].gone or ""))
            elif time.time() - nobody > 3:
                self.save(state="waiting", note=f"Waiting for room: {hands[0].name_}: {hands[0].gone}" if hands else self.nobody())
            if self.share:
                self.troubles()
                with self.share.cond:
                    self.share.cond.wait(1)
            else:
                time.sleep(1)

    def nobody(self):
        """Why no computer helps yet."""
        if self.app == "mac":
            return NO_MAC
        if any(p for p in compute.places()):
            return ("The computers that chip in can't do this kind of work yet: update Server Link on them (or for renders: "
                    "ARM computers can't).")
        return "Waiting: no computer chips in. In the Network tab, turn on \"Chip in with compute\" on this computer or another one."

    def troubles(self):
        """Gives up when a piece doesn't work anywhere."""
        with self.share.cond:
            for t, fails in self.share.failed.items():
                if t in self.share.done or self.share.has.get(t):
                    continue
                on = {w for w, _ in fails}
                alive = {d for d, h in self.hands.items() if not h.gone}
                if len(fails) >= 4 or len(fails) >= 2 and (len(on) >= 2 or not alive - on):
                    raise PieceFailed(fails[-1][1])

    def over(self):
        return self.share is not None and len(self.share.done) == self.share.all

    def begin(self):
        """Before any computer is asked."""

    def prepare(self, hand):
        """Makes a computer's machine ready for its first piece."""

    def help(self, hand):
        """A ready computer: does pieces until there are none."""
        bad = 0
        while (tasks := self.share.take(hand.device, self.at_once(hand))) is not None:
            self.check()
            if not tasks:
                hand.note = "Waiting for the others"
                continue
            try:
                self.do(hand, tasks)
                bad = 0
            except PieceFailed as e:
                self.share.give_back(hand.device, tasks, str(e))
                bad += 1
                if bad >= 3:
                    raise WorkerError(str(e)) from e
            except BaseException:
                self.share.give_back(hand.device, tasks)
                raise

    def at_once(self, hand):
        return 1

    def do(self, hand, tasks):
        raise NotImplementedError

    def end(self):
        """All pieces are done: the result."""

    def tar(self, name, files):
        """A .tar in the job's folder of [(file here, its name there)]."""
        path = os.path.join(self.base, name)
        with tarfile.open(path + ".part", "w") as t:
            for src, arc in files:
                t.add(src, arc, recursive=False)
        os.replace(path + ".part", path)
        return path

    def folder(self):
        """Where the result goes (made once)."""
        if not self.cfg.get("out") or not os.path.isdir(self.cfg["out"]):
            out = os.path.join(self.base, "made") if self.cfg.get("by") and not self.cfg.get("finished") else _free_name(os.path.join(finished_folder(), re.sub(r'[\\/:*?"<>|]', "_", self.cfg["name"])))
            os.makedirs(out, exist_ok=True)
            self.save(out=out)
        return self.cfg["out"]


# ---------------------------------------------------------------------- Blender

class Render(Job):
    """A picture or an animation. A piece is ("frame", N) or ("strip", N)."""
    app = "render"

    def __init__(self, jid):
        super().__init__(jid)
        self.looking = threading.Lock()
        self.blend = os.path.join(self.base, "file.blend")
        self.files = None         # .tar of everything else it needs
        self.baked = False        # first.tar now has the .blend with its physics worked out
        self.script = "cd ."

    def begin(self):
        if not self.cfg.get("blender"):
            series = blend_version(self.blend) or worker.newest_series()
            self.save(blender=worker.newest_blender(series))
        self.tar("first.tar", [(self.blend, inside(self.cfg["path"])), (os.path.join(HERE, "blend.py"), "blend.py")])

    def prepare(self, hand):
        while True:
            b = hand.call("POST", hand.on("/blender"), {"version": self.cfg["blender"]})
            if b["ready"]:
                break
            hand.note = b["note"]
            self.check()
            time.sleep(1)
        hand.program = b["program"]
        hand.note = "Getting the file…"
        baked = self.baked
        hand.send(os.path.join(self.base, "first.tar"))
        with self.looking:       # (the first one looks into the file for all of them)
            self.check()
            if self.share is None:
                hand.note = "Looking into the file…"
                self.look(hand)
        hand.note = "Getting the file…"
        if self.baked != baked:  # (what it got before is the one without the physics)
            hand.send(os.path.join(self.base, "first.tar"))
        if self.files:
            hand.send(self.files)
            hand.sh("sh links.sh")

    def blender(self, hand, step, arg, heard=None, cancel=None):
        """One step of work/blend.py on a computer. What it said, by name."""
        said, arg = {}, dict(arg, files=f"{self.inside}/fs", gpu=hand.native)

        def listen(what, out):
            if what:
                said.update(what)
                if heard:
                    heard(what)
        code, out = hand.run_(shlex.join([hand.program, "-b", inside(self.cfg["path"]), "--disable-autoexec", "-noaudio", "-P", "blend.py",
                                          "--", step, json.dumps(arg)]), listen, cancel)
        if code is None:
            return None
        if code or said.get("error"):
            store.save_text(os.path.join(self.base, "log.txt"), out)
            self.save(log=os.path.join(self.base, "log.txt"))
            if not said.get("error") and code in (137, -9, 134, 139, 1):
                raise PieceFailed(f"Blender stopped by itself on {hand.name_}. Most likely the scene needs more memory than the "
                                  f"{hand.ram:.0f} GB there.")
            raise PieceFailed(f"Blender on {hand.name_}: " + (said.get("error") or f"it ended with {code}."))
        return said

    def look(self, hand):
        """What's in the file, the files it needs, its physics, and from that the pieces."""
        sent, links = {}, set()
        for _ in range(4):       # (a linked .blend may need files of its own)
            info = self.blender(hand, "look", {"sound": f"{self.inside}/sound.flac"})["look"]
            files, absolute, missing = resolve(info["needs"], self.cfg["path"])
            links |= set(absolute)
            new = [f for f in files if f not in sent]
            if not new:
                break
            sent.update(dict.fromkeys(new))
            self.pack(sent, links)
            hand.send(self.files)
            hand.sh("sh links.sh")
        if missing:
            self.warn("Not found on this computer, so it's missing in the render: " + ", ".join(missing[:8]) +
                      (f" and {len(missing) - 8} more" if len(missing) > 8 else ""))
        if not info["camera"]:
            raise WorkerError("The scene has no camera.")
        o = self.cfg.get("options") or {}
        whole = info["whole"]
        if self.cfg["what"] == "picture":
            frame = info["current"] if o.get("frame") is None else int(o["frame"])
            first = last = frame
        else:
            first = info["start"] if o.get("first") is None else int(o["first"])
            last = info["end"] if o.get("last") is None else int(o["last"])
            if last < first:
                raise WorkerError("The last frame comes before the first one.")
        if info["physics"] and last > info["start"]:
            hand.note = "Working out the physics…"
            self.say("Working out the physics once, so every computer has the same.")
            self.blender(hand, "prepare", {"out": f"{self.inside}/ready/file.blend", "first": first, "last": last})
            got = hand.fetch("ready")
            os.replace(os.path.join(got, "file.blend"), self.blend)
            shutil.rmtree(got, ignore_errors=True)
            self.tar("first.tar", [(self.blend, inside(self.cfg["path"])), (os.path.join(HERE, "blend.py"), "blend.py")])
            self.baked = True
        if info["video"] and self.cfg["what"] == "animation" and hand.sh("[ -e sound.flac ] && echo yes || true") == "yes":
            hand.sh("mkdir -p sound && mv sound.flac sound/")
            got = hand.fetch("sound")
            os.replace(os.path.join(got, "sound.flac"), os.path.join(self.base, "sound.flac"))
            shutil.rmtree(got, ignore_errors=True)
        self.save(info={k: info[k] for k in ("engine", "start", "end", "step", "width", "height", "video", "fps", "whole")})
        if self.cfg["what"] == "animation":
            tasks = [("frame", f) for f in range(first, last + 1, max(1, info["step"]))]
        else:
            self.save(frame=frame)
            many = len([p for p in compute.places() if self.fits(p)])
            parts = min(32, max(8, many * 4), info["height"] // 16)
            if whole or many < 2 or parts < 2:
                tasks = [("frame", frame)]
                if whole and many > 1:
                    self.warn(f"One computer renders this one: {whole}.")
            else:
                tasks = [("strip", i) for i in range(parts)]
        share = Share(tasks)
        done = {tuple(t) for t in self.cfg.get("done") or []} & set(tasks)   # (before a restart of the service)
        if tasks[0][0] == "strip":
            done = {t for t in done if os.path.exists(self.strip(t[1]))}
        for t in done:
            share.finish("before", t)
        self.say("")
        self.step(len(share.done), share.all)
        self.share = share

    def pack(self, files, links):
        lines = ["S=$(sudo -n true 2>/dev/null && echo sudo)"]
        for f in sorted(links):
            q, there = shlex.quote(f), shlex.quote(f"{self.inside}/{inside(f)}")
            lines.append(f"[ -e {q} ] || {{ $S mkdir -p {shlex.quote(os.path.dirname(f))}; $S ln -sfn {there} {q}; }}")
        script = os.path.join(self.base, "links.sh")
        store.save_text(script, "\n".join(lines + ["true"]) + "\n")
        self.files = self.tar("files.tar", [(script, "links.sh")] + [(f, inside(f)) for f in sorted(files)])

    def strip(self, i):
        return os.path.join(self.base, "strips", f"strip-{i:04d}.exr")

    def at_once(self, hand):
        if not hand.speed:
            return 1
        with self.share.cond:
            left = len(self.share.todo)
        alive = sum(1 for h in self.hands.values() if not h.gone)
        return max(1, min(int(CHUNK / hand.speed), left // (alive * 2)))

    def prefix(self):
        return re.sub(r'[\\/:*?"<>|]', "_", self.cfg["name"]) + "_"

    def do(self, hand, tasks):
        kind = tasks[0][0]
        nums = [n for _, n in tasks]
        total = self.share.all

        def heard(what):
            if what.get("card"):
                hand.card = what["card"]
            if "frame" in what:
                hand.speed = what["took"] if hand.speed is None else (hand.speed + what["took"]) / 2
                hand.note = f"Frame {what['frame']} done"

        def needless():
            return self.share.needless(tasks)
        out = f"{self.inside}/out"
        hand.sh("rm -rf out")
        if kind == "frame":
            hand.note = f"Rendering frame {nums[0]}" + (f" to {nums[-1]}" if len(nums) > 1 else "")
            said = self.blender(hand, "frames", {"out": out, "frames": nums, "name": self.prefix()}, heard, needless)
        else:
            hand.note = f"Rendering part {nums[0] + 1} of {total}"
            info = {"out": out, "part": nums[0], "parts": total, "frame": self.cfg["frame"]}
            said = self.blender(hand, "piece", info, heard, needless)
        if said is None:
            return self.share.give_back(hand.device, tasks)
        got = hand.fetch("out")
        try:
            dest = os.path.join(self.base, "strips") if kind == "strip" else self.folder()
            with self.lock:       # (two may have done the same piece)
                fresh = [t for t in tasks if t not in self.share.done]
                self.bring(got, dest)
                for t in fresh:
                    self.share.finish(hand.device, t)
                    hand.count += 1
                self.save(done=[list(t) for t in self.share.done])
                self.step(len(self.share.done), total)
            for t in set(tasks) - set(fresh):
                self.share.finish(hand.device, t)
        finally:
            shutil.rmtree(got, ignore_errors=True)

    @staticmethod
    def bring(src, dest):
        for top, _, names in os.walk(src):
            to = os.path.join(dest, os.path.relpath(top, src))
            os.makedirs(to, exist_ok=True)
            for n in names:
                shutil.move(os.path.join(top, n), os.path.join(to, n))

    def end(self):
        if any(kind == "strip" for kind, _ in self.share.done):
            self.whole()
        out = self.folder()
        if self.cfg["what"] == "picture":
            files = [f for f in sorted(os.listdir(out)) if os.path.isfile(os.path.join(out, f))]
            self.save(result=os.path.join(out, files[0]) if files else out)
        elif self.cfg["info"]["video"]:
            self.film(out)

    def whole(self):
        """The strips become the picture, on the computer with the most memory."""
        self.say("Putting the picture together…")
        n = self.share.all
        tar = self.tar("strips.tar", [(self.strip(i), f"strips/strip-{i:04d}.exr") for i in range(n)])
        why = None
        for hand in sorted((h for h in self.hands.values() if h.ready and not h.gone), key=lambda h: -h.ram):
            try:
                hand.sh("rm -rf out")
                hand.send(tar)
                arg = {"strips": f"{self.inside}/strips", "out": f"{self.inside}/out", "parts": n, "frame": self.cfg["frame"],
                       "name": self.cfg["name"].replace("/", "_")}
                try:
                    self.blender(hand, "finish", arg)
                    hand.sh("rm -f out/whole.exr")
                except PieceFailed as e:
                    # (compositing that can't be done afterwards: this one renders it in one go)
                    self.warn(f"One computer had to render this picture again as a whole ({e}).")
                    self.blender(hand, "frames", {"out": f"{self.inside}/out", "frames": [self.cfg["frame"]], "name": self.prefix()})
                got = hand.fetch("out")
                self.bring(got, self.folder())
                shutil.rmtree(got, ignore_errors=True)
                return
            except (Lost, WorkerError, PieceFailed) as e:
                why = e
        raise WorkerError(f"The picture couldn't be put together: {why or 'no computer is left'}")

    def film(self, out):
        """The file asks for a film: made from the frames, which stay next to it."""
        self.say("Making the film…")
        frames = sorted(f for f in os.listdir(out) if f.startswith(self.prefix()) and f.endswith(".png"))
        if not frames or not shutil.which("ffmpeg"):
            return self.warn("The film couldn't be made (ffmpeg is missing): here are its frames.")
        os.makedirs(os.path.join(out, "Frames"), exist_ok=True)
        numbered = os.path.join(self.base, "film")
        shutil.rmtree(numbered, ignore_errors=True)
        os.makedirs(numbered)
        for i, f in enumerate(frames):
            os.replace(os.path.join(out, f), os.path.join(out, "Frames", f))
            shutil.copyfile(os.path.join(out, "Frames", f), os.path.join(numbered, f"{i:06d}.png"))
        info, film = self.cfg["info"], os.path.join(out, self.cfg["name"].replace("/", "_") + ".mp4")
        fps = info["fps"] / max(1, info["step"])
        sound = os.path.join(self.base, "sound.flac")
        argv = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-framerate", f"{fps:.6f}", "-i", os.path.join(numbered, "%06d.png")]
        if os.path.exists(sound):
            first = min(n for _, n in self.share.done)
            argv += ["-ss", f"{max(0, first - info['start']) / info['fps']:.4f}", "-i", sound, "-c:a", "aac", "-b:a", "256k", "-shortest"]
        for codec in (["-c:v", "libx264", "-crf", "16", "-preset", "medium"], ["-c:v", "libopenh264", "-b:v", "20M"], ["-c:v", "mpeg4", "-q:v", "2"]):
            r = subprocess.run([*argv, *codec, "-pix_fmt", "yuv420p", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-movflags", "+faststart", film],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
            if r.returncode == 0:
                return self.save(result=film)
        self.warn("The film couldn't be made: " + (r.stderr.strip().splitlines() or ["?"])[-1][:200])


# ---------------------------------------------------------------------- code

NO_MAC = ("No Mac chips in, and Apple only lets a Mac build this. On a Mac with Apple silicon turn on \"Chip in with compute\" in the "
          "Network tab.")


class Build(Job):
    """Building a project. A piece is one of its commands (mostly there's only one)."""
    app = "build"

    def __init__(self, jid):
        super().__init__(jid)
        self.commands = [c for c in self.cfg.get("commands") or []]
        self.spread = bool(self.cfg.get("spread")) and len(self.commands) == 1
        self.versions = bool(self.cfg.get("versions")) and len(self.commands) == 1   # (not split up yet)
        self.wide = self.spread or self.versions or len(self.commands) > 1
        if self.cfg.get("target") in recipes.APPLE:
            self.app = "mac"
        self.key = self.cfg.get("keep") or ""      # the copy that stays in the machine, for a quick next build
        self.head = None          # the computer the build runs on, when the others compile for it
        self.wires = {}           # helper number -> stream to its machine
        self.head_wire = None
        self.wire_lock = threading.Lock()
        self.hosts = {}           # helper number -> cores
        self.log = os.path.join(self.base, "log.txt")
        self.outs = {}
        self.broken = False
        self.parts = []           # a mod's versions, when they're shared out

    def fits(self, place):
        if not super().fits(place) or place.get("arch") != self.arch and self.app != "mac":
            return False
        if self.wide:
            return True
        # (one computer does it all: the one where it gets the most, and the next one if that doesn't work)
        if any(not h.gone for d, h in self.hands.items() if d != place["device"]):
            return False
        others = [p for p in compute.places() if super(Build, self).fits(p) and (p.get("arch") == self.arch or self.app == "mac") and
                  not (p["device"] in self.hands and self.hands[p["device"]].gone)]
        return not others or place["device"] == max(others, key=self.worth)["device"]

    def alone(self):
        if len(self.commands) == 1:
            self.spread = self.versions = self.wide = False

    def worth(self, place):
        """How good a computer is for this build. (One that has built it before only compiles what changed.)"""
        again = 2 if self.key and _kept().get(self.key) == place["device"] else 1
        return self.gets(place) * again / (1 + busy(place["device"], self)), place["device"]

    def gets(self, place):
        """The cores this computer's work would get there."""
        return max(place.get("cores") or 0, place.get("admin_cores") or 0 if self.admin else 0)

    def begin(self):
        own = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine())
        archs = [p.get("arch") for p in compute.places() if super(Build, self).fits(p)]
        self.arch = own if own in archs or not archs else archs[0]   # (code is built for one kind of processor)
        if "android" in (self.cfg.get("tools") or []):
            self.arch = worker.machines.X86                          # (Google has no build tools for others)
        if self.key and any(j.key == self.key for j in list(_running.values()) if j is not self and isinstance(j, Build)):
            self.key = ""     # (the same project twice at once: this one starts from nothing)
        self.pack(self.cfg["path"])
        self.tar("first.tar", [(os.path.join(HERE, n), n) for n in ("collect.py", "tunnel.py", "tools.py", "update.py")])
        self.since = time.time()
        if not self.versions:
            self.share = Share(range(len(self.commands)), again=False)

    def pack(self, folder):
        """The project as it is now, without what a build or a package manager leaves behind."""
        path = os.path.join(self.base, "files.tar")
        if os.path.exists(path):      # (made when it was asked for: it may have changed since)
            return
        if not os.path.exists(folder):
            raise WorkerError("The project isn't there any more.")
        skip = {"node_modules", "target", ".gradle", "__pycache__", ".venv", "build-server-link", "build-windows", "build-arm64", "build-mac"}
        with tarfile.open(path + ".part", "w") as t:
            if os.path.isdir(folder):
                t.add(folder, "project", filter=lambda i: None if os.path.basename(i.name) in skip and i.isdir() or
                      not (i.isreg() or i.isdir() or i.issym() or i.islnk()) else i)
            else:
                t.add(folder, "project/" + os.path.basename(folder))
        os.replace(path + ".part", path)

    def prepare(self, hand):
        hand.send(os.path.join(self.base, "first.tar"))

    def biggest(self, hand):
        """One computer gets the only command: the one with the most cores that is ready within 20 seconds."""
        if self.head:
            return self.head is hand
        with self.wire_lock:
            ready = [h for h in self.hands.values() if h.ready and not h.gone]
            coming = [h for h in self.hands.values() if not h.ready and not h.gone]
            if coming and time.time() - self.since < 20 or not ready:
                return False
            if self.head is None and max(ready, key=lambda h: (h.cores, h.device)) is hand:
                self.head = hand
            return self.head is hand

    def help(self, hand):
        if self.versions:      # (all get ready at the same time, and the first one looks which versions there are)
            self.setup(hand)
            while self.versions:
                with self.wire_lock:
                    if self.head is None or self.head.gone:
                        self.head = hand
                if self.head is hand:
                    self.split(hand)
                    break
                self.check()
                hand.note = "Waiting"
                time.sleep(0.5)
        if self.share.all > 1:
            return super().help(hand)
        try:
            while not self.over():
                self.check()
                if self.head and self.head.gone and self.head is not hand:
                    with self.wire_lock:   # (it went away: another one starts over)
                        if self.head and self.head.gone:
                            self.head = self.head_wire = None
                            self.hosts.clear()
                if self.biggest(hand):
                    return super().help(hand)
                if self.head and self.spread and self.head_wire:
                    self.assist(hand)
                hand.note = "Waiting"
                time.sleep(1)
        finally:
            if self.head is hand:
                wire, self.head_wire = self.head_wire, None
                if wire:
                    _hang_up(wire)

    # -------------------------------------------------------------- the computer that builds
    def setup(self, hand):
        """The code and the tools for it, in a computer's machine."""
        if getattr(hand, "set_up", False):
            return
        hand.note = "Getting the code…"
        hand.sh("rm -rf project out before.json env.sh")
        hand.send(os.path.join(self.base, "files.tar"))
        # a single archive or a folder in it is the project. One that's built again and again has a copy that stays.
        hand.sh("cd project && set -- * && if [ $# = 1 ] && [ -f \"$1\" ]; then case \"$1\" in "
                "*.zip) unzip -q \"$1\" && rm \"$1\";; *.tar|*.tar.*|*.tgz) tar xf \"$1\" && rm \"$1\";; esac; fi\n"
                f"cd {self.inside}/project; set -- *; if [ $# = 1 ] && [ -d \"$1\" ]; then ln -sfn \"project/$1\" ../source; "
                "else ln -sfn project ../source; fi\n" + (f"cd {self.inside}; k=~/kept/{self.key}; mkdir -p $k && touch $k && "
                                                          "python3 update.py project $k/project before.json && ln -sfn $k/project source\n" if self.key else ""))
        if self.key:
            _kept(self.key, hand.device)
        if self.app == "mac":      # (Xcode and Homebrew are there)
            hand.sh(": > env.sh")
            hand.set_up = True
            return
        hand.note = "Getting ready to build…"

        def heard(said, _):
            hand.note = said.get("note") or hand.note
        for tries in range(3):
            code, out = hand.run_(f"SL_KEEP={self.key} SL_PACKAGES={shlex.quote(str(self.cfg.get('packages') or ''))} "
                                  f"python3 tools.py source {shlex.join(self.cfg.get('tools') or [])}", heard)
            if not code or not NETWORK.search(out):
                break
            time.sleep(10)
        if code:
            self.keep_log(re.sub(r"^SL:.*\n", "", out, flags=re.M))
            raise PieceFailed(mistake(out))
        hand.set_up = True

    def split(self, hand):
        """A mod for many versions of Minecraft: each version is a piece, and every computer takes some."""
        projects = []
        if len(self.places_for()) > 1:
            hand.note = "Looking which versions there are…"
            for tries in range(3):
                code, out = hand.run_(". ./env.sh; cd source/ && chmod +x gradlew && ./gradlew -I ~/tools/list.gradle help")
                found = re.search(r"^SL-PROJECTS (.*)$", out, re.M)
                if found or not NETWORK.search(out):
                    break
            projects = found[1].split() if found else []
            if len(projects) < 3 or not all(re.fullmatch(r"[:\w.\-]*:\d+\.\d[\w.\-]*", p) for p in projects):
                projects = []        # (something else: built in one go)
        self.parts = projects
        self.spread = False
        self.head = None if projects else hand
        self.share = Share(range(max(1, len(projects))), again=False)
        self.versions = False

    def at_once(self, hand):
        if not self.parts:
            return 1
        with self.share.cond:
            left = len(self.share.todo)
        helpers = sum(1 for h in self.hands.values() if not h.gone)
        return max(1, min(-(-left // (2 * max(1, helpers))), max(2, hand.cores)))

    def do(self, hand, tasks):
        if self.broken:      # (it doesn't build: nobody has to try again, and the log stays the one that says why)
            raise Stopped()
        self.setup(hand)
        n = tasks[0]
        command = self.commands[n] if not self.parts else \
            "chmod +x gradlew && ./gradlew --configure-on-demand --continue " + " ".join(f"{self.parts[i]}:build" for i in tasks)
        with _picking:
            others = busy(hand.device, self)
        jobs, path, spread = f"$(( ($({'sysctl -n hw.ncpu' if self.app == 'mac' else 'nproc'}) + {others}) / {others + 1} ))", "", self.spread and len(self.places_for()) > 1
        if spread:
            self.connect(hand)
            jobs = str(sum(self.gets(p) for p in self.places_for()) + 2)
            path = "export PATH=/usr/lib/distcc:$PATH DISTCC_FALLBACK=1 DISTCC_IO_TIMEOUT=600\n"
        hand.note = "Building" + (" " + ", ".join(self.parts[i].strip(":") for i in tasks[:3]) + (" and more" if len(tasks) > 3 else "") if self.parts else
                                  f" ({n + 1} of {len(self.commands)})" if len(self.commands) > 1 else "")
        self.say("")
        started = time.time()

        def heard(_, out):
            if not self.broken:
                self.keep_log(out, n)
            p = progress(out)
            if p and self.share.all == 1:
                self.step(p * 0.98, 1)
        first = not getattr(hand, "built", False)
        hand.built = True
        script = (("" if self.key and first else "python3 collect.py before source/ before.json\n") + f"rm -rf out\n. ./env.sh\n{path}export JOBS={jobs}\n"
                  f"export MAKEFLAGS=-j$JOBS\ncd source/ || exit 1\n( {command}\n)\ncode=$?\ncd {self.inside}\n"
                  "[ $code = 0 ] && python3 collect.py after source/ before.json out\nexit $code")
        for tries in range(6):
            code, out = hand.run_(script, heard)
            self.keep_log(out, n)
            if not code or tries == 5 or not NETWORK.search(out):
                break
            hand.note = "A download didn't work: trying again…"
            time.sleep(15 * (tries + 1))
        if code:
            self.broken = True
            raise PieceFailed(f"The build ended with an error: {mistake(out)}")
        got = hand.fetch("out")
        with self.lock:
            Render.bring(got, self.folder())
            shutil.rmtree(got, ignore_errors=True)
        for i in tasks:
            hand.count += 1
            self.share.finish(hand.device, i)
        self.step(len(self.share.done), self.share.all)
        self.save(took=time.time() - started)

    def troubles(self):
        """Code that doesn't build once doesn't build the second time either."""
        with self.share.cond:
            if self.share.failed:
                raise PieceFailed(next(iter(self.share.failed.values()))[0][1])

    def keep_log(self, out, n=0):
        self.outs[n] = out
        store.save_text(self.log, "\n\n".join(self.outs[k] for k in sorted(self.outs)))
        if not self.cfg.get("log"):
            self.save(log=self.log)

    def places_for(self):
        return [p for p in compute.places() if self.fits(p)]

    @property
    def admin(self):
        return compute.is_admin(state.identity()["device"])

    # -------------------------------------------------------------- the others compile for it
    def connect(self, hand):
        """The build machine's end of the tunnel: what comes out goes to the helper it's for."""
        hand.sh("pkill -f '[t]unnel.py head'; mkdir -p ~/.distcc; echo localhost > ~/.distcc/hosts")
        hand.compiler = hand.sh("gcc -dumpfullversion; g++ -dumpfullversion")
        wire = hand.c.pipe(hand.device, hand.mid, f"exec python3 {self.inside}/tunnel.py head {HELPERS} {PORT}")
        self.head_wire = wire

        def pump():
            try:
                f = wire.makefile("rb")
                while head := f.read(10):
                    if len(head) < 10:
                        break
                    size = int.from_bytes(head[6:], "big")
                    data = head + f.read(size)
                    i = int.from_bytes(head[:2], "big")
                    to = self.wires.get(i)
                    try:
                        if to is None:
                            raise OSError
                        to.sendall(data)
                    except OSError:
                        if size:  # (that helper is gone: distcc compiles this one itself)
                            self.to_head(head[:6] + bytes(4))
            except (OSError, ValueError):
                pass
            for w in list(self.wires.values()):
                _hang_up(w)
        threading.Thread(target=pump, daemon=True).start()

    def to_head(self, data):
        with self.wire_lock:
            wire = self.head_wire
            if wire:
                wire.sendall(data)

    def hosts_file(self):
        """Tells the build which helpers there are now. (distcc reads it for every file.)"""
        head = self.head
        if not head or head.gone:
            return
        line = (f"--localslots={max(1, head.cores // 2 if self.hosts else head.cores)} --localslots_cpp={max(4, head.cores * 3)} " +
                " ".join(f"127.0.0.1:{PORT + i}/{n},lzo" for i, n in sorted(self.hosts.items(), key=lambda x: -x[1])) + " localhost")
        head.sh(f"echo {shlex.quote(line)} > ~/.distcc/hosts.new && mv ~/.distcc/hosts.new ~/.distcc/hosts")

    def assist(self, hand):
        """This computer compiles what the build machine sends it, until the build is over."""
        if "-linux-gnu" in str(self.cfg.get("packages")) or "mingw" in str(self.cfg.get("packages")):
            hand.note = "Installing the compiler…"      # (for Windows or ARM: this one compiles for it too)
            hand.sh(f"mkdir -p none; SL_PACKAGES={shlex.quote(' '.join(x for x in self.cfg['packages'].split() if x.startswith(('gcc-', 'g++-'))))} python3 tools.py none")
        version = hand.sh("gcc -dumpfullversion; g++ -dumpfullversion")
        if version != getattr(self.head, "compiler", version):
            raise WorkerError(f"Its compiler is another version than on {self.head.name_}. Delete its \"Renders and compiling\" machine "
                              "(Network tab) and it gets the new one.")
        hand.sh("pkill -x distccd; pkill -f '[t]unnel.py helper'; sleep 0.3; rm -f ~/distccd.log; distccd --daemon --listen 127.0.0.1 --port 3632 --allow 127.0.0.1 "
                f"--enable-tcp-insecure --jobs {hand.cores + 2} --log-file ~/distccd.log --log-level notice")
        i = next(k for k in range(HELPERS) if k not in self.wires)
        head = self.head
        wire = self.wires[i] = hand.c.pipe(hand.device, hand.mid, f"exec python3 {self.inside}/tunnel.py helper 3632")
        self.hosts[i] = hand.cores + 1

        def pump():
            try:
                f = wire.makefile("rb")
                while h := f.read(10):
                    if len(h) < 10:
                        break
                    self.to_head(h + f.read(int.from_bytes(h[6:], "big")))
            except (OSError, ValueError):
                pass
            self.hosts.pop(i, None)
        threading.Thread(target=pump, daemon=True).start()
        try:
            self.hosts_file()
            hand.note = "Compiling for " + head.name_
            before = hand.count
            while not self.over() and self.head is head and not head.gone and i in self.hosts:
                self.check()
                out = hand.sh("grep -c COMPILE_OK ~/distccd.log || true")
                hand.count = before + (int(out) if out.isdigit() else 0)
                for _ in range(5):
                    if self.over():
                        break
                    time.sleep(1)
            out = hand.sh("grep -c COMPILE_OK ~/distccd.log || true")
            hand.count = before + (int(out) if out.isdigit() else 0)
        finally:
            self.hosts.pop(i, None)
            self.wires.pop(i, None)
            _hang_up(wire)
            if not self.over() and self.head is head:
                try:
                    self.hosts_file()
                except (WorkerError, Lost, Stopped):
                    pass

    def end(self):
        out = self.folder()
        files = [os.path.join(t, f) for t, _, names in os.walk(out) for f in names]
        if not files:
            self.warn("The build ended well but made no files.")
        shutil.copyfile(self.log, os.path.join(out, "build log.txt")) if os.path.exists(self.log) else None
        self.save(result=files[0] if len(files) == 1 else out)


def _hang_up(sock):
    for end in (lambda: sock.shutdown(socket.SHUT_RDWR), sock.close):
        try:
            end()
        except OSError:
            pass


# what a build says when a server on the internet was busy or away for a moment
NETWORK = re.compile(r"status code (?:429|50[0234])|HTTP (?:Error )?(?:429|50[0234])|Too Many Requests|Connection (?:reset|timed out|refused by)|Read timed out|"
                     r"connect timed out|Temporary failure (?:in name resolution|resolving)|UnknownHostException|Remote host terminated the handshake|"
                     r"ETIMEDOUT|ECONNRESET|EAI_AGAIN|spurious network error|the download was cut off", re.I)


def mistakes(out):
    """The lines of a build's output that say what's wrong, the first ones first."""
    lines = [x.strip() for x in out.splitlines()]
    sure = [x for x in lines if re.search(r"(?:^|[\s:])(?:fatal )?error(?:\[\w+\]|\s+\w+\d+)?:|^e: |: error |^E: |not found$|No such file|undefined reference|^SyntaxError|cannot find symbol", x, re.I)
            and not re.search(r"^warning|level=warning|0 error", x, re.I)]
    mine = [x[1:].strip() for x in lines if x.startswith("⨯")]      # (electron-builder; the programs it runs say a lot)
    sure = mine or sure
    if not sure and "* What went wrong:" in lines:      # (Gradle)
        i = lines.index("* What went wrong:")
        sure = [" ".join(x for x in lines[i + 1:i + 5] if x and not x.startswith("*"))]
    return sure or [x for x in lines if re.search(r"error|fail", x, re.I)] or [x for x in lines if x][-1:] or ["?"]


def mistake(out):
    """The first one, with its place (Rust says it in the next line)."""
    first = mistakes(out)[0]
    place = re.search(re.escape(first) + r"\s*\n\s*-->\s*(\S+)", out)
    return (re.sub(r"^error:\s*", "", first) + (f" ({place[1]})" if place else ""))[:300]


def progress(out):
    """How far a build says it is (0 to 1), or None: "[ 45%]" (CMake) or "[12/340]" (Ninja)."""
    last = None
    for m in re.finditer(r"^\[\s*(\d+)(?:%|/(\d+))\]", out[-8000:], re.M):
        last = int(m[1]) / (int(m[2]) if m[2] and int(m[2]) else 100)
    return min(1.0, last) if last is not None else None


# ---------------------------------------------------------------------- all jobs of this computer

_jobs = {}
_jobs_lock = threading.Lock()
_worker = {}


def _load():
    """Jobs from before a restart: what wasn't finished goes on."""
    with _jobs_lock:
        if _worker.get("loaded"):
            return
        _worker["loaded"] = True
        for jid in sorted(os.listdir(root())) if os.path.isdir(root()) else []:
            cfg = store.load(os.path.join(root(), jid, "job.json"), {})
            if cfg.get("kind") in ("render", "build"):
                j = _jobs[jid] = (Render if cfg["kind"] == "render" else Build)(jid)
                if cfg.get("state") in ACTIVE:
                    j.save(state="waiting", note="Going on after a restart…")
    _start()


def _start():
    with _jobs_lock:
        if not _worker.get("thread") or not _worker["thread"].is_alive():
            _worker["thread"] = threading.Thread(target=_work, daemon=True)
            _worker["thread"].start()


_running = {}                 # the jobs at work now
_picking = threading.RLock()


def busy(device, but=None):
    """How many builds of other jobs a computer has right now."""
    return sum(1 for j in list(_running.values()) if j is not but and isinstance(j, Build) for d, h in list(j.hands.items())
               if d == device and not h.gone and not h.ended and (not j.wide or j.head is h or j.parts))


def _room():
    """How many builds that need one computer each may run at once: one for every 4 cores."""
    return sum(max(1, p.get("cores", 0) // 4) for p in compute.places() if p.get("work"))


def _work():
    """Starts jobs: one that uses all computers at a time, and as many small builds next to it as there's room for."""
    while True:
        waiting = sorted((j for i, j in list(_jobs.items()) if j.cfg.get("state") == "waiting" and not j.stopping and i not in _running),
                         key=lambda j: j.cfg.get("made", 0))
        for j in waiting:
            now = list(_running.values())
            if j.wide and any(x.wide for x in now) and sum(not x.wide for x in now) < _room():
                j.alone()      # (better on one computer now than on all of them later)
            if j.wide and any(x.wide for x in now) or not j.wide and now and sum(not x.wide for x in now) >= _room():
                continue
            _running[j.id] = j
            threading.Thread(target=_one, args=(j,), daemon=True).start()
        time.sleep(0.5)


def _one(j):
    try:
        j.go()
    finally:
        _running.pop(j.id, None)
        _tidy()


def _tidy(keep=20):
    """Of what the AI had built the last ones stay: nobody would ever remove hundreds."""
    old = sorted((j for j in list(_jobs.values()) if j.cfg.get("by") and j.cfg.get("state") not in ACTIVE and j.id not in _running),
                 key=lambda j: j.cfg.get("ended") or 0)
    for j in old[:-keep]:
        _jobs.pop(j.id, None)
        shutil.rmtree(j.base, ignore_errors=True)


def _kept(key=None, device=None):
    """Which computer has the copy of a project from last time."""
    path = os.path.join(root(), "kept.json")
    with _picking:
        all_ = store.load(path, {})
        if key and all_.get(key) != device:
            all_.pop(key, None)
            all_[key] = device
            store.save(path, dict(list(all_.items())[-200:]))
        return all_


def sync():
    """Called now and then by the service (compute.Keeper)."""
    if os.path.isdir(root()) and not _worker.get("loaded"):
        _load()


def new(d):
    """A job from what the window or the command line asks: {"path", for a .blend: "what": "picture" |
    "animation", "frame" | "first", "last"; for code: "command" (several lines), "each" (every line is a
    build of its own, on its own computer), "packages", "tools", "spread", "target" (one of look()'s "targets"),
    "keep" (true: the machine keeps a copy, so building it again only compiles what changed; or a name for the project
    when its folder isn't always the same), "by" (who asked, when it wasn't the person: the result stays with the job
    then, unless "finished" is true)}."""
    if not state.network():
        raise WorkerError("This computer isn't in a network. Make one or join one first.")
    _load()
    info = look(d.get("path"), d.get("target"))
    jid = os.urandom(4).hex()
    cfg = {"id": jid, "kind": info["kind"], "name": info["name"], "path": info["path"], "state": "waiting", "note": "Waiting for its turn",
           "made": time.time(), "progress": 0}
    base = os.path.join(root(), jid)
    if info["kind"] == "render":
        what = d.get("what") or "picture"
        if what not in ("picture", "animation"):
            raise WorkerError("A picture or an animation?")
        cfg.update(what=what, options={k: int(d[k]) for k in ("frame", "first", "last") if d.get(k) not in (None, "")})
        os.makedirs(base)
        shutil.copyfile(info["path"], os.path.join(base, "file.blend"))   # (it may be saved again meanwhile)
    else:
        command = str(d.get("command") or info["command"]).strip()
        if not command:
            raise WorkerError(info["cannot"] or "How is it built? Type the command.")
        own = command == info["command"].strip()
        if info["target"] in recipes.APPLE and not any("mac" in (p.get("work") or []) for p in compute.places()):
            raise WorkerError(NO_MAC)
        lines = [c.strip() for c in command.splitlines() if c.strip()]
        spread = d.get("spread")
        cfg.update(what=info["what"], commands=lines if d.get("each") else [command],
                   packages=str(info["packages"] if d.get("packages") is None else d["packages"]).replace(",", " "),
                   tools=[str(x) for x in (info["tools"] if d.get("tools") is None else d["tools"])],
                   target=info["target"], versions=own and bool(info.get("versions")), by=str(d.get("by") or "")[:60],
                   keep=hashlib.sha256(f"{info['path'] if d.get('keep') is True else d.get('keep')}|{info['target']}".encode()).hexdigest()[:16]
                   if d.get("keep") and os.path.isdir(info["path"]) else "", finished=bool(d.get("finished")),
                   spread=bool(info["spread"] or command != info["command"] and re.search(r"make|ninja|meson|\bg?cc\b|g\+\+", command))
                   if spread is None else bool(spread))
        os.makedirs(base)
    store.save(os.path.join(base, "job.json"), cfg)
    if cfg["kind"] == "build" and d.get("by"):
        Build(jid).pack(info["path"])      # (whoever asked goes on changing it)
    j = _jobs[jid] = (Render if cfg["kind"] == "render" else Build)(jid)
    _start()
    return j.shown()


def stop(jid):
    j = _find(jid)
    if j.cfg.get("state") == "waiting" and not j.hands:
        j.save(state="stopped", note="", ended=time.time())
    j.stopping = True
    if j.share:
        j.share.close()


def delete(jid):
    """Forgets a job. Its result stays where it is."""
    j = _find(jid)
    if j.cfg.get("state") in ACTIVE:
        raise WorkerError("Stop it first.")
    _jobs.pop(jid, None)
    shutil.rmtree(j.base, ignore_errors=True)


def again(jid):
    """Goes on with a job that was stopped or failed. (Frames that are done stay done.)"""
    j = _find(jid)
    if j.cfg.get("state") in ACTIVE:
        return
    if j.cfg.get("state") == "done":
        j.save(out="", done=[], result="")
    j.save(state="waiting", note="Waiting for its turn", error="", progress=0, warnings=[], ended=None, started=None)
    _jobs[jid] = type(j)(jid)
    _start()


def _find(jid):
    _load()
    if jid not in _jobs:
        raise WorkerError("That job isn't there (any more).")
    return _jobs[jid]


def serve(h, method, path):
    from .daemon import _drain, _send_json
    if path == "/work" and method == "GET":
        _load()
        return _send_json(h, 200, {"jobs": [j.shown() for j in sorted(_jobs.values(), key=lambda j: -j.cfg.get("made", 0))],
                                   "places": compute.places()})
    if path.count("/") == 2 and method == "GET":
        return _send_json(h, 200, _find(path.rsplit("/", 1)[1]).shown())
    if method == "POST":
        d = h.read_json(1 << 20)
        if path == "/work":
            return _send_json(h, 200, new(d))
        if path == "/work/look":
            return _send_json(h, 200, look(d.get("path"), d.get("target")))
        parts = path.split("/")[2:]
        if len(parts) == 2 and parts[1] in ("stop", "delete", "again"):
            {"stop": stop, "delete": delete, "again": again}[parts[1]](parts[0])
            return _send_json(h, 200, {"ok": True})
    _drain(h)
    return h.error(404, "Not here.")
