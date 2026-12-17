# SPDX-License-Identifier: GPL-3.0-or-later
"""data/open-firewall on a plain nftables setup like Arch's own /etc/nftables.conf (input
policy drop): Server Link's ports go first in the input chain, once. Needs root and nft
(runs in a network namespace of its own, so the machine's firewall isn't touched)."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCH = """table inet filter {
  chain input {
    type filter hook input priority filter
    policy drop
    ct state {established, related} accept
    iif lo accept
    tcp dport ssh accept
  }
}
"""


@unittest.skipUnless(os.geteuid() == 0 and shutil.which("nft") and shutil.which("unshare"), "needs root, nft, unshare")
class FirewallTest(unittest.TestCase):
    def test_plain_nftables(self):
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as f:
            f.write(ARCH)
        script = os.path.join(ROOT, "data", "open-firewall")
        r = subprocess.run(["unshare", "-n", "bash", "-c",
                            f"nft -f {f.name} && INVOCATION_ID=x bash {script} && INVOCATION_ID=x bash {script} "
                            "&& nft list chain inet filter input"], capture_output=True, text=True)
        os.unlink(f.name)
        if r.returncode and "Operation not permitted" in r.stderr:
            self.skipTest("no network namespaces here")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [ln.strip() for ln in r.stdout.splitlines() if "dport" in ln or "accept" in ln]
        self.assertEqual(lines[0], 'tcp dport 47820-47839 accept comment "server-link"')
        self.assertEqual(lines[1], 'udp dport 5353 accept comment "server-link"')
        self.assertEqual(sum("server-link" in ln for ln in lines), 2)  # (not twice)
