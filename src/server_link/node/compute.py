# SPDX-License-Identifier: GPL-3.0-or-later
"""Chipping in with compute: the person at a computer is asked once whether the network may use
some of its processor, and picks the most it gets (from 2 cores up to half of them). Agents (MCOS
AI) then make whole machines with a desktop on the computers that said yes, work in them, and
people open any of them to watch or take over. Renders and compiling (work.py) are split over all
of them, in machines without a desktop.

Everything runs in virtual machines, with one exception: computers with the server package. Their
admin picks up to 100%, renders run on them directly (in a sandbox, worker.Box) so they can use
the graphics card, and an admin's own work always gets all of a server that chips in, whatever
share the others get.

This computer's own limits, whatever is asked of it: never more cores than its person picked, half
of its memory at most (4 GB a machine), no new machine with less than 25 GB of disk free, everything
off when only 5 GB is left. A machine nobody used for an hour is switched off (its disk stays).

Who gets at a machine: the computer that made it, the computer it runs on, and the network's
admins. Private chats never use any of this (MCOS AI gives those no tools at all).

Between computers (daemon.py hands these to serve(), only for the network's members):
  GET  /compute                   {"on", "cores", "free", "machines": […]}
  POST /compute/new               {"name", "system", "cores"} -> the machine
                                  {"for": "render" | "build" | "mac"} -> the asker's work machine here, switched on,
                                  with all cores and memory that are free
  GET  /compute/ID                the machine
  POST /compute/ID/on | off | delete
  POST /compute/ID/run            {"command", "wait"} -> {"job", "running", "code", "out", "used"}
                                  (used: seconds of processor time so far, to tell a stuck one)
  POST /compute/ID/job            {"job", "wait", "stop"} -> the same
  POST /compute/ID/use            what the mouse or keyboard does (worker.Vm.use)
  GET  /compute/ID/picture        its screen (PNG)
  PUT  /compute/ID/files?path=    a .tar unpacked in that folder
  GET  /compute/ID/files?path=    a file or folder as a .tar
  POST /compute/ID/blender        {"version"} -> {"ready", "note", "program"}: gets that Blender (ask again until ready)
  POST /compute/ID/pipe?command=  (Upgrade: server-link-screen) a command, its input and output as a raw stream
  POST /compute/ID/screen         (Upgrade: server-link-screen) its live screen, mouse and keyboard

For this computer's own programs (the window, MCOS AI) the service answers on 127.0.0.1; the address
and the token are in ~/.config/server-link/compute.json, which only this user can read:
  GET  /places                    {"places": […]} the computers that chip in (at once, asks nobody)
  GET  /machines                  {"places": […], "machines": […]} of the whole network
  POST /machines                  {"name", "system", "cores", "place"}: on the best computer
  …    /on/DEVICE/compute/…       everything above, on that computer
  …    /work…                     renders and compiling over several computers (work.py)"""

import hmac
import http.client
import http.server
import os
import secrets
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.parse

from .. import osdep, paths, store
from ..vm import mac, machines, worker
from ..vm.worker import WorkerError
from . import peers, state

GB = 1024 ** 3
LEAST = 2                    # cores
FRESH = 60                   # seconds what another computer said counts
WORK_IDLE = 900              # seconds without a word from whoever a work machine works for
WORK_REST = 120              # …and after its last job: the next one often comes right away
IDLE = float(os.environ.get("SERVER_LINK_MACHINE_IDLE") or 3600)
MIN_DISK = float(os.environ.get("SERVER_LINK_MACHINE_DISK") or 25)   # GB free for a new machine
LOW_DISK = min(5.0, MIN_DISK / 2)
MAX_WAIT = 50                # seconds one request waits for a command
HANDS = 8                    # seconds after a person's last click or key before an agent goes on


# ---------------------------------------------------------------------- this computer's share

def total_cores():
    return os.cpu_count() or 1


def most():
    """The most cores this computer may give: half of them."""
    return total_cores() // 2


def server():
    """Is this a real server (the server package on the computer itself)? An extra machine on someone's
    computer counts as a server too, but that computer's person decides what it gives."""
    return state.kind() == "server" and not os.environ.get("SERVER_LINK_EXTRA") and not os.environ.get("SERVER_LINK_VM")


BOXED = ("render",)          # what runs on a server itself. (Compiling needs the same compiler everywhere, and packages.)


def native():
    """May work run on this computer itself, and can it?"""
    return server() and worker.box_problem() is None


def percent(cores):
    return round(cores * 100 / total_cores())


def memory():
    """(all, free) in GB."""
    if osdep.MAC:
        return tuple(x / 1024 ** 3 for x in osdep.mac_memory())
    try:
        with open("/proc/meminfo") as f:
            m = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in f)}
        return m["MemTotal"] / 1024 ** 2, m["MemAvailable"] / 1024 ** 2
    except (OSError, KeyError, ValueError):
        return 0.0, 0.0


def ram_each():
    return max(3.0, min(4.0, memory()[0] / 4))


def disk_free():
    path = paths.data()
    while not os.path.isdir(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path).free / GB


def cannot():
    """Why this computer can't chip in (a sentence), or None."""
    if state.kind() == "server" and not server():
        return "This is an extra machine on another computer: that one chips in itself."
    if (problem := mac.missing() if osdep.MAC else worker.missing()) and not native():
        return problem
    if osdep.MAC and memory()[0] < 15:
        return "This Mac has too little memory to build apps for others: it needs 16 GB."
    if (total_cores() if server() else most()) < LEAST:
        return "This computer has too few cores to share: it needs at least 4."
    if memory()[0] < 6.5:
        return "This computer has too little memory to share: it needs 8 GB."
    return None


def role():
    """(chips in?, percent) as the admins set it for this server."""
    net = state.network()
    me = ((net or {}).get("plan", {}).get("members", {}) or {}).get(state.identity()["device"], {})
    roles = me.get("roles") or {}
    try:
        share = max(1, min(100, int(roles.get("compute_share") or 50)))
    except (TypeError, ValueError):
        share = 50
    return bool(roles.get("compute")), share


def is_admin(who):
    return who in state.admins((state.network() or {}).get("plan") or {})


def cores(who=None):
    """The most cores the network may use here now (0: this computer doesn't chip in). An admin's
    work (WHO) gets all of a server."""
    if state.kind() == "server":  # (nobody at its screen: an admin decides)
        on, share = role()
        if not on or not server():
            return 0
        return total_cores() if who and is_admin(who) else max(min(LEAST, total_cores()), total_cores() * share // 100)
    want = state.settings()["compute"] or 0
    try:
        want = int(want)
    except (TypeError, ValueError):
        return 0
    return 0 if want < LEAST else min(want, most())


def allowance():
    """What all machines that are on now may use together."""
    owners = {c.get("owner") for c in all_machines(True).values() if c.get("state") in BUSY}
    return max([cores(), *(cores(o) for o in owners)])


def undecided():
    """Has the person at this computer still to be asked?"""
    return state.kind() == "pc" and state.settings()["compute"] is None and cannot() is None


def decide(n):
    """The person's answer: 0 for no, else the most cores."""
    state.save_settings({"compute": 0 if not n else max(LEAST, min(int(n), most()))})


def set_for(device, on, share=50):
    """An admin has a server chip in (SHARE percent of it), or not."""
    from . import admin

    def fn(plan):
        m = plan["members"][device]
        m["roles"] = dict(m.get("roles") or {}, compute=bool(on), compute_share=int(share))
    admin._change(fn)


# ---------------------------------------------------------------------- the machines on this computer

_lock = threading.RLock()     # every change of a machine.json
_threads = {}                 # id -> the thread that makes or starts it
_used = {}                    # id -> when it was last used
_busy = {}                    # id -> requests in it right now
_resting = set()              # work machines whose jobs are all done: they go off when there's need for the room
_hands = {}                   # id -> when a person last clicked or typed in it
_vms = {}


def vm(mid):
    cfg = config(mid) if mid not in _vms else {}
    return _vms.get(mid) or _vms.setdefault(mid, (worker.Box if cfg.get("native") else mac.MacVm if cfg.get("system") == "mac" else worker.Vm)(worker.folder(mid)))


def config(mid):
    return store.load(os.path.join(worker.folder(mid), "machine.json"), {})


def change(mid, **new):
    with _lock:
        cfg = config(mid)
        if cfg:
            cfg.update(new)
            store.save(os.path.join(worker.folder(mid), "machine.json"), cfg)
        return cfg


def all_machines(every_network=False):
    out = {}
    if os.path.isdir(worker.root()):
        for mid in sorted(os.listdir(worker.root())):
            cfg = config(mid)
            if cfg.get("name") and (every_network or cfg.get("slot", "") == paths.slot()):
                out[mid] = cfg
    return out


BUSY = ("making", "on")       # states in which a machine holds its cores and memory


def in_use():
    """(cores, GB of memory) the machines that are on hold, over all this computer's networks."""
    on = [c for m, c in all_machines(True).items() if c.get("state") in (*BUSY, "stopping") and not rests(m, c)]
    return sum(c.get("cores", LEAST) for c in on), sum(c.get("ram_gb", 4) for c in on)


def rests(mid, cfg):
    return mid in _resting and cfg.get("state") == "on"


def make_room(keep=None):
    """Switches the work machines off that have no work, for one that has. (Not with _lock held.)"""
    with _lock:
        going = [m for m, c in all_machines().items() if m != keep and rests(m, c)]
        for m in going:
            switch_off(m)
    end = time.time() + 25
    while time.time() < end and any(config(m).get("state") == "stopping" for m in going):
        time.sleep(0.1)


def free(who=None):
    return max(0, cores(who) - in_use()[0])


def ram_free(who=None):
    """GB of memory a new machine could get now: half of it all at most (an admin's on a server: 85%)."""
    everything, left = memory()
    left += sum(c.get("ram_gb", 4) for m, c in all_machines().items() if rests(m, c) and not c.get("native"))
    most_ram = everything * (0.85 if server() and who and is_admin(who) else 0.5)
    return min(most_ram - in_use()[1], left - 1)


def full(want=LEAST, who=None):
    """Why no machine with that many cores can be switched on here now, or None."""
    n = cores(who)
    if not n:
        return "This computer doesn't chip in with compute."
    if problem := cannot():
        return problem
    if free(who) < want:
        return f"All {n} cores this computer gives are in use. Switch another machine off first."
    if ram_free(who) < ram_each():
        return "This computer's memory is too full for another machine right now."
    if disk_free() < LOW_DISK:
        return "This computer's disk is almost full."
    return None


def apps():
    """What work.py can have done here. (Blender has no official build for ARM computers.)"""
    if osdep.MAC:
        return ["mac"] if mac.missing() is None else []       # (apps for Mac and iPhone, in a macOS machine)
    vms = worker.missing() is None
    x86 = machines.HOST == machines.X86
    return [a for a, ok in (("render", x86 and (vms or native())), ("build", vms)) if ok]


def describe():
    """What this computer tells the others (in /net/state)."""
    n = cores()
    if not n:
        return {"on": False, "can": server() and cannot() is None, "shares": True}
    more = {"share": role()[1], "admin_cores": total_cores(), "native": native(),
            "gpu": native() and any(not d.startswith("/dev/dri") for d in worker.graphics())} if server() else {}
    return {"on": True, "cores": n, "free": free(), "full": full() or "", "systems": worker.systems() if worker.missing() is None else [],
            "work": apps(), "arch": machines.HOST, **more}


def may(who, cfg):
    """Whether machine WHO gets at an agents' machine here."""
    net = state.network() or {}
    return who in (cfg.get("owner"), state.identity()["device"]) or who in state.admins(net.get("plan") or {})


def shown(mid, cfg=None):
    cfg = cfg or config(mid)
    me = state.identity()["device"]
    return {"id": mid, "place": me, "place_name": peers.name_of(me),
            "hands": time.time() - _hands.get(mid, 0) < HANDS, "width": worker.WIDTH, "height": worker.HEIGHT,
            "system_name": "Directly on the server" if cfg.get("native") else "macOS" if cfg.get("system") == "mac" else worker.SYSTEMS.get(cfg.get("system"), {}).get("name", "Linux"),
            "work": bool(cfg.get("work")), "native": bool(cfg.get("native")),
            "install": worker.SYSTEMS.get(cfg.get("system"), {}).get("install", ""),
            **{k: cfg.get(k) for k in ("name", "system", "cores", "ram_gb", "owner", "state", "note", "made")}}


def new(owner, name="", system="debian", want=0):
    if system not in worker.systems():
        raise WorkerError(f"There's no machine with {system} here. There is: {', '.join(worker.systems())}.")
    make_room()
    with _lock:
        if problem := worker.missing():
            raise WorkerError(problem)
        n = max(LEAST, min(int(want or 4), cores(owner) or LEAST))
        n = max(LEAST, min(n, free(owner)))
        if problem := full(n, owner):
            raise WorkerError(problem)
        if disk_free() < MIN_DISK:
            raise WorkerError(f"This computer has less than {MIN_DISK:.0f} GB of disk free, too little for another machine.")
        mid = secrets.token_hex(4)
        os.makedirs(worker.folder(mid))
        name = " ".join(str(name or "").split())[:60] or f"{worker.SYSTEMS[system]['name']} machine"
        store.save(os.path.join(worker.folder(mid), "machine.json"), {
            "name": name, "system": system, "cores": n, "ram_gb": ram_each(), "owner": owner, "slot": paths.slot(),
            "state": "making", "note": "Starting…", "made": time.time()})
        _run(mid)
    return mid


def work_machine(owner, app):
    """OWNER's machine here for renders or compiling: made the first time, then used again. It gets
    everything that's free. Renders on a server run on the computer itself."""
    box = app in BOXED and native()
    make_room(next((m for m, c in all_machines().items() if c.get("work") and c.get("owner") == owner and
                    bool(c.get("native")) == box and c.get("state") in BUSY), None))
    with _lock:
        if app not in apps():
            raise WorkerError("This computer can't do that kind of work." if cores(owner) else full(who=owner))
        mine = {m: c for m, c in all_machines().items() if c.get("work") and c.get("owner") == owner and bool(c.get("native")) == box}
        for mid, cfg in mine.items():
            if cfg.get("state") in BUSY:
                _resting.discard(mid)
                return mid
            if cfg.get("state") == "off":
                switch_on(mid)
                return mid
        if mine:
            raise WorkerError("The work machine is just being switched off. Try again.")
        if problem := full(who=owner):
            raise WorkerError(problem)
        if disk_free() < MIN_DISK:
            raise WorkerError(f"This computer has less than {MIN_DISK:.0f} GB of disk free, too little for another machine.")
        mid = secrets.token_hex(4)
        os.makedirs(worker.folder(mid))
        store.save(os.path.join(worker.folder(mid), "machine.json"), {
            "name": "Mac and iPhone apps" if app == "mac" else "Renders and compiling" if not box else "Renders", "system": "mac" if app == "mac" else "work", "work": True, "native": box,
            "cores": free(owner), "ram_gb": work_ram(owner), "owner": owner, "slot": paths.slot(),
            "state": "making", "note": "Starting…", "made": time.time()})
        _run(mid)
    return mid


def work_ram(owner):
    return max(ram_each(), int(ram_free(owner) * 4) / 4)


def _run(mid):
    """Makes (if it's new) and starts a machine, in the background."""
    t = threading.Thread(target=_make, args=(mid,), daemon=True)
    _threads[mid] = t
    t.start()


def _make(mid):
    cfg, m = config(mid), vm(mid)

    def note(text):
        change(mid, note=text)

    def wanted():
        if config(mid).get("state") != "making":
            raise WorkerError("It was switched off.")
    try:
        worker.limit(allowance() or LEAST)
        if cfg.get("system") == "mac":
            m.make(lambda text: (note(text), wanted()))
        elif not cfg.get("native") and not os.path.exists(m.p("disk.qcow2")):
            worker.ready_system(cfg["system"], cfg["cores"], cfg["ram_gb"], lambda text: (note(text), wanted()))
            worker.new_disk(cfg["system"], m)
        wanted()
        note("Starting…")
        m.start(cfg["cores"], cfg["ram_gb"])
        m.wait_ssh(180)
        if not cfg.get("work"):
            note("Waiting for its desktop…")
            m.wait_ssh(180, "pgrep -x plasmashell >/dev/null")
        m.ssh("mkdir -p ~/.jobs " + worker.WORK)
        wanted()
        _used[mid] = time.time()
        change(mid, state="on", note="")
    except Exception as e:  # noqa: BLE001 - shown on its card
        m.kill()
        if config(mid).get("state") == "making":
            change(mid, state="off", note=str(e) if isinstance(e, WorkerError) else f"It couldn't start: {e}")


def switch_on(mid):
    with _lock:
        cfg = config(mid)
        if cfg.get("state") in BUSY:
            return
        _resting.discard(mid)
        who = cfg.get("owner")
        n = free(who) if cfg.get("work") else max(LEAST, min(cfg.get("cores", LEAST), free(who)))
        if problem := full(max(LEAST, n), who):
            raise WorkerError(problem)
        change(mid, state="making", note="Starting…", cores=n, **({"ram_gb": work_ram(who)} if cfg.get("work") else {}))
        _run(mid)


def switch_off(mid, why=""):
    with _lock:
        if config(mid).get("state") == "off":
            return
        change(mid, state="stopping", note="Switching off…")

    def run():
        vm(mid).stop()
        t = _threads.get(mid)
        if t and t is not threading.current_thread():
            t.join(200)
        change(mid, state="off", note=why)
    threading.Thread(target=run, daemon=True).start()


def delete(mid):
    change(mid, state="stopping", note="Deleting…")

    def run():
        vm(mid).kill()
        t = _threads.pop(mid, None)
        if t:
            t.join(200)
        vm(mid).kill()
        if hasattr(vm(mid), "remove"):
            vm(mid).remove()
        shutil.rmtree(worker.folder(mid), ignore_errors=True)
        _vms.pop(mid, None)
    threading.Thread(target=run, daemon=True).start()


class Keeper:
    """In the background service: keeps to this computer's limits, and tells its own programs where
    the network's machines are."""

    def __init__(self):
        self.local = self.applied = None
        self.asked = False
        for mid, cfg in all_machines().items():  # (left from before: what still runs is kept)
            if vm(mid).running() and cfg.get("state") == "on":
                _used[mid] = time.time()
            elif cfg.get("state") != "off":
                threading.Thread(target=self.tidy, args=(mid,), daemon=True).start()

    @staticmethod
    def tidy(mid):
        vm(mid).kill()
        change(mid, state="off", note="")

    def sync(self):
        net = state.network()
        if not net:
            for mid, cfg in all_machines().items():
                if cfg.get("state") in BUSY:
                    switch_off(mid, "This computer left the network.")
            return self.stop()
        if self.local is None:
            self.local = LocalServer(("127.0.0.1", 0), LocalHandler)
            threading.Thread(target=self.local.serve_forever, daemon=True).start()
        link = {"by": "server-link", "host": f"127.0.0.1:{self.local.server_address[1]}", "token": state.local_token(),
                "network": net["plan"]["network"]["name"]}
        if store.load(link_path(), {}) != link:
            store.save(link_path(), link, private=True)
        self.ask_once()
        from . import work
        work.sync()
        n = cores()
        on = {m: c for m, c in all_machines().items() if c.get("state") == "on"}
        most_now = allowance()
        if on and n and most_now != self.applied:
            worker.limit(most_now)
            self.applied = most_now
        low = bool(on) and disk_free() < LOW_DISK
        for mid in on:
            if not vm(mid).running():
                change(mid, state="off", note="It switched itself off.")
            elif not n:
                switch_off(mid, "This computer doesn't chip in any more.")
            elif low:
                switch_off(mid, "Switched off: this computer's disk is almost full.")
            elif not _busy.get(mid) and time.time() - _used.setdefault(mid, time.time()) > (
                    min(IDLE, WORK_REST if mid in _resting else WORK_IDLE) if on[mid].get("work") else IDLE):
                switch_off(mid, "Switched off: nobody used it for a while. Its files are still there.")

    def ask_once(self):
        """A computer that was in the network before there was this question: a notification, once."""
        mark = os.path.join(paths.state(), "compute-asked")
        if self.asked or os.path.exists(mark):
            return
        self.asked = True
        if undecided():
            store.save_text(mark, "")
            osdep.notify("Server Link: chip in with compute?",
                         "AI agents, renders and compiling in your network could use a part of this computer. Open Server Link to say yes or no.")

    def stop(self):
        if self.local:
            self.local.shutdown()
            self.local.server_close()
            self.local = None
        if store.load(link_path(), {}).get("token") == state.local_token():
            try:
                os.remove(link_path())
            except OSError:
                pass


# ---------------------------------------------------------------------- answering the other computers

class using:
    """While something happens in a machine it isn't idle."""

    def __init__(self, mid):
        self.mid = mid

    def __enter__(self):
        with _lock:
            _busy[self.mid] = _busy.get(self.mid, 0) + 1

    def __exit__(self, *_):
        with _lock:
            _busy[self.mid] -= 1
            _used[self.mid] = time.time()


def serve(h, method, path, who):
    """Answers /compute… for the network's machine WHO (h: a request handler)."""
    from .daemon import _drain, _send_json
    try:
        if path == "/compute" and method == "GET":
            return _send_json(h, 200, dict(describe(), machines=[shown(m, c) for m, c in all_machines().items()
                                                                 if may(who, c)]))
        if path == "/compute/new" and method == "POST":
            d = h.read_json()
            if d.get("for"):
                return _send_json(h, 200, shown(work_machine(who, str(d["for"]))))
            return _send_json(h, 200, shown(new(who, d.get("name"), str(d.get("system") or "debian"), d.get("cores"))))
        parts = path.split("/")[2:]
        mid, what = parts[0], "/".join(parts[1:])
        cfg = config(mid) if mid.isalnum() else {}
        if not cfg or cfg.get("slot", "") != paths.slot() or not may(who, cfg):
            _drain(h)
            return h.error(404, "That machine isn't there (any more).")
        if not what and method == "GET":
            return _send_json(h, 200, shown(mid, cfg))
        if what in ("on", "off", "delete") and method == "POST":
            _drain(h)
            if what == "on":
                make_room(mid)
            {"on": switch_on, "off": switch_off, "delete": delete}[what](mid)
            return _send_json(h, 200, {"ok": True})
        if what == "rest" and method == "POST":     # (a work machine without work)
            _drain(h)
            _resting.add(mid)
            return _send_json(h, 200, {"ok": True})
        if cfg.get("state") != "on":
            _drain(h)
            return h.error(409, "That machine isn't on." if cfg.get("state") == "off" else
                           f"That machine isn't ready yet. {cfg.get('note') or ''}".strip())
        with using(mid):
            return _inside(h, method, what, mid)
    except (WorkerError, ValueError, TypeError) as e:
        _drain(h)
        return h.error(400, str(e))
    except (OSError, subprocess.SubprocessError) as e:
        _drain(h)
        return h.error(500, f"That didn't work on {peers.name_of(state.identity()['device'])}: {e}")


def _inside(h, method, what, mid):
    from .daemon import _drain, _send_json
    m = vm(mid)
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query)
    if what == "run" and method == "POST":
        d = h.read_json(4 << 20)
        if not str(d.get("command") or "").strip():
            raise WorkerError("Which command?")
        return _send_json(h, 200, m.job(m.job_start(str(d["command"])), _wait(d)))
    if what == "job" and method == "POST":
        d = h.read_json()
        if d.get("stop"):
            m.job_stop(str(d.get("job")))
        return _send_json(h, 200, m.job(str(d.get("job")), 1 if d.get("stop") else _wait(d)))
    if what == "use" and method == "POST":
        d = h.read_json()
        if time.time() - _hands.get(mid, 0) < HANDS:
            return h.error(409, "A person is using this machine's mouse and keyboard right now. Wait a little, then look "
                                "at the screen again before you go on.")
        m.use(d)
        return _send_json(h, 200, {"ok": True})
    if what == "picture" and method == "GET":
        png = m.picture()
        h.send_response(200)
        h.send_header("Content-Type", "image/png")
        h.send_header("Content-Length", str(len(png)))
        h.end_headers()
        h.wfile.write(png)
        return None
    if what == "files" and method in ("GET", "PUT"):
        where = (q.get("path") or [""])[0]
        with tempfile.NamedTemporaryFile(dir=m.base, prefix="files-") as f:
            if method == "PUT":
                left = int(h.headers.get("Content-Length") or -1)
                if left < 0 or left / GB > disk_free() - LOW_DISK:
                    raise WorkerError("Those files are too big for the disk there.")
                h._drained = True
                while left:
                    block = h.rfile.read(min(left, 1 << 20))
                    if not block:
                        raise WorkerError("The files didn't arrive whole. Try again.")
                    f.write(block)
                    left -= len(block)
                f.flush()
                m.put(f.name, where)
                return _send_json(h, 200, {"ok": True})
            m.get(where, f.name)
            h.send_response(200)
            h.send_header("Content-Type", "application/x-tar")
            h.send_header("Content-Length", str(os.path.getsize(f.name)))
            h.end_headers()
            with open(f.name, "rb") as r:
                shutil.copyfileobj(r, h.wfile, 1 << 20)
            return None
    if what == "blender" and method == "POST":
        return _send_json(h, 200, blender(mid, str(h.read_json().get("version") or "")))
    if what == "pipe" and method == "POST":
        _drain(h)
        ours, theirs = socket.socketpair()
        with theirs:
            p = subprocess.Popen(m.ssh_argv((q.get("command") or ["true"])[0]), stdin=theirs, stdout=theirs, stderr=subprocess.DEVNULL)
        _upgrade(h)
        from .ai import _pipe
        try:
            _pipe(h.rfile, h.connection, ours)
        finally:
            p.kill()
            p.wait()
        return None
    if what == "screen" and method == "POST":
        _drain(h)
        out = socket.socket(socket.AF_UNIX)
        try:
            out.connect(m.p("vnc.sock"))
        except OSError:
            out.close()
            return h.error(409, "That machine has no screen right now.")
        _upgrade(h)
        from .ai import _pipe
        _pipe(Hands(h.rfile, mid), h.connection, out)
        return None
    _drain(h)
    return h.error(404, "Not here.")


_blender = {}   # (machine, version) -> {"ready", "note", "program", "error"}


def blender(mid, version):
    with _lock:
        got = _blender.get((mid, version))
        if not got or got.get("error"):
            if got:
                del _blender[mid, version]
                raise WorkerError(got["error"])
            got = _blender[mid, version] = {"ready": False, "note": f"Getting Blender {version}…", "program": ""}

            def run():
                try:
                    got["program"] = worker.give_blender(vm(mid), version, lambda text: got.update(note=text))
                    got.update(ready=True, note="")
                except Exception as e:  # noqa: BLE001 - told to whoever asks next
                    got["error"] = str(e)
            threading.Thread(target=run, daemon=True).start()
        return {k: got[k] for k in ("ready", "note", "program")}


def _wait(d):
    return max(0, min(MAX_WAIT, int(d.get("wait") or 0)))


def _upgrade(h):
    h.send_response(101)
    h.send_header("Upgrade", "server-link-screen")
    h.send_header("Connection", "Upgrade")
    h.end_headers()
    h.wfile.flush()
    h.close_connection = True
    h.connection.settimeout(None)


class Hands:
    """What a person's window sends to a machine's screen, read on its way: a click or a key means
    the person has the mouse and keyboard now, and the agent waits. (Looking and moving the
    mouse over the window don't count.)"""

    SIZES = {0: 20, 3: 10, 4: 8, 5: 6}

    def __init__(self, rfile, mid):
        self.rfile, self.mid = rfile, mid
        self.buf, self.start, self.lost = b"", 14, False  # (first its version, security and "shared": 12 + 1 + 1)

    def read1(self, n):
        block = self.rfile.read1(n)
        if not self.lost:
            self.look(block)
        return block

    def look(self, block):
        self.buf += block
        if self.start:
            if len(self.buf) < self.start:
                return
            self.buf, self.start = self.buf[self.start:], 0
        while self.buf:
            kind = self.buf[0]
            if kind == 2:
                if len(self.buf) < 4:
                    return
                size = 4 + 4 * int.from_bytes(self.buf[2:4], "big")
            elif kind == 6:
                if len(self.buf) < 8:
                    return
                size = 8 + int.from_bytes(self.buf[4:8], "big")
            elif kind in self.SIZES:
                size = self.SIZES[kind]
            else:
                self.lost = True  # (not our window: every byte counts as a person)
                _hands[self.mid] = time.time()
                return
            if len(self.buf) < size:
                return
            if kind == 4 or kind == 5 and self.buf[1]:
                _hands[self.mid] = time.time()
            self.buf = self.buf[size:]


# ---------------------------------------------------------------------- the network's computers that chip in

def _seen_path():
    return os.path.join(paths.state(), "compute-peers.json")


def seen(device, info):
    data = store.load(_seen_path(), {})
    on = isinstance(info, dict) and bool(info.get("on"))
    if on or device in data:
        data[device] = dict(info, t=time.time()) if on else {"on": False, "t": time.time()}
        store.save(_seen_path(), data)


def places():
    """[{"device", "name", "cores", "free", "full", "systems", "here"}] of the computers that chip in."""
    net = state.network()
    if not net:
        return []
    me = state.identity()["device"]
    all_ = {d: v for d, v in store.load(_seen_path(), {}).items()
            if v.get("on") and d in net["plan"]["members"] and time.time() - v.get("t", 0) < FRESH}
    all_[me] = describe()
    return [{"device": d, "name": peers.name_of(d), "here": d == me,
             **{k: v.get(k) for k in ("cores", "free", "full", "systems", "work", "arch", "share", "admin_cores", "native", "gpu")}} for d, v in all_.items() if v.get("on")]


def network_machines():
    """Every machine of the network this computer may get at."""
    me = state.identity()["device"]
    out = {me: [shown(m, c) for m, c in all_machines().items() if may(me, c)]}

    def ask(d):
        try:
            got = peers.call(d, "GET", "/compute", timeout=5)
            out[d] = [dict(m, place=d, place_name=peers.name_of(d)) for m in got.get("machines") or [] if isinstance(m, dict)]
        except peers.PeerError:
            pass
    # (also computers that stopped chipping in: their switched-off machines are still there)
    net = state.network() or {"plan": {"members": {}}}
    asked = [d for d in store.load(_seen_path(), {}) if d != me and d in net["plan"]["members"]
             and d in peers.found(max_age=600)]
    threads = [threading.Thread(target=ask, args=(d,), daemon=True) for d in asked]
    for t in threads:
        t.start()
    for t in threads:
        t.join(8)
    return [m for d in list(out) for m in out[d]]


def new_somewhere(name="", system="debian", want=0, place=None):
    """A new machine on the computer with the most free cores."""
    here = [p for p in places() if (not place or place in (p["device"], p["name"])) and system in (p["systems"] or [])]
    if not here:
        raise WorkerError("No computer in the network chips in with compute" + (" for that" if places() else "") + ". On a "
                          "computer that should: open Server Link, and under Network turn on \"Chip in with compute\".")
    why = None
    me = state.identity()["device"]
    # (one that was full a moment ago may have room again: it says so itself)
    for p in sorted(here, key=lambda p: (bool(p["full"]), -p["free"])):
        try:
            if p["device"] == me:
                return shown(new(me, name, system, want))
            return dict(peers.call(p["device"], "POST", "/compute/new", {"name": name, "system": system, "cores": want}, timeout=45),
                        place=p["device"], place_name=p["name"])
        except (peers.PeerError, WorkerError) as e:
            why = e
    raise WorkerError(str(why))


# ---------------------------------------------------------------------- this computer's own programs

def link_path():
    return os.path.join(paths.config(), f"compute-{paths.slot()}.json" if paths.slot() else "compute.json")


class LocalServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):  # (without asking for this computer's full name: slow on a Mac, see daemon.Server)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "", self.server_address[1]

    def handle_error(self, request, client_address):
        pass


class LocalHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *a):
        pass

    def __getattr__(self, name):
        if name.startswith("do_"):
            return lambda: self.answer(name[3:])
        raise AttributeError(name)

    def error(self, code, text):
        from .daemon import _drain, _send_json
        _drain(self)
        _send_json(self, code, {"error": text})

    def read_json(self, limit=262144):
        from .daemon import Handler
        return Handler.read_json(self, limit)

    def answer(self, method):
        from .daemon import _send_json
        self._drained = False
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        path = self.path.split("?", 1)[0]
        try:
            if not hmac.compare_digest(token.encode(), state.local_token().encode()):
                self.close_connection = True
                return self.error(401, "Wrong or missing token.")
            if path == "/places" and method == "GET":
                return _send_json(self, 200, {"places": places()})
            if path == "/machines" and method == "GET":
                return _send_json(self, 200, {"places": places(), "machines": network_machines()})
            if path == "/machines" and method == "POST":
                d = self.read_json()
                return _send_json(self, 200, new_somewhere(d.get("name"), str(d.get("system") or "debian"),
                                                           d.get("cores"), d.get("place")))
            if path == "/work" or path.startswith("/work/"):
                from . import work
                return work.serve(self, method, path)
            if path.startswith("/on/"):
                device, _, rest = path[4:].partition("/")
                if not (rest == "compute" or rest.startswith("compute/")):
                    return self.error(404, "Not here.")
                if device == state.identity()["device"]:
                    return serve(self, method, "/" + rest, device)
                return self.pass_on(device, method, self.path[4 + len(device):])
            return self.error(404, "Not here.")
        except (WorkerError, peers.PeerError) as e:
            return self.error(409, str(e))
        except (ValueError, TypeError) as e:
            return self.error(400, str(e))
        except OSError:
            self.close_connection = True

    def pass_on(self, device, method, path):
        """The same request on another computer, both ways as it comes."""
        if self.headers.get("Upgrade"):
            sock = open_screen(device, path)
            _upgrade(self)
            from .ai import _pipe
            return _pipe(self.rfile, self.connection, sock, together=True)   # (else the other computer never hears that this end is gone)
        size = int(self.headers.get("Content-Length") or 0)
        self._drained = True
        body = _Body(self.rfile, size) if size else None
        conn, r = peers.open_request(device, method, path, body, {"Content-Length": str(size)} if size else None,
                                     timeout=3600 if "/files" in path else MAX_WAIT + 60, bulk="/files" in path)
        try:
            self.send_response(r.status)
            for k in ("Content-Type", "Content-Length"):
                if r.getheader(k):
                    self.send_header(k, r.getheader(k))
            self.end_headers()
            shutil.copyfileobj(r, self.wfile, 1 << 20)
        finally:
            conn.close()


class _Body:
    """The first SIZE bytes of a stream, as a file to send."""

    def __init__(self, f, size):
        self.f, self.left = f, size

    def read(self, n=-1):
        block = self.f.read(min(self.left, n if n and n > 0 else self.left))
        self.left -= len(block)
        return block


def open_screen(device, path):
    """A raw encrypted stream to the live screen of a machine on DEVICE."""
    last = None
    for host, port in peers.targets(device):
        conn = peers.Connection(host, port, peers._context(), expect=device, timeout=15)
        try:
            conn.connect()
            sock = conn.sock
            sock.sendall(f"POST {path} HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-screen\r\n"
                         f"Connection: Upgrade\r\nContent-Length: 0\r\n\r\n".encode())
            r = http.client.HTTPResponse(sock)
            r.begin()
            if r.status != 101:
                raise peers.PeerError(peers._error_text(r.read(), "That machine's screen can't be shown."))
            sock.settimeout(None)
            conn.sock = None
            return sock
        except peers.PeerError:
            conn.close()
            raise
        except (OSError, http.client.HTTPException) as e:
            last = e
            conn.close()
    raise peers.PeerError(f"{peers.name_of(device)} can't be reached right now.") from last


# ---------------------------------------------------------------------- for the window (any program of this user)

class Client:
    """The network's machines, through this computer's service."""

    def __init__(self):
        link = store.load(link_path(), {})
        if not link:
            raise WorkerError("Server Link's background service isn't ready yet.")
        self.host, self.token = link["host"], link["token"]

    def request(self, method, path, body=None, headers=None, timeout=120):
        conn = http.client.HTTPConnection(self.host, timeout=timeout)
        try:
            conn.request(method, path, body, {"Authorization": f"Bearer {self.token}", **(headers or {})})
            r = conn.getresponse()
        except OSError as e:
            conn.close()
            raise WorkerError("Server Link's background service doesn't answer.") from e
        if r.status >= 400:
            raw = r.read()
            conn.close()
            raise WorkerError(peers._error_text(raw, "That didn't work."))
        return conn, r

    def call(self, method, path, data=None, timeout=120):
        import json
        conn, r = self.request(method, path, None if data is None else json.dumps(data).encode(), timeout=timeout)
        try:
            return json.loads(r.read() or b"{}")
        finally:
            conn.close()

    def screen(self, place, mid):
        """The live screen as a raw stream (VNC)."""
        return self.stream(f"/on/{place}/compute/{mid}/screen", "Its screen can't be shown right now.")

    def pipe(self, place, mid, command):
        """A command in a machine, as a raw stream to its input and from its output."""
        return self.stream(f"/on/{place}/compute/{mid}/pipe?" + urllib.parse.urlencode({"command": command}),
                           "That command couldn't be started.")

    def stream(self, path, problem):
        s = socket.create_connection(self.host.rsplit(":", 1), timeout=30)
        s.sendall(f"POST {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {self.token}\r\n"
                  "Upgrade: server-link-screen\r\nConnection: Upgrade\r\nContent-Length: 0\r\n\r\n".encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            c = s.recv(1)
            if not c:
                break
            head += c
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            s.close()
            raise WorkerError(problem)
        s.settimeout(None)
        return s

    def put(self, place, mid, files, dest):
        """Copies files and folders from this computer into a machine's folder."""
        import tarfile
        with tempfile.TemporaryFile() as f:
            with tarfile.open(fileobj=f, mode="w") as tar:
                for p in files:
                    tar.add(p, arcname=os.path.basename(os.path.abspath(p)))
            size = f.tell()
            f.seek(0)
            conn, r = self.request("PUT", f"/on/{place}/compute/{mid}/files?" + urllib.parse.urlencode({"path": dest}), f,
                                   {"Content-Length": str(size)}, timeout=3600)
            r.read()
            conn.close()

    def get(self, place, mid, path, folder):
        """Copies a file or folder out of a machine into FOLDER here. Returns where it is."""
        import tarfile
        conn, r = self.request("GET", f"/on/{place}/compute/{mid}/files?" + urllib.parse.urlencode({"path": path}), timeout=3600)
        try:
            os.makedirs(folder, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=folder, prefix=".server-link-") as tmp:
                with tarfile.open(fileobj=r, mode="r|") as tar:
                    tar.extractall(tmp, filter="data")
                got = os.listdir(tmp)
                if not got:
                    raise WorkerError("Nothing arrived.")
                name, ext = os.path.splitext(got[0])
                dest, n = os.path.join(folder, got[0]), 2
                while os.path.lexists(dest):
                    dest, n = os.path.join(folder, f"{name} ({n}){ext}"), n + 1
                os.rename(os.path.join(tmp, got[0]), dest)
            return dest
        except tarfile.TarError as e:
            raise WorkerError(f"The files couldn't be copied: {e}") from e
        finally:
            conn.close()
