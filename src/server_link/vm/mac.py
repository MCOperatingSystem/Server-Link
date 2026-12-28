# SPDX-License-Identifier: GPL-3.0-or-later
"""A Mac that chips in builds apps for Mac and iPhone: in a macOS machine of its own (Apple's virtualization
through tart, tart.run), never on the Mac itself. Only Apple silicon can run those.

What's needed, once, in Terminal (setup() says it): tart, and softnet, which only lets the machine reach the
internet and not the home network. Without softnet there's no machine at all. The machine with Xcode is
downloaded by tart the first time. Commands go in through tart's own agent, not over the network.
NOBODY HAS TRIED THIS ON A REAL MAC: tests/test_work.py only tries it with a stand-in for tart."""

import json
import os
import shutil
import stat
import subprocess
import time

from .. import osdep, store
from . import machines
from .worker import USER, Vm, WorkerError

IMAGE = os.environ.get("SERVER_LINK_MAC_IMAGE") or "ghcr.io/cirruslabs/macos-tahoe-xcode:latest"
BASE = "server-link-xcode"
ROOM = 130                 # GB that have to be free before macOS and Xcode are downloaded
PATHS = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
INSTALL = ("brew trust openai/tools; brew install openai/tools/tart openai/tools/softnet && "
           "sudo chown root:wheel $(realpath $(which softnet)) && sudo chmod u+s $(realpath $(which softnet))")


def tool(name):
    return shutil.which(name, path=PATHS)


def tart(*args, timeout=60, **more):
    exe = tool("tart")
    if not exe:
        raise WorkerError("tart isn't installed on this Mac.")
    try:
        return subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, env=dict(os.environ, PATH=PATHS), **more)
    except subprocess.TimeoutExpired:
        raise WorkerError("The Mac's machine didn't answer in time.") from None


def version():
    import platform
    try:
        return int(platform.mac_ver()[0].split(".")[0])
    except ValueError:
        return 0


def missing():
    """What this Mac lacks to build apps for others (one plain sentence), or None."""
    if not osdep.MAC:
        return "Only a Mac can build apps for Mac and iPhone."
    if machines.HOST != machines.ARM:
        return "This Mac has an Intel processor: only Macs with Apple silicon can run the machines that build apps."
    if version() < 26:
        return "This Mac needs macOS 26 or newer to build apps for others."
    if not tool("tart") or not tool("softnet"):
        return f"To build apps for Mac and iPhone here, run this in Terminal once (it needs Homebrew, brew.sh): {INSTALL}"
    st = os.stat(os.path.realpath(tool("softnet")))
    if st.st_uid != 0 or not st.st_mode & stat.S_ISUID:
        return f"softnet may not work yet. Run this in Terminal once: {INSTALL.partition('&& ')[2]}"
    return None


def known():
    r = tart("list", "--format", "json", "--source", "local")
    try:
        return {m["Name"]: m for m in json.loads(r.stdout or "[]")}
    except (ValueError, KeyError, TypeError):
        return {}


def ready(progress=lambda text: None):
    """The machine every Mac machine starts from (macOS with Xcode): downloaded the first time."""
    if BASE in known():
        return
    free = shutil.disk_usage(os.path.expanduser("~")).free >> 30
    if free < ROOM:
        raise WorkerError(f"macOS and Xcode for the machine need {ROOM} GB of free disk, this Mac has {free} GB.")
    exe = tool("tart")
    with subprocess.Popen([exe, "clone", IMAGE, BASE], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          env=dict(os.environ, PATH=PATHS)) as p:
        said = ""
        try:
            for line in p.stdout:
                said = line.strip() or said
                progress("Downloading macOS with Xcode (only the first time, it's big): " + said[-60:])
        except BaseException:
            p.kill()
            raise
    if p.returncode:
        raise WorkerError("macOS with Xcode couldn't be downloaded: " + said[-300:])


class MacVm(Vm):
    """A macOS machine, driven like the others: commands and files (no screen here)."""

    @property
    def name(self):
        return "server-link-" + os.path.basename(self.base)

    def pid(self):
        return store.load(self.p("tart.json"), {}).get("pid") if self.running() else None

    def running(self):
        m = known().get(self.name)
        return bool(m and (m.get("Running") or m.get("State") == "running"))

    def make(self, progress):
        ready(progress)
        if self.name not in known():
            r = tart("clone", BASE, self.name, timeout=600)
            if r.returncode:
                raise WorkerError("The Mac's machine couldn't be made: " + r.stderr.strip()[-300:])

    def start(self, cores, ram_gb, seed=None):
        if self.running():
            return
        if problem := missing():      # (never without softnet: the home network would be open to it)
            raise WorkerError(problem)
        tart("set", self.name, "--cpu", str(int(max(4, cores))), "--memory", str(int(max(6, ram_gb) * 1024)))
        with open(self.p("start.log"), "w") as log:
            p = subprocess.Popen([tool("tart"), "run", self.name, "--no-graphics", "--no-audio", "--no-clipboard", "--net-softnet"], stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log, start_new_session=True, env=dict(os.environ, PATH=PATHS))
        store.save(self.p("tart.json"), {"pid": p.pid})
        for _ in range(60):
            if self.running():
                return
            if p.poll() is not None:
                break
            time.sleep(0.5)
        with open(self.p("start.log")) as f:
            why = f.read().strip().splitlines()
        raise WorkerError("The Mac's machine didn't start: " + (why[-1] if why else "no reason given"))

    @staticmethod
    def home(text):
        """The other machines' user is ai, this one's is admin."""
        return text.replace(f"/home/{USER}", "/Users/admin")

    def ssh_argv(self, command):
        if not tool("tart"):
            raise WorkerError("tart isn't installed on this Mac.")
        return [tool("tart"), "exec", "-i", self.name, "/bin/bash", "-lc", self.home(command)]

    # (macOS has no setsid, and its stat and ps are others)
    def job_start(self, command):
        jid = os.urandom(4).hex()
        script = "export PATH=/opt/homebrew/bin:$PATH\nmkdir -p ~/work\ncd ~/work\n" + self.home(command) + "\n"
        code, out = self.ssh(
            f"mkdir -p ~/.jobs && cat > ~/.jobs/{jid}.sh && : > ~/.jobs/{jid}.log && "
            f"(nohup perl -MPOSIX -e 'setsid(); exec @ARGV' /bin/bash -c 'echo $$ > ~/.jobs/{jid}.pid; bash ~/.jobs/{jid}.sh; echo $? > ~/.jobs/{jid}.code' "
            f"> ~/.jobs/{jid}.log 2>&1 < /dev/null &)", stdin=script.encode())
        if code:
            raise WorkerError("The command couldn't be started: " + out.strip()[-500:])
        return jid

    def job(self, jid, wait=0):
        if not jid.isalnum():
            raise WorkerError("There's no such command.")
        j = f"~/.jobs/{jid}"
        code, out = self.ssh(
            f"[ -e {j}.sh ] || exit 9; for i in $(seq {int(max(0, wait)) * 5}); do [ -e {j}.code ] && break; sleep 0.2; done; "
            f"if [ -e {j}.code ]; then cat {j}.code; elif [ ! -s {j}.pid ] || kill -0 $(cat {j}.pid) 2>/dev/null; then echo running; else echo -1; fi; "
            f"n=$(wc -c < {j}.log); if [ $n -gt 60000 ]; then head -c 20000 {j}.log; echo; echo '(…)'; tail -c 40000 {j}.log; else cat {j}.log; fi", timeout=wait + 40)
        if code:
            raise WorkerError("There's no such command." if code == 9 else "The machine doesn't answer right now.")
        first, _, rest = out.partition("\n")
        return {"job": jid, "running": first == "running", "code": None if first == "running" else int(first), "used": 0, "out": rest}

    def stop(self):
        tart("stop", self.name, timeout=90)

    def kill(self):
        if tool("tart"):
            tart("stop", self.name, "--timeout", "2")

    def remove(self):
        self.kill()
        if tool("tart"):
            tart("delete", self.name)

    def qmp(self, *commands):
        raise WorkerError("This one has no screen here.")
