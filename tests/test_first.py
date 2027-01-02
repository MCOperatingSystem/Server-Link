# SPDX-License-Identifier: GPL-3.0-or-later
"""The first start: the service and a command make this computer's identity at the same moment. With one each, the
network's certificate never fitted the key and the computer never connected to anything."""

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, SRC)
from server_link.node import state  # noqa: E402

CODE = ("import sys; sys.path.insert(0, sys.argv[1])\n"
        "from server_link.node import state\n"
        "print('ready', flush=True); sys.stdin.readline()\n"
        "print(state.identity()['device'], state.local_token())")


class First(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env = {"XDG_STATE_HOME": folder.name}

    def test_programs_at_the_same_moment(self):
        ps = [subprocess.Popen([sys.executable, "-c", CODE, SRC], env={**os.environ, **self.env}, text=True,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(6)]
        for p in ps:
            p.stdout.readline()
        for p in ps:
            p.stdin.write("\n")
            p.stdin.flush()
        self.assertEqual(len({p.communicate(timeout=60)[0] for p in ps}), 1)

    def threads(self):
        got = []
        ts = [threading.Thread(target=lambda: got.append(state.identity()["device"])) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual((len(got), len(set(got))), (8, 1))

    def test_threads(self):
        with mock.patch.dict(os.environ, self.env):
            self.threads()
            self.assertEqual([f for f in os.listdir(state._p("")) if f.endswith((".new", ".tmp"))], [])

    def test_without_links(self):
        """Android allows no hard links."""
        with mock.patch.dict(os.environ, self.env), mock.patch("os.link", side_effect=PermissionError):
            self.threads()

    def test_a_damaged_one(self):
        with mock.patch.dict(os.environ, self.env):
            os.makedirs(state._p(""))
            with open(state._p("identity.json"), "w") as f:
                f.write("{")
            self.assertEqual(state.identity(), state.identity())


if __name__ == "__main__":
    unittest.main()
