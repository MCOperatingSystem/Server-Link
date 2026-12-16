# SPDX-License-Identifier: GPL-3.0-or-later
"""A computer in several networks: each network runs its own service (the first network's
service starts the others), and the person at the computer sets how the computer is shared
between them, separately for compute, network speed and NAS space.

The shares are what each network is sure to get when they all want more. What a network
doesn't use goes to the others: a network alone at work gets everything, and when another
one starts needing its share, the busy one is dialled back to its own share.
- Compute: Linux cgroup CPU and disk weights (systemd), so the kernel does exactly that;
  on Windows the process priority (bigger share, higher priority).
- Network speed: files sent into channels. While several networks send, each may send
  its share of what they send together, plus what the others leave unused.
- NAS space: with a total for all networks, each network's NAS may use its share, plus
  what the others don't use; one that's over takes no new files until there's room."""

import json
import os
import shutil
import subprocess
import threading
import time

from .. import osdep, paths, store

KINDS = {"cpu": "Compute (processor and disk)", "net": "Network speed (sending files)", "nas": "NAS space"}
DEFAULT = 50


def _path():
    return os.path.join(paths.state_root(), "shares.json")


def load():
    data = store.load(_path(), {}) or {}
    return data if isinstance(data, dict) else {}


def weight(slot, kind):
    try:
        return max(0.0, float(load().get("weights", {}).get(slot or "first", {}).get(kind, DEFAULT)))
    except (TypeError, ValueError):
        return float(DEFAULT)


def set_weight(slot, kind, value):
    data = load()
    data.setdefault("weights", {}).setdefault(slot or "first", {})[kind] = max(0, min(100, int(value)))
    store.save(_path(), data)


def nas_total_gb():
    try:
        return max(0.0, float(load().get("nas_total_gb") or 0))
    except (TypeError, ValueError):
        return 0.0


def set_nas_total_gb(gb):
    data = load()
    data["nas_total_gb"] = max(0.0, float(gb))
    store.save(_path(), data)


def fractions(kind, slots=None):
    """{slot: its share, 0..1} of this computer's networks."""
    slots = slots if slots is not None else paths.slots()
    w = {s: weight(s, kind) for s in slots}
    total = sum(w.values())
    if total <= 0:
        return {s: 1 / len(slots) for s in slots}
    return {s: v / total for s, v in w.items()}


def name_of(slot):
    net = store.load(os.path.join(paths.slot_folder(slot), "network.json"), {}) or {}
    return ((net.get("plan") or {}).get("network") or {}).get("name") or "A network being set up"


# ---------------------------------------------------------------------- the services

_SYSTEMD = []


def _systemd():
    """Is this computer's systemd user manager there to run the networks with their shares?"""
    if not _SYSTEMD:
        ok = (not osdep.WINDOWS and shutil.which("systemd-run") and shutil.which("systemctl")
              and os.environ.get("XDG_RUNTIME_DIR") and not os.environ.get("SERVER_LINK_NO_SYSTEMD"))
        if ok:
            try:
                r = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True,
                                   timeout=10)
                ok = r.stdout.strip() in ("running", "degraded", "starting")
            except (OSError, subprocess.TimeoutExpired):
                ok = False
        _SYSTEMD.append(bool(ok))
    return _SYSTEMD[0]


def unit(slot):
    return f"server-link-net-{slot}.scope" if slot else "server-link.service"


def cpu_weight(slot):
    """cgroup weight (1..10000, 100 = an ordinary program): the networks together weigh as
    much as that many ordinary programs, split by their shares."""
    f = fractions("cpu")
    return max(1, min(10000, round(100 * len(f) * f.get(slot, 0))))


def running(slot):
    """Is that network's service running on this computer?"""
    lock = osdep.hold_lock(os.path.join(paths.slot_folder(slot), "service.lock"), wait=0)
    if lock is None:
        return True
    lock.close()
    return False


class Supervisor:
    """In the first network's service: keeps the other networks' services running, takes
    away the folders of networks left, and keeps the compute shares applied."""

    def __init__(self):
        self.children = {}
        self.applied = None

    def step(self):
        top = os.path.join(paths.state_root(), "networks")
        if os.path.isdir(top):
            for name in os.listdir(top):
                f = os.path.join(top, name)
                if os.path.exists(os.path.join(f, "removed")) and not running(name):
                    shutil.rmtree(f, ignore_errors=True)
        for slot in paths.slots()[1:]:
            if not running(slot):
                self.start(slot)
        self.apply()

    def start(self, slot):
        argv = osdep.command("--daemon")
        env = dict(os.environ, SERVER_LINK_SLOT=slot)
        kw = {"env": env, "stdin": subprocess.DEVNULL}
        if osdep.WINDOWS:
            kw["creationflags"] = 0x08000000  # (no window)
        elif _systemd():
            w = cpu_weight(slot)
            argv = ["systemd-run", "--user", "--scope", "--collect", "--quiet", f"--unit={unit(slot)}",
                    "-p", f"CPUWeight={w}", "-p", f"IOWeight={w}", "--"] + argv
        try:
            self.children[slot] = subprocess.Popen(argv, **kw)
        except OSError as e:
            print(f"Server Link: can't start the service of another network: {e}", flush=True)
        self.applied = None

    def apply(self):
        slots = paths.slots()
        want = {s: cpu_weight(s) for s in slots}
        if want == self.applied or len(slots) < 2 and self.applied is None:
            return
        self.applied = want
        for s, w in want.items():
            if osdep.WINDOWS:
                pid = store.load(os.path.join(paths.slot_folder(s), "service.json"), {}).get("pid")
                if pid:
                    _win_priority(pid, w / max(want.values()))
            elif _systemd():
                subprocess.run(["systemctl", "--user", "set-property", "--runtime", unit(s),
                                f"CPUWeight={w}", f"IOWeight={w}"], capture_output=True, timeout=20)

    def stop(self):
        for slot in list(self.children):
            p = self.children.pop(slot)
            if p.poll() is None:
                p.terminate()
        for slot in paths.slots()[1:]:  # (also ones started before a restart)
            pid = store.load(os.path.join(paths.slot_folder(slot), "service.json"), {}).get("pid")
            if pid and running(slot):
                try:
                    if osdep.WINDOWS:
                        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=20)
                    else:
                        os.kill(int(pid), 15)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass


def _win_priority(pid, rel):
    """Windows: the biggest share runs normally, smaller ones lower."""
    import ctypes
    cls = 0x20 if rel > 0.66 else 0x4000 if rel > 0.2 else 0x40  # (normal, below normal, idle)
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x0200, False, int(pid))  # (PROCESS_SET_INFORMATION)
    if h:
        k.SetPriorityClass(h, cls)
        k.CloseHandle(h)


def left_behind():
    """In another network's service: True once its network was taken off this computer."""
    s = paths.slot()
    return bool(s) and (not os.path.isdir(paths.state()) or os.path.exists(os.path.join(paths.state(), "removed")))


# ---------------------------------------------------------------------- network speed

class Throttle:
    """Files sent into channels: each network writes how fast it sends; while others send
    too, this one waits to keep to its share (plus what they leave unused)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.window = []  # (time, bytes) of the last 2 seconds
        self.others = ({}, 0.0)
        self.written = 0.0

    def _dir(self):
        return os.path.join(paths.state_root(), "sending")

    def rate(self, now):
        self.window = [(t, n) for t, n in self.window if now - t < 2]
        return sum(n for _, n in self.window) / 2

    def _others(self, now):
        cached, when = self.others
        if now - when < 0.5:
            return cached
        out = {}
        try:
            names = os.listdir(self._dir())
        except OSError:
            names = []
        me = paths.slot() or "first"
        for n in names:
            slot = n[:-5]
            if not n.endswith(".json") or slot == me:
                continue
            try:
                with open(os.path.join(self._dir(), n)) as f:
                    d = json.load(f)
                if now - float(d.get("t", 0)) < 2.5 and float(d.get("rate", 0)) > 0:
                    out["" if slot == "first" else slot] = float(d["rate"])
            except (OSError, ValueError, TypeError):
                pass
        self.others = (out, now)
        return out

    def _write(self, now, rate):
        if now - self.written < 0.5:
            return
        self.written = now
        try:
            os.makedirs(self._dir(), exist_ok=True)
            tmp = os.path.join(self._dir(), f".{paths.slot() or 'first'}.tmp")
            with open(tmp, "w") as f:
                json.dump({"t": now, "rate": rate}, f)
            os.replace(tmp, os.path.join(self._dir(), f"{paths.slot() or 'first'}.json"))
        except OSError:
            pass

    def allowed(self, now):
        """Bytes a second this network may send now (None: as fast as it can)."""
        others = self._others(now)
        if not others:
            return None
        mine = self.rate(now)
        busy = list(others) + [paths.slot()]
        f = fractions("net", busy)
        total = mine + sum(others.values())
        fair = total * f.get(paths.slot(), 0)
        unused = sum(max(0.0, total * f.get(s, 0) - r) for s, r in others.items())
        return max(64 * 1024, 1.1 * (fair + unused))  # (a little more: room to grow into)

    def __call__(self, n):
        if len(paths.slots()) < 2:
            return
        with self.lock:
            now = time.time()
            self.window.append((now, n))
            rate = self.rate(now)
            self._write(now, rate)
            limit = self.allowed(now)
        if limit and rate > limit:
            time.sleep(min(1.0, (rate - limit) * 2 / limit))


THROTTLE = Throttle()


# ---------------------------------------------------------------------- NAS space

def nas_limit_bytes(own_limit):
    """The most this network's NAS may hold here: its own limit, and with a total for all
    networks, its share plus what the others' NAS leave unused."""
    total = nas_total_gb() * 1024 ** 3
    if not total or len(paths.slots()) < 2:
        return own_limit
    f = fractions("nas")
    others = 0.0
    for s in paths.slots():
        if s == paths.slot():
            continue
        used = (store.load(os.path.join(paths.slot_folder(s), "mirror-nas", "usage.json"), {}) or {}).get("used") or 0
        others += max(float(used), total * f.get(s, 0)) if _nas_on(s) else 0.0
    mine = max(int(total * f.get(paths.slot(), 0)), int(total - others))  # (its share is sure)
    return min(own_limit, mine) if own_limit else mine


def _nas_on(slot):
    return bool((store.load(os.path.join(paths.slot_folder(slot), "settings.json"), {}) or {}).get("nas"))


# ---------------------------------------------------------------------- this computer's networks

def new_slot():
    """A folder for one more network on this computer (its service starts in a few seconds)."""
    import secrets
    name = "n" + secrets.token_hex(3)
    os.makedirs(paths.slot_folder(name), exist_ok=True)
    return name


def remove_slot(slot):
    """Takes a network that isn't the first off this computer (after leaving it)."""
    if not slot:
        return
    f = paths.slot_folder(slot)
    if os.path.isdir(f):
        with open(os.path.join(f, "removed"), "w") as fh:
            fh.write(str(time.time()))


def find_slot(text):
    """The slot whose id or network name is that (case ignored), or None."""
    want = (text or "").strip().lower()
    for s in paths.slots():
        if want in (s.lower(), "first" if not s else s.lower()) or name_of(s).lower() == want:
            return s
    return None
