# SPDX-License-Identifier: GPL-3.0-or-later
"""Virtual machines from any ISO, on any machine of the network (servers and computers).
Each VM is its own machine in the network: it gets its own key, joins with the network's
code, has its own channels and its own inside setup, where its screen, its sound, its
microphone and its mouse & keyboard are nodes.

  ~/.local/share/server-link/vms/ID/
      vm.json          {"name", "iso", "arch", "disk_gb", "ram_gb", "cpus", "on"}
      disk.qcow2       its hard disk
      state/, config/  its own Server Link (identity, network, setup…)

The background service of the machine runs them: QEMU (KVM when the machine has it),
the VM's screen on a local VNC port, its sound through two PipeWire/Pulse devices made
for it, and a second Server Link service that is the VM in the network."""

import os
import platform
import secrets
import shutil
import socket
import subprocess
import time

from .. import osdep, paths, protocol, store


def root():
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "server-link", "vms")


def folder(vid):
    return os.path.join(root(), vid)


def all_vms():
    out = {}
    if os.path.isdir(root()):
        for vid in sorted(os.listdir(root())):
            cfg = store.load(os.path.join(folder(vid), "vm.json"), {})
            if cfg.get("name") and cfg.get("slot", "") == paths.slot():  # (each network its own)
                out[vid] = cfg
    return out


def config(vid):
    return store.load(os.path.join(folder(vid), "vm.json"), {})


def save_config(vid, cfg):
    cfg.setdefault("slot", paths.slot())
    store.save(os.path.join(folder(vid), "vm.json"), cfg)


X86, ARM = "x86_64", "aarch64"
HOST = ARM if platform.machine().lower() in ("aarch64", "arm64") else X86
KIND = {X86: "Intel/AMD", ARM: "ARM"}

# The start-up program (UEFI) of ARM machines and its settings: Fedora and Arch, Debian,
# QEMU's own copy (also in QEMU's folder on Windows), Homebrew
ARM_FIRMWARE = (
    ("/usr/share/edk2/aarch64/QEMU_EFI-pflash.raw", "/usr/share/edk2/aarch64/vars-template-pflash.raw"),
    ("/usr/share/edk2/aarch64/QEMU_CODE.fd", "/usr/share/edk2/aarch64/QEMU_VARS.fd"),
    ("/usr/share/AAVMF/AAVMF_CODE.no-secboot.fd", "/usr/share/AAVMF/AAVMF_VARS.fd"),
    ("/usr/share/AAVMF/AAVMF_CODE.fd", "/usr/share/AAVMF/AAVMF_VARS.fd"),
    ("/usr/share/qemu/edk2-aarch64-code.fd", "/usr/share/qemu/edk2-arm-vars.fd"),
    ("/opt/homebrew/share/qemu/edk2-aarch64-code.fd", "/opt/homebrew/share/qemu/edk2-arm-vars.fd"),
    ("/usr/local/share/qemu/edk2-aarch64-code.fd", "/usr/local/share/qemu/edk2-arm-vars.fd"),
)


def iso_arch(path):
    """The processor an ISO is for ("x86_64" or "aarch64"), by the name of its UEFI start-up
    file; else by its file name; else this computer's."""
    found = set()
    try:
        with open(path, "rb") as f:
            tail = b""
            for _ in range(64):  # (the ISO's file list is near its start)
                block = f.read(1 << 20)
                if not block:
                    break
                data = (tail + block).upper()
                for arch, name in ((ARM, "BOOTAA64"), (X86, "BOOTX64"), (X86, "BOOTIA32")):
                    if name.encode() in data or name.encode("utf-16-be") in data:
                        found.add(arch)
                tail = block[-32:]
    except OSError:
        pass
    if len(found) == 1:
        return found.pop()
    if not found:
        name = os.path.basename(path).lower()
        if "aarch64" in name or "arm64" in name:
            return ARM
        if "x86_64" in name or "amd64" in name or "x64" in name:
            return X86
    return HOST


def arm_firmware():
    """(program, settings) of ARM machines' UEFI, or None when it isn't installed."""
    files = list(ARM_FIRMWARE)
    exe = qemu("qemu-system-aarch64")
    if osdep.WINDOWS and exe:
        share = os.path.join(os.path.dirname(exe), "share")
        files.append((os.path.join(share, "edk2-aarch64-code.fd"), os.path.join(share, "edk2-arm-vars.fd")))
    return next((f for f in files if all(map(os.path.exists, f))), None)


def qemu(tool=f"qemu-system-{HOST}"):
    """Where a QEMU program is (Windows: QEMU's own installer doesn't put it on the PATH)."""
    found = shutil.which(tool)
    if found or not osdep.WINDOWS:
        return found
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", "")):
        p = os.path.join(base, "qemu", tool + ".exe") if base else ""
        if p and os.path.exists(p):
            return p
    return None


def can_run(arch=HOST):
    """None when VMs for that processor work here, else what's missing (one plain sentence)."""
    if not qemu(f"qemu-system-{arch}"):
        if osdep.WINDOWS:
            return "Virtual machines need QEMU: install it from qemu.org (Windows), then open Server Link again."
        if osdep.MAC:
            return "Virtual machines need QEMU: install it with Homebrew (brew.sh): brew install qemu"
        if arch != HOST:
            return (f"This ISO is for {KIND[arch]} computers. To run it here, install the "
                    f"qemu-system-{'arm' if arch == ARM else 'x86'} package (Arch: qemu-system-{arch}).")
        if arch == ARM:
            return "Virtual machines need QEMU: install the qemu-system-aarch64 package (Debian: qemu-system-arm)."
        return "Virtual machines need QEMU: install the qemu package (MC OS: qemu-kvm)."
    if arch == ARM and not arm_firmware():
        return "ARM virtual machines need their start-up program: install edk2-aarch64 (Debian: qemu-efi-aarch64)."
    if not qemu("qemu-img"):
        return "Virtual machines need qemu-img (part of QEMU)."
    return None


def kvm():
    return os.access("/dev/kvm", os.R_OK | os.W_OK)


def create(name, iso, disk_gb=40, ram_gb=4, cpus=2):
    if iso and not os.path.isfile(iso):
        raise RuntimeError("That ISO file isn't there.")
    arch = iso_arch(iso) if iso else HOST
    problem = can_run(arch)
    if problem:
        raise RuntimeError(problem)
    vid = secrets.token_hex(4)
    os.makedirs(folder(vid))
    r = subprocess.run([qemu("qemu-img") or "qemu-img", "create", "-q", "-f", "qcow2", os.path.join(folder(vid), "disk.qcow2"),
                        f"{int(disk_gb)}G"], capture_output=True, text=True)
    if r.returncode != 0:
        shutil.rmtree(folder(vid), ignore_errors=True)
        raise RuntimeError(f"Couldn't make its disk: {r.stderr.strip()}")
    save_config(vid, {"name": (name or "Virtual machine").strip()[:60], "iso": iso or "", "arch": arch, "disk_gb": int(disk_gb),
                      "ram_gb": float(ram_gb), "cpus": int(cpus), "on": False})
    return vid


def create_extra(name):
    """Another machine of the network on this computer, with no VM: its own key, channels
    and inside setup, run by a second Server Link service. It counts as a server (the
    network's admin decides its setup), and it's on whenever this computer is."""
    vid = secrets.token_hex(4)
    os.makedirs(folder(vid))
    open(os.path.join(folder(vid), "server-mark"), "w").close()
    save_config(vid, {"name": (name or "Extra machine").strip()[:60], "kind": "extra", "on": True,
                      "on_since": time.time()})
    return vid


def is_extra(vid):
    return config(vid).get("kind") == "extra"


def delete(vid):
    cfg = config(vid)
    cfg["on"] = False
    save_config(vid, cfg)
    for _ in range(50):
        if not os.path.exists(os.path.join(folder(vid), "running.json")):
            break
        time.sleep(0.2)
    shutil.rmtree(folder(vid), ignore_errors=True)


def set_on(vid, on):
    cfg = config(vid)
    cfg["on"] = bool(on)
    cfg["on_since"] = time.time() if on else 0
    save_config(vid, cfg)
    if on:
        try:
            os.remove(os.path.join(folder(vid), "last-stop.json"))
        except OSError:
            pass


def running(vid):
    """{"vnc", "port", "channel_port", "pid", …} while it runs."""
    return store.load(os.path.join(folder(vid), "running.json"), {})


def env_for(vid):
    """The environment of the VM's own Server Link (its service, its window, its commands)."""
    base = folder(vid)
    run = running(vid)
    env = dict(os.environ, XDG_STATE_HOME=os.path.join(base, "state"), XDG_CONFIG_HOME=os.path.join(base, "config"),
               SERVER_LINK_NAME=config(vid).get("name") or "Virtual machine", SERVER_LINK_VM=vid,
               SERVER_LINK_SERVER_MARK=os.path.join(base, "server-mark" if is_extra(vid) else "no-server-mark"))
    if is_extra(vid):
        env.pop("SERVER_LINK_VM")
        env["SERVER_LINK_EXTRA"] = vid
    if run:
        env.update(SERVER_LINK_PORT=str(run["port"]), SERVER_LINK_CHANNEL_PORT=str(run["channel_port"]))
    if run and not is_extra(vid):
        env.update(SERVER_LINK_VM_VNC=str(run["vnc"]), SERVER_LINK_VM_SINK=run["sink"],
                   SERVER_LINK_VM_SOURCE=run["source"])
    return env


def _free_port(start):
    for p in range(start, start + 200):
        with socket.socket() as s:
            try:
                s.bind(("0.0.0.0" if start == protocol.PORT + 1 else "127.0.0.1", p))
                return p
            except OSError:
                continue
    raise OSError("No free port.")


def _pactl(*args):
    if not shutil.which("pactl"):
        return ""
    try:
        r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


class Running:
    """One VM while it runs: QEMU + its own Server Link service."""

    def __init__(self, vid):
        self.vid = vid
        self.qemu = self.node = None
        self.modules = []
        self.started = 0

    def start(self):
        cfg = config(self.vid)
        base = folder(self.vid)
        if cfg.get("kind") == "extra":
            port = _free_port(protocol.PORT + 1)
            chan = _free_port(protocol.CHANNEL_PORT + 1)
            store.save(os.path.join(base, "running.json"), {"port": port, "channel_port": chan, "pid": os.getpid()})
            self.node = subprocess.Popen(osdep.command("--daemon"), env=env_for(self.vid),
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=open(os.path.join(base, "service.log"), "w"))
            self.started = time.time()
            return
        vnc = _free_port(5910)
        port = _free_port(protocol.PORT + 1)
        chan = _free_port(protocol.CHANNEL_PORT + 1)
        sink, source = f"server_link_vm_{self.vid}", f"server_link_vm_{self.vid}_mic"
        # its sound goes to a device of its own (so a node can take it), its microphone comes from one
        for name, desc in ((sink, f"{cfg['name']} (VM sound)"), (source, f"{cfg['name']} (VM microphone)")):
            mod = _pactl("load-module", "module-null-sink", f"sink_name={name}",
                         f"sink_properties=device.description=\"{desc}\"")
            if mod:
                self.modules.append(mod)
        if osdep.WINDOWS:
            audio = "dsound,id=snd0"  # (its sound plays here)
            qmp = f"tcp:127.0.0.1:{_free_port(4450)},server=on,wait=off"
        elif osdep.MAC:
            audio = "coreaudio,id=snd0"  # (its sound plays here)
            # (a socket's path may only be 104 characters long there)
            qmp = f"tcp:127.0.0.1:{_free_port(4450)},server=on,wait=off"
        else:
            audio = (f"pa,id=snd0,out.name={sink},in.name={source}.monitor" if len(self.modules) == 2
                     else "none,id=snd0")  # (no PipeWire/Pulse: it runs without sound)
            qmp = f"unix:{os.path.join(base, 'qmp.sock')},server=on,wait=off"
        arch = cfg.get("arch", X86)  # (machines made before ARM worked are all Intel/AMD)
        program = f"qemu-system-{arch}"
        argv = [qemu(program) or program, "-name", cfg["name"], "-m", f"{int(float(cfg.get('ram_gb', 4)) * 1024)}",
                "-smp", str(int(cfg.get("cpus", 2))), "-drive", f"file={os.path.join(base, 'disk.qcow2')},if=virtio",
                "-device", "virtio-net-pci,netdev=n0", "-netdev", "user,id=n0",
                *self.hardware(arch, base),
                "-audiodev", audio,
                "-device", "intel-hda", "-device", "hda-duplex,audiodev=snd0",
                "-vnc", f"127.0.0.1:{vnc - 5900}",
                "-qmp", qmp]
        if arch != HOST:
            argv += ["-cpu", "max"]  # (another kind of processor: every instruction is translated, so it's slow)
        elif kvm():
            argv += ["-enable-kvm", "-cpu", "host"]
        elif osdep.MAC:
            argv += ["-accel", "hvf", "-accel", "tcg", *(["-cpu", "max"] if arch == ARM else [])]  # (macOS' own)
        elif arch == ARM:
            argv += ["-cpu", "max"]
        elif osdep.WINDOWS:
            argv += ["-accel", "whpx,kernel-irqchip=off", "-accel", "tcg"]  # (Windows' own, when it's on)
        if cfg.get("iso"):
            if arch == ARM:  # (its UEFI starts the disk once something is installed there, else the ISO)
                argv += ["-drive", f"file={cfg['iso']},if=none,id=iso,media=cdrom,readonly=on",
                         "-device", "usb-storage,drive=iso,bootindex=2"]
            else:
                argv += ["-cdrom", cfg["iso"], "-boot", "order=cd,once=d"]
        argv += ["-display", "none"]  # (its window is `server-link --vm-window ID`: closing that keeps it on)
        self.qemu = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=open(os.path.join(base, "qemu.log"), "w"))
        store.save(os.path.join(base, "running.json"), {"vnc": vnc, "port": port, "channel_port": chan,
                                                        "sink": sink, "source": source, "pid": self.qemu.pid})
        self.node = subprocess.Popen(osdep.command("--daemon"), env=env_for(self.vid),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=open(os.path.join(base, "service.log"), "w"))
        self.started = time.time()

    @staticmethod
    def hardware(arch, base):
        """The parts that differ between Intel/AMD and ARM machines: screen, USB, start-up program."""
        if arch != ARM:
            return ["-vga", "virtio", "-usb", "-device", "usb-tablet"]
        code, template = arm_firmware() or ARM_FIRMWARE[0]
        settings = os.path.join(base, "uefi-settings.fd")  # (each machine keeps its own)
        if not os.path.exists(settings):
            shutil.copyfile(template, settings)
        return ["-machine", "virt,gic-version=max",
                "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={code}",
                "-drive", f"if=pflash,unit=1,format=raw,file={settings}",
                "-device", "virtio-gpu-pci", "-device", "qemu-xhci",
                "-device", "usb-kbd", "-device", "usb-tablet"]

    def alive(self):
        p = self.node if self.qemu is None else self.qemu
        return p is not None and p.poll() is None

    def problem(self):
        try:
            with open(os.path.join(folder(self.vid), "service.log" if self.qemu is None else "qemu.log")) as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            return lines[-1] if lines else None
        except OSError:
            return None

    def stop(self):
        for p in (self.qemu, self.node):
            if p and p.poll() is None:
                p.terminate()
        for p in (self.qemu, self.node):
            if p:
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
        for mod in self.modules:
            _pactl("unload-module", mod)
        self.modules = []
        try:
            os.remove(os.path.join(folder(self.vid), "running.json"))
        except OSError:
            pass





class Keeper:
    """In the background service: runs the VMs that are switched on, stops the others."""

    def __init__(self):
        self.running = {}
        self.failed = {}

    def sync(self):
        if os.environ.get("SERVER_LINK_VM") or os.environ.get("SERVER_LINK_EXTRA"):
            return  # (a VM's or extra machine's own service doesn't run machines)
        vms = all_vms()
        for vid in list(self.running):
            if vid not in vms or not vms[vid].get("on") or not self.running[vid].alive():
                r = self.running.pop(vid)
                if vid in vms and vms[vid].get("on") and not r.alive():
                    self.failed[vid] = (time.time(), r.problem())
                    cfg = vms[vid]
                    cfg["on"] = False  # (it stopped by itself: shut down inside, or broke)
                    save_config(vid, cfg)
                    store.save(os.path.join(folder(vid), "last-stop.json"), {"time": time.time(), "problem": r.problem()})
                r.stop()
        for vid, cfg in vms.items():
            if cfg.get("on") and vid not in self.running and (cfg.get("kind") == "extra" or not can_run()):
                r = Running(vid)
                try:
                    r.start()
                except Exception as e:  # noqa: BLE001 - shown on its card
                    r.stop()
                    store.save(os.path.join(folder(vid), "last-stop.json"),
                               {"time": time.time(), "problem": f"It couldn't start: {e}"})
                    cfg["on"] = False
                    save_config(vid, cfg)
                    continue
                self.running[vid] = r
        if self.running:
            self.introduce()

    def introduce(self):
        """This computer and its VMs find each other at 127.0.0.1 (no need for the local
        network's discovery, which may not reach them)."""
        from ..node import peers, state
        from .. import paths
        me = state.identity()["device"]
        port = store.load(os.path.join(paths.state(), "service.json"), {}).get("port")
        vms = {}
        for vid in self.running:
            run = running(vid)
            dev = store.load(os.path.join(folder(vid), "state", "server-link", "identity.json"), {}).get("device")
            if dev and run:
                vms[dev] = {"addresses": ["127.0.0.1"], "port": run["port"], "name": config(vid).get("name")}
        if vms:
            peers.remember_found(vms)
        everyone = peers.found()
        if port:
            everyone[me] = {"addresses": ["127.0.0.1"], "port": port, "seen": time.time()}
        for vid in self.running:
            path = os.path.join(folder(vid), "state", "server-link", "found.json")
            theirs = store.load(path, {})
            theirs.update(everyone)
            try:
                store.save(path, theirs)
            except OSError:
                pass

    def stop(self):
        for r in self.running.values():
            r.stop()
        self.running = {}


def describe(vid):
    """For the window: its settings, if it runs, why it stopped, its network state."""
    cfg = config(vid)
    base = folder(vid)
    net = store.load(os.path.join(base, "state", "server-link", "network.json"), {})
    return dict(cfg, id=vid, running=bool(running(vid)),
                last=store.load(os.path.join(base, "last-stop.json"), {}),
                network=(net.get("plan") or {}).get("network", {}).get("name"))



def join(vid, code=None):
    """Puts the VM into this computer's network, as its own machine. The admin's computer
    knows the code; others type it."""
    from ..node import peers, state
    from .. import paths
    net = state.network()
    if not net:
        raise RuntimeError("This computer isn't in a network yet.")
    if state.is_admin(net):
        code = code or net["code"]
        port = store.load(os.path.join(paths.state(), "service.json"), {}).get("port") or protocol.PORT
        host = ("127.0.0.1", int(port))
    else:
        if not code:
            raise RuntimeError("Type the network's code (the admin has it).")
        found = peers.targets(net["plan"]["admin"])
        if not found:
            raise RuntimeError("The network's admin computer can't be found. Is it switched on?")
        host = found[0]
    vm_state = os.path.join(folder(vid), "state", "server-link")
    os.makedirs(vm_state, exist_ok=True)
    if os.path.exists(peers.found_path()):
        shutil.copy(peers.found_path(), os.path.join(vm_state, os.path.basename(peers.found_path())))
    r = subprocess.run(osdep.command("join", code, "--host", f"{host[0]}:{host[1]}"),
                       env=env_for(vid), capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "Couldn't join.")
    return r.stdout.strip()
