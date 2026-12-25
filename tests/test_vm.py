# SPDX-License-Identifier: GPL-3.0-or-later
"""A virtual machine as its own machine in the network: made without an ISO (it sits in
its firmware screen), switched on by the service, joined with the admin's code, its
screen read through VNC, and mouse & keyboard from the admin's channel reaching it."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import SRC, TMP, Machine  # noqa: E402


def wait(check, timeout=60, what="it"):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = check()
            if v:
                return v
        except Exception:  # noqa: BLE001 - not yet
            pass
        time.sleep(0.5)
    raise AssertionError(f"Timed out waiting for {what}")


sys.path.insert(0, SRC)
from server_link.vm import machines  # noqa: E402


class IsoTest(unittest.TestCase):
    def test_iso_arch(self):
        """The ISO says which processor it's for."""
        def iso(name, *found):
            path = os.path.join(TMP, name)
            with open(path, "wb") as f:
                f.write(bytes(40000) + b"..".join(found) + bytes(1000))
            return machines.iso_arch(path)
        self.assertEqual(iso("a.iso", b"BOOTAA64.EFI;1"), "aarch64")
        self.assertEqual(iso("b.iso", b"BOOTIA32.EFI;1", b"BOOTX64.EFI;1"), "x86_64")
        self.assertEqual(iso("c.iso", "bootaa64.efi".encode("utf-16-be")), "aarch64")
        self.assertEqual(iso("d.iso", b"BOOTAA64.EFI", b"BOOTX64.EFI"), machines.HOST)
        self.assertEqual(iso("old-amd64.iso"), "x86_64")
        self.assertEqual(iso("old-arm64.iso"), "aarch64")
        self.assertEqual(iso("e.iso"), machines.HOST)

    @unittest.skipUnless(shutil.which("qemu-system-aarch64") and machines.arm_firmware(), "needs ARM QEMU")
    def test_arm_machine_starts(self):
        """An ARM machine's UEFI gets as far as looking for something to start."""
        base = tempfile.mkdtemp()
        log = os.path.join(base, "serial.log")
        p = subprocess.Popen(["qemu-system-aarch64", "-cpu", "max", "-m", "512", "-display", "none",
                              "-net", "none", "-serial", f"file:{log}", *machines.Running.hardware("aarch64", base)],
                             stderr=subprocess.PIPE)
        try:
            wait(lambda: b"UEFI" in open(log, "rb").read(), 120, "its UEFI")
            self.assertIsNone(p.poll())
        finally:
            p.kill()
            p.communicate()


@unittest.skipUnless(shutil.which(f"qemu-system-{machines.HOST}") and shutil.which("qemu-img"), "needs QEMU")
class VmTest(unittest.TestCase):
    def test_vm(self):
        pc = Machine("vmhost")
        try:
            pc.cli("create", "Home")
            r = pc.cli("vm", "create", "Test box", "-", "disk=1", "ram=0.5", "cpus=1")
            vid = r.stdout.split("Made it: ")[1].split(".")[0]
            out = pc.cli("vm", "join", vid).stdout
            self.assertIn("Joined", out)
            pc.cli("vm", "start", vid)
            vmdir = os.path.join(pc.env["XDG_DATA_HOME"], "server-link", "vms", vid)
            run = wait(lambda: json.loads(open(os.path.join(vmdir, "running.json")).read() or "null"), what="the VM to start")
            # the admin sees the VM as its own machine
            members = {d: m for d, m in pc.state("state.network()['plan']['members']").items() if not m.get("spare")}
            self.assertEqual(len(members), 2)
            vm_dev = [d for d in members if d != pc.device][0]
            self.assertEqual(members[vm_dev]["name"], "Test box")
            # its screen through VNC
            code = (f"import sys; sys.path.insert(0, {SRC!r})\n"
                    "from server_link.vm.rfb import Screen\n"
                    f"s = Screen('127.0.0.1', {run['vnc']})\n"
                    "s.update(); w, h, d = s.frame(); print(w, h, len(d), sum(1 for b in d[::4] if b))\n")
            w, h, n, lit = map(int, wait(lambda: subprocess.run([sys.executable, "-c", code], capture_output=True,
                                                                text=True, timeout=30).stdout.split(),
                                         what="the VM's screen"))
            self.assertGreater(w, 300)
            self.assertEqual(n, w * h * 4)
            # the VM's screen node, as its own service runs it
            env = dict(pc.env, SERVER_LINK_VM=vid, SERVER_LINK_VM_VNC=str(run["vnc"]))
            p = subprocess.run(f"{sys.executable} {os.path.join(SRC, 'server-link')} --vm-screen 5 | "
                               "ffmpeg -hide_banner -loglevel error -i - -frames:v 3 -f rawvideo -y /dev/null",
                               shell=True, env=env, timeout=60, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            # mouse & keyboard: the admin's input channel into the VM's "vm-input" node
            cid = pc.cli("channel", "input", pc.device, vm_dev).stdout.strip()
            setup = {"nodes": {"in": {"type": "channel-in", "x": 0, "y": 0, "props": {"channel": cid}},
                               "kb": {"type": "vm-input", "x": 200, "y": 0, "props": {}}},
                     "links": [["in", "kb", 0, 0]]}
            vm_env = json.loads(pc.py(f"import json\nfrom server_link.vm import machines\n"
                                      f"print(json.dumps(machines.env_for({vid!r})))"))
            path = pc.write("vm-setup.json", setup)
            r = subprocess.run([sys.executable, os.path.join(SRC, "server-link"), "setup", path], env=vm_env,
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            # (on the admin's PC a Control window feeds that channel: what the person does in it goes out)
            mine = {"nodes": {"ctl": {"type": "control", "x": 0, "y": 0, "props": {}},
                              "out": {"type": "channel-out", "x": 200, "y": 0, "props": {"channel": cid}}},
                    "links": [["ctl", "out", 0, 0]]}
            pc.cli("setup", pc.write("pc-setup.json", mine))
            moves = "\n".join(json.dumps({"t": "move", "x": i / 10, "y": 0.5, "b": 0}) for i in range(10))
            keys = json.dumps({"t": "key", "k": 0xFF1B, "d": 1}) + "\n" + json.dumps({"t": "key", "k": 0xFF1B, "d": 0})
            data = (moves + "\n" + keys + "\n").encode()
            wait(lambda: pc.py("from server_link.node import channels\n"
                               f"s = channels.open_local({cid!r}, 'send'); s.sendall({data!r}); s.close(); print('ok')")
                 .strip() == "ok", 30, "the channel")
            # the VM's service is now at its screen as a second VNC client, giving it the input
            def vnc_clients():
                import socket as so
                q = so.socket(so.AF_UNIX)
                q.connect(os.path.join(vmdir, "qmp.sock"))
                f = q.makefile("rwb")
                f.readline()
                for cmd in ("qmp_capabilities", "query-vnc"):
                    f.write(json.dumps({"execute": cmd}).encode() + b"\n")
                    f.flush()
                    reply = json.loads(f.readline())
                q.close()
                return len(reply["return"].get("clients", []))
            wait(lambda: vnc_clients() >= 1, 30, "the input to reach the VM")
            log = os.path.join(vmdir, "service.log")
            time.sleep(2)
            self.assertNotIn("Traceback", open(log).read())
            pc.cli("vm", "stop", vid)
            wait(lambda: not os.path.exists(os.path.join(vmdir, "running.json")), what="the VM to stop")
            pc.cli("vm", "delete", vid)
            self.assertFalse(os.path.exists(vmdir))
        finally:
            pc.proc.terminate()
            pc.proc.wait(20)


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
