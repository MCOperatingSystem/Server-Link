# SPDX-License-Identifier: GPL-3.0-or-later
"""Every connection is AES-256 (TLS 1.3, TLS_AES_256_GCM_SHA384), even on the home network:
a computer and a phone (android/core) both answer over AES-256, and both hang up on a
client that only speaks AES-128 or ChaCha20. A computer talking to the phone uses AES-256."""

import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402
from test_phone import JAR, Phone  # noqa: E402

AES256 = "TLS_AES_256_GCM_SHA384"


def probe(port, cipher):
    r = subprocess.run(["java", "-jar", JAR, "/tmp", "tlsprobe", f"127.0.0.1:{port}", cipher],
                       capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout.strip().splitlines()[-1])["probe"]


@unittest.skipUnless(os.path.exists(JAR) and shutil.which("java"), "the phone's core isn't built")
class AesTest(unittest.TestCase):
    def test_aes256_only(self):
        pc, phone = Machine("aes-pc"), Phone("Aes-phone")
        try:
            code = pc.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            self.assertIn("joined", phone.join(code, pc))
            phone.run()
            phone.do(f"found {pc.device} 127.0.0.1 {pc.port}")
            pc.see(phone)
            for port in (pc.port, phone.port):
                self.assertEqual(probe(port, AES256), f"200 {AES256}")
                for weak in ("TLS_AES_128_GCM_SHA256", "TLS_CHACHA20_POLY1305_SHA256"):
                    self.assertTrue(probe(port, weak).startswith("refused"), (port, weak))
            # the computer's own connection to the phone
            wait(lambda: pc.py(
                "from server_link.node import peers\n"
                f"c = peers.Connection('127.0.0.1', {phone.port}, peers._context(), expect={phone.device!r})\n"
                "c.connect()\nprint(c.sock.cipher()[0])").strip() == AES256, 30)
        finally:
            phone.stop()
            pc.stop()


if __name__ == "__main__":
    unittest.main()
