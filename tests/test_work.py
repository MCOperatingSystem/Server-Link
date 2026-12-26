# SPDX-License-Identifier: GPL-3.0-or-later
"""Renders and compiling over several computers: what a dropped file is, which files a .blend may
take along, how the pieces are shared out, what a server gives to whom. (tests/e2e_work.py does it
for real.)"""

import gzip
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from server_link.node import compute, work  # noqa: E402
from server_link.vm import worker  # noqa: E402


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.dir + "/s", "XDG_DATA_HOME": self.dir + "/d",
                                           "XDG_CONFIG_HOME": self.dir + "/c"})
        env.start()
        self.addCleanup(env.stop)

    def file(self, name, data=b"x"):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path


class LookTest(Folder):
    def test_blender_versions(self):
        import gzip
        for head, series in ((b"BLENDER-v405REND", "4.5"), (b"BLENDER17-01v0503REND", "5.3"), (b"BLENDER_v279", "3.6"),
                             (gzip.compress(b"BLENDER-v306" + bytes(50)), "3.6")):
            self.assertEqual(work.blend_version(self.file("a.blend", head)), series)
        with self.assertRaisesRegex(worker.WorkerError, "isn't a Blender file"):
            work.blend_version(self.file("a.blend", b"PNG" * 20))

    @unittest.skipUnless(shutil.which("zstd"), "needs zstd")
    def test_compressed(self):
        """As Blender saves with "Compress File"."""
        path = self.file("big.blend", b"BLENDER17-01v0503REND" + os.urandom(100_000))
        subprocess.run(["zstd", "-q", path, "-o", path + ".zst"], check=True)
        os.replace(path + ".zst", path)
        self.assertEqual(work.blend_version(path), "5.3")
        with open(path, "rb") as f:
            data = gzip.compress(b"BLENDER-v292RENDH" + f.read())
        self.assertEqual(work.blend_version(self.file("old.blend", data)), "3.6")

    def test_projects(self):
        self.file("one/CMakeLists.txt")
        self.file("one/Makefile")
        got = work.look(self.dir + "/one")
        self.assertEqual((got["what"], got["spread"], got["name"]), ("CMake", True, "one"))
        self.assertEqual(work.look(self.dir + "/one/CMakeLists.txt")["path"], self.dir + "/one")
        self.file("mod/gradlew")
        self.assertEqual((work.look(self.dir + "/mod")["what"], work.look(self.dir + "/mod")["spread"]), ("Gradle", False))
        self.file("what/readme")
        self.assertEqual(work.look(self.dir + "/what")["command"], "")
        self.assertIn("g++", work.look(self.file("hello.cpp"))["command"])
        with tarfile.open(self.dir + "/x-1.0.tar.gz", "w:gz") as t:
            t.add(self.dir + "/one", "x-1.0")
        got = work.look(self.dir + "/x-1.0.tar.gz")
        self.assertEqual((got["what"], got["name"]), ("CMake", "x-1.0"))
        with self.assertRaisesRegex(worker.WorkerError, "Drop a .blend"):
            work.look(self.file("song.mp3"))

    def test_progress(self):
        self.assertEqual(work.progress("[ 10%] a\n[ 45%] b\n"), 0.45)
        self.assertEqual(work.progress("[12/48] CXX x.o"), 0.25)
        self.assertIsNone(work.progress("gcc -c x.c\n[-Wall]\n"))


class FilesTest(Folder):
    def test_only_what_a_blend_may_take(self):
        blend = self.file("film/shot.blend")
        near, tex = self.file("film/sub/notes.txt"), self.file("textures/wood.png")
        secret = self.file(".ssh/id_ed25519")
        os.symlink(secret, self.dir + "/textures/fake.png")
        udim = [self.file(f"textures/skin.{n}.exr") for n in (1001, 1002)]
        series = [self.file(f"textures/fire_{n:03d}.png") for n in (1, 2, 30)]
        cache = self.file("film/blendcache_shot/a_000001_00.bphys")
        send, absolute, missing = work.resolve([
            {"path": "//sub/notes.txt"}, {"path": tex}, {"path": "//../.ssh/id_ed25519"}, {"path": secret},
            {"path": "//../textures/fake.png"}, {"path": "//../textures/skin.<UDIM>.exr"},
            {"path": "//../textures/fire_002.png", "many": True}, {"path": "//blendcache_shot", "folder": True},
            {"path": "//..", "folder": True}, {"path": "/x/datafiles/brush.blend"}, {"path": "C:\\pics\\gone.jpg"}], blend)
        self.assertEqual(sorted(send), sorted([near, tex, *udim, *series, cache, blend]))
        self.assertEqual(absolute, [tex])
        self.assertEqual(missing, ["fake.png", "gone.jpg", "id_ed25519"])


class PhysicsTest(Folder):
    def test_everyone_ends_with_the_worked_out_file(self):
        """Also a computer that already had the file when another one worked out the physics."""
        r = work.Render("x")
        r.cfg["blender"] = "5.0.1"
        os.makedirs(r.base)
        first, second = mock.Mock(), mock.Mock()
        with open(os.path.join(r.base, "first.tar"), "w") as f:
            f.write("as it was")
        for hand in (first, second):
            hand.call.return_value = {"ready": True, "program": "blender"}
            hand.got = []

            def send(tar, hand=hand):
                with open(tar) as f:
                    hand.got.append(f.read())
                if hand is first and len(hand.got) == 1:
                    r.prepare(second)      # (quicker: it looks into the file)
            hand.send.side_effect = send

        def look(hand):
            with open(os.path.join(r.base, "first.tar"), "w") as f:
                f.write("with physics")
            r.baked, r.share = True, work.Share([1])
        with mock.patch.object(r, "look", side_effect=look) as looked:
            r.prepare(first)
        looked.assert_called_once_with(second)
        self.assertEqual((first.got[-1], second.got[-1]), ("with physics", "with physics"))


class ShareTest(unittest.TestCase):
    def test_every_piece_once(self):
        s = work.Share(range(5))
        self.assertEqual(s.take("a", 2), [0, 1])
        self.assertEqual(s.take("b", 9), [2, 3, 4])
        s.finish("b", 2)
        s.give_back("b", [3, 4])                       # (b went away)
        self.assertEqual(sorted(s.take("a", 9)), [3, 4])
        for t in (0, 1, 3):
            self.assertTrue(s.finish("a", t))
        self.assertEqual(s.take("c"), [4])              # nothing left to start: c also tries the last one
        self.assertTrue(s.finish("c", 4))
        self.assertTrue(s.needless([4]))
        self.assertFalse(s.finish("a", 4))
        self.assertIsNone(s.take("a"))

    def test_a_failed_piece_goes_elsewhere_first(self):
        s = work.Share([1, 2], again=False)
        self.assertEqual(s.take("a"), [1])
        s.give_back("a", [1], "no memory")
        self.assertEqual(s.take("a"), [2])
        self.assertEqual(s.take("b"), [1])
        self.assertEqual(s.take("b"), [])               # (nothing twice when it isn't wanted)


class ServerTest(Folder):
    """A server's admins get all of it, the others what's set; and only servers run work without a VM."""

    def setUp(self):
        super().setUp()
        self.me = compute.state.identity()["device"]
        self.roles = {"compute": True, "compute_share": 25}
        net = {"plan": {"admin": "boss", "members": {"boss": {}, "sis": {}, self.me: {"roles": self.roles}}}}
        for what, value in (("state.network", net), ("state.kind", "server"), ("total_cores", 16), ("memory", (32, 30)),
                            ("disk_free", 500), ("worker.missing", None), ("worker.box_problem", None)):
            p = mock.patch(f"server_link.node.compute.{what}", return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_admins_get_everything(self):
        self.assertEqual([compute.cores(), compute.cores("sis"), compute.cores("boss")], [4, 4, 16])
        self.assertGreater(compute.ram_free("boss"), 25)
        self.assertLessEqual(compute.ram_free("sis"), 16)
        self.roles.pop("compute_share")                 # as an older admin's app sets it: half
        self.assertEqual(compute.cores(), 8)
        self.roles["compute_share"] = 100
        self.assertEqual(compute.cores("sis"), 16)
        self.roles["compute"] = False                   # off is off, for admins too
        self.assertEqual(compute.cores("boss"), 0)

    def test_only_a_real_server_runs_it_directly(self):
        self.assertTrue(compute.native())
        with mock.patch.dict(os.environ, {"SERVER_LINK_EXTRA": "x"}):   # an extra machine on someone's PC
            self.assertFalse(compute.native())
            self.assertEqual(compute.cores("boss"), 0)
        with mock.patch("server_link.node.compute.state.kind", return_value="pc"):
            self.assertFalse(compute.native())
            compute.decide(4)
            self.assertEqual(compute.cores("boss"), 4)  # an admin can't take more than a person gives
            with mock.patch.object(compute, "_run"):
                with mock.patch.object(compute.machines, "HOST", compute.machines.X86):
                    cfg = compute.config(compute.work_machine("boss", "render"))
            self.assertEqual((cfg["native"], cfg["cores"]), (False, 4))

    def test_work_machine_is_used_again(self):
        with mock.patch.object(compute, "_run"), mock.patch.object(compute.machines, "HOST", compute.machines.X86):
            a = compute.work_machine("boss", "render")
            self.assertEqual((compute.config(a)["native"], compute.config(a)["cores"]), (True, 16))
            self.assertEqual(compute.work_machine("boss", "render"), a)
            self.assertEqual(compute.allowance(), 16)
            with self.assertRaisesRegex(worker.WorkerError, "in use"):
                compute.work_machine("sis", "render")
            compute.change(a, state="on")
            compute._resting.add(a)                     # (its jobs are done: it makes room for another one)
            self.addCleanup(compute._resting.discard, a)
            self.assertEqual(compute.free("sis"), 4)
            self.assertEqual(compute.work_machine("boss", "render"), a)
            self.assertEqual(compute.free("sis"), 0)    # (…and works again)
            compute._resting.add(a)
            b = compute.work_machine("sis", "render")
            self.assertNotEqual(a, b)
            self.assertEqual(compute.config(a)["state"], "off")
            self.assertEqual(compute.allowance(), 4)
            self.assertEqual(compute.config(b)["cores"], 4)


if __name__ == "__main__":
    unittest.main()
