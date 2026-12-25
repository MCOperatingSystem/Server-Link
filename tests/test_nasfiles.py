# SPDX-License-Identifier: GPL-3.0-or-later
"""The NAS as a place for files: a laptop that isn't a NAS lists the NAS, puts a file in,
downloads it, makes a folder and deletes, all through the NAS computer."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402


class NasFilesTest(unittest.TestCase):
    def test_files(self):
        box, laptop = Machine("nasbox"), Machine("laptop2")
        try:
            box.see(laptop)
            laptop.see(box)
            box.ready()
            laptop.ready()
            code = box.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            laptop.cli("join", code, "--host", f"127.0.0.1:{box.port}")
            box.py("from server_link.node import nas; nas.set_here(True)")
            os.makedirs(os.path.join(box.home, "Server Link NAS", "photos"), exist_ok=True)
            with open(os.path.join(box.home, "Server Link NAS", "photos", "beach.txt"), "w") as f:
                f.write("sand")
            # the laptop hears the box is a NAS, then uses it
            wait(lambda: "nasbox" in laptop.py(
                "from server_link.node import nasfiles; print(nasfiles.listing('') and 'nasbox')"), 60)
            got = laptop.py("from server_link.node import nasfiles; print([e['name'] for e in nasfiles.listing('photos')['entries']])")
            self.assertIn("beach.txt", got)
            src = os.path.join(laptop.home, "note.txt")
            with open(src, "w") as f:
                f.write("hello" * 100000)
            laptop.py(f"from server_link.node import nasfiles; nasfiles.upload({src!r}, 'docs/note.txt')")
            with open(os.path.join(box.home, "Server Link NAS", "docs", "note.txt")) as f:
                self.assertEqual(f.read(), "hello" * 100000)
            dest = os.path.join(laptop.home, "beach-copy.txt")
            laptop.py(f"from server_link.node import nasfiles; nasfiles.download('photos/beach.txt', {dest!r})")
            with open(dest) as f:
                self.assertEqual(f.read(), "sand")
            laptop.py("from server_link.node import nasfiles; nasfiles.mkdir('music')")
            self.assertTrue(os.path.isdir(os.path.join(box.home, "Server Link NAS", "music")))
            laptop.py("from server_link.node import nasfiles; nasfiles.delete('photos/beach.txt')")
            self.assertFalse(os.path.exists(os.path.join(box.home, "Server Link NAS", "photos", "beach.txt")))
            # nothing outside the NAS folder
            out = laptop.py("from server_link.node import nasfiles\ntry:\n nasfiles.listing('../..')\nexcept nasfiles.NasError as e: print('refused', e)")
            self.assertIn("refused", out)
        finally:
            for m in (box, laptop):
                m.stop()


if __name__ == "__main__":
    unittest.main()
