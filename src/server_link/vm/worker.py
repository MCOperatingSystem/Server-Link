# SPDX-License-Identifier: GPL-3.0-or-later
"""The virtual machines AI agents work in: a whole Linux with the KDE desktop, made without
anyone clicking through an installer. (machines.py has the other kind: the person's own VMs from
an ISO.)

  ~/.local/share/server-link/agent-machines/
      key, key.pub            this computer's way into its machines
      systems/debian.qcow2    Debian with KDE installed, made once; every machine starts from it
      ID/  machine.json  disk.qcow2  qmp.sock  vnc.sock  pid

Inside a machine the agent is the user "ai" and may do anything (sudo without a password). Outside
of it nothing is reachable: no shared folders, and its network (see fence()) leads to the internet
but neither to this computer nor to anything else in the home. Files only move through put() and get().

A Vm is driven through three doors: commands (SSH on 127.0.0.1), mouse, keyboard and pictures
(QEMU's control socket), and the live screen for people (VNC on a socket file)."""

import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.request

from .. import osdep, paths, store
from . import machines

USER = "ai"
WORK = f"/home/{USER}/work"
DNS = "169.254.1.1"  # (where the machine asks for names: pasta answers)
SBIN = os.environ.get("PATH", os.defpath) + ":/usr/sbin:/sbin"  # (where Debian keeps "ip")
# what isn't the internet: homes, carriers' own networks, this computer's neighbours, groups
PRIVATE = ("10.0.0.0/8", "100.64.0.0/10", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4")
WIDTH, HEIGHT = 1280, 800
DISK_GB = 40         # (what the machine thinks it has; the file only grows with what's in it)
SLICE = "serverlinkmachines.slice"


class WorkerError(RuntimeError):
    """Shown to the person (and told to the agent) as it is."""


# ---------------------------------------------------------------------- the systems

# What every KDE needs to be used by an agent: signs in by itself, never locks, sleeps or greets.
KDE_SETUP = f"""
mkdir -p {WORK} ~/.config ~/.jobs
echo '{USER}:{USER}' | sudo chpasswd
sudo mkdir -p /etc/sddm.conf.d
printf '[Autologin]\\nUser={USER}\\nSession=plasma\\nRelogin=true\\n' | sudo tee /etc/sddm.conf.d/autologin.conf >/dev/null
printf '[Daemon]\\nAutolock=false\\nLockOnResume=false\\nTimeout=0\\n' > ~/.config/kscreenlockerrc
printf '[Wallet]\\nEnabled=false\\nFirst Use=false\\n' > ~/.config/kwalletrc
printf '[General]\\nLastSeenVersion=99.0.0\\n' > ~/.config/plasma-welcomerc
printf '[AC][Display]\\nTurnOffDisplayWhenIdle=false\\nDimDisplayWhenIdle=false\\n[AC][SuspendAndShutdown]\\nAutoSuspendAction=0\\n' > ~/.config/powerdevilrc
printf '[General]\\nloginMode=emptySession\\n' > ~/.config/ksmserverrc
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
sudo systemctl enable sddm
sudo systemctl set-default graphical.target
sync
"""

# Work machines (node/work.py: renders, compiling) have no desktop: only what the work needs.
WORK_SETUP = f"""
mkdir -p {WORK} ~/.jobs
sudo mkdir -p /opt/programs
sudo chown {USER} /opt/programs
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer || true
sync
"""

DEBIAN = {
    "images": {
        machines.X86: "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2",
        machines.ARM: "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-arm64.qcow2"},
    "sums": "https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS", "hash": "sha512",
    "install": "sudo apt-get install -y"}

SYSTEMS = {
    # (not one agents can pick: see systems())
    "work": {
        **DEBIAN, "name": "Debian", "version": 1, "work": True, "after": WORK_SETUP,
        "setup": """
export DEBIAN_FRONTEND=noninteractive
sudo -E apt-get update
sudo -E apt-get install -y --no-install-recommends build-essential distcc cmake ninja-build meson pkg-config \
  autoconf automake libtool gettext bison flex git curl ca-certificates unzip zip xz-utils zstd bzip2 file rsync python3 python3-venv \
  libx11-6 libxi6 libxxf86vm1 libxfixes3 libxrender1 libxkbcommon0 libsm6 libice6 libgl1 libegl1 libgl1-mesa-dri \
  procps
sudo systemctl disable --now distcc || true
sudo update-distcc-symlinks   # (it was set up before cc and c++ were there, which is what cmake uses)
sudo apt-get clean
"""},
    "debian": {
        **DEBIAN, "name": "Debian", "version": 1,
        "setup": """
export DEBIAN_FRONTEND=noninteractive
sudo -E apt-get update
sudo -E apt-get install -y kde-plasma-desktop sddm konsole dolphin kate firefox-esr \
  wl-clipboard fonts-noto-core curl git build-essential python3
sudo apt-get clean
"""},
    "fedora": {
        "name": "Fedora", "version": 1,
        "images": {arch: "https://download.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/"
                         f"{arch}/images/Fedora-Cloud-Base-Generic-45-1.4.{arch}.qcow2" for arch in (machines.X86, machines.ARM)},
        "sums": {machines.X86: "50bdc5e70f6a24f540932d15411c1c6ae9fcfa40fb990d876d83c5cc823b2ad0",
                 machines.ARM: "1632acc8bc14d45b6c9596a0acc71b070d3748d1abdcf1a519be5c983bb0286c"}, "hash": "sha256",
        "install": "sudo dnf install -y",
        "setup": """
sudo dnf upgrade -y --refresh
sudo dnf install -y plasma-desktop plasma-workspace-wayland sddm konsole dolphin kate firefox kscreen \
  xdg-desktop-portal-kde wl-clipboard google-noto-sans-fonts google-noto-color-emoji-fonts curl git gcc gcc-c++ make \
  python3 tar procps-ng
sudo systemctl disable plasmalogin 2>/dev/null || true
sudo dnf clean all
"""},
    # (CachyOS has no ready-made image: it's Arch Linux with CachyOS' own repositories, packages and
    # kernel, added with CachyOS' own script: wiki.cachyos.org/features/optimized_repos)
    "cachyos": {
        "name": "CachyOS", "version": 1,
        "images": {machines.X86: "https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2"},
        "sums": "https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2.SHA256", "hash": "sha256",
        "install": "sudo pacman -S --noconfirm --needed",
        "setup": """
cd /tmp
curl -fsSL https://mirror.cachyos.org/cachyos-repo.tar.xz -o cachyos-repo.tar.xz
tar xf cachyos-repo.tar.xz
cd cachyos-repo
(set +o pipefail; yes | sudo ./cachyos-repo.sh)
grep -q cachyos /etc/pacman.conf
(set +o pipefail; yes | sudo pacman -Syu)
sudo pacman -S --noconfirm --needed linux-cachyos plasma-desktop sddm konsole dolphin kate firefox kscreen \
  xdg-desktop-portal-kde wl-clipboard noto-fonts noto-fonts-emoji curl git base-devel python
sudo pacman -S --noconfirm --needed --overwrite '*' cachyos-kde-settings
sudo pacman -Rn --noconfirm linux || true
sudo grub-mkconfig -o /boot/grub/grub.cfg
sudo sh -c 'rm -rf /var/cache/pacman/pkg/*'
"""},
}


def systems():
    """The ones agents can pick, for this computer's kind of processor."""
    return [s for s, v in SYSTEMS.items() if machines.HOST in v["images"] and not v.get("work")]


def root():
    return os.path.join(paths.data(), "agent-machines")


def programs():
    """Programs for work machines, kept here once for all of them (blender())."""
    return os.path.join(root(), "programs")


def folder(mid):
    return os.path.join(root(), mid)


def system_disk(system):
    return os.path.join(root(), "systems", f"{system}-{SYSTEMS[system]['version']}.qcow2")


def missing():
    """What this computer lacks to run machines (one plain sentence), or None."""
    if not osdep.LINUX:
        return "Machines for agents only run on Linux computers for now."
    if not machines.kvm():
        return ("This computer can't run virtual machines at full speed: turn on virtualization "
                "(\"SVM\" or \"VT-x\") in its BIOS.")
    if problem := machines.can_run():
        return problem
    for tool, package in (("pasta", "passt"), ("passt", "passt"), ("ip", "iproute2"), ("ssh", "openssh"), ("ssh-keygen", "openssh"), ("xorriso", "xorriso")):
        if not shutil.which(tool, path=SBIN):
            return f"Machines for agents need the package {package}."
    return None


# ---------------------------------------------------------------------- the way out

def neighbours(table="/proc/net/route"):
    """The networks this computer is in itself (they needn't have private addresses)."""
    found = []
    with open(table) as f:
        for line in f.readlines()[1:]:
            col = line.split()
            to, mask = (socket.ntohl(int(col[i], 16)) for i in (1, 7))
            bits = bin(mask).count("1")
            if bits >= 8:  # (less is the way to the internet, or a VPN that takes all of it)
                found.append(f"{socket.inet_ntoa(to.to_bytes(4, 'big'))}/{bits}")
    return sorted(set(found) - set(PRIVATE))


def fence(sock, port):
    """The command that gives a machine its network: the internet, and nothing in the home.
    pasta makes a small network of its own, where the ways to private addresses are closed, and
    passt connects the machine (SOCK) from in there. If a way can't be closed there's no network
    at all. Only IPv4: with IPv6 the home's devices can't be told from the internet.
    127.0.0.1:PORT here is the machine's SSH. (In pasta's network passt listens on every address:
    newer versions of pasta come in through the outer one, older ones through 127.0.0.1.)"""
    near = neighbours()
    net = next(n for n in ("192.0.2", "198.51.100", "203.0.113") if f"{n}.0/24" not in near)  # (nobody's addresses)
    closed = " && ".join(f"ip route replace prohibit {n}" for n in (*PRIVATE, *near))
    passt = ["passt", "-f", "-q", "-4", "--no-map-gw", "-D", DNS, "-s", sock, "-t", f"{port}:22", "-u", "none", "-1"]
    inside = (f"PATH={shlex.quote(SBIN)}; out=$(ip route show default | sed 's/.* dev \\([^ ]*\\).*/\\1/') && {closed} && "
              f"ip route replace {DNS}/32 dev $out && exec {shlex.join(passt)}")
    return ["pasta", "-f", "-q", "-4", "--config-net", "--no-map-gw", "-a", f"{net}.2", "-n", "24", "-g", f"{net}.1",
            "--dns-forward", DNS, "-t", f"127.0.0.1/{port}", "-u", "none", "-T", "none", "-U", "none",
            "--", "sh", "-c", inside]


# ---------------------------------------------------------------------- one machine

class Vm:
    """A machine's folder and everything that can be done with what runs in it."""

    def __init__(self, base):
        self.base = base
        self.qmp_lock = threading.Lock()

    def p(self, *names):
        return os.path.join(self.base, *names)

    # -------------------------------------------------------------- on and off
    def pid(self):
        try:
            with open(self.p("pid")) as f:
                pid = int(f.read())
            with open(f"/proc/{pid}/cmdline", "rb") as f:  # (after a restart another program may have that number)
                return pid if self.p("disk.qcow2").encode() in f.read() else None
        except (OSError, ValueError):
            return None

    def running(self):
        return self.pid() is not None

    def port(self):
        return int(store.load(self.p("ports.json"), {}).get("ssh") or 0)

    def start(self, cores, ram_gb, seed=None):
        if self.running():
            return
        for name in ("qmp.sock", "vnc.sock", "net.sock", "pid"):
            if os.path.exists(self.p(name)):
                os.remove(self.p(name))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        store.save(self.p("ports.json"), {"ssh": port})
        net = fence(self.p("net.sock"), port)
        arch = machines.HOST
        exe = machines.qemu(f"qemu-system-{arch}")
        vm = [exe, "-name", "Agent machine", "-enable-kvm", "-cpu", "host", "-smp", str(int(cores)),
              "-m", str(int(ram_gb * 1024)), "-display", "none", "-daemonize", "-pidfile", self.p("pid"),
              "-serial", f"file:{self.p('console.log')}",
              "-drive", f"file={_opt(self.p('disk.qcow2'))},if=virtio,format=qcow2,discard=unmap",
              "-netdev", f"stream,id=n0,server=off,addr.type=unix,addr.path={_opt(self.p('net.sock'))}",
              "-device", "virtio-net-pci,netdev=n0", "-device", "virtio-rng-pci",
              *machines.Running.hardware(arch, self.base),
              "-vnc", f"unix:{_opt(self.p('vnc.sock'))}",
              "-qmp", f"unix:{_opt(self.p('qmp.sock'))},server=on,wait=off"]
        if seed:
            vm += ["-drive", f"file={_opt(seed)},if=virtio,format=raw,readonly=on"]
        sock = shlex.quote(self.p("net.sock"))
        script = (f"{shlex.join(net)} & for i in $(seq 100); do [ -S {sock} ] && break; sleep 0.1; done; "
                  f"[ -S {sock} ] || exit 1; exec {shlex.join(vm)}")
        argv = ["sh", "-c", script]
        from ..node import share
        if share._systemd():
            # (a scope of its own: a restart of Server Link doesn't take the machine along, and all
            # machines together never get more than the cores this computer gives: see limit())
            argv = ["systemd-run", "--user", "--scope", "--collect", "--quiet", f"--slice={SLICE}", "--"] + argv
        with open(self.p("start.log"), "w") as log:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=60)
        if r.returncode != 0:
            with open(self.p("start.log")) as f:
                why = f.read().strip().splitlines()
            raise WorkerError("The machine didn't start: " + (why[-1] if why else "no reason given"))

    def stop(self):
        pid = self.pid()
        if not pid:
            return
        try:
            self.ssh("sudo poweroff", timeout=15)
        except (WorkerError, OSError):
            pass
        for _ in range(60):
            if not self.running():
                return
            time.sleep(0.5)
        self.kill()

    def kill(self):
        pid = self.pid()
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                return
            for _ in range(50):
                if not self.running():
                    return
                time.sleep(0.1)
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    # -------------------------------------------------------------- commands
    def ssh_argv(self, command):
        return ["ssh", "-i", os.path.join(root(), "key"), "-p", str(self.port()), "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10",
                "-o", "ServerAliveInterval=15", "-o", "BatchMode=yes", "-F", "/dev/null",
                f"{USER}@127.0.0.1", command]

    def ssh(self, command, timeout=60, stdin=None):
        """(exit code, output) of a short command inside."""
        try:
            r = subprocess.run(self.ssh_argv(command), input=stdin, capture_output=True, timeout=timeout,
                               **({} if stdin is not None else {"stdin": subprocess.DEVNULL}))
        except subprocess.TimeoutExpired:
            raise WorkerError("The machine didn't answer in time.") from None
        return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")

    def wait_ssh(self, timeout=300, check="true"):
        end = time.time() + timeout
        while time.time() < end:
            if not self.running():
                raise WorkerError("The machine stopped while it was starting.")
            try:
                if self.ssh(check, timeout=20)[0] == 0:
                    return
            except WorkerError:
                pass
            time.sleep(2)
        raise WorkerError("The machine took too long to start.")

    # a command is a job: it goes on inside the machine whatever happens to the connection
    def job_start(self, command):
        jid = os.urandom(4).hex()
        # (the desktop's own surroundings, so programs with windows open on its screen)
        script = ('set -a; eval "$(systemctl --user show-environment 2>/dev/null)"; set +a\n'
                  f"cd {WORK} 2>/dev/null || cd\n" + command + "\n")
        run = (f"mkdir -p ~/.jobs && cat > ~/.jobs/{jid}.sh && : > ~/.jobs/{jid}.log && "
               f"(setsid bash -c 'echo $$ > ~/.jobs/{jid}.pid; bash ~/.jobs/{jid}.sh; echo $? > ~/.jobs/{jid}.code' "
               f"> ~/.jobs/{jid}.log 2>&1 < /dev/null &)")
        code, out = self.ssh(run, stdin=script.encode())
        if code:
            raise WorkerError("The command couldn't be started: " + out.strip()[-500:])
        return jid

    def job(self, jid, wait=0):
        """{"job", "running", "code", "out", "used"}, after at most WAIT seconds."""
        if not jid.isalnum():
            raise WorkerError("There's no such command.")
        j = f"~/.jobs/{jid}"
        code, out = self.ssh(
            f"[ -e {j}.sh ] || exit 9; for i in $(seq {int(max(0, wait)) * 5}); do [ -e {j}.code ] && break; sleep 0.2; done; "
            # (a machine switched off in between: the command is gone, though it never said how it ended)
            f"if [ -e {j}.code ]; then cat {j}.code; elif [ ! -s {j}.pid ] || kill -0 $(cat {j}.pid) 2>/dev/null; then echo running; "
            f"else echo -1; fi; ps -s $(cat {j}.pid 2>/dev/null || echo 0) -o cputimes= | awk '{{s+=$1}} END {{print s+0}}'; n=$(stat -c %s {j}.log); "
            f"if [ $n -gt 60000 ]; then head -c 20000 {j}.log; echo; echo '(…)'; tail -c 40000 {j}.log; else cat {j}.log; fi",
            timeout=wait + 40)
        if code:
            raise WorkerError("There's no such command." if code == 9 else "The machine doesn't answer right now.")
        first, used, rest = (out.split("\n", 2) + ["", ""])[:3]
        return {"job": jid, "running": first == "running", "code": None if first == "running" else int(first),
                "used": int(used) if used.isdigit() else 0, "out": rest}

    def job_stop(self, jid):
        if not jid.isalnum():
            raise WorkerError("There's no such command.")
        self.ssh(f"kill -TERM -- -$(cat ~/.jobs/{jid}.pid) 2>/dev/null; sleep 1; "
                 f"kill -KILL -- -$(cat ~/.jobs/{jid}.pid) 2>/dev/null; true")

    # -------------------------------------------------------------- files (as a .tar)
    def put(self, tar, dest):
        with open(tar, "rb") as f:
            r = subprocess.run(self.ssh_argv(f"mkdir -p {_path(dest)} && tar -C {_path(dest)} -xf - --no-same-owner"),
                               stdin=f, capture_output=True, timeout=3600)
        if r.returncode:
            raise WorkerError("The files couldn't be put into the machine: " + r.stderr.decode(errors="replace").strip()[-300:])

    def get(self, path, tar):
        path = str(path).rstrip("/") or "/"
        quoted = _path(path)
        with open(tar, "wb") as f:
            r = subprocess.run(self.ssh_argv(f'p={quoted}; [ -e "$p" ] || {{ echo "There is no $p in the machine." >&2; exit 1; }}; '
                                             'tar -C "$(dirname -- "$p")" -cf - -- "$(basename -- "$p")"'),
                               stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.PIPE, timeout=3600)
        if r.returncode:
            raise WorkerError(r.stderr.decode(errors="replace").strip()[-300:] or "The files couldn't be copied.")

    # -------------------------------------------------------------- screen, mouse and keyboard
    def qmp(self, *commands):
        """Runs QEMU control commands [(name, arguments)]; the last one's answer."""
        with self.qmp_lock, socket.socket(socket.AF_UNIX) as s:
            s.settimeout(20)
            try:
                s.connect(self.p("qmp.sock"))
                f = s.makefile("rwb")
                f.readline()
                answer = None
                for name, args in (("qmp_capabilities", None), *commands):
                    if name == "sleep":
                        time.sleep(args)
                        continue
                    f.write(json.dumps({"execute": name, **({"arguments": args} if args else {})}).encode() + b"\n")
                    f.flush()
                    while True:
                        line = f.readline()
                        if not line:
                            raise WorkerError("The machine isn't on.")
                        answer = json.loads(line)
                        if "error" in answer:
                            raise WorkerError(answer["error"].get("desc", "The machine said no."))
                        if "return" in answer:
                            break  # (anything else is an event)
                return answer
            except OSError as e:
                raise WorkerError("The machine isn't on.") from e

    def picture(self):
        """Its screen now, as PNG."""
        path = self.p(f"screen-{threading.get_ident()}.png")
        try:
            self.qmp(("screendump", {"filename": path, "format": "png"}))
            with open(path, "rb") as f:
                return f.read()
        finally:
            if os.path.exists(path):
                os.remove(path)

    def use(self, action, size=(WIDTH, HEIGHT)):
        """One thing done with its mouse or keyboard: {"do": "click", "x", "y", "button", "count"},
        {"do": "move", "x", "y"}, {"do": "drag", "x", "y", "to_x", "to_y"}, {"do": "scroll", "x", "y",
        "steps"} (up is more than 0), {"do": "type", "text"} or {"do": "keys", "keys": ["ctrl", "s"]}."""
        do = action.get("do")
        if do == "type":
            return self.type(str(action.get("text") or ""))
        if do == "keys":
            codes = [key_code(k) for k in action.get("keys") or []]
            if not codes:
                raise WorkerError("Which keys?")
            return self.qmp(*_press(codes))
        at = _at(action.get("x"), action.get("y"), size)
        if do == "move":
            return self.qmp(at)
        if do == "click":
            button = action.get("button") or "left"
            if button not in ("left", "right", "middle"):
                raise WorkerError("The button is left, right or middle.")
            one = [_events(_btn(button, True)), ("sleep", 0.05), _events(_btn(button, False)), ("sleep", 0.08)]
            return self.qmp(at, ("sleep", 0.05), *one * max(1, min(3, int(action.get("count") or 1))))
        if do == "drag":
            x1, y1, x2, y2 = (float(action.get(k) or 0) for k in ("x", "y", "to_x", "to_y"))
            steps = []
            for i in range(1, 16):
                steps += [_at(x1 + (x2 - x1) * i / 15, y1 + (y2 - y1) * i / 15, size), ("sleep", 0.02)]
            return self.qmp(at, ("sleep", 0.05), _events(_btn("left", True)), ("sleep", 0.1), *steps,
                            _events(_btn("left", False)))
        if do == "scroll":
            n = int(action.get("steps") or 0)
            wheel = "wheel-up" if n > 0 else "wheel-down"
            return self.qmp(at, *[_events(_btn(wheel, True), _btn(wheel, False)), ("sleep", 0.03)] * max(1, min(30, abs(n))))
        raise WorkerError("That isn't something a mouse or keyboard does.")

    def type(self, text):
        """Types text. What an English keyboard hasn't (é, emoji) is pasted."""
        run = ""
        for ch in text + "\0":
            if ch != "\0" and char_key(ch):
                run += ch
                continue
            commands = []
            for c in run:
                code, shift = char_key(c)
                commands += [*_press(["shift", code] if shift else [code]), ("sleep", 0.012)]
            if commands:
                self.qmp(*commands)
            run = ""
            if ch != "\0":
                self.paste(ch)

    def paste(self, text):
        env = 'eval "$(systemctl --user show-environment)"; export WAYLAND_DISPLAY XDG_RUNTIME_DIR; '
        code, out = self.ssh(env + "f=$(mktemp); cat > $f; (setsid wl-copy < $f; setsid wl-copy --primary < $f) >/dev/null 2>&1",
                             stdin=text.encode(), timeout=20)
        if code:
            raise WorkerError("Those characters couldn't be typed: " + out.strip()[-200:])
        self.qmp(*_press(["shift", "insert"]), ("sleep", 0.2))


class Box(Vm):
    """On a server only (see compute.native()): work that runs on the computer itself and not in a virtual
    machine, so it reaches the graphics card. It's still shut in: a sandbox (bubblewrap) with the
    system's programs to read, a home folder of its own, no network and nothing of the person's.
    Driven like a machine: the same commands and files, but no screen."""

    def pid(self):
        try:
            with open(self.p("pid")) as f:
                pid = int(json.load(f)["child-pid"])
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                return pid if self.base.encode() in f.read() else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def start(self, cores, ram_gb, seed=None):
        if self.running():
            return
        os.makedirs(self.p("home", "work"), exist_ok=True)
        os.makedirs(programs(), exist_ok=True)
        cpus = ",".join(map(str, sorted(os.sched_getaffinity(0))[:max(1, int(cores))]))
        if os.path.exists(self.p("home", ".box")):
            os.remove(self.p("home", ".box"))
        with open(self.p("pid"), "w") as info, open(self.p("start.log"), "w") as log:
            subprocess.Popen([*self.scope(ram_gb), "taskset", "-c", cpus, *box_argv(self.p("home"), info.fileno()),
                              "/usr/bin/python3", "-I", "/opt/box.py", "serve", f"/home/{USER}/.box"],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, pass_fds=[info.fileno()], start_new_session=True)
        for _ in range(100):
            if self.running() and os.path.exists(self.p("home", ".box")):
                return
            time.sleep(0.1)
        with open(self.p("start.log")) as f:
            why = f.read().strip().splitlines()
        raise WorkerError("The work couldn't be started on this server: " + (why[-1] if why else "no reason given"))

    @staticmethod
    def scope(ram_gb):
        """All of it counts towards the cores and memory this computer gives (limit()), and it goes on
        when Server Link restarts."""
        from ..node import share
        if not share._systemd():
            return []
        return ["systemd-run", "--user", "--scope", "--collect", "--quiet", f"--slice={SLICE}",
                "-p", f"MemoryMax={int(ram_gb * 1024)}M", "--"]

    def wait_ssh(self, timeout=300, check="true"):
        if not self.running():
            raise WorkerError("The work stopped while it was starting.")

    def ssh_argv(self, command):
        if not self.running():
            raise WorkerError("The machine isn't on.")
        return ["/usr/bin/python3", "-I", BOX, "run", self.p("home", ".box"), command]

    def stop(self):
        self.kill()

    def kill(self):
        pid = self.pid()
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)  # (the sandbox's first process: everything in it goes too)
            except OSError:
                return
            for _ in range(50):
                if not self.running():
                    return
                time.sleep(0.1)

    def qmp(self, *commands):
        raise WorkerError("This one has no screen.")


BOX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "work", "box.py")


def box_argv(home, info=None):
    """bubblewrap with what a render needs: programs and libraries (the graphics driver's too), the
    graphics cards, and HOME as /home/ai."""
    argv = ["bwrap", "--unshare-all", "--unshare-user", "--hostname", "work", "--new-session", "--ro-bind", "/usr", "/usr"]
    for d in ("bin", "sbin", "lib", "lib32", "lib64"):
        if os.path.islink(f"/{d}"):
            argv += ["--symlink", os.readlink(f"/{d}"), f"/{d}"]
        elif os.path.isdir(f"/{d}"):
            argv += ["--ro-bind", f"/{d}", f"/{d}"]
    for p in ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/alternatives", "/etc/fonts", "/etc/OpenCL",
              "/etc/glvnd", "/etc/vulkan", "/opt/rocm", "/sys"):
        argv += ["--ro-bind-try", p, p]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--bind", home, f"/home/{USER}",
             "--ro-bind-try", programs(), "/opt/programs", "--ro-bind", BOX, "/opt/box.py", "--clearenv",
             "--setenv", "HOME", f"/home/{USER}", "--setenv", "USER", USER, "--setenv", "LANG", "C.UTF-8",
             "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin"]
    for d in graphics():
        argv += ["--dev-bind-try", d, d]
    return argv + (["--info-fd", str(info)] if info is not None else []) + ["--chdir", f"/home/{USER}"]


def graphics():
    """The graphics cards' files in /dev."""
    return sorted(glob.glob("/dev/nvidia*")) + [d for d in ("/dev/dri", "/dev/kfd") if os.path.exists(d)]


_box = {}


def box_problem():
    """Why work can't run in a sandbox straight on this computer, or None (looked at once an hour)."""
    if time.time() - _box.get("t", 0) > 3600:
        why = None
        if not osdep.LINUX or os.geteuid() == 0:
            why = "Only on Linux, and not as root."
        elif lacks := [t for t in ("bwrap", "taskset") if not shutil.which(t)]:
            why = f"The package with {lacks[0]} is missing."
        else:
            os.makedirs(root(), exist_ok=True)
            try:
                r = subprocess.run([*box_argv(root()), "true"], stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
                if r.returncode:
                    why = r.stderr.decode(errors="replace").strip()[-300:] or "bubblewrap doesn't work here."
            except (OSError, subprocess.SubprocessError) as e:
                why = str(e)
        _box.update(t=time.time(), why=why)
    return _box["why"]


def _opt(path):
    return path.replace(",", ",,")  # (QEMU's own way to have a comma in an option)


def _path(path):
    """A path inside the machine for its shell: ~ and folders in the work folder work."""
    path = str(path or "").strip() or WORK
    if path == "~" or path.startswith("~/"):
        path = f"/home/{USER}" + path[1:]
    elif not path.startswith("/"):
        path = f"{WORK}/{path}"
    return shlex.quote(path)


# ---------------------------------------------------------------------- keys

KEYS = {"enter": "ret", "return": "ret", "tab": "tab", "esc": "esc", "escape": "esc", "backspace": "backspace",
        "delete": "delete", "del": "delete", "space": "spc", "up": "up", "down": "down", "left": "left", "right": "right",
        "home": "home", "end": "end", "pageup": "pgup", "page_up": "pgup", "pagedown": "pgdn", "page_down": "pgdn",
        "ctrl": "ctrl", "control": "ctrl", "shift": "shift", "alt": "alt", "altgr": "alt_r", "super": "meta_l",
        "meta": "meta_l", "win": "meta_l", "insert": "insert", "menu": "menu", "print": "print", "printscreen": "print",
        **{f"f{i}": f"f{i}" for i in range(1, 13)}}
CHARS = {" ": "spc", "-": "minus", "=": "equal", "[": "bracket_left", "]": "bracket_right", "\\": "backslash",
         ";": "semicolon", "'": "apostrophe", "`": "grave_accent", ",": "comma", ".": "dot", "/": "slash",
         "\n": "ret", "\t": "tab"}
SHIFTED = dict(zip('!@#$%^&*()_+{}|:"~<>?', "1234567890-=[]\\;'`,./"))


def char_key(ch):
    """(QEMU's key, with shift?) for what an English keyboard can type, else None."""
    shift = ch in SHIFTED or (ch.isascii() and ch.isupper())
    ch = SHIFTED.get(ch, ch.lower() if ch.isascii() else ch)
    if ch.isascii() and ch.isalnum():
        return ch, shift
    return (CHARS[ch], shift) if ch in CHARS else None


def key_code(name):
    name = str(name)
    if name.lower() in KEYS:
        return KEYS[name.lower()]
    if len(name) == 1 and char_key(name):
        return char_key(name)[0]
    raise WorkerError(f"There's no key called {name}.")


def _events(*events):
    return "input-send-event", {"events": list(events)}


def _btn(button, down):
    return {"type": "btn", "data": {"down": down, "button": button}}


def _press(codes):
    def key(code, down):
        return {"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": code}}}
    return [_events(*[key(c, True) for c in codes]), ("sleep", 0.01), _events(*[key(c, False) for c in reversed(codes)])]


def _at(x, y, size):
    try:
        x, y = float(x), float(y)
    except (TypeError, ValueError):
        raise WorkerError("Where on the screen? It needs x and y.") from None
    w, h = size
    if not (0 <= x < w and 0 <= y < h):
        raise WorkerError(f"That's outside the screen, which is {w} wide and {h} high.")
    return _events(*[{"type": "abs", "data": {"axis": axis, "value": round(v * 0x7FFF / max(1, n - 1))}}
                     for axis, v, n in (("x", x, w), ("y", y, h))])


# ---------------------------------------------------------------------- making the systems

USER_DATA = """#cloud-config
hostname: {system}
users:
  - name: {user}
    gecos: AI
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: true
    ssh_authorized_keys:
      - {key}
ssh_pwauth: false
bootcmd:
  - mkdir -p /etc/systemd/resolved.conf.d
  - printf '[Resolve]\\nFallbackDNS={dns}\\n' > /etc/systemd/resolved.conf.d/server-link.conf
  - systemctl try-restart systemd-resolved || true
"""

_making = {}
_making_lock = threading.Lock()


def _key():
    path = os.path.join(root(), "key")
    if not os.path.exists(path):
        os.makedirs(root(), exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "server-link", "-f", path], check=True)
    with open(path + ".pub") as f:
        return f.read().strip()


def _download(system, dest, progress):
    s = SYSTEMS[system]
    url = s["images"][machines.HOST]
    h = hashlib.new(s["hash"])
    req = urllib.request.Request(url, headers={"User-Agent": "server-link"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while block := r.read(1 << 20):
            f.write(block)
            h.update(block)
            done += len(block)
            if total:
                progress(f"Downloading {s['name']}: {done * 100 // total}%")
    if total and done != total:
        raise WorkerError(f"The download of {s['name']} stopped halfway. Try again.")
    name = url.rsplit("/", 1)[1]
    if isinstance(s["sums"], dict):
        lines = [f"{s['sums'][machines.HOST]}  {name}"]
    else:
        req = urllib.request.Request(s["sums"], headers={"User-Agent": "server-link"})
        with urllib.request.urlopen(req, timeout=60) as r:
            lines = r.read().decode("utf-8", "replace").splitlines()
    if not any(name in line and h.hexdigest() in line.lower() for line in lines):
        raise WorkerError(f"The download of {s['name']} was damaged. Try again.")


def _keep_logs(system, vm):
    """What a machine that couldn't be made ready had to say, in SYSTEM-start.log: its folder goes away."""
    parts = []
    for name in ("start.log", "console.log"):
        try:
            with open(vm.p(name), errors="replace") as f:
                parts.append(f"--- {name}\n{f.read()[-20000:]}")
        except OSError:
            pass
    if vm.running():
        try:
            out = vm.ssh("cloud-init status --long; systemctl --failed --no-pager; systemctl list-jobs --no-pager; ip addr; ip route; "
                         "cat /etc/resolv.conf; sudo tail -n 40 /var/log/cloud-init.log", timeout=30)[1]
        except WorkerError as e:
            out = str(e)
        parts.append(f"--- from inside\n{out}")
    try:
        with open(os.path.join(root(), f"{system}-start.log"), "w") as f:
            f.write("\n".join(parts))
    except OSError:
        pass


def ready_system(system, cores, ram_gb, progress=lambda text: None):
    """The disk every machine with that system starts from: made the first time (10 minutes or so)."""
    with _making_lock:
        lock = _making.setdefault(system, threading.Lock())
    if lock.locked():
        progress(f"Waiting for {SYSTEMS[system]['name']} to be ready…")
    with lock:
        disk = system_disk(system)
        if os.path.exists(disk):
            return disk
        s = SYSTEMS[system]
        base = os.path.join(root(), "systems", f"{system}.making")
        vm = Vm(base)
        vm.kill()
        shutil.rmtree(base, ignore_errors=True)
        os.makedirs(os.path.join(base, "seed"))
        try:
            _download(system, vm.p("disk.qcow2"), progress)
            subprocess.run([machines.qemu("qemu-img"), "resize", "-q", vm.p("disk.qcow2"), f"{DISK_GB}G"], check=True,
                           capture_output=True)
            with open(vm.p("seed", "user-data"), "w") as f:
                f.write(USER_DATA.format(system=system, user=USER, key=_key(), dns=DNS))
            with open(vm.p("seed", "meta-data"), "w") as f:
                f.write(f"instance-id: server-link-1\nlocal-hostname: {system}\n")
            subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-o", vm.p("seed.iso"), "-V", "cidata", "-J", "-R",
                            vm.p("seed")], check=True, capture_output=True)
            progress(f"Starting {s['name']} for the first time…")
            vm.start(cores, ram_gb, seed=vm.p("seed.iso"))
            vm.wait_ssh(300, "cloud-init status --wait >/dev/null 2>&1; true")
            t0 = time.time()
            what = "compilers" if s.get("work") else "KDE"
            # (what it says goes to console.log too, for when the machine itself can't tell any more)
            jid = vm.job_start("exec > >(tee >(sudo tee /dev/console >/dev/null)) 2>&1\nset -e\n" + s["setup"] + s.get("after", KDE_SETUP))
            heard = time.time()
            while True:
                try:
                    j = vm.job(jid, wait=5)
                    heard = time.time()
                except (WorkerError, ValueError):
                    # (an upgrade replaces bash and SSH too: nothing answers for a moment)
                    if not vm.running() or time.time() - heard > 300:
                        raise
                    time.sleep(3)
                    continue
                if not j["running"]:
                    break
                progress(f"Installing {what} in {s['name']} (only the first time, about {3 if s.get('work') else 10} minutes): "
                         f"{int(time.time() - t0) // 60} min so far")
                if time.time() - t0 > 5400:
                    raise WorkerError(f"Installing {what} in {s['name']} took too long. Try again.")
            if j["code"] != 0:
                with open(os.path.join(root(), f"{system}-setup.log"), "w") as f:
                    f.write(j["out"])
                raise WorkerError(f"Installing {what} in {s['name']} failed: " + (j["out"].strip().splitlines() or ["?"])[-1][:300])
            # (no first-boot setup in the machines made from it)
            vm.ssh("sudo touch /etc/cloud/cloud-init.disabled; rm -rf ~/.jobs; sync")
            vm.stop()
            os.replace(vm.p("disk.qcow2"), disk)
            return disk
        except WorkerError:
            _keep_logs(system, vm)
            raise
        except (OSError, subprocess.SubprocessError) as e:
            _keep_logs(system, vm)
            why = getattr(e, "stderr", None)
            why = why.decode(errors="replace").strip()[-300:] if isinstance(why, bytes) and why else str(e)
            raise WorkerError(f"{s['name']} couldn't be made ready: {why}") from e
        finally:
            vm.kill()
            shutil.rmtree(base, ignore_errors=True)


def new_disk(system, vm):
    subprocess.run([machines.qemu("qemu-img"), "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", system_disk(system),
                    vm.p("disk.qcow2")], check=True, capture_output=True)


def limit(cores):
    """All machines together get at most this many cores, and the person's own programs go first."""
    from ..node import share
    if share._systemd():
        subprocess.run(["systemctl", "--user", "set-property", "--runtime", SLICE, f"CPUQuota={int(cores) * 100}%",
                        "CPUWeight=20", "IOWeight=20"], capture_output=True, timeout=20)


# ---------------------------------------------------------------------- Blender for the work machines

# blender.org turns some addresses away (HTTP 403), then the mirrors its download page offers are asked.
BLENDER = [os.environ["SERVER_LINK_BLENDER_URL"]] if os.environ.get("SERVER_LINK_BLENDER_URL") else [
    "https://download.blender.org/release", "https://mirror.clarkson.edu/blender/release", "https://ftp.nluug.nl/pub/graphics/blender/release"]
_blender_lock = threading.Lock()


def _curl(*args):
    """curl's output."""
    if not shutil.which("curl"):
        raise OSError("the program curl is missing here")
    r = subprocess.run(["curl", "-fsSL", "--retry", "3", "--connect-timeout", "30", *args], stdin=subprocess.DEVNULL, capture_output=True)
    if r.returncode:
        raise OSError(r.stderr.decode(errors="replace").strip()[-200:] or f"curl ended with {r.returncode}")
    return r.stdout.decode("utf-8", "replace")


def _from_blender(path, *args):
    """curl's output for PATH from the first of the BLENDER sites that has it."""
    problem = None
    for site in BLENDER:
        try:
            return _curl(*args, f"{site}/{path}")
        except OSError as e:
            problem = problem or e
    raise problem


def newest_series():
    """The newest Blender series there is ("5.3"), for a .blend that doesn't say."""
    try:
        found = re.findall(r'"Blender(\d+\.\d+)/"', _from_blender(""))
        return max(found, key=lambda v: [int(x) for x in v.split(".")])
    except (OSError, ValueError) as e:
        raise WorkerError(f"Blender couldn't be looked up on blender.org: {e}") from e


def newest_blender(series):
    """"5.3" -> "5.3.1": the newest one of that series there is."""
    try:
        found = re.findall(rf"blender-({re.escape(series)}\.\d+)-linux-x64\.tar\.xz", _from_blender(f"Blender{series}/"))
    except OSError as e:
        raise WorkerError(f"Blender {series} couldn't be looked up on blender.org: {e}") from e
    if not found:
        raise WorkerError(f"There's no Blender {series} on blender.org (yet).")
    return max(found, key=lambda v: int(v.rsplit(".", 1)[1]))


def blender(version, progress=lambda text: None):
    """The official Blender VERSION, unpacked in programs(): its folder. Downloaded the first time."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(version)):
        raise WorkerError("Which Blender?")
    name = f"blender-{version}-linux-x64"
    dest = os.path.join(programs(), name)
    with _blender_lock:
        if os.path.isdir(dest):
            return dest
        os.makedirs(programs(), exist_ok=True)
        base = f"Blender{version.rsplit('.', 1)[0]}/"
        tmp = dest + ".part"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            sums = _from_blender(f"{base}blender-{version}.sha256")
            path = f"{base}{name}.tar.xz"
            sizes = re.findall(r"(?im)^content-length:\s*(\d+)", _from_blender(path, "-I"))
            with tempfile.NamedTemporaryFile(dir=programs(), prefix=".download-") as f:
                over = threading.Event()

                def watch():
                    while sizes and int(sizes[-1]) and not over.wait(1):
                        progress(f"Downloading Blender {version}: {os.stat(f.name).st_size * 100 // int(sizes[-1])}%")
                threading.Thread(target=watch, daemon=True).start()
                try:
                    _from_blender(path, "-o", f.name)
                finally:
                    over.set()
                h = hashlib.file_digest(f, "sha256")
                if not any(line.split() == [h.hexdigest(), f"{name}.tar.xz"] for line in sums.splitlines()):
                    raise WorkerError("The download of Blender was damaged. Try again.")
                f.seek(0)
                progress(f"Unpacking Blender {version}…")
                with tarfile.open(fileobj=f, mode="r:xz") as tar:
                    tar.extractall(tmp, filter="data")
            os.rename(os.path.join(tmp, name), dest)
        except (OSError, tarfile.TarError) as e:
            raise WorkerError(f"Blender {version} couldn't be downloaded: {e}") from e
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return dest


def give_blender(vm, version, progress=lambda text: None):
    """Puts Blender VERSION in a work machine. Its program there."""
    here = blender(version, progress)
    name = os.path.basename(here)
    inside = f"/opt/programs/{name}"
    if not isinstance(vm, Box) and vm.ssh(f"test -e {inside}/.whole")[0]:
        progress("Copying Blender into the machine…")
        with subprocess.Popen(["tar", "-C", programs(), "-cf", "-", name], stdout=subprocess.PIPE) as tar:
            r = subprocess.run(vm.ssh_argv(f"tar -C /opt/programs -xf - && touch {inside}/.whole"), stdin=tar.stdout,
                               capture_output=True, timeout=1800)
        if r.returncode or tar.returncode:
            raise WorkerError("Blender couldn't be put into the machine: " + r.stderr.decode(errors="replace").strip()[-300:])
    return f"{inside}/blender"
