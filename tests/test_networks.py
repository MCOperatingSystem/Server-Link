# SPDX-License-Identifier: GPL-3.0-or-later
"""One computer in two networks: its first network's service starts the other network's
service; each network has its own machine name, channels and inside setup; text flows in
the second network while the first goes on; the shares between them are set; leaving the
second network takes it off the computer (its service stops, its folder goes)."""

import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait, wired  # noqa: E402


class NetworksTest(unittest.TestCase):
    def test_two_networks(self):
        a, b = Machine("ma"), Machine("mb")
        try:
            a.see(b)
            b.see(a)
            a.cli("create", "Home")
            code = b.cli("create", "Club").stdout.rsplit(" ", 1)[1].strip()
            slot = a.cli("another").stdout.strip()
            root = os.path.join(a.env["XDG_STATE_HOME"], "server-link")
            folder = os.path.join(root, "networks", slot)
            wait(lambda: json.load(open(os.path.join(folder, "service.json")))["port"], 30)
            info = json.load(open(os.path.join(folder, "service.json")))
            self.assertNotEqual(info["port"], a.port)
            self.assertNotEqual(info["channel_port"], a.chan_port)
            a.cli("--network", slot, "join", code, "--host", f"127.0.0.1:{b.port}")
            dev = json.load(open(os.path.join(folder, "network.json")))
            a2 = [d for d, m in dev["plan"]["members"].items() if d != b.device and not m.get("spare")][0]
            self.assertNotEqual(a2, a.device)  # (its own identity in that network)
            with open(os.path.join(b.env["XDG_STATE_HOME"], "server-link", "found.json")) as f:
                found = json.load(f)
            found[a2] = {"addresses": ["127.0.0.1"], "port": info["port"], "seen": time.time() + 3600}
            with open(os.path.join(b.env["XDG_STATE_HOME"], "server-link", "found.json"), "w") as f:
                json.dump(found, f)
            with open(os.path.join(folder, "found.json"), "w") as f:
                json.dump({b.device: {"addresses": ["127.0.0.1"], "port": b.port, "seen": time.time() + 3600}}, f)
            out = a.cli("networks").stdout
            self.assertIn("Home", out)
            self.assertIn("Club", out)
            # a text channel in the second network, into a chat on A
            cid = b.cli("channel", "text", "Mb", "Ma", "name=News").stdout.strip()
            wait(lambda: cid in a.cli("--network", "Club", "status").stdout, 40)
            a.write("s.json", wired(("i", "c"), nodes={"i": ("channel-in", {"channel": cid}), "c": ("chat", {})}))
            a.cli("--network", "Club", "setup", os.path.join(a.home, "s.json"))
            b.write("s.json", wired(("c", "o"), nodes={"o": ("channel-out", {"channel": cid}), "c": ("chat", {})}))
            b.cli("setup", os.path.join(b.home, "s.json"))
            wait(lambda: b.cli("send", "News", "hello club", ok=False).returncode == 0, 40)
            msgs = "import json\nfrom server_link.node import channels\nprint(json.dumps(channels.messages()))"
            env_slot = f"import os\nos.environ['SERVER_LINK_SLOT'] = {slot!r}\n"
            wait(lambda: any(m["text"] == "hello club" for m in json.loads(a.py(env_slot + msgs))), 40)
            self.assertFalse(any(m["text"] == "hello club" for m in json.loads(a.py(msgs))))  # (not in Home)
            self.assertIn("Home", a.cli("status").stdout)
            # shares
            a.cli("share", "Club", "cpu", "30")
            a.cli("share", "first", "cpu", "70")
            self.assertIn("cpu 30%", [ln for ln in a.cli("networks").stdout.splitlines() if "Club" in ln][0])
            # leaving takes it off this computer
            a.cli("--network", "Club", "leave")
            wait(lambda: not os.path.exists(folder), 40)
            self.assertNotIn("Club", a.cli("networks").stdout)
            self.assertIn("Home", a.cli("status").stdout)
        finally:
            a.stop()
            b.stop()


if __name__ == "__main__":
    unittest.main()
