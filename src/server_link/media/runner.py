# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs the ffmpeg jobs of this machine's inside setup (in the background service) and
keeps them running: restarts a job that stops, follows changes to the setup, feeds what
arrives from channels into ffmpeg and sends what ffmpeg makes into channels."""

import collections
import os
import socket
import subprocess
import threading
import time

from .. import osdep, paths, store
from ..node import channels, peers, state
from . import compile as comp

BLOCK = 1 << 16


def _connect(port, alive, timeout=20):
    end = time.time() + timeout
    while alive() and time.time() < end:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=2)
            s.settimeout(None)
            return s
        except OSError:
            time.sleep(0.1)
    return None


class Feed:
    """A channel receiver that pushes what arrives into ffmpeg."""

    def __init__(self, sock):
        self.sock = sock

    def feed(self, block, who):
        self.sock.sendall(block)

    def done(self, who):
        pass


class TextFile:
    """Keeps the last line of text that arrived in a file (for live subtitles)."""

    def __init__(self, path):
        self.path, self.buf = path, b""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        store.save_text(path, "")

    def feed(self, block, who):
        import json
        self.buf += block
        *lines, self.buf = self.buf.split(b"\n")
        for line in lines:
            try:
                text = str(json.loads(line).get("text") or "")
            except (ValueError, AttributeError):
                continue
            store.save_text(self.path, text[-300:])

    def done(self, who):
        pass


class Running:
    def __init__(self, job):
        self.job = job
        self.proc = None
        self.stopping = False
        self.log = collections.deque(maxlen=30)
        self.started = 0
        self.fails = 0
        self.receivers = []  # (cid, receiver)
        self.helpers = []

    def alive(self):
        return not self.stopping and self.proc is not None and self.proc.poll() is None

    def start(self):
        self.started = time.time()
        try:
            self.proc = subprocess.Popen(self.job.argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.PIPE)
        except OSError as e:
            self.log.append(f"Can't start ffmpeg: {e}")
            self.proc = None
            return
        threading.Thread(target=self.read_log, daemon=True).start()
        for port, (what, arg) in self.job.feeds:
            threading.Thread(target=self.feed, args=(port, what, arg), daemon=True).start()
        for port, cid in self.job.sends:
            threading.Thread(target=self.send, args=(port, cid), daemon=True).start()
        for port, w, h, cid, title, _ in self.job.controls:
            try:
                self.helpers.append(subprocess.Popen(osdep.command("--control-window", str(port), str(w), str(h),
                                                                   cid or "-", title), stdin=subprocess.DEVNULL))
            except OSError as e:
                self.log.append(f"Can't open the control window: {e}")
        for port in self.job.players:
            try:
                self.helpers.append(subprocess.Popen(
                    ["ffplay", "-hide_banner", "-loglevel", "error", "-nodisp", "-autoexit", "-fflags", "nobuffer",
                     "-f", "s16le", "-ar", "48000", "-ch_layout", "stereo", "-i", f"tcp://127.0.0.1:{port}"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            except OSError as e:
                self.log.append(f"Can't play the sound: {e}")
        for port, nid in self.job.taps:
            threading.Thread(target=self.tap, args=(port, nid), daemon=True).start()
        for path, cid in self.job.textfiles.items():
            r = TextFile(path)
            if not cid:
                continue  # (the text comes from a node here: the background service writes it)
            channels.HUB.add(cid, r)
            self.receivers.append((cid, r))

    def read_log(self):
        for line in self.proc.stderr:
            self.log.append(line.decode(errors="replace").rstrip())

    def feed(self, port, what, arg):
        sock = _connect(port, self.alive)
        if not sock:
            return
        if what == "flow":
            from ..node import flow
            flow.FLOW.source(arg, sock, self.alive)
            return
        if what == "channel":
            r = Feed(sock)
            channels.HUB.add(arg, r)
            self.receivers.append((arg, r))
            return
        try:
            helper = subprocess.Popen(arg, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError as e:
            self.log.append(f"Can't start {arg[0]}: {e}")
            sock.close()
            return
        self.helpers.append(helper)
        try:
            while self.alive() and (block := helper.stdout.read1(BLOCK)):
                sock.sendall(block)
        except OSError:
            pass
        finally:
            sock.close()

    def tap(self, port, nid):
        sock = _connect(port, self.alive)
        if sock:
            from ..node import flow
            flow.FLOW.tap(nid, sock, self.alive)

    def send(self, port, cid):
        sock = _connect(port, self.alive)
        if not sock:
            return
        remote, retry = None, 0
        try:
            while self.alive():
                block = sock.recv(BLOCK)
                if not block:
                    break
                if remote is None and time.time() >= retry:
                    ch = state.my_channels().get(cid)
                    try:
                        if not ch:
                            raise peers.PeerError("The channel is gone.")
                        remote = peers.open_stream(ch["other"], cid)
                    except peers.PeerError as e:
                        self.log.append(str(e))
                        retry = time.time() + 3
                if remote is not None:
                    try:
                        remote.sendall(block)
                    except OSError:
                        remote.close()
                        remote, retry = None, time.time() + 1
        except OSError:
            pass
        finally:
            sock.close()
            if remote:
                remote.close()

    def stop(self):
        self.stopping = True
        for cid, r in self.receivers:
            channels.HUB.remove(cid, r)
            try:
                r.sock.close()
            except (AttributeError, OSError):
                pass
        for h in self.helpers:
            h.terminate()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Runner:
    def __init__(self):
        self.running = {}  # key -> Running
        self.memo = {}
        self.problems = {}
        self.minute = None

    def sync(self):
        net = state.network()
        mine = state.my_channels(net) if net else {}
        st = state.setup_state()
        problems = {}
        jobs = comp.compile_setup(st["setup"], mine, paths.state(), self.memo, problems)
        want = {j.key(): j for j in jobs}
        for key in list(self.running):
            if key not in want:
                self.running.pop(key).stop()
        now = time.time()
        for key, job in want.items():
            r = self.running.get(key)
            if r is None:
                r = Running(job)
                self.running[key] = r
                r.start()
            elif not r.alive() and not r.stopping:
                wait = min(30, 2 ** min(r.fails, 5))
                if now - r.started > wait:
                    r.fails = r.fails + 1 if now - r.started < 20 else 0
                    r.stop()
                    r = Running(job)
                    r.fails = self.running[key].fails
                    self.running[key] = r
                    r.start()
        for key, r in self.running.items():
            if not r.alive() and r.log:
                for nid in r.job.nodes:
                    problems.setdefault(nid, r.log[-1][:300])
        if problems != self.problems:
            self.problems = problems
            store.save(os.path.join(paths.state(), "media-status.json"), problems)

    def stop(self):
        for r in self.running.values():
            r.stop()
        self.running = {}


def status():
    """{node id: what's wrong} for the window."""
    out = store.load(os.path.join(paths.state(), "flow-status.json"), {})
    out.update(store.load(os.path.join(paths.state(), "media-status.json"), {}))
    return out

