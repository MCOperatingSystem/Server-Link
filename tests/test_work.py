# SPDX-License-Identifier: GPL-3.0-or-later
"""Renders and compiling over several computers: what a dropped file is, which files a .blend may
take along, how the pieces are shared out, what a server gives to whom. (tests/e2e_work.py does it
for real.)"""

import gzip
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from server_link.node import compute, work  # noqa: E402
from server_link.vm import mac, worker  # noqa: E402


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

    def test_targets(self):
        """What's suggested for the kinds of projects people have, and that it's only for a Mac when it must be."""
        def look(target=None, **files):
            shutil.rmtree(self.dir + "/p", ignore_errors=True)
            for name, text in files.items():
                self.file("p/" + name, text.encode())
            return work.look(self.dir + "/p", target)
        mod = look(**{"gradlew": "", "build.gradle": "plugins { id 'fabric-loom' }", "settings.gradle": "plugins { id 'dev.kikugie.stonecutter' }"})
        self.assertEqual((mod["what"], mod["target"], mod["versions"]), ("Minecraft mod", "linux", True))
        app = look(**{"gradlew": "", "app/build.gradle.kts": 'plugins { id("com.android.application") }'})
        self.assertEqual((app["what"], list(app["targets"]), app["tools"]), ("Android", ["android"], ["java", "android"]))
        self.assertIn("mingw", look("windows", **{"CMakeLists.txt": ""})["packages"])
        self.assertEqual(look(**{"CMakeLists.txt": ""})["target"], "linux")             # (a Mac only when asked for)
        self.assertEqual(look(**{"a.csproj": "<TargetFramework>net9.0-windows</TargetFramework><OutputType>WinExe</OutputType>"})["target"], "windows")
        self.assertEqual(look(**{"App.xcodeproj/project.pbxproj": "SDKROOT = iphoneos;"})["target"], "ios")
        self.assertEqual(look(**{"debian/control": "", "Makefile": ""})["what"], "Debian package")
        self.assertEqual(look(**{"potato.ino": ""})["target"], "device")
        self.assertIn("4.5", look(**{"project.godot": 'config/features=PackedStringArray("4.5")'})["tools"][0])
        self.assertIn("Unity", look(**{"ProjectSettings/ProjectVersion.txt": ""})["cannot"])
        self.assertIn("can't be built for iPhone", look("ios", **{"Cargo.toml": ""})["cannot"])
        for kind in ("Cargo.toml", "go.mod", "build.zig", "PKGBUILD", "x.spec", "pubspec.yaml", "platformio.ini", "pom.xml", "x.pro", "Package.swift"):
            got = look(**{kind: ""})
            self.assertTrue(got["command"], kind)
            for t in got["targets"].values():
                self.assertEqual(subprocess.run(["bash", "-n", "-c", t["command"]], capture_output=True).returncode, 0, t)
        self.assertEqual(subprocess.run(["bash", "-n", "-c", look(**{"project.yml": ""})["command"]]).returncode, 0)

    def test_an_older_copy_is_brought_up_to_date(self):
        def update(**files):
            shutil.rmtree(self.dir + "/new", ignore_errors=True)
            for name, text in files.items():
                self.file("new/" + name, text.encode())
            subprocess.run([sys.executable, os.path.join(work.HERE, "update.py"), self.dir + "/new", self.dir + "/kept", self.dir + "/list"], check=True, capture_output=True)
        update(**{"a.c": "1", "b.c": "1", "sub/c.c": "1"})
        for n in ("a.c", "b.c"):
            os.utime(f"{self.dir}/kept/{n}", (1000, 1000))
        self.file("kept/a.o", b"made")
        update(**{"a.c": "1", "b.c": "2", "sub": "a file now"})
        self.assertEqual(os.stat(self.dir + "/kept/a.c").st_mtime, 1000)
        self.assertGreater(os.stat(self.dir + "/kept/b.c").st_mtime, 1000)
        self.assertEqual(sorted(os.listdir(self.dir + "/kept")), ["a.c", "a.o", "b.c", "sub"])
        with open(self.dir + "/list") as f:
            self.assertEqual(sorted(json.load(f)), ["a.c", "b.c", "sub"])

    def test_what_went_wrong(self):
        self.assertEqual(work.mistake("x\nerror[E0308]: mismatched types\n --> src/main.rs:1:26\n"), "error[E0308]: mismatched types (src/main.rs:1:26)")
        self.assertEqual(work.mistake("a.c: In function 'main':\na.c:3:5: error: 'x' undeclared\nmake: *** Error 1"), "a.c:3:5: error: 'x' undeclared")
        self.assertIn("Could not resolve", work.mistake("FAILURE: Build failed\n* What went wrong:\nCould not resolve all files\n> x\n* Try:\n"))
        self.assertTrue(work.NETWORK.search("Received status code 429 from server: Too Many Requests"))
        self.assertFalse(work.NETWORK.search("Could not find com.example:thing:1.0"))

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


TART = """#!/bin/bash
# stands in for tart (macOS machines on a Mac): the "machine" is a folder on this computer
d=$TART_TEST; echo "$@" >> $d/said
case "$1" in
  list) echo "["; s=""; for m in $d/vms/*; do [ -e "$m" ] || continue; r=false; [ -e "$m/on" ] && r=true
        echo "$s{\\"Name\\": \\"$(basename $m)\\", \\"Running\\": $r}"; s=,; done; echo "]";;
  clone) mkdir -p $d/vms/$3;;
  run) touch $d/vms/$2/on; while [ -e $d/vms/$2/on ]; do sleep 0.1; done;;
  exec) shift 3; HOME=$d/home exec "$@";;
  stop) rm -f $d/vms/$2/on;;
  delete) rm -rf $d/vms/$2;;
esac
"""


class MacTest(Folder):
    """A Mac that chips in, as far as that can be tried without one."""

    def setUp(self):
        super().setUp()
        self.tart = self.file("bin/tart", TART.encode())
        os.chmod(self.tart, 0o755)
        os.makedirs(self.dir + "/home/work")
        for p in (mock.patch.dict(os.environ, {"TART_TEST": self.dir}), mock.patch.object(mac, "tool", lambda name: self.dir + "/bin/" + name),
                  mock.patch.object(mac, "ROOM", 0), mock.patch.object(mac, "PATHS", os.environ["PATH"]),
                  mock.patch.object(mac.MacVm, "home", staticmethod(lambda t: t.replace("/home/ai", self.dir + "/home")))):
            p.start()
            self.addCleanup(p.stop)

    def test_builds_in_its_own_machine(self):
        vm = mac.MacVm(self.dir + "/machine")
        os.makedirs(vm.base)
        vm.make(lambda text: None)
        with mock.patch.object(mac, "missing", return_value="no softnet"), self.assertRaisesRegex(worker.WorkerError, "no softnet"):
            vm.start(4, 8)
        with mock.patch.object(mac, "missing", return_value=None):
            vm.start(4, 8)
        self.addCleanup(vm.remove)
        vm.wait_ssh(20)
        self.file("code/x.txt")
        with tarfile.open(self.dir + "/code.tar", "w") as t:
            t.add(self.dir + "/code", "project")
        vm.put(self.dir + "/code.tar", "/home/ai/work/j")
        jid = vm.job_start("cd /home/ai/work/j; cat project/x.txt; echo made > out.txt; exit 3")
        end = time.time() + 20
        while (j := vm.job(jid, 1))["running"]:
            self.assertLess(time.time(), end)
        self.assertEqual((j["code"], j["out"]), (3, "x"))
        vm.get("/home/ai/work/j/out.txt", self.dir + "/back.tar")
        with tarfile.open(self.dir + "/back.tar") as t:
            self.assertEqual(t.extractfile("out.txt").read(), b"made\n")
        vm.stop()
        self.assertFalse(vm.running())
        with open(self.dir + "/said") as f:
            run = next(line for line in f if line.startswith("run "))
        self.assertIn("--net-softnet", run)       # (never on the home network)

    def test_only_a_mac_takes_it(self):
        self.file("app/App.xcodeproj/project.pbxproj", b"SDKROOT = iphoneos;")
        pcs = [{"device": "pc", "name": "PC", "work": ["build"], "cores": 8, "arch": "x86_64"}]
        with mock.patch.object(work.state, "network", return_value={"x": 1}), mock.patch.object(work, "_start"), \
                mock.patch.object(compute, "places", return_value=pcs):
            with self.assertRaisesRegex(worker.WorkerError, "No Mac chips in"):
                work.new({"path": self.dir + "/app"})
            pcs.append({"device": "mac", "name": "Mac", "work": ["mac"], "cores": 4, "arch": "aarch64"})
            j = work._jobs[work.new({"path": self.dir + "/app"})["id"]]
            j.begin()
            self.assertEqual([j.fits(p) for p in pcs], [False, True])


if __name__ == "__main__":
    unittest.main()
